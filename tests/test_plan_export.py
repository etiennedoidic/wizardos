"""Golden exports and HTTP routes for one synthetic plan. No personal notes."""

from __future__ import annotations

import json
import re
import sqlite3
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from core.plan_export import (
    TSV_COLUMNS,
    register,
    recur_to_rrule,
    render_ics,
    render_json,
    render_tsv,
    schedule_plan,
)
from core.tasks import Store

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "plan-export"
DTSTAMP = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
QUERY = (
    "intake_date=2026-01-05"
    "&horizon_end=2026-02-28"
    "&hours_per_week=24"
    "&blocked_dates=2026-01-07,2026-01-21"
    "&dtstamp=20260115T120000Z"
)
HEADER = "id\ttitle\tcategory\ttype\tstart\tend\th_per_week\test_source\tgoal\tdepends_on\tcost\tsource_note\twait\trefs"


def build_kit_store() -> Store:
    """Plan ``kit-2026``. Ids are creation order in a fresh database."""

    store = Store.open(":memory:")
    workshop = store.create_category("Workshop", plan="kit-2026", sort_order=0)
    health = store.create_category("Health", plan="kit-2026", sort_order=1)
    ignored = store.create_category("Ignored", plan="other-2026", sort_order=0)
    ship = store.create_goal(workshop.id, "Ship the kit")
    loose = store.create_goal(health.id, "Stay loose")
    elsewhere = store.create_goal(ignored.id, "Elsewhere")
    store.create_purchase(2500, "2026-01-02", description="Parts kit", goal_id=ship.id)
    store.create_purchase(-500, "2026-01-03", description="Rebate", goal_id=ship.id)
    store.create_purchase(800, "2026-01-04", description="Mat", category_id=health.id)
    store.create_purchase(
        99999,
        "2026-01-04",
        description="Not in kit",
        goal_id=elsewhere.id,
    )
    outline = store.create_task(
        "Outline the kit",
        "planning",
        goal_id=ship.id,
        est_minutes=240,
        est_source="fixture",
        source_note="alpha\tbeta\ncafé, extra",
    )
    sprint = store.create_task(
        "Build, phase; one",
        "sprint",
        goal_id=ship.id,
        parent_id=outline.id,
        est_minutes=1440,
        est_source="fixture",
        sprint_days=3,
        source_note="synth\\kit",
    )
    store.create_task(
        "Checklist",
        "planning",
        goal_id=ship.id,
        parent_id=sprint.id,
        est_minutes=120,
        est_source="fixture",
    )
    store.create_task(
        "Monday review",
        "recurring",
        goal_id=loose.id,
        est_minutes=60,
        est_source="fixture",
        recur="weekly on monday",
    )
    store.create_task(
        "Month end",
        "recurring",
        goal_id=loose.id,
        est_minutes=90,
        est_source="fixture",
        recur="monthly on day 31",
    )
    store.create_task(
        "Write the blurb",
        "work",
        goal_id=ship.id,
        parent_id=sprint.id,
        est_minutes=180,
        est_source="fixture",
        source_note="plain",
    )
    store.create_task(
        "Café ping",
        "recurring",
        goal_id=loose.id,
        est_minutes=30,
        est_source="fixture",
        recur="weekly on wednesday",
    )
    store.create_task(
        "Rest block",
        "habit-reserved",
        goal_id=loose.id,
        est_minutes=30,
    )
    store.create_task(
        "Too big",
        "work",
        goal_id=ship.id,
        est_minutes=800 * 60,
        est_source="fixture",
    )
    store.create_task(
        "Do not export",
        "work",
        goal_id=elsewhere.id,
        est_minutes=60,
        est_source="fixture",
    )
    notes = store.create_category("Notes", plan="synth kit", sort_order=0)
    note_goal = store.create_goal(notes.id, "Note")
    store.create_task(
        "Margin note",
        "work",
        goal_id=note_goal.id,
        est_minutes=60,
        est_source="fixture",
    )
    return store


def schedule_kit(store: Store):
    return schedule_plan(
        store,
        "kit-2026",
        intake_date="2026-01-05",
        horizon_end="2026-02-28",
        hours_per_week=24,
        blocked_dates=["2026-01-07", "2026-01-21"],
    )


def _unfold(payload: bytes) -> list[str]:
    text = payload.decode("utf-8")
    physical = text.split("\r\n")
    if physical and physical[-1] == "":
        physical.pop()
    logical: list[str] = []
    for line in physical:
        if len(line.encode("utf-8")) > 75:
            raise AssertionError(f"line longer than 75 octets: {line!r}")
        line.encode("utf-8").decode("utf-8")
        if line.startswith((" ", "\t")):
            if not logical:
                raise AssertionError("continuation without a starting line")
            logical[-1] += line[1:]
        else:
            logical.append(line)
    return logical


class KitExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = build_kit_store()
        scheduled = schedule_kit(self.store)
        self.assertIsNotNone(scheduled)
        assert scheduled is not None
        self.plan = scheduled

    def tearDown(self) -> None:
        self.store.close()

    def test_json_matches_the_fixture(self) -> None:
        body = render_json(self.plan)
        self.assertEqual(body, self.plan.result.to_json().encode("utf-8"))
        self.assertEqual(body, (FIXTURES / "kit-2026.json").read_bytes())
        payload = json.loads(body)
        self.assertEqual(list(payload), ["rows", "overload_weeks", "unscheduled"])
        self.assertEqual(len(payload["rows"]), 28)
        self.assertEqual(payload["overload_weeks"], [])
        reasons = {row["task_id"]: row["reason"] for row in payload["unscheduled"]}
        self.assertEqual(
            reasons,
            {
                8: "out of scope",
                9: "insufficient capacity before horizon",
            },
        )
        titles = {row["title"] for row in payload["rows"]}
        self.assertIn("Café ping", titles)
        self.assertNotIn("Do not export", titles)
        self.assertNotIn("Too big", titles)
        sprint = next(row for row in payload["rows"] if row["task_id"] == 2)
        self.assertEqual(sprint["start"], "2026-01-11")
        self.assertEqual(sprint["end"], "2026-01-13")
        self.assertEqual(sprint["hours"], 24.0)
        outline_rows = [row for row in payload["rows"] if row["task_id"] == 1]
        self.assertEqual(len(outline_rows), 5)
        self.assertEqual(outline_rows[0]["start"], "2026-01-05")
        self.assertEqual(outline_rows[-1]["end"], "2026-01-10")
        self.assertTrue(
            all(
                row["hours"] == 1.5
                and row["refs"] == []
                and row["category_rank"] == 1
                and row["goal_rank"] == 1
                and row["depends_on"] == []
                for row in outline_rows
            )
        )
        review = next(row for row in payload["rows"] if row["title"] == "Monday review")
        self.assertEqual(review["category_rank"], 2)
        self.assertEqual(review["goal_rank"], 1)
        self.assertEqual(review["depends_on"], [])
        blurb = next(row for row in payload["rows"] if row["task_id"] == 6)
        self.assertEqual(blurb["start"], "2026-01-14")
        self.assertEqual(blurb["end"], "2026-01-14")

    def test_tsv_matches_the_fixture(self) -> None:
        body = render_tsv(self.plan)
        self.assertEqual(body, (FIXTURES / "kit-2026.tsv").read_bytes())
        text = body.decode("utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertNotIn("\r", text)
        lines = text.splitlines()
        self.assertEqual(lines[0], HEADER)
        self.assertEqual(lines[0].split("\t"), list(TSV_COLUMNS))
        self.assertEqual(len(lines), 29)
        for line in lines:
            self.assertEqual(line.count("\t"), len(TSV_COLUMNS) - 1)
        self.assertIn(
            "4\tMonday review\tHealth\trecurring\t2026-01-05\t2026-01-05\t1\tfixture\tStay loose\t\t\t\tfalse\t",
            lines,
        )
        self.assertIn(
            "1\tOutline the kit\tWorkshop\tplanning\t2026-01-05\t2026-01-05\t1.5\tfixture\tShip the kit\t\t2000\talpha\\tbeta\\ncafé, extra\tfalse\t",
            lines,
        )
        self.assertIn(
            "2\tBuild, phase; one\tWorkshop\tsprint\t2026-01-11\t2026-01-13\t12\tfixture\tShip the kit\t1,3\t2000\tsynth\\\\kit\tfalse\t",
            lines,
        )
        self.assertIn(
            "3\tChecklist\tWorkshop\tplanning\t2026-01-05\t2026-01-05\t1.5\tfixture\tShip the kit\t2\t2000\t\tfalse\t",
            lines,
        )
        self.assertIn(
            "6\tWrite the blurb\tWorkshop\twork\t2026-01-14\t2026-01-14\t3\tfixture\tShip the kit\t2\t2000\tplain\tfalse\t",
            lines,
        )
        self.assertIn(
            "7\tCafé ping\tHealth\trecurring\t2026-01-14\t2026-01-14\t0.5\tfixture\tStay loose\t\t\t\tfalse\t",
            lines,
        )
        self.assertIn(
            "5\tMonth end\tHealth\trecurring\t2026-01-31\t2026-01-31\t1.5\tfixture\tStay loose\t\t\t\tfalse\t",
            lines,
        )
        self.assertNotIn("Do not export", text)
        self.assertNotIn("Too big", text)
        self.assertNotIn("99999", text)
        self.assertNotIn("\t800\t", text)

    def test_ics_matches_the_fixture(self) -> None:
        body = render_ics(self.plan, dtstamp=DTSTAMP)
        self.assertEqual(body, (FIXTURES / "kit-2026.ics").read_bytes())
        self.assertTrue(body.endswith(b"\r\n"))
        self.assertNotIn(b"\n", body.replace(b"\r\n", b""))
        for line in body.split(b"\r\n"):
            if line:
                self.assertLessEqual(len(line), 75)
                line.decode("utf-8")
        logical = _unfold(body)
        self.assertEqual(logical[0], "BEGIN:VCALENDAR")
        self.assertIn("VERSION:2.0", logical)
        self.assertIn("PRODID:-//WizardOS//Plan Export//EN", logical)
        self.assertEqual(logical[-1], "END:VCALENDAR")
        uids = [line for line in logical if line.startswith("UID:")]
        self.assertEqual(
            uids,
            [
                "UID:kit-2026-task-1@wizardos",
                "UID:kit-2026-task-3@wizardos",
                "UID:kit-2026-task-4@wizardos",
                "UID:kit-2026-task-2@wizardos",
                "UID:kit-2026-task-6@wizardos",
                "UID:kit-2026-task-7@wizardos",
                "UID:kit-2026-task-5@wizardos",
            ],
        )
        self.assertTrue(all(line == "DTSTAMP:20260115T120000Z" for line in logical if line.startswith("DTSTAMP:")))
        joined = "\n".join(logical)
        self.assertIn("SUMMARY:Build\\, phase\\; one", joined)
        self.assertIn("DTSTART;VALUE=DATE:20260111", joined)
        self.assertIn("DTEND;VALUE=DATE:20260114", joined)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260223", joined)
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=WE;UNTIL=20260225", joined)
        self.assertIn("EXDATE;VALUE=DATE:20260121", joined)
        self.assertIn("RRULE:FREQ=MONTHLY;BYMONTHDAY=31;UNTIL=20260228", joined)
        self.assertIn("RDATE;VALUE=DATE:20260228", joined)
        self.assertIn("source_note: alpha\tbeta\\ncafé\\, extra", joined)
        self.assertNotIn("Do not export", joined)
        self.assertNotIn("Too big", joined)
        self.assertNotIn("Rest block", joined)
        other = render_ics(
            self.plan,
            dtstamp=datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc),
        )
        self.assertNotEqual(other, body)
        self.assertIn(b"DTSTAMP:20260201T000000Z", other)

    def test_unknown_plan_is_absent(self) -> None:
        self.assertIsNone(schedule_plan(self.store, "missing"))
        self.assertIsNone(schedule_plan(self.store, ""))
        self.assertIsNone(schedule_plan(self.store, 2026))  # type: ignore[arg-type]


class ExportDetailTests(unittest.TestCase):
    def test_rrule_translation(self) -> None:
        cases = {
            "daily": "FREQ=DAILY",
            "every 1 day": "FREQ=DAILY",
            "weekdays": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "mon-fri": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "monday-friday": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "weekly": "FREQ=WEEKLY",
            "weekly on monday": "FREQ=WEEKLY;BYDAY=MO",
            "Weekly on Monday.": "FREQ=WEEKLY;BYDAY=MO",
            "biweekly": "FREQ=WEEKLY;INTERVAL=2",
            "biweekly on fri": "FREQ=WEEKLY;INTERVAL=2;BYDAY=FR",
            "every 3 days": "FREQ=DAILY;INTERVAL=3",
            "every 2 weeks": "FREQ=WEEKLY;INTERVAL=2",
            "every 2 weeks on tue": "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU",
            "monthly": "FREQ=MONTHLY",
            "monthly on day 31": "FREQ=MONTHLY;BYMONTHDAY=31",
            "every 2 months": "FREQ=MONTHLY;INTERVAL=2",
            "every 2 months on day 15": "FREQ=MONTHLY;INTERVAL=2;BYMONTHDAY=15",
            "yearly": None,
            "every 0 days": None,
            None: None,
            "  ": None,
        }
        for text, expected in cases.items():
            with self.subTest(recur=text):
                self.assertEqual(recur_to_rrule(text), expected)

    def test_mixed_currency_and_category_cost(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        shop = store.create_category("Shop", plan="ledger")
        goal = store.create_goal(shop.id, "Buy")
        store.create_purchase(1500, "2026-01-02", currency="EUR", goal_id=goal.id)
        store.create_purchase(2000, "2026-01-03", currency="USD", goal_id=goal.id)
        store.create_purchase(800, "2026-01-04", category_id=shop.id, description="Shelf")
        store.create_task(
            "Parts\ttab",
            "work",
            goal_id=goal.id,
            est_minutes=60,
            est_source="fixture",
        )
        store.create_task(
            "Shelf",
            "work",
            category_id=shop.id,
            est_minutes=60,
            est_source="fixture",
        )
        scheduled = schedule_plan(
            store,
            "ledger",
            intake_date="2026-01-05",
            horizon_end="2026-01-11",
            hours_per_week=40,
        )
        assert scheduled is not None
        text = render_tsv(scheduled).decode("utf-8")
        self.assertIn("\t1500 EUR,2000 USD\t", text)
        self.assertIn("\t800\t", text)
        self.assertIn("Parts\\ttab", text)

    def test_missing_estimate_uses_the_spell_source(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        area = store.create_category("Area", plan="spell")
        store.create_task("Loose end", "work", category_id=area.id)
        scheduled = schedule_plan(
            store,
            "spell",
            intake_date="2026-01-05",
            horizon_end="2026-01-11",
        )
        assert scheduled is not None
        self.assertEqual(scheduled.tasks[1].est_source, "default:work")
        line = render_tsv(scheduled).decode("utf-8").splitlines()[1]
        self.assertIn("\tdefault:work\t", line)
        self.assertIn("\t2\t", line)

    def test_empty_plan_is_a_real_plan(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        store.create_category("Empty", plan="empty-2026")
        scheduled = schedule_plan(
            store,
            "empty-2026",
            intake_date="2026-01-05",
            horizon_end="2026-01-11",
        )
        assert scheduled is not None
        self.assertEqual(json.loads(render_json(scheduled))["rows"], [])
        self.assertEqual(render_tsv(scheduled).decode("utf-8"), HEADER + "\n")
        logical = _unfold(render_ics(scheduled, dtstamp=DTSTAMP))
        self.assertEqual(
            logical,
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//WizardOS//Plan Export//EN",
                "CALSCALE:GREGORIAN",
                "METHOD:PUBLISH",
                "END:VCALENDAR",
            ],
        )

    def test_long_unicode_summary_folds_on_character_boundaries(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        area = store.create_category("Area", plan="fold")
        store.create_task("A" * 40 + "é" + "B" * 80, "work", category_id=area.id, est_minutes=60)
        scheduled = schedule_plan(
            store,
            "fold",
            intake_date="2026-01-05",
            horizon_end="2026-01-11",
        )
        assert scheduled is not None
        body = render_ics(scheduled, dtstamp=DTSTAMP)
        for line in body.split(b"\r\n"):
            if line:
                self.assertLessEqual(len(line), 75)
                line.decode("utf-8")
        joined = "\n".join(_unfold(body))
        self.assertIn("A" * 40 + "é" + "B" * 80, joined)

    def test_fixed_commitment_is_forwarded(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        store.create_category("Area", plan="commit")
        scheduled = schedule_plan(
            store,
            "commit",
            intake_date="2026-01-05",
            horizon_end="2026-01-11",
            hours_per_week=40,
            fixed_commitments=[{"week": "2026-W02", "hours": 48}],
        )
        assert scheduled is not None
        self.assertEqual(scheduled.result.overload_weeks[0].iso_week, "2026-W02")
        self.assertEqual(scheduled.result.overload_weeks[0].demand_hours, 48.0)


class _Config:
    """Request config. ``store`` is what ``plan_export.register`` reads."""

    def __init__(self, store: Store) -> None:
        self.store = store


class _Request:
    def __init__(self, method, path, query, headers, body, params, config):
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.body = body
        self.params = params
        self.config = config


class _LookupError(Exception):
    """Same fields ``wizardos.core.server.HTTPError`` carries out of ``lookup``."""

    def __init__(self, status, headers=None):
        super().__init__(status)
        self.status = status
        self.headers = dict(headers or {})


class _RouterStub:
    """``Router.add`` / ``lookup`` without ``wizardos.core.server``.

    ``peon2/server`` is not merged onto this branch, so that router is not
    importable here. This stub is the stand-in. Patterns must sit under
    ``/api/``. ``{name}`` captures one whole segment (a suffix such as
    ``{id}.json`` is rejected). First match wins. HEAD falls back to GET.
    A fitting path with the wrong method is 405 and sets ``Allow``.
    """

    _METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
    _PARAM = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, tuple, object]] = []
        self._keys: set[tuple[str, str]] = set()

    def add(self, method, pattern, handler):
        method = method.upper()
        if method not in self._METHODS:
            raise ValueError(f"unsupported method {method}")
        if not isinstance(pattern, str) or not (
            pattern.startswith("/api/") or pattern == "/api"
        ):
            raise ValueError(f"API patterns must be under /api/: {pattern!r}")
        if len(pattern) > 1:
            pattern = pattern.rstrip("/")
        key = (method, pattern)
        if key in self._keys:
            raise ValueError(f"route already registered: {method} {pattern}")
        compiled = []
        for piece in pattern.split("/"):
            if not piece:
                continue
            match = self._PARAM.fullmatch(piece)
            if match:
                compiled.append(("param", match.group(1)))
            elif "{" in piece or "}" in piece:
                raise ValueError(f"bad pattern: {pattern}")
            else:
                compiled.append(("lit", piece))
        self._keys.add(key)
        self.routes.append((method, pattern, tuple(compiled), handler))
        return handler

    def lookup(self, method, parts):
        method = method.upper()
        found = self._match(method, parts)
        if found is None and method == "HEAD":
            found = self._match("GET", parts)
        if found is not None:
            return found
        allow = sorted(
            {
                route_method
                for route_method, _pattern, compiled, _handler in self.routes
                if _fits(compiled, parts)
            }
        )
        if allow:
            raise _LookupError(405, {"Allow": ", ".join(allow)})
        raise _LookupError(404)


    def _match(self, method, parts):
        for route_method, _pattern, compiled, handler in self.routes:
            if route_method != method or len(compiled) != len(parts):
                continue
            params = {}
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


def _fits(compiled, parts) -> bool:
    if len(compiled) != len(parts):
        return False
    for got, (kind, value) in zip(parts, compiled):
        if kind == "lit" and got != value:
            return False
    return True


def _load_router():
    """The shared router when this tree can import it, otherwise the stub."""

    try:
        from wizardos.core.server import Router
    except ImportError:
        return _RouterStub, "_RouterStub"
    return Router, "wizardos.core.server.Router"


_Router, ROUTER_NAME = _load_router()


def _encode(result) -> tuple[int, str, bytes, dict]:
    """Bytes and ``content_type`` pass through, as ``encode_response`` does."""

    if (
        isinstance(result, tuple)
        and len(result) == 2
        and type(result[0]) is int
    ):
        status, payload = result
        headers: dict = {}
        content_type = None
    elif hasattr(result, "status") and hasattr(result, "payload"):
        status = result.status
        payload = result.payload
        headers = dict(getattr(result, "headers", None) or {})
        content_type = getattr(result, "content_type", None)
    else:
        status, payload, headers, content_type = 200, result, {}, None
    if payload is None:
        body = b""
        content_type = content_type or "application/octet-stream"
    elif isinstance(payload, (dict, list)):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        content_type = content_type or "application/json; charset=utf-8"
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
        content_type = content_type or "text/plain; charset=utf-8"
    elif isinstance(payload, bytes):
        body = payload
        content_type = content_type or "application/octet-stream"
    else:
        raise AssertionError(type(payload))
    return status, content_type, body, headers


def _invoke(router, method: str, target: str, config: _Config) -> dict[str, object]:
    """Dispatch one target through ``router.lookup``.

    ``lookup`` 404 and 405 stay the plan-export text responses (``not
    found``, ``method not allowed`` with ``Allow``). The shared server
    would encode its own ``HTTPError`` as JSON; these tests keep the
    status, content type, and body the plan routes already had.
    """

    parsed = urlsplit(target)
    parts: list[str] = []
    if "\\" not in parsed.path and "\x00" not in parsed.path:
        for raw in parsed.path.split("/"):
            if not raw or raw == ".":
                continue
            decoded = unquote(raw)
            if decoded in ("", "."):
                continue
            if decoded == ".." or "/" in decoded or "\\" in decoded or "\x00" in decoded:
                parts = []
                break
            parts.append(decoded)
    try:
        handler, params = router.lookup(method, parts)
    except Exception as exc:
        status = getattr(exc, "status", None)
        headers = getattr(exc, "headers", None) or {}
        if status == 405:
            return {
                "status": 405,
                "type": "text/plain; charset=utf-8",
                "body": b"method not allowed\n",
                "allow": headers.get("Allow"),
            }
        if status == 404:
            return {
                "status": 404,
                "type": "text/plain; charset=utf-8",
                "body": b"not found\n",
                "allow": None,
            }
        raise
    request = _Request(
        method.upper(),
        parsed.path,
        parse_qs(parsed.query, keep_blank_values=True),
        {},
        b"",
        params,
        config,
    )
    status, content_type, body, headers = _encode(handler(request))
    return {
        "status": status,
        "type": content_type,
        "body": body,
        "allow": headers.get("Allow"),
    }


class RouteTests(unittest.TestCase):
    """Mounted with :func:`core.plan_export.register`.

    ``ROUTER_NAME`` is ``wizardos.core.server.Router`` when that module
    imports, and ``_RouterStub`` otherwise. This branch does not contain
    ``peon2/server``, so the suite uses the stub.
    """

    def setUp(self) -> None:
        self.store = build_kit_store()
        self.router = _Router()
        register(self.router)
        self.config = _Config(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def request(self, path: str, method: str = "GET") -> dict[str, object]:
        return _invoke(self.router, method, path, self.config)

    def test_documents_which_router(self) -> None:
        self.assertIn(ROUTER_NAME, {"wizardos.core.server.Router", "_RouterStub"})
        self.assertIsInstance(self.router, _Router)
        # Documented choice: this branch has no wizardos.core.server, so
        # the suite mounts on _RouterStub (same add/lookup contract).
        self.assertEqual(ROUTER_NAME, "_RouterStub")
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        self.assertEqual(mounted, [("GET", "/api/plan/{plan_file}")])
        with self.assertRaises(ValueError):
            register(self.router)

    def test_routes_match_fixtures(self) -> None:
        expected = {
            "json": (
                "application/json; charset=utf-8",
                (FIXTURES / "kit-2026.json").read_bytes(),
            ),
            "tsv": (
                "text/tab-separated-values; charset=utf-8",
                (FIXTURES / "kit-2026.tsv").read_bytes(),
            ),
            "ics": (
                "text/calendar; charset=utf-8",
                (FIXTURES / "kit-2026.ics").read_bytes(),
            ),
        }
        for extension, (content_type, body) in expected.items():
            with self.subTest(extension=extension):
                result = self.request(f"/api/plan/kit-2026.{extension}?{QUERY}")
                self.assertEqual(result["status"], 200)
                self.assertEqual(result["type"], content_type)
                self.assertEqual(result["body"], body)

    def test_unknown_plan_and_path_are_404(self) -> None:
        missing = self.request("/api/plan/no-such-plan.json")
        self.assertEqual(missing["status"], 404)
        self.assertEqual(missing["type"], "text/plain; charset=utf-8")
        self.assertEqual(missing["body"], b"unknown plan\n")
        for path in ("/", "/api/plan/kit-2026", "/api/plan/kit-2026.xml", "/api/plan/kit-2026.JSON"):
            with self.subTest(path=path):
                result = self.request(path)
                self.assertEqual(result["status"], 404)
                self.assertEqual(result["type"], "text/plain; charset=utf-8")
                self.assertEqual(result["body"], b"not found\n")

    def test_post_is_405(self) -> None:
        result = self.request("/api/plan/kit-2026.json", method="POST")
        self.assertEqual(result["status"], 405)
        self.assertEqual(result["type"], "text/plain; charset=utf-8")
        self.assertEqual(result["body"], b"method not allowed\n")
        self.assertEqual(result["allow"], "GET")

    def test_bad_query_is_400(self) -> None:
        result = self.request("/api/plan/kit-2026.json?intake_date=nope")
        self.assertEqual(result["status"], 400)
        self.assertEqual(result["type"], "text/plain; charset=utf-8")
        self.assertIsInstance(result["body"], bytes)
        assert isinstance(result["body"], bytes)
        self.assertIn(b"bad request:", result["body"])
        negative = self.request("/api/plan/kit-2026.json?hours_per_week=-1")
        self.assertEqual(negative["status"], 400)
        stamp = self.request("/api/plan/kit-2026.ics?dtstamp=yesterday")
        self.assertEqual(stamp["status"], 400)

    def test_percent_encoded_plan_id(self) -> None:
        result = self.request(
            "/api/plan/synth%20kit.json?intake_date=2026-01-05&horizon_end=2026-01-11"
        )
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["type"], "application/json; charset=utf-8")
        assert isinstance(result["body"], bytes)
        payload = json.loads(result["body"])
        self.assertEqual([row["title"] for row in payload["rows"]], ["Margin note"])


class WaitExportTests(unittest.TestCase):
    """A keyboard sprint's wait step is flagged in json, tsv, and ics."""

    def test_json_tsv_and_ics_flag_the_wait(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        music = store.create_category("Music", plan="keys", sort_order=0)
        goal = store.create_goal(music.id, "Sell the keyboard")
        sprint = store.create_task(
            "Keyboard sprint",
            "sprint",
            goal_id=goal.id,
            sprint_days=5,
            est_minutes=2400,
            est_source="fixture",
        )
        store.create_task(
            "Diagnose",
            "work",
            goal_id=goal.id,
            parent_id=sprint.id,
            est_minutes=480,
            est_source="fixture",
        )
        store.create_task(
            "Order parts",
            "work",
            goal_id=goal.id,
            parent_id=sprint.id,
            est_minutes=480,
            est_source="fixture",
        )
        waiting = store.create_task(
            "Parts arrive by mail",
            "work",
            goal_id=goal.id,
            parent_id=sprint.id,
            kind="Wait",
            wait_days=7,
            est_minutes=480,
            est_source="fixture",
        )
        self.assertEqual(waiting.kind, "wait")
        self.assertEqual(waiting.wait_days, 7)
        store.create_task(
            "Fix",
            "work",
            goal_id=goal.id,
            parent_id=sprint.id,
            est_minutes=480,
            est_source="fixture",
        )
        store.create_task(
            "Sell",
            "work",
            goal_id=goal.id,
            parent_id=sprint.id,
            est_minutes=480,
            est_source="fixture",
        )
        router = _Router()
        register(router)
        query = (
            "intake_date=2026-01-05&horizon_end=2026-02-01"
            "&hours_per_week=40&dtstamp=20260115T120000Z"
        )
        config = _Config(store)
        body = _invoke(router, "GET", f"/api/plan/keys.json?{query}", config)
        self.assertEqual(body["status"], 200)
        assert isinstance(body["body"], bytes)
        payload = json.loads(body["body"])
        wait_rows = [row for row in payload["rows"] if row["wait"] is True]
        self.assertEqual(len(wait_rows), 1)
        self.assertEqual(wait_rows[0]["title"], "Parts arrive by mail")
        self.assertEqual(wait_rows[0]["type"], "wait")
        self.assertEqual(wait_rows[0]["hours"], 0.0)
        self.assertEqual(wait_rows[0]["start"], "2026-01-07")
        self.assertEqual(wait_rows[0]["end"], "2026-01-13")
        self.assertTrue(all(row["wait"] is False for row in payload["rows"] if row is not wait_rows[0]))

        tsv = _invoke(router, "GET", f"/api/plan/keys.tsv?{query}", config)
        assert isinstance(tsv["body"], bytes)
        text = tsv["body"].decode("utf-8")
        header = text.splitlines()[0].split("\t")
        self.assertEqual(header[-1], "refs")
        self.assertEqual(header, list(TSV_COLUMNS))
        wait_line = next(line for line in text.splitlines() if line.startswith(f"{waiting.id}\t"))
        cells = wait_line.split("\t")
        self.assertEqual(cells[header.index("type")], "wait")
        self.assertEqual(cells[header.index("wait")], "true")
        self.assertEqual(cells[header.index("h_per_week")], "0")
        self.assertTrue(any(line.endswith("\tfalse\t") for line in text.splitlines()[1:]))

        ics = _invoke(router, "GET", f"/api/plan/keys.ics?{query}", config)
        assert isinstance(ics["body"], bytes)
        calendar = ics["body"].decode("utf-8").replace("\r\n ", "").replace("\r\n\t", "")
        self.assertIn("SUMMARY:Waiting", calendar)
        self.assertIn("TRANSP:TRANSPARENT", calendar)
        self.assertIn("DTSTART;VALUE=DATE:20260107", calendar)
        self.assertIn("DTEND;VALUE=DATE:20260114", calendar)
        self.assertEqual(calendar.count("TRANSP:TRANSPARENT"), 1)
        waiting_event = calendar.split("SUMMARY:Waiting", 1)[1].split("END:VEVENT", 1)[0]
        self.assertNotIn("RRULE", waiting_event)
        self.assertIn("VALUE=DATE", calendar)

    def test_wait_days_must_be_positive(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        area = store.create_category("Music", plan="keys")
        with self.assertRaises(ValueError):
            store.create_task("Nope", "work", category_id=area.id, kind="later")
        with self.assertRaises(sqlite3.IntegrityError):
            store.create_task("Nope", "work", category_id=area.id, kind="wait", wait_days=0)


if __name__ == "__main__":
    unittest.main()
