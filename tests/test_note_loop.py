"""Grimoire note loop: tree, notes, Scarab lines, proposals, and thread.

The fake server speaks the client contract in ``core.note_loop``.
``grimoire.js`` copies those helpers. Horlogium itself does not
register the Peon #3 routes; a missing route is the fixture.
"""

import json
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.horlogium import serve  # noqa: E402
from core.note_loop import (  # noqa: E402
    AI_OFF,
    CHANGED_ELSEWHERE,
    FIXTURE_NOTES,
    FIXTURE_PROPOSALS,
    FIXTURE_THREAD,
    FIXTURE_TREE,
    SAMPLE_LABEL,
    USER_FOLDER,
    destination_label,
    human_marker,
    note_from_fixture,
    open_proposals,
    parse_note,
    parse_proposals,
    parse_thread,
    parse_tree,
    scarab_availability,
    scarab_marker,
    thread_send_body,
    undo_conflict,
)

UI = ROOT / "apps" / "horlogium" / "ui"
TREE = json.loads((UI / "fixtures" / "grimoire-tree.json").read_text(encoding="utf-8"))
NOTES = json.loads((UI / "fixtures" / "grimoire-notes.json").read_text(encoding="utf-8"))
PROPOSALS = json.loads((UI / "fixtures" / "scarab-proposals.json").read_text(encoding="utf-8"))
THREAD = json.loads((UI / "fixtures" / "scarab-thread.json").read_text(encoding="utf-8"))


class _Log:
    def __init__(self):
        self.undos = []
        self.accepts = []
        self.dismisses = []
        self.thread_posts = []
        self.runs = 0
        self.ai_off = False
        self.undo_conflict = False
        self.lock = threading.Lock()


LOG = _Log()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, status, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/grimoire/tree":
            self._send(200, TREE)
            return
        if path.startswith("/api/grimoire/notes/"):
            note_id = path.rsplit("/", 1)[-1]
            note = next((item for item in NOTES.get("notes") or [] if item.get("id") == note_id), None)
            if not note:
                self._send(404, {"error": "not_found", "message": "Not found"})
                return
            self._send(200, note)
            return
        if path == "/api/scarab/proposals":
            self._send(200, PROPOSALS)
            return
        if path == "/api/scarab/thread":
            self._send(200, THREAD)
            return
        if path == "/api/scarab/run":
            if LOG.ai_off:
                self._send(503, {"error": "ai_off", "message": "WOS_AI=off"})
                return
            self._send(405, {"error": "method_not_allowed", "message": "POST only"})
            return
        self._send(404, {"error": "not_found", "message": "Not found"})

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        body = self._body()
        if path.startswith("/api/llm_actions/") and path.endswith("/undo"):
            action_id = path.split("/")[3]
            with LOG.lock:
                LOG.undos.append(action_id)
                conflict = LOG.undo_conflict
            if conflict:
                self._send(409, {"error": "conflict", "message": CHANGED_ELSEWHERE})
                return
            self._send(200, {"id": action_id, "undone": True})
            return
        if path.startswith("/api/scarab/proposals/") and path.endswith("/accept"):
            proposal_id = path.split("/")[4]
            with LOG.lock:
                LOG.accepts.append(proposal_id)
            self._send(200, {"id": proposal_id, "status": "accepted"})
            return
        if path.startswith("/api/scarab/proposals/") and path.endswith("/dismiss"):
            proposal_id = path.split("/")[4]
            with LOG.lock:
                LOG.dismisses.append(proposal_id)
            self._send(200, {"id": proposal_id, "status": "dismissed"})
            return
        if path == "/api/scarab/thread":
            if LOG.ai_off:
                self._send(503, {"error": "ai_off", "message": "WOS_AI=off"})
                return
            with LOG.lock:
                LOG.thread_posts.append(body)
            self._send(200, {"ok": True, "text": body.get("text")})
            return
        if path == "/api/scarab/run":
            if LOG.ai_off:
                self._send(503, {"error": "ai_off", "message": "WOS_AI=off"})
                return
            with LOG.lock:
                LOG.runs += 1
            self._send(200, {"status": "ok", "ran": True})
            return
        self._send(404, {"error": "not_found", "message": "Not found"})


def _get(port, path):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", path)
    response = conn.getresponse()
    payload = response.read()
    conn.close()
    return response.status, payload


def _post(port, path, payload):
    raw = json.dumps(payload).encode("utf-8")
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("POST", path, body=raw, headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, body


class NoteLoopParseTest(unittest.TestCase):
    def test_tree_keeps_three_titled_sections(self):
        tree = parse_tree(TREE)
        self.assertEqual([section["id"] for section in tree["sections"]], ["etienne", "formatted", "agent"])
        self.assertEqual(TREE["user"], "etienne")
        self.assertIn("etienne/inbox", TREE["directories"])
        self.assertEqual(tree["sections"][0]["folder"], USER_FOLDER)
        titles = [note["title"] for note in tree["sections"][0]["notes"]]
        self.assertIn("Workbench top", titles)
        self.assertIn("Start pepper seeds", titles)
        self.assertNotIn("etienne-workbench-top", titles)
        self.assertEqual(
            [note["title"] for note in tree["sections"][1]["notes"]],
            ["Workbench top", "Pepper seed calendar"],
        )
        mapped = parse_tree(
            {
                "etienne": [{"id": "n1", "title": "Turn the beds"}],
                "formatted": [],
                "agent": [{"id": "a1", "title": "Scarab filing log"}],
            }
        )
        self.assertEqual(mapped["sections"][0]["notes"][0]["title"], "Turn the beds")
        self.assertEqual(mapped["sections"][2]["folder"], "agent/")

    def test_note_separates_human_text_from_scarab_line(self):
        note = note_from_fixture(NOTES, "etienne-workbench-top")
        self.assertIsNotNone(note)
        self.assertEqual(note["title"], "Workbench top")
        self.assertEqual(note["section"], "etienne")
        self.assertEqual(note["author"], "human")
        self.assertIn("straightedge", note["body"])
        self.assertIsNone(human_marker(note))
        self.assertEqual(note["scarab_note"]["action_id"], "1201")
        self.assertIn("bench joint", note["scarab_note"]["text"])
        self.assertEqual(scarab_marker(), "✦ Scarab")
        formatted = note_from_fixture(NOTES, "formatted-workbench-top")
        self.assertEqual(human_marker(formatted), "✦ formatted")
        agent = note_from_fixture(NOTES, "agent-shop-inventory")
        self.assertEqual(human_marker(agent), "✦ drafted")
        bare = parse_note({"id": "x", "title": "Pine scrap", "body": "Short lengths."})
        self.assertEqual(bare["folder"], "etienne/")
        self.assertIsNone(bare["scarab_note"])

    def test_proposals_name_planner_or_task_wizard(self):
        rows = parse_proposals(PROPOSALS)
        self.assertEqual(len(rows), 4)
        labels = {row["id"]: row["destination_label"] for row in rows}
        self.assertEqual(labels["1"], "Planner")
        self.assertEqual(labels["2"], "Task Wizard")
        self.assertEqual(labels["4"], "Grimoire")
        self.assertEqual(rows[0]["status"], "pending")
        self.assertEqual(destination_label({"kind": "todo"}), "Task Wizard")
        self.assertEqual(destination_label({"destination": "task-wizard"}), "Task Wizard")
        opened = open_proposals(rows + [{"id": "done", "title": "Done", "status": "accepted"}])
        self.assertEqual([row["id"] for row in opened], [row["id"] for row in rows])
        bare = parse_proposals([{"id": "p9", "summary": "Hold a morning", "kind": "schedule"}])
        self.assertEqual(bare[0]["destination_label"], "Planner")

    def test_thread_keeps_user_and_scarab_apart(self):
        messages = parse_thread(THREAD)
        roles = [message["role"] for message in messages]
        self.assertEqual(roles[0], "user")
        self.assertIn("scarab", roles)
        kinds = {message["kind"] for message in messages}
        self.assertIn("question", kinds)
        self.assertIn("delete_confirm", kinds)
        unsure = [message for message in messages if message["kind"] == "question"][0]
        self.assertEqual(unsure["note_id"], "etienne-january-lumber")
        delete = [message for message in messages if message["kind"] == "delete_confirm"][0]
        self.assertTrue(delete["requires_confirm"])
        self.assertEqual(delete["proposal_id"], "4")
        self.assertEqual(thread_send_body("Find the lumber note.")["text"], "Find the lumber note.")

    def test_ai_off_and_undo_conflict(self):
        self.assertEqual(scarab_availability(405), "ready")
        self.assertEqual(scarab_availability(200), "ready")
        self.assertEqual(scarab_availability(404), "off")
        self.assertEqual(scarab_availability(503), "off")
        self.assertEqual(scarab_availability(None), "off")
        self.assertTrue(undo_conflict(409))
        self.assertFalse(undo_conflict(200))
        self.assertEqual(CHANGED_ELSEWHERE, "Changed elsewhere.")
        self.assertEqual(AI_OFF, "AI is off")
        self.assertEqual(SAMPLE_LABEL, "Sample data")


class NoteLoopFixtureTest(unittest.TestCase):
    def test_fixtures_are_synthetic_workshop_notes(self):
        blob = json.dumps({"tree": TREE, "notes": NOTES, "proposals": PROPOSALS, "thread": THREAD})
        self.assertIn("etienne/", blob)
        self.assertIn("Workbench top", blob)
        self.assertIn("pepper", blob.lower())
        self.assertNotIn("@", blob)
        for note in NOTES["notes"]:
            self.assertTrue(note["title"])
            self.assertNotEqual(note["title"], note["id"])
            self.assertIn("content", note)

    def test_horlogium_serves_the_grimoire_page_and_fixtures(self):
        tmp = TemporaryDirectory()
        httpd = serve(data_dir=tmp.name, port=0)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        port = httpd.server_address[1]
        try:
            status, page = _get(port, "/apps/horlogium/ui/grimoire.html")
            self.assertEqual(status, 200)
            html = page.decode("utf-8")
            self.assertIn("Grimoire", html)
            self.assertIn("Run Scarab now", html)
            self.assertIn('data-profile', html)
            status, tree = _get(port, "/apps/horlogium/ui/fixtures/grimoire-tree.json")
            self.assertEqual(status, 200)
            payload = json.loads(tree.decode("utf-8"))
            self.assertEqual(payload["user"], "etienne")
            self.assertEqual(parse_tree(payload)["sections"][0]["folder"], "etienne/")
            status, missing = _get(port, "/api/grimoire/tree")
            self.assertEqual(status, 404)
            status, scarab = _get(port, "/api/scarab/run")
            self.assertEqual(status, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)
            tmp.cleanup()


class NoteLoopApiTest(unittest.TestCase):
    def setUp(self):
        LOG.undos = []
        LOG.accepts = []
        LOG.dismisses = []
        LOG.thread_posts = []
        LOG.runs = 0
        LOG.ai_off = False
        LOG.undo_conflict = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def test_live_routes_return_the_contract(self):
        status, raw = _get(self.port, "/api/grimoire/tree")
        self.assertEqual(status, 200)
        tree = parse_tree(json.loads(raw.decode("utf-8")))
        self.assertEqual(len(tree["sections"]), 3)
        status, raw = _get(self.port, "/api/grimoire/notes/etienne-january-lumber")
        self.assertEqual(status, 200)
        note = parse_note(json.loads(raw.decode("utf-8")))
        self.assertEqual(note["title"], "January lumber")
        self.assertEqual(note["scarab_note"]["action_id"], "1202")
        status, raw = _get(self.port, "/api/scarab/proposals")
        self.assertEqual(status, 200)
        self.assertEqual(len(parse_proposals(json.loads(raw.decode("utf-8")))), 4)
        status, raw = _get(self.port, "/api/scarab/thread")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(parse_thread(json.loads(raw.decode("utf-8")))), 4)

    def test_accept_dismiss_undo_and_run(self):
        status, raw = _post(self.port, "/api/scarab/proposals/1/accept", {})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["status"], "accepted")
        status, raw = _post(self.port, "/api/scarab/proposals/2/dismiss", {})
        self.assertEqual(status, 200)
        self.assertEqual(LOG.accepts, ["1"])
        self.assertEqual(LOG.dismisses, ["2"])
        status, raw = _post(self.port, "/api/llm_actions/1201/undo", {})
        self.assertEqual(status, 200)
        self.assertEqual(LOG.undos, ["1201"])
        status, raw = _post(self.port, "/api/scarab/thread", {"text": "Refile January lumber under shop."})
        self.assertEqual(status, 200)
        self.assertEqual(LOG.thread_posts[0]["text"], "Refile January lumber under shop.")
        status, raw = _post(self.port, "/api/scarab/run", {})
        self.assertEqual(status, 200)
        self.assertEqual(LOG.runs, 1)
        status, _ = _get(self.port, "/api/scarab/run")
        self.assertEqual(scarab_availability(status), "ready")

    def test_undo_conflict_keeps_the_line(self):
        LOG.undo_conflict = True
        status, raw = _post(self.port, "/api/llm_actions/1201/undo", {})
        self.assertEqual(status, 409)
        self.assertTrue(undo_conflict(status))
        self.assertIn(CHANGED_ELSEWHERE, raw.decode("utf-8"))

    def test_wos_ai_off_is_503_and_reads_still_work(self):
        LOG.ai_off = True
        status, raw = _get(self.port, "/api/scarab/run")
        self.assertEqual(status, 503)
        self.assertEqual(scarab_availability(status), "off")
        self.assertIn("WOS_AI=off", raw.decode("utf-8"))
        status, _ = _post(self.port, "/api/scarab/run", {})
        self.assertEqual(status, 503)
        status, _ = _post(self.port, "/api/scarab/thread", {"text": "Find lumber"})
        self.assertEqual(status, 503)
        status, raw = _get(self.port, "/api/grimoire/tree")
        self.assertEqual(status, 200)
        status, raw = _get(self.port, "/api/grimoire/notes/etienne-workbench-top")
        self.assertEqual(status, 200)
        note = parse_note(json.loads(raw.decode("utf-8")))
        self.assertTrue(note["scarab_note"]["text"])
        status, raw = _get(self.port, "/api/scarab/proposals")
        self.assertEqual(status, 200)
        status, raw = _post(self.port, "/api/scarab/proposals/3/accept", {})
        self.assertEqual(status, 200)
        status, raw = _post(self.port, "/api/llm_actions/1201/undo", {})
        self.assertEqual(status, 200)
        status, raw = _get(self.port, "/api/scarab/thread")
        self.assertEqual(status, 200)


class NoteLoopUiTest(unittest.TestCase):
    def test_pages_link_to_grimoire_and_keep_profiles(self):
        for name in ("today.html", "week.html", "year.html", "review.html", "grimoire.html"):
            html = (UI / name).read_text(encoding="utf-8")
            self.assertIn("grimoire.html", html)
            self.assertIn('href="skin-system6.css"', html)
            self.assertIn("profile-toggle", html)
            self.assertIn("Desktop", html)
            self.assertIn("Phone", html)
            self.assertIn("E-ink", html)
        today = (UI / "today.html").read_text(encoding="utf-8")
        self.assertIn(">Day<", today)
        self.assertIn(">Week<", today)
        self.assertIn(">Year<", today)
        self.assertIn(">Review<", today)
        self.assertIn(">Grimoire<", today)
        page = (UI / "grimoire.html").read_text(encoding="utf-8")
        self.assertIn('src="load.js"', page)
        self.assertIn('src="grimoire.js"', page)
        self.assertIn("etienne/", (UI / "fixtures" / "grimoire-tree.json").read_text(encoding="utf-8"))
        self.assertIn("Sample data", page)
        self.assertIn("AI is off", page)
        self.assertIn('id="confirm-shade"', page)
        self.assertIn("modal-shade", page)
        self.assertIn("Previous page", page)

    def test_client_copies_the_contract(self):
        js = (UI / "grimoire.js").read_text(encoding="utf-8")
        loader = (UI / "load.js").read_text(encoding="utf-8")
        mirror = (ROOT / "core" / "note_loop.py").read_text(encoding="utf-8")
        for name in (
            "parseTree",
            "parseNote",
            "parseProposals",
            "parseThread",
            "destinationLabel",
            "scarabAvailability",
            "undoConflict",
            "humanMarker",
            "scarabMarker",
        ):
            self.assertIn("function " + name, js)
        self.assertIn("Changed elsewhere.", js)
        self.assertIn("AI is off", js)
        self.assertIn("✦ Scarab", js)
        self.assertIn('"/api/grimoire/tree"', loader)
        self.assertIn('"/api/grimoire/notes/"', loader)
        self.assertIn('"/api/scarab/proposals"', loader)
        self.assertIn('"accept"', loader)
        self.assertIn('"dismiss"', loader)
        self.assertIn("postProposalAccept", loader)
        self.assertIn("postProposalDismiss", loader)
        self.assertIn('"/api/scarab/thread"', loader)
        self.assertIn('"/api/scarab/run"', loader)
        self.assertIn('"/undo"', loader)
        self.assertIn(FIXTURE_TREE, loader)
        self.assertIn(FIXTURE_NOTES, loader)
        self.assertIn(FIXTURE_PROPOSALS, loader)
        self.assertIn(FIXTURE_THREAD, loader)
        self.assertIn("GET /api/grimoire/tree", mirror)
        self.assertIn("GET /api/grimoire/notes/{id}", mirror)
        self.assertIn("POST /api/scarab/run", mirror)
        self.assertIn("WOS_AI=off", mirror)
        css = (UI / "grimoire.css").read_text(encoding="utf-8")
        skin = (UI / "skin-system6.css").read_text(encoding="utf-8")
        self.assertIn('[data-profile="phone"]', css)
        self.assertIn('[data-profile="eink"]', css)
        self.assertIn("min-height: 44px", css)
        self.assertIn("background: #fff", css)
        self.assertIn("repeating-linear-gradient", skin)
        self.assertNotIn("repeating-linear-gradient", css)
        self.assertIn("title-knockout", (UI / "grimoire.html").read_text(encoding="utf-8"))
        self.assertIn("is-default", js)
        self.assertIn("Escape", js)
        self.assertIn("focusin", js)

    def test_phone_and_eink_rules_stay_on_the_page(self):
        html = (UI / "grimoire.html").read_text(encoding="utf-8")
        self.assertIn('profile !== "phone"', html)
        self.assertIn('data-profile", profile', html)
        self.assertIn('mode") === "eink"', html)
        js = (UI / "grimoire.js").read_text(encoding="utf-8")
        self.assertIn('getAttribute("data-profile") === "eink"', js)
        self.assertIn("Page ", js)
        css = (UI / "grimoire.css").read_text(encoding="utf-8")
        self.assertIn('html[data-profile="eink"] .pager', css)
        board = (UI / "board.css").read_text(encoding="utf-8")
        self.assertIn('html[data-profile="eink"] .pager', board)


if __name__ == "__main__":
    unittest.main()
