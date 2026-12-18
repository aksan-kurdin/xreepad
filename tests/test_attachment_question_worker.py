import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xreepad.attachment_question import AttachmentQuestionAnswer
from xreepad.attachment_text import AttachmentTextSegment
from xreepad.main import (
    AttachmentAiWorker,
    MainWindow,
    _extract_attachment_question_segments,
    _format_elapsed_time,
)


class AttachmentQuestionWorkerTests(unittest.TestCase):
    def test_close_event_terminates_running_ai_worker_before_accepting_close(self) -> None:
        window = MainWindow.__new__(MainWindow)
        worker = Mock()
        worker.isRunning.return_value = True
        window._attachment_ai_worker = worker
        window._save_current_note = Mock(return_value=True)
        window._stop_video_overlay = Mock()
        window._clear_inline_pdf_previews = Mock()
        window.store = None
        event = Mock()

        window.closeEvent(event)

        self.assertEqual(
            worker.mock_calls,
            [
                unittest.mock.call.isRunning(),
                unittest.mock.call.terminate(),
                unittest.mock.call.wait(),
            ],
        )
        self.assertIsNone(window._attachment_ai_worker)
        event.accept.assert_called_once_with()
        event.ignore.assert_not_called()

    def test_formats_elapsed_time_for_seconds_minutes_and_hours(self) -> None:
        self.assertEqual(_format_elapsed_time(4.26), "4.3 seconds")
        self.assertEqual(_format_elapsed_time(61.3), "1 minute 1.3 seconds")
        self.assertEqual(
            _format_elapsed_time(3661.3),
            "1 hour 1 minute 1.3 seconds",
        )

    def test_worker_puts_elapsed_time_at_the_start_of_summary(self) -> None:
        worker = AttachmentAiWorker(
            Path("Notebook"),
            "note-id",
            "recording.mp4",
            Path("recording.mp4"),
            "qwen3:4b",
            "summary",
            None,
            0,
        )
        summary_ready = Mock()
        progress = Mock()
        worker.summary_ready.connect(summary_ready)
        worker.progress.connect(progress)

        with (
            patch(
                "xreepad.main.time.perf_counter",
                side_effect=[10.0, 10.0, 10.5, 10.5, 12.0, 12.34],
            ),
            patch("xreepad.main.OllamaProvider") as provider_type,
            patch(
                "xreepad.main.extract_attachment_text",
                return_value=[AttachmentTextSegment("Transcript", "time", 0, 1)],
            ),
            patch("xreepad.main.summarize_attachment", return_value="Video summary"),
        ):
            worker.run()

        provider_type.assert_called_once_with(
            "qwen3:4b",
            timeout_seconds=900,
        )
        self.assertEqual(summary_ready.call_args.args[-1], (
            "Time taken: 2.3 seconds (extraction: 0.5 seconds; "
            "Ollama: 1.5 seconds)\n\nVideo summary"
        ))
        self.assertIn("Transcribing recording.mp4 with Whisper...", [
            call.args[-1] for call in progress.call_args_list
        ])
        self.assertIn(
            "Text ready in 0.5 seconds; generating summary with Ollama...",
            [call.args[-1] for call in progress.call_args_list],
        )

    def test_worker_attaches_elapsed_time_to_question_answer(self) -> None:
        worker = AttachmentAiWorker(
            Path("Notebook"),
            "note-id",
            "recording.mp4",
            Path("recording.mp4"),
            "qwen3:4b",
            "question",
            None,
            0,
            "What was said?",
        )
        question_ready = Mock()
        worker.question_ready.connect(question_ready)
        answer = AttachmentQuestionAnswer(
            question="What was said?",
            answer="Hello [00:01-00:02]",
            found=True,
            source_labels=("00:01-00:02",),
        )

        with (
            patch(
                "xreepad.main.time.perf_counter",
                side_effect=[10.0, 10.0, 11.0, 11.0, 12.0, 12.5],
            ),
            patch("xreepad.main.OllamaProvider"),
            patch(
                "xreepad.main.extract_attachment_text",
                return_value=[AttachmentTextSegment("Transcript", "time", 0, 1)],
            ),
            patch("xreepad.main.answer_attachment_question", return_value=answer),
        ):
            worker.run()

        self.assertEqual(question_ready.call_args.args[-1].elapsed_seconds, 2.5)
        self.assertEqual(
            question_ready.call_args.args[-1].extraction_elapsed_seconds,
            1.0,
        )
        self.assertEqual(
            question_ready.call_args.args[-1].generation_elapsed_seconds,
            1.0,
        )

    def test_extracts_available_sources_and_reports_unreadable_or_empty_files(
        self,
    ) -> None:
        segment = AttachmentTextSegment(
            text="Storage is encrypted at rest.",
            source_type="line",
            source_start=3,
            source_end=3,
        )
        sources = (
            ("Attachment 1: broken.pdf", Path("broken.pdf")),
            ("Attachment 2: notes.txt", Path("notes.txt")),
            ("Attachment 3: empty.csv", Path("empty.csv")),
        )

        with patch(
            "xreepad.main.extract_attachment_text",
            side_effect=[
                ValueError("PDF text could not be extracted."),
                [segment],
                [],
            ],
        ) as extract:
            segments, warnings = _extract_attachment_question_segments(
                sources,
                transcription_model="small",
                transcription_language="id",
                ocr_language="ind",
            )

        self.assertEqual(extract.call_count, 3)
        self.assertEqual(
            extract.call_args_list[1].kwargs,
            {
                "transcription_model": "small",
                "transcription_language": "id",
                "ocr_language": "ind",
            },
        )
        self.assertEqual(
            [item.source_label for item in segments],
            ["Attachment 2: notes.txt - line 3"],
        )
        self.assertEqual(
            warnings,
            (
                "Attachment 1: broken.pdf: PDF text could not be extracted.",
                "Attachment 3: empty.csv: No extractable text was found.",
            ),
        )


if __name__ == "__main__":
    unittest.main()
