"""Set up a planner formation in a game preset (Formation > a preset). Part 1: the dolls and their order.

Screens (mapped from screen recordings of setting up and saving a preset):
- a preset: 6 doll cards (slot 1-2 top row, 3-4, 5-6), "<flag> N Name" top right, arrows left/right switch
  presets, Select Dolls and Save Preset at the bottom (Save Preset is yellow while there are changes);
- Select Dolls: element tabs, 3 columns of doll cards sorted by Combat Effectiveness; tapping a doll gives her
  an orange number = her slot (the order she was tapped in); Confirm, X;
- after Confirm: a popup with the dolls' Refitting Room loadouts and Synchronize. The app closes it with X;
- Save Preset with a slot empty asks "You can still add more Dolls, do you wish to save this preset?": Confirm.

The run (start on any preset's screen):
1. presses the arrows until the header shows the preset number you gave (it never renames anything);
2. opens Select Dolls, goes to the All tab and reads every card from the top (names and orange numbers);
3. check mode: closes the popup with X and reports the differences. Nothing changes.
4. set mode, when the order differs: taps the numbered dolls off (highest number first, so the others keep
   theirs), then taps the planner's dolls in slot order, checking each card's number after every tap; asks
   before Confirm when supervised; Confirm; closes the Refitting Room popup with X (never Synchronize);
   checks the cards' names; asks before saving when supervised; Save Preset; Confirm on the Notice (never
   "Don't show this again today"); waits for Save Preset to stop being yellow.
Single-doll mode (gear entry tagged with "_only_doll": True): skips Select Dolls, verifies that doll is on
the preset, updates only her weapon, attachments, keys, Growth Data and Fire Control, then saves.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from . import layout as L
from . import screens as SC
from .control import SafetyError
from .textparse import contains_phrase, squash, similar
from .vision import brightness, crop

OPEN_TIMEOUT = 8.0
TAP_TIMEOUT = 2.5
MAX_ARROWS = 24
MAX_SCROLLS = 45
SCROLL_NOTCHES = 5
UP_NOTCHES = 12


@dataclass
class Card:
    raw: str
    name: Optional[str]            # the planner's spelling, when it matches a known doll
    cx: int
    cy: int
    col: int
    badge: Optional[int]           # orange slot number, None = not in the preset
    badge_seen: bool               # an orange badge is there (even if its digit didn't read)


def _known_dolls() -> List[str]:
    from . import planner as P
    names = set(P.reference().get("dolls", {}).keys()) | set(P.OWNED_DOLLS) | set(P.PLANNED_DOLLS)
    return sorted(names)


def match_doll(raw: str, known: Sequence[str]) -> Optional[str]:
    s = squash(raw)
    if len(s) < 3:
        return None
    best, score = None, 0.0
    for n in known:
        r = similar(raw, n)
        if r > score:
            best, score = n, r
    return best if score >= 0.8 else None


def preset_number(img, ocr) -> Tuple[Optional[int], str]:
    """The preset's number and name from the header ("F8", "Preset 8": the flag reads as a letter)."""
    boxes = sorted(ocr.boxes(img, L.FO_HEADER), key=lambda b: b.x0)
    text = " ".join(b.text for b in boxes)
    if not boxes:
        return None, text
    m = re.search(r"(\d{1,2})\s*$", boxes[0].text.strip())
    if m is None:
        m = re.match(r"\D{0,2}(\d{1,2})\b", text)
    return (int(m.group(1)) if m else None), text


def _badge_rect(col: int, cy: int):
    r = L.SD_COL_RIGHT[col]
    return (r - 50, cy - 34, r, cy + 18)


def read_badge(img, ocr, col: int, cy: int) -> Tuple[bool, Optional[int]]:
    """(orange badge there, its digit). The digit is read from the badge's white pixels, enlarged."""
    x0, y0, x1, y1 = _badge_rect(col, cy)
    c = img[y0:y1, x0:x1].astype(np.int32)
    m = (c[:, :, 2] > 200) & (c[:, :, 1] > 60) & (c[:, :, 1] < 175) & (c[:, :, 0] < 100)
    if m.mean() < 0.08:
        return False, None
    ys, xs = np.nonzero(m)
    bx0, by0, bx1, by1 = x0 + xs.min(), y0 + ys.min(), x0 + xs.max() + 1, y0 + ys.max() + 1
    sub = img[by0:by1, bx0:bx1]
    white = (sub.min(axis=2) > 170).astype(np.uint8) * 255
    big = cv2.resize(255 - white, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST)
    big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    im = cv2.cvtColor(big, cv2.COLOR_GRAY2BGR)
    t, _ = ocr.line(im, (0, 0, im.shape[1], im.shape[0]), allow="0123456789")
    t = t.strip()
    if len(t) == 1 and t in "123456":
        return True, int(t)
    return True, None


def read_grid(img, ocr, known: Sequence[str]) -> List[Card]:
    cards: List[Card] = []
    for b in ocr.boxes(img, L.SD_GRID):
        t = b.text.strip()
        s = squash(t)
        if len(re.sub(r"[^a-z]", "", s)) < 3 or s.startswith("lv"):
            continue
        if b.y1 - b.y0 < 18 or b.cy > L.SD_GRID[3] - 30:      # a card cut off at the bottom
            continue
        col = min(range(3), key=lambda i: abs(b.x0 - L.SD_NAME_X0[i]))
        if abs(b.x0 - L.SD_NAME_X0[col]) > 70:
            continue
        seen, digit = read_badge(img, ocr, col, int(b.cy))
        cards.append(Card(t, match_doll(t, known), int(b.cx), int(b.cy), col, digit, seen))
    cards.sort(key=lambda c: (c.cy, c.cx))
    return cards


class FormationRun:
    def __init__(self, run, formation: str, preset: int, dolls: Sequence[Optional[str]], mode: str, supervise: int,
                 gear: Optional[Sequence[Optional[dict]]] = None, skip_dolls: bool = False):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.formation = formation
        self.preset = int(preset)
        self.raw_dolls = list(dolls)
        self.raw_gear = list(gear or []) + [None] * len(self.raw_dolls)
        self.single_slot = next((i for i, g in enumerate(self.raw_gear)
                                 if isinstance(g, dict) and g.get("_only_doll")), None)
        self.skip_dolls = bool(skip_dolls)
        self.dolls = [d for d in dolls if d]                 # slot order (planner slots 1-6, empty ones dropped)
        self.mode = mode                                      # "check", "dolls" or "full" (+ weapons, attachments)
        # per planner slot (same order as `dolls`, empty slots dropped): {"weapon": name, "pieces": {slot: piece}}
        self.gear = [g for d, g in zip(dolls, list(gear or []) + [None] * len(dolls)) if d]
        self.supervise = supervise
        self.known = _known_dolls()
        self.done: List[str] = []

    def status(self, text: str) -> None:
        try:
            self.run.on_status({"piece": "Preset %d" % self.preset, "note": text, "rolls_session": 0,
                                "gold_session": 0})
        except Exception:
            pass

    # ---- preset screen ---------------------------------------------------------------------------
    def goto_preset(self) -> None:
        f, _ = self.ctrl.wait_for([SC.PRESET], 6)
        tried = []
        for i in range(MAX_ARROWS + 1):
            n, text = preset_number(f.img, self.ocr)
            tried.append(str(n))
            if n == self.preset:
                self.log.step("read", "preset %d: %r" % (n, text), img=f.img)
                return
            if n is None:
                raise SafetyError("can't read the preset number in the header (read %r)" % text)
            if i == MAX_ARROWS:
                break
            name = "fo_next" if n < self.preset else "fo_prev"
            self.ctrl.click(name, why="preset %d -> %d" % (n, self.preset))
            f = self._wait_header_change(n)
        raise SafetyError("preset %d not reached after %d arrow presses (saw %s)" % (
            self.preset, MAX_ARROWS, ", ".join(tried)))

    def _wait_header_change(self, old: int):
        deadline = time.time() + OPEN_TIMEOUT
        while True:
            f, _ = self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT)
            n, _ = preset_number(f.img, self.ocr)
            if n is not None and n != old:
                g, _ = self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT)
                if preset_number(g.img, self.ocr)[0] == n:
                    return g
            if time.time() > deadline:
                raise SafetyError("the preset didn't change after the arrow (still %s)" % n)
            self.ctrl.sleep(0.3)

    def read_cards(self, img) -> List[Optional[str]]:
        """The 6 cards' dolls in slot order (None = empty card or unreadable name)."""
        out: List[Optional[str]] = []
        for r in range(3):
            for c in range(2):
                x0, y0 = L.FO_CARD_X0[c], L.FO_CARD_Y0[r]
                fill = brightness(img, (x0 + L.FO_CARD_FILL[0], y0 + L.FO_CARD_FILL[1],
                                        x0 + L.FO_CARD_FILL[2], y0 + L.FO_CARD_FILL[3]))
                if fill < 120:
                    out.append(None)
                    continue
                rect = (x0 + L.FO_CARD_NAME[0], y0 + L.FO_CARD_NAME[1], x0 + L.FO_CARD_NAME[2], y0 + L.FO_CARD_NAME[3])
                t, _ = self.ocr.line(img, rect)
                out.append(self._card_doll(t) or ("?" + t))
        return out

    def _card_doll(self, text: str) -> Optional[str]:
        """Names on the portraits read with junk around them ("AnBasti", "UAKlukaiLc"): the longest known
        name contained in the text."""
        hit = None
        for n in self.known:
            short = n.split(":")[-1].strip()            # "Nemesis: Gnosis" shows as "Gnosis" on a card
            for cand in (n, short):
                if len(squash(cand)) >= 4 and contains_phrase(text, cand, 0.8):
                    if hit is None or len(squash(cand)) > len(squash(hit[1])):
                        hit = (n, cand)
        if hit is None:
            m = match_doll(text, self.known)
            return m
        return hit[0]

    # ---- Select Dolls --------------------------------------------------------------------------
    def open_select(self):
        self.ctrl.click("fo_select", why="open Select Dolls")
        f, _ = self.ctrl.wait_for([SC.SELECT_DOLLS], OPEN_TIMEOUT)
        self.ctrl.click("sd_all", why="All tab (every doll)")
        self.ctrl.sleep(0.35)
        f, _ = self.ctrl.wait_for([SC.SELECT_DOLLS], OPEN_TIMEOUT)
        self._sd_at_top = True
        return f

    def _settled(self):
        prev = None
        for _ in range(8):
            self.ctrl.sleep(0.18)
            f, _ = self.ctrl.wait_for([SC.SELECT_DOLLS], OPEN_TIMEOUT)
            g = self._gray(f.img)
            if prev is not None and self._moved(prev, g) < 1.5:
                return f
            prev = g
        return f

    @staticmethod
    def _gray(img):
        return cv2.cvtColor(crop(img, L.SD_GRID), cv2.COLOR_BGR2GRAY)

    @staticmethod
    def _moved(a, b) -> float:
        return float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16))))

    def to_top(self):
        f = self._settled()
        for i in range(MAX_SCROLLS):
            self.ctrl.scroll("sd_scroll", UP_NOTCHES, why="top of the doll list" if i == 0 else "", shot=False,
                             pace=(0.02, 0.05))
            g = self._settled()
            if self._moved(self._gray(f.img), self._gray(g.img)) < 1.5:
                return g                                    # the list didn't move: it's at the top
            f = g
        raise SafetyError("the doll list kept moving after %d wheel turns up" % MAX_SCROLLS)

    def walk(self, want: Optional[str] = None, expect_badges: Optional[int] = None):
        """From the top, read the cards view by view. With `want`: stop when her card is fully on screen and
        return (frame, card). With `expect_badges`: stop as soon as all `expect_badges` numbered cards (1..N)
        have been read. Otherwise walk to the end of the list."""
        if getattr(self, "_sd_at_top", False):
            f = self._settled()
            self._sd_at_top = False
        else:
            f = self.to_top()
        seen: Dict[str, Card] = {}
        notches = SCROLL_NOTCHES
        for i in range(MAX_SCROLLS):
            cards = read_grid(f.img, self.ocr, self.known)
            names = {c.name or c.raw for c in cards}
            for c in cards:
                key = c.name or c.raw
                if key not in seen or (c.badge_seen and not seen[key].badge_seen):
                    seen[key] = c
                if want is not None and c.name == want and L.SD_CLICK_AREA[1] + 10 <= c.cy <= L.SD_CLICK_AREA[3] - 10:
                    return f, c
            if expect_badges is not None:
                badges = [c.badge for c in seen.values() if c.badge_seen and c.badge is not None]
                if not any(c.badge_seen and c.badge is None for c in seen.values()):
                    if expect_badges == 0 and i >= 0:
                        return f, seen
                    if len(badges) == expect_badges and sorted(badges) == list(range(1, expect_badges + 1)):
                        return f, seen
            self.ctrl.scroll("sd_scroll", -notches, why="", shot=False, pace=(0.02, 0.05))
            self._sd_at_top = False
            g = self._settled()
            if self._moved(self._gray(f.img), self._gray(g.img)) < 1.5:
                break                                       # the list didn't move: that was the end
            new = {c.name or c.raw for c in read_grid(g.img, self.ocr, self.known)}
            if names and new and not (names & new):
                if notches > 2:
                    notches = 2
                else:
                    raise SafetyError("one wheel step moved the doll list by more than a screen (rows could be "
                                      "skipped)")
            f = g
        else:
            raise SafetyError("the doll list didn't end after %d wheel steps" % MAX_SCROLLS)
        if want is not None:
            raise SafetyError("%s isn't in the Select Dolls list (read: %s)" % (want, ", ".join(sorted(seen))))
        return f, seen

    def read_selection(self, expect_count: Optional[int] = None) -> Dict[int, str]:
        f, seen = self.walk(expect_badges=expect_count)
        sel: Dict[int, str] = {}
        bad = []
        for key, c in seen.items():
            if c.badge_seen:
                if c.badge is None:
                    bad.append(key)
                elif c.badge in sel:
                    raise SafetyError("two dolls read with number %d (%s, %s)" % (c.badge, sel[c.badge], key))
                else:
                    sel[c.badge] = c.name or ("?" + c.raw)
        if bad:
            raise SafetyError("can't read the number on %s" % ", ".join(bad))
        if sorted(sel) != list(range(1, len(sel) + 1)):
            raise SafetyError("the numbers read aren't 1..%d: %s" % (len(sel), sel))
        self.log.step("read", "Select Dolls: %d dolls read; in the preset: %s" % (
            len(seen), ", ".join("%d %s" % kv for kv in sorted(sel.items())) or "none"), img=f.img)
        return sel

    def tap(self, name: str, expect: Optional[int], why: str) -> None:
        # Check the cards already on screen first so tapping 5-6 dolls doesn't scroll back to the top every time
        f = self.ctrl.grab()
        card = next((c for c in read_grid(f.img, self.ocr, self.known)
                     if c.name == name and L.SD_CLICK_AREA[1] + 10 <= c.cy <= L.SD_CLICK_AREA[3] - 10), None)
        if card is None:
            f, card = self.walk(want=name)

        def check(img) -> Optional[str]:
            got = match_doll(self.ocr.line(img, (card.cx - 110, card.cy - 18, card.cx + 110, card.cy + 18))[0],
                             self.known)
            return None if got == name else "the card there reads %r, not %s" % (got, name)
        self.ctrl.click("sd_card", (card.cx, card.cy), why=why, verify=check)
        deadline = time.time() + TAP_TIMEOUT
        while True:
            self.ctrl.sleep(0.25)
            f, _ = self.ctrl.wait_for([SC.SELECT_DOLLS], OPEN_TIMEOUT)
            seen, digit = read_badge(f.img, self.ocr, card.col, card.cy)
            if expect is None and not seen:
                return
            if expect is not None and seen and digit == expect:
                return
            if time.time() > deadline:
                raise SafetyError("after tapping %s her card shows %s, expected %s" % (
                    name, ("number %s" % digit) if seen else "no number",
                    ("number %d" % expect) if expect else "no number"))

    def close_select(self) -> None:
        self.ctrl.click("sd_close", why="close Select Dolls (nothing changed)")
        self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT)

    # ---- single-doll update -------------------------------------------------------------------
    def _go_single_doll(self) -> str:
        """Update only the single doll marked with `_only_doll` in `self.raw_gear`."""
        slot = self.single_slot
        target_doll = self.raw_dolls[slot] if slot is not None and slot < len(self.raw_dolls) else None
        target_gear = self.raw_gear[slot] if slot is not None and slot < len(self.raw_gear) else None
        if not target_doll:
            raise SafetyError("no doll in slot %d" % ((slot or 0) + 1))
        if target_doll not in self.known:
            raise SafetyError("unknown doll name in the plan: %s" % target_doll)
        self.status("going to preset %d (updating %s only)" % (self.preset, target_doll))
        self.goto_preset()
        f = self.ctrl.grab()
        before = self.read_cards(f.img)
        self.log.step("read", "cards now: %s" % ", ".join(d or "-" for d in before), img=f.img)
        if slot < len(before) and before[slot] == target_doll:
            card_idx = slot
        elif target_doll in before:
            card_idx = before.index(target_doll)
            self.log.step("info", "%s is in card slot %d (plan slot %d); updating her there" % (
                target_doll, card_idx + 1, slot + 1))
        else:
            raise SafetyError("%s isn't in preset %d (cards show: %s). Run full 'Set up in game...' first." % (
                target_doll, self.preset, ", ".join(d or "-" for d in before)))
        out: List[str] = ["single-doll update: %s (slot %d)" % (target_doll, card_idx + 1)]
        if target_gear:
            from .formapc import ApcStep
            from .formgear import GearRun
            from .formgrowth import GrowthStep
            gr = GearRun(self, self.supervise, dry=self.mode == "check")
            gs = GrowthStep(gr)
            ap = ApcStep(gr)
            if target_gear.get("weapon") or target_gear.get("pieces") or target_gear.get("keys"):
                gr.doll(card_idx, target_doll, target_gear.get("weapon"), target_gear.get("pieces") or {},
                        last=True, keys=target_gear.get("keys"))
            if target_gear.get("growth"):
                gs.doll(card_idx, target_doll, target_gear["growth"])
            if target_gear.get("apc"):
                ap.doll(card_idx, target_doll, target_gear["apc"])
            out.append(("weapons, attachments, keys, Growth Data and Fire Control: " + "; ".join(gr.report))
                       if gr.report else "nothing to report")
        f = self.ctrl.grab()
        if self.mode == "check" or not self._save_lit(f.img):
            return "preset %d: %s%s" % (self.preset, "; ".join(out),
                                         "" if self.mode == "check" else " (nothing to save)")
        if self.supervise >= 1:
            self.ctrl.wait_go("Save preset %d (updated %s)?" % (self.preset, target_doll))
        self.save()
        return "preset %d saved: %s" % (self.preset, "; ".join(out))

    # ---- the run ------------------------------------------------------------------------------
    def go(self) -> str:
        if self.single_slot is not None:
            return self._go_single_doll()
        if not self.dolls:
            raise SafetyError("the formation %s has no dolls" % self.formation)
        if len(self.dolls) > 6:
            raise SafetyError("more than 6 dolls")
        missing = [d for d in self.dolls if d not in self.known]
        if missing:
            raise SafetyError("unknown doll name(s) in the plan: %s" % ", ".join(missing))
        self.status("going to preset %d" % self.preset)
        self.goto_preset()
        f = self.ctrl.grab()
        before = self.read_cards(f.img)
        self.log.step("read", "cards now: %s" % ", ".join(d or "-" for d in before), img=f.img)
        want = self.dolls + [None] * (6 - len(self.dolls))
        out: List[str] = []
        if self.skip_dolls:
            out.append("Select Dolls skipped (updating selected gear parts only)")
        elif before == want:
            out.append("dolls already in order (%s)" % ", ".join(self.dolls))
        else:
            self.status("reading Select Dolls")
            self.open_select()
            filled_before = sum(1 for d in before if d is not None)
            sel = self.read_selection(expect_count=filled_before)
            now = [sel[k] for k in sorted(sel)]
            if self.mode == "check" or now == self.dolls:
                self.close_select()
                out.append(self._diff(now))
                if self.mode == "check":
                    return "preset %d: %s" % (self.preset, "; ".join(out))
            else:
                self.set_dolls(sel, now)
                out.append("dolls set to %s (was %s)" % (", ".join(self.dolls), ", ".join(now) or "empty"))
            f = self.ctrl.grab()
            cards = self.read_cards(f.img)
            if cards != want:
                raise SafetyError("the cards read %s, expected %s (not saved: check the preset and press Save "
                                  "Preset yourself, or go back to drop the changes)" % (cards, want))
        if self.mode in ("full", "check") and any(self.gear):
            from .formapc import ApcStep
            from .formgear import GearRun
            from .formgrowth import GrowthStep
            gr = GearRun(self, self.supervise, dry=self.mode == "check")
            gs = GrowthStep(gr)
            ap = ApcStep(gr)
            if self.skip_dolls:
                # Map each planned doll to whichever card slot she currently occupies on this preset
                todo = []
                for d, g in zip(self.dolls, self.gear):
                    if not g:
                        continue
                    if d in before:
                        todo.append((before.index(d), d, g))
                    else:
                        gr.note("%s: not on preset %d (Select Dolls skipped); skipped" % (d, self.preset))
            else:
                todo = [(i, d, g) for i, (d, g) in enumerate(zip(self.dolls, self.gear)) if g]
            last_ed = max((n for n, (_, _, g) in enumerate(todo)
                           if g.get("weapon") or g.get("pieces") or g.get("keys")), default=-1)
            for n, (i, d, g) in enumerate(todo):
                if g.get("weapon") or g.get("pieces") or g.get("keys"):
                    gr.doll(i, d, g.get("weapon"), g.get("pieces") or {}, last=n == last_ed, keys=g.get("keys"))
                if g.get("growth"):
                    gs.doll(i, d, g["growth"])
                if g.get("apc"):
                    ap.doll(i, d, g["apc"])
            out.append(("weapons, attachments, keys, Growth Data and Fire Control: " + "; ".join(gr.report))
                       if gr.report else "weapons, attachments, keys, Growth Data and Fire Control: nothing to report")
        f = self.ctrl.grab()
        if self.mode == "check" or not self._save_lit(f.img):
            return "preset %d: %s%s" % (self.preset, "; ".join(out),
                                         "" if self.mode == "check" else " (nothing to save)")
        if self.supervise >= 1:
            self.ctrl.wait_go("Save preset %d (%s)?" % (self.preset, ", ".join(self.dolls)))
        self.save()
        return "preset %d saved: %s" % (self.preset, "; ".join(out))

    def set_dolls(self, sel: Dict[int, str], now: List[str]) -> None:
        """Select Dolls is open with `sel` numbered: taps off (highest number first), then on in slot order,
        Confirm, close the Refitting Room popup."""
        for k in sorted(sel, reverse=True):
            self.status("removing %s" % sel[k])
            if sel[k].startswith("?"):
                raise SafetyError("can't tell which doll has number %d (%s)" % (k, sel[k]))
            self.tap(sel[k], None, "take %s out (number %d)" % (sel[k], k))
        for i, d in enumerate(self.dolls, 1):
            self.status("adding %s as number %d" % (d, i))
            self.tap(d, i, "%s = slot %d" % (d, i))
        check = self.read_selection(expect_count=len(self.dolls))
        if [check[k] for k in sorted(check)] != self.dolls:
            raise SafetyError("after the taps the numbers read %s, not the plan %s" % (check, self.dolls))
        if self.supervise >= 1:
            self.ctrl.wait_go("Confirm Select Dolls: %s?" % ", ".join("%d %s" % (i, d) for i, d in
                                                                     enumerate(self.dolls, 1)))
        self.ctrl.click("sd_confirm", why="Confirm: %s" % ", ".join(self.dolls))
        f, sid = self.ctrl.wait_for([SC.SYNC_POPUP, SC.PRESET], OPEN_TIMEOUT)
        if sid.name == SC.SYNC_POPUP:
            self.ctrl.click("sync_close", why="close the Refitting Room popup without Synchronize")
            f, _ = self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT)
        self.log.step("read", "cards after Confirm: %s" % ", ".join(d or "-" for d in self.read_cards(f.img)),
                      img=f.img)

    def save(self) -> None:
        f = self.ctrl.grab()
        if not self._save_lit(f.img):
            raise SafetyError("Save Preset isn't lit (nothing to save?)")
        self.ctrl.click("fo_save", why="Save Preset")
        f, sid = self.ctrl.wait_for([SC.NOTICE, SC.PRESET], OPEN_TIMEOUT)
        if sid.name == SC.PRESET and self._save_lit(f.img):
            self.ctrl.sleep(0.8)
            f, sid = self.ctrl.wait_for([SC.NOTICE, SC.PRESET], OPEN_TIMEOUT)
        if sid.name == SC.NOTICE:
            # Save Notice wraps across two lines ("You can still add more Dolls, do you wish to save this / preset?"):
            # use boxes() instead of line() so EasyOCR never squashes the two lines together.
            boxes = [b for b in self.ocr.boxes(f.img, (540, 455, 1380, 575)) if b.text.strip()]
            t = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 15), b.x0)))
            if not contains_phrase(t, "add more Dolls", 0.72):
                raise SafetyError("a Notice the app doesn't know: %r (nothing pressed)" % t)
            self.ctrl.click("notice_confirm", why="save with a slot empty")
        deadline = time.time() + OPEN_TIMEOUT
        while True:
            f, _ = self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT)
            if not self._save_lit(f.img):
                self.log.step("result", "preset %d saved" % self.preset, img=f.img)
                return
            if time.time() > deadline:
                raise SafetyError("Save Preset is still lit after saving")
            self.ctrl.sleep(0.4)

    @staticmethod
    def _save_lit(img) -> bool:
        px = crop(img, L.FO_SAVE_RECT).reshape(-1, 3).astype(np.int32)
        return float(np.mean(px)) > 90 and float(np.median(px[:, 2] - px[:, 0])) > 60

    def _diff(self, now: List[str]) -> str:
        if now == self.dolls:
            return "matches the plan (%s)" % ", ".join(now)
        parts = ["game: %s" % (", ".join("%d %s" % (i, d) for i, d in enumerate(now, 1)) or "empty"),
                 "plan: %s" % ", ".join("%d %s" % (i, d) for i, d in enumerate(self.dolls, 1))]
        extra = [d for d in now if d not in self.dolls]
        miss = [d for d in self.dolls if d not in now]
        if extra:
            parts.append("not in the plan: %s" % ", ".join(extra))
        if miss:
            parts.append("missing: %s" % ", ".join(miss))
        if not extra and not miss:
            parts.append("same dolls, different order")
        return "; ".join(parts)