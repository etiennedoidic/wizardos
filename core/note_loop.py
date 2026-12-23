"""View-side reading of the Grimoire note loop.

Peon #3 owns the live routes. This module does not register them.
``apps/horlogium/ui/grimoire.js`` copies these functions. Keep the two
in step. The live shapes are those on ``origin/peon3/grimoire-v2``
(``bcd66de``).

* ``GET /api/grimoire/tree`` returns ``{user, categories, directories,
  notes}``. Each note is the public view: ``id``, ``title``, ``path``,
  ``folder``, ``author_bucket`` (``user``, ``formatted``, or
  ``agent``), ``created``, ``updated``, ``version``, ``by``, ``kind``,
  ``category``, ``scarab_note``. The page groups those notes into
  ``etienne/``, ``formatted/``, and ``agent/`` and shows titles.
* ``GET /api/grimoire/notes/{id}`` returns that public view plus
  ``content``, ``text`` (same body), ``versions``, and ``history``.
  ``scarab_note`` is ``{text, by, action_id}`` or null. Human body
  text has no LLM marker. ``scarab_note.text`` is agent text.
* Undo of that filing line is ``POST /api/llm_actions/{action_id}/undo``.
  HTTP 409 (``target changed since``) keeps the line and the page
  says ``Changed elsewhere.``
* ``GET /api/scarab/proposals`` returns ``{proposals}``. A proposal is
  ``{id, kind, source_note_id, summary, payload, status, created_at,
  quiet, notified}``. ``kind`` ``todo`` goes to Task Wizard,
  ``schedule`` goes to Planner, and ``delete`` stays a Grimoire
  proposal. ``status`` ``pending`` is still open. Accept is
  ``POST /api/scarab/proposals/{id}/accept`` and returns
  ``{proposal, result}``. Dismiss is
  ``POST /api/scarab/proposals/{id}/dismiss`` and returns
  ``{proposal}``. Nothing is applied without Accept.
* ``GET /api/scarab/thread`` returns ``{messages}``. A message is
  ``{id, role, text, created_at}`` plus optional ``kind``,
  ``note_id``, and ``proposal``. A send is
  ``POST /api/scarab/thread`` with ``{text}``. A delete stays a
  proposal until Accept.
* ``POST /api/scarab/run`` starts a Scarab pass. Peon #3 still runs
  the rule-based fallback when ``WOS_AI=off``. ``GET`` of that path
  is 405 when the route exists. HTTP 404 or 503 leaves Run Scarab
  now and thread send disabled: AI is off. Browsing notes, reading
  ``scarab_note``, undo, and proposals still work. A missing GET
  falls back to the fixtures and the page shows Sample data.
"""

from __future__ import annotations

from typing import Any, Mapping

USER_FOLDER = "etienne/"
SECTION_ORDER = ("etienne", "formatted", "agent")
SECTION_FOLDERS = {
    "etienne": "etienne/",
    "formatted": "formatted/",
    "agent": "agent/",
}
SECTION_KINDS = {
    "etienne": "user",
    "formatted": "formatted",
    "agent": "agent",
}

FIXTURE_TREE = "fixtures/grimoire-tree.json"
FIXTURE_NOTES = "fixtures/grimoire-notes.json"
FIXTURE_PROPOSALS = "fixtures/scarab-proposals.json"
FIXTURE_THREAD = "fixtures/scarab-thread.json"

CHANGED_ELSEWHERE = "Changed elsewhere."
AI_OFF = "AI is off"
SAMPLE_LABEL = "Sample data"


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def destination_label(proposal: Mapping[str, Any] | None) -> str:
    """Human label for where a proposal goes."""

    if not isinstance(proposal, Mapping):
        return ""
    labeled = _text(proposal.get("destination_label"))
    if labeled:
        return labeled
    kind = _text(proposal.get("kind")).lower().replace("-", "_")
    dest = _text(proposal.get("destination")).lower().replace("-", "_")
    token = kind or dest
    if token in {"schedule", "date", "planner", "plan"}:
        return "Planner"
    if token in {"todo", "to_do", "task", "task_wizard", "taskwizard", "horlogium", "tasks"}:
        return "Task Wizard"
    if token == "delete":
        return "Grimoire"
    return _text(proposal.get("destination") or proposal.get("kind"))


def scarab_availability(status: int | None) -> str:
    """``ready`` when Scarab can run, otherwise ``off``.

    404 means the route is not on this host. 503 is ``WOS_AI=off`` or
    no key. Both show a disabled control, ``AI is off``. 405 means the
    route exists and only POST is allowed, so the control stays ready.
    """

    if status == 405 or (isinstance(status, int) and not isinstance(status, bool) and 200 <= status < 300):
        return "ready"
    return "off"


def undo_conflict(status: int | None) -> bool:
    """HTTP 409 on undo: the filing line stays."""

    return status == 409


def _bucket_section(raw: Mapping[str, Any], user: str) -> str | None:
    bucket = _text(raw.get("author_bucket")).lower()
    if bucket == "user":
        return "etienne"
    if bucket in {"formatted", "agent"}:
        return bucket
    folder = _text(raw.get("folder") or raw.get("path"))
    if folder.startswith(user + "/") or folder == user:
        return "etienne"
    if folder.startswith("formatted"):
        return "formatted"
    if folder.startswith("agent"):
        return "agent"
    return None


def _note_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    note_id = _text(raw.get("id"))
    if not note_id:
        return None
    title = _text(raw.get("title")) or note_id
    author = _text(raw.get("author"))
    if not author and isinstance(raw.get("metadata"), Mapping):
        author = _text(raw["metadata"].get("author"))
    if not author:
        by = _text(raw.get("by")).lower()
        author = "human" if by in {"", "human"} else "agent"
    return {
        "id": note_id,
        "title": title,
        "path": _text(raw.get("path")),
        "author": author,
        "folder": _text(raw.get("folder")),
        "author_bucket": _text(raw.get("author_bucket")),
    }


def _section(section_id: str, raw_notes: Any, raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    notes = []
    if isinstance(raw_notes, list):
        for item in raw_notes:
            entry = _note_entry(item)
            if entry:
                notes.append(entry)
    folder = SECTION_FOLDERS.get(section_id, section_id + "/")
    title = folder
    kind = SECTION_KINDS.get(section_id, section_id)
    if isinstance(raw, Mapping):
        folder = _text(raw.get("folder")) or folder
        title = _text(raw.get("title")) or folder
        kind = _text(raw.get("kind")) or kind
    return {
        "id": section_id,
        "folder": folder,
        "title": title,
        "kind": kind,
        "notes": notes,
    }


def parse_tree(payload: Any) -> dict[str, Any]:
    """Normalize ``GET /api/grimoire/tree`` to three titled sections.

    Peon #3 returns ``{user, categories, directories, notes}``. Notes
    are grouped by ``author_bucket`` or folder. A ``sections`` list
    still parses for older fixtures.
    """

    found: dict[str, dict[str, Any]] = {}
    user = "etienne"
    if isinstance(payload, Mapping) and _text(payload.get("user")):
        user = _text(payload.get("user"))
    if isinstance(payload, Mapping) and isinstance(payload.get("notes"), list) and "sections" not in payload:
        grouped: dict[str, list[Any]] = {section_id: [] for section_id in SECTION_ORDER}
        for item in payload["notes"]:
            if not isinstance(item, Mapping):
                continue
            section_id = _bucket_section(item, user)
            if section_id in grouped:
                grouped[section_id].append(item)
        for section_id in SECTION_ORDER:
            folder = f"{user}/" if section_id == "etienne" else SECTION_FOLDERS[section_id]
            found[section_id] = _section(
                section_id,
                grouped[section_id],
                {"folder": folder, "title": folder, "kind": SECTION_KINDS[section_id]},
            )
            if section_id == "etienne":
                found[section_id]["id"] = "etienne"
    elif isinstance(payload, Mapping) and isinstance(payload.get("sections"), list):
        for item in payload["sections"]:
            if not isinstance(item, Mapping):
                continue
            section_id = _text(item.get("id") or item.get("folder")).rstrip("/")
            if section_id in SECTION_ORDER:
                found[section_id] = _section(section_id, item.get("notes"), item)
    elif isinstance(payload, Mapping):
        for section_id in SECTION_ORDER:
            raw = payload.get(section_id)
            if raw is None:
                raw = payload.get(SECTION_FOLDERS[section_id])
            if isinstance(raw, Mapping) and isinstance(raw.get("notes"), list):
                found[section_id] = _section(section_id, raw.get("notes"), raw)
            elif isinstance(raw, list):
                found[section_id] = _section(section_id, raw)
    sections = [found.get(section_id) or _section(section_id, []) for section_id in SECTION_ORDER]
    if user != "etienne":
        sections[0]["folder"] = f"{user}/"
        sections[0]["title"] = f"{user}/"
    return {"sections": sections, "user": user}


def parse_scarab_note(raw: Any) -> dict[str, Any] | None:
    """``scarab_note`` on a note, or null."""

    if not isinstance(raw, Mapping):
        return None
    text = _text(raw.get("text"))
    if not text:
        return None
    action_id = raw.get("action_id")
    if action_id is None or action_id == "":
        action_id = raw.get("id")
    return {
        "text": text,
        "action_id": "" if action_id is None else str(action_id),
        "at": _text(raw.get("at")),
        "by": _text(raw.get("by")) or "llm_written",
    }


def parse_note(payload: Any) -> dict[str, Any] | None:
    """Normalize ``GET /api/grimoire/notes/{id}``."""

    if not isinstance(payload, Mapping):
        return None
    note_id = _text(payload.get("id"))
    if not note_id:
        return None
    user = "etienne"
    folder = _text(payload.get("folder"))
    section = _bucket_section(payload, user)
    if section is None:
        section = _text(payload.get("section") or folder).rstrip("/")
        if section not in SECTION_ORDER:
            path = _text(payload.get("path"))
            head = path.split("/", 1)[0] if path else ""
            if head == user or folder.startswith(user):
                section = "etienne"
            else:
                section = head if head in SECTION_ORDER else "etienne"
    body = payload.get("content")
    if not isinstance(body, str):
        body = payload.get("text")
    if not isinstance(body, str):
        body = payload.get("body") if isinstance(payload.get("body"), str) else _text(payload.get("body"))
    author = _text(payload.get("author"))
    if not author and isinstance(payload.get("metadata"), Mapping):
        author = _text(payload["metadata"].get("author"))
    if not author:
        by = _text(payload.get("by")).lower()
        author = "human" if by in {"", "human"} else "agent"
    return {
        "id": note_id,
        "title": _text(payload.get("title")) or note_id,
        "section": section,
        "folder": folder or SECTION_FOLDERS[section],
        "path": _text(payload.get("path")),
        "author": author,
        "author_bucket": _text(payload.get("author_bucket")),
        "body": body,
        "created": _text(payload.get("created")),
        "updated": _text(payload.get("updated")),
        "version": payload.get("version"),
        "category": _text(payload.get("category")),
        "kind": _text(payload.get("kind")),
        "provenance": _text(payload.get("provenance") or payload.get("by")),
        "scarab_note": parse_scarab_note(payload.get("scarab_note")),
    }


def note_from_fixture(payload: Any, note_id: str) -> dict[str, Any] | None:
    """Pick one note from ``fixtures/grimoire-notes.json``."""

    if not isinstance(payload, Mapping):
        return None
    notes = payload.get("notes")
    raw = None
    if isinstance(notes, Mapping):
        raw = notes.get(note_id)
    elif isinstance(notes, list):
        for item in notes:
            if isinstance(item, Mapping) and _text(item.get("id")) == note_id:
                raw = item
                break
    elif _text(payload.get("id")) == note_id:
        raw = payload
    return parse_note(raw)


def parse_proposals(payload: Any) -> list[dict[str, Any]]:
    """``GET /api/scarab/proposals`` is ``{proposals}``. A bare list still parses."""

    rows: list[Any]
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("proposals"), list):
        rows = payload["proposals"]
    else:
        return []
    found = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        proposal_id = _text(item.get("id"))
        if not proposal_id:
            continue
        status = _text(item.get("status")) or "pending"
        summary = _text(item.get("summary") or item.get("text") or item.get("title") or item.get("body"))
        found.append(
            {
                "id": proposal_id,
                "kind": _text(item.get("kind")),
                "title": _text(item.get("title")) or summary or proposal_id,
                "text": summary,
                "destination": _text(item.get("destination") or item.get("kind")),
                "destination_label": destination_label(item),
                "note_id": _text(item.get("note_id") or item.get("source_note_id")),
                "status": status,
                "payload": item.get("payload") if isinstance(item.get("payload"), Mapping) else {},
            }
        )
    return found


def open_proposals(proposals: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Proposals still waiting for Accept or Dismiss."""

    kept = []
    for item in proposals:
        status = _text(item.get("status")).lower()
        if status in {"", "open", "pending"}:
            kept.append(dict(item))
    return kept


def parse_thread(payload: Any) -> list[dict[str, Any]]:
    """``GET /api/scarab/thread`` is ``{messages}``. A bare list still parses."""

    rows: list[Any]
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, Mapping) and isinstance(payload.get("messages"), list):
        rows = payload["messages"]
    else:
        return []
    found = []
    for item in rows:
        if not isinstance(item, Mapping):
            continue
        message_id = _text(item.get("id"))
        text = item.get("text") if isinstance(item.get("text"), str) else _text(item.get("text"))
        if not message_id and not text:
            continue
        role = _text(item.get("role")).lower()
        if role not in {"user", "scarab", "agent"}:
            role = "scarab" if _text(item.get("by")).startswith("llm") else "user"
        if role == "agent":
            role = "scarab"
        choices = item.get("choices") if isinstance(item.get("choices"), list) else []
        kind = _text(item.get("kind")) or "message"
        proposal = item.get("proposal") if isinstance(item.get("proposal"), Mapping) else None
        if proposal and _text(proposal.get("kind")) == "delete":
            kind = "delete_confirm"
        found.append(
            {
                "id": message_id or f"msg-{len(found) + 1}",
                "role": role,
                "kind": kind,
                "text": text,
                "choices": [_text(choice) for choice in choices if _text(choice)],
                "note_id": _text(item.get("note_id")),
                "created_at": _text(item.get("created_at")),
                "proposal_id": _text(proposal.get("id")) if proposal else "",
                "requires_confirm": bool(item.get("requires_confirm"))
                or kind in {"delete_confirm", "unsure_filing", "question"},
            }
        )
    return found


def human_marker(note: Mapping[str, Any] | None) -> str | None:
    """Human text has no LLM marker. Agent or formatted notes do."""

    if not isinstance(note, Mapping):
        return None
    author = _text(note.get("author")).lower()
    provenance = _text(note.get("provenance")).lower()
    section = _text(note.get("section")).lower()
    if author == "human" and provenance not in {"llm_written", "llm_formatted"} and section == "etienne":
        return None
    if provenance == "llm_formatted" or section == "formatted" or author == "system":
        return "✦ formatted"
    if author == "agent" or provenance == "llm_written" or section == "agent":
        return "✦ drafted"
    return None


def scarab_marker() -> str:
    """Quiet marker on Scarab filing text."""

    return "✦ Scarab"


def thread_send_body(text: str, **extra: Any) -> dict[str, Any]:
    """Body for ``POST /api/scarab/thread``."""

    body: dict[str, Any] = {"text": _text(text)}
    for key, value in extra.items():
        if value is not None and value != "":
            body[key] = value
    return body
