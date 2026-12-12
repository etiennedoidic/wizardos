"""depends_on, wait_text, and per-task goal_rank. Synthetic only."""

from __future__ import annotations

import sqlite3
import unittest

from core.plan_export import render_tsv, schedule_plan
from core.planner import PlannerError, plan
from core.tasks import Store


INTAKE = "2026-01-05"  # Monday


def _task(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 1,
        "title": "Synth task",
        "type": "work",
        "goal_id": 1,
        "est_minutes": 480,
    }
    base.update(overrides)
    return base


def _plan(tasks: list[dict[str, object]], **overrides: object):
    params: dict[str, object] = {
        "intake_date": INTAKE,
        "horizon_end": "2026-02-01",
        "hours_per_week": 40,
        "goal_rank": [1],
    }
    params.update(overrides)
    return plan(tasks, **params)  # type: ignore[arg-type]


def _rows(result):
    found: dict[int, list] = {}
    for row in result.rows:
        found.setdefault(row.task_id, []).append(row)
    return found


class DependencyTests(unittest.TestCase):
    def test_cross_category_task_starts_after_a_wait(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Parts arrive by mail",
                    category_id=1,
                    kind="wait",
                    wait_days=7,
                ),
                _task(
                    id=2,
                    title="Fix",
                    category_id=2,
                    depends_on=[1],
                ),
                _task(id=3, title="Rehearse", category_id=2),
            ]
        )
        rows = _rows(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].end, "2026-01-11")
        self.assertTrue(rows[1][0].wait)
        self.assertEqual(rows[1][0].hours, 0)
        self.assertEqual(rows[2][0].start, "2026-01-12")
        self.assertEqual(rows[3][0].start, "2026-01-05")
        self.assertEqual(result.unscheduled, ())

    def test_starts_after_every_predecessor_ends(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Diagnose", category_id=1),
                _task(
                    id=2,
                    title="Parts arrive by mail",
                    category_id=2,
                    kind="wait",
                    wait_days=3,
                ),
                _task(id=3, title="Fix", category_id=1, depends_on=[1, 2]),
            ]
        )
        rows = _rows(result)
        self.assertEqual(rows[1][0].end, "2026-01-05")
        self.assertEqual(rows[2][0].end, "2026-01-07")
        self.assertEqual(rows[3][0].start, "2026-01-08")

    def test_cycle_is_plain_text_and_other_work_still_schedules(self) -> None:
        result = _plan(
            [
                _task(id=1, title="A", depends_on=[2]),
                _task(id=2, title="B", depends_on=[1]),
                _task(id=3, title="Free"),
            ]
        )
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "dependency cycle: 1, 2")
        self.assertEqual(reasons[2], "dependency cycle: 1, 2")
        self.assertNotIn(3, reasons)
        self.assertEqual(_rows(result)[3][0].start, INTAKE)

    def test_self_cycle_is_plain_text(self) -> None:
        result = _plan([_task(id=4, title="Loop", depends_on=[4])])
        self.assertEqual(result.rows, ())
        self.assertEqual(result.unscheduled[0].reason, "dependency cycle: 4")

    def test_wait_text_stays_unscheduled_with_a_reason(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Buy tools", wait_text="when truck sells"),
                _task(id=2, title="Use tools", depends_on=[1]),
                _task(id=3, title="Practice"),
            ]
        )
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "wait_text: when truck sells")
        self.assertEqual(reasons[2], "predecessor 1 was not scheduled")
        self.assertEqual(_rows(result)[3][0].start, INTAKE)
        self.assertNotIn(1, _rows(result))

    def test_unknown_dependency_is_plain_text(self) -> None:
        result = _plan([_task(id=1, title="Install", depends_on=[99])])
        self.assertEqual(result.rows, ())
        self.assertEqual(result.unscheduled[0].reason, "depends on unknown task 99")

    def test_weekly_sessions_begin_after_the_predecessor(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Parts arrive by mail", kind="wait", wait_days=7),
                _task(
                    id=2,
                    title="Practice",
                    type="recurring",
                    recur="weekly",
                    est_minutes=30,
                    depends_on=[1],
                ),
            ],
            horizon_end="2026-01-19",
        )
        days = [row.start for row in result.rows if row.task_id == 2]
        self.assertEqual(days, ["2026-01-12", "2026-01-19"])


class RankTests(unittest.TestCase):
    def test_rank_one_is_first_inside_a_category(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Later", category_id=7, goal_rank=2),
                _task(id=2, title="Sooner", category_id=7, goal_rank=1),
            ]
        )
        rows = _rows(result)
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].start, "2026-01-06")

    def test_rank_does_not_jump_another_category(self) -> None:
        result = _plan(
            [
                _task(id=10, title="Other first", category_id=2, goal_rank=1),
                _task(id=11, title="This fifth", category_id=1, goal_rank=5),
            ]
        )
        rows = _rows(result)
        self.assertEqual(rows[11][0].start, "2026-01-05")
        self.assertEqual(rows[10][0].start, "2026-01-06")

    def test_goal_rank_must_be_positive(self) -> None:
        with self.assertRaises(PlannerError):
            _plan([_task(goal_rank=0)])


class StoreDependencyTests(unittest.TestCase):
    def test_store_round_trip_and_tsv_ids(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        band = store.create_category("Band", plan="deps", sort_order=0)
        shop = store.create_category("Shop", plan="deps", sort_order=1)
        order = store.create_task(
            "Order parts",
            "work",
            category_id=band.id,
            est_minutes=480,
            goal_rank=2,
        )
        fix = store.create_task(
            "Fix",
            "work",
            category_id=shop.id,
            est_minutes=480,
            depends_on=[order.id, order.id],
            goal_rank=1,
            parent_id=order.id,
        )
        truck = store.create_task(
            "Buy tools",
            "work",
            category_id=shop.id,
            est_minutes=480,
            wait_text="  when truck sells  ",
            depends_on=[99, 1],
        )
        self.assertEqual(fix.depends_on, (order.id,))
        self.assertEqual(truck.wait_text, "when truck sells")
        self.assertEqual(truck.depends_on, (1, 99))
        raw = store.conn.execute(
            "SELECT depends_on FROM task WHERE id = ?",
            (truck.id,),
        ).fetchone()[0]
        self.assertEqual(raw, "[1,99]")
        with self.assertRaises(ValueError):
            store.create_task("Nope", "work", category_id=band.id, goal_rank=0)
        with self.assertRaises(sqlite3.IntegrityError):
            store.conn.execute(
                "INSERT INTO task (type, title, goal_rank) VALUES ('work', 'Bad', 0)"
            )

        left = store.create_task(
            "Left",
            "work",
            category_id=band.id,
            est_minutes=60,
        )
        right = store.create_task(
            "Right",
            "work",
            category_id=shop.id,
            est_minutes=60,
            depends_on=[left.id],
        )
        store.update_task(left.id, depends_on=[right.id])
        self.assertEqual(store.get_task(left.id).depends_on, (right.id,))

        scheduled = schedule_plan(
            store,
            "deps",
            intake_date=INTAKE,
            horizon_end="2026-01-20",
            hours_per_week=40,
        )
        self.assertIsNotNone(scheduled)
        assert scheduled is not None
        reasons = {row.task_id: row.reason for row in scheduled.result.unscheduled}
        self.assertEqual(reasons[truck.id], "wait_text: when truck sells")
        self.assertEqual(
            reasons[left.id],
            f"dependency cycle: {left.id}, {right.id}",
        )
        self.assertEqual(reasons[right.id], reasons[left.id])
        text = render_tsv(scheduled).decode("utf-8")
        fix_line = next(line for line in text.splitlines() if line.startswith(f"{fix.id}\t"))
        self.assertEqual(fix_line.split("\t")[9], str(order.id))
        order_row = next(row for row in scheduled.result.rows if row.task_id == order.id)
        fix_row = next(row for row in scheduled.result.rows if row.task_id == fix.id)
        self.assertEqual(order_row.start, "2026-01-05")
        self.assertEqual(fix_row.start, "2026-01-06")

    def test_rank_reaches_the_planner_through_the_store(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        keys = store.create_category("Keys", plan="rank", sort_order=0)
        second = store.create_task(
            "Second",
            "work",
            category_id=keys.id,
            est_minutes=480,
            goal_rank=2,
        )
        first = store.create_task(
            "First",
            "work",
            category_id=keys.id,
            est_minutes=480,
            goal_rank=1,
        )
        scheduled = schedule_plan(
            store,
            "rank",
            intake_date=INTAKE,
            horizon_end="2026-01-11",
            hours_per_week=40,
        )
        assert scheduled is not None
        rows = _rows(scheduled.result)
        self.assertEqual(rows[first.id][0].start, "2026-01-05")
        self.assertEqual(rows[second.id][0].start, "2026-01-06")


if __name__ == "__main__":
    unittest.main()
