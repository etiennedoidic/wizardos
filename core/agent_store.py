"""Plan store for Seance agent actions.

Peon #3's dev database (``core.devdb``, branch ``peon3/devdb`` at
``55a9bbb``, PR #27) is not on this branch, and ``peon3/schedule`` was
not on the remote when this module was written. Callers talk to
:class:`PlanStore`. :func:`open_store` uses a JSON file under
``<data>/seance-agent/state.json``.

When ``core.devdb.DevDB`` can be imported, the same object projects each
intake into the ``wizardos/intake@1`` document Peon #3 already stores
(tasks, notes, categories, plan items). Fine provenance
(``user``, ``llm_written``, ``llm_formatted``) stays in this file.
The projection writes Peon #3's coarser ``by`` (``human`` or ``agent``),
because ``core.devdb`` rejects any other value today. ``llm_action``
rows, rejected step titles, proposals, and ``resolution`` stay in this
file until ``peon3/schedule`` has tables for them.

Work-time units match the estimate spell on ``peon3/devdb``
(``spells/estimate-task-duration``): a day is 8 hours and a week is
7 of those days. A month is 4 such weeks. That month length is an
assumption; the spell does not define one.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.seance_llm import AgentError, public_text

LOG = logging.getLogger(__name__)

SCHEMA = "wizardos/intake@1"
RESOLUTIONS = ("minute", "hour", "day", "week", "month")
DEFAULT_RESOLUTION = "minute"

# Work minutes. See the module docstring.
UNIT_MINUTES = {
    "minute": 1,
    "hour": 60,
    "day": 8 * 60,
    "week": 7 * 8 * 60,
    "month": 4 * 7 * 8 * 60,
}

BY_USER = "user"
BY_WRITTEN = "llm_written"
BY_FORMATTED = "llm_formatted"
FINE_BY = (BY_USER, BY_WRITTEN, BY_FORMATTED)
COARSE_BY = {
    BY_USER: "human",
    "human": "human",
    BY_WRITTEN: "agent",
    BY_FORMATTED: "agent",
    "agent": "agent",
}

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


def directory_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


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


def field_by(value: object, default: str = BY_USER) -> str:
    if isinstance(value, Mapping) and value.get("by") in FINE_BY:
        return str(value["by"])
    return default


def coarse_by(value: object) -> str:
    """Map fine provenance onto Peon #3's ``human`` / ``agent`` check."""

    if isinstance(value, str) and value in COARSE_BY:
        return COARSE_BY[value]
    return "human"


def fine_by(value: object) -> str:
    """Read the finest provenance a record carries.

    ``user`` / ``llm_written`` / ``llm_formatted`` win. Peon #3's ``agent``
    is treated as ``llm_written`` and ``human`` as ``user`` until
    ``peon3/schedule`` stores the finer values.
    """

    if isinstance(value, Mapping):
        for key in ("title_by", "text_by", "by"):
            found = value.get(key)
            if found in FINE_BY:
                return str(found)
        if value.get("by") == "agent":
            return BY_WRITTEN
        return BY_USER
    if value in FINE_BY:
        return str(value)
    if value == "agent":
        return BY_WRITTEN
    return BY_USER


def normalize_title(text: str) -> str:
    chars: list[str] = []
    for char in text.casefold():
        chars.append(char if char.isalnum() or char.isspace() else " ")
    return " ".join("".join(chars).split())


def empty_intake(intake_id: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "id": intake_id,
        "session": intake_id,
        "version": 1,
        "resolution": DEFAULT_RESOLUTION,
        "start": None,
        "hours_per_week": 20,
        "blocked_dates": [],
        "budget": {"amount": None, "currency": "USD"},
        "categories": [],
        "tasks": [],
        "notes": [],
        "plan_items": [],
        "rejections": [],
    }


def project_intake(doc: Mapping[str, Any]) -> dict[str, Any]:
    """Return a ``wizardos/intake@1`` body whose ``by`` values DevDB accepts.

    Fine provenance is copied to ``title_by`` / ``text_by``. Current
    ``core.devdb`` drops those keys. The sidecar file keeps them.
    """

    categories = []
    for category in doc.get("categories") or []:
        if not isinstance(category, Mapping):
            continue
        goals = []
        lists = []
        for goal in category.get("goals") or []:
            if not isinstance(goal, Mapping):
                continue
            actor = coarse_by(fine_by(goal))
            listed = {
                "id": int(goal["id"]),
                "name": str(goal.get("name") or ""),
                "rank": int(goal.get("rank") or 1),
                "by": actor,
                "title_by": fine_by(goal),
            }
            lists.append(listed)
            goals.append(dict(listed))
        categories.append(
            {
                "id": int(category["id"]),
                "name": str(category.get("name") or ""),
                "rank": int(category.get("rank") or 1),
                "plan": str(doc.get("id") or ""),
                "by": coarse_by(fine_by(category)),
                "title_by": fine_by(category),
                "goals": goals,
                "lists": lists,
            }
        )
    tasks = []
    for task in doc.get("tasks") or []:
        if not isinstance(task, Mapping):
            continue
        actor = fine_by(task)
        projected = {
            "id": int(task["id"]),
            "title": str(task.get("title") or ""),
            "type": task.get("type") or "work",
            "by": coarse_by(actor),
            "title_by": actor,
            "parent_id": task.get("parent_id"),
            "category_id": task.get("category_id"),
            "goal_id": task.get("goal_id"),
            "list_id": task.get("list_id") if task.get("list_id") is not None else task.get("goal_id"),
            "category": task.get("category"),
            "list": task.get("list"),
            "est_minutes": task.get("est_minutes"),
            "minutes": task.get("minutes", task.get("est_minutes")),
            "est_source": task.get("est_source"),
            "sprint_days": task.get("sprint_days"),
            "cost": task.get("cost", 0),
            "notes": task.get("notes") if isinstance(task.get("notes"), str) else "",
            "source_note": task.get("source_note"),
            "refs": list(task.get("refs") or []),
            "depends_on": list(task.get("depends_on") or []),
        }
        tasks.append(projected)
    notes = []
    for note in doc.get("notes") or []:
        if not isinstance(note, Mapping):
            continue
        text = note.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        notes.append(
            {
                "id": str(note["id"]),
                "version": int(note.get("version") or 1),
                "kind": "Dump",
                "text": text,
                "by": coarse_by(fine_by(note)),
                "text_by": fine_by(note),
                "created": note.get("created"),
            }
        )
    plan_items = []
    for item in doc.get("plan_items") or []:
        if not isinstance(item, Mapping):
            continue
        plan_items.append(_project_plan_item(doc, item))
    body: dict[str, Any] = {
        "schema": SCHEMA,
        "id": doc.get("id"),
        "by": "human",
        "resolution": doc.get("resolution") if doc.get("resolution") in RESOLUTIONS else DEFAULT_RESOLUTION,
        "categories": categories,
        "tasks": tasks,
        "notes": notes,
        "plan_items": plan_items,
        "hours_per_week": doc.get("hours_per_week") if doc.get("hours_per_week") is not None else 20,
        "blocked_dates": list(doc.get("blocked_dates") or []),
    }
    if isinstance(doc.get("start"), str):
        body["start"] = doc["start"]
    return body


def _project_plan_item(doc: Mapping[str, Any], item: Mapping[str, Any]) -> dict[str, Any]:
    actor = fine_by(item)
    return {
        "id": int(item["id"]),
        "version": int(item.get("version") or 1),
        "intake_id": doc.get("id"),
        "task_id": item.get("task_id"),
        "title": str(item.get("title") or ""),
        "type": item.get("type") or "work",
        "start": item.get("start"),
        "end": item.get("end"),
        "hours": item.get("hours") if isinstance(item.get("hours"), (int, float)) else 0,
        "done": bool(item.get("done")),
        "rank": int(item.get("rank") or 1),
        "notes": item.get("notes") if isinstance(item.get("notes"), str) else "",
        "wait": bool(item.get("wait")),
        "category": item.get("category") if isinstance(item.get("category"), str) else "",
        "list": item.get("list") if isinstance(item.get("list"), str) else "",
        "source_note": item.get("source_note"),
        "refs": list(item.get("refs") or []),
        "category_rank": int(item.get("category_rank") or 1),
        "goal_rank": int(item.get("goal_rank") or 1),
        "depends_on": list(item.get("depends_on") or []),
        "by": coarse_by(actor),
        "title_by": actor,
        "cost": item.get("cost") if type(item.get("cost")) is int else 0,
    }


def import_intake(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Read a DevDB intake into the file shape, keeping the finest ``by``."""

    intake_id = str(raw.get("id") or raw.get("session") or "intake")
    doc = empty_intake(intake_id)
    if raw.get("resolution") in RESOLUTIONS:
        doc["resolution"] = raw["resolution"]
    if isinstance(raw.get("start"), str):
        doc["start"] = raw["start"]
    hours = raw.get("hours_per_week")
    if isinstance(hours, (int, float)) and not isinstance(hours, bool):
        doc["hours_per_week"] = float(hours)
    blocked = raw.get("blocked_dates")
    if isinstance(blocked, list):
        doc["blocked_dates"] = [item for item in blocked if isinstance(item, str)]
    categories = []
    for category in raw.get("categories") or []:
        if not isinstance(category, Mapping):
            continue
        goals = []
        source = category.get("lists") or category.get("goals") or []
        for goal in source:
            if isinstance(goal, str):
                goals.append(
                    {
                        "id": len(goals) + 1,
                        "name": goal,
                        "rank": len(goals) + 1,
                        "by": BY_USER,
                    }
                )
                continue
            if not isinstance(goal, Mapping) or not isinstance(goal.get("name"), str):
                continue
            goals.append(
                {
                    "id": int(goal.get("id") or len(goals) + 1),
                    "name": goal["name"],
                    "rank": int(goal.get("rank") or len(goals) + 1),
                    "by": fine_by(goal),
                }
            )
        categories.append(
            {
                "id": int(category.get("id") or len(categories) + 1),
                "name": str(category.get("name") or ""),
                "rank": int(category.get("rank") or len(categories) + 1),
                "by": fine_by(category),
                "goals": goals,
            }
        )
    doc["categories"] = categories
    tasks = []
    for task in raw.get("tasks") or []:
        if not isinstance(task, Mapping) or "id" not in task:
            continue
        copied = dict(task)
        copied["by"] = fine_by(task)
        tasks.append(copied)
    doc["tasks"] = tasks
    notes = []
    for note in raw.get("notes") or []:
        if not isinstance(note, Mapping) or not isinstance(note.get("text"), str):
            continue
        copied = dict(note)
        copied["by"] = fine_by(note)
        notes.append(copied)
    doc["notes"] = notes
    items = []
    for item in raw.get("plan_items") or []:
        if not isinstance(item, Mapping) or "id" not in item:
            continue
        copied = dict(item)
        copied["by"] = fine_by(item)
        items.append(copied)
    doc["plan_items"] = items
    doc["version"] = int(raw.get("version") or 1)
    return doc


class PlanStore:
    """File store plus an optional DevDB projection.

    The file is authoritative for fine provenance, rejections, proposals,
    and ``llm_action`` rows. DevDB, when attached, receives the coarse
    projection after each save. A projection error is logged and does not
    undo the file write.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "seance-agent" / "state.json"
        self._db: Any = None

    def attach_devdb(self, db: Any) -> None:
        """Project later saves through ``db.put_intake``."""

        self._db = db

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {
                "intakes": {},
                "actions": [],
                "proposals": {},
                "counters": {"task": 1, "note": 1, "item": 1, "action": 1, "goal": 1, "category": 1, "proposal": 1},
            }
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload.setdefault("intakes", {})
        payload.setdefault("actions", [])
        payload.setdefault("proposals", {})
        payload.setdefault(
            "counters",
            {"task": 1, "note": 1, "item": 1, "action": 1, "goal": 1, "category": 1, "proposal": 1},
        )
        return payload

    def _save(self, state: dict[str, Any]) -> None:
        state.pop("_imported", None)
        raw = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
        atomic_write(self.path, raw)
        self._project(state)

    def _save_if_imported(self, state: dict[str, Any]) -> None:
        if state.pop("_imported", False):
            self._save(state)

    def _project(self, state: Mapping[str, Any]) -> None:
        db = self._db
        if db is None:
            return
        try:
            for intake_id, doc in (state.get("intakes") or {}).items():
                if not isinstance(doc, Mapping):
                    continue
                projected = project_intake(doc)
                current = db.get_intake(intake_id)
                base = None if current is None else int(current.get("version") or 1)
                db.put_intake(intake_id, projected, base)
        except Exception as exc:
            # The file write already succeeded. DevDB is a mirror.
            LOG.error("devdb projection failed: %s", public_text(str(exc), ()))

    def _mutate(self, fn) -> Any:
        with directory_lock(self.path):
            state = self._load()
            result = fn(state)
            self._save(state)
            return result

    def _intake(self, state: dict[str, Any], intake_id: str, *, create: bool) -> dict[str, Any] | None:
        intakes = state["intakes"]
        doc = intakes.get(intake_id)
        if doc is None and self._db is not None:
            try:
                raw = self._db.get_intake(intake_id)
            except Exception:
                raw = None
            if isinstance(raw, Mapping):
                doc = import_intake(raw)
                intakes[intake_id] = doc
                state["_imported"] = True
        if doc is None and create:
            doc = empty_intake(intake_id)
            intakes[intake_id] = doc
        return doc

    def ensure_intake(self, intake_id: str, **fields: Any) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            _apply_schedule(doc, fields)
            return _public_schedule(doc)

        return self._mutate(op)

    def schedule(self, intake_id: str) -> dict[str, Any]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                doc = empty_intake(intake_id)
            else:
                self._save_if_imported(state)
            return _public_schedule(doc)

    def resolution(self, intake_id: str) -> str:
        return str(self.schedule(intake_id)["resolution"])

    def add_goal(
        self,
        intake_id: str,
        name: str,
        *,
        category: str = "Personal",
        rank: int = 1,
        by: str = BY_USER,
    ) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            return _add_goal(state, doc, name, category=category, rank=rank, by=by)

        return self._mutate(op)

    def list_goals(self, intake_id: str) -> list[dict[str, Any]]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return []
            self._save_if_imported(state)
            return _list_goals(doc)

    def add_note(
        self,
        intake_id: str,
        text: str,
        *,
        note_id: str | None = None,
        kind: str = "Dump",
        by: str = BY_USER,
    ) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            return _add_note(state, doc, text, note_id=note_id, kind=kind, by=by)

        return self._mutate(op)

    def append_note(self, intake_id: str, note_id: str, text: str) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
            note = _find_note(doc, note_id)
            if note is None:
                raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
            note["text"] = note["text"].rstrip() + "\n\n" + text
            note["version"] = int(note.get("version") or 1) + 1
            return dict(note)

        return self._mutate(op)

    def list_notes(self, intake_id: str) -> list[dict[str, Any]]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return []
            self._save_if_imported(state)
            return [dict(note) for note in doc["notes"]]

    def get_note(self, note_id: str) -> dict[str, Any] | None:
        with directory_lock(self.path):
            state = self._load()
            for doc in state["intakes"].values():
                found = _find_note(doc, note_id)
                if found is not None:
                    return dict(found)
            if self._db is not None:
                try:
                    raw = self._db.get_note(note_id)
                except Exception:
                    raw = None
                if isinstance(raw, Mapping):
                    copied = dict(raw)
                    copied["by"] = fine_by(raw)
                    return copied
            return None

    def add_task(self, intake_id: str, task: Mapping[str, Any]) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            return _add_task(state, doc, task)

        return self._mutate(op)

    def get_task(self, intake_id: str, task_id: int) -> dict[str, Any] | None:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return None
            self._save_if_imported(state)
            found = _find_task(doc, task_id)
            return dict(found) if found is not None else None

    def list_tasks(self, intake_id: str) -> list[dict[str, Any]]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return []
            self._save_if_imported(state)
            return [dict(task) for task in doc["tasks"]]

    def child_steps(self, intake_id: str, task_id: int) -> list[dict[str, Any]]:
        return [
            task
            for task in self.list_tasks(intake_id)
            if task.get("parent_id") == task_id
        ]

    def replace_tasks(self, intake_id: str, tasks: list[dict[str, Any]]) -> None:
        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            doc["tasks"] = tasks
            doc["version"] = int(doc.get("version") or 1) + 1

        self._mutate(op)

    def rejections(self, intake_id: str, task_key: str) -> list[str]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return []
            self._save_if_imported(state)
            return [
                str(item["title"])
                for item in doc["rejections"]
                if str(item.get("task_key")) == task_key
            ]

    def add_rejections(self, intake_id: str, task_key: str, titles: list[str]) -> None:
        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            have = {
                normalize_title(str(item["title"]))
                for item in doc["rejections"]
                if str(item.get("task_key")) == task_key
            }
            for title in titles:
                if normalize_title(title) in have:
                    continue
                doc["rejections"].append({"task_key": task_key, "title": title})
                have.add(normalize_title(title))

        self._mutate(op)

    def remove_rejections(self, intake_id: str, task_key: str, titles: list[str]) -> None:
        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return
            banned = {normalize_title(title) for title in titles}
            doc["rejections"] = [
                item
                for item in doc["rejections"]
                if not (
                    str(item.get("task_key")) == task_key
                    and normalize_title(str(item.get("title") or "")) in banned
                )
            ]

        self._mutate(op)

    def add_plan_items(self, intake_id: str, items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        def op(state: dict[str, Any]) -> list[dict[str, Any]]:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            stored = []
            for item in items:
                record = _plan_item(state, doc, item)
                doc["plan_items"].append(record)
                stored.append(dict(record))
            doc["version"] = int(doc.get("version") or 1) + 1
            return stored

        return self._mutate(op)

    def delete_plan_items(self, intake_id: str, ids: list[int]) -> None:
        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return
            banned = set(ids)
            doc["plan_items"] = [item for item in doc["plan_items"] if int(item["id"]) not in banned]

        self._mutate(op)

    def list_plan_items(self, intake_id: str) -> list[dict[str, Any]]:
        with directory_lock(self.path):
            state = self._load()
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return []
            self._save_if_imported(state)
            return [dict(item) for item in doc["plan_items"]]

    def save_proposal(self, proposal: Mapping[str, Any]) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            record = dict(proposal)
            proposal_id = record.get("id") or record.get("proposal_id")
            if not isinstance(proposal_id, str) or not proposal_id:
                raise AgentError("proposal id is missing", http_status=500, code="internal_error")
            record["id"] = proposal_id
            record["proposal_id"] = proposal_id
            state["proposals"][proposal_id] = record
            return record

        return self._mutate(op)

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with directory_lock(self.path):
            state = self._load()
            found = state["proposals"].get(proposal_id)
            return dict(found) if isinstance(found, dict) else None

    def mark_proposal(self, proposal_id: str, status: str) -> None:
        def op(state: dict[str, Any]) -> None:
            found = state["proposals"].get(proposal_id)
            if isinstance(found, dict):
                found["status"] = status

        self._mutate(op)

    def log_action(self, action: Mapping[str, Any]) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            record = dict(action)
            if "id" not in record:
                record["id"] = _next(state, "action", "act")
            record.setdefault("kind", "llm_action")
            record.setdefault("at", now_stamp())
            record.setdefault("undone", False)
            state["actions"].append(record)
            return dict(record)

        return self._mutate(op)

    def get_action(self, action_id: str) -> dict[str, Any] | None:
        with directory_lock(self.path):
            state = self._load()
            for action in state["actions"]:
                if str(action.get("id")) == action_id:
                    return dict(action)
            return None

    def mark_action_undone(self, action_id: str) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            for action in state["actions"]:
                if str(action.get("id")) == action_id:
                    action["undone"] = True
                    return dict(action)
            raise AgentError(f"action {action_id} was not found", http_status=404, code="not_found")

        return self._mutate(op)

    def patch_task(self, intake_id: str, task_id: int, **fields: Any) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                raise AgentError(f"task {task_id} was not found", http_status=404, code="not_found")
            task = _find_task(doc, task_id)
            if task is None:
                raise AgentError(f"task {task_id} was not found", http_status=404, code="not_found")
            for key, value in fields.items():
                task[key] = value
            return dict(task)

        return self._mutate(op)

    def delete_tasks(self, intake_id: str, ids: list[int]) -> None:
        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                return
            banned = {int(task_id) for task_id in ids}
            doc["tasks"] = [task for task in doc["tasks"] if int(task["id"]) not in banned]

        self._mutate(op)

    def upsert_tasks(self, intake_id: str, tasks: list[Mapping[str, Any]]) -> None:
        """Insert tasks by id, or replace the stored row when that id exists."""

        def op(state: dict[str, Any]) -> None:
            doc = self._intake(state, intake_id, create=True)
            assert doc is not None
            by_id = {int(task["id"]): task for task in doc["tasks"]}
            ordered = list(doc["tasks"])
            for task in tasks:
                task_id = int(task["id"])
                if task_id in by_id:
                    by_id[task_id].clear()
                    by_id[task_id].update(dict(task))
                else:
                    record = dict(task)
                    ordered.append(record)
                    by_id[task_id] = record
            doc["tasks"] = ordered
            highest = max((int(task["id"]) for task in ordered), default=0)
            if int(state["counters"].get("task") or 1) <= highest:
                state["counters"]["task"] = highest + 1

        self._mutate(op)

    def set_note_text(self, intake_id: str, note_id: str, text: str, *, version: int | None = None) -> dict[str, Any]:
        def op(state: dict[str, Any]) -> dict[str, Any]:
            doc = self._intake(state, intake_id, create=False)
            if doc is None:
                raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
            note = _find_note(doc, note_id)
            if note is None:
                raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
            note["text"] = text
            note["version"] = int(version if version is not None else int(note.get("version") or 1))
            return dict(note)

        return self._mutate(op)

    def allocate(self, kind: str, prefix: str) -> str:
        def op(state: dict[str, Any]) -> str:
            return _next(state, kind, prefix)

        return self._mutate(op)


def _next(state: dict[str, Any], kind: str, prefix: str) -> str:
    counters = state["counters"]
    number = int(counters.get(kind) or 1)
    counters[kind] = number + 1
    return f"{prefix}-{number}"


def _apply_schedule(doc: dict[str, Any], fields: Mapping[str, Any]) -> None:
    if "resolution" in fields and fields["resolution"] in RESOLUTIONS:
        doc["resolution"] = fields["resolution"]
    if "start" in fields and (fields["start"] is None or isinstance(fields["start"], str)):
        doc["start"] = fields["start"]
    if "hours_per_week" in fields and isinstance(fields["hours_per_week"], (int, float)):
        doc["hours_per_week"] = float(fields["hours_per_week"])
    if "blocked_dates" in fields and isinstance(fields["blocked_dates"], list):
        doc["blocked_dates"] = [item for item in fields["blocked_dates"] if isinstance(item, str)]
    if "budget_amount" in fields:
        amount = fields["budget_amount"]
        if amount is None or type(amount) is int:
            doc["budget"]["amount"] = amount
    if "budget_currency" in fields and isinstance(fields["budget_currency"], str):
        doc["budget"]["currency"] = fields["budget_currency"]


def _public_schedule(doc: Mapping[str, Any]) -> dict[str, Any]:
    budget = doc.get("budget") if isinstance(doc.get("budget"), Mapping) else {}
    resolution = doc.get("resolution") if doc.get("resolution") in RESOLUTIONS else DEFAULT_RESOLUTION
    return {
        "id": doc.get("id"),
        "resolution": resolution,
        "start": doc.get("start"),
        "hours_per_week": doc.get("hours_per_week"),
        "blocked_dates": list(doc.get("blocked_dates") or []),
        "budget": {
            "amount": budget.get("amount"),
            "currency": budget.get("currency") or "USD",
        },
    }


def _add_goal(
    state: dict[str, Any],
    doc: dict[str, Any],
    name: str,
    *,
    category: str,
    rank: int,
    by: str,
) -> dict[str, Any]:
    cleaned = name.strip()
    if not cleaned:
        raise AgentError("goal name is empty", http_status=400, code="bad_request")
    cat = next((item for item in doc["categories"] if item["name"] == category), None)
    if cat is None:
        cat = {
            "id": int(_next(state, "category", "cat").split("-")[1]),
            "name": category,
            "rank": 1,
            "by": BY_USER,
            "goals": [],
        }
        doc["categories"].append(cat)
    found = next((item for item in cat["goals"] if item["name"] == cleaned), None)
    if found is not None:
        return dict(found)
    goal = {
        "id": int(_next(state, "goal", "goal").split("-")[1]),
        "name": cleaned,
        "rank": rank if rank >= 1 else 1,
        "by": by if by in FINE_BY else BY_USER,
    }
    cat["goals"].append(goal)
    return dict(goal)


def _list_goals(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    found = []
    for category in doc.get("categories") or []:
        for goal in category.get("goals") or []:
            row = dict(goal)
            row["category"] = category.get("name")
            row["category_id"] = category.get("id")
            found.append(row)
    return found


def _add_note(
    state: dict[str, Any],
    doc: dict[str, Any],
    text: str,
    *,
    note_id: str | None,
    kind: str,
    by: str,
) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        raise AgentError("text is empty", http_status=400, code="bad_request")
    if note_id is None:
        note_id = _next(state, "note", "dump")
    if any(note["id"] == note_id for note in doc["notes"]):
        raise AgentError(f"note {note_id} already exists", http_status=409, code="conflict")
    note = {
        "id": note_id,
        "version": 1,
        "kind": kind or "Dump",
        "text": text,
        "by": by if by in FINE_BY else BY_USER,
        "created": now_stamp(),
        "intake_id": doc["id"],
    }
    doc["notes"].append(note)
    doc["version"] = int(doc.get("version") or 1) + 1
    return dict(note)


def _find_note(doc: Mapping[str, Any], note_id: str) -> dict[str, Any] | None:
    for note in doc.get("notes") or []:
        if note.get("id") == note_id:
            return note
    return None


def _add_task(state: dict[str, Any], doc: dict[str, Any], task: Mapping[str, Any]) -> dict[str, Any]:
    title = field_text(task.get("title")) or field_text(task.get("name"))
    if not title:
        raise AgentError("title is empty", http_status=400, code="bad_request")
    if task.get("id") is None:
        task_id = int(_next(state, "task", "task").split("-")[1])
    else:
        task_id = int(task["id"])
    if any(int(item["id"]) == task_id for item in doc["tasks"]):
        raise AgentError(f"task {task_id} already exists", http_status=409, code="conflict")
    actor = task.get("by") if task.get("by") in FINE_BY else field_by(task.get("title"), BY_USER)
    record = {
        "id": task_id,
        "version": 1,
        "title": title,
        "type": task.get("type") or "work",
        "by": actor,
        "parent_id": task.get("parent_id"),
        "category_id": task.get("category_id"),
        "goal_id": task.get("goal_id"),
        "list_id": task.get("list_id", task.get("goal_id")),
        "category": task.get("category"),
        "list": task.get("list"),
        "est_minutes": task.get("est_minutes"),
        "minutes": task.get("minutes", task.get("est_minutes")),
        "est_source": task.get("est_source"),
        "sprint_days": task.get("sprint_days"),
        "cost": task.get("cost") if type(task.get("cost")) is int else 0,
        "notes": task.get("notes") if isinstance(task.get("notes"), str) else "",
        "source_note": task.get("source_note"),
        "refs": list(task.get("refs") or []),
        "depends_on": list(task.get("depends_on") or []),
        "status": task.get("status") or "open",
    }
    doc["tasks"].append(record)
    doc["version"] = int(doc.get("version") or 1) + 1
    return dict(record)


def _find_task(doc: Mapping[str, Any], task_id: int) -> dict[str, Any] | None:
    for task in doc.get("tasks") or []:
        if int(task.get("id")) == task_id:
            return task
    return None


def _plan_item(state: dict[str, Any], doc: Mapping[str, Any], item: Mapping[str, Any]) -> dict[str, Any]:
    if item.get("id") is None:
        item_id = int(_next(state, "item", "item").split("-")[1])
    else:
        item_id = int(item["id"])
    actor = item.get("by") if item.get("by") in FINE_BY else BY_WRITTEN
    title = field_text(item.get("title")) or str(item.get("title") or "")
    return {
        "id": item_id,
        "version": 1,
        "intake_id": doc.get("id"),
        "task_id": item.get("task_id"),
        "title": title,
        "type": item.get("type") or "work",
        "start": item.get("start"),
        "end": item.get("end"),
        "hours": item.get("hours") if isinstance(item.get("hours"), (int, float)) else 0,
        "done": False,
        "rank": int(item.get("rank") or 1),
        "notes": item.get("notes") if isinstance(item.get("notes"), str) else "",
        "wait": False,
        "category": item.get("category") if isinstance(item.get("category"), str) else "",
        "list": item.get("list") if isinstance(item.get("list"), str) else "",
        "source_note": item.get("source_note"),
        "refs": list(item.get("refs") or []),
        "category_rank": int(item.get("category_rank") or 1),
        "goal_rank": int(item.get("goal_rank") or 1),
        "depends_on": list(item.get("depends_on") or []),
        "by": actor,
        "cost": item.get("cost") if type(item.get("cost")) is int else 0,
    }


def open_store(data_dir: Path | None) -> PlanStore:
    """Open the file store, and attach DevDB when that module is installed."""

    if data_dir is None:
        raw = os.environ.get("WOS_DATA", "").strip()
        directory = Path(raw) if raw else Path.home() / "wos" / "data"
    else:
        directory = Path(data_dir)
    store = PlanStore(directory)
    try:
        import core.devdb as devdb
    except ImportError:
        devdb = None
    if devdb is not None and hasattr(devdb, "DevDB"):
        try:
            store.attach_devdb(devdb.DevDB.open(directory))
        except Exception:
            # DevDB is optional. The file store still serves this process.
            pass
    return store


def store_from_request(request: Any) -> PlanStore:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    return open_store(data_dir)


__all__ = [
    "BY_FORMATTED",
    "BY_USER",
    "BY_WRITTEN",
    "COARSE_BY",
    "DEFAULT_RESOLUTION",
    "FINE_BY",
    "RESOLUTIONS",
    "SCHEMA",
    "UNIT_MINUTES",
    "PlanStore",
    "coarse_by",
    "empty_intake",
    "express",
    "field_by",
    "field_text",
    "fine_by",
    "import_intake",
    "normalize_title",
    "open_store",
    "project_intake",
    "round_minutes",
    "store_from_request",
    "text_field",
]
