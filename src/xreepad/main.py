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
import time
import zipfile
from dataclasses import replace
from html import escape, unescape
from importlib import import_module
from importlib.resources import files as package_files
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlparse

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QThread,
    Signal,
    QTimer,
    QUrl,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QDesktopServices,
    QDragEnterEvent,
    QDragLeaveEvent,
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
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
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
    QTextBrowser,
)
from markdown_it import MarkdownIt
from markdownify import MarkdownConverter

from xreepad import __version__
from xreepad.ai_providers import LocalModelProviderError, OllamaProvider
from xreepad.attachment_question import (
    AttachmentQuestionAnswer,
    answer_attachment_question,
)
from xreepad.attachment_summary import summarize_attachment
from xreepad.attachment_text import (
    AttachmentTextExtractionError,
    AttachmentTextSegment,
    MEDIA_ATTACHMENT_SUFFIXES,
    available_tesseract_languages,
    extract_attachment_text,
)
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
_TASK_LIST_ITEM_PATTERN = re.compile(
    r'(<li\b[^>]*>)(\s*(?:<p>)?)\[([ xX])\](?:[ \t]+|(?=</))'
)
_TASK_CHECKBOX_PATTERN = re.compile(
    r'<input\b(?=[^>]*\bdata-task-checkbox=["\']true["\'])([^>]*)>',
    re.IGNORECASE,
)
_NOTE_IMAGE_TAG_PATTERN = re.compile(r"<img\b([^>]*?)(?:\s*/)?\s*>", re.IGNORECASE)
_NOTE_IMAGE_SOURCE_PATTERN = re.compile(
    r'\bsrc="attachments/([A-Za-z0-9][A-Za-z0-9._-]*)"',
    re.IGNORECASE,
)
_NOTE_IMAGE_WRAPPER_PATTERN = re.compile(
    r'<span class="note-image-wrapper" contenteditable="false" '
    r'data-attachment-name="[A-Za-z0-9][A-Za-z0-9._-]*">'
    r'<span class="note-image-visual">(<img\b[^>]*>)'
    r'<span class="note-image-resize-handle"[^>]*></span></span>'
    r'<span class="attachment-actions">.*?</span></span>',
    re.DOTALL,
)
_HIDDEN_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="hidden-attachment" contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)" data-markdown-image="(true|false)">'
    r'.*?<span class="hidden-attachment-name">.*?</span>'
    r'(?:<button class="attachment-show-inline".*?</button>)?</span>',
    re.DOTALL,
)
_IMAGE_ATTACHMENT_ICON_HTML_PATTERN = re.compile(
    r'<a class="image-attachment-icon" '
    r'href="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)">.*?</a>',
    re.DOTALL,
)
_EXTERNAL_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="external-attachment" contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)" data-markdown-image="(true|false)">'
    r'<a class="attachment-external-open" href="\1">.*?</a></span>',
    re.DOTALL,
)
_VIDEO_ATTACHMENT_LINK_PATTERN = re.compile(
    r'<a href="attachments/([^"/?#<>]+)"(?: title="[^"]*")?>(.*?)</a>',
    re.DOTALL,
)
_VIDEO_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="video-attachment(?: video-playing)?" contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)">.*?'
    r'<span class="attachment-actions">'
    r'<a class="video-external-open(?: attachment-external-open)?" '
    r'href="\1">Open with system app</a>'
    r'<button class="attachment-summary-generate" '
    r'data-attachment-path="\1" data-has-summary="(?:true|false)" '
    r'type="button">(?:Generate summary|Regenerate summary|Generating\.\.\.)'
    r'</button>'
    r'<button class="attachment-hide" '
    r'data-attachment-name="[A-Za-z0-9][A-Za-z0-9._-]*" '
    r'data-display-mode="hidden" type="button">Hide</button></span>'
    r'<span class="attachment-summary-status"(?: hidden(?:="[^"]*")?)?>(.*?)</span>'
    r'(?:<span class="attachment-summary-box">.*?</span>)?'
    r'<span class="attachment-qa-panel">'
    r'<textarea class="attachment-qa-input" '
    r'placeholder="Ask about this attachment..."></textarea>'
    r'<button class="attachment-qa-ask" '
    r'data-attachment-path="\1" type="button">(?:Ask|Answering\.\.\.)</button>'
    r'<span class="attachment-qa-status"(?: hidden(?:="[^"]*")?)?>(.*?)</span>'
    r'(?:<span class="attachment-qa-result">.*?</span>)?</span></span>',
    re.DOTALL,
)
_DOCUMENT_ATTACHMENT_HTML_PATTERN = re.compile(
    r'<span class="document-attachment(?: document-[a-z]+)?" '
    r'contenteditable="false" '
    r'data-attachment-path="(attachments/[A-Za-z0-9][A-Za-z0-9._-]*)" '
    r'data-markdown-label="([^"]*)">.*?'
    r'<span class="attachment-actions">'
    r'<a class="attachment-external-open" href="\1">Open with system app</a>'
    r'<button class="attachment-summary-generate" '
    r'data-attachment-path="\1" data-has-summary="(?:true|false)" '
    r'type="button">(?:Generate summary|Regenerate summary|Generating\.\.\.)'
    r'</button>'
    r'<button class="attachment-hide" '
    r'data-attachment-name="[A-Za-z0-9][A-Za-z0-9._-]*" '
    r'data-display-mode="hidden" type="button">Hide</button></span>'
    r'<span class="attachment-summary-status"(?: hidden(?:="[^"]*")?)?>(.*?)</span>'
    r'(?:<span class="attachment-summary-box">.*?</span>)?'
    r'<span class="attachment-qa-panel">'
    r'<textarea class="attachment-qa-input" '
    r'placeholder="Ask about this attachment..."></textarea>'
    r'<button class="attachment-qa-ask" '
    r'data-attachment-path="\1" type="button">(?:Ask|Answering\.\.\.)</button>'
    r'<span class="attachment-qa-status"(?: hidden(?:="[^"]*")?)?>(.*?)</span>'
    r'(?:<span class="attachment-qa-result">.*?</span>)?</span></span>',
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
}
_AUDIO_MIME_TYPES = {
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg; codecs=opus",
    ".wav": "audio/wav",
    ".wma": "audio/x-ms-wma",
}
_DOCUMENT_PREVIEW_SUFFIXES = {".pdf", ".txt", ".csv", ".md", ".markdown"}
_AI_ATTACHMENT_SUFFIXES = _DOCUMENT_PREVIEW_SUFFIXES | MEDIA_ATTACHMENT_SUFFIXES
_TRANSCRIPTION_MODEL_SIZES = ("tiny", "base", "small", "medium", "large-v3")
_WHISPER_LANGUAGE_LABELS = {
    "en": "English",
    "id": "Indonesian",
}
_ATTACHMENT_SUMMARY_TIMEOUT_SECONDS = 900
_INLINE_TEXT_LIMIT = 50_000
_INLINE_CSV_ROW_LIMIT = 100
_PDF_PREVIEW_IDS = itertools.count()


def _whisper_language_options() -> tuple[tuple[str, str], ...]:
    try:
        tokenizer = import_module("faster_whisper.tokenizer")
    except ImportError:
        language_codes = ("en", "id")
    else:
        language_codes = getattr(tokenizer, "_LANGUAGE_CODES", ("en", "id"))
    options = [("auto", "Auto-detect")]
    options.extend(
        (
            language,
            f"{_WHISPER_LANGUAGE_LABELS[language]} ({language})"
            if language in _WHISPER_LANGUAGE_LABELS
            else language,
        )
        for language in language_codes
    )
    return tuple(options)


def _format_elapsed_time(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} seconds"
    minutes, remaining_seconds = divmod(seconds, 60)
    if minutes < 60:
        minute_count = int(minutes)
        minute_unit = "minute" if minute_count == 1 else "minutes"
        return (
            f"{minute_count} {minute_unit} "
            f"{remaining_seconds:.1f} seconds"
        )
    hours, remaining_minutes = divmod(minutes, 60)
    hour_count = int(hours)
    hour_unit = "hour" if hour_count == 1 else "hours"
    minute_count = int(remaining_minutes)
    minute_unit = "minute" if minute_count == 1 else "minutes"
    return (
        f"{hour_count} {hour_unit} {minute_count} {minute_unit} "
        f"{remaining_seconds:.1f} seconds"
    )


def _format_elapsed_breakdown(
    total_seconds: float | None,
    extraction_seconds: float | None,
    generation_seconds: float | None,
) -> str:
    if total_seconds is None:
        return ""
    result = f"Time taken: {_format_elapsed_time(total_seconds)}"
    if extraction_seconds is None or generation_seconds is None:
        return result
    return (
        f"{result} (extraction: {_format_elapsed_time(extraction_seconds)}; "
        f"Ollama: {_format_elapsed_time(generation_seconds)})"
    )


def _extract_attachment_question_segments(
    attachment_sources: tuple[tuple[str, Path], ...],
    transcription_model: str = "base",
    transcription_language: str | None = None,
    ocr_language: str | None = None,
) -> tuple[list[AttachmentTextSegment], tuple[str, ...]]:
    segments: list[AttachmentTextSegment] = []
    warnings = []
    for source_name, path in attachment_sources:
        try:
            extracted_segments = extract_attachment_text(
                path,
                transcription_model=transcription_model,
                transcription_language=transcription_language,
                ocr_language=ocr_language,
            )
        except (OSError, RuntimeError, ValueError) as error:
            warnings.append(f"{source_name}: {error}")
            continue
        if not extracted_segments:
            warnings.append(f"{source_name}: No extractable text was found.")
            continue
        segments.extend(
            replace(segment, source_name=source_name)
            for segment in extracted_segments
        )
    return segments, tuple(warnings)


def _markdown_to_html(
    markdown: str,
    attachment_summaries: dict[str, str] | None = None,
    attachment_qa_results: dict[str, AttachmentQuestionAnswer] | None = None,
    image_widths: object = None,
    attachment_display_modes: object = None,
) -> str:
    marker = "XREEPADLITERALTABMARKER"
    while marker in markdown:
        marker += "X"
    html = MARKDOWN.render(markdown.replace("\t", marker))
    html = html.replace(marker, '<span class="tab-character">\t</span>')
    html = _render_task_list_checkboxes(html)
    display_modes = _validated_attachment_display_modes(
        attachment_display_modes
    )
    html = _render_resizable_attachment_images(
        html,
        _validated_image_widths(image_widths),
        display_modes,
    )
    return _render_document_attachments(
        _render_video_attachments(
            html,
            attachment_summaries,
            attachment_qa_results,
            display_modes,
        ),
        attachment_summaries,
        attachment_qa_results,
        display_modes,
    )


def _validated_image_widths(value: object) -> dict[str, int]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Image width metadata must be an object.")
    widths: dict[str, int] = {}
    for stored_name, width in value.items():
        if (
            not isinstance(stored_name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name)
            or type(width) is not int
            or not 48 <= width <= 10_000
        ):
            raise ValueError("Image width metadata contains invalid dimensions.")
        widths[stored_name] = width
    return widths


def _validated_attachment_display_modes(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Attachment display mode metadata must be an object.")
    modes: dict[str, str] = {}
    for stored_name, mode in value.items():
        if (
            not isinstance(stored_name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name)
            or not isinstance(mode, str)
            or mode not in {"icon", "inline", "external", "hidden"}
        ):
            raise ValueError("Attachment display mode metadata is invalid.")
        modes[stored_name] = mode
    return modes


def _supports_inline_attachment(stored_name: str, content_type: str) -> bool:
    return content_type.startswith("image/") or (
        Path(stored_name).suffix.casefold()
        in (
            set(_VIDEO_MIME_TYPES)
            | set(_AUDIO_MIME_TYPES)
            | _DOCUMENT_PREVIEW_SUFFIXES
        )
    )


def _attachment_hide_button(stored_name: str) -> str:
    return (
        f'<button class="attachment-hide" data-attachment-name="{stored_name}" '
        'data-display-mode="hidden" type="button">Hide</button>'
    )


def _attachment_action_row(
    stored_name: str,
    source: str,
    external_link_class: str,
    summary_button: str = "",
) -> str:
    return (
        '<span class="attachment-actions">'
        f'<a class="{external_link_class}" href="{source}">'
        "Open with system app"
        "</a>"
        f"{summary_button}"
        f"{_attachment_hide_button(stored_name)}"
        "</span>"
    )


def _render_hidden_attachment(
    stored_name: str,
    markdown_label: str,
    *,
    is_image: bool = False,
    can_show_inline: bool,
) -> str:
    source = f"{ATTACHMENTS_DIRECTORY}/{stored_name}"
    decoded_label = unescape(markdown_label)
    visible_label = re.sub(r"<[^>]*>", "", decoded_label)
    if not visible_label:
        visible_label = stored_name
    show_button = (
        f'<button class="attachment-show-inline" '
        f'data-attachment-name="{stored_name}" data-display-mode="inline" '
        'type="button" aria-label="Show inline preview" '
        'title="Show inline preview">'
        '<svg viewBox="0 0 24 24" aria-hidden="true">'
        '<path d="M2 12s3.7-7 10-7 10 7 10 7-3.7 7-10 7-10-7-10-7z"></path>'
        '<circle cx="12" cy="12" r="3"></circle>'
        "</svg></button>"
        if can_show_inline
        else ""
    )
    return (
        '<span class="attachment-caret-slot" contenteditable="true">&#8203;</span>'
        '<span class="hidden-attachment" contenteditable="false" '
        f'data-attachment-path="{source}" '
        f'data-markdown-label="{escape(decoded_label, quote=True)}" '
        f'data-markdown-image="{str(is_image).lower()}">'
        f'<a class="attachment-external-open attachment-hidden-open" '
        f'href="{source}" aria-label="Open {escape(visible_label, quote=True)} '
        'with system app"></a>'
        f'<span class="hidden-attachment-name">{escape(visible_label)}</span>'
        f"{show_button}</span>"
        '<span class="attachment-caret-slot" contenteditable="true">&#8203;</span>'
    )


def _render_resizable_attachment_images(
    html: str,
    image_widths: dict[str, int],
    display_modes: dict[str, str] | None = None,
) -> str:
    display_modes = display_modes or {}

    def replace_image(match: re.Match[str]) -> str:
        attributes = match.group(1).rstrip().rstrip("/")
        source_match = _NOTE_IMAGE_SOURCE_PATTERN.search(attributes)
        if source_match is None:
            return match.group(0)
        stored_name = source_match.group(1)
        mode = display_modes.get(stored_name, "inline")
        alt_match = re.search(r'\balt="([^"]*)"', attributes)
        label = unescape(alt_match.group(1)) if alt_match else stored_name
        if mode in {"icon", "external", "hidden"}:
            return _render_hidden_attachment(
                stored_name,
                escape(label, quote=True),
                is_image=True,
                can_show_inline=True,
            )
        width = image_widths.get(stored_name)
        width_style = f' style="width: {width}px;"' if width is not None else ""
        image = f"<img{attributes}{width_style} />"
        source = f"{ATTACHMENTS_DIRECTORY}/{stored_name}"
        actions = _attachment_action_row(
            stored_name,
            source,
            "attachment-external-open",
        )
        return (
            '<span class="note-image-wrapper" contenteditable="false" '
            f'data-attachment-name="{stored_name}">'
            f'<span class="note-image-visual">{image}'
            '<span class="note-image-resize-handle" '
            'aria-label="Resize image"></span></span>'
            f"{actions}"
            "</span>"
        )

    return _NOTE_IMAGE_TAG_PATTERN.sub(replace_image, html)


def _render_task_list_checkboxes(html: str) -> str:
    def replace_item(match: re.Match[str]) -> str:
        item_tag = match.group(1)
        if re.search(r'\bclass\s*=', item_tag, re.IGNORECASE):
            item_tag = re.sub(
                r'\bclass\s*=\s*(["\'])(.*?)\1',
                lambda class_match: (
                    f'class={class_match.group(1)}'
                    f'{class_match.group(2)} task-list-item'
                    f'{class_match.group(1)}'
                ),
                item_tag,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            item_tag = item_tag[:-1] + ' class="task-list-item">'
        checked = match.group(3).casefold() == "x"
        checked_attribute = ' checked=""' if checked else ""
        checkbox = (
            '<input type="checkbox" class="task-checkbox" '
            'data-task-checkbox="true" contenteditable="false"'
            f'{checked_attribute}> '
        )
        return item_tag + match.group(2) + checkbox

    return _TASK_LIST_ITEM_PATTERN.sub(replace_item, html)


def _attachment_markdown(
    original_name: str, stored_name: str, content_type: str
) -> str:
    escaped_name = original_name.replace("[", r"\[").replace("]", r"\]")
    relative_path = f"{ATTACHMENTS_DIRECTORY}/{stored_name}"
    if content_type.startswith("image/"):
        return f"![{escaped_name}]({relative_path})"
    return f"[{escaped_name}]({relative_path})"


def _attachment_ai_controls(
    filename: str,
    source: str,
    attachment_summaries: dict[str, str],
    attachment_qa_results: dict[str, AttachmentQuestionAnswer],
    external_link_class: str,
) -> str:
    summary = attachment_summaries.get(filename)
    if summary is not None and not isinstance(summary, str):
        raise ValueError(f"Attachment summary for {filename} must be text.")
    has_summary = bool(summary)
    summary_markup = (
        f'<span class="attachment-summary-box">{escape(summary)}</span>'
        if summary
        else ""
    )
    qa_result = attachment_qa_results.get(filename)
    if qa_result is not None and not isinstance(
        qa_result, AttachmentQuestionAnswer
    ):
        raise ValueError(f"Attachment Q&A result for {filename} is invalid.")
    qa_result_markup = ""
    if qa_result is not None:
        elapsed_markup = (
            _format_elapsed_breakdown(
                qa_result.elapsed_seconds,
                qa_result.extraction_elapsed_seconds,
                qa_result.generation_elapsed_seconds,
            )
            + "\n"
            if qa_result.elapsed_seconds is not None
            else ""
        )
        qa_result_markup += (
            '<span class="attachment-qa-result">'
            f"{elapsed_markup}"
            f"Question: {escape(qa_result.question)}\n"
            f"Answer: {escape(qa_result.answer)}"
            "</span>"
        )
    summary_button = (
        f'<button class="attachment-summary-generate" '
        f'data-attachment-path="{source}" '
        f'data-has-summary="{str(has_summary).lower()}" type="button">'
        f'{"Regenerate" if has_summary else "Generate"} summary'
        "</button>"
    )
    action_row = _attachment_action_row(
        filename,
        source,
        external_link_class,
        summary_button,
    )
    return (
        action_row
        + '<span class="attachment-summary-status" hidden></span>'
        f"{summary_markup}"
        '<span class="attachment-qa-panel">'
        '<textarea class="attachment-qa-input" '
        'placeholder="Ask about this attachment..."></textarea>'
        f'<button class="attachment-qa-ask" '
        f'data-attachment-path="{source}" type="button">Ask</button>'
        '<span class="attachment-qa-status" hidden></span>'
        f"{qa_result_markup}</span>"
    )


def _render_video_attachments(
    html: str,
    attachment_summaries: dict[str, str] | None = None,
    attachment_qa_results: dict[str, AttachmentQuestionAnswer] | None = None,
    display_modes: dict[str, str] | None = None,
) -> str:
    attachment_summaries = attachment_summaries or {}
    attachment_qa_results = attachment_qa_results or {}
    display_modes = display_modes or {}

    def replace_link(match: re.Match[str]) -> str:
        filename = match.group(1)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename):
            return match.group(0)
        mime_type = _VIDEO_MIME_TYPES.get(Path(filename).suffix.casefold())
        if mime_type is None:
            return match.group(0)
        mode = display_modes.get(filename, "inline")
        if mode in {"icon", "external", "hidden"}:
            return _render_hidden_attachment(
                filename,
                match.group(2),
                can_show_inline=True,
            )
        source = f"{ATTACHMENTS_DIRECTORY}/{filename}"
        markdown_label = escape(match.group(2), quote=True)
        ai_controls = _attachment_ai_controls(
            filename,
            source,
            attachment_summaries,
            attachment_qa_results,
            "video-external-open attachment-external-open",
        )
        return (
            '<span class="video-caret-slot" contenteditable="true">&#8203;</span>'
            '<span class="video-attachment" contenteditable="false" '
            f'data-attachment-path="{source}" '
            f'data-markdown-label="{markdown_label}">'
            f'<span class="video-attachment-title">{match.group(2)}</span>'
            '<span class="video-screen">'
            '<span class="video-display">'
            '<button class="video-preview-button" type="button">Play video</button>'
            "</span><span class=\"video-control-spacer\"></span></span>"
            f"{ai_controls}"
            "</span>"
            '<span class="video-caret-slot" contenteditable="true">&#8203;</span>'
        )

    return _VIDEO_ATTACHMENT_LINK_PATTERN.sub(replace_link, html)


def _render_document_attachments(
    html: str,
    attachment_summaries: dict[str, str] | None = None,
    attachment_qa_results: dict[str, AttachmentQuestionAnswer] | None = None,
    display_modes: dict[str, str] | None = None,
) -> str:
    attachment_summaries = attachment_summaries or {}
    attachment_qa_results = attachment_qa_results or {}
    display_modes = display_modes or {}

    def replace_link(match: re.Match[str]) -> str:
        filename = match.group(1)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename):
            return match.group(0)
        suffix = Path(filename).suffix.casefold()
        mode = display_modes.get(filename, "inline")
        audio_mime_type = _AUDIO_MIME_TYPES.get(suffix)
        if suffix not in _DOCUMENT_PREVIEW_SUFFIXES and audio_mime_type is None:
            if mode in {"icon", "external", "hidden"}:
                return _render_hidden_attachment(
                    filename,
                    match.group(2),
                    can_show_inline=False,
                )
            return match.group(0)
        if mode in {"icon", "external", "hidden"}:
            return _render_hidden_attachment(
                filename,
                match.group(2),
                can_show_inline=True,
            )
        source = f"{ATTACHMENTS_DIRECTORY}/{filename}"
        if audio_mime_type is not None:
            preview_kind = "audio"
        elif suffix == ".markdown":
            preview_kind = "md"
        else:
            preview_kind = suffix[1:]
        markdown_label = escape(match.group(2), quote=True)
        if audio_mime_type is not None:
            preview = (
                '<audio controls preload="metadata">'
                f'<source src="{source}" type="{audio_mime_type}">'
                "Your browser does not support audio playback."
                "</audio>"
            )
        elif suffix == ".pdf":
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
        ai_controls = _attachment_ai_controls(
            filename,
            source,
            attachment_summaries,
            attachment_qa_results,
            "attachment-external-open",
        )
        return (
            '<span class="attachment-caret-slot" contenteditable="true">&#8203;</span>'
            f'<span class="document-attachment document-{preview_kind}" '
            f'contenteditable="false" data-attachment-path="{source}" '
            f'data-markdown-label="{markdown_label}">'
            f'<span class="attachment-preview-name">{match.group(2)}</span>'
            f"{preview}"
            f"{ai_controls}"
            "</span>"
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


def _attachment_presentation_html_to_markdown(html: str) -> str:
    def replace_hidden(match: re.Match[str]) -> str:
        source, label, is_image = match.groups()
        label = unescape(label)
        if is_image == "true":
            escaped_label = (
                label.replace("\\", "\\\\")
                .replace("[", r"\[")
                .replace("]", r"\]")
            )
            return f"![{escaped_label}]({source})"
        return f'<a href="{source}">{label}</a>'

    html = _HIDDEN_ATTACHMENT_HTML_PATTERN.sub(replace_hidden, html)

    def replace_external(match: re.Match[str]) -> str:
        source, label, is_image = match.groups()
        label = unescape(label)
        if is_image == "true":
            escaped_label = (
                label.replace("\\", "\\\\")
                .replace("[", r"\[")
                .replace("]", r"\]")
            )
            return f"![{escaped_label}]({source})"
        return f'<a href="{source}">{label}</a>'

    html = _EXTERNAL_ATTACHMENT_HTML_PATTERN.sub(replace_external, html)

    def replace_image_icon(match: re.Match[str]) -> str:
        source, label = match.groups()
        label = unescape(label)
        escaped_label = (
            label.replace("\\", "\\\\")
            .replace("[", r"\[")
            .replace("]", r"\]")
        )
        return f"![{escaped_label}]({source})"

    return _IMAGE_ATTACHMENT_ICON_HTML_PATTERN.sub(
        replace_image_icon,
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


def _note_image_wrappers_to_markdown(html: str) -> str:
    return _NOTE_IMAGE_WRAPPER_PATTERN.sub(lambda match: match.group(1), html)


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


def _read_gpl_license() -> str:
    return (
        package_files("xreepad")
        .joinpath("resources", "GPL-3.0.txt")
        .read_text(encoding="utf-8")
    )


def _attachment_icon() -> QIcon:
    icon_path = Path(__file__).parent / "resources" / "icons" / "attach.svg"
    return QIcon(str(icon_path))


class GfmMarkdownConverter(MarkdownConverter):
    def convert(self, html: str) -> str:
        marker = "XREEPADLITERALTABMARKER"
        while marker in html:
            marker += "X"
        html = _TASK_CHECKBOX_PATTERN.sub(
            lambda match: (
                "[x] "
                if re.search(
                    r"(?:^|\s)checked(?:\s|=|/|$)",
                    match.group(1),
                    re.IGNORECASE,
                )
                else "[ ] "
            ),
            html,
        )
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

    @Slot(str)
    def generateAttachmentSummary(self, stored_name: str) -> None:
        self.window._generate_attachment_summary(stored_name)

    @Slot(str, str)
    def askAttachmentQuestion(self, stored_name: str, question: str) -> None:
        self.window._ask_attachment_question(stored_name, question)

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

    @Slot(str, str, int)
    def imageWidthChanged(
        self, note_id: str, stored_name: str, width: int
    ) -> None:
        self.window._update_image_width(note_id, stored_name, width)

    @Slot(str, str, str)
    def attachmentDisplayModeChanged(
        self, note_id: str, stored_name: str, mode: str
    ) -> None:
        self.window._update_attachment_display_mode(
            note_id,
            stored_name,
            mode,
        )

    @Slot(str, bool)
    def autoTitleFromPaste(self, text: str, body_was_empty: bool) -> None:
        self.window._maybe_set_title_from_paste(text, body_was_empty)


class AttachmentAiWorker(QThread):
    summary_ready = Signal(str, str, str, str, str)
    question_ready = Signal(str, str, str, str, int, object)
    cross_question_ready = Signal(str, str, str, int, object)
    failed = Signal(str, str, str, str, str, str, int)
    progress = Signal(str, str, str, str, int, str)

    def __init__(
        self,
        notebook_path: Path,
        note_id: str,
        stored_name: str,
        attachment_path: Path | None,
        model: str,
        task: Literal["summary", "question", "cross_question"],
        parent: QObject,
        note_generation: int,
        question: str | None = None,
        attachment_sources: tuple[tuple[str, Path], ...] = (),
        transcription_model: str = "base",
        transcription_language: str | None = None,
        ocr_language: str = "eng",
    ) -> None:
        super().__init__(parent)
        self.notebook_path = notebook_path
        self.note_id = note_id
        self.stored_name = stored_name
        self.attachment_path = attachment_path
        self.model = model
        self.task = task
        self.question = question
        self.note_generation = note_generation
        self.attachment_sources = attachment_sources
        self.transcription_model = transcription_model
        self.transcription_language = transcription_language
        self.ocr_language = ocr_language

    def _emit_progress(self, message: str) -> None:
        self.progress.emit(
            str(self.notebook_path),
            self.note_id,
            self.stored_name,
            self.task,
            self.note_generation,
            message,
        )

    @staticmethod
    def _extraction_status(path: Path) -> str:
        if path.suffix.casefold() in MEDIA_ATTACHMENT_SUFFIXES:
            return f"Transcribing {path.name} with Whisper..."
        if path.suffix.casefold() == ".pdf":
            return f"Extracting PDF text (OCR may be needed): {path.name}..."
        return f"Extracting text from {path.name}..."

    def run(self) -> None:
        started_at = time.perf_counter()
        try:
            if self.task == "summary":
                provider = OllamaProvider(
                    self.model,
                    timeout_seconds=_ATTACHMENT_SUMMARY_TIMEOUT_SECONDS,
                )
            else:
                provider = OllamaProvider(self.model)
            if self.task == "summary":
                if self.attachment_path is None:
                    raise ValueError("An attachment is required for a summary.")
                extraction_started_at = time.perf_counter()
                self._emit_progress(
                    self._extraction_status(self.attachment_path)
                )
                segments = extract_attachment_text(
                    self.attachment_path,
                    transcription_model=self.transcription_model,
                    transcription_language=self.transcription_language,
                    ocr_language=self.ocr_language,
                )
                extraction_elapsed = (
                    time.perf_counter() - extraction_started_at
                )
                self._emit_progress(
                    f"Text ready in {_format_elapsed_time(extraction_elapsed)}; "
                    "generating summary with Ollama..."
                )
                generation_started_at = time.perf_counter()
                summary = summarize_attachment(segments, provider)
                generation_elapsed = time.perf_counter() - generation_started_at
            elif self.task == "question":
                if self.attachment_path is None or self.question is None:
                    raise ValueError("An attachment and question are required for Q&A.")
                extraction_started_at = time.perf_counter()
                self._emit_progress(
                    self._extraction_status(self.attachment_path)
                )
                segments = extract_attachment_text(
                    self.attachment_path,
                    transcription_model=self.transcription_model,
                    transcription_language=self.transcription_language,
                    ocr_language=self.ocr_language,
                )
                extraction_elapsed = (
                    time.perf_counter() - extraction_started_at
                )
                self._emit_progress(
                    f"Text ready in {_format_elapsed_time(extraction_elapsed)}; "
                    "generating answer with Ollama..."
                )
                generation_started_at = time.perf_counter()
                answer = answer_attachment_question(
                    segments,
                    self.question,
                    provider,
                )
                generation_elapsed = time.perf_counter() - generation_started_at
            else:
                if self.question is None or not self.attachment_sources:
                    raise ValueError(
                        "A question and at least one attachment are required for Q&A."
                    )
                extraction_started_at = time.perf_counter()
                self._emit_progress(
                    f"Extracting text from {len(self.attachment_sources)} "
                    "attachments (Whisper or OCR may be needed)..."
                )
                segments, warnings = _extract_attachment_question_segments(
                    self.attachment_sources,
                    self.transcription_model,
                    self.transcription_language,
                    self.ocr_language,
                )
                extraction_elapsed = (
                    time.perf_counter() - extraction_started_at
                )
                if not segments:
                    detail = "\n".join(warnings)
                    raise ValueError(
                        "No searchable text could be extracted from any "
                        f"attachment.\n{detail}"
                    )
                self._emit_progress(
                    f"Text ready in {_format_elapsed_time(extraction_elapsed)}; "
                    "generating answer with Ollama..."
                )
                generation_started_at = time.perf_counter()
                answer = answer_attachment_question(
                    segments,
                    self.question,
                    provider,
                    separate_sources=True,
                )
                generation_elapsed = time.perf_counter() - generation_started_at
                if warnings:
                    answer = replace(answer, warnings=tuple(warnings))
        except (OSError, RuntimeError, ValueError) as error:
            self.failed.emit(
                str(self.notebook_path),
                self.note_id,
                self.stored_name,
                self.model,
                self.task,
                str(error),
                self.note_generation,
            )
            return
        elapsed_seconds = time.perf_counter() - started_at
        if self.task == "summary":
            timing_summary = _format_elapsed_breakdown(
                elapsed_seconds,
                extraction_elapsed,
                generation_elapsed,
            )
            summary = f"{timing_summary}\n\n{summary}"
            self.summary_ready.emit(
                str(self.notebook_path),
                self.note_id,
                self.stored_name,
                self.model,
                summary,
            )
        elif self.task == "question":
            answer = replace(
                answer,
                elapsed_seconds=elapsed_seconds,
                extraction_elapsed_seconds=extraction_elapsed,
                generation_elapsed_seconds=generation_elapsed,
            )
            self.question_ready.emit(
                str(self.notebook_path),
                self.note_id,
                self.stored_name,
                self.model,
                self.note_generation,
                answer,
            )
        else:
            answer = replace(
                answer,
                elapsed_seconds=elapsed_seconds,
                extraction_elapsed_seconds=extraction_elapsed,
                generation_elapsed_seconds=generation_elapsed,
            )
            self.cross_question_ready.emit(
                str(self.notebook_path),
                self.note_id,
                self.model,
                self.note_generation,
                answer,
            )


class NoteTreeWidget(QTreeWidget):
    note_drop_requested = Signal(object, object, object)

    def __init__(self) -> None:
        super().__init__()
        self.setIndentation(self.indentation() // 2)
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
    drag_position_changed = Signal(float, float)
    drag_left = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)

    @staticmethod
    def _has_local_files(event: QDropEvent) -> bool:
        return any(url.isLocalFile() for url in event.mimeData().urls())

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._has_local_files(event):
            event.acceptProposedAction()
            self.drag_position_changed.emit(
                event.position().x(), event.position().y()
            )
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if self._has_local_files(event):
            event.acceptProposedAction()
            self.drag_position_changed.emit(
                event.position().x(), event.position().y()
            )
        else:
            super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self.drag_left.emit()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if self._has_local_files(event):
            self._emit_drop(event, event.position())
        else:
            super().dropEvent(event)
        self.drag_left.emit()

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
        self._attachment_qa_results: dict[str, AttachmentQuestionAnswer] = {}
        self._has_ai_attachments = False
        self._active_note_generation = 0
        self._editor_focus_target = "other"
        self._editor_selection_in_table = False
        self._loading_tree = False
        self._editor_ready = False
        self._pending_editor_focus = False
        self._editor_html = _load_editor_html()
        self._video_overlay: VideoPreviewOverlay | None = None
        self._attachment_ai_worker: AttachmentAiWorker | None = None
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
            "format.task_list",
            "insert.link",
            "insert.table",
            "insert.horizontal_rule",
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
        last_notebook_path = str(
            self.settings.value("lastNotebookPath", "", type=str)
        )
        startup_notebook = Path(last_notebook_path).expanduser() if last_notebook_path else None
        if (
            startup_notebook is None
            or not (startup_notebook / DATABASE_NAME).is_file()
        ):
            startup_notebook = default_notebook
        self._open_notebook(
            startup_notebook,
            create=startup_notebook == default_notebook,
        )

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
        file_menu.addSeparator()
        self.file_menu = file_menu
        self.exit_action = exit_action
        self.recent_notebook_actions: list[QAction] = []
        self._refresh_recent_notebooks()

        edit_menu = self.menuBar().addMenu("&Edit")
        edit_menu.addAction(
            self._create_action(
                "edit.undo",
                "Undo",
                self._undo_editor,
                shortcut="Ctrl+Z",
                icon="undo",
            )
        )
        edit_menu.addAction(
            self._create_action(
                "edit.redo",
                "Redo",
                self._redo_editor,
                shortcut="Ctrl+Y",
                icon="redo",
            )
        )
        edit_menu.addSeparator()
        edit_menu.addAction(
            self._create_action(
                "edit.find", "Find...", self._focus_search, shortcut="Ctrl+F"
            )
        )
        edit_menu.addSeparator()
        edit_menu.addAction(
            self._create_action(
                "edit.preferences",
                "Preferences...",
                self._show_preferences_dialog,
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
                "note.new_from_clipboard",
                "New Note from Clipboard",
                self._new_note_from_clipboard,
                "Ctrl+Shift+V",
                "note-clipboard",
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
        for key, text, callback, shortcut, icon in (
            (
                "format.bold",
                "Bold",
                lambda: self._apply_editor_command("bold"),
                "Ctrl+B",
                "bold",
            ),
            (
                "format.italic",
                "Italic",
                lambda: self._apply_editor_command("italic"),
                "Ctrl+I",
                "italic",
            ),
            (
                "format.strikethrough",
                "Strikethrough",
                lambda: self._apply_editor_command("strikeThrough"),
                None,
                "strikethrough",
            ),
        ):
            format_menu.addAction(
                self._create_action(
                    key,
                    text,
                    callback,
                    shortcut=shortcut,
                    icon=icon,
                )
            )
        format_menu.addSeparator()
        for key, text, block, icon in (
            ("format.heading_1", "Heading 1", "h1", "heading-1"),
            ("format.heading_2", "Heading 2", "h2", "heading-2"),
            ("format.quote", "Quote", "blockquote", "quote"),
            (
                "format.bulleted_list",
                "Bulleted List",
                "insertUnorderedList",
                "bulleted-list",
            ),
            (
                "format.numbered_list",
                "Numbered List",
                "insertOrderedList",
                "numbered-list",
            ),
            ("format.code_block", "Code Block", "pre", "code-block"),
            ("format.task_list", "Checklist", "taskList", "checklist"),
        ):
            if block in {"h1", "h2", "blockquote", "pre", "taskList"}:
                callback = lambda _checked=False, command=block: (
                    self._apply_editor_block(command)
                )
            else:
                callback = lambda _checked=False, command=block: (
                    self._apply_editor_command(command)
                )
            format_menu.addAction(
                self._create_action(key, text, callback, icon=icon)
            )

        insert_menu = self.menuBar().addMenu("&Insert")
        insert_menu.addAction(
            self._create_action(
                "insert.link",
                "Link...",
                self._insert_editor_link,
                icon="link",
            )
        )
        insert_menu.addAction(
            self._create_action(
                "insert.table",
                "Table...",
                self._insert_editor_table,
                icon="table",
            )
        )
        insert_menu.addAction(
            self._create_action(
                "insert.horizontal_rule",
                "Horizontal Rule",
                self._insert_editor_horizontal_rule,
                icon="horizontal-rule",
            )
        )

        view_menu = self.menuBar().addMenu("&View")
        markdown_action = self._create_action(
            "view.markdown",
            "Markdown Source Mode",
            self._set_markdown_mode,
            icon="markdown-source",
        )
        markdown_action.setCheckable(True)
        view_menu.addAction(markdown_action)
        reset_zoom_action = self._create_action(
            "view.reset_zoom",
            "Reset Zoom (100%)",
            self._reset_editor_zoom,
            shortcut="Ctrl+0",
            icon="zoom-reset",
        )
        view_menu.addAction(reset_zoom_action)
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
            "note.new_from_clipboard",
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
        toolbar_groups = (
            ("edit.undo", "edit.redo"),
            (
                "format.bold",
                "format.italic",
                "format.strikethrough",
            ),
            (
                "format.heading_1",
                "format.heading_2",
                "format.quote",
                "format.bulleted_list",
                "format.numbered_list",
                "format.code_block",
                "format.task_list",
            ),
            (
                "insert.horizontal_rule",
                "insert.table",
                "insert.link",
            ),
            ("view.markdown", "view.reset_zoom"),
        )
        for group in toolbar_groups:
            self.note_toolbar.addSeparator()
            for key in group:
                self.note_toolbar.addAction(self.actions[key])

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

    def _insert_editor_horizontal_rule(self) -> None:
        self.editor.page().runJavaScript("window.insertEditorHorizontalRule();")

    def _set_markdown_mode(self, markdown_mode: bool) -> None:
        self.editor.page().runJavaScript(
            f"window.setMarkdownSourceMode({str(markdown_mode).lower()});"
        )

    def _reset_editor_zoom(self) -> None:
        self.editor.setZoomFactor(1.0)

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
        self.editor.drag_position_changed.connect(
            self._update_attachment_drop_caret
        )
        self.editor.drag_left.connect(self._clear_attachment_drop_caret)
        self._video_overlay = VideoPreviewOverlay(self.editor)
        self._video_overlay.playback_error.connect(
            self._handle_video_playback_error
        )
        self._video_overlay.close_requested.connect(self._close_video_overlay)

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.addWidget(self.title_edit)

        self.editor_splitter = QSplitter(Qt.Orientation.Vertical)
        self.editor_splitter.setChildrenCollapsible(False)
        self.editor_splitter.addWidget(self.editor)

        attachment_panel = QWidget()
        attachment_layout = QVBoxLayout(attachment_panel)
        attachment_layout.setContentsMargins(0, 0, 0, 0)
        attachment_layout.setSpacing(4)
        attachment_header = QHBoxLayout()
        attachment_label = QLabel("Current note attachments")
        attachment_header.addWidget(attachment_label)
        attachment_header.addStretch(1)
        self.ask_all_attachments_button = QPushButton("Ask across files...")
        self.ask_all_attachments_button.setToolTip(
            "Ask one question using supported text and media attachments in this note."
        )
        self.ask_all_attachments_button.clicked.connect(
            self._ask_across_note_attachments
        )
        attachment_header.addWidget(self.ask_all_attachments_button)
        self.attachment_panel_toggle = QPushButton("Minimize")
        self.attachment_panel_toggle.setToolTip(
            "Minimize or restore the attachments panel."
        )
        self.attachment_panel_toggle.clicked.connect(
            self._toggle_attachment_panel
        )
        attachment_header.addWidget(self.attachment_panel_toggle)
        attachment_layout.addLayout(attachment_header)
        self.attachment_list = QListWidget()
        self.attachment_list.setIconSize(QSize(16, 16))
        self.attachment_list.setMinimumHeight(72)
        self.attachment_list.setToolTip(
            "Double-click to open; right-click for summary and question actions."
        )
        self.attachment_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.attachment_list.customContextMenuRequested.connect(
            self._show_attachment_context_menu
        )
        self.attachment_list.itemDoubleClicked.connect(
            self._open_attachment_list_item
        )
        attachment_layout.addWidget(self.attachment_list)
        self.editor_splitter.addWidget(attachment_panel)
        self.editor_splitter.setStretchFactor(0, 1)
        self.editor_splitter.setStretchFactor(1, 0)
        self.editor_splitter.setSizes([520, 150])
        right_layout.addWidget(self.editor_splitter, 1)
        self._attachment_panel_expanded_size = 150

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
            and event.key()
            in {
                Qt.Key.Key_Tab,
                Qt.Key.Key_Backtab,
                Qt.Key.Key_Return,
                Qt.Key.Key_Enter,
            }
        ):
            if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
                self._focus_editor_body()
            elif (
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
        self._active_note_generation += 1
        self.current_note_id = None
        self.current_markdown = ""
        self.current_note_metadata = {}
        self._attachment_qa_results.clear()
        self._refresh_attachment_list()
        last_note_id = self._last_active_note_id(path)
        self._refresh_tree(select_id=last_note_id)
        if last_note_id is not None and self.store.get_note(last_note_id) is not None:
            self._select_note(last_note_id)
        elif last_note_id is not None:
            self._remember_active_note(None, path)
        base_url = QUrl.fromLocalFile(str(path) + os.sep)
        self._editor_ready = False
        for key in self.editor_action_keys:
            self.actions[key].setEnabled(False)
        self.editor.setHtml(self._editor_html, base_url)
        self.setWindowTitle(f"XreePad — {path.name}")
        self.statusBar().showMessage(str(path))
        self.settings.setValue("lastNotebookPath", str(path))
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
            self.file_menu.addAction(empty_action)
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
            self.file_menu.addAction(action)
            self.recent_notebook_actions.append(action)

    def _remember_recent_notebook(self, path: Path) -> None:
        stored_paths = self.settings.value("recentNotebooks", [], type=list)
        recent_paths = _normalize_recent_notebooks(
            [item for item in stored_paths if isinstance(item, str)], path
        )
        self.settings.setValue("recentNotebooks", recent_paths)
        self._refresh_recent_notebooks()

    def _last_active_note_id(self, notebook_path: Path) -> str | None:
        note_ids = self.settings.value("lastActiveNotes", {})
        if not isinstance(note_ids, dict):
            return None
        note_id = note_ids.get(str(notebook_path))
        return note_id if isinstance(note_id, str) and note_id else None

    def _remember_active_note(
        self, note_id: str | None, notebook_path: Path | None = None
    ) -> None:
        path = notebook_path or self.notebook_path
        if path is None:
            return
        note_ids = self.settings.value("lastActiveNotes", {})
        if not isinstance(note_ids, dict):
            note_ids = {}
        if note_id is None:
            note_ids.pop(str(path), None)
        else:
            note_ids[str(path)] = note_id
        self.settings.setValue("lastActiveNotes", note_ids)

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
            self._active_note_generation += 1
            self._attachment_qa_results.clear()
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
        self._active_note_generation += 1
        self._attachment_qa_results.clear()
        self.current_note_id = note_id
        self._remember_active_note(note_id)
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

    def _new_note_from_clipboard(self) -> None:
        if self.store is None or not self._save_current_note():
            return
        text = QApplication.clipboard().text()
        if not text.strip():
            self._show_error("The clipboard does not contain any text.")
            return
        title = _title_from_pasted_text(text) or "New note"
        try:
            note_id = self.store.create_note(title=title, markdown=text)
        except (ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not create note from clipboard: {error}")
            return
        self._finish_note_creation(note_id)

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
        self._active_note_generation += 1
        self._attachment_qa_results.clear()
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

    def _update_image_width(
        self, note_id: str, stored_name: str, width: int
    ) -> None:
        if self.store is None or note_id != self.current_note_id:
            return
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name)
            or type(width) is not int
            or not 48 <= width <= 10_000
        ):
            self._show_error("Could not save image size: invalid image dimensions.")
            return
        try:
            note = self.store.get_note(note_id)
            attachments = self.store.list_attachments(note_id)
        except (KeyError, sqlite3.Error, ValueError) as error:
            self._show_error(f"Could not inspect image attachment: {error}")
            return
        if note is None:
            return
        if not any(
            attachment["stored_name"] == stored_name
            and str(attachment["content_type"]).startswith("image/")
            for attachment in attachments
        ):
            self._show_error("Could not save image size: attachment is not an image.")
            return
        metadata = dict(note["metadata"])
        try:
            image_widths = _validated_image_widths(
                metadata.get("image_widths", {})
            )
        except ValueError as error:
            self._show_error(f"Could not save image size: {error}")
            return
        image_widths[stored_name] = width
        metadata["image_widths"] = image_widths
        try:
            self.store.update_note_metadata(note_id, metadata)
        except (KeyError, OSError, sqlite3.Error, TypeError, ValueError) as error:
            self._show_error(f"Could not save image size: {error}")
            return
        self.current_note_metadata = metadata

    def _update_attachment_display_mode(
        self, note_id: str, stored_name: str, mode: str
    ) -> None:
        if self.store is None or note_id != self.current_note_id:
            return
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name)
            or not isinstance(mode, str)
            or mode not in {"hidden", "inline"}
        ):
            self._show_error("Could not change attachment display: invalid selection.")
            return
        try:
            note = self.store.get_note(note_id)
            attachments = self.store.list_attachments(note_id)
        except (KeyError, sqlite3.Error, ValueError) as error:
            self._show_error(f"Could not inspect attachment display: {error}")
            return
        if note is None:
            return
        attachment = next(
            (
                item for item in attachments
                if item["stored_name"] == stored_name
            ),
            None,
        )
        if attachment is None:
            self._show_error("Could not change attachment display: attachment not found.")
            return
        inline_supported = _supports_inline_attachment(
            stored_name,
            str(attachment["content_type"]),
        )
        if mode == "inline" and not inline_supported:
            self._show_error(
                "Inline preview is not supported for this attachment type."
            )
            return
        if mode == "hidden" and not inline_supported:
            self._show_error("This attachment has no inline preview to hide.")
            return
        metadata = dict(note["metadata"])
        try:
            display_modes = _validated_attachment_display_modes(
                metadata.get("attachment_display_modes")
            )
        except ValueError as error:
            self._show_error(f"Could not change attachment display: {error}")
            return
        display_modes[stored_name] = mode
        metadata["attachment_display_modes"] = display_modes
        try:
            self.store.update_note_metadata(note_id, metadata)
        except (KeyError, OSError, sqlite3.Error, TypeError, ValueError) as error:
            self._show_error(f"Could not save attachment display: {error}")
            return
        self.current_note_metadata = metadata
        self._send_current_document()

    def _send_current_document(self, previous_markdown: str | None = None) -> None:
        if not self._editor_ready:
            return
        self._stop_video_overlay()
        self._clear_inline_pdf_previews()
        try:
            html = self._markdown_to_html(self.current_markdown)
        except ValueError as error:
            self._show_error(f"Could not render note attachments: {error}")
            return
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
        summaries = self.current_note_metadata.get("attachment_summaries", {})
        if not isinstance(summaries, dict) or any(
            not isinstance(stored_name, str) or not isinstance(summary, str)
            for stored_name, summary in summaries.items()
        ):
            raise ValueError("Attachment summary metadata is invalid.")
        html = _markdown_to_html(
            markdown,
            summaries,
            self._attachment_qa_results,
            self.current_note_metadata.get("image_widths"),
            self.current_note_metadata.get("attachment_display_modes"),
        )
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
        html = _attachment_presentation_html_to_markdown(html)
        html = _note_image_wrappers_to_markdown(html)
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

    def _toggle_attachment_panel(self) -> None:
        if self.attachment_list.isVisible():
            sizes = self.editor_splitter.sizes()
            if len(sizes) == 2 and sizes[1] > 0:
                self._attachment_panel_expanded_size = sizes[1]
            self.attachment_list.hide()
            self.attachment_panel_toggle.setText("Restore")
            total_size = sum(sizes)
            self.editor_splitter.setSizes(
                [max(120, total_size - 40), min(total_size, 40)]
            )
            return

        self.attachment_list.show()
        self.attachment_panel_toggle.setText("Minimize")
        sizes = self.editor_splitter.sizes()
        total_size = sum(sizes)
        restored_size = min(
            max(self._attachment_panel_expanded_size, 100),
            max(100, total_size - 120),
        )
        self.editor_splitter.setSizes(
            [max(120, total_size - restored_size), restored_size]
        )

    def _update_attachment_drop_caret(self, x: float, y: float) -> None:
        self.editor.page().runJavaScript(
            "if (window.updateAttachmentDropCaret) "
            "window.updateAttachmentDropCaret("
            + json.dumps([x, y])
            + ");"
        )

    def _clear_attachment_drop_caret(self) -> None:
        self.editor.page().runJavaScript(
            "if (window.clearAttachmentDropCaret) "
            "window.clearAttachmentDropCaret();"
        )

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
        self._has_ai_attachments = False
        self._update_cross_attachment_question_button()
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
            stored_name = str(attachment["stored_name"])
            if Path(stored_name).suffix.casefold() in _AI_ATTACHMENT_SUFFIXES:
                self._has_ai_attachments = True
            item = QListWidgetItem(_attachment_icon(), name)
            item.setData(
                ATTACHMENT_NAME_ROLE,
                stored_name,
            )
            item.setToolTip(
                f"{name}\n"
                f"{attachment['file_size']} bytes\n"
                "Double-click to open with the system app; "
                "right-click for attachment actions."
            )
            self.attachment_list.addItem(item)
        self._update_cross_attachment_question_button()

    def _update_cross_attachment_question_button(self) -> None:
        self.ask_all_attachments_button.setEnabled(
            self._has_ai_attachments
            and self._attachment_ai_worker is None
        )

    def _show_preferences_dialog(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Preferences")
        dialog.setWindowIcon(_application_icon())
        dialog.setMinimumWidth(460)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()

        transcription_model = QComboBox(dialog)
        for model_size in _TRANSCRIPTION_MODEL_SIZES:
            transcription_model.addItem(model_size, model_size)
        previous_model = str(
            self.settings.value("ai/whisperModel", "base", type=str)
        )
        selected_model_index = transcription_model.findData(previous_model)
        transcription_model.setCurrentIndex(
            selected_model_index
            if selected_model_index >= 0
            else transcription_model.findData("base")
        )
        form.addRow("Speech model size:", transcription_model)

        transcription_language = QComboBox(dialog)
        for code, label in _whisper_language_options():
            transcription_language.addItem(label, code)
        previous_language = str(
            self.settings.value("ai/whisperLanguage", "auto", type=str)
        )
        language_index = transcription_language.findData(previous_language)
        transcription_language.setCurrentIndex(
            language_index if language_index >= 0 else 0
        )
        form.addRow("Speech language:", transcription_language)
        form.addRow(
            "",
            QLabel(
                "Auto-detect lets Whisper identify the spoken language. "
                "The model is downloaded when first used.",
                dialog,
            ),
        )

        ocr_language = QComboBox(dialog)
        ocr_language.setEditable(True)
        ocr_language.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        installed_ocr_languages: tuple[str, ...] = ()
        try:
            installed_ocr_languages = available_tesseract_languages()
        except AttachmentTextExtractionError as error:
            ocr_status_text = str(error)
        else:
            ocr_status_text = (
                "Installed Tesseract languages: "
                + ", ".join(installed_ocr_languages)
                + ". Use + to combine languages, for example eng+ind."
            )
            for language in installed_ocr_languages:
                ocr_language.addItem(language, language)
            if {"eng", "ind"}.issubset(installed_ocr_languages):
                ocr_language.addItem("eng+ind", "eng+ind")
        previous_ocr_language = str(
            self.settings.value(
                "ai/ocrLanguage",
                os.environ.get("XREEPAD_OCR_LANGUAGE", "eng"),
                type=str,
            )
        )
        ocr_language.setCurrentText(previous_ocr_language)
        form.addRow("OCR language(s):", ocr_language)
        ocr_status = QLabel(ocr_status_text, dialog)
        ocr_status.setWordWrap(True)
        form.addRow("", ocr_status)

        ollama_model = QComboBox(dialog)
        installed_ollama_models: list[str] = []
        try:
            installed_ollama_models = OllamaProvider(
                timeout_seconds=5
            ).list_models()
        except LocalModelProviderError as error:
            ollama_status_text = f"Could not list Ollama models: {error}"
        else:
            ollama_status_text = (
                "Choose a locally installed Ollama model for summaries and Q&A."
                if installed_ollama_models
                else "No Ollama models are installed. Run `ollama pull qwen3:4b`."
            )
            for model in installed_ollama_models:
                ollama_model.addItem(model, model)
        previous_ollama_model = str(
            self.settings.value("ai/ollamaModel", "", type=str)
        )
        if installed_ollama_models:
            model_index = ollama_model.findData(previous_ollama_model)
            ollama_model.setCurrentIndex(model_index if model_index >= 0 else 0)
        else:
            ollama_model.addItem(
                previous_ollama_model or "Ollama unavailable",
                previous_ollama_model,
            )
            ollama_model.setEnabled(False)
        form.addRow("Ollama model:", ollama_model)
        ollama_status = QLabel(ollama_status_text, dialog)
        ollama_status.setWordWrap(True)
        form.addRow("", ollama_status)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel,
            dialog,
        )

        def save_preferences() -> None:
            language = ocr_language.currentText().strip()
            language_codes = language.split("+")
            if (
                not language
                or not all(
                    re.fullmatch(r"[A-Za-z0-9_]+", code)
                    for code in language_codes
                )
            ):
                QMessageBox.warning(
                    dialog,
                    "Invalid OCR language",
                    "Enter one or more Tesseract language codes separated by '+'.",
                )
                return
            if installed_ocr_languages and any(
                code not in installed_ocr_languages for code in language_codes
            ):
                QMessageBox.warning(
                    dialog,
                    "OCR language unavailable",
                    "Choose only languages installed in Tesseract.",
                )
                return

            model_size = transcription_model.currentData()
            speech_language = transcription_language.currentData()
            self.settings.setValue("ai/whisperModel", model_size)
            self.settings.setValue("ai/whisperLanguage", speech_language)
            self.settings.setValue("ai/ocrLanguage", language)
            if installed_ollama_models:
                self.settings.setValue(
                    "ai/ollamaModel",
                    ollama_model.currentData(),
                )
            dialog.accept()

        buttons.accepted.connect(save_preferences)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _transcription_model_for_sources(
        self,
        paths: tuple[Path, ...],
    ) -> str | None:
        if not any(
            path.suffix.casefold() in MEDIA_ATTACHMENT_SUFFIXES
            for path in paths
        ):
            return "base"
        model = str(self.settings.value("ai/whisperModel", "base", type=str))
        if model not in _TRANSCRIPTION_MODEL_SIZES:
            self._show_error(
                "Select a valid speech model size in Edit > Preferences."
            )
            return None
        return model

    def _transcription_language_for_sources(
        self,
        paths: tuple[Path, ...],
    ) -> tuple[bool, str | None]:
        if not any(
            path.suffix.casefold() in MEDIA_ATTACHMENT_SUFFIXES
            for path in paths
        ):
            return True, None
        language = str(
            self.settings.value("ai/whisperLanguage", "auto", type=str)
        )
        if language == "auto":
            return True, None
        supported_languages = {code for code, _ in _whisper_language_options()}
        if language not in supported_languages:
            self._show_error(
                "Select a valid speech language in Edit > Preferences."
            )
            return False, None
        return True, language

    def _selected_ocr_language(self) -> str:
        return str(
            self.settings.value(
                "ai/ocrLanguage",
                os.environ.get("XREEPAD_OCR_LANGUAGE", "eng"),
                type=str,
            )
        )

    def _select_ollama_model(self) -> str | None:
        try:
            models = OllamaProvider(timeout_seconds=5).list_models()
        except LocalModelProviderError as error:
            self._show_error(f"Could not list locally installed Ollama models: {error}")
            return None
        if not models:
            self._show_error(
                "No Ollama models are installed. Run `ollama pull qwen3:4b` "
                "then select one in Edit > Preferences."
            )
            return None

        model = str(self.settings.value("ai/ollamaModel", "", type=str)).strip()
        if model not in models:
            if not model:
                model, accepted = QInputDialog.getItem(
                    self,
                    "Select Ollama model",
                    "Choose an installed Ollama model:",
                    models,
                    0,
                    False,
                )
                if not accepted or model not in models:
                    return None
                self.settings.setValue("ai/ollamaModel", model)
                return model
            message = (
                f"The preferred Ollama model '{model}' is not installed. "
                "Choose another model in Edit > Preferences."
            )
            self._show_error(message)
            return None
        return model

    def _generate_attachment_summary(self, stored_name: str) -> None:
        if (
            self.store is None
            or self.current_note_id is None
            or self.notebook_path is None
        ):
            self._show_error("Select a note before summarizing an attachment.")
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name):
            self._show_error("This attachment path is not valid.")
            return
        if self._attachment_ai_worker is not None:
            self.statusBar().showMessage(
                "Another attachment AI task is already running."
            )
            return
        note_id = self.current_note_id
        try:
            attachment = next(
                (
                    item
                    for item in self.store.list_attachments(note_id)
                    if item["stored_name"] == stored_name
                ),
                None,
            )
            if attachment is None:
                raise ValueError("This attachment does not belong to the active note.")
            path = self.store.attachment_path(stored_name)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not prepare attachment summary: {error}")
            return
        if path.suffix.casefold() not in _AI_ATTACHMENT_SUFFIXES:
            self._show_error(
                "Summaries are supported for text, PDF, audio, and video files."
            )
            return
        if not path.is_file():
            self._show_error(f"Attachment not found: {stored_name}")
            return

        if not self._save_current_note():
            return
        try:
            self._clear_attachment_summary_result(note_id, stored_name)
        except (KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not clear the previous attachment summary: {error}")
            return

        transcription_model = self._transcription_model_for_sources((path,))
        if transcription_model is None:
            return
        language_valid, transcription_language = (
            self._transcription_language_for_sources((path,))
        )
        if not language_valid:
            return
        model = self._select_ollama_model()
        if model is None:
            return

        worker = AttachmentAiWorker(
            self.notebook_path,
            note_id,
            stored_name,
            path,
            model,
            "summary",
            self,
            self._active_note_generation,
            transcription_model=transcription_model,
            transcription_language=transcription_language,
            ocr_language=self._selected_ocr_language(),
        )
        self._attachment_ai_worker = worker
        self._update_cross_attachment_question_button()
        worker.summary_ready.connect(self._attachment_summary_completed)
        worker.question_ready.connect(self._attachment_question_completed)
        worker.failed.connect(self._attachment_ai_failed)
        worker.progress.connect(self._attachment_ai_progress)
        worker.finished.connect(
            lambda current_worker=worker: self._attachment_ai_worker_finished(
                current_worker
            )
        )
        self._set_attachment_summary_status(
            stored_name,
            "generating",
            "Preparing attachment text...",
        )
        self.statusBar().showMessage(f"Preparing summary for {path.name}...")
        worker.start()

    def _ask_attachment_question(
        self,
        stored_name: str,
        question: str,
    ) -> None:
        had_existing_result = (
            self._attachment_qa_results.pop(stored_name, None) is not None
        )
        question = question.strip()
        if not question:
            self._set_attachment_question_status(
                stored_name,
                "error",
                "Enter a question about the attachment.",
            )
            return
        if (
            self.store is None
            or self.current_note_id is None
            or self.notebook_path is None
        ):
            self._show_error("Select a note before asking about an attachment.")
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", stored_name):
            self._set_attachment_question_status(
                stored_name,
                "error",
                "This attachment path is not valid.",
            )
            return
        if self._attachment_ai_worker is not None:
            self._set_attachment_question_status(
                stored_name,
                "error",
                "Another attachment AI task is already running.",
            )
            return

        note_id = self.current_note_id
        try:
            attachment = next(
                (
                    item
                    for item in self.store.list_attachments(note_id)
                    if item["stored_name"] == stored_name
                ),
                None,
            )
            if attachment is None:
                raise ValueError("This attachment does not belong to the active note.")
            path = self.store.attachment_path(stored_name)
        except (OSError, ValueError, sqlite3.Error) as error:
            self._set_attachment_question_status(
                stored_name,
                "error",
                str(error),
            )
            self._show_error(f"Could not prepare attachment question: {error}")
            return
        if path.suffix.casefold() not in _AI_ATTACHMENT_SUFFIXES:
            message = (
                "Questions are supported for text, PDF, audio, and video files."
            )
            self._set_attachment_question_status(stored_name, "error", message)
            self._show_error(message)
            return
        if not path.is_file():
            message = f"Attachment not found: {stored_name}"
            self._set_attachment_question_status(stored_name, "error", message)
            self._show_error(message)
            return

        transcription_model = self._transcription_model_for_sources((path,))
        if transcription_model is None:
            return
        language_valid, transcription_language = (
            self._transcription_language_for_sources((path,))
        )
        if not language_valid:
            return
        model = self._select_ollama_model()
        if model is None:
            return
        if not self._save_current_note():
            return
        if had_existing_result:
            self._send_current_document()

        worker = AttachmentAiWorker(
            self.notebook_path,
            note_id,
            stored_name,
            path,
            model,
            "question",
            self,
            self._active_note_generation,
            question,
            transcription_model=transcription_model,
            transcription_language=transcription_language,
            ocr_language=self._selected_ocr_language(),
        )
        self._attachment_ai_worker = worker
        self._update_cross_attachment_question_button()
        worker.summary_ready.connect(self._attachment_summary_completed)
        worker.question_ready.connect(self._attachment_question_completed)
        worker.failed.connect(self._attachment_ai_failed)
        worker.progress.connect(self._attachment_ai_progress)
        worker.finished.connect(
            lambda current_worker=worker: self._attachment_ai_worker_finished(
                current_worker
            )
        )
        self._set_attachment_question_status(
            stored_name,
            "answering",
            "Preparing attachment text...",
        )
        self.statusBar().showMessage(
            f"Preparing to answer a question about {path.name}..."
        )
        worker.start()

    def _ask_across_note_attachments(self) -> None:
        if (
            self.store is None
            or self.current_note_id is None
            or self.notebook_path is None
        ):
            self._show_error("Select a note before asking about its attachments.")
            return
        if self._attachment_ai_worker is not None:
            self.statusBar().showMessage(
                "Another attachment AI task is already running."
            )
            return

        note_id = self.current_note_id
        try:
            attachments = self.store.list_attachments(note_id)
            sources = []
            for index, attachment in enumerate(attachments, start=1):
                stored_name = str(attachment["stored_name"])
                if Path(stored_name).suffix.casefold() not in _AI_ATTACHMENT_SUFFIXES:
                    continue
                path = self.store.attachment_path(stored_name)
                if not path.is_file():
                    raise ValueError(f"Attachment not found: {stored_name}")
                source_name = (
                    f"Attachment {index}: {attachment['original_name']}"
                )
                sources.append((source_name, path))
        except (OSError, ValueError, sqlite3.Error) as error:
            self._show_error(f"Could not prepare attachment question: {error}")
            return
        if not sources:
            self._show_error(
                "This note has no supported text, PDF, audio, or video attachments."
            )
            return

        question, accepted = QInputDialog.getMultiLineText(
            self,
            "Ask across attachments",
            "Question for supported text and media attachments:",
        )
        if not accepted:
            return
        question = question.strip()
        if not question:
            self._show_error("Enter a question about the attachments.")
            return

        transcription_model = self._transcription_model_for_sources(
            tuple(path for _, path in sources)
        )
        if transcription_model is None:
            return
        language_valid, transcription_language = (
            self._transcription_language_for_sources(
                tuple(path for _, path in sources)
            )
        )
        if not language_valid:
            return
        model = self._select_ollama_model()
        if model is None:
            return
        if not self._save_current_note():
            return

        worker = AttachmentAiWorker(
            notebook_path=self.notebook_path,
            note_id=note_id,
            stored_name="",
            attachment_path=None,
            model=model,
            task="cross_question",
            parent=self,
            note_generation=self._active_note_generation,
            question=question,
            attachment_sources=tuple(sources),
            transcription_model=transcription_model,
            transcription_language=transcription_language,
            ocr_language=self._selected_ocr_language(),
        )
        self._attachment_ai_worker = worker
        self._update_cross_attachment_question_button()
        worker.summary_ready.connect(self._attachment_summary_completed)
        worker.question_ready.connect(self._attachment_question_completed)
        worker.cross_question_ready.connect(
            self._cross_attachment_question_completed
        )
        worker.failed.connect(self._attachment_ai_failed)
        worker.progress.connect(self._attachment_ai_progress)
        worker.finished.connect(
            lambda current_worker=worker: self._attachment_ai_worker_finished(
                current_worker
            )
        )
        self.statusBar().showMessage(
            f"Preparing to search {len(sources)} attachment(s)..."
        )
        worker.start()

    def _set_attachment_summary_status(
        self,
        stored_name: str,
        status: str,
        message: str = "",
    ) -> None:
        self.editor.page().runJavaScript(
            "if (window.setAttachmentSummaryStatus) "
            "window.setAttachmentSummaryStatus("
            + json.dumps(stored_name)
            + ", "
            + json.dumps(status)
            + ", "
            + json.dumps(message)
            + ");"
        )

    def _set_attachment_question_status(
        self,
        stored_name: str,
        status: str,
        message: str = "",
    ) -> None:
        self.editor.page().runJavaScript(
            "if (window.setAttachmentQuestionStatus) "
            "window.setAttachmentQuestionStatus("
            + json.dumps(stored_name)
            + ", "
            + json.dumps(status)
            + ", "
            + json.dumps(message)
            + ");"
        )

    def _attachment_ai_progress(
        self,
        notebook_path: str,
        note_id: str,
        stored_name: str,
        task: str,
        note_generation: int,
        message: str,
    ) -> None:
        if task == "summary":
            if not self._is_active_summary_target(notebook_path, note_id):
                return
            self._set_attachment_summary_status(
                stored_name,
                "generating",
                message,
            )
        else:
            if not self._is_active_question_target(
                notebook_path,
                note_id,
                note_generation,
            ):
                return
            if task == "question":
                self._set_attachment_question_status(
                    stored_name,
                    "answering",
                    message,
                )
        self.statusBar().showMessage(message)

    def _attachment_summary_completed(
        self,
        notebook_path: str,
        note_id: str,
        stored_name: str,
        model: str,
        summary: str,
    ) -> None:
        try:
            self._save_attachment_summary_result(
                Path(notebook_path),
                note_id,
                stored_name,
                summary,
            )
        except (KeyError, OSError, TypeError, ValueError, sqlite3.Error) as error:
            if self._is_active_summary_target(notebook_path, note_id):
                self._set_attachment_summary_status(
                    stored_name,
                    "error",
                    str(error),
                )
            self._show_error(f"Could not save attachment summary: {error}")
            return
        self.statusBar().showMessage(
            f"Summary generated with {model} and saved to the note.",
            5000,
        )

    def _show_attachment_summary_result(
        self,
        stored_name: str,
        summary: str,
    ) -> None:
        message_box = QMessageBox(self)
        message_box.setWindowTitle(f"Summary: {stored_name}")
        message_box.setTextFormat(Qt.TextFormat.PlainText)
        message_box.setText(summary)
        message_box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        message_box.exec()

    def _attachment_question_completed(
        self,
        notebook_path: str,
        note_id: str,
        stored_name: str,
        model: str,
        note_generation: int,
        answer: object,
    ) -> None:
        if not self._is_active_question_target(
            notebook_path,
            note_id,
            note_generation,
        ):
            return
        if not isinstance(answer, AttachmentQuestionAnswer):
            message = "The attachment answer was invalid."
            self._set_attachment_question_status(stored_name, "error", message)
            self._show_error(message)
            return
        self._attachment_qa_results[stored_name] = answer
        self._send_current_document()
        self.statusBar().showMessage(
            f"Answered with {model}. This result is temporary.",
            5000,
        )

    def _cross_attachment_question_completed(
        self,
        notebook_path: str,
        note_id: str,
        model: str,
        note_generation: int,
        answer: object,
    ) -> None:
        if not self._is_active_question_target(
            notebook_path,
            note_id,
            note_generation,
        ):
            return
        if not isinstance(answer, AttachmentQuestionAnswer):
            self._show_error("The attachment answer was invalid.")
            return

        elapsed_text = (
            _format_elapsed_breakdown(
                answer.elapsed_seconds,
                answer.extraction_elapsed_seconds,
                answer.generation_elapsed_seconds,
            )
            + "\n\n"
            if answer.elapsed_seconds is not None
            else ""
        )
        answer_text = (
            f"{elapsed_text}Question: {answer.question}\n\n{answer.answer}"
        )
        if answer.warnings:
            answer_text += (
                "\n\nAttachments with extraction issues:\n"
                + "\n".join(f"- {warning}" for warning in answer.warnings)
            )
        message_box = QMessageBox(self)
        message_box.setWindowTitle("Answer across attachments")
        message_box.setTextFormat(Qt.TextFormat.PlainText)
        message_box.setText(answer_text)
        message_box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        message_box.exec()
        self.statusBar().showMessage(
            f"Answered across attachments with {model}. This result is temporary.",
            5000,
        )

    def _attachment_ai_failed(
        self,
        notebook_path: str,
        note_id: str,
        stored_name: str,
        model: str,
        task: str,
        error: str,
        note_generation: int,
    ) -> None:
        if task == "summary":
            is_active = self._is_active_summary_target(notebook_path, note_id)
        else:
            is_active = self._is_active_question_target(
                notebook_path,
                note_id,
                note_generation,
            )
        if not is_active:
            return
        if task == "summary":
            self._set_attachment_summary_status(
                stored_name,
                "error",
                error,
            )
            self._show_error(f"Could not summarize attachment with {model}: {error}")
        elif task == "cross_question":
            self._show_error(
                f"Could not answer across attachments with {model}: {error}"
            )
        else:
            self._set_attachment_question_status(stored_name, "error", error)
            self._show_error(
                f"Could not answer attachment question with {model}: {error}"
            )

    def _save_attachment_summary_result(
        self,
        notebook_path: Path,
        note_id: str,
        stored_name: str,
        summary: str,
    ) -> None:
        notebook_path = notebook_path.expanduser().resolve()
        if self.store is not None and self.notebook_path == notebook_path:
            store = self.store
            uses_active_store = True
        else:
            if not (notebook_path / DATABASE_NAME).is_file():
                raise ValueError("The source notebook is no longer available.")
            store = NotebookStore(notebook_path)
            uses_active_store = False

        try:
            note = store.get_note(note_id)
            if note is None:
                raise KeyError("The source note no longer exists.")
            attachments = store.list_attachments(note_id)
            if not any(item["stored_name"] == stored_name for item in attachments):
                raise ValueError("The attachment no longer belongs to the source note.")

            metadata = dict(note["metadata"])
            stored_summaries = metadata.get("attachment_summaries", {})
            if not isinstance(stored_summaries, dict) or any(
                not isinstance(name, str) or not isinstance(text, str)
                for name, text in stored_summaries.items()
            ):
                raise ValueError("Attachment summary metadata is invalid.")
            summaries = dict(stored_summaries)
            summaries[stored_name] = summary
            metadata["attachment_summaries"] = summaries
            store.update_note_metadata(note_id, metadata)
        finally:
            if not uses_active_store:
                store.close()

        if (
            self.notebook_path == notebook_path
            and self.current_note_id == note_id
        ):
            self.current_note_metadata = metadata
            self._send_current_document()

    def _clear_attachment_summary_result(
        self,
        note_id: str,
        stored_name: str,
    ) -> None:
        if self.store is None or self.current_note_id != note_id:
            raise ValueError("The source note is no longer active.")
        metadata = dict(self.current_note_metadata)
        stored_summaries = metadata.get("attachment_summaries", {})
        if not isinstance(stored_summaries, dict) or any(
            not isinstance(name, str) or not isinstance(text, str)
            for name, text in stored_summaries.items()
        ):
            raise ValueError("Attachment summary metadata is invalid.")
        if stored_name not in stored_summaries:
            return

        summaries = dict(stored_summaries)
        del summaries[stored_name]
        if summaries:
            metadata["attachment_summaries"] = summaries
        else:
            metadata.pop("attachment_summaries", None)
        self.store.update_note_metadata(note_id, metadata)
        self.current_note_metadata = metadata
        self._send_current_document()

    def _is_active_summary_target(
        self,
        notebook_path: str,
        note_id: str,
    ) -> bool:
        return (
            self.notebook_path == Path(notebook_path)
            and self.current_note_id == note_id
        )

    def _is_active_question_target(
        self,
        notebook_path: str,
        note_id: str,
        note_generation: int,
    ) -> bool:
        return (
            self._is_active_summary_target(notebook_path, note_id)
            and self._active_note_generation == note_generation
        )

    def _attachment_ai_worker_finished(
        self,
        worker: AttachmentAiWorker,
    ) -> None:
        if self._attachment_ai_worker is worker:
            self._attachment_ai_worker = None
            self._update_cross_attachment_question_button()
        worker.deleteLater()

    def _show_attachment_context_menu(self, position: QPoint) -> None:
        item = self.attachment_list.itemAt(position)
        if item is None:
            return
        stored_name = item.data(ATTACHMENT_NAME_ROLE)
        if not isinstance(stored_name, str):
            return

        menu = QMenu(self)
        if Path(stored_name).suffix.casefold() in _AI_ATTACHMENT_SUFFIXES:
            summary_action = menu.addAction("Summarize attachment")
            summary_action.triggered.connect(
                lambda: self._generate_attachment_summary(stored_name)
            )
            summaries = self.current_note_metadata.get("attachment_summaries", {})
            if isinstance(summaries, dict) and isinstance(
                summaries.get(stored_name), str
            ):
                view_summary_action = menu.addAction("View saved summary")
                view_summary_action.triggered.connect(
                    lambda: self._show_saved_attachment_summary(stored_name)
                )
            question_action = menu.addAction("Ask about attachment...")
            question_action.triggered.connect(
                lambda: self._ask_attachment_question_from_menu(stored_name)
            )
        if menu.actions():
            menu.exec(self.attachment_list.mapToGlobal(position))

    def _show_saved_attachment_summary(self, stored_name: str) -> None:
        summaries = self.current_note_metadata.get("attachment_summaries", {})
        summary = summaries.get(stored_name) if isinstance(summaries, dict) else None
        if not isinstance(summary, str) or not summary:
            self._show_error("There is no saved summary for this attachment.")
            return
        self._show_attachment_summary_result(stored_name, summary)

    def _ask_attachment_question_from_menu(self, stored_name: str) -> None:
        question, accepted = QInputDialog.getMultiLineText(
            self,
            "Ask about attachment",
            "Question about this attachment:",
        )
        if accepted:
            self._ask_attachment_question(stored_name, question)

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
        dialog.setFixedWidth(480)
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

        version = QLabel(f"Version {__version__}", dialog)
        copyright_notice = QLabel("Copyright © Aksan", dialog)
        license_notice = QLabel(
            "Licensed under the GNU General Public License, version 3 "
            "(GPL-3.0-only).",
            dialog,
        )
        warranty_notice = QLabel(
            "This program comes with ABSOLUTELY NO WARRANTY. This is free "
            "software, and you may redistribute it under the terms of GPLv3.",
            dialog,
        )
        warranty_notice.setWordWrap(True)
        layout.addWidget(version)
        layout.addWidget(copyright_notice)
        layout.addWidget(license_notice)
        layout.addWidget(warranty_notice)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        license_button = QPushButton("View License", dialog)
        third_party_button = QPushButton("Third-Party Licenses", dialog)
        source_button = QPushButton("Source Code", dialog)
        buttons.addButton(
            license_button,
            QDialogButtonBox.ButtonRole.ActionRole,
        )
        buttons.addButton(
            third_party_button,
            QDialogButtonBox.ButtonRole.ActionRole,
        )
        buttons.addButton(
            source_button,
            QDialogButtonBox.ButtonRole.ActionRole,
        )
        license_button.clicked.connect(
            lambda _checked=False: self._show_license_dialog()
        )
        third_party_button.clicked.connect(
            lambda _checked=False: self._show_third_party_licenses()
        )
        source_button.clicked.connect(
            lambda: self._open_link("https://github.com/aksan-kurdin/xreepad")
        )
        layout.addWidget(buttons)
        dialog.exec()

    def _show_license_dialog(self) -> None:
        try:
            license_text = _read_gpl_license()
        except OSError as error:
            self._show_error(f"Could not read the GPL license: {error}")
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("GNU General Public License v3")
        dialog.setWindowIcon(_application_icon())
        dialog.resize(760, 600)
        layout = QVBoxLayout(dialog)
        text = QTextBrowser(dialog)
        text.setPlainText(license_text)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _show_third_party_licenses(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Third-Party Licenses")
        dialog.setWindowIcon(_application_icon())
        dialog.setMinimumSize(560, 360)
        layout = QVBoxLayout(dialog)
        notices = QTextBrowser(dialog)
        notices.setOpenExternalLinks(True)
        notices.setHtml(
            "<p>License information for XreePad's direct dependencies:</p>"
            "<ul>"
            "<li><a href='https://doc.qt.io/qtforpython-6/licenses.html'>"
            "PySide6 / Qt for Python</a> — licensing and third-party notices</li>"
            "<li><a href='https://github.com/executablebooks/markdown-it-py/"
            "blob/master/LICENSE'>markdown-it-py</a> — MIT</li>"
            "<li><a href='https://github.com/matthewwithanm/python-markdownify/"
            "blob/develop/LICENSE'>markdownify</a> — MIT</li>"
            "<li><a href='https://github.com/SYSTRAN/faster-whisper/blob/"
            "master/LICENSE'>faster-whisper (optional)</a> — MIT</li>"
            "<li><a href='https://github.com/PyAV-Org/PyAV/blob/main/"
            "LICENSE.txt'>av (optional)</a> — BSD 3-Clause</li>"
            "</ul>"
            "<p>Transitive dependencies may include additional notices.</p>"
        )
        layout.addWidget(notices)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _stop_attachment_ai_worker(self) -> None:
        worker = self._attachment_ai_worker
        if worker is None:
            return
        self._attachment_ai_worker = None
        if worker.isRunning():
            # The worker only reads attachments; shutdown must abandon its AI call.
            worker.terminate()
            worker.wait()

    def closeEvent(self, event) -> None:
        self._stop_attachment_ai_worker()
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
