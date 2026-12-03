"""Pan tracking controller: pure, clock-injected, talks only to the Servo Protocol.

Error: e = atan((cx - W/2) / f) degrees, f = (W/2)/tan(HFOV/2); sign flipped by `invert`.
Control: inside the deadband nothing moves; outside, incremental P: delta = clamp(kp*e, +-max_deg_per_s*dt),
target = clamp(angle + delta). set_target is only called when |target - last_sent| >= min_delta_deg.
A heartbeat goes out when nothing else was sent for `heartbeat_s` (~1 Hz).

Modes: TRACK (follow face) -> HOLD (face lost, keep angle) -> IDLE (after recenter_after_s: recenter once, stay).
MANUAL (/servo center|goto), LOOK_AWAY, GESTURE (nod/shake, returns to the previous mode after gesture_s).
`/servo track` returns to TRACK. No SEARCH sweep in v1 (see README).
"""
from __future__ import annotations

import math
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .servo import Servo


class TrackMode(str, Enum):
    TRACK = "track"
    HOLD = "hold"
    IDLE = "idle"
    MANUAL = "manual"
    GESTURE = "gesture"
    LOOK_AWAY = "look_away"


@dataclass
class TrackingConfig:
    fov_deg: float = 60.0
    kp: float = 0.35
    deadband_deg: float = 3.0
    max_deg_per_s: float = 90.0
    min_delta_deg: float = 1.0
    min_angle: float = 45.0
    max_angle: float = 135.0
    center_angle: float = 90.0
    invert: bool = False
    recenter_after_s: float = 20.0  # 0 disables
    locked_s: float = 0.5
    heartbeat_s: float = 1.0
    gesture_s: float = 1.5


class TrackingController:
    def __init__(self, servo: Servo, cfg: TrackingConfig, clock: Callable[[], float]):
        self.servo, self.cfg, self.clock = servo, cfg, clock
        self._lock = threading.RLock()
        self.mode = TrackMode.TRACK
        self._prev = TrackMode.TRACK
        start = servo.current_angle()
        self.angle = cfg.center_angle if start is None else start
        self._last_sent = self.angle
        self._last_msg = clock()
        self._last_t: float | None = None
        self._lost_since: float | None = None
        self._locked_since: float | None = None
        self._gesture_until = 0.0
        self.error_deg: float | None = None

    # -- helpers
    def _clamp(self, a: float) -> float:
        return min(self.cfg.max_angle, max(self.cfg.min_angle, a))

    def _sent(self, now: float) -> None:
        self._last_msg = now

    @property
    def locked(self) -> bool:
        with self._lock:
            return (
                self.mode == TrackMode.TRACK
                and self._locked_since is not None
                and self.clock() - self._locked_since >= self.cfg.locked_s
            )

    def pixel_to_deg(self, cx: float, width: float) -> float:
        f = (width / 2) / math.tan(math.radians(self.cfg.fov_deg) / 2)
        e = math.degrees(math.atan((cx - width / 2) / f))
        return -e if self.cfg.invert else e

    # -- periodic
    def tick(self) -> None:
        """Heartbeat + gesture expiry. Called by update(); call it alone while analysis is paused."""
        with self._lock:
            now = self.clock()
            if self.mode == TrackMode.GESTURE and now >= self._gesture_until:
                self.mode = self._prev
            if now - self._last_msg >= self.cfg.heartbeat_s:
                self.servo.heartbeat()
                self._sent(now)

    def update(self, cx: float | None, width: float) -> None:
        """Feed the primary face centre x (px) for this frame, or None when no face."""
        with self._lock:
            now = self.clock()
            dt = 1 / 30 if self._last_t is None else min(max(now - self._last_t, 0.0), 0.25)
            self._last_t = now
            self.tick()
            if self.mode in (TrackMode.MANUAL, TrackMode.LOOK_AWAY, TrackMode.GESTURE):
                return
            if cx is None:
                self._locked_since = None
                self.error_deg = None
                if self.mode == TrackMode.TRACK:
                    self.mode, self._lost_since = TrackMode.HOLD, now
                if (
                    self.mode == TrackMode.HOLD
                    and self.cfg.recenter_after_s > 0
                    and self._lost_since is not None
                    and now - self._lost_since >= self.cfg.recenter_after_s
                ):
                    self.servo.center()
                    self.angle = self._last_sent = self.cfg.center_angle
                    self._sent(now)
                    self.mode = TrackMode.IDLE
                return
            self.mode, self._lost_since = TrackMode.TRACK, None
            e = self.pixel_to_deg(cx, width)
            self.error_deg = e
            if abs(e) < 2 * self.cfg.deadband_deg:
                self._locked_since = self._locked_since if self._locked_since is not None else now
            else:
                self._locked_since = None
            if abs(e) < self.cfg.deadband_deg:
                return
            lim = self.cfg.max_deg_per_s * dt
            self.angle = self._clamp(self.angle + max(-lim, min(lim, self.cfg.kp * e)))
            if abs(self.angle - self._last_sent) >= self.cfg.min_delta_deg:
                self.servo.set_target(self.angle)
                self._last_sent = self.angle
                self._sent(now)

    # -- manual commands (POST /servo)
    def command(self, cmd: str, angle: float | None = None) -> None:
        with self._lock:
            now = self.clock()
            if cmd == "center":
                if angle is None:
                    self.servo.center()
                    self.angle = self.cfg.center_angle
                else:
                    self.angle = self._clamp(angle)
                    self.servo.set_target(self.angle)
                self._last_sent = self.angle
                self.mode = TrackMode.MANUAL
            elif cmd == "goto":
                if angle is None:
                    raise ValueError("goto needs an angle")
                self.angle = self._last_sent = self._clamp(angle)
                self.servo.set_target(self.angle)
                self.mode = TrackMode.MANUAL
            elif cmd == "look_away":
                self.servo.look_away(None if angle is None else self._clamp(angle))
                cur = self.servo.current_angle()
                self.angle = self._last_sent = self.angle if cur is None else cur
                self.mode = TrackMode.LOOK_AWAY
            elif cmd in ("nod", "shake"):
                getattr(self.servo, cmd)()
                if self.mode != TrackMode.GESTURE:
                    self._prev = self.mode
                self.mode = TrackMode.GESTURE
                self._gesture_until = now + self.cfg.gesture_s
            elif cmd == "track":
                self.mode, self._lost_since, self._locked_since = TrackMode.TRACK, None, None
                cur = self.servo.current_angle()
                if cur is not None:
                    self.angle = self._last_sent = cur
            else:
                raise ValueError(f"unknown cmd {cmd}")
            self._sent(now)
