"""Seance: one Anthropic reply, stored in the grimoire.

``POST /api/seance`` reads context notes, sends them with the prompt to the
Anthropic Messages API, and writes two notes. The prompt is a ``human`` note.
The reply is an ``agent`` note whose ``model`` is the model that was called
and whose ``derived_from`` lists the prompt note and the context notes.

This module does not import :mod:`http.server` or ``wizardos.core.server``.
The server loads it and calls :func:`register`. Patterns sit under ``/api/``.
A handler returns a dict, or a ``(status, payload)`` pair. A string payload
is plain text (the server sends ``text/plain``). :class:`GrimoireError` uses
:func:`api_error`.

Configuration
-------------
* ``WOS_AI=off`` — do not call the API. HTTP 503, plain text, telling the
  caller to copy the prompt and context into an AI chat and save the reply
  as a note.
* ``ANTHROPIC_API_KEY`` — the key. When that variable is unset or blank, the
  key is the stripped contents of ``~/wos/config/anthropic.key``.
* ``ANTHROPIC_MODEL`` — model id sent to the API and stored on the reply
  note. Blank falls back to :data:`DEFAULT_MODEL`.

The key is sent only as an unredirected ``x-api-key`` header, so a redirect
does not carry it. It is never written into a response, an error body, or a
log line. Exception text is scrubbed before it is returned or logged.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from wizardos.core.grimoire import (
    AUTHOR_AGENT,
    AUTHOR_HUMAN,
    Grimoire,
    GrimoireError,
    Note,
    ValidationError,
    api_error,
)

API_PREFIX = "/api/seance"
MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-4-5"
MAX_TOKENS = 4096
TIMEOUT_SECONDS = 60
KEY_FILE = Path("wos") / "config" / "anthropic.key"
_MAX_KEY_BYTES = 4096
_MAX_ERROR_CHARS = 500
_REDACTED = "[redacted]"

CATEGORY = "seance"
KIND_PROMPT = "prompt"
KIND_REPLY = "reply"

AI_OFF_MESSAGE = (
    "Seance is off (WOS_AI=off). "
    "Copy the prompt and context into an AI chat yourself and save the reply as a note.\n"
)
MISSING_KEY_MESSAGE = (
    "No Anthropic API key is configured. "
    "Set ANTHROPIC_API_KEY or put the key in ~/wos/config/anthropic.key."
)

SYSTEM_PROMPT = (
    "You are Seance, the WizardOS assistant. "
    "The user message contains grimoire context notes and a prompt. "
    "Answer the prompt, using the notes when they matter. "
    "Reply with the answer itself."
)

# (HTTP method, path template, handler name)
ROUTES = (("POST", API_PREFIX, "post"),)

LOG = logging.getLogger(__name__)

_SECRETS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "seance_secrets",
    default=(),
)


class SeanceError(Exception):
    """A seance failure with an HTTP status and a public ``error`` code.

    ``message`` must already be safe to show: no API key.
    """

    def __init__(self, message: str, *, http_status: int, code: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class _RedactingFilter(logging.Filter):
    """Drop the in-flight API key from any log record emitted on this context."""

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = tuple(secret for secret in _SECRETS.get() if secret)
        if not secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        scrubbed = _scrub(message, secrets)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        if record.exc_info:
            text = "".join(traceback.format_exception(*record.exc_info))
            cleaned = _scrub(text, secrets)
            if cleaned != text:
                record.exc_text = cleaned
                record.exc_info = None
        elif isinstance(record.exc_text, str) and record.exc_text:
            record.exc_text = _scrub(record.exc_text, secrets)
        return True


def _install_redactor() -> None:
    redactor = _RedactingFilter()
    LOG.addFilter(redactor)
    # A library logger with no handler would hit lastResort and print to stderr.
    LOG.addHandler(logging.NullHandler())
    root = logging.getLogger()
    if not any(isinstance(item, _RedactingFilter) for item in root.filters):
        root.addFilter(redactor)


_install_redactor()


def register(router: Any) -> None:
    """Mount ``POST /api/seance`` on ``router``.

    The only router method used is ``add(method, pattern, handler)``.
    """

    handlers = {"post": _handle_post}
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def _handle_post(
    request: Any,
) -> dict[str, Any] | tuple[int, dict[str, Any] | str]:
    if _ai_off():
        return 503, AI_OFF_MESSAGE
    # Held before any error text is built, so a note id equal to the key
    # can be scrubbed from a 404 as well as from an upstream failure.
    # A missing key is reported only after the context notes have loaded,
    # so an unknown id is still 404.
    try:
        secret = _load_api_key()
    except SeanceError as exc:
        secret = ""
        key_error: SeanceError | None = exc
    else:
        key_error = None
    token = _SECRETS.set((secret,))
    try:
        data = _json_object(request)
        prompt = _require_prompt(data)
        note_ids = _require_note_ids(data)
        store = _store(request)
        notes = _load_notes(store, note_ids)
        if key_error is not None:
            raise key_error
        model = _model_name()
        reply = _scrub(_complete(secret, model, prompt, notes), (secret,))
        recorded = _scrub(model, (secret,))
        return _scrub_data(_save(store, prompt, reply, recorded, note_ids), (secret,))
    except GrimoireError as exc:
        status, payload = api_error(exc)
        payload["message"] = _public_text(str(payload.get("message", "")), (secret,))
        return status, _scrub_data(payload, (secret,))
    except SeanceError as exc:
        message = _public_text(str(exc), (secret,))
        LOG.error("seance: %s", message)
        return exc.http_status, _scrub_data(
            _error_body(exc.code, message, exc.http_status),
            (secret,),
        )
    except Exception as exc:
        if _is_server_http_error(exc):
            raise
        message = _public_text(str(exc), (secret,))
        LOG.error("seance: %s", message)
        body = _error_body("internal_error", message or "Seance failed", 500)
        return 500, _scrub_data(body, (secret,))
    finally:
        _SECRETS.reset(token)


def _ai_off() -> bool:
    return os.environ.get("WOS_AI", "").strip().casefold() == "off"


def _model_name() -> str:
    raw = os.environ.get("ANTHROPIC_MODEL", "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return DEFAULT_MODEL


def _key_path() -> Path:
    return Path.home() / KEY_FILE


def _load_api_key() -> str:
    """Return the env key, otherwise the key file. Raise when neither is set."""

    env = os.environ.get("ANTHROPIC_API_KEY")
    if isinstance(env, str) and env.strip():
        return env.strip()
    return _load_key_file(_key_path())


def _load_key_file(path: Path) -> str:
    if path.is_dir():
        raise SeanceError(
            "Anthropic API key path is a directory, not a file.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        info = path.stat()
    except FileNotFoundError:
        raise SeanceError(
            MISSING_KEY_MESSAGE,
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise SeanceError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    if info.st_size > _MAX_KEY_BYTES:
        raise SeanceError(
            "Anthropic API key file is too large.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise SeanceError(
            "Anthropic API key file is not UTF-8 text.",
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise SeanceError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    key = text.strip()
    if not key:
        raise SeanceError(
            MISSING_KEY_MESSAGE,
            http_status=503,
            code="missing_api_key",
        )
    return key


def _load_notes(store: Grimoire, note_ids: Sequence[str]) -> list[Note]:
    return [store.get(note_id) for note_id in note_ids]


def _complete(api_key: str, model: str, prompt: str, notes: Sequence[Note]) -> str:
    """POST one Messages request and return the reply text."""

    payload = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [
            {"role": "user", "content": _user_content(prompt, notes)},
        ],
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        MESSAGES_URL,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
        },
    )
    # Unredirected so a 3xx response cannot forward the key to another host.
    req.add_unredirected_header("x-api-key", api_key)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = _upstream_detail(exc)
        with contextlib.suppress(Exception):
            exc.close()
        detail = _scrub(detail, (api_key,))
        raise SeanceError(
            _upstream_http_message(exc.code, detail),
            http_status=502,
            code="UpstreamError",
        ) from None
    except urllib.error.URLError as exc:
        reason = _scrub(str(exc.reason), (api_key,))
        raise SeanceError(
            _clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="UpstreamError",
        ) from None
    except TimeoutError:
        raise SeanceError(
            "Anthropic API request timed out.",
            http_status=502,
            code="UpstreamError",
        ) from None
    except OSError as exc:
        reason = _scrub(str(exc), (api_key,))
        raise SeanceError(
            _clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="UpstreamError",
        ) from None
    return _parse_reply(raw)


def _user_content(prompt: str, notes: Sequence[Note]) -> str:
    parts: list[str] = []
    if notes:
        parts.append("Context notes:")
        for note in notes:
            parts.append(
                "\n".join(
                    (
                        f"--- note {note.id} ---",
                        f"author: {note.author}",
                        f"category: {note.category}",
                        f"kind: {note.kind}",
                        "",
                        note.body,
                    )
                )
            )
    parts.append("Prompt:\n" + prompt)
    return "\n\n".join(parts)


def _upstream_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read()
    except Exception:
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str):
                return message.strip()
        if isinstance(error, str):
            return error.strip()
    return text


def _upstream_http_message(code: object, detail: str) -> str:
    detail = _clip(detail)
    if detail:
        return f"Anthropic API returned HTTP {code}: {detail}"
    return f"Anthropic API returned HTTP {code}"


def _parse_reply(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SeanceError(
            "Anthropic API returned a response that is not UTF-8.",
            http_status=502,
            code="UpstreamError",
        ) from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        raise SeanceError(
            "Anthropic API returned invalid JSON.",
            http_status=502,
            code="UpstreamError",
        ) from None
    if not isinstance(payload, dict):
        raise SeanceError(
            "Anthropic API returned an unexpected payload.",
            http_status=502,
            code="UpstreamError",
        )
    parts = _text_blocks(payload.get("content"))
    if not parts:
        raise SeanceError(
            "Anthropic API returned no text.",
            http_status=502,
            code="UpstreamError",
        )
    return "".join(parts)


def _text_blocks(content: object) -> list[str]:
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    parts: list[str] = []
    for block in content:
        if (
            isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ):
            parts.append(block["text"])
    return parts


def _save(
    store: Grimoire,
    prompt: str,
    reply: str,
    model: str,
    context_ids: Sequence[str],
) -> dict[str, Any]:
    prompt_note = store.create(
        prompt,
        author=AUTHOR_HUMAN,
        category=CATEGORY,
        kind=KIND_PROMPT,
    )
    derived = [prompt_note.id, *context_ids]
    reply_note = store.create(
        reply,
        author=AUTHOR_AGENT,
        model=model,
        category=CATEGORY,
        kind=KIND_REPLY,
        derived_from=derived,
    )
    LOG.info("seance saved prompt %s reply %s", prompt_note.id, reply_note.id)
    return {
        "prompt_id": prompt_note.id,
        "reply_id": reply_note.id,
        "reply": reply,
        "model": model,
    }


def _store(request: Any) -> Grimoire:
    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None:
        return Grimoire()
    return Grimoire(data_dir)


def _json_object(request: Any) -> dict[str, Any]:
    try:
        data = request.json()
    except ValueError:
        raise ValidationError("Invalid JSON") from None
    if not isinstance(data, dict):
        raise ValidationError("JSON body must be an object")
    return data


def _require_prompt(payload: Mapping[str, Any]) -> str:
    if "prompt" not in payload:
        raise ValidationError("missing prompt")
    value = payload["prompt"]
    if not isinstance(value, str):
        raise ValidationError("prompt must be a string")
    return value


def _require_note_ids(payload: Mapping[str, Any]) -> list[str]:
    if "context_note_ids" not in payload:
        raise ValidationError("missing context_note_ids")
    value = payload["context_note_ids"]
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValidationError("context_note_ids must be a list of strings")
    seen: set[str] = set()
    note_ids: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValidationError(f"context_note_ids[{index}] must be a string")
        if item in seen:
            continue
        seen.add(item)
        note_ids.append(item)
    return note_ids


def _error_body(code: str, message: str, status: int) -> dict[str, Any]:
    return {"error": code, "message": message, "status": status}


def _is_server_http_error(exc: BaseException) -> bool:
    """True for ``wizardos.core.server.HTTPError``, which the server maps itself."""

    return (
        type(exc).__module__ == "wizardos.core.server"
        and type(exc).__name__ == "HTTPError"
    )


def _public_text(text: str, secrets: tuple[str, ...]) -> str:
    cleaned = _clip(_scrub(text, secrets)).strip()
    return cleaned or "Seance failed"


def _scrub_data(value: Any, secrets: tuple[str, ...]) -> Any:
    """Replace the key in every string of a JSON-shaped value."""

    if isinstance(value, str):
        return _scrub(value, secrets)
    if isinstance(value, list):
        return [_scrub_data(item, secrets) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_data(item, secrets) for key, item in value.items()}
    return value


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    if not text or not secrets:
        return text
    for secret in secrets:
        if not secret:
            continue
        text = text.replace(secret, _REDACTED)
        encoded = urllib.parse.quote(secret, safe="")
        if encoded and encoded != secret:
            text = text.replace(encoded, _REDACTED)
    return text


def _clip(text: str, limit: int = _MAX_ERROR_CHARS) -> str:
    flattened = " ".join(text.split())
    if len(flattened) <= limit:
        return flattened
    return flattened[: limit - 3] + "..."


__all__ = [
    "AI_OFF_MESSAGE",
    "API_PREFIX",
    "ANTHROPIC_VERSION",
    "CATEGORY",
    "DEFAULT_MODEL",
    "KEY_FILE",
    "KIND_PROMPT",
    "KIND_REPLY",
    "MESSAGES_URL",
    "MISSING_KEY_MESSAGE",
    "ROUTES",
    "SeanceError",
    "register",
]
