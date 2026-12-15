"""The Storeroom model with its filter (findsim.FindSim plus the diamond's weapon-type list and the Filter
popup), for testing filterfind.FilterFinder and Runner.calibrate_pieces.

The list, its panels and the calibration screen are real frames (storesim, findsim). The weapon-type list
and the popup are drawn from what a recording of the filter shows: rows and buttons at
the measured places and sizes, its colors (popup background ~210,205,206, buttons ~205,200,201 with a gray
border, a chosen option filled ~99,83,49 with white text), sections in its order, 5 buttons a row, 65 px
apart, scrolling inside the popup's measured area. The text is drawn with OpenCV's font, so these tests
check the flow; test_filter.py reads the real popup frames with the real OCR to check the reading.

Every piece has the weapon, calibration state, set and slot its panel shows, and is locked (pieces drawn
with storesim.UNLOCKED_PANEL are not). Confirm filters the whole collection (`universe`, newest first) and
the list shows the result from its top, the first piece selected. Like the game, the popup keeps its scroll
position between openings. Any click or wheel turn the app must never send is a misclick.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from gfl2attach import layout as L

from findsim import FindSim
from storesim import GAP, PANELS, UNLOCKED_PANEL

SECTIONS: List[Tuple[str, List[str]]] = [
    ("Attribute", ["All", "Attack", "Health", "Defense", "Crit Rate", "Critical Damage", "Attack Boost",
                   "Health Boost", "Defense Boost"]),
    ("Rarity", ["All", "T1", "T2", "T3", "T4"]),
    ("Calibrate", ["All", "Adjusted", "Not Calibrated"]),
    ("Type", ["All", "Upgraded Attachments", "Assembled Attachments", "Specialized Attachments"]),
    ("Equip Status", ["All", "Equipped", "Not Equipped"]),
    ("Lock Status", ["All", "Locked", "Not Locked"]),
    ("Combination", ["All", "Ultimate Pursuit", "Double Strategy", "Phase Strike", "Phase Resonance",
                     "Emergency Repair", "Allay Support", "Physical Boost", "Burn Boost", "Freeze Boost",
                     "Corrosion Boost", "Electric Boost", "Hydro Boost", "Tactical Calculus", "Shielded Recovery",
                     "Close Assault", "Summon Boost"]),
    ("Region", ["All", "AR Sight", "AR Muzzle", "AR Underbarrel", "AR Foregrip", "SMG Sight", "SMG Muzzle",
                "SMG Underbarrel", "SMG Foregrip", "MG Sight", "MG Muzzle", "MG Underbarrel", "MG Bipod",
                "RF Sight", "RF Muzzle", "RF Underbarrel", "RF Bipod", "SG Sight", "SG Muzzle", "SG Link",
                "SG Latch", "HG Sight", "HG Muzzle", "HG Underbarrel", "Blade Edge", "Blade Adjuster"]),
]
BG = (210, 205, 206)
FILL = (205, 200, 201)
BORDER = (172, 167, 168)
TEXT = (105, 100, 101)
CHOSEN = (99, 83, 49)
WHITE = (245, 245, 245)
VIEW_H = L.FP_VIEW[3] - L.FP_VIEW[1]
VIEW_W = L.FP_VIEW[2] - L.FP_VIEW[0]
MENU = (172, 550, 570, 985)
UNLOCKED_ATTRS = dict(weapon="SG", calibrated=False, set=None, slot="SG Latch", locked=False)


def attrs_of(key: str) -> dict:
    if key == UNLOCKED_PANEL:
        return dict(UNLOCKED_ATTRS)
    w = PANELS[key]
    return dict(weapon=re.match(r"^\[(\w+)\]", w["name"]).group(1), calibrated="boosts" in w, set=w["set"],
                slot=w["slot"], locked=True)


def _text(img, text: str, cx: int, cy: int, color, scale: float = 0.62, thick: int = 1, left: Optional[int] = None):
    import cv2
    font = cv2.FONT_HERSHEY_SIMPLEX
    (w, h), _ = cv2.getTextSize(text, font, scale, thick)
    x = left if left is not None else int(cx - w / 2)
    cv2.putText(img, text, (x, int(cy + h / 2)), font, scale, color, thick, cv2.LINE_AA)


def _lines(label: str) -> List[str]:
    words = label.split()
    if len(label) > 12 and len(words) >= 2:
        return [" ".join(words[:-1]), words[-1]]
    return [label]


class FilterSim(FindSim):
    """`universe`: every piece id, newest first (default: the `n` locked pieces). `weapon` and `chosen` are
    the filter on the list at the start (default: All, Locked only). `popup_px`: px per wheel notch in the
    popup (0: the wheel does nothing there). `reset_closes`: Reset applies at once and closes the popup.
    `missing`: options this popup doesn't have. `start` = "menu" opens the weapon-type list at the start."""

    def __init__(self, universe: Optional[List[int]] = None, weapon: str = "All",
                 chosen: Optional[Dict[str, Sequence[str]]] = None, popup_px: int = 40, popup_scroll0: int = 900,
                 reset_closes: bool = False, missing: Sequence[str] = (), start: str = "store", **kw):
        super().__init__(**kw)
        self.universe = list(universe) if universe is not None else list(self.ids)
        self.missing = set(missing)
        self.sections = [(t, [o for o in opts if o not in self.missing]) for t, opts in SECTIONS]
        self.weapon = weapon
        self.chosen: Dict[str, Set[str]] = {t: {"All"} for t, _ in SECTIONS}
        self.chosen["Lock Status"] = {"Locked"}
        for t, opts in (chosen or {}).items():
            self.chosen[t] = set(opts)
        self.popup_px = popup_px
        self.reset_closes = reset_closes
        self.real_chip = self.chip.copy()
        self.layout: Dict[str, Tuple[str, int, int]] = {}      # label -> (section, column, center y in content)
        self.titles: List[Tuple[str, int]] = []
        self.content_h = self._lay_out()
        self.max_scroll = self.content_h - VIEW_H
        self.scroll = self.scroll_target = float(min(popup_scroll0, self.max_scroll))
        self.popup_weapon = weapon
        self.popup_chosen: Dict[str, Set[str]] = {}
        self.applied_log: List[Tuple[str, Dict[str, Set[str]]]] = []
        self.opened_ids: List[int] = []
        self.pending_open = 0
        self._apply(self.weapon, self.chosen, keep_view=True)
        if start == "menu":
            self.screen = "menu"

    # -- the content of the popup ------------------------------------------------------------------------
    def _lay_out(self) -> int:
        y = 20
        for title, opts in self.sections:
            self.titles.append((title, y))
            first = y + 58
            for i, o in enumerate(opts):
                self.layout[o + "@" + title] = (title, i % 5, first + 65 * (i // 5))
            last = first + 65 * ((len(opts) - 1) // 5)
            y = last + 57
        return y + 10

    def _content(self) -> np.ndarray:
        import cv2
        img = np.zeros((self.content_h, VIEW_W, 3), np.uint8)
        img[:] = BG
        x0 = L.FP_VIEW[0]
        for title, y in self.titles:
            _text(img, title, 0, y, TEXT, scale=0.62, left=467 - x0 + 2)
            cv2.line(img, (467 - x0, y + 18), (1446 - x0, y + 18), (196, 191, 192), 1)
        for key, (title, col, cy) in self.layout.items():
            label = key.split("@")[0]
            cx = L.FP_COL_CX[col] - x0
            on = label in self.popup_chosen.get(title, set())
            a, b = (cx - 90, cy - 25), (cx + 90, cy + 25)
            cv2.rectangle(img, a, b, CHOSEN if on else FILL, -1)
            if not on:
                cv2.rectangle(img, a, b, BORDER, 2)
            lines = _lines(label)
            for k, ln in enumerate(lines):
                dy = 0 if len(lines) == 1 else (-11 if k == 0 else 11)
                _text(img, ln, cx, cy + dy, WHITE if on else TEXT, scale=0.62 if len(lines) == 1 else 0.55,
                      thick=2 if on else 1)
        return img

    # -- drawing -----------------------------------------------------------------------------------------
    def _chip_patch(self) -> np.ndarray:
        import cv2
        labels = self._labels(self.chosen)
        if labels == ["Locked"]:
            return self.real_chip.copy()
        patch = np.zeros_like(self.real_chip)
        patch[:] = GAP
        if labels:
            cv2.rectangle(patch, (4, 6), (380, 40), (90, 86, 84), -1)
            _text(patch, " | ".join(labels)[:38], 0, 23, (225, 225, 225), scale=0.5, left=10)
            cv2.circle(patch, (382, 23), 10, (60, 60, 220), -1)
        return patch

    def _labels(self, chosen: Dict[str, Set[str]]) -> List[str]:
        out = []
        for t, opts in SECTIONS:
            out += [o for o in opts if o != "All" and o in chosen.get(t, set())]
        return out

    def _menu(self, img: np.ndarray) -> None:
        import cv2
        x0, y0, x1, y1 = MENU
        img[y0:y1, x0:x1] = (56, 49, 39)
        for label, cy in L.FM_ROWS:
            cur = label == self.weapon
            if cur:
                cv2.rectangle(img, (180, cy - 23), (560, cy + 23), (222, 222, 222), -1)
            _text(img, label, 0, cy, (40, 40, 40) if cur else (225, 225, 225), scale=0.7, thick=2, left=192)

    def _popup(self, img: np.ndarray) -> np.ndarray:
        import cv2
        img = (img.astype(np.float32) * 0.35).astype(np.uint8)
        cv2.rectangle(img, (418, 195), (1502, 885), BG, -1)
        cv2.rectangle(img, (430, 205), (1490, 270), (222, 218, 219), -1)
        _text(img, "Filter", 960, 237, (70, 66, 64), scale=1.0, thick=2)
        cv2.line(img, (1433, 222), (1463, 252), (70, 66, 64), 3)
        cv2.line(img, (1463, 222), (1433, 252), (70, 66, 64), 3)
        for (cx, label) in ((L.FP_RESET[0], "Reset"), (L.FP_CONFIRM[0], "Confirm")):
            cv2.rectangle(img, (cx - 175, 786), (cx + 175, 850), (42, 36, 30), -1)
            _text(img, label, cx, 818, (245, 245, 245), scale=0.8, thick=2)
        s = int(round(self.scroll))
        x0, y0, x1, y1 = L.FP_VIEW
        img[y0:y1, x0:x1] = self._content()[s:s + VIEW_H]
        return img

    def grab(self):
        from gfl2attach.desktop import Frame
        if self.screen in ("menu", "popup") and not self.transition:
            self.grabs += 1
            img = self.render()
            if self.screen == "menu":
                self._menu(img)
            else:
                if self.pending_open:
                    self.pending_open -= 1          # the popup zooms in: the list still shows
                else:
                    img = self._popup(img)
                    if self.scroll != self.scroll_target:
                        d = self.scroll_target - self.scroll
                        self.scroll += d / 2.0 if abs(d) > 4 else d
            return Frame(img, float(self.grabs), (0, 0))
        return super().grab()

    def render(self) -> np.ndarray:
        if self.n == 0:
            img = self.base.copy()
            img[944:990, 168:578] = self.chip
            ox0, oy0, ox1, oy1 = L.ST_OWN
            img[oy0:oy1, ox0:ox1] = self._own_img
            px0, py0, px1, py1 = L.ST_PANEL
            img[py0:py1, px0:px1] = self.blank_panel
            return img
        return super().render()

    # -- filtering ---------------------------------------------------------------------------------------
    def passes(self, pid: int, weapon: str, chosen: Dict[str, Set[str]]) -> bool:
        a = attrs_of(self.panel_for.get(pid, PANELS_ORDER_KEY(pid)))
        if weapon != "All" and a["weapon"] != weapon:
            return False
        c = chosen.get("Calibrate", {"All"})
        if "All" not in c and ("Adjusted" if a["calibrated"] else "Not Calibrated") not in c:
            return False
        c = chosen.get("Lock Status", {"All"})
        if "All" not in c and ("Locked" if a["locked"] else "Not Locked") not in c:
            return False
        c = chosen.get("Combination", {"All"})
        if "All" not in c and a["set"] not in c:
            return False
        c = chosen.get("Region", {"All"})
        if "All" not in c and a["slot"] not in c:
            return False
        return True

    def _apply(self, weapon: str, chosen: Dict[str, Set[str]], keep_view: bool = False) -> None:
        self.weapon = weapon
        self.chosen = {t: set(v) for t, v in chosen.items()}
        self.ids = [pid for pid in self.universe if self.passes(pid, weapon, self.chosen)]
        self.n = len(self.ids)
        self.rows = (self.n + 8) // 9
        last_top = L.ST_VIEW[3] - 10 - L.ST_TILE
        self.max_offset = max(0, int(round(L.ST_TOP0 + L.ST_PITCH_Y * (self.rows - 1))) - last_top)
        if not keep_view:
            self.offset = self.target = 0.0
            self.selected = 0
            self.phase = ["blank", "fade"] if self.n else []
            self.applied_log.append((weapon, {t: set(v) for t, v in self.chosen.items()}))
        self.chip = self._chip_patch()
        self.own_text = "Own %d/1800" % self.n
        self._own_img = self._render_own(self.own_text)

    # -- input -------------------------------------------------------------------------------------------
    def left_up(self):
        x, y = self.cursor
        if self.screen == "menu":
            self.down = False
            for label, cy in L.FM_ROWS:
                if 180 <= x < 560 and abs(y - cy) <= 23:
                    self.popup_weapon = label
                    self.popup_chosen = {t: set(v) for t, v in self.chosen.items()}
                    self.screen = "popup"
                    self.pending_open = 1
                    return
            self.misclicks.append(("menu click", x, y))
            return
        if self.screen == "popup":
            self.down = False
            self._popup_click(x, y)
            return
        if self.screen == "store" and abs(x - L.ST_FILTER[0]) <= 26 and abs(y - L.ST_FILTER[1]) <= 26:
            self.down = False
            if self.phase or self.offset != self.target:
                self.misclicks.append(("filter while the list moves", x, y))
                return
            self.screen = "menu"
            return
        if self.screen == "store" and abs(x - L.ST_CALIBRATE[0]) <= 100 and abs(y - L.ST_CALIBRATE[1]) <= 18:
            n_before = len(self.opened)
            super().left_up()
            if len(self.opened) > n_before:
                self.opened_ids.append(self.ids[self.selected])
            return
        super().left_up()

    def _popup_click(self, x: int, y: int) -> None:
        if self.pending_open or self.scroll != self.scroll_target:
            self.misclicks.append(("popup click while it moves", x, y))
            return
        if abs(x - L.FP_RESET[0]) <= 175 and abs(y - L.FP_RESET[1]) <= 32:
            fresh = {t: {"All"} for t, _ in SECTIONS}
            if self.reset_closes:
                self.screen = "store"
                self.transition = 1
                self._apply(self.popup_weapon, fresh)
            else:
                self.popup_chosen = fresh
            return
        if abs(x - L.FP_CONFIRM[0]) <= 175 and abs(y - L.FP_CONFIRM[1]) <= 32:
            self.screen = "store"
            self.transition = 1
            self._apply(self.popup_weapon, self.popup_chosen)
            return
        x0, y0, x1, y1 = L.FP_VIEW
        if not (x0 <= x < x1 and y0 <= y < y1):
            self.misclicks.append(("popup click", x, y))
            return
        s = int(round(self.scroll))
        for key, (title, col, cy) in self.layout.items():
            cx = L.FP_COL_CX[col]
            top = cy - s + y0
            if abs(x - cx) <= 90 and top - 25 <= y <= top + 25:
                if top - 25 < y0 or top + 25 > y1:
                    self.misclicks.append(("half-hidden option", key, x, y))
                    return
                label = key.split("@")[0]
                cur = self.popup_chosen.setdefault(title, {"All"})
                if label == "All":
                    self.popup_chosen[title] = {"All"}
                elif label in cur:
                    cur.discard(label)
                    if not cur:
                        cur.add("All")
                else:
                    cur.discard("All")
                    cur.add(label)
                return
        self.misclicks.append(("popup click between options", x, y))

    def wheel(self, n):
        if self.screen == "popup":
            if tuple(self.cursor) != tuple(L.FP_WHEEL):
                self.misclicks.append(("popup wheel", self.cursor))
                return
            self.wheels.append(("popup", n))
            self.scroll_target = float(min(self.max_scroll, max(0.0, self.scroll_target - n * self.popup_px)))
            return
        if self.screen == "menu":
            self.misclicks.append(("wheel on the weapon-type list", n))
            return
        super().wheel(n)


def PANELS_ORDER_KEY(pid: int) -> str:
    from storesim import PANEL_ORDER
    return PANEL_ORDER[pid % len(PANELS)]
