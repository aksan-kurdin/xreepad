from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (
    QEvent,
    QObject,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QTimer,
    QUrl,
    Slot,
)
from PySide6.QtGui import QAction, QDesktopServices, QIcon
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from markdown_it import MarkdownIt
from markdownify import MarkdownConverter

from xreepad.storage import (
    ATTACHMENTS_DIRECTORY,
    DATABASE_NAME,
    NotebookStore,
    export_notebook,
    restore_notebook,
)


NOTE_ID_ROLE = int(Qt.ItemDataRole.UserRole)
AUTO_TITLE_LIMIT = 120
RECENT_NOTEBOOKS_LIMIT = 10
MARKDOWN = (
    MarkdownIt("commonmark", {"html": False})
    .enable("strikethrough")
    .enable("table")
)
_TAB_SPAN_PATTERN = re.compile(r'<span class="tab-character">(.*?)</span>', re.DOTALL)


def _markdown_to_html(markdown: str) -> str:
    marker = "XREEPADLITERALTABMARKER"
    while marker in markdown:
        marker += "X"
    html = MARKDOWN.render(markdown.replace("\t", marker))
    return html.replace(marker, '<span class="tab-character">\t</span>')


class GfmMarkdownConverter(MarkdownConverter):
    def convert(self, html: str) -> str:
        marker = "XREEPADLITERALTABMARKER"
        while marker in html:
            marker += "X"
        html = _TAB_SPAN_PATTERN.sub(
            lambda match: marker + match.group(1)[1:]
            if match.group(1).startswith(("\t", " "))
            else match.group(1),
            html,
        )
        converted = super().convert(html)
        return converted.replace(marker, "\t")

    def convert_tr(self, element, text: str, parent_tags) -> str:
        cells = element.find_all(["td", "th"], recursive=False)
        if not cells:
            return ""

        rendered_cells = []
        for cell in cells:
            cell_markdown = self.process_tag(cell, parent_tags).strip(" \r\n")
            if cell_markdown.startswith("|"):
                cell_markdown = cell_markdown[1:].lstrip(" \r\n")
            if cell_markdown.endswith("|"):
                cell_markdown = cell_markdown[:-1].rstrip(" \r\n")
            rendered_cells.append(cell_markdown.replace("|", r"\|"))

        table = element.find_parent("table")
        rows = table.find_all("tr") if table is not None else []
        is_header_row = bool(rows and rows[0] is element)
        row_markdown = "| " + " | ".join(rendered_cells) + " |\n"
        if is_header_row:
            separators = []
            for cell in cells:
                style = cell.get("style", "")
                match = re.search(
                    r"text-align\s*:\s*(left|center|right)", style, re.IGNORECASE
                )
                alignment = (
                    match.group(1).lower()
                    if match
                    else str(cell.get("align", "")).lower()
                )
                separators.append(
                    {"left": ":---", "center": ":---:", "right": "---:"}.get(
                        alignment, "---"
                    )
                )
            row_markdown += "| " + " | ".join(separators) + " |\n"
        return row_markdown


def _title_from_pasted_text(text: str) -> str | None:
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    title = re.sub(r"^#{1,6}\s+", "", first_line)
    title = re.sub(r"\s+#+\s*$", "", title).strip()
    if not title:
        return None
    if len(title) > AUTO_TITLE_LIMIT:
        title = title[: AUTO_TITLE_LIMIT - 1].rstrip() + "…"
    return title


def _note_id_to_select_after_delete(
    ordered_note_ids: list[str],
    deleted_note_id: str,
    deleted_subtree_ids: set[str],
) -> str | None:
    try:
        deleted_index = ordered_note_ids.index(deleted_note_id)
    except ValueError:
        return None

    for note_id in ordered_note_ids[deleted_index + 1 :]:
        if note_id not in deleted_subtree_ids:
            return note_id
    return ordered_note_ids[deleted_index - 1] if deleted_index else None


def _safe_notebook_name(value: str) -> str:
    name = re.sub(r'[<>:"/\\|?*]', "-", value).strip(" .")
    if not name or name in {".", ".."}:
        raise ValueError("Enter a valid notebook name.")
    return name


def _normalize_recent_notebooks(
    paths: list[str], current_path: Path | None = None
) -> list[str]:
    candidates = ([str(current_path)] if current_path is not None else []) + paths
    recent: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        path = Path(candidate).expanduser().resolve()
        if not (path / DATABASE_NAME).is_file():
            continue
        normalized = os.path.normcase(str(path))
        if normalized in seen:
            continue
        seen.add(normalized)
        recent.append(str(path))
        if len(recent) == RECENT_NOTEBOOKS_LIMIT:
            break
    return recent


class EditorBridge(QObject):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window = window

    @Slot()
    def editorReady(self) -> None:
        self.window._editor_ready = True
        for key in self.window.editor_action_keys:
            if key not in {"edit.undo", "edit.redo"}:
                self.window.actions[key].setEnabled(True)
        self.window._send_current_document()
        if self.window._pending_editor_focus:
            QTimer.singleShot(0, self.window._focus_editor_body)

    @Slot(bool, bool)
    def editorHistoryChanged(self, can_undo: bool, can_redo: bool) -> None:
        self.window.actions["edit.undo"].setEnabled(can_undo)
        self.window.actions["edit.redo"].setEnabled(can_redo)

    @Slot(bool)
    def editorModeChanged(self, markdown_mode: bool) -> None:
        action = self.window.actions["view.markdown"]
        action.blockSignals(True)
        action.setChecked(markdown_mode)
        action.blockSignals(False)

    @Slot(str, str)
    def contentChanged(self, mode: str, content: str) -> None:
        self.window._editor_content_changed(mode, content)

    @Slot(str, result=str)
    def htmlToMarkdown(self, html: str) -> str:
        return self.window._html_to_markdown(html)

    @Slot(str, result=str)
    def markdownToHtml(self, markdown: str) -> str:
        return self.window._markdown_to_html(markdown)

    @Slot(str)
    def openLink(self, target: str) -> None:
        self.window._open_link(target)

    @Slot()
    def focusTree(self) -> None:
        self.window._focus_tree()

    @Slot()
    def focusTitle(self) -> None:
        self.window._focus_title()

    @Slot(str)
    def editorFocusChanged(self, target: str) -> None:
        self.window._editor_focus_changed(target)

    @Slot(bool)
    def editorTableSelectionChanged(self, in_table: bool) -> None:
        self.window._editor_table_selection_changed(in_table)

    @Slot(str, str)
    def tableWidthsChanged(self, note_id: str, widths_json: str) -> None:
        self.window._update_table_widths(note_id, widths_json)

    @Slot(str, bool)
    def autoTitleFromPaste(self, text: str, body_was_empty: bool) -> None:
        self.window._maybe_set_title_from_paste(text, body_was_empty)


class MainWindow(QMainWindow):
    def __init__(self, notebook_root: str | Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("XreePad")
        self.resize(1120, 760)

        self.store: NotebookStore | None = None
        self.notebook_path: Path | None = None
        self.current_note_id: str | None = None
        self.current_markdown = ""
        self.current_note_metadata: dict[str, object] = {}
        self._editor_focus_target = "other"
        self._editor_selection_in_table = False
        self._loading_tree = False
        self._editor_ready = False
        self._pending_editor_focus = False
        self._editor_html = (
            Path(__file__).parent / "resources" / "editor.html"
        ).read_text(encoding="utf-8")
        self.settings = QSettings("XreePad", "XreePad")
        self.actions: dict[str, QAction] = {}
        self.editor_action_keys = (
            "edit.undo",
            "edit.redo",
            "format.bold",
            "format.italic",
            "format.strikethrough",
            "format.heading_1",
            "format.heading_2",
            "format.quote",
            "format.bulleted_list",
            "format.numbered_list",
            "format.code_block",
            "insert.link",
            "insert.table",
            "view.markdown",
        )

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._save_current_note)

        self._create_actions()
        self._create_layout()
        self._bind_editor_shortcuts()
        self._create_editor_channel()

        self.notebook_root = (
            Path(notebook_root).expanduser().resolve()
            if notebook_root is not None
            else Path(
                QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.AppDataLocation
                )
            ) / "Notebooks"
        )
        self.notebook_root.mkdir(parents=True, exist_ok=True)
        default_notebook = self.notebook_root / "My Notebook"
        default_notebook.mkdir(parents=True, exist_ok=True)
        self._open_notebook(default_notebook, create=True)

    def _create_actions(self) -> None:
        file_menu = self.menuBar().addMenu("&File")

        file_menu.addAction(
            self._create_action(
                "file.new_notebook",
                "New Notebook...",
                self._new_notebook,
                icon="notebook-new",
            )
        )
        file_menu.addAction(
            self._create_action(
                "file.open_notebook",
                "Open Notebook...",
                self._choose_notebook,
                icon="notebook-open",
            )
        )

        file_menu.addSeparator()

        file_menu.addAction(
            self._create_action(
                "file.export_notebook",
                "Export Notebook...",
                self._export_current_notebook,
            )
        )
        file_menu.addAction(
            self._create_action(
                "file.restore_notebook",
                "Restore Notebook...",
                self._restore_notebook,
            )
        )

        file_menu.addSeparator()

        exit_action = self._create_action("file.exit", "Exit", self.close)
        file_menu.addAction(exit_action)
        self.file_menu = file_menu
        self.exit_action = exit_action
        self.recent_notebook_actions: list[QAction] = []
        self._refresh_recent_notebooks()

        edit_menu = self.menuBar().addMenu("&Edit")
        edit_menu.addAction(
            self._create_action(
                "edit.undo", "Undo", self._undo_editor, shortcut="Ctrl+Z"
            )
        )
        edit_menu.addAction(
            self._create_action(
                "edit.redo", "Redo", self._redo_editor, shortcut="Ctrl+Y"
            )
        )
        self.actions["edit.undo"].setEnabled(False)
        self.actions["edit.redo"].setEnabled(False)

        notes_menu = self.menuBar().addMenu("&Notes")
        note_menu_actions = (
            (
                "note.new",
                "New Note",
                self._new_note,
                "Ctrl+N",
                "note-new",
            ),
            (
                "note.new_child",
                "New Child Note",
                self._new_child_note,
                "Ctrl+Shift+N",
                "note-child",
            ),
            (
                "note.sibling_above",
                "New Sibling Above",
                self._create_sibling_above,
                None,
                "sibling-above",
            ),
            (
                "note.sibling_below",
                "New Sibling Below",
                self._create_sibling_below,
                None,
                "sibling-below",
            ),
        )
        for key, text, callback, shortcut, icon in note_menu_actions:
            notes_menu.addAction(
                self._create_action(
                    key, text, callback, shortcut=shortcut, icon=icon
                )
            )
        notes_menu.addSeparator()
        for key, text, callback, icon in (
            ("note.move_up", "Move Note Up", self._move_current_note_up, "move-up"),
            (
                "note.move_down",
                "Move Note Down",
                self._move_current_note_down,
                "move-down",
            ),
            ("note.indent", "Indent Note", self._indent_current_note, "indent"),
            ("note.outdent", "Outdent Note", self._outdent_current_note, "outdent"),
        ):
            notes_menu.addAction(self._create_action(key, text, callback, icon=icon))
        notes_menu.addSeparator()
        for key, text, callback, shortcut, icon in (
            (
                "note.delete",
                "Delete Note...",
                self._delete_current_note,
                "Ctrl+Delete",
                "delete",
            ),
            (
                "note.attach",
                "Attach File...",
                self._attach_file,
                "Ctrl+Shift+A",
                "attach",
            ),
        ):
            notes_menu.addAction(
                self._create_action(
                    key, text, callback, shortcut=shortcut, icon=icon
                )
            )

        format_menu = self.menuBar().addMenu("F&ormat")
        for key, text, callback, shortcut in (
            (
                "format.bold",
                "Bold",
                lambda: self._apply_editor_command("bold"),
                "Ctrl+B",
            ),
            (
                "format.italic",
                "Italic",
                lambda: self._apply_editor_command("italic"),
                "Ctrl+I",
            ),
            (
                "format.strikethrough",
                "Strikethrough",
                lambda: self._apply_editor_command("strikeThrough"),
                None,
            ),
        ):
            format_menu.addAction(
                self._create_action(key, text, callback, shortcut=shortcut)
            )
        format_menu.addSeparator()
        for key, text, block in (
            ("format.heading_1", "Heading 1", "h1"),
            ("format.heading_2", "Heading 2", "h2"),
            ("format.quote", "Quote", "blockquote"),
            ("format.bulleted_list", "Bulleted List", "insertUnorderedList"),
            ("format.numbered_list", "Numbered List", "insertOrderedList"),
            ("format.code_block", "Code Block", "pre"),
        ):
            if block in {"h1", "h2", "blockquote", "pre"}:
                callback = lambda command=block: self._apply_editor_block(command)
            else:
                callback = lambda command=block: self._apply_editor_command(command)
            format_menu.addAction(self._create_action(key, text, callback))

        insert_menu = self.menuBar().addMenu("&Insert")
        insert_menu.addAction(
            self._create_action("insert.link", "Link...", self._insert_editor_link)
        )
        insert_menu.addAction(
            self._create_action("insert.table", "Table...", self._insert_editor_table)
        )

        view_menu = self.menuBar().addMenu("&View")
        markdown_action = self._create_action(
            "view.markdown",
            "Markdown Source Mode",
            self._set_markdown_mode,
        )
        markdown_action.setCheckable(True)
        view_menu.addAction(markdown_action)
        for key in self.editor_action_keys:
            self.actions[key].setEnabled(False)

        self.note_toolbar = QToolBar("Note operations", self)
        self.note_toolbar.setObjectName("noteOperationsToolbar")
        self.note_toolbar.setMovable(False)
        self.note_toolbar.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        self.note_toolbar.setIconSize(QSize(22, 22))
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.note_toolbar)
        for key in ("file.new_notebook", "file.open_notebook"):
            self.note_toolbar.addAction(self.actions[key])
        self.note_toolbar.addSeparator()
        for key in (
            "note.new",
            "note.new_child",
            "note.sibling_above",
            "note.sibling_below",
        ):
            self.note_toolbar.addAction(self.actions[key])
        self.note_toolbar.addSeparator()
        for key in (
            "note.move_up",
            "note.move_down",
            "note.indent",
            "note.outdent",
            "note.delete",
        ):
            self.note_toolbar.addAction(self.actions[key])
        self.note_toolbar.addSeparator()
        self.note_toolbar.addAction(self.actions["note.attach"])

    def _create_action(
        self,
        key: str,
        text: str,
        callback,
        *,
        shortcut: str | None = None,
        icon: str | None = None,
    ) -> QAction:
        action = QAction(text, self)
        action.setObjectName(key)
        action.setStatusTip(text)
        action.setWhatsThis(text)
        if shortcut is not None:
            action.setShortcut(shortcut)
            action.setToolTip(f"{text} ({shortcut})")
        else:
            action.setToolTip(text)
        if icon is not None:
            icon_path = Path(__file__).parent / "resources" / "icons" / f"{icon}.svg"
            action.setIcon(QIcon(str(icon_path)))
        action.triggered.connect(callback)
        self.actions[key] = action
        return action

    def _undo_editor(self) -> None:
        self.editor.page().runJavaScript("window.editorUndo();")

    def _redo_editor(self) -> None:
        self.editor.page().runJavaScript("window.editorRedo();")

    def _apply_editor_command(self, command: str) -> None:
        self.editor.page().runJavaScript(
            f"window.applyEditorCommand({json.dumps(command)});"
        )

    def _apply_editor_block(self, block: str) -> None:
        self.editor.page().runJavaScript(
            f"window.applyEditorBlock({json.dumps(block)});"
        )

    def _insert_editor_link(self) -> None:
        self.editor.page().runJavaScript("window.insertEditorLink();")

    def _insert_editor_table(self) -> None:
        self.editor.page().runJavaScript("window.insertEditorTable();")

    def _set_markdown_mode(self, markdown_mode: bool) -> None:
        self.editor.page().runJavaScript(
            f"window.setMarkdownSourceMode({str(markdown_mode).lower()});"
        )

    def _create_layout(self) -> None:
        self.tree = QTreeWidget()
        self.tree.setHeaderLabel("Notebook")
        self.tree.setMinimumWidth(220)
        self.tree.installEventFilter(self)
        self.tree.itemSelectionChanged.connect(self._tree_selection_changed)
        self.tree.itemChanged.connect(self._tree_item_changed)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Note title")
        self.title_edit.setStyleSheet(
            "font-size: 20px; font-weight: 600; padding: 8px 10px;"
        )
        self.title_edit.textChanged.connect(self._schedule_save)
        self.title_edit.installEventFilter(self)

        self.editor = QWebEngineView()
        self.editor.setMinimumWidth(400)
        self.editor.installEventFilter(self)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.addWidget(self.title_edit)
        right_layout.addWidget(self.editor, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.tree)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([280, 840])
        self.setCentralWidget(splitter)
        self.statusBar().showMessage("Create or open a notebook to begin.")

    def _bind_editor_shortcuts(self) -> None:
        for key in ("edit.undo", "edit.redo", "format.bold", "format.italic"):
            action = self.actions[key]
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            self.editor.addAction(action)

    def _create_editor_channel(self) -> None:
        self.channel = QWebChannel(self.editor.page())
        self.bridge = EditorBridge(self)
        self.channel.registerObject("bridge", self.bridge)
        self.editor.page().setWebChannel(self.channel)

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self.editor
            and event.type() == QEvent.Type.KeyPress
            and event.key() in {Qt.Key.Key_Tab, Qt.Key.Key_Backtab}
            and not (
                event.modifiers()
                & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier
                )
            )
            and self._editor_focus_target in {"visual", "source"}
        ):
            shift = (
                event.key() == Qt.Key.Key_Backtab
                or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            )
            self.editor.page().runJavaScript(
                f"window.handleNativeTab({str(shift).lower()});"
            )
            event.accept()
            return True
        if (
            watched is self.editor
            and event.type() == QEvent.Type.KeyPress
            and event.key() in {Qt.Key.Key_Up, Qt.Key.Key_Down}
            and not (
                event.modifiers()
                & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.AltModifier
                    | Qt.KeyboardModifier.MetaModifier
                    | Qt.KeyboardModifier.ShiftModifier
                )
            )
            and self._editor_focus_target == "visual"
            and self._editor_selection_in_table
        ):
            direction = -1 if event.key() == Qt.Key.Key_Up else 1
            self.editor.page().runJavaScript(
                f"window.handleNativeVerticalArrow({direction});"
            )
            event.accept()
            return True
        if (
            watched is self.title_edit
            and event.type() == QEvent.Type.KeyPress
            and event.key() in {Qt.Key.Key_Tab, Qt.Key.Key_Backtab}
        ):
            if (
                event.key() == Qt.Key.Key_Backtab
                or event.modifiers() & Qt.KeyboardModifier.ShiftModifier
            ):
                self.tree.setFocus()
            else:
                self._focus_editor_body()
            event.accept()
            return True
        if watched is self.tree and event.type() == QEvent.Type.KeyPress:
            modifiers = event.modifiers()
            if event.key() == Qt.Key.Key_F2:
                event.accept()
                return True
            if modifiers == Qt.KeyboardModifier.ControlModifier:
                tree_actions = {
                    Qt.Key.Key_Up: self._move_current_note_up,
                    Qt.Key.Key_Down: self._move_current_note_down,
                    Qt.Key.Key_Left: self._outdent_current_note,
                    Qt.Key.Key_Right: self._indent_current_note,
                }
                action = tree_actions.get(event.key())
                if action is not None:
                    action()
                    event.accept()
                    return True
            if (
                event.key() == Qt.Key.Key_Tab
                and modifiers == Qt.KeyboardModifier.NoModifier
            ) or (
                event.key() == Qt.Key.Key_Tab
                and modifiers == Qt.KeyboardModifier.ControlModifier
            ):
                self._focus_editor_body()
                event.accept()
                return True
            if (
                event.key() == Qt.Key.Key_Insert
                and modifiers == Qt.KeyboardModifier.NoModifier
            ):
                item = self.tree.currentItem()
                note_id = item.data(0, NOTE_ID_ROLE) if item is not None else None
                if note_id is not None:
                    self._create_note(parent_id=str(note_id))
                event.accept()
                return True
            if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and modifiers in {
                Qt.KeyboardModifier.NoModifier,
                Qt.KeyboardModifier.ShiftModifier,
            }:
                item = self.tree.currentItem()
                note_id = item.data(0, NOTE_ID_ROLE) if item is not None else None
                if note_id is not None:
                    self._create_sibling_note(
                        str(note_id),
                        -1 if modifiers == Qt.KeyboardModifier.ShiftModifier else 1,
                    )
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def _new_notebook(self) -> None:
        name, accepted = QInputDialog.getText(self, "New notebook", "Notebook name:")
        if not accepted:
            return
        try:
            safe_name = _safe_notebook_name(name)
        except ValueError as error:
            self._show_error(str(error))
            return
        path = self.notebook_root / safe_name
        if path.exists() and (path / DATABASE_NAME).exists():
            self._open_notebook(path)
            return
        if path.exists() and any(path.iterdir()):
            self._show_error(f"The selected notebook folder is not empty: {path}")
            return
        try:
            self._open_notebook(path, create=True)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(str(error))

    def _choose_notebook(self) -> None:
        start = str(self.notebook_path.parent) if self.notebook_path else ""
        path = QFileDialog.getExistingDirectory(self, "Open notebook", start)
        if path:
            self._open_notebook(Path(path))

    def _open_notebook(self, path: Path, *, create: bool = False) -> None:
        path = path.expanduser().resolve()
        if not create and not (path / DATABASE_NAME).is_file():
            self._show_error(
                f"This folder is not a notebook (missing {DATABASE_NAME}):\n{path}"
            )
            return
        if not self._save_current_note():
            return
        try:
            new_store = NotebookStore(path)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(str(error))
            return
        previous_store = self.store
        self.store = new_store
        if previous_store is not None:
            previous_store.close()
        self.notebook_path = path
        self.current_note_id = None
        self.current_markdown = ""
        self.current_note_metadata = {}
        self._refresh_tree()
        base_url = QUrl.fromLocalFile(str(path) + os.sep)
        self._editor_ready = False
        for key in self.editor_action_keys:
            self.actions[key].setEnabled(False)
        self.editor.setHtml(self._editor_html, base_url)
        self.setWindowTitle(f"XreePad — {path.name}")
        self.statusBar().showMessage(str(path))
        self._remember_recent_notebook(path)

    def _load_recent_notebooks(self) -> list[str]:
        stored_paths = self.settings.value("recentNotebooks", [], type=list)
        paths = _normalize_recent_notebooks(
            [path for path in stored_paths if isinstance(path, str)]
        )
        if paths != stored_paths:
            self.settings.setValue("recentNotebooks", paths)
        return paths

    def _refresh_recent_notebooks(self) -> None:
        for action in self.recent_notebook_actions:
            self.file_menu.removeAction(action)
            action.deleteLater()
        self.recent_notebook_actions.clear()

        paths = self._load_recent_notebooks()
        if not paths:
            empty_action = QAction("No recent notebooks", self)
            empty_action.setEnabled(False)
            self.file_menu.insertAction(self.exit_action, empty_action)
            self.recent_notebook_actions.append(empty_action)
            return

        for notebook_path in paths:
            path = Path(notebook_path)
            action = QAction(path.name, self)
            action.setToolTip(notebook_path)
            action.setStatusTip(notebook_path)
            action.triggered.connect(
                lambda checked=False, selected_path=notebook_path: self._open_notebook(
                    Path(selected_path)
                )
            )
            self.file_menu.insertAction(self.exit_action, action)
            self.recent_notebook_actions.append(action)

    def _remember_recent_notebook(self, path: Path) -> None:
        stored_paths = self.settings.value("recentNotebooks", [], type=list)
        recent_paths = _normalize_recent_notebooks(
            [item for item in stored_paths if isinstance(item, str)], path
        )
        self.settings.setValue("recentNotebooks", recent_paths)
        self._refresh_recent_notebooks()

    def _refresh_tree(self, select_id: str | None = None) -> None:
        self._loading_tree = True
        self.tree.clear()
        if self.store is None:
            self._loading_tree = False
            self._update_note_toolbar_state()
            return

        rows = self.store.list_notes()
        children: dict[str | None, list[dict[str, object]]] = {}
        for row in rows:
            parent_id = row["parent_id"]
            children.setdefault(parent_id, []).append(row)

        selected_item: QTreeWidgetItem | None = None

        def append_children(parent_item: QTreeWidgetItem | None, parent_id: str | None) -> None:
            nonlocal selected_item
            for row in children.get(parent_id, []):
                item = QTreeWidgetItem([str(row["title"])])
                item.setData(0, NOTE_ID_ROLE, row["id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                if parent_item is None:
                    self.tree.addTopLevelItem(item)
                else:
                    parent_item.addChild(item)
                if row["id"] == select_id:
                    selected_item = item
                append_children(item, str(row["id"]))

        append_children(None, None)
        self.tree.expandAll()
        if selected_item is not None:
            self.tree.setCurrentItem(selected_item)
        self._loading_tree = False
        self._update_note_toolbar_state()

    def _tree_selection_changed(self) -> None:
        if self._loading_tree:
            return
        items = self.tree.selectedItems()
        if items:
            note_id = items[0].data(0, NOTE_ID_ROLE)
            if note_id:
                self._select_note(str(note_id))
        elif self.current_note_id is not None:
            if not self._save_current_note():
                return
            self.current_note_id = None
            self.current_markdown = ""
            self.current_note_metadata = {}
            self.title_edit.blockSignals(True)
            self.title_edit.clear()
            self.title_edit.blockSignals(False)
            self._send_current_document()
            self._update_note_toolbar_state()

    def _tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._loading_tree or column != 0 or self.store is None:
            return
        note_id = item.data(0, NOTE_ID_ROLE)
        note = self.store.get_note(str(note_id)) if note_id else None
        if note is not None:
            self.store.update_note(str(note_id), item.text(0), str(note["markdown"]))
            if str(note_id) == self.current_note_id:
                self.title_edit.blockSignals(True)
                self.title_edit.setText(item.text(0))
                self.title_edit.blockSignals(False)

    def _focus_editor_body(self) -> None:
        if not self._editor_ready:
            self._pending_editor_focus = True
            return
        self._pending_editor_focus = False
        self._editor_focus_target = "visual"
        self._editor_selection_in_table = False
        self.editor.setFocus(Qt.FocusReason.TabFocusReason)
        self.editor.page().runJavaScript(
            "if (window.focusActiveEditor) window.focusActiveEditor();"
        )

    def _focus_tree(self) -> None:
        self._editor_focus_target = "other"
        self._editor_selection_in_table = False
        self.tree.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def _focus_title(self) -> None:
        self._editor_focus_target = "other"
        self._editor_selection_in_table = False
        self.title_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.title_edit.selectAll()

    def _editor_focus_changed(self, target: str) -> None:
        self._editor_focus_target = target
        if target != "visual":
            self._editor_selection_in_table = False

    def _editor_table_selection_changed(self, in_table: bool) -> None:
        self._editor_selection_in_table = (
            in_table and self._editor_focus_target == "visual"
        )

    def _select_note(self, note_id: str) -> None:
        if self.store is None or note_id == self.current_note_id:
            return
        if not self._save_current_note():
            return
        note = self.store.get_note(note_id)
        if note is None:
            return
        self.current_note_id = note_id
        self.current_markdown = str(note["markdown"])
        self.current_note_metadata = dict(note["metadata"])
        self.title_edit.blockSignals(True)
        self.title_edit.setText(str(note["title"]))
        self.title_edit.blockSignals(False)
        self._send_current_document()
        self._update_note_toolbar_state()

    def _update_note_toolbar_state(self) -> None:
        has_note = self.store is not None and self.current_note_id is not None
        for key in (
            "note.new_child",
            "note.sibling_above",
            "note.sibling_below",
            "note.attach",
            "note.delete",
            "note.move_up",
            "note.move_down",
            "note.indent",
            "note.outdent",
        ):
            self.actions[key].setEnabled(has_note)
        if not has_note:
            return
        try:
            note = self.store.get_note(self.current_note_id)
            siblings = self.store.list_siblings(self.current_note_id)
        except (KeyError, sqlite3.Error) as error:
            self._show_error(f"Could not inspect note position: {error}")
            return
        if note is None:
            return
        index = next(
            (i for i, sibling in enumerate(siblings) if sibling["id"] == self.current_note_id),
            -1,
        )
        self.actions["note.move_up"].setEnabled(index > 0)
        self.actions["note.move_down"].setEnabled(0 <= index < len(siblings) - 1)
        self.actions["note.indent"].setEnabled(index > 0)
        self.actions["note.outdent"].setEnabled(note["parent_id"] is not None)

    def _new_note(self) -> None:
        self._create_note(parent_id=None)

    def _new_child_note(self) -> None:
        self._create_note(parent_id=self.current_note_id)

    def _create_sibling_above(self) -> None:
        if self.current_note_id is not None:
            self._create_sibling_note(self.current_note_id, -1)

    def _create_sibling_below(self) -> None:
        if self.current_note_id is not None:
            self._create_sibling_note(self.current_note_id, 1)

    def _create_note(self, parent_id: str | None) -> None:
        if self.store is None:
            return
        if not self._save_current_note():
            return
        try:
            note_id = self.store.create_note(parent_id=parent_id)
        except (ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not create note: {error}")
            return
        self._finish_note_creation(note_id)

    def _create_sibling_note(self, note_id: str, offset: int) -> None:
        if self.store is None or not self._save_current_note():
            return
        try:
            new_note_id = self.store.create_sibling_note(note_id, offset)
        except (KeyError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not create sibling note: {error}")
            return
        self._finish_note_creation(new_note_id)

    def _finish_note_creation(self, note_id: str) -> None:
        self._refresh_tree(select_id=note_id)
        self._select_note(note_id)
        self.title_edit.selectAll()
        self.title_edit.setFocus()

    def _move_current_note_up(self) -> None:
        self._move_current_note(-1)

    def _move_current_note_down(self) -> None:
        self._move_current_note(1)

    def _move_current_note(self, offset: int) -> None:
        if self.store is None or self.current_note_id is None:
            return
        if not self._save_current_note():
            return
        note_id = self.current_note_id
        try:
            changed = self.store.move_note(note_id, offset)
        except (KeyError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not reorder note: {error}")
            return
        if changed:
            self._refresh_tree(select_id=note_id)

    def _indent_current_note(self) -> None:
        self._reparent_current_note("indent")

    def _outdent_current_note(self) -> None:
        self._reparent_current_note("outdent")

    def _reparent_current_note(self, operation: str) -> None:
        if self.store is None or self.current_note_id is None:
            return
        if not self._save_current_note():
            return
        note_id = self.current_note_id
        try:
            if operation == "indent":
                changed = self.store.indent_note(note_id)
            else:
                changed = self.store.outdent_note(note_id)
        except (KeyError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not change note level: {error}")
            return
        if changed:
            self._refresh_tree(select_id=note_id)

    def _note_to_select_after_delete(self, deleted_note_id: str) -> str | None:
        ordered_note_ids: list[str] = []
        deleted_subtree_ids: set[str] = set()

        def append_item(
            item: QTreeWidgetItem, inside_deleted_subtree: bool = False
        ) -> None:
            item_id = item.data(0, NOTE_ID_ROLE)
            if item_id is None:
                return
            item_id = str(item_id)
            ordered_note_ids.append(item_id)
            is_deleted_subtree = inside_deleted_subtree or item_id == deleted_note_id
            if is_deleted_subtree:
                deleted_subtree_ids.add(item_id)
            for child_index in range(item.childCount()):
                append_item(item.child(child_index), is_deleted_subtree)

        for index in range(self.tree.topLevelItemCount()):
            append_item(self.tree.topLevelItem(index))
        return _note_id_to_select_after_delete(
            ordered_note_ids, deleted_note_id, deleted_subtree_ids
        )

    def _delete_current_note(self) -> None:
        if self.store is None or self.current_note_id is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete note",
            "Delete this note and all of its child notes?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        note_id = self.current_note_id
        next_note_id = self._note_to_select_after_delete(note_id)
        self._save_timer.stop()
        try:
            self.store.delete_note(note_id)
        except (KeyError, OSError, sqlite3.Error) as error:
            self._show_error(f"Could not delete note: {error}")
            return
        self.current_note_id = None
        self.current_markdown = ""
        self.title_edit.clear()
        self._refresh_tree(select_id=next_note_id)
        if next_note_id is None:
            self._send_current_document()
        else:
            self._select_note(next_note_id)

    def _editor_content_changed(self, mode: str, content: str) -> None:
        if self.current_note_id is None or self.store is None:
            return
        if mode == "source":
            self.current_markdown = content
        elif mode == "visual":
            self.current_markdown = self._html_to_markdown(content)
        else:
            return
        self._schedule_save()

    def _maybe_set_title_from_paste(
        self, text: str, body_was_empty: bool
    ) -> None:
        if (
            not body_was_empty
            or self.current_note_id is None
            or self.title_edit.text() != "New note"
        ):
            return
        title = _title_from_pasted_text(text)
        if title is not None:
            self.title_edit.setText(title)

    def _schedule_save(self) -> None:
        if self.current_note_id is not None and not self._loading_tree:
            selected = self.tree.currentItem()
            if selected is not None and selected.data(0, NOTE_ID_ROLE) == self.current_note_id:
                self._loading_tree = True
                selected.setText(0, self.title_edit.text())
                self._loading_tree = False
            self._save_timer.start()

    def _save_current_note(self) -> bool:
        self._save_timer.stop()
        if self.store is None or self.current_note_id is None:
            return True
        try:
            self.store.update_note(
                self.current_note_id, self.title_edit.text(), self.current_markdown
            )
        except (KeyError, OSError, sqlite3.Error) as error:
            self._show_error(f"Could not save note: {error}")
            return False
        self.statusBar().showMessage("Saved", 1500)
        return True

    def _update_table_widths(self, note_id: str, widths_json: str) -> None:
        if self.store is None:
            return
        try:
            note = self.store.get_note(note_id)
        except (sqlite3.Error, ValueError) as error:
            self._show_error(f"Could not save table widths: {error}")
            return
        if note is None:
            return
        try:
            widths = json.loads(widths_json)
        except json.JSONDecodeError as error:
            self._show_error(f"Could not save table widths: {error}")
            return
        if not isinstance(widths, list) or any(
            table_widths is not None
            and (
                not isinstance(table_widths, list)
                or any(
                    type(width) not in {int, float}
                    or not 48 <= width <= 1200
                    for width in table_widths
                )
            )
            for table_widths in widths
        ):
            self._show_error("Could not save table widths: invalid width data.")
            return
        metadata = dict(note["metadata"])
        metadata["table_widths"] = widths
        try:
            self.store.update_note_metadata(note_id, metadata)
        except (KeyError, OSError, sqlite3.Error, TypeError, ValueError) as error:
            self._show_error(f"Could not save table widths: {error}")
            return
        if note_id == self.current_note_id:
            self.current_note_metadata = metadata

    def _send_current_document(self) -> None:
        if not self._editor_ready:
            return
        html = self._markdown_to_html(self.current_markdown)
        script = (
            "window.setDocument("
            + json.dumps(self.current_markdown)
            + ", "
            + json.dumps(html)
            + ", "
            + json.dumps(self.current_note_metadata)
            + ", "
            + json.dumps(self.current_note_id)
            + ");"
        )
        self.editor.page().runJavaScript(script)

    def _markdown_to_html(self, markdown: str) -> str:
        return _markdown_to_html(markdown)

    def _html_to_markdown(self, html: str) -> str:
        return GfmMarkdownConverter(
            heading_style="ATX",
            bullets="-",
            strip=["script", "style"],
        ).convert(html).strip(" \r\n")

    def _attach_file(self) -> None:
        if self.store is None or self.current_note_id is None:
            self._show_error("Select a note before attaching a file.")
            return
        source, _ = QFileDialog.getOpenFileName(self, "Attach file")
        if not source:
            return
        try:
            attachment = self.store.add_attachment(self.current_note_id, source)
        except (OSError, ValueError, KeyError, sqlite3.Error) as error:
            self._show_error(f"Could not attach file: {error}")
            return

        stored_name = str(attachment["stored_name"])
        relative_path = f"{ATTACHMENTS_DIRECTORY}/{stored_name}"
        markdown_path = relative_path
        original_name = str(attachment["original_name"])
        escaped_name = original_name.replace("[", r"\[").replace("]", r"\]")
        if str(attachment["content_type"]).startswith("image/"):
            snippet = f"![{escaped_name}]({markdown_path})"
        else:
            snippet = f"[{escaped_name}]({markdown_path})"
        self.current_markdown = (
            self.current_markdown.rstrip() + ("\n\n" if self.current_markdown.strip() else "") + snippet
        )
        self._send_current_document()
        self._schedule_save()

    def _open_link(self, target: str) -> None:
        parsed = urlparse(target)
        if parsed.scheme in {"http", "https", "mailto"}:
            QDesktopServices.openUrl(QUrl(target))
            return
        if self.store is None:
            return
        relative = unquote(parsed.path)
        prefix = f"{ATTACHMENTS_DIRECTORY}/"
        if not relative.startswith(prefix):
            return
        stored_name = relative[len(prefix):]
        try:
            path = self.store.attachment_path(stored_name)
        except ValueError:
            self._show_error("This attachment link is not valid.")
            return
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            self._show_error(f"Attachment not found: {stored_name}")

    def _export_current_notebook(self) -> None:
        if self.notebook_path is None:
            return
        if not self._save_current_note():
            return
        archive, _ = QFileDialog.getSaveFileName(
            self,
            "Export notebook",
            f"{self.notebook_path.name}.xreepad.zip",
            "XreePad notebook (*.xreepad.zip);;ZIP archive (*.zip)",
        )
        if not archive:
            return
        if not archive.lower().endswith(".zip"):
            archive += ".zip"
        try:
            export_notebook(self.notebook_path, archive)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not export notebook: {error}")
            return
        self.statusBar().showMessage(f"Exported to {archive}", 5000)

    def _restore_notebook(self) -> None:
        archive, _ = QFileDialog.getOpenFileName(
            self, "Restore notebook", "", "Notebook archive (*.zip *.xreepad)"
        )
        if not archive:
            return
        destination_text = QFileDialog.getExistingDirectory(
            self, "Choose notebook destination"
        )
        if not destination_text:
            return
        destination = Path(destination_text)
        replace_existing = destination.exists() and any(destination.iterdir())
        if replace_existing:
            answer = QMessageBox.warning(
                self,
                "Replace notebook",
                "This folder already contains data. Restore will move it to a backup "
                "folder, then replace it with the notebook from the archive.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        if self.notebook_path == destination.resolve():
            if not self._save_current_note():
                return
            if self.store is not None:
                self.store.close()
                self.store = None
        try:
            backup = restore_notebook(
                archive, destination, replace_existing=replace_existing
            )
        except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as error:
            self._show_error(f"Could not restore notebook: {error}")
            if self.store is None and self.notebook_path is not None:
                self._open_notebook(self.notebook_path)
            return
        self._open_notebook(destination)
        if backup is not None:
            QMessageBox.information(
                self,
                "Notebook restored",
                f"Existing data was kept in:\n{backup}",
            )

    def _show_error(self, message: str) -> None:
        QMessageBox.critical(self, "XreePad", message)

    def closeEvent(self, event) -> None:
        if not self._save_current_note():
            event.ignore()
            return
        if self.store is not None:
            self.store.close()
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("XreePad")
    app.setOrganizationName("XreePad")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
