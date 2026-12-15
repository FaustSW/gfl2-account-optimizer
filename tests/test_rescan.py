"""Quick re-scan of the calibrated pieces, so pieces upgraded by hand show up correctly in the planner and the
upgrade queue without a full scan.

- Lining the Adjusted + Locked list up with the scan (rescan.align): every piece the scan read as calibrated
  must be there, pieces calibrated since fill in between, and a piece that could be either of two look-alikes
  is left alone.
- The flow on the model of the Storeroom with its filter (filtersim.FilterSim): Locked only to count, the new
  pieces at the top read, Adjusted + Locked read in full, a new scan saved in one go, the filter back to Locked
  only, nothing opened. The planner then shows the new values, and the finder works on the new scan.
"""
from __future__ import annotations

import itertools
import json
import os
import random

import pytest

import simdesk

from gfl2attach import planner as P
from gfl2attach import rescan as RS
from gfl2attach import settings as SETTINGS
from gfl2attach.control import Controller
from gfl2attach.db import Db
from gfl2attach.runner import Runner
from gfl2attach.steplog import StepLog

HAVE = (simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "sc_move_d"))
        and os.path.exists(simdesk.frame_path("app", "s4_popup1")))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")

if HAVE:
    from filtersim import FilterSim
    from findsim import seed_scan

_RUN = itertools.count(1)
RED_DOT = "[AR] Red Dot Device"
# with 86 pieces (panel k % 23 for id k): calibrated are the Basic Muzzle Brake (dt_12) at places 2, 25, 48,
# 71, the Compact Suppressor 640% (sc_48) at 13, 36, 59, 82 and the Red Dot Device 430% (sc_50) at 14, 37,
# 60, 83: 12 pieces


# ---- lining up (no game needed) -------------------------------------------------------------------------

def _recs(spec):
    return [{"name": n, "calibrated": c} for n, c in spec]


def _al(items, spec):
    recs = _recs(spec)
    return RS.align(len(items), recs, lambda i, j: items[i] == recs[j]["name"])


def test_the_rescan_is_read_only():
    import inspect
    import re
    from gfl2attach import runner as RUN
    src = inspect.getsource(RS) + inspect.getsource(RUN.Runner.rescan_calibrated)
    assert set(re.findall(r'ctrl\.(?:click|scroll)\(\s*"(\w+)"', src)) == {"calib_back"}
    for bad in ("store_calibrate", "calibrate(", "_calibrate_open", "link_piece", "save_piece", "add_batch"):
        assert bad not in src, bad


def test_align_puts_each_calibrated_piece_on_its_record():
    assert _al(["A", "C"], [("A", 1), ("B", 0), ("C", 1)]) == [[0], [2]]
    assert _al(["A", "B", "C"], [("A", 1), ("B", 0), ("C", 1)]) == [[0], [1], [2]]      # B calibrated since


def test_align_refuses_when_a_calibrated_piece_is_missing_or_out_of_order():
    assert _al(["A"], [("A", 1), ("B", 0), ("C", 1)]) is None
    assert _al(["C", "A"], [("A", 1), ("C", 1)]) is None
    assert _al(["A", "D"], [("A", 1), ("B", 0)]) is None


def test_align_leaves_look_alikes_it_cant_tell_apart():
    assert _al(["X"], [("X", 0), ("X", 0)]) == [[0, 1]]
    assert _al(["X"], [("X", 1), ("X", 0)]) == [[0]]
    assert _al(["X", "X"], [("X", 1), ("X", 0)]) == [[0], [1]]
    assert _al(["X", "X"], [("X", 0), ("Y", 1), ("X", 0), ("X", 0)]) is None
    assert _al(["X", "Y", "X"], [("X", 0), ("Y", 1), ("X", 0), ("X", 0)]) == [[0], [1], [2, 3]]


# ---- the run, on the model ---------------------------------------------------------------------------------

def _go(tmp_path, ocr, desk, db):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    log = StepLog(str(tmp_path / ("runs%d" % next(_RUN))), "rescan")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0), pause_key=s.key_pause)
    ctrl.sleep = lambda sec: ctrl.check_stop()
    run = Runner(ctrl, s, log, db=db)
    out = run.rescan_calibrated()
    log.close(out)
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        text = f.read()
    return out, text, run


def _db(tmp_path, n=86):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = Db(str(tmp_path / "a.sqlite"))
    sid = seed_scan(db, FilterSim(n=n))
    return db, sid


def _set_stats(db, sid, pos, stats, calibrated):
    db.con.execute("UPDATE scan_pieces SET stats=?, calibrated=?, total=? WHERE scan_id=? AND pos=?",
                   (json.dumps(stats), calibrated, sum(x[3] for x in stats) if calibrated else None, sid, pos))
    db.con.commit()


def _labels(desk):
    return [(w, desk._labels(ch)) for w, ch in desk.applied_log]


@pytest.mark.slow
@needs_frames
def test_rescan_updates_changed_and_newly_calibrated_pieces_and_the_planner_uses_it(tmp_path, ocr):
    db, sid = _db(tmp_path)
    red = {r["pos"]: r for r in db.scan_pieces(sid) if r["name"] == RED_DOT}
    real = red[37]["stats"]
    # the scan saw #37 at an older roll and #60 not calibrated yet
    _set_stats(db, sid, 37, [[s, b + 1, b, 10] for s, _, b, _ in real], 1)
    _set_stats(db, sid, 60, [[s, b, b, 0] for s, _, b, _ in real], 0)
    desk = FilterSim(n=86)
    out, text, _ = _go(tmp_path, ocr, desk, db)
    assert out.startswith("quick re-scan done: 12 calibrated pieces read; 1 changed since scan #%d (#37 %s 30%% -> "
                          "430%%); 1 newly calibrated (#60 %s, now 430%%)" % (sid, RED_DOT, RED_DOT)), \
        out + "\n" + text[-4000:]
    assert desk.all_misclicks == [] and desk.opened_ids == [] and desk.backs == 0
    assert _labels(desk) == [("All", ["Adjusted", "Locked"]), ("All", ["Locked"])], _labels(desk)
    new = db.latest_scan_with_pieces()
    assert new["id"] == sid + 1 and new["status"] == "complete" and new["own"] == 86 and new["pieces"] == 86
    rows = {r["pos"]: r for r in db.scan_pieces(new["id"])}
    assert rows[37]["stats"] == real and rows[60]["stats"] == real and rows[60]["calibrated"] == 1
    assert "%s%d" % (RS.REREAD, sid) in rows[37]["notes"]
    assert "carried over from scan #%d" % sid in rows[1]["notes"]          # not calibrated: carried over
    assert sum(r["calibrated"] for r in rows.values()) == 12
    # the planner reads the new scan
    plan = P.plan_from_db(db, P.default_state())
    assert plan.scan["id"] == new["id"]
    by_pos = {p.pos: p for p in plan.pieces}
    assert by_pos[37].total == 430 and by_pos[60].calibrated and by_pos[60].total == 430
    # and the finder finds pieces of the new scan (the filter was put back to Locked only)
    from test_filter import _go as find_go
    out, text, _ = find_go(tmp_path, ocr, desk, db, new["id"], [60])
    assert out.startswith("finished 1 piece: #60 did 1 batch as asked"), out + "\n" + text[-4000:]


@pytest.mark.slow
@needs_frames
def test_rescan_reads_the_pieces_locked_since_the_scan(tmp_path, ocr):
    db, sid = _db(tmp_path, n=23)
    # two pieces locked since: a [SG] Dovetail Latch (not calibrated) and another Red Dot Device (calibrated)
    desk = FilterSim(ids=[3 + 23, 13 + 23] + list(range(23)))
    out, text, _ = _go(tmp_path, ocr, desk, db)
    assert out.startswith("quick re-scan done: 4 calibrated pieces read; 0 changed since scan #%d; 0 newly "
                          "calibrated; 2 new pieces read at the top" % sid), out + "\n" + text[-4000:]
    assert desk.all_misclicks == [] and desk.opened_ids == []
    new = db.latest_scan_with_pieces()
    rows = {r["pos"]: r for r in db.scan_pieces(new["id"])}
    assert new["own"] == 25 and len(rows) == 25
    assert rows[1]["name"] == "[SG] Dovetail Latch" and rows[2]["name"] == RED_DOT and rows[2]["calibrated"]
    assert rows[16]["name"] == RED_DOT                                    # the scan's #14, two places down
    # the planner follows each carried piece back to the scan that read it
    places = P.scan_places(db, new)
    assert places[3] == [(new["id"], 3), (sid, 1)] and places[1] == [(new["id"], 1)]


@pytest.mark.slow
@needs_frames
def test_rescan_from_the_calibration_screen_goes_back_first(tmp_path, ocr):
    db, sid = _db(tmp_path, n=23)
    desk = FilterSim(n=23)
    desk.cal = simdesk.Step4Sim()
    desk.cals.append(desk.cal)
    desk.screen = "cal"
    out, text, _ = _go(tmp_path, ocr, desk, db)
    assert out.startswith("quick re-scan done: 3 calibrated pieces read"), out + "\n" + text[-4000:]
    assert desk.backs == 1 and desk.all_misclicks == [] and [c.clicks for c in desk.cals] == [[]]


@pytest.mark.slow
@needs_frames
def test_rescan_saves_nothing_when_the_list_doesnt_line_up(tmp_path, ocr):
    db, sid = _db(tmp_path)
    # the Red Dot at place 14 was dismantled and a Basic Muzzle Brake locked: same count, one Red Dot fewer
    desk = FilterSim(ids=[300] + list(range(13)) + list(range(14, 86)))
    out, text, _ = _go(tmp_path, ocr, desk, db)
    assert out.startswith("STOPPED, needs a look: the 12 calibrated pieces in the game don't line up with scan "
                          "#%d" % sid), out + "\n" + text[-3000:]
    assert "Nothing was saved" in out and len(db.scans()) == 1 and desk.opened_ids == []
    # pieces unlocked since: refused before anything is read
    desk = FilterSim(n=85)
    out, _, _ = _go(tmp_path, ocr, desk, db)
    assert "the game shows 85 locked pieces now and scan #%d saw 86" % sid in out and len(db.scans()) == 1


def test_rescan_needs_a_finished_scan(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = Db(str(tmp_path / "a.sqlite"))

    class Run(Runner):
        def __init__(self):
            self.db = db
            self.log = type("L", (), {"step": lambda *a, **k: None})()
            self.ctrl = type("C", (), {"start_watchdog": lambda *a, **k: None, "stop_watchdog": lambda *a: None,
                                       "ensure_foreground": lambda *a: None, "settle_mouse": lambda *a: None})()

        def _last_screen(self):
            return None

    out = Run().rescan_calibrated()
    assert out.startswith("STOPPED, needs a look: there's no scan yet"), out
    sid = db.start_scan(10, "Locked", "Acquisition Order")
    rec = dict(name="[AR] Red Dot Device", slot="AR Underbarrel", weapon="AR", set_name="Summon Boost",
               stats=[["Attack", 17, 17, 0]], calibrated=0, total=None, equipped_by=None, locked=1, unsure=[],
               notes=None)
    db.add_scan_record(sid, 1, 1, 1, rec)
    db.finish_scan(sid, "stopped", "")
    out = Run().rescan_calibrated()
    assert "scan #%d isn't complete (1 of 10 pieces)" % sid in out and len(db.scans()) == 1
