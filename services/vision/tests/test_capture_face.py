import time

import numpy as np
import pytest

from oculus_vision.capture import MockSource, make_source, OpenCVSource
from oculus_vision.config import Settings
from oculus_vision.face import DetectedFace, MediaPipeDetector, MockDetector, iou, pick_primary
from oculus_vision.main import make_servo
from oculus_vision.servo import NullServo
from oculus_vision.servo_link import ServoLink


def f(x0, x1):
    return DetectedFace(np.zeros((1, 2), np.float32), {}, (x0, 0, x1, 100))


def test_mock_source_keeps_latest_frame_only():
    s = MockSource(160, 120, 100)
    assert s.latest() is None and not s.camera_ok
    s.start()
    time.sleep(0.3)
    fr = s.latest()
    assert fr is not None and fr.image.shape == (120, 160, 3) and s.camera_ok
    dets = MockDetector(s).detect(fr.image, fr.t)
    assert len(dets) == 1
    s.stop()


def test_make_source_kinds():
    assert isinstance(make_source("mock", 64, 48, 10), MockSource)
    assert isinstance(make_source("0", 64, 48, 10), OpenCVSource)
    assert isinstance(make_source("clip.mp4", 64, 48, 10), OpenCVSource)


def test_missing_camera_degrades():
    s = OpenCVSource("/nonexistent/video.mp4", 64, 48, 10)
    s.start()
    time.sleep(0.2)
    assert s.latest() is None and not s.camera_ok
    s.stop()


def test_pick_primary_largest_and_sticky():
    big, small = f(0, 100), f(200, 240)
    assert pick_primary([small, big]) is big
    assert pick_primary([]) is None
    # previous primary was the small one: stay on it even though another is bigger
    assert pick_primary([big, small], prev_bbox=small.bbox) is small
    assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0


def test_make_servo_none_and_serial():
    assert isinstance(make_servo(Settings(_env_file=None, servo="none")), NullServo)
    s = make_servo(Settings(_env_file=None, servo="serial", serial_port="/dev/nope"))
    try:
        assert isinstance(s, ServoLink)  # non-blocking; keeps retrying in the background
        assert s.connected is False
    finally:
        s.close()


def test_make_servo_fallback_to_null_when_servolink_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no serial")

    monkeypatch.setattr("oculus_vision.servo_link.ServoLink", boom)
    s = make_servo(Settings(_env_file=None, servo="serial", serial_port="/dev/nope"))
    assert isinstance(s, NullServo)


def test_detector_survives_missing_model(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr("oculus_vision.face.ensure_model", boom)
    d = MediaPipeDetector(tmp_path / "m.task")
    assert d.detect(np.zeros((48, 64, 3), np.uint8), 0.0) == [] and not d.loaded


@pytest.mark.network
def test_real_mediapipe_loads_and_runs_blank_frame(tmp_path):
    d = MediaPipeDetector(tmp_path / "face_landmarker.task")
    assert d.detect(np.zeros((480, 640, 3), np.uint8), 0.0) == [] and d.loaded
