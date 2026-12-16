"""View-side reading of the day and the year review.

Peon #3 is adding the schedule routes. This module does not register
them. ``apps/horlogium/ui/home.js`` copies these functions. Keep the
two in step.

* ``GET /api/schedule/day?date=YYYY-MM-DD`` returns
  ``{date, resolution, free, version, blocks}``. ``version`` is the
  intake version. ``free`` true is a free day even when ``blocks`` is
  empty. A block is ``start``, ``end``, ``title``, ``kind``,
  ``task_id``, and ``steps``. A step is
  ``{id, title, minutes, done, by, version}``. Clock times are
  ``HH:MM``. A null ``end`` is an open block (``Workout 5–``).
* ``GET /api/schedule/week?start=YYYY-MM-DD`` returns
  ``{start, end, dates, resolution, free_days, version, blocks}``.
  ``version`` is the same intake version. ``blocks`` is one flat list;
  each block carries ``date``. This module groups that list by date.
  At ``resolution`` ``week`` or ``month``, ``start`` and ``end`` are
  null and ``bucket`` is set, and the blocks are grouped by bucket.
* A step check is ``PATCH /api/tasks/{task_id}/steps/{step_id}``
  with ``{done, base_version}``. ``base_version`` is ``step.version``,
  then the day or week response's ``version``, then
  ``GET /api/intake/{id}`` ``version``. A missing one is HTTP 400.
  HTTP 409 means refetch.
* Free hours are ``free_hours_per_week`` on ``GET /api/intake/{id}``.
* ``POST /api/schedule/day`` with ``{date, free, intake_id}`` marks a
  free day.
* ``POST /api/seance`` is Seance (``peon2/seance``). HTTP 404 or 503
  (including ``WOS_AI=off``) leaves the button disabled: AI is off.
* A planning decision is ``POST /api/grimoire/inbox`` with
  ``{task_id, title, body}``. When that route is missing, the note is
  ``PATCH /api/plan/items/{id}`` ``notes``. Related updates wait for
  Apply.
* Agent edits are ``GET /api/llm_actions``, ``{actions, limit}``,
  newest first. Undo is ``POST /api/llm_actions/{id}/undo``. HTTP 409
  means the target changed: the row stays.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping

WEEKLY_FREE_HOURS_FIXTURE = 28

LLM_WRITTEN = "llm_written"
LLM_FORMATTED = "llm_formatted"


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _number(value: Any) -> float | None:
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


def clock_minutes(value: Any) -> int | None:
    """Minutes from midnight for ``HH:MM`` or ``YYYY-MM-DDTHH:MM``."""

    text = _text(value)
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[1]
    if len(text) >= 5 and text[2] == ":":
        hour, minute = text[:2], text[3:5]
        if hour.isdigit() and minute.isdigit():
            h, m = int(hour), int(minute)
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h * 60 + m
    return None


def format_hour(value: Any, with_suffix: bool = False) -> str:
    """``07:00`` is ``7am`` with a suffix, otherwise ``7``. ``15:00`` is ``3``."""

    minutes = clock_minutes(value)
    if minutes is None:
        return _text(value)
    hour24, minute = divmod(minutes, 60)
    suffix = "am" if hour24 < 12 else "pm"
    hour12 = hour24 % 12
    if hour12 == 0:
        hour12 = 12
    text = str(hour12) if minute == 0 else f"{hour12}:{minute:02d}"
    if with_suffix:
        text += suffix
    return text


def format_span(block: Mapping[str, Any] | None) -> str:
    """``7am``, ``8–3``, or ``5–`` when the block has no end."""

    if not isinstance(block, Mapping):
        return ""
    start = format_hour(block.get("start"), with_suffix=True)
    end = _text(block.get("end"))
    if not start:
        return ""
    if not end:
        return start + "–"
    return start + "–" + format_hour(end, with_suffix=False)


def format_strip(blocks: list[Mapping[str, Any]] | None) -> str:
    """``Chores 7am · Work 8–3 · Palmwizard 3–5 · Workout 5–``."""

    parts: list[str] = []
    for index, block in enumerate(blocks or []):
        if not isinstance(block, Mapping):
            continue
        title = _text(block.get("title")) or "Untitled"
        start = format_hour(block.get("start"), with_suffix=(index == 0))
        end = _text(block.get("end"))
        if not start:
            parts.append(title)
            continue
        if index == 0:
            parts.append(title + " " + start)
            continue
        if end:
            span = start + "–" + format_hour(end, with_suffix=False)
        else:
            span = start + "–"
        parts.append(title + " " + span)
    return " · ".join(parts)


def normalize_step(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    ident = raw.get("id")
    if ident is None or isinstance(ident, bool) or ident == "":
        return None
    return {
        "id": ident,
        "title": _text(raw.get("title")) or "Untitled",
        "minutes": _number(raw.get("minutes")),
        "done": raw.get("done") is True,
        "version": _version(raw),
        "by": _text(raw.get("by")) or "human",
        "source": _text(raw.get("source")),
        "provenance": _text(raw.get("provenance")),
    }


def normalize_block(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    title = _text(raw.get("title"))
    if not title:
        return None
    steps = []
    for step in raw.get("steps") or []:
        norm = normalize_step(step if isinstance(step, Mapping) else None)
        if norm:
            steps.append(norm)
    task = raw.get("task_id")
    if isinstance(task, bool) or task == "":
        task = None
    return {
        "start": _text(raw.get("start")),
        "end": _text(raw.get("end")),
        "title": title,
        "kind": _text(raw.get("kind")) or "task",
        "task_id": task,
        "steps": steps,
        "date": _text(raw.get("date"))[:10],
        "bucket": _text(raw.get("bucket")),
        "status": _text(raw.get("status")).lower(),
        "reason": _text(raw.get("reason")),
        "wait": raw.get("wait") is True,
        "version": _version(raw),
        "by": _text(raw.get("by")),
        "source": _text(raw.get("source")),
        "provenance": _text(raw.get("provenance")),
    }


def normalize_day(payload: Mapping[str, Any] | None, day: str = "") -> dict[str, Any]:
    """A schedule day. No blocks is an empty day, not an error."""

    raw_blocks = []
    date_text = day
    if isinstance(payload, Mapping):
        date_text = _text(payload.get("date")) or day
        blocks = payload.get("blocks")
        if isinstance(blocks, list):
            raw_blocks = blocks
    found = []
    for block in raw_blocks:
        norm = normalize_block(block if isinstance(block, Mapping) else None)
        if norm:
            found.append(norm)
    found.sort(key=lambda block: (clock_minutes(block["start"]) is None, clock_minutes(block["start"]) or 0))
    free = bool(isinstance(payload, Mapping) and payload.get("free") is True)
    return {
        "date": date_text,
        "free": free,
        "version": _version(payload if isinstance(payload, Mapping) else None),
        "blocks": found,
        "empty": len(found) == 0,
        "strip": format_strip(found),
    }


def _week_dates(payload: Mapping[str, Any], monday: str) -> list[str]:
    raw = payload.get("dates")
    if isinstance(raw, list):
        found = [_text(item)[:10] for item in raw if _text(item)]
        if found:
            return found
    if not monday:
        return []
    cursor = date.fromisoformat(monday)
    return [(cursor + timedelta(days=offset)).isoformat() for offset in range(7)]


def _prepared_blocks(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_blocks = payload.get("blocks")
    if not isinstance(raw_blocks, list):
        return []
    found = []
    for raw in raw_blocks:
        if not isinstance(raw, Mapping):
            continue
        norm = normalize_block(raw)
        if not norm:
            continue
        found.append(norm)
    return found


def normalize_week(payload: Mapping[str, Any] | None, start: str = "") -> dict[str, Any]:
    """Group a flat ``blocks`` list by date, or by ``bucket`` when coarse.

    ``resolution`` ``week`` or ``month`` has null clock times. Those
    blocks are rendered by ``bucket``, not by the clock.
    """

    body = payload if isinstance(payload, Mapping) else {}
    monday = _text(body.get("start")) or _text(start)
    dates = _week_dates(body, monday)
    end = _text(body.get("end")) or (dates[-1] if dates else "")
    resolution = _text(body.get("resolution")) or "hour"
    free_days = {_text(item)[:10] for item in body.get("free_days") or [] if _text(item)}
    blocks = _prepared_blocks(body)
    if resolution in {"week", "month"}:
        order: list[str] = []
        grouped: dict[str, list[dict[str, Any]]] = {}
        for block in blocks:
            key = block.get("bucket") or ""
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(block)
        return {
            "start": monday,
            "end": end,
            "dates": dates,
            "resolution": resolution,
            "days": [],
            "free_days": sorted(free_days),
            "buckets": [{"bucket": key, "blocks": grouped[key]} for key in order],
        }
    by_date: dict[str, list[dict[str, Any]]] = {}
    for block in blocks:
        by_date.setdefault(block.get("date") or "", []).append(block)
    days_out = [
        normalize_day(
            {
                "date": iso,
                "resolution": resolution,
                "free": iso in free_days,
                "version": _version(body),
                "blocks": by_date.get(iso, []),
            },
            iso,
        )
        for iso in dates
    ]
    return {
        "start": monday,
        "end": end,
        "dates": dates,
        "resolution": resolution,
        "free_days": sorted(free_days),
        "days": days_out,
        "buckets": [],
    }


def _version(source: Mapping[str, Any] | None) -> int | None:
    """``base_version`` or ``version`` on one record. Booleans are not versions."""

    if not isinstance(source, Mapping):
        return None
    for key in ("base_version", "version"):
        value = source.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def _record_version(source: Any) -> int | None:
    """The ``version`` field, or a bare integer. Not a task's own version."""

    if isinstance(source, bool) or source is None:
        return None
    if isinstance(source, int):
        return source
    if isinstance(source, str) and source.strip().isdigit():
        return int(source.strip())
    if not isinstance(source, Mapping) or "version" not in source:
        return None
    return _version({"version": source.get("version")})


def step_base_version(
    step: Mapping[str, Any] | None = None,
    schedule: Mapping[str, Any] | None = None,
    intake: Any = None,
) -> int | None:
    """``base_version`` for a step PATCH.

    Order is the step's ``version``, then the top-level ``version`` of
    the day or week response that carried the step, then the intake
    document from ``GET /api/intake/{id}``. A task block has no
    ``version`` in the schedule payload, so it is not consulted.
    """

    for source in (step, schedule, intake):
        found = _record_version(source)
        if found is not None:
            return found
    return None


def step_patch(done: bool, base_version: int) -> dict[str, Any]:
    """Body for ``PATCH /api/tasks/{task_id}/steps/{step_id}``.

    ``base_version`` is required. Omitting it is HTTP 400 on the server.
    """

    if isinstance(base_version, bool) or not isinstance(base_version, int):
        raise ValueError("base_version is required")
    return {"done": bool(done), "base_version": base_version}


def step_patch_path(task_id: Any, step_id: Any) -> str:
    return f"/api/tasks/{task_id}/steps/{step_id}"


def free_day_body(day: str, intake_id: str) -> dict[str, Any]:
    """``POST /api/schedule/day`` body."""

    return {"date": day, "free": True, "intake_id": intake_id}


def parse_actions(payload: Any) -> list[Any]:
    """``GET /api/llm_actions`` is ``{actions, limit}``. A bare list still parses."""

    if isinstance(payload, list):
        return list(payload)
    if isinstance(payload, Mapping) and isinstance(payload.get("actions"), list):
        return list(payload["actions"])
    return []


def seance_availability(status: int | None) -> str:
    """``ready`` when Seance can be posted, otherwise ``off``.

    404 means the route is not on this host. 503 is ``WOS_AI=off`` or
    no key. Both show a disabled button, ``AI is off``. 405 means the
    route exists and only POST is allowed, so the button stays ready.
    """

    if status == 405 or (isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300):
        return "ready"
    return "off"


def seance_request(day: str) -> dict[str, Any]:
    """Body for ``POST /api/seance``. ``context_note_ids`` may be empty."""

    return {
        "prompt": f"Plan {day}.",
        "context_note_ids": [],
    }


def workload_hours(item: Mapping[str, Any] | None) -> float:
    """Weekly hours for one task. Daily workload is seven times that number."""

    if not isinstance(item, Mapping):
        return 0.0
    weekly = _number(item.get("h_per_week"))
    if weekly is None:
        weekly = _number(item.get("workload"))
    if weekly is None:
        weekly = _number(item.get("hours"))
    if weekly is None:
        return 0.0
    if _text(item.get("workload_unit")) == "day":
        return weekly * 7
    return weekly


def _fmt_hours(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return text


def free_hours_line(used: float, free: float) -> str:
    """``31 of 28 free hours, 3 over`` or ``20 of 28 free hours, 8 under``."""

    over = used - free
    base = f"{_fmt_hours(used)} of {_fmt_hours(free)} free hours"
    if over > 1e-9:
        return base + f", {_fmt_hours(over)} over"
    if over < -1e-9:
        return base + f", {_fmt_hours(abs(over))} under"
    return base


def free_hours_total(items: list[Mapping[str, Any]] | None, free: float) -> str:
    used = sum(workload_hours(item) for item in (items or []))
    return free_hours_line(used, free)


def next_three_months(items: list[Mapping[str, Any]] | None, start: str) -> list[Mapping[str, Any]]:
    """Tasks that begin in the 92 days from ``start``."""

    if not start:
        return []
    origin = date.fromisoformat(start)
    last = origin + timedelta(days=92)
    found = []
    for item in items or []:
        if not isinstance(item, Mapping):
            continue
        raw = _text(item.get("start"))
        if len(raw) < 10:
            continue
        try:
            day = date.fromisoformat(raw[:10])
        except ValueError:
            continue
        if origin <= day <= last:
            found.append(item)
    found.sort(key=lambda item: (_text(item.get("start")), _text(item.get("title"))))
    return found


def provenance_marker(record: Mapping[str, Any] | None) -> dict[str, str] | None:
    """A quiet marker for model text. Human text returns None.

    ``by``, ``source``, or ``provenance`` may carry ``llm_written`` or
    ``llm_formatted``. ``agent`` is not a text marker; it is listed
    under Changes by agent.
    """

    if not isinstance(record, Mapping):
        return None
    values = {_text(record.get(key)).lower() for key in ("by", "source", "provenance")}
    if LLM_WRITTEN in values:
        return {"label": "✦ drafted", "title": "Drafted by a model"}
    if LLM_FORMATTED in values:
        return {"label": "✦ formatted", "title": "Formatted by a model"}
    return None


def agent_changes(records: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Rows from ``GET /api/llm_actions``. Human rows are not listed.

    ``target`` is ``<intake>/tasks/<id>`` (or a step or commitment).
    The summary is ``field: after``.
    """

    found = []
    for record in records or []:
        if not isinstance(record, Mapping) or record.get("id") is None:
            continue
        if _text(record.get("by")).lower() == "human":
            continue
        target = _text(record.get("target"))
        rest = target.split("/", 1)[1] if "/" in target else target
        field = _text(record.get("field"))
        after = _text(record.get("after"))
        if field and after:
            summary = field + ": " + after
        else:
            summary = after or field
        found.append(
            {
                "id": record.get("id"),
                "title": rest or "Change",
                "summary": summary,
                "by": _text(record.get("by")),
            }
        )
    return found


def undo_status(status: int | None) -> str:
    """``stale`` on HTTP 409 keeps the action. ``done`` may remove it."""

    if status == 409:
        return "stale"
    if isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300:
        return "done"
    return "failed"


def intake_free_hours(payload: Mapping[str, Any] | None) -> float | None:
    """``free_hours_per_week`` from ``GET /api/intake/{id}``."""

    if not isinstance(payload, Mapping):
        return None
    return _number(payload.get("free_hours_per_week"))


def _dep_ids(item: Mapping[str, Any]) -> list[str]:
    raw = item.get("depends_on")
    if raw is None or isinstance(raw, bool):
        return []
    if isinstance(raw, list):
        return [str(part).strip() for part in raw if str(part).strip()]
    return [part.strip() for part in str(raw).split(",") if part.strip()]


def _is_wait(item: Mapping[str, Any]) -> bool:
    if item.get("wait") is True or item.get("waiting") is True:
        return True
    if _text(item.get("kind")).lower() == "wait":
        return True
    return _text(item.get("type")).lower() == "wait"


def waiting_on(item: Mapping[str, Any] | None) -> str:
    """``Waiting on X`` from ``reason``, else ``wait_text`` or the notes."""

    if not isinstance(item, Mapping):
        return ""
    text = _text(item.get("reason")) or _text(item.get("wait_text"))
    if not text and _is_wait(item):
        text = _text(item.get("notes"))
    if not text:
        return ""
    if text.lower().startswith("waiting on "):
        return text[0].upper() + text[1:]
    return "Waiting on " + text


def is_blocked(item: Mapping[str, Any] | None, catalog: list[Mapping[str, Any]] | None = None) -> bool:
    """True when ``status`` is ``blocked``, ``depends_on`` is not done, or a wait is active.

    A predecessor that is not in the catalog has not been seen done,
    so the item stays blocked. Every loaded occurrence of that task
    must be done to clear it.
    """

    if not isinstance(item, Mapping):
        return False
    if _text(item.get("status")).lower() == "blocked":
        return True
    if _is_wait(item):
        return True
    deps = _dep_ids(item)
    if not deps:
        return False
    others = [other for other in (catalog or []) if isinstance(other, Mapping)]
    for dep in deps:
        matches = [
            other
            for other in others
            if other.get("task_id") is not None and str(other.get("task_id")) == dep
        ]
        if not matches:
            return True
        if not all(other.get("done") is True for other in matches):
            return True
    return False


def blocked_label(item: Mapping[str, Any] | None, catalog: list[Mapping[str, Any]] | None = None) -> str:
    if is_blocked(item, catalog):
        return "Blocked"
    return ""


def is_planning(item: Mapping[str, Any] | None) -> bool:
    if not isinstance(item, Mapping):
        return False
    return _text(item.get("type")).lower() in {"planning", "plan"}


def decision_note(task_id: Any, text: str) -> dict[str, Any]:
    """Grimoire inbox item for ``What did you decide?``."""

    return {
        "task_id": task_id,
        "title": "Decision",
        "body": text.strip(),
    }


def related_tasks(item: Mapping[str, Any] | None, items: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Other tasks that share intake, category, or a depends_on link.

    Nothing here is written. Apply is a separate step.
    """

    if not isinstance(item, Mapping):
        return []
    own = str(item.get("id"))
    own_task = str(item.get("task_id")) if item.get("task_id") is not None else ""
    intake = _text(item.get("intake_id"))
    category = _text(item.get("category")).lower()
    deps = set(_dep_ids(item))
    found = []
    seen: set[str] = set()
    for other in items or []:
        if not isinstance(other, Mapping):
            continue
        ident = str(other.get("id"))
        if ident == own or ident in seen:
            continue
        other_task = str(other.get("task_id")) if other.get("task_id") is not None else ""
        other_deps = set(_dep_ids(other))
        same_intake = bool(intake) and _text(other.get("intake_id")) == intake and other_task != own_task
        same_category = bool(category) and _text(other.get("category")).lower() == category and other_task != own_task
        linked = (own_task and own_task in other_deps) or (other_task and other_task in deps)
        if not (same_intake or same_category or linked):
            continue
        seen.add(ident)
        found.append(
            {
                "id": other.get("id"),
                "task_id": other.get("task_id"),
                "title": _text(other.get("title")) or "Untitled",
                "version": other.get("version") or 1,
            }
        )
    return found


def apply_decision_patches(decision: str, selected: list[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """PATCH bodies for the checked tasks. An empty selection changes nothing."""

    text = decision.strip()
    patches = []
    for item in selected or []:
        if not isinstance(item, Mapping) or item.get("id") is None:
            continue
        note = f"Decision: {text}" if text else ""
        if not note:
            continue
        version = item.get("version")
        if isinstance(version, bool) or not isinstance(version, int):
            version = 1
        patches.append(
            {
                "id": item.get("id"),
                "fields": {"notes": note, "base_version": version},
            }
        )
    return patches


def outstanding(items: list[Mapping[str, Any]] | None, day: str) -> list[dict[str, Any]]:
    """Undone items that do not cover ``day``, including unscheduled rows."""

    found = []
    for item in items or []:
        if not isinstance(item, Mapping) or item.get("done") is True:
            continue
        start = _text(item.get("start"))
        end = _text(item.get("end")) or start
        if start and end and start <= day <= end:
            continue
        found.append(
            {
                "id": item.get("id"),
                "task_id": item.get("task_id"),
                "title": _text(item.get("title")) or "Untitled",
                "version": item.get("version") or 1,
                "start": start,
                "end": end,
            }
        )
    return found


def move_to_today_patch(item: Mapping[str, Any] | None, day: str) -> dict[str, Any] | None:
    if not isinstance(item, Mapping) or item.get("id") is None or not day:
        return None
    version = item.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        version = 1
    return {
        "id": item.get("id"),
        "fields": {"start": day, "end": day, "base_version": version},
    }
