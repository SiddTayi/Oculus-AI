"""Nightly retention: minute_agg -> hour_agg after N days, hard delete after a year."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any

from .db import MemoryDB
from .timeutil import iso, parse_iso

VACUUM_EVERY = timedelta(days=7)


def _wavg(rows: list[Any], col: str, weight: str) -> float | None:
    pts = [(r[col], r[weight]) for r in rows if r[col] is not None and r[weight]]
    tot = sum(w for _, w in pts)
    return sum(v * w for v, w in pts) / tot if tot else None


def _wmode(rows: list[Any], col: str) -> str | None:
    c: Counter[str] = Counter()
    for r in rows:
        if r[col]:
            c[r[col]] += 1
    return c.most_common(1)[0][0] if c else None


def roll_up_hour(hour_ts: str, rows: list[Any]) -> tuple:
    scores: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for r in rows:
        for k, v in json.loads(r["expr_scores_avg"] or "{}").items():
            scores[k].append((v, r["samples"]))
    sc = {k: round(sum(v * w for v, w in pts) / sum(w for _, w in pts), 4) for k, pts in scores.items()}
    return (
        hour_ts, len(rows), sum(r["samples"] for r in rows), sum(r["present_s"] for r in rows),
        max(r["faces_max"] for r in rows), _wavg(rows, "stress_avg", "samples"),
        max((r["stress_max"] for r in rows if r["stress_max"] is not None), default=None),
        _wmode(rows, "stress_level_mode"), _wavg(rows, "hr_avg", "hr_n"), sum(r["hr_n"] for r in rows),
        _wavg(rows, "blink_avg", "samples"), _wavg(rows, "perclos_avg", "samples"),
        _wmode(rows, "expr_dominant_mode"), json.dumps(sc), _wmode(rows, "drivers_mode"), rows[-1]["minutes_since_break"],
    )


def run_retention(db: MemoryDB, now: datetime, minute_days: int = 30, retention_days: int = 365) -> dict[str, int]:
    """Idempotent. Returns counts of what it did."""
    cutoff = (now - timedelta(days=minute_days)).replace(minute=0, second=0, microsecond=0)
    rows = db.query("SELECT * FROM minute_agg WHERE minute_ts < ? ORDER BY minute_ts", (iso(cutoff),))
    by_hour: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        by_hour[r["minute_ts"][:13] + ":00:00Z"].append(r)
    with db._lock:
        for hour_ts, rs in by_hour.items():
            db.conn.execute(
                "INSERT OR REPLACE INTO hour_agg (hour_ts, minutes, samples, present_s, faces_max, stress_avg, stress_max, "
                "stress_level_mode, hr_avg, hr_n, blink_avg, perclos_avg, expr_dominant_mode, expr_scores_avg, drivers_mode, "
                "minutes_since_break) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", roll_up_hour(hour_ts, rs))
        db.conn.execute("DELETE FROM minute_agg WHERE minute_ts < ?", (iso(cutoff),))
        old = iso(now - timedelta(days=retention_days))
        deleted = 0
        for table, col in (("hour_agg", "hour_ts"), ("events", "ts"), ("nudges", "ts"),
                           ("conversations", "started_ts"), ("debriefs", "generated_ts")):
            deleted += db.conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (old,)).rowcount
        db.conn.commit()
    vacuumed = 0
    last = db.query("SELECT value FROM meta WHERE key='last_vacuum'")
    if not last or now - parse_iso(last[0]["value"]) >= VACUUM_EVERY:
        with db._lock:
            db.conn.execute("VACUUM")
        db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_vacuum', ?)", (iso(now),))
        vacuumed = 1
    return {"minutes_rolled": len(rows), "hours_written": len(by_hour), "deleted": deleted, "vacuumed": vacuumed}
