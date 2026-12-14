"""Plan later placeholders. Synthetic Ojai Futurism only."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta, timezone

from core.plan_export import render_ics, render_json, render_tsv, schedule_plan
from core.planner import PlannerError, plan
from core.tasks import Store


INTAKE = "2026-01-05"  # Monday


def _task(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 1,
        "title": "Synth step",
        "type": "work",
        "goal_id": 1,
        "category_id": 1,
        "est_minutes": 480,
    }
    base.update(overrides)
    return base


def _plan(tasks: list[dict[str, object]], **overrides: object):
    params: dict[str, object] = {
        "intake_date": INTAKE,
        "horizon_end": "2026-02-01",
        "hours_per_week": 56,
        "goal_rank": [1],
    }
    params.update(overrides)
    return plan(tasks, **params)  # type: ignore[arg-type]


def _rows(result):
    found: dict[int, list] = {}
    for row in result.rows:
        found.setdefault(row.task_id, []).append(row)
    return found


def _next_day(iso: str) -> str:
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat()


def _plan_later(result):
    return [row for row in result.rows if row.title == "Plan later"]


class OjaiTests(unittest.TestCase):
    def _ojai(self):
        """moodboard and imagery are plan_later. sketches has no such key."""

        tasks = [
            _task(id=3, title="moodboard", goal_rank=1, plan_later=True),
            _task(id=1, title="imagery", goal_rank=2, plan_later=True),
            _task(id=2, title="sketches", goal_rank=3),
        ]
        return _plan(tasks), tasks

    def test_placeholders_sit_immediately_before_flagged_steps(self) -> None:
        result, _tasks = self._ojai()
        rows = _rows(result)
        later = _plan_later(result)
        by_id: dict[int, list] = {}
        for row in later:
            by_id.setdefault(row.task_id, []).append(row)
        self.assertEqual(len(by_id), 2)
        for sessions in by_id.values():
            self.assertEqual(len(sessions), 5)
            self.assertEqual(sessions[0].start, INTAKE)
            self.assertEqual(sessions[-1].end, "2026-01-09")
            for row in sessions:
                self.assertEqual(row.type, "planning")
                self.assertEqual(row.hours, 1.5)
                self.assertFalse(row.wait)
                self.assertEqual(row.start, row.end)

        moodboard = rows[3][0]
        imagery = rows[1][0]
        sketches = rows[2][0]
        self.assertEqual(moodboard.start, "2026-01-10")
        self.assertEqual(imagery.start, "2026-01-11")
        # Sketches has no plan-later flag, so it uses the hours the 1.5h
        # sessions leave open and starts on the intake day.
        self.assertEqual(sketches.start, INTAKE)
        self.assertTrue(
            any(_next_day(sessions[-1].end) == moodboard.start for sessions in by_id.values())
        )
        self.assertTrue(all(imagery.start >= _next_day(sessions[-1].end) for sessions in by_id.values()))
        self.assertLess(moodboard.start, imagery.start)
        self.assertLess(sketches.start, moodboard.start)
        self.assertEqual(result.unscheduled, ())
        self.assertEqual(result.overload_weeks, ())

    def test_missing_key_and_false_insert_nothing(self) -> None:
        result = _plan(
            [
                _task(id=1, title="moodboard", plan_later=True, est_minutes=60),
                _task(id=2, title="sketches", est_minutes=60),
                _task(id=3, title="notes", plan_later=False, est_minutes=60),
            ]
        )
        later = _plan_later(result)
        self.assertEqual(len(later), 5)
        self.assertTrue(all(row.title == "Plan later" for row in later))
        self.assertTrue(all(row.hours == 1.5 for row in later))
        titles = [row.title for row in result.rows]
        self.assertEqual(titles.count("sketches"), 1)
        self.assertEqual(titles.count("notes"), 1)
        self.assertNotIn("Plan later", {row.title for row in result.unscheduled})

    def test_plan_later_must_be_boolean(self) -> None:
        with self.assertRaises(PlannerError):
            _plan([_task(plan_later="yes")])

    def test_wait_blocks_the_placeholder_and_the_step(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Ojai sprint", type="sprint", sprint_days=2, est_minutes=960),
                _task(
                    id=2,
                    title="Dry",
                    kind="wait",
                    wait_days=2,
                    parent_id=1,
                ),
                _task(id=3, title="imagery", parent_id=1, plan_later=True),
            ]
        )
        rows = _rows(result)
        later = _plan_later(result)
        self.assertEqual(rows[2][0].start, INTAKE)
        self.assertEqual(rows[2][0].end, "2026-01-06")
        self.assertTrue(rows[2][0].wait)
        self.assertEqual(rows[2][0].hours, 0)
        self.assertEqual(len(later), 5)
        self.assertEqual(later[0].start, "2026-01-07")
        self.assertEqual(later[-1].end, "2026-01-11")
        self.assertTrue(all(row.hours == 1.5 for row in later))
        self.assertEqual(rows[3][0].start, "2026-01-12")
        self.assertNotIn(1, rows)

    def test_explicit_predecessor_pushes_the_placeholder(self) -> None:
        result = _plan(
            [
                _task(id=1, title="Ship the reference"),
                _task(id=2, title="imagery", plan_later=True, depends_on=[1]),
            ]
        )
        rows = _rows(result)
        later = _plan_later(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(len(later), 5)
        self.assertEqual(later[0].start, "2026-01-06")
        self.assertEqual(later[-1].end, "2026-01-10")
        self.assertEqual(rows[2][0].start, "2026-01-11")

    def test_recurring_sessions_follow_the_placeholder(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Studio hour",
                    type="recurring",
                    recur="weekly",
                    est_minutes=60,
                    plan_later=True,
                )
            ],
            horizon_end="2026-01-19",
        )
        later = _plan_later(result)
        self.assertEqual(later[0].start, INTAKE)
        self.assertEqual(later[-1].end, "2026-01-09")
        self.assertEqual(len(later), 5)
        sessions = [row.start for row in result.rows if row.task_id == 1]
        self.assertEqual(sessions, ["2026-01-12", "2026-01-19"])


class ExportTests(unittest.TestCase):
    def test_json_tsv_and_ics_list_plan_later(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        art = store.create_category("Art", plan="ojai", sort_order=0)
        goal = store.create_goal(art.id, "Ojai Futurism")
        moodboard = store.create_task(
            "moodboard",
            "work",
            goal_id=goal.id,
            est_minutes=480,
            est_source="fixture",
            goal_rank=1,
            plan_later=True,
        )
        imagery = store.create_task(
            "imagery",
            "work",
            goal_id=goal.id,
            est_minutes=480,
            est_source="fixture",
            goal_rank=2,
            plan_later=True,
        )
        sketches = store.create_task(
            "sketches",
            "work",
            goal_id=goal.id,
            est_minutes=480,
            est_source="fixture",
            goal_rank=3,
        )
        self.assertTrue(moodboard.plan_later)
        self.assertFalse(sketches.plan_later)
        self.assertFalse(store.create_task("plain", "work", goal_id=goal.id).plan_later)
        with self.assertRaises(ValueError):
            store.update_task(sketches.id, plan_later="later")

        scheduled = schedule_plan(
            store,
            "ojai",
            intake_date=INTAKE,
            horizon_end="2026-02-01",
            hours_per_week=56,
        )
        assert scheduled is not None
        payload = render_json(scheduled).decode("utf-8")
        self.assertIn('"title": "Plan later"', payload)
        self.assertEqual(payload.count('"title": "Plan later"'), 10)
        self.assertIn('"type": "planning"', payload)
        exported = json.loads(payload)
        later_rows = [row for row in exported["rows"] if row["title"] == "Plan later"]
        board_rows = [row for row in exported["rows"] if row["task_id"] == moodboard.id]
        self.assertTrue(later_rows)
        self.assertTrue(all(row["category_rank"] == 1 and row["goal_rank"] == 1 for row in later_rows))
        self.assertTrue(all(row["depends_on"] == [] for row in later_rows))
        placeholder_ids = {row["task_id"] for row in later_rows}
        self.assertTrue(
            all(
                row["category_rank"] == 1
                and row["goal_rank"] == 1
                and set(row["depends_on"]) <= placeholder_ids
                and row["depends_on"]
                for row in board_rows
            )
        )

        text = render_tsv(scheduled).decode("utf-8")
        later_lines = [
            line.split("\t")
            for line in text.splitlines()
            if line.split("\t")[1] == "Plan later"
        ]
        self.assertEqual(len(later_lines), 10)
        for columns in later_lines:
            self.assertEqual(columns[2], "Art")
            self.assertEqual(columns[3], "planning")
            self.assertEqual(columns[7], "default")
            self.assertEqual(columns[8], "Ojai Futurism")
            self.assertEqual(columns[12], "false")
        mood_line = next(
            line.split("\t")
            for line in text.splitlines()
            if line.startswith(f"{moodboard.id}\t")
        )
        image_line = next(
            line.split("\t")
            for line in text.splitlines()
            if line.startswith(f"{imagery.id}\t")
        )
        sketch_line = next(
            line.split("\t")
            for line in text.splitlines()
            if line.startswith(f"{sketches.id}\t")
        )
        later_ids = {columns[0] for columns in later_lines}
        self.assertIn(mood_line[9], later_ids)
        self.assertIn(image_line[9], later_ids)
        self.assertEqual(sketch_line[9], "")

        calendar = render_ics(
            scheduled,
            dtstamp=datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc),
        ).decode("utf-8")
        self.assertEqual(calendar.count("SUMMARY:Plan later"), 2)
        self.assertIn("est_source: default", calendar)
        self.assertNotIn("SUMMARY:Plan later\r\nTRANSP:TRANSPARENT", calendar)

    def test_json_export_cross_category_depends_on_and_plan_later(self) -> None:
        store = Store.open(":memory:")
        self.addCleanup(store.close)
        home = store.create_category("Home", plan="ranks", sort_order=0)
        studio = store.create_category("Studio", plan="ranks", sort_order=1)
        chores = store.create_goal(home.id, "Chores")
        boards = store.create_goal(studio.id, "Boards")
        wash = store.create_task(
            "Wash",
            "work",
            goal_id=chores.id,
            est_minutes=60,
            est_source="fixture",
        )
        board = store.create_task(
            "Mood board",
            "work",
            goal_id=boards.id,
            est_minutes=60,
            est_source="fixture",
            plan_later=True,
            depends_on=[wash.id],
        )
        scheduled = schedule_plan(
            store,
            "ranks",
            intake_date="2026-06-01",
            horizon_end="2026-06-28",
            hours_per_week=40,
        )
        assert scheduled is not None
        payload = json.loads(render_json(scheduled))
        wash_rows = [row for row in payload["rows"] if row["task_id"] == wash.id]
        board_rows = [row for row in payload["rows"] if row["task_id"] == board.id]
        later_rows = [row for row in payload["rows"] if row["title"] == "Plan later"]
        self.assertTrue(wash_rows)
        self.assertTrue(board_rows)
        self.assertTrue(later_rows)
        self.assertTrue(
            all(
                row["category_rank"] == 1
                and row["goal_rank"] == 1
                and row["depends_on"] == []
                for row in wash_rows
            )
        )
        self.assertTrue(
            all(
                row["category_rank"] == 2
                and row["goal_rank"] == 1
                and row["depends_on"] == [wash.id]
                for row in later_rows
            )
        )
        placeholder_ids = {row["task_id"] for row in later_rows}
        self.assertEqual(len(placeholder_ids), 1)
        placeholder_id = placeholder_ids.pop()
        self.assertTrue(
            all(
                row["category_rank"] == 2
                and row["goal_rank"] == 1
                and row["depends_on"] == [wash.id, placeholder_id]
                for row in board_rows
            )
        )


class PlanningSpanTests(unittest.TestCase):
    def test_wait_for_gap_sits_before_the_last_session(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="imagery",
                    plan_later=True,
                    wait_for="client picks a palette",
                    wait_days=3,
                )
            ],
            blocked_dates=["2026-01-10"],
        )
        later = _plan_later(result)
        sessions = [row for row in later if not row.wait]
        gaps = [row for row in later if row.wait]
        self.assertEqual(len(sessions), 5)
        self.assertEqual([row.start for row in sessions[:4]], [
            "2026-01-05",
            "2026-01-06",
            "2026-01-07",
            "2026-01-08",
        ])
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0].type, "wait")
        self.assertEqual(gaps[0].hours, 0)
        self.assertEqual(gaps[0].notes, "client picks a palette")
        self.assertTrue(gaps[0].wait)
        # Three calendar days, and the blocked day stays inside the gap.
        self.assertEqual(gaps[0].start, "2026-01-09")
        self.assertEqual(gaps[0].end, "2026-01-11")
        self.assertEqual(sessions[-1].start, "2026-01-12")
        work = next(row for row in result.rows if row.title == "imagery")
        self.assertEqual(work.start, "2026-01-13")

    def test_wait_for_defaults_to_two_days(self) -> None:
        result = _plan(
            [
                _task(
                    id=1,
                    title="Outline",
                    type="planning",
                    wait_for="need the brief",
                    est_minutes=60,
                )
            ]
        )
        sessions = [row for row in result.rows if row.type == "planning"]
        gaps = [row for row in result.rows if row.wait]
        self.assertEqual(len(sessions), 5)
        self.assertEqual(gaps[0].start, "2026-01-09")
        self.assertEqual(gaps[0].end, "2026-01-10")
        self.assertEqual(gaps[0].notes, "need the brief")
        self.assertEqual(sessions[-1].start, "2026-01-11")

    def test_span_days_outside_3_to_7_is_clamped_and_reported(self) -> None:
        high = _plan(
            [_task(id=1, title="Outline", type="planning", span_days=10, est_minutes=60)]
        )
        high_rows = [row for row in high.rows if row.task_id == 1]
        self.assertEqual(len(high_rows), 7)
        self.assertTrue(all(row.notes == "span_days 10 clamped to 7" for row in high_rows))
        low = _plan(
            [_task(id=1, title="Outline", type="planning", span_days=1, est_minutes=60)]
        )
        low_rows = [row for row in low.rows if row.task_id == 1]
        self.assertEqual(len(low_rows), 3)
        self.assertEqual(low_rows[0].notes, "span_days 1 clamped to 3")


class RankTests(unittest.TestCase):
    def test_rank_one_without_the_flag_stays_ahead(self) -> None:
        result = _plan(
            [
                _task(id=2, title="moodboard", goal_rank=2, plan_later=True),
                _task(id=1, title="sketches", goal_rank=1),
            ]
        )
        rows = _rows(result)
        later = _plan_later(result)
        self.assertEqual(rows[1][0].start, INTAKE)
        self.assertEqual(len(later), 5)
        self.assertEqual(later[0].start, "2026-01-06")
        self.assertEqual(later[-1].end, "2026-01-10")
        self.assertEqual(rows[2][0].start, _next_day(later[-1].end))


if __name__ == "__main__":
    unittest.main()
