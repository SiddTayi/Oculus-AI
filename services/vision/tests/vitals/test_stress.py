import numpy as np

from oculus_vision.vitals.stress import StressFeatures, StressModel

RNG = np.random.default_rng(0)


def neutral(rng):
    return StressFeatures(
        brow_furrow=0.10 + 0.01 * rng.standard_normal(),
        heart_rate=70 + rng.standard_normal(),
        blink_rate=16 + rng.standard_normal(),
        lip_press=0.10 + 0.01 * rng.standard_normal(),
        head_motion=2.5 + 0.2 * rng.standard_normal(),
        frown=0.04 + 0.005 * rng.standard_normal(),
        hr_confidence=0.8,
    )


def stressed():
    return StressFeatures(brow_furrow=0.55, heart_rate=95, blink_rate=30, lip_press=0.5, head_motion=8, frown=0.4,
                          hr_confidence=0.8)


def calibrate(m, rng, minutes=10, hz=2.0):
    t, out = 0.0, None
    while t <= minutes * 60 + 1:
        out = m.update(t, neutral(rng))
        t += 1 / hz
    return t, out


def test_neutral_low_and_uncalibrated_flag():
    m, rng = StressModel(baseline_minutes=10), np.random.default_rng(1)
    s = m.update(0.0, neutral(rng))
    assert s.level == "low" and s.score < 35 and s.calibrated is False
    for i in range(1, 120):
        s = m.update(i * 0.5, neutral(rng))
    assert s.calibrated is False and s.level == "low"


def test_calibrates_after_baseline_minutes():
    m, rng = StressModel(baseline_minutes=10), np.random.default_rng(1)
    t, s = calibrate(m, rng)
    assert s.calibrated is True and s.level == "low" and s.drivers == []


def test_elevated_features_raise_score_and_name_drivers():
    m, rng = StressModel(baseline_minutes=10), np.random.default_rng(2)
    t, base = calibrate(m, rng)
    for i in range(600):  # 5 minutes at 2 Hz
        t += 0.5
        s = m.update(t, stressed())
    assert s.score - base.score >= 15
    assert s.level in ("elevated", "high")
    assert 1 <= len(s.drivers) <= 2
    assert "brow furrow" in s.drivers


def test_minutes_elevated_accumulates_and_hysteresis():
    m, rng = StressModel(baseline_minutes=1), np.random.default_rng(3)
    t, _ = calibrate(m, rng, minutes=1)
    seen = []
    for i in range(1200):  # 10 min stressed
        t += 0.5
        s = m.update(t, stressed())
        seen.append(s.minutes_elevated)
    assert s.level in ("elevated", "high")
    assert 4 < s.minutes_elevated < 10
    assert all(b >= a for a, b in zip(seen, seen[1:]))
    # brief dip below 50 (<2 min) must not end the run
    mid = s.minutes_elevated
    for i in range(20):  # 10 s of calm only drags the EMA slightly
        t += 0.5
        s = m.update(t, neutral(rng))
    assert s.minutes_elevated >= mid
    # long calm ends it
    for i in range(1200):
        t += 0.5
        s = m.update(t, neutral(rng))
    assert s.minutes_elevated == 0 and s.level == "low"


def test_absence_pauses_short_and_resets_long():
    m, rng = StressModel(baseline_minutes=1), np.random.default_rng(4)
    t, _ = calibrate(m, rng, minutes=1)
    for i in range(600):
        t += 0.5
        s = m.update(t, stressed())
    before = s.minutes_elevated
    assert before > 0
    t += 120  # 2 min absence: paused
    s = m.update(t, stressed())
    assert abs(s.minutes_elevated - before) < 0.1
    t += 600  # 10 min absence: reset
    s = m.update(t, neutral(rng))
    assert s.minutes_elevated == 0


def test_missing_heart_rate_and_low_conf_hr():
    m, rng = StressModel(baseline_minutes=1), np.random.default_rng(5)
    t, _ = calibrate(m, rng, minutes=1)
    f = stressed()
    f.heart_rate = None
    for _ in range(400):
        t += 0.5
        s = m.update(t, f)
    assert s.score is not None and s.level in ("elevated", "high")
    assert "elevated heart rate" not in s.drivers
    f2 = stressed()
    f2.hr_confidence = 0.2  # unreliable HR ignored the same way
    m2 = StressModel(baseline_minutes=1)
    assert m2.update(0.0, f2).score is not None


def test_no_features_gives_empty_stress():
    s = StressModel().update(0.0, StressFeatures())
    assert s.score is None and s.level is None and s.drivers == []
