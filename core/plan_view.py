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

At ``303d398`` a planning task is one plan item per session day, and
``refs`` is the list of note ids (scrolls) linked to that task. The
scroll count is ``len(refs)``. ``notes`` and ``source_note`` are not
read for it. At ``7e3a9e4`` every plan item also has ``category_rank``
and ``goal_rank`` (integers; ``1`` is first, ``0`` when unstamped) and
``depends_on`` (task ids, or ``[]``). Ordering uses the user's rank,
then category rank, then goal rank. ``depends_on`` is a ``Starts after``
hint, labelled with the predecessor's title when that task is loaded.
Missing fields keep the older fallback.

``POST /api/plan/generate`` returns ``id`` ``plan-<intake_id>``. The
year sheet asks ``GET /api/plan/<that id>.json`` for the export.
``GET /api/plan/items?task_id=<id>`` names a predecessor that is not in
the loaded range. :func:`label_from_lookup` keeps the title only when
a returned item really has that ``task_id``. A 404, an error, or no
match is ``task <id>``.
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
        "depends_on": depends_text(raw.get("depends_on")),
        "refs": ref_ids(raw.get("refs")) if "refs" in raw else None,
    }


def ref_ids(value: Any) -> list[str] | None:
    """Note ids on ``refs``. Anything that is not a list is absent."""

    if not isinstance(value, list):
        return None
    found: list[str] = []
    for item in value:
        if isinstance(item, bool) or item is None:
            continue
        text = str(item).strip()
        if text:
            found.append(text)
    return found


def scroll_count(item: Mapping[str, Any] | None) -> int | None:
    """How many scrolls a plan item carries.

    At 303d398 ``refs`` is the list of note ids linked to the task.
    The schema calls those ids scrolls, so the count is ``len(refs)``.
    Notes are not parsed. A missing or non-list ``refs`` is unknown.
    """

    if not isinstance(item, Mapping) or "refs" not in item:
        return None
    refs = ref_ids(item.get("refs"))
    if refs is None:
        return None
    return len(refs)


def depends_text(value: Any) -> str:
    """Task ids from ``depends_on``, or empty when the field is absent.

    A list of ids, a single id, or the fixture's comma-separated string
    are all accepted. Other shapes are ignored.
    """

    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, list):
        parts = [depends_text(item) for item in value]
        return ", ".join(part for part in parts if part)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, str):
        return value.strip()
    return ""


def export_plan_id(intake_id: str) -> str:
    """The id ``POST /api/plan/generate`` returns for an intake.

    ``kit-2026`` becomes ``plan-kit-2026``. A value that already starts
    with ``plan-`` is kept. The year sheet loads
    ``GET /api/plan/<id>.json`` with this id.
    """

    text = str(intake_id or "").strip()
    if not text:
        return ""
    if text.startswith("plan-"):
        return text
    return "plan-" + text


def label_from_lookup(task_id: Any, status: int | None, payload: Any) -> dict[str, str]:
    """Title from ``GET /api/plan/items?task_id=``, or ``task <id>``.

    A hit is HTTP 2xx and at least one item whose ``task_id`` is this
    id. Items for a different task do not count. A 404, a missing
    response (``status is None``), any other error, or no match is
    ``task <id>``. ``apps/horlogium/ui/plan.js`` ``rememberLookup``
    copies this rule.
    """

    ident = str(task_id).strip()
    fallback = {"id": ident, "title": f"task {ident}", "end": ""}
    if isinstance(status, bool) or not isinstance(status, int) or status < 200 or status >= 300:
        return fallback
    if isinstance(payload, dict):
        raw = payload.get("items")
        items = raw if isinstance(raw, list) else []
    elif isinstance(payload, list):
        items = payload
    else:
        return fallback
    matched = [
        item
        for item in items
        if isinstance(item, Mapping) and item.get("task_id") is not None and str(item.get("task_id")) == ident
    ]
    if not matched:
        return fallback
    title = str(matched[0].get("title") or "").strip() or fallback["title"]
    ends = [str(item.get("end") or "") for item in matched if item.get("end")]
    return {"id": ident, "title": title, "end": max(ends) if ends else ""}


def predecessor_labels(
    item: Mapping[str, Any] | None,
    items: list[Mapping[str, Any]] | None = None,
    lookups: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """One entry per ``depends_on`` task id.

    ``depends_on`` holds task ids. A loaded item with that ``task_id``
    supplies the title and the latest ``end`` (the day the hint links
    to). A legacy row with no ``task_id`` matches on ``id``. A
    ``lookups`` entry is the cached ``task_id`` response. Anything
    still unknown keeps the id as its label.
    """

    if not isinstance(item, Mapping):
        return []
    text = depends_text(item.get("depends_on"))
    if not text:
        return []
    catalog = [other for other in (items or []) if isinstance(other, Mapping)]
    found: list[dict[str, str]] = []
    for part in text.split(","):
        dep = part.strip()
        if not dep:
            continue
        matches = [
            other for other in catalog
            if other.get("task_id") is not None and str(other.get("task_id")) == dep
        ]
        if not matches:
            matches = [
                other for other in catalog
                if other.get("task_id") is None and str(other.get("id")) == dep
            ]
        title = dep
        end = ""
        if matches:
            title = str(matches[0].get("title") or dep).strip() or dep
            ends = [str(other.get("end") or "") for other in matches if other.get("end")]
            end = max(ends) if ends else ""
        elif lookups and dep in lookups and isinstance(lookups[dep], Mapping):
            hit = lookups[dep]
            title = str(hit.get("title") or f"task {dep}").strip() or f"task {dep}"
            end = str(hit.get("end") or "")
        found.append({"id": dep, "title": title, "end": end})
    return found


def starts_after(
    item: Mapping[str, Any] | None,
    items: list[Mapping[str, Any]] | None = None,
    lookups: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    """``Starts after Cut the apron`` when the predecessor is loaded.

    Without a catalog or a lookup the label is the task id,
    ``Starts after 12, 13``. A failed lookup stores ``task <id>``.
    """

    rows = predecessor_labels(item, items, lookups)
    if not rows:
        return ""
    return "Starts after " + ", ".join(row["title"] for row in rows)


def planning_runs(items: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Group planning sessions that share ``task_id`` and ``intake_id``.

    Peon #3 at 303d398 already emits one item per session day. Each
    planning item is one session (``Day 2 of 5``). A spanning planning
    row is still one session, not a day invented for each date inside
    it. A wait item with the same key is the gap. Calendar holes are
    not turned into wait days.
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
    planning_sorted = sorted(planning, key=lambda item: (str(item.get("start")), str(item.get("id"))))
    waits_sorted = [item for item in waits if _run_key(item) == key]
    waits_sorted.sort(key=lambda item: (str(item.get("start")), str(item.get("id"))))
    pieces = list(planning_sorted) + list(waits_sorted)
    start = min(date.fromisoformat(str(item["start"])) for item in pieces)
    end = max(date.fromisoformat(str(item["end"])) for item in pieces)
    total = len(planning_sorted)
    marked: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(planning_sorted, start=1):
        # One session per planning item. Do not walk the dates inside a span.
        if str(item["start"]) in marked:
            continue
        marked[str(item["start"])] = {
            "date": str(item["start"]),
            "role": "session",
            "label": f"Day {index} of {total}",
            "item_id": item.get("id"),
            "index": index,
            "count": total,
        }
    wait_dates: list[str] = []
    for item in waits_sorted:
        day = date.fromisoformat(str(item["start"]))
        last = date.fromisoformat(str(item["end"]))
        while day <= last:
            wait_dates.append(day.isoformat())
            day += timedelta(days=1)
    lengths = _wait_lengths(wait_dates)
    for iso, length in lengths.items():
        if iso in marked:
            continue
        label = "Waiting for info · 1 day" if length == 1 else f"Waiting for info · {length} days"
        marked[iso] = {
            "date": iso,
            "role": "wait",
            "label": label,
            "item_id": _covering_id(waits_sorted, iso),
            "index": None,
            "count": length,
        }
    days: list[dict[str, Any]] = []
    ordered = sorted(marked)
    for position, iso in enumerate(ordered):
        entry = dict(marked[iso])
        if len(ordered) == 1:
            entry["edge"] = "both"
        elif position == 0:
            entry["edge"] = "start"
        elif position == len(ordered) - 1:
            entry["edge"] = "end"
        else:
            entry["edge"] = ""
        days.append(entry)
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
