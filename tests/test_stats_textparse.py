import pytest

from gfl2attach import stats as S
from gfl2attach import textparse as T


# ---- stats ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("base,boost,shown", [
    (17, 120, 38),   # clip 3: 17 x 2.2 = 37.4 -> 38
    (40, 110, 84),   # 4.0% x 2.1 = 8.4%
    (38, 110, 80),   # 3.8% x 2.1 = 7.98 -> 8.0%
    (17, 150, 43),   # Cheyanne's scope: 17 x 2.5 = 42.5 -> 43
    (34, 160, 89),   # 3.4% x 2.6 = 8.84 -> 8.9%
    (30, 150, 75),   # 3.0% x 2.5 = 7.5%
    (17, 170, 46),   # test piece after clip 4: 17 x 2.7 = 45.9 -> 46
    (38, 150, 95),   # 3.8% x 2.5 = 9.5%
    (40, 200, 120),  # clip 4 batch 1 kept roll: Crit Rate 4.0% x 3.0 = 12.0%
    (38, 100, 76),   # 3.8% x 2.0 = 7.6%
    (17, 0, 17),     # never calibrated: shows the base
])
def test_shown_value_matches_client(base, boost, shown):
    assert S.shown_value(base, boost) == shown


def test_base_from_shown_is_unique_for_every_gold_value():
    for stat, levels in S.BASE_LEVELS.items():
        for boost in (0,) + S.BOOST_VALUES:
            seen = {}
            for b in levels:
                v = S.shown_value(b, boost)
                assert v not in seen, (stat, boost, b, seen)
                seen[v] = b
                assert S.base_from_shown(stat, v, boost) == b


def test_base_score_and_chips():
    assert S.base_score({S.ATTACK: 21, S.ATTACK_BOOST: 38, S.CRIT_RATE: 35}) == 8
    # event boxes can roll in-between Attack bases such as 22, which score between their neighbors
    assert S.base_score({S.ATTACK: 22, S.ATTACK_BOOST: 38, S.CRIT_RATE: 35}) == 9
    assert S.base_score({S.ATTACK: 25, S.ATTACK_BOOST: 38, S.CRIT_RATE: 35}) is None     # no such base
    # Attack 19 at 100% -> 3 levels + 10 steps = 13 chips 
    assert S.chips_to_max(S.ATTACK, 19, 100) == 13
    assert S.chips_to_max(S.CRIT_RATE, 50, 200) == 0


def test_odds_table_sums_to_100():
    assert sum(S.ODDS_PERCENT.values()) == 100


@pytest.mark.parametrize("text,stat", [
    ("[Attack Boost]", S.ATTACK_BOOST), ("Attack", S.ATTACK), ("[Attack]", S.ATTACK),
    ("Crit Rate", S.CRIT_RATE), ("Critical Damage", S.CRIT_DMG), ("Crit DMG", S.CRIT_DMG),
    ("Health Boost", S.HEALTH_BOOST), ("Defense", S.DEFENSE), ("Attack 8oost", S.ATTACK_BOOST),
    ("Atteck", S.ATTACK), ("Crit Rote", S.CRIT_RATE),
])
def test_canonical_stat(text, stat):
    assert S.canonical_stat(text) == stat


def test_canonical_stat_rejects_junk():
    assert S.canonical_stat("Material Selection") is None
    assert S.canonical_stat("") is None


def test_possible_shown():
    assert 38 in S.possible_shown(S.ATTACK)
    assert 438 not in S.possible_shown(S.ATTACK)
    assert 84 in S.possible_shown(S.CRIT_RATE)
    assert 484 not in S.possible_shown(S.CRIT_RATE)


# ---- textparse -----------------------------------------------------------------------------------

def test_parse_numbers():
    assert T.parse_int("184616") == 184616
    assert T.parse_int("184,616") == 184616
    assert T.parse_int("18461G") is None
    assert T.parse_ratio("40002503/200000") == (40002503, 200000)
    assert T.parse_ratio("0/5000") == (0, 5000)
    assert T.parse_ratio("40002503200000") is None


@pytest.mark.parametrize("text,percent,val", [
    ("+38", False, 38), ("38", False, 38), ("+8.4%", True, 84), ("+8.0%", True, 80),
    ("+12.0%", True, 120), ("8.4%", True, 84), ("+8.49", True, None), ("3+38", False, None),
    ("+8%", True, None),
])
def test_parse_stat_value(text, percent, val):
    assert T.parse_stat_value(text, percent) == val


def test_parse_percent():
    assert T.parse_percent("110%") == 110
    assert T.parse_percent("90%") == 90
    assert T.parse_percent("200%") == 200
    assert T.parse_percent("410%") is None
    assert T.parse_percent("115%") is None


@pytest.mark.parametrize("text,out", [
    ("1(Total Stat +420%)", (1, 420)), ("I(Total Stat +420%)", (1, 420)),
    ("2(Total Stat +380%)", (2, 380)), ("10(Total Stat +150%)", (10, 150)),
    ("5(Total Stat +320% ", (5, 320)), ("4(Total Stat +340%)", (4, 340)),
])
def test_parse_header(text, out):
    assert T.parse_header(text) == out


@pytest.mark.parametrize("text,out", [
    ("[Attack Boost] increases by an additional 110%", (S.ATTACK_BOOST, 110)),
    ("[Crit Rate] increases by an additional 110%", (S.CRIT_RATE, 110)),
    ("[Attack] increases by an additional 120%", (S.ATTACK, 120)),
    ("[Attack] increases by an additibnal 120%", (S.ATTACK, 120)),
])
def test_parse_result_line(text, out):
    assert T.parse_result_line(text) == out


def test_parse_result_line_cut_off():
    assert T.parse_result_line("[Crit Rate] increases by an addition") is None
    assert T.parse_line_name("[Crit Rate] increases by an addition") == S.CRIT_RATE
    assert T.parse_line_name("[Attack] increases by an additio") == S.ATTACK


def test_contains_phrase():
    assert T.contains_phrase("~Batch Calibration Successful", "Batch Calibration Successful")
    assert T.contains_phrase("  Calibrate", "Calibrate")
    assert T.contains_phrase("1 Extreme Calibration", "Extreme Calibration")
    assert not T.contains_phrase("Calibrate", "Extreme Calibration")
    assert T.contains_phrase("Maximum number of Precision Boost Chips used per calibration", "Precision Boost Chips")


def test_parse_header_unreadable_rank():
    assert T.parse_header("S(Total Stat +320%)") == (None, 320)
    assert T.parse_header("(Total Stat +320%)") == (None, 320)
