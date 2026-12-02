import json
from datetime import datetime, timedelta, timezone

from oculus_dashboard.memory import Memory
from oculus_dashboard.memory.retention import run_retention
from oculus_dashboard.memory.timeutil import iso

from conftest import TZ, seed_minute

NOW = datetime(2026, 12, 1, 12, 30, tzinfo=timezone.utc)


def test_rollup_preserves_weighted_averages(db):
    old = NOW - timedelta(days=40)
    old = old.replace(minute=0, second=0, microsecond=0)
    vals = [10, 20, 30, 60]
    for i, v in enumerate(vals):
        seed_minute(db, old + timedelta(minutes=i), stress=v, hr=60 + v)
    seed_minute(db, NOW - timedelta(days=1), stress=33)  # recent: untouched
    out = run_retention(db, NOW)
    assert out["minutes_rolled"] == 4 and out["hours_written"] == 1
    assert [r["minute_ts"] for r in db.query("SELECT minute_ts FROM minute_agg")] == [iso(NOW - timedelta(days=1))]
    h = db.query("SELECT * FROM hour_agg")[0]
    assert h["hour_ts"] == iso(old) and h["minutes"] == 4 and h["samples"] == 240
    assert h["stress_avg"] == sum(vals) / 4 and h["stress_max"] == 60
    assert h["hr_avg"] == 60 + sum(vals) / 4 and h["hr_n"] == 240
    assert json.loads(h["expr_scores_avg"]) == {"neutral": 0.6}


def test_rollup_is_idempotent_and_queries_read_hour_rows(db):
    old = (NOW - timedelta(days=40)).replace(minute=0, second=0, microsecond=0)
    for i in range(5):
        seed_minute(db, old + timedelta(minutes=i), stress=70)
    run_retention(db, NOW); run_retention(db, NOW)
    assert len(db.query("SELECT * FROM hour_agg")) == 1
    mem = Memory(db, TZ, clock=lambda: NOW)
    day = old.astimezone(TZ).date()
    s = mem.stress_summary(day if (old.astimezone(TZ).hour >= 4) else day - timedelta(days=1))
    assert s["avg"] == 70 and s["coverage_min"] == 5


def test_hard_delete_after_retention(db):
    ancient = NOW - timedelta(days=400)
    db.execute("INSERT INTO nudges (id, ts) VALUES ('old', ?)", (iso(ancient),))
    db.execute("INSERT INTO nudges (id, ts) VALUES ('new', ?)", (iso(NOW - timedelta(days=2)),))
    db.execute("INSERT INTO events (ts, type) VALUES (?, 'gap')", (iso(ancient),))
    db.execute("INSERT INTO conversations (id, started_ts, source) VALUES ('c', ?, 'alexa')", (iso(ancient),))
    db.execute("INSERT INTO hour_agg (hour_ts, minutes, samples, present_s, faces_max) VALUES (?,1,1,1,1)", (iso(ancient),))
    out = run_retention(db, NOW)
    assert out["deleted"] == 4
    assert [r["id"] for r in db.query("SELECT id FROM nudges")] == ["new"]


def test_vacuum_runs_weekly(db):
    assert run_retention(db, NOW)["vacuumed"] == 1
    assert run_retention(db, NOW + timedelta(days=1))["vacuumed"] == 0
    assert run_retention(db, NOW + timedelta(days=8))["vacuumed"] == 1
