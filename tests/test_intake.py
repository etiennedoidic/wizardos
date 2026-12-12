"""Intake session API: save, resume, conflict, finish, empty session."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from wizardos.core.grimoire import Grimoire, parse_note
from wizardos.core.intake import (
    API_PREFIX,
    KIND_ANSWER,
    KIND_FINISH,
    ROUTES,
    answer_note_id,
    register,
)


class _Config:
    """Stand-in for ``wizardos.core.server.ServerConfig`` (data_dir only)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir


class _Request:
    """Stand-in for the server Request the router passes to a handler."""

    def __init__(self, method, path, query, headers, body, params, config):
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.body = body
        self.params = params
        self.config = config

    def json(self):
        if not self.body:
            raise ValueError("Expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON") from exc


class _FakeRouter:
    """Minimal ``Router.add`` / lookup used by ``register(router)``.

    Patterns must sit under ``/api/``. ``{name}`` captures one segment.
    Same contract as ``wizardos.core.server.Router`` (PR #6) and the
    grimoire tests. This module is not a copy of the server.
    """

    _METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
    _PARAM = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, tuple, object]] = []
        self._keys: set[tuple[str, str]] = set()

    def add(self, method, pattern, handler):
        method = method.upper()
        if method not in self._METHODS:
            raise ValueError(f"unsupported method {method}")
        if not isinstance(pattern, str) or not (
            pattern.startswith("/api/") or pattern == "/api"
        ):
            raise ValueError(f"API patterns must be under /api/: {pattern!r}")
        if len(pattern) > 1:
            pattern = pattern.rstrip("/")
        key = (method, pattern)
        if key in self._keys:
            raise ValueError(f"route already registered: {method} {pattern}")
        compiled = []
        for piece in pattern.split("/"):
            if not piece:
                continue
            match = self._PARAM.fullmatch(piece)
            if match:
                compiled.append(("param", match.group(1)))
            elif "{" in piece or "}" in piece:
                raise ValueError(f"bad pattern: {pattern}")
            else:
                compiled.append(("lit", piece))
        self._keys.add(key)
        self.routes.append((method, pattern, tuple(compiled), handler))
        return handler

    def dispatch(self, method, path, *, query=None, body=b"", config=None):
        parts = [piece for piece in path.split("/") if piece]
        handler, params = self._lookup(method.upper(), parts)
        request = _Request(
            method.upper(),
            path,
            query if query is not None else {},
            {},
            body if body is not None else b"",
            params,
            config,
        )
        result = handler(request)
        if (
            isinstance(result, tuple)
            and len(result) == 2
            and type(result[0]) is int
        ):
            return result
        return 200, result

    def _lookup(self, method, parts):
        found = self._match(method, parts)
        if found is None and method == "HEAD":
            found = self._match("GET", parts)
        if found is not None:
            return found
        raise AssertionError(f"no route for {method} {parts}")

    def _match(self, method, parts):
        for route_method, _pattern, compiled, handler in self.routes:
            if route_method != method or len(compiled) != len(parts):
                continue
            params = {}
            matched = True
            for got, (kind, value) in zip(parts, compiled):
                if kind == "param":
                    params[value] = got
                elif got != value:
                    matched = False
                    break
            if matched:
                return handler, params
        return None


class IntakeApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.router = _FakeRouter()
        register(self.router)
        self.config = _Config(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def call(self, method, path, body=None):
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        return self.router.dispatch(method, path, body=raw, config=self.config)

    def store(self) -> Grimoire:
        return Grimoire(self.data)


class RegisterTest(IntakeApiTest):
    def test_register_mounts_routes(self) -> None:
        mounted = [
            (method, pattern)
            for method, pattern, _compiled, _handler in self.router.routes
        ]
        self.assertEqual(
            mounted,
            [(method, pattern) for method, pattern, _name in ROUTES],
        )
        self.assertTrue(all(pattern.startswith(API_PREFIX) for _method, pattern in mounted))
        with self.assertRaises(ValueError):
            register(self.router)


class SaveAndResumeTest(IntakeApiTest):
    def test_save_records_session_and_qid_on_a_human_note(self) -> None:
        status, saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-name",
            {"body": "Ada Lovelace", "author": "agent", "kind": "note"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["session"], "sess-1")
        self.assertEqual(saved["qid"], "q-name")
        self.assertEqual(saved["id"], answer_note_id("sess-1", "q-name"))
        self.assertEqual(saved["author"], "human")
        self.assertEqual(saved["kind"], KIND_ANSWER)
        self.assertEqual(saved["category"], "sess-1")
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["body"], "Ada Lovelace")
        self.assertTrue(saved["created"].endswith("Z"))

        stored = self.store().get(saved["id"])
        self.assertEqual(stored.author, "human")
        self.assertEqual(stored.kind, "intake")
        self.assertEqual(stored.category, "sess-1")
        self.assertEqual(stored.version, 1)
        self.assertEqual(stored.links, ())
        meta_line = stored.body.split("\n", 2)[1]
        self.assertEqual(
            json.loads(meta_line),
            {"qid": "q-name", "session": "sess-1"},
        )
        self.assertTrue(stored.body.endswith("Ada Lovelace"))
        path = self.data / "grimoire" / f"{stored.id}.md"
        self.assertEqual(parse_note(path.read_text(encoding="utf-8")), stored)
        names = sorted(item.name for item in (self.data / "grimoire").iterdir())
        self.assertEqual(names, [f"{stored.id}.md"])

    def test_resume_returns_saved_answers_and_progress(self) -> None:
        first = self.call(
            "PUT",
            "/api/intake/phone-7/q-one",
            {"body": "yes"},
        )[1]
        second = self.call(
            "PUT",
            "/api/intake/phone-7/q-two",
            {"body": "no"},
        )[1]
        status, view = self.call("GET", "/api/intake/phone-7")
        self.assertEqual(status, 200)
        self.assertEqual(view["session"], "phone-7")
        by_qid = {item["qid"]: item for item in view["answers"]}
        self.assertEqual(set(by_qid), {"q-one", "q-two"})
        self.assertEqual(by_qid["q-one"]["body"], "yes")
        self.assertEqual(by_qid["q-one"]["version"], 1)
        self.assertEqual(by_qid["q-one"]["id"], first["id"])
        self.assertEqual(by_qid["q-two"]["body"], "no")
        self.assertEqual(by_qid["q-two"]["author"], "human")
        self.assertEqual(by_qid["q-two"]["kind"], "intake")
        self.assertEqual(
            view["progress"],
            {
                "answered": 2,
                "qids": [item["qid"] for item in view["answers"]],
                "finished": False,
                "finish_id": None,
            },
        )
        self.assertEqual(
            [item["id"] for item in view["answers"]],
            [first["id"], second["id"]],
        )

    def test_update_with_base_version_resumes_the_new_answer(self) -> None:
        saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "first"},
        )[1]
        self.call(
            "PUT",
            "/api/intake/sess-1/q-two",
            {"body": "other"},
        )
        status, updated = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "second", "base_version": saved["version"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["body"], "second")
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(updated["author"], "human")
        self.assertEqual(updated["created"], saved["created"])

        status, view = self.call("GET", "/api/intake/sess-1")
        self.assertEqual(status, 200)
        by_qid = {item["qid"]: item for item in view["answers"]}
        self.assertEqual(by_qid["q-one"]["body"], "second")
        self.assertEqual(by_qid["q-one"]["version"], 2)
        self.assertEqual(by_qid["q-two"]["body"], "other")
        self.assertEqual(by_qid["q-two"]["version"], 1)
        stored = self.store().get(saved["id"])
        self.assertEqual(stored.version, 2)
        self.assertEqual(stored.author, "human")
        self.assertIn("second", stored.body)
        self.assertNotIn("first", stored.body)

    def test_answer_text_round_trips(self) -> None:
        tricky = "---intake\n{\"qid\": \"nope\"}\n---\ncafé\r\n"
        status, saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-1",
            {"body": tricky},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["body"], tricky)
        status, view = self.call("GET", "/api/intake/sess-1")
        self.assertEqual(status, 200)
        self.assertEqual(view["answers"][0]["body"], tricky)
        status, cleared = self.call(
            "PUT",
            "/api/intake/sess-1/q-1",
            {"body": "", "base_version": saved["version"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(cleared["body"], "")
        self.assertEqual(cleared["version"], 2)
        self.assertEqual(
            self.call("GET", "/api/intake/sess-1")[1]["answers"][0]["body"],
            "",
        )

    def test_put_on_finish_segment_saves_an_answer(self) -> None:
        status, saved = self.call(
            "PUT",
            "/api/intake/sess-1/finish",
            {"body": "not the summary"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["qid"], "finish")
        self.assertEqual(saved["kind"], "intake")
        self.assertEqual(saved["id"], "intake.sess-1.finish")


class ConflictTest(IntakeApiTest):
    def test_stale_base_version_is_409_and_does_not_write(self) -> None:
        saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "version-one"},
        )[1]
        updated = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "version-two", "base_version": 1},
        )[1]
        self.assertEqual(updated["version"], 2)

        status, conflict = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "stale-write", "base_version": 1},
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "ConflictError")
        self.assertEqual(conflict["status"], 409)
        self.assertEqual(conflict["id"], saved["id"])
        self.assertEqual(conflict["base_version"], 1)
        self.assertEqual(conflict["version"], 2)

        stored = self.store().get(saved["id"])
        self.assertEqual(stored.version, 2)
        self.assertIn("version-two", stored.body)
        self.assertNotIn("stale-write", stored.body)
        status, view = self.call("GET", "/api/intake/sess-1")
        self.assertEqual(status, 200)
        self.assertEqual(view["answers"][0]["body"], "version-two")
        self.assertEqual(view["answers"][0]["version"], 2)

    def test_missing_base_version_does_not_overwrite(self) -> None:
        saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "kept"},
        )[1]
        status, error = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "no version"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"], "ValidationError")
        stored = self.store().get(saved["id"])
        self.assertEqual(stored.version, 1)
        self.assertIn("kept", stored.body)
        self.assertNotIn("no version", stored.body)

    def test_base_version_on_a_missing_answer_is_409(self) -> None:
        status, conflict = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "too soon", "base_version": 1},
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "ConflictError")
        self.assertEqual(conflict["base_version"], 1)
        self.assertFalse((self.data / "grimoire").exists())

    def test_bad_save_is_400(self) -> None:
        status, error = self.call("PUT", "/api/intake/sess-1/q-one", {"answer": "x"})
        self.assertEqual(status, 400)
        self.assertEqual(error["error"], "ValidationError")

        status, error = self.call(
            "PUT",
            "/api/intake/sess-1/q-one",
            {"body": "x", "base_version": True},
        )
        self.assertEqual(status, 400)
        self.assertEqual(error["error"], "ValidationError")

        status, error = self.call("PUT", "/api/intake/sess-1/q-one", ["nope"])
        self.assertEqual(status, 400)

        status, error = self.call("PUT", "/api/intake/-sess/q-one", {"body": "x"})
        self.assertEqual(status, 400)
        self.assertIn("session", error["message"])

        status, error = self.call("GET", "/api/intake/has space")
        self.assertEqual(status, 400)
        status, error = self.call("PUT", "/api/intake/sess-1/q space", {"body": "x"})
        self.assertEqual(status, 400)
        self.assertIn("qid", error["message"])
        self.assertFalse((self.data / "grimoire").exists())

        long = "a" * 60
        status, saved = self.call(
            "PUT",
            f"/api/intake/{long}/{long}",
            {"body": "boundary"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(saved["id"]), 128)
        too = "b" * 61
        status, error = self.call("PUT", f"/api/intake/{too}/q", {"body": "x"})
        self.assertEqual(status, 400)


class FinishTest(IntakeApiTest):
    def test_finish_links_every_answer_note(self) -> None:
        self.call("PUT", "/api/intake/sess-1/q-one", {"body": "yes"})
        self.call("PUT", "/api/intake/sess-1/q-two", {"body": "no"})
        self.call("PUT", "/api/intake/other-sess/q-one", {"body": "elsewhere"})
        before = self.call("GET", "/api/intake/sess-1")[1]
        answer_ids = [item["id"] for item in before["answers"]]
        self.assertEqual(answer_ids, ["intake.sess-1.q-one", "intake.sess-1.q-two"])

        with mock.patch("wizardos.core.intake._utc_date", return_value="2026-12-10"):
            status, note = self.call("POST", "/api/intake/sess-1/finish")
        self.assertEqual(status, 200)
        self.assertEqual(note["id"], "intake-2026-12-10")
        self.assertEqual(note["author"], "human")
        self.assertEqual(note["kind"], KIND_FINISH)
        self.assertEqual(note["category"], "sess-1")
        self.assertEqual(note["version"], 1)
        self.assertEqual(note["links"], answer_ids)
        self.assertTrue(note["body"].startswith("# intake-2026-12-10\n"))
        self.assertIn("sess-1", note["body"])
        self.assertNotIn("intake.other-sess.q-one", note["links"])

        stored = self.store().get("intake-2026-12-10")
        self.assertEqual(stored.author, "human")
        self.assertEqual(stored.links, tuple(answer_ids))
        path = self.data / "grimoire" / "intake-2026-12-10.md"
        self.assertEqual(parse_note(path.read_text(encoding="utf-8")), stored)
        for answer_id in answer_ids:
            answer = self.store().get(answer_id)
            self.assertEqual(answer.kind, "intake")
            self.assertEqual(answer.author, "human")

        status, view = self.call("GET", "/api/intake/sess-1")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in view["answers"]], answer_ids)
        self.assertEqual(view["answers"][0]["body"], "yes")
        self.assertEqual(
            view["progress"],
            {
                "answered": 2,
                "qids": ["q-one", "q-two"],
                "finished": True,
                "finish_id": "intake-2026-12-10",
            },
        )
        other = self.call("GET", "/api/intake/other-sess")[1]
        self.assertEqual(other["progress"]["finished"], False)
        self.assertEqual(other["answers"][0]["body"], "elsewhere")

    def test_second_finish_is_409_and_keeps_links(self) -> None:
        self.call("PUT", "/api/intake/sess-1/q-one", {"body": "yes"})
        with mock.patch("wizardos.core.intake._utc_date", return_value="2026-12-10"):
            first = self.call("POST", "/api/intake/sess-1/finish")[1]
            status, conflict = self.call("POST", "/api/intake/sess-1/finish")
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "ConflictError")
        self.assertEqual(conflict["id"], first["id"])
        self.assertEqual(self.store().get(first["id"]).links, ("intake.sess-1.q-one",))

    def test_finish_empty_session_has_no_answer_links(self) -> None:
        with mock.patch("wizardos.core.intake._utc_date", return_value="2026-12-10"):
            status, note = self.call("POST", "/api/intake/empty-1/finish")
        self.assertEqual(status, 200)
        self.assertEqual(note["id"], "intake-2026-12-10")
        self.assertEqual(note["author"], "human")
        self.assertEqual(note["links"], [])
        self.assertTrue(note["body"].startswith("# intake-2026-12-10\n"))
        status, view = self.call("GET", "/api/intake/empty-1")
        self.assertEqual(status, 200)
        self.assertEqual(view["answers"], [])
        self.assertEqual(view["progress"]["answered"], 0)
        self.assertEqual(view["progress"]["finished"], True)
        self.assertEqual(view["progress"]["finish_id"], "intake-2026-12-10")

    def test_same_day_other_session_conflicts_on_the_date_id(self) -> None:
        with mock.patch("wizardos.core.intake._utc_date", return_value="2026-12-10"):
            first = self.call("POST", "/api/intake/sess-1/finish")[1]
            status, conflict = self.call("POST", "/api/intake/sess-2/finish")
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "ConflictError")
        self.assertEqual(self.store().get(first["id"]).category, "sess-1")
        other = self.call("GET", "/api/intake/sess-2")[1]
        self.assertEqual(other["progress"]["finished"], False)


class EmptySessionTest(IntakeApiTest):
    def test_empty_and_unknown_session(self) -> None:
        status, view = self.call("GET", "/api/intake/brand-new")
        self.assertEqual(status, 200)
        self.assertEqual(view["session"], "brand-new")
        self.assertEqual(view["answers"], [])
        self.assertEqual(
            view["progress"],
            {
                "answered": 0,
                "qids": [],
                "finished": False,
                "finish_id": None,
            },
        )
        status, unknown = self.call("GET", "/api/intake/also-unknown")
        self.assertEqual(status, 200)
        self.assertEqual(unknown["answers"], [])
        self.assertEqual(unknown["progress"]["answered"], 0)
        self.assertFalse(unknown["progress"]["finished"])
        self.assertFalse((self.data / "grimoire").exists())

        self.call("PUT", "/api/intake/brand-new/q-one", {"body": "only here"})
        status, unknown = self.call("GET", "/api/intake/also-unknown")
        self.assertEqual(status, 200)
        self.assertEqual(unknown["answers"], [])
        self.assertEqual(unknown["progress"]["finished"], False)
        known = self.call("GET", "/api/intake/brand-new")[1]
        self.assertEqual(known["answers"][0]["body"], "only here")


class IntakeSearchTest(IntakeApiTest):
    def test_saved_answer_is_findable_via_search(self) -> None:
        """An intake write updates the grimoire index, not only the markdown file."""

        store = self.store()
        self.assertEqual(store.search(), [])
        self.assertFalse((self.data / "grimoire").exists())

        status, saved = self.call(
            "PUT",
            "/api/intake/sess-1/q-name",
            {"body": "zephyrintake"},
        )
        self.assertEqual(status, 200)
        self.assertEqual([note.id for note in store.search("zephyrintake")], [saved["id"]])
        self.assertEqual(store.get(saved["id"]).kind, "intake")

        status, updated = self.call(
            "PUT",
            "/api/intake/sess-1/q-name",
            {"base_version": saved["version"], "body": "quillintake"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(store.search("zephyrintake"), [])
        found = store.search("quillintake")
        self.assertEqual([note.id for note in found], [saved["id"]])
        self.assertEqual(found[0].version, 2)
        self.assertEqual(found[0].author, "human")
        self.assertEqual(found[0].category, "sess-1")


if __name__ == "__main__":
    unittest.main()
