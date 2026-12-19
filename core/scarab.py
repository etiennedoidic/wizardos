"""Scarab: file Grimoire inbox notes, with Claude when it is allowed.

``run_batch(store, config=None)`` is the batch entry Peon #3's
``POST /api/scarab/run`` and the CLI call. ``handle_thread_message``
answers find/refile requests and pending asks in the Scarab thread.

The store may be Peon #3's ``DevDB``, ``core.agent_store.PlanStore``, or
a lightweight adapter with ``data_dir``. Notes are filed into the
author-first Grimoire layout under ``<data>/grimoire/``.

AI
--
The Anthropic Messages API is called with :mod:`urllib` when ``WOS_AI``
is not ``off``, a key is configured, and the cost cap in
``grimoire/.agent-profile/`` would not be exceeded. The key is the
stripped contents of ``~/.config/wizardos/anthropic_key``, then
``ANTHROPIC_API_KEY``. It is sent only as an unredirected ``x-api-key``
header and is scrubbed from errors, logs, and stored text. The model is
``config["model"]``, ``SCARAB_MODEL``, ``ANTHROPIC_MODEL``, or
:data:`DEFAULT_MODEL` (``claude-haiku-4-5``).

``WOS_AI=off``, a missing key, a reached cost cap, or any API error
falls back to rule-based filing plus :mod:`core.scroll_suggest`
heuristics. Nothing is deleted unless the Scarab thread records an
explicit confirmation.

CLI, from the repository root::

    python3 -m core.scarab --data DIR
    python3 -m core.scarab --data DIR --times 3
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.devdb import DevDB, atomic_write_bytes, atomic_write_json
from core.scroll_suggest import heuristic_suggestions
from core.seance_llm import (
    ANTHROPIC_VERSION,
    MESSAGES_URL,
    AgentError,
    ai_off,
    bind_secret,
    clip,
    public_text,
    reset_secret,
    scrub,
    scrub_data,
)

DEFAULT_MODEL = "claude-haiku-4-5"
MAX_TOKENS = 4096
AI_TIMEOUT_SECONDS = 60
MAX_TOOL_ROUNDS = 12
KEY_FILE = Path(".config") / "wizardos" / "anthropic_key"
_MAX_KEY_BYTES = 4096
_MAX_BODY_BYTES = 1_000_000
_REDACTED = "[redacted]"

# Conservative Haiku list prices, USD per million tokens.
_INPUT_USD_PER_MTOK = 1.0
_OUTPUT_USD_PER_MTOK = 5.0
_DEFAULT_CALL_TOKENS = 4000

DEFAULT_CAPS = {
    "daily_usd": 1.0,
    "monthly_usd": 20.0,
    "daily_tokens": 500_000,
    "monthly_tokens": 5_000_000,
}

BY_WRITTEN = "llm_written"
SCARAB_NOTE_LINE = 'scarab_note: {"by": "llm_written"}'

LAYOUT_PREFIXES = (
    "etienne/projects/",
    "etienne/pensieve/decisions/",
    "etienne/budget/",
    "formatted/",
    "agent/",
)

SENSITIVE_MARKERS = (
    "password",
    "passwd",
    "secret key",
    "api key",
    "ssn",
    "social security",
    "diagnosis",
    "diagnosed",
    "prescription",
    "therapist",
    "psychiatr",
    "medical",
    "lawyer",
    "attorney",
    "lawsuit",
    "legal advice",
    "divorce",
    "custody",
    "bankrupt",
    "foreclosure",
    "debt crisis",
    "can't pay",
    "cannot pay",
    "private decision",
    "confidential",
    "health scare",
    "hospital",
)

DELETE_MARKERS = (
    "delete ",
    "delete this",
    "remove this",
    "erase this",
    "destroy this",
    "please delete",
)

NORTH_STAR_MARKERS = ("north star", "north-star", "northstar")

BUILTIN_PROMPT = (
    "You are Scarab, the WizardOS filing agent. Work only through the seven "
    "tools: read_inbox, split, title, move, link, propose, ask. "
    "Inside the Grimoire, file silently into the author-first layout: "
    "etienne/projects/<project>/, etienne/pensieve/decisions/, "
    "etienne/budget/, formatted/, or agent/<category>/. Give each note a "
    "real title, split multi-topic notes, and link repeated ideas including "
    "North Star concepts. Sign filed notes with scarab_note by llm_written. "
    "Sensitive notes (health, legal, private decisions, secrets, financial "
    "crisis) go quietly to etienne/pensieve/decisions/ with notify false. "
    "Outside the Grimoire, never create tasks, calendar items, or spells; "
    "emit proposals for task_wizard, planner, or wand. Never delete. Any "
    "delete intent must go through ask and wait for confirmation."
)

TOOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "read_inbox",
        "description": "List unfiled inbox scrolls and notes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string", "description": "Optional note id to read."}
            },
        },
    },
    {
        "name": "split",
        "description": "Split a multi-topic note into separate notes, preserving provenance.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "parts": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "text": {"type": "string"},
                        },
                    },
                },
            },
            "required": ["note_id"],
        },
    },
    {
        "name": "title",
        "description": "Assign a real, descriptive title to a note.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["note_id", "title"],
        },
    },
    {
        "name": "move",
        "description": "File or move a note into the author-first Grimoire layout.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "path": {"type": "string"},
            },
            "required": ["note_id", "path"],
        },
    },
    {
        "name": "link",
        "description": "Link repeated ideas and North Star concepts across notes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "target_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["note_id", "target_id"],
        },
    },
    {
        "name": "propose",
        "description": "Emit a proposal for work outside the Grimoire. Never create the item.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "kind": {
                    "type": "string",
                    "description": "task_wizard, planner, or wand",
                },
                "text": {"type": "string"},
            },
            "required": ["kind", "text"],
        },
    },
    {
        "name": "ask",
        "description": "Post a question or confirmation in the Scarab thread.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "note_id": {"type": "string"},
                "kind": {"type": "string"},
                "notify": {"type": "boolean"},
            },
            "required": ["text"],
        },
    },
)

TOOL_NAMES = tuple(spec["name"] for spec in TOOL_SPECS)


def run_batch(store: Any, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Process unfiled inbox items. Never raises for AI, key, or cap failures."""

    ctx = Session(store, config)
    token = bind_secret(ctx.api_key)
    try:
        return ctx.run_batch()
    except Exception as exc:
        reason = public_text(str(exc), (ctx.api_key,) if ctx.api_key else ())
        fallback = ctx.heuristic_batch(reason or "batch failed")
        fallback["error"] = reason
        return fallback
    finally:
        reset_secret(token)


def handle_thread_message(
    store: Any,
    text: str,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Handle a Scarab-thread find, refile, or pending-ask answer."""

    ctx = Session(store, config)
    token = bind_secret(ctx.api_key)
    try:
        return ctx.handle_thread_message(text if isinstance(text, str) else str(text or ""))
    except Exception as exc:
        reason = public_text(str(exc), (ctx.api_key,) if ctx.api_key else ())
        return {
            "reply": reason or "Scarab could not handle that message.",
            "matches": [],
            "refiled": [],
            "llm_action_ids": [],
            "asks": ctx.pending_asks() if "ctx" in locals() else [],
            "source": "heuristic",
        }
    finally:
        reset_secret(token)


def undo_llm_action(store: Any, action: Mapping[str, Any]) -> dict[str, Any]:
    """Reverse one Scarab ``llm_action``. Used by ``POST /api/llm_actions/{id}/undo``."""

    ctx = Session(store, None)
    return ctx.undo_action(dict(action))


def load_api_key(home: Path | None = None) -> str:
    """Return the Scarab Anthropic key, or ``""`` when none is configured."""

    root = Path.home() if home is None else Path(home)
    path = root / KEY_FILE
    try:
        if path.is_file() and path.stat().st_size <= _MAX_KEY_BYTES:
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except (OSError, UnicodeDecodeError):
        pass
    env = os.environ.get("ANTHROPIC_API_KEY")
    if isinstance(env, str) and env.strip():
        return env.strip()
    return ""


def model_name(config: Mapping[str, Any] | None = None) -> str:
    if isinstance(config, Mapping):
        raw = config.get("model")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    for key in ("SCARAB_MODEL", "ANTHROPIC_MODEL"):
        raw = os.environ.get(key, "")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return DEFAULT_MODEL


def load_prompts(grimoire_root: Path) -> str:
    """Load editable prompts, or the built-in system prompt."""

    folder = grimoire_root / "agent" / "scarab" / "prompts"
    chunks: list[str] = []
    if folder.is_dir():
        files = sorted(
            path
            for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in {".md", ".txt"} and not path.name.startswith(".")
        )
        for path in files:
            try:
                text = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if text:
                chunks.append(text)
    if chunks:
        return "\n\n".join(chunks)
    return BUILTIN_PROMPT


class Session:
    """One Scarab run against a resolved store."""

    def __init__(self, store: Any, config: Mapping[str, Any] | None) -> None:
        self.config = dict(config or {})
        self.adapter = StoreAdapter(store, self.config)
        self.data_dir = self.adapter.data_dir
        self.grimoire = self.adapter.grimoire_root
        self.api_key = load_api_key()
        self.model = model_name(self.config)
        self.action_ids: list[int] = []
        self.filed: list[dict[str, Any]] = []
        self.proposals: list[dict[str, Any]] = []
        self.asks: list[dict[str, Any]] = []
        self.skipped: list[dict[str, Any]] = []

    def run_batch(self) -> dict[str, Any]:
        self.adapter.ensure_layout()
        inbox = self.adapter.list_inbox()
        decision = self._ai_decision()
        source = "heuristic"
        fallback_reason = decision.get("reason")
        cost_capped = bool(decision.get("cost_capped"))
        if decision["use_ai"]:
            try:
                self._run_ai_loop(inbox)
                source = "ai"
                fallback_reason = None
            except Exception as exc:
                fallback_reason = public_text(str(exc), (self.api_key,))
                source = "heuristic"
        remaining = self.adapter.list_inbox()
        if remaining:
            self._heuristic_file_all(remaining, source=source if source == "ai" else "heuristic")
        if source != "ai" and not fallback_reason:
            fallback_reason = decision.get("reason") or "heuristic filing"
        return self._summary(source, fallback_reason, cost_capped, processed=len(inbox))

    def heuristic_batch(self, reason: str) -> dict[str, Any]:
        self.adapter.ensure_layout()
        inbox = self.adapter.list_inbox()
        self._heuristic_file_all(inbox, source="heuristic")
        return self._summary("heuristic", reason, False, processed=len(inbox))

    def handle_thread_message(self, text: str) -> dict[str, Any]:
        self.adapter.ensure_layout()
        stripped = text.strip()
        pending = self.pending_asks()
        lowered = stripped.casefold()
        if pending and _is_confirm(lowered):
            return self._confirm_ask(pending[-1], accept=True)
        if pending and _is_deny(lowered):
            return self._confirm_ask(pending[-1], accept=False)
        if _looks_like_delete(stripped):
            ask = self.tool_ask(
                {
                    "text": "Delete requested. Confirm in this thread before anything is removed.",
                    "kind": "delete",
                    "notify": True,
                    "payload": {"request": stripped},
                }
            )
            return {
                "reply": ask["text"],
                "matches": [],
                "refiled": [],
                "llm_action_ids": list(self.action_ids),
                "asks": [ask],
                "source": "heuristic",
            }
        refile = _parse_refile(stripped)
        if refile is not None:
            note_id, dest = refile
            moved = self.tool_move({"note_id": note_id, "path": dest})
            return {
                "reply": f"Refiled {note_id} to {moved.get('path')}.",
                "matches": [moved],
                "refiled": [moved],
                "llm_action_ids": list(self.action_ids),
                "asks": self.pending_asks(),
                "source": "heuristic",
            }
        query = _parse_find(stripped)
        matches = self.adapter.search_notes(query)
        return {
            "reply": f"Found {len(matches)} note(s)." if matches else "No matching notes.",
            "matches": matches,
            "refiled": [],
            "llm_action_ids": [],
            "asks": self.pending_asks(),
            "source": "heuristic",
        }

    def pending_asks(self) -> list[dict[str, Any]]:
        return [item for item in self.adapter.read_thread() if item.get("status") == "pending"]

    def undo_action(self, action: dict[str, Any]) -> dict[str, Any]:
        note_id = str(action.get("note_id") or "")
        if not note_id:
            target = str(action.get("target") or "")
            note_id = target.rsplit("/", 1)[-1]
        snapshot = action.get("before_note")
        if isinstance(snapshot, dict):
            self.adapter.restore_note(snapshot)
        else:
            before_path = action.get("before")
            if isinstance(before_path, str) and before_path:
                current = self.adapter.get_note(note_id)
                if current is not None:
                    current["path"] = before_path
                    current["filed"] = not str(before_path).startswith("inbox/")
                    self.adapter.write_note(current)
        after_path = action.get("after")
        if isinstance(after_path, str) and after_path and after_path != action.get("before"):
            leftover = self.adapter.note_file(after_path)
            before_file = self.adapter.note_file(str(action.get("before") or ""))
            if leftover.is_file() and leftover != before_file:
                leftover.unlink()
        return {"action": action, "undone": True, "note_id": note_id}

    def tool_read_inbox(self, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        note_id = payload.get("note_id")
        notes = self.adapter.list_inbox()
        if isinstance(note_id, str) and note_id.strip():
            notes = [note for note in notes if note.get("id") == note_id.strip()]
            if not notes:
                found = self.adapter.get_note(note_id.strip())
                notes = [found] if found else []
        return {"notes": notes}

    def tool_split(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        note_id = _require_id(payload.get("note_id"))
        note = self.adapter.require_note(note_id)
        parts = payload.get("parts")
        chunks = _normalize_parts(parts) if parts else split_topics(str(note.get("text") or ""))
        if len(chunks) < 2:
            return {"note_id": note_id, "parts": [note], "split": False}
        created = []
        before = dict(note)
        for index, chunk in enumerate(chunks, start=1):
            child_id = f"{note_id}-{index}"
            child = {
                "id": child_id,
                "title": chunk.get("title") or derive_title(chunk["text"]),
                "text": chunk["text"],
                "path": f"inbox/{child_id}.md",
                "filed": False,
                "derived_from": [note_id],
                "links": list(note.get("links") or []),
                "intake_id": note.get("intake_id"),
                "notify": True,
                "sensitive": bool(note.get("sensitive")),
            }
            self.adapter.write_note(child)
            created.append(child)
        note["split_into"] = [item["id"] for item in created]
        note["filed"] = True
        note["path"] = f"inbox/{note_id}.split.md"
        self.adapter.write_note(note)
        action = self._record(note_id, "text", before.get("text") or "", note.get("text") or "", before, note, op="split")
        return {"note_id": note_id, "parts": created, "split": True, "action_id": action["id"]}

    def tool_title(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        note_id = _require_id(payload.get("note_id"))
        title = str(payload.get("title") or "").strip() or derive_title("")
        note = self.adapter.require_note(note_id)
        before = dict(note)
        note["title"] = title
        self.adapter.write_note(note)
        action = self._record(note_id, "title", before.get("title") or "", title, before, note, op="title")
        return {"note": note, "action_id": action["id"]}

    def tool_move(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        note_id = _require_id(payload.get("note_id"))
        dest = sanitize_layout_path(str(payload.get("path") or ""), note_id)
        note = self.adapter.require_note(note_id)
        before = dict(note)
        signed = sign_note(note)
        signed["path"] = dest
        signed["filed"] = True
        signed["notify"] = False if signed.get("sensitive") else signed.get("notify", True)
        self.adapter.write_note(signed)
        old_path = str(before.get("path") or f"inbox/{note_id}.md")
        if old_path != dest:
            old_file = self.adapter.note_file(old_path)
            new_file = self.adapter.note_file(dest)
            if old_file.is_file() and old_file != new_file:
                old_file.unlink()
        action = self._record(
            note_id,
            "path",
            old_path,
            dest,
            before,
            signed,
            op="move",
        )
        filed = dict(signed)
        filed["action_id"] = action["id"]
        self.filed.append(filed)
        return filed

    def tool_link(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        note_id = _require_id(payload.get("note_id"))
        target_id = _require_id(payload.get("target_id"))
        note = self.adapter.require_note(note_id)
        target = self.adapter.require_note(target_id)
        before = dict(note)
        links = [str(item) for item in note.get("links") or []]
        if target_id not in links:
            links.append(target_id)
        note["links"] = links
        self.adapter.write_note(note)
        other = [str(item) for item in target.get("links") or []]
        if note_id not in other:
            other.append(note_id)
            target["links"] = other
            self.adapter.write_note(target)
        action = self._record(
            note_id,
            "text",
            before.get("text") or "",
            note.get("text") or "",
            before,
            note,
            op="link",
        )
        return {"note_id": note_id, "target_id": target_id, "links": links, "action_id": action["id"]}

    def tool_propose(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        kind = str(payload.get("kind") or "").strip()
        if kind not in {"task_wizard", "planner", "wand"}:
            kind = "task_wizard"
        text = str(payload.get("text") or "").strip()
        note_id = payload.get("note_id")
        proposal = {
            "id": self.adapter.next_id("proposal"),
            "kind": kind,
            "text": text,
            "note_id": note_id if isinstance(note_id, str) else None,
            "status": "proposed",
            "by": BY_WRITTEN,
        }
        self.adapter.add_proposal(proposal)
        self.proposals.append(proposal)
        return proposal

    def tool_ask(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        ask = {
            "id": self.adapter.next_id("ask"),
            "kind": str(payload.get("kind") or "ask"),
            "text": str(payload.get("text") or "").strip() or "Please confirm.",
            "note_id": payload.get("note_id") if isinstance(payload.get("note_id"), str) else None,
            "notify": False if payload.get("notify") is False else True,
            "status": "pending",
            "payload": payload.get("payload") if isinstance(payload.get("payload"), Mapping) else {},
        }
        self.adapter.add_thread(ask)
        self.asks.append(ask)
        return ask

    def execute_tool(self, name: str, payload: Mapping[str, Any] | None = None) -> Any:
        args = dict(payload or {})
        if name == "read_inbox":
            return self.tool_read_inbox(args)
        if name == "split":
            return self.tool_split(args)
        if name == "title":
            return self.tool_title(args)
        if name == "move":
            return self.tool_move(args)
        if name == "link":
            return self.tool_link(args)
        if name == "propose":
            return self.tool_propose(args)
        if name == "ask":
            return self.tool_ask(args)
        raise AgentError(f"unknown tool {name}", http_status=400, code="bad_request")

    def _ai_decision(self) -> dict[str, Any]:
        if ai_off():
            return {"use_ai": False, "reason": "WOS_AI=off", "cost_capped": False}
        if not self.api_key:
            return {"use_ai": False, "reason": "missing API key", "cost_capped": False}
        caps = self.adapter.read_caps()
        spend = self.adapter.read_spend()
        if _would_exceed(caps, spend, _DEFAULT_CALL_TOKENS):
            return {"use_ai": False, "reason": "cost cap reached", "cost_capped": True}
        return {"use_ai": True, "reason": None, "cost_capped": False}

    def _run_ai_loop(self, inbox: list[dict[str, Any]]) -> None:
        system = load_prompts(self.grimoire)
        user = (
            "File the unfiled inbox. Call read_inbox first. "
            "Use the other tools as needed. Inbox snapshot:\n"
            + json.dumps(scrub_data(inbox, (self.api_key,)), ensure_ascii=False)
        )
        messages: list[dict[str, Any]] = [{"role": "user", "content": user}]
        for _round in range(MAX_TOOL_ROUNDS):
            caps = self.adapter.read_caps()
            spend = self.adapter.read_spend()
            if _would_exceed(caps, spend, _DEFAULT_CALL_TOKENS):
                raise AgentError("cost cap reached", http_status=429, code="cost_capped")
            reply = post_messages(self.api_key, self.model, system, messages)
            usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
            self.adapter.add_spend(usage)
            content = reply.get("content") if isinstance(reply.get("content"), list) else []
            tool_uses = [block for block in content if isinstance(block, dict) and block.get("type") == "tool_use"]
            if not tool_uses:
                return
            messages.append({"role": "assistant", "content": content})
            results = []
            for block in tool_uses:
                name = str(block.get("name") or "")
                raw_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                try:
                    output = self.execute_tool(name, raw_input)
                    body = json.dumps(scrub_data(output, (self.api_key,)), ensure_ascii=False)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.get("id"),
                            "content": body,
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.get("id"),
                            "is_error": True,
                            "content": public_text(str(exc), (self.api_key,)),
                        }
                    )
            messages.append({"role": "user", "content": results})
            if reply.get("stop_reason") == "end_turn":
                return

    def _heuristic_file_all(self, notes: list[dict[str, Any]], *, source: str) -> None:
        for note in notes:
            self._heuristic_file_one(note, source=source)

    def _heuristic_file_one(self, note: dict[str, Any], *, source: str) -> None:
        text = str(note.get("text") or "")
        note_id = str(note.get("id") or "")
        if not note_id:
            return
        if _looks_like_delete(text):
            self.tool_ask(
                {
                    "text": f"Note {note_id} asks to delete. Confirm before anything is removed.",
                    "note_id": note_id,
                    "kind": "delete",
                    "notify": True,
                }
            )
            self.skipped.append({"id": note_id, "reason": "delete requires confirmation"})
            return
        sensitive = is_sensitive(text)
        parts = split_topics(text)
        working = [note]
        if len(parts) >= 2:
            split = self.tool_split({"note_id": note_id, "parts": parts})
            working = list(split.get("parts") or [])
        for item in working:
            current = self.adapter.get_note(str(item["id"])) or item
            title = current.get("title") or derive_title(str(current.get("text") or ""))
            self.tool_title({"note_id": current["id"], "title": title})
            dest = destination_for(str(current.get("text") or ""), title, sensitive=sensitive or is_sensitive(str(current.get("text") or "")))
            moved = self.tool_move({"note_id": current["id"], "path": dest})
            if sensitive or moved.get("sensitive"):
                moved["notify"] = False
            self._link_related(moved)
            self._propose_outside(moved)
            moved["source"] = source

    def _link_related(self, note: Mapping[str, Any]) -> None:
        note_id = str(note.get("id") or "")
        text = str(note.get("text") or "")
        others = [item for item in self.adapter.list_filed() if item.get("id") != note_id]
        north = _is_north_star(text)
        for other in others:
            other_text = str(other.get("text") or "")
            if north and _is_north_star(other_text):
                self.tool_link({"note_id": note_id, "target_id": other["id"], "reason": "north star"})
                continue
            if _shared_idea(text, other_text):
                self.tool_link({"note_id": note_id, "target_id": other["id"], "reason": "repeated idea"})

    def _propose_outside(self, note: Mapping[str, Any]) -> None:
        text = str(note.get("text") or "")
        suggestions = heuristic_suggestions(text, {"notes": self.adapter.list_filed()})
        seen: set[str] = set()
        for suggestion in suggestions:
            kind = _proposal_kind_from_suggestion(suggestion)
            if kind and kind not in seen:
                self.tool_propose({"note_id": note.get("id"), "kind": kind, "text": text})
                seen.add(kind)
        lowered = text.casefold()
        if "spell" in lowered and "wand" not in seen:
            self.tool_propose({"note_id": note.get("id"), "kind": "wand", "text": text})
        if any(token in lowered for token in ("schedule", "calendar", "on monday", "tomorrow")) and "planner" not in seen:
            if not any(item.get("kind") == "planner" and item.get("note_id") == note.get("id") for item in self.proposals):
                self.tool_propose({"note_id": note.get("id"), "kind": "planner", "text": text})
        if any(token in lowered for token in ("todo", "to-do", "to do", "task:")) and "task_wizard" not in seen:
            if not any(item.get("kind") == "task_wizard" and item.get("note_id") == note.get("id") for item in self.proposals):
                self.tool_propose({"note_id": note.get("id"), "kind": "task_wizard", "text": text})

    def _record(
        self,
        note_id: str,
        field: str,
        before: str,
        after: str,
        before_note: Mapping[str, Any],
        after_note: Mapping[str, Any],
        *,
        op: str,
    ) -> dict[str, Any]:
        intake_id = str(after_note.get("intake_id") or before_note.get("intake_id") or "scarab")
        action = self.adapter.append_action(
            {
                "target": f"{intake_id}/notes/{note_id}",
                "field": field if field in {"title", "text", "path"} else "text",
                "before": before if isinstance(before, str) else json.dumps(before, ensure_ascii=False),
                "after": after if isinstance(after, str) else json.dumps(after, ensure_ascii=False),
                "by": BY_WRITTEN,
                "kind": "scarab",
                "op": op,
                "note_id": note_id,
                "before_note": dict(before_note),
                "after_note": dict(after_note),
            }
        )
        self.action_ids.append(int(action["id"]))
        return action

    def _confirm_ask(self, ask: Mapping[str, Any], *, accept: bool) -> dict[str, Any]:
        thread = self.adapter.read_thread()
        for item in thread:
            if item.get("id") == ask.get("id"):
                item["status"] = "confirmed" if accept else "declined"
        self.adapter.write_thread(thread)
        if accept and ask.get("kind") == "delete":
            # Confirmed delete still does not silently drop history: mark the
            # note deleted and keep the file under agent/deleted/.
            payload = ask.get("payload") if isinstance(ask.get("payload"), Mapping) else {}
            note_id = ask.get("note_id")
            if not note_id and isinstance(payload.get("request"), str):
                found = re.search(r"([A-Za-z0-9][A-Za-z0-9._-]{0,127})", payload["request"])
                note_id = found.group(1) if found else None
            moved = None
            if isinstance(note_id, str) and self.adapter.get_note(note_id):
                moved = self.tool_move({"note_id": note_id, "path": f"agent/deleted/{note_id}.md"})
            return {
                "reply": "Confirmed. The note was moved to agent/deleted/.",
                "matches": [moved] if moved else [],
                "refiled": [moved] if moved else [],
                "llm_action_ids": list(self.action_ids),
                "asks": [],
                "source": "heuristic",
            }
        return {
            "reply": "Confirmed." if accept else "Cancelled. Nothing was deleted.",
            "matches": [],
            "refiled": [],
            "llm_action_ids": list(self.action_ids),
            "asks": self.pending_asks(),
            "source": "heuristic",
        }

    def _summary(
        self,
        source: str,
        fallback_reason: str | None,
        cost_capped: bool,
        *,
        processed: int,
    ) -> dict[str, Any]:
        return {
            "processed": processed,
            "filed": list(self.filed),
            "proposals": list(self.proposals),
            "asks": list(self.asks),
            "skipped": list(self.skipped),
            "cost_capped": cost_capped,
            "source": source,
            "fallback_reason": fallback_reason,
            "llm_action_ids": list(self.action_ids),
            "model": self.model if source == "ai" else "heuristic",
        }


class StoreAdapter:
    """Filesystem + DevDB adapter. Works with DevDB, PlanStore, or ``data_dir``."""

    def __init__(self, store: Any, config: Mapping[str, Any]) -> None:
        self.raw = store
        self.data_dir = _data_dir(store, config)
        self.grimoire_root = self.data_dir / "grimoire"
        self.db = _as_db(store, self.data_dir)

    def ensure_layout(self) -> None:
        for relative in (
            "inbox",
            "etienne/projects",
            "etienne/pensieve/decisions",
            "etienne/budget",
            "formatted",
            "agent/scarab/prompts",
            "agent/notes",
            ".agent-profile",
        ):
            (self.grimoire_root / relative).mkdir(parents=True, exist_ok=True)
        profile = self.profile_dir()
        caps_path = profile / "cost_cap.json"
        if not caps_path.is_file():
            atomic_write_json(caps_path, dict(DEFAULT_CAPS))
        spend_path = profile / "spend.json"
        if not spend_path.is_file():
            atomic_write_json(spend_path, {"days": {}, "months": {}})

    def profile_dir(self) -> Path:
        return self.grimoire_root / ".agent-profile"

    def note_file(self, relative: str) -> Path:
        cleaned = relative.lstrip("/")
        return self.grimoire_root / cleaned

    def list_inbox(self) -> list[dict[str, Any]]:
        notes = []
        seen: set[str] = set()
        inbox_dir = self.grimoire_root / "inbox"
        if inbox_dir.is_dir():
            for path in sorted(inbox_dir.glob("*")):
                if not path.is_file() or path.suffix.lower() not in {".md", ".txt"}:
                    continue
                if path.name.endswith(".split.md"):
                    continue
                note = self._read_file_note(path, filed=False)
                if note["id"] not in seen:
                    notes.append(note)
                    seen.add(note["id"])
        if self.db is not None:
            for raw in self.db.list_notes():
                if raw.get("filed") or raw.get("path") and not str(raw.get("path")).startswith("inbox/"):
                    continue
                if raw.get("split_into"):
                    continue
                note_id = str(raw.get("id") or "")
                if not note_id or note_id in seen:
                    continue
                notes.append(self._from_db_note(raw))
                seen.add(note_id)
        sidecar = self._read_json(self.grimoire_root / "inbox" / "notes.json", [])
        if isinstance(sidecar, list):
            for raw in sidecar:
                if not isinstance(raw, dict) or raw.get("filed"):
                    continue
                note_id = str(raw.get("id") or "")
                if note_id and note_id not in seen:
                    notes.append(self._normalize_note(raw, filed=False))
                    seen.add(note_id)
        return notes

    def list_filed(self) -> list[dict[str, Any]]:
        found = []
        seen: set[str] = set()
        if self.grimoire_root.is_dir():
            for path in sorted(self.grimoire_root.rglob("*.md")):
                relative = path.relative_to(self.grimoire_root).as_posix()
                if relative.startswith("inbox/") or relative.startswith(".agent-profile/"):
                    continue
                if "/prompts/" in relative:
                    continue
                note = self._read_file_note(path, filed=True)
                if note["id"] not in seen:
                    found.append(note)
                    seen.add(note["id"])
        return found

    def get_note(self, note_id: str) -> dict[str, Any] | None:
        for note in self.list_inbox() + self.list_filed():
            if note.get("id") == note_id:
                return note
        index = self._index()
        relative = index.get(note_id)
        if isinstance(relative, str):
            path = self.note_file(relative)
            if path.is_file():
                return self._read_file_note(path, filed=not relative.startswith("inbox/"))
        if self.db is not None:
            raw = self.db.get_note(note_id)
            if raw is not None:
                return self._from_db_note(raw)
        return None

    def require_note(self, note_id: str) -> dict[str, Any]:
        note = self.get_note(note_id)
        if note is None:
            raise AgentError(f"note {note_id} was not found", http_status=404, code="not_found")
        return note

    def write_note(self, note: Mapping[str, Any]) -> dict[str, Any]:
        stored = self._normalize_note(note, filed=bool(note.get("filed")))
        relative = str(stored.get("path") or f"inbox/{stored['id']}.md")
        stored["path"] = relative
        path = self.note_file(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(path, render_note(stored).encode("utf-8"))
        index = self._index()
        index[stored["id"]] = relative
        atomic_write_json(self.grimoire_root / ".agent-profile" / "index.json", index)
        self._sync_db(stored)
        return stored

    def restore_note(self, snapshot: Mapping[str, Any]) -> None:
        note_id = str(snapshot.get("id") or "")
        current = self.get_note(note_id) if note_id else None
        restored = self.write_note(snapshot)
        if current and current.get("path") and current.get("path") != restored.get("path"):
            leftover = self.note_file(str(current["path"]))
            if leftover.is_file():
                leftover.unlink()

    def search_notes(self, query: str) -> list[dict[str, Any]]:
        needle = query.strip().casefold()
        pool = self.list_inbox() + self.list_filed()
        if not needle:
            return pool
        matched = []
        for note in pool:
            blob = " ".join(
                str(note.get(key) or "") for key in ("id", "title", "text", "path")
            ).casefold()
            if needle in blob:
                matched.append(note)
        return matched

    def read_caps(self) -> dict[str, float]:
        caps = dict(DEFAULT_CAPS)
        profile = self.profile_dir()
        for name in ("cost_cap.json", "config.json", "profile.json", "caps.json"):
            payload = self._read_json(profile / name, None)
            if isinstance(payload, dict):
                caps.update(_extract_caps(payload))
        scarab = self._read_json(profile / "scarab.json", None)
        if isinstance(scarab, dict):
            caps.update(_extract_caps(scarab))
        return caps

    def read_spend(self) -> dict[str, Any]:
        payload = self._read_json(self.profile_dir() / "spend.json", {"days": {}, "months": {}})
        if not isinstance(payload, dict):
            return {"days": {}, "months": {}}
        payload.setdefault("days", {})
        payload.setdefault("months", {})
        return payload

    def add_spend(self, usage: Mapping[str, Any]) -> None:
        tokens_in = _as_int(usage.get("input_tokens"))
        tokens_out = _as_int(usage.get("output_tokens"))
        tokens = tokens_in + tokens_out
        if tokens <= 0:
            tokens = _DEFAULT_CALL_TOKENS
            tokens_in = tokens
        usd = (tokens_in / 1_000_000) * _INPUT_USD_PER_MTOK + (tokens_out / 1_000_000) * _OUTPUT_USD_PER_MTOK
        now = datetime.now(timezone.utc)
        day = now.strftime("%Y-%m-%d")
        month = now.strftime("%Y-%m")
        spend = self.read_spend()
        day_row = dict(spend["days"].get(day) or {"usd": 0.0, "tokens": 0})
        month_row = dict(spend["months"].get(month) or {"usd": 0.0, "tokens": 0})
        day_row["usd"] = float(day_row.get("usd") or 0) + usd
        day_row["tokens"] = int(day_row.get("tokens") or 0) + tokens
        month_row["usd"] = float(month_row.get("usd") or 0) + usd
        month_row["tokens"] = int(month_row.get("tokens") or 0) + tokens
        spend["days"][day] = day_row
        spend["months"][month] = month_row
        atomic_write_json(self.profile_dir() / "spend.json", spend)

    def append_action(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        path = self.data_dir / "llm_actions.json"
        actions = self._read_json(path, [])
        if not isinstance(actions, list):
            actions = []
        action_id = 1 + max((int(item.get("id") or 0) for item in actions if isinstance(item, dict)), default=0)
        action = {
            "id": action_id,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "target": raw["target"],
            "field": raw["field"],
            "before": raw["before"],
            "after": raw["after"],
            "by": raw["by"],
        }
        for key in ("kind", "op", "note_id", "before_note", "after_note"):
            if key in raw:
                action[key] = raw[key]
        actions.append(action)
        atomic_write_json(path, actions)
        return action

    def read_thread(self) -> list[dict[str, Any]]:
        payload = self._read_json(self.grimoire_root / "agent" / "scarab" / "thread.json", [])
        if not isinstance(payload, list):
            return []
        return [item for item in payload if isinstance(item, dict)]

    def write_thread(self, thread: list[dict[str, Any]]) -> None:
        path = self.grimoire_root / "agent" / "scarab" / "thread.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, thread)

    def add_thread(self, item: Mapping[str, Any]) -> None:
        thread = self.read_thread()
        thread.append(dict(item))
        self.write_thread(thread)

    def add_proposal(self, proposal: Mapping[str, Any]) -> None:
        path = self.grimoire_root / "agent" / "scarab" / "proposals.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = self._read_json(path, [])
        if not isinstance(rows, list):
            rows = []
        rows.append(dict(proposal))
        atomic_write_json(path, rows)

    def next_id(self, prefix: str) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
        return f"{prefix}-{stamp}"

    def _index(self) -> dict[str, str]:
        payload = self._read_json(self.profile_dir() / "index.json", {})
        if not isinstance(payload, dict):
            return {}
        return {str(key): str(value) for key, value in payload.items()}

    def _read_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return default

    def _read_file_note(self, path: Path, *, filed: bool) -> dict[str, Any]:
        relative = path.relative_to(self.grimoire_root).as_posix()
        text = path.read_text(encoding="utf-8")
        parsed = parse_rendered(text)
        note_id = parsed.get("id") or path.stem
        parsed["id"] = note_id
        parsed["path"] = relative
        parsed["filed"] = filed
        parsed.setdefault("text", text)
        parsed.setdefault("title", derive_title(parsed.get("text") or ""))
        return self._normalize_note(parsed, filed=filed)

    def _from_db_note(self, raw: Mapping[str, Any]) -> dict[str, Any]:
        note = {
            "id": raw.get("id"),
            "title": raw.get("title") or derive_title(str(raw.get("text") or "")),
            "text": raw.get("text") or "",
            "path": raw.get("path") or f"inbox/{raw.get('id')}.md",
            "filed": bool(raw.get("filed")),
            "links": list(raw.get("links") or []),
            "derived_from": list(raw.get("derived_from") or []),
            "intake_id": raw.get("intake_id"),
            "sensitive": bool(raw.get("sensitive")),
            "notify": raw.get("notify", True),
        }
        return self._normalize_note(note, filed=bool(note["filed"]))

    def _normalize_note(self, raw: Mapping[str, Any], *, filed: bool) -> dict[str, Any]:
        note_id = str(raw.get("id") or "note")
        text = str(raw.get("text") or "")
        return {
            "id": note_id,
            "title": str(raw.get("title") or derive_title(text)),
            "text": text,
            "path": str(raw.get("path") or (f"inbox/{note_id}.md")),
            "filed": bool(raw.get("filed", filed)),
            "links": [str(item) for item in raw.get("links") or []],
            "derived_from": [str(item) for item in raw.get("derived_from") or []],
            "intake_id": raw.get("intake_id"),
            "sensitive": bool(raw.get("sensitive") or is_sensitive(text)),
            "notify": False if raw.get("sensitive") or is_sensitive(text) else bool(raw.get("notify", True)),
            "scarab_note": raw.get("scarab_note"),
            "by": raw.get("by") or ("llm_written" if filed else "human"),
            "split_into": list(raw.get("split_into") or []),
        }

    def _sync_db(self, note: Mapping[str, Any]) -> None:
        if self.db is None:
            return
        intake_id = note.get("intake_id")
        if not isinstance(intake_id, str) or not intake_id:
            found = self.db.get_note(str(note["id"]))
            intake_id = found.get("intake_id") if found else None
        if not isinstance(intake_id, str) or not intake_id:
            return
        doc = self.db.get_intake(intake_id)
        if doc is None:
            return
        changed = False
        for item in doc.get("notes") or []:
            if item.get("id") != note["id"]:
                continue
            item["text"] = note.get("text") or item.get("text")
            item["title"] = note.get("title")
            item["path"] = note.get("path")
            item["filed"] = note.get("filed")
            item["links"] = list(note.get("links") or [])
            item["scarab_note"] = note.get("scarab_note")
            item["by"] = BY_WRITTEN if note.get("filed") else item.get("by") or "human"
            item["sensitive"] = note.get("sensitive")
            item["notify"] = note.get("notify")
            changed = True
        if note.get("derived_from") and not any(item.get("id") == note["id"] for item in doc.get("notes") or []):
            doc.setdefault("notes", []).append(
                {
                    "id": note["id"],
                    "version": 1,
                    "kind": "Dump",
                    "text": note.get("text") or "",
                    "by": BY_WRITTEN,
                    "created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "cat": None,
                    "title": note.get("title"),
                    "path": note.get("path"),
                    "filed": note.get("filed"),
                    "derived_from": list(note.get("derived_from") or []),
                    "links": list(note.get("links") or []),
                    "scarab_note": note.get("scarab_note"),
                }
            )
            changed = True
        if changed:
            version = int(doc.get("version") or 1)
            try:
                self.db.put_intake(intake_id, doc, version)
            except Exception:
                return


def post_messages(
    api_key: str,
    model: str,
    system: str,
    messages: list[dict[str, Any]],
) -> dict[str, Any]:
    """POST one Messages request with Scarab tools. The key stays in the header."""

    payload = {
        "model": scrub(model, (api_key,)),
        "max_tokens": MAX_TOKENS,
        "system": scrub(system, (api_key,)),
        "tools": list(TOOL_SPECS),
        "messages": scrub_data(messages, (api_key,)),
    }
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        MESSAGES_URL,
        data=encoded,
        method="POST",
        headers={
            "content-type": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
        },
    )
    req.add_unredirected_header("x-api-key", api_key)
    try:
        with urllib.request.urlopen(req, timeout=AI_TIMEOUT_SECONDS) as response:
            raw = response.read(_MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = public_text(_http_detail(exc), (api_key,))
        try:
            exc.close()
        except Exception:
            pass
        raise AgentError(
            clip(f"Anthropic API returned HTTP {exc.code}: {detail}" if detail else f"Anthropic API returned HTTP {exc.code}"),
            http_status=502,
            code="ai_failed",
        ) from None
    except urllib.error.URLError as exc:
        reason = public_text(str(exc.reason), (api_key,))
        raise AgentError(clip(f"Anthropic API request failed: {reason}"), http_status=502, code="ai_failed") from None
    except TimeoutError:
        raise AgentError("Anthropic API request timed out.", http_status=502, code="ai_failed") from None
    except AgentError:
        raise
    except OSError as exc:
        reason = public_text(str(exc), (api_key,))
        raise AgentError(clip(f"Anthropic API request failed: {reason}"), http_status=502, code="ai_failed") from None
    if len(raw) > _MAX_BODY_BYTES:
        raise AgentError("The response was too large.", http_status=502, code="ai_failed")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AgentError("Anthropic API returned invalid JSON.", http_status=502, code="ai_failed") from None
    if not isinstance(parsed, dict):
        raise AgentError("Anthropic API returned an unexpected payload.", http_status=502, code="ai_failed")
    return scrub_data(parsed, (api_key,))


def split_topics(text: str) -> list[dict[str, str]]:
    raw = text.strip()
    if not raw:
        return []
    heading_parts = _split_headings(raw)
    if len(heading_parts) >= 2:
        return heading_parts
    blocks = [block.strip() for block in re.split(r"\n\s*\n", raw) if block.strip()]
    labeled = []
    for block in blocks:
        match = re.match(r"^([A-Z][^:\n]{1,40}):\s*(.+)$", block, re.S)
        if match:
            labeled.append({"title": match.group(1).strip(), "text": block})
    if len(labeled) >= 2:
        return labeled
    return [{"title": derive_title(raw), "text": raw}]


def derive_title(text: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip().lstrip("#").strip()
        if not cleaned or cleaned.startswith("scarab_note:"):
            continue
        cleaned = cleaned.split(":", 1)[0] if ":" in cleaned[:48] else cleaned
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
        if cleaned:
            return cleaned[:80]
    return "Untitled note"


def destination_for(text: str, title: str, *, sensitive: bool) -> str:
    slug = _slug(title or derive_title(text) or "note")
    if sensitive:
        return f"etienne/pensieve/decisions/{slug}.md"
    lowered = f"{title}\n{text}".casefold()
    if any(token in lowered for token in ("budget", "invoice", "expense", "usd", "salary", "$")):
        return f"etienne/budget/{slug}.md"
    project = _project_name(title, text)
    if project:
        return f"etienne/projects/{project}/{slug}.md"
    if text.lstrip().startswith("#") or "formatted" in lowered:
        return f"formatted/{slug}.md"
    category = _agent_category(lowered)
    return f"agent/{category}/{slug}.md"


def sanitize_layout_path(path: str, note_id: str) -> str:
    cleaned = path.strip().lstrip("/")
    if cleaned.endswith("/"):
        cleaned = cleaned + f"{_slug(note_id)}.md"
    if not cleaned.endswith(".md"):
        cleaned = cleaned + ".md"
    if ".." in Path(cleaned).parts or cleaned.startswith("."):
        cleaned = f"agent/notes/{_slug(note_id)}.md"
    allowed = (
        cleaned.startswith("etienne/projects/")
        or cleaned.startswith("etienne/pensieve/decisions/")
        or cleaned.startswith("etienne/budget/")
        or cleaned.startswith("formatted/")
        or cleaned.startswith("agent/")
        or cleaned.startswith("inbox/")
    )
    if not allowed:
        cleaned = f"agent/notes/{_slug(note_id)}.md"
    return cleaned


def sign_note(note: Mapping[str, Any]) -> dict[str, Any]:
    signed = dict(note)
    text = str(signed.get("text") or "")
    if SCARAB_NOTE_LINE not in text:
        text = text.rstrip() + "\n\n" + SCARAB_NOTE_LINE + "\n"
    signed["text"] = text
    signed["scarab_note"] = {"by": BY_WRITTEN, "text": SCARAB_NOTE_LINE}
    signed["by"] = BY_WRITTEN
    signed["sensitive"] = bool(signed.get("sensitive") or is_sensitive(text))
    if signed["sensitive"]:
        signed["notify"] = False
    return signed


def render_note(note: Mapping[str, Any]) -> str:
    header = {
        "id": note.get("id"),
        "title": note.get("title"),
        "path": note.get("path"),
        "links": list(note.get("links") or []),
        "derived_from": list(note.get("derived_from") or []),
        "by": note.get("by") or BY_WRITTEN,
        "sensitive": bool(note.get("sensitive")),
        "notify": bool(note.get("notify", True)),
        "scarab_note": note.get("scarab_note") or {"by": BY_WRITTEN},
        "intake_id": note.get("intake_id"),
    }
    body = str(note.get("text") or "")
    return "---scarab\n" + json.dumps(header, ensure_ascii=False) + "\n---\n" + body


def parse_rendered(text: str) -> dict[str, Any]:
    if text.startswith("---scarab\n"):
        rest = text[len("---scarab\n") :]
        line, _sep, body = rest.partition("\n")
        try:
            header = json.loads(line)
        except json.JSONDecodeError:
            header = {}
        if body.startswith("---\n"):
            body = body[4:]
        elif body.startswith("---"):
            body = body[3:]
        if isinstance(header, dict):
            header["text"] = body
            return header
    return {"text": text, "title": derive_title(text)}


def is_sensitive(text: str) -> bool:
    lowered = text.casefold()
    return any(marker in lowered for marker in SENSITIVE_MARKERS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m core.scarab")
    parser.add_argument("--data", default=None, help="data directory (default: WOS_DATA_DIR or ~/.wos-dev)")
    parser.add_argument("--times", type=int, default=1, help="how many batches to run")
    parser.add_argument("--model", default=None)
    args = parser.parse_args(argv)
    data_dir = Path(args.data).expanduser() if args.data else None
    store = DevDB.open(data_dir)
    config: dict[str, Any] = {}
    if args.model:
        config["model"] = args.model
    times = max(1, int(args.times or 1))
    last: dict[str, Any] = {}
    for _ in range(times):
        last = run_batch(store, config)
    json.dump(scrub_data(last, (load_api_key(),) if load_api_key() else ()), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


def _data_dir(store: Any, config: Mapping[str, Any]) -> Path:
    if isinstance(config.get("data_dir"), (str, Path)):
        return Path(str(config["data_dir"])).expanduser()
    for attr in ("data_dir",):
        value = getattr(store, attr, None)
        if value:
            return Path(value)
    db = getattr(store, "db", None)
    if db is not None and getattr(db, "data_dir", None):
        return Path(db.data_dir)
    if isinstance(store, (str, Path)):
        return Path(store)
    raw = os.environ.get("WOS_DATA_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".wos-dev"


def _as_db(store: Any, data_dir: Path) -> DevDB | None:
    if isinstance(store, DevDB):
        return store
    db = getattr(store, "db", None)
    if isinstance(db, DevDB):
        return db
    try:
        return DevDB.open(data_dir)
    except Exception:
        return None


def _extract_caps(payload: Mapping[str, Any]) -> dict[str, float]:
    found: dict[str, float] = {}
    nested = payload.get("cost_cap") if isinstance(payload.get("cost_cap"), Mapping) else payload
    mapping = {
        "daily_usd": ("daily_usd", "daily_usd_cap", "usd_daily"),
        "monthly_usd": ("monthly_usd", "monthly_usd_cap", "usd_monthly"),
        "daily_tokens": ("daily_tokens", "daily_token_cap", "tokens_daily"),
        "monthly_tokens": ("monthly_tokens", "monthly_token_cap", "tokens_monthly"),
    }
    for dest, keys in mapping.items():
        for key in keys:
            if key in nested and nested[key] is not None:
                try:
                    found[dest] = float(nested[key])
                except (TypeError, ValueError):
                    pass
                break
    return found


def _would_exceed(caps: Mapping[str, float], spend: Mapping[str, Any], upcoming_tokens: int) -> bool:
    now = datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    day_row = (spend.get("days") or {}).get(day) or {}
    month_row = (spend.get("months") or {}).get(month) or {}
    upcoming_usd = (upcoming_tokens / 1_000_000) * _OUTPUT_USD_PER_MTOK
    checks = (
        (float(day_row.get("usd") or 0) + upcoming_usd, _cap_value(caps, "daily_usd")),
        (float(month_row.get("usd") or 0) + upcoming_usd, _cap_value(caps, "monthly_usd")),
        (float(day_row.get("tokens") or 0) + upcoming_tokens, _cap_value(caps, "daily_tokens")),
        (float(month_row.get("tokens") or 0) + upcoming_tokens, _cap_value(caps, "monthly_tokens")),
    )
    return any(current > limit for current, limit in checks)


def _http_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(_MAX_BODY_BYTES)
    except Exception:
        return ""
    if not raw:
        return ""
    return raw.decode("utf-8", errors="replace").strip()


def _require_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AgentError("note_id is required", http_status=400, code="bad_request")
    return value.strip()


def _normalize_parts(parts: object) -> list[dict[str, str]]:
    if not isinstance(parts, list):
        return []
    chunks = []
    for item in parts:
        if isinstance(item, str) and item.strip():
            chunks.append({"title": derive_title(item), "text": item.strip()})
        elif isinstance(item, Mapping) and str(item.get("text") or "").strip():
            text = str(item.get("text")).strip()
            chunks.append({"title": str(item.get("title") or derive_title(text)), "text": text})
    return chunks


def _split_headings(text: str) -> list[dict[str, str]]:
    matches = list(re.finditer(r"(?m)^(#{1,3}\s+.+|[A-Z][^:\n]{1,40}:)\s*$", text))
    if len(matches) < 2:
        # Also accept "Heading: body" on the same line, repeated.
        inline = list(re.finditer(r"(?m)^([A-Z][^:\n]{1,40}):\s+\S", text))
        if len(inline) < 2:
            return []
        parts = []
        for index, match in enumerate(inline):
            start = match.start()
            end = inline[index + 1].start() if index + 1 < len(inline) else len(text)
            block = text[start:end].strip()
            title = match.group(1).strip()
            parts.append({"title": title, "text": block})
        return parts
    parts = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[start:end].strip()
        title = match.group(1).strip().lstrip("#").strip().rstrip(":")
        parts.append({"title": title, "text": block})
    return parts


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-._")
    return (slug or "note")[:80]


def _project_name(title: str, text: str) -> str | None:
    blob = f"{title}\n{text}"
    match = re.search(r"(?i)\bproject\s+([A-Za-z0-9][A-Za-z0-9._-]{1,40})", blob)
    if match:
        return _slug(match.group(1)).lower()
    match = re.search(r"(?i)\b(hyphi|wizardos|grimoire|scarab)\b", blob)
    if match:
        return match.group(1).lower()
    return None


def _agent_category(lowered: str) -> str:
    if "idea" in lowered:
        return "ideas"
    if "log" in lowered:
        return "log"
    return "notes"


def _is_north_star(text: str) -> bool:
    lowered = text.casefold()
    return any(marker in lowered for marker in NORTH_STAR_MARKERS)


def _shared_idea(left: str, right: str) -> bool:
    def tokens(text: str) -> set[str]:
        return {token for token in re.findall(r"[a-z0-9]{5,}", text.casefold()) if token not in {"about", "their", "there", "which"}}

    overlap = tokens(left) & tokens(right)
    return len(overlap) >= 3


def _proposal_kind_from_suggestion(suggestion: Mapping[str, Any]) -> str | None:
    kind = suggestion.get("kind")
    if kind in {"estimate", "pin"}:
        return "task_wizard"
    if kind in {"calendar", "seance"}:
        return "planner"
    return None


def _looks_like_delete(text: str) -> bool:
    lowered = text.casefold()
    return any(marker in lowered for marker in DELETE_MARKERS) or lowered.strip() in {"delete", "remove"}


def _is_confirm(lowered: str) -> bool:
    return lowered in {"yes", "y", "confirm", "confirmed", "ok", "do it"} or lowered.startswith("yes ")


def _is_deny(lowered: str) -> bool:
    return lowered in {"no", "n", "cancel", "stop", "don't", "do not"} or lowered.startswith("no ")


def _parse_find(text: str) -> str:
    match = re.match(r"(?i)^(find|search|look up)\s+(.+)$", text.strip())
    if match:
        return match.group(2).strip()
    return text.strip()


def _parse_refile(text: str) -> tuple[str, str] | None:
    match = re.match(
        r"(?i)^(?:refile|move|file)\s+(\S+)\s+(?:to|into)\s+(\S+)\s*$",
        text.strip(),
    )
    if not match:
        return None
    return match.group(1), match.group(2)


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _cap_value(caps: Mapping[str, float], key: str) -> float:
    if key in caps and caps[key] is not None:
        return float(caps[key])
    return float(DEFAULT_CAPS[key])


# Public tool table for Claude and deterministic callers.
TOOLS = {name: name for name in TOOL_NAMES}


if __name__ == "__main__":
    raise SystemExit(main())
