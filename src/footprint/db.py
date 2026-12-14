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

SCHEMA_VERSION = 1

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
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
    )
    conn.commit()
    if new:
        paths.restrict_permissions(path)
    return conn


def loads(value: str | None, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
