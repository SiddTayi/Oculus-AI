"""Skin ROI colour extraction for rPPG (frame in, one RGB mean out).

NOT MEDICAL: downstream vitals are webcam estimates, not medical-grade measurements.

MediaPipe FaceMesh landmark indices used (478-landmark model, pixel coordinates):
  forehead    : 67, 109, 10, 338, 297, 334, 296, 336, 9, 107, 66, 105   (above the brows, below the hairline)
  left cheek  : 117, 118, 101, 36, 205, 187, 147, 123                   (below the eye, beside the nose; image-left)
  right cheek : 346, 347, 330, 266, 425, 411, 376, 352                  (mirror of the above; image-right)
Each polygon is rasterised with cv2.fillPoly; the result is the pixel-weighted mean over the union of usable ROIs.
"""
from __future__ import annotations

import cv2
import numpy as np

FOREHEAD = (67, 109, 10, 338, 297, 334, 296, 336, 9, 107, 66, 105)
LEFT_CHEEK = (117, 118, 101, 36, 205, 187, 147, 123)
RIGHT_CHEEK = (346, 347, 330, 266, 425, 411, 376, 352)
ROIS = (FOREHEAD, LEFT_CHEEK, RIGHT_CHEEK)
MIN_ROI_PIXELS = 60


def roi_means(
    frame_bgr: np.ndarray, landmarks_px: np.ndarray
) -> tuple[float, float, float] | None:
    """Mean (R, G, B) over forehead + cheek polygons, or None if no ROI is usable.

    An ROI is skipped when any vertex lies outside the frame or it covers < MIN_ROI_PIXELS pixels.
    """
    if frame_bgr is None or frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        return None
    h, w = frame_bgr.shape[:2]
    pts = np.asarray(landmarks_px, dtype=np.float64)
    if pts.ndim != 2 or pts.shape[1] < 2 or len(pts) <= max(max(r) for r in ROIS):
        return None
    mask = np.zeros((h, w), dtype=np.uint8)
    used = False
    for idx in ROIS:
        poly = pts[list(idx), :2]
        if not np.all(np.isfinite(poly)):
            continue
        if poly[:, 0].min() < 0 or poly[:, 1].min() < 0 or poly[:, 0].max() > w - 1 or poly[:, 1].max() > h - 1:
            continue
        one = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(one, [np.round(poly).astype(np.int32)], 1)
        if int(one.sum()) < MIN_ROI_PIXELS:
            continue
        mask |= one
        used = True
    if not used:
        return None
    b, g, r, _ = cv2.mean(frame_bgr[:, :, :3], mask=mask)
    return float(r), float(g), float(b)
