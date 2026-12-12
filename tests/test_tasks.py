"""In-memory tests for the plan schema and task store."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.tasks import SCHEMA_PATH, TASK_TYPES, Store


class PlanStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = Store.open(":memory:")

    def tearDown(self) -> None:
        self.store.close()

    def test_open_loads_schema(self) -> None:
        names = {
            row[0]
            for row in self.store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertTrue(
            {"category", "goal", "task", "purchase", "budget", "oplog"} <= names
        )
        self.assertEqual(
            self.store.conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
        )
        self.assertEqual(
            self.store.conn.execute("PRAGMA user_version").fetchone()[0], 2
        )
        indexes = {
            row[0]
            for row in self.store.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        for required in (
            "idx_category_plan",
            "idx_goal_category",
            "idx_task_parent",
            "idx_task_goal",
            "idx_purchase_date",
            "idx_oplog_entity",
        ):
            self.assertIn(required, indexes)
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        for task_type in TASK_TYPES:
            self.assertIn(task_type, schema)

    def test_create_category_goal_and_task(self) -> None:
        health = self.store.create_category(
            "Health", plan="2026", description="Body", sort_order=1
        )
        goal = self.store.create_goal(
            health.id,
            "Train steadily",
            target_date="2026-06-01",
        )
        task = self.store.create_task(
            "Blood work",
            "sprint",
            goal_id=goal.id,
            source_note="pensieve-intake",
            source_anchor="q04:1",
            est_minutes=90,
            est_source="past visit",
            sprint_days=12,
            start="2026-03-02",
            end="2026-03-14",
        )

        self.assertEqual(self.store.get_category(health.id), health)
        self.assertEqual(task.goal_id, goal.id)
        self.assertEqual(task.category_id, health.id)
        self.assertEqual(task.type, "sprint")
        self.assertEqual(task.sprint_days, 12)
        self.assertEqual(task.source_note, "pensieve-intake")
        self.assertEqual(task.source_anchor, "q04:1")
        self.assertEqual(task.status, "open")
        self.assertEqual(
            [row.id for row in self.store.list_tasks(goal_id=goal.id)],
            [task.id],
        )
        self.assertIsNone(self.store.get_task(task.id + 50))

    def test_every_task_type_can_be_stored(self) -> None:
        stored = []
        for task_type in TASK_TYPES:
            stored.append(self.store.create_task(task_type, task_type))
        self.assertEqual([row.type for row in stored], list(TASK_TYPES))

    def test_bad_task_type_rejected(self) -> None:
        for bad in ("habit", "purchase", "Work", ""):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.create_task("Nope", bad)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.conn:
                self.store.conn.execute(
                    "INSERT INTO task (title, type) VALUES ('Nope', 'habit')"
                )
        # The failed insert does not poison the connection.
        kept = self.store.create_task("Still here", "work")
        self.assertEqual(kept.type, "work")

    def test_sprint_days_out_of_range(self) -> None:
        for bad in (0, 34, -1, 100):
            with self.assertRaises(sqlite3.IntegrityError):
                self.store.create_task("Too long", "sprint", sprint_days=bad)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_task(
                "Not an integer",
                "sprint",
                sprint_days=1.5,  # type: ignore[arg-type]
            )
        low = self.store.create_task("Short", "sprint", sprint_days=1)
        high = self.store.create_task("Long", "sprint", sprint_days=33)
        plain = self.store.create_task("No sprint length", "work")
        self.assertEqual(low.sprint_days, 1)
        self.assertEqual(high.sprint_days, 33)
        self.assertIsNone(plain.sprint_days)
        cleared = self.store.update_task(low.id, sprint_days=None)
        self.assertIsNone(cleared.sprint_days)

    def test_parent_and_child_tasks(self) -> None:
        category = self.store.create_category("Work")
        goal = self.store.create_goal(category.id, "Ship the site")
        parent = self.store.create_task(
            "Build the site",
            "work",
            goal_id=goal.id,
        )
        child = self.store.create_task(
            "Write the copy",
            "planning",
            parent_id=parent.id,
        )
        grandchild = self.store.create_task(
            "Opening line",
            "work",
            parent_id=child.id,
        )

        self.assertEqual(child.parent_id, parent.id)
        self.assertEqual(child.goal_id, goal.id)
        self.assertEqual(child.category_id, category.id)
        self.assertEqual(grandchild.goal_id, goal.id)
        self.assertEqual(
            [row.id for row in self.store.list_children(parent.id)],
            [child.id],
        )
        self.assertEqual(
            [row.id for row in self.store.list_children(child.id)],
            [grandchild.id],
        )

        with self.assertRaises(ValueError):
            self.store.update_task(parent.id, parent_id=grandchild.id)
        with self.assertRaises(ValueError):
            self.store.update_task(child.id, parent_id=child.id)
        with self.assertRaises(KeyError):
            self.store.create_task("Missing parent", "work", parent_id=9999)

        self.store.delete_task(parent.id)
        self.assertIsNone(self.store.get_task(parent.id))
        self.assertIsNone(self.store.get_task(child.id))
        self.assertIsNone(self.store.get_task(grandchild.id))
        deleted = [
            entry.entity_id
            for entry in self.store.list_oplog(entity="task")
            if entry.op == "delete"
        ]
        self.assertEqual(deleted, [grandchild.id, child.id, parent.id])

    def test_category_count_is_not_fixed(self) -> None:
        self.assertEqual(self.store.list_categories(), [])
        for count in (1, 3, 8, 9, 40):
            store = Store.open(":memory:")
            self.addCleanup(store.close)
            for n in range(count):
                store.create_category(f"area-{n}", plan="2026", sort_order=n)
            self.assertEqual(len(store.list_categories()), count)
            self.assertEqual(len(store.list_categories(plan="2026")), count)
            self.assertEqual(store.list_categories(plan="2027"), [])

        shared = Store.open(":memory:")
        self.addCleanup(shared.close)
        shared.create_category("Health", plan="2026")
        shared.create_category("Health", plan="2027")
        shared.create_category("Music", plan="2026")
        self.assertEqual(len(shared.list_categories()), 3)
        self.assertEqual(
            [row.name for row in shared.list_categories(plan="2026")],
            ["Health", "Music"],
        )

    def test_purchase_ledger_totals(self) -> None:
        health = self.store.create_category("Health")
        home = self.store.create_category("Home")
        tires = self.store.create_goal(home.id, "New tires")
        self.store.create_purchase(
            100_000,
            "2026-04-01",
            description="Tires",
            goal_id=tires.id,
        )
        self.store.create_purchase(
            4_500,
            "2026-04-02",
            description="Blood panel",
            category_id=health.id,
        )
        self.store.create_purchase(
            -2_000,
            "2026-04-03",
            description="Tire shop refund",
            goal_id=tires.id,
        )
        self.store.create_purchase(1_500, "2026-04-04", currency="EUR", description="Map")

        self.assertEqual(self.store.purchase_total(currency="USD"), 102_500)
        self.assertEqual(self.store.purchase_total(category_id=home.id), 98_000)
        self.assertEqual(self.store.purchase_total(goal_id=tires.id), 98_000)
        self.assertEqual(self.store.purchase_total(category_id=health.id), 4_500)
        self.assertEqual(self.store.purchase_total(currency="EUR"), 1_500)
        with self.assertRaises(ValueError):
            self.store.purchase_total()
        self.assertEqual(self.store.purchase_total(category_id=999), 0)

        rows = self.store.list_purchases(currency="USD")
        self.assertEqual([row.date for row in rows], ["2026-04-01", "2026-04-02", "2026-04-03"])
        self.assertEqual(rows[0].category_id, home.id)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_purchase(100, "April 4")

    def test_oplog_records_mutations(self) -> None:
        category = self.store.create_category("Art")
        renamed = self.store.update_category(category.id, name="Music")
        self.store.delete_category(renamed.id)

        entries = self.store.list_oplog(entity="category", entity_id=category.id)
        self.assertEqual([entry.op for entry in entries], ["create", "update", "delete"])
        created = json.loads(entries[0].payload)
        updated = json.loads(entries[1].payload)
        deleted = json.loads(entries[2].payload)
        self.assertEqual(created["name"], "Art")
        self.assertEqual(updated["name"], "Music")
        self.assertEqual(deleted["id"], category.id)
        self.assertTrue(entries[0].timestamp.endswith("Z"))
        self.assertEqual(entries[0].entity, "category")
        self.assertEqual(entries[0].entity_id, category.id)

        goal = self.store.create_goal(
            self.store.create_category("Health").id,
            "Sleep",
        )
        task = self.store.create_task(
            "Lights out",
            "recurring",
            goal_id=goal.id,
            recur="weekly",
        )
        self.store.update_task(task.id, status="done")
        task_ops = [entry.op for entry in self.store.list_oplog(entity="task")]
        self.assertEqual(task_ops, ["create", "update"])

    def test_failed_write_does_not_log_or_stick(self) -> None:
        before = len(self.store.list_oplog())
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_task("Bad", "nope")
        self.assertEqual(self.store.list_oplog(), [])
        self.assertEqual(len(self.store.list_oplog()), before)

        category = self.store.create_category("Home")
        self.store.create_goal(category.id, "Fix the roof")
        logged = len(self.store.list_oplog())
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.delete_category(category.id)
        self.assertIsNotNone(self.store.get_category(category.id))
        self.assertEqual(len(self.store.list_oplog()), logged)

    def test_links_must_agree(self) -> None:
        health = self.store.create_category("Health")
        home = self.store.create_category("Home")
        goal = self.store.create_goal(health.id, "Run")
        with self.assertRaises(ValueError):
            self.store.create_task(
                "Shoes",
                "work",
                goal_id=goal.id,
                category_id=home.id,
            )
        with self.assertRaises(KeyError):
            self.store.create_goal(999, "Missing")
        task = self.store.create_task("Loop", "planning", category_id=health.id)
        moved = self.store.update_task(task.id, goal_id=goal.id)
        self.assertEqual(moved.category_id, health.id)
        self.store.update_goal(goal.id, category_id=home.id)
        followed = self.store.get_task(moved.id)
        self.assertIsNotNone(followed)
        assert followed is not None
        self.assertEqual(followed.category_id, home.id)

    def test_start_after_end_rejected(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_task(
                "Backwards",
                "planning",
                start="2026-05-02",
                end="2026-05-01",
            )
        task = self.store.create_task(
            "Trip",
            "planning",
            start="2026-05-20",
            end="2026-05-28",
        )
        self.assertEqual(task.start, "2026-05-20")

    def test_file_database_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "plan.sqlite"
            store = Store.open(path)
            category = store.create_category("Adventure", plan="2026")
            store.create_task("France", "planning", category_id=category.id)
            store.init_schema()
            store.close()

            again = Store.open(path)
            self.addCleanup(again.close)
            categories = again.list_categories()
            self.assertEqual([row.name for row in categories], ["Adventure"])
            tasks = again.list_tasks()
            self.assertEqual([row.title for row in tasks], ["France"])
            self.assertEqual(len(again.list_oplog()), 2)

    def test_unknown_update_field(self) -> None:
        category = self.store.create_category("Art")
        with self.assertRaises(ValueError):
            self.store.update_category(category.id, nickname="paint")
        with self.assertRaises(KeyError):
            self.store.update_task(404, title="nope")


if __name__ == "__main__":
    unittest.main()
