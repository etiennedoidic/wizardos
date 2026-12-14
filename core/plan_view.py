"""View-side reading of Peon #3 plan items.

``core.plan_api`` on ``peon3/devdb`` (940704e) owns
``GET /api/plan/items`` and ``PATCH /api/plan/items/{id}``. This module
does not register those routes. Horlogium only interprets the JSON.

A plan item on the wire is ``id``, ``version``, ``intake_id``,
``task_id``, ``title``, ``type``, ``start``, ``end``, ``hours``,
``done``, ``rank``, ``notes``, ``wait``, ``category``, ``list``,
``source_note``, and ``by``. ``PATCH`` also sends ``base_version``,
copied from ``version``. A stale ``base_version`` is HTTP 409.
Dependency problems come back as plain-text strings. At 940704e those
strings are the ``conflicts`` list on a successful write, not an error
status. A non-JSON error body is shown as itself.

Plan items at that commit have no ``scrolls`` field. ``scroll_count``
uses a numeric or list ``scrolls`` when a later service adds one.
Otherwise it reads the first integer written next to the word
``scroll`` in ``notes`` or ``source_note``.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any, Mapping

WIRE_FIELDS = (
    "id",
    "version",
    "intake_id",
    "task_id",
    "title",
    "type",
    "start",
    "end",
    "hours",
    "done",
    "rank",
    "notes",
    "wait",
    "category",
    "list",
    "source_note",
    "by",
)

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
UNKNOWN_RANK = 100

_SCROLL_RE = re.compile(r"(\d+)\s+scrolls?\b", re.IGNORECASE)
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def category_rank(name: str | None) -> int:
    key = str(name or "").strip().lower()
    if not key:
        return UNKNOWN_RANK
    return CATEGORY_RANK.get(key, UNKNOWN_RANK)


def normalize_item(raw: Mapping[str, Any] | None, intake_id: str = "kit-2026") -> dict[str, Any] | None:
    """Map a wire item or a legacy fixture row onto the view item.

    Legacy rows (the year TSV and ``plan.json``) have no ``version``.
    Their id stays ``task_id@start`` so each occurrence stays distinct.
    A Peon #3 item already has ``version`` and ``intake_id``; its ``id``
    is kept, including an integer id.
    """

    if not isinstance(raw, Mapping):
        return None
    kind = str(raw.get("type") or "").strip().lower()
    if kind == "habit-reserved":
        return None
    start = str(raw.get("start") or "")
    end = str(raw.get("end") or start)
    if not _ISO.match(start) or not _ISO.match(end) or end < start:
        return None
    task_id = _int_or_none(raw.get("task_id"))
    if task_id is None and "version" not in raw:
        task_id = _int_or_none(raw.get("id"))
    new_shape = "version" in raw and "intake_id" in raw
    if new_shape and raw.get("id") is not None and not isinstance(raw.get("id"), bool):
        item_id: Any = raw.get("id")
        if isinstance(item_id, str) and item_id.isdigit():
            item_id = int(item_id)
    else:
        item_id = f"{task_id}@{start}" if task_id is not None else str(raw.get("id") or "")
    if item_id == "" or item_id is None:
        return None
    waiting = _is_wait(raw)
    if waiting and kind not in {"wait", "planning", "plan"}:
        kind = "wait"
    hours = _number_or_none(raw.get("hours"))
    if hours is None:
        hours = _number_or_none(raw.get("h_per_week"))
    rank = _int_or_none(raw.get("rank"))
    goal_rank = _int_or_none(raw.get("goal_rank"))
    cat_rank = _int_or_none(raw.get("category_rank"))
    category = str(raw.get("category") or "").strip()
    if cat_rank is None:
        cat_rank = category_rank(category)
    if goal_rank is None:
        goal_rank = cat_rank
    notes = raw.get("notes") if isinstance(raw.get("notes"), str) else ""
    source = raw.get("source_note")
    if source is not None and not isinstance(source, str):
        source = str(source)
    version = _int_or_none(raw.get("version")) or 1
    return {
        "id": item_id,
        "version": version,
        "intake_id": str(raw.get("intake_id") or intake_id or "kit-2026"),
        "task_id": task_id,
        "title": str(raw.get("title") or "").strip() or "Untitled",
        "type": str(raw.get("type") or ("wait" if waiting else "work")).strip(),
        "start": start,
        "end": end,
        "hours": hours,
        "done": raw.get("done") is True,
        "rank": 0 if rank is None else rank,
        "notes": notes,
        "wait": waiting,
        "category": category,
        "list": str(raw.get("list") or raw.get("goal") or "").strip(),
        "source_note": source,
        "by": str(raw.get("by") or "human"),
        "category_rank": cat_rank,
        "goal_rank": goal_rank,
        "h_per_week": _number_or_none(raw.get("h_per_week")),
        "depends_on": "" if raw.get("depends_on") is None else str(raw.get("depends_on")).strip(),
        "scrolls": raw.get("scrolls") if "scrolls" in raw else None,
    }


def scroll_count(item: Mapping[str, Any] | None) -> int | None:
    """How many scrolls a planning item carries.

    Peon #3 at 940704e does not store scrolls on a plan item. When
    ``scrolls`` is an int, that is the count. When it is a list, the
    count is its length. Otherwise the first integer in ``notes`` or
    ``source_note`` next to the word ``scroll`` is the count.
    """

    if not isinstance(item, Mapping):
        return None
    if "scrolls" in item and item.get("scrolls") is not None:
        value = item.get("scrolls")
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if value >= 0 else None
        if isinstance(value, list):
            return len(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    for key in ("notes", "source_note"):
        text = item.get(key)
        if not isinstance(text, str):
            continue
        match = _SCROLL_RE.search(text)
        if match:
            return int(match.group(1))
    return None


def planning_runs(items: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Group planning sessions that share ``task_id`` and ``intake_id``.

    A wait item with the same key, and any calendar hole between the
    first and last day of the group, is a wait-for-info gap. Session
    labels are ``Day 2 of 5``. Wait days are not session days.
    """

    grouped: dict[tuple[Any, ...], dict[str, list[Mapping[str, Any]]]] = {}
    for item in items or []:
        if not isinstance(item, Mapping) or not item.get("start"):
            continue
        if _is_planning(item):
            bucket = "planning"
        elif _is_wait(item):
            bucket = "waits"
        else:
            continue
        grouped.setdefault(_run_key(item), {"planning": [], "waits": []})[bucket].append(item)
    runs = []
    for key, group in grouped.items():
        if not group["planning"]:
            continue
        runs.append(_build_run(key, group["planning"], group["waits"]))
    runs.sort(key=lambda run: (run["start"], str(run["task_id"]), str(run["intake_id"])))
    return runs


def shift_run(items: list[Mapping[str, Any]] | None, item_id: Any, new_start: date) -> list[dict[str, Any]] | None:
    """Move every piece of a multi-item run by the same number of days.

    A run that is a single plan item returns None. The caller then uses
    ``move_span``, which keeps that one span together.
    """

    for run in planning_runs(items):
        anchor = None
        for piece in run["pieces"]:
            if str(piece.get("id")) == str(item_id):
                anchor = piece
                break
        if anchor is None:
            continue
        if len(run["pieces"]) < 2:
            return None
        delta = (new_start - date.fromisoformat(str(anchor["start"]))).days
        if delta == 0:
            return []
        patches = []
        for piece in run["pieces"]:
            start = date.fromisoformat(str(piece["start"])) + timedelta(days=delta)
            end = date.fromisoformat(str(piece["end"])) + timedelta(days=delta)
            patches.append(
                {
                    "id": piece["id"],
                    "fields": {"start": start.isoformat(), "end": end.isoformat()},
                    "before": {"start": piece["start"], "end": piece["end"]},
                }
            )
        return patches
    return None


def patch_payload(item: Mapping[str, Any] | None, fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """PATCH body. ``base_version`` is required by Peon #3."""

    body: dict[str, Any] = {}
    for key in ("start", "end", "done", "rank"):
        if fields and key in fields:
            body[key] = fields[key]
    version = 1
    if isinstance(item, Mapping) and _int_or_none(item.get("version")) is not None:
        version = int(item["version"])
    body["base_version"] = version
    return body


def interpret_patch(status: int, content_type: str | None, text: str | None) -> dict[str, Any]:
    """Read a PATCH response.

    ``stale`` is HTTP 409: reload, do not keep the local edit.
    ``applied`` is a 2xx JSON object. ``conflicts`` may be plain-text
    reasons; the returned ``item`` is where the server left it.
    ``plain`` is any other body. Show ``message`` and do not move the
    item locally.
    """

    raw = text or ""
    media = str(content_type or "").split(";", 1)[0].strip().lower()
    parsed: Any = None
    if media == "application/json" or media.endswith("+json"):
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = None
    if status == 409:
        return {"kind": "stale", "message": "Changed elsewhere, reloaded.", "item": None, "conflicts": []}
    if isinstance(parsed, dict) and 200 <= status < 300:
        conflicts = parsed.get("conflicts") or []
        if isinstance(conflicts, str):
            conflicts = [conflicts]
        if not isinstance(conflicts, list):
            conflicts = [str(conflicts)]
        texts = [str(line).strip() for line in conflicts if str(line).strip()]
        item = parsed.get("item") if isinstance(parsed.get("item"), dict) else None
        return {
            "kind": "applied",
            "message": " ".join(texts),
            "item": item,
            "conflicts": texts,
        }
    message = raw.strip()
    if isinstance(parsed, dict) and parsed.get("message"):
        message = str(parsed["message"]).strip()
    if not message:
        message = "The change was not saved."
    return {"kind": "plain", "message": message, "item": None, "conflicts": []}


def _build_run(
    key: tuple[Any, ...],
    planning: list[Mapping[str, Any]],
    waits: list[Mapping[str, Any]],
) -> dict[str, Any]:
    pieces = list(planning) + [item for item in waits if _run_key(item) == key]
    start = min(date.fromisoformat(str(item["start"])) for item in pieces)
    end = max(date.fromisoformat(str(item["end"])) for item in pieces)
    session_dates: list[str] = []
    wait_dates: list[str] = []
    day = start
    while day <= end:
        iso = day.isoformat()
        if _covers(waits, iso) or not _covers(planning, iso):
            wait_dates.append(iso)
        else:
            session_dates.append(iso)
        day += timedelta(days=1)
    total = len(session_dates)
    days: list[dict[str, Any]] = []
    seen = 0
    wait_run = _wait_lengths(wait_dates)
    cursor = start
    while cursor <= end:
        iso = cursor.isoformat()
        edge = "both" if cursor == start and cursor == end else "start" if cursor == start else "end" if cursor == end else ""
        if iso in session_dates:
            seen += 1
            label = f"Day {seen} of {total}"
            role = "session"
            item_id = _covering_id(planning, iso)
            count = None
        else:
            label = f"Waiting for info · {wait_run.get(iso, 1)} days"
            if wait_run.get(iso, 1) == 1:
                label = "Waiting for info · 1 day"
            role = "wait"
            item_id = _covering_id(waits, iso)
            count = wait_run.get(iso, 1)
        days.append(
            {
                "date": iso,
                "role": role,
                "label": label,
                "edge": edge,
                "item_id": item_id,
                "index": seen if role == "session" else None,
                "count": total if role == "session" else count,
            }
        )
        cursor += timedelta(days=1)
    scrolls = None
    for piece in pieces:
        count = scroll_count(piece)
        if count is None:
            continue
        scrolls = count if scrolls is None else max(scrolls, count)
    title = str(planning[0].get("title") or "Planning")
    return {
        "intake_id": key[0],
        "task_id": key[1],
        "title": title,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "scrolls": scrolls,
        "sessions": total,
        "pieces": [dict(piece) for piece in pieces],
        "days": days,
    }


def _wait_lengths(dates: list[str]) -> dict[str, int]:
    lengths: dict[str, int] = {}
    index = 0
    while index < len(dates):
        run = [dates[index]]
        while index + 1 < len(dates):
            prev = date.fromisoformat(dates[index])
            nxt = date.fromisoformat(dates[index + 1])
            if nxt != prev + timedelta(days=1):
                break
            index += 1
            run.append(dates[index])
        for iso in run:
            lengths[iso] = len(run)
        index += 1
    return lengths


def _covers(items: list[Mapping[str, Any]], iso: str) -> bool:
    return any(str(item.get("start")) <= iso <= str(item.get("end")) for item in items)


def _covering_id(items: list[Mapping[str, Any]], iso: str) -> Any:
    for item in items:
        if str(item.get("start")) <= iso <= str(item.get("end")):
            return item.get("id")
    return None


def _run_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
    task = item.get("task_id")
    intake = str(item.get("intake_id") or "")
    if task is None:
        return (intake, item.get("id"))
    return (intake, task)


def _is_planning(item: Mapping[str, Any]) -> bool:
    return str(item.get("type") or "").strip().lower() in {"planning", "plan"}


def _is_wait(item: Mapping[str, Any]) -> bool:
    if item.get("wait") is True or item.get("waiting") is True:
        return True
    if str(item.get("kind") or "").strip().lower() == "wait":
        return True
    return str(item.get("type") or "").strip().lower() == "wait"


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _number_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None
