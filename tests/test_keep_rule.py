"""The keep rule, replayed on a real muzzle run ([AR] Compact Suppressor, never calibrated): a roll that is an upgrade with every stat at 100%+ (so Extreme Calibration
unlocks) is kept with Confirm even when it is below the stop total (460% set / 580% muzzle). The stop
total only decides when a piece is finished; it never decides Confirm or Restore.
"""
from __future__ import annotations

import os

import pytest

import simdesk
from simdesk import load

from gfl2attach import engine as E
from gfl2attach import readers as R
from gfl2attach import stats as S

A, CR, CD, AB = S.ATTACK, S.CRIT_RATE, S.CRIT_DMG, S.ATTACK_BOOST
MUZ4 = (A, CR, CD, AB)
SET3 = (A, CR, AB)
ZERO4 = {s: 0 for s in MUZ4}


def muz(**kw):
    return E.make_spec(MUZ4, True, E.MODE_CARRY, **kw)


def setp():
    return E.make_spec(SET3, False, E.MODE_CARRY)


def r4(rank, a, cr, cd, ab):
    return E.Roll(rank, {A: a, CR: cr, CD: cd, AB: ab})


def r3(rank, a, cr, ab):
    return E.Roll(rank, {A: a, CR: cr, AB: ab})


# ---- the keep rule (no game needed) ------------------------------------------------------------------

def test_eligible_upgrade_below_stop_is_confirmed_set_piece():
    kept = {A: 120, CR: 110, AB: 110}                                   # 340%, every stat 100%+
    d = E.choose(setp(), kept, [r3(1, 160, 130, 90), r3(2, 130, 120, 110), r3(3, 100, 100, 100)])
    assert d.keep is not None and d.keep.rank == 2                      # 360% < 460%, still kept
    assert not d.done_after and "beats the kept 340%" in d.reason
    assert d.reason.endswith("under the 460% stop, so it is kept and rolling goes on"), d.reason


def test_eligible_upgrade_below_stop_is_confirmed_muzzle():
    kept = {A: 110, CR: 110, CD: 120, AB: 110}                          # 450%
    d = E.choose(muz(), kept, [r4(1, 200, 200, 90, 100), r4(2, 120, 110, 120, 120)])
    assert d.keep is not None and d.keep.rank == 2                      # 470% < 580%, kept
    assert not d.done_after


def test_first_eligible_roll_on_a_fresh_muzzle_is_confirmed_far_below_stop():
    d = E.choose(muz(), ZERO4, [r4(1, 100, 100, 100, 100)])            # 400%, the least that unlocks Extreme
    assert d.keep is not None and not d.done_after
    assert "the piece was never calibrated" in d.reason


def test_first_eligible_roll_beats_a_kept_roll_that_cannot_unlock_extreme():
    kept = {A: 190, CR: 90, AB: 190}                                    # 470% but Crit Rate under 100%
    d = E.choose(setp(), kept, [r3(1, 100, 100, 110)])                  # 310%, lower total, every stat 100%+
    assert d.keep is not None and d.keep.rank == 1 and not d.done_after


def test_not_an_upgrade_is_restored():
    kept = {A: 120, CR: 110, AB: 110}                                   # 340%
    for rolls in ([r3(1, 110, 110, 120)],                               # same total
                  [r3(1, 100, 100, 100)],                               # lower
                  [r3(1, 200, 90, 200)]):                          # higher total, Crit Rate under 100%
        d = E.choose(setp(), kept, rolls)
        assert d.keep is None and "Restore" in d.reason, rolls


def test_stop_total_does_not_change_what_is_kept():
    """Raising or lowering the stop never turns a Confirm into a Restore."""
    kept = {A: 110, CR: 110, CD: 120, AB: 110}
    rolls = [r4(1, 130, 110, 120, 110)]
    for stop in (400, 470, 580, 650, 800):
        spec = muz(rules=E.Rules(stop_muzzle=stop))
        d = E.choose(spec, kept, rolls)
        assert d.keep is not None, stop
        assert d.done_after == (470 >= stop), stop
        assert ("reaches the %d%% stop" % stop if 470 >= stop else "under the %d%% stop" % stop) in d.reason


# ---- the muzzle run, from the app's own shots -----------------------------------------------------

HAVE = simdesk.have_frames() and os.path.exists(simdesk.frame_path("app", "mz_r10"))
needs_frames = pytest.mark.skipif(not HAVE, reason="recorded game frames are not available")

# Every list of the run as the game showed it (ATK / CR / CD / ATK%), checked by eye against the shots.
MUZZLE_RUN = [
    ("mz_r1", [(430, (90, 100, 190, 50))]),
    ("mz_r4", [(450, (130, 150, 60, 110)), (400, (40, 90, 130, 140)), (390, (90, 100, 140, 60))]),
    ("mz_r7", [(370, (60, 30, 160, 120)), (350, (50, 140, 130, 30)), (190, (130, 10, 30, 20))]),
    ("mz_r10", [(640, (110, 160, 190, 180)), (480, (150, 150, 60, 120)), (430, (70, 120, 120, 120))]),
]


@pytest.mark.slow
@needs_frames
def test_muzzle_run_lists_read_and_decided(ocr):
    spec = muz()
    kept = dict(ZERO4)
    decisions = []
    for name, want in MUZZLE_RUN:
        v = R.read_results_view(load("app", name), ocr)
        assert v.problems == [], (name, v.problems)
        m = R.ResultsMerger(4)
        m.add(v)
        es = m.entries()
        got = [(e.total_shown, tuple(e.new[s] for s in MUZ4)) for e in es]
        assert got == want, (name, got)
        assert all(e.kept == ZERO4 for e in es), name
        assert E.check_results(spec, es, len(want), expected_kept=kept) == [], name
        d = E.choose(spec, kept, [e.as_roll() for e in es])
        decisions.append(d.keep.rank if d.keep else None)
        if d.keep:
            kept = dict(d.keep.new)
    assert decisions == [None, None, None, 1]
    assert kept == {A: 110, CR: 160, CD: 190, AB: 180} and E.is_done(spec, kept)


@pytest.mark.slow
@needs_frames
def test_muzzle_panel_before_and_after_confirm(ocr):
    before = R.read_calibration(load("app", "mz_calib"), ocr)
    assert before.problems == [], before.problems
    assert (before.name, before.slot, before.stat_names) == ("[AR] Compact Suppressor", "AR Muzzle", MUZ4)
    assert before.values == {A: 21, CR: 50, CD: 40, AB: 38}
    after = R.read_calibration(load("app", "mz_calib_after"), ocr)
    assert after.problems == [], after.problems
    assert after.values == {A: 45, CR: 130, CD: 116, AB: 107}
    bases, probs = E.derive_bases(before.values, ZERO4)
    assert probs == [] and bases == before.values
    assert E.expected_panel(bases, {A: 110, CR: 160, CD: 190, AB: 180}) == after.values
