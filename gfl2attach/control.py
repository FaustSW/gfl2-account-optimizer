"""Guarded input. The app can only click the targets named in TARGETS, each on exactly one screen.

Before every click or scroll:
  1. the stop flag is checked (F12, mouse in a screen corner, or the user moved the mouse; in the read-only
     Storeroom scan a moved mouse, F10 or another window in front pauses the run instead),
  2. a fresh screenshot must pass the strict check for the target's screen (screens.is_screen),
     plus the target's own extra check (e.g. the Batch button must look like the Batch button),
  3. the game must be the active window and the mouse must be where the app left it,
  4. the cursor moves there, and a second screenshot must pass the same checks again (the small area
     under the mouse, where the cursor and the button's hover glow are drawn, is taken from the
     first screenshot; everything else must still read right on the second one),
  5. only then the button goes down and up.
After the click the mouse is parked in an empty corner, so hover effects never change what is read.

Nothing here decides what to click; the runner does. This module only makes a wrong click impossible
to send on the wrong screen.
"""
from __future__ import annotations

import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import layout as L
from . import screens as SC
from .vision import BlankCapture, Rect

BLANK_GRACE = 4.0
PARK = (36, 1064)
MOVED_PX = 3
SETTLE_FAR = 60
CURSOR_BOX = (-12, -12, 56, 68)


class StopRequested(Exception):
    """The user stopped the run (F12, mouse in a corner, mouse moved, Stop button)."""


class SafetyError(Exception):
    """A check before an input failed. The app stops and leaves the game as it is."""


class Paused(Exception):
    """A pausable run (the Storeroom scan) was paused before an input."""


def _around(xy: Tuple[int, int], dx: int, dy: int) -> Rect:
    return (xy[0] - dx, xy[1] - dy, xy[0] + dx + 1, xy[1] + dy + 1)


def _center(r: Rect) -> Tuple[int, int]:
    return ((r[0] + r[2]) // 2, (r[1] + r[3]) // 2)


def _inside(rect: Rect, x: int, y: int) -> bool:
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


# ---- what may be clicked -------------------------------------------------------------------------

CAL_FODDER_GRID = (40, 90, 640, 985)
CAL_ADD_BOOST_ROW = (1380, 855, 1852, 905)
ST_GRID_AREA = (172, 156, 1303, L.ST_CLICK_MAX_Y + 1)
CAT_GRID_AREA = (172, 156, 1303, 989)            # reaches bottom row (center y~982) on tabs without a sort bar
KY_GRID_AREA = (172, L.KY_FULL_TOP + 40, 1303, L.KY_CLICK_MAX_Y + 1)

FO_CORE_AREA = getattr(
    L, "FO_CORE_AREA",
    (min(L.FO_CARD_X0) + L.FO_CARD_CORE[0], min(L.FO_CARD_Y0) + L.FO_CARD_CORE[1],
     max(L.FO_CARD_X0) + L.FO_CARD_CORE[2], max(L.FO_CARD_Y0) + L.FO_CARD_CORE[3]),
)
FO_APC_AREA = getattr(
    L, "FO_APC_AREA",
    (min(L.FO_CARD_X0) + L.FO_CARD_APC[0], min(L.FO_CARD_Y0) + L.FO_CARD_APC[1],
     max(L.FO_CARD_X0) + L.FO_CARD_APC[2], max(L.FO_CARD_Y0) + L.FO_CARD_APC[3]),
)
GD_HOME_SLOT_AREA = getattr(
    L, "GD_HOME_SLOT_AREA",
    (min(L.GD_HOME_SLOT_X) - 20, L.GD_HOME_SLOT_Y - 20,
     max(L.GD_HOME_SLOT_X) + 21, L.GD_HOME_SLOT_Y + 21),
)
GD_SLOT_AREA = getattr(
    L, "GD_SLOT_AREA",
    (min(L.GD_SLOT_X) - 20, L.GD_SLOT_Y - 20,
     max(L.GD_SLOT_X) + 21, L.GD_SLOT_Y + 21),
)
GD_WHEEL_XY = getattr(L, "GD_WHEEL", _center(L.GD_STRIP))
GD_FILTER_XY = getattr(L, "GD_FILTER", (64, 966))
GD_ACTION_XY = getattr(L, "GD_ACTION", _center(L.GD_ACTION_TEXT))

APC_LOAD_XY = getattr(L, "APC_LOAD", _center(L.APC_LOAD_TEXT))
APC_INPUT_XY = getattr(L, "APC_CODE_INPUT", _center(L.APC_CODE_BOX))
APC_CODE_CONFIRM_XY = getattr(L, "APC_CODE_CONFIRM", _center(L.APC_CODE_CONFIRM_TEXT))
APC_MOVE_BTN_XY = getattr(L, "APC_MOVE_BTN", _center(L.APC_MOVE_VAL))
APC_MOVE_DROP_AREA = getattr(L, "APC_MOVE_DROP", (1430, 188, 1865, 420))
APC_SKILL_AREA = getattr(
    L, "APC_SKILL_AREA",
    (L.APC_SKILL_X[0], L.APC_TABLE_AREA[1], L.APC_SKILL_X[1], L.APC_TABLE_BOTTOM),
)
APC_DROP_AREA = getattr(
    L, "APC_DROP_AREA",
    (L.APC_DROP_X[0], L.APC_TABLE_AREA[1], L.APC_DROP_X[1], min(L.APC_TABLE_BOTTOM + 30, 980)),
)
APC_CONFIRM_XY = getattr(L, "APC_CONFIRM", _center(L.APC_CONFIRM_RECT))
APC_CLOSE_XY = getattr(L, "APC_CLOSE", L.ED_CLOSE)


DENY: Dict[str, List[Tuple[str, Rect]]] = {
    SC.CALIB: [("Calibrate (single roll)", L.CAL_CALIBRATE_BTN_TEXT),
               ("Quick Selection", L.CAL_QUICK_SELECTION),
               ("fodder grid", CAL_FODDER_GRID),
               ("Add Boost Materials", CAL_ADD_BOOST_ROW),
               ("lock", _around(L.CAL_LOCK, 22, 22))],
    SC.EXTREME: [("minus column", (1710, 230, 1762, 780))],
    SC.BATCH_POPUP: [("slider", L.BP_SLIDER_RECT),
                     ("crystal box", _around(L.BP_BOX_CRYSTALS, 25, 25)),
                     ("early-stop box", _around(L.BP_BOX_EARLY_STOP, 25, 25))],
    SC.BATCH_RESULTS: [],
    SC.REVERT: [("Don't show this again today", L.RV_DONT_SHOW), ("Cancel", L.RV_CANCEL_RECT),
                ("close X", _around(L.RV_CLOSE, 30, 30))],
    SC.STOREROOM: [("Dismantle tab", L.ST_TAB_DISMANTLE), ("Craft tab", L.ST_TAB_CRAFT),
                   ("lock", _around(L.ST_LOCK, 24, 24)), ("Lock Plan", L.ST_LOCK_PLAN_RECT),
                   ("filter chip X", L.ST_CHIP_X_RECT), ("sort order button", L.ST_SORT_FLIP_RECT),
                   ("sort list", L.ST_SORT_TEXT), ("Details", L.ST_DETAILS_TEXT)],
    SC.FILTER_POPUP: [("close X", _around(L.FP_CLOSE, 40, 40))],
    SC.KEY_ROOM: [("Dismantle tab", L.ST_TAB_DISMANTLE), ("Craft tab", L.ST_TAB_CRAFT),
                  ("lock", _around(L.ST_LOCK, 24, 24)), ("Topologize", L.KY_TOPOLOGIZE_RECT),
                  ("sort", L.KY_SORT_RECT), ("Already Equipped", L.ST_EQUIPPED_BAR)],
    SC.CATALOG: [("Dismantle tab", L.ST_TAB_DISMANTLE), ("Craft tab", L.ST_TAB_CRAFT),
                 ("lock", _around(L.ST_LOCK, 24, 24)), ("Lock Plan", L.ST_LOCK_PLAN_RECT),
                 ("bottom-right action (Use/Details/Enhance)", L.CAT_ACTION_DENY),
                 ("sort bar", L.CAT_SORT_DENY)],
    SC.KEY_EVOLVE: [("Unlock Array row 1", (L.KE_UNLOCK_X[0], L.KE_ROW_Y[0] - 20, L.KE_UNLOCK_X[1] - 34, L.KE_ROW_Y[0] + 20))] +
                   [("Reset Stat Array row %d" % (i + 1), (L.KE_RESET_ARRAY_X[0], y - 62, L.KE_RESET_ARRAY_X[1], y - 18))
                    for i, y in enumerate(L.KE_ROW_Y)] +
                   [("minus row %d" % (i + 1), (L.KE_MINUS_X - 18, y - 18, L.KE_MINUS_X + 18, y + 18))
                    for i, y in enumerate(L.KE_ROW_Y)] +
                   [("lock", _around(L.KE_LOCK, 22, 22)), ("material tiles", L.KE_MATERIAL_TILES)],
    SC.KEY_ARRAY: [("Cancel", L.KE_ARRAY_CANCEL), ("close X", _around(L.KE_ARRAY_CLOSE, 30, 30))],
    SC.FILTER_MENU: [],
    SC.PRESET: [("Use Refitting Room settings", L.FO_REFIT), ("rename", L.FO_RENAME), ("add bar", L.FO_ADD_BAR),
                ("back arrow", _around(L.BACK, 45, 40))],
    SC.EDITOR: [("lock", L.ED_LOCK), ("compare", L.ED_COMPARE), ("notes", L.ED_NOTES),
                ("sort list and order", L.ED_SORT_AREA), ("filter chip X", L.ED_CHIP_X), ("Weapon Attachments tab", L.ED_TABS),
                ("doll and preset name", L.ED_TOP)],
    SC.GD_HOME: [("Remove All", L.GD_HOME_RA_RECT), ("Quick Equip", L.GD_HOME_QE_TEXT)],
    SC.GD_STRIP: [("Expand", L.GD_EXPAND_RECT)],
    SC.APC_SCREEN: [x for x in (
        ("Reset Plan", getattr(L, "APC_RESET_RECT", None)),
        ("Update Fixed Key checkbox", getattr(L, "APC_UPDATE_KEYS_RECT", None)),
    ) if x[1] is not None],
    SC.APC_CODE: [x for x in (
        ("Cancel", getattr(L, "APC_CODE_CANCEL", None)),
        ("close X", _around(L.APC_CODE_CLOSE, 30, 30) if hasattr(L, "APC_CODE_CLOSE") else None),
    ) if x[1] is not None],
    SC.SELECT_DOLLS: [("sort and filter", L.SD_SORT), ("element tabs", L.SD_TABS_OTHER), ("banner", L.SD_BANNER)],
    SC.SYNC_POPUP: [("Synchronize", L.SY_SYNC_RECT), ("use Refitting Room check", L.SY_CHECK),
                    ("part checks", L.SY_ROW_CHECKS), ("Refitting Room toggle", L.SY_TOGGLE),
                    ("portraits", L.SY_PORTRAITS)],
    SC.NOTICE: [("Cancel", L.NT_CANCEL), ("Don't show this again today", L.NT_DONT_SHOW),
                ("close X", _around(L.NT_CLOSE, 30, 30))],
}

FP_OPTION_AREA = (L.FP_COL_CX[0] - L.FP_BTN_HW + 20, L.FP_VIEW[1] + 2 + L.FP_BTN_HH,
                  L.FP_COL_CX[-1] + L.FP_BTN_HW - 19, L.FP_VIEW[3] - 2 - L.FP_BTN_HH + 1)

NO_INPUT_SCREENS = (SC.SINGLE_RESULT, SC.BATCH_RUNNING, SC.UNKNOWN)


@dataclass(frozen=True)
class Target:
    name: str
    screen: str
    xy: Optional[Tuple[int, int]]
    what: str
    area: Optional[Rect] = None
    wheel: bool = False
    glow: Tuple[int, int] = (0, 0)


def _grow(rect: Rect, dx: int, dy: int) -> Rect:
    return (rect[0] - dx, rect[1] - dy, rect[2] + dx, rect[3] + dy)


def _union(a: Rect, b: Rect) -> Rect:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _clip(r: Rect) -> Rect:
    return (max(0, r[0]), max(0, r[1]), min(L.CLIENT_W, r[2]), min(L.CLIENT_H, r[3]))


_T = [
    Target("batch_button", SC.CALIB, L.CAL_BATCH_BTN, "Batch Calibration button", glow=(40, 40)),
    Target("calib_back", SC.CALIB, L.BACK, "back arrow", glow=(40, 30)),
    Target("calib_extreme", SC.CALIB, (1218, 1010), "Extreme Calibration button (opens Extreme view)",
           glow=(140, 26)),
    Target("ext_plus", SC.EXTREME, None, "plus (one Extreme Calibration step)",
           area=(1805, 230, 1860, 780), glow=(22, 22)),
    Target("ext_commit", SC.EXTREME, (1618, 1018), "Extreme Calibration (commit)", glow=(220, 28)),
    Target("ext_dismiss", SC.EXTREME_DONE, (960, 1015), "Click anywhere to continue (dismiss Extreme result)",
           glow=(180, 24)),
    Target("ext_back", SC.EXTREME, L.BACK, "back arrow from Extreme Calibration", glow=(40, 30)),
    Target("ext_max_back", SC.EXTREME_MAXED, L.BACK, "back arrow from maxed Extreme Calibration view", glow=(40, 30)),
    Target("popup_minus", SC.BATCH_POPUP, L.BP_MINUS, "minus (one roll fewer)", glow=(32, 32)),
    Target("popup_plus", SC.BATCH_POPUP, L.BP_PLUS, "plus (one roll more)", glow=(32, 32)),
    Target("popup_to_one", SC.BATCH_POPUP, L.BP_TO_ONE, "button left of minus (labeled Max; sets 1 roll)",
           glow=(40, 22)),
    Target("popup_to_ten", SC.BATCH_POPUP, L.BP_TO_TEN, "button right of plus (labeled Min; sets 10 rolls)",
           glow=(40, 22)),
    Target("popup_chips_box", SC.BATCH_POPUP, L.BP_BOX_CHIPS, "orange chip box", glow=(26, 26)),
    Target("popup_cancel", SC.BATCH_POPUP, L.BP_CANCEL, "Cancel", glow=(150, 34)),
    Target("popup_start", SC.BATCH_POPUP, L.BP_START, "Batch Calibration (start)", glow=(150, 34)),
    Target("results_tick", SC.BATCH_RESULTS, None, "checkbox",
           area=(L.RES_CHECK_X, L.RES_LIST_TOP + 14, L.RES_CHECK_X + 1, L.RES_LIST_BOTTOM - 14), glow=(22, 22)),
    Target("results_restore", SC.BATCH_RESULTS, L.RES_RESTORE, "Restore", glow=(175, 34)),
    Target("results_confirm", SC.BATCH_RESULTS, L.RES_CONFIRM, "Confirm", glow=(175, 34)),
    Target("revert_confirm", SC.REVERT, L.RV_CONFIRM, "Confirm in the Revert/Update Calibration dialog", glow=(175, 34)),
    Target("store_cell", SC.STOREROOM, None, "Storeroom grid cell", area=ST_GRID_AREA, glow=(64, 64)),
    Target("store_scroll", SC.STOREROOM, (737, 540), "Storeroom grid (mouse wheel)", wheel=True),
    Target("cat_tab", SC.CATALOG, None, "Storeroom sidebar tab", area=L.CAT_TAB_AREA, glow=(46, 36)),
    Target("cat_cell", SC.CATALOG, None, "Storeroom catalog tile", area=CAT_GRID_AREA, glow=(64, 64)),
    Target("cat_scroll", SC.CATALOG, (737, 540), "Storeroom catalog grid (mouse wheel)", wheel=True),
    Target("key_cell", SC.KEY_ROOM, None, "key tile", area=KY_GRID_AREA, glow=(64, 64)),
    Target("key_scroll", SC.KEY_ROOM, (737, 540), "key list (mouse wheel)", wheel=True),
    Target("key_evolve", SC.KEY_ROOM, L.KY_EVOLVE_CLICK, "Proceed to Evolution", glow=(150, 30)),
    Target("ke_plus", SC.KEY_EVOLVE, None, "plus (one Evolution step)",
           area=(L.KE_PLUS_X, L.KE_ROW_Y[0] - 2, L.KE_PLUS_X + 1, L.KE_ROW_Y[2] + 3), glow=(22, 22)),
    Target("ke_unlock", SC.KEY_EVOLVE, None, "Unlock Array (Unknown row)",
           area=(L.KE_UNLOCK_CLICK_X, L.KE_ROW_Y[1] - 2, L.KE_UNLOCK_CLICK_X + 1, L.KE_ROW_Y[2] + 3),
           glow=(65, 22)),
    Target("ke_array_box", SC.KEY_ARRAY, None, "Select Stat Array checkbox",
           area=L.KE_ARRAY_BOX_AREA, glow=(24, 24)),
    Target("ke_array_confirm", SC.KEY_ARRAY, L.KE_ARRAY_CONFIRM, "Confirm Select Stat Array", glow=(175, 34)),
    Target("ke_build", SC.KEY_EVOLVE, L.KE_BUILD, "Build", glow=(230, 26)),
    Target("ke_back", SC.KEY_EVOLVE, L.BACK, "back arrow", glow=(40, 30)),
    Target("store_calibrate", SC.STOREROOM, L.ST_CALIBRATE, "Calibrate (opens the calibration screen)",
           glow=(125, 30)),
    Target("store_filter", SC.STOREROOM, L.ST_FILTER, "filter button (diamond)", glow=(30, 30)),
    Target("filter_type", SC.FILTER_MENU, None, "weapon type in the filter list",
           area=(L.FM_CLICK_X, L.FM_AREA[1], L.FM_CLICK_X + 1, L.FM_AREA[3]), glow=(200, 26)),
    Target("fo_next", SC.PRESET, L.FO_NEXT, "next preset arrow", glow=(40, 50)),
    Target("fo_prev", SC.PRESET, L.FO_PREV, "previous preset arrow", glow=(40, 50)),
    Target("fo_select", SC.PRESET, L.FO_SELECT_BTN, "Select Dolls", glow=(125, 26)),
    Target("fo_save", SC.PRESET, L.FO_SAVE_BTN, "Save Preset", glow=(185, 26)),
    Target("sd_all", SC.SELECT_DOLLS, L.SD_TAB_ALL, "All tab", glow=(90, 28)),
    Target("sd_card", SC.SELECT_DOLLS, None, "doll card (adds or removes her)", area=L.SD_CLICK_AREA,
           glow=(210, 66)),
    Target("sd_scroll", SC.SELECT_DOLLS, L.SD_WHEEL, "doll list (mouse wheel)", wheel=True),
    Target("sd_confirm", SC.SELECT_DOLLS, L.SD_CONFIRM, "Confirm in Select Dolls", glow=(180, 34)),
    Target("sd_close", SC.SELECT_DOLLS, L.SD_CLOSE, "close Select Dolls (X)", glow=(30, 30)),
    Target("sync_close", SC.SYNC_POPUP, L.SY_CLOSE, "close the Refitting Room popup (X)", glow=(30, 30)),
    Target("notice_confirm", SC.NOTICE, L.NT_CONFIRM, "Confirm (Notice / Caution)", glow=(180, 34)),
    Target("fo_weapon", SC.PRESET, None, "a doll card's weapon box (opens her editor)", area=L.FO_WEAPON_AREA,
           glow=(45, 45)),
    Target("fo_core", SC.PRESET, None, "a doll card's Growth Data core box (opens Remolding)", area=FO_CORE_AREA,
           glow=(45, 45)),
    Target("fo_apc", SC.PRESET, None, "a doll card's Fire Control icon (opens Fire Control Presets)", area=FO_APC_AREA,
           glow=(40, 22)),
    Target("ed_slot", SC.EDITOR, None, "editor slot button (weapon, muzzle, set slots)", area=L.ED_SLOT_AREA,
           glow=(50, 50)),
    Target("ed_tile", SC.EDITOR, None, "editor list tile", area=L.ED_GRID, glow=(70, 70)),
    Target("ed_scroll", SC.EDITOR, L.ED_WHEEL, "editor list (mouse wheel)", wheel=True),
    Target("ed_filter", SC.EDITOR, L.ED_FILTER, "editor filter (diamond)", glow=(28, 28)),
    Target("ed_action", SC.EDITOR, L.ED_ACTION, "Equip / Mount", glow=(160, 28)),
    Target("ed_close", SC.EDITOR, L.ED_CLOSE, "close the editor (X)", glow=(30, 30)),
    Target("ed_helix", SC.EDITOR, L.ED_TAB_HELIX_BTN, "Neural Helix tab", glow=(110, 30)),
    Target("nh_slot", SC.EDITOR, None, "Neural Helix slot button", area=L.NH_SLOT_AREA, glow=(50, 50)),
    Target("gd_home_slot", SC.GD_HOME, None, "Remolding home slot", area=GD_HOME_SLOT_AREA, glow=(40, 40)),
    Target("gd_home_back", SC.GD_HOME, L.BACK, "back arrow from Remolding home", glow=(40, 30)),
    Target("gd_slot", SC.GD_STRIP, None, "Growth Data slot button", area=GD_SLOT_AREA, glow=(40, 40)),
    Target("gd_tile", SC.GD_STRIP, None, "Growth Data strip tile", area=L.GD_STRIP, glow=(60, 60)),
    Target("gd_scroll", SC.GD_STRIP, GD_WHEEL_XY, "Growth Data strip (mouse wheel)", wheel=True),
    Target("gd_filter", SC.GD_STRIP, GD_FILTER_XY, "Growth Data filter (diamond)", glow=(28, 28)),
    Target("gd_action", SC.GD_STRIP, GD_ACTION_XY, "Equip / Swap Growth Data", glow=(140, 28)),
    Target("gd_back", SC.GD_STRIP, L.BACK, "back arrow from Growth Data strip", glow=(40, 30)),
    Target("apc_load", SC.APC_SCREEN, APC_LOAD_XY, "Load Plan (opens Share Code popup)", glow=(110, 28)),
    Target("apc_input", SC.APC_CODE, APC_INPUT_XY, "Share Code text box", glow=(180, 40)),
    Target("apc_code_confirm", SC.APC_CODE, APC_CODE_CONFIRM_XY, "Confirm Share Code", glow=(160, 32)),
    Target("apc_move_btn", SC.APC_SCREEN, APC_MOVE_BTN_XY, "Movement Strategy dropdown", glow=(160, 24)),
    Target("apc_move_pick", SC.APC_SCREEN, None, "Movement Strategy option", area=APC_MOVE_DROP_AREA,
           glow=(160, 24)),
    Target("apc_skill_cell", SC.APC_SCREEN, None, "Fire Control skill dropdown cell", area=APC_SKILL_AREA,
           glow=(110, 24)),
    Target("apc_skill_pick", SC.APC_SCREEN, None, "Fire Control skill dropdown item", area=APC_DROP_AREA,
           glow=(110, 24)),
    Target("apc_confirm", SC.APC_SCREEN, APC_CONFIRM_XY, "Confirm Fire Control preset", glow=(150, 28)),
    Target("apc_close", SC.APC_SCREEN, APC_CLOSE_XY, "close Fire Control Presets (X)", glow=(30, 30)),
    Target("filter_option", SC.FILTER_POPUP, None, "Filter option", area=FP_OPTION_AREA, glow=(95, 30)),
    Target("filter_scroll", SC.FILTER_POPUP, L.FP_WHEEL, "Filter options (mouse wheel)", wheel=True),
    Target("filter_reset", SC.FILTER_POPUP, L.FP_RESET, "Reset in the Filter popup", glow=(175, 32)),
    Target("filter_confirm", SC.FILTER_POPUP, L.FP_CONFIRM, "Confirm in the Filter popup", glow=(175, 32)),
]
TARGETS: Dict[str, Target] = {t.name: t for t in _T}


def under_mouse(t: Target, x: int, y: int) -> Rect:
    cur = (x + CURSOR_BOX[0], y + CURSOR_BOX[1], x + CURSOR_BOX[2], y + CURSOR_BOX[3])
    gx, gy = t.glow
    return _clip(_union(cur, (x - gx, y - gy, x + gx + 1, y + gy + 1)))


def with_area_from(before: np.ndarray, after: np.ndarray, rect: Rect) -> np.ndarray:
    out = after.copy()
    x0, y0, x1, y1 = rect
    out[y0:y1, x0:x1] = before[y0:y1, x0:x1]
    return out


def deny_reason(screen: str, x: int, y: int) -> Optional[str]:
    for label, rect in DENY.get(screen, []):
        if _inside(rect, x, y):
            return label
    return None


def _self_check() -> None:
    for t in _T:
        if t.screen in NO_INPUT_SCREENS:
            raise AssertionError("target %s is on a no-input screen" % t.name)
        pts = [t.xy] if t.xy is not None else [(t.area[0], t.area[1]), (t.area[2] - 1, t.area[3] - 1)]
        for p in pts:
            r = deny_reason(t.screen, p[0], p[1])
            if r is not None:
                raise AssertionError("target %s at %s is inside the no-click area %r" % (t.name, p, r))
    px, py = PARK
    park_box = (px + CURSOR_BOX[0], py + CURSOR_BOX[1], px + CURSOR_BOX[2], py + CURSOR_BOX[3])
    for scr in DENY:
        if deny_reason(scr, px, py):
            raise AssertionError("PARK is inside a no-click area on %s" % scr)
    for name, scr in SC.SCREENS.items():
        for p in scr.probes:
            if _overlap(park_box, p.rect):
                raise AssertionError("the parked cursor would cover the %s probe of %s" % (p.name, name))
        if scr.bright is not None and _overlap(park_box, scr.bright[0]):
            raise AssertionError("the parked cursor would cover the brightness test of %s" % name)
    for rect in (L.CAL_STATS_AREA, L.CAL_CRYSTAL_COUNT, L.CAL_MATERIAL_COUNT, L.CAL_NAME, L.CAL_SLOT,
                 L.BP_COUNT, L.BP_EXPENDS, L.RES_LIST, L.ST_STATS_AREA, L.ST_NAME, L.ST_EQUIPPED, L.CAL_BATCH_BTN_RECT,
                 (L.RES_SCROLLBAR_X[0], 300, L.RES_SCROLLBAR_X[1], 965)):
        if _overlap(park_box, rect):
            raise AssertionError("the parked cursor would cover %s" % (rect,))


def _overlap(a: Rect, b: Rect) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


_self_check()


_TEMPLATE: Dict[str, np.ndarray] = {}


def _template(name: str) -> np.ndarray:
    if name not in _TEMPLATE:
        import cv2
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", name)
        img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise FileNotFoundError("missing asset %s" % path)
        _TEMPLATE[name] = img
    return _TEMPLATE[name]


def batch_button_score(img: np.ndarray, margin: int = 6) -> float:
    import cv2
    tpl = _template("batch_button.png")
    x0, y0, x1, y1 = L.CAL_BATCH_BTN_RECT
    gray = cv2.cvtColor(img[y0 - margin:y1 + margin, x0 - margin:x1 + margin], cv2.COLOR_BGR2GRAY)
    if gray.shape[0] < tpl.shape[0] or gray.shape[1] < tpl.shape[1]:
        return -1.0
    res = cv2.matchTemplate(gray, tpl, cv2.TM_CCOEFF_NORMED)
    return float(res.max())


def check_batch_button(img: np.ndarray) -> Optional[str]:
    s = batch_button_score(img)
    if s < 0.95:
        return "the square button right of Calibrate doesn't look like the Batch button (match %.2f)" % s
    return None


EXTRA_CHECKS: Dict[str, Callable[[np.ndarray], Optional[str]]] = {
    "batch_button": check_batch_button,
}


class Controller:
    """Sends guarded input to the game through a desktop object (desktop.WinDesktop or a test double)."""

    def __init__(self, desk, ocr, log, stop_key: str = "F12", go_key: str = "F9",
                 pace: Tuple[float, float] = (0.35, 0.8), rng: Optional[random.Random] = None,
                 sleep: Callable[[float], None] = time.sleep, settle: Tuple[float, float] = (1.0, 8.0),
                 pause_key: str = "F10"):
        self.desk = desk
        self.ocr = ocr
        self.log = log
        self.stop_key = stop_key
        self.go_key = go_key
        self.pause_key = pause_key
        self.pausable = False
        self._pause = threading.Event()
        self.pause_reason = ""
        self.pace_range = pace
        self.settle_times = settle
        self.rng = rng or random.Random()
        self._sleep = sleep
        self._stop = threading.Event()
        self._go = threading.Event()
        self.stop_reason = ""
        self._last_cursor: Optional[Tuple[int, int]] = None
        self._watchdog: Optional[threading.Thread] = None
        self._watch_alive = threading.Event()
        self.clicks = 0

    def request_stop(self, reason: str) -> None:
        if not self._stop.is_set():
            self.stop_reason = reason
            self._stop.set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def check_stop(self) -> None:
        if self._stop.is_set():
            raise StopRequested(self.stop_reason or "stopped")

    def press_go(self) -> None:
        self._go.set()

    def request_pause(self, reason: str) -> None:
        if not self.pausable:
            self.request_stop(reason)
            return
        if not self._pause.is_set():
            self.pause_reason = reason
            self._go.clear()
            self._pause.set()

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def check_pause(self) -> None:
        if self._pause.is_set():
            raise Paused(self.pause_reason or "paused")

    def hand_moved(self) -> Optional[str]:
        try:
            if not self.desk.is_foreground():
                return "another window is in front of the game"
            if self._last_cursor is not None:
                cx, cy = self.desk.cursor_screen()
                lx, ly = self._last_cursor
                if abs(cx - lx) > MOVED_PX or abs(cy - ly) > MOVED_PX:
                    return "the mouse was moved by hand (the app left it at %d,%d; it is at %d,%d)" % (lx, ly, cx, cy)
        except Exception:
            return None
        return None

    def wait_unpause(self) -> None:
        self.log.step("ask", "PAUSED (%s). Use the mouse and the game as you like. Press %s (or Go) to carry on, "
                      "%s to stop." % (self.pause_reason or "paused", self.go_key, self.stop_key))
        while not self._go.is_set():
            self.check_stop()
            self._sleep(0.05)
        self._go.clear()
        self._pause.clear()
        self.pause_reason = ""
        self.log.step("ok", "carrying on")
        t0 = time.time()
        while time.time() - t0 < 2.0:
            try:
                if not self.desk.key_down(self.go_key):
                    break
            except Exception:
                break
            self._sleep(0.05)
        self.check_stop()
        self.ensure_foreground()
        self.settle_mouse()
        self.check_pause()

    def start_watchdog(self, corners: bool = True) -> None:
        if self._watchdog is not None:
            return
        self._watch_alive.set()
        try:
            corner_pts = self.desk.primary_corners() if corners else []
        except Exception:
            corner_pts = []

        def run():
            pause_was_down = False
            while self._watch_alive.is_set() and not self._stop.is_set():
                try:
                    if self.desk.key_down(self.stop_key):
                        self.request_stop("%s pressed" % self.stop_key)
                        break
                    if self.desk.key_down(self.go_key):
                        self._go.set()
                    down = bool(self.pausable and self.pause_key and self.desk.key_down(self.pause_key))
                    if down and not pause_was_down:
                        if self._pause.is_set():
                            self._go.set()
                        else:
                            self.request_pause("%s pressed" % self.pause_key)
                    pause_was_down = down
                    if corner_pts:
                        cx, cy = self.desk.cursor_screen()
                        for px, py in corner_pts:
                            if abs(cx - px) <= 2 and abs(cy - py) <= 2:
                                self.request_stop("mouse pushed into a screen corner")
                                break
                except Exception as e:
                    self.request_stop("stop-key watchdog failed: %s" % e)
                    break
                time.sleep(0.05)

        self._watchdog = threading.Thread(target=run, name="stop-watchdog", daemon=True)
        self._watchdog.start()

    def stop_watchdog(self) -> None:
        self._watch_alive.clear()
        self._watchdog = None

    def sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while True:
            self.check_stop()
            left = end - time.time()
            if left <= 0:
                return
            self._sleep(min(0.05, left))

    def pace(self) -> None:
        self.sleep(self.rng.uniform(*self.pace_range))

    def wait_go(self, prompt: str, timeout: Optional[float] = None) -> None:
        self._go.clear()
        self.log.step("ask", "%s Press %s (or Go) and the app does it; %s stops without doing it." % (
            prompt, self.go_key, self.stop_key))
        start = time.time()
        while not self._go.is_set():
            self.check_stop()
            if timeout is not None and time.time() - start > timeout:
                raise SafetyError("no answer within %d s" % timeout)
            self._sleep(0.05)
        self._go.clear()
        self.log.step("ok", "go received")
        t0 = time.time()
        while time.time() - t0 < 2.0:
            try:
                if not self.desk.key_down(self.go_key):
                    break
            except Exception:
                break
            self._sleep(0.05)
        self.check_stop()
        self.ensure_foreground()
        self.settle_mouse()

    def grab(self):
        self.check_stop()
        return self.desk.grab()

    def identify(self, frame, expect: Sequence[str] = ()) -> SC.ScreenId:
        return SC.identify(frame.img, self.ocr, expect)

    def wait_for(self, wanted: Sequence[str], timeout: float, between: Sequence[str] = (),
                 stable: int = 2, poll: float = 0.25, unknown_ok: bool = True):
        deadline = time.time() + timeout
        last, count, seen = None, 0, []
        expect = list(wanted) + [s for s in between if s not in wanted]
        blank_since: Optional[float] = None
        while True:
            try:
                frame = self.grab()
            except BlankCapture:
                now = time.time()
                blank_since = blank_since if blank_since is not None else now
                if now - blank_since > BLANK_GRACE or now > deadline:
                    raise
                if not seen or seen[-1] != "blank":
                    seen.append("blank")
                last, count = None, 0
                self.sleep(poll)
                continue
            blank_since = None
            sid = self.identify(frame, expect)
            if not seen or seen[-1] != sid.name:
                seen.append(sid.name)
            if sid.name in wanted:
                count = count + 1 if sid.name == last else 1
                last = sid.name
                if count >= stable:
                    return frame, sid
            elif sid.name in between or (unknown_ok and sid.name == SC.UNKNOWN):
                last, count = sid.name, 0
            else:
                raise SafetyError("expected %s, but the game shows %s (seen: %s)" % (
                    " or ".join(wanted), sid.name, " > ".join(seen[-6:])))
            if time.time() > deadline:
                raise SafetyError("waited %.0f s for %s; the game shows %s (seen: %s)" % (
                    timeout, " or ".join(wanted), sid.name, " > ".join(seen[-6:])))
            self.sleep(poll)

    def _point(self, t: Target, at: Optional[Tuple[int, int]]) -> Tuple[int, int]:
        if t.xy is not None:
            if at is not None and tuple(at) != tuple(t.xy):
                raise SafetyError("target %s has a fixed position" % t.name)
            return int(t.xy[0]), int(t.xy[1])
        if at is None:
            raise SafetyError("target %s needs a position" % t.name)
        x, y = int(at[0]), int(at[1])
        if not _inside(t.area, x, y):
            raise SafetyError("%s position (%d, %d) is outside its allowed area %s" % (t.what, x, y, t.area))
        return x, y

    def _preconditions(self) -> None:
        self.check_stop()
        self.check_pause()
        if not self.desk.is_foreground():
            if self.pausable:
                self.request_pause("another window is in front of the game")
                self.check_pause()
            raise SafetyError("the game isn't the active window (another window took focus)")
        if self._last_cursor is not None:
            cx, cy = self.desk.cursor_screen()
            lx, ly = self._last_cursor
            if abs(cx - lx) > MOVED_PX or abs(cy - ly) > MOVED_PX:
                why = "the mouse was moved by hand (the app left it at %d,%d; it is at %d,%d)" % (lx, ly, cx, cy)
                if self.pausable:
                    self.request_pause(why)
                    self.check_pause()
                self.request_stop(why)
                self.check_stop()

    def _verify(self, t: Target, frame, verify: Optional[Callable[[np.ndarray], Optional[str]]],
                when: str) -> None:
        ok, ev = SC.is_screen(frame.img, self.ocr, t.screen)
        if not ok:
            raise SafetyError("not sending %s (%s): the game is not on the %s screen %s" % (
                t.what, when, t.screen, _short(ev)))
        extra = EXTRA_CHECKS.get(t.name)
        if extra is not None and when == "before moving":
            p = extra(frame.img)
            if p:
                raise SafetyError("not clicking %s: %s" % (t.what, p))
        if verify is not None:
            p = verify(frame.img)
            if p:
                raise SafetyError("not sending %s (%s): %s" % (t.what, when, p))

    def ensure_foreground(self) -> None:
        if self.desk.is_foreground():
            return
        if self.desk.activate():
            self.log.step("info", "brought the game window to the front")
            return
        raise SafetyError("couldn't bring the game to the front. Click the game's title bar, then start again")

    def park(self) -> None:
        f_origin = self.desk.origin()
        sx, sy = self.desk.to_screen(PARK[0], PARK[1], f_origin)
        self.desk.move_screen(sx, sy)
        self._last_cursor = (sx, sy)

    def settle_mouse(self) -> None:
        quiet, limit = self.settle_times
        self.park()
        t0 = last_move = time.time()
        nudges = 0
        while time.time() - last_move < quiet:
            self.check_stop()
            if time.time() - t0 > limit:
                why = ("the mouse kept moving at the start (the app put it back %d time%s). Take your hand off the "
                       "mouse once a run starts" % (nudges, "" if nudges == 1 else "s"))
                if self.pausable:
                    self.request_pause(why)
                    self.check_pause()
                self.request_stop(why)
                self.check_stop()
            self._sleep(0.05)
            cx, cy = self.desk.cursor_screen()
            lx, ly = self._last_cursor
            moved = max(abs(cx - lx), abs(cy - ly))
            if moved > SETTLE_FAR:
                why = "the mouse was moved by hand (the app left it at %d,%d; it is at %d,%d)" % (lx, ly, cx, cy)
                if self.pausable:
                    self.request_pause(why)
                    self.check_pause()
                self.request_stop(why)
                self.check_stop()
            if moved > MOVED_PX:
                nudges += 1
                self.park()
                last_move = time.time()
        if nudges:
            self.log.step("info", "the mouse was nudged %d time%s at the start (hand still on it?); the app put it "
                          "back and waited until it rested" % (nudges, "" if nudges == 1 else "s"))

    def _send(self, name: str, at: Optional[Tuple[int, int]], why: str,
              verify: Optional[Callable[[np.ndarray], Optional[str]]], wheel: int = 0, shot: bool = True,
              pace: Optional[Tuple[float, float]] = None, park: bool = True):
        t = TARGETS[name]
        if t.wheel != (wheel != 0):
            raise SafetyError("target %s is %s" % (name, "a wheel target" if t.wheel else "not a wheel target"))
        x, y = self._point(t, at)
        r = deny_reason(t.screen, x, y)
        if r is not None:
            raise SafetyError("(%d, %d) is inside the no-click area %r" % (x, y, r))
        self._preconditions()
        f1 = self.grab()
        self._verify(t, f1, verify, "before moving")
        sx, sy = self.desk.to_screen(x, y, f1.origin)
        self.desk.move_screen(sx, sy)
        self._last_cursor = (sx, sy)
        self.sleep(self.rng.uniform(0.08, 0.16))
        f2 = self.grab()
        if tuple(f2.origin) != tuple(f1.origin):
            raise SafetyError("the game window moved")
        if f2.img.shape != f1.img.shape:
            raise SafetyError("the screenshot size changed")
        masked = Frame2(with_area_from(f1.img, f2.img, under_mouse(t, x, y)), f2.origin)
        self._verify(t, masked, verify, "after moving")
        self._preconditions()
        if wheel:
            for i in range(abs(wheel)):
                if i:
                    self._sleep(0.03)
                self.desk.wheel(1 if wheel > 0 else -1)
            kind, msg = "scroll", "%s %+d notch%s at (%d, %d)" % (t.what, wheel, "" if abs(wheel) == 1 else "es", x, y)
        else:
            self.desk.left_down()
            self._sleep(self.rng.uniform(0.05, 0.09))
            self.desk.left_up()
            self.clicks += 1
            kind, msg = "click", "%s at (%d, %d)" % (t.what, x, y)
        if why:
            msg += ": " + why
        self.log.step(kind, msg, img=_mark(f1.img, x, y) if shot else None, target=name, xy=[x, y])
        self.sleep(0.12)
        if park:
            self.park()
        if pace is None:
            self.pace()
        else:
            self.sleep(self.rng.uniform(*pace))
        return f1

    def click(self, name: str, at: Optional[Tuple[int, int]] = None, why: str = "",
              verify: Optional[Callable[[np.ndarray], Optional[str]]] = None, shot: bool = True,
              pace: Optional[Tuple[float, float]] = None, park: bool = True):
        return self._send(name, at, why, verify, shot=shot, pace=pace, park=park)

    def scroll(self, name: str, notches: int, why: str = "",
               verify: Optional[Callable[[np.ndarray], Optional[str]]] = None, shot: bool = True,
               pace: Optional[Tuple[float, float]] = None):
        if notches == 0:
            raise SafetyError("scroll by 0")
        return self._send(name, None, why, verify, wheel=int(notches), shot=shot, pace=pace)

    def paste(self, name: str, text: str, why: str = "",
              verify: Optional[Callable[[np.ndarray], Optional[str]]] = None) -> None:
        t = TARGETS[name]
        self._preconditions()
        f1 = self.grab()
        self._verify(t, f1, verify, "before pasting")
        self._preconditions()
        if hasattr(self.desk, "set_clipboard") and hasattr(self.desk, "paste_ctrl_v"):
            self.desk.set_clipboard(text)
            self.sleep(0.05)
            self.desk.paste_ctrl_v()
        elif hasattr(self.desk, "paste"):
            self.desk.paste(text)
        else:
            raise SafetyError("desktop driver does not support paste_ctrl_v")
        msg = "paste into %s" % t.what + ((": " + why) if why else "")
        self.log.step("paste", msg, target=name)
        self.sleep(0.2)


@dataclass
class Frame2:
    img: np.ndarray
    origin: Tuple[int, int]


def _short(ev: Dict[str, str]) -> str:
    items = ["%s=%r" % (k, v[:30]) for k, v in list(ev.items())[:4]]
    return "(" + ", ".join(items) + ")" if items else ""


def _mark(img: np.ndarray, x: int, y: int) -> np.ndarray:
    out = img.copy()
    h, w = out.shape[:2]
    for d in range(-14, 15):
        for (px, py) in ((x + d, y), (x, y + d)):
            if 0 <= px < w and 0 <= py < h and abs(d) > 3:
                out[py, px] = (255, 0, 255)
    return out