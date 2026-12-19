"""Scarab filing: mocked Claude, heuristics, cost cap, undo. No network."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from core.agent_store import PlanStore
from core.devdb import DevDB
from core.provenance import register as register_provenance
from core.scarab import (
    BUILTIN_PROMPT,
    DEFAULT_MODEL,
    TOOL_NAMES,
    handle_thread_message,
    load_api_key,
    load_prompts,
    model_name,
    run_batch,
    undo_llm_action,
)
from tests.test_grimoire import _Config, _FakeRouter

SECRET = "sk-ant-scarab-test-key-91aa"
FILE_SECRET = "sk-ant-scarab-file-key-22bb"
ENV_SECRET = "sk-ant-scarab-env-key-33cc"


class _Response:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, _limit: int = -1) -> bytes:
        if _limit is not None and _limit >= 0:
            return self._payload[:_limit]
        return self._payload

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _http_error(url: str, status: int, payload: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, status, "error", Message(), io.BytesIO(payload))


def _tool_use(name: str, payload: dict, call_id: str) -> dict:
    return {
        "id": "msg_tool",
        "type": "message",
        "role": "assistant",
        "model": DEFAULT_MODEL,
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": call_id, "name": name, "input": payload}],
        "usage": {"input_tokens": 20, "output_tokens": 10},
    }


def _end_turn(text: str = "Filed.") -> dict:
    return {
        "id": "msg_end",
        "type": "message",
        "role": "assistant",
        "model": DEFAULT_MODEL,
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 12, "output_tokens": 4},
    }


class ScarabTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data = self.root / "data"
        self.home = self.root / "home"
        self.data.mkdir()
        self.home.mkdir()
        self.grimoire = self.data / "grimoire"
        (self.grimoire / "inbox").mkdir(parents=True)
        self._home = mock.patch("pathlib.Path.home", return_value=self.home)
        self._home.start()
        self._env = mock.patch.dict(
            os.environ,
            {
                "WOS_AI": "off",
                "ANTHROPIC_API_KEY": "",
                "ANTHROPIC_MODEL": "",
                "SCARAB_MODEL": "",
                "WOS_DATA_DIR": str(self.data),
            },
            clear=False,
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
        self._home.stop()
        self._tmp.cleanup()

    def write_inbox(self, note_id: str, text: str) -> Path:
        path = self.grimoire / "inbox" / f"{note_id}.md"
        path.write_text(text, encoding="utf-8")
        return path

    def write_key_file(self, text: str) -> Path:
        path = self.home / ".config" / "wizardos" / "anthropic_key"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def store(self) -> DevDB:
        return DevDB.open(self.data)

    def filed_paths(self) -> list[str]:
        found = []
        for path in self.grimoire.rglob("*.md"):
            relative = path.relative_to(self.grimoire).as_posix()
            if relative.startswith("inbox/") or "/prompts/" in relative:
                continue
            found.append(relative)
        return sorted(found)

    def test_key_file_is_preferred_over_env(self) -> None:
        self.write_key_file(f"  {FILE_SECRET}  \n")
        os.environ["ANTHROPIC_API_KEY"] = ENV_SECRET
        self.assertEqual(load_api_key(), FILE_SECRET)

    def test_env_key_is_used_when_file_is_missing(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = f"  {ENV_SECRET}  "
        self.assertEqual(load_api_key(), ENV_SECRET)

    def test_empty_key_file_falls_back_to_env(self) -> None:
        self.write_key_file("   \n")
        os.environ["ANTHROPIC_API_KEY"] = ENV_SECRET
        self.assertEqual(load_api_key(), ENV_SECRET)

    def test_default_model_is_haiku(self) -> None:
        self.assertEqual(DEFAULT_MODEL, "claude-haiku-4-5")
        self.assertEqual(model_name(), "claude-haiku-4-5")
        os.environ["SCARAB_MODEL"] = "claude-haiku-custom"
        self.assertEqual(model_name(), "claude-haiku-custom")
        self.assertEqual(model_name({"model": "from-config"}), "from-config")

    def test_wos_ai_off_files_with_heuristics(self) -> None:
        self.write_inbox(
            "multi",
            "Hyphi: A birch-cased sampler that captures room tone.\n\n"
            "App ideas: A rehearsal checklist that resets every Monday.",
        )
        self.write_inbox("todo", "Todo this week\n- mend the gate\n- stack firewood")
        self.write_inbox("star-a", "North star: keep the workshop quiet enough to hear the latch.")
        self.write_inbox("star-b", "North star reminder: the workshop stays quiet after dusk.")
        self.write_inbox("secret", "Private decision: therapist notes and the hospital diagnosis stay here.")
        called = {"n": 0}

        def boom(*_args, **_kwargs):
            called["n"] += 1
            raise AssertionError("network should not be used")

        with mock.patch("urllib.request.urlopen", side_effect=boom):
            summary = run_batch(self.store())
        self.assertEqual(called["n"], 0)
        self.assertEqual(summary["source"], "heuristic")
        self.assertGreaterEqual(summary["processed"], 5)
        paths = self.filed_paths()
        self.assertTrue(any(path.startswith("etienne/projects/hyphi/") for path in paths), paths)
        self.assertTrue(any(path.startswith("etienne/pensieve/decisions/") for path in paths), paths)
        sensitive = [item for item in summary["filed"] if item.get("sensitive")]
        self.assertTrue(sensitive)
        self.assertTrue(all(item.get("notify") is False for item in sensitive))
        kinds = {item["kind"] for item in summary["proposals"]}
        self.assertIn("task_wizard", kinds)
        linked = False
        for path in paths:
            text = (self.grimoire / path).read_text(encoding="utf-8")
            self.assertIn('scarab_note: {"by": "llm_written"}', text)
            if "star-a" in text and "star-b" in path or '"links"' in text:
                linked = True
        star_notes = [item for item in summary["filed"] if "star-" in str(item.get("id"))]
        if len(star_notes) >= 2:
            self.assertTrue(any(item.get("links") for item in star_notes) or linked)
        filed_ids = {item.get("id") for item in summary["filed"]}
        self.assertTrue({"multi-1", "multi-2"} <= filed_ids or any("Hyphi" in path or "App-ideas" in path for path in paths), paths)

    def test_cost_cap_blocks_api_and_falls_back(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        profile = self.grimoire / ".agent-profile"
        profile.mkdir(parents=True)
        (profile / "cost_cap.json").write_text(
            json.dumps({"daily_usd": 0, "monthly_usd": 0, "daily_tokens": 0, "monthly_tokens": 0}),
            encoding="utf-8",
        )
        self.write_inbox("cap-note", "Project wizardos: file this architecture note.")
        called = {"n": 0}

        def boom(*_args, **_kwargs):
            called["n"] += 1
            raise AssertionError("capped run must not call the API")

        with mock.patch("urllib.request.urlopen", side_effect=boom):
            summary = run_batch(self.store())
        self.assertEqual(called["n"], 0)
        self.assertTrue(summary["cost_capped"])
        self.assertEqual(summary["source"], "heuristic")
        self.assertEqual(summary["fallback_reason"], "cost cap reached")
        self.assertTrue(self.filed_paths())

    def test_mocked_tool_loop_uses_haiku_and_unredirected_key(self) -> None:
        os.environ["WOS_AI"] = ""
        self.write_key_file(FILE_SECRET)
        os.environ["ANTHROPIC_API_KEY"] = ENV_SECRET
        self.write_inbox("loop-note", "Project hyphi marketing line for the pocket instrument.")
        seen = {"models": [], "keys": [], "tools": []}
        script = [
            _tool_use("read_inbox", {}, "t1"),
            _tool_use("split", {"note_id": "loop-note"}, "t2"),
            _tool_use("title", {"note_id": "loop-note", "title": "Hyphi marketing line"}, "t3"),
            _tool_use("move", {"note_id": "loop-note", "path": "etienne/projects/hyphi/marketing.md"}, "t4"),
            _tool_use("link", {"note_id": "loop-note", "target_id": "loop-note"}, "t5"),
            _tool_use(
                "propose",
                {"note_id": "loop-note", "kind": "wand", "text": "Draft a Hyphi spell"},
                "t6",
            ),
            _tool_use("ask", {"text": "Keep the marketing note public?", "note_id": "loop-note"}, "t7"),
            _end_turn(),
        ]

        def fake_urlopen(request, timeout=0):
            seen["models"].append(json.loads(request.data.decode("utf-8"))["model"])
            unredirected = getattr(request, "unredirected_hdrs", {})
            seen["keys"].append(unredirected.get("X-api-key") or unredirected.get("x-api-key"))
            self.assertNotIn("X-api-key", request.headers)
            self.assertNotIn("x-api-key", request.headers)
            body = json.loads(request.data.decode("utf-8"))
            seen["tools"].append([item["name"] for item in body.get("tools") or []])
            self.assertNotIn(FILE_SECRET, request.data.decode("utf-8"))
            if not script:
                return _Response(_end_turn())
            return _Response(script.pop(0))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            summary = run_batch(self.store())
        self.assertEqual(summary["source"], "ai")
        self.assertTrue(seen["models"])
        self.assertTrue(all(model == "claude-haiku-4-5" for model in seen["models"]))
        self.assertIn(FILE_SECRET, seen["keys"])
        self.assertNotIn(ENV_SECRET, seen["keys"])
        self.assertEqual(seen["tools"][0], list(TOOL_NAMES))
        self.assertTrue((self.grimoire / "etienne/projects/hyphi/marketing.md").is_file())
        self.assertTrue(summary["proposals"])
        self.assertTrue(summary["asks"])

    def test_api_error_is_scrubbed_and_falls_back(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.write_inbox("err-note", "Project wizardos: keep the filing quiet.")

        def fail(request, timeout=0):
            raise _http_error(
                request.full_url,
                401,
                json.dumps({"error": {"message": f"bad key {SECRET}"}}).encode("utf-8"),
            )

        with mock.patch("urllib.request.urlopen", side_effect=fail):
            summary = run_batch(self.store())
        blob = json.dumps(summary)
        self.assertNotIn(SECRET, blob)
        self.assertEqual(summary["source"], "heuristic")
        self.assertTrue(summary["fallback_reason"])
        self.assertNotIn(SECRET, summary["fallback_reason"])
        self.assertTrue(self.filed_paths())

    def test_signature_llm_actions_and_undo(self) -> None:
        self.write_inbox("undo-note", "Project wizardos: remember the latch.")
        summary = run_batch(self.store())
        self.assertTrue(summary["llm_action_ids"])
        filed = summary["filed"][0]
        self.assertEqual(filed["scarab_note"]["by"], "llm_written")
        path = self.grimoire / filed["path"]
        self.assertTrue(path.is_file())
        self.assertIn('by": "llm_written"', path.read_text(encoding="utf-8"))
        actions = json.loads((self.data / "llm_actions.json").read_text(encoding="utf-8"))
        scarab_actions = [item for item in actions if item.get("kind") == "scarab"]
        self.assertTrue(scarab_actions)
        move = next(item for item in scarab_actions if item.get("op") == "move")
        self.assertEqual(move["by"], "llm_written")
        self.assertIn("before", move)
        self.assertIn("after", move)
        undone = undo_llm_action(self.store(), move)
        self.assertTrue(undone["undone"])
        restored = self.grimoire / str(move["before"])
        self.assertTrue(restored.is_file() or (self.grimoire / "inbox" / "undo-note.md").is_file())

        router = _FakeRouter()
        register_provenance(router)
        status, payload = router.dispatch(
            "POST",
            f"/api/llm_actions/{move['id']}/undo",
            body=b"{}",
            config=_Config(self.data),
        )
        # First undo already restored; a second HTTP undo may 200 or 409, but must not leak.
        self.assertIn(status, {200, 409})
        self.assertNotIn(SECRET, json.dumps(payload))

    def test_http_undo_reverses_a_scarab_move(self) -> None:
        self.write_inbox("http-undo", "Budget: keep the workshop invoice in one place.")
        summary = run_batch(self.store())
        move = None
        actions = json.loads((self.data / "llm_actions.json").read_text(encoding="utf-8"))
        for item in actions:
            if item.get("op") == "move" and item.get("note_id") == "http-undo":
                move = item
        self.assertIsNotNone(move)
        dest = self.grimoire / str(move["after"])
        self.assertTrue(dest.is_file())
        router = _FakeRouter()
        register_provenance(router)
        status, payload = router.dispatch(
            "POST",
            f"/api/llm_actions/{move['id']}/undo",
            body=b"{}",
            config=_Config(self.data),
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(dest.is_file())
        self.assertTrue(summary["filed"])

    def test_delete_never_happens_silently(self) -> None:
        self.write_inbox("keep-me", "Please delete this note about the spare key.")
        summary = run_batch(self.store())
        self.assertTrue(summary["asks"])
        self.assertTrue((self.grimoire / "inbox" / "keep-me.md").is_file())
        reply = handle_thread_message(self.store(), "delete keep-me")
        self.assertTrue(reply["asks"])
        self.assertTrue((self.grimoire / "inbox" / "keep-me.md").is_file())
        declined = handle_thread_message(self.store(), "no")
        self.assertIn("Cancelled", declined["reply"])
        self.assertTrue((self.grimoire / "inbox" / "keep-me.md").is_file())

    def test_editable_prompts_and_builtin_fallback(self) -> None:
        self.assertEqual(load_prompts(self.grimoire), BUILTIN_PROMPT)
        folder = self.grimoire / "agent" / "scarab" / "prompts"
        folder.mkdir(parents=True)
        (folder / "b.txt").write_text("Second prompt.", encoding="utf-8")
        (folder / "a.md").write_text("First prompt.", encoding="utf-8")
        loaded = load_prompts(self.grimoire)
        self.assertEqual(loaded, "First prompt.\n\nSecond prompt.")
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        self.write_inbox("prompt-note", "Project wizardos: prompt check.")
        seen = {}

        def fake_urlopen(request, timeout=0):
            seen["system"] = json.loads(request.data.decode("utf-8"))["system"]
            return _Response(_end_turn())

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            run_batch(self.store())
        self.assertEqual(seen["system"], "First prompt.\n\nSecond prompt.")

    def test_handle_thread_find_and_refile(self) -> None:
        self.write_inbox("find-me", "Project hyphi: the birch case sketch.")
        run_batch(self.store())
        found = handle_thread_message(self.store(), "find birch")
        self.assertTrue(found["matches"])
        note_id = found["matches"][0]["id"]
        refiled = handle_thread_message(
            self.store(),
            f"refile {note_id} to etienne/projects/hyphi/birch-case.md",
        )
        self.assertTrue(refiled["refiled"])
        self.assertTrue(refiled["llm_action_ids"])
        self.assertTrue((self.grimoire / "etienne/projects/hyphi/birch-case.md").is_file())

    def test_plan_store_and_lightweight_adapter(self) -> None:
        plan = PlanStore(self.data)
        plan.ensure_intake("house")
        plan.add_note("house", "Todo this week\n- oil the hinge", note_id="dump-house-1")
        summary = run_batch(plan)
        self.assertGreaterEqual(summary["processed"], 1)
        light = type("Light", (), {"data_dir": self.data})()
        self.write_inbox("light-note", "Formatted idea for the quiet workshop latch.")
        again = run_batch(light)
        self.assertGreaterEqual(again["processed"], 1)

    def test_missing_key_falls_back_without_crash(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = ""
        self.write_inbox("nokey", "Project wizardos: no key today.")
        summary = run_batch({"data_dir": self.data})
        self.assertEqual(summary["source"], "heuristic")
        self.assertEqual(summary["fallback_reason"], "missing API key")


if __name__ == "__main__":
    unittest.main()
