"""Import a notes folder into a small SQLite store.

The folder is shaped like a palmwizard outlines export::

    <dir>/etienne/<category>/note.rtf
    <dir>/etienne/<category>/formatted/note.md
    <dir>/agent/<category>/log.md

``.rtf``, ``.txt``, and ``.md`` files become notes. RTF bytes are converted
with :func:`core.importers.rtf.rtf_to_text_bytes` (the same converter
:func:`core.importers.rtf.read_rtf` uses). Any other file is a blob (bytes,
a mime type from :mod:`mimetypes`, and a sha256) plus a stub note whose
text points at that blob.

The first directory under ``<dir>`` is the author: ``etienne`` is human,
``agent`` is agent, and any other name is unknown and reported. The next
directory is the category. A ``formatted`` directory marks derived files.
Those link to the original with the same author, category, relative path,
and filename stem (extensions ignored, stem compared case-insensitively).
Unmatched derived files are imported and reported.

Notes that look like LifeCategoryTasks are parsed with
:func:`core.importers.lifecategories.parse_lifecategories`. The JSON is
stored beside the note. It is not written into the plan task table, which
lives on another branch.

Re-importing the same folder is idempotent by path and content. A second
run with the same bytes does not insert new rows and does not rewrite the
database. ``--dry-run`` writes nothing.

``python -m core.import_folder DIR [--dry-run] [--db PATH] [--json]``
prints the plan as text, or as JSON with ``--json``. The default database
is ``notes.sqlite`` in the current working directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import stat
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .importers.lifecategories import parse_lifecategories
from .importers.rtf import rtf_to_text_bytes

__all__ = [
    "Blob",
    "FileAction",
    "ImportReport",
    "Note",
    "NoteStore",
    "SCHEMA_PATH",
    "import_folder",
    "main",
]

SCHEMA_PATH = Path(__file__).with_name("notes_schema.sql")

_NOTE_SUFFIXES = frozenset({".rtf", ".txt", ".md"})
_AUTHOR_KINDS = {"etienne": "human", "agent": "agent"}
_FORMATTED = "formatted"
_SOURCE_RANK = {".rtf": 0, ".txt": 1, ".md": 2}
_LC_RE = re.compile(
    r"(?im)^(?:\d+\s*[.)]\s+\S.*|.+?\s+goals\s*:)\s*$"
)

_NOTE_COLUMNS = (
    "id",
    "path",
    "author",
    "author_kind",
    "category",
    "title",
    "text",
    "content_hash",
    "derived_from",
    "mtime",
    "imported_at",
)
_BLOB_COLUMNS = ("id", "path", "mime", "size", "sha256", "data")


@dataclass(frozen=True, slots=True)
class Note:
    """One row from the notes table."""

    id: int
    path: str
    author: str | None
    author_kind: str
    category: str | None
    title: str
    text: str
    content_hash: str
    derived_from: str | None
    mtime: str
    imported_at: str


@dataclass(frozen=True, slots=True)
class Blob:
    """One row from the blobs table. ``data`` is the file bytes."""

    id: int
    path: str
    mime: str
    size: int
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class FileAction:
    """What the importer will do with one file."""

    path: str
    filename: str
    kind: str
    action: str
    author: str | None
    author_kind: str
    category: str | None
    title: str | None
    content_hash: str | None
    sha256: str | None
    mime: str | None
    size: int | None
    mtime: str | None
    derived_from: str | None
    task_count: int
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ImportReport:
    """Plan for one import. ``extracts`` are LifeCategoryTasks documents."""

    root: str
    db_path: str | None
    dry_run: bool
    actions: tuple[FileAction, ...]
    extracts: tuple[dict, ...]
    warnings: tuple[str, ...]

    def counts(self) -> dict[str, int]:
        """File, row-action, task, and warning totals."""
        actions = self.actions

        def tally(*, kind: str | None = None, action: str | None = None) -> int:
            total = 0
            for item in actions:
                if kind is not None and item.kind != kind:
                    continue
                if action is not None and item.action != action:
                    continue
                total += 1
            return total

        tasks = 0
        for doc in self.extracts:
            tasks += len(doc.get("tasks") or [])
        return {
            "files": len(actions),
            "notes": tally(kind="note"),
            "blobs": tally(kind="blob"),
            "inserted": tally(action="insert"),
            "updated": tally(action="update"),
            "unchanged": tally(action="unchanged"),
            "skipped": tally(action="skip"),
            "tasks": tasks,
            "warnings": len(self.warnings),
        }

    def to_dict(self) -> dict:
        """JSON-ready plan. Blob bytes are not included."""
        return {
            "root": self.root,
            "db_path": self.db_path,
            "dry_run": self.dry_run,
            "counts": self.counts(),
            "warnings": list(self.warnings),
            "actions": [asdict(action) for action in self.actions],
            "extracts": list(self.extracts),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"

    def to_text(self) -> str:
        """One-screen summary, then warnings, then one line per file."""
        totals = self.counts()
        lines = [
            f"root: {self.root}",
            f"db: {self.db_path or '-'}",
            f"dry_run: {str(self.dry_run).lower()}",
            (
                f"files: {totals['files']}  notes: {totals['notes']}  "
                f"blobs: {totals['blobs']}  insert: {totals['inserted']}  "
                f"update: {totals['updated']}  unchanged: {totals['unchanged']}  "
                f"skip: {totals['skipped']}  tasks: {totals['tasks']}  "
                f"warnings: {totals['warnings']}"
            ),
        ]
        for warning in self.warnings:
            lines.append(f"warning: {warning}")
        tasks_by_path: dict[str, list[dict]] = {}
        for doc in self.extracts:
            source = doc.get("source_note")
            if isinstance(source, str):
                tasks_by_path.setdefault(source, []).extend(doc.get("tasks") or [])
        for action in self.actions:
            lines.append(_format_action(action))
            for task in tasks_by_path.get(action.path, []):
                title = task.get("title") or "untitled"
                kind = task.get("type") or "work"
                lines.append(f"  task: {title} [{kind}]")
        return "\n".join(lines) + "\n"


class NoteStore:
    """Read and write the notes/blobs database.

    ``open`` loads :data:`SCHEMA_PATH`. The connection uses foreign keys.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def open(cls, path: str | os.PathLike[str] = ":memory:") -> NoteStore:
        store = cls(_connect(path))
        store.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        store.conn.execute("PRAGMA foreign_keys = ON")
        return store

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> NoteStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def get_note(self, path: str) -> Note | None:
        row = self.conn.execute(
            "SELECT * FROM notes WHERE path = ?",
            (path,),
        ).fetchone()
        if row is None:
            return None
        return _note_from_row(row)

    def list_notes(self) -> list[Note]:
        rows = self.conn.execute("SELECT * FROM notes ORDER BY path")
        return [_note_from_row(row) for row in rows]

    def get_blob(self, path: str) -> Blob | None:
        row = self.conn.execute(
            "SELECT * FROM blobs WHERE path = ?",
            (path,),
        ).fetchone()
        if row is None:
            return None
        return _blob_from_row(row)

    def list_blobs(self) -> list[Blob]:
        rows = self.conn.execute("SELECT * FROM blobs ORDER BY path")
        return [_blob_from_row(row) for row in rows]

    def get_extract(self, path: str) -> dict | None:
        """LifeCategoryTasks JSON for the note at ``path``, if it was parsed."""
        row = self.conn.execute(
            "SELECT document FROM note_extract "
            "JOIN notes ON notes.id = note_extract.note_id "
            "WHERE notes.path = ?",
            (path,),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["document"])


@dataclass(slots=True)
class _Item:
    rel: str
    filename: str
    kind: str
    action: str
    author: str | None
    author_kind: str
    category: str | None
    title: str | None
    text: str | None
    data: bytes | None
    content_hash: str | None
    sha256: str | None
    mime: str | None
    size: int | None
    mtime: str | None
    derived: bool
    derived_from: str | None
    key: tuple
    suffix: str
    warnings: list[str]
    extract: dict | None


@dataclass(frozen=True, slots=True)
class _HaveNote:
    author: str | None
    author_kind: str
    category: str | None
    title: str
    text: str
    content_hash: str
    derived_from: str | None


@dataclass(frozen=True, slots=True)
class _HaveBlob:
    mime: str
    size: int
    sha256: str


def import_folder(
    directory: str | os.PathLike[str],
    db_path: str | os.PathLike[str] | None = None,
    *,
    dry_run: bool = False,
    extract_tasks: bool = True,
) -> ImportReport:
    """Import ``directory`` into ``db_path``.

    ``dry_run`` builds the plan and writes nothing, including not creating
    a missing database file. When ``dry_run`` is false, ``db_path`` is
    required. ``extract_tasks`` parses notes that look like LifeCategoryTasks.

    Missing folders raise ``FileNotFoundError``. A path that is not a
    directory raises ``NotADirectoryError``. Unreadable and malformed files
    inside the tree are reported and skipped or stored best-effort; they
    do not abort the import.
    """
    if not dry_run and db_path is None:
        raise ValueError("db_path is required unless dry_run is true")
    root = Path(directory).expanduser()
    if not root.exists():
        raise FileNotFoundError(root)
    if not root.is_dir():
        raise NotADirectoryError(str(root))
    root = root.resolve()
    database = None if db_path is None else Path(db_path).expanduser().resolve()
    report_db = None if database is None else str(database)

    walk_warnings: list[str] = []
    paths = _walk(root, walk_warnings)
    items = [
        _inspect(root, path)
        for path in paths
        if not _is_db_sidecar(path, database)
    ]
    _link_derived(items)
    if extract_tasks:
        _extract_tasks(items)
    have_notes, have_blobs = _load_existing(database)
    for item in items:
        _decide(item, have_notes, have_blobs)
    items.sort(key=lambda item: item.rel)

    warnings: list[str] = list(walk_warnings)
    actions: list[FileAction] = []
    extracts: list[dict] = []
    for item in items:
        warnings.extend(item.warnings)
        actions.append(_to_action(item))
        if item.extract is not None and item.action != "skip":
            extracts.append(item.extract)
    report = ImportReport(
        root=str(root),
        db_path=report_db,
        dry_run=dry_run,
        actions=tuple(actions),
        extracts=tuple(extracts),
        warnings=tuple(warnings),
    )
    if dry_run or database is None:
        return report
    must_write = any(item.action in ("insert", "update") for item in items)
    if must_write or not database.exists():
        _write(database, items)
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Prints the plan and returns a process status."""
    parser = argparse.ArgumentParser(
        prog="python -m core.import_folder",
        description="Import a notes folder into the WizardOS notes store.",
    )
    parser.add_argument("directory", help="notes folder (author/category/files)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan and write nothing",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite database path (default: ./notes.sqlite)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print the plan as JSON",
    )
    parser.add_argument(
        "--no-extract",
        action="store_true",
        help="do not parse LifeCategoryTasks notes",
    )
    args = parser.parse_args(argv)
    db = args.db
    if db is None:
        db = str(Path.cwd() / "notes.sqlite")
    try:
        report = import_folder(
            args.directory,
            db,
            dry_run=args.dry_run,
            extract_tasks=not args.no_extract,
        )
    except (OSError, ValueError, sqlite3.Error) as err:
        print(err, file=sys.stderr)
        return 1
    sys.stdout.write(report.to_json() if args.json else report.to_text())
    return 0


def _connect(path: str | os.PathLike[str]) -> sqlite3.Connection:
    if os.fspath(path) == ":memory:":
        conn = sqlite3.connect(":memory:")
    else:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(dest)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _walk(root: Path, warnings: list[str]) -> list[Path]:
    found: list[Path] = []

    def onerror(err: OSError) -> None:
        name = err.filename or str(root)
        detail = err.strerror or str(err)
        warnings.append(f"unreadable: {name}: {detail}")

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=onerror):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in filenames:
            found.append(base / name)
    found.sort(key=lambda path: _safe_text(path.name))
    return found


def _is_db_sidecar(path: Path, database: Path | None) -> bool:
    """True for the database file and its journal, so a db inside the tree is not imported."""
    if database is None:
        return False
    try:
        candidate = path.resolve(strict=False)
        target = database.resolve(strict=False)
    except OSError:
        return False
    sidecars = {
        target,
        Path(str(target) + "-wal"),
        Path(str(target) + "-shm"),
        Path(str(target) + "-journal"),
    }
    return candidate in sidecars


def _inspect(root: Path, path: Path) -> _Item:
    rel = _relative(root, path)
    filename = _safe_text(path.name)
    suffix = path.suffix.lower()
    kind = "note" if suffix in _NOTE_SUFFIXES else "blob"
    author, author_kind, category, derived, key = _placement(rel)
    warnings: list[str] = []
    if author_kind == "unknown":
        if author is None:
            warnings.append(f"{rel}: unknown author")
        else:
            warnings.append(f"{rel}: unknown author {author!r}")
    if category is None:
        warnings.append(f"{rel}: no category")
    item = _Item(
        rel=rel,
        filename=filename,
        kind=kind,
        action="insert",
        author=author,
        author_kind=author_kind,
        category=category,
        title=_title(filename),
        text=None,
        data=None,
        content_hash=None,
        sha256=None,
        mime=None,
        size=None,
        mtime=None,
        derived=derived,
        derived_from=None,
        key=key,
        suffix=suffix,
        warnings=warnings,
        extract=None,
    )
    try:
        info = path.stat()
    except OSError as err:
        item.action = "skip"
        item.warnings.append(f"{rel}: unreadable: {err}")
        return item
    if not stat.S_ISREG(info.st_mode):
        item.action = "skip"
        item.warnings.append(f"{rel}: not a regular file")
        return item
    item.mtime = _mtime_iso(info.st_mtime)
    try:
        data = path.read_bytes()
    except OSError as err:
        item.action = "skip"
        item.warnings.append(f"{rel}: unreadable: {err}")
        return item
    if kind == "note":
        text, decode_warning = _note_text(path, data)
        item.text = text
        item.content_hash = _hash_text(text)
        item.title = _title(filename)
        if decode_warning:
            item.warnings.append(f"{rel}: {decode_warning}")
        return item
    digest = hashlib.sha256(data).hexdigest()
    item.data = data
    item.sha256 = digest
    item.size = len(data)
    item.mime = _mime(filename)
    item.text = f"blob:{digest}\n"
    item.content_hash = _hash_text(item.text)
    item.title = _title(filename)
    return item


def _note_text(path: Path, data: bytes) -> tuple[str, str | None]:
    if path.suffix.lower() == ".rtf":
        try:
            return rtf_to_text_bytes(data), None
        except Exception as err:
            return "", f"malformed rtf: {err}"
    payload = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    warning = None
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        warning = "invalid utf-8; replaced undecodable bytes"
    return payload.decode("utf-8", errors="replace"), warning


def _placement(rel: str) -> tuple[str | None, str, str | None, bool, tuple]:
    """Author, kind, category, derived flag, and the link key for ``rel``."""
    parts = tuple(_safe_text(part) for part in PurePosixPath(rel).parts)
    # Directories after the author folder. The author name itself is not a marker.
    derived = any(part.casefold() == _FORMATTED for part in parts[1:-1])
    logical = _logical_parts(parts)
    author: str | None
    category: str | None
    middle: tuple[str, ...]
    if len(logical) <= 1:
        author = None
        category = None
        middle = ()
        filename = logical[0] if logical else ""
    elif len(logical) == 2:
        author = logical[0]
        category = None
        middle = ()
        filename = logical[1]
    else:
        author = logical[0]
        category = logical[1]
        middle = logical[2:-1]
        filename = logical[-1]
    if author is None:
        kind = "unknown"
    else:
        kind = _AUTHOR_KINDS.get(author.casefold(), "unknown")
    stem = PurePosixPath(filename).stem.casefold()
    key = (author, category, middle, stem)
    return author, kind, category, derived, key


def _logical_parts(parts: tuple[str, ...]) -> tuple[str, ...]:
    """Drop ``formatted`` directories, but keep the author folder name."""
    if len(parts) <= 1:
        return parts
    rest = [part for part in parts[1:-1] if part.casefold() != _FORMATTED]
    return (parts[0], *rest, parts[-1])


def _link_derived(items: list[_Item]) -> None:
    originals: dict[tuple, list[_Item]] = {}
    for item in items:
        if item.derived or item.action == "skip":
            continue
        originals.setdefault(item.key, []).append(item)
    for item in items:
        if not item.derived or item.action == "skip":
            continue
        matches = originals.get(item.key) or []
        if not matches:
            item.warnings.append(f"{item.rel}: unmatched formatted file")
            continue
        chosen = min(matches, key=lambda cand: (_SOURCE_RANK.get(cand.suffix, 9), cand.rel))
        item.derived_from = chosen.rel
        if len(matches) > 1:
            names = ", ".join(sorted(cand.rel for cand in matches))
            item.warnings.append(
                f"{item.rel}: multiple originals ({names}); linked to {chosen.rel}"
            )


def _extract_tasks(items: list[_Item]) -> None:
    for item in items:
        if item.kind != "note" or item.action == "skip" or item.text is None:
            continue
        if not _looks_like_lifecategories(item.filename, item.text):
            continue
        try:
            document = parse_lifecategories(item.text, source_note=item.rel)
        except Exception as err:
            item.warnings.append(f"{item.rel}: could not parse tasks: {err}")
            continue
        item.extract = document


def _looks_like_lifecategories(filename: str, text: str) -> bool:
    if "lifecategor" in PurePosixPath(filename).stem.casefold():
        return True
    return _LC_RE.search(text) is not None


def _load_existing(
    database: Path | None,
) -> tuple[dict[str, _HaveNote], dict[str, _HaveBlob]]:
    if database is None or not database.exists():
        return {}, {}
    conn = _connect_ro(database)
    try:
        notes: dict[str, _HaveNote] = {}
        blobs: dict[str, _HaveBlob] = {}
        if _has_table(conn, "notes"):
            rows = conn.execute(
                "SELECT path, author, author_kind, category, title, text, "
                "content_hash, derived_from FROM notes"
            )
            for row in rows:
                notes[row["path"]] = _HaveNote(
                    author=row["author"],
                    author_kind=row["author_kind"],
                    category=row["category"],
                    title=row["title"],
                    text=row["text"],
                    content_hash=row["content_hash"],
                    derived_from=row["derived_from"],
                )
        if _has_table(conn, "blobs"):
            rows = conn.execute("SELECT path, mime, size, sha256 FROM blobs")
            for row in rows:
                blobs[row["path"]] = _HaveBlob(
                    mime=row["mime"],
                    size=row["size"],
                    sha256=row["sha256"],
                )
        return notes, blobs
    finally:
        conn.close()


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _decide(
    item: _Item,
    notes: dict[str, _HaveNote],
    blobs: dict[str, _HaveBlob],
) -> None:
    if item.action == "skip":
        return
    note = notes.get(item.rel)
    note_same = note is not None and _same_note(note, item)
    if item.kind == "blob":
        blob = blobs.get(item.rel)
        blob_same = (
            blob is not None
            and blob.sha256 == item.sha256
            and blob.mime == item.mime
            and blob.size == item.size
        )
        if note is None and blob is None:
            item.action = "insert"
        elif note_same and blob_same:
            item.action = "unchanged"
        else:
            item.action = "update"
        return
    if note is None:
        item.action = "insert"
    elif note_same:
        item.action = "unchanged"
    else:
        item.action = "update"


def _same_note(note: _HaveNote, item: _Item) -> bool:
    return (
        note.author == item.author
        and note.author_kind == item.author_kind
        and note.category == item.category
        and note.title == item.title
        and note.text == item.text
        and note.content_hash == item.content_hash
        and note.derived_from == item.derived_from
    )


def _write(database: Path, items: list[_Item]) -> None:
    store = NoteStore.open(database)
    try:
        with store.conn:
            for item in items:
                if item.action not in ("insert", "update"):
                    continue
                if item.kind == "blob":
                    _upsert_blob(store.conn, item)
                _upsert_note(store.conn, item)
                _upsert_extract(store.conn, item)
    finally:
        store.close()


def _upsert_note(conn: sqlite3.Connection, item: _Item) -> None:
    assert item.text is not None
    assert item.content_hash is not None
    assert item.title is not None
    assert item.mtime is not None
    values = (
        item.author,
        item.author_kind,
        item.category,
        item.title,
        item.text,
        item.content_hash,
        item.derived_from,
        item.mtime,
        _now(),
    )
    existing = conn.execute(
        "SELECT id FROM notes WHERE path = ?",
        (item.rel,),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO notes ("
            "path, author, author_kind, category, title, text, "
            "content_hash, derived_from, mtime, imported_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item.rel, *values),
        )
        return
    conn.execute(
        "UPDATE notes SET author = ?, author_kind = ?, category = ?, title = ?, "
        "text = ?, content_hash = ?, derived_from = ?, mtime = ?, imported_at = ? "
        "WHERE path = ?",
        (*values, item.rel),
    )


def _upsert_blob(conn: sqlite3.Connection, item: _Item) -> None:
    assert item.data is not None
    assert item.sha256 is not None
    assert item.mime is not None
    assert item.size is not None
    existing = conn.execute(
        "SELECT id FROM blobs WHERE path = ?",
        (item.rel,),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO blobs (path, mime, size, sha256, data) VALUES (?, ?, ?, ?, ?)",
            (item.rel, item.mime, item.size, item.sha256, item.data),
        )
        return
    conn.execute(
        "UPDATE blobs SET mime = ?, size = ?, sha256 = ?, data = ? WHERE path = ?",
        (item.mime, item.size, item.sha256, item.data, item.rel),
    )


def _upsert_extract(conn: sqlite3.Connection, item: _Item) -> None:
    row = conn.execute(
        "SELECT id FROM notes WHERE path = ?",
        (item.rel,),
    ).fetchone()
    if row is None:
        return
    note_id = int(row["id"])
    if item.extract is None:
        conn.execute("DELETE FROM note_extract WHERE note_id = ?", (note_id,))
        return
    payload = json.dumps(item.extract, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "INSERT INTO note_extract (note_id, document) VALUES (?, ?) "
        "ON CONFLICT(note_id) DO UPDATE SET document = excluded.document",
        (note_id, payload),
    )


def _to_action(item: _Item) -> FileAction:
    tasks = 0
    if item.extract is not None:
        tasks = len(item.extract.get("tasks") or [])
    return FileAction(
        path=item.rel,
        filename=item.filename,
        kind=item.kind,
        action=item.action,
        author=item.author,
        author_kind=item.author_kind,
        category=item.category,
        title=item.title,
        content_hash=item.content_hash,
        sha256=item.sha256,
        mime=item.mime,
        size=item.size,
        mtime=item.mtime,
        derived_from=item.derived_from,
        task_count=tasks,
        warnings=tuple(item.warnings),
    )


def _format_action(action: FileAction) -> str:
    author = action.author if action.author is not None else "-"
    category = action.category if action.category is not None else "-"
    bits = [
        action.action,
        action.kind,
        action.path,
        f"author={author}({action.author_kind})",
        f"category={category}",
    ]
    if action.derived_from:
        bits.append(f"derived_from={action.derived_from}")
    if action.kind == "blob" and action.action != "skip":
        bits.append("stub")
        if action.mime:
            bits.append(f"mime={action.mime}")
        if action.sha256:
            bits.append(f"sha256={action.sha256}")
    elif action.content_hash:
        bits.append(f"hash={action.content_hash}")
    if action.task_count:
        bits.append(f"tasks={action.task_count}")
    return " ".join(bits)


def _relative(root: Path, path: Path) -> str:
    rel = path.relative_to(root).as_posix()
    return _safe_text(rel)


def _safe_text(value: str) -> str:
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _title(filename: str) -> str:
    stem = PurePosixPath(filename).stem
    if stem.strip("."):
        return stem
    if filename:
        return filename
    return "untitled"


def _mime(filename: str) -> str:
    guessed, _encoding = mimetypes.guess_type(filename)
    if guessed:
        return guessed
    return "application/octet-stream"


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _mtime_iso(timestamp: float) -> str:
    moment = datetime.fromtimestamp(timestamp, timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _now() -> str:
    moment = datetime.now(timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _note_from_row(row: sqlite3.Row) -> Note:
    data = {name: row[name] for name in _NOTE_COLUMNS}
    return Note(**data)


def _blob_from_row(row: sqlite3.Row) -> Blob:
    data = {name: row[name] for name in _BLOB_COLUMNS}
    raw = data["data"]
    if not isinstance(raw, bytes):
        data["data"] = bytes(raw)
    return Blob(**data)


if __name__ == "__main__":
    sys.exit(main())
