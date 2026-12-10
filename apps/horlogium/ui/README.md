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

The sheet runs one year from the earliest scheduled day (or from
`start`, when a caller passes one). The grid still begins on the Monday
of that week. `?mode=eink` is black and white. `?mode=paper` forces
colour. With no mode, the page follows `prefers-contrast: more` and
`monochrome`. Print is one landscape page; the side list stays off that page.

Check the fixture with:

```
python -m unittest tests.test_horlogium_plan
```
