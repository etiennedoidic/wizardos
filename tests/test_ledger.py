"""Synthetic budget ledger. No personal notes.

Route tests mount ``ledger.register`` on the same router as plan export.
``wizardos.core.server`` is not on this branch, so that router is
``_RouterStub`` from ``tests.test_plan_export`` (``ROUTER_NAME``).
"""

from __future__ import annotations

import json
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from core.ledger import (
    budget_vs_spent,
    list_entries,
    record_purchase,
    register,
    set_budget,
    totals,
)
from core.tasks import Store
from tests.test_plan_export import ROUTER_NAME, _RouterStub, _encode


def build_store() -> tuple[Store, object, object, object]:
    store = Store.open(":memory:")
    workshop = store.create_category("Workshop", plan="kit-2026")
    health = store.create_category("Health", plan="kit-2026")
    other = store.create_category("Other", plan="other-2026")
    ship = store.create_goal(workshop.id, "Ship the kit")
    record_purchase(store, 2500, "2026-01-02", description="Parts", goal_id=ship.id)
    record_purchase(store, -500, "2026-01-03", description="Rebate", goal_id=ship.id)
    record_purchase(store, 100, "2026-02-01", description="Tape", goal_id=ship.id)
    record_purchase(store, 800, "2026-01-04", description="Mat", category_id=health.id)
    record_purchase(
        store,
        1500,
        "2026-01-05",
        description="Import",
        goal_id=ship.id,
        currency="EUR",
    )
    record_purchase(store, 99999, "2026-01-06", description="Elsewhere", category_id=other.id)
    return store, workshop, health, ship


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store, self.workshop, self.health, self.ship = build_store()

    def tearDown(self) -> None:
        self.store.close()

    def test_filters_by_plan_category_goal_and_dates(self) -> None:
        plan = list_entries(self.store, plan="kit-2026")
        self.assertEqual([row.amount for row in plan], [2500, -500, 800, 1500, 100])
        self.assertNotIn(99999, [row.amount for row in plan])
        self.assertEqual(
            [row.amount for row in list_entries(self.store, goal_id=self.ship.id, currency="USD")],
            [2500, -500, 100],
        )
        self.assertEqual(
            [row.description for row in list_entries(self.store, category_id=self.health.id)],
            ["Mat"],
        )
        window = list_entries(self.store, start="2026-02-01", end="2026-02-01")
        self.assertEqual([row.description for row in window], ["Tape"])
        january = list_entries(self.store, plan="kit-2026", month="2026-01", currency="USD")
        self.assertEqual([row.amount for row in january], [2500, -500, 800])

    def test_totals_keep_currencies_apart(self) -> None:
        report = totals(self.store, plan="kit-2026")
        self.assertEqual(
            report["by_currency"],
            [{"currency": "EUR", "amount": 1500}, {"currency": "USD", "amount": 2900}],
        )
        self.assertEqual(
            report["by_month"],
            [
                {"month": "2026-01", "currency": "EUR", "amount": 1500},
                {"month": "2026-01", "currency": "USD", "amount": 2800},
                {"month": "2026-02", "currency": "USD", "amount": 100},
            ],
        )
        usd = {
            row["category_id"]: row["amount"]
            for row in report["by_category"]
            if row["currency"] == "USD"
        }
        self.assertEqual(usd[self.workshop.id], 2100)
        self.assertEqual(usd[self.health.id], 800)
        goal_usd = {
            row["goal_id"]: row["amount"]
            for row in report["by_goal"]
            if row["currency"] == "USD"
        }
        self.assertEqual(goal_usd[self.ship.id], 2100)
        self.assertEqual(goal_usd[None], 800)
        summed = sum(row["amount"] for row in report["by_category"] if row["currency"] == "USD")
        self.assertEqual(summed, 2900)

    def test_budget_versus_spent(self) -> None:
        overall = set_budget(self.store, 3000, goal_id=self.ship.id)
        january = set_budget(self.store, 2000, goal_id=self.ship.id, month="2026-01")
        health = set_budget(self.store, 500, category_id=self.health.id)
        global_cap = set_budget(self.store, 1)
        report = {
            row["budget"]["id"]: row
            for row in budget_vs_spent(self.store, plan="kit-2026")
        }
        self.assertNotIn(global_cap.id, report)
        self.assertEqual(report[overall.id]["spent"], 2100)
        self.assertEqual(report[overall.id]["remaining"], 900)
        self.assertEqual(report[january.id]["spent"], 2000)
        self.assertEqual(report[january.id]["remaining"], 0)
        self.assertEqual(report[health.id]["spent"], 800)
        self.assertEqual(report[health.id]["remaining"], -300)
        self.assertIsNone(overall.month)
        self.assertEqual(january.month, "2026-01")

    def test_setting_the_same_cap_updates_and_oplogs(self) -> None:
        first = set_budget(self.store, 3000, goal_id=self.ship.id, currency=" USD ")
        created = [
            entry.op
            for entry in self.store.list_oplog(entity="budget", entity_id=first.id)
        ]
        self.assertEqual(created, ["create"])
        self.assertEqual(first.currency, "USD")
        again = set_budget(self.store, 3000, goal_id=self.ship.id)
        self.assertEqual(again.id, first.id)
        self.assertEqual(
            [entry.op for entry in self.store.list_oplog(entity="budget", entity_id=first.id)],
            ["create"],
        )
        changed = set_budget(self.store, 2500, goal_id=self.ship.id)
        self.assertEqual(changed.amount, 2500)
        self.assertEqual(
            [entry.op for entry in self.store.list_oplog(entity="budget", entity_id=first.id)],
            ["create", "update"],
        )
        purchase_ops = self.store.list_oplog(entity="purchase")
        self.assertGreaterEqual(len(purchase_ops), 6)
        self.assertTrue(all(entry.op == "create" for entry in purchase_ops))

    def test_goal_move_keeps_the_budget_category(self) -> None:
        budget = set_budget(self.store, 1000, goal_id=self.ship.id)
        self.assertEqual(budget.category_id, self.workshop.id)
        self.store.update_goal(self.ship.id, category_id=self.health.id)
        moved = self.store.get_budget(budget.id)
        assert moved is not None
        self.assertEqual(moved.category_id, self.health.id)
        self.assertEqual(moved.goal_id, self.ship.id)

    def test_rejects_bad_amounts_and_dates(self) -> None:
        from core.ledger import LedgerError

        with self.assertRaises(LedgerError):
            record_purchase(self.store, True, "2026-01-02")  # type: ignore[arg-type]
        with self.assertRaises(LedgerError):
            record_purchase(self.store, 100, "2026-02-31")
        with self.assertRaises(LedgerError):
            set_budget(self.store, -1, category_id=self.health.id)
        with self.assertRaises(LedgerError):
            set_budget(self.store, 1, category_id=self.health.id, month="2026-13")
        with self.assertRaises(KeyError):
            record_purchase(self.store, 100, "2026-01-02", goal_id=999)


class MigrationTests(unittest.TestCase):
    def test_older_oplog_check_learns_budget(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        category = store.create_category("Workshop", plan="kit-2026")
        kept = len(store.list_oplog())
        store.conn.execute("DROP INDEX IF EXISTS idx_oplog_entity")
        store.conn.execute("DROP INDEX IF EXISTS idx_oplog_timestamp")
        store.conn.execute("ALTER TABLE oplog RENAME TO _oplog_narrow")
        store.conn.execute(
            """
            CREATE TABLE oplog (
                id INTEGER PRIMARY KEY,
                timestamp TEXT NOT NULL,
                op TEXT NOT NULL CHECK (op IN ('create', 'update', 'delete')),
                entity TEXT NOT NULL CHECK (entity IN ('category', 'goal', 'task', 'purchase')),
                entity_id INTEGER NOT NULL,
                payload TEXT NOT NULL CHECK (json_valid(payload))
            ) STRICT
            """
        )
        store.conn.execute(
            "INSERT INTO oplog (id, timestamp, op, entity, entity_id, payload) "
            "SELECT id, timestamp, op, entity, entity_id, payload FROM _oplog_narrow"
        )
        store.conn.execute("DROP TABLE _oplog_narrow")
        store.conn.commit()
        store.init_schema()
        budget = set_budget(store, 400, category_id=category.id, month="2026-03")
        entities = [entry.entity for entry in store.list_oplog()]
        self.assertEqual(entities.count("category"), 1)
        self.assertEqual(len(store.list_oplog(entity="category")), kept)
        self.assertEqual(entities[-1], "budget")
        self.assertEqual(budget.month, "2026-03")
        self.assertIn("'budget'", store.conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'oplog'"
        ).fetchone()[0])


class _Config:
    def __init__(self, store: Store | None) -> None:
        self.store = store


class _Request:
    def __init__(self, method, path, query, body, params, config):
        self.method = method
        self.path = path
        self.query = query
        self.headers = {}
        self.body = body
        self.params = params
        self.config = config

    def json(self):
        if not self.body:
            raise ValueError("Expected a JSON body")
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON") from exc


def _invoke(router, method, target, config, body=None):
    parsed = urlsplit(target)
    parts = [unquote(piece) for piece in parsed.path.split("/") if piece]
    handler, params = router.lookup(method, parts)
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    request = _Request(
        method,
        parsed.path,
        parse_qs(parsed.query, keep_blank_values=True),
        raw,
        params,
        config,
    )
    status, content_type, payload, _headers = _encode(handler(request))
    decoded = json.loads(payload.decode("utf-8")) if payload else None
    return status, content_type, decoded


class RouteTests(unittest.TestCase):
    """``ROUTER_NAME`` is ``_RouterStub`` on this branch. See the module docstring."""

    def setUp(self) -> None:
        self.store, self.workshop, self.health, self.ship = build_store()
        self.assertEqual(ROUTER_NAME, "_RouterStub")
        self.router = _RouterStub()
        register(self.router)
        self.config = _Config(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def test_register_mounts_the_ledger_routes(self) -> None:
        mounted = [(method, pattern) for method, pattern, _compiled, _handler in self.router.routes]
        self.assertEqual(
            mounted,
            [
                ("GET", "/api/ledger/purchases"),
                ("POST", "/api/ledger/purchases"),
                ("GET", "/api/ledger/totals"),
                ("GET", "/api/ledger/budgets"),
                ("POST", "/api/ledger/budgets"),
                ("GET", "/api/ledger/report"),
            ],
        )
        with self.assertRaises(ValueError):
            register(self.router)

    def test_post_and_get_round_trip(self) -> None:
        status, content_type, created = _invoke(
            self.router,
            "POST",
            "/api/ledger/purchases",
            self.config,
            {
                "amount": 75,
                "date": "2026-01-08",
                "description": "Nails",
                "goal_id": self.ship.id,
                "currency": "USD",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json; charset=utf-8")
        self.assertEqual(created["amount"], 75)
        self.assertEqual(created["goal_id"], self.ship.id)

        status, content_type, rows = _invoke(
            self.router,
            "GET",
            "/api/ledger/purchases?plan=kit-2026&month=2026-01&currency=USD",
            self.config,
        )
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json; charset=utf-8")
        self.assertIn(75, [row["amount"] for row in rows])
        self.assertNotIn(99999, [row["amount"] for row in rows])
        self.assertNotIn(100, [row["amount"] for row in rows])

        status, _content_type, report = _invoke(
            self.router,
            "GET",
            "/api/ledger/totals?plan=kit-2026&currency=EUR",
            self.config,
        )
        self.assertEqual(status, 200)
        self.assertEqual(report["by_currency"], [{"currency": "EUR", "amount": 1500}])

        status, _content_type, budget = _invoke(
            self.router,
            "POST",
            "/api/ledger/budgets",
            self.config,
            {"amount": 2000, "goal_id": self.ship.id, "month": "2026-01", "currency": "USD"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(budget["amount"], 2000)
        self.assertEqual(budget["month"], "2026-01")

        status, _content_type, compared = _invoke(
            self.router,
            "GET",
            "/api/ledger/report?plan=kit-2026&month=2026-01",
            self.config,
        )
        self.assertEqual(status, 200)
        self.assertEqual(compared[0]["spent"], 2075)
        self.assertEqual(compared[0]["remaining"], -75)

        status, _content_type, listed = _invoke(
            self.router,
            "GET",
            "/api/ledger/budgets?plan=kit-2026",
            self.config,
        )
        self.assertEqual(status, 200)
        self.assertEqual(listed[0]["id"], budget["id"])

    def test_bad_request_and_unknown_goal(self) -> None:
        status, content_type, body = _invoke(
            self.router,
            "POST",
            "/api/ledger/purchases",
            self.config,
            {"amount": True, "date": "2026-01-02"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(content_type, "application/json; charset=utf-8")
        self.assertEqual(body["error"], "bad_request")

        status, _content_type, body = _invoke(
            self.router,
            "POST",
            "/api/ledger/purchases",
            self.config,
            {"amount": 10, "date": "nope"},
        )
        self.assertEqual(status, 400)

        status, _content_type, body = _invoke(
            self.router,
            "POST",
            "/api/ledger/purchases",
            self.config,
            {"amount": 10, "date": "2026-01-02", "goal_id": 999},
        )
        self.assertEqual(status, 404)
        self.assertEqual(body["error"], "not_found")

        status, _content_type, body = _invoke(
            self.router,
            "GET",
            "/api/ledger/purchases?category_id=nope",
            self.config,
        )
        self.assertEqual(status, 400)

        status, _content_type, body = _invoke(
            self.router,
            "GET",
            "/api/ledger/totals",
            _Config(None),
        )
        self.assertEqual(status, 500)
        self.assertEqual(body["error"], "not_configured")
