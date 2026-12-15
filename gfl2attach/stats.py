"""Stat names, base levels, roll odds and the game's shown-value rounding rule.

Units used everywhere in this package:
- A flat stat (Attack, Health, Defense) is stored in points: "+38" -> 38.
- A percent stat (Crit Rate, Attack Boost, ...) is stored in tenths of a percent: "+8.4%" -> 84.
- A calibration boost is stored as a whole percent: "110%" -> 110.
Integers only, so no floating point rounding can creep into the checks.
"""
from __future__ import annotations

import difflib
import re
from typing import Dict, Iterable, Mapping, Optional, Tuple

ATTACK = "Attack"
HEALTH = "Health"
DEFENSE = "Defense"
CRIT_RATE = "Crit Rate"
CRIT_DMG = "Critical Damage"
ATTACK_BOOST = "Attack Boost"
HEALTH_BOOST = "Health Boost"
DEFENSE_BOOST = "Defense Boost"

# Order the game's filter and panels use.
ALL_STATS: Tuple[str, ...] = (
    ATTACK, HEALTH, DEFENSE, CRIT_RATE, CRIT_DMG, ATTACK_BOOST, HEALTH_BOOST, DEFENSE_BOOST,
)
PERCENT_STATS = frozenset({CRIT_RATE, CRIT_DMG, ATTACK_BOOST, HEALTH_BOOST, DEFENSE_BOOST})

# Damage stats a normal damage dealer wants (lock plan "DPS": ATK / ATK% / CR / CD).
DPS_STATS = frozenset({ATTACK, ATTACK_BOOST, CRIT_RATE, CRIT_DMG})

# Base levels on a gold (T4) piece, in the units above.
# Normal drops roll (17,19,21,23,24) for Attack and (10,12,14,16) for Defense, while Event
# "higher base attributes" boxes can also roll intermediate integers like Attack +22. Because
# 1 Attack = 6.33 px and 1 Defense = 9.5 px on the Storeroom bar (> BAR_TOL = 4 px), every
# integer level is told apart on the bar, and base_from_shown never has two answers.
BASE_LEVELS: Dict[str, Tuple[int, ...]] = {
    ATTACK: (17, 18, 19, 20, 21, 22, 23, 24),
    HEALTH: (38, 43, 48, 53, 54),
    DEFENSE: (10, 11, 12, 13, 14, 15, 16),
    ATTACK_BOOST: (26, 30, 34, 38),
    HEALTH_BOOST: (26, 30, 34, 38),
    DEFENSE_BOOST: (26, 30, 34, 38),
    CRIT_RATE: (35, 40, 45, 50),
    CRIT_DMG: (35, 40, 45, 50),
}

# Exact base increment added by 1 Extreme Calibration gold chip (capped at BASE_LEVELS[stat][-1]).
BASE_STEP: Dict[str, int] = {
    ATTACK: 2,
    HEALTH: 5,
    DEFENSE: 2,
    ATTACK_BOOST: 4,
    HEALTH_BOOST: 4,
    DEFENSE_BOOST: 4,
    CRIT_RATE: 5,
    CRIT_DMG: 5,
}

# Calibration boost values a gold piece can roll, and the chance of each (percent), from the published odds table.
BOOST_VALUES: Tuple[int, ...] = tuple(range(10, 201, 10))
ODDS_PERCENT: Dict[int, int] = dict(zip(BOOST_VALUES, (1, 2, 3, 4, 5, 6, 7, 8, 9, 9, 8, 8, 6, 6, 5, 4, 3, 2, 2, 2)))
MAX_BOOST = 200

# Extra spellings OCR or the game may produce.
_ALIASES = {
    "crit dmg": CRIT_DMG,
    "critical dmg": CRIT_DMG,
    "crit damage": CRIT_DMG,
    "critical damage": CRIT_DMG,
    "crit rate": CRIT_RATE,
    "critical rate": CRIT_RATE,
    "atk": ATTACK,
    "atk%": ATTACK_BOOST,
    "hp": HEALTH,
    "hp boost": HEALTH_BOOST,
    "def": DEFENSE,
    "def boost": DEFENSE_BOOST,
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z% ]+", "", text.lower()).strip()


def canonical_stat(text: str, min_ratio: float = 0.8) -> Optional[str]:
    """Map an OCR'd stat name ("[Attack Boost]", "Crit DMG", "Attack 8oost") to its canonical name.

    Returns None when nothing matches well enough. Exact and alias matches win; otherwise the
    closest name by difflib ratio must reach min_ratio and beat the runner-up clearly, so that
    "Attack" is never confused with "Attack Boost".
    """
    t = _norm(text.replace("[", " ").replace("]", " "))
    if not t:
        return None
    for name in ALL_STATS:
        if t == name.lower():
            return name
    if t in _ALIASES:
        return _ALIASES[t]
    scored = sorted(
        ((difflib.SequenceMatcher(None, t, name.lower()).ratio(), name) for name in ALL_STATS),
        reverse=True,
    )
    best_ratio, best = scored[0]
    second_ratio = scored[1][0]
    if best_ratio >= min_ratio and best_ratio - second_ratio >= 0.08:
        return best
    return None


def is_percent(stat: str) -> bool:
    return stat in PERCENT_STATS


def shown_value(base: int, boost: int) -> int:
    """Value the panel shows for a base and a boost: base x (1 + boost), rounded UP.

    Checked against the game: 17 x 2.2 = 37.4 -> 38; 4.0% x 2.1 = 8.4%; 3.8% x 2.1 = 7.98 -> 8.0%;
    3.4% x 2.6 = 8.84 -> 8.9%; 17 x 2.7 = 45.9 -> 46. Units as in the module docstring.
    """
    if boost < 0:
        raise ValueError("boost must be >= 0")
    num = base * (100 + boost)
    return -(-num // 100)


def base_from_shown(stat: str, shown: int, boost: int) -> Optional[int]:
    """The base level that shows `shown` at `boost`, or None if no level (or more than one) fits."""
    fits = [b for b in BASE_LEVELS[stat] if shown_value(b, boost) == shown]
    return fits[0] if len(fits) == 1 else None


def base_chips_to_max(stat: str, base: Optional[int]) -> Optional[int]:
    """Gold chips needed to raise `base` to the top base level (each chip adds BASE_STEP[stat], capped at max)."""
    levels = BASE_LEVELS.get(stat)
    if base is None or not levels or base not in levels:
        return None
    top = levels[-1]
    if base >= top:
        return 0
    step = BASE_STEP[stat]
    return (top - base + step - 1) // step


def max_level(stat: str) -> int:
    """Number of chip-tiers from the lowest gold base to max (5 for Attack/Health, 4 for all others)."""
    levels = BASE_LEVELS[stat]
    step = BASE_STEP[stat]
    return 1 + (levels[-1] - levels[0] + step - 1) // step


def base_level(stat: str, base: int) -> Optional[int]:
    """1-based tier of a base value (Attack 17 -> 1, 19 -> 2, 21 -> 3, 22/23 -> 4, 24 -> 5), or None."""
    bc = base_chips_to_max(stat, base)
    if bc is None:
        return None
    return max_level(stat) - bc


def base_score(bases: Mapping[str, int]) -> Optional[int]:
    """Base score = levels added up (set piece 3-13, muzzle 4-17). None if any base is unknown."""
    total = 0
    for stat, base in bases.items():
        lvl = base_level(stat, base)
        if lvl is None:
            return None
        total += lvl
    return total


def chips_to_max(stat: str, base: Optional[int], boost: int) -> Optional[int]:
    """Gold chips to take one stat to max base and 200%: base chips plus one per 10%."""
    bc = base_chips_to_max(stat, base)
    if bc is None:
        return None
    return bc + max(0, (MAX_BOOST - boost) // 10)


SHORT = {ATTACK: "ATK", HEALTH: "HP", DEFENSE: "DEF", CRIT_RATE: "CR", CRIT_DMG: "CD",
         ATTACK_BOOST: "ATK%", HEALTH_BOOST: "HP%", DEFENSE_BOOST: "DEF%"}


def short(stat: str) -> str:
    return SHORT.get(stat, stat)


def format_value(stat: str, units: int) -> str:
    if is_percent(stat):
        return "+%d.%d%%" % (units // 10, units % 10)
    return "+%d" % units


def is_valid_boost(value: int, allow_zero: bool = False) -> bool:
    return (allow_zero and value == 0) or value in ODDS_PERCENT


def odds_of(values: Iterable[int]) -> float:
    p = 1.0
    for v in values:
        p *= ODDS_PERCENT[v] / 100.0
    return p


_POSSIBLE_CACHE: Dict[str, frozenset] = {}


def possible_shown(stat: str) -> frozenset:
    """Every value the panel can show for this stat on a gold piece (any base level, boost 0-200%).

    Used to reject OCR reads that can't exist, e.g. '+438' for Attack when the '+' was read as a 4.
    """
    if stat not in _POSSIBLE_CACHE:
        vals = {shown_value(b, k) for b in BASE_LEVELS[stat] for k in (0,) + BOOST_VALUES}
        _POSSIBLE_CACHE[stat] = frozenset(vals)
    return _POSSIBLE_CACHE[stat]