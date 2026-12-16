"""Today, week, and the year review.

The fake server speaks the schedule contract from ``peon3/schedule``
(``619f62e``). ``core.home_view`` is the Python copy of ``home.js``.
"""

import json
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.home_view import (  # noqa: E402
    apply_decision_patches,
    blocked_label,
    decision_note,
    format_strip,
    free_hours_line,
    free_hours_total,
    is_blocked,
    next_three_months,
    normalize_day,
    normalize_week,
    outstanding,
    provenance_marker,
    related_tasks,
    agent_changes,
    intake_free_hours,
    free_day_body,
    parse_actions,
    seance_availability,
    step_base_version,
    step_patch,
    step_patch_path,
    undo_status,
    waiting_on,
    workload_hours,
)

UI = ROOT / "apps" / "horlogium" / "ui"
DAY = json.loads((UI / "fixtures" / "schedule-day.json").read_text(encoding="utf-8"))
WEEK = json.loads((UI / "fixtures" / "schedule-week.json").read_text(encoding="utf-8"))


class _Log:
    def __init__(self):
        self.checks = []
        self.undos = []
        self.lock = threading.Lock()


LOG = _Log()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, status, body, content_type):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload), "application/json")

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/api/schedule/day":
            day = (query.get("date") or [""])[0]
            if day == DAY["date"]:
                self._json(200, DAY)
                return
            self._json(200, {"date": day, "blocks": []})
            return
        if parsed.path == "/api/schedule/week":
            start = (query.get("start") or [""])[0]
            if start == WEEK["start"]:
                self._json(200, WEEK)
                return
            self._json(200, {"start": start, "end": start, "dates": [start], "resolution": "hour", "blocks": []})
            return
        if parsed.path == "/api/seance":
            self._send(503, "AI is off\n", "text/plain; charset=utf-8")
            return
        self._json(404, {"error": "not_found", "message": "no such route"})

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, "not json", "text/plain; charset=utf-8")
            return
        if parsed.path == "/api/oplog":
            with LOG.lock:
                LOG.checks.append(body)
            self._json(200, {"ok": True})
            return
        if parsed.path.endswith("/undo"):
            with LOG.lock:
                LOG.undos.append(parsed.path)
            self._json(409, {"error": "conflict", "message": "target changed since"})
            return
        self._json(404, {"error": "not_found", "message": "no such route"})

    def do_PATCH(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, "not json", "text/plain; charset=utf-8")
            return
        if "/steps/" in parsed.path:
            if "base_version" not in body:
                self._json(400, {"error": "bad_request", "message": "base_version is required"})
                return
            if body.get("base_version") == 99:
                self._json(409, {"error": "conflict", "message": "base_version 99 != current 1", "version": 1})
                return
            with LOG.lock:
                LOG.checks.append({"path": parsed.path, "body": body})
            self._json(200, {"ok": True, "step": {"done": body.get("done"), "version": body["base_version"]}, "intake": {"version": body["base_version"] + 1}})
            return
        self._json(404, {"error": "not_found", "message": "no such route"})


def _listen():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, json.loads(raw.decode("utf-8"))


def _patch(port, path, body):
    data = json.dumps(body).encode("utf-8")
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("PATCH", path, body=data, headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, json.loads(raw.decode("utf-8"))


def _post(port, path, body):
    data = json.dumps(body).encode("utf-8")
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=data, headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, json.loads(raw.decode("utf-8"))


class ScheduleServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = _listen()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_day_week_and_empty_day(self):
        status, day = _get(self.port, "/api/schedule/day?date=2026-12-11")
        self.assertEqual(status, 200)
        view = normalize_day(day, "2026-12-11")
        self.assertFalse(view["empty"])
        self.assertEqual(
            view["strip"],
            "Chores 7am · Work 8–3 · Palmwizard 3–5 · Workout 5–",
        )
        status, empty = _get(self.port, "/api/schedule/day?date=2026-12-08")
        self.assertEqual(status, 200)
        self.assertTrue(normalize_day(empty, "2026-12-08")["empty"])
        status, week = _get(self.port, "/api/schedule/week?start=2026-12-07")
        self.assertEqual(status, 200)
        shown = normalize_week(week, "2026-12-07")
        self.assertEqual(shown["resolution"], "hour")
        self.assertEqual(len(shown["days"]), 7)
        self.assertTrue(shown["days"][1]["empty"])
        self.assertEqual(shown["days"][4]["date"], "2026-12-11")
        self.assertEqual(shown["days"][4]["strip"], view["strip"])
        self.assertEqual(shown["buckets"], [])
        status, missing = _get(self.port, "/api/schedule/missing")
        self.assertEqual(status, 404)
        self.assertEqual(missing["error"], "not_found")

    def test_step_toggle_patches_the_step(self):
        path = step_patch_path(12, 121)
        body = step_patch(True, 1)
        self.assertEqual(path, "/api/tasks/12/steps/121")
        self.assertEqual(body, {"done": True, "base_version": 1})
        self.assertEqual(step_base_version({"version": 2}, {"version": 9}, {"version": 4}), 2)
        self.assertEqual(
            step_base_version({"id": 121}, {"version": 9, "blocks": [{"task_id": 12, "version": 7}]}, 4),
            9,
        )
        self.assertEqual(
            step_base_version({"id": 121}, {"date": "2026-12-11", "blocks": [{"task_id": 12, "version": 7}]}, {"version": 4}),
            4,
        )
        self.assertEqual(step_base_version(None, {"start": "2026-12-07", "version": 9, "blocks": []}, 4), 9)
        self.assertEqual(DAY["version"], 1)
        self.assertEqual(WEEK["version"], 1)
        self.assertNotIn("version", DAY["blocks"][0])
        for block in DAY["blocks"] + WEEK["blocks"]:
            for step in block["steps"]:
                self.assertEqual(step["version"], DAY["version"])
        with self.assertRaises(ValueError):
            step_patch(True, None)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = json.dumps(body).encode("utf-8")
        conn.request("PATCH", path, body=data, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        response.read()
        conn.close()
        with LOG.lock:
            saved = list(LOG.checks)
        self.assertIn({"path": path, "body": body}, saved)

    def test_undo_conflict_keeps_the_action(self):
        status, payload = _post(self.port, "/api/llm_actions/901/undo", {})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "conflict")
        self.assertEqual(undo_status(status), "stale")
        self.assertEqual(undo_status(200), "done")
        status, missing = _patch(self.port, "/api/tasks/12/steps/121", {"done": True})
        self.assertEqual(status, 400)
        self.assertIn("base_version", missing["message"])
        status, stale = _patch(self.port, "/api/tasks/12/steps/121", {"done": True, "base_version": 99})
        self.assertEqual(status, 409)
        self.assertEqual(undo_status(status), "stale")
        self.assertEqual(stale["version"], 1)

    def test_seance_off_is_a_plain_status(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/seance")
        response = conn.getresponse()
        self.assertEqual(response.status, 503)
        response.read()
        conn.close()
        self.assertEqual(seance_availability(503), "off")
        self.assertEqual(seance_availability(404), "off")
        self.assertEqual(seance_availability(405), "ready")
        self.assertEqual(seance_availability(200), "ready")


class HomeLogicTest(unittest.TestCase):
    def test_free_flag_and_action_envelope(self):
        free = normalize_day(
            {"date": "2026-12-16", "resolution": "hour", "free": True, "blocks": []},
            "2026-12-16",
        )
        self.assertTrue(free["free"])
        self.assertTrue(free["empty"])
        held = normalize_week(
            {
                "start": "2026-12-07",
                "end": "2026-12-13",
                "dates": WEEK["dates"],
                "resolution": "hour",
                "free_days": ["2026-12-08"],
                "blocks": [],
            },
            "2026-12-07",
        )
        self.assertTrue(held["days"][1]["free"])
        self.assertTrue(held["days"][1]["empty"])
        self.assertFalse(held["days"][0]["free"])
        self.assertEqual(free_day_body("2026-12-16", "kit-2026"), {"date": "2026-12-16", "free": True, "intake_id": "kit-2026"})
        payload = json.loads((UI / "fixtures" / "agent-changes.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["limit"], 50)
        self.assertEqual([row["id"] for row in parse_actions(payload)], [901])
        self.assertEqual(parse_actions(payload["actions"]), payload["actions"])
        self.assertEqual(parse_actions({"actions": [], "limit": 50}), [])

    def test_week_groups_flat_blocks_and_buckets(self):
        shown = normalize_week(WEEK, "2026-12-07")
        self.assertEqual([day["date"] for day in shown["days"]], WEEK["dates"])
        self.assertEqual(shown["days"][0]["blocks"][0]["title"], "Shop closed")
        self.assertEqual(shown["days"][2]["blocks"][0]["title"], "Oil the tools")
        coarse = {
            "start": "2026-12-07",
            "end": "2026-12-13",
            "dates": WEEK["dates"],
            "resolution": "week",
            "blocks": [
                {"start": None, "end": None, "bucket": "2026-W50", "title": "Shop week", "kind": "work", "task_id": 1, "steps": []},
                {"start": None, "end": None, "bucket": "2026-W50", "title": "Read", "kind": "work", "task_id": 2, "steps": []},
            ],
        }
        grouped = normalize_week(coarse, "2026-12-07")
        self.assertEqual(grouped["days"], [])
        self.assertEqual(len(grouped["buckets"]), 1)
        self.assertEqual(grouped["buckets"][0]["bucket"], "2026-W50")
        self.assertEqual([block["title"] for block in grouped["buckets"][0]["blocks"]], ["Shop week", "Read"])
        self.assertEqual(grouped["buckets"][0]["blocks"][0]["start"], "")
        month = dict(coarse)
        month["resolution"] = "month"
        month["blocks"] = [
            {"start": None, "end": None, "bucket": "2026-12", "title": "December", "kind": "work", "task_id": 1, "steps": []},
        ]
        by_month = normalize_week(month, "2026-12-07")
        self.assertEqual(by_month["buckets"][0]["bucket"], "2026-12")

    def test_free_hours_math(self):
        self.assertEqual(free_hours_line(31, 28), "31 of 28 free hours, 3 over")
        self.assertEqual(free_hours_line(20, 28), "20 of 28 free hours, 8 under")
        self.assertEqual(free_hours_line(28, 28), "28 of 28 free hours")
        daily = {"h_per_week": 2, "workload_unit": "day"}
        weekly = {"hours": 4}
        self.assertEqual(workload_hours(daily), 14)
        self.assertEqual(free_hours_total([daily, weekly], 28), "18 of 28 free hours, 10 under")

    def test_decision_save_and_apply(self):
        note = decision_note(8, "  Keep the oak. ")
        self.assertEqual(note, {"task_id": 8, "title": "Decision", "body": "Keep the oak."})
        item = {"id": 8, "task_id": 8, "type": "planning", "intake_id": "kit-2026", "category": "code", "depends_on": [3]}
        others = [
            {"id": 1, "task_id": 1, "title": "Workbench top", "intake_id": "kit-2026", "category": "shop", "version": 2},
            {"id": 3, "task_id": 3, "title": "Saw the top", "intake_id": "kit-2026", "category": "shop", "depends_on": [8], "version": 4},
            {"id": 8, "task_id": 8, "title": "Planner schema", "intake_id": "kit-2026", "category": "code"},
        ]
        related = related_tasks(item, others)
        ids = {row["id"] for row in related}
        self.assertIn(1, ids)
        self.assertIn(3, ids)
        self.assertNotIn(8, ids)
        self.assertEqual(apply_decision_patches("Keep the oak.", []), [])
        self.assertEqual(apply_decision_patches("", [others[0]]), [])
        patches = apply_decision_patches("Keep the oak.", [others[0]])
        self.assertEqual(patches, [{"id": 1, "fields": {"notes": "Decision: Keep the oak.", "base_version": 2}}])

    def test_blocked_and_waiting(self):
        catalog = [
            {"task_id": 1, "done": False, "title": "Workbench top"},
            {"task_id": 10, "done": True, "title": "Oil"},
        ]
        waiting = {"task_id": 2, "depends_on": [1], "title": "Fit the drawers"}
        self.assertTrue(is_blocked(waiting, catalog))
        self.assertEqual(blocked_label(waiting, catalog), "Blocked")
        clear = {"task_id": 11, "depends_on": [10]}
        self.assertFalse(is_blocked(clear, catalog))
        unseen = {"task_id": 12, "depends_on": [99]}
        self.assertTrue(is_blocked(unseen, catalog))
        paused = {"type": "wait", "wait_text": "the glue", "notes": "ignored"}
        self.assertEqual(waiting_on(paused), "Waiting on the glue")
        self.assertEqual(waiting_on({"wait": True, "notes": "waiting on the clamp"}), "Waiting on the clamp")
        self.assertEqual(waiting_on({"notes": "a note"}), "")
        held = {"status": "blocked", "reason": "Waiting on the clamp", "title": "Fit the vise"}
        self.assertTrue(is_blocked(held, catalog))
        self.assertEqual(blocked_label(held, catalog), "Blocked")
        self.assertEqual(waiting_on(held), "Waiting on the clamp")

    def test_agent_undo_and_provenance(self):
        rows = parse_actions(json.loads((UI / "fixtures" / "agent-changes.json").read_text(encoding="utf-8")))
        shown = agent_changes(rows)
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["id"], 901)
        self.assertEqual(shown[0]["title"], "tasks/80")
        self.assertIn("22 March", shown[0]["summary"])
        self.assertEqual(agent_changes([{"id": 1, "by": "human", "target": "kit-2026/tasks/1", "field": "notes", "after": "x"}]), [])
        self.assertEqual(provenance_marker({"by": "llm_written"})["label"], "✦ drafted")
        self.assertEqual(provenance_marker({"source": "llm_formatted"})["label"], "✦ formatted")
        self.assertEqual(provenance_marker({"provenance": "llm_written"})["title"], "Drafted by a model")
        self.assertIsNone(provenance_marker({"by": "human"}))
        self.assertIsNone(provenance_marker({"by": "agent"}))

    def test_next_three_months_and_outstanding(self):
        items = [
            {"id": 1, "title": "Soon", "start": "2026-12-20", "end": "2026-12-20", "done": False},
            {"id": 2, "title": "Later", "start": "2027-06-01", "end": "2027-06-01", "done": False},
            {"id": 3, "title": "Today", "start": "2026-12-11", "end": "2026-12-11", "done": False},
        ]
        titles = [item["title"] for item in next_three_months(items, "2026-12-11")]
        self.assertEqual(titles, ["Today", "Soon"])
        reversed_items = [
            {"id": 2, "title": "Later", "start": "2026-12-20"},
            {"id": 1, "title": "Earlier", "start": "2026-12-18"},
        ]
        ordered = [item["title"] for item in next_three_months(reversed_items, "2026-12-11")]
        self.assertEqual(ordered, ["Earlier", "Later"])
        names = [item["title"] for item in outstanding(items, "2026-12-11")]
        self.assertEqual(names, ["Soon", "Later"])

    def test_pages_call_the_home_module(self):
        home = (UI / "home.js").read_text(encoding="utf-8")
        loader = (UI / "load.js").read_text(encoding="utf-8")
        for name in (
            "formatStrip",
            "provenanceMarker",
            "isBlocked",
            "waitingOn",
            "seanceAvailability",
            "freeHoursLine",
            "freeHoursTotal",
            "relatedTasks",
            "applyDecisionPatches",
            "outstanding",
            "groupWeek",
            "actionLabel",
            "stepBaseVersion",
        ):
            self.assertIn("function " + name, home)
        self.assertIn('"/api/schedule/day"', loader)
        self.assertIn('"/api/schedule/week"', loader)
        self.assertIn('"/api/intake/"', loader)
        self.assertIn("free_hours_per_week", loader)
        self.assertNotIn('"/api/plan/free-hours"', loader)
        self.assertIn('"/api/llm_actions"', loader)
        self.assertIn('"/undo"', loader)
        self.assertIn("base_version", loader)
        self.assertIn("intake_id", loader)
        self.assertIn('"/api/tasks/"', loader)
        self.assertIn('"/steps/"', loader)
        self.assertNotIn('"/api/plan/agent-changes"', loader)
        self.assertIn('"/api/seance"', loader)
        self.assertIn('"/api/grimoire/inbox"', loader)
        self.assertIn("fixtures/schedule-day.json", loader)
        self.assertIn("fixtures/schedule-week.json", loader)
        today = (UI / "today.html").read_text(encoding="utf-8")
        self.assertIn('src="home.js"', today)
        self.assertIn('href="skin-system6.css"', today)
        self.assertIn("Sample data", today)
        index = (UI / "index.html").read_text(encoding="utf-8")
        self.assertIn("today.html", index)
        review = (UI / "review.html").read_text(encoding="utf-8")
        self.assertIn("Next 3 months", (UI / "review.js").read_text(encoding="utf-8"))
        self.assertIn("Intake is once a year", review)
        skin = (UI / "skin-system6.css").read_text(encoding="utf-8")
        self.assertIn("repeating-linear-gradient", skin)
        self.assertIn("Chicago", skin)
        self.assertIn('[data-profile="eink"]', skin)
        self.assertNotIn("border-radius: 4", skin)
        mirror = (ROOT / "core" / "home_view.py").read_text(encoding="utf-8")
        self.assertIn("GET /api/schedule/day", mirror)
        self.assertIn("free_hours_per_week", mirror)
        self.assertIn("GET /api/llm_actions", mirror)
        self.assertNotIn("GET /api/plan/free-hours", mirror)
        review = (UI / "review.js").read_text(encoding="utf-8")
        self.assertIn("focusItems.sort", review)
        self.assertIn("postUndo", review)
        self.assertIn("Changed elsewhere.", home)
        self.assertIn("rgba(0, 0, 0, 0.28)", skin)
        self.assertNotIn("plan_items", (ROOT / "core" / "horlogium.py").read_text(encoding="utf-8"))
        self.assertEqual(format_strip(DAY["blocks"]), "Chores 7am · Work 8–3 · Palmwizard 3–5 · Workout 5–")
        intake = json.loads((UI / "fixtures" / "free-hours.json").read_text(encoding="utf-8"))
        self.assertEqual(intake_free_hours(intake), 28)


if __name__ == "__main__":
    unittest.main()
