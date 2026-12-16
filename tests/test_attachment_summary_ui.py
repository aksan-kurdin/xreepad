import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xreepad.attachment_question import AttachmentQuestionAnswer
from xreepad.main import MainWindow, _markdown_to_html
from xreepad.storage import NotebookStore


class AttachmentSummaryUiTests(unittest.TestCase):
    def test_worker_progress_updates_attachment_and_window_status(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window._is_active_summary_target = Mock(return_value=True)
        window._set_attachment_summary_status = Mock()
        window.statusBar = Mock(return_value=Mock())
        message = "Text ready in 1.2 seconds; generating summary with Ollama..."

        window._attachment_ai_progress(
            "Notebook",
            "note-id",
            "recording.mp4",
            "summary",
            0,
            message,
        )

        window._set_attachment_summary_status.assert_called_once_with(
            "recording.mp4",
            "generating",
            message,
        )
        window.statusBar.return_value.showMessage.assert_called_once_with(message)

    def test_summary_completion_keeps_result_inline_without_a_message_box(
        self,
    ) -> None:
        window = MainWindow.__new__(MainWindow)
        window._save_attachment_summary_result = Mock()
        window.statusBar = Mock(return_value=Mock())

        with patch.object(MainWindow, "_show_attachment_summary_result") as show:
            window._attachment_summary_completed(
                "Notebook",
                "note-id",
                "recording.mp4",
                "qwen3:4b",
                "Time taken: 3.2 seconds\n\nSummary",
            )

        window._save_attachment_summary_result.assert_called_once()
        show.assert_not_called()

    def test_clearing_summary_removes_persisted_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            notebook_path = Path(temporary) / "Notebook"
            store = NotebookStore(notebook_path)
            note_id = store.create_note("Source note")
            source = Path(temporary) / "report.pdf"
            source.write_bytes(b"PDF attachment")
            attachment = store.add_attachment(note_id, source)
            store.update_note_metadata(
                note_id,
                {
                    "attachment_summaries": {
                        attachment["stored_name"]: "Old summary",
                    },
                },
            )
            window = MainWindow.__new__(MainWindow)
            window.store = store
            window.current_note_id = note_id
            window.current_note_metadata = {
                "attachment_summaries": {
                    attachment["stored_name"]: "Old summary",
                },
            }
            window._send_current_document = Mock()

            try:
                window._clear_attachment_summary_result(
                    note_id,
                    attachment["stored_name"],
                )
                saved_note = store.get_note(note_id)
            finally:
                store.close()

        self.assertNotIn("attachment_summaries", saved_note["metadata"])
        self.assertEqual(window.current_note_metadata, {})
        window._send_current_document.assert_called_once_with()

    def test_summary_is_displayed_in_attachment_card_and_escaped(self) -> None:
        markdown = "[report](attachments/report.pdf)"

        html = _markdown_to_html(
            markdown,
            {"report.pdf": "Key point [PDF page 2]\n<script>unsafe</script>"},
        )

        self.assertIn(
            '<button class="attachment-summary-generate" '
            'data-attachment-path="attachments/report.pdf" '
            'data-has-summary="true" type="button">Regenerate summary</button>',
            html,
        )
        self.assertIn(
            "Key point [PDF page 2]\n&lt;script&gt;unsafe&lt;/script&gt;",
            html,
        )
        self.assertIn('contenteditable="false"', html)
        self.assertNotIn("<script>unsafe</script>", html)
        self.assertLess(
            html.index("Open with system app"),
            html.index("Regenerate summary"),
        )
        self.assertLess(
            html.index("Regenerate summary"),
            html.index("Key point [PDF page 2]"),
        )

    def test_summary_ui_does_not_change_attachment_markdown(self) -> None:
        markdown = "[report](attachments/report.pdf)"
        html = _markdown_to_html(
            markdown,
            {"report.pdf": "Key point [PDF page 2]"},
        )
        window = MainWindow.__new__(MainWindow)

        self.assertEqual(window._html_to_markdown(html), markdown)

    def test_video_ai_controls_render_saved_results_and_round_trip(self) -> None:
        markdown = "[clip](attachments/recording.mp4)"
        html = _markdown_to_html(
            markdown,
            {"recording.mp4": "Summary <script>unsafe</script>"},
            {
                "recording.mp4": AttachmentQuestionAnswer(
                    question="What was said?",
                    answer="Hello [00:01-00:02] <script>unsafe</script>",
                    found=True,
                    source_labels=("00:01-00:02",),
                    elapsed_seconds=61.3,
                )
            },
        )
        window = MainWindow.__new__(MainWindow)

        self.assertIn(
            '<button class="attachment-summary-generate" '
            'data-attachment-path="attachments/recording.mp4" '
            'data-has-summary="true" type="button">Regenerate summary</button>',
            html,
        )
        self.assertIn("Summary &lt;script&gt;unsafe&lt;/script&gt;", html)
        self.assertIn(
            "Time taken: 1 minute 1.3 seconds\n"
            "Question: What was said?\n"
            "Answer: Hello [00:01-00:02] &lt;script&gt;unsafe&lt;/script&gt;",
            html,
        )
        self.assertEqual(window._html_to_markdown(html), markdown)

    def test_summary_action_exists_before_a_summary_is_generated(self) -> None:
        html = _markdown_to_html("[notes](attachments/notes.txt)")

        self.assertIn(">Generate summary</button>", html)
        self.assertIn('class="attachment-summary-status" hidden></span>', html)
        self.assertNotIn('class="attachment-summary-box"', html)

    def test_regenerated_summary_overwrites_persisted_attachment_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            notebook_path = Path(temporary) / "Notebook"
            store = NotebookStore(notebook_path)
            note_id = store.create_note("Source note")
            source = Path(temporary) / "report.pdf"
            source.write_bytes(b"PDF attachment")
            attachment = store.add_attachment(note_id, source)
            window = MainWindow.__new__(MainWindow)
            window.store = store
            window.notebook_path = notebook_path.resolve()
            window.current_note_id = note_id
            window.current_note_metadata = {}
            window._send_current_document = Mock()

            try:
                window._save_attachment_summary_result(
                    notebook_path,
                    note_id,
                    attachment["stored_name"],
                    "Original [PDF page 1]",
                )
                window._save_attachment_summary_result(
                    notebook_path,
                    note_id,
                    attachment["stored_name"],
                    "Updated [PDF page 1]",
                )
                saved_note = store.get_note(note_id)
            finally:
                store.close()

        self.assertEqual(
            saved_note["metadata"]["attachment_summaries"],
            {attachment["stored_name"]: "Updated [PDF page 1]"},
        )
        self.assertEqual(window._send_current_document.call_count, 2)
