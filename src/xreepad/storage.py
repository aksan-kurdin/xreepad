from __future__ import annotations

import json
import mimetypes
import re
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


NOTEBOOK_FORMAT = "xreepad-notebook"
NOTEBOOK_FORMAT_VERSION = 1
DATABASE_NAME = "notes.db"
ATTACHMENTS_DIRECTORY = "attachments"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class NotebookStore:
    """Stores one notebook and its attachments in a self-contained directory."""

    def __init__(self, path: str | Path) -> None:
        self.root = Path(path).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.attachments_dir = self.root / ATTACHMENTS_DIRECTORY
        self.attachments_dir.mkdir(exist_ok=True)
        self.database_path = self.root / DATABASE_NAME
        self._connection = sqlite3.connect(self.database_path)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY,
                parent_id TEXT REFERENCES notes(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                markdown TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS notes_parent_order
                ON notes(parent_id, sort_order, title);

            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
                stored_name TEXT NOT NULL UNIQUE,
                original_name TEXT NOT NULL,
                content_type TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                added_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS attachments_note_id
                ON attachments(note_id);
            """
        )
        version = int(self._connection.execute("PRAGMA user_version").fetchone()[0])
        if version < 2:
            columns = {
                row["name"]
                for row in self._connection.execute("PRAGMA table_info(notes)")
            }
            with self._connection:
                if "metadata" not in columns:
                    self._connection.execute(
                        "ALTER TABLE notes ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'"
                    )
                self._connection.execute("PRAGMA user_version = 2")
        self._connection.commit()

    def list_notes(self) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT id, parent_id, title, markdown, sort_order, created_at, updated_at,
                   metadata
            FROM notes
            ORDER BY COALESCE(parent_id, ''), sort_order, title COLLATE NOCASE
            """
        ).fetchall()
        return [self._note_from_row(row) for row in rows]

    def get_note(self, note_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            """
            SELECT id, parent_id, title, markdown, sort_order, created_at, updated_at,
                   metadata
            FROM notes WHERE id = ?
            """,
            (note_id,),
        ).fetchone()
        return self._note_from_row(row) if row is not None else None

    def search_notes(self, query: str) -> list[dict[str, Any]]:
        term = query.strip().casefold()
        if not term:
            return []

        rows = self._connection.execute(
            "SELECT id, parent_id, title, markdown FROM notes"
        ).fetchall()
        matches: list[tuple[int, str, dict[str, Any]]] = []
        for row in rows:
            note = dict(row)
            title_match = term in str(note["title"]).casefold()
            body_match = term in str(note["markdown"]).casefold()
            if title_match or body_match:
                matches.append(
                    (0 if title_match else 1, str(note["title"]).casefold(), note)
                )
        matches.sort(key=lambda match: (match[0], match[1]))
        return [note for _, _, note in matches]

    @staticmethod
    def _note_from_row(row: sqlite3.Row) -> dict[str, Any]:
        note = dict(row)
        metadata = json.loads(note["metadata"])
        if not isinstance(metadata, dict):
            raise ValueError("Note metadata must be a JSON object")
        note["metadata"] = metadata
        return note

    def list_siblings(self, note_id: str) -> list[dict[str, Any]]:
        note = self.get_note(note_id)
        if note is None:
            raise KeyError(f"Note does not exist: {note_id}")
        rows = self._connection.execute(
            """
            SELECT id, parent_id, title, markdown, sort_order, created_at, updated_at
            FROM notes WHERE parent_id IS ?
            ORDER BY sort_order, title COLLATE NOCASE
            """,
            (note["parent_id"],),
        ).fetchall()
        return [dict(row) for row in rows]

    def _set_sibling_order(
        self, sibling_ids: list[str], parent_id: str | None
    ) -> None:
        now = _utc_now()
        self._connection.executemany(
            """
            UPDATE notes SET parent_id = ?, sort_order = ?, updated_at = ?
            WHERE id = ?
            """,
            [
                (parent_id, order, now, note_id)
                for order, note_id in enumerate(sibling_ids)
            ],
        )

    def move_note_to(
        self, note_id: str, parent_id: str | None, index: int
    ) -> bool:
        note = self.get_note(note_id)
        if note is None:
            raise KeyError(f"Note does not exist: {note_id}")
        if parent_id is not None and self.get_note(parent_id) is None:
            raise ValueError(f"Parent note does not exist: {parent_id}")

        ancestor_id = parent_id
        visited: set[str] = set()
        while ancestor_id is not None:
            if ancestor_id == note_id:
                raise ValueError("A note cannot be moved into its own subtree")
            if ancestor_id in visited:
                raise ValueError("The note hierarchy contains a cycle")
            visited.add(ancestor_id)
            ancestor = self.get_note(ancestor_id)
            if ancestor is None:
                raise ValueError(f"Parent note does not exist: {ancestor_id}")
            ancestor_id = ancestor["parent_id"]

        source_siblings = self.list_siblings(note_id)
        source_ids = [
            str(sibling["id"])
            for sibling in source_siblings
            if sibling["id"] != note_id
        ]
        destination_rows = self._connection.execute(
            """
            SELECT id FROM notes
            WHERE parent_id IS ? AND id != ?
            ORDER BY sort_order, title COLLATE NOCASE
            """,
            (parent_id, note_id),
        ).fetchall()
        destination_ids = [str(row["id"]) for row in destination_rows]
        if index < 0 or index > len(destination_ids):
            raise ValueError("Note insertion index is out of range")
        destination_ids.insert(index, note_id)

        if note["parent_id"] == parent_id:
            current_ids = [str(sibling["id"]) for sibling in source_siblings]
            if current_ids == destination_ids:
                return False

        with self._connection:
            if note["parent_id"] != parent_id:
                self._set_sibling_order(source_ids, note["parent_id"])
            self._set_sibling_order(destination_ids, parent_id)
        return True

    def move_note(self, note_id: str, offset: int) -> bool:
        if offset not in {-1, 1}:
            raise ValueError("Note move offset must be -1 or 1")
        siblings = self.list_siblings(note_id)
        index = next(i for i, note in enumerate(siblings) if note["id"] == note_id)
        destination = index + offset
        if destination < 0 or destination >= len(siblings):
            return False
        siblings[index], siblings[destination] = siblings[destination], siblings[index]
        with self._connection:
            self._set_sibling_order(
                [str(note["id"]) for note in siblings],
                siblings[0]["parent_id"],
            )
        return True

    def indent_note(self, note_id: str) -> bool:
        siblings = self.list_siblings(note_id)
        index = next(i for i, note in enumerate(siblings) if note["id"] == note_id)
        if index == 0:
            return False
        previous_sibling = siblings[index - 1]
        target_parent_id = str(previous_sibling["id"])
        target_siblings = self._connection.execute(
            "SELECT id FROM notes WHERE parent_id = ? ORDER BY sort_order, title COLLATE NOCASE",
            (target_parent_id,),
        ).fetchall()
        target_ids = [str(row["id"]) for row in target_siblings]
        source_ids = [str(note["id"]) for note in siblings if note["id"] != note_id]
        target_ids.append(note_id)
        with self._connection:
            self._set_sibling_order(source_ids, siblings[0]["parent_id"])
            self._set_sibling_order(target_ids, target_parent_id)
        return True

    def outdent_note(self, note_id: str) -> bool:
        note = self.get_note(note_id)
        if note is None:
            raise KeyError(f"Note does not exist: {note_id}")
        parent_id = note["parent_id"]
        if parent_id is None:
            return False

        parent = self.get_note(str(parent_id))
        if parent is None:
            raise ValueError(f"Parent note does not exist: {parent_id}")
        siblings = self.list_siblings(note_id)
        source_ids = [str(item["id"]) for item in siblings if item["id"] != note_id]

        parent_siblings = self._connection.execute(
            "SELECT id FROM notes WHERE parent_id IS ? ORDER BY sort_order, title COLLATE NOCASE",
            (parent["parent_id"],),
        ).fetchall()
        target_ids = [str(row["id"]) for row in parent_siblings]
        parent_index = target_ids.index(str(parent_id))
        target_ids.insert(parent_index + 1, note_id)

        with self._connection:
            self._set_sibling_order(source_ids, parent_id)
            self._set_sibling_order(target_ids, parent["parent_id"])
        return True

    def create_note(
        self,
        title: str = "New note",
        parent_id: str | None = None,
        markdown: str = "",
    ) -> str:
        if parent_id is not None and self.get_note(parent_id) is None:
            raise ValueError(f"Parent note does not exist: {parent_id}")
        row = self._connection.execute(
            """
            SELECT COALESCE(MAX(sort_order), -1) + 1
            FROM notes WHERE parent_id IS ?
            """,
            (parent_id,),
        ).fetchone()
        now = _utc_now()
        note_id = uuid.uuid4().hex
        self._connection.execute(
            """
            INSERT INTO notes(
                id, parent_id, title, markdown, sort_order, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (note_id, parent_id, title, markdown, int(row[0]), now, now),
        )
        self._connection.commit()
        return note_id

    def create_sibling_note(self, note_id: str, offset: int) -> str:
        if offset not in {-1, 1}:
            raise ValueError("Sibling note offset must be -1 or 1")
        siblings = self.list_siblings(note_id)
        index = next(
            i for i, sibling in enumerate(siblings) if sibling["id"] == note_id
        )
        current_order = int(siblings[index]["sort_order"])
        insertion_order = current_order + (1 if offset > 0 else 0)
        new_note_id = uuid.uuid4().hex
        now = _utc_now()
        parent_id = siblings[index]["parent_id"]
        with self._connection:
            self._connection.execute(
                """
                UPDATE notes
                SET sort_order = sort_order + 1, updated_at = ?
                WHERE parent_id IS ? AND sort_order >= ?
                """,
                (now, parent_id, insertion_order),
            )
            self._connection.execute(
                """
                INSERT INTO notes(id, parent_id, title, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (new_note_id, parent_id, "New note", insertion_order, now, now),
            )
        return new_note_id

    def update_note(self, note_id: str, title: str, markdown: str) -> None:
        cursor = self._connection.execute(
            """
            UPDATE notes SET title = ?, markdown = ?, updated_at = ?
            WHERE id = ?
            """,
            (title, markdown, _utc_now(), note_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"Note does not exist: {note_id}")
        self._connection.commit()

    def update_note_metadata(
        self, note_id: str, metadata: dict[str, Any]
    ) -> None:
        serialized = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
        cursor = self._connection.execute(
            "UPDATE notes SET metadata = ?, updated_at = ? WHERE id = ?",
            (serialized, _utc_now(), note_id),
        )
        if cursor.rowcount == 0:
            raise KeyError(f"Note does not exist: {note_id}")
        self._connection.commit()

    def delete_note(self, note_id: str) -> None:
        if self.get_note(note_id) is None:
            raise KeyError(f"Note does not exist: {note_id}")
        descendant_rows = self._connection.execute(
            """
            WITH RECURSIVE descendants(id) AS (
                SELECT id FROM notes WHERE id = ?
                UNION ALL
                SELECT notes.id FROM notes
                JOIN descendants ON notes.parent_id = descendants.id
            )
            SELECT id FROM descendants
            """,
            (note_id,),
        ).fetchall()
        deleted_note_ids = {str(row["id"]) for row in descendant_rows}
        attachment_rows = self._connection.execute(
            """
            SELECT id, stored_name FROM attachments
            WHERE note_id IN (SELECT id FROM (
                WITH RECURSIVE descendants(id) AS (
                    SELECT id FROM notes WHERE id = ?
                    UNION ALL
                    SELECT notes.id FROM notes
                    JOIN descendants ON notes.parent_id = descendants.id
                )
                SELECT id FROM descendants
            ))
            """,
            (note_id,),
        ).fetchall()
        remaining_notes = self._connection.execute(
            "SELECT id, markdown FROM notes"
        ).fetchall()
        retained_for_note: dict[str, str] = {}
        for attachment in attachment_rows:
            reference = f"{ATTACHMENTS_DIRECTORY}/{attachment['stored_name']}".casefold()
            target_note = next(
                (
                    str(row["id"])
                    for row in remaining_notes
                    if row["id"] not in deleted_note_ids
                    and reference in str(row["markdown"]).casefold()
                ),
                None,
            )
            if target_note is not None:
                retained_for_note[str(attachment["id"])] = target_note

        with self._connection:
            for attachment_id, target_note_id in retained_for_note.items():
                self._connection.execute(
                    "UPDATE attachments SET note_id = ? WHERE id = ?",
                    (target_note_id, attachment_id),
                )
            self._connection.execute("DELETE FROM notes WHERE id = ?", (note_id,))

        for attachment in attachment_rows:
            if str(attachment["id"]) not in retained_for_note:
                self.attachment_path(str(attachment["stored_name"])).unlink(
                    missing_ok=True
                )

    def cleanup_orphan_attachments(self) -> int:
        note_rows = self._connection.execute(
            "SELECT markdown FROM notes"
        ).fetchall()
        markdown_documents = [str(row["markdown"]).casefold() for row in note_rows]
        attachment_rows = self._connection.execute(
            "SELECT id, stored_name FROM attachments ORDER BY id"
        ).fetchall()
        removed = 0
        for attachment in attachment_rows:
            stored_name = str(attachment["stored_name"])
            reference = f"{ATTACHMENTS_DIRECTORY}/{stored_name}".casefold()
            if any(reference in markdown for markdown in markdown_documents):
                continue
            self.attachment_path(stored_name).unlink(missing_ok=True)
            with self._connection:
                self._connection.execute(
                    "DELETE FROM attachments WHERE id = ?",
                    (attachment["id"],),
                )
            removed += 1
        return removed

    def add_attachment(self, note_id: str, source_path: str | Path) -> dict[str, Any]:
        if self.get_note(note_id) is None:
            raise KeyError(f"Note does not exist: {note_id}")
        source = Path(source_path).expanduser().resolve(strict=True)
        if not source.is_file():
            raise ValueError(f"Attachment is not a file: {source}")

        attachment_id = uuid.uuid4().hex
        suffix = source.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
            suffix = ""
        stored_name = f"{attachment_id}{suffix}"
        destination = self.attachments_dir / stored_name
        shutil.copy2(source, destination)
        content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        try:
            self._connection.execute(
                """
                INSERT INTO attachments(
                    id, note_id, stored_name, original_name, content_type, file_size, added_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attachment_id,
                    note_id,
                    stored_name,
                    source.name,
                    content_type,
                    destination.stat().st_size,
                    _utc_now(),
                ),
            )
            self._connection.commit()
        except sqlite3.Error:
            destination.unlink(missing_ok=True)
            raise
        return {
            "id": attachment_id,
            "note_id": note_id,
            "stored_name": stored_name,
            "original_name": source.name,
            "content_type": content_type,
            "file_size": destination.stat().st_size,
        }

    def list_attachments(self, note_id: str) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT id, note_id, stored_name, original_name, content_type, file_size, added_at
            FROM attachments WHERE note_id = ? ORDER BY added_at, original_name COLLATE NOCASE
            """,
            (note_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_all_attachments(self) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT a.id, a.note_id, a.stored_name, a.original_name, a.content_type,
                   a.file_size, a.added_at, n.title AS note_title
            FROM attachments AS a
            JOIN notes AS n ON n.id = a.note_id
            ORDER BY a.original_name COLLATE NOCASE, a.stored_name
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def attachment_path(self, stored_name: str) -> Path:
        if Path(stored_name).name != stored_name:
            raise ValueError("Attachment path must be a file name, not a path")
        path = (self.attachments_dir / stored_name).resolve()
        if path.parent != self.attachments_dir.resolve():
            raise ValueError("Attachment path escapes the notebook")
        return path

    def close(self) -> None:
        self._connection.close()


def export_notebook(notebook_path: str | Path, archive_path: str | Path) -> Path:
    notebook = Path(notebook_path).expanduser().resolve(strict=True)
    database = notebook / DATABASE_NAME
    if not database.is_file():
        raise FileNotFoundError(f"Notebook database not found: {database}")
    archive = Path(archive_path).expanduser().resolve()
    archive.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="xreepad-export-") as temporary:
        staging = Path(temporary)
        staged_database = staging / DATABASE_NAME
        with closing(sqlite3.connect(database)) as source, closing(
            sqlite3.connect(staged_database)
        ) as target:
            source.backup(target)
            target.commit()
        attachments = notebook / ATTACHMENTS_DIRECTORY
        if attachments.exists():
            shutil.copytree(attachments, staging / ATTACHMENTS_DIRECTORY)
        else:
            (staging / ATTACHMENTS_DIRECTORY).mkdir()
        manifest = {
            "format": NOTEBOOK_FORMAT,
            "format_version": NOTEBOOK_FORMAT_VERSION,
            "created_at": _utc_now(),
        }
        (staging / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for item in staging.rglob("*"):
                if item.is_file():
                    bundle.write(item, item.relative_to(staging).as_posix())
    return archive


def _validate_archive(bundle: zipfile.ZipFile, staging: Path) -> None:
    names = bundle.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Notebook archive contains duplicate paths")
    for info in bundle.infolist():
        path = PurePosixPath(info.filename)
        if path.is_absolute() or ".." in path.parts or "\\" in info.filename:
            raise ValueError(f"Unsafe path in notebook archive: {info.filename}")
        mode = info.external_attr >> 16
        if mode & 0o170000 == 0o120000:
            raise ValueError(f"Symbolic links are not allowed: {info.filename}")

    if "manifest.json" not in names or DATABASE_NAME not in names:
        raise ValueError("Archive is missing its manifest or notebook database")
    manifest = json.loads(bundle.read("manifest.json").decode("utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("Notebook archive manifest must be a JSON object")
    if manifest.get("format") != NOTEBOOK_FORMAT:
        raise ValueError("Archive is not an XreePad notebook")
    if manifest.get("format_version") != NOTEBOOK_FORMAT_VERSION:
        raise ValueError("Unsupported notebook archive version")

    bundle.extractall(staging)
    database = staging / DATABASE_NAME
    with closing(sqlite3.connect(database)) as connection:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"Notebook database failed integrity check: {integrity}")
        table_names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if not {"notes", "attachments"}.issubset(table_names):
            raise ValueError("Notebook database is missing required tables")


def restore_notebook(
    archive_path: str | Path,
    destination_path: str | Path,
    *,
    replace_existing: bool = False,
) -> Path | None:
    archive = Path(archive_path).expanduser().resolve(strict=True)
    destination = Path(destination_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and any(destination.iterdir()) and not replace_existing:
        raise FileExistsError(f"Destination is not empty: {destination}")

    backup_path: Path | None = None
    with tempfile.TemporaryDirectory(
        prefix="xreepad-restore-", dir=destination.parent
    ) as temporary:
        staging = Path(temporary) / "notebook"
        staging.mkdir()
        with zipfile.ZipFile(archive, "r") as bundle:
            _validate_archive(bundle, staging)

        if destination.exists():
            backup_path = destination.with_name(
                f"{destination.name}.backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
            if backup_path.exists():
                raise FileExistsError(f"Backup destination already exists: {backup_path}")
            destination.rename(backup_path)
        try:
            staging.rename(destination)
        except OSError:
            if backup_path is not None:
                backup_path.rename(destination)
            raise
    return backup_path
