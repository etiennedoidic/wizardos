"""Who wrote a text field, and how to undo an agent edit.

``by`` is ``human``, ``llm_written``, or ``llm_formatted``. Stored
``agent`` is ``llm_written``. An agent edit is an ``llm_action``
``{id, at, target, field, before, after, by}``. Undo restores
``before`` unless the field has changed, which is HTTP 409.

Rejecting a step sets ``accepted`` false and remembers the normalized
title on the parent. Generators skip those titles.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from core.devdb import (
    ConflictError,
    DevDB,
    DevDBError,
    NotFoundError,
    atomic_write_json,
    error_body,
    open_from_request,
    optional_version,
    request_json,
)
from core.when_text import normalize_title

API_PREFIX = "/api"
ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/llm_actions"),
    ("POST", "/api/llm_actions"),
    ("POST", "/api/llm_actions/{id}/undo"),
    ("POST", "/api/tasks/{task_id}/steps"),
    ("PATCH", "/api/tasks/{task_id}/steps/{step_id}"),
    ("POST", "/api/tasks/{task_id}/steps/{step_id}/reject"),
)
_FIELDS = {"title", "notes", "when_text", "wait_text", "wait_for", "label"}


def register(router: Any) -> None:
    """Mount provenance, undo, and step-rejection routes."""

    handlers = {
        ("GET", "/api/llm_actions"): _handle_list,
        ("POST", "/api/llm_actions"): _handle_record,
        ("POST", "/api/llm_actions/{id}/undo"): _handle_undo,
        ("POST", "/api/tasks/{task_id}/steps"): _handle_add_steps,
        ("PATCH", "/api/tasks/{task_id}/steps/{step_id}"): _handle_step,
        ("POST", "/api/tasks/{task_id}/steps/{step_id}/reject"): _handle_reject,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def suggest_steps(task: dict[str, Any], proposed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop proposals whose normalized title was rejected on ``task``."""

    rejected = set(task.get("rejected_steps") or [])
    kept = []
    for step in proposed:
        title = step.get("title") if isinstance(step, dict) else None
        if not isinstance(title, str) or not title.strip():
            continue
        if normalize_title(title) in rejected:
            continue
        kept.append(step)
    return kept


def _handle_list(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        target = _query_first(request, "target")
        intake_id = _query_first(request, "intake_id")
        limit = _limit(_query_first(request, "limit"))
        with open_from_request(request) as db:
            actions = _read_actions(db)
        newest = sorted(actions, key=lambda item: int(item.get("id") or 0), reverse=True)
        matched = [item for item in newest if _listed(item, target, intake_id)]
        page = []
        for item in matched[:limit]:
            copy = dict(item)
            stored = str(item.get("target") or "")
            owner, _sep, _rest = stored.partition("/")
            copy["intake_id"] = owner
            page.append(copy)
        return {"actions": page, "limit": limit}
    except DevDBError as exc:
        return error_body(exc)


def _handle_record(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        intake_id = payload.get("intake_id")
        target = payload.get("target")
        field = payload.get("field")
        if not isinstance(intake_id, str) or not intake_id.strip():
            raise DevDBError("intake_id is required")
        if not isinstance(target, str) or not target.strip():
            raise DevDBError("target is required")
        if field not in _FIELDS:
            raise DevDBError("field is not a text field")
        if "after" not in payload or not isinstance(payload.get("after"), str):
            raise DevDBError("after must be a string")
        actor = _actor(payload.get("by"))
        base_version = optional_version(payload)
        with open_from_request(request) as db:
            intake = _load(db, intake_id.strip(), base_version)
            before = _read_field(intake, target.strip(), field)
            if before is None:
                raise NotFoundError("target not found")
            _write_field(intake, target.strip(), field, payload["after"], actor)
            saved = db.put_intake(intake_id.strip(), intake, intake.get("version"))
            action = _append_action(
                db,
                {
                    "target": f"{intake_id.strip()}/{target.strip()}",
                    "field": field,
                    "before": before,
                    "after": payload["after"],
                    "by": actor,
                },
            )
        return {"action": action, "intake": saved}
    except DevDBError as exc:
        return error_body(exc)


def _handle_undo(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        action_id = _positive(str((getattr(request, "params", None) or {}).get("id", "")), "llm action")
        with open_from_request(request) as db:
            action = _find_action(db, action_id)
            if action is None:
                raise NotFoundError("llm action not found")
            if _is_grimoire_action(action):
                return _undo_grimoire(db, action)
            intake_id, target = _split_target(action["target"])
            intake = _load(db, intake_id, None)
            current = _read_field(intake, target, action["field"])
            if current != action["after"]:
                raise ConflictError(
                    "target changed since",
                    base_version=intake.get("version"),
                    version=intake.get("version"),
                )
            _write_field(intake, target, action["field"], action["before"], "human")
            saved = db.put_intake(intake_id, intake, intake.get("version"))
        return {"action": action, "intake": saved}
    except DevDBError as exc:
        return error_body(exc)


def _handle_add_steps(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        task_id = _positive(str((getattr(request, "params", None) or {}).get("task_id", "")), "task")
        proposed = payload.get("steps")
        if not isinstance(proposed, list):
            raise DevDBError("steps must be a list")
        actor = _actor(payload.get("by"))
        base_version = optional_version(payload)
        with open_from_request(request) as db:
            intake, task = _task(db, task_id, payload.get("intake_id"))
            if base_version is not None and base_version != intake.get("version"):
                raise ConflictError(
                    f"base_version {base_version} != current {intake.get('version')}",
                    base_version=base_version,
                    version=intake.get("version"),
                )
            kept = suggest_steps(task, [step for step in proposed if isinstance(step, dict)])
            skipped = len([step for step in proposed if isinstance(step, dict)]) - len(kept)
            for step in kept:
                step = dict(step)
                step["by"] = actor
                step["accepted"] = True
                step["parent_id"] = task_id
                step.setdefault("type", "work")
                if step.get("minutes") is not None and step.get("est_minutes") is None:
                    step["est_minutes"] = step["minutes"]
                if "title" not in step:
                    raise DevDBError("step title is required")
                intake["tasks"].append(step)
            saved = db.put_intake(str(intake["id"]), intake, intake.get("version"))
        return {"added": len(kept), "skipped": skipped, "intake": saved}
    except DevDBError as exc:
        return error_body(exc)


def _handle_step(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        return _reject_or_update(request, payload, reject=_wants_reject(payload))
    except DevDBError as exc:
        return error_body(exc)


def _handle_reject(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = {}
        if getattr(request, "body", None):
            payload = request_json(request)
        return _reject_or_update(request, payload, reject=True)
    except DevDBError as exc:
        return error_body(exc)


def _reject_or_update(request: Any, payload: dict[str, Any], *, reject: bool) -> dict[str, Any]:
    params = getattr(request, "params", None) or {}
    task_id = _positive(str(params.get("task_id", "")), "task")
    step_id = _positive(str(params.get("step_id", "")), "step")
    editing = any(key in payload for key in ("done", "title", "minutes"))
    if editing and "base_version" not in payload:
        raise DevDBError("base_version is required")
    base_version = optional_version(payload)
    with open_from_request(request) as db:
        intake, parent = _task(db, task_id, payload.get("intake_id"))
        if base_version is not None and base_version != intake.get("version"):
            raise ConflictError(
                f"base_version {base_version} != current {intake.get('version')}",
                base_version=base_version,
                version=intake.get("version"),
            )
        step = next((item for item in intake.get("tasks") or [] if int(item.get("id") or 0) == step_id), None)
        if step is None or int(step.get("parent_id") or 0) != task_id:
            raise NotFoundError("step not found")
        if reject or payload.get("accepted") is False or payload.get("rejected") is True:
            step["accepted"] = False
            signature = normalize_title(str(step.get("title") or ""))
            rejected = list(parent.get("rejected_steps") or [])
            if signature and signature not in rejected:
                rejected.append(signature)
            parent["rejected_steps"] = rejected
        elif payload.get("accepted") is True:
            step["accepted"] = True
        _apply_step_edit(step, payload)
        saved = db.put_intake(str(intake["id"]), intake, intake.get("version"))
    fresh = next(item for item in saved["tasks"] if int(item["id"]) == step_id)
    return {"step": fresh, "rejected_steps": parent.get("rejected_steps") or [], "intake": saved}


def _wants_reject(payload: dict[str, Any]) -> bool:
    return payload.get("accepted") is False or payload.get("rejected") is True


def _apply_step_edit(step: dict[str, Any], payload: dict[str, Any]) -> None:
    """Apply ``done``, ``title``, and ``minutes``. A title edit is human unless ``by`` is set."""

    if "title" in payload:
        title = payload.get("title")
        if not isinstance(title, str) or not title.strip():
            raise DevDBError("title must be a string")
        step["title"] = title.strip()
        step["by"] = _actor(payload.get("by")) if "by" in payload else "human"
    elif "by" in payload:
        step["by"] = _actor(payload.get("by"))
    if "minutes" in payload:
        minutes = payload.get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise DevDBError("minutes must be a non-negative integer")
        step["minutes"] = minutes
        step["est_minutes"] = minutes
    if "done" in payload:
        if type(payload.get("done")) is not bool:
            raise DevDBError("done must be true or false")
        step["done"] = payload["done"]


def _listed(item: dict[str, Any], target: str | None, intake_id: str | None) -> bool:
    stored = str(item.get("target") or "")
    owner, _sep, rest = stored.partition("/")
    if intake_id is not None and owner != intake_id:
        return False
    if target is None:
        return True
    return stored == target or rest == target


def _limit(value: str | None) -> int:
    if value is None:
        return 50
    if not value.isdigit() or int(value) < 1:
        raise DevDBError("limit must be a positive integer")
    return int(value)


def _query_first(request: Any, name: str) -> str | None:
    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str):
        values = [values]
    if not values:
        return None
    text = str(values[0]).strip()
    return text or None


def _load(db: DevDB, intake_id: str, base_version: int | None) -> dict[str, Any]:
    intake = db.get_intake(intake_id)
    if intake is None:
        raise NotFoundError("intake not found")
    if base_version is not None and base_version != intake.get("version"):
        raise ConflictError(
            f"base_version {base_version} != current {intake.get('version')}",
            base_version=base_version,
            version=intake.get("version"),
        )
    return intake


def _task(db: DevDB, task_id: int, intake_id: object) -> tuple[dict[str, Any], dict[str, Any]]:
    if isinstance(intake_id, str) and intake_id.strip():
        docs = [db.get_intake(intake_id.strip())]
    else:
        docs = []
        folder = db.data_dir / "intakes"
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                docs.append(db.get_intake(path.stem))
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        for task in doc.get("tasks") or []:
            if isinstance(task, dict) and int(task.get("id") or 0) == task_id and not task.get("parent_id"):
                return doc, task
    raise NotFoundError("task not found")


def _read_field(intake: dict[str, Any], target: str, field: str) -> str | None:
    owner = _owner(intake, target)
    if owner is None or field not in owner:
        return None
    value = owner.get(field)
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    return value


def _write_field(intake: dict[str, Any], target: str, field: str, value: str, actor: str) -> None:
    owner = _owner(intake, target)
    if owner is None:
        raise NotFoundError("target not found")
    owner[field] = value
    owner["by"] = actor


def _owner(intake: dict[str, Any], target: str) -> dict[str, Any] | None:
    parts = [piece for piece in target.split("/") if piece]
    if len(parts) == 2 and parts[0] == "tasks":
        task_id = int(parts[1]) if parts[1].isdigit() else None
        if task_id is None:
            return None
        return next((task for task in intake.get("tasks") or [] if int(task.get("id") or 0) == task_id), None)
    if len(parts) == 4 and parts[0] == "tasks" and parts[2] == "steps":
        step_id = int(parts[3]) if parts[3].isdigit() else None
        if step_id is None:
            return None
        return next((task for task in intake.get("tasks") or [] if int(task.get("id") or 0) == step_id), None)
    if len(parts) == 2 and parts[0] == "commitments":
        commitment_id = int(parts[1]) if parts[1].isdigit() else None
        if commitment_id is None:
            return None
        return next(
            (item for item in intake.get("commitments") or [] if int(item.get("id") or 0) == commitment_id),
            None,
        )
    return None


def append_action(db: DevDB, raw: dict[str, Any]) -> dict[str, Any]:
    """Append one ledger row. Extra keys such as ``kind`` are kept."""

    return _append_action(db, raw)


def read_actions(db: DevDB) -> list[dict[str, Any]]:
    return _read_actions(db)


def write_actions(db: DevDB, actions: list[dict[str, Any]]) -> None:
    atomic_write_json(db.data_dir / "llm_actions.json", actions)


def _append_action(db: DevDB, raw: dict[str, Any]) -> dict[str, Any]:
    actions = _read_actions(db)
    action_id = 1 + max((int(item["id"]) for item in actions), default=0)
    action = {
        "id": action_id,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target": raw["target"],
        "field": raw["field"],
        "before": raw["before"],
        "after": raw["after"],
        "by": raw["by"],
    }
    for key, value in raw.items():
        if key not in action:
            action[key] = value
    actions.append(action)
    atomic_write_json(db.data_dir / "llm_actions.json", actions)
    return action


def _is_grimoire_action(action: dict[str, Any]) -> bool:
    if action.get("kind") == "grimoire_filing":
        return True
    target = str(action.get("target") or "")
    return target.startswith("grimoire/")


def _undo_grimoire(db: DevDB, action: dict[str, Any]) -> dict[str, Any]:
    from core.scarab_api import undo_filing

    result = undo_filing(db.data_dir, action)
    actions = _read_actions(db)
    for item in actions:
        if int(item.get("id") or 0) == int(action["id"]):
            item["undone"] = True
            action = item
    write_actions(db, actions)
    result["action"] = action
    return result


def _find_action(db: DevDB, action_id: int) -> dict[str, Any] | None:
    return next((item for item in _read_actions(db) if int(item["id"]) == action_id), None)


def _read_actions(db: DevDB) -> list[dict[str, Any]]:
    path = db.data_dir / "llm_actions.json"
    if not path.is_file():
        return []
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _split_target(target: str) -> tuple[str, str]:
    intake_id, _, rest = target.partition("/")
    if not intake_id or not rest:
        raise DevDBError("target is not valid")
    return intake_id, rest


def _actor(value: object) -> str:
    if value in (None, "human"):
        return "human"
    if value in {"agent", "llm_written"}:
        return "llm_written"
    if value == "llm_formatted":
        return "llm_formatted"
    raise DevDBError("by must be human, llm_written, or llm_formatted")


def _positive(value: str, label: str) -> int:
    if not value.isdigit() or int(value) < 1:
        raise NotFoundError(f"{label} not found")
    return int(value)


__all__ = ["API_PREFIX", "ROUTES", "append_action", "read_actions", "register", "suggest_steps", "write_actions"]
