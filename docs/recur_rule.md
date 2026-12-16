# recur_rule

A seasonal recurrence rule. The planner expands it into on-days and dated
sessions. No model is involved. Intake stores the object on a recurring
task as JSON text. `core/recur_rule.py` is the checker.

`per_week`, `windows`, and `months` may be omitted only where the schema
says they are optional. `season_days`, `break_days`, and `per_week` are
required.

## Expansion

Cycles of `season_days` followed by `break_days` tile from the intake
date. A season is kept only when its last day is on or before the plan
horizon. A break may be cut off by the horizon. Days in a month with
`off: true` are not on-days. Blocked dates stay on-days; they do not
receive a session.

A 90-on / 30-off rule therefore has three seasons in a plan year. A
365-day year and a 366-day year both leave fewer than 90 days after day
360, so a fourth season does not start. That is 270 on-days.

Sessions are placed per ISO week:

- Eligible days are on-days in that week that are not blocked and that
  match a window. With no windows, every on-day matches.
- The week places `per_week`'s maximum on the earliest eligible days.
  When fewer eligible days remain, it places all of them and does not
  borrow a day from another week.
- `per_week` of one integer is that exact count. Two integers are
  `[minimum, maximum]`. The minimum cannot exceed the maximum. The
  minimum is the floor the week does not reach by moving days.
- The Monday of the ISO week selects `months.<n>.per_week` when that
  month sets one. Otherwise the top-level `per_week` is used.
- `months.<n>.windows` replaces the top-level windows for days in that
  month. `months.<n>.off` removes the month from the on-days.

A window's `start` and `end` are a clock range (`HH:MM`, end after
start). The session is still one calendar day. The clock is kept on the
plan row as its note when the row has no other note.

`recur_rule` is read on `recurring` tasks. When it is set, it is used
instead of the free-text `recur` string. Each session is one planner row
(`start` equals `end`) and reserves that task's `est_minutes`, the same
way a text recurrence does. The calendar lists the sessions as one
all-day event: `DTSTART` is the first session and later sessions are
`RDATE` values. There is no `RRULE` for this shape.

An invalid object does not schedule the task. The reason starts with
`invalid recur_rule:`.

## Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://wizardos.local/schema/recur_rule.json",
  "title": "RecurRule",
  "type": "object",
  "additionalProperties": false,
  "required": ["season_days", "break_days", "per_week"],
  "properties": {
    "season_days": {"type": "integer", "minimum": 1, "maximum": 366},
    "break_days": {"type": "integer", "minimum": 0, "maximum": 366},
    "per_week": {
      "type": "array",
      "minItems": 1,
      "maxItems": 2,
      "items": {"type": "integer", "minimum": 1, "maximum": 7}
    },
    "windows": {
      "type": "array",
      "items": {"$ref": "#/$defs/window"}
    },
    "months": {
      "type": "object",
      "propertyNames": {"pattern": "^(?:[1-9]|1[0-2])$"},
      "additionalProperties": {"$ref": "#/$defs/month"}
    }
  },
  "$defs": {
    "window": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "weekdays": {
          "type": "array",
          "items": {
            "enum": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
          }
        },
        "start": {"type": "string", "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"},
        "end": {"type": "string", "pattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$"}
      }
    },
    "month": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "off": {"type": "boolean"},
        "per_week": {
          "type": "array",
          "minItems": 1,
          "maxItems": 2,
          "items": {"type": "integer", "minimum": 1, "maximum": 7}
        },
        "windows": {
          "type": "array",
          "items": {"$ref": "#/$defs/window"}
        }
      }
    }
  }
}
```

`per_week[0]` is the minimum and `per_week[1]`, when present, is the
maximum. The checker rejects a minimum greater than the maximum. That
cross-field rule is not expressed by the schema alone.
