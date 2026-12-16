"""Estimate a task duration without calling a model.

The spell reads a human-written past-durations note, matches the task title
by word overlap, and otherwise uses a type default. A Seance hook can be
passed in later; the bundled stub is off unless a caller supplies one, and
it never touches the network.

Results use the task columns from ``core/schema.sql``: ``est_minutes``,
``est_source``, and ``sprint_days``. This module does not import the store.
It is meant to move, unchanged, into a future wizardos-spells repo.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
from pathlib import Path
from typing import Callable, Protocol, Sequence

# Work-time conversion. A day is an 8-hour work day. A week is 7 of those
# days, so 2w and 14d are the same length (a two-week sprint).
MINUTES_PER_HOUR = 60
HOURS_PER_DAY = 8
DAYS_PER_WEEK = 7
MINUTES_PER_DAY = HOURS_PER_DAY * MINUTES_PER_HOUR
MINUTES_PER_WEEK = DAYS_PER_WEEK * MINUTES_PER_DAY

SPRINT_DAYS_MIN = 1
SPRINT_DAYS_MAX = 33

# Overlap coefficient |A ∩ B| / min(|A|, |B|). Half of the shorter token
# set has to show up in the other set.
MIN_MATCH_SCORE = Fraction(1, 2)

# Same checked values as the task.type column. Kept here so the spell
# stays independent of the store.
TASK_TYPES: tuple[str, ...] = (
    "planning",
    "work",
    "sprint",
    "recurring",
    "habit-reserved",
)

EST_SOURCE_SEANCE = "agent:seance"

_UNIT_MINUTES: dict[str, int] = {
    "m": 1,
    "h": MINUTES_PER_HOUR,
    "d": MINUTES_PER_DAY,
    "w": MINUTES_PER_WEEK,
}

# None means the type has no duration of its own.
_TYPE_DEFAULTS: dict[str, tuple[Decimal, str] | None] = {
    "planning": (Decimal(3), "d"),
    "sprint": (Decimal(14), "d"),
    "work": (Decimal(2), "h"),
    "recurring": None,
    "habit-reserved": None,
}

_STOPWORDS = frozenset(
    """
    a an and as at be by for from in into is it of on or over per
    the this that to via vs with
    """.split()
)

_DURATION = re.compile(r"^(\d+(?:\.\d+)?)\s*([mhdw])$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Estimate:
    """Fields that map onto a task row.

    ``sprint_days`` is set only for ``sprint`` tasks, and only when the
    length is a whole number of days from 1 to 33.
    """

    est_minutes: int | None
    est_source: str
    sprint_days: int | None = None


@dataclass(frozen=True, slots=True)
class PastDuration:
    """One usable line from a past-durations note."""

    label: str
    line: str
    line_number: int
    amount: Decimal
    unit: str
    est_minutes: int

    @property
    def tokens(self) -> frozenset[str]:
        return tokenize(self.label)


@dataclass(frozen=True, slots=True)
class SeanceGuess:
    """What a Seance estimator is allowed to return.

    The spell sets ``est_source`` itself (``agent:seance``). ``sprint_days``
    outside 1..33 is dropped. On a non-sprint task, ``sprint_days`` is dropped.
    """

    est_minutes: int | None
    sprint_days: int | None = None


class SeanceEstimator(Protocol):
    """Future Seance plug-in. Return None to decline.

    The bundled ``NullSeance`` always declines. It does no I/O.
    """

    def estimate(self, title: str, task_type: str) -> SeanceGuess | None:
        """Estimate ``title``, or return None to leave the decision here."""


class NullSeance:
    """Stub Seance estimator. Off in the sense that it always declines.

    Passing ``NullSeance()`` is the same as leaving the hook unset: the
    spell uses the note match or the type default. No network, no model.
    """

    def estimate(self, title: str, task_type: str) -> None:
        return None


SeanceHook = SeanceEstimator | Callable[[str, str], SeanceGuess | None]


def tokenize(text: str) -> frozenset[str]:
    """Case-folded words, with stopwords and one-letter tokens removed.

    Punctuation and other separators split words. ``"Hyphi, market!"`` and
    ``"hyphi market"`` share the same tokens.
    """

    tokens: list[str] = []
    current: list[str] = []
    for char in text.casefold():
        if char.isalnum():
            current.append(char)
        elif current:
            tokens.append("".join(current))
            current = []
    if current:
        tokens.append("".join(current))
    return frozenset(
        token for token in tokens if len(token) >= 2 and token not in _STOPWORDS
    )


def duration_to_minutes(amount: Decimal | int | str, unit: str) -> int:
    """Convert a duration amount to minutes.

    Units are ``m``, ``h``, ``d``, and ``w``. Days are ``HOURS_PER_DAY``
    hours. Weeks are ``DAYS_PER_WEEK`` days. Fractional minutes use
    half-to-even rounding.
    """

    key = unit.casefold()
    if key not in _UNIT_MINUTES:
        raise ValueError(f"unknown duration unit: {unit!r}")
    quantity = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    if quantity < 0:
        raise ValueError("duration cannot be negative")
    minutes = (quantity * _UNIT_MINUTES[key]).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_EVEN,
    )
    return int(minutes)


def sprint_length_days(amount: Decimal | int | str, unit: str) -> int | None:
    """Calendar day count for a sprint, or None when it does not fit.

    Hours and minutes are not a sprint length. A value that is not a whole
    number of days, or that sits outside 1..33, is None.
    """

    key = unit.casefold()
    quantity = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    if key == "d":
        days = quantity
    elif key == "w":
        days = quantity * DAYS_PER_WEEK
    else:
        return None
    if days != days.to_integral_value():
        return None
    whole = int(days)
    if SPRINT_DAYS_MIN <= whole <= SPRINT_DAYS_MAX:
        return whole
    return None


def parse_past_durations(text: str) -> tuple[PastDuration, ...]:
    """Parse a past-durations note.

    A usable line is ``label: duration``, with a duration such as ``33d``,
    ``2h``, ``90m``, or ``1w``. Blank lines, ``#`` comments, and lines that
    do not match are skipped. Nothing in this function raises because a
    line is malformed.
    """

    if not isinstance(text, str):
        raise TypeError("past durations must be a string")
    parsed: list[PastDuration] = []
    for line_number, raw in enumerate(text.splitlines(), start=1):
        entry = _parse_line(raw, line_number)
        if entry is not None:
            parsed.append(entry)
    return tuple(parsed)


def match_past_duration(
    title: str,
    entries: Sequence[PastDuration],
) -> PastDuration | None:
    """Return the best note line for ``title``, or None.

    Score is the overlap coefficient of the two token sets. Ties break
    toward more shared words, then toward the earlier line.
    """

    title_tokens = tokenize(title)
    if not title_tokens:
        return None
    best: PastDuration | None = None
    best_key: tuple[Fraction, int, int] | None = None
    for entry in entries:
        label_tokens = entry.tokens
        if not label_tokens:
            continue
        shared = len(title_tokens & label_tokens)
        shorter = min(len(title_tokens), len(label_tokens))
        score = Fraction(shared, shorter)
        if score < MIN_MATCH_SCORE:
            continue
        key = (score, shared, -entry.line_number)
        if best_key is None or key > best_key:
            best = entry
            best_key = key
    return best


def estimate_task_duration(
    title: str,
    task_type: str,
    past_durations: str | None = None,
    *,
    seance: SeanceHook | None = None,
) -> Estimate:
    """Estimate ``title`` for a task of ``task_type``.

    Order, first hit wins:

    1. Best past-durations match at or above ``MIN_MATCH_SCORE``.
       ``est_source`` is ``note:`` plus that line.
    2. A Seance hook, when the caller passed one and it returns a guess.
       ``est_source`` is ``agent:seance``. The default is no hook.
       ``NullSeance`` declines, which is the same as leaving it off.
    3. The type default. ``est_source`` is ``default:<type>``.
       ``planning`` is 3d, ``sprint`` is 14d, ``work`` is 2h.
       ``recurring`` and ``habit-reserved`` default to no duration.
    """

    if not isinstance(title, str):
        raise TypeError("title must be a string")
    if not isinstance(task_type, str):
        raise TypeError("task type must be a string")
    if task_type not in _TYPE_DEFAULTS:
        known = ", ".join(TASK_TYPES)
        raise ValueError(f"unknown task type: {task_type!r} (expected {known})")

    if past_durations is not None:
        matched = match_past_duration(title, parse_past_durations(past_durations))
        if matched is not None:
            return _from_duration(
                task_type,
                matched.amount,
                matched.unit,
                f"note:{matched.line}",
            )

    if seance is not None:
        guess = _call_seance(seance, title, task_type)
        if guess is not None and not _guess_is_empty(guess, task_type):
            return Estimate(
                est_minutes=guess.est_minutes,
                est_source=EST_SOURCE_SEANCE,
                sprint_days=_accepted_sprint_days(task_type, guess.sprint_days),
            )

    return _default_estimate(task_type)


def estimate_json(estimate: Estimate) -> str:
    """One JSON object with the schema field names."""

    payload = {
        "est_minutes": estimate.est_minutes,
        "est_source": estimate.est_source,
        "sprint_days": estimate.sprint_days,
    }
    return json.dumps(payload, ensure_ascii=False)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="estimate-task-duration",
        description=(
            "Estimate est_minutes, est_source, and sprint_days from a "
            "past-durations note, or from the task type default."
        ),
    )
    parser.add_argument("--title", required=True, help="task title to match")
    parser.add_argument(
        "--type",
        required=True,
        dest="task_type",
        help="planning, work, sprint, recurring, or habit-reserved",
    )
    parser.add_argument(
        "--past-durations",
        type=Path,
        help="path to a past-durations note (label: duration)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry. Prints one JSON estimate. The Seance hook stays off."""

    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    text: str | None = None
    if args.past_durations is not None:
        try:
            text = args.past_durations.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"estimate-task-duration: {exc}", file=sys.stderr)
            return 1
    try:
        estimate = estimate_task_duration(args.title, args.task_type, text)
    except (TypeError, ValueError) as exc:
        print(f"estimate-task-duration: {exc}", file=sys.stderr)
        return 1
    print(estimate_json(estimate))
    return 0


def _parse_line(raw: str, line_number: int) -> PastDuration | None:
    stripped = raw.strip()
    if not stripped or stripped.startswith("#"):
        return None
    if ":" not in stripped:
        return None
    label, _, raw_duration = stripped.rpartition(":")
    label = label.strip()
    if not label:
        return None
    match = _DURATION.match(raw_duration.strip())
    if match is None:
        return None
    amount = Decimal(match.group(1))
    unit = match.group(2).casefold()
    return PastDuration(
        label=label,
        line=stripped,
        line_number=line_number,
        amount=amount,
        unit=unit,
        est_minutes=duration_to_minutes(amount, unit),
    )


def _from_duration(task_type: str, amount: Decimal, unit: str, source: str) -> Estimate:
    sprint_days = None
    if task_type == "sprint":
        sprint_days = sprint_length_days(amount, unit)
    return Estimate(
        est_minutes=duration_to_minutes(amount, unit),
        est_source=source,
        sprint_days=sprint_days,
    )


def _default_estimate(task_type: str) -> Estimate:
    spec = _TYPE_DEFAULTS[task_type]
    source = f"default:{task_type}"
    if spec is None:
        return Estimate(est_minutes=None, est_source=source, sprint_days=None)
    amount, unit = spec
    return _from_duration(task_type, amount, unit, source)


def _call_seance(seance: SeanceHook, title: str, task_type: str) -> SeanceGuess | None:
    method = getattr(seance, "estimate", None)
    if callable(method):
        result = method(title, task_type)
    elif callable(seance):
        result = seance(title, task_type)
    else:
        raise TypeError("seance must be a callable or implement estimate()")
    if result is None:
        return None
    if not isinstance(result, SeanceGuess):
        raise TypeError("seance must return a SeanceGuess or None")
    _validate_guess(result)
    return result


def _validate_guess(guess: SeanceGuess) -> None:
    if guess.est_minutes is not None and not _non_negative_int(guess.est_minutes):
        raise ValueError("seance est_minutes must be a non-negative integer or None")
    if guess.sprint_days is not None and not _plain_int(guess.sprint_days):
        raise ValueError("seance sprint_days must be an integer or None")


def _guess_is_empty(guess: SeanceGuess, task_type: str) -> bool:
    sprint_days = _accepted_sprint_days(task_type, guess.sprint_days)
    return guess.est_minutes is None and sprint_days is None


def _accepted_sprint_days(task_type: str, sprint_days: int | None) -> int | None:
    if task_type != "sprint" or sprint_days is None:
        return None
    if SPRINT_DAYS_MIN <= sprint_days <= SPRINT_DAYS_MAX:
        return sprint_days
    return None


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _non_negative_int(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value >= 0


if __name__ == "__main__":
    sys.exit(main())
