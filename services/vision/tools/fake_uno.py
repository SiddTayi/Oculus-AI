#!/usr/bin/env python3
"""Python fake of the Oculus servo firmware (firmware/servo_uno, protocol spec 02 section 3).

A line-for-line port of the C++ core (protocol/motion/controller). Both implementations are checked
against firmware/servo_uno/test/vectors.json, so the fake cannot drift from the firmware.

In-process (tests)::

    uno = FakeUno()                      # real-time clock
    uno = FakeUno(clock=ManualClock())   # deterministic: clock.advance(ms); uno.tick()
    link = ServoLink(None, transport=uno)

As a virtual serial port (end-to-end runs without hardware, macOS/Linux)::

    uv run python tools/fake_uno.py [--tilt]     # prints the pty path, use it as SERIAL_PORT
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import select
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

VECTORS_PATH = Path(__file__).resolve().parents[3] / "firmware" / "servo_uno" / "test" / "vectors.json"

# --- config.h mirror ---
PAN_MIN, PAN_MAX, PAN_CENTER = 45.0, 135.0, 90.0  # must match firmware/servo_uno/config.h
TILT_MIN, TILT_MAX, TILT_CENTER = 60.0, 120.0, 90.0
LOOK_AWAY_PAN, LOOK_AWAY_TILT = PAN_MIN, 70.0
UPDATE_MS = 10
DEFAULT_SPEED, MAX_SPEED = 120.0, 360.0
ACCEL, GESTURE_SPEED, GESTURE_ACCEL = 600.0, 250.0, 4000.0
SNAP_DEG = 0.1
WATCHDOG_MS = 3000
MAX_LINE = 32
FW = "oculus-servo 1.0"
SHAKE_MS, NOD_PAN_MS, NOD_TILT_MS = 900, 500, 600
_BRAKE = 0.9
_SHAKE = [(12, 180), (-12, 180), (12, 180), (-12, 180), (0, 180)]
_NOD_PAN = [(4, 125), (-4, 125), (4, 125), (0, 125)]
_NOD_TILT = [(10, 150), (-4, 150), (10, 150), (0, 150)]


class ManualClock:
    """Deterministic millisecond clock for tests."""

    def __init__(self, ms: int = 0) -> None:
        self.ms = ms

    def __call__(self) -> int:
        return self.ms

    def advance(self, ms: int) -> None:
        self.ms += ms


def _parse_tenths(s: str) -> int | None:
    m = re.fullmatch(r"([+-]?)(\d{1,4})(?:\.(\d))?", s)
    if not m:
        return None
    t = int(m.group(2)) * 10 + int(m.group(3) or 0)
    return -t if m.group(1) == "-" else t


def _tenths_str(v: float) -> str:
    t = int(v * 10.0 + (0.5 if v >= 0 else -0.5))
    sign = "-" if t < 0 else ""
    t = abs(t)
    return f"{sign}{t // 10}.{t % 10}"


class _Axis:
    def __init__(self, lo: float, hi: float, center: float) -> None:
        self.pos = self.target = center
        self.vel = 0.0
        self.max_speed, self.accel = DEFAULT_SPEED, ACCEL
        self.lo, self.hi = lo, hi

    def clamp(self, v: float) -> float:
        return min(max(v, self.lo), self.hi)

    def settled(self) -> bool:
        return self.vel == 0.0 and self.pos == self.target

    def stop(self) -> None:
        self.target = self.clamp(self.pos + self.vel * abs(self.vel) / (2.0 * self.accel * _BRAKE))

    def step(self, dt_ms: int) -> None:
        dt = dt_ms / 1000.0
        d = self.target - self.pos
        ad = abs(d)
        if ad < SNAP_DEG and abs(self.vel) <= math.sqrt(2.0 * self.accel * SNAP_DEG) * 1.5:
            self.pos, self.vel = self.target, 0.0
            return
        vmax = min(math.sqrt(2.0 * _BRAKE * self.accel * ad), self.max_speed)
        vdes = vmax if d >= 0 else -vmax
        lim = self.accel * dt
        self.vel += max(-lim, min(lim, vdes - self.vel))
        np_ = self.pos + self.vel * dt
        if (np_ - self.target) * d > 0:
            np_, self.vel = self.target, 0.0
        if np_ < self.lo or np_ > self.hi:
            np_, self.vel = self.clamp(np_), 0.0
        self.pos = np_


class FakeUno:
    """Fake Arduino Uno running the servo firmware. Also a ServoLink Transport."""

    def __init__(self, tilt: bool = False, clock: Callable[[], int] | None = None, send_ready: bool = True) -> None:
        self._clock = clock or (lambda: int(time.monotonic() * 1000))
        self.has_tilt = tilt
        self.send_ready = send_ready
        self._cv = threading.Condition()
        self._out: deque[tuple[float, str]] = deque()  # (visible_at wall time, line)
        self.received: list[str] = []                  # every line the "firmware" saw (incl. dropped)
        self.disconnected = False
        self.unplugged = False
        self.is_open = False
        self._drop = 0
        self.drop_all = False
        self.reply_delay_s = 0.0
        self.resets = 0
        self._reset()

    # ----- device state -----
    def _reset(self) -> None:
        self.pan = _Axis(PAN_MIN, PAN_MAX, PAN_CENTER)
        self.tilt = _Axis(TILT_MIN, TILT_MAX, TILT_CENTER)
        self.user_speed = DEFAULT_SPEED
        self.quiet = False
        self._buf = ""
        self._overflow = False
        now = self._clock()
        self._last_step = self._last_cmd = now
        self.wd_tripped = False
        self.gesture: str | None = None
        self._g_tilt = False
        self._g_idx = 0
        self._g_elapsed = 0
        self._g_base = 0.0
        self._events: list[str] = []
        if self.send_ready:
            self._events.append(f"READY {FW} tilt={int(self.has_tilt)}")
        self._apply_profile()

    @property
    def pan_deg(self) -> float:
        return self.pan.pos

    @property
    def tilt_deg(self) -> float:
        return self.tilt.pos

    @property
    def target(self) -> float:
        return self.pan.target

    @property
    def tilt_target(self) -> float:
        return self.tilt.target

    @property
    def moving(self) -> bool:
        return (not self.pan.settled()) or (self.has_tilt and not self.tilt.settled())

    def _apply_profile(self) -> None:
        for a in (self.pan, self.tilt):
            if self.gesture:
                a.max_speed, a.accel = GESTURE_SPEED, GESTURE_ACCEL
            else:
                a.max_speed, a.accel = self.user_speed, ACCEL

    # ----- gestures (mirror of controller.cpp) -----
    def _seq(self) -> list[tuple[int, int]]:
        if self.gesture == "H":
            return _SHAKE
        return _NOD_TILT if self._g_tilt else _NOD_PAN

    def _g_axis(self) -> _Axis:
        return self.tilt if self._g_tilt else self.pan

    def _g_center(self) -> float:
        offs = [o for o, _ in self._seq()]
        hi, lo = max(0, *offs), min(0, *offs)
        a = self._g_axis()
        c = self._g_base
        c = min(c, a.hi - hi)
        return max(c, a.lo - lo)

    def _g_enter(self, idx: int) -> None:
        seq = self._seq()
        self._g_idx, self._g_elapsed = idx, 0
        last = idx + 1 == len(seq)
        self._g_axis().target = self._g_axis().clamp(self._g_base if last else self._g_center() + seq[idx][0])

    def _start_gesture(self, kind: str) -> None:
        on_tilt = kind == "N" and self.has_tilt
        if self.gesture and self._g_tilt != on_tilt:
            self._g_axis().target = self._g_axis().clamp(self._g_base)
            self.gesture = None
        if not self.gesture:
            self._g_tilt = on_tilt
            self._g_base = self._g_axis().target
        self.gesture = kind
        self._apply_profile()
        self._g_enter(0)

    def _cancel_gesture(self) -> None:
        if self.gesture:
            self.gesture = None
            self._apply_profile()

    def _g_tick(self, dt: int) -> None:
        if not self.gesture:
            return
        seq = self._seq()
        self._g_elapsed += dt
        if self._g_elapsed < seq[self._g_idx][1]:
            return
        if self._g_idx + 1 < len(seq):
            self._g_enter(self._g_idx + 1)
        elif self._g_axis().settled():
            self._events.append(f"EV DONE {self.gesture}")
            self._cancel_gesture()

    # ----- time -----
    def tick(self) -> None:
        """Advance the motion model/watchdog to the clock's now and flush events."""
        with self._cv:
            self._tick_locked()

    def _tick_locked(self) -> None:
        now = self._clock()
        guard = 0
        while now - self._last_step >= UPDATE_MS and guard < 4:
            self.pan.step(UPDATE_MS)
            if self.has_tilt:
                self.tilt.step(UPDATE_MS)
            self._g_tick(UPDATE_MS)
            self._last_step += UPDATE_MS
            guard += 1
        if now - self._last_step >= UPDATE_MS:
            self._last_step = now
        if not self.wd_tripped and now - self._last_cmd >= WATCHDOG_MS:
            self.wd_tripped = True
            self._cancel_gesture()
            self.pan.stop()
            if self.has_tilt:
                self.tilt.stop()
            self._events.append("EV WATCHDOG")
        self._flush_events()

    def _flush_events(self) -> None:
        for e in self._events:
            self._emit(e)
        self._events.clear()

    def _emit(self, line: str) -> None:
        if self.disconnected or not self.is_open:
            return
        self._out.append((time.monotonic() + self.reply_delay_s, line))
        self._cv.notify_all()

    # ----- protocol -----
    def feed(self, data: str | bytes) -> None:
        """Raw bytes from the host (what the Uno's UART receives)."""
        if isinstance(data, bytes):
            data = data.decode("ascii", "replace")
        with self._cv:
            self._tick_locked()
            for ch in data:
                self._feed_char(ch)
            self._flush_events()

    def _feed_char(self, ch: str) -> None:
        if ch == "\r":
            return
        if ch == "\n":
            over, line = self._overflow, self._buf
            self._buf, self._overflow = "", False
            self.received.append(line if not over else line + "...")
            if self.drop_all or self._drop > 0:
                self._drop = max(0, self._drop - 1)
                return
            if over:
                self._emit("ERR TOOLONG")
            else:
                reply = self.handle_line(line)
                if reply is not None:
                    self._emit(reply)
            return
        if self._overflow:
            return
        if len(self._buf) >= MAX_LINE:
            self._overflow = True
            return
        self._buf += ch

    def handle_line(self, line: str) -> str | None:
        """Execute one line (no terminator). Returns the reply line, or None for no reply."""
        if len(line) > MAX_LINE:
            return "ERR TOOLONG"
        s = line.strip(" \t\r")
        if not s:
            return None
        c, arg = s[0], s[1:]
        if c in "ATL":
            if not arg and c == "L":
                t = None
            else:
                t = _parse_tenths(arg)
                if t is None:
                    return "ERR PARSE"
        elif c in "SV":
            t = _parse_tenths(arg)
            if t is None or t % 10:
                return "ERR PARSE"
            if c == "S" and not 1 <= t // 10 <= MAX_SPEED:
                return "ERR RANGE"
            if c == "V" and t not in (0, 10):
                return "ERR RANGE"
        elif c in "CNHXPQ":
            if arg:
                return "ERR PARSE"
            t = None
        else:
            return "ERR UNKNOWN"
        self._last_cmd = self._clock()
        self.wd_tripped = False
        val = None if t is None else t / 10.0

        if c == "A":
            v = self.pan.clamp(val)
            if self.gesture and not self._g_tilt:
                self._g_base = v
            else:
                self.pan.target = v
            return None if self.quiet else f"OK A {_tenths_str(v)}" + (" CLAMP" if v != val else "")
        if c == "T":
            if not self.has_tilt:
                return "ERR NOTILT"
            v = self.tilt.clamp(val)
            if self.gesture and self._g_tilt:
                self._g_base = v
            else:
                self.tilt.target = v
            return None if self.quiet else f"OK T {_tenths_str(v)}" + (" CLAMP" if v != val else "")
        if c == "S":
            self.user_speed = float(t // 10)
            self._apply_profile()
            return f"OK S {t // 10}"
        if c == "C":
            self._cancel_gesture()
            self.pan.target = PAN_CENTER
            if self.has_tilt:
                self.tilt.target = TILT_CENTER
            return "OK C"
        if c in "NH":
            self._start_gesture(c)
            return f"OK {c} {SHAKE_MS if c == 'H' else (NOD_TILT_MS if self.has_tilt else NOD_PAN_MS)}"
        if c == "L":
            self._cancel_gesture()
            self.pan.target = self.pan.clamp(LOOK_AWAY_PAN if val is None else val)
            if self.has_tilt:
                self.tilt.target = self.tilt.clamp(LOOK_AWAY_TILT)
            return f"OK L {_tenths_str(self.pan.target)}"
        if c == "X":
            self._cancel_gesture()
            self.pan.stop()
            if self.has_tilt:
                self.tilt.stop()
            return f"OK X {_tenths_str(self.pan.target)}"
        if c == "P":
            return f"OK P {FW} tilt={int(self.has_tilt)}"
        if c == "Q":
            tl = _tenths_str(self.tilt.pos) if self.has_tilt else "-"
            return (f"OK Q pan={_tenths_str(self.pan.pos)} target={_tenths_str(self.pan.target)} tilt={tl} "
                    f"speed={int(self.user_speed)} moving={int(self.moving)} gesture={self.gesture or '-'}")
        # V
        self.quiet = t == 0
        return f"OK V {t // 10}"

    # ----- fault injection -----
    def drop_next(self, n: int = 1) -> None:
        """Swallow the next n incoming lines: no effect, no reply."""
        self._drop = n

    def disconnect(self) -> None:
        """Simulate unplugging USB: reads/writes raise OSError until open() is called again."""
        with self._cv:
            self.disconnected = True
            self.unplugged = True
            self._cv.notify_all()

    def plug_in(self) -> None:
        """Plug USB back in: the next open() succeeds (and resets the Uno, like DTR)."""
        with self._cv:
            self.unplugged = False

    # ----- Transport (what ServoLink uses) -----
    def open(self) -> None:
        """(Re)open the port. Like the real Uno, opening resets the device and prints READY."""
        with self._cv:
            if self.unplugged:
                raise OSError("fake uno: no such device (unplugged)")
            self.disconnected = False
            self.is_open = True
            self._out.clear()
            self.resets += 1
            self._reset()
            self._flush_events()

    def close(self) -> None:
        with self._cv:
            self.is_open = False
            self._cv.notify_all()

    def write(self, data: bytes) -> None:
        if self.disconnected or not self.is_open:
            raise OSError("fake uno: port disconnected")
        self.feed(data)

    def read_line(self, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        with self._cv:
            while True:
                if self.disconnected or not self.is_open:
                    raise OSError("fake uno: port disconnected")
                self._tick_locked()
                now = time.monotonic()
                if self._out and self._out[0][0] <= now:
                    return self._out.popleft()[1]
                if now >= deadline:
                    return None
                wait = min(deadline - now, 0.005)
                if self._out:
                    wait = min(wait, max(0.0005, self._out[0][0] - now))
                self._cv.wait(wait)

    def drain(self) -> list[str]:
        """Test helper: pop every currently visible output line."""
        out = []
        with self._cv:
            self._tick_locked()
            while self._out and self._out[0][0] <= time.monotonic():
                out.append(self._out.popleft()[1])
        return out


FakeServoDevice = FakeUno  # name used in spec 02


# ----- shared vectors -----
def load_vectors(path: Path = VECTORS_PATH) -> list[dict]:
    return json.loads(path.read_text())["vectors"]


def run_vector(v: dict) -> list[str]:
    """Run one shared vector against a fresh FakeUno; returns a list of mismatch descriptions."""
    errs: list[str] = []
    uno = FakeUno(tilt=bool(v.get("tilt")), clock=ManualClock())
    uno.open()
    uno.drain()
    for line in v.get("setup", []):
        uno.feed(line + "\n")
    uno.drain()
    uno.feed(v["line"] + "\n")
    replies = uno.drain()
    want = v["reply"]
    if want is None:
        if replies:
            errs.append(f"expected no reply, got {replies}")
    elif len(replies) != 1 or not re.fullmatch(want, replies[0].strip()):
        errs.append(f"reply {replies} does not match {want!r}")
    e = v.get("effect", {})
    checks = {
        "target": (uno.target, lambda a, b: abs(a - b) < 1e-6),
        "tilt_target": (uno.tilt_target, lambda a, b: abs(a - b) < 1e-6),
        "speed": (int(uno.user_speed), lambda a, b: a == b),
        "gesture": (uno.gesture or "-", lambda a, b: a == b),
        "quiet": (uno.quiet, lambda a, b: a == b),
    }
    for k, want_v in e.items():
        got, eq = checks[k]
        if not eq(got, want_v):
            errs.append(f"effect {k}: got {got!r}, want {want_v!r}")
    return errs


# ----- virtual serial port -----
def serve_pty(uno: FakeUno, stop: threading.Event | None = None, ready: Callable[[str], None] | None = None) -> None:
    """Expose `uno` on a pseudo-terminal until `stop` is set (or forever). Calls ready(path) once open."""
    import tty

    master, slave = os.openpty()
    tty.setraw(slave)
    path = os.ttyname(slave)
    uno.open()
    if ready:
        ready(path)
    try:
        while not (stop and stop.is_set()):
            r, _, _ = select.select([master], [], [], 0.005)
            if r:
                try:
                    data = os.read(master, 256)
                except OSError:
                    break
                if data:
                    uno.feed(data)
            uno.tick()
            for line in uno.drain():
                os.write(master, (line + "\n").encode())
    finally:
        os.close(master)
        os.close(slave)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fake Oculus servo Uno on a virtual serial port (pty)")
    ap.add_argument("--tilt", action="store_true", help="emulate the ENABLE_TILT=1 build")
    ap.add_argument("--no-ready", action="store_true", help="do not print READY at boot")
    args = ap.parse_args(argv)
    uno = FakeUno(tilt=args.tilt, send_ready=not args.no_ready)

    def show(path: str) -> None:
        print(path, flush=True)
        print(f"fake Uno listening; set SERIAL_PORT={path}  (Ctrl-C to quit)", file=sys.stderr, flush=True)

    try:
        serve_pty(uno, ready=show)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
