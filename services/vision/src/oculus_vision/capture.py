"""Frame sources. Each keeps only the latest frame in memory; nothing is written to disk."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Frame:
    image: np.ndarray  # BGR
    t: float  # time.monotonic() at read
    seq: int


@runtime_checkable
class FrameSource(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def latest(self) -> Frame | None: ...
    @property
    def camera_ok(self) -> bool: ...  # a frame arrived within the last 2 s


class _ThreadedSource:
    """Runs `_read()` in a thread and keeps the newest frame. Subclasses implement `_read`/`_open`."""

    def __init__(self, fps: float = 30.0):
        self._period = 1.0 / max(fps, 1.0)
        self._frame: Frame | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0

    def _open(self) -> bool:
        return True

    def _read(self) -> np.ndarray | None:
        raise NotImplementedError

    def _close(self) -> None: ...

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._close()

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                opened = self._open()
            except Exception:
                log.exception("camera open failed")
                opened = False
            if not opened:
                log.warning("camera unavailable, retrying in %.0fs", backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 10.0)
                continue
            backoff = 1.0
            while not self._stop.is_set():
                started = time.monotonic()
                img = self._read()
                if img is None:
                    log.warning("camera read failed, reopening")
                    self._close()
                    break
                with self._lock:
                    self._seq += 1
                    self._frame = Frame(img, time.monotonic(), self._seq)
                self._stop.wait(max(0.0, self._period - (time.monotonic() - started)))

    def latest(self) -> Frame | None:
        with self._lock:
            return self._frame

    @property
    def camera_ok(self) -> bool:
        f = self.latest()
        return f is not None and time.monotonic() - f.t < 2.0


class OpenCVSource(_ThreadedSource):
    """Webcam by index, or a video file/URL (loops when `loop`)."""

    def __init__(self, source: int | str, width: int, height: int, fps: float, loop: bool = False):
        super().__init__(fps)
        self._src, self._w, self._h, self._loop = source, width, height, loop
        self._cap: cv2.VideoCapture | None = None

    def _open(self) -> bool:
        self._cap = cv2.VideoCapture(self._src)
        if isinstance(self._src, int):
            self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._w)
            self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._h)
        return bool(self._cap.isOpened())

    def _read(self) -> np.ndarray | None:
        assert self._cap is not None
        ok, img = self._cap.read()
        if not ok and self._loop:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, img = self._cap.read()
        return img if ok else None

    def _close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class MockSource(_ThreadedSource):
    """Synthetic frames: a drawn 'face' sweeping left/right. `face_bbox` is its current box."""

    def __init__(self, width: int = 640, height: int = 480, fps: float = 30.0):
        super().__init__(fps)
        self._w, self._h = width, height
        self.face_bbox: tuple[float, float, float, float] | None = None

    def _read(self) -> np.ndarray | None:
        t = time.monotonic()
        cx = self._w / 2 + self._w * 0.3 * np.sin(t * 0.5)
        fw, fh = self._w * 0.18, self._h * 0.3
        img = np.full((self._h, self._w, 3), 40, np.uint8)
        cv2.ellipse(img, (int(cx), self._h // 2), (int(fw / 2), int(fh / 2)), 0, 0, 360, (170, 190, 230), -1)
        cv2.putText(img, "MOCK", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        self.face_bbox = (cx - fw / 2, self._h / 2 - fh / 2, cx + fw / 2, self._h / 2 + fh / 2)
        return img


def make_source(source: str, width: int, height: int, fps: float) -> FrameSource:
    s = source.strip()
    if s.lower() == "mock":
        return MockSource(width, height, fps)
    if s.isdigit():
        return OpenCVSource(int(s), width, height, fps)
    return OpenCVSource(s, width, height, fps, loop=True)
