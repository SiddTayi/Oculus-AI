from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from oculus_dashboard.memory import Memory, MemoryDB
from oculus_dashboard.memory.timeutil import iso

TZ = ZoneInfo("America/Chicago")
# 2026-12-01 is CST (UTC-6); the local day starts 04:00 = 10:00Z.
DAY_START_UTC = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t

    def advance(self, **kw: float) -> None:
        self.t += timedelta(**kw)


@pytest.fixture
def db() -> MemoryDB:
    d = MemoryDB(":memory:")
    yield d
    d.close()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc))  # 19:00 local on Dec 1


@pytest.fixture
def mem(db: MemoryDB, clock: FakeClock) -> Memory:
    return Memory(db, TZ, clock=clock)


def seed_minute(db: MemoryDB, t: datetime, stress: float | None = 20, present: bool = True, level: str | None = None,
                hr: float | None = 70, drivers: str | None = None, msb: float | None = None) -> None:
    lvl = level or (None if stress is None else "low" if stress < 35 else "moderate" if stress < 60 else "elevated" if stress < 80 else "high")
    db.execute(
        "INSERT OR REPLACE INTO minute_agg (minute_ts, samples, present_s, faces_max, stress_avg, stress_max, stress_level_mode,"
        " hr_avg, hr_n, blink_avg, perclos_avg, expr_dominant_mode, expr_scores_avg, drivers_mode, minutes_since_break)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iso(t), 60, 60 if present else 0, 1 if present else 0, stress, stress, lvl, hr, 60 if hr else 0,
         12.0, 0.05, "neutral", '{"neutral": 0.6}', drivers, msb))


def seed_run(db: MemoryDB, start: datetime, minutes: int, **kw) -> None:
    for i in range(minutes):
        seed_minute(db, start + timedelta(minutes=i), **kw)
