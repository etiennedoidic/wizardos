"""Step breakdown, planning Seance, and the DevDB projection. No network."""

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

from core.agent_store import BY_USER, BY_WRITTEN, PlanStore, project_intake
from core.seance_agent import (
    AI_FAILED_NOTICE,
    AI_OFF_NOTICE,
    API_FIT,
    API_STEPS,
    place_tasks,
    register,
)
from core.seance_llm import MESSAGES_URL
from tests.test_grimoire import _Config, _FakeRouter

SECRET = "sk-ant-seance-agent-key-9f3c2a"
UI = Path(__file__).resolve().parents[1] / "apps" / "seance" / "ui"


class _Response:
    def __init__(self, payload: dict | str) -> None:
        if isinstance(payload, str):
            self._payload = payload.encode("utf-8")
        else:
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


def _steps_json(titles: list[tuple[str, int]]) -> str:
    return json.dumps({"steps": [{"title": title, "minutes": minutes} for title, minutes in titles]})


class AgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self._home = TemporaryDirectory()
        self.home = Path(self._home.name)
        self.router = _FakeRouter()
        register(self.router)
        self.config = _Config(self.data)
        self.urlopen = mock.Mock(side_effect=AssertionError("network is disabled"))
        self._patches = [
            mock.patch("core.seance_llm.urllib.request.urlopen", self.urlopen),
            mock.patch("core.seance_llm.Path.home", return_value=self.home),
            mock.patch.dict(
                os.environ,
                {"ANTHROPIC_API_KEY": "", "ANTHROPIC_MODEL": "", "WOS_AI": "off", "WOS_DATA": ""},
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

    def post(self, path: str, body: dict):
        status, payload = self.router.dispatch(
            "POST",
            path,
            body=json.dumps(body).encode("utf-8"),
            config=self.config,
        )
        return status, payload

    def store(self) -> PlanStore:
        return PlanStore(self.data)


class StepsHeuristicTest(AgentTest):
    def test_split_and_single_step_when_ai_is_off(self) -> None:
        status, payload = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "title": "Wash windows; fold towels", "resolution": "minute"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.assertEqual(payload["resolution"], "minute")
        titles = [step["title"]["text"] for step in payload["steps"]]
        self.assertEqual(titles, ["Wash windows", "fold towels"])
        self.assertTrue(all(step["title"]["by"] == BY_USER for step in payload["steps"]))
        self.urlopen.assert_not_called()

        status, single = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "title": "Plan the garden"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(single["steps"]), 1)
        self.assertEqual(single["steps"][0]["title"], {"text": "Plan the garden", "by": BY_USER})
        self.assertGreater(single["sprint"]["minutes"], 0)
        self.assertIn("display", single["sprint"])
        self.assertEqual(single["sprint"]["display"]["by"], BY_WRITTEN)

    def test_resolution_rounds_estimates(self) -> None:
        status, payload = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "title": "Plan the garden", "resolution": "day"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["resolution"], "day")
        self.assertEqual(payload["steps"][0]["minutes"] % (8 * 60), 0)
        self.assertGreaterEqual(payload["steps"][0]["minutes"], 8 * 60)
        self.assertIn("day", payload["steps"][0]["display"]["text"])
        self.assertEqual(self.store().resolution("year-2026"), "day")

    def test_rejected_steps_are_not_proposed_again(self) -> None:
        store = self.store()
        store.add_rejections("year-2026", "title:wash windows buy a greenhouse", ["Buy a greenhouse"])
        status, payload = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "title": "Wash windows; Buy a greenhouse"},
        )
        self.assertEqual(status, 200)
        titles = [step["title"]["text"] for step in payload["steps"]]
        self.assertEqual(titles, ["Wash windows"])
        self.assertIn("Buy a greenhouse", payload["excluded"])
        self.urlopen.assert_not_called()


class StepsReviewTest(AgentTest):
    def test_accept_edit_reject_then_undo(self) -> None:
        status, proposal = self.post(
            API_STEPS,
            {
                "intake_id": "year-2026",
                "title": "Wash windows; fold towels; oil the hinges",
                "resolution": "minute",
            },
        )
        self.assertEqual(status, 200)
        keys = [step["key"] for step in proposal["steps"]]
        self.assertEqual(len(keys), 3)
        status, applied = self.post(
            API_STEPS + "/review",
            {
                "proposal_id": proposal["proposal_id"],
                "decisions": [
                    {"key": keys[0], "action": "accept"},
                    {"key": keys[1], "action": "edit", "title": "Fold the towels", "minutes": 45},
                    {"key": keys[2], "action": "reject"},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(applied["status"], "applied")
        self.assertEqual(len(applied["steps"]), 2)
        self.assertEqual(applied["steps"][1]["title"], {"text": "Fold the towels", "by": BY_USER})
        self.assertEqual(applied["steps"][1]["minutes"], 45)
        self.assertEqual([item["text"] for item in applied["rejected"]], ["oil the hinges"])
        store = self.store()
        children = store.child_steps("year-2026", applied["task_id"])
        self.assertEqual([task["title"] for task in children], ["Wash windows", "Fold the towels"])
        parent = store.get_task("year-2026", applied["task_id"])
        self.assertEqual(parent["est_minutes"], 75)
        self.assertEqual(parent["sprint_days"], 1)
        again = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "task_id": applied["task_id"], "resolution": "minute"},
        )[1]
        self.assertNotIn("oil the hinges", [step["title"]["text"] for step in again["steps"]])
        self.assertIn("oil the hinges", again["excluded"])

        status, undone = self.post(f"/api/seance/actions/{applied['action_id']}/undo", {})
        self.assertEqual(status, 200)
        self.assertEqual(undone["status"], "undone")
        self.assertEqual(store.child_steps("year-2026", applied["task_id"]), [])
        self.assertEqual(store.rejections("year-2026", f"task:{applied['task_id']}"), [])
        status, second = self.post(f"/api/seance/actions/{applied['action_id']}/undo", {})
        self.assertEqual(status, 409)

        status, conflict = self.post(
            API_STEPS + "/review",
            {"proposal_id": proposal["proposal_id"], "decisions": []},
        )
        self.assertEqual(status, 409)


class StepsModelTest(AgentTest):
    def test_model_steps_drop_exclusions_and_round(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET
        captured: dict = {}

        def urlopen(req, timeout=None):
            captured["req"] = req
            captured["body"] = req.data.decode("utf-8")
            self.assertEqual(req.full_url, MESSAGES_URL)
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.get_header("X-api-key"), SECRET)
            self.assertNotIn("X-api-key", req.headers)
            self.assertEqual(req.unredirected_hdrs.get("X-api-key"), SECRET)
            self.assertNotIn(SECRET, captured["body"])
            return _Response(_reply(_steps_json([("Sow basil", 45), ("Buy a greenhouse", 90)])))

        self.urlopen.side_effect = urlopen
        store = self.store()
        task = store.add_task("year-2026", {"title": "Grow basil", "by": BY_USER})
        store.add_rejections("year-2026", f"task:{task['id']}", ["Buy a greenhouse"])
        status, payload = self.post(
            API_STEPS,
            {"intake_id": "year-2026", "task_id": task["id"], "resolution": "hour"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "ai")
        self.assertEqual(payload["notice"], "")
        self.assertEqual([step["title"]["text"] for step in payload["steps"]], ["Sow basil"])
        self.assertEqual(payload["steps"][0]["title"]["by"], BY_WRITTEN)
        self.assertEqual(payload["steps"][0]["minutes"], 60)
        self.assertIn("Buy a greenhouse", captured["body"])
        self.assertNotIn(SECRET, json.dumps(payload))

    def test_model_failure_falls_back_without_the_key(self) -> None:
        os.environ["WOS_AI"] = ""
        os.environ["ANTHROPIC_API_KEY"] = SECRET

        def urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url,
                500,
                "err",
                Message(),
                io.BytesIO(f"key {SECRET} leaked".encode("utf-8")),
            )

        self.urlopen.side_effect = urlopen
        with self.assertLogs("core.seance_llm", level="ERROR") as logs:
            status, payload = self.post(
                API_STEPS,
                {"intake_id": "year-2026", "title": "Plan the garden"},
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["notice"], AI_FAILED_NOTICE)
        self.assertEqual(len(payload["steps"]), 1)
        blob = json.dumps(payload) + "\n" + "\n".join(logs.output)
        self.assertNotIn(SECRET, blob)


class FitTest(AgentTest):
    def test_builtin_fit_skips_blocked_days_and_weekends(self) -> None:
        store = self.store()
        store.ensure_intake(
            "year-2026",
            start="2026-06-01",
            hours_per_week=40,
            blocked_dates=["2026-06-01"],
            budget_amount=5000,
        )
        status, payload = self.post(
            API_FIT,
            {
                "intake_id": "year-2026",
                "resolution": "hour",
                "tasks": [
                    {"title": "Mend the gate", "minutes": 60, "cost": 0},
                    {"title": "A long build", "minutes": 600, "cost": 100},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "builtin")
        self.assertEqual(payload["notice"], AI_OFF_NOTICE)
        self.assertEqual(payload["items"][0]["start"], "2026-06-02")
        self.assertEqual(payload["items"][0]["fits"], True)
        self.assertEqual(payload["items"][0]["title"]["by"], BY_USER)
        self.assertEqual(payload["items"][1]["start"], "2026-06-02")
        self.assertGreater(payload["items"][1]["end"], payload["items"][1]["start"])
        self.urlopen.assert_not_called()

        saturday = place_tasks(
            [{"key": "item-1", "title": {"text": "Swim", "by": BY_USER}, "minutes": 60, "cost": 0}],
            schedule={"start": "2026-06-06", "hours_per_week": 20, "blocked_dates": [], "budget": {"amount": None}},
            resolution="minute",
        )
        self.assertEqual(saturday["items"][0]["start"], "2026-06-08")

    def test_over_budget_is_flagged_and_review_undo_restores(self) -> None:
        self.store().ensure_intake("year-2026", start="2026-06-01", budget_amount=100, hours_per_week=40)
        status, proposal = self.post(
            API_FIT,
            {
                "intake_id": "year-2026",
                "tasks": [
                    {"title": "Cheap chore", "minutes": 60, "cost": 40},
                    {"title": "Expensive trip", "minutes": 60, "cost": 250},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(proposal["over_budget"], ["item-2"])
        self.assertFalse(proposal["items"][1]["fits"])
        self.assertLess(proposal["budget"]["remaining"], proposal["budget"]["amount"])
        status, applied = self.post(
            API_FIT + "/review",
            {
                "proposal_id": proposal["proposal_id"],
                "decisions": [
                    {"key": "item-1", "action": "accept"},
                    {"key": "item-2", "action": "reject"},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(applied["items"]), 1)
        store = self.store()
        self.assertEqual(len(store.list_plan_items("year-2026")), 1)
        self.assertEqual(store.rejections("year-2026", proposal["task_key"]), ["Expensive trip"])
        status, undone = self.post(f"/api/seance/actions/{applied['action_id']}/undo", {})
        self.assertEqual(status, 200)
        self.assertEqual(store.list_plan_items("year-2026"), [])
        self.assertEqual(store.list_tasks("year-2026"), [])
        self.assertEqual(store.rejections("year-2026", proposal["task_key"]), [])


class ProjectionTest(unittest.TestCase):
    def test_projection_uses_coarse_by_and_keeps_fine_provenance(self) -> None:
        doc = {
            "id": "year-2026",
            "resolution": "hour",
            "start": "2026-06-01",
            "hours_per_week": 20,
            "blocked_dates": [],
            "categories": [
                {
                    "id": 1,
                    "name": "Business",
                    "rank": 1,
                    "by": BY_USER,
                    "goals": [{"id": 1, "name": "extra $1000 a year", "rank": 1, "by": BY_USER}],
                }
            ],
            "tasks": [
                {
                    "id": 2,
                    "title": "Sow basil",
                    "type": "work",
                    "by": BY_WRITTEN,
                    "parent_id": 1,
                    "est_minutes": 60,
                    "minutes": 60,
                    "goal_id": 1,
                    "list_id": 1,
                    "cost": 0,
                    "refs": [],
                    "depends_on": [],
                    "source_note": None,
                    "notes": "",
                }
            ],
            "notes": [
                {"id": "dump-1", "version": 1, "kind": "Dump", "text": "Business ideas", "by": BY_USER}
            ],
            "plan_items": [],
        }
        projected = project_intake(doc)
        self.assertEqual(projected["schema"], "wizardos/intake@1")
        self.assertEqual(projected["by"], "human")
        self.assertEqual(projected["tasks"][0]["by"], "agent")
        self.assertEqual(projected["tasks"][0]["title_by"], BY_WRITTEN)
        self.assertEqual(projected["tasks"][0]["parent_id"], 1)
        self.assertEqual(projected["tasks"][0]["est_minutes"], 60)
        self.assertEqual(projected["notes"][0]["by"], "human")
        self.assertEqual(projected["notes"][0]["text_by"], BY_USER)
        self.assertEqual(projected["categories"][0]["by"], "human")

    def test_attach_devdb_receives_the_coarse_document(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        class FakeDB:
            def __init__(self) -> None:
                self.saved: dict = {}

            def get_intake(self, intake_id: str):
                return self.saved.get(intake_id)

            def put_intake(self, intake_id: str, document: dict, base_version: int | None):
                self._check(document)
                current = self.saved.get(intake_id)
                if current is None:
                    if base_version is not None:
                        raise RuntimeError("new intake got a base_version")
                    version = 1
                else:
                    if base_version != current["version"]:
                        raise RuntimeError("stale base_version")
                    version = current["version"] + 1
                stored = dict(document)
                stored["version"] = version
                self.saved[intake_id] = stored
                return stored

            def _check(self, value) -> None:
                if isinstance(value, dict):
                    if "by" in value and value["by"] not in ("human", "agent"):
                        raise RuntimeError(f"by must be human or agent, got {value['by']}")
                    for item in value.values():
                        self._check(item)
                elif isinstance(value, list):
                    for item in value:
                        self._check(item)

        db = FakeDB()
        store = PlanStore(Path(tmp.name))
        store.attach_devdb(db)
        store.add_task("year-2026", {"title": "Sow basil", "by": BY_WRITTEN, "est_minutes": 30, "minutes": 30})
        saved = db.saved["year-2026"]
        self.assertEqual(saved["tasks"][0]["by"], "agent")
        self.assertEqual(saved["tasks"][0]["title_by"], BY_WRITTEN)
        self.assertEqual(saved["version"], 1)
        store.add_note("year-2026", "A scroll", note_id="dump-1")
        self.assertEqual(db.saved["year-2026"]["version"], 2)
        self.assertEqual(db.saved["year-2026"]["notes"][0]["by"], "human")


class PlanningUiTest(unittest.TestCase):
    def test_planning_sheet_is_wired_without_model_churn(self) -> None:
        html = (UI / "index.html").read_text(encoding="utf-8")
        js = (UI / "seance.js").read_text(encoding="utf-8")
        css = (UI / "seance.css").read_text(encoding="utf-8")
        self.assertIn("open-planning", html)
        self.assertIn("/api/seance/fit", js)
        self.assertIn("/api/seance/fit/review", js)
        self.assertIn("/api/seance/steps", js)
        self.assertIn("/api/seance/steps/review", js)
        self.assertIn("/api/seance/actions/", js)
        self.assertIn("Fitting this into the schedule.", js)
        self.assertNotIn("ANTHROPIC", js)
        self.assertNotIn("spinner", js.lower())
        self.assertIn("#seance-fit", css)
        self.assertIn('data-profile="eink"', css)
        self.assertIn("[AGENT]", css)


if __name__ == "__main__":
    unittest.main()
