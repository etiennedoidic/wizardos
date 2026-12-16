"""HTTP routes for intake, plan items, and the grimoire inbox.

Mounted on ``_RouterStub`` from the plan-export tests (this branch has
no ``wizardos.core.server``). One case also drives the real dev server.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from core.devserver import Router, build_router
from core.grimoire_inbox import register as register_inbox
from core.intake_api import register as register_intake
from core.plan_api import register as register_plan
try:
    from tests.test_plan_export import _RouterStub, _encode
except ImportError:  # discover -s tests puts tests/ on sys.path
    from test_plan_export import _RouterStub, _encode

INTAKE = {
    "intake_date": "2026-06-01",
    "horizon_end": "2026-06-21",
    "hours_per_week": 40,
    "categories": [
        {
            "name": "Personal",
            "rank": 1,
            "plan": "demo-2026",
            "lists": [
                {
                    "name": "Chores",
                    "rank": 1,
                    "tasks": [
                        {
                            "key": "wash",
                            "title": "Wash the demo towels",
                            "type": "work",
                            "est_minutes": 480,
                            "est_source": "fixture",
                            "goal_rank": 1,
                        },
                        {
                            "key": "fold",
                            "title": "Fold the demo towels",
                            "type": "work",
                            "est_minutes": 480,
                            "est_source": "fixture",
                            "goal_rank": 2,
                            "depends_on": ["wash"],
                        },
                    ],
                }
            ],
        }
    ],
}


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


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-routes-"))
        self.addCleanup(self._cleanup)
        self.config = _Config(self.dir)
        self.router = _RouterStub()
        register_intake(self.router)
        register_plan(self.router)
        register_inbox(self.router)
        previous = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        self.addCleanup(self._restore_ai, previous)

    def _restore_ai(self, previous: str | None) -> None:
        if previous is None:
            os.environ.pop("WOS_AI", None)
        else:
            os.environ["WOS_AI"] = previous

    def _cleanup(self) -> None:
        import shutil

        shutil.rmtree(self.dir, ignore_errors=True)

    def test_each_route_is_registered(self) -> None:
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        self.assertIn(("GET", "/api/intake/{id}"), mounted)
        self.assertIn(("PUT", "/api/intake/{id}"), mounted)
        self.assertIn(("POST", "/api/plan/generate"), mounted)
        self.assertIn(("GET", "/api/plan/items"), mounted)
        self.assertIn(("PATCH", "/api/plan/items/{id}"), mounted)
        self.assertIn(("POST", "/api/grimoire/inbox"), mounted)
        self.assertIn(("GET", "/api/grimoire/inbox"), mounted)
        self.assertEqual(mounted.count(("GET", "/api/intake/{id}")), 1)
        self.assertEqual(mounted.count(("PUT", "/api/intake/{id}")), 1)

    def test_put_get_and_stale_version(self) -> None:
        created, _type, body = _invoke(self.router, "PUT", "/api/intake/house", self.config, INTAKE)
        self.assertEqual(created, 200)
        self.assertEqual(body["version"], 1)
        self.assertEqual(body["categories"][0]["name"], "Personal")
        self.assertEqual(body["categories"][0]["lists"][0]["name"], "Chores")
        status, _type, loaded = _invoke(self.router, "GET", "/api/intake/house", self.config)
        self.assertEqual(status, 200)
        self.assertEqual(loaded["id"], "house")
        stale, _type, error = _invoke(
            self.router,
            "PUT",
            "/api/intake/house",
            self.config,
            {**INTAKE, "base_version": 9},
        )
        self.assertEqual(stale, 409)
        self.assertEqual(error["error"], "conflict")
        self.assertIn("base_version", error["message"])
        status, _type, still = _invoke(self.router, "GET", "/api/intake/house", self.config)
        self.assertEqual(still["version"], 1)
        missing, _type, empty = _invoke(self.router, "GET", "/api/intake/nope", self.config)
        self.assertEqual(missing, 200)
        self.assertEqual(empty["session"], "nope")
        self.assertEqual(empty["answers"], [])
        self.assertEqual(
            empty["progress"],
            {"answered": 0, "qids": [], "finished": False, "finish_id": None},
        )
        self.assertEqual(empty["categories"], [])
        self.assertFalse((self.dir / "intakes" / "nope.json").exists())

    def test_generate_items_and_patch_conflict(self) -> None:
        _invoke(self.router, "PUT", "/api/intake/house", self.config, INTAKE)
        status, _type, generated = _invoke(
            self.router,
            "POST",
            "/api/plan/generate",
            self.config,
            {"intake_id": "house"},
        )
        self.assertEqual(status, 200, generated)
        titles = [item["title"] for item in generated["items"]]
        self.assertIn("Wash the demo towels", titles)
        self.assertIn("Fold the demo towels", titles)
        self.assertTrue(all(item["category"] == "Personal" for item in generated["items"]))
        self.assertTrue(all(item["list"] == "Chores" for item in generated["items"]))
        fold = next(item for item in generated["items"] if item["title"] == "Fold the demo towels")
        wash = next(item for item in generated["items"] if item["title"] == "Wash the demo towels")
        self.assertGreater(fold["start"], wash["end"])
        listed, _type, page = _invoke(
            self.router,
            "GET",
            f"/api/plan/items?from=2026-06-01&to=2026-06-21&intake_id=house",
            self.config,
        )
        self.assertEqual(listed, 200)
        self.assertEqual({item["id"] for item in page["items"]}, {item["id"] for item in generated["items"]})
        # A day before the fold does not include it when the range ends earlier.
        early, _type, early_page = _invoke(
            self.router,
            "GET",
            "/api/plan/items?from=2026-06-01&to=2026-06-01&intake_id=house",
            self.config,
        )
        self.assertEqual(early, 200)
        self.assertIn("Wash the demo towels", [item["title"] for item in early_page["items"]])
        self.assertNotIn("Fold the demo towels", [item["title"] for item in early_page["items"]])
        status, _type, patched = _invoke(
            self.router,
            "PATCH",
            f"/api/plan/items/{fold['id']}",
            self.config,
            {"base_version": fold["version"], "start": wash["start"], "end": wash["end"]},
        )
        self.assertEqual(status, 200, patched)
        self.assertEqual(patched["item"]["start"], wash["start"])
        self.assertTrue(patched["conflicts"])
        self.assertTrue(all(isinstance(reason, str) and reason for reason in patched["conflicts"]))
        self.assertTrue(any("predecessor" in reason for reason in patched["conflicts"]))
        self.assertEqual(patched["item"]["category_rank"], 1)
        self.assertEqual(patched["item"]["goal_rank"], 1)
        self.assertEqual(patched["item"]["depends_on"], fold["depends_on"])
        self.assertEqual(wash["category_rank"], 1)
        self.assertEqual(wash["goal_rank"], 1)
        self.assertEqual(wash["depends_on"], [])
        self.assertEqual(fold["depends_on"], [wash["task_id"]])
        listed_fold = next(item for item in page["items"] if item["id"] == fold["id"])
        self.assertEqual(listed_fold["depends_on"], fold["depends_on"])
        self.assertEqual(listed_fold["category_rank"], 1)
        self.assertEqual(listed_fold["goal_rank"], 1)
        stale, _type, error = _invoke(
            self.router,
            "PATCH",
            f"/api/plan/items/{fold['id']}",
            self.config,
            {"base_version": fold["version"], "done": True},
        )
        self.assertEqual(stale, 409)
        self.assertEqual(error["error"], "conflict")
        status, _type, page = _invoke(
            self.router,
            "GET",
            "/api/plan/items?from=2026-06-01&to=2026-06-21&intake_id=house",
            self.config,
        )
        current = next(item for item in page["items"] if item["id"] == fold["id"])
        self.assertFalse(current["done"])
        self.assertEqual(current["start"], wash["start"])

    def test_ranks_and_depends_on_cross_category_and_plan_later(self) -> None:
        status, _type, saved = _invoke(
            self.router,
            "PUT",
            "/api/intake/studio",
            self.config,
            {
                "intake_date": "2026-06-01",
                "horizon_end": "2026-06-28",
                "hours_per_week": 40,
                "categories": [
                    {
                        "name": "Personal",
                        "rank": 1,
                        "lists": [
                            {
                                "id": 1,
                                "name": "Chores",
                                "rank": 2,
                                "tasks": [
                                    {
                                        "key": "wash",
                                        "title": "Wash the demo towels",
                                        "type": "work",
                                        "est_minutes": 60,
                                        "est_source": "fixture",
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "name": "Studio",
                        "rank": 2,
                        "lists": [
                            {
                                "id": 2,
                                "name": "Boards",
                                "rank": 1,
                                "tasks": [
                                    {
                                        "key": "board",
                                        "title": "Mood board",
                                        "type": "work",
                                        "est_minutes": 60,
                                        "est_source": "fixture",
                                        "plan_later": True,
                                        "depends_on": ["wash"],
                                    }
                                ],
                            }
                        ],
                    },
                ],
            },
        )
        self.assertEqual(status, 200, saved)
        wash = next(task for task in saved["tasks"] if task["title"] == "Wash the demo towels")
        board = next(task for task in saved["tasks"] if task["title"] == "Mood board")
        status, _type, generated = _invoke(
            self.router,
            "POST",
            "/api/plan/generate",
            self.config,
            {"intake_id": "studio"},
        )
        self.assertEqual(status, 200, generated)
        wash_items = [item for item in generated["items"] if item["task_id"] == wash["id"]]
        board_items = [item for item in generated["items"] if item["task_id"] == board["id"]]
        later_items = [item for item in generated["items"] if item["title"] == "Plan later"]
        self.assertTrue(wash_items)
        self.assertTrue(board_items)
        self.assertTrue(later_items)
        self.assertTrue(all(item["category_rank"] == 1 and item["goal_rank"] == 2 for item in wash_items))
        self.assertTrue(all(item["depends_on"] == [] for item in wash_items))
        self.assertTrue(all(item["category_rank"] == 2 and item["goal_rank"] == 1 for item in board_items))
        self.assertTrue(all(item["category_rank"] == 2 and item["goal_rank"] == 1 for item in later_items))
        later_ids = {item["task_id"] for item in later_items}
        self.assertEqual(len(later_ids), 1)
        placeholder_id = later_ids.pop()
        self.assertTrue(all(item["depends_on"] == [wash["id"]] for item in later_items))
        self.assertTrue(all(item["depends_on"] == [wash["id"], placeholder_id] for item in board_items))
        listed, _type, page = _invoke(
            self.router,
            "GET",
            "/api/plan/items?from=2026-06-01&to=2026-06-28&intake_id=studio",
            self.config,
        )
        self.assertEqual(listed, 200)
        listed_board = next(item for item in page["items"] if item["task_id"] == board["id"])
        self.assertEqual(listed_board["depends_on"], [wash["id"], placeholder_id])
        self.assertEqual(listed_board["category_rank"], 2)
        self.assertEqual(listed_board["goal_rank"], 1)
        status, _type, patched = _invoke(
            self.router,
            "PATCH",
            f"/api/plan/items/{listed_board['id']}",
            self.config,
            {
                "base_version": listed_board["version"],
                "start": wash_items[0]["start"],
                "end": wash_items[0]["end"],
            },
        )
        self.assertEqual(status, 200, patched)
        self.assertEqual(patched["item"]["depends_on"], [wash["id"], placeholder_id])
        self.assertEqual(patched["item"]["category_rank"], 2)
        self.assertEqual(patched["item"]["goal_rank"], 1)
        self.assertTrue(patched["conflicts"])
        self.assertTrue(any(str(wash["id"]) in reason for reason in patched["conflicts"]))

    def test_inbox_links_the_task_to_the_note(self) -> None:
        status, _type, created = _invoke(
            self.router,
            "POST",
            "/api/grimoire/inbox",
            self.config,
            {
                "intake_id": "house",
                "items": [
                    {
                        "kind": "Dump",
                        "text": "Brain dump: buy demo soap for the chore list.",
                        "tasks": [
                            {
                                "key": "soap",
                                "title": "Buy demo soap",
                                "type": "work",
                                "est_minutes": 20,
                                "est_source": "fixture",
                                "category": "Personal",
                                "list": "Chores",
                                "goal_rank": 1,
                            }
                        ],
                    }
                ],
            },
        )
        self.assertEqual(status, 201, created)
        note = created["notes"][0]
        self.assertEqual(note["kind"], "Dump")
        self.assertEqual(len(note["tasks"]), 1)
        self.assertEqual(note["tasks"][0]["source_note"], note["id"])
        self.assertEqual(note["tasks"][0]["title"], "Buy demo soap")
        self.assertEqual(created["tasks"][0]["source_note"], note["id"])
        status, _type, loaded = _invoke(self.router, "GET", "/api/grimoire/inbox", self.config)
        self.assertEqual(status, 200)
        self.assertEqual(loaded["notes"][0]["id"], note["id"])
        self.assertEqual(loaded["tasks"][0]["source_note"], note["id"])
        status, _type, intake = _invoke(self.router, "GET", "/api/intake/house", self.config)
        self.assertEqual(status, 200)
        chores = intake["categories"][0]["lists"][0]
        self.assertEqual(intake["categories"][0]["name"], "Personal")
        self.assertEqual(chores["name"], "Chores")
        self.assertEqual(chores["tasks"][0]["source_note"], note["id"])

    def test_a_scroll_links_to_a_planning_task(self) -> None:
        status, _type, saved = _invoke(
            self.router,
            "PUT",
            "/api/intake/studio",
            self.config,
            {
                "intake_date": "2026-06-01",
                "horizon_end": "2026-06-28",
                "hours_per_week": 20,
                "categories": [
                    {
                        "name": "Studio",
                        "rank": 1,
                        "lists": [
                            {
                                "name": "Boards",
                                "tasks": [
                                    {
                                        "title": "Mood board",
                                        "type": "planning",
                                        "est_minutes": 90,
                                        "refs": ["shelf-a"],
                                        "session_hours": 1.5,
                                        "span_days": 5,
                                        "wait_for": "client picks a palette",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        )
        self.assertEqual(status, 200, saved)
        task = next(item for item in saved["tasks"] if item["title"] == "Mood board")
        self.assertEqual(task["session_hours"], 1.5)
        self.assertEqual(task["span_days"], 5)
        self.assertEqual(task["wait_for"], "client picks a palette")
        posted, _type, created = _invoke(
            self.router,
            "POST",
            "/api/grimoire/inbox",
            self.config,
            {
                "intake_id": "studio",
                "items": [
                    {
                        "id": "scroll-palette",
                        "kind": "Dump",
                        "text": "Palette note captured on day two.",
                        "task_id": task["id"],
                    }
                ],
            },
        )
        self.assertEqual(posted, 201, created)
        self.assertEqual(created["notes"][0]["tasks"][0]["id"], task["id"])
        self.assertIn("scroll-palette", created["notes"][0]["tasks"][0]["refs"])
        status, _type, generated = _invoke(
            self.router,
            "POST",
            "/api/plan/generate",
            self.config,
            {"intake_id": "studio"},
        )
        self.assertEqual(status, 200, generated)
        planning = [item for item in generated["items"] if item["task_id"] == task["id"] and not item["wait"]]
        gap = [item for item in generated["items"] if item["task_id"] == task["id"] and item["wait"]]
        self.assertEqual(len(planning), 5)
        self.assertTrue(all(item["hours"] == 1.5 for item in planning))
        self.assertTrue(all(item["refs"] == ["shelf-a", "scroll-palette"] for item in planning))
        self.assertEqual(len(gap), 1)
        self.assertEqual(gap[0]["notes"], "client picks a palette")
        self.assertEqual(gap[0]["hours"], 0)
        self.assertEqual(gap[0]["refs"], ["shelf-a", "scroll-palette"])

    def test_personal_chores_plan_later_wait_and_recur(self) -> None:
        document = {
            "intake_date": "2026-06-01",
            "horizon_end": "2026-06-28",
            "hours_per_week": 20,
            "categories": [
                {
                    "name": "Personal",
                    "rank": 1,
                    "lists": [
                        {
                            "name": "Chores",
                            "tasks": [
                                {
                                    "key": "water",
                                    "title": "Water the synthetic fern",
                                    "type": "work",
                                    "est_minutes": 30,
                                    "est_source": "fixture",
                                    "goal_rank": 1,
                                    "cost_items": [{"label": "demo plant food", "amount": 499, "currency": "USD"}],
                                    "refs": ["shelf-a"],
                                    "steps": [
                                        {
                                            "key": "dry",
                                            "title": "Let the soil rest",
                                            "kind": "wait",
                                            "wait_days": 2,
                                            "type": "work",
                                        },
                                        {
                                            "key": "next",
                                            "title": "Plan the next watering",
                                            "type": "work",
                                            "est_minutes": 45,
                                            "est_source": "fixture",
                                            "plan_later": True,
                                            "depends_on": ["dry"],
                                        },
                                    ],
                                },
                                {
                                    "key": "windows",
                                    "title": "Check the demo windows",
                                    "type": "recurring",
                                    "recur_rule": {
                                        "season_days": 7,
                                        "break_days": 0,
                                        "per_week": [1],
                                    },
                                    "est_minutes": 20,
                                    "est_source": "fixture",
                                },
                            ],
                        }
                    ],
                }
            ],
        }
        status, _type, saved = _invoke(self.router, "PUT", "/api/intake/house", self.config, document)
        self.assertEqual(status, 200, saved)
        fern = saved["categories"][0]["lists"][0]["tasks"][0]
        self.assertEqual(fern["steps"][0]["kind"], "wait")
        self.assertTrue(fern["steps"][1]["plan_later"])
        self.assertEqual(fern["cost_items"][0]["label"], "demo plant food")
        self.assertEqual(fern["refs"], ["shelf-a"])
        windows = saved["categories"][0]["lists"][0]["tasks"][1]
        self.assertEqual(windows["recur_rule"]["per_week"], [1])
        status, _type, generated = _invoke(
            self.router,
            "POST",
            "/api/plan/generate",
            self.config,
            {"intake_id": "house"},
        )
        self.assertEqual(status, 200, generated)
        titles = [item["title"] for item in generated["items"]]
        self.assertIn("Let the soil rest", titles)
        self.assertIn("Plan later", titles)
        self.assertTrue(any(item["wait"] for item in generated["items"]))
        self.assertTrue(any(item["title"] == "Check the demo windows" for item in generated["items"]))

    def test_generate_accepts_the_seance_body(self) -> None:
        _invoke(self.router, "PUT", "/api/intake/year-2026", self.config, INTAKE)
        status, _type, generated = _invoke(
            self.router,
            "POST",
            "/api/plan/generate",
            self.config,
            {
                "intake_id": "year-2026",
                "source": "seance",
                "model": "builtin",
                "estimates": [],
                "plan": {"months": []},
            },
        )
        self.assertEqual(status, 200, generated)
        self.assertEqual(generated["id"], "plan-year-2026")
        self.assertEqual(generated["status"], "generated")
        self.assertEqual(generated["source"], "seance")
        self.assertEqual(generated["model"], "builtin")
        self.assertTrue(generated["items"])
        wash = next(item for item in generated["items"] if item["title"] == "Wash the demo towels")
        self.assertEqual(wash["task_id"], next(task["id"] for task in _invoke(
            self.router, "GET", "/api/intake/year-2026", self.config
        )[2]["tasks"] if task["title"] == "Wash the demo towels"))


class RouterSpecificityTests(unittest.TestCase):
    def test_plan_items_is_not_the_export_file_route(self) -> None:
        router = build_router()
        self.assertIsInstance(router, Router)
        handler, params = router.lookup("GET", ["api", "plan", "items"])
        self.assertEqual(handler.__name__, "_handle_items")
        self.assertEqual(params, {})
        _handler, params = router.lookup("GET", ["api", "plan", "kit-2026.json"])
        self.assertEqual(params.get("plan_file"), "kit-2026.json")
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in router.routes]
        self.assertIn(("GET", "/api/ledger/purchases"), mounted)
        self.assertIn(("GET", "/api/habit-log"), mounted)
        self.assertIn(("GET", "/api/plan/{plan_file}"), mounted)
        self.assertEqual(mounted.count(("GET", "/api/plan/{plan_file}")), 1)

    def test_intake_path_is_registered_once(self) -> None:
        router = build_router()
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in router.routes]
        self.assertEqual(mounted.count(("GET", "/api/intake/{id}")), 1)
        self.assertEqual(mounted.count(("PUT", "/api/intake/{id}")), 1)
        with self.assertRaises(ValueError):
            router.add("GET", "/api/intake/{id}", lambda request: None)


if __name__ == "__main__":
    unittest.main()
