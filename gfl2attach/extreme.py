"""Extreme Calibration automation (Storeroom > attachment > Calibrate > Extreme Calibration).

Follows the Run tab's supervision setting:
  - Hands-free (supervise == 0, default): runs start-to-finish with no F9 prompts (auto-confirms the
    Caution popup after verifying its text and dismisses the completion overlay).
  - Supervised (supervise >= 1): asks F9 before spending Targeting Calibration (gold) chips (and before
    Caution when supervise >= 2).

Flow per queued piece (planner.ExtremeItem):
1. Finds the piece in the Storeroom via FilterFinder (or recognizes it if already open on Calibrate).
2. Opens the piece - landing on Calibrate (first Extreme) or directly on Extreme view (already partially
   Extreme-calibrated, where normal calibration is permanently locked out).
3. Reads each stat row's current base, boost %, and `+` step counter, plus gold chips owned/needed and gold.
4. Clamps planned chips against live values (treating rows with no `- 0 +` stepper as already maxed); if all
   planned stats are already maxed, syncs SQLite and exits. Otherwise presses `+` on the planned stats
   in priority order, verifying the counter after every click.
5. Commits Extreme Calibration -> verifies and confirms Caution -> dismisses any completion overlay -> records
   upgraded bases/boosts to SQLite (`db.add_extreme_calibration()` and `db.save_piece(..., status="extreme")`)
   -> exits via `ext_max_back` or `ext_back`.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from . import layout as L
from . import screens as SC
from . import stats as S
from .control import SafetyError
from .filterfind import LOCKED_ONLY, FilterFinder, open_piece_places
from .find import OPEN_TIMEOUT, same_open_piece
from .textparse import contains_phrase, parse_int, parse_ratio, similar

EXT_STATS_RECT = (1375, 195, 1705, 780)    # right-panel stat labels area (all 3-4 rows)
EXT_COSTS_RECT = (1375, 780, 1865, 995)    # chips & gold have/need area
EXT_PLUS_X = 1837                          # center of the + button (1822..1852)
EXT_COUNT_X = (1776, 1808)                 # centered dark gap clear of both active - (~1766) and hovered + (~1816)
EXT_GOLD_RECT = (1540, 945, 1855, 990)     # fallback rect for gold
EXT_CAUTION_BODY = (540, 360, 1380, 620)   # multi-line Caution popup text area
CHIP_GOLD = 50000
_ONE_FIX = str.maketrans("Il", "11")


@dataclass
class ExtRow:
    stat: str
    base: Optional[int]
    boost: Optional[int]
    count: Optional[int]
    raw: str
    label_y: int = 0
    val_y: int = 0


@dataclass
class ExtScreen:
    name: str
    slot: str
    rows: List[ExtRow]
    chips: Tuple[Optional[int], Optional[int]]
    gold: Tuple[Optional[int], Optional[int]]

    def row_of(self, stat: str) -> Optional[int]:
        for i, r in enumerate(self.rows):
            if r.stat == stat:
                return i
        return None


def _parse_base_boost(text: str, is_pct: bool) -> Tuple[Optional[int], Optional[int]]:
    """Parse '19x 160% -> 24x 200%', '24 200%', or '3.8% 200%' (handles EasyOCR dropping the tiny orange 'x')."""
    left = text.split("►")[0].split(">")[0].split("-")[0]
    m = re.search(r"(\d+(?:\.\d+)?)(?:%\s*[xX×*]?\s*|\s*[xX×*]\s*|\s+)(\d{2,3})\s*%", left)
    if not m:
        return None, None
    b_raw = float(m.group(1))
    base = int(round(b_raw * 10)) if is_pct else int(round(b_raw))
    boost = int(m.group(2))
    if boost not in S.BOOST_VALUES:
        return None, None
    return base, boost


def read_ext_count_raw(img, ocr, vy: int) -> Tuple[Optional[int], str]:
    """Read the step counter between - and +, preferring pure digits and only normalizing lone 'I'/'l' -> '1'."""
    rect = (EXT_COUNT_X[0], vy - 16, EXT_COUNT_X[1], vy + 16)
    last_raw = ""
    for scale, allow in ((3, "0123456789"), (2, "0123456789"), (3, "0123456789Il")):
        t, _ = ocr.line(img, rect, allow=allow, scale=scale)
        last_raw = t.strip()
        fixed = last_raw.translate(_ONE_FIX) if (last_raw and not any(ch.isdigit() for ch in last_raw)) else last_raw
        v = parse_int(fixed)
        if v is not None and 0 <= v <= 20:
            return v, last_raw
    return None, last_raw


def read_ext_count(img, ocr, vy: int) -> Optional[int]:
    return read_ext_count_raw(img, ocr, vy)[0]


def _group_lines(boxes, tol: int = 12) -> List[Tuple[int, str]]:
    """Join OCR boxes on the same horizontal line (e.g. 'Attack' + 'Boost' -> 'Attack Boost')."""
    lines: List[List] = []
    for b in sorted(boxes, key=lambda b: (b.cy, b.x0)):
        if not b.text.strip():
            continue
        if lines and abs(lines[-1][0].cy - b.cy) <= tol:
            lines[-1].append(b)
        else:
            lines.append([b])
    out: List[Tuple[int, str]] = []
    for grp in lines:
        grp.sort(key=lambda b: b.x0)
        cy = int(round(sum(b.cy for b in grp) / len(grp)))
        out.append((cy, " ".join(b.text.strip() for b in grp)))
    return out


def read_extreme(img, ocr) -> ExtScreen:
    name = ocr.line(img, L.CAL_NAME)[0].strip()
    slot = ocr.line(img, L.CAL_SLOT)[0].strip()

    # 1. Find every stat label on the right-hand panel (independent of row pitch)
    label_boxes = ocr.boxes(img, EXT_STATS_RECT)
    found_labels: List[Tuple[int, str]] = []
    seen_stats: set = set()
    for cy, txt in _group_lines(label_boxes):
        st = S.canonical_stat(txt)
        if st is not None and st not in seen_stats:
            seen_stats.add(st)
            found_labels.append((cy, st))

    pitch = int(round((found_labels[-1][0] - found_labels[0][0]) / (len(found_labels) - 1))) \
        if len(found_labels) >= 2 else 95

    rows: List[ExtRow] = []
    for idx, (ly, st) in enumerate(found_labels):
        y_hi = min(780, found_labels[idx + 1][0] - 14) if idx + 1 < len(found_labels) else min(780, ly + max(65, pitch - 10))
        val_boxes = [b for b in ocr.boxes(img, (1375, ly + 14, 1730, y_hi)) if b.text.strip()]
        val_cands = [b for b in val_boxes if re.search(r"[0-9%xX×]", b.text)]
        if val_cands:
            vy = int(round(sum(b.cy for b in val_cands) / len(val_cands)))
            vt = " ".join(b.text.strip() for b in sorted(val_cands, key=lambda b: b.x0))
        else:
            vy = min(765, ly + (37 if pitch < 85 else 46))
            vt, _ = ocr.line(img, (1375, vy - 20, 1715, vy + 20), scale=2)
        base, boost = _parse_base_boost(vt, S.is_percent(st))
        rows.append(ExtRow(st, base, boost, read_ext_count(img, ocr, vy), vt, label_y=ly, val_y=vy))

    # 2. Find the chips (have/need) and gold (have/need) in the bottom-right cost block.
    chips: Tuple[Optional[int], Optional[int]] = (None, None)
    gold: Tuple[Optional[int], Optional[int]] = (None, None)
    cost_boxes = ocr.boxes(img, EXT_COSTS_RECT, allow="0123456789/", scale=2)
    ratios: List[Tuple[int, int, int]] = []
    for cy, txt in _group_lines(cost_boxes, tol=16):
        r = parse_ratio(txt)
        if r is not None:
            ratios.append((cy, r[0], r[1]))
    for cy, have, need in ratios:
        if need >= 10000 or have >= 100000:
            if gold == (None, None):
                gold = (have, need)
        else:
            if chips == (None, None):
                chips = (have, need)
    if gold == (None, None):
        gt, _ = ocr.line(img, EXT_GOLD_RECT, allow="0123456789/", scale=2)
        r = parse_ratio(gt)
        if r is not None and (r[1] >= 10000 or r[0] >= 100000):
            gold = r
    return ExtScreen(name, slot, rows, chips, gold)


def _caution_text(img, ocr) -> str:
    boxes = [b for b in ocr.boxes(img, EXT_CAUTION_BODY) if b.text.strip()]
    return " ".join(txt for _, txt in _group_lines(boxes, tol=16))


def _is_extreme_caution(text: str) -> bool:
    """True when the Caution popup text matches Extreme Calibration's permanent-lock confirmation."""
    return any(
        contains_phrase(text, phrase, 0.72)
        for phrase in ("Extreme", "calibrat", "cannot", "no longer", "proceed", "Targeting")
    )


class ExtremeRunner:
    """Extreme Calibration across queued pieces (hands-free by default when supervise == 0)."""

    def __init__(self, run, scan_id: int, targets: Sequence[dict], max_chips: Optional[int] = None,
                 supervise: int = 0):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.db = run.db
        self.scan_id = int(scan_id)
        self.targets = list(targets)
        self.max_chips = max_chips
        self.supervise = int(supervise)
        self.chips_spent = 0
        self.gold_spent = 0
        self.report: List[str] = []

    def _status(self, note: str) -> None:
        try:
            self.run.on_status({"piece": "Extreme Calibration", "note": note,
                                "rolls_session": self.chips_spent, "gold_session": self.gold_spent})
        except Exception:
            pass

    def _save_extreme_state(self, pos: int, st, after_bases: Dict[str, int], after_boosts: Dict[str, int],
                            chips_used: int, gold_used: int) -> None:
        """Persist upgraded bases/boosts to SQLite and link to the current scan position."""
        if self.db is None:
            return
        pid = self.db.save_piece(st.db_id, st.name, st.slot, st.stats, st.is_muzzle,
                                 after_bases, after_boosts, st.rolls_used, "extreme")
        self.db.link_piece(pid, self.scan_id, pos)
        if chips_used > 0:
            self.db.add_extreme_calibration(self.scan_id, pos, st.name, st.slot,
                                            st.bases or {}, st.boosts or {},
                                            after_bases, after_boosts, chips_used, gold_used, self.log.dir)

    def _state_from_rec(self, pos: int, rec: dict):
        from .runner import PieceState
        stats_t = tuple(x[0] for x in rec["stats"])
        st = PieceState(
            name=rec["name"],
            slot=rec["slot"],
            stats=stats_t,
            is_muzzle=(len(stats_t) == 4),
            bases={x[0]: x[2] for x in rec["stats"] if x[2] is not None},
            boosts={x[0]: x[3] for x in rec["stats"] if x[3] is not None},
        )
        if self.db is not None:
            row = self.db.linked_pieces(self.scan_id).get(pos)
            if row is not None:
                st.db_id = int(row["id"])
                st.rolls_used = int(row.get("rolls_used") or 0)
                if row.get("bases") and row.get("boosts"):
                    st.bases = json.loads(row["bases"])
                    st.boosts = json.loads(row["boosts"])
        return st

    def _extreme_one(self, pos: int, rec: dict, target: dict, already_open: Optional[str] = None,
                     store_panel=None) -> str:
        """Run Extreme Calibration on the currently open piece (`already_open` is `SC.EXTREME` / `SC.EXTREME_MAXED`
        when clicking Calibrate in the Storeroom went straight to Extreme view on an already-partial piece).
        Returns the screen name landed on after exiting (`SC.CALIB` or `SC.STOREROOM`)."""
        from .runner import PlannedStop

        plan_chips: List[Tuple[str, int]] = [(s, int(c)) for s, c in (target.get("chips") or []) if c and int(c) > 0]
        if not plan_chips:
            self.report.append("#%d %s: no gold chips planned, skipped" % (pos, rec["name"]))
            return SC.CALIB if already_open is None else SC.STOREROOM
        if self.max_chips is not None and self.chips_spent >= self.max_chips:
            raise PlannedStop("reached Extreme chip session limit (%d chips)" % self.max_chips)

        if already_open is None:
            f, panel = self.run.read_panel()
            st = self.run.piece_from_panel(panel, place=(self.scan_id, pos))
            if not st.known:
                st.bases = {x[0]: x[2] for x in rec["stats"] if x[2] is not None}
                st.boosts = {x[0]: x[3] for x in rec["stats"] if x[3] is not None}
            if not st.known or any(v < 100 for v in st.boosts.values()):
                raise SafetyError("#%d %s: every stat must be 100%%+ before Extreme Calibration (boosts: %s)" % (
                    pos, panel.name, st.boosts))
            self._status("opening Extreme Calibration on #%d %s" % (pos, panel.name))
            self.ctrl.click("calib_extreme", why="open Extreme Calibration on #%d %s" % (pos, panel.name))
            f, open_sid = self.ctrl.wait_for([SC.EXTREME, SC.EXTREME_MAXED], OPEN_TIMEOUT, between=[SC.CALIB])
            open_name = open_sid.name
        else:
            st = self._state_from_rec(pos, rec)
            open_name = already_open
        self.ctrl.sleep(0.35)
        f = self.ctrl.grab()

        # Already maxed before spending anything: sync the database and leave
        if open_name == SC.EXTREME_MAXED:
            max_bases = {s: S.BASE_LEVELS[s][-1] for s in st.stats}
            max_boosts = {s: 200 for s in st.stats}
            self._save_extreme_state(pos, st, max_bases, max_boosts, 0, 0)
            self.report.append("#%d %s already at maximum (DB synced)" % (pos, st.name))
            self.log.step("info", "#%d %s is already at Stat maximum reached; synced DB and leaving" % (pos, st.name),
                          img=f.img)
            self.ctrl.click("ext_max_back", why="back from already-maxed Extreme view")
            _, back_sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME_MAXED])
            return back_sid.name

        ext = read_extreme(f.img, self.ocr)
        if already_open is not None and similar(ext.name, rec["name"]) < 0.85:
            raise SafetyError("Extreme screen shows %r, expected #%d %r" % (ext.name, pos, rec["name"]))
        row_dbg = ", ".join("%s@%d/%d(c=%s)" % (S.short(r.stat), r.label_y, r.val_y, r.count) for r in ext.rows)
        self.log.step("read", "Extreme view: %s (%s); rows [%s]; chips %s; gold %s" % (
            ext.name, ext.slot, row_dbg or "none", ext.chips, ext.gold), img=f.img)

        sp_bases = (getattr(store_panel, "bases", None) or {}) if store_panel is not None else {}
        sp_boosts = (getattr(store_panel, "boosts", None) or {}) if store_panel is not None else {}

        # Re-check planned chips against the live Extreme screen (and live Storeroom panel).
        # On the Extreme screen, the game hides the `- 0 +` stepper (`row.count is None`) only when a stat
        # has already reached max base + 200%, so any row with `row.count is None` needs 0 chips.
        live_plan: List[Tuple[str, int]] = []
        for stat, want_c in plan_chips:
            idx = ext.row_of(stat)
            if idx is None:
                self._back_to_calib("stat %s not found on Extreme screen (saw: %s)" % (stat, row_dbg or "none"))
            row = ext.rows[idx]
            if row.count is None:
                continue
            live_b = row.base if row.base is not None else sp_bases.get(stat)
            live_k = row.boost if row.boost is not None else sp_boosts.get(stat)
            if live_b is not None and live_k is not None:
                live_need = S.chips_to_max(stat, live_b, live_k)
                if live_need is not None:
                    want_c = min(want_c, live_need)
            if want_c > 0:
                live_plan.append((stat, want_c))

        if not live_plan:
            after_bases: Dict[str, int] = {}
            after_boosts: Dict[str, int] = {}
            for s in st.stats:
                idx = ext.row_of(s)
                r = ext.rows[idx] if idx is not None else None
                if r is not None and r.count is None:
                    after_bases[s] = S.BASE_LEVELS[s][-1]
                    after_boosts[s] = 200
                elif r is not None and r.base is not None and r.boost is not None:
                    after_bases[s] = r.base
                    after_boosts[s] = r.boost
                elif sp_bases.get(s) is not None and sp_boosts.get(s) is not None:
                    after_bases[s] = sp_bases[s]
                    after_boosts[s] = sp_boosts[s]
                else:
                    after_bases[s] = (st.bases or {}).get(s, S.BASE_LEVELS[s][-1])
                    after_boosts[s] = (st.boosts or {}).get(s, 100)
            self._save_extreme_state(pos, st, after_bases, after_boosts, 0, 0)
            self.report.append("#%d %s planned stats already maxed (DB synced)" % (pos, st.name))
            self.log.step("info", "#%d %s planned Extreme stats already maxed; synced DB and leaving" % (pos, st.name),
                          img=f.img)
            self.ctrl.click("ext_back", why="back from Extreme view (planned stats already maxed)")
            _, back_sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME])
            return back_sid.name

        planned_stats = {s for s, _ in live_plan}
        bad_init = [r for r in ext.rows if (r.stat in planned_stats and r.count != 0)
                    or (r.count is not None and r.count != 0)]
        if bad_init:
            self._back_to_calib("initial step counters didn't all read 0 (%s)" % row_dbg)

        total_want = 0
        applied_chips: List[Tuple[str, int]] = []
        for stat, want_c in live_plan:
            if self.max_chips is not None and self.chips_spent + total_want + want_c > self.max_chips:
                want_c = max(0, self.max_chips - (self.chips_spent + total_want))
            if want_c <= 0:
                break
            idx = ext.row_of(stat)
            if idx is None:
                self._back_to_calib("stat %s not found on Extreme screen (saw: %s)" % (stat, row_dbg or "none"))
            row = ext.rows[idx]
            y = row.val_y
            ly = row.label_y
            cur_c = row.count or 0

            def _verify_row(img, want_st=stat, want_ly=ly) -> Optional[str]:
                lbl, _ = self.ocr.line(img, (1375, want_ly - 18, 1705, want_ly + 18))
                return None if S.canonical_stat(lbl) == want_st else "row at y=%d reads %r, not %s" % (
                    want_ly, lbl, want_st)

            for step in range(cur_c + 1, want_c + 1):
                self.ctrl.click("ext_plus", (EXT_PLUS_X, y),
                                why="Extreme +%d/%d on %s" % (step, want_c, S.short(stat)),
                                verify=_verify_row, shot=False, pace=(0.12, 0.20), park=False)
                deadline = time.time() + 2.5
                got, raw_c = read_ext_count_raw(self.ctrl.grab().img, self.ocr, y)
                while got != step and time.time() < deadline:
                    self.ctrl.sleep(0.15)
                    got, raw_c = read_ext_count_raw(self.ctrl.grab().img, self.ocr, y)
                if got != step:
                    self.ctrl.park()
                    self._back_to_calib("after pressing + on %s count reads %s (raw %r), expected %d" % (
                        S.short(stat), got, raw_c, step))
            self.ctrl.park()
            total_want += want_c
            applied_chips.append((stat, want_c))

        if total_want <= 0:
            self._back_to_calib("0 Extreme chips selected")

        f = self.ctrl.grab()
        ext2 = read_extreme(f.img, self.ocr)
        c_have, c_need = ext2.chips
        g_have, g_need = ext2.gold
        if c_need is not None and c_need != total_want:
            self._back_to_calib("chip cost reads %d, expected %d" % (c_need, total_want))
        if c_have is not None and c_have < total_want:
            self._back_to_calib("not enough gold chips (%d of %d)" % (c_have, total_want), exc=PlannedStop)
        need_gold = g_need if g_need is not None else total_want * CHIP_GOLD
        if g_have is not None and g_have < need_gold + self.run.budget.gold_floor:
            self._back_to_calib("gold %s would drop below floor (%s)" % (
                "{:,}".format(g_have), "{:,}".format(self.run.budget.gold_floor)), exc=PlannedStop)

        plan_txt = ", ".join("%s +%d" % (S.short(s), c) for s, c in applied_chips)
        self.log.step("check", "Extreme ready on #%d %s: %s (%d gold chips, %s gold)" % (
            pos, st.name, plan_txt, total_want, "{:,}".format(need_gold)), img=f.img)

        # Respect Run tab supervision mode (0 = Hands-free: no F9 prompts)
        if self.supervise >= 1:
            self.ctrl.wait_go("EXTREME CALIBRATE #%d %s (%s): spend %d gold chips + %s gold?" % (
                pos, st.name, plan_txt, total_want, "{:,}".format(need_gold)))

        self._status("committing Extreme Calibration on #%d %s (%d chips)" % (pos, st.name, total_want))
        self.ctrl.click("ext_commit", why="commit Extreme Calibration (%d chips)" % total_want)
        f, sid = self.ctrl.wait_for([SC.NOTICE, SC.EXTREME_DONE, SC.EXTREME_MAXED], OPEN_TIMEOUT, between=[SC.EXTREME])
        if sid.name == SC.NOTICE:
            ctext = _caution_text(f.img, self.ocr)
            self.log.step("read", "Caution popup before Extreme Calibration: %r" % ctext, img=f.img)
            if not _is_extreme_caution(ctext):
                raise SafetyError("unexpected Caution popup before Extreme Calibration: %r (nothing pressed)" % ctext)
            if self.supervise >= 2:
                self.ctrl.wait_go("Confirm Caution popup (locks normal calibration permanently)?")
            self.ctrl.click("notice_confirm", why="Confirm Extreme Calibration")
            f, sid = self.ctrl.wait_for([SC.EXTREME_DONE, SC.EXTREME_MAXED, SC.EXTREME], 16.0, between=[SC.NOTICE])

        landed_name = sid.name
        if sid.name == SC.EXTREME_DONE:
            self.log.step("read", "Extreme Calibration complete overlay; dismissing", img=f.img)
            self.ctrl.click("ext_dismiss", why="dismiss Extreme Calibration result overlay")
            f, post_sid = self.ctrl.wait_for([SC.EXTREME_MAXED, SC.EXTREME, SC.CALIB], OPEN_TIMEOUT,
                                             between=[SC.EXTREME_DONE])
            landed_name = post_sid.name
        self.ctrl.sleep(0.45)
        f = self.ctrl.grab()

        self.chips_spent += total_want
        self.gold_spent += need_gold

        # Compute accurate post-commit bases & boosts (reading the live screen first, falling back safely)
        applied_map = dict(applied_chips)
        ext_after = read_extreme(f.img, self.ocr) if landed_name in (SC.EXTREME, SC.EXTREME_MAXED) else None
        after_bases: Dict[str, int] = {}
        after_boosts: Dict[str, int] = {}
        for s in st.stats:
            r = None
            if ext_after is not None:
                idx = ext_after.row_of(s)
                r = ext_after.rows[idx] if idx is not None else None
            if landed_name == SC.EXTREME_MAXED or (r is not None and r.count is None):
                after_bases[s] = S.BASE_LEVELS[s][-1]
                after_boosts[s] = 200
            elif r is not None and r.base is not None and r.boost is not None:
                after_bases[s] = r.base
                after_boosts[s] = r.boost
            elif s in applied_map:
                old_b = (st.bases or {}).get(s)
                old_k = (st.boosts or {}).get(s) or 0
                need_full = S.chips_to_max(s, old_b, old_k) if old_b is not None else None
                if need_full is not None and applied_map[s] >= need_full:
                    after_bases[s] = S.BASE_LEVELS[s][-1]
                    after_boosts[s] = 200
                else:
                    after_bases[s] = old_b if old_b is not None else S.BASE_LEVELS[s][-1]
                    after_boosts[s] = min(200, old_k + applied_map[s] * 10)
            elif sp_bases.get(s) is not None and sp_boosts.get(s) is not None:
                after_bases[s] = sp_bases[s]
                after_boosts[s] = sp_boosts[s]
            else:
                after_bases[s] = (st.bases or {}).get(s, S.BASE_LEVELS[s][-1])
                after_boosts[s] = (st.boosts or {}).get(s, 100)

        self._save_extreme_state(pos, st, after_bases, after_boosts, total_want, need_gold)
        self.report.append("#%d %s Extreme calibrated (%s, %d gold chips)" % (pos, st.name, plan_txt, total_want))
        self.log.step("result", "#%d %s Extreme calibrated (%d gold chips, %s gold)" % (
            pos, st.name, total_want, "{:,}".format(need_gold)), img=f.img)

        # Leave the Extreme view (handles both EXTREME_MAXED and partial EXTREME)
        if SC.is_screen(f.img, self.ocr, SC.EXTREME_MAXED)[0]:
            self.ctrl.click("ext_max_back", why="back from maxed Extreme view")
            _, back_sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME_MAXED])
            return back_sid.name
        if SC.is_screen(f.img, self.ocr, SC.EXTREME)[0]:
            self.ctrl.click("ext_back", why="back from Extreme view")
            _, back_sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME])
            return back_sid.name
        if SC.is_screen(f.img, self.ocr, SC.CALIB)[0]:
            return SC.CALIB
        return SC.STOREROOM

    def _back_to_calib(self, why: str, exc=SafetyError) -> None:
        self.log.step("note", "Extreme view: %s; going back without spending chips" % why, img=self.ctrl.grab().img)
        try:
            f = self.ctrl.grab()
            if SC.is_screen(f.img, self.ocr, SC.EXTREME_MAXED)[0]:
                self.ctrl.click("ext_max_back", why="cancel maxed Extreme view")
                self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME_MAXED])
            elif SC.is_screen(f.img, self.ocr, SC.EXTREME)[0]:
                self.ctrl.click("ext_back", why="cancel Extreme view")
                self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME])
        except SafetyError:
            pass
        raise exc(why)

    def run_extreme(self) -> str:
        if self.db is None:
            raise SafetyError("no database")
        scan = self.db.scan(self.scan_id)
        if scan is None:
            raise SafetyError("scan #%d not found" % self.scan_id)
        recs = self.db.scan_pieces(self.scan_id)
        by_pos = {int(r["pos"]): r for r in recs}
        missing = [int(t["pos"]) for t in self.targets if int(t["pos"]) not in by_pos]
        if missing:
            raise SafetyError("scan #%d has no piece at place %s" % (self.scan_id, ", ".join(map(str, missing))))
        linked = self.db.linked_pieces(self.scan_id)
        cal_now = {p for p, row in linked.items()
                   if row.get("boosts") and any(json.loads(row["boosts"]).values())}
        todo = list(self.targets)

        f, sid = self.ctrl.wait_for([SC.STOREROOM, SC.CALIB, SC.EXTREME, SC.EXTREME_MAXED], 6)
        if sid.name == SC.EXTREME:
            self.ctrl.click("ext_back", why="leave Extreme view to verify open piece")
            f, sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME])
        elif sid.name == SC.EXTREME_MAXED:
            self.ctrl.click("ext_max_back", why="leave maxed Extreme view to start run")
            f, sid = self.ctrl.wait_for([SC.CALIB, SC.STOREROOM], OPEN_TIMEOUT, between=[SC.EXTREME_MAXED])

        if sid.name == SC.CALIB:
            f, cp = self.run.read_panel()
            hits = open_piece_places(cp, recs, linked)
            picked = {int(t["pos"]) for t in todo}
            landed = SC.CALIB
            if len(hits) == 1 and hits[0] in picked:
                pos = hits[0]
                t = next(x for x in todo if int(x["pos"]) == pos)
                landed = self._extreme_one(pos, by_pos[pos], t)
                todo = [x for x in todo if int(x["pos"]) != pos]
                if not todo:
                    return "Extreme Calibration finished: %s (%d gold chips, %s gold)" % (
                        "; ".join(self.report), self.chips_spent, "{:,}".format(self.gold_spent))
            if landed == SC.CALIB:
                self.ctrl.click("calib_back", why="back to Storeroom for queued Extreme piece")
                self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.CALIB])

        fd = FilterFinder(self.run, scan, recs, cal_now)
        f = fd.settled()
        fd.begin(f.img)
        try:
            for t in todo:
                pos = int(t["pos"])
                rec = by_pos[pos]
                fd.label = "#%d %s" % (pos, rec["name"])
                self._status("finding #%d %s" % (pos, rec["name"]))
                found = fd.find(pos)
                sp = found.panel
                # Clicking Calibrate on a partially/fully Extreme-calibrated piece opens EXTREME/EXTREME_MAXED
                # directly instead of CALIB, so accept all three target screens.
                self.ctrl.click("store_calibrate",
                                why="open piece %d (%s) for Extreme Calibration" % (found.place, sp.name))
                _, opened = self.ctrl.wait_for([SC.CALIB, SC.EXTREME, SC.EXTREME_MAXED], OPEN_TIMEOUT,
                                               between=[SC.STOREROOM])
                if opened.name == SC.CALIB:
                    f, cp = self.run.read_panel()
                    why = same_open_piece(cp, sp)
                    if why:
                        raise SafetyError("calibration screen mismatch (%s)" % why)
                    landed = self._extreme_one(pos, rec, t, already_open=None, store_panel=sp)
                else:
                    landed = self._extreme_one(pos, rec, t, already_open=opened.name, store_panel=sp)
                if landed == SC.CALIB:
                    fd.back_to_storeroom()
                else:
                    g = fd.settled()
                    fd.list_n = fd.check_list(g.img)
                    fd.asked = fd.applied = None
                    fd.seen = {}
                    fd.last = None
                    fd._reset_tracking()
                    fd.cur_img = g.img
        finally:
            if fd.touched and fd.applied != LOCKED_ONLY:
                try:
                    cur = self.ctrl.grab()
                    if SC.is_screen(cur.img, self.ocr, SC.STOREROOM)[0]:
                        fd.restore()
                except Exception:
                    pass
        return "Extreme Calibration finished: %s (%d gold chips, %s gold)" % (
            "; ".join(self.report) or "nothing done", self.chips_spent, "{:,}".format(self.gold_spent))