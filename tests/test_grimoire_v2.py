"""Author-first Grimoire, signed filing, Scarab proposals, and the batch hook."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from core.devserver import build_router
from core.grimoire_store import CATEGORIES, GrimoireStore, derive_title, slugify
from core.scarab_store import ScarabStore

try:
    from tests.test_plan_export import _encode
except ImportError:  # discover -s tests puts tests/ on sys.path
    from test_plan_export import _encode


class _Config:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.store = None


class _Request:
    def __init__(self, method, path, query, body, params, config) -> None:
        self.method = method
        self.path = path
        self.query = query
        self.headers = {}
        self.body = body
        self.params = params
        self.config = config

    def json(self):
        if not self.body:
            raise ValueError("Expected a JSON body")
        return json.loads(self.body.decode("utf-8"))


def _invoke(router, method: str, target: str, config, body=None):
    parsed = urlsplit(target)
    parts = [unquote(piece) for piece in parsed.path.split("/") if piece]
    handler, params = router.lookup(method, parts)
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    request = _Request(method, parsed.path, parse_qs(parsed.query, keep_blank_values=True), raw, params, config)
    status, content_type, payload, _headers = _encode(handler(request))
    decoded = json.loads(payload.decode("utf-8")) if payload else None
    return status, content_type, decoded


class GrimoireStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-grimoire-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        previous_user = os.environ.get("WOS_GRIMOIRE_USER")
        previous_ai = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        self.addCleanup(self._restore, previous_user, previous_ai)

    def _restore(self, previous_user: str | None, previous_ai: str | None) -> None:
        if previous_user is None:
            os.environ.pop("WOS_GRIMOIRE_USER", None)
        else:
            os.environ["WOS_GRIMOIRE_USER"] = previous_user
        if previous_ai is None:
            os.environ.pop("WOS_AI", None)
        else:
            os.environ["WOS_AI"] = previous_ai

    def test_layout_default_user_and_ranked_categories(self) -> None:
        store = GrimoireStore.open(self.dir)
        root = self.dir / "grimoire"
        for relative in (
            "etienne/inbox",
            "etienne/projects",
            "etienne/pensieve/decisions",
            "etienne/budget",
            "etienne/prompts",
            "formatted",
            "agent/scarab/prompts",
            "agent/pensieve/prompts",
            ".profile",
            ".agent-profile",
            ".requirements",
        ):
            self.assertTrue((root / relative).is_dir(), relative)
        for category in CATEGORIES:
            self.assertTrue((root / "agent" / category).is_dir(), category)
        config = json.loads((root / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["user"], "etienne")
        self.assertEqual(config["categories"], list(CATEGORIES))
        profile = store.read_agent_profile()
        self.assertEqual(profile["cost_cap"], 0)
        self.assertEqual(profile["batch_size"], 20)
        self.assertEqual(profile["batch_schedule"], "manual")
        self.assertTrue((root / ".agent-profile" / "scarab-batch.md").is_file())

    def test_configurable_user_and_real_titles(self) -> None:
        os.environ["WOS_GRIMOIRE_USER"] = "mira"
        store = GrimoireStore.open(self.dir)
        self.assertEqual(store.user, "mira")
        self.assertTrue((self.dir / "grimoire" / "mira" / "inbox").is_dir())
        note = store.write_inbox("2026-12-19T09:00:00Z\n# Water the synthetic fern\nBring the can.")
        self.assertEqual(note["title"], "Water the synthetic fern")
        self.assertEqual(note["path"], "mira/inbox/water-the-synthetic-fern.md")
        self.assertNotIn("2026-12-19", Path(note["path"]).name)
        self.assertTrue(note["created"])
        again = store.write_inbox("Water the synthetic fern\nSecond copy.")
        self.assertEqual(again["path"], "mira/inbox/water-the-synthetic-fern-2.md")
        self.assertEqual(derive_title("Hello there"), "Hello there")
        self.assertEqual(slugify("Hello There!"), "hello-there")

    def test_migration_is_idempotent_and_keeps_versions(self) -> None:
        root = self.dir / "grimoire"
        root.mkdir(parents=True)
        old = root / "20261219-090000.md"
        old.write_text(
            "---grimoire\n"
            + json.dumps(
                {
                    "id": "old-fern",
                    "title": "Old fern note",
                    "version": 2,
                    "created": "2026-06-01T00:00:00Z",
                    "by": "human",
                }
            )
            + "\n---\nKeep the synthetic fern watered.\n",
            encoding="utf-8",
        )
        history = root / ".history" / "old-fern"
        history.mkdir(parents=True)
        (history / "1.md").write_text("version one body\n", encoding="utf-8")
        store = GrimoireStore.open(self.dir)
        note = store.get("old-fern")
        self.assertEqual(note["title"], "Old fern note")
        self.assertEqual(note["version"], 2)
        self.assertEqual(note["created"], "2026-06-01T00:00:00Z")
        self.assertIn("synthetic fern", note["content"])
        self.assertFalse(old.exists())
        self.assertTrue((root / ".history" / "old-fern" / "1.md").is_file())
        first = json.loads((root / ".migration.json").read_text(encoding="utf-8"))
        self.assertTrue(first["done"])
        again = store.migrate()
        self.assertFalse(again["migrated"])
        self.assertEqual(store.get("old-fern")["path"], note["path"])


class GrimoireApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-grimoire-api-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.config = _Config(self.dir)
        self.router = build_router()
        previous = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        self.addCleanup(self._restore_ai, previous)
        self.addCleanup(self._drop_stub)

    def _restore_ai(self, previous: str | None) -> None:
        if previous is None:
            os.environ.pop("WOS_AI", None)
        else:
            os.environ["WOS_AI"] = previous

    def _drop_stub(self) -> None:
        sys.modules.pop("core.scarab", None)

    def test_tree_and_note_routes(self) -> None:
        store = GrimoireStore.open(self.dir)
        created = store.write_inbox("Sketch the demo mural.", note_id="dump-mural")
        status, _type, tree = _invoke(self.router, "GET", "/api/grimoire/tree", self.config)
        self.assertEqual(status, 200, tree)
        self.assertEqual(tree["user"], "etienne")
        self.assertEqual(tree["categories"], list(CATEGORIES))
        self.assertIn("etienne/inbox", tree["directories"])
        found = next(note for note in tree["notes"] if note["id"] == "dump-mural")
        self.assertEqual(found["title"], "Sketch the demo mural.")
        self.assertEqual(found["path"], created["path"])
        self.assertEqual(found["folder"], "etienne/inbox")
        status, _type, note = _invoke(self.router, "GET", "/api/grimoire/notes/dump-mural", self.config)
        self.assertEqual(status, 200, note)
        self.assertEqual(note["content"], "Sketch the demo mural.")
        self.assertTrue(note["versions"])
        status, _type, missing = _invoke(self.router, "GET", "/api/grimoire/notes/missing", self.config)
        self.assertEqual(status, 404, missing)

    def test_run_fallback_files_signs_and_undoes(self) -> None:
        store = GrimoireStore.open(self.dir)
        store.write_inbox("Practice the bass line tonight.", note_id="dump-bass")
        status, _type, ran = _invoke(self.router, "POST", "/api/scarab/run", self.config, {})
        self.assertEqual(status, 200, ran)
        self.assertEqual(ran["mode"], "fallback")
        note = store.get("dump-bass")
        self.assertEqual(note["title"], "Practice the bass line tonight.")
        self.assertTrue(note["path"].startswith("agent/Music/"))
        self.assertEqual(note["scarab_note"]["by"], "llm_written")
        action_id = note["scarab_note"]["action_id"]
        status, _type, listed = _invoke(self.router, "GET", "/api/llm_actions", self.config)
        self.assertEqual(status, 200, listed)
        action = next(item for item in listed["actions"] if str(item["id"]) == str(action_id))
        self.assertEqual(action["kind"], "grimoire_filing")
        self.assertIn("before", action)
        self.assertIn("after", action)
        status, _type, undone = _invoke(
            self.router, "POST", f"/api/llm_actions/{action_id}/undo", self.config, {}
        )
        self.assertEqual(status, 200, undone)
        restored = store.get("dump-bass")
        self.assertTrue(restored["path"].startswith("etienne/inbox/"))
        self.assertIsNone(restored["scarab_note"])
        status, _type, again = _invoke(
            self.router, "POST", f"/api/llm_actions/{action_id}/undo", self.config, {}
        )
        self.assertEqual(status, 200, again)
        self.assertTrue(store.get("dump-bass")["path"].startswith("etienne/inbox/"))

    def test_split_undo_removes_children(self) -> None:
        store = GrimoireStore.open(self.dir)
        store.write_inbox(
            "Music session\n\n## Tune the bass\nCheck the synthetic tuner.\n\n## Practice the song\nPlay the bass line twice.\n",
            note_id="dump-split",
        )
        status, _type, ran = _invoke(self.router, "POST", "/api/scarab/run", self.config, {})
        self.assertEqual(status, 200, ran)
        children = [note for note in store.list_notes() if note.get("metadata", {}).get("split_from") == "dump-split" or note["id"].startswith("dump-split-part-")]
        # list_notes public view keeps split_from in metadata
        children = [
            note
            for note in store.list_notes()
            if (note.get("split_from") == "dump-split") or str(note["id"]).startswith("dump-split-part-")
        ]
        self.assertGreaterEqual(len(children), 2)
        split_action = next(
            item
            for item in ran["processed"]
            if item["note_id"] == "dump-split"
        )["split"]
        action_id = split_action["action_id"]
        status, _type, undone = _invoke(
            self.router, "POST", f"/api/llm_actions/{action_id}/undo", self.config, {}
        )
        self.assertEqual(status, 200, undone)
        remaining = [note["id"] for note in store.list_notes() if str(note["id"]).startswith("dump-split-part-")]
        self.assertEqual(remaining, [])
        self.assertEqual(store.get("dump-split")["id"], "dump-split")

    def test_sensitive_note_is_quiet_and_delete_is_a_proposal(self) -> None:
        store = GrimoireStore.open(self.dir)
        store.write_inbox("private: clinic visit for the synthetic case.", note_id="dump-private")
        store.write_inbox("Please delete this scratch note.", note_id="dump-delete")
        status, _type, ran = _invoke(self.router, "POST", "/api/scarab/run", self.config, {})
        self.assertEqual(status, 200, ran)
        private = store.get("dump-private")
        self.assertTrue(private["path"].startswith("etienne/pensieve/decisions/"))
        self.assertTrue(private["quiet"])
        self.assertFalse(private["notified"])
        status, _type, proposals = _invoke(self.router, "GET", "/api/scarab/proposals", self.config)
        kinds = {item["kind"] for item in proposals["proposals"]}
        self.assertNotIn("sensitive", kinds)
        self.assertTrue(all(item["source_note_id"] != "dump-private" for item in proposals["proposals"]))
        delete = next(item for item in proposals["proposals"] if item["kind"] == "delete")
        self.assertEqual(delete["status"], "pending")
        self.assertEqual(store.get("dump-delete")["id"], "dump-delete")
        status, _type, accepted = _invoke(
            self.router, "POST", f"/api/scarab/proposals/{delete['id']}/accept", self.config, {}
        )
        self.assertEqual(status, 200, accepted)
        with self.assertRaises(Exception):
            store.get("dump-delete")

    def test_todo_and_schedule_accept_and_dismiss(self) -> None:
        store = GrimoireStore.open(self.dir)
        store.write_inbox("TODO: water the synthetic fern.", note_id="dump-todo")
        store.write_inbox("Schedule the dentist on 2026-07-04.", note_id="dump-date")
        store.write_inbox("TODO: ignore this later.", note_id="dump-dismiss")
        status, _type, ran = _invoke(self.router, "POST", "/api/scarab/run", self.config, {})
        self.assertEqual(status, 200, ran)
        status, _type, listed = _invoke(self.router, "GET", "/api/scarab/proposals", self.config)
        todo = next(item for item in listed["proposals"] if item["source_note_id"] == "dump-todo")
        schedule = next(item for item in listed["proposals"] if item["source_note_id"] == "dump-date")
        dismiss = next(item for item in listed["proposals"] if item["source_note_id"] == "dump-dismiss")
        self.assertEqual(todo["kind"], "todo")
        self.assertEqual(schedule["kind"], "schedule")
        status, _type, accepted = _invoke(
            self.router, "POST", f"/api/scarab/proposals/{todo['id']}/accept", self.config, {}
        )
        self.assertEqual(status, 200, accepted)
        self.assertEqual(accepted["result"]["task"]["title"], "TODO: water the synthetic fern.")
        self.assertEqual(accepted["result"]["task"]["source_note"], "dump-todo")
        status, _type, scheduled = _invoke(
            self.router, "POST", f"/api/scarab/proposals/{schedule['id']}/accept", self.config, {}
        )
        self.assertEqual(status, 200, scheduled)
        self.assertEqual(scheduled["result"]["commitment"]["date"], "2026-07-04")
        status, _type, dismissed = _invoke(
            self.router, "POST", f"/api/scarab/proposals/{dismiss['id']}/dismiss", self.config, {}
        )
        self.assertEqual(status, 200, dismissed)
        self.assertEqual(dismissed["proposal"]["status"], "dismissed")
        status, _type, intake = _invoke(self.router, "GET", "/api/intake/scarab", self.config)
        self.assertEqual(status, 200, intake)
        self.assertTrue(any(task["source_note"] == "dump-todo" for task in intake["tasks"]))
        self.assertTrue(any(item.get("date") == "2026-07-04" for item in intake.get("commitments") or []))

    def test_thread_find_and_refile(self) -> None:
        store = GrimoireStore.open(self.dir)
        store.write_inbox("Paint the demo door blue.", note_id="dump-door")
        status, _type, found = _invoke(
            self.router, "POST", "/api/scarab/thread", self.config, {"text": "find demo door"}
        )
        self.assertEqual(status, 200, found)
        self.assertTrue(found["response"]["matches"])
        status, _type, moved = _invoke(
            self.router,
            "POST",
            "/api/scarab/thread",
            self.config,
            {"text": "refile dump-door to Artwork"},
        )
        self.assertEqual(status, 200, moved)
        self.assertTrue(store.get("dump-door")["path"].startswith("agent/Artwork/"))
        status, _type, thread = _invoke(self.router, "GET", "/api/scarab/thread", self.config)
        self.assertEqual(status, 200, thread)
        self.assertGreaterEqual(len(thread["messages"]), 4)
        status, _type, delete_ask = _invoke(
            self.router,
            "POST",
            "/api/scarab/thread",
            self.config,
            {"text": "move dump-door to delete"},
        )
        self.assertEqual(status, 200, delete_ask)
        self.assertEqual(delete_ask["response"]["proposal"]["kind"], "delete")
        self.assertEqual(store.get("dump-door")["id"], "dump-door")

    def test_run_batch_hook_is_used_when_present(self) -> None:
        calls = []

        def run_batch(store, config):
            calls.append({"user": store.user, "config": config, "ai": os.environ.get("WOS_AI")})
            return {"mode": "scarab", "hooked": True}

        module = types.ModuleType("core.scarab")
        module.run_batch = run_batch
        sys.modules["core.scarab"] = module
        status, _type, ran = _invoke(self.router, "POST", "/api/scarab/run", self.config, {})
        self.assertEqual(status, 200, ran)
        self.assertTrue(ran["hooked"])
        self.assertEqual(calls[0]["user"], "etienne")
        self.assertEqual(calls[0]["config"]["batch_size"], 20)
        self.assertEqual(calls[0]["ai"], "off")

    def test_routes_are_registered_once(self) -> None:
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        for route in (
            ("GET", "/api/grimoire/tree"),
            ("GET", "/api/grimoire/notes/{id}"),
            ("GET", "/api/scarab/proposals"),
            ("POST", "/api/scarab/proposals/{id}/accept"),
            ("POST", "/api/scarab/proposals/{id}/dismiss"),
            ("GET", "/api/scarab/thread"),
            ("POST", "/api/scarab/thread"),
            ("POST", "/api/scarab/run"),
        ):
            self.assertEqual(mounted.count(route), 1, route)


if __name__ == "__main__":
    unittest.main()
