"""Small pixel helpers. Images are numpy arrays in BGR order (OpenCV), 1080 x 1920 x 3, uint8."""
from __future__ import annotations

from typing import Optional, Tuple

import numpy as np

Rect = Tuple[int, int, int, int]  # x0, y0, x1, y1 (x1, y1 exclusive), client coordinates


def crop(img: np.ndarray, rect: Rect) -> np.ndarray:
    x0, y0, x1, y1 = rect
    h, w = img.shape[:2]
    x0, x1 = max(0, x0), min(w, x1)
    y0, y1 = max(0, y0), min(h, y1)
    return img[y0:y1, x0:x1]


def mean_bgr(img: np.ndarray, rect: Rect) -> Tuple[float, float, float]:
    c = crop(img, rect).reshape(-1, 3).astype(np.float32)
    m = c.mean(axis=0)
    return float(m[0]), float(m[1]), float(m[2])


def brightness(img: np.ndarray, rect: Rect) -> float:
    return float(crop(img, rect).astype(np.float32).mean())


def box_around(x: int, y: int, half: int) -> Rect:
    return (x - half, y - half, x + half + 1, y + half + 1)


def checkbox_state(img: np.ndarray, x: int, y: int, half: int = 11) -> str:
    """'on' (orange box), 'off' (gray or white box) or 'unknown'.

    Batch popup and result list: an unchecked box is light gray/white with a gray check
    (about BGR 178,177,176); a checked box is orange (about BGR 82,138,238).
    """
    b, g, r = mean_bgr(img, box_around(x, y, half))
    if r > 180 and r - b > 90 and 90 <= g <= 190:
        return "on"
    if min(b, g, r) > 130 and max(b, g, r) - min(b, g, r) < 35:
        return "off"
    return "unknown"


def text_color(img: np.ndarray, rect: Rect, min_value: int = 120) -> Optional[str]:
    """Dominant color of the bright (text) pixels in rect: 'green', 'red', 'orange', 'white', or None.

    The result list colors the totals and new values green (up), red (down) or white (equal).
    """
    c = crop(img, rect).reshape(-1, 3).astype(np.int32)
    if c.size == 0:
        return None
    mx_all = c.max(axis=1)
    px = c[mx_all >= min_value]
    if len(px) < 12:
        return None
    b, g, r = px[:, 0], px[:, 1], px[:, 2]
    mx = px.max(axis=1)
    green = (g > r + 40) & (g > b + 10)
    red = (r > g + 70) & (r > b + 70) & (g < 120)
    orange = (r > g + 50) & (g >= 90) & (r > b + 100)
    white = (np.abs(r - g) < 30) & (np.abs(g - b) < 30) & (mx >= 170)
    counts = {"green": int(green.sum()), "red": int(red.sum()), "orange": int(orange.sum()), "white": int(white.sum())}
    best = max(counts, key=counts.get)
    total = sum(counts.values())
    if total == 0 or counts[best] < 0.6 * total or counts[best] < 10:
        return None
    return best


def ink_bbox(img: np.ndarray, rect: Rect, min_value: int = 120, pad: int = 4) -> Optional[Rect]:
    """Bounding box (client coords) of bright pixels inside rect, padded; None if there are none."""
    c = crop(img, rect)
    if c.size == 0:
        return None
    mask = c.max(axis=2) >= min_value
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    x0, y0 = rect[0], rect[1]
    return (max(rect[0], x0 + int(xs.min()) - pad), max(rect[1], y0 + int(ys.min()) - pad),
            min(rect[2], x0 + int(xs.max()) + 1 + pad), min(rect[3], y0 + int(ys.max()) + 1 + pad))


def dark_bbox(img: np.ndarray, rect: Rect, max_value: int = 110, pad: int = 6) -> Optional[Rect]:
    """Bounding box (client coords) of dark pixels (dark text on a light box) inside rect, padded."""
    c = crop(img, rect)
    if c.size == 0:
        return None
    mask = c.max(axis=2) < max_value
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    x0, y0 = rect[0], rect[1]
    return (max(rect[0], x0 + int(xs.min()) - pad), max(rect[1], y0 + int(ys.min()) - pad),
            min(rect[2], x0 + int(xs.max()) + 1 + pad), min(rect[3], y0 + int(ys.max()) + 1 + pad))


def ink_bbox_right(img: np.ndarray, rect: Rect, min_value: int = 120, max_gap: int = 18, pad: int = 4) -> Optional[Rect]:
    """Bounding box of the right-most group of bright columns in rect (right-aligned values).

    Columns with ink are scanned from the right; the group ends at the first gap wider than
    max_gap pixels, so stray marks further left (bar ends, icons) are left out."""
    c = crop(img, rect)
    if c.size == 0:
        return None
    mask = c.max(axis=2) >= min_value
    cols = np.nonzero(mask.any(axis=0))[0]
    if len(cols) == 0:
        return None
    right = int(cols[-1])
    left = right
    for x in cols[::-1][1:]:
        if left - int(x) > max_gap:
            break
        left = int(x)
    sub = mask[:, left:right + 1]
    rows = np.nonzero(sub.any(axis=1))[0]
    x0, y0 = rect[0], rect[1]
    return (max(rect[0], x0 + left - pad), max(rect[1], y0 + int(rows.min()) - pad),
            min(rect[2], x0 + right + 1 + pad), min(rect[3], y0 + int(rows.max()) + 1 + pad))


def diff(a: np.ndarray, b: np.ndarray, rect: Optional[Rect] = None) -> float:
    """Mean absolute difference between two frames (optionally inside rect), 0-255."""
    if rect is not None:
        a, b = crop(a, rect), crop(b, rect)
    if a.shape != b.shape:
        return 255.0
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


class BlankCapture(RuntimeError):
    """The capture came back all one color: a failed capture, or the game's black frame between screens."""


def is_blank(img: np.ndarray) -> bool:
    """True for an all-black or single-color frame (a failed capture)."""
    small = img[::16, ::16]
    return float(small.std()) < 3.0
