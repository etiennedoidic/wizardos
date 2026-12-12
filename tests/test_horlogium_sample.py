"""Static server: /api is HTML, and the loader falls back to the fixture.

``load.js`` ``decide`` copies ``document_decision``. This file tests the
Python rule and the bytes a plain ``http.server`` returns. It does not
execute the page JavaScript; a headless browser check is separate.
"""

import functools
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wizardos.core.horlogium import document_decision  # noqa: E402

UI = ROOT / "apps" / "horlogium" / "ui"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return


class DocumentDecisionTest(unittest.TestCase):
    def test_html_404_and_network_failure_fall_back(self):
        self.assertEqual(document_decision(404, "text/html", "json"), "fallback")
        self.assertEqual(document_decision(404, "application/json; charset=utf-8", "json"), "fallback")
        self.assertEqual(document_decision(None, None, "json"), "fallback")
        self.assertEqual(document_decision(200, "text/html; charset=utf-8", "json"), "fallback")
        self.assertEqual(document_decision(200, "application/xhtml+xml", "tsv"), "fallback")
        self.assertEqual(document_decision(200, "", "json"), "fallback")

    def test_expected_types_are_ok_and_api_errors_stay_errors(self):
        self.assertEqual(document_decision(200, "application/json; charset=utf-8", "json"), "ok")
        self.assertEqual(document_decision(200, "application/problem+json", "json"), "ok")
        self.assertEqual(document_decision(200, "text/tab-separated-values", "tsv"), "ok")
        self.assertEqual(document_decision(200, "text/plain; charset=utf-8", "tsv"), "ok")
        self.assertEqual(document_decision(500, "application/json", "json"), "error")
        self.assertEqual(document_decision(400, "text/tab-separated-values", "tsv"), "error")

    def test_load_js_copies_the_same_types(self):
        js = (UI / "load.js").read_text(encoding="utf-8")
        self.assertIn("document_decision", js)
        for token in (
            "application/json",
            "+json",
            "text/tab-separated-values",
            "text/plain",
            "text/tsv",
            "text/html",
            "application/xhtml+xml",
            "fixtures/plan.json",
            "fixtures/plan.tsv",
            "Sample data",
        ):
            self.assertIn(token, js)
        self.assertIn("status === 404", js)
        self.assertIn('return "fallback"', js)
        self.assertIn('return "error"', js)


class StaticServerFallbackTest(unittest.TestCase):
    def setUp(self):
        handler = functools.partial(QuietHandler, directory=str(ROOT))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def get(self, path):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            body = response.read()
            return response.status, response.getheader("Content-Type") or "", body
        finally:
            conn.close()

    def test_api_is_html_and_pages_point_at_the_fixture(self):
        status, content_type, body = self.get("/api/today?plan=kit-2026&date=2026-12-11")
        self.assertEqual(status, 404)
        self.assertIn("text/html", content_type)
        self.assertTrue(body.lstrip().startswith(b"<"))
        self.assertEqual(document_decision(status, content_type, "json"), "fallback")

        status, content_type, body = self.get("/api/plan/kit-2026.json")
        self.assertEqual(status, 404)
        self.assertIn("text/html", content_type)
        self.assertEqual(document_decision(status, content_type, "json"), "fallback")

        status, content_type, body = self.get("/api/oplog")
        self.assertEqual(status, 404)
        self.assertIn("text/html", content_type)

        status, content_type, body = self.get("/apps/horlogium/ui/fixtures/plan.json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", content_type)
        self.assertEqual(document_decision(status, content_type, "json"), "ok")
        self.assertIn(b"Workbench top", body)

        status, content_type, body = self.get("/apps/horlogium/ui/fixtures/plan.tsv")
        self.assertEqual(status, 200)
        self.assertIn("text/tab-separated-values", content_type)
        self.assertEqual(document_decision(status, content_type, "tsv"), "ok")
        self.assertIn(b"Lumber from the mill", body)

        for page in ("today.html", "year.html"):
            status, content_type, body = self.get("/apps/horlogium/ui/" + page)
            text = body.decode("utf-8")
            self.assertEqual(status, 200)
            self.assertIn("text/html", content_type)
            self.assertIn('src="load.js"', text)
            self.assertIn("Sample data", text)
            self.assertIn("fixtures/plan.json", (UI / "load.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
