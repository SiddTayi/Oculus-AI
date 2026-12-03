import pytest

from oculus_vision.servo import RecordingServo
from oculus_vision.tracking import TrackingConfig, TrackingController, TrackMode

W = 640
DT = 1 / 30


def make(clock, **kw):
    servo = RecordingServo(90.0)
    return servo, TrackingController(servo, TrackingConfig(**kw), clock)


def sets(servo):
    return [a for n, a in servo.calls if n == "set_target"]


def test_centered_face_inside_deadband_sends_nothing_but_heartbeat(clock):
    servo, c = make(clock)
    for _ in range(95):  # ~3 s
        clock.advance(DT)
        c.update(W / 2 + 5, W)  # ~0.5 deg
    assert sets(servo) == []
    hb = [n for n, _ in servo.calls if n == "heartbeat"]
    assert 2 <= len(hb) <= 4
    assert c.locked


def test_pixel_to_deg_and_invert(clock):
    _, c = make(clock)
    assert c.pixel_to_deg(W, W) == pytest.approx(30.0, abs=0.01)  # right edge = HFOV/2
    _, ci = make(clock, invert=True)
    assert ci.pixel_to_deg(W, W) == pytest.approx(-30.0, abs=0.01)


def test_step_is_rate_limited_and_converges(clock):
    servo, c = make(clock, max_deg_per_s=90)
    clock.advance(DT)
    c.update(500, W)
    clock.advance(DT)
    c.update(500, W)
    first = sets(servo)[0]
    assert first - 90 <= 90 * DT + 1e-9  # <= 3 deg per frame
    for _ in range(60):
        clock.advance(DT)
        c.update(500, W)  # face never re-centres (open loop): angle keeps rising but is monotonic
    s = sets(servo)
    assert s == sorted(s)
    assert max(s) <= 135  # TrackingConfig.max_angle (Follow-Cam rig clamp)


def test_min_delta_thresholds_set_target(clock):
    servo, c = make(clock, kp=0.05, min_delta_deg=1.0)
    for _ in range(30):
        clock.advance(DT)
        c.update(W / 2 + 80, W)  # e~8 deg -> 0.4 deg/frame
    s = sets(servo)
    assert 0 < len(s) < 30
    assert all(b - a >= 1.0 - 1e-9 for a, b in zip([90.0] + s, s))


def test_angle_clamped(clock):
    servo, c = make(clock, max_angle=100)
    for _ in range(100):
        clock.advance(DT)
        c.update(W - 1, W)
    assert max(sets(servo)) <= 100


def test_lost_face_holds_then_recenters_once(clock):
    servo, c = make(clock, recenter_after_s=5)
    for _ in range(10):
        clock.advance(DT)
        c.update(500, W)
    n_sets = len(sets(servo))
    clock.advance(DT)
    c.update(None, W)
    assert c.mode == TrackMode.HOLD and not c.locked
    clock.advance(4.0)
    c.update(None, W)
    assert c.mode == TrackMode.HOLD and len(sets(servo)) == n_sets and ("center", None) not in servo.calls
    clock.advance(1.5)
    c.update(None, W)
    assert c.mode == TrackMode.IDLE and servo.calls.count(("center", None)) == 1
    clock.advance(10)
    c.update(None, W)
    assert servo.calls.count(("center", None)) == 1
    c.update(500, W)
    assert c.mode == TrackMode.TRACK


def test_recenter_disabled(clock):
    servo, c = make(clock, recenter_after_s=0)
    c.update(None, W)
    clock.advance(100)
    c.update(None, W)
    assert c.mode == TrackMode.HOLD and ("center", None) not in servo.calls


def test_heartbeat_about_1hz(clock):
    servo, c = make(clock)
    for _ in range(100):
        clock.advance(0.1)
        c.update(None, W)
    hb = sum(1 for n, _ in servo.calls if n == "heartbeat")
    assert 8 <= hb <= 10


def test_manual_modes_stop_tracking(clock):
    servo, c = make(clock)
    c.command("center")
    assert c.mode == TrackMode.MANUAL and servo.calls[-1] == ("center", None)
    clock.advance(DT)
    c.update(550, W)
    assert sets(servo) == []
    c.command("goto", 120)
    assert servo.calls[-1] == ("set_target", 120) and c.angle == 120
    c.command("track")
    assert c.mode == TrackMode.TRACK


def test_center_with_angle_and_goto_requires_angle(clock):
    servo, c = make(clock)
    c.command("center", 60)
    assert servo.calls[-1] == ("set_target", 60)
    with pytest.raises(ValueError):
        c.command("goto")


def test_look_away_and_gesture_return(clock):
    servo, c = make(clock)
    c.command("look_away", 130)
    assert c.mode == TrackMode.LOOK_AWAY and servo.calls[-1] == ("look_away", 130)
    c.command("track")
    c.command("nod")
    assert c.mode == TrackMode.GESTURE and ("nod", None) in servo.calls
    clock.advance(DT)
    c.update(550, W)
    assert sets(servo) == []  # no tracking mid-gesture
    clock.advance(2.0)
    c.update(None, W)
    assert c.mode in (TrackMode.TRACK, TrackMode.HOLD)
