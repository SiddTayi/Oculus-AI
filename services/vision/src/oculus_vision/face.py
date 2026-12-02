"""Face detection behind a Protocol. The MediaPipe FaceLandmarker is the real implementation."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

log = logging.getLogger(__name__)

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)


@dataclass
class DetectedFace:
    landmarks_px: np.ndarray  # (N, 2) pixel coords
    blendshapes: dict[str, float] = field(default_factory=dict)
    bbox: tuple[float, float, float, float] = (0, 0, 0, 0)  # x0, y0, x1, y1 in px

    @property
    def center_x(self) -> float:
        return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def area(self) -> float:
        return max(0.0, self.bbox[2] - self.bbox[0]) * max(0.0, self.bbox[3] - self.bbox[1])


@runtime_checkable
class FaceDetector(Protocol):
    def detect(self, frame_bgr: np.ndarray, t: float) -> list[DetectedFace]: ...


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def pick_primary(
    faces: list[DetectedFace], prev_bbox: tuple[float, float, float, float] | None = None
) -> DetectedFace | None:
    """Largest face, but keep the previous primary if a candidate overlaps it (IoU > 0.3)."""
    if not faces:
        return None
    if prev_bbox is not None:
        sticky = [f for f in faces if iou(f.bbox, prev_bbox) > 0.3]
        if sticky:
            return max(sticky, key=lambda f: iou(f.bbox, prev_bbox))
    return max(faces, key=lambda f: f.area)


def ensure_model(path: Path, url: str = MODEL_URL) -> Path:
    if path.exists() and path.stat().st_size > 0:
        return path
    import httpx

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    log.info("downloading face landmarker model to %s", path)
    with httpx.stream("GET", url, follow_redirects=True, timeout=60) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    tmp.replace(path)
    return path


class MediaPipeDetector:
    """MediaPipe Tasks FaceLandmarker, VIDEO mode. The model loads lazily on first detect()
    (so the API starts instantly); on failure it logs and retries after `retry_s`."""

    def __init__(self, model_path: Path, max_faces: int = 3, retry_s: float = 30.0):
        self._path, self._max, self._retry = model_path, max_faces, retry_s
        self._lm = None
        self._last_ms = -1
        self._next_try = 0.0

    @property
    def loaded(self) -> bool:
        return self._lm is not None

    def _load(self) -> bool:
        if self._lm is not None:
            return True
        if time.monotonic() < self._next_try:
            return False
        try:
            from mediapipe.tasks.python import BaseOptions, vision

            ensure_model(self._path)
            opts = vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(self._path)),
                running_mode=vision.RunningMode.VIDEO,
                num_faces=self._max,
                output_face_blendshapes=True,
            )
            self._lm = vision.FaceLandmarker.create_from_options(opts)
            log.info("face landmarker ready")
        except Exception as e:
            log.warning("face landmarker unavailable (%s); retrying in %.0fs", e, self._retry)
            self._next_try = time.monotonic() + self._retry
            return False
        return True

    def detect(self, frame_bgr: np.ndarray, t: float) -> list[DetectedFace]:
        if not self._load():
            return []
        import cv2
        import mediapipe as mp

        h, w = frame_bgr.shape[:2]
        rgb = np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        ts = max(int(t * 1000), self._last_ms + 1)
        self._last_ms = ts
        res = self._lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
        faces: list[DetectedFace] = []
        for i, lms in enumerate(res.face_landmarks):
            pts = np.array([(p.x * w, p.y * h) for p in lms], dtype=np.float32)
            bs = {c.category_name: float(c.score) for c in res.face_blendshapes[i]} if res.face_blendshapes else {}
            bbox = (float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max()))
            faces.append(DetectedFace(pts, bs, bbox))
        return faces


class MockDetector:
    """Reports the face drawn by MockSource, so the mock pipeline exercises tracking end to end."""

    def __init__(self, source):
        self._src = source

    def detect(self, frame_bgr: np.ndarray, t: float) -> list[DetectedFace]:
        b = self._src.face_bbox
        if b is None:
            return []
        pts = np.array([[(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]], dtype=np.float32)
        return [DetectedFace(pts, {}, tuple(float(x) for x in b))]
