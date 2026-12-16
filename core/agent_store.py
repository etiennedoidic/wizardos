"""Seance proposals, on top of Peon #3's dev database.

Tasks, steps, notes, commitments, resolution, and the week template live
in the intake document (``core.devdb``). Budgets live in
``core.budget_api``. Applied text changes are ``llm_action`` rows in
``core.provenance``. This module only keeps Seance proposals, which his
tables do not store, under ``<data>/seance-agent/proposals.json``.

``by`` is ``human``, ``llm_written``, or ``llm_formatted``. A day is 8
work hours and a week is 7 of those days, matching the estimate spell.
A month is 4 such weeks. The spell does not define a month.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.budget_api import _compile as compile_budget
from core.budget_api import _import_costs, _read as read_budget
from core.budget_api import _write as write_budget
from core.devdb import DevDB, DevDBError, atomic_write_json
from core.provenance import _append_action, _handle_add_steps, _handle_reject
from core.schedule_api import planning_hours
from core.seance_llm import AgentError
from core.when_text import normalize_title

RESOLUTIONS = ("minute", "hour", "day", "week", "month")
DEFAULT_RESOLUTION = "hour"

UNIT_MINUTES = {
    "minute": 1,
    "hour": 60,
    "day": 8 * 60,
    "week": 7 * 8 * 60,
    "month": 4 * 7 * 8 * 60,
}

BY_HUMAN = "human"
BY_WRITTEN = "llm_written"
BY_FORMATTED = "llm_formatted"
FINE_BY = (BY_HUMAN, BY_WRITTEN, BY_FORMATTED)


def round_minutes(minutes: int, resolution: str) -> int:
    """Round ``minutes`` to ``resolution``. A positive value is at least one unit."""

    if minutes <= 0:
        return 0
    unit = UNIT_MINUTES[resolution]
    count = (minutes + unit // 2) // unit
    if count < 1:
        count = 1
    return count * unit


def express(minutes: int, resolution: str) -> dict[str, Any]:
    """Describe ``minutes`` at ``resolution`` after rounding."""

    rounded = round_minutes(minutes, resolution)
    unit = UNIT_MINUTES[resolution]
    count = rounded // unit
    noun = resolution if count == 1 else resolution + "s"
    return {
        "minutes": rounded,
        "unit": resolution,
        "count": count,
        "display": {"text": f"{count} {noun}", "by": BY_WRITTEN},
    }


def text_field(text: str, by: str) -> dict[str, str]:
    if by not in FINE_BY:
        raise AgentError(f"by must be one of {', '.join(FINE_BY)}", http_status=400, code="bad_request")
    return {"text": text, "by": by}


def field_text(value: object) -> str:
    """Read a string or a ``{"text", "by"}`` field."""

    if isinstance(value, str):
        return value.strip()
    if isinstance(value, Mapping):
        raw = value.get("text")
        if isinstance(raw, str):
            return raw.strip()
    return ""


def field_by(value: object, default: str = BY_HUMAN) -> str:
    if isinstance(value, Mapping) and value.get("by") in FINE_BY:
        return str(value["by"])
    return default


class _Call:
    """Request stand-in for Peon #3's handlers."""

    def __init__(self, data_dir: Path, params: dict[str, str], body: dict[str, Any]) -> None:
        self.config = type("Config", (), {"data_dir": data_dir})()
        self.params = params
        self.body = json.dumps(body).encode("utf-8")

    def json(self) -> dict[str, Any]:
        return json.loads(self.body.decode("utf-8"))


class PlanStore:
    """DevDB intake plus the proposal file Seance still needs."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.db = DevDB.open(self.data_dir)
        self._proposal_path = self.data_dir / "seance-agent" / "proposals.json"

    def ensure_intake(
        self,
        intake_id: str,
        *,
        start: str | None = None,
        hours_per_week: float | None = None,
        blocked_dates: list[str] | None = None,
        resolution: str | None = None,
        budget_amount: int | None = None,
    ) -> dict[str, Any]:
        self.db.ensure_intake(intake_id)
        fields: dict[str, Any] = {}
        if start is not None:
            fields["start"] = start
            fields["intake_date"] = start
        if hours_per_week is not None:
            fields["hours_per_week"] = hours_per_week
        if blocked_dates is not None:
            fields["blocked_dates"] = list(blocked_dates)
        if resolution is not None:
            fields["resolution"] = resolution
        if fields:
            self._put_fields(intake_id, fields)
        if budget_amount is not None:
            self.put_budget_cap(intake_id, budget_amount)
        found = self.db.get_intake(intake_id)
        if found is None:
            raise AgentError(f"intake {intake_id} was not found", http_status=404, code="not_found")
        return found

    def put_budget_cap(self, intake_id: str, amount: int) -> dict[str, Any]:
        """Store a savings goal of ``amount`` minor units. No second budget file format."""

        current = read_budget(self.db, intake_id)
        version = 1 if current is None else int(current["version"]) + 1
        payload = {
            "savings_goals": [
                {"title": "Plan", "amount": int(amount), "by_date": "2026-12-31", "by": BY_HUMAN}
            ],
            "investment_goals": [] if current is None else current.get("investment_goals") or [],
            "monthly_spending": [] if current is None else current.get("monthly_spending") or [],
            "planned_purchases": [] if current is None else current.get("planned_purchases") or [],
        }
        document = compile_budget(intake_id, payload, version)
        write_budget(self.db, document)
        return document

    def import_task_costs(self, intake_id: str) -> int:
        budget = read_budget(self.db, intake_id)
        intake = self.db.get_intake(intake_id)
        if budget is None or intake is None:
            return 0
        added = _import_costs(budget, intake)
        if added:
            budget["version"] = int(budget["version"]) + 1
            write_budget(self.db, budget)
        return added

    def resolution(self, intake_id: str) -> str:
        doc = self.db.get_intake(intake_id) or {}
        found = doc.get("resolution")
        if found in RESOLUTIONS:
            return str(found)
        return DEFAULT_RESOLUTION

    def schedule(self, intake_id: str) -> dict[str, Any]:
        doc = self.db.get_intake(intake_id) or {}
        if doc.get("free_hours_per_week") is None and doc.get("hours_per_week") is None:
            hours = 20
        else:
            hours = planning_hours(doc)
        amount, remaining = _budget_amounts(read_budget(self.db, intake_id))
        return {
            "start": doc.get("start"),
            "hours_per_week": hours,
            "free_hours_per_week": doc.get("free_hours_per_week"),
            "week_template": doc.get("week_template") or {},
            "waking_window": doc.get("waking_window") or {"start": "07:00", "end": "22:00"},
            "blocked_dates": list(doc.get("blocked_dates") or []),
            "commitments": list(doc.get("commitments") or []),
            "budget": {"amount": amount, "currency": "USD", "remaining": remaining},
        }

    def get_task(self, intake_id: str, task_id: int) -> dict[str, Any] | None:
        doc = self.db.get_intake(intake_id)
        if doc is None:
            return None
        for task in doc.get("tasks") or []:
            if isinstance(task, dict) and int(task.get("id") or 0) == int(task_id):
                return task
        return None

    def list_tasks(self, intake_id: str) -> list[dict[str, Any]]:
        doc = self.db.get_intake(intake_id)
        if doc is None:
            return []
        return [task for task in doc.get("tasks") or [] if isinstance(task, dict) and not task.get("parent_id")]

    def child_steps(self, intake_id: str, parent_id: int) -> list[dict[str, Any]]:
        """Accepted steps on ``parent_id``, as ``{id, title, minutes, by, accepted}``."""

        doc = self.db.get_intake(intake_id)
        if doc is None:
            return []
        steps = []
        for task in doc.get("tasks") or []:
            if not isinstance(task, dict) or int(task.get("parent_id") or 0) != int(parent_id):
                continue
            if task.get("accepted") is False:
                continue
            minutes = task.get("minutes")
            if type(minutes) is not int:
                minutes = task.get("est_minutes") if type(task.get("est_minutes")) is int else 0
            steps.append(
                {
                    "id": task["id"],
                    "title": task.get("title") or "",
                    "minutes": minutes,
                    "by": task.get("by") or BY_HUMAN,
                    "accepted": True,
                }
            )
        return steps

    def add_task(self, intake_id: str, raw: Mapping[str, Any]) -> dict[str, Any]:
        self.db.ensure_intake(intake_id)
        record = {
            "title": field_text(raw.get("title")) or str(raw.get("title") or ""),
            "by": raw.get("by") if raw.get("by") in FINE_BY else BY_HUMAN,
            "type": raw.get("type") or "work",
            "notes": raw.get("notes") if isinstance(raw.get("notes"), str) else "",
        }
        if raw.get("est_minutes") is not None:
            record["est_minutes"] = int(raw["est_minutes"])
            record["minutes"] = int(raw.get("minutes") or raw["est_minutes"])
        if raw.get("cost_items"):
            record["cost_items"] = list(raw["cost_items"])
        if isinstance(raw.get("source_note"), str):
            record["source_note"] = raw["source_note"]
        category_id = raw.get("category_id") if type(raw.get("category_id")) is int else None
        list_id = raw.get("goal_id") if type(raw.get("goal_id")) is int else None
        if list_id is None and type(raw.get("list_id")) is int:
            list_id = raw["list_id"]
        before = {int(task["id"]) for task in (self.db.get_intake(intake_id) or {}).get("tasks") or []}
        self.db.add_tasks(
            intake_id,
            [record],
            category_id=category_id,
            list_id=list_id,
            source_note=record.get("source_note"),
        )
        doc = self.db.get_intake(intake_id) or {}
        created = [task for task in doc.get("tasks") or [] if int(task["id"]) not in before]
        if not created:
            raise AgentError("task was not stored", http_status=500, code="internal_error")
        return created[-1]

    def patch_task(self, intake_id: str, task_id: int, **fields: Any) -> dict[str, Any]:
        doc = self._require(intake_id)
        task = next((item for item in doc.get("tasks") or [] if int(item.get("id") or 0) == int(task_id)), None)
        if task is None:
            raise AgentError(f"task {task_id} was not found", http_status=404, code="not_found")
        for key, value in fields.items():
            if value is None and key in {"goal_id", "list_id", "category_id"}:
                task[key] = None
            else:
                task[key] = value
        if "est_minutes" in fields and fields["est_minutes"] is not None:
            task["minutes"] = fields.get("minutes", fields["est_minutes"])
        saved = self.db.put_intake(intake_id, doc, doc.get("version"))
        return next(item for item in saved["tasks"] if int(item["id"]) == int(task_id))

    def add_steps(
        self,
        intake_id: str,
        parent_id: int,
        steps: list[dict[str, Any]],
        *,
        by: str,
    ) -> list[dict[str, Any]]:
        """``POST /api/tasks/{id}/steps``. Returns the new step records."""

        before = {int(task["id"]) for task in (self._require(intake_id).get("tasks") or [])}
        result = self._call(
            _handle_add_steps,
            {"task_id": str(parent_id)},
            {"intake_id": intake_id, "by": by, "steps": steps},
        )
        if int(result.get("added") or 0) < 1:
            raise AgentError("step was not stored", http_status=400, code="bad_request")
        intake = result.get("intake") or self._require(intake_id)
        return [task for task in intake.get("tasks") or [] if int(task["id"]) not in before]

    def reject_step(self, intake_id: str, parent_id: int, step_id: int) -> dict[str, Any]:
        """``POST /api/tasks/{id}/steps/{step_id}/reject``."""

        return self._call(
            _handle_reject,
            {"task_id": str(parent_id), "step_id": str(step_id)},
            {"intake_id": intake_id},
        )

    def rejections(self, intake_id: str, task_key: str) -> list[str]:
        found: list[str] = []
        for row in self._proposal_state().get("rejections") or []:
            if row.get("intake_id") == intake_id and row.get("task_key") == task_key:
                title = str(row.get("title") or "")
                if title and title not in found:
                    found.append(title)
        if task_key.startswith("task:"):
            task = self.get_task(intake_id, int(task_key.split(":", 1)[1]))
            for title in (task or {}).get("rejected_steps") or []:
                if title not in found:
                    found.append(str(title))
        return found

    def add_rejections(self, intake_id: str, task_key: str, titles: list[str]) -> None:
        state = self._proposal_state()
        rows = state.setdefault("rejections", [])
        known = {(row.get("intake_id"), row.get("task_key"), row.get("title")) for row in rows}
        for title in titles:
            if not title:
                continue
            key = (intake_id, task_key, title)
            if key not in known:
                rows.append({"intake_id": intake_id, "task_key": task_key, "title": title})
                known.add(key)
        self._write_proposals(state)
        if task_key.startswith("task:"):
            self._append_rejected(intake_id, int(task_key.split(":", 1)[1]), titles)

    def list_notes(self, intake_id: str) -> list[dict[str, Any]]:
        return self.db.list_notes(intake_id)

    def get_note(self, note_id: str) -> dict[str, Any] | None:
        return self.db.get_note(note_id)

    def add_note(
        self,
        intake_id: str,
        text: str,
        *,
        note_id: str | None = None,
        kind: str = "Dump",
        by: str = BY_HUMAN,
    ) -> dict[str, Any]:
        self.db.ensure_intake(intake_id)
        if not note_id:
            note_id = self.db.next_note_id(intake_id)
        return self.db.add_note(note_id, intake_id=intake_id, kind=kind, text=text, by=by)

    def append_note(self, intake_id: str, note_id: str, addition: str) -> tuple[dict[str, Any], dict[str, Any]]:
        doc = self._require(intake_id)
        note = next((item for item in doc.get("notes") or [] if item.get("id") == note_id), None)
        if note is None:
            raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
        before = str(note.get("text") or "")
        after = before.rstrip() + "\n" + addition.strip()
        note["text"] = after
        note["by"] = BY_HUMAN
        note["version"] = int(note.get("version") or 1) + 1
        saved = self.db.put_intake(intake_id, doc, doc.get("version"))
        stored = next(item for item in saved["notes"] if item["id"] == note_id)
        action = self.record_action(
            intake_id,
            f"notes/{note_id}",
            "text",
            before,
            after,
            BY_HUMAN,
        )
        stored["intake_id"] = intake_id
        return stored, action

    def list_goals(self, intake_id: str) -> list[dict[str, Any]]:
        doc = self.db.get_intake(intake_id)
        if doc is None:
            return []
        goals = []
        for category in doc.get("categories") or []:
            rows = list(category.get("lists") or []) or list(category.get("goals") or [])
            for goal in rows:
                if not isinstance(goal, dict) or goal.get("id") is None:
                    continue
                goals.append(
                    {
                        "id": int(goal["id"]),
                        "name": goal.get("name") or "",
                        "category": category.get("name") or "",
                        "category_id": category.get("id"),
                    }
                )
        return goals

    def add_goal(self, intake_id: str, name: str, *, category: str = "Personal") -> dict[str, Any]:
        self.db.ensure_intake(intake_id)
        _category_id, list_id = self.db.ensure_list(intake_id, category, name)
        goal = next(item for item in self.list_goals(intake_id) if int(item["id"]) == int(list_id))
        return goal

    def add_plan_items(self, intake_id: str, items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        doc = self._require(intake_id)
        existing = list(doc.get("plan_items") or [])
        used = {int(item["id"]) for item in existing if item.get("id") is not None}
        stored = []
        for raw in items:
            item_id = 1
            while item_id in used:
                item_id += 1
            used.add(item_id)
            row = dict(raw)
            row["id"] = item_id
            row.setdefault("version", 1)
            stored.append(row)
        doc["plan_items"] = existing + stored
        saved = self.db.put_intake(intake_id, doc, doc.get("version"))
        ids = {int(item["id"]) for item in stored}
        return [item for item in saved.get("plan_items") or [] if int(item["id"]) in ids]

    def list_plan_items(self, intake_id: str) -> list[dict[str, Any]]:
        doc = self.db.get_intake(intake_id)
        if doc is None:
            return []
        return list(doc.get("plan_items") or [])

    def add_commitments(self, intake_id: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        doc = self._require(intake_id)
        existing = [item for item in doc.get("commitments") or [] if isinstance(item, dict)]
        doc["commitments"] = existing + rows
        saved = self.db.put_intake(intake_id, doc, doc.get("version"))
        prior = {int(item["id"]) for item in existing if item.get("id") is not None}
        return [item for item in saved.get("commitments") or [] if int(item.get("id") or 0) not in prior]

    def record_action(
        self,
        intake_id: str,
        target: str,
        field: str,
        before: str,
        after: str,
        by: str,
    ) -> dict[str, Any]:
        """Append one ``llm_action``. The field is already ``after``."""

        return _append_action(
            self.db,
            {
                "target": f"{intake_id}/{target}",
                "field": field,
                "before": before,
                "after": after,
                "by": by if by in FINE_BY else BY_WRITTEN,
            },
        )

    def save_proposal(self, proposal: Mapping[str, Any]) -> dict[str, Any]:
        state = self._proposal_state()
        record = dict(proposal)
        record["id"] = record.get("proposal_id") or record.get("id")
        record["proposal_id"] = record["id"]
        rows = [item for item in state.get("proposals") or [] if item.get("proposal_id") != record["id"]]
        rows.append(record)
        state["proposals"] = rows
        self._write_proposals(state)
        return record

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        for item in self._proposal_state().get("proposals") or []:
            if item.get("proposal_id") == proposal_id or item.get("id") == proposal_id:
                return dict(item)
        return None

    def mark_proposal(self, proposal_id: str, status: str) -> None:
        state = self._proposal_state()
        for item in state.get("proposals") or []:
            if item.get("proposal_id") == proposal_id:
                item["status"] = status
        self._write_proposals(state)

    def allocate(self, _kind: str, prefix: str) -> str:
        state = self._proposal_state()
        state["counter"] = int(state.get("counter") or 0) + 1
        self._write_proposals(state)
        return f"{prefix}-{state['counter']}"

    def _append_rejected(self, intake_id: str, task_id: int, titles: list[str]) -> None:
        doc = self._require(intake_id)
        task = next((item for item in doc.get("tasks") or [] if int(item.get("id") or 0) == task_id), None)
        if task is None or task.get("parent_id"):
            return
        rejected = list(task.get("rejected_steps") or [])
        for title in titles:
            signature = normalize_title(title)
            if signature and signature not in rejected:
                rejected.append(signature)
        task["rejected_steps"] = rejected
        self.db.put_intake(intake_id, doc, doc.get("version"))

    def _put_fields(self, intake_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        doc = self._require(intake_id)
        for key, value in fields.items():
            doc[key] = value
        return self.db.put_intake(intake_id, doc, doc.get("version"))

    def _require(self, intake_id: str) -> dict[str, Any]:
        doc = self.db.get_intake(intake_id)
        if doc is None:
            raise AgentError(f"intake {intake_id} was not found", http_status=404, code="not_found")
        return doc

    def _call(self, handler: Any, params: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        try:
            result = handler(_Call(self.data_dir, params, body))
        except DevDBError as exc:
            raise AgentError(str(exc), http_status=exc.status, code=exc.code) from exc
        if isinstance(result, tuple):
            status, payload = result
            message = payload.get("message") if isinstance(payload, dict) else "request failed"
            raise AgentError(str(message), http_status=int(status), code="bad_request")
        return result

    def _proposal_state(self) -> dict[str, Any]:
        path = self._proposal_path
        if not path.is_file():
            return {"counter": 0, "proposals": [], "rejections": []}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"counter": 0, "proposals": [], "rejections": []}
        data.setdefault("counter", 0)
        data.setdefault("proposals", [])
        data.setdefault("rejections", [])
        return data

    def _write_proposals(self, state: dict[str, Any]) -> None:
        atomic_write_json(self._proposal_path, state)


def store_from_request(request: Any) -> PlanStore:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        raise AgentError("server config has no data_dir", http_status=500, code="internal_error")
    return PlanStore(data_dir)


def _budget_amounts(budget: dict[str, Any] | None) -> tuple[int | None, int | None]:
    if not budget:
        return None, None
    goals = budget.get("savings_goals") or []
    purchases = budget.get("planned_purchases") or []
    if not goals and not purchases:
        return None, None
    cap = sum(int(item["amount"]) for item in goals if isinstance(item, dict) and type(item.get("amount")) is int)
    spent = sum(int(item["amount"]) for item in purchases if isinstance(item, dict) and type(item.get("amount")) is int)
    return cap, cap - spent


__all__ = [
    "BY_FORMATTED",
    "BY_HUMAN",
    "BY_WRITTEN",
    "DEFAULT_RESOLUTION",
    "FINE_BY",
    "PlanStore",
    "RESOLUTIONS",
    "UNIT_MINUTES",
    "express",
    "field_by",
    "field_text",
    "round_minutes",
    "store_from_request",
    "text_field",
]
