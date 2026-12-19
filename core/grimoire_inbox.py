"""Grimoire inbox for intake brain-dumps.

``register(router)`` mounts:

* ``POST /api/grimoire/inbox`` — store ``Dump`` items as notes. Tasks in
  the same body are saved with ``source_note`` set to that note id, so
  the note stays the context for the task.
* ``GET /api/grimoire/inbox`` — notes and the tasks linked to them.
* ``POST /api/grimoire/export`` — write one Markdown chapter per category
  under ``grimoire/intake/<category-slug>.md``. Body may be
  ``{"intake_id": "<id>"}``. Intake saves already regenerate those files.

A Dump may name category ``Personal`` and list ``Chores``. Those names
are stored like any other category and list.

No model is called from this module. ``WOS_AI=off`` changes nothing
here. When ``core.scroll_suggest`` can be imported, ``POST`` passes the
stored note bundle to ``core.scroll_suggest.with_suggestions`` and
returns that result. This route is still registered only once. This
module does not import another component's store except the shared dev
database, and it does not listen on a port.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from core.devdb import (
    DevDB,
    DevDBError,
    error_body,
    open_from_request,
    request_json,
)

API_PREFIX = "/api/grimoire/inbox"

ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/grimoire/inbox"),
    ("GET", "/api/grimoire/inbox"),
    ("POST", "/api/grimoire/export"),
)


def register(router: Any) -> None:
    """Mount the inbox with ``router.add(method, pattern, handler)``."""

    handlers = {
        ("POST", "/api/grimoire/inbox"): _handle_post,
        ("GET", "/api/grimoire/inbox"): _handle_get,
        ("POST", "/api/grimoire/export"): _handle_export,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def store_dumps(db: DevDB, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Store one or more Dump items and any tasks nested on them."""

    intake_id = payload.get("intake_id") or payload.get("id")
    if not isinstance(intake_id, str) or not intake_id.strip():
        raise DevDBError("intake_id is required")
    intake_id = intake_id.strip()
    items = _dump_items(payload)
    db.ensure_intake(intake_id)
    notes = []
    for item in items:
        note_id = item.get("id")
        if note_id is None:
            note_id = db.next_note_id(intake_id)
        if not isinstance(note_id, str):
            raise DevDBError("id must be a string")
        note = db.add_note(
            note_id.strip(),
            intake_id=intake_id,
            kind=item.get("kind", "Dump"),
            text=str(item.get("text") or ""),
        )
        tasks = item.get("tasks") or []
        if tasks:
            _add_linked_tasks(db, intake_id, note["id"], tasks)
        if item.get("task_id") is not None:
            task_id = item.get("task_id")
            if type(task_id) is not int:
                raise DevDBError("task_id must be an integer")
            db.link_ref(intake_id, task_id, note["id"])
        stored = db.get_note(note["id"])
        if stored is None:
            raise DevDBError("note disappeared during save")
        notes.append(stored)
    return _bundle(notes)


def _handle_post(request: Any) -> tuple[int, dict[str, Any]] | dict[str, Any]:
    try:
        payload = request_json(request)
        with open_from_request(request) as db:
            bundle = store_dumps(db, payload)
            _mirror_inbox(db.data_dir, bundle)
        return (201, _attach_suggestions(bundle, payload))
    except DevDBError as exc:
        return error_body(exc)


def _attach_suggestions(bundle: dict[str, Any], payload: Mapping[str, Any]) -> dict[str, Any]:
    """Call Peon 4 when ``core.scroll_suggest`` is on the path.

    The import is deferred so this route stays the only registration of
    ``POST /api/grimoire/inbox``. A missing module leaves the stored
    bundle unchanged. ``with_suggestions`` receives the stored response,
    the note text, and a small context. It is expected not to raise.
    """

    try:
        import core.scroll_suggest as scroll_suggest
    except ImportError:
        return bundle
    hook = getattr(scroll_suggest, "with_suggestions", None)
    if not callable(hook):
        return bundle
    notes = [note for note in bundle.get("notes") or [] if isinstance(note, dict)]
    text = "\n".join(note.get("text") or "" for note in notes if isinstance(note.get("text"), str))
    if not text and isinstance(payload.get("text"), str):
        text = payload["text"]
    note_id = notes[0].get("id") if notes else None
    intake_id = payload.get("intake_id") or payload.get("id")
    context = {
        "intake_id": intake_id.strip() if isinstance(intake_id, str) else None,
        "note_id": note_id,
        "notes": notes,
    }
    suggested = hook(bundle, text, context)
    if not isinstance(suggested, dict):
        return bundle
    return suggested


def _handle_export(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        body = getattr(request, "body", b"") or b""
        payload = request_json(request) if body else {}
        intake_id = payload.get("intake_id")
        if intake_id is not None and (not isinstance(intake_id, str) or not intake_id.strip()):
            raise DevDBError("intake_id must be a string")
        with open_from_request(request) as db:
            written = db.export_markdown(intake_id.strip() if isinstance(intake_id, str) else None)
        return {"files": [str(path) for path in written]}
    except DevDBError as exc:
        return error_body(exc)


def _handle_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        query = getattr(request, "query", None) or {}
        values = query.get("intake_id")
        intake_id = None
        if isinstance(values, str) and values.strip():
            intake_id = values.strip()
        elif isinstance(values, list) and values and str(values[0]).strip():
            intake_id = str(values[0]).strip()
        with open_from_request(request) as db:
            notes = db.list_notes(intake_id)
        return _bundle(notes)
    except DevDBError as exc:
        return error_body(exc)


def _add_linked_tasks(
    db: DevDB,
    intake_id: str,
    note_id: str,
    tasks: Any,
) -> None:
    if isinstance(tasks, (str, bytes)) or not isinstance(tasks, list):
        raise DevDBError("tasks must be a list")
    groups: dict[tuple[str, str] | None, list[dict[str, Any]]] = {}
    order: list[tuple[str, str] | None] = []
    for raw in tasks:
        if not isinstance(raw, Mapping):
            raise DevDBError("task must be an object")
        task = dict(raw)
        task["source_note"] = note_id
        category = task.get("category")
        task_list = task.get("list")
        if category is None and task_list is None:
            key = None
        else:
            if not isinstance(category, str) or not category.strip():
                raise DevDBError("task category is required when list is set")
            if not isinstance(task_list, str) or not task_list.strip():
                raise DevDBError("task list is required when category is set")
            key = (category.strip(), task_list.strip())
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(task)
    for key in order:
        if key is None:
            db.add_tasks(
                intake_id,
                groups[key],
                category_id=None,
                list_id=None,
                source_note=note_id,
            )
            continue
        category_id, list_id = db.ensure_list(intake_id, key[0], key[1])
        db.add_tasks(
            intake_id,
            groups[key],
            category_id=category_id,
            list_id=list_id,
            source_note=note_id,
        )


def _dump_items(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if "items" in payload:
        items = payload["items"]
        if isinstance(items, (str, bytes)) or not isinstance(items, list) or not items:
            raise DevDBError("items must be a non-empty list")
    elif "text" in payload:
        items = [payload]
    else:
        raise DevDBError("items or text is required")
    cleaned: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise DevDBError("dump item must be an object")
        kind = item.get("kind", "Dump")
        if not isinstance(kind, str) or kind.strip().casefold() != "dump":
            raise DevDBError("kind must be Dump")
        if not isinstance(item.get("text"), str) or not str(item.get("text")).strip():
            raise DevDBError("text is empty")
        cleaned.append(item)
    return cleaned


def _mirror_inbox(data_dir: Any, bundle: Mapping[str, Any]) -> None:
    """Copy stored Dump notes into ``<user>/inbox/`` as verbatim files."""

    from core.grimoire_store import GrimoireStore

    store = GrimoireStore.open(data_dir)
    for note in bundle.get("notes") or []:
        if not isinstance(note, dict):
            continue
        text = note.get("text")
        note_id = note.get("id")
        if isinstance(text, str) and text.strip() and isinstance(note_id, str):
            store.write_inbox(text, note_id=note_id, created=note.get("created") if isinstance(note.get("created"), str) else None)


def _bundle(notes: list[dict[str, Any]]) -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    seen: set[int] = set()
    for note in notes:
        for task in note.get("tasks") or []:
            task_id = int(task["id"])
            if task_id in seen:
                continue
            seen.add(task_id)
            tasks.append(task)
    return {"notes": notes, "tasks": tasks}


__all__ = ["API_PREFIX", "ROUTES", "register", "store_dumps"]
