"""SQLite storage: a structured event database with provenance and geospatial search.

Reading order for the tables:

    sources -> documents -> document_revisions -> claims -> events -> projects

A *claim* is one statement made by one document. An *event* is what the claims add up to.
Events and project status are always recomputed from claims (see resolve.py); nothing else
writes them. That is what keeps the timeline honest and a refresh repeatable.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE sources (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    publisher    TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('regulator','owner','contractor','press','public')),
    homepage     TEXT,
    license      TEXT,
    access_basis TEXT,                    -- why we are allowed to read it
    data_as_of   TEXT                     -- the publisher's own freshness stamp, if it has one
);

CREATE TABLE facilities (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    address    TEXT,
    address_key TEXT,                     -- normalised street address, for matching
    lat        REAL,
    lon        REAL,
    name_source_url TEXT                  -- evidence for the name, when it is not the address
);
CREATE INDEX facilities_address ON facilities(address_key);

CREATE TABLE projects (
    id            INTEGER PRIMARY KEY,
    slug          TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    facility_id   INTEGER REFERENCES facilities(id),
    project_type  TEXT NOT NULL DEFAULT 'other',
    owner         TEXT,
    scope         TEXT,
    address       TEXT,
    area          TEXT,                   -- neighbourhood or community plan area
    zip           TEXT,
    lat           REAL,
    lon           REAL,
    valuation     INTEGER,
    floor_area    INTEGER,
    origin        TEXT NOT NULL,          -- 'discovered' | 'curated' | 'manual'
    merged_into   INTEGER REFERENCES projects(id),
    created_at    TEXT NOT NULL,
    -- Derived by resolve.py. Cached here so lists and maps are fast.
    stage_rank    INTEGER,
    stage         TEXT NOT NULL DEFAULT 'unverified',
    side_status   TEXT,
    status_since  TEXT,
    status_event_id INTEGER,
    resolved_at   TEXT
);
CREATE INDEX projects_facility ON projects(facility_id);

CREATE VIRTUAL TABLE projects_geo USING rtree(id, min_lat, max_lat, min_lon, max_lon);
CREATE VIRTUAL TABLE projects_fts USING fts5(
    title, aliases, facility, address, area, owner, scope, tokenize = 'porter unicode61');

CREATE TABLE project_aliases (
    project_id INTEGER NOT NULL REFERENCES projects(id),
    name       TEXT NOT NULL,
    UNIQUE (project_id, name)
);

CREATE TABLE project_identifiers (
    scheme     TEXT NOT NULL,             -- e.g. 'ladbs-permit', 'district-project'
    value      TEXT NOT NULL,
    project_id INTEGER NOT NULL REFERENCES projects(id),
    PRIMARY KEY (scheme, value)
);
CREATE INDEX identifiers_project ON project_identifiers(project_id);

CREATE TABLE participants (
    project_id  INTEGER NOT NULL REFERENCES projects(id),
    role        TEXT NOT NULL,
    name        TEXT NOT NULL,
    document_id INTEGER REFERENCES documents(id),
    UNIQUE (project_id, role, name)
);

CREATE TABLE documents (
    id            INTEGER PRIMARY KEY,
    source_id     TEXT NOT NULL REFERENCES sources(id),
    external_key  TEXT NOT NULL,
    url           TEXT,                   -- where a person can read it
    data_url      TEXT,                   -- the exact record, when the source has an API
    title         TEXT NOT NULL,
    doc_type      TEXT NOT NULL,
    published     TEXT,
    photo_url     TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    UNIQUE (source_id, external_key)
);

CREATE TABLE document_revisions (
    id           INTEGER PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id),
    rev_no       INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    content      TEXT NOT NULL,
    published    TEXT,
    fetched_at   TEXT NOT NULL,
    UNIQUE (document_id, rev_no)
);

CREATE TABLE claims (
    id            INTEGER PRIMARY KEY,
    document_id   INTEGER NOT NULL REFERENCES documents(id),
    revision_id   INTEGER NOT NULL REFERENCES document_revisions(id),
    project_id    INTEGER REFERENCES projects(id),
    subject       TEXT NOT NULL DEFAULT '',  -- which project the document says this is about
    slot          TEXT NOT NULL,             -- identity of the statement within its document
    milestone     TEXT NOT NULL,
    modality      TEXT NOT NULL CHECK (modality IN ('actual','planned')),
    qualifier     TEXT NOT NULL DEFAULT '',  -- permit number, contract number, phase
    date_start    TEXT,
    date_end      TEXT,
    date_precision TEXT,
    date_text     TEXT,
    date_kind     TEXT NOT NULL DEFAULT 'on' CHECK (date_kind IN ('on','by')),
    stated_on     TEXT NOT NULL,
    undated       INTEGER NOT NULL DEFAULT 0, -- 1: the document gives no date, so stated_on is the day it was read
    quote         TEXT NOT NULL,             -- verbatim text or field from the document
    detail        TEXT,
    method        TEXT NOT NULL,             -- 'record' | 'text-rule' | 'curated' | 'manual'
    state         TEXT NOT NULL DEFAULT 'accepted'
                  CHECK (state IN ('accepted','pending','rejected','superseded','withdrawn')),
    verdict       TEXT CHECK (verdict IN ('confirmed','rejected')),  -- human decision
    event_id      INTEGER REFERENCES events(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL
);
CREATE INDEX claims_project ON claims(project_id);
CREATE INDEX claims_document ON claims(document_id, slot);
CREATE INDEX claims_event ON claims(event_id);

CREATE TABLE events (
    id            INTEGER PRIMARY KEY,
    project_id    INTEGER NOT NULL REFERENCES projects(id),
    track         TEXT NOT NULL CHECK (track IN ('actual','planned')),
    milestone     TEXT NOT NULL,
    qualifier     TEXT NOT NULL DEFAULT '',
    date_start    TEXT,
    date_end      TEXT,
    date_precision TEXT,
    date_text     TEXT,
    date_kind     TEXT NOT NULL DEFAULT 'on',
    state         TEXT NOT NULL,   -- actual: confirmed|reported
                                   -- planned: open|overdue|met|passed|void
    date_conflict INTEGER NOT NULL DEFAULT 0,
    detail        TEXT,
    first_recorded_at TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX events_project ON events(project_id);

-- Every batch of work: a refresh, a correction, a manual addition.
CREATE TABLE runs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,            -- 'refresh' | 'correction' | 'setup'
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running',  -- running|ok|partial|failed
    stats       TEXT
);

CREATE TABLE source_checks (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    source_id   TEXT NOT NULL REFERENCES sources(id),
    checked_at  TEXT NOT NULL,
    outcome     TEXT NOT NULL CHECK (outcome IN ('ok','failed','blocked')),
    error       TEXT,
    documents   INTEGER NOT NULL DEFAULT 0,
    changed     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX source_checks_source ON source_checks(source_id, id);

-- Kept apart from events on purpose: "we could not look" is not "nothing happened".
CREATE TABLE project_checks (
    project_id      INTEGER NOT NULL REFERENCES projects(id),
    source_id       TEXT NOT NULL REFERENCES sources(id),
    last_attempt_at TEXT NOT NULL,
    last_success_at TEXT,
    last_outcome    TEXT NOT NULL,
    last_error      TEXT,
    failures        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, source_id)
);

-- Append-only history of what changed in our understanding, and when.
CREATE TABLE changes (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER NOT NULL REFERENCES runs(id),
    project_id INTEGER NOT NULL REFERENCES projects(id),
    event_id   INTEGER,
    kind       TEXT NOT NULL,
    summary    TEXT NOT NULL,
    signature  TEXT NOT NULL,             -- same development -> same signature -> one alert
    material   INTEGER NOT NULL,
    baseline   INTEGER NOT NULL DEFAULT 0, -- first load of a project's history
    rank_before INTEGER,                   -- the project's stage before this run
    created_at TEXT NOT NULL
);
CREATE INDEX changes_run ON changes(run_id);
CREATE INDEX changes_project ON changes(project_id);

CREATE TABLE review_items (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,            -- 'match' | 'claim' | 'conflict'
    dedupe_key  TEXT NOT NULL UNIQUE,
    document_id INTEGER REFERENCES documents(id),
    project_id  INTEGER REFERENCES projects(id),
    subject     TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL,
    payload     TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL,
    resolved_at TEXT,
    resolution  TEXT
);

-- A person's decision about which project a document's subject means. Outranks the matcher.
CREATE TABLE assignments (
    document_id INTEGER NOT NULL REFERENCES documents(id),
    subject     TEXT NOT NULL,
    project_id  INTEGER REFERENCES projects(id),   -- NULL: not a project we track
    PRIMARY KEY (document_id, subject)
);

CREATE TABLE corrections (
    id         INTEGER PRIMARY KEY,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL,
    about      TEXT NOT NULL DEFAULT '',  -- the projects or document, by name, as they were then
    before     TEXT,
    after      TEXT,
    note       TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE followers (
    id         INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,      -- browser cookie, stored hashed
    feed_token TEXT NOT NULL UNIQUE,      -- lets a feed reader fetch alerts, nothing else
    created_at TEXT NOT NULL
);

CREATE TABLE follows (
    id          INTEGER PRIMARY KEY,
    follower_id INTEGER NOT NULL REFERENCES followers(id),
    project_id  INTEGER REFERENCES projects(id),
    filter      TEXT,                     -- JSON filter when not following one project
    label       TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (follower_id, project_id),
    UNIQUE (follower_id, filter)
);

CREATE TABLE alerts (
    id          INTEGER PRIMARY KEY,
    follower_id INTEGER NOT NULL REFERENCES followers(id),
    project_id  INTEGER NOT NULL REFERENCES projects(id),
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    headline    TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    read_at     TEXT,
    UNIQUE (follower_id, project_id, run_id)
);
CREATE TABLE alerted_signatures (
    follower_id INTEGER NOT NULL REFERENCES followers(id),
    signature   TEXT NOT NULL,
    PRIMARY KEY (follower_id, signature)
);
"""

MIGRATIONS = [SCHEMA_V1]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: str | Path) -> sqlite3.Connection:
    path = str(path)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError("This database was created by a newer version of CivicScope.")
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        conn.executescript(f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")


@contextmanager
def transaction(conn: sqlite3.Connection):
    """All-or-nothing writes. Nested use joins the outer transaction."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def get_meta(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))


def index_project(conn: sqlite3.Connection, project_id: int) -> None:
    """Keep the text and spatial indexes in step with a project row."""
    conn.execute("DELETE FROM projects_fts WHERE rowid = ?", (project_id,))
    conn.execute("DELETE FROM projects_geo WHERE id = ?", (project_id,))
    row = conn.execute(
        "SELECT p.*, f.name AS facility FROM projects p LEFT JOIN facilities f ON f.id = p.facility_id "
        "WHERE p.id = ? AND p.merged_into IS NULL", (project_id,)).fetchone()
    if row is None:
        return
    aliases = " ; ".join(r["name"] for r in conn.execute(
        "SELECT name FROM project_aliases WHERE project_id = ?", (project_id,)))
    identifiers = " ".join(r["value"] for r in conn.execute(
        "SELECT value FROM project_identifiers WHERE project_id = ?", (project_id,)))
    conn.execute(
        "INSERT INTO projects_fts (rowid, title, aliases, facility, address, area, owner, scope) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (project_id, row["title"], f"{aliases} {identifiers}", row["facility"] or "",
         f"{row['address'] or ''} {row['zip'] or ''}", row["area"] or "", row["owner"] or "",
         row["scope"] or ""))
    if row["lat"] is not None and row["lon"] is not None:
        conn.execute("INSERT INTO projects_geo VALUES (?, ?, ?, ?, ?)",
                     (project_id, row["lat"], row["lat"], row["lon"], row["lon"]))
