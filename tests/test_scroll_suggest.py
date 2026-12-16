"""Scroll suggestions. The model is mocked. Heuristics run with WOS_AI=off."""

from __future__ import annotations

import io
import json
import os
import threading
import time
import unittest
from contextlib import ExitStack
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from core.agent_store import PlanStore
from core.grimoire_inbox import _handle_post
from core.grimoire_inbox import register as register_inbox
from core.provenance import register as register_provenance
from core.scroll_suggest import API_APPLY, API_INBOX, heuristic_suggestions, register, with_suggestions
from core.seance_agent import register as register_agent
from core.seance_llm import MESSAGES_URL
from tests.test_grimoire import _Config, _FakeRouter, _Request

SECRET = "sk-ant-scroll-suggest-key-44aa91"

TODO = "Todo this week\n- mend the gate\n- stack firewood"
BUCKET = "Summer bucket list\n- swim in the river\n- picnic on the hill"
IDEAS = "Business ideas\n- grow basil or loofah\n- chicken caretaking"
BIRTHDAYS = "Add all these birthdays to my calendar\nAda 3 March\nBea 2026-11-02\nCio 14 June"


class _Response:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self, _limit: int = -1) -> bytes:
        if _limit is not None and _limit >= 0:
            return self._payload[:_limit]
        return self._payload

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _reply(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


class ScrollTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self._home = TemporaryDirectory()
        self.router = _FakeRouter()
        register_inbox(self.router)
        register(self.router)
        register_agent(self.router)
        register_provenance(self.router)
        self.config = _Config(self.data)
        self.urlopen = mock.Mock(side_effect=AssertionError("network is disabled"))
        self._patches = [
            mock.patch("core.seance_llm.urllib.request.urlopen", self.urlopen),
            mock.patch("core.seance_llm.Path.home", return_value=Path(self._home.name)),
            mock.patch.dict(
                os.environ,
                {
                    "ANTHROPIC_API_KEY": "",
                    "ANTHROPIC_MODEL": "",
                    "WOS_AI": "off",
                    "WOS_SUGGEST_WAIT": "2",
                },
                clear=False,
            ),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self._patches):
            patch.stop()
        self._tmp.cleanup()
        self._home.cleanup()

    def store(self) -> PlanStore:
        return PlanStore(self.data)

    def post(self, path: str, body: dict):
        return self.router.dispatch(
            "POST",
            path,
            body=json.dumps(body).encode("utf-8"),
            config=self.config,
        )

    def inbox(self, text: str, intake_id: str = "house"):
        return self.post(API_INBOX, {"intake_id": intake_id, "kind": "Dump", "text": text})

    def kinds(self, suggestions: list[dict]) -> list[str]:
        return [item["kind"] for item in suggestions]


class HeuristicExamplesTest(ScrollTest):
    def test_todo_this_week_suggests_estimate_and_pin(self) -> None:
        status, payload = self.inbox(TODO)
        self.assertEqual(status, 201)
        self.assertEqual(len(payload["notes"]), 1)
        suggestions = payload["suggestions"]
        self.assertIn("estimate", self.kinds(suggestions))
        pin = next(item for item in suggestions if item["kind"] == "pin")
        self.assertEqual(pin["payload"]["scope"], "week")
        self.assertIn("week", pin["label"].casefold())
        estimate = next(item for item in suggestions if item["kind"] == "estimate")
        titles = [task["text"] for task in estimate["payload"]["tasks"]]
        self.assertEqual(titles, ["mend the gate", "stack firewood"])
        self.assertTrue(all(task["by"] == "human" for task in estimate["payload"]["tasks"]))
        self.urlopen.assert_not_called()

    def test_summer_bucket_list_suggests_a_planning_seance(self) -> None:
        status, payload = self.inbox(BUCKET)
        self.assertEqual(status, 201)
        seance = next(item for item in payload["suggestions"] if item["kind"] == "seance")
        self.assertIn("budget", seance["label"].casefold())
        self.assertIn("schedule", seance["label"].casefold())
        self.assertEqual(seance["payload"]["text"]["by"], "human")
        self.assertNotIn("estimate", self.kinds(payload["suggestions"]))
        self.urlopen.assert_not_called()

    def test_business_ideas_append_and_link_an_existing_goal(self) -> None:
        store = self.store()
        store.add_note(
            "house",
            "Business ideas\nA running list of ways to earn.",
            note_id="business-ideas",
        )
        store.add_goal("house", "extra $1000 a year", category="Business")
        status, payload = self.inbox(IDEAS)
        self.assertEqual(status, 201)
        kinds = self.kinds(payload["suggestions"])
        self.assertIn("append_note", kinds)
        self.assertIn("link_goal", kinds)
        append = next(item for item in payload["suggestions"] if item["kind"] == "append_note")
        self.assertEqual(append["payload"]["note_id"], "business-ideas")
        self.assertEqual(append["payload"]["text"]["by"], "human")
        link = next(item for item in payload["suggestions"] if item["kind"] == "link_goal")
        self.assertEqual(link["payload"]["goal_id"], store.list_goals("house")[0]["id"])
        self.assertEqual(link["payload"]["goal"]["text"], "extra $1000 a year")
        self.urlopen.assert_not_called()

    def test_birthdays_suggest_one_commitment_each(self) -> None:
        status, payload = self.inbox(BIRTHDAYS)
        self.assertEqual(status, 201)
        calendar = [item for item in payload["suggestions"] if item["kind"] == "calendar"]
        self.assertEqual(len(calendar), 1)
        commitments = calendar[0]["payload"]["commitments"]
        self.assertEqual(
            [(item["name"]["text"], item["date"]) for item in commitments],
            [("Ada", "2026-03-03"), ("Bea", "2026-11-02"), ("Cio", "2026-06-14")],
        )
        self.assertTrue(all(item["name"]["by"] == "human" for item in commitments))
        self.assertTrue(all(item["title"]["by"] == "llm_formatted" for item in commitments))
        self.urlopen.assert_not_called()

    def test_heuristics_do_not_raise(self) -> None:
        for text in (TODO, BUCKET, IDEAS, BIRTHDAYS, "", "   ", "no marker here", "\x00\x01"):
            found = heuristic_suggestions(text, {"notes": [], "goals": [], "year": 2026})
            self.assertIsInstance(found, list)
        self.assertEqual(heuristic_suggestions(None, None), [])


class HeuristicApplyTest(ScrollTest):
    def test_apply_estimate_pin_append_link_calendar_and_undo(self) -> None:
        store = self.store()
        store.add_note("house", "Business ideas\nOlder notes.", note_id="business-ideas")
        goal = store.add_goal("house", "extra $1000 a year", category="Business")
        _, ideas = self.inbox(IDEAS)
        append = next(item for item in ideas["suggestions"] if item["kind"] == "append_note")
        link = next(item for item in ideas["suggestions"] if item["kind"] == "link_goal")
        status, appended = self.post(API_APPLY, {"intake_id": "house", "suggestion": append})
        self.assertEqual(status, 200)
        self.assertIn("grow basil or loofah", store.get_note("business-ideas")["text"])
        status, undone = self.post(f"/api/llm_actions/{appended['action_id']}/undo", {})
        self.assertEqual(status, 200, undone)
        self.assertNotIn("grow basil", store.get_note("business-ideas")["text"])

        status, linked = self.post(API_APPLY, {"intake_id": "house", "suggestion": link})
        self.assertEqual(status, 200)
        self.assertTrue(all(task["goal_id"] == goal["id"] for task in linked["tasks"]))
        self.assertEqual(len(store.list_tasks("house")), len(linked["tasks"]))

        _, todo = self.inbox(TODO)
        estimate = next(item for item in todo["suggestions"] if item["kind"] == "estimate")
        pin = next(item for item in todo["suggestions"] if item["kind"] == "pin")
        status, estimated = self.post(API_APPLY, {"intake_id": "house", "suggestion": estimate})
        self.assertEqual(status, 200)
        self.assertEqual(len(estimated["tasks"]), 2)
        self.assertGreater(estimated["tasks"][0]["minutes"], 0)
        status, pinned = self.post(API_APPLY, {"intake_id": "house", "suggestion": pin})
        self.assertEqual(status, 200)
        self.assertEqual(pinned["scope"], "week")
        self.assertEqual(len(pinned["items"]), 2)

        _, birthdays = self.inbox(BIRTHDAYS)
        calendar = next(item for item in birthdays["suggestions"] if item["kind"] == "calendar")
        status, added = self.post(API_APPLY, {"intake_id": "house", "suggestion": calendar})
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["date"] for item in added["items"]],
            ["2026-03-03", "2026-11-02", "2026-06-14"],
        )
        commitments = store.schedule("house")["commitments"]
        self.assertEqual(len(commitments), 3)
        self.assertTrue(all(item["kind"] == "birthday" for item in commitments))

    def test_seance_suggestion_returns_a_planning_proposal(self) -> None:
        _, payload = self.inbox(BUCKET)
        seance = next(item for item in payload["suggestions"] if item["kind"] == "seance")
        status, proposal = self.post(API_APPLY, {"intake_id": "house", "suggestion": seance})
        self.assertEqual(status, 200)
        self.assertEqual(proposal["kind"], "fit")
        self.assertEqual(proposal["status"], "proposed")
        self.assertTrue(proposal["items"])
        self.assertEqual(self.store().list_plan_items("house"), [])
        self.urlopen.assert_not_called()


class ModelSuggestionTest(ScrollTest):
    def test_mocked_model_suggestions_are_returned(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            self.assertEqual(req.full_url, MESSAGES_URL)
            self.assertEqual(req.get_header("X-api-key"), SECRET)
            self.assertNotIn("X-api-key", req.headers)
            self.assertEqual(req.unredirected_hdrs.get("X-api-key"), SECRET)
            self.assertNotIn(SECRET, req.data.decode("utf-8"))
            body = {
                "suggestions": [
                    {
                        "kind": "estimate",
                        "label": "Estimate these tasks so they can be placed in the week",
                        "payload": {"tasks": ["mend the gate", "stack firewood"], "scope": "week"},
                    },
                    {"kind": "pin", "label": "Pin this to the week", "payload": {"scope": "week", "titles": ["mend the gate"]}},
                    {"kind": "nope", "label": "Ignore me", "payload": {}},
                ]
            }
            return _Response(_reply(json.dumps(body)))

        self.urlopen.side_effect = urlopen
        status, payload = self.inbox("hello from the model")
        self.assertEqual(status, 201)
        self.assertEqual(self.kinds(payload["suggestions"]), ["estimate", "pin"])
        self.assertEqual(payload["suggestions"][0]["payload"]["tasks"][0]["by"], "llm_written")
        self.assertNotIn(SECRET, json.dumps(payload))
        self.assertIn("X-api-key", captured["req"].unredirected_hdrs)

    def test_model_failure_keeps_the_inbox_post(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                502,
                "bad",
                Message(),
                io.BytesIO(f"upstream {SECRET}".encode("utf-8")),
            )

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_llm", level="ERROR") as logs:
            status, payload = self.inbox(BUCKET)
        self.assertEqual(status, 201)
        self.assertIn("seance", self.kinds(payload["suggestions"]))
        blob = json.dumps(payload) + "\n".join(logs.output)
        self.assertNotIn(SECRET, blob)

    def test_slow_model_does_not_block_the_inbox_post(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        os.environ["WOS_SUGGEST_WAIT"] = "0.05"
        started = threading.Event()
        release = threading.Event()
        done = threading.Event()

        def urlopen(req, timeout=None):
            started.set()
            release.wait(2)
            done.set()
            return _Response(_reply('{"suggestions":[]}'))

        self.urlopen.side_effect = urlopen
        try:
            began = time.monotonic()
            status, payload = self.inbox(BIRTHDAYS)
            elapsed = time.monotonic() - began
        finally:
            release.set()
            done.wait(2)
        self.assertEqual(status, 201)
        self.assertLess(elapsed, 1.0)
        self.assertIn("calendar", self.kinds(payload["suggestions"]))
        self.assertTrue(started.wait(1))
        self.assertNotIn(SECRET, json.dumps(payload))


class InboxHandlerExamplesTest(ScrollTest):
    """Etienne's four scrolls, through ``core.grimoire_inbox._handle_post``."""

    def handle(self, text: str, intake_id: str = "house"):
        body = json.dumps({"intake_id": intake_id, "kind": "Dump", "text": text}).encode("utf-8")
        request = _Request("POST", API_INBOX, {}, {}, body, {}, self.config)
        result = _handle_post(request)
        self.assertIsInstance(result, tuple)
        status, payload = result
        self.assertEqual(status, 201, payload)
        self.assertEqual(_handle_post.__module__, "core.grimoire_inbox")
        return payload

    def test_wos_ai_off_examples(self) -> None:
        self.assertEqual(os.environ["WOS_AI"], "off")
        todo = self.handle(TODO)
        self.assertIn("estimate", self.kinds(todo["suggestions"]))
        pin = next(item for item in todo["suggestions"] if item["kind"] == "pin")
        self.assertEqual(pin["payload"]["scope"], "week")
        titles = [task["text"] for task in next(item for item in todo["suggestions"] if item["kind"] == "estimate")["payload"]["tasks"]]
        self.assertEqual(titles, ["mend the gate", "stack firewood"])

        bucket = self.handle(BUCKET)
        seance = next(item for item in bucket["suggestions"] if item["kind"] == "seance")
        self.assertIn("budget", seance["label"].casefold())
        self.assertIn("schedule", seance["label"].casefold())
        self.assertNotIn("estimate", self.kinds(bucket["suggestions"]))

        store = self.store()
        store.add_note("house", "Business ideas\nA running list of ways to earn.", note_id="business-ideas")
        goal = store.add_goal("house", "extra $1000 a year", category="Business")
        ideas = self.handle(IDEAS)
        append = next(item for item in ideas["suggestions"] if item["kind"] == "append_note")
        link = next(item for item in ideas["suggestions"] if item["kind"] == "link_goal")
        self.assertEqual(append["payload"]["note_id"], "business-ideas")
        self.assertEqual(link["payload"]["goal_id"], goal["id"])

        birthdays = self.handle(BIRTHDAYS)
        calendar = [item for item in birthdays["suggestions"] if item["kind"] == "calendar"]
        self.assertEqual(len(calendar), 1)
        self.assertEqual(
            [(item["name"]["text"], item["date"]) for item in calendar[0]["payload"]["commitments"]],
            [("Ada", "2026-03-03"), ("Bea", "2026-11-02"), ("Cio", "2026-06-14")],
        )
        self.urlopen.assert_not_called()

    def test_mocked_model_examples(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        store = self.store()
        store.add_note("house", "Business ideas\nA running list of ways to earn.", note_id="business-ideas")
        goal = store.add_goal("house", "extra $1000 a year", category="Business")
        replies = {
            "mend the gate": {
                "suggestions": [
                    {
                        "kind": "estimate",
                        "label": "Estimate these tasks so they can be placed in the week",
                        "payload": {"tasks": ["mend the gate", "stack firewood"], "scope": "week"},
                    },
                    {
                        "kind": "pin",
                        "label": "Pin this to the week",
                        "payload": {"scope": "week", "titles": ["mend the gate", "stack firewood"]},
                    },
                ]
            },
            "swim in the river": {
                "suggestions": [
                    {
                        "kind": "seance",
                        "label": "Start a planning Seance to fit this into the budget and schedule",
                        "payload": {"text": BUCKET},
                    }
                ]
            },
            "grow basil": {
                "suggestions": [
                    {
                        "kind": "append_note",
                        "label": "Append this to Business ideas",
                        "payload": {"note_id": "business-ideas", "text": IDEAS},
                    },
                    {
                        "kind": "link_goal",
                        "label": "Link these to extra $1000 a year",
                        "payload": {"goal_id": goal["id"], "titles": ["grow basil or loofah", "chicken caretaking"]},
                    },
                ]
            },
            "Ada 3 March": {
                "suggestions": [
                    {
                        "kind": "calendar",
                        "label": "Add 3 birthday commitments",
                        "payload": {
                            "commitments": [
                                {"name": "Ada", "date": "2026-03-03"},
                                {"name": "Bea", "date": "2026-11-02"},
                                {"name": "Cio", "date": "2026-06-14"},
                            ]
                        },
                    }
                ]
            },
        }

        def urlopen(req, timeout=None):
            self.assertEqual(req.get_header("X-api-key"), SECRET)
            raw = req.data.decode("utf-8")
            self.assertNotIn(SECRET, raw)
            match = next(reply for marker, reply in replies.items() if marker in raw)
            return _Response(_reply(json.dumps(match)))

        self.urlopen.side_effect = urlopen
        todo = self.handle(TODO)
        self.assertEqual(
            [task["text"] for task in next(item for item in todo["suggestions"] if item["kind"] == "estimate")["payload"]["tasks"]],
            ["mend the gate", "stack firewood"],
        )
        self.assertEqual(next(item for item in todo["suggestions"] if item["kind"] == "pin")["payload"]["scope"], "week")
        bucket = self.handle(BUCKET)
        self.assertIn("seance", self.kinds(bucket["suggestions"]))
        self.assertNotIn("estimate", self.kinds(bucket["suggestions"]))
        ideas = self.handle(IDEAS)
        self.assertEqual(
            next(item for item in ideas["suggestions"] if item["kind"] == "append_note")["payload"]["note_id"],
            "business-ideas",
        )
        self.assertEqual(
            next(item for item in ideas["suggestions"] if item["kind"] == "link_goal")["payload"]["goal_id"],
            goal["id"],
        )
        birthdays = self.handle(BIRTHDAYS)
        self.assertEqual(
            [item["date"] for item in birthdays["suggestions"][0]["payload"]["commitments"]],
            ["2026-03-03", "2026-11-02", "2026-06-14"],
        )
        self.assertGreaterEqual(self.urlopen.call_count, 4)
        self.assertNotIn(SECRET, json.dumps([todo, bucket, ideas, birthdays]))

    def test_nothing_to_suggest_and_errors_leave_the_bundle(self) -> None:
        plain = self.handle("no marker here")
        self.assertIn("notes", plain)
        self.assertNotIn("suggestions", plain)
        bundle = {"notes": [{"id": "kept"}], "tasks": []}

        def explode(*_args, **_kwargs):
            raise RuntimeError("boom")

        import core.scroll_suggest as live

        namespaces = [with_suggestions.__globals__]
        if live.__dict__ is not with_suggestions.__globals__:
            namespaces.append(live.__dict__)
        with ExitStack() as stack:
            for namespace in namespaces:
                stack.enter_context(mock.patch.dict(namespace, {"suggest": explode}))
            returned = with_suggestions(bundle, TODO, {"intake_id": "house", "note_id": "kept", "notes": []})
            self.assertIs(returned, bundle)
            self.assertNotIn("suggestions", returned)
            status_payload = self.handle(TODO)
        self.assertNotIn("suggestions", status_payload)
        self.assertEqual(status_payload["notes"][0]["text"], TODO)


if __name__ == "__main__":
    unittest.main()
