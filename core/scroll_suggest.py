"""Suggested actions for a new scroll.

``POST /api/grimoire/inbox`` stores a Dump note and returns
``suggestions``. The suggestion list is built before the response, on a
short wait (:data:`DEFAULT_SUGGEST_WAIT` seconds, or ``WOS_SUGGEST_WAIT``).
A slow or failed model call does not fail the POST: the built-in
heuristics are returned instead. ``WOS_AI=off`` or a missing key skips
the model.

Each suggestion is ``{"kind", "label", "by", "payload"}``. ``kind`` is
``estimate``, ``pin``, ``seance``, ``append_note``, ``link_goal``, or
``calendar``. ``by`` on the suggestion is the provenance of ``label``.
Text inside ``payload`` is ``{"text", "by"}``.

``POST /api/grimoire/inbox/suggestions/apply`` performs the tapped
suggestion. ``seance`` does not write a schedule; it returns the planning
proposal from :func:`core.seance_agent.propose_fit`. The other kinds write
and log an ``llm_action`` that ``POST /api/seance/actions/{id}/undo`` can
reverse.

This route is not on ``peon3/devdb``. That branch's
``core.grimoire_inbox.store_dumps`` returns ``{"notes", "tasks"}`` and
does not suggest. After the branches merge, call :func:`with_suggestions`
from that handler instead of registering this route twice. The file store
in :mod:`core.agent_store` is the stand-in for Peon #3's intake document
until ``core.devdb`` is on the import path.

Heuristics, used when AI is off
-------------------------------
* A "todo" or "this week" list suggests ``estimate`` and ``pin`` to the
  week (or to the day when the text says today and not week).
* A "bucket list" suggests ``seance``.
* "Business ideas" with an existing note that shares that heading suggests
  ``append_note``. A goal whose name looks like money ("$1000 a year")
  suggests ``link_goal``.
* "Add these birthdays to my calendar", with a name and a date on each
  line, suggests ``calendar`` with one commitment per birthday.
"""

from __future__ import annotations

import contextvars
import os
import re
import threading
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from core.agent_store import (
    BY_FORMATTED,
    BY_USER,
    BY_WRITTEN,
    PlanStore,
    express,
    field_by,
    field_text,
    round_minutes,
    store_from_request,
    text_field,
)
from core.seance_agent import propose_fit
from core.seance_llm import (
    LOG,
    AgentError,
    ai_off,
    bind_secret,
    fail,
    parse_json_object,
    reset_secret,
    scrub_data,
    try_complete,
    unexpected,
    optional_key,
)

API_INBOX = "/api/grimoire/inbox"
API_APPLY = "/api/grimoire/inbox/suggestions/apply"
DEFAULT_SUGGEST_WAIT = 1.5
KINDS = ("estimate", "pin", "seance", "append_note", "link_goal", "calendar")

ROUTES = (
    ("POST", API_INBOX, "post"),
    ("POST", API_APPLY, "apply"),
)

SYSTEM = (
    "You suggest actions for one new WizardOS scroll. "
    "Reply with one JSON object and no other text. "
    '{"suggestions":[{"kind":"estimate","label":"...","payload":{}}]} '
    "kind is estimate, pin, seance, append_note, link_goal, or calendar. "
    "estimate payload has tasks, a list of title strings. "
    "pin payload has scope, week or day. "
    "seance asks for a planning Seance that fits the scroll into the budget and schedule. "
    "append_note payload has note_id, an id from the context. "
    "link_goal payload has goal_id, an id from the context. "
    "calendar payload has commitments, a list of {name, date} with date YYYY-MM-DD, one per birthday."
)

_BULLET = re.compile(r"^(?:[-*•]|\d+[.)])\s+")
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)(?:\s+(\d{4}))?\b",
    re.IGNORECASE,
)
_MDY = re.compile(
    r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_STOP = frozenset("a an and as at be by for from in into is it of on or the this that to with".split())


def register(router: Any) -> None:
    """Mount inbox create and suggestion apply."""

    handlers = {"post": _handle_post, "apply": _handle_apply}
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def with_suggestions(
    bundle: Mapping[str, Any],
    text: str,
    context: Mapping[str, Any] | None = None,
    *,
    secret: str = "",
) -> dict[str, Any]:
    """Return ``bundle`` plus ``suggestions``. Never raises."""

    merged = dict(bundle)
    try:
        merged["suggestions"] = suggest(text, context, secret=secret)
    except Exception as exc:
        LOG.error("scroll suggestions failed: %s", exc)
        merged["suggestions"] = []
    return merged


def suggest(
    text: str,
    context: Mapping[str, Any] | None = None,
    *,
    secret: str = "",
) -> list[dict[str, Any]]:
    """Return suggestions for ``text``. AI failure yields heuristics."""

    if not isinstance(text, str):
        text = "" if text is None else str(text)
    ctx = dict(context or {})
    heuristic = heuristic_suggestions(text, ctx)
    if ai_off() or not secret:
        return heuristic
    box: dict[str, Any] = {}

    def work() -> None:
        reply = try_complete(secret, SYSTEM, _prompt(text, ctx))
        parsed = _parse_ai(reply or "", text, ctx)
        if parsed is not None:
            box["value"] = parsed

    copied = contextvars.copy_context()
    thread = threading.Thread(target=lambda: copied.run(work), name="scroll-suggest", daemon=True)
    thread.start()
    thread.join(_wait_seconds())
    value = box.get("value")
    if isinstance(value, list):
        return value
    return heuristic


def heuristic_suggestions(text: str, context: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Keyword and structure suggestions. This does not raise."""

    try:
        return _heuristic(text if isinstance(text, str) else "", dict(context or {}))
    except Exception as exc:
        LOG.error("scroll heuristic failed: %s", exc)
        return []


def create_scrolls(store: PlanStore, body: Mapping[str, Any], secret: str) -> dict[str, Any]:
    """Store Dump items and attach suggestions. Suggestion errors are empty lists."""

    intake_id = _require_intake(body)
    store.ensure_intake(intake_id)
    items = _dump_items(body)
    notes: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    for item in items:
        prior_notes = store.list_notes(intake_id)
        goals = store.list_goals(intake_id)
        note_id = item.get("id") if isinstance(item.get("id"), str) else None
        note = store.add_note(intake_id, str(item.get("text") or ""), note_id=note_id, kind="Dump", by=BY_USER)
        linked = _store_item_tasks(store, intake_id, note["id"], item.get("tasks"))
        tasks.extend(linked)
        schedule = store.schedule(intake_id)
        context = {
            "intake_id": intake_id,
            "note_id": note["id"],
            "notes": prior_notes,
            "goals": goals,
            "year": _year(schedule.get("start")),
        }
        found = suggest(str(note["text"]), context, secret=secret)
        for suggestion in found:
            payload = suggestion.setdefault("payload", {})
            payload.setdefault("note_id", note["id"])
            payload.setdefault("intake_id", intake_id)
        suggestions.extend(found)
        view = dict(note)
        view["tasks"] = linked
        notes.append(view)
    return {"notes": notes, "tasks": tasks, "suggestions": suggestions}


def apply_suggestion(store: PlanStore, body: Mapping[str, Any], secret: str) -> dict[str, Any]:
    suggestion = body.get("suggestion") if isinstance(body.get("suggestion"), Mapping) else body
    if not isinstance(suggestion, Mapping):
        raise AgentError("suggestion must be an object", http_status=400, code="bad_request")
    kind = suggestion.get("kind")
    if kind not in KINDS:
        raise AgentError("suggestion kind is not supported", http_status=400, code="bad_request")
    payload = suggestion.get("payload") if isinstance(suggestion.get("payload"), Mapping) else {}
    intake_id = payload.get("intake_id") or body.get("intake_id")
    if not isinstance(intake_id, str) or not intake_id.strip():
        raise AgentError("intake_id is required", http_status=400, code="bad_request")
    intake_id = intake_id.strip()
    store.ensure_intake(intake_id)
    if kind == "estimate":
        return _apply_estimate(store, intake_id, payload)
    if kind == "pin":
        return _apply_pin(store, intake_id, payload)
    if kind == "seance":
        text = field_text(payload.get("text"))
        if not text and isinstance(payload.get("note_id"), str):
            note = store.get_note(payload["note_id"])
            text = str(note.get("text") or "") if note else ""
        fit_body = {
            "intake_id": intake_id,
            "text": text,
            "note_id": payload.get("note_id"),
        }
        proposal = propose_fit(store, fit_body, secret)
        proposal["status"] = "proposed"
        proposal["applied"] = False
        return proposal
    if kind == "append_note":
        return _apply_append(store, intake_id, payload)
    if kind == "link_goal":
        return _apply_link(store, intake_id, payload)
    return _apply_calendar(store, intake_id, payload)


def _heuristic(text: str, context: dict[str, Any]) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    lowered = text.casefold()
    items = _list_items(text)
    year = context.get("year") if type(context.get("year")) is int else 2026
    birthdays = _birthdays(text, year)
    if birthdays or ("birthday" in lowered and "calendar" in lowered):
        if birthdays:
            label = f"Add {len(birthdays)} birthday commitment" + ("" if len(birthdays) == 1 else "s")
            suggestions.append(
                _suggestion(
                    "calendar",
                    label,
                    {"commitments": birthdays},
                )
            )
    if "bucket list" in lowered or "bucket-list" in lowered:
        suggestions.append(
            _suggestion(
                "seance",
                "Start a planning Seance to fit this into the budget and schedule",
                {"text": text_field(text, BY_USER), "intent": "fit into budget and schedule"},
            )
        )
    if _is_todo(lowered):
        scope = "day" if ("today" in lowered or "this day" in lowered) and "week" not in lowered else "week"
        titled = [text_field(item, BY_USER) for item in items]
        where = "the day" if scope == "day" else "the week"
        suggestions.append(
            _suggestion(
                "estimate",
                f"Estimate these tasks so they can be placed in {where}",
                {"tasks": titled, "scope": scope},
            )
        )
        suggestions.append(
            _suggestion(
                "pin",
                f"Pin this to {where}",
                {"scope": scope, "titles": titled},
            )
        )
    note = _matching_note(text, context.get("notes") or [])
    if note is not None and (_is_ideas(lowered) or _overlap(_heading(text), str(note.get("text") or "")) >= 0.5):
        suggestions.append(
            _suggestion(
                "append_note",
                f"Append this to {_note_label(note)}",
                {
                    "note_id": note["id"],
                    "text": text_field(text, BY_USER),
                },
            )
        )
    goal = _matching_goal(text, context.get("goals") or [])
    if goal is not None:
        suggestions.append(
            _suggestion(
                "link_goal",
                f"Link this to {goal['name']}",
                {
                    "goal_id": goal["id"],
                    "goal": text_field(str(goal["name"]), BY_USER),
                    "titles": [text_field(item, BY_USER) for item in items],
                },
            )
        )
    for suggestion in suggestions:
        payload = suggestion["payload"]
        if context.get("note_id"):
            payload.setdefault("note_id", context["note_id"])
        if context.get("intake_id"):
            payload.setdefault("intake_id", context["intake_id"])
    return suggestions


def _parse_ai(text: str, scroll: str, context: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    payload = parse_json_object(text) if text else None
    if payload is None or not isinstance(payload.get("suggestions"), list):
        return None
    notes = {str(note.get("id")): note for note in context.get("notes") or [] if isinstance(note, Mapping)}
    goals = {int(goal["id"]): goal for goal in context.get("goals") or [] if isinstance(goal, Mapping) and type(goal.get("id")) is int}
    cleaned: list[dict[str, Any]] = []
    for raw in payload["suggestions"]:
        if not isinstance(raw, Mapping) or raw.get("kind") not in KINDS:
            continue
        kind = str(raw["kind"])
        label = raw.get("label") if isinstance(raw.get("label"), str) and raw["label"].strip() else kind
        incoming = raw.get("payload") if isinstance(raw.get("payload"), Mapping) else {}
        built = _coerce_payload(kind, incoming, scroll, notes, goals)
        if built is None:
            continue
        suggestion = _suggestion(kind, label.strip(), built)
        if context.get("note_id"):
            suggestion["payload"].setdefault("note_id", context["note_id"])
        if context.get("intake_id"):
            suggestion["payload"].setdefault("intake_id", context["intake_id"])
        cleaned.append(suggestion)
    return cleaned


def _coerce_payload(
    kind: str,
    payload: Mapping[str, Any],
    scroll: str,
    notes: Mapping[str, Any],
    goals: Mapping[int, Any],
) -> dict[str, Any] | None:
    if kind == "estimate":
        titles = _title_list(payload.get("tasks"), scroll)
        if not titles:
            titles = [text_field(item, BY_USER) for item in _list_items(scroll)]
        return {"tasks": titles, "scope": payload.get("scope") if payload.get("scope") in ("week", "day") else "week"}
    if kind == "pin":
        scope = payload.get("scope") if payload.get("scope") in ("week", "day") else "week"
        titles = _title_list(payload.get("titles") or payload.get("tasks"), scroll)
        if not titles:
            titles = [text_field(item, BY_USER) for item in _list_items(scroll)]
        return {"scope": scope, "titles": titles}
    if kind == "seance":
        raw = payload.get("text")
        body = field_text(raw) or scroll
        return {"text": _stamp_scroll(body, scroll), "intent": "fit into budget and schedule"}
    if kind == "append_note":
        note_id = payload.get("note_id")
        if not isinstance(note_id, str) or note_id not in notes:
            return None
        raw = payload.get("text")
        body = field_text(raw) or scroll
        return {"note_id": note_id, "text": _stamp_scroll(body, scroll)}
    if kind == "link_goal":
        goal_id = payload.get("goal_id")
        if type(goal_id) is not int or goal_id not in goals:
            return None
        goal = goals[goal_id]
        titles = _title_list(payload.get("titles") or payload.get("tasks"), scroll)
        return {
            "goal_id": goal_id,
            "goal": text_field(str(goal.get("name") or ""), BY_USER),
            "titles": titles,
        }
    commitments = []
    raw_items = payload.get("commitments")
    if isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            day = item.get("date")
            if not isinstance(day, str) or _parse_iso(day) is None:
                continue
            name = field_text(item.get("name")) or field_text(item.get("title"))
            commitments.append(_commitment(name, day[:10], scroll))
    if not commitments:
        return None
    return {"commitments": commitments[:100]}


def _apply_estimate(store: PlanStore, intake_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    resolution = store.resolution(intake_id)
    titles = _payload_titles(payload.get("tasks"))
    if not titles:
        raise AgentError("estimate suggestion has no tasks", http_status=400, code="bad_request")
    note_id = payload.get("note_id") if isinstance(payload.get("note_id"), str) else None
    created = []
    before = []
    for title in titles:
        text = field_text(title)
        existing = _task_by_title(store, intake_id, text, note_id)
        if existing is None:
            created.append(
                store.add_task(
                    intake_id,
                    {
                        "title": text,
                        "by": field_by(title, BY_USER),
                        "type": "work",
                        "est_minutes": round_minutes(_guess_minutes(text), resolution),
                        "minutes": round_minutes(_guess_minutes(text), resolution),
                        "est_source": "builtin",
                        "source_note": note_id,
                    },
                )
            )
        else:
            before.append(dict(existing))
            minutes = round_minutes(_guess_minutes(text), resolution)
            created.append(
                store.patch_task(
                    intake_id,
                    int(existing["id"]),
                    est_minutes=minutes,
                    minutes=minutes,
                    est_source="builtin",
                )
            )
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "estimate",
            "intake_id": intake_id,
            "source": "builtin",
            "before": {"tasks": before},
            "after": {"tasks": created},
            "undo": {
                "delete_task_ids": [int(task["id"]) for task in created if task["id"] not in {int(item["id"]) for item in before}],
                "restore_tasks": before,
                "task_key": f"note:{note_id}" if note_id else "estimate",
            },
        }
    )
    return {
        "status": "applied",
        "kind": "estimate",
        "action_id": action["id"],
        "tasks": [
            {
                "id": task["id"],
                "title": text_field(str(task["title"]), str(task.get("by") or BY_USER)),
                "minutes": task.get("est_minutes"),
                "display": express(int(task.get("est_minutes") or 0), resolution)["display"],
            }
            for task in created
        ],
    }


def _apply_pin(store: PlanStore, intake_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    scope = payload.get("scope") if payload.get("scope") in ("week", "day") else "week"
    titles = _payload_titles(payload.get("titles") or payload.get("tasks"))
    if not titles:
        raise AgentError("pin suggestion has no titles", http_status=400, code="bad_request")
    schedule = store.schedule(intake_id)
    anchor = _anchor(schedule.get("start"))
    if scope == "day":
        start = end = anchor.isoformat()
    else:
        monday = anchor - timedelta(days=anchor.weekday())
        start = monday.isoformat()
        end = (monday + timedelta(days=6)).isoformat()
    note_id = payload.get("note_id") if isinstance(payload.get("note_id"), str) else None
    created_tasks = []
    items = []
    for index, title in enumerate(titles, start=1):
        text = field_text(title)
        task = _task_by_title(store, intake_id, text, note_id)
        fresh = False
        if task is None:
            task = store.add_task(
                intake_id,
                {
                    "title": text,
                    "by": field_by(title, BY_USER),
                    "type": "work",
                    "source_note": note_id,
                    "est_source": "user",
                },
            )
            fresh = True
            created_tasks.append(task)
        items.append(
            {
                "task_id": task["id"],
                "title": text,
                "by": field_by(title, BY_USER),
                "type": "work",
                "start": start,
                "end": end,
                "hours": 1,
                "rank": index,
                "source_note": note_id,
                "notes": f"pinned to the {scope}",
                "_fresh": fresh,
            }
        )
    stored = store.add_plan_items(intake_id, items)
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "pin",
            "intake_id": intake_id,
            "source": "builtin",
            "before": {},
            "after": {"plan_items": stored, "tasks": created_tasks},
            "undo": {
                "delete_plan_item_ids": [int(item["id"]) for item in stored],
                "delete_task_ids": [int(task["id"]) for task in created_tasks],
                "task_key": f"note:{note_id}" if note_id else "pin",
            },
        }
    )
    return {
        "status": "applied",
        "kind": "pin",
        "action_id": action["id"],
        "scope": scope,
        "start": start,
        "end": end,
        "items": stored,
    }


def _apply_append(store: PlanStore, intake_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    note_id = payload.get("note_id")
    if not isinstance(note_id, str):
        raise AgentError("append_note needs note_id", http_status=400, code="bad_request")
    before = store.get_note(note_id)
    if before is None or before.get("intake_id") not in (None, intake_id):
        raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
    addition = field_text(payload.get("text"))
    if not addition:
        raise AgentError("append_note text is empty", http_status=400, code="bad_request")
    updated = store.append_note(intake_id, note_id, addition)
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "append_note",
            "intake_id": intake_id,
            "source": "builtin",
            "before": {"note": before},
            "after": {"note": updated},
            "undo": {
                "restore_note": {
                    "id": note_id,
                    "text": before.get("text") or "",
                    "version": before.get("version") or 1,
                },
                "task_key": f"note:{note_id}",
            },
        }
    )
    return {
        "status": "applied",
        "kind": "append_note",
        "action_id": action["id"],
        "note": {
            "id": updated["id"],
            "version": updated["version"],
            "text": text_field(str(updated["text"]), BY_USER),
        },
    }


def _apply_link(store: PlanStore, intake_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    goal_id = payload.get("goal_id")
    if type(goal_id) is not int:
        raise AgentError("link_goal needs goal_id", http_status=400, code="bad_request")
    goal = next((item for item in store.list_goals(intake_id) if int(item["id"]) == goal_id), None)
    if goal is None:
        raise AgentError(f"goal {goal_id} was not found", http_status=404, code="not_found")
    titles = _payload_titles(payload.get("titles"))
    if not titles:
        titles = [text_field(str(goal["name"]), BY_USER)]
    note_id = payload.get("note_id") if isinstance(payload.get("note_id"), str) else None
    created = []
    restored = []
    for title in titles:
        text = field_text(title)
        existing = _task_by_title(store, intake_id, text, note_id)
        if existing is None:
            created.append(
                store.add_task(
                    intake_id,
                    {
                        "title": text,
                        "by": field_by(title, BY_USER),
                        "type": "work",
                        "goal_id": goal_id,
                        "list_id": goal_id,
                        "category_id": goal.get("category_id"),
                        "category": goal.get("category"),
                        "list": goal.get("name"),
                        "source_note": note_id,
                        "est_source": "user",
                    },
                )
            )
        else:
            restored.append(dict(existing))
            created.append(
                store.patch_task(
                    intake_id,
                    int(existing["id"]),
                    goal_id=goal_id,
                    list_id=goal_id,
                    category_id=goal.get("category_id"),
                    category=goal.get("category"),
                    list=goal.get("name"),
                )
            )
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "link_goal",
            "intake_id": intake_id,
            "source": "builtin",
            "before": {"tasks": restored},
            "after": {"tasks": created, "goal_id": goal_id},
            "undo": {
                "delete_task_ids": [
                    int(task["id"]) for task in created if int(task["id"]) not in {int(item["id"]) for item in restored}
                ],
                "restore_tasks": restored,
                "task_key": f"goal:{goal_id}",
            },
        }
    )
    return {
        "status": "applied",
        "kind": "link_goal",
        "action_id": action["id"],
        "goal": text_field(str(goal["name"]), BY_USER),
        "tasks": [
            {
                "id": task["id"],
                "title": text_field(str(task["title"]), str(task.get("by") or BY_USER)),
                "goal_id": goal_id,
            }
            for task in created
        ],
    }


def _apply_calendar(store: PlanStore, intake_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    raw_items = payload.get("commitments")
    if isinstance(raw_items, (str, bytes)) or not isinstance(raw_items, list) or not raw_items:
        raise AgentError("calendar suggestion has no commitments", http_status=400, code="bad_request")
    note_id = payload.get("note_id") if isinstance(payload.get("note_id"), str) else None
    rows = []
    for index, item in enumerate(raw_items, start=1):
        if not isinstance(item, Mapping):
            raise AgentError("commitment must be an object", http_status=400, code="bad_request")
        day = item.get("date")
        if not isinstance(day, str) or _parse_iso(day) is None:
            raise AgentError("commitment date must be YYYY-MM-DD", http_status=400, code="bad_request")
        title = field_text(item.get("title")) or field_text(item.get("name")) or "Birthday"
        rows.append(
            {
                "title": title,
                "by": field_by(item.get("title"), BY_FORMATTED),
                "type": "work",
                "start": day[:10],
                "end": day[:10],
                "hours": 0,
                "rank": index,
                "notes": "birthday",
                "source_note": note_id,
            }
        )
    stored = store.add_plan_items(intake_id, rows)
    action = store.log_action(
        {
            "kind": "llm_action",
            "name": "calendar",
            "intake_id": intake_id,
            "source": "builtin",
            "before": {},
            "after": {"plan_items": stored},
            "undo": {
                "delete_plan_item_ids": [int(item["id"]) for item in stored],
                "task_key": f"note:{note_id}" if note_id else "calendar",
            },
        }
    )
    return {
        "status": "applied",
        "kind": "calendar",
        "action_id": action["id"],
        "items": [
            {
                "id": item["id"],
                "title": text_field(str(item["title"]), str(item.get("by") or BY_FORMATTED)),
                "date": item["start"],
            }
            for item in stored
        ],
    }


def _store_item_tasks(store: PlanStore, intake_id: str, note_id: str, raw: object) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes)) or not isinstance(raw, list):
        raise AgentError("tasks must be a list", http_status=400, code="bad_request")
    stored = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise AgentError("task must be an object", http_status=400, code="bad_request")
        title = field_text(item.get("title")) or field_text(item.get("name"))
        if not title:
            raise AgentError("task title is empty", http_status=400, code="bad_request")
        goal_id = None
        category_id = None
        category = item.get("category") if isinstance(item.get("category"), str) else None
        listed = item.get("list") if isinstance(item.get("list"), str) else None
        if category and listed:
            goal = store.add_goal(intake_id, listed, category=category)
            goal_id = goal["id"]
            goals = store.list_goals(intake_id)
            match = next(row for row in goals if row["id"] == goal_id)
            category_id = match.get("category_id")
        stored.append(
            store.add_task(
                intake_id,
                {
                    "title": title,
                    "by": BY_USER,
                    "type": item.get("type") or "work",
                    "source_note": note_id,
                    "goal_id": goal_id,
                    "list_id": goal_id,
                    "category_id": category_id,
                    "category": category,
                    "list": listed,
                    "est_source": "user",
                },
            )
        )
    return stored


def _suggestion(kind: str, label: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"kind": kind, "label": label, "by": BY_WRITTEN, "payload": payload}


def _is_todo(lowered: str) -> bool:
    return "todo" in lowered or "to-do" in lowered or "to do" in lowered or "this week" in lowered


def _is_ideas(lowered: str) -> bool:
    return "idea" in lowered or "business" in lowered


def _list_items(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        cleaned = _BULLET.sub("", raw.strip()).strip()
        if cleaned:
            lines.append(cleaned)
    if not lines:
        stripped = text.strip()
        return [stripped] if stripped else []
    if len(lines) > 1 and _is_heading(lines[0]):
        return lines[1:] or lines
    return lines


def _is_heading(line: str) -> bool:
    lowered = line.casefold()
    return any(token in lowered for token in ("todo", "to do", "to-do", "bucket", "idea", "birthday", "calendar"))


def _heading(text: str) -> str:
    for raw in text.splitlines():
        cleaned = raw.strip()
        if cleaned:
            return _BULLET.sub("", cleaned).strip()
    return text.strip()


def _note_label(note: Mapping[str, Any]) -> str:
    text = str(note.get("text") or "").strip()
    first = text.splitlines()[0] if text else str(note.get("id"))
    return first[:80]


def _matching_note(text: str, notes: list[Any]) -> dict[str, Any] | None:
    heading = _heading(text)
    best: dict[str, Any] | None = None
    best_score = 0.0
    for note in notes:
        if not isinstance(note, Mapping):
            continue
        score = _overlap(heading, _heading(str(note.get("text") or "")))
        if heading.casefold() and heading.casefold() in str(note.get("text") or "").casefold():
            score = max(score, 1.0)
        if score > best_score:
            best_score = score
            best = dict(note)
    if best is not None and best_score >= 0.5:
        return best
    return None


def _matching_goal(text: str, goals: list[Any]) -> dict[str, Any] | None:
    lowered = text.casefold()
    heading = _heading(text)
    best: dict[str, Any] | None = None
    best_score = 0.0
    for goal in goals:
        if not isinstance(goal, Mapping) or not isinstance(goal.get("name"), str):
            continue
        name = goal["name"]
        score = _overlap(heading, name)
        if _money_goal(name) and _is_ideas(lowered):
            score = max(score, 1.0)
        if score > best_score:
            best_score = score
            best = dict(goal)
    if best is not None and best_score >= 0.5:
        return best
    return None


def _money_goal(name: str) -> bool:
    lowered = name.casefold()
    if "$" in name or "dollar" in lowered or "income" in lowered or "revenue" in lowered:
        return True
    return "year" in lowered and any(char.isdigit() for char in name)


def _overlap(left: str, right: str) -> float:
    a = _tokens(left)
    b = _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / float(min(len(a), len(b)))


def _tokens(text: str) -> set[str]:
    found = []
    current: list[str] = []
    for char in text.casefold():
        if char.isalnum():
            current.append(char)
        elif current:
            found.append("".join(current))
            current = []
    if current:
        found.append("".join(current))
    return {token for token in found if len(token) >= 2 and token not in _STOP}


def _birthdays(text: str, year: int) -> list[dict[str, Any]]:
    found = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        parsed = _line_date(line, year)
        if parsed is None:
            continue
        day, span = parsed
        name = (line[: span[0]] + " " + line[span[1] :]).strip(" -–—,;:")
        name = _BULLET.sub("", name).strip()
        found.append(_commitment(name, day, line))
        if len(found) >= 100:
            break
    return found


def _commitment(name: str, day: str, scroll: str) -> dict[str, Any]:
    if name and name in scroll:
        name_field = text_field(name, BY_USER)
    elif name:
        name_field = text_field(name, BY_FORMATTED)
    else:
        name_field = text_field("Birthday", BY_WRITTEN)
    title_text = f"{name}'s birthday" if name else "Birthday"
    title_by = BY_FORMATTED if name and name in scroll else BY_WRITTEN
    return {"name": name_field, "title": text_field(title_text, title_by), "date": day}


def _line_date(line: str, year: int) -> tuple[str, tuple[int, int]] | None:
    iso = _ISO.search(line)
    if iso:
        parsed = _parse_iso(iso.group(0))
        if parsed is not None:
            return parsed, (iso.start(), iso.end())
    dmy = _DMY.search(line)
    if dmy and _month_number(dmy.group(2)) is not None:
        month = _month_number(dmy.group(2))
        assert month is not None
        day = int(dmy.group(1))
        used = int(dmy.group(3)) if dmy.group(3) else year
        parsed = _ymd(used, month, day)
        if parsed is not None:
            return parsed, (dmy.start(), dmy.end())
    mdy = _MDY.search(line)
    if mdy and _month_number(mdy.group(1)) is not None:
        month = _month_number(mdy.group(1))
        assert month is not None
        day = int(mdy.group(2))
        used = int(mdy.group(3)) if mdy.group(3) else year
        parsed = _ymd(used, month, day)
        if parsed is not None:
            return parsed, (mdy.start(), mdy.end())
    return None


def _month_number(name: str) -> int | None:
    return _MONTHS.get(name.casefold())


def _ymd(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _parse_iso(value: str) -> str | None:
    if len(value) < 10:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def _title_list(value: object, scroll: str) -> list[dict[str, str]]:
    if isinstance(value, (str, bytes)) or not isinstance(value, list):
        return []
    titles = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
        else:
            text = field_text(item)
        if not text:
            continue
        titles.append(_stamp_scroll(text, scroll))
    return titles


def _payload_titles(value: object) -> list[Any]:
    if isinstance(value, (str, bytes)) or not isinstance(value, list):
        return []
    titles = []
    for item in value:
        if isinstance(item, str) and item.strip():
            titles.append(text_field(item.strip(), BY_USER))
        elif field_text(item):
            by = field_by(item, BY_USER)
            titles.append(text_field(field_text(item), by))
    return titles


def _stamp_scroll(text: str, scroll: str) -> dict[str, str]:
    if text and text in scroll:
        return text_field(text, BY_USER)
    if text and _norm(text) == _norm(scroll):
        return text_field(text, BY_FORMATTED)
    return text_field(text, BY_WRITTEN if text not in scroll else BY_USER)


def _norm(text: str) -> str:
    chars = [char if char.isalnum() or char.isspace() else " " for char in text.casefold()]
    return " ".join("".join(chars).split())


def _guess_minutes(title: str) -> int:
    words = max(1, len(title.split()))
    return min(8 * 60, max(30, words * 15))


def _task_by_title(store: PlanStore, intake_id: str, title: str, note_id: str | None) -> dict[str, Any] | None:
    wanted = _norm(title)
    for task in store.list_tasks(intake_id):
        if _norm(str(task.get("title") or "")) != wanted:
            continue
        if note_id is not None and task.get("source_note") not in (None, note_id):
            continue
        return task
    return None


def _anchor(value: object) -> date:
    """Intake start, or today when the intake has no start."""

    if isinstance(value, str):
        parsed = _parse_iso(value)
        if parsed is not None:
            return date.fromisoformat(parsed)
    return date.today()


def _year(value: object) -> int:
    if isinstance(value, str) and len(value) >= 4 and value[:4].isdigit():
        return int(value[:4])
    return 2026


def _prompt(text: str, context: Mapping[str, Any]) -> str:
    lines = ["Scroll:", text, "Existing notes:"]
    notes = context.get("notes") or []
    if not notes:
        lines.append("- (none)")
    for note in notes:
        if isinstance(note, Mapping):
            lines.append(f"- {note.get('id')}: {_note_label(note)}")
    lines.append("Goals:")
    goals = context.get("goals") or []
    if not goals:
        lines.append("- (none)")
    for goal in goals:
        if isinstance(goal, Mapping):
            lines.append(f"- {goal.get('id')}: {goal.get('name')}")
    return "\n".join(lines)


def _dump_items(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if "items" in payload:
        items = payload["items"]
        if isinstance(items, (str, bytes)) or not isinstance(items, list) or not items:
            raise AgentError("items must be a non-empty list", http_status=400, code="bad_request")
    elif isinstance(payload.get("text"), str):
        items = [payload]
    else:
        raise AgentError("items or text is required", http_status=400, code="bad_request")
    cleaned: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise AgentError("dump item must be an object", http_status=400, code="bad_request")
        kind = item.get("kind", "Dump")
        if not isinstance(kind, str) or kind.strip().casefold() != "dump":
            raise AgentError("kind must be Dump", http_status=400, code="bad_request")
        if not isinstance(item.get("text"), str) or not item["text"].strip():
            raise AgentError("text is empty", http_status=400, code="bad_request")
        cleaned.append(item)
    return cleaned


def _require_intake(body: Mapping[str, Any]) -> str:
    raw = body.get("intake_id") or body.get("id")
    if not isinstance(raw, str) or not raw.strip():
        raise AgentError("intake_id is required", http_status=400, code="bad_request")
    return raw.strip()


def _wait_seconds() -> float:
    raw = os.environ.get("WOS_SUGGEST_WAIT", "")
    if not isinstance(raw, str) or not raw.strip():
        return DEFAULT_SUGGEST_WAIT
    try:
        value = float(raw.strip())
    except ValueError:
        return DEFAULT_SUGGEST_WAIT
    if value < 0:
        return 0.0
    return min(value, 30.0)


def _json_object(request: Any) -> dict[str, Any]:
    try:
        data = request.json()
    except ValueError:
        raise AgentError("Invalid JSON", http_status=400, code="bad_request") from None
    if not isinstance(data, dict):
        raise AgentError("JSON body must be an object", http_status=400, code="bad_request")
    return data


def _handle_post(request: Any):
    secret = optional_key()
    token = bind_secret(secret)
    try:
        bundle = create_scrolls(store_from_request(request), _json_object(request), secret)
        return 201, scrub_data(bundle, (secret,))
    except AgentError as exc:
        return fail(exc, secret)
    except Exception as exc:
        return unexpected(exc, secret)
    finally:
        reset_secret(token)


def _handle_apply(request: Any):
    secret = optional_key()
    token = bind_secret(secret)
    try:
        payload = apply_suggestion(store_from_request(request), _json_object(request), secret)
        return scrub_data(payload, (secret,))
    except AgentError as exc:
        return fail(exc, secret)
    except Exception as exc:
        return unexpected(exc, secret)
    finally:
        reset_secret(token)


__all__ = [
    "API_APPLY",
    "API_INBOX",
    "DEFAULT_SUGGEST_WAIT",
    "KINDS",
    "ROUTES",
    "apply_suggestion",
    "create_scrolls",
    "heuristic_suggestions",
    "register",
    "suggest",
    "with_suggestions",
]
