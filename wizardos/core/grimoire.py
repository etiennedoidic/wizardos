"""File-backed grimoire: one markdown note per file, with optimistic versions.

Storage
-------
Each note is a UTF-8 ``.md`` file in ``$WOS_DATA/grimoire/`` (the ``WOS_DATA``
environment variable, or ``~/wos/data`` when it is unset or blank)::

    <data dir>/grimoire/<id>.md

``Grimoire(data_dir)`` uses that directory instead of the environment.

Header format
-------------
The header is one JSON object (stdlib :mod:`json`) between two marker lines.
JSON is used because it round-trips strings, integers, and arrays with the
standard library; YAML is not in the stdlib, and :mod:`tomllib` cannot write.

::

    ---grimoire
    {"id":"...","author":"human","model":"","category":"lore","kind":"note","created":"2026-12-10T07:12:00.000000Z","version":1,"links":[],"derived_from":[]}
    ---
    markdown body, which may itself contain --- or JSON

* Line 1 is exactly ``---grimoire``.
* Line 2 is a single JSON object with exactly these keys, in this order:
  ``id``, ``author``, ``model``, ``category``, ``kind``, ``created``,
  ``version``, ``links``, ``derived_from``.
* Line 3 is exactly ``---``.
* Everything after the newline that ends line 3 is the body, unchanged.
  The body is not a header field.

Field rules:

* ``id``: ``[A-Za-z0-9][A-Za-z0-9._-]{0,127}``. The file name is ``<id>.md``.
* ``author``: ``human``, ``agent``, or ``system``. This is who authored the
  note. It is set by :meth:`Grimoire.create` and is not changed by update.
* ``model``: free string (model id for an agent note, often empty otherwise).
* ``category``, ``kind``: free strings.
* ``created``: UTC timestamp ``YYYY-MM-DDTHH:MM:SS.ffffffZ`` (a trailing ``Z``
  with no numeric offset). New notes use microsecond precision.
* ``version``: JSON integer, starting at 1 and increasing by 1 on each update.
* ``links``: JSON array of strings (note ids or other references). Not resolved.
* ``derived_from``: JSON array of strings (ids this note was derived from).
  Not resolved.

:func:`parse_note` and :func:`serialize_note` are inverses for any note this
module writes.

Search index
-------------
Notes stay in the markdown files. A disposable SQLite FTS5 index speeds up
search. It lives at ``$WOS_DATA/grimoire-index.sqlite``
(:data:`INDEX_FILENAME` under the data directory, not inside the notes
folder). Deleting that file is safe: the next :class:`Grimoire` start, the
next search, or :meth:`Grimoire.rebuild_index` builds it again from the
``.md`` files.

The index is rebuilt from those files when a :class:`Grimoire` is constructed
and the notes directory already exists, and again whenever the file is
missing or is not a usable index. Handlers reuse one :class:`Grimoire` per
data directory for the life of the process, so that rebuild is the start of
the process and later writes do not rebuild the whole index.
:meth:`Grimoire.create` and :meth:`Grimoire.update` refresh the one note they
just wrote. Indexed text is the body plus header fields that are useful to
search: ``id``, ``author``, ``model``, ``category``, ``kind``, ``links``,
and ``derived_from``.

If this Python's :mod:`sqlite3` was built without FTS5, index operations
raise :class:`SearchUnavailableError` (HTTP 503) with a message that says
FTS5 is not available. :meth:`Grimoire.create` and :meth:`Grimoire.update`
check that before replacing the file.

API
---
:class:`Grimoire` implements ``create``, ``get``, ``list``, ``update``, and
``search``. ``update(note_id, base_version, *, author, body, ...)``.

``update`` is optimistic. ``base_version`` must equal the stored ``version``.
A stale ``base_version`` raises :class:`ConflictError` (HTTP 409) and does
not write. The ``author`` argument is the actor performing the edit, not a
replacement for the stored author.

An agent actor must not edit a note whose stored author is ``human``. That
call raises :class:`ForbiddenError` (HTTP 403) and does not write, including
when ``base_version`` is also stale.

Writes create a temporary file in the grimoire directory, ``fsync`` it, then
``os.replace`` it onto ``<id>.md`` (atomic on the same filesystem). A lock
keyed by the grimoire directory serializes in-process threads so two updates
cannot both observe the same version and both succeed.

Mounting on the HTTP server
---------------------------
This module does not import :mod:`http.server` or ``wizardos.core.server``.
That server loads this module and calls :func:`register`, which mounts
:data:`ROUTES` with ``router.add(method, pattern, handler)``. Patterns are
absolute and sit under ``/api/``. ``{id}`` captures one path segment.

A handler receives the request (``params``, ``query`` values as lists,
``json()``, ``config.data_dir``) and returns a dict or list (the server
sends that as JSON, status 200) or a ``(status, payload)`` pair. Failures
return :func:`api_error`: :class:`ConflictError` is HTTP 409 and
:class:`ForbiddenError` is HTTP 403. Routes, all under :data:`API_PREFIX`
(``/api/grimoire``):

The router uses the first matching pattern. ``GET /api/grimoire/search`` is
registered before ``GET /api/grimoire/{id}`` so the literal segment
``search`` is not captured as a note id. A note whose id is ``search`` can
still be listed and updated; ``GET`` of that path is the search endpoint.

* ``POST /api/grimoire`` → :meth:`Grimoire.create`
  body: ``body``, ``author``, optional ``model``, ``category``, ``kind``,
  ``links``, ``derived_from``, ``id``.
* ``GET /api/grimoire`` → :meth:`Grimoire.list`
  optional query ``author``, ``category``, ``kind``. Returns a JSON array of
  :meth:`Note.to_dict` objects.
* ``GET /api/grimoire/search`` → :meth:`Grimoire.search`
  query ``q``, ``author``, ``category`` (each optional). ``q`` is plain text
  matched against the indexed body and header fields. ``author`` and
  ``category`` are exact header filters. Returns a JSON array of
  :meth:`Note.to_dict` objects.
* ``GET /api/grimoire/{id}`` → :meth:`Grimoire.get`
* ``PUT /api/grimoire/{id}`` → :meth:`Grimoire.update`
  body: ``base_version``, ``author`` (the actor), ``body``, optional
  ``model``, ``category``, ``kind``, ``links``, ``derived_from``.

Status codes from :func:`exception_http_status`:

* :class:`ConflictError` → 409 (stale ``base_version``, or duplicate id)
* :class:`ForbiddenError` → 403 (agent actor, human-authored note)
* :class:`NotFoundError` → 404
* :class:`ValidationError` → 400
* :class:`SearchUnavailableError` → 503 (SQLite has no FTS5)
* any other exception → 500

:func:`api_error` returns ``(status, payload)`` where payload is
``{"error", "message", "status"}`` plus ``id`` and, for conflicts,
``base_version`` and ``version`` when those are known.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

API_PREFIX = "/api/grimoire"

# Disposable FTS5 index. Not a note. Safe to delete; it is rebuilt from files.
INDEX_FILENAME = "grimoire-index.sqlite"
_SCHEMA_VERSION = 1
_FTS5_UNAVAILABLE = (
    "SQLite FTS5 is not available; grimoire search cannot build an index"
)

HEADER_BEGIN = "---grimoire"
HEADER_END = "---"

HEADER_FIELDS = (
    "id",
    "author",
    "model",
    "category",
    "kind",
    "created",
    "version",
    "links",
    "derived_from",
)

AUTHOR_HUMAN = "human"
AUTHOR_AGENT = "agent"
AUTHOR_SYSTEM = "system"
AUTHORS = (AUTHOR_HUMAN, AUTHOR_AGENT, AUTHOR_SYSTEM)

# (HTTP method, path template, Grimoire method name)
# GET /search is registered before GET /{id}. First match wins, and {id}
# would otherwise capture the literal segment "search".
ROUTES = (
    ("POST", API_PREFIX, "create"),
    ("GET", API_PREFIX, "list"),
    ("GET", API_PREFIX + "/search", "search"),
    ("GET", API_PREFIX + "/{id}", "get"),
    ("PUT", API_PREFIX + "/{id}", "update"),
)

_FTS_TOKEN = re.compile(r"\w+")

_INDEX_SCHEMA = """
CREATE TABLE notes (
    id TEXT PRIMARY KEY,
    author TEXT NOT NULL,
    category TEXT NOT NULL,
    model TEXT NOT NULL,
    kind TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX notes_author_category ON notes (author, category);
CREATE VIRTUAL TABLE notes_fts USING fts5(
    id,
    author,
    model,
    category,
    kind,
    body,
    links,
    derived_from,
    tokenize='unicode61 remove_diacritics 1'
);
"""

_directory_locks_guard = threading.Lock()
_directory_locks: dict[str, threading.Lock] = {}

# File name and header id. ASCII only so the path cannot escape the directory.
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class GrimoireError(Exception):
    """Base class for grimoire failures that map to an HTTP status.

    ``http_status`` is what a handler mounted at ``/api/grimoire`` should send.
    """

    http_status = 400

    def __init__(self, message: str, *, note_id: str | None = None) -> None:
        super().__init__(message)
        self.note_id = note_id


class ValidationError(GrimoireError):
    """The note, header, or argument is not valid. HTTP 400."""

    http_status = 400


class NotFoundError(GrimoireError):
    """No note with that id. HTTP 404."""

    http_status = 404


class ForbiddenError(GrimoireError):
    """An agent actor tried to edit a human-authored note. HTTP 403."""

    http_status = 403


class SearchUnavailableError(GrimoireError):
    """This SQLite build has no FTS5, so the search index cannot be built.

    HTTP 503. :meth:`Grimoire.create` and :meth:`Grimoire.update` raise this
    before replacing the note file.
    """

    http_status = 503

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or _FTS5_UNAVAILABLE)


class ConflictError(GrimoireError):
    """The write lost a version race, or the id already exists. HTTP 409.

    ``base_version`` is what the caller sent. ``current_version`` is the
    version stored on disk, when there is one.
    """

    http_status = 409

    def __init__(
        self,
        message: str,
        *,
        note_id: str | None = None,
        base_version: int | None = None,
        current_version: int | None = None,
    ) -> None:
        super().__init__(message, note_id=note_id)
        self.base_version = base_version
        self.current_version = current_version


def exception_http_status(exc: BaseException) -> int:
    """Return the HTTP status a ``/api/grimoire`` handler should send for ``exc``.

    :class:`ConflictError` is 409. :class:`ForbiddenError` is 403.
    :class:`NotFoundError` is 404. :class:`ValidationError` is 400.
    :class:`SearchUnavailableError` is 503. Anything else is 500.
    """

    if isinstance(exc, GrimoireError):
        return exc.http_status
    return 500


def error_body(exc: BaseException) -> dict[str, Any]:
    """JSON object for ``exc``. Safe to hand to ``json.dumps``."""

    body: dict[str, Any] = {
        "error": type(exc).__name__,
        "message": str(exc),
        "status": exception_http_status(exc),
    }
    note_id = getattr(exc, "note_id", None)
    if isinstance(note_id, str):
        body["id"] = note_id
    if isinstance(exc, ConflictError):
        if exc.base_version is not None:
            body["base_version"] = exc.base_version
        if exc.current_version is not None:
            body["version"] = exc.current_version
    return body


def api_error(exc: BaseException) -> tuple[int, dict[str, Any]]:
    """Return ``(http_status, json_body)`` for a ``/api/grimoire`` handler.

    Conflict (stale ``base_version`` or duplicate id) is 409. An agent actor
    editing a human-authored note is 403.
    """

    return exception_http_status(exc), error_body(exc)


def register(router: Any) -> None:
    """Mount the grimoire API on ``router`` under ``/api/grimoire``.

    ``wizardos.core.server`` calls this when it loads the module as a plugin.
    The only router method used is ``add(method, pattern, handler)``, once
    per entry in :data:`ROUTES`. Handlers return a note dict, a list of note
    dicts, or :func:`api_error` ``(status, payload)``. Notes are stored under
    ``request.config.data_dir`` (otherwise :func:`default_data_dir`).
    """

    handlers = {
        "create": _handle_create,
        "list": _handle_list,
        "search": _handle_search,
        "get": _handle_get,
        "update": _handle_update,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def _handle_create(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        kwargs: dict[str, Any] = {}
        for field in ("model", "category", "kind", "links", "derived_from"):
            if field in data:
                kwargs[field] = data[field]
        if "id" in data:
            kwargs["note_id"] = data["id"]
        note = _store(request).create(
            _required(data, "body"),
            author=_required(data, "author"),
            **kwargs,
        )
        return note.to_dict()
    except GrimoireError as exc:
        return api_error(exc)


def _handle_list(request: Any) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    try:
        notes = _store(request).list(
            author=_query_first(request, "author"),
            category=_query_first(request, "category"),
            kind=_query_first(request, "kind"),
        )
        return [note.to_dict() for note in notes]
    except GrimoireError as exc:
        return api_error(exc)


def _handle_search(request: Any) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    try:
        notes = _store(request).search(
            _query_first(request, "q"),
            author=_query_first(request, "author"),
            category=_query_first(request, "category"),
        )
        return [note.to_dict() for note in notes]
    except GrimoireError as exc:
        return api_error(exc)


def _handle_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        return _store(request).get(request.params["id"]).to_dict()
    except GrimoireError as exc:
        return api_error(exc)


def _handle_update(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        kwargs: dict[str, Any] = {}
        for field in ("model", "category", "kind", "links", "derived_from"):
            if field in data:
                kwargs[field] = data[field]
        note = _store(request).update(
            request.params["id"],
            _required(data, "base_version"),
            author=_required(data, "author"),
            body=_required(data, "body"),
            **kwargs,
        )
        return note.to_dict()
    except GrimoireError as exc:
        return api_error(exc)


_stores_guard = threading.Lock()
_stores: dict[str, Grimoire] = {}


def _open_grimoire(data_dir: str | Path | None) -> Grimoire:
    """Return the process-wide :class:`Grimoire` for ``data_dir``.

    The first call constructs it, which rebuilds the search index when the
    notes directory already exists. Later calls reuse that object so writes
    update the index instead of rebuilding it on every request.
    """

    if data_dir is None:
        resolved = default_data_dir().expanduser().resolve()
    else:
        resolved = Path(data_dir).expanduser().resolve()
    key = str(resolved)
    with _stores_guard:
        existing = _stores.get(key)
        if existing is not None:
            return existing
    store = Grimoire(resolved)
    with _stores_guard:
        existing = _stores.get(key)
        if existing is not None:
            return existing
        _stores[key] = store
        return store


def _store(request: Any) -> Grimoire:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    return _open_grimoire(data_dir)


def _json_object(request: Any) -> dict[str, Any]:
    data = request.json()
    if not isinstance(data, dict):
        raise ValidationError("JSON body must be an object")
    return data


def _required(payload: Mapping[str, Any], field: str) -> Any:
    if field not in payload:
        raise ValidationError(f"missing {field}")
    return payload[field]


def _query_first(request: Any, name: str) -> Any:
    """First ``parse_qs`` value for ``name``. Missing or empty means no filter."""

    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str) or not isinstance(values, Sequence) or len(values) == 0:
        return None
    return values[0]


@dataclass(frozen=True, slots=True)
class Note:
    """One grimoire note as stored in its header plus markdown body."""

    id: str
    author: str
    model: str
    category: str
    kind: str
    created: str
    version: int
    links: tuple[str, ...]
    derived_from: tuple[str, ...]
    body: str

    def to_dict(self) -> dict[str, Any]:
        """Header fields followed by ``body``, suitable for a JSON response."""

        payload = _header_dict(self)
        payload["body"] = self.body
        return payload


def default_data_dir() -> Path:
    """Return ``$WOS_DATA`` or ``~/wos/data`` when the variable is unset or blank."""

    raw = os.environ.get("WOS_DATA", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / "wos" / "data"


def parse_note(text: str) -> Note:
    """Parse a grimoire markdown document into a :class:`Note`."""

    if not isinstance(text, str):
        raise ValidationError("note text must be a string")
    prefix = HEADER_BEGIN + "\n"
    if not text.startswith(prefix):
        raise ValidationError("missing ---grimoire header")
    rest = text[len(prefix) :]
    line_end = rest.find("\n")
    if line_end < 0:
        raise ValidationError("truncated grimoire header")
    raw_json = rest[:line_end]
    rest = rest[line_end + 1 :]
    end_marker = HEADER_END + "\n"
    if rest.startswith(end_marker):
        body = rest[len(end_marker) :]
    elif rest == HEADER_END:
        body = ""
    else:
        raise ValidationError("missing --- header terminator")
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"grimoire header is not JSON: {exc.msg}") from exc
    if not isinstance(payload, dict):
        raise ValidationError("grimoire header must be a JSON object")
    return _note_from_header(payload, body)


def serialize_note(note: Note) -> str:
    """Serialize ``note`` to the on-disk grimoire markdown format."""

    if not isinstance(note, Note):
        raise ValidationError("serialize_note expects a Note")
    _validate_components(
        note_id=note.id,
        author=note.author,
        model=note.model,
        category=note.category,
        kind=note.kind,
        created=note.created,
        version=note.version,
        links=note.links,
        derived_from=note.derived_from,
        body=note.body,
    )
    line = json.dumps(
        _header_dict(note),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"{HEADER_BEGIN}\n{line}\n{HEADER_END}\n{note.body}"


class Grimoire:
    """Notes stored as markdown files under ``<data_dir>/grimoire/``.

    ``data_dir`` defaults to :func:`default_data_dir`. The notes directory is
    created on the first write, not when the object is constructed. When that
    directory already exists, ``__init__`` rebuilds the disposable FTS5 index
    at ``<data_dir>/grimoire-index.sqlite`` from the markdown files.

    Thread safety: every ``create``, ``get``, ``list``, ``update``,
    ``search``, and ``rebuild_index`` holds a process-wide lock for this
    grimoire directory, so concurrent threads sharing a store (or two stores
    pointed at the same directory) cannot interleave a version check with a
    write. Each note write is a temp file in that directory plus
    :func:`os.replace`. The index is a second file in the data directory and
    is replaced the same way when it is rebuilt.
    """

    def __init__(self, data_dir: str | Path | None = None) -> None:
        if data_dir is None:
            data_dir = default_data_dir()
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.root = self.data_dir / "grimoire"
        self.index_path = self.data_dir / INDEX_FILENAME
        self._lock = _directory_lock(self.root)
        if self.root.is_dir():
            self.rebuild_index()

    def create(
        self,
        body: str,
        *,
        author: str,
        model: str = "",
        category: str = "",
        kind: str = "",
        links: Sequence[str] | None = None,
        derived_from: Sequence[str] | None = None,
        note_id: str | None = None,
    ) -> Note:
        """Create a note at version 1.

        ``author`` is stored on the note and does not change later.
        ``note_id`` is generated (UUID) when omitted. A duplicate id raises
        :class:`ConflictError` (HTTP 409). After the file is replaced, the
        search index is updated. :class:`SearchUnavailableError` is raised
        before that write when FTS5 is missing.
        """

        if note_id is None:
            note_id = str(uuid.uuid4())
        link_values = _require_string_list(links, "links")
        derived_values = _require_string_list(derived_from, "derived_from")
        created = _now_utc()
        _validate_components(
            note_id=note_id,
            author=author,
            model=model,
            category=category,
            kind=kind,
            created=created,
            version=1,
            links=link_values,
            derived_from=derived_values,
            body=body,
        )
        note = Note(
            id=note_id,
            author=author,
            model=model,
            category=category,
            kind=kind,
            created=created,
            version=1,
            links=link_values,
            derived_from=derived_values,
            body=body,
        )
        path = self._path_for(note.id)
        with self._lock:
            if path.is_symlink() or path.exists():
                raise ConflictError(
                    f"note already exists: {note.id}",
                    note_id=note.id,
                )
            _require_fts5()
            _atomic_write(path, serialize_note(note))
            self._sync_index_locked(note)
        return note

    def get(self, note_id: str) -> Note:
        """Return the note ``note_id``, or raise :class:`NotFoundError`."""

        _validate_id(note_id)
        with self._lock:
            return self._read(note_id)

    def list(
        self,
        *,
        author: str | None = None,
        category: str | None = None,
        kind: str | None = None,
    ) -> list[Note]:
        """Return notes sorted by ``created``, then ``id``.

        Optional filters match the stored header fields exactly. A missing
        grimoire directory is an empty list. A file that is not valid grimoire
        markdown raises :class:`ValidationError`.
        """

        if author is not None:
            _require_author(author)
        if category is not None:
            _require_text(category, "category")
        if kind is not None:
            _require_text(kind, "kind")
        with self._lock:
            notes = self._read_all()
        if author is not None:
            notes = [note for note in notes if note.author == author]
        if category is not None:
            notes = [note for note in notes if note.category == category]
        if kind is not None:
            notes = [note for note in notes if note.kind == kind]
        return notes

    def update(
        self,
        note_id: str,
        base_version: int,
        *,
        author: str,
        body: str,
        model: str | None = None,
        category: str | None = None,
        kind: str | None = None,
        links: Sequence[str] | None = None,
        derived_from: Sequence[str] | None = None,
    ) -> Note:
        """Replace the body (and any metadata passed) if ``base_version`` matches.

        ``author`` is the actor. It is not written over the stored author.
        An ``agent`` actor updating a ``human`` note raises
        :class:`ForbiddenError` (HTTP 403). A ``base_version`` other than the
        stored version raises :class:`ConflictError` (HTTP 409). The forbidden
        check wins when both apply, so an agent is not told to retry.

        Omitted ``model``, ``category``, ``kind``, ``links``, and
        ``derived_from`` stay as they are. ``created`` and ``author`` stay
        as they are. ``version`` becomes the stored version plus one.
        After the file is replaced, the search index is updated.
        :class:`SearchUnavailableError` is raised before that write when
        FTS5 is missing, and only after the forbidden and version checks.
        """

        _validate_id(note_id)
        _require_version(base_version, "base_version")
        _require_author(author)
        _require_text(body, "body")
        if model is not None:
            _require_text(model, "model")
        if category is not None:
            _require_text(category, "category")
        if kind is not None:
            _require_text(kind, "kind")
        new_links = None if links is None else _require_string_list(links, "links")
        new_derived = (
            None
            if derived_from is None
            else _require_string_list(derived_from, "derived_from")
        )
        with self._lock:
            current = self._read(note_id)
            if author == AUTHOR_AGENT and current.author == AUTHOR_HUMAN:
                raise ForbiddenError(
                    f"agent cannot edit human-authored note {current.id}",
                    note_id=current.id,
                )
            if base_version != current.version:
                raise ConflictError(
                    f"version conflict for {current.id}: "
                    f"base_version {base_version} != current {current.version}",
                    note_id=current.id,
                    base_version=base_version,
                    current_version=current.version,
                )
            updated = Note(
                id=current.id,
                author=current.author,
                model=current.model if model is None else model,
                category=current.category if category is None else category,
                kind=current.kind if kind is None else kind,
                created=current.created,
                version=current.version + 1,
                links=current.links if new_links is None else new_links,
                derived_from=current.derived_from if new_derived is None else new_derived,
                body=body,
            )
            _require_fts5()
            _atomic_write(self._path_for(updated.id), serialize_note(updated))
            self._sync_index_locked(updated)
            return updated

    def search(
        self,
        q: str | None = None,
        *,
        author: str | None = None,
        category: str | None = None,
    ) -> list[Note]:
        """Return notes matching ``q`` and optional exact header filters.

        ``q`` is plain text. Words in it are matched against the body and
        the indexed header fields (``id``, ``author``, ``model``,
        ``category``, ``kind``, ``links``, ``derived_from``). A missing or
        blank ``q`` does not constrain the text. A non-blank ``q`` with no
        word characters matches nothing. ``author`` and ``category`` match
        the stored header exactly, as in :meth:`list`.

        Hits come from the FTS index. Each hit is then read from its
        markdown file, which is what the returned :class:`Note` contains.
        With no ``q``, notes are ordered by ``created``, then ``id``. With
        a ``q``, closer matches come first and ties break by ``created``,
        then ``id``.

        A missing or unreadable index is rebuilt from the files first.
        :class:`SearchUnavailableError` (HTTP 503) is raised when SQLite
        has no FTS5.
        """

        if q is not None:
            q = _require_text(q, "q")
        if author is not None:
            _require_author(author)
        if category is not None:
            _require_text(category, "category")
        match: str | None = None
        if q is not None and q.strip():
            match = _fts_match_query(q)
            if match is None:
                return []
        with self._lock:
            _require_fts5()
            ids = self._search_ids_locked(match, author, category)
            notes: list[Note] = []
            for note_id in ids:
                try:
                    notes.append(self._read(note_id))
                except NotFoundError:
                    continue
            return notes

    def rebuild_index(self) -> int:
        """Rebuild the disposable FTS index from the markdown files.

        Returns the number of notes indexed. Raises
        :class:`SearchUnavailableError` when SQLite has no FTS5. An empty
        or missing notes directory indexes zero notes.
        """

        with self._lock:
            _require_fts5()
            notes = self._read_all()
            self._write_index_locked(notes)
            return len(notes)

    def _path_for(self, note_id: str) -> Path:
        _validate_id(note_id)
        path = self.root / f"{note_id}.md"
        # resolve() without the file existing still normalizes "..".
        if path.resolve().parent != self.root.resolve():
            raise ValidationError(f"invalid note id: {note_id}", note_id=note_id)
        return path

    def _read(self, note_id: str) -> Note:
        path = self._path_for(note_id)
        if path.is_symlink():
            raise ValidationError(
                f"refusing to follow symlink: {path.name}",
                note_id=note_id,
            )
        if not path.is_file():
            raise NotFoundError(f"note not found: {note_id}", note_id=note_id)
        note = _load_file(path)
        if note.id != note_id:
            raise ValidationError(
                f"note id {note.id} does not match filename {path.name}",
                note_id=note.id,
            )
        return note

    def _read_all(self) -> list[Note]:
        if not self.root.is_dir():
            return []
        notes: list[Note] = []
        for path in self.root.iterdir():
            if path.name.startswith("."):
                continue
            if path.suffix != ".md":
                continue
            if not path.is_file() or path.is_symlink():
                raise ValidationError(f"refusing to read {path.name}")
            note = _load_file(path)
            if note.id != path.stem:
                raise ValidationError(
                    f"note id {note.id} does not match filename {path.name}",
                    note_id=note.id,
                )
            notes.append(note)
        notes.sort(key=lambda note: (note.created, note.id))
        return notes

    def _sync_index_locked(self, note: Note) -> None:
        """Refresh ``note`` in the index. Rebuild from files when it is missing."""

        if not self._index_usable():
            self._write_index_locked(self._read_all())
            return
        self._upsert_locked(note)

    def _search_ids_locked(
        self,
        match: str | None,
        author: str | None,
        category: str | None,
    ) -> list[str]:
        if not self._index_usable():
            self._write_index_locked(self._read_all())
        conn = sqlite3.connect(self.index_path, timeout=5.0)
        try:
            try:
                rows = conn.execute(
                    *_search_sql(match, author, category),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                _reraise_fts5(exc)
                if "syntax error" in str(exc).lower():
                    raise ValidationError(f"invalid search query: {exc}") from exc
                raise
        finally:
            conn.close()
        return [row[0] for row in rows]

    def _index_usable(self) -> bool:
        if not self.index_path.is_file():
            return False
        try:
            conn = sqlite3.connect(self.index_path, timeout=5.0)
        except sqlite3.Error:
            return False
        try:
            try:
                version = conn.execute("PRAGMA user_version").fetchone()
                if version is None or version[0] != _SCHEMA_VERSION:
                    return False
                found = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE name IN ('notes', 'notes_fts')"
                    )
                }
            except sqlite3.Error:
                return False
        finally:
            conn.close()
        return found == {"notes", "notes_fts"}

    def _write_index_locked(self, notes: Sequence[Note]) -> None:
        """Replace the index file with ``notes``. The caller holds the lock."""

        _require_fts5()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        descriptor, tmp_name = tempfile.mkstemp(
            prefix=".grimoire-index-",
            suffix=".tmp",
            dir=self.data_dir,
        )
        os.close(descriptor)
        tmp_path = Path(tmp_name)
        try:
            _fill_index(tmp_path, notes)
            self._remove_sidecars()
            os.replace(tmp_path, self.index_path)
        except sqlite3.OperationalError as exc:
            _reraise_fts5(exc)
            raise
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            for suffix in ("-wal", "-shm", "-journal"):
                leftover = Path(str(tmp_path) + suffix)
                if leftover.exists():
                    try:
                        leftover.unlink()
                    except OSError:
                        pass

    def _upsert_locked(self, note: Note) -> None:
        conn = sqlite3.connect(self.index_path, timeout=5.0)
        try:
            conn.execute(
                """
                INSERT INTO notes (id, author, category, model, kind, created)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    author = excluded.author,
                    category = excluded.category,
                    model = excluded.model,
                    kind = excluded.kind,
                    created = excluded.created
                """,
                (
                    note.id,
                    note.author,
                    note.category,
                    note.model,
                    note.kind,
                    note.created,
                ),
            )
            conn.execute("DELETE FROM notes_fts WHERE id = ?", (note.id,))
            conn.execute(
                """
                INSERT INTO notes_fts (
                    id, author, model, category, kind, body, links, derived_from
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                _fts_row(note),
            )
            conn.commit()
        finally:
            conn.close()

    def _remove_sidecars(self) -> None:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(self.index_path) + suffix)
            try:
                sidecar.unlink()
            except OSError:
                pass


def _directory_lock(directory: Path) -> threading.Lock:
    key = str(directory)
    with _directory_locks_guard:
        lock = _directory_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _directory_locks[key] = lock
        return lock


def _atomic_write(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a temp file in the same directory and replace.

    ``os.replace`` is atomic when the temp file and the destination are on
    the same filesystem, which they are because the temp file is created in
    the destination directory. The temp name starts with ``.`` and does not
    use a ``.md`` suffix, so a crash leftover is not listed as a note.
    """

    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".note-", suffix=".tmp", dir=directory)
    tmp_path = Path(tmp_name)
    replaced = False
    try:
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        replaced = True
    finally:
        if not replaced and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    _fsync_directory(directory)


def _fsync_directory(directory: Path) -> None:
    """Best-effort directory fsync. The file is already replaced if this fails."""

    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        try:
            os.fsync(descriptor)
        except OSError:
            return
    finally:
        os.close(descriptor)


def _load_file(path: Path) -> Note:
    try:
        with path.open("r", encoding="utf-8", newline="\n") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise ValidationError(f"note is not utf-8: {path.name}") from exc
    try:
        return parse_note(text)
    except ValidationError as exc:
        if exc.note_id is None:
            raise ValidationError(f"{path.name}: {exc}", note_id=None) from exc
        raise


def _header_dict(note: Note) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": note.id,
        "author": note.author,
        "model": note.model,
        "category": note.category,
        "kind": note.kind,
        "created": note.created,
        "version": note.version,
        "links": list(note.links),
        "derived_from": list(note.derived_from),
    }
    return {key: values[key] for key in HEADER_FIELDS}


def _note_from_header(payload: Mapping[str, Any], body: str) -> Note:
    keys = set(payload)
    expected = set(HEADER_FIELDS)
    if keys != expected:
        missing = sorted(expected - keys)
        extra = sorted(keys - expected)
        detail = []
        if missing:
            detail.append("missing " + ", ".join(missing))
        if extra:
            detail.append("unexpected " + ", ".join(extra))
        raise ValidationError("grimoire header fields: " + "; ".join(detail))
    note_id = _validate_id(payload["id"])
    try:
        author = _require_author(payload["author"])
        model = _require_text(payload["model"], "model")
        category = _require_text(payload["category"], "category")
        kind = _require_text(payload["kind"], "kind")
        created = _require_created(payload["created"])
        version = _require_version(payload["version"], "version")
        links = _require_string_list(payload["links"], "links")
        derived_from = _require_string_list(payload["derived_from"], "derived_from")
        _require_text(body, "body")
    except ValidationError as exc:
        raise ValidationError(str(exc), note_id=note_id) from exc
    return Note(
        id=note_id,
        author=author,
        model=model,
        category=category,
        kind=kind,
        created=created,
        version=version,
        links=links,
        derived_from=derived_from,
        body=body,
    )


def _validate_components(
    *,
    note_id: object,
    author: object,
    model: object,
    category: object,
    kind: object,
    created: object,
    version: object,
    links: object,
    derived_from: object,
    body: object,
) -> None:
    checked_id = _validate_id(note_id)
    try:
        _require_author(author)
        _require_text(model, "model")
        _require_text(category, "category")
        _require_text(kind, "kind")
        _require_created(created)
        _require_version(version, "version")
        _require_string_list(links, "links")
        _require_string_list(derived_from, "derived_from")
        _require_text(body, "body")
    except ValidationError as exc:
        raise ValidationError(str(exc), note_id=checked_id) from exc


def _validate_id(note_id: object) -> str:
    if not isinstance(note_id, str) or _ID_RE.fullmatch(note_id) is None:
        if isinstance(note_id, str) and note_id:
            raise ValidationError(f"invalid note id: {note_id}", note_id=note_id)
        raise ValidationError("id must be a non-empty string")
    return note_id


def _require_author(author: object) -> str:
    if author not in AUTHORS:
        raise ValidationError(
            "author must be one of human, agent, system"
            + (f", not {author!r}" if isinstance(author, str) else "")
        )
    return str(author)


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value


def _require_version(value: object, field: str) -> int:
    # bool is a subclass of int; a JSON true must not count as version 1.
    if type(value) is not int:
        raise ValidationError(f"{field} must be an integer")
    if value < 1:
        raise ValidationError(f"{field} must be >= 1")
    return value


def _require_created(value: object) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValidationError("created must be a UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValidationError(f"created is not ISO-8601: {value}") from exc
    if parsed.tzinfo is None:
        raise ValidationError("created must be timezone-aware UTC")
    return value


def _require_string_list(value: object, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValidationError(f"{field} must be a list of strings")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValidationError(f"{field}[{index}] must be a string")
        items.append(item)
    return tuple(items)


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _require_fts5() -> None:
    """Raise :class:`SearchUnavailableError` when FTS5 cannot be created."""

    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.execute("CREATE VIRTUAL TABLE _grimoire_fts5_probe USING fts5(x)")
            conn.execute("DROP TABLE _grimoire_fts5_probe")
        except sqlite3.OperationalError as exc:
            _reraise_fts5(exc)
            raise
    finally:
        conn.close()


def _reraise_fts5(exc: sqlite3.OperationalError) -> None:
    detail = str(exc).lower()
    if "fts5" in detail and ("no such module" in detail or "not available" in detail):
        raise SearchUnavailableError() from exc


def _fts_match_query(text: str) -> str | None:
    """Turn plain text into an FTS5 AND of quoted words, or None if there are none."""

    tokens = _FTS_TOKEN.findall(text)
    if not tokens:
        return None
    return " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _fts_row(note: Note) -> tuple[str, str, str, str, str, str, str, str]:
    return (
        note.id,
        note.author,
        note.model,
        note.category,
        note.kind,
        note.body,
        " ".join(note.links),
        " ".join(note.derived_from),
    )


def _fill_index(path: Path, notes: Sequence[Note]) -> None:
    conn = sqlite3.connect(path, timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=DELETE").fetchone()
        try:
            conn.executescript(_INDEX_SCHEMA)
        except sqlite3.OperationalError as exc:
            _reraise_fts5(exc)
            raise
        conn.executemany(
            """
            INSERT INTO notes (id, author, category, model, kind, created)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (note.id, note.author, note.category, note.model, note.kind, note.created)
                for note in notes
            ],
        )
        conn.executemany(
            """
            INSERT INTO notes_fts (
                id, author, model, category, kind, body, links, derived_from
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [_fts_row(note) for note in notes],
        )
        conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        conn.commit()
    finally:
        conn.close()


def _search_sql(
    match: str | None,
    author: str | None,
    category: str | None,
) -> tuple[str, list[str]]:
    params: list[str] = []
    if match is None:
        sql = "SELECT id FROM notes"
        where: list[str] = []
        if author is not None:
            where.append("author = ?")
            params.append(author)
        if category is not None:
            where.append("category = ?")
            params.append(category)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created, id"
        return sql, params
    sql = (
        "SELECT notes.id FROM notes_fts "
        "JOIN notes ON notes.id = notes_fts.id "
        "WHERE notes_fts MATCH ?"
    )
    params.append(match)
    if author is not None:
        sql += " AND notes.author = ?"
        params.append(author)
    if category is not None:
        sql += " AND notes.category = ?"
        params.append(category)
    sql += " ORDER BY bm25(notes_fts), notes.created, notes.id"
    return sql, params


__all__ = [
    "API_PREFIX",
    "AUTHORS",
    "AUTHOR_AGENT",
    "AUTHOR_HUMAN",
    "AUTHOR_SYSTEM",
    "HEADER_BEGIN",
    "HEADER_END",
    "HEADER_FIELDS",
    "INDEX_FILENAME",
    "ROUTES",
    "ConflictError",
    "ForbiddenError",
    "Grimoire",
    "GrimoireError",
    "NotFoundError",
    "Note",
    "SearchUnavailableError",
    "ValidationError",
    "api_error",
    "default_data_dir",
    "error_body",
    "exception_http_status",
    "parse_note",
    "register",
    "serialize_note",
]
