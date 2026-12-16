"""Day and week schedules from stored commitments and plan rows.

Recurring commitments and the week template occupy time first. Task
steps then fill the gaps inside the waking window. Planning uses
``free_hours_per_week`` when the template or a weekly commitment
defines one, and ``hours_per_week`` otherwise.

``resolution`` ``week`` or ``month`` leaves ``start`` and ``end`` null
and groups tasks into that bucket. Finer resolutions keep clock times.

No model is called.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from core.devdb import (
    ConflictError,
    DevDBError,
    NotFoundError,
    error_body,
    open_from_request,
    optional_version,
    request_json,
)
from core.planner import PlannerError, plan
from core.when_text import (
    commitment_occurs,
    compile_resolution,
    compile_waking,
    compile_week_template,
    free_hours_per_week,
    iso_week,
    month_bucket,
    parse_day,
    parse_when,
    weekday_name,
)

API_PREFIX = "/api/schedule"
ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/schedule/day"),
    ("POST", "/api/schedule/day"),
    ("GET", "/api/schedule/week"),
)
_KINDS = {"work", "chore", "workout", "social", "birthday", "other"}
_ACTORS = {"human", "llm_written", "llm_formatted"}


def register(router: Any) -> None:
    """Mount the day and week schedule routes."""

    handlers = {
        ("GET", "/api/schedule/day"): _handle_day,
        ("POST", "/api/schedule/day"): _handle_free_day,
        ("GET", "/api/schedule/week"): _handle_week,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def compile_schedule_fields(
    body: dict[str, Any],
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    """Commitments, template, waking window, resolution, and free hours."""

    prior = previous or {}
    try:
        if "commitments" in body:
            commitments = _compile_commitments(body.get("commitments"), prior.get("commitments") or [])
        else:
            commitments = list(prior.get("commitments") or [])
        if "week_template" in body:
            template = compile_week_template(body.get("week_template"))
        else:
            template = compile_week_template(prior.get("week_template") or {})
        if "waking_window" in body:
            waking = compile_waking(body.get("waking_window"), None)
        else:
            waking = compile_waking(None, prior.get("waking_window"))
        if "resolution" in body:
            resolution = compile_resolution(body.get("resolution"))
        else:
            resolution = prior.get("resolution")
        if "free_days" in body:
            free_days = _compile_free_days(body.get("free_days"))
        else:
            free_days = _compile_free_days(prior.get("free_days") or [])
        if "free_hours_per_week" in body:
            stated = _stated_hours(body.get("free_hours_per_week"))
        else:
            stated = prior.get("free_hours_per_week")
        computed = free_hours_per_week(template, commitments, waking)
    except ValueError as exc:
        raise DevDBError(str(exc)) from exc
    return {
        "commitments": commitments,
        "week_template": template,
        "waking_window": waking,
        "resolution": resolution,
        "free_hours_per_week": stated,
        "computed_free_hours_per_week": computed,
        "free_days": free_days,
    }


def planning_hours(intake: dict[str, Any]) -> float:
    """Weekly pool the planner should use.

    The client's ``free_hours_per_week`` wins. A null value falls back to
    ``computed_free_hours_per_week``, then ``hours_per_week``, then 40.
    """

    stated = intake.get("free_hours_per_week")
    if _is_number(stated):
        return float(stated)
    computed = intake.get("computed_free_hours_per_week")
    if _is_number(computed):
        return float(computed)
    hours = intake.get("hours_per_week")
    if _is_number(hours):
        return float(hours)
    return 40.0


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _stated_hours(value: object) -> int | float | None:
    if value is None:
        return None
    if not _is_number(value):
        raise ValueError("free_hours_per_week must be a number or null")
    if isinstance(value, float):
        return value
    return int(value)


def annotate_tasks(doc: dict[str, Any]) -> None:
    """Add ``sprint`` and, for waits, ``status`` ``blocked`` on each task."""

    tasks = [task for task in doc.get("tasks") or [] if isinstance(task, dict)]
    items = [item for item in doc.get("plan_items") or [] if isinstance(item, dict)]
    sprints = _sprints(tasks, items)
    _stamp_many(tasks, sprints)
    for category in doc.get("categories") or []:
        for goal in list(category.get("goals") or []) + list(category.get("lists") or []):
            if not isinstance(goal, dict):
                continue
            for task in goal.get("tasks") or []:
                if not isinstance(task, dict):
                    continue
                _stamp_one(task, sprints)
                for step in task.get("steps") or []:
                    if isinstance(step, dict):
                        _stamp_one(step, sprints)


def annotate_plan(intake: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Clock times, sprint, and blocked status on a plan-item response."""

    tasks = [task for task in intake.get("tasks") or [] if isinstance(task, dict)]
    by_id = {int(task["id"]): task for task in tasks if task.get("id") is not None}
    resolution = intake.get("resolution") or "hour"
    placed = _place(intake, items) if resolution in {"minute", "hour", "day"} else {}
    sprints = _sprints(tasks, items)
    stamped = []
    for item in items:
        copy = dict(item)
        task_id = copy.get("task_id")
        task = by_id.get(int(task_id)) if task_id is not None else None
        root = _root_id(task, by_id) if task is not None else task_id
        copy["sprint"] = sprints.get(int(root)) if root is not None else None
        if resolution in {"week", "month"}:
            copy["start_time"] = None
            copy["end_time"] = None
            try:
                day = parse_day(str(copy.get("start")), "start")
            except ValueError:
                day = None
            copy["bucket"] = None if day is None else (iso_week(day) if resolution == "week" else month_bucket(day))
        else:
            times = None
            if task_id is not None:
                times = placed.get((int(task_id), str(copy.get("start"))))
                if times is None and root is not None:
                    times = placed.get((int(root), str(copy.get("start"))))
            copy["start_time"] = None if times is None else times[0]
            copy["end_time"] = None if times is None else times[1]
        if _is_blocked(copy, task):
            copy["wait"] = True
            copy["status"] = "blocked"
            copy["reason"] = _blocked_reason(task, by_id, copy)
        stamped.append(copy)
    return stamped


def build_day(intake: dict[str, Any], day: date, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = _defer_free_days(intake, items if items is not None else _rows(intake))
    return {
        "date": day.isoformat(),
        "resolution": intake.get("resolution") or "hour",
        "free": _is_free(intake, day),
        "version": intake.get("version"),
        "blocks": _blocks_for(intake, day, rows),
    }


def build_week(intake: dict[str, Any], start: date, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = _defer_free_days(intake, items if items is not None else _rows(intake))
    days = [start + timedelta(days=offset) for offset in range(7)]
    resolution = intake.get("resolution") or "hour"
    if resolution in {"week", "month"}:
        blocks = _coarse_blocks(intake, days, rows, resolution)
    else:
        blocks = []
        for day in days:
            for block in _blocks_for(intake, day, rows):
                labeled = dict(block)
                labeled["date"] = day.isoformat()
                blocks.append(labeled)
    return {
        "start": start.isoformat(),
        "end": days[-1].isoformat(),
        "dates": [day.isoformat() for day in days],
        "resolution": resolution,
        "free_days": [day.isoformat() for day in days if _is_free(intake, day)],
        "version": intake.get("version"),
        "blocks": blocks,
    }


def _handle_day(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        day = parse_day(_query_first(request, "date") or "", "date")
        with open_from_request(request) as db:
            intake = _intake(db, request)
        return build_day(intake, day)
    except (DevDBError, ValueError) as exc:
        if isinstance(exc, DevDBError):
            return error_body(exc)
        return error_body(DevDBError(str(exc)))


def _handle_free_day(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        day = parse_day(str(payload.get("date") or ""), "date")
        if type(payload.get("free")) is not bool:
            raise DevDBError("free must be true or false")
        intake_id = payload.get("intake_id")
        if not isinstance(intake_id, str) or not intake_id.strip():
            raise DevDBError("intake_id is required")
        base_version = optional_version(payload)
        with open_from_request(request) as db:
            intake = db.get_intake(intake_id.strip())
            if intake is None:
                raise NotFoundError("intake not found")
            current = intake.get("version")
            if base_version is not None and base_version != current:
                raise ConflictError(
                    f"base_version {base_version} != current {current}",
                    base_version=base_version,
                    version=current,
                )
            marked = [item for item in intake.get("free_days") or [] if item != day.isoformat()]
            if payload["free"]:
                marked.append(day.isoformat())
            intake["free_days"] = sorted(marked)
            saved = db.put_intake(intake_id.strip(), intake, current)
        return build_day(saved, day)
    except (DevDBError, ValueError) as exc:
        if isinstance(exc, DevDBError):
            return error_body(exc)
        return error_body(DevDBError(str(exc)))


def _handle_week(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        start = parse_day(_query_first(request, "start") or "", "start")
        with open_from_request(request) as db:
            intake = _intake(db, request)
        return build_week(intake, start)
    except (DevDBError, ValueError) as exc:
        if isinstance(exc, DevDBError):
            return error_body(exc)
        return error_body(DevDBError(str(exc)))


def _intake(db: Any, request: Any) -> dict[str, Any]:
    intake_id = _query_first(request, "intake_id")
    if not intake_id:
        raise DevDBError("intake_id is required")
    intake = db.get_intake(intake_id)
    if intake is None:
        raise NotFoundError("intake not found")
    return intake


def _rows(intake: dict[str, Any]) -> list[dict[str, Any]]:
    stored = [item for item in intake.get("plan_items") or [] if isinstance(item, dict)]
    if stored:
        return stored
    start = intake.get("start") or intake.get("intake_date")
    if not start:
        return []
    tasks = [dict(task) for task in intake.get("tasks") or [] if isinstance(task, dict)]
    try:
        result = plan(
            tasks,
            intake_date=start,
            horizon_end=intake.get("horizon_end"),
            hours_per_week=planning_hours(intake),
            blocked_dates=intake.get("blocked_dates") or [],
            goal_rank=_goal_rank(intake),
        )
    except PlannerError as exc:
        raise DevDBError(str(exc)) from exc
    rows = []
    for row in result.rows:
        rows.append(
            {
                "task_id": int(row.task_id),
                "title": row.title,
                "type": row.type,
                "start": row.start,
                "end": row.end,
                "hours": row.hours,
                "wait": bool(row.wait),
                "notes": row.notes,
                "done": False,
            }
        )
    return rows


def _blocks_for(intake: dict[str, Any], day: date, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    resolution = intake.get("resolution") or "hour"
    free_day = _is_free(intake, day)
    timed = _occupied(intake, day)
    tasks = {int(task["id"]): task for task in intake.get("tasks") or [] if isinstance(task, dict) and task.get("id") is not None}
    day_items = [item for item in items if _covers(item, day)]
    roots = []
    children: dict[int, list[dict[str, Any]]] = {}
    blocked = []
    for item in day_items:
        task = tasks.get(int(item["task_id"])) if item.get("task_id") is not None else None
        if _is_blocked(item, task):
            blocked.append(item)
            continue
        parent = None if task is None else task.get("parent_id")
        if parent:
            children.setdefault(int(parent), []).append(item)
        else:
            roots.append(item)
    coarse = resolution in {"week", "month"}
    blocks: list[dict[str, Any]] = []
    if not coarse:
        for block in timed:
            blocks.append(_fixed_block(block))
    cursor = _gaps(intake, timed) if not coarse else []
    if free_day:
        roots = []
        children = {}
        blocked = []
    for item in roots:
        task = tasks.get(int(item["task_id"]))
        minutes = int(round(float(item.get("hours") or 0) * 60))
        start_time, end_time = (None, None) if coarse else _take_gap(cursor, minutes)
        steps = _steps_for(task, children.get(int(item["task_id"]), []), tasks, day, intake.get("version"))
        blocks.append(_task_block(item, task, start_time, end_time, steps, resolution, day))
    seen_parents = {block.get("task_id") for block in blocks}
    for parent_id, kids in children.items():
        if parent_id in seen_parents:
            continue
        parent = tasks.get(parent_id)
        minutes = sum(int(round(float(item.get("hours") or 0) * 60)) for item in kids)
        start_time, end_time = (None, None) if coarse else _take_gap(cursor, minutes)
        sample = kids[0]
        steps = _steps_for(parent, kids, tasks, day, intake.get("version"))
        blocks.append(_task_block(sample, parent, start_time, end_time, steps, resolution, day, title_from=parent))
    for item in blocked:
        task = tasks.get(int(item["task_id"])) if item.get("task_id") is not None else None
        block = _task_block(item, task, None, None, [], resolution, day)
        block["wait"] = True
        block["status"] = "blocked"
        block["reason"] = _blocked_reason(task, tasks, item)
        block["kind"] = "wait"
        blocks.append(block)
    if coarse:
        for block in timed:
            fixed = _fixed_block(block)
            fixed["start"] = None
            fixed["end"] = None
            fixed["bucket"] = iso_week(day) if resolution == "week" else month_bucket(day)
            blocks.append(fixed)
        for block in blocks:
            block["start"] = None
            block["end"] = None
    else:
        blocks.sort(key=lambda block: (block.get("start") is None, block.get("start") or "", block.get("title") or ""))
    return blocks


def _coarse_blocks(
    intake: dict[str, Any],
    days: list[date],
    items: list[dict[str, Any]],
    resolution: str,
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    order: list[tuple[str, str, int | None]] = []
    for day in days:
        for block in _blocks_for(intake, day, items):
            bucket = iso_week(day) if resolution == "week" else month_bucket(day)
            key = (bucket, str(block.get("title")), block.get("task_id"))
            if key in grouped:
                continue
            copy = dict(block)
            copy["date"] = day.isoformat()
            copy["start"] = None
            copy["end"] = None
            copy["bucket"] = bucket
            grouped[key] = copy
            order.append(key)
    return [grouped[key] for key in order]


def _occupied(intake: dict[str, Any], day: date) -> list[dict[str, Any]]:
    blocks = []
    name = weekday_name(day)
    for item in (intake.get("week_template") or {}).get(name) or []:
        blocks.append(
            {
                "start": item["start"],
                "end": item["end"],
                "title": item["label"],
                "kind": item["kind"],
                "by": item.get("by") or "human",
            }
        )
    for item in intake.get("commitments") or []:
        if not commitment_occurs(item, day):
            continue
        if item.get("start_time") and item.get("end_time"):
            blocks.append(
                {
                    "start": item["start_time"],
                    "end": item["end_time"],
                    "title": item["title"],
                    "kind": item["kind"],
                    "by": item.get("by") or "human",
                }
            )
        else:
            blocks.append(
                {
                    "start": None,
                    "end": None,
                    "title": item["title"],
                    "kind": item["kind"],
                    "by": item.get("by") or "human",
                }
            )
    return blocks


def _fixed_block(block: dict[str, Any]) -> dict[str, Any]:
    return {
        "start": block.get("start"),
        "end": block.get("end"),
        "title": block["title"],
        "kind": block["kind"],
        "task_id": None,
        "steps": [],
        "by": block.get("by") or "human",
    }


def _gaps(intake: dict[str, Any], occupied: list[dict[str, Any]]) -> list[list[int]]:
    waking = intake.get("waking_window") or {"start": "07:00", "end": "22:00"}
    start = _minutes(waking["start"])
    end = _minutes(waking["end"])
    spans = []
    for block in occupied:
        if block.get("start") and block.get("end"):
            spans.append((_minutes(block["start"]), _minutes(block["end"])))
    spans.sort()
    gaps: list[list[int]] = []
    cursor = start
    for span_start, span_end in spans:
        if span_start > cursor:
            gaps.append([cursor, min(span_start, end)])
        cursor = max(cursor, span_end)
    if cursor < end:
        gaps.append([cursor, end])
    return [gap for gap in gaps if gap[1] > gap[0]]


def _take_gap(gaps: list[list[int]], minutes: int) -> tuple[str | None, str | None]:
    if minutes <= 0 or not gaps:
        return None, None
    for gap in gaps:
        room = gap[1] - gap[0]
        if room <= 0:
            continue
        used = min(room, minutes)
        start = gap[0]
        end = gap[0] + used
        gap[0] = end
        return _hhmm(start), _hhmm(end)
    return None, None


def _steps_for(
    task: dict[str, Any] | None,
    child_items: list[dict[str, Any]],
    tasks: dict[int, dict[str, Any]],
    day: date,
    version: int | None,
) -> list[dict[str, Any]]:
    del day
    steps = []
    seen: set[int] = set()
    for item in child_items:
        task_id = item.get("task_id")
        if task_id is None or int(task_id) in seen:
            continue
        child = tasks.get(int(task_id))
        if child is None or child.get("accepted") is False:
            continue
        seen.add(int(task_id))
        steps.append(_step_payload(child, item, version))
    if steps or task is None:
        return steps
    for child in task.get("steps") or []:
        if not isinstance(child, dict) or child.get("accepted") is False:
            continue
        if child.get("id") in seen:
            continue
        steps.append(_step_payload(child, None, version))
    return steps


def _step_payload(child: dict[str, Any], item: dict[str, Any] | None, version: int | None) -> dict[str, Any]:
    minutes = child.get("minutes")
    if type(minutes) is not int:
        minutes = child.get("est_minutes") if type(child.get("est_minutes")) is int else 0
    return {
        "id": child.get("id"),
        "title": child.get("title") or "",
        "minutes": minutes,
        "done": bool(item.get("done")) if item else bool(child.get("done")),
        "by": child.get("by") or "human",
        "version": version,
    }


def _task_block(
    item: dict[str, Any],
    task: dict[str, Any] | None,
    start: str | None,
    end: str | None,
    steps: list[dict[str, Any]],
    resolution: str,
    day: date,
    title_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source = title_from or task
    title = (source or item).get("title") or item.get("title") or ""
    kind = (source or item).get("type") or item.get("type") or "work"
    if kind not in _KINDS and kind not in {"planning", "sprint", "recurring", "habit-reserved", "wait"}:
        kind = "work"
    block = {
        "start": start,
        "end": end,
        "title": title,
        "kind": "work" if kind in {"planning", "sprint", "recurring"} else kind,
        "task_id": None if source is None else source.get("id", item.get("task_id")),
        "steps": steps,
        "by": (source or item).get("by") or "human",
    }
    if title_from is not None and title_from.get("id") is not None:
        block["task_id"] = title_from["id"]
    elif task is not None and task.get("parent_id"):
        block["task_id"] = task.get("parent_id")
    if resolution == "week":
        block["bucket"] = iso_week(day)
    elif resolution == "month":
        block["bucket"] = month_bucket(day)
    return block


def _place(intake: dict[str, Any], items: list[dict[str, Any]]) -> dict[tuple[int, str], tuple[str, str]]:
    items = _defer_free_days(intake, items)
    found: dict[tuple[int, str], tuple[str, str]] = {}
    days: set[date] = set()
    for item in items:
        try:
            start = parse_day(str(item.get("start")), "start")
            end = parse_day(str(item.get("end")), "end")
        except ValueError:
            continue
        cursor = start
        while cursor <= end:
            days.add(cursor)
            cursor += timedelta(days=1)
    tasks = {int(task["id"]): task for task in intake.get("tasks") or [] if isinstance(task, dict) and task.get("id") is not None}
    for day in sorted(days):
        for block in _blocks_for(intake, day, items):
            if block.get("task_id") is None or block.get("start") is None or block.get("end") is None:
                continue
            found[(int(block["task_id"]), day.isoformat())] = (block["start"], block["end"])
            for step in block.get("steps") or []:
                if step.get("id") is not None:
                    found[(int(step["id"]), day.isoformat())] = (block["start"], block["end"])
            task = tasks.get(int(block["task_id"]))
            if task is not None:
                for step in task.get("steps") or []:
                    if isinstance(step, dict) and step.get("id") is not None:
                        found[(int(step["id"]), day.isoformat())] = (block["start"], block["end"])
    return found


def _sprints(tasks: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_id = {int(task["id"]): task for task in tasks if task.get("id") is not None}
    grouped: dict[int, list[dict[str, Any]]] = {}
    for item in items:
        if item.get("task_id") is None:
            continue
        task = by_id.get(int(item["task_id"]))
        root = _root_id(task, by_id) if task is not None else int(item["task_id"])
        grouped.setdefault(int(root), []).append(item)
        if task is not None and task.get("parent_id"):
            grouped.setdefault(int(task["id"]), []).append(item)
    found = {}
    for task_id, rows in grouped.items():
        starts = [str(row["start"]) for row in rows if row.get("start")]
        ends = [str(row["end"]) for row in rows if row.get("end")]
        if not starts or not ends:
            continue
        start = min(starts)
        end = max(ends)
        try:
            days = (parse_day(end, "end") - parse_day(start, "start")).days + 1
        except ValueError:
            continue
        hours = sum(float(row.get("hours") or 0) for row in rows)
        found[task_id] = {"start": start, "end": end, "days": days, "hours": hours}
    return found


def _stamp_many(tasks: list[dict[str, Any]], sprints: dict[int, dict[str, Any]]) -> None:
    by_id = {int(task["id"]): task for task in tasks if task.get("id") is not None}
    for task in tasks:
        _stamp_one(task, sprints, by_id)


def _stamp_one(
    task: dict[str, Any],
    sprints: dict[int, dict[str, Any]],
    by_id: dict[int, dict[str, Any]] | None = None,
) -> None:
    if task.get("id") is not None:
        task["sprint"] = sprints.get(int(task["id"]))
    else:
        task["sprint"] = None
    if task.get("kind") == "wait" or task.get("type") == "wait":
        task["status"] = "blocked"
        task["reason"] = _blocked_reason(task, by_id or {}, task)
        task["wait"] = True


def _blocked_reason(task: dict[str, Any] | None, tasks: dict[int, dict[str, Any]], item: dict[str, Any]) -> str:
    if task is not None:
        for key in ("wait_for", "wait_text"):
            text = task.get(key)
            if isinstance(text, str) and text.strip():
                return f"Waiting on {text.strip()}"
        names = []
        for dep in task.get("depends_on") or []:
            other = tasks.get(int(dep))
            if other is not None and other.get("title"):
                names.append(str(other["title"]))
        if names:
            return "Waiting on " + ", ".join(names)
    notes = item.get("notes") if isinstance(item, dict) else None
    if isinstance(notes, str) and notes.strip():
        return f"Waiting on {notes.strip()}"
    return "Waiting on a predecessor"


def _is_blocked(item: dict[str, Any], task: dict[str, Any] | None) -> bool:
    if item.get("wait") or item.get("type") == "wait" or item.get("status") == "blocked":
        return True
    if task is None:
        return False
    return task.get("kind") == "wait" or task.get("type") == "wait"


def _root_id(task: dict[str, Any] | None, tasks: dict[int, dict[str, Any]]) -> int | None:
    if task is None or task.get("id") is None:
        return None
    seen = set()
    current = task
    while current.get("parent_id") and int(current["parent_id"]) not in seen:
        seen.add(int(current["id"]))
        parent = tasks.get(int(current["parent_id"]))
        if parent is None:
            break
        current = parent
    return int(current["id"])


def _covers(item: dict[str, Any], day: date) -> bool:
    try:
        start = parse_day(str(item.get("start")), "start")
        end = parse_day(str(item.get("end")), "end")
    except ValueError:
        return False
    return start <= day <= end


def _compile_commitments(raw: object, previous: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, list):
        raise ValueError("commitments must be a list")
    prior = {int(item["id"]): item for item in previous if isinstance(item, dict) and item.get("id") is not None}
    used = set(prior)
    found = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("commitment must be an object")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("commitment title is required")
        kind = item.get("kind")
        if kind not in _KINDS:
            raise ValueError("commitment kind must be work, chore, workout, social, birthday, or other")
        when_text = item.get("when_text")
        if not isinstance(when_text, str):
            raise ValueError("when_text must be a string")
        parsed = parse_when(when_text)
        rrule = _client_or_parsed(item, "rrule", parsed["rrule"])
        start_time = _client_or_parsed(item, "start_time", parsed["start_time"])
        end_time = _client_or_parsed(item, "end_time", parsed["end_time"])
        on_date = _client_or_parsed(item, "date", parsed["date"])
        if item.get("id") is not None:
            if isinstance(item.get("id"), bool) or not isinstance(item.get("id"), int) or item["id"] < 1:
                raise ValueError("commitment id must be a positive integer")
            commitment_id = int(item["id"])
        else:
            commitment_id = 1
            while commitment_id in used:
                commitment_id += 1
        if commitment_id in {row["id"] for row in found}:
            raise ValueError(f"duplicate commitment id {commitment_id}")
        used.add(commitment_id)
        actor = item.get("by", None if commitment_id not in prior else prior[commitment_id].get("by"))
        if actor in (None, "human"):
            actor = "human"
        elif actor == "agent":
            actor = "llm_written"
        elif actor not in _ACTORS:
            raise ValueError("by must be human, llm_written, or llm_formatted")
        found.append(
            {
                "id": commitment_id,
                "title": title.strip(),
                "kind": kind,
                "when_text": when_text,
                "rrule": rrule,
                "start_time": start_time,
                "end_time": end_time,
                "date": on_date,
                "unparsed": rrule is None,
                "by": actor,
            }
        )
    return found


def _client_or_parsed(item: dict[str, Any], key: str, parsed: object) -> object:
    """Keep a field the client sent. Parse ``when_text`` only to fill a gap."""

    if key not in item:
        return parsed
    value = item.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{key} must be a string or null")
    return value


def _is_free(intake: dict[str, Any], day: date) -> bool:
    return day.isoformat() in set(intake.get("free_days") or [])


def _defer_free_days(intake: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Move task rows that start on a free day onto the next scheduled day.

    Commitments stay on the free day. The row keeps its length. A free day
    is not a blocked date: blocked dates drop the occurrence, and a free day
    only keeps tasks out of that calendar day.
    """

    free = set(intake.get("free_days") or [])
    if not free:
        return items
    deferred = []
    for item in items:
        copy = dict(item)
        try:
            start = parse_day(str(copy.get("start")), "start")
            end = parse_day(str(copy.get("end")), "end")
        except ValueError:
            deferred.append(copy)
            continue
        guard = 0
        while start.isoformat() in free and guard < 366:
            start += timedelta(days=1)
            end += timedelta(days=1)
            guard += 1
        copy["start"] = start.isoformat()
        copy["end"] = end.isoformat()
        deferred.append(copy)
    return deferred


def _compile_free_days(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, list):
        raise ValueError("free_days must be a list")
    found: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("free_days must be YYYY-MM-DD dates")
        iso = parse_day(item, "free_days").isoformat()
        if iso not in found:
            found.append(iso)
    found.sort()
    return found


def _goal_rank(intake: dict[str, Any]) -> list[int]:
    ordered = []
    for category in intake.get("categories") or []:
        for task_list in category.get("lists") or []:
            if task_list.get("id") is None:
                continue
            ordered.append((int(category.get("rank") or 0), int(task_list.get("rank") or 0), int(task_list["id"])))
    ordered.sort()
    return [list_id for _category_rank, _list_rank, list_id in ordered]


def _query_first(request: Any, name: str) -> str | None:
    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str):
        values = [values]
    if not values:
        return None
    text = str(values[0]).strip()
    return text or None


def _minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


__all__ = [
    "API_PREFIX",
    "ROUTES",
    "annotate_plan",
    "annotate_tasks",
    "build_day",
    "build_week",
    "compile_schedule_fields",
    "planning_hours",
    "register",
]
