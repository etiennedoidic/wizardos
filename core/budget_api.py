"""Savings, spending, and planned purchases for one budget id.

Amounts are integer minor units, the same unit ``core.ledger`` uses.
Markdown renders them as money in the row's currency (``12345`` USD is
``$123.45``). ``currency`` defaults to ``USD``. ``by_date``, ``id``, and
``task_ref`` are optional.
``POST /api/budget/{id}/import-costs`` copies task ``cost_items`` and,
when a task has none, dollar amounts in its notes. Importing again does
not add a row that is already there.

``GET /api/budget/{id}.md`` is the master Markdown document. A stale
``base_version`` on PUT is HTTP 409 and does not write.
"""

from __future__ import annotations

import json
from typing import Any

from core.devdb import (
    ConflictError,
    DevDBError,
    NotFoundError,
    atomic_write_json,
    error_body,
    open_from_request,
    request_json,
)
from core.ledger import find_dollar_amounts

API_PREFIX = "/api/budget"
ROUTES: tuple[tuple[str, str], ...] = (
    ("GET", "/api/budget/{id}"),
    ("PUT", "/api/budget/{id}"),
    ("POST", "/api/budget/{id}/import-costs"),
)


class _Markdown:
    def __init__(self, text: str) -> None:
        self.status = 200
        self.payload = text.encode("utf-8")
        self.headers: dict[str, str] = {}
        self.content_type = "text/markdown; charset=utf-8"


def register(router: Any) -> None:
    """Mount budget read, write, import, and Markdown routes."""

    handlers = {
        ("GET", "/api/budget/{id}"): _handle_get,
        ("PUT", "/api/budget/{id}"): _handle_put,
        ("POST", "/api/budget/{id}/import-costs"): _handle_import,
    }
    for method, pattern in ROUTES:
        router.add(method, pattern, handlers[(method, pattern)])


def render_markdown(budget: dict[str, Any], tasks: dict[int, str] | None = None) -> str:
    """Goals, monthly spending, planned purchases, and totals."""

    names = tasks or {}
    lines = [f"# Budget {budget['id']}", ""]
    lines.extend(_section("Savings goals", budget.get("savings_goals") or [], with_date=True))
    lines.extend(_section("Investment goals", budget.get("investment_goals") or [], with_date=True))
    lines.extend(_section("Monthly spending", budget.get("monthly_spending") or [], category=True))
    lines.append("## Planned purchases")
    lines.append("")
    purchases = budget.get("planned_purchases") or []
    if not purchases:
        lines.append("None.")
    for item in purchases:
        task_id = item.get("task_id")
        title = names.get(int(task_id), "") if task_id is not None else ""
        link = f" ({title})" if title else ""
        lines.append(f"- {item['title']} — {_money(int(item['amount']), item.get('currency'))}{link}")
    lines.append("")
    lines.append("## Totals")
    lines.append("")
    lines.append(f"- Savings goals: {_total_money(budget.get('savings_goals') or [])}")
    lines.append(f"- Investment goals: {_total_money(budget.get('investment_goals') or [])}")
    lines.append(f"- Monthly spending: {_total_money(budget.get('monthly_spending') or [])}")
    lines.append(f"- Planned purchases: {_total_money(purchases)}")
    lines.append("")
    return "\n".join(lines)


def _handle_get(request: Any) -> Any:
    try:
        budget_id, markdown = _budget_id(request)
        with open_from_request(request) as db:
            budget = _read(db, budget_id)
            if budget is None:
                raise NotFoundError("unknown budget")
            if markdown:
                return _Markdown(render_markdown(budget, _task_titles(db)))
        return budget
    except DevDBError as exc:
        return error_body(exc)


def _handle_put(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        budget_id, markdown = _budget_id(request)
        if markdown:
            raise NotFoundError("unknown budget")
        payload = request_json(request)
        with open_from_request(request) as db:
            current = _read(db, budget_id)
            base_version = payload.get("base_version") if isinstance(payload, dict) else None
            if current is None:
                if base_version is not None:
                    raise ConflictError(
                        f"base_version {base_version} does not match; budget is new",
                        base_version=base_version if isinstance(base_version, int) else None,
                        version=None,
                    )
                version = 1
            else:
                version = int(current["version"])
                if base_version != version:
                    raise ConflictError(
                        f"base_version {base_version} != current {version}",
                        base_version=base_version if isinstance(base_version, int) else None,
                        version=version,
                    )
                version = version + 1
            document = _compile(budget_id, payload, version)
            _write(db, document)
        return document
    except DevDBError as exc:
        return error_body(exc)


def _handle_import(request: Any) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        budget_id, markdown = _budget_id(request)
        if markdown:
            raise NotFoundError("unknown budget")
        payload = request_json(request)
        intake_id = payload.get("intake_id")
        if not isinstance(intake_id, str) or not intake_id.strip():
            raise DevDBError("intake_id is required")
        with open_from_request(request) as db:
            budget = _read(db, budget_id)
            if budget is None:
                raise NotFoundError("unknown budget")
            intake = db.get_intake(intake_id.strip())
            if intake is None:
                raise NotFoundError("intake not found")
            added = _import_costs(budget, intake)
            budget["version"] = int(budget["version"]) + 1
            _write(db, budget)
        return {"added": added, "budget": budget}
    except DevDBError as exc:
        return error_body(exc)


def _import_costs(budget: dict[str, Any], intake: dict[str, Any]) -> int:
    seen = {
        (item.get("task_id"), str(item.get("title") or "").casefold(), int(item["amount"]))
        for item in budget.get("planned_purchases") or []
    }
    added = 0
    for task in intake.get("tasks") or []:
        if not isinstance(task, dict) or task.get("id") is None:
            continue
        rows = _task_costs(task)
        for title, amount in rows:
            key = (int(task["id"]), title.casefold(), amount)
            if key in seen:
                continue
            seen.add(key)
            budget["planned_purchases"].append(
                {
                    "id": None,
                    "title": title,
                    "amount": amount,
                    "currency": "USD",
                    "task_id": int(task["id"]),
                    "task_ref": None,
                    "by": "human",
                }
            )
            added += 1
    return added


def _task_costs(task: dict[str, Any]) -> list[tuple[str, int]]:
    items = task.get("cost_items")
    if isinstance(items, list) and items:
        found = []
        for item in items:
            if not isinstance(item, dict) or type(item.get("amount")) is not int:
                continue
            label = item.get("label") or item.get("title") or task.get("title") or "cost"
            found.append((str(label), int(item["amount"])))
        return found
    texts = []
    for key in ("cost_text", "notes"):
        if isinstance(task.get(key), str) and task[key].strip():
            texts.append(task[key])
    found = []
    for text in texts:
        for item in find_dollar_amounts(text):
            found.append((str(item["label"]), int(item["amount"])))
    return found


def _compile(budget_id: str, payload: dict[str, Any], version: int) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise DevDBError("budget body must be an object")
    return {
        "id": budget_id,
        "version": version,
        "savings_goals": _goals(payload.get("savings_goals"), "savings_goals"),
        "investment_goals": _goals(payload.get("investment_goals"), "investment_goals"),
        "monthly_spending": _spending(payload.get("monthly_spending")),
        "planned_purchases": _purchases(payload.get("planned_purchases")),
    }


def _goals(value: object, label: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DevDBError(f"{label} must be a list")
    found = []
    for item in value:
        if not isinstance(item, dict):
            raise DevDBError(f"{label} item must be an object")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise DevDBError(f"{label} title is required")
        amount = _amount(item.get("amount"))
        by_date = _optional_date(item, f"{label} by_date")
        found.append(
            {
                "title": title.strip(),
                "amount": amount,
                "by_date": by_date,
                "by": _actor(item.get("by")),
                **_row_fields(item),
            }
        )
    return found


def _spending(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DevDBError("monthly_spending must be a list")
    found = []
    for item in value:
        if not isinstance(item, dict):
            raise DevDBError("monthly_spending item must be an object")
        category = item.get("category")
        if not isinstance(category, str) or not category.strip():
            raise DevDBError("monthly_spending category is required")
        found.append(
            {
                "category": category.strip(),
                "amount": _amount(item.get("amount")),
                "by": _actor(item.get("by")),
                **_row_fields(item),
            }
        )
    return found


def _purchases(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise DevDBError("planned_purchases must be a list")
    found = []
    for item in value:
        if not isinstance(item, dict):
            raise DevDBError("planned purchase must be an object")
        title = item.get("title")
        if not isinstance(title, str) or not title.strip():
            raise DevDBError("planned purchase title is required")
        task_id = item.get("task_id")
        if task_id is not None and (isinstance(task_id, bool) or not isinstance(task_id, int)):
            raise DevDBError("planned purchase task_id must be an integer")
        found.append(
            {
                "title": title.strip(),
                "amount": _amount(item.get("amount")),
                "task_id": task_id,
                "by": _actor(item.get("by")),
                **_row_fields(item),
            }
        )
    return found


def _optional_date(item: dict[str, Any], label: str) -> str | None:
    if "by_date" not in item or item.get("by_date") is None:
        return None
    by_date = item.get("by_date")
    if not isinstance(by_date, str) or len(by_date) != 10:
        raise DevDBError(f"{label} must be YYYY-MM-DD")
    return by_date


def _row_fields(item: dict[str, Any]) -> dict[str, Any]:
    row_id = item.get("id") if "id" in item else None
    if isinstance(row_id, bool) or (row_id is not None and not isinstance(row_id, (str, int))):
        raise DevDBError("id must be a string or integer")
    if isinstance(row_id, str):
        row_id = row_id.strip()
        if not row_id:
            raise DevDBError("id must be a string or integer")
    if "currency" not in item or item.get("currency") is None:
        currency = "USD"
    else:
        currency = item.get("currency")
        if not isinstance(currency, str) or not currency.strip():
            raise DevDBError("currency must be a string")
        currency = currency.strip()
    if "task_ref" not in item or item.get("task_ref") is None:
        task_ref = None
    else:
        task_ref = item.get("task_ref")
        if not isinstance(task_ref, str):
            raise DevDBError("task_ref must be a string")
    return {"id": row_id, "currency": currency, "task_ref": task_ref}


def _amount(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DevDBError("amount must be an integer number of minor units")
    return value


def _actor(value: object) -> str:
    if value in (None, "human"):
        return "human"
    if value in {"agent", "llm_written"}:
        return "llm_written"
    if value == "llm_formatted":
        return "llm_formatted"
    raise DevDBError("by must be human, llm_written, or llm_formatted")


def _budget_id(request: Any) -> tuple[str, bool]:
    raw = str((getattr(request, "params", None) or {}).get("id", ""))
    markdown = raw.endswith(".md")
    budget_id = raw[: -len(".md")] if markdown else raw
    if not budget_id or "/" in budget_id or "\\" in budget_id:
        raise NotFoundError("unknown budget")
    return budget_id, markdown


def _path(db: Any, budget_id: str):
    return db.data_dir / "budgets" / f"{budget_id}.json"


def _read(db: Any, budget_id: str) -> dict[str, Any] | None:
    path = _path(db, budget_id)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise DevDBError("budget file is not an object")
    return data


def _write(db: Any, document: dict[str, Any]) -> None:
    path = _path(db, document["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, document)


def _task_titles(db: Any) -> dict[int, str]:
    titles: dict[int, str] = {}
    folder = db.data_dir / "intakes"
    if not folder.is_dir():
        return titles
    for path in folder.glob("*.json"):
        intake = db.get_intake(path.stem)
        if not isinstance(intake, dict):
            continue
        for task in intake.get("tasks") or []:
            if isinstance(task, dict) and task.get("id") is not None:
                titles[int(task["id"])] = str(task.get("title") or "")
    return titles


def _section(title: str, rows: list[dict[str, Any]], *, with_date: bool = False, category: bool = False) -> list[str]:
    lines = [f"## {title}", ""]
    if not rows:
        lines.append("None.")
        lines.append("")
        return lines
    for item in rows:
        label = item.get("category") if category else item.get("title")
        money = _money(int(item["amount"]), item.get("currency"))
        if with_date and item.get("by_date"):
            lines.append(f"- {label} — {money} by {item['by_date']}")
        else:
            lines.append(f"- {label} — {money}")
    lines.append("")
    return lines


def _money(amount: int, currency: object) -> str:
    """Render minor units. ``12345`` USD is ``$123.45``."""

    code = "USD" if not isinstance(currency, str) or not currency.strip() else currency.strip()
    sign = "-" if amount < 0 else ""
    whole, frac = divmod(abs(int(amount)), 100)
    number = f"{whole}.{frac:02d}"
    symbols = {"USD": "$", "EUR": "€", "GBP": "£"}
    symbol = symbols.get(code.upper())
    if symbol is not None:
        return f"{sign}{symbol}{number}"
    return f"{sign}{number} {code}"


def _total_money(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return _money(0, "USD")
    buckets: dict[str, int] = {}
    for item in rows:
        code = item.get("currency") if isinstance(item.get("currency"), str) else "USD"
        buckets[code] = buckets.get(code, 0) + int(item.get("amount") or 0)
    return ", ".join(_money(amount, code) for code, amount in buckets.items())


__all__ = ["API_PREFIX", "ROUTES", "register", "render_markdown"]
