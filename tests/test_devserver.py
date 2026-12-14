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
