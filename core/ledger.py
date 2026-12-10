"""Budget ledger over the purchase table.

Python 3.12 standard library only. Amounts are integer minor units (cents
when the currency is USD). A purchase may be negative (a refund). A budget
is a non-negative cap.

The purchase rows already live in :class:`core.tasks.Store`. A budget did
not, so ``schema.sql`` adds a ``budget`` table (``user_version`` 2) and
allows the oplog entity ``budget``. ``Store.init_schema`` rebuilds an older
oplog, because SQLite cannot change that CHECK in place.

Scope
-----
A purchase belongs to a plan when its category, or its goal's category,
has that ``category.plan`` value.

* A budget with a goal counts purchases with that ``goal_id``.
* A budget with a category and no goal counts purchases with that
  ``category_id`` (every goal in the category, and category-only rows).
* A budget with neither counts every purchase in its currency. Those caps
  are omitted when a report is filtered by plan.

``month`` is ``YYYY-MM`` or ``None``. A month cap counts purchases in that
calendar month. A ``None`` month counts every date. ``set_budget`` replaces
the amount of the cap with the same category, goal, currency, and month
(``NULL`` matches ``NULL``). A repeated amount does not write oplog.

Writes go through the store, which appends oplog. Reads are selects.

HTTP
----
:func:`register` mounts JSON routes with ``router.add(method, pattern,
handler)``. It does not import ``wizardos.core.server``. The handler reads
``request.params``, ``request.query`` (values are lists), ``request.json()``,
and ``request.config.store``. A dict or list is status 200. Failures return
``(status, {"error", "message"})``.

* ``GET /api/ledger/purchases`` — :func:`list_entries`
* ``POST /api/ledger/purchases`` — :func:`record_purchase`
* ``GET /api/ledger/totals`` — :func:`totals`
* ``GET /api/ledger/budgets`` — :func:`list_budgets`
* ``POST /api/ledger/budgets`` — :func:`set_budget`
* ``GET /api/ledger/report`` — :func:`budget_vs_spent`

Purchase filters: ``plan``, ``category_id``, ``goal_id``, ``start``,
``end``, ``currency``, ``month``. Budget filters: ``plan``,
``category_id``, ``goal_id``, ``currency``, ``month`` (the stored month,
not "null-month caps during this month"). ``start`` and ``end`` are
inclusive ``YYYY-MM-DD``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from core.tasks import Budget, Purchase, Store

API_PREFIX = "/api/ledger"

ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", "/api/ledger/purchases", "list_purchases"),
    ("POST", "/api/ledger/purchases", "record_purchase"),
    ("GET", "/api/ledger/totals", "totals"),
    ("GET", "/api/ledger/budgets", "list_budgets"),
    ("POST", "/api/ledger/budgets", "set_budget"),
    ("GET", "/api/ledger/report", "report"),
)


class LedgerError(ValueError):
    """The ledger request is invalid. HTTP 400."""

    status = 400
    error = "bad_request"


class NotConfigured(LedgerError):
    """``request.config.store`` is missing. HTTP 500."""

    status = 500
    error = "not_configured"

    def __init__(self) -> None:
        super().__init__("plan store is not configured")


def record_purchase(
    store: Store,
    amount: int,
    date: str,
    *,
    description: str = "",
    category_id: int | None = None,
    goal_id: int | None = None,
    currency: str = "USD",
) -> Purchase:
    """Insert a purchase. The store appends an oplog ``create`` row."""

    if isinstance(amount, bool) or not isinstance(amount, int):
        raise LedgerError("amount must be an integer number of minor units")
    date = _date(date)
    currency = _currency(currency)
    if not isinstance(description, str):
        raise LedgerError("description must be a string")
    try:
        return store.create_purchase(
            amount,
            date,
            description=description,
            category_id=category_id,
            goal_id=goal_id,
            currency=currency,
        )
    except KeyError:
        raise
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise LedgerError(str(exc)) from exc


def list_entries(
    store: Store,
    *,
    plan: str | None = None,
    category_id: int | None = None,
    goal_id: int | None = None,
    start: str | None = None,
    end: str | None = None,
    currency: str | None = None,
    month: str | None = None,
) -> list[Purchase]:
    """Purchases matching every filter that is set. Oldest date, then id."""

    clauses, params = _purchase_clauses(
        plan=plan,
        category_id=category_id,
        goal_id=goal_id,
        start=start,
        end=end,
        currency=currency,
        month=month,
    )
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = store.conn.execute(
        f"SELECT * FROM purchase{where} ORDER BY date, id",
        params,
    )
    return [_row(Purchase, row) for row in rows]


def totals(
    store: Store,
    *,
    plan: str | None = None,
    category_id: int | None = None,
    goal_id: int | None = None,
    start: str | None = None,
    end: str | None = None,
    currency: str | None = None,
    month: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Sums per currency, category, goal, and month. Currencies stay apart.

    A missing category or goal is its own bucket (``category_id`` or
    ``goal_id`` is ``None``) so the buckets add up to ``by_currency``.
    """

    entries = list_entries(
        store,
        plan=plan,
        category_id=category_id,
        goal_id=goal_id,
        start=start,
        end=end,
        currency=currency,
        month=month,
    )
    by_currency: dict[str, int] = {}
    by_category: dict[tuple[int | None, str], int] = {}
    by_goal: dict[tuple[int | None, str], int] = {}
    by_month: dict[tuple[str, str], int] = {}
    for row in entries:
        by_currency[row.currency] = by_currency.get(row.currency, 0) + row.amount
        category_key = (row.category_id, row.currency)
        by_category[category_key] = by_category.get(category_key, 0) + row.amount
        goal_key = (row.goal_id, row.currency)
        by_goal[goal_key] = by_goal.get(goal_key, 0) + row.amount
        month_key = (row.date[:7], row.currency)
        by_month[month_key] = by_month.get(month_key, 0) + row.amount
    return {
        "by_currency": [
            {"currency": key, "amount": by_currency[key]}
            for key in sorted(by_currency)
        ],
        "by_category": [
            {"category_id": key[0], "currency": key[1], "amount": by_category[key]}
            for key in sorted(by_category, key=_id_currency_key)
        ],
        "by_goal": [
            {"goal_id": key[0], "currency": key[1], "amount": by_goal[key]}
            for key in sorted(by_goal, key=_id_currency_key)
        ],
        "by_month": [
            {"month": key[0], "currency": key[1], "amount": by_month[key]}
            for key in sorted(by_month)
        ],
    }


def set_budget(
    store: Store,
    amount: int,
    *,
    currency: str = "USD",
    category_id: int | None = None,
    goal_id: int | None = None,
    month: str | None = None,
) -> Budget:
    """Insert a cap or replace its amount. The store oplogs the write."""

    try:
        return store.set_budget(
            amount,
            currency=currency,
            category_id=category_id,
            goal_id=goal_id,
            month=month,
        )
    except KeyError:
        raise
    except ValueError as exc:
        raise LedgerError(str(exc)) from exc


def list_budgets(
    store: Store,
    *,
    plan: str | None = None,
    category_id: int | None = None,
    goal_id: int | None = None,
    currency: str | None = None,
    month: str | None = None,
) -> list[Budget]:
    """Budgets matching every filter that is set, lowest id first."""

    clauses, params = _budget_clauses(
        plan=plan,
        category_id=category_id,
        goal_id=goal_id,
        currency=currency,
        month=month,
    )
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = store.conn.execute(
        f"SELECT * FROM budget{where} ORDER BY id",
        params,
    )
    return [_row(Budget, row) for row in rows]


def budget_vs_spent(
    store: Store,
    *,
    plan: str | None = None,
    category_id: int | None = None,
    goal_id: int | None = None,
    currency: str | None = None,
    month: str | None = None,
) -> list[dict[str, Any]]:
    """Each matching budget with ``spent`` and ``remaining`` (cap minus spent)."""

    report = []
    for budget in list_budgets(
        store,
        plan=plan,
        category_id=category_id,
        goal_id=goal_id,
        currency=currency,
        month=month,
    ):
        spent = _spent(store, budget)
        report.append(
            {
                "budget": budget_dict(budget),
                "spent": spent,
                "remaining": budget.amount - spent,
            }
        )
    return report


def purchase_dict(row: Purchase) -> dict[str, Any]:
    return {
        "id": row.id,
        "category_id": row.category_id,
        "goal_id": row.goal_id,
        "amount": row.amount,
        "currency": row.currency,
        "date": row.date,
        "description": row.description,
    }


def budget_dict(row: Budget) -> dict[str, Any]:
    return {
        "id": row.id,
        "category_id": row.category_id,
        "goal_id": row.goal_id,
        "amount": row.amount,
        "currency": row.currency,
        "month": row.month,
    }


def register(router: Any) -> None:
    """Mount the ledger API under ``/api/ledger``.

    The only router method used is ``add(method, pattern, handler)``, once
    per entry in :data:`ROUTES`.
    """

    handlers = {
        "list_purchases": _handle_list_purchases,
        "record_purchase": _handle_record_purchase,
        "totals": _handle_totals,
        "list_budgets": _handle_list_budgets,
        "set_budget": _handle_set_budget,
        "report": _handle_report,
    }
    for method, pattern, name in ROUTES:
        router.add(method, pattern, handlers[name])


def _handle_list_purchases(request: Any) -> Any:
    try:
        store = _store(request)
        filters = _purchase_filters(request)
        return [purchase_dict(row) for row in list_entries(store, **filters)]
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _handle_record_purchase(request: Any) -> Any:
    try:
        store = _store(request)
        data = _json_object(request)
        return purchase_dict(
            record_purchase(
                store,
                _required_amount(data),
                _required_str(data, "date"),
                description=data.get("description", ""),
                category_id=_body_int(data, "category_id"),
                goal_id=_body_int(data, "goal_id"),
                currency=data.get("currency", "USD"),
            )
        )
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _handle_totals(request: Any) -> Any:
    try:
        store = _store(request)
        return totals(store, **_purchase_filters(request))
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _handle_list_budgets(request: Any) -> Any:
    try:
        store = _store(request)
        return [budget_dict(row) for row in list_budgets(store, **_budget_filters(request))]
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _handle_set_budget(request: Any) -> Any:
    try:
        store = _store(request)
        data = _json_object(request)
        month = data.get("month", None)
        return budget_dict(
            set_budget(
                store,
                _required_amount(data),
                currency=data.get("currency", "USD"),
                category_id=_body_int(data, "category_id"),
                goal_id=_body_int(data, "goal_id"),
                month=month,
            )
        )
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _handle_report(request: Any) -> Any:
    try:
        store = _store(request)
        return budget_vs_spent(store, **_budget_filters(request))
    except LedgerError as exc:
        return _error(exc)
    except KeyError as exc:
        return _missing(exc)


def _purchase_filters(request: Any) -> dict[str, Any]:
    return {
        "plan": _query_first(request, "plan"),
        "category_id": _query_int(request, "category_id"),
        "goal_id": _query_int(request, "goal_id"),
        "start": _query_first(request, "start"),
        "end": _query_first(request, "end"),
        "currency": _query_first(request, "currency"),
        "month": _query_first(request, "month"),
    }


def _budget_filters(request: Any) -> dict[str, Any]:
    return {
        "plan": _query_first(request, "plan"),
        "category_id": _query_int(request, "category_id"),
        "goal_id": _query_int(request, "goal_id"),
        "currency": _query_first(request, "currency"),
        "month": _query_first(request, "month"),
    }


def _store(request: Any) -> Store:
    config = getattr(request, "config", None)
    store = getattr(config, "store", None) if config is not None else None
    if not isinstance(store, Store):
        raise NotConfigured()
    return store


def _json_object(request: Any) -> dict[str, Any]:
    try:
        data = request.json()
    except Exception as exc:
        raise LedgerError(str(exc) or "Expected a JSON body") from exc
    if not isinstance(data, dict):
        raise LedgerError("JSON body must be an object")
    return data


def _required_amount(data: Mapping[str, Any]) -> int:
    if "amount" not in data:
        raise LedgerError("missing amount")
    return data["amount"]


def _required_str(data: Mapping[str, Any], field: str) -> str:
    if field not in data:
        raise LedgerError(f"missing {field}")
    value = data[field]
    if not isinstance(value, str):
        raise LedgerError(f"{field} must be a string")
    return value


def _body_int(data: Mapping[str, Any], field: str) -> int | None:
    if field not in data or data[field] is None:
        return None
    value = data[field]
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerError(f"{field} must be an integer")
    return value


def _query_first(request: Any, name: str) -> str | None:
    query = getattr(request, "query", None) or {}
    values = query.get(name)
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, Sequence) or isinstance(values, (bytes, bytearray)):
        return None
    if len(values) == 0 or values[0] == "":
        return None
    return str(values[0])


def _query_int(request: Any, name: str) -> int | None:
    raw = _query_first(request, name)
    if raw is None:
        return None
    digits = raw[1:] if raw.startswith("-") else raw
    if not digits.isdigit():
        raise LedgerError(f"{name} must be an integer")
    return int(raw)


def _error(exc: LedgerError) -> tuple[int, dict[str, str]]:
    return exc.status, {"error": exc.error, "message": str(exc)}


def _missing(exc: KeyError) -> tuple[int, dict[str, str]]:
    return 404, {"error": "not_found", "message": str(exc).strip("'")}


def _purchase_clauses(
    *,
    plan: str | None,
    category_id: int | None,
    goal_id: int | None,
    start: str | None,
    end: str | None,
    currency: str | None,
    month: str | None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    _plan_clause(clauses, params, plan, "purchase")
    if category_id is not None:
        _id(category_id, "category_id")
        clauses.append("category_id = ?")
        params.append(category_id)
    if goal_id is not None:
        _id(goal_id, "goal_id")
        clauses.append("goal_id = ?")
        params.append(goal_id)
    if start is not None:
        clauses.append("date >= ?")
        params.append(_date(start))
    if end is not None:
        clauses.append("date <= ?")
        params.append(_date(end))
    if currency is not None:
        clauses.append("currency = ?")
        params.append(_currency(currency))
    if month is not None:
        start_day, next_day = _month_bounds(_month(month))
        clauses.append("date >= ? AND date < ?")
        params.extend((start_day, next_day))
    return clauses, params


def _budget_clauses(
    *,
    plan: str | None,
    category_id: int | None,
    goal_id: int | None,
    currency: str | None,
    month: str | None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    _plan_clause(clauses, params, plan, "budget")
    if category_id is not None:
        _id(category_id, "category_id")
        clauses.append("category_id = ?")
        params.append(category_id)
    if goal_id is not None:
        _id(goal_id, "goal_id")
        clauses.append("goal_id = ?")
        params.append(goal_id)
    if currency is not None:
        clauses.append("currency = ?")
        params.append(_currency(currency))
    if month is not None:
        clauses.append("month = ?")
        params.append(_month(month))
    return clauses, params


def _plan_clause(clauses: list[str], params: list[Any], plan: str | None, table: str) -> None:
    if plan is None:
        return
    if not isinstance(plan, str):
        raise LedgerError("plan must be a string")
    clauses.append(
        f"""(
            {table}.category_id IN (SELECT id FROM category WHERE plan = ?)
            OR {table}.goal_id IN (
                SELECT goal.id FROM goal
                JOIN category ON category.id = goal.category_id
                WHERE category.plan = ?
            )
        )"""
    )
    params.extend((plan, plan))


def _spent(store: Store, budget: Budget) -> int:
    clauses = ["currency = ?"]
    params: list[Any] = [budget.currency]
    if budget.goal_id is not None:
        clauses.append("goal_id = ?")
        params.append(budget.goal_id)
    elif budget.category_id is not None:
        clauses.append("category_id = ?")
        params.append(budget.category_id)
    if budget.month is not None:
        start_day, next_day = _month_bounds(budget.month)
        clauses.append("date >= ? AND date < ?")
        params.extend((start_day, next_day))
    row = store.conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM purchase WHERE "
        + " AND ".join(clauses),
        params,
    ).fetchone()
    return int(row["total"])


def _date(value: str) -> str:
    if not isinstance(value, str):
        raise LedgerError("date must be YYYY-MM-DD")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise LedgerError("date must be YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise LedgerError("date must be YYYY-MM-DD")
    return value


def _month(value: str) -> str:
    if not isinstance(value, str):
        raise LedgerError("month must be YYYY-MM")
    try:
        parsed = datetime.strptime(value, "%Y-%m")
    except ValueError as exc:
        raise LedgerError("month must be YYYY-MM") from exc
    if parsed.strftime("%Y-%m") != value:
        raise LedgerError("month must be YYYY-MM")
    return value


def _month_bounds(month: str) -> tuple[str, str]:
    year, mon = int(month[:4]), int(month[5:])
    start = f"{year:04d}-{mon:02d}-01"
    if mon == 12:
        return start, f"{year + 1:04d}-01-01"
    return start, f"{year:04d}-{mon + 1:02d}-01"


def _currency(value: str) -> str:
    if not isinstance(value, str):
        raise LedgerError("currency must be a non-empty string")
    value = value.strip()
    if not value:
        raise LedgerError("currency must be a non-empty string")
    return value


def _id(value: int, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerError(f"{label} must be an integer")


def _id_currency_key(key: tuple[int | None, str]) -> tuple[int, int, str]:
    ident, currency = key
    if ident is None:
        return (1, 0, currency)
    return (0, ident, currency)


def _row(cls: type[Any], row: Any) -> Any:
    data = {name: row[name] for name in cls.__dataclass_fields__}
    return cls(**data)


__all__ = [
    "API_PREFIX",
    "ROUTES",
    "LedgerError",
    "NotConfigured",
    "budget_dict",
    "budget_vs_spent",
    "list_budgets",
    "list_entries",
    "purchase_dict",
    "record_purchase",
    "register",
    "set_budget",
    "totals",
]
