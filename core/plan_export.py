"""Export one stored plan as JSON, TSV, or iCalendar.

Python 3.12 standard library only. A plan id is the ``category.plan``
string. The plan exists when at least one category uses that exact value
(case-sensitive, not trimmed). Tasks that belong to those categories, or
to a goal in those categories, are scheduled together. Categories with a
different ``plan`` value are a different export. The empty string is a
legal id in the store but the HTTP route cannot name it; give a plan a
non-empty id.

Dates in the export are the planner's dates. ``task.start`` and
``task.end`` stored on a row are not the schedule. Intake, horizon,
weekly capacity, and blocked dates are not columns in the store. Pass
them to :func:`schedule_plan`. :func:`register` reads the same values
from the query string.

JSON
----
``render_json`` is ``PlanResult.to_json()``: ``rows``, ``overload_weeks``,
and ``unscheduled``. One JSON row per scheduled planner row. A recurring
task has one row per occurrence. Each row also carries ``category_rank``
(1 is the first category in the plan), ``goal_rank`` (1 is the first goal
in that category), and ``depends_on`` (task ids, ``[]`` when none).

On the dev server the same route reads the plan items
``POST /api/plan/generate`` stored. The file id is that response's
``id`` (``plan-<intake id>``, for example ``plan-house.json``). This
module is the only one that registers the route. An id that is not a
generated dev plan and not a store plan is 404 ``unknown plan``.

TSV
---
``render_tsv`` is UTF-8, ``\\n`` line endings, one data row per scheduled
planner row, in the planner's row order. Unscheduled tasks are omitted
(they are in the JSON). The header is exactly::

    id, title, category, type, start, end, h_per_week, est_source,
    goal, depends_on, cost, source_note, wait, refs

separated by tab characters. ``refs`` is the last column. The earlier
columns stay in this order.

================  ============================================================
Column            Meaning
================  ============================================================
``id``            Task id, decimal integer.
``title``         Task title.
``category``      Category name, or empty when the task has none.
``type``          ``planning``, ``work``, ``sprint``, ``recurring``,
                  ``habit-reserved``, or ``wait``. Habit-reserved tasks are
                  not scheduled, so they do not appear. A stored task whose
                  ``kind`` is ``wait`` is exported as ``wait``.
``start``         First occupied day, ``YYYY-MM-DD``.
``end``           Last occupied day, ``YYYY-MM-DD``. For one occurrence of a
                  recurring task, ``start`` equals ``end``.
``h_per_week``    Allocated hours divided by the number of distinct ISO
                  weeks from ``start`` through ``end`` inclusive. Numeric,
                  no exponent, trailing zeros removed, at most 6 decimal
                  places.
``est_source``    Estimate source after the planner's fill rules (stored
                  value, ``sprint_days`` when a sprint length supplies the
                  minutes, or the estimate spell). Empty when there is none.
``goal``          Goal name, or empty when the task has none.
``depends_on``    Comma-separated task ids, ascending, no spaces. Explicit
                  ``depends_on`` ids that are in this plan, the parent id
                  when that parent is in this plan, plus, for a sprint, the
                  planning tasks that gate it. A ``plan_later`` step also
                  lists its ``Plan later`` placeholder. Empty when there
                  are none. An id that is not in the plan is omitted.
``cost``          Sum of linked ``purchase.amount`` values (integer minor
                  units, cents when the currency is USD). A task with a goal
                  is linked to purchases with that ``goal_id``. A task with
                  no goal is linked to purchases with its ``category_id`` and
                  a null goal. Empty when nothing is linked. ``0`` when
                  linked rows sum to zero. One currency is a bare integer
                  (leading ``-`` if negative). Mixed currencies are
                  ``amount CODE`` pairs, comma-separated, sorted by code.
``source_note``   Stored ``source_note``, or empty.
``wait``          ``true`` when the row is a wait (``kind`` ``wait``, or a
                  planning task's ``wait_for`` gap), otherwise ``false``.
                  A wait occupies calendar days and adds no hours.
``refs``          Comma-separated note ids linked to the task, or empty.
================  ============================================================

Tabs, newlines, and backslashes inside a value are escaped so a row stays
on one physical line: ``\\`` becomes ``\\\\``, CR and LF become ``\\n``,
and tab becomes ``\\t``. Other characters, including commas, are copied
through. There is no quoting.

iCalendar
---------
``render_ics`` is hand-written RFC 5545 text. ``VCALENDAR`` with
``VERSION:2.0`` and ``PRODID:-//WizardOS//Plan Export//EN``. CRLF line
endings. Lines fold at 75 octets on character boundaries; a continuation
line starts with a space. Text values escape ``\\``, ``;``, ``,``, and
newlines.

Every scheduled task is one all-day ``VEVENT`` (sprints included).
A wait is an all-day event whose ``SUMMARY`` is ``Waiting`` and whose
``TRANSP`` is ``TRANSPARENT``, so it does not block free time. Other
events leave ``TRANSP`` unset (opaque).
``DTSTART;VALUE=DATE`` is the planner start. ``DTEND;VALUE=DATE`` is
exclusive: the day after the planner end. A sprint span can cover a
blocked day that sits between the first and last occupied day; the event
is still one block. Recurring tasks collapse to one event.
``DTSTART`` is the first scheduled occurrence and ``DTEND`` is the day
after that. A recurring task with ``recur_rule`` does not use ``RRULE``.
``DTSTART`` is its first session and later sessions are one ``RDATE``.
``RRULE`` is translated from the planner's ``recur`` text
(see below) with ``UNTIL`` set to the last scheduled occurrence
(inclusive, a date). ``EXDATE`` lists rule dates in that range that the
planner omitted (a blocked date). ``RDATE`` lists scheduled dates the
rule would not emit. The planner clamps a missing day of month (31 in
February) to the month's last day; RFC 5545 ignores that invalid date, so
the clamped day is an ``RDATE``.

``UID`` is ``<plan-token>-task-<id>@wizardos``. The token keeps ASCII
letters, digits, and hyphens from the plan id and turns every other run
of characters into one hyphen. ``DTSTAMP`` is UTC ``YYYYMMDDTHHMMSSZ``
and is the same on every event. Pass ``dtstamp`` to freeze it.

===============================  ============================================
Recur text                       RRULE
===============================  ============================================
``daily``                        ``FREQ=DAILY``
``weekdays`` / ``mon-fri`` /     ``FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR``
``monday-friday``
``weekly``                       ``FREQ=WEEKLY``
``weekly on <weekday>``          ``FREQ=WEEKLY;BYDAY=<XX>``
``biweekly``                     ``FREQ=WEEKLY;INTERVAL=2``
``biweekly on <weekday>``        ``FREQ=WEEKLY;INTERVAL=2;BYDAY=<XX>``
``every <N> days``               ``FREQ=DAILY;INTERVAL=<N>``
``every <N> weeks``              ``FREQ=WEEKLY;INTERVAL=<N>``
``every <N> weeks on <weekday>`` ``FREQ=WEEKLY;INTERVAL=<N>;BYDAY=<XX>``
``monthly``                      ``FREQ=MONTHLY``
``monthly on day <D>``           ``FREQ=MONTHLY;BYMONTHDAY=<D>``
``every <N> months``             ``FREQ=MONTHLY;INTERVAL=<N>``
``every <N> months on day <D>``  ``FREQ=MONTHLY;INTERVAL=<N>;BYMONTHDAY=<D>``
===============================  ============================================

``INTERVAL`` is omitted when it is 1. An unsupported ``recur`` is not
scheduled, so it has no event. ``DTSTAMP`` defaults to the current UTC
time when the caller does not inject one.

HTTP
----
:func:`register` mounts the export on a router with
``router.add(method, pattern, handler)``. It does not import
``wizardos.core.server``. That router's ``{name}`` captures one whole
path segment, so the three URLs share one pattern,
``GET /api/plan/{plan_file}``. The segment is ``<id>.json``,
``<id>.tsv``, or ``<id>.ics`` (lowercase). Any other segment is 404.

The handler reads ``request.params``, ``request.query`` (values are
lists, as from ``urllib.parse.parse_qs``), and ``request.config.store``
(a :class:`core.tasks.Store`). It returns an object with ``status``,
``payload``, ``headers``, and ``content_type``. When
``wizardos.core.server.Response`` imports, that class is used so the
server keeps the content type. Bytes are the renderer output, not a
re-encoded JSON document.

================  ============================================================
Query             Meaning
================  ============================================================
``intake_date``   ``YYYY-MM-DD``. Default: the current UTC date.
``horizon_end``   ``YYYY-MM-DD``. Default: the planner's anniversary horizon.
``hours_per_week`` Weekly pool. Default: 40.
``goal_rank``     Comma-separated goal ids, best first. Default: category
                  sort order, then category id, then goal id.
``blocked_dates`` Comma-separated ``YYYY-MM-DD`` days.
``dtstamp``       ``YYYYMMDDTHHMMSSZ``, used only by ``.ics``. Default: now.
================  ============================================================

An unknown plan id is 404 ``unknown plan``. A bad parameter is 400
``bad request: ...``. Both are ``text/plain; charset=utf-8``. Content
types for the three formats are ``application/json``,
``text/tab-separated-values``, and ``text/calendar``, each with
``charset=utf-8``. A method other than GET is the router's 405.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Any

from core.planner import (
    PLAN_LATER_SOURCE,
    PLAN_LATER_TITLE,
    PlanResult,
    PlannerError,
    ScheduledRow,
    _Recur,
    _parse_recur,
    plan,
    plan_later_placeholder_ids,
)
from core.tasks import Store, Task

# Importing the planner inserts the spell directory on sys.path.
from estimate_task_duration import estimate_task_duration  # noqa: E402

PRODID = "-//WizardOS//Plan Export//EN"
TSV_COLUMNS: tuple[str, ...] = (
    "id",
    "title",
    "category",
    "type",
    "start",
    "end",
    "h_per_week",
    "est_source",
    "goal",
    "depends_on",
    "cost",
    "source_note",
    "wait",
    "refs",
)
_TSV_HEADER = "\t".join(TSV_COLUMNS)

_BYDAY = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_WEEKDAY_RULE = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
_UID_SAFE = re.compile(r"[^A-Za-z0-9-]+")


class PlanExportError(ValueError):
    """The export request itself is invalid."""


@dataclass(frozen=True, slots=True)
class TaskMeta:
    """Task fields the TSV and calendar need and the planner row does not carry."""

    id: int
    title: str
    type: str
    category: str
    goal: str
    est_source: str
    source_note: str
    recur: str | None
    depends_on: tuple[int, ...]
    cost: str
    uses_recur_rule: bool = False
    refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScheduledPlan:
    """One plan after scheduling. ``None`` from :func:`schedule_plan` means unknown id."""

    plan_id: str
    result: PlanResult
    tasks: Mapping[int, TaskMeta]


def schedule_plan(
    store: Store,
    plan_id: str,
    *,
    intake_date: date | str | None = None,
    horizon_end: date | str | None = None,
    hours_per_week: float | int = 40,
    goal_rank: Sequence[int] | None = None,
    blocked_dates: Sequence[date | str] | None = None,
    fixed_commitments: Sequence[Mapping[str, Any]] | None = None,
    deadlines: Mapping[Any, date | str] | None = None,
    past_durations: str | None = None,
) -> ScheduledPlan | None:
    """Schedule the tasks in ``plan_id``. Return None when the id is unknown.

    ``goal_rank`` defaults to the plan's goals, best first: category
    ``sort_order``, then category id, then goal id. ``intake_date``
    defaults to the current UTC date. Other arguments are the planner's.
    """

    if not isinstance(plan_id, str):
        return None
    categories = store.list_categories(plan=plan_id)
    if not categories:
        return None
    category_ids = {row.id for row in categories}
    category_name = {row.id: row.name for row in categories}
    goals = [row for row in store.list_goals() if row.category_id in category_ids]
    goal_name = {row.id: row.name for row in goals}
    goal_ids = set(goal_name)
    tasks = [
        row
        for row in store.list_tasks()
        if row.category_id in category_ids or (row.goal_id is not None and row.goal_id in goal_ids)
    ]
    by_id = {row.id: row for row in tasks}
    purchases = [
        row
        for row in store.list_purchases()
        if row.category_id in category_ids or (row.goal_id is not None and row.goal_id in goal_ids)
    ]
    if goal_rank is None:
        category_sort = {row.id: (row.sort_order, row.id) for row in categories}
        ordered = sorted(
            goals,
            key=lambda row: (*category_sort[row.category_id], row.id),
        )
        rank: Sequence[int] = [row.id for row in ordered]
    else:
        rank = goal_rank
    intake = (
        datetime.now(timezone.utc).date()
        if intake_date is None
        else intake_date
    )
    category_rank = {
        row.id: index
        for index, row in enumerate(
            sorted(categories, key=lambda item: (item.sort_order, item.id)),
            start=1,
        )
    }
    goals_by_category: dict[int, list[Any]] = {}
    for goal in goals:
        goals_by_category.setdefault(goal.category_id, []).append(goal)
    goal_list_rank: dict[int, int] = {}
    for rows in goals_by_category.values():
        for index, goal in enumerate(sorted(rows, key=lambda item: item.id), start=1):
            goal_list_rank[goal.id] = index
    payloads = [
        _task_payload(row, category_rank=category_rank, goal_list_rank=goal_list_rank)
        for row in tasks
    ]
    result = plan(
        payloads,
        intake_date=intake,
        horizon_end=horizon_end,
        hours_per_week=hours_per_week,
        goal_rank=rank,
        blocked_dates=blocked_dates,
        fixed_commitments=fixed_commitments,
        deadlines=deadlines,
        past_durations=past_durations,
    )
    meta = {
        row.id: _task_meta(row, by_id, purchases, category_name, goal_name, past_durations)
        for row in tasks
    }
    meta = _with_plan_later(tasks, meta)
    return ScheduledPlan(plan_id=plan_id, result=result, tasks=meta)


def render_json(scheduled: ScheduledPlan) -> bytes:
    """UTF-8 JSON: planner rows, overload weeks, and unscheduled tasks."""

    return scheduled.result.to_json().encode("utf-8")


def render_tsv(scheduled: ScheduledPlan) -> bytes:
    """UTF-8 TSV with the fixed header and one row per scheduled planner row."""

    lines = [_TSV_HEADER]
    for row in scheduled.result.rows:
        meta = scheduled.tasks[row.task_id]
        start = date.fromisoformat(row.start)
        end = date.fromisoformat(row.end)
        values = (
            str(row.task_id),
            meta.title,
            meta.category,
            row.type,
            row.start,
            row.end,
            _format_hours(_hours_to_minutes(row.hours), _iso_weeks(start, end)),
            meta.est_source,
            meta.goal,
            ",".join(str(task_id) for task_id in meta.depends_on),
            meta.cost,
            meta.source_note,
            "true" if row.wait else "false",
            ",".join(meta.refs),
        )
        lines.append("\t".join(_escape_tsv(value) for value in values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_ics(scheduled: ScheduledPlan, *, dtstamp: datetime | None = None) -> bytes:
    """UTF-8 RFC 5545 calendar. ``dtstamp`` is UTC and defaults to now."""

    stamp = _format_dtstamp(dtstamp)
    groups = _events(scheduled)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for group in groups:
        lines.extend(_event_lines(scheduled, group, stamp))
    lines.append("END:VCALENDAR")
    folded: list[str] = []
    for line in lines:
        folded.extend(_fold_line(line))
    return ("\r\n".join(folded) + "\r\n").encode("utf-8")


def recur_to_rrule(text: str | None) -> str | None:
    """Translate a planner ``recur`` string into an RRULE value, without UNTIL.

    Return None when the text is missing or the planner would not schedule it.
    """

    rule = _parse_recur(text)
    if rule is None:
        return None
    return _rrule_body(rule)


def _task_payload(
    task: Task,
    *,
    category_rank: Mapping[int, int] | None = None,
    goal_list_rank: Mapping[int, int] | None = None,
) -> dict[str, Any]:
    cat_rank = 0
    if category_rank is not None and task.category_id is not None:
        cat_rank = category_rank.get(task.category_id, 0)
    list_rank = 0
    if goal_list_rank is not None and task.goal_id is not None:
        list_rank = goal_list_rank.get(task.goal_id, 0)
    return {
        "id": task.id,
        "title": task.title,
        "type": task.type,
        "goal_id": task.goal_id,
        "parent_id": task.parent_id,
        "est_minutes": task.est_minutes,
        "est_source": task.est_source,
        "sprint_days": task.sprint_days,
        "recur": task.recur,
        "kind": task.kind,
        "wait_days": task.wait_days,
        "recur_rule": task.recur_rule,
        "category_id": task.category_id,
        "depends_on": list(task.depends_on),
        "wait_text": task.wait_text,
        "goal_rank": task.goal_rank,
        "plan_later": task.plan_later,
        "session_hours": task.session_hours,
        "span_days": task.span_days,
        "wait_for": task.wait_for,
        "refs": list(task.refs),
        "category_rank": cat_rank,
        "list_rank": list_rank,
    }


def _task_meta(
    task: Task,
    by_id: Mapping[int, Task],
    purchases: Sequence[Any],
    category_name: Mapping[int, str],
    goal_name: Mapping[int, str],
    past_durations: str | None,
) -> TaskMeta:
    category = ""
    if task.category_id is not None:
        category = category_name.get(task.category_id, "")
    goal = ""
    if task.goal_id is not None:
        goal = goal_name.get(task.goal_id, "")
    shown_type = "wait" if task.kind == "wait" or task.type == "wait" else task.type
    return TaskMeta(
        id=task.id,
        title=task.title,
        type=shown_type,
        category=category,
        goal=goal,
        est_source=_est_source(task, past_durations),
        source_note=task.source_note or "",
        recur=task.recur,
        depends_on=_depends_on(task, by_id),
        cost=_cost(task, purchases),
        uses_recur_rule=bool(task.recur_rule),
        refs=tuple(task.refs),
    )


def _with_plan_later(
    tasks: Sequence[Task],
    meta: dict[int, TaskMeta],
) -> dict[int, TaskMeta]:
    """Add Plan later rows and point each flagged step at its placeholder."""

    links = plan_later_placeholder_ids(tasks)
    if not links:
        return meta
    merged = dict(meta)
    for step_id, placeholder_id in links.items():
        step = merged[step_id]
        merged[step_id] = TaskMeta(
            id=step.id,
            title=step.title,
            type=step.type,
            category=step.category,
            goal=step.goal,
            est_source=step.est_source,
            source_note=step.source_note,
            recur=step.recur,
            depends_on=tuple(sorted(set(step.depends_on) | {placeholder_id})),
            cost=step.cost,
            uses_recur_rule=step.uses_recur_rule,
            refs=step.refs,
        )
        merged[placeholder_id] = TaskMeta(
            id=placeholder_id,
            title=PLAN_LATER_TITLE,
            type="planning",
            category=step.category,
            goal=step.goal,
            est_source=PLAN_LATER_SOURCE,
            source_note=step.source_note,
            recur=None,
            depends_on=(),
            cost="",
            refs=step.refs,
        )
    return merged


def _est_source(task: Task, past_durations: str | None) -> str:
    """Match the source string the planner would keep or fill in."""

    if task.kind == "wait" or task.type == "wait":
        return task.est_source or ""
    if task.type == "sprint" and task.sprint_days is not None and task.est_minutes is None:
        return task.est_source or "sprint_days"
    if task.est_minutes is None:
        estimate = estimate_task_duration(task.title, task.type, past_durations)
        return estimate.est_source or ""
    return task.est_source or ""


def _depends_on(task: Task, by_id: Mapping[int, Task]) -> tuple[int, ...]:
    found: set[int] = set()
    for dep in task.depends_on:
        if dep in by_id:
            found.add(dep)
    if task.parent_id is not None and task.parent_id in by_id:
        found.add(task.parent_id)
    if task.type == "sprint":
        parent = by_id.get(task.parent_id) if task.parent_id is not None else None
        if parent is not None and parent.type == "planning":
            found.add(parent.id)
        for other in by_id.values():
            if other.type == "planning" and other.parent_id == task.id:
                found.add(other.id)
    return tuple(sorted(found))


def _cost(task: Task, purchases: Sequence[Any]) -> str:
    if task.goal_id is not None:
        linked = [row for row in purchases if row.goal_id == task.goal_id]
    elif task.category_id is not None:
        linked = [
            row
            for row in purchases
            if row.category_id == task.category_id and row.goal_id is None
        ]
    else:
        linked = []
    if not linked:
        return ""
    totals: dict[str, int] = {}
    for row in linked:
        totals[row.currency] = totals.get(row.currency, 0) + int(row.amount)
    if len(totals) == 1:
        return str(next(iter(totals.values())))
    parts = [f"{totals[code]} {code}" for code in sorted(totals)]
    return ",".join(parts)


def _iso_weeks(start: date, end: date) -> int:
    found: set[tuple[int, int]] = set()
    cursor = start
    while cursor <= end:
        iso = cursor.isocalendar()
        found.add((iso.year, iso.week))
        cursor += timedelta(days=1)
    return len(found)


def _hours_to_minutes(hours: float) -> int:
    return int(round(hours * 60))


def _format_hours(minutes: int, weeks: int) -> str:
    if weeks < 1:
        weeks = 1
    value = Decimal(minutes) / (Decimal(60) * Decimal(weeks))
    quantized = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    text = format(quantized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in {"", "-0"}:
        return "0"
    return text


def _escape_tsv(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
        .replace("\t", "\\t")
    )


def _escape_text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
        .replace(";", "\\;")
        .replace(",", "\\,")
    )


@dataclass(frozen=True, slots=True)
class _Event:
    task_id: int
    start: date
    end: date
    hours: float
    notes: str
    occurrences: tuple[date, ...]
    wait: bool = False
    uid_suffix: str = ""


def _events(scheduled: ScheduledPlan) -> list[_Event]:
    grouped: dict[tuple[int, bool], list[Any]] = {}
    for row in scheduled.result.rows:
        grouped.setdefault((row.task_id, bool(row.wait)), []).append(row)
    waiting_ids = {task_id for task_id, waiting in grouped if waiting}
    working_ids = {task_id for task_id, waiting in grouped if not waiting}
    mixed = waiting_ids & working_ids
    events: list[_Event] = []
    for (task_id, waiting), rows in grouped.items():
        meta = scheduled.tasks[task_id]
        occurrences = tuple(date.fromisoformat(row.start) for row in rows)
        notes = next((row.notes for row in rows if row.notes), "")
        suffix = "-wait" if waiting and task_id in mixed else ""
        if meta.type == "recurring" and not waiting:
            events.append(
                _Event(
                    task_id=task_id,
                    start=occurrences[0],
                    end=occurrences[0],
                    hours=rows[0].hours,
                    notes=notes,
                    occurrences=occurrences,
                    wait=False,
                    uid_suffix=suffix,
                )
            )
        else:
            events.append(
                _Event(
                    task_id=task_id,
                    start=date.fromisoformat(rows[0].start),
                    end=date.fromisoformat(rows[-1].end),
                    hours=sum(row.hours for row in rows),
                    notes=notes,
                    occurrences=(),
                    wait=waiting,
                    uid_suffix=suffix,
                )
            )
    events.sort(key=lambda item: (item.start, item.task_id, item.wait))
    return events


def _event_lines(scheduled: ScheduledPlan, event: _Event, stamp: str) -> list[str]:
    meta = scheduled.tasks[event.task_id]
    summary = "Waiting" if event.wait else meta.title
    lines = [
        "BEGIN:VEVENT",
        f"UID:{_uid(scheduled.plan_id, event.task_id, suffix=event.uid_suffix)}",
        f"DTSTAMP:{stamp}",
        f"DTSTART;VALUE=DATE:{_ics_date(event.start)}",
        f"DTEND;VALUE=DATE:{_ics_date(event.end + timedelta(days=1))}",
        f"SUMMARY:{_escape_text(summary)}",
    ]
    if event.wait:
        lines.append("TRANSP:TRANSPARENT")
    lines.append(f"DESCRIPTION:{_escape_text(_description(meta, event))}")
    if meta.uses_recur_rule and event.occurrences:
        extra = event.occurrences[1:]
        if extra:
            dates = ",".join(_ics_date(day) for day in extra)
            lines.append(f"RDATE;VALUE=DATE:{dates}")
    elif meta.type == "recurring":
        body = recur_to_rrule(meta.recur)
        if body is not None and event.occurrences:
            until = event.occurrences[-1]
            lines.append(f"RRULE:{body};UNTIL={_ics_date(until)}")
            rule = _parse_recur(meta.recur)
            if rule is not None:
                produced = set(_rule_dates(rule, event.occurrences[0], until))
                produced.add(event.occurrences[0])
                scheduled_days = set(event.occurrences)
                extra = sorted(scheduled_days - produced)
                missing = sorted(produced - scheduled_days)
                if missing:
                    dates = ",".join(_ics_date(day) for day in missing)
                    lines.append(f"EXDATE;VALUE=DATE:{dates}")
                if extra:
                    dates = ",".join(_ics_date(day) for day in extra)
                    lines.append(f"RDATE;VALUE=DATE:{dates}")
    lines.append("END:VEVENT")
    return lines


def _description(meta: TaskMeta, event: _Event) -> str:
    hours = _format_hours(_hours_to_minutes(event.hours), 1)
    parts = [f"type: {meta.type}"]
    if meta.category:
        parts.append(f"category: {meta.category}")
    if meta.goal:
        parts.append(f"goal: {meta.goal}")
    parts.append(f"hours: {hours}")
    if meta.est_source:
        parts.append(f"est_source: {meta.est_source}")
    if meta.depends_on:
        parts.append("depends_on: " + ",".join(str(task_id) for task_id in meta.depends_on))
    if meta.cost:
        parts.append(f"cost: {meta.cost}")
    if event.notes:
        parts.append(f"notes: {event.notes}")
    if meta.source_note:
        parts.append(f"source_note: {meta.source_note}")
    if meta.refs:
        parts.append("refs: " + ",".join(meta.refs))
    return " | ".join(parts)


def _uid(plan_id: str, task_id: int, suffix: str = "") -> str:
    token = _UID_SAFE.sub("-", plan_id).strip("-")
    if not token:
        token = "plan"
    return f"{token}-task-{task_id}{suffix}@wizardos"


def _ics_date(value: date) -> str:
    return value.strftime("%Y%m%d")


def _format_dtstamp(value: datetime | None) -> str:
    if value is None:
        stamp = datetime.now(timezone.utc)
    elif value.tzinfo is None:
        stamp = value.replace(tzinfo=timezone.utc)
    else:
        stamp = value.astimezone(timezone.utc)
    return stamp.strftime("%Y%m%dT%H%M%SZ")


def _rrule_body(rule: _Recur) -> str:
    if rule.kind == "days":
        if rule.interval == 1:
            return "FREQ=DAILY"
        return f"FREQ=DAILY;INTERVAL={rule.interval}"
    if rule.kind == "weekdays":
        return _WEEKDAY_RULE
    if rule.kind == "weeks":
        parts = ["FREQ=WEEKLY"]
        if rule.interval != 1:
            parts.append(f"INTERVAL={rule.interval}")
        if rule.weekday is not None:
            parts.append(f"BYDAY={_BYDAY[rule.weekday]}")
        return ";".join(parts)
    parts = ["FREQ=MONTHLY"]
    if rule.interval != 1:
        parts.append(f"INTERVAL={rule.interval}")
    if rule.month_day is not None:
        parts.append(f"BYMONTHDAY={rule.month_day}")
    return ";".join(parts)


def _rule_dates(rule: _Recur, start: date, until: date) -> list[date]:
    """Dates from ``start`` through ``until`` that the RRULE itself emits.

    Invalid month days are skipped, which is what RFC 5545 requires. The
    caller still includes ``start`` as DTSTART even when it does not match.
    """

    if until < start:
        return []
    if rule.kind == "days":
        found: list[date] = []
        cursor = start
        step = timedelta(days=rule.interval)
        while cursor <= until:
            found.append(cursor)
            cursor += step
        return found
    if rule.kind == "weekdays":
        found = []
        cursor = start
        while cursor <= until:
            if cursor.weekday() < 5:
                found.append(cursor)
            cursor += timedelta(days=1)
        return found
    if rule.kind == "weeks":
        found = []
        cursor = start
        step = timedelta(days=7 * rule.interval)
        while cursor <= until:
            if rule.weekday is None or cursor.weekday() == rule.weekday:
                found.append(cursor)
            cursor += step
        return found
    found = []
    year, month = start.year, start.month
    day = start.day if rule.month_day is None else rule.month_day
    for _ in range(4800):
        current = _month_date(year, month, day)
        if current is not None and start <= current <= until:
            found.append(current)
        if date(year, month, 1) > until:
            break
        year, month = _add_months(year, month, rule.interval)
    return found


def _month_date(year: int, month: int, day: int) -> date | None:
    if month == 12:
        last = 31
    else:
        last = (date(year, month + 1, 1) - timedelta(days=1)).day
    if day > last:
        return None
    return date(year, month, day)


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + count
    return index // 12, index % 12 + 1


def _fold_line(line: str) -> list[str]:
    """Fold one content line at 75 UTF-8 octets. Continuation lines start with a space."""

    if len(line.encode("utf-8")) <= 75:
        return [line]
    chunks: list[str] = []
    limit = 75
    rest = line
    while rest:
        chunk, rest = _take_octets(rest, limit)
        chunks.append(chunk)
        limit = 74
    folded = [chunks[0]]
    for chunk in chunks[1:]:
        folded.append(" " + chunk)
    return folded


def _take_octets(text: str, max_octets: int) -> tuple[str, str]:
    used = 0
    end = 0
    for index, char in enumerate(text):
        size = len(char.encode("utf-8"))
        if used + size > max_octets:
            break
        used += size
        end = index + 1
    if end == 0:
        end = 1
    return text[:end], text[end:]


# ``{plan_file}`` is one segment. The three formats are the suffix on that
# segment; the router rejects a pattern such as ``{id}.json``.
API_PREFIX = "/api/plan"
ROUTES: tuple[tuple[str, str], ...] = (("GET", "/api/plan/{plan_file}"),)

_CONTENT_TYPES = {
    "json": "application/json; charset=utf-8",
    "tsv": "text/tab-separated-values; charset=utf-8",
    "ics": "text/calendar; charset=utf-8",
}
_DTSTAMP = re.compile(r"^\d{8}T\d{6}Z$")
_TEXT = "text/plain; charset=utf-8"


class ExportResponse:
    """Same fields as ``wizardos.core.server.Response``.

    Used when that class is not importable. :func:`register` returns the
    server's ``Response`` when it is, so ``encode_response`` keeps
    ``content_type`` and raw bytes.
    """

    def __init__(self, status=200, payload=None, headers=None, content_type=None):
        self.status = status
        self.payload = payload
        self.headers = dict(headers or {})
        self.content_type = content_type


def register(router: Any) -> None:
    """Mount ``GET /api/plan/<id>.json|.tsv|.ics`` on ``router``.

    The only router method used is ``add(method, pattern, handler)``,
    once per entry in :data:`ROUTES`. The handler's store is
    ``request.config.store``.
    """

    for method, pattern in ROUTES:
        router.add(method, pattern, _handle_plan)


def _handle_plan(request: Any) -> Any:
    split = _split_plan_file(str(request.params.get("plan_file", "")))
    if split is None:
        return _text(404, b"not found\n")
    plan_id, extension = split
    query = _query_lists(getattr(request, "query", None) or {})
    try:
        scheduled = _scheduled_dev_plan(request, plan_id)
        if scheduled is None:
            store = _store_from(request)
            if store is None:
                return _text(500, b"plan store is not configured\n")
            options = _options(query)
            scheduled = schedule_plan(store, plan_id, **options["schedule"])
            dtstamp = options["dtstamp"]
        else:
            dtstamp = _dtstamp(_one(query, "dtstamp")) if "dtstamp" in query else None
    except (PlannerError, PlanExportError, ValueError) as exc:
        return _text(400, f"bad request: {exc}\n")
    if scheduled is None:
        return _text(404, b"unknown plan\n")
    return _response(
        200,
        _render(scheduled, extension, dtstamp),
        content_type=_CONTENT_TYPES[extension],
    )


def _split_plan_file(plan_file: str) -> tuple[str, str] | None:
    if not plan_file or "/" in plan_file or "\\" in plan_file or "\x00" in plan_file:
        return None
    for extension in _CONTENT_TYPES:
        suffix = "." + extension
        if plan_file.endswith(suffix):
            plan_id = plan_file[: -len(suffix)]
            if plan_id:
                return plan_id, extension
            return None
    return None


def _scheduled_dev_plan(request: Any, plan_id: str) -> ScheduledPlan | None:
    """Stored plan items for ``plan-<intake id>``, or None when that plan is absent.

    Only a request whose config names a data directory is considered, so
    a store-only export never opens ``~/.wos-dev``.
    """

    config = getattr(request, "config", None)
    data_dir = getattr(config, "data_dir", None) if config is not None else None
    if data_dir is None or not plan_id.startswith("plan-"):
        return None
    intake_id = plan_id[len("plan-"):]
    if not intake_id:
        return None
    from core.devdb import DevDB, DevDBError

    try:
        with DevDB.open(data_dir) as db:
            intake = db.get_intake(intake_id)
    except DevDBError:
        return None
    if intake is None or intake.get("step") != "plan":
        return None
    return _plan_from_items(plan_id, intake)


def _plan_from_items(plan_id: str, intake: Mapping[str, Any]) -> ScheduledPlan:
    """One export row per stored plan item, in rank order."""

    items = list(intake.get("plan_items") or [])
    items.sort(
        key=lambda item: (
            item.get("rank") is None,
            item.get("rank") if item.get("rank") is not None else 0,
            int(item["id"]),
        )
    )
    tasks = {
        int(task["id"]): task
        for task in intake.get("tasks") or []
        if isinstance(task, Mapping) and task.get("id") is not None
    }
    rows: list[ScheduledRow] = []
    meta: dict[int, TaskMeta] = {}
    for item in items:
        if item.get("task_id") is None:
            continue
        task_id = int(item["task_id"])
        task = tasks.get(task_id)
        rows.append(
            ScheduledRow(
                task_id=task_id,
                title=str(item.get("title") or ""),
                type=str(item.get("type") or ""),
                start=str(item["start"]),
                end=str(item["end"]),
                hours=float(item.get("hours") or 0),
                notes=item.get("notes") if isinstance(item.get("notes"), str) else "",
                wait=bool(item.get("wait")),
                refs=tuple(item.get("refs") or []),
                category_rank=int(item.get("category_rank") or 0),
                goal_rank=int(item.get("goal_rank") or 0),
                depends_on=tuple(int(dep) for dep in item.get("depends_on") or []),
            )
        )
        if task_id not in meta:
            meta[task_id] = _meta_from_item(item, task)
    return ScheduledPlan(
        plan_id=plan_id,
        result=PlanResult(rows=tuple(rows), overload_weeks=(), unscheduled=()),
        tasks=meta,
    )


def _meta_from_item(item: Mapping[str, Any], task: Mapping[str, Any] | None) -> TaskMeta:
    est_source = ""
    recur = None
    cost = ""
    uses_rule = False
    if task is not None:
        if isinstance(task.get("est_source"), str):
            est_source = task["est_source"]
        if isinstance(task.get("recur"), str):
            recur = task["recur"]
        if type(task.get("cost")) is int:
            cost = str(task["cost"])
        uses_rule = bool(task.get("recur_rule"))
    elif item.get("title") == PLAN_LATER_TITLE:
        est_source = PLAN_LATER_SOURCE
    return TaskMeta(
        id=int(item["task_id"]),
        title=str(item.get("title") or ""),
        type=str(item.get("type") or ""),
        category=item.get("category") if isinstance(item.get("category"), str) else "",
        goal=item.get("list") if isinstance(item.get("list"), str) else "",
        est_source=est_source,
        source_note=item.get("source_note") if isinstance(item.get("source_note"), str) else "",
        recur=recur,
        depends_on=tuple(sorted(int(dep) for dep in item.get("depends_on") or [])),
        cost=cost,
        uses_recur_rule=uses_rule,
        refs=tuple(item.get("refs") or ()),
    )


def _store_from(request: Any) -> Store | None:
    config = getattr(request, "config", None)
    store = getattr(config, "store", None) if config is not None else None
    if isinstance(store, Store):
        return store
    return None


def _response(status: int, payload: Any, headers: Mapping[str, str] | None = None, *, content_type: str | None = None) -> Any:
    try:
        from wizardos.core.server import Response
    except ImportError:
        return ExportResponse(status, payload, headers, content_type)
    return Response(status, payload, headers, content_type)


def _text(status: int, message: str | bytes, headers: Mapping[str, str] | None = None) -> Any:
    body = message if isinstance(message, bytes) else message.encode("utf-8")
    return _response(status, body, headers, content_type=_TEXT)


def _render(scheduled: ScheduledPlan, extension: str, dtstamp: datetime | None) -> bytes:
    if extension == "json":
        return render_json(scheduled)
    if extension == "tsv":
        return render_tsv(scheduled)
    return render_ics(scheduled, dtstamp=dtstamp)


def _query_lists(query: Mapping[str, Any]) -> dict[str, list[str]]:
    """Normalize ``parse_qs`` lists. A bare string is one value."""

    normalized: dict[str, list[str]] = {}
    for key, value in query.items():
        if isinstance(value, str):
            normalized[str(key)] = [value]
        elif isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
            normalized[str(key)] = [str(item) for item in value]
        else:
            normalized[str(key)] = [str(value)]
    return normalized


def _options(query: Mapping[str, list[str]]) -> dict[str, Any]:
    schedule: dict[str, Any] = {}
    if "intake_date" in query:
        schedule["intake_date"] = _one(query, "intake_date")
    if "horizon_end" in query:
        schedule["horizon_end"] = _one(query, "horizon_end")
    if "hours_per_week" in query:
        schedule["hours_per_week"] = _number(_one(query, "hours_per_week"))
    if "goal_rank" in query:
        schedule["goal_rank"] = _ints(_one(query, "goal_rank"), "goal_rank")
    if "blocked_dates" in query:
        schedule["blocked_dates"] = _dates(_one(query, "blocked_dates"))
    dtstamp = None
    if "dtstamp" in query:
        dtstamp = _dtstamp(_one(query, "dtstamp"))
    return {"schedule": schedule, "dtstamp": dtstamp}


def _one(query: Mapping[str, list[str]], name: str) -> str:
    values = query.get(name) or []
    if not values or values[0] == "":
        raise PlanExportError(f"{name} is empty")
    return values[0]


def _number(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise PlanExportError("hours_per_week must be a number") from exc
    return number


def _ints(value: str, label: str) -> list[int]:
    parts = [part.strip() for part in value.split(",") if part.strip()]
    parsed: list[int] = []
    for part in parts:
        digits = part[1:] if part.startswith("-") else part
        if not digits.isdigit():
            raise PlanExportError(f"{label} must be comma-separated integers")
        parsed.append(int(part))
    return parsed


def _dates(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _dtstamp(value: str) -> datetime:
    if _DTSTAMP.fullmatch(value) is None:
        raise PlanExportError("dtstamp must be YYYYMMDDTHHMMSSZ")
    try:
        parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ")
    except ValueError as exc:
        raise PlanExportError("dtstamp must be YYYYMMDDTHHMMSSZ") from exc
    return parsed.replace(tzinfo=timezone.utc)


__all__ = [
    "API_PREFIX",
    "PRODID",
    "ROUTES",
    "TSV_COLUMNS",
    "ExportResponse",
    "PlanExportError",
    "ScheduledPlan",
    "TaskMeta",
    "recur_to_rrule",
    "register",
    "render_ics",
    "render_json",
    "render_tsv",
    "schedule_plan",
]
