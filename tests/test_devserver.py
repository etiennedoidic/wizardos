"""The dev server on an ephemeral port: static files and the live API."""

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

INTAKE = {
    "intake_date": "2026-06-01",
    "horizon_end": "2026-06-14",
    "hours_per_week": 40,
    "categories": [
        {
            "name": "Personal",
            "rank": 1,
            "lists": [
                {
                    "name": "Chores",
                    "tasks": [
                        {
                            "key": "wash",
                            "title": "Wash the demo towels",
                            "type": "work",
                            "est_minutes": 480,
                            "est_source": "fixture",
                        },
                        {
                            "key": "fold",
                            "title": "Fold the demo towels",
                            "type": "work",
                            "est_minutes": 480,
                            "est_source": "fixture",
                            "depends_on": ["wash"],
                        },
                    ],
                }
            ],
        }
    ],
}


class DevServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="wos-devserver-"))
        self.static = self.root / "static"
        self.data = self.root / "data"
        self.static.mkdir()
        (self.static / "index.html").write_text("<p>synthetic demo</p>\n", encoding="utf-8")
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

    def test_static_and_api_on_one_port(self) -> None:
        status, content_type, body = self._raw("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn(b"synthetic demo", body)

        status, content_type, body = self._json("PUT", "/api/intake/house", INTAKE)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["categories"][0]["name"], "Personal")
        self.assertEqual(body["categories"][0]["lists"][0]["name"], "Chores")

        status, _type, generated = self._json("POST", "/api/plan/generate", {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        fold = next(item for item in generated["items"] if item["title"] == "Fold the demo towels")
        wash = next(item for item in generated["items"] if item["title"] == "Wash the demo towels")

        status, _type, page = self._json(
            "GET",
            "/api/plan/items?from=2026-06-01&to=2026-06-14&intake_id=house",
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(page["items"]), 2)

        status, _type, patched = self._json(
            "PATCH",
            f"/api/plan/items/{fold['id']}",
            {"base_version": fold["version"], "start": wash["start"], "end": wash["end"]},
        )
        self.assertEqual(status, 200, patched)
        self.assertTrue(any("predecessor" in reason for reason in patched["conflicts"]))

        status, content_type, raw = self._raw("GET", "/api/plan/missing.json")
        self.assertEqual(status, 404)
        self.assertIn(b"unknown plan", raw)
        self.assertIn("text/plain", content_type)

        status, _type, purchases = self._json("GET", "/api/ledger/purchases")
        self.assertEqual(status, 200)
        self.assertEqual(purchases, [])

        status, _type, habits = self._json("GET", "/api/habit-log")
        self.assertEqual(status, 200)
        self.assertEqual(habits, [])

        # The intake document and the plan store are still there for a later process.
        self.assertTrue((self.data / "intakes" / "house.json").is_file())
        self.assertTrue((self.data / "plan.sqlite").is_file())

    def test_task_id_filter_and_plan_file_from_the_dev_db(self) -> None:
        status, _type, saved = self._json("PUT", "/api/intake/house", INTAKE)
        self.assertEqual(status, 200, saved)
        status, _type, generated = self._json("POST", "/api/plan/generate", {"intake_id": "house"})
        self.assertEqual(status, 200, generated)
        plan_id = generated["id"]
        self.assertEqual(plan_id, "plan-house")
        wash = next(item for item in generated["items"] if item["title"] == "Wash the demo towels")
        fold = next(item for item in generated["items"] if item["title"] == "Fold the demo towels")

        status, content_type, listed = self._json(
            "GET",
            f"/api/plan/items?task_id={wash['task_id']},{fold['task_id']}",
        )
        self.assertEqual(status, 200, listed)
        self.assertIn("application/json", content_type)
        self.assertEqual(listed["task_id"], [wash["task_id"], fold["task_id"]])
        self.assertNotIn("from", listed)
        self.assertEqual(
            [(item["task_id"], item["start"], item["end"]) for item in listed["items"]],
            [(item["task_id"], item["start"], item["end"]) for item in generated["items"]],
        )
        for item in listed["items"]:
            self.assertIn("category_rank", item)
            self.assertIn("goal_rank", item)
            self.assertIn("depends_on", item)
        fold_row = next(item for item in listed["items"] if item["task_id"] == fold["task_id"])
        self.assertEqual(fold_row["depends_on"], [wash["task_id"]])

        status, _type, narrow = self._json(
            "GET",
            f"/api/plan/items?task_id={fold['task_id']}&from={fold['start']}&to={fold['end']}",
        )
        self.assertEqual(status, 200, narrow)
        self.assertEqual(narrow["task_id"], [fold["task_id"]])
        self.assertEqual(narrow["from"], fold["start"])
        self.assertEqual(narrow["to"], fold["end"])
        self.assertEqual([item["id"] for item in narrow["items"]], [fold["id"]])
        status, _type, missed = self._json(
            "GET",
            f"/api/plan/items?task_id={fold['task_id']}&from=2026-01-01&to=2026-01-02",
        )
        self.assertEqual(status, 200, missed)
        self.assertEqual(missed["items"], [])

        status, content_type, raw = self._raw("GET", "/api/plan/items?task_id=nope")
        self.assertEqual(status, 400)
        self.assertIn("text/plain", content_type)
        self.assertEqual(raw, b"task_id must be a comma-separated list of task ids\n")

        status, content_type, raw = self._raw("GET", f"/api/plan/{plan_id}.json")
        self.assertEqual(status, 200, raw[:300])
        self.assertIn("application/json", content_type)
        exported = json.loads(raw.decode("utf-8"))
        self.assertEqual(list(exported), ["rows", "overload_weeks", "unscheduled"])
        self.assertEqual(exported["overload_weeks"], [])
        self.assertEqual(exported["unscheduled"], [])
        self.assertEqual(len(exported["rows"]), len(generated["items"]))
        for row, item in zip(exported["rows"], generated["items"]):
            self.assertEqual(row["task_id"], item["task_id"])
            self.assertEqual(row["title"], item["title"])
            self.assertEqual(row["start"], item["start"])
            self.assertEqual(row["end"], item["end"])
            self.assertEqual(row["hours"], item["hours"])
            self.assertEqual(row["wait"], item["wait"])
            self.assertEqual(row["refs"], item["refs"])
            self.assertEqual(row["category_rank"], item["category_rank"])
            self.assertEqual(row["goal_rank"], item["goal_rank"])
            self.assertEqual(row["depends_on"], item["depends_on"])

        status, content_type, raw = self._raw("GET", f"/api/plan/{plan_id}.tsv")
        self.assertEqual(status, 200, raw[:200])
        self.assertIn("text/tab-separated-values", content_type)
        lines = raw.decode("utf-8").splitlines()
        self.assertEqual(
            lines[0].split("\t"),
            [
                "id",
                "title",
                "category",
                "type",
                "start",
                "end",
                "h_per_week",
                "est_source",
                "goal",
                "depends_on",
                "cost",
                "source_note",
                "wait",
                "refs",
            ],
        )
        self.assertEqual(len(lines), len(exported["rows"]) + 1)
        for line, row in zip(lines[1:], exported["rows"]):
            columns = line.split("\t")
            self.assertEqual(columns[0], str(row["task_id"]))
            self.assertEqual(columns[1], row["title"])
            self.assertEqual(columns[4], row["start"])
            self.assertEqual(columns[5], row["end"])
            self.assertEqual(columns[12], "true" if row["wait"] else "false")
            self.assertEqual(columns[9], ",".join(str(dep) for dep in sorted(row["depends_on"])))

        status, content_type, raw = self._raw("GET", f"/api/plan/{plan_id}.ics")
        self.assertEqual(status, 200, raw[:200])
        self.assertIn("text/calendar", content_type)
        text = raw.decode("utf-8")
        self.assertIn("BEGIN:VCALENDAR", text)
        self.assertIn("SUMMARY:Wash the demo towels", text)
        self.assertIn("SUMMARY:Fold the demo towels", text)
        self.assertEqual(text.count("BEGIN:VEVENT"), len({row["task_id"] for row in exported["rows"]}))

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
