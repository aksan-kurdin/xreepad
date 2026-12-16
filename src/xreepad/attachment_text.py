from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from typing import Literal, Protocol, cast

from PySide6.QtCore import QBuffer, QIODevice, QSize
from PySide6.QtPdf import QPdfDocument


class _WhisperSegment(Protocol):
    start: float
    end: float
    text: str


class _WhisperModel(Protocol):
    def transcribe(
        self,
        audio: str,
        *,
        vad_filter: bool,
        language: str | None = None,
    ) -> tuple[Iterable[_WhisperSegment], object]: ...


@dataclass(frozen=True)
class AttachmentTextSegment:
    text: str
    source_type: Literal["page", "line", "row", "time"]
    source_start: int
    source_end: int
    record_number: int | None = None
    source_name: str | None = None

    @property
    def source_label(self) -> str:
        if self.source_type == "page":
            label = f"PDF page {self.source_start}"
        elif self.source_type == "line":
            if self.source_start == self.source_end:
                label = f"line {self.source_start}"
            else:
                label = f"lines {self.source_start}-{self.source_end}"
        elif self.source_type == "time":
            label = (
                f"{_format_timestamp(self.source_start)}-"
                f"{_format_timestamp(self.source_end)}"
            )
        elif self.source_start == self.source_end:
            label = f"CSV row {self.record_number} (line {self.source_start})"
        else:
            label = (
                f"CSV row {self.record_number} "
                f"(lines {self.source_start}-{self.source_end})"
            )
        if self.source_name:
            safe_name = " ".join(self.source_name.split())
            safe_name = safe_name.replace("[", "(").replace("]", ")")
            return f"{safe_name} - {label}" if safe_name else label
        return label


class AttachmentTextExtractionError(ValueError):
    """Raised when an attachment cannot be converted into searchable text."""


MEDIA_ATTACHMENT_SUFFIXES = frozenset(
    {
        ".aac",
        ".avi",
        ".flac",
        ".m4a",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp3",
        ".mp4",
        ".mpeg",
        ".mpg",
        ".oga",
        ".ogg",
        ".ogv",
        ".opus",
        ".wav",
        ".webm",
        ".wma",
        ".wmv",
    }
)
_SUPPORTED_SUFFIXES = {".csv", ".md", ".markdown", ".pdf", ".txt"} | set(
    MEDIA_ATTACHMENT_SUFFIXES
)
_OCR_RENDER_MAX_PIXELS = 3500
_OCR_TIMEOUT_SECONDS = 120
_TRANSCRIPTION_MODEL = "base"


def available_tesseract_languages() -> tuple[str, ...]:
    command = os.environ.get("XREEPAD_TESSERACT_CMD", "tesseract")
    executable = shutil.which(command)
    if executable is None:
        raise AttachmentTextExtractionError(
            "Tesseract was not found. Install it and make sure it is available "
            "on PATH."
        )
    try:
        result = subprocess.run(
            [executable, "--list-langs"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise AttachmentTextExtractionError(
            "Timed out while listing Tesseract languages."
        ) from error
    except OSError as error:
        raise AttachmentTextExtractionError(
            f"Could not list Tesseract languages: {error}"
        ) from error
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        message = "Tesseract could not list its installed languages."
        if detail:
            message = f"{message} {detail[:1200]}"
        raise AttachmentTextExtractionError(message)

    languages = tuple(
        language
        for line in result.stdout.decode("utf-8", errors="replace").splitlines()
        if (language := line.strip())
        and re.fullmatch(r"[A-Za-z0-9_]+", language)
    )
    if not languages:
        raise AttachmentTextExtractionError(
            "Tesseract reported no installed OCR languages."
        )
    return languages


def extract_attachment_text(
    attachment_path: str | Path,
    *,
    transcription_model: str = _TRANSCRIPTION_MODEL,
    transcription_language: str | None = None,
    ocr_language: str | None = None,
) -> list[AttachmentTextSegment]:
    path = Path(attachment_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Attachment is not a file: {path}")

    suffix = path.suffix.casefold()
    if suffix not in _SUPPORTED_SUFFIXES:
        raise AttachmentTextExtractionError(
            f"Text extraction is not supported for {suffix or 'this file type'}."
        )
    if suffix == ".pdf":
        return _extract_pdf_text(path, ocr_language=ocr_language)
    if suffix == ".csv":
        return _extract_csv_text(path)
    if suffix in MEDIA_ATTACHMENT_SUFFIXES:
        return _transcribe_media(
            path,
            transcription_model,
            transcription_language,
        )
    return _extract_line_text(path)


def _extract_line_text(path: Path) -> list[AttachmentTextSegment]:
    segments = []
    with path.open("r", encoding="utf-8-sig") as file:
        for line_number, line in enumerate(file, start=1):
            text = line.rstrip("\r\n")
            if text.strip():
                segments.append(
                    AttachmentTextSegment(
                        text=text,
                        source_type="line",
                        source_start=line_number,
                        source_end=line_number,
                    )
                )
    return segments


def _extract_csv_text(path: Path) -> list[AttachmentTextSegment]:
    segments = []
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        sample = file.read(8192)
        file.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel

        reader = csv.reader(file, dialect, strict=True)
        try:
            headers: list[str] | None = None
            for row in reader:
                if row:
                    headers = [
                        cell.strip() or f"Column {index}"
                        for index, cell in enumerate(row, start=1)
                    ]
                    break
            if headers is None:
                return []

            previous_line = reader.line_num
            record_number = 1
            for row in reader:
                record_number += 1
                start_line = previous_line + 1
                end_line = reader.line_num
                previous_line = end_line
                if not row or not any(cell.strip() for cell in row):
                    continue

                fields = []
                for index, value in enumerate(row):
                    header = (
                        headers[index]
                        if index < len(headers)
                        else f"Column {index + 1}"
                    )
                    fields.append(f"{header}: {value}")
                segments.append(
                    AttachmentTextSegment(
                        text=" | ".join(fields),
                        source_type="row",
                        source_start=start_line,
                        source_end=end_line,
                        record_number=record_number,
                    )
                )
        except csv.Error as error:
            raise AttachmentTextExtractionError(
                f"Could not parse CSV attachment {path.name}: {error}"
            ) from error
    return segments


def _extract_pdf_text(
    path: Path,
    *,
    ocr_language: str | None = None,
) -> list[AttachmentTextSegment]:
    document = QPdfDocument()
    try:
        error = document.load(str(path))
        if error != QPdfDocument.Error.None_:
            raise AttachmentTextExtractionError(
                f"Could not read PDF attachment {path.name}: {error.name}."
            )

        segments = []
        pages_without_text = []
        for page_index in range(document.pageCount()):
            text = document.getAllText(page_index).text().strip()
            if text:
                segments.append(
                    AttachmentTextSegment(
                        text=text,
                        source_type="page",
                        source_start=page_index + 1,
                        source_end=page_index + 1,
                    )
                )
            else:
                pages_without_text.append(page_index)
        if not pages_without_text and segments:
            return segments
        return segments + _extract_pdf_ocr_text(
            path,
            document,
            pages_without_text,
            require_text=not segments,
            language=ocr_language,
        )
    finally:
        document.close()


def _extract_pdf_ocr_text(
    path: Path,
    document: QPdfDocument,
    page_indices: Iterable[int],
    *,
    require_text: bool,
    language: str | None = None,
) -> list[AttachmentTextSegment]:
    command = os.environ.get("XREEPAD_TESSERACT_CMD", "tesseract")
    executable = shutil.which(command)
    if executable is None:
        raise AttachmentTextExtractionError(
            f"No extractable text found in PDF attachment {path.name}; "
            "scanned PDFs require OCR. Install Tesseract and make sure it is "
            "available on PATH."
        )

    language = (
        language
        if language is not None
        else os.environ.get("XREEPAD_OCR_LANGUAGE", "eng")
    ).strip()
    if not re.fullmatch(r"[A-Za-z0-9_+]+", language):
        raise AttachmentTextExtractionError(
            "XREEPAD_OCR_LANGUAGE must contain Tesseract language codes "
            "separated by '+'."
        )

    segments = []
    for page_index in page_indices:
        page_size = document.pagePointSize(page_index)
        longest_side = max(page_size.width(), page_size.height())
        if longest_side <= 0:
            raise AttachmentTextExtractionError(
                f"Could not determine the size of page {page_index + 1} "
                f"in {path.name}."
            )
        scale = min(300 / 72, _OCR_RENDER_MAX_PIXELS / longest_side)
        image = document.render(
            page_index,
            QSize(
                max(1, round(page_size.width() * scale)),
                max(1, round(page_size.height() * scale)),
            ),
        )
        if image.isNull():
            raise AttachmentTextExtractionError(
                f"Could not render page {page_index + 1} of {path.name} for OCR."
            )

        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
            raise AttachmentTextExtractionError(
                "Could not prepare an image for PDF OCR."
            )
        try:
            if not image.save(buffer, "PNG"):
                raise AttachmentTextExtractionError(
                    f"Could not encode page {page_index + 1} of {path.name} for OCR."
                )
            image_data = bytes(buffer.data())
        finally:
            buffer.close()

        try:
            result = subprocess.run(
                [
                    executable,
                    "stdin",
                    "stdout",
                    "-l",
                    language,
                    "--dpi",
                    "300",
                ],
                input=image_data,
                capture_output=True,
                timeout=_OCR_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise AttachmentTextExtractionError(
                f"OCR timed out on page {page_index + 1} of {path.name}."
            ) from error
        except OSError as error:
            raise AttachmentTextExtractionError(
                f"Could not run Tesseract for {path.name}: {error}"
            ) from error
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            message = (
                f"Tesseract failed on page {page_index + 1} of {path.name}."
            )
            if detail:
                message = f"{message} {detail[:1200]}"
            raise AttachmentTextExtractionError(message)

        text = result.stdout.decode("utf-8", errors="replace").strip()
        if text:
            segments.append(
                AttachmentTextSegment(
                    text=text,
                    source_type="page",
                    source_start=page_index + 1,
                    source_end=page_index + 1,
                )
            )
    if not segments and require_text:
        raise AttachmentTextExtractionError(
            f"OCR found no readable text in PDF attachment {path.name}."
        )
    return segments


@lru_cache(maxsize=2)
def _load_whisper_model(model_size: str) -> _WhisperModel:
    try:
        faster_whisper = import_module("faster_whisper")
    except ImportError as error:
        raise AttachmentTextExtractionError(
            "Audio/video transcription requires the optional faster-whisper "
            "package. Install it with: python -m pip install "
            '-e ".[transcription]".'
        ) from error
    model_factory = getattr(faster_whisper, "WhisperModel", None)
    if not callable(model_factory):
        raise AttachmentTextExtractionError(
            "The installed faster-whisper package has no WhisperModel."
        )
    try:
        model = model_factory(model_size, device="cpu", compute_type="int8")
    except Exception as error:
        raise AttachmentTextExtractionError(
            f"Could not load the local Whisper model '{model_size}': {error}"
        ) from error
    return cast(_WhisperModel, model)


def _transcribe_media(
    path: Path,
    model_size: str,
    language: str | None = None,
) -> list[AttachmentTextSegment]:
    if not model_size.strip():
        raise AttachmentTextExtractionError(
            "A local Whisper model size is required for transcription."
        )
    model = _load_whisper_model(model_size)
    try:
        if language is None:
            transcription_segments, _ = model.transcribe(
                str(path),
                vad_filter=True,
            )
        else:
            transcription_segments, _ = model.transcribe(
                str(path),
                vad_filter=True,
                language=language,
            )
        segments = []
        for item in transcription_segments:
            text = item.text.strip()
            if not text:
                continue
            start = float(item.start)
            end = float(item.end)
            if not math.isfinite(start) or not math.isfinite(end) or end < start:
                raise AttachmentTextExtractionError(
                    f"The transcription model returned an invalid timestamp "
                    f"for {path.name}."
                )
            source_start = max(0, math.floor(start))
            source_end = max(source_start + 1, math.ceil(end))
            segments.append(
                AttachmentTextSegment(
                    text=text,
                    source_type="time",
                    source_start=source_start,
                    source_end=source_end,
                )
            )
    except (OSError, RuntimeError, ValueError) as error:
        if isinstance(error, AttachmentTextExtractionError):
            raise
        raise AttachmentTextExtractionError(
            f"Could not transcribe media attachment {path.name}: {error}"
        ) from error
    except Exception as error:
        raise AttachmentTextExtractionError(
            f"Could not transcribe media attachment {path.name}: {error}"
        ) from error
    if not segments:
        raise AttachmentTextExtractionError(
            f"No speech was recognized in media attachment {path.name}."
        )
    return segments


def _format_timestamp(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02}:{minutes:02}:{seconds:02}"
    return f"{minutes:02}:{seconds:02}"
