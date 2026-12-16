"""Generate a plan from a stored intake and serve it by date.

``register(router)`` mounts:

* ``POST /api/plan/generate`` — run :func:`core.planner.plan` on the
  stored intake tasks and replace that intake's plan items. The body
  Seance sends (``intake_id``, ``source``, ``model``, ``estimates``,
  ``plan``) is accepted. ``estimates`` and ``plan`` are not copied onto
  the schedule: those are month buckets, and this route stores dated
  plan items. The response includes ``id`` (``plan-<intake_id>``) and
  ``status`` ``generated``.
* ``GET /api/plan/items?from=&to=`` — items whose span overlaps the
  inclusive range. Daily, weekly, and yearly views use the same query.
  ``task_id=1,2,3`` returns those tasks with no date range. Both
  together are the intersection. A bad ``task_id`` is HTTP 400 and the
  body is one plain sentence.
* ``PATCH /api/plan/items/{id}`` — change any of ``start``, ``end``,
  ``done``, and ``rank``. Send ``base_version``. A stale value is 409.
  After a successful write the handler rechecks ``depends_on`` and
  returns ``conflicts``, a list of plain-text reasons. A bad dependency
  does not raise and does not undo the edit.

No model is called. The planner's estimate spell is the type default
when a task has no ``est_minutes``. ``WOS_AI=off`` changes nothing.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from core.devdb import (
    ConflictError,
    DevDB,
    DevDBError,
    NotFoundError,
    error_body,
    open_from_request,
    optional_version,
    request_json,
)
from core.planner import PlannerError, plan
from core.schedule_api import annotate_plan, planning_hours

API_PREFIX = "/api/plan"

ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/plan/generate"),
    ("GET", "/api/plan/items"),
    ("PATCH", "/api/plan/items/{id}"),
)


def register(router: Any) -> None:
    """Mount plan routes with ``router.add(method, pattern, handler)``."""

    handlers = {
        ("POST", "/api/plan/generate"): _handle_generate,
        ("GET", "/api/plan/items"): _handle_items,
        ("PATCH", "/api/plan/items/{id}"): _handle_patch,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def generate_plan(
    db: DevDB,
    intake_id: str,
    *,
    base_version: int | None = None,
    source: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Schedule ``intake_id`` and store one plan item per planner row.

    The stored ``tasks`` list is passed through. It is already the shape
    :func:`core.planner.plan` reads.
    """

    intake = db.get_intake(intake_id)
    if intake is None:
        raise NotFoundError("intake not found")
    if base_version is not None and base_version != intake["version"]:
        raise ConflictError(
            f"base_version {base_version} != current {intake['version']}",
            base_version=base_version,
            version=intake["version"],
        )
    start = intake.get("start") or intake.get("intake_date")
    if not start:
        raise DevDBError("start is required")
    tasks = [dict(task) for task in intake.get("tasks") or []]
    _stamp_ranks(intake, tasks)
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
    by_id = {int(task["id"]): task for task in tasks}
    payload = []
    for index, row in enumerate(result.rows, start=1):
        task = by_id.get(int(row.task_id))
        payload.append(
            {
                "task_id": int(row.task_id),
                "title": row.title,
                "type": row.type,
                "start": row.start,
                "end": row.end,
                "hours": row.hours,
                "done": False,
                "rank": index,
                "notes": row.notes,
                "wait": bool(row.wait),
                "category": "" if task is None else (task.get("category") or ""),
                "list": "" if task is None else (task.get("list") or ""),
                "source_note": None if task is None else task.get("source_note"),
                "refs": list(row.refs) if task is None else list(task.get("refs") or []),
                "category_rank": int(row.category_rank),
                "goal_rank": int(row.goal_rank),
                "depends_on": list(row.depends_on),
            }
        )
    items = annotate_plan(intake, db.replace_plan_items(intake_id, payload))
    body: dict[str, Any] = {
        "id": f"plan-{intake_id}",
        "status": "generated",
        "intake_id": intake_id,
        "items": items,
        "unscheduled": [row.to_dict() for row in result.unscheduled],
        "overload_weeks": [row.to_dict() for row in result.overload_weeks],
    }
    if source is not None:
        body["source"] = source
    if model is not None:
        body["model"] = model
    return body


def dependency_conflicts(db: DevDB, item: dict[str, Any]) -> list[str]:
    """Plain-text reasons the item's span breaks ``depends_on``. Never raises."""

    try:
        return _dependency_conflicts(db, item)
    except Exception as exc:
        return [f"could not recheck dependencies: {exc}"]


def _handle_generate(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        intake_id = payload.get("intake_id") or payload.get("id")
        if not isinstance(intake_id, str) or not intake_id.strip():
            raise DevDBError("intake_id is required")
        if "estimates" in payload and not isinstance(payload.get("estimates"), list):
            raise DevDBError("estimates must be a list")
        if "plan" in payload and payload.get("plan") is not None and not isinstance(payload.get("plan"), dict):
            raise DevDBError("plan must be an object")
        source = payload.get("source") if isinstance(payload.get("source"), str) else None
        model = payload.get("model") if isinstance(payload.get("model"), str) else None
        base_version = optional_version(payload)
        with open_from_request(request) as db:
            return generate_plan(
                db,
                intake_id.strip(),
                base_version=base_version,
                source=source,
                model=model,
            )
    except DevDBError as exc:
        return error_body(exc)


_TASK_IDS = "task_id must be a comma-separated list of task ids"


class _PlainError(Exception):
    """HTTP 400 whose body is one sentence, not a JSON object."""


def _handle_items(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any] | str]:
    try:
        task_ids = _parse_task_ids(request)
        ranged = _query_present(request, "from") or _query_present(request, "to")
        if task_ids is None or ranged:
            start = _query_day(request, "from")
            end = _query_day(request, "to")
            if start > end:
                raise DevDBError("from is after to")
        else:
            start = None
            end = None
        intake_id = _query_first(request, "intake_id")
        with open_from_request(request) as db:
            items = db.list_plan_items(intake_id, start, end, task_ids)
            intake = db.get_intake(intake_id) if intake_id else None
            if intake is None and items:
                intake = db.get_intake(str(items[0].get("intake_id")))
        if intake is not None:
            items = annotate_plan(intake, items)
        if task_ids is not None and start is None:
            return {"task_id": task_ids, "items": items}
        if task_ids is not None:
            return {"task_id": task_ids, "from": start, "to": end, "items": items}
        return {"from": start, "to": end, "items": items}
    except _PlainError as exc:
        return 400, f"{exc}\n"
    except DevDBError as exc:
        return error_body(exc)


def _handle_patch(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        item_id = _item_id(request)
        payload = request_json(request)
        base_version = optional_version(payload)
        fields = {
            key: payload[key]
            for key in ("start", "end", "done", "rank")
            if key in payload
        }
        with open_from_request(request) as db:
            item = db.patch_plan_item(item_id, base_version, fields)
            conflicts = dependency_conflicts(db, item)
            intake = db.get_intake(str(item.get("intake_id")))
        if intake is not None:
            item = annotate_plan(intake, [item])[0]
        return {"item": item, "conflicts": conflicts}
    except DevDBError as exc:
        return error_body(exc)


def _stamp_ranks(intake: dict[str, Any], tasks: list[dict[str, Any]]) -> None:
    """Copy each category and goal rank onto the task the planner reads."""

    category_rank: dict[int, int] = {}
    goal_rank: dict[int, int] = {}
    for category in intake.get("categories") or []:
        if category.get("id") is not None and type(category.get("rank")) is int:
            category_rank[int(category["id"])] = int(category["rank"])
        for task_list in category.get("lists") or []:
            if task_list.get("id") is not None and type(task_list.get("rank")) is int:
                goal_rank[int(task_list["id"])] = int(task_list["rank"])
    for task in tasks:
        category_id = task.get("category_id")
        goal_id = task.get("goal_id")
        if goal_id is None:
            goal_id = task.get("list_id")
        task["category_rank"] = category_rank.get(int(category_id), 0) if category_id is not None else 0
        task["list_rank"] = goal_rank.get(int(goal_id), 0) if goal_id is not None else 0


def _goal_rank(intake: dict[str, Any]) -> list[int]:
    """List ids, best first: category rank, then list rank, then list id."""

    ordered: list[tuple[int, int, int]] = []
    for category in intake.get("categories") or []:
        for task_list in category.get("lists") or []:
            ordered.append(
                (int(category["rank"]), int(task_list["rank"]), int(task_list["id"]))
            )
    ordered.sort()
    return [list_id for _category_rank, _list_rank, list_id in ordered]


def _dependency_conflicts(db: DevDB, item: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    try:
        start = date.fromisoformat(str(item.get("start")))
        end = date.fromisoformat(str(item.get("end")))
    except (TypeError, ValueError):
        return ["start or end is not a calendar day"]
    if end < start:
        reasons.append(f"end {item.get('end')} is before start {item.get('start')}")
    task_id = item.get("task_id")
    if task_id is None:
        return reasons
    try:
        task_id = int(task_id)
    except (TypeError, ValueError):
        return reasons + ["plan item is not linked to a task"]
    task = db.get_task(task_id)
    if isinstance(item.get("depends_on"), list):
        raw_deps = item["depends_on"]
    elif task is None:
        raw_deps = []
    else:
        raw_deps = task.get("depends_on") or []
    for raw_dep in raw_deps:
        try:
            dep_id = int(raw_dep)
        except (TypeError, ValueError):
            reasons.append(f"depends on unknown task {raw_dep}")
            continue
        predecessors = db.plan_items_for_task(dep_id)
        if not predecessors:
            if db.get_task(dep_id) is None:
                reasons.append(f"depends on unknown task {dep_id}")
            else:
                reasons.append(f"depends on task {dep_id} which is not on the plan")
            continue
        try:
            pred_end = max(date.fromisoformat(str(pred["end"])) for pred in predecessors)
        except (TypeError, ValueError):
            reasons.append(f"predecessor {dep_id} has no calendar end")
            continue
        if start <= pred_end:
            reasons.append(
                f"starts {item.get('start')} before predecessor {dep_id} ends {pred_end.isoformat()}"
            )
    intake_id = item.get("intake_id")
    if not isinstance(intake_id, str):
        return reasons
    for successor in db.tasks_depending_on(task_id, intake_id):
        for succ_item in db.plan_items_for_task(int(successor["id"])):
            try:
                succ_start = date.fromisoformat(str(succ_item["start"]))
            except (TypeError, ValueError):
                reasons.append(f"successor {successor['id']} has no calendar start")
                continue
            if succ_start <= end:
                reasons.append(
                    f"successor {successor['id']} starts {succ_item['start']} "
                    f"before this item ends {item.get('end')}"
                )
    return reasons


def _parse_task_ids(request: Any) -> list[int] | None:
    """Comma-separated positive task ids, or None when the query is absent."""

    query = getattr(request, "query", None) or {}
    if "task_id" not in query:
        return None
    values = query.get("task_id")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list) or not values:
        raise _PlainError(_TASK_IDS)
    raw = ",".join(str(item) for item in values)
    found: list[int] = []
    if not raw.strip():
        raise _PlainError(_TASK_IDS)
    for piece in raw.split(","):
        token = piece.strip()
        if not token.isdigit():
            raise _PlainError(_TASK_IDS)
        number = int(token)
        if number < 1:
            raise _PlainError(_TASK_IDS)
        if number not in found:
            found.append(number)
    if not found:
        raise _PlainError(_TASK_IDS)
    return found


def _query_present(request: Any, name: str) -> bool:
    query = getattr(request, "query", None) or {}
    return name in query


def _query_first(request: Any, name: str) -> str | None:
    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str):
        values = [values]
    if not values:
        return None
    text = str(values[0]).strip()
    return text or None


def _query_day(request: Any, name: str) -> str:
    raw = _query_first(request, name)
    if raw is None:
        raise DevDBError(f"{name} is required")
    try:
        date.fromisoformat(raw)
    except ValueError as exc:
        raise DevDBError(f"{name} must be YYYY-MM-DD") from exc
    return raw


def _item_id(request: Any) -> int:
    params = getattr(request, "params", None) or {}
    raw = str(params.get("id", ""))
    if not raw.isdigit():
        raise NotFoundError("plan item not found")
    return int(raw)


__all__ = [
    "API_PREFIX",
    "ROUTES",
    "dependency_conflicts",
    "generate_plan",
    "register",
]
