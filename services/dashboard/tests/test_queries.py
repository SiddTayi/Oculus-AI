from datetime import date, datetime, timedelta, timezone

from oculus_dashboard.memory.timeutil import iso

from conftest import DAY_START_UTC, seed_minute, seed_run

DAY = date(2026, 12, 1)


def at(h, m=0):  # local-hour helper: local = UTC-6
    return DAY_START_UTC + timedelta(hours=h - 4, minutes=m)


def seed_day(db):
    # 09:00-10:00 calm, 10:00-10:30 stress run with a dip, 10:30-10:40 away (break), 10:40-12:00 working
    seed_run(db, at(9), 60, stress=20)
    seed_run(db, at(10), 10, stress=65, drivers="brow furrow")
    seed_run(db, at(10, 10), 3, stress=40)  # dip of 3 minutes: merged
    seed_run(db, at(10, 13), 7, stress=85, drivers="elevated heart rate")
    seed_run(db, at(10, 20), 10, stress=20)
    seed_run(db, at(10, 30), 10, stress=None, present=False, hr=None)
    seed_run(db, at(10, 40), 80, stress=25)
    seed_run(db, at(14), 5, stress=75)  # a separate, smaller peak at 14:00


def test_stress_summary(db, mem):
    seed_day(db)
    s = mem.stress_summary(DAY)
    assert s["max"] == 85
    assert s["minutes_by_level"]["high"] == 7 and s["minutes_by_level"]["elevated"] == 15
    assert s["minutes_by_level"]["low"] == 60 + 10 + 80 and s["minutes_by_level"]["moderate"] == 3
    assert s["coverage_min"] == 60 + 10 + 3 + 7 + 10 + 10 + 80 + 5
    assert s["expected_min"] == 15 * 60  # clock = 19:00 local, day started 04:00
    assert 20 < s["avg"] < 40


def test_stress_summary_empty_day(mem):
    s = mem.stress_summary(date(2026, 11, 1))
    assert s["avg"] is None and s["coverage_min"] == 0


def test_peaks_merge_short_dips_and_rank(db, mem):
    seed_day(db)
    peaks = mem.stress_peaks(DAY)
    assert len(peaks) == 2
    top = peaks[0]
    assert top["peak"] == 85 and top["start"] == iso(at(10)) and top["end"] == iso(at(10, 20))
    assert top["drivers_mode"] == "brow furrow" or top["drivers_mode"] == "elevated heart rate"
    assert peaks[1]["peak"] == 75
    assert len(mem.stress_peaks(DAY, n=1)) == 1
    assert mem.stress_peaks(DAY, min_score=90) == []


def test_peaks_not_merged_when_gap_over_3_minutes(db, mem):
    seed_run(db, at(9), 5, stress=70)
    seed_run(db, at(9, 5), 4, stress=10)  # 4-minute dip splits them
    seed_run(db, at(9, 9), 5, stress=70)
    assert len(mem.stress_peaks(DAY)) == 2


def test_breaks_and_longest_sitting(db, mem):
    seed_day(db)
    assert mem.breaks(DAY) == [{"start": iso(at(10, 30)), "minutes": 10}]
    sit = mem.longest_sitting(DAY)
    assert sit["start"] == iso(at(9)) and sit["minutes"] == 90


def test_short_absence_is_not_a_break(db, mem):
    seed_run(db, at(9), 20)
    seed_run(db, at(9, 20), 3, present=False)
    seed_run(db, at(9, 23), 20)
    assert mem.breaks(DAY) == []
    assert mem.longest_sitting(DAY)["minutes"] == 43


def test_trailing_absence_and_data_gap_are_not_breaks(db, mem):
    seed_run(db, at(9), 20)
    seed_run(db, at(9, 20), 10, present=False)  # still away at the end of data
    assert mem.breaks(DAY) == []


def test_presence_timeline(db, mem):
    seed_day(db)
    segs = mem.presence_timeline(DAY)
    away = [s for s in segs if not s["present"]]
    assert away == [{"start": iso(at(10, 30)), "end": iso(at(10, 40)), "present": False}]


def test_summary_sentence(db, mem, clock):
    seed_day(db)
    clock.t = at(12)
    text = mem.summary(at(10))
    assert text.startswith("Since 10:00 AM, stress averaged")
    assert "peaking at 85 around 10:13 AM" in text
    assert mem.summary(at(20)) == ""


def test_timeline_has_gaps_as_nulls_and_nudge_markers(db, mem, clock):
    seed_run(db, at(9), 3, stress=30)
    seed_run(db, at(9, 5), 2, stress=50)
    mem.upsert_nudge({"id": "n1", "ts": iso(at(9, 4)), "rule_id": "stress_break", "status": "sent"})
    clock.t = at(9, 8)
    tl = mem.timeline(DAY)
    i = tl["ts"].index(int(at(9).timestamp()))
    assert tl["stress"][i:i + 7] == [30, 30, 30, None, None, 50, 50]
    assert tl["nudges"][0]["rule_id"] == "stress_break"
    hourly = mem.timeline(DAY, "hour")
    assert len(hourly["ts"]) < len(tl["ts"])


def test_nudges_upsert_log_and_stats(mem):
    t = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    mem.upsert_nudge({"id": "a", "ts": iso(t), "rule_id": "r", "status": "sent", "text": "hi"})
    mem.upsert_nudge({"id": "a", "ts": iso(t), "rule_id": "r", "status": "sent", "text": "hi", "response": "accepted"})
    mem.upsert_nudge({"id": "b", "ts": iso(t + timedelta(minutes=1)), "status": "suppressed", "reason": "snoozed"})
    log = mem.nudge_log()
    assert [n["id"] for n in log] == ["b", "a"]
    assert log[1]["response"] == "accepted"
    assert mem.nudge_stats(DAY) == {"sent": 1, "suppressed_by_reason": {"snoozed": 1}, "responses": {"accepted": 1}}
    assert [n["id"] for n in mem.nudge_log(since=t + timedelta(seconds=30))] == ["b"]


def test_conversations(mem):
    cid = mem.add_conversation({"started_ts": "2026-12-01T18:00:00Z", "source": "friday", "summary": "planned the week", "topics": ["planning"]})
    assert mem.add_conversation({"id": cid, "started_ts": "2026-12-01T18:00:00Z", "source": "friday", "summary": "x", "topics": []}) == cid
    cs = mem.conversation_summaries(DAY)
    assert len(cs) == 1 and cs[0]["summary"] == "x"


def test_daily_debrief_golden(db, mem):
    seed_day(db)
    mem.upsert_nudge({"id": "a", "ts": iso(at(10, 15)), "status": "sent", "response": "accepted"})
    mem.add_conversation({"started_ts": iso(at(12)), "source": "alexa", "summary": "s", "topics": ["lunch", "taxes"]})
    d = mem.daily_debrief(DAY)
    assert d["facts"]["present_minutes"] == 90 + 80 + 5
    assert d["text"] == (
        "You were at your desk for 2 hours and 55 minutes. Stress averaged 29 out of 100. "
        "Your biggest spike was 85 at 10:13 AM. You took 1 break. "
        "Your longest stretch without a break was 90 minutes. I sent 1 nudge and you followed 1. "
        "We talked about lunch, taxes."
    )


def test_debrief_empty_day(mem):
    assert mem.daily_debrief(date(2026, 11, 1))["text"] == "I don't have any data for that day."


def test_day_bounds_dst_day(mem):
    from oculus_dashboard.memory.timeutil import day_bounds
    from conftest import TZ
    from datetime import time

    s, e = day_bounds(date(2027, 3, 13), TZ, time(4, 0))  # 04:00 CST -> 04:00 CDT: 23h day
    assert (e - s) == timedelta(hours=23)
