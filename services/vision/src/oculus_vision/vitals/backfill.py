"""Backfill for GET /stress/history from the dashboard memory DB (I-4).

Vision keeps only an in-memory per-minute buffer, which is empty after a restart. When DASHBOARD_URL is set,
minutes the buffer doesn't cover are filled from the dashboard's Contract 5 timeline
(`GET /api/memory/timeline?day=YYYY-MM-DD&res=minute`, columnar `ts` (epoch s) / `stress` / `hr`).
Any failure (dashboard down, slow, bad JSON) just means no backfill: the in-memory points are returned as before.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone

import httpx

from oculus_vision.models import stress_level

log = logging.getLogger("oculus_vision.history")

Fetch = Callable[[date], dict | None]


def http_fetcher(base_url: str, timeout_s: float = 1.0, transport: httpx.BaseTransport | None = None) -> Fetch:
    base = base_url.rstrip("/")

    def fetch(day: date) -> dict | None:
        try:
            with httpx.Client(timeout=timeout_s, transport=transport) as c:
                r = c.get(f"{base}/api/memory/timeline", params={"day": day.isoformat(), "res": "minute"})
                r.raise_for_status()
                j = r.json()
                return j if isinstance(j, dict) else None
        except (httpx.HTTPError, ValueError) as e:
            log.debug("dashboard backfill unavailable: %s", type(e).__name__)
            return None

    return fetch


def _iso(ts: datetime) -> str:
    return ts.isoformat().replace("+00:00", "Z")


def backfill(
    points: list[dict], minutes: int, fetch: Fetch, now: datetime | None = None
) -> list[dict]:
    """Return `points` plus dashboard points for requested minutes missing from `points`, sorted by ts."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=minutes)
    have = {p["ts"] for p in points}
    local_today = now.astimezone().date()
    extra: dict[str, dict] = {}
    for day in (local_today - timedelta(days=1), local_today):  # 4 h max window -> at most 2 dashboard days
        tl = fetch(day)
        if not tl:
            continue
        ts, stress, hr = tl.get("ts") or [], tl.get("stress") or [], tl.get("hr") or []
        for i, t in enumerate(ts):
            s = stress[i] if i < len(stress) else None
            if s is None or not isinstance(t, (int, float)):
                continue
            minute = datetime.fromtimestamp(t, timezone.utc).replace(second=0, microsecond=0)
            if minute + timedelta(minutes=1) <= cutoff or minute > now:
                continue
            key = _iso(minute)
            if key in have:
                continue  # live in-memory data wins
            score = round(float(s))
            h = hr[i] if i < len(hr) else None
            extra[key] = {"ts": key, "score": score, "level": stress_level(score),
                          "heart_rate": round(float(h), 1) if h is not None else None}
    return sorted([*points, *extra.values()], key=lambda p: p["ts"])
