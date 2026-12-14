"""Synthetic budget ledger. No personal notes.

Route tests mount ``ledger.register`` on the same router as plan export.
``wizardos.core.server`` is not on this branch, so that router is
``_RouterStub`` from ``tests.test_plan_export`` (``ROUTER_NAME``).
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from core.ledger import (
    budget_vs_spent,
    find_dollar_amounts,
    list_entries,
    parse_cost_lines,
    record_costs,
    record_purchase,
    register,
    set_budget,
    totals,
)
from core.tasks import Store
try:
    from tests.test_plan_export import ROUTER_NAME, _RouterStub, _encode
except ImportError:  # discover -s tests puts tests/ on sys.path
    from test_plan_export import ROUTER_NAME, _RouterStub, _encode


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
                ("POST", "/api/ledger/costs"),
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


_COST_LINES = Path(__file__).parent / "fixtures" / "cost_lines.json"


def _cost_vectors() -> list[dict]:
    return json.loads(_COST_LINES.read_text(encoding="utf-8"))


def _bucket(rows: list[dict], key: str, value: str, currency: str) -> int:
    found = [row["amount"] for row in rows if row[key] == value and row["currency"] == currency]
    if not found:
        return 0
    return found[0]


class CostLineTests(unittest.TestCase):
    """Shared vectors in tests/fixtures/cost_lines.json. Amounts are minor units."""

    def test_fixture_matches_the_line_parser(self) -> None:
        vectors = _cost_vectors()
        self.assertGreaterEqual(len(vectors), 1)
        seen = {row["text"] for row in vectors}
        self.assertIn("gym - $450; gym clothes - $120", seen)
        for vector in vectors:
            items = parse_cost_lines(vector["text"])
            self.assertEqual(items, vector["items"])
            self.assertEqual(sum(item["amount"] for item in items), vector["total"])
            currencies = {item["currency"] for item in items}
            self.assertLessEqual(len(currencies), 1)
            keys = {key for item in items for key in item}
            self.assertTrue(keys <= {"label", "amount", "currency"})

    def test_dollar_regex_matches_usd_vectors_only(self) -> None:
        for vector in _cost_vectors():
            dollars = find_dollar_amounts(vector["text"])
            if vector["items"] and vector["items"][0]["currency"] == "USD":
                self.assertEqual(dollars, vector["items"])
                self.assertEqual(sum(item["amount"] for item in dollars), vector["total"])
            else:
                self.assertEqual(dollars, [])
        self.assertEqual(find_dollar_amounts("gym - $450"), [
            {"label": "gym", "amount": 45000, "currency": "USD"},
        ])
        self.assertEqual(find_dollar_amounts("$4.50"), [
            {"label": "$4.50", "amount": 450, "currency": "USD"},
        ])
        self.assertEqual(find_dollar_amounts("$450.999"), [])
        self.assertEqual(find_dollar_amounts("$12,50"), [])
        self.assertEqual(find_dollar_amounts("450 dollars"), [])
        self.assertEqual(find_dollar_amounts("a$10"), [])
        self.assertEqual(parse_cost_lines("map - €12.50"), [
            {"label": "map", "amount": 1250, "currency": "EUR"},
        ])

    def test_cost_items_are_not_added_to_the_dollar_regex(self) -> None:
        vector = next(
            row for row in _cost_vectors() if row["text"] == "gym - $450; gym clothes - $120"
        )
        self.assertEqual(len(find_dollar_amounts(vector["text"])), len(vector["items"]))
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        health = store.create_category("Health", plan="kit-2026")
        rows = record_costs(
            store,
            "2026-04-02",
            text=vector["text"],
            cost_items=vector["items"],
            category_id=health.id,
        )
        self.assertEqual(len(rows), len(vector["items"]))
        self.assertEqual(sum(row.amount for row in rows), vector["total"])
        self.assertEqual([row.description for row in rows], ["gym", "gym clothes"])
        self.assertEqual([row.currency for row in rows], ["USD", "USD"])
        self.assertEqual(len(list_entries(store)), len(vector["items"]))
        report = totals(store, category_id=health.id, month="2026-04")
        self.assertEqual(report["by_currency"], [{"currency": "USD", "amount": vector["total"]}])
        self.assertEqual(
            report["by_month"],
            [{"month": "2026-04", "currency": "USD", "amount": vector["total"]}],
        )

    def test_omitted_items_use_the_dollar_regex(self) -> None:
        vector = next(row for row in _cost_vectors() if row["text"].startswith("paper"))
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        category = store.create_category("Workshop", plan="kit-2026")
        rows = record_costs(store, "2026-05-01", text=vector["text"], category_id=category.id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].amount, vector["total"])
        self.assertEqual(rows[0].description, "paper")
        euros = record_costs(store, "2026-05-02", text="map - €12.50", category_id=category.id)
        self.assertEqual(euros, [])

    def test_empty_cost_items_skip_dollars_in_the_same_text(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        category = store.create_category("Health", plan="kit-2026")
        rows = record_costs(
            store,
            "2026-04-02",
            text="gym - $450; gym clothes - $120",
            cost_items=[],
            category_id=category.id,
        )
        self.assertEqual(rows, [])
        self.assertEqual(totals(store, plan="kit-2026")["by_currency"], [])

    def test_edited_items_replace_the_dollar_amounts(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        category = store.create_category("Health", plan="kit-2026")
        rows = record_costs(
            store,
            "2026-04-02",
            text="gym - $450; gym clothes - $120",
            cost_items=[{"label": "gym", "amount": 100, "currency": "USD"}],
            category_id=category.id,
        )
        self.assertEqual([(row.description, row.amount) for row in rows], [("gym", 100)])
        self.assertEqual(store.purchase_total(currency="USD"), 100)

    def test_existing_category_and_month_totals_stay(self) -> None:
        store, workshop, health, ship = build_store()
        self.addCleanup(store.close)
        before = totals(store, plan="kit-2026")
        before_rows = [
            (row.id, row.amount, row.currency, row.date, row.category_id, row.goal_id)
            for row in list_entries(store, plan="kit-2026")
        ]
        other = store.create_category("Side", plan="side-2026")
        vector = next(
            row for row in _cost_vectors() if row["text"] == "gym - $450; gym clothes - $120"
        )
        record_costs(
            store,
            "2026-01-20",
            text=vector["text"],
            cost_items=vector["items"],
            category_id=other.id,
        )
        self.assertEqual(totals(store, plan="kit-2026"), before)
        self.assertEqual(
            [
                (row.id, row.amount, row.currency, row.date, row.category_id, row.goal_id)
                for row in list_entries(store, plan="kit-2026")
            ],
            before_rows,
        )
        record_purchase(
            store,
            2500,
            "2026-03-01",
            description="Kit $999",
            goal_id=ship.id,
        )
        after_note = totals(store, plan="kit-2026")
        self.assertEqual(_bucket(after_note["by_month"], "month", "2026-03", "USD"), 2500)
        self.assertEqual(
            _bucket(after_note["by_category"], "category_id", workshop.id, "USD"),
            _bucket(before["by_category"], "category_id", workshop.id, "USD") + 2500,
        )
        self.assertEqual(
            _bucket(after_note["by_month"], "month", "2026-01", "USD"),
            _bucket(before["by_month"], "month", "2026-01", "USD"),
        )
        self.assertEqual(
            _bucket(after_note["by_category"], "category_id", health.id, "USD"),
            _bucket(before["by_category"], "category_id", health.id, "USD"),
        )

    def test_items_add_once_to_the_category_and_month(self) -> None:
        store, workshop, health, ship = build_store()
        self.addCleanup(store.close)
        before = totals(store, plan="kit-2026")
        vector = next(
            row for row in _cost_vectors() if row["text"] == "gym - $450; gym clothes - $120"
        )
        record_costs(
            store,
            "2026-01-20",
            text=vector["text"],
            cost_items=vector["items"],
            goal_id=ship.id,
        )
        after = totals(store, plan="kit-2026")
        added = vector["total"]
        self.assertEqual(
            _bucket(after["by_month"], "month", "2026-01", "USD"),
            _bucket(before["by_month"], "month", "2026-01", "USD") + added,
        )
        self.assertEqual(
            _bucket(after["by_month"], "month", "2026-02", "USD"),
            _bucket(before["by_month"], "month", "2026-02", "USD"),
        )
        self.assertEqual(
            _bucket(after["by_month"], "month", "2026-01", "EUR"),
            _bucket(before["by_month"], "month", "2026-01", "EUR"),
        )
        self.assertEqual(
            _bucket(after["by_category"], "category_id", workshop.id, "USD"),
            _bucket(before["by_category"], "category_id", workshop.id, "USD") + added,
        )
        self.assertEqual(
            _bucket(after["by_category"], "category_id", health.id, "USD"),
            _bucket(before["by_category"], "category_id", health.id, "USD"),
        )
        elsewhere = [
            row.amount
            for row in list_entries(store)
            if row.category_id not in {workshop.id, health.id}
        ]
        self.assertEqual(elsewhere, [99999])

    def test_post_costs_round_trip(self) -> None:
        store, _workshop, health, _ship = build_store()
        self.addCleanup(store.close)
        router = _RouterStub()
        register(router)
        vector = next(
            row for row in _cost_vectors() if row["text"] == "gym - $450; gym clothes - $120"
        )
        status, content_type, created = _invoke(
            router,
            "POST",
            "/api/ledger/costs",
            _Config(store),
            {
                "date": "2026-04-02",
                "text": vector["text"],
                "cost_items": vector["items"],
                "category_id": health.id,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/json; charset=utf-8")
        self.assertEqual(len(created), 2)
        self.assertEqual(sum(row["amount"] for row in created), vector["total"])
        status, _content_type, report = _invoke(
            router,
            "GET",
            f"/api/ledger/totals?category_id={health.id}&month=2026-04",
            _Config(store),
        )
        self.assertEqual(status, 200)
        self.assertEqual(report["by_currency"], [{"currency": "USD", "amount": vector["total"]}])

        status, _content_type, body = _invoke(
            router,
            "POST",
            "/api/ledger/costs",
            _Config(store),
            {"text": "gym - $450"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "bad_request")

        status, _content_type, body = _invoke(
            router,
            "POST",
            "/api/ledger/costs",
            _Config(store),
            {
                "date": "2026-04-02",
                "text": "gym - $450",
                "cost_items": [{"label": "gym", "amount": True, "currency": "USD"}],
            },
        )
        self.assertEqual(status, 400)

        status, _content_type, body = _invoke(
            router,
            "POST",
            "/api/ledger/costs",
            _Config(store),
            {"date": "2026-04-02", "cost_items": None, "text": "gym - $450"},
        )
        self.assertEqual(status, 400)
