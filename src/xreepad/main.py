from __future__ import annotations

import base64
import csv
import itertools
import json
import math
import os
import re
import sqlite3
import sys
import zipfile
from html import escape, unescape
from pathlib import Path
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (
    QEvent,
    QObject,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    Signal,
    QTimer,
    QUrl,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QIcon,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtPdf import QPdfDocument
from PySide6.QtPdfWidgets import QPdfView
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QSizePolicy,
    QStackedWidget,
    QSplitter,
    QStyle,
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
ATTACHMENT_NAME_ROLE = NOTE_ID_ROLE + 1
AUTO_TITLE_LIMIT = 120
RECENT_NOTEBOOKS_LIMIT = 10
MARKDOWN = (
    MarkdownIt("commonmark", {"html": False})
    .enable("strikethrough")
    .enable("table")
)
_TAB_SPAN_PATTERN = re.compile(r'<span class="tab-character">(.*?)</span>', re.DOTALL)
_VIDEO_ATTACHMENT_LINK_PATTERN = re.compile(
    r'<a href="attachments/([^"/?#<>]+)"(?: title="[^"]*")?>(.*?)</a>',
    re.DOTALL,
)
_VIDEO_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="video-attachment" contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)">.*?'
    r'<a class="video-external-open" href="\1">Open with system app</a>'
    r'</span></span>',
    re.DOTALL,
)
_DOCUMENT_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="document-attachment(?: document-[a-z]+)?" '
    r'contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)">.*?'
    r'<a class="attachment-external-open" href="\1">Open with system app</a>'
    r'</span></span>',
    re.DOTALL,
)
_ATTACHMENT_CARET_SLOT_PATTERN = re.compile(
    r'<span class="(?:video|attachment)-caret-slot" '
    r'contenteditable="true">(.*?)</span>',
    re.DOTALL,
)
_INLINE_ATTACHMENT_CONTENT_PATTERN = re.compile(
    r'<span class="inline-attachment-content" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-preview-kind="(txt|csv|md)"></span>',
    re.DOTALL,
)
_PDF_PREVIEW_STAGE_PATTERN = re.compile(
    r'<span class="pdf-preview-stage" data-preview-id="([A-Za-z0-9_-]+)" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)">'
    r'.*?</span>',
    re.DOTALL,
)
_VIDEO_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ogv": "video/ogg",
    ".ogg": "video/ogg",
}
_DOCUMENT_PREVIEW_SUFFIXES = {".pdf", ".txt", ".csv", ".md", ".markdown"}
_INLINE_TEXT_LIMIT = 50_000
_INLINE_CSV_ROW_LIMIT = 100
_PDF_PREVIEW_IDS = itertools.count()


def _markdown_to_html(markdown: str) -> str:
    marker = "XREEPADLITERALTABMARKER"
    while marker in markdown:
        marker += "X"
    html = MARKDOWN.render(markdown.replace("\t", marker))
    html = html.replace(marker, '<span class="tab-character">\t</span>')
    return _render_document_attachments(_render_video_attachments(html))


def _attachment_markdown(
    original_name: str, stored_name: str, content_type: str
) -> str:
    escaped_name = original_name.replace("[", r"\[").replace("]", r"\]")
    relative_path = f"{ATTACHMENTS_DIRECTORY}/{stored_name}"
    if content_type.startswith("image/"):
        return f"![{escaped_name}]({relative_path})"
    return f"[{escaped_name}]({relative_path})"


def _render_video_attachments(html: str) -> str:
    def replace_link(match: re.Match[str]) -> str:
        filename = match.group(1)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename):
            return match.group(0)
        mime_type = _VIDEO_MIME_TYPES.get(Path(filename).suffix.casefold())
        if mime_type is None:
            return match.group(0)
        source = f"{ATTACHMENTS_DIRECTORY}/{filename}"
        markdown_label = escape(match.group(2), quote=True)
        return (
            '<span class="video-caret-slot" contenteditable="true">&#8203;</span>'
            f'<span class="video-attachment" contenteditable="false" '
            f'data-attachment-path="{source}" '
            f'data-markdown-label="{markdown_label}">'
            '<span class="video-screen">'
            '<span class="video-display">'
            f'<span class="video-attachment-name">{match.group(2)}</span>'
            '<button class="video-preview-button" type="button">Play video</button>'
            "</span><span class=\"video-control-spacer\"></span></span>"
            '<span class="video-actions">'
            f'<a class="video-external-open" href="{source}">'
            "Open with system app"
            "</a></span></span>"
            '<span class="video-caret-slot" contenteditable="true">&#8203;</span>'
        )

    return _VIDEO_ATTACHMENT_LINK_PATTERN.sub(replace_link, html)


def _render_document_attachments(html: str) -> str:
    def replace_link(match: re.Match[str]) -> str:
        filename = match.group(1)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename):
            return match.group(0)
        suffix = Path(filename).suffix.casefold()
        if suffix not in _DOCUMENT_PREVIEW_SUFFIXES:
            return match.group(0)
        source = f"{ATTACHMENTS_DIRECTORY}/{filename}"
        preview_kind = "md" if suffix == ".markdown" else suffix[1:]
        markdown_label = escape(match.group(2), quote=True)
        if suffix == ".pdf":
            preview_id = f"pdf-preview-{next(_PDF_PREVIEW_IDS)}"
            preview = (
                f'<span class="pdf-preview-stage" data-preview-id="{preview_id}" '
                f'data-attachment-path="{source}">Loading PDF preview...</span>'
            )
        else:
            preview = (
                f'<span class="inline-attachment-content" '
                f'data-attachment-path="{source}" '
                f'data-preview-kind="{preview_kind}"></span>'
            )
        return (
            '<span class="attachment-caret-slot" contenteditable="true">&#8203;</span>'
            f'<span class="document-attachment document-{preview_kind}" '
            f'contenteditable="false" data-attachment-path="{source}" '
            f'data-markdown-label="{markdown_label}">'
            f'<span class="attachment-preview-name">{match.group(2)}</span>'
            f"{preview}"
            '<span class="attachment-actions">'
            f'<a class="attachment-external-open" href="{source}">'
            "Open with system app"
            "</a></span></span>"
            '<span class="attachment-caret-slot" contenteditable="true">&#8203;</span>'
        )

    return _VIDEO_ATTACHMENT_LINK_PATTERN.sub(replace_link, html)


def _document_previews_to_markdown_links(html: str) -> str:
    return _DOCUMENT_ATTACHMENT_HTML_PATTERN.sub(
        lambda match: (
            f'<a href="{match.group(1)}">{unescape(match.group(2))}</a>'
        ),
        html,
    )


def _render_inline_attachment_content(path: Path, preview_kind: str) -> str:
    if not path.is_file():
        return (
            '<span class="attachment-preview-error">'
            "Attachment file is missing."
            "</span>"
        )
    try:
        if preview_kind == "csv":
            with path.open("r", encoding="utf-8-sig", newline="") as file:
                sample = file.read(4096)
                file.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                except csv.Error:
                    dialect = csv.excel
                rows = list(
                    itertools.islice(
                        csv.reader(file, dialect),
                        _INLINE_CSV_ROW_LIMIT + 1,
                    )
                )
            truncated = len(rows) > _INLINE_CSV_ROW_LIMIT
            rows = rows[:_INLINE_CSV_ROW_LIMIT]
            if not rows:
                return '<span class="attachment-preview-empty">Empty CSV file.</span>'
            head = "".join(
                f'<span role="columnheader">{escape(cell)}</span>'
                for cell in rows[0]
            )
            body = "".join(
                '<span class="csv-preview-row" role="row">'
                + "".join(
                    f'<span role="cell">{escape(cell)}</span>'
                    for cell in row
                )
                + "</span>"
                for row in rows[1:]
            )
            notice = (
                '<span class="attachment-preview-limit">'
                f"Showing the first {_INLINE_CSV_ROW_LIMIT} rows. "
                "Open with the system app for the full file."
                "</span>"
                if truncated
                else ""
            )
            return (
                '<span class="csv-preview-table" role="table">'
                f'<span class="csv-preview-header" role="row">{head}</span>'
                f"{body}</span>{notice}"
            )

        with path.open("r", encoding="utf-8-sig") as file:
            content = file.read(_INLINE_TEXT_LIMIT + 1)
        truncated = len(content) > _INLINE_TEXT_LIMIT
        content = content[:_INLINE_TEXT_LIMIT]
        if preview_kind == "txt":
            preview = (
                f'<span class="text-attachment-preview">{escape(content)}</span>'
            )
        else:
            rendered_markdown = MARKDOWN.render(content)
            rendered_markdown = re.sub(
                r"<a\b[^>]*>(.*?)</a>",
                r"<span>\1</span>",
                rendered_markdown,
                flags=re.DOTALL,
            )
            def keep_attachment_image(match: re.Match[str]) -> str:
                attributes = match.group(1)
                source_match = re.search(r'\bsrc="([^"]*)"', attributes)
                if source_match is None or not re.fullmatch(
                    r"attachments/[A-Za-z0-9][A-Za-z0-9._-]*",
                    unescape(source_match.group(1)),
                ):
                    return ""
                return match.group(0)

            rendered_markdown = re.sub(
                r"<img\b([^>]*)>",
                keep_attachment_image,
                rendered_markdown,
            )
            base_url = escape(path.parent.parent.resolve().as_uri() + "/", quote=True)
            srcdoc = (
                "<!doctype html><html><head><meta charset=\"utf-8\">"
                f'<base href="{base_url}">'
                "<style>body{font:14px/1.5 sans-serif;color:#24292f;margin:8px}"
                "img{max-width:100%;height:auto}table{border-collapse:collapse}"
                "td,th{border:1px solid #d0d7de;padding:4px 8px}</style>"
                f"</head><body>{rendered_markdown}</body></html>"
            )
            preview = (
                '<iframe class="markdown-attachment-preview" '
                'sandbox="allow-same-origin" '
                f'title="{escape(path.name, quote=True)}" '
                f'srcdoc="{escape(srcdoc, quote=True)}"></iframe>'
            )
        if truncated:
            preview += (
                '<span class="attachment-preview-limit">'
                "Preview truncated. Open with the system app for the full file."
                "</span>"
            )
        return preview
    except (OSError, UnicodeDecodeError, csv.Error, ValueError) as error:
        return (
            '<span class="attachment-preview-error">'
            f"Could not preview attachment: {escape(str(error))}"
            "</span>"
        )


def _video_previews_to_markdown_links(html: str) -> str:
    html = _VIDEO_ATTACHMENT_HTML_PATTERN.sub(
        lambda match: (
            f'<a href="{match.group(1)}">{unescape(match.group(2))}</a>'
        ),
        html,
    )
    html = _ATTACHMENT_CARET_SLOT_PATTERN.sub(
        lambda match: match.group(1)
        .replace("&#8203;", "")
        .replace("&#x200b;", "")
        .replace("\u200b", ""),
        html,
    )
    return html.replace("\u200b", "")


def _search_snippet(markdown: str, query: str, limit: int = 100) -> str:
    rendered = MARKDOWN.render(markdown)
    text = unescape(re.sub(r"<[^>]*>", " ", rendered))
    text = " ".join(text.split())
    if not text:
        return "Title match"

    normalized_query = query.casefold()
    match_index = text.casefold().find(normalized_query)
    if match_index < 0:
        text = " ".join(markdown.split())
        match_index = text.casefold().find(normalized_query)
    start = max(0, match_index - 35) if match_index >= 0 else 0
    end = min(len(text), start + limit)
    if end - start < limit:
        start = max(0, end - limit)
    prefix = "…" if start else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _load_editor_html() -> str:
    resources = Path(__file__).parent / "resources"
    html = (resources / "editor.html").read_text(encoding="utf-8")
    attachment_icon = base64.b64encode(
        (resources / "icons" / "attach.svg").read_bytes()
    ).decode("ascii")
    return html.replace(
        "__ATTACHMENT_ICON_DATA_URI__",
        f"data:image/svg+xml;base64,{attachment_icon}",
    )


def _application_icon() -> QIcon:
    icon_path = Path(__file__).parent / "resources" / "icons" / "xreepad.ico"
    return QIcon(str(icon_path))


def _attachment_icon() -> QIcon:
    icon_path = Path(__file__).parent / "resources" / "icons" / "attach.svg"
    return QIcon(str(icon_path))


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

    @Slot(str, float, float, float, float)
    def previewVideo(
        self, target: str, x: float, y: float, width: float, height: float
    ) -> None:
        self.window._preview_video_link(target, x, y, width, height)

    @Slot(float, float, float, float)
    def videoOverlayGeometryChanged(
        self, x: float, y: float, width: float, height: float
    ) -> None:
        self.window._update_video_overlay_geometry(x, y, width, height)

    @Slot()
    def stopVideoPreview(self) -> None:
        self.window._stop_video_overlay()

    @Slot(str)
    def inlinePdfPreviewGeometryChanged(self, geometries_json: str) -> None:
        self.window._update_inline_pdf_preview_geometries(geometries_json)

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


class NoteTreeWidget(QTreeWidget):
    note_drop_requested = Signal(object, object, object)

    def __init__(self) -> None:
        super().__init__()
        self._dragged_note_id: str | None = None

    def startDrag(self, supported_actions: Qt.DropActions) -> None:
        item = self.currentItem()
        self._dragged_note_id = (
            str(item.data(0, NOTE_ID_ROLE)) if item is not None else None
        )
        super().startDrag(supported_actions)
        self._dragged_note_id = None

    def dropEvent(self, event: QDropEvent) -> None:
        note_id = self._dragged_note_id
        if note_id is None:
            event.ignore()
            return
        position = self.dropIndicatorPosition()
        target_item = self.itemAt(event.position().toPoint())
        target_id = (
            str(target_item.data(0, NOTE_ID_ROLE))
            if target_item is not None
            else None
        )
        self.note_drop_requested.emit(note_id, target_id, position)
        event.acceptProposedAction()


class NoteEditorView(QWebEngineView):
    files_dropped = Signal(list, float, float)

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)

    @staticmethod
    def _has_local_files(event: QDropEvent) -> bool:
        return any(url.isLocalFile() for url in event.mimeData().urls())

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._has_local_files(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._has_local_files(event):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        self._emit_drop(event, event.position())

    def _emit_drop(self, event: QDropEvent, position) -> None:
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if not paths:
            event.ignore()
            return
        self.files_dropped.emit(paths, position.x(), position.y())
        event.acceptProposedAction()


class VideoPreviewOverlay(QWidget):
    playback_error = Signal(str)
    close_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("videoPreviewOverlay")
        self.setStyleSheet("background: #0d1117;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.video = QVideoWidget(self)
        self.video.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
        layout.addWidget(self.video, 1)

        self.controls = QWidget(self)
        self.controls.setFixedHeight(38)
        self.controls.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.controls.setStyleSheet(
            "background: #161b22; color: #f0f6fc;"
            "QPushButton { color: #f0f6fc; background: #30363d; border: 0; "
            "padding: 4px 8px; }"
            "QLabel { color: #f0f6fc; }"
        )
        controls_layout = QHBoxLayout(self.controls)
        controls_layout.setContentsMargins(6, 3, 6, 3)
        controls_layout.setSpacing(6)
        self.play_button = QPushButton("Pause", self.controls)
        self.play_button.setFixedWidth(72)
        self.play_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPause)
        )
        self.play_button.setAccessibleName("Pause playback")
        self.play_button.setToolTip("Pause playback")
        self.position_slider = QSlider(Qt.Orientation.Horizontal, self.controls)
        self.position_slider.setRange(0, 0)
        self.position_slider.setAccessibleName("Seek")
        self.position_slider.setToolTip("Seek")
        self.time_label = QLabel("00:00/00:00", self.controls)
        self.time_label.setFixedWidth(92)
        volume_label = QLabel(self.controls)
        volume_label.setPixmap(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_MediaVolume
            ).pixmap(16, 16)
        )
        volume_label.setToolTip("Volume")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal, self.controls)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(60)
        self.volume_slider.setAccessibleName("Volume")
        self.volume_slider.setToolTip("Volume")
        close_button = QPushButton(self.controls)
        close_button.setFixedWidth(32)
        close_button.setIcon(
            self.style().standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton)
        )
        close_button.setAccessibleName("Hide video controls")
        close_button.setToolTip("Hide video controls")
        controls_layout.addWidget(self.play_button)
        controls_layout.addWidget(self.position_slider, 1)
        controls_layout.addWidget(self.time_label)
        controls_layout.addWidget(volume_label)
        controls_layout.addWidget(self.volume_slider)
        controls_layout.addWidget(close_button)
        layout.addWidget(self.controls)

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(self.volume_slider.value() / 100)
        self.volume_slider.valueChanged.connect(
            lambda value: self.audio.setVolume(value / 100)
        )
        self.player.setVideoOutput(self.video)
        self.player.durationChanged.connect(self._update_duration)
        self.player.positionChanged.connect(self._update_position)
        self.player.playbackStateChanged.connect(self._update_play_button)
        self.player.errorOccurred.connect(self._show_playback_error)
        self.position_slider.sliderMoved.connect(self.player.setPosition)
        self.play_button.clicked.connect(self._toggle_playback)
        close_button.clicked.connect(self.close_requested)
        self.hide()

    def set_video_geometry(
        self, x: float, y: float, width: float, height: float
    ) -> None:
        if not all(math.isfinite(value) for value in (x, y, width, height)):
            self.hide()
            return
        width = round(width)
        height = round(height)
        if width <= 0 or height <= 0:
            self.hide()
            return
        self.setGeometry(round(x), round(y), width, height)
        self.show()
        self.raise_()

    def play(self, path: Path) -> None:
        self.player.stop()
        self.player.setSource(QUrl.fromLocalFile(str(path)))
        self.play_button.setText("Pause")
        self.player.play()

    def stop(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())
        self.hide()

    @staticmethod
    def _format_time(milliseconds: int) -> str:
        minutes, seconds = divmod(milliseconds // 1000, 60)
        return f"{minutes:02d}:{seconds:02d}"

    def _update_duration(self, duration: int) -> None:
        self.position_slider.setRange(0, duration)
        self._update_time_label(self.player.position())

    def _update_position(self, position: int) -> None:
        if not self.position_slider.isSliderDown():
            self.position_slider.setValue(position)
        self._update_time_label(position)

    def _update_time_label(self, position: int) -> None:
        self.time_label.setText(
            f"{self._format_time(position)}/"
            f"{self._format_time(self.player.duration())}"
        )

    def _update_play_button(self, state: QMediaPlayer.PlaybackState) -> None:
        is_playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setText("Pause" if is_playing else "Play")
        self.play_button.setAccessibleName(
            "Pause playback" if is_playing else "Resume playback"
        )
        self.play_button.setToolTip(
            "Pause playback" if is_playing else "Resume playback"
        )
        self.play_button.setIcon(
            self.style().standardIcon(
                QStyle.StandardPixmap.SP_MediaPause
                if is_playing
                else QStyle.StandardPixmap.SP_MediaPlay
            )
        )

    def _toggle_playback(self) -> None:
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _show_playback_error(
        self, error: QMediaPlayer.Error, message: str
    ) -> None:
        if error != QMediaPlayer.Error.NoError:
            self.playback_error.emit(message or self.player.errorString())


class MainWindow(QMainWindow):
    def __init__(self, notebook_root: str | Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("XreePad")
        self.setWindowIcon(_application_icon())
        self.resize(1120, 760)

        self.store: NotebookStore | None = None
        self.notebook_path: Path | None = None
        self._inline_pdf_previews: dict[
            str, tuple[QPdfDocument, QPdfView]
        ] = {}
        self.current_note_id: str | None = None
        self.current_markdown = ""
        self.current_note_metadata: dict[str, object] = {}
        self._editor_focus_target = "other"
        self._editor_selection_in_table = False
        self._loading_tree = False
        self._editor_ready = False
        self._pending_editor_focus = False
        self._editor_html = _load_editor_html()
        self._video_overlay: VideoPreviewOverlay | None = None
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
                "file.save",
                "Save Note",
                self._save_note_now,
                shortcut="Ctrl+S",
            )
        )
        file_menu.addSeparator()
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
        edit_menu.addSeparator()
        edit_menu.addAction(
            self._create_action(
                "edit.find", "Find...", self._focus_search, shortcut="Ctrl+F"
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

        help_menu = self.menuBar().addMenu("&Help")
        help_menu.addAction(
            self._create_action(
                "help.about",
                "About XreePad...",
                self._show_about_dialog,
            )
        )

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

    def _focus_search(self) -> None:
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def _search_notes(self, query: str) -> None:
        term = query.strip()
        if self.store is None or not term:
            self.search_results.clear()
            self.navigation_stack.setCurrentWidget(self.tree)
            return

        try:
            matches = self.store.search_notes(term)
            if self.current_note_id is not None:
                current = self.store.get_note(self.current_note_id)
                if current is not None:
                    live_title = self.title_edit.text()
                    live_markdown = self.current_markdown
                    matches = [
                        note
                        for note in matches
                        if note["id"] != self.current_note_id
                    ]
                    normalized = term.casefold()
                    if (
                        normalized in live_title.casefold()
                        or normalized in live_markdown.casefold()
                    ):
                        matches.append(
                            {
                                "id": self.current_note_id,
                                "parent_id": current["parent_id"],
                                "title": live_title,
                                "markdown": live_markdown,
                            }
                        )
                        matches.sort(
                            key=lambda note: (
                                0
                                if normalized in str(note["title"]).casefold()
                                else 1,
                                str(note["title"]).casefold(),
                            )
                        )
        except (sqlite3.Error, ValueError) as error:
            self._show_error(f"Could not search notes: {error}")
            return

        self.search_results.clear()
        if not matches:
            empty_item = QListWidgetItem("No matching notes")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.search_results.addItem(empty_item)
        else:
            for note in matches:
                title = str(note["title"])
                markdown = str(note["markdown"])
                snippet = _search_snippet(markdown, term, limit=75)
                item = QListWidgetItem(f"{title}\n{snippet}")
                item.setSizeHint(QSize(0, 76))
                item.setToolTip(f"{title}\n{snippet}")
                item.setData(NOTE_ID_ROLE, str(note["id"]))
                self.search_results.addItem(item)
        self.search_results.setCurrentRow(-1)
        self.navigation_stack.setCurrentWidget(self.search_results)

    def _open_first_search_result(self) -> None:
        if self.search_results.count() > 0:
            self._open_search_result(self.search_results.item(0))

    def _open_search_result(self, item: QListWidgetItem) -> None:
        note_id = item.data(NOTE_ID_ROLE)
        if self.store is None or not note_id:
            return
        note_id = str(note_id)
        self._select_note(note_id)
        if self.current_note_id == note_id:
            self._refresh_tree(select_id=note_id)

    def _create_layout(self) -> None:
        self.tree = NoteTreeWidget()
        self.tree.setHeaderLabel("Notebook")
        self.tree.setMinimumWidth(220)
        self.tree.setDragEnabled(True)
        self.tree.setAcceptDrops(True)
        self.tree.setDropIndicatorShown(True)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.tree.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.tree.itemSelectionChanged.connect(self._tree_selection_changed)
        self.tree.itemChanged.connect(self._tree_item_changed)
        self.tree.note_drop_requested.connect(self._move_note_by_drop)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search notes...")
        self.search_edit.textChanged.connect(self._search_notes)
        self.search_edit.returnPressed.connect(self._open_first_search_result)

        self.search_results = QListWidget()
        self.search_results.setWordWrap(True)
        self.search_results.itemClicked.connect(self._open_search_result)
        self.search_results.itemActivated.connect(self._open_search_result)

        self.navigation_stack = QStackedWidget()
        self.navigation_stack.addWidget(self.tree)
        self.navigation_stack.addWidget(self.search_results)
        navigation_panel = QWidget()
        navigation_layout = QVBoxLayout(navigation_panel)
        navigation_layout.setContentsMargins(0, 0, 0, 0)
        navigation_layout.setSpacing(6)
        navigation_layout.addWidget(self.search_edit)
        navigation_layout.addWidget(self.navigation_stack, 1)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Note title")
        self.title_edit.setStyleSheet(
            "font-size: 20px; font-weight: 600; padding: 8px 10px;"
        )
        self.title_edit.textChanged.connect(self._schedule_save)

        self.editor = NoteEditorView()
        self.editor.setMinimumWidth(400)
        self.editor.files_dropped.connect(self._handle_editor_file_drop)
        self._video_overlay = VideoPreviewOverlay(self.editor)
        self._video_overlay.playback_error.connect(
            self._handle_video_playback_error
        )
        self._video_overlay.close_requested.connect(self._close_video_overlay)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.addWidget(self.title_edit)
        right_layout.addWidget(self.editor, 1)
        attachment_label = QLabel("Current note attachments")
        right_layout.addWidget(attachment_label)
        self.attachment_list = QListWidget()
        self.attachment_list.setIconSize(QSize(16, 16))
        self.attachment_list.setMinimumHeight(72)
        self.attachment_list.setMaximumHeight(150)
        self.attachment_list.setToolTip(
            "Double-click an attachment to open it with the system app."
        )
        self.attachment_list.itemDoubleClicked.connect(
            self._open_attachment_list_item
        )
        right_layout.addWidget(self.attachment_list)

        for watched in (
            self.tree,
            self.search_edit,
            self.search_results,
            self.title_edit,
            self.editor,
        ):
            watched.installEventFilter(self)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(navigation_panel)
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
            (watched is self.search_edit or watched is self.search_results)
            and event.type() == QEvent.Type.KeyPress
        ):
            if event.key() == Qt.Key.Key_Escape:
                self.search_edit.clear()
                self.tree.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
            if (
                watched is self.search_edit
                and event.key() == Qt.Key.Key_Down
                and self.search_results.count() > 0
                and self.navigation_stack.currentWidget() is self.search_results
            ):
                self.search_results.setCurrentRow(0)
                self.search_results.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return True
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
        self._stop_video_overlay()
        self._clear_inline_pdf_previews()
        try:
            new_store = NotebookStore(path)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(str(error))
            return
        previous_store = self.store
        if previous_store is not None:
            try:
                previous_store.cleanup_orphan_attachments()
            except (OSError, ValueError, sqlite3.Error) as error:
                self._show_error(f"Could not clean unused attachments: {error}")
        if previous_store is None or self.notebook_path != path:
            try:
                new_store.cleanup_orphan_attachments()
            except (OSError, ValueError, sqlite3.Error) as error:
                self._show_error(f"Could not clean unused attachments: {error}")
        self.store = new_store
        if previous_store is not None:
            previous_store.close()
        self.notebook_path = path
        self.current_note_id = None
        self.current_markdown = ""
        self.current_note_metadata = {}
        self._refresh_attachment_list()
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
            previous_markdown = self.current_markdown
            self.current_note_id = None
            self.current_markdown = ""
            self.current_note_metadata = {}
            self.title_edit.blockSignals(True)
            self.title_edit.clear()
            self.title_edit.blockSignals(False)
            self._send_current_document(previous_markdown)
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
        previous_markdown = (
            self.current_markdown if self.current_note_id is not None else None
        )
        note = self.store.get_note(note_id)
        if note is None:
            return
        self.current_note_id = note_id
        self.current_markdown = str(note["markdown"])
        self.current_note_metadata = dict(note["metadata"])
        self._refresh_attachment_list()
        self.title_edit.blockSignals(True)
        self.title_edit.setText(str(note["title"]))
        self.title_edit.blockSignals(False)
        self._send_current_document(previous_markdown)
        self._update_note_toolbar_state()

    def _update_note_toolbar_state(self) -> None:
        has_note = self.store is not None and self.current_note_id is not None
        self.actions["file.save"].setEnabled(has_note)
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

    def _move_note_by_drop(
        self, note_id: str, target_id: str | None, position: object
    ) -> None:
        if self.store is None or not self._save_current_note():
            return
        if note_id == target_id:
            return

        try:
            if position == QAbstractItemView.DropIndicatorPosition.OnItem:
                if target_id is None:
                    return
                parent_id = target_id
                index = sum(
                    1
                    for note in self.store.list_notes()
                    if note["parent_id"] == parent_id and note["id"] != note_id
                )
            elif position in {
                QAbstractItemView.DropIndicatorPosition.AboveItem,
                QAbstractItemView.DropIndicatorPosition.BelowItem,
            }:
                if target_id is None:
                    return
                target = self.store.get_note(target_id)
                if target is None:
                    raise KeyError(f"Note does not exist: {target_id}")
                parent_id = target["parent_id"]
                siblings = [
                    sibling
                    for sibling in self.store.list_siblings(target_id)
                    if sibling["id"] != note_id
                ]
                index = next(
                    i for i, sibling in enumerate(siblings) if sibling["id"] == target_id
                )
                if position == QAbstractItemView.DropIndicatorPosition.BelowItem:
                    index += 1
            elif position == QAbstractItemView.DropIndicatorPosition.OnViewport:
                parent_id = None
                index = sum(
                    1
                    for note in self.store.list_notes()
                    if note["parent_id"] is None and note["id"] != note_id
                )
            else:
                return

            changed = self.store.move_note_to(note_id, parent_id, index)
        except (KeyError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not move note: {error}")
            return
        if changed:
            QTimer.singleShot(0, lambda: self._refresh_tree(select_id=note_id))

    def _note_to_select_after_delete(
        self, deleted_note_id: str
    ) -> tuple[str | None, set[str]]:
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
        return (
            _note_id_to_select_after_delete(
                ordered_note_ids, deleted_note_id, deleted_subtree_ids
            ),
            deleted_subtree_ids,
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
        next_note_id, deleted_note_ids = self._note_to_select_after_delete(note_id)
        self._save_timer.stop()
        self._stop_video_overlay()
        self._clear_inline_pdf_previews()
        try:
            self.store.delete_note(note_id)
        except (KeyError, OSError, sqlite3.Error) as error:
            self._show_error(f"Could not delete note: {error}")
            self._send_current_document()
            return
        if self._editor_ready:
            self.editor.page().runJavaScript(
                "if (window.forgetNoteHistory) "
                f"window.forgetNoteHistory({json.dumps(sorted(deleted_note_ids))});"
            )
        self.current_note_id = None
        self.current_markdown = ""
        self._refresh_attachment_list()
        self.title_edit.clear()
        self._refresh_tree(select_id=next_note_id)
        if next_note_id is None:
            self._send_current_document()
        else:
            self._select_note(next_note_id)
        self._search_notes(self.search_edit.text())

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

    def _save_note_now(self) -> None:
        self._save_current_note()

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

    def _send_current_document(self, previous_markdown: str | None = None) -> None:
        if not self._editor_ready:
            return
        self._stop_video_overlay()
        self._clear_inline_pdf_previews()
        html = self._markdown_to_html(self.current_markdown)
        self._prepare_inline_pdf_previews(html)
        script = (
            "window.setDocument("
            + json.dumps(self.current_markdown)
            + ", "
            + json.dumps(html)
            + ", "
            + json.dumps(self.current_note_metadata)
            + ", "
            + json.dumps(self.current_note_id)
            + ", "
            + json.dumps(previous_markdown)
            + ");"
        )
        self.editor.page().runJavaScript(script)

    def _markdown_to_html(self, markdown: str) -> str:
        html = _markdown_to_html(markdown)
        store = self.store
        if store is None:
            return html

        def render_content(match: re.Match[str]) -> str:
            source, preview_kind = match.groups()
            stored_name = source[len(f"{ATTACHMENTS_DIRECTORY}/"):]
            try:
                path = store.attachment_path(stored_name)
            except ValueError as error:
                return (
                    '<span class="attachment-preview-error">'
                    f"Invalid attachment path: {escape(str(error))}"
                    "</span>"
                )
            return _render_inline_attachment_content(path, preview_kind)

        return _INLINE_ATTACHMENT_CONTENT_PATTERN.sub(render_content, html)

    def _prepare_inline_pdf_previews(self, html: str) -> None:
        store = self.store
        if store is None:
            return
        stages = dict.fromkeys(_PDF_PREVIEW_STAGE_PATTERN.findall(html))
        for preview_id, target in stages:
            stored_name = target[len(f"{ATTACHMENTS_DIRECTORY}/"):]
            try:
                path = store.attachment_path(stored_name)
            except ValueError as error:
                self._show_error(f"Invalid PDF attachment path: {error}")
                continue
            if not path.is_file():
                self._show_error(f"PDF attachment not found: {stored_name}")
                continue

            document = QPdfDocument(self)
            error = document.load(str(path))
            if error != QPdfDocument.Error.None_:
                document.close()
                document.deleteLater()
                self._show_error(
                    f"Could not preview {path.name}: PDF error {error.name}."
                )
                continue
            preview = QPdfView(self.editor)
            preview.setDocument(document)
            preview.setPageMode(QPdfView.PageMode.MultiPage)
            preview.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            preview.hide()
            self._inline_pdf_previews[preview_id] = (document, preview)

    def _clear_inline_pdf_previews(self) -> None:
        for document, preview in self._inline_pdf_previews.values():
            preview.hide()
            preview.deleteLater()
            document.close()
            document.deleteLater()
        self._inline_pdf_previews.clear()

    def _update_inline_pdf_preview_geometries(
        self, geometries_json: str
    ) -> None:
        try:
            geometries = json.loads(geometries_json)
        except json.JSONDecodeError as error:
            self._show_error(f"Could not position PDF previews: {error}")
            return
        if not isinstance(geometries, list):
            self._show_error("Could not position PDF previews: invalid geometry list.")
            return

        visible_targets: set[str] = set()
        for geometry in geometries:
            if not isinstance(geometry, dict):
                self._show_error(
                    "Could not position PDF previews: invalid geometry entry."
                )
                return
            target = geometry.get("target")
            if not isinstance(target, str) or target not in self._inline_pdf_previews:
                continue
            x_value = geometry.get("x")
            y_value = geometry.get("y")
            width_value = geometry.get("width")
            height_value = geometry.get("height")
            if not (
                isinstance(x_value, (int, float))
                and isinstance(y_value, (int, float))
                and isinstance(width_value, (int, float))
                and isinstance(height_value, (int, float))
            ):
                self._show_error(
                    "Could not position PDF preview: invalid dimensions."
                )
                return
            x, y, width, height = (
                float(x_value),
                float(y_value),
                float(width_value),
                float(height_value),
            )
            if not all(math.isfinite(value) for value in (x, y, width, height)):
                self._show_error("Could not position PDF preview: invalid dimensions.")
                return

            _, preview = self._inline_pdf_previews[target]
            visible_targets.add(target)
            if width <= 0 or height <= 0:
                preview.hide()
                continue
            preview.setGeometry(
                round(x), round(y), round(width), round(height)
            )
            preview.show()
            preview.raise_()

        for target, (_, preview) in self._inline_pdf_previews.items():
            if target not in visible_targets:
                preview.hide()

    def _html_to_markdown(self, html: str) -> str:
        html = _document_previews_to_markdown_links(html)
        html = _video_previews_to_markdown_links(html)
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
        self._refresh_attachment_list()

        snippet = _attachment_markdown(
            str(attachment["original_name"]),
            str(attachment["stored_name"]),
            str(attachment["content_type"]),
        )
        self.current_markdown = (
            self.current_markdown.rstrip() + ("\n\n" if self.current_markdown.strip() else "") + snippet
        )
        self._send_current_document()
        self._focus_editor_body()
        self._schedule_save()

    def _handle_editor_file_drop(
        self, paths: list[str], x: float, y: float
    ) -> None:
        if self.store is None or self.current_note_id is None:
            self._show_error("Select a note before attaching files.")
            return
        if not all(math.isfinite(value) for value in (x, y)):
            self._show_error("Could not attach files: invalid drop position.")
            return
        note_id = self.current_note_id
        position = json.dumps([x, y])
        self.editor.page().runJavaScript(
            "window.canInsertAttachmentsAt("
            + position
            + ");",
            lambda can_insert: self._insert_dropped_files(
                paths, note_id, x, y
            )
            if can_insert and self.current_note_id == note_id
            else self._show_error(
                "Drop files inside the active note's editable text."
            ),
        )

    def _insert_dropped_files(
        self, paths: list[str], note_id: str, x: float, y: float
    ) -> None:
        if self.store is None or self.current_note_id != note_id:
            self._show_error("The active note changed before files could be attached.")
            return

        inserted: list[dict[str, str]] = []
        failures: list[str] = []
        for source in paths:
            try:
                attachment = self.store.add_attachment(note_id, source)
                markdown = _attachment_markdown(
                    str(attachment["original_name"]),
                    str(attachment["stored_name"]),
                    str(attachment["content_type"]),
                )
                html = self._markdown_to_html(markdown)
                paragraph = re.fullmatch(r"<p>(.*?)</p>\s*", html, re.DOTALL)
                if paragraph is None:
                    raise ValueError("Could not render the attachment preview.")
                inserted.append({"html": paragraph.group(1)})
            except (OSError, ValueError, KeyError, sqlite3.Error) as error:
                failures.append(f"{source}: {error}")

        if inserted:
            self._prepare_inline_pdf_previews(
                "".join(attachment["html"] for attachment in inserted)
            )
            self._refresh_attachment_list()
            self.editor.page().runJavaScript(
                "window.insertDroppedAttachments("
                + json.dumps([x, y])
                + ", "
                + json.dumps(inserted)
                + ");"
            )
        if failures:
            self._show_error("Could not attach:\n" + "\n".join(failures))

    def _preview_video_link(
        self, target: str, x: float, y: float, width: float, height: float
    ) -> None:
        if self.store is None:
            return
        parsed = urlparse(target)
        relative = unquote(parsed.path)
        prefix = f"{ATTACHMENTS_DIRECTORY}/"
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
            or not relative.startswith(prefix)
        ):
            self._show_error("This video attachment link is not valid.")
            return
        stored_name = relative[len(prefix):]
        try:
            path = self.store.attachment_path(stored_name)
        except ValueError:
            self._show_error("This video attachment link is not valid.")
            return
        if path.suffix.casefold() not in _VIDEO_MIME_TYPES:
            self._show_error("This attachment format cannot be previewed as video.")
            return
        if not path.is_file():
            self._show_error(f"Attachment not found: {stored_name}")
            return
        if self._video_overlay is None:
            return
        self._video_overlay.set_video_geometry(x, y, width, height)
        self._video_overlay.play(path)

    def _update_video_overlay_geometry(
        self, x: float, y: float, width: float, height: float
    ) -> None:
        if self._video_overlay is not None:
            self._video_overlay.set_video_geometry(x, y, width, height)

    def _handle_video_playback_error(self, message: str) -> None:
        self._stop_video_overlay()
        self.editor.page().runJavaScript(
            "if (window.hideVideoOverlay) window.hideVideoOverlay();"
        )
        self._show_error(f"Could not play video: {message}")

    def _stop_video_overlay(self) -> None:
        if self._video_overlay is not None:
            self._video_overlay.stop()

    def _close_video_overlay(self) -> None:
        self._stop_video_overlay()
        self.editor.page().runJavaScript(
            "if (window.hideVideoOverlay) window.hideVideoOverlay();"
        )

    def _refresh_attachment_list(self) -> None:
        self.attachment_list.clear()
        if self.store is None or self.current_note_id is None:
            empty_item = QListWidgetItem("Select a note to see its attachments")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.attachment_list.addItem(empty_item)
            return
        try:
            attachments = self.store.list_attachments(self.current_note_id)
        except sqlite3.Error as error:
            self._show_error(f"Could not list note attachments: {error}")
            return
        if not attachments:
            empty_item = QListWidgetItem("No attachments in this note")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.attachment_list.addItem(empty_item)
            return
        for attachment in attachments:
            name = str(attachment["original_name"])
            item = QListWidgetItem(_attachment_icon(), name)
            item.setData(
                ATTACHMENT_NAME_ROLE,
                str(attachment["stored_name"]),
            )
            item.setToolTip(
                f"{name}\n"
                f"{attachment['file_size']} bytes\n"
                "Double-click to open with the system app."
            )
            self.attachment_list.addItem(item)

    def _open_attachment_list_item(self, item: QListWidgetItem) -> None:
        stored_name = item.data(ATTACHMENT_NAME_ROLE)
        if not isinstance(stored_name, str):
            self._show_error("This attachment list item is not valid.")
            return
        self._open_attachment_externally(stored_name)

    def _open_attachment_externally(self, stored_name: str) -> None:
        if self.store is None:
            return
        try:
            path = self.store.attachment_path(stored_name)
        except ValueError:
            self._show_error("This attachment path is not valid.")
            return
        if not path.is_file():
            self._show_error(f"Attachment not found: {stored_name}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self._show_error(f"Could not open attachment: {path.name}")

    def _open_link(self, target: str) -> None:
        parsed = urlparse(target)
        if parsed.scheme in {"http", "https", "mailto"}:
            if not QDesktopServices.openUrl(QUrl(target)):
                self._show_error(f"Could not open link: {target}")
            return
        if self.store is None:
            return
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            self._show_error("This attachment link is not valid.")
            return
        relative = unquote(parsed.path)
        prefix = f"{ATTACHMENTS_DIRECTORY}/"
        if not relative.startswith(prefix):
            return
        stored_name = relative[len(prefix):]
        self._open_attachment_externally(stored_name)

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

    def _show_about_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("About XreePad")
        dialog.setWindowIcon(_application_icon())
        dialog.setFixedWidth(390)
        layout = QVBoxLayout(dialog)

        header = QHBoxLayout()
        logo = QLabel(dialog)
        logo.setFixedSize(96, 96)
        logo.setPixmap(_application_icon().pixmap(QSize(88, 88)))
        header.addWidget(logo)

        description = QVBoxLayout()
        title = QLabel("XreePad", dialog)
        title.setStyleSheet("font-size: 24px; font-weight: 600;")
        tagline = QLabel("Local-first hierarchical notes.", dialog)
        tagline.setWordWrap(True)
        description.addWidget(title)
        description.addWidget(tagline)
        header.addLayout(description, 1)
        layout.addLayout(header)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def closeEvent(self, event) -> None:
        if not self._save_current_note():
            event.ignore()
            return
        self._stop_video_overlay()
        self._clear_inline_pdf_previews()
        if self.store is not None:
            try:
                self.store.cleanup_orphan_attachments()
            except (OSError, ValueError, sqlite3.Error) as error:
                self._show_error(f"Could not clean unused attachments: {error}")
            self.store.close()
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("XreePad")
    app.setOrganizationName("XreePad")
    app.setWindowIcon(_application_icon())
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
