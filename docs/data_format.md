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

`by` on the document, a category, a goal, or a task is `human` or
`agent`. It records who wrote the record. It defaults to `human`.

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
| `by` | `human` or `agent`. |
| `category_id`, `goal_id`, `list_id` | Integers. `goal_id` and `list_id` are the goal id. |
| `category`, `list` | Category name and goal name. |
| `parent_id` | Parent task id, or null. |
| `est_minutes`, `minutes` | The same integer minute count when a guess is known. The planner reads `est_minutes`. A year view reads `minutes`. |
| `cost` | Integer minor units (cents for USD). |
| `cost_items` | Line items `{label, amount, currency}`. |
| `kind` | `wait` or null. |
| `wait_days`, `wait_text`, `plan_later` | Wait and "plan later" fields the planner reads. |
| `depends_on` | Task ids that must finish first. |
| `recur` | Recurrence text. Input `recur_text` is stored as `recur`. |
| `recur_rule` | The recurrence object from `docs/recur_rule.md`. |
| `goal_rank` | Rank inside the category. |
| `refs`, `source_note`, `notes` | References and the Dump note id this task came from. |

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
      "by": "human"
    }
  ],
  "unscheduled": [],
  "overload_weeks": []
}
```

`GET /api/plan/items?from=YYYY-MM-DD&to=YYYY-MM-DD` returns items whose
span overlaps that inclusive range:

```json
{
  "from": "2026-06-01",
  "to": "2026-06-28",
  "items": []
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
