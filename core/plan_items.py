"""STAND-IN for Peon #3's plan-item service. Replace this module.

The year, week, and day views talk only to:

* ``GET /api/plan/items?from=YYYY-MM-DD&to=YYYY-MM-DD&plan=<id>``
* ``PATCH /api/plan/items/{id}`` with a JSON object whose keys are any
  subset of ``start``, ``end``, ``done``, and ``rank``.

This process keeps those items in ``$WOS_DATA/horlogium/items.json`` so
the views and the tests run before that service exists. It is not the
long-term store. Horlogium does not invent a second source of truth on
the page: a write is a PATCH, and the next read is this response.

Until the first PATCH, items are built from the plan files Horlogium
already reads (the store under ``$WOS_DATA/horlogium/plans/``, or the
bundled ``kit-2026`` fixture). A PATCH copies that list into the JSON
file and then updates one item. Later reads use the file.

Ordering and conflicts
----------------------
``rank`` is the order a person sets (lower first). ``goal_rank`` is the
intake tiebreaker (lower first, rank 1 best), copied from the row when
the plan has one. Otherwise it falls back to ``category_rank``, a
stand-in for the category ``sort_order`` Peon #3 stores: shop, code,
garden, body, kin, study, money, house. The same key decides which item
is flagged when a day is over full.

A day is over full when the hours still to do exceed 24/7. That 24 is
the sample plan's weekly pool (``overload_weeks`` capacity). A one-day
item counts its ``hours`` that day. A longer item counts
``h_per_week / 7`` on each day it covers. Done items are not counted.
The note is plain text.

``apps/horlogium/ui/plan.js`` copies :func:`week_bounds`,
:func:`move_span`, :func:`move_to_week`, :func:`item_sort_key`, and
:func:`day_conflicts`. Keep them in step.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from core import horlogium as hz

# Weekly pool from the sample plan's overload_weeks capacity_hours.
# A day gets an equal share. Peon #3's service should supply the real pool.
WEEK_CAPACITY_HOURS = 24.0
DAY_CAPACITY_HOURS = WEEK_CAPACITY_HOURS / 7.0

# Intake category order, best first. Rank 1 is best, matching goal_rank.
# Replace with category.sort_order from the plan store.
CATEGORY_RANK = {
    "shop": 1,
    "code": 2,
    "garden": 3,
    "body": 4,
    "kin": 5,
    "study": 6,
    "money": 7,
    "house": 8,
}
UNKNOWN_CATEGORY_RANK = 100

PATCH_FIELDS = frozenset({"start", "end", "done", "rank"})
_MAX_SPAN_DAYS = 800
_RANK_LIMIT = 1_000_000
_ITEM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$")

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def week_bounds(day: date) -> tuple[date, date]:
    """Monday and Sunday of the ISO week that contains ``day``.

    1 January 2027 is a Friday. That week begins 28 December 2026.
    """

    day = hz._as_date(day, "day")
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def move_span(start: date, end: date, new_start: date) -> tuple[date, date]:
    """Move a span so it begins on ``new_start``, keeping the same length.

    The length is ``end - start`` in days, so a span that crosses the
    year end still crosses it by the same number of days after the move.
    """

    start = hz._as_date(start, "start")
    end = hz._as_date(end, "end")
    new_start = hz._as_date(new_start, "new_start")
    if end < start:
        raise ValueError("end is before start")
    return new_start, new_start + (end - start)


def move_to_week(start: date, end: date, week_monday: date) -> tuple[date, date]:
    """Move a span into the week of ``week_monday``, keeping its weekday.

    ``week_monday`` is the Monday. The new start is that Monday plus the
    original weekday, and the length is unchanged. A Friday 31 December
    moved into the next week lands on Friday 7 January.
    """

    start = hz._as_date(start, "start")
    end = hz._as_date(end, "end")
    week_monday = hz._as_date(week_monday, "week_monday")
    if week_monday.weekday() != 0:
        raise ValueError("week start must be a Monday")
    return move_span(start, end, week_monday + timedelta(days=start.weekday()))


def item_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    """Order items: user ``rank``, then intake ``goal_rank``, then category.

    Lower numbers come first. Title and id keep the order stable.
    """

    return (
        int(item["rank"]),
        int(item["goal_rank"]),
        int(item["category_rank"]),
        str(item.get("title") or "").lower(),
        str(item["id"]),
    )


def format_amount(value: float) -> str:
    """Format hours the way the sheet does: no exponent, trailing zeros gone."""

    text = f"{float(value):.6f}".rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def conflict_note(hours: float, capacity: float, title: str) -> str:
    """Plain-text note for an over-full day. No colour in the sentence."""

    return (
        f"Over full: {format_amount(hours)} h on a {format_amount(capacity)} h day. "
        f"Flagged: {title}."
    )


def day_demand(item: dict[str, Any], day: date) -> float:
    """Hours this item still asks of ``day``. Done items ask nothing."""

    if item.get("done") is True:
        return 0.0
    start = date.fromisoformat(str(item["start"]))
    end = date.fromisoformat(str(item["end"]))
    if day < start or day > end:
        return 0.0
    if start == end:
        hours = item.get("hours")
        if hours is not None:
            return float(hours)
        weekly = item.get("h_per_week")
        return 0.0 if weekly is None else float(weekly)
    weekly = item.get("h_per_week")
    if weekly is not None:
        return float(weekly) / 7.0
    hours = item.get("hours")
    if hours is None:
        return 0.0
    span = (end - start).days + 1
    if span < 1:
        return 0.0
    return float(hours) / span


def day_conflicts(
    items: list[dict[str, Any]],
    start: date,
    end: date,
    day_capacity: float = DAY_CAPACITY_HOURS,
) -> list[dict[str, Any]]:
    """Over-full days from ``start`` through ``end``, inclusive.

    Items are placed best-first (:func:`item_sort_key`). The flagged item
    is the one that pushes the running total over ``day_capacity``. When
    ``rank`` ties, ``goal_rank`` then ``category_rank`` decide who is
    placed first and therefore who is flagged.
    """

    start = hz._as_date(start, "start")
    end = hz._as_date(end, "end")
    if end < start:
        raise ValueError("end is before start")
    found: list[dict[str, Any]] = []
    day = start
    while day <= end:
        covering = [item for item in items if _covers(item, day)]
        covering.sort(key=item_sort_key)
        running = 0.0
        total = 0.0
        flagged: dict[str, Any] | None = None
        for item in covering:
            load = day_demand(item, day)
            if flagged is None and load > 0 and running <= day_capacity and running + load > day_capacity:
                flagged = item
            running += load
            total += load
        if total > day_capacity and flagged is not None:
            title = str(flagged.get("title") or "Untitled")
            found.append(
                {
                    "date": day.isoformat(),
                    "hours": _round(total),
                    "capacity_hours": _round(day_capacity),
                    "flagged_id": flagged["id"],
                    "note": conflict_note(total, day_capacity, title),
                }
            )
        day += timedelta(days=1)
        if (day - start).days > _MAX_SPAN_DAYS:
            break
    return found


def register(router: Any) -> None:
    """Mount the stand-in item routes on ``router``."""

    router.add("GET", "/api/plan/items", list_items)
    router.add("PATCH", "/api/plan/items/{item_id}", patch_item)


def list_items(request: Any) -> dict[str, Any]:
    """Items overlapping ``from``..``to``, plus over-full day notes."""

    plan_id = hz._require_plan(request)
    start = _query_date(request, "from")
    end = _query_date(request, "to")
    if end < start:
        raise hz.HTTPError(400, "bad_request", "to is before from")
    if (end - start).days > _MAX_SPAN_DAYS:
        raise hz.HTTPError(400, "bad_request", "date range is too long")
    data_dir = hz._data_dir(request)
    with _lock(items_path(data_dir)):
        items = _load_items_unlocked(plan_id, data_dir)
    chosen = [item for item in items if _range_overlap(item, start, end)]
    chosen.sort(key=lambda item: (item["start"],) + item_sort_key(item))
    return {
        "plan": plan_id,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "capacity_hours": WEEK_CAPACITY_HOURS,
        "day_capacity_hours": _round(DAY_CAPACITY_HOURS),
        "stand_in": True,
        "items": [_public_item(item) for item in chosen],
        "conflicts": day_conflicts(items, start, end),
    }


def patch_item(request: Any) -> dict[str, Any]:
    """Update ``start``, ``end``, ``done``, or ``rank`` on one item.

    Any subset of those keys. The id does not change when the dates do,
    so a move across the year end is still the same item.
    """

    params = getattr(request, "params", None) or {}
    item_id = params.get("item_id")
    if not isinstance(item_id, str) or not _ITEM_ID.fullmatch(item_id):
        raise hz.HTTPError(404, "not_found", "Not found")
    payload = hz._json_object(request)
    unknown = set(payload) - PATCH_FIELDS
    if unknown:
        raise hz.HTTPError(400, "bad_request", "only start, end, done, and rank can be set")
    if not payload:
        raise hz.HTTPError(400, "bad_request", "send start, end, done, or rank")
    plan_id = hz._require_plan(request)
    # The body is only the four fields. The plan id stays on the query
    # string, the same as GET, and defaults to the bundled plan.
    data_dir = hz._data_dir(request)
    path = items_path(data_dir)
    with _lock(path):
        items = _load_items_unlocked(plan_id, data_dir)
        found = None
        for item in items:
            if item["id"] == item_id:
                found = item
                break
        if found is None:
            raise hz.HTTPError(404, "not_found", "Unknown item")
        updated = dict(found)
        if "start" in payload:
            updated["start"] = hz._parse_iso(payload.get("start"), "start").isoformat()
        if "end" in payload:
            updated["end"] = hz._parse_iso(payload.get("end"), "end").isoformat()
        if date.fromisoformat(updated["end"]) < date.fromisoformat(updated["start"]):
            raise hz.HTTPError(400, "bad_request", "end is before start")
        if "done" in payload:
            if type(payload.get("done")) is not bool:
                raise hz.HTTPError(400, "bad_request", "done must be true or false")
            updated["done"] = payload["done"]
        if "rank" in payload:
            updated["rank"] = _require_rank(payload.get("rank"))
        replaced = [updated if item["id"] == item_id else item for item in items]
        _save_items_unlocked(plan_id, path, replaced)
    return _public_item(updated)


def items_path(data_dir: Path) -> Path:
    """Return the stand-in JSON file for this data directory."""

    return Path(data_dir) / "horlogium" / "items.json"


def build_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn plan rows into items. Skips habit-reserved rows and bad dates."""

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").strip().lower() == "habit-reserved":
            continue
        start = _row_day(row.get("start"))
        end = _row_day(row.get("end")) or start
        if start is None or end is None or end < start:
            continue
        category = str(row.get("category") or "").strip()
        category_rank = _optional_rank(row.get("category_rank"))
        if category_rank is None:
            category_rank = _category_rank(category)
        goal_rank = _optional_rank(row.get("goal_rank"))
        if goal_rank is None:
            goal_rank = category_rank
        rank = _optional_rank(row.get("rank"))
        if rank is None:
            rank = 0
        item_id = str(row.get("item_id") or row.get("row_id") or hz._row_identity(row))
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        waiting = hz._is_waiting(row) or row.get("waiting") is True
        hours = _optional_number(row.get("hours"))
        weekly = _optional_number(row.get("h_per_week"))
        done = row.get("done") is True
        items.append(
            {
                "id": item_id,
                "title": str(row.get("title") or "").strip() or "Untitled",
                "category": category,
                "category_rank": category_rank,
                "goal": str(row.get("goal") or "").strip(),
                "goal_rank": goal_rank,
                "type": str(row.get("type") or "").strip(),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "hours": hours,
                "h_per_week": weekly,
                "done": done,
                "rank": rank,
                "waiting": waiting,
                "recurring": str(row.get("type") or "").strip().lower() == "recurring",
                "depends_on": _depends_on(row.get("depends_on")),
            }
        )
    return items


def _public_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["id"],
        "title": item["title"],
        "category": item["category"],
        "category_rank": item["category_rank"],
        "goal": item["goal"],
        "goal_rank": item["goal_rank"],
        "type": item["type"],
        "start": item["start"],
        "end": item["end"],
        "hours": item["hours"],
        "h_per_week": item["h_per_week"],
        "done": bool(item["done"]),
        "rank": int(item["rank"]),
        "waiting": bool(item["waiting"]),
        "recurring": bool(item["recurring"]),
        "depends_on": _depends_on(item.get("depends_on")),
    }


def _load_items_unlocked(plan_id: str, data_dir: Path) -> list[dict[str, Any]]:
    stored = _read_store_unlocked(items_path(data_dir))
    plans = stored.get("plans") if isinstance(stored, dict) else None
    if isinstance(plans, dict) and plan_id in plans:
        block = plans.get(plan_id)
        rows = block.get("items") if isinstance(block, dict) else None
        if not isinstance(rows, list):
            raise hz.HTTPError(500, "internal_error", "The plan file is not valid")
        # The stored id is already stable. Mark it so a later start date
        # does not build a new id from task_id@start.
        marked = []
        for row in rows:
            if isinstance(row, dict) and row.get("id"):
                copy = dict(row)
                copy["item_id"] = row["id"]
                marked.append(copy)
        return build_items(marked)
    try:
        rows = hz._load_plan(plan_id, data_dir)
    except hz.HTTPError:
        raise
    return build_items(rows)


def _save_items_unlocked(plan_id: str, path: Path, items: list[dict[str, Any]]) -> None:
    stored = _read_store_unlocked(path)
    if not isinstance(stored, dict):
        stored = {}
    plans = stored.get("plans")
    if not isinstance(plans, dict):
        plans = {}
        stored["plans"] = plans
    plans[plan_id] = {"items": [_public_item(item) for item in items]}
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(stored, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read_store_unlocked(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise hz.HTTPError(500, "internal_error", "The plan file is not valid") from None
    if not isinstance(data, dict):
        raise hz.HTTPError(500, "internal_error", "The plan file is not valid")
    return data


def _lock(path: Path) -> threading.Lock:
    key = str(path)
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def _query_date(request: Any, name: str) -> date:
    raw = hz._query_first(request, name)
    if raw is None or raw == "":
        raise hz.HTTPError(400, "bad_request", f"{name} must be YYYY-MM-DD")
    return hz._parse_iso(raw, name)


def _require_rank(value: object) -> int:
    parsed = _optional_rank(value)
    if parsed is None:
        raise hz.HTTPError(400, "bad_request", "rank must be an integer")
    if parsed < -_RANK_LIMIT or parsed > _RANK_LIMIT:
        raise hz.HTTPError(400, "bad_request", "rank is out of range")
    return parsed


def _optional_rank(value: object) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("-"):
            if text[1:].isdigit():
                return int(text)
            return None
        if text.isdigit():
            return int(text)
    return None


def _optional_number(value: object) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:
        return None
    return _round(number)


def _round(value: float) -> float:
    return round(float(value), 6)


def _depends_on(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _category_rank(category: str) -> int:
    key = category.strip().lower()
    if not key:
        return UNKNOWN_CATEGORY_RANK
    return CATEGORY_RANK.get(key, UNKNOWN_CATEGORY_RANK)


def _row_day(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _covers(item: dict[str, Any], day: date) -> bool:
    try:
        start = date.fromisoformat(str(item["start"]))
        end = date.fromisoformat(str(item["end"]))
    except ValueError:
        return False
    return start <= day <= end


def _range_overlap(item: dict[str, Any], start: date, end: date) -> bool:
    try:
        item_start = date.fromisoformat(str(item["start"]))
        item_end = date.fromisoformat(str(item["end"]))
    except ValueError:
        return False
    return item_start <= end and item_end >= start
