import json
from datetime import datetime, timedelta, timezone

from oculus_dashboard.memory import MinuteAggregator

from conftest import FakeClock


def st(present=True, score=50.0, level="moderate", hr=72.0, conf=0.8, expr="neutral", drivers=("brow furrow",), msb=10, faces=1):
    return {
        "present": present, "faces": faces,
        "vitals": {"heart_rate_bpm": hr, "hr_confidence": conf, "blink_rate_per_min": 12.0, "perclos": 0.1},
        "stress": {"score": score, "level": level, "drivers": list(drivers)},
        "expression": {"dominant": expr, "scores": {"neutral": 0.5, "happy": 0.1}},
        "session": {"minutes_since_break": msb},
    }


def make(db):
    clock = FakeClock(datetime(2026, 12, 1, 15, 0, 0, tzinfo=timezone.utc))
    return clock, MinuteAggregator(db, clock)


def stream(clock, agg, seconds, **kw):
    for _ in range(seconds):
        agg.feed(st(**kw))
        clock.advance(seconds=1)


def rows(db):
    return db.query("SELECT * FROM minute_agg ORDER BY minute_ts")


def test_one_row_per_closed_minute(db):
    clock, agg = make(db)
    stream(clock, agg, 150)  # 2.5 minutes
    assert [r["minute_ts"] for r in rows(db)] == ["2026-12-01T15:00:00Z", "2026-12-01T15:01:00Z"]  # third still open
    agg.flush()
    assert len(rows(db)) == 3
    assert rows(db)[2]["samples"] == 30


def test_aggregate_values(db):
    clock, agg = make(db)
    for i in range(60):
        agg.feed(st(score=40 + i % 2 * 20, level="moderate" if i % 2 == 0 else "elevated", present=i < 45, faces=2 if i == 3 else 1))
        clock.advance(seconds=1)
    agg.feed(st())  # opens next minute, closes the first
    r = rows(db)[0]
    assert (r["samples"], r["present_s"], r["faces_max"]) == (60, 45, 2)
    assert r["stress_avg"] == 50 and r["stress_max"] == 60
    assert r["stress_level_mode"] in ("moderate", "elevated")
    assert r["hr_avg"] == 72 and r["hr_n"] == 60
    assert r["expr_dominant_mode"] == "neutral" and r["drivers_mode"] == "brow furrow"
    assert json.loads(r["expr_scores_avg"]) == {"neutral": 0.5, "happy": 0.1}
    assert r["minutes_since_break"] == 10


def test_low_confidence_hr_and_nulls_are_excluded(db):
    clock, agg = make(db)
    for conf in [0.2] * 30 + [0.9] * 10:
        agg.feed(st(hr=100.0 if conf < 0.5 else 60.0, conf=conf))
        clock.advance(seconds=1)
    agg.feed({"present": False, "stress": {"score": None}, "vitals": {}, "expression": {}, "session": {}})
    agg.flush()
    r = rows(db)[0]
    assert r["hr_n"] == 10 and r["hr_avg"] == 60
    assert r["stress_avg"] == 50  # the null-score sample doesn't drag it down


def test_row_with_no_stress_data_has_null_stress(db):
    clock, agg = make(db)
    agg.feed({"present": False})
    agg.flush()
    r = rows(db)[0]
    assert r["samples"] == 1 and r["stress_avg"] is None and r["hr_avg"] is None


def test_outage_writes_no_rows_and_a_gap_event(db):
    clock, agg = make(db)
    stream(clock, agg, 60)
    clock.advance(minutes=10)  # vision down
    stream(clock, agg, 60)
    agg.flush()
    ts = [r["minute_ts"] for r in rows(db)]
    assert ts == ["2026-12-01T15:00:00Z", "2026-12-01T15:11:00Z"]
    gaps = db.query("SELECT * FROM events WHERE type='gap'")
    assert len(gaps) == 1 and json.loads(gaps[0]["payload"])["minutes"] >= 10


def test_short_gap_is_not_an_event(db):
    clock, agg = make(db)
    stream(clock, agg, 60)
    clock.advance(seconds=30)
    stream(clock, agg, 60)
    assert db.query("SELECT * FROM events WHERE type='gap'") == []


def test_8_hours_is_at_most_480_rows(db):
    clock, agg = make(db)
    for _ in range(8 * 3600):  # 8 h of 1 Hz samples
        agg.feed(st())
        clock.advance(seconds=1)
    agg.flush()
    assert len(rows(db)) == 480
