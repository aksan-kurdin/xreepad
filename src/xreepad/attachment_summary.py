from __future__ import annotations

from collections.abc import Sequence

from xreepad.ai_providers import TextGenerationProvider
from xreepad.attachment_context import (
    AttachmentContextChunk,
    chunk_attachment_text,
)
from xreepad.attachment_text import AttachmentTextSegment


_SUMMARY_SYSTEM_PROMPT = (
    "Summarize only the supplied attachment content. Do not invent facts. "
    "Write concise Markdown bullets and cite each factual point using exact "
    "source labels in square brackets, such as [PDF page 2] or [line 14]."
)
_MAX_BATCH_CHARS = 6000


class AttachmentSummaryError(ValueError):
    """Raised when a source-grounded attachment summary cannot be produced."""


def summarize_attachment(
    segments: Sequence[AttachmentTextSegment],
    provider: TextGenerationProvider,
) -> str:
    chunks = chunk_attachment_text(segments)
    if not chunks:
        raise AttachmentSummaryError("The attachment contains no extractable text.")

    batches = _group_chunks(chunks)
    partial_summaries: list[tuple[str, tuple[str, ...]]] = []
    for batch in batches:
        source_labels = tuple(
            dict.fromkeys(
                label for chunk in batch for label in chunk.source_labels
            )
        )
        context = _format_chunks(batch)
        prompt = (
            "Summarize this attachment section. Include the provided source "
            "labels in square brackets with the relevant facts.\n\n"
            f"{context}"
        )
        partial = _generate(provider, prompt)
        citations = _find_citations(partial, source_labels)
        if not citations:
            raise AttachmentSummaryError(
                "The model summary did not contain a valid source citation."
            )
        partial_summaries.append((partial, citations))

    if len(partial_summaries) == 1:
        return partial_summaries[0][0]

    final_sources = tuple(
        dict.fromkeys(
            citation
            for _, citations in partial_summaries
            for citation in citations
        )
    )
    final_prompt = (
        "Combine these section summaries into one concise overall summary. "
        "Keep factual statements grounded and retain at least one exact source "
        "citation from every section. Do not add information.\n\n"
        + "\n\n".join(
            f"Section sources: "
            f"{', '.join(f'[{label}]' for label in citations)}\n{summary}"
            for summary, citations in partial_summaries
        )
    )
    final_summary = _generate(provider, final_prompt)
    final_citations = set(_find_citations(final_summary, final_sources))
    if any(
        not final_citations.intersection(citations)
        for _, citations in partial_summaries
    ):
        raise AttachmentSummaryError(
            "The overall summary did not preserve citations from every section."
        )
    return final_summary


def _group_chunks(
    chunks: Sequence[AttachmentContextChunk],
) -> list[list[AttachmentContextChunk]]:
    batches: list[list[AttachmentContextChunk]] = []
    current: list[AttachmentContextChunk] = []
    current_chars = 0
    for chunk in chunks:
        if current and current_chars + len(chunk.text) > _MAX_BATCH_CHARS:
            batches.append(current)
            current = []
            current_chars = 0
        current.append(chunk)
        current_chars += len(chunk.text)
    if current:
        batches.append(current)
    return batches


def _format_chunks(chunks: Sequence[AttachmentContextChunk]) -> str:
    return "\n\n".join(
        f"Source references: "
        f"{', '.join(f'[{label}]' for label in chunk.source_labels)}\n"
        f"{chunk.text}"
        for chunk in chunks
    )


def _generate(provider: TextGenerationProvider, prompt: str) -> str:
    response = provider.generate(_SUMMARY_SYSTEM_PROMPT, prompt)
    if not isinstance(response, str) or not response.strip():
        raise AttachmentSummaryError("The model returned an empty summary.")
    return response.strip()


def _find_citations(
    summary: str,
    source_labels: Sequence[str],
) -> tuple[str, ...]:
    return tuple(
        label for label in source_labels if f"[{label}]" in summary
    )
