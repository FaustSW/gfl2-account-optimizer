"""Read-only scan of the Storeroom's key list (Universal Key: Attribute, Universal Key: Skill, Affinity Key).

Like the attachment scan (scan.py): click each tile in turn, read the details panel (keys.py), turn the
mouse wheel and measure how far the list moved, so every key is read once and none is skipped. It never
clicks the lock, Topologize, Proceed to Evolution, the tabs or the sort (control.DENY for KEY_ROOM).

What is different from the attachment list:
- The list has three sections, each a header ("Universal Key: Skill ... Own 29") followed by its tiles; the
  headers scroll with the tiles. A section's last row can be short, and the next header follows it, which
  adds KY_SECTION_GAP px to the row pitch. So rows are placed with a section model: row g (counted over
  the whole list) of section s has its top at KY_TOP0 + KY_PITCH_Y * g + KY_SECTION_GAP * s (content y).
  A section's row count comes from its header's Own N, read when the header comes on screen (before any of
  its rows can be read), and each section's last row must hold exactly the tiles Own N says.
- No filter: every key is read, locked or not (only attribute keys have a lock).
- ~171 keys, so a pause that leaves the list somewhere else simply goes back to the top and re-reads, each
  key already saved must read the same again; there is no "continue a stopped scan".
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import keys as K
from . import layout as L
from . import screens as SC
from . import storeroom as ST
from .control import Paused, SafetyError
from .textparse import similar

COLS = 9
STEP_PX = 380
MAX_SHIFT = 580
UP_NOTCHES = 10
MAX_UP_EVENTS = 300
PANEL_TIMEOUT = 4.0
SETTLE_TIMEOUT = 6.0
CELL_PACE = (0.03, 0.08)
ROW_TOL = 4
TOP0 = L.ST_TOP0                    # first row's top with the list at its top (165, as for attachments)
P = L.KY_PITCH_Y
GAP = L.KY_SECTION_GAP
HDR_MIN_Y = 100                     # a header is read only when its title is fully inside the list

KEY_GRID = ST.Grid(view=L.KY_VIEW, full_top=L.KY_FULL_TOP, full_bottom=L.KY_FULL_BOTTOM,
                   click_max_y=L.KY_CLICK_MAX_Y)


class KeysChanged(SafetyError):
    """After a pause the list no longer matches the keys read before it."""


@dataclass
class Section:
    kind: str
    own: int
    row0: int                       # its first row, counted over the whole list
    start: int                      # keys before it in the list

    @property
    def rows(self) -> int:
        return (self.own + COLS - 1) // COLS

    def cols_in(self, g: int) -> int:
        """Tiles in its row g (9, or fewer in its last row)."""
        r = g - self.row0
        return COLS if r < self.rows - 1 else self.own - COLS * (self.rows - 1)


@dataclass
class KeyScanResult:
    keys: int
    complete: bool
    counts: Dict[str, int]
    text: str


def same_key(rec: dict, old: dict) -> Optional[str]:
    """None if a fresh read `rec` is the key `old` (both keys.record dicts)."""
    if rec["kind"] != old["kind"] or similar(rec["name"], old["name"]) < 0.9:
        return "it reads %r, before it was %r" % (rec["name"], old["name"])
    a = [(s[0], s[1]) for s in rec["stats"]]
    b = [(s[0], s[1]) for s in old["stats"]]
    if a != b:
        return "%s: %s, before %s" % (rec["name"], a, b)
    if (rec["equipped_by"] or "") != (old["equipped_by"] or ""):
        return "%s: equipped by %s, before %s" % (rec["name"], rec["equipped_by"], old["equipped_by"])
    return None


class KeyScan:
    step_px = STEP_PX
    max_notches = 12

    def __init__(self, run, only_kind: Optional[str] = None, base_scan: Optional[dict] = None,
                 base_keys: Optional[List[dict]] = None):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.db = run.db
        self.only_kind = only_kind                # None = all sections, else K.ATTRIBUTE / K.SKILL / K.AFFINITY
        self.base_scan = base_scan
        self.base_keys = list(base_keys) if base_keys else []
        self.scan_id: Optional[int] = None
        self.records: Dict[int, dict] = {}        # list position (1 = first) -> key read there
        self.known: Dict[int, dict] = {}          # after a dirty pause: keys that must read the same again
        self.px_per_notch: Optional[float] = None
        self.notches = 1
        self.pauses = 0
        self.sort = ""
        self.counts: Dict[str, int] = {}
        self.odd: List[str] = []
        self._reset_tracking()

    def _reset_tracking(self) -> None:
        self.sections: List[Section] = []
        self.no_more = False                      # the place for a next header was seen empty
        self.done_rows: Dict[int, int] = {}       # global row -> tiles taken
        self.full_rows = set()
        self.offset = 0.0                         # content y = screen y + offset
        self.tracking = False
        self.cur_img: Optional[np.ndarray] = None

    @property
    def m(self) -> int:
        return len(self.records)

    @property
    def total_rows(self) -> int:
        return sum(s.rows for s in self.sections)

    def status(self, note: str) -> None:
        try:
            self.run.on_status({"piece": "Key scan", "note": note, "rolls_session": 0, "gold_session": 0})
        except Exception:
            pass

    # ---- the section model ------------------------------------------------------------------------
    def section_of(self, g: int) -> Section:
        for s in self.sections:
            if s.row0 <= g < s.row0 + s.rows:
                return s
        raise SafetyError("row %d is past the sections read so far" % (g + 1))

    def row_cy(self, g: int) -> float:
        si = self.sections.index(self.section_of(g))
        return TOP0 + P * g + GAP * si

    def next_section_top(self) -> float:
        """Content y where the next (not yet read) section's first row would start."""
        return TOP0 + P * self.total_rows + GAP * len(self.sections)

    def map_row(self, top: int) -> Optional[Tuple[int, float]]:
        """(global row, px off) of a row top on screen, or None if it lies past every known section."""
        c = top + self.offset
        best = None
        for g in range(self.total_rows):
            d = c - self.row_cy(g)
            if best is None or abs(d) < abs(best[1]):
                best = (g, d)
        if best is None or (abs(best[1]) > P / 2 and c > self.row_cy(self.total_rows - 1)):
            return None
        return best

    def pos_of(self, g: int, col: int) -> Tuple[Section, int]:
        s = self.section_of(g)
        return s, s.start + (g - s.row0) * COLS + col + 1

    # ---- screenshots ------------------------------------------------------------------------------
    def settled(self, timeout: float = SETTLE_TIMEOUT, first_wait: float = 0.35):
        self.ctrl.sleep(first_wait)
        deadline = time.time() + timeout
        prev = self.ctrl.grab()
        same = 0
        while True:
            self.ctrl.sleep(0.15)
            cur = self.ctrl.grab()
            same = same + 1 if ST.same_view(prev.img, cur.img, KEY_GRID) < 0.5 else 0
            if same >= 2:
                return cur
            if time.time() > deadline:
                raise SafetyError("the list kept moving for %.0f s after a scroll" % timeout)
            prev = cur

    def to_top(self):
        f = self.settled(first_wait=0.0)
        for i in range(MAX_UP_EVENTS):
            self.ctrl.scroll("key_scroll", UP_NOTCHES, why="back to the top of the list" if i == 0 else "",
                             shot=False, pace=(0.02, 0.05))
            g = self.settled()
            if ST.same_view(f.img, g.img, KEY_GRID) < 0.5:
                tops = ST.row_tops(g.img, KEY_GRID)
                if not tops or abs(tops[0] - TOP0) > 2:
                    raise SafetyError("the list stopped moving but its first row isn't where the top row goes "
                                      "(rows at %s)" % tops[:3])
                return g
            f = g
        raise SafetyError("the list was still moving after %d wheel turns up" % (MAX_UP_EVENTS * UP_NOTCHES))

    # ---- headers ----------------------------------------------------------------------------------
    def look_for_header(self, img) -> None:
        """Read the next section's header if it is on screen."""
        if self.no_more:
            return
        top = int(round(self.next_section_top() - self.offset))      # screen y of its first row
        title, own = K.header_rects(top)
        if title[1] < HDR_MIN_Y or own[3] > L.KY_FULL_BOTTOM:
            return
        if K.header_blank(img, self.ocr, top):
            self.no_more = True
            self.log.step("info", "nothing after the %s section: that is the end of the list" % (
                self.sections[-1].kind if self.sections else "first"))
            return
        kind, n, raw = K.read_header(img, self.ocr, top)
        if kind is None or n is None:
            self.log.step("note", "expected a section header at y %d, read %r" % (top, raw), img=img)
            raise SafetyError("expected a section header (\"Universal Key: ... Own N\") at y %d but read %r; the "
                              "key list isn't laid out as the app expects" % (top, raw))
        if any(s.kind == kind for s in self.sections):
            raise SafetyError("the %s section shows up twice" % kind)
        if n <= 0:
            raise SafetyError("the %s section is empty (Own %d): the app hasn't seen how the list looks then" % (
                kind, n))
        s = Section(kind, n, self.total_rows, sum(x.own for x in self.sections))
        self.sections.append(s)
        self.counts[kind] = n
        if [x.kind for x in self.sections] != list(K.KINDS[:len(self.sections)]):
            self.odd.append("sections in the order %s" % ", ".join(x.kind for x in self.sections))
        self.log.step("info", "section %s: Own %d (%d rows, keys %d-%d)" % (kind, n, s.rows, s.start + 1,
                                                                        s.start + n))

    # ---- one tile ---------------------------------------------------------------------------------
    def _tile_check(self, col: int, top: int):
        def check(img) -> Optional[str]:
            tops = ST.row_tops(img, KEY_GRID)
            if not any(abs(t - top) <= 1 for t in tops):
                return "the row at y %d moved (rows now at %s)" % (top, tops[:7])
            if not ST.tile_present(img, col, top, KEY_GRID):
                return "no key at row y %d, column %d" % (top, col + 1)
            return None
        return check

    def _nudge_reselect(self, sec: Section, g: int, col: int, top: int, pos: int) -> None:
        """The game UI occasionally forgets to draw '5.0%' on a maxed stat bar until another tile is
        clicked and this tile is re-selected."""
        n_cols = sec.cols_in(g)
        other_col = (col + 1) if col + 1 < n_cols else (col - 1 if col > 0 else None)
        if other_col is None:
            return
        ox, oy = ST.click_point(other_col, top)
        x, y = ST.click_point(col, top)
        self.log.step("info", "key %d: UI hid a stat value; re-selecting via adjacent tile to refresh" % pos)
        self.ctrl.click("key_cell", (ox, oy), why="refresh UI: touch adjacent key",
                        verify=self._tile_check(other_col, top), shot=False, pace=(0.08, 0.14), park=False)
        self.ctrl.sleep(0.18)
        self.ctrl.click("key_cell", (x, y), why="re-select key %d after UI refresh" % pos,
                        verify=self._tile_check(col, top), shot=False, pace=CELL_PACE, park=False)

    def read_tile(self, g: int, col: int, top: int) -> np.ndarray:
        sec, pos = self.pos_of(g, col)
        x, y = ST.click_point(col, top)
        self.ctrl.click("key_cell", (x, y), why="key %d (%s, row %d, column %d)" % (
            pos, K.SHORT[sec.kind], g - sec.row0 + 1, col + 1),
            verify=self._tile_check(col, top), shot=False, pace=CELL_PACE, park=False)
        deadline = time.time() + PANEL_TIMEOUT
        prev, last = None, "the tile never showed as selected"
        nudged = False
        while True:
            f = self.ctrl.grab()
            if not ST.is_selected(f.img, col, top, KEY_GRID):
                last = "the tile never showed as selected"
            elif prev is not None and ST.panel_diff(prev.img, f.img) < 0.6:
                ok, _ = SC.is_screen(f.img, self.ocr, SC.KEY_ROOM)
                p = K.read_key_panel(f.img, self.ocr)
                if ok and not p.problems and p.kind != sec.kind:
                    last = "the panel shows a %s key, but the tile is in the %s section" % (p.kind, sec.kind)
                elif ok and not p.problems:
                    self._take(p, sec, pos, g, col, f.img)
                    self.done_rows[g] = col + 1
                    self.cur_img = f.img
                    return f.img
                else:
                    last = "; ".join(p.problems) if p.problems else "not on the Storeroom key list"
                    if ok and not nudged and any("OCR ''" in pr for pr in p.problems):
                        nudged = True
                        self._nudge_reselect(sec, g, col, top, pos)
                        prev = None
                        deadline = time.time() + PANEL_TIMEOUT
                        continue
            if time.time() > deadline:
                self.log.step("note", "key %d: %s" % (pos, last), img=f.img)
                raise SafetyError("key %d (row %d, column %d): the panel didn't give a clean reading in %.0f s (%s)" % (
                    pos, g + 1, col + 1, PANEL_TIMEOUT, last))
            prev = f
            self.ctrl.sleep(0.08)

    def _take(self, p: K.KeyPanel, sec: Section, pos: int, g: int, col: int, img) -> None:
        rec = K.record(p)
        old = self.known.get(pos)
        if old is not None:
            why = same_key(rec, old)
            if why:
                self.log.step("note", "key %d doesn't match: %s" % (pos, why), img=img)
                raise KeysChanged("key %d isn't the key read there before the pause (%s)" % (pos, why))
        if pos <= self.m:
            self.log.step("check", "#%d: matches what was read there before (%s)" % (pos, p.name))
            return
        if self.only_kind is None and pos != self.m + 1:
            raise SafetyError("key %d would be saved out of order (%d saved so far)" % (pos, self.m))
        self.records[pos] = rec
        if self.db is not None and self.scan_id is not None:
            self.db.add_key(self.scan_id, pos, sec.kind, g - sec.row0 + 1, col + 1, rec)
        self.log.step("read", "#%d %s r%d c%d: %s%s" % (
            pos, K.SHORT[sec.kind], g - sec.row0 + 1, col + 1, p.summary(),
            (" (%s)" % "; ".join(p.notes)) if p.notes else ""))
        self.status("%d keys saved" % pos)

    # ---- rows -------------------------------------------------------------------------------------
    def next_row(self) -> int:
        if not self.done_rows:
            return 0
        r = max(self.done_rows)
        return r + 1 if r in self.full_rows else r

    def read_row(self, g: int, top: int, img) -> np.ndarray:
        sec = self.section_of(g)
        n = sec.cols_in(g)
        for c in range(COLS):
            here = ST.tile_present(img, c, top, KEY_GRID)
            if c < n and not here:
                raise SafetyError("the %s section's row %d shows %d keys, but Own %d puts %d there" % (
                    sec.kind, g - sec.row0 + 1, c, sec.own, n))
            if c >= n and here:
                raise SafetyError("the %s section's row %d has a key in column %d, past the %d its Own %d allows" % (
                    sec.kind, g - sec.row0 + 1, c + 1, n, sec.own))
        if self.only_kind is not None and sec.kind != self.only_kind:
            self.done_rows[g] = n
            self.full_rows.add(g)
            return img
        for col in range(self.done_rows.get(g, 0), n):
            img = self.read_tile(g, col, top)
        self.full_rows.add(g)
        self.ctrl.park()
        return img

    def visible_rows(self, img) -> List[Tuple[int, int]]:
        out = []
        for t in ST.row_tops(img, KEY_GRID):
            m = self.map_row(t)
            if m is None:
                if self.no_more:
                    raise SafetyError("keys at y %d after the end of the last section" % t)
                continue                          # a row of the next section; its header comes first
            g, off = m
            if abs(off) > ROW_TOL:
                raise SafetyError("the rows don't line up with the measured scrolling (row at y %d is %.0f px off)" % (
                    t, off))
            out.append((g, t))
        return out

    def scroll_down(self, img):
        self.ctrl.park()
        before = self.ctrl.grab().img
        self.ctrl.scroll("key_scroll", -self.notches, why="next rows", shot=False, pace=(0.02, 0.05))
        self.tracking = False
        f = self.settled()
        s, note = ST.measure_shift(before, f.img, MAX_SHIFT, KEY_GRID)
        if s is None:
            self.log.step("note", "couldn't measure the scroll: " + note, img=f.img)
            raise SafetyError("couldn't tell how far the list moved (%s)" % note)
        if s > 0:
            if self.px_per_notch is None:
                self.px_per_notch = s / float(self.notches)
                self.notches = max(1, min(self.max_notches, int(self.step_px // self.px_per_notch)))
                self.log.step("info", "one wheel turn moves the list %d px; the scan turns it %d at a time" % (
                    int(round(self.px_per_notch)), self.notches))
                if self.px_per_notch > MAX_SHIFT:
                    raise SafetyError("one wheel turn moves the list %d px, too far to follow" % s)
            else:
                want = self.px_per_notch * self.notches
                if s > want + max(40.0, 0.3 * want):
                    raise SafetyError("the list moved %d px for %d wheel turns (expected about %d)" % (
                        s, self.notches, want))
        self.offset += s
        for t in ST.row_tops(f.img, KEY_GRID):         # snap to a row the screenshot shows
            m = self.map_row(t)
            if m is None:
                continue
            g, off = m
            if abs(off) > ROW_TOL:
                raise SafetyError("after moving %d px the rows are %.0f px off where they should be" % (s, off))
            self.offset = self.row_cy(g) - t
            break
        self.check_selection(f.img, s, note)
        self.cur_img = f.img
        self.tracking = True
        return s, f.img

    def check_selection(self, img, s: int, note: str) -> None:
        clicked_rows = [rg for rg in self.done_rows
                        if self.only_kind is None or self.section_of(rg).kind == self.only_kind]
        if not clicked_rows:
            return
        g = max(clicked_rows)
        c = self.done_rows[g] - 1
        want = int(round(self.row_cy(g) - self.offset))
        if want + L.ST_TILE < L.KY_FULL_TOP + 30:
            return                                   # scrolled out of sight
        tops = ST.row_tops(img, KEY_GRID)
        sel = [(cc, t) for t in tops for cc in range(COLS) if ST.is_selected(img, cc, t, KEY_GRID)]
        if not (len(sel) == 1 and sel[0][0] == c and abs(sel[0][1] - want) <= ROW_TOL):
            self.log.step("note", "after the scroll the selected key is at %s, expected column %d at y %d (%s)" % (
                sel, c + 1, want, note), img=img)
            raise SafetyError("lost track of the list: after the scroll the last key read isn't where the measured "
                              "move puts it")

    # ---- pausing ----------------------------------------------------------------------------------
    def on_pause(self, e: Exception, dirty: bool) -> None:
        before = self.cur_img if (self.tracking and not dirty) else None
        self.pauses += 1
        self.log.step("info", "paused with %d keys saved: %s" % (self.m, e))
        self.status("PAUSED with %d keys saved. Press %s or Go to carry on, %s to stop." % (
            self.m, self.ctrl.go_key, self.ctrl.stop_key))
        self.ctrl.wait_unpause()
        f = self.settled(first_wait=0.2)
        if (before is not None and ST.same_view(before, f.img, KEY_GRID) < 0.5
                and ST.panel_diff(before, f.img) < 0.6):
            self.log.step("info", "the game shows the list as the scan left it: carrying on", img=f.img)
            self.cur_img = f.img
            return
        self.log.step("info", "the list isn't as the scan left it: going back to the top. The %d keys already "
                      "saved are read again on the way down (each must match)" % self.m, img=f.img)
        self.known = dict(self.records)
        self._reset_tracking()

    # ---- the whole scan ---------------------------------------------------------------------------
    def run_scan(self) -> KeyScanResult:
        f, _ = self.ctrl.wait_for([SC.KEY_ROOM], 6)
        self.sort = K.read_sort(f.img, self.ocr)
        self.log.step("info", "Storeroom key list, sorted by %r" % self.sort, img=f.img)
        if self.db is not None:
            self.scan_id = self.db.start_key_scan(self.sort)
        self.ctrl.pausable = True
        try:
            pending: Optional[Tuple[Exception, bool]] = None
            while True:
                try:
                    if pending is not None:
                        e, dirty = pending
                        self.on_pause(e, dirty)
                        pending = None
                    if not self.tracking:
                        self.status("going to the top of the list")
                        self.cur_img = self.to_top().img
                        self.tracking = True
                        self.status("reading keys")
                    return self.walk()
                except Paused as e:
                    pending = (e, pending[1] if pending is not None else False)
                except SafetyError as e:
                    why = self.ctrl.hand_moved() if self.ctrl.pausable else None
                    if not why or isinstance(e, KeysChanged):
                        raise
                    self.log.step("note", "%s, with the mouse taken by hand: pausing" % e)
                    self.ctrl.request_pause(why)
                    pending = (Paused(why), True)
        finally:
            self.ctrl.pausable = False

    def walk(self) -> KeyScanResult:
        img = self.cur_img
        if not self.sections:
            kind, n, raw = K.read_header(img, self.ocr, TOP0)
            if kind is None or n is None:
                raise SafetyError("this isn't the top of the key list (the first header reads %r). Open "
                                  "Storeroom > the key tab, then start the key scan" % raw)
        while True:
            self.look_for_header(img)
            if self.only_kind is not None:
                target_sec = next((s for s in self.sections if s.kind == self.only_kind), None)
                if target_sec is not None and all(g in self.full_rows for g in range(
                        target_sec.row0, target_sec.row0 + target_sec.rows)):
                    return self.result(True)
            for g, t in self.visible_rows(img):
                if g in self.full_rows or not ST.clickable(t, KEY_GRID):
                    continue
                expect = self.next_row()
                if g != expect:
                    raise SafetyError("row %d is on screen but row %d hasn't been read (the list moved too far)" % (
                        g + 1, expect + 1))
                img = self.read_row(g, t, img)
            s, img = self.scroll_down(img)
            if s == 0:
                break
        for g, t in self.visible_rows(img):
            if g not in self.full_rows:
                raise SafetyError("the list ends with row %d not fully on screen; it can't be read" % (g + 1))
        if self.total_rows and self.full_rows != set(range(self.total_rows)):
            missing = sorted(set(range(self.total_rows)) - self.full_rows)
            raise SafetyError("rows %s were never read" % [g + 1 for g in missing[:6]])
        left = [p for p in self.known if p > self.m]
        if left:
            raise KeysChanged("the list ended at key %d, but there were keys up to %d before the pause" % (
                self.m, max(left)))
        return self.result(True)

    def _merge_base_sections(self) -> None:
        """When only one section was re-scanned, carry over the other sections from `self.base_keys`."""
        if self.only_kind is None or not self.base_keys or self.db is None or self.scan_id is None:
            return
        by_kind: Dict[str, List[dict]] = {k: [] for k in K.KINDS}
        for r in sorted(self.base_keys, key=lambda x: int(x["pos"])):
            if r["kind"] != self.only_kind:
                by_kind.setdefault(r["kind"], []).append(r)
        for pos, rec in sorted(self.records.items()):
            by_kind.setdefault(rec["kind"], []).append(rec)
        merged: Dict[int, dict] = {}
        cursor = 1
        for k in K.KINDS:
            if k == self.only_kind:
                sec_recs = [self.records[p] for p in sorted(self.records) if self.records[p]["kind"] == k]
                for idx, rec in enumerate(sec_recs):
                    merged[cursor + idx] = rec
                cursor += len(sec_recs)
            else:
                old_list = by_kind.get(k, [])
                if k not in self.counts and old_list:
                    self.counts[k] = len(old_list)
                for idx, old in enumerate(old_list):
                    pos_now = cursor + idx
                    row_i = idx // COLS + 1
                    col_i = idx % COLS + 1
                    rec = {kk: old[kk] for kk in ("name", "kind", "stats", "doll", "skill_text",
                                                   "topologized", "equipped_by", "locked", "notes")}
                    merged[pos_now] = rec
                    self.db.add_key(self.scan_id, pos_now, k, row_i, col_i, rec)
                cursor += len(old_list)
        self.records = merged

    def result(self, whole: bool, why: str = "") -> KeyScanResult:
        if whole and self.only_kind is not None:
            self._merge_base_sections()
        own = sum(self.counts.values())
        complete = whole and own == self.m and bool(self.sections)
        by_kind: Dict[str, int] = {}
        eq = 0
        for r in self.records.values():
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            eq += 1 if r["equipped_by"] else 0
        bits = ["read %d keys (%s; %d equipped)" % (self.m, ", ".join(
            "%d %s" % (by_kind.get(k, 0), K.SHORT[k]) for k in K.KINDS if k in by_kind) or "none", eq)]
        if whole and own != self.m:
            bits.append("BUT the headers add up to %d: kept as partial" % own)
        missing = [K.SHORT[k] for k in K.KINDS if k not in self.counts]
        if whole and missing:
            bits.append("no %s section seen" % " or ".join(missing))
        if self.odd:
            bits.append("; ".join(sorted(set(self.odd))))
        if why:
            bits.append(why)
        if self.pauses:
            bits.append("paused %d time%s" % (self.pauses, "" if self.pauses == 1 else "s"))
        text = "; ".join(bits)
        if self.db is not None and self.scan_id is not None:
            self.db.finish_key_scan(self.scan_id, "complete" if complete else "partial", text, self.counts)
        return KeyScanResult(self.m, complete, dict(self.counts), text)

    def abandon(self, why: str, status: str = "stopped") -> None:
        if self.db is not None and self.scan_id is not None:
            self.db.finish_key_scan(self.scan_id, status, "%d keys read; %s" % (self.m, why), self.counts)