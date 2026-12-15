"""Reading the batch result list, and why batches are 3 rolls:

- a piece that was never calibrated shows result lines with no kept value
  ("[Crit Rate] increases by an additional 190%"), which stopped two runs;
- the game moves the result list only ~24 px per wheel turn, however far the wheel goes, so a
  10-roll list took minutes to read and a half-hidden entry was misread. Batches are now 3 rolls,
  which fit on screen, and the app never scrolls the list.
"""
from __future__ import annotations

import dataclasses
import os
import random

import numpy as np
import pytest

import simdesk
from simdesk import FreshSim, load

from gfl2attach import control as C
from gfl2attach import engine as E
from gfl2attach import readers as R
from gfl2attach import screens as SC
from gfl2attach import settings as SETTINGS
from gfl2attach.control import Controller, SafetyError
from gfl2attach.db import Db
from gfl2attach.desktop import Frame
from gfl2attach.ocr import Box
from gfl2attach.runner import Runner, SUPERVISE_DECISIONS
from gfl2attach.steplog import StepLog

STATS = ("Attack", "Crit Rate", "Attack Boost")
ZERO = {s: 0 for s in STATS}


# ---- no game needed --------------------------------------------------------------------------------

def test_settings_batch_size(tmp_path):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    assert s.rules.batch_max == 3
    assert "batch_size = 3" in open(tmp_path / "settings.ini", encoding="utf-8").read()
    old = tmp_path / "old.ini"                       # written by an earlier version: no batch_size line
    old.write_text("[rules]\nstop_set = 460\n", encoding="utf-8")
    assert SETTINGS.load(str(old)).rules.batch_max == 3
    for n in ("0", "4", "10"):
        bad = tmp_path / ("bad%s.ini" % n)
        bad.write_text("[rules]\nbatch_size = %s\n" % n, encoding="utf-8")
        with pytest.raises(ValueError):
            SETTINGS.load(str(bad))
    two = tmp_path / "two.ini"
    two.write_text("[rules]\nbatch_size = 2\n", encoding="utf-8")
    assert SETTINGS.load(str(two)).rules.batch_max == 2


def test_the_app_has_no_way_to_scroll_the_result_list():
    assert not [t.name for t in C.TARGETS.values() if t.wheel and t.screen == SC.BATCH_RESULTS]


class _Boxes:
    """An OCR stand-in that returns fixed boxes for the result list."""

    def __init__(self, boxes):
        self._boxes = boxes

    def boxes(self, img, rect, allow=None, scale=1.0):
        return list(self._boxes)


def _line(text, x0, cy):
    return Box(text, 0.9, x0, cy - 14, x0 + 12 * len(text), cy + 14)


def test_a_list_mixing_both_line_kinds_is_a_problem():
    img = np.zeros((1080, 1920, 3), np.uint8)
    boxes = [_line("1(Total Stat +230%)", 222, 345),
             _line("[Attack] increases by an additional 70%", 205, 393),
             _line("[Crit Rate] increases by an additional 80%", 995, 393),
             _line("[Attack Boost] increases by an additional 190%", 205, 450), _line("80%", 760, 450)]
    v = R.read_results_view(img, _Boxes(boxes))
    assert any("no kept value" in p for p in v.problems), v.problems
    # the same lines all without a kept value read fine
    v2 = R.read_results_view(img, _Boxes(boxes[:3] + [_line("[Attack Boost] increases by an additional 80%", 205, 450)]))
    assert v2.problems == [], v2.problems
    assert v2.entries[0].cells == {"Attack": (0, 70), "Crit Rate": (0, 80), "Attack Boost": (0, 80)}


# ---- recorded frames ---------------------------------------------------------------------------------

HAVE = simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "t3_results"))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")


def _entries(img, ocr):
    v = R.read_results_view(img, ocr)
    assert v.problems == [], v.problems
    m = R.ResultsMerger(3)
    m.add(v)
    return m.entries()


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("name,new", [
    ("fresh_vf_shot", {"Attack": 160, "Crit Rate": 190, "Attack Boost": 110}),     # app's shot, 23:49:07
    ("vf_results", {"Attack": 160, "Crit Rate": 190, "Attack Boost": 110}),        # OBS, same list
    ("fresh_trf_shot", {"Attack": 110, "Crit Rate": 10, "Attack Boost": 190}),     # app's shot, 23:50:23
])
def test_never_calibrated_lines(ocr, name, new):
    es = _entries(load("app", name), ocr)
    assert len(es) == 1
    e = es[0]
    assert (e.rank, e.kept, e.new, e.total_shown) == (1, ZERO, new, sum(new.values()))
    assert e.total_color == "green"                          # above the kept 0%
    spec = E.make_spec(STATS, False, E.MODE_CARRY)
    assert E.check_results(spec, es, 1) == []
    assert E.check_results(spec, es, 1, expected_kept=ZERO) == []
    assert E.check_results(spec, es, 1, expected_kept={"Attack": 110, "Crit Rate": 10, "Attack Boost": 190})


@pytest.mark.slow
@needs_frames
def test_three_entry_list(ocr):
    es = _entries(load("app", "t3_results"), ocr)
    assert [(e.rank, e.total_shown) for e in es] == [(1, 370), (2, 330), (3, 240)]
    assert es[0].new == simdesk.SIM_KEEP_1 and es[0].kept == simdesk.SIM_BOOSTS
    spec = E.make_spec(STATS, False, E.MODE_CARRY)
    assert E.check_results(spec, es, 3, expected_kept=simdesk.SIM_BOOSTS) == []
    d = E.choose(spec, simdesk.SIM_BOOSTS, [e.as_roll() for e in es])
    assert d.keep.rank == 1 and d.candidates == (1,)


class _Still(simdesk._Base):
    """Shows one frame forever."""

    def __init__(self, img):
        super().__init__()
        self.img = img

    def grab(self):
        return Frame(self.img, 0.0, (0, 0))


def _runner(tmp_path, desk, ocr, db=None):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    s = dataclasses.replace(s, watch_interval=0.0)
    log = StepLog(str(tmp_path / "runs"), "test")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0))
    return Runner(ctrl, s, log, db=db), log


@pytest.mark.slow
@needs_frames
def test_read_all_results_reads_three_in_one_look(tmp_path, ocr):
    run, log = _runner(tmp_path, _Still(load("app", "t3_results")), ocr)
    spec = E.make_spec(STATS, False, E.MODE_CARRY)
    es = run.read_all_results(spec, 3)
    log.close()
    assert [e.total_shown for e in es] == [370, 330, 240]
    with pytest.raises(SafetyError, match="3 entries for a batch of 2"):
        run.read_all_results(spec, 2)


@pytest.mark.slow
@needs_frames
def test_a_list_longer_than_the_screen_is_refused(tmp_path, ocr):
    """A real 4-entry list: the 4th entry is half hidden and the list has a scrollbar."""
    run, log = _runner(tmp_path, _Still(load("app", "t4_results")), ocr)
    with pytest.raises(SafetyError, match="longer than the screen"):
        run.read_all_results(E.make_spec(STATS, False, E.MODE_CARRY), 3)
    log.close()


@pytest.mark.slow
@needs_frames
def test_an_entry_without_a_readable_header_is_refused(tmp_path, ocr):
    img = load("app", "t3_results").copy()
    img[668:704, 190:640] = load("app", "t3_one_entry")[668:704, 190:640]     # wipe #3's header line
    run, log = _runner(tmp_path, _Still(img), ocr)
    with pytest.raises(SafetyError, match="text under entry #2"):
        run.read_all_results(E.make_spec(STATS, False, E.MODE_CARRY), 3)
    log.close()


@pytest.mark.slow
@needs_frames
def test_never_calibrated_piece_is_learned_and_decided(tmp_path, ocr):
    """A run on the [AR] Vertical Foregrip, replayed up to the decision (supervised; F12 there)."""
    desk = FreshSim()
    db = Db(str(tmp_path / "a.sqlite"))
    run, log = _runner(tmp_path, desk, ocr, db)
    asks = []

    def on_step(kind, msg):
        if kind == "ask":
            asks.append(msg)
            run.ctrl.request_stop("F12 pressed")

    log.kind_listeners.append(on_step)
    out = run.calibrate(SUPERVISE_DECISIONS, max_batches=1)
    log.close(out)
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        text = f.read()
    assert out.startswith("stopped by you"), out + "\n" + text
    assert desk.clicks == ["batch", "to_one", "start"] and desk.misclicks == [], text
    assert ("learned the piece's state: base Attack +23, Crit Rate +3.5%, Attack Boost +3.4%, "
            "never calibrated (nothing kept yet)") in text, text
    assert len(asks) == 1, asks
    assert asks[0].startswith("Decision: check #1 (ATK/CR/ATK% 160/190/110) and Confirm, replacing 0/0/0."), asks
    assert "the piece was never calibrated" in asks[0]
