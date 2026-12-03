"""Stress composite ("tension signals") from facial features, heart rate and blink rate.

NOT MEDICAL: an estimate from a consumer webcam, never a diagnosis.

Per-feature z-score vs a per-user baseline (median/MAD over the first `baseline_minutes` of present time; population
priors before that) -> one-sided f = clip(z/3, 0, 1) -> weighted mean over available features (missing ones are
renormalised) -> sigmoid to 0-100 -> EMA -> level (models.stress_level).
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, fields

import numpy as np

from oculus_vision.models import Stress, stress_level

HR_MIN_CONF = 0.5


@dataclass
class StressFeatures:
    """All fields optional; None = not available right now."""

    brow_furrow: float | None = None  # avg(browDown) (+0.5*browInnerUp if the caller wants)
    heart_rate: float | None = None  # bpm
    blink_rate: float | None = None  # per minute
    lip_press: float | None = None  # avg(mouthPress) + 0.5*avg(mouthRollLower)
    head_motion: float | None = None  # std of yaw/pitch in degrees
    frown: float | None = None  # avg(mouthFrownL/R) or expression frown score
    hr_confidence: float | None = None  # if given and < 0.5, heart_rate is ignored


# key: (weight, driver label, prior mean, prior std, absolute std floor)
FEATURES: dict[str, tuple[float, str, float, float, float]] = {
    "brow_furrow": (0.30, "brow furrow", 0.10, 0.10, 0.02),
    "heart_rate": (0.25, "elevated heart rate", 72.0, 10.0, 3.0),
    "lip_press": (0.15, "lip tension", 0.10, 0.10, 0.02),
    "blink_rate": (0.10, "rapid blinking", 17.0, 6.0, 2.0),
    "head_motion": (0.10, "restlessness", 3.0, 2.0, 0.5),
    "frown": (0.10, "frowning", 0.05, 0.05, 0.01),
}
assert set(FEATURES) <= {f.name for f in fields(StressFeatures)}

SIGMOID_K = 9.0
SIGMOID_X0 = 0.4
ELEVATED = 60.0
RECOVER = 50.0
RECOVER_S = 120.0
MAX_DT_S = 10.0  # a longer gap between updates is an absence: not counted as present time / elevated time
RESET_GAP_S = 300.0  # absence this long ends an elevated run
MIN_BASELINE_SAMPLES = 20
MAX_BASELINE_SAMPLES = 6000


class StressModel:
    def __init__(self, baseline_minutes: float = 10, ema_s: float = 60.0) -> None:
        self.baseline_s = baseline_minutes * 60.0
        self.ema_s = ema_s
        self._samples: dict[str, deque[float]] = {k: deque(maxlen=MAX_BASELINE_SAMPLES) for k in FEATURES}
        self._baseline: dict[str, tuple[float, float]] = {}
        self._present_s = 0.0
        self._calibrated = self.baseline_s <= 0
        self._last_t: float | None = None
        self._score: float | None = None
        self._run_start_s = 0.0  # accumulated elevated seconds in the current run
        self._in_run = False
        self._below_s = 0.0

    @property
    def calibrated(self) -> bool:
        return self._calibrated

    def reset_baseline(self) -> None:
        """Start a new personal baseline (POST /calibrate) without throwing the model away.

        Clears the baseline samples, the finished baseline and the present-time counter, so the next
        `baseline_minutes` of present time are re-learned (population priors are used meanwhile).
        Keeps the smoothed score and the elevated-run tracking, so /state does not drop to null or jump.
        """
        for q in self._samples.values():
            q.clear()
        self._baseline = {}
        self._present_s = 0.0
        self._calibrated = self.baseline_s <= 0

    def _finalize_baseline(self) -> None:
        for k, (_, _, _, _, floor) in FEATURES.items():
            v = np.asarray(self._samples[k], dtype=float)
            if len(v) < MIN_BASELINE_SAMPLES:
                continue
            med = float(np.median(v))
            sigma = 1.4826 * float(np.median(np.abs(v - med)))
            self._baseline[k] = (med, max(sigma, 0.1 * abs(med), floor))
        self._calibrated = True

    def _norm(self, k: str) -> tuple[float, float]:
        if self._calibrated and k in self._baseline:
            return self._baseline[k]
        _, _, mu, sd, _ = FEATURES[k]
        return mu, sd

    def update(self, t: float, features: StressFeatures) -> Stress:
        dt = 0.0
        gap = 0.0
        if self._last_t is not None:
            gap = t - self._last_t
            if gap < 0:
                gap = 0.0
            dt = gap if gap <= MAX_DT_S else 0.0
        self._last_t = t

        vals: dict[str, float] = {}
        for k in FEATURES:
            x = getattr(features, k)
            if x is None or not math.isfinite(x):
                continue
            if k == "heart_rate" and features.hr_confidence is not None and features.hr_confidence < HR_MIN_CONF:
                continue
            vals[k] = float(x)

        if not self._calibrated:
            for k, x in vals.items():
                self._samples[k].append(x)
            self._present_s += dt
            if self._present_s >= self.baseline_s:
                self._finalize_baseline()

        fs: dict[str, float] = {}
        for k, x in vals.items():
            mu, sd = self._norm(k)
            fs[k] = float(np.clip((x - mu) / sd / 3.0, 0.0, 1.0))
        if not fs:
            return self._output([])

        wsum = sum(FEATURES[k][0] for k in fs)
        raw = sum(FEATURES[k][0] * f for k, f in fs.items()) / wsum
        inst = 100.0 / (1.0 + math.exp(-SIGMOID_K * (raw - SIGMOID_X0)))
        if self._score is None or gap > RESET_GAP_S:
            self._score = inst
        else:
            a = 1.0 - math.exp(-dt / self.ema_s)
            self._score += a * (inst - self._score)

        self._track_elevated(dt, gap)
        ranked = sorted(((FEATURES[k][0] * f, k) for k, f in fs.items() if f >= 0.4), reverse=True)
        return self._output([FEATURES[k][1] for _, k in ranked[:2]])

    def _track_elevated(self, dt: float, gap: float) -> None:
        score = self._score or 0.0
        if gap > RESET_GAP_S:
            self._in_run, self._run_start_s, self._below_s = False, 0.0, 0.0
        if self._in_run:
            self._run_start_s += dt
            self._below_s = self._below_s + dt if score < RECOVER else 0.0
            if self._below_s >= RECOVER_S:
                self._in_run, self._run_start_s, self._below_s = False, 0.0, 0.0
        elif score >= ELEVATED:
            self._in_run, self._run_start_s, self._below_s = True, 0.0, 0.0

    def _output(self, drivers: list[str]) -> Stress:
        if self._score is None:
            return Stress(calibrated=self._calibrated)
        score = float(round(self._score))
        return Stress(
            score=score,
            level=stress_level(score),
            calibrated=self._calibrated,
            drivers=drivers,
            minutes_elevated=round(self._run_start_s / 60.0, 2) if self._in_run else 0,
        )
