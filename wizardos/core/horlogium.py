"""Horlogium plan-span labels.

The year sheet covers 365 days beginning on the plan start: the intake
date, or the earliest scheduled day when the caller does not pass one.
The last day is 364 days after that start. The sheet is not a
January–December calendar. It is also not the planner's anniversary
horizon. In a leap year, 1 January plus 364 days is 30 December, while
the day before the next anniversary is 31 December.

``apps/horlogium/ui/year.js`` copies these functions. Keep the two in
step.

* :func:`format_day` — ``Dec 11 2026``
* :func:`format_span` — ``Dec 11 2026 → Dec 10 2027``
* :func:`format_month_label` — ``Dec 2026``, ``Jan 2027``
"""

from __future__ import annotations

from datetime import date, timedelta

# Days after the start that land on the last day. The span is 365 days
# inclusive: start, plus the 364 days that follow.
SPAN_OFFSET_DAYS = 364

MONTHS_SHORT = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def plan_last_day(start: date) -> date:
    """Return the last day of a 365-day plan that begins on ``start``."""

    start = _as_date(start, "start")
    return start + timedelta(days=SPAN_OFFSET_DAYS)


def format_day(day: date) -> str:
    """Format one day as ``Dec 11 2026``."""

    day = _as_date(day, "day")
    return f"{MONTHS_SHORT[day.month - 1]} {day.day} {day.year}"


def format_span(start: date, end: date | None = None) -> str:
    """Format the header span. ``end`` defaults to :func:`plan_last_day`."""

    start = _as_date(start, "start")
    if end is None:
        end = plan_last_day(start)
    else:
        end = _as_date(end, "end")
    return f"{format_day(start)} → {format_day(end)}"


def format_month_label(year: int, month: int) -> str:
    """Format a month label as ``Dec 2026``. ``month`` is 1–12."""

    if isinstance(year, bool) or not isinstance(year, int):
        raise TypeError("year must be an int")
    if isinstance(month, bool) or not isinstance(month, int):
        raise TypeError("month must be an int")
    if month < 1 or month > 12:
        raise ValueError("month must be 1..12")
    return f"{MONTHS_SHORT[month - 1]} {year}"


def month_labels(start: date, last: date | None = None) -> list[str]:
    """Month labels from ``start`` through ``last``, each with its year.

    The first label is the plan's start month, not January, unless the
    plan starts in January. A span that crosses 1 January yields
    ``Dec 2026`` then ``Jan 2027``.
    """

    start = _as_date(start, "start")
    if last is None:
        last = plan_last_day(start)
    else:
        last = _as_date(last, "last")
    if last < start:
        raise ValueError("last day is before start")
    labels: list[str] = []
    year, month = start.year, start.month
    while True:
        labels.append(format_month_label(year, month))
        if year == last.year and month == last.month:
            return labels
        month += 1
        if month == 13:
            month = 1
            year += 1
        if len(labels) > 24:
            raise ValueError("span is longer than two years")


def _as_date(value: object, label: str) -> date:
    if type(value) is not date:
        raise TypeError(f"{label} must be a datetime.date")
    return value
