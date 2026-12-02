"""UTC ISO helpers and local-"day" windows (a day starts at MEMORY_DAY_START local time)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def floor_minute(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(second=0, microsecond=0)


def parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def local_day(now: datetime, tz: ZoneInfo, day_start: time) -> date:
    """The 'day' a moment belongs to: before day_start it still belongs to yesterday."""
    loc = now.astimezone(tz)
    return loc.date() if loc.time() >= day_start else loc.date() - timedelta(days=1)


def day_bounds(day: date, tz: ZoneInfo, day_start: time) -> tuple[datetime, datetime]:
    """[start, end) of a local day in UTC. Handles 23h/25h DST days."""
    start = datetime.combine(day, day_start, tzinfo=tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), day_start, tzinfo=tz).astimezone(UTC)
    return start, end


def fmt_clock(dt: datetime, tz: ZoneInfo) -> str:
    """'3:05 PM' (no platform-specific strftime flags)."""
    loc = dt.astimezone(tz)
    h = loc.hour % 12 or 12
    return f"{h}:{loc.minute:02d} {'AM' if loc.hour < 12 else 'PM'}"
