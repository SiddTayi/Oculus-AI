"""I-5: /calibrate resets the baseline in place instead of replacing the StressModel."""
from oculus_vision.vitals import StressFeatures, StressModel


def feed(m, t0, n, brow):
    out = None
    for i in range(n):
        out = m.update(t0 + i, StressFeatures(brow_furrow=brow, blink_rate=17.0))
    return out


def test_reset_baseline_keeps_model_and_score():
    m = StressModel(baseline_minutes=1)
    feed(m, 0, 70, 0.10)  # > 60 s present -> calibrated
    assert m.calibrated
    before = feed(m, 70, 5, 0.40)
    assert before.score is not None
    model_id = id(m)
    m.reset_baseline()
    assert id(m) == model_id and not m.calibrated
    assert m._present_s == 0 and m._baseline == {} and all(len(q) == 0 for q in m._samples.values())
    after = m.update(76, StressFeatures(brow_furrow=0.40, blink_rate=17.0))
    assert after.score is not None and not after.calibrated  # score continues, no reset to null
    feed(m, 77, 70, 0.40)  # re-learns: the new baseline is the current level
    assert m.calibrated


def test_zero_baseline_minutes_stays_calibrated_after_reset():
    m = StressModel(baseline_minutes=0)
    m.reset_baseline()
    assert m.calibrated
