"""The batch count, replayed from a supervised run: the first batch on a piece the app doesn't know is
one roll, and the popup now goes from 10 to 1 with one click on the button the game labels "Max".
Also the click test with the jump buttons, the count planner, and the OCR read memo.
"""
from __future__ import annotations

import dataclasses
import json
import os
import random

import numpy as np
import pytest

import simdesk
from simdesk import Step4Sim, load

from gfl2attach import layout as L
from gfl2attach import settings as SETTINGS
from gfl2attach.control import Controller
from gfl2attach.db import Db
from gfl2attach.ocr import Ocr
from gfl2attach.runner import JUMPS, Runner, SUPERVISE_ALL, SUPERVISE_NONE, next_count_click
from gfl2attach.steplog import StepLog


# ---- no game needed --------------------------------------------------------------------------------

def _clicks_to(now: int, target: int):
    out = []
    for _ in range(12):
        if now == target:
            return out
        name, now = next_count_click(now, target)
        out.append(name)
    raise AssertionError("no plan from %s to %s" % (now, target))


def test_count_plan():
    assert _clicks_to(10, 1) == ["popup_to_one"]
    assert _clicks_to(1, 10) == ["popup_to_ten"]
    assert _clicks_to(10, 9) == ["popup_minus"]
    assert _clicks_to(9, 10) == ["popup_plus"]
    assert _clicks_to(10, 3) == ["popup_to_one", "popup_plus", "popup_plus"]
    assert _clicks_to(2, 10) == ["popup_to_ten"]
    assert _clicks_to(10, 5) == ["popup_minus"] * 5          # 5 steps, or a jump plus 4: steps win a tie
    for a in range(1, 11):
        for b in range(1, 11):
            if a != b:
                assert len(_clicks_to(a, b)) <= min(abs(a - b), 1 + (b - 1), 1 + (10 - b))
    with pytest.raises(ValueError):
        next_count_click(4, 4)
    with pytest.raises(ValueError):
        next_count_click(0, 4)


class _FakeReader:
    def __init__(self):
        self.calls = 0

    def recognize(self, c, allowlist=None, detail=1):
        self.calls += 1
        return [(None, "n%d" % int(c.sum() % 97), 0.9)]

    def readtext(self, c, detail=1, paragraph=False, allowlist=None):
        self.calls += 1
        return [([[0, 0], [4, 0], [4, 2], [0, 2]], "b", 0.9)]


def test_ocr_reads_each_distinct_crop_once():
    r = _FakeReader()
    ocr = Ocr(reader=r)
    img = np.zeros((40, 40, 3), np.uint8)
    img[5:9, 5:9] = 200
    a = ocr.line(img, (0, 0, 20, 20))
    assert ocr.line(img.copy(), (0, 0, 20, 20)) == a and r.calls == 1        # same pixels: no new read
    assert ocr.line(img, (0, 0, 20, 20), allow="0123") and r.calls == 2      # other options: new read
    img2 = img.copy()
    img2[6, 6] = 10                                                           # one pixel changed: new read
    ocr.line(img2, (0, 0, 20, 20))
    assert r.calls == 3
    ocr.line(img, (20, 20, 40, 40))                                          # other place: new read
    assert r.calls == 4
    b1 = ocr.boxes(img, (10, 10, 30, 30))
    b2 = ocr.boxes(img, (10, 10, 30, 30))
    assert b1 == b2 and r.calls == 5 and b1[0].x0 == 10                     # client coordinates kept
    b2.clear()
    assert ocr.boxes(img, (10, 10, 30, 30)) == b1                            # callers can't spoil the memo
    assert (ocr.memo_hits, ocr.memo_misses) == (3, 5)


def test_ocr_memo_is_bounded():
    ocr = Ocr(reader=_FakeReader())
    ocr.MEMO_SIZE = 10
    img = np.zeros((10, 400, 3), np.uint8)
    for x in range(30):
        img[0, x] = x + 1
        ocr.line(img, (0, 0, 400, 10))
    assert len(ocr._memo) == 10


# ---- the supervised run, replayed ------------------------------------------------------------------

HAVE = simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "s4_popup1"))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")

PIECE, SLOT = "[AR] Red Dot Device", "AR Underbarrel"


def make_runner(tmp_path, desk, ocr, db=None):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    s = dataclasses.replace(s, watch_interval=0.0)
    log = StepLog(str(tmp_path / "runs"), "test")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0))
    return Runner(ctrl, s, log, db=db), log


def log_text(log) -> str:
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        return f.read()


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("supervise", [SUPERVISE_NONE, SUPERVISE_ALL])
def test_first_batch_is_one_roll_set_with_one_click(tmp_path, ocr, supervise):
    desk = Step4Sim()
    db = Db(str(tmp_path / "a.sqlite"))
    run, log = make_runner(tmp_path, desk, ocr, db)
    asks = []

    def on_step(kind, msg):
        if kind == "ask":
            asks.append(msg)
            run.ctrl.press_go()

    log.kind_listeners.append(on_step)
    out = run.calibrate(supervise, max_batches=1)
    log.close(out)
    text = log_text(log)
    assert out.startswith("did 1 batch"), out + "\n" + text
    assert desk.misclicks == [], text
    assert desk.clicks == ["batch", "to_one", "start", "restore"], desk.clicks
    if supervise == SUPERVISE_ALL:
        assert len(asks) == 2, asks
        assert "Start a batch of 1 on [AR] Red Dot Device (20,000 gold)?" in asks[0]
        assert asks[1].startswith("Decision: Restore, keeping ATK/CR/ATK% 170/110/150.")
        assert "the app does it" in asks[1]
    else:
        assert asks == []
    assert "learned the piece's state: base Attack +17, Crit Rate +4.0%, Attack Boost +3.8%" in text
    assert "result list (1 entry): #1 270%" in text
    assert "panel after Restore" in text and "183,987" in text
    row = db.pieces()[0]
    assert (row["name"], row["slot"]) == (PIECE, SLOT)
    assert json.loads(row["bases"]) == {"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}
    assert json.loads(row["boosts"]) == {"Attack": 170, "Crit Rate": 110, "Attack Boost": 150}
    assert row["rolls_used"] == 1 and row["status"] == "working"
    b = db.con.execute("SELECT * FROM batches").fetchall()
    assert len(b) == 1 and (b[0]["decision"], b[0]["made"], b[0]["requested"]) == ("restore", 1, 1)
    assert run.gold_expected == 39464617 - 20000


@pytest.mark.slow
@needs_frames
def test_click_test_uses_every_count_button(tmp_path, ocr):
    desk = Step4Sim()
    run, log = make_runner(tmp_path, desk, ocr)
    out = run.click_test()
    log.close(out)
    assert out.startswith("click test passed (6 clicks)"), out + "\n" + log_text(log)
    assert desk.clicks == ["batch", "minus", "plus", "to_one", "to_ten", "cancel"], desk.clicks
    assert desk.misclicks == [] and desk.state == "calib"


@pytest.mark.slow
@needs_frames
def test_jump_buttons_are_refused_when_grayed_out(tmp_path, ocr):
    run, log = make_runner(tmp_path, Step4Sim(), ocr)
    log.close()
    to_one, to_ten = run._jump_check("popup_to_one"), run._jump_check("popup_to_ten")
    at10, at1, at5 = load("app", "s4_popup10"), load("app", "s4_popup1"), load("app", "s4_popup5")
    assert to_one(at10) is None and to_ten(at1) is None
    assert to_one(at5) is None and to_ten(at5) is None
    assert "grayed out" in to_one(at1) and "grayed out" in to_ten(at10)
    # on another screen the label isn't there
    assert "reads" in to_one(load("app", "s4_calib"))
    assert set(JUMPS) == {"popup_to_one", "popup_to_ten"}
    assert JUMPS["popup_to_one"][0] == L.BP_TO_ONE_RECT
