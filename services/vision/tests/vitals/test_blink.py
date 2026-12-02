import numpy as np

from oculus_vision.vitals.blink import BlinkTracker


def series(dur, fps=30, blink_times=(), blink_len=0.15, closed=(), seed=0):
    """Yield (t, left, right); blinks at blink_times, held-closed intervals in `closed` [(start, end)]."""
    rng = np.random.default_rng(seed)
    for i in range(int(dur * fps)):
        t = i / fps
        v = 0.05 + 0.02 * rng.random()
        for b in blink_times:
            if b <= t < b + blink_len:
                v = 0.95
        for a, e in closed:
            if a <= t < e:
                v = 0.9
        yield t, v, v


def feed(tr, it):
    for t, l, r in it:
        tr.push(t, l, r)


def test_none_until_enough_data():
    tr = BlinkTracker()
    feed(tr, series(20, blink_times=[5]))
    assert tr.blink_rate_per_min() is None and tr.perclos() is None


def test_known_blink_count():
    tr = BlinkTracker()
    feed(tr, series(60, blink_times=[2 + 4 * k for k in range(15)]))  # 15 blinks in a minute
    assert abs(tr.blink_rate_per_min() - 15) <= 1
    assert tr.perclos() < 0.05 + 15 * 0.15 / 60 + 0.01


def test_rolling_window_forgets():
    tr = BlinkTracker()
    feed(tr, series(120, blink_times=[1 + 3 * k for k in range(20)]))  # blinks only in first minute
    assert tr.blink_rate_per_min() == 0


def test_long_closure_not_a_blink_but_counts_for_perclos():
    tr = BlinkTracker()
    feed(tr, series(60, closed=[(10, 12), (30, 31)]))  # 3 s closed of 60
    assert tr.blink_rate_per_min() == 0
    assert abs(tr.perclos() - 3 / 60) < 0.01


def test_perclos_known_fraction():
    tr = BlinkTracker()
    # 10 s closed out of every 60 s -> 1/6
    feed(tr, series(60, closed=[(5, 10), (35, 40)]))
    assert abs(tr.perclos() - 10 / 60) < 0.01


def test_flicker_below_hysteresis_and_too_short_ignored():
    tr = BlinkTracker()
    # one-frame blip (33 ms < 50 ms) and a 0.45 plateau that never crosses close threshold
    it = []
    for t, l, r in series(40):
        v = 0.45 if 5 <= t < 6 else l
        v = 0.95 if abs(t - 10) < 1e-6 else v
        it.append((t, v, v))
    feed(tr, it)
    assert tr.blink_rate_per_min() == 0


def test_hysteresis_no_double_count():
    tr = BlinkTracker()
    t = 0.0
    for k in range(40):
        for v in (0.9, 0.9, 0.9, 0.5, 0.6, 0.5, 0.2, 0.1):  # wobbling between 0.35 and 0.55 inside one blink
            tr.push(t, v, v)
            t += 1 / 30
        for _ in range(50):
            tr.push(t, 0.05, 0.05)
            t += 1 / 30
    # 40 blinks, each 6 frames closed (~0.2 s)
    assert tr.blink_rate_per_min() is not None
    n = tr.blink_rate_per_min() * 60 / 60
    assert abs(n - (60 / (58 / 30 * 1)) ) < 3  # ~ 1 blink per 1.93 s
