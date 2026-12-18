import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt

from xreepad.main import MainWindow, _read_gpl_license


class MainWindowUiTests(unittest.TestCase):
    def test_reset_editor_zoom_restores_one_hundred_percent(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.editor = Mock()

        MainWindow._reset_editor_zoom(window)

        window.editor.setZoomFactor.assert_called_once_with(1.0)

    def test_image_resize_persists_width_without_dropping_other_metadata(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.current_note_id = "note-id"
        window.current_note_metadata = {}
        window.store = Mock()
        window.store.get_note.return_value = {
            "metadata": {"table_widths": [[120, 240]]},
        }
        window.store.list_attachments.return_value = [
            {"stored_name": "photo.png", "content_type": "image/png"},
        ]
        window._show_error = Mock()

        MainWindow._update_image_width(window, "note-id", "photo.png", 320)

        expected_metadata = {
            "table_widths": [[120, 240]],
            "image_widths": {"photo.png": 320},
        }
        window.store.update_note_metadata.assert_called_once_with(
            "note-id",
            expected_metadata,
        )
        self.assertEqual(window.current_note_metadata, expected_metadata)
        window._show_error.assert_not_called()

    def test_attachment_display_mode_persists_and_renders_again(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.current_note_id = "note-id"
        window.current_note_metadata = {}
        window.store = Mock()
        window.store.get_note.return_value = {
            "metadata": {"table_widths": [[120, 240]]},
        }
        window.store.list_attachments.return_value = [
            {"stored_name": "photo.png", "content_type": "image/png"},
        ]
        window._show_error = Mock()
        window._send_current_document = Mock()

        MainWindow._update_attachment_display_mode(
            window,
            "note-id",
            "photo.png",
            "hidden",
        )

        expected_metadata = {
            "table_widths": [[120, 240]],
            "attachment_display_modes": {"photo.png": "hidden"},
        }
        window.store.update_note_metadata.assert_called_once_with(
            "note-id",
            expected_metadata,
        )
        self.assertEqual(window.current_note_metadata, expected_metadata)
        window._send_current_document.assert_called_once_with()
        window._show_error.assert_not_called()

    def test_gpl_v3_license_is_bundled_with_the_app(self) -> None:
        root_license = Path(__file__).resolve().parents[1] / "LICENSE"
        bundled_license = _read_gpl_license()

        self.assertEqual(
            bundled_license,
            root_license.read_text(encoding="utf-8"),
        )
        self.assertIn("GNU GENERAL PUBLIC LICENSE", bundled_license)
        self.assertIn("Version 3, 29 June 2007", bundled_license)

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
