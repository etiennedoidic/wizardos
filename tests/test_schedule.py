"""Commitments, the day schedule, provenance, and the budget."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from core.devserver import build_server
from core.when_text import parse_when

INTAKE = {
    "intake_date": "2026-06-01",
    "horizon_end": "2026-06-07",
    "by": "agent",
    "waking_window": {"start": "07:00", "end": "22:00"},
    "week_template": {
        day: [{"start": "07:00", "end": "08:00", "label": "Chores", "kind": "chore"}]
        for day in ("mon", "tue", "wed", "thu", "fri")
    },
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
                            "type": "wait",
                            "kind": "wait",
                            "wait_for": "the client",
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


class ParserTests(unittest.TestCase):
    def test_common_patterns_and_unparsed_text(self) -> None:
        self.assertEqual(parse_when("weekdays 8-3")["rrule"], "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR")
        self.assertEqual(parse_when("weekdays 8-3")["start_time"], "08:00")
        self.assertEqual(parse_when("weekdays 8-3")["end_time"], "15:00")
        self.assertEqual(parse_when("8am-3pm weekdays")["end_time"], "15:00")
        self.assertEqual(parse_when("every Sat")["rrule"], "FREQ=WEEKLY;BYDAY=SA")
        self.assertIsNone(parse_when("every Sat")["start_time"])
        saturdays = parse_when("Saturdays 10-12")
        self.assertEqual(saturdays["start_time"], "10:00")
        self.assertEqual(saturdays["end_time"], "12:00")
        gym = parse_when("gym Mon Wed Fri 5-6pm")
        self.assertEqual(gym["rrule"], "FREQ=WEEKLY;BYDAY=MO,WE,FR")
        self.assertEqual(gym["start_time"], "17:00")
        birthday = parse_when("Mom's birthday March 4")
        self.assertEqual(birthday["rrule"], "FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=4")
        self.assertEqual(birthday["when_text"], "Mom's birthday March 4")
        mystery = parse_when("sometime next spring")
        self.assertIsNone(mystery["rrule"])
        self.assertTrue(mystery["unparsed"])
        self.assertEqual(mystery["when_text"], "sometime next spring")


class DevServerScheduleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="wos-schedule-"))
        self.static = self.root / "static"
        self.data = self.root / "data"
        self.static.mkdir()
        (self.static / "index.html").write_text("<p>synthetic</p>\n", encoding="utf-8")
        self.httpd = build_server("127.0.0.1", 0, self.static, self.data)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base = f"http://{host}:{port}"
        previous = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        self.addCleanup(self._stop, previous)

    def _stop(self, previous: str | None) -> None:
        if previous is None:
            os.environ.pop("WOS_AI", None)
        else:
            os.environ["WOS_AI"] = previous
        self.httpd.shutdown()
        self.httpd.server_close()
        store = getattr(self.httpd, "config", None)
        if store is not None:
            store.store.close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.root, ignore_errors=True)

    def test_week_resolution_provenance_and_budget(self) -> None:
        status, _type, saved = self._json("PUT", "/api/intake/house", INTAKE)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["by"], "llm_written")
        self.assertIsNone(saved["free_hours_per_week"])
        self.assertEqual(saved["computed_free_hours_per_week"], 62)
        self.assertIsNone(saved["resolution"])
        mystery = next(item for item in saved["commitments"] if item["title"] == "Mystery")
        self.assertIsNone(mystery["rrule"])
        self.assertTrue(mystery["unparsed"])
        self.assertEqual(mystery["when_text"], "sometime next spring")
        palm = next(task for task in saved["tasks"] if task["title"] == "Palmwizard")
        hold = next(task for task in saved["tasks"] if task["title"] == "Hold")
        self.assertEqual(hold["status"], "blocked")
        self.assertEqual(hold["reason"], "Waiting on the client")
        self.assertTrue(hold["wait"])
        self.assertEqual(hold["kind"], "wait")

        status, _type, day = self._json("GET", "/api/schedule/day?date=2026-06-01&intake_id=house")
        self.assertEqual(status, 200, day)
        timed = [block for block in day["blocks"] if block["start"]]
        self.assertEqual(
            [(block["title"], block["start"], block["end"]) for block in timed[:4]],
            [
                ("Chores", "07:00", "08:00"),
                ("Work", "08:00", "15:00"),
                ("Palmwizard", "15:00", "17:00"),
                ("Workout", "17:00", "18:00"),
            ],
        )
        wizard = timed[2]
        self.assertEqual(wizard["kind"], "work")
        self.assertEqual(wizard["task_id"], palm["id"])
        self.assertEqual([step["title"] for step in wizard["steps"]], ["Sketch", "Ink"])
        self.assertEqual([step["minutes"] for step in wizard["steps"]], [60, 60])

        status, _type, birthday = self._json("GET", "/api/schedule/day?date=2026-03-04&intake_id=house")
        self.assertEqual(status, 200, birthday)
        mom = next(block for block in birthday["blocks"] if block["title"] == "Mom's birthday")
        self.assertEqual(mom["kind"], "birthday")
        self.assertIsNone(mom["start"])
        self.assertIsNone(mom["end"])

        status, _type, generated = self._json("POST", "/api/plan/generate", {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        planned = next(item for item in generated["items"] if item["title"] == "Palmwizard")
        self.assertEqual(planned["sprint"]["start"], "2026-06-01")
        self.assertEqual(planned["sprint"]["days"], 1)
        self.assertEqual(planned["start_time"], "15:00")
        self.assertEqual(planned["end_time"], "17:00")
        status, _type, loaded = self._json("GET", "/api/intake/house")
        self.assertEqual(status, 200, loaded)
        loaded_palm = next(task for task in loaded["tasks"] if task["title"] == "Palmwizard")
        self.assertEqual(loaded_palm["sprint"]["start"], "2026-06-01")
        self.assertIn("hours", loaded_palm["sprint"])

        status, _type, action = self._json(
            "POST",
            "/api/llm_actions",
            {
                "intake_id": "house",
                "target": f"tasks/{palm['id']}",
                "field": "title",
                "after": "Palm wizard",
                "by": "llm_formatted",
                "base_version": loaded["version"],
            },
        )
        self.assertEqual(status, 200, action)
        self.assertEqual(action["action"]["before"], "Palmwizard")
        self.assertEqual(action["action"]["after"], "Palm wizard")
        self.assertEqual(action["action"]["by"], "llm_formatted")
        status, _type, undone = self._json("POST", f"/api/llm_actions/{action['action']['id']}/undo", {})
        self.assertEqual(status, 200, undone)
        self.assertEqual(
            next(task["title"] for task in undone["intake"]["tasks"] if task["id"] == palm["id"]),
            "Palmwizard",
        )
        status, _type, second = self._json(
            "POST",
            "/api/llm_actions",
            {
                "intake_id": "house",
                "target": f"tasks/{palm['id']}",
                "field": "title",
                "after": "Renamed",
                "by": "llm_written",
                "base_version": undone["intake"]["version"],
            },
        )
        self.assertEqual(status, 200, second)
        status, content_type, raw = self._raw("POST", f"/api/llm_actions/{action['action']['id']}/undo", b"{}")
        self.assertEqual(status, 409, raw)
        self.assertIn(b"target changed since", raw)

        sketch = next(task for task in saved["tasks"] if task["title"] == "Sketch")
        status, _type, rejected = self._json(
            "POST",
            f"/api/tasks/{palm['id']}/steps/{sketch['id']}/reject",
            {"intake_id": "house"},
        )
        self.assertEqual(status, 200, rejected)
        self.assertFalse(rejected["step"]["accepted"])
        self.assertIn("sketch", rejected["rejected_steps"])
        status, _type, added = self._json(
            "POST",
            f"/api/tasks/{palm['id']}/steps",
            {
                "intake_id": "house",
                "by": "llm_written",
                "steps": [{"title": "Sketch the board", "minutes": 15}, {"title": "  Sketch  ", "minutes": 15}],
            },
        )
        self.assertEqual(status, 200, added)
        self.assertEqual(added["added"], 1)
        self.assertEqual(added["skipped"], 1)

        current = self._json("GET", "/api/intake/house")[2]
        current["resolution"] = "week"
        current["base_version"] = current["version"]
        status, _type, weekly = self._json("PUT", "/api/intake/house", current)
        self.assertEqual(status, 200, weekly)
        self.assertEqual(weekly["resolution"], "week")
        status, _type, week = self._json("GET", "/api/schedule/week?start=2026-06-01&intake_id=house")
        self.assertEqual(status, 200, week)
        self.assertTrue(week["blocks"])
        self.assertTrue(all(block["start"] is None and block["end"] is None for block in week["blocks"]))
        self.assertTrue(any(block.get("bucket") == "2026-W23" for block in week["blocks"]))
        status, _type, generated = self._json("POST", "/api/plan/generate", {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        self.assertTrue(all(item["start_time"] is None and item["end_time"] is None for item in generated["items"]))
        self.assertTrue(any(item.get("bucket") == "2026-W23" for item in generated["items"]))

        month = self._json("GET", "/api/intake/house")[2]
        month["resolution"] = "month"
        month["base_version"] = month["version"]
        status, _type, monthly = self._json("PUT", "/api/intake/house", month)
        self.assertEqual(status, 200, monthly)
        status, _type, generated = self._json("POST", "/api/plan/generate", {"intake_id": "house"})
        self.assertTrue(any(item.get("bucket") == "2026-06" for item in generated["items"]))
        self.assertTrue(all(item["start_time"] is None for item in generated["items"]))

        status, _type, budget = self._json(
            "PUT",
            "/api/budget/house",
            {
                "savings_goals": [{"title": "Rainy day", "amount": 50000, "by_date": "2026-12-31"}],
                "investment_goals": [{"title": "Index fund", "amount": 100000, "by_date": "2027-01-01"}],
                "monthly_spending": [{"category": "Groceries", "amount": 20000}],
            },
        )
        self.assertEqual(status, 200, budget)
        self.assertEqual(budget["version"], 1)
        status, _type, stale = self._json(
            "PUT",
            "/api/budget/house",
            {"base_version": 0, "savings_goals": []},
        )
        self.assertEqual(status, 409, stale)
        status, _type, imported = self._json(
            "POST",
            "/api/budget/house/import-costs",
            {"intake_id": "house"},
        )
        self.assertEqual(status, 200, imported)
        self.assertGreaterEqual(imported["added"], 2)
        titles = {item["title"]: item for item in imported["budget"]["planned_purchases"]}
        self.assertEqual(titles["ink"]["amount"], 1200)
        self.assertEqual(titles["ink"]["task_id"], palm["id"])
        tape = next(item for item in imported["budget"]["planned_purchases"] if item["amount"] == 450)
        self.assertEqual(tape["task_id"], next(task["id"] for task in saved["tasks"] if task["title"] == "Label the tape"))
        status, _type, again = self._json(
            "POST",
            "/api/budget/house/import-costs",
            {"intake_id": "house"},
        )
        self.assertEqual(again["added"], 0)
        status, content_type, raw = self._raw("GET", "/api/budget/house.md")
        self.assertEqual(status, 200, raw)
        self.assertIn("text/markdown", content_type)
        text = raw.decode("utf-8")
        self.assertIn("# Budget house", text)
        self.assertIn("Rainy day", text)
        self.assertIn("ink", text)
        self.assertIn("Label the tape", text)
        self.assertIn("## Totals", text)
        status, _type, missing = self._json("GET", "/api/budget/missing")
        self.assertEqual(status, 404, missing)

    def _json(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        status, content_type, raw = self._raw(method, path, data, headers)
        if not raw:
            return status, content_type, None
        return status, content_type, json.loads(raw.decode("utf-8"))

    def _raw(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None):
        request = urllib.request.Request(
            self.base + path,
            data=data,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers.get("Content-Type", ""), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()


if __name__ == "__main__":
    unittest.main()
