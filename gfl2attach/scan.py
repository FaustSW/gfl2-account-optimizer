"""Read-only scan of the Storeroom's attachment list (expected set-up: the "Locked" filter, sorted by
Acquisition Order, newest first, which is the game's default order).

Modes:
1. Full scan: clicks each tile in turn (without re-parking between tiles on the same row) and reads the
   panel; between screens it turns the mouse wheel and measures how far the list moved, so every row is
   read once and none is skipped.
2. New-only scan (`new_only=True`): reads from the top (newest first) and stops the moment
   4 consecutive pieces match the latest saved scan in SQLite (allowing calibrated / Extreme-calibrated
   updates on those anchor pieces), then merges the new pieces + 4 freshly read anchor pieces + all
   older pieces carried over into a single atomic scan in SQLite.
3. Continue (`resume=True`): continues an interrupted partial scan from where it stopped.

Safety: never clicks the lock, Details, Calibrate, Lock Plan, the tabs, the filter or the sort buttons
(control.DENY), and stops on anything it can't account for. Pausable with F10 / mouse move / Pause button.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

from . import layout as L
from . import screens as SC
from . import storeroom as ST
from .control import Paused, SafetyError
from .db import panel_record
from .textparse import similar

COLS = 9
STEP_PX = 380              # aim for ~3 rows per scroll; measure_shift needs the views to overlap
MAX_SHIFT = 580
UP_NOTCHES = 10            # wheel notches per step when going back to the top
MAX_UP_EVENTS = 300
PANEL_TIMEOUT = 4.0
SETTLE_TIMEOUT = 6.0
CELL_PACE = (0.02, 0.05)
ROW_TOL = 4                # px: a row top may sit this far from where the measured moves put it
NEW_ONLY_MATCHES = 4       # stop a new-only scan once this many pieces in a row match the previous scan

NAME_MATCH = 0.9           # name/slot similarity for "the same piece" (OCR of one panel is stable; this
                           # still tells "[SG] Specialized Muzzle Brake" from "[HG] ..." by the weapon tag)
CARRIED = "carried over from scan #"
EXTREME_NOTE = "Extreme calibrated"     # a note added when a piece's base levels went up


class ListChanged(SafetyError):
    """The list no longer matches the pieces read before (the earlier part of a continued scan, or the part
    read before a pause): pieces were locked, unlocked or reordered. The scan can't be continued."""


@dataclass
class ScanResult:
    pieces: int
    own: Optional[int]
    complete: bool
    text: str


def pos_of(row: int, col: int) -> int:
    """List position (1 = first) of the tile in `row`, `col` (both from 0)."""
    return row * COLS + col + 1


def same_piece(p: ST.StorePanel, rec: dict, extreme_ok: bool = False) -> Optional[str]:
    """None if the panel shows the piece `rec` (a saved record) describes: same name, slot, set, stats and
    base levels. Otherwise what differs. Shown values may differ: the piece may have been calibrated since.
    `extreme_ok`: a base level may also be HIGHER than recorded on a calibrated piece (Extreme Calibration
    raises base levels; nothing lowers them)."""
    if (p.weapon or "") != (rec.get("weapon") or "") or similar(p.name, rec["name"]) < NAME_MATCH:
        return "it reads %r, before it was %r" % (p.name, rec["name"])
    if similar(p.slot, rec["slot"]) < NAME_MATCH:
        return "slot %r, before %r" % (p.slot, rec["slot"])
    if (p.set_name or "") != (rec["set_name"] or ""):
        return "%s: set %r, before %r" % (p.name, p.set_name, rec["set_name"])
    names = [x[0] for x in rec["stats"]]
    if list(p.stat_names) != names:
        return "%s: stats %s, before %s" % (p.name, "/".join(p.stat_names), "/".join(names))
    unsure = set(p.unsure) | set(rec.get("unsure") or [])
    for r, x in zip(p.rows, rec["stats"]):
        if r.stat not in unsure and r.base != x[2]:
            if extreme_ok and p.calibrated and r.base is not None and x[2] is not None and r.base > x[2]:
                continue
            return "%s: %s base %s, before %s" % (p.name, r.stat, r.base, x[2])
    return None


def raised_bases(p: ST.StorePanel, rec: dict) -> List[str]:
    """Stats whose base level the panel shows higher than the record (Extreme Calibration since)."""
    return [r.stat for r, x in zip(p.rows, rec["stats"])
            if r.base is not None and x[2] is not None and r.base > x[2] and r.stat not in (p.unsure or [])]


def _carried(rec: dict, scan_id: Optional[int]) -> dict:
    out = {k: rec[k] for k in ("name", "slot", "weapon", "set_name", "stats", "calibrated", "total", "equipped_by",
                               "locked", "unsure", "notes")}
    notes = [n for n in (rec["notes"] or "").split("; ") if n and not n.startswith(CARRIED)]
    if scan_id is not None:
        notes.append("%s%d" % (CARRIED, scan_id))
    out["notes"] = "; ".join(notes) or None
    return out


def _fast_sig(rec: dict) -> tuple:
    """Quick pre-filter signature before running full same_piece()."""
    return (rec.get("weapon") or "", rec.get("set_name") or "", tuple(x[0] for x in rec["stats"]))


class StoreScan:
    # how far one scroll aims to move the list, the most wheel notches per scroll, and the notches per turn
    # when going back to the top (the finder in find.py moves in bigger steps)
    step_px = STEP_PX
    max_notches = 12
    up_notches = UP_NOTCHES

    def __init__(self, run, limit: Optional[int] = None, resume: bool = False, new_only: bool = False):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.db = run.db
        self.limit = limit
        self.new_only = bool(new_only)
        self.resume = False if self.new_only else bool(resume)
        self.scan_id: Optional[int] = None
        self.own: Optional[int] = None
        self.records: Dict[int, dict] = {}        # list position -> what this scan saved (always 1..m)
        self.known: Dict[int, dict] = {}          # list position -> the piece that must be there
        self.from_scan: Optional[int] = None      # the scan this one continues or merges onto
        self.shift = 0                            # pieces added at the top since that scan started
        self.new = 0                              # pieces saved that weren't known before (the limit counts these)
        self.copied = 0
        self.checked = 0
        self.changed: List[int] = []              # checked pieces whose values or owner changed since
        self.muz = self.cal = self.eq = 0
        self.unknown_sets: Dict[str, int] = {}
        self.odd_slots: Dict[str, int] = {}
        self.unsure = 0
        self.pauses = 0
        self.px_per_notch: Optional[float] = None
        self.notches = 1
        self._before_store: Optional[Callable[[], None]] = None
        self.recheck_setup = False
        # new-only scan state (stop once NEW_ONLY_MATCHES pieces in a row match the previous scan)
        self.base_scan: Optional[dict] = None
        self.base_recs: List[dict] = []
        self.base_sigs: List[tuple] = []
        self.anchor_len: int = NEW_ONLY_MATCHES
        self.read_panels: List[ST.StorePanel] = []
        self.anchor_hit: Optional[Tuple[int, int]] = None   # (pos_of_last_match, start_index_in_base_recs)
        self._reset_tracking()

    def _reset_tracking(self) -> None:
        self.done_rows: Dict[int, int] = {}       # row index -> tiles taken so far
        self.full_rows = set()                    # rows finished (all 9, or the row where the list ends)
        self.offset = 0.0                         # px the list has moved up from its top
        self.ended = False                        # a row with an empty cell was seen
        self.tracking = False                     # offset and selection are known
        self.cur_img: Optional[np.ndarray] = None  # the screen as the scan last left it

    @property
    def m(self) -> int:
        return len(self.records)

    # ---- helpers --------------------------------------------------------------------------------
    def status(self, note: str) -> None:
        try:
            label = "New attachments scan" if self.new_only else "Storeroom scan"
            self.run.on_status({"piece": label, "note": note, "rolls_session": 0, "gold_session": 0})
        except Exception:
            pass

    def settled(self, timeout: float = SETTLE_TIMEOUT, first_wait: float = 0.25):
        """A screenshot once the grid has stopped moving: three shots 0.10 s apart that match (the list
        glides on for a moment after a wheel turn)."""
        self.ctrl.sleep(first_wait)
        deadline = time.time() + timeout
        prev = self.ctrl.grab()
        same = 0
        while True:
            self.ctrl.sleep(0.10)
            cur = self.ctrl.grab()
            same = same + 1 if ST.same_view(prev.img, cur.img) < 0.5 else 0
            if same >= 2:
                return cur
            if time.time() > deadline:
                raise SafetyError("the list kept moving for %.0f s after a scroll" % timeout)
            prev = cur

    def index_of(self, top: int) -> Tuple[int, float]:
        rf = (top + self.offset - L.ST_TOP0) / L.ST_PITCH_Y
        r = int(round(rf))
        return r, (rf - r) * L.ST_PITCH_Y

    def limit_reached(self) -> bool:
        return self.limit is not None and self.new >= self.limit

    # ---- checks before starting -------------------------------------------------------------------
    def check_setup(self, img) -> Tuple[int, str, str]:
        own = ST.read_own(img, self.ocr)
        if own is None:
            raise SafetyError("can't read the piece count (Own N/1800) at the top of the list")
        chip = ST.read_chip(img, self.ocr)
        if similar(chip, "Locked") < 0.8:
            raise SafetyError("the list isn't filtered to Locked only (the filter chip reads %r). Pick the Locked "
                              "filter, then start the scan" % chip)
        sort = ST.read_sort(img, self.ocr)
        if similar(sort.replace("▼", ""), "Acquisition Order") < 0.8:
            raise SafetyError("the list isn't sorted by Acquisition Order (it reads %r). Pick Acquisition Order, "
                              "then start the scan" % sort)
        return own[0], "Locked", "Acquisition Order"

    def plan_resume(self, own: int) -> None:
        """Line the scan up with the latest unfinished one: its pieces 1..k are now at d+1..d+k, where d is
        how many pieces the game's count grew by (new pieces come in at the top, newest first)."""
        base = self.db.resumable_scan() if self.db is not None else None
        if base is None:
            self.log.step("info", "no unfinished scan to continue: reading the whole list")
            return
        recs = self.db.scan_pieces(base["id"])
        k = 0
        for r in recs:
            if r["pos"] != k + 1:
                break
            k += 1
        d = own - int(base["own"])
        if d < 0:
            raise SafetyError("can't continue scan #%d: the game shows %d locked pieces now and showed %d when that "
                              "scan started, so pieces were unlocked or dismantled since and its order no longer "
                              "holds. Press Scan and pick Start over" % (base["id"], own, base["own"]))
        self.from_scan, self.shift = int(base["id"]), d
        self.known = {r["pos"] + d: r for r in recs[:k]}
        self.log.step("info", "continuing scan #%d (started %s; %d of %d pieces read). The game shows %d now%s. "
                      "Pieces %d-%d are the ones it read: each row of them is checked by reading its last piece, "
                      "then carried over; after that the scan reads on" % (
                          base["id"], base["started"], k, base["own"], own,
                          (", %d more: new pieces come in at the top, so pieces 1-%d are read first" % (d, d))
                          if d else ", the same as then", d + 1, d + k))

    def plan_new_only(self, own: int) -> None:
        """Prepare a new-only scan against the latest scan in SQLite: read newest pieces from the top until
        4 consecutive pieces match the previous scan."""
        base = self.db.latest_scan_with_pieces() if self.db is not None else None
        if base is None:
            self.new_only = False
            self.log.step("info", "no previous scan in database to compare against: running a full scan")
            return
        recs = self.db.scan_pieces(base["id"])
        if not recs:
            self.new_only = False
            self.log.step("info", "scan #%d has no pieces: running a full scan" % base["id"])
            return
        self.base_scan = base
        self.base_recs = recs
        self.base_sigs = [_fast_sig(r) for r in recs]
        self.from_scan = int(base["id"])
        self.anchor_len = min(NEW_ONLY_MATCHES, len(recs))
        diff_n = own - len(recs)
        self.log.step("info", "new-only scan against scan #%d (%d pieces, %s; game now shows %d, %+d): reading from "
                      "the top until %d consecutive pieces match the database" % (
                          base["id"], len(recs), base["started"], own, diff_n, self.anchor_len))

    def _check_new_only_anchor(self, pos: int) -> None:
        """Check whether the last `anchor_len` (4) pieces read match any 4 consecutive pieces in the previous
        scan (starting from index 0, allowing calibrated / Extreme-calibrated base upgrades)."""
        if not self.new_only or self.anchor_hit is not None or not self.base_recs:
            return
        k = self.anchor_len
        if len(self.read_panels) < k:
            return
        tail = self.read_panels[-k:]
        tsigs = [(p.weapon or "", p.set_name or "", tuple(p.stat_names)) for p in tail]
        lim = len(self.base_recs) - k + 1
        for j in range(lim):
            if self.base_sigs[j:j + k] != tsigs:
                continue
            if all(same_piece(tail[t], self.base_recs[j + t], extreme_ok=True) is None for t in range(k)):
                self.anchor_hit = (pos, j)
                new_n = pos - k
                rest_n = len(self.base_recs) - (j + k)
                self.log.step("check", "hit %d consecutive matches to scan #%d (list #%d-%d == scan #%d's #%d-%d): "
                              "%d new piece%s found; carrying over the remaining %d pieces" % (
                                  k, self.from_scan, pos - k + 1, pos, self.from_scan, j + 1, j + k,
                                  new_n, "" if new_n == 1 else "s", rest_n))
                return

    def to_top(self):
        """Turn the wheel up until the list no longer moves. Returns the settled shot at the top."""
        f = self.settled(first_wait=0.0)
        for i in range(MAX_UP_EVENTS):
            self.ctrl.scroll("store_scroll", self.up_notches, why="back to the top of the list" if i == 0 else "",
                             shot=False, pace=(0.02, 0.05))
            g = self.settled()
            if ST.same_view(f.img, g.img) < 0.5:
                tops = ST.row_tops(g.img)
                if not tops or abs(tops[0] - L.ST_TOP0) > 2:
                    raise SafetyError("the list stopped moving but its first row isn't where the top row goes "
                                      "(rows at %s)" % tops[:3])
                if i:
                    self.log.step("info", "went back to the top of the list (%d wheel turns)" % (i * self.up_notches))
                return g
            f = g
        raise SafetyError("the list was still moving after %d wheel turns up" % (MAX_UP_EVENTS * self.up_notches))

    # ---- one tile ---------------------------------------------------------------------------------
    def _tile_check(self, col: int, top: int):
        def check(img) -> Optional[str]:
            tops = ST.row_tops(img)
            if not any(abs(t - top) <= 1 for t in tops):
                return "the row at y %d moved (rows now at %s)" % (top, tops[:7])
            if not ST.tile_present(img, col, top):
                return "no piece at row y %d, column %d" % (top, col + 1)
            return None
        return check

    def read_tile(self, row: int, col: int, top: int) -> np.ndarray:
        pos = pos_of(row, col)
        x, y = ST.click_point(col, top)
        self.ctrl.click("store_cell", (x, y), why="piece %d (row %d, column %d)" % (pos, row + 1, col + 1),
                        verify=self._tile_check(col, top), shot=False, pace=CELL_PACE, park=False)
        deadline = time.time() + PANEL_TIMEOUT
        prev, last = None, "the tile never showed as selected"
        while True:
            f = self.ctrl.grab()
            if not ST.is_selected(f.img, col, top):
                last = "the tile never showed as selected"
            elif prev is not None and ST.panel_diff(prev.img, f.img) < 0.6:
                ok, ev = SC.is_screen(f.img, self.ocr, SC.STOREROOM)
                p = ST.read_storeroom_panel(f.img, self.ocr)
                if ok and not p.problems:
                    self._take(p, pos, row, col, f.img)
                    self.done_rows[row] = col + 1
                    self.cur_img = f.img
                    return f.img
                last = "; ".join(p.problems) if p.problems else "not on the Storeroom screen"
            if time.time() > deadline:
                self.log.step("note", "piece %d: %s" % (pos, last), img=f.img)
                raise SafetyError("piece %d (row %d, column %d): the panel didn't give a clean reading in %.0f s "
                                  "(%s)" % (pos, row + 1, col + 1, PANEL_TIMEOUT, last))
            prev = f
            self.ctrl.sleep(0.05)

    def _take(self, p: ST.StorePanel, pos: int, row: int, col: int, img) -> None:
        if p.locked is not True:
            self.log.step("note", "piece %d reads as not locked" % pos, img=img)
            raise SafetyError("piece %d (row %d, column %d) reads as NOT locked, but the list is filtered to Locked: "
                              "%s" % (pos, row + 1, col + 1, p.summary()))
        rec = panel_record(p)
        old = self.known.get(pos)
        if old is not None:
            why = same_piece(p, old)
            if why:
                self.log.step("note", "piece %d doesn't match: %s" % (pos, why), img=img)
                raise ListChanged("piece %d (row %d, column %d) isn't the piece read there before (%s), so pieces "
                                  "were locked, unlocked or moved since" % (pos, row + 1, col + 1, why))
            self.checked += 1
            if ([x[1] for x in rec["stats"]] != [x[1] for x in old["stats"]]
                    or (rec["equipped_by"] or "") != (old["equipped_by"] or "")):
                self.changed.append(pos)
                self.log.step("note", "piece %d is the same piece, but its values or owner changed since: now %s" % (
                    pos, p.summary()))
        hook, self._before_store = self._before_store, None
        if hook is not None:
            hook()
        if pos > self.m:
            self._store(pos, row, col, rec)
            self.read_panels.append(p)
            self.log.step("read", "#%d r%d c%d: %s%s%s" % (
                pos, row + 1, col + 1, p.summary(),
                (" (base not sure: %s)" % ", ".join(p.unsure)) if p.unsure else "",
                " (checked: matches the earlier read)" if old is not None else ""))
            if self.new_only:
                self._check_new_only_anchor(pos)
        else:
            self.log.step("check", "#%d r%d c%d: matches what was read there before (%s)" % (
                pos, row + 1, col + 1, p.name))

    def _store(self, pos: int, row: int, col: int, rec: dict, copied: bool = False) -> None:
        if pos != self.m + 1:
            raise SafetyError("piece %d would be saved out of order (%d saved so far)" % (pos, self.m))
        self.records[pos] = rec
        if self.db is not None and self.scan_id is not None:
            self.db.add_scan_record(self.scan_id, pos, row + 1, col + 1, rec)
        if len(rec["stats"]) == 4:
            self.muz += 1
        if rec["calibrated"]:
            self.cal += 1
        if rec["equipped_by"]:
            self.eq += 1
        if rec["unsure"]:
            self.unsure += 1
        notes = (rec["notes"] or "").split("; ")
        if any(n.startswith("set ") for n in notes):
            self.unknown_sets[rec["set_name"]] = self.unknown_sets.get(rec["set_name"], 0) + 1
        if any(n.startswith("slot ") for n in notes):
            self.odd_slots[rec["slot"]] = self.odd_slots.get(rec["slot"], 0) + 1
        if pos not in self.known:
            self.new += 1
        if copied:
            self.copied += 1
        self.status("%d pieces %s%s" % (
            pos, "checked" if self.new_only else "saved",
            (" (%d carried over)" % self.copied) if self.copied else ""))

    # ---- rows -------------------------------------------------------------------------------------
    def next_row(self) -> int:
        if not self.done_rows:
            return 0
        r = max(self.done_rows)
        return r + 1 if r in self.full_rows else r

    def is_check_row(self, row: int) -> bool:
        return all(pos_of(row, c) in self.known for c in range(COLS))

    def read_row(self, row: int, top: int, img) -> np.ndarray:
        for col in range(self.done_rows.get(row, 0), COLS):
            pos = pos_of(row, col)
            if self.limit_reached() and pos > self.m and pos not in self.known:
                self.ctrl.park()
                return img
            if not ST.tile_present(img, col, top):
                if pos in self.known:
                    raise ListChanged("the list ends at piece %d, but there was a piece %d before" % (pos - 1, pos))
                self.ended = True
                for c2 in range(col + 1, COLS):
                    if ST.tile_present(img, c2, top):
                        raise SafetyError("row %d has a gap at column %d but a piece after it" % (row + 1, col + 1))
                break
            img = self.read_tile(row, col, top)
            if self.anchor_hit is not None:
                self.ctrl.park()
                return img
        self.full_rows.add(row)
        self.ctrl.park()
        return img

    def check_row(self, row: int, top: int, img) -> np.ndarray:
        """A row whose 9 pieces are all known: read its last piece only. If it matches, the row's other
        pieces are carried over (or, after a pause, are already saved)."""
        for c in range(COLS):
            if not ST.tile_present(img, c, top):
                raise ListChanged("row %d has fewer pieces than were read there before" % (row + 1))

        def carry():
            a = self.m + 1
            for c in range(COLS - 1):
                pos = pos_of(row, c)
                if pos > self.m:
                    self._store(pos, row, c, _carried(self.known[pos], self.from_scan), copied=True)
            if self.m >= a:
                self.log.step("info", "pieces %d-%d carried over from scan #%s (piece %d checked)" % (
                    a, self.m, self.from_scan, pos_of(row, COLS - 1)))

        self._before_store = carry
        try:
            img = self.read_tile(row, COLS - 1, top)
        finally:
            self._before_store = None
        self.full_rows.add(row)
        self.ctrl.park()
        return img

    def visible_rows(self, img) -> List[Tuple[int, int]]:
        out = []
        for t in ST.row_tops(img):
            r, off = self.index_of(t)
            if abs(off) > ROW_TOL:
                raise SafetyError("the rows don't line up with the measured scrolling (row at y %d is %.0f px "
                                  "off)" % (t, off))
            out.append((r, t))
        return out

    def scroll_down(self, img):
        self.ctrl.park()
        before = self.ctrl.grab().img
        self.ctrl.scroll("store_scroll", -self.notches, why="next rows", shot=False, pace=(0.02, 0.05))
        self.tracking = False                      # until the move is measured and checked
        f = self.settled()
        s, note = ST.measure_shift(before, f.img, MAX_SHIFT)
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
        tops = ST.row_tops(f.img)
        if tops:                                   # snap to the rows the screenshot shows
            r, off = self.index_of(tops[0])
            if abs(off) > ROW_TOL:
                raise SafetyError("after moving %d px the rows are %.0f px off where they should be" % (s, off))
            self.offset = L.ST_TOP0 + r * L.ST_PITCH_Y - tops[0]
        self.check_selection(f.img, s, note)
        self.cur_img = f.img
        self.tracking = True
        return s, f.img

    def check_selection(self, img, s: int, note: str) -> None:
        """The last piece read is still selected, so its orange frame must have moved exactly as far as
        the list did. An independent check of the measured move: the list repeats look-alike pieces,
        and a move the image match got wrong would put the frame somewhere else (or off screen)."""
        if not self.done_rows:
            return
        r = max(self.done_rows)
        c = self.done_rows[r] - 1
        want = int(round(L.ST_TOP0 + r * L.ST_PITCH_Y - self.offset))
        tops = ST.row_tops(img)
        sel = [(cc, t) for t in tops for cc in range(COLS) if ST.is_selected(img, cc, t)]
        if not (len(sel) == 1 and sel[0][0] == c and abs(sel[0][1] - want) <= ROW_TOL):
            self.log.step("note", "after the scroll the selected piece is at %s, expected column %d at y %d (%s)" % (
                sel, c + 1, want, note), img=img)
            raise SafetyError("lost track of the list: after the scroll the last piece read (row %d, column %d) "
                              "isn't where the measured move puts it (a wheel turn may move the list too far)" % (
                                  r + 1, c + 1))

    # ---- pausing ----------------------------------------------------------------------------------
    def on_pause(self, e: Exception, dirty: bool) -> None:
        """Wait for F9/Go, then carry on exactly where the scan was if the game still shows what the scan
        left on screen; otherwise go back to the top and re-check the pieces already read on the way down."""
        before = self.cur_img if (self.tracking and not dirty) else None
        self.pauses += 1
        self.log.step("info", "paused with %d pieces read: %s" % (self.m, e))
        self.status("PAUSED with %d pieces read. Press %s or Go to carry on, %s to stop." % (
            self.m, self.ctrl.go_key, self.ctrl.stop_key))
        self.ctrl.wait_unpause()
        f = self.settled(first_wait=0.2)
        if before is not None and ST.same_view(before, f.img) < 0.5 and ST.panel_diff(before, f.img) < 0.6:
            self.log.step("info", "the game shows the list as the scan left it: carrying on from piece %d" % (
                self.m + 1), img=f.img)
            self.cur_img = f.img
            self.status("carrying on from piece %d" % (self.m + 1))
            return
        self.log.step("info", "the list isn't as the scan left it: going back to the top. The %d pieces already "
                      "read are re-checked on the way down (one read per row; each must match), then the scan "
                      "reads on from piece %d" % (self.m, self.m + 1), img=f.img)
        known = dict(self.records)
        for pos, rec in self.known.items():
            if pos > self.m:
                known[pos] = rec                    # a continued scan's pieces not yet carried over
        self.known = known
        self._reset_tracking()
        self.recheck_setup = True

    # ---- the whole scan ---------------------------------------------------------------------------
    def run_scan(self) -> ScanResult:
        f, _ = self.ctrl.wait_for([SC.STOREROOM], 6)
        own, chip, sort = self.check_setup(f.img)
        self.own = own
        self.log.step("info", "Storeroom: %d pieces with the %s filter, sorted by %s" % (own, chip, sort), img=f.img)
        if self.new_only:
            self.plan_new_only(own)
        elif self.resume:
            self.plan_resume(own)
        # For new-only scans, wait until the 4-match anchor is found and save in one atomic transaction so an
        # early stop never overwrites your previous complete scan in SQLite.
        if self.db is not None and not self.new_only:
            self.scan_id = self.db.start_scan(own, chip, sort)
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
                        img = self.to_top().img
                        if self.recheck_setup:
                            own2 = self.check_setup(img)[0]
                            if own2 != own:
                                raise SafetyError(
                                    "the game's count changed while the scan was paused (%d now, %d when it started)"
                                    % (own2, own))
                            self.recheck_setup = False
                        self.cur_img = img
                        self.tracking = True
                        self.status("checking for new pieces" if self.new_only else (
                            "checking the pieces already read" if self.known else "reading pieces"))
                    return self.walk(own)
                except Paused as e:
                    pending = (e, pending[1] if pending is not None else False)
                except SafetyError as e:
                    why = self.ctrl.hand_moved() if self.ctrl.pausable else None
                    if not why:
                        raise
                    self.log.step("note", "%s, with the mouse taken by hand: pausing" % e)
                    self.ctrl.request_pause(why)
                    pending = (Paused(why), True)
        finally:
            self.ctrl.pausable = False

    def walk(self, own: int) -> ScanResult:
        img = self.cur_img
        while True:
            for r, t in self.visible_rows(img):
                if r in self.full_rows or not ST.clickable(t):
                    continue
                expect = self.next_row()
                if r != expect:
                    raise SafetyError("row %d is on screen but row %d hasn't been read (the list moved too far)" % (
                        r + 1, expect + 1))
                if self.ended:
                    if any(ST.tile_present(img, c, t) for c in range(COLS)):
                        raise SafetyError("found pieces in row %d after the row where the list ended" % (r + 1))
                    continue
                img = self.check_row(r, t, img) if self.is_check_row(r) else self.read_row(r, t, img)
                if self.anchor_hit is not None:
                    return self._finish_new_only(own)
                if self.limit_reached():
                    return self.result(own, "stopped after %d %spieces as asked" % (
                        self.new, "new " if self.known else ""), False)
            if self.ended:
                break
            s, img = self.scroll_down(img)
            if s == 0:
                for r, t in self.visible_rows(img):
                    if r not in self.full_rows and any(ST.tile_present(img, c, t) for c in range(COLS)):
                        raise SafetyError("the list ends with row %d not fully on screen; it can't be read" % (r + 1))
                break
        if self.new_only:
            return self._finish_new_only(own)
        left = [p for p in self.known if p > self.m]
        if left:
            raise ListChanged("the list ended at piece %d, but there were pieces up to %d before" % (self.m, max(left)))
        return self.result(own, "", True)

    def _finish_new_only(self, own: int) -> ScanResult:
        """Merge newly read top pieces + 4 freshly read anchor pieces + carried-over older pieces in one
        atomic SQLite transaction."""
        if self.anchor_hit is not None:
            pos_end, j = self.anchor_hit
            k = self.anchor_len
            new_count = pos_end - k
            merged: List[dict] = [dict(self.records[p]) for p in range(1, new_count + 1)]
            # Keep the k freshly read anchor pieces (preserving Extreme note if raised or already marked)
            for t in range(k):
                rec = dict(self.records[new_count + 1 + t])
                old = self.base_recs[j + t]
                p_live = self.read_panels[new_count + t]
                if EXTREME_NOTE in (old.get("notes") or "") or (p_live.calibrated and raised_bases(p_live, old)):
                    notes = [x for x in (rec.get("notes") or "").split("; ") if x and x != EXTREME_NOTE]
                    notes.insert(0, EXTREME_NOTE)
                    rec["notes"] = "; ".join(notes)
                merged.append(rec)
            carried_list = [_carried(r, self.from_scan) for r in self.base_recs[j + k:]]
            merged.extend(carried_list)
            carried_n = len(carried_list)
        else:
            # Reached the end of the entire list without hitting 4 matches: keep everything read
            new_count = self.m
            k = 0
            j = 0
            carried_n = 0
            merged = [dict(self.records[p]) for p in range(1, self.m + 1)]

        n = len(merged)
        muz = sum(1 for r in merged if len(r["stats"]) == 4)
        cal = sum(1 for r in merged if r["calibrated"])
        eq = sum(1 for r in merged if r.get("equipped_by"))
        complete = (n == own)
        status = "complete" if complete else "partial"

        bits = []
        if self.anchor_hit is not None:
            bits.append("found %d new piece%s (stopped after %d consecutive matches to scan #%d at #%d-%d; %d carried over)" % (
                new_count, "" if new_count == 1 else "s", k, self.from_scan, j + 1, j + k, carried_n))
        else:
            bits.append("reached end of list without hitting %d consecutive matches to scan #%d" % (
                self.anchor_len, self.from_scan))
        bits.append("%d total pieces (%d muzzles, %d set pieces; %d calibrated; %d equipped)" % (
            n, muz, n - muz, cal, eq))
        if not complete:
            bits.append("NOTE: game shows Own %d, merged list has %d (some older locked pieces below #%d were "
                        "unlocked/dismantled since scan #%d - kept as partial; run a full Scan to re-sync)" % (
                            own, n, j + k, self.from_scan))
        if self.pauses:
            bits.append("paused %d time%s" % (self.pauses, "" if self.pauses == 1 else "s"))
        text = "; ".join(bits)

        if self.db is not None:
            self.scan_id = self.db.add_whole_scan(own, "Locked", "Acquisition Order", merged, status, text)
            text = "saved as scan #%d: %s" % (self.scan_id, text)
        self.log.step("info", text)
        return ScanResult(n, own, complete, text)

    def result(self, own: Optional[int], why: str, whole: bool) -> ScanResult:
        n = self.m
        bits = ["read %d pieces (%d muzzles, %d set pieces; %d calibrated; %d equipped)" % (
            n, self.muz, n - self.muz, self.cal, self.eq)]
        complete = whole and own is not None and n == own
        if whole and own is not None and n != own:
            bits.append("BUT the game says %d: the counts don't match, so this scan is kept as partial" % own)
        if why:
            bits.append(why)
        if self.copied:
            bits.append("%d carried over from scan #%s after checking one piece per row (%d checks, all matched)" % (
                self.copied, self.from_scan, self.checked))
        if self.changed:
            bits.append("%d checked piece%s had new values or a new owner since the earlier read (calibrated or "
                        "equipped meanwhile; pieces carried over keep their earlier values): %s" % (
                            len(self.changed), "" if len(self.changed) == 1 else "s",
                            ", ".join("#%d" % p for p in self.changed[:12])))
        if self.pauses:
            bits.append("paused %d time%s" % (self.pauses, "" if self.pauses == 1 else "s"))
        if self.unsure:
            bits.append("%d piece%s with an HP base of 53 or 54 the bar can't tell apart" % (
                self.unsure, "" if self.unsure == 1 else "s"))
        if self.odd_slots:
            bits.append("slot names the app didn't expect (kept as read): %s" % ", ".join(
                "%s (%d)" % kv for kv in sorted(self.odd_slots.items())))
        if self.unknown_sets:
            bits.append("set names the app didn't know: %s" % ", ".join(
                "%s (%d)" % kv for kv in sorted(self.unknown_sets.items())))
        text = "; ".join(bits)
        if self.db is not None and self.scan_id is not None:
            self.db.finish_scan(self.scan_id, "complete" if complete else "partial", text)
        return ScanResult(n, own, complete, text)

    def abandon(self, why: str, status: str = "stopped") -> None:
        if self.db is not None and self.scan_id is not None:
            self.db.finish_scan(self.scan_id, status, "%d pieces read; %s" % (self.m, why))