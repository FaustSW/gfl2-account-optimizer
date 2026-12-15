"""Find a piece the scan read in the Storeroom and open it in the calibration screen, so a piece picked in
the planner (or several, with "Calibrate selected") can be found in the game and calibrated.

The list must be the one the scan read: the Locked filter, Acquisition Order, newest first. A piece keeps its
place in that order. Pieces locked since the scan (new drops that the game's lock plans lock) come in at the
top, and the game's count says how many, so a piece the scan read at place p is now at p + d. Pieces unlocked
or dismantled since (a lower count) break that, and the finder asks for a new scan instead.

Going down the list works like the scan: the mouse wheel over the list, every move measured by image match
and checked against the selected piece's orange frame. On each screen the finder reads one piece (the last one
in the lowest row it may click) and it must be the piece the scan read at that place, so the list is known to
line up all the way down. At the target it reads the panel and checks that it is the planned piece (name,
slot, set, stats and base levels; the values may differ when it was calibrated since). Only then is Calibrate
pressed, and the calibration screen must show the same piece with the same values.

Clicks: Storeroom tiles (above the filter chip), the mouse wheel over the list, the Storeroom's Calibrate
button with the piece selected, and the calibration screen's back arrow. Nothing else (control.DENY).
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np

from . import screens as SC
from . import storeroom as ST
from .control import SafetyError
from .scan import COLS, NAME_MATCH, ListChanged, StoreScan, same_piece
from .textparse import similar

FIND_STEP_PX = 480          # ~3.8 rows per scroll; measure_shift follows a move of up to 580 px
FIND_MAX_NOTCHES = 20
FIND_UP_NOTCHES = 30        # going back to the top needs no measuring, only "the list stopped moving"
OPEN_TIMEOUT = 10.0


def same_open_piece(cp, sp: ST.StorePanel) -> Optional[str]:
    """None if the calibration screen's panel `cp` (readers.CalibPanel) shows the piece the Storeroom panel
    `sp` showed: same name and slot (as read), same stats, same values. Otherwise what differs."""
    if similar(cp.name, sp.name) < NAME_MATCH:
        return "it shows %r, the Storeroom showed %r" % (cp.name, sp.name)
    if similar(cp.slot, sp.slot) < NAME_MATCH:
        return "slot %r, the Storeroom showed %r" % (cp.slot, sp.slot)
    if tuple(cp.stat_names) != tuple(sp.stat_names):
        return "stats %s, the Storeroom showed %s" % ("/".join(cp.stat_names), "/".join(sp.stat_names))
    if dict(cp.values) != dict(sp.values):
        return "values %s, the Storeroom showed %s" % (dict(cp.values), dict(sp.values))
    return None


class Finder(StoreScan):
    """Walks the Storeroom list to pieces of scan `scan` (a scans row) whose records are `records`."""
    step_px = FIND_STEP_PX
    max_notches = FIND_MAX_NOTCHES
    up_notches = FIND_UP_NOTCHES

    def __init__(self, run, scan: dict, records: List[dict]):
        super().__init__(run)
        self.plan_scan = scan
        self.by_pos: Dict[int, dict] = {int(r["pos"]): r for r in records}
        self.panel: Optional[ST.StorePanel] = None
        self.label = ""
        self.reads = 0
        self.checks = 0

    # ---- status -----------------------------------------------------------------------------------
    def status(self, note: str) -> None:
        try:
            self.run.on_status({"piece": "finding %s" % self.label if self.label else "Storeroom",
                                "note": note, "rolls_session": self.run.session_rolls,
                                "gold_session": self.run.session_gold})
        except Exception:
            pass

    # ---- the list ---------------------------------------------------------------------------------
    def line_up(self, img) -> int:
        """Check the Storeroom shows the scan's list (Locked, Acquisition Order) and work out how far its pieces
        moved down since the scan (d new pieces at the top). Returns the game's count now."""
        own = self.check_setup(img)[0]
        then = self.plan_scan.get("own")
        if then is None:
            raise SafetyError("scan #%d didn't read the game's piece count, so its places can't be lined up with "
                              "the list. Run a new scan (Run tab, step 4), then try again" % self.plan_scan["id"])
        d = own - int(then)
        if d < 0:
            raise SafetyError("the game shows %d locked pieces and scan #%d saw %d: pieces were unlocked or "
                              "dismantled since, so the places the scan read are off. Run a new scan (Run tab, "
                              "step 4: Scan, Start over), then try again" % (own, self.plan_scan["id"], int(then)))
        self.own, self.shift = own, d
        self.known = {p + d: r for p, r in self.by_pos.items()}
        return own

    def _take(self, p: ST.StorePanel, pos: int, row: int, col: int, img) -> None:
        if p.locked is not True:
            self.log.step("note", "piece %d reads as not locked" % pos, img=img)
            raise SafetyError("piece %d (row %d, column %d) reads as NOT locked, but the list is filtered to Locked: "
                              "%s" % (pos, row + 1, col + 1, p.summary()))
        self.reads += 1
        old = self.known.get(pos)
        if old is None:
            # one of the pieces locked since the scan (they sit at the top of the list)
            self.log.step("check", "#%d r%d c%d: %s (new since scan #%d)" % (
                pos, row + 1, col + 1, p.name, self.plan_scan["id"]))
        else:
            why = same_piece(p, old)
            if why:
                self.log.step("note", "piece %d doesn't match the scan: %s" % (pos, why), img=img)
                raise ListChanged("piece %d (row %d, column %d) isn't the piece scan #%d read at place %d (%s), so "
                                  "pieces were locked, unlocked or moved since the scan. Run a new scan (Run tab, step "
                                  "4), then try again" % (pos, row + 1, col + 1, self.plan_scan["id"],
                                                          pos - self.shift, why))
            self.checks += 1
            self.log.step("check", "#%d r%d c%d: the scan's piece %d (%s)%s" % (
                pos, row + 1, col + 1, pos - self.shift, p.name,
                "" if [x[1] for x in old["stats"]] == [v for _, v in p.stats] else
                "; its values changed since the scan: now %s" % p.describe_stats()))
        self.panel = p

    def restart(self) -> None:
        """Back to the top of the list; tracking starts again from there."""
        self._reset_tracking()
        self.status("going to the top of the list")
        self.cur_img = self.to_top().img
        self.tracking = True

    def _last_read(self) -> Optional[Tuple[int, int]]:
        if not self.done_rows:
            return None
        r = max(self.done_rows)
        return r, self.done_rows[r] - 1

    def go_to(self, tpos: int) -> Tuple[ST.StorePanel, np.ndarray, int, int, int]:
        """Select the piece at list position `tpos` (1 = first) and check it is the piece the scan read there.
        Returns its panel, the screenshot it was read from, its row, its column and its row's top (client y)."""
        trow, tcol = (tpos - 1) // COLS, (tpos - 1) % COLS
        if not self.tracking:
            self.restart()
        img = self.cur_img
        restarted = False
        while True:
            rows = self.visible_rows(img)
            here = [t for r, t in rows if r == trow and ST.clickable(t)]
            if here:
                top = here[0]
                if not ST.tile_present(img, tcol, top):
                    raise ListChanged("the list has no piece %d: row %d ends before column %d" % (
                        tpos, trow + 1, tcol + 1))
                self.status("reading piece %d" % tpos)
                img = self.read_tile(trow, tcol, top)
                return self.panel, img, trow, tcol, top
            ok = [(r, t) for r, t in rows if ST.clickable(t)]
            if not ok:
                raise SafetyError("no row of the list is fully on screen")
            if ok[0][0] > trow:                           # the piece is above this part of the list
                if restarted:
                    raise SafetyError("piece %d should be above row %d, but this is the top of the list" % (
                        tpos, ok[0][0] + 1))
                self.restart()
                restarted = True
                img = self.cur_img
                continue
            r, t = ok[-1]                                 # the lowest row the finder may click
            present = [c for c in range(COLS) if ST.tile_present(img, c, t)]
            if not present:
                raise ListChanged("the list ends at row %d, before piece %d" % (r, tpos))
            if self._last_read() != (r, present[-1]):
                # read one piece per screen: it must be the scan's piece there (the list lines up), and it
                # stays selected, so the next scroll can be checked against its frame
                self.status("on the way to piece %d (row %d of about %d)" % (tpos, r + 1, trow + 1))
                img = self.read_tile(r, present[-1], t)
            s, img = self.scroll_down(img)
            if s == 0:
                raise ListChanged("the list ended (row %d) before piece %d (row %d)" % (
                    max(rr for rr, _ in rows) + 1, tpos, trow + 1))

    # ---- calibration screen and back ------------------------------------------------------------------
    def open_calibration(self, tpos: int, col: int, top: int, img_read: np.ndarray) -> None:
        """Press the Storeroom's Calibrate button for the selected piece (still selected, panel unchanged)."""
        def check(img) -> Optional[str]:
            if not any(abs(t - top) <= 1 for t in ST.row_tops(img)):
                return "the list moved since piece %d was read" % tpos
            if not ST.is_selected(img, col, top):
                return "piece %d is no longer the selected piece" % tpos
            if ST.panel_diff(img_read, img) >= 0.6:
                return "the panel changed since piece %d was read" % tpos
            return None

        self.ctrl.click("store_calibrate", why="open piece %d (%s) in the calibration screen" % (
            tpos, self.panel.name if self.panel else "?"), verify=check)
        self.ctrl.wait_for([SC.CALIB], OPEN_TIMEOUT, between=[SC.STOREROOM])

    def back_to_storeroom(self) -> None:
        """Leave the calibration screen with its back arrow; the Storeroom must show the same list again."""
        self.ctrl.click("calib_back", why="back to the Storeroom")
        self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.CALIB])
        g = self.settled()
        own = self.check_setup(g.img)[0]
        if own != self.own:
            raise SafetyError("the game's count changed to %d (it was %d), so the list moved" % (own, self.own))
        if self.tracking and self.cur_img is not None and ST.same_view(self.cur_img, g.img) < 0.5:
            self.cur_img = g.img
            self.log.step("info", "back in the Storeroom; the list is where it was", img=g.img)
        else:
            self._reset_tracking()
            self.log.step("info", "back in the Storeroom; the list isn't where it was, so the next piece is found "
                          "from the top", img=g.img)
