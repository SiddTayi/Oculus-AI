"""Consume vision /events (SSE), fall back to polling /state, and feed the minute aggregator."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable

import httpx

from .memory.aggregator import MinuteAggregator

log = logging.getLogger("oculus_dashboard.ingest")
EVENT_TYPES = {"presence", "stress_level", "person_entered", "mode"}


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, str]]:
    event, data = "message", []
    async for line in lines:
        if line == "":
            if data:
                yield event, "\n".join(data)
            event, data = "message", []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())


class VisionIngest:
    def __init__(self, http: httpx.AsyncClient, vision_url: str, agg: MinuteAggregator,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.http, self.url, self.agg = http, vision_url.rstrip("/"), agg
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.state: dict[str, Any] | None = None
        self.online = False
        self.offline_since: datetime | None = self.clock()
        self._stop = False

    def _set_online(self, ok: bool) -> None:
        if ok and not self.online:
            log.info("vision connected")
        if not ok and self.online:
            self.offline_since = self.clock()
            log.warning("vision lost")
        self.online = ok

    def handle(self, event: str, payload: dict[str, Any]) -> None:
        if event == "state":
            self.state = payload
            self.agg.feed(payload)
        elif event in EVENT_TYPES:
            self.agg.record_event(self.clock(), event, payload)

    async def consume_sse(self) -> None:
        """One SSE connection; returns when it ends, raises httpx errors on failure."""
        async with self.http.stream("GET", self.url + "/events", headers={"Accept": "text/event-stream"},
                                    timeout=httpx.Timeout(5.0, read=15.0)) as r:
            r.raise_for_status()
            self._set_online(True)
            async for event, data in parse_sse(r.aiter_lines()):
                try:
                    self.handle(event, json.loads(data))
                except ValueError:
                    log.debug("bad SSE payload for %s", event)
        self._set_online(False)

    async def poll_once(self) -> bool:
        try:
            r = await self.http.get(self.url + "/state", timeout=2.0)
            r.raise_for_status()
            self.handle("state", r.json())
        except (httpx.HTTPError, ValueError):
            self._set_online(False)
            return False
        self._set_online(True)
        return True

    async def run(self, sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        backoff = 1.0
        while not self._stop:
            try:
                await self.consume_sse()
                backoff = 1.0
            except (httpx.HTTPError, OSError) as e:
                self._set_online(False)
                log.debug("vision SSE failed: %s", e)
                # polling fallback while we wait to reconnect
                for _ in range(int(backoff)):
                    await self.poll_once()
                    await sleep(1)
                backoff = min(backoff * 2, 15.0)
                continue
            await sleep(1)

    def stop(self) -> None:
        self._stop = True
