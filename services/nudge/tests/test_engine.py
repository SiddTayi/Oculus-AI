from datetime import timedelta

from oculus_nudge.engine import RuleEngine, render
from oculus_nudge.rules import parse_rules
from conftest import Feeder, local, user_state
from oculus_nudge.clock import FakeClock

STRESS = dict(level="elevated", score=65)


def ids(fired):
    return [(round(t), d.rule_id, d.cooldown_blocked) for t, d in fired]


# ---- stress_break ------------------------------------------------------
def test_stress_break_fires_at_exactly_20_min(feeder):
    feeder.run(25 * 60, **STRESS)
    assert ids(feeder.fired) == [(1200, "stress_break", False)]
    assert "20 minutes" in feeder.fired[0][1].text_fallback


def test_stress_break_not_before_20_min(feeder):
    feeder.run(20 * 60, **STRESS)  # t=0..1199
    assert feeder.fired == []


def test_stress_break_requires_presence(feeder):
    feeder.run(25 * 60, present=False, **STRESS)
    assert feeder.fired == []


def test_gap_tolerance_null_blip_does_not_reset(feeder):
    feeder.run(10 * 60, **STRESS)
    feeder.run(30, level=None, score=None)  # 30 s null blip < 60 s tolerance
    feeder.run(11 * 60, **STRESS)
    assert len(feeder.fired) == 1


def test_long_gap_resets_timer(feeder):
    feeder.run(10 * 60, **STRESS)
    feeder.run(90, level="low", score=10)  # > 60 s tolerance
    feeder.run(15 * 60, **STRESS)
    assert feeder.fired == []
    feeder.run(6 * 60, **STRESS)
    assert len(feeder.fired) == 1


def test_sse_reconnect_gap_within_tolerance(feeder, clock):
    feeder.run(10 * 60, **STRESS)
    clock.advance(45)  # no events at all for 45 s
    feeder.run(10 * 60 + 1, **STRESS)
    assert len(feeder.fired) == 1


def test_rearm_on_clear_needs_clear_and_cooldown(feeder):
    feeder.run(3 * 3600, **STRESS)  # continuously stressed for 3 h: only the first fire
    assert len(feeder.fired) == 1
    feeder.run(120, level="low", score=10)  # clears
    feeder.run(25 * 60, **STRESS)  # cooldown (60m from t=1200s) has elapsed long ago -> fires
    assert [d.rule_id for _, d in feeder.fired] == ["stress_break"] * 2
    assert not feeder.fired[1][1].cooldown_blocked


def test_cooldown_blocks_second_run_and_reports_once(feeder):
    feeder.run(25 * 60, **STRESS)  # fires at 20:00
    feeder.run(120, level="low", score=10)  # clear (t=1620..1740)
    feeder.run(25 * 60, **STRESS)  # would fire at ~t=3000 s, inside 60 min cooldown
    assert ids(feeder.fired)[0] == (1200, "stress_break", False)
    blocked = [f for f in feeder.fired if f[1].cooldown_blocked]
    assert len(blocked) == 1 and len(feeder.fired) == 2


def test_fires_after_cooldown_even_if_still_stressed_after_reblock(feeder):
    feeder.run(25 * 60, **STRESS)
    feeder.run(120, level="low", score=10)
    feeder.run(2 * 3600, **STRESS)  # blocked once, then cooldown ends mid-run -> fires
    kinds = [(d.cooldown_blocked) for _, d in feeder.fired]
    assert kinds == [False, True, False]
    assert feeder.fired[2][0] >= 1200 + 3600


# ---- stand_up ----------------------------------------------------------
def test_stand_up_fires_then_cooldown_then_again(feeder):
    feeder.run(60, msb=89)
    assert feeder.fired == []
    feeder.run(1, msb=90)
    assert [d.rule_id for _, d in feeder.fired] == ["stand_up"]
    assert "90 minutes" in feeder.fired[0][1].text_fallback
    feeder.run(44 * 60, msb=95)
    assert len(feeder.fired) == 1  # same run, still cooling down: silent, no marker
    feeder.run(2 * 60, msb=100)
    assert len(feeder.fired) == 2
    assert 2700 <= feeder.fired[1][0] - feeder.fired[0][0] <= 2701


def test_stand_up_null_field_false(feeder):
    feeder.run(10, msb=None)
    assert feeder.fired == []


# ---- sleep -------------------------------------------------------------
def test_sleep_fires_after_5_min_at_night():
    clock = FakeClock(local(2026, 12, 1, 23, 0))
    f = Feeder(RuleEngine(parse_rules(open("rules.yaml").read())), clock)
    f.run(6 * 60, perclos=0.2)
    assert ids(f.fired) == [(300, "sleep", False)]


def test_sleep_not_during_day(feeder):
    feeder.run(10 * 60, perclos=0.3)
    assert feeder.fired == []


def test_sleep_window_wraps_midnight():
    clock = FakeClock(local(2026, 12, 2, 0, 30))
    f = Feeder(RuleEngine(parse_rules(open("rules.yaml").read())), clock)
    f.run(301, perclos=0.2)
    assert len(f.fired) == 1


def test_sleep_window_follows_dst(ruleset):
    # 2027-03-14 is US DST start. 09:00 UTC is 04:00 CDT (outside 22:00-04:00); a fixed -6 offset would say 03:00.
    from datetime import datetime, timezone
    # 08:57 UTC = 03:57 CDT: window closes after 3 min (<5 min `for`), so no fire. A fixed -6 offset would fire.
    for start, expect in ((datetime(2027, 3, 14, 8, 57, tzinfo=timezone.utc), 0), (datetime(2027, 3, 14, 8, 0, tzinfo=timezone.utc), 1)):
        clock = FakeClock(start)
        f = Feeder(RuleEngine(ruleset), clock)
        f.run(6 * 60, perclos=0.2)
        assert len(f.fired) == expect, start


# ---- welcome_back / second_person -------------------------------------
def test_welcome_back_after_30_min_away(feeder, clock):
    feeder.step()  # present
    feeder.event("presence", {"present": False})
    clock.advance(timedelta(minutes=45))
    ds = feeder.event("presence", {"present": True})
    assert [d.rule_id for d in ds] == ["welcome_back"]
    assert ds[0].text_fallback == "Welcome back. You were away 45 minutes."
    assert ds[0].ctx["derived"]["left_at"]


def test_welcome_back_not_when_short_away(feeder, clock):
    feeder.step()
    feeder.event("presence", {"present": False})
    clock.advance(timedelta(minutes=10))
    assert feeder.event("presence", {"present": True}) == []


def test_welcome_back_unknown_when_started_absent(feeder, clock):
    feeder.step(present=False)  # engine starts while user is away
    clock.advance(timedelta(minutes=90))
    assert feeder.event("presence", {"present": True}) == []
    assert feeder.engine.away_minutes is None


def test_welcome_back_with_state_flip_arriving_first(feeder, clock):
    feeder.step()
    feeder.event("presence", {"present": False})
    clock.advance(timedelta(minutes=40))
    feeder.step(present=True)  # state event wins the race
    ds = feeder.event("presence", {"present": True})
    assert [d.rule_id for d in ds] == ["welcome_back"]


def test_welcome_back_cooldown(clock):
    # default cooldown (30m) equals the min away time, so use a longer one to see it bite
    feeder = Feeder(RuleEngine(parse_rules(open("rules.yaml").read().replace("cooldown: 30m", "cooldown: 3h"))), clock)
    out = []
    for _ in range(2):
        feeder.step()
        feeder.event("presence", {"present": False})
        clock.advance(timedelta(minutes=31))
        out += feeder.event("presence", {"present": True})
    assert [d.cooldown_blocked for d in out] == [False, True]


def test_second_person_disabled_by_default(feeder):
    assert feeder.event("person_entered", {"faces": 2}) == []


def test_second_person_when_enabled(clock):
    rs = parse_rules(open("rules.yaml").read().replace("enabled: false", "enabled: true"))
    f = Feeder(RuleEngine(rs), clock)
    assert f.event("person_entered", {"faces": 1}) == []
    ds = f.event("person_entered", {"faces": 2})
    assert [d.rule_id for d in ds] == ["second_person"]
    clock.advance(60)
    assert f.event("person_entered", {"faces": 2})[0].cooldown_blocked


# ---- misc --------------------------------------------------------------
def test_unknown_events_ignored(feeder):
    assert feeder.event("mode", {"mode": "focus"}) == []


def test_render_whitelist_and_missing_keys():
    scope = {"state": {"session": {"minutes_since_break": 90.0}}, "derived": {}}
    assert render("a {session.minutes_since_break}  b {nope} {__class__} {away_minutes}.", scope) == "a 90 b ."
    assert render("{summary}x", scope, {"summary": "S"}) == "Sx"


def test_disabled_rule_never_fires(ruleset, clock):
    rs = parse_rules(open("rules.yaml").read().replace("id: stand_up\n", "id: stand_up\n    enabled: false\n"))
    f = Feeder(RuleEngine(rs), clock)
    f.run(10, msb=200)
    assert f.fired == []


def test_seed_last_emit_restores_cooldown(engine, clock):
    engine.seed_last_emit({"stand_up": clock.now() - timedelta(minutes=10)})
    f = Feeder(engine, clock)
    f.run(5, msb=100)
    assert [d.cooldown_blocked for _, d in f.fired] == [True]


def test_condition_holds(feeder):
    feeder.step(msb=100)
    assert feeder.engine.condition_holds("stand_up", feeder.clock.now())
    feeder.step(msb=5)
    assert not feeder.engine.condition_holds("stand_up", feeder.clock.now())
    assert not feeder.engine.condition_holds("nope", feeder.clock.now())
