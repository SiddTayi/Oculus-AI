from datetime import datetime, timedelta, timezone

import pytest

from oculus_nudge.governor import BudgetCfg, Governor
from oculus_nudge.store import NudgeStore
from conftest import CHI, decision, local


def mk(engine, ruleset, rule, now, text=None):
    return decision(engine, ruleset, rule, now, text)


def spend(gov, engine, ruleset, now, n, priority_rule="stress_break"):
    for i in range(n):
        d = mk(engine, ruleset, priority_rule, now, f"spent {now.isoformat()} {i}")
        gov.record_sent(d, d.text_fallback, now)


# ---- quiet hours -------------------------------------------------------
def test_quiet_hours_low_suppressed_normal_deferred_high_passes(engine, ruleset, governor):
    now = local(2026, 12, 1, 23, 45)
    assert governor.evaluate(mk(engine, ruleset, "stand_up", now), now).reason == "quiet_hours"
    v = governor.evaluate(mk(engine, ruleset, "stress_break", now), now)
    assert (v.status, v.reason) == ("deferred", "quiet_hours")
    assert v.retry_at.astimezone(CHI).strftime("%H:%M %d") == "07:30 02"
    d = mk(engine, ruleset, "stress_break", now)
    d.priority = "high"
    assert governor.evaluate(d, now).status == "allow"


def test_quiet_hours_deferral_after_midnight_targets_same_day(engine, ruleset, governor):
    now = local(2026, 12, 2, 1, 0)
    v = governor.evaluate(mk(engine, ruleset, "stress_break", now), now)
    assert v.retry_at.astimezone(CHI).strftime("%H:%M %d") == "07:30 02"


def test_rule_can_override_global_quiet_hours(engine, ruleset, governor):
    now = local(2026, 12, 1, 23, 45)
    assert governor.evaluate(mk(engine, ruleset, "sleep", now), now).status == "allow"


# ---- modes / snooze ----------------------------------------------------
def test_focus_mode(engine, ruleset, governor):
    governor.set_mode("focus")
    now = local(2026, 12, 1, 12)
    assert governor.evaluate(mk(engine, ruleset, "stand_up", now), now).reason == "focus_mode"
    v = governor.evaluate(mk(engine, ruleset, "stress_break", now), now)
    assert (v.status, v.reason, v.retry_at) == ("deferred", "focus_mode", None)
    d = mk(engine, ruleset, "stress_break", now)
    d.rule = d.rule.model_copy(update={"focus_ok": True})
    assert governor.evaluate(d, now).status == "allow"
    d.priority = "high"
    d.rule = ruleset.get("stress_break")
    assert governor.evaluate(d, now).status == "allow"


def test_mode_off_only_high(engine, ruleset, governor):
    governor.set_mode("off")
    now = local(2026, 12, 1, 12)
    d = mk(engine, ruleset, "stress_break", now)
    assert governor.evaluate(d, now).reason == "mode_off"
    d.priority = "high"
    assert governor.evaluate(d, now).status == "allow"


def test_bad_mode_rejected(governor):
    with pytest.raises(ValueError):
        governor.set_mode("party")


def test_snooze_blocks_until_expiry(engine, ruleset, governor):
    now = local(2026, 12, 1, 12)
    until = governor.snooze(30, now)
    assert until == now + timedelta(minutes=30)
    d = mk(engine, ruleset, "stress_break", now)
    assert governor.evaluate(d, now).reason == "snoozed"
    d.priority = "high"
    assert governor.evaluate(d, now).status == "allow"
    later = now + timedelta(minutes=31)
    assert governor.evaluate(mk(engine, ruleset, "stress_break", later), later).status == "allow"


def test_clear_snooze(engine, ruleset, governor):
    now = local(2026, 12, 1, 12)
    governor.snooze(30, now)
    governor.clear_snooze()
    assert governor.snooze_until(now) is None


def test_mode_and_snooze_survive_restart(tmp_path, ruleset):
    db = str(tmp_path / "s.db")
    g1 = Governor(ruleset.global_, BudgetCfg(), NudgeStore(db))
    now = local(2026, 12, 1, 12)
    g1.set_mode("focus")
    g1.snooze(60, now)
    g2 = Governor(ruleset.global_, BudgetCfg(), NudgeStore(db))
    assert g2.mode == "focus" and g2.snooze_until(now) == now + timedelta(minutes=60)


# ---- hourly cap / dedupe ----------------------------------------------
def test_hourly_cap_sliding_window(engine, ruleset, governor):
    t0 = local(2026, 12, 1, 12)
    spend(governor, engine, ruleset, t0, 1)
    spend(governor, engine, ruleset, t0 + timedelta(minutes=10), 1)
    now = t0 + timedelta(minutes=30)
    assert governor.evaluate(mk(engine, ruleset, "stress_break", now, "new"), now).reason == "hourly_cap"
    now = t0 + timedelta(minutes=61)  # first one slid out
    assert governor.evaluate(mk(engine, ruleset, "stress_break", now, "new"), now).status == "allow"


def test_identical_text_within_6h_suppressed(engine, ruleset, governor):
    t0 = local(2026, 12, 1, 8)
    d = mk(engine, ruleset, "stress_break", t0, "same words")
    governor.record_sent(d, "same words", t0)
    now = t0 + timedelta(hours=2)
    assert governor.evaluate(mk(engine, ruleset, "sleep", now, "same words"), now).reason == "duplicate"
    now = t0 + timedelta(hours=7)
    assert governor.evaluate(mk(engine, ruleset, "stress_break", now, "same words"), now).status == "allow"


# ---- budget ------------------------------------------------------------
def test_priority_reservation(engine, ruleset, governor):
    base = local(2026, 12, 1, 8)  # allowance 4 (daily), reserve 1, spaced to dodge the hourly cap
    results = []
    for i in range(5):
        now = base + timedelta(hours=2 * i)
        low = governor.evaluate(mk(engine, ruleset, "stand_up", now, f"l{i}"), now)
        normal = governor.evaluate(mk(engine, ruleset, "stress_break", now, f"n{i}"), now)
        d = mk(engine, ruleset, "stress_break", now, f"h{i}")
        d.priority = "high"
        high = governor.evaluate(d, now)
        results.append((low.status, normal.status, high.status))
        if high.status == "allow":
            governor.record_sent(d, d.text_fallback, now)
    # remaining 4: all ok. 3 left: low needs >2 ok. 2 left: low blocked, normal ok. 1 left: only high. 0: nothing.
    assert results == [
        ("allow", "allow", "allow"),
        ("allow", "allow", "allow"),
        ("suppressed", "allow", "allow"),
        ("suppressed", "suppressed", "allow"),
        ("suppressed", "suppressed", "suppressed"),
    ]


def test_budget_reason_reported(engine, ruleset, governor):
    base = local(2026, 12, 1, 6)
    for i in range(3):
        spend(governor, engine, ruleset, base + timedelta(hours=2 * i), 1)
    now = base + timedelta(hours=8)
    assert governor.evaluate(mk(engine, ruleset, "stress_break", now, "x"), now).reason == "budget"


def test_low_cutoff_evening(engine, ruleset, governor):
    assert governor.evaluate(mk(engine, ruleset, "stand_up", local(2026, 12, 1, 17, 59)), local(2026, 12, 1, 17, 59)).status == "allow"
    now = local(2026, 12, 1, 18, 1)
    assert governor.evaluate(mk(engine, ruleset, "stand_up", now), now).reason == "budget"
    assert governor.evaluate(mk(engine, ruleset, "stress_break", now), now).status == "allow"


def test_budget_day_runs_from_4am(engine, ruleset, governor):
    spend(governor, engine, ruleset, local(2026, 12, 1, 3, 0), 3)  # counts toward Nov 30's day
    assert governor.budget(local(2026, 12, 1, 3, 30))["sent_today"] == 3
    assert governor.budget(local(2026, 12, 1, 4, 30))["sent_today"] == 0


def test_monthly_budget_limits_allowance_near_month_end(engine, ruleset, store):
    governor = Governor(ruleset.global_, BudgetCfg(monthly_budget=120), store)
    base = local(2026, 12, 2, 10)
    for i in range(117):  # 117 of 120 used
        governor.store.add_sent(base + timedelta(minutes=i), "x", "normal", f"t{i}")
    b = governor.budget(local(2026, 12, 30, 12))  # 2 days left (30, 31): 3 // 2 = 1
    assert (b["month_sent"], b["month_remaining"], b["allowance_today"]) == (117, 3, 1)
    b = governor.budget(local(2026, 12, 31, 12))  # 1 day left: min(4, 3)
    assert b["allowance_today"] == 3


def test_month_rollover_resets_month_count(engine, ruleset, store):
    governor = Governor(ruleset.global_, BudgetCfg(monthly_budget=120), store)
    governor.store.add_sent(local(2026, 12, 31, 12), "x", "normal", "t")
    assert governor.budget(local(2027, 1, 1, 12))["month_sent"] == 0


def test_cooldown_marker_is_suppressed(engine, ruleset, governor):
    d = mk(engine, ruleset, "stress_break", local(2026, 12, 1, 12))
    d.cooldown_blocked = True
    assert governor.evaluate(d, local(2026, 12, 1, 12)).reason == "cooldown"


def test_30_day_soak_never_exceeds_limits(engine, ruleset):
    """Acceptance 2: aggressive candidate stream, every priority, every 10 min for 30 days."""
    store = NudgeStore(":memory:")
    cfg = BudgetCfg(monthly_budget=100)
    gov = Governor(ruleset.global_, cfg, store)
    t = datetime(2026, 12, 1, 6, 0, tzinfo=CHI).astimezone(timezone.utc)
    end = t + timedelta(days=30)
    n = 0
    while t < end:
        for rule, pr in (("stand_up", "low"), ("stress_break", "normal"), ("stress_break", "high")):
            n += 1
            d = mk(engine, ruleset, rule, t, f"msg {n}")
            d.priority = pr
            v = gov.evaluate(d, t)
            if v.status == "allow":
                gov.record_sent(d, d.text_fallback, t)
            elif pr == "high" and v.reason == "budget":
                assert gov.budget(t)["remaining_today"] == 0  # high never blocked while slots remain
        t += timedelta(minutes=10)
    rows = store.sent_since(datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert 0 < len(rows) <= 100
    per_day: dict = {}
    for ts, *_ in rows:
        k = (datetime.fromtimestamp(ts, CHI) - timedelta(hours=4)).date()
        per_day[k] = per_day.get(k, 0) + 1
    assert max(per_day.values()) <= ruleset.global_.daily_budget
    times = sorted(r[0] for r in rows)
    for i, ts in enumerate(times):
        assert sum(1 for x in times if ts - 3600 < x <= ts) <= ruleset.global_.max_per_hour


def test_default_monthly_budget_caps_december_at_3_per_day(ruleset, store):
    # 120 / 31 days = 3 (floor): the monthly budget, not daily_budget, binds in a 31-day month.
    gov = Governor(ruleset.global_, BudgetCfg(), store)
    assert gov.budget(local(2026, 12, 1, 12))["allowance_today"] == 3
