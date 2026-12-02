"""Small helpers: durations, HH:MM windows, ULIDs."""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, time as dtime, timedelta

_DUR = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600}
_B32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def parse_duration(v: object) -> float:
    """'20m' / '90s' / '1h' / 45 -> seconds."""
    if isinstance(v, bool):
        raise ValueError("invalid duration")
    if isinstance(v, (int, float)):
        if v < 0:
            raise ValueError("duration must be >= 0")
        return float(v)
    m = _DUR.match(str(v))
    if not m:
        raise ValueError(f"invalid duration {v!r} (use e.g. 90s, 20m, 1h)")
    return float(m.group(1)) * _UNITS[m.group(2)]


def parse_hhmm(v: object) -> dtime:
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(v).strip())
    if not m:
        raise ValueError(f"invalid time {v!r} (use HH:MM, 24h)")
    return dtime(int(m.group(1)), int(m.group(2)))


def in_window(t: dtime, start: dtime, end: dtime) -> bool:
    """True if local time t is in [start, end); the window may wrap midnight."""
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def next_time_at(local_now: datetime, t: dtime) -> datetime:
    """Next local datetime strictly after local_now whose clock time is t."""
    cand = local_now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
    if cand <= local_now:
        cand = cand.replace(tzinfo=None) + timedelta(days=1)
        cand = cand.replace(tzinfo=local_now.tzinfo)
    return cand



def new_ulid(ms: int | None = None) -> str:
    n = ((ms if ms is not None else int(time.time() * 1000)) << 80) | int.from_bytes(os.urandom(10), "big")
    out = []
    for _ in range(26):
        out.append(_B32[n & 31])
        n >>= 5
    return "".join(reversed(out))


def fmt_num(v: object) -> str:
    if isinstance(v, bool) or v is None:
        return "" if v is None else str(v).lower()
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else f"{v:.1f}"
    return str(v)


