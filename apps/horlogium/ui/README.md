# Horlogium plan views

There is no Task Wizard app. The year, week, and day views live here.

`year.html` is one paper sheet for a whole plan year. Days run in a
single grid, 21 columns wide (three weeks, Monday first), and continue
from row to row. A sprint, or any other task that covers more than one
day, is a bar. A row with `start` = `end` is a mark, including each
occurrence of a recurring task. `week.html` is the same plan as category
lanes across seven days. `today.html` is one day (the Daily view);
`day.html` redirects there and keeps the query string. Day, week, and
year link to each other and keep `date`, `plan`, and `mode`.

Item types are a small uppercase tag (PLAN, TASK, SPRINT, REPEAT, WAIT)
and a border: thin, thick, double, dashed, or dotted. Category lanes
are labeled with the category rank, then the name (`1 Shop`). A legend
row counts the types. Done is a strike-through plus the word Done.
Every item has a grip (`⠇`) and a Move to… control. Drag uses pointer
events, so a finger works as well as a mouse. Space or Enter picks an
item up, the arrow keys move it, Enter drops it, and Escape cancels.
The same text is announced in the live region. `data-profile="eink"`
pages with Previous page and Next page instead of scrolling. The legacy
query `?mode=eink` sets that profile.

Print of the year sheet is one landscape page. The sheet is 262mm by
188mm with a 5mm margin, which fits one Letter landscape page and one
A4 landscape page.

The WizardOS server serves this folder at `/apps/horlogium/ui/year.html`
when `WOS_ROOT` is the repository. From this folder, on its own:

```
python -m http.server 8734
```

and open `year.html` on that port. The page’s own files are relative
(`year.css`, `year.js`, `fixtures/plan.json`, `fixtures/plan.tsv`).

## Where the plan comes from

1. `?plan=<intake id>` loads the export `POST /api/plan/generate`
   names. That response’s `id` is `plan-<intake id>`, so `?plan=kit-2026`
   fetches `GET /api/plan/plan-kit-2026.json` and the sibling `.tsv`.
   An id that already starts with `plan-` is used as given.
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
      "notes": "",
      "refs": [],
      "category_rank": 1,
      "goal_rank": 1,
      "depends_on": []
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

Each row is one plan item: integer `category_rank` and `goal_rank`
(`1` is first), `depends_on` as a list of task ids, and `refs` (note
ids, or `[]`). The TSV `depends_on` cell stays the same ids,
comma-separated, because a TSV cell is text. `rows` are scheduled
occurrences. A recurring task has one row per occurrence, and that
row has `start` = `end`. `unscheduled` holds tasks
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
and `plan_last_day` in `core/horlogium.py`. `year.js` copies
them. The Python tests check a span that crosses the year end.

`data-profile="eink"` is black on white, with no shadows, no gray fills,
and no motion. `data-profile="phone"` is the same ink with large tap
targets. The profile is read from `localStorage` key `wos.profile`.
`?profile=phone` or `?profile=eink` overrides that value and writes it
back. The old `?mode=eink` is a legacy alias for `data-profile="eink"`.
Nothing is stored and no profile attribute is set when neither the
query nor `wos.profile` names one. `prefers-contrast` does not choose
the profile.

`data-layout` is separate: `print`, `desktop`, or `mobile`. A narrow
window (800px or less) is mobile unless `?layout=` says otherwise.
Links between the year, the week, and the day keep `layout`, `date`,
and `plan`. They do not copy the profile; the next page reads
`wos.profile`. Print is one landscape page; the side list and the lane
board stay off that page.

## Items

Day, week, and year read Peon #3's
`GET /api/plan/items?from=YYYY-MM-DD&to=YYYY-MM-DD`. The page's `?plan=`
is sent as `intake_id`. Horlogium does not register that route.
A move, a reorder, a done mark, or undo sends
`PATCH /api/plan/items/{id}` with any of `start`, `end`, `done`, and
`rank`, plus `base_version` copied from the item's `version`. The page
then draws what the server returns.

A stale `base_version` is HTTP 409. The page reloads the range and says
`Changed elsewhere, reloaded.` Dependency problems at that commit are a
`conflicts` list of plain-text strings on a successful write. The page
shows that text next to the item and leaves the item where the server
put it. A non-JSON error body is shown as itself and the local move is
not kept.

If that API is a 404, not JSON, or a network error, the pages fall
back to `fixtures/plan.json`, `fixtures/plan.tsv`, and
`fixtures/items.json`, show Sample data, and keep edits in memory. The
label says those edits are not saved. An empty `{items:[]}` is a real
answer, not the fixture.

A planning task (`type` `planning`, or the older word `plan`) that
shares `intake_id` and `task_id` is one run. Peon #3 emits one plan
item per session day, so each of those items is `Day 2 of 5`. A wait
item with the same key is the dotted `Waiting for info` gap. Moving
one piece moves the whole run. A planning row that still spans several
days stays one session. The page does not invent a session for each
date inside it, and it does not turn a calendar hole into a wait.

Scrolls are the note ids on `refs`. The count is `refs.length`. Notes
and `source_note` are not parsed for it.

At `7e3a9e4` every plan item has `category_rank` and `goal_rank`
(integers, `1` first, `0` when the category or goal was not stamped)
and `depends_on` (task ids, or `[]`). Ordering and the over-full flag
use the user's rank, then category rank, then goal rank. `depends_on`
is `Starts after` the predecessor's title when that task is in the
loaded range, and the title links to the predecessor's last day.
A predecessor outside that range is `GET /api/plan/items?task_id=<id>`
(cached). The label uses the title only when a returned item really
has that `task_id`. A 404, an error, or no match is `task <id>`,
as in `Starts after task 12`. When a field is absent, category
rank still comes from the category name, goal rank follows that, and
there is no hint.

Over-full days are a plain-text note. The flagged item is the one that
crosses the day's share of the 24 hour week, after that same order.

## Today

`today.html` is the daily view, meant for a phone and for e-ink. When
the items API answers, the day is category lanes and writes go through
PATCH. When that API is missing and `GET /api/today` answers, the page
still renders that list: hours, recurring sessions, and wait rows
(shown as `Waiting`). The line under the date is the promise,
`Do today's list and the year stays on track.`

Checking a row `POST`s `/api/oplog`. The server appends one JSON line to
`$WOS_DATA/horlogium/oplog.jsonl` and sets `at`. The page then loads
`/api/today` again. Unchecking appends another line with `done` false.
The file is never rewritten. The host is `host` in `config.js` (empty
means this page’s origin). No model is involved.

`?plan=kit-2026` is the bundled fixture. `?date=YYYY-MM-DD` picks the
day; without it the service uses the machine’s date. `?profile=eink`
or the legacy `?mode=eink` is black and white and is stored as
`wos.profile`. Done is the word `Done` and a check mark, not a colour.
The row buttons are large enough to tap and work from the keyboard.
Today and Year link to each other. The year sheet still asks
`GET /api/plan/plan-<id>.json` first (the id generate returns). When
that plan is not published there, it loads the copy Horlogium keeps
for Today, under the intake id:
`GET /api/horlogium/plan/<id>.json` and the sibling `.tsv`.

`load.js` is the only fetch. It checks the status and the content
type before parsing (`application/json` or a TSV type). A 404, a network
failure, or an HTML page falls back to `fixtures/plan.json` and
`fixtures/plan.tsv`. The page then shows Sample data. On Today that
line also says checks on this page are not saved: the buttons stay on
the page and do not POST `/api/oplog`. When `/api/today` returns JSON,
checks go through the oplog and the list is reloaded from the server.
`decide` in `load.js` copies `document_decision` in
`core.horlogium`.

```
python -m core.horlogium
```

Then open `http://127.0.0.1:8733/apps/horlogium/ui/today.html`. The
process listens on `127.0.0.1` only. `WOS_PORT` changes the port.
`WOS_DATA` is the store (default `~/wos/data`). A plan dropped at
`$WOS_DATA/horlogium/plans/<id>.json` (and an optional sibling `.tsv`)
is that id. Otherwise `kit-2026` is the fixture in this folder.

## Today is the home

The shell (`shell/` on `cremeux/shell-css`) is not on this branch, and
the shared launcher under `fixtures/app/` is not Horlogium's. Horlogium's
own entry is `index.html` in this folder. It opens `today.html` and
keeps the query string. The WizardOS server already serves this folder's
empty path as `today.html`. A shell that wants Today as home should open
`/apps/horlogium/ui/` or `/apps/horlogium/ui/index.html`.

The day is time blocks from `GET /api/schedule/day?date=YYYY-MM-DD`:
`{date, resolution, free, blocks:[{start, end, title, kind, task_id, steps:[{id, title, minutes, done, version, by}]}]}`.
`free` true is a free day even when `blocks` is empty.
`start` and `end` are `HH:MM`. A null `end` is an open block.
Phone and mobile show a vertical timeline. Desktop shows the one-line
strip (`Chores 7am · Work 8–3 · Palmwizard 3–5 · Workout 5–`) and the
list under it. That strip is the only summary line. A block with a
`task_id` opens that block's steps. A step check is
`PATCH /api/tasks/{task_id}/steps/{step_id}` with `{done, base_version}`.
`base_version` is the step's `version`, then the day or week
response's `version`, then `version` on `GET /api/intake/{id}`. A missing
one is HTTP 400. HTTP 409 refetches
the day and says "Changed elsewhere."
`PATCH /api/plan/items` changes the plan item, not the step.

The week uses `GET /api/schedule/week?start=YYYY-MM-DD` (the Monday):
`{start, end, dates, resolution, free_days, blocks}`. `blocks` is one flat list
and each block has `date`. The page groups by date. At `resolution`
`week` or `month`, `start` and `end` are null and `bucket` is set, and
the page renders those blocks by bucket. Pass `intake_id` when the plan
id is known; Peon #3 requires it.

A 404, a network failure, or a body without `blocks` falls back to
`fixtures/schedule-day.json` and `fixtures/schedule-week.json`. The
bordered Sample data label stays. An empty `blocks` list is a real
empty day, not the fixture.

## Empty day

Tools, the calendar, and the to-do list are three regions (`#day-tools`,
`#strip` plus `#timeline`, `#todos`). An empty day offers Bring
outstanding tasks into view (undone items that do not cover the day,
each with Move to today), Plan this day (opens the review), Start a
planning Seance, and Free day. Free day is `POST /api/schedule/day`
with `{date, free: true, intake_id}`. A 404 keeps the
choice on the page, shows Sample data, and then the day reads "This
day is free." with the tools gone. The week does the same per day.

Seance is `POST /api/seance` with `{prompt, context_note_ids}` (the
route on `peon2/seance`). The page probes with `GET /api/seance`. HTTP
405 or 2xx enables the button. 404, 503 (`WOS_AI=off`), or a network
failure leaves a disabled button that says AI is off. The page does
not call the model on load.

## Year plan review

After intake, open `/apps/horlogium/ui/review.html?plan=<intake id>`.
That is the URL for the intake form to call. The page restacks tasks
with Up, Down, and a drag grip, edits `hours`, and sets `h_per_week`
with a weekly or daily unit. The line is the weekly workload of tasks
that cover the focus week, against `free_hours_per_week` on
`GET /api/intake/{id}`. The fixture is 28, so the line can read
`31 of 28 free hours, 3 over`. Next 3 months lists tasks that start
within 92 days, sorted by date. Intake is once a year; the page says
tasks are expanded here, not back in intake. Writes are
`PATCH /api/plan/items/{id}`.

## Provenance, blocked, and a decision

`by`, `source`, or `provenance` of `llm_written` is a small
`✦ drafted` marker. `llm_formatted` is `✦ formatted`. Human text has
no marker. Agent edits are `GET /api/llm_actions`, which returns
`{actions, limit}` newest first. Each action is
`{id, at, target, field, before, after, by}`. A bare list still parses.
Human rows are skipped. Undo is
`POST /api/llm_actions/{id}/undo`. HTTP 409 means the target changed:
the row stays and the page says "Changed elsewhere." The fixture is
`fixtures/agent-changes.json`.

A task is Blocked when `status` is `blocked`, when `depends_on` is not
done (a predecessor that is not in the loaded range counts as not done),
or a wait is active. `reason` is shown with the Blocked label, for
example `Waiting on X`. `wait_text`, or `notes` when a wait is active,
is the same line when there is no `reason`.

Marking a planning task done (`type` `planning` or `plan`) asks
"What did you decide?". Submit saves `POST /api/grimoire/inbox` with
`{task_id, title: "Decision", body}`. When that route is missing, the
note is `PATCH` on the plan item's `notes`. Related tasks (same
`intake_id`, same category, or a `depends_on` link) are checkboxes.
Apply sends the note to the checked tasks. Skip and an empty selection
write nothing.

## Grimoire note loop

`grimoire.html` is the Phase 1 note loop. Day, week, year, and review
link to it. The browser shows three sections: user notes in `etienne/`,
`formatted/`, and `agent/`, using note titles. Selecting a note loads
`GET /api/grimoire/notes/{id}` and draws the title, section, author,
body, and metadata. Human text has no LLM marker. `scarab_note.text`
is a signed Scarab line with a quiet `✦ Scarab` marker and Undo
(`POST /api/llm_actions/{action_id}/undo`). HTTP 409 keeps the line
and says `Changed elsewhere.`

Proposals come from `GET /api/scarab/proposals`. Each row names the
destination (Planner or Task Wizard). Accept and Dismiss are
`POST /api/scarab/proposals/{id}/accept` and `.../dismiss`. Nothing
is applied without Accept.

The Scarab thread is `GET /api/scarab/thread`. User messages and
Scarab messages are separate. Unsure filings and delete questions
need an explicit choice. A delete opens a confirmation dialog.
Send is `POST /api/scarab/thread` with `{text}`. Run Scarab now is
`POST /api/scarab/run`, then the tree, proposals, and thread reload.

The live shapes are those on `origin/peon3/grimoire-v2` (`bcd66de`).
`GET /api/grimoire/tree` is `{user, categories, directories, notes}`.
A note body is `content` (also `text`). `scarab_note` is
`{text, by, action_id}`. Proposals use `kind` `todo`, `schedule`, or
`delete`, `summary`, `source_note_id`, and `status` `pending`. The
client copies are in `core/note_loop.py`. A 404 or a network failure
on a GET falls back to `fixtures/grimoire-tree.json`,
`fixtures/grimoire-notes.json`, `fixtures/scarab-proposals.json`, and
`fixtures/scarab-thread.json`, and the page shows Sample data. A
missing Scarab route, or HTTP 503, leaves Run Scarab now and thread
send disabled with AI is off. Peon #3 still runs Scarab when
`WOS_AI=off`; `GET /api/scarab/run` is 405 when that route exists.

## Skin

`skin-system6.css` is the default on the year, week, today, review,
and Grimoire pages: 1px black rules, a striped title bar, square close
boxes, a Chicago-like face with no font files, and a 1-bit dither.
E-ink drops the dither and the offset shadow and stays black and
white. Phone tap targets stay at least 44px.

## Checks

```
python -m unittest discover -s tests
```
