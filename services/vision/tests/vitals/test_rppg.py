import time

import numpy as np
import pytest

from oculus_vision.vitals.rppg import RppgEstimator


def synth(hz: float, seed: int = 0, dur: float = 30.0, noise: float = 0.002, fps: float = 30.0):
    """Skin-like RGB trace: pulse (0.3% G, 0.1% R/B), common illumination drift, noise, +-5 ms jitter."""
    rng = np.random.default_rng(seed)
    n = int(dur * fps)
    t = np.sort(np.arange(n) / fps + rng.uniform(-0.005, 0.005, n))
    drift = 1 + 0.02 * np.sin(2 * np.pi * 0.05 * t) + 0.01 * np.sin(2 * np.pi * 0.13 * t)
    amp = np.array([0.001, 0.003, 0.001])
    pulse = np.sin(2 * np.pi * hz * t)[:, None]
    rgb = np.array([150.0, 110.0, 90.0]) * drift[:, None] * (1 + amp * pulse + noise * rng.standard_normal((n, 3)))
    return t, rgb


def run(t, rgb, stable=True) -> RppgEstimator:
    est = RppgEstimator(30)
    for ti, c in zip(t, rgb):
        est.push(float(ti), (c[0], c[1], c[2]), stable)
    return est


@pytest.mark.parametrize("hz,bpm,tol", [(1.2, 72, 3), (0.9, 54, 3), (2.0, 120, 3)])
def test_pulse_frequency(hz, bpm, tol):
    errs = []
    for seed in range(5):
        got, conf = run(*synth(hz, seed)).estimate()
        assert got is not None
        errs.append(abs(got - bpm))
    assert max(errs) <= tol, errs


def test_confidence_at_72():
    for seed in range(5):
        bpm, conf = run(*synth(1.2, seed)).estimate()
        assert abs(bpm - 72) <= 3 and conf >= 0.5


def test_pure_noise_is_none_or_low_conf():
    rng = np.random.default_rng(3)
    t = np.arange(0, 30, 1 / 30)
    rgb = 120 * (1 + 0.01 * rng.standard_normal((len(t), 3)))
    bpm, conf = run(t, rgb).estimate()
    assert bpm is None or conf < 0.3


def test_under_ten_seconds_is_none():
    t, rgb = synth(1.2, dur=9.5)
    assert run(t, rgb).estimate() == (None, 0.0)


def test_unstable_sample_resets():
    t, rgb = synth(1.2, dur=25)
    est = run(t, rgb)
    assert est.estimate()[0] is not None
    est.push(float(t[-1]) + 0.033, (150.0, 110.0, 90.0), False)
    assert est.estimate() == (None, 0.0)
    # needs a fresh 10 s of clean data afterwards
    t2, rgb2 = synth(1.2, seed=9, dur=12)
    t2 = t2 + t[-1] + 1
    for i, (ti, c) in enumerate(zip(t2, rgb2)):
        est.push(float(ti), tuple(c), True)
        if ti - t2[0] < 9.5:
            assert est.estimate()[0] is None
    assert est.estimate()[0] is not None


def test_time_gap_resets():
    est = run(*synth(1.2, dur=20))
    last = est._t[-1]
    est.push(last + 3.0, (150.0, 110.0, 90.0), True)
    assert est.estimate() == (None, 0.0)


def test_benchmark_cheap_enough_for_30fps():
    t, rgb = synth(1.2, dur=30)
    est = RppgEstimator(30)
    t0 = time.perf_counter()
    for ti, c in zip(t, rgb):
        est.push(float(ti), (c[0], c[1], c[2]), True)
    push_ms = (time.perf_counter() - t0) / len(t) * 1e3
    est._cache_key = None
    t0 = time.perf_counter()
    est.estimate()
    est_ms = (time.perf_counter() - t0) * 1e3
    print(f"push {push_ms:.4f} ms, estimate {est_ms:.2f} ms")
    assert push_ms < 0.1  # 33 ms frame budget
    assert est_ms < 25  # called at ~1 Hz, spec budget 5 ms; generous for CI
