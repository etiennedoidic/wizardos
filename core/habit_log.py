"""Habit-log detector.

An inbox note is ``{id, text, created}``. When the text matches
``practiced <habit> ... <N> minutes``, :func:`detect_habit_log` returns a
habit-log note ``{habit, minutes, date}`` in chapter ``log``. ``date`` is
the UTC calendar day of ``created``. ``derived_from`` is the inbox note id.
The first match in the text wins. Matching is a regular expression. No
model is called.

``for`` may sit immediately before the number (``practiced bass line for
20 minutes``). Words between the habit and the number are part of the
habit (``practiced bass line in the practice room 20 minutes``). ``minute``
and ``minutes`` both count. A note that does not match returns ``None``.

This component keeps its own store, ``<data dir>/habit-log/<id>.json``.
It does not read or write another component's files. The first log for an
inbox id is kept. The same detection again is a no-op. A different
detection for that id is a conflict and does not overwrite the file.

:func:`register` mounts the routes with ``router.add`` only. It does not
import ``wizardos.core.server`` and it does not listen on a port. The thin
client is :mod:`core.habit_log_client`; it speaks HTTP and reads the host
URL from ``WOS_URL``.

Routes, under :data:`API_PREFIX`:

* ``POST /api/habit-log`` — body is an inbox note. A match is stored and
  returned (201 the first time, 200 when that same log is already stored).
  No match returns ``{"detected": false}`` and writes nothing.
* ``GET /api/habit-log`` — JSON array of stored habit-log notes.
* ``GET /api/habit-log/{id}`` — one note, or 404.

Handlers return a dict, a list, or a ``(status, payload)`` pair. A bad
note is 400. A conflicting re-detection is 409.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

API_PREFIX = "/api/habit-log"
CHAPTER = "log"
KIND = "habit-log"

ROUTES: tuple[tuple[str, str], ...] = (
    ("POST", "/api/habit-log"),
    ("GET", "/api/habit-log"),
    ("GET", "/api/habit-log/{id}"),
)

_HABIT_RE = re.compile(
    r"(?i)\bpracticed\s+(.+?)\s+(?:for\s+)?(\d+)\s+minutes?\b"
)
_INBOX_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STORED_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CREATED_FIELDS = ("id", "text", "created")
_NOTE_FIELDS = ("id", "habit", "minutes", "date", "chapter", "kind", "derived_from")

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


class HabitLogError(ValueError):
    """The inbox note or the stored log is not usable.

    ``http_status`` is what a handler on :data:`API_PREFIX` should send.
    """

    http_status = 400
    code = "bad_request"

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        if status is not None:
            self.http_status = status
        if code is not None:
            self.code = code


class NotFoundError(HabitLogError):
    """No habit-log note has that id. HTTP 404."""

    http_status = 404
    code = "not_found"


class ConflictError(HabitLogError):
    """This inbox note already has a different habit log. HTTP 409."""

    http_status = 409
    code = "conflict"


def detect_habit_log(note: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return a habit-log note, or ``None`` when ``text`` is not one.

    ``note`` is ``{id, text, created}``. A match with an unreadable
    ``created`` raises :class:`HabitLogError`. A non-match does not look
    at the calendar value.
    """

    inbox_id, text, created = _inbox_fields(note)
    found = _HABIT_RE.search(text)
    if found is None:
        return None
    habit = _clean_habit(found.group(1))
    if not habit or habit.lower() == "for":
        return None
    return {
        "habit": habit,
        "minutes": int(found.group(2)),
        "date": _date_from_created(created),
        "chapter": CHAPTER,
        "kind": KIND,
        "derived_from": inbox_id,
    }


def log_id_for(inbox_id: str) -> str:
    """Stable store id for the habit log derived from ``inbox_id``."""

    if _INBOX_ID_RE.fullmatch(inbox_id) is None:
        raise HabitLogError("id is not valid")
    return "log-" + inbox_id


def default_data_dir() -> Path:
    """Return ``$WOS_DATA`` or ``~/wos/data`` when the variable is unset or blank."""

    raw = os.environ.get("WOS_DATA", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "wos" / "data"


class HabitLogStore:
    """JSON files under ``<data_dir>/habit-log/``. One file per inbox note."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "habit-log"

    def save(self, detected: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        """Store ``detected``. Return ``(note, created_new)``.

        The same habit, minutes, and date for this inbox id returns the
        stored note and ``created_new=False``. A different detection raises
        :class:`ConflictError` and leaves the file alone.
        """

        payload = _stored_note(detected)
        path = self._path(payload["id"])
        lock = _lock_for(self.root)
        with lock:
            if path.is_file():
                existing = _read_json(path)
                if existing is None:
                    raise HabitLogError(
                        "habit log file is unreadable",
                        status=500,
                        code="internal_error",
                    )
                if existing == payload:
                    return existing, False
                raise ConflictError("habit log already exists for this inbox note")
            self._write(path, payload)
        return payload, True

    def get(self, note_id: str) -> dict[str, Any]:
        """Return one stored note, or raise :class:`NotFoundError`."""

        path = self._path(note_id)
        if not path.is_file():
            raise NotFoundError("habit log not found")
        note = _read_json(path)
        if note is None:
            raise HabitLogError("habit log file is unreadable", status=500, code="internal_error")
        return note

    def list_notes(self) -> list[dict[str, Any]]:
        """Return stored notes ordered by date, then id."""

        root = self.root
        if not root.is_dir():
            return []
        notes: list[dict[str, Any]] = []
        for path in root.iterdir():
            if not _is_note_file(path):
                continue
            note = _read_json(path)
            if note is None:
                raise HabitLogError("habit log file is unreadable", status=500, code="internal_error")
            notes.append(note)
        notes.sort(key=lambda note: (str(note.get("date", "")), str(note.get("id", ""))))
        return notes

    def _path(self, note_id: str) -> Path:
        if _STORED_ID_RE.fullmatch(note_id) is None:
            raise HabitLogError("id is not valid")
        root = self.root.absolute()
        path = root / f"{note_id}.json"
        if path.parent != root:
            raise HabitLogError("id is not valid")
        return path

    def _write(self, path: Path, payload: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


def register(router: Any) -> None:
    """Mount the habit-log routes with ``router.add(method, pattern, handler)``."""

    handlers = {
        ("POST", "/api/habit-log"): _handle_detect,
        ("GET", "/api/habit-log"): _handle_list,
        ("GET", "/api/habit-log/{id}"): _handle_get,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def _handle_detect(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        detected = detect_habit_log(_json_object(request))
        if detected is None:
            return {"detected": False}
        note, created_new = _store(request).save(detected)
    except HabitLogError as exc:
        return _error(exc)
    if created_new:
        return (201, note)
    return note


def _handle_list(request: Any) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    try:
        return _store(request).list_notes()
    except HabitLogError as exc:
        return _error(exc)


def _handle_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        params = getattr(request, "params", None) or {}
        return _store(request).get(str(params.get("id", "")))
    except HabitLogError as exc:
        return _error(exc)


def _error(exc: HabitLogError) -> tuple[int, dict[str, Any]]:
    return exc.http_status, {"error": exc.code, "message": str(exc)}


def _store(request: Any) -> HabitLogStore:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        data_dir = default_data_dir()
    return HabitLogStore(data_dir)


def _json_object(request: Any) -> dict[str, Any]:
    parser = getattr(request, "json", None)
    try:
        if callable(parser):
            data = parser()
        else:
            body = getattr(request, "body", b"") or b""
            if isinstance(body, str):
                body = body.encode("utf-8")
            if not body:
                raise HabitLogError("expected a JSON body")
            data = json.loads(body.decode("utf-8"))
    except HabitLogError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HabitLogError("invalid JSON") from exc
    if not isinstance(data, dict):
        raise HabitLogError("JSON body must be an object")
    return data


def _inbox_fields(note: Mapping[str, Any]) -> tuple[str, str, str]:
    if not isinstance(note, Mapping):
        raise HabitLogError("note must be an object")
    values: list[str] = []
    for field in _CREATED_FIELDS:
        if field not in note:
            raise HabitLogError(f"missing {field}")
        value = note[field]
        if not isinstance(value, str):
            raise HabitLogError(f"{field} must be a string")
        values.append(value)
    inbox_id, text, created = values
    if _INBOX_ID_RE.fullmatch(inbox_id) is None:
        raise HabitLogError("id is not valid")
    return inbox_id, text, created


def _clean_habit(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw).strip()
    text = re.sub(r"^[\s.,;:]+", "", text)
    text = re.sub(r"[\s.,;:]+$", "", text)
    text = re.sub(r"(?i)\s+for$", "", text).strip()
    return text


def _date_from_created(created: str) -> str:
    text = created.strip()
    if _DATE_RE.fullmatch(text):
        try:
            datetime.strptime(text, "%Y-%m-%d")
        except ValueError as exc:
            raise HabitLogError("created is not a date") from exc
        return text
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise HabitLogError("created is not a date") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.date().isoformat()


def _stored_note(detected: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(detected, Mapping):
        raise HabitLogError("habit log must be an object")
    derived = detected.get("derived_from")
    if not isinstance(derived, str):
        raise HabitLogError("derived_from is not a valid inbox id")
    habit = detected.get("habit")
    minutes = detected.get("minutes")
    day = detected.get("date")
    if not isinstance(habit, str) or not habit.strip():
        raise HabitLogError("habit is empty")
    if type(minutes) is not int or minutes < 0:
        raise HabitLogError("minutes must be an integer")
    if not isinstance(day, str) or _DATE_RE.fullmatch(day) is None:
        raise HabitLogError("date is not a calendar day")
    if detected.get("chapter") != CHAPTER or detected.get("kind") != KIND:
        raise HabitLogError("habit log must stay in chapter log")
    return {
        "id": log_id_for(derived),
        "habit": habit,
        "minutes": minutes,
        "date": day,
        "chapter": CHAPTER,
        "kind": KIND,
        "derived_from": derived,
    }


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or set(data) != set(_NOTE_FIELDS):
        return None
    return data


def _is_note_file(path: Path) -> bool:
    name = path.name
    if name.startswith(".") or not name.endswith(".json"):
        return False
    return _STORED_ID_RE.fullmatch(name[: -len(".json")]) is not None and path.is_file()


def _lock_for(root: Path) -> threading.Lock:
    key = str(root.absolute())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


__all__ = [
    "API_PREFIX",
    "CHAPTER",
    "KIND",
    "ROUTES",
    "ConflictError",
    "HabitLogError",
    "HabitLogStore",
    "NotFoundError",
    "default_data_dir",
    "detect_habit_log",
    "log_id_for",
    "register",
]
