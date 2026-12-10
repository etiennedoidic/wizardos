"""Parse a LifeCategoryTasks note into WizardOS task JSON.

The note shape (there is no sample corpus; this is the grammar)::

    Health goals:
    - Sleep 8 hours
    - Walk daily

    1. Health
    Recurring:
    - Morning stretch 15m
      1. Warm up 5m
    Sprints
    - Sugar reset 7d
    Planning
    - Book a checkup est: ?
    Habit
    - Floss

    2) Work
    - Write the parser 1h30m

* ``X goals:`` introduces goals for category ``X`` (the colon is required).
  Goal bullets are a contiguous list. A blank line, a sub-head, another
  goals line, or a numbered category ends the list.
* ``N. Name`` and ``N) Name`` at column 0 are categories. Any count is
  accepted; nothing is hard-coded. ``sort_order`` is the number written
  in the note, and the same name (case-insensitive) is one category.
* Sub-heads ``Recurring``, ``Sprint`` / ``Sprints``, ``Planning``, and
  ``Habit`` / ``Habits`` are case-insensitive and may end with a colon.
  They set the task type to ``recurring``, ``sprint``, ``planning``, or
  ``habit-reserved``. Items with no sub-head yet are ``work``. A numbered
  category resets the type to ``work``.
* Bullets ``-``, ``*``, ``•``, ``·``, ``–``, and ``—``, and lines indented
  with a tab, are tasks. A numbered line indented under a task is a
  subtask (``parent_id``). Deeper items nest under the nearest shallower
  item. A space-indented line with no marker continues the previous item
  (notes, and any estimate written there).
* A standalone ``?`` (or ``key: ?``) is unknown. The field is JSON null
  and listed in ``unknown_fields``; the question mark is not stored as
  the field value. ``est_source`` is ``"unknown"`` in that case, ``"note"``
  when a duration was parsed, and null when the note didn't say.
* Habit tasks are kept. ``out_of_scope`` is true and the type is
  ``habit-reserved``.

Identifiers (``c1``, ``g1``, ``t1``) are local to this document so
``parent_id`` can point at a parent. They are not database row ids.
``goal_id`` is null: the note lists goals beside tasks and does not say
which goal a task serves. ``source_anchor`` is ``"12"`` or ``"12-14"``
(1-based lines of the plain text). For ``.rtf`` input those are lines of
the text :func:`core.importers.rtf.rtf_to_text` produced.

``python -m core.importers.lifecategories PATH`` prints the JSON. With no
path it reads stdin.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

from .rtf import read_rtf, rtf_to_text

__all__ = ["main", "parse_lifecategories", "read_lifecategories"]

TASK_TYPES = ("planning", "work", "sprint", "recurring", "habit-reserved")
TASK_STATUSES = frozenset({"open", "doing", "done", "blocked", "dropped"})

_TAB = 4
_MAX_MINUTES = 1_000_000

_SUBHEAD_RE = re.compile(
    r"^(recurring|sprints?|planning|habits?)\s*:?\s*$",
    re.IGNORECASE,
)
_GOALS_RE = re.compile(r"^(.+?)\s+goals\s*:\s*$", re.IGNORECASE)
_NUMBERED_RE = re.compile(r"^(\d+)\s*[.)]\s+(\S.*?)\s*$")
_BULLET_RE = re.compile(r"^([-*•·–—])\s*(.*?)\s*$")
_RULE_RE = re.compile(r"^[-*_•·–—=]{3,}\s*$")

_KEY_FIELD = {
    "est": "est_minutes",
    "estimate": "est_minutes",
    "time": "est_minutes",
    "duration": "est_minutes",
    "minutes": "est_minutes",
    "mins": "est_minutes",
    "min": "est_minutes",
    "sprint_days": "sprint_days",
    "sprint": "sprint_days",
    "recur": "recur",
    "recurrence": "recur",
    "status": "status",
}

# Longer keys first so ``sprint_days`` and ``minutes`` win over their prefixes.
_KV_RE = re.compile(
    r"""(?ix)
    (?<!\w)
    (?:(?P<open>[\(\[])\s*)?
    (?P<key>sprint_days|estimate|duration|minutes|recurrence|status|mins|min|
           sprint|recur|time|est)
    \s*[:=]\s*
    (?P<val>
        \?
        | ~?\d+(?:\.\d+)?\s*(?:hours|hour|hrs|hr|h)\s*\d+\s*(?:minutes|minute|mins|min|m)
        | ~?\d+(?:\.\d+)?\s*(?:hours|hour|hrs|hr|h|minutes|minute|mins|min|m|days|day|d)
        | ~?\d+(?:\.\d+)?
        | every\s+\d+\s+[A-Za-z]+
        | every\s+[A-Za-z]+(?:\s+[A-Za-z]+){0,2}
        | [A-Za-z][A-Za-z_-]{0,40}
    )
    (?(open)\s*[\)\]])
    """
)
_DUR_RE = re.compile(
    r"""(?ix)
    (?<!\w)
    ~?
    (?:
        (?P<h>\d+(?:\.\d+)?)\s*(?:hours|hour|hrs|hr|h)
        (?:\s*(?P<m>\d+)\s*(?:minutes|minute|mins|min|m))?
      | (?P<only>\d+)\s*(?:minutes|minute|mins|min|m)
    )
    \??
    (?!\w)
    """
)
_SPRINT_COMPACT_RE = re.compile(
    r"(?<!\w)(?P<n>\d+)\s*(?:d|-\s*days?)\??(?!\w)",
    re.IGNORECASE,
)
_SPRINT_WORDS_RE = re.compile(
    r"(?<!\w)(?P<n>\d+)\s+days?\??(?!\w)",
    re.IGNORECASE,
)
_RECUR_RE = re.compile(
    r"""(?ix)
    (?<!\w)
    (?P<r>
        every\s+\d+\s+(?:days|weeks|months|years|day|week|month|year)
      | every\s+(?:other\s+)?(?:day|week|month|year|weekday|morning)
      | daily|weekly|monthly|yearly|annually|weekdays
    )
    (?!\w)
    """
)
_Q_RE = re.compile(r"(?<!\S)\?(?!\S)")
_PAREN_RE = re.compile(r"[\(\[]([^()\[\]]*)[\)\]]")
_EMPTY_PAREN_RE = re.compile(r"[\(\[]\s*[\)\]]")
_WS_RE = re.compile(r"[ \t]{2,}")


class _Hit(NamedTuple):
    field: str
    state: str
    value: object


class _Span(NamedTuple):
    start: int
    end: int
    hit: _Hit | None = None
    merge: _Fields | None = None


class _Fields:
    """Estimate and status annotations lifted out of one item's text."""

    __slots__ = (
        "est_minutes",
        "est_state",
        "sprint_days",
        "sprint_state",
        "recur",
        "recur_state",
        "status",
        "status_state",
        "unknown_fields",
    )

    def __init__(self) -> None:
        self.est_minutes: int | None = None
        self.est_state: str | None = None
        self.sprint_days: int | None = None
        self.sprint_state: str | None = None
        self.recur: str | None = None
        self.recur_state: str | None = None
        self.status: str | None = None
        self.status_state: str | None = None
        self.unknown_fields: list[str] = []

    @property
    def touched(self) -> bool:
        return any(
            (
                self.est_state,
                self.sprint_state,
                self.recur_state,
                self.status_state,
            )
        )

    def accept(self, hit: _Hit, *, values: bool) -> bool:
        if hit.state == "value" and not values and hit.field != "status":
            return False
        if hit.state == "bare-unknown":
            if self._is_value(hit.field):
                return True
            hit = _Hit(hit.field, "unknown", None)
        self._write(hit)
        return True

    def _is_value(self, field: str) -> bool:
        state = {
            "est_minutes": self.est_state,
            "sprint_days": self.sprint_state,
            "recur": self.recur_state,
            "status": self.status_state,
        }[field]
        return state == "value"

    def merge_from(self, other: _Fields, *, values: bool) -> bool:
        wrote = False
        for hit in other._hits():
            if self.accept(hit, values=values):
                wrote = True
        return wrote

    def est_export(self) -> tuple[int | None, str | None]:
        if self.est_state == "value":
            return self.est_minutes, "note"
        if self.est_state == "unknown":
            return None, "unknown"
        return None, None

    def sprint_export(self) -> int | None:
        if self.sprint_state == "value":
            return self.sprint_days
        return None

    def recur_export(self) -> str | None:
        if self.recur_state == "value":
            return self.recur
        return None

    def status_export(self) -> str | None:
        if self.status_state == "unknown":
            return None
        if self.status_state == "value":
            return self.status
        return "open"

    def _hits(self) -> list[_Hit]:
        hits: list[_Hit] = []
        if self.est_state == "unknown":
            hits.append(_Hit("est_minutes", "unknown", None))
        elif self.est_state == "value":
            hits.append(_Hit("est_minutes", "value", self.est_minutes))
        if self.sprint_state == "unknown":
            hits.append(_Hit("sprint_days", "unknown", None))
        elif self.sprint_state == "value":
            hits.append(_Hit("sprint_days", "value", self.sprint_days))
        if self.recur_state == "unknown":
            hits.append(_Hit("recur", "unknown", None))
        elif self.recur_state == "value":
            hits.append(_Hit("recur", "value", self.recur))
        if self.status_state == "unknown":
            hits.append(_Hit("status", "unknown", None))
        elif self.status_state == "value":
            hits.append(_Hit("status", "value", self.status))
        return hits

    def _write(self, hit: _Hit) -> None:
        if hit.field == "est_minutes":
            if hit.state == "unknown":
                self.est_minutes = None
                self.est_state = "unknown"
                self._mark("est_minutes")
            else:
                self.est_minutes = int(hit.value)  # type: ignore[arg-type]
                self.est_state = "value"
                self._unmark("est_minutes")
            return
        if hit.field == "sprint_days":
            if hit.state == "unknown":
                self.sprint_days = None
                self.sprint_state = "unknown"
                self._mark("sprint_days")
            else:
                self.sprint_days = int(hit.value)  # type: ignore[arg-type]
                self.sprint_state = "value"
                self._unmark("sprint_days")
            return
        if hit.field == "recur":
            if hit.state == "unknown":
                self.recur = None
                self.recur_state = "unknown"
                self._mark("recur")
            else:
                self.recur = str(hit.value)
                self.recur_state = "value"
                self._unmark("recur")
            return
        if hit.state == "unknown":
            self.status = None
            self.status_state = "unknown"
            self._mark("status")
            return
        self.status = str(hit.value)
        self.status_state = "value"
        self._unmark("status")

    def _mark(self, field: str) -> None:
        if field not in self.unknown_fields:
            self.unknown_fields.append(field)

    def _unmark(self, field: str) -> None:
        if field in self.unknown_fields:
            self.unknown_fields = [name for name in self.unknown_fields if name != field]


def parse_lifecategories(text: str, source_note: str | None = None) -> dict:
    """Parse LifeCategoryTasks ``text`` into categories, goals, and tasks.

    ``source_note`` is copied onto every category, goal, and task. Pass the
    note's path or name. ``text`` may be plain text or an RTF document
    (one that starts with ``{\\rtf``); RTF is converted with
    :func:`core.importers.rtf.rtf_to_text` first. Malformed notes return a
    best-effort document instead of raising. A non-string ``text`` raises
    ``TypeError``.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, not {type(text).__name__}")
    if source_note is not None and not isinstance(source_note, str):
        raise TypeError(
            f"source_note must be str or None, not {type(source_note).__name__}"
        )
    return _Parser(source_note).parse(_plain_text(text))


def read_lifecategories(
    path: str | os.PathLike[str],
    source_note: str | None = None,
) -> dict:
    """Read a note at ``path`` and parse it.

    A ``.rtf`` file is converted with :func:`core.importers.rtf.read_rtf`.
    Anything else is decoded as UTF-8 (invalid bytes replaced). When
    ``source_note`` is omitted it defaults to ``path`` as given.
    """
    if source_note is not None and not isinstance(source_note, str):
        raise TypeError(
            f"source_note must be str or None, not {type(source_note).__name__}"
        )
    file_path = Path(path)
    note = os.fspath(path) if source_note is None else source_note
    if file_path.suffix.lower() == ".rtf":
        text = read_rtf(file_path)
    else:
        text = file_path.read_bytes().decode("utf-8", errors="replace")
    return parse_lifecategories(text, source_note=note)


def main(argv: list[str] | None = None) -> int:
    """Print task JSON for a note path, or for stdin when no path is given."""
    parser = argparse.ArgumentParser(
        prog="python -m core.importers.lifecategories",
        description="Parse a LifeCategoryTasks note into JSON.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        help="plain-text or .rtf note (stdin when omitted)",
    )
    args = parser.parse_args(argv)
    try:
        if args.path is None:
            document = parse_lifecategories(sys.stdin.read(), source_note="<stdin>")
        else:
            document = read_lifecategories(args.path)
    except OSError as err:
        print(err, file=sys.stderr)
        return 1
    json.dump(document, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


def _plain_text(text: str) -> str:
    probe = text.lstrip("\ufeff \t\r\n")
    if probe.startswith("{\\rtf") or probe.startswith("{\rtf"):
        return rtf_to_text(text)
    if text.startswith("\ufeff"):
        return text[1:]
    return text


def _anchor(start: int, end: int) -> str:
    if start == end:
        return str(start)
    return f"{start}-{end}"


def _name_key(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().casefold()


def _heading_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", name).strip()
    if cleaned.endswith(":"):
        cleaned = cleaned[:-1].rstrip()
    return cleaned


def _split_indent(line: str) -> tuple[int, str, bool]:
    """Return visual column, remainder, and whether the indent used a tab."""
    col = 0
    index = 0
    has_tab = False
    while index < len(line) and line[index] in " \t":
        if line[index] == "\t":
            has_tab = True
            col = (col // _TAB + 1) * _TAB
        else:
            col += 1
        index += 1
    return col, line[index:], has_tab


def _subhead_type(body: str) -> str | None:
    match = _SUBHEAD_RE.match(body.strip())
    if match is None:
        return None
    word = match.group(1).lower()
    if word == "recurring":
        return "recurring"
    if word.startswith("sprint"):
        return "sprint"
    if word == "planning":
        return "planning"
    return "habit-reserved"


def _clean(text: str) -> str:
    text = _EMPTY_PAREN_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text)
    text = re.sub(r"\s+([,;|])", r"\1", text)
    text = re.sub(r"(?:^[,;|]\s*)|(?:\s*[,;|]$)", "", text)
    return text.strip()


def _minutes_from_match(match: re.Match[str]) -> int | None:
    if match.group("only") is not None:
        minutes = int(match.group("only"))
        hours = 0.0
    else:
        hours = float(match.group("h"))
        minutes = int(match.group("m") or 0)
    if hours > 100_000 or minutes > _MAX_MINUTES:
        return None
    total = int(round(hours * 60 + minutes))
    if total < 0 or total > _MAX_MINUTES:
        return None
    return total


def _minutes_from_token(token: str) -> int | None:
    token = token.strip().lstrip("~")
    if not token:
        return None
    match = _DUR_RE.fullmatch(token)
    if match is not None:
        return _minutes_from_match(match)
    if re.fullmatch(r"\d{1,7}", token):
        value = int(token)
        if value <= _MAX_MINUTES:
            return value
    return None


def _days_from_token(token: str) -> int | None:
    token = token.strip().lstrip("~").rstrip("?")
    match = re.fullmatch(
        r"(\d{1,2})(?:\s*-?\s*(?:days|day|d))?",
        token,
        re.IGNORECASE,
    )
    if match is None:
        return None
    days = int(match.group(1))
    if 1 <= days <= 33:
        return days
    return None


def _find_kv(text: str, start: int, task_type: str, values: bool) -> _Span | None:
    del task_type
    pos = start
    while True:
        match = _KV_RE.search(text, pos)
        if match is None:
            return None
        field = _KEY_FIELD[match.group("key").lower()]
        raw = match.group("val").strip()
        hit: _Hit | None
        if raw == "?":
            hit = _Hit(field, "unknown", None)
        elif field == "est_minutes":
            minutes = _minutes_from_token(raw)
            hit = None if minutes is None else _Hit(field, "value", minutes)
        elif field == "sprint_days":
            days = _days_from_token(raw)
            hit = None if days is None else _Hit(field, "value", days)
        elif field == "status":
            status = raw.strip().lower()
            hit = _Hit(field, "value", status) if status in TASK_STATUSES else None
        else:
            recur = re.sub(r"\s+", " ", raw.strip().lower())
            hit = _Hit(field, "value", recur) if recur else None
        if hit is None or (hit.state == "value" and not values and field != "status"):
            pos = match.start() + 1
            continue
        return _Span(match.start(), match.end(), hit=hit)


def _find_duration(text: str, start: int, task_type: str, values: bool) -> _Span | None:
    del task_type
    if not values:
        return None
    pos = start
    while True:
        match = _DUR_RE.search(text, pos)
        if match is None:
            return None
        minutes = _minutes_from_match(match)
        if minutes is None:
            pos = match.start() + 1
            continue
        return _Span(match.start(), match.end(), hit=_Hit("est_minutes", "value", minutes))


def _find_sprint(text: str, start: int, task_type: str, values: bool) -> _Span | None:
    if not values:
        return None
    pos = start
    while pos < len(text):
        compact = _SPRINT_COMPACT_RE.search(text, pos)
        words = _SPRINT_WORDS_RE.search(text, pos) if task_type == "sprint" else None
        match = compact
        if words is not None and (match is None or words.start() < match.start()):
            match = words
        if match is None:
            return None
        days = int(match.group("n"))
        if 1 <= days <= 33:
            return _Span(match.start(), match.end(), hit=_Hit("sprint_days", "value", days))
        pos = match.start() + 1
    return None


def _find_recur(text: str, start: int, task_type: str, values: bool) -> _Span | None:
    if not values:
        return None
    pos = start
    while True:
        match = _RECUR_RE.search(text, pos)
        if match is None:
            return None
        at_end = text[match.end():].strip() == ""
        if task_type == "recurring" or at_end:
            recur = re.sub(r"\s+", " ", match.group("r").strip().lower())
            return _Span(match.start(), match.end(), hit=_Hit("recur", "value", recur))
        pos = match.start() + 1


def _find_unknown(text: str, start: int, task_type: str, values: bool) -> _Span | None:
    del task_type, values
    match = _Q_RE.search(text, start)
    if match is None:
        return None
    # "bare-unknown" does not wipe a duration already parsed on the same line.
    return _Span(match.start(), match.end(), hit=_Hit("est_minutes", "bare-unknown", None))


def _find_paren(
    text: str,
    start: int,
    task_type: str,
    values: bool,
    depth: int,
) -> _Span | None:
    if depth >= 6:
        return None
    pos = start
    while True:
        match = _PAREN_RE.search(text, pos)
        if match is None:
            return None
        inner = _Fields()
        cleaned = _strip_annotations(
            match.group(1),
            task_type,
            inner,
            values=values,
            depth=depth + 1,
        )
        if inner.touched and not cleaned.strip():
            return _Span(match.start(), match.end(), merge=inner)
        pos = match.start() + 1


def _next_span(
    text: str,
    start: int,
    task_type: str,
    values: bool,
    depth: int,
) -> _Span | None:
    found: list[_Span] = []
    for finder in (_find_kv, _find_duration, _find_sprint, _find_recur, _find_unknown):
        span = finder(text, start, task_type, values)
        if span is not None and span.start >= start and span.end > span.start:
            found.append(span)
    paren = _find_paren(text, start, task_type, values, depth)
    if paren is not None and paren.start >= start and paren.end > paren.start:
        found.append(paren)
    if not found:
        return None
    found.sort(key=lambda span: (span.start, -(span.end - span.start)))
    return found[0]


def _strip_annotations(
    text: str,
    task_type: str,
    fields: _Fields,
    *,
    values: bool,
    depth: int = 0,
) -> str:
    if depth > 6:
        return _clean(text)
    parts: list[str] = []
    index = 0
    limit = len(text) + 2
    steps = 0
    while index < len(text) and steps < limit:
        steps += 1
        span = _next_span(text, index, task_type, values, depth)
        if span is None:
            parts.append(text[index:])
            break
        applied = False
        if span.hit is not None:
            applied = fields.accept(span.hit, values=values)
        elif span.merge is not None:
            applied = fields.merge_from(span.merge, values=values)
        if applied and span.end > index:
            parts.append(text[index:span.start])
            parts.append(" ")
            index = span.end
            continue
        # Rejected or empty span: keep this character and look further on.
        bump = span.start if span.start > index else index
        parts.append(text[index:bump + 1])
        index = bump + 1
    return _clean("".join(parts))


def _finish_text(raw_lines: list[str], task_type: str, *, values: bool) -> tuple[str, str, _Fields]:
    fields = _Fields()
    cleaned = [
        _strip_annotations(line, task_type, fields, values=values) for line in raw_lines
    ]
    kept = [line for line in cleaned if line]
    if kept:
        title = kept[0]
        notes = "\n".join(kept[1:])
    else:
        title = ""
        notes = ""
    if not title:
        title = " ".join(line.strip() for line in raw_lines if line.strip()).strip()
    if not title:
        title = "untitled"
    return title, notes, fields


class _Parser:
    """One left-to-right pass over a plain-text note."""

    def __init__(self, source_note: str | None) -> None:
        self.source_note = source_note
        self.categories: list[dict] = []
        self.by_name: dict[str, dict] = {}
        self.tasks: list[dict] = []
        self.category: dict | None = None
        self.task_type = "work"
        self.goals_mode = False
        self.stack: list[tuple[int, str]] = []
        self.current: dict | None = None
        self.can_continue = False
        self._cat_seq = 0
        self._goal_seq = 0
        self._task_seq = 0

    def parse(self, text: str) -> dict:
        for number, line in enumerate(text.splitlines(), start=1):
            self._line(number, line)
        return {
            "source_note": self.source_note,
            "categories": [self._public_category(cat) for cat in self.categories],
            "tasks": [self._public_task(task) for task in self.tasks],
        }

    def _line(self, number: int, line: str) -> None:
        if not line.strip():
            if self.goals_mode:
                self.goals_mode = False
            self.can_continue = False
            return
        col, body, has_tab = _split_indent(line)
        if not body or _RULE_RE.match(body):
            return
        subhead = _subhead_type(body)
        if subhead is not None:
            self._start_section()
            self.task_type = subhead
            return
        numbered = _NUMBERED_RE.match(body)
        if numbered is not None and col == 0:
            self._start_category(_heading_name(numbered.group(2)), number, int(numbered.group(1)))
            return
        goals = _GOALS_RE.match(body)
        if goals is not None:
            name = _heading_name(goals.group(1))
            if name:
                self._start_section()
                self.category = self._ensure_category(name, number, None)
                self.goals_mode = True
            return
        self._item(number, col, body, has_tab, numbered)

    def _start_section(self) -> None:
        self.goals_mode = False
        self.stack.clear()
        self.current = None
        self.can_continue = False

    def _start_category(self, name: str, number: int, sort_order: int) -> None:
        if not name:
            return
        self._start_section()
        self.task_type = "work"
        self.category = self._ensure_category(name, number, sort_order)

    def _ensure_category(self, name: str, number: int, sort_order: int | None) -> dict:
        key = _name_key(name)
        found = self.by_name.get(key)
        if found is None:
            self._cat_seq += 1
            found = {
                "id": f"c{self._cat_seq}",
                "name": name,
                "sort_order": 0 if sort_order is None else sort_order,
                "source_note": self.source_note,
                "source_anchor": str(number),
                "_saw_number": sort_order is not None,
                "goals": [],
            }
            self.by_name[key] = found
            self.categories.append(found)
            return found
        if sort_order is not None and not found["_saw_number"]:
            found["name"] = name
            found["sort_order"] = sort_order
            found["source_anchor"] = str(number)
            found["_saw_number"] = True
        return found

    def _item(
        self,
        number: int,
        col: int,
        body: str,
        has_tab: bool,
        numbered: re.Match[str] | None,
    ) -> None:
        bullet = _BULLET_RE.match(body)
        if bullet is not None:
            text = bullet.group(2).strip()
            marker = True
        elif numbered is not None:
            text = numbered.group(2).strip()
            marker = True
        else:
            text = body.strip()
            marker = False
        if (
            self.current is not None
            and self.can_continue
            and not marker
            and not has_tab
            and col > self.current["indent"]
        ):
            if text:
                self.current["raw"].append(text)
                self.current["line_end"] = number
            return
        if not text:
            return
        if self.goals_mode:
            self._add_goal(number, col, text)
        else:
            self._add_task(number, col, text)

    def _add_goal(self, number: int, col: int, text: str) -> None:
        if self.category is None:
            return
        self._goal_seq += 1
        goal = {
            "id": f"g{self._goal_seq}",
            "category_id": self.category["id"],
            "indent": col,
            "raw": [text],
            "line_start": number,
            "line_end": number,
            "_bucket": self.category["goals"],
        }
        self.category["goals"].append(goal)
        self.current = goal
        self.can_continue = True

    def _add_task(self, number: int, col: int, text: str) -> None:
        while self.stack and self.stack[-1][0] >= col:
            self.stack.pop()
        parent_id = self.stack[-1][1] if self.stack else None
        self._task_seq += 1
        task_id = f"t{self._task_seq}"
        task = {
            "id": task_id,
            "category_id": None if self.category is None else self.category["id"],
            "parent_id": parent_id,
            "type": self.task_type,
            "indent": col,
            "raw": [text],
            "line_start": number,
            "line_end": number,
        }
        self.tasks.append(task)
        self.stack.append((col, task_id))
        self.current = task
        self.can_continue = True

    def _public_category(self, cat: dict) -> dict:
        return {
            "id": cat["id"],
            "name": cat["name"],
            "sort_order": cat["sort_order"],
            "source_note": cat["source_note"],
            "source_anchor": cat["source_anchor"],
            "goals": [self._public_goal(goal) for goal in cat["goals"]],
        }

    def _public_goal(self, goal: dict) -> dict:
        title, notes, fields = _finish_text(goal["raw"], "work", values=False)
        return {
            "id": goal["id"],
            "category_id": goal["category_id"],
            "name": title,
            "description": notes,
            "status": fields.status_export(),
            "source_note": self.source_note,
            "source_anchor": _anchor(goal["line_start"], goal["line_end"]),
            "unknown_fields": list(fields.unknown_fields),
        }

    def _public_task(self, task: dict) -> dict:
        title, notes, fields = _finish_text(task["raw"], task["type"], values=True)
        est_minutes, est_source = fields.est_export()
        return {
            "id": task["id"],
            "category_id": task["category_id"],
            "goal_id": None,
            "parent_id": task["parent_id"],
            "type": task["type"],
            "title": title,
            "notes": notes,
            "status": fields.status_export(),
            "source_note": self.source_note,
            "source_anchor": _anchor(task["line_start"], task["line_end"]),
            "est_minutes": est_minutes,
            "est_source": est_source,
            "sprint_days": fields.sprint_export(),
            "recur": fields.recur_export(),
            "out_of_scope": task["type"] == "habit-reserved",
            "unknown_fields": list(fields.unknown_fields),
        }


if __name__ == "__main__":
    sys.exit(main())
