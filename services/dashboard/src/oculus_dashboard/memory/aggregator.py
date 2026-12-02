"""Aggregate 1 Hz UserState samples into one row per closed minute. Raw samples are never persisted."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from typing import Any, Callable

from .db import MemoryDB
from .timeutil import floor_minute, iso

HR_MIN_CONFIDENCE = 0.5
GAP_MINUTES = 2


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _mode(xs: list[str]) -> str | None:
    return Counter(xs).most_common(1)[0][0] if xs else None


def _get(d: dict[str, Any], *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


class MinuteAggregator:
    def __init__(self, db: MemoryDB, clock: Callable[[], datetime]) -> None:
        self.db, self.clock = db, clock
        self._minute: datetime | None = None
        self._last_sample: datetime | None = None
        self._reset()

    def _reset(self) -> None:
        self._n = 0
        self._present = 0
        self._faces = 0
        self._stress: list[float] = []
        self._levels: list[str] = []
        self._hr: list[float] = []
        self._blink: list[float] = []
        self._perclos: list[float] = []
        self._expr: list[str] = []
        self._scores: dict[str, list[float]] = {}
        self._drivers: list[str] = []
        self._msb: float | None = None

    def feed(self, state: dict[str, Any]) -> None:
        now = self.clock()
        minute = floor_minute(now)
        if self._minute is not None and minute != self._minute:
            self.flush()
        if self._last_sample is not None:
            gap = (minute - floor_minute(self._last_sample)).total_seconds() / 60
            if gap >= GAP_MINUTES:
                self.record_event(self._last_sample, "gap", {"minutes": int(gap), "until": iso(minute)})
        self._minute, self._last_sample = minute, now
        self._n += 1
        if state.get("present"):
            self._present += 1
        self._faces = max(self._faces, int(state.get("faces") or 0))
        if (s := _get(state, "stress", "score")) is not None:
            self._stress.append(float(s))
        if lv := _get(state, "stress", "level"):
            self._levels.append(lv)
        if (hr := _get(state, "vitals", "heart_rate_bpm")) is not None and (
            (_get(state, "vitals", "hr_confidence") or 0) >= HR_MIN_CONFIDENCE
        ):
            self._hr.append(float(hr))
        if (b := _get(state, "vitals", "blink_rate_per_min")) is not None:
            self._blink.append(float(b))
        if (p := _get(state, "vitals", "perclos")) is not None:
            self._perclos.append(float(p))
        if d := _get(state, "expression", "dominant"):
            self._expr.append(d)
        for k, v in (_get(state, "expression", "scores") or {}).items():
            self._scores.setdefault(k, []).append(float(v))
        self._drivers.extend(_get(state, "stress", "drivers") or [])
        if (m := _get(state, "session", "minutes_since_break")) is not None:
            self._msb = float(m)

    def record_event(self, ts: datetime, type_: str, payload: dict[str, Any]) -> None:
        self.db.execute("INSERT INTO events (ts, type, payload) VALUES (?,?,?)", (iso(ts), type_, json.dumps(payload)))

    def flush(self) -> None:
        """Write the open minute (if it has samples) and reset."""
        if self._minute is not None and self._n:
            scores = {k: round(sum(v) / len(v), 4) for k, v in self._scores.items()}
            self.db.execute(
                """INSERT OR REPLACE INTO minute_agg (minute_ts, samples, present_s, faces_max, stress_avg, stress_max,
                   stress_level_mode, hr_avg, hr_n, blink_avg, perclos_avg, expr_dominant_mode, expr_scores_avg,
                   drivers_mode, minutes_since_break) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    iso(self._minute), self._n, self._present, self._faces,
                    _mean(self._stress), max(self._stress) if self._stress else None, _mode(self._levels),
                    _mean(self._hr), len(self._hr), _mean(self._blink), _mean(self._perclos),
                    _mode(self._expr), json.dumps(scores), _mode(self._drivers), self._msb,
                ),
            )
        self._minute = None
        self._reset()
