# Horlogium year view

`year.html` is one paper sheet for a whole plan year. Days run in a
single grid, 21 columns wide (three weeks, Monday first), and continue
from row to row. A sprint, or any other task that covers more than one
day, is a bar. A row with `start` = `end` is a mark, including each
occurrence of a recurring task. Categories have a colour on screen and
a hatch pattern in eink.

The WizardOS server serves this folder at `/apps/horlogium/ui/year.html`
when `WOS_ROOT` is the repository. From this folder, on its own:

```
python -m http.server 8734
```

and open `year.html` on that port. The page’s own files are relative
(`year.css`, `year.js`, `fixtures/plan.json`, `fixtures/plan.tsv`).

## Where the plan comes from

1. `?plan=<category.plan>` loads `GET /api/plan/<id>.json` and
   `GET /api/plan/<id>.tsv`. The id is the plan’s `category.plan`
   string, for example `?plan=kit-2026`.
2. `?plan=` may instead be a URL ending in `.json` or `.tsv`. The page
   also fetches the sibling extension.
3. Otherwise `window.HORLOGIUM_PLAN` (export JSON, or a TSV string) and
   the optional `window.HORLOGIUM_TSV` string, set before `year.js`.
4. Otherwise a `<script type="application/json" id="horlogium-plan">`.
5. Otherwise `fixtures/plan.json` and `fixtures/plan.tsv`.

`Horlogium.setPlan(json, tsvText)` draws a plan injected after load.

## JSON

`GET /api/plan/<id>.json` is the planner export:

```json
{
  "rows": [
    {
      "task_id": 4,
      "title": "Monday hour",
      "type": "recurring",
      "start": "2026-01-05",
      "end": "2026-01-05",
      "hours": 1.0,
      "notes": ""
    }
  ],
  "overload_weeks": [
    {"iso_week": "2026-W16", "demand_hours": 25.0, "capacity_hours": 24.0}
  ],
  "unscheduled": [
    {"task_id": 48, "title": "Dawn stretch", "type": "habit-reserved", "reason": "out of scope"}
  ]
}
```

`rows` are scheduled occurrences. A recurring task has one row per
occurrence, and that row has `start` = `end`. `unscheduled` holds tasks
the planner did not place, including `habit-reserved`. Those are listed
beside the sheet, not drawn on the grid. `overload_weeks` is listed
there too.

## TSV

`GET /api/plan/<id>.tsv` is one scheduled row per line. Unscheduled
tasks and habit tasks are not in this file. The header is exactly
these names, tab-separated:

`id`, `title`, `category`, `type`, `start`, `end`, `h_per_week`,
`est_source`, `goal`, `depends_on`, `cost`, `source_note`

| column | meaning |
| --- | --- |
| `id` | task id, decimal integer. The same id repeats once per occurrence |
| `title` | text on the bar and in the detail |
| `category` | colour, and the eink hatch. Empty when the task has none |
| `type` | `planning`, `work`, `sprint`, `recurring`, or `habit-reserved` |
| `start`, `end` | occupied days, `YYYY-MM-DD`. One occurrence has `start` = `end` |
| `h_per_week` | allocated hours divided by the distinct ISO weeks in the span. No exponent, trailing zeros removed |
| `est_source` | where the estimate came from, or empty |
| `goal` | goal name, or empty |
| `depends_on` | task ids, comma-separated, ascending, no spaces. Empty when there are none |
| `cost` | integer minor units (cents for USD). Empty when nothing is linked, `0` when the linked rows sum to zero. Mixed currencies are `amount CODE` pairs, comma-separated, sorted by code |
| `source_note` | stored note, or empty |

A backslash, newline, or tab inside a value is escaped as `\\`, `\n`,
or `\t`. Other characters are copied through. When both files load, the
TSV supplies the sheet and the JSON supplies `notes`, `unscheduled`,
and `overload_weeks`.

The sheet is 365 days from the earliest scheduled day (or from `start`,
when a caller passes one). The last day is that start plus 364 days, so
a plan that begins on 11 December 2026 runs through 10 December 2027.
The header is `Dec 11 2026 → Dec 10 2027`. This is not a
January–December calendar. In a leap year the span is still 364 days
after the start (1 Jan 2024 ends 30 Dec 2024), not the day before the
anniversary.

Every month label carries the year: `Dec 2026`, `Jan 2027`, and so on.
The first day of the new year is marked with a double rule and a double
underline. That mark is black on white in eink; it does not depend on
colour. The grid begins on the Monday of the week that contains the
plan start, so the first month on the sheet is the plan’s start month.
Leading days of that week are blank when they fall before the start.

Those label rules are `format_day`, `format_span`, `format_month_label`,
and `plan_last_day` in `wizardos/core/horlogium.py`. `year.js` copies
them. The Python tests check a span that crosses the year end.

`?mode=eink` is black and white. `?mode=paper` forces colour. With no
mode, the page follows `prefers-contrast: more` and `monochrome`. Print
is one landscape page; the side list stays off that page.

## Today

`today.html` is the list for one day, meant for a phone. It renders
`GET /api/today` and nothing else: hours, recurring sessions, and wait
rows (shown as `Waiting`). The line under the date is the promise,
`Do today's list and the year stays on track.`

Checking a row `POST`s `/api/oplog`. The server appends one JSON line to
`$WOS_DATA/horlogium/oplog.jsonl` and sets `at`. The page then loads
`/api/today` again. Unchecking appends another line with `done` false.
The file is never rewritten. The host is `host` in `config.js` (empty
means this page’s origin). No model is involved.

`?plan=kit-2026` is the bundled fixture. `?date=YYYY-MM-DD` picks the
day; without it the service uses the machine’s date. `?mode=eink` is
black and white. Done is the word `Done` and a check mark, not a colour.
The row buttons are large enough to tap and work from the keyboard.
Today and Year link to each other. The year sheet still asks
`GET /api/plan/<id>.json` first. When that plan is not published
there, it loads the copy Horlogium keeps for Today:
`GET /api/horlogium/plan/<id>.json` and the sibling `.tsv`.

`load.js` is the only fetch. It checks the status and the content
type before parsing (`application/json` or a TSV type). A 404, a network
failure, or an HTML page falls back to `fixtures/plan.json` and
`fixtures/plan.tsv`. The page then shows Sample data. On Today that
line also says checks on this page are not saved: the buttons stay on
the page and do not POST `/api/oplog`. When `/api/today` returns JSON,
checks go through the oplog and the list is reloaded from the server.
`decide` in `load.js` copies `document_decision` in
`wizardos.core.horlogium`.

```
python -m wizardos.core.horlogium
```

Then open `http://127.0.0.1:8733/apps/horlogium/ui/today.html`. The
process listens on `127.0.0.1` only. `WOS_PORT` changes the port.
`WOS_DATA` is the store (default `~/wos/data`). A plan dropped at
`$WOS_DATA/horlogium/plans/<id>.json` (and an optional sibling `.tsv`)
is that id. Otherwise `kit-2026` is the fixture in this folder.

## Checks

```
python -m unittest discover -s tests
```
