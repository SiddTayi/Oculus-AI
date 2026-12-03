import numpy as np
from conftest import FakeDetector, FakeSource
from fastapi.testclient import TestClient

from oculus_vision.api import Components, create_app
from oculus_vision.config import Settings
from oculus_vision.face import DetectedFace
from oculus_vision.pipeline import Pipeline
from oculus_vision.presence import PresenceTracker
from oculus_vision.servo import RecordingServo
from oculus_vision.tracking import TrackingConfig, TrackingController
from oculus_vision.vitals.history import StressHistory
from oculus_vision.vitals.roi import FOREHEAD, LEFT_CHEEK, RIGHT_CHEEK
from oculus_vision.vitals.stress import StressModel
from oculus_vision.vitals_hook import RealVitalsHook, VitalsConfig

W, H = 640, 480
FPS = 30.0
SKIN = (200, 140, 120)  # BGR-ish base; only the pulsing G matters here


def make_landmarks(width: float = 160) -> np.ndarray:
    lm = np.zeros((478, 2), np.float32)
    for idx, (cx, cy) in ((FOREHEAD, (320, 150)), (LEFT_CHEEK, (270, 260)), (RIGHT_CHEEK, (370, 260))):
        for k, i in enumerate(idx):
            a = 2 * np.pi * k / len(idx)
            lm[i] = (cx + 20 * np.cos(a), cy + 20 * np.sin(a))
    lm[1] = (320, 200)  # nose
    lm[234] = (320 - width / 2, 200)
    lm[454] = (320 + width / 2, 200)
    return lm


def make_face(blend: dict | None = None, width: float = 160) -> DetectedFace:
    return DetectedFace(make_landmarks(width), blend or {}, (320 - width / 2, 100, 320 + width / 2, 330))


def frame_at(t: float, bpm: float = 72.0) -> np.ndarray:
    s = np.sin(2 * np.pi * bpm / 60.0 * t)
    img = np.empty((H, W, 3), np.uint8)
    img[:] = (SKIN[0] + round(2 * s), SKIN[1] + round(8 * s), SKIN[2] - round(3 * s))
    return img


def make_hook(locked=lambda: True, angle=lambda: 90.0, mode=lambda: "normal", baseline=10.0):
    return RealVitalsHook(locked, angle, mode, VitalsConfig(baseline_minutes=baseline))


def run(hook, seconds: float, t0: float = 0.0, face=None, bpm: float = 72.0):
    t = t0
    res = None
    for _ in range(int(seconds * FPS)):
        t += 1 / FPS
        res = hook(t, frame_at(t, bpm), face or make_face())
    return t, res


def test_pulsing_roi_gives_heart_rate():
    hook = make_hook()
    _, res = run(hook, 20)
    assert res.vitals.heart_rate_bpm is not None
    assert abs(res.vitals.heart_rate_bpm - 72) < 4
    assert res.vitals.hr_confidence and res.vitals.hr_confidence > 0.3


def test_no_bpm_before_enough_data():
    _, res = run(make_hook(), 5)
    assert res.vitals.heart_rate_bpm is None


def test_servo_move_resets_rppg():
    angle = {"v": 90.0}
    hook = make_hook(angle=lambda: angle["v"])
    t, res = run(hook, 15)
    assert res.vitals.heart_rate_bpm is not None and hook.rppg.duration() > 10
    angle["v"] = 95.0
    t, res = run(hook, 1, t0=t)
    assert hook.rppg.duration() == 0 and res.vitals.heart_rate_bpm is None
    # needs 2 s of quiet before samples are accepted again
    t, _ = run(hook, 1.0, t0=t)
    assert not hook.stable
    t, _ = run(hook, 2.0, t0=t)
    assert hook.stable and hook.rppg.duration() > 0


def test_gating_unlocked_small_face_privacy_and_motion():
    for kw in ({"locked": lambda: False}, {"mode": lambda: "privacy"}):
        hook = make_hook(**kw)
        run(hook, 3)
        assert not hook.stable and hook.rppg.duration() == 0
    hook = make_hook()
    run(hook, 3, face=make_face(width=100))
    assert not hook.stable and hook.rppg.duration() == 0
    # moving face centre -> unstable
    hook, t = make_hook(), 0.0
    for i in range(60):
        t += 1 / FPS
        f = make_face()
        dx = 20 * (i % 2)
        f.bbox = (f.bbox[0] + dx, f.bbox[1], f.bbox[2] + dx, f.bbox[3])
        hook(t, frame_at(t), f)
    assert not hook.stable


def test_no_face_clears_vitals_and_rppg():
    hook = make_hook()
    t, _ = run(hook, 5)
    res = hook(t + 0.03, frame_at(t), None)
    assert res.vitals.heart_rate_bpm is None and res.stress.score is None
    assert hook.rppg.duration() == 0


def test_blink_rate_from_blendshapes():
    hook, t = make_hook(), 0.0
    for i in range(int(40 * FPS)):
        t += 1 / FPS
        closed = (i % 90) in (0, 1, 2, 3)  # ~133 ms blink every 3 s -> 20/min
        v = 0.9 if closed else 0.05
        res = hook(t, frame_at(t), make_face({"eyeBlinkLeft": v, "eyeBlinkRight": v}))
    assert res.vitals.blink_rate_per_min is not None and 15 <= res.vitals.blink_rate_per_min <= 25


def build_pipeline(clock, hook):
    src, det, servo = FakeSource(W, H), FakeDetector(), RecordingServo()
    ctrl = TrackingController(servo, TrackingConfig(), clock)
    pipe = Pipeline(src, det, ctrl, PresenceTracker(clock, absent_grace_s=1), vitals_hook=hook, clock=clock)
    return src, det, pipe, ctrl


def test_stress_level_event_through_pipeline(clock):
    hook = make_hook(baseline=0)
    hook.stress_model = StressModel(0, ema_s=2.0)
    hook._servo_angle = lambda: 90.0
    src, det, pipe, ctrl = build_pipeline(clock, hook)
    hook._locked, hook._mode = (lambda: ctrl.locked), (lambda: pipe.mode)
    q = pipe.bus.subscribe()
    calm = {"browDownLeft": 0.0, "browDownRight": 0.0}
    tense = {"browDownLeft": 0.9, "browDownRight": 0.9, "mouthPressLeft": 0.9, "mouthPressRight": 0.9,
             "mouthFrownLeft": 0.8, "mouthFrownRight": 0.8}
    for blend, secs in ((calm, 8), (tense, 15)):
        det.faces = [make_face(blend)]
        for _ in range(int(secs * FPS)):
            clock.advance(1 / FPS)
            src.push(clock(), frame_at(clock()))
            pipe.step()
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    levels = [d for n, d in events if n == "stress_level"]
    assert levels and levels[0]["from"] == "low" and levels[-1]["to"] in ("elevated", "high")
    assert set(levels[0]) == {"from", "to", "score"}
    st = pipe.state()
    assert st.stress.score is not None and st.stress.calibrated


def test_calibrate_and_history_endpoints(clock):
    hook = make_hook(baseline=10)
    src, det, pipe, ctrl = build_pipeline(clock, hook)
    c = TestClient(create_app(Settings(_env_file=None), Components(src, RecordingServo(), pipe)))
    assert c.get("/stress/history").json() == {"points": []}
    det.faces = [make_face({"browDownLeft": 0.5, "browDownRight": 0.5})]
    for _ in range(int(3 * FPS)):
        clock.advance(1 / FPS)
        src.push(clock(), frame_at(clock()))
        pipe.step()
    pts = c.get("/stress/history?minutes=5").json()["points"]
    assert pts and set(pts[0]) == {"ts", "score", "level", "heart_rate"}
    assert c.get("/stress/history?minutes=0").status_code == 422
    assert c.get("/state").json()["stress"]["calibrated"] is False
    hook.stress_model._calibrated = True
    model = hook.stress_model
    assert c.post("/calibrate").status_code == 204
    assert hook.stress_model is model  # reset in place (I-5), not replaced
    assert hook.stress_model._calibrated is False
    clock.advance(1 / FPS)
    src.push(clock(), frame_at(clock()))
    pipe.step()
    assert c.get("/state").json()["stress"]["calibrated"] is False


def test_history_buckets_per_minute_and_retention():
    from datetime import datetime, timedelta, timezone

    now = {"t": datetime(2026, 1, 1, 0, 0, 5, tzinfo=timezone.utc)}
    h = StressHistory(lambda: now["t"])
    for _ in range(3):
        h.add(40, 70)
        h.add(60, None)
    now["t"] += timedelta(minutes=1)
    h.add(90, 80)
    pts = h.points(60)
    assert [p["score"] for p in pts] == [50, 90] and [p["level"] for p in pts] == ["moderate", "high"]
    assert pts[0]["heart_rate"] == 70 and pts[0]["ts"].endswith("Z")
    now["t"] += timedelta(minutes=300)
    h.add(10, None)
    assert len(h.points(240)) == 1 and len(h._buckets) <= 240


def test_calibrate_without_vitals_is_noop(clock):
    src, det = FakeSource(), FakeDetector()
    pipe = Pipeline(src, det, TrackingController(RecordingServo(), TrackingConfig(), clock), PresenceTracker(clock), clock=clock)
    c = TestClient(create_app(Settings(_env_file=None), Components(src, RecordingServo(), pipe)))
    assert c.post("/calibrate").status_code == 204
    assert c.get("/stress/history").json() == {"points": []}


def test_stress_history_endpoint_uses_dashboard_backfill(clock):
    """I-4: after a restart the in-memory buffer is empty; points come from the dashboard memory API."""
    import time as _t

    hook = make_hook()
    src, det, pipe, ctrl = build_pipeline(clock, hook)
    m = int(_t.time()) // 60 * 60 - 120
    fetch = lambda day: {"ts": [m], "stress": [66], "hr": [77]}  # noqa: E731
    c = TestClient(create_app(Settings(_env_file=None), Components(src, RecordingServo(), pipe, history_fetch=fetch)))
    pts = c.get("/stress/history?minutes=10").json()["points"]
    assert len(pts) == 1 and pts[0]["score"] == 66 and pts[0]["level"] == "elevated" and pts[0]["heart_rate"] == 77
    down = TestClient(create_app(Settings(_env_file=None), Components(src, RecordingServo(), pipe, history_fetch=lambda d: None)))
    assert down.get("/stress/history?minutes=10").json() == {"points": []}
