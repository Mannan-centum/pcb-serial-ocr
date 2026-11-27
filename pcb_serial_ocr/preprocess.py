"""Image preparation: locate the board on the plain background and crop to it.

The camera sits at a fixed height but boards differ in size, so a board can
fill the frame or be a small patch in it. Cropping to the board before OCR
keeps small silkscreen text at full camera resolution instead of letting the
detector downscale the whole 4K frame.
"""
from __future__ import annotations

import cv2
import numpy as np


def find_board_roi(img: np.ndarray, margin_frac: float = 0.04, min_area_frac: float = 0.005):
    """Return (x, y, w, h) of the board(s) against a light, low-saturation background, or None."""
    h, w = img.shape[:2]
    scale = 960.0 / max(h, w)
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    sat, val = hsv[..., 1], hsv[..., 2]
    # board = saturated (green/red/brown) or dark; background = bright and grey
    mask = ((sat > 60) | (val < 110)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = min_area_frac * small.shape[0] * small.shape[1]
    boxes = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) >= min_area]
    if not boxes:
        return None
    # union of all significant blobs (a rigid-flex board is several pieces)
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes); y1 = max(b[1] + b[3] for b in boxes)
    x0, y0, x1, y1 = (int(v / scale) for v in (x0, y0, x1, y1))
    m = int(margin_frac * max(w, h))
    x0, y0 = max(0, x0 - m), max(0, y0 - m)
    x1, y1 = min(w, x1 + m), min(h, y1 + m)
    if (x1 - x0) * (y1 - y0) > 0.9 * w * h:
        return None  # board fills the frame; cropping gains nothing
    return x0, y0, x1 - x0, y1 - y0


def rotate(img: np.ndarray, quarter_turns: int) -> np.ndarray:
    k = quarter_turns % 4
    if k == 0:
        return img
    return cv2.rotate(img, {1: cv2.ROTATE_90_CLOCKWISE, 2: cv2.ROTATE_180,
                            3: cv2.ROTATE_90_COUNTERCLOCKWISE}[k])


def unrotate_points(pts: np.ndarray, quarter_turns: int, orig_w: int, orig_h: int) -> np.ndarray:
    """Map points from an image rotated by `rotate(img, k)` back to the original image."""
    k = quarter_turns % 4
    x, y = pts[:, 0], pts[:, 1]
    if k == 0:
        return pts
    if k == 1:   # rotated CW: (x', y') = (H-1-y, x)
        return np.stack([y, orig_h - 1 - x], axis=1)
    if k == 2:
        return np.stack([orig_w - 1 - x, orig_h - 1 - y], axis=1)
    return np.stack([orig_w - 1 - y, x], axis=1)  # CCW
