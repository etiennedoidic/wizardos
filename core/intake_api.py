"""Intake documents on the dev database.

``register(router)`` mounts:

* ``GET /api/intake/{id}`` — the stored intake. A session that has never
  been written is empty (not 404): ``answers`` is ``[]`` and
  ``progress.finished`` is false, and ``categories`` is ``[]``.
* ``PUT /api/intake/{id}`` — create or replace. The JSON body may include
  ``base_version``. The first save omits it. A stale ``base_version`` is
  HTTP 409 and does not write.

A category named Personal with a list named Chores is an ordinary
category and list. Rank is a positive integer (1 is first). Tasks may
carry steps (``kind`` ``wait``, ``wait_days``, ``plan_later``,
``depends_on``, ``wait_text``, ``goal_rank``, ``recur_rule``,
``cost_items``, ``refs``).

No model is called. ``WOS_AI=off`` changes nothing here. This module
does not listen on a port.
"""

from __future__ import annotations

from typing import Any

from core.devdb import (
    DevDBError,
    empty_intake,
    error_body,
    open_from_request,
    optional_version,
    request_json,
)

API_PREFIX = "/api/intake"

ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/intake/{id}"),
    ("PUT", "/api/intake/{id}"),
)


def register(router: Any) -> None:
    """Mount intake routes with ``router.add(method, pattern, handler)``."""

    handlers = {
        ("GET", "/api/intake/{id}"): _handle_get,
        ("PUT", "/api/intake/{id}"): _handle_put,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def _handle_get(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        intake_id = _intake_id(request)
        with open_from_request(request) as db:
            found = db.get_intake(intake_id)
        if found is None:
            return empty_intake(intake_id)
        return found
    except DevDBError as exc:
        return error_body(exc)


def _handle_put(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        intake_id = _intake_id(request)
        payload = request_json(request)
        base_version = optional_version(payload)
        with open_from_request(request) as db:
            return db.put_intake(intake_id, payload, base_version)
    except DevDBError as exc:
        return error_body(exc)


def _intake_id(request: Any) -> str:
    params = getattr(request, "params", None) or {}
    return str(params.get("id", ""))


__all__ = ["API_PREFIX", "ROUTES", "register"]
