"""Delivery via alexa-bridge POST /announce (Contract 3 + accepted changes)."""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Literal

import httpx

log = logging.getLogger("oculus_nudge.dispatcher")


@dataclass
class DeliveryResult:
    outcome: Literal["sent", "blocked", "down", "dry_run"]
    reason: str | None = None


class Dispatcher:
    def __init__(self, http: httpx.AsyncClient, bridge_url: str, dry_run: bool = False, timeout_s: float = 5.0):
        self.http, self.base, self.dry_run, self.timeout_s = http, bridge_url.rstrip("/"), dry_run, timeout_s
        self.bridge_ok: bool | None = None
        self.quota: dict | None = None

    async def send(self, rule_id: str, text: str, priority: str) -> DeliveryResult:
        if self.dry_run:
            log.info("DRY RUN announce [%s/%s]: %s", rule_id, priority, text)
            return DeliveryResult("dry_run")
        key = f"nudge:{rule_id}:{hashlib.sha1(text.encode()).hexdigest()[:10]}"
        body = {"text": text, "priority": priority, "source": "nudge", "dedupe_key": key}
        try:
            r = await self.http.post(f"{self.base}/announce", json=body, timeout=self.timeout_s)
        except httpx.HTTPError as e:
            self.bridge_ok = False
            return DeliveryResult("down", f"{type(e).__name__}: {e}"[:200])
        self.bridge_ok = True
        if r.status_code == 202:
            return DeliveryResult("sent")
        reason = _reason(r)
        if r.status_code == 429:
            return DeliveryResult("blocked", reason)
        self.bridge_ok = False if r.status_code == 503 else self.bridge_ok
        return DeliveryResult("down", f"{r.status_code}: {reason}")

    async def refresh_quota(self) -> None:
        try:
            r = await self.http.get(f"{self.base}/quota", timeout=3)
            r.raise_for_status()
            self.quota, self.bridge_ok = r.json(), True
        except (httpx.HTTPError, ValueError):
            self.bridge_ok = False


def _reason(r: httpx.Response) -> str:
    try:
        return str(r.json().get("reason", "")) or "unknown"
    except ValueError:
        return "unknown"
