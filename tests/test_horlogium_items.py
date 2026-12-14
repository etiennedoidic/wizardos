"""Stand-in plan items: range query, PATCH, conflicts, week bounds, fallback.

``core.plan_items`` is a stand-in for Peon #3. These tests are the contract
the views build against. ``plan.js`` copies the date and conflict rules.
"""

import json
import sys
import threading
import unittest
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.horlogium import document_decision, serve  # noqa: E402
from core.plan_items import (  # noqa: E402
    CATEGORY_RANK,
    DAY_CAPACITY_HOURS,
    conflict_note,
    day_conflicts,
    move_span,
    move_to_week,
    week_bounds,
)

UI = ROOT / "apps" / "horlogium" / "ui"

SPAN = {
    "rows": [
        {
            "task_id": 1,
            "title": "In December",
            "category": "shop",
            "type": "work",
            "start": "2026-12-01",
            "end": "2026-12-10",
            "hours": 4,
        },
        {
            "task_id": 2,
            "title": "Across the year",
            "category": "study",
            "type": "sprint",
            "start": "2026-12-28",
            "end": "2027-01-08",
            "hours": 12,
            "h_per_week": 6,
        },
    ]
}

TIED = {
    "rows": [
        {
            "task_id": 1,
            "title": "Bench",
            "category": "shop",
            "type": "work",
            "start": "2026-12-31",
            "end": "2026-12-31",
            "hours": 2,
            "goal_rank": 1,
        },
        {
            "task_id": 2,
            "title": "Books",
            "category": "money",
            "type": "work",
            "start": "2026-12-31",
            "end": "2026-12-31",
            "hours": 2,
            "goal_rank": 1,
        },
        {
            "task_id": 3,
            "title": "Later goal",
            "category": "shop",
            "type": "work",
            "start": "2026-12-31",
            "end": "2026-12-31",
            "hours": 2,
            "goal_rank": 2,
        },
    ]
}


def _item(item_id, title, category, hours, goal_rank=None, rank=0, done=False, day="2026-12-31"):
    category_rank = CATEGORY_RANK.get(category, 100)
    return {
        "id": item_id,
        "title": title,
        "category": category,
        "category_rank": category_rank,
        "goal_rank": category_rank if goal_rank is None else goal_rank,
        "type": "work",
        "start": day,
        "end": day,
        "hours": hours,
        "h_per_week": None,
        "done": done,
        "rank": rank,
    }


class DateMathTest(unittest.TestCase):
    def test_week_bounds_cross_the_year(self):
        # 14 Dec 2026 is a Monday, so 31 Dec is a Thursday and 1 Jan 2027
        # is a Friday. That week still starts on 28 Dec 2026.
        self.assertEqual(date(2026, 12, 14).weekday(), 0)
        self.assertEqual(date(2026, 12, 31).weekday(), 3)
        self.assertEqual(date(2027, 1, 1).weekday(), 4)
        self.assertEqual(week_bounds(date(2026, 12, 14)), (date(2026, 12, 14), date(2026, 12, 20)))
        self.assertEqual(week_bounds(date(2026, 12, 31)), (date(2026, 12, 28), date(2027, 1, 3)))
        self.assertEqual(week_bounds(date(2027, 1, 1)), (date(2026, 12, 28), date(2027, 1, 3)))
        self.assertEqual(week_bounds(date(2027, 1, 4)), (date(2027, 1, 4), date(2027, 1, 10)))

    def test_move_span_keeps_its_length_across_the_year(self):
        start, end = date(2026, 12, 28), date(2027, 1, 8)
        self.assertEqual((end - start).days, 11)
        self.assertEqual(move_span(start, end, date(2026, 12, 30)), (date(2026, 12, 30), date(2027, 1, 10)))
        self.assertEqual(
            move_span(date(2026, 12, 31), date(2026, 12, 31), date(2027, 1, 1)),
            (date(2027, 1, 1), date(2027, 1, 1)),
        )
        # Thursday 31 Dec, moved into the week of Monday 4 Jan, stays a Thursday.
        self.assertEqual(
            move_to_week(date(2026, 12, 31), date(2026, 12, 31), date(2027, 1, 4)),
            (date(2027, 1, 7), date(2027, 1, 7)),
        )
        self.assertEqual(
            move_to_week(start, end, date(2027, 1, 4)),
            (date(2027, 1, 4), date(2027, 1, 15)),
        )

    def test_goal_rank_is_the_tiebreaker_for_the_flag(self):
        day = date(2026, 12, 31)
        # Same category and rank. The worse goal_rank is placed second and flagged.
        notes = day_conflicts(
            [
                _item("low", "Low", "shop", 2, goal_rank=2),
                _item("high", "High", "shop", 2, goal_rank=1),
            ],
            day,
            day,
            day_capacity=3,
        )
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["flagged_id"], "low")
        self.assertIn("Flagged: Low.", notes[0]["note"])
        self.assertEqual(notes[0]["note"], conflict_note(notes[0]["hours"], 3, "Low"))

        # Equal goal_rank: category rank (shop before money) decides who is flagged.
        notes = day_conflicts(
            [
                _item("money", "Books", "money", 2, goal_rank=1),
                _item("shop", "Bench", "shop", 2, goal_rank=1),
            ],
            day,
            day,
            day_capacity=3,
        )
        self.assertEqual(notes[0]["flagged_id"], "money")

        # User rank beats both. The later rank is flagged even if its category is better.
        notes = day_conflicts(
            [
                _item("first", "First", "money", 2, goal_rank=9, rank=0),
                _item("second", "Second", "shop", 2, goal_rank=1, rank=10),
            ],
            day,
            day,
            day_capacity=3,
        )
        self.assertEqual(notes[0]["flagged_id"], "second")

    def test_done_items_are_not_counted(self):
        day = date(2026, 12, 31)
        notes = day_conflicts(
            [
                _item("a", "Finished", "shop", 5, done=True),
                _item("b", "Left", "study", 1),
            ],
            day,
            day,
            day_capacity=3,
        )
        self.assertEqual(notes, [])

    def test_order_uses_the_same_tiebreak(self):
        day = date(2026, 12, 31)
        items = [
            _item("b", "Books", "money", 1, goal_rank=1, rank=0),
            _item("a", "Bench", "shop", 1, goal_rank=1, rank=0),
        ]
        from core.plan_items import item_sort_key

        ordered = sorted(items, key=item_sort_key)
        self.assertEqual([item["id"] for item in ordered], ["a", "b"])


class ItemsApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        plans = self.data / "horlogium" / "plans"
        plans.mkdir(parents=True)
        (plans / "span.json").write_text(json.dumps(SPAN), encoding="utf-8")
        (plans / "tied.json").write_text(json.dumps(TIED), encoding="utf-8")
        self.httpd = None
        self.thread = None
        self._start()

    def tearDown(self):
        self._stop()

    def _start(self):
        self.httpd = serve(self.data, port=0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def _stop(self):
        httpd = self.httpd
        thread = self.thread
        self.httpd = None
        self.thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5)

    def request(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"} if body is not None else {}
            raw = None if body is None else json.dumps(body).encode()
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            payload = response.read().decode()
            return response.status, json.loads(payload)
        finally:
            conn.close()

    def test_range_query_includes_a_span_that_crosses_the_year(self):
        status, body = self.request("GET", "/api/plan/items?plan=span&from=2026-12-01&to=2026-12-05")
        self.assertEqual(status, 200)
        self.assertEqual(body["stand_in"], True)
        self.assertEqual([item["id"] for item in body["items"]], ["1@2026-12-01"])

        status, empty = self.request("GET", "/api/plan/items?plan=span&from=2026-12-20&to=2026-12-27")
        self.assertEqual(status, 200)
        self.assertEqual(empty["items"], [])

        status, crossing = self.request("GET", "/api/plan/items?plan=span&from=2026-12-31&to=2027-01-02")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in crossing["items"]], ["2@2026-12-28"])
        self.assertEqual(crossing["items"][0]["end"], "2027-01-08")
        self.assertFalse((self.data / "horlogium" / "items.json").exists())

    def test_patch_move_done_and_rank_persist_across_restart(self):
        status, moved = self.request(
            "PATCH",
            "/api/plan/items/2@2026-12-28?plan=span",
            {"start": "2027-01-04", "end": "2027-01-15"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(moved["id"], "2@2026-12-28")
        self.assertEqual(moved["start"], "2027-01-04")
        self.assertEqual(moved["end"], "2027-01-15")

        status, december = self.request("GET", "/api/plan/items?plan=span&from=2026-12-01&to=2026-12-31")
        self.assertEqual([item["id"] for item in december["items"]], ["1@2026-12-01"])
        status, january = self.request("GET", "/api/plan/items?plan=span&from=2027-01-01&to=2027-01-20")
        self.assertEqual([item["id"] for item in january["items"]], ["2@2026-12-28"])

        status, done = self.request(
            "PATCH",
            "/api/plan/items/2@2026-12-28?plan=span",
            {"done": True, "rank": 4},
        )
        self.assertEqual(status, 200)
        self.assertTrue(done["done"])
        self.assertEqual(done["rank"], 4)
        self.assertEqual(done["start"], "2027-01-04")

        self._stop()
        self._start()
        status, body = self.request("GET", "/api/plan/items?plan=span&from=2027-01-01&to=2027-01-31")
        self.assertEqual(status, 200)
        item = body["items"][0]
        self.assertEqual(item["id"], "2@2026-12-28")
        self.assertEqual(item["start"], "2027-01-04")
        self.assertEqual(item["end"], "2027-01-15")
        self.assertTrue(item["done"])
        self.assertEqual(item["rank"], 4)
        store = json.loads((self.data / "horlogium" / "items.json").read_text(encoding="utf-8"))
        self.assertEqual(store["plans"]["span"]["items"][1]["done"], True)

    def test_category_rank_flags_the_lower_priority_item(self):
        status, body = self.request("GET", "/api/plan/items?plan=tied&from=2026-12-31&to=2026-12-31")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["items"]], ["1@2026-12-31", "2@2026-12-31", "3@2026-12-31"])
        self.assertEqual(body["items"][0]["goal_rank"], 1)
        self.assertEqual(body["items"][0]["category_rank"], CATEGORY_RANK["shop"])
        self.assertEqual(body["items"][1]["category_rank"], CATEGORY_RANK["money"])
        self.assertEqual(len(body["conflicts"]), 1)
        # Bench and Books share goal_rank 1. Shop is placed before money,
        # so Books is the item that crosses the daily share.
        self.assertGreater(body["conflicts"][0]["hours"], DAY_CAPACITY_HOURS)
        self.assertEqual(body["conflicts"][0]["flagged_id"], "2@2026-12-31")
        self.assertIn("Flagged: Books.", body["conflicts"][0]["note"])

        status, patched = self.request(
            "PATCH",
            "/api/plan/items/2@2026-12-31?plan=tied",
            {"done": True},
        )
        self.assertTrue(patched["done"])
        status, body = self.request("GET", "/api/plan/items?plan=tied&from=2026-12-31&to=2026-12-31")
        self.assertEqual(body["conflicts"][0]["flagged_id"], "3@2026-12-31")
        self.assertIn("Flagged: Later goal.", body["conflicts"][0]["note"])

    def test_bad_patch_does_not_write(self):
        status, body = self.request("GET", "/api/plan/items?plan=missing&from=2026-12-01&to=2026-12-02")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        status, body = self.request("GET", "/api/plan/items?plan=span&from=2026-13-01&to=2026-12-02")
        self.assertEqual(status, 400)

        status, body = self.request(
            "PATCH",
            "/api/plan/items/2@2026-12-28?plan=span",
            {"start": "2027-02-01"},
        )
        self.assertEqual(status, 400)
        self.assertIn("end is before start", body["message"])
        self.assertFalse((self.data / "horlogium" / "items.json").exists())

        status, body = self.request("PATCH", "/api/plan/items/9@2026-12-01?plan=span", {"done": True})
        self.assertEqual(status, 404)
        self.assertFalse((self.data / "horlogium" / "items.json").exists())

        status, body = self.request("PATCH", "/api/plan/items/1@2026-12-01?plan=span", {})
        self.assertEqual(status, 400)

    def test_bundled_fixture_flags_the_lower_category_on_the_full_day(self):
        status, body = self.request(
            "GET",
            "/api/plan/items?plan=kit-2026&from=2027-03-21&to=2027-03-21",
        )
        self.assertEqual(status, 200)
        titles = [item["title"] for item in body["items"]]
        self.assertIn("Quarterly books", titles)
        self.assertIn("Bookshelf carcase", titles)
        self.assertEqual(len(body["conflicts"]), 1)
        self.assertEqual(body["conflicts"][0]["flagged_id"], "14@2027-03-21")
        self.assertIn("Flagged: Quarterly books.", body["conflicts"][0]["note"])
        self.assertNotIn("color", body["conflicts"][0]["note"].lower())


class ItemsFallbackTest(unittest.TestCase):
    def test_missing_api_is_a_fixture_fallback(self):
        self.assertEqual(document_decision(404, "application/json", "json"), "fallback")
        self.assertEqual(document_decision(404, "text/html", "json"), "fallback")
        self.assertEqual(document_decision(None, None, "json"), "fallback")
        self.assertEqual(document_decision(200, "text/html", "json"), "fallback")
        loader = (UI / "load.js").read_text(encoding="utf-8")
        plan = (UI / "plan.js").read_text(encoding="utf-8")
        self.assertIn("/api/plan/items", loader)
        self.assertIn("PATCH", loader)
        self.assertIn("Edits on this page are not saved.", loader)
        self.assertIn("fixtures/plan.json", loader)
        self.assertIn("fixtures/plan.tsv", loader)
        self.assertIn("Sample data", loader)
        for name in ("weekBounds", "moveSpan", "moveToWeek", "itemSortKey", "dayConflicts"):
            self.assertIn("function " + name, plan)
        self.assertIn("core.plan_items", plan)
        css = (UI / "year.css").read_text(encoding="utf-8")
        self.assertIn("262mm", css)
        self.assertIn("188mm", css)
        self.assertIn("Letter", css)
        self.assertIn("A4", css)
        # 5mm margin on each side. The sheet stays inside both landscape pages.
        letter_w, letter_h = 279.4, 215.9
        a4_w, a4_h = 297.0, 210.0
        sheet_w, sheet_h, margin = 262.0, 188.0, 5.0
        self.assertLessEqual(sheet_w + margin * 2, min(letter_w, a4_w))
        self.assertLessEqual(sheet_h + margin * 2, min(letter_h, a4_h))


if __name__ == "__main__":
    unittest.main()
