"""SQLite store for a WizardOS plan.

Categories, goals, tasks, purchases, and budgets. ``Store.open`` loads
``schema.sql`` from this directory. A plan may have any number of
categories. Each create, update, and delete appends an ``oplog`` row.

Purchase amounts are integer minor units (cents when the currency is USD).
A budget is a non-negative cap in the same units. ``month`` is ``YYYY-MM``
or ``None`` for a cap that is not tied to one calendar month.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

TASK_TYPES: tuple[str, ...] = (
    "planning",
    "work",
    "sprint",
    "recurring",
    "habit-reserved",
)
TASK_STATUSES: tuple[str, ...] = ("open", "doing", "done", "blocked", "dropped")
GOAL_STATUSES: tuple[str, ...] = ("open", "done", "paused", "dropped")

_CATEGORY_FIELDS = frozenset({"plan", "name", "description", "sort_order"})
_GOAL_FIELDS = frozenset({"category_id", "name", "description", "status", "target_date"})
_GOAL_NULLABLE = frozenset({"target_date"})
_TASK_FIELDS = frozenset(
    {
        "goal_id",
        "category_id",
        "parent_id",
        "type",
        "title",
        "notes",
        "status",
        "source_note",
        "source_anchor",
        "est_minutes",
        "est_source",
        "sprint_days",
        "recur",
        "start",
        "end",
    }
)
_TASK_NULLABLE = frozenset(
    {
        "goal_id",
        "category_id",
        "parent_id",
        "source_note",
        "source_anchor",
        "est_minutes",
        "est_source",
        "sprint_days",
        "recur",
        "start",
        "end",
    }
)
_PURCHASE_FIELDS = frozenset(
    {"category_id", "goal_id", "amount", "currency", "date", "description"}
)
_PURCHASE_NULLABLE = frozenset({"category_id", "goal_id"})

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Category:
    id: int
    plan: str
    name: str
    description: str
    sort_order: int
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Goal:
    id: int
    category_id: int
    name: str
    description: str
    status: str
    target_date: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    goal_id: int | None
    category_id: int | None
    parent_id: int | None
    type: str
    title: str
    notes: str
    status: str
    source_note: str | None
    source_anchor: str | None
    est_minutes: int | None
    est_source: str | None
    sprint_days: int | None
    recur: str | None
    start: str | None
    end: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Purchase:
    id: int
    category_id: int | None
    goal_id: int | None
    amount: int
    currency: str
    date: str
    description: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Budget:
    id: int
    category_id: int | None
    goal_id: int | None
    amount: int
    currency: str
    month: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class OpEntry:
    id: int
    timestamp: str
    op: str
    entity: str
    entity_id: int
    payload: str


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open SQLite with foreign keys on and rows as mappings."""
    if str(path) == ":memory:":
        conn = sqlite3.connect(":memory:")
    else:
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(dest)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def open_store(path: str | Path = ":memory:") -> Store:
    """Open a database and initialize it from schema.sql."""
    return Store.open(path)


class Store:
    """Data-access layer over a WizardOS plan database.

    ``conn`` is the underlying ``sqlite3.Connection``. Constraint failures
    raise ``sqlite3.IntegrityError``. Missing rows on update or delete raise
    ``KeyError``.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        if conn.row_factory is None:
            conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def open(cls, path: str | Path = ":memory:") -> Store:
        store = cls(connect(path))
        store.init_schema()
        return store

    def init_schema(self) -> None:
        """Create tables and indexes from schema.sql if they are missing.

        An oplog created before the budget entity is rebuilt. SQLite will
        not change that table's CHECK list in place.
        """
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._migrate_oplog_budget()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- categories ---------------------------------------------------------

    def create_category(
        self,
        name: str,
        *,
        plan: str = "",
        description: str = "",
        sort_order: int = 0,
    ) -> Category:
        with self.conn:
            return self._insert(
                "category",
                {
                    "plan": plan,
                    "name": name,
                    "description": description,
                    "sort_order": sort_order,
                },
                Category,
            )

    def get_category(self, category_id: int) -> Category | None:
        return self._get("category", category_id, Category)

    def list_categories(self, *, plan: str | None = None) -> list[Category]:
        filters = [("plan", plan)] if plan is not None else []
        return self._list("category", Category, filters, "plan, sort_order, id")

    def update_category(self, category_id: int, **fields: Any) -> Category:
        data = _changes("category", fields, _CATEGORY_FIELDS, frozenset())
        with self.conn:
            current = self._require_category(category_id)
            if not data:
                return current
            return self._update("category", category_id, data, Category)

    def delete_category(self, category_id: int) -> None:
        self._delete("category", category_id, Category)

    # -- goals --------------------------------------------------------------

    def create_goal(
        self,
        category_id: int,
        name: str,
        *,
        description: str = "",
        status: str = "open",
        target_date: str | None = None,
    ) -> Goal:
        with self.conn:
            self._require_category(category_id)
            return self._insert(
                "goal",
                {
                    "category_id": category_id,
                    "name": name,
                    "description": description,
                    "status": status,
                    "target_date": target_date,
                },
                Goal,
            )

    def get_goal(self, goal_id: int) -> Goal | None:
        return self._get("goal", goal_id, Goal)

    def list_goals(self, *, category_id: int | None = None) -> list[Goal]:
        filters = [("category_id", category_id)] if category_id is not None else []
        return self._list("goal", Goal, filters, "id")

    def update_goal(self, goal_id: int, **fields: Any) -> Goal:
        data = _changes("goal", fields, _GOAL_FIELDS, _GOAL_NULLABLE)
        with self.conn:
            current = self._require_goal(goal_id)
            if not data:
                return current
            moved = (
                "category_id" in data and data["category_id"] != current.category_id
            )
            if moved:
                self._require_category(data["category_id"])
            updated = self._update("goal", goal_id, data, Goal)
            if moved:
                self._retarget_goal_category(goal_id, data["category_id"])
            return updated

    def delete_goal(self, goal_id: int) -> None:
        self._delete("goal", goal_id, Goal)

    # -- tasks --------------------------------------------------------------

    def create_task(
        self,
        title: str,
        type: str,
        *,
        goal_id: int | None = None,
        category_id: int | None = None,
        parent_id: int | None = None,
        notes: str = "",
        status: str = "open",
        source_note: str | None = None,
        source_anchor: str | None = None,
        est_minutes: int | None = None,
        est_source: str | None = None,
        sprint_days: int | None = None,
        recur: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> Task:
        with self.conn:
            if parent_id is not None:
                self._assert_acyclic(None, parent_id)
                parent = self.get_task(parent_id)
                if parent is None:
                    raise KeyError(f"task {parent_id}")
                if goal_id is None:
                    goal_id = parent.goal_id
                if category_id is None:
                    category_id = parent.category_id
            goal_id, category_id = self._resolve_links(goal_id, category_id)
            return self._insert(
                "task",
                {
                    "goal_id": goal_id,
                    "category_id": category_id,
                    "parent_id": parent_id,
                    "type": type,
                    "title": title,
                    "notes": notes,
                    "status": status,
                    "source_note": source_note,
                    "source_anchor": source_anchor,
                    "est_minutes": est_minutes,
                    "est_source": est_source,
                    "sprint_days": sprint_days,
                    "recur": recur,
                    "start": start,
                    "end": end,
                },
                Task,
            )

    def get_task(self, task_id: int) -> Task | None:
        return self._get("task", task_id, Task)

    def list_tasks(
        self,
        *,
        goal_id: int | None = None,
        category_id: int | None = None,
        parent_id: int | None = None,
        type: str | None = None,
        status: str | None = None,
    ) -> list[Task]:
        filters: list[tuple[str, Any]] = []
        if goal_id is not None:
            filters.append(("goal_id", goal_id))
        if category_id is not None:
            filters.append(("category_id", category_id))
        if parent_id is not None:
            filters.append(("parent_id", parent_id))
        if type is not None:
            filters.append(("type", type))
        if status is not None:
            filters.append(("status", status))
        return self._list("task", Task, filters, "id")

    def list_children(self, parent_id: int) -> list[Task]:
        """Direct subtasks of ``parent_id``, oldest first."""
        return self.list_tasks(parent_id=parent_id)

    def update_task(self, task_id: int, **fields: Any) -> Task:
        data = _changes("task", fields, _TASK_FIELDS, _TASK_NULLABLE)
        with self.conn:
            current = self._require_task(task_id)
            if not data:
                return current
            if "parent_id" in data:
                self._assert_acyclic(task_id, data["parent_id"])
            if "goal_id" in data or "category_id" in data:
                new_goal = data["goal_id"] if "goal_id" in data else current.goal_id
                if "category_id" in data:
                    new_category = data["category_id"]
                elif new_goal is not None:
                    new_category = None
                else:
                    new_category = current.category_id
                new_goal, new_category = self._resolve_links(new_goal, new_category)
                data["goal_id"] = new_goal
                data["category_id"] = new_category
            return self._update("task", task_id, data, Task)

    def delete_task(self, task_id: int) -> None:
        """Delete a task and its subtasks. Each row gets an oplog entry."""
        if self.get_task(task_id) is None:
            raise KeyError(f"task {task_id}")
        with self.conn:
            self._delete_task_tree(task_id)

    # -- purchases ----------------------------------------------------------

    def create_purchase(
        self,
        amount: int,
        date: str,
        *,
        description: str = "",
        category_id: int | None = None,
        goal_id: int | None = None,
        currency: str = "USD",
    ) -> Purchase:
        with self.conn:
            goal_id, category_id = self._resolve_links(goal_id, category_id)
            return self._insert(
                "purchase",
                {
                    "category_id": category_id,
                    "goal_id": goal_id,
                    "amount": amount,
                    "currency": currency,
                    "date": date,
                    "description": description,
                },
                Purchase,
            )

    def get_purchase(self, purchase_id: int) -> Purchase | None:
        return self._get("purchase", purchase_id, Purchase)

    def list_purchases(
        self,
        *,
        category_id: int | None = None,
        goal_id: int | None = None,
        currency: str | None = None,
    ) -> list[Purchase]:
        filters: list[tuple[str, Any]] = []
        if category_id is not None:
            filters.append(("category_id", category_id))
        if goal_id is not None:
            filters.append(("goal_id", goal_id))
        if currency is not None:
            filters.append(("currency", currency))
        return self._list("purchase", Purchase, filters, '"date", id')

    def update_purchase(self, purchase_id: int, **fields: Any) -> Purchase:
        data = _changes("purchase", fields, _PURCHASE_FIELDS, _PURCHASE_NULLABLE)
        with self.conn:
            current = self._require_purchase(purchase_id)
            if not data:
                return current
            if "goal_id" in data or "category_id" in data:
                new_goal = data["goal_id"] if "goal_id" in data else current.goal_id
                if "category_id" in data:
                    new_category = data["category_id"]
                elif new_goal is not None:
                    new_category = None
                else:
                    new_category = current.category_id
                new_goal, new_category = self._resolve_links(new_goal, new_category)
                data["goal_id"] = new_goal
                data["category_id"] = new_category
            return self._update("purchase", purchase_id, data, Purchase)

    def delete_purchase(self, purchase_id: int) -> None:
        self._delete("purchase", purchase_id, Purchase)

    def purchase_total(
        self,
        *,
        category_id: int | None = None,
        goal_id: int | None = None,
        currency: str | None = None,
    ) -> int:
        """Sum purchase amounts.

        With no ``currency``, every matching row must share one currency.
        An empty match sums to 0.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if category_id is not None:
            clauses.append("category_id = ?")
            params.append(category_id)
        if goal_id is not None:
            clauses.append("goal_id = ?")
            params.append(goal_id)
        if currency is not None:
            clauses.append("currency = ?")
            params.append(currency)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = list(
            self.conn.execute(
                "SELECT currency, COALESCE(SUM(amount), 0) AS total "
                f"FROM purchase{where} GROUP BY currency",
                params,
            )
        )
        if not rows:
            return 0
        if currency is None and len(rows) > 1:
            raise ValueError("purchase total mixes currencies; pass currency")
        return int(rows[0]["total"])

    # -- budgets ------------------------------------------------------------

    def set_budget(
        self,
        amount: int,
        *,
        currency: str = "USD",
        category_id: int | None = None,
        goal_id: int | None = None,
        month: str | None = None,
    ) -> Budget:
        """Insert a cap, or replace the amount of the matching cap.

        A match is the same category, goal, currency, and month (``NULL``
        matches ``NULL``). Setting the same amount again does not write an
        oplog row.
        """

        amount = _budget_amount(amount)
        currency = _budget_currency(currency)
        month = _budget_month(month)
        with self.conn:
            goal_id, category_id = self._resolve_links(goal_id, category_id)
            row = self.conn.execute(
                "SELECT id FROM budget WHERE currency = ? AND category_id IS ? "
                "AND goal_id IS ? AND month IS ? ORDER BY id LIMIT 1",
                (currency, category_id, goal_id, month),
            ).fetchone()
            if row is None:
                return self._insert(
                    "budget",
                    {
                        "category_id": category_id,
                        "goal_id": goal_id,
                        "amount": amount,
                        "currency": currency,
                        "month": month,
                    },
                    Budget,
                )
            current = self._require_budget(int(row["id"]))
            if current.amount == amount:
                return current
            return self._update("budget", current.id, {"amount": amount}, Budget)

    def get_budget(self, budget_id: int) -> Budget | None:
        return self._get("budget", budget_id, Budget)

    def list_budgets(self) -> list[Budget]:
        return self._list("budget", Budget, [], "id")

    # -- oplog --------------------------------------------------------------

    def list_oplog(
        self,
        *,
        entity: str | None = None,
        entity_id: int | None = None,
    ) -> list[OpEntry]:
        """Operation log, oldest first."""
        clauses: list[str] = []
        params: list[Any] = []
        if entity is not None:
            clauses.append("entity = ?")
            params.append(entity)
        if entity_id is not None:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM oplog{where} ORDER BY id",
            params,
        )
        return [_from_row(OpEntry, row) for row in rows]

    # -- internals ----------------------------------------------------------

    def _insert(self, table: str, values: dict[str, Any], cls: type[T]) -> T:
        cols = list(values)
        sql = (
            f'INSERT INTO "{table}" ({", ".join(_quote(c) for c in cols)}) '
            f'VALUES ({", ".join("?" for _ in cols)}) RETURNING *'
        )
        row = self.conn.execute(sql, tuple(values[c] for c in cols)).fetchone()
        if row is None:
            raise RuntimeError(f"insert into {table} returned no row")
        created = _from_row(cls, row)
        self._oplog("create", table, int(row["id"]), created)
        return created

    def _update(
        self,
        table: str,
        row_id: int,
        values: dict[str, Any],
        cls: type[T],
    ) -> T:
        cols = list(values)
        assignments = ", ".join(f"{_quote(c)} = ?" for c in cols)
        params: list[Any] = [values[c] for c in cols]
        params.append(_now())
        params.append(row_id)
        row = self.conn.execute(
            f'UPDATE "{table}" SET {assignments}, updated_at = ? '
            f"WHERE id = ? RETURNING *",
            params,
        ).fetchone()
        if row is None:
            raise KeyError(f"{table} {row_id}")
        updated = _from_row(cls, row)
        self._oplog("update", table, row_id, updated)
        return updated

    def _delete(self, table: str, row_id: int, cls: type[T]) -> None:
        current = self._get(table, row_id, cls)
        if current is None:
            raise KeyError(f"{table} {row_id}")
        with self.conn:
            self.conn.execute(f'DELETE FROM "{table}" WHERE id = ?', (row_id,))
            self._oplog("delete", table, row_id, current)

    def _migrate_oplog_budget(self) -> None:
        """Rebuild oplog when its entity check predates ``budget``.

        The CREATE statement matches ``schema.sql``. Indexes are dropped
        first: renaming the table would keep the index names and
        ``CREATE INDEX IF NOT EXISTS`` would then skip the new table.
        """

        row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'oplog'"
        ).fetchone()
        if row is None or row[0] is None or "'budget'" in row[0]:
            return
        with self.conn:
            self.conn.execute("DROP INDEX IF EXISTS idx_oplog_entity")
            self.conn.execute("DROP INDEX IF EXISTS idx_oplog_timestamp")
            self.conn.execute("ALTER TABLE oplog RENAME TO _oplog_old")
            self.conn.execute(
                """
                CREATE TABLE oplog (
                    id INTEGER PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    op TEXT NOT NULL CHECK (op IN ('create', 'update', 'delete')),
                    entity TEXT NOT NULL CHECK (
                        entity IN ('category', 'goal', 'task', 'purchase', 'budget')
                    ),
                    entity_id INTEGER NOT NULL,
                    payload TEXT NOT NULL CHECK (json_valid(payload))
                ) STRICT
                """
            )
            self.conn.execute(
                "INSERT INTO oplog (id, timestamp, op, entity, entity_id, payload) "
                "SELECT id, timestamp, op, entity, entity_id, payload FROM _oplog_old"
            )
            self.conn.execute("DROP TABLE _oplog_old")
            self.conn.execute(
                "CREATE INDEX idx_oplog_entity ON oplog (entity, entity_id)"
            )
            self.conn.execute(
                "CREATE INDEX idx_oplog_timestamp ON oplog (timestamp)"
            )

    def _retarget_goal_category(self, goal_id: int, category_id: int) -> None:
        """Keep task, purchase, and budget rows on the goal's category."""
        task_ids = [
            int(row["id"])
            for row in self.conn.execute(
                "SELECT id FROM task WHERE goal_id = ? ORDER BY id",
                (goal_id,),
            )
        ]
        for task_id in task_ids:
            self._update("task", task_id, {"category_id": category_id}, Task)
        purchase_ids = [
            int(row["id"])
            for row in self.conn.execute(
                "SELECT id FROM purchase WHERE goal_id = ? ORDER BY id",
                (goal_id,),
            )
        ]
        for purchase_id in purchase_ids:
            self._update(
                "purchase",
                purchase_id,
                {"category_id": category_id},
                Purchase,
            )
        budget_ids = [
            int(row["id"])
            for row in self.conn.execute(
                "SELECT id FROM budget WHERE goal_id = ? ORDER BY id",
                (goal_id,),
            )
        ]
        for budget_id in budget_ids:
            self._update(
                "budget",
                budget_id,
                {"category_id": category_id},
                Budget,
            )

    def _delete_task_tree(self, task_id: int) -> None:
        child_ids = [
            int(row["id"])
            for row in self.conn.execute(
                "SELECT id FROM task WHERE parent_id = ? ORDER BY id",
                (task_id,),
            )
        ]
        for child_id in child_ids:
            self._delete_task_tree(child_id)
        current = self.get_task(task_id)
        if current is None:
            raise KeyError(f"task {task_id}")
        self.conn.execute("DELETE FROM task WHERE id = ?", (task_id,))
        self._oplog("delete", "task", task_id, current)

    def _get(self, table: str, row_id: int, cls: type[T]) -> T | None:
        row = self.conn.execute(
            f'SELECT * FROM "{table}" WHERE id = ?',
            (row_id,),
        ).fetchone()
        if row is None:
            return None
        return _from_row(cls, row)

    def _list(
        self,
        table: str,
        cls: type[T],
        filters: list[tuple[str, Any]],
        order: str,
    ) -> list[T]:
        params: list[Any] = []
        where = ""
        if filters:
            where = " WHERE " + " AND ".join(f"{_quote(col)} = ?" for col, _ in filters)
            params = [value for _, value in filters]
        rows = self.conn.execute(
            f'SELECT * FROM "{table}"{where} ORDER BY {order}',
            params,
        )
        return [_from_row(cls, row) for row in rows]

    def _oplog(self, op: str, entity: str, entity_id: int, row: Any) -> None:
        payload = json.dumps(
            asdict(row),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        self.conn.execute(
            "INSERT INTO oplog (timestamp, op, entity, entity_id, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            (_now(), op, entity, entity_id, payload),
        )

    def _require_category(self, category_id: int) -> Category:
        row = self.get_category(category_id)
        if row is None:
            raise KeyError(f"category {category_id}")
        return row

    def _require_goal(self, goal_id: int) -> Goal:
        row = self.get_goal(goal_id)
        if row is None:
            raise KeyError(f"goal {goal_id}")
        return row

    def _require_task(self, task_id: int) -> Task:
        row = self.get_task(task_id)
        if row is None:
            raise KeyError(f"task {task_id}")
        return row

    def _require_purchase(self, purchase_id: int) -> Purchase:
        row = self.get_purchase(purchase_id)
        if row is None:
            raise KeyError(f"purchase {purchase_id}")
        return row

    def _require_budget(self, budget_id: int) -> Budget:
        row = self.get_budget(budget_id)
        if row is None:
            raise KeyError(f"budget {budget_id}")
        return row

    def _resolve_links(
        self,
        goal_id: int | None,
        category_id: int | None,
    ) -> tuple[int | None, int | None]:
        """Fill category from the goal, and reject a mismatched pair."""
        if goal_id is not None:
            goal = self.get_goal(goal_id)
            if goal is None:
                raise KeyError(f"goal {goal_id}")
            if category_id is None:
                category_id = goal.category_id
            elif category_id != goal.category_id:
                raise ValueError("category_id does not match the goal's category")
        if category_id is not None and self.get_category(category_id) is None:
            raise KeyError(f"category {category_id}")
        return goal_id, category_id

    def _assert_acyclic(self, task_id: int | None, parent_id: int | None) -> None:
        if parent_id is None:
            return
        if task_id is not None and parent_id == task_id:
            raise ValueError("a task cannot be its own parent")
        seen: set[int] = set()
        if task_id is not None:
            seen.add(task_id)
        current: int | None = parent_id
        while current is not None:
            if current in seen:
                raise ValueError("task parent cycle")
            seen.add(current)
            row = self.conn.execute(
                "SELECT parent_id FROM task WHERE id = ?",
                (current,),
            ).fetchone()
            if row is None:
                raise KeyError(f"task {current}")
            current = row["parent_id"]


def _budget_amount(amount: int) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError("amount must be an integer number of minor units")
    if amount < 0:
        raise ValueError("budget amount must be >= 0")
    return amount


def _budget_currency(currency: str) -> str:
    if not isinstance(currency, str):
        raise ValueError("currency must be a non-empty string")
    currency = currency.strip()
    if not currency:
        raise ValueError("currency must be a non-empty string")
    return currency


def _budget_month(month: str | None) -> str | None:
    if month is None:
        return None
    if not isinstance(month, str) or re.fullmatch(r"\d{4}-\d{2}", month) is None:
        raise ValueError("month must be YYYY-MM")
    if not 1 <= int(month[5:]) <= 12:
        raise ValueError("month must be YYYY-MM")
    return month


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _quote(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"bad column name: {name}")
    return f'"{name}"'


def _from_row(cls: type[T], row: sqlite3.Row) -> T:
    data = {name: row[name] for name in cls.__dataclass_fields__}  # type: ignore[attr-defined]
    return cls(**data)


def _changes(
    entity: str,
    fields: dict[str, Any],
    allowed: frozenset[str],
    nullable: frozenset[str],
) -> dict[str, Any]:
    unknown = set(fields) - allowed
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ValueError(f"unknown {entity} fields: {names}")
    for key, value in fields.items():
        if value is None and key not in nullable:
            raise ValueError(f"{entity}.{key} cannot be null")
    return dict(fields)
