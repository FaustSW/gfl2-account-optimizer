"""Find a planned piece in the Storeroom and calibrate it ("Calibrate this piece" in the planner, several at
once with "Calibrate selected"). The runs find pieces through the Storeroom's filter (test_filter.py); these are the checks and records they share.

- The finder walks the list the scan read (Locked, Acquisition Order) the way the scan does, and every piece
  it reads on the way must be the piece the scan read there; pieces locked since the scan sit at the top and
  move every place down by the growth of the game's count.
- At the target it checks the piece, presses the Storeroom's Calibrate button, and the calibration screen
  must show the same piece before any batch. Then it calibrates like step 3, goes back with the back arrow,
  and finds the next piece (from where it is, or from the top when the list moved).
- A piece already done is skipped. A list that changed, a lower count, or the wrong piece on the calibration
  screen stops the run before anything is spent.
- The app's record of each piece it calibrated is linked to the scan's place, so the planner updates exactly
  that piece (look-alike pieces included).
"""
from __future__ import annotations

import json
import os

import pytest

import simdesk

from gfl2attach import find as FIND
from gfl2attach import planner as P
from gfl2attach import readers as R
from gfl2attach import storeroom as ST
from gfl2attach.db import Db

HAVE = (simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "sc_move_d"))
        and os.path.exists(simdesk.frame_path("app", "s4_popup1")))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")

if HAVE:
    from findsim import record_of

RED_DOT = "[AR] Red Dot Device"
# with the model's default order (piece id k shows panel k % 23 of storesim.PANEL_ORDER) the Red Dot Device
# (sc_50, 430%) sits at places 14, 37, 60, 83 and the Compact Suppressor at 640% (sc_48, done) at 13, 36, 59, 82


# ---- no game needed ------------------------------------------------------------------------------------

def _panel(name, slot, stats):
    p = ST.StorePanel(name=name, slot=slot, stats=list(stats))
    return p


def test_same_open_piece():
    sp = _panel(RED_DOT, "AR Underbarrel", [("Attack", 46), ("Crit Rate", 84), ("Attack Boost", 95)])
    cp = R.CalibPanel(name=RED_DOT, slot="AR Underbarrel", stats=[("Attack", 46), ("Crit Rate", 84), ("Attack Boost", 95)])
    assert FIND.same_open_piece(cp, sp) is None
    cp2 = R.CalibPanel(name="[AR] Red Dot Devlce", slot="AR Underbarrel", stats=list(cp.stats))   # one letter misread
    assert FIND.same_open_piece(cp2, sp) is None
    for bad in (R.CalibPanel(name="[SG] Red Dot Device", slot="SG Underbarrel", stats=list(cp.stats)),
                R.CalibPanel(name=RED_DOT, slot="AR Sight", stats=list(cp.stats)),
                R.CalibPanel(name=RED_DOT, slot="AR Underbarrel", stats=[("Attack", 46), ("Health", 84), ("Attack Boost", 95)]),
                R.CalibPanel(name=RED_DOT, slot="AR Underbarrel", stats=[("Attack", 46), ("Crit Rate", 84), ("Attack Boost", 96)])):
        assert FIND.same_open_piece(bad, sp), bad


def test_find_piece_keeps_look_alikes_apart(tmp_path):
    db = Db(str(tmp_path / "a.sqlite"))
    stats = ["Attack", "Crit Rate", "Attack Boost"]
    bases, boosts = {"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}, {"Attack": 170, "Crit Rate": 110, "Attack Boost": 150}
    shown = {"Attack": 46, "Crit Rate": 84, "Attack Boost": 95}
    a = db.save_piece(None, RED_DOT, "AR Underbarrel", stats, False, bases, boosts, 1, "working")
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown)["id"] == a          # no place: as before
    db.link_piece(a, 1, 14)
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown, (1, 14))["id"] == a
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown, (1, 83)) is None     # its twin at 83 is another piece
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown, (2, 16))["id"] == a  # another scan: same piece OK
    b = db.save_piece(None, RED_DOT, "AR Underbarrel", stats, False, bases, boosts, 3, "working")
    db.link_piece(b, 1, 83)
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown, (1, 14))["id"] == a
    assert db.find_piece(RED_DOT, "AR Underbarrel", stats, shown, (1, 83))["id"] == b
    assert {(x["piece_id"], x["scan_id"], x["pos"]) for x in db.links()} == {(a, 1, 14), (b, 1, 83)}


class _Db:
    def __init__(self, scans, pieces):
        self.scans_, self.pieces_ = scans, pieces

    def scan(self, i):
        return self.scans_.get(i)

    def scan_pieces(self, i):
        return self.pieces_.get(i, [])


def test_scan_places_follow_carries():
    scans = {1: {"id": 1, "started": "T1", "own": 100}, 2: {"id": 2, "started": "T2", "own": 102},
             3: {"id": 3, "started": "T3", "own": 102}}
    pieces = {1: [{"pos": i, "notes": ""} for i in range(1, 6)],
              2: [{"pos": 1, "notes": ""}, {"pos": 2, "notes": ""}] +
                 [{"pos": i, "notes": "carried over from scan #1"} for i in range(3, 8)],
              3: [{"pos": i, "notes": "x; carried over from scan #2"} for i in range(1, 8)] + [{"pos": 8, "notes": ""}]}
    pl = P.scan_places(_Db(scans, pieces), scans[3])
    assert pl[1] == [(3, 1), (2, 1)]
    assert pl[5] == [(3, 5), (2, 5), (1, 3)]
    assert pl[8] == [(3, 8)]
    assert P.read_times(_Db(scans, pieces), scans[3], pl) == P.read_times(_Db(scans, pieces), scans[3])


def _piece(pos, boosts=None):
    stats = ["Attack", "Crit Rate", "Attack Boost"]
    bases = {"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}
    cal = boosts is not None
    b = dict(zip(stats, boosts)) if cal else {s: 0 for s in stats}
    from gfl2attach import stats as S
    return P.Piece(pos=pos, name=RED_DOT, slot="AR Underbarrel", weapon="AR", set_name="Summon Boost", stats=stats,
                   shown={s: S.shown_value(bases[s], b[s]) for s in stats}, bases=dict(bases), boosts=b, calibrated=cal)


def _rec(pid, boosts, updated):
    stats = ["Attack", "Crit Rate", "Attack Boost"]
    return {"id": pid, "name": RED_DOT, "slot": "AR Underbarrel", "stats": json.dumps(stats),
            "bases": json.dumps({"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}),
            "boosts": json.dumps(dict(zip(stats, boosts))), "updated": updated}


def test_linked_records_update_exactly_their_piece():
    # two look-alike pieces: by name, stats and bases alone the planner can't tell which one the app calibrated
    twins = [_piece(14, [170, 110, 150]), _piece(83, [170, 110, 150])]
    read_at = {14: "2026-12-05 10:00:00", 83: "2026-12-05 10:00:00"}
    places = {14: [(7, 14), (6, 12)], 83: [(7, 83), (6, 81)]}                # scan 7 continued scan 6 (+2 on top)
    recs = [_rec(1, [200, 200, 160], "2026-12-05 11:00:00"), _rec(2, [110, 110, 110], "2026-12-05 11:30:00")]
    notes = P.apply_app_calibrations(twins, recs, read_at)
    assert all(p.total == 430 for p in twins) and len(notes) == 2           # not linked: left alone
    twins = [_piece(14, [170, 110, 150]), _piece(83, [170, 110, 150])]
    links = [{"piece_id": 1, "scan_id": 6, "pos": 81}, {"piece_id": 2, "scan_id": 7, "pos": 14}]
    notes = P.apply_app_calibrations(twins, recs, read_at, links, places)
    assert notes == []
    assert twins[1].total == 560 and twins[1].updated_by_app                 # linked to scan 6's place 81 = 83 now
    assert twins[0].total == 330 and twins[0].updated_by_app
    # a record older than the scan's read changes nothing
    old = [_piece(14, [170, 110, 150])]
    P.apply_app_calibrations(old, [_rec(2, [110, 110, 110], "2026-12-05 09:00:00")], {14: "2026-12-05 10:00:00"},
                             [{"piece_id": 2, "scan_id": 7, "pos": 14}], {14: [(7, 14)]})
    assert old[0].total == 430 and not old[0].updated_by_app


# The runs themselves (find through the Storeroom filter, then calibrate) are tested in test_filter.py.


@needs_frames
def test_seeded_records_match_what_the_scan_reads():
    # the tests above seed the scan from the panels' ground truth; test_scan.py checks real scans save exactly that
    rec = record_of("sc_50")
    assert rec["stats"] == [["Attack", 46, 17, 170], ["Crit Rate", 84, 40, 110], ["Attack Boost", 95, 38, 150]]
    assert (rec["weapon"], rec["set_name"], rec["calibrated"], rec["total"]) == ("AR", "Summon Boost", 1, 430)
