"""In-memory per-minute stress history (GET /stress/history). Kept for 4 h; lost on restart."""
from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from oculus_vision.models import stress_level

KEEP_MINUTES = 240


class StressHistory:
    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), keep: int = KEEP_MINUTES):
        self._now = now
        self._keep = keep
        self._lock = threading.Lock()
        # minute start -> [n_score, sum_score, n_hr, sum_hr]
        self._buckets: OrderedDict[datetime, list[float]] = OrderedDict()

    def add(self, score: float | None, heart_rate: float | None) -> None:
        if score is None:
            return
        minute = self._now().replace(second=0, microsecond=0)
        with self._lock:
            b = self._buckets.setdefault(minute, [0, 0.0, 0, 0.0])
            b[0] += 1
            b[1] += score
            if heart_rate is not None:
                b[2] += 1
                b[3] += heart_rate
            while len(self._buckets) > self._keep:
                self._buckets.popitem(last=False)

    def points(self, minutes: int = 60) -> list[dict]:
        cutoff = self._now() - timedelta(minutes=max(minutes, 0))
        with self._lock:
            items = [(m, list(b)) for m, b in self._buckets.items() if m + timedelta(minutes=1) > cutoff]
        out = []
        for m, (n, s, nh, sh) in items:
            score = round(s / n)
            out.append(
                {
                    "ts": m.isoformat().replace("+00:00", "Z"),
                    "score": score,
                    "level": stress_level(score),
                    "heart_rate": round(sh / nh, 1) if nh else None,
                }
            )
        return out
