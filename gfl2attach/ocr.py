"""EasyOCR wrapper. One Reader for the whole run (loading it takes a few seconds).

Reads are remembered by the exact pixels of the crop: the same pixels always give the same text, and
the app re-checks unchanged screens all the time (before and after each mouse move, two matching
reads in a row, identical stat labels across rows), so most checks cost a hash instead of an OCR call.
"""
from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from .vision import Rect, crop

DIGITS = "0123456789"


@dataclass(frozen=True)
class Box:
    text: str
    conf: float
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2.0


class Ocr:
    MEMO_SIZE = 4000                     # remembered reads (a few hundred bytes each)

    def __init__(self, gpu: Optional[bool] = None, model_dir: Optional[str] = None, reader=None):
        if reader is None:
            import easyocr  # imported here so the pure modules and tests don't need it
            if gpu is None:
                try:
                    import torch
                    gpu = bool(torch.cuda.is_available())
                except Exception:
                    gpu = False
            kw = {"gpu": gpu, "verbose": False}
            if model_dir:
                kw["model_storage_directory"] = model_dir
            reader = easyocr.Reader(["en"], **kw)
        self.gpu = bool(gpu)
        self._reader = reader
        self._lock = threading.Lock()
        self._memo: "OrderedDict[tuple, object]" = OrderedDict()
        self.memo_hits = 0
        self.memo_misses = 0

    @staticmethod
    def _scaled(c: np.ndarray, scale: int) -> np.ndarray:
        if scale != 1 and c.size:
            import cv2
            c = cv2.resize(c, (c.shape[1] * scale, c.shape[0] * scale), interpolation=cv2.INTER_CUBIC)
        return np.ascontiguousarray(c)

    @staticmethod
    def _key(kind: str, c: np.ndarray, allow: Optional[str], scale: int) -> tuple:
        """Key by pixel content only (not screen position), so identical labels, values and buttons across
        different rows or scroll offsets reuse the same cached read."""
        h = hashlib.blake2b(np.ascontiguousarray(c).tobytes(), digest_size=16).digest()
        return (kind, h, c.shape, allow, scale)

    def _remembered(self, key: tuple):
        with self._lock:
            val = self._memo.get(key)
            if val is not None:
                self._memo.move_to_end(key)
                self.memo_hits += 1
            return val

    def _remember(self, key: tuple, val) -> None:
        with self._lock:
            self.memo_misses += 1
            self._memo[key] = val
            while len(self._memo) > self.MEMO_SIZE:
                self._memo.popitem(last=False)

    def line(self, img: np.ndarray, rect: Rect, allow: Optional[str] = None, scale: int = 1) -> Tuple[str, float]:
        """Read rect as one line of text (no detection step). Returns (text, confidence)."""
        raw = crop(img, rect)
        if raw.size == 0:
            return "", 0.0
        key = self._key("line", raw, allow, scale)
        hit = self._remembered(key)
        if hit is not None:
            return hit
        c = self._scaled(raw, scale)
        with self._lock:
            res = self._reader.recognize(c, allowlist=allow, detail=1)
        out = ("", 0.0)
        if res:
            out = (" ".join(r[1] for r in res).strip(), min(float(r[2]) for r in res))
        self._remember(key, out)
        return out

    def boxes(self, img: np.ndarray, rect: Rect, allow: Optional[str] = None, scale: int = 1) -> List[Box]:
        """Detect and read every text box in rect. Coordinates come back in client space."""
        raw = crop(img, rect)
        if raw.size == 0:
            return []
        key = self._key("boxes", raw, allow, scale)
        hit = self._remembered(key)
        ox, oy = max(0, int(rect[0])), max(0, int(rect[1]))
        if hit is not None:
            return [Box(b.text, b.conf, b.x0 + ox, b.y0 + oy, b.x1 + ox, b.y1 + oy) for b in hit]
        c = self._scaled(raw, scale)
        with self._lock:
            res = self._reader.readtext(c, detail=1, paragraph=False, allowlist=allow)
        rel = []
        for pts, text, conf in res:
            xs = [p[0] / scale for p in pts]
            ys = [p[1] / scale for p in pts]
            rel.append(Box(str(text).strip(), float(conf), int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))))
        rel.sort(key=lambda b: (round(b.cy / 8), b.x0))
        self._remember(key, tuple(rel))
        return [Box(b.text, b.conf, b.x0 + ox, b.y0 + oy, b.x1 + ox, b.y1 + oy) for b in rel]