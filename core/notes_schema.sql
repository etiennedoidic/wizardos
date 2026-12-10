-- Imported notes and the blobs they point at.
--
-- These tables are deliberately not the plan tables in core/schema.sql
-- (category, goal, task, purchase, oplog). Both scripts can be applied to
-- one database: nothing here drops or alters those tables, and this file
-- does not set user_version.
--
-- Requires SQLite 3.37+ (STRICT tables), which ships with Python 3.12.
-- Re-running this script is safe.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    author TEXT,
    author_kind TEXT NOT NULL CHECK (author_kind IN ('human', 'agent', 'unknown')),
    category TEXT,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    content_hash TEXT NOT NULL CHECK (length(content_hash) = 64),
    derived_from TEXT,
    mtime TEXT NOT NULL,
    imported_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_notes_author ON notes (author, category);
CREATE INDEX IF NOT EXISTS idx_notes_content_hash ON notes (content_hash);
CREATE INDEX IF NOT EXISTS idx_notes_derived_from ON notes (derived_from);

CREATE TABLE IF NOT EXISTS blobs (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size >= 0 AND size = length(data)),
    sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
    data BLOB NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_blobs_sha256 ON blobs (sha256);

-- Parsed LifeCategoryTasks JSON for one note. Not the plan task table.
CREATE TABLE IF NOT EXISTS note_extract (
    note_id INTEGER PRIMARY KEY REFERENCES notes (id) ON DELETE CASCADE,
    document TEXT NOT NULL CHECK (json_valid(document))
) STRICT;
