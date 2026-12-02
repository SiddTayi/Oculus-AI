"""Thin clients for vision / nudge / alexa-bridge. Every call degrades to None / (False, msg); nothing raises."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger("oculus_dashboard.upstream")


@dataclass
class Result:
    ok: bool
    status: int | None = None
    data: Any = None
    error: str | None = None


class Upstreams:
    def __init__(self, http: httpx.AsyncClient, vision: str, nudge: str, bridge: str, timeout: float = 2.0) -> None:
        self.http, self.timeout = http, timeout
        self.urls = {"vision": vision.rstrip("/"), "nudge": nudge.rstrip("/"), "bridge": bridge.rstrip("/")}

    async def call(self, svc: str, method: str, path: str, **kw: Any) -> Result:
        try:
            r = await self.http.request(method, self.urls[svc] + path, timeout=self.timeout, **kw)
        except httpx.HTTPError as e:
            return Result(False, error=f"{svc} offline ({type(e).__name__})")
        data: Any = None
        if r.headers.get("content-type", "").startswith("application/json") and r.content:
            try:
                data = r.json()
            except ValueError:
                pass
        if r.status_code >= 400:
            reason = data.get("reason") if isinstance(data, dict) else None
            return Result(False, r.status_code, data, f"{svc} said {r.status_code}" + (f" ({reason})" if reason else ""))
        return Result(True, r.status_code, data)

    async def health(self) -> dict[str, Result]:
        names = ("vision", "nudge", "bridge")
        res = await asyncio.gather(*(self.call(n, "GET", "/health") for n in names))
        return dict(zip(names, res))

    async def snapshot(self) -> bytes | None:
        try:
            r = await self.http.get(self.urls["vision"] + "/snapshot.jpg", timeout=self.timeout)
        except httpx.HTTPError:
            return None
        return r.content if r.status_code == 200 else None
