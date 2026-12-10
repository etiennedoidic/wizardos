"""HTTP routes for plan export.

There is no other router in this repo. ``GET /api/plan/<id>.json``,
``GET /api/plan/<id>.tsv``, and ``GET /api/plan/<id>.ics`` schedule the
plan and return :func:`core.plan_export.render_json`, ``render_tsv``, or
``render_ics``. ``<id>`` is one path segment, percent-decoded, and looked
up as ``category.plan``. An unknown id, or any other path, is 404.

Query string, all optional:

================  ============================================================
Parameter         Meaning
================  ============================================================
``intake_date``   ``YYYY-MM-DD``. Default: the current UTC date.
``horizon_end``   ``YYYY-MM-DD``. Default: the planner's anniversary horizon.
``hours_per_week`` Weekly pool. Default: 40.
``goal_rank``     Comma-separated goal ids, best first. Default: category
                  sort order, then category id, then goal id.
``blocked_dates`` Comma-separated ``YYYY-MM-DD`` days.
``dtstamp``       ``YYYYMMDDTHHMMSSZ``, used only by ``.ics``. Default: now.
================  ============================================================

A bad parameter is 400. Any method other than GET is 405 with ``Allow: GET``.
Content types are ``application/json``, ``text/tab-separated-values``, and
``text/calendar``, each with ``charset=utf-8``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from core.plan_export import (
    PlanExportError,
    ScheduledPlan,
    render_ics,
    render_json,
    render_tsv,
    schedule_plan,
)
from core.planner import PlannerError
from core.tasks import Store

_PATH = re.compile(r"^/api/plan/([^/]+)\.(json|tsv|ics)$")
_DTSTAMP = re.compile(r"^\d{8}T\d{6}Z$")

_CONTENT_TYPES = {
    "json": "application/json; charset=utf-8",
    "tsv": "text/tab-separated-values; charset=utf-8",
    "ics": "text/calendar; charset=utf-8",
}

Response = tuple[int, str, bytes, list[tuple[str, str]]]


def dispatch(store: Store, method: str, target: str) -> Response:
    """Answer one request. ``target`` is the path plus query string."""

    if method != "GET":
        return (
            405,
            "text/plain; charset=utf-8",
            b"method not allowed\n",
            [("Allow", "GET")],
        )
    parsed = urlsplit(target)
    match = _PATH.fullmatch(parsed.path)
    if match is None:
        return (404, "text/plain; charset=utf-8", b"not found\n", [])
    plan_id = unquote(match.group(1))
    if not plan_id or "/" in plan_id or "\\" in plan_id:
        return (404, "text/plain; charset=utf-8", b"not found\n", [])
    extension = match.group(2)
    try:
        options = _options(parse_qs(parsed.query, keep_blank_values=False))
        scheduled = schedule_plan(store, plan_id, **options["schedule"])
    except (PlannerError, PlanExportError, ValueError) as exc:
        body = f"bad request: {exc}\n".encode("utf-8")
        return (400, "text/plain; charset=utf-8", body, [])
    if scheduled is None:
        return (404, "text/plain; charset=utf-8", b"unknown plan\n", [])
    body = _render(scheduled, extension, options["dtstamp"])
    return (200, _CONTENT_TYPES[extension], body, [])


def make_handler(store: Store) -> type[BaseHTTPRequestHandler]:
    """Handler class bound to ``store``. Serve it with :class:`http.server.HTTPServer`."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "WizardOS/0.1"
        protocol_version = "HTTP/1.0"

        def do_GET(self) -> None:  # noqa: N802
            status, content_type, body, extra = dispatch(store, "GET", self.path)
            self._send(status, content_type, body, extra)

        def do_POST(self) -> None:  # noqa: N802
            self._method_not_allowed()

        do_PUT = do_POST
        do_DELETE = do_POST
        do_PATCH = do_POST

        def _method_not_allowed(self) -> None:
            body = b"method not allowed\n"
            self._send(405, "text/plain; charset=utf-8", body, [("Allow", "GET")])

        def _send(
            self,
            status: int,
            content_type: str,
            body: bytes,
            extra: list[tuple[str, str]],
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in extra:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            return

    return Handler


def serve(store: Store, host: str = "127.0.0.1", port: int = 8765) -> None:
    """Serve plan routes until interrupted. The store is used on this thread."""

    httpd = HTTPServer((host, port), make_handler(store))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return
    finally:
        httpd.server_close()


def _render(scheduled: ScheduledPlan, extension: str, dtstamp: datetime | None) -> bytes:
    if extension == "json":
        return render_json(scheduled)
    if extension == "tsv":
        return render_tsv(scheduled)
    return render_ics(scheduled, dtstamp=dtstamp)


def _options(query: Mapping[str, list[str]]) -> dict[str, Any]:
    schedule: dict[str, Any] = {}
    if "intake_date" in query:
        schedule["intake_date"] = _one(query, "intake_date")
    if "horizon_end" in query:
        schedule["horizon_end"] = _one(query, "horizon_end")
    if "hours_per_week" in query:
        schedule["hours_per_week"] = _number(_one(query, "hours_per_week"))
    if "goal_rank" in query:
        schedule["goal_rank"] = _ints(_one(query, "goal_rank"), "goal_rank")
    if "blocked_dates" in query:
        schedule["blocked_dates"] = _dates(_one(query, "blocked_dates"))
    dtstamp = None
    if "dtstamp" in query:
        dtstamp = _dtstamp(_one(query, "dtstamp"))
    return {"schedule": schedule, "dtstamp": dtstamp}


def _one(query: Mapping[str, list[str]], name: str) -> str:
    values = query.get(name) or []
    if not values or values[0] == "":
        raise PlanExportError(f"{name} is empty")
    return values[0]


def _number(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise PlanExportError("hours_per_week must be a number") from exc
    return number


def _ints(value: str, label: str) -> list[int]:
    parts = [part.strip() for part in value.split(",") if part.strip()]
    parsed: list[int] = []
    for part in parts:
        if part.startswith("-"):
            digits = part[1:]
        else:
            digits = part
        if not digits.isdigit():
            raise PlanExportError(f"{label} must be comma-separated integers")
        parsed.append(int(part))
    return parsed


def _dates(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _dtstamp(value: str) -> datetime:
    if _DTSTAMP.fullmatch(value) is None:
        raise PlanExportError("dtstamp must be YYYYMMDDTHHMMSSZ")
    try:
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ")
    except ValueError as exc:
        raise PlanExportError("dtstamp must be YYYYMMDDTHHMMSSZ") from exc
    return parsed.replace(tzinfo=timezone.utc)
