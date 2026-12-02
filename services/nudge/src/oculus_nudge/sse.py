"""SSE parsing and a reconnecting consumer for vision GET /events (Contract 2)."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

log = logging.getLogger("oculus_nudge.sse")
Handler = Callable[[str, dict[str, Any]], Awaitable[None]]


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Yield (event, json_data) from SSE lines. Comments, unknown fields and bad JSON are skipped."""
    event, data = "message", []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                try:
                    payload = json.loads("\n".join(data))
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    yield event, payload
            event, data = "message", []
        elif line.startswith(":"):
            continue
        else:
            name, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if name == "event":
                event = value
            elif name == "data":
                data.append(value)


class EventSource:
    """Consumes vision /events forever. Never raises; tracks connection health."""

    def __init__(self, http: httpx.AsyncClient, url: str, handler: Handler, backoff_min: float = 1.0, backoff_max: float = 30.0):
        self.http, self.url, self.handler = http, url.rstrip("/") + "/events", handler
        self.backoff_min, self.backoff_max = backoff_min, backoff_max
        self.connected = False
        self.last_error: str | None = None
        self._delay = backoff_min

    async def run_once(self) -> None:
        async with self.http.stream("GET", self.url, headers={"Accept": "text/event-stream"}, timeout=httpx.Timeout(10, read=45)) as r:
            if r.status_code != 200:
                raise httpx.HTTPError(f"vision /events returned {r.status_code}")
            self.connected, self.last_error, self._delay = True, None, self.backoff_min
            async for event, data in parse_sse(r.aiter_lines()):
                try:
                    await self.handler(event, data)
                except Exception:  # a bad event must never kill the stream
                    log.exception("handler failed for %s", event)

    async def run(self, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        while True:
            try:
                await self.run_once()
                wait = self.backoff_min  # stream ended cleanly: reconnect quickly
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = str(e) or type(e).__name__
                wait = self._delay
                self._delay = min(self._delay * 2, self.backoff_max)
                log.warning("vision unavailable (%s); retrying in %.0fs", self.last_error, wait)
            finally:
                self.connected = False
            await sleep(wait)
