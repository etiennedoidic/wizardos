"""Grimoire inbox: keep every arrival, as a note or a blob plus a note.

This module does not import :mod:`http.server`. The server loads it and calls
:func:`register`. Patterns sit under ``/api/``. ``{id}`` captures one segment.
A handler returns a dict, a ``(status, payload)`` pair, or a
``wizardos.core.server.Response`` for a file download.

The inbox is its own store under ``$WOS_DATA/inbox/``. It does not read the
grimoire search index or any other component's files. Text it accepts is also
written, through the grimoire note format, as a human-authored note in the
``inbox`` chapter (``$WOS_DATA/grimoire/inbox/<id>.md``). A file is a blob in
the inbox store plus a small note in that same chapter that names the blob.

No model is consulted. ``WOS_AI=off`` changes nothing here.

What is kept
------------
``POST /api/inbox`` accepts:

* ``text/plain`` (charset honored when Python knows it; a missing
  content type is treated the same way). A ``Content-Disposition``
  filename stores the original bytes as a file instead, so the name
  is not dropped.
* a JSON object with a string ``text`` field (``application/json`` or
  ``+json``)
* ``application/x-www-form-urlencoded`` with a ``text`` field (other fields
  are kept too, as their own notes)
* any other body, including a raw file of any content type
* ``multipart/form-data``, parsed with the stdlib :mod:`email` parser (not
  :mod:`cgi`). Each file part is a blob. A ``text`` field is a note. Every
  other part is kept as a blob.

Empty bodies, odd encodings, and unknown types are stored. Bytes that are
not valid text in the declared charset are stored unchanged as a file, not
rejected and not replaced with a substitute character.

The only rejection is size. A body larger than :data:`DEFAULT_MAX_BYTES`
(50 MiB), or ``WOS_INBOX_MAX_BYTES`` when that is set, or
``config.inbox_max_bytes`` when the server config has it, returns HTTP 413.
The message names the limit and the variable. Nothing is written. The HTTP
server also refuses to read more than ``WOS_MAX_BODY`` (default 50 MiB, see
:class:`wizardos.core.server.ServerConfig`). Keep ``WOS_MAX_BODY`` at least
as large as ``WOS_INBOX_MAX_BYTES``.

Storage
-------
::

    $WOS_DATA/inbox/items/<id>.json
    $WOS_DATA/inbox/blobs/<id>          files only
    $WOS_DATA/grimoire/inbox/<id>.md    human-authored grimoire note

The record keeps ``id``, ``received`` (UTC, microsecond, ``Z``), ``kind``
(``text`` or ``file``), ``filename``, ``content_type``, ``size``, ``sha256``,
``note_path``, ``note_id``, and ``text`` (the received text, or null for a
file). ``size`` and ``sha256`` are of the UTF-8 text or of the original
file bytes.

Routes
------
* ``POST /api/inbox`` → one or more items, HTTP 201, body
  ``{"items": [...]}`` in the order they were received.
* ``GET /api/inbox`` → ``{"items": [...]}`` newest first. Optional query
  ``limit`` (integer >= 1).
* ``GET /api/inbox/{id}`` → the record for text, or the original bytes for
  a file (``Content-Type`` preserved, ``Content-Disposition`` when the
  upload had a filename).

Client
------
:class:`InboxClient` speaks HTTP to a host URL and stores nothing. The URL
comes from :func:`host_url`: ``config.host_url``, then ``WOS_URL``, then
``http://127.0.0.1:$WOS_PORT`` (port 8733 when unset).
"""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import HTTP
from pathlib import Path
from typing import Any

from wizardos.core.grimoire import (
    AUTHOR_HUMAN,
    Note,
    _directory_lock,
    default_data_dir,
    serialize_note,
)

API_PREFIX = "/api/inbox"
CHAPTER = "inbox"
DEFAULT_MAX_BYTES = 50 * 1024 * 1024
KIND_TEXT = "text"
KIND_FILE = "file"

ROUTES = (
    ("POST", API_PREFIX, "post"),
    ("GET", API_PREFIX, "list"),
    ("GET", API_PREFIX + "/{id}", "get"),
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_directory_locks_guard = threading.Lock()
_directory_locks: dict[str, threading.Lock] = {}


class InboxError(Exception):
    """A failure the inbox API returns as JSON."""

    http_status = 400
    error = "bad_request"

    def __init__(self, message: str) -> None:
        super().__init__(message)


class PayloadTooLarge(InboxError):
    """The body is over the configured maximum. HTTP 413. Nothing is stored."""

    http_status = 413
    error = "payload_too_large"


class NotFound(InboxError):
    """No inbox item with that id. HTTP 404."""

    http_status = 404
    error = "not_found"


def api_error(exc: InboxError) -> tuple[int, dict[str, Any]]:
    """Return ``(http_status, json_body)`` for an inbox handler."""

    return exc.http_status, {
        "error": exc.error,
        "message": str(exc),
        "status": exc.http_status,
    }


def register(router: Any) -> None:
    """Mount the inbox API on ``router`` under ``/api/inbox``."""

    handlers = {
        "post": _handle_post,
        "list": _handle_list,
        "get": _handle_get,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def host_url(config: Any = None) -> str:
    """Host URL for a thin client.

    ``config.host_url`` wins, then ``WOS_URL``, then
    ``http://127.0.0.1:$WOS_PORT`` (8733 when the variable is unset).
    """

    if config is not None:
        explicit = getattr(config, "host_url", None)
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip().rstrip("/")
    env = os.environ.get("WOS_URL", "").strip()
    if env:
        return env.rstrip("/")
    port = os.environ.get("WOS_PORT", "").strip() or "8733"
    return f"http://127.0.0.1:{port}"


def resolve_max_bytes(config: Any = None, explicit: Any = None) -> int:
    """Return the inbox body limit in bytes.

    ``explicit``, then ``config.inbox_max_bytes``, then
    ``WOS_INBOX_MAX_BYTES``, then :data:`DEFAULT_MAX_BYTES`.
    """

    if explicit is not None:
        return _parse_max(explicit, "inbox max bytes")
    if config is not None:
        raw = getattr(config, "inbox_max_bytes", None)
        if raw is not None:
            return _parse_max(raw, "inbox_max_bytes")
    env = os.environ.get("WOS_INBOX_MAX_BYTES", "")
    if isinstance(env, str) and env.strip():
        return _parse_max(env.strip(), "WOS_INBOX_MAX_BYTES")
    return DEFAULT_MAX_BYTES


@dataclass(frozen=True, slots=True)
class Item:
    """One kept arrival. ``text`` is null when ``kind`` is ``file``."""

    id: str
    received: str
    kind: str
    filename: str | None
    content_type: str
    size: int
    sha256: str
    note_path: str
    note_id: str
    text: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "received": self.received,
            "kind": self.kind,
            "filename": self.filename,
            "content_type": self.content_type,
            "size": self.size,
            "sha256": self.sha256,
            "note_path": self.note_path,
            "note_id": self.note_id,
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class _Draft:
    kind: str
    text: str | None
    data: bytes | None
    content_type: str
    filename: str | None


class Inbox:
    """Items under ``<data_dir>/inbox`` and notes under ``grimoire/inbox``.

    ``data_dir`` defaults to :func:`wizardos.core.grimoire.default_data_dir`.
    Directories are created on the first write. A process-wide lock per
    inbox directory serializes writers. The note write also holds the
    grimoire directory lock so it does not tear a note the chapter API is
    replacing.
    """

    def __init__(self, data_dir: str | Path | None = None, *, max_bytes: Any = None) -> None:
        if data_dir is None:
            data_dir = default_data_dir()
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.root = self.data_dir / "inbox"
        self.grimoire_root = self.data_dir / "grimoire"
        self.chapter = self.grimoire_root / CHAPTER
        self.max_bytes = resolve_max_bytes(explicit=max_bytes)
        self._lock = _inbox_lock(self.root)
        self._note_lock = _directory_lock(self.grimoire_root)

    def accept(
        self,
        body: bytes,
        *,
        content_type: str = "",
        content_disposition: str = "",
    ) -> list[Item]:
        """Store ``body``. Raises :class:`PayloadTooLarge` before any write."""

        if isinstance(body, bytearray):
            body = bytes(body)
        if not isinstance(body, bytes):
            raise InboxError("request body must be bytes")
        if len(body) > self.max_bytes:
            raise PayloadTooLarge(
                f"request body is {len(body)} bytes, which exceeds the inbox "
                f"maximum of {self.max_bytes} bytes (WOS_INBOX_MAX_BYTES)"
            )
        drafts = _classify(body, content_type or "", content_disposition or "")
        base = datetime.now(timezone.utc)
        items: list[Item] = []
        for index, draft in enumerate(drafts):
            received = (base + timedelta(microseconds=index)).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ"
            )
            items.append(self._commit(draft, received))
        return items

    def list_items(self, *, limit: int | None = None) -> list[Item]:
        """Return items newest ``received`` first, then ``id``.

        ``limit`` must be an integer >= 1 when it is passed. A missing inbox
        directory is an empty list.
        """

        if limit is not None and (type(limit) is not int or limit < 1):
            raise InboxError("limit must be an integer >= 1")
        with self._lock:
            items = self._read_all()
        items.sort(key=lambda item: (item.received, item.id), reverse=True)
        if limit is not None:
            return items[:limit]
        return items

    def get(self, item_id: str) -> Item:
        """Return one record, or raise :class:`NotFound`."""

        _validate_id(item_id)
        path = self._item_path(item_id)
        with self._lock:
            if path.is_symlink() or not path.is_file():
                raise NotFound(f"inbox item not found: {item_id}")
            return _load_item(path)

    def read_blob(self, item_id: str) -> bytes:
        """Return the original file bytes. Text items raise :class:`InboxError`."""

        item = self.get(item_id)
        if item.kind != KIND_FILE:
            raise InboxError(f"inbox item is not a file: {item_id}")
        path = self._blob_path(item_id)
        with self._lock:
            if path.is_symlink() or not path.is_file():
                raise NotFound(f"inbox blob not found: {item_id}")
            if not _inside(self.root.resolve(), path.resolve()):
                raise InboxError("refusing to read outside the inbox store")
            return path.read_bytes()

    def _commit(self, draft: _Draft, received: str) -> Item:
        item_id = str(uuid.uuid4())
        if draft.kind == KIND_TEXT:
            text = draft.text if draft.text is not None else ""
            payload = text.encode("utf-8")
            filename = None
            content_type = "text/plain; charset=utf-8"
            note_body = text
            stored_text: str | None = text
        else:
            payload = draft.data if draft.data is not None else b""
            text = None
            filename = draft.filename
            content_type = _safe_header(draft.content_type) or "application/octet-stream"
            stored_text = None
            note_body = ""
        digest = hashlib.sha256(payload).hexdigest()
        item = Item(
            id=item_id,
            received=received,
            kind=draft.kind,
            filename=filename,
            content_type=content_type,
            size=len(payload),
            sha256=digest,
            note_path=f"{CHAPTER}/{item_id}.md",
            note_id=item_id,
            text=stored_text,
        )
        if draft.kind == KIND_FILE:
            note_body = _file_note_body(item)
        with self._lock:
            blob_written = False
            note_written = False
            try:
                if draft.kind == KIND_FILE:
                    self._write_blob(item_id, payload)
                    blob_written = True
                self._write_note(item, note_body)
                note_written = True
                self._write_record(item)
            except BaseException:
                if note_written:
                    _remove_file(self._note_path(item_id))
                if blob_written:
                    _remove_file(self._blob_path(item_id))
                raise
        return item

    def _write_blob(self, item_id: str, payload: bytes) -> None:
        directory = self.root / "blobs"
        self._assert_contained(directory)
        path = directory / item_id
        if path.is_symlink():
            raise InboxError("refusing to follow symlink")
        _atomic_write_bytes(path, payload)

    def _write_record(self, item: Item) -> None:
        directory = self.root / "items"
        self._assert_contained(directory)
        path = self._item_path(item.id)
        if path.is_symlink():
            raise InboxError("refusing to follow symlink")
        text = json.dumps(item.to_dict(), ensure_ascii=False, separators=(",", ":"))
        _atomic_write_text(path, text + "\n")

    def _write_note(self, item: Item, body: str) -> None:
        self._assert_contained(self.chapter)
        note = Note(
            id=item.id,
            author=AUTHOR_HUMAN,
            model="",
            category=CHAPTER,
            kind="note" if item.kind == KIND_TEXT else "file",
            created=item.received,
            version=1,
            links=(),
            derived_from=(),
            body=body,
        )
        path = self._note_path(item.id)
        with self._note_lock:
            self._assert_contained(self.chapter)
            if path.is_symlink() or path.exists():
                raise InboxError(f"inbox note already exists: {item.id}")
            _atomic_write_text(path, serialize_note(note))

    def _assert_contained(self, directory: Path) -> None:
        """Reject symlinks and any path that leaves ``data_dir`` before a write."""

        root = self.data_dir
        try:
            parts = directory.relative_to(root).parts
        except ValueError as exc:
            raise InboxError("refusing to write outside the data directory") from exc
        current = root
        for part in parts:
            if part in ("", ".", ".."):
                raise InboxError("invalid path")
            current = current / part
            if current.is_symlink():
                raise InboxError(f"refusing to follow symlink: {part}")
            if current.exists() and not current.is_dir():
                raise InboxError(f"not a directory: {part}")
        if directory.exists():
            try:
                resolved = directory.resolve()
            except OSError as exc:
                raise InboxError("invalid inbox path") from exc
            if not _inside(root, resolved):
                raise InboxError("refusing to write outside the data directory")

    def _item_path(self, item_id: str) -> Path:
        _validate_id(item_id)
        return self.root / "items" / f"{item_id}.json"

    def _blob_path(self, item_id: str) -> Path:
        _validate_id(item_id)
        return self.root / "blobs" / item_id

    def _note_path(self, item_id: str) -> Path:
        _validate_id(item_id)
        return self.chapter / f"{item_id}.md"

    def _read_all(self) -> list[Item]:
        directory = self.root / "items"
        if directory.is_symlink() or not directory.is_dir():
            return []
        items: list[Item] = []
        for path in directory.iterdir():
            if path.name.startswith(".") or path.suffix != ".json":
                continue
            if path.is_symlink() or not path.is_file():
                raise InboxError(f"refusing to read {path.name}")
            items.append(_load_item(path))
        return items


class InboxClient:
    """Thin HTTP client. It keeps no items and opens no inbox files.

    ``base_url`` is the host, for example ``http://127.0.0.1:8733``.
    """

    def __init__(self, base_url: str, *, timeout: float = 30.0) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("host URL is required")
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = timeout

    def post_text(self, text: str) -> dict[str, Any]:
        """``POST`` ``text/plain``. Returns ``{"items": [...]}``."""

        return self._post(
            text.encode("utf-8"),
            {"Content-Type": "text/plain; charset=utf-8"},
        )

    def post_json(self, text: str) -> dict[str, Any]:
        """``POST`` ``{"text": ...}``."""

        body = json.dumps({"text": text}).encode("utf-8")
        return self._post(body, {"Content-Type": "application/json"})

    def post_form(self, text: str) -> dict[str, Any]:
        """``POST`` a form field ``text``."""

        body = urllib.parse.urlencode({"text": text}).encode("ascii")
        return self._post(
            body,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )

    def post_file(
        self,
        data: bytes,
        content_type: str,
        filename: str | None = None,
    ) -> dict[str, Any]:
        """``POST`` a raw file. ``filename`` is sent as ``Content-Disposition``."""

        headers = {"Content-Type": content_type}
        if filename:
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return self._post(data, headers)

    def list_items(self, limit: int | None = None) -> list[dict[str, Any]]:
        path = "/api/inbox"
        if limit is not None:
            path = f"/api/inbox?limit={limit}"
        status, _headers, body = self._call("GET", path)
        payload = _decode_json(status, body)
        if status != 200:
            raise InboxClientError(status, payload)
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            raise InboxClientError(status, payload)
        return payload["items"]

    def get(self, item_id: str) -> tuple[int, dict[str, str], bytes]:
        """Return ``(status, headers, body)`` for one item."""

        return self._call("GET", f"/api/inbox/{urllib.parse.quote(item_id, safe='')}")

    def _post(self, body: bytes, headers: Mapping[str, str]) -> dict[str, Any]:
        status, _headers, raw = self._call("POST", "/api/inbox", body, headers)
        payload = _decode_json(status, raw)
        if status != 201:
            raise InboxClientError(status, payload)
        if not isinstance(payload, dict):
            raise InboxClientError(status, payload)
        return payload

    def _call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            headers=dict(headers or {}),
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, _header_map(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, _header_map(exc.headers), exc.read()


class InboxClientError(Exception):
    """The host answered with a non-success status."""

    def __init__(self, status: int, payload: Any) -> None:
        self.status = status
        self.payload = payload
        message = payload.get("message") if isinstance(payload, dict) else payload
        super().__init__(f"HTTP {status}: {message}")


def _handle_post(request: Any) -> tuple[int, dict[str, Any]]:
    try:
        items = _store(request).accept(
            request.body or b"",
            content_type=_header(request.headers, "Content-Type"),
            content_disposition=_header(request.headers, "Content-Disposition"),
        )
        return 201, {"items": [item.to_dict() for item in items]}
    except InboxError as exc:
        return api_error(exc)


def _handle_list(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        limit = _limit_query(request)
        items = _store(request).list_items(limit=limit)
        return {"items": [item.to_dict() for item in items]}
    except InboxError as exc:
        return api_error(exc)


def _handle_get(request: Any) -> Any:
    try:
        store = _store(request)
        item = store.get(request.params["id"])
        if item.kind == KIND_FILE:
            return _download(item, store.read_blob(item.id))
        return item.to_dict()
    except InboxError as exc:
        return api_error(exc)


def _download(item: Item, blob: bytes) -> Any:
    from wizardos.core.server import Response

    headers: dict[str, str] = {}
    if item.filename:
        safe = item.filename.replace('"', "").replace("\\", "")
        headers["Content-Disposition"] = f'attachment; filename="{safe}"'
    content_type = item.content_type or "application/octet-stream"
    return Response(200, blob, headers, content_type)


def _store(request: Any) -> Inbox:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    max_bytes = None
    if config is not None:
        max_bytes = getattr(config, "inbox_max_bytes", None)
    if max_bytes is None:
        return Inbox(data_dir)
    return Inbox(data_dir, max_bytes=max_bytes)


def _limit_query(request: Any) -> int | None:
    query = getattr(request, "query", None) or {}
    values = query.get("limit")
    if values is None:
        return None
    if isinstance(values, str) or not values:
        return None
    raw = values[0]
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise InboxError("limit must be an integer >= 1")
    if isinstance(raw, str):
        if not raw.strip() or not raw.strip().isdigit():
            raise InboxError("limit must be an integer >= 1")
        raw = int(raw.strip())
    if type(raw) is not int or raw < 1:
        raise InboxError("limit must be an integer >= 1")
    return raw


def _header(headers: Any, name: str) -> str:
    if not headers:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    direct = getter(name)
    if direct:
        return str(direct)
    folded = name.casefold()
    items = getattr(headers, "items", None)
    if not callable(items):
        return ""
    for key, value in items():
        if str(key).casefold() == folded and value:
            return str(value)
    return ""


def _classify(body: bytes, content_type: str, content_disposition: str) -> list[_Draft]:
    media, charset = _split_type(content_type)
    filename = _disposition_filename(content_disposition)
    if media == "multipart/form-data":
        return _from_multipart(content_type, body)
    if media == "application/json" or media.endswith("+json"):
        return _from_json(body, content_type)
    if media == "application/x-www-form-urlencoded":
        return _from_form(body, charset or "utf-8", content_type)
    if media == "text/plain" or media == "":
        # A filename means this is an upload, not a bare note. Keep the name
        # and the original bytes. Bare text (no filename) is a grimoire note
        # when the charset decodes; otherwise the bytes are kept as a file.
        if filename:
            return [_file_draft(body, content_type or "text/plain", filename)]
        decoded = _decode_text(body, charset or "utf-8")
        if decoded is None:
            return [_file_draft(body, content_type or "application/octet-stream", None)]
        return [_text_draft(decoded)]
    return [_file_draft(body, content_type or media or "application/octet-stream", filename)]


def _from_json(body: bytes, content_type: str) -> list[_Draft]:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [_file_draft(body, content_type or "application/json", None)]
    if isinstance(data, dict) and isinstance(data.get("text"), str):
        return [_text_draft(data["text"])]
    return [_file_draft(body, content_type or "application/json", None)]


def _from_form(body: bytes, charset: str, content_type: str) -> list[_Draft]:
    decoded = _decode_text(body, charset)
    if decoded is None:
        return [_file_draft(body, content_type or "application/x-www-form-urlencoded", None)]
    parsed = urllib.parse.parse_qs(decoded, keep_blank_values=True)
    drafts: list[_Draft] = []
    for value in parsed.get("text", []):
        drafts.append(_text_draft(value))
    for key, values in parsed.items():
        if key == "text":
            continue
        for value in values:
            drafts.append(_text_draft(f"{key}={value}"))
    if not drafts:
        drafts.append(_text_draft(""))
    return drafts


def _from_multipart(content_type: str, body: bytes) -> list[_Draft]:
    if any(char in content_type for char in "\r\n\x00"):
        return [_file_draft(body, "application/octet-stream", None)]
    try:
        header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode(
            "utf-8"
        )
    except UnicodeEncodeError:
        return [_file_draft(body, "application/octet-stream", None)]
    try:
        message = BytesParser(policy=HTTP).parsebytes(header + body)
    except (TypeError, ValueError, LookupError):
        return [_file_draft(body, _safe_header(content_type), None)]
    if not message.is_multipart():
        return [_file_draft(body, _safe_header(content_type) or "multipart/form-data", None)]
    drafts: list[_Draft] = []
    for part in message.iter_parts():
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            raw = part.get_payload(decode=False)
            if isinstance(raw, bytes):
                payload = raw
            elif isinstance(raw, str):
                payload = raw.encode("utf-8")
            else:
                payload = b""
        filename = _basename(part.get_filename())
        if filename:
            drafts.append(
                _file_draft(payload, part.get_content_type() or "application/octet-stream", filename)
            )
            continue
        field = part.get_param("name", header="content-disposition")
        if isinstance(field, tuple):
            field = field[-1]
        field_name = field if isinstance(field, str) else ""
        charset = part.get_content_charset() or "utf-8"
        if field_name == "text" or part.get_content_maintype() == "text":
            decoded = _decode_text(payload, charset)
            if decoded is None:
                drafts.append(
                    _file_draft(
                        payload,
                        part.get_content_type() or "application/octet-stream",
                        _basename(field_name),
                    )
                )
            else:
                drafts.append(_text_draft(decoded))
            continue
        drafts.append(
            _file_draft(
                payload,
                part.get_content_type() or "application/octet-stream",
                _basename(field_name),
            )
        )
    if not drafts:
        return [_file_draft(body, _safe_header(content_type) or "multipart/form-data", None)]
    return drafts


def _text_draft(text: str) -> _Draft:
    return _Draft(KIND_TEXT, text, None, "text/plain; charset=utf-8", None)


def _file_draft(data: bytes, content_type: str, filename: str | None) -> _Draft:
    return _Draft(
        KIND_FILE,
        None,
        data,
        _safe_header(content_type) or "application/octet-stream",
        _basename(filename),
    )


def _file_note_body(item: Item) -> str:
    payload = {
        "id": item.id,
        "filename": item.filename,
        "content_type": item.content_type,
        "size": item.size,
        "sha256": item.sha256,
        "received": item.received,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def _split_type(content_type: str) -> tuple[str, str]:
    if not content_type or any(char in content_type for char in "\r\n\x00"):
        return "", ""
    message = EmailMessage()
    try:
        message["Content-Type"] = content_type
    except (TypeError, ValueError, LookupError):
        return "", ""
    return message.get_content_type(), message.get_content_charset() or ""


def _disposition_filename(header: str) -> str | None:
    if not header or any(char in header for char in "\r\n\x00"):
        return None
    message = EmailMessage()
    try:
        message["Content-Disposition"] = header
    except (TypeError, ValueError):
        return None
    return _basename(message.get_filename())


def _decode_text(body: bytes, charset: str) -> str | None:
    name = charset or "utf-8"
    try:
        encoding = codecs.lookup(name).name
    except LookupError:
        return None
    try:
        return body.decode(encoding)
    except UnicodeDecodeError:
        return None


def _basename(name: str | None) -> str | None:
    if not isinstance(name, str):
        return None
    cleaned = name.replace("\x00", "").replace("\\", "/")
    cleaned = cleaned.split("/")[-1].strip()
    if not cleaned or cleaned in (".", ".."):
        return None
    if any(char in cleaned for char in "\r\n"):
        cleaned = cleaned.replace("\r", "").replace("\n", "")
    return cleaned or None


def _safe_header(value: str) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char >= " " and char not in "\r\n\x00").strip()


def _validate_id(item_id: object) -> str:
    if not isinstance(item_id, str) or _ID_RE.fullmatch(item_id) is None:
        raise InboxError("invalid inbox id")
    return item_id


def _parse_max(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise InboxError(f"{label} must be a non-negative integer")
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError as exc:
            raise InboxError(f"{label} must be a non-negative integer") from exc
    if type(value) is not int or value < 0:
        raise InboxError(f"{label} must be a non-negative integer")
    return value


def _load_item(path: Path) -> Item:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InboxError(f"inbox record is unreadable: {path.name}") from exc
    if not isinstance(payload, dict):
        raise InboxError(f"inbox record is unreadable: {path.name}")
    try:
        return Item(
            id=_validate_id(payload["id"]),
            received=str(payload["received"]),
            kind=str(payload["kind"]),
            filename=payload["filename"] if payload["filename"] is not None else None,
            content_type=str(payload["content_type"]),
            size=payload["size"],
            sha256=str(payload["sha256"]),
            note_path=str(payload["note_path"]),
            note_id=str(payload["note_id"]),
            text=payload["text"] if payload["text"] is not None else None,
        )
    except (KeyError, TypeError) as exc:
        raise InboxError(f"inbox record is unreadable: {path.name}") from exc


def _atomic_write_text(path: Path, text: str) -> None:
    directory = path.parent
    if directory.is_symlink():
        raise InboxError(f"refusing to follow symlink: {directory.name}")
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=".inbox-", suffix=".tmp", dir=directory)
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
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if not replaced and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    directory = path.parent
    if directory.is_symlink():
        raise InboxError(f"refusing to follow symlink: {directory.name}")
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=".blob-", suffix=".tmp", dir=directory)
    tmp_path = Path(tmp_name)
    replaced = False
    try:
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        replaced = True
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        if not replaced and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _remove_file(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
    except OSError:
        pass


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _inbox_lock(directory: Path) -> threading.Lock:
    key = str(directory)
    with _directory_locks_guard:
        lock = _directory_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _directory_locks[key] = lock
        return lock


def _header_map(headers: Any) -> dict[str, str]:
    if headers is None:
        return {}
    try:
        return {str(key): str(value) for key, value in headers.items()}
    except (TypeError, AttributeError):
        return {}


def _decode_json(status: int, body: bytes) -> Any:
    if not body:
        return {}
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"error": "bad_response", "message": body.decode("utf-8", "replace"), "status": status}


__all__ = [
    "API_PREFIX",
    "CHAPTER",
    "DEFAULT_MAX_BYTES",
    "ROUTES",
    "Inbox",
    "InboxClient",
    "InboxClientError",
    "InboxError",
    "Item",
    "NotFound",
    "PayloadTooLarge",
    "api_error",
    "host_url",
    "register",
    "resolve_max_bytes",
]
