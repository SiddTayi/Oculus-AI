"""FastAPI app. create_app(settings, components) so tests can inject fakes."""
from __future__ import annotations

import asyncio
import json
import logging
import queue
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date

import cv2
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse

from .capture import FrameSource
from .config import Settings
from .models import ModeIn, ServoCommand, UserState
from .pipeline import Pipeline
from .servo import Servo
from .vitals.backfill import backfill

log = logging.getLogger(__name__)
MAX_EDGE = 1024


@dataclass
class Components:
    source: FrameSource
    servo: Servo
    pipeline: Pipeline
    history_fetch: Callable[[date], dict | None] | None = None  # dashboard backfill for /stress/history (I-4)

    def start(self) -> None:
        self.source.start()
        self.pipeline.start()

    def stop(self) -> None:
        self.pipeline.stop()
        self.source.stop()
        self.servo.close()


def sse(event: str, data: dict | str) -> str:
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"event: {event}\ndata: {payload}\n\n"


async def event_stream(
    pipeline: Pipeline, request: Request | None = None, state_every_s: float = 1.0, keepalive_s: float = 15.0
) -> AsyncIterator[str]:
    """Current state immediately, then `state` every second plus bus events."""
    q = pipeline.bus.subscribe()
    try:
        yield sse("state", pipeline.state().model_dump_json())
        last_state = last_ka = time.monotonic()
        while True:
            if request is not None and await request.is_disconnected():
                return
            try:
                while True:
                    name, data = q.get_nowait()
                    yield sse(name, data)
            except queue.Empty:
                pass
            now = time.monotonic()
            if now - last_state >= state_every_s:
                last_state = last_ka = now
                yield sse("state", pipeline.state().model_dump_json())
            elif now - last_ka >= keepalive_s:
                last_ka = now
                yield ": keepalive\n\n"
            await asyncio.sleep(0.05)
    finally:
        pipeline.bus.unsubscribe(q)


def create_app(settings: Settings, comps: Components) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.save_frames:
            log.warning("SAVE_FRAMES=true: frames are written to %s (debug only)", settings.debug_dir)
        comps.start()
        try:
            yield
        finally:
            comps.stop()

    app = FastAPI(title="oculus-vision", lifespan=lifespan)
    pipe = comps.pipeline

    @app.get("/state", response_model=UserState)
    def get_state() -> UserState:
        return pipe.state()

    @app.get("/snapshot.jpg")
    def snapshot() -> Response:
        fr = comps.source.latest()
        if fr is None or not settings.snapshot_enabled or pipe.paused:
            raise HTTPException(503, "no snapshot available")
        img = fr.image
        h, w = img.shape[:2]
        scale = MAX_EDGE / max(h, w)
        if scale < 1:
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok:
            raise HTTPException(503, "encode failed")
        return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.post("/servo", status_code=204)
    def post_servo(cmd: ServoCommand) -> Response:
        if cmd.cmd == "goto" and cmd.angle is None:
            raise HTTPException(422, "goto needs an angle")
        # Only a real serial setup can refuse; NullServo (SERVO=none) accepts and just updates state.
        if settings.servo == "serial" and cmd.cmd != "track" and not comps.servo.connected:
            raise HTTPException(503, "servo not connected")
        pipe.controller.command(cmd.cmd, cmd.angle)
        pipe.refresh()
        return Response(status_code=204)

    @app.post("/mode")
    def post_mode(body: ModeIn) -> dict:
        pipe.set_mode(body.mode)
        return {"mode": pipe.mode}

    @app.post("/calibrate", status_code=204)
    def post_calibrate() -> Response:
        """Restart the personal stress baseline (no-op when VITALS=off)."""
        cal = getattr(pipe.vitals_hook, "calibrate", None)
        if cal is not None:
            cal()
            pipe.refresh()
        return Response(status_code=204)

    @app.get("/stress/history")
    def stress_history(minutes: int = Query(60, ge=1, le=240)) -> dict:
        hist = getattr(pipe.vitals_hook, "history", None)
        points = hist.points(minutes) if hist is not None else []
        if comps.history_fetch is not None:
            points = backfill(points, minutes, comps.history_fetch)
        return {"points": points}

    @app.get("/events")
    async def events(request: Request) -> StreamingResponse:
        return StreamingResponse(
            event_stream(pipe, request),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "camera": comps.source.camera_ok, "serial": bool(comps.servo.connected)}

    return app
