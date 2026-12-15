"""A model of the Storeroom's attachment list for testing the scan, built from a recording
of scrolling the locked attachment list.

The header, buttons and the Locked filter chip come from frame sc_17; tiles are the 45 real tiles in
its first five rows; each piece's panel is a real panel from one of the recorded frames (settled, read and checked
by eye), so the scan reads real pixels. A click on a tile selects it: the next shot shows the panel blank,
the one after half faded in (with the selection frame), then the settled panel. The wheel moves the list
`px_per_notch` per turn, gliding over a few shots. Any click outside a tile, or a wheel turn away from the
list, is a misclick (tests fail on it).
"""
from __future__ import annotations

from typing import Dict, List, Optional

import numpy as np

from gfl2attach import layout as L
from gfl2attach import storeroom as ST
from gfl2attach.desktop import Frame

from simdesk import _Base, load

# Settled panels from the recordings and what they show (checked by eye against the video).
PANELS: Dict[str, dict] = {
    "sc_17": dict(name="[AR] Compact Suppressor", slot="AR Muzzle", set=None, stats=[("Attack", 24), ("Health", 54), ("Crit Rate", 40), ("Attack Boost", 26)]),
    "sc_22": dict(name="[SG] Dovetail Latch", slot="SG Latch", set="Corrosion Boost", stats=[("Attack", 21), ("Health", 54), ("Attack Boost", 38)]),
    "sc_24": dict(name="[SG] Alloy Ejector Rivet", slot="SG Link", set="Corrosion Boost", stats=[("Attack", 17), ("Health", 54), ("Health Boost", 26)]),
    "sc_26": dict(name="[Blade] Polymeride Armor", slot="Blade Adjuster", set="Phase Strike", stats=[("Attack Boost", 26), ("Health Boost", 30), ("Defense Boost", 26)]),
    "sc_29": dict(name="[SG] Specialized Flash Hider", slot="SG Muzzle", set=None, stats=[("Attack", 17), ("Defense", 14), ("Attack Boost", 34), ("Health Boost", 34)]),
    "sc_32": dict(name="[MG] Heavy Suppressor", slot="MG Muzzle", set=None, stats=[("Attack", 24), ("Health", 53), ("Crit Rate", 35), ("Health Boost", 34)]),
    "sc_34": dict(name="[HG] Specialized Muzzle Brake", slot="HG Muzzle", set=None, stats=[("Attack", 17), ("Attack Boost", 34), ("Health Boost", 30), ("Defense Boost", 30)]),
    "sc_37": dict(name="[SMG] Holo Sight", slot="SMG Sight", set="Corrosion Boost", stats=[("Health", 54), ("Attack Boost", 30), ("Health Boost", 38)]),
    "sc_45": dict(name="[AR] QD Suppressor", slot="AR Muzzle", set=None, stats=[("Attack", 24), ("Health", 43), ("Critical Damage", 45), ("Attack Boost", 34)]),
    "sc_46": dict(name="[SG] Specialized Muzzle Brake", slot="SG Muzzle", set=None, stats=[("Attack", 23), ("Critical Damage", 50), ("Attack Boost", 30), ("Defense Boost", 38)]),
    "sc_48": dict(name="[AR] Compact Suppressor", slot="AR Muzzle", set=None, stats=[("Attack", 45), ("Crit Rate", 130), ("Critical Damage", 116), ("Attack Boost", 107)],
                  bases={"Attack": 21, "Crit Rate": 50, "Critical Damage": 40, "Attack Boost": 38},
                  boosts={"Attack": 110, "Crit Rate": 160, "Critical Damage": 190, "Attack Boost": 180}),
    "sc_50": dict(name="[AR] Red Dot Device", slot="AR Underbarrel", set="Summon Boost", stats=[("Attack", 46), ("Crit Rate", 84), ("Attack Boost", 95)],
                  bases={"Attack": 17, "Crit Rate": 40, "Attack Boost": 38}, boosts={"Attack": 170, "Crit Rate": 110, "Attack Boost": 150}),
    "sc_52": dict(name="[SG] Single-Sided Latch", slot="SG Latch", set="Summon Boost", stats=[("Attack", 23), ("Crit Rate", 50), ("Health Boost", 38)]),
    "sc_53": dict(name="[SG] Steel Ejector Rivet", slot="SG Link", set="Summon Boost", stats=[("Attack", 21), ("Health", 53), ("Health Boost", 30)]),
    "sc_55": dict(name="[AR] Basic Suppressor", slot="AR Muzzle", set=None, stats=[("Health", 43), ("Crit Rate", 50), ("Health Boost", 38), ("Defense Boost", 30)]),
    "sc_57": dict(name="[SG] Mini Reflex Sight", slot="SG Sight", set="Summon Boost", stats=[("Attack", 21), ("Health", 43), ("Health Boost", 34)]),
    "sc_63": dict(name="[AR] Internal Red Dot", slot="AR Sight", set="Summon Boost", stats=[("Attack", 23), ("Crit Rate", 40), ("Attack Boost", 34)]),
    "sc_64": dict(name="[AR] Vertical Foregrip", slot="AR Foregrip", set="Summon Boost", stats=[("Attack", 24), ("Health", 53), ("Health Boost", 34)]),
    "sc_66": dict(name="[AR] QD Tactical Flashlight", slot="AR Underbarrel", set="Summon Boost", stats=[("Attack", 24), ("Crit Rate", 50), ("Health Boost", 26)]),
    "sc_67": dict(name="[AR] Basic Muzzle Brake", slot="AR Muzzle", set=None, stats=[("Attack", 21), ("Health", 54), ("Crit Rate", 35), ("Critical Damage", 45)]),
    "sc_69": dict(name="[SG] Extended Muzzle", slot="SG Muzzle", set=None, stats=[("Attack", 19), ("Crit Rate", 50), ("Critical Damage", 45), ("Defense Boost", 34)]),
    "dt_01": dict(name="[HG] Specialized Suppressor", slot="HG Muzzle", set=None, stats=[("Crit Rate", 35), ("Critical Damage", 40), ("Attack Boost", 38), ("Health Boost", 38)]),
    "dt_12": dict(name="[AR] Basic Muzzle Brake", slot="AR Muzzle", set=None, stats=[("Attack", 56), ("Crit Rate", 76), ("Attack Boost", 69), ("Health Boost", 60)],
                  bases={"Attack": 24, "Crit Rate": 40, "Attack Boost": 30, "Health Boost": 30},
                  boosts={"Attack": 130, "Crit Rate": 90, "Attack Boost": 130, "Health Boost": 100}, equipped="Klukai"),
}
UNLOCKED_PANEL = "sc_01"           # [SG] Half-Opened Stealth Latch, not locked
PANEL_ORDER = sorted(PANELS)

GAP = (27, 25, 21)                 # BGR of the list background
SEL = (32, 96, 221)                # BGR of the selection frame


def _tiles() -> List[np.ndarray]:
    img = load("app", "sc_17")
    out = []
    for t in (165, 293, 420, 547, 674):             # row 6 has the cursor on it
        for c in range(9):
            x = ST.col_left(c)
            out.append(img[t:t + L.ST_TILE, x:x + L.ST_TILE].copy())
    return out


class StoreroomSim(_Base):
    """`n` pieces in rows of 9. The piece at position i has id `ids[i]` (default: i); piece id k shows tile
    k % 45 and panel PANEL_ORDER[k % len(PANELS)], unless `panel_for` (by id) says otherwise. `own` is what
    the game's count shows (it draws over the recorded "Own 1197").

    `hand` models the player taking the mouse mid-scan: once `after` clicks have been made and the panel has
    settled, the mouse goes elsewhere, the list may be scrolled by `scroll` px and tile `select` clicked by
    hand; F9 is then pressed once the app has paused (`is_paused`, set by the test)."""

    def __init__(self, n: int = 86, px_per_notch: int = 100, start_offset: int = 0, glide: int = 4,
                 panel_for: Optional[Dict[int, str]] = None, own_text: Optional[str] = None,
                 bottom_pad: int = 10, ids: Optional[List[int]] = None, hand: Optional[dict] = None):
        super().__init__()
        self.ids = list(ids) if ids is not None else list(range(n))
        n = len(self.ids)
        self.n = n
        self.hand = dict(hand) if hand else None
        self.hand_done = False
        self.go_armed = False
        self.go_polls = 0
        self.go_presses = 0
        self.is_paused = lambda: False
        self.px_per_notch = px_per_notch
        self.glide = glide
        self.base = load("app", "sc_17").copy()
        x0, y0, x1, y1 = L.ST_VIEW
        self.chip = self.base[944:990, 168:578].copy()
        self.base[y0:y1, x0:x1] = GAP
        self.base[944:990, 168:578] = GAP
        self.tiles = _tiles()
        self.panel_imgs = {k: load("app", k)[L.ST_PANEL[1]:L.ST_PANEL[3], L.ST_PANEL[0]:L.ST_PANEL[2]].copy()
                           for k in list(PANELS) + [UNLOCKED_PANEL]}
        self.blank_panel = load("app", "sc_blank_46")[L.ST_PANEL[1]:L.ST_PANEL[3], L.ST_PANEL[0]:L.ST_PANEL[2]].copy()
        self.fade_panel = load("app", "sc_fade_55")[L.ST_PANEL[1]:L.ST_PANEL[3], L.ST_PANEL[0]:L.ST_PANEL[2]].copy()
        self.panel_for = dict(panel_for or {})
        self.rows = (n + 8) // 9
        last_top = L.ST_VIEW[3] - bottom_pad - L.ST_TILE
        self.max_offset = max(0, int(round(L.ST_TOP0 + L.ST_PITCH_Y * (self.rows - 1))) - last_top)
        self.offset = float(min(start_offset, self.max_offset))
        self.target = self.offset
        self.selected = 0
        self.phase: List[str] = []          # panel frames still to show after a click
        self.misclicks: List[tuple] = []
        self.clicks: List[int] = []
        self.wheels: List[int] = []
        self.grabs = 0
        if own_text is None:
            own_text = "Own %d/1800" % n
        self.own_text = own_text
        self._own_img = self._render_own(own_text)

    # -- drawing ---------------------------------------------------------------------------------------
    def _render_own(self, text: str) -> Optional[np.ndarray]:
        import cv2
        x0, y0, x1, y1 = L.ST_OWN
        patch = self.base[y0:y1, x0:x1].copy()
        patch[:] = (30, 28, 25)
        size, _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.75, 2)
        cv2.putText(patch, text, (x1 - x0 - size[0] - 6, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (235, 235, 235), 2,
                    cv2.LINE_AA)
        return patch

    def panel_of(self, i: int) -> str:
        k = self.ids[i]
        return self.panel_for.get(k, PANEL_ORDER[k % len(PANELS)])

    def row_top(self, r: int) -> int:
        return int(round(L.ST_TOP0 + L.ST_PITCH_Y * r - self.offset))

    def render(self) -> np.ndarray:
        img = self.base.copy()
        x0, y0, x1, y1 = L.ST_VIEW
        for r in range(self.rows):
            top = self.row_top(r)
            if top + L.ST_TILE <= y0 - 12 or top >= y1 + 12:
                continue
            for c in range(9):
                i = r * 9 + c
                if i >= self.n:
                    break
                tx = ST.col_left(c)
                tile = self.tiles[self.ids[i] % len(self.tiles)]
                a, b = max(top, y0), min(top + L.ST_TILE, y1)
                if a < b:
                    img[a:b, tx:tx + L.ST_TILE] = tile[a - top:b - top]
                if i == self.selected and "blank" not in self.phase[:1]:
                    self._frame(img, tx, top)
        img[944:990, 168:578] = self.chip
        ox0, oy0, ox1, oy1 = L.ST_OWN
        img[oy0:oy1, ox0:ox1] = self._own_img
        px0, py0, px1, py1 = L.ST_PANEL
        if self.phase:
            img[py0:py1, px0:px1] = self.blank_panel if self.phase[0] == "blank" else self.fade_panel
        else:
            img[py0:py1, px0:px1] = self.panel_imgs[self.panel_of(self.selected)]
        return img

    def _frame(self, img, tx: int, top: int) -> None:
        x0, y0, x1, y1 = L.ST_VIEW
        for (a, b, c, d) in ((tx - 10, top - 10, tx + L.ST_TILE + 10, top - 5),
                             (tx - 10, top + L.ST_TILE + 5, tx + L.ST_TILE + 10, top + L.ST_TILE + 10),
                             (tx - 10, top - 10, tx - 5, top + L.ST_TILE + 10),
                             (tx + L.ST_TILE + 5, top - 10, tx + L.ST_TILE + 10, top + L.ST_TILE + 10)):
            ya, yb = max(b, y0), min(d, y1)
            if ya < yb:
                img[ya:yb, a:c] = SEL

    # -- the desk ----------------------------------------------------------------------------------------
    def _hand_now(self) -> None:
        h = self.hand
        self.hand_done = True
        self.cursor = (2600, 400)                      # off to another monitor
        if h.get("scroll"):
            self.offset = self.target = float(min(self.max_offset, max(0.0, self.offset + h["scroll"])))
        if h.get("select") is not None:
            self.selected = h["select"]
            self.phase = []
        self.go_armed = True

    def key_down(self, name: str) -> bool:
        if name == "F9" and self.go_armed and self.is_paused():
            self.go_polls += 1
            if self.go_polls >= 3:                     # held for a few polls, then let go
                self.go_armed = False
                self.go_polls = 0
                self.go_presses += 1
                return True
        return False

    def grab(self) -> Frame:
        self.grabs += 1
        if (self.hand and not self.hand_done and len(self.clicks) >= self.hand["after"] and not self.phase
                and self.offset == self.target):
            self._hand_now()
        img = self.render()
        if self.phase:
            self.phase.pop(0)
        if self.offset != self.target:            # glide toward the target over a few shots
            d = self.target - self.offset
            step = d / float(self.glide) if abs(d) > self.glide else d
            if abs(step) < 1:
                step = d
            self.offset += step
        return Frame(img, float(self.grabs), (0, 0))

    def left_down(self):
        self.down = True

    def left_up(self):
        self.down = False
        x, y = self.cursor
        x0, y0, x1, y1 = L.ST_VIEW
        if not (x0 <= x < x1 and y0 <= y <= L.ST_CLICK_MAX_Y) or self.offset != self.target:
            self.misclicks.append(("click", x, y))
            return
        for r in range(self.rows):
            top = self.row_top(r)
            for c in range(9):
                i = r * 9 + c
                tx = ST.col_left(c)
                if i < self.n and tx <= x < tx + L.ST_TILE and top <= y < top + L.ST_TILE:
                    if top < y0 or top + L.ST_TILE > y1:
                        self.misclicks.append(("half-hidden tile", x, y))
                        return
                    self.clicks.append(i)
                    if i != self.selected:
                        self.selected = i
                        self.phase = ["blank", "fade"]
                    return
        self.misclicks.append(("click between tiles", x, y))

    def wheel(self, n):
        x, y = self.cursor
        if (x, y) != (737, 540):
            self.misclicks.append(("wheel", x, y))
            return
        self.wheels.append(n)
        self.target = float(min(self.max_offset, max(0.0, self.target - n * self.px_per_notch)))
