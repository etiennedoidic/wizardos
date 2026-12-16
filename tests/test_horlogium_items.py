"""Plan-view contract for Peon #3's plan items.

The views do not register ``/api/plan/items``. A tiny fake server in this
file speaks the shape from ``peon3/devdb`` at 940704e: an overlap GET,
``base_version`` on PATCH, HTTP 409 when that version is stale, a
``conflicts`` list on a successful write, and a plain-text dependency
error that does not write. ``core.plan_view`` is the Python copy of the
page's mapping, run grouping, and response reading.
"""

import json
import sys
import threading
import unittest
from datetime import date
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.horlogium import document_decision  # noqa: E402
from core.plan_view import (  # noqa: E402
    export_plan_id,
    interpret_patch,
    label_from_lookup,
    normalize_item,
    patch_payload,
    planning_runs,
    predecessor_labels,
    scroll_count,
    shift_run,
    starts_after,
)

UI = ROOT / "apps" / "horlogium" / "ui"


def _seed():
    raw = json.loads((UI / "fixtures" / "items.json").read_text(encoding="utf-8"))
    return [dict(item) for item in raw["items"]]


class _Store:
    def __init__(self):
        self.items = _seed()
        self.lock = threading.Lock()


STORE = _Store()


def _parse_task_ids(query):
    if "task_id" not in query:
        return None
    raw = ",".join(query.get("task_id") or [])
    if not raw.strip():
        return "bad"
    found = []
    for piece in raw.split(","):
        token = piece.strip()
        if not token.isdigit() or int(token) < 1:
            return "bad"
        number = int(token)
        if number not in found:
            found.append(number)
    return found or "bad"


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
        if parsed.path != "/api/plan/items":
            self._json(404, {"error": "not_found", "message": "no such route"})
            return
        query = parse_qs(parsed.query)
        task_ids = _parse_task_ids(query)
        if task_ids == "bad":
            self._send(
                400,
                "task_id must be a comma-separated list of task ids\n",
                "text/plain; charset=utf-8",
            )
            return
        start = (query.get("from") or [""])[0]
        end = (query.get("to") or [""])[0]
        intake = (query.get("intake_id") or [""])[0]
        if task_ids is not None and not start and not end:
            with STORE.lock:
                items = [
                    dict(item)
                    for item in STORE.items
                    if item["task_id"] in task_ids and (not intake or item["intake_id"] == intake)
                ]
            items.sort(key=lambda item: (item["start"], item["rank"], item["id"]))
            self._json(200, {"task_id": task_ids, "items": items})
            return
        if not start or not end:
            self._json(400, {"error": "bad_request", "message": "from and to are required"})
            return
        if start > end:
            self._json(400, {"error": "bad_request", "message": "from is after to"})
            return
        with STORE.lock:
            items = []
            for item in STORE.items:
                if intake and item["intake_id"] != intake:
                    continue
                if task_ids is not None and item["task_id"] not in task_ids:
                    continue
                if item["start"] <= end and item["end"] >= start:
                    items.append(dict(item))
        items.sort(key=lambda item: (item["start"], item["rank"], item["id"]))
        body = {"from": start, "to": end, "items": items}
        if task_ids is not None:
            body["task_id"] = task_ids
        self._json(200, body)

    def do_PATCH(self):
        parsed = urlparse(self.path)
        prefix = "/api/plan/items/"
        if not parsed.path.startswith(prefix):
            self._json(404, {"error": "not_found", "message": "no such route"})
            return
        raw_id = parsed.path[len(prefix):]
        if not raw_id.isdigit():
            self._json(404, {"error": "not_found", "message": "no such item"})
            return
        item_id = int(raw_id)
        length = int(self.headers.get("Content-Length") or 0)
        try:
            fields = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, "not json", "text/plain; charset=utf-8")
            return
        if "base_version" not in fields:
            self._json(400, {"error": "bad_request", "message": "base_version is required"})
            return
        with STORE.lock:
            current = None
            for item in STORE.items:
                if item["id"] == item_id:
                    current = item
                    break
            if current is None:
                self._json(404, {"error": "not_found", "message": "no such item"})
                return
            base = fields["base_version"]
            if base != current["version"]:
                self._json(
                    409,
                    {
                        "error": "conflict",
                        "message": f"base_version {base} != current {current['version']}",
                        "base_version": base,
                        "version": current["version"],
                    },
                )
                return
            if fields.get("start") == "1999-01-01":
                self._send(
                    400,
                    "starts 1999-01-01 before predecessor 1 ends 2026-12-31",
                    "text/plain; charset=utf-8",
                )
                return
            for key in ("start", "end", "done", "rank"):
                if key in fields:
                    current[key] = fields[key]
            current["version"] = current["version"] + 1
            conflicts = []
            if current["start"] < "2027-03-17" and item_id == 904:
                conflicts.append(
                    f"starts {current['start']} before predecessor 903 ends 2027-03-18"
                )
            self._json(200, {"item": dict(current), "conflicts": conflicts})


class FakePlanApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.thread.join(timeout=5)

    def setUp(self):
        with STORE.lock:
            STORE.items = _seed()

    def request(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {} if body is None else {"Content-Type": "application/json"}
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read().decode("utf-8")
        content_type = res.headers.get("Content-Type") or ""
        parsed = None
        if "json" in content_type:
            parsed = json.loads(raw)
        conn.close()
        return res.status, content_type, raw, parsed

    def test_overlap_and_required_range(self):
        status, _, _, body = self.request("GET", "/api/plan/items")
        self.assertEqual(status, 400)
        status, _, _, body = self.request("GET", "/api/plan/items?from=2027-03-20&to=2027-03-15")
        self.assertEqual(status, 400)
        status, _, _, body = self.request(
            "GET", "/api/plan/items?from=2027-03-16&to=2027-03-18&intake_id=kit-2026"
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["from"], "2027-03-16")
        self.assertEqual([item["id"] for item in body["items"]], [902, 903])
        status, _, _, empty = self.request(
            "GET", "/api/plan/items?from=2027-03-16&to=2027-03-18&intake_id=other"
        )
        self.assertEqual(status, 200)
        self.assertEqual(empty["items"], [])

    def test_patch_requires_base_version_and_conflicts_stick(self):
        status, _, _, body = self.request("PATCH", "/api/plan/items/901", {"start": "2027-03-22"})
        self.assertEqual(status, 400)
        self.assertIn("base_version", body["message"])

        status, content_type, raw, body = self.request(
            "PATCH",
            "/api/plan/items/904",
            {"start": "2027-03-16", "end": "2027-03-16", "base_version": 1},
        )
        self.assertEqual(status, 200)
        self.assertIn("application/json", content_type)
        self.assertEqual(body["item"]["version"], 2)
        self.assertEqual(body["item"]["start"], "2027-03-16")
        self.assertEqual(body["conflicts"], ["starts 2027-03-16 before predecessor 903 ends 2027-03-18"])
        read = interpret_patch(status, content_type, raw)
        self.assertEqual(read["kind"], "applied")
        self.assertIn("predecessor 903", read["message"])

        status, _, _, listed = self.request("GET", "/api/plan/items?from=2027-03-16&to=2027-03-16")
        moved = [item for item in listed["items"] if item["id"] == 904]
        self.assertEqual(moved[0]["version"], 2)
        self.assertEqual(moved[0]["start"], "2027-03-16")

    def test_stale_version_writes_nothing(self):
        status, content_type, raw, body = self.request(
            "PATCH", "/api/plan/items/901", {"done": True, "base_version": 0}
        )
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "conflict")
        self.assertEqual(body["message"], "base_version 0 != current 1")
        self.assertEqual(body["base_version"], 0)
        self.assertEqual(body["version"], 1)
        read = interpret_patch(status, content_type, raw)
        self.assertEqual(read["kind"], "stale")
        self.assertEqual(read["message"], "Changed elsewhere, reloaded.")
        status, _, _, listed = self.request("GET", "/api/plan/items?from=2027-03-15&to=2027-03-15")
        self.assertFalse(listed["items"][0]["done"])
        self.assertEqual(listed["items"][0]["version"], 1)

    def test_plain_text_dependency_error_does_not_write(self):
        status, content_type, raw, _ = self.request(
            "PATCH",
            "/api/plan/items/901",
            {"start": "1999-01-01", "end": "1999-01-01", "base_version": 1},
        )
        self.assertEqual(status, 400)
        self.assertTrue(content_type.startswith("text/plain"))
        self.assertIn("before predecessor", raw)
        read = interpret_patch(status, content_type, raw)
        self.assertEqual(read["kind"], "plain")
        self.assertIn("before predecessor", read["message"])
        status, _, _, listed = self.request("GET", "/api/plan/items?from=2027-03-15&to=2027-03-15")
        self.assertEqual(listed["items"][0]["start"], "2027-03-15")

    def test_task_id_lookup_requires_the_returned_task(self):
        status, _, _, body = self.request("GET", "/api/plan/items?task_id=80")
        self.assertEqual(status, 200)
        self.assertEqual(body["task_id"], [80])
        self.assertTrue(body["items"])
        self.assertTrue(all(item["task_id"] == 80 for item in body["items"]))
        hit = label_from_lookup(80, status, body)
        self.assertEqual(hit["title"], "Sketch the bench joint")
        self.assertEqual(hit["end"], "2027-03-21")
        self.assertEqual(starts_after({"depends_on": [80]}, [], { "80": hit }), "Starts after Sketch the bench joint")
        decoy = label_from_lookup(50, 200, body)
        self.assertEqual(decoy, {"id": "50", "title": "task 50", "end": ""})
        self.assertEqual(label_from_lookup(12, 404, {"message": "no such route"})["title"], "task 12")
        self.assertEqual(label_from_lookup(12, None, None)["title"], "task 12")
        self.assertEqual(
            label_from_lookup(12, 500, {"items": [{"task_id": 12, "title": "Hidden"}]})["title"],
            "task 12",
        )
        status, content_type, raw, _ = self.request("GET", "/api/plan/items?task_id=nope")
        self.assertEqual(status, 400)
        self.assertTrue(content_type.startswith("text/plain"))
        self.assertIn("comma-separated", raw)
        self.assertEqual(label_from_lookup(80, status, raw)["title"], "task 80")
        status, _, _, empty = self.request("GET", "/api/plan/items?task_id=50")
        self.assertEqual(status, 200)
        self.assertEqual(empty["items"], [])
        self.assertEqual(label_from_lookup(50, status, empty)["title"], "task 50")

    def test_non_numeric_id_is_not_found(self):
        status, _, _, body = self.request(
            "PATCH", "/api/plan/items/8@2027-02-05", {"done": True, "base_version": 1}
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")


class PlanViewTest(unittest.TestCase):
    def test_normalize_keeps_wire_ids_and_legacy_rows(self):
        wire = normalize_item(_seed()[0])
        self.assertEqual(wire["id"], 901)
        self.assertEqual(wire["version"], 1)
        self.assertEqual(wire["by"], "human")
        self.assertFalse(wire["wait"])
        self.assertEqual(wire["category_rank"], 1)
        self.assertEqual(wire["goal_rank"], 3)
        self.assertEqual(wire["depends_on"], "50")
        self.assertEqual(wire["refs"], ["bench-joint", "bench-apron"])
        self.assertEqual(starts_after(wire), "Starts after 50")
        explicit = normalize_item(
            {
                "id": 1,
                "version": 1,
                "intake_id": "kit-2026",
                "task_id": 1,
                "title": "Named ranks",
                "type": "work",
                "category": "shop",
                "start": "2027-01-01",
                "end": "2027-01-01",
                "category_rank": 9,
                "goal_rank": 4,
                "depends_on": [12, 13],
            }
        )
        self.assertEqual(explicit["category_rank"], 9)
        self.assertEqual(explicit["goal_rank"], 4)
        self.assertEqual(starts_after(explicit), "Starts after 12, 13")
        self.assertEqual(starts_after({"title": "No predecessors"}), "")
        self.assertEqual(starts_after({"depends_on": {"nope": True}}), "")
        catalog = [
            {"id": 2, "task_id": 9, "title": "Not the predecessor", "end": "2026-06-02"},
            {"id": 10, "task_id": 12, "title": "Cut the apron", "end": "2026-06-01"},
            {"id": 11, "task_id": 12, "title": "Cut the apron", "end": "2026-06-04"},
            {"id": 13, "task_id": 13, "title": "Oil the bench", "end": "2026-06-08"},
        ]
        labels = predecessor_labels(explicit, catalog)
        self.assertEqual(labels[0]["title"], "Cut the apron")
        self.assertEqual(labels[0]["end"], "2026-06-04")
        self.assertEqual(labels[1]["title"], "Oil the bench")
        self.assertEqual(starts_after(explicit, catalog), "Starts after Cut the apron, Oil the bench")
        self.assertEqual(predecessor_labels(wire, catalog), [{"id": "50", "title": "50", "end": ""}])
        decoy = dict(explicit)
        decoy["depends_on"] = "2"
        self.assertEqual(predecessor_labels(decoy, catalog)[0]["title"], "2")
        legacy_only = [{"id": "12", "title": "Legacy cut", "end": "2026-01-02"}]
        self.assertEqual(predecessor_labels(explicit, legacy_only)[0]["title"], "Legacy cut")
        legacy = normalize_item(
            {
                "task_id": 14,
                "title": "Quarterly books",
                "type": "work",
                "category": "study",
                "start": "2027-03-21",
                "end": "2027-03-21",
                "h_per_week": 4,
                "depends_on": "12, 13",
            }
        )
        self.assertEqual(legacy["id"], "14@2027-03-21")
        self.assertEqual(legacy["version"], 1)
        self.assertEqual(legacy["category_rank"], 6)
        self.assertEqual(legacy["depends_on"], "12, 13")
        self.assertIsNone(normalize_item({"type": "habit-reserved", "start": "2027-01-01", "end": "2027-01-01"}))

    def test_scroll_count_is_the_length_of_refs(self):
        self.assertEqual(scroll_count({"refs": ["bench-joint", "bench-apron"]}), 2)
        self.assertEqual(scroll_count({"refs": []}), 0)
        self.assertIsNone(scroll_count({"notes": "2 scrolls", "source_note": "3 scrolls"}))
        self.assertIsNone(scroll_count({"refs": "bench-joint"}))
        self.assertIsNone(scroll_count({}))

    def test_planning_run_labels_the_wait_gap(self):
        items = [normalize_item(row) for row in _seed()]
        runs = planning_runs(items)
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual(run["task_id"], 80)
        self.assertEqual(run["sessions"], 5)
        self.assertEqual(run["scrolls"], 2)
        labels = [day["label"] for day in run["days"]]
        self.assertEqual(labels[0], "Day 1 of 5")
        self.assertEqual(labels[1], "Day 2 of 5")
        self.assertEqual(labels[2], "Waiting for info · 2 days")
        self.assertEqual(labels[3], "Waiting for info · 2 days")
        self.assertEqual(labels[4], "Day 3 of 5")
        self.assertEqual(labels[6], "Day 5 of 5")
        self.assertEqual(run["days"][0]["edge"], "start")
        self.assertEqual(run["days"][-1]["edge"], "end")
        self.assertEqual(run["days"][2]["role"], "wait")

    def test_shift_run_moves_every_piece_including_the_wait(self):
        items = [normalize_item(row) for row in _seed()]
        self.assertIsNone(shift_run(items, 14, date(2027, 3, 22)))
        patches = shift_run(items, 901, date(2027, 3, 22))
        self.assertEqual(len(patches), 6)
        by_id = {patch["id"]: patch for patch in patches}
        self.assertEqual(by_id[901]["fields"]["start"], "2027-03-22")
        self.assertEqual(by_id[903]["fields"], {"start": "2027-03-24", "end": "2027-03-25"})
        self.assertEqual(by_id[906]["fields"]["end"], "2027-03-28")
        self.assertEqual(by_id[901]["before"]["start"], "2027-03-15")
        self.assertEqual(shift_run(items, 901, date(2027, 3, 15)), [])
        span = [normalize_item({
            "id": 8,
            "version": 1,
            "intake_id": "kit-2026",
            "task_id": 8,
            "title": "Planner schema",
            "type": "planning",
            "start": "2027-02-05",
            "end": "2027-03-02",
            "hours": 36,
            "category": "study",
            "notes": "2 scrolls",
        })]
        spanned = planning_runs(span)
        self.assertEqual(spanned[0]["sessions"], 1)
        self.assertEqual([day["date"] for day in spanned[0]["days"]], ["2027-02-05"])
        self.assertIsNone(spanned[0]["scrolls"])
        gapped = planning_runs([
            normalize_item({
                "id": 1, "version": 1, "intake_id": "kit-2026", "task_id": 3,
                "title": "Outline", "type": "planning", "start": "2027-03-15",
                "end": "2027-03-15", "category": "shop",
            }),
            normalize_item({
                "id": 2, "version": 1, "intake_id": "kit-2026", "task_id": 3,
                "title": "Outline", "type": "planning", "start": "2027-03-19",
                "end": "2027-03-19", "category": "shop",
            }),
        ])
        self.assertEqual([day["label"] for day in gapped[0]["days"]], ["Day 1 of 2", "Day 2 of 2"])
        self.assertEqual([day["date"] for day in gapped[0]["days"]], ["2027-03-15", "2027-03-19"])
        lone = [normalize_item({
            "id": 1,
            "version": 1,
            "intake_id": "kit-2026",
            "task_id": 8,
            "title": "Planner schema",
            "type": "planning",
            "start": "2027-02-05",
            "end": "2027-03-02",
            "hours": 36,
            "done": False,
            "rank": 1,
            "category": "study",
        })]
        self.assertIsNone(shift_run(lone, 1, date(2027, 2, 8)))

    def test_patch_payload_sends_base_version(self):
        self.assertEqual(
            patch_payload({"version": 3}, {"done": True, "hours": 9}),
            {"done": True, "base_version": 3},
        )
        self.assertEqual(patch_payload({}, {"rank": 10})["base_version"], 1)

    def test_export_plan_id_is_what_generate_returns(self):
        self.assertEqual(export_plan_id("kit-2026"), "plan-kit-2026")
        self.assertEqual(export_plan_id("plan-kit-2026"), "plan-kit-2026")
        self.assertEqual(export_plan_id(""), "")
        self.assertEqual(export_plan_id("  house "), "plan-house")


class ItemsSourceTest(unittest.TestCase):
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
        self.assertIn("fixtures/items.json", loader)
        self.assertIn("Sample data", loader)
        self.assertIn("intake_id", loader)
        self.assertIn("wos.profile", loader)
        self.assertIn("data-profile", loader)
        self.assertIn("data-layout", loader)
        self.assertIn('params.get("mode") === "eink"', loader)
        for name in (
            "weekBounds",
            "moveSpan",
            "moveToWeek",
            "itemSortKey",
            "dayConflicts",
            "normalizeItem",
            "planningRuns",
            "scrollCount",
            "shiftRun",
            "patchPayload",
            "interpretPatch",
        ):
            self.assertIn("function " + name, plan)
        self.assertIn("function startsAfter", plan)
        self.assertIn("function predecessorLabels", plan)
        self.assertIn("function resolvePredecessors", plan)
        self.assertIn("function rememberLookup", plan)
        self.assertIn("function getItemsByTask", loader)
        self.assertIn("function exportPlanId", loader)
        self.assertIn("task_id", loader)
        year = (UI / "year.js").read_text(encoding="utf-8")
        self.assertIn("function dependsIds", year)
        self.assertIn("exportPlanId", year)
        self.assertNotIn("String(row.depends_on)", year)
        sort_key = plan.split("function itemSortKey", 1)[1].split("function compareItems", 1)[0]
        self.assertLess(sort_key.index("category_rank"), sort_key.index("goal_rank"))
        self.assertNotIn("scrolls?", plan)
        self.assertNotIn("source_note next", plan)
        view = (ROOT / "core" / "plan_view.py").read_text(encoding="utf-8")
        self.assertNotIn("scrolls?", view)
        for name in ("resolveProfile", "applyProfile", "applyLayout", "layoutFromViewport", "storedProfile"):
            self.assertIn("function " + name, loader)
        self.assertIn("core.plan_view", plan)
        self.assertNotIn("core.plan_items", plan)
        self.assertNotIn('set("mode"', plan)
        self.assertIn("Changed elsewhere, reloaded.", plan)
        css = (UI / "year.css").read_text(encoding="utf-8")
        board = (UI / "board.css").read_text(encoding="utf-8")
        self.assertIn("262mm", css)
        self.assertIn("188mm", css)
        self.assertIn("Letter", css)
        self.assertIn("A4", css)
        self.assertIn('[data-profile="eink"]', css)
        self.assertIn('[data-profile="phone"]', board)
        self.assertIn('[data-profile="eink"]', board)
        self.assertIn('[data-layout="mobile"]', board)
        self.assertNotIn("data-mode", css)
        self.assertNotIn("data-mode", board)
        letter_w, letter_h = 279.4, 215.9
        a4_w, a4_h = 297.0, 210.0
        sheet_w, sheet_h, margin = 262.0, 188.0, 5.0
        self.assertLessEqual(sheet_w + margin * 2, min(letter_w, a4_w))
        self.assertLessEqual(sheet_h + margin * 2, min(letter_h, a4_h))

    def test_pages_use_profile_and_the_stand_in_is_gone(self):
        self.assertFalse((ROOT / "core" / "plan_items.py").exists())
        server = (ROOT / "core" / "horlogium.py").read_text(encoding="utf-8")
        self.assertNotIn("plan_items", server)
        for name in ("year.html", "week.html", "today.html"):
            text = (UI / name).read_text(encoding="utf-8")
            self.assertIn('getItem("wos.profile")', text)
            self.assertIn('setAttribute("data-profile"', text)
            self.assertIn('setAttribute("data-layout"', text)
            self.assertIn('params.get("mode") === "eink"', text)
            self.assertNotIn("data-mode", text)
            self.assertNotIn("prefers-contrast", text)
        for name in ("year.js", "week.js", "today.js"):
            text = (UI / name).read_text(encoding="utf-8")
            self.assertNotIn("data-mode", text)
            self.assertNotIn('set("mode"', text)
            self.assertIn('getAttribute("data-profile")', text)


if __name__ == "__main__":
    unittest.main()
