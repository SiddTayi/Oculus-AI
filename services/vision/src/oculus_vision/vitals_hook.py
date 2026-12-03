"""Real VitalsHook: rPPG heart rate + blink + stress composite, plugged into Pipeline (WI-8).

NOT MEDICAL: every number is a webcam estimate.

Cost per frame: one skin-ROI mean (roi.py) + O(1) bookkeeping. rPPG spectrum is cached (<= 2 Hz) and the stress model
runs at ~1 Hz, so the hook adds a few ms/frame (see vitals/README.md benchmarks).
"""
from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .face import DetectedFace
from .models import Stress, Vitals
from .pipeline import VitalsResult
from .vitals import BlinkTracker, RppgEstimator, StressFeatures, StressModel, roi_means
from .vitals.history import StressHistory

MIN_FACE_W_PX = 120.0
SERVO_QUIET_S = 2.0
MOTION_WINDOW_S = 1.0
MAX_MOTION = 0.08  # face-centre excursion within MOTION_WINDOW_S, as a fraction of face width
MAX_BLINK_YAW_DEG = 30.0
STRESS_PERIOD_S = 1.0
HEAD_WINDOW_S = 10.0
_NOSE, _L_EDGE, _R_EDGE = 1, 234, 454


def _avg(bs: dict[str, float], *names: str) -> float | None:
    vals = [bs[n] for n in names if n in bs]
    return sum(vals) / len(vals) if vals else None


def estimate_yaw_deg(landmarks: np.ndarray) -> float | None:
    """Rough yaw from nose position between the face edges (None if the landmarks are too few)."""
    if landmarks is None or len(landmarks) <= _R_EDGE:
        return None
    left, right, nose = landmarks[_L_EDGE, 0], landmarks[_R_EDGE, 0], landmarks[_NOSE, 0]
    half = (right - left) / 2
    if abs(half) < 1e-6:
        return None
    return math.degrees(math.asin(float(np.clip((nose - (left + right) / 2) / half, -1, 1))))


@dataclass
class VitalsConfig:
    baseline_minutes: float = 10.0
    min_face_w_px: float = MIN_FACE_W_PX


class RealVitalsHook:
    """Callable matching pipeline.VitalsHook. `locked`/`servo_angle`/`mode` are read from the pipeline."""

    def __init__(
        self,
        locked: Callable[[], bool],
        servo_angle: Callable[[], float | None],
        mode: Callable[[], str],
        cfg: VitalsConfig | None = None,
        history: StressHistory | None = None,
    ) -> None:
        self.cfg = cfg or VitalsConfig()
        self._locked, self._servo_angle, self._mode = locked, servo_angle, mode
        self.history = history or StressHistory()
        self.rppg = RppgEstimator()
        self.blink = BlinkTracker()
        self.stress_model = StressModel(self.cfg.baseline_minutes)
        self._last_angle: float | None = None
        self._servo_moved_t = -1e9
        self._centres: deque[tuple[float, float, float]] = deque()  # (t, cx, cy) over MOTION_WINDOW_S
        self._head: deque[tuple[float, float, float]] = deque()  # (t, yaw_deg, pitch proxy deg)
        self._next_stress_t: float | None = None
        self._stress = Stress()
        self._vitals = Vitals()
        self.stable = False

    # -- public
    def calibrate(self) -> None:
        """Restart the stress baseline (POST /calibrate). Keeps the model (score, elevated run); see I-5."""
        self.stress_model.reset_baseline()
        self._stress = self._stress.model_copy(update={"calibrated": self.stress_model.calibrated})

    def __call__(self, t: float, frame: np.ndarray, face: DetectedFace | None) -> VitalsResult:
        if face is None:
            self.stable = False
            self.rppg.push(t, (0.0, 0.0, 0.0), False)
            self._centres.clear()
            return VitalsResult(Vitals(), Stress(calibrated=self.stress_model._calibrated))
        yaw = estimate_yaw_deg(face.landmarks_px)
        width = max(face.bbox[2] - face.bbox[0], 1e-6)
        cx, cy = (face.bbox[0] + face.bbox[2]) / 2, (face.bbox[1] + face.bbox[3]) / 2
        motion = self._track_motion(t, cx, cy, width, yaw)
        self.stable = self._is_stable(t, width, motion)
        rgb = roi_means(frame, face.landmarks_px) if self.stable else None
        self.rppg.push(t, rgb if rgb is not None else (0.0, 0.0, 0.0), self.stable and rgb is not None)
        bs = face.blendshapes
        if bs and (yaw is None or abs(yaw) <= MAX_BLINK_YAW_DEG):
            self.blink.push(t, bs.get("eyeBlinkLeft", 0.0), bs.get("eyeBlinkRight", 0.0))
        bpm, conf = self.rppg.estimate()
        if self._next_stress_t is None or t >= self._next_stress_t:
            self._next_stress_t = t + STRESS_PERIOD_S
            self._update_stress(t, bs, bpm, conf)
        return VitalsResult(self._vitals_now(bpm, conf), self._stress)

    # -- helpers
    def _track_motion(self, t: float, cx: float, cy: float, width: float, yaw: float | None) -> float:
        """Face-centre excursion over the last second, in face widths. Also feeds the head-motion window."""
        self._centres.append((t, cx, cy))
        while self._centres and t - self._centres[0][0] > MOTION_WINDOW_S:
            self._centres.popleft()
        xs, ys = [c[1] for c in self._centres], [c[2] for c in self._centres]
        self._head.append((t, yaw if yaw is not None else 0.0, cy / width * 30.0))
        while self._head and t - self._head[0][0] > HEAD_WINDOW_S:
            self._head.popleft()
        return max(max(xs) - min(xs), max(ys) - min(ys)) / width

    def _is_stable(self, t: float, width: float, motion: float) -> bool:
        ang = self._servo_angle()
        if ang is not None and self._last_angle is not None and abs(ang - self._last_angle) > 1e-3:
            self._servo_moved_t = t
        self._last_angle = ang
        return (
            self._locked()
            and t - self._servo_moved_t >= SERVO_QUIET_S
            and motion <= MAX_MOTION
            and width >= self.cfg.min_face_w_px
            and self._mode() != "privacy"
        )

    def _head_motion(self) -> float | None:
        if len(self._head) < 15:
            return None
        return float(statistics.fmean((statistics.pstdev([h[1] for h in self._head]), statistics.pstdev([h[2] for h in self._head]))))

    def _vitals_now(self, bpm: float | None, conf: float | None) -> Vitals:
        return Vitals(
            heart_rate_bpm=None if bpm is None else round(bpm, 1),
            hr_confidence=None if not conf else round(conf, 2),
            blink_rate_per_min=self.blink.blink_rate_per_min(),
            perclos=self.blink.perclos(),
        )

    def _update_stress(self, t: float, bs: dict[str, float], bpm: float | None, conf: float | None) -> None:
        lip = _avg(bs, "mouthPressLeft", "mouthPressRight")
        roll = _avg(bs, "mouthRollLower")
        feats = StressFeatures(
            brow_furrow=_avg(bs, "browDownLeft", "browDownRight"),
            heart_rate=bpm,
            hr_confidence=conf if bpm is not None else None,
            blink_rate=self.blink.blink_rate_per_min(),
            lip_press=None if lip is None else lip + 0.5 * (roll or 0.0),
            head_motion=self._head_motion(),
            frown=_avg(bs, "mouthFrownLeft", "mouthFrownRight"),
        )
        self._stress = self.stress_model.update(t, feats)
        self.history.add(self._stress.score, bpm)
