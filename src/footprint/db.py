"""SQLite storage.

The database holds derived facts only: domains, dates, counts, which of your
addresses a service used, and a capped number of subject lines as evidence.
Message bodies are never stored. Message-IDs are stored only as truncated
SHA-256 hashes, to avoid double counting when exports overlap.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import paths

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS services (
    id                  INTEGER PRIMARY KEY,
    domain              TEXT NOT NULL UNIQUE,
    name                TEXT NOT NULL,
    name_votes          TEXT NOT NULL DEFAULT '{}',
    first_seen          TEXT,
    last_seen           TEXT,
    message_count       INTEGER NOT NULL DEFAULT 0,
    category_counts     TEXT NOT NULL DEFAULT '{}',
    addresses           TEXT NOT NULL DEFAULT '[]',
    sources             TEXT NOT NULL DEFAULT '[]',
    in_password_manager INTEGER NOT NULL DEFAULT 0,
    pm_usernames        TEXT NOT NULL DEFAULT '[]',
    jdm_name            TEXT,
    jdm_url             TEXT,
    jdm_difficulty      TEXT,
    jdm_notes           TEXT,
    jdm_email           TEXT,
    breached            INTEGER NOT NULL DEFAULT 0,
    breaches            TEXT NOT NULL DEFAULT '[]',
    possibly_deleted    INTEGER NOT NULL DEFAULT 0,
    priority_tier       INTEGER,
    priority_reason     TEXT,
    score               REAL,
    updated_at          TEXT
);

CREATE TABLE IF NOT EXISTS evidence (
    id          INTEGER PRIMARY KEY,
    service_id  INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    date        TEXT,
    subject     TEXT NOT NULL,
    category    TEXT NOT NULL,
    source      TEXT NOT NULL,
    UNIQUE (service_id, date, subject)
);
CREATE INDEX IF NOT EXISTS evidence_service ON evidence(service_id);

CREATE TABLE IF NOT EXISTS seen_messages (
    key TEXT PRIMARY KEY
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS scans (
    id               INTEGER PRIMARY KEY,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    inputs           TEXT NOT NULL,
    messages_read    INTEGER NOT NULL DEFAULT 0,
    messages_new     INTEGER NOT NULL DEFAULT 0,
    services_touched INTEGER NOT NULL DEFAULT 0
);

-- Module 2: action tracker -------------------------------------------------
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,          -- account | broker | google_results | manual
    key           TEXT NOT NULL,          -- domain, delistd broker id, URL or slug
    title         TEXT NOT NULL,
    domain        TEXT,
    service_id    INTEGER REFERENCES services(id) ON DELETE SET NULL,
    status        TEXT NOT NULL DEFAULT 'found',
    priority      INTEGER NOT NULL DEFAULT 3,   -- 1 (most urgent) .. 5
    link          TEXT,                   -- where to act (deletion page, form, confirmation link)
    action        TEXT,                   -- what to do there
    needs_manual  INTEGER NOT NULL DEFAULT 0,   -- login / CAPTCHA / ID check / form: you must do it
    notes         TEXT NOT NULL DEFAULT '',
    source        TEXT NOT NULL DEFAULT 'manual',
    requested_on  TEXT,
    due_on        TEXT,                   -- follow up if nothing happened by then
    recheck_on    TEXT,                   -- verify the removal stuck
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (kind, key)
);
CREATE INDEX IF NOT EXISTS items_status ON items(status);

CREATE TABLE IF NOT EXISTS item_events (
    id          INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    at          TEXT NOT NULL,
    from_status TEXT,
    to_status   TEXT,
    note        TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS item_events_item ON item_events(item_id);

-- Module 3: deletion-request drafts. Bodies are NOT stored: they contain your
-- name, which lives only in the encrypted profile. A draft is a template name
-- plus non-secret parameters and is rendered on demand.
CREATE TABLE IF NOT EXISTS drafts (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    template      TEXT NOT NULL,
    to_addr       TEXT NOT NULL DEFAULT '',
    account_email TEXT NOT NULL DEFAULT '',
    username      TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'draft',  -- draft | approved | sent | failed | discarded
    batch_id      INTEGER REFERENCES batches(id),
    message_id    TEXT,
    error         TEXT,
    created_at    TEXT NOT NULL,
    sent_at       TEXT
);
CREATE INDEX IF NOT EXISTS drafts_status ON drafts(status);

CREATE TABLE IF NOT EXISTS batches (
    id          INTEGER PRIMARY KEY,
    approved_at TEXT NOT NULL,
    approved_by TEXT NOT NULL,     -- 'ui' or 'cli'
    size        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hibp_breaches (
    account      TEXT NOT NULL,
    name         TEXT NOT NULL,
    title        TEXT NOT NULL,
    domain       TEXT NOT NULL,
    breach_date  TEXT NOT NULL,
    data_classes TEXT NOT NULL,
    checked_at   TEXT NOT NULL,
    PRIMARY KEY (account, name)
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path) if path else paths.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
    )
    conn.commit()
    if new:
        paths.restrict_permissions(path)
    return conn


# Non-personal settings. Personal values (SMTP login, your state) are in the profile.
DEFAULT_SETTINGS = {
    "daily_send_cap": "10",
    "smtp_host": "127.0.0.1",   # Proton Mail Bridge
    "smtp_port": "1025",
    "smtp_security": "starttls",  # starttls | ssl
    "smtp_cafile": "",          # Bridge's exported certificate; optional on 127.0.0.1
    "broker_recheck_days": "90",
    "request_followup_days": "45",
}


def get_setting(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else DEFAULT_SETTINGS[key]


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    if key not in DEFAULT_SETTINGS:
        raise ValueError(f"Unknown setting {key!r}. Known: {', '.join(DEFAULT_SETTINGS)}")
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()


def loads(value: str | None, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
