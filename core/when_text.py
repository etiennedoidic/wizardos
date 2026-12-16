"""Parse commitment text without a model.

``WOS_AI=off`` changes nothing. A phrase is recognized only when it
matches one of the patterns below. Anything else keeps ``when_text``
and returns ``rrule`` null with ``unparsed`` true. The parser does not
invent a schedule.

Recognized:

* ``weekdays 8-3`` and ``8am-3pm weekdays``
* ``every Sat`` and ``Saturdays 10-12``
* ``gym Mon Wed Fri 5-6pm`` (leading words are kept out of the rule)
* ``Mom's birthday March 4`` (yearly, no guessed year)
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

_DAY_WORDS = {
    "mon": "MO",
    "monday": "MO",
    "mondays": "MO",
    "tue": "TU",
    "tues": "TU",
    "tuesday": "TU",
    "tuesdays": "TU",
    "wed": "WE",
    "wednesday": "WE",
    "wednesdays": "WE",
    "thu": "TH",
    "thur": "TH",
    "thurs": "TH",
    "thursday": "TH",
    "thursdays": "TH",
    "fri": "FR",
    "friday": "FR",
    "fridays": "FR",
    "sat": "SA",
    "saturday": "SA",
    "saturdays": "SA",
    "sun": "SU",
    "sunday": "SU",
    "sundays": "SU",
}
_GROUPS = {
    "weekdays": ("MO", "TU", "WE", "TH", "FR"),
    "weekends": ("SA", "SU"),
}
_ORDER = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_BIRTHDAY = re.compile(
    r"^(?:(?P<who>.+?)'s\s+birthday|birthday)\s+(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2})$",
    re.IGNORECASE,
)
_EVERY = re.compile(r"^every\s+([A-Za-z]+)$", re.IGNORECASE)
_TIME = re.compile(
    r"(?P<h1>\d{1,2})(?::(?P<m1>\d{2}))?\s*(?P<p1>am|pm)?"
    r"\s*-\s*"
    r"(?P<h2>\d{1,2})(?::(?P<m2>\d{2}))?\s*(?P<p2>am|pm)?",
    re.IGNORECASE,
)
_WORD = re.compile(r"[A-Za-z]+")


def parse_when(text: str) -> dict[str, Any]:
    """Return ``when_text``, ``rrule``, ``start_time``, ``end_time``, ``date``, ``unparsed``."""

    if not isinstance(text, str):
        raise ValueError("when_text must be a string")
    birthday = _BIRTHDAY.fullmatch(text.strip())
    if birthday and not birthday.group("who"):
        parsed = _birthday(birthday.group("month"), birthday.group("day"))
        if parsed is not None:
            return _result(text, **parsed)
    if birthday and birthday.group("who") and birthday.group("who").strip():
        parsed = _birthday(birthday.group("month"), birthday.group("day"))
        if parsed is not None:
            return _result(text, **parsed)
    every = _EVERY.fullmatch(text.strip())
    if every:
        days = _expand_token(every.group(1))
        if days is not None:
            return _result(text, rrule=_weekly(days), start_time=None, end_time=None, date=None)
    weekly = _weekly_phrase(text.strip())
    if weekly is not None:
        return _result(text, **weekly)
    return _result(text, rrule=None, start_time=None, end_time=None, date=None, unparsed=True)


def commitment_occurs(commitment: dict[str, Any], day: date) -> bool:
    """True when a parsed commitment falls on ``day``."""

    rule = commitment.get("rrule")
    if not isinstance(rule, str) or commitment.get("unparsed"):
        on = commitment.get("date")
        return isinstance(on, str) and on == day.isoformat()
    parts = _rule_parts(rule)
    freq = parts.get("FREQ")
    if freq == "YEARLY":
        month = int(parts.get("BYMONTH", "0"))
        month_day = int(parts.get("BYMONTHDAY", "0"))
        return day.month == month and day.day == month_day
    if freq == "WEEKLY":
        allowed = set(parts.get("BYDAY", "").split(",")) if parts.get("BYDAY") else set()
        code = _ORDER[day.weekday()]
        return code in allowed
    return False


def interval_minutes(start: str, end: str) -> int:
    return _minutes(end) - _minutes(start)


def free_hours_per_week(
    template: dict[str, list[dict[str, Any]]],
    commitments: list[dict[str, Any]],
    waking: dict[str, str],
) -> float | None:
    """Hours left in the waking window after the template and weekly commitments.

    Yearly dates do not reduce the weekly pool. Returns None when nothing
    occupies the week, so planning keeps ``hours_per_week``.
    """

    wake_start = _minutes(waking["start"])
    wake_end = _minutes(waking["end"])
    if wake_end <= wake_start:
        return None
    occupied = 0
    any_block = False
    for index, name in enumerate(_WEEKDAYS):
        spans: list[tuple[int, int]] = []
        for block in template.get(name) or []:
            spans.append((_minutes(block["start"]), _minutes(block["end"])))
            any_block = True
        code = _ORDER[index]
        for item in commitments:
            rule = item.get("rrule")
            if not isinstance(rule, str) or item.get("start_time") is None or item.get("end_time") is None:
                continue
            parts = _rule_parts(rule)
            if parts.get("FREQ") != "WEEKLY":
                continue
            allowed = set(filter(None, parts.get("BYDAY", "").split(",")))
            if code not in allowed:
                continue
            spans.append((_minutes(item["start_time"]), _minutes(item["end_time"])))
            any_block = True
        clipped = []
        for start, end in spans:
            start = max(start, wake_start)
            end = min(end, wake_end)
            if end > start:
                clipped.append((start, end))
        occupied += _union_minutes(clipped)
    if not any_block:
        return None
    total = (wake_end - wake_start) * 7
    hours = (total - occupied) / 60
    if hours < 0:
        hours = 0
    return hours


def normalize_title(title: str) -> str:
    text = title.casefold()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def compile_waking(value: object, previous: dict[str, str] | None) -> dict[str, str]:
    if value is None:
        return dict(previous or {"start": "07:00", "end": "22:00"})
    if not isinstance(value, dict):
        raise ValueError("waking_window must be an object")
    start = _clock(value.get("start"), "waking_window.start")
    end = _clock(value.get("end"), "waking_window.end")
    if _minutes(end) <= _minutes(start):
        raise ValueError("waking_window end must be after start")
    return {"start": start, "end": end}


def compile_resolution(value: object) -> str | None:
    """Store ``minute|hour|day|week|month``, or null when the client left it unset.

    The hour default is applied when a planner reads the value. It is not
    written back here.
    """

    if value is None:
        return None
    if value not in {"minute", "hour", "day", "week", "month"}:
        raise ValueError("resolution must be minute, hour, day, week, or month, or null")
    return str(value)


def compile_week_template(value: object) -> dict[str, list[dict[str, str]]]:
    source = value if isinstance(value, dict) else {}
    found: dict[str, list[dict[str, str]]] = {}
    for name in _WEEKDAYS:
        raw = source.get(name) or []
        if isinstance(raw, (str, bytes)) or not isinstance(raw, list):
            raise ValueError(f"week_template.{name} must be a list")
        blocks = []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("week_template block must be an object")
            start = _clock(item.get("start"), "start")
            end = _clock(item.get("end"), "end")
            if _minutes(end) <= _minutes(start):
                raise ValueError("week_template end must be after start")
            label = item.get("label")
            kind = item.get("kind")
            if not isinstance(label, str) or not label.strip():
                raise ValueError("week_template label is required")
            if kind not in {"work", "chore", "workout", "social", "birthday", "other"}:
                raise ValueError("week_template kind is not recognized")
            blocks.append(
                {
                    "start": start,
                    "end": end,
                    "label": label.strip(),
                    "kind": kind,
                    "by": _actor(item.get("by")),
                }
            )
        found[name] = blocks
    return found


def weekday_name(day: date) -> str:
    return _WEEKDAYS[day.weekday()]


def iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def month_bucket(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _birthday(month_text: str, day_text: str) -> dict[str, Any] | None:
    month = _MONTHS.get(month_text.casefold())
    if month is None:
        return None
    day = int(day_text)
    if day < 1 or day > 31:
        return None
    try:
        date(2024, month, day)
    except ValueError:
        return None
    return {
        "rrule": f"FREQ=YEARLY;BYMONTH={month};BYMONTHDAY={day}",
        "start_time": None,
        "end_time": None,
        "date": None,
        "unparsed": False,
    }


def _weekly_phrase(text: str) -> dict[str, Any] | None:
    match = _TIME.search(text)
    if match is None:
        return None
    times = _resolve_times(match)
    if times is None:
        return None
    leftover = (text[: match.start()] + " " + text[match.end():]).strip()
    days = _days_in(leftover)
    if days is None:
        return None
    rest = leftover
    for word in _WORD.findall(leftover):
        if _expand_token(word) is not None:
            rest = re.sub(rf"\b{re.escape(word)}\b", " ", rest, count=1, flags=re.IGNORECASE)
    rest = rest.strip()
    if rest and not re.fullmatch(r"[A-Za-z]+(?:\s+[A-Za-z]+)*", rest):
        return None
    start, end = times
    return {
        "rrule": _weekly(days),
        "start_time": start,
        "end_time": end,
        "date": None,
        "unparsed": False,
    }


def _days_in(text: str) -> tuple[str, ...] | None:
    found: list[str] = []
    for word in _WORD.findall(text):
        days = _expand_token(word)
        if days is None:
            continue
        for day in days:
            if day not in found:
                found.append(day)
    if not found:
        return None
    return tuple(day for day in _ORDER if day in found)


def _expand_token(word: str) -> tuple[str, ...] | None:
    key = word.casefold()
    if key in _GROUPS:
        return _GROUPS[key]
    code = _DAY_WORDS.get(key)
    if code is None:
        return None
    return (code,)


def _resolve_times(match: re.Match[str]) -> tuple[str, str] | None:
    hour1 = int(match.group("h1"))
    hour2 = int(match.group("h2"))
    minute1 = int(match.group("m1") or 0)
    minute2 = int(match.group("m2") or 0)
    first = (match.group("p1") or "").casefold() or None
    second = (match.group("p2") or "").casefold() or None
    if minute1 > 59 or minute2 > 59:
        return None
    if first is None and second is None:
        if hour1 <= 12 and hour2 <= 12 and hour2 < hour1:
            hour2 += 12
        elif hour2 < hour1 or hour1 > 23 or hour2 > 23:
            return None
        if hour1 > 23 or hour2 > 23:
            return None
        return _hhmm(hour1, minute1), _hhmm(hour2, minute2)
    if first is None and second is not None:
        if not (1 <= hour1 <= 12 and 1 <= hour2 <= 12):
            return None
        if hour2 < hour1:
            return None
        hour1 = _apply_meridiem(hour1, second)
        hour2 = _apply_meridiem(hour2, second)
    elif second is None and first is not None:
        if not (1 <= hour1 <= 12 and 0 <= hour2 <= 23):
            return None
        hour1 = _apply_meridiem(hour1, first)
        if hour2 <= 12 and hour2 < hour1:
            return None
    else:
        if not (1 <= hour1 <= 12 and 1 <= hour2 <= 12) or first is None or second is None:
            return None
        hour1 = _apply_meridiem(hour1, first)
        hour2 = _apply_meridiem(hour2, second)
    if (hour2, minute2) <= (hour1, minute1):
        return None
    return _hhmm(hour1, minute1), _hhmm(hour2, minute2)


def _apply_meridiem(hour: int, meridiem: str) -> int:
    if meridiem == "am":
        return 0 if hour == 12 else hour
    return hour if hour == 12 else hour + 12


def _weekly(days: tuple[str, ...]) -> str:
    ordered = ",".join(day for day in _ORDER if day in days)
    return f"FREQ=WEEKLY;BYDAY={ordered}"


def _result(
    text: str,
    *,
    rrule: str | None,
    start_time: str | None,
    end_time: str | None,
    date: str | None,
    unparsed: bool = False,
) -> dict[str, Any]:
    return {
        "when_text": text,
        "rrule": rrule,
        "start_time": start_time,
        "end_time": end_time,
        "date": date,
        "unparsed": unparsed if rrule is None else False,
    }


def _rule_parts(rule: str) -> dict[str, str]:
    found = {}
    for piece in rule.split(";"):
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        found[key] = value
    return found


def _clock(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        raise ValueError(f"{label} must be HH:MM")
    hour, minute = (int(part) for part in value.split(":"))
    if hour > 23 or minute > 59:
        raise ValueError(f"{label} must be HH:MM")
    return value


def _hhmm(hour: int, minute: int) -> str:
    return f"{hour:02d}:{minute:02d}"


def _minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _union_minutes(spans: list[tuple[int, int]]) -> int:
    if not spans:
        return 0
    ordered = sorted(spans)
    total = 0
    start, end = ordered[0]
    for nxt, stop in ordered[1:]:
        if nxt <= end:
            end = max(end, stop)
        else:
            total += end - start
            start, end = nxt, stop
    return total + end - start


def _actor(value: object) -> str:
    if value in (None, "human"):
        return "human"
    if value == "agent" or value == "llm_written":
        return "llm_written"
    if value == "llm_formatted":
        return "llm_formatted"
    raise ValueError("by must be human, llm_written, or llm_formatted")


def dates_through(start: date, end: date) -> list[date]:
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def parse_day(value: str, label: str = "date") -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD") from exc
