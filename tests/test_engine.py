import pytest

from gfl2attach import engine as E
from gfl2attach import stats as S

A, CR, AB, CD, HP = S.ATTACK, S.CRIT_RATE, S.ATTACK_BOOST, S.CRIT_DMG, S.HEALTH
SET3 = (A, CR, AB)                    # the test piece: [AR] Red Dot Device
MUZ4 = (A, CR, CD, AB)


def spec_set(mode=E.MODE_CARRY, useless=None):
    return E.make_spec(SET3, False, mode, useless)


def roll(rank, a, cr, ab):
    return E.Roll(rank, {A: a, CR: cr, AB: ab})


def test_make_spec_defaults():
    s = spec_set()
    assert (s.stop_total, s.cap_rolls, s.chips_on, s.priority) == (460, 120, False, (AB,))
    m = E.make_spec(MUZ4, True, E.MODE_CARRY)
    assert (m.stop_total, m.cap_rolls, m.priority) == (580, 130, (AB, CD))
    u = E.make_spec((A, CR, CD, HP), True, E.MODE_USELESS, HP)
    assert (u.stop_total, u.cap_rolls, u.chips_on, u.counted) == (450, 60, True, (A, CR, CD))
    u2 = E.make_spec((A, AB, HP), False, E.MODE_USELESS, HP)
    assert (u2.stop_total, u2.cap_rolls) == (300, 40)
    sup = E.make_spec(SET3, False, E.MODE_SUPPORT)
    assert (sup.stop_total, sup.cap_rolls, sup.chips_on) == (None, 1, True)


def test_make_spec_rejects_bad_input():
    with pytest.raises(ValueError):
        E.make_spec((A, CR), False, E.MODE_CARRY)
    with pytest.raises(ValueError):
        E.make_spec((A, CR, AB), True, E.MODE_CARRY)
    with pytest.raises(ValueError):
        E.make_spec((A, A, AB), False, E.MODE_CARRY)
    with pytest.raises(ValueError):
        E.make_spec(SET3, False, E.MODE_USELESS, HP)
    with pytest.raises(ValueError):
        E.make_spec(SET3, False, E.MODE_CARRY, AB)


def test_suggest_mode():
    assert E.suggest_mode(SET3, S.DPS_STATS, False) == (E.MODE_CARRY, None)
    assert E.suggest_mode((A, CR, CD, HP), S.DPS_STATS, False) == (E.MODE_USELESS, HP)
    assert E.suggest_mode(SET3, S.DPS_STATS, True) == (E.MODE_SUPPORT, None)
    with pytest.raises(ValueError):
        E.suggest_mode((A, HP, S.DEFENSE), S.DPS_STATS, False)


# a recorded batch: piece at 120/110/110 (340%), ten rolls sorted by total.
BATCH1 = [roll(1, 120, 200, 100), roll(2, 160, 130, 90), roll(3, 90, 100, 150), roll(4, 60, 150, 130),
          roll(5, 140, 100, 80), roll(6, 140, 70, 100), roll(7, 160, 70, 60), roll(8, 60, 60, 120),
          roll(9, 70, 70, 30), roll(10, 40, 30, 80)]


def test_clip4_batch1_keeps_420():
    d = E.choose(spec_set(), {A: 120, CR: 110, AB: 110}, BATCH1)
    assert d.keep.rank == 1 and d.candidates == (1,)
    assert not d.done_after


def test_clip4_batch2_keeps_430():
    rolls = [roll(1, 170, 110, 150), roll(2, 150, 120, 100), roll(3, 100, 90, 140), roll(4, 90, 130, 100)]
    d = E.choose(spec_set(), {A: 120, CR: 200, AB: 100}, rolls)
    assert d.keep.rank == 1


def test_clip4_batch3_restores():
    rolls = [roll(1, 30, 180, 160), roll(2, 120, 110, 120), roll(3, 100, 100, 110)]
    d = E.choose(spec_set(), {A: 170, CR: 110, AB: 150}, rolls)
    assert d.keep is None and "Restore" in d.reason


def test_ineligible_current_counts_as_nothing():
    # kept roll 200/200/50 = 450 is not eligible (Attack Boost 50%), so an eligible 330 beats it
    d = E.choose(spec_set(), {A: 200, CR: 200, AB: 50}, [roll(1, 100, 120, 110), roll(2, 200, 200, 40)])
    assert d.keep.rank == 1


def test_fresh_piece_keeps_first_eligible_only():
    fresh = {A: 0, CR: 0, AB: 0}
    assert E.choose(spec_set(), fresh, [roll(1, 200, 200, 90)]).keep is None
    assert E.choose(spec_set(), fresh, [roll(1, 200, 200, 90), roll(2, 100, 100, 100)]).keep.rank == 2


def test_tie_window_prefers_attack_boost_among_improvements():
    cur = {A: 120, CR: 110, AB: 110}   # 340
    rolls = [roll(1, 200, 150, 100), roll(2, 120, 110, 200), roll(3, 100, 100, 200)]
    # best 450 (#1); #2 = 430 is within 20 and has Attack Boost 200 -> pick #2; #3 = 400 is outside
    d = E.choose(spec_set(), cur, rolls)
    assert d.keep.rank == 2 and set(d.candidates) == {1, 2, 3}


def test_tie_window_never_picks_a_non_improvement():
    cur = {A: 140, CR: 150, AB: 140}   # 430
    rolls = [roll(1, 150, 150, 140), roll(2, 100, 120, 200)]  # 440 improves; 420 has more AB but doesn't improve
    d = E.choose(spec_set(), cur, rolls)
    assert d.keep.rank == 1


def test_muzzle_priority_is_attack_boost_plus_crit_dmg():
    m = E.make_spec(MUZ4, True, E.MODE_CARRY)
    cur = {A: 100, CR: 100, CD: 100, AB: 100}
    r1 = E.Roll(1, {A: 200, CR: 150, CD: 100, AB: 150})   # 600, AB+CD 250
    r2 = E.Roll(2, {A: 110, CR: 120, CD: 180, AB: 180})   # 590, AB+CD 360
    assert E.choose(m, cur, [r1, r2]).keep.rank == 2


def test_useless_mode_leaves_stat_out_of_total():
    u = E.make_spec((A, CR, CD, HP), True, E.MODE_USELESS, HP)
    cur = {A: 120, CR: 120, CD: 120, HP: 200}            # counted 360
    r1 = E.Roll(1, {A: 110, CR: 110, CD: 110, HP: 200})  # counted 330 (game total 530)
    r2 = E.Roll(2, {A: 150, CR: 140, CD: 120, HP: 100})  # counted 410 (game total 510)
    d = E.choose(u, cur, [r1, r2])
    assert d.keep.rank == 2
    assert not E.is_done(u, r2.new)
    assert E.is_done(u, {A: 150, CR: 150, CD: 150, HP: 100})


def test_support_mode():
    sup = E.make_spec(SET3, False, E.MODE_SUPPORT)
    fresh = {A: 0, CR: 0, AB: 0}
    d = E.choose(sup, fresh, [roll(1, 100, 110, 130)])
    assert d.keep.rank == 1 and d.done_after
    d2 = E.choose(sup, {A: 100, CR: 100, AB: 100}, [roll(1, 200, 200, 200)])
    assert d2.keep is None and d2.done_after
    assert E.next_batch_count(sup, 0) == 1


def test_done_and_batch_counts():
    s = spec_set()
    assert E.is_done(s, {A: 160, CR: 150, AB: 150})
    assert not E.is_done(s, {A: 200, CR: 200, AB: 60})
    assert not E.is_done(s, {A: 170, CR: 110, AB: 150})
    assert E.next_batch_count(s, 0) == 3               # 3 entries fit on the result screen
    assert E.next_batch_count(s, 117) == 3
    assert E.next_batch_count(s, 118) == 2
    assert E.next_batch_count(s, 120) == 0
    assert E.next_batch_count(E.make_spec(SET3, False, E.MODE_CARRY, rules=E.Rules(batch_max=1)), 0) == 1


def test_roll_gold():
    assert E.roll_gold(spec_set()) == 20000
    assert E.roll_gold(E.make_spec((A, AB, HP), False, E.MODE_USELESS, HP)) == 44000
    assert E.roll_gold(E.make_spec((A, CR, CD, HP), True, E.MODE_USELESS, HP)) == 52000


def entry(rank, total, kept, new, color=None):
    return E.Entry(rank, total, dict(kept), dict(new), color)


def test_check_results_accepts_clip4_batch1():
    kept = {A: 120, CR: 110, AB: 110}
    es = []
    for r in BATCH1:
        t = sum(r.new.values())
        es.append(entry(r.rank, t, kept, r.new, "green" if t > 340 else ("white" if t == 340 else "red")))
    assert E.check_results(spec_set(), es, 10, kept) == []


def test_check_results_catches_misreads():
    kept = {A: 120, CR: 110, AB: 110}
    good = entry(1, 420, kept, {A: 120, CR: 200, AB: 100}, "green")
    bad_sum = entry(2, 390, kept, {A: 160, CR: 130, AB: 90}, "green")
    bad_kept = entry(3, 340, {A: 120, CR: 410, AB: 110}, {A: 90, CR: 100, AB: 150}, "white")
    probs = E.check_results(spec_set(), [good, bad_sum, bad_kept], 10, kept)
    assert any("not the sum" in p for p in probs)
    assert any("differ" in p for p in probs)
    unsorted = [entry(1, 300, kept, {A: 100, CR: 100, AB: 100}), entry(2, 330, kept, {A: 110, CR: 110, AB: 110})]
    assert any("not sorted" in p for p in E.check_results(spec_set(), unsorted, 10, kept))
    wrong_color = [entry(1, 420, kept, {A: 120, CR: 200, AB: 100}, "red")]
    assert any("expected green" in p for p in E.check_results(spec_set(), wrong_color, 10, kept))
    assert any("known state" in p for p in E.check_results(spec_set(), [good], 10, {A: 100, CR: 110, AB: 110}))
    assert any("entries for a batch of 1" in p for p in E.check_results(spec_set(), [good, good], 1, kept))


def test_check_results_chip_floor():
    u = E.make_spec((A, AB, HP), False, E.MODE_USELESS, HP)
    kept = {A: 100, AB: 100, HP: 100}
    e = entry(1, 290, kept, {A: 90, AB: 100, HP: 100})
    assert any("orange chips" in p for p in E.check_results(u, [e], 10, kept))


def test_derive_bases_and_expected_panel():
    bases, probs = E.derive_bases({A: 38, CR: 84, AB: 80}, {A: 120, CR: 110, AB: 110})
    assert probs == [] and bases == {A: 17, CR: 40, AB: 38}
    assert E.expected_panel(bases, {A: 120, CR: 200, AB: 100}) == {A: 38, CR: 120, AB: 76}
    _, probs = E.derive_bases({A: 39, CR: 84, AB: 80}, {A: 120, CR: 110, AB: 110})
    assert probs


def test_budget():
    b = E.Budget(gold_floor=1_000_000, halfway_gold_left=20_100_000, crystal_floor=250,
                 session_gold_limit=8_000_000, session_roll_limit=400)
    assert E.budget_problem(b, 39_482_503, 183_966, 10, 20000, 25, 0, 0) is None
    assert "halfway" in E.budget_problem(b, 20_150_000, 183_966, 10, 20000, 25, 0, 0)
    no_halfway = E.Budget(gold_floor=1_000_000, session_gold_limit=8_000_000, session_roll_limit=400)
    assert "floor" in E.budget_problem(no_halfway, 1_100_000, 183_966, 10, 20000, 25, 0, 0)
    assert "crystals" in E.budget_problem(b, 39_000_000, 400, 10, 20000, 25, 0, 0)
    assert "session" in E.budget_problem(b, 39_000_000, 183_966, 10, 20000, 25, 7_900_000, 0)


def test_unset_session_limits_block_calibration():
    # the shipped settings have every budget value at 0: floors are off, but the app won't spend anything
    # until the session limits are set
    msg = E.budget_problem(E.Budget(), 39_000_000, 183_966, 3, 20000, 25, 0, 0)
    assert msg and "settings.ini" in msg
