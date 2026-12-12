"""Horlogium today API: one date, waits, recurring rows, and the oplog."""

import json
import re
import sys
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wizardos.core.horlogium import PROMISE, serve  # noqa: E402

UI = ROOT / "apps" / "horlogium" / "ui"
ATTR = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""")

DEMO = {
    "rows": [
        {
            "task_id": 1,
            "title": "Workbench",
            "type": "sprint",
            "start": "2026-12-11",
            "end": "2026-12-15",
            "hours": 8.0,
            "notes": "",
        },
        {
            "task_id": 2,
            "title": "Not today",
            "type": "work",
            "start": "2026-12-20",
            "end": "2026-12-20",
            "hours": 2.0,
            "notes": "",
        },
        {
            "task_id": 3,
            "title": "Friday hour",
            "type": "recurring",
            "start": "2026-12-11",
            "end": "2026-12-11",
            "hours": 1.0,
            "notes": "",
        },
        {
            "task_id": 3,
            "title": "Friday hour",
            "type": "recurring",
            "start": "2026-12-18",
            "end": "2026-12-18",
            "hours": 1.0,
            "notes": "",
        },
        {
            "task_id": 4,
            "title": "Lumber from the mill",
            "type": "wait",
            "start": "2026-12-11",
            "end": "2026-12-11",
            "hours": 0.0,
            "notes": "",
            "wait": True,
            "kind": "wait",
        },
        {
            "task_id": 5,
            "title": "Dawn stretch",
            "type": "habit-reserved",
            "start": "2026-12-11",
            "end": "2026-12-11",
            "hours": 0.5,
            "notes": "",
        },
    ]
}


class TodayApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        plans = self.data / "horlogium" / "plans"
        plans.mkdir(parents=True)
        (plans / "demo.json").write_text(json.dumps(DEMO), encoding="utf-8")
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
            return response.status, json.loads(response.read().decode())
        finally:
            conn.close()

    def test_rows_for_a_date_include_waits_and_recurring(self):
        status, body = self.request("GET", "/api/today?plan=demo&date=2026-12-11")
        self.assertEqual(status, 200)
        self.assertEqual(body["promise"], PROMISE)
        self.assertEqual(body["promise"], "Do today's list and the year stays on track.")
        self.assertEqual(body["date"], "2026-12-11")
        self.assertEqual(body["when"], "Friday Dec 11 2026")
        self.assertEqual(
            [(row["row_id"], row["display"], row["waiting"], row["recurring"], row["hours_label"], row["done"]) for row in body["rows"]],
            [
                ("1@2026-12-11", "Workbench", False, False, "8 h", False),
                ("3@2026-12-11", "Friday hour", False, True, "1 h", False),
                ("4@2026-12-11", "Waiting", True, False, "0 h", False),
            ],
        )
        self.assertEqual(body["rows"][2]["title"], "Lumber from the mill")
        self.assertNotIn("Dawn stretch", [row["title"] for row in body["rows"]])
        self.assertNotIn("Not today", [row["title"] for row in body["rows"]])

        status, later = self.request("GET", "/api/today?plan=demo&date=2026-12-18")
        self.assertEqual(status, 200)
        self.assertEqual([row["row_id"] for row in later["rows"]], ["3@2026-12-18"])
        self.assertTrue(later["rows"][0]["recurring"])

    def test_check_and_uncheck_persist_across_restart(self):
        status, created = self.request(
            "POST",
            "/api/oplog",
            {"op": "check", "plan": "demo", "row_id": "3@2026-12-11", "date": "2026-12-11", "done": True},
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["op"], "check")
        self.assertTrue(created["done"])
        self.assertTrue(created["at"].endswith("Z"))

        status, body = self.request("GET", "/api/today?plan=demo&date=2026-12-11")
        by_id = {row["row_id"]: row["done"] for row in body["rows"]}
        self.assertEqual(by_id["3@2026-12-11"], True)
        self.assertEqual(by_id["1@2026-12-11"], False)

        self._stop()
        self._start()
        status, body = self.request("GET", "/api/today?plan=demo&date=2026-12-11")
        self.assertEqual(status, 200)
        by_id = {row["row_id"]: row["done"] for row in body["rows"]}
        self.assertEqual(by_id["3@2026-12-11"], True)

        status, undone = self.request(
            "POST",
            "/api/oplog",
            {"op": "check", "plan": "demo", "row_id": "3@2026-12-11", "date": "2026-12-11", "done": False},
        )
        self.assertEqual(status, 201)
        self.assertFalse(undone["done"])
        self._stop()
        self._start()
        status, body = self.request("GET", "/api/today?plan=demo&date=2026-12-11")
        by_id = {row["row_id"]: row["done"] for row in body["rows"]}
        self.assertEqual(by_id["3@2026-12-11"], False)

        oplog = (self.data / "horlogium" / "oplog.jsonl").read_text(encoding="utf-8")
        lines = [json.loads(line) for line in oplog.split("\n") if line]
        self.assertEqual([line["done"] for line in lines], [True, False])
        self.assertEqual(lines[0]["row_id"], "3@2026-12-11")
        self.assertNotEqual(lines[0]["at"], lines[1]["at"])

    def test_unknown_plan_bad_date_and_missing_row(self):
        status, body = self.request("GET", "/api/today?plan=missing&date=2026-12-11")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        status, body = self.request("GET", "/api/today?plan=demo&date=2026-13-01")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "bad_request")

        status, body = self.request("POST", "/api/today", {"op": "check"})
        self.assertEqual(status, 405)
        self.assertEqual(body["error"], "method_not_allowed")

        status, body = self.request(
            "POST",
            "/api/oplog",
            {"op": "check", "plan": "demo", "row_id": "9@2026-12-11", "date": "2026-12-11", "done": True},
        )
        self.assertEqual(status, 404)
        self.assertFalse((self.data / "horlogium" / "oplog.jsonl").exists())

    def test_bundled_fixture_on_the_intake_day(self):
        status, body = self.request("GET", "/api/today?plan=kit-2026&date=2026-12-11")
        self.assertEqual(status, 200)
        self.assertEqual(
            [row["display"] for row in body["rows"]],
            ["Workbench top", "Read the joinery book", "Friday hour", "Waiting"],
        )
        self.assertEqual(body["rows"][0]["hours_label"], "20 h")
        self.assertTrue(body["rows"][2]["recurring"])
        self.assertTrue(body["rows"][3]["waiting"])
        self.assertEqual(body["rows"][3]["title"], "Lumber from the mill")

    def test_plan_document_comes_from_horlogium_store(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/horlogium/plan/demo.json")
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, 200)
            self.assertIn("application/json", response.getheader("Content-Type"))
            self.assertEqual(json.loads(raw)["rows"][0]["title"], "Workbench")
        finally:
            conn.close()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/horlogium/plan/kit-2026.tsv")
            response = conn.getresponse()
            text = response.read().decode()
            self.assertEqual(response.status, 200)
            self.assertTrue(text.startswith("id\ttitle\tcategory\ttype\tstart\tend\t"))
            self.assertIn("Lumber from the mill", text)
        finally:
            conn.close()
        status, body = self.request("GET", "/api/horlogium/plan/missing.json")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")


class TodayPageTest(unittest.TestCase):
    def test_pages_link_and_use_relative_assets(self):
        today = (UI / "today.html").read_text(encoding="utf-8")
        year = (UI / "year.html").read_text(encoding="utf-8")
        js = (UI / "today.js").read_text(encoding="utf-8")
        config = (UI / "config.js").read_text(encoding="utf-8")
        for url in ATTR.findall(today):
            self.assertFalse(url.startswith("/"), url)
            self.assertFalse(url.startswith("http:") or url.startswith("https:"), url)
        self.assertIn("today.css", today)
        self.assertIn("today.js", today)
        self.assertIn("config.js", today)
        self.assertIn("load.js", today)
        self.assertIn("Sample data", today)
        self.assertIn('href="year.html"', today)
        self.assertIn('id="today-link" href="today.html"', year)
        self.assertIn("load.js", year)
        self.assertIn('api("/api/today"', js)
        self.assertIn('api("/api/oplog"', js)
        self.assertIn("view.sample", js)
        self.assertIn("Checks on this page are not saved.", js)
        self.assertNotIn("fetch(", js)
        year_js = (UI / "year.js").read_text(encoding="utf-8")
        self.assertIn('"/api/horlogium/plan/" + enc + ".json"', year_js)
        self.assertNotIn("fetch(", year_js)
        loader = (UI / "load.js").read_text(encoding="utf-8")
        self.assertIn("HORLOGIUM_CONFIG", loader)
        self.assertIn("function decide", loader)
        self.assertIn("document_decision", loader)
        self.assertIn("host:", config)
        self.assertIn(PROMISE, today)


if __name__ == "__main__":
    unittest.main()
