"""SQLite connection (WAL) plus a tiny versioned-migration runner."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

_AGG_COLS = """
    samples INTEGER NOT NULL,
    present_s INTEGER NOT NULL,
    faces_max INTEGER NOT NULL,
    stress_avg REAL, stress_max REAL, stress_level_mode TEXT,
    hr_avg REAL, hr_n INTEGER NOT NULL DEFAULT 0,
    blink_avg REAL, perclos_avg REAL,
    expr_dominant_mode TEXT, expr_scores_avg TEXT, drivers_mode TEXT,
    minutes_since_break REAL
"""

# Append-only. Index + 1 == schema version.
MIGRATIONS: list[str] = [
    f"""
    CREATE TABLE minute_agg (minute_ts TEXT PRIMARY KEY, {_AGG_COLS});
    CREATE TABLE hour_agg (hour_ts TEXT PRIMARY KEY, minutes INTEGER NOT NULL, {_AGG_COLS});
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, type TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{{}}');
    CREATE TABLE nudges (
        id TEXT PRIMARY KEY, ts TEXT NOT NULL, rule_id TEXT, priority TEXT, text TEXT,
        phrased_by TEXT, status TEXT, reason TEXT, response TEXT, response_ts TEXT,
        delivered INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE conversations (
        id TEXT PRIMARY KEY, started_ts TEXT NOT NULL, ended_ts TEXT, source TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '', topics TEXT NOT NULL DEFAULT '[]', mood TEXT);
    CREATE TABLE debriefs (day TEXT PRIMARY KEY, generated_ts TEXT NOT NULL, facts TEXT NOT NULL, text TEXT NOT NULL);
    """,
    """
    CREATE INDEX idx_events_ts ON events(ts);
    CREATE INDEX idx_nudges_ts ON nudges(ts);
    CREATE INDEX idx_conv_started ON conversations(started_ts);
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """,
]


class MemoryDB:
    """Thread-safe single connection. The dashboard process is the single writer."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.migrate()

    def schema_version(self) -> int:
        with self._lock:
            return self.conn.execute("PRAGMA user_version").fetchone()[0]

    def migrate(self, migrations: list[str] | None = None) -> int:
        """Apply pending migrations in order, each in its own transaction. Returns the new version."""
        migrations = MIGRATIONS if migrations is None else migrations
        with self._lock:
            current = self.schema_version()
            for i in range(current, len(migrations)):
                try:
                    self.conn.execute("BEGIN")
                    for stmt in filter(str.strip, migrations[i].split(";")):
                        self.conn.execute(stmt)
                    self.conn.execute(f"PRAGMA user_version={i + 1}")
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise
            return self.schema_version()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            self.conn.commit()
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self.conn.close()
