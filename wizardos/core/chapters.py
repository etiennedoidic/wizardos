"""Finder-like chapter tree over the grimoire store.

Notes live at ``$WOS_DATA/grimoire/chapter/subchapter/file.md``. This module
is the API for that tree. It does not open the inbox store or the grimoire
search index. The inbox chapter is the ``inbox/`` folder, written by the
inbox API and visible here like any other chapter.

File bytes use the grimoire header (see :mod:`wizardos.core.grimoire`).
``version`` starts at 1. ``PUT`` requires ``base_version`` and returns HTTP
409 when it is stale. The ``author`` on a write is the actor. An agent actor
cannot edit a note whose stored author is ``human`` (HTTP 403), including
when ``base_version`` is also stale.

Paths reject ``..``, absolute paths, backslashes, NUL, and hidden names.
Symlinks are not followed. Only ``.md`` files can be created, read, written,
or used as a move destination for a file.

Routes, registered with fixed paths before ``{path*}``:

* ``GET /api/chapters`` → the tree. Every folder and file has ``name``,
  ``path``, ``version``, and ``modified``. Folder ``version`` is null.
  ``modified`` is the mtime in UTC (``YYYY-MM-DDTHH:MM:SS.ffffffZ``), or
  null when the store directory does not exist yet.
* ``GET /api/chapters/{path*}`` → one file, including its grimoire fields
  and ``version``.
* ``PUT /api/chapters/{path*}`` → update. Body: ``base_version``, ``author``,
  ``body``, and optional ``model``, ``category``, ``kind``, ``links``,
  ``derived_from``.
* ``POST /api/chapters/folder`` → ``{"path": "lore/spells"}``. Creates
  missing parents. An existing folder is returned as HTTP 200.
* ``POST /api/chapters/file`` → ``{"path", "body", "author"}`` plus the
  optional fields above. HTTP 201. A path that already exists is HTTP 409.
* ``POST /api/chapters/move`` → ``{"from", "to"}`` moves a file or a folder.
  The destination must not exist. A folder cannot be moved into itself.

``{path*}`` is one or more segments joined by ``/``. ``{name}`` elsewhere
is still a single segment. No model is required; ``WOS_AI=off`` changes
nothing.

:class:`ChaptersClient` is the thin HTTP client. It takes a host URL and
does not read the grimoire directory.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wizardos.core.grimoire import (
    AUTHORS,
    AUTHOR_AGENT,
    AUTHOR_HUMAN,
    ConflictError,
    ForbiddenError,
    Grimoire,
    GrimoireError,
    NotFoundError,
    Note,
    ValidationError,
    _atomic_write,
    _directory_lock,
    api_error,
    default_data_dir,
    parse_note,
    serialize_note,
)

API_PREFIX = "/api/chapters"

ROUTES = (
    ("GET", API_PREFIX, "tree"),
    ("POST", API_PREFIX + "/folder", "folder"),
    ("POST", API_PREFIX + "/file", "file"),
    ("POST", API_PREFIX + "/move", "move"),
    ("GET", API_PREFIX + "/{path*}", "read"),
    ("PUT", API_PREFIX + "/{path*}", "update"),
)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MAX_PATH = 1024
_MAX_SEGMENT = 255


def register(router: Any) -> None:
    """Mount the chapter tree on ``router`` under ``/api/chapters``."""

    handlers = {
        "tree": _handle_tree,
        "folder": _handle_folder,
        "file": _handle_file,
        "move": _handle_move,
        "read": _handle_read,
        "update": _handle_update,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


class Chapters:
    """The grimoire directory as a tree of folders and ``.md`` files.

    ``data_dir`` defaults to :func:`wizardos.core.grimoire.default_data_dir`.
    The directory is created on the first write. Writes hold the same
    process-wide lock as the flat grimoire store, then replace the file
    atomically.
    """

    def __init__(self, data_dir: str | Path | None = None) -> None:
        if data_dir is None:
            data_dir = default_data_dir()
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.root = self.data_dir / "grimoire"
        self._lock = _directory_lock(self.root)

    def tree(self) -> dict[str, Any]:
        """Return the whole tree, folders and ``.md`` files, names sorted."""

        with self._lock:
            if not self.root.exists():
                return _folder_payload("", "", None, [])
            self._refuse_root()
            if not self.root.is_dir():
                raise ValidationError("grimoire store is not a directory")
            return _folder_payload("", "", _modified(self.root), self._children(self.root, ""))

    def read(self, path: str) -> dict[str, Any]:
        """Return one file, including its grimoire ``version``."""

        rel = _require_file(path)
        with self._lock:
            file_path = self._existing_file(rel)
            return self._file_document(file_path, rel)

    def create_folder(self, path: str) -> tuple[int, dict[str, Any]]:
        """Create a folder. HTTP 201, or 200 when it already existed."""

        rel = _require_folder(path)
        with self._lock:
            self._refuse_root()
            dest = self._destination(rel)
            if dest.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {rel}")
            if dest.exists() and not dest.is_dir():
                raise ConflictError(f"path is not a folder: {rel}")
            created = not dest.exists()
            dest.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(dest, 0o700)
            except OSError:
                pass
            node = _folder_payload(dest.name, rel, _modified(dest), self._children(dest, rel))
        return (201 if created else 200), node

    def create_file(
        self,
        path: str,
        body: str,
        *,
        author: str,
        model: str = "",
        category: str = "",
        kind: str = "note",
        links: Sequence[str] | None = None,
        derived_from: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Create a ``.md`` file at version 1. An existing path is HTTP 409."""

        rel = _require_file(path)
        note = _new_note(
            rel,
            body,
            author=author,
            model=model,
            category=category,
            kind=kind,
            links=links,
            derived_from=derived_from,
        )
        with self._lock:
            self._refuse_root()
            dest = self._destination(rel)
            if dest.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {rel}")
            if dest.exists():
                raise ConflictError(f"path already exists: {rel}")
            parent = dest.parent
            if parent.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {rel}")
            _atomic_write(dest, serialize_note(note))
            try:
                os.chmod(dest, 0o600)
            except OSError:
                pass
            document = self._file_document(dest, rel)
        self._refresh_index()
        return document

    def update(
        self,
        path: str,
        base_version: int,
        *,
        author: str,
        body: str,
        model: str | None = None,
        category: str | None = None,
        kind: str | None = None,
        links: Sequence[str] | None = None,
        derived_from: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Replace a file when ``base_version`` matches.

        ``author`` is the actor and is not stored over the note's author.
        An agent editing a human note raises :class:`ForbiddenError` before
        the version check.
        """

        rel = _require_file(path)
        _require_version(base_version)
        actor = _require_author(author)
        _require_text(body, "body")
        if model is not None:
            _require_text(model, "model")
        if category is not None:
            _require_text(category, "category")
        if kind is not None:
            _require_text(kind, "kind")
        new_links = None if links is None else _require_string_list(links, "links")
        new_derived = (
            None if derived_from is None else _require_string_list(derived_from, "derived_from")
        )
        with self._lock:
            file_path = self._existing_file(rel)
            current = _read_note(file_path, rel)
            if actor == AUTHOR_AGENT and current.author == AUTHOR_HUMAN:
                raise ForbiddenError(
                    f"agent cannot edit human-authored note {rel}",
                    note_id=current.id,
                )
            if base_version != current.version:
                raise ConflictError(
                    f"version conflict for {rel}: "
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
            if file_path.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {rel}")
            _atomic_write(file_path, serialize_note(updated))
            try:
                os.chmod(file_path, 0o600)
            except OSError:
                pass
            document = self._file_document(file_path, rel)
        self._refresh_index()
        return document

    def move(self, source: str, dest: str) -> dict[str, Any]:
        """Move a file or folder. The destination must not already exist."""

        src_rel = _normalize(source)
        dst_rel = _normalize(dest)
        with self._lock:
            self._refuse_root()
            src = self._destination(src_rel)
            if src.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {src_rel}")
            if not src.exists():
                raise NotFoundError(f"path not found: {src_rel}")
            if src.is_dir():
                dst_rel = _require_folder(dst_rel)
                if dst_rel == src_rel or dst_rel.startswith(src_rel + "/"):
                    raise ValidationError("cannot move a folder into itself")
            elif src.is_file():
                dst_rel = _require_file(dst_rel)
            else:
                raise NotFoundError(f"path not found: {src_rel}")
            dst = self._destination(dst_rel)
            if dst.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {dst_rel}")
            if dst.exists():
                raise ConflictError(f"destination exists: {dst_rel}")
            parent = dst.parent
            if parent.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {dst_rel}")
            parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            if dst.is_dir():
                moved = _folder_payload(
                    dst.name, dst_rel, _modified(dst), self._children(dst, dst_rel)
                )
            else:
                moved = self._file_document(dst, dst_rel)
        self._refresh_index()
        return moved

    def _children(self, directory: Path, rel: str) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        try:
            names = sorted(path.name for path in directory.iterdir())
        except OSError as exc:
            raise ValidationError(f"cannot read {rel or '/'}") from exc
        for name in names:
            if name.startswith("."):
                continue
            path = directory / name
            if path.is_symlink():
                continue
            child_rel = f"{rel}/{name}" if rel else name
            if path.is_dir():
                nodes.append(
                    _folder_payload(name, child_rel, _modified(path), self._children(path, child_rel))
                )
            elif path.is_file() and name.endswith(".md"):
                nodes.append(self._file_summary(path, child_rel))
        return nodes

    def _file_summary(self, path: Path, rel: str) -> dict[str, Any]:
        version: int | None
        try:
            version = _read_note(path, rel).version
        except GrimoireError:
            version = None
        return {
            "name": path.name,
            "path": rel,
            "type": "file",
            "version": version,
            "modified": _modified(path),
        }

    def _file_document(self, path: Path, rel: str) -> dict[str, Any]:
        note = _read_note(path, rel)
        payload = note.to_dict()
        payload["path"] = rel
        payload["name"] = path.name
        payload["type"] = "file"
        payload["modified"] = _modified(path)
        return payload

    def _existing_file(self, rel: str) -> Path:
        self._refuse_root()
        path = self._destination(rel)
        if path.is_symlink():
            raise ValidationError(f"refusing to follow symlink: {rel}")
        if path.is_dir():
            raise NotFoundError(f"not a file: {rel}")
        if not path.is_file():
            raise NotFoundError(f"path not found: {rel}")
        return path

    def _destination(self, rel: str) -> Path:
        """Lexical path under the store. Does not follow symlinks."""

        current = self.root
        if current.is_symlink():
            raise ValidationError("refusing to follow symlink: grimoire")
        parts = rel.split("/")
        for index, part in enumerate(parts):
            current = current / part
            if current.is_symlink():
                raise ValidationError(f"refusing to follow symlink: {part}")
            last = index == len(parts) - 1
            if current.exists() and not last and not current.is_dir():
                raise ValidationError(f"not a folder: {part}")
            if current.exists():
                try:
                    resolved = current.resolve()
                except OSError as exc:
                    raise ValidationError(f"invalid path: {rel}") from exc
                anchor = self.root if self.root.exists() else self.data_dir
                if not _inside(anchor, resolved):
                    raise ValidationError("path escapes the grimoire store")
        return self.root / rel

    def _refresh_index(self) -> None:
        """Rebuild the disposable grimoire search index from the top-level notes.

        Called after the chapter lock is released. The index is not this
        component's store; a failure to rebuild it does not undo the file
        write. Nested chapter files stay out of that flat index.
        """

        if not self.root.is_dir():
            return
        try:
            Grimoire(self.data_dir)
        except GrimoireError:
            return

    def _refuse_root(self) -> None:
        if self.root.is_symlink():
            raise ValidationError("refusing to follow symlink: grimoire")
        if self.root.exists():
            try:
                resolved = self.root.resolve()
            except OSError as exc:
                raise ValidationError("invalid grimoire store") from exc
            if not _inside(self.data_dir, resolved):
                raise ValidationError("refusing to follow symlink: grimoire")


def _handle_tree(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        return _store(request).tree()
    except GrimoireError as exc:
        return api_error(exc)


def _handle_read(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        return _store(request).read(request.params["path"])
    except GrimoireError as exc:
        return api_error(exc)


def _handle_folder(request: Any) -> tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        return _store(request).create_folder(_required(data, "path"))
    except GrimoireError as exc:
        return api_error(exc)


def _handle_file(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        kwargs: dict[str, Any] = {}
        for field in ("model", "category", "kind", "links", "derived_from"):
            if field in data:
                kwargs[field] = data[field]
        document = _store(request).create_file(
            _required(data, "path"),
            _required(data, "body"),
            author=_required(data, "author"),
            **kwargs,
        )
        return 201, document
    except GrimoireError as exc:
        return api_error(exc)


def _handle_update(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        kwargs: dict[str, Any] = {}
        for field in ("model", "category", "kind", "links", "derived_from"):
            if field in data:
                kwargs[field] = data[field]
        return _store(request).update(
            request.params["path"],
            _required(data, "base_version"),
            author=_required(data, "author"),
            body=_required(data, "body"),
            **kwargs,
        )
    except GrimoireError as exc:
        return api_error(exc)


def _handle_move(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        data = _json_object(request)
        return _store(request).move(_required(data, "from"), _required(data, "to"))
    except GrimoireError as exc:
        return api_error(exc)


def _store(request: Any) -> Chapters:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    return Chapters(data_dir)


def _json_object(request: Any) -> dict[str, Any]:
    data = request.json()
    if not isinstance(data, dict):
        raise ValidationError("JSON body must be an object")
    return data


def _required(payload: Mapping[str, Any], field: str) -> Any:
    if field not in payload:
        raise ValidationError(f"missing {field}")
    return payload[field]


def _folder_payload(
    name: str,
    path: str,
    modified: str | None,
    children: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "name": name,
        "path": path,
        "type": "folder",
        "version": None,
        "modified": modified,
        "children": children,
    }


def _modified(path: Path) -> str | None:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _read_note(path: Path, rel: str) -> Note:
    if path.is_symlink():
        raise ValidationError(f"refusing to follow symlink: {rel}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise ValidationError(f"refusing to follow symlink: {rel}") from exc
    try:
        with os.fdopen(descriptor, "r", encoding="utf-8", newline="\n") as handle:
            text = handle.read()
    except UnicodeDecodeError as exc:
        raise ValidationError(f"note is not utf-8: {rel}") from exc
    try:
        return parse_note(text)
    except ValidationError as exc:
        raise ValidationError(f"{rel}: {exc}") from exc


def _new_note(
    rel: str,
    body: str,
    *,
    author: str,
    model: str,
    category: str,
    kind: str,
    links: Sequence[str] | None,
    derived_from: Sequence[str] | None,
) -> Note:
    filename = rel.rsplit("/", 1)[-1]
    stem = filename[: -len(".md")]
    note_id = stem if _ID_RE.fullmatch(stem) else str(uuid.uuid4())
    link_values = _require_string_list(links, "links")
    derived_values = _require_string_list(derived_from, "derived_from")
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    note = Note(
        id=note_id,
        author=_require_author(author),
        model=_require_text(model, "model"),
        category=_require_text(category, "category"),
        kind=_require_text(kind, "kind"),
        created=created,
        version=1,
        links=link_values,
        derived_from=derived_values,
        body=_require_text(body, "body"),
    )
    serialize_note(note)
    return note


def _normalize(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValidationError("path must be a string")
    if "\x00" in raw:
        raise ValidationError("path must not contain NUL")
    if "\\" in raw:
        raise ValidationError("path must not contain backslashes")
    if raw.startswith("/") or raw.startswith("~") or (len(raw) >= 2 and raw[1] == ":"):
        raise ValidationError("absolute paths are not allowed")
    if len(raw) > _MAX_PATH:
        raise ValidationError("path is too long")
    parts: list[str] = []
    for piece in raw.split("/"):
        if piece == "" or piece == ".":
            continue
        if piece == "..":
            raise ValidationError("path traversal is not allowed")
        if piece.startswith("."):
            raise ValidationError("hidden names are not allowed")
        if len(piece) > _MAX_SEGMENT:
            raise ValidationError("path segment is too long")
        if any(ord(char) < 32 for char in piece):
            raise ValidationError("invalid path")
        parts.append(piece)
    if not parts:
        raise ValidationError("path is empty")
    return "/".join(parts)


def _require_file(raw: object) -> str:
    rel = _normalize(raw)
    name = rel.rsplit("/", 1)[-1]
    if not name.endswith(".md") or name == ".md":
        raise ValidationError("only .md files are allowed")
    return rel


def _require_folder(raw: object) -> str:
    rel = _normalize(raw)
    name = rel.rsplit("/", 1)[-1]
    if name.endswith(".md"):
        raise ValidationError("a folder path must not end in .md")
    return rel


def _require_author(author: object) -> str:
    if author not in AUTHORS:
        raise ValidationError("author must be one of human, agent, system")
    return str(author)


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be a string")
    return value


def _require_version(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValidationError("base_version must be an integer >= 1")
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


def _inside(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


class ChaptersClient:
    """Thin HTTP client for ``/api/chapters``. It stores nothing locally.

    ``base_url`` is the host, for example the server's ``host_url``.
    """

    def __init__(self, base_url: str, *, timeout: float = 30.0) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("host URL is required")
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = timeout

    def tree(self) -> dict[str, Any]:
        return self._json("GET", "/api/chapters")

    def get(self, path: str) -> dict[str, Any]:
        return self._json("GET", "/api/chapters/" + _quote_path(path))

    def create_folder(self, path: str) -> tuple[int, dict[str, Any]]:
        status, payload = self._send("POST", "/api/chapters/folder", {"path": path})
        if status not in (200, 201):
            raise ChaptersClientError(status, payload)
        return status, payload

    def create_file(self, path: str, body: str, *, author: str, **fields: Any) -> dict[str, Any]:
        payload = {"path": path, "body": body, "author": author, **fields}
        status, document = self._send("POST", "/api/chapters/file", payload)
        if status != 201:
            raise ChaptersClientError(status, document)
        return document

    def update(
        self,
        path: str,
        base_version: int,
        *,
        author: str,
        body: str,
        **fields: Any,
    ) -> dict[str, Any]:
        payload = {
            "base_version": base_version,
            "author": author,
            "body": body,
            **fields,
        }
        status, document = self._send("PUT", "/api/chapters/" + _quote_path(path), payload)
        if status != 200:
            raise ChaptersClientError(status, document)
        return document

    def move(self, source: str, dest: str) -> dict[str, Any]:
        status, document = self._send(
            "POST",
            "/api/chapters/move",
            {"from": source, "to": dest},
        )
        if status != 200:
            raise ChaptersClientError(status, document)
        return document

    def _json(self, method: str, path: str) -> dict[str, Any]:
        status, payload = self._send(method, path, None)
        if status != 200:
            raise ChaptersClientError(status, payload)
        if not isinstance(payload, dict):
            raise ChaptersClientError(status, payload)
        return payload

    def _send(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
    ) -> tuple[int, Any]:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {} if data is None else {"Content-Type": "application/json"}
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        if not raw:
            return status, {}
        try:
            return status, json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return status, {"message": raw.decode("utf-8", "replace"), "status": status}


class ChaptersClientError(Exception):
    """The host answered with a non-success status."""

    def __init__(self, status: int, payload: Any) -> None:
        self.status = status
        self.payload = payload
        message = payload.get("message") if isinstance(payload, dict) else payload
        super().__init__(f"HTTP {status}: {message}")


def _quote_path(path: str) -> str:
    return "/".join(urllib.parse.quote(piece, safe="") for piece in path.split("/"))


__all__ = [
    "API_PREFIX",
    "ROUTES",
    "Chapters",
    "ChaptersClient",
    "ChaptersClientError",
    "register",
]
