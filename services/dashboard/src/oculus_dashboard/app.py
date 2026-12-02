"""FastAPI dashboard: Jinja/HTMX pages, upstream proxy controls, memory API, ingest + retention tasks."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from .config import Settings, get_settings
from .ingest import VisionIngest
from .memory import Memory, MemoryDB, MinuteAggregator
from .memory.retention import run_retention
from .memory.timeutil import parse_iso
from .security import AccessMiddleware, same_origin
from .upstream import Upstreams

log = logging.getLogger("oculus_dashboard")
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))


def _local_time(ts: str | None, tz) -> str:
    if not ts:
        return ""
    try:
        return parse_iso(ts).astimezone(tz).strftime("%b %d %H:%M")
    except ValueError:
        return ts


templates.env.filters["local_time"] = _local_time
PLACEHOLDER_SVG = (
    b"<svg xmlns='http://www.w3.org/2000/svg' width='640' height='360'><rect width='100%' height='100%' fill='#161b22'/>"
    b"<text x='50%' y='50%' fill='#7d8590' font-family='sans-serif' font-size='22' text-anchor='middle'>camera offline</text></svg>"
)


# ---- request models (Contract 5) ---------------------------------------------------------
class NudgeIn(BaseModel):
    id: str
    ts: str
    rule_id: str | None = None
    priority: Literal["low", "normal", "high"] | None = None
    text: str | None = None
    phrased_by: str | None = None
    status: str | None = None
    reason: str | None = None
    response: str | None = None
    response_ts: str | None = None
    delivered: bool = False


class ConversationIn(BaseModel):
    id: str | None = None
    started_ts: str
    ended_ts: str | None = None
    source: Literal["friday", "alexa"]
    summary: str = ""
    topics: list[str] = []
    mood: str | None = None


def _day(day: str | None) -> date | None:
    if not day:
        return None
    try:
        return date.fromisoformat(day)
    except ValueError:
        raise HTTPException(422, "day must be YYYY-MM-DD")


def _ts(s: str) -> datetime:
    try:
        return parse_iso(s)
    except ValueError:
        raise HTTPException(422, "bad timestamp")


def _form(body: bytes) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(body.decode()).items()}


def memory_router() -> APIRouter:
    r = APIRouter(prefix="/api/memory")
    mem = lambda request: request.app.state.memory  # noqa: E731

    @r.get("/stress")
    def stress(request: Request, day: str | None = None):
        return mem(request).stress_summary(_day(day))

    @r.get("/peaks")
    def peaks(request: Request, day: str | None = None, n: int = 3, min_score: float = 60):
        return mem(request).stress_peaks(_day(day), n, min_score)

    @r.get("/timeline")
    def timeline(request: Request, day: str | None = None, res: Literal["minute", "hour"] = "minute"):
        return mem(request).timeline(_day(day), res)

    @r.get("/summary")
    def summary(request: Request, since: str):
        return {"since": since, "summary": mem(request).summary(_ts(since))}

    @r.get("/debrief")
    def debrief(request: Request, day: str | None = None):
        return mem(request).daily_debrief(_day(day))

    @r.get("/nudges")
    def nudges(request: Request, since: str | None = None, limit: int = 50):
        return mem(request).nudge_log(_ts(since) if since else None, min(limit, 500))

    @r.post("/nudges")
    def post_nudge(request: Request, n: NudgeIn):
        _ts(n.ts)
        mem(request).upsert_nudge(n.model_dump())
        return {"ok": True, "id": n.id}

    @r.get("/conversations")
    def conversations(request: Request, day: str | None = None):
        return mem(request).conversation_summaries(_day(day))

    @r.post("/conversations", status_code=201)
    def post_conv(request: Request, c: ConversationIn):
        _ts(c.started_ts)
        return {"ok": True, "id": mem(request).add_conversation(c.model_dump())}

    return r


def create_app(settings: Settings | None = None, http: httpx.AsyncClient | None = None, background: bool = True) -> FastAPI:
    s = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = http or httpx.AsyncClient()
        app.state.http = client
        app.state.up = Upstreams(client, s.vision_url, s.nudge_url, s.alexa_bridge_url, s.upstream_timeout_s)
        app.state.db = MemoryDB(s.memory_db_path)
        app.state.memory = Memory(app.state.db, s.tz, s.day_start, s.memory_break_min)
        agg = MinuteAggregator(app.state.db, lambda: datetime.now(timezone.utc))
        app.state.ingest = VisionIngest(client, s.vision_url, agg)
        tasks: list[asyncio.Task] = []
        if background:
            tasks = [asyncio.create_task(app.state.ingest.run()), asyncio.create_task(_retention_loop(app, s))]
        yield
        app.state.ingest.stop()
        for t in tasks:
            t.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await t
        agg.flush()
        app.state.db.close()
        if http is None:
            await client.aclose()

    app = FastAPI(title="Oculus dashboard", lifespan=lifespan)
    app.add_middleware(AccessMiddleware, allowed_cidrs=s.dashboard_allowed_cidrs, token=s.dashboard_token)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    app.include_router(memory_router())

    def render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        return templates.TemplateResponse(request, name, ctx)

    def toast(ok: bool, msg: str) -> HTMLResponse:
        cls = "ok" if ok else "err"
        return HTMLResponse(f'<span class="toast {cls}">{msg}</span>', status_code=200 if ok else 502)

    def guard(request: Request) -> None:
        if not same_origin(request):
            raise HTTPException(403, "cross-origin request refused")

    @app.get("/health")
    async def health(request: Request):
        ing: VisionIngest = request.app.state.ingest
        return {"ok": True, "vision_connected": ing.online, "db": request.app.state.db.path}

    @app.get("/login")
    async def login_page():
        return RedirectResponse("/")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return render(request, "index.html", today=request.app.state.memory.today().isoformat())

    # ---- HTMX fragments (never 500: upstream trouble renders as 'offline') ----
    @app.get("/fragments/state", response_class=HTMLResponse)
    async def frag_state(request: Request):
        ing: VisionIngest = request.app.state.ingest
        state, offline_since = ing.state if ing.online else None, ing.offline_since
        if state is None:  # SSE not delivering: try a direct read before declaring offline
            r = await request.app.state.up.call("vision", "GET", "/state")
            state = r.data if r.ok and isinstance(r.data, dict) else None
        since = None
        if state is None and offline_since:
            since = offline_since.astimezone(s.tz).strftime("%H:%M")
        return render(request, "_state.html", st=state or {}, online=state is not None, since=since)

    @app.get("/fragments/health", response_class=HTMLResponse)
    async def frag_health(request: Request):
        h = await request.app.state.up.health()
        v = h["vision"].data if h["vision"].ok and isinstance(h["vision"].data, dict) else {}
        return render(request, "_health.html", h=h, serial=v.get("serial"), camera=v.get("camera"))

    @app.get("/fragments/nudges", response_class=HTMLResponse)
    async def frag_nudges(request: Request):
        return render(request, "_nudges.html", nudges=request.app.state.memory.nudge_log(limit=50), tz=s.tz)

    @app.get("/snapshot.jpg")
    async def snapshot(request: Request):
        img = await request.app.state.up.snapshot()
        hdr = {"Cache-Control": "no-store"}
        if img is None:
            return Response(PLACEHOLDER_SVG, media_type="image/svg+xml", headers={**hdr, "X-Preview": "offline"})
        return Response(img, media_type="image/jpeg", headers=hdr)

    # ---- controls: proxy to upstreams, always answer with a toast fragment ----
    @app.post("/ctl/mode/{mode}", dependencies=[Depends(guard)])
    async def ctl_mode(request: Request, mode: Literal["normal", "focus", "privacy"]):
        r = await request.app.state.up.call("vision", "POST", "/mode", json={"mode": mode})
        return toast(r.ok, f"mode: {mode}" if r.ok else r.error or "failed")

    @app.post("/ctl/servo/{cmd}", dependencies=[Depends(guard)])
    async def ctl_servo(request: Request, cmd: Literal["center", "look_away"]):
        r = await request.app.state.up.call("vision", "POST", "/servo", json={"cmd": cmd})
        return toast(r.ok, f"servo: {cmd}" if r.ok else r.error or "failed")

    @app.post("/ctl/snooze/{minutes}", dependencies=[Depends(guard)])
    async def ctl_snooze(request: Request, minutes: int):
        if not 1 <= minutes <= 480:
            raise HTTPException(422, "minutes must be 1..480")
        r = await request.app.state.up.call("nudge", "POST", "/snooze", json={"minutes": minutes})
        return toast(r.ok, f"snoozed {minutes} min" if r.ok else r.error or "failed")

    @app.post("/ctl/announce", dependencies=[Depends(guard)])
    async def ctl_announce(request: Request):
        text = _form(await request.body()).get("text", "").strip() or "This is a test from the Oculus dashboard."
        r = await request.app.state.up.call(
            "bridge", "POST", "/announce", json={"text": text[:200], "priority": "normal", "source": "dashboard"})
        return toast(r.ok, "announcement sent" if r.ok else r.error or "failed")

    return app


async def _retention_loop(app: FastAPI, s: Settings) -> None:
    while True:
        now = datetime.now(timezone.utc)
        try:
            out = await asyncio.to_thread(run_retention, app.state.db, now, s.memory_minute_retention_days, s.memory_retention_days)
            log.info("retention: %s", out)
        except Exception:
            log.exception("retention failed")
        local = now.astimezone(s.tz)
        nxt = datetime.combine(local.date(), s.day_start, tzinfo=s.tz) + timedelta(minutes=5)
        if nxt <= local:
            nxt = datetime.combine(local.date() + timedelta(days=1), s.day_start, tzinfo=s.tz) + timedelta(minutes=5)
        await asyncio.sleep((nxt - local).total_seconds())


def main() -> None:
    import uvicorn

    s = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("oculus_dashboard.app:create_app", factory=True, host=s.dashboard_host, port=s.dashboard_port)
