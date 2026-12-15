import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from markdown_it import MarkdownIt
from markdownify import markdownify
from xreepad.main import (
    GfmMarkdownConverter,
    MARKDOWN,
    _markdown_to_html,
    _normalize_recent_notebooks,
    _note_id_to_select_after_delete,
    _title_from_pasted_text,
)
from xreepad.storage import NotebookStore, export_notebook, restore_notebook


class NotebookStoreTests(unittest.TestCase):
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


class MarkdownRoundTripTests(unittest.TestCase):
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
