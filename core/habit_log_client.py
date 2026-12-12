"""Thin HTTP client for the habit-log service.

The host URL is an argument or ``WOS_URL``. This module does not read the
habit-log store, does not import the detector, and does not keep a copy of
the log. Callers send an inbox note ``{id, text, created}`` and read the
JSON the service returns.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

_PREFIX = "/api/habit-log"


class HabitLogClientError(Exception):
    """The host refused the call, or the host URL is missing."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class HabitLogClient:
    """Talk to ``POST/GET /api/habit-log`` on one configured host."""

    def __init__(self, base_url: str) -> None:
        url = (base_url or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise HabitLogClientError("host URL must be http or https")
        self.base_url = url

    @classmethod
    def from_config(cls, environ: Mapping[str, str] | None = None) -> HabitLogClient:
        """Build a client from ``WOS_URL`` in ``environ`` (default: ``os.environ``)."""

        env = os.environ if environ is None else environ
        url = str(env.get("WOS_URL", "")).strip()
        if not url:
            raise HabitLogClientError("WOS_URL is not set")
        return cls(url)

    def detect(self, note: Mapping[str, Any]) -> Any:
        """POST an inbox note. Return the habit-log note or ``{"detected": false}``."""

        return self._request("POST", _PREFIX, dict(note))

    def list_notes(self) -> Any:
        """GET the stored habit-log notes."""

        return self._request("GET", _PREFIX, None)

    def get(self, note_id: str) -> Any:
        """GET one habit-log note by its store id."""

        if not note_id or "/" in note_id or "\\" in note_id or note_id in (".", ".."):
            raise HabitLogClientError("invalid id")
        return self._request("GET", _PREFIX + "/" + note_id, None)

    def _request(self, method: str, path: str, payload: Mapping[str, Any] | None) -> Any:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            raise HabitLogClientError(
                f"HTTP {exc.code}",
                status=exc.code,
                payload=_decode(raw),
            ) from None
        except urllib.error.URLError as exc:
            raise HabitLogClientError(f"cannot reach host: {exc.reason}") from None
        return _decode(raw)


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


__all__ = ["HabitLogClient", "HabitLogClientError"]
