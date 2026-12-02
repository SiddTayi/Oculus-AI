"""Processing loop: FrameSource -> FaceDetector -> expression / tracking / presence -> UserState."""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from .capture import Frame, FrameSource
from .expression import ExpressionTracker
from .face import DetectedFace, FaceDetector, pick_primary
from .models import ExpressionState, Mode, Session, Stress, Tracking, UserState, Vitals, stress_level, utcnow
from .presence import PresenceTracker
from .tracking import TrackingController, TrackMode

log = logging.getLogger(__name__)


@dataclass
class VitalsResult:
    vitals: Vitals | None = None
    stress: Stress | None = None


class VitalsHook(Protocol):
    """Plug-in point for vitals/stress (WI-3). Called every analysed frame; face is None when no face."""

    def __call__(self, t: float, frame: np.ndarray, face: DetectedFace | None) -> VitalsResult: ...


class NoopVitals:
    def __call__(self, t: float, frame: np.ndarray, face: DetectedFace | None) -> VitalsResult:
        return VitalsResult()


class EventBus:
    """Fan-out to SSE clients; each gets a bounded queue that drops the oldest message when full."""

    def __init__(self, maxsize: int = 100):
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._max = maxsize

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(self._max)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: str, data: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            while True:
                try:
                    q.put_nowait((event, data))
                    break
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass


class Pipeline:
    def __init__(
        self,
        source: FrameSource,
        detector: FaceDetector,
        controller: TrackingController,
        presence: PresenceTracker,
        vitals_hook: VitalsHook | None = None,
        clock: Callable[[], float] = time.monotonic,
        save_frames_dir: Path | None = None,
    ):
        self.source, self.detector, self.controller, self.presence = source, detector, controller, presence
        self.vitals_hook = vitals_hook or NoopVitals()
        self.clock = clock
        self.bus = EventBus()
        self.expression = ExpressionTracker()
        self._mode: Mode = "normal"
        self._lock = threading.Lock()
        self._state = UserState()
        self._last_seq = -1
        self._prev_bbox: tuple[float, float, float, float] | None = None
        self._last_level: str | None = None
        self._save_dir = save_frames_dir
        self._last_save = 0.0
        self.last_face: DetectedFace | None = None  # for the --preview overlay
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- mode / pause
    @property
    def mode(self) -> Mode:
        return self._mode

    def set_mode(self, mode: Mode) -> None:
        if mode != self._mode:
            self._mode = mode
            self.bus.publish("mode", {"mode": mode})
            self._refresh_state(None)

    @property
    def paused(self) -> bool:
        """Privacy (and servo look-away) pause analysis and snapshots."""
        return self._mode == "privacy" or self.controller.mode == TrackMode.LOOK_AWAY

    # -- state
    def state(self) -> UserState:
        with self._lock:
            return self._state.model_copy(deep=True)

    def _refresh_state(self, update: dict | None) -> None:
        with self._lock:
            cur = self._state
            data = {
                "ts": utcnow(),
                "mode": self._mode,
                "tracking": Tracking(locked=self.controller.locked, servo_angle=self.controller.angle),
                "session": Session(
                    present_minutes=int(self.presence.present_minutes),
                    minutes_since_break=int(self.presence.minutes_since_break),
                ),
            }
            data.update(update or {})
            self._state = cur.model_copy(update=data)

    def refresh(self) -> None:
        self._refresh_state(None)

    # -- one frame
    def step(self) -> bool:
        fr: Frame | None = self.source.latest()
        if fr is None or fr.seq == self._last_seq:
            return False
        self._last_seq = fr.seq
        self._maybe_save(fr)
        if self.paused:
            self.controller.tick()
            self._refresh_state(
                {"present": False, "faces": 0, "expression": ExpressionState(), "vitals": Vitals(), "stress": Stress()}
            )
            return True

        try:
            faces = self.detector.detect(fr.image, fr.t)
        except Exception:
            log.exception("detector failed")
            faces = []
        primary = pick_primary(faces, self._prev_bbox)
        self._prev_bbox = primary.bbox if primary else None
        self.last_face = primary
        width = fr.image.shape[1]
        self.controller.update(primary.center_x if primary else None, width)
        for name, data in self.presence.update(len(faces)):
            self.bus.publish(name, data)

        if primary and primary.blendshapes:
            expr = self.expression.update(fr.t, primary.blendshapes)
        else:
            self.expression.reset()
            expr = ExpressionState()
        try:
            res = self.vitals_hook(fr.t, fr.image, primary)
        except Exception:
            log.exception("vitals hook failed")
            res = VitalsResult()
        stress = res.stress or Stress()
        self._publish_stress_level(stress)
        self._refresh_state(
            {
                "present": self.presence.present,
                "faces": self.presence.faces,
                "expression": expr,
                "vitals": res.vitals or Vitals(),
                "stress": stress,
            }
        )
        return True

    def _publish_stress_level(self, stress: Stress) -> None:
        if stress.score is None:
            return
        level = stress.level or stress_level(stress.score)
        if self._last_level is not None and level != self._last_level:
            self.bus.publish("stress_level", {"from": self._last_level, "to": level, "score": stress.score})
        self._last_level = level

    def _maybe_save(self, fr: Frame) -> None:
        if self._save_dir is None or fr.t - self._last_save < 1.0:
            return
        import cv2

        self._last_save = fr.t
        self._save_dir.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(self._save_dir / f"frame_{fr.seq:07d}.jpg"), fr.image)

    # -- thread
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="pipeline", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                if not self.step():
                    # no new frame: still keep heartbeat/state fresh
                    self.controller.tick()
                    self._refresh_state(None)
                    self._stop.wait(0.01)
            except Exception:
                log.exception("pipeline step failed")
                self._stop.wait(0.1)
