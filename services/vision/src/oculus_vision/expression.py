"""Blendshapes -> expression scores over {neutral, happy, frown, surprised, tired}.

b[x] = MediaPipe blendshape (0..1); avg(x) = mean of Left/Right; d(x) = max(0, b[x] - rest[x]).

    happy     = 1.4*avg(d(mouthSmile)) + 0.3*avg(d(cheekSquint))
    frown     = 1.2*(0.6*avg(d(browDown)) + 0.25*avg(d(mouthFrown)) + 0.15*avg(d(mouthPress)))
    surprised = 0.35*d(browInnerUp) + 0.25*avg(d(browOuterUp)) + 0.25*avg(d(eyeWide)) + 0.15*d(jawOpen)
    tired     = 0.5*avg(d(eyeSquint)) + 0.3*avg(d(eyeBlink)) + 0.2*yawn,  yawn = clip((jawOpen-0.6)/0.4)
                (v1 has no PERCLOS; eyeBlink averaged over the EMA window stands in for droopy lids)
    neutral   = max(0, 1 - max(happy, frown, surprised, tired))      (each raw value clipped to 0..1)
    scores    = raw / sum(raw), then rounded to 2 dp with the rounding error put on the largest score.

ExpressionTracker adds EMA smoothing (tau 0.5 s) and hysteresis on `dominant`: a new label must
lead the current one by >= 0.05 for >= 0.7 s. Per-user resting baseline: pass `rest` to
`expression_scores` (empty = all zeros); no automatic baseline in v1.
"""
from __future__ import annotations

import math
from collections.abc import Mapping

from .models import ExpressionState

LABELS = ("neutral", "happy", "frown", "surprised", "tired")
TAU_S = 0.5
HYST_MARGIN = 0.05
HYST_S = 0.7


def _clip(x: float) -> float:
    return min(1.0, max(0.0, x))


def expression_raw(b: Mapping[str, float], rest: Mapping[str, float] | None = None) -> dict[str, float]:
    rest = rest or {}

    def d(k: str) -> float:
        return max(0.0, b.get(k, 0.0) - rest.get(k, 0.0))

    def avg(k: str) -> float:
        return (d(k + "Left") + d(k + "Right")) / 2

    yawn = _clip((b.get("jawOpen", 0.0) - 0.6) / 0.4)
    raw = {
        "happy": 1.4 * avg("mouthSmile") + 0.3 * avg("cheekSquint"),
        "frown": 1.2 * (0.6 * avg("browDown") + 0.25 * avg("mouthFrown") + 0.15 * avg("mouthPress")),
        "surprised": 0.35 * d("browInnerUp") + 0.25 * avg("browOuterUp") + 0.25 * avg("eyeWide") + 0.15 * d("jawOpen"),
        "tired": 0.5 * avg("eyeSquint") + 0.3 * avg("eyeBlink") + 0.2 * yawn,
    }
    raw = {k: _clip(v) for k, v in raw.items()}
    raw["neutral"] = max(0.0, 1.0 - max(raw.values()))
    return {k: raw[k] for k in LABELS}


def normalize(raw: Mapping[str, float]) -> dict[str, float]:
    total = sum(raw.values()) or 1.0
    return {k: raw[k] / total for k in LABELS}


def round_scores(scores: Mapping[str, float]) -> dict[str, float]:
    out = {k: round(scores[k], 2) for k in LABELS}
    top = max(out, key=lambda k: out[k])
    out[top] = round(out[top] + (1.0 - sum(out.values())), 2)
    return out


def expression_scores(b: Mapping[str, float], rest: Mapping[str, float] | None = None) -> dict[str, float]:
    """Pure mapping, unsmoothed, normalised to sum 1 (2 dp)."""
    return round_scores(normalize(expression_raw(b, rest)))


class ExpressionTracker:
    def __init__(self) -> None:
        self._ema: dict[str, float] | None = None
        self._t: float | None = None
        self._dominant: str | None = None
        self._cand: str | None = None
        self._cand_since = 0.0

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]

    def update(self, t: float, b: Mapping[str, float], rest: Mapping[str, float] | None = None) -> ExpressionState:
        raw = normalize(expression_raw(b, rest))
        if self._ema is None or self._t is None:
            self._ema = dict(raw)
        else:
            a = 1 - math.exp(-max(0.0, t - self._t) / TAU_S)
            self._ema = {k: self._ema[k] + a * (raw[k] - self._ema[k]) for k in LABELS}
        self._t = t
        s = normalize(self._ema)
        best = max(LABELS, key=lambda k: s[k])
        if self._dominant is None:
            self._dominant = best
        elif best != self._dominant and s[best] - s[self._dominant] >= HYST_MARGIN:
            if self._cand != best:
                self._cand, self._cand_since = best, t
            if t - self._cand_since >= HYST_S:
                self._dominant, self._cand = best, None
        else:
            self._cand = None
        return ExpressionState(dominant=self._dominant, scores=round_scores(s))  # type: ignore[arg-type]
