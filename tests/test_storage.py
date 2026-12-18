import re
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from markdown_it import MarkdownIt
from markdownify import markdownify
from xreepad.main import (
    GfmMarkdownConverter,
    MainWindow,
    MARKDOWN,
    _attachment_markdown,
    _markdown_to_html,
    _load_editor_html,
    _normalize_recent_notebooks,
    _note_id_to_select_after_delete,
    _render_inline_attachment_content,
    _search_snippet,
    _title_from_pasted_text,
)
from xreepad.storage import NotebookStore, export_notebook, restore_notebook


class NotebookStoreTests(unittest.TestCase):
    def test_create_note_can_save_markdown_with_its_title(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            markdown = "# Clipboard title\n\nCopied note body"

            note_id = store.create_note(
                title="Clipboard title",
                markdown=markdown,
            )
            note = store.get_note(note_id)

            if note is None:
                self.fail("Created note was not found")
            self.assertEqual(note["title"], "Clipboard title")
            self.assertEqual(note["markdown"], markdown)
            store.close()

    def test_recent_notebooks_are_valid_deduplicated_and_limited(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            notebooks = []
            for index in range(12):
                notebook = root / f"Notebook {index}"
                notebook.mkdir()
                (notebook / "notes.db").touch()
                notebooks.append(notebook)

            recent = _normalize_recent_notebooks(
                [str(notebooks[0]), str(notebooks[1]), str(root / "Missing")],
                notebooks[2],
            )

            self.assertEqual(
                recent,
                [
                    str(notebooks[2].resolve()),
                    str(notebooks[0].resolve()),
                    str(notebooks[1].resolve()),
                ],
            )
            self.assertEqual(
                len(_normalize_recent_notebooks([str(path) for path in notebooks])),
                10,
            )

    def test_note_metadata_persists_and_migrates_existing_notebooks(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            notebook_path = Path(temporary) / "Notebook"
            notebook_path.mkdir()
            database_path = notebook_path / "notes.db"
            connection = sqlite3.connect(database_path)
            try:
                connection.executescript(
                    """
                    CREATE TABLE notes (
                        id TEXT PRIMARY KEY,
                        parent_id TEXT REFERENCES notes(id) ON DELETE CASCADE,
                        title TEXT NOT NULL,
                        markdown TEXT NOT NULL DEFAULT '',
                        sort_order INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    PRAGMA user_version = 1;
                    INSERT INTO notes(id, title, created_at, updated_at)
                    VALUES ('legacy-note', 'Legacy note', 'now', 'now');
                    """
                )
            finally:
                connection.close()

            store = NotebookStore(notebook_path)
            legacy_note = store.get_note("legacy-note")
            if legacy_note is None:
                self.fail("Migrated note was not found")
            self.assertEqual(legacy_note["metadata"], {})
            metadata = {"table_widths": [[120, 240]]}
            store.update_note_metadata("legacy-note", metadata)
            store.update_note("legacy-note", "Renamed", "Content")
            renamed_note = store.get_note("legacy-note")
            if renamed_note is None:
                self.fail("Updated note was not found")
            self.assertEqual(renamed_note["metadata"], metadata)
            store.close()

            reopened = NotebookStore(notebook_path)
            persisted_note = reopened.get_note("legacy-note")
            if persisted_note is None:
                self.fail("Reopened note was not found")
            self.assertEqual(persisted_note["metadata"], metadata)
            self.assertEqual(
                reopened._connection.execute("PRAGMA user_version").fetchone()[0], 2
            )
            reopened.close()

    def test_sibling_notes_can_be_inserted_before_or_after_reference(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            parent_id = store.create_note("Parent")
            first_id = store.create_note("First", parent_id=parent_id)
            middle_id = store.create_note("Middle", parent_id=parent_id)
            last_id = store.create_note("Last", parent_id=parent_id)

            after_id = store.create_sibling_note(middle_id, 1)
            before_id = store.create_sibling_note(middle_id, -1)

            self.assertEqual(
                [note["id"] for note in store.list_siblings(middle_id)],
                [first_id, before_id, middle_id, after_id, last_id],
            )
            self.assertEqual(store.get_note(before_id)["parent_id"], parent_id)
            self.assertEqual(store.get_note(after_id)["parent_id"], parent_id)
            with self.assertRaises(ValueError):
                store.create_sibling_note(middle_id, 0)
            store.close()

    def test_literal_tabs_round_trip_between_markdown_and_visual_html(self) -> None:
        markdown = "\tleading before\tbetween trailing\t"
        visual_html = _markdown_to_html(markdown)
        converted = GfmMarkdownConverter().convert(visual_html).strip(" \r\n")

        self.assertEqual(converted, markdown)

    def test_search_snippet_centers_matching_text_case_insensitively(self) -> None:
        markdown = "Beginning. " + ("unrelated text " * 12) + "Needle phrase. " + (
            "ending " * 12
        )

        snippet = _search_snippet(markdown, "needle")

        self.assertIn("Needle phrase", snippet)
        self.assertTrue(snippet.startswith("…"))
        self.assertTrue(snippet.endswith("…"))

    def test_attachment_links_use_clip_icon_in_visual_editor_only(self) -> None:
        editor_html = _load_editor_html()
        markdown_html = _markdown_to_html("[report](attachments/report.pdf)")

        self.assertIn('#visual a[href^="attachments/"]::before', editor_html)
        self.assertIn("data:image/svg+xml;base64,", editor_html)
        self.assertNotIn("__ATTACHMENT_ICON_DATA_URI__", editor_html)
        self.assertIn(
            '<span class="document-attachment document-pdf" '
            'contenteditable="false" '
            'data-attachment-path="attachments/report.pdf" '
            'data-markdown-label="report">',
            markdown_html,
        )
        self.assertIn(
            '<span class="pdf-preview-stage" data-preview-id="pdf-preview-',
            markdown_html,
        )
        self.assertIn(
            'data-attachment-path="attachments/report.pdf">',
            markdown_html,
        )
        self.assertIn(
            '<a class="attachment-external-open" '
            'href="attachments/report.pdf">Open with system app</a>',
            markdown_html,
        )

    def test_attachment_markdown_escapes_labels_and_inlines_images(self) -> None:
        self.assertEqual(
            _attachment_markdown("a[b].png", "stored.png", "image/png"),
            r"![a\[b\].png](attachments/stored.png)",
        )
        self.assertEqual(
            _attachment_markdown("notes.txt", "stored.txt", "text/plain"),
            "[notes.txt](attachments/stored.txt)",
        )

    def test_attached_images_render_inline_and_fit_the_note_width(self) -> None:
        image_html = _markdown_to_html("![photo](attachments/photo.png)")
        editor_html = _load_editor_html()
        image_rule = re.search(r"#visual img\s*\{([^}]+)\}", editor_html)

        self.assertRegex(
            image_html,
            r'<img\b[^>]*src="attachments/photo\.png"[^>]*>',
        )
        self.assertIsNotNone(image_rule)
        self.assertRegex(image_rule.group(1), r"max-width:\s*100%")
        self.assertRegex(image_rule.group(1), r"height:\s*auto")

    def test_attached_images_are_framed_resizable_and_round_trip(self) -> None:
        markdown = "![photo](attachments/photo.png)"
        html = _markdown_to_html(
            markdown,
            image_widths={"photo.png": 320},
        )
        editor_html = _load_editor_html()
        window = MainWindow.__new__(MainWindow)

        self.assertIn(
            '<span class="note-image-wrapper" contenteditable="false" '
            'data-attachment-name="photo.png">',
            html,
        )
        self.assertIn('style="width: 320px;"', html)
        self.assertIn('class="note-image-resize-handle"', html)
        self.assertIn("height: auto;", editor_html)
        self.assertIn("image.style.height = \"auto\";", editor_html)
        self.assertIn("bridge.imageWidthChanged", editor_html)
        self.assertEqual(window._html_to_markdown(html), markdown)

    def test_audio_attachments_have_inline_controls_and_round_trip(self) -> None:
        window = MainWindow.__new__(MainWindow)
        for suffix, mime_type in (
            (".aac", "audio/aac"),
            (".flac", "audio/flac"),
            (".m4a", "audio/mp4"),
            (".mp3", "audio/mpeg"),
            (".oga", "audio/ogg"),
            (".ogg", "audio/ogg"),
            (".opus", "audio/ogg; codecs=opus"),
            (".wav", "audio/wav"),
            (".wma", "audio/x-ms-wma"),
        ):
            with self.subTest(suffix=suffix):
                markdown = f"[recording{suffix}](attachments/recording{suffix})"
                audio_html = _markdown_to_html(markdown)

                self.assertIn(
                    '<span class="document-attachment document-audio" ',
                    audio_html,
                )
                self.assertIn('<audio controls preload="metadata">', audio_html)
                self.assertIn(f'type="{mime_type}"', audio_html)
                self.assertIn(
                    '<a class="attachment-external-open" '
                    f'href="attachments/recording{suffix}">',
                    audio_html,
                )
                self.assertNotIn('class="video-attachment"', audio_html)
                self.assertEqual(window._html_to_markdown(audio_html), markdown)

    def test_attachment_link_opens_external_app_instead_of_preview_dialog(self) -> None:
        window = MainWindow.__new__(MainWindow)
        store = Mock()
        window.store = store
        window._show_error = Mock()
        with tempfile.TemporaryDirectory() as temporary:
            attachment_path = Path(temporary) / "report.pdf"
            attachment_path.touch()
            store.attachment_path.return_value = attachment_path

            with patch("xreepad.main.QDesktopServices.openUrl", return_value=True) as open_url:
                window._open_link("attachments/report.pdf")

        self.assertEqual(
            Path(open_url.call_args.args[0].toLocalFile()),
            attachment_path,
        )
        window._show_error.assert_not_called()

    def test_text_csv_and_markdown_attachments_have_safe_inline_previews(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            text_file = root / "notes.txt"
            csv_file = root / "data.csv"
            markdown_file = root / "guide.md"
            long_text_file = root / "long.txt"
            long_csv_file = root / "long.csv"
            text_file.write_text("<script>bad</script>", encoding="utf-8")
            csv_file.write_text("Name,Value\nAlice,<script>\n", encoding="utf-8")
            markdown_file.write_text(
                "# Guide\n\n![unsafe](https://example.com/secret.png)\n\n**safe**",
                encoding="utf-8",
            )
            long_text_file.write_text("x" * 50_001, encoding="utf-8")
            long_csv_file.write_text(
                "Row\n" + "".join(f"{row}\n" for row in range(150)),
                encoding="utf-8",
            )

            text_preview = _render_inline_attachment_content(text_file, "txt")
            csv_preview = _render_inline_attachment_content(csv_file, "csv")
            markdown_preview = _render_inline_attachment_content(
                markdown_file, "md"
            )
            long_text_preview = _render_inline_attachment_content(
                long_text_file, "txt"
            )
            long_csv_preview = _render_inline_attachment_content(
                long_csv_file, "csv"
            )

        self.assertIn("&lt;script&gt;bad&lt;/script&gt;", text_preview)
        self.assertNotIn("<script>bad</script>", text_preview)
        self.assertIn("Alice", csv_preview)
        self.assertIn("&lt;script&gt;", csv_preview)
        self.assertIn('sandbox="allow-same-origin"', markdown_preview)
        self.assertIn("&lt;strong&gt;safe&lt;/strong&gt;", markdown_preview)
        self.assertNotIn("https://example.com/secret.png", markdown_preview)
        self.assertIn("Preview truncated.", long_text_preview)
        self.assertIn("first 100 rows", long_csv_preview)
        self.assertEqual(long_csv_preview.count('role="row"'), 100)

    def test_repeated_pdf_links_get_separate_inline_preview_slots(self) -> None:
        html = _markdown_to_html(
            "[copy one](attachments/report.pdf)\n\n"
            "[copy two](attachments/report.pdf)"
        )
        preview_ids = re.findall(r'data-preview-id="([^"]+)"', html)

        self.assertEqual(len(preview_ids), 2)
        self.assertEqual(len(set(preview_ids)), 2)

    def test_pdf_preview_ids_remain_unique_when_rendered_in_fragments(self) -> None:
        first = _markdown_to_html("[first.pdf](attachments/first.pdf)")
        second = _markdown_to_html("[second.pdf](attachments/second.pdf)")

        first_id = re.search(r'data-preview-id="([^"]+)"', first)
        second_id = re.search(r'data-preview-id="([^"]+)"', second)

        self.assertIsNotNone(first_id)
        self.assertIsNotNone(second_id)
        self.assertNotEqual(first_id.group(1), second_id.group(1))

    def test_video_attachments_render_inline_with_system_app_fallback(self) -> None:
        video_html = _markdown_to_html(
            "[clip](attachments/recording.webm)\n\n"
            "[legacy](attachments/recording.avi)\n\n"
            "[unsafe](attachments/../recording.mp4)"
        )
        editor_html = _load_editor_html()

        self.assertIn(
            '<span class="video-attachment" contenteditable="false" '
            'data-attachment-path="attachments/recording.webm" '
            'data-markdown-label="clip">',
            video_html,
        )
        self.assertIn(
            '<span class="video-caret-slot" contenteditable="true">&#8203;</span>',
            video_html,
        )
        self.assertIn(
            '<span class="attachment-actions"><a class="video-external-open '
            'attachment-external-open" href="attachments/recording.webm">'
            'Open with system app</a><button class="attachment-summary-generate" '
            'data-attachment-path="attachments/recording.webm" '
            'data-has-summary="false" type="button">Generate summary</button>'
            '<button class="attachment-hide" '
            'data-attachment-name="recording.webm" '
            'data-display-mode="hidden" type="button">Hide</button></span>',
            video_html,
        )
        self.assertIn(
            '<textarea class="attachment-qa-input" '
            'placeholder="Ask about this attachment..."></textarea>',
            video_html,
        )
        self.assertIn(
            '</span></span><span class="video-caret-slot" '
            'contenteditable="true">',
            video_html,
        )
        self.assertIn(
            '<span class="video-screen">',
            video_html,
        )
        self.assertIn(
            '<button class="video-preview-button" type="button">Play video</button>',
            video_html,
        )
        self.assertIn(
            '<a class="video-external-open attachment-external-open" '
            'href="attachments/recording.webm">'
            "Open with system app</a>",
            video_html,
        )
        self.assertIn("bridge.previewVideo", editor_html)
        self.assertIn("bridge.videoOverlayGeometryChanged", editor_html)
        self.assertIn("bridge.stopVideoPreview", editor_html)
        self.assertIn(
            '<a href="attachments/recording.avi">legacy</a>',
            video_html,
        )
        self.assertIn(
            '<a href="attachments/../recording.mp4">unsafe</a>',
            video_html,
        )

    def test_document_and_video_previews_round_trip_as_one_attachment_link(self) -> None:
        window = MainWindow.__new__(MainWindow)

        for original_markdown in (
            "[sample.mp4](attachments/sample.mp4)",
            "[sample.mp3](attachments/sample.mp3)",
            "[sample.ogg](attachments/sample.ogg)",
            "[report.pdf](attachments/report.pdf)",
            "[notes.txt](attachments/notes.txt)",
            "[data.csv](attachments/data.csv)",
            "[guide.md](attachments/guide.md)",
            "[guide.markdown](attachments/guide.markdown)",
            "before [sample.mp4](attachments/sample.mp4) after",
        ):
            preview_html = _markdown_to_html(original_markdown)
            round_trip = window._html_to_markdown(preview_html)

            self.assertEqual(round_trip, original_markdown)
            self.assertEqual(round_trip.count("attachments/"), 1)
            self.assertNotIn("\u200b", round_trip)

    def test_attachment_display_modes_round_trip_without_changing_markdown(self) -> None:
        window = MainWindow.__new__(MainWindow)
        cases = (
            (
                "![photo](attachments/photo.png)",
                {"photo.png": "icon"},
                'class="hidden-attachment"',
            ),
            (
                "![photo](attachments/photo.png)",
                {"photo.png": "external"},
                'class="hidden-attachment"',
            ),
            (
                "[report.pdf](attachments/report.pdf)",
                {"report.pdf": "external"},
                'class="hidden-attachment"',
            ),
            (
                "[report.pdf](attachments/report.pdf)",
                {"report.pdf": "icon"},
                'class="hidden-attachment"',
            ),
        )

        for original_markdown, display_modes, expected_html in cases:
            with self.subTest(display_modes=display_modes):
                rendered = _markdown_to_html(
                    original_markdown,
                    attachment_display_modes=display_modes,
                )

                self.assertIn(expected_html, rendered)
                self.assertEqual(
                    window._html_to_markdown(rendered),
                    original_markdown,
                )

    def test_attachment_preview_controls_are_ordered_and_hide_round_trips(self) -> None:
        window = MainWindow.__new__(MainWindow)
        original_markdown = "[sample.mp4](attachments/sample.mp4)"
        inline_html = _markdown_to_html(original_markdown)
        hidden_html = _markdown_to_html(
            original_markdown,
            attachment_display_modes={"sample.mp4": "hidden"},
        )

        self.assertLess(
            inline_html.index("Open with system app"),
            inline_html.index("Generate summary"),
        )
        self.assertLess(
            inline_html.index("Generate summary"),
            inline_html.index(">Hide</button>"),
        )
        self.assertIn('class="video-attachment-title"', inline_html)
        self.assertNotIn('class="video-attachment-name"', inline_html)
        self.assertIn(
            'class="attachment-external-open attachment-hidden-open"',
            hidden_html,
        )
        self.assertIn(
            '<span class="hidden-attachment-name">sample.mp4</span>',
            hidden_html,
        )
        self.assertIn('class="attachment-show-inline"', hidden_html)
        self.assertNotIn('class="video-attachment"', hidden_html)
        self.assertEqual(window._html_to_markdown(hidden_html), original_markdown)

    def test_playing_video_preview_round_trips_as_one_attachment_link(self) -> None:
        window = MainWindow.__new__(MainWindow)
        original_markdown = "[sample.mp4](attachments/sample.mp4)"
        preview_html = _markdown_to_html(original_markdown).replace(
            'class="video-attachment"',
            'class="video-attachment video-playing"',
        )

        self.assertEqual(window._html_to_markdown(preview_html), original_markdown)

    def test_attachment_previews_round_trip_after_browser_normalizes_hidden(self) -> None:
        window = MainWindow.__new__(MainWindow)
        for original_markdown in (
            "[sample.mp4](attachments/sample.mp4)",
            "[sample.pdf](attachments/sample.pdf)",
        ):
            with self.subTest(markdown=original_markdown):
                browser_html = _markdown_to_html(original_markdown).replace(
                    " hidden>",
                    ' hidden="">',
                )

                self.assertEqual(
                    window._html_to_markdown(browser_html),
                    original_markdown,
                )

    def test_video_preview_starts_overlay_at_editor_coordinates(self) -> None:
        window = MainWindow.__new__(MainWindow)
        video_overlay = Mock()
        window._video_overlay = video_overlay
        store = Mock()
        window.store = store
        with tempfile.TemporaryDirectory() as temporary:
            video_path = Path(temporary) / "recording.mp4"
            video_path.touch()
            store.attachment_path.return_value = video_path

            window._preview_video_link(
                "attachments/recording.mp4", 12.5, 24.5, 560, 315
            )

        video_overlay.set_video_geometry.assert_called_once_with(
            12.5, 24.5, 560, 315
        )
        video_overlay.play.assert_called_once_with(video_path)

    def test_selects_next_note_after_deleting_subtree_or_previous_at_end(self) -> None:
        self.assertEqual(
            _note_id_to_select_after_delete(
                ["first", "deleted", "child", "next"],
                "deleted",
                {"deleted", "child"},
            ),
            "next",
        )
        self.assertEqual(
            _note_id_to_select_after_delete(
                ["previous", "deleted", "child"],
                "deleted",
                {"deleted", "child"},
            ),
            "previous",
        )
        self.assertIsNone(
            _note_id_to_select_after_delete(["deleted"], "deleted", {"deleted"})
        )

    def test_creates_and_updates_hierarchical_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            parent_id = store.create_note("Parent")
            child_id = store.create_note("Child", parent_id=parent_id)

            store.update_note(child_id, "Renamed child", "# Hello")

            parent = store.get_note(parent_id)
            child = store.get_note(child_id)
            self.assertEqual(parent["title"], "Parent")
            self.assertEqual(child["parent_id"], parent_id)
            self.assertEqual(child["title"], "Renamed child")
            self.assertEqual(child["markdown"], "# Hello")
            store.close()

    def test_attachments_are_copied_into_notebook_and_deleted_with_note_tree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "example.txt"
            source.write_text("attachment", encoding="utf-8")
            store = NotebookStore(root / "Notebook")
            note_id = store.create_note("Parent")
            child_id = store.create_note("Child", parent_id=note_id)

            attachment = store.add_attachment(child_id, source)
            stored_path = store.attachment_path(attachment["stored_name"])
            self.assertTrue(stored_path.is_file())
            self.assertEqual(stored_path.read_text(encoding="utf-8"), "attachment")

            store.delete_note(note_id)

            self.assertIsNone(store.get_note(child_id))
            self.assertFalse(stored_path.exists())
            store.close()

    def test_orphan_attachments_are_removed_only_when_no_note_references_them(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "attachment.txt"
            source.write_text("attachment", encoding="utf-8")
            store = NotebookStore(root / "Notebook")
            owner_id = store.create_note("Owner")
            other_id = store.create_note("Other")
            attachment = store.add_attachment(owner_id, source)
            stored_path = store.attachment_path(attachment["stored_name"])
            link = f"[attachment](attachments/{attachment['stored_name']})"
            store.update_note(owner_id, "Owner", link)
            store.update_note(other_id, "Other", link)

            store.update_note(owner_id, "Owner", "")
            self.assertEqual(store.cleanup_orphan_attachments(), 0)
            self.assertTrue(stored_path.is_file())

            store.update_note(other_id, "Other", "")
            self.assertEqual(store.cleanup_orphan_attachments(), 1)
            self.assertFalse(stored_path.exists())
            self.assertEqual(store.list_attachments(owner_id), [])
            store.close()

    def test_deleting_attachment_owner_preserves_links_from_other_notes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "attachment.txt"
            source.write_text("attachment", encoding="utf-8")
            store = NotebookStore(root / "Notebook")
            owner_id = store.create_note("Owner")
            other_id = store.create_note("Other")
            attachment = store.add_attachment(owner_id, source)
            stored_path = store.attachment_path(attachment["stored_name"])
            link = f"[attachment](attachments/{attachment['stored_name']})"
            store.update_note(owner_id, "Owner", link)
            store.update_note(other_id, "Other", link)

            store.delete_note(owner_id)

            self.assertTrue(stored_path.is_file())
            self.assertEqual(
                [item["id"] for item in store.list_attachments(other_id)],
                [attachment["id"]],
            )
            store.update_note(other_id, "Other", "")
            self.assertEqual(store.cleanup_orphan_attachments(), 1)
            self.assertFalse(stored_path.exists())
            store.close()

    def test_lists_attachments_across_the_notebook(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first_source = root / "zebra.txt"
            second_source = root / "apple.csv"
            first_source.write_text("text", encoding="utf-8")
            second_source.write_text("a,b\n1,2\n", encoding="utf-8")
            store = NotebookStore(root / "Notebook")
            first_note = store.create_note("First")
            second_note = store.create_note("Second")
            store.add_attachment(first_note, first_source)
            store.add_attachment(second_note, second_source)

            attachments = store.list_all_attachments()

            self.assertEqual(
                [attachment["original_name"] for attachment in attachments],
                ["apple.csv", "zebra.txt"],
            )
            self.assertEqual(
                {attachment["note_id"] for attachment in attachments},
                {first_note, second_note},
            )
            store.close()

    def test_move_note_reorders_only_siblings_and_respects_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            first_id = store.create_note("First")
            second_id = store.create_note("Second")
            third_id = store.create_note("Third")
            child_id = store.create_note("Child", parent_id=first_id)

            self.assertFalse(store.move_note(first_id, -1))
            self.assertTrue(store.move_note(second_id, 1))
            self.assertEqual(
                [note["id"] for note in store.list_siblings(first_id)],
                [first_id, third_id, second_id],
            )
            self.assertEqual(store.get_note(child_id)["parent_id"], first_id)
            self.assertFalse(store.move_note(second_id, 1))

            with self.assertRaises(ValueError):
                store.move_note(second_id, 2)
            store.close()

    def test_search_notes_matches_title_and_markdown_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            title_match_id = store.create_note("Needle in title")
            body_match_id = store.create_note("Body match")
            store.create_note("Unrelated")
            store.update_note(body_match_id, "Body match", "The NEEDLE is in Markdown.")

            results = store.search_notes("needle")

            self.assertEqual(
                [note["id"] for note in results],
                [title_match_id, body_match_id],
            )
            self.assertEqual(store.search_notes("   "), [])
            self.assertEqual(store.search_notes("not found"), [])
            store.close()

    def test_move_note_to_inserts_at_position_and_preserves_subtree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            first_id = store.create_note("First")
            moved_id = store.create_note("Moved")
            last_id = store.create_note("Last")
            destination_id = store.create_note("Destination")
            existing_child_id = store.create_note("Existing", parent_id=destination_id)
            child_id = store.create_note("Child", parent_id=moved_id)
            grandchild_id = store.create_note("Grandchild", parent_id=child_id)

            self.assertTrue(store.move_note_to(moved_id, destination_id, 0))
            self.assertEqual(store.get_note(moved_id)["parent_id"], destination_id)
            self.assertEqual(
                [note["id"] for note in store.list_siblings(moved_id)],
                [moved_id, existing_child_id],
            )
            self.assertEqual(store.get_note(child_id)["parent_id"], moved_id)
            self.assertEqual(store.get_note(grandchild_id)["parent_id"], child_id)
            self.assertEqual(
                [note["id"] for note in store.list_siblings(first_id)],
                [first_id, last_id, destination_id],
            )

            self.assertTrue(store.move_note_to(moved_id, None, 1))
            self.assertEqual(
                [note["id"] for note in store.list_siblings(moved_id)],
                [first_id, moved_id, last_id, destination_id],
            )
            self.assertEqual(store.get_note(child_id)["parent_id"], moved_id)
            self.assertFalse(store.move_note_to(moved_id, None, 1))
            store.close()

    def test_move_note_to_rejects_cycles_and_invalid_positions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            parent_id = store.create_note("Parent")
            child_id = store.create_note("Child", parent_id=parent_id)

            with self.assertRaises(ValueError):
                store.move_note_to(parent_id, child_id, 0)
            with self.assertRaises(ValueError):
                store.move_note_to(child_id, None, 2)
            with self.assertRaises(KeyError):
                store.move_note_to("missing", None, 0)

            self.assertEqual(store.get_note(child_id)["parent_id"], parent_id)
            store.close()

    def test_indent_and_outdent_preserve_tree_and_insert_after_parent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = NotebookStore(Path(temporary) / "Notebook")
            first_id = store.create_note("First")
            second_id = store.create_note("Second")
            third_id = store.create_note("Third")
            child_id = store.create_note("Child", parent_id=first_id)

            self.assertFalse(store.indent_note(first_id))
            self.assertTrue(store.indent_note(second_id))
            self.assertEqual(store.get_note(second_id)["parent_id"], first_id)
            self.assertEqual(
                [note["id"] for note in store.list_siblings(second_id)],
                [child_id, second_id],
            )

            self.assertTrue(store.outdent_note(second_id))
            self.assertIsNone(store.get_note(second_id)["parent_id"])
            self.assertEqual(
                [note["id"] for note in store.list_siblings(second_id)],
                [first_id, second_id, third_id],
            )
            self.assertEqual(store.get_note(child_id)["parent_id"], first_id)
            self.assertFalse(store.outdent_note(second_id))
            store.close()

    def test_export_and_restore_preserve_notes_and_attachments(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_file = root / "image.png"
            source_file.write_bytes(b"fake image data")
            notebook_path = root / "Notebook"
            store = NotebookStore(notebook_path)
            note_id = store.create_note("With attachment")
            store.update_note(note_id, "With attachment", "![](attachments/image.png)")
            attachment = store.add_attachment(note_id, source_file)
            store.close()

            archive = export_notebook(notebook_path, root / "backup.xreepad.zip")
            restored_path = root / "Restored"
            self.assertIsNone(restore_notebook(archive, restored_path))

            restored = NotebookStore(restored_path)
            note = restored.get_note(note_id)
            self.assertEqual(note["title"], "With attachment")
            self.assertEqual(note["markdown"], "![](attachments/image.png)")
            self.assertTrue(restored.attachment_path(attachment["stored_name"]).is_file())
            restored.close()

    def test_restore_keeps_existing_data_in_backup_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source_path = root / "Source"
            source = NotebookStore(source_path)
            source.create_note("Incoming")
            source.close()
            archive = export_notebook(source_path, root / "incoming.zip")

            destination = root / "Destination"
            destination_store = NotebookStore(destination)
            destination_store.create_note("Existing")
            destination_store.close()

            with self.assertRaises(FileExistsError):
                restore_notebook(archive, destination)

            backup = restore_notebook(archive, destination, replace_existing=True)

            self.assertIsNotNone(backup)
            self.assertTrue((backup / "notes.db").is_file())
            restored = NotebookStore(destination)
            titles = {note["title"] for note in restored.list_notes()}
            self.assertEqual(titles, {"Incoming"})
            restored.close()

    def test_restore_rejects_path_traversal_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../outside.txt", "unsafe")
                bundle.writestr("manifest.json", "{}")
                bundle.writestr("notes.db", "not a database")

            with self.assertRaises(ValueError):
                restore_notebook(archive, root / "Destination")
            self.assertFalse((root / "outside.txt").exists())


class WindowsIconTests(unittest.TestCase):
    def test_application_icon_contains_multiple_windows_sizes(self) -> None:
        root = Path(__file__).parents[1]
        icon_path = root / "src" / "xreepad" / "resources" / "icons" / "xreepad.ico"
        data = icon_path.read_bytes()
        reserved, image_type, count = struct.unpack_from("<HHH", data)

        self.assertEqual((reserved, image_type), (0, 1))
        sizes = {
            struct.unpack_from("<B", data, 6 + index * 16)[0] or 256
            for index in range(count)
        }
        self.assertEqual(sizes, {16, 24, 32, 48, 64, 128, 256})
        self.assertIn(
            '"resources/icons/*.ico"',
            (root / "pyproject.toml").read_text(encoding="utf-8"),
        )


class MarkdownRoundTripTests(unittest.TestCase):
    def test_attachment_links_require_double_click_on_clip_icon(self) -> None:
        editor_path = (
            Path(__file__).parents[1]
            / "src"
            / "xreepad"
            / "resources"
            / "editor.html"
        )
        editor_html = editor_path.read_text(encoding="utf-8")

        click_start = editor_html.index(
            'visual.addEventListener("click", function(event)'
        )
        click_end = editor_html.index(
            'visual.addEventListener("dblclick", function(event)', click_start
        )
        double_click_end = editor_html.index(
            'visual.addEventListener("pointermove"', click_end
        )
        click_handler = editor_html[click_start:click_end]
        double_click_handler = editor_html[click_end:double_click_end]

        self.assertIn(
            'link.classList.contains("video-external-open")',
            click_handler,
        )
        self.assertIn('!target.startsWith("attachments/")', click_handler)
        self.assertIn(
            'if (!target.startsWith("attachments/")',
            double_click_handler,
        )
        self.assertIn(
            "!isAttachmentIconClick(link, event)", double_click_handler
        )
        self.assertIn(
            'getComputedStyle(link, "::before")',
            editor_html,
        )
        self.assertIn("bridge.openLink(target)", double_click_handler)

    def test_visual_arrow_navigation_uses_the_active_table_cell(self) -> None:
        editor_path = Path(__file__).parents[1] / "src" / "xreepad" / "resources" / "editor.html"
        editor_html = editor_path.read_text(encoding="utf-8")

        navigate_start = editor_html.index("function navigateTableFromKeyboard(event)")
        navigate_end = editor_html.index("\n    function resizeTargetAt", navigate_start)
        navigate_handler = editor_html[navigate_start:navigate_end]

        self.assertIn("const cell = currentVisualTableCell();", navigate_handler)
        self.assertIn("key === \"arrowup\" || key === \"arrowdown\"", navigate_handler)
        self.assertIn("moveVerticallyInTable(cell, key === \"arrowup\" ? -1 : 1)", navigate_handler)
        self.assertNotIn("event.target.closest(\"td, th\")", navigate_handler)

    def test_visual_round_trip_preserves_common_markdown_formatting(self) -> None:
        markdown = "# Heading\n\n**bold** and *italic*\n\n- one\n- two\n\n[link](https://example.com)"
        html = MarkdownIt("commonmark", {"html": False}).enable("strikethrough").render(
            markdown
        )
        result = markdownify(html, heading_style="ATX", bullets="-").strip()

        self.assertIn("**bold**", result)
        self.assertIn("*italic*", result)
        self.assertIn("- one", result)
        self.assertIn("[link](https://example.com)", result)

    def test_horizontal_rule_action_and_markdown_round_trip(self) -> None:
        editor_html = _load_editor_html()
        markdown = "Before\n\n---\n\nAfter"
        html = MARKDOWN.render(markdown)
        converted = GfmMarkdownConverter(
            heading_style="ATX",
            bullets="-",
            strip=["script", "style"],
        ).convert(html).strip()

        self.assertIn(
            "window.insertEditorHorizontalRule = insertHorizontalRule;",
            editor_html,
        )
        self.assertIn('document.execCommand("insertHorizontalRule"', editor_html)
        self.assertIn('source.setRangeText(prefix + "---" + suffix', editor_html)
        self.assertIn("<hr", html)
        self.assertEqual(converted, markdown)

    def test_gfm_table_round_trip_preserves_cells_and_alignment(self) -> None:
        markdown = (
            "| Name | Qty |\n"
            "|:-----|----:|\n"
            "| **Book** | 3 |"
        )
        html = MARKDOWN.render(markdown)
        converted = GfmMarkdownConverter(
            heading_style="ATX",
            bullets="-",
            strip=["script", "style"],
        ).convert(html).strip()
        rerendered = MARKDOWN.render(converted)

        self.assertIn("<table>", html)
        self.assertIn("| **Book** | 3 |", converted)
        self.assertIn("| :--- | ---: |", converted)
        self.assertIn('text-align:right', rerendered)
        self.assertIn("<strong>Book</strong>", rerendered)

    def test_visual_column_widths_are_not_written_to_markdown(self) -> None:
        html = (
            '<table class="resized-table" style="width: 320px">'
            '<colgroup><col style="width: 120px"><col style="width: 200px"></colgroup>'
            "<thead><tr><th>A</th><th>B</th></tr></thead>"
            "<tbody><tr><td>x</td><td>y</td></tr></tbody></table>"
        )

        converted = GfmMarkdownConverter().convert(html).strip()

        self.assertEqual(
            converted,
            "| A | B |\n| --- | --- |\n| x | y |",
        )

    def test_checklist_items_render_and_round_trip_checked_state(self) -> None:
        markdown = "- [ ] Open item\n- [x] **Completed item**"

        html = _markdown_to_html(markdown)
        converted = GfmMarkdownConverter(bullets="-").convert(html).strip()

        self.assertIn('type="checkbox" class="task-checkbox"', html)
        self.assertIn('data-task-checkbox="true"', html)
        self.assertIn('checked=""', html)
        self.assertEqual(converted, markdown)


class PasteTitleTests(unittest.TestCase):
    def test_uses_first_nonempty_line_and_strips_markdown_heading(self) -> None:
        title = _title_from_pasted_text("\n  ## Meeting notes ### \nSecond line")

        self.assertEqual(title, "Meeting notes")

    def test_truncates_long_title_to_120_characters_with_ellipsis(self) -> None:
        title = _title_from_pasted_text("A" * 140 + "\nThe rest")

        self.assertEqual(len(title), 120)
        self.assertTrue(title.endswith("…"))

    def test_returns_none_for_empty_paste(self) -> None:
        self.assertIsNone(_title_from_pasted_text("\n  \n"))


if __name__ == "__main__":
    unittest.main()
