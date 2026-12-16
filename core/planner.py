"""Deterministic yearly planner.

Schedules tasks into calendar days from an intake date through a horizon.
Python 3.12 standard library only. No network and no model. Missing
estimates are filled by ``estimate_task_duration`` with the Seance hook
left off. This module does not write the task store.

Days and minutes
----------------
A day is an 8-hour work day, the same convention as the estimate spell
(``HOURS_PER_DAY``). Weekly capacity is a pool of minutes. Planning and
work take from that pool, at most 8 hours on any one calendar day, and
never raise a week's demand above its capacity. Sprints are calendar
blocks: they may push a week over capacity, which is reported.

Phases, in order
----------------
1. Fixed commitments are removed from capacity. They are inputs, not tasks.
2. Recurring occurrences are reserved next and can exceed capacity.
3. Planning tasks take the earliest remaining capacity.
4. Sprints are placed on the calendar.
5. Wait sequences are placed. A wait uses no capacity.
6. Work tasks take whatever capacity remains.
7. Tasks that name ``depends_on`` are placed after those phases, once every
   predecessor has an end date.

No row starts before the intake date. ``habit-reserved`` tasks are not
scheduled. Task ``status`` is ignored; a done or dropped task is still
placed unless its type is ``habit-reserved``.

Recur text
----------
``recur`` is read only on ``recurring`` tasks. Matching is case-insensitive
and ignores extra internal space. A trailing period is ignored.

===============================  ============================================
Text                             Occurrences
===============================  ============================================
``daily``                        Every calendar day from the intake date.
``weekdays``                     Monday through Friday.
``mon-fri`` / ``monday-friday``  Same as ``weekdays``.
``weekly``                       Every 7 days, anchored on the intake date.
``weekly on <weekday>``          That weekday, first on or after intake.
``biweekly``                     Every 14 days, anchored on the intake date.
``biweekly on <weekday>``        That weekday, then every 14 days.
``every <N> days``               Every N days from the intake date. N ≥ 1.
``every <N> weeks``              Every N weeks from the intake date.
``every <N> weeks on <weekday>`` That weekday, then every N weeks.
``monthly``                      The intake day-of-month, clamped.
``monthly on day <D>``           Day D (1–31) of each month, clamped.
``every <N> months``             Every N months, intake day-of-month.
``every <N> months on day <D>``  Every N months on day D, clamped.
===============================  ============================================

Weekday names are ``monday`` … ``sunday`` or ``mon`` … ``sun``. A day that
does not exist (31 in February) clamps to the month's last day. Singular
and plural units both work (``day`` / ``days``, ``week`` / ``weeks``,
``month`` / ``months``). Anything else is unsupported: the task is not
scheduled and the reason is ``unsupported recur: …``.

An occurrence that lands on a blocked date is omitted. It is not moved and
it does not consume capacity.

``recur_rule`` on a recurring task, when set, is used instead of ``recur``.
The object is defined in ``docs/recur_rule.md``. Each session is one row.
A blocked on-day is skipped and is not moved. An invalid object leaves the
task unscheduled with a reason that starts ``invalid recur_rule:``.

Planning and sprints
--------------------
A planning task gates a sprint when, inside the task set being scheduled,
either:

* the sprint's ``parent_id`` is that planning task (the planning task is
  the sprint's parent), or
* the planning task's ``parent_id`` is the sprint (the planning task is a
  subtask of the sprint).

Every linked planning task is scheduled in the planning phase. The sprint's
first occupied day is strictly after the latest of those end dates. If a
linked planning task is not scheduled, the sprint is not scheduled either.
Work tasks are not gated by a parent. ``recur`` on a non-recurring task is
ignored. A goal's ``target_date`` is not a deadline; pass deadlines in
explicitly.

Sprint calendar
---------------
``sprint_days`` is the number of occupied days. Blocked dates inside the
span are skipped: they do not count toward ``sprint_days`` and are not
occupied. ``start`` is the first occupied day and ``end`` is the last, so a
holiday can sit between them. At most two sprints may occupy the same date.
Hour demand is ``est_minutes`` when that is set, otherwise
``sprint_days * 8`` hours, spread evenly across the occupied days (extra
minutes go to the earlier days). That demand counts even when it exceeds
the day cap or the weekly pool.

Wait tasks
----------
A task with ``kind`` ``wait`` (or ``type`` ``wait``) is a wait. ``wait_days``
is how many calendar days it occupies, including blocked dates. Those days
are a span on the plan: the row runs from the first day through the last.
The wait adds no hours, so it does not reduce the weekly pool or the day
cap, and it does not count toward the sprint overlap cap. Other tasks may
occupy the same dates.

A wait blocks its successors until the day after it ends. Successors are
the later tasks in a parent-linked group that contains a wait: direct
children of one parent, ordered by the usual priority, and a child whose
parent is another task in that group. Each starts the day after the
previous one ends. A sprint whose children include a wait is that group.
The sprint is not also placed as a ``sprint_days`` block, so its hours are
not counted twice. Planning tasks that already gate the sprint still
finish first. A parent cycle in the group is reported as
``dependency cycle: ...`` and is not raised.

``est_minutes`` on a wait is ignored. A missing or non-positive
``wait_days`` leaves the wait unscheduled (``missing wait_days`` or
``wait_days out of range``). A span that would pass the horizon is
``no feasible window before horizon``.

Dependencies
------------
``depends_on`` is a list of task ids. The task starts the day after every
listed predecessor has ended, including a wait. A predecessor may be in
another category. ``wait_text`` is a condition with no date. That task is
not scheduled, and the reason is ``wait_text: ...``. A cycle is reported
as ``dependency cycle: ...`` and is not raised. An id that is not in the
task set is ``depends on unknown task ...``.

Plan later
----------
``plan_later`` true on a step inserts one placeholder planning task
immediately before that step. A missing key or false does not. The
placeholder is titled ``Plan later`` and records ``est_source``
``default``. It is scheduled like any other planning task: one session
of ``session_hours`` (default 1.5) on each of ``span_days`` working days
(default 5, clamped to 3–7). A working day is any day that is not
blocked and still has room for the whole session. When ``wait_for`` is
set, a zero-capacity wait of ``wait_days`` calendar days (default 2)
sits before the last session and carries ``wait_for`` as its note. The
step depends on that placeholder, so it starts the day after the last
session. Other predecessors, including waits, still apply: the
placeholder begins once those are done, and the step follows the last
session. Rank inside the category is unchanged.

Priority
--------
Sprints, and separately planning and work, are ordered by the plan's goal
rank, then by deadline (earlier first; a missing deadline sorts last),
then by category id, then by the task's own ``goal_rank`` (rank 1 first;
a task with no rank sorts last), then by task id ascending. The plan's
``goal_rank`` is a sequence of goal ids, best first. A goal that is not
listed sorts after every listed goal. A task rank is compared inside that
order, so a rank in one category does not jump ahead of another category.
The same input always produces the same output; shuffling the task list
does not change the result.

Deadlines do not block placement. A row whose end date is after its
deadline has the note ``missed deadline``.

Capacity inputs
---------------
``hours_per_week`` is the pool for every ISO week, including a week the
horizon only partly covers. It is not prorated.

A fixed commitment has ``hours`` and either ``date`` (``YYYY-MM-DD``) or
``week`` (``YYYY-Www``). A date commitment charges that day and its ISO
week when the date is inside the horizon. A week commitment charges the
whole ISO week when that week overlaps the horizon. Commitments outside
the horizon are ignored. A commitment on a blocked date still counts as
demand. An optional ``label`` is ignored.

Blocked dates are closed to planning, work, recurring occurrences, and
sprint occupancy.

Output
------
``PlanResult.to_dict()`` / ``to_json()``:

* ``rows``: ``task_id``, ``title``, ``type``, ``start``, ``end``, ``hours``,
  ``notes``, ``wait``. One row per scheduled task. Recurring tasks get one
  row per occurrence (``start`` equals ``end``). ``hours`` is allocated
  hours. ``notes`` is ``missed deadline`` or ``""``. ``wait`` is true on a
  wait row and false on every other row. A wait row has ``type`` ``wait``
  and ``hours`` 0.
* ``overload_weeks``: ISO weeks where demand hours are strictly greater
  than capacity hours. Each entry is ``iso_week`` (``YYYY-Www``, ISO year),
  ``demand_hours``, and ``capacity_hours``.
* ``unscheduled``: ``task_id``, ``title``, ``type``, ``reason``.

The default horizon ends the day before the intake date's anniversary.
February 29 clamps the anniversary to February 28.

CLI
---
``python -m core.planner INPUT.json`` reads a JSON object and prints the
result. ``-o PATH`` writes that file instead of stdout.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path
from typing import Any

from core.recur_rule import (
    RecurRuleError,
    parse_recur_rule,
    season_on_days,
    season_sessions,
)
from core.tasks import TASK_TYPES, Store

_SPELL_DIR = Path(__file__).resolve().parents[1] / "spells" / "estimate-task-duration"
_SPELL_PATH = str(_SPELL_DIR)
if _SPELL_PATH not in sys.path:
    # Append so this directory's tests package does not shadow the repo tests.
    sys.path.append(_SPELL_PATH)

from estimate_task_duration import HOURS_PER_DAY, estimate_task_duration  # noqa: E402

DAILY_MINUTES = HOURS_PER_DAY * 60
SESSION_HOURS_DEFAULT = 1.5
SPAN_DAYS_DEFAULT = 5
SPAN_DAYS_MIN = 3
SPAN_DAYS_MAX = 7
PLANNING_WAIT_DAYS = 2
PLAN_LATER_TITLE = "Plan later"
PLAN_LATER_SOURCE = "default"
MAX_CONCURRENT_SPRINTS = 2
SPRINT_DAYS_MIN = 1
SPRINT_DAYS_MAX = 33

_KNOWN_TYPES = frozenset(TASK_TYPES)
_PLANNED_TYPES = _KNOWN_TYPES | {"wait"}
_TYPE_ORDER = {"recurring": 0, "planning": 1, "sprint": 2, "work": 3, "wait": 4}

_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_ISO_WEEK = re.compile(r"^(\d{4})-W(\d{2})$", re.IGNORECASE)
_RECUR_EVERY_DAYS = re.compile(r"^every (\d+) days?$")
_RECUR_EVERY_WEEKS = re.compile(r"^every (\d+) weeks?(?: on ([a-z]+))?$")
_RECUR_WEEKLY_ON = re.compile(r"^weekly on ([a-z]+)$")
_RECUR_BIWEEKLY_ON = re.compile(r"^biweekly on ([a-z]+)$")
_RECUR_MONTHLY_ON = re.compile(r"^monthly on day (\d+)$")
_RECUR_EVERY_MONTHS = re.compile(r"^every (\d+) months?(?: on day (\d+))?$")


class PlannerError(ValueError):
    """The plan input itself is invalid."""


@dataclass(frozen=True, slots=True)
class ScheduledRow:
    """One placed task, or one occurrence of a recurring task."""

    task_id: int
    title: str
    type: str
    start: str
    end: str
    hours: float
    notes: str
    wait: bool = False
    refs: tuple[str, ...] = ()
    category_rank: int = 0
    goal_rank: int = 0
    depends_on: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "type": self.type,
            "start": self.start,
            "end": self.end,
            "hours": self.hours,
            "notes": self.notes,
            "wait": self.wait,
            "refs": list(self.refs),
            "category_rank": self.category_rank,
            "goal_rank": self.goal_rank,
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True, slots=True)
class OverloadWeek:
    """An ISO week whose scheduled demand exceeds its capacity."""

    iso_week: str
    demand_hours: float
    capacity_hours: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "iso_week": self.iso_week,
            "demand_hours": self.demand_hours,
            "capacity_hours": self.capacity_hours,
        }


@dataclass(frozen=True, slots=True)
class UnscheduledTask:
    """A task the planner did not place, with the reason."""

    task_id: int
    title: str
    type: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "type": self.type,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class PlanResult:
    """JSON-serializable schedule."""

    rows: tuple[ScheduledRow, ...]
    overload_weeks: tuple[OverloadWeek, ...]
    unscheduled: tuple[UnscheduledTask, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rows": [row.to_dict() for row in self.rows],
            "overload_weeks": [row.to_dict() for row in self.overload_weeks],
            "unscheduled": [row.to_dict() for row in self.unscheduled],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent) + "\n"


@dataclass(frozen=True, slots=True)
class _Recur:
    """A supported recurrence rule. ``weekday`` and ``month_day`` are optional."""

    kind: str
    interval: int = 1
    weekday: int | None = None
    month_day: int | None = None


@dataclass(slots=True)
class _Task:
    id: int
    title: str
    type: str
    goal_id: int | None
    parent_id: int | None
    est_minutes: int | None
    est_source: str | None
    sprint_days: int | None
    recur: str | None
    deadline: date | None
    kind: str | None = None
    wait_days: int | None = None
    recur_rule: Any = None
    category_id: int | None = None
    depends_on: tuple[int, ...] = ()
    wait_text: str | None = None
    task_rank: int | None = None
    plan_later: bool = False
    plan_later_for: int | None = None
    session_hours: float | None = None
    span_days: int | None = None
    wait_for: str | None = None
    refs: tuple[str, ...] = ()
    category_rank: int = 0
    list_rank: int = 0
    shown_depends: tuple[int, ...] | None = None


def plan(
    tasks: Store | Sequence[Any],
    *,
    intake_date: date | str,
    goal_rank: Sequence[int] = (),
    hours_per_week: float | int = 40,
    fixed_commitments: Sequence[Mapping[str, Any]] | None = None,
    blocked_dates: Sequence[date | str] | None = None,
    deadlines: Mapping[Any, date | str] | None = None,
    horizon_end: date | str | None = None,
    past_durations: str | None = None,
) -> PlanResult:
    """Schedule ``tasks`` and return dated rows, overload weeks, and leftovers.

    ``tasks`` is a :class:`core.tasks.Store`, or a sequence of task dicts or
    objects with the task fields. The store is only read. Task objects and
    dicts are not modified.

    ``goal_rank`` is goal ids, best first. ``deadlines`` maps a task id to a
    ``YYYY-MM-DD`` date and overrides a ``deadline`` field on the task.
    ``past_durations`` is note text for the estimate spell, used only when a
    task is missing ``est_minutes`` or a sprint is missing ``sprint_days``.
    """

    intake = _parse_date(intake_date, "intake_date")
    horizon = (
        _parse_date(horizon_end, "horizon_end")
        if horizon_end is not None
        else _default_horizon(intake)
    )
    if horizon < intake:
        raise PlannerError("horizon_end is before intake_date")
    capacity = _hours_to_minutes(hours_per_week, "hours_per_week")
    rank = _parse_goal_rank(goal_rank)
    blocked = {_parse_date(value, "blocked date") for value in (blocked_dates or ())}
    commitments = _parse_commitments(fixed_commitments or ())
    normalized = _normalize_tasks(tasks)
    deadline_map = _parse_deadlines(deadlines, {task.id for task in normalized})
    for task in normalized:
        if task.id in deadline_map:
            task.deadline = deadline_map[task.id]
    scheduler = _Scheduler(
        tasks=normalized,
        intake=intake,
        horizon=horizon,
        capacity_minutes=capacity,
        blocked=blocked,
        commitments=commitments,
        rank_index=rank,
        past_durations=past_durations,
    )
    return scheduler.run()


def plan_payload(payload: Mapping[str, Any]) -> PlanResult:
    """Schedule the JSON object shape described in the module docstring."""

    if not isinstance(payload, Mapping):
        raise PlannerError("plan input must be a JSON object")
    if "intake_date" not in payload:
        raise PlannerError("intake_date is required")
    if "tasks" not in payload:
        raise PlannerError("tasks is required")
    capacity = payload.get("capacity") or {}
    if not isinstance(capacity, Mapping):
        raise PlannerError("capacity must be an object")
    hours = capacity.get("hours_per_week", payload.get("hours_per_week", 40))
    fixed = capacity.get("fixed_commitments", payload.get("fixed_commitments", []))
    blocked = capacity.get("blocked_dates", payload.get("blocked_dates", []))
    if fixed is None:
        fixed = []
    if blocked is None:
        blocked = []
    return plan(
        payload["tasks"],
        intake_date=payload["intake_date"],
        goal_rank=payload.get("goal_rank") or (),
        hours_per_week=hours,
        fixed_commitments=fixed,
        blocked_dates=blocked,
        deadlines=payload.get("deadlines"),
        horizon_end=payload.get("horizon_end"),
        past_durations=payload.get("past_durations"),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry. Prints one JSON plan. Exit 0, 1 on input errors, 2 on usage."""

    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code)
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        result = plan_payload(payload)
        text = result.to_json()
    except PlannerError as exc:
        print(f"planner: {exc}", file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"planner: {exc}", file=sys.stderr)
        return 1
    if args.output is None:
        sys.stdout.write(text)
    else:
        try:
            args.output.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"planner: {exc}", file=sys.stderr)
            return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m core.planner",
        description=(
            "Schedule tasks from a JSON file into dated rows, overload weeks, "
            "and unscheduled tasks."
        ),
    )
    parser.add_argument("input", type=Path, help="JSON plan input")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="write JSON here instead of stdout",
    )
    return parser


@dataclass(frozen=True, slots=True)
class _Commitment:
    minutes: int
    day: date | None = None
    week: tuple[int, int] | None = None


class _Scheduler:
    def __init__(
        self,
        *,
        tasks: list[_Task],
        intake: date,
        horizon: date,
        capacity_minutes: int,
        blocked: set[date],
        commitments: tuple[_Commitment, ...],
        rank_index: dict[int, int],
        past_durations: str | None,
    ) -> None:
        self.tasks = tasks
        self.intake = intake
        self.horizon = horizon
        self.capacity_minutes = capacity_minutes
        self.blocked = blocked
        self.commitments = commitments
        self.rank_index = rank_index
        self.past_durations = past_durations
        self.by_id = {task.id: task for task in tasks}
        self.week_demand: dict[tuple[int, int], int] = {}
        self.day_load: dict[date, int] = {}
        self.overlap: dict[date, int] = {}
        self.rows: list[ScheduledRow] = []
        self.unscheduled: list[UnscheduledTask] = []
        self.scheduled_end: dict[int, date] = {}
        self.deferred: set[int] = set()
        self.pending_envelopes: list[tuple[_Task, list[_Task]]] = []
        self.plan_later_for = {
            task.plan_later_for: task
            for task in tasks
            if task.plan_later_for is not None
        }

    def run(self) -> PlanResult:
        self._apply_commitments()
        recurring, planning, sprints, work = self._prepare()
        blocked, later = self._mark_dependencies()
        self.deferred = blocked | {task.id for task in later}
        components = self._wait_components()
        held = {
            task.id
            for members in components
            for task in members
            if task.kind == "wait" or task.type in {"work", "sprint"}
        }
        self._reserve_recurring([task for task in recurring if task.id not in self.deferred])
        self._schedule_flexible(
            [
                task
                for task in planning
                if task.id not in self.deferred and task.plan_later_for is None
            ]
        )
        self._schedule_sprints(
            [task for task in sprints if task.id not in held and task.id not in self.deferred]
        )
        self._schedule_wait_components(components)
        self._schedule_flexible(
            [task for task in work if task.id not in held and task.id not in self.deferred]
        )
        self._schedule_deferred(later)
        for envelope, members in self.pending_envelopes:
            self._finish_envelope(envelope, members)
        self._close_plan_later()
        return self._result()

    def _prepare(self) -> tuple[list[_Task], list[_Task], list[_Task], list[_Task]]:
        recurring: list[_Task] = []
        planning: list[_Task] = []
        sprints: list[_Task] = []
        work: list[_Task] = []
        for task in self.tasks:
            self._normalize_wait(task)
            if task.type == "habit-reserved":
                self._skip(task, "out of scope")
                continue
            if task.type not in _PLANNED_TYPES:
                self._skip(task, "unknown task type")
                continue
            self._fill_estimate(task)
            if task.type == "wait":
                continue
            if task.type == "recurring":
                recurring.append(task)
            elif task.type == "planning":
                planning.append(task)
            elif task.type == "sprint":
                sprints.append(task)
            else:
                work.append(task)
        recurring.sort(key=lambda task: task.id)
        for group in (planning, sprints, work):
            group.sort(key=self._priority_key)
        return recurring, planning, sprints, work

    def _normalize_wait(self, task: _Task) -> None:
        if task.kind == "wait" or task.type == "wait":
            task.kind = "wait"
            task.type = "wait"

    def _fill_estimate(self, task: _Task) -> None:
        if task.kind == "wait":
            return
        # An explicit sprint length with no minutes is 8 hours per sprint day.
        # The spell's 14-day default must not replace that length.
        if (
            task.type == "sprint"
            and task.sprint_days is not None
            and task.est_minutes is None
        ):
            task.est_minutes = task.sprint_days * DAILY_MINUTES
            if task.est_source is None:
                task.est_source = "sprint_days"
            return
        needs_days = task.type == "sprint" and task.sprint_days is None
        if needs_days and task.est_minutes is not None:
            derived = _days_from_minutes(task.est_minutes)
            if derived is not None:
                task.sprint_days = derived
                needs_days = False
        needs_minutes = task.est_minutes is None
        if not needs_minutes and not needs_days:
            return
        estimate = estimate_task_duration(task.title, task.type, self.past_durations)
        if needs_minutes:
            task.est_minutes = estimate.est_minutes
            task.est_source = estimate.est_source
        if task.type == "sprint" and task.sprint_days is None:
            if estimate.sprint_days is not None:
                task.sprint_days = estimate.sprint_days
            elif task.est_minutes is not None:
                task.sprint_days = _days_from_minutes(task.est_minutes)

    def _reserve_recurring(self, tasks: list[_Task]) -> None:
        for task in tasks:
            if task.id in self.scheduled_end:
                continue
            earliest = self._open_after_plan_later(task, self.intake)
            if earliest is None:
                continue
            if task.recur_rule is not None:
                self._reserve_season(task, earliest)
                continue
            rule = _parse_recur(task.recur)
            if task.recur is None or not task.recur.strip():
                self._skip(task, "missing recur")
                continue
            if rule is None:
                shown = " ".join(task.recur.strip().split())
                self._skip(task, f"unsupported recur: {shown}")
                continue
            if task.est_minutes is None:
                self._skip(task, "no estimate")
                continue
            placed = False
            for day in _occurrences(rule, self.intake, self.horizon):
                if day < earliest or day in self.blocked:
                    continue
                placed = True
                self._add_demand(day, task.est_minutes)
                self._add_row(task, day, day, task.est_minutes)
            if not placed:
                self._skip(task, "no occurrence in horizon")

    def _reserve_season(self, task: _Task, earliest: date) -> None:
        try:
            rule = parse_recur_rule(task.recur_rule)
        except RecurRuleError as exc:
            self._skip(task, f"invalid recur_rule: {exc}")
            return
        if task.est_minutes is None:
            self._skip(task, "no estimate")
            return
        on_days = season_on_days(rule, self.intake, self.horizon)
        sessions = [
            session
            for session in season_sessions(rule, on_days, self.blocked)
            if session.day >= earliest
        ]
        if not sessions:
            self._skip(task, "no occurrence in horizon")
            return
        for session in sessions:
            self._add_demand(session.day, task.est_minutes)
            self._add_row(task, session.day, session.day, task.est_minutes, note=session.label)

    def _schedule_flexible(self, tasks: list[_Task]) -> None:
        for task in tasks:
            if task.id in self.scheduled_end:
                continue
            if (
                task.type != "planning"
                and task.est_minutes is None
                and self.plan_later_for.get(task.id) is None
            ):
                self._skip(task, "no estimate")
                continue
            earliest = self._open_after_plan_later(task, self.intake)
            if earliest is None:
                continue
            if task.type == "planning":
                self._commit_planning(task, earliest)
            else:
                self._commit_flexible(task, earliest)

    def _commit_flexible(self, task: _Task, earliest: date) -> None:
        if task.id in self.scheduled_end:
            return
        if task.est_minutes is None:
            self._skip(task, "no estimate")
            return
        chunks = self._pour(task.est_minutes, earliest)
        if chunks is None:
            self._skip(task, "insufficient capacity before horizon")
            return
        for day, minutes in chunks:
            self._add_demand(day, minutes)
        start, end, total = _span(chunks)
        self._add_row(task, start, end, total)

    def _commit_planning(self, task: _Task, earliest: date) -> None:
        """One session per working day, with an optional wait before the last."""

        if task.id in self.scheduled_end:
            return
        hours = SESSION_HOURS_DEFAULT if task.session_hours is None else task.session_hours
        minutes = _hours_to_minutes(hours, "session_hours")
        if minutes <= 0 or minutes > DAILY_MINUTES:
            self._skip(task, "session_hours out of range")
            return
        span = SPAN_DAYS_DEFAULT if task.span_days is None else task.span_days
        clamp = ""
        if span < SPAN_DAYS_MIN or span > SPAN_DAYS_MAX:
            clamped = min(SPAN_DAYS_MAX, max(SPAN_DAYS_MIN, span))
            clamp = f"span_days {span} clamped to {clamped}"
            span = clamped
        wait_for = (task.wait_for or "").strip()
        lead = span - 1 if wait_for else span
        first = self._planning_days(earliest, lead, minutes)
        if first is None:
            self._skip(task, "insufficient capacity before horizon")
            return
        last: list[date] = []
        wait_start: date | None = None
        wait_end: date | None = None
        if wait_for:
            wait_days = PLANNING_WAIT_DAYS if task.wait_days is None else task.wait_days
            if wait_days < 1:
                self._skip(task, "wait_days out of range")
                return
            wait_start = first[-1] + timedelta(days=1)
            wait_end = wait_start + timedelta(days=wait_days - 1)
            if wait_end > self.horizon:
                self._skip(task, "no feasible window before horizon")
                return
            last = self._planning_days(wait_end + timedelta(days=1), 1, minutes) or []
            if not last:
                self._skip(task, "insufficient capacity before horizon")
                return
        for day in first:
            self._add_demand(day, minutes)
            self._add_row(task, day, day, minutes, note=clamp)
        if wait_for and wait_start is not None and wait_end is not None:
            self._add_row(
                task,
                wait_start,
                wait_end,
                0,
                wait=True,
                note=wait_for,
                row_type="wait",
            )
            for day in last:
                self._add_demand(day, minutes)
                self._add_row(task, day, day, minutes, note=clamp)

    def _planning_days(self, start: date, count: int, minutes: int) -> list[date] | None:
        """The next ``count`` days that can hold one whole session."""

        if count < 1:
            return []
        days: list[date] = []
        cursor = start if start > self.intake else self.intake
        while len(days) < count:
            if cursor > self.horizon:
                return None
            if self._room(cursor) >= minutes:
                days.append(cursor)
            cursor += timedelta(days=1)
        return days

    def _schedule_sprints(self, tasks: list[_Task]) -> None:
        for task in tasks:
            if task.id in self.scheduled_end:
                continue
            earliest = self._open_after_plan_later(task, self.intake)
            if earliest is None:
                continue
            self._place_sprint(task, earliest)

    def _place_sprint(self, task: _Task, earliest: date) -> None:
        if task.sprint_days is None:
            self._skip(task, "no sprint length")
            return
        if not SPRINT_DAYS_MIN <= task.sprint_days <= SPRINT_DAYS_MAX:
            self._skip(task, "sprint_days out of range")
            return
        predecessors = self._planning_predecessors(task)
        missing = [item.id for item in predecessors if item.id not in self.scheduled_end]
        if missing:
            self._skip(task, _missing_planning_reason(missing))
            return
        start = earliest
        for item in predecessors:
            end = self.scheduled_end[item.id]
            nxt = end + timedelta(days=1)
            if nxt > start:
                start = nxt
        window = self._sprint_window(start, task.sprint_days)
        if window is None:
            self._skip(task, "no feasible window before horizon")
            return
        total = (
            task.est_minutes
            if task.est_minutes is not None
            else task.sprint_days * DAILY_MINUTES
        )
        shares = _spread(total, len(window))
        for day, minutes in zip(window, shares, strict=True):
            self._add_demand(day, minutes)
            self.overlap[day] = self.overlap.get(day, 0) + 1
        self._add_row(task, window[0], window[-1], total)

    def _wait_components(self) -> list[list[_Task]]:
        """Parent-linked groups that contain a wait, lowest id first."""

        ids = {task.id for task in self.tasks}
        adjacent: dict[int, set[int]] = {task_id: set() for task_id in ids}
        for task in self.tasks:
            if task.parent_id in ids:
                adjacent[task.id].add(task.parent_id)
                adjacent[task.parent_id].add(task.id)
        seen: set[int] = set()
        components: list[list[_Task]] = []
        for task in sorted(self.tasks, key=lambda item: item.id):
            if task.id in seen:
                continue
            stack = [task.id]
            found: set[int] = set()
            while stack:
                current = stack.pop()
                if current in seen:
                    continue
                seen.add(current)
                found.add(current)
                stack.extend(adjacent[current] - seen)
            if not any(self.by_id[task_id].kind == "wait" for task_id in found):
                continue
            components.append([self.by_id[task_id] for task_id in sorted(found)])
        return components

    def _schedule_wait_components(self, components: list[list[_Task]]) -> None:
        for members in components:
            self._schedule_wait_component(members)

    def _schedule_wait_component(self, members: list[_Task]) -> None:
        member_ids = {task.id for task in members}
        envelopes = [
            task
            for task in members
            if task.type == "sprint"
            and any(
                other.parent_id == task.id and other.type != "planning"
                for other in members
            )
        ]
        envelope_ids = {task.id for task in envelopes}
        placeable = [
            task
            for task in members
            if task.type not in {"planning", "recurring", "habit-reserved"}
            and task.id not in envelope_ids
            and task.id not in self.deferred
        ]
        placeable_ids = {task.id for task in placeable}
        edges: list[tuple[int, int]] = []
        by_parent: dict[int | None, list[_Task]] = {}
        for task in placeable:
            by_parent.setdefault(task.parent_id, []).append(task)
            parent = self.by_id.get(task.parent_id) if task.parent_id in placeable_ids else None
            if parent is not None and parent.type != "planning":
                edges.append((parent.id, task.id))
        for siblings in by_parent.values():
            siblings.sort(key=self._priority_key)
            for previous, nxt in zip(siblings, siblings[1:]):
                edges.append((previous.id, nxt.id))
        edges = list(dict.fromkeys(edges))
        ordered, leftover = _topo(placeable, edges, self._priority_key)
        cyclic = _cyclic_ids([task.id for task in leftover], edges)
        cycle_text = ", ".join(str(task_id) for task_id in sorted(cyclic))
        failed = {task.id for task in leftover}
        for task in leftover:
            if task.id in cyclic:
                self._skip(task, f"dependency cycle: {cycle_text}")
            else:
                self._skip(task, self._predecessor_reason(task, edges, failed))
        for task in ordered:
            predecessors = self._step_predecessors(task, envelope_ids, edges)
            earliest = self._earliest_after(task, predecessors)
            if earliest is None:
                failed.add(task.id)
                continue
            self._place_task(task, earliest)
            if task.id not in self.scheduled_end:
                failed.add(task.id)
        for envelope in envelopes:
            deferred_child = any(
                other.parent_id == envelope.id and other.id in self.deferred
                for other in members
            )
            if deferred_child:
                self.pending_envelopes.append((envelope, members))
            else:
                self._finish_envelope(envelope, members)

    def _step_predecessors(
        self,
        task: _Task,
        envelope_ids: set[int],
        edges: list[tuple[int, int]],
    ) -> list[int]:
        found = [src for src, dst in edges if dst == task.id]
        parent = self.by_id.get(task.parent_id) if task.parent_id in envelope_ids else None
        if parent is not None and parent.type == "sprint":
            found.extend(gate.id for gate in self._planning_predecessors(parent))
        elif task.type == "sprint":
            found.extend(
                gate.id
                for gate in self._planning_predecessors(task)
                if gate.id not in envelope_ids
            )
        if task.parent_id is not None and task.parent_id not in envelope_ids:
            parent_task = self.by_id.get(task.parent_id)
            if parent_task is not None and parent_task.type == "recurring":
                found.append(parent_task.id)
        ordered: list[int] = []
        for task_id in found:
            if task_id not in ordered:
                ordered.append(task_id)
        return ordered

    def _earliest_after(self, task: _Task, predecessors: list[int]) -> date | None:
        earliest = self.intake
        missing_plans: list[int] = []
        missing_other: list[int] = []
        for task_id in predecessors:
            if task_id not in self.scheduled_end:
                pred = self.by_id.get(task_id)
                if pred is not None and pred.type == "planning":
                    missing_plans.append(task_id)
                else:
                    missing_other.append(task_id)
                continue
            nxt = self.scheduled_end[task_id] + timedelta(days=1)
            if nxt > earliest:
                earliest = nxt
        if missing_plans:
            self._skip(task, _missing_planning_reason(missing_plans))
            return None
        if missing_other:
            self._skip(task, self._missing_predecessor_reason(missing_other))
            return None
        if earliest > self.horizon:
            self._skip(task, "no feasible window before horizon")
            return None
        return earliest

    def _predecessor_reason(
        self,
        task: _Task,
        edges: list[tuple[int, int]],
        failed: set[int],
    ) -> str:
        blocking = [src for src, dst in edges if dst == task.id and src in failed]
        if not blocking:
            return "predecessor was not scheduled"
        return self._missing_predecessor_reason(blocking)

    def _missing_predecessor_reason(self, ids: list[int]) -> str:
        ordered = ", ".join(str(task_id) for task_id in sorted(set(ids)))
        if len(set(ids)) == 1:
            return f"predecessor {ordered} was not scheduled"
        return f"predecessors {ordered} were not scheduled"

    def _finish_envelope(self, envelope: _Task, members: list[_Task]) -> None:
        placed = any(
            other.parent_id == envelope.id and other.id in self.scheduled_end
            for other in members
        )
        if placed:
            return
        reasons = {row.task_id: row.reason for row in self.unscheduled}
        for other in members:
            if other.parent_id == envelope.id and other.id in reasons:
                self._skip(envelope, reasons[other.id])
                return
        self._skip(envelope, "no feasible window before horizon")

    def _place_task(self, task: _Task, earliest: date) -> None:
        if task.id in self.scheduled_end:
            return
        earliest = self._open_after_plan_later(task, earliest)
        if earliest is None:
            return
        if task.kind == "wait":
            self._place_wait(task, earliest)
            return
        if task.type == "sprint":
            self._place_sprint(task, earliest)
            return
        if task.est_minutes is None:
            self._skip(task, "no estimate")
            return
        chunks = self._pour(task.est_minutes, earliest)
        if chunks is None:
            self._skip(task, "insufficient capacity before horizon")
            return
        for day, minutes in chunks:
            self._add_demand(day, minutes)
        start, end, total = _span(chunks)
        self._add_row(task, start, end, total)

    def _place_wait(self, task: _Task, earliest: date) -> None:
        if task.wait_days is None:
            self._skip(task, "missing wait_days")
            return
        if task.wait_days < 1:
            self._skip(task, "wait_days out of range")
            return
        days: list[date] = []
        cursor = earliest
        while len(days) < task.wait_days:
            if cursor > self.horizon:
                self._skip(task, "no feasible window before horizon")
                return
            days.append(cursor)
            cursor += timedelta(days=1)
        # Calendar span only. No day load, no weekly demand, no sprint overlap.
        self._add_row(task, days[0], days[-1], 0, wait=True)

    def _sprint_window(self, earliest: date, sprint_days: int) -> list[date] | None:
        cursor = earliest if earliest > self.intake else self.intake
        while cursor <= self.horizon:
            window = self._occupy(cursor, sprint_days)
            if window is None:
                if cursor not in self.blocked:
                    return None
                cursor += timedelta(days=1)
                continue
            if all(self.overlap.get(day, 0) < MAX_CONCURRENT_SPRINTS for day in window):
                return window
            cursor += timedelta(days=1)
        return None

    def _occupy(self, start: date, sprint_days: int) -> list[date] | None:
        if start < self.intake or start > self.horizon or start in self.blocked:
            return None
        days: list[date] = []
        cursor = start
        while len(days) < sprint_days:
            if cursor > self.horizon:
                return None
            if cursor not in self.blocked:
                days.append(cursor)
            cursor += timedelta(days=1)
        return days

    def _planning_predecessors(self, sprint: _Task) -> list[_Task]:
        found: dict[int, _Task] = {}
        parent = self.by_id.get(sprint.parent_id) if sprint.parent_id is not None else None
        if parent is not None and parent.type == "planning":
            found[parent.id] = parent
        for task in self.tasks:
            if task.type == "planning" and task.parent_id == sprint.id:
                found[task.id] = task
        return [found[key] for key in sorted(found)]

    def _pour(self, minutes: int, earliest: date) -> list[tuple[date, int]] | None:
        """Place ``minutes`` without committing them.

        Pending chunks reduce room inside this pass, so one task cannot
        spend the same weekly pool twice.
        """

        if minutes == 0:
            day = self._first_open(earliest)
            if day is None:
                return None
            return [(day, 0)]
        remaining = minutes
        chunks: list[tuple[date, int]] = []
        pending_week: dict[tuple[int, int], int] = {}
        pending_day: dict[date, int] = {}
        cursor = earliest if earliest > self.intake else self.intake
        while remaining > 0 and cursor <= self.horizon:
            room = self._room(cursor, pending_week, pending_day)
            if room > 0:
                take = room if room < remaining else remaining
                chunks.append((cursor, take))
                pending_day[cursor] = pending_day.get(cursor, 0) + take
                key = _week_key(cursor)
                pending_week[key] = pending_week.get(key, 0) + take
                remaining -= take
            cursor += timedelta(days=1)
        if remaining > 0:
            return None
        return chunks

    def _first_open(self, earliest: date) -> date | None:
        cursor = earliest if earliest > self.intake else self.intake
        while cursor <= self.horizon:
            if cursor not in self.blocked:
                return cursor
            cursor += timedelta(days=1)
        return None

    def _room(
        self,
        day: date,
        pending_week: Mapping[tuple[int, int], int] | None = None,
        pending_day: Mapping[date, int] | None = None,
    ) -> int:
        if day < self.intake or day > self.horizon or day in self.blocked:
            return 0
        key = _week_key(day)
        extra_week = 0 if pending_week is None else pending_week.get(key, 0)
        extra_day = 0 if pending_day is None else pending_day.get(day, 0)
        week_left = self.capacity_minutes - self.week_demand.get(key, 0) - extra_week
        if week_left <= 0:
            return 0
        day_left = DAILY_MINUTES - self.day_load.get(day, 0) - extra_day
        if day_left <= 0:
            return 0
        return week_left if week_left < day_left else day_left

    def _apply_commitments(self) -> None:
        for item in self.commitments:
            if item.day is not None:
                if self.intake <= item.day <= self.horizon:
                    self._add_demand(item.day, item.minutes)
                continue
            if item.week is None:
                continue
            monday = date.fromisocalendar(item.week[0], item.week[1], 1)
            sunday = date.fromisocalendar(item.week[0], item.week[1], 7)
            if sunday < self.intake or monday > self.horizon:
                continue
            key = item.week
            self.week_demand[key] = self.week_demand.get(key, 0) + item.minutes

    def _add_demand(self, day: date, minutes: int) -> None:
        if minutes <= 0:
            return
        self.day_load[day] = self.day_load.get(day, 0) + minutes
        key = _week_key(day)
        self.week_demand[key] = self.week_demand.get(key, 0) + minutes

    def _add_row(
        self,
        task: _Task,
        start: date,
        end: date,
        minutes: int,
        *,
        wait: bool = False,
        note: str = "",
        row_type: str | None = None,
    ) -> None:
        parts: list[str] = []
        if task.deadline is not None and end > task.deadline:
            parts.append("missed deadline")
        if note:
            parts.append(note)
        notes = "; ".join(parts)
        self.rows.append(
            ScheduledRow(
                task_id=task.id,
                title=task.title,
                type=row_type or task.type,
                start=start.isoformat(),
                end=end.isoformat(),
                hours=_minutes_to_hours(minutes),
                notes=notes,
                wait=wait or task.kind == "wait",
                refs=task.refs,
                category_rank=task.category_rank,
                goal_rank=task.list_rank,
                depends_on=task.depends_on if task.shown_depends is None else task.shown_depends,
            )
        )
        previous = self.scheduled_end.get(task.id)
        if previous is None or end > previous:
            self.scheduled_end[task.id] = end

    def _skip(self, task: _Task, reason: str) -> None:
        self.unscheduled.append(
            UnscheduledTask(
                task_id=task.id,
                title=task.title,
                type=task.type,
                reason=reason,
            )
        )

    def _priority_key(self, task: _Task) -> tuple[int, int, int, int, int]:
        if task.goal_id in self.rank_index:
            rank = self.rank_index[task.goal_id]
        else:
            rank = len(self.rank_index)
        if task.deadline is None:
            deadline = date.max.toordinal()
        else:
            deadline = task.deadline.toordinal()
        category = task.category_id if task.category_id is not None else 0
        # Rank 1 is first inside a category. Unranked tasks sort after ranked ones.
        # Category id keeps one category's ranks from ordering another category.
        task_rank = task.task_rank if task.task_rank is not None else 1_000_000_000
        return (rank, deadline, category, task_rank, task.id)

    def _mark_dependencies(self) -> tuple[set[int], list[_Task]]:
        """Record text conditions and cycles. Return ids to skip and tasks to place later."""

        blocked = {row.task_id for row in self.unscheduled}
        for task in self.tasks:
            if task.id in blocked or not task.wait_text:
                continue
            self._skip(task, f"wait_text: {task.wait_text}")
            blocked.add(task.id)
        edges: list[tuple[int, int]] = []
        involved: set[int] = set()
        for task in self.tasks:
            if task.id in blocked:
                continue
            for dep in task.depends_on:
                if dep in blocked or dep not in self.by_id:
                    continue
                edges.append((dep, task.id))
                involved.add(dep)
                involved.add(task.id)
        cyclic = _cyclic_ids(sorted(involved), edges)
        if cyclic:
            text = ", ".join(str(task_id) for task_id in sorted(cyclic))
            for task_id in sorted(cyclic):
                self._skip(self.by_id[task_id], f"dependency cycle: {text}")
                blocked.add(task_id)
        gates = {task.id for task in self.tasks if task.plan_later_for is not None}
        later = [
            task
            for task in self.tasks
            if task.depends_on
            and task.id not in blocked
            and any(dep not in gates for dep in task.depends_on)
        ]
        later.sort(key=self._priority_key)
        return blocked, later

    def _schedule_deferred(self, tasks: list[_Task]) -> None:
        if not tasks:
            return
        ids = {task.id for task in tasks}
        edges = [
            (dep, task.id)
            for task in tasks
            for dep in task.depends_on
            if dep in ids
        ]
        ordered, leftover = _topo(tasks, edges, self._priority_key)
        failed = {task.id for task in leftover}
        cyclic = _cyclic_ids([task.id for task in leftover], edges)
        cycle_text = ", ".join(str(task_id) for task_id in sorted(cyclic))
        for task in leftover:
            if task.id in cyclic:
                self._skip(task, f"dependency cycle: {cycle_text}")
            else:
                self._skip(task, self._predecessor_reason(task, edges, failed))
        for task in ordered:
            if task.id in self.scheduled_end:
                continue
            if task.type == "recurring":
                self._reserve_recurring([task])
                continue
            self._place_task(task, self.intake)

    def _open_after_plan_later(self, task: _Task, earliest: date) -> date | None:
        """Place this step's Plan later block, then return the step's first day."""

        gate = self.plan_later_for.get(task.id)
        if gate is None:
            return self._push_earliest(task, earliest)
        earliest = self._push_earliest(task, earliest, ignore={gate.id})
        if earliest is None:
            return None
        if gate.id not in self.scheduled_end:
            if gate.type == "planning":
                self._commit_planning(gate, earliest)
            else:
                self._commit_flexible(gate, earliest)
        if gate.id not in self.scheduled_end:
            if not any(row.task_id == task.id for row in self.unscheduled):
                reason = next(
                    (row.reason for row in reversed(self.unscheduled) if row.task_id == gate.id),
                    "plan later was not scheduled",
                )
                self._skip(task, reason)
            return None
        return self._push_earliest(task, earliest)

    def _close_plan_later(self) -> None:
        """Report a placeholder whose step never asked for it."""

        reported = {row.task_id for row in self.unscheduled}
        for task in self.tasks:
            if task.plan_later_for is None:
                continue
            if task.id in self.scheduled_end or task.id in reported:
                continue
            reason = next(
                (
                    row.reason
                    for row in self.unscheduled
                    if row.task_id == task.plan_later_for
                ),
                "plan later step was not scheduled",
            )
            self._skip(task, reason)

    def _push_earliest(
        self,
        task: _Task,
        earliest: date,
        *,
        ignore: set[int] | None = None,
    ) -> date | None:
        deps = [
            dep
            for dep in task.depends_on
            if ignore is None or dep not in ignore
        ]
        if not deps:
            return earliest
        unknown = [dep for dep in deps if dep not in self.by_id]
        if unknown:
            self._skip(task, _unknown_dependency_reason(unknown))
            return None
        missing: list[int] = []
        for dep in deps:
            if dep not in self.scheduled_end:
                missing.append(dep)
                continue
            nxt = self.scheduled_end[dep] + timedelta(days=1)
            if nxt > earliest:
                earliest = nxt
        if missing:
            self._skip(task, self._missing_predecessor_reason(missing))
            return None
        if earliest > self.horizon:
            self._skip(task, "no feasible window before horizon")
            return None
        return earliest

    def _result(self) -> PlanResult:
        rows = tuple(
            sorted(
                self.rows,
                key=lambda row: (
                    row.start,
                    _TYPE_ORDER.get(row.type, 9),
                    row.task_id,
                    row.end,
                ),
            )
        )
        unscheduled = tuple(sorted(self.unscheduled, key=lambda row: row.task_id))
        capacity_hours = _minutes_to_hours(self.capacity_minutes)
        overload: list[OverloadWeek] = []
        for key in sorted(self.week_demand):
            demand = self.week_demand[key]
            if demand > self.capacity_minutes:
                overload.append(
                    OverloadWeek(
                        iso_week=_format_week(key),
                        demand_hours=_minutes_to_hours(demand),
                        capacity_hours=capacity_hours,
                    )
                )
        return PlanResult(rows=rows, overload_weeks=tuple(overload), unscheduled=unscheduled)


def _normalize_tasks(tasks: Store | Sequence[Any]) -> list[_Task]:
    if isinstance(tasks, Store):
        raw: Sequence[Any] = tasks.list_tasks()
    elif isinstance(tasks, Mapping) or isinstance(tasks, (str, bytes)):
        raise PlannerError("tasks must be a sequence of tasks or a Store")
    else:
        raw = list(tasks)
    normalized: list[_Task] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        task = _coerce_task(item, index)
        if task.id in seen:
            raise PlannerError(f"duplicate task id: {task.id}")
        seen.add(task.id)
        normalized.append(task)
    return _expand_plan_later(normalized)


def _coerce_task(item: Any, index: int) -> _Task:
    def read(name: str, default: Any = None) -> Any:
        if isinstance(item, Mapping):
            return item.get(name, default)
        return getattr(item, name, default)

    if read("id", None) is None:
        raise PlannerError(f"task at index {index} is missing id")
    if read("title", None) is None:
        raise PlannerError(f"task at index {index} is missing title")
    if read("type", None) is None:
        raise PlannerError(f"task at index {index} is missing type")
    task_id = _require_int(read("id"), f"tasks[{index}].id")
    title = read("title")
    task_type = read("type")
    if not isinstance(title, str):
        raise PlannerError(f"tasks[{index}].title must be a string")
    if not isinstance(task_type, str):
        raise PlannerError(f"tasks[{index}].type must be a string")
    goal_id = _optional_int(read("goal_id"), f"tasks[{index}].goal_id")
    parent_id = _optional_int(read("parent_id"), f"tasks[{index}].parent_id")
    est_minutes = _optional_int(read("est_minutes"), f"tasks[{index}].est_minutes")
    sprint_days = _optional_int(read("sprint_days"), f"tasks[{index}].sprint_days")
    if est_minutes is not None and est_minutes < 0:
        raise PlannerError(f"tasks[{index}].est_minutes cannot be negative")
    recur = read("recur")
    if recur is not None and not isinstance(recur, str):
        raise PlannerError(f"tasks[{index}].recur must be a string or null")
    est_source = read("est_source")
    if est_source is not None and not isinstance(est_source, str):
        est_source = None
    deadline = _optional_deadline(read("deadline"), f"tasks[{index}].deadline")
    kind = _parse_kind(read("kind"), index)
    wait_days = _optional_int(read("wait_days"), f"tasks[{index}].wait_days")
    if wait_days is not None and wait_days < 1:
        raise PlannerError(f"tasks[{index}].wait_days must be a positive integer")
    recur_rule = read("recur_rule")
    if recur_rule is not None and not isinstance(recur_rule, (str, Mapping)):
        raise PlannerError(f"tasks[{index}].recur_rule must be an object, a JSON string, or null")
    category_id = _optional_int(read("category_id"), f"tasks[{index}].category_id")
    depends_on = _parse_depends(read("depends_on"), index)
    wait_text = _parse_wait_text(read("wait_text"), index)
    task_rank = _parse_task_rank(read("goal_rank"), index)
    plan_later = _parse_plan_later(read("plan_later"), index)
    session_hours = _parse_session_hours(read("session_hours"), index)
    span_days = _optional_int(read("span_days"), f"tasks[{index}].span_days")
    wait_for = _parse_wait_for(read("wait_for"), index)
    refs = _parse_refs(read("refs"), index)
    category_rank = _optional_int(read("category_rank"), f"tasks[{index}].category_rank")
    list_rank = _optional_int(read("list_rank"), f"tasks[{index}].list_rank")
    return _Task(
        id=task_id,
        title=title,
        type=task_type,
        goal_id=goal_id,
        parent_id=parent_id,
        est_minutes=est_minutes,
        est_source=est_source,
        sprint_days=sprint_days,
        recur=recur,
        deadline=deadline,
        kind=kind,
        wait_days=wait_days,
        recur_rule=recur_rule,
        category_id=category_id,
        depends_on=depends_on,
        wait_text=wait_text,
        task_rank=task_rank,
        plan_later=plan_later,
        session_hours=session_hours,
        span_days=span_days,
        wait_for=wait_for,
        refs=refs,
        category_rank=0 if category_rank is None else category_rank,
        list_rank=0 if list_rank is None else list_rank,
    )


def _parse_goal_rank(goal_rank: Sequence[int]) -> dict[int, int]:
    if isinstance(goal_rank, (str, bytes)) or not isinstance(goal_rank, Sequence):
        raise PlannerError("goal_rank must be a sequence of goal ids, best first")
    index: dict[int, int] = {}
    for position, goal_id in enumerate(goal_rank):
        parsed = _require_int(goal_id, "goal_rank")
        if parsed in index:
            raise PlannerError(f"duplicate goal id in goal_rank: {parsed}")
        index[parsed] = position
    return index


def _parse_deadlines(
    deadlines: Mapping[Any, date | str] | None,
    known_ids: set[int],
) -> dict[int, date]:
    if deadlines is None:
        return {}
    if not isinstance(deadlines, Mapping):
        raise PlannerError("deadlines must be an object of task id to date")
    parsed: dict[int, date] = {}
    for key, value in deadlines.items():
        task_id = _require_int(key, "deadlines key")
        if task_id not in known_ids:
            raise PlannerError(f"deadline for unknown task {task_id}")
        parsed[task_id] = _parse_date(value, f"deadline for task {task_id}")
    return parsed


def _parse_commitments(
    commitments: Sequence[Mapping[str, Any]],
) -> tuple[_Commitment, ...]:
    if isinstance(commitments, (str, bytes)) or not isinstance(commitments, Sequence):
        raise PlannerError("fixed_commitments must be a list")
    parsed: list[_Commitment] = []
    for index, item in enumerate(commitments):
        if not isinstance(item, Mapping):
            raise PlannerError(f"fixed_commitments[{index}] must be an object")
        if "hours" not in item:
            raise PlannerError(f"fixed_commitments[{index}] is missing hours")
        minutes = _hours_to_minutes(item["hours"], f"fixed_commitments[{index}].hours")
        has_date = item.get("date") is not None
        has_week = item.get("week") is not None
        if has_date == has_week:
            raise PlannerError(
                f"fixed_commitments[{index}] needs exactly one of date or week"
            )
        if has_date:
            parsed.append(
                _Commitment(
                    minutes=minutes,
                    day=_parse_date(item["date"], f"fixed_commitments[{index}].date"),
                )
            )
        else:
            parsed.append(
                _Commitment(minutes=minutes, week=_parse_week(item["week"], index))
            )
    return tuple(parsed)


def _parse_week(value: Any, index: int) -> tuple[int, int]:
    if not isinstance(value, str):
        raise PlannerError(f"fixed_commitments[{index}].week must be YYYY-Www")
    match = _ISO_WEEK.fullmatch(value.strip())
    if match is None:
        raise PlannerError(f"fixed_commitments[{index}].week must be YYYY-Www")
    year = int(match.group(1))
    week = int(match.group(2))
    try:
        date.fromisocalendar(year, week, 1)
    except ValueError as exc:
        raise PlannerError(f"invalid ISO week: {value}") from exc
    return (year, week)


def _parse_recur(text: str | None) -> _Recur | None:
    if text is None:
        return None
    collapsed = " ".join(text.strip().casefold().split())
    collapsed = collapsed.rstrip(".")
    if not collapsed:
        return None
    if collapsed == "daily":
        return _Recur("days", 1)
    if collapsed in {"weekdays", "mon-fri", "monday-friday"}:
        return _Recur("weekdays", 1)
    if collapsed == "weekly":
        return _Recur("weeks", 1)
    if collapsed == "biweekly":
        return _Recur("weeks", 2)
    weekly_on = _RECUR_WEEKLY_ON.fullmatch(collapsed)
    if weekly_on is not None:
        weekday = _WEEKDAYS.get(weekly_on.group(1))
        if weekday is None:
            return None
        return _Recur("weeks", 1, weekday=weekday)
    biweekly_on = _RECUR_BIWEEKLY_ON.fullmatch(collapsed)
    if biweekly_on is not None:
        weekday = _WEEKDAYS.get(biweekly_on.group(1))
        if weekday is None:
            return None
        return _Recur("weeks", 2, weekday=weekday)
    every_days = _RECUR_EVERY_DAYS.fullmatch(collapsed)
    if every_days is not None:
        interval = int(every_days.group(1))
        if interval < 1:
            return None
        return _Recur("days", interval)
    every_weeks = _RECUR_EVERY_WEEKS.fullmatch(collapsed)
    if every_weeks is not None:
        interval = int(every_weeks.group(1))
        if interval < 1:
            return None
        weekday = None
        if every_weeks.group(2) is not None:
            weekday = _WEEKDAYS.get(every_weeks.group(2))
            if weekday is None:
                return None
        return _Recur("weeks", interval, weekday=weekday)
    if collapsed == "monthly":
        return _Recur("months", 1)
    monthly_on = _RECUR_MONTHLY_ON.fullmatch(collapsed)
    if monthly_on is not None:
        day = int(monthly_on.group(1))
        if not 1 <= day <= 31:
            return None
        return _Recur("months", 1, month_day=day)
    every_months = _RECUR_EVERY_MONTHS.fullmatch(collapsed)
    if every_months is not None:
        interval = int(every_months.group(1))
        if interval < 1:
            return None
        month_day = None
        if every_months.group(2) is not None:
            month_day = int(every_months.group(2))
            if not 1 <= month_day <= 31:
                return None
        return _Recur("months", interval, month_day=month_day)
    return None


def _occurrences(rule: _Recur, intake: date, horizon: date) -> list[date]:
    if rule.kind == "days":
        step = timedelta(days=rule.interval)
        cursor = intake
        found: list[date] = []
        while cursor <= horizon:
            found.append(cursor)
            cursor += step
        return found
    if rule.kind == "weekdays":
        found = []
        cursor = intake
        while cursor <= horizon:
            if cursor.weekday() < 5:
                found.append(cursor)
            cursor += timedelta(days=1)
        return found
    if rule.kind == "weeks":
        weekday = intake.weekday() if rule.weekday is None else rule.weekday
        delta = (weekday - intake.weekday()) % 7
        cursor = intake + timedelta(days=delta)
        step = timedelta(days=7 * rule.interval)
        found = []
        while cursor <= horizon:
            found.append(cursor)
            cursor += step
        return found
    day_of_month = intake.day if rule.month_day is None else rule.month_day
    year, month = intake.year, intake.month
    found = []
    while True:
        current = _clamp_month_day(year, month, day_of_month)
        if current > horizon:
            break
        if current >= intake:
            found.append(current)
        year, month = _add_months(year, month, rule.interval)
    return found


def _clamp_month_day(year: int, month: int, day: int) -> date:
    if month == 12:
        first_next = date(year + 1, 1, 1)
    else:
        first_next = date(year, month + 1, 1)
    last = (first_next - timedelta(days=1)).day
    return date(year, month, day if day < last else last)


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + count
    return index // 12, index % 12 + 1


def _parse_kind(value: Any, index: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PlannerError(f"tasks[{index}].kind must be 'wait' or null")
    kind = value.strip().casefold()
    if not kind:
        return None
    if kind != "wait":
        raise PlannerError(f"tasks[{index}].kind must be 'wait' or null")
    return "wait"


def _topo(
    nodes: list[_Task],
    edges: list[tuple[int, int]],
    priority,
) -> tuple[list[_Task], list[_Task]]:
    """Kahn's order. The second list is the unscheduled remainder (a cycle)."""

    node_ids = {task.id for task in nodes}
    incoming = {task.id: 0 for task in nodes}
    outgoing: dict[int, list[int]] = {task.id: [] for task in nodes}
    for src, dst in edges:
        if src not in node_ids or dst not in node_ids:
            continue
        outgoing[src].append(dst)
        incoming[dst] += 1
    by_id = {task.id: task for task in nodes}
    ready = [by_id[task_id] for task_id, count in incoming.items() if count == 0]
    ready.sort(key=priority)
    ordered: list[_Task] = []
    while ready:
        current = ready.pop(0)
        ordered.append(current)
        for nxt in outgoing[current.id]:
            incoming[nxt] -= 1
            if incoming[nxt] == 0:
                ready.append(by_id[nxt])
        ready.sort(key=priority)
    leftover = [by_id[task_id] for task_id, count in incoming.items() if count > 0]
    leftover.sort(key=lambda task: task.id)
    return ordered, leftover


def _cyclic_ids(leftover: list[int], edges: list[tuple[int, int]]) -> set[int]:
    """Nodes in ``leftover`` that sit on a directed cycle."""

    ids = set(leftover)
    adjacent: dict[int, list[int]] = {task_id: [] for task_id in ids}
    for src, dst in edges:
        if src in ids and dst in ids:
            adjacent[src].append(dst)
    color = {task_id: 0 for task_id in ids}
    cyclic: set[int] = set()

    def walk(node: int, stack: list[int]) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in adjacent[node]:
            if color[nxt] == 1:
                cyclic.update(stack[stack.index(nxt) :])
            elif color[nxt] == 0:
                walk(nxt, stack)
        stack.pop()
        color[node] = 2

    for task_id in leftover:
        if color[task_id] == 0:
            walk(task_id, [])
    return cyclic


def _expand_plan_later(tasks: list[_Task]) -> list[_Task]:
    """Insert one Plan later placeholder before each flagged step.

    Placeholder ids are ``max(id) + 1`` upward, in step-id order. The step
    depends on its placeholder. The placeholder itself has no dependencies,
    so it can be placed immediately before the step once the step's other
    predecessors have ended.
    """

    links = plan_later_placeholder_ids(tasks)
    if not links:
        return tasks
    by_id = {task.id: task for task in tasks}
    created: list[_Task] = []
    for step_id, placeholder_id in sorted(links.items(), key=lambda item: item[1]):
        task = by_id[step_id]
        created.append(
            _Task(
                id=placeholder_id,
                title=PLAN_LATER_TITLE,
                type="planning",
                goal_id=task.goal_id,
                parent_id=None,
                est_minutes=None,
                est_source=PLAN_LATER_SOURCE,
                sprint_days=None,
                recur=None,
                deadline=task.deadline,
                category_id=task.category_id,
                depends_on=(),
                task_rank=task.task_rank,
                plan_later=False,
                plan_later_for=task.id,
                session_hours=task.session_hours,
                span_days=task.span_days,
                wait_for=task.wait_for,
                wait_days=task.wait_days,
                refs=task.refs,
                category_rank=task.category_rank,
                list_rank=task.list_rank,
                shown_depends=task.depends_on,
            )
        )
        task.depends_on = task.depends_on + (placeholder_id,)
    return tasks + created


def plan_later_placeholder_ids(tasks: Sequence[Any]) -> dict[int, int]:
    """Map each ``plan_later`` step id to the placeholder id ``plan`` inserts."""

    flagged: list[int] = []
    seen: list[int] = []
    for index, item in enumerate(tasks):
        if isinstance(item, Mapping):
            task_id = item.get("id")
            flagged_value = item.get("plan_later")
        else:
            task_id = getattr(item, "id", None)
            flagged_value = getattr(item, "plan_later", None)
        if task_id is None:
            continue
        parsed = _require_int(task_id, f"tasks[{index}].id")
        seen.append(parsed)
        if _parse_plan_later(flagged_value, index):
            flagged.append(parsed)
    if not flagged or not seen:
        return {}
    flagged.sort()
    next_id = max(seen) + 1
    return {step_id: next_id + offset for offset, step_id in enumerate(flagged)}


def _parse_plan_later(value: Any, index: int) -> bool:
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, int) and value in (0, 1):
        return value == 1
    raise PlannerError(f"tasks[{index}].plan_later must be true or false")


def _parse_depends(value: Any, index: int) -> tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ()
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise PlannerError(
                f"tasks[{index}].depends_on must be a list of task ids"
            ) from exc
    if isinstance(value, int) and not isinstance(value, bool):
        value = [value]
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise PlannerError(f"tasks[{index}].depends_on must be a list of task ids")
    found: list[int] = []
    for item in value:
        parsed = _require_int(item, f"tasks[{index}].depends_on")
        if parsed not in found:
            found.append(parsed)
    return tuple(found)


def _parse_wait_text(value: Any, index: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PlannerError(f"tasks[{index}].wait_text must be a string or null")
    text = value.strip()
    return text or None


def _parse_task_rank(value: Any, index: int) -> int | None:
    if value is None:
        return None
    parsed = _require_int(value, f"tasks[{index}].goal_rank")
    if parsed < 1:
        raise PlannerError(f"tasks[{index}].goal_rank must be a positive integer")
    return parsed


def _unknown_dependency_reason(ids: list[int]) -> str:
    ordered = ", ".join(str(task_id) for task_id in sorted(set(ids)))
    if len(set(ids)) == 1:
        return f"depends on unknown task {ordered}"
    return f"depends on unknown tasks {ordered}"


def _missing_planning_reason(ids: list[int]) -> str:
    ordered = ", ".join(str(task_id) for task_id in sorted(ids))
    if len(ids) == 1:
        return f"planning task {ordered} was not scheduled"
    return f"planning tasks {ordered} were not scheduled"


def _span(chunks: list[tuple[date, int]]) -> tuple[date, date, int]:
    start = chunks[0][0]
    end = chunks[-1][0]
    total = sum(minutes for _, minutes in chunks)
    return start, end, total


def _spread(total: int, count: int) -> list[int]:
    if count <= 0:
        raise PlannerError("sprint length must be positive")
    if total < 0:
        raise PlannerError("sprint duration cannot be negative")
    base, remainder = divmod(total, count)
    return [base + (1 if index < remainder else 0) for index in range(count)]


def _days_from_minutes(minutes: int) -> int | None:
    if minutes <= 0 or minutes % DAILY_MINUTES != 0:
        return None
    days = minutes // DAILY_MINUTES
    if SPRINT_DAYS_MIN <= days <= SPRINT_DAYS_MAX:
        return days
    return None


def _default_horizon(intake: date) -> date:
    anniversary = _add_years(intake, 1)
    return anniversary - timedelta(days=1)


def _add_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def _week_key(day: date) -> tuple[int, int]:
    iso = day.isocalendar()
    return (iso.year, iso.week)


def _format_week(key: tuple[int, int]) -> str:
    return f"{key[0]}-W{key[1]:02d}"


def _parse_date(value: date | str, label: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    raise PlannerError(f"invalid {label}: {value!r}")


def _optional_deadline(value: Any, label: str) -> date | None:
    if value is None or value == "":
        return None
    return _parse_date(value, label)


def _hours_to_minutes(hours: Any, label: str) -> int:
    if isinstance(hours, bool) or not isinstance(hours, (int, float)):
        raise PlannerError(f"{label} must be a number of hours")
    if isinstance(hours, float) and not math.isfinite(hours):
        raise PlannerError(f"{label} must be a finite number of hours")
    if hours < 0:
        raise PlannerError(f"{label} cannot be negative")
    quantized = (Decimal(str(hours)) * Decimal(60)).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_EVEN,
    )
    return int(quantized)


def _minutes_to_hours(minutes: int) -> float:
    return float(minutes) / 60.0


def _parse_session_hours(value: Any, index: int) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlannerError(f"tasks[{index}].session_hours must be a number")
    return float(value)


def _parse_wait_for(value: Any, index: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PlannerError(f"tasks[{index}].wait_for must be a string or null")
    text = value.strip()
    return text or None


def _parse_refs(value: Any, index: int) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, (bytes, bytearray)) or not isinstance(value, Sequence):
        raise PlannerError(f"tasks[{index}].refs must be a list of strings")
    found: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PlannerError(f"tasks[{index}].refs must be a list of strings")
        token = item.strip()
        if token not in found:
            found.append(token)
    return tuple(found)


def _require_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise PlannerError(f"{label} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
            return int(text)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise PlannerError(f"{label} must be an integer")


def _optional_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    return _require_int(value, label)


if __name__ == "__main__":
    sys.exit(main())
