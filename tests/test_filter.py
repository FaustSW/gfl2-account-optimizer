"""Find planned pieces through the Storeroom's filter, and start on an open calibration screen.
Walking the Locked list one screen at a time is too slow, so the runs go: open filter -> weapon type ->
calibrated or not -> locked -> 3-piece set -> region. If the calibration screen is already open on the
planned piece (same name and stats), the run starts there.

- Reading the popup: on real frames (EasyOCR), every option is read with its place and whether it is
  chosen; section titles and half-hidden buttons are never offered for a click.
- The flow, on the model of the Storeroom with its filter (filtersim.FilterSim): the weapon type is picked
  from the diamond's list, the popup is Reset, scrolled to the top and the options are chosen top to bottom,
  each checked dark blue; Confirm; the short list is read where the scan's order puts the piece, and the
  piece must be the planned one. Look-alikes are told apart by order, only when the list has as many as the
  scan. At the end the filter is back to Locked only.
- A piece open in the calibration screen is calibrated first when it is exactly one of the picked pieces.
"""
from __future__ import annotations

import inspect
import itertools
import json
import os
import random
import re

import numpy as np
import pytest

import simdesk

from gfl2attach import control as C
from gfl2attach import filterfind as FF
from gfl2attach import find as FIND
from gfl2attach import layout as L
from gfl2attach import planner as P
from gfl2attach import readers as R
from gfl2attach import scan as SCAN
from gfl2attach import screens as SC
from gfl2attach import settings as SETTINGS
from gfl2attach import storeroom as ST
from gfl2attach.control import Controller
from gfl2attach.db import Db
from gfl2attach.runner import SUPERVISE_ALL, SUPERVISE_NONE, Runner
from gfl2attach.steplog import StepLog

HAVE = (simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "sc_move_d"))
        and os.path.exists(simdesk.frame_path("app", "s4_popup1")))
HAVE_FILTER = os.path.exists(simdesk.frame_path("filter", "f_014"))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")
needs_filter_frames = pytest.mark.skipif(not HAVE_FILTER, reason="recorded filter-screen frames are not available")

if HAVE:
    from filtersim import FilterSim
    from findsim import seed_scan

RED_DOT = "[AR] Red Dot Device"
# piece id k shows panel k % 23 of storesim.PANEL_ORDER: with 86 pieces the Red Dot Device (sc_50, calibrated
# 430%) sits at places 14, 37, 60, 83 (four look-alikes) and the Compact Suppressor at 640% (sc_48, done) at
# 13, 36, 59, 82. With 23 pieces there is one of each: the Red Dot Device at 14, the Holo Sight (sc_37) at 10.


# ---- no game needed ------------------------------------------------------------------------------------

def test_the_finders_send_only_these_inputs():
    scan_src = inspect.getsource(SCAN)
    find_src = inspect.getsource(FIND) + inspect.getsource(FF)
    assert "store_calibrate" not in scan_src and "filter_" not in scan_src and "store_filter" not in scan_src
    names = set(re.findall(r'ctrl\.(?:click|scroll)\(\s*"(\w+)"', find_src + scan_src))
    assert names == {"store_cell", "store_scroll", "store_calibrate", "calib_back", "store_filter", "filter_type",
                     "filter_option", "filter_scroll", "filter_reset", "filter_confirm"}, names
    # never the popup's X, the chip's X, the sort buttons, Lock Plan, Details or the tabs
    for name in ("filter_option", "filter_reset", "filter_confirm", "filter_scroll"):
        t = C.TARGETS[name]
        assert t.screen == SC.FILTER_POPUP
        pts = [t.xy] if t.xy else [(t.area[0], t.area[1]), (t.area[2] - 1, t.area[3] - 1)]
        for p in pts:
            assert abs(p[0] - L.FP_CLOSE[0]) > 60 or abs(p[1] - L.FP_CLOSE[1]) > 60
    t = C.TARGETS["store_filter"]
    assert t.screen == SC.STOREROOM and C.deny_reason(SC.STOREROOM, *t.xy) is None
    for label in ("filter chip X", "sort order button", "sort list", "Lock Plan", "Details"):
        rect = dict(C.DENY[SC.STOREROOM])[label]
        assert not (rect[0] <= t.xy[0] < rect[2] and rect[1] <= t.xy[1] < rect[3])
    # an option button is only clicked when all 51 px of it are inside the scrolling area
    a = C.TARGETS["filter_option"].area
    assert a[1] - L.FP_BTN_HH >= L.FP_VIEW[1] and a[3] - 1 + L.FP_BTN_HH <= L.FP_VIEW[3]
    t = C.TARGETS["filter_type"]
    assert t.screen == SC.FILTER_MENU and t.area[0] == L.FM_CLICK_X


def test_want_labels_and_leaving_one_out():
    w = FF.Want(weapon="AR", calibrated=False, set_name="Summon Boost", region="AR Underbarrel")
    assert w.labels() == ["Not Calibrated", "Locked", "Summon Boost", "AR Underbarrel"]
    assert w.without("AR Underbarrel").labels() == ["Not Calibrated", "Locked", "Summon Boost"]
    assert w.without("Not Calibrated").labels() == ["Locked", "Summon Boost", "AR Underbarrel"]
    assert FF.Want(calibrated=True).labels() == ["Adjusted", "Locked"]
    assert FF.LOCKED_ONLY.labels() == ["Locked"] and FF.LOCKED_ONLY.weapon == "All"


def _rec(pos, name=RED_DOT, slot="AR Underbarrel", bases=(17, 40, 38), shown=None, cal=1, set_name="Summon Boost"):
    stats = ["Attack", "Crit Rate", "Attack Boost"]
    shown = shown or (46, 84, 95)
    return {"pos": pos, "name": name, "slot": slot, "weapon": "AR", "set_name": set_name,
            "stats": [[s, v, b, 0] for s, v, b in zip(stats, shown, bases)], "calibrated": cal, "unsure": []}


def test_records_alike_and_the_open_piece_match():
    a, b = _rec(14), _rec(37)
    assert FF.records_alike(a, b)
    assert not FF.records_alike(a, _rec(5, bases=(17, 40, 34)))
    assert not FF.records_alike(a, _rec(5, slot="AR Sight"))
    assert not FF.records_alike(a, _rec(5, set_name="Corrosion Boost"))
    cp = R.CalibPanel(name=RED_DOT, slot="AR Underbarrel", stats=[("Attack", 46), ("Crit Rate", 84), ("Attack Boost", 95)])
    recs = [a, b, _rec(60, shown=(46, 84, 96)), _rec(70, name="[AR] Internal Red Dot")]
    assert FF.open_piece_places(cp, recs, {}) == [14, 37]
    # the app calibrated #37 since: it shows other values now, so only #14 looks like the open piece
    linked = {37: {"bases": json.dumps({"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}),
                   "boosts": json.dumps({"Attack": 200, "Crit Rate": 110, "Attack Boost": 150})}}
    assert FF.open_piece_places(cp, recs, linked) == [14]


def test_chosen_color():
    img = np.zeros((1080, 1920, 3), np.uint8)
    img[:] = (205, 200, 201)
    assert not FF.is_chosen(img, 758, 500)
    img[475:526, 668:848] = (99, 83, 49)
    assert FF.is_chosen(img, 758, 500)


# ---- real frames ----------------------------------------------------------------------------------

@pytest.mark.slow
@needs_filter_frames
def test_reads_the_real_popup(ocr):
    def opts(name):
        img = simdesk.load("filter", name)
        assert SC.identify(img, ocr).name == SC.FILTER_POPUP
        assert not SC.is_screen(img, ocr, SC.STOREROOM)[0]
        return {(o.text, o.col): o for o in FF.popup_options(img, ocr)}

    o = opts("f_014")                                    # top of the popup: only the three sections' All chosen
    chosen = [o for o in FF.popup_options(simdesk.load("filter", "f_014"), ocr) if o.chosen]
    assert len(chosen) == 3 and all(FF.is_all(c.text) and c.col == 0 for c in chosen), chosen
    assert ("Not Calibrated", 2) in o and o[("Not Calibrated", 2)].whole and not o[("Not Calibrated", 2)].chosen
    assert ("Critical Damage", 0) in o and ("Defense Boost", 3) in o
    assert not any(k[0] in ("Attribute", "Rarity", "Calibrate", "Type") for k in o)   # section titles
    o = opts("f_030")
    assert ("Double Strategy", 2) in o and ("Shielded Recovery", 4) in o and ("Summon Boost", 1) in o
    assert not any(k[0] == "Combination" for k in o)
    o = opts("f_045")                                    # Corrosion Boost and three AR regions chosen
    chosen = sorted(k[0] for k, v in o.items() if v.chosen)
    assert chosen == ["AR Foregrip", "AR Sight", "AR Underbarrel", "Corrosion Boost"], chosen
    assert not o[("SG Link", 4)].whole and not o[("RF Bipod", 1)].whole          # cut off at the bottom
    o = opts("f_071")
    assert o[("Assembled Attachments", 2)].chosen and not o[("Locked", 1)].whole
    o = opts("f_115")
    assert o[("Adjusted", 1)].chosen and not o[("Not Calibrated", 2)].chosen


@pytest.mark.slow
@needs_filter_frames
def test_reads_the_real_weapon_type_list(ocr):
    # f_008/f_110: the filter recording; live_menu_a-c: real re-scan runs, the list opened over the
    # full Storeroom, where the tiles' icons show through the list (read as "SMGnE" with a wider box)
    for name in ("f_008", "f_110", "live_menu_a", "live_menu_b", "live_menu_c"):
        img = simdesk.load("filter", name)
        assert SC.is_screen(img, ocr, SC.FILTER_MENU)[0]
        for label, y in L.FM_ROWS:
            text, _ = ocr.line(img, (L.FM_TEXT_X[0], y - 18, L.FM_TEXT_X[1], y + 18))
            assert FF.is_all(text) if label == "All" else FF._norm(text) == FF._norm(label), (name, label, text)
    for name in ("f_001", "f_047", "f_014"):
        assert not SC.is_screen(simdesk.load("filter", name), ocr, SC.FILTER_MENU)[0]
    img = simdesk.load("filter", "f_047")                # a filtered list: Own 15/1800, still Acquisition Order
    assert SC.identify(img, ocr).name == SC.STOREROOM


# ---- on the model ----------------------------------------------------------------------------------------

_RUN = itertools.count(1)


def _go(tmp_path, ocr, desk, db, scan_id, places, supervise=SUPERVISE_NONE, max_batches=1):
    s = SETTINGS.load(str(tmp_path / "settings.ini"))
    log = StepLog(str(tmp_path / ("runs%d" % next(_RUN))), "findcal")
    ctrl = Controller(desk, ocr, log, stop_key=s.key_stop, go_key=s.key_go, pace=(0.0, 0.0), rng=random.Random(1),
                      settle=(0.05, 8.0), pause_key=s.key_pause)
    ctrl.sleep = lambda sec: ctrl.check_stop()
    run = Runner(ctrl, s, log, db=db)
    asks = []

    def on_step(kind, msg):
        if kind == "ask":
            asks.append(msg)
            ctrl.press_go()

    log.kind_listeners.append(on_step)
    out = run.calibrate_pieces(scan_id, [{"pos": p, "label": "test %d" % p} for p in places], supervise, max_batches)
    log.close(out)
    with open(os.path.join(log.dir, "log.txt"), encoding="utf-8") as f:
        text = f.read()
    return out, text, asks


def _scanned(tmp_path, n=86):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = Db(str(tmp_path / "a.sqlite"))
    sid = seed_scan(db, FilterSim(n=n))
    return db, sid


def _locked_only(desk):
    return desk.weapon == "All" and desk._labels(desk.chosen) == ["Locked"]


@pytest.mark.slow
@needs_frames
def test_finds_a_look_alike_by_order_skips_a_done_piece_and_puts_the_filter_back(tmp_path, ocr):
    db, sid = _scanned(tmp_path)
    desk = FilterSim(n=86)
    out, text, asks = _go(tmp_path, ocr, desk, db, sid, [83, 36])
    assert out.startswith("finished 2 pieces: #83 did 1 batch as asked"), out + "\n" + text[-5000:]
    assert "#36 [AR] Compact Suppressor already done (640%), skipped" in out
    assert desk.all_misclicks == [], desk.all_misclicks
    assert desk.opened_ids == [82] and desk.backs == 1                  # id 82 is place 83
    assert [c.clicks for c in desk.cals] == [["batch", "to_one", "start", "restore"]]
    # the filters the app set: the Red Dot's, the Compact Suppressor's, then Locked only again
    got = [(w, desk._labels(ch)) for w, ch in desk.applied_log]
    assert got == [("AR", ["Adjusted", "Locked", "Summon Boost", "AR Underbarrel"]),
                   ("AR", ["Adjusted", "Locked", "AR Muzzle"]),
                   ("All", ["Locked"])], got
    assert _locked_only(desk)
    assert "number 4 of the 4 look-alikes, in the scan's order" in text
    assert asks == []
    # a later run calibrates #83's look-alike #14: its own record, linked to its own place
    out, text, _ = _go(tmp_path, ocr, FilterSim(n=86), db, sid, [14])
    assert out.startswith("finished 1 piece: #14 did 1 batch as asked"), out + "\n" + text[-4000:]
    links = {(x["scan_id"], x["pos"]): x["piece_id"] for x in db.links()}
    assert set(links) == {(sid, 83), (sid, 14)} and links[(sid, 83)] != links[(sid, 14)]


@pytest.mark.slow
@needs_frames
def test_a_unique_piece_is_read_where_the_scan_order_puts_it(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23)
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 did 1 batch as asked"), out + "\n" + text[-4000:]
    assert desk.all_misclicks == [] and desk.opened_ids == [13]
    assert desk.applied_log[0][0] == "AR"
    assert desk._labels(desk.applied_log[0][1]) == ["Adjusted", "Locked", "Summon Boost", "AR Underbarrel"]
    assert "found at place 1, where the scan's order puts it" in text
    assert desk.clicks == [0]                            # the one piece of the short list, clicked once
    assert _locked_only(desk)


@pytest.mark.slow
@needs_frames
def test_the_options_of_a_piece_that_isnt_calibrated(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, opens={"sc_37": "sc_50"})     # the model has one calibration screen: see the next test
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [10])                 # [SMG] Holo Sight, not calibrated
    assert desk.applied_log[0][0] == "SMG"
    assert desk._labels(desk.applied_log[0][1]) == ["Not Calibrated", "Locked", "Corrosion Boost", "SMG Sight"]
    assert "found at place 1, where the scan's order puts it" in text and desk.opened_ids == [9]


@pytest.mark.slow
@needs_frames
def test_the_open_calibration_screen_is_calibrated_first(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23)
    desk.cal = __import__("simdesk").Step4Sim()          # the game shows the Red Dot Device's calibration screen
    desk.cals.append(desk.cal)
    desk.screen = "cal"
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece (it was open in the calibration screen): #14 did 1 batch as asked"), \
        out + "\n" + text[-4000:]
    assert desk.clicks == [] and desk.applied_log == [] and desk.backs == 0 and desk.all_misclicks == []
    assert {(x["scan_id"], x["pos"]) for x in db.links()} == {(sid, 14)}


@pytest.mark.slow
@needs_frames
def test_the_open_piece_first_then_the_rest_through_the_filter(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23)
    desk.cal = __import__("simdesk").Step4Sim()
    desk.cals.append(desk.cal)
    desk.screen = "cal"
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [13, 14])          # #13 is the Compact Suppressor, done
    assert out.startswith("finished 2 pieces: #14 did 1 batch as asked"), out + "\n" + text[-4000:]
    assert "#13 [AR] Compact Suppressor already done (640%), skipped" in out
    assert desk.backs == 1 and desk.all_misclicks == [] and desk.opened_ids == []
    assert _locked_only(desk)


@pytest.mark.slow
@needs_frames
def test_an_open_piece_that_cant_be_told_apart_or_wasnt_picked_stops(tmp_path, ocr):
    db, sid = _scanned(tmp_path)                       # four Red Dot Devices with the same values
    desk = FilterSim(n=86)
    desk.cal = __import__("simdesk").Step4Sim()
    desk.cals.append(desk.cal)
    desk.screen = "cal"
    out, _, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("STOPPED, needs a look: the calibration screen shows [AR] Red Dot Device, which looks "
                          "exactly like scan places #14, #37, #60, #83"), out
    assert desk.cals[0].clicks == [] and db.pieces() == []
    db = Db(str(tmp_path / "c.sqlite"))
    sid = seed_scan(db, FilterSim(n=23))
    desk = FilterSim(n=23)
    desk.cal = __import__("simdesk").Step4Sim()
    desk.cals.append(desk.cal)
    desk.screen = "cal"
    out, _, _ = _go(tmp_path, ocr, desk, db, sid, [10])
    assert out.startswith("STOPPED, needs a look: the calibration screen shows #14 [AR] Red Dot Device, which "
                          "isn't one of the pieces picked (#10)"), out
    assert desk.cals[0].clicks == []


@pytest.mark.slow
@needs_frames
def test_new_pieces_since_the_scan(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    # two pieces locked since the scan, at the top: one of them another Holo Sight with the same stats
    desk = FilterSim(ids=[13 + 23, 2 + 23] + list(range(23)))
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("STOPPED, needs a look on piece 1 of 1 (#14 [AR] Red Dot Device, test 14): places [1, 2] "
                          "of the filtered list all look like #14"), out + "\n" + text[-3000:]
    assert desk.opened_ids == [] and desk.all_misclicks == []
    # with the new pieces something else, the piece is found
    desk = FilterSim(ids=[3 + 23, 2 + 23] + list(range(23)))
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 "), out + "\n" + text[-3000:]
    assert "2 pieces came in since" in text and desk.opened_ids == [13]


@pytest.mark.slow
@needs_frames
def test_a_missing_look_alike_stops(tmp_path, ocr):
    db, sid = _scanned(tmp_path)
    # the Red Dot at place 14 (id 13) was dismantled and another piece locked: same count, one twin fewer
    desk = FilterSim(ids=[300] + list(range(13)) + list(range(14, 86)))
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [37])
    assert out.startswith("STOPPED, needs a look on piece 1 of 1 (#37 [AR] Red Dot Device, test 37): the filtered "
                          "list"), out + "\n" + text[-3000:]
    assert "has 3 pieces looking like #37 [AR] Red Dot Device, where the scan had 4" in out
    assert desk.opened_ids == [] and db.pieces() == []
    assert "The Storeroom list is still filtered (weapon type AR" in out


@pytest.mark.slow
@needs_frames
def test_fewer_pieces_than_the_scan_saw_still_finds_the_piece_by_what_it_is(tmp_path, ocr):
    # the finder doesn't count the Locked list first (one trip to the filter per piece): a piece
    # gone since only means a longer look, and the piece is still told by name, slot, set, stats and bases
    db, sid = _scanned(tmp_path)
    desk = FilterSim(n=85)
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 did 1 batch as asked"), out + "\n" + text[-3000:]
    assert desk.opened_ids == [13]                        # place 14 is id 13
    # one trip to the filter for the piece (Adjusted + Locked + set + slot at once), one to put it back
    assert [(w, desk._labels(ch)) for w, ch in desk.applied_log] == [
        ("AR", ["Adjusted", "Locked", "Summon Boost", "AR Underbarrel"]), ("All", ["Locked"])]
    assert _locked_only(desk) and "still filtered" not in out


@pytest.mark.slow
@needs_frames
def test_another_filter_at_the_start_goes_straight_to_the_pieces_filter(tmp_path, ocr):
    # calibrated and Locked are picked in the same pass: no Locked-only trip first
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, weapon="SG", chosen={"Calibrate": ["Not Calibrated"], "Lock Status": ["Locked"]},
                     popup_scroll0=0)
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 "), out + "\n" + text[-3000:]
    assert [(w, desk._labels(c)) for w, c in desk.applied_log] == [
        ("AR", ["Adjusted", "Locked", "Summon Boost", "AR Underbarrel"]), ("All", ["Locked"])]
    assert "each piece's filter is set directly" in text
    assert _locked_only(desk) and desk.all_misclicks == []
    # a narrowed weapon type with the plain Locked chip shows fewer pieces than the scan: the same
    db, sid = _scanned(tmp_path / "b", n=23)
    desk = FilterSim(n=23, weapon="SG")
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 "), out + "\n" + text[-3000:]
    assert [(w, desk._labels(c)) for w, c in desk.applied_log][0] == (
        "AR", ["Adjusted", "Locked", "Summon Boost", "AR Underbarrel"])


@pytest.mark.slow
@needs_frames
def test_reset_that_closes_the_popup_and_an_option_the_popup_lacks(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, reset_closes=True, missing=["AR Underbarrel"])
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert out.startswith("finished 1 piece: #14 "), out + "\n" + text[-4000:]
    assert "Reset closed the Filter popup; opening it again" in text
    assert "the Filter popup has no option reading 'AR Underbarrel': left out" in text
    got = [desk._labels(c) for w, c in desk.applied_log]
    assert ["Adjusted", "Locked", "Summon Boost"] in got and got[-1] == ["Locked"], got
    assert desk.all_misclicks == [] and desk.opened_ids == [13] and _locked_only(desk)


@pytest.mark.slow
@needs_frames
def test_a_popup_that_wont_scroll_stops(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, popup_px=0, popup_scroll0=0)
    out, _, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert "the Filter popup's options didn't scroll with the mouse wheel" in out, out
    assert desk.opened_ids == [] and desk.all_misclicks == []


@pytest.mark.slow
@needs_frames
def test_the_weapon_type_list_left_open_refuses(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, start="menu")
    out, _, _ = _go(tmp_path, ocr, desk, db, sid, [14])
    assert "STOPPED" in out and desk.clicks == [] and desk.opened_ids == [], out


@pytest.mark.slow
@needs_frames
def test_the_wrong_piece_on_the_calibration_screen_stops_before_any_batch(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    desk = FilterSim(n=23, opens={"sc_37": "sc_50"})                      # the game opens another piece
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [10])
    assert "the calibration screen doesn't show the piece picked in the Storeroom" in out, out
    assert desk.opened_ids == [9] and desk.cals[0].clicks == [] and desk.backs == 0 and db.pieces() == []


@pytest.mark.slow
@needs_frames
def test_supervised_asks_before_opening_the_piece(tmp_path, ocr):
    db, sid = _scanned(tmp_path, n=23)
    out, text, asks = _go(tmp_path, ocr, FilterSim(n=23), db, sid, [14], supervise=SUPERVISE_ALL)
    assert out.startswith("finished 1 piece"), out + "\n" + text[-3000:]
    assert len(asks) == 3, asks
    assert asks[0].startswith("Found piece 1 of 1 (#14 [AR] Red Dot Device, test 14): [AR] Red Dot Device "
                              "(AR Underbarrel)") and "Open it in the calibration screen?" in asks[0]


@pytest.mark.slow
@needs_frames
def test_the_gold_check_carries_over_to_the_next_piece(tmp_path, ocr):
    db, sid = _scanned(tmp_path)
    desk = FilterSim(n=86)
    out, text, _ = _go(tmp_path, ocr, desk, db, sid, [83, 14])
    assert out.startswith("STOPPED, needs a look on piece 2 of 2 (#14 [AR] Red Dot Device, test 14): gold reads "
                          "39,464,617, but it should be 39,444,617 after the last batch. Before that: #83 did 1 "
                          "batch as asked"), out + "\n" + text[-3000:]
    assert desk.opened_ids == [82, 13] and desk.all_misclicks == []
    assert len(db.pieces()) == 1


@pytest.mark.slow
@needs_frames
def test_the_planner_shows_the_pieces_the_app_calibrated(tmp_path, ocr):
    db, sid = _scanned(tmp_path)
    for target in (83, 14):                             # one run each (see the gold check above)
        out, text, _ = _go(tmp_path, ocr, FilterSim(n=86), db, sid, [target])
        assert out.startswith("finished 1 piece"), out + "\n" + text[-3000:]
    # pretend the batches kept a new roll: the app's records now say 200/200/160 and 110/110/110
    rows = sorted(db.pieces(), key=lambda r: r["id"])
    links = {x["piece_id"]: x["pos"] for x in db.links()}
    for r, b in zip(rows, ({"Attack": 200, "Crit Rate": 200, "Attack Boost": 160},
                           {"Attack": 110, "Crit Rate": 110, "Attack Boost": 110})):
        db.con.execute("UPDATE pieces SET boosts=?, updated='2999-01-01 00:00:00' WHERE id=?", (json.dumps(b), r["id"]))
    db.con.commit()
    plan = P.plan_from_db(db, P.default_state())
    by_pos = {p.pos: p for p in plan.pieces}
    want = {links[rows[0]["id"]]: 560, links[rows[1]["id"]]: 330}
    for pos, total in want.items():
        assert by_pos[pos].updated_by_app and by_pos[pos].total == total, (pos, by_pos[pos])
    others = [p for p in plan.pieces if p.name == RED_DOT and p.pos not in want]
    assert others and all(p.total == 430 and not p.updated_by_app for p in others)
    assert "2 pieces updated from the app's own calibrations since the scan" in plan.notes


@needs_filter_frames
def test_finds_the_row_of_a_list_of_one_selected_piece():
    # seen on a real run: the filter left 1 piece, already selected; its orange frame lights up
    # the gap above it and no other tile shows the row, so "back to the top" saw no rows and stopped
    path = simdesk.frame_path("filter", "live_one_piece")
    if not os.path.exists(path):
        pytest.skip("frame not here")
    assert ST.row_tops(simdesk.load("filter", "live_one_piece")) == [L.ST_TOP0]
