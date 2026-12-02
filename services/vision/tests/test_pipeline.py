from conftest import FakeDetector, FakeSource, face_at

from oculus_vision.models import Stress, Vitals
from oculus_vision.pipeline import Pipeline, VitalsResult
from oculus_vision.presence import PresenceTracker
from oculus_vision.servo import RecordingServo
from oculus_vision.tracking import TrackingConfig, TrackingController

SMILE = {"mouthSmileLeft": 0.9, "mouthSmileRight": 0.9}


def build(clock, hook=None):
    src, det, servo = FakeSource(), FakeDetector(), RecordingServo()
    ctrl = TrackingController(servo, TrackingConfig(), clock)
    pipe = Pipeline(src, det, ctrl, PresenceTracker(clock, absent_grace_s=1), vitals_hook=hook, clock=clock)
    return src, det, servo, pipe


def feed(src, pipe, clock, n=1, dt=1 / 30):
    for _ in range(n):
        clock.advance(dt)
        src.push(clock())
        assert pipe.step()


def test_no_frame_no_step(clock):
    _, _, _, pipe = build(clock)
    assert pipe.step() is False
    s = pipe.state()
    assert s.present is False and s.expression.dominant is None and s.vitals.heart_rate_bpm is None


def test_face_flow_presence_expression_tracking(clock):
    src, det, servo, pipe = build(clock)
    q = pipe.bus.subscribe()
    det.faces = [face_at(500, blend=SMILE)]
    feed(src, pipe, clock, 30)
    s = pipe.state()
    assert s.present and s.faces == 1
    assert s.expression.dominant == "happy"
    assert s.tracking.servo_angle > 90 and any(n == "set_target" for n, _ in servo.calls)
    names = []
    while not q.empty():
        names.append(q.get()[0])
    assert names == ["person_entered", "presence"] or set(names) == {"presence", "person_entered"}
    det.faces = []
    feed(src, pipe, clock, 60)
    s = pipe.state()
    assert not s.present and s.expression.scores == {}


def test_primary_is_largest_face(clock):
    src, det, servo, pipe = build(clock)
    det.faces = [face_at(100, w=40), face_at(500, w=120)]
    feed(src, pipe, clock, 3)
    assert pipe.controller.error_deg > 10  # followed the big face on the right


def test_privacy_pauses_analysis(clock):
    src, det, servo, pipe = build(clock)
    det.faces = [face_at(500)]
    feed(src, pipe, clock, 5)
    pipe.set_mode("privacy")
    n = len(servo.calls)
    feed(src, pipe, clock, 5)
    s = pipe.state()
    assert s.mode == "privacy" and not s.present and s.faces == 0
    assert not any(n_ == "set_target" for n_, _ in servo.calls[n:])
    pipe.set_mode("focus")
    assert pipe.state().mode == "focus" and not pipe.paused


def test_vitals_hook_and_stress_level_event(clock):
    calls = []
    scores = iter([20, 20, 70, 70])

    def hook(t, frame, face):
        calls.append(face)
        sc = next(scores, 70)
        return VitalsResult(Vitals(heart_rate_bpm=70.0), Stress(score=sc, level="low" if sc < 35 else "elevated"))

    src, det, servo, pipe = build(clock, hook)
    q = pipe.bus.subscribe()
    det.faces = [face_at(320)]
    feed(src, pipe, clock, 4)
    assert pipe.state().vitals.heart_rate_bpm == 70.0 and len(calls) == 4 and calls[0] is not None
    evs = {}
    while not q.empty():
        n, d = q.get()
        evs[n] = d
    assert evs["stress_level"] == {"from": "low", "to": "elevated", "score": 70}


def test_detector_exception_degrades(clock):
    src, det, servo, pipe = build(clock)
    det.detect = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    feed(src, pipe, clock, 2)
    assert pipe.state().present is False
