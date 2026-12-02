"""Client for the vision service (docs/specs/00-overview.md, Contract 1)."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx

MOCK_STATE = {
    "present": True,
    "faces": 1,
    "tracking": {"locked": True, "servo_angle": 92.0},
    "mode": "normal",
    "expression": {"dominant": "frown", "scores": {"neutral": 0.4, "frown": 0.35, "tired": 0.2}},
    "vitals": {"heart_rate_bpm": 84.0, "hr_confidence": 0.7, "blink_rate_per_min": 11.0, "perclos": 0.08},
    "stress": {"score": 62, "level": "elevated", "calibrated": True, "drivers": ["brow furrow", "elevated heart rate"], "minutes_elevated": 18},
    "session": {"present_minutes": 74, "minutes_since_break": 74},
}


class VisionClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str, mock: bool = False):
        self.http, self.base, self.mock = http, base_url.rstrip("/"), mock

    async def state(self) -> dict | None:
        if self.mock:
            return {"ts": datetime.now(timezone.utc).isoformat(), **MOCK_STATE}
        try:
            r = await self.http.get(f"{self.base}/state", timeout=0.8)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError):
            return None

    async def snapshot(self) -> bytes | None:
        if self.mock:
            return None
        try:
            r = await self.http.get(f"{self.base}/snapshot.jpg", timeout=1.5)
            r.raise_for_status()
            return r.content
        except httpx.HTTPError:
            return None
