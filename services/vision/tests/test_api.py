import asyncio
import json

import cv2
import numpy as np
from conftest import FakeDetector, FakeSource, face_at
from fastapi.testclient import TestClient

from oculus_vision.api import Components, create_app, event_stream
from oculus_vision.config import Settings
from oculus_vision.models import UserState
from oculus_vision.pipeline import Pipeline
from oculus_vision.presence import PresenceTracker
from oculus_vision.servo import NullServo, RecordingServo
from oculus_vision.tracking import TrackingConfig, TrackingController


def build(clock, servo=None, **settings):  # `servo` = the Servo object; settings.servo via kw `servo_mode`
    src, det = FakeSource(), FakeDetector()
    servo = servo or NullServo()
    ctrl = TrackingController(servo, TrackingConfig(), clock)
    pipe = Pipeline(src, det, ctrl, PresenceTracker(clock), clock=clock)
    if "servo_mode" in settings:
        settings["servo"] = settings.pop("servo_mode")
    s = Settings(_env_file=None, **settings)
    comps = Components(src, servo, pipe)
    return src, det, pipe, TestClient(create_app(s, comps)), servo


def test_state_matches_contract(clock):
    src, det, pipe, c, _ = build(clock)
    det.faces = [face_at(320)]
    src.push(clock())
    pipe.step()
    j = c.get("/state").json()
    UserState.model_validate(j)
    assert set(j) == {"ts", "present", "faces", "mode", "tracking", "expression", "vitals", "stress", "session"}
    assert j["ts"].endswith("Z") or "+00:00" in j["ts"]
    assert set(j["vitals"]) == {"heart_rate_bpm", "hr_confidence", "blink_rate_per_min", "perclos"}


def test_health_without_camera(clock):
    _, _, _, c, _ = build(clock)
    assert c.get("/health").json() == {"ok": True, "camera": False, "serial": False}
    assert c.get("/snapshot.jpg").status_code == 503


def test_snapshot_jpeg_resized_and_privacy_503(clock):
    src, det, pipe, c, _ = build(clock)
    src.push(clock(), np.full((1200, 2000, 3), 128, np.uint8))
    r = c.get("/snapshot.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "no-store"
    img = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
    assert max(img.shape[:2]) == 1024
    assert c.post("/mode", json={"mode": "privacy"}).json() == {"mode": "privacy"}
    assert c.get("/snapshot.jpg").status_code == 503
    assert c.get("/state").json()["mode"] == "privacy"
    c.post("/mode", json={"mode": "normal"})
    assert c.get("/snapshot.jpg").status_code == 200


def test_snapshot_disabled(clock):
    src, _, _, c, _ = build(clock, snapshot_enabled=False)
    src.push(clock())
    assert c.get("/snapshot.jpg").status_code == 503


def test_servo_endpoint(clock):
    servo = RecordingServo()
    _, _, pipe, c, _ = build(clock, servo=servo)
    assert c.post("/servo", json={"cmd": "bogus"}).status_code == 422
    assert c.post("/servo", json={"cmd": "center", "angle": "x"}).status_code == 422
    assert c.post("/servo", content=b"junk").status_code == 422
    assert c.post("/servo", json={"cmd": "goto"}).status_code == 422
    assert c.post("/servo", json={"cmd": "goto", "angle": 120}).status_code == 204
    assert servo.calls[-1] == ("set_target", 120)
    assert c.get("/state").json()["tracking"]["servo_angle"] == 120
    assert c.post("/servo", json={"cmd": "nod"}).status_code == 204 and ("nod", None) in servo.calls


def test_servo_null_still_204_and_updates_state(clock):
    _, _, _, c, _ = build(clock)
    assert c.post("/servo", json={"cmd": "goto", "angle": 45}).status_code == 204
    assert c.get("/state").json()["tracking"]["servo_angle"] == 45


def test_servo_503_when_serial_requested_but_down(clock):
    _, _, _, c, _ = build(clock, servo_mode="serial")  # NullServo.connected is False
    assert c.post("/servo", json={"cmd": "center"}).status_code == 503
    assert c.post("/servo", json={"cmd": "track"}).status_code == 204


def test_look_away_blocks_snapshot(clock):
    src, _, _, c, _ = build(clock)
    src.push(clock())
    c.post("/servo", json={"cmd": "look_away"})
    assert c.get("/snapshot.jpg").status_code == 503
    c.post("/servo", json={"cmd": "track"})
    assert c.get("/snapshot.jpg").status_code == 200


def test_mode_422(clock):
    _, _, _, c, _ = build(clock)
    assert c.post("/mode", json={"mode": "party"}).status_code == 422


def test_sse_first_event_is_state_then_bus_events(clock):
    src, det, pipe, c, _ = build(clock)

    async def go():
        gen = event_stream(pipe)
        first = await gen.__anext__()
        pipe.set_mode("focus")
        second = await asyncio.wait_for(gen.__anext__(), 2)
        await gen.aclose()
        return first, second

    first, second = asyncio.run(go())
    assert first.startswith("event: state\ndata: ")
    UserState.model_validate(json.loads(first.split("data: ", 1)[1]))
    assert second == 'event: mode\ndata: {"mode": "focus"}\n\n'
    assert pipe.bus._subs == []


def test_events_route_registered(clock):
    _, _, _, c, _ = build(clock)
    assert any(getattr(r, "path", "") == "/events" for r in c.app.routes)


def test_health_serial_follows_servo_and_shutdown_closes_it(clock):
    class Link(NullServo):
        up = False
        closed = False

        @property
        def connected(self):
            return self.up

        def close(self):
            self.closed = True

    link = Link()
    src, det, pipe, c, _ = build(clock, servo=link)
    with c:  # runs lifespan startup/shutdown
        assert c.get("/health").json()["serial"] is False
        link.up = True
        assert c.get("/health").json()["serial"] is True
    assert link.closed
