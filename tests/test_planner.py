"""Synthetic schedules for the yearly planner. No personal notes."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from core.planner import PlannerError, plan, plan_payload
from core.tasks import Store

ROOT = Path(__file__).resolve().parents[1]
INTAKE = "2026-01-05"  # Monday, ISO week 2026-W02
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


def _sprint_coverage(result, blocked: set[date] | None = None) -> dict[date, int]:
    """Occupied sprint days. Blocked dates inside a span are not occupied."""

    closed = blocked or set()
    counts: dict[date, int] = {}
    for row in result.rows:
        if row.type != "sprint":
            continue
        cursor = date.fromisoformat(row.start)
        end = date.fromisoformat(row.end)
        while cursor <= end:
            if cursor not in closed:
                counts[cursor] = counts.get(cursor, 0) + 1
            cursor += timedelta(days=1)
    return counts


class RecurringTests(unittest.TestCase):
    def test_weekly_reservation_is_carved_out_of_capacity(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Review",
                    type="recurring",
                    recur="weekly",
                    est_minutes=120,
                ),
                _task(id=2, title="Draft", type="work", est_minutes=480),
            ],
            horizon_end=WEEK_END,
        )
        rows = _by_id(result)
        self.assertEqual(len(rows[1]), 1)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[1][0].end, INTAKE)
        self.assertEqual(rows[1][0].hours, 2.0)
        self.assertEqual(rows[1][0].notes, "")
        # 8h of work no longer fits in Monday's remaining 6h, so it spills.
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[2][0].end, "2026-01-06")
        self.assertEqual(rows[2][0].hours, 8.0)
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks, ())

    def test_supported_recur_forms(self) -> None:
        cases = {
            "daily": (
                "2026-01-07",
                ["2026-01-05", "2026-01-06", "2026-01-07"],
            ),
            "every 1 day": (
                "2026-01-07",
                ["2026-01-05", "2026-01-06", "2026-01-07"],
            ),
            "weekdays": (
                "2026-01-11",
                ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"],
            ),
            "mon-fri": (
                "2026-01-11",
                ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"],
            ),
            "monday-friday": (
                "2026-01-11",
                ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"],
            ),
            "every 3 days": (
                "2026-01-14",
                ["2026-01-05", "2026-01-08", "2026-01-11", "2026-01-14"],
            ),
            "weekly": ("2026-01-18", ["2026-01-05", "2026-01-12"]),
            "every 2 weeks": ("2026-01-21", ["2026-01-05", "2026-01-19"]),
            "biweekly": ("2026-01-21", ["2026-01-05", "2026-01-19"]),
        }
        for text, (horizon, expected) in cases.items():
            with self.subTest(recur=text):
                result = _plan(
                    [
                        _task(
                            title=text,
                            type="recurring",
                            recur=text,
                            est_minutes=60,
                        )
                    ],
                    horizon_end=horizon,
                )
                self.assertEqual([row.start for row in result.rows], expected)
                self.assertTrue(all(row.start == row.end for row in result.rows))
                self.assertTrue(all(row.hours == 1.0 for row in result.rows))

    def test_weekday_and_month_anchors(self) -> None:
        weekly = _plan(
            [
                _task(
                    title="Monday block",
                    type="recurring",
                    recur="weekly on monday",
                    est_minutes=60,
                )
            ],
            intake_date="2026-01-07",
            horizon_end="2026-01-20",
        )
        self.assertEqual(
            [row.start for row in weekly.rows],
            ["2026-01-12", "2026-01-19"],
        )
        named = _plan(
            [
                _task(
                    title="Friday block",
                    type="recurring",
                    recur="Every 2 Weeks on Fri.",
                    est_minutes=60,
                )
            ],
            horizon_end="2026-02-06",
        )
        self.assertEqual(
            [row.start for row in named.rows],
            ["2026-01-09", "2026-01-23", "2026-02-06"],
        )
        monthly = _plan(
            [
                _task(
                    title="Month end",
                    type="recurring",
                    recur="monthly on day 31",
                    est_minutes=60,
                )
            ],
            intake_date="2026-01-31",
            horizon_end="2026-04-30",
            goal_rank=[],
        )
        self.assertEqual(
            [row.start for row in monthly.rows],
            ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"],
        )
        stepped = _plan(
            [
                _task(
                    title="Every other month",
                    type="recurring",
                    recur="every 2 months",
                    est_minutes=30,
                )
            ],
            intake_date="2026-01-31",
            horizon_end="2026-05-31",
        )
        self.assertEqual(
            [row.start for row in stepped.rows],
            ["2026-01-31", "2026-03-31", "2026-05-31"],
        )
        self.assertEqual(stepped.rows[0].hours, 0.5)

    def test_blocked_occurrence_is_omitted(self) -> None:
        result = _plan(
            [
                _task(
                    title="Daily drill",
                    type="recurring",
                    recur="daily",
                    est_minutes=60,
                )
            ],
            blocked_dates=["2026-01-05", "2026-01-07"],
            horizon_end="2026-01-08",
        )
        self.assertEqual(
            [row.start for row in result.rows],
            ["2026-01-06", "2026-01-08"],
        )
        self.assertEqual(result.overload_weeks, ())

    def test_unsupported_and_missing_recur_are_reported(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Yearly", type="recurring", recur="yearly", est_minutes=60),
                _task(id=2, title="Blank", type="recurring", recur="  ", est_minutes=60),
                _task(id=3, title="Zero", type="recurring", recur="every 0 days", est_minutes=60),
                _task(
                    id=4,
                    title="Bad day",
                    type="recurring",
                    recur="weekly on funday",
                    est_minutes=60,
                ),
                _task(id=5, title="No rule", type="recurring", recur=None, est_minutes=60),
            ],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "unsupported recur: yearly")
        self.assertEqual(reasons[2], "missing recur")
        self.assertEqual(reasons[3], "unsupported recur: every 0 days")
        self.assertEqual(reasons[4], "unsupported recur: weekly on funday")
        self.assertEqual(reasons[5], "missing recur")

    def test_recurring_without_an_estimate_is_reported(self) -> None:
        result = _plan(
            [_task(title="Mystery", type="recurring", recur="weekly", est_minutes=None)],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        self.assertEqual(result.unscheduled[0].reason, "no estimate")


class PlanningBeforeSprintTests(unittest.TestCase):
    def test_parent_planning_task_finishes_first(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Outline", type="planning", est_minutes=480),
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    parent_id=1,
                    sprint_days=3,
                    est_minutes=3 * 480,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(len(rows[1]), 5)
        self.assertTrue(all(row.hours == 1.5 for row in rows[1]))
        self.assertLess(rows[1][-1].end, rows[2][0].start)
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[2][0].end, "2026-01-12")
        self.assertEqual(rows[2][0].hours, 24.0)

    def test_child_planning_task_also_gates_the_sprint(self) -> None:
        result = _plan(
            [
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    sprint_days=2,
                    est_minutes=960,
                ),
                _task(
                    id=1,
                    title="Outline",
                    type="planning",
                    parent_id=2,
                    est_minutes=480,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[2][0].end, "2026-01-11")

    def test_sprint_waits_for_the_later_linked_planning_task(self) -> None:
        # Goal 2 outranks goal 1. Both planning spans share the open days.
        # The sprint starts the day after the later of the two ends.
        result = _plan(
            [
                _task(
                    id=1,
                    title="Parent plan",
                    type="planning",
                    goal_id=1,
                    est_minutes=480,
                ),
                _task(
                    id=2,
                    title="Child plan",
                    type="planning",
                    goal_id=2,
                    parent_id=3,
                    est_minutes=480,
                ),
                _task(
                    id=3,
                    title="Build",
                    type="sprint",
                    goal_id=1,
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ],
            goal_rank=[2, 1],
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[2][-1].end, "2026-01-09")
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[3][0].start, "2026-01-10")
        self.assertEqual(rows[3][0].end, "2026-01-11")

    def test_better_ranked_sprint_still_waits_for_planning(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Outline",
                    type="planning",
                    goal_id=2,
                    est_minutes=480,
                ),
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    goal_id=1,
                    parent_id=1,
                    sprint_days=2,
                    est_minutes=960,
                    deadline="2026-01-05",
                ),
            ],
            goal_rank=[1, 2],
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(rows[1][-1].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        self.assertEqual(rows[2][0].notes, "missed deadline")

    def test_unscheduled_planning_blocks_its_sprint(self) -> None:
        result = _plan(
            [
                _task(id=4, title="Outline", type="planning", est_minutes=480),
                _task(
                    id=7,
                    title="Build",
                    type="sprint",
                    parent_id=4,
                    sprint_days=2,
                    est_minutes=960,
                ),
            ],
            hours_per_week=0,
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows, ())
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[4], "insufficient capacity before horizon")
        self.assertEqual(reasons[7], "planning task 4 was not scheduled")

    def test_work_parent_does_not_gate_a_sprint(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Notes", type="work", est_minutes=480),
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    parent_id=1,
                    sprint_days=1,
                    est_minutes=480,
                ),
            ]
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, INTAKE)
        # The sprint already took Monday's 8h, so the work moves to Tuesday.
        self.assertEqual(rows[1][0].start, "2026-01-06")


class OverlapTests(unittest.TestCase):
    def _sprints(self) -> list[dict[str, object]]:
        return [
            _task(
                id=task_id,
                title=f"Sprint {task_id}",
                type="sprint",
                sprint_days=5,
                est_minutes=5 * 480,
            )
            for task_id in (1, 2, 3)
        ]

    def test_third_sprint_starts_after_the_overlap_cap(self) -> None:
        result = _plan(self._sprints(), horizon_end="2026-01-31")
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].end, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[2][0].end, "2026-01-09")
        self.assertEqual(rows[3][0].start, "2026-01-10")
        self.assertEqual(rows[3][0].end, "2026-01-14")
        coverage = _sprint_coverage(result)
        self.assertTrue(coverage)
        self.assertTrue(all(count <= 2 for count in coverage.values()))
        self.assertEqual(coverage[date(2026, 1, 5)], 2)
        self.assertEqual(coverage[date(2026, 1, 9)], 2)
        self.assertEqual(coverage[date(2026, 1, 10)], 1)
        self.assertNotIn(3, {row.task_id for row in result.unscheduled})

    def test_goal_rank_decides_which_sprints_overlap(self) -> None:
        tasks = self._sprints()
        tasks[2]["goal_id"] = 2
        result = _plan(tasks, goal_rank=[2, 1], horizon_end="2026-01-31")
        rows = _by_id(result)
        self.assertEqual(rows[3][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[2][0].start, "2026-01-10")
        coverage = _sprint_coverage(result)
        self.assertTrue(all(count <= 2 for count in coverage.values()))
        self.assertEqual(coverage[date(2026, 1, 5)], 2)


class PriorityDeadlineTests(unittest.TestCase):
    def test_goal_rank_beats_an_earlier_deadline(self) -> None:
        result = _plan(
            [
                _task(id=1, goal_id=1, title="Ranked", est_minutes=480, deadline="2026-12-01"),
                _task(id=2, goal_id=2, title="Urgent", est_minutes=480, deadline="2026-01-05"),
            ],
            goal_rank=[1],
            hours_per_week=8,
            horizon_end="2026-01-18",
        )
        rows = _by_id(result)
        self.assertEqual(rows[1][0].start, "2026-01-05")
        self.assertEqual(rows[1][0].notes, "")
        self.assertEqual(rows[2][0].start, "2026-01-12")
        self.assertEqual(rows[2][0].notes, "missed deadline")

    def test_earlier_deadline_beats_smaller_id(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Later", est_minutes=480, deadline="2026-02-01"),
                _task(id=2, title="Sooner", est_minutes=480, deadline="2026-01-06"),
            ],
            hours_per_week=8,
            horizon_end="2026-01-18",
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[2][0].notes, "")
        self.assertEqual(rows[1][0].start, "2026-01-12")
        self.assertEqual(rows[1][0].end, "2026-01-12")
        self.assertEqual(rows[1][0].notes, "")

    def test_tie_break_is_task_id(self) -> None:
        result = _plan(
            [
                _task(id=5, title="Five", est_minutes=480),
                _task(id=2, title="Two", est_minutes=480),
            ],
            hours_per_week=8,
            horizon_end="2026-01-18",
        )
        rows = _by_id(result)
        self.assertEqual(rows[2][0].start, "2026-01-05")
        self.assertEqual(rows[5][0].start, "2026-01-12")

    def test_deadline_map_overrides_the_task_field(self) -> None:
        result = _plan(
            [_task(id=4, title="Dated", est_minutes=60, deadline="2026-02-01")],
            deadlines={4: "2026-01-04"},
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.rows[0].notes, "missed deadline")

    def test_ending_on_the_deadline_is_not_missed(self) -> None:
        on_time = _plan(
            [_task(est_minutes=480, deadline=INTAKE)],
            horizon_end=WEEK_END,
        )
        late = _plan(
            [_task(est_minutes=960, deadline=INTAKE)],
            horizon_end=WEEK_END,
        )
        self.assertEqual(on_time.rows[0].end, INTAKE)
        self.assertEqual(on_time.rows[0].notes, "")
        self.assertEqual(late.rows[0].start, INTAKE)
        self.assertEqual(late.rows[0].end, "2026-01-06")
        self.assertEqual(late.rows[0].notes, "missed deadline")
        self.assertEqual(late.rows[0].hours, 16.0)


class BlockedFixedCapacityTests(unittest.TestCase):
    def test_blocked_dates_are_skipped(self) -> None:
        work = _plan(
            [_task(id=1, title="Write", type="work", est_minutes=960)],
            blocked_dates=["2026-01-06"],
            horizon_end="2026-01-18",
        )
        # Monday 8h, Tuesday blocked, Wednesday 8h.
        self.assertEqual(work.rows[0].start, "2026-01-05")
        self.assertEqual(work.rows[0].end, "2026-01-07")
        self.assertEqual(work.rows[0].hours, 16.0)
        sprint = _plan(
            [
                _task(
                    id=2,
                    title="Build",
                    type="sprint",
                    sprint_days=3,
                    est_minutes=None,
                )
            ],
            blocked_dates=["2026-01-07"],
            horizon_end="2026-01-18",
        )
        # Occupies Mon, Tue, Thu. Wednesday sits inside the span and is skipped.
        self.assertEqual(sprint.rows[0].start, "2026-01-05")
        self.assertEqual(sprint.rows[0].end, "2026-01-08")
        self.assertEqual(sprint.rows[0].hours, 24.0)
        coverage = _sprint_coverage(sprint, {date(2026, 1, 7)})
        self.assertEqual(
            sorted(coverage),
            [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 8)],
        )

    def test_date_commitment_consumes_that_day(self) -> None:
        result = _plan(
            [_task(title="Write", est_minutes=480)],
            fixed_commitments=[{"date": "2026-01-05", "hours": 8, "label": "clinic"}],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows[0].start, "2026-01-06")
        self.assertEqual(result.rows[0].end, "2026-01-06")
        self.assertEqual(result.rows[0].hours, 8.0)
        self.assertEqual(result.overload_weeks, ())

    def test_week_commitment_reduces_the_pool(self) -> None:
        result = _plan(
            [_task(title="Write", est_minutes=960)],
            fixed_commitments=[{"week": "2026-W02", "hours": 32}],
            horizon_end="2026-01-18",
        )
        self.assertEqual(result.rows[0].start, "2026-01-05")
        self.assertEqual(result.rows[0].end, "2026-01-12")
        self.assertEqual(result.rows[0].hours, 16.0)
        self.assertEqual(result.overload_weeks, ())

    def test_commitment_outside_the_horizon_is_ignored(self) -> None:
        before = _plan(
            [_task(est_minutes=480)],
            intake_date="2026-01-07",
            fixed_commitments=[{"date": "2026-01-05", "hours": 40}],
            horizon_end="2026-01-18",
        )
        self.assertEqual(before.rows[0].start, "2026-01-07")
        later = _plan(
            [],
            fixed_commitments=[{"week": "2026-W10", "hours": 80}],
            horizon_end=WEEK_END,
        )
        self.assertEqual(later.overload_weeks, ())
        self.assertEqual(later.rows, ())

    def test_work_does_not_exceed_weekly_capacity(self) -> None:
        over = _plan(
            [_task(est_minutes=16 * 60)],
            hours_per_week=10,
            horizon_end=WEEK_END,
        )
        self.assertEqual(over.rows, ())
        self.assertEqual(over.unscheduled[0].reason, "insufficient capacity before horizon")
        self.assertEqual(over.overload_weeks, ())
        fitted = _plan(
            [_task(est_minutes=10 * 60)],
            hours_per_week=10,
            horizon_end=WEEK_END,
        )
        self.assertEqual(fitted.rows[0].start, "2026-01-05")
        self.assertEqual(fitted.rows[0].end, "2026-01-06")
        self.assertEqual(fitted.rows[0].hours, 10.0)
        self.assertEqual(fitted.overload_weeks, ())

    def test_partial_day_commitment_splits_hours(self) -> None:
        result = _plan(
            [_task(est_minutes=480)],
            fixed_commitments=[{"date": INTAKE, "hours": 1.5}],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.rows[0].end, "2026-01-06")
        self.assertEqual(result.rows[0].hours, 8.0)


class OverloadTests(unittest.TestCase):
    def test_demand_above_capacity_is_listed_and_equal_is_not(self) -> None:
        exact = _plan(
            [
                _task(
                    title="Weekdays",
                    type="recurring",
                    recur="weekdays",
                    est_minutes=480,
                )
            ],
            horizon_end=WEEK_END,
        )
        self.assertEqual(exact.overload_weeks, ())
        self.assertEqual(sum(row.hours for row in exact.rows), 40.0)
        over = _plan(
            [
                _task(
                    title="Daily",
                    type="recurring",
                    recur="daily",
                    est_minutes=480,
                )
            ],
            horizon_end="2026-01-18",
        )
        self.assertEqual(
            [row.to_dict() for row in over.overload_weeks],
            [
                {
                    "iso_week": "2026-W02",
                    "demand_hours": 56.0,
                    "capacity_hours": 40.0,
                },
                {
                    "iso_week": "2026-W03",
                    "demand_hours": 56.0,
                    "capacity_hours": 40.0,
                },
            ],
        )

    def test_fixed_commitment_and_sprint_can_overload_a_week(self) -> None:
        committed = _plan(
            [],
            fixed_commitments=[{"week": "2026-w02", "hours": 48}],
            horizon_end=WEEK_END,
        )
        self.assertEqual(committed.overload_weeks[0].iso_week, "2026-W02")
        self.assertEqual(committed.overload_weeks[0].demand_hours, 48.0)
        self.assertEqual(committed.overload_weeks[0].capacity_hours, 40.0)
        sprint = _plan(
            [_task(title="Long", type="sprint", sprint_days=6, est_minutes=None)],
            horizon_end=WEEK_END,
        )
        self.assertEqual(sprint.rows[0].start, "2026-01-05")
        self.assertEqual(sprint.rows[0].end, "2026-01-10")
        self.assertEqual(sprint.rows[0].hours, 48.0)
        self.assertEqual(sprint.overload_weeks[0].demand_hours, 48.0)
        self.assertEqual(sprint.overload_weeks[0].capacity_hours, 40.0)


class IntakeHorizonTests(unittest.TestCase):
    def test_nothing_starts_before_the_intake_date(self) -> None:
        tasks = [
            _task(
                id=1,
                title="Pinned",
                est_minutes=480,
                start="2020-01-01",
                end="2020-01-02",
            ),
            _task(
                id=2,
                title="Monday habit",
                type="recurring",
                recur="weekly on monday",
                est_minutes=60,
            ),
            _task(
                id=3,
                title="Build",
                type="sprint",
                sprint_days=2,
                est_minutes=960,
            ),
        ]
        result = _plan(tasks, intake_date="2026-01-07", horizon_end="2026-01-18")
        self.assertTrue(result.rows)
        self.assertTrue(all(row.start >= "2026-01-07" for row in result.rows))
        rows = _by_id(result)
        # The sprint takes Wednesday and Thursday, so the work task is Friday.
        self.assertEqual(rows[3][0].start, "2026-01-07")
        self.assertEqual(rows[3][0].end, "2026-01-08")
        self.assertEqual(rows[1][0].start, "2026-01-09")
        self.assertEqual(rows[2][0].start, "2026-01-12")

    def test_default_horizon_includes_a_leap_day_anniversary(self) -> None:
        result = plan(
            [
                _task(
                    title="Daily zero",
                    type="recurring",
                    recur="daily",
                    est_minutes=0,
                )
            ],
            intake_date="2024-02-29",
            goal_rank=[1],
            hours_per_week=40,
        )
        start = date(2024, 2, 29)
        end = date(2025, 2, 27)
        self.assertEqual(result.rows[0].start, start.isoformat())
        self.assertEqual(result.rows[-1].start, end.isoformat())
        self.assertEqual(len(result.rows), (end - start).days + 1)
        self.assertTrue(all(row.hours == 0.0 for row in result.rows))

    def test_horizon_day_itself_can_be_used(self) -> None:
        result = _plan(
            [_task(est_minutes=480)],
            horizon_end=INTAKE,
        )
        self.assertEqual(result.rows[0].start, INTAKE)
        self.assertEqual(result.rows[0].end, INTAKE)
        missing = _plan(
            [_task(est_minutes=960)],
            horizon_end=INTAKE,
        )
        self.assertEqual(missing.unscheduled[0].reason, "insufficient capacity before horizon")


class EstimateAndScopeTests(unittest.TestCase):
    def test_missing_estimates_use_the_spell(self) -> None:
        work = _plan(
            [_task(id=1, title="Loose end", type="work", est_minutes=None)],
            horizon_end="2026-01-31",
        )
        sprint = _plan(
            [_task(id=2, title="No match sprint", type="sprint", est_minutes=None)],
            horizon_end="2026-01-31",
        )
        self.assertEqual(work.rows[0].hours, 2.0)
        self.assertEqual(work.rows[0].start, INTAKE)
        self.assertEqual(sprint.rows[0].hours, 112.0)
        self.assertEqual(sprint.rows[0].start, INTAKE)
        self.assertEqual(sprint.rows[0].end, "2026-01-18")
        # The default sprint fills every day through the 18th, so work follows it.
        both = _plan(
            [
                _task(id=1, title="Loose end", type="work", est_minutes=None),
                _task(id=2, title="No match sprint", type="sprint", est_minutes=None),
            ],
            horizon_end="2026-01-31",
        )
        rows = _by_id(both)
        self.assertEqual(rows[2][0].end, "2026-01-18")
        self.assertEqual(rows[1][0].start, "2026-01-19")
        self.assertEqual(rows[1][0].hours, 2.0)
        matched = _plan(
            [
                _task(id=1, title="Loose end", type="work", est_minutes=None),
                _task(id=2, title="Hyphi market website", type="sprint", est_minutes=None),
            ],
            past_durations="Loose end: 45m\nHyphi market website sprint: 5d\n",
            horizon_end="2026-01-31",
        )
        rows = _by_id(matched)
        self.assertEqual(rows[1][0].hours, 0.75)
        self.assertEqual(rows[2][0].hours, 40.0)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[2][0].end, "2026-01-09")
        # Mon–Fri of that week are a full 40h sprint, so the 45m task is next week.
        self.assertEqual(rows[1][0].start, "2026-01-12")

    def test_explicit_sprint_length_is_eight_hours_per_day(self) -> None:
        result = _plan(
            [_task(title="Short", type="sprint", sprint_days=2, est_minutes=None)],
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows[0].hours, 16.0)
        self.assertEqual(result.rows[0].end, "2026-01-06")

    def test_explicit_minutes_are_not_replaced(self) -> None:
        result = _plan(
            [
                _task(
                    title="Quick edit",
                    type="sprint",
                    sprint_days=2,
                    est_minutes=60,
                )
            ],
            past_durations="Quick edit: 2h\n",
            horizon_end=WEEK_END,
        )
        self.assertEqual(result.rows[0].hours, 1.0)
        self.assertEqual(result.rows[0].end, "2026-01-06")

    def test_no_sprint_length_and_out_of_range(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Quick edit",
                    type="sprint",
                    est_minutes=100,
                    sprint_days=None,
                ),
                _task(id=2, title="Too long", type="sprint", sprint_days=34),
            ],
            past_durations="Quick edit: 2h\n",
            horizon_end=WEEK_END,
        )
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[1], "no sprint length")
        self.assertEqual(reasons[2], "sprint_days out of range")
        self.assertEqual(result.rows, ())

    def test_habit_reserved_is_reported_and_skipped(self) -> None:
        raw = _task(id=1, title="Loose end", type="work", est_minutes=None)
        result = _plan(
            [
                raw,
                _task(
                    id=2,
                    title="Meditate",
                    type="habit-reserved",
                    est_minutes=30,
                    status="done",
                ),
                _task(id=3, title="Nope", type="habit"),
                _task(id=4, title="Finished", type="work", est_minutes=60, status="dropped"),
            ],
            horizon_end=WEEK_END,
        )
        self.assertEqual([row.task_id for row in result.rows], [1, 4])
        self.assertEqual(result.rows[0].hours, 2.0)
        reasons = {row.task_id: row.reason for row in result.unscheduled}
        self.assertEqual(reasons[2], "out of scope")
        self.assertEqual(reasons[3], "unknown task type")
        self.assertEqual(raw, _task(id=1, title="Loose end", type="work", est_minutes=None))

    def test_store_is_read_only(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        category = store.create_category("Synth")
        goal = store.create_goal(category.id, "Ship the fixture")
        outline = store.create_task(
            "Outline",
            "planning",
            goal_id=goal.id,
            est_minutes=480,
        )
        build = store.create_task(
            "Build",
            "sprint",
            goal_id=goal.id,
            parent_id=outline.id,
            sprint_days=2,
            est_minutes=960,
        )
        before = (store.get_task(outline.id), store.get_task(build.id))
        result = plan(
            store,
            intake_date=INTAKE,
            horizon_end="2026-01-18",
            goal_rank=[goal.id],
            hours_per_week=40,
        )
        self.assertEqual((store.get_task(outline.id), store.get_task(build.id)), before)
        rows = _by_id(result)
        self.assertEqual(rows[outline.id][-1].end, "2026-01-09")
        self.assertEqual(rows[build.id][0].start, "2026-01-10")
        self.assertEqual(len(store.list_oplog()), 4)


class DeterminismTests(unittest.TestCase):
    def test_same_tasks_schedule_the_same_way(self) -> None:
        tasks = [
            _task(id=5, title="Five", goal_id=1, est_minutes=480, deadline="2026-02-01"),
            _task(
                id=2,
                title="Review",
                type="recurring",
                recur="weekly",
                est_minutes=120,
            ),
            _task(id=9, title="Nine", goal_id=2, est_minutes=480, deadline="2026-01-06"),
            _task(
                id=4,
                title="Build",
                type="sprint",
                goal_id=1,
                sprint_days=3,
                est_minutes=3 * 480,
                parent_id=8,
            ),
            _task(id=8, title="Outline", type="planning", goal_id=2, est_minutes=480),
            _task(id=3, title="Meditate", type="habit-reserved"),
        ]
        kwargs = {
            "goal_rank": [1, 2],
            "hours_per_week": 40,
            "horizon_end": "2026-01-25",
            "blocked_dates": ["2026-01-07"],
            "fixed_commitments": [{"date": "2026-01-08", "hours": 4}],
            "deadlines": {"5": "2026-01-20"},
        }
        expected = _plan(tasks, **kwargs).to_dict()
        self.assertEqual(_plan(tasks, **kwargs).to_dict(), expected)
        shuffled = list(tasks)
        random.Random(0).shuffle(shuffled)
        self.assertEqual(_plan(shuffled, **kwargs).to_dict(), expected)
        self.assertEqual(_plan(list(reversed(tasks)), **kwargs).to_dict(), expected)
        parsed = json.loads(_plan(tasks, **kwargs).to_json())
        self.assertEqual(parsed, expected)
        self.assertEqual(
            list(parsed),
            ["rows", "overload_weeks", "unscheduled"],
        )
        self.assertEqual(
            list(parsed["rows"][0]),
            [
                "task_id",
                "title",
                "type",
                "start",
                "end",
                "hours",
                "notes",
                "wait",
                "refs",
                "category_rank",
                "goal_rank",
                "depends_on",
            ],
        )


class PayloadAndCliTests(unittest.TestCase):
    def test_payload_matches_the_function_api(self) -> None:
        payload = {
            "intake_date": INTAKE,
            "horizon_end": WEEK_END,
            "goal_rank": [1],
            "deadlines": {"1": "2026-01-04"},
            "past_durations": "Loose end: 30m\n",
            "capacity": {
                "hours_per_week": 40,
                "blocked_dates": ["2026-01-06"],
                "fixed_commitments": [{"date": "2026-01-08", "hours": 2}],
            },
            "tasks": [
                {
                    "id": 1,
                    "title": "Loose end",
                    "type": "work",
                    "goal_id": 1,
                }
            ],
        }
        from_payload = plan_payload(payload)
        from_api = plan(
            payload["tasks"],
            intake_date=INTAKE,
            horizon_end=WEEK_END,
            goal_rank=[1],
            deadlines={"1": "2026-01-04"},
            past_durations="Loose end: 30m\n",
            hours_per_week=40,
            blocked_dates=["2026-01-06"],
            fixed_commitments=[{"date": "2026-01-08", "hours": 2}],
        )
        self.assertEqual(from_payload, from_api)
        self.assertEqual(from_payload.rows[0].hours, 0.5)
        self.assertEqual(from_payload.rows[0].start, INTAKE)
        self.assertEqual(from_payload.rows[0].notes, "missed deadline")
        # Tuesday is blocked, so a longer task would leave Monday; 30m fits Monday.
        self.assertEqual(from_payload.rows[0].end, INTAKE)

    def test_cli_prints_json(self) -> None:
        payload = {
            "intake_date": INTAKE,
            "horizon_end": WEEK_END,
            "goal_rank": [1],
            "capacity": {"hours_per_week": 40},
            "tasks": [
                {
                    "id": 1,
                    "title": "Loose end",
                    "type": "work",
                    "goal_id": 1,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "core.planner", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), plan_payload(payload).to_dict())

    def test_cli_errors(self) -> None:
        usage = subprocess.run(
            [sys.executable, "-m", "core.planner"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(usage.returncode, 2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{", encoding="utf-8")
            bad = subprocess.run(
                [sys.executable, "-m", "core.planner", str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("planner:", bad.stderr)
        with self.assertRaises(PlannerError):
            plan([], intake_date="2026-02-01", horizon_end="2026-01-01")


if __name__ == "__main__":
    unittest.main()
