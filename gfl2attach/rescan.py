"""Quick re-scan of the calibrated pieces, so pieces upgraded by hand show up correctly in the planner and
the upgrade queue without a full scan.

A full scan reads every locked piece (about 1200). After calibrating by hand, only the calibrated pieces
changed, and the Storeroom's own filter lists exactly those: Adjusted + Locked. So the quick re-scan:

  1. Starts from the Storeroom (or the calibration screen: its back arrow first). Sets the filter to Adjusted +
     Locked (weapon type All) in one trip and reads every piece of that short list.
  2. Sets the filter back to Locked only (the run ends there anyway) and compares the game's count with the
     latest full scan's: d pieces were locked since (they sit at the top). Those d pieces are read, and place
     d+1 must be the scan's first piece.
  3. Lines the short list up with the scan, in order: the k-th calibrated piece in the list is the k-th of the
     scan's pieces (plus the new ones) that is calibrated now. Every piece the scan read as calibrated must be
     there (calibration can't be undone), and each piece of the list must be the same piece as the record it
     lines up with (weapon, name, slot, set, stats, base levels: same_piece). Pieces calibrated since the scan
     fill in between. If no way of lining up works, nothing is saved (pieces were unlocked, dismantled or
     moved: a full scan is needed). If a piece could be either of two look-alikes, neither is changed, and the
     result says so.
  4. Saves a new scan (in one go): every piece of the old scan, at its place now; the re-read pieces with what
     the game shows now; the new pieces as read. The planner and the Upgrade queue use the newest scan, so
     they show the new values when the run ends.

Read only, like the scan: clicks tiles, the filter (diamond, weapon type, options, Reset, Confirm), the popup's
wheel and the list's wheel, and the calibration screen's back arrow. Nothing is calibrated, locked, equipped or
dismantled.

What it can't see: a piece that is not calibrated, was unlocked or dismantled since the full scan, while the
same number of new pieces got locked (the count matches). Run a full scan after unlocking or dismantling
locked pieces.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import storeroom as ST
from .control import SafetyError
from .db import panel_record
from .filterfind import FilterFinder, Want
from .scan import EXTREME_NOTE, ListChanged, _carried, raised_bases, same_piece

ADJUSTED = Want(calibrated=True, locked=True)
REREAD = "re-read by the quick re-scan of scan #"


def align(n_items: int, records: Sequence[dict], match: Callable[[int, int], bool]
          ) -> Optional[List[List[int]]]:
    """Line up the items of the filtered list (in order) with `records` (in order): item i goes to a record j
    with match(i, j), in increasing order, and every record with `calibrated` set gets an item. Returns, per
    item, every record it goes to in some way of lining up (exactly one: it is known which piece it is), or
    None when there is no way."""
    m = len(records)
    req = [bool(r["calibrated"]) for r in records]
    ok = [[match(i, j) for j in range(m)] for i in range(n_items)]
    # F[i][j]: items[:i] line up with records[:j], every required record among them used
    F = [[False] * (m + 1) for _ in range(n_items + 1)]
    F[0][0] = True
    for j in range(1, m + 1):
        F[0][j] = F[0][j - 1] and not req[j - 1]
    for i in range(1, n_items + 1):
        for j in range(1, m + 1):
            F[i][j] = (F[i][j - 1] and not req[j - 1]) or (F[i - 1][j - 1] and ok[i - 1][j - 1])
    if not F[n_items][m]:
        return None
    # B[i][j]: items[i:] line up with records[j:], every required record among them used
    B = [[False] * (m + 1) for _ in range(n_items + 1)]
    B[n_items][m] = True
    for j in range(m - 1, -1, -1):
        B[n_items][j] = B[n_items][j + 1] and not req[j]
    for i in range(n_items - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            B[i][j] = (B[i][j + 1] and not req[j]) or (B[i + 1][j + 1] and ok[i][j])
    return [[j for j in range(m) if ok[i][j] and F[i][j] and B[i + 1][j + 1]] for i in range(n_items)]


@dataclass
class Refreshed:
    scan_id: int
    own: int
    text: str
    changed: List[str] = field(default_factory=list)


def _total(rec: dict) -> Optional[int]:
    if not rec["calibrated"]:
        return None
    return sum(int(x[3] or 0) for x in rec["stats"])


class Refresh(FilterFinder):
    """Re-reads the calibrated pieces of scan `scan` (complete; its records `records`)."""

    def status(self, note: str) -> None:
        try:
            self.run.on_status({"piece": "quick re-scan", "note": note, "rolls_session": self.run.session_rolls,
                                "gold_session": self.run.session_gold})
        except Exception:
            pass

    def _read(self, q: int, what: str) -> ST.StorePanel:
        p = self.read_place(q)
        if p.locked is not True:
            raise SafetyError("place %d of the %s reads as not locked: %s" % (q, what, p.summary()))
        return p

    def run_refresh(self) -> Refreshed:
        sid = int(self.plan_scan["id"])
        then = int(self.plan_scan["own"])
        g = self.settled()
        self.begin(g.img)                            # checks the screen; touches no filter
        old = [self.by_pos[p] for p in sorted(self.by_pos)]

        # 1. the short list: Adjusted + Locked, every weapon type (straight from whatever the list shows: one
        #    trip to the filter)
        n = self.apply(ADJUSTED)
        w = self.applied
        if not (w.calibrated is True and w.locked and w.weapon == "All" and not w.set_name and not w.region):
            raise SafetyError("the filter couldn't be set to Adjusted + Locked (it is set to %s), so the list "
                              "isn't the calibrated pieces" % w.describe())
        items: List[ST.StorePanel] = []
        for q in range(1, n + 1):
            self.status("reading calibrated piece %d of %d" % (q, n))
            p = self._read(q, "Adjusted + Locked list")
            if p.calibrated is not True:
                raise SafetyError("place %d of the Adjusted + Locked list reads as not calibrated: %s" % (
                    q, p.summary()))
            items.append(p)

        # 2. back to Locked only (where the run has to leave the list anyway): its count says how many pieces
        #    were locked since; those sit at the top and are read, and the next place must be the scan's first
        own = self.restore()
        if own is None:
            raise SafetyError("the filter wasn't set back to Locked only")
        self.locked_own = self.own = own
        d = own - then
        if d < 0:
            raise ListChanged("the game shows %d locked pieces now and scan #%d saw %d, so pieces were unlocked "
                              "or dismantled since. Nothing was saved; run a full scan" % (own, sid, then))
        self.shift = d
        new: List[dict] = []
        if d:
            self.status("reading the %d piece%s locked since scan #%d" % (d, "" if d == 1 else "s", sid))
            for q in range(1, d + 1):
                new.append(panel_record(self._read(q, "Locked list")))
            p = self._read(d + 1, "Locked list")
            why = same_piece(p, old[0], extreme_ok=bool(p.calibrated))
            if why:
                raise ListChanged("place %d should be the first piece of scan #%d (%s), but %s. Pieces were "
                                  "unlocked, dismantled or moved since. Nothing was saved; run a full scan" % (
                                      d + 1, sid, old[0]["name"], why))
            self.log.step("check", "the %d new piece%s read; place %d is scan #%d's first piece (%s)" % (
                d, "" if d == 1 else "s", d + 1, sid, old[0]["name"]))
        records = new + old                          # records[k] is at place k + 1 now

        # 3. line it up with the scan (strict base match on previously uncalibrated pieces first; fall back to
        #    allowing raised bases on any calibrated piece in case one was normal + Extreme calibrated by hand)
        keys = [(r.get("weapon") or "", r.get("set_name") or "", tuple(x[0] for x in r["stats"])) for r in records]
        ikeys = [(p.weapon or "", p.set_name or "", tuple(p.stat_names)) for p in items]

        def run_align(allow_new_extreme: bool):
            memo: Dict[Tuple[int, int], bool] = {}

            def match(i: int, j: int) -> bool:
                if ikeys[i] != keys[j]:
                    return False
                if (i, j) not in memo:
                    ok_ext = True if allow_new_extreme else bool(records[j]["calibrated"])
                    memo[(i, j)] = same_piece(items[i], records[j], extreme_ok=ok_ext) is None
                return memo[(i, j)]

            return align(len(items), records, match)

        fits = run_align(False)
        if fits is None:
            fits = run_align(True)
        if fits is None:
            had = sum(1 for r in records if r["calibrated"])
            raise ListChanged("the %d calibrated pieces in the game don't line up with scan #%d (it had %d "
                              "calibrated%s): pieces were unlocked, dismantled or moved since. Nothing was saved; "
                              "run a full scan" % (n, sid, had, "" if not d else ", plus %d new" % d))

        # 4. the new scan
        out: List[dict] = []
        for k, r in enumerate(records):
            out.append(dict(r) if k < d else _carried(r, sid))
        changed, newly, unsure, extreme = [], [], [], []
        for i, (p, js) in enumerate(zip(items, fits)):
            if len(js) != 1:
                unsure.append("%s at place %d of the short list (could be scan places %s)" % (
                    p.name, i + 1, ", ".join(str(j + 1 - d) for j in js if j >= d) or "new"))
                continue
            j = js[0]
            rec = panel_record(p)
            notes = [x for x in (rec["notes"] or "").split("; ") if x]
            notes.append("%s%d" % (REREAD, sid))
            before = records[j]
            up = raised_bases(p, before) if p.calibrated else []
            if up or EXTREME_NOTE in (before.get("notes") or ""):
                notes.insert(0, EXTREME_NOTE)       # the planner reads this: checked off, never normal-calibrated
                if up:
                    extreme.append("#%d %s (%s up)" % (j + 1 - d if j >= d else j + 1, p.name, "/".join(up)))
            rec["notes"] = "; ".join(notes)
            if j >= d:
                if not before["calibrated"]:
                    newly.append("#%d %s, now %d%%" % (j + 1 - d, p.name, _total(rec) or 0))
                elif [x[1] for x in before["stats"]] != [x[1] for x in rec["stats"]]:
                    changed.append("#%d %s %s -> %s" % (j + 1 - d, p.name, "%d%%" % (_total(before) or 0),
                                                        "%d%%" % (_total(rec) or 0)))
            out[j] = rec
            self.log.step("check", "short list place %d is #%d%s: %s" % (
                i + 1, j + 1, "" if j < d else " (scan #%d's #%d)" % (sid, j + 1 - d), p.summary()))
        db = self.run.db
        new_id = db.add_whole_scan(own, "Locked", self.plan_scan.get("sort") or "Acquisition Order", out,
                                   "complete", "")
        cal = sum(1 for r in out if r["calibrated"])
        parts = ["%d calibrated piece%s read" % (n, "" if n == 1 else "s")]
        parts.append("%d changed since scan #%d%s" % (len(changed), sid, (" (%s)" % ", ".join(changed)) if changed
                                                       else ""))
        parts.append("%d newly calibrated%s" % (len(newly), (" (%s)" % ", ".join(newly)) if newly else ""))
        if extreme:
            parts.append("%d Extreme calibrated since (%s)" % (len(extreme), ", ".join(extreme)))
        if d:
            parts.append("%d new piece%s read at the top" % (d, "" if d == 1 else "s"))
        if unsure:
            parts.append("NOT updated, because %d look exactly like another piece: %s (a full scan sorts these "
                         "out)" % (len(unsure), "; ".join(unsure)))
        text = "%s. Saved as scan #%d (%d pieces, %d calibrated); the planner and the Upgrade queue use it" % (
            "; ".join(parts), new_id, own, cal)
        db.finish_scan(new_id, "complete", "quick re-scan of scan #%d: %s" % (sid, text))
        self.log.step("info", text)
        return Refreshed(new_id, own, text, changed + newly)