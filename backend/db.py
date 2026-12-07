"""SQLite schema, WAL mode, and small helpers. Migrates itself on startup."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    customer TEXT NOT NULL DEFAULT '',
    contact TEXT,
    contact_email TEXT,
    contact_phone TEXT,
    channel TEXT,
    ask TEXT NOT NULL DEFAULT '',
    opened TEXT,
    last_activity TEXT,
    idle_business_days INTEGER,
    stage TEXT NOT NULL,
    kanban_column TEXT NOT NULL,
    stalled INTEGER NOT NULL DEFAULT 0,
    owner TEXT,
    next_action TEXT,
    need_date TEXT,
    promise_date TEXT,
    est_value REAL,
    priority TEXT,
    quote_number TEXT,
    po_number TEXT,
    so_number TEXT,
    tracking_number TEXT,
    refs_json TEXT NOT NULL DEFAULT '[]',
    flags_json TEXT NOT NULL DEFAULT '{}',
    status TEXT,
    status_reason TEXT,
    outlook_web_link TEXT,
    outlook_conversation_id TEXT,
    manual_overrides_json TEXT NOT NULL DEFAULT '{}',
    line_items_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS supplier_rfqs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    supplier_name TEXT NOT NULL,
    contact_name TEXT,
    contact_email TEXT,
    contact_phone TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    quoted_price REAL,
    lead_time TEXT,
    ship_to_branch TEXT,
    supplier_quote_ref TEXT,
    notes TEXT,
    sent_at TEXT,
    last_touch_at TEXT,
    outlook_message_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_rfq_external
    ON supplier_rfqs(external_id) WHERE external_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS timeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,
    conversation_id TEXT,
    sender TEXT,
    sender_address TEXT,
    recipients TEXT,
    subject TEXT,
    body TEXT,
    snippet TEXT,
    event_ts TEXT,
    outlook_web_link TEXT,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    matched_confidence REAL,
    dismissed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_timeline_external
    ON timeline_events(external_id) WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_timeline_job ON timeline_events(job_id);
CREATE INDEX IF NOT EXISTS idx_timeline_conversation ON timeline_events(conversation_id);

CREATE TABLE IF NOT EXISTS job_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id TEXT,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_note_external
    ON job_notes(external_id) WHERE external_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS draft_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
    draft_type TEXT NOT NULL,
    to_recipients TEXT,
    cc_recipients TEXT,
    subject TEXT,
    body TEXT,
    reply_to_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    status_note TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    source TEXT PRIMARY KEY,
    last_sync_at TEXT,
    last_status TEXT,
    counts_json TEXT,
    error_message TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS sync_triggers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    acknowledged_at TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    detail TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _ensure_column(conn, "timeline_events", "dismissed", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "supplier_rfqs", "external_id", "TEXT")
    _ensure_column(conn, "job_notes", "external_id", "TEXT")
    _ensure_column(conn, "jobs", "ball_in_court", "TEXT DEFAULT ''")
    _ensure_column(conn, "jobs", "inside_action_type", "TEXT DEFAULT 'none'")
    _ensure_column(conn, "jobs", "inside_action", "TEXT DEFAULT ''")
    _ensure_column(conn, "jobs", "ball_in_court_locked", "INTEGER DEFAULT 0")
    from backend.ball import backfill_ball

    backfill_ball(conn)
    conn.commit()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in have:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def loads(value: str | None, fallback: object) -> object:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.conn = connect(self.path)
        migrate(self.conn)

    def write(self, fn):
        with self._lock:
            try:
                result = fn(self.conn)
                self.conn.commit()
                return result
            except Exception:
                self.conn.rollback()
                raise

    def read(self, fn):
        with self._lock:
            return fn(self.conn)
