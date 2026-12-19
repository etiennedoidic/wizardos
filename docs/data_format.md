# Intake document `wizardos/intake@1`

One JSON document is the intake, the task list, and the plan. A task
record in that document is the record `core.planner.plan` reads. Plan
items point at it by `id`. Nothing is translated between those steps.

The file is `<data>/intakes/<id>.json`. `<data>` is `WOS_DATA_DIR` or
`~/.wos-dev`. Writes use a temporary file in the same directory, then
`fsync`, then `os.replace`. Each intake or plan write also copies the
document to `<data>/history/<kind>-YYYYMMDD-HHMMSS.json` (`kind` is
`intake` or `plan`). The last 50 snapshots of each kind are kept.
`python3 -m core.devdb reset` leaves history in place. `reset --hard`
deletes it.

`GET /api/intake/{id}` returns this document. A session that has never
been saved is not a 404: `answers` is `[]`, `progress.finished` is
false, and `categories` is `[]`. That empty object is not written.

Only `core.intake_api` registers `GET` and `PUT /api/intake/{id}`. A
second registration of the same method and pattern raises.

## Document

```json
{
  "schema": "wizardos/intake@1",
  "id": "year-2026",
  "session": "year-2026",
  "version": 1,
  "year": 2026,
  "updated": "2026-06-01T00:00:00Z",
  "step": "intake",
  "by": "human",
  "helper": "",
  "start": "2026-06-01",
  "intake_date": "2026-06-01",
  "horizon_end": "2026-06-28",
  "hours_per_week": 20,
  "blocked_dates": ["2026-06-06"],
  "answers": [
    {
      "session": "year-2026",
      "qid": "focus",
      "id": "intake.year-2026.focus",
      "author": "human",
      "kind": "intake",
      "category": "year-2026",
      "version": 1,
      "created": "2026-06-01T00:00:00Z",
      "body": "Keep a synthetic demo house in order."
    }
  ],
  "progress": {
    "answered": 1,
    "qids": ["focus"],
    "finished": false,
    "finish_id": null
  },
  "categories": [
    {
      "id": 1,
      "name": "Personal",
      "rank": 1,
      "plan": "demo-2026",
      "by": "human",
      "version": 1,
      "goals": [
        {
          "id": 1,
          "name": "Chores",
          "rank": 1,
          "by": "human",
          "version": 1,
          "tasks": []
        }
      ],
      "lists": []
    }
  ],
  "tasks": [],
  "notes": [],
  "plan_items": []
}
```

`lists` is the same array as `goals`. A list is a goal. Rank 1 is the
highest priority. `session` is the intake id. `start` and `intake_date`
are the same calendar day; the planner reads `intake_date`, and a year
view reads `start`. When both are sent, `start` wins and both are stored
as that day. `year` is that day's year when `start` is set. When
`start` is omitted, `year` is the fallback a year view uses (1 January).

`by` on every text-bearing record and on each step is `human`,
`llm_written`, or `llm_formatted`. A stored `agent` is read back as
`llm_written`. It defaults to `human`.

## Answers and progress

These fields have the same names and meaning as the session intake on
`peon2/intake-api`:

* `answers` is a list, in save order. Each answer has `session`, `qid`,
  `id`, `author`, `kind`, `category`, `version`, `created`, and `body`.
* `author` is `human`. The stored author is not taken from the request.
* `kind` is `intake`. `id` defaults to `intake.<session>.<qid>`.
* `category` is the session id.
* `progress.answered` is the number of answers.
* `progress.qids` is those qids in answer order.
* `progress.finished` is true when `finish_id` is set.
* `progress.finish_id` is the finish note id, or null.

A PUT may send `answers` as that list, or as an object of qid to text.
The object is stored as the list. `answers` is not a free-form map.

## Categories, goals, and tasks

`categories` is a list of `{id, name, rank, plan, by, version, goals, lists}`.
On input, `title` is accepted as `name` for a category or a goal.

Each goal is `{id, name, rank, by, version, tasks}`. Goal `tasks` are
the parent tasks for that goal. A task's `steps` are its child tasks.
Those children are the same records as the flat `tasks` entries with
`parent_id` set. They are not separate year-plan rows.

`tasks` at the top of the document is every task, parents and steps,
without a nested `steps` array. `POST /api/plan/generate` passes that
list to the planner unchanged.

A task record:

| Field | Meaning |
| --- | --- |
| `id` | Integer. Plan items use this as `task_id`. |
| `title` | Task title. Input `name` is stored as `title`. |
| `type` | `planning`, `work`, `sprint`, `recurring`, `habit-reserved`, or `wait`. |
| `by` | `human`, `llm_written`, or `llm_formatted`. `agent` is stored as `llm_written`. |
| `category_id`, `goal_id`, `list_id` | Integers. `goal_id` and `list_id` are the goal id. |
| `category`, `list` | Category name and goal name. |
| `parent_id` | Parent task id, or null. |
| `est_minutes`, `minutes` | The same integer minute count when a guess is known. The planner reads `est_minutes`. A year view reads `minutes`. |
| `cost` | Integer minor units (cents for USD). |
| `cost_items` | Line items `{label, amount, currency}`. |
| `kind` | `wait` or null. |
| `wait_days`, `wait_text`, `plan_later` | Wait and "plan later" fields the planner reads. |
| `session_hours` | Hours of one planning session. Default `1.5` when omitted. |
| `span_days` | Working days in a planning span. Default `5`. Values outside `3`–`7` are clamped, and the plan row notes the clamp. |
| `wait_for` | Optional text. When set, a zero-capacity wait sits before the last planning session. `wait_days` is that gap (default `2`). The note on the wait row is this text. |
| `depends_on` | Task ids that must finish first. |
| `recur` | Recurrence text. Input `recur_text` is stored as `recur`. |
| `recur_rule` | The recurrence object from `docs/recur_rule.md`. |
| `goal_rank` | Rank inside the category. |
| `refs`, `source_note`, `notes` | Note ids linked to this task, and free text. A planning task collects scrolls this way. |

Input aliases, stored once:

* `hours` (a number of hours) becomes `minutes` and `est_minutes` when
  those are absent. Task `hours` is not stored. A plan item's `hours`
  is the scheduled duration, a different field.
* `cost_cents` is stored as `cost` when `cost` is absent.
* When `cost` is omitted and `cost_items` have integer amounts, `cost`
  is the sum of those amounts.
* When both `cost` and `cost_items` are sent, both are kept. `cost` is
  the total a year view reads. It is not recomputed from the lines.

Tasks sent on the category itself (not under a goal) stay on
`categories[].tasks` and in the flat `tasks` list with no `goal_id`.

## Planning spans and scrolls

A task with `type` `planning`, and the placeholder created when
`plan_later` is true, is multi-day work. The planner places one session
of `session_hours` (default 1.5) on each of `span_days` working days
(default 5, valid 3–7). A working day is a day that is not blocked and
still has room for the whole session. An out-of-range `span_days` is
clamped, and each session row reports `span_days N clamped to M`.

When `wait_for` is set, the planner places all but the last session,
then a zero-capacity wait of `wait_days` calendar days (default 2,
including blocked dates), then the last session. The wait row's `notes`
is the `wait_for` text, its `hours` are 0, and its `type` is `wait`.
The flagged step depends on the planning task and starts the day after
the last session.

A scroll is a Dump note captured at any time and filed in the Grimoire.
`POST /api/grimoire/inbox` accepts `task_id` on an item. That note id is
appended to the task's `refs`. If the task has no `source_note`, it is
set to the same id. Plan items for that task include `refs`. JSON rows,
the TSV `refs` column, and the iCalendar description do too.

## Plan generate and plan items

`POST /api/plan/generate` accepts:

```json
{
  "intake_id": "year-2026",
  "source": "seance",
  "model": "builtin",
  "estimates": [],
  "plan": {}
}
```

`source` and `model` are echoed. `estimates` and `plan` are accepted
and are not written as the schedule. The month buckets in that `plan`
are not dated plan items. This route runs the planner and stores one
plan item per scheduled row.

```json
{
  "id": "plan-year-2026",
  "status": "generated",
  "intake_id": "year-2026",
  "source": "seance",
  "model": "builtin",
  "items": [
    {
      "id": 1,
      "version": 1,
      "intake_id": "year-2026",
      "task_id": 1,
      "title": "Sweep the demo hall",
      "type": "work",
      "start": "2026-06-01",
      "end": "2026-06-01",
      "hours": 1.5,
      "done": false,
      "rank": 1,
      "notes": "",
      "wait": false,
      "category": "Home",
      "list": "Demo upkeep",
      "source_note": null,
      "refs": [],
      "category_rank": 1,
      "goal_rank": 1,
      "depends_on": [],
      "by": "human"
    }
  ],
  "unscheduled": [],
  "overload_weeks": []
}
```

Every plan item, including each object in `items`, in
`GET /api/plan/items`, and in the `item` of a PATCH response, carries:

* `category_rank` — the category's rank. `1` is first.
* `goal_rank` — the goal's rank within that category. `1` is first.
* `depends_on` — task ids that must finish first, or `[]`. A planning
  placeholder lists the ids it inherits from the flagged step. The
  flagged step's list includes its planning task's id.

`GET /api/plan/items?from=YYYY-MM-DD&to=YYYY-MM-DD` returns items whose
span overlaps that inclusive range:

```json
{
  "from": "2026-06-01",
  "to": "2026-06-28",
  "items": []
}
```

`GET /api/plan/items?task_id=1,2,3` returns the plan items for those
task ids and does not require a date range. The value is a
comma-separated list of positive integers. The item objects are the
same shape as every other plan item.

```json
{
  "task_id": [1, 2, 3],
  "items": []
}
```

`from` and `to` may be sent with `task_id`. The items are the
intersection: those tasks, and a span that overlaps the inclusive
range. That response also includes `from` and `to`.

A `task_id` value that is not that list is HTTP 400. The body is plain
text, one sentence, not a JSON object:

```
task_id must be a comma-separated list of task ids
```

`GET /api/plan/<id>.json`, `.tsv`, and `.ics` export the plan
`POST /api/plan/generate` stored. `<id>` is that response's `id`,
for example `plan-house.json` for intake `house`. Only
`core.plan_export` registers this route. An unknown id is HTTP 404
and the body is the plain text `unknown plan`.

JSON is `rows`, `overload_weeks`, and `unscheduled`. Each row is one
stored plan item and keeps `task_id`, `title`, `type`, `start`, `end`,
`hours`, `notes`, `wait`, `refs`, `category_rank`, `goal_rank`, and
`depends_on`. TSV and iCalendar keep their existing columns. A file
written from stored items has an empty `overload_weeks` and an empty
`unscheduled`.

`PATCH /api/plan/items/{id}` changes `start`, `end`, `done`, or `rank`.
Send `base_version`. A stale `base_version` is HTTP 409 and does not
write. After a successful write the response is HTTP 200. Dependency
problems are not an error status. They come back as `conflicts`, a list
of plain sentences. An empty list means the new span still respects
`depends_on`. The edit is kept either way.

```json
{
  "item": {
    "id": 2,
    "version": 2,
    "intake_id": "year-2026",
    "task_id": 4,
    "title": "Fold the demo towels",
    "type": "work",
    "start": "2026-06-01",
    "end": "2026-06-01",
    "hours": 8,
    "done": false,
    "rank": 2,
    "notes": "",
    "wait": false,
    "category": "Personal",
    "list": "Chores",
    "source_note": null,
    "refs": [],
    "category_rank": 1,
    "goal_rank": 1,
    "depends_on": [3],
    "by": "human"
  },
  "conflicts": [
    "starts 2026-06-01 before predecessor 3 ends 2026-06-01"
  ]
}
```

`PUT /api/intake/{id}` sends the same document, plus optional
`base_version`. The first save omits `base_version`. A stale
`base_version` is HTTP 409 and does not write. Nested
`categories[].goals[].tasks` (or `lists`) on a body that is not already
`wizardos/intake@1` with a `tasks` array is expanded once into the flat
`tasks` list. A later PUT of this schema keeps that `tasks` array.

## Grimoire chapters

Saving an intake writes one Markdown file per category at
`<data>/grimoire/intake/<category-slug>.md`. The chapter lists the
category's goals, tasks, and the text of each task's source note.
`POST /api/grimoire/export` with `{"intake_id": "<id>"}` writes them
again, as does `python3 -m core.devdb export --data DIR`.

`POST /api/grimoire/inbox` is registered once, in `core.grimoire_inbox`.
After the note is stored, the handler imports `core.scroll_suggest` if
that module is present and returns
`core.scroll_suggest.with_suggestions(bundle, text, context)`. `bundle`
is the stored `{notes, tasks}` response, `text` is the stored note
text, and `context` is `{intake_id, note_id, notes}`. If the module
cannot be imported, the response stays `{notes, tasks}`. `WOS_AI=off`
does not change this call. The suggestion module decides what to do
when AI is off.

Stored Dump notes are also written under the author-first inbox
described below.

## Author-first Grimoire

The Grimoire tree lives at `<data>/grimoire/`. The user namespace
defaults to `etienne` and is set by store init, `WOS_GRIMOIRE_USER`,
or `<data>/grimoire/.profile/user.md`.

```
<user>/inbox/                  verbatim user notes
<user>/projects/<project>/
<user>/pensieve/decisions/
<user>/budget/
<user>/prompts/
formatted/                     user words, agent layout
agent/Health|Career|Artwork|Music|Business|Adventure|Personal/
agent/scarab/prompts/
agent/pensieve/prompts/
.profile/
.agent-profile/                Scarab cost cap and batch config
.requirements/
```

Category folders under `agent/` keep that ranking order in
`config.json` and in `GET /api/grimoire/tree`. Setting notes in the
dot-folders are Markdown notes. `.agent-profile/` holds `cost_cap`,
`batch_size`, and `batch_schedule`.

Each note is a Markdown file with a `---grimoire` JSON header. The
filename is a slug of the title (`my-note-title.md`). A collision
adds `-2`, `-3`, and so on. `created` and `updated` stay in the
header. Prior versions are copied to
`<data>/grimoire/.history/<id>/<version>.md`.

A one-time migration (`author-first-v1`) moves old notes from a flat
`grimoire/*.md` layout, `grimoire/inbox/`, and intake Dump notes into
this tree. Intake chapter exports stay at `grimoire/intake/` so
existing chapter writes keep working, and a copy is stored under
`formatted/`. Versions, history snapshots, and metadata are kept.
`<data>/grimoire/.migration.json` records the run. A second run is a
no-op.

A filed note stores:

```json
{"text": "Filed as Water the fern in agent/Personal.", "by": "llm_written", "action_id": "3"}
```

as `scarab_note` in the header and in API responses. The same filing
is an `llm_action` with `kind` `grimoire_filing` and the before/after
path, title, content, and split children.
`POST /api/llm_actions/{id}/undo` restores the original path, title,
filename, content, and metadata, and removes split children. A second
undo of that filing is a no-op.

`GET /api/grimoire/tree` returns `{user, categories, directories, notes}`.
Each note has `id`, `title`, `path`, `folder`, `author_bucket`,
`scarab_note`, and timestamps. `GET /api/grimoire/notes/{id}` returns
the full note, including `content` and `versions`.

## Scarab proposals, thread, and batch

`GET /api/scarab/proposals` lists `{id, kind, source_note_id, summary, payload, status, created_at}`.
`POST /api/scarab/proposals/{id}/accept` applies the proposal:

* `todo` creates a Task Wizard task on the intake (`scarab` unless
  `WOS_INTAKE_ID` or the payload names another intake) and links
  `source_note`.
* `schedule` adds a commitment on that intake.
* `delete` deletes the note. A batch run never deletes.

`POST /api/scarab/proposals/{id}/dismiss` marks the proposal dismissed
and writes nothing else.

Sensitive notes (private, sensitive, decision, pensieve, or
rule-detected secrets) file quietly to `<user>/pensieve/decisions/`
with `quiet: true` and `notified: false`. No proposal is created.

`GET /api/scarab/thread` returns `{messages}`.
`POST /api/scarab/thread` with `{"text": "..."}` stores the user
message and Scarab's reply. `find ...` searches notes.
`refile ... to ...` and `move ... to ...` refile a note. A request to
delete creates a proposal.

`POST /api/scarab/run` reads `.agent-profile/` and, when
`core.scarab.run_batch(store, config)` can be imported, calls that
hook. Otherwise a rule-based fallback runs, including when
`WOS_AI=off`. The fallback titles inbox notes, files them with a
signed `scarab_note`, routes sensitive notes quietly, and creates
to-do, schedule, or delete proposals. Ambiguous notes post a question
on the thread.

## Commitments and the week template

The intake may include `commitments` and `week_template`. A commitment
is `{id, title, kind, when_text, rrule, start_time, end_time, date, by}`.
`kind` is `work`, `chore`, `workout`, `social`, `birthday`, or `other`.
`when_text` is kept verbatim. A `rrule`, `start_time`, `end_time`, or
`date` the client sends is stored as sent. `when_text` is parsed only
to fill a field the client left out. Known patterns are `weekdays 8-3`,
`8am-3pm weekdays`, `every Sat`, `Saturdays 10-12`,
`gym Mon Wed Fri 5-6pm`, and `Mom's birthday March 4`. When the client
does not send `rrule` and the text does not match, `rrule` is null and
`unparsed` is true. Nothing is guessed.

`week_template` is `mon` through `sun`, each a list of
`{start, end, label, kind, by}` in `HH:MM`. `waking_window` defaults to
`07:00`–`22:00`. `computed_free_hours_per_week` is the waking week minus
the template and weekly commitments. Yearly dates do not reduce it.
`free_hours_per_week` is the client's number, stored as sent, or null
when they did not set one. Planning reads `free_hours_per_week` first,
then `computed_free_hours_per_week`, then `hours_per_week`.
`free_days` is a list of `YYYY-MM-DD` dates the scheduler keeps clear
of task blocks.

`resolution` is `minute`, `hour`, `day`, `week`, `month`, or null.
Null means unset and is what the store keeps. A read uses `hour` only
when the stored value is null, and does not write `hour` back. At
`week` or `month`, each schedule block sets `start` and `end` to null
and sets `bucket` to the ISO week (`2026-W23`) or `YYYY-MM`. At
`minute`, `hour`, or `day`, a block keeps clock times on `start` and
`end`. A commitment record keeps its own `start_time` and `end_time`.

## Schedule

`GET /api/schedule/day?date=YYYY-MM-DD&intake_id=` returns
`{date, resolution, free, version, blocks}`. `free` is true when that
date is in the intake's `free_days`. `version` is the intake version.
`POST /api/schedule/day` with
`{date, free: true|false, intake_id}` adds or removes that date and
returns the same day object. A stale `base_version` is HTTP 409 and
does not write. On a free day the schedule still shows commitments and
the week template, and task rows move to the next day that is not free.
`GET /api/schedule/week?start=YYYY-MM-DD&intake_id=`
returns `{start, end, dates, resolution, free_days, version, blocks}`.
`version` is the same intake version. A block is
`{start, end, title, kind, task_id, steps}`. `steps` is
`[{id, title, minutes, done, by, version}]`. Each step's `version` is
that same intake version. At `week` or `month`, each block
sets `start` and `end` to null and sets `bucket` to the ISO week
(`2026-W23`) or `YYYY-MM`. At `minute`, `hour`, or `day`, a block keeps
clock times on `start` and `end`. Commitments and the template are
placed first. Task steps fill the free gaps. A wait is `status:
"blocked"` and `reason` `"Waiting on X"`, and still has `wait: true`.
A plan item sets `start_time` and `end_time` to null at `week` or
`month` and sets `bucket` the same way. Finer resolutions keep those
clock fields on the plan item.

Each task and plan item may include `sprint`: `{start, end, days, hours}`
from the first scheduled step through the goal. Steps keep `kind`,
`wait_days`, and `plan_later`, and add `accepted` (default true).

## Provenance

`POST /api/llm_actions` with `{intake_id, target, field, after, by}`
writes the field and stores `{id, at, target, field, before, after, by}`.
`target` is `tasks/{id}`, `tasks/{id}/steps/{step_id}`, or
`commitments/{id}`. The stored target is prefixed with the intake id.
`GET /api/llm_actions?target=&intake_id=&limit=` returns
`{actions, limit}` newest first. The default limit is 50. `target`
matches the stored target or the path after the intake id. `intake_id`
keeps one intake. Each listed action includes `intake_id`.
`POST /api/llm_actions/{id}/undo` restores
`before`. If the field is no longer `after`, the response is HTTP 409
and nothing is written.

`PATCH /api/tasks/{task_id}/steps/{step_id}` accepts `done`, `title`,
`minutes`, `base_version`, `by`, `accepted`, `rejected`, and
`intake_id`. Any subset of `done`, `title`, and `minutes` may be sent.
Those three require `base_version`. Send the `version` from
`GET /api/schedule/day` or `GET /api/schedule/week` (the response, or
any step). That value is the intake version this PATCH compares
against. A missing `base_version` is HTTP
400. A stale `base_version` is HTTP 409 and does not write. A title
change sets `by` to `human` unless the body sends `by` (`human`,
`llm_written`, or `llm_formatted`). `by` alone updates the step's
`by`. `accepted: false` or `rejected: true` sets `accepted` false and
appends the normalized title to the parent's `rejected_steps`.
`accepted: true` sets `accepted` true.
`POST /api/tasks/{task_id}/steps/{step_id}/reject` rejects the step
the same way.

`POST /api/tasks/{task_id}/steps` adds steps and skips any whose
normalized title is on that task's `rejected_steps`.
A stale `base_version` is HTTP 409.

## Budget

`GET` and `PUT /api/budget/{id}` use
`{savings_goals[{id, title, amount, currency, by_date, task_ref, by}], investment_goals, monthly_spending[{id, category, amount, currency, task_ref, by}], planned_purchases[{id, title, amount, currency, task_id, task_ref, by}], version}`.
`by_date` is optional. `id` and `task_ref` are optional. `currency`
defaults to `USD`. Amounts are integer minor units, the same unit as
`core/ledger.py`. The first PUT omits `base_version`. A stale
`base_version` is HTTP 409.

`POST /api/budget/{id}/import-costs` with `{intake_id}` copies each
task's `cost_items`. When a task has none, dollar amounts in `notes`
or `cost_text` are parsed with the ledger scanner. A later import does
not add the same task, title, and amount again.

`GET /api/budget/{id}.md` is the master Markdown document: goals,
monthly spending, planned purchases with the linked task title, and
totals. Minor units are money in the row's currency: `12345` USD is
`$123.45`. An unknown id is HTTP 404 `unknown budget`.
