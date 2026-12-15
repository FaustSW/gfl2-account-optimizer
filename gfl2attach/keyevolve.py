"""Evolve planned key stats (Storeroom > key list > a key > Proceed to Evolution > plus > Build).

For each key in the evolve queue (keyplan.EvolveItem, in queue order) the run:
1. walks the key list like the key scan (keyscan.KeyScan: same geometry, same checks) to the key's place
   from the latest key scan, clicks it and checks the panel still shows that key (name and values);
2. presses Proceed to Evolution and checks the Evolution screen shows the same key and values;
3. unlocks Unknown rows via Select Stat Array (when queued) and presses plus on each planned stat until the
   count reaches the planned steps, checking the count after every press and the green preview (+x%);
4. checks the cost: gold need = 9,000 per step (or 67,000 for 9 steps from 0.5% -> 5.0%), have >= need, and
   checks all visible material tiles (Universal Chain Keys, Conductor V, Conductor VI) against reserves;
5. asks first when supervised, then presses Build and waits for the screen to show the new values with
   every count back at 0; anything else (a popup the app hasn't seen) stops the run, nothing more pressed;
6. saves the new values to the key scan (so the plan and queue update), presses back, and walks on to
   the next queued key.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from . import keys as K
from . import keyplan as KP
from . import layout as L
from . import screens as SC
from . import stats as S
from . import storeroom as ST
from .control import Paused, SafetyError
from .keyscan import COLS, KEY_GRID, MAX_SHIFT, ROW_TOL, KeyScan
from .textparse import contains_phrase, similar
from .vision import checkbox_state

PLUS_TIMEOUT = 2.5
BUILD_TIMEOUT = 15.0
OPEN_TIMEOUT = 8.0
KE_CONDUCTOR_2 = (1708, 905, 1805, 940)   # 3rd material tile when 0.5% -> 5.0% shows both Conductor V & VI
_ONE_FIX = str.maketrans("Il", "11")


class AllDone(Exception):
    pass


class Rewalk(Exception):
    """The list isn't where the run left it (after an evolution or a pause): walk from the top again."""


class NotEnough(Exception):
    """Materials or gold below what's needed (or below the reserve): the run ends without building."""


@dataclass
class EvoRow:
    label: str
    stat: Optional[str]
    unknown: bool
    value: Optional[int] = None        # tenths
    preview: Optional[int] = None      # tenths (green "+x%")
    count: Optional[int] = None
    text: str = ""


@dataclass
class EvoScreen:
    name: str
    kind: Optional[str]
    rows: List[EvoRow]
    gold: Tuple[Optional[int], Optional[int]]
    chain: Tuple[Optional[int], Optional[int]]
    conductor: Tuple[Optional[int], Optional[int]]
    conductor2: Tuple[Optional[int], Optional[int]] = (None, None)

    def row_of(self, stat: str) -> Optional[int]:
        for i, r in enumerate(self.rows):
            if r.stat == stat:
                return i
        return None


def _num(s: str) -> Optional[int]:
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _have_need(text: str) -> Tuple[Optional[int], Optional[int]]:
    cleaned = (text or "").replace(",", "")
    m = re.search(r"(\d+)\s*/\s*(\d+)", cleaned)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2))


def _value_line(text: str) -> Tuple[Optional[int], Optional[int]]:
    nums = re.findall(r"(\d{1,2})\.(\d)", text or "")
    if not nums:
        digits = re.sub(r"\D", "", text or "")
        if digits in ("50", "150"):
            return 50, None
        return None, None
    v = int(nums[0][0]) * 10 + int(nums[0][1])
    if v == 150:
        v = 50
    p = int(nums[1][0]) * 10 + int(nums[1][1]) if len(nums) >= 2 else None
    return v, p


def read_count(img, ocr, i: int) -> Optional[int]:
    """Read the step counter between - and + with 3x/2x upscale and lone 'I'/'l' -> '1' normalization."""
    y = L.KE_ROW_Y[i]
    rect = (L.KE_COUNT_X[0], y - 17, L.KE_COUNT_X[1], y + 17)
    for scale, allow in ((3, "0123456789"), (2, "0123456789"), (3, "0123456789Il")):
        t, _ = ocr.line(img, rect, allow=allow, scale=scale)
        raw = t.strip()
        fixed = raw.translate(_ONE_FIX) if (raw and not any(ch.isdigit() for ch in raw)) else raw
        v = _num(fixed)
        if v is not None and 0 <= v <= 15:
            return v
    return None


def read_evo(img, ocr) -> EvoScreen:
    # Sort line-by-line first so wrapped 2-line key names (e.g. "Common Key - Strategic / Negotiation") stay in order
    name_boxes = [b for b in ocr.boxes(img, L.KE_NAME) if b.text.strip()]
    name = re.sub(r"\s+", " ", " ".join(
        b.text for b in sorted(name_boxes, key=lambda b: (round(b.cy / 16), b.x0))
    )).strip()
    m = re.match(r"^\W*([A-Za-z]+)\s*Ke[yv]\s*[-~=:\u2013\u2014_.]*\s*(\S.*)$", name, re.IGNORECASE)
    if m:
        name = "%s Key - %s" % (m.group(1).capitalize(), m.group(2).strip())
    kind = K.match_kind(ocr.line(img, L.KE_KIND)[0])
    rows: List[EvoRow] = []
    for i, ly in enumerate(L.KE_LABEL_Y):
        label, _ = ocr.line(img, (1380, ly - 16, 1720, ly + 16))
        if K.contains_unknown(label):
            rows.append(EvoRow(label, None, True))
            continue
        stat = S.canonical_stat(label)
        y = L.KE_ROW_Y[i]
        vt, _ = ocr.line(img, (L.KE_VALUE_X[0], y - 19, L.KE_VALUE_X[1], y + 19), allow="0123456789.%+", scale=2)
        v, p = _value_line(vt)
        rows.append(EvoRow(label, stat, False, v, p, read_count(img, ocr, i), vt))

    def tiles(rect):
        return " ".join(b.text for b in ocr.boxes(img, rect, allow="0123456789/", scale=2))

    gold_t, _ = ocr.line(img, L.KE_GOLD, allow="0123456789/,", scale=2)
    return EvoScreen(
        name, kind, rows,
        _have_need(gold_t),
        _have_need(tiles(L.KE_CHAIN)),
        _have_need(tiles(L.KE_CONDUCTOR)),
        _have_need(tiles(KE_CONDUCTOR_2)),
    )


@dataclass
class ArrayOption:
    stat: str
    col: int
    cb_x: int
    cb_y: int
    owned: bool
    state: str                         # "on" / "off" / "unknown" / "owned"


def read_array_popup(img, ocr) -> Tuple[List[ArrayOption], Tuple[Optional[int], Optional[int]], Tuple[Optional[int], Optional[int]]]:
    """Read the Select Stat Array popup: each stat card (stat, Owned, checkbox state) + Requires tiles."""
    boxes = [b for b in ocr.boxes(img, L.KE_ARRAY_VIEW) if b.text.strip()]
    opts: List[ArrayOption] = []
    seen: set = set()
    for b in sorted(boxes, key=lambda b: (round(b.cy / 20), b.x0)):
        st = S.canonical_stat(b.text)
        if st not in K.KEY_STATS or st in seen:
            continue
        col = 0 if b.cx < 960 else 1
        cy = int(round(b.cy))
        cb_x = L.KE_ARRAY_CB_X[col]
        right_rect = (760 if col == 0 else 1225, cy - 22, 945 if col == 0 else 1415, cy + 22)
        rt, _ = ocr.line(img, right_rect)
        owned = contains_phrase(rt, "Owned", 0.75)
        state = "owned" if owned else checkbox_state(img, cb_x, cy, half=10)
        seen.add(st)
        opts.append(ArrayOption(st, col, cb_x, cy, owned, state))

    def _tiles(rect):
        return " ".join(b.text for b in ocr.boxes(img, rect, allow="0123456789/", scale=2))

    return opts, _have_need(_tiles(L.KE_ARRAY_CHAIN)), _have_need(_tiles(L.KE_ARRAY_CONDUCTOR))


def _same_values(rec_stats: Sequence[Sequence], vals: Dict[str, int]) -> bool:
    want = {s[0]: s[1] for s in rec_stats if s[0] != K.UNKNOWN}
    return want == vals


@dataclass
class Done:
    pos: int
    name: str
    steps: List[Tuple[str, int, int]]
    gold: int
    note: str = ""


class KeyEvolver(KeyScan):
    """Walks the key list (KeyScan) but clicks only the keys in the queue, and evolves each."""
    step_px = 180
    max_notches = 7

    def __init__(self, run, items: Sequence[KP.EvolveItem], scan_id: int, records: Dict[int, dict],
                 supervise: int, reserve: Dict[str, int]):
        super().__init__(run)
        self.items = {it.key.pos: it for it in items}
        self.queue_order = [it.key.pos for it in items]
        self.key_scan_id = scan_id
        self.expect = {p: records[p] for p in self.items if p in records}
        self.supervise = supervise
        self.reserve = reserve
        self.finished: Dict[int, Done] = {}
        self.skipped: Dict[int, str] = {}
        self.last_click: Optional[Tuple[int, int]] = None
        self.gold_spent = 0
        self.steps_done = 0
        self._checked_slots: Dict[int, set] = {}

    def _reset_tracking(self) -> None:
        super()._reset_tracking()
        if hasattr(self, "_checked_slots"):
            self._checked_slots.clear()

    def scroll_down(self, img):
        """Scroll gently (~140 px) and snap to visible row tops even when identical purple rows repeat."""
        before = img
        step = min(self.notches, self.max_notches)
        self.ctrl.scroll("key_scroll", -step, why="next rows", shot=False, pace=(0.02, 0.05))
        self.tracking = False
        f = self.settled()
        if ST.same_view(before, f.img, KEY_GRID) < 0.5:
            self.cur_img = f.img
            self.tracking = True
            return 0, f.img
        s, note = ST.measure_shift(before, f.img, MAX_SHIFT, KEY_GRID)
        if s is not None and s > 0:
            if self.px_per_notch is None:
                self.px_per_notch = s / float(step)
                self.notches = max(1, min(self.max_notches, int(self.step_px // self.px_per_notch)))
                self.log.step("info", "one wheel turn moves the list %d px; walking %d at a time" % (
                    int(round(self.px_per_notch)), self.notches))
            self.offset += s
        else:
            est = (self.px_per_notch or 24.0) * step
            self.offset += est
        for t in ST.row_tops(f.img, KEY_GRID):
            m = self.map_row(t)
            if m is None:
                continue
            g, off = m
            if abs(off) <= ROW_TOL + 8:
                self.offset = self.row_cy(g) - t
                break
        self.cur_img = f.img
        self.tracking = True
        return int(round(s if (s is not None and s > 0) else (self.px_per_notch or 24.0) * step)), f.img

    # ---- list walking (KeyScan, with only the queued tiles clicked) -----------------------------
    def _row_slots(self, sec, g: int) -> List[Tuple[int, int]]:
        """(col, pos) pairs on global row `g` of `sec`."""
        n = sec.cols_in(g)
        out = []
        for col in range(n):
            _, pos = self.pos_of(g, col)
            out.append((col, pos))
        return out

    def _matches_item(self, rec: dict, old: dict) -> bool:
        """True when `rec` is the same key as `old` (same kind, name, first stat, and all known stats >= old)."""
        if rec["kind"] != old["kind"] or similar(rec["name"], old["name"]) < 0.9:
            return False
        old_known = [(s[0], s[1]) for s in old["stats"] if s[0] != K.UNKNOWN]
        new_known = {s[0]: s[1] for s in rec["stats"] if s[0] != K.UNKNOWN}
        if old_known:
            first_st, first_val = old_known[0]
            if new_known.get(first_st) != first_val:
                return False
        for st, val in old_known:
            if st not in new_known or new_known[st] < val:
                return False
        return True

    def _sync_hand_evolved(self, orig_pos: int, live_pos: int, p: K.KeyPanel, rec: dict, img) -> None:
        """If a key was unlocked/evolved by hand since the scan, update its DB record immediately."""
        old = self.expect[orig_pos]
        old_vals = {s[0]: s[1] for s in old["stats"] if s[0] != K.UNKNOWN}
        new_vals = {s[0]: s[1] for s in rec["stats"] if s[0] != K.UNKNOWN}
        if old_vals == new_vals and sum(1 for s in old["stats"] if s[0] == K.UNKNOWN) == sum(
                1 for s in rec["stats"] if s[0] == K.UNKNOWN):
            return
        new_stats = []
        for idx, new_s in enumerate(rec["stats"]):
            st, val, color, base, extra = list(new_s)
            old_s = old["stats"][idx] if idx < len(old["stats"]) else None
            if old_s and old_s[0] == st:
                base = old_s[3] if old_s[3] is not None else old_s[1]
                if val > old_s[1]:
                    color = "orange"
            elif old_s and old_s[0] == K.UNKNOWN and st != K.UNKNOWN:
                base = KP.UNLOCK_START
                color = "orange" if val > KP.UNLOCK_START else "white"
            new_stats.append([st, val, color, base, extra])
        if self.db is not None:
            self.db.update_key_stats(self.key_scan_id, orig_pos, new_stats)
        self.expect[orig_pos] = dict(old, stats=new_stats)
        self.log.step("info", "#%d %s was unlocked/evolved by hand since the scan (%s); updated the database" % (
            orig_pos, p.name, p.summary()), img=img)

    def read_row(self, g: int, top: int, img):
        sec = self.section_of(g)
        n = sec.cols_in(g)
        for c in range(COLS):
            here = ST.tile_present(img, c, top, KEY_GRID)
            if c < n and not here:
                raise SafetyError("the %s section's row %d shows %d keys, but Own %d puts %d there" % (
                    sec.kind, g - sec.row0 + 1, c, sec.own, n))
        sec_items = [p for p in self.queue_order
                     if p not in self.finished and p not in self.skipped
                     and self.expect.get(p, {}).get("kind") == sec.kind]
        for pos in sec_items:
            img = self.visit_with_shift(sec, g, 0, top, pos)
        self.done_rows[g] = n
        self.full_rows.add(g)
        if all(p in self.finished or p in self.skipped for p in self.items):
            raise AllDone()
        return img

    def visit_with_shift(self, sec, g: int, col: int, top: int, orig_pos: int):
        """Find `orig_pos` anywhere in `sec` without re-clicking already-checked tiles."""
        old = self.expect.get(orig_pos)
        if old is None:
            raise SafetyError("key %d isn't in the key scan" % orig_pos)
        checked = self._checked_slots.setdefault(orig_pos, set())
        cands: List[Tuple[int, int, int]] = []
        for rg in range(sec.row0, sec.row0 + sec.rows):
            for rc, rpos in self._row_slots(sec, rg):
                if (rg, rc) in checked:
                    continue
                if rpos == orig_pos:
                    prio = 0
                elif rg == sec.row0:
                    prio = 1 + rc
                else:
                    prio = 10 + abs(rpos - orig_pos)
                cands.append((prio, rg, rc))
        cands.sort(key=lambda t: (t[0], t[1], t[2]))
        deferred = False
        for _, rg, rc in cands:
            rtop = int(round(self.row_cy(rg) - self.offset))
            if rtop < L.KY_FULL_TOP:
                continue
            if rtop > 765:
                deferred = True
                continue
            checked.add((rg, rc))
            self._expect_orig = orig_pos
            img = self.read_tile(rg, rc, rtop)
            p = self.cur_panel
            rec = K.record(p)
            if self._matches_item(rec, old):
                _, live_pos = self.pos_of(rg, rc)
                if live_pos != orig_pos:
                    self.log.step("info", "found queued #%d (%s) at slot #%d" % (
                        orig_pos, old["name"], live_pos), img=img)
                self._sync_hand_evolved(orig_pos, live_pos, p, rec, img)
                return self._evolve_loaded(rg, rc, orig_pos, img)
        if deferred:
            return self.cur_img
        raise SafetyError("key #%d (%s) was not found in %s: scan the keys again" % (
            orig_pos, old["name"], sec.kind))

    def check_selection(self, img, s: int, note: str) -> None:
        if self.last_click is None:
            return
        g, c = self.last_click
        want = int(round(self.row_cy(g) - self.offset))
        if want + L.ST_TILE < L.KY_FULL_TOP + 30:
            return
        tops = ST.row_tops(img, KEY_GRID)
        sel = [(cc, t) for t in tops for cc in range(COLS) if ST.is_selected(img, cc, t, KEY_GRID)]
        if not (len(sel) == 1 and sel[0][0] == c and abs(sel[0][1] - want) <= 4):
            self.log.step("note", "after the scroll the selected key is at %s, expected column %d at y %d (%s)" % (
                sel, c + 1, want, note), img=img)
            raise SafetyError("lost track of the list: after the scroll the last key opened isn't where the "
                              "measured move puts it")

    def _take(self, p: K.KeyPanel, sec, pos: int, g: int, col: int, img) -> None:
        self.cur_panel = p
        self.last_click = (g, col)

    def result(self, whole: bool, why: str = ""):
        return None

    def abandon(self, why: str, status: str = "stopped") -> None:
        pass

    # ---- one key --------------------------------------------------------------------------------
    def _evolve_loaded(self, g: int, col: int, pos: int, img):
        it = self.items[pos]
        p = self.cur_panel
        vals = {r.stat: r.value for r in p.rows if r.stat != K.UNKNOWN}
        steps = []
        for stat, a, b in it.steps:
            now = vals.get(stat)
            if now is None:
                raise SafetyError("%s has no %s any more" % (p.name, S.short(stat)))
            if now >= b:
                continue
            steps.append((stat, now, b))
        for s in (it.unlocks or []):
            if s in vals and vals[s] < KP.MAX_VALUE and not any(st == s for st, _, _ in steps):
                steps.append((s, vals[s], KP.MAX_VALUE))
        unlocks = [s for s in (it.unlocks or []) if s not in vals][:p.unknown_rows]
        if not steps and not unlocks:
            self.skipped[pos] = "already at the planned values"
            self.log.step("info", "#%d %s: already at the planned values" % (pos, p.name))
            return img
        self.status("evolving %s (%s)" % (p.short_name if hasattr(p, "short_name") else p.name, it.steps_text()))
        was = self.ctrl.pausable
        self.ctrl.pausable = False                   # no pausing on the Evolution screen: a hand move stops
        try:
            self.evolve_open(pos, p, steps, unlocks)
        finally:
            self.ctrl.pausable = was
        self.log.step("info", "walking the key list from the top for the next queued key", img=self.ctrl.grab().img)
        self.tracking = False
        raise Rewalk()

    def _unlock_check(self, i: int):
        def check(img) -> Optional[str]:
            label, _ = self.ocr.line(img, (1380, L.KE_LABEL_Y[i] - 16, 1720, L.KE_LABEL_Y[i] + 16))
            if not K.contains_unknown(label):
                return "row %d does not read Unknown (%r)" % (i + 1, label)
            y = L.KE_ROW_Y[i]
            t, _ = self.ocr.line(img, (L.KE_UNLOCK_X[0], y - 20, L.KE_UNLOCK_X[1], y + 20))
            if not contains_phrase(t, "Unlock Array", 0.7):
                return "row %d button reads %r, not Unlock Array" % (i + 1, t)
            return None
        return check

    def unlock_stat(self, pos: int, panel: K.KeyPanel, ev: EvoScreen, want_stat: str) -> EvoScreen:
        """Unlock one Unknown row (row 2 or 3) to `want_stat` via Select Stat Array + Notice and update DB."""
        idx = next((i for i, r in enumerate(ev.rows) if r.unknown and i in (1, 2)), None)
        if idx is None:
            self._leave("no Unknown row in rows 2-3 to unlock %s" % S.short(want_stat))
        self.ctrl.click("ke_unlock", (L.KE_UNLOCK_CLICK_X, L.KE_ROW_Y[idx]),
                        why="Unlock Array row %d for %s" % (idx + 1, S.short(want_stat)),
                        verify=self._unlock_check(idx))
        f, _ = self.ctrl.wait_for([SC.KEY_ARRAY], OPEN_TIMEOUT, between=[SC.KEY_EVOLVE])
        opts, chain, cond = read_array_popup(f.img, self.ocr)
        target = next((o for o in opts if o.stat == want_stat), None)
        if target is None:
            raise SafetyError("Select Stat Array doesn't show %s (saw %s)" % (
                want_stat, ", ".join(o.stat for o in opts)))
        if target.owned:
            raise SafetyError("Select Stat Array shows %s as already Owned" % want_stat)
        for o in opts:
            if o.owned:
                continue
            if o.stat != want_stat and o.state == "on":
                self.ctrl.click("ke_array_box", (o.cb_x, o.cb_y),
                                why="uncheck %s" % S.short(o.stat), shot=False, pace=(0.1, 0.2))
                self.ctrl.sleep(0.25)
            elif o.stat == want_stat and o.state != "on":
                self.ctrl.click("ke_array_box", (o.cb_x, o.cb_y),
                                why="check %s" % S.short(o.stat), shot=False, pace=(0.1, 0.2))
                self.ctrl.sleep(0.25)
        f = self.ctrl.grab()
        opts2, chain, cond = read_array_popup(f.img, self.ocr)
        ticked = [o.stat for o in opts2 if not o.owned and o.state == "on"]
        if ticked != [want_stat]:
            self.log.step("note", "Select Stat Array checked: %s" % ticked, img=f.img)
            raise SafetyError("Select Stat Array has %s checked, expected only [%s]" % (ticked, want_stat))
        for what, (have, need), key in (("Universal Chain Keys", chain, "chain"),
                                        ("Transcription Conductor VI", cond, "conductor")):
            if have is not None and need is not None:
                if have < need:
                    raise NotEnough("not enough %s to unlock (%d of %d)" % (what, have, need))
                if have - need < self.reserve[key]:
                    raise NotEnough("%s would drop to %d, under reserve %d" % (what, have - need, self.reserve[key]))
        if self.supervise >= 1:
            self.ctrl.wait_go("Unlock Array on %s: %s (row %d)?" % (panel.name, want_stat, idx + 1))
        self.ctrl.click("ke_array_confirm", why="Confirm Unlock Array: %s" % want_stat)
        f, sid = self.ctrl.wait_for([SC.KEY_EVOLVE, SC.NOTICE], OPEN_TIMEOUT, between=[SC.KEY_ARRAY])
        if sid.name == SC.NOTICE:
            boxes = [b for b in self.ocr.boxes(f.img, (540, 380, 1380, 560)) if b.text.strip()]
            nt = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 15), b.x0)))
            if not (contains_phrase(nt, "select the following array", 0.65)
                    or contains_phrase(nt, "unlock", 0.7)
                    or contains_phrase(nt, "stat array", 0.7)):
                raise SafetyError("unexpected Notice during Unlock Array: %r" % nt)
            self.log.step("read", "Notice: %s" % nt.strip(), img=f.img)
            self.ctrl.click("notice_confirm", why="Confirm array selection: %s" % want_stat)
            f, _ = self.ctrl.wait_for([SC.KEY_EVOLVE], OPEN_TIMEOUT, between=[SC.NOTICE, SC.KEY_ARRAY])
        deadline = time.time() + 4.0
        while True:
            ev2 = read_evo(f.img, self.ocr)
            if idx < len(ev2.rows) and ev2.rows[idx].stat == want_stat and ev2.rows[idx].value == KP.UNLOCK_START:
                break
            if time.time() > deadline:
                self._leave("after Unlock Array row %d didn't show %s 0.5%%" % (idx + 1, want_stat))
            self.ctrl.sleep(0.25)
            f = self.ctrl.grab()
        old = self.expect[pos]
        new_stats = [list(s) for s in old["stats"]]
        if idx < len(new_stats):
            new_stats[idx] = [want_stat, KP.UNLOCK_START, "white", KP.UNLOCK_START, 1]
        if self.db is not None:
            self.db.update_key_stats(self.key_scan_id, pos, new_stats)
        self.expect[pos] = dict(old, stats=new_stats)
        self.log.step("result", "#%d %s unlocked row %d: %s 0.5%%" % (pos, old["name"], idx + 1, want_stat), img=f.img)
        return ev2

    def evolve_open(self, pos: int, panel: K.KeyPanel, steps: List[Tuple[str, int, int]],
                    unlocks: Sequence[str] = ()) -> None:
        if panel.kind not in (K.ATTRIBUTE, K.SKILL):
            raise SafetyError("%s is a %s key: only Attribute and Skill keys are evolved" % (panel.name, panel.kind))
        f = self.ctrl.grab()
        t, _ = self.ocr.line(f.img, L.KY_EVOLVE_RECT)
        if "evolution" not in t.lower():
            raise SafetyError("%s: no Proceed to Evolution button (read %r)" % (panel.name, t))
        why_bits = ["%s %.1f->%.1f%%" % (S.short(s), a / 10.0, b / 10.0) for s, a, b in steps] + [
            "Unlock %s" % S.short(s) for s in unlocks]
        self.ctrl.click("key_evolve", why="%s: %s" % (panel.name, ", ".join(why_bits)))
        f, _ = self.ctrl.wait_for([SC.KEY_EVOLVE], OPEN_TIMEOUT)
        ev = read_evo(f.img, self.ocr)
        self.log.step("read", "Evolution screen: %s (%s); %s; gold %s, chain %s, cond %s / %s" % (
            ev.name, ev.kind, "; ".join("%s %s count %s" % (r.stat or r.label, r.value, r.count) for r in ev.rows),
            ev.gold, ev.chain, ev.conductor, ev.conductor2), img=f.img)
        if ev.kind != panel.kind or similar(ev.name, panel.name) < 0.85:
            self._leave("it shows %r (%s), not %s" % (ev.name, ev.kind, panel.name))
        steps = list(steps)
        for want_stat in unlocks:
            ev = self.unlock_stat(pos, panel, ev, want_stat)
            steps.append((want_stat, KP.UNLOCK_START, KP.MAX_VALUE))
        total = 0
        stepped_gold = 0
        for stat, a, b in steps:
            i = ev.row_of(stat)
            if i is None or i > 2:
                self._leave("no %s row in rows 1-3" % S.short(stat))
            r = ev.rows[i]
            want_n = (b - a) // KP.STEP
            cur_c = r.count or 0
            if r.value != a or cur_c < 0 or cur_c > want_n:
                self._leave("%s reads %s (count %s), expected %.1f%% (count 0..%d)" % (
                    S.short(stat), r.value, r.count, a / 10.0, want_n))
            total += want_n
            stepped_gold += KP.UNLOCK_GOLD if (a == KP.UNLOCK_START and b == KP.MAX_VALUE) else (KP.GOLD_PER_STEP * want_n)
        for stat, a, b in steps:
            i = ev.row_of(stat)
            n = (b - a) // KP.STEP
            start_k = (ev.rows[i].count or 0) + 1
            y = L.KE_ROW_Y[i]
            for k in range(start_k, n + 1):
                self.ctrl.click("ke_plus", (L.KE_PLUS_X, y), why="%s step %d of %d" % (S.short(stat), k, n),
                                verify=self._plus_check(i), shot=False, pace=(0.12, 0.20), park=False)
                got = self._wait_count(i, k)
                if got != k:
                    self.ctrl.park()
                    self._leave("after %d press%s on %s the count reads %s" % (k, "" if k == 1 else "es",
                                                                              S.short(stat), got))
            self.ctrl.park()
        f = self.ctrl.grab()
        ev = read_evo(f.img, self.ocr)
        for stat, a, b in steps:
            r = ev.rows[ev.row_of(stat)]
            if r.value != a or r.count != (b - a) // KP.STEP or (r.preview is not None and r.preview != b - a):
                self._leave("%s preview reads %s +%s (count %s), expected %.1f%% +%.1f%%" % (
                    S.short(stat), r.value, r.preview, r.count, a / 10.0, (b - a) / 10.0))
        g_have, g_need = ev.gold
        if g_need not in (KP.GOLD_PER_STEP * total, stepped_gold):
            self._leave("the gold cost reads %s, expected %d or %d for %d steps" % (
                g_need, stepped_gold, KP.GOLD_PER_STEP * total, total))
        if g_have is not None and g_have < g_need + self.reserve["gold"]:
            self._leave("gold %s would drop below the reserve %d" % (g_have, self.reserve["gold"]), NotEnough)
        notes = []
        mat_checks = [
            ("Universal Chain Keys", ev.chain, "chain"),
            ("Transcription Conductor (tile 2)", ev.conductor, "conductor"),
        ]
        if ev.conductor2 != (None, None):
            mat_checks.append(("Transcription Conductor VI (tile 3)", ev.conductor2, "conductor"))
        for what, (have, need), key in mat_checks:
            if have is None or need is None:
                notes.append("%s unreadable" % what)
                continue
            if have < need:
                self._leave("not enough %s (%d of %d)" % (what, have, need), NotEnough)
            if have - need < self.reserve[key]:
                self._leave("%s would drop to %d, under the reserve %d" % (what, have - need, self.reserve[key]),
                            NotEnough)
        self.log.step("check", "plan on screen: %s; cost %s gold%s%s" % (
            ", ".join("%s %.1f->%.1f%%" % (S.short(s), a / 10.0, b / 10.0) for s, a, b in steps), g_need,
            "".join(", %s %d" % (w, hn[1]) for w, hn in (("chain", ev.chain), ("cond1", ev.conductor),
                                                         ("cond2", ev.conductor2))
                    if hn[1] is not None), (" (" + "; ".join(notes) + ")") if notes else ""), img=f.img)
        if self.supervise >= 1:
            self.ctrl.wait_go("Build: %s %s for %d gold?" % (panel.name, ", ".join(
                "%s %.1f->%.1f%%" % (S.short(s), a / 10.0, b / 10.0) for s, a, b in steps), g_need))
        self.ctrl.click("ke_build", why="%d step%s, %d gold" % (total, "" if total == 1 else "s", g_need),
                        verify=self._build_check(steps))
        f = self._wait_built(steps)
        self.gold_spent += g_need
        self.steps_done += total
        new_stats = []
        old = self.expect[pos]
        planned = {s: b for s, a, b in steps}
        for s in old["stats"]:
            s = list(s)
            if s[0] in planned:
                base = s[3] if s[3] is not None else s[1]
                s = [s[0], planned[s[0]], "orange", base, s[4]]
            new_stats.append(s)
        if self.db is not None:
            self.db.update_key_stats(self.key_scan_id, pos, new_stats)
            self.db.add_key_evolution(self.key_scan_id, pos, old["name"], old["stats"], new_stats, g_need,
                                      "; ".join(notes))
        self.expect[pos] = dict(old, stats=new_stats)
        self.finished[pos] = Done(pos, old["name"], steps, g_need, "; ".join(notes))
        self.log.step("result", "#%d %s evolved: %s (%d gold)" % (pos, old["name"], ", ".join(
            "%s %.1f->%.1f%%" % (S.short(s), a / 10.0, b / 10.0) for s, a, b in steps), g_need), img=f.img)
        self.ctrl.click("ke_back", why="back to the key list")
        f, _ = self.ctrl.wait_for([SC.KEY_ROOM], OPEN_TIMEOUT, between=[SC.KEY_EVOLVE])
        self._check_panel_after(pos, f.img)

    def _check_panel_after(self, pos: int, img) -> None:
        """The key list shows the key with its new values (if its panel is shown)."""
        deadline = time.time() + 3.0
        exp = self.expect[pos]
        while True:
            p = K.read_key_panel(img, self.ocr)
            if not p.problems and similar(p.name, exp["name"]) >= 0.9:
                vals = {r.stat: r.value for r in p.rows if r.stat != K.UNKNOWN}
                if _same_values(exp["stats"], vals):
                    self.log.step("check", "#%d on the list: %s" % (pos, p.summary()))
                    return
            if time.time() > deadline:
                self.log.step("note", "#%d: the panel after Back reads %s (expected %s); the next scan will "
                              "show it" % (pos, p.summary(), exp["stats"]), img=img)
                return
            self.ctrl.sleep(0.25)
            img = self.ctrl.grab().img

    def _plus_check(self, i: int):
        def check(img) -> Optional[str]:
            label, _ = self.ocr.line(img, (1380, L.KE_LABEL_Y[i] - 16, 1720, L.KE_LABEL_Y[i] + 16))
            if K.contains_unknown(label) or S.canonical_stat(label) is None:
                return "row %d isn't a stat row (%r)" % (i + 1, label)
            y = L.KE_ROW_Y[i]
            t, _ = self.ocr.line(img, (L.KE_VALUE_X[0], y - 19, L.KE_UNLOCK_X[1], y + 19))
            if re.search(r"Unlock|Select|Array", t, re.IGNORECASE):
                return "row %d shows %r" % (i + 1, t)
            return None
        return check

    def _build_check(self, steps):
        def check(img) -> Optional[str]:
            ev = read_evo(img, self.ocr)
            for stat, a, b in steps:
                i = ev.row_of(stat)
                if i is None or ev.rows[i].count != (b - a) // KP.STEP:
                    return "%s count isn't %d" % (S.short(stat), (b - a) // KP.STEP)
            return None
        return check

    def _wait_count(self, i: int, k: int) -> Optional[int]:
        deadline = time.time() + PLUS_TIMEOUT
        got = None
        while time.time() < deadline:
            self.ctrl.sleep(0.15)
            f = self.ctrl.grab()
            got = read_count(f.img, self.ocr, i)
            if got == k:
                return got
        return got

    def _wait_built(self, steps):
        deadline = time.time() + BUILD_TIMEOUT
        seen = []
        last = None
        while True:
            self.ctrl.sleep(0.4)
            f = self.ctrl.grab()
            sid = self.ctrl.identify(f, [SC.KEY_EVOLVE])
            if not seen or seen[-1] != sid.name:
                seen.append(sid.name)
            if sid.name == SC.KEY_EVOLVE:
                ev = read_evo(f.img, self.ocr)
                ok = True
                for stat, a, b in steps:
                    i = ev.row_of(stat)
                    if i is None or ev.rows[i].value != b or (ev.rows[i].count or 0) != 0:
                        ok = False
                if ok:
                    return f
                last = ev
            if time.time() > deadline:
                self.log.step("note", "after Build: screens %s; last read %s" % (
                    " > ".join(seen), "; ".join("%s %s +%s count %s" % (r.stat, r.value, r.preview, r.count)
                                               for r in (last.rows if last else []))), img=f.img)
                raise SafetyError("after Build the Evolution screen didn't show the new values within %.0f s "
                                  "(screens: %s). Nothing more was pressed: look at the game, and send me the "
                                  "run's screenshots" % (BUILD_TIMEOUT, " > ".join(seen)))

    def _leave(self, why: str, exc=SafetyError) -> None:
        """Something doesn't match on the Evolution screen: press back (nothing is built), then stop."""
        self.log.step("note", "Evolution screen: %s; going back without building" % why, img=self.ctrl.grab().img)
        try:
            self.ctrl.click("ke_back", why="back without building")
            self.ctrl.wait_for([SC.KEY_ROOM], OPEN_TIMEOUT, between=[SC.KEY_EVOLVE])
        except SafetyError as e:
            self.log.step("note", "couldn't get back to the list: %s" % e)
        raise exc(why)

    # ---- the run ----------------------------------------------------------------------------------
    def run_evolve(self) -> str:
        f, _ = self.ctrl.wait_for([SC.KEY_ROOM], 6)
        self.sort = K.read_sort(f.img, self.ocr)
        if "rarity" not in self.sort.lower():
            raise SafetyError("the key list is sorted by %r; the key scan was made sorted by Rarity" % self.sort)
        self.ctrl.pausable = True
        try:
            while True:
                try:
                    if not self.tracking:
                        self.status("going to the top of the list")
                        self.to_top()
                        self.cur_img = self.settled(first_wait=0.35).img
                        self.tracking = True
                    self.walk()
                    break
                except AllDone:
                    break
                except Rewalk:
                    self._reset_tracking()
                    self.last_click = None
                except Paused as e:
                    self.pauses += 1
                    self.status("PAUSED. Press %s or Go to carry on, %s to stop." % (self.ctrl.go_key,
                                                                                    self.ctrl.stop_key))
                    self.log.step("info", "paused: %s" % e)
                    self.ctrl.wait_unpause()
                    self._reset_tracking()
                    self.last_click = None
        finally:
            self.ctrl.pausable = False
        return self.summary()

    def summary(self) -> str:
        n = len(self.finished)
        bits = ["evolved %d key%s (%d step%s, %s gold)" % (n, "" if n == 1 else "s", self.steps_done,
                                                           "" if self.steps_done == 1 else "s",
                                                           "{:,}".format(self.gold_spent))]
        if self.skipped:
            bits.append("%d already done" % len(self.skipped))
        left = [p for p in self.items if p not in self.finished and p not in self.skipped]
        if left:
            bits.append("%d not reached" % len(left))
        return "; ".join(bits)