"""Intake sessions stored as grimoire notes.

An intake form can resume on any device. Answers live in the grimoire, not
in a second store. This module does not write files and does not import
``wizardos.core.server``. ``register(router)`` mounts the routes; the server
calls that when this module is loaded (name it in ``WOS_PLUGINS`` until the
server lists it itself).

Routes
------
Patterns are absolute and sit under ``/api/``. ``{session}`` and ``{qid}``
each capture one path segment.

* ``GET /api/intake/{session}`` — saved answers and progress. A session that
  has never been written is empty (not 404): ``answers`` is ``[]`` and
  ``progress.finished`` is false.
* ``PUT /api/intake/{session}/{qid}`` — save one answer. The JSON object
  carries ``body`` (the answer text) and, when the answer was saved before,
  ``base_version``. The first save omits ``base_version``. A stale
  ``base_version`` is HTTP 409 and does not write.
* ``POST /api/intake/{session}/finish`` — one human-authored summary note
  whose id and title are ``intake-<YYYY-MM-DD>`` (UTC date). ``links`` lists
  every answer note in the session, in grimoire list order (``created``,
  then ``id``). No JSON body is required.

Answer notes
------------
Each answer is one grimoire note:

* ``author`` is ``human``. The stored author is not taken from the request.
* ``kind`` is ``intake``.
* ``category`` is the session id, so a session is one ``list`` filter.
* ``id`` is ``intake.<session>.<qid>``.
* The markdown body records the session and qid, then the answer::

    ---intake
    {"qid":"...","session":"..."}
    ---
    answer text

``session`` and ``qid`` must match
``[A-Za-z0-9][A-Za-z0-9._-]{0,59}`` so the note id stays inside the grimoire
limit. The API returns the answer text without that envelope. ``version`` on
each answer is what the next save sends as ``base_version``.

Finish notes use ``kind`` ``intake-finish``, ``category`` set to the session,
and ``author`` ``human``. A session that already has a finish note, or a
grimoire that already has that date's id, answers 409.

Handlers return a dict, or ``(status, payload)`` from :func:`api_error`.
:class:`ConflictError` is 409, :class:`ValidationError` is 400.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from wizardos.core.grimoire import (
    AUTHOR_HUMAN,
    ConflictError,
    Grimoire,
    GrimoireError,
    NotFoundError,
    Note,
    ValidationError,
    api_error,
)

API_PREFIX = "/api/intake"

KIND_ANSWER = "intake"
KIND_FINISH = "intake-finish"

# Body envelope. The grimoire header has no session or qid field, so the
# markdown body carries both and the answer follows the closing marker.
INTAKE_MARK = "---intake"

# (HTTP method, path template, handler name)
ROUTES = (
    ("GET", API_PREFIX + "/{session}", "get"),
    ("PUT", API_PREFIX + "/{session}/{qid}", "put"),
    ("POST", API_PREFIX + "/{session}/finish", "finish"),
)

# One segment, and short enough that "intake.<session>.<qid>" fits in 128.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")


def register(router: Any) -> None:
    """Mount the intake API on ``router`` under ``/api/intake``.

    The only router method used is ``add(method, pattern, handler)``, once
    per entry in :data:`ROUTES`.
    """

    handlers = {
        "get": _handle_get,
        "put": _handle_put,
        "finish": _handle_finish,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def answer_note_id(session: str, qid: str) -> str:
    """Return the grimoire id for one answer in ``session``."""

    return f"intake.{session}.{qid}"


def finish_note_id(day: str) -> str:
    """Return the grimoire id ``intake-<day>`` for a finish note."""

    return f"intake-{day}"


def _handle_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        session = _token(request.params.get("session"), "session")
        return _session_view(_store(request), session)
    except GrimoireError as exc:
        return api_error(exc)


def _handle_put(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        session = _token(request.params.get("session"), "session")
        qid = _token(request.params.get("qid"), "qid")
        data = _json_object(request)
        answer = _require_text(data, "body")
        note = _save(
            _store(request),
            session,
            qid,
            answer,
            _optional_version(data),
        )
        return _public_answer(note, session, qid, answer)
    except GrimoireError as exc:
        return api_error(exc)


def _handle_finish(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        session = _token(request.params.get("session"), "session")
        note = _finish(_store(request), session)
        return note.to_dict()
    except GrimoireError as exc:
        return api_error(exc)


def _save(
    store: Grimoire,
    session: str,
    qid: str,
    answer: str,
    base_version: int | None,
) -> Note:
    """Create the answer, or update it when ``base_version`` matches."""

    note_id = answer_note_id(session, qid)
    stored = _encode_answer(session, qid, answer)
    current = _lookup(store, note_id)
    if current is None:
        if base_version is not None:
            raise ConflictError(
                f"no saved answer for {session}/{qid}",
                note_id=note_id,
                base_version=base_version,
            )
        try:
            return store.create(
                stored,
                author=AUTHOR_HUMAN,
                category=session,
                kind=KIND_ANSWER,
                note_id=note_id,
            )
        except ConflictError:
            raced = _lookup(store, note_id)
            raise ConflictError(
                f"answer already exists for {session}/{qid}",
                note_id=note_id,
                current_version=None if raced is None else raced.version,
            ) from None
    _check_answer_note(current, session, qid)
    if base_version is None:
        raise ValidationError("missing base_version")
    return store.update(
        note_id,
        base_version,
        author=AUTHOR_HUMAN,
        body=stored,
        category=session,
        kind=KIND_ANSWER,
    )


def _finish(store: Grimoire, session: str) -> Note:
    """Write the session summary. Links are every answer note id."""

    previous = store.list(kind=KIND_FINISH, category=session)
    if previous:
        raise ConflictError(
            f"session already finished: {session}",
            note_id=previous[0].id,
        )
    rows = _answers(store, session)
    day = _utc_date()
    note_id = finish_note_id(day)
    links = [note.id for note, _qid, _text in rows]
    return store.create(
        _finish_body(session, note_id, rows),
        author=AUTHOR_HUMAN,
        category=session,
        kind=KIND_FINISH,
        links=links,
        note_id=note_id,
    )


def _session_view(store: Grimoire, session: str) -> dict[str, Any]:
    rows = _answers(store, session)
    answers = [
        _public_answer(note, session, qid, text) for note, qid, text in rows
    ]
    finishes = store.list(kind=KIND_FINISH, category=session)
    finish_id = finishes[-1].id if finishes else None
    return {
        "session": session,
        "answers": answers,
        "progress": {
            "answered": len(answers),
            "qids": [item["qid"] for item in answers],
            "finished": finish_id is not None,
            "finish_id": finish_id,
        },
    }


def _answers(store: Grimoire, session: str) -> list[tuple[Note, str, str]]:
    """Answer notes for ``session``, in grimoire list order."""

    rows: list[tuple[Note, str, str]] = []
    for note in store.list(kind=KIND_ANSWER, category=session):
        parsed = _decode_answer(note.body)
        if parsed is None:
            continue
        note_session, qid, text = parsed
        if note_session != session or note.id != answer_note_id(session, qid):
            continue
        rows.append((note, qid, text))
    return rows


def _public_answer(note: Note, session: str, qid: str, text: str) -> dict[str, Any]:
    return {
        "session": session,
        "qid": qid,
        "id": note.id,
        "author": note.author,
        "kind": note.kind,
        "category": note.category,
        "version": note.version,
        "created": note.created,
        "body": text,
    }


def _lookup(store: Grimoire, note_id: str) -> Note | None:
    try:
        return store.get(note_id)
    except NotFoundError:
        return None


def _check_answer_note(note: Note, session: str, qid: str) -> None:
    parsed = _decode_answer(note.body)
    if (
        note.kind != KIND_ANSWER
        or note.category != session
        or parsed is None
        or parsed[0] != session
        or parsed[1] != qid
    ):
        raise ConflictError(
            f"note {note.id} is not the intake answer for {session}/{qid}",
            note_id=note.id,
            current_version=note.version,
        )


def _encode_answer(session: str, qid: str, answer: str) -> str:
    meta = json.dumps(
        {"qid": qid, "session": session},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"{INTAKE_MARK}\n{meta}\n---\n{answer}"


def _decode_answer(text: str) -> tuple[str, str, str] | None:
    """Return ``(session, qid, answer)``, or None when ``text`` is not ours."""

    prefix = INTAKE_MARK + "\n"
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix) :]
    line_end = rest.find("\n")
    if line_end < 0:
        return None
    raw = rest[:line_end]
    rest = rest[line_end + 1 :]
    end = "---\n"
    if rest.startswith(end):
        answer = rest[len(end) :]
    elif rest == "---":
        answer = ""
    else:
        return None
    try:
        meta = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(meta, dict):
        return None
    session = meta.get("session")
    qid = meta.get("qid")
    if not isinstance(session, str) or not isinstance(qid, str):
        return None
    return session, qid, answer


def _finish_body(
    session: str,
    note_id: str,
    rows: list[tuple[Note, str, str]],
) -> str:
    lines = [f"# {note_id}", "", f"session: {session}", ""]
    if not rows:
        lines.append("No answers saved.")
    else:
        lines.append("Answers:")
        for note, qid, _text in rows:
            lines.append(f"- {qid} ({note.id})")
    lines.append("")
    return "\n".join(lines)


def _utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _store(request: Any) -> Grimoire:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        return Grimoire()
    return Grimoire(data_dir)


def _json_object(request: Any) -> dict[str, Any]:
    data = request.json()
    if not isinstance(data, dict):
        raise ValidationError("JSON body must be an object")
    return data


def _require_text(payload: Mapping[str, Any], field: str) -> str:
    if field not in payload:
        raise ValidationError(f"missing {field}")
    value = payload[field]
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value


def _optional_version(payload: Mapping[str, Any]) -> int | None:
    if "base_version" not in payload:
        return None
    value = payload["base_version"]
    # bool is a subclass of int; JSON true must not count as version 1.
    if type(value) is not int or value < 1:
        raise ValidationError("base_version must be an integer >= 1")
    return value


def _token(value: object, field: str) -> str:
    if not isinstance(value, str) or _TOKEN_RE.fullmatch(value) is None:
        raise ValidationError(
            f"{field} must be 1-60 characters of letters, digits, '.', '_', or '-'"
            " and start with a letter or digit"
        )
    return value


__all__ = [
    "API_PREFIX",
    "INTAKE_MARK",
    "KIND_ANSWER",
    "KIND_FINISH",
    "ROUTES",
    "answer_note_id",
    "finish_note_id",
    "register",
]
