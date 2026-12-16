"""Wait steps: calendar days, no capacity, successors blocked. Synthetic only."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from core.planner import PlannerError, plan


INTAKE = "2026-01-05"  # Monday
WEEK_END = "2026-01-11"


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


def _by_id(result):
    found: dict[int, list] = {}
    for row in result.rows:
        found.setdefault(row.task_id, []).append(row)
    return found


def _keyboard(**overrides: object):
    """Diagnose, order parts, a 7-day wait, fix, sell. One sprint."""

    tasks = [
        _task(
            id=1,
            title="Keyboard sprint",
            type="sprint",
            sprint_days=5,
            est_minutes=5 * 480,
        ),
        _task(id=2, title="Diagnose", type="work", parent_id=1, est_minutes=480),
        _task(id=3, title="Order parts", type="work", parent_id=1, est_minutes=480),
        _task(
            id=4,
            title="Parts arrive by mail",
            type="work",
            kind="wait",
            wait_days=7,
            parent_id=1,
            est_minutes=480,
        ),
        _task(id=5, title="Fix", type="work", parent_id=1, est_minutes=480),
        _task(id=6, title="Sell", type="work", parent_id=1, est_minutes=480),
        _task(id=7, title="Rehearse", type="work", est_minutes=480),
    ]
    return _plan(tasks, **overrides)


class KeyboardSprintTests(unittest.TestCase):
    def test_seven_day_wait_blocks_successors_and_frees_the_days(self) -> None:
        result = _keyboard()
        rows = _by_id(result)
        self.assertNotIn(1, rows)
        self.assertNotIn(1, {row.task_id for row in result.unscheduled})

        diagnose, order, waiting, fix, sell, rehearse = (
            rows[2][0],
            rows[3][0],
            rows[4][0],
            rows[5][0],
            rows[6][0],
            rows[7][0],
        )
        self.assertEqual(diagnose.start, "2026-01-05")
        self.assertEqual(diagnose.end, "2026-01-05")
        self.assertEqual(order.start, "2026-01-06")
        self.assertEqual(order.end, "2026-01-06")
        self.assertEqual(waiting.start, "2026-01-07")
        self.assertEqual(waiting.end, "2026-01-13")
        self.assertEqual((date.fromisoformat(waiting.end) - date.fromisoformat(waiting.start)).days + 1, 7)
        self.assertTrue(waiting.wait)
        self.assertEqual(waiting.type, "wait")
        self.assertEqual(waiting.hours, 0.0)
        self.assertFalse(diagnose.wait)
        self.assertEqual(fix.start, "2026-01-14")
        self.assertEqual(sell.start, "2026-01-15")
        self.assertLess(waiting.end, fix.start)
        self.assertLess(fix.end, sell.start)

        # The wait adds no hours, so rehearsal lands on the wait's first day.
        self.assertEqual(rehearse.start, "2026-01-07")
        self.assertEqual(rehearse.hours, 8.0)
        self.assertGreaterEqual(rehearse.start, waiting.start)
        self.assertLessEqual(rehearse.end, waiting.end)
        self.assertEqual(result.overload_weeks, ())
        self.assertEqual(result.unscheduled, ())

    def test_a_full_week_of_work_still_fits_beside_a_wait(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Parts in the mail", type="work", kind="wait", wait_days=7),
                _task(id=2, title="Build", type="work", est_minutes=40 * 60),
            ],
            horizon_end=WEEK_END,
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[1][0].end, "2026-01-11")
        self.assertEqual(rows[1][0].hours, 0.0)
        self.assertTrue(rows[1][0].wait)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[2][0].end, "2026-01-09")
        self.assertEqual(rows[2][0].hours, 40.0)
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks, ())

    def test_two_sprints_overlap_a_wait(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Parts in the mail", kind="wait", wait_days=7, type="work"),
                _task(id=2, title="Sprint A", type="sprint", sprint_days=1, est_minutes=480),
                _task(id=3, title="Sprint B", type="sprint", sprint_days=1, est_minutes=480),
            ],
            horizon_end=WEEK_END,
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[3][0].start, INTAKE)
        self.assertEqual(result.overload_weeks, ())

    def test_a_blocked_day_stays_inside_the_wait(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Parts in the mail", kind="wait", wait_days=3, type="work"),
                _task(id=2, title="Tune", type="work", est_minutes=480),
            ],
            blocked_dates=["2026-01-06"],
            horizon_end=WEEK_END,
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].end, "2026-01-07")
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertNotEqual(rows[2][0].start, "2026-01-06")

    def test_planning_still_gates_the_first_step(self) -> None:
        result = _plan(
            [
                _task(id=8, title="Outline", type="planning", est_minutes=480),
                _task(id=1, title="Keyboard sprint", type="sprint", parent_id=8, sprint_days=3),
                _task(id=2, title="Diagnose", type="work", parent_id=1, est_minutes=480),
                _task(id=3, title="Parts arrive by mail", kind="wait", wait_days=7, parent_id=1),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[8][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[3][0].start, "2026-01-11")
        self.assertLess(rows[8][-1].end, rows[2][0].start)
        self.assertLess(rows[2][0].end, rows[3][0].start)

    def test_a_parent_cycle_is_plain_text(self) -> None:
        result = plan(
            [
                _task(id=1, title="A", type="work", kind="wait", wait_days=3, parent_id=2),
                _task(id=2, title="B", type="work", parent_id=1, est_minutes=480),
            ],
            intake_date=INTAKE,
            horizon_end=WEEK_END,
            goal_rank=[1],
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "dependency cycle: 1, 2")
        self.assertEqual(reasons[2], "dependency cycle: 1, 2")
        self.assertNotIn("Traceback", reasons[1])

    def test_missing_wait_days_and_a_span_past_the_horizon(self) -> None:
        missing = _plan([_task(id=1, title="Mail", kind="wait", type="work")])
        self.assertEqual(missing.unscheduled[0].reason, "missing wait_days")
        short = _plan(
            [_task(id=1, title="Mail", kind="wait", wait_days=10, type="work")],
            horizon_end="2026-01-07",
        )
        self.assertEqual(short.unscheduled[0].reason, "no feasible window before horizon")
        with self.assertRaises(PlannerError):
            _plan([_task(id=1, title="Mail", kind="later", type="work")])
        with self.assertRaises(PlannerError):
            _plan([_task(id=1, title="Mail", kind="wait", wait_days=0, type="work")])


class SpanTests(unittest.TestCase):
    def test_successor_chain_through_parent_links(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Diagnose", type="work", est_minutes=480),
                _task(id=2, title="Order parts", type="work", parent_id=1, est_minutes=480),
                _task(
                    id=3,
                    title="Parts arrive by mail",
                    kind="wait",
                    wait_days=7,
                    parent_id=2,
                    type="work",
                ),
                _task(id=4, title="Fix", type="work", parent_id=3, est_minutes=480),
                _task(id=5, title="Sell", type="work", parent_id=4, est_minutes=480),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(
            [rows[task_id][0].start for task_id in (1, 2, 3, 4, 5)],
            ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-14", "2026-01-15"],
        )
        self.assertEqual(rows[3][0].end, "2026-01-13")
        gap = date.fromisoformat(rows[4][0].start) - date.fromisoformat(rows[3][0].end)
        self.assertEqual(gap, timedelta(days=1))
