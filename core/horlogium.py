"""Horlogium: the year-span labels and the today service.

Span labels
-----------
The year sheet covers 365 days beginning on the plan start: the intake
date, or the earliest scheduled day when the caller does not pass one.
The last day is 364 days after that start. The sheet is not a
January–December calendar. It is also not the planner's anniversary
horizon. In a leap year, 1 January plus 364 days is 30 December, while
the day before the next anniversary is 31 December.

``apps/horlogium/ui/year.js`` copies :func:`format_day`,
:func:`format_span`, and :func:`format_month_label`. Keep the two in
step. ``apps/horlogium/ui/load.js`` function ``decide`` copies
:func:`document_decision`.

* :func:`format_day` — ``Dec 11 2026``
* :func:`format_span` — ``Dec 11 2026 → Dec 10 2027``
* :func:`format_month_label` — ``Dec 2026``, ``Jan 2027``

Today service
-------------
Horlogium is its own service. Checks live in this process's store,
``$WOS_DATA/horlogium/oplog.jsonl`` (or ``~/wos/data`` when ``WOS_DATA``
is unset). The file is append-only JSONL. Undoing a check appends
another ``op: check`` with ``done: false``. Lines are never rewritten.

Plans are read from this store, ``$WOS_DATA/horlogium/plans/<id>.json``
and the sibling ``.tsv``, or from the bundled sample ``kit-2026``.
Horlogium does not open another component's database. The page's host
is ``window.HORLOGIUM_CONFIG.host`` in ``apps/horlogium/ui/config.js``
(empty means this origin). No model is called.

:func:`register` mounts:

* ``GET /api/today?plan=<id>&date=YYYY-MM-DD`` — rows whose span covers
  that date, including waits and recurring occurrences, with ``done``
  taken from the oplog.
* ``POST /api/oplog`` — append one check. Body ``op``, ``plan``,
  ``row_id``, ``date``, ``done``. The server sets ``at``.
* ``GET /api/horlogium/plan/<id>.json`` and ``.tsv`` — the same plan
  files. The year sheet uses these when ``/api/plan/`` has no such id.

``core.plan_items`` is a stand-in for Peon #3's plan service. ``register``
mounts it too: ``GET /api/plan/items`` and ``PATCH /api/plan/items/{id}``.
Replace that module when the real service is wired. See its docstring.

A handler returns a dict or a ``(status, payload)`` pair, or raises
:class:`HTTPError` (the server's class when ``core.server``
imports, otherwise the same shape defined here).

``python -m core.horlogium`` serves the API and the UI on
``127.0.0.1`` (``WOS_PORT``, default 8733).
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

# Days after the start that land on the last day. The span is 365 days
# inclusive: start, plus the 364 days that follow.
SPAN_OFFSET_DAYS = 364

MONTHS_SHORT = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def plan_last_day(start: date) -> date:
    """Return the last day of a 365-day plan that begins on ``start``."""

    start = _as_date(start, "start")
    return start + timedelta(days=SPAN_OFFSET_DAYS)


def format_day(day: date) -> str:
    """Format one day as ``Dec 11 2026``."""

    day = _as_date(day, "day")
    return f"{MONTHS_SHORT[day.month - 1]} {day.day} {day.year}"


def format_span(start: date, end: date | None = None) -> str:
    """Format the header span. ``end`` defaults to :func:`plan_last_day`."""

    start = _as_date(start, "start")
    if end is None:
        end = plan_last_day(start)
    else:
        end = _as_date(end, "end")
    return f"{format_day(start)} → {format_day(end)}"


def format_month_label(year: int, month: int) -> str:
    """Format a month label as ``Dec 2026``. ``month`` is 1–12."""

    if isinstance(year, bool) or not isinstance(year, int):
        raise TypeError("year must be an int")
    if isinstance(month, bool) or not isinstance(month, int):
        raise TypeError("month must be an int")
    if month < 1 or month > 12:
        raise ValueError("month must be 1..12")
    return f"{MONTHS_SHORT[month - 1]} {year}"


def month_labels(start: date, last: date | None = None) -> list[str]:
    """Month labels from ``start`` through ``last``, each with its year.

    The first label is the plan's start month, not January, unless the
    plan starts in January. A span that crosses 1 January yields
    ``Dec 2026`` then ``Jan 2027``.
    """

    start = _as_date(start, "start")
    if last is None:
        last = plan_last_day(start)
    else:
        last = _as_date(last, "last")
    if last < start:
        raise ValueError("last day is before start")
    labels: list[str] = []
    year, month = start.year, start.month
    while True:
        labels.append(format_month_label(year, month))
        if year == last.year and month == last.month:
            return labels
        month += 1
        if month == 13:
            month = 1
            year += 1
        if len(labels) > 24:
            raise ValueError("span is longer than two years")


_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TSV_TYPES = frozenset({"text/tab-separated-values", "text/plain", "text/tsv"})


def document_decision(status: int | None, content_type: str | None, kind: str) -> str:
    """Decide whether a response body may be parsed.

    Returns ``ok``, ``fallback``, or ``error``. ``apps/horlogium/ui/load.js``
    function ``decide`` copies this rule. Keep the two in step. ``status
    is None`` means the request never completed. A 404, a network
    failure, or a body that is not JSON or TSV (an HTML error page, for
    example) is ``fallback``: the page uses ``fixtures/plan.json`` and
    ``fixtures/plan.tsv``. A non-404 failure that still has the expected
    content type is ``error``; the page shows that message and does not
    treat the body as the plan.

    ``kind`` is ``json`` or ``tsv``. JSON accepts ``application/json`` and
    any type ending in ``+json``. TSV accepts
    ``text/tab-separated-values``, ``text/plain``, and ``text/tsv``.
    """

    if kind not in {"json", "tsv"}:
        raise ValueError("kind must be json or tsv")
    if isinstance(status, bool) or not isinstance(status, int):
        return "fallback"
    if status == 404:
        return "fallback"
    media = _media_type(content_type)
    if media in _HTML_TYPES or not _expected_media(media, kind):
        return "fallback"
    if status < 200 or status >= 300:
        return "error"
    return "ok"


def _media_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _expected_media(media: str, kind: str) -> bool:
    if not media:
        return False
    if kind == "json":
        return media == "application/json" or media.endswith("+json")
    return media in _TSV_TYPES


def _as_date(value: object, label: str) -> date:
    if type(value) is not date:
        raise TypeError(f"{label} must be a datetime.date")
    return value


PROMISE = "Do today's list and the year stays on track."
BUNDLED_PLAN_ID = "kit-2026"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

ROUTES = (
    ("GET", "/api/today", "today"),
    ("POST", "/api/oplog", "oplog"),
    ("GET", "/api/horlogium/plan/{plan_file}", "plan_file"),
)

TSV_COLUMNS = (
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
)

_PLAN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ROW_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_BODY = 64 * 1024

_oplog_locks_guard = threading.Lock()
_oplog_locks: dict[str, threading.Lock] = {}

try:
    from core.server import HTTPError as HTTPError
    from core.server import Response as Response
except ImportError:

    class HTTPError(Exception):
        """JSON error. Same constructor as ``core.server.HTTPError``."""

        def __init__(self, status, error, message, headers=None):
            super().__init__(message)
            self.status = status
            self.error = error
            self.message = message
            self.headers = dict(headers or {})

    class Response:
        """Raw body. Same fields ``core.server.Response`` uses."""

        def __init__(self, status=200, payload=None, headers=None, content_type=None):
            self.status = status
            self.payload = payload
            self.headers = dict(headers or {})
            self.content_type = content_type


def register(router: Any) -> None:
    """Mount Today, the oplog, and this service's plan files on ``router``.

    ``core.server`` calls this. The only method used is
    ``add(method, pattern, handler)``.
    """

    handlers = {"today": today, "oplog": post_oplog, "plan_file": plan_file}
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])
    # Stand-in for Peon #3. See core.plan_items.
    from core.plan_items import register as register_plan_items

    register_plan_items(router)


def today(request: Any) -> dict[str, Any]:
    """Rows for one plan date, with oplog done-state merged in."""

    plan_id = _require_plan(request)
    day = _query_date(request)
    rows = _rows_covering(_load_plan(plan_id, _data_dir(request)), day)
    done = _done_map(_data_dir(request), plan_id, day)
    payload_rows = []
    for row in rows:
        row_id = _row_identity(row)
        payload_rows.append(_public_row(row, row_id, done.get(row_id, False)))
    return {
        "plan": plan_id,
        "date": day.isoformat(),
        "when": f"{WEEKDAYS[day.weekday()]} {format_day(day)}",
        "previous": (day - timedelta(days=1)).isoformat(),
        "next": (day + timedelta(days=1)).isoformat(),
        "promise": PROMISE,
        "empty": "Nothing on this day.",
        "rows": payload_rows,
    }


def plan_file(request: Any) -> Any:
    """The plan document ``/api/today`` reads, as ``.json`` or ``.tsv``.

    The year sheet asks the planner's ``/api/plan/`` first. This route is
    the same bytes from Horlogium's own store when that plan is not
    published there.
    """

    params = getattr(request, "params", None) or {}
    name = params.get("plan_file")
    if not isinstance(name, str) or name.count(".") != 1:
        raise HTTPError(404, "not_found", "Not found")
    plan_id, suffix = name.rsplit(".", 1)
    if suffix not in ("json", "tsv") or not _PLAN_ID.fullmatch(plan_id):
        raise HTTPError(404, "not_found", "Not found")
    json_path, tsv_path = _plan_files(plan_id, _data_dir(request))
    path = json_path if suffix == "json" else tsv_path
    if path is None:
        raise HTTPError(404, "not_found", "Unknown plan")
    try:
        payload = path.read_bytes()
    except OSError:
        raise HTTPError(404, "not_found", "Unknown plan") from None
    media = "application/json" if suffix == "json" else "text/tab-separated-values"
    return Response(200, payload, content_type=f"{media}; charset=utf-8")


def post_oplog(request: Any) -> tuple[int, dict[str, Any]]:
    """Append one check. A later check with ``done: false`` is the undo."""

    payload = _json_object(request)
    if payload.get("op") != "check":
        raise HTTPError(400, "bad_request", "op must be check")
    plan_id = _require_text_id(payload.get("plan"), "plan", _PLAN_ID)
    row_id = _require_text_id(payload.get("row_id"), "row_id", _ROW_ID)
    day = _parse_iso(payload.get("date"), "date")
    if "done" not in payload or type(payload.get("done")) is not bool:
        raise HTTPError(400, "bad_request", "done must be true or false")
    rows = _rows_covering(_load_plan(plan_id, _data_dir(request)), day)
    if not any(_row_identity(row) == row_id for row in rows):
        raise HTTPError(404, "not_found", "That row is not on this date")
    record = {
        "op": "check",
        "plan": plan_id,
        "row_id": row_id,
        "date": day.isoformat(),
        "done": payload["done"],
        "at": _now_utc(),
    }
    _append_oplog(_data_dir(request), record)
    return 201, record


def default_data_dir() -> Path:
    """Return ``$WOS_DATA`` or ``~/wos/data`` when the variable is unset."""

    raw = os.environ.get("WOS_DATA", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "wos" / "data"


def ui_dir() -> Path:
    """Return the Horlogium UI directory inside this repository."""

    return Path(__file__).resolve().parents[1] / "apps" / "horlogium" / "ui"


def serve(data_dir: str | Path | None = None, host: str = "127.0.0.1", port: int = 0, ui: str | Path | None = None):
    """Bind the today API and the UI on ``host``. Returns the HTTP server."""

    if host != "127.0.0.1":
        raise ValueError("host must be 127.0.0.1")
    config = _Config(default_data_dir() if data_dir is None else Path(data_dir), ui_dir() if ui is None else Path(ui))
    config.data_dir.mkdir(parents=True, exist_ok=True)
    router = _Router()
    register(router)
    httpd = _Server((host, port), _Handler)
    httpd.horlogium_router = router  # type: ignore[attr-defined]
    httpd.horlogium_config = config  # type: ignore[attr-defined]
    return httpd


def main() -> int:
    raw = os.environ.get("WOS_PORT", "").strip() or "8733"
    try:
        port = int(raw)
    except ValueError:
        print(f"error: WOS_PORT must be an integer, got {raw!r}")
        return 2
    if port < 0 or port > 65535:
        print(f"error: WOS_PORT must be an integer from 0 to 65535, got {raw!r}")
        return 2
    httpd = serve(port=port)
    bound = httpd.server_address[1]
    print(f"Horlogium http://127.0.0.1:{bound}/apps/horlogium/ui/today.html", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0


class _Config:
    def __init__(self, data_dir: Path, ui: Path) -> None:
        self.data_dir = data_dir
        self.ui_dir = ui


class _Server(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _Router:
    """Enough of ``core.server.Router`` to mount and dispatch.

    ``{name}`` captures one path segment, the same way the real router does.
    """

    def __init__(self) -> None:
        self._routes: list[tuple[str, tuple[tuple[str, str], ...], Any]] = []
        self._keys: set[tuple[str, str]] = set()

    def add(self, method: str, pattern: str, handler: Any) -> Any:
        method = method.upper()
        if not pattern.startswith("/api/"):
            raise ValueError(f"API patterns must be under /api/: {pattern!r}")
        key = (method, pattern)
        if key in self._keys:
            raise ValueError(f"route already registered: {method} {pattern}")
        compiled = tuple(_compile_segment(piece) for piece in pattern.split("/") if piece)
        self._keys.add(key)
        self._routes.append((method, compiled, handler))
        return handler

    def lookup(self, method: str, path: str) -> tuple[Any, dict[str, str]]:
        method = method.upper()
        parts = [piece for piece in path.split("/") if piece]
        found = self._match(method, parts)
        if found is None and method == "HEAD":
            found = self._match("GET", parts)
        if found is not None:
            return found
        allow = sorted({route_method for route_method, compiled, _handler in self._routes if _fits(compiled, parts)})
        if allow:
            raise HTTPError(405, "method_not_allowed", "Method not allowed", {"Allow": ", ".join(allow)})
        raise HTTPError(404, "not_found", "Not found")

    def _match(self, method: str, parts: list[str]) -> tuple[Any, dict[str, str]] | None:
        for route_method, compiled, handler in self._routes:
            if route_method != method or len(compiled) != len(parts):
                continue
            params: dict[str, str] = {}
            matched = True
            for got, (kind, value) in zip(parts, compiled):
                if kind == "param":
                    params[value] = got
                elif got != value:
                    matched = False
                    break
            if matched:
                return handler, params
        return None


def _compile_segment(piece: str) -> tuple[str, str]:
    if piece.startswith("{") and piece.endswith("}") and piece[1:-1].isidentifier():
        return ("param", piece[1:-1])
    if "{" in piece or "}" in piece:
        raise ValueError(f"bad pattern segment: {piece}")
    return ("lit", piece)


def _fits(compiled: tuple[tuple[str, str], ...], parts: list[str]) -> bool:
    if len(compiled) != len(parts):
        return False
    for got, (kind, value) in zip(parts, compiled):
        if kind == "lit" and got != value:
            return False
    return True


class _Request:
    def __init__(self, method: str, path: str, query: dict[str, list[str]], body: bytes, config: _Config) -> None:
        self.method = method
        self.path = path
        self.query = query
        self.body = body
        self.params: dict[str, str] = {}
        self.config = config

    def json(self) -> Any:
        if not self.body:
            raise HTTPError(400, "bad_request", "Expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPError(400, "bad_request", "Invalid JSON") from None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Horlogium"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch()

    def _dispatch(self) -> None:
        try:
            self._respond()
        except HTTPError as exc:
            self._send_json(exc.status, {"error": exc.error, "message": exc.message}, exc.headers)
        except Exception:
            self._send_json(500, {"error": "internal_error", "message": "Internal server error"})

    def _respond(self) -> None:
        length = _content_length(self.headers.get("Content-Length"))
        if length > _MAX_BODY:
            raise HTTPError(413, "payload_too_large", "Request body is too large")
        body = self.rfile.read(length) if length else b""
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        if path.startswith("/api/"):
            handler, params = self.server.horlogium_router.lookup(self.command, path.split("?", 1)[0])  # type: ignore[attr-defined]
            request = _Request(
                self.command,
                path,
                parse_qs(parsed.query, keep_blank_values=True),
                body,
                self.server.horlogium_config,  # type: ignore[attr-defined]
            )
            request.params = params
            result = handler(request)
            if isinstance(result, Response) and isinstance(result.payload, (bytes, bytearray)):
                self._send_bytes(result.status, bytes(result.payload), result.content_type or "application/octet-stream")
                return
            status, payload = _normalize(result)
            self._send_json(status, payload)
            return
        if self.command not in ("GET", "HEAD"):
            raise HTTPError(405, "method_not_allowed", "Method not allowed", {"Allow": "GET, HEAD"})
        self._send_file(path)

    def _send_json(self, status: int, payload: Any, extra: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _send_bytes(self, status: int, payload: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _send_file(self, path: str) -> None:
        ui = self.server.horlogium_config.ui_dir  # type: ignore[attr-defined]
        prefix = "/apps/horlogium/ui"
        if path != prefix and not path.startswith(prefix + "/"):
            raise HTTPError(404, "not_found", "Not found")
        rel = path[len(prefix):].lstrip("/")
        if not rel:
            rel = "today.html"
        parts = [part for part in rel.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise HTTPError(403, "forbidden", "Invalid path")
        try:
            root = ui.resolve()
            found = root.joinpath(*parts).resolve() if parts else root
        except (OSError, RuntimeError):
            raise HTTPError(404, "not_found", "Not found") from None
        if not _inside(root, found) or not found.is_file():
            raise HTTPError(404, "not_found", "Not found")
        data = found.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _content_type(found.name))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


for _verb in ("PUT", "PATCH", "DELETE"):
    setattr(_Handler, "do_" + _verb, _Handler._dispatch)


def _normalize(result: Any) -> tuple[int, Any]:
    if (
        isinstance(result, tuple)
        and len(result) == 2
        and isinstance(result[0], int)
        and not isinstance(result[0], bool)
    ):
        return result[0], result[1]
    return 200, result


def _data_dir(request: Any) -> Path:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        return default_data_dir()
    return Path(data_dir)


def _query_first(request: Any, name: str) -> str | None:
    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str):
        return values
    if not isinstance(values, list) or not values:
        return None
    return values[0]


def _require_plan(request: Any) -> str:
    raw = _query_first(request, "plan")
    if raw is None or raw == "":
        return BUNDLED_PLAN_ID
    return _require_text_id(raw, "plan", _PLAN_ID)


def _query_date(request: Any) -> date:
    raw = _query_first(request, "date")
    if raw is None or raw == "":
        return date.today()
    return _parse_iso(raw, "date")


def _parse_iso(value: object, label: str) -> date:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        raise HTTPError(400, "bad_request", f"{label} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPError(400, "bad_request", f"{label} must be YYYY-MM-DD") from None


def _require_text_id(value: object, label: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise HTTPError(400, "bad_request", f"{label} is not valid")
    return value


def _json_object(request: Any) -> dict[str, Any]:
    data = request.json()
    if not isinstance(data, dict):
        raise HTTPError(400, "bad_request", "Expected a JSON object")
    return data


def _load_plan(plan_id: str, data_dir: Path) -> list[dict[str, Any]]:
    json_path, tsv_path = _plan_files(plan_id, data_dir)
    if json_path is None and tsv_path is None:
        raise HTTPError(404, "not_found", "Unknown plan")
    document = _read_json(json_path) if json_path is not None else None
    tsv_rows = _read_tsv(tsv_path) if tsv_path is not None else None
    json_rows = _json_rows(document)
    if tsv_rows is None:
        return json_rows
    extra: dict[tuple[str, str], dict[str, Any]] = {}
    for row in json_rows:
        extra[(_task_id(row), str(row.get("start") or ""))] = row
    merged: list[dict[str, Any]] = []
    for row in tsv_rows:
        hit = extra.get((_task_id(row), str(row.get("start") or "")))
        if hit:
            if hit.get("hours") is not None:
                row["hours"] = hit["hours"]
            if hit.get("notes"):
                row["notes"] = hit["notes"]
            if "wait" in hit:
                row["wait"] = hit["wait"]
            if hit.get("kind"):
                row["kind"] = hit["kind"]
        merged.append(row)
    return merged


def _plan_files(plan_id: str, data_dir: Path) -> tuple[Path | None, Path | None]:
    store = Path(data_dir) / "horlogium" / "plans"
    stored_json = store / f"{plan_id}.json"
    stored_tsv = store / f"{plan_id}.tsv"
    if stored_json.is_file() or stored_tsv.is_file():
        return (stored_json if stored_json.is_file() else None, stored_tsv if stored_tsv.is_file() else None)
    if plan_id == BUNDLED_PLAN_ID:
        fixture = ui_dir() / "fixtures"
        bundled_json = fixture / "plan.json"
        bundled_tsv = fixture / "plan.tsv"
        if bundled_json.is_file() or bundled_tsv.is_file():
            return (
                bundled_json if bundled_json.is_file() else None,
                bundled_tsv if bundled_tsv.is_file() else None,
            )
    return None, None


def _json_rows(document: Any) -> list[dict[str, Any]]:
    if document is None:
        return []
    if isinstance(document, list):
        rows = document
    elif isinstance(document, dict):
        rows = document.get("rows") or []
    else:
        raise HTTPError(500, "internal_error", "The plan file is not valid")
    if not isinstance(rows, list):
        raise HTTPError(500, "internal_error", "The plan file is not valid")
    return [row for row in rows if isinstance(row, dict)]


def _read_json(path: Path | None) -> Any:
    if path is None:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise HTTPError(500, "internal_error", "The plan file is not valid") from None


def _read_tsv(path: Path | None) -> list[dict[str, Any]] | None:
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise HTTPError(500, "internal_error", "The plan file is not valid") from None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return []
    header = lines[0].split("\t")
    if header != list(TSV_COLUMNS):
        raise HTTPError(500, "internal_error", "The plan file is not valid")
    rows = []
    for line in lines[1:]:
        if line == "":
            continue
        cells = line.split("\t")
        if len(cells) != len(TSV_COLUMNS):
            raise HTTPError(500, "internal_error", "The plan file is not valid")
        rows.append({column: _unescape_tsv(cell) for column, cell in zip(TSV_COLUMNS, cells)})
    return rows


def _unescape_tsv(value: str) -> str:
    out: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            if nxt == "\\":
                out.append("\\")
                index += 2
                continue
            if nxt == "n":
                out.append("\n")
                index += 2
                continue
            if nxt == "t":
                out.append("\t")
                index += 2
                continue
        out.append(value[index])
        index += 1
    return "".join(out)


def _rows_covering(rows: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    found = []
    for row in rows:
        if str(row.get("type") or "").strip().lower() == "habit-reserved":
            continue
        start = _row_date(row.get("start"))
        end = _row_date(row.get("end")) or start
        if start is None or end is None or end < start:
            continue
        if start <= day <= end:
            found.append(row)
    return found


def _row_date(value: object) -> date | None:
    if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _task_id(row: dict[str, Any]) -> str:
    for key in ("task_id", "id"):
        value = row.get(key)
        if value is not None and value != "":
            return str(value)
    return ""


def _row_identity(row: dict[str, Any]) -> str:
    ident = _task_id(row) or "row"
    return ident + "@" + str(row.get("start") or "")


def _is_waiting(row: dict[str, Any]) -> bool:
    wait = row.get("wait")
    if wait is True:
        return True
    if isinstance(wait, str) and wait.strip().lower() in {"true", "1", "yes"}:
        return True
    kind = str(row.get("kind") or "").strip().lower()
    if kind == "wait":
        return True
    return str(row.get("type") or "").strip().lower() == "wait"


def _hours_value(row: dict[str, Any]) -> Any:
    if row.get("hours") is not None and row.get("hours") != "":
        return row.get("hours")
    weekly = row.get("h_per_week")
    if weekly is None or weekly == "":
        return None
    try:
        return float(weekly)
    except (TypeError, ValueError):
        return None


def _hours_label(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(number):
        return ""
    text = f"{number:.6f}".rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        text = "0"
    return text + " h"


def _public_row(row: dict[str, Any], row_id: str, done: bool) -> dict[str, Any]:
    waiting = _is_waiting(row)
    title = str(row.get("title") or "").strip() or "Untitled"
    hours = _hours_value(row)
    task_raw = row.get("task_id", row.get("id"))
    task_id: int | str | None
    if isinstance(task_raw, bool) or task_raw is None or task_raw == "":
        task_id = None
    elif isinstance(task_raw, int):
        task_id = task_raw
    else:
        text = str(task_raw)
        task_id = int(text) if text.isdigit() else text
    return {
        "row_id": row_id,
        "task_id": task_id,
        "title": title,
        "display": "Waiting" if waiting else title,
        "hours": hours,
        "hours_label": _hours_label(hours),
        "type": str(row.get("type") or ""),
        "category": str(row.get("category") or ""),
        "waiting": waiting,
        "recurring": str(row.get("type") or "").strip().lower() == "recurring",
        "done": done,
        "start": str(row.get("start") or ""),
        "end": str(row.get("end") or row.get("start") or ""),
    }


def _oplog_path(data_dir: Path) -> Path:
    return Path(data_dir) / "horlogium" / "oplog.jsonl"


def _oplog_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _oplog_locks_guard:
        lock = _oplog_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _oplog_locks[key] = lock
        return lock


def _append_oplog(data_dir: Path, record: dict[str, Any]) -> None:
    path = _oplog_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _oplog_lock(path):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())


def _done_map(data_dir: Path, plan_id: str, day: date) -> dict[str, bool]:
    path = _oplog_path(data_dir)
    if not path.is_file():
        return {}
    iso = day.isoformat()
    found: dict[str, bool] = {}
    with _oplog_lock(path):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return {}
    for line in text.split("\n"):
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("op") != "check" or record.get("plan") != plan_id or record.get("date") != iso:
            continue
        row_id = record.get("row_id")
        done = record.get("done")
        if not isinstance(row_id, str) or type(done) is not bool:
            continue
        found[row_id] = done
    return found


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _content_length(raw: str | None) -> int:
    if raw is None or raw == "":
        return 0
    try:
        length = int(raw)
    except ValueError:
        raise HTTPError(400, "bad_request", "Bad Content-Length") from None
    if length < 0:
        raise HTTPError(400, "bad_request", "Bad Content-Length")
    return length


def _content_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix == ".html":
        return "text/html; charset=utf-8"
    if suffix == ".css":
        return "text/css; charset=utf-8"
    if suffix == ".js":
        return "text/javascript; charset=utf-8"
    if suffix == ".json":
        return "application/json; charset=utf-8"
    if suffix == ".tsv":
        return "text/tab-separated-values; charset=utf-8"
    return "application/octet-stream"


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


if __name__ == "__main__":
    raise SystemExit(main())
