"""Drive the real app window against the simulated game (clip 4 frames) and save screenshots.

Development only (needs the recorded frames and the OCR cache from the tests). On Linux run it
under Xvfb:  xvfb-run -s "-screen 0 1600x1000x24" python tools/gui_smoke.py OUTDIR
"""
import dataclasses
import os
import pickle
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tkinter as tk  # noqa: E402

from conftest import CACHE_PATH, CachedOcr  # noqa: E402
import simdesk  # noqa: E402
from simdesk import SimDesktop  # noqa: E402

from gfl2attach import settings as SETTINGS  # noqa: E402
from gfl2attach.db import Db  # noqa: E402
from gfl2attach.gui import App  # noqa: E402


class NoOcr:
    gpu = False

    def line(self, *a, **k):
        raise AssertionError("OCR cache miss (run the tests once first)")

    boxes = line


def shot(root, path):
    from PIL import ImageGrab
    root.update()
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(path)


def main(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp()
    s = SETTINGS.load(os.path.join(tmp, "settings.ini"))
    s = dataclasses.replace(s, pace_min=0.0, pace_max=0.0)
    db = Db(s.db_path)
    db.save_piece(None, simdesk.SIM_PIECE, simdesk.SIM_SLOT, simdesk.SIM_STATS, False, simdesk.SIM_BASES,
                  simdesk.SIM_BOOSTS, 0, "working")
    with open(CACHE_PATH, "rb") as f:
        ocr = CachedOcr(NoOcr(), pickle.load(f))
    desk = SimDesktop()
    root = tk.Tk()
    root.geometry("860x900+20+20")
    app = App(root, s, lambda: desk, lambda: ocr, db)
    t0 = time.time()
    while app.ocr is None and time.time() - t0 < 10:
        root.update()
        time.sleep(0.05)
    shot(root, os.path.join(out_dir, "1_idle.png"))
    app.v_sup.set(2)
    app.v_batches.set("1")
    app.start("calibrate")
    asks, shots = 0, 0
    t0 = time.time()
    while time.time() - t0 < 120:
        root.update()
        if app.v_ask.get():
            asks += 1
            if shots < 2:
                shots += 1
                shot(root, os.path.join(out_dir, "2_ask_%d.png" % shots))
            app.go()
            while app.v_ask.get() and time.time() - t0 < 120:
                root.update()
                time.sleep(0.02)
        if app.worker is None and app.last_outcome:
            break
        time.sleep(0.02)
    shot(root, os.path.join(out_dir, "3_done.png"))
    app.nb.select(1)
    shot(root, os.path.join(out_dir, "4_log.png"))
    app.nb.select(2)
    shot(root, os.path.join(out_dir, "5_attachments.png"))
    print("outcome:", app.last_outcome)
    print("asks:", asks, "clicks:", [k for k, _ in desk.clicks], "misclicks:", desk.misclicks)
    print("ocr cache hits/misses:", ocr.hits, ocr.misses)
    ok = app.last_outcome.startswith("did 1 batch") and not desk.misclicks and asks == 2
    root.destroy()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "gui_shots"))
