"""Whole runs against recorded frames: one hands-free 3-roll batch in a simulated game (an
[AR] Tactical Range Finder), the ways a run must stop, and watch mode over a recorded clip.

Slow (EasyOCR on the CPU). Skipped when the frames or EasyOCR are not available.
"""
from __future__ import annotations

import dataclasses
import json
import os
import random

import pytest

import simdesk
from simdesk import (SIM_BASES as BASES, SIM_BOOSTS as BOOSTS, SIM_KEEP_1 as KEEP_1, SIM_PIECE as PIECE,
                     SIM_SLOT as SLOT, SIM_STATS as STATS, ReplayDesktop, SimDesktop, load)

from gfl2attach import settings as SETTINGS
from gfl2attach import layout as L
from gfl2attach import readers as R
from gfl2attach import control as C
from gfl2attach.control import Controller
from gfl2attach.db import Db
from gfl2attach.runner import Runner, SUPERVISE_NONE
from gfl2attach.steplog import StepLog
from gfl2attach.vision import checkbox_state

pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not simdesk.have_frames(), reason="recorded game frames are not available")]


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


def known_piece_db(tmp_path) -> Db:
    db = Db(str(tmp_path / "attachments.sqlite"))
    db.save_piece(None, PIECE, SLOT, STATS, False, BASES, BOOSTS, 0, "working")
    return db


# ---- pieces that need no game ----------------------------------------------------------------------

def test_frames_facts():
    """The facts the runner relies on, measured on the frames."""
    top = load("clip4", "f_027")
    assert round(R.estimate_entries(R.result_scrollbar(top))) == 10
    assert round(R.estimate_entries(R.result_scrollbar(load("clip4", "f_083")))) == 6
    assert R.result_scrollbar(top)[0] <= L.RES_SCROLL_TRACK[0] + 6          # at the top
    assert R.result_scrollbar(load("clip4", "f_039"))[1] >= L.RES_SCROLL_TRACK[1] - 5   # at the end
    assert checkbox_state(top, L.RES_CHECK_X, 345 + L.RES_CHECK_DY) == "off"
    assert checkbox_state(load("clip4", "f_044"), L.RES_CHECK_X, 345 + L.RES_CHECK_DY) == "on"
    # 3 entries fit on screen: no scrollbar (a 4-entry list already has one)
    assert R.result_scrollbar(load("app", "t3_results")) is None
    assert R.result_scrollbar(load("app", "t3_one_entry")) is None
    assert R.result_scrollbar(load("app", "t4_results")) is not None
    for y in (345, 515, 685):
        assert checkbox_state(load("app", "t3_results"), L.RES_CHECK_X, y + L.RES_CHECK_DY) == "off"
    assert checkbox_state(load("app", "t3_results_ticked"), L.RES_CHECK_X, 345 + L.RES_CHECK_DY) == "on"
    assert C.batch_button_score(load("clip4", "f_004")) > 0.99
    assert C.batch_button_score(load("clip2", "f_072")) < 0.5               # Extreme view: no Batch button


def test_read_entry_at(ocr):
    e = R.read_entry_at(load("clip4", "f_027"), ocr, 345)
    assert e is not None and e.rank == 1 and e.total == 420
    assert e.cells == {"Attack": (120, 120), "Crit Rate": (110, 200), "Attack Boost": (110, 100)}


# ---- one batch in the simulated game ----------------------------------------------------------------

def test_sim_batch_keeps_best(tmp_path, ocr):
    desk = SimDesktop()
    db = known_piece_db(tmp_path)
    run, log = make_runner(tmp_path, desk, ocr, db)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    text = log_text(log)
    assert out.startswith("did 1 batch"), out + "\n" + text
    assert desk.misclicks == [], text
    # 10 -> 1 -> 2 -> 3, Start, then the whole list is read in one look: no scrolling
    kinds = [k for k, _ in desk.clicks]
    assert kinds == ["batch", "to_one", "plus", "plus", "start", "tick1", "confirm"], kinds
    assert desk.state == "calib_after"
    assert "result list (3 entries): #1 370%, #2 330%, #3 240%" in text, text
    assert "keep #1: total 370%" in text
    # the database has the new state, the batch and all 9 rolled values
    row = db.pieces()[0]
    assert json.loads(row["boosts"]) == KEEP_1 and row["rolls_used"] == 3 and row["status"] == "working"
    b = db.con.execute("SELECT * FROM batches").fetchall()
    assert len(b) == 1
    assert (b[0]["decision"], b[0]["kept_rank"], b[0]["made"], b[0]["requested"]) == ("keep", 1, 3, 3)
    assert (b[0]["gold_before"], b[0]["crystals_before"]) == (39464617, 183937)
    assert db.con.execute("SELECT COUNT(*) FROM rolls").fetchone()[0] == 9
    assert run.gold_expected == 39464617 - 60000
    assert "panel after Confirm" in text and "183,862" in text


def test_sim_state_comes_from_database_only_when_it_matches(tmp_path, ocr):
    """A stored state that doesn't reproduce the panel is ignored (the run would start with a probe)."""
    desk = SimDesktop()
    db = Db(str(tmp_path / "a.sqlite"))
    db.save_piece(None, PIECE, SLOT, STATS, False, BASES, {"Attack": 110, "Crit Rate": 10, "Attack Boost": 180}, 0,
                  "working")
    run, log = make_runner(tmp_path, desk, ocr, db)
    f, panel = run.read_panel()
    st = run.piece_from_panel(panel)
    log.close()
    assert not st.known


# ---- the ways a run must stop -----------------------------------------------------------------------

class _ExtremeAfterBatch(SimDesktop):
    """Clicking Batch opens the Extreme view instead (as if the button were somewhere else)."""

    def __init__(self):
        super().__init__()
        self.img["extreme"] = load("clip2", "f_072")

    def left_up(self):
        super().left_up()
        if self.state == "popup":
            self.state = "extreme"


def test_sim_stops_on_unexpected_screen(tmp_path, ocr):
    desk = _ExtremeAfterBatch()
    run, log = make_runner(tmp_path, desk, ocr, known_piece_db(tmp_path))
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert out.startswith("STOPPED, needs a look"), out
    assert "extreme_view" in out
    assert [k for k, _ in desk.clicks] == ["batch"] and desk.misclicks == []


class _StopKeyAfterStart(SimDesktop):
    def key_down(self, name):
        return name == "F12" and any(k == "start" for k, _ in self.clicks)


def test_sim_f12_stops_and_leaves_results_open(tmp_path, ocr):
    desk = _StopKeyAfterStart()
    db = known_piece_db(tmp_path)
    run, log = make_runner(tmp_path, desk, ocr, db)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert out.startswith("stopped by you"), out
    kinds = [k for k, _ in desk.clicks]
    assert kinds == ["batch", "to_one", "plus", "plus", "start"], kinds
    assert desk.misclicks == []
    assert json.loads(db.pieces()[0]["boosts"]) == BOOSTS        # nothing recorded as kept


class _HandOnMouse(SimDesktop):
    """The player moves the mouse right after the app's first click."""

    def grab(self):
        if self.clicks and not getattr(self, "_moved", False):
            self._moved = True
            self.cursor = (self.cursor[0] + 40, self.cursor[1] - 30)
        return super().grab()


def test_sim_mouse_moved_by_hand_stops(tmp_path, ocr):
    desk = _HandOnMouse()
    run, log = make_runner(tmp_path, desk, ocr, known_piece_db(tmp_path))
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert out.startswith("stopped by you") and "moved by hand" in out, out
    assert [k for k, _ in desk.clicks] == ["batch"] and desk.misclicks == []


class _ConfirmIgnored(SimDesktop):
    """Confirm closes the list but the panel never shows the kept roll."""

    def left_up(self):
        super().left_up()
        if self.state == "calib_after":
            self.state, self.queue = "stale", []


def test_sim_confirm_not_taken_stops_without_recording(tmp_path, ocr):
    desk = _ConfirmIgnored()
    db = known_piece_db(tmp_path)
    run, log = make_runner(tmp_path, desk, ocr, db)
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert out.startswith("STOPPED, needs a look") and "after Confirm the panel should show" in out, out
    assert json.loads(db.pieces()[0]["boosts"]) == BOOSTS
    assert db.con.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0


class _NotForeground(SimDesktop):
    def is_foreground(self):
        return False

    def activate(self):
        return False


def test_sim_game_not_in_front_stops_before_any_click(tmp_path, ocr):
    desk = _NotForeground()
    run, log = make_runner(tmp_path, desk, ocr, known_piece_db(tmp_path))
    out = run.calibrate(SUPERVISE_NONE, max_batches=1)
    log.close(out)
    assert out.startswith("STOPPED, needs a look") and "front" in out, out
    assert desk.clicks == [] and desk.misclicks == []


# ---- watch mode over the whole clip -------------------------------------------------------------------

def test_watch_clip4(tmp_path, ocr):
    desk = ReplayDesktop("clip4", ["f_%03d" % i for i in range(1, 129)])
    run, log = make_runner(tmp_path, desk, ocr)
    out = run.watch()
    log.close(out)
    text = log_text(log)
    assert "3 batches seen" in out, out + "\n" + text
    assert "agreed with you on 1" in out and "differed on 0" in out and "couldn't check 2" in out, out + "\n" + text
    assert "you chose #1, same as the app" in text
    assert "the app would press Start here" in text
    assert "the app would stop here" not in text and "orange chips are checked" not in text


def test_watch_records_storeroom_pieces(tmp_path, ocr):
    desk = ReplayDesktop("clip2", ["f_%03d" % i for i in range(60, 69)])
    db = Db(str(tmp_path / "a.sqlite"))
    run, log = make_runner(tmp_path, desk, ocr, db)
    out = run.watch()
    log.close(out)
    rows = db.store_pieces()
    assert "Storeroom piece" in out and rows, out + "\n" + log_text(log)
    assert all(r["name"].startswith("[") for r in rows)
    n = len(rows)
    # watching the same pieces again adds nothing
    run2, log2 = make_runner(tmp_path, ReplayDesktop("clip2", ["f_%03d" % i for i in range(60, 69)]), ocr, db)
    out2 = run2.watch()
    log2.close(out2)
    assert len(db.store_pieces()) == n
