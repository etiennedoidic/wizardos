"""Author-first Grimoire HTTP API.

``register(router)`` mounts:

* ``GET /api/grimoire/tree`` — directories and notes in the author-first tree.
* ``GET /api/grimoire/notes/{id}`` — one note, including content and history.

The store is :class:`core.grimoire_store.GrimoireStore`. The thin client is
:mod:`core.grimoire_client`. This module does not listen on a port.
``WOS_AI=off`` changes nothing here.
"""

from __future__ import annotations

from typing import Any

from core.devdb import error_body, request_data_dir
from core.grimoire_store import GrimoireError, GrimoireStore

API_PREFIX = "/api/grimoire"
ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/grimoire/tree"),
    ("GET", "/api/grimoire/notes/{id}"),
)


def register(router: Any) -> None:
    """Mount the tree and note routes with ``router.add``."""

    handlers = {
        ("GET", "/api/grimoire/tree"): _handle_tree,
        ("GET", "/api/grimoire/notes/{id}"): _handle_note,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def open_store(request: Any) -> GrimoireStore:
    return GrimoireStore.open(request_data_dir(request))


def _handle_tree(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        return open_store(request).tree()
    except GrimoireError as exc:
        return error_body(exc)


def _handle_note(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        note_id = str((getattr(request, "params", None) or {}).get("id", ""))
        return open_store(request).get(note_id)
    except GrimoireError as exc:
        return error_body(exc)


__all__ = ["API_PREFIX", "ROUTES", "open_store", "register"]
