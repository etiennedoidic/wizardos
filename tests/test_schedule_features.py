"""Focused checks for schedule, provenance, budget, and scroll suggestions."""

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
from core.when_text import compile_week_template, free_hours_per_week, parse_when

try:
    from tests.test_plan_export import _encode
except ImportError:
    from test_plan_export import _encode

os.environ.setdefault("WOS_AI", "off")


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")


def _chores():
    return {
        day: [{"start": "07:00", "end": "08:00", "label": "Chores", "kind": "chore"}]
        for day in WEEKDAYS
    }


HOUSE = {
    "intake_date": "2026-06-01",
    "horizon_end": "2026-06-07",
    "waking_window": {"start": "07:00", "end": "22:00"},
    "week_template": _chores(),
    "commitments": [
        {"title": "Work", "kind": "work", "when_text": "weekdays 8-3"},
        {"title": "Workout", "kind": "workout", "when_text": "gym Mon Wed Fri 5-6pm"},
        {"title": "Mom's birthday", "kind": "birthday", "when_text": "Mom's birthday March 4"},
        {"title": "Mystery", "kind": "other", "when_text": "sometime next spring"},
    ],
    "categories": [
        {
            "name": "Studio",
            "rank": 1,
            "lists": [
                {
                    "name": "Build",
                    "rank": 1,
                    "tasks": [
                        {
                            "title": "Palmwizard",
                            "type": "work",
                            "est_minutes": 120,
                            "est_source": "fixture",
                            "cost_items": [{"label": "ink", "amount": 1200, "currency": "USD"}],
                            "steps": [
                                {
                                    "title": "Sketch",
                                    "type": "work",
                                    "minutes": 60,
                                    "est_minutes": 60,
                                    "est_source": "fixture",
                                    "by": "llm_written",
                                },
                                {
                                    "title": "Ink",
                                    "type": "work",
                                    "minutes": 60,
                                    "est_minutes": 60,
                                    "est_source": "fixture",
                                },
                            ],
                        },
                        {
                            "title": "Hold",
                            "kind": "wait",
                            "wait_for": "the client",
                            "est_minutes": 0,
                            "est_source": "fixture",
                        },
                        {
                            "title": "Pause",
                            "type": "wait",
                            "wait_text": "parts",
                            "est_minutes": 0,
                            "est_source": "fixture",
                        },
                        {
                            "title": "Label the tape",
                            "type": "work",
                            "est_minutes": 30,
                            "est_source": "fixture",
                            "notes": "buy $4.50 tape",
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


def _invoke(router, method, target, config, body=None):
    parsed = urlsplit(target)
    parts = [unquote(piece) for piece in parsed.path.split("/") if piece]
    handler, params = router.lookup(method, parts)
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    request = _Request(method, parsed.path, parse_qs(parsed.query, keep_blank_values=True), raw, params, config)
    status, content_type, payload, _headers = _encode(handler(request))
    decoded = json.loads(payload.decode("utf-8")) if payload else None
    return status, content_type, decoded


class ParserTests(unittest.TestCase):
    def test_weekdays_8_to_3(self) -> None:
        parsed = parse_when("weekdays 8-3")
        self.assertEqual(parsed["rrule"], "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR")
        self.assertEqual(parsed["start_time"], "08:00")
        self.assertEqual(parsed["end_time"], "15:00")
        self.assertFalse(parsed["unparsed"])
        self.assertEqual(parsed["when_text"], "weekdays 8-3")

    def test_ampm_weekdays(self) -> None:
        parsed = parse_when("8am-3pm weekdays")
        self.assertEqual(parsed["rrule"], "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR")
        self.assertEqual(parsed["start_time"], "08:00")
        self.assertEqual(parsed["end_time"], "15:00")

    def test_every_saturday_has_no_clock(self) -> None:
        parsed = parse_when("every Sat")
        self.assertEqual(parsed["rrule"], "FREQ=WEEKLY;BYDAY=SA")
        self.assertIsNone(parsed["start_time"])
        self.assertIsNone(parsed["end_time"])
        self.assertFalse(parsed["unparsed"])

    def test_saturday_morning_range(self) -> None:
        parsed = parse_when("Saturdays 10-12")
        self.assertEqual(parsed["rrule"], "FREQ=WEEKLY;BYDAY=SA")
        self.assertEqual(parsed["start_time"], "10:00")
        self.assertEqual(parsed["end_time"], "12:00")

    def test_gym_mon_wed_fri(self) -> None:
        parsed = parse_when("gym Mon Wed Fri 5-6pm")
        self.assertEqual(parsed["rrule"], "FREQ=WEEKLY;BYDAY=MO,WE,FR")
        self.assertEqual(parsed["start_time"], "17:00")
        self.assertEqual(parsed["end_time"], "18:00")

    def test_birthday_is_yearly(self) -> None:
        parsed = parse_when("Mom's birthday March 4")
        self.assertEqual(parsed["rrule"], "FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=4")
        self.assertIsNone(parsed["date"])
        self.assertEqual(parsed["when_text"], "Mom's birthday March 4")
        self.assertFalse(parsed["unparsed"])

    def test_unknown_text_is_not_guessed(self) -> None:
        parsed = parse_when("sometime next spring")
        self.assertIsNone(parsed["rrule"])
        self.assertTrue(parsed["unparsed"])
        self.assertEqual(parsed["when_text"], "sometime next spring")

    def test_template_and_commitments_leave_62_free_hours(self) -> None:
        template = compile_week_template(_chores())
        commitments = [
            parse_when("weekdays 8-3"),
            parse_when("gym Mon Wed Fri 5-6pm"),
            parse_when("Mom's birthday March 4"),
            parse_when("sometime next spring"),
        ]
        free = free_hours_per_week(template, commitments, {"start": "07:00", "end": "22:00"})
        self.assertEqual(free, 62)


class ScheduleRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-features-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.config = _Config(self.dir)
        self.router = build_router()
        previous = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        self.addCleanup(self._restore_ai, previous)

    def _restore_ai(self, previous: str | None) -> None:
        if previous is None:
            os.environ.pop("WOS_AI", None)
        else:
            os.environ["WOS_AI"] = previous

    def _save(self, body=None, intake_id="house"):
        status, _type, saved = _invoke(self.router, "PUT", f"/api/intake/{intake_id}", self.config, body or HOUSE)
        self.assertEqual(status, 200, saved)
        return saved

    def test_day_blocks_put_commitments_before_the_task(self) -> None:
        saved = self._save()
        status, _type, day = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-06-01&intake_id=house", self.config
        )
        self.assertEqual(status, 200, day)
        self.assertFalse(day["free"])
        timed = [(block["title"], block["start"], block["end"], block["kind"]) for block in day["blocks"] if block["start"]]
        self.assertEqual(
            timed[:4],
            [
                ("Chores", "07:00", "08:00", "chore"),
                ("Work", "08:00", "15:00", "work"),
                ("Palmwizard", "15:00", "17:00", "work"),
                ("Workout", "17:00", "18:00", "workout"),
            ],
        )
        wizard = next(block for block in day["blocks"] if block["title"] == "Palmwizard")
        self.assertEqual([step["title"] for step in wizard["steps"]], ["Sketch", "Ink"])
        self.assertEqual(wizard["task_id"], next(task["id"] for task in saved["tasks"] if task["title"] == "Palmwizard"))

    def test_schedule_version_matches_the_intake_and_patches(self) -> None:
        saved = self._save()
        status, _type, day = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-06-01&intake_id=house", self.config
        )
        self.assertEqual(status, 200, day)
        status, _type, week = _invoke(
            self.router, "GET", "/api/schedule/week?start=2026-06-01&intake_id=house", self.config
        )
        self.assertEqual(status, 200, week)
        self.assertEqual(day["version"], saved["version"])
        self.assertEqual(week["version"], saved["version"])
        day_steps = [step for block in day["blocks"] for step in block["steps"]]
        week_steps = [step for block in week["blocks"] for step in block["steps"]]
        self.assertTrue(day_steps)
        self.assertTrue(week_steps)
        self.assertTrue(all(step["version"] == saved["version"] for step in day_steps))
        self.assertTrue(all(step["version"] == saved["version"] for step in week_steps))
        sketch = next(step for step in day_steps if step["title"] == "Sketch")
        palm = next(block for block in day["blocks"] if block["title"] == "Palmwizard")
        status, _type, patched = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{palm['task_id']}/steps/{sketch['id']}",
            self.config,
            {"done": True, "intake_id": "house", "base_version": sketch["version"]},
        )
        self.assertEqual(status, 200, patched)
        self.assertTrue(patched["step"]["done"])
        status, _type, stale = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{palm['task_id']}/steps/{sketch['id']}",
            self.config,
            {"title": "Outlined", "intake_id": "house", "base_version": day["version"]},
        )
        self.assertEqual(status, 409, stale)
        loaded = _invoke(self.router, "GET", "/api/intake/house", self.config)[2]
        self.assertEqual(
            next(task["title"] for task in loaded["tasks"] if task["id"] == sketch["id"]),
            "Sketch",
        )

    def test_birthday_is_on_march_4_and_mystery_stays_unparsed(self) -> None:
        saved = self._save()
        mystery = next(item for item in saved["commitments"] if item["title"] == "Mystery")
        self.assertIsNone(mystery["rrule"])
        self.assertTrue(mystery["unparsed"])
        status, _type, day = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-03-04&intake_id=house", self.config
        )
        self.assertEqual(status, 200, day)
        birthday = next(block for block in day["blocks"] if block["title"] == "Mom's birthday")
        self.assertEqual(birthday["kind"], "birthday")
        self.assertIsNone(birthday["start"])

    def test_week_route_covers_seven_days(self) -> None:
        self._save()
        status, _type, week = _invoke(
            self.router, "GET", "/api/schedule/week?start=2026-06-01&intake_id=house", self.config
        )
        self.assertEqual(status, 200, week)
        self.assertEqual(week["dates"], [
            "2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04",
            "2026-06-05", "2026-06-06", "2026-06-07",
        ])
        monday = [block for block in week["blocks"] if block.get("date") == "2026-06-01" and block["start"]]
        self.assertEqual([block["title"] for block in monday[:4]], ["Chores", "Work", "Palmwizard", "Workout"])

    def test_week_resolution_drops_clock_times(self) -> None:
        self._save()
        current = _invoke(self.router, "GET", "/api/intake/house", self.config)[2]
        current["resolution"] = "week"
        current["base_version"] = current["version"]
        status, _type, saved = _invoke(self.router, "PUT", "/api/intake/house", self.config, current)
        self.assertEqual(status, 200, saved)
        status, _type, week = _invoke(
            self.router, "GET", "/api/schedule/week?start=2026-06-01&intake_id=house", self.config
        )
        self.assertEqual(week["resolution"], "week")
        self.assertTrue(week["blocks"])
        self.assertTrue(all(block["start"] is None and block["end"] is None for block in week["blocks"]))
        self.assertTrue(all(block.get("bucket") == "2026-W23" for block in week["blocks"]))
        status, _type, generated = _invoke(self.router, "POST", "/api/plan/generate", self.config, {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        self.assertTrue(generated["items"])
        self.assertTrue(all(item["start_time"] is None and item["end_time"] is None for item in generated["items"]))
        self.assertTrue(any(item.get("bucket") == "2026-W23" for item in generated["items"]))

    def test_month_resolution_groups_by_month(self) -> None:
        self._save()
        current = _invoke(self.router, "GET", "/api/intake/house", self.config)[2]
        current["resolution"] = "month"
        current["base_version"] = current["version"]
        status, _type, saved = _invoke(self.router, "PUT", "/api/intake/house", self.config, current)
        self.assertEqual(status, 200, saved)
        status, _type, generated = _invoke(self.router, "POST", "/api/plan/generate", self.config, {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        self.assertTrue(all(item["start_time"] is None for item in generated["items"]))
        self.assertTrue(any(item.get("bucket") == "2026-06" for item in generated["items"]))

    def test_free_day_keeps_commitments_and_moves_the_task(self) -> None:
        saved = self._save()
        status, _type, marked = _invoke(
            self.router,
            "POST",
            "/api/schedule/day",
            self.config,
            {"date": "2026-06-01", "free": True, "intake_id": "house", "base_version": saved["version"]},
        )
        self.assertEqual(status, 200, marked)
        self.assertTrue(marked["free"])
        titles = [block["title"] for block in marked["blocks"]]
        self.assertIn("Chores", titles)
        self.assertIn("Work", titles)
        self.assertIn("Workout", titles)
        self.assertNotIn("Palmwizard", titles)
        status, _type, tuesday = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-06-02&intake_id=house", self.config
        )
        self.assertEqual(status, 200, tuesday)
        self.assertFalse(tuesday["free"])
        wizard = next(block for block in tuesday["blocks"] if block["title"] == "Palmwizard")
        self.assertEqual(wizard["start"], "15:00")
        self.assertEqual(wizard["end"], "17:00")
        status, _type, stale = _invoke(
            self.router,
            "POST",
            "/api/schedule/day",
            self.config,
            {"date": "2026-06-02", "free": True, "intake_id": "house", "base_version": saved["version"]},
        )
        self.assertEqual(status, 409, stale)
        status, _type, still = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-06-02&intake_id=house", self.config
        )
        self.assertFalse(still["free"])
        self.assertTrue(any(block["title"] == "Palmwizard" for block in still["blocks"]))
        status, _type, cleared = _invoke(
            self.router,
            "POST",
            "/api/schedule/day",
            self.config,
            {"date": "2026-06-01", "free": False, "intake_id": "house"},
        )
        self.assertEqual(status, 200, cleared)
        self.assertFalse(cleared["free"])
        self.assertTrue(any(block["title"] == "Palmwizard" for block in cleared["blocks"]))

    def test_wait_inputs_are_blocked_with_a_reason(self) -> None:
        saved = self._save()
        hold = next(task for task in saved["tasks"] if task["title"] == "Hold")
        pause = next(task for task in saved["tasks"] if task["title"] == "Pause")
        self.assertEqual(hold["status"], "blocked")
        self.assertEqual(hold["reason"], "Waiting on the client")
        self.assertTrue(hold["wait"])
        self.assertEqual(hold["kind"], "wait")
        self.assertEqual(hold["type"], "wait")
        self.assertEqual(pause["status"], "blocked")
        self.assertEqual(pause["reason"], "Waiting on parts")
        self.assertTrue(pause["wait"])
        self.assertEqual(pause["kind"], "wait")

    def test_sprint_is_on_the_task_and_the_plan_item(self) -> None:
        self._save()
        status, _type, generated = _invoke(self.router, "POST", "/api/plan/generate", self.config, {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        planned = next(item for item in generated["items"] if item["title"] == "Palmwizard")
        self.assertEqual(planned["sprint"]["start"], "2026-06-01")
        self.assertEqual(planned["sprint"]["end"], "2026-06-01")
        self.assertEqual(planned["sprint"]["days"], 1)
        self.assertGreater(planned["sprint"]["hours"], 0)
        self.assertEqual(planned["start_time"], "15:00")
        loaded = _invoke(self.router, "GET", "/api/intake/house", self.config)[2]
        task = next(item for item in loaded["tasks"] if item["title"] == "Palmwizard")
        self.assertEqual(task["sprint"]["start"], "2026-06-01")
        self.assertEqual(task["sprint"]["days"], 1)


    def test_client_commitment_fields_are_kept(self) -> None:
        status, _type, saved = _invoke(
            self.router,
            "PUT",
            "/api/intake/kept",
            self.config,
            {
                "intake_date": "2026-06-01",
                "commitments": [
                    {
                        "title": "Work",
                        "kind": "work",
                        "when_text": "weekdays 8-3",
                        "rrule": "FREQ=DAILY",
                        "start_time": "09:00",
                        "date": "2026-01-02",
                    },
                    {
                        "title": "Blank rule",
                        "kind": "other",
                        "when_text": "weekdays 8-3",
                        "rrule": None,
                    },
                    {
                        "title": "Mystery",
                        "kind": "other",
                        "when_text": "sometime next spring",
                    },
                ],
            },
        )
        self.assertEqual(status, 200, saved)
        work = next(item for item in saved["commitments"] if item["title"] == "Work")
        self.assertEqual(work["rrule"], "FREQ=DAILY")
        self.assertEqual(work["start_time"], "09:00")
        self.assertEqual(work["end_time"], "15:00")
        self.assertEqual(work["date"], "2026-01-02")
        self.assertEqual(work["when_text"], "weekdays 8-3")
        self.assertFalse(work["unparsed"])
        blank = next(item for item in saved["commitments"] if item["title"] == "Blank rule")
        self.assertIsNone(blank["rrule"])
        self.assertTrue(blank["unparsed"])
        self.assertEqual(blank["start_time"], "08:00")
        self.assertEqual(blank["end_time"], "15:00")
        mystery = next(item for item in saved["commitments"] if item["title"] == "Mystery")
        self.assertIsNone(mystery["rrule"])
        self.assertTrue(mystery["unparsed"])
        self.assertIsNone(mystery["start_time"])
        self.assertEqual(mystery["when_text"], "sometime next spring")

    def test_stated_free_hours_win_over_the_computed_week(self) -> None:
        from core.schedule_api import planning_hours

        body = {
            "intake_date": "2026-06-01",
            "waking_window": {"start": "07:00", "end": "22:00"},
            "week_template": _chores(),
            "commitments": [{"title": "Work", "kind": "work", "when_text": "weekdays 8-3"}],
            "free_hours_per_week": 10,
        }
        status, _type, saved = _invoke(self.router, "PUT", "/api/intake/hours", self.config, body)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["free_hours_per_week"], 10)
        self.assertEqual(saved["computed_free_hours_per_week"], 65)
        self.assertEqual(planning_hours(saved), 10.0)
        plain = dict(body)
        del plain["free_hours_per_week"]
        status, _type, open_week = _invoke(self.router, "PUT", "/api/intake/open-week", self.config, plain)
        self.assertEqual(status, 200, open_week)
        self.assertIsNone(open_week["free_hours_per_week"])
        self.assertEqual(open_week["computed_free_hours_per_week"], 65)
        self.assertEqual(planning_hours(open_week), 65.0)

    def test_null_resolution_stays_unset_until_a_read(self) -> None:
        status, _type, saved = _invoke(
            self.router,
            "PUT",
            "/api/intake/coarse",
            self.config,
            {"intake_date": "2026-06-01", "horizon_end": "2026-06-07", "resolution": None},
        )
        self.assertEqual(status, 200, saved)
        self.assertIsNone(saved["resolution"])
        status, _type, day = _invoke(
            self.router, "GET", "/api/schedule/day?date=2026-06-01&intake_id=coarse", self.config
        )
        self.assertEqual(status, 200, day)
        self.assertEqual(day["resolution"], "hour")
        loaded = _invoke(self.router, "GET", "/api/intake/coarse", self.config)[2]
        self.assertIsNone(loaded["resolution"])
        loaded["resolution"] = "week"
        loaded["base_version"] = loaded["version"]
        status, _type, weekly = _invoke(self.router, "PUT", "/api/intake/coarse", self.config, loaded)
        self.assertEqual(status, 200, weekly)
        self.assertEqual(weekly["resolution"], "week")


class ProvenanceRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-provenance-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.config = _Config(self.dir)
        self.router = build_router()
        os.environ["WOS_AI"] = "off"
        status, _type, self.saved = _invoke(self.router, "PUT", "/api/intake/house", self.config, HOUSE)
        self.assertEqual(status, 200, self.saved)
        self.palm = next(task for task in self.saved["tasks"] if task["title"] == "Palmwizard")
        self.sketch = next(task for task in self.saved["tasks"] if task["title"] == "Sketch")

    def test_llm_actions_list_is_newest_first_and_filterable(self) -> None:
        first = self._rename("Palm wizard", self.saved["version"])
        second = self._rename("Renamed", first["intake"]["version"])
        status, _type, page = _invoke(self.router, "GET", "/api/llm_actions?limit=1", self.config)
        self.assertEqual(status, 200, page)
        self.assertEqual(page["limit"], 1)
        self.assertEqual([item["id"] for item in page["actions"]], [second["action"]["id"]])
        self.assertEqual(page["actions"][0]["intake_id"], "house")
        status, _type, matched = _invoke(
            self.router,
            "GET",
            f"/api/llm_actions?target=tasks/{self.palm['id']}&intake_id=house",
            self.config,
        )
        self.assertEqual(status, 200, matched)
        self.assertEqual([item["id"] for item in matched["actions"]], [second["action"]["id"], first["action"]["id"]])
        status, _type, other = _invoke(self.router, "GET", "/api/llm_actions?intake_id=other", self.config)
        self.assertEqual(other["actions"], [])
        status, _type, bad = _invoke(self.router, "GET", "/api/llm_actions?limit=0", self.config)
        self.assertEqual(status, 400, bad)

    def test_undo_conflicts_when_the_field_changed(self) -> None:
        first = self._rename("Palm wizard", self.saved["version"])
        status, _type, undone = _invoke(
            self.router, "POST", f"/api/llm_actions/{first['action']['id']}/undo", self.config, {}
        )
        self.assertEqual(status, 200, undone)
        self.assertEqual(
            next(task["title"] for task in undone["intake"]["tasks"] if task["id"] == self.palm["id"]),
            "Palmwizard",
        )
        second = self._rename("Renamed", undone["intake"]["version"])
        status, _type, stale = _invoke(
            self.router, "POST", f"/api/llm_actions/{first['action']['id']}/undo", self.config, {}
        )
        self.assertEqual(status, 409, stale)
        self.assertIn("target changed since", stale["message"])
        self.assertEqual(second["action"]["after"], "Renamed")

    def test_rejected_step_is_not_suggested_again(self) -> None:
        status, _type, rejected = _invoke(
            self.router,
            "POST",
            f"/api/tasks/{self.palm['id']}/steps/{self.sketch['id']}/reject",
            self.config,
            {"intake_id": "house"},
        )
        self.assertEqual(status, 200, rejected)
        self.assertFalse(rejected["step"]["accepted"])
        self.assertIn("sketch", rejected["rejected_steps"])
        status, _type, added = _invoke(
            self.router,
            "POST",
            f"/api/tasks/{self.palm['id']}/steps",
            self.config,
            {
                "intake_id": "house",
                "by": "llm_written",
                "steps": [
                    {"title": "Sketch the board", "minutes": 15},
                    {"title": "  Sketch  ", "minutes": 15},
                ],
            },
        )
        self.assertEqual(status, 200, added)
        self.assertEqual(added["added"], 1)
        self.assertEqual(added["skipped"], 1)
        titles = [task["title"] for task in added["intake"]["tasks"]]
        self.assertIn("Sketch the board", titles)
        self.assertEqual(titles.count("Sketch"), 1)

    def test_step_patch_requires_a_fresh_base_version_and_marks_human(self) -> None:
        status, _type, missing = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{self.palm['id']}/steps/{self.sketch['id']}",
            self.config,
            {"title": "Outline", "intake_id": "house"},
        )
        self.assertEqual(status, 400, missing)
        self.assertIn("base_version", missing["message"])
        status, _type, stale = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{self.palm['id']}/steps/{self.sketch['id']}",
            self.config,
            {"title": "Outline", "minutes": 15, "done": True, "intake_id": "house", "base_version": 99},
        )
        self.assertEqual(status, 409, stale)
        loaded = _invoke(self.router, "GET", "/api/intake/house", self.config)[2]
        unchanged = next(task for task in loaded["tasks"] if task["id"] == self.sketch["id"])
        self.assertEqual(unchanged["title"], "Sketch")
        self.assertEqual(unchanged["by"], "llm_written")
        status, _type, patched = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{self.palm['id']}/steps/{self.sketch['id']}",
            self.config,
            {
                "title": "Outline",
                "minutes": 15,
                "done": True,
                "intake_id": "house",
                "base_version": loaded["version"],
            },
        )
        self.assertEqual(status, 200, patched)
        self.assertEqual(patched["step"]["title"], "Outline")
        self.assertEqual(patched["step"]["by"], "human")
        self.assertEqual(patched["step"]["minutes"], 15)
        self.assertTrue(patched["step"]["done"])
        status, _type, explicit = _invoke(
            self.router,
            "PATCH",
            f"/api/tasks/{self.palm['id']}/steps/{self.sketch['id']}",
            self.config,
            {
                "title": "Outline again",
                "by": "llm_formatted",
                "intake_id": "house",
                "base_version": patched["intake"]["version"],
            },
        )
        self.assertEqual(status, 200, explicit)
        self.assertEqual(explicit["step"]["by"], "llm_formatted")

    def _rename(self, title: str, version: int) -> dict:
        status, _type, action = _invoke(
            self.router,
            "POST",
            "/api/llm_actions",
            self.config,
            {
                "intake_id": "house",
                "target": f"tasks/{self.palm['id']}",
                "field": "title",
                "after": title,
                "by": "llm_written",
                "base_version": version,
            },
        )
        self.assertEqual(status, 200, action)
        return action


class BudgetRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-budget-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.config = _Config(self.dir)
        self.router = build_router()
        os.environ["WOS_AI"] = "off"
        status, _type, saved = _invoke(self.router, "PUT", "/api/intake/house", self.config, HOUSE)
        self.assertEqual(status, 200, saved)
        self.palm_id = next(task["id"] for task in saved["tasks"] if task["title"] == "Palmwizard")

    def test_stale_budget_put_does_not_write(self) -> None:
        status, _type, created = _invoke(
            self.router,
            "PUT",
            "/api/budget/house",
            self.config,
            {"savings_goals": [{"title": "Rainy day", "amount": 50000, "by_date": "2026-12-31"}]},
        )
        self.assertEqual(status, 200, created)
        self.assertEqual(created["version"], 1)
        status, _type, stale = _invoke(
            self.router,
            "PUT",
            "/api/budget/house",
            self.config,
            {"base_version": 0, "savings_goals": []},
        )
        self.assertEqual(status, 409, stale)
        status, _type, loaded = _invoke(self.router, "GET", "/api/budget/house", self.config)
        self.assertEqual(loaded["version"], 1)
        self.assertEqual(loaded["savings_goals"][0]["title"], "Rainy day")

    def test_cost_import_is_idempotent(self) -> None:
        _invoke(
            self.router,
            "PUT",
            "/api/budget/house",
            self.config,
            {"monthly_spending": [{"category": "Groceries", "amount": 20000}]},
        )
        status, _type, imported = _invoke(
            self.router, "POST", "/api/budget/house/import-costs", self.config, {"intake_id": "house"}
        )
        self.assertEqual(status, 200, imported)
        self.assertGreaterEqual(imported["added"], 2)
        ink = next(item for item in imported["budget"]["planned_purchases"] if item["title"] == "ink")
        self.assertEqual(ink["amount"], 1200)
        self.assertEqual(ink["task_id"], self.palm_id)
        tape = next(item for item in imported["budget"]["planned_purchases"] if item["amount"] == 450)
        self.assertEqual(tape["title"], "buy")
        status, _type, again = _invoke(
            self.router, "POST", "/api/budget/house/import-costs", self.config, {"intake_id": "house"}
        )
        self.assertEqual(again["added"], 0)
        self.assertEqual(len(again["budget"]["planned_purchases"]), len(imported["budget"]["planned_purchases"]))

    def test_budget_markdown_lists_goals_and_totals(self) -> None:
        _invoke(
            self.router,
            "PUT",
            "/api/budget/house",
            self.config,
            {
                "savings_goals": [{"title": "Rainy day", "amount": 50000, "by_date": "2026-12-31"}],
                "investment_goals": [{"title": "Index fund", "amount": 100000, "by_date": "2027-01-01"}],
                "monthly_spending": [{"category": "Groceries", "amount": 20000}],
            },
        )
        _invoke(self.router, "POST", "/api/budget/house/import-costs", self.config, {"intake_id": "house"})
        status, content_type, payload, _headers = _encode(
            self.router.lookup("GET", ["api", "budget", "house.md"])[0](
                _Request("GET", "/api/budget/house.md", {}, b"", {"id": "house.md"}, self.config)
            )
        )
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", content_type)
        text = payload.decode("utf-8")
        self.assertIn("# Budget house", text)
        self.assertIn("Rainy day", text)
        self.assertIn("ink", text)
        self.assertIn("Palmwizard", text)
        self.assertIn("## Totals", text)
        self.assertIn("$16.50", text)
        status, _type, missing = _invoke(self.router, "GET", "/api/budget/missing", self.config)
        self.assertEqual(status, 404, missing)

    def test_optional_dates_and_money_use_the_row_currency(self) -> None:
        status, _type, saved = _invoke(
            self.router,
            "PUT",
            "/api/budget/cash",
            self.config,
            {
                "savings_goals": [{"title": "Rainy day", "amount": 12345}],
                "investment_goals": [
                    {
                        "title": "Fund",
                        "amount": 100,
                        "id": "inv-1",
                        "currency": "EUR",
                        "task_ref": "goal:1",
                    }
                ],
                "planned_purchases": [{"title": "Ink", "amount": 1200, "id": 7, "task_ref": "task:ink"}],
            },
        )
        self.assertEqual(status, 200, saved)
        rainy = saved["savings_goals"][0]
        self.assertIsNone(rainy["by_date"])
        self.assertIsNone(rainy["id"])
        self.assertEqual(rainy["currency"], "USD")
        self.assertIsNone(rainy["task_ref"])
        fund = saved["investment_goals"][0]
        self.assertEqual(fund["id"], "inv-1")
        self.assertEqual(fund["currency"], "EUR")
        self.assertEqual(fund["task_ref"], "goal:1")
        self.assertIsNone(fund["by_date"])
        ink = saved["planned_purchases"][0]
        self.assertEqual(ink["id"], 7)
        self.assertEqual(ink["currency"], "USD")
        self.assertEqual(ink["task_ref"], "task:ink")
        status, content_type, payload, _headers = _encode(
            self.router.lookup("GET", ["api", "budget", "cash.md"])[0](
                _Request("GET", "/api/budget/cash.md", {}, b"", {"id": "cash.md"}, self.config)
            )
        )
        self.assertEqual(status, 200)
        self.assertIn("text/markdown", content_type)
        text = payload.decode("utf-8")
        self.assertIn("Rainy day — $123.45", text)
        self.assertIn("Fund — €1.00", text)
        self.assertIn("Ink — $12.00", text)


class ScrollSuggestHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="wos-scroll-"))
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
        sys.modules.pop("core.scroll_suggest", None)

    def test_inbox_is_registered_once(self) -> None:
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        self.assertEqual(mounted.count(("POST", "/api/grimoire/inbox")), 1)
        self.assertEqual(mounted.count(("GET", "/api/grimoire/inbox")), 1)

    def test_missing_scroll_suggest_leaves_the_bundle_unchanged(self) -> None:
        sys.modules.pop("core.scroll_suggest", None)
        status, _type, created = self._dump()
        self.assertEqual(status, 201, created)
        self.assertIn("notes", created)
        self.assertNotIn("suggestions", created)
        self.assertEqual(os.environ["WOS_AI"], "off")

    def test_stub_scroll_suggest_is_called_with_the_stored_note(self) -> None:
        calls = []

        def with_suggestions(bundle, text, context=None, secret=""):
            calls.append(
                {
                    "text": text,
                    "context": context,
                    "secret": secret,
                    "ai": os.environ.get("WOS_AI"),
                    "note_ids": [note["id"] for note in bundle["notes"]],
                }
            )
            merged = dict(bundle)
            merged["suggestions"] = [{"kind": "pin", "label": "Pin this to the week", "by": "llm_written"}]
            return merged

        module = types.ModuleType("core.scroll_suggest")
        module.with_suggestions = with_suggestions
        sys.modules["core.scroll_suggest"] = module
        status, _type, created = self._dump()
        self.assertEqual(status, 201, created)
        self.assertEqual(created["suggestions"][0]["kind"], "pin")
        self.assertEqual(calls[0]["text"], "Todo this week\n- mend the gate")
        self.assertEqual(calls[0]["context"]["intake_id"], "house")
        self.assertEqual(calls[0]["context"]["note_id"], calls[0]["note_ids"][0])
        self.assertEqual(calls[0]["ai"], "off")
        self.assertEqual(calls[0]["secret"], "")
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        self.assertEqual(mounted.count(("POST", "/api/grimoire/inbox")), 1)

    def _dump(self):
        return _invoke(
            self.router,
            "POST",
            "/api/grimoire/inbox",
            self.config,
            {"intake_id": "house", "kind": "Dump", "text": "Todo this week\n- mend the gate"},
        )


if __name__ == "__main__":
    unittest.main()
