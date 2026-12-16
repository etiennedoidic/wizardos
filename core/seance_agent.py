"""Step breakdown and the planning Seance.

Both are proposals. Nothing is written until the person accepts, edits, or
rejects each item. An applied change is an ``llm_action`` with an ``undo``
recipe. ``POST /api/seance/actions/{id}/undo`` runs that recipe.

Text fields are ``{"text", "by"}``. ``by`` is ``llm_written`` for new text,
``llm_formatted`` when the text is a reshape of something the person wrote,
and ``user`` for that original text.

Estimates are integer minutes, rounded to the intake's ``resolution``
(``minute``, ``hour``, ``day``, ``week``, ``month``). A request may set
``resolution`` for that call. The default, when the intake has none, is
``minute``.

``WOS_AI=off``, a missing key, or any model failure uses the built-in
split or placement. The handler still returns 200. The key follows
:mod:`core.seance_llm`.

Step breakdown
--------------
``POST /api/seance/steps``

::

    {"intake_id": "year-2026", "task_id": 1, "title": "Grow basil", "detail": ""}

``task_id`` loads a stored task. ``title`` is used when there is no id, and
the parent task is created when the proposal is applied. Rejected step
titles for that task are sent to the model as exclusions and dropped from
the reply.

::

    {
      "proposal_id": "prop-1",
      "kind": "steps",
      "intake_id": "year-2026",
      "task_id": 1,
      "task": {"text": "Grow basil", "by": "user"},
      "source": "builtin",
      "notice": "AI is off; this proposal was made by the built-in planner",
      "model": "builtin",
      "resolution": "minute",
      "sprint": {
        "minutes": 60,
        "unit": "minute",
        "count": 60,
        "display": {"text": "60 minutes", "by": "llm_written"},
        "start": "2026-01-01",
        "end": "2026-01-01"
      },
      "steps": [
        {
          "key": "step-1",
          "order": 1,
          "title": {"text": "Grow basil", "by": "user"},
          "minutes": 60,
          "display": {"text": "60 minutes", "by": "llm_written"},
          "status": "proposed"
        }
      ],
      "excluded": []
    }

``POST /api/seance/steps/review``

::

    {
      "proposal_id": "prop-1",
      "decisions": [
        {"key": "step-1", "action": "accept"},
        {"key": "step-2", "action": "edit", "title": "Sow seeds", "minutes": 30},
        {"key": "step-3", "action": "reject"}
      ]
    }

``action`` is ``accept``, ``edit``, or ``reject``. A step with no decision
stays proposed and is not stored. Rejected titles are kept and are not
proposed again for that task.

Planning Seance
---------------
``POST /api/seance/fit`` fits a note or a list of tasks into the intake's
weekdays, ``hours_per_week``, ``blocked_dates``, and budget. Dates are
chosen here so a blocked day stays empty even when a model suggests one.
The model may still supply minutes, cost, and the reason text.

::

    {
      "intake_id": "year-2026",
      "note_id": "dump-1",
      "text": "Summer bucket list\\n- swim",
      "tasks": [{"title": "Swim", "minutes": 120, "cost": 0}]
    }

The response is a proposal of the same review shape. ``fits`` is false when
the item is over the remaining budget or could not be placed. Accepting it
still writes the plan item; the person is choosing to override.

``POST /api/seance/fit/review`` uses the same decision objects as steps.
Applied rows are tasks plus plan items (``start``, ``end``, ``hours``).

Undo
----
``POST /api/seance/actions/{id}/undo`` with an empty object. A second undo
is HTTP 409. The stored ``llm_action`` keeps ``undo.delete_task_ids``,
``undo.restore_tasks``, ``undo.delete_plan_item_ids``,
``undo.restore_plan_items``, ``undo.restore_note``, and
``undo.remove_rejections``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from core.agent_store import (
    BY_FORMATTED,
    BY_USER,
    BY_WRITTEN,
    DEFAULT_RESOLUTION,
    RESOLUTIONS,
    UNIT_MINUTES,
    PlanStore,
    express,
    field_by,
    field_text,
    round_minutes,
    store_from_request,
    text_field,
)
from core.seance_llm import (
    AgentError,
    ai_off,
    bind_secret,
    fail,
    model_name,
    optional_key,
    parse_json_object,
    reset_secret,
    scrub,
    scrub_data,
    try_complete,
    unexpected,
)

API_STEPS = "/api/seance/steps"
API_FIT = "/api/seance/fit"
API_UNDO = "/api/seance/actions/{id}/undo"

AI_OFF_NOTICE = "AI is off; this proposal was made by the built-in planner"
AI_FAILED_NOTICE = "The AI call failed; this proposal was made by the built-in planner"
# Used only when a stored start is missing and the clock cannot be read.
DEFAULT_START = "2026-01-01"

STEPS_SYSTEM = (
    "You break one WizardOS task into ordered steps. "
    "Reply with one JSON object and no other text. "
    '{"steps":[{"title":"...","minutes":30}],"sprint_minutes":60} '
    "minutes is an integer. Do not propose any excluded step. "
    "Keep the person's wording when it is already a step."
)

FIT_SYSTEM = (
    "You fit WizardOS tasks into a schedule and a budget. "
    "Reply with one JSON object and no other text. "
    '{"items":[{"title":"...","minutes":60,"cost":0,"reason":"..."}]} '
    "minutes and cost are integers. cost is minor currency units. "
    "Do not include an excluded title. Keep the person's wording when you can."
)

ROUTES = (
    ("POST", API_STEPS, "steps"),
    ("POST", API_STEPS + "/review", "steps_review"),
    ("POST", API_FIT, "fit"),
    ("POST", API_FIT + "/review", "fit_review"),
    ("POST", API_UNDO, "undo"),
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_THEN = re.compile(r"\s+then\s+", re.IGNORECASE)


def register(router: Any) -> None:
    """Mount step breakdown, the planning Seance, and undo."""

    handlers = {
        "steps": _handle_steps,
        "steps_review": _handle_steps_review,
        "fit": _handle_fit,
        "fit_review": _handle_fit_review,
        "undo": _handle_undo,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def propose_steps(store: PlanStore, body: Mapping[str, Any], secret: str) -> dict[str, Any]:
    intake_id = _require_id(body, "intake_id")
    store.ensure_intake(intake_id)
    resolution = _resolution(store, intake_id, body)
    parent = _parent_task(store, intake_id, body)
    task_key = _task_key(parent)
    banned = store.rejections(intake_id, task_key)
    user_text = _user_blob(parent)
    steps, source, model, notice = _draft_steps(secret, parent, user_text, banned, resolution)
    schedule = store.schedule(intake_id)
    sprint = _sprint(steps, schedule, resolution)
    proposal_id = store.allocate("proposal", "prop")
    proposal = {
        "proposal_id": proposal_id,
        "kind": "steps",
        "intake_id": intake_id,
        "task_id": parent.get("id"),
        "task_key": task_key,
        "task": text_field(str(parent["title"]), BY_USER if parent.get("by", BY_USER) == BY_USER else str(parent.get("by"))),
        "source": source,
        "notice": notice,
        "model": scrub(model, (secret,)),
        "resolution": resolution,
        "sprint": sprint,
        "steps": steps,
        "excluded": list(banned),
        "status": "proposed",
    }
    store.save_proposal(proposal)
    return proposal


def review_steps(store: PlanStore, body: Mapping[str, Any]) -> dict[str, Any]:
    proposal = _open_proposal(store, body, "steps")
    intake_id = str(proposal["intake_id"])
    resolution = str(proposal["resolution"])
    accepted, rejected, skipped = _decide(proposal["steps"], body.get("decisions"), resolution)
    task_key = str(proposal["task_key"])
    parent_id = proposal.get("task_id")
    before_steps = store.child_steps(intake_id, int(parent_id)) if type(parent_id) is int else []
    before_parent = store.get_task(intake_id, int(parent_id)) if type(parent_id) is int else None
    if type(parent_id) is not int:
        created_parent = store.add_task(
            intake_id,
            {
                "title": field_text(proposal["task"]),
                "by": field_by(proposal["task"], BY_USER),
                "type": "work",
                "est_source": "user",
            },
        )
        parent_id = int(created_parent["id"])
        before_parent = None
    else:
        created_parent = None
    created: list[dict[str, Any]] = []
    for step in accepted:
        created.append(
            store.add_task(
                intake_id,
                {
                    "title": field_text(step["title"]),
                    "by": field_by(step["title"]),
                    "type": "work",
                    "parent_id": parent_id,
                    "est_minutes": step["minutes"],
                    "minutes": step["minutes"],
                    "est_source": "agent:seance" if proposal["source"] == "ai" else "builtin",
                    "source_note": proposal.get("note_id"),
                },
            )
        )
    total = sum(int(step["minutes"]) for step in accepted)
    sprint_days = None
    if total > 0:
        sprint_days = max(1, round_minutes(total, "day") // UNIT_MINUTES["day"])
    parent_after = store.patch_task(
        intake_id,
        int(parent_id),
        est_minutes=total,
        minutes=total,
        sprint_days=sprint_days,
        est_source="agent:seance" if proposal["source"] == "ai" else "builtin",
    )
    rejected_titles = [field_text(step.get("title")) for step in rejected if field_text(step.get("title"))]
    task_keys = [task_key]
    if type(parent_id) is int:
        task_id_key = f"task:{int(parent_id)}"
        if task_id_key not in task_keys:
            task_keys.append(task_id_key)
    if rejected_titles:
        for key in task_keys:
            store.add_rejections(intake_id, key, rejected_titles)
    undo = {
        "delete_task_ids": [int(task["id"]) for task in created],
        "restore_tasks": [],
        "remove_rejections": rejected_titles,
        "task_key": task_key,
        "task_keys": task_keys,
    }
    if created_parent is not None:
        undo["delete_task_ids"].append(int(created_parent["id"]))
    elif before_parent is not None:
        undo["restore_tasks"].append(before_parent)
    undo["restore_tasks"].extend(before_steps)
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "apply_steps",
            "intake_id": intake_id,
            "proposal_id": proposal["proposal_id"],
            "source": proposal["source"],
            "task_id": parent_id,
            "before": {"parent": before_parent, "steps": before_steps},
            "after": {"parent": parent_after, "steps": created},
            "undo": undo,
        }
    )
    store.mark_proposal(str(proposal["proposal_id"]), "applied")
    return {
        "proposal_id": proposal["proposal_id"],
        "status": "applied",
        "action_id": action["id"],
        "task_id": parent_id,
        "steps": [
            {
                "id": task["id"],
                "title": text_field(str(task["title"]), str(task["by"])),
                "minutes": task["minutes"],
                "display": express(int(task["minutes"] or 0), resolution)["display"],
            }
            for task in created
        ],
        "rejected": [text_field(title, BY_USER) for title in rejected_titles],
        "skipped": [step["key"] for step in skipped],
        "sprint": _sprint(
            [{"minutes": total}],
            store.schedule(intake_id),
            resolution,
        ),
    }


def propose_fit(store: PlanStore, body: Mapping[str, Any], secret: str) -> dict[str, Any]:
    intake_id = _require_id(body, "intake_id")
    store.ensure_intake(intake_id)
    resolution = _resolution(store, intake_id, body)
    note_id = body.get("note_id") if isinstance(body.get("note_id"), str) else None
    source_text = _fit_source_text(store, body, note_id)
    tasks = _fit_tasks(body, source_text)
    task_key = "fit:" + (note_id or _task_key({"title": source_text[:80]}))
    banned = store.rejections(intake_id, task_key)
    schedule = store.schedule(intake_id)
    drafted, source, model, notice = _draft_fit(secret, tasks, source_text, banned, schedule, resolution)
    placed = place_tasks(drafted, schedule=schedule, resolution=resolution)
    proposal_id = store.allocate("proposal", "prop")
    budget = schedule["budget"]
    spent = sum(int(item.get("cost") or 0) for item in placed["items"] if item.get("fits"))
    remaining = None if budget.get("amount") is None else int(budget["amount"]) - spent
    proposal = {
        "proposal_id": proposal_id,
        "kind": "fit",
        "intake_id": intake_id,
        "note_id": note_id,
        "task_key": task_key,
        "source": source,
        "notice": notice,
        "model": scrub(model, (secret,)),
        "resolution": resolution,
        "schedule": {
            "start": placed["start"],
            "hours_per_week": schedule["hours_per_week"],
            "blocked_dates": list(schedule["blocked_dates"]),
        },
        "budget": {
            "amount": budget.get("amount"),
            "currency": budget.get("currency") or "USD",
            "remaining": remaining,
        },
        "items": placed["items"],
        "unscheduled": placed["unscheduled"],
        "over_budget": placed["over_budget"],
        "excluded": list(banned),
        "status": "proposed",
    }
    store.save_proposal(proposal)
    return proposal


def review_fit(store: PlanStore, body: Mapping[str, Any]) -> dict[str, Any]:
    proposal = _open_proposal(store, body, "fit")
    intake_id = str(proposal["intake_id"])
    resolution = str(proposal["resolution"])
    accepted, rejected, skipped = _decide(proposal["items"], body.get("decisions"), resolution, allow_when=True)
    task_key = str(proposal["task_key"])
    created_tasks: list[dict[str, Any]] = []
    created_items: list[dict[str, Any]] = []
    for item in accepted:
        task = store.add_task(
            intake_id,
            {
                "title": field_text(item["title"]),
                "by": field_by(item["title"]),
                "type": "work",
                "est_minutes": item["minutes"],
                "minutes": item["minutes"],
                "cost": int(item.get("cost") or 0),
                "est_source": "agent:seance" if proposal["source"] == "ai" else "builtin",
                "source_note": proposal.get("note_id"),
                "goal_id": item.get("goal_id"),
            },
        )
        created_tasks.append(task)
        if not item.get("start") or not item.get("end"):
            anchor = str(proposal.get("schedule", {}).get("start") or date.today().isoformat())
            item["start"] = anchor
            item["end"] = anchor
        hours = int(item["minutes"]) / 60
        created_items.append(
            store.add_plan_items(
                intake_id,
                [
                    {
                        "task_id": task["id"],
                        "title": task["title"],
                        "by": task["by"],
                        "type": "work",
                        "start": item["start"],
                        "end": item["end"],
                        "hours": hours,
                        "cost": int(item.get("cost") or 0),
                        "source_note": proposal.get("note_id"),
                        "notes": field_text(item.get("reason")),
                    }
                ],
            )[0]
        )
    rejected_titles = [field_text(item["title"]) for item in rejected]
    if rejected_titles:
        store.add_rejections(intake_id, task_key, rejected_titles)
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "apply_fit",
            "intake_id": intake_id,
            "proposal_id": proposal["proposal_id"],
            "source": proposal["source"],
            "before": {"tasks": [], "plan_items": []},
            "after": {"tasks": created_tasks, "plan_items": created_items},
            "undo": {
                "delete_task_ids": [int(task["id"]) for task in created_tasks],
                "delete_plan_item_ids": [int(item["id"]) for item in created_items],
                "restore_tasks": [],
                "restore_plan_items": [],
                "remove_rejections": rejected_titles,
                "task_key": task_key,
            },
        }
    )
    store.mark_proposal(str(proposal["proposal_id"]), "applied")
    return {
        "proposal_id": proposal["proposal_id"],
        "status": "applied",
        "action_id": action["id"],
        "items": [
            {
                "task_id": task["id"],
                "plan_item_id": item["id"],
                "title": text_field(str(task["title"]), str(task["by"])),
                "start": item["start"],
                "end": item["end"],
                "minutes": task["minutes"],
                "display": express(int(task["minutes"] or 0), resolution)["display"],
            }
            for task, item in zip(created_tasks, created_items)
        ],
        "rejected": [text_field(title, BY_USER) for title in rejected_titles],
        "skipped": [item["key"] for item in skipped],
    }


def undo_action(store: PlanStore, action_id: str) -> dict[str, Any]:
    action = store.get_action(action_id)
    if action is None:
        raise AgentError(f"action {action_id} was not found", http_status=404, code="not_found")
    if action.get("undone"):
        raise AgentError(
            f"action {action_id} is already undone",
            http_status=409,
            code="conflict",
        )
    recipe = action.get("undo") if isinstance(action.get("undo"), dict) else {}
    intake_id = str(action.get("intake_id") or "")
    if not intake_id:
        raise AgentError("action has no intake_id", http_status=500, code="internal_error")
    note = recipe.get("restore_note")
    if isinstance(note, dict) and isinstance(note.get("id"), str):
        store.set_note_text(
            intake_id,
            note["id"],
            str(note.get("text") or ""),
            version=int(note.get("version") or 1),
        )
    delete_items = [int(item) for item in recipe.get("delete_plan_item_ids") or []]
    if delete_items:
        store.delete_plan_items(intake_id, delete_items)
    delete_tasks = [int(item) for item in recipe.get("delete_task_ids") or []]
    if delete_tasks:
        store.delete_tasks(intake_id, delete_tasks)
    restore_tasks = [item for item in recipe.get("restore_tasks") or [] if isinstance(item, dict)]
    if restore_tasks:
        store.upsert_tasks(intake_id, restore_tasks)
    restore_items = [item for item in recipe.get("restore_plan_items") or [] if isinstance(item, dict)]
    if restore_items:
        store.add_plan_items(intake_id, restore_items)
    titles = [str(item) for item in recipe.get("remove_rejections") or []]
    task_keys = [str(item) for item in recipe.get("task_keys") or [] if isinstance(item, str)]
    if isinstance(recipe.get("task_key"), str) and recipe["task_key"] not in task_keys:
        task_keys.append(recipe["task_key"])
    if titles:
        for task_key in task_keys:
            store.remove_rejections(intake_id, task_key, titles)
    goal_id = recipe.get("goal_id")
    linked = [int(item) for item in recipe.get("unlink_task_ids") or []]
    if linked:
        for task_id in linked:
            store.patch_task(intake_id, task_id, goal_id=goal_id, list_id=goal_id)
    store.mark_action_undone(action_id)
    return {
        "action_id": action_id,
        "status": "undone",
        "intake_id": intake_id,
        "name": action.get("name"),
    }


def place_tasks(
    tasks: list[dict[str, Any]],
    *,
    schedule: Mapping[str, Any],
    resolution: str,
) -> dict[str, Any]:
    """Lay tasks onto open weekdays. Pure: no clock and no store.

    An open day is Monday–Friday and not in ``blocked_dates``. Daily room
    is ``hours_per_week / 5`` hours, and at least one hour. A task that is
    longer than a day continues on the next open day. Weekend skipping is
    an assumption; Peon #3's planner uses working days the same way for
    planning spans.
    """

    start = _plan_start(schedule.get("start"))
    blocked = {item for item in schedule.get("blocked_dates") or [] if isinstance(item, str)}
    hours = schedule.get("hours_per_week")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
        hours = 20
    daily = max(60, int(round(float(hours) / 5 * 60)))
    budget = schedule.get("budget") if isinstance(schedule.get("budget"), Mapping) else {}
    remaining = budget.get("amount")
    if type(remaining) is not int:
        remaining = None
    cursor = start
    used = 0
    items: list[dict[str, Any]] = []
    unscheduled: list[str] = []
    over_budget: list[str] = []
    for index, task in enumerate(tasks, start=1):
        minutes = int(task["minutes"])
        cost = int(task.get("cost") or 0)
        key = task.get("key") or f"item-{index}"
        title = task["title"]
        reason = task.get("reason")
        if minutes <= 0:
            items.append(_unplaced(key, title, minutes, cost, resolution, "No time estimate.", False))
            unscheduled.append(key)
            continue
        if remaining is not None and cost > remaining:
            items.append(
                _unplaced(
                    key,
                    title,
                    minutes,
                    cost,
                    resolution,
                    "Over the remaining budget.",
                    False,
                    reason,
                )
            )
            over_budget.append(key)
            continue
        cursor, used, began, ended, placed = _consume(cursor, used, minutes, daily, blocked)
        if not placed or began is None or ended is None:
            items.append(_unplaced(key, title, minutes, cost, resolution, "No open day in the horizon.", False))
            unscheduled.append(key)
            continue
        if remaining is not None:
            remaining -= cost
        if began == ended:
            text = "Placed on the first open day."
        else:
            text = "Placed across the first open days."
        reason_field = reason if isinstance(reason, dict) else text_field(text, BY_WRITTEN)
        items.append(
            {
                "key": key,
                "order": index,
                "title": title,
                "source_title": task.get("source_title"),
                "minutes": minutes,
                "display": express(minutes, resolution)["display"],
                "cost": cost,
                "start": began.isoformat(),
                "end": ended.isoformat(),
                "fits": True,
                "status": "proposed",
                "reason": reason_field,
            }
        )
    return {
        "start": start.isoformat(),
        "items": items,
        "unscheduled": unscheduled,
        "over_budget": over_budget,
    }


def _consume(
    cursor: date,
    used: int,
    minutes: int,
    daily: int,
    blocked: set[str],
) -> tuple[date, int, date | None, date | None, bool]:
    left = minutes
    began: date | None = None
    ended: date | None = None
    guard = 0
    while left > 0 and guard < 800:
        guard += 1
        if not _is_open(cursor, blocked):
            cursor += timedelta(days=1)
            used = 0
            continue
        room = daily - used
        if room <= 0:
            cursor += timedelta(days=1)
            used = 0
            continue
        take = min(room, left)
        if began is None:
            began = cursor
        used += take
        left -= take
        ended = cursor
        if left > 0:
            cursor += timedelta(days=1)
            used = 0
    return cursor, used, began, ended, left == 0


def _is_open(day: date, blocked: set[str]) -> bool:
    return day.weekday() < 5 and day.isoformat() not in blocked


def _unplaced(
    key: str,
    title: dict[str, str],
    minutes: int,
    cost: int,
    resolution: str,
    reason: str,
    fits: bool,
    given: object = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "title": title,
        "minutes": minutes,
        "display": express(minutes, resolution)["display"],
        "cost": cost,
        "start": None,
        "end": None,
        "fits": fits,
        "status": "proposed",
        "reason": given if isinstance(given, dict) else text_field(reason, BY_WRITTEN),
    }


def _draft_steps(
    secret: str,
    parent: Mapping[str, Any],
    user_text: str,
    banned: list[str],
    resolution: str,
) -> tuple[list[dict[str, Any]], str, str, str]:
    if not ai_off() and secret:
        prompt = _steps_prompt(parent, user_text, banned, resolution)
        text = try_complete(secret, STEPS_SYSTEM, prompt)
        parsed = _parse_step_reply(text or "", user_text, banned, resolution)
        if parsed:
            return parsed, "ai", model_name(), ""
        return _heuristic_steps(user_text, banned, resolution), "builtin", "builtin", AI_FAILED_NOTICE
    return _heuristic_steps(user_text, banned, resolution), "builtin", "builtin", AI_OFF_NOTICE


def _draft_fit(
    secret: str,
    tasks: list[dict[str, Any]],
    user_text: str,
    banned: list[str],
    schedule: Mapping[str, Any],
    resolution: str,
) -> tuple[list[dict[str, Any]], str, str, str]:
    if not ai_off() and secret:
        prompt = _fit_prompt(tasks, user_text, banned, schedule, resolution)
        text = try_complete(secret, FIT_SYSTEM, prompt)
        parsed = _parse_fit_reply(text or "", tasks, user_text, banned, resolution)
        if parsed:
            return parsed, "ai", model_name(), ""
        return _heuristic_fit(tasks, banned, resolution), "builtin", "builtin", AI_FAILED_NOTICE
    return _heuristic_fit(tasks, banned, resolution), "builtin", "builtin", AI_OFF_NOTICE


def _heuristic_steps(user_text: str, banned: list[str], resolution: str) -> list[dict[str, Any]]:
    parts = _split_parts(user_text)
    steps = []
    for part in parts:
        if _excluded(part, banned):
            continue
        title, source = _stamp(part, user_text)
        minutes = round_minutes(_guess_minutes(part), resolution)
        steps.append(_step(len(steps) + 1, title, source, minutes, resolution))
    return steps


def _heuristic_fit(
    tasks: list[dict[str, Any]],
    banned: list[str],
    resolution: str,
) -> list[dict[str, Any]]:
    kept = []
    for task in tasks:
        title = field_text(task["title"])
        if _excluded(title, banned):
            continue
        minutes = task.get("minutes")
        if type(minutes) is not int or minutes < 0:
            minutes = round_minutes(_guess_minutes(title), resolution)
        else:
            minutes = round_minutes(minutes, resolution)
        copied = dict(task)
        copied["minutes"] = minutes
        copied["key"] = task.get("key") or f"item-{len(kept) + 1}"
        kept.append(copied)
    return kept


def _parse_step_reply(
    text: str,
    user_text: str,
    banned: list[str],
    resolution: str,
) -> list[dict[str, Any]] | None:
    payload = parse_json_object(text) if text else None
    if payload is None or not isinstance(payload.get("steps"), list):
        return None
    steps = []
    for raw in payload["steps"]:
        if not isinstance(raw, Mapping):
            continue
        title_text = field_text(raw.get("title"))
        if not title_text or _excluded(title_text, banned):
            continue
        title, source = _stamp(title_text, user_text)
        minutes = raw.get("minutes")
        if type(minutes) is not int or minutes < 0:
            minutes = _guess_minutes(title_text)
        minutes = round_minutes(minutes, resolution)
        steps.append(_step(len(steps) + 1, title, source, minutes, resolution))
    return steps


def _parse_fit_reply(
    text: str,
    tasks: list[dict[str, Any]],
    user_text: str,
    banned: list[str],
    resolution: str,
) -> list[dict[str, Any]] | None:
    payload = parse_json_object(text) if text else None
    if payload is None or not isinstance(payload.get("items"), list):
        return None
    incoming = [item for item in payload["items"] if isinstance(item, Mapping)]
    drafted = []
    for index, task in enumerate(tasks):
        original = field_text(task["title"])
        if _excluded(original, banned):
            continue
        raw = incoming[index] if index < len(incoming) else {}
        title_text = field_text(raw.get("title")) or original
        if _excluded(title_text, banned):
            continue
        title, source = _stamp(title_text, user_text or original)
        minutes = raw.get("minutes", task.get("minutes"))
        if type(minutes) is not int or minutes < 0:
            minutes = _guess_minutes(title_text)
        cost = raw.get("cost", task.get("cost"))
        if type(cost) is not int or cost < 0:
            cost = 0
        reason_text = raw.get("reason") if isinstance(raw.get("reason"), str) else ""
        drafted.append(
            {
                "key": f"item-{len(drafted) + 1}",
                "title": title,
                "source_title": source,
                "minutes": round_minutes(minutes, resolution),
                "cost": cost,
                "reason": text_field(reason_text.strip(), BY_WRITTEN) if reason_text.strip() else None,
            }
        )
    return drafted or None


def _step(
    order: int,
    title: dict[str, str],
    source: dict[str, str] | None,
    minutes: int,
    resolution: str,
) -> dict[str, Any]:
    row = {
        "key": f"step-{order}",
        "order": order,
        "title": title,
        "minutes": minutes,
        "display": express(minutes, resolution)["display"],
        "status": "proposed",
    }
    if source is not None:
        row["source_title"] = source
    return row


def _stamp(fragment: str, user_text: str) -> tuple[dict[str, str], dict[str, str] | None]:
    cleaned = fragment.strip()
    if cleaned and cleaned in user_text:
        return text_field(cleaned, BY_USER), None
    for line in _split_parts(user_text):
        if _norm(line) == _norm(cleaned) and line.strip() != cleaned:
            return text_field(cleaned, BY_FORMATTED), text_field(line.strip(), BY_USER)
    return text_field(cleaned, BY_WRITTEN), None


def _split_parts(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        cleaned = _BULLET.sub("", raw.strip()).strip()
        if cleaned:
            lines.append(cleaned)
    if len(lines) > 1:
        return lines
    blob = lines[0] if lines else text.strip()
    if not blob:
        return []
    if ";" in blob:
        parts = [part.strip() for part in blob.split(";") if part.strip()]
        if len(parts) > 1:
            return parts
    parts = [part.strip() for part in _THEN.split(blob) if part.strip()]
    if len(parts) > 1:
        return parts
    return [blob]


def _guess_minutes(title: str) -> int:
    words = max(1, len(title.split()))
    return min(UNIT_MINUTES["day"], max(30, words * 15))


def _excluded(title: str, banned: list[str]) -> bool:
    norm = _norm(title)
    if not norm:
        return True
    return norm in {_norm(item) for item in banned}


def _norm(text: str) -> str:
    chars = [char if char.isalnum() or char.isspace() else " " for char in text.casefold()]
    return " ".join("".join(chars).split())


def _sprint(
    steps: list[Mapping[str, Any]],
    schedule: Mapping[str, Any],
    resolution: str,
) -> dict[str, Any]:
    total = sum(int(step.get("minutes") or 0) for step in steps)
    shown = express(total, resolution)
    start = _plan_start(schedule.get("start"))
    end = _span_end(start, shown["minutes"], schedule)
    shown["start"] = start.isoformat()
    shown["end"] = end.isoformat()
    return shown


def _span_end(start: date, minutes: int, schedule: Mapping[str, Any]) -> date:
    if minutes <= 0:
        return start
    blocked = {item for item in schedule.get("blocked_dates") or [] if isinstance(item, str)}
    hours = schedule.get("hours_per_week")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
        hours = 20
    daily = max(60, int(round(float(hours) / 5 * 60)))
    left = minutes
    day = start
    last = start
    guard = 0
    while left > 0 and guard < 800:
        guard += 1
        if _is_open(day, blocked):
            take = min(daily, left)
            left -= take
            last = day
        day += timedelta(days=1)
    return last


def _plan_start(value: object) -> date:
    """Intake ``start`` when it is a date. Otherwise the calendar day of this call.

    A missing start is not a stored schedule, so the fit lands on today.
    The same start, hours, blocked dates, and tasks still produce the same
    dates. ``DEFAULT_START`` is only the fallback if the clock cannot be read.
    """

    if isinstance(value, str) and len(value) >= 10:
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    try:
        return date.today()
    except Exception:
        return date.fromisoformat(DEFAULT_START)


def _steps_prompt(
    parent: Mapping[str, Any],
    user_text: str,
    banned: list[str],
    resolution: str,
) -> str:
    lines = [
        f"Task: {parent.get('title')}",
        f"Detail: {user_text}",
        f"Resolution: {resolution} ({UNIT_MINUTES[resolution]} minutes).",
        "Excluded steps, already rejected. Do not propose them:",
    ]
    if banned:
        lines.extend(f"- {title}" for title in banned)
    else:
        lines.append("- (none)")
    return "\n".join(lines)


def _fit_prompt(
    tasks: list[Mapping[str, Any]],
    user_text: str,
    banned: list[str],
    schedule: Mapping[str, Any],
    resolution: str,
) -> str:
    lines = [
        "Note:",
        user_text,
        f"Resolution: {resolution}.",
        f"Hours per week: {schedule.get('hours_per_week')}.",
        f"Blocked dates: {', '.join(schedule.get('blocked_dates') or []) or '(none)'}.",
        f"Budget minor units: {schedule.get('budget', {}).get('amount')}.",
        "Tasks:",
    ]
    for task in tasks:
        lines.append(f"- {field_text(task['title'])} minutes={task.get('minutes')} cost={task.get('cost')}")
    lines.append("Excluded titles:")
    if banned:
        lines.extend(f"- {title}" for title in banned)
    else:
        lines.append("- (none)")
    return "\n".join(lines)


def _parent_task(store: PlanStore, intake_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
    task_id = body.get("task_id")
    if task_id is not None:
        if type(task_id) is not int or task_id < 1:
            raise AgentError("task_id must be a positive integer", http_status=400, code="bad_request")
        found = store.get_task(intake_id, task_id)
        if found is None:
            raise AgentError(f"task {task_id} was not found", http_status=404, code="not_found")
        return found
    title = field_text(body.get("title")) or field_text(body.get("task"))
    if not title:
        raise AgentError("title or task_id is required", http_status=400, code="bad_request")
    detail = body.get("detail") if isinstance(body.get("detail"), str) else ""
    return {"id": None, "title": title, "by": BY_USER, "detail": detail}


def _user_blob(parent: Mapping[str, Any]) -> str:
    detail = parent.get("detail") if isinstance(parent.get("detail"), str) else ""
    notes = parent.get("notes") if isinstance(parent.get("notes"), str) else ""
    title = str(parent.get("title") or "")
    parts = [part for part in (title, detail, notes) if part.strip()]
    return "\n".join(parts)


def _task_key(parent: Mapping[str, Any]) -> str:
    if type(parent.get("id")) is int:
        return f"task:{parent['id']}"
    return "title:" + _norm(str(parent.get("title") or ""))


def _fit_source_text(store: PlanStore, body: Mapping[str, Any], note_id: str | None) -> str:
    if isinstance(body.get("text"), str) and body["text"].strip():
        return body["text"]
    if note_id:
        note = store.get_note(note_id)
        if note is None:
            raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
        return str(note.get("text") or "")
    if isinstance(body.get("tasks"), list) and body["tasks"]:
        return "\n".join(field_text(item.get("title") if isinstance(item, Mapping) else item) for item in body["tasks"])
    raise AgentError("text, note_id, or tasks is required", http_status=400, code="bad_request")


def _fit_tasks(body: Mapping[str, Any], source_text: str) -> list[dict[str, Any]]:
    raw = body.get("tasks")
    rows: list[dict[str, Any]] = []
    if isinstance(raw, list) and raw:
        for item in raw:
            if isinstance(item, str):
                title = item.strip()
                minutes = None
                cost = 0
            elif isinstance(item, Mapping):
                title = field_text(item.get("title")) or field_text(item.get("name")) or field_text(item.get("text"))
                minutes = item.get("minutes")
                cost = item.get("cost") if type(item.get("cost")) is int else 0
            else:
                raise AgentError("task must be an object or a string", http_status=400, code="bad_request")
            if not title:
                continue
            if source_text and (title in source_text or _norm(title) == _norm(source_text)):
                stamped, source = _stamp(title, source_text)
            else:
                stamped, source = text_field(title, BY_USER), None
            rows.append(
                {
                    "title": stamped,
                    "source_title": source,
                    "minutes": minutes if type(minutes) is int else None,
                    "cost": cost if type(cost) is int and cost >= 0 else 0,
                }
            )
    else:
        for part in _split_parts(source_text):
            # A one-line note is the whole task. A heading plus bullets drops
            # the heading when later lines exist; _split_parts already returns lines.
            stamped, source = _stamp(part, source_text)
            rows.append({"title": stamped, "source_title": source, "minutes": None, "cost": 0})
        if len(rows) > 1:
            head = _norm(field_text(rows[0]["title"]))
            if any(token in head for token in ("list", "todo", "ideas", "calendar", "birthday")):
                rows = rows[1:]
    if not rows:
        raise AgentError("nothing to fit", http_status=400, code="bad_request")
    for index, row in enumerate(rows, start=1):
        row["key"] = f"item-{index}"
    return rows


def _resolution(store: PlanStore, intake_id: str, body: Mapping[str, Any]) -> str:
    requested = body.get("resolution")
    if isinstance(requested, str) and requested in RESOLUTIONS:
        store.ensure_intake(intake_id, resolution=requested)
        return requested
    found = store.resolution(intake_id)
    return found if found in RESOLUTIONS else DEFAULT_RESOLUTION


def _open_proposal(store: PlanStore, body: Mapping[str, Any], kind: str) -> dict[str, Any]:
    proposal_id = body.get("proposal_id")
    if not isinstance(proposal_id, str) or not proposal_id.strip():
        raise AgentError("proposal_id is required", http_status=400, code="bad_request")
    proposal = store.get_proposal(proposal_id.strip())
    if proposal is None:
        raise AgentError(f"proposal {proposal_id} was not found", http_status=404, code="not_found")
    if proposal.get("kind") != kind:
        raise AgentError(f"proposal {proposal_id} is not a {kind} proposal", http_status=400, code="bad_request")
    if proposal.get("status") != "proposed":
        raise AgentError(
            f"proposal {proposal_id} is already {proposal.get('status')}",
            http_status=409,
            code="conflict",
        )
    return proposal


def _decide(
    items: list[Any],
    decisions: object,
    resolution: str,
    *,
    allow_when: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if isinstance(decisions, (str, bytes)) or not isinstance(decisions, list):
        raise AgentError("decisions must be a list", http_status=400, code="bad_request")
    by_key = {}
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            by_key[item["key"]] = item
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, decision in enumerate(decisions):
        if not isinstance(decision, Mapping):
            raise AgentError(f"decisions[{index}] must be an object", http_status=400, code="bad_request")
        key = decision.get("key")
        if not isinstance(key, str) or key not in by_key:
            raise AgentError(f"decisions[{index}] has an unknown key", http_status=400, code="bad_request")
        if key in seen:
            raise AgentError(f"decisions[{index}] repeats {key}", http_status=400, code="bad_request")
        seen.add(key)
        action = decision.get("action")
        current = dict(by_key[key])
        if action == "reject":
            rejected.append(current)
            continue
        if action not in ("accept", "edit"):
            raise AgentError(
                f"decisions[{index}].action must be accept, edit, or reject",
                http_status=400,
                code="bad_request",
            )
        if action == "edit":
            current = _apply_edit(current, decision, resolution, allow_when=allow_when)
        accepted.append(current)
    skipped = [item for item in items if isinstance(item, dict) and item.get("key") not in seen]
    return accepted, rejected, skipped


def _apply_edit(item: dict[str, Any], decision: Mapping[str, Any], resolution: str, *, allow_when: bool) -> dict[str, Any]:
    edited = dict(item)
    if "title" in decision:
        title = decision.get("title")
        text = field_text(title) if not isinstance(title, str) else title.strip()
        if not text:
            raise AgentError("edited title is empty", http_status=400, code="bad_request")
        if text != field_text(item.get("title")):
            edited["source_title"] = item.get("title")
            edited["title"] = text_field(text, BY_USER)
    if "minutes" in decision:
        minutes = decision.get("minutes")
        if type(minutes) is not int or minutes < 0:
            raise AgentError("minutes must be an integer >= 0", http_status=400, code="bad_request")
        rounded = round_minutes(minutes, resolution)
        edited["minutes"] = rounded
        edited["display"] = express(rounded, resolution)["display"]
    if "cost" in decision:
        cost = decision.get("cost")
        if type(cost) is not int or cost < 0:
            raise AgentError("cost must be an integer >= 0", http_status=400, code="bad_request")
        edited["cost"] = cost
    if allow_when and ("start" in decision or "end" in decision):
        start = _date_field(decision.get("start", item.get("start")), "start")
        end = _date_field(decision.get("end", item.get("end")), "end")
        if start > end:
            raise AgentError("start must be on or before end", http_status=400, code="bad_request")
        edited["start"] = start
        edited["end"] = end
    return edited


def _date_field(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise AgentError(f"{name} must be YYYY-MM-DD", http_status=400, code="bad_request")
    try:
        datetime.strptime(value[:10], "%Y-%m-%d")
    except ValueError:
        raise AgentError(f"{name} must be YYYY-MM-DD", http_status=400, code="bad_request") from None
    return value[:10]


def _require_id(body: Mapping[str, Any], field: str) -> str:
    if field not in body:
        raise AgentError(f"missing {field}", http_status=400, code="bad_request")
    value = body[field]
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise AgentError(
            f"{field} must be 1-60 characters of letters, digits, '.', '_', or '-'"
            " and start with a letter or digit",
            http_status=400,
            code="bad_request",
        )
    return value


def _json_object(request: Any) -> dict[str, Any]:
    try:
        data = request.json()
    except ValueError:
        raise AgentError("Invalid JSON", http_status=400, code="bad_request") from None
    if not isinstance(data, dict):
        raise AgentError("JSON body must be an object", http_status=400, code="bad_request")
    return data


def _guard(request: Any, fn):
    secret = optional_key()
    token = bind_secret(secret)
    try:
        payload = fn(store_from_request(request), _json_object(request), secret)
        return scrub_data(payload, (secret,))
    except AgentError as exc:
        return fail(exc, secret)
    except Exception as exc:
        return unexpected(exc, secret)
    finally:
        reset_secret(token)


def _handle_steps(request: Any):
    return _guard(request, propose_steps)


def _handle_steps_review(request: Any):
    return _guard(request, lambda store, body, _secret: review_steps(store, body))


def _handle_fit(request: Any):
    return _guard(request, propose_fit)


def _handle_fit_review(request: Any):
    return _guard(request, lambda store, body, _secret: review_fit(store, body))


def _handle_undo(request: Any):
    secret = optional_key()
    token = bind_secret(secret)
    try:
        action_id = request.params.get("id")
        if not isinstance(action_id, str) or not action_id.strip():
            raise AgentError("missing action id", http_status=400, code="bad_request")
        payload = undo_action(store_from_request(request), action_id)
        return scrub_data(payload, (secret,))
    except AgentError as exc:
        return fail(exc, secret)
    except Exception as exc:
        return unexpected(exc, secret)
    finally:
        reset_secret(token)


__all__ = [
    "AI_FAILED_NOTICE",
    "AI_OFF_NOTICE",
    "API_FIT",
    "API_STEPS",
    "API_UNDO",
    "ROUTES",
    "place_tasks",
    "propose_fit",
    "propose_steps",
    "register",
    "review_fit",
    "review_steps",
    "undo_action",
]
