"""The runs: watch (no input at all), click test, calibration, Extreme calibration, scans, key evolution,
Storeroom catalog scans, and formation setup.

Every run writes a step log (steplog.StepLog). Every decision is made by engine.py from numbers
read twice the same way; anything that doesn't add up stops the run and leaves the game as it is.
"""
from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import engine as E
from . import layout as L
from . import readers as R
from . import screens as SC
from . import stats as S
from . import storeroom as STORE
from .control import TARGETS, Controller, SafetyError, StopRequested
from .screens import _exact
from .textparse import contains_phrase
from .vision import brightness, checkbox_state, diff

SUPERVISE_NONE = 0        # hands-free
SUPERVISE_DECISIONS = 1   # ask before each Confirm / Restore
SUPERVISE_ALL = 2         # ask before each Start and each Confirm / Restore
SUPERVISE_TEXT = {SUPERVISE_NONE: "hands-free", SUPERVISE_DECISIONS: "ask before each Confirm/Restore",
                  SUPERVISE_ALL: "ask before each Start and Confirm/Restore"}


class PlannedStop(Exception):
    """A limit was reached (budget, halfway checkpoint, session limit). Not an error."""


# the jump buttons beside minus and plus: (rect, the label the game shows on it, the count it sets)
JUMPS = {"popup_to_one": (L.BP_TO_ONE_RECT, "Max", 1), "popup_to_ten": (L.BP_TO_TEN_RECT, "Min", 10)}
STEPS = {"popup_minus": -1, "popup_plus": +1}
COUNT_PACE = (0.15, 0.25)   # pause after a count click before the popup is read again


def next_count_click(now: int, target: int, top: int = 10) -> Tuple[str, int]:
    """The next click toward `target` rolls, and the count it should give: one minus/plus step, or a
    jump to 1 or to `top` when that needs fewer clicks in all (10 -> 1 is one click, 10 -> 3 is three)."""
    if not (1 <= now <= top and 1 <= target <= top) or now == target:
        raise ValueError("count %s -> %s" % (now, target))
    steps = abs(now - target)
    via_one = (1 if now != 1 else 0) + (target - 1)
    via_top = (1 if now != top else 0) + (top - target)
    if steps <= min(via_one, via_top):
        return ("popup_minus", now - 1) if now > target else ("popup_plus", now + 1)
    return ("popup_to_one", 1) if via_one <= via_top else ("popup_to_ten", top)


@dataclass
class PieceState:
    name: str
    slot: str
    stats: Tuple[str, ...]
    is_muzzle: bool
    bases: Optional[Dict[str, int]] = None
    boosts: Optional[Dict[str, int]] = None
    rolls_used: int = 0
    db_id: Optional[int] = None

    @property
    def known(self) -> bool:
        return self.bases is not None and self.boosts is not None

    def describe(self, spec: Optional[E.PieceSpec] = None) -> str:
        if not self.known:
            return "%s (%s): state not known yet" % (self.name, self.slot)
        parts = ", ".join("%s %d%%" % (s, self.boosts[s]) for s in self.stats)
        tot = sum(self.boosts[s] for s in (spec.counted if spec else self.stats))
        return "%s (%s): %s = %d%%, %d rolls by the app" % (self.name, self.slot, parts, tot, self.rolls_used)


def _panel_key(p: R.CalibPanel):
    return (p.name, p.slot, tuple(p.stats), p.crystals, p.crystals_picked, p.material)


def _popup_key(p: R.BatchPopup):
    return (p.count, p.gold, p.cost, p.box_chips, p.box_crystals, p.box_early_stop)


def _is_muzzle(slot: str, stats: Sequence[str]) -> bool:
    """A muzzle-type piece (4 stats, no set: every gun's Muzzle, the Blade's Edge). The slot and the stat
    count must agree; a slot the app hasn't seen yet goes by the stat count."""
    by_slot = STORE.four_stat_slot(slot)
    by_stats = len(stats) == 4
    if by_slot is not None and by_slot != by_stats:
        raise SafetyError("slot %r and %d stats disagree about whether this is a muzzle" % (slot, len(stats)))
    return by_stats


class Runner:
    def __init__(self, ctrl: Controller, settings, log, db=None, on_status: Optional[Callable[[dict], None]] = None):
        self.ctrl = ctrl
        self.ocr = ctrl.ocr
        self.settings = settings
        self.rules: E.Rules = settings.rules
        self.budget: E.Budget = settings.budget
        self.log = log
        self.db = db
        self.on_status = on_status or (lambda d: None)
        self.session_gold = 0
        self.session_rolls = 0
        self.gold_expected: Optional[int] = None
        self._last_view: Optional[R.ResultsView] = None
        self.open_state: Optional[PieceState] = None

    # ---- reading ------------------------------------------------------------------------------
    def _stable(self, screen: str, reader, key, label: str, timeout: float = 8.0, delay: float = 0.3):
        """Read until two screenshots in a row give the same reading with no problems."""
        deadline = time.time() + timeout
        prev, last_probs, last_text = None, [], ""
        while True:
            f = self.ctrl.grab()
            ok, ev = SC.is_screen(f.img, self.ocr, screen)
            if ok:
                val = reader(f.img, self.ocr)
                if not val.problems:
                    k = key(val)
                    if k == prev:
                        return f, val
                    prev = k
                else:
                    prev, last_probs = None, list(val.problems)
                last_text = val.summary()
            else:
                prev, last_text = None, "not on the %s screen" % screen
            if time.time() > deadline:
                raise SafetyError("couldn't get two matching readings of the %s (last: %s%s)" % (
                    label, last_text, ("; problems: " + "; ".join(last_probs)) if last_probs else ""))
            self.ctrl.sleep(delay)

    def read_panel(self, timeout: float = 8.0):
        return self._stable(SC.CALIB, R.read_calibration, _panel_key, "calibration panel", timeout)

    def read_popup(self, timeout: float = 8.0):
        return self._stable(SC.BATCH_POPUP, self._read_popup_img, _popup_key, "Batch popup", timeout, delay=0.2)

    def _read_popup_img(self, img, ocr) -> R.BatchPopup:
        return R.read_batch_popup(img, ocr, self.rules.roll_gold)

    def wait_panel(self, values: Dict[str, int], crystals: int, what: str, timeout: float = 12.0):
        """After Confirm/Restore the panel takes about a second to update; wait for the expected values."""
        deadline = time.time() + timeout
        prev, seen = None, ""
        while True:
            f = self.ctrl.grab()
            ok, _ = SC.is_screen(f.img, self.ocr, SC.CALIB)
            if ok:
                p = R.read_calibration(f.img, self.ocr)
                if not p.problems:
                    seen = p.summary()
                    if p.values == values and p.crystals == crystals:
                        if prev == _panel_key(p):
                            return f, p
                        prev = _panel_key(p)
                    else:
                        prev = None
            if time.time() > deadline:
                exp = ", ".join("%s %s" % (s, S.format_value(s, v)) for s, v in values.items())
                raise SafetyError("after %s the panel should show %s and %s crystals, but it shows: %s" % (
                    what, exp, E.fmt(crystals), seen or "nothing readable"))
            self.ctrl.sleep(0.4)

    # ---- the result list ------------------------------------------------------------------------
    def _settled(self, timeout: float = 3.0):
        """Screenshot once the result list has stopped moving after a scroll."""
        deadline = time.time() + timeout
        prev = self.ctrl.grab()
        while True:
            self.ctrl.sleep(0.25)
            cur = self.ctrl.grab()
            d = diff(prev.img, cur.img, L.RES_LIST)
            if d < 0.8:
                return cur
            if time.time() > deadline:
                self.log.step("note", "the list kept changing for %.0f s (change %.1f); reading it anyway (the "
                              "reads must still agree)" % (timeout, d))
                return cur
            prev = cur

    def read_all_results(self, spec: E.PieceSpec, requested: int) -> List[E.Entry]:
        """Read every entry in one look (batches are at most 3 rolls, which all fit on screen)."""
        f = self._settled()
        view = R.read_results_view(f.img, self.ocr)
        if view.problems:
            raise SafetyError("result list: " + "; ".join(view.problems))
        thumb = R.result_scrollbar(f.img)
        if thumb is not None and thumb[1] - thumb[0] < 600:
            raise SafetyError("the result list is longer than the screen (it has a scrollbar); the app only runs "
                              "batches of up to 3 rolls, which fit on screen. Finish this list by hand")
        seen = view.entries
        n = len(seen)
        if not 1 <= n <= requested:
            raise SafetyError("the list shows %d entr%s for a batch of %d" % (n, "y" if n == 1 else "ies", requested))
        ranks = [e.rank for e in seen]
        if ranks != list(range(1, n + 1)):
            raise SafetyError("the list shows ranks %s, expected 1 to %d" % (ranks, n))
        for e in seen:
            x, y = e.check_xy
            if (e.complete_rows < 2 or e.header_cy - 20 < L.RES_LIST_TOP
                    or not L.RES_LIST_TOP + 14 <= y < L.RES_LIST_BOTTOM - 14):
                raise SafetyError("entry #%d isn't fully on screen" % e.rank)
        below = seen[-1].header_cy + L.RES_ROW2_DY + 25
        stray = [b for b in view.boxes if b.cy > below and b.conf >= 0.2 and b.y1 - b.y0 <= 50]
        if stray:
            raise SafetyError("there is text under entry #%d that doesn't read as an entry: %s" % (
                n, ", ".join(repr(b.text) for b in stray[:4])))
        merger = R.ResultsMerger(len(spec.stats))
        merger.add(view)
        entries = merger.entries()
        if [e.rank for e in entries] != list(range(1, n + 1)):
            missing = sorted(set(range(1, n + 1)) - {e.rank for e in entries})
            raise SafetyError("couldn't read all %d stats of entr%s %s" % (
                len(spec.stats), "y" if len(missing) == 1 else "ies", ", ".join("#%d" % r for r in missing)))
        self._last_view = view
        self.log.step("read", "result list (%d entr%s): %s" % (n, "y" if n == 1 else "ies", _ranks(view)), img=f.img)
        return entries

    def _find_entry(self, rank: int, total: int):
        """Entry `rank`, which must be fully on screen (header, both rows, checkbox); the app never scrolls."""
        f = self._settled()
        view = R.read_results_view(f.img, self.ocr)
        if view.problems:
            raise SafetyError("result list: " + "; ".join(view.problems))
        self._last_view = view
        hit = next((e for e in view.entries if e.rank == rank), None)
        if hit is None:
            raise SafetyError("entry #%d isn't on screen any more (ranks seen: %s)" % (
                rank, [e.rank for e in view.entries]))
        if hit.total != total:
            raise SafetyError("entry #%d shows %d%% now, it read %d%% before" % (rank, hit.total, total))
        x, y = hit.check_xy
        if not (hit.complete_rows == 2 and hit.header_cy - 20 >= L.RES_LIST_TOP
                and L.RES_LIST_TOP + 14 <= y < L.RES_LIST_BOTTOM - 14):
            raise SafetyError("entry #%d isn't fully on screen" % rank)
        return f, view, hit

    def _ticks(self, img, view: R.ResultsView) -> Dict[int, str]:
        out = {}
        for e in view.entries:
            x, y = e.check_xy
            if e.rank is not None and L.RES_LIST_TOP + 14 <= y < L.RES_LIST_BOTTOM - 14:
                out[e.rank] = checkbox_state(img, x, y)
        return out

    def tick_and_confirm(self, entry: E.Entry) -> None:
        f, view, seen = self._find_entry(entry.rank, entry.total_shown)
        ticks = self._ticks(f.img, view)
        others_on = {r: v for r, v in ticks.items() if r != entry.rank and v != "off"}
        if others_on:
            raise SafetyError("other checkboxes aren't plain unchecked before I check anything: %s" % ticks)
        mine = ticks.get(entry.rank)
        if mine not in ("on", "off"):
            raise SafetyError("can't tell whether #%d's checkbox is checked (%s)" % (entry.rank, mine))
        x, y = seen.check_xy
        hy = seen.header_cy
        want_cells = {s: (entry.kept[s], entry.new[s]) for s in entry.new}

        def check(img, tick_state: str) -> Optional[str]:
            e = R.read_entry_at(img, self.ocr, hy)
            if e is None:
                return "can't re-read the entry at y=%d" % hy
            if e.rank not in (entry.rank, None) or e.total != entry.total_shown or e.cells != want_cells:
                return "the entry at y=%d reads #%s %d%% %s, expected #%d %d%% %s" % (
                    hy, e.rank, e.total, e.cells, entry.rank, entry.total_shown, want_cells)
            st = checkbox_state(img, x, y)
            if st != tick_state:
                return "its checkbox is %s, expected %s" % (st, tick_state)
            others = {r: v for r, v in self._ticks(img, view).items() if r != entry.rank and v != "off"}
            if others:
                return "other checkboxes are not unchecked: %s" % others
            return None

        if mine == "on":
            f2 = self.ctrl.grab()
            self.log.step("check", "#%d is already checked by the game" % entry.rank, img=f2.img)
        else:
            self.ctrl.click("results_tick", at=(x, y), why="keep #%d (%d%%)" % (entry.rank, entry.total_shown),
                            verify=lambda img: check(img, "off"))
            deadline = time.time() + 4.0
            while True:
                f2 = self.ctrl.grab()
                if checkbox_state(f2.img, x, y) == "on":
                    break
                if time.time() > deadline:
                    raise SafetyError("the checkbox of #%d didn't turn on" % entry.rank)
                self.ctrl.sleep(0.2)
            self.log.step("check", "#%d is checked" % entry.rank, img=f2.img)
        self.ctrl.click("results_confirm", why="keep #%d" % entry.rank, verify=lambda img: check(img, "on"))
        f, sid = self.ctrl.wait_for([SC.CALIB, SC.REVERT], 20, between=[SC.BATCH_RESULTS])
        if sid.name == SC.REVERT:
            title, _ = self.ocr.line(f.img, L.RV_TITLE)
            if not contains_phrase(title, "Calibration updated", 0.72):
                raise SafetyError("expected 'Calibration updated' popup after Confirm, saw %r" % title)
            self.log.step("read", "the game asks to confirm keeping the roll (Calibration updated)", img=f.img)
            self.ctrl.click("revert_confirm", why="confirm keeping #%d" % entry.rank)
            self.ctrl.wait_for([SC.CALIB], 20, between=[SC.REVERT, SC.BATCH_RESULTS])

    def restore(self) -> None:
        view = self._last_view

        def check(img) -> Optional[str]:
            t = self._ticks(img, view) if view is not None else {}
            bad = {r: v for r, v in t.items() if v not in ("off", "on")}
            return ("can't read the checkboxes: %s" % bad) if bad else None

        self.ctrl.click("results_restore", why="no roll qualifies", verify=check)
        f, sid = self.ctrl.wait_for([SC.CALIB, SC.REVERT], 20, between=[SC.BATCH_RESULTS])
        if sid.name == SC.REVERT:
            title, _ = self.ocr.line(f.img, L.RV_TITLE)
            if not contains_phrase(title, "Revert Calibration", 0.72):
                raise SafetyError("expected 'Revert Calibration' popup after Restore, saw %r" % title)
            self.log.step("read", "the game asks to confirm the Restore (Revert Calibration)", img=f.img)
            self.ctrl.click("revert_confirm", why="confirm the Restore (the piece keeps the stats it had)")
            self.ctrl.wait_for([SC.CALIB], 20, between=[SC.REVERT, SC.BATCH_RESULTS])

    # ---- the Batch popup ------------------------------------------------------------------------
    def cancel_popup(self, why: str) -> None:
        self.ctrl.click("popup_cancel", why=why)
        self.ctrl.wait_for([SC.CALIB], 10, between=[SC.BATCH_POPUP])

    def _popup_check(self, count: int, cost: int, chips: str) -> Callable:
        def check(img) -> Optional[str]:
            p = R.read_batch_popup(img, self.ocr, self.rules.roll_gold)
            if p.problems:
                return "popup unreadable: " + "; ".join(p.problems)
            if (p.count, p.cost, p.box_chips) != (count, cost, chips):
                return "the popup reads %s; expected count %d, cost %s, orange chips %s" % (
                    p.summary(), count, E.fmt(cost), chips)
            return None
        return check

    def _jump_check(self, name: str) -> Callable:
        """A jump button must be where it was mapped (its label reads right) and not grayed out."""
        rect, label, _ = JUMPS[name]

        def check(img) -> Optional[str]:
            t, _ = self.ocr.line(img, rect)
            if not _exact(t, label):
                return "the button reads %r, expected %r" % (t, label)
            if brightness(img, rect) > L.BP_JUMP_ACTIVE_MAX:
                return "the button is grayed out"
            return None
        return check

    def _count_click(self, name: str, pop: R.BatchPopup, why: str, verify: Optional[Callable] = None) -> int:
        """One guarded click on minus, plus or a jump button; returns the count it should give."""
        want = JUMPS[name][2] if name in JUMPS else pop.count + STEPS[name]
        checks = [c for c in (verify, self._jump_check(name) if name in JUMPS else None) if c is not None]

        def check(img) -> Optional[str]:
            for c in checks:
                p = c(img)
                if p:
                    return p
            return None

        self.ctrl.click(name, why=why, verify=check, park=False, pace=COUNT_PACE)
        return want

    def prepare_popup(self, spec: E.PieceSpec, count: int) -> R.BatchPopup:
        f, pop = self.read_popup()
        self.log.step("read", "Batch popup: " + pop.summary(), img=f.img)
        want_chips = "on" if spec.chips_on else "off"
        per_roll = E.roll_gold(spec, self.rules)
        if pop.box_early_stop != "on":
            self.cancel_popup("the early-stop box is unchecked")
            raise SafetyError("check 'Ends ahead of time once Extreme Calibration is possible...' in the Batch "
                              "popup once by hand, then start again")
        if pop.box_chips != want_chips:
            per_now = self.rules.roll_gold + (self.rules.chip_gold * len(spec.stats) if pop.box_chips == "on" else 0)
            verb = "check" if spec.chips_on else "uncheck"
            self.ctrl.click("popup_chips_box", why="%s orange chips (%s piece)" % (verb, spec.mode),
                            verify=self._popup_check(pop.count, pop.count * per_now, pop.box_chips))
            f, pop = self.read_popup()
            self.log.step("read", "Batch popup: " + pop.summary(), img=f.img)
            if pop.box_chips != want_chips or pop.cost != pop.count * per_roll:
                self.cancel_popup("orange chip box didn't %s" % verb)
                raise SafetyError("the orange chip box didn't %s as expected (want %s gold per roll): %s" % (
                    verb, E.fmt(per_roll), pop.summary()))
        for _ in range(12):
            if pop.count == count:
                break
            name, want = next_count_click(pop.count, count)
            self._count_click(name, pop, "set the batch to %d roll%s" % (count, "" if count == 1 else "s"),
                              self._popup_check(pop.count, pop.count * per_roll, want_chips))
            f, pop = self.read_popup()
            if pop.count != want:
                self.cancel_popup("the count didn't change as expected")
                raise SafetyError("after one click on the %s the count reads %s, expected %d" % (
                    TARGETS[name].what, pop.count, want))
        if pop.count != count or pop.cost != count * per_roll:
            self.cancel_popup("count or cost wrong")
            raise SafetyError("the popup reads %s; expected %d rolls for %s" % (pop.summary(), count, E.fmt(count * per_roll)))
        return pop

    # ---- one batch ----------------------------------------------------------------------------
    def one_batch(self, spec: E.PieceSpec, st: PieceState, supervise: int) -> E.Decision:
        f, panel = self.read_panel()
        self._check_same_piece(panel, st)
        if panel.material != (0, 5000) or panel.crystals_picked:
            raise SafetyError("Material Selection shows %s%s; it must read 0/5000 (nothing picked by hand)" % (
                panel.material, " and %d crystals are picked" % panel.crystals_picked if panel.crystals_picked else ""))
        crystals_before = panel.crystals
        count = E.next_batch_count(spec, st.rolls_used)
        if count <= 0:
            raise SafetyError("no rolls left under the cap")
        self.ctrl.click("batch_button", why="open the Batch popup for %d roll%s" % (count, "" if count == 1 else "s"))
        self.ctrl.wait_for([SC.BATCH_POPUP], 10, between=[SC.CALIB])
        pop = self.prepare_popup(spec, count)
        per_roll = E.roll_gold(spec, self.rules)
        if self.gold_expected is not None and pop.gold != self.gold_expected:
            self.cancel_popup("gold doesn't match")
            raise SafetyError("gold reads %s, but it should be %s after the last batch" % (
                E.fmt(pop.gold), E.fmt(self.gold_expected)))
        problem = E.budget_problem(self.budget, pop.gold, crystals_before, count, per_roll,
                                   self.rules.crystals_per_roll, self.session_gold, self.session_rolls)
        if problem:
            self.cancel_popup("budget limit")
            raise PlannedStop(problem)
        if supervise >= SUPERVISE_ALL:
            self.ctrl.wait_go("Start a batch of %d on %s (%s gold)?" % (count, st.name, E.fmt(count * per_roll)))
        gold_before = pop.gold
        self.ctrl.click("popup_start", why="%d rolls, %s gold" % (count, E.fmt(count * per_roll)),
                        verify=self._popup_check(count, count * per_roll, "on" if spec.chips_on else "off"))
        self.ctrl.wait_for([SC.BATCH_RESULTS], 120, between=[SC.BATCH_POPUP, SC.BATCH_RUNNING, SC.CALIB])
        entries = self.read_all_results(spec, count)
        made = len(entries)
        self.session_gold += made * per_roll
        self.session_rolls += made
        st.rolls_used += made
        self.gold_expected = gold_before - made * per_roll
        self._status(spec, st, "%d roll%s made" % (made, "" if made == 1 else "s"))
        kept_now = dict(entries[0].kept)
        probs = E.check_results(spec, entries, count, expected_kept=st.boosts if st.known else None)
        if not st.known and not probs:
            bases, bp = E.derive_bases(panel.values, kept_now)
            probs += bp
            if not bp:
                st.bases, st.boosts = bases, kept_now
                self.log.step("info", "learned the piece's state: base %s, %s" % (
                    ", ".join("%s %s" % (s, S.format_value(s, bases[s])) for s in st.stats),
                    "never calibrated (nothing kept yet)" if E.is_fresh(spec, kept_now) else
                    "kept " + ", ".join("%s %d%%" % (s, kept_now[s]) for s in st.stats)))
        if probs:
            self.log.entries("?", st.name, entries)
            raise SafetyError("the result list doesn't add up: " + "; ".join(probs))
        d = E.choose(spec, st.boosts, [e.as_roll() for e in entries])
        self.log.entries("%d" % (self.session_rolls,), st.name, entries)
        self.log.step("decide", d.reason, rolls=[(e.rank, e.total_shown, e.new) for e in entries],
                      candidates=list(d.candidates))
        if supervise >= SUPERVISE_DECISIONS:
            now = "/".join("%d" % st.boosts[s] for s in st.stats)
            names = "/".join(S.short(s) for s in st.stats)
            if d.keep is not None:
                pick = "/".join("%d" % d.keep.new[s] for s in st.stats)
                self.ctrl.wait_go("Decision: check #%d (%s %s) and Confirm, replacing %s. Why: %s." % (
                    d.keep.rank, names, pick, now, d.reason))
            else:
                self.ctrl.wait_go("Decision: Restore, keeping %s %s. Why: %s." % (names, now, d.reason))
        if d.keep is not None:
            chosen = next(e for e in entries if e.rank == d.keep.rank)
            self.tick_and_confirm(chosen)
            new_boosts = dict(chosen.new)
            what = "Confirm"
        else:
            self.restore()
            new_boosts = dict(st.boosts)
            what = "Restore"
        kept_before = dict(st.boosts)
        f, p = self.wait_panel(E.expected_panel(st.bases, new_boosts),
                               crystals_before - made * self.rules.crystals_per_roll, what)
        st.boosts = new_boosts
        self.log.step("check", "panel after %s: %s" % (what, p.summary()), img=f.img)
        if self.db is not None:
            status = "done" if E.is_done(spec, st.boosts) else ("capped" if st.rolls_used >= spec.cap_rolls else "working")
            st.db_id = self.db.save_piece(st.db_id, st.name, st.slot, st.stats, st.is_muzzle, st.bases, st.boosts,
                                          st.rolls_used, status)
            self.db.add_batch(st.db_id, count, entries, gold_before, crystals_before, kept_before, d, st.boosts,
                              self.log.dir)
        self._status(spec, st)
        return d

    def _check_same_piece(self, panel: R.CalibPanel, st: PieceState) -> None:
        if (panel.name, panel.slot, panel.stat_names) != (st.name, st.slot, st.stats):
            raise SafetyError("the open piece changed: %s (%s) %s" % (panel.name, panel.slot, panel.stat_names))
        if st.known:
            exp = E.expected_panel(st.bases, st.boosts)
            if panel.values != exp:
                raise SafetyError("the panel shows %s, but this piece should show %s" % (
                    panel.values, exp))

    def _status(self, spec: E.PieceSpec, st: PieceState, note: str = "") -> None:
        d = {"piece": st.describe(spec), "rolls_session": self.session_rolls,
             "gold_session": self.session_gold, "note": note}
        if st.known:
            d["total"] = E.score(spec, st.boosts)
            d["eligible"] = E.eligible(spec, st.boosts)
            d["stop"] = spec.stop_total
        try:
            self.on_status(d)
        except Exception:
            pass

    # ---- runs -------------------------------------------------------------------------------------
    def _begin(self, title: str, use_input: bool) -> None:
        self.log.step("start", title)
        self.ctrl.start_watchdog(corners=use_input)
        if use_input:
            self.ctrl.ensure_foreground()
            self.ctrl.settle_mouse()

    def _finish(self, outcome: str, img=None) -> str:
        self.ctrl.stop_watchdog()
        self.log.step("result", outcome, img=img)
        return outcome

    def piece_from_panel(self, panel: R.CalibPanel, place: Optional[Tuple[int, int]] = None) -> PieceState:
        st = PieceState(panel.name, panel.slot, panel.stat_names, _is_muzzle(panel.slot, panel.stat_names))
        if self.db is not None:
            row = self.db.find_piece(panel.name, panel.slot, panel.stat_names, panel.values, place)
            if row is not None:
                st.bases = json.loads(row["bases"])
                st.boosts = json.loads(row["boosts"])
                st.rolls_used = int(row["rolls_used"])
                st.db_id = int(row["id"])
        return st

    def _store_record(self, sp, is_muz: bool, spec: E.PieceSpec, status: str, scan_id: int, pos: int) -> int:
        """Save what the Storeroom panel shows of a piece (bases and kept boosts from its bars) as the app's
        record of it, linked to its scan place, so the planner and the next run use it."""
        row = self.db.find_piece(sp.name, sp.slot, list(sp.stat_names), sp.values, (scan_id, pos))
        pid = int(row["id"]) if row is not None else None
        rolls = int(row["rolls_used"]) if row is not None else 0
        pid = self.db.save_piece(pid, sp.name, sp.slot, list(sp.stat_names), is_muz, sp.bases, sp.boosts, rolls,
                                 status, mode=spec.mode)
        self.db.link_piece(pid, scan_id, pos)
        return pid

    def _spec(self, st: "PieceState", mode: str, useless: Optional[str]) -> E.PieceSpec:
        try:
            return E.make_spec(st.stats, st.is_muzzle, mode, useless if mode == E.MODE_USELESS else None,
                               rules=self.rules)
        except ValueError as e:
            raise SafetyError("can't plan %s as a %s piece: %s" % (st.name, mode, e))

    def _calibrate_open(self, supervise: int, max_batches: Optional[int] = None,
                        place: Optional[Tuple[int, int]] = None, mode: str = E.MODE_CARRY,
                        useless: Optional[str] = None) -> Tuple[str, str, PieceState]:
        """Batch the piece open in the calibration screen until its stop total, its roll cap or `max_batches`."""
        self.open_state = None
        f, panel = self.read_panel()
        st = self.piece_from_panel(panel, place)
        self.open_state = st
        spec = self._spec(st, mode, useless)
        self.log.step("info", "piece: %s; %s; %s" % (panel.summary(), spec.describe(),
                                                     "state from the database" if st.known else
                                                     "state unknown: learned from the first batch's results"), img=f.img)
        self._status(spec, st)
        n = 0
        while True:
            if spec.mode == E.MODE_SUPPORT:         # one orange roll, kept; never rerolled
                if st.known and E.is_done(spec, st.boosts):
                    return "done", "%s: %s" % ("support piece kept its one orange roll" if n else
                                               "support piece was already calibrated, not rerolled",
                                               st.describe(spec)), st
                if n >= 1:
                    return "done", "support piece rolled once: %s" % st.describe(spec), st
                self.one_batch(spec, st, supervise)
                n += 1
                continue
            if st.known and E.is_done(spec, st.boosts):
                return "done", "done: %s (stop %d%%)" % (st.describe(spec), spec.stop_total), st
            if st.rolls_used >= spec.cap_rolls:
                return "capped", "roll cap reached (%d): %s" % (spec.cap_rolls, st.describe(spec)), st
            if max_batches is not None and n >= max_batches:
                return "batches", "did %d batch%s as asked: %s" % (n, "" if n == 1 else "es", st.describe(spec)), st
            self.one_batch(spec, st, supervise)
            n += 1

    def calibrate(self, supervise: int, max_batches: Optional[int] = None) -> str:
        """Batch the open piece until its stop total, its roll cap, a limit, or a problem."""
        try:
            self._begin("calibrate the open piece (%s)" % SUPERVISE_TEXT[supervise], True)
            self.ctrl.wait_for([SC.CALIB], 6)
            how, text, _ = self._calibrate_open(supervise, max_batches)
            return self._finish(text + (". Gold chips are a separate step." if how == "done" else ""))
        except PlannedStop as e:
            return self._finish("stopped at a limit: %s" % e)
        except StopRequested as e:
            return self._finish("stopped by you: %s" % e)
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s" % e, self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s" % (type(e).__name__, e), self._last_screen())

    def _last_screen(self):
        try:
            return self.ctrl.desk.grab().img
        except Exception:
            return None

    def click_test(self) -> str:
        """Open the Batch popup, read it, nudge the count down and up, press Cancel. Spends nothing."""
        try:
            self._begin("click test (opens the Batch popup and cancels it; spends nothing)", True)
            self.ctrl.wait_for([SC.CALIB], 6)
            f, panel = self.read_panel()
            self.log.step("read", "panel: " + panel.summary(), img=f.img)
            self.ctrl.click("batch_button", why="click test")
            self.ctrl.wait_for([SC.BATCH_POPUP], 10, between=[SC.CALIB])
            f, pop = self.read_popup()
            self.log.step("read", "Batch popup: " + pop.summary(), img=f.img)
            per = self.rules.roll_gold if pop.box_chips == "off" else None
            order = ["popup_minus", "popup_plus"] if pop.count > 1 else ["popup_plus", "popup_minus"]
            order += ["popup_to_one", "popup_to_ten"] if pop.count > 1 else ["popup_to_ten", "popup_to_one"]
            for name in order:
                want = JUMPS[name][2] if name in JUMPS else pop.count + STEPS[name]
                self._count_click(name, pop, "click test: count %d -> %d" % (pop.count, want))
                f, pop = self.read_popup()
                self.log.step("read", "Batch popup: " + pop.summary(), img=f.img)
                if pop.count != want:
                    raise SafetyError("count reads %s after %s, expected %d" % (pop.count, name, want))
                if per is not None and pop.cost != pop.count * per:
                    raise SafetyError("cost %s doesn't match %d rolls" % (E.fmt(pop.cost), pop.count))
            self.cancel_popup("click test done")
            f, panel2 = self.read_panel()
            if _panel_key(panel2) != _panel_key(panel):
                raise SafetyError("the panel changed during the click test: %s" % panel2.summary())
            notes = []
            if pop.box_chips != "off":
                notes.append("orange chip box is CHECKED (carry pieces need it unchecked; the app unchecks it)")
            if pop.box_early_stop != "on":
                notes.append("early-stop box is unchecked (check it once by hand)")
            return self._finish("click test passed (%d clicks). %s" % (self.ctrl.clicks, " ".join(notes)), f.img)
        except StopRequested as e:
            return self._finish("stopped by you: %s" % e)
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s" % e, self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s" % (type(e).__name__, e), self._last_screen())

    # ---- Storeroom scan ---------------------------------------------------------------------------
    def scan_storeroom(self, limit: Optional[int] = None, resume: bool = False, new_only: bool = False) -> str:
        """Read locked attachments in the Storeroom (full scan, continue, or new-only stopping after
        4 consecutive matches to the previous scan)."""
        from .scan import ListChanged, StoreScan
        sc = StoreScan(self, limit, resume, new_only=new_only)

        def saved() -> str:
            if new_only:
                return "previous scan left untouched"
            if not sc.m:
                return "nothing saved"
            return ("%d pieces read and saved. Press Scan and pick Continue to carry on from there" % sc.m
                    if self.db is not None else "%d pieces read" % sc.m)

        try:
            mode_txt = (
                "scan NEW locked attachments only (read only: stops after 4 consecutive matches to the database)"
                if new_only else
                "scan the locked attachments in the Storeroom (read only: clicks tiles and turns the mouse "
                "wheel over the list, nothing else)%s%s" % (
                    "; continuing the last scan" if resume else "",
                    "" if limit is None else "; stop after %d pieces" % limit)
            )
            self._begin(mode_txt, True)
            res = sc.run_scan()
            head = "new-only scan complete" if (new_only and res.complete) else (
                "scan complete" if res.complete else "scan finished, NOT complete")
            return self._finish("%s: %s" % (head, res.text), self._last_screen())
        except StopRequested as e:
            sc.abandon("stopped by you: %s" % e)
            return self._finish("stopped by you: %s; %s" % (e, saved()))
        except ListChanged as e:
            sc.abandon(str(e), "mismatch")
            return self._finish("STOPPED, needs a look: %s. This scan can't be continued: press Scan and pick Start "
                                "over" % e, self._last_screen())
        except SafetyError as e:
            sc.abandon(str(e))
            return self._finish("STOPPED, needs a look: %s; %s" % (e, saved()), self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            sc.abandon("%s: %s" % (type(e).__name__, e))
            return self._finish("STOPPED, unexpected problem: %s: %s; %s" % (type(e).__name__, e, saved()),
                                self._last_screen())

    # ---- key scan (keyscan.py) -----------------------------------------------------------------------
    def scan_keys(self, only_kind: Optional[str] = None) -> str:
        """Read keys in the Storeroom's key list (all sections, or one section merged into the latest scan)."""
        from . import keys as K
        from .keyscan import KeyScan, KeysChanged
        base_scan = self.db.latest_key_scan() if (only_kind and self.db is not None) else None
        base_keys = self.db.keys(base_scan["id"]) if (base_scan is not None and self.db is not None) else []
        if only_kind and not base_keys:
            raise SafetyError("no previous key scan to merge %s into: run All sections first" % K.SHORT.get(only_kind, only_kind))
        sc = KeyScan(self, only_kind=only_kind, base_scan=base_scan, base_keys=base_keys)
        label = ("scan %s keys only" % K.SHORT[only_kind]) if only_kind else "scan all keys"
        try:
            self._begin("%s in the Storeroom (read only: clicks tiles and turns the mouse wheel over "
                        "the list, nothing else)" % label, True)
            res = sc.run_scan()
            head = "key scan complete" if res.complete else "key scan finished, NOT complete"
            return self._finish("%s: %s" % (head, res.text), self._last_screen())
        except StopRequested as e:
            sc.abandon("stopped by you: %s" % e)
            return self._finish("stopped by you: %s; %d keys saved" % (e, sc.m))
        except KeysChanged as e:
            sc.abandon(str(e), "mismatch")
            return self._finish("STOPPED, needs a look: %s. Press Scan keys to start over" % e, self._last_screen())
        except SafetyError as e:
            sc.abandon(str(e))
            return self._finish("STOPPED, needs a look: %s; %d keys saved (press Scan keys to start over)" % (
                e, sc.m), self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            sc.abandon("%s: %s" % (type(e).__name__, e))
            return self._finish("STOPPED, unexpected problem: %s: %s; %d keys saved" % (type(e).__name__, e, sc.m),
                                self._last_screen())

    # ---- Storeroom catalog scan (catalog.py) ------------------------------------------------------
    def scan_catalog(self, tabs: Optional[Sequence[int]] = None, skip_weapon_fodder: bool = True,
                     merge_existing: bool = True) -> str:
        """Read-only scan of selected Storeroom resource/weapon/box/component/ingredient tab(s)."""
        from .catalog import CatalogScan, DEFAULT_TABS, TAB_NAMES
        picked = list(tabs) if tabs else list(DEFAULT_TABS)
        sc = CatalogScan(self, tabs=picked, skip_weapon_fodder=skip_weapon_fodder,
                         merge_existing=merge_existing)
        try:
            self._begin("scan Storeroom catalog (read only: tab%s %s)" % (
                "" if len(picked) == 1 else "s",
                ", ".join("%d %s" % (t, TAB_NAMES.get(t, "?")) for t in picked)), True)
            text = sc.run_scan()
            return self._finish(text, self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you: %s; %d entries saved to %s" % (
                e, len(sc.items), sc.md_path or "catalog"))
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s; %d entries saved" % (e, len(sc.items)),
                                self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s; %d entries saved" % (
                type(e).__name__, e, len(sc.items)), self._last_screen())

    # ---- key Evolution ----------------------------------------------------------------------------
    def evolve_keys(self, items, supervise: int, reserve) -> str:
        """Evolve the queued key stats (keyevolve.KeyEvolver). Starts on the Storeroom's key list."""
        from .keyevolve import KeyEvolver, NotEnough
        ev = None
        try:
            self._begin("evolve %d key%s (%s; unlocks planned Unknown rows and evolves wanted stats to 5.0%%)" % (
                len(items), "" if len(items) == 1 else "s",
                "ask before each Build" if supervise >= SUPERVISE_DECISIONS else "hands-free"), True)
            if self.db is None:
                raise SafetyError("no database")
            sc = self.db.latest_key_scan()
            if sc is None:
                raise SafetyError("no key scan yet: run Scan keys first")
            records = {int(r["pos"]): r for r in self.db.keys(sc["id"])}
            ev = KeyEvolver(self, items, sc["id"], records, supervise, reserve)
            text = ev.run_evolve()
            return self._finish("key evolution done: %s" % text, self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you: %s; %s" % (e, ev.summary() if ev else "nothing evolved"))
        except (NotEnough, PlannedStop) as e:
            return self._finish("stopped: %s; %s" % (e, ev.summary() if ev else "nothing evolved"), self._last_screen())
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s; %s" % (e, ev.summary() if ev else "nothing evolved"),
                                self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s; %s" % (
                type(e).__name__, e, ev.summary() if ev else "nothing evolved"), self._last_screen())

    # ---- Extreme Calibration (extreme.py) ---------------------------------------------------------
    def extreme_calibrate_pieces(self, scan_id: int, targets: Sequence[dict],
                                 max_chips: Optional[int] = None,
                                 supervise: int = SUPERVISE_NONE) -> str:
        """Extreme Calibration on queued pieces (extreme.ExtremeRunner; hands-free when supervise == 0)."""
        from .extreme import ExtremeRunner
        try:
            self._begin("Extreme Calibration (%s) on %d piece%s from scan #%d: %s" % (
                SUPERVISE_TEXT.get(supervise, "hands-free"),
                len(targets), "" if len(targets) == 1 else "s", scan_id,
                ", ".join("#%d %s" % (t["pos"], t.get("label") or t.get("name") or "") for t in targets)), True)
            er = ExtremeRunner(self, scan_id, targets, max_chips=max_chips, supervise=supervise)
            text = er.run_extreme()
            return self._finish(text, self._last_screen())
        except PlannedStop as e:
            return self._finish("stopped at a limit: %s" % e, self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you: %s" % e)
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s" % e, self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s" % (type(e).__name__, e), self._last_screen())

    # ---- formation presets (single or batch) ------------------------------------------------------
    def setup_formation(self, formation: str, preset: int, dolls, mode: str, supervise: int, gear=None,
                        skip_dolls: bool = False) -> str:
        """Put a planner formation's dolls into a game preset in slot order (formation.FormationRun). Starts on
        any preset's screen (Formation > a preset). mode "check" only reads and reports."""
        from .formation import FormationRun
        try:
            self._begin("formation %s -> preset %d: %s (%s)" % (
                formation, preset, "check only (reads, changes nothing)" if mode == "check"
                else "set the dolls and their order, then save" if mode == "dolls"
                else "dolls, weapons, attachments, keys, Growth Data and Fire Control, then save",
                ", ".join(d for d in dolls if d)), True)
            fr = FormationRun(self, formation, preset, dolls, mode, supervise, gear, skip_dolls=skip_dolls)
            text = fr.go()
            return self._finish(text, self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you: %s" % e)
        except PlannedStop as e:
            return self._finish("stopped: %s" % e, self._last_screen())
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s" % e, self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s" % (type(e).__name__, e), self._last_screen())

    def setup_formations_batch(self, items: Sequence[dict], supervise: int) -> str:
        """Sync several formations to their saved game presets in one run (starts on any preset screen)."""
        from .formation import FormationRun
        done: List[str] = []
        where = ""
        try:
            summary = ", ".join("%s -> P%d" % (it["formation"], it["preset"]) for it in items)
            self._begin("sync %d preset%s: %s" % (len(items), "" if len(items) == 1 else "s", summary), True)
            for idx, it in enumerate(items, 1):
                where = "%s (preset %d, %d of %d)" % (it["formation"], it["preset"], idx, len(items))
                self.log.step("info", "=== [%d/%d] %s -> preset %d ===" % (
                    idx, len(items), it["formation"], it["preset"]))
                fr = FormationRun(self, it["formation"], it["preset"], it["dolls"], it["mode"],
                                  supervise, it.get("gear"), skip_dolls=bool(it.get("skip_dolls")))
                done.append(fr.go())
            return self._finish("synced %d preset%s: %s" % (len(done), "" if len(done) == 1 else "s",
                                                            " | ".join(done)), self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you on %s: %s. Done before that: %s" % (
                where or "start", e, " | ".join(done) or "none"))
        except PlannedStop as e:
            return self._finish("stopped on %s: %s. Done before that: %s" % (
                where or "start", e, " | ".join(done) or "none"), self._last_screen())
        except SafetyError as e:
            return self._finish("STOPPED on %s, needs a look: %s. Done before that: %s" % (
                where or "start", e, " | ".join(done) or "none"), self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED on %s, unexpected problem: %s: %s. Done before that: %s" % (
                where or "start", type(e).__name__, e, " | ".join(done) or "none"), self._last_screen())

    # ---- quick re-scan of the calibrated pieces ------------------------------------------------------
    def rescan_calibrated(self) -> str:
        """Read the calibrated pieces again (the Storeroom filter's Adjusted + Locked list) and save a new scan
        from the latest full one with what the game shows now (rescan.Refresh). Read only."""
        from .filterfind import LOCKED_ONLY
        from .find import OPEN_TIMEOUT
        from .rescan import Refresh
        from .scan import ListChanged
        rf = None

        def filt_note() -> str:
            if rf is None or not rf.touched or rf.applied == LOCKED_ONLY:
                return ""
            now = ("is still filtered (%s)" % rf.applied.describe()) if rf.applied is not None else \
                "filter may be left half set"
            return (" The Storeroom list %s: set it to Locked only (weapon type All) before a full scan; the next "
                    "re-scan or Calibrate run does that itself." % now)

        try:
            self._begin("quick re-scan: read the calibrated pieces again (read only: sets the Storeroom filter to "
                        "Adjusted + Locked, reads that list, and sets the filter back to Locked only)", True)
            if self.db is None:
                raise SafetyError("no database")
            scan = self.db.latest_scan_with_pieces()
            if scan is None:
                raise SafetyError("there's no scan yet: run a full scan (Scan) first")
            recs = self.db.scan_pieces(scan["id"])
            own = scan.get("own")
            if own is None or [int(r["pos"]) for r in recs] != list(range(1, int(own) + 1)):
                raise SafetyError("scan #%d isn't complete (%d of %s pieces), so the places of the pieces it hasn't "
                                  "read are unknown. Finish it first (Scan, then Continue)" % (
                                      scan["id"], len(recs), own if own is not None else "?"))
            f, sid = self.ctrl.wait_for([SC.STOREROOM, SC.CALIB], 6)
            if sid.name == SC.CALIB:
                self.log.step("info", "the calibration screen is open: back to the Storeroom first", img=f.img)
                self.ctrl.click("calib_back", why="back to the Storeroom for the re-scan")
                self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.CALIB])
            self.log.step("info", "re-scanning from scan #%d (%s, %d pieces)" % (scan["id"], scan["started"], own))
            rf = Refresh(self, scan, recs)
            res = rf.run_refresh()
            note = ""
            try:
                rf.restore()
            except SafetyError as e:
                note = " Setting the filter back to Locked only didn't work (%s).%s" % (e, filt_note())
            return self._finish("quick re-scan done: %s.%s" % (res.text, note), self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you: %s; nothing saved.%s" % (e, filt_note()))
        except ListChanged as e:
            return self._finish("STOPPED, needs a look: %s.%s" % (e, filt_note()), self._last_screen())
        except SafetyError as e:
            return self._finish("STOPPED, needs a look: %s; nothing saved.%s" % (e, filt_note()), self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem: %s: %s; nothing saved.%s" % (
                type(e).__name__, e, filt_note()), self._last_screen())

    # ---- find planned pieces in the Storeroom and calibrate them ------------------------------------
    def calibrate_pieces(self, scan_id: int, targets: Sequence[dict], supervise: int,
                         max_batches: Optional[int] = None) -> str:
        """For each target: find it in the Storeroom through the game's filter (filterfind.FilterFinder),
        press Calibrate, calibrate it until done/capped, and go back to the Storeroom."""
        from .filterfind import LOCKED_ONLY, FilterFinder, current_values, open_piece_places
        from .find import OPEN_TIMEOUT, same_open_piece
        from .scan import raised_bases
        report: List[str] = []
        where = ""
        fd = None

        def summary() -> str:
            return ("; ".join(report) + ".") if report else "nothing calibrated."

        def filt_note() -> str:
            if fd is None or not fd.touched or fd.applied == LOCKED_ONLY:
                return ""
            now = ("is still filtered (%s)" % fd.applied.describe()) if fd.applied is not None else \
                "filter may be left half set"
            return (" The Storeroom list %s: the next Calibrate run sets it back to Locked only, or set Locked "
                    "only by hand before a scan." % now)

        modes = {int(t["pos"]): (t.get("mode") or E.MODE_CARRY, t.get("useless")) for t in targets}

        def calibrate_here(pos: int, rec: dict) -> None:
            mode, useless = modes.get(pos, (E.MODE_CARRY, None))
            if mode == E.MODE_SUPPORT and (rec.get("calibrated") or pos in cal_now):
                report.append("#%d %s is a support piece that's already calibrated, not rerolled" % (pos, rec["name"]))
                self.log.step("info", "%s: support piece already calibrated, not rerolled" % where)
                return
            try:
                how, text, st = self._calibrate_open(supervise, max_batches, place=(scan_id, pos), mode=mode,
                                                     useless=useless)
            finally:
                st0 = self.open_state
                if st0 is not None and st0.db_id is not None:
                    self.db.link_piece(st0.db_id, scan_id, pos)
                    if st0.boosts and any(st0.boosts.values()):
                        cal_now.add(pos)
                        if fd is not None:
                            fd.calibrated_now.add(pos)
            report.append("#%d %s" % (pos, text))
            self.log.step("info", "%s: %s" % (where, text))

        try:
            self._begin("find and calibrate %d piece%s from scan #%d (%s): %s" % (
                len(targets), "" if len(targets) == 1 else "s", scan_id, SUPERVISE_TEXT[supervise],
                ", ".join("#%d %s" % (t["pos"], t.get("label") or "") for t in targets)), True)
            if self.db is None:
                raise SafetyError("no database to find the scan's pieces in")
            scan = self.db.scan(scan_id)
            if scan is None:
                raise SafetyError("scan #%d isn't in the database" % scan_id)
            recs = self.db.scan_pieces(scan_id)
            by_pos = {int(r["pos"]): r for r in recs}
            missing = [int(t["pos"]) for t in targets if int(t["pos"]) not in by_pos]
            if missing:
                raise SafetyError("scan #%d has no piece at place %s" % (scan_id, ", ".join(map(str, missing))))
            if len({int(t["pos"]) for t in targets}) != len(targets):
                raise SafetyError("a piece is in the list twice")
            linked = self.db.linked_pieces(scan_id)
            cal_now = {p for p, row in linked.items()
                       if row.get("boosts") and any(json.loads(row["boosts"]).values())}
            todo = list(targets)
            f, sid = self.ctrl.wait_for([SC.STOREROOM, SC.CALIB], 6)
            if sid.name == SC.CALIB:
                f, cp = self.read_panel()
                hits = open_piece_places(cp, recs, linked)
                self.log.step("info", "the calibration screen is open: %s; it looks like scan place%s %s" % (
                    cp.summary(), "" if len(hits) == 1 else "s", ", ".join("#%d" % h for h in hits) or "none"),
                    img=f.img)
                picked = {int(t["pos"]) for t in targets}
                if not hits:
                    raise SafetyError("the calibration screen shows %s (%s), which doesn't match any piece of scan "
                                      "#%d with the values it shows now (calibrated by hand since the scan?). Go "
                                      "back to the Storeroom and start again" % (cp.name, cp.slot, scan_id))
                if len(hits) > 1:
                    raise SafetyError("the calibration screen shows %s, which looks exactly like scan places %s, so "
                                      "the app can't tell which one it is. Go back to the Storeroom and start "
                                      "again (it finds the right one there)" % (
                                          cp.name, ", ".join("#%d" % h for h in hits)))
                pos = hits[0]
                if pos not in picked:
                    raise SafetyError("the calibration screen shows #%d %s, which isn't one of the pieces picked "
                                      "(%s). Open one of those, or go back to the Storeroom, and start again" % (
                                          pos, cp.name, ", ".join("#%d" % p for p in sorted(picked))))
                t = next(t for t in targets if int(t["pos"]) == pos)
                where = "the open piece (#%d %s%s)" % (pos, by_pos[pos]["name"],
                                                      (", " + t["label"]) if t.get("label") else "")
                self.log.step("check", "%s is open in the calibration screen: calibrating it first" % where)
                if supervise >= SUPERVISE_ALL:
                    self.ctrl.wait_go("The calibration screen shows %s. Calibrate it?" % where)
                calibrate_here(pos, by_pos[pos])
                todo = [t for t in targets if int(t["pos"]) != pos]
                if not todo:
                    where = ""
                    return self._finish("finished 1 piece (it was open in the calibration screen): %s" % summary(),
                                        self._last_screen())
                self.ctrl.click("calib_back", why="back to the Storeroom for the next piece")
                f, _ = self.ctrl.wait_for([SC.STOREROOM], OPEN_TIMEOUT, between=[SC.CALIB])
                where = ""
            fd = FilterFinder(self, scan, recs, cal_now)
            f = fd.settled()
            fd.begin(f.img)
            for i, t in enumerate(todo, 1):
                pos = int(t["pos"])
                rec = by_pos[pos]
                fd.label = "#%d %s" % (pos, rec["name"])
                where = "piece %d of %d (#%d %s%s)" % (i, len(todo), pos, rec["name"],
                                                      (", " + t["label"]) if t.get("label") else "")
                self.log.step("info", where)
                found = fd.find(pos)
                sp = found.panel
                self.log.step("check", "%s found %s: %s" % (where, found.how, sp.summary()), img=found.img)
                is_muz = _is_muzzle(sp.slot, sp.stat_names)
                mode, useless = modes.get(pos, (E.MODE_CARRY, None))
                try:
                    spec = E.make_spec(sp.stat_names, is_muz, mode, useless if mode == E.MODE_USELESS else None,
                                       rules=self.rules)
                except ValueError as e:
                    raise SafetyError("can't plan #%d %s as a %s piece: %s" % (pos, sp.name, mode, e))
                raised = raised_bases(sp, rec)
                if sp.calibrated and sp.boosts is not None and sp.bases is not None and (
                        raised or found.by_hand or dict(sp.values) != current_values(rec, linked.get(pos))):
                    status = "extreme" if raised else ("done" if E.is_done(spec, sp.boosts) else "working")
                    pid = self._store_record(sp, is_muz, spec, status, scan_id, pos)
                    linked[pos] = {"bases": json.dumps(sp.bases), "boosts": json.dumps(sp.boosts)}
                    cal_now.add(pos)
                    fd.calibrated_now.add(pos)
                    what = ("Extreme calibrated (higher base %s)" % "/".join(S.short(x) for x in raised) if raised
                            else "calibrated by hand since")
                    self.log.step("info", "%s: %s; record #%d updated from the Storeroom: %s" % (
                        where, what, pid, sp.summary()))
                    if raised:
                        report.append("#%d %s is Extreme calibrated (%d%%): record updated, not calibrated" % (
                            pos, sp.name, sum(sp.boosts.values())))
                        continue
                    report.append("#%d %s was %s: record updated (%d%%)" % (
                        pos, sp.name, what, sum(sp.boosts.values())))
                if spec.mode == E.MODE_SUPPORT and sp.calibrated:
                    report.append("#%d %s is a support piece that's already calibrated, not rerolled" % (pos, sp.name))
                    self.log.step("info", "%s is a support piece already calibrated: %s" % (where, sp.summary()))
                    continue
                if sp.calibrated and sp.boosts is not None and E.is_done(spec, sp.boosts):
                    report.append("#%d %s already done (%d%%), skipped" % (pos, sp.name, E.score(spec, sp.boosts)))
                    self.log.step("info", "%s is already done: %s" % (where, sp.summary()))
                    continue
                if supervise >= SUPERVISE_ALL:
                    self.ctrl.wait_go("Found %s: %s. Open it in the calibration screen?" % (where, sp.summary()))
                fd.open_calibration(found.place, found.col, found.top, found.img)
                f, cp = self.read_panel()
                why = same_open_piece(cp, sp)
                if why:
                    self.log.step("note", "the calibration screen: %s" % cp.summary(), img=f.img)
                    raise SafetyError("the calibration screen doesn't show the piece picked in the Storeroom (%s)" % why)
                self.log.step("check", "the calibration screen shows %s" % cp.summary(), img=f.img)
                calibrate_here(pos, rec)
                fd.back_to_storeroom()
            where = "setting the filter back to Locked only"
            fd.restore()
            where = ""
            return self._finish("finished %d piece%s: %s" % (len(targets), "" if len(targets) == 1 else "s",
                                                              summary()), self._last_screen())
        except PlannedStop as e:
            return self._finish("stopped at a limit%s: %s. Before that: %s%s" % (
                (" on " + where) if where else "", e, summary(), filt_note()), self._last_screen())
        except StopRequested as e:
            return self._finish("stopped by you%s: %s. Before that: %s%s" % (
                (" on " + where) if where else "", e, summary(), filt_note()))
        except SafetyError as e:
            return self._finish("STOPPED, needs a look%s: %s. Before that: %s%s" % (
                (" on " + where) if where else "", e, summary(), filt_note()), self._last_screen())
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("STOPPED, unexpected problem%s: %s: %s. Before that: %s%s" % (
                (" on " + where) if where else "", type(e).__name__, e, summary(), filt_note()), self._last_screen())

    # ---- watch mode -------------------------------------------------------------------------------
    def watch(self, seconds: Optional[float] = None, max_frames: Optional[int] = None) -> str:
        """No input at all: follow what the player does, read every screen, and log what the app would do."""
        self._begin("watch mode (no clicks, no keys; play normally)", False)
        w = _Watch(self)
        t_end = time.time() + seconds if seconds else None
        n = 0
        try:
            while True:
                if t_end is not None and time.time() > t_end:
                    break
                if max_frames is not None and n >= max_frames:
                    break
                try:
                    f = self.ctrl.grab()
                except StopRequested:
                    raise
                except Exception as e:
                    if type(e).__name__ == "EndOfReplay":
                        break
                    raise
                w.frame(f)
                n += 1
                self.ctrl.sleep(self.settings.watch_interval)
        except StopRequested as e:
            w.close()
            return self._finish("watch ended by you (%s); %s" % (e, w.summary()))
        except Exception as e:
            self.log.step("error", traceback.format_exc())
            return self._finish("watch stopped by a problem: %s: %s; %s" % (type(e).__name__, e, w.summary()))
        w.close()
        return self._finish("watch ended; " + w.summary())


class _Watch:
    """State for watch mode: what was on screen, what the player did, what the app would have done."""

    def __init__(self, run: Runner):
        self.run = run
        self.ocr = run.ocr
        self.log = run.log
        self.screen = None
        self.panel: Optional[R.CalibPanel] = None
        self.panel_key = None
        self.popup: Optional[R.BatchPopup] = None
        self.popup_key = None
        self.merger: Optional[R.ResultsMerger] = None
        self.ticks: Dict[int, str] = {}
        self.n_est: Optional[int] = None
        self.pending = None
        self.batches = 0
        self.agree = 0
        self.disagree = 0
        self.unreadable = 0
        self.store_key = None
        self._store_pending = None
        self.store_seen = 0
        self.store_saved = 0

    def summary(self) -> str:
        out = "%d batch%s seen; app agreed with you on %d, differed on %d, couldn't check %d" % (
            self.batches, "" if self.batches == 1 else "es", self.agree, self.disagree, self.unreadable)
        if self.store_seen:
            out += "; %d Storeroom piece%s read (%d new to the database)" % (
                self.store_seen, "" if self.store_seen == 1 else "s", self.store_saved)
        return out

    def close(self) -> None:
        if self.merger is not None:
            self._results_done()

    def frame(self, f) -> None:
        sid = SC.identify(f.img, self.ocr, [self.screen] if self.screen else ())
        if sid.name != self.screen:
            if self.merger is not None and sid.name not in (SC.BATCH_RESULTS, SC.REVERT, SC.UNKNOWN):
                self._results_done()
            self.log.step("screen", "now: %s" % sid.name, img=f.img)
            if sid.name == SC.REVERT:
                self.log.step("note", "Revert/Update Calibration dialog shown")
            self.screen = sid.name
            if sid.name == SC.BATCH_RESULTS and self.merger is None:
                n = len(self.panel.stats) if self.panel else None
                self.merger = R.ResultsMerger(n, vote=True)
                self.ticks = {}
                self.n_est = None
        if sid.name == SC.CALIB:
            p = R.read_calibration(f.img, self.ocr)
            if not p.problems and _panel_key(p) != self.panel_key:
                self.panel, self.panel_key = p, _panel_key(p)
                self.log.step("read", "panel: " + p.summary(), img=f.img)
                self._check_pending(p)
        elif sid.name == SC.BATCH_POPUP:
            p = R.read_batch_popup(f.img, self.ocr, self.run.rules.roll_gold)
            if not p.problems and _popup_key(p) != self.popup_key:
                self.popup, self.popup_key = p, _popup_key(p)
                self.log.step("read", "Batch popup: " + p.summary(), img=f.img)
                self._judge_popup(p)
        elif sid.name == SC.STOREROOM:
            self._storeroom(f)
        elif sid.name == SC.BATCH_RESULTS and self.merger is not None:
            if self.n_est is None:
                thumb = R.result_scrollbar(f.img)
                if thumb is not None and thumb[0] <= L.RES_SCROLL_TRACK[0] + 6:
                    est = R.estimate_entries(thumb)
                    if abs(est - round(est)) <= 0.35:
                        self.n_est = int(round(est))
            v = R.read_results_view(f.img, self.ocr)
            new = self.merger.add(v)
            for r, st in self.run._ticks(f.img, v).items():
                self.ticks[r] = st
            if new:
                self.log.step("read", "result list: %s" % _ranks(v), img=f.img)

    def _storeroom(self, f) -> None:
        """Record the piece selected in the Storeroom (two identical reads in a row)."""
        p = STORE.read_storeroom_panel(f.img, self.ocr)
        if p.problems or not p.stats:
            self._store_pending = None
            return
        key = (p.name, p.slot, tuple(p.stats), p.equipped_by)
        if key == self.store_key:
            return
        if self._store_pending != key:
            self._store_pending = key
            return
        self.store_key, self._store_pending = key, None
        self.store_seen += 1
        self.log.step("read", "Storeroom: " + p.summary(), img=f.img)
        db = self.run.db
        if db is not None and not db.has_store_piece(p.name, p.slot, p.stats, p.equipped_by):
            db.add_store_piece(p.name, p.slot, p.stats, p.equipped_by, "watch")
            self.store_saved += 1

    def _spec(self) -> Optional[E.PieceSpec]:
        if self.panel is None:
            return None
        try:
            return E.make_spec(self.panel.stat_names, _is_muzzle(self.panel.slot, self.panel.stat_names),
                               E.MODE_CARRY, rules=self.run.rules)
        except (ValueError, SafetyError) as e:
            self.log.step("note", "can't judge this piece: %s" % e)
            return None

    def _judge_popup(self, p: R.BatchPopup) -> None:
        notes = []
        if p.box_chips != "off":
            notes.append("orange chips are checked: the app would uncheck them for a carry piece")
        if p.box_early_stop != "on":
            notes.append("early stop is unchecked: the app would stop and ask you to check it")
        if p.box_chips == "off" and p.count is not None and p.cost != p.count * self.run.rules.roll_gold:
            notes.append("cost %s doesn't match %d rolls at 20,000" % (E.fmt(p.cost), p.count))
        if p.gold is not None and self.panel is not None and self.panel.crystals is not None and p.count:
            prob = E.budget_problem(self.run.budget, p.gold, self.panel.crystals, p.count, self.run.rules.roll_gold,
                                    self.run.rules.crystals_per_roll, 0, 0)
            if prob:
                notes.append("the app would stop here: " + prob)
        self.log.step("judge", "popup: " + ("; ".join(notes) if notes else "the app would press Start here"))

    def _results_done(self) -> None:
        m, self.merger = self.merger, None
        if m is None:
            return
        self.batches += 1
        entries = m.entries()
        ranks = [e.rank for e in entries]
        if m.notes:
            self.log.step("note", "some entries read differently on different screenshots (your cursor over a "
                          "number?); going by the most believable reading: " + "; ".join(m.notes[:4]))
        spec = self._spec()
        requested = self.popup.count if self.popup and self.popup.count else 10
        complete = (bool(entries) and ranks == list(range(1, len(entries) + 1))
                    and (self.n_est is None or len(entries) == self.n_est))
        if spec is None or not complete:
            self.unreadable += 1
            self.log.step("judge", "couldn't check this batch: read entries %s of %s (scroll through the whole "
                          "list to let the app check it)" % (ranks, self.n_est if self.n_est else "?"))
            return
        kept = dict(entries[0].kept)
        probs = E.check_results(spec, entries, requested)
        if probs:
            self.unreadable += 1
            self.log.step("judge", "this list didn't add up, the app would have stopped: " + "; ".join(probs))
            return
        d = E.choose(spec, kept, [e.as_roll() for e in entries])
        ticked = sorted(r for r, s in self.ticks.items() if s == "on")
        self.log.step("judge", "app's pick: %s; checks seen: %s" % (d.reason, ticked or "none"))
        self.log.entries("watch", self.panel.name if self.panel else "?", entries)
        self.pending = (spec, entries, d, self.panel)

    def _check_pending(self, p: R.CalibPanel) -> None:
        if self.pending is None:
            return
        spec, entries, d, before = self.pending
        if before is None or p.stat_names != before.stat_names:
            return
        kept = dict(entries[0].kept)
        bases, bp = E.derive_bases(before.values, kept)
        if bp:
            self.log.step("judge", "couldn't work out the bases: " + "; ".join(bp))
            self.unreadable += 1
            self.pending = None
            return
        if p.values == before.values and p.crystals == before.crystals:
            return
        player_choice = None
        if p.values == E.expected_panel(bases, kept):
            player_choice = "Restore"
        for e in entries:
            if p.values == E.expected_panel(bases, e.new) and player_choice is None:
                player_choice = "#%d" % e.rank
        app = "#%d" % d.keep.rank if d.keep else "Restore"
        cry_ok = before.crystals is not None and p.crystals == before.crystals - len(entries) * self.run.rules.crystals_per_roll
        if player_choice is None:
            self.log.step("judge", "the panel (%s) matches none of the rolls; can't tell what you kept" % p.summary())
            self.unreadable += 1
        elif player_choice == app or (player_choice != "Restore" and d.keep and
                             E.expected_panel(bases, entries[int(player_choice[1:]) - 1].new) == E.expected_panel(bases, d.keep.new)):
            self.agree += 1
            self.log.step("judge", "you chose %s, same as the app; crystals %s" % (
                player_choice, "match" if cry_ok else "DON'T match (expected -%d)" % (len(entries) * 25)))
        else:
            self.disagree += 1
            self.log.step("judge", "you chose %s, the app would choose %s (%s)" % (player_choice, app, d.reason))
        self.pending = None


def _ranks(view: R.ResultsView) -> str:
    return ", ".join("#%s %d%%" % (e.rank, e.total) for e in view.entries) or "no entries"