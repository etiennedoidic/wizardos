"""Synthetic folder trees for the notes importer. No personal notes."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from core.importers.lifecategories import parse_lifecategories
from core.importers.rtf import read_rtf
from core.import_folder import (
    SCHEMA_PATH,
    ImportReport,
    NoteStore,
    import_folder,
    main,
)

ROOT = Path(__file__).resolve().parents[1]

NOTE_COLUMNS = [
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
]
BLOB_COLUMNS = ["id", "path", "mime", "size", "sha256", "data"]

# A space after ``\par`` ends the control word. ``\par1`` would be a
# parameter and would swallow the category number.
OUTLINE_RTF = (
    r"{\rtf1\ansi"
    r"{\fonttbl{\f0\fswiss Helvetica;}}"
    r"{\info{\author Synthetic}}"
    r"Health goals:\par "
    r"- Sleep\par "
    r"1. Health\par "
    r"- Stretch 15m\par}"
)

GOALS = "\n".join(
    [
        "Health goals:",
        "- Sleep 8 hours",
        "",
        "1. Health",
        "- Stretch 15m",
        "",
    ]
)


class ImportFolderTests(unittest.TestCase):
    maxDiff = None

    def test_module_imports_are_stdlib_only(self) -> None:
        source = (ROOT / "core" / "import_folder.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        allowed = {
            "__future__",
            "argparse",
            "dataclasses",
            "datetime",
            "hashlib",
            "json",
            "mimetypes",
            "os",
            "pathlib",
            "re",
            "sqlite3",
            "stat",
            "sys",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], allowed)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    self.assertTrue((node.module or "").startswith("importers"))
                    continue
                module = (node.module or "").split(".")[0]
                self.assertIn(module, allowed)
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        for name in ("category", "goal", "task", "purchase", "oplog"):
            self.assertNotIn(f"TABLE {name}", schema)
            self.assertNotIn(f"TABLE IF NOT EXISTS {name}", schema)

    def test_author_category_derived_blobs_and_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_tree(root)
            db = Path(tmp) / "notes.sqlite"
            before = _mtimes(root)
            report = import_folder(root, db)
            self.assertEqual(_mtimes(root), before)
            self.assertFalse(report.dry_run)
            self.assertGreater(report.counts()["tasks"], 0)
            self._assert_tree(root, db, report)

    def test_odd_unreadable_and_malformed_do_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_tree(root)
            db = Path(tmp) / "notes.sqlite"
            report = import_folder(root, db)
            warnings = "\n".join(report.warnings)
            self.assertIn("unreadable", warnings)
            self.assertIn("gone.txt", warnings)
            self.assertIn("not a regular file", warnings)
            self.assertIn("pipe.txt", warnings)
            self.assertIn("invalid utf-8", warnings)
            self.assertIn("unmatched formatted file", warnings)
            with NoteStore.open(db) as store:
                latin = store.get_note("etienne/Body/latin1.txt")
                self.assertIsNotNone(latin)
                assert latin is not None
                self.assertIn("\ufffd", latin.text)
                bad = store.get_note("etienne/Body/bad.rtf")
                self.assertIsNotNone(bad)
                assert bad is not None
                self.assertIsInstance(bad.text, str)
                self.assertEqual(bad.text, read_rtf(root / "etienne/Body/bad.rtf"))
                odd = store.get_note("etienne/Body/odd name (v2) [final].txt")
                self.assertIsNotNone(odd)
                assert odd is not None
                self.assertEqual(odd.title, "odd name (v2) [final]")
                self.assertEqual(odd.text, "odd\n")
                dots = store.get_note("etienne/Body/file.with.dots.txt")
                self.assertIsNotNone(dots)
                assert dots is not None
                self.assertEqual(dots.title, "file.with.dots")
                secret = store.get_note("etienne/Body/.secret.md")
                self.assertIsNotNone(secret)
                cafe = store.get_note("etienne/Body/caf\u00e9.txt")
                self.assertIsNotNone(cafe)
                assert cafe is not None
                self.assertEqual(cafe.text, "bonjour\n")
                empty = store.get_note("etienne/Body/empty.txt")
                self.assertIsNotNone(empty)
                assert empty is not None
                self.assertEqual(empty.text, "")
                byte_notes = [note for note in store.list_notes() if note.text == "byte-name\n"]
                self.assertEqual(len(byte_notes), 1)
                self.assertIn("caf", byte_notes[0].path)
                self.assertIn("\ufffd", byte_notes[0].path)
                self.assertFalse(any(note.path.startswith("alias/") for note in store.list_notes()))
                gone = store.get_note("etienne/Body/gone.txt")
                self.assertIsNone(gone)
                self.assertIsNone(store.get_note("etienne/Body/pipe.txt"))
                self.assertIsNone(store.get_note("etienne/Body/dirlink.txt"))
                self.assertIsNone(store.get_blob("etienne/Body/dirlink.txt"))

    def test_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_small(root)
            db = Path(tmp) / "fresh.sqlite"
            sample = root / "etienne" / "Health" / "goals.txt"
            digest = hashlib.sha256(sample.read_bytes()).hexdigest()
            stamped = sample.stat().st_mtime
            report = import_folder(root, db, dry_run=True)
            self.assertTrue(report.dry_run)
            self.assertFalse(db.exists())
            self.assertFalse(Path(str(db) + "-journal").exists())
            self.assertFalse(Path(str(db) + "-wal").exists())
            self.assertEqual(hashlib.sha256(sample.read_bytes()).hexdigest(), digest)
            self.assertEqual(sample.stat().st_mtime, stamped)
            self.assertGreater(report.counts()["inserted"], 0)
            self.assertEqual(report.counts()["updated"], 0)
            self.assertIn("derived_from=etienne/Health/goals.txt", report.to_text())
            self.assertIn(" stub ", " " + report.to_text())
            self.assertIn("unknown author 'guest'", report.to_text())

            import_folder(root, db)
            snapshot = db.read_bytes()
            again = import_folder(root, db, dry_run=True)
            self.assertTrue(again.dry_run)
            self.assertEqual(db.read_bytes(), snapshot)
            self.assertEqual(again.counts()["inserted"], 0)
            self.assertEqual(again.counts()["updated"], 0)
            self.assertGreater(again.counts()["unchanged"], 0)
            self.assertEqual(sample.stat().st_mtime, stamped)

    def test_reimport_is_idempotent_by_path_and_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_small(root)
            db = root / "store.sqlite"
            first = import_folder(root, db)
            self.assertFalse(any(action.path == "store.sqlite" for action in first.actions))
            with NoteStore.open(db) as store:
                first_notes = store.list_notes()
                first_blobs = store.list_blobs()
                first_extract = store.get_extract("etienne/Health/goals.txt")
            self.assertIsNotNone(first_extract)
            blob_snapshot = db.read_bytes()

            second = import_folder(root, db)
            self.assertEqual(db.read_bytes(), blob_snapshot)
            self.assertEqual(second.counts()["inserted"], 0)
            self.assertEqual(second.counts()["updated"], 0)
            self.assertFalse(any(action.path == "store.sqlite" for action in second.actions))
            with NoteStore.open(db) as store:
                self.assertEqual(store.list_notes(), first_notes)
                self.assertEqual(store.list_blobs(), first_blobs)
                self.assertEqual(store.get_extract("etienne/Health/goals.txt"), first_extract)
                self.assertIsNone(store.get_blob("store.sqlite"))

            goals = root / "etienne" / "Health" / "goals.txt"
            os.utime(goals, (goals.stat().st_atime, goals.stat().st_mtime + 120))
            touched = import_folder(root, db)
            goal_action = _action(touched, "etienne/Health/goals.txt")
            self.assertEqual(goal_action.action, "unchanged")
            with NoteStore.open(db) as store:
                self.assertEqual(store.list_notes(), first_notes)

            goals.write_text(GOALS + "- Call the clinic\n", encoding="utf-8")
            updated = import_folder(root, db)
            self.assertEqual(_action(updated, "etienne/Health/goals.txt").action, "update")
            self.assertEqual(_action(updated, "etienne/Health/pic.png").action, "unchanged")
            self.assertEqual(
                _action(updated, "etienne/Health/formatted/goals.md").action,
                "unchanged",
            )
            with NoteStore.open(db) as store:
                note = store.get_note("etienne/Health/goals.txt")
                self.assertIsNotNone(note)
                assert note is not None
                original = next(row for row in first_notes if row.path == note.path)
                self.assertEqual(note.id, original.id)
                self.assertNotEqual(note.imported_at, original.imported_at)
                self.assertIn("Call the clinic", note.text)
                self.assertEqual(
                    note.content_hash,
                    hashlib.sha256(note.text.encode("utf-8")).hexdigest(),
                )
                extract = store.get_extract(note.path)
                self.assertIsNotNone(extract)
                assert extract is not None
                self.assertEqual(
                    sorted(task["title"] for task in extract["tasks"]),
                    ["Call the clinic", "Stretch"],
                )
                others = [row for row in store.list_notes() if row.path != note.path]
                previous = [row for row in first_notes if row.path != note.path]
                self.assertEqual(others, previous)

            picture = root / "etienne" / "Health" / "pic.png"
            picture.write_bytes(b"\x89PNG\r\n\x1a\nchanged")
            blob_report = import_folder(root, db)
            self.assertEqual(_action(blob_report, "etienne/Health/pic.png").action, "update")
            with NoteStore.open(db) as store:
                blob = store.get_blob("etienne/Health/pic.png")
                stub = store.get_note("etienne/Health/pic.png")
                self.assertIsNotNone(blob)
                self.assertIsNotNone(stub)
                assert blob is not None and stub is not None
                previous_blob = next(row for row in first_blobs if row.path == blob.path)
                self.assertEqual(blob.id, previous_blob.id)
                self.assertEqual(stub.id, next(row for row in first_notes if row.path == stub.path).id)
                self.assertEqual(blob.data, b"\x89PNG\r\n\x1a\nchanged")
                self.assertEqual(blob.sha256, hashlib.sha256(blob.data).hexdigest())
                self.assertEqual(blob.size, len(blob.data))
                self.assertIn(blob.sha256, stub.text)
                self.assertTrue(stub.text.startswith("blob:"))
                self.assertEqual(
                    stub.content_hash,
                    hashlib.sha256(stub.text.encode("utf-8")).hexdigest(),
                )
                self.assertEqual(store.get_note("etienne/Health/goals.txt").text, note.text)  # type: ignore[union-attr]

    def test_dry_run_and_extract_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_small(root)
            db = Path(tmp) / "notes.sqlite"
            quiet = import_folder(root, db, extract_tasks=False)
            self.assertEqual(quiet.extracts, ())
            self.assertEqual(quiet.counts()["tasks"], 0)
            with NoteStore.open(db) as store:
                self.assertIsNone(store.get_extract("etienne/Health/goals.txt"))
                self.assertIsNotNone(store.get_note("etienne/Health/goals.txt"))

    def test_schema_columns_do_not_replace_plan_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_small(root)
            db = Path(tmp) / "shared.sqlite"
            conn = sqlite3.connect(db)
            conn.execute("PRAGMA user_version = 7")
            conn.execute("CREATE TABLE task (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
            conn.execute("CREATE TABLE category (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execute("INSERT INTO task (title) VALUES ('keep-me')")
            conn.commit()
            conn.close()

            import_folder(root, db)
            conn = sqlite3.connect(db)
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
                self.assertEqual(
                    conn.execute("SELECT title FROM task").fetchone()[0],
                    "keep-me",
                )
                self.assertEqual(
                    [row[1] for row in conn.execute("PRAGMA table_info(notes)")],
                    NOTE_COLUMNS,
                )
                self.assertEqual(
                    [row[1] for row in conn.execute("PRAGMA table_info(blobs)")],
                    BLOB_COLUMNS,
                )
                self.assertEqual(
                    [row[1] for row in conn.execute("PRAGMA table_info(note_extract)")],
                    ["note_id", "document"],
                )
                names = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
                self.assertTrue({"notes", "blobs", "note_extract", "task", "category"} <= names)
            finally:
                conn.close()

    def test_empty_folder_and_bad_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "empty"
            root.mkdir()
            db = Path(tmp) / "empty.sqlite"
            report = import_folder(root, db)
            self.assertEqual(report.counts()["files"], 0)
            with NoteStore.open(db) as store:
                self.assertEqual(store.list_notes(), [])
                self.assertEqual(store.list_blobs(), [])
            snapshot = db.read_bytes()
            again = import_folder(root, db)
            self.assertEqual(again.counts()["files"], 0)
            self.assertEqual(db.read_bytes(), snapshot)
            missing = root / "missing"
            with self.assertRaises(FileNotFoundError):
                import_folder(missing, db)
            file_path = root / "a.txt"
            file_path.write_text("x\n", encoding="utf-8")
            with self.assertRaises(NotADirectoryError):
                import_folder(file_path, db)
            with self.assertRaises(ValueError):
                import_folder(root, None, dry_run=False)

    def test_cli_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "notes"
            _build_small(root)
            db = Path(tmp) / "cli.sqlite"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "core.import_folder",
                    str(root),
                    "--dry-run",
                    "--json",
                    "--db",
                    str(db),
                ],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertFalse(db.exists())
            payload = json.loads(completed.stdout)
            self.assertTrue(payload["dry_run"])
            self.assertGreater(payload["counts"]["notes"], 0)
            self.assertGreater(payload["counts"]["blobs"], 0)
            self.assertGreater(payload["counts"]["tasks"], 0)
            paths = {action["path"]: action for action in payload["actions"]}
            self.assertEqual(paths["etienne/Health/goals.txt"]["author_kind"], "human")
            self.assertEqual(paths["etienne/Health/goals.txt"]["category"], "Health")
            self.assertEqual(
                paths["etienne/Health/formatted/goals.md"]["derived_from"],
                "etienne/Health/goals.txt",
            )
            self.assertEqual(paths["agent/Ops/log.md"]["author_kind"], "agent")
            self.assertEqual(paths["etienne/Health/pic.png"]["kind"], "blob")
            self.assertTrue(payload["extracts"])
            self.assertEqual(payload["extracts"][0]["tasks"][0]["title"], "Stretch")

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = main([str(root), "--db", str(db), "--json"])
            self.assertEqual(code, 0)
            self.assertTrue(db.exists())
            written = json.loads(stdout.getvalue())
            self.assertFalse(written["dry_run"])
            self.assertEqual(written["counts"]["inserted"], payload["counts"]["inserted"])

            text_out = io.StringIO()
            with redirect_stdout(text_out):
                text_code = main([str(root), "--db", str(db), "--dry-run"])
            self.assertEqual(text_code, 0)
            text = text_out.getvalue()
            self.assertIn("dry_run: true", text)
            self.assertIn("unchanged:", text)
            self.assertIn("task: Stretch", text)

            stderr = io.StringIO()
            with redirect_stderr(stderr), redirect_stdout(io.StringIO()):
                missing = main([str(root / "nope"), "--dry-run", "--db", str(db)])
            self.assertEqual(missing, 1)
            self.assertIn("nope", stderr.getvalue())

            default_db = Path(tmp) / "notes.sqlite"
            env = os.environ.copy()
            env["PYTHONPATH"] = str(ROOT)
            default = subprocess.run(
                [sys.executable, "-m", "core.import_folder", str(root), "--dry-run"],
                cwd=tmp,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(default.returncode, 0, default.stderr)
            self.assertIn("dry_run: true", default.stdout)
            self.assertFalse(default_db.exists())

    def _assert_tree(self, root: Path, db: Path, report: ImportReport) -> None:
        self.assertEqual(
            [row[1] for row in _pragma(db, "notes")],
            NOTE_COLUMNS,
        )
        with NoteStore.open(db) as store:
            notes = {note.path: note for note in store.list_notes()}
            blobs = {blob.path: blob for blob in store.list_blobs()}

        def note(path: str):
            self.assertIn(path, notes, path)
            return notes[path]

        body = note("etienne/Body/outline.rtf")
        self.assertEqual(body.author, "etienne")
        self.assertEqual(body.author_kind, "human")
        self.assertEqual(body.category, "Body")
        self.assertIsNone(body.derived_from)
        self.assertEqual(body.text, read_rtf(root / "etienne/Body/outline.rtf"))
        self.assertNotIn("fonttbl", body.text)
        self.assertNotIn("Helvetica", body.text)
        self.assertNotIn("Synthetic", body.text)
        self.assertEqual(
            body.content_hash,
            hashlib.sha256(body.text.encode("utf-8")).hexdigest(),
        )
        parsed = parse_lifecategories(body.text, source_note=body.path)
        with NoteStore.open(db) as store:
            stored = store.get_extract(body.path)
        self.assertEqual(stored, parsed)
        self.assertEqual(stored["categories"][0]["name"], "Health")
        self.assertEqual(stored["tasks"][0]["title"], "Stretch")
        self.assertEqual(stored["tasks"][0]["est_minutes"], 15)
        self.assertEqual(body.category, "Body")
        report_docs = [doc for doc in report.extracts if doc["source_note"] == body.path]
        self.assertEqual(report_docs, [parsed])

        plain = note("etienne/Body/plain.txt")
        self.assertEqual(plain.text, "hello etienne\r\n")
        self.assertEqual(plain.author_kind, "human")
        self.assertEqual(plain.category, "Body")
        derived_plain = note("etienne/Body/formatted/plain.md")
        self.assertEqual(derived_plain.derived_from, "etienne/Body/plain.txt")
        self.assertEqual(derived_plain.category, "Body")
        self.assertNotEqual(derived_plain.text, plain.text)

        outline_md = note("etienne/Body/formatted/outline.md")
        self.assertEqual(outline_md.derived_from, "etienne/Body/outline.rtf")
        nested = note("etienne/Body/deep/nested.txt")
        self.assertEqual(nested.category, "Body")
        self.assertNotEqual(nested.category, "deep")
        nested_md = note("etienne/Body/formatted/deep/nested.md")
        self.assertEqual(nested_md.derived_from, "etienne/Body/deep/nested.txt")
        self.assertEqual(nested_md.category, "Body")

        missing = note("etienne/Body/formatted/missing.md")
        self.assertIsNone(missing.derived_from)
        self.assertTrue(any("unmatched formatted file" in item for item in missing_warnings(report, missing.path)))

        linked = note("etienne/Body/formatted/note.md")
        self.assertEqual(linked.derived_from, "etienne/Body/note.rtf")
        warning = " ".join(missing_warnings(report, linked.path))
        self.assertIn("multiple originals", warning)
        self.assertIn("etienne/Body/note.rtf", warning)
        self.assertIn("etienne/Body/note.txt", warning)

        weird = note("etienne/Body/Weird.TXT")
        self.assertEqual(weird.author_kind, "human")
        self.assertEqual(note("etienne/Body/formatted/weird.md").derived_from, weird.path)

        mirror = note("etienne/formatted/Body/mirror.md")
        self.assertEqual(mirror.author, "etienne")
        self.assertEqual(mirror.author_kind, "human")
        self.assertEqual(mirror.category, "Body")
        self.assertEqual(mirror.derived_from, "etienne/Body/mirror.txt")

        top = note("etienne/Top.txt")
        self.assertEqual(top.author, "etienne")
        self.assertEqual(top.author_kind, "human")
        self.assertIsNone(top.category)
        self.assertTrue(any("no category" in item for item in missing_warnings(report, top.path)))

        case_author = note("Etienne/Work/a.txt")
        self.assertEqual(case_author.author, "Etienne")
        self.assertEqual(case_author.author_kind, "human")
        self.assertEqual(case_author.category, "Work")
        labs = note("AGENT/Labs/b.md")
        self.assertEqual(labs.author, "AGENT")
        self.assertEqual(labs.author_kind, "agent")
        self.assertEqual(labs.category, "Labs")

        log = note("agent/Ops/log.md")
        self.assertEqual(log.author, "agent")
        self.assertEqual(log.author_kind, "agent")
        self.assertEqual(log.category, "Ops")
        self.assertIsNone(log.derived_from)

        guest = note("guest/Misc/note.txt")
        self.assertEqual(guest.author, "guest")
        self.assertEqual(guest.author_kind, "unknown")
        self.assertEqual(guest.category, "Misc")
        self.assertTrue(any("unknown author 'guest'" in item for item in missing_warnings(report, guest.path)))

        loose = note("loose.md")
        self.assertIsNone(loose.author)
        self.assertEqual(loose.author_kind, "unknown")
        self.assertIsNone(loose.category)
        loose_warnings = " ".join(missing_warnings(report, loose.path))
        self.assertIn("unknown author", loose_warnings)
        self.assertIn("no category", loose_warnings)

        with NoteStore.open(db) as store:
            self.assertIsNone(store.get_extract(plain.path))
            shot = store.get_blob("etienne/Body/shot.png")
            shot_note = store.get_note("etienne/Body/shot.png")
            formatted_shot = store.get_blob("etienne/Body/formatted/shot.png")
            formatted_note = store.get_note("etienne/Body/formatted/shot.png")
            widget = store.get_blob("etienne/Body/widget.qzx")
            widget_note = store.get_note("etienne/Body/widget.qzx")
        self.assertIsNotNone(shot)
        self.assertIsNotNone(shot_note)
        self.assertIsNotNone(formatted_shot)
        self.assertIsNotNone(formatted_note)
        self.assertIsNotNone(widget)
        self.assertIsNotNone(widget_note)
        assert shot is not None and shot_note is not None
        assert formatted_shot is not None and formatted_note is not None
        assert widget is not None and widget_note is not None
        self.assertEqual(shot.mime, "image/png")
        self.assertEqual(shot.data, b"\x89PNG\r\n\x1a\nfake")
        self.assertEqual(shot.size, len(shot.data))
        self.assertEqual(shot.sha256, hashlib.sha256(shot.data).hexdigest())
        self.assertEqual(shot_note.path, shot.path)
        self.assertEqual(shot_note.author_kind, "human")
        self.assertEqual(shot_note.category, "Body")
        self.assertIsNone(shot_note.derived_from)
        self.assertIn(shot.sha256, shot_note.text)
        self.assertTrue(shot_note.text.startswith("blob:"))
        self.assertEqual(formatted_note.derived_from, "etienne/Body/shot.png")
        self.assertEqual(formatted_shot.mime, "image/png")
        self.assertNotEqual(formatted_shot.sha256, shot.sha256)
        self.assertEqual(widget.mime, "application/octet-stream")
        self.assertEqual(widget_note.path, widget.path)
        self.assertIn(widget.sha256, widget_note.text)
        self.assertEqual(set(blobs), {
            "etienne/Body/shot.png",
            "etienne/Body/formatted/shot.png",
            "etienne/Body/widget.qzx",
        })
        for path, blob in blobs.items():
            self.assertEqual(notes[path].path, path)
            self.assertEqual(blob.size, len(blob.data))
            self.assertEqual(blob.sha256, hashlib.sha256(blob.data).hexdigest())

        imported_at = {row.imported_at for row in notes.values()}
        self.assertTrue(all(stamp.endswith("Z") for stamp in imported_at))
        self.assertTrue(all("/" in row.path or row.path == "loose.md" for row in notes.values()))
        self.assertTrue(all("\\" not in row.path for row in notes.values()))


def missing_warnings(report: ImportReport, path: str) -> tuple[str, ...]:
    for action in report.actions:
        if action.path == path:
            return action.warnings
    raise AssertionError(path)


def _action(report: ImportReport, path: str):
    for action in report.actions:
        if action.path == path:
            return action
    raise AssertionError(path)


def _pragma(db: Path, table: str) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return list(conn.execute(f"PRAGMA table_info({table})"))
    finally:
        conn.close()


def _mtimes(root: Path) -> dict[str, int]:
    found = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            found[str(path.relative_to(root))] = path.stat().st_mtime_ns
    return found


def _write(root: Path, rel: str, content: str | bytes) -> None:
    path = root.joinpath(*Path(rel).parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
        return
    path.write_text(content, encoding="utf-8", newline="")


def _build_tree(root: Path) -> None:
    files: dict[str, str | bytes] = {
        "etienne/Body/outline.rtf": OUTLINE_RTF,
        "etienne/Body/plain.txt": "hello etienne\r\n",
        "etienne/Body/readme.md": "# Title\n",
        "etienne/Body/deep/nested.txt": "nested\n",
        "etienne/Body/formatted/plain.md": "hello **etienne**\n",
        "etienne/Body/formatted/outline.md": "Rendered outline\n",
        "etienne/Body/formatted/missing.md": "no original\n",
        "etienne/Body/formatted/deep/nested.md": "nested rendered\n",
        "etienne/Body/shot.png": b"\x89PNG\r\n\x1a\nfake",
        "etienne/Body/formatted/shot.png": b"formatted-png",
        "etienne/Body/note.rtf": r"{\rtf1 Original note}",
        "etienne/Body/note.txt": "plain original\n",
        "etienne/Body/formatted/note.md": "formatted note\n",
        "etienne/Body/bad.rtf": b"NOTRTF\x00\xff{\\rtf1 \\par",
        "etienne/Body/latin1.txt": b"caf\xe9\n",
        "etienne/Body/odd name (v2) [final].txt": "odd\n",
        "etienne/Body/file.with.dots.txt": "dots\n",
        "etienne/Body/.secret.md": "secret\n",
        "etienne/Body/widget.qzx": b"\x00\x01\x02\x03",
        "etienne/Body/empty.txt": "",
        "etienne/Body/caf\u00e9.txt": "bonjour\n",
        "etienne/Body/Weird.TXT": "W\n",
        "etienne/Body/formatted/weird.md": "w rendered\n",
        "etienne/Body/mirror.txt": "mirror\n",
        "etienne/formatted/Body/mirror.md": "mirror rendered\n",
        "etienne/Top.txt": "top\n",
        "Etienne/Work/a.txt": "case\n",
        "agent/Ops/log.md": "agent log\n",
        "AGENT/Labs/b.md": "labs\n",
        "guest/Misc/note.txt": "guest note\n",
        "loose.md": "loose\n",
    }
    for rel, content in files.items():
        _write(root, rel, content)
    os.symlink(root / "does-not-exist", root / "etienne" / "Body" / "gone.txt")
    os.symlink(root / "etienne", root / "etienne" / "Body" / "dirlink.txt")
    os.symlink(root / "etienne", root / "alias")
    os.mkfifo(root / "etienne" / "Body" / "pipe.txt")
    raw = os.fsencode(root / "etienne" / "Body") + b"/caf\xff.txt"
    fd = os.open(raw, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o644)
    try:
        os.write(fd, b"byte-name\n")
    finally:
        os.close(fd)


def _build_small(root: Path) -> None:
    files: dict[str, str | bytes] = {
        "etienne/Health/goals.txt": GOALS,
        "etienne/Health/formatted/goals.md": "rendered goals\n",
        "etienne/Health/pic.png": b"\x89PNG\r\n\x1a\n",
        "agent/Ops/log.md": "agent log\n",
        "guest/Misc/note.txt": "guest\n",
    }
    for rel, content in files.items():
        _write(root, rel, content)


if __name__ == "__main__":
    unittest.main()
