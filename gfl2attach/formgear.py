"""Formation run, part 2: each doll's weapon and attachments in a game preset.

Per doll: opens her editor from her preset card's weapon box, equips her planned weapon (Grade order),
filters and mounts her planned attachments (muzzle + 3 set pieces, confirming swap Notices when a piece
is on another doll), puts the attachment filter back to Locked only on the last doll before switching
to Neural Helix, and runs part 3 (formkeys.py) if keys are planned.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from . import filterfind as FF
from . import layout as L
from . import screens as SC
from . import stats as S
from .control import SafetyError
from .storeroom import VALUE_CHARS
from .textparse import contains_phrase, parse_stat_value, similar, squash
from .vision import crop, ink_bbox_right

OPEN_TIMEOUT = 8.0
SETTLE = 1.4
MAX_TILES = 160                 # read at most this many tiles per list
MAX_WHEEL = 20
FIRST_NOTCHES = 8
TOP_NOTCHES = 28
MIN_VISIBLE = 80                # a row is clicked only with this much of it on screen
ALREADY = {"mounted", "equipped", "remove", "unmount", "dismount", "unequip", "takeoff", "removed"}


def button_word(text: str) -> str:
    """The button's word without stray marks OCR picks up beside it ("4  Replace" -> "Replace")."""
    words = re.findall(r"[A-Za-z]{3,}", text)
    return words[-1] if words else text.strip()


def _strip_weapon_tag(name: str) -> str:
    """Strip a leading weapon prefix like '[HG] ' (even if EasyOCR mangles the brackets)."""
    return re.sub(r"^[\[\(\{I1l\|]{0,2}\s*[A-Za-z]{2,5}\s*[\]\)\}\|1Il]?\s+", "", (name or "").strip()).strip()


def _name_matches(got: str, want: str) -> bool:
    """True when the editor's piece name matches `want` (tolerant of bracket OCR glitches on '[HG]')."""
    if similar(got, want) >= 0.85:
        return True
    a, b = _strip_weapon_tag(got), _strip_weapon_tag(want)
    return bool(a and b) and similar(a, b) >= 0.88


def _parse_label(label: str) -> Optional[str]:
    """Map an editor stat label to a canonical stat, ignoring trailing orange calibration icon noise
    (e.g. 'Attack A', 'Attack [A]', 'Attack Boost o') and stops at set-bonus lines."""
    txt = (label or "").strip()
    if not txt or contains_phrase(txt, "items", 0.80) or re.search(r"\[\s*\d", txt):
        return None
    st = S.canonical_stat(txt)
    if st is not None:
        return st
    words = [w for w in re.split(r"\s+", re.sub(r"[^A-Za-z ]+", " ", txt)) if w]
    for n in range(len(words), 0, -1):
        st = S.canonical_stat(" ".join(words[:n]))
        if st is not None:
            return st
    if words and len(words[-1]) > 3:
        st = S.canonical_stat(" ".join(words[:-1] + [words[-1][:-1]]))
        if st is not None:
            return st
    return None


def _read_row_value(img, ocr, stat: str, y: int) -> Tuple[Optional[int], str]:
    """Read an editor stat value, handling dimmer orange calibrated text and thin decimal points."""
    is_pct = S.is_percent(stat)
    valid = S.possible_shown(stat)
    full_rect = (L.ED_VALUE_X[0], y - 17, L.ED_VALUE_X[1], y + 16)
    rects = []
    for min_v, pad in ((85, 8), (110, 5)):
        box = ink_bbox_right(img, full_rect, min_value=min_v, pad=pad)
        if box is not None and box not in rects:
            rects.append(box)
    if full_rect not in rects:
        rects.append(full_rect)
    last_raw = ""
    raw_seen: List[str] = []
    for rect in rects:
        for scale in (2, 3):
            raw, _ = ocr.line(img, rect, allow=VALUE_CHARS, scale=scale)
            last_raw = raw
            if raw:
                raw_seen.append(raw)
            v = parse_stat_value(raw, is_pct)
            if v is not None and v in valid:
                return v, raw
    # Fallback for % stats when EasyOCR drops the tiny orange decimal dot (e.g. '+9.0%' -> '+90%'):
    # valid tenths on gold pieces are 26..150, while integer parts are 2..15, so the two can't be confused.
    if is_pct:
        for raw in raw_seen:
            if "." in raw:
                continue
            digits = re.sub(r"\D", "", raw)
            if digits.isdigit():
                v = int(digits)
                if v in valid:
                    return v, raw
    return None, last_raw


@dataclass
class EdPanel:
    name: str = ""
    sub: str = ""
    stats: List[Tuple[str, int]] = field(default_factory=list)
    equipped_by: Optional[str] = None
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return "%s (%s) %s" % (self.name, self.sub, ", ".join(
            "%s %s" % (S.short(s), S.format_value(s, v)) for s, v in self.stats))


def read_att_panel(img, ocr) -> EdPanel:
    p = EdPanel()
    boxes = [b for b in ocr.boxes(img, L.ED_NAME) if re.search(r"[A-Za-z0-9]", b.text)]
    p.name = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 12), b.x0))).strip()
    p.sub = ocr.line(img, L.ED_SUB)[0].strip()
    for y in L.ED_ROW_Y:
        lrect = (L.ED_LABEL_X[0], y - 17, L.ED_LABEL_X[1], y + 16)
        label, _ = ocr.line(img, lrect)
        stat = _parse_label(label)
        if stat is None and label.strip() and not contains_phrase(label, "items", 0.80):
            label2, _ = ocr.line(img, lrect, scale=2)
            stat = _parse_label(label2)
        if stat is None:
            break
        v, raw = _read_row_value(img, ocr, stat, y)
        if v is None:
            p.problems.append("couldn't read the value of %s (OCR %r)" % (stat, raw))
        else:
            p.stats.append((stat, v))
    eq_raw, _ = ocr.line(img, L.ED_EQUIPPED)
    em = re.search(r"(.+?)\s*Already\s*Equipped", eq_raw, re.IGNORECASE)
    if em:
        p.equipped_by = re.sub(r"^[^0-9A-Za-z]+", "", em.group(1)).strip() or None
    return p


def piece_matches(p: EdPanel, want: dict) -> bool:
    """The details show exactly the planned piece: name, stats in order and every value."""
    if p.problems or not _name_matches(p.name, want["name"]):
        return False
    if [s for s, _ in p.stats] != list(want["stats"]):
        return False
    return all(want["shown"].get(s) == v for s, v in p.stats)


def weapon_matches(text: str, want: str) -> bool:
    a, b = squash(text), squash(want)
    return bool(a) and (a == b or similar(text, want) >= 0.85)


class EditorFilter(FF.FilterFinder):
    """The Storeroom filter code (popup reading, Reset, choosing options, the popup's wheel), opened from the
    editor's diamond instead of the Storeroom's weapon-type list."""

    def __init__(self, run):                     # noqa: the Storeroom finder's own set-up isn't needed
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.label = ""
        self.popup_px = None
        self.popup_notches = FF.POPUP_FIRST_NOTCHES

    def open_popup(self, weapon: str = "All"):
        def check(img) -> Optional[str]:
            # on the weapon list the Grade drop-down sits where the attachment list has its diamond
            t, _ = self.ocr.line(img, L.ED_SORT_READ)
            return "the list's sort reads %r (the weapon list?)" % t if contains_phrase(t, "Grade", 0.75) else None
        self.ctrl.click("ed_filter", why="open the filter", verify=check)
        self.ctrl.wait_for([SC.FILTER_POPUP], OPEN_TIMEOUT, between=[SC.EDITOR])
        return self._popup_shot()

    def apply_here(self, want: "FF.Want") -> Tuple["FF.Want", List[str]]:
        g = self.open_popup()
        applied, missing = self.set_options(want, g.img)
        self.ctrl.click("filter_confirm", why="Confirm the filter (%s)" % ", ".join(applied.labels()) or "All")
        self.ctrl.wait_for([SC.EDITOR], OPEN_TIMEOUT, between=[SC.FILTER_POPUP])
        return applied, missing


class GearRun:
    def __init__(self, fr, supervise: int, dry: bool):
        self.fr = fr
        self.run = fr.run
        self.ctrl = fr.ctrl
        self.ocr = fr.ocr
        self.log = fr.log
        self.supervise = 0                       # fully automated during formation runs
        self.dry = dry
        self.filter = EditorFilter(fr.run)
        self.filter_touched = False
        self.filter_now: Optional[FF.Want] = None
        self.asked_once = True
        self.px_per_notch: Optional[float] = None
        self.report: List[str] = []
        self.changed = 0
        self.last_tile = None
        self._at_top = False

    # ---- helpers -------------------------------------------------------------------------------------
    def say(self, text: str) -> None:
        self.fr.status(text)

    def note(self, text: str, img=None) -> None:
        self.report.append(text)
        self.log.step("info", text, img=img)

    def settled(self, rects=(L.ED_GRID, (1205, 262, 1605, 620), L.ED_ACTION_TEXT)):
        """A shot of the editor once the list and details stop changing."""
        deadline = time.time() + SETTLE
        prev = None
        while True:
            f, _ = self.ctrl.wait_for([SC.EDITOR], OPEN_TIMEOUT)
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

    def head(self, img) -> str:
        return self.ocr.line(img, L.ED_HEAD)[0].strip()

    def action_text(self, img) -> str:
        return button_word(self.ocr.line(img, L.ED_ACTION_TEXT)[0])

    def ask(self, prompt: str) -> None:
        # Automated: no F9 confirmation pauses during formation setup
        return

    # ---- opening and closing the editor --------------------------------------------------------------
    def open_editor(self, slot: int, doll: str):
        r, c = divmod(slot, 2)
        x0, y0 = L.FO_CARD_X0[c], L.FO_CARD_Y0[r]
        wx0, wy0, wx1, wy1 = L.FO_CARD_WEAPON
        at = (x0 + (wx0 + wx1) // 2, y0 + (wy0 + wy1) // 2)
        name_rect = (x0 + L.FO_CARD_NAME[0], y0 + L.FO_CARD_NAME[1], x0 + L.FO_CARD_NAME[2], y0 + L.FO_CARD_NAME[3])

        def check(img) -> Optional[str]:
            t, _ = self.ocr.line(img, name_rect)
            got = self.fr._card_doll(t)
            return None if got == doll else "card %d reads %r, not %s" % (slot + 1, t, doll)

        self.ctrl.click("fo_weapon", at, why="%s's weapon box (opens her editor)" % doll, verify=check)
        f, _ = self.ctrl.wait_for([SC.EDITOR], OPEN_TIMEOUT, between=[SC.PRESET])
        f = self.settled()
        t, _ = self.ocr.line(f.img, L.ED_DOLL)
        if self.fr._card_doll(t) != doll:
            raise SafetyError("the editor shows %r, not %s" % (t, doll))
        self._at_top = False
        self.log.step("read", "%s's editor is open" % doll, img=f.img)
        return f

    def close_editor(self) -> None:
        self.ctrl.click("ed_close", why="close the editor")
        self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT, between=[SC.EDITOR])

    def pick_slot(self, k: int) -> str:
        """Click left slot button k (0 weapon, 1 muzzle-type, 2-4 set slots); returns the list title."""
        self.ctrl.click("ed_slot", (L.ED_SLOT_X, L.ED_SLOT_Y[k]), why="slot button %d" % k)
        self._at_top = False
        f = self.settled()
        h = self.head(f.img)
        deadline = time.time() + 1.5
        while not h and time.time() < deadline:
            self.ctrl.sleep(0.15)
            f = self.settled()
            h = self.head(f.img)
        self.log.step("read", "slot button %d: list %r" % (k, h), img=f.img)
        return h

    # ---- the list ------------------------------------------------------------------------------------
    def _grid(self, img):
        return cv2.cvtColor(crop(img, L.ED_GRID), cv2.COLOR_BGR2GRAY)

    def _shift(self, a, b) -> Optional[int]:
        """How far the list moved up from grid `a` to grid `b` (px), or None."""
        h = a.shape[0]
        best = None
        for top in (int(h * 0.1), int(h * 0.4), int(h * 0.65)):
            band = a[top:top + 100]
            if band.shape[0] < 100 or float(band.std()) < 8.0:
                continue
            res = cv2.matchTemplate(b, band, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(res)
            if best is None or mx > best[0]:
                best = (mx, top - loc[1])
        if best is None or best[0] < 0.85:
            return None
        return int(best[1])

    def _wheel(self, notches: int, why: str) -> Tuple[object, int, bool]:
        self.ctrl.park()
        before = self.ctrl.grab()
        self.ctrl.scroll("ed_scroll", notches, why=why, shot=False, pace=(0.015, 0.04))
        f = self.settled((L.ED_GRID,))
        a, b = self._grid(before.img), self._grid(f.img)
        moved = float(np.mean(np.abs(a.astype(np.int16) - b.astype(np.int16)))) >= 1.5
        if not moved:
            return f, 0, False
        s = self._shift(a, b)
        if s is None:
            if notches > 0:
                return f, -1, True
            raise SafetyError("couldn't tell how far the list moved after the mouse wheel")
        return f, s, True

    def to_top(self):
        f = self.settled()
        if self._at_top:
            return f
        for i in range(MAX_WHEEL):
            f, _, moved = self._wheel(TOP_NOTCHES, "list: back to the top" if i == 0 else "")
            if not moved:
                self._at_top = True
                return f
        raise SafetyError("the list kept moving after %d wheel turns up" % MAX_WHEEL)

    def tile_present(self, img, col: int, top: int) -> bool:
        y0, y1 = max(top, L.ED_GRID[1]), min(top + L.ED_TILE_W, L.ED_GRID[3])
        if y1 - y0 < 20:
            return False
        x0 = L.ED_TILE_X0[col]
        g = cv2.cvtColor(crop(img, (x0 + 4, y0, x0 + L.ED_TILE_W - 4, y1)), cv2.COLOR_BGR2GRAY)
        return float(np.percentile(g, 60)) > 95

    def is_selected(self, img, col: int, top: int) -> bool:
        x0 = L.ED_TILE_X0[col]
        y = max(top + 20, L.ED_GRID[1] + 5)
        strip = crop(img, (x0 - 6, y, x0 - 1, min(top + L.ED_TILE_W - 20, L.ED_GRID[3] - 5))).reshape(-1, 3)
        if len(strip) == 0:
            return False
        b, g, r = strip[:, 0].astype(int), strip[:, 1].astype(int), strip[:, 2].astype(int)
        return float(np.mean((r > 170) & (r - b > 90) & (g > 60))) > 0.5

    def tiles(self, what: str, start: int = 0, skip_top: bool = False):
        """Click tiles `start`, `start` + 1, ... in list order (row by row) and yield (index, shot) after
        each click, the tile selected. When `skip_top` is True, reads from the current view without
        scrolling up first (used for short filtered lists and Neural Helix slots that start at the top)."""
        if skip_top:
            f = self.settled()
            self._at_top = True
        else:
            f = self.to_top()
        if not self.tile_present(f.img, 0, L.ED_TILE_TOP0):
            return
        scrolled = 0
        k = start // len(L.ED_TILE_X0)
        notches = FIRST_NOTCHES
        while k * len(L.ED_TILE_X0) < MAX_TILES:
            top = int(round(L.ED_TILE_TOP0 + k * L.ED_PITCH_Y - scrolled))
            vis0, vis1 = max(top, L.ED_GRID[1]), min(top + L.ED_TILE_W, L.ED_GRID[3])
            if top < L.ED_GRID[1] - 40:
                f, s, moved = self._wheel(2, "list: up a little")
                if not moved or s >= 0:
                    raise SafetyError("the list didn't move up")
                scrolled += s
                continue
            if vis1 - vis0 < MIN_VISIBLE:
                f, s, moved = self._wheel(-notches, "list: further down")
                self._at_top = False
                if not moved:
                    return                                 # the end: this row isn't there
                if s <= 0:
                    raise SafetyError("the list moved the wrong way (%d px)" % s)
                if self.px_per_notch is None:
                    self.px_per_notch = s / float(notches)
                    notches = max(1, min(14, int(3.0 * L.ED_PITCH_Y // max(1.0, self.px_per_notch))))
                scrolled += s
                continue
            for col in range(len(L.ED_TILE_X0)):
                n = k * len(L.ED_TILE_X0) + col
                if n < start:
                    continue
                if not self.tile_present(f.img, col, top):
                    return                                 # the last row ends here
                x = L.ED_TILE_X0[col] + L.ED_TILE_W // 2
                y = (vis0 + vis1) // 2
                self.ctrl.click("ed_tile", (x, y), why="%s: tile %d" % (what, n + 1), shot=False,
                                pace=(0.03, 0.06), park=False)
                f = self.settled()
                if not self.is_selected(f.img, col, top):
                    self.ctrl.sleep(0.18)
                    f = self.settled()
                self.last_tile = (col, top)
                yield n, f
            k += 1
        raise SafetyError("read %d tiles of %s and the list went on" % (MAX_TILES, what))

    def walk(self, test, what: str, skip_top: bool = False):
        """Click the list's tiles until test(shot) returns a result (that tile is then selected).
        Returns (result, shot) or (None, last shot) at the end of the list."""
        f = None
        for n, f in self.tiles(what, skip_top=skip_top):
            res = test(f.img)
            if res is not None:
                return res, f
        return None, (f if f is not None else self.settled())

    def select_tile(self, n: int, what: str):
        """Select tile n (0-based, list order); returns the shot."""
        for i, f in self.tiles(what, start=n):
            return f
        raise SafetyError("tile %d of %s isn't in the list any more" % (n + 1, what))

    # ---- weapon --------------------------------------------------------------------------------------
    def do_weapon(self, doll: str, weapon: str) -> None:
        head = self.pick_slot(0)
        if not contains_phrase(head, "Weapons", 0.8):
            raise SafetyError("the weapon button shows a list titled %r, not Weapons" % head)
        f = self.settled()
        sort = self.ocr.line(f.img, L.ED_SORT_READ)[0]
        if not contains_phrase(sort, "Grade", 0.75):
            self.log.step("note", "the weapon list is sorted by %r (Grade expected); reading it anyway" % sort)
        self.say("%s: looking for %s" % (doll, weapon))

        def test(img):
            t, _ = self.ocr.line(img, L.ED_NAME)
            return t if weapon_matches(t, weapon) else None

        hit, f = self.walk(test, weapon)
        if hit is None:
            self.note("%s: %s isn't in her weapon list; weapon left as it is" % (doll, weapon), img=f.img)
            return
        lv = self.ocr.line(f.img, L.ED_WLEVEL)[0]
        btn = self.action_text(f.img)
        if squash(btn) == "equipped":
            self.note("%s: %s (%s) is already equipped" % (doll, weapon, lv))
            return
        if squash(btn) not in ("equip", "swap", "replace"):
            raise SafetyError("%s's button reads %r (expected Equip, Swap, Replace or Equipped)" % (weapon, btn))
        if self.dry:
            self.note("%s: would %s %s (%s)" % (doll, squash(btn), weapon, lv))
            return
        self.press(btn, "%s %s on %s" % (squash(btn), weapon, doll))
        f = self.wait_button(lambda t: squash(t) == "equipped", "Equipped")
        self.changed += 1
        self.note("%s: equipped %s (%s)" % (doll, weapon, lv), img=f.img)

    def press(self, label: str, why: str) -> None:
        def check(img) -> Optional[str]:
            t = self.action_text(img)
            return None if squash(t) == squash(label) else "the button reads %r, not %s" % (t, label)
        self.ctrl.click("ed_action", why=why, verify=check)

    def wait_button(self, ok, what: str):
        """Wait until the button text passes `ok`. Any Notice/Caution popup stating an attachment, weapon, or key
        is already equipped on another doll is confirmed automatically."""
        deadline = time.time() + OPEN_TIMEOUT
        noticed = False
        while True:
            f, sid = self.ctrl.wait_for([SC.EDITOR, SC.NOTICE], OPEN_TIMEOUT, unknown_ok=True)
            if sid.name == SC.NOTICE:
                if noticed:
                    raise SafetyError("a second Notice came up; nothing pressed")
                self.move_notice(f)
                noticed = True
                deadline = time.time() + OPEN_TIMEOUT
                continue
            t = self.action_text(f.img)
            if ok(t):
                return f
            if time.time() > deadline:
                self.log.step("note", "the button reads %r" % t, img=f.img)
                raise SafetyError("the button didn't turn into %s (reads %r). Look at the game; nothing else "
                                  "was pressed" % (what, t))
            self.ctrl.sleep(0.18)

    def move_notice(self, f) -> None:
        # Read L.NT_MOVE_TEXT first, falling back to the full Notice/Caution body box (weapon-swap Caution
        # dialogs center their text around y=470..570, below attachment-swap Notices).
        phrases = (
            "installed on",
            "removal",
            "already equipped",
            "currently equipped",
            "equipped by",
            "want to swap",
            "wish to swap",
            "swap it",
            "want to replace",
            "wish to replace",
        )

        def _read_box(rect) -> str:
            boxes = [b for b in self.ocr.boxes(f.img, rect) if b.text.strip()]
            return " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 15), b.x0))).strip()

        text = _read_box(L.NT_MOVE_TEXT)
        known_notice = bool(text) and any(contains_phrase(text, ph, 0.65) for ph in phrases)
        if not known_notice:
            wide = _read_box((540, 360, 1380, 640))
            if wide:
                text = wide
                known_notice = any(contains_phrase(text, ph, 0.65) for ph in phrases)
        if not known_notice:
            self.log.step("note", "Notice: %r" % text, img=f.img)
            raise SafetyError("a Notice the app doesn't know: %r (nothing pressed)" % text)
        self.log.step("read", "Notice / Caution: %r -> confirming" % text, img=f.img)
        self.ctrl.click("notice_confirm", why="Confirm swap/replace from another doll")

    # ---- attachments ---------------------------------------------------------------------------------
    def set_filter(self, want: FF.Want) -> None:
        if self.filter_now == want:
            return
        self.filter_touched = True
        applied, missing = self.filter.apply_here(want)
        self.filter_now = want
        self._at_top = False
        self.log.step("info", "filter: %s%s" % (", ".join(applied.labels()) or "All",
                                                  (" (left out: %s)" % ", ".join(missing)) if missing else ""))

    def do_slot(self, doll: str, k: int, plan: Dict[str, dict], done: set) -> None:
        head = self.pick_slot(k)
        if not head:
            # an empty filtered list shows no title: widen the filter to Locked only and look again
            self.set_filter(FF.LOCKED_ONLY)
            f = self.settled()
            head = self.head(f.img)
        slot = max(plan, key=lambda s: similar(s, head)) if plan and head else None
        if slot is None or similar(slot, head) < 0.85:
            if head:
                self.note("%s: slot %r has no planned piece; left as it is" % (doll, head))
            else:
                self.note("%s: slot button %d shows no list; left as it is" % (doll, k))
            return
        if slot in done:
            raise SafetyError("two slot buttons show %r" % slot)
        done.add(slot)
        want = plan[slot]
        label = "%s (%s)" % (want["name"], ", ".join("%s %s" % (S.short(s), S.format_value(s, want["shown"][s]))
                                                    for s in want["stats"]))
        # Shortcut: if this slot already shows the exact planned piece mounted, skip filtering
        f0 = self.settled()
        cur_p = read_att_panel(f0.img, self.ocr)
        cur_btn = self.action_text(f0.img)
        if squash(cur_btn) in ALREADY and piece_matches(cur_p, want):
            self.note("%s: %s is already on her (%s)" % (doll, label, cur_btn))
            return
        self.say("%s: looking for %s" % (doll, want["name"]))
        four = len(want["stats"]) == 4
        # An already-calibrated piece is permanently in Adjusted + Locked (never moves back to Not Calibrated),
        # so skip scanning dozens of uncalibrated tiles when calibrated=True.
        cal_want = bool(want["calibrated"])
        tries = [FF.Want(calibrated=cal_want, locked=True,
                         set_name=None if four else (want.get("set_name") or None))]
        if not cal_want:
            tries.append(FF.Want(calibrated=None, locked=True,
                                 set_name=None if four else (want.get("set_name") or None)))

        # Calibrated 3-piece set attachments never fill a full screen; skip scrolling to the top first
        short_list = (not four) and cal_want
        teammates = [d for d in getattr(self.fr, "dolls", ()) if d and squash(d) != squash(doll)]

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

        # Identical duplicate attachments (same name, stats & values): skip any copy already worn by a
        # teammate in this preset and prefer an unequipped copy before taking one from another team.
        hit, f = None, None
        fallback_other: Optional[Tuple[FF.Want, int]] = None
        seen_debug: List[str] = []
        for w in tries:
            self.set_filter(w)
            for n, f_cand in self.tiles(want["name"], skip_top=short_list):
                p = read_att_panel(f_cand.img, self.ocr)
                if not piece_matches(p, want):
                    if len(seen_debug) < 3:
                        seen_debug.append("tile %d: %s%s" % (
                            n + 1, p.summary(),
                            (" [problems: %s]" % "; ".join(p.problems)) if p.problems else ""))
                    continue
                if squash(self.action_text(f_cand.img)) in ALREADY:
                    hit, f = p, f_cand
                    break
                if _is_teammate(p.equipped_by):
                    self.log.step("info", "%s: skipping %s tile %d (already equipped by teammate %s)" % (
                        doll, want["name"], n + 1, p.equipped_by))
                    continue
                if p.equipped_by:
                    if fallback_other is None:
                        fallback_other = (w, n)
                    continue
                hit, f = p, f_cand
                break
            if hit is not None:
                break
        if hit is None and fallback_other is not None:
            fb_w, fb_n = fallback_other
            self.set_filter(fb_w)
            f = self.select_tile(fb_n, want["name"])
            hit = read_att_panel(f.img, self.ocr)
        if hit is None:
            dbg = (" | saw: " + " ; ".join(seen_debug)) if seen_debug else ""
            self.note("%s: %s %s not found (calibrated since the last scan? a Quick re-scan updates it)%s; left as "
                      "it is" % (doll, slot, label, dbg), img=f.img if f is not None else None)
            return
        btn = self.action_text(f.img)
        if squash(btn) in ALREADY:
            self.note("%s: %s is already on her (%s)" % (doll, label, btn))
            return
        if squash(btn) not in ("mount", "swap", "replace"):
            self.log.step("note", "button reads %r" % btn, img=f.img)
            raise SafetyError("%s: the button under %s reads %r; the app only knows Mount, Swap and Replace. Nothing pressed" % (
                doll, want["name"], btn))
        b0 = squash(btn)
        other = self.ocr.line(f.img, L.ED_EQUIPPED)[0] if b0 in ("swap", "replace") else ""
        if self.dry:
            self.note("%s: would %s %s in %s%s" % (doll, b0, label, slot, (" (now: %s)" % other) if other else ""))
            return
        self.press(btn, "%s %s on %s" % (b0, want["name"], doll))
        f = self.wait_button(lambda t: squash(t) not in ("mount", "swap", "replace") and bool(squash(t)),
                             "something other than Mount/Swap/Replace")
        self.changed += 1
        self.note("%s: mounted %s in %s (button now %r)" % (doll, label, slot, self.action_text(f.img)), img=f.img)

    def restore_filter(self) -> None:
        if self.filter_touched and self.filter_now != FF.LOCKED_ONLY:
            self.say("putting the filter back to Locked only")
            f = self.settled()
            if contains_phrase(self.ocr.line(f.img, L.ED_SORT_READ)[0], "Grade", 0.75):
                self.pick_slot(1)                # the weapon list has no filter: go to an attachment slot
            self.set_filter(FF.LOCKED_ONLY)

    # ---- one doll ------------------------------------------------------------------------------------
    def doll(self, slot: int, doll: str, weapon: Optional[str], pieces: Dict[str, dict], last: bool,
             keys: Optional[dict] = None) -> None:
        self.say("%s: opening her editor" % doll)
        self.open_editor(slot, doll)
        if weapon:
            self.do_weapon(doll, weapon)
        done: set = set()
        if pieces:
            for k in range(1, 5):
                self.do_slot(doll, k, pieces, done)
            missing = [s for s in pieces if s not in done]
            if missing:
                self.note("%s: no slot button showed %s" % (doll, ", ".join(missing)))
        # Only reset the attachment filter when staying on Weapon Attachments (not moving to Neural Helix)
        if last and not keys:
            self.restore_filter()
        if keys:
            from .formkeys import KeyStep
            KeyStep(self).doll(doll, keys, self.dry)
        self.close_editor()