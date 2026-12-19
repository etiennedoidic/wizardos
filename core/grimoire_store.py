"""Author-first Grimoire store: notes, layout, migration, and signed filing.

Python 3.12 standard library only. Notes live under ``<data>/grimoire/``.
The user namespace defaults to ``etienne`` and is read from store init,
``WOS_GRIMOIRE_USER``, or ``<data>/grimoire/.profile/user.md``.

Each note is a Markdown file with a JSON header. The filename is a slug
of the title. Timestamps stay in the header. Versions are copied to
``<data>/grimoire/.history/<id>/<version>.md``.

This module is the Grimoire store. HTTP routes live in
:mod:`core.grimoire_api`. No model is called. ``WOS_AI=off`` changes
nothing here.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.devdb import DevDB, DevDBError, atomic_write_bytes, atomic_write_json

HEADER_BEGIN = "---grimoire"
HEADER_END = "---"
MIGRATION_ID = "author-first-v1"
DEFAULT_USER = "etienne"
CATEGORIES: tuple[str, ...] = (
    "Health",
    "Career",
    "Artwork",
    "Music",
    "Business",
    "Adventure",
    "Personal",
)
_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


class GrimoireError(DevDBError):
    """The note or the request cannot be stored."""


class GrimoireNotFound(GrimoireError):
    status = 404
    code = "not_found"


def default_user(data_dir: Path | str | None = None, user: str | None = None) -> str:
    """Return the configured user namespace."""

    if isinstance(user, str) and user.strip():
        return _user_token(user)
    env = os.environ.get("WOS_GRIMOIRE_USER", "").strip()
    if env:
        return _user_token(env)
    if data_dir is not None:
        profile = Path(data_dir) / "grimoire" / ".profile" / "user.md"
        if profile.is_file():
            parsed = parse_note(profile.read_text(encoding="utf-8"))
            stored = parsed.get("user") or _first_line(parsed.get("content") or "")
            if stored:
                return _user_token(stored)
        config = Path(data_dir) / "grimoire" / "config.json"
        if config.is_file():
            try:
                payload = json.loads(config.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = {}
            if isinstance(payload, dict) and isinstance(payload.get("user"), str):
                return _user_token(payload["user"])
    return DEFAULT_USER


class GrimoireStore:
    """File-backed notes under ``<data_dir>/grimoire/``."""

    def __init__(self, data_dir: Path | str, *, user: str | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.root = self.data_dir / "grimoire"
        self.user = default_user(self.data_dir, user)
        self._lock = _lock_for(self.root)

    @classmethod
    def open(cls, data_dir: Path | str, *, user: str | None = None) -> GrimoireStore:
        store = cls(data_dir, user=user)
        store.ensure_layout()
        store.migrate()
        return store

    def ensure_layout(self) -> dict[str, Any]:
        """Create the author-first tree and default setting notes."""

        with self._lock:
            return self._ensure_layout_unlocked()

    def migrate(self) -> dict[str, Any]:
        """Move old-layout notes into the author-first tree. Re-running is a no-op."""

        with self._lock:
            self._ensure_layout_unlocked()
            state_path = self.root / ".migration.json"
            state = _read_json(state_path) if state_path.is_file() else {}
            if isinstance(state, dict) and state.get("id") == MIGRATION_ID and state.get("done") is True:
                return {"migrated": False, "state": state}
            moved = self._migrate_unlocked()
            state = {
                "id": MIGRATION_ID,
                "done": True,
                "at": _now(),
                "user": self.user,
                "moved": moved,
            }
            atomic_write_json(state_path, state)
            return {"migrated": True, "state": state}

    def tree(self) -> dict[str, Any]:
        self.ensure_layout()
        notes = [self._public(note) for note in self.list_notes()]
        directories = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_dir():
                continue
            relative = path.relative_to(self.root).as_posix()
            if relative.startswith(".history") or relative == ".history":
                continue
            directories.append(relative)
        return {
            "user": self.user,
            "categories": list(CATEGORIES),
            "directories": directories,
            "notes": notes,
        }

    def list_notes(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        if not self.root.is_dir():
            return []
        for path in sorted(self.root.rglob("*.md")):
            if self._skip_path(path):
                continue
            note = self._read_path(path)
            if note is not None:
                found.append(note)
        found.sort(key=lambda item: (str(item.get("created") or ""), str(item["id"])))
        return found

    def get(self, note_id: str) -> dict[str, Any]:
        note = self._find(note_id)
        if note is None:
            raise GrimoireNotFound("note not found")
        view = self._public(note, full=True)
        view["versions"] = self.history(note_id)
        view["history"] = view["versions"]
        return view

    def history(self, note_id: str) -> list[dict[str, Any]]:
        folder = self.root / ".history" / _id_token(note_id)
        if not folder.is_dir():
            return []
        versions = []
        for path in sorted(folder.glob("*.md"), key=lambda item: int(item.stem) if item.stem.isdigit() else 0):
            note = self._read_path(path)
            if note is not None:
                versions.append(self._public(note, full=True))
        return versions

    def create(
        self,
        text: str,
        *,
        folder: str,
        title: str | None = None,
        note_id: str | None = None,
        by: str = "human",
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise GrimoireError("text is empty")
        folder = _folder_token(folder)
        title_text = (title or derive_title(text)).strip() or "Untitled note"
        with self._lock:
            self._ensure_layout_unlocked()
            taken = {note["id"] for note in self.list_notes()}
            assigned = _id_token(note_id) if note_id else _fresh_id(taken, title_text)
            if assigned in taken:
                raise GrimoireError(f"note {assigned} already exists")
            now = _now()
            note = {
                "id": assigned,
                "title": title_text,
                "content": text,
                "folder": folder,
                "by": by or "human",
                "author": "human" if (by or "human") == "human" else "agent",
                "created": now,
                "updated": now,
                "version": 1,
                "kind": "note",
                "category": _category_of(folder),
                "scarab_note": None,
                "quiet": False,
                "notified": True,
                "links": [],
                "derived_from": [],
            }
            if extra:
                note.update(dict(extra))
            path = self._unique_path(folder, title_text, assigned)
            note["path"] = path.relative_to(self.root).as_posix()
            self._write_note(path, note, snapshot=True)
            return self._public(note, full=True)

    def write_inbox(self, text: str, *, note_id: str | None = None, created: str | None = None) -> dict[str, Any]:
        existing = self._find(note_id) if note_id else None
        if existing is not None:
            return self._public(existing, full=True)
        extra = {}
        if created:
            extra["created"] = created
            extra["updated"] = created
        return self.create(
            text,
            folder=f"{self.user}/inbox",
            note_id=note_id,
            extra=extra or None,
        )

    def snapshot(self, note_id: str) -> dict[str, Any]:
        note = self._find(note_id)
        if note is None:
            raise GrimoireNotFound("note not found")
        children = [
            self.snapshot(child["id"])
            for child in self.list_notes()
            if child.get("split_from") == note_id
        ]
        return {
            "note": self._public(note, full=True),
            "raw": serialize_note(note),
            "children": children,
        }

    def file_note(
        self,
        note_id: str,
        *,
        folder: str,
        title: str | None = None,
        scarab_text: str,
        action_id: str,
        quiet: bool = False,
    ) -> dict[str, Any]:
        """Move a note, set a real title, and attach a signed ``scarab_note``."""

        with self._lock:
            note = self._find(note_id)
            if note is None:
                raise GrimoireNotFound("note not found")
            before = {
                "note": self._public(note, full=True),
                "raw": serialize_note(note),
                "path": note["path"],
            }
            old_path = self.root / note["path"]
            title_text = (title or derive_title(note["content"])).strip() or note["title"]
            folder = _folder_token(folder)
            note["title"] = title_text
            note["folder"] = folder
            note["category"] = _category_of(folder)
            note["updated"] = _now()
            note["version"] = int(note.get("version") or 1) + 1
            note["by"] = "llm_formatted"
            note["scarab_note"] = {
                "text": scarab_text,
                "by": "llm_written",
                "action_id": str(action_id),
            }
            note["quiet"] = bool(quiet)
            note["notified"] = not bool(quiet)
            new_path = self._unique_path(folder, title_text, note["id"], ignore=old_path)
            note["path"] = new_path.relative_to(self.root).as_posix()
            self._write_note(new_path, note, snapshot=True)
            if old_path.resolve() != new_path.resolve() and old_path.is_file():
                old_path.unlink()
            after = {
                "note": self._public(note, full=True),
                "raw": serialize_note(note),
                "path": note["path"],
            }
            return {"before": before, "after": after, "note": after["note"]}

    def split_note(
        self,
        note_id: str,
        parts: Sequence[Mapping[str, Any]],
        *,
        scarab_text: str,
        action_id: str,
    ) -> dict[str, Any]:
        with self._lock:
            parent = self._find(note_id)
            if parent is None:
                raise GrimoireNotFound("note not found")
            before = {
                "note": self._public(parent, full=True),
                "raw": serialize_note(parent),
                "path": parent["path"],
                "children": [],
            }
            children = []
            for index, part in enumerate(parts, start=1):
                text = str(part.get("content") or part.get("text") or "").strip()
                if not text:
                    continue
                child_id = str(part.get("id") or f"{note_id}-part-{index}")
                folder = _folder_token(str(part.get("folder") or parent["folder"]))
                title = str(part.get("title") or derive_title(text))
                created = self.create(
                    text,
                    folder=folder,
                    title=title,
                    note_id=child_id,
                    by="llm_written",
                    extra={
                        "split_from": note_id,
                        "derived_from": [note_id],
                        "scarab_note": {
                            "text": scarab_text,
                            "by": "llm_written",
                            "action_id": str(action_id),
                        },
                    },
                )
                children.append(created)
            parent["updated"] = _now()
            parent["version"] = int(parent.get("version") or 1) + 1
            parent["scarab_note"] = {
                "text": scarab_text,
                "by": "llm_written",
                "action_id": str(action_id),
            }
            parent["split_into"] = [child["id"] for child in children]
            path = self.root / parent["path"]
            self._write_note(path, parent, snapshot=True)
            after = {
                "note": self._public(parent, full=True),
                "raw": serialize_note(parent),
                "path": parent["path"],
                "children": children,
            }
            return {"before": before, "after": after, "note": after["note"], "children": children}

    def restore_snapshot(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        """Put a note back to a recorded snapshot and drop split children."""

        with self._lock:
            note = dict(snapshot.get("note") or {})
            raw = snapshot.get("raw")
            path_text = snapshot.get("path") or note.get("path")
            if not isinstance(path_text, str) or not path_text:
                raise GrimoireError("snapshot path is missing")
            current = self._find(str(note.get("id") or ""))
            if current is not None:
                current_path = self.root / current["path"]
                target = self.root / path_text
                if current_path.resolve() != target.resolve() and current_path.is_file():
                    current_path.unlink()
            for child in snapshot.get("children") or []:
                child_id = None
                if isinstance(child, Mapping):
                    child_note = child.get("note") if isinstance(child.get("note"), Mapping) else child
                    child_id = child_note.get("id") if isinstance(child_note, Mapping) else None
                if isinstance(child_id, str):
                    self._delete_unlocked(child_id)
            if isinstance(note.get("split_into"), list):
                for child_id in note.get("split_into") or []:
                    if isinstance(child_id, str):
                        self._delete_unlocked(child_id)
            target = self.root / path_text
            if isinstance(raw, str):
                atomic_write_bytes(target, raw.encode("utf-8"))
            else:
                self._write_note(target, note, snapshot=False)
            restored = self._read_path(target)
            if restored is None:
                raise GrimoireError("restore failed")
            return self._public(restored, full=True)

    def delete(self, note_id: str) -> dict[str, Any]:
        with self._lock:
            note = self._find(note_id)
            if note is None:
                raise GrimoireNotFound("note not found")
            public = self._public(note, full=True)
            self._delete_unlocked(note_id)
            return public

    def search(self, query: str) -> list[dict[str, Any]]:
        needle = query.strip().casefold()
        if not needle:
            return []
        found = []
        for note in self.list_notes():
            hay = f"{note.get('title') or ''} {note.get('content') or ''} {note.get('id') or ''}".casefold()
            if needle in hay:
                found.append(self._public(note))
        return found

    def inbox_notes(self) -> list[dict[str, Any]]:
        prefix = f"{self.user}/inbox/"
        return [note for note in self.list_notes() if str(note.get("path") or "").startswith(prefix)]

    def read_agent_profile(self) -> dict[str, Any]:
        folder = self.root / ".agent-profile"
        config = {
            "cost_cap": 0,
            "batch_size": 20,
            "batch_schedule": "manual",
        }
        if not folder.is_dir():
            return config
        for path in sorted(folder.glob("*.md")):
            note = self._read_path(path)
            if note is None:
                continue
            body = str(note.get("content") or "")
            parsed = _parse_settings(body)
            config.update(parsed)
            if note.get("cost_cap") is not None:
                config["cost_cap"] = note["cost_cap"]
            if note.get("batch_size") is not None:
                config["batch_size"] = note["batch_size"]
            if note.get("batch_schedule") is not None:
                config["batch_schedule"] = note["batch_schedule"]
        return config

    def _ensure_layout_unlocked(self) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        folders = [
            f"{self.user}/inbox",
            f"{self.user}/projects",
            f"{self.user}/pensieve/decisions",
            f"{self.user}/budget",
            f"{self.user}/prompts",
            "formatted",
            "agent/scarab/prompts",
            "agent/pensieve/prompts",
            ".profile",
            ".agent-profile",
            ".requirements",
            ".history",
        ]
        for category in CATEGORIES:
            folders.append(f"agent/{category}")
        for folder in folders:
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            self.root / "config.json",
            {"user": self.user, "categories": list(CATEGORIES), "schema": "wizardos/grimoire@2"},
        )
        self._ensure_setting_note(
            ".profile",
            "user",
            f"user: {self.user}\n",
            extra={"user": self.user},
        )
        self._ensure_setting_note(
            ".agent-profile",
            "scarab-batch",
            "cost_cap: 0\nbatch_size: 20\nbatch_schedule: manual\n",
            extra={"cost_cap": 0, "batch_size": 20, "batch_schedule": "manual"},
        )
        self._ensure_setting_note(
            ".requirements",
            "filing",
            "Never delete a note unless a delete proposal is accepted.\n",
        )
        return {"user": self.user, "categories": list(CATEGORIES)}

    def _ensure_setting_note(
        self,
        folder: str,
        title: str,
        content: str,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        path = self.root / folder / f"{slugify(title)}.md"
        if path.is_file():
            return
        now = _now()
        note = {
            "id": f"setting-{folder.strip('.')}-{slugify(title)}",
            "title": title,
            "content": content,
            "folder": folder,
            "path": path.relative_to(self.root).as_posix(),
            "by": "human",
            "author": "human",
            "created": now,
            "updated": now,
            "version": 1,
            "kind": "setting",
            "category": None,
            "scarab_note": None,
            "quiet": True,
            "notified": False,
            "links": [],
            "derived_from": [],
        }
        if extra:
            note.update(dict(extra))
        self._write_note(path, note, snapshot=True)

    def _migrate_unlocked(self) -> list[dict[str, Any]]:
        moved: list[dict[str, Any]] = []
        inbox = f"{self.user}/inbox"
        # Flat notes and old id-named files directly under grimoire/.
        if self.root.is_dir():
            for path in sorted(self.root.glob("*.md")):
                moved.append(self._adopt_file(path, inbox, source="flat"))
            inbox_dir = self.root / "inbox"
            if inbox_dir.is_dir():
                for path in sorted(inbox_dir.rglob("*.md")):
                    moved.append(self._adopt_file(path, inbox, source="inbox"))
        # Intake dump notes stored in the shared dev database.
        intakes = self.data_dir / "intakes"
        if intakes.is_dir():
            with DevDB.open(self.data_dir) as db:
                for note in db.list_notes():
                    existing = self._find(str(note["id"]))
                    if existing is not None:
                        continue
                    created = self.create(
                        str(note.get("text") or ""),
                        folder=inbox,
                        title=derive_title(str(note.get("text") or "")),
                        note_id=str(note["id"]),
                        by=str(note.get("by") or "human"),
                        extra={
                            "created": note.get("created") or _now(),
                            "updated": note.get("created") or _now(),
                            "version": int(note.get("version") or 1),
                            "kind": note.get("kind") or "Dump",
                            "intake_id": note.get("intake_id"),
                        },
                    )
                    moved.append({"id": created["id"], "from": f"intake:{note.get('intake_id')}", "to": created["path"]})
        # Generated intake chapters stay at grimoire/intake for existing
        # export tests, and a copy is kept under formatted/.
        chapters = self.root / "intake"
        if chapters.is_dir():
            for path in sorted(chapters.glob("*.md")):
                text = path.read_text(encoding="utf-8")
                title = derive_title(text) or path.stem
                note_id = f"chapter-{slugify(path.stem)}"
                if self._find(note_id) is None:
                    created = self.create(
                        text,
                        folder="formatted",
                        title=title,
                        note_id=note_id,
                        by="llm_formatted",
                        extra={"kind": "chapter", "source_path": f"intake/{path.name}"},
                    )
                    moved.append({"id": created["id"], "from": f"intake/{path.name}", "to": created["path"]})
        return moved

    def _adopt_file(self, path: Path, folder: str, *, source: str) -> dict[str, Any]:
        text = path.read_text(encoding="utf-8")
        parsed = parse_note(text)
        note_id = str(parsed.get("id") or slugify(path.stem) or "note")
        existing = self._find(note_id)
        if existing is not None and (self.root / existing["path"]).resolve() != path.resolve():
            if path.parent == self.root or path.parent == self.root / "inbox":
                path.unlink()
            return {"id": note_id, "from": path.name, "to": existing["path"], "source": source}
        content = parsed.get("content") if parsed.get("content") is not None else text
        title = str(parsed.get("title") or derive_title(str(content)))
        extra = {
            key: parsed[key]
            for key in parsed
            if key not in {"content", "path", "folder", "title", "id"}
        }
        created = self.create(
            str(content),
            folder=folder,
            title=title,
            note_id=note_id if _ID_RE.fullmatch(note_id) else None,
            by=str(parsed.get("by") or parsed.get("author") or "human"),
            extra=extra or None,
        )
        # Preserve prior version snapshots when they sat beside the old file.
        history_dir = path.parent / ".history" / str(parsed.get("id") or path.stem)
        if history_dir.is_dir():
            dest = self.root / ".history" / created["id"]
            dest.mkdir(parents=True, exist_ok=True)
            for snap in history_dir.glob("*.md"):
                target = dest / snap.name
                if not target.exists():
                    atomic_write_bytes(target, snap.read_bytes())
        path.unlink()
        return {"id": created["id"], "from": path.name, "to": created["path"], "source": source}

    def _find(self, note_id: str | None) -> dict[str, Any] | None:
        if not note_id:
            return None
        for note in self.list_notes():
            if note["id"] == note_id:
                return note
        return None

    def _read_path(self, path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        parsed = parse_note(text)
        if not parsed.get("id"):
            return None
        parsed["path"] = path.relative_to(self.root).as_posix()
        parsed["folder"] = str(Path(parsed["path"]).parent.as_posix())
        if parsed["folder"] == ".":
            parsed["folder"] = ""
        parsed.setdefault("title", derive_title(parsed.get("content") or path.stem))
        parsed.setdefault("content", "")
        return parsed

    def _write_note(self, path: Path, note: Mapping[str, Any], *, snapshot: bool) -> None:
        payload = serialize_note(note)
        atomic_write_bytes(path, payload.encode("utf-8"))
        if snapshot:
            version = int(note.get("version") or 1)
            history = self.root / ".history" / str(note["id"]) / f"{version}.md"
            atomic_write_bytes(history, payload.encode("utf-8"))

    def _unique_path(self, folder: str, title: str, note_id: str, ignore: Path | None = None) -> Path:
        directory = self.root / folder
        directory.mkdir(parents=True, exist_ok=True)
        stem = slugify(title) or slugify(note_id) or "note"
        candidate = directory / f"{stem}.md"
        number = 2
        ignore_resolved = ignore.resolve() if ignore is not None and ignore.exists() else None
        while candidate.exists() and (ignore_resolved is None or candidate.resolve() != ignore_resolved):
            existing = self._read_path(candidate)
            if existing is not None and existing.get("id") == note_id:
                return candidate
            candidate = directory / f"{stem}-{number}.md"
            number += 1
        return candidate

    def _delete_unlocked(self, note_id: str) -> None:
        note = self._find(note_id)
        if note is None:
            return
        path = self.root / note["path"]
        if path.is_file():
            path.unlink()

    def _skip_path(self, path: Path) -> bool:
        relative = path.relative_to(self.root).as_posix()
        if relative.startswith(".history/") or relative.startswith("intake/"):
            return True
        # Legacy flat notes are adopted by migrate() and are not live notes yet.
        if "/" not in relative or relative.startswith("inbox/"):
            return True
        return False

    def _public(self, note: Mapping[str, Any], *, full: bool = False) -> dict[str, Any]:
        view = {
            "id": note.get("id"),
            "title": note.get("title"),
            "path": note.get("path"),
            "folder": note.get("folder"),
            "author_bucket": _author_bucket(str(note.get("folder") or ""), self.user),
            "created": note.get("created"),
            "updated": note.get("updated"),
            "version": note.get("version"),
            "by": note.get("by"),
            "kind": note.get("kind"),
            "category": note.get("category"),
            "scarab_note": note.get("scarab_note"),
            "quiet": bool(note.get("quiet")),
            "notified": bool(note.get("notified", True)),
            "metadata": {
                key: note.get(key)
                for key in (
                    "id",
                    "title",
                    "created",
                    "updated",
                    "version",
                    "by",
                    "author",
                    "kind",
                    "category",
                    "folder",
                    "scarab_note",
                    "quiet",
                    "notified",
                    "links",
                    "derived_from",
                    "split_from",
                    "split_into",
                    "intake_id",
                )
                if key in note
            },
        }
        if full:
            view["content"] = note.get("content")
            view["text"] = note.get("content")
        return view


def parse_note(text: str) -> dict[str, Any]:
    """Parse a Grimoire Markdown note. Plain Markdown is returned as content."""

    if text.startswith(HEADER_BEGIN + "\n"):
        lines = text.splitlines(keepends=True)
        if len(lines) >= 3 and lines[2].startswith(HEADER_END):
            try:
                header = json.loads(lines[1])
            except json.JSONDecodeError:
                header = {}
            body = "".join(lines[3:])
            if body.startswith("\n"):
                body = body[1:]
            if isinstance(header, dict):
                note = dict(header)
                note["content"] = body
                return note
    # Old notes may be plain Markdown, or YAML-like frontmatter.
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            header_text = text[4:end]
            body = text[end + 5 :]
            header = _parse_settings(header_text)
            header["content"] = body
            return header
    return {"content": text, "title": derive_title(text)}


def serialize_note(note: Mapping[str, Any]) -> str:
    header = {
        key: note.get(key)
        for key in (
            "id",
            "title",
            "author",
            "by",
            "kind",
            "category",
            "folder",
            "created",
            "updated",
            "version",
            "scarab_note",
            "quiet",
            "notified",
            "links",
            "derived_from",
            "split_from",
            "split_into",
            "intake_id",
            "cost_cap",
            "batch_size",
            "batch_schedule",
            "user",
            "source_path",
        )
        if key in note and note.get(key) is not None
    }
    body = note.get("content")
    if not isinstance(body, str):
        body = ""
    return f"{HEADER_BEGIN}\n{json.dumps(header, ensure_ascii=False, sort_keys=True)}\n{HEADER_END}\n{body}"


def derive_title(text: str) -> str:
    """Pick a real title from the first heading or the first non-empty line."""

    stamp = re.compile(
        r"^(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:?\d{2}(?::?\d{2})?Z?)?|\d{8}-\d{6})$"
    )
    for raw in text.splitlines():
        line = raw.strip()
        if not line or stamp.fullmatch(line):
            continue
        if line.startswith("#"):
            line = line.lstrip("#").strip()
        line = re.sub(r"^[-*]\s+", "", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line and not stamp.fullmatch(line):
            return line[:80]
    return "Untitled note"


def slugify(title: str) -> str:
    slug = _SLUG_RE.sub("-", title.strip().casefold()).strip("-")
    return slug[:80]


def _author_bucket(folder: str, user: str) -> str:
    if folder.startswith(f"{user}/"):
        return "user"
    if folder.startswith("agent/") or folder == "agent":
        return "agent"
    if folder.startswith("formatted") or folder == "formatted":
        return "formatted"
    if folder.startswith("."):
        return "settings"
    return "other"


def _category_of(folder: str) -> str | None:
    parts = folder.split("/")
    if len(parts) >= 2 and parts[0] == "agent" and parts[1] in CATEGORIES:
        return parts[1]
    return None


def _folder_token(folder: str) -> str:
    text = folder.strip().strip("/")
    if not text or ".." in text.split("/") or "\\" in text or "\x00" in text:
        raise GrimoireError("folder is not valid")
    return text


def _user_token(value: str) -> str:
    text = value.strip()
    if _USER_RE.fullmatch(text) is None:
        raise GrimoireError("user is not valid")
    return text


def _id_token(value: str) -> str:
    text = value.strip()
    if _ID_RE.fullmatch(text) is None:
        raise GrimoireError("id is not valid")
    return text


def _fresh_id(taken: set[str], title: str) -> str:
    stem = slugify(title) or "note"
    candidate = stem
    number = 2
    while candidate in taken or _ID_RE.fullmatch(candidate) is None:
        candidate = f"{stem}-{number}"
        number += 1
    return candidate


def _parse_settings(text: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.isdigit() or (value.startswith("-") and value[1:].isdigit()):
            found[key] = int(value)
        else:
            found[key] = value
    return found


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_for(path: Path) -> threading.RLock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _locks[key] = lock
        return lock


__all__ = [
    "CATEGORIES",
    "DEFAULT_USER",
    "GrimoireError",
    "GrimoireNotFound",
    "GrimoireStore",
    "MIGRATION_ID",
    "default_user",
    "derive_title",
    "parse_note",
    "serialize_note",
    "slugify",
]
