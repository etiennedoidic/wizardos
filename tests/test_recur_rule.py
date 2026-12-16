"""Seasonal recur_rule. Synthetic dates only."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta, timezone

from core.plan_export import render_ics, schedule_plan
from core.planner import plan
from core.recur_rule import parse_recur_rule, season_on_days, season_sessions
from core.tasks import Store

INTAKE = date(2026, 1, 5)  # Monday
# Day before the anniversary. 365 days, three 90/30 cycles, 270 on-days.
HORIZON = date(2027, 1, 4)
RULE = {
    "season_days": 90,
    "break_days": 30,
    "per_week": [3, 4],
    "windows": [],
    "months": {},
}


def _counted_on_days(start: date, end: date, season: int = 90, break_days: int = 30) -> int:
    """Seasons that fit entirely, counted without the planner."""

    total = (end - start).days + 1
    cycle = season + break_days
    count = 0
    offset = 0
    while offset + season <= total:
        count += season
        offset += cycle
    return count


def _task(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 1,
        "title": "Season practice",
        "type": "recurring",
        "goal_id": 1,
        "est_minutes": 30,
        "recur_rule": RULE,
    }
    base.update(overrides)
    return base


class OnDayTests(unittest.TestCase):
    def test_a_plan_year_has_270_on_days(self) -> None:
        self.assertEqual((HORIZON - INTAKE).days + 1, 365)
        self.assertEqual(_counted_on_days(INTAKE, HORIZON), 270)
        rule = parse_recur_rule(RULE)
        on_days = season_on_days(rule, INTAKE, HORIZON)
        self.assertEqual(len(on_days), 270)
        self.assertEqual(on_days[0], INTAKE)
        self.assertEqual(on_days[89], INTAKE + timedelta(days=89))
        self.assertNotIn(INTAKE + timedelta(days=90), on_days)

    def test_a_leap_year_also_has_270_on_days(self) -> None:
        start = date(2028, 1, 1)
        end = date(2028, 12, 31)
        self.assertEqual((end - start).days + 1, 366)
        self.assertEqual(_counted_on_days(start, end), 270)
        self.assertEqual(len(season_on_days(parse_recur_rule(RULE), start, end)), 270)

    def test_a_season_that_does_not_fit_is_omitted(self) -> None:
        rule = parse_recur_rule(RULE)
        short = INTAKE + timedelta(days=88)
        self.assertEqual(season_on_days(rule, INTAKE, short), [])
        exact = INTAKE + timedelta(days=89)
        self.assertEqual(len(season_on_days(rule, INTAKE, exact)), 90)

    def test_sessions_use_the_weekly_maximum_and_skip_blocked_dates(self) -> None:
        rule = parse_recur_rule(RULE)
        horizon = INTAKE + timedelta(days=89)
        on_days = season_on_days(rule, INTAKE, horizon)
        sessions = season_sessions(rule, on_days, {INTAKE})
        first_week = [session.day for session in sessions if session.day.isocalendar().week == 2]
        self.assertEqual(
            first_week,
            [date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8), date(2026, 1, 9)],
        )
        self.assertNotIn(INTAKE, first_week)
        clear = [session.day for session in season_sessions(rule, on_days) if session.day < date(2026, 1, 12)]
        self.assertEqual(clear, [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 8)])

    def test_windows_and_a_month_quota(self) -> None:
        windowed = parse_recur_rule(
            {
                "season_days": 90,
                "break_days": 30,
                "per_week": [3, 4],
                "windows": [{"weekdays": ["mon", "wed", "fri"], "start": "18:00", "end": "21:00"}],
            }
        )
        on_days = season_on_days(windowed, INTAKE, INTAKE + timedelta(days=89))
        first = [session for session in season_sessions(windowed, on_days) if session.day < date(2026, 1, 12)]
        self.assertEqual([session.day for session in first], [date(2026, 1, 5), date(2026, 1, 7), date(2026, 1, 9)])
        self.assertEqual(first[0].label, "18:00-21:00")

        capped = parse_recur_rule(
            {
                "season_days": 90,
                "break_days": 30,
                "per_week": [3, 4],
                "months": {"1": {"per_week": [2, 2]}},
            }
        )
        january = season_sessions(capped, season_on_days(capped, INTAKE, INTAKE + timedelta(days=89)))
        opening = [session.day for session in january if session.day < date(2026, 1, 12)]
        self.assertEqual(opening, [date(2026, 1, 5), date(2026, 1, 6)])

    def test_an_off_month_is_not_an_on_day(self) -> None:
        rule = parse_recur_rule({**RULE, "months": {"1": {"off": True}}})
        on_days = season_on_days(rule, INTAKE, HORIZON)
        self.assertTrue(on_days)
        self.assertTrue(all(day.month != 1 for day in on_days))
        self.assertLess(len(on_days), 270)

    def test_invalid_rules_are_rejected(self) -> None:
        for bad in (
            {"break_days": 30, "per_week": [3, 4]},
            {"season_days": 0, "break_days": 30, "per_week": [3, 4]},
            {"season_days": 90, "break_days": 30, "per_week": [4, 3]},
            {"season_days": 90, "break_days": 30, "per_week": [3, 4], "extra": 1},
            "not json",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_recur_rule(bad)


class PlannerSeasonTests(unittest.TestCase):
    def test_the_planner_expands_a_year_of_sessions(self) -> None:
        rule = parse_recur_rule(RULE)
        on_days = season_on_days(rule, INTAKE, HORIZON)
        sessions = season_sessions(rule, on_days)
        result = plan(
            [_task()],
            intake_date=INTAKE,
            horizon_end=HORIZON,
            hours_per_week=40,
            goal_rank=[1],
        )
        self.assertEqual(len(on_days), 270)
        self.assertEqual([row.start for row in result.rows], [session.day.isoformat() for session in sessions])
        self.assertTrue(all(row.start == row.end and row.hours == 0.5 and row.wait is False for row in result.rows))
        self.assertLess(len(result.rows), 270)
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks, ())

    def test_blocked_dates_are_skipped_and_text_recur_is_not_used(self) -> None:
        result = plan(
            [_task(recur="daily")],
            intake_date=INTAKE,
            horizon_end=INTAKE + timedelta(days=89),
            hours_per_week=40,
            goal_rank=[1],
            blocked_dates=[INTAKE],
        )
        starts = [row.start for row in result.rows]
        self.assertNotIn(INTAKE.isoformat(), starts)
        self.assertEqual(starts[:4], ["2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"])
        self.assertLess(len(starts), 90)

    def test_an_invalid_rule_is_unscheduled_in_plain_text(self) -> None:
        result = plan(
            [
                _task(id=1, recur_rule={"season_days": 90}),
                _task(id=2, title="Weekly", recur_rule=None, recur="weekly"),
            ],
            intake_date=INTAKE,
            horizon_end=INTAKE + timedelta(days=13),
            hours_per_week=40,
            goal_rank=[1],
        )
        self.assertEqual([row.task_id for row in result.rows], [2, 2])
        self.assertEqual(len(result.unscheduled), 1)
        self.assertTrue(result.unscheduled[0].reason.startswith("invalid recur_rule:"))

    def test_store_and_calendar_list_the_sessions(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        area = store.create_category("Music", plan="seasons")
        goal = store.create_goal(area.id, "Practice")
        task = store.create_task(
            "Season practice",
            "recurring",
            goal_id=goal.id,
            est_minutes=30,
            est_source="fixture",
            recur_rule=RULE,
        )
        self.assertIn('"season_days":90', task.recur_rule or "")
        saved = json.loads(task.recur_rule or "{}")
        self.assertEqual(saved["per_week"], [3, 4])
        scheduled = schedule_plan(
            store,
            "seasons",
            intake_date=INTAKE,
            horizon_end=INTAKE + timedelta(days=89),
            hours_per_week=40,
        )
        assert scheduled is not None
        body = render_ics(
            scheduled,
            dtstamp=datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc),
        )
        text = body.decode("utf-8")
        logical: list[str] = []
        for line in text.split("\r\n"):
            if not line:
                continue
            self.assertLessEqual(len(line.encode("utf-8")), 75)
            if line.startswith((" ", "\t")):
                logical[-1] += line[1:]
            else:
                logical.append(line)
        joined = "\n".join(logical)
        self.assertIn("DTSTART;VALUE=DATE:20260105", joined)
        self.assertIn("RDATE;VALUE=DATE:", joined)
        self.assertNotIn("RRULE", joined)
        self.assertIn("20260106", joined)
        self.assertNotIn("SUMMARY:Waiting", joined)
