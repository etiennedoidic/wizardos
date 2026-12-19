"""Scarab proposal routing, thread, and the inbox batch hook.

``register(router)`` mounts:

* ``GET /api/scarab/proposals``
* ``POST /api/scarab/proposals/{id}/accept``
* ``POST /api/scarab/proposals/{id}/dismiss``
* ``GET /api/scarab/thread``
* ``POST /api/scarab/thread`` with ``{"text": "..."}``
* ``POST /api/scarab/run``

``POST /api/scarab/run`` imports ``core.scarab`` and calls
``run_batch(store, config)`` when that module is present. Otherwise a
deterministic rule-based fallback runs, including when ``WOS_AI=off``.
Deleting a note is always a proposal. Sensitive notes file quietly to
``<user>/pensieve/decisions/``.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timezone
from typing import Any

from core.devdb import DevDB, DevDBError, error_body, open_from_request, request_data_dir, request_json
from core.grimoire_store import CATEGORIES, GrimoireError, GrimoireStore, derive_title
from core.provenance import append_action
from core.scarab_store import ScarabError, ScarabNotFound, ScarabStore

API_PREFIX = "/api/scarab"
ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/scarab/proposals"),
    ("POST", "/api/scarab/proposals/{id}/accept"),
    ("POST", "/api/scarab/proposals/{id}/dismiss"),
    ("GET", "/api/scarab/thread"),
    ("POST", "/api/scarab/thread"),
    ("POST", "/api/scarab/run"),
)

_TODO_RE = re.compile(r"(?i)\b(todo|to-do|to do|need to|task:|- \[ \])\b")
_DATE_RE = re.compile(
    r"(?i)\b(\d{4}-\d{2}-\d{2}|schedule|appointment|deadline|on monday|on tuesday|"
    r"on wednesday|on thursday|on friday|on saturday|on sunday|january|february|"
    r"march|april|june|july|august|september|october|november|december)\b"
)
_DELETE_RE = re.compile(r"(?i)\b(please delete|delete this|remove this note|delete note)\b")
_SENSITIVE_RE = re.compile(
    r"(?i)(#private|#sensitive|#decision|\bprivate:|\bsensitive:|\bconfidential\b|"
    r"\bpensieve\b|\bdecision:|\bpassword\b|\bpasscode\b|\bssn\b|social security|"
    r"\bpersonal note\b|\bpersonal:)"
)
_FIND_RE = re.compile(r"(?i)^\s*find\s+(.+)$")
_REFILE_RE = re.compile(r"(?i)^\s*(?:refile|move)\s+(.+?)\s+to\s+(.+?)\s*$")
_CATEGORY_WORDS = {
    "Health": ("health", "doctor", "sleep", "workout", "clinic", "medicine"),
    "Career": ("career", "job", "interview", "resume", "office"),
    "Artwork": ("artwork", "art", "paint", "draw", "sketch", "canvas"),
    "Music": ("music", "song", "practice", "bass", "piano", "rehearsal"),
    "Business": ("business", "client", "invoice", "campaign", "pricing"),
    "Adventure": ("adventure", "travel", "trip", "hike", "flight"),
    "Personal": ("personal", "home", "chore", "family"),
}


def register(router: Any) -> None:
    """Mount Scarab proposal, thread, and run routes."""

    handlers = {
        ("GET", "/api/scarab/proposals"): _handle_list,
        ("POST", "/api/scarab/proposals/{id}/accept"): _handle_accept,
        ("POST", "/api/scarab/proposals/{id}/dismiss"): _handle_dismiss,
        ("GET", "/api/scarab/thread"): _handle_thread_get,
        ("POST", "/api/scarab/thread"): _handle_thread_post,
        ("POST", "/api/scarab/run"): _handle_run,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def run_fallback(store: GrimoireStore, config: dict[str, Any], scarab: ScarabStore, data_dir) -> dict[str, Any]:
    """Rule-based inbox pass used when ``core.scarab`` is absent or AI is off."""

    processed = []
    questions = []
    proposals = []
    quiet = []
    limit = config.get("batch_size")
    notes = store.inbox_notes()
    if type(limit) is int and limit > 0:
        notes = notes[:limit]
    for note in notes:
        result = _process_inbox_note(store, scarab, data_dir, note)
        processed.append(result)
        if result.get("proposal"):
            proposals.append(result["proposal"])
        if result.get("question"):
            questions.append(result["question"])
        if result.get("quiet"):
            quiet.append(result["note_id"])
    return {
        "mode": "fallback",
        "ai": os.environ.get("WOS_AI", ""),
        "processed": processed,
        "proposals": proposals,
        "questions": questions,
        "quiet": quiet,
        "config": config,
    }


def undo_filing(data_dir, action: dict[str, Any]) -> dict[str, Any]:
    """Restore the before snapshot of a Grimoire filing action."""

    store = GrimoireStore.open(data_dir)
    before = action.get("before")
    after = action.get("after")
    if not isinstance(before, dict):
        raise ScarabError("filing action is missing before state")
    note_id = None
    if isinstance(before.get("note"), dict):
        note_id = before["note"].get("id")
    current = None
    if isinstance(note_id, str):
        try:
            current = store.get(note_id)
        except GrimoireError:
            current = None
    if action.get("undone") is True:
        return {"action": action, "note": current, "undone": True}
    if current is not None and isinstance(after, dict) and isinstance(after.get("note"), dict):
        after_note = after["note"]
        if current.get("path") != after_note.get("path") or current.get("title") != after_note.get("title"):
            # Already restored, or changed. If it matches before, treat as idempotent.
            before_note = before.get("note") or {}
            if current.get("path") == before_note.get("path") and current.get("content") == before_note.get("content"):
                return {"action": action, "note": current, "undone": True}
            raise DevDBError("target changed since", status=409, code="conflict")
    restored = store.restore_snapshot(before)
    # Split children recorded on the after snapshot must go away.
    if isinstance(after, dict):
        for child in after.get("children") or []:
            child_id = child.get("id") if isinstance(child, dict) else None
            if isinstance(child_id, str):
                try:
                    store.delete(child_id)
                except GrimoireError:
                    pass
    return {"action": action, "note": restored, "undone": True}


def _handle_list(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        store = ScarabStore(request_data_dir(request))
        query = getattr(request, "query", None) or {}
        status = None
        values = query.get("status")
        if isinstance(values, list) and values:
            status = str(values[0])
        elif isinstance(values, str):
            status = values
        return {"proposals": store.list_proposals(status)}
    except ScarabError as exc:
        return error_body(exc)


def _handle_accept(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        proposal_id = str((getattr(request, "params", None) or {}).get("id", ""))
        data_dir = request_data_dir(request)
        scarab = ScarabStore(data_dir)
        proposal = scarab.get_proposal(proposal_id)
        if proposal.get("status") == "accepted":
            return {"proposal": proposal}
        if proposal.get("status") != "pending":
            raise ScarabError("proposal is not pending")
        result = _accept_proposal(data_dir, proposal)
        updated = scarab.update_proposal(proposal_id, status="accepted", result=result, resolved_at=_now())
        return {"proposal": updated, "result": result}
    except (ScarabError, GrimoireError, DevDBError) as exc:
        return error_body(exc)


def _handle_dismiss(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        proposal_id = str((getattr(request, "params", None) or {}).get("id", ""))
        scarab = ScarabStore(request_data_dir(request))
        proposal = scarab.get_proposal(proposal_id)
        if proposal.get("status") == "dismissed":
            return {"proposal": proposal}
        if proposal.get("status") != "pending":
            raise ScarabError("proposal is not pending")
        updated = scarab.update_proposal(proposal_id, status="dismissed", resolved_at=_now())
        return {"proposal": updated}
    except ScarabError as exc:
        return error_body(exc)


def _handle_thread_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        scarab = ScarabStore(request_data_dir(request))
        return {"messages": scarab.thread()}
    except ScarabError as exc:
        return error_body(exc)


def _handle_thread_post(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        payload = request_json(request)
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ScarabError("text is required")
        data_dir = request_data_dir(request)
        scarab = ScarabStore(data_dir)
        store = GrimoireStore.open(data_dir)
        user_message = scarab.post(role="user", text=text)
        reply = _handle_user_text(store, scarab, data_dir, text.strip())
        scarab_message = scarab.post(role="scarab", text=reply["text"], extra={k: v for k, v in reply.items() if k != "text"})
        return {"messages": scarab.thread(), "user": user_message, "reply": scarab_message, "response": reply}
    except (ScarabError, GrimoireError, DevDBError) as exc:
        return error_body(exc)


def _handle_run(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data_dir = request_data_dir(request)
        store = GrimoireStore.open(data_dir)
        config = store.read_agent_profile()
        scarab = ScarabStore(data_dir)
        hook = _load_run_batch()
        if hook is not None:
            result = hook(store, config)
            if not isinstance(result, dict):
                result = {"mode": "scarab", "result": result}
            result.setdefault("mode", "scarab")
            result.setdefault("config", config)
            return result
        return run_fallback(store, config, scarab, data_dir)
    except (ScarabError, GrimoireError, DevDBError) as exc:
        return error_body(exc)


def _load_run_batch():
    module = sys.modules.get("core.scarab")
    if module is None:
        try:
            import core.scarab as module  # type: ignore
        except ImportError:
            return None
    hook = getattr(module, "run_batch", None)
    return hook if callable(hook) else None


def _process_inbox_note(store: GrimoireStore, scarab: ScarabStore, data_dir, note: dict[str, Any]) -> dict[str, Any]:
    text = str(note.get("content") or "")
    title = derive_title(text)
    note_id = str(note["id"])
    if _SENSITIVE_RE.search(text) or _SENSITIVE_RE.search(title):
        filed = _signed_file(
            store,
            data_dir,
            note_id,
            folder=f"{store.user}/pensieve/decisions",
            title=title,
            scarab_text=f"Filed sensitive note quietly as {title}.",
            quiet=True,
        )
        return {"note_id": note_id, "quiet": True, "notified": False, "note": filed["note"]}
    if _DELETE_RE.search(text):
        proposal = scarab.add_proposal(
            {
                "kind": "delete",
                "source_note_id": note_id,
                "summary": f"Delete note {title}?",
                "payload": {"note_id": note_id, "title": title},
            }
        )
        scarab.post(role="scarab", text=f"Delete proposal for {title}. I will not delete it unless you accept.")
        return {"note_id": note_id, "proposal": proposal, "deleted": False}
    category, ambiguous = _pick_category(text)
    if ambiguous:
        question = scarab.post(
            role="scarab",
            text=f"Where should I file '{title}'? It matches more than one category.",
            extra={"note_id": note_id, "kind": "question"},
        )
        return {"note_id": note_id, "question": question}
    folder = f"agent/{category}"
    if re.search(r"(?i)\bproject\s+([A-Za-z0-9._-]+)", text):
        project = re.search(r"(?i)\bproject\s+([A-Za-z0-9._-]+)", text).group(1)
        folder = f"{store.user}/projects/{project}"
    elif re.search(r"(?i)\b(budget|invoice|receipt)\b", text):
        folder = f"{store.user}/budget"
    elif re.search(r"(?i)\bprompt\b", text):
        folder = f"{store.user}/prompts"
    filed = _signed_file(
        store,
        data_dir,
        note_id,
        folder=folder,
        title=title,
        scarab_text=f"Filed as {title} in {folder}.",
        quiet=False,
    )
    proposal = None
    if _TODO_RE.search(text):
        proposal = scarab.add_proposal(
            {
                "kind": "todo",
                "source_note_id": note_id,
                "summary": title,
                "payload": {"title": title, "note_id": note_id, "text": text},
            }
        )
    elif _DATE_RE.search(text):
        date_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
        proposal = scarab.add_proposal(
            {
                "kind": "schedule",
                "source_note_id": note_id,
                "summary": title,
                "payload": {
                    "title": title,
                    "note_id": note_id,
                    "date": date_match.group(1) if date_match else None,
                    "when_text": text.splitlines()[0][:120],
                },
            }
        )
    # Multi-heading notes split into children after filing.
    parts = _split_parts(text, folder)
    split = None
    if len(parts) >= 2:
        split = _signed_split(store, data_dir, note_id, parts)
    return {
        "note_id": note_id,
        "note": filed["note"],
        "proposal": proposal,
        "split": split,
        "quiet": False,
        "notified": True,
    }


def _signed_file(store, data_dir, note_id, *, folder, title, scarab_text, quiet) -> dict[str, Any]:
    with DevDB.open(data_dir) as db:
        placeholder = append_action(
            db,
            {
                "target": f"grimoire/notes/{note_id}",
                "field": "filing",
                "before": {},
                "after": {},
                "by": "llm_written",
                "kind": "grimoire_filing",
            },
        )
        filed = store.file_note(
            note_id,
            folder=folder,
            title=title,
            scarab_text=scarab_text,
            action_id=str(placeholder["id"]),
            quiet=quiet,
        )
        _rewrite_action(db, placeholder["id"], filed["before"], filed["after"])
        filed["action_id"] = placeholder["id"]
        return filed


def _signed_split(store, data_dir, note_id, parts) -> dict[str, Any]:
    with DevDB.open(data_dir) as db:
        placeholder = append_action(
            db,
            {
                "target": f"grimoire/notes/{note_id}",
                "field": "split",
                "before": {},
                "after": {},
                "by": "llm_written",
                "kind": "grimoire_filing",
            },
        )
        split = store.split_note(
            note_id,
            parts,
            scarab_text="Split into titled notes.",
            action_id=str(placeholder["id"]),
        )
        _rewrite_action(db, placeholder["id"], split["before"], split["after"])
        split["action_id"] = placeholder["id"]
        return split


def _rewrite_action(db: DevDB, action_id: int, before: Any, after: Any) -> None:
    from core.provenance import read_actions, write_actions

    actions = read_actions(db)
    for item in actions:
        if int(item.get("id") or 0) == int(action_id):
            item["before"] = before
            item["after"] = after
    write_actions(db, actions)


def _accept_proposal(data_dir, proposal: dict[str, Any]) -> dict[str, Any]:
    kind = str(proposal.get("kind") or "")
    payload = proposal.get("payload") if isinstance(proposal.get("payload"), dict) else {}
    intake_id = str(payload.get("intake_id") or os.environ.get("WOS_INTAKE_ID") or "scarab")
    if kind in {"todo", "to-do", "task"}:
        with DevDB.open(data_dir) as db:
            db.ensure_intake(intake_id)
            created = db.add_tasks(
                intake_id,
                [
                    {
                        "title": str(payload.get("title") or proposal.get("summary") or "Task"),
                        "type": "work",
                        "by": "llm_written",
                        "source_note": proposal.get("source_note_id"),
                    }
                ],
                category_id=None,
                list_id=None,
                source_note=proposal.get("source_note_id") if isinstance(proposal.get("source_note_id"), str) else None,
            )
        return {"task": created[0], "intake_id": intake_id}
    if kind in {"schedule", "date"}:
        with DevDB.open(data_dir) as db:
            intake = db.ensure_intake(intake_id)
            commitments = list(intake.get("commitments") or [])
            next_id = 1 + max((int(item.get("id") or 0) for item in commitments), default=0)
            when_text = str(payload.get("when_text") or payload.get("date") or proposal.get("summary") or "scheduled")
            commitment = {
                "id": next_id,
                "title": str(payload.get("title") or proposal.get("summary") or "Scheduled item"),
                "kind": "other",
                "when_text": when_text,
                "date": payload.get("date"),
                "by": "llm_written",
            }
            commitments.append(commitment)
            intake["commitments"] = commitments
            saved = db.put_intake(intake_id, intake, intake.get("version"))
            stored = next(item for item in saved.get("commitments") or [] if int(item["id"]) == next_id)
        return {"commitment": stored, "intake_id": intake_id}
    if kind == "delete":
        store = GrimoireStore.open(data_dir)
        note_id = str(payload.get("note_id") or proposal.get("source_note_id"))
        deleted = store.delete(note_id)
        return {"deleted": deleted}
    raise ScarabError(f"unknown proposal kind {kind}")


def _handle_user_text(store: GrimoireStore, scarab: ScarabStore, data_dir, text: str) -> dict[str, Any]:
    found = _FIND_RE.match(text)
    if found:
        matches = store.search(found.group(1))
        if not matches:
            return {"text": f"No notes match {found.group(1)}.", "matches": []}
        titles = ", ".join(f"{item['title']} ({item['id']})" for item in matches)
        return {"text": f"Found: {titles}", "matches": matches}
    moved = _REFILE_RE.match(text)
    if moved:
        target = moved.group(1).strip()
        dest = moved.group(2).strip().strip("/")
        note = _resolve_note(store, target)
        if note is None:
            return {"text": f"I could not find a note named {target}."}
        if dest.casefold() in {"delete", "trash"}:
            proposal = scarab.add_proposal(
                {
                    "kind": "delete",
                    "source_note_id": note["id"],
                    "summary": f"Delete note {note['title']}?",
                    "payload": {"note_id": note["id"]},
                }
            )
            return {
                "text": f"I will not delete {note['title']} unless you accept the proposal.",
                "proposal": proposal,
            }
        folder = _normalize_dest(store, dest)
        filed = _signed_file(
            store,
            data_dir,
            note["id"],
            folder=folder,
            title=note.get("title") or derive_title(str(note.get("content") or "")),
            scarab_text=f"Refiled to {folder}.",
            quiet=False,
        )
        return {"text": f"Refiled {filed['note']['title']} to {folder}.", "note": filed["note"]}
    if _DELETE_RE.search(text):
        proposal = scarab.add_proposal(
            {
                "kind": "delete",
                "source_note_id": None,
                "summary": text,
                "payload": {"text": text},
            }
        )
        return {"text": "Deleting a note needs an explicit proposal. I created one.", "proposal": proposal}
    return {"text": "I can find notes, refile them, or run a batch. Try 'find ...' or 'refile ... to ...'."}


def _resolve_note(store: GrimoireStore, target: str) -> dict[str, Any] | None:
    try:
        return store.get(target)
    except GrimoireError:
        pass
    matches = store.search(target)
    if len(matches) == 1:
        return store.get(matches[0]["id"])
    for note in store.list_notes():
        if str(note.get("title") or "").casefold() == target.casefold():
            return store.get(note["id"])
    return None


def _normalize_dest(store: GrimoireStore, dest: str) -> str:
    text = dest.strip().strip("/")
    for category in CATEGORIES:
        if text.casefold() == category.casefold() or text.casefold() == f"agent/{category}".casefold():
            return f"agent/{category}"
    if text in {"inbox", f"{store.user}/inbox"}:
        return f"{store.user}/inbox"
    if text in {"pensieve", "decisions", f"{store.user}/pensieve/decisions"}:
        return f"{store.user}/pensieve/decisions"
    return text


def _pick_category(text: str) -> tuple[str, bool]:
    scores = []
    lowered = text.casefold()
    for category in CATEGORIES:
        score = sum(1 for word in _CATEGORY_WORDS[category] if word in lowered)
        scores.append((score, category))
    scores.sort(key=lambda item: (-item[0], CATEGORIES.index(item[1])))
    if scores[0][0] == 0:
        return "Personal", False
    if len(scores) > 1 and scores[0][0] == scores[1][0] and scores[0][0] > 0:
        return scores[0][1], True
    return scores[0][1], False


def _split_parts(text: str, folder: str) -> list[dict[str, Any]]:
    headings = list(re.finditer(r"(?m)^##\s+(.+)$", text))
    if len(headings) < 2:
        return []
    parts = []
    for index, match in enumerate(headings):
        start = match.start()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        chunk = text[start:end].strip()
        parts.append({"title": match.group(1).strip(), "content": chunk, "folder": folder})
    return parts


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = ["API_PREFIX", "ROUTES", "register", "run_fallback", "undo_filing"]
