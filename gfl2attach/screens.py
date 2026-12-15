"""Which screen is showing. Every click in the app is preceded by one of these checks.

Each screen is recognized by fixed text read from fixed places (OCR), plus a brightness test that
tells the bright calibration screen from the same screen dimmed under a popup. A screen counts
only if all its probes pass; anything else is UNKNOWN, and the app stops on UNKNOWN.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from . import layout as L
from .ocr import Ocr
from .textparse import contains_phrase, squash
from .vision import Rect, brightness, crop

CALIB = "calibration"
EXTREME = "extreme_view"
EXTREME_MAXED = "extreme_maxed"
EXTREME_DONE = "extreme_done"
BATCH_POPUP = "batch_popup"
BATCH_RUNNING = "batch_running"
BATCH_RESULTS = "batch_results"
SINGLE_RESULT = "single_roll_result"
REVERT = "revert_dialog"
STOREROOM = "storeroom_attachments"
FILTER_POPUP = "storeroom_filter"
FILTER_MENU = "storeroom_weapon_types"
KEY_ROOM = "storeroom_keys"
CATALOG = "storeroom_catalog"
KEY_EVOLVE = "key_evolution"
KEY_ARRAY = "key_select_stat_array"
PRESET = "formation_preset"
SELECT_DOLLS = "select_dolls"
SYNC_POPUP = "refitting_sync"
NOTICE = "save_notice"
EDITOR = "preset_doll_editor"
GD_HOME = "remolding_home"
GD_STRIP = "remolding_strip"
APC_CODE = "fire_control_share_code"
APC_SCREEN = "fire_control_presets"
UNKNOWN = "unknown"

ALL = (REVERT, BATCH_RESULTS, BATCH_POPUP, SINGLE_RESULT, EXTREME_DONE, EXTREME_MAXED, EXTREME, CALIB,
       FILTER_POPUP, STOREROOM, KEY_ROOM, CATALOG, KEY_EVOLVE, KEY_ARRAY, BATCH_RUNNING, NOTICE, SELECT_DOLLS,
       SYNC_POPUP, PRESET, EDITOR, GD_HOME, GD_STRIP, APC_CODE, APC_SCREEN)

OVER_STOREROOM = (FILTER_POPUP,)
UNDER_REVERT = (BATCH_RESULTS, SINGLE_RESULT)


@dataclass
class Probe:
    name: str
    rect: Rect
    phrase: Union[str, Sequence[str]]   # one phrase or any of several accepted phrases
    exact: bool = False                 # the squashed text must equal the phrase (e.g. "Calibrate", not "Extreme Calibration")
    forbid: Optional[str] = None        # phrase that must not be there
    min_ratio: float = 0.8
    detect: bool = False                # find the text anywhere in rect (slower; for text that moves)

    def check(self, img: np.ndarray, ocr: Ocr) -> Tuple[bool, str]:
        phrases = (self.phrase,) if isinstance(self.phrase, str) else tuple(self.phrase)
        if self.detect:
            texts = [b.text for b in ocr.boxes(img, self.rect)]
            hit = [t for t in texts if any(contains_phrase(t, p, self.min_ratio) for p in phrases)]
            return bool(hit), " | ".join(texts)
        text, _ = ocr.line(img, self.rect)
        if self.forbid and contains_phrase(text, self.forbid, 0.75):
            return False, text
        if self.exact:
            ok = any(_exact(text, p) for p in phrases)
        else:
            ok = any(contains_phrase(text, p, self.min_ratio) for p in phrases)
        return ok, text


def _exact(text: str, phrase: str) -> bool:
    t, p = squash(text), squash(phrase)
    # allow one stray leading/trailing character from an icon
    return t == p or (len(t) == len(p) + 1 and (t[1:] == p or t[:-1] == p))


def _is_att_tab_active(img: np.ndarray) -> bool:
    """True when Tab 4 (Weapon Attachments) on the Storeroom left sidebar is highlighted orange."""
    px = crop(img, (18, 354, 118, 412)).reshape(-1, 3).astype(np.int32)
    return len(px) > 0 and float(np.median(px[:, 2] - px[:, 0])) >= 25.0


def _is_key_evolve_header(img: np.ndarray, ocr: Ocr) -> bool:
    """True when the right-panel subtitle reads 'Universal Key' (so a maxed key screen never matches EXTREME_MAXED)."""
    txt, _ = ocr.line(img, L.KE_KIND)
    return contains_phrase(txt, "Universal Key", 0.75)


@dataclass
class Screen:
    name: str
    probes: Sequence[Probe]
    bright: Optional[Tuple[Rect, float, float]] = None   # (rect, min, max) brightness test
    warm: Optional[Rect] = None                           # must be orange-tinted (median red - blue >= 25)

    def match(self, img: np.ndarray, ocr: Ocr, evidence: Dict[str, str]) -> bool:
        if self.warm is not None:
            px = crop(img, self.warm).reshape(-1, 3).astype(np.int32)
            d = float(np.median(px[:, 2] - px[:, 0]))
            evidence[self.name + ":warm"] = "%.0f" % d
            if d < 25:
                return False
        if self.bright is not None:
            rect, lo, hi = self.bright
            v = brightness(img, rect)
            evidence[self.name + ":brightness"] = "%.0f" % v
            if not (lo <= v <= hi):
                return False
        for p in self.probes:
            ok, text = p.check(img, ocr)
            evidence[self.name + ":" + p.name] = text
            if not ok:
                return False
        return True


SCREENS: Dict[str, Screen] = {
    # Handles both "Revert Calibration" (after Restore) and "Calibration updated" (after Confirm)
    REVERT: Screen(REVERT, [
        Probe("title", L.RV_TITLE, ("Revert Calibration", "Calibration updated")),
        Probe("question", (560, 460, 1360, 515),
              ("revert calibration", "update to the selected", "selected calibration", "cannot be changed"),
              min_ratio=0.75),
        Probe("cancel", L.RV_CANCEL_TEXT, "Cancel", exact=True),
        Probe("confirm", L.RV_CONFIRM_TEXT, "Confirm", exact=True),
    ], bright=(L.RV_PLAIN, 185.0, 235.0)),
    BATCH_RESULTS: Screen(BATCH_RESULTS, [
        Probe("title", L.RES_TITLE, "Batch Calibration Successful"),
        Probe("restore", L.RES_RESTORE_TEXT, "Restore"),
        Probe("confirm", L.RES_CONFIRM_TEXT, "Confirm"),
    ]),
    BATCH_POPUP: Screen(BATCH_POPUP, [
        Probe("title", L.BP_TITLE, "Batch Calibration", exact=True),
        Probe("expends", L.BP_EXPENDS_LABEL, "Expends"),
        Probe("cancel", L.BP_CANCEL_TEXT, "Cancel"),
        Probe("start", L.BP_START_TEXT, "Batch Calibration"),
    ]),
    SINGLE_RESULT: Screen(SINGLE_RESULT, [
        Probe("title", L.SR_TITLE, "Calibration Successful", forbid="Batch"),
        Probe("restore", (L.SR_RESTORE[0] - 120, L.SR_RESTORE[1] - 20, L.SR_RESTORE[0] + 120, L.SR_RESTORE[1] + 20), "Restore"),
        Probe("confirm", (L.SR_CONFIRM[0] - 120, L.SR_CONFIRM[1] - 20, L.SR_CONFIRM[0] + 120, L.SR_CONFIRM[1] + 20), "Confirm"),
    ]),
    BATCH_RUNNING: Screen(BATCH_RUNNING, [
        Probe("making", L.RUNNING_AREA, "Making Batch Calibration", min_ratio=0.75, detect=True),
    ]),
    EXTREME_DONE: Screen(EXTREME_DONE, [
        Probe("title", (520, 290, 1400, 410), "Extreme Calibration", min_ratio=0.75),
        Probe("cont", (740, 980, 1180, 1055), "Click anywhere to continue", min_ratio=0.75),
    ]),
    # Once maxed, the game hides both the "Calibrate" back tab and the bottom-left warning, showing only "Stat maximum reached"
    EXTREME_MAXED: Screen(EXTREME_MAXED, [
        Probe("maxed", L.CAL_CALIBRATE_BTN_TEXT, "Stat maximum reached", min_ratio=0.75),
    ]),
    # After the first partial Extreme Calibration, the game removes the normal "Calibrate" tab permanently
    # while keeping the "Extreme Calibration" button at CAL_CALIBRATE_BTN_TEXT.
    EXTREME: Screen(EXTREME, [
        Probe("commit", L.CAL_CALIBRATE_BTN_TEXT, "Extreme Calibration"),
    ]),
    CALIB: Screen(CALIB, [
        Probe("calibrate_btn", L.CAL_CALIBRATE_BTN_TEXT, "Calibrate", exact=True, forbid="Extreme"),
        Probe("extreme_btn", L.CAL_EXTREME_BTN_TEXT, "Extreme Calibration"),
        Probe("quick_selection", L.CAL_QUICK_SELECTION, "Quick Selection"),
        Probe("material", L.CAL_MATERIAL_LABEL, "Material Selection"),
    ], bright=(L.CAL_QUICK_SELECTION_BG, 150.0, 255.0)),
    STOREROOM: Screen(STOREROOM, [
        Probe("tab", L.ST_TAB_STOREROOM, "Storeroom", exact=True),
        Probe("title", L.ST_TITLE, "Weapon Attachments"),
        Probe("calibrate", L.ST_CALIBRATE_TEXT, "Calibrate", exact=True),
        Probe("details", L.ST_DETAILS_TEXT, "Details", exact=True),
    ]),
    KEY_ROOM: Screen(KEY_ROOM, [
        Probe("tab", L.ST_TAB_STOREROOM, "Storeroom", exact=True),
        Probe("dismantle", L.ST_TAB_DISMANTLE, "Dismantle"),
    ], warm=L.KY_NAV_KEYS),
    CATALOG: Screen(CATALOG, [
        Probe("tab", L.ST_TAB_STOREROOM, "Storeroom", exact=True),
        Probe("dismantle", L.ST_TAB_DISMANTLE, "Dismantle"),
    ]),
    KEY_EVOLVE: Screen(KEY_EVOLVE, [
        Probe("kind", L.KE_KIND, "Universal Key"),
    ], bright=(L.KE_RARITY_BAR, 100.0, 200.0)),
    KEY_ARRAY: Screen(KEY_ARRAY, [
        Probe("title", L.KE_ARRAY_TITLE, "Select Stat Array", exact=True),
        Probe("confirm", L.KE_ARRAY_CONFIRM_TEXT, "Confirm", exact=True),
    ], bright=(L.KE_ARRAY_BG, 185.0, 240.0)),
    PRESET: Screen(PRESET, [
        Probe("select", L.FO_SELECT_TEXT, "Select Dolls"),
        Probe("save", L.FO_SAVE_TEXT, "Save Preset", min_ratio=0.75),
    ], bright=(L.FO_SELECT_RECT, 150.0, 230.0)),
    SELECT_DOLLS: Screen(SELECT_DOLLS, [
        Probe("title", L.SD_TITLE, "Select Dolls", exact=True),
    ], bright=(L.SD_HEAD, 160.0, 240.0)),
    SYNC_POPUP: Screen(SYNC_POPUP, [
        Probe("sync", L.SY_SYNC_TEXT, "Synchronize", exact=True),
        Probe("all", L.SY_ALL_TEXT, "Refitting Room Settings", min_ratio=0.75),
    ], bright=(L.SY_BAR, 160.0, 235.0)),
    # Handles both "Notice" (save/attachment/Growth Data swap) and "Caution" (key replace / Extreme Calibration)
    NOTICE: Screen(NOTICE, [
        Probe("title", L.NT_TITLE, ("Notice", "Caution"), exact=True),
        Probe("confirm", L.NT_CONFIRM_TEXT, "Confirm", exact=True),
    ], bright=(L.NT_BG, 160.0, 240.0)),
    EDITOR: Screen(EDITOR, [
        Probe("tab", L.ED_TAB_ATT, "Weapon"),
        Probe("helix", L.ED_TAB_HELIX, "Neural Helix"),
    ], bright=(L.ED_X_RECT, 45.0, 130.0)),
    GD_HOME: Screen(GD_HOME, [
        Probe("imago", L.GD_HOME_IMAGO, "Imago Factor"),
        Probe("quick", L.GD_HOME_QE_TEXT, "Quick Equip"),
    ], bright=(L.GD_HOME_RA_RECT, 70.0, 140.0)),
    GD_STRIP: Screen(GD_STRIP, [
        Probe("expand", L.GD_EXPAND_TEXT, "Expand"),
    ], bright=(L.GD_EXPAND_RECT, 58.0, 120.0)),
    APC_CODE: Screen(APC_CODE, [
        Probe("title", L.APC_CODE_TITLE, "Share Code", exact=True),
        Probe("confirm", L.APC_CODE_CONFIRM_TEXT, "Confirm", exact=True),
    ], bright=(L.APC_CODE_BG, 185.0, 240.0)),
    APC_SCREEN: Screen(APC_SCREEN, [
        Probe("title", L.APC_TITLE, "Fire Control Presets"),
        Probe("load", L.APC_LOAD_TEXT, "Load Plan"),
    ], bright=(L.APC_MOVE_BAR, 150.0, 235.0)),
    FILTER_POPUP: Screen(FILTER_POPUP, [
        Probe("title", L.FP_TITLE, "Filter", exact=True),
        Probe("reset", L.FP_RESET_TEXT, "Reset", exact=True),
        Probe("confirm", L.FP_CONFIRM_TEXT, "Confirm", exact=True),
    ], bright=(L.FP_MARGIN, 190.0, 230.0)),
    FILTER_MENU: Screen(FILTER_MENU, [
        Probe("hg", (L.FM_TEXT_X[0], 637 - 18, L.FM_TEXT_X[1], 637 + 18), "HG", exact=True),
        Probe("smg", (L.FM_TEXT_X[0], 689 - 18, L.FM_TEXT_X[1], 689 + 18), "SMG", exact=True),
        Probe("blade", (L.FM_TEXT_X[0], 953 - 18, L.FM_TEXT_X[1], 953 + 18), "Blade", exact=True),
    ]),
}


@dataclass
class ScreenId:
    name: str
    evidence: Dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.name


def identify(img: np.ndarray, ocr: Ocr, expect: Sequence[str] = ()) -> ScreenId:
    """Identify the screen. Screens in `expect` are tried first (faster), but a popup is always
    ruled out before the calibration or Extreme screen is accepted."""
    evidence: Dict[str, str] = {}
    order: List[str] = [s for s in expect if s in SCREENS] + [s for s in ALL if s not in expect]
    for name in order:
        # CATALOG ("Storeroom" + "Dismantle") is a superset of STOREROOM and KEY_ROOM: never let a
        # mid-fade transition frame into STOREROOM/KEY_ROOM false-match CATALOG when not expecting it.
        if name == CATALOG and CATALOG not in expect:
            if STOREROOM in expect or KEY_ROOM in expect or _is_att_tab_active(img):
                continue
        if name in (EXTREME, EXTREME_MAXED) and _is_key_evolve_header(img, ocr):
            continue
        if SCREENS[name].match(img, ocr, evidence):
            if name == CALIB:
                for other in (BATCH_POPUP, BATCH_RESULTS, REVERT):
                    if SCREENS[other].match(img, ocr, evidence):
                        return ScreenId(other, evidence)
            if name == EXTREME:
                for other in (NOTICE, EXTREME_DONE):
                    if SCREENS[other].match(img, ocr, evidence):
                        return ScreenId(other, evidence)
            if name in UNDER_REVERT and SCREENS[REVERT].match(img, ocr, evidence):
                return ScreenId(REVERT, evidence)
            if name in (STOREROOM, CATALOG):
                for other in OVER_STOREROOM:
                    if SCREENS[other].match(img, ocr, evidence):
                        return ScreenId(other, evidence)
            return ScreenId(name, evidence)
    return ScreenId(UNKNOWN, evidence)


def is_screen(img: np.ndarray, ocr: Ocr, name: str) -> Tuple[bool, Dict[str, str]]:
    """Strict check for one screen (used right before a click)."""
    evidence: Dict[str, str] = {}
    if name in (EXTREME, EXTREME_MAXED) and _is_key_evolve_header(img, ocr):
        return False, evidence
    ok = SCREENS[name].match(img, ocr, evidence)
    if ok and name == CALIB:
        for other in (BATCH_POPUP, BATCH_RESULTS, EXTREME, EXTREME_MAXED, REVERT):
            if SCREENS[other].match(img, ocr, evidence):
                return False, evidence
    if ok and name == EXTREME:
        for other in (NOTICE, EXTREME_DONE):
            if SCREENS[other].match(img, ocr, evidence):
                return False, evidence
    if ok and name in UNDER_REVERT and SCREENS[REVERT].match(img, ocr, evidence):
        return False, evidence
    if ok and name in (STOREROOM, CATALOG):
        for other in OVER_STOREROOM:
            if SCREENS[other].match(img, ocr, evidence):
                return False, evidence
    return ok, evidence