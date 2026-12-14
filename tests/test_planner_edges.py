"""Edge cases for the yearly planner. Synthetic data only."""

from __future__ import annotations

import math
import random
import unittest
from datetime import date, timedelta

from core.planner import PlannerError, plan, plan_payload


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


def _dates(result, task_id: int) -> list[str]:
    return [row.start for row in result.rows if row.task_id == task_id]


def _sprint_days(result) -> dict[date, int]:
    counts: dict[date, int] = {}
    for row in result.rows:
        if row.type != "sprint":
            continue
        cursor = date.fromisoformat(row.start)
        end = date.fromisoformat(row.end)
        while cursor <= end:
            counts[cursor] = counts.get(cursor, 0) + 1
            cursor += timedelta(days=1)
    return counts


class EmptyInputTests(unittest.TestCase):
    def test_no_tasks_produces_an_empty_plan(self) -> None:
        result = plan([], intake_date=INTAKE, horizon_end=WEEK_END, goal_rank=[1])
        self.assertEqual(result.rows, ())
        self.assertEqual(result.overload_weeks, ())
        self.assertEqual(result.unscheduled, ())
        payload = plan_payload(
            {
                "intake_date": INTAKE,
                "horizon_end": WEEK_END,
                "goal_rank": [1],
                "tasks": [],
            }
        )
        self.assertEqual(payload, result)

    def test_commitments_still_overload_when_there_are_no_tasks(self) -> None:
        result = _plan(
            [],
            fixed_commitments=[{"week": "2026-W02", "hours": 48}],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks[0].iso_week, "2026-W02")
        self.assertEqual(result.overload_weeks[0].demand_hours, 48.0)
        self.assertEqual(result.overload_weeks[0].capacity_hours, 40.0)


class CapacitySignTests(unittest.TestCase):
    def test_zero_capacity_blocks_work_and_not_sprints_or_recurrence(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Write", type="work", est_minutes=60),
                _task(
                    id=2,
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=60,
                ),
                _task(
                    id=3,
                    title="Build",
                    type="sprint",
                    sprint_days=1,
                    est_minutes=None,
                ),
            ],
            hours_per_week=0,
            horizon_end=WEEK_END,
        )
        rows = _by_id(result)
        self.assertNotIn(1, rows)
        self.assertEqual(result.unscheduled[0].task_id, 1)
        self.assertEqual(result.unscheduled[0].reason, "insufficient capacity before horizon")
        self.assertEqual(_dates(result, 2), [
            "2026-01-05",
            "2026-01-06",
            "2026-01-07",
            "2026-01-08",
            "2026-01-09",
            "2026-01-10",
            "2026-01-11",
        ])
        self.assertEqual(rows[3][0].start, INTAKE)
        self.assertEqual(rows[3][0].hours, 8.0)
        weeks = {row.iso_week: row for row in result.overload_weeks}
        self.assertEqual(weeks["2026-W02"].capacity_hours, 0.0)
        self.assertGreater(weeks["2026-W02"].demand_hours, 0.0)

    def test_zero_minutes_does_not_need_capacity(self) -> None:
        result = _plan(
            [_task(title="Marker", est_minutes=0)],
            hours_per_week=0,
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.rows[0].hours, 0.0)
        self.assertEqual(result.overload_weeks, ())

    def test_negative_capacity_is_rejected(self) -> None:
        for hours in (-1, -0.5, -24):
            with self.subTest(hours=hours):
                with self.assertRaises(PlannerError):
                    _plan([], hours_per_week=hours)
        with self.assertRaises(PlannerError):
            _plan([], fixed_commitments=[{"date": INTAKE, "hours": -2}])
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                with self.assertRaises(PlannerError):
                    _plan([], hours_per_week=bad)


class BlockedIntakeTests(unittest.TestCase):
    def test_intake_day_is_closed_and_later_days_are_open(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Write", est_minutes=480),
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    sprint_days=1,
                    est_minutes=480,
                ),
                _task(
                    id=3,
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=30,
                ),
                _task(
                    id=4,
                    title="Weekly",
                    type="recurring",
                    recur="weekly",
                    est_minutes=30,
                ),
            ],
            blocked_dates=[INTAKE],
            horizon_end="2026-01-19",
        )
        rows = _by_id(result)
        # The sprint takes the first open day. Work follows it, and the daily
        # reservation on that next day splits the 8h task across two dates.
        self.assertEqual(rows[2][0].start, "2026-01-06")
        self.assertEqual(rows[2][0].end, "2026-01-06")
        self.assertEqual(rows[1][0].start, "2026-01-07")
        self.assertEqual(rows[1][0].end, "2026-01-08")
        self.assertEqual(rows[1][0].hours, 8.0)
        self.assertEqual(_dates(result, 3)[0], "2026-01-06")
        self.assertNotIn(INTAKE, _dates(result, 3))
        # weekly is anchored on the intake Monday, so that occurrence is omitted.
        self.assertEqual(_dates(result, 4), ["2026-01-12", "2026-01-19"])
        self.assertTrue(all(row.start > INTAKE for row in result.rows))

    def test_blocked_intake_that_is_also_the_horizon_schedules_nothing(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Write", est_minutes=60),
                _task(
                    id=2,
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=30,
                ),
                _task(id=3, title="Build", type="sprint", sprint_days=1, est_minutes=480),
            ],
            blocked_dates=[INTAKE],
            horizon_end=INTAKE,
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "insufficient capacity before horizon")
        self.assertEqual(reasons[2], "no occurrence in horizon")
        self.assertEqual(reasons[3], "no feasible window before horizon")


class AllDatesBlockedTests(unittest.TestCase):
    def test_nothing_is_placed_and_a_commitment_still_counts(self) -> None:
        horizon = "2026-01-09"
        blocked = []
        cursor = date.fromisoformat(INTAKE)
        end = date.fromisoformat(horizon)
        while cursor <= end:
            blocked.append(cursor.isoformat())
            cursor += timedelta(days=1)
        result = _plan(
            [
                _task(id=1, title="Write", est_minutes=120),
                _task(
                    id=2,
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=60,
                ),
                _task(id=3, title="Build", type="sprint", sprint_days=2, est_minutes=960),
                _task(id=4, title="Outline", type="planning", est_minutes=60),
            ],
            blocked_dates=blocked,
            fixed_commitments=[{"date": INTAKE, "hours": 50}],
            horizon_end=horizon,
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "insufficient capacity before horizon")
        self.assertEqual(reasons[4], "insufficient capacity before horizon")
        self.assertEqual(reasons[2], "no occurrence in horizon")
        self.assertEqual(reasons[3], "no feasible window before horizon")
        self.assertEqual(result.overload_weeks[0].iso_week, "2026-W02")
        self.assertEqual(result.overload_weeks[0].demand_hours, 50.0)
        self.assertEqual(result.overload_weeks[0].capacity_hours, 40.0)


class LeapAndIsoWeekTests(unittest.TestCase):
    def test_leap_day_is_an_ordinary_day_inside_a_sprint(self) -> None:
        leap = _plan(
            [_task(title="Leap", type="sprint", sprint_days=33, est_minutes=None)],
            intake_date="2024-02-01",
            horizon_end="2024-03-15",
        )
        self.assertEqual(leap.rows[0].start, "2024-02-01")
        self.assertEqual(leap.rows[0].end, "2024-03-04")
        self.assertEqual(leap.rows[0].hours, 264.0)
        plain = _plan(
            [_task(title="Plain", type="sprint", sprint_days=33, est_minutes=None)],
            intake_date="2023-02-01",
            horizon_end="2023-03-15",
        )
        self.assertEqual(plain.rows[0].end, "2023-03-05")
        self.assertEqual(plain.rows[0].hours, 264.0)

    def test_monthly_from_a_leap_day_clamps_then_returns(self) -> None:
        result = _plan(
            [
                _task(
                    title="Anniversary",
                    type="recurring",
                    recur="every 12 months on day 29",
                    est_minutes=60,
                )
            ],
            intake_date="2024-02-29",
            horizon_end="2028-02-29",
        )
        self.assertEqual(
            [row.start for row in result.rows],
            [
                "2024-02-29",
                "2025-02-28",
                "2026-02-28",
                "2027-02-28",
                "2028-02-29",
            ],
        )

    def test_leap_day_commitment_uses_its_iso_week(self) -> None:
        result = plan(
            [],
            intake_date="2024-02-26",
            horizon_end="2024-03-03",
            hours_per_week=40,
            fixed_commitments=[{"date": "2024-02-29", "hours": 50}],
        )
        self.assertEqual(len(result.overload_weeks), 1)
        self.assertEqual(result.overload_weeks[0].iso_week, "2024-W09")
        self.assertEqual(result.overload_weeks[0].demand_hours, 50.0)

    def test_year_boundary_week_is_the_iso_week(self) -> None:
        # 2024-12-30 through 2025-01-05 is Monday–Sunday of 2025-W01.
        boundary = _plan(
            [
                _task(
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=480,
                )
            ],
            intake_date="2024-12-30",
            horizon_end="2025-01-05",
        )
        self.assertEqual(
            [row.start for row in boundary.rows],
            [
                "2024-12-30",
                "2024-12-31",
                "2025-01-01",
                "2025-01-02",
                "2025-01-03",
                "2025-01-04",
                "2025-01-05",
            ],
        )
        self.assertEqual(
            [row.iso_week for row in boundary.overload_weeks],
            ["2025-W01"],
        )
        self.assertEqual(boundary.overload_weeks[0].demand_hours, 56.0)

        # 2020-12-28 through 2021-01-03 is 2020-W53, which crosses the calendar year.
        week_53 = plan(
            [],
            intake_date="2020-12-28",
            horizon_end="2021-01-10",
            hours_per_week=40,
            fixed_commitments=[{"week": "2020-W53", "hours": 48}],
        )
        self.assertEqual(week_53.overload_weeks[0].iso_week, "2020-W53")
        self.assertEqual(week_53.overload_weeks[0].demand_hours, 48.0)

        spilled = plan(
            [_task(est_minutes=960)],
            intake_date="2021-01-01",
            horizon_end="2021-01-10",
            hours_per_week=40,
            goal_rank=[1],
            fixed_commitments=[{"week": "2020-W53", "hours": 32}],
        )
        self.assertEqual(spilled.rows[0].start, "2021-01-01")
        self.assertEqual(spilled.rows[0].end, "2021-01-04")
        self.assertEqual(spilled.rows[0].hours, 16.0)
        self.assertEqual(spilled.overload_weeks, ())


class SprintLengthExtremeTests(unittest.TestCase):
    def test_sprint_days_one_and_thirty_three(self) -> None:
        short = _plan(
            [_task(title="One", type="sprint", sprint_days=1, est_minutes=None)],
            horizon_end=WEEK_END,
        )
        self.assertEqual(short.rows[0].start, INTAKE)
        self.assertEqual(short.rows[0].end, INTAKE)
        self.assertEqual(short.rows[0].hours, 8.0)

        long = _plan(
            [_task(title="Long", type="sprint", sprint_days=33, est_minutes=None)],
            horizon_end="2026-03-31",
        )
        self.assertEqual(long.rows[0].start, INTAKE)
        self.assertEqual(long.rows[0].end, "2026-02-06")
        self.assertEqual(long.rows[0].hours, 264.0)
        self.assertGreater(long.overload_weeks[0].demand_hours, 40.0)

        exact = _plan(
            [_task(title="Exact", type="sprint", sprint_days=33, est_minutes=None)],
            horizon_end="2026-02-06",
        )
        self.assertEqual(exact.rows[0].end, "2026-02-06")
        short_horizon = _plan(
            [_task(title="Tight", type="sprint", sprint_days=33, est_minutes=None)],
            horizon_end="2026-02-05",
        )
        self.assertEqual(short_horizon.rows, ())
        self.assertEqual(
            short_horizon.unscheduled[0].reason,
            "no feasible window before horizon",
        )

    def test_a_blocked_day_inside_a_33_day_sprint_is_skipped(self) -> None:
        result = _plan(
            [_task(title="Long", type="sprint", sprint_days=33, est_minutes=None)],
            blocked_dates=["2026-01-06"],
            horizon_end="2026-03-31",
        )
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.rows[0].end, "2026-02-07")
        self.assertEqual(result.rows[0].hours, 264.0)


class CompetingSprintTests(unittest.TestCase):
    def test_five_sprints_share_days_two_at_a_time(self) -> None:
        tasks = [
            _task(
                id=task_id,
                title=f"Sprint {task_id}",
                type="sprint",
                sprint_days=5,
                est_minutes=5 * 480,
            )
            for task_id in (1, 2, 3, 4, 5)
        ]
        result = _plan(tasks, horizon_end="2026-02-15")
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[3][0].start, "2026-01-10")
        self.assertEqual(rows[4][0].start, "2026-01-10")
        self.assertEqual(rows[5][0].start, "2026-01-15")
        self.assertEqual(rows[5][0].end, "2026-01-19")
        coverage = _sprint_days(result)
        self.assertTrue(coverage)
        self.assertTrue(all(count <= 2 for count in coverage.values()))
        self.assertEqual(coverage[date(2026, 1, 5)], 2)
        self.assertEqual(coverage[date(2026, 1, 10)], 2)
        self.assertEqual(coverage[date(2026, 1, 15)], 1)

    def test_a_shorter_third_sprint_starts_after_the_pair(self) -> None:
        tasks = [
            _task(id=1, title="Long A", type="sprint", sprint_days=10, est_minutes=10 * 480),
            _task(id=2, title="Long B", type="sprint", sprint_days=10, est_minutes=10 * 480),
            _task(id=3, title="Short", type="sprint", sprint_days=3, est_minutes=3 * 480),
        ]
        result = _plan(tasks, horizon_end="2026-02-15")
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].end, "2026-01-14")
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[3][0].start, "2026-01-15")
        self.assertEqual(rows[3][0].end, "2026-01-17")
        coverage = _sprint_days(result)
        self.assertTrue(all(count <= 2 for count in coverage.values()))
        self.assertEqual(coverage[date(2026, 1, 14)], 2)
        self.assertEqual(coverage[date(2026, 1, 15)], 1)


class LinkedPlanningTests(unittest.TestCase):
    def test_one_planning_task_gates_three_sprints(self) -> None:
        tasks = [
            _task(id=1, title="Outline", type="planning", est_minutes=480),
        ]
        for task_id in (2, 3, 4):
            tasks.append(
                _task(
                    id=task_id,
                    title=f"Sprint {task_id}",
                    type="sprint",
                    parent_id=1,
                    sprint_days=4,
                    est_minutes=4 * 480,
                )
            )
        result = _plan(tasks, horizon_end="2026-01-31")
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[3][0].start, "2026-01-10")
        self.assertEqual(rows[4][0].start, "2026-01-14")
        self.assertEqual(rows[4][0].end, "2026-01-17")
        self.assertTrue(all(rows[1][-1].end < rows[task_id][0].start for task_id in (2, 3, 4)))
        coverage = _sprint_days(result)
        self.assertTrue(all(count <= 2 for count in coverage.values()))
        self.assertNotIn(date(2026, 1, 5), coverage)

    def test_one_planning_task_gates_a_parent_sprint_and_a_child_sprint(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Outline",
                    type="planning",
                    parent_id=2,
                    est_minutes=480,
                ),
                _task(
                    id=2,
                    title="Parent sprint",
                    type="sprint",
                    sprint_days=2,
                    est_minutes=960,
                ),
                _task(
                    id=3,
                    title="Child sprint",
                    type="sprint",
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[3][0].start, "2026-01-10")
        self.assertEqual(rows[2][0].end, "2026-01-11")
        self.assertEqual(rows[3][0].end, "2026-01-11")

    def test_an_unscheduled_planning_task_blocks_every_linked_sprint(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Outline", type="planning", est_minutes=60),
                _task(
                    id=2,
                    title="One",
                    type="sprint",
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
                _task(
                    id=3,
                    title="Two",
                    type="sprint",
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ],
            hours_per_week=0,
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "insufficient capacity before horizon")
        self.assertEqual(reasons[2], "planning task 1 was not scheduled")
        self.assertEqual(reasons[3], "planning task 1 was not scheduled")

    def test_only_the_missing_planning_task_is_named(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Huge", type="planning", est_minutes=100 * 480, session_hours=9),
                _task(
                    id=2,
                    title="Checklist",
                    type="planning",
                    parent_id=3,
                    est_minutes=60,
                ),
                _task(
                    id=3,
                    title="Build",
                    type="sprint",
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ],
            horizon_end="2026-01-18",
        )
        rows = _by_id(result)
        self.assertIn(2, rows)
        self.assertNotIn(3, rows)
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "session_hours out of range")
        self.assertEqual(reasons[3], "planning task 1 was not scheduled")


class ParentLinkTests(unittest.TestCase):
    def test_circular_parents_do_not_prevent_scheduling(self) -> None:
        cycle = _plan(
            [
                _task(id=1, title="A", parent_id=2, est_minutes=480),
                _task(id=2, title="B", parent_id=1, est_minutes=480),
            ],
            hours_per_week=8,
            horizon_end="2026-01-25",
        )
        rows = _by_id(cycle)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[2][0].start, "2026-01-12")
        self.assertEqual(cycle.unscheduled, ())

        triangle = _plan(
            [
                _task(id=3, title="C", parent_id=1, est_minutes=480),
                _task(id=1, title="A", parent_id=2, est_minutes=480),
                _task(id=2, title="B", parent_id=3, est_minutes=480),
            ],
            hours_per_week=8,
            horizon_end="2026-02-01",
        )
        rows = _by_id(triangle)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[2][0].start, "2026-01-12")
        self.assertEqual(rows[3][0].start, "2026-01-19")

    def test_a_sprint_and_its_planning_task_can_point_at_each_other(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Outline", type="planning", parent_id=2, est_minutes=480),
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[2][0].end, "2026-01-11")

    def test_missing_parent_does_not_gate_a_sprint(self) -> None:
        result = _plan(
            [
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    parent_id=999,
                    sprint_days=1,
                    est_minutes=480,
                ),
                _task(id=3, title="Outline", type="planning", parent_id=404, est_minutes=60),
                _task(id=4, title="Rest", type="habit-reserved"),
                _task(
                    id=5,
                    title="After rest",
                    type="sprint",
                    parent_id=4,
                    sprint_days=1,
                    est_minutes=480,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[3][0].start, INTAKE)
        self.assertEqual(rows[5][0].start, INTAKE)
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons, {4: "out of scope"})

    def test_a_sprint_that_names_itself_still_schedules(self) -> None:
        result = _plan(
            [
                _task(
                    id=8,
                    title="Loop",
                    type="sprint",
                    parent_id=8,
                    sprint_days=1,
                    est_minutes=480,
                )
            ]
        )
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.unscheduled, ())


class DeadlineBeforeIntakeTests(unittest.TestCase):
    def test_a_passed_deadline_still_places_and_sorts_first(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Later", est_minutes=480, deadline="2026-06-01"),
                _task(id=2, title="Already due", est_minutes=480, deadline="2025-12-01"),
            ],
            hours_per_week=8,
            horizon_end="2026-01-25",
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[2][0].notes, "missed deadline")
        self.assertEqual(rows[1][0].start, "2026-01-12")
        self.assertEqual(rows[1][0].notes, "")

    def test_earlier_passed_deadline_wins_the_tie(self) -> None:
        result = _plan(
            [
                _task(id=4, title="November", est_minutes=480, deadline="2025-11-01"),
                _task(id=5, title="February", est_minutes=480, deadline="2025-02-01"),
            ],
            hours_per_week=8,
            horizon_end="2026-01-25",
        )
        rows = _by_id(result)
        self.assertEqual(rows[5][0].start, INTAKE)
        self.assertEqual(rows[4][0].start, "2026-01-12")
        self.assertTrue(all(row.notes == "missed deadline" for row in result.rows))

    def test_a_passed_deadline_does_not_change_an_unscheduled_reason(self) -> None:
        result = _plan(
            [_task(title="Huge", est_minutes=100 * 480, deadline="2020-01-01")],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        self.assertEqual(
            result.unscheduled[0].reason,
            "insufficient capacity before horizon",
        )


class MonthDay31Tests(unittest.TestCase):
    def test_day_31_clamps_in_short_months(self) -> None:
        leap = _plan(
            [
                _task(
                    title="Month end",
                    type="recurring",
                    recur="monthly on day 31",
                    est_minutes=60,
                )
            ],
            intake_date="2024-01-31",
            horizon_end="2024-06-30",
        )
        self.assertEqual(
            [row.start for row in leap.rows],
            [
                "2024-01-31",
                "2024-02-29",
                "2024-03-31",
                "2024-04-30",
                "2024-05-31",
                "2024-06-30",
            ],
        )
        plain = _plan(
            [
                _task(
                    title="Month end",
                    type="recurring",
                    recur="every 1 months on day 31",
                    est_minutes=60,
                )
            ],
            intake_date="2023-01-31",
            horizon_end="2023-04-30",
        )
        self.assertEqual(
            [row.start for row in plain.rows],
            ["2023-01-31", "2023-02-28", "2023-03-31", "2023-04-30"],
        )

    def test_a_short_month_is_the_first_occurrence_when_intake_is_there(self) -> None:
        started = _plan(
            [
                _task(
                    title="Month end",
                    type="recurring",
                    recur="monthly on day 31",
                    est_minutes=60,
                )
            ],
            intake_date="2024-02-01",
            horizon_end="2024-05-31",
        )
        self.assertEqual(
            [row.start for row in started.rows],
            ["2024-02-29", "2024-03-31", "2024-04-30", "2024-05-31"],
        )
        too_early = _plan(
            [
                _task(
                    title="Month end",
                    type="recurring",
                    recur="monthly on day 31",
                    est_minutes=60,
                )
            ],
            intake_date="2023-02-01",
            horizon_end="2023-02-27",
        )
        self.assertEqual(too_early.rows, ())
        self.assertEqual(too_early.unscheduled[0].reason, "no occurrence in horizon")

    def test_a_real_day_before_intake_is_not_clamped_forward(self) -> None:
        result = _plan(
            [
                _task(
                    title="The 28th",
                    type="recurring",
                    recur="monthly on day 28",
                    est_minutes=30,
                )
            ],
            intake_date="2024-02-29",
            horizon_end="2024-04-28",
        )
        self.assertEqual(
            [row.start for row in result.rows],
            ["2024-03-28", "2024-04-28"],
        )


class LargerThanHorizonTests(unittest.TestCase):
    def test_work_and_sprints_that_cannot_finish_are_left_out(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Fits a day", est_minutes=480),
                _task(id=2, title="One minute over a day", est_minutes=481),
                _task(id=3, title="Hundred hours", est_minutes=100 * 60),
                _task(
                    id=4,
                    title="Too long",
                    type="sprint",
                    sprint_days=10,
                    est_minutes=10 * 480,
                ),
            ],
            horizon_end=INTAKE,
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[1][0].hours, 8.0)
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[2], "insufficient capacity before horizon")
        self.assertEqual(reasons[3], "insufficient capacity before horizon")
        self.assertEqual(reasons[4], "no feasible window before horizon")

    def test_recurrence_is_kept_when_the_minutes_exceed_capacity(self) -> None:
        result = _plan(
            [
                _task(
                    title="Heavy",
                    type="recurring",
                    recur="daily",
                    est_minutes=12 * 60,
                )
            ],
            horizon_end=WEEK_END,
            hours_per_week=40,
        )
        self.assertEqual(len(result.rows), 7)
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks[0].demand_hours, 84.0)
        self.assertEqual(result.overload_weeks[0].capacity_hours, 40.0)


class DeterminismTieTests(unittest.TestCase):
    def test_equal_rank_and_deadline_break_by_task_id(self) -> None:
        tasks = [
            _task(id=30, title="Thirty", est_minutes=480, deadline="2026-03-01"),
            _task(id=10, title="Ten", est_minutes=480, deadline="2026-03-01"),
            _task(id=20, title="Twenty", est_minutes=480, deadline="2026-03-01"),
        ]
        kwargs = {"hours_per_week": 8, "horizon_end": "2026-02-01", "goal_rank": [1]}
        expected = _plan(tasks, **kwargs)
        rows = _by_id(expected)
        self.assertEqual(rows[10][0].start, INTAKE)
        self.assertEqual(rows[20][0].start, "2026-01-12")
        self.assertEqual(rows[30][0].start, "2026-01-19")

        reversed_tasks = list(reversed(tasks))
        self.assertEqual(_plan(reversed_tasks, **kwargs).to_dict(), expected.to_dict())
        shuffled = list(tasks)
        random.Random(1).shuffle(shuffled)
        self.assertEqual(_plan(shuffled, **kwargs).to_dict(), expected.to_dict())

    def test_missing_deadlines_tie_by_task_id(self) -> None:
        tasks = [
            _task(id=7, title="Seven", est_minutes=480),
            _task(id=2, title="Two", est_minutes=480),
            _task(id=9, title="Nine", goal_id=2, est_minutes=480, deadline="2026-01-05"),
        ]
        kwargs = {"hours_per_week": 8, "horizon_end": "2026-02-01", "goal_rank": [1]}
        expected = _plan(tasks, **kwargs)
        rows = _by_id(expected)
        # Goal 1 is listed, so 7 and 2 come before unlisted goal 2 even though 9 is due.
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[7][0].start, "2026-01-12")
        self.assertEqual(rows[9][0].start, "2026-01-19")
        self.assertEqual(rows[9][0].notes, "missed deadline")
        shuffled = list(tasks)
        random.Random(2).shuffle(shuffled)
        self.assertEqual(_plan(shuffled, **kwargs).to_dict(), expected.to_dict())

    def test_recurring_rows_on_one_day_stay_in_id_order(self) -> None:
        tasks = [
            _task(id=5, title="Later", type="recurring", recur="daily", est_minutes=15),
            _task(id=1, title="Earlier", type="recurring", recur="daily", est_minutes=15),
        ]
        kwargs = {"horizon_end": "2026-01-07"}
        expected = _plan(tasks, **kwargs)
        self.assertEqual(
            [(row.task_id, row.start) for row in expected.rows],
            [
                (1, "2026-01-05"),
                (5, "2026-01-05"),
                (1, "2026-01-06"),
                (5, "2026-01-06"),
                (1, "2026-01-07"),
                (5, "2026-01-07"),
            ],
        )
        self.assertEqual(
            _plan(list(reversed(tasks)), **kwargs).to_dict(),
            expected.to_dict(),
        )


if __name__ == "__main__":
    unittest.main()
