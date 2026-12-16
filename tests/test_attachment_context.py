import unittest

from xreepad.attachment_context import (
    chunk_attachment_text,
    search_attachment_context,
)
from xreepad.attachment_text import AttachmentTextSegment


class AttachmentContextTests(unittest.TestCase):
    def test_chunks_are_bounded_overlapped_and_keep_source_labels(self) -> None:
        segments = [
            AttachmentTextSegment(
                text="alpha evidence explains the workflow",
                source_type="line",
                source_start=4,
                source_end=4,
            ),
            AttachmentTextSegment(
                text="beta evidence describes the outcome",
                source_type="line",
                source_start=9,
                source_end=9,
            ),
        ]

        chunks = chunk_attachment_text(segments, max_chars=24, overlap_chars=5)

        self.assertGreater(len(chunks), 2)
        self.assertTrue(all(len(chunk.text) <= 24 for chunk in chunks))
        self.assertTrue(
            all(chunk.end_offset - chunk.start_offset == len(chunk.text) for chunk in chunks)
        )
        self.assertIn("line 4", chunks[0].source_labels)
        self.assertTrue(
            any("line 9" in label for chunk in chunks for label in chunk.source_labels)
        )
        for previous, following in zip(chunks, chunks[1:]):
            self.assertEqual(previous.text[-5:], following.text[:5])

    def test_search_ranks_matching_context_and_preserves_citations(self) -> None:
        segments = [
            AttachmentTextSegment(
                text="The release process uses a staged workflow.",
                source_type="page",
                source_start=1,
                source_end=1,
            ),
            AttachmentTextSegment(
                text="Canary deployment checks the workflow before release.",
                source_type="page",
                source_start=7,
                source_end=7,
            ),
            AttachmentTextSegment(
                text="The garden notes describe watering and sunlight.",
                source_type="page",
                source_start=12,
                source_end=12,
            ),
        ]
        chunks = chunk_attachment_text(segments, max_chars=100, overlap_chars=10)

        results = search_attachment_context(chunks, "canary workflow")

        self.assertTrue(results)
        self.assertIn("Canary deployment", results[0].chunk.text)
        self.assertIn("PDF page 7", results[0].chunk.source_labels)
        self.assertGreater(results[0].score, 0)
        self.assertEqual(search_attachment_context(chunks, "unrelated query"), [])

    def test_chunking_and_search_reject_invalid_limits(self) -> None:
        with self.assertRaisesRegex(ValueError, "Chunk size"):
            chunk_attachment_text([], max_chars=0)
        with self.assertRaisesRegex(ValueError, "Chunk overlap"):
            chunk_attachment_text([], max_chars=8, overlap_chars=8)
        with self.assertRaisesRegex(ValueError, "Maximum results"):
            search_attachment_context([], "query", max_results=0)
