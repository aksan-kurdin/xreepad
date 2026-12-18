from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from xreepad.attachment_question import AttachmentQuestionAnswer
from xreepad.main import MainWindow, _markdown_to_html


class AttachmentQuestionUiTests(unittest.TestCase):
    def test_video_question_completion_renders_inline_without_a_message_box(
        self,
    ) -> None:
        window = MainWindow.__new__(MainWindow)
        window._is_active_question_target = MagicMock(return_value=True)
        window._attachment_qa_results = {}
        window._send_current_document = MagicMock()
        window.statusBar = MagicMock(return_value=MagicMock())
        answer = AttachmentQuestionAnswer(
            question="What was said?",
            answer="Hello [00:01-00:02]",
            found=True,
            source_labels=("00:01-00:02",),
            elapsed_seconds=2.5,
        )

        with patch("xreepad.main.QMessageBox") as message_box:
            window._attachment_question_completed(
                "Notebook",
                "note-id",
                "recording.mp4",
                "qwen3:4b",
                1,
                answer,
            )

        self.assertEqual(window._attachment_qa_results["recording.mp4"], answer)
        window._send_current_document.assert_called_once_with()
        message_box.assert_not_called()

    def test_asking_clears_previous_result_even_when_question_is_empty(
        self,
    ) -> None:
        window = MainWindow.__new__(MainWindow)
        window._attachment_qa_results = {
            "recording.mp4": AttachmentQuestionAnswer(
                question="Previous question",
                answer="Previous answer",
                found=True,
                source_labels=("00:01-00:02",),
            )
        }
        window._set_attachment_question_status = MagicMock()

        window._ask_attachment_question("recording.mp4", " ")

        self.assertNotIn("recording.mp4", window._attachment_qa_results)
        window._set_attachment_question_status.assert_called_once()

    def test_ollama_model_uses_installed_preference_without_prompt(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.settings = MagicMock()
        window.settings.value.return_value = "model-b"

        with (
            patch("xreepad.main.OllamaProvider") as provider_type,
            patch(
                "xreepad.main.QInputDialog.getItem",
            ) as get_item,
        ):
            provider_type.return_value.list_models.return_value = [
                "model-a",
                "model-b",
            ]
            selected = window._select_ollama_model()

        self.assertEqual(selected, "model-b")
        get_item.assert_not_called()

    def test_ollama_model_prompts_and_saves_when_preference_is_missing(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.settings = MagicMock()
        window.settings.value.return_value = ""

        with (
            patch("xreepad.main.OllamaProvider") as provider_type,
            patch(
                "xreepad.main.QInputDialog.getItem",
                return_value=("model-b", True),
            ) as get_item,
            patch.object(MainWindow, "_show_error") as show_error,
        ):
            provider_type.return_value.list_models.return_value = [
                "model-a",
                "model-b",
            ]
            selected = window._select_ollama_model()

        self.assertEqual(selected, "model-b")
        window.settings.setValue.assert_called_once_with(
            "ai/ollamaModel",
            "model-b",
        )
        get_item.assert_called_once()
        show_error.assert_not_called()

    def test_ollama_model_explains_when_no_models_are_installed(self) -> None:
        window = MainWindow.__new__(MainWindow)
        with (
            patch("xreepad.main.OllamaProvider") as provider_type,
            patch.object(MainWindow, "_show_error") as show_error,
        ):
            provider_type.return_value.list_models.return_value = []

            selected = window._select_ollama_model()

        self.assertIsNone(selected)
        show_error.assert_called_once()
        self.assertIn("ollama pull qwen3:4b", show_error.call_args.args[0])

    def test_ollama_model_requires_a_valid_preference(self) -> None:
        window = MainWindow.__new__(MainWindow)
        window.settings = MagicMock()
        window.settings.value.return_value = "model-not-installed"
        with (
            patch("xreepad.main.OllamaProvider") as provider_type,
            patch.object(MainWindow, "_show_error") as show_error,
        ):
            provider_type.return_value.list_models.return_value = ["model-a"]

            selected = window._select_ollama_model()

        self.assertIsNone(selected)
        show_error.assert_called_once()
        self.assertIn("Edit > Preferences", show_error.call_args.args[0])

    def test_saved_transcription_and_ocr_preferences_are_used(self) -> None:
        window = MainWindow.__new__(MainWindow)
        values = {
            "ai/whisperModel": "small",
            "ai/whisperLanguage": "id",
            "ai/ocrLanguage": "eng+ind",
        }
        window.settings = MagicMock()
        window.settings.value.side_effect = lambda key, default="", **kwargs: (
            values.get(key, default)
        )
        video_path = Path("recording.mp4")

        model = window._transcription_model_for_sources((video_path,))
        language_valid, language = window._transcription_language_for_sources(
            (video_path,)
        )

        self.assertEqual(model, "small")
        self.assertTrue(language_valid)
        self.assertEqual(language, "id")
        self.assertEqual(window._selected_ocr_language(), "eng+ind")

    def test_question_controls_and_result_are_escaped(self) -> None:
        markdown = "[report](attachments/report.pdf)"

        html = _markdown_to_html(
            markdown,
            attachment_qa_results={
                "report.pdf": AttachmentQuestionAnswer(
                    question="What is the <topic>?",
                    answer="Use [PDF page 2] <script>unsafe</script>",
                    found=True,
                    source_labels=("PDF page 2",),
                    elapsed_seconds=4.2,
                    extraction_elapsed_seconds=1.4,
                    generation_elapsed_seconds=2.8,
                )
            },
        )

        self.assertIn(
            '<textarea class="attachment-qa-input" '
            'placeholder="Ask about this attachment..."></textarea>',
            html,
        )
        self.assertIn(">Ask</button>", html)
        self.assertIn(
            "Time taken: 4.2 seconds (extraction: 1.4 seconds; "
            "Ollama: 2.8 seconds)\n"
            "Question: What is the &lt;topic&gt;?\n"
            "Answer: Use [PDF page 2] &lt;script&gt;unsafe&lt;/script&gt;",
            html,
        )
        self.assertNotIn("<script>unsafe</script>", html)

    def test_question_ui_does_not_change_attachment_markdown(self) -> None:
        markdown = "[report](attachments/report.pdf)"
        html = _markdown_to_html(
            markdown,
            attachment_qa_results={
                "report.pdf": AttachmentQuestionAnswer(
                    question="What is it?",
                    answer="A report [PDF page 2]",
                    found=True,
                    source_labels=("PDF page 2",),
                )
            },
        )
        window = MainWindow.__new__(MainWindow)

        self.assertEqual(window._html_to_markdown(html), markdown)


if __name__ == "__main__":
    unittest.main()
