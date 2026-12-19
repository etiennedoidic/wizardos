"""Thin HTTP client for the Scarab service.

The host URL is an argument or ``WOS_URL``. This module does not read the
Scarab store and does not import :mod:`core.scarab_store`.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

_PREFIX = "/api/scarab"


class ScarabClientError(Exception):
    """The host refused the call, or the host URL is missing."""

    def __init__(self, message: str, *, status: int | None = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


class ScarabClient:
    """Talk to the Scarab proposal, thread, and run routes."""

    def __init__(self, base_url: str) -> None:
        url = (base_url or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ScarabClientError("host URL must be http or https")
        self.base_url = url

    @classmethod
    def from_config(cls, environ: Mapping[str, str] | None = None) -> ScarabClient:
        env = os.environ if environ is None else environ
        url = str(env.get("WOS_URL", "")).strip()
        if not url:
            raise ScarabClientError("WOS_URL is not set")
        return cls(url)

    def proposals(self) -> Any:
        return self._request("GET", _PREFIX + "/proposals", None)

    def accept(self, proposal_id: str) -> Any:
        return self._request("POST", _PREFIX + "/proposals/" + quote(proposal_id, safe="") + "/accept", {})

    def dismiss(self, proposal_id: str) -> Any:
        return self._request("POST", _PREFIX + "/proposals/" + quote(proposal_id, safe="") + "/dismiss", {})

    def thread(self) -> Any:
        return self._request("GET", _PREFIX + "/thread", None)

    def post_thread(self, text: str) -> Any:
        return self._request("POST", _PREFIX + "/thread", {"text": text})

    def run(self) -> Any:
        return self._request("POST", _PREFIX + "/run", {})

    def _request(self, method: str, path: str, payload: Mapping[str, Any] | None) -> Any:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            raise ScarabClientError(f"HTTP {exc.code}", status=exc.code, payload=_decode(raw)) from None
        except urllib.error.URLError as exc:
            raise ScarabClientError(f"cannot reach host: {exc.reason}") from None
        return _decode(raw)


def _decode(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


__all__ = ["ScarabClient", "ScarabClientError"]
