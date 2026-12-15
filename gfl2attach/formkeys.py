"""Formation run, part 3: each doll's keys on the editor's Neural Helix tab.

Equips Fixed Keys (slots 1-3), Expansion (Peak) Key if the doll has one on global, Affinity Key, and
Universal (Common) Keys (slots 1-3). Keeps wanted keys already on her, equips missing ones in strict
slot 1 -> 2 -> 3 order, skips duplicate purple Common Keys already worn by teammates in this preset,
confirms Caution replace popups automatically, and never presses Remove.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np

from . import keys as K
from . import layout as L
from . import stats as S
from .control import SafetyError
from .storeroom import VALUE_CHARS
from .textparse import contains_phrase, parse_stat_value, similar, squash
from .vision import ink_bbox_right

FIXED_PICKS_JSON = os.path.join(os.path.dirname(__file__), "data", "fixed_key_picks.json")
EXPANSION_JSON = os.path.join(os.path.dirname(__file__), "data", "expansion_keys_global.json")


def has_expansion(doll: str) -> bool:
    """Her Neural Helix has a Peak (Expansion) Key slot on global (her editor then shows 8 slot buttons instead of 7)."""
    try:
        with open(EXPANSION_JSON, encoding="utf-8") as fh:
            data = json.load(fh).get("expansion_keys", {})
    except (OSError, ValueError):
        return False
    return any(squash(k) == squash(doll) and v for k, v in data.items())


def load_fixed_picks(path: str = FIXED_PICKS_JSON) -> Dict[str, List[str]]:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: list(v) for k, v in data.items() if not k.startswith("_") and isinstance(v, list)}


def load_general_fixed_picks(path: str = FIXED_PICKS_JSON) -> Dict[str, List[str]]:
    """General Content (mobbing/AoE) Fixed Key overrides from data/fixed_key_picks.json ('_general')."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    gen = data.get("_general")
    if not isinstance(gen, dict):
        return {}
    return {k: list(v) for k, v in gen.items() if isinstance(v, list)}


def fixed_picks_with_source(doll: str, mode: str = "bossing", st: Optional[dict] = None,
                            formation: Optional[str] = None,
                            picks: Optional[Dict[str, List[str]]] = None) -> Tuple[List[str], str]:
    """Resolve up to 3 Fixed Keys for `doll` and where they came from:
    1. planner.json per-formation override (`fixed_keys_form[formation][doll]`),
    2. planner.json global doll override (`fixed_keys[doll]`),
    3. data/fixed_key_picks.json '_general' override when `mode == 'general'`,
    4. data/fixed_key_picks.json Bossing / Gunsmoke default."""
    if st:
        if formation:
            f_over = ((st.get("fixed_keys_form") or {}).get(formation) or {}).get(doll)
            if isinstance(f_over, list) and f_over:
                return list(f_over[:3]), "custom for %s" % formation
        g_over = (st.get("fixed_keys") or {}).get(doll)
        if isinstance(g_over, list) and g_over:
            return list(g_over[:3]), "custom default"
    m = (mode or "bossing").strip().lower()
    if m == "general":
        for name, ks in load_general_fixed_picks().items():
            if squash(name) == squash(doll) and ks:
                return list(ks[:3]), "auto (general)"
    base = picks if picks is not None else load_fixed_picks()
    for name, ks in base.items():
        if squash(name) == squash(doll) and ks:
            return list(ks[:3]), "auto (bossing)" if m == "bossing" else "auto (same as bossing)"
    return [], ""


def fixed_picks_for(doll: str, mode: str = "bossing", st: Optional[dict] = None,
                    formation: Optional[str] = None,
                    picks: Optional[Dict[str, List[str]]] = None) -> List[str]:
    return fixed_picks_with_source(doll, mode=mode, st=st, formation=formation, picks=picks)[0]


@dataclass
class KeyPanel:
    name: str = ""
    kind: str = ""
    values: Dict[str, int] = field(default_factory=dict)
    button: str = ""
    equipped_by: Optional[str] = None

    @property
    def short(self) -> str:
        m = re.search(r"Key\s*[-\u2013:~]?\s*(.+)$", self.name)
        return m.group(1).strip() if m else self.name


def read_key_panel(img, ocr, with_stats: bool) -> KeyPanel:
    p = KeyPanel()
    boxes = [b for b in ocr.boxes(img, L.ED_NAME) if re.search(r"[A-Za-z0-9]", b.text)]
    p.name = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 14), b.x0))).strip()
    if not p.name:
        p.name = ocr.line(img, L.ED_NAME)[0].strip()
    p.kind = ocr.line(img, L.ED_SUB)[0].strip()
    if with_stats:
        for y in L.NH_ROW_Y:
            label, _ = ocr.line(img, (L.ED_LABEL_X[0], y - 15, L.ED_LABEL_X[1], y + 14))
            if contains_phrase(label, "Unknown", 0.8):
                continue
            stat = S.canonical_stat(label)
            if stat is None:
                break
            box = ink_bbox_right(img, (L.ED_VALUE_X[0], y - 15, L.ED_VALUE_X[1], y + 14), min_value=100, pad=5)
            if box is None:
                continue
            raw, _ = ocr.line(img, box, allow=VALUE_CHARS, scale=2)
            v = parse_stat_value(raw, True)
            if v is not None:
                p.values[stat] = v
    eq_raw, _ = ocr.line(img, L.ED_EQUIPPED)
    em = re.search(r"(.+?)\s*Already\s*Equipped", eq_raw, re.IGNORECASE)
    if em:
        p.equipped_by = re.sub(r"^[^0-9A-Za-z]+", "", em.group(1)).strip() or None
    from .formgear import button_word
    p.button = button_word(ocr.line(img, L.ED_ACTION_TEXT)[0])
    return p


@dataclass
class WantKey:
    label: str
    test: Callable[[KeyPanel], bool]
    found: Optional[int] = None          # tile index in the list
    on_her: bool = False
    slot: Optional[int] = None           # 1-based slot it sits in (badge), when on her


def fixed_want(name: str) -> WantKey:
    return WantKey(name, lambda p: contains_phrase(p.name, "Fixed Key", 0.72) and similar(p.short, name) >= 0.75)


def owned_want(k) -> WantKey:
    """A key of the key scan (keyplan.OwnedKey): match by name (handles keys evolved since the last scan)."""
    want = k.values()

    def test(p: KeyPanel) -> bool:
        if similar(p.short, k.short_name) < 0.80:
            return False
        if not want or not p.values or p.values == want:
            return True
        # Also accept keys evolved to 5.0% since the last key scan
        return all(p.values.get(s, v) >= v for s, v in want.items())

    return WantKey(k.label(), test)


def read_badge(img, ocr, col: int, top: int) -> Optional[int]:
    """The orange slot-number badge at a tile's top right: its digit, or None (no badge / unreadable)."""
    x0 = L.ED_TILE_X0[col]
    bx0, by0, bx1, by1 = (x0 + L.NH_BADGE[0], top + L.NH_BADGE[1], x0 + L.NH_BADGE[2], top + L.NH_BADGE[3])
    if by0 < L.ED_GRID[1] or by1 > L.ED_GRID[3]:
        return None
    c = img[by0:by1, bx0:bx1].astype(int)
    m = (c[:, :, 2] > 200) & (c[:, :, 1] > 60) & (c[:, :, 1] < 175) & (c[:, :, 0] < 100)
    if m.mean() < 0.08:
        return None
    n, lab, st, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=4)
    if n < 2:
        return None
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    x, y, w, h = st[i, 0], st[i, 1], st[i, 2], st[i, 3]
    if w < 14 or h < 14 or abs(w - h) > 8:
        return None
    sx0, sy0, sx1, sy1 = bx0 + x, by0 + y, bx0 + x + w, by0 + y + h
    sub = img[sy0:sy1, sx0:sx1]
    white = (sub.min(axis=2) > 170).astype(np.uint8) * 255
    big = cv2.resize(255 - white, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
    big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    im = cv2.cvtColor(big, cv2.COLOR_GRAY2BGR)
    t, _ = ocr.line(im, (0, 0, im.shape[1], im.shape[0]), allow="0123456789")
    t = t.strip()
    return int(t) if t in ("1", "2", "3") else None


class KeyStep:
    def __init__(self, gear):
        self.g = gear
        self.ctrl = gear.ctrl
        self.ocr = gear.ocr
        self.log = gear.log
        self.picks = load_fixed_picks()

    # ---- the tab and slots ---------------------------------------------------------------------------
    def helix_active(self, img) -> bool:
        from .vision import brightness
        return brightness(img, L.ED_UNDERLINE_HELIX) > 140 and brightness(img, L.ED_UNDERLINE_ATT) < 110

    def open_tab(self) -> None:
        f = self.g.settled()
        if self.helix_active(f.img):
            return
        self.ctrl.click("ed_helix", why="Neural Helix tab (keys)")
        for _ in range(12):
            self.ctrl.sleep(0.15)
            f = self.g.settled()
            if self.helix_active(f.img):
                return
        raise SafetyError("the Neural Helix tab didn't open")

    def pick(self, y: int, why: str, keep_scroll: bool = False) -> str:
        def check(img) -> Optional[str]:
            return None if self.helix_active(img) else "the Neural Helix tab isn't the open one"
        self.ctrl.click("nh_slot", (L.ED_SLOT_X, y), why=why, verify=check)
        if not keep_scroll:
            self.g._at_top = False
        f = self.g.settled()
        h = self.g.head(f.img)
        self.log.step("read", "%s: list %r" % (why, h), img=f.img)
        return h

    def _free_slot(self, ys: Tuple[int, ...], wants: List[WantKey]) -> Optional[int]:
        """Return the lowest 1-based slot index not currently occupied by any wanted key."""
        held = {w.slot for w in wants if w.on_her and w.slot is not None}
        for i in range(1, len(ys) + 1):
            if i not in held:
                return i
        return None

    # ---- one group -----------------------------------------------------------------------------------
    def group(self, doll: str, title: str, ys: Tuple[int, ...], wants: List[WantKey], with_stats: bool,
              dry: bool, auto_first: bool = False) -> None:
        """Equip `wants` strictly in slot order (slot 1 -> slot 2 -> slot 3).
        Clicking a slot button automatically resets the grid to the top, so we read directly from the
        current view (`skip_top=True`) without wasting wheel scrolls up. When `auto_first` is True
        (Affinity Key), clicks and equips the very first tile directly (always the doll's own key)."""
        if not wants:
            return
        what = "%s's %ss" % (doll, title)
        self.g.say("%s: equipping her %ss" % (doll, title))

        for slot_idx, want in enumerate(wants, 1):
            if slot_idx > len(ys):
                break
            y_btn = ys[slot_idx - 1]
            # Neural Helix opens on Exclusive Key slot 1 already; click explicit slot buttons for all others
            if not (title == "Exclusive Key" and slot_idx == 1):
                h = self.pick(y_btn, "%s slot %d" % (title, slot_idx))
            else:
                f0 = self.g.settled()
                h = self.g.head(f0.img)
                if not contains_phrase(h, title, 0.8):
                    h = self.pick(y_btn, "%s slot 1" % title)
            if not contains_phrase(h, title, 0.8):
                raise SafetyError("%s: the slot button at y %d shows %r, not %s. Her Neural Helix may have another "
                                  "layout: send a screenshot of it" % (doll, y_btn, h, title))

            # Shortcut for the Affinity Key: slot 1's first tile is always her own Affinity Key
            if auto_first and slot_idx == 1:
                hit_panel, f = None, None
                for n, f in self.g.tiles(what, skip_top=True):
                    hit_panel = read_key_panel(f.img, self.ocr, with_stats)
                    break
                if hit_panel is None:
                    self.g.note("%s: %s list is empty; skipped" % (doll, title))
                    return
                want.found = 0
                b = squash(hit_panel.button)
                if b == "remove":
                    want.on_her = True
                    want.slot = 1
                    self.g.note("%s: %s %s is already equipped" % (doll, title, hit_panel.name))
                    return
                if dry:
                    want.on_her = True
                    want.slot = 1
                    self.g.note("%s: would equip %s %s in slot 1" % (doll, title, hit_panel.name))
                    return
                if b not in ("equip", "replace"):
                    raise SafetyError("%s: the button under %s reads %r (expected Equip or Replace)" % (
                        doll, hit_panel.name, hit_panel.button))
                self.g.press(hit_panel.button, "%s %s on %s (slot 1)" % (hit_panel.button, hit_panel.name, doll))
                f = self.g.wait_button(lambda t: squash(t) == "remove", "Remove (equipped)")
                want.on_her = True
                want.slot = 1
                self.g.changed += 1
                self.g.note("%s: %s %s in slot 1 (%s)" % (doll, title, hit_panel.name, hit_panel.button.lower() + "d"),
                            img=f.img)
                return

            # Walk from the top of the current view (no pre-scroll up) to find only `want` for `slot_idx`.
            # Keys meant for later slots (`wants[slot_idx:]`) are ignored until their own slot's turn.
            # For duplicate purple Common Keys (identical name + stats), skip any copy already worn by a
            # teammate in this preset or already locked into an earlier slot on this doll, and prefer an
            # unequipped copy before taking a copy from a doll on another team.
            teammates = [d for d in getattr(self.g.fr, "dolls", ()) if d and squash(d) != squash(doll)]
            prefer_free = title in ("Universal Key", "Affinity Key")

            def _is_teammate(holder: Optional[str]) -> bool:
                if not holder:
                    return False
                h = squash(holder)
                for tm in teammates:
                    t_full = squash(tm)
                    t_short = squash(tm.split(":")[-1])
                    if h == t_full or (len(t_short) >= 4 and (h == t_short or t_short in h)):
                        return True
                    if similar(holder, tm) >= 0.80:
                        return True
                return False

            hit_panel, f = None, None
            fallback_other: Optional[int] = None
            for n, f in self.g.tiles(what, skip_top=True):
                p = read_key_panel(f.img, self.ocr, with_stats)
                if not want.test(p):
                    continue
                col, top = self.g.last_tile
                badge = read_badge(f.img, self.ocr, col, top)
                if squash(p.button) == "remove":
                    if badge == slot_idx:
                        want.found = n
                        want.on_her = True
                        want.slot = slot_idx
                        self.g.note("%s: %s %s is already in slot %d" % (doll, title, want.label, slot_idx))
                        hit_panel = p
                        break
                    if badge is not None and badge < slot_idx:
                        # Already worn by this doll in an earlier slot (e.g. two identical purple keys)
                        continue
                if prefer_free and _is_teammate(p.equipped_by):
                    self.log.step("info", "%s: skipping %s tile %d (already equipped by teammate %s)" % (
                        doll, want.label, n + 1, p.equipped_by))
                    continue
                if prefer_free and p.equipped_by and squash(p.button) != "remove":
                    # Worn by a doll outside this preset: remember as fallback, keep looking for a free copy
                    if fallback_other is None:
                        fallback_other = n
                    continue
                want.found = n
                hit_panel = p
                break

            if hit_panel is None and fallback_other is not None:
                f = self.g.select_tile(fallback_other, what)
                hit_panel = read_key_panel(f.img, self.ocr, with_stats)
                want.found = fallback_other

            if hit_panel is None:
                self.g.note("%s: %s %s isn't in the list; skipped" % (doll, title, want.label))
                continue
            if want.on_her and want.slot == slot_idx:
                continue

            b = squash(hit_panel.button)
            if dry:
                want.on_her = True
                want.slot = slot_idx
                self.g.note("%s: would put %s %s in slot %d" % (doll, title, want.label, slot_idx))
                continue
            if b not in ("equip", "replace"):
                raise SafetyError("%s: the button under %s reads %r (expected Equip or Replace)" % (
                    doll, want.label, hit_panel.button))
            self.g.press(hit_panel.button, "%s %s on %s (slot %d)" % (hit_panel.button, want.label, doll, slot_idx))
            f = self.g.wait_button(lambda t: squash(t) == "remove", "Remove (equipped)")
            want.on_her = True
            want.slot = slot_idx
            self.g.changed += 1
            self.g.note("%s: %s %s in slot %d (%s)" % (doll, title, want.label, slot_idx, hit_panel.button.lower() + "d"),
                        img=f.img)

    # ---- one doll ------------------------------------------------------------------------------------
    def doll(self, doll: str, keys, dry: bool) -> None:
        """`keys`: {"fixed": [names] or None, "peaks": [names] or None, "common": [OwnedKey or None] x3, "affinity": OwnedKey or None}."""
        fixed = keys.get("fixed")
        peaks = keys.get("peaks") or []
        common = [k for k in (keys.get("common") or []) if k is not None]
        aff = keys.get("affinity")
        if not (fixed or peaks or common or aff):
            return
        self.open_tab()
        if has_expansion(doll) or peaks:
            fy, peak, ay, uy = L.NH8_FIXED_Y, L.NH8_PEAK_Y, L.NH8_AFFINITY_Y, L.NH8_UNIVERSAL_Y
        else:
            fy, peak, ay, uy = L.NH_FIXED_Y, None, L.NH_AFFINITY_Y, L.NH_UNIVERSAL_Y
        if fixed:
            self.group(doll, "Exclusive Key", fy, [fixed_want(n) for n in fixed[:3]], False, dry)
        if peak is not None:
            pwants = [WantKey(pk, lambda p, pk=pk: contains_phrase(p.name, pk, 0.78) or contains_phrase(
                p.name, "Expansion Key", 0.8)) for pk in peaks[:1]] if peaks else [
                WantKey("Expansion Key", lambda p: contains_phrase(p.name, "Expansion Key", 0.8))]
            self.group(doll, "Peak Key", (peak,), pwants, False, dry)
        if aff is not None:
            self.group(doll, "Affinity Key", (ay,), [owned_want(aff)], True, dry, auto_first=True)
        if common:
            self.group(doll, "Universal Key", uy, [owned_want(k) for k in common], True, dry)


def keys_for(doll: str, dk, picks: Optional[Dict[str, List[str]]] = None,
             mode: str = "bossing", st: Optional[dict] = None,
             formation: Optional[str] = None) -> dict:
    """What part 3 puts on her: Fixed Keys (content-mode aware), Expansion Key, and Universal/Affinity keys."""
    fixed_list = fixed_picks_for(doll, mode=mode, st=st, formation=formation, picks=picks)
    fixed = fixed_list or None
    peaks: List[str] = []
    try:
        with open(EXPANSION_JSON, encoding="utf-8") as fh:
            data = json.load(fh).get("expansion_keys", {})
        for k, v in data.items():
            if squash(k) == squash(doll) and v:
                if isinstance(v, list):
                    peaks = [str(x) for x in v if x]
                else:
                    peaks = [str(v)]
                break
    except (OSError, ValueError):
        pass
    return {"fixed": fixed, "peaks": peaks, "common": list(dk.common) if dk is not None else [],
            "affinity": dk.affinity if dk is not None else None}


__all__ = ["KeyStep", "keys_for", "load_fixed_picks", "load_general_fixed_picks",
           "fixed_picks_with_source", "fixed_picks_for", "read_key_panel", "read_badge", "K"]