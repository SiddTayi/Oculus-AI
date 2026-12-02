"""Local SQLite state (NDG): mode, snooze, sent ledger (budget), recent nudge records."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class NudgeStore:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS sent (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
                rule_id TEXT NOT NULL, priority TEXT NOT NULL, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS sent_ts ON sent(ts);
            CREATE TABLE IF NOT EXISTS nudges (id TEXT PRIMARY KEY, ts REAL NOT NULL, body TEXT NOT NULL);
            """
        )

    # kv
    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str | None) -> None:
        if value is None:
            self.db.execute("DELETE FROM kv WHERE key=?", (key,))
        else:
            self.db.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    # budget ledger
    def add_sent(self, ts: datetime, rule_id: str, priority: str, text: str) -> None:
        self.db.execute("INSERT INTO sent(ts,rule_id,priority,text) VALUES(?,?,?,?)", (ts.timestamp(), rule_id, priority, text))
        self.db.commit()

    def sent_since(self, since: datetime) -> list[tuple[float, str, str, str]]:
        return self.db.execute(
            "SELECT ts,rule_id,priority,text FROM sent WHERE ts>=? ORDER BY ts", (since.timestamp(),)
        ).fetchall()

    def last_sent_by_rule(self) -> dict[str, datetime]:
        rows = self.db.execute("SELECT rule_id, MAX(ts) FROM sent GROUP BY rule_id").fetchall()
        return {r: datetime.fromtimestamp(t, timezone.utc) for r, t in rows}

    # nudge records
    def save_nudge(self, nudge: dict[str, Any]) -> None:
        ts = datetime.fromisoformat(nudge["ts"]).timestamp()
        self.db.execute(
            "INSERT INTO nudges(id,ts,body) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (nudge["id"], ts, json.dumps(nudge)),
        )
        self.db.commit()

    def recent_nudges(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT body FROM nudges ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def get_nudge(self, nudge_id: str) -> dict[str, Any] | None:
        row = self.db.execute("SELECT body FROM nudges WHERE id=?", (nudge_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def close(self) -> None:
        self.db.close()
