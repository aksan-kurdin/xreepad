import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt

from xreepad.main import MainWindow


class MainWindowUiTests(unittest.TestCase):
    def test_last_active_note_is_remembered_per_notebook(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.settings = Mock()
        notebook_path = Path("C:/notebooks/example")
        notebook_key = str(notebook_path)
        window.settings.value.return_value = {
            notebook_key: "last-note",
            "C:/notebooks/other": "other-note",
        }

        self.assertEqual(
            MainWindow._last_active_note_id(window, notebook_path),
            "last-note",
        )

        MainWindow._remember_active_note(
            window,
            "new-note",
            notebook_path,
        )

        window.settings.setValue.assert_called_once_with(
            "lastActiveNotes",
            {
                notebook_key: "new-note",
                "C:/notebooks/other": "other-note",
            },
        )

    def test_new_note_from_clipboard_uses_first_nonempty_line_as_title(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.store = Mock()
        window.store.create_note.return_value = "created-note"
        window._save_current_note = Mock(return_value=True)
        window._show_error = Mock()
        window._finish_note_creation = Mock()
        clipboard = Mock()
        clipboard.text.return_value = "\n## Clipboard title\n\nNote body"

        with patch(
            "xreepad.main.QApplication.clipboard",
            return_value=clipboard,
        ):
            MainWindow._new_note_from_clipboard(window)

        window.store.create_note.assert_called_once_with(
            title="Clipboard title",
            markdown="\n## Clipboard title\n\nNote body",
        )
        window._finish_note_creation.assert_called_once_with("created-note")
        window._show_error.assert_not_called()

    def test_new_note_from_empty_clipboard_reports_error(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.store = Mock()
        window._save_current_note = Mock(return_value=True)
        window._show_error = Mock()
        clipboard = Mock()
        clipboard.text.return_value = " \n\t "

        with patch(
            "xreepad.main.QApplication.clipboard",
            return_value=clipboard,
        ):
            MainWindow._new_note_from_clipboard(window)

        window.store.create_note.assert_not_called()
        window._show_error.assert_called_once_with(
            "The clipboard does not contain any text."
        )

    def test_enter_from_title_focuses_editor_body(self) -> None:
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            with self.subTest(key=key):
                window = MainWindow.__new__(MainWindow)
                window.search_edit = object()
                window.search_results = object()
                window.editor = object()
                window.tree = object()
                window.title_edit = object()
                window._focus_editor_body = Mock()
                event = Mock()
                event.type.return_value = QEvent.Type.KeyPress
                event.key.return_value = key
                event.modifiers.return_value = Qt.KeyboardModifier.NoModifier

                handled = MainWindow.eventFilter(
                    window,
                    window.title_edit,
                    event,
                )

                self.assertTrue(handled)
                window._focus_editor_body.assert_called_once_with()
                event.accept.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
