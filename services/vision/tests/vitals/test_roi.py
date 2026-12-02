import numpy as np

from oculus_vision.vitals.roi import FOREHEAD, LEFT_CHEEK, RIGHT_CHEEK, roi_means


def make_landmarks(frame_w=320, frame_h=240):
    lm = np.full((478, 2), [frame_w / 2, frame_h / 2], dtype=float)
    boxes = {
        FOREHEAD: (120, 20, 200, 60),
        LEFT_CHEEK: (60, 120, 120, 170),
        RIGHT_CHEEK: (200, 120, 260, 170),
    }
    for idx, (x0, y0, x1, y1) in boxes.items():
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        for j, i in enumerate(idx):
            lm[i] = corners[j % 4]
    return lm, boxes


def test_known_means():
    lm, boxes = make_landmarks()
    frame = np.zeros((240, 320, 3), np.uint8)
    frame[:] = (50, 60, 70)  # BGR background
    for x0, y0, x1, y1 in boxes.values():
        frame[y0 : y1 + 1, x0 : x1 + 1] = (30, 120, 200)  # BGR -> RGB (200,120,30)
    r, g, b = roi_means(frame, lm)
    assert (round(r), round(g), round(b)) == (200, 120, 30)


def test_out_of_frame_returns_none():
    lm, _ = make_landmarks()
    assert roi_means(np.zeros((240, 320, 3), np.uint8), lm + 1000) is None


def test_partially_out_skips_that_roi():
    lm, boxes = make_landmarks()
    frame = np.zeros((240, 320, 3), np.uint8)
    frame[:] = (0, 255, 0)
    for i in set(FOREHEAD):
        lm[i] = (-10, -10)  # forehead off-frame
    r, g, b = roi_means(frame, lm)
    assert (r, g, b) == (0.0, 255.0, 0.0)


def test_too_small_roi_is_skipped():
    lm, _ = make_landmarks()
    for idx in (FOREHEAD, LEFT_CHEEK, RIGHT_CHEEK):
        for i in idx:
            lm[i] = (100, 100)
    assert roi_means(np.zeros((240, 320, 3), np.uint8), lm) is None


def test_bad_inputs():
    assert roi_means(np.zeros((10, 10, 3), np.uint8), np.zeros((5, 2))) is None
