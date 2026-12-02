"""Make the Echo speak on its own (Contract 3) via Voice Monkey, with rate limiting + quiet hours."""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime
from typing import Callable

import httpx

VOICEMONKEY_URL = "https://api-v3.voicemonkey.io/announce"


def in_quiet_hours(spec: str, hour: int) -> bool:
    if not spec:
        return False
    start, end = (int(x) for x in spec.split("-"))
    return start <= hour < end if start < end else hour >= start or hour < end


class Announcer:
    def __init__(
        self,
        http: httpx.AsyncClient,
        token: str,
        device: str,
        max_per_hour: int = 6,
        quiet_hours: str = "",
        clock: Callable[[], float] = time.time,
    ):
        self.http, self.token, self.device = http, token, device
        self.max_per_hour, self.quiet_hours, self.clock = max_per_hour, quiet_hours, clock
        self._sent: deque[float] = deque()
        self._dedupe: dict[str, float] = {}
        self.dedupe_window_s = 600

    @property
    def configured(self) -> bool:
        return bool(self.token and self.device)

    def sent_last_hour(self) -> int:
        now = self.clock()
        return sum(1 for t in self._sent if now - t <= 3600)

    def allowed(self, priority: str, dedupe_key: str | None = None) -> tuple[bool, str]:
        if not self.configured:
            return False, "not configured"
        now = self.clock()
        if dedupe_key and now - self._dedupe.get(dedupe_key, -1e18) < self.dedupe_window_s:
            return False, "duplicate"
        if priority != "high" and in_quiet_hours(self.quiet_hours, datetime.fromtimestamp(now).hour):
            return False, "quiet hours"
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        if priority != "high" and len(self._sent) >= self.max_per_hour:
            return False, "rate limited"
        return True, "ok"

    async def announce(
        self, text: str, priority: str = "normal", source: str = "unknown", dedupe_key: str | None = None
    ) -> tuple[bool, str]:
        ok, why = self.allowed(priority, dedupe_key)
        if not ok:
            return False, why
        try:
            r = await self.http.post(
                VOICEMONKEY_URL,
                json={"token": self.token, "device": self.device, "speech": text},
                timeout=5,
            )
        except httpx.HTTPError as e:
            return False, f"upstream error: {e}"
        if r.status_code >= 300:
            return False, f"upstream error: voice monkey {r.status_code}: {r.text[:200]}"
        self._sent.append(self.clock())
        if dedupe_key:
            self._dedupe[dedupe_key] = self.clock()
        return True, "sent"
