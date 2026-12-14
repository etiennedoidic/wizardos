"""Plan my year: the first Seance agent.

``register(router)`` mounts the planner. The server calls that when this
module is loaded (name ``core.seance_plan`` in ``WOS_PLUGINS`` until the
server lists it itself). This module does not import :mod:`http.server`
or ``core.server``. A handler returns a dict, or a ``(status, payload)``
pair.

What this Seance does
---------------------
It reads one stored intake, proposes estimates and a yearly plan, and on
accept asks the plan service to generate that plan.

* ``POST /api/seance/plan`` — body ``{"intake_id": "<id>"}``. Fetches
  ``GET /api/intake/<id>`` through :func:`_fetch_intake`, then drafts a
  plan. The response is the proposal the person reviews.
* ``POST /api/seance/plan/accept`` — body is the reviewed proposal
  (``intake_id``, ``estimates``, ``plan``, and optional ``model``).
  Forwards it with ``POST /api/plan/generate``.

Those two routes are owned by another piece of work and may be absent.
A missing route, a connection error, or a body that is not the shape
below is a JSON error (HTTP 502). It is not an uncaught exception.

Assumed ``GET /api/intake/{id}``
--------------------------------
JSON object. ``cost`` is an integer in minor units (cents for USD).
``minutes`` is an integer. Rank 1 is the highest priority. ``start`` is
``YYYY-MM-DD``; when it is missing or not a date, the plan starts on
:data:`DEFAULT_START` so the same intake always yields the same plan.
A ``year`` integer is used only when ``start`` is absent (1 January).

::

    {
      "id": "year-2026",
      "start": "2026-01-01",
      "categories": [
        {
          "name": "Health",
          "rank": 1,
          "goals": [
            {
              "name": "Run a 10k",
              "tasks": [
                {"title": "Long run", "minutes": 90, "cost": 4000}
              ]
            }
          ]
        }
      ]
    }

Also accepted, so a small naming difference does not drop data: category
or goal ``title`` instead of ``name``; task ``name`` instead of ``title``;
``hours`` (a number) when ``minutes`` is absent; ``cost_cents`` when
``cost`` is absent. Tasks listed on the category itself are kept with an
empty goal name. Invalid minutes or cost use 60 minutes and 0 cost.
A response with no ``categories`` list is HTTP 502, not a crash. The
session intake already on this branch (``answers`` / ``progress``) is
that case.

Assumed ``POST /api/plan/generate``
-----------------------------------
Request JSON:

::

    {
      "intake_id": "year-2026",
      "source": "seance",
      "model": "builtin",
      "estimates": [],
      "plan": {}
    }

``estimates`` and ``plan`` are the objects from the proposal, unchanged.
A 2xx JSON object is returned to the caller as ``generate``. Anything
else, including HTTP 404, is HTTP 502 with ``error`` ``plan_unavailable``.

Proposal JSON
-------------
``source`` is ``ai`` or ``builtin``. ``notice`` is empty when the model
wrote the plan. Otherwise it is :data:`AI_OFF_NOTICE` or
:data:`AI_FAILED_NOTICE`. ``model`` is the Anthropic model id, or
``builtin``.

::

    {
      "intake_id": "year-2026",
      "source": "builtin",
      "notice": "AI is off; this plan was made by the built-in planner",
      "model": "builtin",
      "estimates": [
        {
          "category": "Health",
          "rank": 1,
          "goal": "Run a 10k",
          "task": "Long run",
          "minutes": 90,
          "cost": 4000,
          "minutes_source": "intake",
          "cost_source": "intake"
        }
      ],
      "plan": {
        "start": "2026-01-01",
        "months": [],
        "quarters": [],
        "totals": {"minutes": 90, "cost": 4000}
      }
    }

Each month has ``index`` (1–12), ``quarter`` (1–4), ``label``
(``YYYY-MM``), ``minutes``, ``cost``, and ``items``. Quarters are the
plan's own groups of three months (months 1–3 are Q1), not the calendar
quarter. A higher-ranked category (lower rank number) receives more
months, earlier in the year. Month counts use the largest-remainder
method on weights ``max_rank - rank + 1``. Each task's minutes and cost
are spread across that category's months; the earliest months take the
remainder. The same intake always produces the same estimates and plan.

AI
--
The Anthropic Messages API is called with :mod:`urllib` when ``WOS_AI``
is not ``off`` and a key is configured. The key is ``ANTHROPIC_API_KEY``,
or the stripped contents of ``~/wos/config/anthropic.key`` when that
variable is unset or blank. The model is ``ANTHROPIC_MODEL``, or
:data:`DEFAULT_MODEL`. The key is sent only as an unredirected
``x-api-key`` header. It is never written into a response, an error
body, a log line, or the JSON sent upstream. With ``WOS_AI=off`` or no
key, the built-in planner runs and ``notice`` says so. If the API call
fails or the reply is not a usable plan, the built-in planner runs and
``notice`` says the call failed.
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
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any

API_PREFIX = "/api/seance/plan"
INTAKE_PATH = "/api/intake"
GENERATE_PATH = "/api/plan/generate"
MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-4-5"
DEFAULT_START = "2026-01-01"
DEFAULT_MINUTES = 60
YEAR_MONTHS = 12
MAX_TOKENS = 4096
AI_TIMEOUT_SECONDS = 60
API_TIMEOUT_SECONDS = 10
KEY_FILE = Path("wos") / "config" / "anthropic.key"
_MAX_KEY_BYTES = 4096
_MAX_BODY_BYTES = 1_000_000
_MAX_ERROR_CHARS = 500
_REDACTED = "[redacted]"

AI_OFF_NOTICE = "AI is off; this plan was made by the built-in planner"
AI_FAILED_NOTICE = "The AI call failed; this plan was made by the built-in planner"

SYSTEM_PROMPT = (
    "You are Seance, planning one year from a WizardOS intake. "
    "Reply with one JSON object and no other text. "
    "The object has estimates (a list) and plan (an object). "
    "Each estimate has category, rank, goal, task, minutes, and cost. "
    "minutes is an integer number of minutes. cost is an integer in minor units. "
    "plan has start (YYYY-MM-DD), months (a list of 12), quarters (a list of 4), "
    "and totals ({minutes, cost}). "
    "Each month has index (1-12), quarter (1-4), label (YYYY-MM), minutes, cost, "
    "and items (category, rank, goal, task, minutes, cost). "
    "Use the intake's ranks, goals, tasks, and cost and time guesses. "
    "Put more of a higher-ranked category earlier in the year."
)

# (HTTP method, path template, handler name)
ROUTES = (
    ("POST", API_PREFIX, "propose"),
    ("POST", API_PREFIX + "/accept", "accept"),
)

LOG = logging.getLogger(__name__)

_SECRETS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "seance_plan_secrets",
    default=(),
)


class PlanError(Exception):
    """A planner failure with an HTTP status and a public ``error`` code.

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
    LOG.addHandler(logging.NullHandler())
    root = logging.getLogger()
    if not any(isinstance(item, _RedactingFilter) for item in root.filters):
        root.addFilter(redactor)


_install_redactor()


def register(router: Any) -> None:
    """Mount the Plan my year routes on ``router``.

    The only router method used is ``add(method, pattern, handler)``.
    """

    handlers = {
        "propose": _handle_propose,
        "accept": _handle_accept,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def plan_intake(intake: Mapping[str, Any]) -> dict[str, Any]:
    """Return estimates and a yearly plan for ``intake``.

    Pure: the same mapping produces the same result. No clock and no I/O.
    """

    categories = intake.get("categories")
    if not isinstance(categories, list):
        raise PlanError(
            "Intake has no categories list.",
            http_status=502,
            code="intake_unavailable",
        )
    start = _plan_start(intake)
    rows = _estimate_rows(categories)
    months, quarters, totals = _schedule(start, rows)
    estimates = [{key: value for key, value in row.items() if key != "_index"} for row in rows]
    return {
        "estimates": estimates,
        "plan": {
            "start": start.isoformat(),
            "months": months,
            "quarters": quarters,
            "totals": totals,
        },
    }


def _handle_propose(
    request: Any,
) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    secret = _optional_key()
    token = _SECRETS.set((secret,))
    try:
        data = _json_object(request)
        intake_id = _require_id(data, secret)
        intake = _fetch_intake(intake_id, secret)
        proposal = _propose(intake_id, intake, secret)
        LOG.info("seance plan %s source %s", proposal["intake_id"], proposal["source"])
        return _scrub_data(proposal, (secret,))
    except PlanError as exc:
        return _fail(exc, secret)
    except Exception as exc:
        return _unexpected(exc, secret)
    finally:
        _SECRETS.reset(token)


def _handle_accept(
    request: Any,
) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    secret = _optional_key()
    token = _SECRETS.set((secret,))
    try:
        data = _json_object(request)
        intake_id = _require_id(data, secret)
        estimates = data.get("estimates")
        plan = data.get("plan")
        if not isinstance(estimates, list) or not isinstance(plan, dict):
            raise PlanError(
                "estimates must be a list and plan must be an object",
                http_status=400,
                code="bad_request",
            )
        model = data.get("model")
        if not isinstance(model, str) or not model.strip():
            recorded = "builtin"
        else:
            recorded = model.strip()
        body = {
            "intake_id": intake_id,
            "source": "seance",
            "model": _scrub(recorded, (secret,)),
            "estimates": estimates,
            "plan": plan,
        }
        generated = _post_generate(_scrub_data(body, (secret,)), secret)
        LOG.info("seance plan accepted %s", intake_id)
        return _scrub_data(
            {
                "intake_id": intake_id,
                "status": "accepted",
                "upstream": "POST " + GENERATE_PATH,
                "generate": generated,
            },
            (secret,),
        )
    except PlanError as exc:
        return _fail(exc, secret)
    except Exception as exc:
        return _unexpected(exc, secret)
    finally:
        _SECRETS.reset(token)


def _propose(intake_id: str, intake: Mapping[str, Any], secret: str) -> dict[str, Any]:
    if _ai_off() or not secret:
        return _package(intake_id, plan_intake(intake), "builtin", "builtin", AI_OFF_NOTICE)
    model = _scrub(_model_name(), (secret,))
    try:
        text = _complete(secret, model, intake)
    except Exception as exc:
        reason = _public_text(str(exc), (secret,))
        LOG.error("seance plan: AI call failed (%s); using built-in planner", reason)
        return _package(intake_id, plan_intake(intake), "builtin", "builtin", AI_FAILED_NOTICE)
    parsed = _parse_ai_plan(text)
    if parsed is None:
        LOG.error("seance plan: AI reply was not a usable plan; using built-in planner")
        return _package(intake_id, plan_intake(intake), "builtin", "builtin", AI_FAILED_NOTICE)
    return _package(intake_id, parsed, "ai", model, "")


def _package(
    intake_id: str,
    body: Mapping[str, Any],
    source: str,
    model: str,
    notice: str,
) -> dict[str, Any]:
    return {
        "intake_id": intake_id,
        "source": source,
        "notice": notice,
        "model": model,
        "estimates": body["estimates"],
        "plan": body["plan"],
    }


def _estimate_rows(categories: list[Any]) -> list[dict[str, Any]]:
    prepared: list[tuple[int, Mapping[str, Any], int | None]] = []
    explicit: list[int] = []
    for index, category in enumerate(categories):
        if not isinstance(category, Mapping):
            continue
        rank = _rank(category.get("rank"))
        if rank is not None:
            explicit.append(rank)
        prepared.append((index, category, rank))
    fallback = max(explicit) + 1 if explicit else 1
    rows: list[dict[str, Any]] = []
    for index, category, rank in prepared:
        use_rank = rank if rank is not None else fallback
        name = _label(category.get("name"), "") or _label(category.get("title"), "Untitled")
        tasks = _category_tasks(category)
        for goal_name, task in tasks:
            minutes, minutes_source = _minutes(task)
            cost, cost_source = _cost(task)
            rows.append(
                {
                    "category": name,
                    "rank": use_rank,
                    "goal": goal_name,
                    "task": _label(task.get("title"), "") or _label(task.get("name"), "Untitled"),
                    "minutes": minutes,
                    "cost": cost,
                    "minutes_source": minutes_source,
                    "cost_source": cost_source,
                    "_index": index,
                }
            )
    rows.sort(key=lambda row: (row["rank"], row["_index"]))
    return rows


def _category_tasks(category: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    found: list[tuple[str, Mapping[str, Any]]] = []
    goals = category.get("goals")
    if isinstance(goals, list):
        for goal in goals:
            if not isinstance(goal, Mapping):
                continue
            goal_name = _label(goal.get("name"), "") or _label(goal.get("title"), "Untitled")
            tasks = goal.get("tasks")
            if not isinstance(tasks, list):
                continue
            for task in tasks:
                if isinstance(task, Mapping):
                    found.append((goal_name, task))
    direct = category.get("tasks")
    if isinstance(direct, list):
        for task in direct:
            if isinstance(task, Mapping):
                found.append(("", task))
    return found


def _schedule(
    start: date,
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    months = [_empty_month(start, offset) for offset in range(YEAR_MONTHS)]
    groups = _groups(rows)
    if groups:
        max_rank = max(group["rank"] for group in groups)
        weights = [max_rank - group["rank"] + 1 for group in groups]
        counts = _allocate_months(weights, YEAR_MONTHS)
        cursor = 0
        for group, count in zip(groups, counts):
            if count <= 0:
                slots = [YEAR_MONTHS - 1]
            else:
                slots = list(range(cursor, cursor + count))
                cursor += count
            for row in group["rows"]:
                minute_shares = _spread(row["minutes"], len(slots))
                cost_shares = _spread(row["cost"], len(slots))
                for slot, minutes, cost in zip(slots, minute_shares, cost_shares):
                    if minutes == 0 and cost == 0:
                        continue
                    months[slot]["items"].append(
                        {
                            "category": row["category"],
                            "rank": row["rank"],
                            "goal": row["goal"],
                            "task": row["task"],
                            "minutes": minutes,
                            "cost": cost,
                        }
                    )
                    months[slot]["minutes"] += minutes
                    months[slot]["cost"] += cost
    quarters: list[dict[str, Any]] = []
    for quarter in range(1, 5):
        selected = [month for month in months if month["quarter"] == quarter]
        names: list[str] = []
        seen: set[str] = set()
        for month in selected:
            for item in month["items"]:
                category = item["category"]
                if category not in seen:
                    seen.add(category)
                    names.append(category)
        quarters.append(
            {
                "quarter": quarter,
                "label": f"Q{quarter}",
                "minutes": sum(month["minutes"] for month in selected),
                "cost": sum(month["cost"] for month in selected),
                "categories": names,
            }
        )
    totals = {
        "minutes": sum(month["minutes"] for month in months),
        "cost": sum(month["cost"] for month in months),
    }
    return months, quarters, totals


def _groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    index_by_key: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["_index"], row["category"])
        group = index_by_key.get(key)
        if group is None:
            group = {
                "category": row["category"],
                "rank": row["rank"],
                "rows": [],
            }
            index_by_key[key] = group
            groups.append(group)
        group["rows"].append(row)
    return groups


def _empty_month(start: date, offset: int) -> dict[str, Any]:
    year, month = _shift_month(start, offset)
    return {
        "index": offset + 1,
        "quarter": offset // 3 + 1,
        "label": f"{year:04d}-{month:02d}",
        "minutes": 0,
        "cost": 0,
        "items": [],
    }


def _allocate_months(weights: list[int], total: int) -> list[int]:
    """Split ``total`` months across ``weights`` by largest remainder."""

    if not weights:
        return []
    safe = [weight if weight > 0 else 1 for weight in weights]
    weight_sum = sum(safe)
    raw = [total * weight for weight in safe]
    base = [value // weight_sum for value in raw]
    left = total - sum(base)
    order = sorted(
        range(len(safe)),
        key=lambda index: (-(raw[index] % weight_sum), index),
    )
    for index in order:
        if left <= 0:
            break
        base[index] += 1
        left -= 1
    return base


def _spread(total: int, count: int) -> list[int]:
    """Split ``total`` into ``count`` whole parts. Earlier parts get the remainder."""

    if count <= 0:
        return []
    base, extra = divmod(total, count)
    return [base + (1 if index < extra else 0) for index in range(count)]


def _plan_start(intake: Mapping[str, Any]) -> date:
    raw = intake.get("start")
    if isinstance(raw, str):
        parsed = _parse_date(raw)
        if parsed is not None:
            return parsed
    year = intake.get("year")
    if type(year) is int and 1 <= year <= 9999:
        return date(year, 1, 1)
    return date.fromisoformat(DEFAULT_START)


def _parse_date(value: str) -> date | None:
    if len(value) < 10:
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _shift_month(start: date, offset: int) -> tuple[int, int]:
    index = start.month - 1 + offset
    return start.year + index // 12, index % 12 + 1


def _rank(value: object) -> int | None:
    if type(value) is int and value >= 1:
        return value
    return None


def _minutes(task: Mapping[str, Any]) -> tuple[int, str]:
    if "minutes" in task:
        value = _nonneg_int(task.get("minutes"))
        if value is None:
            return DEFAULT_MINUTES, "default"
        return value, "intake"
    hours = task.get("hours")
    if type(hours) in (int, float) and type(hours) is not bool:
        return max(0, int(round(float(hours) * 60))), "intake"
    return DEFAULT_MINUTES, "default"


def _cost(task: Mapping[str, Any]) -> tuple[int, str]:
    if "cost" in task:
        value = _nonneg_int(task.get("cost"))
        if value is None:
            return 0, "default"
        return value, "intake"
    if "cost_cents" in task:
        value = _nonneg_int(task.get("cost_cents"))
        if value is None:
            return 0, "default"
        return value, "intake"
    return 0, "default"


def _nonneg_int(value: object) -> int | None:
    if type(value) is not int or value < 0:
        return None
    return value


def _label(value: object, fallback: str) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return fallback


def _fetch_intake(intake_id: str, secret: str) -> dict[str, Any]:
    url = _api_base() + INTAKE_PATH + "/" + urllib.parse.quote(intake_id, safe="")
    try:
        payload = _request_json(
            "GET",
            url,
            None,
            secret,
            missing=(
                f"Could not load intake {intake_id} from GET {INTAKE_PATH}/{intake_id}. "
                "The intake route may not be available yet."
            ),
            not_found=f"Intake {intake_id} was not found (GET {INTAKE_PATH}/{intake_id}).",
            code="intake_unavailable",
        )
    except PlanError:
        raise
    except Exception as exc:
        reason = _public_text(str(exc), (secret,))
        raise PlanError(
            f"Could not load intake {intake_id} from GET {INTAKE_PATH}/{intake_id}. "
            f"The intake route may not be available yet. {reason}",
            http_status=502,
            code="intake_unavailable",
        ) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("categories"), list):
        raise PlanError(
            f"Intake {intake_id} has no categories list. "
            "Expected an object with categories, each with rank, goals, and tasks.",
            http_status=502,
            code="intake_unavailable",
        )
    return _scrub_data(payload, (secret,))


def _post_generate(body: Mapping[str, Any], secret: str) -> dict[str, Any]:
    url = _api_base() + GENERATE_PATH
    payload = _request_json(
        "POST",
        url,
        body,
        secret,
        missing=(
            f"Could not reach POST {GENERATE_PATH}. "
            "The plan route may not be available yet."
        ),
        not_found=f"POST {GENERATE_PATH} is not available yet.",
        code="plan_unavailable",
    )
    if not isinstance(payload, dict):
        raise PlanError(
            f"POST {GENERATE_PATH} did not return a JSON object.",
            http_status=502,
            code="plan_unavailable",
        )
    return payload


def _request_json(
    method: str,
    url: str,
    payload: Mapping[str, Any] | None,
    secret: str,
    *,
    missing: str,
    not_found: str,
    code: str,
) -> Any:
    data = None
    headers = {"accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["content-type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as response:
            raw = _read_limited(response, code)
    except urllib.error.HTTPError as exc:
        status = exc.code
        detail = _upstream_detail(exc)
        with contextlib.suppress(Exception):
            exc.close()
        detail = _public_text(detail, (secret,))
        if status == 404:
            message = not_found
        elif detail:
            message = f"{missing} HTTP {status}: {detail}"
        else:
            message = f"{missing} HTTP {status}."
        raise PlanError(_clip(message), http_status=502, code=code) from None
    except urllib.error.URLError as exc:
        reason = _public_text(str(exc.reason), (secret,))
        message = missing if not reason else f"{missing} {reason}"
        raise PlanError(_clip(message), http_status=502, code=code) from None
    except TimeoutError:
        raise PlanError(_clip(missing + " The request timed out."), http_status=502, code=code) from None
    except PlanError:
        raise
    except OSError as exc:
        reason = _public_text(str(exc), (secret,))
        raise PlanError(_clip(f"{missing} {reason}"), http_status=502, code=code) from None
    return _decode_json(raw, missing, code)


def _read_limited(response: Any, code: str) -> bytes:
    raw = response.read(_MAX_BODY_BYTES + 1)
    if len(raw) > _MAX_BODY_BYTES:
        raise PlanError(
            "The response was too large.",
            http_status=502,
            code=code,
        )
    return raw


def _decode_json(raw: bytes, missing: str, code: str) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PlanError(
            _clip(missing + " The response was not UTF-8."),
            http_status=502,
            code=code,
        ) from None
    try:
        return json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        raise PlanError(
            _clip(missing + " The response was not JSON."),
            http_status=502,
            code=code,
        ) from None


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


def _ai_off() -> bool:
    return os.environ.get("WOS_AI", "").strip().casefold() == "off"


def _model_name() -> str:
    raw = os.environ.get("ANTHROPIC_MODEL", "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return DEFAULT_MODEL


def _optional_key() -> str:
    """Return the configured key, or ``""`` when AI cannot be called."""

    env = os.environ.get("ANTHROPIC_API_KEY")
    if isinstance(env, str) and env.strip():
        return env.strip()
    try:
        return _load_key_file(Path.home() / KEY_FILE)
    except (OSError, UnicodeDecodeError, PlanError):
        return ""


def _load_key_file(path: Path) -> str:
    if path.is_dir():
        raise PlanError(
            "Anthropic API key path is a directory, not a file.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        info = path.stat()
    except FileNotFoundError:
        raise PlanError(
            "No Anthropic API key is configured.",
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise PlanError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    if info.st_size > _MAX_KEY_BYTES:
        raise PlanError(
            "Anthropic API key file is too large.",
            http_status=503,
            code="missing_api_key",
        )
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise PlanError(
            "Anthropic API key file is not UTF-8 text.",
            http_status=503,
            code="missing_api_key",
        ) from None
    except OSError:
        raise PlanError(
            "Could not read the Anthropic API key file.",
            http_status=503,
            code="missing_api_key",
        ) from None
    key = text.strip()
    if not key:
        raise PlanError(
            "No Anthropic API key is configured.",
            http_status=503,
            code="missing_api_key",
        )
    return key


def _complete(api_key: str, model: str, intake: Mapping[str, Any]) -> str:
    payload = {
        "model": model,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [
            {
                "role": "user",
                "content": json.dumps(intake, ensure_ascii=False, sort_keys=True),
            }
        ],
    }
    encoded = json.dumps(_scrub_data(payload, (api_key,)), ensure_ascii=False).encode("utf-8")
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
            raw = _read_limited(response, "ai_failed")
    except urllib.error.HTTPError as exc:
        detail = _public_text(_upstream_detail(exc), (api_key,))
        with contextlib.suppress(Exception):
            exc.close()
        raise PlanError(
            _upstream_http_message(exc.code, detail),
            http_status=502,
            code="ai_failed",
        ) from None
    except urllib.error.URLError as exc:
        reason = _public_text(str(exc.reason), (api_key,))
        raise PlanError(
            _clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="ai_failed",
        ) from None
    except TimeoutError:
        raise PlanError(
            "Anthropic API request timed out.",
            http_status=502,
            code="ai_failed",
        ) from None
    except PlanError:
        raise
    except OSError as exc:
        reason = _public_text(str(exc), (api_key,))
        raise PlanError(
            _clip(f"Anthropic API request failed: {reason}"),
            http_status=502,
            code="ai_failed",
        ) from None
    return _scrub(_parse_reply(raw), (api_key,))


def _upstream_http_message(code: object, detail: str) -> str:
    detail = _clip(detail)
    if detail:
        return f"Anthropic API returned HTTP {code}: {detail}"
    return f"Anthropic API returned HTTP {code}"


def _parse_reply(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PlanError(
            "Anthropic API returned a response that is not UTF-8.",
            http_status=502,
            code="ai_failed",
        ) from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        raise PlanError(
            "Anthropic API returned invalid JSON.",
            http_status=502,
            code="ai_failed",
        ) from None
    if not isinstance(payload, dict):
        raise PlanError(
            "Anthropic API returned an unexpected payload.",
            http_status=502,
            code="ai_failed",
        )
    parts = _text_blocks(payload.get("content"))
    if not parts:
        raise PlanError(
            "Anthropic API returned no text.",
            http_status=502,
            code="ai_failed",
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


def _parse_ai_plan(text: str) -> dict[str, Any] | None:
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
    estimates = payload.get("estimates")
    plan = payload.get("plan")
    if not isinstance(estimates, list) or not isinstance(plan, dict):
        return None
    months = plan.get("months")
    if not isinstance(months, list):
        return None
    return {"estimates": estimates, "plan": plan}


def _api_base() -> str:
    raw = os.environ.get("WOS_API_BASE", "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().rstrip("/")
    port = os.environ.get("WOS_PORT", "")
    if not isinstance(port, str) or not port.strip().isdigit():
        number = 8733
    else:
        number = int(port.strip())
    if number < 1 or number > 65535:
        number = 8733
    return f"http://127.0.0.1:{number}"


def _json_object(request: Any) -> dict[str, Any]:
    try:
        data = request.json()
    except ValueError:
        raise PlanError("Invalid JSON", http_status=400, code="bad_request") from None
    if not isinstance(data, dict):
        raise PlanError("JSON body must be an object", http_status=400, code="bad_request")
    return data


def _require_id(payload: Mapping[str, Any], secret: str) -> str:
    if "intake_id" not in payload:
        raise PlanError("missing intake_id", http_status=400, code="bad_request")
    value = payload["intake_id"]
    if not isinstance(value, str) or not _intake_id_ok(value):
        raise PlanError(
            "intake_id must be 1-60 characters of letters, digits, '.', '_', or '-'"
            " and start with a letter or digit",
            http_status=400,
            code="bad_request",
        )
    encoded = urllib.parse.quote(value, safe="")
    if secret and (value == secret or encoded == secret):
        raise PlanError("invalid intake id", http_status=400, code="bad_request")
    return value


def _intake_id_ok(value: str) -> bool:
    if not value or len(value) > 60:
        return False
    first = value[0]
    if not (first.isascii() and first.isalnum()):
        return False
    for char in value[1:]:
        if not (char.isascii() and (char.isalnum() or char in "._-")):
            return False
    return True


def _fail(exc: PlanError, secret: str) -> tuple[int, dict[str, Any]]:
    message = _public_text(str(exc), (secret,))
    if exc.http_status >= 500:
        LOG.error("seance plan: %s", message)
    return exc.http_status, _scrub_data(
        _error_body(exc.code, message, exc.http_status),
        (secret,),
    )


def _unexpected(exc: BaseException, secret: str) -> tuple[int, dict[str, Any]]:
    if _is_server_http_error(exc):
        raise exc
    message = _public_text(str(exc), (secret,))
    LOG.error("seance plan: %s", message)
    body = _error_body("internal_error", message or "Plan failed", 500)
    return 500, _scrub_data(body, (secret,))


def _error_body(code: str, message: str, status: int) -> dict[str, Any]:
    return {"error": code, "message": message, "status": status}


def _is_server_http_error(exc: BaseException) -> bool:
    """True for ``core.server.HTTPError``, which the server maps itself."""

    return type(exc).__module__ == "core.server" and type(exc).__name__ == "HTTPError"


def _public_text(text: str, secrets: tuple[str, ...]) -> str:
    cleaned = _clip(_scrub(text, secrets)).strip()
    return cleaned or "Plan failed"


def _scrub_data(value: Any, secrets: tuple[str, ...]) -> Any:
    """Replace the key in every string of a JSON-shaped value."""

    if isinstance(value, str):
        return _scrub(value, secrets)
    if isinstance(value, list):
        return [_scrub_data(item, secrets) for item in value]
    if isinstance(value, dict):
        scrubbed: dict[Any, Any] = {}
        for key, item in value.items():
            cleaned = _scrub(key, secrets) if isinstance(key, str) else key
            scrubbed[cleaned] = _scrub_data(item, secrets)
        return scrubbed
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
    "AI_FAILED_NOTICE",
    "AI_OFF_NOTICE",
    "ANTHROPIC_VERSION",
    "API_PREFIX",
    "DEFAULT_MODEL",
    "DEFAULT_START",
    "GENERATE_PATH",
    "INTAKE_PATH",
    "KEY_FILE",
    "MESSAGES_URL",
    "ROUTES",
    "PlanError",
    "plan_intake",
    "register",
]
