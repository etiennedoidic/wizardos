"""Scarab proposal and thread store.

Python 3.12 standard library only. Files live under ``<data>/scarab/``:

* ``proposals.json`` — pending and resolved proposals
* ``thread.json`` — the Scarab conversation

This component does not read Grimoire files. ``WOS_AI=off`` changes nothing.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.devdb import DevDBError, atomic_write_json

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}


class ScarabError(DevDBError):
    """The proposal or thread message cannot be stored."""


class ScarabNotFound(ScarabError):
    status = 404
    code = "not_found"


class ScarabStore:
    """JSON documents for proposals and the Scarab thread."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "scarab"
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for(self.root)

    def list_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        items = self._read_list("proposals.json")
        if status:
            items = [item for item in items if item.get("status") == status]
        items.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")), reverse=True)
        return items

    def get_proposal(self, proposal_id: str) -> dict[str, Any]:
        for item in self._read_list("proposals.json"):
            if str(item.get("id")) == str(proposal_id):
                return item
        raise ScarabNotFound("proposal not found")

    def add_proposal(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            items = self._read_list("proposals.json")
            proposal_id = str(raw.get("id") or (1 + max((int(item["id"]) for item in items if str(item.get("id", "")).isdigit()), default=0)))
            proposal = {
                "id": proposal_id,
                "kind": raw.get("kind"),
                "source_note_id": raw.get("source_note_id"),
                "summary": raw.get("summary") or "",
                "payload": raw.get("payload") or {},
                "status": raw.get("status") or "pending",
                "created_at": raw.get("created_at") or _now(),
                "quiet": bool(raw.get("quiet", False)),
                "notified": bool(raw.get("notified", True)),
            }
            items.append(proposal)
            atomic_write_json(self.root / "proposals.json", items)
            return proposal

    def update_proposal(self, proposal_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            items = self._read_list("proposals.json")
            found = None
            for item in items:
                if str(item.get("id")) == str(proposal_id):
                    item.update(fields)
                    found = item
                    break
            if found is None:
                raise ScarabNotFound("proposal not found")
            atomic_write_json(self.root / "proposals.json", items)
            return found

    def thread(self) -> list[dict[str, Any]]:
        return self._read_list("thread.json")

    def post(self, *, role: str, text: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        if not isinstance(text, str) or not text.strip():
            raise ScarabError("text is empty")
        with self._lock:
            messages = self._read_list("thread.json")
            message = {
                "id": str(1 + max((int(item["id"]) for item in messages if str(item.get("id", "")).isdigit()), default=0)),
                "role": role,
                "text": text.strip(),
                "created_at": _now(),
            }
            if extra:
                message.update(extra)
            messages.append(message)
            atomic_write_json(self.root / "thread.json", messages)
            return message

    def _read_list(self, name: str) -> list[dict[str, Any]]:
        path = self.root / name
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ScarabError(f"unreadable {name}", status=500, code="internal_error") from exc
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _locks[key] = lock
        return lock


__all__ = ["ScarabError", "ScarabNotFound", "ScarabStore"]
