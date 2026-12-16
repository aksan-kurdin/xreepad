import re
import unittest

from xreepad.attachment_summary import (
    AttachmentSummaryError,
    summarize_attachment,
)
from xreepad.attachment_text import AttachmentTextSegment


class FakeProvider:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.prompts.append(user_prompt)
        labels = re.findall(r"\[([^\]]+)\]", user_prompt)
        if user_prompt.startswith("Combine these section summaries"):
            return "Overall summary [line 1] [line 6]"
        return f"Section summary [{labels[0]}]"


class EmptyCitationProvider:
    def generate(self, system_prompt: str, user_prompt: str) -> str:
        return "Summary without a reference."


class AttachmentSummaryTests(unittest.TestCase):
    def test_summary_prompt_contains_source_and_requires_citations(self) -> None:
        provider = FakeProvider()
        segments = [
            AttachmentTextSegment(
                text="The system uses incremental updates.",
                source_type="page",
                source_start=4,
                source_end=4,
            )
        ]

        summary = summarize_attachment(segments, provider)

        self.assertEqual(summary, "Section summary [PDF page 4]")
        self.assertIn("[PDF page 4]", provider.prompts[0])

    def test_large_attachment_is_summarized_in_batches_and_keeps_citations(self) -> None:
        provider = FakeProvider()
        segments = [
            AttachmentTextSegment(
                text=f"Evidence for topic {line}. " * 45,
                source_type="line",
                source_start=line,
                source_end=line,
            )
            for line in range(1, 7)
        ]

        summary = summarize_attachment(segments, provider)

        self.assertEqual(summary, "Overall summary [line 1] [line 6]")
        self.assertEqual(len(provider.prompts), 3)
        self.assertTrue(all("[line " in prompt for prompt in provider.prompts))

    def test_summary_requires_extractable_text_and_valid_citations(self) -> None:
        segment = AttachmentTextSegment(
            text="A factual statement.",
            source_type="line",
            source_start=1,
            source_end=1,
        )

        with self.assertRaisesRegex(AttachmentSummaryError, "no extractable text"):
            summarize_attachment([], FakeProvider())
        with self.assertRaisesRegex(AttachmentSummaryError, "valid source citation"):
            summarize_attachment([segment], EmptyCitationProvider())
