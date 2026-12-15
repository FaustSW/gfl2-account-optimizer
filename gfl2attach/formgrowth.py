"""Formation run, part 4: each doll's 6 Growth Data pieces (the Growth Data tab's plan) in a game preset.

Per doll: opens Remolding from her preset card's core box, reads all 6 slots, keeps planned pieces
already in place, filters by Rarity + Main Stat + the most selective Substat Vocation Class (preferring
an off-class substat so large T4 Main pools narrow to ~10-15 tiles), walks the strip with directional
template matching (falling back to best Rarity + Main match if an exact piece isn't found), equips or
swaps in (confirming swap Notices automatically), reads the final Imago Factor totals, puts the filter
back to All, and returns to the preset. Never clicks Remove All, Quick Equip, Remove, Expand, or the sort.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import cv2
import numpy as np

from . import filterfind as FF
from . import growth as G
from . import layout as L
from . import screens as SC
from .control import SafetyError
from .formgear import button_word
from .textparse import contains_phrase, squash
from .vision import crop

OPEN_TIMEOUT = 8.0
SETTLE = 1.4
MAX_TILES = 80                  # substat filtering keeps normal strips to ~10-15 tiles; 80 handles wide fallback pools
MAX_WHEEL = 3
FIRST_NOTCHES = 8
START_NOTCHES = 24
PORTRAIT_MIN = 0.5
TILE_MIN = 90
RARITY_LABEL = {"T4": "T4", "T3": "T3", "T2": "T2"}

Key = Tuple[str, str, int, Tuple[Tuple[str, int], ...]]


def piece_key(p: G.GPiece) -> Key:
    return (p.type, p.main, int(p.main_level), tuple(sorted((n, int(lv)) for n, lv in p.aux)))


def key_text(k: Key) -> str:
    typ, main, lv, aux = k
    return "%s: %s %d%s" % (G.PIECE_NAMES.get(typ, typ), main, lv,
                            (" + " + ", ".join("%s %d" % a for a in aux)) if aux else "")


def piece_from_dict(d: dict) -> G.GPiece:
    return G.GPiece(int(d.get("idx", 0)), d["type"], d["rarity"], d["main"], int(d["main_level"]),
                    [(a[0], int(a[1])) for a in d.get("aux", [])])


def piece_dict(p: G.GPiece) -> dict:
    return {"idx": p.idx, "type": p.type, "rarity": p.rarity, "main": p.main, "main_level": p.main_level,
            "aux": [list(a) for a in p.aux]}


def growth_for(doll: str, gp) -> Optional[dict]:
    """The planned pieces of `doll` from a GrowthPlan (Growth Data tab), as the run takes them."""
    b = gp.builds.get(doll) if gp is not None else None
    if b is None or len(b.pieces) != 6:
        return None
    return {"pieces": [piece_dict(p) for p in b.pieces], "points": dict(b.points), "tier": b.tier_name}


def effect_class(name: str) -> Optional[str]:
    sk = G.data()["skills"].get(name)
    return sk.get("class") if sk else None


def best_substat_filter(p: G.GPiece) -> Optional[str]:
    """Pick the single most selective Substat Vocation Class to add to the Growth Data filter.
    Prefer an off-class substat (e.g. Vanguard on a Sentinel flower) because off-class substats narrow
    a 60-piece T4 Main pool down to ~10-15 tiles."""
    classes = [c for n, _ in p.aux for c in (effect_class(n),) if c]
    if not classes:
        return None
    off = [c for c in classes if c != p.type]
    if off:
        # Prefer the rarer defensive/utility classes when two different off-classes appear
        order = ("Bulwark", "Support", "Vanguard", "Sentinel")
        off.sort(key=lambda c: order.index(c) if c in order else 9)
        return off[0]
    return classes[0]


@dataclass
class GdPanel:
    name: str = ""
    effects: List[Tuple[str, int]] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.effects) and not self.problems

    @property
    def type(self) -> Optional[str]:
        return effect_class(self.effects[0][0]) if self.effects else None

    def key(self) -> Optional[Key]:
        if not self.ok or self.type is None:
            return None
        main, lv = self.effects[0]
        return (self.type, main, lv, tuple(sorted(self.effects[1:])))

    def summary(self) -> str:
        return "%s (%s)" % (self.name, ", ".join("%s %d" % e for e in self.effects) or "; ".join(self.problems))


def lit_pips(img, y: int) -> int:
    x0, dy0, x1, dy1 = L.GD_ROW_PIPS
    hsv = cv2.cvtColor(crop(img, (x0, y + dy0, x1, y + dy1)), cv2.COLOR_BGR2HSV)
    m = ((hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 95)).astype(np.uint8)
    _, _, st, _ = cv2.connectedComponentsWithStats(m)
    return int(sum(1 for s in st[1:] if s[4] >= 12))


def read_gd_panel(img, ocr) -> GdPanel:
    p = GdPanel()
    boxes = [b for b in ocr.boxes(img, L.GD_NAME) if b.text.strip()]
    p.name = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 15), b.x0))).strip()
    for y in L.GD_ROW_Y:
        lx0, ly0, lx1, ly1 = L.GD_ROW_LV
        lv_text, _ = ocr.line(img, (lx0, y + ly0, lx1, y + ly1))
        if "lv" not in squash(lv_text):
            break
        nx0, ny0, nx1, ny1 = L.GD_ROW_NAME
        nb = [b for b in ocr.boxes(img, (nx0, y + ny0, nx1, y + ny1)) if b.text.strip()]
        raw = " ".join(b.text for b in sorted(nb, key=lambda b: (round(b.cy / 12), b.x0))).strip()
        dx0, dy0, dx1, dy1 = L.GD_ROW_DIGIT
        digits, _ = ocr.line(img, (dx0, y + dy0, dx1, y + dy1), allow="0123456789", scale=2)
        d = int(digits[-1]) if digits and digits[-1].isdigit() and 1 <= int(digits[-1]) <= 6 else None
        pips = lit_pips(img, y)
        name = G.skill_name(raw)
        if name is None:
            p.problems.append("effect %r unknown" % raw)
            continue
        if d is not None and pips and d != pips:
            p.problems.append("%s: level reads %d but %d pips are lit" % (name, d, pips))
            continue
        lv = d if d is not None else (pips if 1 <= pips <= 6 else None)
        if lv is None:
            p.problems.append("couldn't read the level of %s (%r)" % (name, digits))
            continue
        p.effects.append((name, lv))
    if not p.effects and not p.problems:
        p.problems.append("no effects shown")
    return p


def has_portrait(img, cx: int) -> bool:
    """A doll portrait (white ring) at the tile's bottom right = the piece is worn in this preset."""
    px, py = cx + L.GD_PORTRAIT_DX, L.GD_PORTRAIT_Y
    hsv = cv2.cvtColor(crop(img, (px - 20, py - 20, px + 21, py + 21)), cv2.COLOR_BGR2HSV)
    if hsv.shape[0] < 41 or hsv.shape[1] < 41:
        return False
    a = np.linspace(0, 2 * np.pi, 48, endpoint=False)
    best = 0.0
    for dx in (-2, -1, 0, 1, 2):
        for dy in (-2, -1, 0, 1, 2):
            for r in (11.5, 12.5, 13.5):
                xs = np.round(20 + dx + r * np.cos(a)).astype(int)
                ys = np.round(20 + dy + r * np.sin(a)).astype(int)
                v = hsv[ys, xs]
                best = max(best, float(np.mean((v[:, 2] > 200) & (v[:, 1] < 50))))
    return best >= PORTRAIT_MIN


@dataclass(frozen=True)
class GdWant:
    """A setting of the Growth Data filter: the option labels to choose (Reset first)."""
    opts: Tuple[str, ...] = ()
    weapon: str = "All"

    def labels(self) -> List[str]:
        return list(self.opts)

    def describe(self) -> str:
        return ", ".join(self.opts) or "All"

    def without(self, label: str) -> "GdWant":
        return GdWant(tuple(o for o in self.opts if o != label))


ALL_PIECES = GdWant()


class GrowthFilter(FF.FilterFinder):
    """The Storeroom filter code (popup reading, Reset, choosing options), opened from the strip's diamond."""
    POPUP_MUST_SCROLL = False

    def __init__(self, run):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.label = ""
        self.popup_px = None
        self.popup_notches = FF.POPUP_FIRST_NOTCHES

    def open_popup(self, weapon: str = "All"):
        self.ctrl.click("gd_filter", why="open the Growth Data filter")
        self.ctrl.wait_for([SC.FILTER_POPUP], OPEN_TIMEOUT, between=[SC.GD_STRIP])
        return self._popup_shot()

    def apply_here(self, want: GdWant) -> Tuple[GdWant, List[str]]:
        g = self.open_popup()
        applied, missing = self.set_options(want, g.img)
        self.ctrl.click("filter_confirm", why="Confirm the filter (%s)" % applied.describe())
        self.ctrl.wait_for([SC.GD_STRIP], OPEN_TIMEOUT, between=[SC.FILTER_POPUP])
        return applied, missing


@dataclass
class Slot:
    k: int
    type: Optional[str]
    piece: Optional[GdPanel]


class GrowthStep:
    """Growth Data for the dolls of a preset; uses the GearRun's helpers (status, notes, asking)."""

    def __init__(self, gr):
        self.gr = gr
        self.fr = gr.fr
        self.ctrl = gr.ctrl
        self.ocr = gr.ocr
        self.log = gr.log
        self.dry = gr.dry
        self.filter = GrowthFilter(gr.run)
        self.filter_now: Optional[GdWant] = None
        self.px_per_notch: Optional[float] = None
        self.no_scroll_noted = False
        self._at_start = False

    # ---- helpers -------------------------------------------------------------------------------------
    def settled(self, rects=(L.GD_STRIP, L.GD_ACTION_TEXT)):
        deadline = time.time() + SETTLE
        prev = None
        while True:
            f, _ = self.ctrl.wait_for([SC.GD_STRIP], OPEN_TIMEOUT)
            g = cv2.cvtColor(f.img, cv2.COLOR_BGR2GRAY)
            if prev is not None:
                d = max(float(np.mean(np.abs(crop(g, r).astype(np.int16) - crop(prev, r).astype(np.int16))))
                        for r in rects)
                if d < 1.5:
                    return f
            if time.time() > deadline:
                return f
            prev = g
            self.ctrl.sleep(0.08)

    def action(self, img) -> str:
        return squash(button_word(self.ocr.line(img, L.GD_ACTION_TEXT)[0]))

    def tile_x(self, i: int, scrolled: float) -> int:
        return int(round(L.GD_TILE_X0 + i * L.GD_TILE_PITCH - scrolled))

    def tile_present(self, img, cx: int) -> bool:
        g = cv2.cvtColor(crop(img, (cx - 40, L.GD_TILE_Y - 35, cx + 40, L.GD_TILE_Y + 35)), cv2.COLOR_BGR2GRAY)
        return g.size > 0 and float(np.percentile(g, 60)) > TILE_MIN

    def is_selected(self, img, cx: int) -> bool:
        """The picked tile has an orange frame."""
        px = crop(img, (cx - L.GD_TILE_HW - 6, L.GD_TILE_Y - 30, cx - L.GD_TILE_HW - 1, L.GD_TILE_Y + 30))
        px = px.reshape(-1, 3).astype(int)
        if len(px) == 0:
            return False
        b, g, r = px[:, 0], px[:, 1], px[:, 2]
        return float(np.mean((r > 170) & (r - b > 90) & (g > 60))) > 0.4

    def set_filter(self, want: GdWant) -> GdWant:
        if self.filter_now == want:
            return want
        applied, missing = self.filter.apply_here(want)
        self.filter_now = want
        self._at_start = False
        self.log.step("info", "Growth Data filter: %s%s" % (applied.describe(), (" (not in the popup: %s)" % ", ".join(
            missing)) if missing else ""))
        return applied

    # ---- opening, closing, slots ---------------------------------------------------------------------
    def open(self, slot: int, doll: str):
        r, c = divmod(slot, 2)
        x0, y0 = L.FO_CARD_X0[c], L.FO_CARD_Y0[r]
        cx0, cy0, cx1, cy1 = L.FO_CARD_CORE
        at = (x0 + (cx0 + cx1) // 2, y0 + (cy0 + cy1) // 2)
        name_rect = (x0 + L.FO_CARD_NAME[0], y0 + L.FO_CARD_NAME[1], x0 + L.FO_CARD_NAME[2], y0 + L.FO_CARD_NAME[3])

        def check(img) -> Optional[str]:
            t, _ = self.ocr.line(img, name_rect)
            got = self.fr._card_doll(t)
            return None if got == doll else "card %d reads %r, not %s" % (slot + 1, t, doll)

        self.ctrl.click("fo_core", at, why="%s's core box (opens Remolding)" % doll, verify=check)
        f, _ = self.ctrl.wait_for([SC.GD_HOME], OPEN_TIMEOUT + 4, between=[SC.PRESET])
        head = self.ocr.line(f.img, L.GD_HOME_HEAD)[0]
        short = doll.split(":")[-1].strip()
        if not (contains_phrase(head, short, 0.8) or contains_phrase(head, doll, 0.8)):
            raise SafetyError("Remolding shows %r, not %s's core" % (head, doll))
        self.log.step("read", "%s's Remolding is open (%s)" % (doll, head), img=f.img)
        self.ctrl.click("gd_home_slot", (L.GD_HOME_SLOT_X[0], L.GD_HOME_SLOT_Y), why="slot 1 (opens the strip)")
        self.ctrl.wait_for([SC.GD_STRIP], OPEN_TIMEOUT, between=[SC.GD_HOME])
        self._at_start = False
        return self.settled()

    def close(self) -> None:
        self.ctrl.click("gd_back", why="back to the Remolding home")
        self.ctrl.wait_for([SC.GD_HOME], OPEN_TIMEOUT, between=[SC.GD_STRIP])
        self.ctrl.click("gd_home_back", why="back to the preset")
        self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT + 4, between=[SC.GD_HOME])

    def pick(self, k: int):
        self.ctrl.click("gd_slot", (L.GD_SLOT_X[k], L.GD_SLOT_Y), why="Growth Data slot %d" % (k + 1))
        self._at_start = False
        self.ctrl.sleep(0.15)
        return self.settled()

    def read_slot(self, k: int) -> Slot:
        f = self.pick(k)
        btn = self.action(f.img)
        p = read_gd_panel(f.img, self.ocr)
        if btn == "remove":
            if not p.ok or p.type is None:
                self.log.step("note", "slot %d: %s" % (k + 1, p.summary()), img=f.img)
                raise SafetyError("couldn't read the piece in Growth Data slot %d (%s)" % (k + 1, "; ".join(p.problems)))
            self.log.step("read", "slot %d (%s): %s" % (k + 1, p.type, p.summary()), img=f.img)
            return Slot(k, p.type, p)
        for attempt in range(2):
            cx = self.tile_x(0, 0)
            if self.tile_present(f.img, cx):
                break
            if attempt == 0 and self.filter_now != ALL_PIECES:
                self.set_filter(ALL_PIECES)
                f = self.pick(k)
        else:
            self.log.step("note", "slot %d is empty and its strip shows no pieces" % (k + 1), img=f.img)
            return Slot(k, None, None)
        # Picking a slot opens its strip already at index 0 - no scroll loop needed
        self.ctrl.click("gd_tile", (self.tile_x(0, 0), L.GD_TILE_Y), why="strip: first piece (the slot's class)",
                        shot=False, pace=(0.03, 0.06))
        f = self.settled()
        p = read_gd_panel(f.img, self.ocr)
        self.log.step("read", "slot %d is empty; its strip holds %s pieces (%s)" % (k + 1, p.type, p.summary()),
                      img=f.img)
        return Slot(k, p.type, None)

    # ---- the strip -----------------------------------------------------------------------------------
    def _band(self, img):
        return cv2.cvtColor(crop(img, L.GD_STRIP), cv2.COLOR_BGR2GRAY)

    def _shift(self, a, b, forward: bool = True) -> Optional[int]:
        """How far the strip moved left from `a` to `b` (px), or None. Restricts search direction so
        strips of identical-looking icons never false-match an earlier/later twin."""
        w = a.shape[1]
        best = None
        for left in (int(w * 0.25), int(w * 0.5), int(w * 0.72)):
            band = a[10:-10, left:left + 160]
            if band.shape[1] < 160 or float(band.std()) < 8.0:
                continue
            if forward:
                search = b[:, :left + 160]
                x_off = 0
            else:
                search = b[:, left:]
                x_off = left
            if search.shape[1] < 160:
                continue
            res = cv2.matchTemplate(search, band, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            shift = left - (x_off + loc[0])
            if best is None or mx > best[0]:
                best = (mx, shift)
        if best is None or best[0] < 0.85:
            return None
        return int(best[1])

    def _wheel(self, notches: int, why: str):
        self.ctrl.park()
        before = self.ctrl.grab()
        self.ctrl.scroll("gd_scroll", notches, why=why, shot=False, pace=(0.015, 0.04))
        f = self.settled((L.GD_STRIP,))
        a, b = self._band(before.img), self._band(f.img)
        moved = float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16)))) >= 1.5
        if not moved:
            return f, 0, False
        s = self._shift(a, b, forward=(notches < 0))
        if s is None:
            if notches > 0:
                return f, -1, True
            raise SafetyError("couldn't tell how far the Growth Data strip moved after the mouse wheel")
        return f, s, True

    def tiles_from_start(self):
        f = self.settled()
        if self._at_start:
            return f
        f2, _, moved = self._wheel(START_NOTCHES, "strip: back to the start")
        if moved:
            for _ in range(MAX_WHEEL - 1):
                f2, _, moved2 = self._wheel(START_NOTCHES, "")
                if not moved2:
                    break
        self._at_start = True
        return f2

    def tiles(self, what: str, skip_top: bool = False):
        """Click the strip's tiles from the first one on; yields (index, shot, worn) after each click."""
        if skip_top:
            f = self.settled()
            self._at_start = True
        else:
            f = self.tiles_from_start()
        scrolled = 0.0
        notches = FIRST_NOTCHES
        i = 0
        nudges = 0
        while i < MAX_TILES:
            cx = self.tile_x(i, scrolled)
            if cx + L.GD_TILE_HW > L.GD_STRIP[2]:
                f2, s, moved = self._wheel(-notches, "strip: further on")
                self._at_start = False
                if not moved or s <= 0:
                    return
                if self.px_per_notch is None:
                    self.px_per_notch = s / float(notches)
                    notches = max(1, min(8, int(6 * L.GD_TILE_PITCH // max(1.0, self.px_per_notch))))
                    self.log.step("info", "one wheel turn moves the strip %d px; turning it %d at a time" % (
                        int(round(self.px_per_notch)), notches))
                scrolled += s
                f = f2
                continue
            if cx - L.GD_TILE_HW < L.GD_STRIP[0]:
                if nudges >= 2:
                    return
                nudges += 1
                f2, s, moved = self._wheel(2, "strip: nudge left")
                if not moved or s >= 0 or s == -1:
                    return
                scrolled += s
                f = f2
                continue
            if not self.tile_present(f.img, cx):
                return
            worn = has_portrait(f.img, cx)
            self.ctrl.click("gd_tile", (cx, L.GD_TILE_Y), why="%s: piece %d" % (what, i + 1), shot=False,
                            pace=(0.02, 0.05), park=False)
            f = self.settled()
            if not self.is_selected(f.img, cx):
                self.ctrl.sleep(0.15)
                f = self.settled()
            yield i, f, worn
            i += 1
            nudges = 0
        self.log.step("info", "checked first %d pieces of %s; stopping strip walk" % (MAX_TILES, what))
        return

    def select_tile(self, n: int, what: str):
        for i, f, _ in self.tiles(what, skip_top=True):
            if i == n:
                return f
        raise SafetyError("piece %d of %s isn't in the strip any more" % (n + 1, what))

    def find(self, want: Key, avoid_worn: bool, what: str, skip_top: bool = False):
        """Walk the strip for a piece with exactly the effects of `want`. Returns (shot, worn) or None."""
        worn_hit = None
        for i, f, worn in self.tiles(what, skip_top=skip_top):
            p = read_gd_panel(f.img, self.ocr)
            if p.key() != want:
                continue
            if not worn:
                return f, False
            if worn_hit is None and not avoid_worn:
                worn_hit = i
        if worn_hit is not None:
            return self.select_tile(worn_hit, what), True
        return None

    # ---- Notices -------------------------------------------------------------------------------------
    def notice(self, f, doll: str) -> None:
        text = " ".join(b.text for b in sorted(self.ocr.boxes(f.img, L.NT_MOVE_TEXT),
                                               key=lambda b: (round(b.cy / 15), b.x0)))
        if not (contains_phrase(text, "Growth Data", 0.65)
                or contains_phrase(text, "currently equipped", 0.65)
                or contains_phrase(text, "swap it out", 0.65)):
            self.log.step("note", "Notice: %r" % text, img=f.img)
            raise SafetyError("an unexpected Notice on Growth Data: %r (nothing pressed)" % text)
        self.log.step("read", "Notice: %r -> confirming swap" % text, img=f.img)
        self.ctrl.click("notice_confirm", why="Confirm: swap Growth Data piece to %s" % doll)

    def wait_remove(self, doll: str):
        deadline = time.time() + OPEN_TIMEOUT
        noticed = False
        while True:
            f, sid = self.ctrl.wait_for([SC.GD_STRIP, SC.NOTICE], OPEN_TIMEOUT, unknown_ok=True)
            if sid.name == SC.NOTICE:
                if noticed:
                    raise SafetyError("a second Notice came up; nothing pressed")
                self.notice(f, doll)
                noticed = True
                deadline = time.time() + OPEN_TIMEOUT
                continue
            t = self.action(f.img)
            if t == "remove":
                return self.settled()
            if time.time() > deadline:
                self.log.step("note", "the button reads %r" % t, img=f.img)
                raise SafetyError("the Growth Data button didn't turn into Remove (reads %r). Look at the game; "
                                  "nothing else was pressed" % t)
            self.ctrl.sleep(0.18)

    # ---- one doll ------------------------------------------------------------------------------------
    def doll(self, slot: int, doll: str, plan: dict) -> None:
        want = [piece_from_dict(d) for d in plan.get("pieces", [])]
        if len(want) != 6:
            self.gr.note("%s: no 6-piece Growth Data plan; left as it is" % doll)
            return
        self.gr.say("%s: opening Remolding" % doll)
        self.open(slot, doll)
        slots = [self.read_slot(k) for k in range(6)]
        have = Counter(s.type for s in slots)
        need = Counter(p.type for p in want)
        if None in have or have != need:
            self.gr.note("%s: her Growth Data slots read %s but the plan needs %s; Growth Data left as it is" % (
                doll, dict(have), dict(need)))
            self.close()
            return
        left = [piece_key(p) for p in want]
        kept: List[Key] = []
        for s in slots:
            k = s.piece.key() if s.piece else None
            if k is not None and k in left:
                left.remove(k)
                kept.append(k)
        todo: List[Tuple[Slot, Key, G.GPiece]] = []
        by_key = {piece_key(p): p for p in want}
        for s in slots:
            k = s.piece.key() if s.piece else None
            if k is not None and k in kept and s.k in [x.k for x in slots if x.piece and x.piece.key() == k][:kept.count(k)]:
                continue
            pick = next((x for x in left if x[0] == s.type), None)
            if pick is None:
                continue
            left.remove(pick)
            todo.append((s, pick, by_key[pick]))
        if not todo:
            self.gr.note("%s: her 6 Growth Data pieces already match the plan" % doll)
        done: List[Key] = list(kept)
        for s, k, p in todo:
            self.fix(doll, s, k, p, done)
        self.read_imago(doll, plan)
        if self.filter_now not in (None, ALL_PIECES):
            self.gr.say("putting the Growth Data filter back to All")
            self.set_filter(ALL_PIECES)
        self.close()

    def fix(self, doll: str, s: Slot, k: Key, p: G.GPiece, done: List[Key]) -> None:
        label = key_text(k)
        now = s.piece.summary() if s.piece else "empty"
        self.gr.say("%s: Growth Data slot %d needs %s" % (doll, s.k + 1, label))
        self.pick(s.k)
        rar = RARITY_LABEL.get(p.rarity)
        base = tuple(x for x in (rar, p.main) if x)
        # Always add the most selective substat vocation class (even on mixed-class substats) so large
        # T4 Main pools drop from ~60 tiles to ~10-15 tiles; never re-walk Main-only or All for a T4 piece.
        sub_cls = best_substat_filter(p)
        tries: List[GdWant] = []
        if sub_cls:
            tries.append(GdWant(base + (sub_cls,)))
        if base:
            tries.append(GdWant(base))
        else:
            tries.append(ALL_PIECES)
        avoid_worn = k in done
        hit = None
        want_key = k
        for w in tries:
            self.set_filter(w)
            self.pick(s.k)
            hit = self.find(k, avoid_worn, label, skip_top=True)
            if hit is not None:
                break
        if hit is None:
            # Fallback: pick the first free piece matching Rarity + Main Stat so the slot isn't left empty
            fb = GdWant(base) if base else ALL_PIECES
            self.set_filter(fb)
            self.pick(s.k)
            for i, f_cand, worn_cand in self.tiles(label, skip_top=True):
                if not worn_cand:
                    p_cand = read_gd_panel(f_cand.img, self.ocr)
                    if p_cand.ok and p_cand.type == s.type and p_cand.key() is not None:
                        hit = (f_cand, False)
                        want_key = p_cand.key()
                        label = key_text(want_key)
                        self.log.step("info", "%s: exact piece not found; using best %s match (%s)" % (
                            doll, fb.describe(), p_cand.summary()), img=f_cand.img)
                        break
        if hit is None:
            self.gr.note("%s: Growth Data %s not found (dismantled, or worn by her already?); slot %d left as it is "
                         "(%s)" % (doll, label, s.k + 1, now))
            return
        f, worn = hit
        btn = self.action(f.img)
        if btn == "remove":
            self.gr.note("%s: %s is already in slot %d" % (doll, label, s.k + 1))
            done.append(want_key)
            return
        if btn not in ("equip", "swap"):
            self.log.step("note", "button reads %r" % btn, img=f.img)
            raise SafetyError("%s: the Growth Data button reads %r; the app only knows Equip and Swap. Nothing "
                              "pressed" % (doll, btn))
        whose = " (worn by another doll)" if worn else ""
        if self.dry:
            self.gr.note("%s: would %s Growth Data %s%s in slot %d (now: %s)" % (doll, btn, label, whose, s.k + 1, now))
            done.append(want_key)
            return

        def check(img) -> Optional[str]:
            t = self.action(img)
            return None if t == btn else "the button reads %r, not %s" % (t, btn)

        self.ctrl.click("gd_action", why="%s %s on %s" % (btn, label, doll), verify=check)
        f = self.wait_remove(doll)
        got = read_gd_panel(f.img, self.ocr)
        if got.key() != want_key:
            self.log.step("note", "after %s the details show %s" % (btn, got.summary()), img=f.img)
            raise SafetyError("after %s the details show %s, not %s" % (btn, got.summary(), label))
        done.append(want_key)
        self.gr.changed += 1
        self.gr.note("%s: %s Growth Data %s in slot %d (was %s)" % (doll, "equipped" if btn == "equip" else "swapped in",
                                                                    label, s.k + 1, now), img=f.img)

    def read_imago(self, doll: str, plan: dict) -> None:
        f = self.settled()
        got = {}
        for c, r in zip(("Bulwark", "Vanguard", "Support", "Sentinel"), L.GD_IMAGO_NUM):
            t, _ = self.ocr.line(f.img, r, allow="0123456789", scale=2)
            got[c] = int(t) if t.isdigit() else None
        pts = plan.get("points") or {}
        txt = ", ".join("%s %s" % (G.SHORT_CLASS[c], "?" if got[c] is None else got[c]) for c in got)
        want = ", ".join("%s %d" % (G.SHORT_CLASS[c], pts.get(c, 0)) for c in got)
        same = all(got[c] is not None and got[c] == pts.get(c, 0) for c in got)
        if self.dry:
            self.log.step("read", "%s: Imago Factor in the game now %s (plan %s)" % (doll, txt, want), img=f.img)
        else:
            self.gr.note("%s: Imago Factor %s%s" % (doll, txt, "" if same else " (plan says %s)" % want), img=f.img)