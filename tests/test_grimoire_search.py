"""FTS5 search over grimoire notes: rebuild, update, filters, and the HTTP route."""

from __future__ import annotations

import json
import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.grimoire import (
    INDEX_FILENAME,
    ConflictError,
    ForbiddenError,
    Grimoire,
    Note,
    SearchUnavailableError,
    ValidationError,
    api_error,
    parse_note,
    register,
    serialize_note,
)
from tests.test_grimoire import _Config, _FakeRouter

FIXTURE_COUNT = 200
AUTHORS = ("human", "agent", "system")
CATEGORIES = ("lore", "ops", "journal", "spec")


def fixture_note(index: int) -> Note:
    """One generated note. ``index`` is 0 .. FIXTURE_COUNT-1."""

    body = f"commonanchor marker{index:04d} prose {index}"
    if index == 0:
        body += " caf\u00e9"
    return Note(
        id=f"n{index:04d}",
        author=AUTHORS[index % 3],
        model=f"mdl{index:04d}",
        category=CATEGORIES[index % 4],
        kind="knd0" if index % 2 == 0 else "knd1",
        created=f"2020-06-01T00:{index // 60:02d}:{index % 60:02d}.{index:06d}Z",
        version=1,
        links=(f"lnk{index:04d}",),
        derived_from=(f"src{index:04d}",),
        body=body,
    )


def write_fixtures(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for index in range(FIXTURE_COUNT):
        note = fixture_note(index)
        (root / f"{note.id}.md").write_text(
            serialize_note(note),
            encoding="utf-8",
            newline="\n",
        )


def _ids(
    store: Grimoire,
    q: str | None = None,
    **filters: str,
) -> list[str]:
    return [note.id for note in store.search(q, **filters)]


class SearchFixtureTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.root = self.data / "grimoire"
        write_fixtures(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def open(self) -> Grimoire:
        return Grimoire(self.data)

    def test_rebuild_from_files(self) -> None:
        self.assertEqual(FIXTURE_COUNT, 200)
        self.assertEqual(len(list(self.root.glob("*.md"))), 200)
        self.assertFalse((self.data / INDEX_FILENAME).exists())

        store = self.open()
        self.assertEqual(store.index_path, store.data_dir / INDEX_FILENAME)
        self.assertTrue(store.index_path.is_file())
        self.assertFalse(any(path.suffix == ".sqlite" for path in self.root.iterdir()))

        conn = sqlite3.connect(store.index_path)
        try:
            indexed = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(indexed, 200)

        self.assertEqual(len(_ids(store, "commonanchor")), 200)
        self.assertEqual(_ids(store, "marker0042"), ["n0042"])
        self.assertEqual(store.search("marker0042"), [fixture_note(42)])
        self.assertEqual(store.search(), store.list())

        # A file changed behind the store stays stale until the next start.
        path = self.root / "n0042.md"
        current = parse_note(path.read_text(encoding="utf-8"))
        path.write_text(
            serialize_note(replace(current, body="externalonly")),
            encoding="utf-8",
            newline="\n",
        )
        stale = store.search("marker0042")
        self.assertEqual([note.id for note in stale], ["n0042"])
        self.assertEqual(stale[0].body, "externalonly")
        self.assertEqual(store.search("externalonly"), [])

        fresh = self.open()
        self.assertEqual(fresh.search("marker0042"), [])
        rebuilt = fresh.search("externalonly")
        self.assertEqual([note.id for note in rebuilt], ["n0042"])
        self.assertEqual(rebuilt[0].body, "externalonly")
        self.assertEqual(len(fresh.search("commonanchor")), 199)

    def test_update_on_write(self) -> None:
        store = self.open()
        other = self.open()
        updated = store.update(
            "n0042",
            1,
            author="human",
            body="rewritten marker9999",
            category="shifted",
            model="mdlreplaced",
            links=["lnkchanged"],
            derived_from=["srcchanged"],
        )
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.author, "human")
        self.assertEqual(store.search("marker0042"), [])
        self.assertEqual(store.search("marker9999"), [updated])
        self.assertEqual(_ids(store, "mdl0042"), [])
        self.assertEqual(_ids(store, "mdlreplaced"), ["n0042"])
        self.assertEqual(_ids(store, "lnkchanged"), ["n0042"])
        self.assertEqual(_ids(store, "srcchanged"), ["n0042"])
        self.assertEqual(_ids(store, category="shifted"), ["n0042"])
        self.assertEqual(len(store.search(category="journal")), 49)
        self.assertEqual(len(store.search("commonanchor")), 199)
        # The other instance reads the same index file; it does not keep a copy.
        self.assertEqual(other.search("marker9999"), [updated])
        self.assertEqual(other.search("marker0042"), [])

        created = store.create(
            "brand new freshmarker",
            author="agent",
            model="mdlnew",
            category="ops",
            kind="knd0",
            note_id="extra-note",
        )
        self.assertEqual(store.search("freshmarker"), [created])
        self.assertEqual(len(store.search()), 201)
        self.assertEqual(other.search("freshmarker"), [created])

        # Search is the index, then the file. A later edit to the file that
        # bypasses Grimoire does not change which tokens hit.
        path = self.root / "n0042.md"
        on_disk = parse_note(path.read_text(encoding="utf-8"))
        path.write_text(
            serialize_note(replace(on_disk, body="externalonly")),
            encoding="utf-8",
            newline="\n",
        )
        hit = store.search("marker9999")
        self.assertEqual([note.id for note in hit], ["n0042"])
        self.assertEqual(hit[0].body, "externalonly")
        self.assertEqual(store.search("externalonly"), [])

    def test_filters(self) -> None:
        store = self.open()

        def expect(*, author: str | None = None, category: str | None = None) -> list[str]:
            ids = []
            for index in range(FIXTURE_COUNT):
                note = fixture_note(index)
                if author is not None and note.author != author:
                    continue
                if category is not None and note.category != category:
                    continue
                ids.append(note.id)
            return ids

        self.assertEqual(_ids(store, author="human"), expect(author="human"))
        self.assertEqual(_ids(store, author="agent"), expect(author="agent"))
        self.assertEqual(_ids(store, author="system"), expect(author="system"))
        self.assertEqual(len(expect(author="human")), 67)
        self.assertEqual(len(expect(author="agent")), 67)
        self.assertEqual(len(expect(author="system")), 66)
        for category in CATEGORIES:
            self.assertEqual(_ids(store, category=category), expect(category=category))
            self.assertEqual(len(expect(category=category)), 50)

        lore_agents = expect(author="agent", category="lore")
        self.assertEqual(len(lore_agents), 17)
        self.assertEqual(
            _ids(store, author="agent", category="lore"),
            lore_agents,
        )
        self.assertEqual(
            _ids(store, author="agent", category="lore"),
            [note.id for note in store.list(author="agent", category="lore")],
        )
        self.assertCountEqual(
            _ids(store, "lore", author="agent"),
            lore_agents,
        )
        self.assertEqual(
            _ids(store, "marker0042", author="human", category="journal"),
            ["n0042"],
        )
        self.assertEqual(_ids(store, "marker0042", author="agent"), [])
        self.assertEqual(_ids(store, "marker0042", category="lore"), [])

        # Header fields are in the index even when the body does not contain them.
        self.assertEqual(_ids(store, "mdl0042"), ["n0042"])
        self.assertEqual(_ids(store, "lnk0042"), ["n0042"])
        self.assertEqual(_ids(store, "src0042"), ["n0042"])
        self.assertEqual(_ids(store, "n0042"), ["n0042"])
        self.assertCountEqual(
            _ids(store, "knd1"),
            [fixture_note(index).id for index in range(FIXTURE_COUNT) if index % 2 == 1],
        )
        self.assertEqual(len(_ids(store, "CommonAnchor")), 200)
        self.assertEqual(_ids(store, "caf\u00e9"), ["n0000"])
        self.assertEqual(_ids(store, "cafe"), ["n0000"])
        self.assertEqual(_ids(store, "notawordintheset"), [])
        self.assertEqual(_ids(store, "***"), [])
        self.assertEqual(len(_ids(store, "   ")), 200)
        self.assertEqual(len(_ids(store, "")), 200)
        self.assertEqual(store.search("   "), store.list())

        store.create(
            "x",
            author="human",
            category="lorebook",
            note_id="lorebook-note",
        )
        self.assertNotIn("lorebook-note", _ids(store, category="lore"))
        self.assertEqual(_ids(store, "lorebook"), ["lorebook-note"])
        self.assertNotIn("lorebook-note", _ids(store, "lore"))

        with self.assertRaises(ValidationError):
            store.search(author="wizard")
        with self.assertRaises(ValidationError):
            store.search(q=1)  # type: ignore[arg-type]

    def test_delete_index_and_rebuild(self) -> None:
        store = self.open()
        index = store.index_path
        self.assertEqual(_ids(store, "marker0007"), ["n0007"])

        index.unlink()
        self.assertFalse(index.exists())
        self.assertEqual(len(list(self.root.glob("*.md"))), 200)
        self.assertEqual(store.get("n0007").body, fixture_note(7).body)
        self.assertEqual(_ids(store, "marker0007"), ["n0007"])
        self.assertTrue(index.is_file())
        self.assertEqual(len(store.search("commonanchor")), 200)

        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(index) + suffix).write_bytes(b"stale")
        index.write_bytes(b"this is not a sqlite database")
        self.assertEqual(store.rebuild_index(), 200)
        self.assertEqual(len(store.search("commonanchor")), 200)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(str(index) + suffix).exists())
        conn = sqlite3.connect(index)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 200)
        finally:
            conn.close()

        path = self.root / "n0007.md"
        current = parse_note(path.read_text(encoding="utf-8"))
        path.write_text(
            serialize_note(replace(current, body="deletedindex")),
            encoding="utf-8",
            newline="\n",
        )
        self.assertEqual(store.search("deletedindex"), [])
        self.assertEqual(_ids(store, "marker0007"), ["n0007"])
        index.unlink()
        rebuilt = store.search("deletedindex")
        self.assertEqual([note.id for note in rebuilt], ["n0007"])
        self.assertEqual(rebuilt[0].body, "deletedindex")
        self.assertEqual(store.search("marker0007"), [])
        self.assertTrue(index.is_file())

    def test_search_route_does_not_collide_with_id(self) -> None:
        store = self.open()
        router = _FakeRouter()
        register(router)
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in router.routes]
        self.assertLess(
            mounted.index(("GET", "/api/grimoire/search")),
            mounted.index(("GET", "/api/grimoire/{id}")),
        )
        config = _Config(self.data)

        def call(method, path, query=None, body=None):
            raw = b"" if body is None else json.dumps(body).encode("utf-8")
            return router.dispatch(
                method,
                path,
                query=query,
                body=raw,
                config=config,
            )

        status, payload = call(
            "GET",
            "/api/grimoire/search",
            query={"q": ["marker0042"]},
        )
        self.assertEqual(status, 200)
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["id"], "n0042")
        self.assertEqual(payload[0]["body"], fixture_note(42).body)
        self.assertEqual(payload[0]["version"], 1)

        status, one = call("GET", "/api/grimoire/n0042")
        self.assertEqual(status, 200)
        self.assertIsInstance(one, dict)
        self.assertEqual(one["id"], "n0042")
        self.assertEqual(one, store.get("n0042").to_dict())

        status, agents = call(
            "GET",
            "/api/grimoire/search",
            query={"author": ["agent"], "category": ["lore"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            [note["id"] for note in agents],
            _ids(store, author="agent", category="lore"),
        )
        self.assertEqual(len(agents), 17)

        status, blank = call(
            "GET",
            "/api/grimoire/search",
            query={"q": [""], "category": ["spec"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(blank), 50)

        status, bad = call(
            "GET",
            "/api/grimoire/search",
            query={"author": ["wizard"]},
        )
        self.assertEqual(status, 400)
        self.assertEqual(bad["error"], "ValidationError")

        status, updated = call(
            "PUT",
            "/api/grimoire/n0001",
            body={"base_version": 1, "author": "human", "body": "via http httptoken"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["version"], 2)
        status, found = call(
            "GET",
            "/api/grimoire/search",
            query={"q": ["httptoken"]},
        )
        self.assertEqual([note["id"] for note in found], ["n0001"])
        self.assertEqual(found[0]["body"], "via http httptoken")
        status, old = call(
            "GET",
            "/api/grimoire/search",
            query={"q": ["marker0001"]},
        )
        self.assertEqual(old, [])

        status, named = call(
            "POST",
            "/api/grimoire",
            body={
                "body": "named search markersearch",
                "author": "system",
                "id": "search",
                "category": "ops",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(named["id"], "search")
        status, by_token = call(
            "GET",
            "/api/grimoire/search",
            query={"q": ["markersearch"]},
        )
        self.assertEqual(status, 200)
        self.assertIsInstance(by_token, list)
        self.assertEqual([note["id"] for note in by_token], ["search"])
        status, everyone = call("GET", "/api/grimoire/search")
        self.assertIsInstance(everyone, list)
        self.assertEqual(len(everyone), 201)
        self.assertIn("search", [note["id"] for note in everyone])


class _NoFts5:
    """Connection stand-in whose FTS5 statements fail the way a build without it does."""

    def execute(self, sql, *args, **kwargs):
        if isinstance(sql, str) and "fts5" in sql.lower():
            raise sqlite3.OperationalError("no such module: fts5")
        return self

    def executescript(self, sql):
        if isinstance(sql, str) and "fts5" in sql.lower():
            raise sqlite3.OperationalError("no such module: fts5")
        return self

    def executemany(self, *args, **kwargs):
        return self

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def commit(self):
        return None

    def close(self):
        return None


def _connect_without_fts5(real):
    def connect(path, *args, **kwargs):
        if path == ":memory:":
            return _NoFts5()
        return real(path, *args, **kwargs)

    return connect


class Fts5UnavailableTest(unittest.TestCase):
    def test_missing_fts5_is_a_clear_error(self) -> None:
        with TemporaryDirectory() as raw:
            data = Path(raw)
            root = data / "grimoire"
            root.mkdir()
            note = fixture_note(0)
            (root / f"{note.id}.md").write_text(
                serialize_note(note),
                encoding="utf-8",
                newline="\n",
            )
            real = sqlite3.connect
            with mock.patch(
                "wizardos.core.grimoire.sqlite3.connect",
                side_effect=_connect_without_fts5(real),
            ):
                with self.assertRaises(SearchUnavailableError) as caught:
                    Grimoire(data)
            exc = caught.exception
            self.assertIn("FTS5", str(exc))
            self.assertIn("not available", str(exc))
            self.assertEqual(exc.http_status, 503)
            status, body = api_error(exc)
            self.assertEqual(status, 503)
            self.assertEqual(body["error"], "SearchUnavailableError")
            self.assertEqual(body["status"], 503)
            self.assertIn("FTS5", body["message"])
            self.assertFalse((data / INDEX_FILENAME).exists())
            self.assertTrue((root / f"{note.id}.md").is_file())

    def test_writes_check_fts5_before_replacing_the_file(self) -> None:
        with TemporaryDirectory() as raw:
            data = Path(raw)
            store = Grimoire(data)
            note = store.create("mine", author="human", note_id="human-note")
            store.update("human-note", 1, author="human", body="version two")
            real = sqlite3.connect
            with mock.patch(
                "wizardos.core.grimoire.sqlite3.connect",
                side_effect=_connect_without_fts5(real),
            ):
                with self.assertRaises(ForbiddenError):
                    store.update(
                        "human-note",
                        2,
                        author="agent",
                        body="hijack",
                    )
                with self.assertRaises(ConflictError):
                    store.update(
                        "human-note",
                        1,
                        author="human",
                        body="stale",
                    )
                with self.assertRaises(SearchUnavailableError):
                    store.update(
                        "human-note",
                        2,
                        author="human",
                        body="should not land",
                    )
                with self.assertRaises(SearchUnavailableError):
                    store.create("x", author="human", note_id="nope")
                with self.assertRaises(SearchUnavailableError):
                    store.search("mine")
                self.assertEqual(store.get("human-note").body, "version two")
            self.assertFalse((data / "grimoire" / "nope.md").exists())
            self.assertEqual(store.get(note.id).version, 2)
            self.assertEqual(store.get(note.id).body, "version two")

    def test_search_route_returns_503(self) -> None:
        with TemporaryDirectory() as raw:
            data = Path(raw)
            router = _FakeRouter()
            register(router)
            config = _Config(data)
            real = sqlite3.connect
            with mock.patch(
                "wizardos.core.grimoire.sqlite3.connect",
                side_effect=_connect_without_fts5(real),
            ):
                status, payload = router.dispatch(
                    "GET",
                    "/api/grimoire/search",
                    query={"q": ["anything"]},
                    config=config,
                )
            self.assertEqual(status, 503)
            self.assertEqual(payload["error"], "SearchUnavailableError")
            self.assertIn("FTS5", payload["message"])


class EmptySearchTest(unittest.TestCase):
    def test_search_before_any_note_does_not_create_the_notes_directory(self) -> None:
        with TemporaryDirectory() as raw:
            data = Path(raw)
            store = Grimoire(data)
            self.assertEqual(store.search(), [])
            self.assertEqual(store.list(), [])
            self.assertFalse((data / "grimoire").exists())
            self.assertTrue(store.index_path.is_file())
            self.assertEqual(store.rebuild_index(), 0)


if __name__ == "__main__":
    unittest.main()
