"""Thin HTTP client for the Grimoire service.

The host URL is an argument or ``WOS_URL``. This module does not read the
Grimoire store and does not import :mod:`core.grimoire_store`.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

_TREE = "/api/grimoire/tree"
_NOTE = "/api/grimoire/notes/"


class GrimoireClientError(Exception):
    """The host refused the call, or the host URL is missing."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class GrimoireClient:
    """Talk to ``GET /api/grimoire/tree`` and ``GET /api/grimoire/notes/{id}``."""

    def __init__(self, base_url: str) -> None:
        url = (base_url or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise GrimoireClientError("host URL must be http or https")
        self.base_url = url

    @classmethod
    def from_config(cls, environ: Mapping[str, str] | None = None) -> GrimoireClient:
        env = os.environ if environ is None else environ
        url = str(env.get("WOS_URL", "")).strip()
        if not url:
            raise GrimoireClientError("WOS_URL is not set")
        return cls(url)

    def tree(self) -> Any:
        return self._request("GET", _TREE)

    def get(self, note_id: str) -> Any:
        if not note_id or "/" in note_id or "\\" in note_id or note_id in (".", ".."):
            raise GrimoireClientError("invalid id")
        return self._request("GET", _NOTE + quote(note_id, safe=""))

    def _request(self, method: str, path: str) -> Any:
        request = urllib.request.Request(
            self.base_url + path,
            headers={"Accept": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            raise GrimoireClientError(f"HTTP {exc.code}", status=exc.code, payload=_decode(raw)) from None
        except urllib.error.URLError as exc:
            raise GrimoireClientError(f"cannot reach host: {exc.reason}") from None
        return _decode(raw)


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


__all__ = ["GrimoireClient", "GrimoireClientError"]
