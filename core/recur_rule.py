"""Seasonal recurrence.

A ``recur_rule`` object is expanded into on-days and dated sessions.
Python 3.12 standard library only. No network and no model. The JSON
shape is ``docs/recur_rule.md``.

On-days are the season calendar. Sessions are the dated rows: up to
``per_week``'s maximum in each ISO week, on the earliest eligible
on-days, skipping blocked dates. A season is included only when its
whole length fits on or before the horizon, so a 90-on/30-off rule has
270 on-days in a 365-day or 366-day plan year.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

_WEEKDAYS = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
_CLOCK = tuple(f"{hour:02d}:{minute:02d}" for hour in range(24) for minute in range(60))
_CLOCK_SET = frozenset(_CLOCK)


class RecurRuleError(ValueError):
    """``recur_rule`` does not match the schema."""


@dataclass(frozen=True, slots=True)
class Window:
    """Days and optional clock range a session may use."""

    weekdays: frozenset[int] | None
    start: str | None
    end: str | None

    def label(self) -> str:
        if self.start and self.end:
            return f"{self.start}-{self.end}"
        if self.start:
            return self.start
        if self.end:
            return self.end
        return ""

    def matches(self, day: date) -> bool:
        if self.weekdays is None:
            return True
        return day.weekday() in self.weekdays


@dataclass(frozen=True, slots=True)
class MonthRule:
    """Optional per-month replacement for sessions in that month."""

    off: bool = False
    per_week: tuple[int, int] | None = None
    windows: tuple[Window, ...] | None = None


@dataclass(frozen=True, slots=True)
class RecurRule:
    """A validated seasonal rule. ``per_week`` is ``(minimum, maximum)``."""

    season_days: int
    break_days: int
    per_week: tuple[int, int]
    windows: tuple[Window, ...]
    months: dict[int, MonthRule]


@dataclass(frozen=True, slots=True)
class Session:
    """One dated session. ``label`` is the window clock, or empty."""

    day: date
    label: str


def parse_recur_rule(value: Any) -> RecurRule:
    """Validate a dict or a JSON object string. Raise ``RecurRuleError``."""

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise RecurRuleError("recur_rule must be a JSON object") from exc
    if not isinstance(value, Mapping):
        raise RecurRuleError("recur_rule must be an object")
    unknown = set(value) - {"season_days", "break_days", "per_week", "windows", "months"}
    if unknown:
        names = ", ".join(sorted(str(name) for name in unknown))
        raise RecurRuleError(f"unknown recur_rule fields: {names}")
    for required in ("season_days", "break_days", "per_week"):
        if required not in value:
            raise RecurRuleError(f"recur_rule.{required} is required")
    season_days = _bounded_int(value["season_days"], "season_days", 1, 366)
    break_days = _bounded_int(value["break_days"], "break_days", 0, 366)
    per_week = _per_week(value["per_week"], "per_week")
    windows = _windows(value.get("windows", ()), "windows")
    months = _months(value.get("months", {}))
    return RecurRule(
        season_days=season_days,
        break_days=break_days,
        per_week=per_week,
        windows=windows,
        months=months,
    )


def season_on_days(rule: RecurRule, start: date, end: date) -> list[date]:
    """Season days from ``start`` through ``end`` inclusive.

    A season is emitted only when its last day is on or before ``end``.
    Days in a month marked ``off`` are left out. Blocked dates are not
    consulted here; they still count as on-days.
    """

    if rule.season_days < 1 or end < start:
        return []
    total = (end - start).days + 1
    cycle = rule.season_days + rule.break_days
    found: list[date] = []
    offset = 0
    while offset < total:
        season_end = offset + rule.season_days - 1
        if season_end >= total:
            break
        for index in range(offset, season_end + 1):
            day = start + timedelta(days=index)
            month = rule.months.get(day.month)
            if month is not None and month.off:
                continue
            found.append(day)
        offset += cycle if cycle else rule.season_days
    return found


def season_sessions(
    rule: RecurRule,
    on_days: Sequence[date],
    blocked: set[date] | None = None,
) -> list[Session]:
    """Place sessions on eligible on-days. Blocked dates are skipped.

    Each ISO week places the week's maximum on the earliest eligible
    days, or every eligible day when fewer than the maximum remain.
    A short week does not borrow a day from the next week.
    """

    closed = blocked or set()
    by_week: dict[tuple[int, int], list[date]] = {}
    for day in on_days:
        if day in closed:
            continue
        iso = day.isocalendar()
        by_week.setdefault((iso.year, iso.week), []).append(day)
    sessions: list[Session] = []
    for key in sorted(by_week):
        days = sorted(by_week[key])
        quota = _week_quota(rule, days)
        eligible: list[tuple[date, str]] = []
        for day in days:
            window = _matching_window(rule, day)
            if window is None:
                continue
            eligible.append((day, window.label()))
        count = quota[1] if quota[1] < len(eligible) else len(eligible)
        for day, label in eligible[:count]:
            sessions.append(Session(day, label))
    return sessions


def _week_quota(rule: RecurRule, days: Sequence[date]) -> tuple[int, int]:
    """The Monday of the ISO week picks a month ``per_week`` override."""

    monday = days[0] - timedelta(days=days[0].weekday())
    month = rule.months.get(monday.month)
    if month is not None and month.per_week is not None:
        return month.per_week
    return rule.per_week


def _matching_window(rule: RecurRule, day: date) -> Window | None:
    month = rule.months.get(day.month)
    windows = rule.windows if month is None or month.windows is None else month.windows
    if not windows:
        return Window(None, None, None)
    for window in windows:
        if window.matches(day):
            return window
    return None


def _months(value: Any) -> dict[int, MonthRule]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise RecurRuleError("months must be an object")
    parsed: dict[int, MonthRule] = {}
    for key, raw in value.items():
        month = _month_number(key)
        if not isinstance(raw, Mapping):
            raise RecurRuleError(f"months.{month} must be an object")
        unknown = set(raw) - {"off", "per_week", "windows"}
        if unknown:
            names = ", ".join(sorted(str(name) for name in unknown))
            raise RecurRuleError(f"unknown months.{month} fields: {names}")
        off = raw.get("off", False)
        if not isinstance(off, bool):
            raise RecurRuleError(f"months.{month}.off must be a boolean")
        per_week = None
        if "per_week" in raw:
            per_week = _per_week(raw["per_week"], f"months.{month}.per_week")
        windows = None
        if "windows" in raw:
            windows = _windows(raw["windows"], f"months.{month}.windows")
        parsed[month] = MonthRule(off=off, per_week=per_week, windows=windows)
    return parsed


def _month_number(key: Any) -> int:
    if isinstance(key, bool):
        raise RecurRuleError("months keys must be 1 through 12")
    if isinstance(key, int) and not isinstance(key, bool) and 1 <= key <= 12:
        return key
    if isinstance(key, str) and key.isdigit():
        number = int(key)
        if 1 <= number <= 12 and str(number) == key:
            return number
    raise RecurRuleError("months keys must be 1 through 12")


def _windows(value: Any, label: str) -> tuple[Window, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecurRuleError(f"{label} must be a list")
    parsed: list[Window] = []
    for index, item in enumerate(value):
        parsed.append(_window(item, f"{label}[{index}]"))
    return tuple(parsed)


def _window(value: Any, label: str) -> Window:
    if not isinstance(value, Mapping):
        raise RecurRuleError(f"{label} must be an object")
    unknown = set(value) - {"weekdays", "start", "end"}
    if unknown:
        names = ", ".join(sorted(str(name) for name in unknown))
        raise RecurRuleError(f"unknown {label} fields: {names}")
    weekdays = None
    if "weekdays" in value:
        raw = value["weekdays"]
        if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
            raise RecurRuleError(f"{label}.weekdays must be a list")
        found: set[int] = set()
        for name in raw:
            if not isinstance(name, str) or name.strip().casefold() not in _WEEKDAYS:
                raise RecurRuleError(f"{label}.weekdays must be mon through sun")
            found.add(_WEEKDAYS[name.strip().casefold()])
        weekdays = frozenset(found)
    start = _clock(value.get("start"), f"{label}.start") if "start" in value else None
    end = _clock(value.get("end"), f"{label}.end") if "end" in value else None
    if start is not None and end is not None and end <= start:
        raise RecurRuleError(f"{label} end must be after start")
    return Window(weekdays, start, end)


def _clock(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in _CLOCK_SET:
        raise RecurRuleError(f"{label} must be HH:MM")
    return value


def _per_week(value: Any, label: str) -> tuple[int, int]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecurRuleError(f"{label} must be a list of one or two integers")
    numbers = list(value)
    if not 1 <= len(numbers) <= 2:
        raise RecurRuleError(f"{label} must be a list of one or two integers")
    parsed = [_bounded_int(item, label, 1, 7) for item in numbers]
    minimum = parsed[0]
    maximum = parsed[-1]
    if minimum > maximum:
        raise RecurRuleError(f"{label} minimum cannot exceed maximum")
    return (minimum, maximum)


def _bounded_int(value: Any, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecurRuleError(f"{label} must be an integer")
    if not low <= value <= high:
        raise RecurRuleError(f"{label} must be from {low} to {high}")
    return value
