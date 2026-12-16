import csv
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xreepad.attachment_text import (
    AttachmentTextExtractionError,
    available_tesseract_languages,
    extract_attachment_text,
)


def _write_text_pdf(path: Path, page_texts: list[str]) -> None:
    objects = [
        (
            f"<< /Type /Catalog /Pages 2 0 R >>".encode(),
            f"<< /Type /Pages /Kids "
            f"[{' '.join(f'{3 + index * 2} 0 R' for index in range(len(page_texts)))}] "
            f"/Count {len(page_texts)} >>".encode(),
        )
    ]
    pdf_objects = [objects[0][0], objects[0][1]]
    font_id = 3 + len(page_texts) * 2
    for index, text in enumerate(page_texts):
        page_id = 3 + index * 2
        content_id = page_id + 1
        escaped_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content = (
            f"BT /F1 12 Tf 72 720 Td ({escaped_text}) Tj ET".encode("ascii")
        )
        pdf_objects.extend(
            [
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode(),
                f"<< /Length {len(content)} >>\nstream\n".encode()
                + content
                + b"\nendstream",
            ]
        )
    pdf_objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    )

    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for object_id, body in enumerate(pdf_objects, start=1):
        offsets.append(len(data))
        data.extend(f"{object_id} 0 obj\n".encode() + body + b"\nendobj\n")
    xref_offset = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode()
    )
    path.write_bytes(data)


class AttachmentTextExtractionTests(unittest.TestCase):
    def test_text_and_markdown_segments_keep_source_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            text_path = root / "notes.txt"
            markdown_path = root / "guide.markdown"
            text_path.write_text("\ufefffirst line\n\nthird line\n", encoding="utf-8")
            markdown_path.write_text("# Heading\n\nBody", encoding="utf-8")

            text_segments = extract_attachment_text(text_path)
            markdown_segments = extract_attachment_text(markdown_path)

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in text_segments],
            [("first line", "line 1"), ("third line", "line 3")],
        )
        self.assertEqual(
            [(segment.text, segment.source_label) for segment in markdown_segments],
            [("# Heading", "line 1"), ("Body", "line 3")],
        )

    def test_csv_rows_include_headers_and_multiline_source_ranges(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "records.csv"
            with path.open("w", encoding="utf-8", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(["Name", "Notes"])
                writer.writerow(["Alice", "first line\nsecond line"])
                writer.writerow(["Bob", "done"])

            segments = extract_attachment_text(path)

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in segments],
            [
                ("Name: Alice | Notes: first line\nsecond line",
                 "CSV row 2 (lines 2-3)"),
                ("Name: Bob | Notes: done", "CSV row 3 (line 4)"),
            ],
        )

    def test_pdf_segments_are_cited_by_page(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "report.pdf"
            _write_text_pdf(path, ["First page", "Second page"])

            segments = extract_attachment_text(path)

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in segments],
            [("First page", "PDF page 1"), ("Second page", "PDF page 2")],
        )

    def test_scanned_pdf_uses_local_tesseract_and_keeps_page_citation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "scanned.pdf"
            _write_text_pdf(path, [""])
            result = CompletedProcess(
                args=["tesseract"],
                returncode=0,
                stdout=b"Recognized scanned text\n",
                stderr=b"",
            )

            with (
                patch.dict(
                    "os.environ",
                    {
                        "XREEPAD_TESSERACT_CMD": "tesseract",
                        "XREEPAD_OCR_LANGUAGE": "eng",
                    },
                ),
                patch("xreepad.attachment_text.shutil.which", return_value="tesseract"),
                patch("xreepad.attachment_text.subprocess.run", return_value=result) as run,
            ):
                segments = extract_attachment_text(path, ocr_language="ind")

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in segments],
            [("Recognized scanned text", "PDF page 1")],
        )
        self.assertEqual(run.call_args.kwargs["input"][:8], b"\x89PNG\r\n\x1a\n")
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-l") + 1], "ind")

    def test_lists_installed_tesseract_languages(self) -> None:
        result = CompletedProcess(
            args=["tesseract", "--list-langs"],
            returncode=0,
            stdout=(
                b'List of available languages in "tessdata/" (2):\n'
                b"eng\nind\n"
            ),
            stderr=b"",
        )

        with (
            patch("xreepad.attachment_text.shutil.which", return_value="tesseract"),
            patch("xreepad.attachment_text.subprocess.run", return_value=result),
        ):
            languages = available_tesseract_languages()

        self.assertEqual(languages, ("eng", "ind"))

    def test_mixed_pdf_ocr_extracts_only_pages_without_digital_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "mixed.pdf"
            _write_text_pdf(path, ["Digital page", ""])
            result = CompletedProcess(
                args=["tesseract"],
                returncode=0,
                stdout=b"Scanned page\n",
                stderr=b"",
            )

            with (
                patch.dict(
                    "os.environ",
                    {
                        "XREEPAD_TESSERACT_CMD": "tesseract",
                        "XREEPAD_OCR_LANGUAGE": "eng",
                    },
                ),
                patch("xreepad.attachment_text.shutil.which", return_value="tesseract"),
                patch("xreepad.attachment_text.subprocess.run", return_value=result) as run,
            ):
                segments = extract_attachment_text(path)

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in segments],
            [
                ("Digital page", "PDF page 1"),
                ("Scanned page", "PDF page 2"),
            ],
        )
        self.assertEqual(run.call_count, 1)

    def test_media_transcription_cites_time_ranges_and_reports_missing_engine(self) -> None:
        class FakeModel:
            def transcribe(
                self,
                audio: str,
                *,
                vad_filter: bool,
                language: str | None = None,
            ):
                self.audio = audio
                self.vad_filter = vad_filter
                self.language = language
                return (
                    iter(
                        [
                            SimpleNamespace(
                                start=62.1,
                                end=64.5,
                                text="  Storage is encrypted. ",
                            )
                        ]
                    ),
                    object(),
                )

        model = FakeModel()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "meeting.wav"
            path.write_bytes(b"audio")
            with patch(
                "xreepad.attachment_text._load_whisper_model",
                return_value=model,
            ) as load_model:
                segments = extract_attachment_text(
                    path,
                    transcription_language="id",
                )
            self.assertEqual(model.audio, str(path.resolve()))
            self.assertTrue(model.vad_filter)
            self.assertEqual(model.language, "id")
            load_model.assert_called_once_with("base")

            with patch(
                "xreepad.attachment_text.import_module",
                side_effect=ModuleNotFoundError(
                    "No module named 'faster_whisper'",
                    name="faster_whisper",
                ),
            ):
                with self.assertRaisesRegex(
                    AttachmentTextExtractionError, "optional faster-whisper package"
                ):
                    extract_attachment_text(path)

        self.assertEqual(
            [(segment.text, segment.source_label) for segment in segments],
            [("Storage is encrypted.", "01:02-01:05")],
        )

    def test_whisper_download_failure_is_reported_as_an_extraction_error(self) -> None:
        class ModelDownloadError(Exception):
            pass

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "meeting.wav"
            path.write_bytes(b"audio")
            model_module = SimpleNamespace(
                WhisperModel=Mock(side_effect=ModelDownloadError("offline"))
            )
            with patch(
                "xreepad.attachment_text.import_module",
                return_value=model_module,
            ):
                with self.assertRaisesRegex(
                    AttachmentTextExtractionError,
                    "Could not load the local Whisper model 'base': offline",
                ):
                    extract_attachment_text(path)

    def test_scanned_pdf_and_unsupported_files_report_clear_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scanned_pdf = root / "scanned.pdf"
            _write_text_pdf(scanned_pdf, [""])
            unsupported_file = root / "archive.zip"
            unsupported_file.write_bytes(b"archive")

            with patch("xreepad.attachment_text.shutil.which", return_value=None):
                with self.assertRaisesRegex(
                    AttachmentTextExtractionError, "scanned PDFs require OCR"
                ):
                    extract_attachment_text(scanned_pdf)
            with self.assertRaisesRegex(
                AttachmentTextExtractionError, "not supported"
            ):
                extract_attachment_text(unsupported_file)
