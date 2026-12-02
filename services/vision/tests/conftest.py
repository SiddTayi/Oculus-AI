import numpy as np
import pytest

from oculus_vision.capture import Frame
from oculus_vision.face import DetectedFace


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class FakeSource:
    """Holds one settable frame."""

    def __init__(self, w: int = 640, h: int = 480):
        self.w, self.h, self._seq, self._frame = w, h, 0, None
        self.ok = True

    def push(self, t: float = 0.0, image=None) -> None:
        self._seq += 1
        img = image if image is not None else np.zeros((self.h, self.w, 3), np.uint8)
        self._frame = Frame(img, t, self._seq)

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def latest(self):
        return self._frame

    @property
    def camera_ok(self) -> bool:
        return self.ok and self._frame is not None


class FakeDetector:
    def __init__(self):
        self.faces: list[DetectedFace] = []

    def detect(self, frame_bgr, t):
        return self.faces


def face_at(cx: float, w: float = 100, blend: dict | None = None) -> DetectedFace:
    return DetectedFace(np.array([[cx, 240.0]], np.float32), blend or {}, (cx - w / 2, 190, cx + w / 2, 290))


@pytest.fixture
def clock():
    return FakeClock()
