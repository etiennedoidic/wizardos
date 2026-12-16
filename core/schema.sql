-- WizardOS plan store.
-- Categories are rows, scoped to a plan. Any number. Do not assume a fixed set.
-- Re-running this script is safe: tables and indexes are created if missing.
-- Requires SQLite 3.37+ (STRICT tables), which ships with Python 3.12.

PRAGMA foreign_keys = ON;
-- user_version 2 adds the budget table and the oplog entity 'budget'.
-- SQLite cannot alter a CHECK, so Store.init_schema rebuilds oplog when
-- an older database still lists only category, goal, task, and purchase.
PRAGMA user_version = 2;

CREATE TABLE IF NOT EXISTS category (
    id INTEGER PRIMARY KEY,
    plan TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (plan, name)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_category_plan ON category (plan);

CREATE TABLE IF NOT EXISTS goal (
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES category (id) ON DELETE RESTRICT,
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'done', 'paused', 'dropped')),
    target_date TEXT CHECK (
        target_date IS NULL
        OR (date(target_date) IS NOT NULL AND date(target_date) = target_date)
    ),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (category_id, name)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_goal_category ON goal (category_id);

-- type is one of planning, work, sprint, recurring, habit-reserved.
-- sprint_days, when set, is an integer from 1 to 33 inclusive.
-- parent_id is a subtask link. source_note and source_anchor record
-- where an imported task came from.
-- kind is 'wait' for a wait step (no work). wait_days is its calendar length.
-- recur_rule is a seasonal recurrence object as JSON text. See docs/recur_rule.md.
-- depends_on is a JSON array of task ids (other categories allowed). Null if none.
-- wait_text is a condition with no date ("when truck sells"). goal_rank is
-- the task's order inside its category. Rank 1 is first.
-- plan_later 1 asks the planner for a Plan later placeholder before this step.
-- session_hours, span_days, and wait_for describe a planning span.
-- refs is a JSON array of note ids (scrolls) linked to the task.
CREATE TABLE IF NOT EXISTS task (
    id INTEGER PRIMARY KEY,
    goal_id INTEGER REFERENCES goal (id) ON DELETE RESTRICT,
    category_id INTEGER REFERENCES category (id) ON DELETE RESTRICT,
    parent_id INTEGER REFERENCES task (id) ON DELETE CASCADE,
    type TEXT NOT NULL CHECK (
        type IN ('planning', 'work', 'sprint', 'recurring', 'habit-reserved')
    ),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'doing', 'done', 'blocked', 'dropped')),
    source_note TEXT,
    source_anchor TEXT,
    est_minutes INTEGER CHECK (est_minutes IS NULL OR est_minutes >= 0),
    est_source TEXT,
    sprint_days INTEGER CHECK (sprint_days IS NULL OR sprint_days BETWEEN 1 AND 33),
    recur TEXT,
    kind TEXT CHECK (kind IS NULL OR kind = 'wait'),
    wait_days INTEGER CHECK (wait_days IS NULL OR wait_days >= 1),
    recur_rule TEXT,
    depends_on TEXT CHECK (depends_on IS NULL OR json_type(depends_on) = 'array'),
    wait_text TEXT CHECK (wait_text IS NULL OR length(trim(wait_text)) > 0),
    goal_rank INTEGER CHECK (goal_rank IS NULL OR goal_rank >= 1),
    plan_later INTEGER NOT NULL DEFAULT 0 CHECK (plan_later IN (0, 1)),
    session_hours REAL CHECK (session_hours IS NULL OR session_hours > 0),
    span_days INTEGER,
    wait_for TEXT CHECK (wait_for IS NULL OR length(trim(wait_for)) > 0),
    refs TEXT CHECK (refs IS NULL OR json_type(refs) = 'array'),
    start TEXT CHECK (start IS NULL OR datetime(start) IS NOT NULL),
    "end" TEXT CHECK ("end" IS NULL OR datetime("end") IS NOT NULL),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    CHECK (start IS NULL OR "end" IS NULL OR datetime(start) <= datetime("end"))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_task_goal ON task (goal_id);
CREATE INDEX IF NOT EXISTS idx_task_category ON task (category_id);
CREATE INDEX IF NOT EXISTS idx_task_parent ON task (parent_id);
CREATE INDEX IF NOT EXISTS idx_task_type ON task (type);
CREATE INDEX IF NOT EXISTS idx_task_status ON task (status);

-- Budget ledger. amount is an integer in minor currency units (cents for USD).
-- date is a calendar day, YYYY-MM-DD.
CREATE TABLE IF NOT EXISTS purchase (
    id INTEGER PRIMARY KEY,
    category_id INTEGER REFERENCES category (id) ON DELETE RESTRICT,
    goal_id INTEGER REFERENCES goal (id) ON DELETE RESTRICT,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD' CHECK (length(trim(currency)) > 0),
    date TEXT NOT NULL CHECK (date("date") IS NOT NULL AND date("date") = "date"),
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_purchase_category ON purchase (category_id);
CREATE INDEX IF NOT EXISTS idx_purchase_goal ON purchase (goal_id);
CREATE INDEX IF NOT EXISTS idx_purchase_date ON purchase (date);

-- A budget is a cap in minor units for one currency. month is YYYY-MM, or
-- NULL when the cap is not tied to one calendar month. Spent is the sum of
-- purchase.amount in the same currency: a goal cap counts that goal, a
-- category cap with no goal counts that category, and a cap with neither
-- counts every purchase in the currency.
CREATE TABLE IF NOT EXISTS budget (
    id INTEGER PRIMARY KEY,
    category_id INTEGER REFERENCES category (id) ON DELETE RESTRICT,
    goal_id INTEGER REFERENCES goal (id) ON DELETE RESTRICT,
    amount INTEGER NOT NULL CHECK (amount >= 0),
    currency TEXT NOT NULL DEFAULT 'USD' CHECK (length(trim(currency)) > 0),
    month TEXT CHECK (
        month IS NULL
        OR (
            length(month) = 7
            AND substr(month, 5, 1) = '-'
            AND date(month || '-01') IS NOT NULL
        )
    ),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_budget_category ON budget (category_id);
CREATE INDEX IF NOT EXISTS idx_budget_goal ON budget (goal_id);
CREATE INDEX IF NOT EXISTS idx_budget_month ON budget (month);

-- One row per create, update, or delete. payload is the record as JSON text.
CREATE TABLE IF NOT EXISTS oplog (
    id INTEGER PRIMARY KEY,
    timestamp TEXT NOT NULL,
    op TEXT NOT NULL CHECK (op IN ('create', 'update', 'delete')),
    entity TEXT NOT NULL CHECK (entity IN ('category', 'goal', 'task', 'purchase', 'budget')),
    entity_id INTEGER NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload))
) STRICT;

CREATE INDEX IF NOT EXISTS idx_oplog_entity ON oplog (entity, entity_id);
CREATE INDEX IF NOT EXISTS idx_oplog_timestamp ON oplog (timestamp);
