"""Find a planned piece through the Storeroom's own filter. Walking the whole Locked list one screen at a
time is slow with a thousand-plus pieces, so the filter narrows it first: weapon type, calibrated or not,
Locked, the 3-piece set, and the region (slot).

How the filter works (mapped from a screen recording): the diamond at the bottom left opens a list of weapon types
(All, HG, SMG, RF, AR, MG, SG, Blade); picking one opens the Filter popup. The popup's options sit in
sections (Attribute, Rarity, Calibrate, Type, Equip Status, Lock Status, Combination, Region), 5 buttons a
row, and scroll inside the popup. A chosen option is dark blue. Reset puts every section back to All;
Confirm applies the choice and the list shows only the matching pieces, still in Acquisition Order.

How a piece is found:
  1. At the start the list must be the scan's (Locked only); its count tells how many pieces were locked
     since the scan (d; they are the newest, so they sit first in any filtered list too).
  2. For the target, the filter is set to: its weapon type, Adjusted or Not Calibrated (its state now),
     Locked, its set (not for muzzles) and its region. An option the popup doesn't show (or OCR can't read
     cleanly) is left out, which only makes the list longer; what was applied is logged.
  3. The scan says which of its pieces pass that filter; if the target is the k-th of them, it is now at
     place k..k+d of the short list. Those places are read, and the piece there must be the planned one
     (weapon, name, slot, set, stats, base levels). Exactly one may match. If none does there, the whole
     short list is read; a single match is taken only where it can't be a piece locked since the scan.
     Look-alikes (same name, stats and base levels) are told apart by their order, and only when the list
     has exactly as many of them as the scan.
  4. When the run ends, the filter is put back to Locked only (weapon type All), so the scan works as before.

Clicks: the diamond, a weapon type (only after its row reads right), Filter options (only a whole button
whose text reads as wanted, re-read just before the click), the popup's mouse wheel, Reset and Confirm;
then Storeroom tiles and Calibrate as before. The popup's X and the filter chip's X are never clicked.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from . import layout as L
from . import screens as SC
from . import storeroom as ST
from .control import SafetyError
from .find import Finder, OPEN_TIMEOUT
from .scan import same_piece
from .textparse import similar, squash


class NotInList(SafetyError):
    """The piece isn't in the filtered list (e.g. it was calibrated by hand, so it left Not Calibrated)."""


WEAPON_TYPES = tuple(name for name, _ in L.FM_ROWS)
CHOSEN_PATCH_DX = (-84, -76)       # where a button's fill shows (left of its text), relative to its center
POPUP_STEP_PX = 230                # aim per scroll of the popup (the view is 443 px tall, a button 51)
POPUP_FIRST_NOTCHES = 3
POPUP_MAX_STEPS = 40
POPUP_SETTLE = 4.0
FP_TEXT_MIN_X = 472                # left of this in column 1 is a section title, not a button


def _norm(text: str) -> str:
    return squash(text)


def is_all(text: str) -> bool:
    """The "All" button (EasyOCR reads it as All, AII, AlI or Al)."""
    return squash(text).replace("i", "l").replace("1", "l") in ("all", "al", "alll")


@dataclass(frozen=True)
class Want:
    """A setting of the Storeroom filter."""
    weapon: str = "All"
    calibrated: Optional[bool] = None
    locked: bool = True
    set_name: Optional[str] = None
    region: Optional[str] = None

    def labels(self) -> List[str]:
        """The popup options to choose, top to bottom."""
        out: List[str] = []
        if self.calibrated is not None:
            out.append("Adjusted" if self.calibrated else "Not Calibrated")
        if self.locked:
            out.append("Locked")
        if self.set_name:
            out.append(self.set_name)
        if self.region:
            out.append(self.region)
        return out

    def describe(self) -> str:
        return "weapon type %s; %s" % (self.weapon, ", ".join(self.labels()) or "nothing else")

    def without(self, label: str) -> "Want":
        if self.calibrated is not None and label == ("Adjusted" if self.calibrated else "Not Calibrated"):
            return replace(self, calibrated=None)
        if label == "Locked":
            return replace(self, locked=False)
        if label == self.set_name:
            return replace(self, set_name=None)
        if label == self.region:
            return replace(self, region=None)
        return self


LOCKED_ONLY = Want()
ALL_PIECES = Want(locked=False)


@dataclass
class Option:
    text: str
    col: int
    cx: int
    cy: int
    chosen: bool
    whole: bool                        # the whole button is inside the scrolling area (it may be clicked)


def is_chosen(img: np.ndarray, cx: int, cy: int) -> bool:
    """A chosen option is filled dark blue (BGR ~99,83,49); the others are light gray (~205,200,201)."""
    x0, x1 = cx + CHOSEN_PATCH_DX[0], cx + CHOSEN_PATCH_DX[1]
    patch = img[cy - 6:cy + 7, x0:x1].reshape(-1, 3).astype(np.float32)
    b, g, r = patch.mean(axis=0)
    return 60 <= b <= 140 and r <= 85 and b - r >= 30


def popup_options(img: np.ndarray, ocr) -> List[Option]:
    """The option buttons the popup shows: text read per button (one or two lines), center, chosen or not.
    Section titles (left-aligned at x ~467) are not buttons and are left out."""
    boxes = ocr.boxes(img, L.FP_VIEW)
    per_col: Dict[int, list] = {}
    for b in boxes:
        cx = (b.x0 + b.x1) / 2.0
        col = min(range(len(L.FP_COL_CX)), key=lambda c: abs(L.FP_COL_CX[c] - cx))
        # button text is centered on its column; section titles start at the popup's left edge (x ~465)
        if abs(L.FP_COL_CX[col] - cx) > 25 or b.x0 < FP_TEXT_MIN_X or not b.text.strip():
            continue
        per_col.setdefault(col, []).append(b)
    out: List[Option] = []
    for col, bs in per_col.items():
        bs.sort(key=lambda b: b.y0)
        groups: List[list] = []
        for b in bs:
            # the two lines of one button touch or overlap; the next button's text is 15+ px further down
            if groups and b.y0 - groups[-1][-1].y1 <= 6 and b.y1 - groups[-1][0].y0 <= 62:
                groups[-1].append(b)
            else:
                groups.append([b])
        for g in groups:
            y0, y1 = min(b.y0 for b in g), max(b.y1 for b in g)
            cy = int(round((y0 + y1) / 2.0))
            cx = L.FP_COL_CX[col]
            whole = (cy - L.FP_BTN_HH >= L.FP_VIEW[1] + 2) and (cy + L.FP_BTN_HH <= L.FP_VIEW[3] - 2)
            out.append(Option(" ".join(b.text.strip() for b in g), col, cx, cy,
                              is_chosen(img, cx, cy) if whole else False, whole))
    out.sort(key=lambda o: (o.cy, o.col))
    return out


def view_diff(a: np.ndarray, b: np.ndarray) -> float:
    x0, y0, x1, y1 = L.FP_VIEW
    return float(np.abs(a[y0:y1, x0:x1].astype(np.int16) - b[y0:y1, x0:x1].astype(np.int16)).mean())


def view_shift(a: np.ndarray, b: np.ndarray) -> Optional[int]:
    """How far the popup's options moved up from shot `a` to shot `b` (px; negative = down), or None."""
    import cv2
    x0, y0, x1, y1 = L.FP_VIEW
    ga = cv2.cvtColor(a[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(b[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    h = ga.shape[0]
    best: Optional[Tuple[float, int]] = None
    for band_top in (int(h * 0.15), int(h * 0.45), int(h * 0.7)):
        band = ga[band_top:band_top + 90]
        if band.shape[0] < 90 or float(band.std()) < 8.0:
            continue
        res = cv2.matchTemplate(gb, band, cv2.TM_CCOEFF_NORMED)
        _, mx, _, loc = cv2.minMaxLoc(res)
        if best is None or mx > best[0]:
            best = (mx, band_top - loc[1])
    if best is None or best[0] < 0.9:
        return None
    return int(best[1])


def records_alike(a: dict, b: dict) -> bool:
    """Two scan records the Storeroom panel can't tell apart (same_piece's test: weapon, name, slot, set,
    stats and base levels)."""
    if (a.get("weapon") or "") != (b.get("weapon") or "") or similar(a["name"], b["name"]) < 0.9:
        return False
    if similar(a["slot"], b["slot"]) < 0.9 or (a.get("set_name") or "") != (b.get("set_name") or ""):
        return False
    if [x[0] for x in a["stats"]] != [x[0] for x in b["stats"]]:
        return False
    unsure = set(a.get("unsure") or []) | set(b.get("unsure") or [])
    return all(x[0] in unsure or x[2] == y[2] for x, y in zip(a["stats"], b["stats"]))


def current_values(rec: dict, linked: Optional[dict]) -> Dict[str, int]:
    """What the piece of scan record `rec` shows now: the app's record of it when the app calibrated it since
    (`linked`, a pieces row), else what the scan read."""
    if linked is not None and linked.get("bases") and linked.get("boosts"):
        import json
        from . import engine as E
        return E.expected_panel(json.loads(linked["bases"]), json.loads(linked["boosts"]))
    return {x[0]: x[1] for x in rec["stats"]}


def open_piece_places(cp, records: Sequence[dict], linked: Dict[int, dict]) -> List[int]:
    """Places of the scan whose piece looks exactly like the one open in the calibration screen (`cp`, a
    readers.CalibPanel): same name, slot and stats, and the same values as it shows now."""
    out = []
    for r in records:
        if similar(cp.name, r["name"]) < 0.9 or similar(cp.slot, r["slot"]) < 0.9:
            continue
        if tuple(cp.stat_names) != tuple(x[0] for x in r["stats"]):
            continue
        if dict(cp.values) == current_values(r, linked.get(int(r["pos"]))):
            out.append(int(r["pos"]))
    return out


@dataclass
class Found:
    panel: ST.StorePanel
    img: np.ndarray
    row: int
    col: int
    top: int
    place: int                          # place in the filtered list (1 = first)
    how: str
    by_hand: bool = False               # found among the Adjusted pieces although the scan read it Not Calibrated


class FilterFinder(Finder):
    """Finds pieces of scan `scan` through the Storeroom filter. `calibrated_now`: scan places the app has
    calibrated since (their state is Adjusted whatever the scan read)."""
    POPUP_MUST_SCROLL = True             # the Storeroom's options are taller than the popup (Growth Data's aren't)

    def __init__(self, run, scan: dict, records: List[dict], calibrated_now: Optional[Set[int]] = None):
        super().__init__(run, scan, records)
        self.calibrated_now: Set[int] = set(calibrated_now or ())
        self.applied: Optional[Want] = None      # what the list is filtered by now (None: not set by the app)
        self.asked: Optional[Want] = None        # what was asked for when `applied` was set
        self.touched = False                     # the app changed the filter
        self.locked_own: Optional[int] = None
        self.list_n: Optional[int] = None        # the game's count of the filtered list
        self.seen: Dict[int, ST.StorePanel] = {}
        self.last: Optional[tuple] = None        # (place, panel, img, row, col, top) of the last piece read
        self.popup_px: Optional[float] = None    # px per wheel notch in the popup
        self.popup_notches = POPUP_FIRST_NOTCHES

    # ---- reading the filtered list ---------------------------------------------------------------------
    def _take(self, p: ST.StorePanel, pos: int, row: int, col: int, img) -> None:
        # the filtered list holds other pieces too: every one is only noted, none has to match anything
        self.reads += 1
        self.seen[pos] = p
        self.panel = p
        self.log.step("check", "filtered list place %d: %s" % (pos, p.summary()))

    def state_of(self, rec: dict) -> bool:
        return bool(rec["calibrated"]) or int(rec["pos"]) in self.calibrated_now

    def want_for(self, rec: dict) -> Want:
        weapon = rec.get("weapon") or ""
        weapon = next((w for w in WEAPON_TYPES if w.lower() == weapon.lower()), "All")
        muzzle = ST.four_stat_slot(rec["slot"])
        if muzzle is None:
            muzzle = len(rec["stats"]) == 4
        return Want(weapon=weapon, calibrated=self.state_of(rec), locked=True,
                    set_name=None if muzzle else (rec.get("set_name") or None), region=rec["slot"] or None)

    def in_group(self, rec: dict, w: Want) -> bool:
        if w.weapon != "All" and (rec.get("weapon") or "").lower() != w.weapon.lower():
            return False
        if w.calibrated is not None and self.state_of(rec) != w.calibrated:
            return False
        if w.set_name and (rec.get("set_name") or "") != w.set_name:
            return False
        if w.region and squash(rec["slot"]) != squash(w.region):
            return False
        return True

    def check_list(self, img) -> int:
        """The Storeroom shows a list in Acquisition Order; returns the game's count of it."""
        own = ST.read_own(img, self.ocr)
        if own is None:
            raise SafetyError("can't read the piece count (Own N/1800) at the top of the list")
        sort = ST.read_sort(img, self.ocr)
        if similar(sort.replace("▼", ""), "Acquisition Order") < 0.8:
            raise SafetyError("the list isn't sorted by Acquisition Order (it reads %r). Pick Acquisition Order, "
                              "then start again" % sort)
        return own[0]

    def begin(self, img) -> Optional[int]:
        """At the start: work out d (pieces locked since the scan) when the list is filtered to Locked only.
        Otherwise the filter isn't touched here: each piece's own filter is set in one go, and how far a
        piece can have moved is taken from that list's count."""
        ok, _ = SC.is_screen(img, self.ocr, SC.FILTER_MENU)
        if ok:
            raise SafetyError("the Storeroom's weapon-type list is open. Close it (click an empty spot), then "
                              "start again")
        then = self.plan_scan.get("own")
        if then is None:
            raise SafetyError("scan #%d didn't read the game's piece count, so its places can't be lined up "
                              "with the list now. Run a new scan" % self.plan_scan["id"])
        chip = ST.read_chip(img, self.ocr)
        locked_only = similar(chip, "Locked") >= 0.8
        own = self.check_list(img) if locked_only else None
        if own is None or own < int(then):
            self.log.step("info", "the Storeroom's filter chip reads %r%s: each piece's filter is set directly "
                          "(one trip to the filter per piece)" % (
                              chip, "" if own is None else " with %d pieces" % own), img=img)
            self.shift = 0
            return None
        self.applied = self.asked = None
        self.locked_own = own
        d = own - int(then)
        self.shift = d
        self.own = own
        self.log.step("info", "Locked list: %d pieces; scan #%d (%s) saw %d, so %s" % (
            own, self.plan_scan["id"], self.plan_scan["started"], then,
            "no piece was locked since" if not d else "%d piece%s were locked since (they come first in any "
            "filtered list)" % (d, "" if d == 1 else "s")), img=img)
        return own

    # ---- the weapon-type list and the popup -------------------------------------------------------------
    def _popup_shot(self):
        """A settled shot of the popup (it zooms in, and its options glide after a wheel turn)."""
        deadline = time.time() + POPUP_SETTLE
        prev = self.ctrl.grab()
        same = 0
        while True:
            self.ctrl.sleep(0.15)
            cur = self.ctrl.grab()
            same = same + 1 if view_diff(prev.img, cur.img) < 1.5 else 0
            if same >= 2:
                ok, ev = SC.is_screen(cur.img, self.ocr, SC.FILTER_POPUP)
                if not ok:
                    raise SafetyError("expected the Filter popup %s" % (ev,))
                return cur
            if time.time() > deadline:
                raise SafetyError("the Filter popup kept moving for %.0f s" % POPUP_SETTLE)
            prev = cur

    def open_popup(self, weapon: str):
        y = dict(L.FM_ROWS)[weapon]
        self.ctrl.click("store_filter", why="open the filter: weapon types")
        self.ctrl.wait_for([SC.FILTER_MENU], OPEN_TIMEOUT, between=[SC.STOREROOM])
        rect = (L.FM_TEXT_X[0], y - 18, L.FM_TEXT_X[1], y + 18)

        def check(img) -> Optional[str]:
            text, _ = self.ocr.line(img, rect)
            ok = is_all(text) if weapon == "All" else _norm(text) == _norm(weapon)
            return None if ok else "that row reads %r, not %r" % (text, weapon)

        self.ctrl.click("filter_type", (L.FM_CLICK_X, y), why="weapon type %s" % weapon, verify=check)
        self.ctrl.wait_for([SC.FILTER_POPUP], OPEN_TIMEOUT, between=[SC.FILTER_MENU, SC.STOREROOM])
        return self._popup_shot()

    def _scroll_popup(self, img, notches: int, why: str) -> Tuple[np.ndarray, Optional[int], bool]:
        """Turn the wheel over the popup's options (negative = down). Returns the settled shot, how far the
        options moved up (None: too far to measure) and whether anything moved at all."""
        self.ctrl.scroll("filter_scroll", notches, why=why, shot=False, pace=(0.02, 0.05))
        g = self._popup_shot()
        moved = view_diff(img, g.img) >= 1.5
        return g.img, (view_shift(img, g.img) if moved else 0), moved

    def popup_to_top(self, img) -> np.ndarray:
        for _ in range(POPUP_MAX_STEPS):
            img2, _, moved = self._scroll_popup(img, 20, "Filter options: back to the top")
            if not moved:
                return img2
            img = img2
        raise SafetyError("the Filter popup's options were still moving after %d wheel turns up" % (
            20 * POPUP_MAX_STEPS))

    def popup_down(self, img) -> Tuple[np.ndarray, bool, int]:
        img2, s, moved = self._scroll_popup(img, -self.popup_notches, "Filter options: further down")
        if moved and s is not None and s > 0 and self.popup_px is None:
            self.popup_px = s / float(self.popup_notches)
            self.popup_notches = max(1, int(POPUP_STEP_PX // max(1.0, self.popup_px)))
            self.log.step("info", "one wheel turn moves the Filter options %d px; turning it %d at a time" % (
                int(round(self.popup_px)), self.popup_notches))
        if moved and s is not None and s > L.FP_VIEW[3] - L.FP_VIEW[1] - 2 * L.FP_BTN_HH - 20:
            raise SafetyError("the Filter options moved %d px in one step, too far to be sure no option was "
                              "skipped" % s)
        if moved and s is not None and s < 0:
            raise SafetyError("the Filter options moved the wrong way (%d px) on a turn down" % s)
        return img2, moved, (s if (moved and s is not None and s > 0) else 0)

    def _choose(self, img, o: Option, label: str) -> np.ndarray:
        rect = (o.cx - L.FP_BTN_HW + 4, o.cy - L.FP_BTN_HH + 2, o.cx + L.FP_BTN_HW - 4, o.cy + L.FP_BTN_HH - 1)

        def check(shot) -> Optional[str]:
            texts = [b.text for b in self.ocr.boxes(shot, rect)]
            joined = " ".join(texts)
            ok = (_norm(joined) == _norm(label)) or (len(_norm(label)) >= 8 and similar(joined, label) >= 0.92)
            if not ok:
                return "the button at (%d, %d) reads %r now" % (o.cx, o.cy, joined)
            return None

        self.ctrl.click("filter_option", (o.cx, o.cy), why="choose %s" % label, verify=check, shot=False,
                        pace=(0.1, 0.2))
        g = self._popup_shot()
        if not is_chosen(g.img, o.cx, o.cy):
            self.log.step("note", "%s didn't show as chosen" % label, img=g.img)
            raise SafetyError("%s didn't turn dark blue (chosen) after the click" % label)
        return g.img

    @staticmethod
    def _match_option(opts: Sequence[Option], label: str) -> List[Option]:
        """Exact squashed match first; on long (8+ char) set/effect names allow a tight >=0.92 match so a
        single-character OCR slip doesn't drop the filter option."""
        hits = [o for o in opts if o.whole and _norm(o.text) == _norm(label)]
        if hits or len(_norm(label)) < 8:
            return hits
        return [o for o in opts if o.whole and similar(o.text, label) >= 0.92]

    def set_options(self, want: Want, img) -> Tuple[Want, List[str]]:
        """Reset, then choose every option of `want` that shows in the popup. Clicks all matching options
        visible on the current view before scrolling, and remembers section scroll offsets within the run
        so subsequent pieces jump straight down without OCR'ing intermediate screens.
        Returns what was applied and the options that couldn't be found (left out)."""
        if not hasattr(self, "_scroll_map"):
            self._scroll_map: Dict[Tuple[str, str], Dict[str, int]] = {}
        smap = self._scroll_map.setdefault((type(self).__name__, want.weapon), {})
        self.ctrl.click("filter_reset", why="Reset: every section back to All")
        f, sid = self.ctrl.wait_for([SC.FILTER_POPUP, SC.STOREROOM, SC.EDITOR, SC.GD_STRIP], OPEN_TIMEOUT)
        if sid.name != SC.FILTER_POPUP:
            # Reset closed the popup (applied right away): open it again
            self.log.step("info", "Reset closed the Filter popup; opening it again", img=f.img)
            img = self.open_popup(want.weapon).img
        else:
            img = self._popup_shot().img
        if self.POPUP_MUST_SCROLL:
            img = self.popup_to_top(img)
        applied = want
        missing: List[str] = []
        done: List[str] = []
        pending = want.labels()
        wrapped = False
        moved_once = False
        scroll_y = 0
        steps = 0
        while pending:
            steps += 1
            if steps > 4 * POPUP_MAX_STEPS:
                raise SafetyError("gave up looking through the Filter options")
            opts = popup_options(img, self.ocr)
            for o in opts:
                if o.whole and o.text.strip():
                    smap.setdefault(_norm(o.text), scroll_y)
            stray = [o for o in opts if o.whole and o.chosen and not is_all(o.text)
                     and _norm(o.text) not in {_norm(x) for x in done}]
            if stray:
                self.log.step("note", "options chosen that shouldn't be: %s" % ", ".join(o.text for o in stray),
                              img=img)
                raise SafetyError("after Reset the Filter popup still has %s chosen" % ", ".join(
                    repr(o.text) for o in stray))
            # click every pending option currently visible on this view before scrolling further
            picked_any = False
            for label in list(pending):
                hits = self._match_option(opts, label)
                if len(hits) > 1:
                    raise SafetyError("the Filter popup shows %d buttons reading %r" % (len(hits), label))
                if hits:
                    smap[_norm(label)] = scroll_y
                    if not hits[0].chosen:
                        img = self._choose(img, hits[0], label)
                    done.append(label)
                    pending.remove(label)
                    picked_any = True
            if picked_any:
                wrapped = False
                continue
            # Fast jump: when every remaining option has a known offset further down, skip intermediate OCR
            if self.popup_px and not wrapped:
                known_ys = [smap.get(_norm(lbl)) for lbl in pending]
                if all(y is not None and y > scroll_y + 160 for y in known_ys):
                    target_y = min(known_ys)  # type: ignore[type-var]
                    jumped = False
                    while target_y - scroll_y > 160:
                        n_jump = max(1, min(12, int((target_y - scroll_y - 40) // max(1.0, self.popup_px))))
                        img2, s, moved = self._scroll_popup(img, -n_jump, "Filter options: jump to %s" % pending[0])
                        if not moved:
                            break
                        img = img2
                        moved_once = True
                        jumped = True
                        scroll_y += s if (s is not None and s > 0) else int(round(n_jump * self.popup_px))
                    if jumped:
                        continue
            img, moved, dy = self.popup_down(img)
            if moved:
                moved_once = True
                scroll_y += dy
                continue
            if not moved_once and self.POPUP_MUST_SCROLL:
                # the options are taller than the popup, so from the top a turn down must move them
                raise SafetyError("the Filter popup's options didn't scroll with the mouse wheel")
            if not wrapped and (moved_once or self.POPUP_MUST_SCROLL):
                img = self.popup_to_top(img)
                scroll_y = 0
                wrapped = True
                continue
            # looked from top to bottom: none of the remaining labels are in the popup
            for label in pending:
                missing.append(label)
                applied = applied.without(label)
                self.log.step("note", "the Filter popup has no option reading %r: left out (the list is longer, "
                              "every piece in it is still checked)" % label, img=img)
            pending.clear()
        return applied, missing

    def apply(self, want: Want) -> int:
        """Set the filter to `want` and confirm. Returns the game's count of the filtered list."""
        self.touched = True
        self.status("setting the filter: %s" % want.describe())
        g = self.open_popup(want.weapon)
        applied, missing = self.set_options(want, g.img)
        self.ctrl.click("filter_confirm", why="Confirm the filter (%s)" % applied.describe())
        f, _ = self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.FILTER_POPUP])
        self._reset_tracking()
        self.seen = {}
        self.last = None
        g = self.settled()
        n = self.check_list(g.img)
        self.applied, self.asked = applied, want
        self.list_n = n
        self.cur_img = g.img
        self.log.step("info", "filter set: %s%s; the list shows %d piece%s" % (
            applied.describe(), (" (left out: %s)" % ", ".join(missing)) if missing else "", n,
            "" if n == 1 else "s"), img=g.img)
        return n

    def restore(self) -> Optional[int]:
        """Back to Locked only (weapon type All). Returns its count (None: not touched)."""
        if not self.touched:
            return None
        n = self.apply(LOCKED_ONLY)
        if self.locked_own is not None and n != self.locked_own:
            self.log.step("note", "the Locked list shows %d pieces now (%d at the start)" % (n, self.locked_own))
        self.applied = self.asked = None
        self.touched = False
        return n

    # ---- finding one piece ------------------------------------------------------------------------------
    def read_place(self, q: int) -> ST.StorePanel:
        if q in self.seen:
            return self.seen[q]
        self.last = (q,) + tuple(self.go_to(q))
        return self.seen[q]

    def find(self, pos: int) -> Found:
        """Select the scan's piece at place `pos` in the (filtered) Storeroom list and check it is that piece.
        A piece the scan read as Not Calibrated that isn't in that list any more is looked for among the Adjusted
        pieces, because the player may have calibrated it by hand since the scan."""
        rec = self.by_pos[pos]
        try:
            return self._find(pos)
        except NotInList as e:
            if self.state_of(rec):
                raise
            self.log.step("info", "#%d %s isn't among the Not Calibrated pieces (%s); calibrated by hand since the "
                          "scan? Looking among the Adjusted pieces" % (pos, rec["name"], e))
            self.calibrated_now.add(pos)
            try:
                f = self._find(pos)
            except NotInList:
                self.calibrated_now.discard(pos)
                raise e
            f.how += " among the Adjusted pieces (calibrated by hand since the scan)"
            f.by_hand = True
            return f

    def _find(self, pos: int) -> Found:
        rec = self.by_pos[pos]
        want = self.want_for(rec)
        if self.asked != want or self.list_n is None:
            self.apply(want)
        w = self.applied
        n = self.list_n or 0
        if n == 0:
            raise NotInList("no piece passes the filter (%s), so #%d %s isn't in the game's list as the scan "
                              "read it. Run a new scan, then try again" % (w.describe(), pos, rec["name"]))
        group = [r for r in sorted(self.by_pos.values(), key=lambda r: int(r["pos"])) if self.in_group(r, w)]
        k = next(i for i, r in enumerate(group, 1) if int(r["pos"]) == pos)
        twins = [r for r in group if records_alike(r, rec)]
        j = next(i for i, r in enumerate(twins, 1) if int(r["pos"]) == pos)
        # pieces locked since come first; pieces calibrated by hand since join an Adjusted list in their place:
        # either way the piece moves down by at most the list's extra pieces
        d = max(self.shift, n - len(group), 0)
        self.log.step("info", "#%d %s is piece %d of the %d the scan read that pass this filter%s; the list "
                      "shows %d, so it should be at place %d%s" % (
                          pos, rec["name"], k, len(group),
                          "" if len(twins) == 1 else " (%d look the same; it is number %d of them)" % (len(twins), j),
                          n, k, "" if not d else "-%d" % (k + d)))

        def matches(qs: Sequence[int], lenient: bool = False) -> List[int]:
            out = []
            for q in qs:
                p = self.read_place(q)
                if same_piece(p, rec, extreme_ok=lenient) is None:
                    out.append(q)
            return out

        lenient = False

        chosen: Optional[int] = None
        how = ""
        if len(twins) == 1:
            # fewer pieces than the scan read: pieces above it may have gone (unlocked), so look higher up too
            lo = max(1, k - max(0, len(group) - n))
            window = list(range(lo, min(n, k + d) + 1))
            m = matches(window)
            if not m and self.state_of(rec):
                m = matches(window, True)           # already read: base levels raised by Extreme Calibration?
                lenient = bool(m)
            if not m and n < len(group) and not self.state_of(rec):
                raise NotInList("the list has %d pieces, %d fewer than the scan read, and #%d isn't at places "
                                "%d-%d" % (n, len(group) - n, pos, window[0], window[-1]) if window else
                                "the list has %d pieces, fewer than the scan read" % n)
            if len(m) == 1:
                chosen, how = m[0], "at place %d, where the scan's order puts it" % m[0]
            elif len(m) > 1:
                raise SafetyError("places %s of the filtered list all look like #%d %s (pieces locked since the "
                                  "scan?). Run a new scan, then try again" % (m, pos, rec["name"]))
        if chosen is None:
            m = matches(range(1, n + 1))
            if not m and len(twins) == 1 and self.state_of(rec):
                m = matches(range(1, n + 1), True)
                lenient = bool(m)
            if len(twins) == 1 and len(m) == 1 and (d == 0 or m[0] > d):
                chosen, how = m[0], "at place %d (read the whole filtered list: %d pieces)" % (m[0], n)
            elif len(twins) > 1 and len(m) == len(twins):
                chosen, how = m[j - 1], "at place %d: number %d of the %d look-alikes, in the scan's order" % (
                    m[j - 1], j, len(twins))
            else:
                raise (NotInList if not m else SafetyError)(
                    "the filtered list (%s; %d pieces) has %d piece%s looking like #%d %s, where the scan had %d%s. "
                    "Run a new scan, then try again" % (
                        w.describe(), n, len(m), "" if len(m) == 1 else "s", pos, rec["name"], len(twins),
                        "" if not (len(m) == 1 and d and m[0] <= d) else
                        " (the one found is among the %d newest, so it may be a piece locked since)" % d))
        if self.last is not None and self.last[0] == chosen and self._last_read() == (self.last[3], self.last[4]):
            p, img, row, col, top = self.last[1:]          # read last and still selected: no second click
        else:
            p, img, row, col, top = self.go_to(chosen)
        if same_piece(p, rec, extreme_ok=lenient) is not None:
            raise SafetyError("place %d changed while it was being selected: %s" % (chosen, p.summary()))
        if lenient:
            how += ", with higher base levels than the scan read (Extreme Calibration since)"
        self.ctrl.park()
        self.ctrl.sleep(0.15)
        img = self.ctrl.grab().img
        return Found(p, img, row, col, top, chosen, how)

    def back_to_storeroom(self) -> None:
        """Leave the calibration screen with its back arrow. The filtered list may have changed (a piece that
        was Not Calibrated isn't any more), so its count is read again and every place is read afresh."""
        self.ctrl.click("calib_back", why="back to the Storeroom")
        self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.CALIB])
        g = self.settled()
        self.list_n = self.check_list(g.img)
        self.seen = {}
        self.last = None
        self._reset_tracking()
        self.cur_img = g.img
        self.log.step("info", "back in the Storeroom; the filtered list shows %d piece%s" % (
            self.list_n, "" if self.list_n == 1 else "s"), img=g.img)