"""The step log: every read, decision, click and problem, with a screenshot for the important ones.

One folder per run, e.g. runs/2026-12-05_01-30-12_watch/:
  log.txt       one line per step: local time (to line up with the OBS recording), seconds since
                the start, kind, message
  steps.jsonl   the same steps with all their data, one JSON object per line
  entries.csv   every result-list entry the app read (for the odds check later)
  shots/        NNNNN_kind.jpg screenshots (PNG for problems, so the exact pixels can be re-read)
"""
from __future__ import annotations

import csv
import datetime as _dt
import json
import os
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional

import numpy as np


def _local_stamp(t: float) -> str:
    d = _dt.datetime.fromtimestamp(t)
    return d.strftime("%H:%M:%S.") + "%03d" % (d.microsecond // 1000)


class StepLog:
    def __init__(self, root: str, mode: str, save_shots: bool = True, jpeg_quality: int = 90):
        stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        self.dir = os.path.join(root, "%s_%s" % (stamp, mode))
        os.makedirs(os.path.join(self.dir, "shots"), exist_ok=True)
        self.mode = mode
        self.save_shots = save_shots
        self.jpeg_quality = jpeg_quality
        self.t0 = time.time()
        self.n = 0
        self._lock = threading.Lock()
        self._jsonl = open(os.path.join(self.dir, "steps.jsonl"), "a", encoding="utf-8")
        self._txt = open(os.path.join(self.dir, "log.txt"), "a", encoding="utf-8")
        self._csv_f = open(os.path.join(self.dir, "entries.csv"), "a", newline="", encoding="utf-8")
        self._csv = csv.writer(self._csv_f)
        self._csv.writerow(["time", "batch", "piece", "rank", "total", "stat", "kept", "new", "new_color", "total_color"])
        self.listeners: List[Callable[[str], None]] = []            # get each formatted log line
        self.kind_listeners: List[Callable[[str, str], None]] = []  # get (kind, message) of each step
        self.step("start", "run started (%s); log folder %s; wall clock %s" % (
            mode, self.dir, _dt.datetime.fromtimestamp(self.t0).strftime("%Y-%m-%d %H:%M:%S")))

    def _shot(self, n: int, kind: str, img: np.ndarray, png: bool) -> Optional[str]:
        import cv2
        name = "%05d_%s.%s" % (n, kind, "png" if png else "jpg")
        path = os.path.join(self.dir, "shots", name)
        try:
            if png:
                ok = cv2.imwrite(path, img)
            else:
                ok = cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
            return name if ok else None
        except Exception:
            return None

    def step(self, kind: str, msg: str, img: Optional[np.ndarray] = None, png: bool = False, **data) -> int:
        """Log one step. `img` (a frame) is saved as a screenshot when given."""
        with self._lock:
            self.n += 1
            n = self.n
            now = time.time()
            rec: Dict = {"n": n, "time": _local_stamp(now), "t": round(now - self.t0, 3), "kind": kind, "msg": msg}
            if img is not None and (self.save_shots or png):
                shot = self._shot(n, kind, img, png)
                if shot:
                    rec["shot"] = shot
            if data:
                rec["data"] = data
            self._jsonl.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
            self._jsonl.flush()
            line = "%s +%7.2fs  %-8s %s%s" % (rec["time"], rec["t"], kind, msg,
                                              ("   [%s]" % rec["shot"]) if "shot" in rec else "")
            self._txt.write(line + "\n")
            self._txt.flush()
        for fn in list(self.listeners):
            try:
                fn(line)
            except Exception:
                pass
        for fn in list(self.kind_listeners):
            try:
                fn(kind, msg)
            except Exception:
                pass
        return n

    def entries(self, batch: str, piece: str, entries: Iterable) -> None:
        """Write result-list entries (engine.Entry) to entries.csv."""
        with self._lock:
            now = _local_stamp(time.time())
            for e in entries:
                for s in sorted(e.new):
                    self._csv.writerow([now, batch, piece, e.rank, e.total_shown, s, e.kept.get(s), e.new[s],
                                        (e.new_colors or {}).get(s), e.total_color])
            self._csv_f.flush()

    def close(self, outcome: str = "") -> None:
        self.step("end", "run ended: %s" % (outcome or "done"))
        with self._lock:
            for f in (self._jsonl, self._txt, self._csv_f):
                try:
                    f.close()
                except Exception:
                    pass
