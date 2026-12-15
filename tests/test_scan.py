"""The Storeroom scan, tested on recordings of scrolling the locked attachment list and opening a piece's
details, and on a model of the list built from them (storesim.StoreroomSim).

- The panel bars are drawn to scale (the top base level is one third of the bar), so a calibrated
  piece's base levels and kept boosts are read straight from the panel.
- Frames caught while the panel fades in are either read exactly right or refused, never misread.
- The scan reads every piece once, in list order, follows the list however far a wheel turn moves it,
  and stops on an unlocked piece, a move it can't measure, or a count that doesn't match "Own N".
- Taking the mouse pauses the scan; F9 carries on exactly where it was, or, if the list moved, after
  re-checking the pieces already read. A stopped scan can be continued later: new pieces at the top are
  read, the earlier pieces are carried over after one check per row, and any mismatch stops it.
"""
from __future__ import annotations

import inspect

import itertools
import os
import random

import pytest

import simdesk
from simdesk import load

from gfl2attach import control as C
from gfl2attach import layout as L
from gfl2attach import screens as SC
from gfl2attach import settings as SETTINGS
from gfl2attach import stats as S
from gfl2attach import storeroom as ST
from gfl2attach.control import Controller
from gfl2attach import scan as SCAN
from gfl2attach.db import Db, panel_record
from gfl2attach.runner import Runner
from gfl2attach.steplog import StepLog

HAVE = simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "sc_move_d"))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")

if HAVE:
    from storesim import PANELS, StoreroomSim


# ---- no game needed ---------------------------------------------------------------------------------

def test_bar_scale_gives_back_the_base_level():
    # a Compact Suppressor: 45 / 13.0% / 11.6% / 10.7%, bars measured on its frame
    cases = [("Attack", 45, 133, 286, 21, 110), ("Crit Rate", 130, 152, 396, 50, 160),
             ("Critical Damage", 116, 122, 354, 40, 190), ("Attack Boost", 107, 153, 428, 38, 180)]
    for stat, shown, white, orange, base, boost in cases:
        assert ST.derive_base(stat, shown, "orange", white, orange) == (base, boost, None, False), stat
    # an uncalibrated value must sit on a gold base level and fill exactly its own bar
    assert ST.derive_base("Attack", 23, "white", 146, None) == (23, 0, None, False)
    assert ST.derive_base("Attack", 22, "white", 146, None)[2]
    assert ST.derive_base("Attack", 23, "white", 120, None)[2]
    assert ST.derive_base("Attack", 23, "white", 146, 300)[2]
    # HP 53 and 54 are 2.8 px apart on the bar: a calibrated HP whose value fits both stays "not sure"
    fits = [(b, k) for b in S.BASE_LEVELS["Health"] for k in S.BOOST_VALUES if S.shown_value(b, k) == 119]
    if len({b for b, _ in fits} & {53, 54}) == 2:
        w = int(round((ST.level_px("Health", 53) + ST.level_px("Health", 54)) / 2))
        assert ST.derive_base("Health", 119, "orange", w, int(round(ST.level_px("Health", 119))))[3] is True


def test_set_names_are_matched_to_known_sets():
    assert ST.match_set("Corrosiol  Boost")[0] == "Corrosion Boost"
    assert ST.match_set("Summon Boost")[0] == "Summon Boost"
    assert ST.match_set("Phase Strlke")[0] == "Phase Strike"
    assert ST.match_set("Something New")[0] is None


def test_scan_never_clicks_the_lock_filter_sort_or_details():
    t = C.TARGETS["store_cell"]
    x0, y0, x1, y1 = t.area
    assert y1 - 1 <= L.ST_CLICK_MAX_Y < L.ST_CHIP_X_RECT[1]
    for label in ("lock", "filter chip X", "sort order button", "sort list", "Details",
                  "Dismantle tab", "Craft tab", "Lock Plan"):
        assert any(lbl == label for lbl, _ in C.DENY[SC.STOREROOM]), label
    # the filter button is only clicked by the calibration finder, never by the read-only scan
    fx, fy = L.ST_FILTER
    assert not (x0 <= fx < x1 and y0 <= fy < y1)
    import gfl2attach.scan as SCANMOD
    assert "store_filter" not in inspect.getsource(SCANMOD)
    assert C.deny_reason(SC.STOREROOM, *L.ST_CHIP_X) == "filter chip X"
    assert C.deny_reason(SC.STOREROOM, 546, 1020) == "sort order button"
    # every tile's click point is inside the allowed area and outside every no-click area
    for c in range(9):
        for top in (L.ST_FULL_TOP, 400, 860):
            if ST.clickable(top):
                x, y = ST.click_point(c, top)
                assert x0 <= x < x1 and y0 <= y < y1
                assert C.deny_reason(SC.STOREROOM, x, y) is None


# ---- recorded frames ----------------------------------------------------------------------------------

GROUND_TRUTH = dict(PANELS) if HAVE else {}
UNLOCKED = {"sc_01": dict(name="[SG] Half-Opened Stealth Latch", slot="SG Latch", set="Corrosion Boost",
                          stats=[("Attack", 23), ("Defense", 10), ("Health Boost", 26)])}
OTS = dict(name="[AR] Basic Muzzle Brake", slot="AR Muzzle", set=None,
           stats=[("Attack", 45), ("Crit Rate", 112), ("Critical Damage", 88), ("Attack Boost", 84)],
           bases={"Attack": 17, "Crit Rate": 40, "Critical Damage": 35, "Attack Boost": 38},
           boosts={"Attack": 160, "Crit Rate": 180, "Critical Damage": 150, "Attack Boost": 120}, equipped="OTs-14")


def _check(p: ST.StorePanel, want: dict, locked: bool = True):
    assert p.problems == [], p.problems
    assert (p.name, p.slot, p.set_name) == (want["name"], want["slot"], want["set"])
    assert p.stats == want["stats"]
    assert p.locked is locked
    assert p.equipped_by == want.get("equipped")
    if "boosts" in want:
        assert p.calibrated is True and p.bases == want["bases"] and p.boosts == want["boosts"]
    else:
        assert p.calibrated is False and p.bases == dict(want["stats"]) and set(p.boosts.values()) == {0}
    assert p.unsure == []


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("name", sorted(GROUND_TRUTH) + ["sc_42", "sc_01", "f_016"])
def test_panel(ocr, name):
    if name == "f_016":                                  # clip 1: OTs-14's muzzle
        _check(ST.read_storeroom_panel(load("clip1", "f_016"), ocr), OTS)
    elif name == "sc_01":
        _check(ST.read_storeroom_panel(load("app", name), ocr), UNLOCKED["sc_01"], locked=False)
    elif name == "sc_42":                                # the Holo Sight again, after a scroll
        _check(ST.read_storeroom_panel(load("app", name), ocr), GROUND_TRUTH["sc_37"])
    else:
        _check(ST.read_storeroom_panel(load("app", name), ocr), GROUND_TRUTH[name])


BLADE_LINK = dict(name="[Blade] Steel Ejector Rivet", slot="Special Link", set="Summon Boost",
                  stats=[("Attack", 24), ("Health", 54), ("Health Boost", 30)])


@pytest.mark.slow
@needs_frames
def test_blade_special_link_reads(ocr):
    # piece 109 of the first real scan: Blade link pieces are "Special Link", not "Blade Link"
    _check(ST.read_storeroom_panel(load("app", "sc_blade_link"), ocr), BLADE_LINK)


def test_slot_must_fit_the_weapon_type():
    class Ocr1:
        def __init__(self, name, slot):
            self.t = {L.ST_SLOT: slot}
            self.name = name

        def line(self, img, box):
            return self.t.get(tuple(box), ""), 0.9

    import numpy as np
    img = np.zeros((L.CLIENT_H, 1920, 3), np.uint8)
    for name, slot, ok in (("[SG] Steel Ejector Rivet", "AR Link", False), ("[SG] Steel Ejector Rivet", "SG Link", True),
                           ("[Blade] Steel Ejector Rivet", "Special Link", True),
                           ("[Blade] Polymeride Armor", "Blade Adjuster", True),
                           ("[Blade] Serrated Edge", "Blade Edge", True),
                           ("[SG] Steel Ejector Rivet", "SGLink", False)):
        o = Ocr1(name, slot)
        orig = ST._name
        ST._name = lambda img, ocr: ocr.name
        try:
            p = ST.read_storeroom_panel(img, o)
        finally:
            ST._name = orig
        bad = [x for x in p.problems if x.startswith("slot")]
        assert (not bad) == ok, (name, slot, p.problems)


BLADE_EDGE = dict(name="[Blade] Hot Forged Edge", slot="Blade Edge", set=None,
                  stats=[("Attack", 23), ("Crit Rate", 50), ("Critical Damage", 40), ("Defense Boost", 30)])


@pytest.mark.slow
@needs_frames
def test_blade_edge_reads(ocr):
    # piece 132 of a real scan: the Blade's Edge is its muzzle-type slot (4 stats, no set)
    p = ST.read_storeroom_panel(load("app", "sc_blade_edge"), ocr)
    _check(p, BLADE_EDGE)
    assert p.is_muzzle and p.notes == []


def test_four_stat_slots():
    # every gun's Muzzle and the Blade's Edge hold 4-stat pieces without a set; the rest hold set pieces
    for slot, want in (("AR Muzzle", True), ("HG Muzzle", True), ("Blade Edge", True), ("Special Link", False),
                       ("Blade Adjuster", False), ("SG Latch", False), ("MG Bipod", False), ("RF Sight", False),
                       ("HG Laser", None), ("", None)):
        assert ST.four_stat_slot(slot) is want, slot
    from gfl2attach.runner import _is_muzzle
    four, three = ["Attack", "Crit Rate", "Critical Damage", "Attack Boost"], ["Attack", "Health", "Health Boost"]
    assert _is_muzzle("Blade Edge", four) is True
    assert _is_muzzle("AR Muzzle", four) is True
    assert _is_muzzle("Special Link", three) is False
    assert _is_muzzle("HG Laser", three) is False            # a slot the app hasn't seen: the stat count decides
    assert _is_muzzle("HG Laser", four) is True
    for slot, stats in (("Blade Edge", three), ("AR Muzzle", three), ("AR Sight", four), ("Blade Adjuster", four)):
        with pytest.raises(C.SafetyError):
            _is_muzzle(slot, stats)


@pytest.mark.slow
@needs_frames
def test_blade_edge_reads_as_a_muzzle_type_piece(ocr):
    # piece 132 of a real scan stopped with "slot 'Blade Edge' and 4 stats disagree": the
    # Blade's Edge is its set-less 4-stat slot. Re-read a real 4-stat panel (OTs-14's muzzle) as one.
    img = load("clip1", "f_016")

    class SlotAs:
        def __init__(self, slot):
            self.slot = slot

        def line(self, im, box, **kw):
            return (self.slot, 0.9) if tuple(box) == tuple(L.ST_SLOT) else ocr.line(im, box, **kw)

        def boxes(self, im, box, **kw):
            return ocr.boxes(im, box, **kw)

    orig = ST._name
    ST._name = lambda im, o: "[Blade] Serrated Edge"
    try:
        for slot, ok, noted in (("Blade Edge", True, False), ("Blade Adjuster", False, False),
                                ("Special Link", False, False), ("Blade Hilt", True, True)):
            p = ST.read_storeroom_panel(img, SlotAs(slot))
            assert (p.problems == []) == ok, (slot, p.problems)
            assert any(n.startswith("slot ") for n in p.notes) == noted, (slot, p.notes)
            assert len(p.stats) == 4 and p.set_name is None
            if ok:
                assert p.is_muzzle and p.boosts == OTS["boosts"]
                rec = panel_record(p)
                assert rec["slot"] == slot and len(rec["stats"]) == 4 and rec["set_name"] is None
    finally:
        ST._name = orig


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("name", ["sc_blank_46", "sc_blank_53", "sc_blank_67", "sc_fade_32", "sc_fade_48",
                                  "sc_fade_55", "sc_fade_64"])
def test_half_drawn_panels_are_refused(ocr, name):
    assert ST.read_storeroom_panel(load("app", name), ocr).problems


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("name", ["sc_soft_22", "sc_soft_24", "sc_soft_26", "sc_soft_34", "sc_soft_50"])
def test_late_fade_frames_are_read_right_or_refused(ocr, name):
    p = ST.read_storeroom_panel(load("app", name), ocr)
    if not p.problems:
        _check(p, GROUND_TRUTH[name.replace("soft_", "")])


@needs_frames
def test_grid_rows_and_selection():
    want = {  # frame: (row tops, selected (col, top))
        "sc_17": ([165, 293, 420, 547, 674], (0, 165)), "sc_26": ([165, 293, 420, 547, 674, 801], (4, 165)),
        "sc_48": ([258, 385, 512, 639, 767], (3, 767)), "sc_57": ([258, 385, 512, 639, 767], (8, 767)),
        "sc_63": ([216, 343, 470, 597, 724, 852], (0, 343)), "sc_69": ([216, 343, 470, 597, 724, 852], (4, 343)),
    }
    for name, (tops, sel) in want.items():
        img = load("app", name)
        got = ST.row_tops(img)
        assert got[:len(tops)] == tops, (name, got)
        assert [(c, t) for t in got for c in range(9) if ST.is_selected(img, c, t)] == [sel], name
        assert all(ST.tile_present(img, c, t) for t in got for c in range(9))
    # while the panel is blank the frame isn't drawn yet
    assert not any(ST.is_selected(load("app", "sc_blank_46"), c, 767) for c in range(9))
    # a row cut off by the top of the list is not a row
    assert ST.row_tops(load("app", "sc_42"))[0] == 258


@needs_frames
def test_measure_shift_on_recorded_scrolls():
    a, b, c, d = (load("app", "sc_move_" + k) for k in "abcd")
    assert ST.measure_shift(a, b, 580)[0] == 162
    assert ST.measure_shift(c, d, 580)[0] == 551
    assert ST.measure_shift(a, a, 580)[0] == 0
    assert ST.measure_shift(a, d, 580)[0] is None          # 713 px: too far to follow, refused
    m1, m2 = load("app", "sc_move_m1"), load("app", "sc_move_m2")
    assert ST.measure_shift(a, m1, 580)[0] == 85            # mid-glide shots still match
    assert ST.measure_shift(c, m2, 580)[0] == 388


@pytest.mark.slow
@needs_frames
def test_setup_checks_read_a_real_screen(ocr):
    img = load("app", "sc_17")
    assert ST.read_own(img, ocr) == (1197, 1800)
    assert "Locked" in ST.read_chip(img, ocr)
    assert "Acquisition Order" in ST.read_sort(img, ocr)


# ---- the scan, on the model of the list ---------------------------------------------------------------

_RUN = itertools.count(1)


def _scan(tmp_path, ocr, desk, limit=None, resume=False):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    log = StepLog(str(tmp_path / ("runs%d" % next(_RUN))), "scan")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0), pause_key=s.key_pause)
    ctrl.sleep = lambda sec: ctrl.check_stop()            # the model needs no real waiting
    desk.is_paused = lambda: ctrl.paused
    db = Db(str(tmp_path / "a.sqlite"))
    out = Runner(ctrl, s, log, db=db).scan_storeroom(limit, resume)
    log.close(out)
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        text = f.read()
    return out, db, text


def _expect(desk, i):
    return PANELS[desk.panel_of(i)]


def _check_saved(desk, db, sc):
    """Every saved piece is the piece at its place in the model's list, read right."""
    rows = db.scan_pieces(sc["id"])
    assert [r["pos"] for r in rows] == list(range(1, len(rows) + 1))
    for r in rows:
        i = r["pos"] - 1
        want = _expect(desk, i)
        assert (r["row"], r["col"]) == (i // 9 + 1, i % 9 + 1)
        assert (r["name"], r["slot"], r["set_name"], r["equipped_by"], r["locked"]) == (
            want["name"], want["slot"], want["set"], want.get("equipped"), 1), (r["pos"], r["name"], want["name"])
        assert [(x[0], x[1]) for x in r["stats"]] == [tuple(x) for x in want["stats"]]
        if "boosts" in want:
            assert r["calibrated"] == 1 and r["total"] == sum(want["boosts"].values())
            assert {x[0]: (x[2], x[3]) for x in r["stats"]} == {k: (want["bases"][k], want["boosts"][k])
                                                               for k in want["bases"]}
        else:
            assert r["calibrated"] == 0 and r["total"] is None
    return rows


@pytest.mark.slow
@needs_frames
@pytest.mark.parametrize("kw", [
    dict(n=86, start_offset=300),                          # starts scrolled down; short last row
    dict(n=90, px_per_notch=37),                           # small wheel steps; full last row
    dict(n=120, px_per_notch=250, start_offset=600, glide=8),
    dict(n=100, px_per_notch=163, glide=12),
])
def test_scan_reads_every_piece_once_in_order(tmp_path, ocr, kw):
    desk = StoreroomSim(**kw)
    out, db, text = _scan(tmp_path, ocr, desk)
    assert out.startswith("scan complete: read %d pieces" % desk.n), out + "\n" + text[-3000:]
    assert desk.misclicks == [] and desk.clicks == list(range(desk.n))
    sc = db.latest_scan()
    assert (sc["status"], sc["own"], sc["pieces"], sc["filter"], sc["sort"]) == (
        "complete", desk.n, desk.n, "Locked", "Acquisition Order")
    rows = _check_saved(desk, db, sc)
    assert len(rows) == desk.n
    assert text.count(" read     #") == desk.n


@pytest.mark.slow
@needs_frames
def test_scan_stops_on_an_unlocked_piece(tmp_path, ocr):
    desk = StoreroomSim(n=86, panel_for={40: "sc_01"})
    out, db, text = _scan(tmp_path, ocr, desk)
    assert out.startswith("STOPPED, needs a look: piece 41 (row 5, column 5) reads as NOT locked"), out
    assert "40 pieces read and saved. Press Scan and pick Continue" in out
    assert desk.clicks == list(range(41)) and desk.misclicks == []
    sc = db.latest_scan()
    assert sc["status"] == "stopped" and sc["pieces"] == 40


@pytest.mark.slow
@needs_frames
def test_scan_with_a_count_mismatch_is_partial(tmp_path, ocr):
    desk = StoreroomSim(n=86, own_text="Own 87/1800")
    out, db, _ = _scan(tmp_path, ocr, desk)
    assert out.startswith("scan finished, NOT complete: read 86 pieces") and "the game says 87" in out, out
    assert db.latest_scan()["status"] == "partial"


@pytest.mark.slow
@needs_frames
def test_scan_limit(tmp_path, ocr):
    desk = StoreroomSim(n=86)
    out, db, _ = _scan(tmp_path, ocr, desk, limit=20)
    assert "stopped after 20 pieces as asked" in out, out
    assert desk.clicks == list(range(20))
    assert db.latest_scan()["pieces"] == 20


@pytest.mark.slow
@needs_frames
def test_scan_refuses_a_wheel_turn_too_big_to_follow(tmp_path, ocr):
    desk = StoreroomSim(n=200, px_per_notch=700)
    out, db, _ = _scan(tmp_path, ocr, desk)
    # the model repeats its tiles every 5 rows (636 px), so the image match finds a look-alike 64 px move;
    # the selected piece's frame is not where that move puts it, so the scan stops before a wrong click
    assert out.startswith("STOPPED, needs a look: lost track of the list"), out
    assert desk.clicks == list(range(54)) and desk.misclicks == []


@pytest.mark.slow
@needs_frames
def test_scan_needs_the_locked_filter(tmp_path, ocr):
    desk = StoreroomSim(n=30)
    desk.chip[:] = (40, 38, 34)                           # no filter chip
    out, db, _ = _scan(tmp_path, ocr, desk)
    assert out.startswith("STOPPED, needs a look: the list isn't filtered to Locked only"), out
    assert desk.clicks == [] and desk.wheels == []


# ---- pausing and continuing ------------------------------------------------------------------------------

class _Desk:
    def __init__(self):
        self.down = []

    def key_down(self, name):
        return name in self.down


def test_pause_is_a_stop_outside_the_scan():
    ctrl = Controller(_Desk(), None, None)
    ctrl.request_pause("Pause button")
    assert ctrl.stopped and not ctrl.paused
    ctrl2 = Controller(_Desk(), None, None)
    ctrl2.pausable = True
    ctrl2.request_pause("Pause button")
    assert ctrl2.paused and not ctrl2.stopped
    with pytest.raises(C.Paused):
        ctrl2.check_pause()


@needs_frames
def test_same_piece_tells_pieces_apart(ocr):
    p17 = ST.read_storeroom_panel(load("app", "sc_17"), ocr)
    p48 = ST.read_storeroom_panel(load("app", "sc_48"), ocr)
    p45 = ST.read_storeroom_panel(load("app", "sc_45"), ocr)
    rec = panel_record(p17)
    assert SCAN.same_piece(p17, rec) is None
    assert "stats" in SCAN.same_piece(p48, rec)           # same name, other stats
    assert SCAN.same_piece(p45, rec) is not None          # another muzzle
    lower = dict(rec, stats=[[x[0], x[1], x[2] - 3 if x[0] == "Attack" else x[2], x[3]] for x in rec["stats"]])
    assert "Attack base 24, before 21" in SCAN.same_piece(p17, lower)    # same name and stats, other base
    assert SCAN.same_piece(p17, dict(lower, unsure=["Attack"])) is None   # unless that base was unsure
    shown = dict(rec, stats=[[x[0], x[1] + 5, x[2], x[3]] for x in rec["stats"]], equipped_by="Klukai")
    assert SCAN.same_piece(p17, shown) is None            # values and owner may change (calibrated, equipped)
    other = dict(rec, name=rec["name"].replace("[AR]", "[SG]"), weapon="SG")
    assert SCAN.same_piece(p17, other) is not None


@pytest.mark.slow
@needs_frames
def test_scan_pause_carries_on_exactly_where_it_was(tmp_path, ocr):
    desk = StoreroomSim(n=86, hand=dict(after=30))        # the player takes the mouse to another screen, then F9
    out, db, text = _scan(tmp_path, ocr, desk)
    assert out.startswith("scan complete: read 86 pieces") and "paused 1 time" in out, out + text[-2000:]
    assert desk.go_presses == 1
    assert desk.clicks == list(range(86)) and desk.misclicks == []     # not one extra click
    assert "carrying on from piece 31" in text
    _check_saved(desk, db, db.latest_scan())


@pytest.mark.slow
@needs_frames
def test_scan_pause_rechecks_when_the_list_moved(tmp_path, ocr, monkeypatch):
    monkeypatch.setattr(SCAN, "PANEL_TIMEOUT", 1.0)
    # while the 40th piece's panel is up, the player scrolls the list and clicks another piece, then F9
    desk = StoreroomSim(n=86, hand=dict(after=40, scroll=250, select=5))
    out, db, text = _scan(tmp_path, ocr, desk)
    assert out.startswith("scan complete: read 86 pieces") and "paused 1 time" in out, out + text[-2000:]
    # back to the top: one check per row already read (rows 1-4), then row 5 again (piece 40 wasn't saved)
    assert desk.clicks == list(range(40)) + [8, 17, 26, 35] + list(range(36, 86)), desk.clicks
    assert desk.misclicks == []
    assert "re-checked on the way down" in text
    _check_saved(desk, db, db.latest_scan())


@pytest.mark.slow
@needs_frames
def test_scan_continues_after_a_stop(tmp_path, ocr):
    out1, db, _ = _scan(tmp_path, ocr, StoreroomSim(n=86), limit=20)
    assert "stopped after 20 pieces as asked" in out1
    assert db.resumable_scan()["id"] == 1
    desk = StoreroomSim(n=86)
    out, db, text = _scan(tmp_path, ocr, desk, resume=True)
    assert out.startswith("scan complete: read 86 pieces"), out + text[-2000:]
    assert "16 carried over from scan #1" in out
    # rows 1-2 are checked by their last piece; row 3 (pieces 19-27) is read whole, then the rest
    assert desk.clicks == [8, 17] + list(range(18, 86)) and desk.misclicks == []
    sc = db.latest_scan()
    assert (sc["id"], sc["status"], sc["pieces"]) == (2, "complete", 86)
    rows = _check_saved(desk, db, sc)
    assert [r["pos"] for r in rows if "carried over from scan #1" in (r["notes"] or "")] == \
        [p for p in range(1, 18) if p != 9]
    assert db.resumable_scan() is None


@pytest.mark.slow
@needs_frames
def test_scan_continue_reads_new_pieces_at_the_top(tmp_path, ocr):
    _scan(tmp_path, ocr, StoreroomSim(n=86), limit=20)
    desk = StoreroomSim(ids=[200, 201, 202] + list(range(86)))       # 3 new pieces since, newest first
    out, db, text = _scan(tmp_path, ocr, desk, resume=True)
    assert out.startswith("scan complete: read 89 pieces"), out + text[-2000:]
    assert "shows 89 now, 3 more" in text
    assert desk.clicks == list(range(9)) + [17] + list(range(18, 89)) and desk.misclicks == []
    _check_saved(desk, db, db.latest_scan())


@pytest.mark.slow
@needs_frames
def test_scan_continue_stops_when_the_list_changed(tmp_path, ocr):
    _scan(tmp_path, ocr, StoreroomSim(n=86), limit=60)
    ids = list(range(86))
    ids.remove(40)                                       # one piece unlocked, another locked: same count
    ids.insert(19, 300)
    desk = StoreroomSim(ids=ids)
    out, db, _ = _scan(tmp_path, ocr, desk, resume=True)
    assert out.startswith("STOPPED, needs a look: piece 27 (row 3, column 9) isn't the piece read there before"), out
    assert "can't be continued" in out
    assert desk.clicks == [8, 17, 26]
    assert db.latest_scan()["status"] == "mismatch" and db.resumable_scan() is None


@pytest.mark.slow
@needs_frames
def test_scan_continue_refuses_when_pieces_were_removed(tmp_path, ocr):
    _scan(tmp_path, ocr, StoreroomSim(n=86), limit=20)
    desk = StoreroomSim(n=80)
    out, db, _ = _scan(tmp_path, ocr, desk, resume=True)
    assert out.startswith("STOPPED, needs a look: can't continue scan #1: the game shows 80"), out
    assert desk.clicks == [] and desk.wheels == []
    assert db.resumable_scan()["id"] == 1
