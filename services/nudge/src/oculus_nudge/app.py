"""FastAPI app (Contract 6) + entry point."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .clock import Clock, SystemClock
from .config import Settings, get_settings
from .dispatcher import Dispatcher
from .engine import RuleEngine
from .governor import BudgetCfg, Governor
from .phraser import Phraser
from .rules import RulesError, load_rules
from .service import NudgeService
from .sse import EventSource
from .store import NudgeStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("oculus_nudge")


class ModeIn(BaseModel):
    mode: Literal["normal", "focus", "off"]


class SnoozeIn(BaseModel):
    minutes: int = Field(ge=1, le=480)


class AckIn(BaseModel):
    nudge_id: str | None = None
    response: Literal["accepted", "dismissed", "snoozed", "helpful", "not_helpful"]


async def sse_stream(svc: NudgeService, keepalive_s: float = 15.0) -> AsyncIterator[str]:
    with svc.hub.subscribe() as q:
        yield ": connected\n\n"
        while True:
            try:
                item = await asyncio.wait_for(q.get(), keepalive_s)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield f"event: nudge\ndata: {json.dumps(item)}\n\n"


def build_service(s: Settings, http: httpx.AsyncClient, clock: Clock) -> NudgeService:
    ruleset = load_rules(s.nudge_rules_path)
    store = NudgeStore(s.nudge_state_db)
    engine = RuleEngine(ruleset, tz=s.tz_name, gap_tolerance_s=s.nudge_gap_tolerance)
    gov = Governor(
        ruleset.global_, BudgetCfg(s.nudge_monthly_budget, s.nudge_day_start, s.nudge_low_cutoff), store, tz=s.tz_name
    )
    return NudgeService(
        ruleset, engine, gov, Dispatcher(http, s.alexa_bridge_url, dry_run=s.nudge_dry_run),
        Phraser(http, s.alexa_bridge_url, s.nudge_llm_phrasing, s.nudge_llm_timeout_s), store, clock, http, s.dashboard_url,
    )


def create_app(
    settings: Settings | None = None, *, http: httpx.AsyncClient | None = None,
    clock: Clock | None = None, start_background: bool = True,
) -> FastAPI:
    s = settings or get_settings()
    client = http or httpx.AsyncClient()
    svc = build_service(s, client, clock or SystemClock())
    source = EventSource(client, s.vision_url, svc.handle_event)

    async def quota_loop() -> None:
        while True:
            await svc.dispatcher.refresh_quota()
            await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = [asyncio.create_task(source.run()), asyncio.create_task(quota_loop())] if start_background else []
        if s.nudge_dry_run:
            log.warning("NUDGE_DRY_RUN=1: announcements are logged, never sent")
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if http is None:
            await client.aclose()

    app = FastAPI(title="Oculus nudge", lifespan=lifespan)
    app.state.svc, app.state.source = svc, source

    @app.get("/health")
    async def health():
        return {
            "ok": True,
            "vision_connected": source.connected,
            "vision_error": source.last_error,
            "bridge_ok": svc.dispatcher.bridge_ok,
            "rules_loaded": True,
            "rules_count": len(svc.ruleset.enabled_rules()),
            "dry_run": s.nudge_dry_run,
        }

    @app.get("/status")
    async def status():
        return svc.status()

    @app.post("/mode", status_code=204)
    async def set_mode(body: ModeIn):
        await svc.set_mode(body.mode)
        return Response(status_code=204)

    @app.post("/snooze")
    async def snooze(body: SnoozeIn):
        return {"snooze_until": svc.governor.snooze(body.minutes, svc.clock.now()).isoformat()}

    @app.delete("/snooze")
    async def clear_snooze():
        svc.governor.clear_snooze()
        return {"snooze_until": None}

    @app.post("/ack", status_code=204)
    async def ack(body: AckIn):
        if svc.ack(body.nudge_id, body.response) is None:
            raise HTTPException(404, "no matching nudge")
        return Response(status_code=204)

    @app.get("/rules")
    async def rules():
        return svc.ruleset.model_dump(mode="json", by_alias=True)

    @app.post("/rules/reload")
    async def reload_rules():
        try:
            svc.reload(load_rules(s.nudge_rules_path))
        except RulesError as e:
            return JSONResponse({"ok": False, "errors": e.errors}, status_code=422)
        return {"ok": True, "rules_count": len(svc.ruleset.enabled_rules())}

    @app.post("/rules/{rule_id}/test")
    async def test_rule(rule_id: str, dry_run: bool = True):
        res = await svc.test_rule(rule_id, dry_run)
        if res is None:
            raise HTTPException(404, f"unknown rule {rule_id!r}")
        return res

    @app.get("/events")
    async def events():
        return StreamingResponse(sse_stream(svc), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    return app


def main() -> None:
    import uvicorn

    s = get_settings()
    try:
        load_rules(s.nudge_rules_path)
    except RulesError as e:
        print(f"Invalid rules file {s.nudge_rules_path}:", *e.errors, sep="\n  ", file=sys.stderr)
        raise SystemExit(2)
    uvicorn.run("oculus_nudge.app:create_app", factory=True, host=s.nudge_host, port=s.nudge_port)
