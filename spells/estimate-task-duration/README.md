# estimate-task-duration

Self-contained spell that fills a task's `est_minutes`, `est_source`, and `sprint_days`. Python 3.12 standard library only. No network calls and no model. This directory is a seed for a future `wizardos-spells` repo and does not import the WizardOS store.

The field names match `core/schema.sql`. `sprint_days`, when set, is an integer from 1 to 33.

## Inputs

`estimate_task_duration(title, task_type, past_durations=None, *, seance=None)`

| Input | Meaning |
|---|---|
| `title` | Task title. Matched as words. |
| `task_type` | `planning`, `work`, `sprint`, `recurring`, or `habit-reserved`. |
| `past_durations` | Optional note text. Omit it to skip straight to the hook or the default. |
| `seance` | Optional estimator. Off when omitted. |

A past-durations note is plain text. A usable line is a label, a colon, and a duration:

```
Hyphi market website sprint: 33d
Market email: 45m
Deep work: 2h
Short sprint: 2w
```

Units are `m` (minutes), `h` (hours), `d` (days), and `w` (weeks). A space before the unit is fine (`2 h`), and the unit letter is case-insensitive. A decimal amount is allowed (`1.5h`). The duration is the whole right-hand side; the last colon on the line separates it from the label.

Blank lines, `#` comments, and anything that is not `label: duration` are skipped. A bad line does not raise.

## How a result is chosen

1. **Note match.** Tokens are case-folded words. Punctuation splits words. Stopwords (`the`, `a`, `for`, …) and one-letter tokens are ignored. The score is `|shared| / min(|title|, |label|)`. The minimum score is `1/2`. Ties go to the line with more shared words, then to the earlier line. `est_source` is `note:` plus that line, for example `note:Hyphi market website sprint: 33d`.
2. **Seance hook**, only when the caller passed one and it returns a guess. `est_source` is `agent:seance`. `NullSeance` is the stub: `estimate()` returns `None`, and it does no I/O. Leaving `seance` unset is the same outcome. A real estimator can be a callable `(title, task_type) -> SeanceGuess | None` or an object with that `estimate` method. `None` declines. Minutes outside a non-negative integer, or a return that is not a `SeanceGuess`, raise. `sprint_days` outside 1..33 is dropped.
3. **Type default.** `est_source` is `default:<type>`.

| Type | Default | `est_minutes` | `sprint_days` |
|---|---|---|---|
| `planning` | 3d | 1440 | null |
| `sprint` | 14d | 6720 | 14 |
| `work` | 2h | 120 | null |
| `recurring` | none | null | null |
| `habit-reserved` | none | null | null |

A note match still wins for `recurring` and `habit-reserved`. The empty default is only the fallback.

## Minutes and sprint days

A day is an 8-hour work day. A week is 7 of those days, so `2w` and `14d` are the same length.

| Unit | Minutes |
|---|---|
| `1m` | 1 |
| `1h` | 60 |
| `1d` | 480 |
| `1w` | 3360 |

Fractional minutes round half-to-even.

`sprint_days` is set only when the task type is `sprint` and the length is a whole number of calendar days from 1 to 33. `Nd` contributes N. `Nw` contributes N × 7. Hours, minutes, fractional days, and values outside 1..33 leave `sprint_days` null. `est_minutes` is still filled.

## Output

```python
Estimate(est_minutes: int | None, est_source: str, sprint_days: int | None = None)
```

```python
from estimate_task_duration import estimate_task_duration

estimate_task_duration(
    "Hyphi market website",
    "sprint",
    "Hyphi market website sprint: 33d\n",
)
# Estimate(est_minutes=15840, est_source="note:Hyphi market website sprint: 33d", sprint_days=33)
```

## CLI

From this directory:

```
python -m estimate_task_duration --title "Hyphi market website" --type sprint --past-durations ./note.txt
python -m estimate_task_duration --title "Loose end" --type work
```

Stdout is one JSON object:

```json
{"est_minutes": 15840, "est_source": "note:Hyphi market website sprint: 33d", "sprint_days": 33}
```

The CLI does not call Seance. Exit `0` on an estimate, `1` on a bad type or an unreadable note, `2` on usage errors.

## Tests

From this directory:

```
python -m unittest discover -s tests -t .
```

The tests use synthetic notes. From the WizardOS repo root, the store tests stay:

```
python -m unittest discover -s tests
```
