"""Habit-log detector, store, route, and HTTP client.

The inbox notes come from the autofile fixtures. Other sentences in this
file are synthetic examples of the same pattern.
"""

from __future__ import annotations

import ast
import json
import os
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from core.habit_log import (
    ROUTES,
    ConflictError,
    HabitLogError,
    HabitLogStore,
    NotFoundError,
    detect_habit_log,
    log_id_for,
    register,
)
from core.habit_log_client import HabitLogClient, HabitLogClientError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "autofile"
CREATED = "2026-12-11T18:30:00Z"


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _inbox(text: str, note_id: str = "note-1", created: str = CREATED) -> dict[str, str]:
    return {"id": note_id, "text": text, "created": created}


class _Request:
    def __init__(self, body: bytes, params: dict[str, str], data_dir: Path) -> None:
        self.body = body
        self.params = params
        self.config = type("Config", (), {"data_dir": data_dir})()

    def json(self):
        if not self.body:
            raise HabitLogError("expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HabitLogError("invalid JSON") from exc


class _Router:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], object] = {}

    def add(self, method: str, pattern: str, handler) -> None:
        self.routes[(method, pattern)] = handler


def _normalize(result):
    if (
        isinstance(result, tuple)
        and len(result) == 2
        and isinstance(result[0], int)
        and not isinstance(result[0], bool)
    ):
        return result
    return 200, result


def _match(routes, method: str, path: str):
    parts = [piece for piece in path.split("/") if piece]
    for (route_method, pattern), handler in routes.items():
        if route_method != method:
            continue
        expected = [piece for piece in pattern.split("/") if piece]
        if len(expected) != len(parts):
            continue
        params: dict[str, str] = {}
        matched = True
        for got, want in zip(parts, expected):
            if want.startswith("{") and want.endswith("}"):
                params[want[1:-1]] = urllib.parse.unquote(got)
            elif got != want:
                matched = False
                break
        if matched:
            return handler, params
    return None, {}


class _HabitHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def _dispatch(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        path = self.path.split("?", 1)[0]
        handler, params = _match(self.server.routes, self.command, path)
        if handler is None:
            status, payload = 404, {"error": "not_found", "message": "Not found"}
        else:
            request = _Request(body, params, self.server.data_dir)
            status, payload = _normalize(handler(request))
        raw = json.dumps(payload).encode("utf-8") + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)


class _HabitServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, data_dir: Path) -> None:
        super().__init__(("127.0.0.1", 0), _HabitHandler)
        router = _Router()
        register(router)
        self.routes = router.routes
        self.data_dir = data_dir


class DetectTest(unittest.TestCase):
    def test_fixtures_match_expected_placements(self) -> None:
        notes = {note["id"]: note for note in _load("inbox.json")}
        for placement in _load("placements.json"):
            detected = detect_habit_log(notes[placement["inbox_id"]])
            self.assertEqual(detected, placement["habit_log"])

    def test_fixture_habit_fields(self) -> None:
        note = next(item for item in _load("inbox.json") if item["id"] == "inbox-habit-line")
        detected = detect_habit_log(note)
        self.assertIsNotNone(detected)
        assert detected is not None
        self.assertEqual(detected["habit"], "bass line")
        self.assertEqual(detected["minutes"], 20)
        self.assertEqual(detected["date"], "2026-12-11")
        self.assertEqual(detected["chapter"], "log")
        self.assertEqual(detected["kind"], "habit-log")
        self.assertEqual(detected["derived_from"], note["id"])

    def test_for_and_words_between(self) -> None:
        self.assertEqual(
            detect_habit_log(_inbox("practiced bass line for 20 minutes"))["habit"],
            "bass line",
        )
        self.assertEqual(
            detect_habit_log(_inbox("practiced bass line in the practice room 20 minutes"))["habit"],
            "bass line in the practice room",
        )
        self.assertEqual(
            detect_habit_log(_inbox("Practiced scales 1 minute."))["minutes"],
            1,
        )
        self.assertEqual(
            detect_habit_log(_inbox("Practiced Bass Line 20 MINUTES"))["habit"],
            "Bass Line",
        )

    def test_first_match_wins(self) -> None:
        detected = detect_habit_log(
            _inbox("practiced scales 10 minutes then practiced bass line 20 minutes")
        )
        self.assertEqual(detected["habit"], "scales")
        self.assertEqual(detected["minutes"], 10)

    def test_non_matches(self) -> None:
        for text in (
            "practiced bass line",
            "bass line 20 minutes",
            "practiced bass line for twenty minutes",
            "unpracticed bass line 20 minutes",
            "practiced for 20 minutes",
            "practiced ... 20 minutes",
        ):
            self.assertIsNone(detect_habit_log(_inbox(text)), text)

    def test_dates(self) -> None:
        self.assertEqual(
            detect_habit_log(_inbox("practiced bass line 20 minutes", created="2026-12-11"))["date"],
            "2026-12-11",
        )
        self.assertEqual(
            detect_habit_log(
                _inbox("practiced bass line 20 minutes", created="2026-12-11T18:30:00.123456Z")
            )["date"],
            "2026-12-11",
        )
        self.assertEqual(
            detect_habit_log(
                _inbox("practiced bass line 20 minutes", created="2026-12-12T03:30:00+05:00")
            )["date"],
            "2026-12-11",
        )
        self.assertEqual(
            detect_habit_log(
                _inbox("practiced bass line 20 minutes", created="2026-12-11T23:30:00")
            )["date"],
            "2026-12-11",
        )

    def test_bad_note_is_an_error(self) -> None:
        with self.assertRaises(HabitLogError):
            detect_habit_log({"text": "practiced bass line 20 minutes", "created": CREATED})
        with self.assertRaises(HabitLogError):
            detect_habit_log(_inbox("practiced bass line 20 minutes", created="tomorrow"))
        with self.assertRaises(HabitLogError):
            detect_habit_log(_inbox("practiced bass line 20 minutes", note_id="../x"))
        with self.assertRaises(HabitLogError):
            detect_habit_log(["practiced bass line 20 minutes"])

    def test_ai_off_still_detects_the_fixture(self) -> None:
        note = next(item for item in _load("inbox.json") if item["id"] == "inbox-habit-line")
        previous = os.environ.get("WOS_AI")
        os.environ["WOS_AI"] = "off"
        try:
            self.assertEqual(detect_habit_log(note)["habit"], "bass line")
        finally:
            if previous is None:
                os.environ.pop("WOS_AI", None)
            else:
                os.environ["WOS_AI"] = previous


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.store = HabitLogStore(self.data)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_save_is_idempotent_and_conflicts(self) -> None:
        detected = detect_habit_log(_inbox("practiced bass line 20 minutes", note_id="inbox-habit-line"))
        first, created = self.store.save(detected)
        self.assertTrue(created)
        self.assertEqual(first["id"], "log-inbox-habit-line")
        self.assertEqual(log_id_for("inbox-habit-line"), first["id"])
        again, created_again = self.store.save(detected)
        self.assertFalse(created_again)
        self.assertEqual(again, first)
        changed = dict(detected)
        changed["minutes"] = 5
        with self.assertRaises(ConflictError):
            self.store.save(changed)
        self.assertEqual(self.store.get(first["id"])["minutes"], 20)
        self.assertEqual([path.name for path in self.data.iterdir()], ["habit-log"])
        self.assertFalse((self.data / "grimoire").exists())

    def test_list_orders_by_date(self) -> None:
        early = detect_habit_log(_inbox("practiced scales 15 minutes", note_id="early", created="2026-12-10T12:00:00Z"))
        late = detect_habit_log(_inbox("practiced chords 30 minutes", note_id="late", created="2026-12-12T12:00:00Z"))
        self.store.save(late)
        self.store.save(early)
        self.assertEqual([note["id"] for note in self.store.list_notes()], ["log-early", "log-late"])
        with self.assertRaises(NotFoundError):
            self.store.get("log-missing")

    def test_rejects_a_bool_minute_count(self) -> None:
        detected = detect_habit_log(_inbox("practiced bass line 20 minutes"))
        detected["minutes"] = True
        with self.assertRaises(HabitLogError):
            self.store.save(detected)


class RouteTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.router = _Router()
        register(self.router)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_register_adds_the_routes(self) -> None:
        self.assertEqual(
            [(method, pattern) for method, pattern in self.router.routes],
            list(ROUTES),
        )

    def test_post_fixtures_stores_only_the_habit(self) -> None:
        placed = {item["inbox_id"]: item for item in _load("placements.json")}
        stored = None
        for note in _load("inbox.json"):
            status, payload = self._post(note)
            expected = placed[note["id"]]["habit_log"]
            if expected is None:
                self.assertEqual((status, payload), (200, {"detected": False}))
            else:
                self.assertEqual(status, 201)
                self.assertEqual(payload["habit"], expected["habit"])
                self.assertEqual(payload["minutes"], expected["minutes"])
                self.assertEqual(payload["date"], expected["date"])
                self.assertEqual(payload["derived_from"], note["id"])
                self.assertEqual(payload["chapter"], "log")
                stored = payload
        status, listed = self._call("GET", "/api/habit-log", b"")
        self.assertEqual(status, 200)
        self.assertEqual(listed, [stored])
        status, fetched = self._call("GET", "/api/habit-log/" + stored["id"], b"")
        self.assertEqual((status, fetched), (200, stored))
        status, missing = self._call("GET", "/api/habit-log/log-missing", b"")
        self.assertEqual(status, 404)
        self.assertEqual(missing["error"], "not_found")

    def test_replay_and_conflict(self) -> None:
        note = _inbox("practiced bass line 20 minutes", note_id="inbox-habit-line")
        first_status, first = self._post(note)
        self.assertEqual(first_status, 201)
        again_status, again = self._post(note)
        self.assertEqual(again_status, 200)
        self.assertEqual(again, first)
        other = _inbox("practiced scales 10 minutes", note_id="inbox-habit-line")
        status, payload = self._post(other)
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "conflict")
        self.assertEqual(self._post(note)[1]["minutes"], 20)

    def test_bad_json(self) -> None:
        status, payload = self._call("POST", "/api/habit-log", b"[]")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad_request")
        status, payload = self._call("POST", "/api/habit-log", b"not json")
        self.assertEqual(status, 400)
        status, payload = self._post({"id": "inbox-habit-line"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad_request")

    def test_non_habit_does_not_create_the_store(self) -> None:
        marketing = next(item for item in _load("inbox.json") if item["id"] == "inbox-hyphi-marketing")
        self._post(marketing)
        self.assertFalse((self.data / "habit-log").exists())

    def _post(self, note: dict) -> tuple[int, object]:
        body = json.dumps(note).encode("utf-8")
        return self._call("POST", "/api/habit-log", body)

    def _call(self, method: str, path: str, body: bytes):
        handler, params = _match(self.router.routes, method, path)
        self.assertIsNotNone(handler)
        request = _Request(body, params, self.data)
        return _normalize(handler(request))


class ClientTest(unittest.TestCase):
    def test_client_module_is_http_only(self) -> None:
        path = Path(__file__).resolve().parents[1] / "core" / "habit_log_client.py"
        modules = _imported_modules(path)
        self.assertEqual(
            set(modules),
            {"__future__", "json", "os", "urllib.error", "urllib.request", "collections.abc", "typing"},
        )
        self.assertFalse(any(name.startswith("core.") for name in modules))
        service_modules = _imported_modules(Path(__file__).resolve().parents[1] / "core" / "habit_log.py")
        self.assertEqual(
            set(service_modules),
            {
                "__future__",
                "json",
                "os",
                "re",
                "tempfile",
                "threading",
                "collections.abc",
                "datetime",
                "pathlib",
                "typing",
            },
        )

    def test_host_url_comes_from_config(self) -> None:
        with self.assertRaises(HabitLogClientError) as raised:
            HabitLogClient.from_config({})
        self.assertIn("WOS_URL", str(raised.exception))
        client = HabitLogClient.from_config({"WOS_URL": "http://127.0.0.1:8733/"})
        self.assertEqual(client.base_url, "http://127.0.0.1:8733")
        with self.assertRaises(HabitLogClientError):
            HabitLogClient("ftp://127.0.0.1")
        with self.assertRaises(HabitLogClientError):
            client.get("../secret")

    def test_round_trip_over_http(self) -> None:
        tmp = TemporaryDirectory()
        httpd = _HabitServer(Path(tmp.name))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(thread.join, 5)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        port = httpd.server_address[1]
        client = HabitLogClient(f"http://127.0.0.1:{port}")
        notes = {note["id"]: note for note in _load("inbox.json")}
        placed = {item["inbox_id"]: item["habit_log"] for item in _load("placements.json")}
        habit_body = None
        for note_id, note in notes.items():
            body = client.detect(note)
            expected = placed[note_id]
            if expected is None:
                self.assertEqual(body, {"detected": False})
            else:
                self.assertEqual(body["habit"], expected["habit"])
                self.assertEqual(body["minutes"], expected["minutes"])
                self.assertEqual(body["date"], expected["date"])
                self.assertEqual(body["derived_from"], note["id"])
                habit_body = body
        self.assertEqual(client.list_notes(), [habit_body])
        self.assertEqual(client.get(habit_body["id"]), habit_body)
        status, replay = _raw(port, "POST", "/api/habit-log", notes["inbox-habit-line"])
        self.assertEqual(status, 200)
        self.assertEqual(replay["id"], habit_body["id"])
        status, conflict = _raw(
            port,
            "POST",
            "/api/habit-log",
            _inbox("practiced scales 10 minutes", note_id="inbox-habit-line"),
        )
        self.assertEqual(status, 409)
        self.assertEqual(conflict["error"], "conflict")
        self.assertEqual(len(client.list_notes()), 1)
        with self.assertRaises(HabitLogClientError) as raised:
            client.get("log-missing")
        self.assertEqual(raised.exception.status, 404)
        status, bad = _raw_bytes(port, "POST", "/api/habit-log", b"[]")
        self.assertEqual(status, 400)
        self.assertEqual(bad["error"], "bad_request")
        self.assertFalse((Path(tmp.name) / "grimoire").exists())


def _imported_modules(path: Path) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def _raw(port: int, method: str, path: str, payload: dict) -> tuple[int, object]:
    return _raw_bytes(port, method, path, json.dumps(payload).encode("utf-8"))


def _raw_bytes(port: int, method: str, path: str, body: bytes) -> tuple[int, object]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
