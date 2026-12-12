# WizardOS

Not an operating system. A layout and later a PWA on top of
[friendly-hosting](friendly-hosting/README.md).

## First-time owner

On the Mac that will host (or on a laptop while you develop):

```
./wizard-init.sh
```

It asks whether pages should be private (Tailscale only), public, or both.
Then it:

1. Writes `~/wizard/{app,data,seeds,blobs,config}` and puts the Wall in
   the existing public tree (`~/www/wall`).
2. Calls friendly-hosting `owner-init.sh` (users, Tailscale, Serve).
3. If you chose public or both, calls `enable-public-www.sh`.

It refuses to create a second owner instance if another macOS user on this
Mac already has `~/wizard/config/instance.json` with `"role": "owner"`.

`wizard-init.sh` does not itself run `sysadminctl`, `tailscale up`, ACL
writes, Funnel, cloudflared, or `pmset`. Those stay in friendly-hosting.

## Layout only

If the unix user already exists (a renter with SSH, or you re-running):

```
./scripts/wizard-layout.sh --role owner
./scripts/wizard-layout.sh --role renter
```

## Hosting without WizardOS

Use `friendly-hosting/` on its own. Defaults there are `~/srv` (private)
and `~/www` (public). No Wall, no seeds.

## Plan export

A plan id is the `category.plan` string. The plan exists when at least one
category uses that exact value. Tasks in those categories, or on a goal in
those categories, are scheduled together. `GET /api/plan/<id>.json`,
`GET /api/plan/<id>.tsv`, and `GET /api/plan/<id>.ics` serve that schedule.
An unknown id is 404.

Intake date, horizon, weekly hours, and blocked dates are query parameters
(`intake_date`, `horizon_end`, `hours_per_week`, `blocked_dates`, plus
`goal_rank` and `dtstamp`). They are not columns in the store. Defaults
are the planner's: 40 hours per week, horizon ending the day before the
intake date's anniversary, intake date today (UTC).
`plan_export.register(router)` mounts the routes with `router.add`. The
router captures one path segment, so the pattern is
`GET /api/plan/{plan_file}` and the segment is `<id>.json`, `<id>.tsv`,
or `<id>.ics`. The handler reads `request.config.store`.
`core.plan_export` holds the renderers.

`.json` is the planner result: `rows`, `overload_weeks`, `unscheduled`.

`.tsv` is one row per scheduled planner row. The header is fixed:

```
id	title	category	type	start	end	h_per_week	est_source	goal	depends_on	cost	source_note
```

| Column | Meaning |
|---|---|
| `id` | Task id. |
| `title` | Task title. |
| `category` | Category name, or empty. |
| `type` | Task type. |
| `start`, `end` | Occupied days, `YYYY-MM-DD`. One recurring occurrence has `start` = `end`. |
| `h_per_week` | Allocated hours divided by the ISO weeks the row touches. Numeric. |
| `est_source` | Where the estimate came from, or empty. |
| `goal` | Goal name, or empty. |
| `depends_on` | Comma-separated task ids, ascending, no spaces. Parent, plus a sprint's gating planning tasks. Empty if none. |
| `cost` | Linked purchase total in minor units, or empty. Goal purchases when the task has a goal; otherwise category purchases with no goal. One currency is an integer. Mixed currencies are `amount CODE` pairs sorted by code. |
| `source_note` | Stored note, or empty. |

Tabs, newlines, and backslashes in a value are escaped (`\\`, `\n`, `\t`).

`.ics` is RFC 5545 text: all-day events, exclusive `DTEND`, recurring tasks as one event with an `RRULE` taken from the planner's `recur` text. `DTSTAMP` can be fixed with the `dtstamp` query parameter (`YYYYMMDDTHHMMSSZ`). The column contract and the RRULE table live in `core/plan_export.py`.

## Budget ledger

Purchases stay in the `purchase` table: integer minor units, a currency, and links to a category and/or a goal. A `budget` row is a non-negative cap in those same units. `month` is `YYYY-MM`, or null when the cap is not one calendar month. Spent against a goal cap is that goal's purchases. A category cap with no goal counts the category. A cap with neither counts every purchase in that currency. Setting the same scope again updates the amount. Creates and amount changes append an `oplog` row (`entity` `purchase` or `budget`).

`user_version` 2 is that table plus `'budget'` in the oplog check. Older databases are rebuilt by `Store.init_schema` because SQLite will not alter a CHECK in place.

`ledger.register(router)` mounts JSON routes. The handler reads `request.config.store`. Query values are lists. `GET` reads; `POST` writes.

- `GET /api/ledger/purchases` — filter with `plan`, `category_id`, `goal_id`, `start`, `end`, `currency`, `month`
- `POST /api/ledger/purchases` — record a purchase (`amount`, `date`, optional `currency`, `description`, `category_id`, `goal_id`)
- `POST /api/ledger/costs` — record a cost note. Body `date`, plus `cost_items` (`label`, `amount`, `currency`) or `text`. Amounts are minor units: `$450` is `45000`. When `cost_items` is present, including `[]`, those items are the purchases and `$NNN` matches in `text` are not added. When `cost_items` is omitted, each `$NNN` or `US$NNN` in `text` is a USD purchase. `€` and `£` are recorded only from `cost_items`.
- `GET /api/ledger/totals` — the same purchase filters; sums per currency, category, goal, and month, never mixing currencies
- `GET /api/ledger/budgets` — filter with `plan`, `category_id`, `goal_id`, `currency`, `month`
- `POST /api/ledger/budgets` — set a cap (`amount`, optional `currency`, `category_id`, `goal_id`, `month`)
- `GET /api/ledger/report` — each matching budget with `spent` and `remaining` (`amount - spent`)

`tests/fixtures/cost_lines.json` is the shared parse of those notes: `[{text, items:[{label, amount, currency}], total}]`. `amount` and `total` are minor units. Totals still add the purchase rows already stored. A description that contains `$NNN` is not scanned again.
