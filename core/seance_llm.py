"""Anthropic key handling shared by Seance agent actions.

The rules match :mod:`core.seance_plan`:

* The key is ``ANTHROPIC_API_KEY``, or the stripped contents of
  ``~/wos/config/anthropic.key`` when that variable is unset or blank.
* It is sent only as an unredirected ``x-api-key`` header.
* It is scrubbed from responses, error text, and log records.
* ``ANTHROPIC_MODEL`` defaults to :data:`DEFAULT_MODEL`.
* ``WOS_AI=off``, a missing key, or any API failure is the caller's cue
  to run deterministic logic. This module does not crash the caller:
  :func:`complete` raises :class:`AgentError`, and :func:`try_complete`
  returns ``None``.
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
from pathlib import Path
from typing import Any

MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-4-5"
MAX_TOKENS = 4096
AI_TIMEOUT_SECONDS = 60
KEY_FILE = Path("wos") / "config" / "anthropic.key"
_MAX_KEY_BYTES = 4096
_MAX_BODY_BYTES = 1_000_000
_MAX_ERROR_CHARS = 500
_REDACTED = "[redacted]"

LOG = logging.getLogger(__name__)

_SECRETS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "seance_agent_secrets",
    default=(),
)


class AgentError(Exception):
    """A Seance agent failure with an HTTP status and a public error code.

    ``message`` must already be safe to show. It must not contain an API key.
    """

    def __init__(self, message: str, *, http_status: int, code: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class _RedactingFilter(logging.Filter):
    """Drop the in-flight API key from any log record on this context."""

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = tuple(secret for secret in _SECRETS.get() if secret)
        if not secrets:
            return True
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        scrubbed = scrub(message, secrets)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        if record.exc_info:
            text = "".join(traceback.format_exception(*record.exc_info))
            cleaned = scrub(text, secrets)
            if cleaned != text:
                record.exc_text = cleaned
                record.exc_info = None
        elif isinstance(record.exc_text, str) and record.exc_text:
            record.exc_text = scrub(record.exc_text, secrets)
        return True


def _install_redactor() -> None:
    redactor = _RedactingFilter()
    LOG.addFilter(redactor)
    LOG.addHandler(logging.NullHandler())
    root = logging.getLogger()
    if not any(isinstance(item, _RedactingFilter) for item in root.filters):
        root.addFilter(redactor)


_install_redactor()


def bind_secret(secret: str) -> contextvars.Token[tuple[str, ...]]:
    """Remember ``secret`` for the current context so logs can be scrubbed."""

    return _SECRETS.set((secret,) if secret else ())


def reset_secret(token: contextvars.Token[tuple[str, ...]]) -> None:
    _SECRETS.reset(token)


def ai_off() -> bool:
    return os.environ.get("WOS_AI", "").strip().casefold() == "off"


def model_name() -> str:
    raw = os.environ.get("ANTHROPIC_MODEL", "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return DEFAULT_MODEL


def optional_key() -> str:
    """Return the configured key, or ``""`` when AI cannot be called."""

    env = os.environ.get("ANTHROPIC_API_KEY")
    if isinstance(env, str) and env.strip():
        return env.strip()
    try:
        return _load_key_file(Path.home() / KEY_FILE)
    except (OSError, UnicodeDecodeError, AgentError):
        return ""


def _load_key_file(path: Path) -> str:
    if path.is_dir():
        raise AgentError(
            "Anthropic API key path is a directory, not a file.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        info = path.stat()
    except FileNotFoundError:
        raise AgentError(
            "No Anthropic API key is configured.",
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise AgentError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    if info.st_size > _MAX_KEY_BYTES:
        raise AgentError(
            "Anthropic API key file is too large.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise AgentError(
            "Anthropic API key file is not UTF-8 text.",
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise AgentError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    key = text.strip()
    if not key:
        raise AgentError(
            "No Anthropic API key is configured.",
            http_status=503,
            code="missing_api_key",
        )
    return key


def complete(api_key: str, system: str, user_text: str) -> str:
    """POST one Messages request and return the reply text.

    The key travels only in the unredirected ``x-api-key`` header.
    """

    model = scrub(model_name(), (api_key,))
    payload = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [
            {
                "role": "user",
                "content": scrub(user_text, (api_key,)),
            }
        ],
    }
    encoded = json.dumps(scrub_data(payload, (api_key,)), ensure_ascii=False).encode("utf-8")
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
            raw = _read_limited(response)
    except urllib.error.HTTPError as exc:
        detail = public_text(_upstream_detail(exc), (api_key,))
        with contextlib.suppress(Exception):
            exc.close()
        raise AgentError(
            _upstream_http_message(exc.code, detail),
            http_status=502,
            code="ai_failed",
        ) from None
    except urllib.error.URLError as exc:
        reason = public_text(str(exc.reason), (api_key,))
        raise AgentError(
            clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="ai_failed",
        ) from None
    except TimeoutError:
        raise AgentError(
            "Anthropic API request timed out.",
            http_status=502,
            code="ai_failed",
        ) from None
    except AgentError:
        raise
    except OSError as exc:
        reason = public_text(str(exc), (api_key,))
        raise AgentError(
            clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="ai_failed",
        ) from None
    return scrub(_parse_reply(raw), (api_key,))


def try_complete(api_key: str, system: str, user_text: str) -> str | None:
    """Return reply text, or ``None`` when AI is off, unkeyed, or failing."""

    if ai_off() or not api_key:
        return None
    try:
        return complete(api_key, system, user_text)
    except Exception as exc:
        reason = public_text(str(exc), (api_key,))
        LOG.error("seance agent: AI call failed (%s)", reason)
        return None


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Pull the outermost JSON object out of a model reply."""

    raw = text.strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        raw = "\n".join(lines).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _read_limited(response: Any) -> bytes:
    raw = response.read(_MAX_BODY_BYTES + 1)
    if len(raw) > _MAX_BODY_BYTES:
        raise AgentError(
            "The response was too large.",
            http_status=502,
            code="ai_failed",
        )
    return raw


def _parse_reply(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise AgentError(
            "Anthropic API returned a response that is not UTF-8.",
            http_status=502,
            code="ai_failed",
        ) from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        raise AgentError(
            "Anthropic API returned invalid JSON.",
            http_status=502,
            code="ai_failed",
        ) from None
    if not isinstance(payload, dict):
        raise AgentError(
            "Anthropic API returned an unexpected payload.",
            http_status=502,
            code="ai_failed",
        )
    content = payload.get("content")
    parts: list[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
    if not parts:
        raise AgentError(
            "Anthropic API returned no text.",
            http_status=502,
            code="ai_failed",
        )
    return "".join(parts)


def _upstream_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(_MAX_BODY_BYTES)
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
        message = parsed.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
        error = parsed.get("error")
        if isinstance(error, dict):
            inner = error.get("message")
            if isinstance(inner, str):
                return inner.strip()
        if isinstance(error, str):
            return error.strip()
    return text


def _upstream_http_message(code: object, detail: str) -> str:
    detail = clip(detail)
    if detail:
        return f"Anthropic API returned HTTP {code}: {detail}"
    return f"Anthropic API returned HTTP {code}"


def scrub_data(value: Any, secrets: tuple[str, ...]) -> Any:
    """Replace the key in every string of a JSON-shaped value."""

    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, list):
        return [scrub_data(item, secrets) for item in value]
    if isinstance(value, dict):
        scrubbed: dict[Any, Any] = {}
        for key, item in value.items():
            cleaned = scrub(key, secrets) if isinstance(key, str) else key
            scrubbed[cleaned] = scrub_data(item, secrets)
        return scrubbed
    return value


def scrub(text: str, secrets: tuple[str, ...]) -> str:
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


def public_text(text: str, secrets: tuple[str, ...]) -> str:
    cleaned = clip(scrub(text, secrets)).strip()
    return cleaned or "Seance failed"


def clip(text: str, limit: int = _MAX_ERROR_CHARS) -> str:
    flattened = " ".join(text.split())
    if len(flattened) <= limit:
        return flattened
    return flattened[: limit - 3] + "..."


def error_body(code: str, message: str, status: int) -> dict[str, Any]:
    return {"error": code, "message": message, "status": status}


def fail(exc: AgentError, secret: str) -> tuple[int, dict[str, Any]]:
    message = public_text(str(exc), (secret,))
    if exc.http_status >= 500:
        LOG.error("seance agent: %s", message)
    return exc.http_status, scrub_data(error_body(exc.code, message, exc.http_status), (secret,))


def unexpected(exc: BaseException, secret: str) -> tuple[int, dict[str, Any]]:
    if type(exc).__module__ == "core.server" and type(exc).__name__ == "HTTPError":
        raise exc
    message = public_text(str(exc), (secret,))
    LOG.error("seance agent: %s", message)
    body = error_body("internal_error", message or "Seance failed", 500)
    return 500, scrub_data(body, (secret,))


__all__ = [
    "ANTHROPIC_VERSION",
    "DEFAULT_MODEL",
    "KEY_FILE",
    "MESSAGES_URL",
    "AgentError",
    "ai_off",
    "bind_secret",
    "clip",
    "complete",
    "error_body",
    "fail",
    "model_name",
    "optional_key",
    "parse_json_object",
    "public_text",
    "reset_secret",
    "scrub",
    "scrub_data",
    "try_complete",
    "unexpected",
]
