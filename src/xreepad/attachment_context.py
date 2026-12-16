from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Sequence

from xreepad.attachment_text import AttachmentTextSegment


_TOKEN_PATTERN = re.compile(r"\w+", re.UNICODE)
_QUERY_STOPWORDS = {
    "a",
    "about",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "does",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "say",
    "says",
    "the",
    "this",
    "to",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
}
_DEFAULT_CHUNK_SIZE = 1200
_DEFAULT_CHUNK_OVERLAP = 150


@dataclass(frozen=True)
class AttachmentContextChunk:
    text: str
    source_labels: tuple[str, ...]
    start_offset: int
    end_offset: int


@dataclass(frozen=True)
class AttachmentContextMatch:
    chunk: AttachmentContextChunk
    score: float


def chunk_attachment_text(
    segments: Sequence[AttachmentTextSegment],
    *,
    max_chars: int = _DEFAULT_CHUNK_SIZE,
    overlap_chars: int = _DEFAULT_CHUNK_OVERLAP,
) -> list[AttachmentContextChunk]:
    if max_chars < 1:
        raise ValueError("Chunk size must be greater than zero")
    if overlap_chars < 0 or overlap_chars >= max_chars:
        raise ValueError("Chunk overlap must be non-negative and smaller than chunk size")

    text_parts = []
    source_ranges: list[tuple[int, int, str]] = []
    text_length = 0
    for segment in segments:
        if not segment.text:
            continue
        if text_parts:
            text_parts.append("\n")
            text_length += 1
        start = text_length
        text_parts.append(segment.text)
        text_length += len(segment.text)
        source_ranges.append((start, text_length, segment.source_label))

    text = "".join(text_parts)
    if not text:
        return []

    chunks = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        source_labels = tuple(
            dict.fromkeys(
                label
                for source_start, source_end, label in source_ranges
                if source_start < end and source_end > start
            )
        )
        chunks.append(
            AttachmentContextChunk(
                text=text[start:end],
                source_labels=source_labels,
                start_offset=start,
                end_offset=end,
            )
        )
        if end == len(text):
            break
        start = end - overlap_chars
    return chunks


def search_attachment_context(
    chunks: Sequence[AttachmentContextChunk],
    query: str,
    *,
    max_results: int = 5,
) -> list[AttachmentContextMatch]:
    if max_results < 1:
        raise ValueError("Maximum results must be greater than zero")

    query_terms = [
        term
        for term in _TOKEN_PATTERN.findall(query.casefold())
        if term not in _QUERY_STOPWORDS
    ]
    if not query_terms or not chunks:
        return []

    document_terms = [
        Counter(_TOKEN_PATTERN.findall(chunk.text.casefold()))
        for chunk in chunks
    ]
    document_lengths = [sum(terms.values()) for terms in document_terms]
    nonempty_lengths = [length for length in document_lengths if length]
    if not nonempty_lengths:
        return []

    average_length = sum(nonempty_lengths) / len(nonempty_lengths)
    document_frequency = Counter(
        term
        for terms in document_terms
        for term in terms
    )
    query_frequency = Counter(query_terms)
    matches = []
    for index, terms in enumerate(document_terms):
        length = document_lengths[index]
        if not length:
            continue
        score = 0.0
        for term, query_count in query_frequency.items():
            frequency = terms[term]
            if not frequency:
                continue
            occurrences = document_frequency[term]
            inverse_frequency = math.log(
                1 + (len(chunks) - occurrences + 0.5) / (occurrences + 0.5)
            )
            normalization = 1.5 * (
                1 - 0.75 + 0.75 * length / average_length
            )
            score += (
                query_count
                * inverse_frequency
                * frequency
                * 2.5
                / (frequency + normalization)
            )
        if score:
            matches.append((index, score))

    matches.sort(key=lambda match: (-match[1], match[0]))
    return [
        AttachmentContextMatch(chunk=chunks[index], score=score)
        for index, score in matches[:max_results]
    ]
