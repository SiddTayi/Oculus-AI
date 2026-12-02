"""Blink rate and PERCLOS from eyeBlinkLeft/eyeBlinkRight blendshapes.

NOT MEDICAL: estimates only.

Closure c = mean(left, right). Hysteresis: closed when c > CLOSE_TH, open again when c < OPEN_TH.
A closure of 50-500 ms is a blink; longer closures count toward PERCLOS only.
"""
from __future__ import annotations

from collections import deque

WINDOW_S = 60.0
CLOSE_TH = 0.55
OPEN_TH = 0.35
PERCLOS_TH = 0.8
MIN_BLINK_S = 0.05
MAX_BLINK_S = 0.5
MIN_DATA_S = 30.0
MAX_GAP_S = 0.5  # a longer gap between samples (face lost) is not counted as observed time


class BlinkTracker:
    def __init__(self) -> None:
        self._samples: deque[tuple[float, float, float]] = deque()  # (t, dt_observed, closure)
        self._blinks: deque[float] = deque()  # blink end times
        self._last_t: float | None = None
        self._closed_since: float | None = None

    def push(self, t: float, blink_left: float, blink_right: float) -> None:
        c = 0.5 * (blink_left + blink_right)
        dt = 0.0
        if self._last_t is not None:
            if t <= self._last_t:
                return
            gap = t - self._last_t
            if gap <= MAX_GAP_S:
                dt = gap
            elif self._closed_since is not None:  # data hole mid-closure: abandon it
                self._closed_since = None
        self._last_t = t
        if self._closed_since is None:
            if c > CLOSE_TH:
                self._closed_since = t
        elif c < OPEN_TH:
            if MIN_BLINK_S <= t - self._closed_since <= MAX_BLINK_S:
                self._blinks.append(t)
            self._closed_since = None
        self._samples.append((t, dt, c))
        cutoff = t - WINDOW_S
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        while self._blinks and self._blinks[0] < cutoff:
            self._blinks.popleft()

    def _observed(self) -> float:
        return sum(dt for _, dt, _ in self._samples)

    def blink_rate_per_min(self) -> float | None:
        obs = self._observed()
        if obs < MIN_DATA_S:
            return None
        return len(self._blinks) * 60.0 / obs

    def perclos(self) -> float | None:
        obs = self._observed()
        if obs < MIN_DATA_S:
            return None
        closed = sum(dt for _, dt, c in self._samples if c >= PERCLOS_TH)
        return closed / obs
