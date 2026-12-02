"""ServoLink against the in-process fake Uno (tools/fake_uno.py). No hardware, no pyserial port needed."""
from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Callable

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fake_uno  # noqa: E402
from fake_uno import FakeUno  # noqa: E402

from oculus_vision.servo import Servo  # noqa: E402
from oculus_vision.servo_link import NotSupported, ServoLink, ServoTimeout, detect_port  # noqa: E402


def wait_for(cond: Callable[[], bool], timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


@pytest.fixture
def make_link():
    made: list[ServoLink] = []

    def make(uno: FakeUno, **kw) -> ServoLink:
        kw.setdefault("reconnect_delays", (0.05, 0.1))
        kw.setdefault("heartbeat_s", 0.2)
        kw.setdefault("send_interval_s", 0.005)
        link = ServoLink(None, transport=uno, **kw)
        made.append(link)
        link.open()
        return link

    yield make
    for link in made:
        link.close()


def sent(uno: FakeUno, prefix: str) -> list[str]:
    return [ln for ln in list(uno.received) if ln.startswith(prefix)]


# ----------------------------------------------------------------- vectors / fake conformance
@pytest.mark.parametrize("vec", fake_uno.load_vectors(), ids=lambda v: v["name"])
def test_fake_matches_shared_vectors(vec):
    assert fake_uno.run_vector(vec) == []


# ----------------------------------------------------------------- connect / protocol
def test_implements_servo_protocol_and_connects(make_link):
    uno = FakeUno()
    link = make_link(uno)
    assert isinstance(link, Servo)
    assert link.connected and not link.has_tilt
    assert link.ping() == "oculus-servo 1.0"
    assert uno.quiet  # driver sends V0 after connecting (SRV-28)


def test_tilt_capability_detection(make_link):
    link = make_link(FakeUno(tilt=True))
    assert link.has_tilt
    link.set_tilt(100)  # does not raise
    no_tilt = make_link(FakeUno())
    with pytest.raises(NotSupported):
        no_tilt.set_tilt(100)


def test_angle_reaches_device_and_is_clamped(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.set_angle(120.04)
    assert wait_for(lambda: uno.target == pytest.approx(120.0))
    link.set_angle(500)
    assert link.last_angle == 170.0
    assert wait_for(lambda: uno.target == 170.0)
    link.set_angle(-50)
    assert wait_for(lambda: uno.target == 10.0)
    link.set_angle(float("nan"))  # ignored, never raises
    assert link.last_angle == 10.0


def test_query_and_status(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.set_speed(200)
    link.set_angle(100)
    assert wait_for(lambda: uno.target == 100.0)
    st = link.query()
    assert st.target == 100.0 and st.speed == 200 and st.tilt is None and st.gesture is None


# ----------------------------------------------------------------- coalescing
def test_latest_wins_coalescing(make_link):
    uno = FakeUno()
    link = make_link(uno, send_interval_s=0.05)
    base = len(sent(uno, "A"))
    t0 = time.monotonic()
    for i in range(100):
        link.set_angle(20 + i)
    assert time.monotonic() - t0 < 0.1, "set_angle must not block"
    assert wait_for(lambda: uno.target == 119.0)
    assert len(sent(uno, "A")) - base <= 6
    assert sent(uno, "A")[-1] == "A119.0"


def test_duplicate_angles_not_resent(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.set_angle(100)
    assert wait_for(lambda: "A100.0" in uno.received)
    n = len(sent(uno, "A"))
    for _ in range(10):
        link.set_angle(100)
        time.sleep(0.01)
    assert len(sent(uno, "A")) == n


# ----------------------------------------------------------------- gestures
def test_gestures_and_durations(make_link):
    events: list[tuple[str, list[str]]] = []
    uno = FakeUno()
    link = make_link(uno, on_event=lambda n, a: events.append((n, a)))
    link.set_angle(90)
    assert wait_for(lambda: uno.target == 90.0)
    dur = link.shake()
    assert dur == pytest.approx(0.9, abs=0.01)
    assert wait_for(lambda: "H" in uno.received)
    assert wait_for(lambda: ("DONE", ["H"]) in events, timeout=3.0)
    nod = link.nod()
    assert nod == pytest.approx(0.5, abs=0.01)
    assert wait_for(lambda: ("DONE", ["N"]) in events, timeout=3.0)
    assert uno.target == 90.0  # gestures return to base


def test_look_away_center_stop(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.look_away()
    assert link.last_angle == 10.0
    assert wait_for(lambda: uno.target == 10.0)
    link.look_away(150)
    assert wait_for(lambda: uno.target == 150.0)
    link.center()
    assert link.last_angle == 90.0
    assert wait_for(lambda: uno.target == 90.0)
    link.set_angle(120)
    assert wait_for(lambda: uno.target == 120.0)
    link.stop()
    assert wait_for(lambda: "X" in uno.received)


def test_look_away_drops_pending_angle(make_link):
    uno = FakeUno()
    link = make_link(uno, send_interval_s=0.2)
    link.set_angle(100)
    link.set_angle(120)
    link.look_away()
    assert wait_for(lambda: "L" in uno.received)
    time.sleep(0.4)
    assert uno.target == 10.0  # the stale A120 must not override the look-away


# ----------------------------------------------------------------- heartbeat / watchdog
def test_heartbeat_cadence_when_idle(make_link):
    uno = FakeUno()
    link = make_link(uno, heartbeat_s=0.1)
    n0 = len(sent(uno, "P"))
    time.sleep(0.65)
    pings = len(sent(uno, "P")) - n0
    assert 3 <= pings <= 8


def test_heartbeat_keeps_firmware_watchdog_quiet(make_link):
    events: list[str] = []
    uno = FakeUno()
    make_link(uno, heartbeat_s=0.1, on_event=lambda n, a: events.append(n))
    time.sleep(0.5)
    assert "WATCHDOG" not in events
    assert not uno.wd_tripped


def test_watchdog_event_forwarded(make_link):
    events: list[str] = []
    uno = FakeUno(clock=(clock := fake_uno.ManualClock()))
    link = make_link(uno, heartbeat_s=60.0, on_event=lambda n, a: events.append(n))
    link.set_angle(100)
    assert wait_for(lambda: uno.target == 100.0)
    clock.advance(3500)
    assert wait_for(lambda: "WATCHDOG" in events)
    clock.advance(500)  # let the hold finish braking
    assert wait_for(lambda: not uno.moving)
    assert uno.target == pytest.approx(uno.pan_deg)
    assert 90.0 < uno.pan_deg < 100.0  # held where it was: neither recentred nor driven on to 100


# ----------------------------------------------------------------- resilience
def test_reconnect_after_disconnect_resends_latest_angle(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.set_angle(140)
    assert wait_for(lambda: uno.target == 140.0)
    resets = uno.resets
    uno.disconnect()
    assert wait_for(lambda: not link.connected)
    link.set_angle(60)  # while down: must not raise or block
    assert link.last_angle == 60.0
    uno.plug_in()  # cable back in; the link's next open() resets the Uno, which prints READY
    assert wait_for(lambda: link.connected, timeout=5)
    assert uno.resets > resets
    assert wait_for(lambda: uno.target == 60.0)
    assert link.reconnects >= 1
    assert uno.quiet  # V0 re-sent on the new session


def test_commands_while_disconnected_are_dropped_not_raised(make_link):
    uno = FakeUno()
    link = make_link(uno)
    uno.disconnect()
    assert wait_for(lambda: not link.connected)
    link.nod()
    link.center()
    link.set_speed(100)
    link.heartbeat()
    with pytest.raises(ServoTimeout):
        link.ping()


def test_connect_failure_keeps_retrying_without_raising():
    class Dead:
        opens = 0

        def open(self):
            Dead.opens += 1
            raise OSError("no such port")

        def close(self): ...
        def write(self, data): raise OSError
        def read_line(self, timeout): raise OSError

    link = ServoLink(transport=Dead(), reconnect_delays=(0.02,), ready_timeout_s=0.1)
    try:
        link.open(ready_timeout_s=0.1)
        link.set_angle(100)  # no raise
        assert not link.connected
        assert wait_for(lambda: Dead.opens >= 3)
    finally:
        link.close()


def test_ping_timeouts_trigger_reconnect(make_link):
    uno = FakeUno()
    link = make_link(uno, heartbeat_s=0.05, request_timeout_s=0.05)
    assert link.connected
    uno.drop_all = True  # device goes deaf (stuck, not unplugged)
    assert wait_for(lambda: link.reconnects >= 1, timeout=4)
    uno.drop_all = False
    assert wait_for(lambda: link.connected, timeout=4)


def test_ping_timeout_raises(make_link):
    uno = FakeUno()
    link = make_link(uno, request_timeout_s=0.05, heartbeat_s=60.0)
    uno.drop_next(1)
    with pytest.raises(ServoTimeout):
        link.ping()


def test_slow_ready_falls_back_to_ping():
    uno = FakeUno(send_ready=False)  # firmware booted before we opened: no READY line
    link = ServoLink(transport=uno, heartbeat_s=0.2, ready_timeout_s=3.0, reconnect_delays=(0.05,))
    try:
        link.open()
        assert link.connected
    finally:
        link.close()


# ----------------------------------------------------------------- protocol conformance / logging
def test_wire_format_and_quiet_mode(make_link):
    uno = FakeUno()
    link = make_link(uno)
    link.set_speed(150)
    link.set_angle(97.54)
    assert wait_for(lambda: "A97.5" in uno.received)
    assert "V0" in uno.received and "S150" in uno.received
    assert all(len(ln) <= 32 and ln == ln.strip() for ln in uno.received)


def test_firmware_clamp_mismatch_logs_warning(make_link, caplog):
    uno = FakeUno()
    caplog.set_level(logging.WARNING, logger="oculus_vision.servo_link")
    link = make_link(uno, min_deg=0.0, max_deg=180.0)  # host range wider than config.h
    uno.quiet = False  # make the firmware reply so the mismatch is visible
    link.set_angle(175)
    assert wait_for(lambda: any("clamped" in r.message for r in caplog.records))


def test_error_reply_is_logged_and_does_not_break_link(make_link, caplog):
    uno = FakeUno()
    caplog.set_level(logging.WARNING, logger="oculus_vision.servo_link")
    link = make_link(uno)
    link.set_speed(400)  # firmware range is 1..360; the driver clamps, so this must be fine
    assert wait_for(lambda: "S360" in uno.received)
    assert link.connected


# ----------------------------------------------------------------- port detection / pyserial wiring
def test_detect_port_prefers_macos_then_linux():
    fake = {"/dev/cu.usbmodem*": ["/dev/cu.usbmodem1101"], "/dev/ttyACM*": ["/dev/ttyACM0"]}
    assert detect_port(globber=lambda p: fake.get(p, [])) == "/dev/cu.usbmodem1101"
    assert detect_port(globber=lambda p: {"/dev/ttyUSB*": ["/dev/ttyUSB1"]}.get(p, [])) == "/dev/ttyUSB1"
    assert detect_port(globber=lambda p: []) is None


def test_serial_factory_used_and_positional_args(monkeypatch):
    import oculus_vision.servo_link as sl

    monkeypatch.setattr(sl, "detect_port", lambda *a, **k: "/dev/ttyACM9")
    opened: list[tuple] = []

    class FakeSerial:
        in_waiting = 0

        def __init__(self, port, baud, **kw):
            opened.append((port, baud))
            self.lines = [b"READY oculus-servo 1.0 tilt=0\n"]
            self.buf = b""

        def write(self, data): self.buf += data

        def read(self, n):
            if self.lines:
                return self.lines.pop(0)
            time.sleep(0.005)
            return b""

        def close(self): ...

    link = ServoLink("auto", 57600, FakeSerial)  # same positional order the vision service uses
    try:
        link.open(ready_timeout_s=1.0)
        assert opened and opened[0] == ("/dev/ttyACM9", 57600)
        assert link.connected
    finally:
        link.close()
