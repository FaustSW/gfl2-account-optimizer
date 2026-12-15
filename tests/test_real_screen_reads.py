"""Screen reads that once went wrong on a real client, checked against screenshots and recorded frames
of those runs (frames/app):

- the batch count was read as '79' when it showed 9, which stopped the click test and the first
  supervised batch (safely, before anything was spent);
- the crystal tile reads "25/184112" while crystals are picked by hand, which watch mode misread;
- after Restore the game asks "Revert Calibration?" (until "Don't show this again today" is checked).
"""
from __future__ import annotations

import dataclasses
import json
import os
import random

import cv2
import numpy as np
import pytest

import simdesk
from simdesk import ReplayDesktop, SimDesktop, load

from gfl2attach import control as C
from gfl2attach import engine as E
from gfl2attach import layout as L
from gfl2attach import readers as R
from gfl2attach import screens as SC
from gfl2attach import settings as SETTINGS
from gfl2attach.control import Controller
from gfl2attach.db import Db
from gfl2attach.runner import Runner, SUPERVISE_DECISIONS, SUPERVISE_NONE
from gfl2attach.steplog import StepLog

HAVE_APP_FRAMES = os.path.exists(simdesk.frame_path("app", "ct_popup9"))
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not (simdesk.have_frames() and HAVE_APP_FRAMES),
                                 reason="recorded game frames are not available")]

PIECE, SLOT = "[AR] Red Dot Device", "AR Underbarrel"
STATS = ("Attack", "Crit Rate", "Attack Boost")
BASES = {"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}
BOOSTS = {"Attack": 120, "Crit Rate": 110, "Attack Boost": 110}


def make_runner(tmp_path, desk, ocr, db=None, **rules):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    s = dataclasses.replace(s, watch_interval=0.0, rules=dataclasses.replace(s.rules, **rules))
    log = StepLog(str(tmp_path / "runs"), "test")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0))
    return Runner(ctrl, s, log, db=db), log


def log_text(log) -> str:
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        return f.read()


# ---- the batch count ---------------------------------------------------------------------------------

@pytest.mark.parametrize("name,count", [("ct_popup10", 10), ("ct_popup9", 9), ("cal_popup9", 9)])
def test_popup_count_on_real_screens(ocr, name, count):
    img = load("app", name)
    assert R.read_batch_count(img, ocr)[0] == count
    p = R.read_batch_popup(img, ocr)
    assert p.problems == [], p.problems
    assert (p.count, p.cost, p.box_chips, p.box_crystals, p.box_early_stop) == (
        count, count * 20000, "off", "on", "on")
    assert p.gold == 39464617


def _popup_showing(n: int) -> np.ndarray:
    """A real popup with the 9 wiped from the white box and `n` drawn in a bold font instead."""
    img = load("app", "ct_popup9").copy()
    x0, y0, x1, y1 = L.BP_COUNT
    img[y0:y1, x0:x1] = 246
    text = str(n)
    font, scale, thick = cv2.FONT_HERSHEY_DUPLEX, 0.95, 3
    (w, h), _ = cv2.getTextSize(text, font, scale, thick)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    cv2.putText(img, text, (cx - w // 2, cy + h // 2), font, scale, (40, 40, 40), thick, cv2.LINE_AA)
    return img


@pytest.mark.parametrize("n", list(range(1, 11)))
def test_popup_count_every_value(ocr, n):
    assert R.read_batch_count(_popup_showing(n), ocr)[0] == n


def test_count_that_doesnt_fit_the_cost_is_a_problem(ocr):
    img = _popup_showing(7)                      # the cost still says 180,000 (9 rolls)
    p = R.read_batch_popup(img, ocr)
    assert p.count == 7 and any("doesn't fit the cost" in q for q in p.problems), p.problems


# ---- the crystal tile --------------------------------------------------------------------------------

def test_crystal_tile_with_crystals_picked(ocr):
    p1 = R.read_calibration(load("app", "w_cry1"), ocr)
    assert (p1.crystals, p1.crystals_picked) == (184137, 1), p1.summary()
    p25 = R.read_calibration(load("app", "w_cry25"), ocr)
    assert (p25.crystals, p25.crystals_picked) == (184112, 25), p25.summary()
    assert "25 picked by hand" in p25.summary()


def test_calibration_panel_of_the_test_piece(ocr):
    p = R.read_calibration(load("app", "cal_panel"), ocr)
    assert p.problems == [], p.problems
    assert (p.name, p.slot) == (PIECE, SLOT)
    assert p.values == {"Attack": 46, "Crit Rate": 84, "Attack Boost": 95}
    assert (p.crystals, p.crystals_picked, p.material) == (184012, 0, (0, 5000))
    # 170/110/150 = 430% on the bases the app learned from clip 4
    assert E.expected_panel(BASES, {"Attack": 170, "Crit Rate": 110, "Attack Boost": 150}) == p.values


def test_parse_crystals():
    assert R.parse_crystals("184137") == (184137, 0)
    assert R.parse_crystals("25/184112") == (184112, 25)
    assert R.parse_crystals("1/184,137") == (184137, 1)
    assert R.parse_crystals("25/") == (None, 0)
    assert R.parse_crystals("") == (None, 0)


# ---- the Revert Calibration dialog ---------------------------------------------------------------------

def test_revert_dialog_is_recognized(ocr):
    for name in ("obs_revert", "obs_revert_cursor"):
        img = load("app", name)
        assert SC.identify(img, ocr).name == SC.REVERT, name
        assert SC.identify(img, ocr, [SC.SINGLE_RESULT, SC.BATCH_RESULTS]).name == SC.REVERT, name
        assert SC.is_screen(img, ocr, SC.REVERT)[0]
        assert not SC.is_screen(img, ocr, SC.SINGLE_RESULT)[0]
    # still fading in: not clickable yet
    for name in ("w_revert_fading", "obs_revert_early"):
        assert not SC.is_screen(load("app", name), ocr, SC.REVERT)[0], name
    assert SC.identify(load("app", "w_single"), ocr).name == SC.SINGLE_RESULT
    # the other screens are unchanged
    assert SC.identify(load("clip4", "f_027"), ocr).name == SC.BATCH_RESULTS
    assert SC.identify(load("clip4", "f_009"), ocr).name == SC.BATCH_POPUP
    assert SC.identify(load("clip4", "f_004"), ocr).name == SC.CALIB


def test_revert_dialog_click_rules():
    t = C.TARGETS["revert_confirm"]
    assert t.screen == SC.REVERT and t.xy == L.RV_CONFIRM
    for x, y in (L.RV_CLOSE, (796, 648), (900, 648), (753, 758)):
        assert C.deny_reason(SC.REVERT, x, y) is not None, (x, y)
    assert C.deny_reason(SC.REVERT, *L.RV_CONFIRM) is None
    assert SC.REVERT not in C.NO_INPUT_SCREENS


def _known_db(tmp_path) -> Db:
    """The piece the simulated game plays (simdesk.SimDesktop), known to the app."""
    db = Db(str(tmp_path / "a.sqlite"))
    db.save_piece(None, simdesk.SIM_PIECE, simdesk.SIM_SLOT, simdesk.SIM_STATS, False, simdesk.SIM_BASES,
                  simdesk.SIM_BOOSTS, 0, "working")
    return db


def _restore_always(spec, current, rolls):
    return E.Decision(None, "test: nothing qualifies")


@pytest.mark.parametrize("dialog", [True, False])
def test_sim_restore_with_and_without_the_revert_dialog(tmp_path, ocr, monkeypatch, dialog):
    """A whole batch that ends in Restore. The game shows the Revert dialog only on some days.

    The simulated game shows the pre-batch panel after Restore, crystals included, so the crystal
    cost per roll is set to 0 here (the real check of the crystals is in test_sim_batch_keeps_best)."""
    monkeypatch.setattr(E, "choose", _restore_always)
    desk = SimDesktop(revert_dialog=dialog)
    db = _known_db(tmp_path)
    run, log = make_runner(tmp_path, desk, ocr, db, crystals_per_roll=0)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    text = log_text(log)
    assert out.startswith("did 1 batch"), out + "\n" + text
    assert desk.misclicks == [], text
    kinds = [k for k, _ in desk.clicks]
    assert kinds[:5] == ["batch", "to_one", "plus", "plus", "start"], kinds
    assert "tick1" not in kinds and "confirm" not in kinds, kinds
    if dialog:
        assert kinds[-2:] == ["restore", "revert_confirm"], kinds
    else:
        assert kinds[-1] == "restore" and "revert_confirm" not in kinds, kinds
    assert ("asks to confirm the Restore" in text) == dialog, text
    assert "panel after Restore" in text
    row = db.pieces()[0]
    assert json.loads(row["boosts"]) == simdesk.SIM_BOOSTS and row["rolls_used"] == 3
    b = db.con.execute("SELECT * FROM batches").fetchall()
    assert len(b) == 1 and b[0]["decision"] == "restore" and b[0]["kept_rank"] is None


def test_sim_supervised_restore_asks_once(tmp_path, ocr, monkeypatch):
    """The Revert dialog's Confirm is part of the Restore the player approved: one F9, not two."""
    monkeypatch.setattr(E, "choose", _restore_always)
    desk = SimDesktop(revert_dialog=True)
    db = _known_db(tmp_path)
    run, log = make_runner(tmp_path, desk, ocr, db, crystals_per_roll=0)
    asks = []

    def step_listener(kind, msg):
        if kind == "ask":
            asks.append(msg)
            run.ctrl.press_go()

    log.kind_listeners.append(step_listener)
    out = run.calibrate(SUPERVISE_DECISIONS, max_batches=1)
    log.close(out)
    assert out.startswith("did 1 batch"), out + "\n" + log_text(log)
    assert len(asks) == 1 and "Restore" in asks[0], asks
    assert [k for k, _ in desk.clicks][-2:] == ["restore", "revert_confirm"]


def test_mouse_moved_message_says_where(tmp_path, ocr):
    class Hand(SimDesktop):
        def grab(self):
            if self.clicks and not getattr(self, "_moved", False):
                self._moved = True
                self.cursor = (self.cursor[0] + 40, self.cursor[1] - 30)
            return super().grab()

    desk = Hand()
    run, log = make_runner(tmp_path, desk, ocr, _known_db(tmp_path))
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert "moved by hand (the app left it at 36,1064; it is at 76,1034)" in out, out


# ---- the mouse settles before the app takes over (false starts seen on early runs) -------------------

class Slipping(SimDesktop):
    """The player's hand is still on the mouse: each cursor read takes the next slip (dx, dy) off `slips`."""

    def __init__(self, slips=(), **kw):
        super().__init__(**kw)
        self.slips = list(slips)

    def cursor_screen(self):
        if self.slips:
            dx, dy = self.slips.pop(0)
            self.cursor = (self.cursor[0] + dx, self.cursor[1] + dy)
        return self.cursor


def test_nudges_at_the_start_are_waited_out(tmp_path, ocr):
    desk = Slipping([(-4, 18), (0, 0), (-16, -11)])           # the two nudges seen in real run logs
    run, log = make_runner(tmp_path, desk, ocr, _known_db(tmp_path))
    run.ctrl.settle_times = (0.3, 4.0)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    text = log_text(log)
    assert out.startswith("did 1 batch"), out + "\n" + text
    assert desk.slips == [] and desk.misclicks == [], text
    assert "the mouse was nudged 2 times at the start" in text, text
    assert [k for k, _ in desk.clicks][:5] == ["batch", "to_one", "plus", "plus", "start"]


def test_big_move_at_the_start_stops_before_any_click(tmp_path, ocr):
    desk = Slipping([(120, -80)])
    run, log = make_runner(tmp_path, desk, ocr, _known_db(tmp_path))
    run.ctrl.settle_times = (0.3, 4.0)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert "moved by hand (the app left it at 36,1064; it is at 156,984)" in out, out
    assert desk.clicks == []


def test_mouse_that_wont_rest_stops_before_any_click(tmp_path, ocr):
    desk = Slipping([(5, 0), (-5, 0)] * 400)                  # 5 px off the park point on every read
    run, log = make_runner(tmp_path, desk, ocr, _known_db(tmp_path))
    run.ctrl.settle_times = (0.3, 1.0)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert "the mouse kept moving at the start" in out and "Take your hand off the mouse" in out, out
    assert desk.clicks == []


def test_nudge_after_go_is_waited_out(tmp_path, ocr, monkeypatch):
    """The player clicks Go in the app (or their hand is on the mouse when they press F9): the mouse slips."""
    monkeypatch.setattr(E, "choose", _restore_always)
    desk = Slipping()
    run, log = make_runner(tmp_path, desk, ocr, _known_db(tmp_path), crystals_per_roll=0)
    run.ctrl.settle_times = (0.3, 4.0)
    asks = []

    def step_listener(kind, msg):
        if kind == "ask":
            asks.append(msg)
            desk.cursor = (900, 700)                          # over the app's Go button, far from the game's corner
            desk.slips = [(6, -9), (0, 0), (3, 7)]
            run.ctrl.press_go()

    log.kind_listeners.append(step_listener)
    out = run.calibrate(SUPERVISE_DECISIONS, max_batches=1)
    log.close(out)
    text = log_text(log)
    assert out.startswith("did 1 batch"), out + "\n" + text
    assert len(asks) == 1 and desk.slips == [] and desk.misclicks == [], text
    assert "the mouse was nudged 2 times at the start" in text, text
    assert [k for k, _ in desk.clicks][-1] == "restore"


# ---- watch mode: the Revert dialog is part of the batch ---------------------------------------------------

def test_watch_counts_a_batch_once_across_the_revert_dialog(tmp_path, ocr):
    names = ["f_%03d" % i for i in range(1, 66)]
    i = names.index("f_040") + 1
    frames = [("clip4", n) for n in names[:i]] + [("app", "obs_revert")] * 2 + [("clip4", n) for n in names[i:]]

    class Mixed(ReplayDesktop):
        def __init__(self):
            super().__init__("clip4", [])
            self.seq = frames

        def grab(self):
            if self.i >= len(self.seq):
                raise simdesk.EndOfReplay()
            clip, name = self.seq[self.i]
            self.i += 1
            return simdesk.Frame(load(clip, name), float(self.i), (0, 0))

    run, log = make_runner(tmp_path, Mixed(), ocr)
    out = run.watch()
    log.close(out)
    text = log_text(log)
    assert "1 batch seen" in out, out + "\n" + text
    assert "now: revert_dialog" in text and "Revert Calibration dialog" in text
    assert "you chose #1, same as the app" in text, text


# ---- the game goes black for a moment after Calibrate in the Storeroom ---------------

class _BlinkDesk(simdesk.Step4Sim):
    """The calibration screen, after `blanks` black captures (the game's fade between screens)."""

    def __init__(self, blanks: int):
        super().__init__()
        self.blanks = blanks

    def grab(self):
        from gfl2attach.desktop import BlankCapture
        if self.blanks:
            self.blanks -= 1
            raise BlankCapture("the capture is blank (game minimized, or covered by a full-screen app?)")
        return super().grab()


def _blink_ctrl(tmp_path, ocr, desk):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    log = StepLog(str(tmp_path / "runs"), "blink")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1))
    ctrl.sleep = lambda sec: ctrl.check_stop()
    return ctrl


def test_a_short_black_frame_between_screens_is_waited_out(tmp_path, ocr):
    ctrl = _blink_ctrl(tmp_path, ocr, _BlinkDesk(3))
    frame, sid = ctrl.wait_for([SC.CALIB], 6, between=[SC.STOREROOM])
    assert sid.name == SC.CALIB


def test_a_capture_that_stays_black_still_stops(tmp_path, ocr, monkeypatch):
    from gfl2attach.desktop import BlankCapture
    monkeypatch.setattr(C, "BLANK_GRACE", 0.0)
    ctrl = _blink_ctrl(tmp_path, ocr, _BlinkDesk(10 ** 6))
    with pytest.raises(BlankCapture):
        ctrl.wait_for([SC.CALIB], 6, between=[SC.STOREROOM])
