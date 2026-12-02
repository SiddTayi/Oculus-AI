"""FastAPI app: Alexa skill endpoint + local /announce and /ask APIs."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .announce import Announcer
from .brain import Brain, needs_image
from .config import Settings, get_settings
from .friday import FridayClient
from .skill import Deps, answer_question, handle
from .verify import AlexaVerifier, VerificationError
from .vision import VisionClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("alexa_bridge")


class AnnounceIn(BaseModel):
    text: str
    priority: Literal["low", "normal", "high"] = "normal"
    source: str = "unknown"
    dedupe_key: str | None = None


class AskIn(BaseModel):
    text: str
    with_image: bool | None = None
    session_id: str | None = None  # optional Friday chat session to continue (returned by a previous /ask)


def build_deps(s: Settings, http: httpx.AsyncClient) -> Deps:
    return Deps(
        http=http,
        vision=VisionClient(http, s.vision_url, mock=s.vision_mock),
        brain=Brain(http, s.llm_base_url, s.llm_api_key, s.llm_model, s.llm_max_tokens),
        announcer=Announcer(http, s.voicemonkey_token, s.voicemonkey_device, s.announce_max_per_hour, s.quiet_hours),
        answer_budget_s=s.answer_budget_s,
        progressive_after_s=s.progressive_after_s,
        keep_session_open=s.keep_session_open,
        friday=FridayClient(http, s.friday_url, s.friday_api_key, s.friday_assistant_id, s.friday_timeout_s)
        if s.friday_url
        else None,
    )


def create_app(settings: Settings | None = None, http: httpx.AsyncClient | None = None) -> FastAPI:
    s = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = http or httpx.AsyncClient()
        app.state.deps = build_deps(s, client)
        app.state.verifier = AlexaVerifier(verify_signature=s.alexa_verify_signature, skill_id=s.alexa_skill_id)
        if not s.alexa_verify_signature:
            log.warning("ALEXA_VERIFY_SIGNATURE is OFF. Only use this for local curl tests.")
        if not app.state.deps.brain.configured:
            log.warning("LLM not configured (LLM_API_KEY / LLM_MODEL). Brain will echo questions back.")
        f = app.state.deps.friday
        if f is None:
            log.info("Friday not configured (FRIDAY_URL). Answering with the local brain only.")
        elif not f.configured:
            log.warning("FRIDAY_URL set but FRIDAY_API_KEY / FRIDAY_ASSISTANT_ID missing. Friday disabled.")
        else:
            log.info("Answering as Friday via %s (assistant %s); local brain is the fallback.", f.base, f.assistant_id)
        yield
        if http is None:
            await client.aclose()

    app = FastAPI(title="Oculus alexa-bridge", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request):
        d: Deps = request.app.state.deps
        return {
            "ok": True,
            "llm": d.brain.configured,
            "announce": d.announcer.configured,
            "vision": (await d.vision.state()) is not None,
            "verify_signature": s.alexa_verify_signature,
            "friday": (await d.friday.reachable()) if d.friday is not None else False,
        }

    @app.post("/alexa")
    async def alexa_endpoint(request: Request):
        body = await request.body()
        try:
            env = json.loads(body)
        except ValueError:
            raise HTTPException(400, "bad json")
        try:
            await request.app.state.verifier.verify(dict(request.headers), body, env)
        except VerificationError as e:
            log.warning("rejected alexa request: %s", e)
            raise HTTPException(400, "verification failed")
        req = env.get("request", {})
        log.info("alexa %s %s", req.get("type"), (req.get("intent") or {}).get("name", ""))
        return await handle(env, request.app.state.deps)

    @app.post("/announce")
    async def announce(body: AnnounceIn, request: Request):
        ok, why = await request.app.state.deps.announcer.announce(body.text, body.priority, body.source, body.dedupe_key)
        log.info("announce source=%s priority=%s -> %s (%s)", body.source, body.priority, ok, why)
        if ok:
            code = 202
        elif why == "not configured" or why.startswith("upstream"):
            code = 503
        else:
            code = 429
        return JSONResponse({"sent": ok, "reason": why}, status_code=code)

    @app.get("/quota")
    async def quota(request: Request):
        a = request.app.state.deps.announcer
        return {
            "configured": a.configured,
            "sent_last_hour": a.sent_last_hour(),
            "max_per_hour": a.max_per_hour,
            "quiet_hours": a.quiet_hours,
        }

    @app.post("/ask")
    async def ask(body: AskIn, request: Request):
        d: Deps = request.app.state.deps
        want = needs_image(body.text) if body.with_image is None else body.with_image
        state = await d.vision.state()
        image = await d.vision.snapshot() if want else None
        ans = await answer_question(d, body.text, state, image, friday_session=body.session_id)
        return {"answer": ans.text, "source": ans.source, "session_id": ans.friday_session}

    return app


def main() -> None:
    import uvicorn

    uvicorn.run("alexa_bridge.app:create_app", factory=True, host="0.0.0.0", port=8200)
