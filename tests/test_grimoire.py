"""Grimoire create/get/list/update, conflicts, the agent/human rule, headers."""

from __future__ import annotations

import json
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.grimoire import (
    API_PREFIX,
    HEADER_BEGIN,
    HEADER_FIELDS,
    ConflictError,
    ForbiddenError,
    Grimoire,
    GrimoireError,
    NotFoundError,
    Note,
    ValidationError,
    api_error,
    exception_http_status,
    parse_note,
    serialize_note,
)


def _note(
    *,
    note_id: str,
    created: str,
    body: str = "body",
    author: str = "human",
    version: int = 1,
) -> Note:
    return Note(
        id=note_id,
        author=author,
        model="",
        category="lore",
        kind="note",
        created=created,
        version=version,
        links=(),
        derived_from=(),
        body=body,
    )


class GrimoireTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.store = Grimoire(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def path_for(self, note_id: str) -> Path:
        return self.data / "grimoire" / f"{note_id}.md"

    def read_note_file(self, note_id: str) -> str:
        # newline="\n" keeps a CR-LF body intact. Path.read_text on 3.12
        # translates newlines and has no newline argument.
        with self.path_for(note_id).open(encoding="utf-8", newline="\n") as handle:
            return handle.read()


class CreateGetListUpdateTest(GrimoireTestCase):
    def test_create_get_list_update(self) -> None:
        created = self.store.create(
            "Hello",
            author="human",
            category="lore",
            kind="note",
            model="",
            links=["a"],
            derived_from=[],
        )
        self.assertEqual(created.version, 1)
        self.assertEqual(created.author, "human")
        self.assertTrue(self.path_for(created.id).is_file())

        fetched = self.store.get(created.id)
        self.assertEqual(fetched, created)
        self.assertEqual(fetched.body, "Hello")

        listed = self.store.list()
        self.assertEqual([note.id for note in listed], [created.id])

        other = self.store.create(
            "second",
            author="agent",
            model="grok",
            category="ops",
            kind="log",
            note_id="note-two",
        )
        self.assertEqual(other.id, "note-two")
        ids = {note.id for note in self.store.list()}
        self.assertEqual(ids, {created.id, other.id})
        self.assertEqual(
            [note.id for note in self.store.list(author="agent")],
            ["note-two"],
        )
        self.assertEqual(
            [note.id for note in self.store.list(category="lore", kind="note")],
            [created.id],
        )

        updated = self.store.update(
            created.id,
            1,
            author="human",
            body="Hello world",
            links=["a", "b"],
        )
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.body, "Hello world")
        self.assertEqual(updated.links, ("a", "b"))
        self.assertEqual(updated.author, "human")
        self.assertEqual(updated.created, created.created)
        self.assertEqual(updated.category, "lore")
        self.assertEqual(updated.kind, "note")
        self.assertEqual(updated.derived_from, ())
        self.assertEqual(self.store.get(created.id), updated)

        again = self.store.update(
            created.id,
            base_version=2,
            author="system",
            body="Hello world",
            category="revised",
        )
        self.assertEqual(again.version, 3)
        self.assertEqual(again.category, "revised")
        self.assertEqual(again.author, "human")
        self.assertEqual(again.links, ("a", "b"))

    def test_caller_lists_are_copied(self) -> None:
        links = ["a"]
        note = self.store.create("x", author="human", links=links)
        links.append("b")
        self.assertEqual(self.store.get(note.id).links, ("a",))

    def test_missing_note_is_404(self) -> None:
        with self.assertRaises(NotFoundError) as caught:
            self.store.get("missing-note")
        self.assertEqual(caught.exception.http_status, 404)
        status, payload = api_error(caught.exception)
        self.assertEqual(status, 404)
        self.assertEqual(payload["id"], "missing-note")

    def test_duplicate_id_is_409(self) -> None:
        self.store.create("first", author="human", note_id="same-id")
        with self.assertRaises(ConflictError) as caught:
            self.store.create("second", author="agent", note_id="same-id")
        self.assertEqual(caught.exception.http_status, 409)
        self.assertEqual(self.store.get("same-id").body, "first")

    def test_list_orders_by_created_then_id(self) -> None:
        root = self.data / "grimoire"
        root.mkdir()
        notes = [
            _note(note_id="zzz", created="2020-01-01T00:00:00.000000Z"),
            _note(note_id="aaa", created="2021-01-01T00:00:00.000000Z"),
            _note(note_id="mmm", created="2020-01-01T00:00:00.000000Z"),
        ]
        for note in notes:
            (root / f"{note.id}.md").write_text(serialize_note(note), encoding="utf-8")
        self.assertEqual(
            [note.id for note in self.store.list()],
            ["mmm", "zzz", "aaa"],
        )

    def test_empty_list_before_any_write(self) -> None:
        self.assertEqual(self.store.list(), [])
        self.assertFalse((self.data / "grimoire").exists())

    def test_empty_body_round_trips(self) -> None:
        note = self.store.create("", author="system", note_id="empty-body")
        self.assertEqual(note.body, "")
        self.assertEqual(self.store.get("empty-body").body, "")
        text = self.read_note_file("empty-body")
        self.assertTrue(text.endswith("---\n"))
        self.assertEqual(parse_note(text).body, "")


class VersionConflictTest(GrimoireTestCase):
    def test_stale_base_version_is_409_and_does_not_write(self) -> None:
        note = self.store.create("v1", author="human", note_id="spell")
        self.store.update("spell", base_version=1, author="human", body="v2")
        with self.assertRaises(ConflictError) as caught:
            self.store.update("spell", base_version=1, author="human", body="stale")
        exc = caught.exception
        self.assertIsInstance(exc, GrimoireError)
        self.assertEqual(exc.http_status, 409)
        self.assertEqual(exception_http_status(exc), 409)
        self.assertEqual(exc.base_version, 1)
        self.assertEqual(exc.current_version, 2)
        status, payload = api_error(exc)
        self.assertEqual(status, 409)
        self.assertEqual(payload["status"], 409)
        self.assertEqual(payload["error"], "ConflictError")
        self.assertEqual(payload["id"], "spell")
        self.assertEqual(payload["base_version"], 1)
        self.assertEqual(payload["version"], 2)
        stored = self.store.get("spell")
        self.assertEqual(stored.body, "v2")
        self.assertEqual(stored.version, 2)

    def test_current_base_version_advances(self) -> None:
        note = self.store.create("v1", author="system", note_id="chain")
        self.assertEqual(note.version, 1)
        second = self.store.update("chain", 1, author="human", body="v2")
        third = self.store.update("chain", second.version, author="human", body="v3")
        self.assertEqual(third.version, 3)
        self.assertEqual(third.body, "v3")
        with self.assertRaises(ConflictError):
            self.store.update("chain", base_version=2, author="human", body="nope")
        self.assertEqual(self.store.get("chain").body, "v3")


class AgentHumanRuleTest(GrimoireTestCase):
    def test_agent_cannot_edit_human_note(self) -> None:
        note = self.store.create(
            "mine",
            author="human",
            model="",
            category="journal",
            kind="entry",
            note_id="human-note",
        )
        with self.assertRaises(ForbiddenError) as caught:
            self.store.update(
                "human-note",
                base_version=1,
                author="agent",
                body="hijack",
                category="taken",
            )
        exc = caught.exception
        self.assertEqual(exc.http_status, 403)
        self.assertEqual(exception_http_status(exc), 403)
        status, payload = api_error(exc)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "ForbiddenError")
        self.assertEqual(payload["id"], "human-note")
        self.assertIn("human", payload["message"])
        stored = self.store.get("human-note")
        self.assertEqual(stored, note)
        self.assertEqual(stored.body, "mine")
        self.assertEqual(stored.version, 1)
        self.assertEqual(stored.category, "journal")

    def test_agent_forbidden_even_when_version_is_also_stale(self) -> None:
        self.store.create("mine", author="human", note_id="human-note")
        self.store.update("human-note", 1, author="human", body="edited")
        with self.assertRaises(ForbiddenError) as caught:
            self.store.update(
                "human-note",
                base_version=1,
                author="agent",
                body="late hijack",
            )
        self.assertEqual(api_error(caught.exception)[0], 403)
        self.assertEqual(self.store.get("human-note").version, 2)
        self.assertEqual(self.store.get("human-note").body, "edited")

    def test_allowed_editors(self) -> None:
        human = self.store.create("h", author="human", note_id="from-human")
        agent = self.store.create(
            "a",
            author="agent",
            model="grok-4",
            note_id="from-agent",
        )
        system = self.store.create("s", author="system", note_id="from-system")

        edited = self.store.update(human.id, 1, author="human", body="human edit")
        self.assertEqual(edited.author, "human")
        self.assertEqual(edited.body, "human edit")

        by_system = self.store.update(
            human.id,
            edited.version,
            author="system",
            body="system edit",
        )
        self.assertEqual(by_system.author, "human")
        self.assertEqual(by_system.body, "system edit")

        agent_edit = self.store.update(
            agent.id,
            1,
            author="agent",
            body="agent edit",
        )
        self.assertEqual(agent_edit.author, "agent")
        self.assertEqual(agent_edit.model, "grok-4")
        self.assertEqual(agent_edit.body, "agent edit")

        self.store.update(system.id, 1, author="agent", body="agent on system")
        self.assertEqual(self.store.get(system.id).body, "agent on system")
        self.assertEqual(self.store.get(system.id).author, "system")

        self.store.update(agent.id, 2, author="human", body="human on agent")
        self.assertEqual(self.store.get(agent.id).body, "human on agent")
        self.assertEqual(self.store.get(agent.id).author, "agent")


class HeaderRoundTripTest(GrimoireTestCase):
    def test_header_round_trip(self) -> None:
        body = (
            "---\n"
            "not a header\n"
            '{"id": "nope", "version": 99}\n'
            "\n"
            "# Title\n"
            "\n"
            'line with quotes " and slash \\ and emoji ⚗\n'
            "carriage\r\n"
            "no trailing newline"
        )
        links = ('say "hi" \\ path', "note-b")
        derived = ("parent-1",)
        note = self.store.create(
            body,
            author="system",
            model="test-model",
            category="spec",
            kind="essay",
            links=links,
            derived_from=derived,
            note_id="custom-id-1",
        )
        disk = self.read_note_file("custom-id-1")
        self.assertTrue(disk.startswith(HEADER_BEGIN + "\n"))
        header_line = disk.split("\n", 2)[1]
        payload = json.loads(header_line)
        self.assertEqual(list(payload), list(HEADER_FIELDS))
        self.assertIs(type(payload["version"]), int)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["author"], "system")
        self.assertEqual(payload["links"], list(links))
        self.assertEqual(payload["derived_from"], list(derived))
        self.assertNotIn("body", payload)

        parsed = parse_note(disk)
        self.assertEqual(parsed, note)
        self.assertEqual(serialize_note(parsed), disk)
        self.assertEqual(parse_note(serialize_note(parsed)), parsed)
        self.assertEqual(parsed.body, body)
        self.assertEqual(self.store.get("custom-id-1"), note)

        updated = self.store.update(
            "custom-id-1",
            base_version=1,
            author="system",
            body=body + "\nmore\n",
            links=["z"],
        )
        disk_again = self.read_note_file("custom-id-1")
        reparsed = parse_note(disk_again)
        self.assertEqual(reparsed, updated)
        self.assertEqual(serialize_note(reparsed), disk_again)
        self.assertEqual(updated.links, ("z",))
        self.assertEqual(updated.derived_from, derived)
        self.assertEqual(updated.author, "system")
        self.assertEqual(updated.model, "test-model")
        self.assertEqual(updated.version, 2)
        self.assertEqual(updated.created, note.created)
        self.assertEqual(updated.to_dict()["body"], body + "\nmore\n")
        self.assertEqual(updated.to_dict()["version"], 2)

    def test_rejects_bad_header(self) -> None:
        self.store.create("ok", author="human", note_id="good-note")
        text = self.read_note_file("good-note")
        header, _, body = text.split("\n", 2)
        payload = json.loads(text.split("\n", 2)[1])
        payload["author"] = "wizard"
        broken = header + "\n" + json.dumps(payload) + "\n" + body
        with self.assertRaises(ValidationError):
            parse_note(broken)
        payload["author"] = "human"
        payload["version"] = True
        broken_version = header + "\n" + json.dumps(payload) + "\n" + body
        with self.assertRaises(ValidationError):
            parse_note(broken_version)
        self.path_for("good-note").write_text(
            text.replace('"id":"good-note"', '"id":"other-id"', 1),
            encoding="utf-8",
        )
        with self.assertRaises(ValidationError):
            self.store.get("good-note")

    def test_documented_shape_parses(self) -> None:
        document = (
            "---grimoire\n"
            '{"id":"6f1c0e2a-1b3d-4e5f-8a9b-0c1d2e3f4a5b","author":"human",'
            '"model":"","category":"lore","kind":"note",'
            '"created":"2026-12-10T07:12:00.000000Z","version":1,'
            '"links":["other-id"],"derived_from":[]}\n'
            "---\n"
            "# A title\n"
            "\n"
            "The spell goes here.\n"
        )
        note = parse_note(document)
        self.assertEqual(note.id, "6f1c0e2a-1b3d-4e5f-8a9b-0c1d2e3f4a5b")
        self.assertEqual(note.author, "human")
        self.assertEqual(note.version, 1)
        self.assertEqual(note.links, ("other-id",))
        self.assertEqual(note.derived_from, ())
        self.assertEqual(note.body, "# A title\n\nThe spell goes here.\n")
        self.assertEqual(serialize_note(note), document)


class AtomicAndThreadTest(GrimoireTestCase):
    def test_write_leaves_no_temp_file(self) -> None:
        note = self.store.create("kept", author="human", note_id="kept-note")
        names = sorted(path.name for path in (self.data / "grimoire").iterdir())
        self.assertEqual(names, ["kept-note.md"])
        mode = self.path_for(note.id).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_failed_replace_keeps_previous_note(self) -> None:
        note = self.store.create("v1", author="human", note_id="durable")
        before = self.path_for("durable").read_bytes()

        def boom(src: object, dst: object) -> None:
            raise OSError("disk full")

        with mock.patch("wizardos.core.grimoire.os.replace", boom):
            with self.assertRaises(OSError):
                self.store.update("durable", 1, author="human", body="v2")
        self.assertEqual(self.path_for("durable").read_bytes(), before)
        leftovers = [
            path.name
            for path in (self.data / "grimoire").iterdir()
            if path.name != "durable.md"
        ]
        self.assertEqual(leftovers, [])
        stored = self.store.get("durable")
        self.assertEqual(stored.body, "v1")
        self.assertEqual(stored.version, 1)
        self.assertEqual(note.body, "v1")

    def test_refuses_symlink(self) -> None:
        self.store.create("secret", author="human", note_id="real-note")
        alias = self.path_for("alias-note")
        alias.symlink_to("real-note.md")
        with self.assertRaises(ValidationError):
            self.store.get("alias-note")

    def test_concurrent_updates_one_winner(self) -> None:
        note = self.store.create("base", author="human", note_id="race-note")
        workers = 8
        barrier = threading.Barrier(workers)
        results: list[tuple[str, int]] = []
        results_lock = threading.Lock()

        def attempt() -> None:
            barrier.wait(timeout=5)
            try:
                updated = self.store.update(
                    note.id,
                    1,
                    author="human",
                    body="won",
                )
            except ConflictError as exc:
                with results_lock:
                    results.append(("conflict", exc.http_status))
            else:
                with results_lock:
                    results.append(("ok", updated.version))

        threads = [threading.Thread(target=attempt) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        wins = [item for item in results if item[0] == "ok"]
        conflicts = [item for item in results if item[0] == "conflict"]
        self.assertEqual(wins, [("ok", 2)])
        self.assertEqual(len(conflicts), workers - 1)
        self.assertTrue(all(status == 409 for _, status in conflicts))
        self.assertEqual(self.store.get(note.id).version, 2)
        self.assertEqual(self.store.get(note.id).body, "won")

    def test_concurrent_creates_and_distinct_notes(self) -> None:
        workers = 10
        barrier = threading.Barrier(workers)
        errors: list[BaseException] = []
        errors_lock = threading.Lock()

        def work(index: int) -> None:
            barrier.wait(timeout=5)
            try:
                if index % 2 == 0:
                    self.store.create(
                        f"body {index}",
                        author="agent",
                        model="m",
                        note_id=f"n{index}",
                    )
                else:
                    self.store.update(
                        "shared",
                        1,
                        author="human",
                        body=f"edit {index}",
                    )
            except ConflictError:
                return
            except BaseException as exc:
                with errors_lock:
                    errors.append(exc)

        self.store.create("shared", author="human", note_id="shared")
        threads = [
            threading.Thread(target=work, args=(index,)) for index in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        listed = self.store.list()
        self.assertEqual(
            {note.id for note in listed},
            {"shared", "n0", "n2", "n4", "n6", "n8"},
        )
        self.assertEqual(self.store.get("shared").version, 2)
        for note in listed:
            reparsed = parse_note(self.read_note_file(note.id))
            self.assertEqual(reparsed, note)


class HttpMappingTest(unittest.TestCase):
    def test_routes_and_unknown_exception(self) -> None:
        self.assertEqual(API_PREFIX, "/api/grimoire")
        status, payload = api_error(RuntimeError("boom"))
        self.assertEqual(status, 500)
        self.assertEqual(payload["status"], 500)
        self.assertEqual(payload["error"], "RuntimeError")
        self.assertNotIn("id", payload)

    def test_invalid_author_is_400(self) -> None:
        with TemporaryDirectory() as raw:
            store = Grimoire(raw)
            with self.assertRaises(ValidationError) as caught:
                store.create("x", author="Agent")
            self.assertEqual(exception_http_status(caught.exception), 400)
            with self.assertRaises(ValidationError):
                store.create("x", author="human", note_id="../escape")
            self.assertEqual(store.list(), [])


class DataDirTest(unittest.TestCase):
    def test_env_and_explicit_data_dir(self) -> None:
        with TemporaryDirectory() as raw:
            root = Path(raw)
            env_dir = root / "from-env"
            explicit = root / "explicit"
            with mock.patch.dict(os.environ, {"WOS_DATA": str(env_dir)}):
                from_env = Grimoire()
                from_explicit = Grimoire(explicit)
            self.assertEqual(from_env.data_dir, env_dir.resolve())
            self.assertEqual(from_env.root, env_dir.resolve() / "grimoire")
            self.assertFalse(env_dir.exists())
            self.assertEqual(from_explicit.data_dir, explicit.resolve())
            note = from_explicit.create("x", author="system", note_id="env-note")
            self.assertTrue((explicit / "grimoire" / f"{note.id}.md").is_file())
            self.assertFalse(env_dir.exists())

    def test_default_is_home_wos_data(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WOS_DATA", None)
            store = Grimoire()
        expected = (Path.home() / "wos" / "data").resolve()
        self.assertEqual(store.data_dir, expected)
        self.assertEqual(store.root, expected / "grimoire")

    def test_blank_env_matches_default(self) -> None:
        with mock.patch.dict(os.environ, {"WOS_DATA": "   "}):
            store = Grimoire()
        self.assertEqual(store.data_dir, (Path.home() / "wos" / "data").resolve())
        self.assertFalse(store.root.exists())


if __name__ == "__main__":
    unittest.main()
