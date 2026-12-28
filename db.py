"""SQLite access for the staging pipeline.

``conn()`` opens the database, enables WAL, and applies additive migrations.

Status flow: new -> ready -> staged -> approved -> sent -> replied -> won,
with skip, rejected, stage_failed and dead as exits. "Needs a contact", "off
market" and "excluded" are separate columns, so a lead never loses its place.
"""

from __future__ import annotations

import datetime as dt
import random
import sqlite3
import time
from collections.abc import Callable
from typing import TypeVar

import config

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS targets(
  id INTEGER PRIMARY KEY, url TEXT UNIQUE, address TEXT, price INTEGER, dom INTEGER,
  photos INTEGER, agent TEXT, broker TEXT, phone TEXT, source TEXT, score REAL,
  status TEXT DEFAULT 'new', room TEXT, light TEXT, tier TEXT,
  staged_path TEXT, added TEXT DEFAULT CURRENT_TIMESTAMP,
  sent_at TEXT, replied_at TEXT, reply_kind TEXT, sold_at TEXT, notes TEXT);

-- Every active listing seen in search, qualified or not. This is the only
-- source of price-cut history, because search results do not include it.
CREATE TABLE IF NOT EXISTS snapshots(
  property_id INTEGER PRIMARY KEY, mls_id TEXT, region_id INTEGER, price INTEGER,
  first_seen TEXT, last_seen TEXT, cut_at TEXT, cut_from INTEGER,
  relisted_at TEXT, gone_at TEXT);

-- Append-only outreach history. Reports read this, not the current status.
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL, at TEXT NOT NULL,
  kind TEXT NOT NULL, channel TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS events_target ON events(target_id, kind);

-- Emails sent from the app, so follow-ups land in the same thread.
CREATE TABLE IF NOT EXISTS mails(
  id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
  recipient TEXT, subject TEXT, message_id TEXT);

-- Sender identity, edited in the app or with outreach.py sender.
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);

-- More photos staged after an agent says yes.
CREATE TABLE IF NOT EXISTS extras(
  id INTEGER PRIMARY KEY, target_id INTEGER NOT NULL, photo_url TEXT NOT NULL, room TEXT,
  before_path TEXT, staged_path TEXT, qc_flag TEXT, status TEXT DEFAULT 'staged',
  cost REAL, created_at TEXT);

-- What was delivered and what was agreed. Money is collected outside this app.
CREATE TABLE IF NOT EXISTS orders(
  target_id INTEGER PRIMARY KEY, images INTEGER, amount REAL, folder TEXT,
  created_at TEXT, delivered_at TEXT);
"""

# Additive columns only. Each ALTER is gated on PRAGMA table_info.
NEW_COLUMNS: tuple[tuple[str, str], ...] = (
    ("first_photo", "TEXT"),
    ("photos_json", "TEXT"),
    ("email", "TEXT"),
    ("vision_json", "TEXT"),
    ("vision_model", "TEXT"),
    ("vision_cost", "REAL"),
    ("stage_model", "TEXT"),
    ("stage_seed", "INTEGER"),
    ("stage_cost", "REAL"),
    ("stage_attempts", "INTEGER DEFAULT 0"),
    ("qc_flag", "TEXT"),
    ("error", "TEXT"),
    ("followups", "INTEGER DEFAULT 0"),
    # listing facts (any feed can fill these)
    ("property_id", "INTEGER"),
    ("mls_id", "TEXT"),
    ("region_id", "INTEGER"),
    ("city", "TEXT"),
    ("state", "TEXT"),
    ("zip", "TEXT"),
    ("property_type", "TEXT"),
    ("beds", "REAL"),
    ("baths", "REAL"),
    ("sqft", "INTEGER"),
    ("year_built", "INTEGER"),
    ("new_construction", "INTEGER DEFAULT 0"),
    ("remarks", "TEXT"),
    ("last_seen", "TEXT"),
    ("gone_at", "TEXT"),
    ("cut_at", "TEXT"),
    ("cut_from", "INTEGER"),
    ("relisted_at", "TEXT"),
    ("exclude_reason", "TEXT"),
    # contact
    ("contact_source", "TEXT"),
    ("contact_ok", "INTEGER DEFAULT 0"),
    ("agent_key", "TEXT"),
    ("office_phone", "TEXT"),
    ("contact_url", "TEXT"),
    ("contact_checked_at", "TEXT"),
    # vision and staging. stage_photo is never written by harvest.
    ("triage_json", "TEXT"),
    ("candidates_json", "TEXT"),
    ("vision_attempts", "INTEGER DEFAULT 0"),
    ("stage_photo", "TEXT"),
    ("photo_hash", "TEXT"),
    ("source_path", "TEXT"),
    ("render_version", "INTEGER DEFAULT 0"),
    ("reject_reason", "TEXT"),
    ("structure_json", "TEXT"),
    ("qc_json", "TEXT"),
    ("look", "TEXT"),
    ("look_at", "TEXT"),
    ("look_want", "TEXT"),
    # when the agent and photo owner agreed to show this pair on the website
    ("proof_ok_at", "TEXT"),
    # outreach
    ("next_follow_at", "TEXT"),
    ("message_id", "TEXT"),
)


def now() -> str:
    """Return the current UTC time as a sortable ISO string."""
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def migrate(c: sqlite3.Connection) -> None:
    """Add pipeline columns if they are absent. Safe to run on every connect."""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(targets)")}
    for name, decl in NEW_COLUMNS:
        if name not in cols:
            try:
                c.execute(f"ALTER TABLE targets ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError as exc:
                # Another worker may have added it between the check and the ALTER.
                if "duplicate column" not in str(exc):
                    raise
    c.commit()


def add_event(
    c: sqlite3.Connection, target_id: int, kind: str,
    channel: str | None = None, detail: str | None = None,
) -> None:
    """Append one outreach event."""
    c.execute(
        "INSERT INTO events(target_id, at, kind, channel, detail) VALUES (?,?,?,?,?)",
        (target_id, now(), kind, channel, detail),
    )


def write_retry(work: Callable[[], T], attempts: int = 5) -> T:
    """Run ``work``, retrying SQLite locked errors with jittered backoff."""
    last: sqlite3.OperationalError | None = None
    for attempt in range(attempts):
        try:
            return work()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            last = exc
            if attempt + 1 == attempts:
                raise
            time.sleep(0.2 + random.uniform(0.0, 0.2))
    raise last  # pragma: no cover


def conn() -> sqlite3.Connection:
    """Open the pipeline database with WAL and a 15s busy timeout."""
    c = sqlite3.connect(config.DB, timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=15000")
    c.executescript(SCHEMA)
    migrate(c)
    return c
