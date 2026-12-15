"""Team planner: ranking, kits without repeats inside a formation, OTs-14's free phase set, best-in-slot
sets only (empty set slots until a full set is free), pins, the upgrade queue, find hints, records the app
calibrated, and the saved state. No game, no OCR."""
from __future__ import annotations

import copy
import json
import os

import pytest

from gfl2attach import planner as P
from gfl2attach import stats as S

A, H, D = S.ATTACK, S.HEALTH, S.DEFENSE
CR, CD = S.CRIT_RATE, S.CRIT_DMG
AP, HP, DP = S.ATTACK_BOOST, S.HEALTH_BOOST, S.DEFENSE_BOOST


def piece(pos, slot, stats, set_name=None, weapon="AR", boosts=None, level=2, levels=None, name=None,
          equipped_by=None):
    """A scanned piece. Base level `level` (1-based) for every stat unless `levels` gives one per stat;
    `boosts` (one per stat) makes it calibrated."""
    levels = levels or [level] * len(stats)
    bases = {s: S.BASE_LEVELS[s][lv - 1] for s, lv in zip(stats, levels)}
    bo = dict(zip(stats, boosts)) if boosts else {s: None for s in stats}
    shown = {s: S.shown_value(bases[s], bo[s] or 0) for s in stats}
    return P.Piece(pos=pos, name=name or "%s %d" % (slot, pos), slot=slot, weapon=weapon, set_name=set_name,
                   stats=list(stats), shown=shown, bases=bases, boosts=bo, calibrated=boosts is not None,
                   equipped_by=equipped_by)


def state(formations, investment, groups=None):
    st = P.default_state()
    st["formations"] = [{"name": n, "rank": r, "slots": [[d, w] for d, w in slots] + [[None, None]] * (6 - len(slots))}
                        for n, r, slots in formations]
    st["investment"] = list(investment)
    st["groups"] = groups or {}
    return st


def kit_keys(plan, doll):
    k = plan.kits[doll]
    return {s: (e.piece.key if e else None) for s, e in k.chosen.items()}


# ---- reference data ---------------------------------------------------------------------------------
def test_every_default_doll_has_a_profile():
    for f in P.DEFAULT_FORMATIONS:
        for doll, weapon in f["slots"]:
            if doll is None:
                continue
            d = P.doll_profile(doll)
            assert d is not None, doll
            assert d.weapon_type in P.KNOWN_SLOTS, (doll, d.weapon_type)
            assert d.stats and d.sets, doll
            if weapon:
                ref = P.reference()["weapons"]
                assert weapon in ref or any(v == weapon and k in ref for k, v in P.WEAPON_ALIASES.items()), weapon
    for name in list(P.OWNED_DOLLS) + list(P.PLANNED_DOLLS):
        assert name in P.reference()["dolls"], name


def test_profiles_match_the_sheet_and_overrides():
    ots = P.doll_profile("OTs-14")
    assert ots.weapon_type == "AR"
    assert ots.stats[:2] == [AP, CD]
    # any 20% phase set works for her Resonance damage; Corrosion Boost is preferred, the rest are close behind
    assert set(ots.bis) == {"Corrosion Boost"}
    assert {s for s, v in ots.sets if v == 0.95} == set(P.PHASE_SETS) - {"Corrosion Boost"}
    assert P.doll_profile("Klukai").sets[0][0] == "Corrosion Boost"
    qj = P.doll_profile("Qiongjiu")
    assert qj.sets == [("Burn Boost", 1.0), ("Tactical Calculus", 0.98), ("Phase Strike", 0.75)]
    assert qj.bis == {"Burn Boost"}
    assert P.doll_profile("Koleda").sets[0][0] == "Summon Boost"
    assert P.doll_profile("Lind").weapon_type == "SG"
    assert P.doll_profile("OTs-14").level == P.OWNED_DOLLS["OTs-14"]           # from the roster file
    assert P.doll_profile("Asteria").level == "not owned"                      # not in the example roster
    assert P.doll_profile("Nobody") is None


def test_profiles_have_no_fallback_sets():
    # only her best-in-slot set is recommended or upgraded, never an off set
    # lower-valued sets are listed for reference, but only the best set (bis) is ever planned
    assert P.doll_profile("Voymastina").bis == {"Close Assault"}
    assert P.doll_profile("Yoohee").bis == {"Physical Boost"}
    assert P.doll_profile("Klukai").sets == [("Corrosion Boost", 1.0)]
    assert P.doll_profile("Tololo").bis == {"Hydro Boost"}
    assert P.doll_profile("Suomi").bis == {"Freeze Boost"}
    assert not hasattr(P, "fallback_sets") and not hasattr(P.Doll, "fallback")


def test_slots_per_weapon_type():
    assert P.slots_for("AR", []) == ("AR Muzzle", ["AR Sight", "AR Underbarrel", "AR Foregrip"])
    assert P.slots_for("Blade", []) == ("Blade Edge", ["Blade Adjuster", "Special Link", "Special Latch"])
    assert P.slots_for("HG", [])[1] == ["HG Sight", "HG Link", "HG Latch"]


# ---- ranking ----------------------------------------------------------------------------------------
def test_rank_fit_then_done_then_base():
    kl = P.doll_profile("Klukai")                                # ATK% > ATK > CR > CD
    slot, cs = "AR Foregrip", "Corrosion Boost"
    low = piece(1, slot, [AP, A, CR], cs, level=1)
    done = piece(2, slot, [AP, A, CR], cs, boosts=[160, 150, 150], level=1)
    off = piece(3, slot, [AP, A, HP], cs, boosts=[200, 200, 200], level=4)
    high = piece(4, slot, [AP, A, CR], cs, level=4)
    other_set = piece(5, slot, [AP, A, CR], "Burn Boost", level=4)
    other_slot = piece(6, "AR Sight", [AP, A, CR], cs, level=4)
    smg = piece(7, slot, [AP, A, CR], cs, weapon="SMG", level=4)
    order = [e.piece.pos for e in P.rank([low, done, off, high, other_set, other_slot, smg], kl, slot, cs)]
    assert order == [2, 4, 1, 3]
    ev = P.rank([off], kl, slot, cs)[0]
    assert ev.useless == [HP] and ev.fit < 1.0


def test_rank_muzzle_any_set_and_cd_counts():
    ots = P.doll_profile("OTs-14")                              # ATK% > CD > ATK > CR
    m1 = piece(1, "AR Muzzle", [AP, CD, A, CR])
    m2 = piece(2, "AR Muzzle", [AP, CD, A, DP], level=4)
    m3 = piece(3, "AR Muzzle", [AP, CR, A, DP], level=4)
    assert [e.piece.pos for e in P.rank([m1, m2, m3], ots, "AR Muzzle", None)] == [1, 2, 3]
    assert P.rank([m1], ots, "AR Muzzle", None)[0].fit == pytest.approx(1.0)


def test_calibrated_progress_breaks_ties_and_bad_rolls_count_as_nothing():
    kl = P.doll_profile("Klukai")
    slot, cs = "AR Sight", "Corrosion Boost"
    a = piece(1, slot, [AP, A, CR], cs, boosts=[130, 130, 120])     # 380, all 100%+
    b = piece(2, slot, [AP, A, CR], cs, boosts=[200, 200, 90])      # 490 but a stat under 100%
    c = piece(3, slot, [AP, A, CR], cs)
    ranked = P.rank([a, b, c], kl, slot, cs)
    assert [e.piece.pos for e in ranked] == [1, 2, 3]           # b only beats c on what it gives today
    eb = next(e for e in ranked if e.piece.pos == 2)
    assert not eb.done and eb.progress == 0
    assert "under 100%" in eb.state() and "starts over" in eb.reason()
    assert eb.rolls == pytest.approx(P.expected_rolls(c, 460))


def test_non_investment_dolls_rank_by_what_a_piece_gives_now():
    lw = P.doll_profile("Lewis")                                # MG, Burn Boost
    slot, bs = "MG Sight", "Burn Boost"
    raw_high = piece(1, slot, [AP, A, CR], bs, weapon="MG", level=4)
    cal_low = piece(2, slot, [AP, A, CR], bs, weapon="MG", level=1, boosts=[200, 200, 200])
    assert [e.piece.pos for e in P.rank([raw_high, cal_low], lw, slot, bs, invest=False)] == [2, 1]
    assert [e.piece.pos for e in P.rank([raw_high, cal_low], lw, slot, bs, invest=True)] == [2, 1]  # done wins
    cal_mid = piece(3, slot, [AP, A, CR], bs, weapon="MG", level=1, boosts=[120, 120, 120])
    assert [e.piece.pos for e in P.rank([raw_high, cal_mid], lw, slot, bs, invest=True)] == [1, 3]
    assert [e.piece.pos for e in P.rank([raw_high, cal_mid], lw, slot, bs, invest=False)] == [3, 1]


def test_expected_rolls():
    fresh_set = P.expected_rolls(piece(1, "AR Sight", [AP, A, CR], "Burn Boost"), 460)
    fresh_muz = P.expected_rolls(piece(2, "AR Muzzle", [AP, CD, A, CR]), 580)
    assert 30 < fresh_set < 50 and 30 < fresh_muz < 55
    # calibration doesn't build up: every roll is a new draw, so 450% needs as many rolls as a fresh piece
    close = P.expected_rolls(piece(3, "AR Sight", [AP, A, CR], "Burn Boost", boosts=[150, 150, 150]), 460)
    assert close == pytest.approx(fresh_set)
    assert P.expected_rolls(piece(4, "AR Sight", [AP, A, CR], "Burn Boost", boosts=[160, 150, 150]), 460) == 0


# ---- kits -------------------------------------------------------------------------------------------
def muzzles(n, start=100, weapon="AR"):
    return [piece(start + i, "%s Muzzle" % weapon, [AP, CD, A, CR], weapon=weapon, level=4 - min(i, 3))
            for i in range(n)]


def full_set(set_name, start, level=2, boosts=None, weapon="AR"):
    muz, slots = P.KNOWN_SLOTS[weapon]
    return [piece(start + i, s, [AP, A, CR], set_name, weapon=weapon, level=level, boosts=boosts)
            for i, s in enumerate(slots)]


def test_no_piece_twice_inside_a_formation_but_shared_across():
    pieces = muzzles(2) + full_set("Corrosion Boost", 10) + full_set("Close Assault", 20)
    st = state([("Corr", 1, [("OTs-14", "Capitoline"), ("Klukai", "Skylla")]),
                ("Phys", 2, [("Voymastina", "6P71")])], ["OTs-14", "Klukai", "Voymastina"])
    st["sets"] = {"OTs-14": "Close Assault"}
    plan = P.make_plan(pieces, st)
    ots, kl, voy = kit_keys(plan, "OTs-14"), kit_keys(plan, "Klukai"), kit_keys(plan, "Voymastina")
    assert ots["AR Muzzle"] == "#100" and kl["AR Muzzle"] == "#101"        # mates: no repeats
    assert voy["AR Muzzle"] == "#100"                                    # other formation: shared
    assert plan.kits["Voymastina"].set_name == "Close Assault"
    assert voy["AR Sight"] == ots["AR Sight"] == "#20"                   # same set, shared too
    assert sorted(plan.users["#100"]) == ["OTs-14", "Voymastina"]
    for f in plan.formations:
        keys = [e.piece.key for sp in f["slots"] if sp[0] in plan.kits
                for e in plan.kits[sp[0]].chosen.values() if e is not None]
        assert len(keys) == len(set(keys)), f["name"]


def test_one_corrosion_set_goes_to_the_higher_priority_doll():
    # OTs-14 and Klukai both want AR Corrosion Boost; with one set, OTs-14 (first on the upgrade list) gets it
    # and Klukai's set slots wait for a second set
    pieces = muzzles(2) + full_set("Corrosion Boost", 10, level=4) + full_set("Burn Boost", 20, level=1)
    st = state([("Corr", 1, [("OTs-14", "Capitoline"), ("Klukai", "Skylla")])], ["OTs-14", "Klukai"])
    plan = P.make_plan(pieces, st)
    assert plan.kits["OTs-14"].set_name == "Corrosion Boost" and plan.kits["OTs-14"].complete
    assert not plan.kits["Klukai"].set_complete and plan.kits["Klukai"].farm
    assert all(e is None for s, e in plan.kits["Klukai"].chosen.items() if s != "AR Muzzle")
    # picking another phase set for OTs-14 by hand frees the Corrosion set for Klukai
    st["sets"] = {"OTs-14": "Burn Boost"}
    plan = P.make_plan(pieces, st)
    assert plan.kits["OTs-14"].set_name == "Burn Boost" and plan.kits["OTs-14"].complete
    assert plan.kits["Klukai"].set_name == "Corrosion Boost" and plan.kits["Klukai"].complete
    assert plan.farm == {}


def test_ots14_without_her_best_set_waits_for_it_unless_another_is_picked():
    pieces = muzzles(1) + full_set("Hydro Boost", 10, level=4) + full_set("Burn Boost", 20, level=1)
    st = state([("Solo", 1, [("OTs-14", "Capitoline")])], ["OTs-14"])
    plan = P.make_plan(pieces, st)
    assert plan.kits["OTs-14"].set_name == "Corrosion Boost" and plan.kits["OTs-14"].farm
    st["sets"] = {"OTs-14": "Hydro Boost"}
    plan = P.make_plan(pieces, st)
    assert plan.kits["OTs-14"].set_name == "Hydro Boost" and plan.kits["OTs-14"].set_complete


def test_no_full_bis_set_free_leaves_her_set_slots_empty():
    # one AR Close Assault set for Asteria and Voymastina (as in a real scan), Asteria ranks higher.
    # Voymastina's set slots stay empty (use off piece until farmed), never Phase Strike, and nothing
    # of that set is queued for her
    pieces = muzzles(4) + full_set("Close Assault", 10, level=3) + full_set("Phase Strike", 20)
    st = state([("Phys", 2, [("Asteria", None), ("Voymastina", "6P71")])], ["Asteria", "Voymastina"])
    plan = P.make_plan(pieces, st)
    ast, voy = plan.kits["Asteria"], plan.kits["Voymastina"]
    assert ast.set_name == "Close Assault" and ast.set_complete and not ast.farm
    assert voy.set_name == "Close Assault" and voy.farm and not voy.set_complete
    assert [voy.chosen[s] for s in voy.slots[1:]] == [None, None, None]
    assert voy.chosen["AR Muzzle"] is not None                  # muzzles have no set: unaffected
    assert plan.farm == {"Voymastina": ["Close Assault"]}
    assert [q.slot for q in plan.queue if q.doll == "Voymastina"] == ["AR Muzzle"]
    assert not any(q.ev.piece.set_name == "Phase Strike" for q in plan.queue)
    assert plan.set_status("Voymastina", "Close Assault") == [
        ("AR Sight", 1, 0, ["Asteria"]), ("AR Underbarrel", 1, 0, ["Asteria"]), ("AR Foregrip", 1, 0, ["Asteria"])]
    assert plan.set_status("Voymastina", "Physical Boost") == [
        ("AR Sight", 0, 0, []), ("AR Underbarrel", 0, 0, []), ("AR Foregrip", 0, 0, [])]
    # in different formations they share the one set
    st = state([("Phys", 2, [("Asteria", None)]), ("Other", 3, [("Voymastina", "6P71")])],
               ["Asteria", "Voymastina"])
    plan = P.make_plan(pieces, st)
    assert plan.kits["Voymastina"].set_name == "Close Assault" and plan.kits["Voymastina"].set_complete
    assert kit_keys(plan, "Voymastina") == kit_keys(plan, "Asteria")
    assert plan.farm == {}


def test_a_partial_set_is_never_chosen_or_queued():
    two = full_set("Corrosion Boost", 10, level=4)[:2]          # a sight and an underbarrel, no foregrip
    pieces = muzzles(1) + two
    st = state([("Corr", 1, [("Klukai", "Skylla")])], ["Klukai"])
    plan = P.make_plan(pieces, st)
    k = plan.kits["Klukai"]
    assert k.farm and k.chosen["AR Muzzle"] is not None
    assert all(k.chosen[s] is None for s in k.slots[1:])
    assert [q.slot for q in plan.queue] == ["AR Muzzle"]
    assert plan.set_status("Klukai", "Corrosion Boost") == [
        ("AR Sight", 1, 1, []), ("AR Underbarrel", 1, 1, []), ("AR Foregrip", 0, 0, [])]
    assert k.value() == pytest.approx(k.chosen["AR Muzzle"].fit, abs=0.01)     # no credit for set pieces
    # a piece pinned for one of those slots waits too
    st["pins"] = {"Klukai": {"AR Sight": two[0].ident() + "#1"}}
    plan = P.make_plan(pieces, st)
    k = plan.kits["Klukai"]
    assert k.chosen["AR Sight"] is None and "AR Sight" not in k.pinned
    assert any("waits: no full Corrosion Boost set is free for her" in n for n in k.notes)
    # the third piece completes the set: now it's chosen (the pin too) and queued
    plan = P.make_plan(pieces + [full_set("Corrosion Boost", 30)[2]], st)
    k = plan.kits["Klukai"]
    assert k.set_complete and not k.farm and "AR Sight" in k.pinned
    assert kit_keys(plan, "Klukai") == {"AR Muzzle": "#100", "AR Sight": "#10", "AR Underbarrel": "#11",
                                        "AR Foregrip": "#32"}
    assert sorted(q.slot for q in plan.queue) == ["AR Foregrip", "AR Muzzle", "AR Sight", "AR Underbarrel"]


def test_a_lower_set_is_used_only_when_picked_by_hand():
    pieces = muzzles(1) + full_set("Phase Strike", 10)          # Tololo: Hydro Boost 1.0, Phase Strike 0.75
    st = state([("Hydro", 3, [("Tololo", "Planeta")])], [])
    plan = P.make_plan(pieces, st)
    k = plan.kits["Tololo"]
    assert plan.dolls["Tololo"].sets == [("Hydro Boost", 1.0)]
    assert k.set_name == "Hydro Boost" and k.farm and plan.farm == {"Tololo": ["Hydro Boost"]}
    st["sets"] = {"Tololo": "Phase Strike"}                     # "Use this set"
    plan = P.make_plan(pieces, st)
    assert plan.kits["Tololo"].set_name == "Phase Strike" and plan.kits["Tololo"].set_complete


def test_a_doll_with_two_best_sets_takes_the_one_she_can_complete(monkeypatch):
    monkeypatch.setitem(P.SET_OVERRIDES, "Suomi", [("Phase Strike", 1.0), ("Ultimate Pursuit", 1.0)])
    pieces = (muzzles(1, weapon="SMG") + full_set("Ultimate Pursuit", 10, weapon="SMG")
              + full_set("Phase Strike", 20, weapon="SMG")[:2])          # Suomi: both at 1.0
    st = state([("Phys", 2, [("Suomi", None)])], [])
    plan = P.make_plan(pieces, st)
    assert plan.kits["Suomi"].set_name == "Ultimate Pursuit" and plan.kits["Suomi"].set_complete
    plan = P.make_plan(pieces[:-3] + pieces[-2:], st)              # one UP piece short: neither is full
    assert plan.kits["Suomi"].farm and plan.farm == {"Suomi": ["Phase Strike", "Ultimate Pursuit"]}


def test_a_set_picked_by_hand_is_the_only_one_tried():
    pieces = muzzles(1) + full_set("Hydro Boost", 10, level=4)
    st = state([("Solo", 1, [("OTs-14", "Capitoline")])], ["OTs-14"])
    st["sets"] = {"OTs-14": "Freeze Boost"}                    # no Freeze pieces at all
    plan = P.make_plan(pieces, st)
    k = plan.kits["OTs-14"]
    assert k.set_name == "Freeze Boost" and not k.set_complete and k.farm
    assert k.chosen["AR Muzzle"] is not None                    # the muzzle doesn't depend on the set
    assert plan.farm == {"OTs-14": ["Freeze Boost"]}


def test_pins():
    pieces = muzzles(3) + full_set("Corrosion Boost", 10)
    st = state([("Corr", 1, [("OTs-14", "Capitoline"), ("Klukai", "Skylla")])], ["OTs-14", "Klukai"])
    st["sets"] = {"OTs-14": "Freeze Boost"}
    third = next(p for p in pieces if p.pos == 102)
    st["pins"] = {"Klukai": {"AR Muzzle": third.ident() + "#1"}}
    plan = P.make_plan(pieces, st)
    assert kit_keys(plan, "Klukai")["AR Muzzle"] == "#102"
    assert "AR Muzzle" in plan.kits["Klukai"].pinned
    # a pin on a piece her formation-mate already uses can't be honored: note + next best
    first = next(p for p in pieces if p.pos == 100)
    st["pins"] = {"Klukai": {"AR Muzzle": first.ident() + "#1"}}
    plan = P.make_plan(pieces, st)
    assert kit_keys(plan, "Klukai")["AR Muzzle"] == "#101"
    assert any("pinned" in n for n in plan.kits["Klukai"].notes)


def test_pin_occurrence_picks_the_right_twin():
    a = piece(1, "AR Muzzle", [AP, CD, A, CR], name="Twin")
    b = piece(2, "AR Muzzle", [AP, CD, A, CR], name="Twin")
    assert a.ident() == b.ident()
    st = state([("Solo", 1, [("Klukai", "Skylla")])], ["Klukai"])
    st["pins"] = {"Klukai": {"AR Muzzle": a.ident() + "#2"}}
    plan = P.make_plan([a, b], st)
    assert kit_keys(plan, "Klukai")["AR Muzzle"] == "#2"


def test_queue_order_skips_done_and_lists_a_shared_piece_once():
    done_muz = piece(100, "AR Muzzle", [AP, CD, A, CR], boosts=[150, 150, 150, 150], level=4)
    other_muz = piece(101, "AR Muzzle", [AP, CD, A, CR], level=3)
    pieces = [done_muz, other_muz] + full_set("Corrosion Boost", 10) + full_set("Close Assault", 20)
    st = state([("Corr", 1, [("OTs-14", "Capitoline"), ("Klukai", "Skylla")]),
                ("Phys", 2, [("Voymastina", "6P71")])], ["OTs-14", "Klukai", "Voymastina"])
    st["sets"] = {"OTs-14": "Close Assault"}
    plan = P.make_plan(pieces, st)
    keys = [q.ev.piece.key for q in plan.queue]
    assert "#100" not in keys                                         # done: skipped
    assert len(keys) == len(set(keys))                                # each piece once
    dolls = [q.doll for q in plan.queue]
    assert dolls == sorted(dolls, key=["OTs-14", "Klukai", "Voymastina"].index)   # a doll's kit, then the next
    ots_items = [q for q in plan.queue if q.doll == "OTs-14"]
    assert all(set(q.users) >= {"OTs-14", "Voymastina"} for q in ots_items)   # shared with Voy
    assert not any(q.doll == "Voymastina" and q.ev.piece.key in {i.ev.piece.key for i in ots_items}
                   for q in plan.queue)
    assert all(" · " in q.hint and "piece " in q.hint for q in plan.queue)


def test_non_investment_dolls_get_kits_but_no_queue():
    pieces = muzzles(1, weapon="MG") + full_set("Burn Boost", 10, weapon="MG")
    st = state([("Burn", 4, [("Lewis", "Njörðr")])], [])
    plan = P.make_plan(pieces, st)
    assert plan.kits["Lewis"].complete and not plan.kits["Lewis"].invest
    assert plan.queue == []


# ---- weapons and warnings ---------------------------------------------------------------------------
def test_weapons_are_picked_without_repeats():
    st = state([("T", 1, [("Klukai", None), ("Voymastina", None), ("OTs-14", "Capitoline")])],
               ["OTs-14", "Klukai", "Voymastina"])
    plan = P.make_plan([], st)
    sps = plan.slot_plans["T"]
    weapons = [sp.weapon for sp in sps if sp.doll]
    assert weapons[2] == "Capitoline"
    assert all(weapons) and len(set(weapons)) == len(weapons)
    for sp in sps[:2]:
        info = P.reference()["weapons"].get(sp.weapon, {})
        if info.get("rarity") == "5*":
            assert sp.weapon in P.OWNED_WEAPONS or sp.weapon in P.PLANNED_WEAPONS


def test_warnings():
    st = state([("Corr", 1, [("Klukai", None), ("OTs-14", None), (None, None), (None, None), (None, None),
                             ("Suomi", None)]),
                ("Phys", 2, [("Voymastina", None), ("OTs-14", None), (None, None), (None, None), (None, None),
                             ("Suomi", None)]),
                ("Dup", 3, [("Klukai", None), ("Klukai", None)])],
               ["OTs-14"], groups={"FC": ["Corr", "Phys", "Gone"]})
    plan = P.make_plan([], st)
    w = "\n".join(plan.warnings)
    assert "OTs-14 is in Corr and Phys" in w
    assert "Suomi is the sustain in both Corr and Phys" in w
    assert "Dup has Klukai twice" in w
    assert "'Gone'" in w


def test_partial_scan_warning_and_hint():
    pieces = muzzles(2) + full_set("Corrosion Boost", 10)
    st = state([("Corr", 1, [("Klukai", "Skylla")])], ["Klukai"])
    plan = P.make_plan(pieces, st, scan={"id": 5, "own": 1197, "started": "x", "status": "stopped"})
    assert plan.partial
    assert "the scan has %d of your 1197" % len(pieces) in plan.warnings[0]
    h = plan.hint(plan.kits["Klukai"].chosen["AR Muzzle"].piece)
    assert "piece 1 of 2+" in h
    full = P.make_plan(pieces, st, scan={"id": 5, "own": len(pieces), "started": "x", "status": "complete"})
    assert not full.partial and full.hint(full.kits["Klukai"].chosen["AR Muzzle"].piece).endswith("piece 1 of 2")


# ---- find hints -------------------------------------------------------------------------------------
def test_find_hint_filters_and_place():
    cs = "Corrosion Boost"
    pieces = [piece(i, "AR Sight", [AP, A, CR], cs) for i in range(1, 12)]
    pieces += [piece(20, "AR Sight", [AP, A, CR], cs, boosts=[120, 120, 120]),
               piece(21, "AR Sight", [AP, A, CR], "Burn Boost"), piece(22, "AR Foregrip", [AP, A, CR], cs)]
    target = pieces[10]                                  # 11th uncalibrated Corrosion AR Sight
    assert P.filter_steps(target) == [("Calibrate", "Not Calibrated"), ("Lock Status", "Locked"),
                                      ("Combination", cs), ("Region", "AR Sight")]
    assert P.list_place(target, pieces) == (11, 11)
    h = P.find_hint(target, pieces)
    assert h.splitlines()[0].endswith("Corrosion Boost · AR Sight") and "Not Calibrated · piece 11 of 11" in h
    cal = pieces[11]
    assert P.filter_steps(cal)[0] == ("Calibrate", "Adjusted") and P.list_place(cal, pieces) == (1, 1)
    muz = piece(30, "AR Muzzle", [AP, CD, A, CR], equipped_by="OTs-14")
    assert ("Combination", None) not in P.filter_steps(muz) and len(P.filter_steps(muz)) == 3
    assert P.find_hint(muz, [muz]).endswith("on OTs-14") and "no set (muzzle) · AR Muzzle" in P.find_hint(muz, [muz])


# ---- records the app calibrated, read times ---------------------------------------------------------
def rec(p, boosts, updated):
    return {"name": p.name, "slot": p.slot, "stats": json.dumps(p.stats),
            "bases": json.dumps({s: p.bases[s] for s in p.stats}),
            "boosts": json.dumps(dict(zip(p.stats, boosts))), "updated": updated}


def test_app_calibrations_update_pieces_read_before_them():
    p = piece(1, "AR Sight", [AP, A, CR], "Burn Boost", name="Sight A")
    q = piece(2, "AR Sight", [AP, A, CR], "Burn Boost", name="Sight B")
    read_at = {1: "2026-12-05 10:00:00", 2: "2026-12-05 10:00:00"}
    notes = P.apply_app_calibrations([p, q], [rec(p, [150, 150, 160], "2026-12-05 11:00:00"),
                                              rec(q, [150, 150, 160], "2026-12-05 09:00:00")], read_at)
    assert notes == []
    assert p.calibrated and p.updated_by_app and p.boosts[CR] == 160 and p.total == 460
    assert p.shown[CR] == S.shown_value(p.bases[CR], 160)
    assert not q.calibrated and not q.updated_by_app                  # the scan read it after the record


def test_app_calibrations_newest_record_wins_and_twins_are_left_alone():
    p = piece(1, "AR Sight", [AP, A, CR], "Burn Boost", name="Sight A")
    read_at = {1: "2026-12-05 10:00:00"}
    P.apply_app_calibrations([p], [rec(p, [200, 200, 200], "2026-12-05 12:00:00"),
                                   rec(p, [110, 110, 110], "2026-12-05 11:00:00")], read_at)
    assert p.total == 600
    t1 = piece(1, "AR Sight", [AP, A, CR], "Burn Boost", name="Twin")
    t2 = piece(2, "AR Sight", [AP, A, CR], "Burn Boost", name="Twin")
    notes = P.apply_app_calibrations([t1, t2], [rec(t1, [150, 150, 160], "2026-12-05 11:00:00")],
                                     {1: "2026-12-05 10:00:00", 2: "2026-12-05 10:00:00"})
    assert not t1.calibrated and not t2.calibrated and "2 scanned pieces look the same" in notes[0]


class FakeDb:
    def __init__(self, scans, pieces):
        self.scans_, self.pieces_ = scans, pieces

    def scan(self, i):
        return self.scans_.get(i)

    def scan_pieces(self, i):
        return self.pieces_.get(i, [])


def test_read_times_follow_carried_pieces_back():
    scans = {1: {"id": 1, "started": "T1", "own": 100}, 2: {"id": 2, "started": "T2", "own": 102},
             3: {"id": 3, "started": "T3", "own": 102}}
    pieces = {1: [{"pos": i, "notes": ""} for i in range(1, 6)],
              2: [{"pos": 1, "notes": ""}, {"pos": 2, "notes": ""}] +
                 [{"pos": i, "notes": "carried over from scan #1"} for i in range(3, 8)],
              3: [{"pos": i, "notes": "x; carried over from scan #2"} for i in range(1, 8)] + [{"pos": 8, "notes": ""}]}
    t = P.read_times(FakeDb(scans, pieces), scans[3])
    assert t[1] == t[2] == "T2"                     # read by scan 2, carried by 3
    assert t[3] == t[7] == "T1"                     # read by scan 1 (2 new pieces on top since), carried twice
    assert t[8] == "T3"


# ---- saved state ------------------------------------------------------------------------------------
def test_state_save_and_load(tmp_path):
    path = str(tmp_path / "planner.json")
    st = P.load_state(path)                         # no file: defaults
    assert st == P.default_state()
    st["investment"] = ["Klukai", "OTs-14"]
    st["pins"] = {"Klukai": {"AR Muzzle": "x#1"}}
    st["formations"][0]["name"] = "Corr (mine)"
    P.save_state(path, st)
    back = P.load_state(path)
    assert back == st
    assert not os.path.exists(path + ".tmp")
    defaults = P.default_state()
    defaults["formations"][0]["slots"][0][0] = "changed"
    assert P.DEFAULT_FORMATIONS[0]["slots"][0][0] == "Nemesis: Gnosis"     # defaults are copies


def test_default_plan_on_no_pieces_is_safe():
    plan = P.make_plan([], copy.deepcopy(P.default_state()))
    assert set(plan.kits) >= set(P.OWNED_DOLLS)                 # every doll of the example team
    assert all(e is None for k in plan.kits.values() for e in k.chosen.values())
    assert plan.queue == []


# ---- a real scan (optional: set GFL2_PLANNER_DB to a copy of data/attachments.sqlite) ----------
REAL_DB = os.environ.get("GFL2_PLANNER_DB", "")


@pytest.mark.skipif(not REAL_DB or not os.path.exists(REAL_DB), reason="no copy of a real database")
def test_real_scan_plan():
    from gfl2attach.db import Db
    db = Db(REAL_DB)
    plan = P.plan_from_db(db, P.default_state())
    assert plan.scan is not None and plan.pieces
    for f in plan.formations:                       # no piece twice inside a formation
        keys = [e.piece.key for sp in f["slots"] if sp[0] in plan.kits
                for e in plan.kits[sp[0]].chosen.values() if e is not None]
        assert len(keys) == len(set(keys)), f["name"]
    for doll, kit in plan.kits.items():             # every chosen piece fits her weapon type and set
        d = plan.dolls[doll]
        for slot, e in kit.chosen.items():
            if e is None:
                continue
            assert e.piece.weapon == d.weapon_type and e.piece.slot == slot
            assert e.piece.four or e.piece.set_name == kit.set_name
        # best-in-slot only, and only full sets
        assert kit.set_name in P.doll_profile(doll).bis, doll
        assert len({kit.chosen[s] is None for s in kit.slots[1:]}) == 1, doll
        assert kit.farm == (kit.chosen[kit.slots[1]] is None), doll
    for q in plan.queue:
        assert not q.ev.done and q.doll in plan.investment
        assert q.ev.piece.four or not plan.kits[q.doll].farm
