"""Shared test setup: one EasyOCR reader per test session, with a cache.

EasyOCR on a CPU takes ~0.1-1 s per read, and the simulated game shows the same frames again and
again, so reads are cached by the exact pixels of the crop (same pixels in, same text out). The
cache is kept in a file between runs (GFL2_OCR_CACHE, default tests/.ocr_cache.pkl).
"""
from __future__ import annotations

import hashlib
import os
import pickle
import threading

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_PATH = os.environ.get("GFL2_OCR_CACHE", os.path.join(HERE, ".ocr_cache.pkl"))


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: needs EasyOCR and recorded game frames")


class CachedOcr:
    def __init__(self, inner, cache=None):
        self.inner = inner
        self.cache = cache if cache is not None else {}
        self.hits = 0
        self.misses = 0
        self._lock = threading.Lock()

    def _key(self, kind, img, rect, allow, scale):
        from gfl2attach.vision import crop
        c = crop(img, rect)
        h = hashlib.blake2b(c.tobytes(), digest_size=16).hexdigest()
        return (kind, h, c.shape, tuple(int(v) for v in rect), allow, scale)

    def _get(self, kind, fn, img, rect, allow, scale):
        k = self._key(kind, img, rect, allow, scale)
        with self._lock:
            if k in self.cache:
                self.hits += 1
                return self.cache[k]
        val = fn(img, rect, allow=allow, scale=scale)
        with self._lock:
            self.misses += 1
            self.cache[k] = val
        return val

    def line(self, img, rect, allow=None, scale=1):
        return self._get("line", self.inner.line, img, rect, allow, scale)

    def boxes(self, img, rect, allow=None, scale=1):
        return list(self._get("boxes", self.inner.boxes, img, rect, allow, scale))


@pytest.fixture(scope="session")
def ocr():
    try:
        import easyocr  # noqa: F401
    except ImportError:
        pytest.skip("easyocr not installed")
    import warnings
    warnings.filterwarnings("ignore")
    from gfl2attach.ocr import Ocr
    cache = {}
    if os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, "rb") as f:
                cache = pickle.load(f)
        except Exception:
            cache = {}
    c = CachedOcr(Ocr(gpu=False), cache)
    yield c
    try:
        with open(CACHE_PATH, "wb") as f:
            pickle.dump(c.cache, f)
    except Exception:
        pass
