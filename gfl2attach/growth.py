"""Growth Data (Remolding Pattern): import the GrowthDataScanner's inventory.json and pick each doll's best 6.

Data (data/growth/, MIT, Aaron Yu's GrowthDataOptimizer, see SOURCE.txt):
- dolls.json: per doll its slot layout ("allowed_slots": {"Sentinel": 4, "Vanguard": 1, "Bulwark": 1}), element,
  and the 6 Imagoform tiers ("bonuses"), each with the points per class it needs.
- skills.json: every effect by class, with its value per level ("x"; the list's length is the cap).
- relicinfo.json: names of the classes, rarities and dolls.

Game rules used (from community Remolding guides, checked against the game):
- A piece has a type (its class: Bulwark root, Vanguard stem, Support leaf, Sentinel flower), a main effect of
  its own class and 1-2 substats of any class. Every effect level gives one point of that effect's class.
- A doll's 6 slots take pieces of fixed types (her layout). An Imagoform tier turns on when her pieces give at
  least the points it needs in every class.
- An effect's level is the sum over her 6 pieces, but its value stops at the cap. Levels over the cap still
  count as points (OVERCAP_POINTS). Checked in game: "Burn Resistance Lv.5 (1 over)" + Electric Resistance 3
  showed Bulwark 9 in the Imago Factor, and "Onslaught Mastery Lv.5 (1 over)" showed Vanguard 6.
- Core levels (the "Lv.30" box on each preset card): Shoot = Lv30 (tier 4), Bud = Lv45 (tier 5), Blossom = Lv60
  (tier 6). Lower-core dolls (or single-target boss Klukai/Agent on Bud) cap tier priority at their chosen tier
  so they maximize active combat traits instead of chasing locked/unused Blossom points.

The solver, per doll in the planner's order (upgrade list carries first, then team DPS before supports):
1. highest active tier reached,
2. her wanted effects (value x doll-specific weight: active vs. out-of-turn carries, crit-capped carries,
   pure HP/DEF scalers including Liushih's Load Attack HP scaling, sniper vs. close-range traits, AoE vs.
   single-target, OTs-14 Resonance, Support team-wide Unity auras over Healing Boost, and discounting
   non-stacking Unity auras already capped by a higher-priority teammate),
3. more points,
4. fewer lower-rarity pieces.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data", "growth")
CLASSES = ("Sentinel", "Vanguard", "Support", "Bulwark")
SHORT_CLASS = {"Sentinel": "S", "Vanguard": "V", "Support": "Sp", "Bulwark": "B"}
PIECE_NAMES = {"Sentinel": "flower", "Vanguard": "stem", "Support": "leaf", "Bulwark": "root"}
TIERS = ("Embryo", "Seedling", "Sprout", "Shoot", "Bud", "Blossom")
RARITY_RANK = {"T4": 3, "T3": 2, "T2": 1}
OVERCAP_POINTS = True
CORE_LEVELS = (60, 45, 30)

# Built-in Remolding Core entries for dolls not yet in the bundled optimizer data (data/growth/dolls.json)
EXTRA_OPT_DOLLS: Dict[str, dict] = {
    "Agent": {
        "element": "Hydro",
        "allowed_slots": {"Sentinel": 4, "Vanguard": 2, "Support": 0, "Bulwark": 0},
        "bonuses": [
            {"tier": 1, "Sentinel": 5,  "Vanguard": 2, "Support": 0, "Bulwark": 0},
            {"tier": 2, "Sentinel": 8,  "Vanguard": 3, "Support": 0, "Bulwark": 0},
            {"tier": 3, "Sentinel": 9,  "Vanguard": 4, "Support": 0, "Bulwark": 1},
            {"tier": 4, "Sentinel": 11, "Vanguard": 6, "Support": 0, "Bulwark": 2},
            {"tier": 5, "Sentinel": 15, "Vanguard": 7, "Support": 0, "Bulwark": 2},
            {"tier": 6, "Sentinel": 18, "Vanguard": 8, "Support": 0, "Bulwark": 3},
        ],
    },
}


def max_tier_for_core(level: Optional[int]) -> int:
    """Highest Imagoform tier active at this Growth Data core level (Lv.30->Shoot, Lv.45->Bud, Lv.60->Blossom)."""
    lv = 60 if level is None else int(level)
    if lv >= 60:
        return 6
    if lv >= 45:
        return 5
    if lv >= 30:
        return 4
    if lv >= 20:
        return 3
    if lv >= 10:
        return 2
    return 1


# app doll name -> the optimizer's name (others match after removing spaces, dashes and colons)
DOLL_ALIASES = {"Nemesis: Gnosis": "Nemesis Gnosis", "Mosin Nagant": "Mosin-Nagant"}

# Dolls whose primary damage is AoE (benefit from Area Specialization over Pinpoint Specialization)
AOE_DOLLS = {"Agent", "Klukai", "Lind", "Peritya", "Mechty", "Littara", "Lotta", "Koleda", "Basti", "OTs-14", "Asteria"}

# True sustain/tank dolls (Basti stays out of here for stat math because her heals scale off ATK & Corrosion lifesteal)
SUSTAIN_DOLLS = {"Suomi", "Springfield", "Centaureissi", "Cheeta", "Colphne", "Ksenia", "Sabrina", "Groza", "Andoris"}

# Pure HP / DEF scalers: Springfield and Liushih (Load Attack = 20% Max HP) scale off Max HP; Sabrina & Andoris off DEF
HP_SCALERS = {"Springfield", "Liushih", "Suomi", "Colphne", "Cheeta", "Centaureissi"}
PURE_HP_SCALERS = {"Springfield", "Liushih"}
DEF_SCALERS = {"Sabrina", "Andoris", "Groza"}
PURE_DEF_SCALERS = {"Sabrina", "Andoris"}

# Hydro supports who benefit from HP Unity (Matrix Leaf) because both Springfield and Liushih scale off Max HP
HYDRO_SUPPORTS = {"Springfield", "Colphne", "Sabrina"}

# Dolls whose main damage happens out of turn (Support Attacks / Interceptions / Counters): Raid Stance & Ambush Mastery BiS
OUT_OF_TURN_DOLLS = {"Qiongjiu", "Peritya", "Vector", "Jiangyu", "Mosin Nagant", "Makiatto", "Sabrina"}

# Crit-capped or crit-rich carries (Makiatto +40% CR passive, Asteria/Voymastina +30% CR from Crime & Punishment, V6 Klukai)
CRIT_RICH_DOLLS = {"Makiatto", "Asteria", "Voymastina", "Klukai"}

# Weapon-range tendencies: snipers favor Headhunter (>6 tiles); close-range/melee favor CQC Elite (<=5 tiles)
RANGE_SNIPERS = {"Makiatto", "Nemesis: Gnosis", "Cheyanne", "Mosin Nagant", "Nemesis", "Dushevnaya", "Nikketa"}
RANGE_MELEE = {"Klukai", "Voymastina", "Krolik", "Ullrid", "Phaetusa", "Faye", "Daiyan", "Balthilde", "Lind"}

# Multi-element Resonance dolls (OTs-14 banks damage across all elements)
RESONANCE_DOLLS = {"OTs-14"}

# scanner spellings seen or likely -> skills.json names
SKILL_ALIASES = {
    "burn smite": "Burning Smite", "corrosion smite": "Corrosive Smite", "freeze smite": "Freezing Smite",
    "burning boost": "Burn Boost", "corrosive boost": "Corrosion Boost", "freezing boost": "Freeze Boost",
    "follow up strike": "Follow-Up Strike", "shock & awe": "Shock and Awe",
}

# how much 1% of a stat is worth (per role); DMG = damage dealt, etc.
# Community consensus for endgame content: Healing Boost (HEAL_SHIELD) is weak compared to team-wide Unity auras + Fighting Spirit
WEIGHTS_DPS = {"ATK": 1.0, "DMG": 0.9, "CRIT_RATE": 1.1, "CRIT_DMG": 0.65, "HEAL": 0.03, "STABILITY": 0.2,
               "HP": 0.1, "DEF": 0.08, "HEAL_SHIELD": 0.05, "STABILITY_RESTORE": 0.1, "DMG_REFLECT": 0.02,
               "DMG_REDUCTION": 0.1}
WEIGHTS_SUPPORT = {"ATK": 0.55, "DMG": 0.55, "CRIT_RATE": 0.25, "CRIT_DMG": 0.15, "HEAL": 0.2, "STABILITY": 0.1,
                   "HP": 0.7, "DEF": 0.5, "HEAL_SHIELD": 0.35, "STABILITY_RESTORE": 0.2, "DMG_REFLECT": 0.05,
                   "DMG_REDUCTION": 0.35}
# Hybrid weights for offensive buffers / sub-DPS tagged Support (Yoohee, Basti, Vector, etc.)
WEIGHTS_BUFFER = {"ATK": 0.9, "DMG": 0.85, "CRIT_RATE": 0.9, "CRIT_DMG": 0.55, "HEAL": 0.05, "STABILITY": 0.2,
                  "HP": 0.2, "DEF": 0.15, "HEAL_SHIELD": 0.08, "STABILITY_RESTORE": 0.15, "DMG_REFLECT": 0.05,
                  "DMG_REDUCTION": 0.18}

# Per-doll solve cache: avoids re-running beam search for unchanged dolls when editing formations in the Planner
_SOLVE_CACHE: Dict[tuple, "Build"] = {}
_SOLVE_CACHE_LOCK = threading.Lock()
_SOLVE_CACHE_MAX = 512


def _load(name: str):
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)


@lru_cache(maxsize=1)
def data() -> dict:
    skills = _load("skills.json")
    by_name: Dict[str, dict] = {}
    for cls, effs in skills.items():
        for n, e in effs.items():
            e = dict(e)
            e["class"] = cls
            e["name"] = n
            e["cap"] = len(e["x"])
            by_name[n] = e
    info = _load("relicinfo.json")
    # effects relicinfo lists but skills.json has no values for (e.g. Melee Countermeasures): known, so the
    # piece still counts for points, with no value of its own
    for cls, v in info.get("RELIC_TYPES", {}).items():
        names = [(n, None) for n in v.get("main_skills", [])] + list(v.get("aux_skills", {}).items())
        for n, cap in names:
            for nn in ([n.replace("{Element}", el) for el in info.get("ELEMENTS", [])] if "{Element}" in n else [n]):
                if nn not in by_name:
                    c = int(cap) if cap else 6
                    by_name[nn] = {"name": nn, "class": cls, "cap": c, "x": [0.0] * c, "stat": None,
                                   "element": "none", "no_values": True}
    dolls = _load("dolls.json")
    for name, entry in EXTRA_OPT_DOLLS.items():
        if name not in dolls:
            dolls[name] = entry
    return {"dolls": dolls, "skills": by_name, "info": info}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def opt_doll(name: str) -> Optional[dict]:
    """The optimizer's entry for one of the app's dolls, or None (e.g. Kuro isn't in it yet)."""
    dolls = data()["dolls"]
    n = DOLL_ALIASES.get(name, name)
    if n in dolls:
        return dolls[n]
    k = _norm(n)
    for dn, d in dolls.items():
        if _norm(dn) == k:
            return d
    return None


def skill_name(raw: str) -> Optional[str]:
    """skills.json's name for a scanner's effect name, or None if it can't be matched safely."""
    sk = data()["skills"]
    t = re.sub(r"\s+", " ", (raw or "").strip())
    if t in sk:
        return t
    low = t.lower().replace("-", " ")
    if low in SKILL_ALIASES:
        return SKILL_ALIASES[low]
    for n in sk:
        if _norm(n) == _norm(t):
            return n
    m = difflib.get_close_matches(t, list(sk), n=1, cutoff=0.88)
    return m[0] if m else None


# ---- pieces ------------------------------------------------------------------------------------------
@dataclass
class GPiece:
    idx: int                               # 1-based place in the imported file
    type: str                              # class: Sentinel / Vanguard / Support / Bulwark
    rarity: str                            # T4 gold, T3 purple, T2 blue
    main: str
    main_level: int
    aux: List[Tuple[str, int]]
    equipped: Optional[str] = None         # who wears it in the Refitting Room (scanner's "equipped")
    total_level: Optional[int] = None
    problems: List[str] = field(default_factory=list)

    @property
    def levels(self) -> Dict[str, int]:
        c: Counter = Counter()
        c[self.main] += self.main_level
        for n, lv in self.aux:
            c[n] += lv
        return dict(c)

    @property
    def points(self) -> int:
        return self.main_level + sum(lv for _, lv in self.aux)

    def describe(self) -> str:
        sub = ", ".join("%s %d" % (n, lv) for n, lv in self.aux)
        return "%s %s: %s %d%s" % (self.rarity, PIECE_NAMES.get(self.type, self.type), self.main, self.main_level,
                                    (" + " + sub) if sub else "")

    def ident(self) -> str:
        """Content signature (pieces have no IDs); equal pieces are interchangeable."""
        return "%s|%s|%s %d|%s" % (self.type, self.rarity, self.main, self.main_level,
                                   ";".join("%s %d" % a for a in sorted(self.aux)))


def parse_inventory(obj) -> Tuple[List[GPiece], List[str]]:
    """Pieces from the scanner's JSON (a list of pieces, or {"relics": [...]} / {"inventory": [...]}).
    Returns (pieces, problems). A piece with a name that can't be matched is kept but flagged, and the
    solver leaves it out."""
    if isinstance(obj, dict):
        for k in ("relics", "inventory", "items", "data"):
            if isinstance(obj.get(k), list):
                obj = obj[k]
                break
    if not isinstance(obj, list):
        return [], ["the file isn't a list of pieces"]
    sk = data()["skills"]
    out: List[GPiece] = []
    problems: List[str] = []
    for i, r in enumerate(obj, 1):
        if not isinstance(r, dict):
            problems.append("entry %d isn't a piece" % i)
            continue
        typ = str(r.get("type", "")).strip().capitalize()
        rar = str(r.get("rarity", "")).strip().upper()
        ms = r.get("main_skill") or {}
        p = GPiece(i, typ, rar, "", 0, [], equipped=(r.get("equipped") or None), total_level=r.get("total_level"))
        if typ not in CLASSES:
            p.problems.append("type %r" % r.get("type"))
        if rar not in RARITY_RANK:
            p.problems.append("rarity %r" % r.get("rarity"))
        mn = skill_name(str(ms.get("name", "")))
        if mn is None:
            p.problems.append("main %r unknown" % ms.get("name"))
            p.main = str(ms.get("name", "?"))
        else:
            p.main = mn
            if sk[mn]["class"] != typ and typ in CLASSES:
                p.problems.append("main %s isn't a %s effect" % (mn, typ))
        try:
            p.main_level = int(ms.get("level", 0))
        except (TypeError, ValueError):
            p.problems.append("main level %r" % ms.get("level"))
        for a in r.get("aux_skills") or []:
            an = skill_name(str(a.get("name", "")))
            try:
                lv = int(a.get("level", 0))
            except (TypeError, ValueError):
                lv = 0
                p.problems.append("level of %r" % a.get("name"))
            if an is None:
                p.problems.append("substat %r unknown" % a.get("name"))
                continue
            p.aux.append((an, lv))
        if p.total_level is not None and not p.problems and p.points != p.total_level:
            p.problems.append("levels add up to %d, the file says %s" % (p.points, p.total_level))
        if p.problems:
            problems.append("piece %d: %s" % (i, "; ".join(p.problems)))
        out.append(p)
    return out, problems


def load_inventory_file(path: str) -> Tuple[List[GPiece], List[str]]:
    with open(path, encoding="utf-8-sig") as f:
        return parse_inventory(json.load(f))


def piece_from_row(r: dict) -> GPiece:
    return GPiece(r["idx"], r["type"], r["rarity"], r["main"], r["main_level"], [tuple(a) for a in r["aux"]],
                  r.get("equipped"), r.get("total_level"), r["problems"] or [])


def piece_record(p: GPiece) -> dict:
    return dict(idx=p.idx, type=p.type, rarity=p.rarity, main=p.main, main_level=p.main_level,
                aux=[list(a) for a in p.aux], equipped=p.equipped, total_level=p.total_level, problems=p.problems)


# ---- one doll's build --------------------------------------------------------------------------------
@dataclass
class Build:
    doll: str
    layout: Dict[str, int]
    pieces: List[GPiece]
    tier: int                              # 0 = none, 6 = Blossom
    points: Dict[str, int]                 # per class (capped levels)
    need: Dict[str, int]                   # highest active tier's needs
    effects: Dict[str, Tuple[int, int, float]]   # name -> (level counted, cap, value)
    score: float
    over_cap: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    support: bool = False                  # weighed as a support rather than a damage dealer
    core_level: int = 60                   # 30 (Shoot cap), 45 (Bud cap), or 60 (Blossom)

    @property
    def tier_name(self) -> str:
        return TIERS[self.tier - 1] if self.tier else "none"

    def points_text(self) -> str:
        return ", ".join("%s %d/%d" % (SHORT_CLASS[c], self.points.get(c, 0), self.need.get(c, 0))
                         for c in CLASSES if self.need.get(c, 0) or self.points.get(c, 0))

    def short(self) -> str:
        if not self.pieces:
            return "Growth Data: no pieces"
        return "Growth Data: %s (%s)" % (self.tier_name, self.points_text())


def tier_needs(d: dict) -> List[Dict[str, int]]:
    out = []
    for b in sorted(d["bonuses"], key=lambda b: b["tier"]):
        out.append({c: int(b.get(c, 0)) for c in CLASSES})
    return out


def doll_weights(d: dict, support: bool, name: str, team_unity: Optional[Dict[str, int]] = None,
                 general_mode: bool = False) -> Dict[str, float]:
    """Weight per effect name for this doll: accounts for role, HP/DEF scaling (including Liushih),
    crit-capping, active vs. out-of-turn damage, AoE vs. single-target, weapon range, Resonance,
    Bossing vs. General, and Support team-wide Unity auras."""
    if support:
        w = dict(WEIGHTS_SUPPORT if name in SUSTAIN_DOLLS else WEIGHTS_BUFFER)
    else:
        w = dict(WEIGHTS_DPS)
    # 1. Pure HP/DEF scalers (Springfield, Liushih, Sabrina, Andoris) & crit-capped carries
    if name in PURE_HP_SCALERS:
        w["HP"] = 1.15
        w["ATK"] = 0.15 if name == "Liushih" else 0.05
    elif name in HP_SCALERS and support:
        w["HP"] = 0.95
    if name in PURE_DEF_SCALERS:
        w["DEF"] = 1.15
        w["ATK"] = 0.05
    elif name in DEF_SCALERS and support:
        w["DEF"] = 0.95
    if name in CRIT_RICH_DOLLS:
        w["CRIT_RATE"] = 0.55
        w["CRIT_DMG"] = 0.80
    # Asteria & OTs-14 scale team buffs directly off their initial ATK and Crit DMG
    if name in ("OTs-14", "Asteria"):
        w["ATK"] = 1.2
        w["CRIT_DMG"] = 0.95

    el = d.get("element")
    aoe = name in AOE_DOLLS
    oot = name in OUT_OF_TURN_DOLLS
    sniper = name in RANGE_SNIPERS
    melee = name in RANGE_MELEE
    resonance = name in RESONANCE_DOLLS
    hydro_sup = name in HYDRO_SUPPORTS
    unity_have = team_unity or {}
    out = {}
    for n, e in data()["skills"].items():
        v = w.get(e.get("stat"), 0.0)
        ee = e.get("element", "none")
        if ee not in (None, "none", el):
            if resonance and e.get("stat") != "DEF":
                v *= 0.85                                      # OTs-14 deals Resonance across phases
            else:
                v = v * 0.5 if e.get("stat") == "DEF" else 0.0
        at = e.get("attackType")
        if at == "aoe" and not aoe:
            v *= 0.3
        elif at == "single" and aoe:
            v *= 0.25
        low = n.lower()
        # 2. Out-of-turn (Raid Stance / Ambush Mastery) vs. Active-turn (Onslaught Stance / Onslaught Mastery)
        if "raid stance" in low or "ambush mastery" in low:
            v *= 1.25 if oot else 0.25
        elif "onslaught" in low:
            v *= 0.65 if oot else 1.15
        # 3. Range-conditional traits: Headhunter (>6 tiles) vs. CQC Elite (<=5 tiles)
        if "headhunter" in low:
            if sniper:
                v *= 1.2
            elif melee:
                v *= 0.2
        elif "cqc elite" in low:
            if melee:
                v *= 1.2
            elif sniper:
                v *= 0.25
        # 4. Bossing vs. General content (Thronebreaker only works on Boss units)
        if "thronebreaker" in low and general_mode:
            v *= 0.2
        # 5. Team-wide Unity auras (top priority on Supports until capped by a teammate; HP Unity BiS on Hydro)
        if "unity" in low:
            if unity_have.get(n, 0) >= e.get("cap", 6):
                v *= 0.1
            elif support:
                if "hp unity" in low:
                    v = max(v, 1.1) * (1.6 if hydro_sup else 0.6)
                elif "attack unity" in low:
                    v = max(v, 1.0) * (1.2 if hydro_sup else 1.65)
                elif v > 0:
                    v *= 1.5
        out[n] = v
    return out


class Evaluator:
    def __init__(self, name: str, d: dict, support: bool, team_unity: Optional[Dict[str, int]] = None,
                 max_tier: int = 6, general_mode: bool = False):
        self.name = name
        self.d = d
        self.needs = tier_needs(d)
        self.max_tier = max(1, min(len(self.needs) or 6, int(max_tier)))
        self.w = doll_weights(d, support, name, team_unity, general_mode=general_mode)
        self.sk = data()["skills"]

    def totals(self, pieces: Iterable[GPiece]):
        lv: Dict[str, int] = {}
        for p in pieces:
            lv[p.main] = lv.get(p.main, 0) + p.main_level
            for n, l in p.aux:
                lv[n] = lv.get(n, 0) + l
        pts: Dict[str, int] = {}
        score = 0.0
        sk = self.sk
        w = self.w
        for n, l in lv.items():
            e = sk[n]
            cap = e["cap"]
            c = l if l < cap else cap
            cls = e["class"]
            pts[cls] = pts.get(cls, 0) + (l if OVERCAP_POINTS else c)
            if c > 0:
                score += w.get(n, 0.0) * e["x"][c - 1]
        return lv, pts, score

    def tier(self, pts: Dict[str, int]) -> int:
        t = 0
        for i, need in enumerate(self.needs[:self.max_tier], 1):
            if all(pts.get(c, 0) >= v for c, v in need.items()):
                t = i
            else:
                break
        return t

    def key(self, pieces: Sequence[GPiece]) -> tuple:
        lv, pts, score = self.totals(pieces)
        low = sum(1 for p in pieces if p.rarity != "T4")
        return (self.tier(pts), round(score, 4), sum(pts.values()), -low)

    def partial(self, pieces: Sequence[GPiece]) -> float:
        """Beam priority of an unfinished build: missing points for the highest active tier weigh most."""
        lv, pts, score = self.totals(pieces)
        need = self.needs[self.max_tier - 1] if self.needs else {}
        deficit = sum(max(0, v - pts.get(c, 0)) for c, v in need.items())
        return -deficit * 3.0 + score + 0.05 * sum(pts.values())

    def build(self, pieces: Sequence[GPiece], layout: Dict[str, int], core_level: int = 60) -> Build:
        lv, pts, score = self.totals(pieces)
        effects = {}
        over = []
        for n, l in sorted(lv.items(), key=lambda kv: -self.w.get(kv[0], 0) * kv[1]):
            e = self.sk[n]
            c = min(l, e["cap"])
            if l > e["cap"]:
                over.append("%s %d over its cap %d" % (n, l, e["cap"]))
            effects[n] = (c, e["cap"], e["x"][c - 1] if c else 0.0)
        target_need = self.needs[self.max_tier - 1] if self.needs else {}
        return Build(self.name, dict(layout), list(pieces), self.tier(pts), dict(pts),
                     target_need, effects, score, over, core_level=core_level)


def _single(ev: Evaluator, p: GPiece, need: Dict[str, int]) -> float:
    s = 0.0
    for n, l in p.levels.items():
        e = ev.sk[n]
        if need.get(e["class"], 0):
            s += l
        s += 0.5 * ev.w.get(n, 0.0) * e["x"][min(l, e["cap"]) - 1] if l else 0.0
    return s + 0.1 * RARITY_RANK.get(p.rarity, 0)


def solve_doll(name: str, d: dict, pool: Sequence[GPiece], support: bool, beam: int = 160, per_type: int = 36,
               per_aux: int = 6, team_unity: Optional[Dict[str, int]] = None, core_level: int = 60,
               general_mode: bool = False) -> Build:
    """Best 6 pieces for one doll from `pool` (pieces already free for her)."""
    max_t = max_tier_for_core(core_level)
    ev = Evaluator(name, d, support, team_unity=team_unity, max_tier=max_t, general_mode=general_mode)
    layout = {c: int(n) for c, n in d["allowed_slots"].items() if int(n) > 0}
    need = ev.needs[ev.max_tier - 1] if ev.needs else {}
    by_type: Dict[str, List[GPiece]] = {c: [] for c in layout}
    for p in pool:
        if p.type in by_type and not p.problems:
            by_type[p.type].append(p)
    for c in by_type:
        by_type[c].sort(key=lambda p: -_single(ev, p, need))
    rank = {id(p): i for lst in by_type.values() for i, p in enumerate(lst)}
    short: Dict[str, List[GPiece]] = {}
    for c, lst in by_type.items():
        cap_twins = layout[c]
        keep: List[GPiece] = []
        seen: Set[int] = set()
        twin_cnt: Dict[str, int] = {}
        for p in lst:
            if len(keep) >= per_type:
                break
            sig = p.ident()
            if twin_cnt.get(sig, 0) >= cap_twins:
                continue
            twin_cnt[sig] = twin_cnt.get(sig, 0) + 1
            keep.append(p)
            seen.add(id(p))
        for cls in CLASSES:
            k = 0
            for p in lst:
                if k >= per_aux:
                    break
                if id(p) in seen:
                    continue
                sig = p.ident()
                if twin_cnt.get(sig, 0) >= cap_twins:
                    continue
                if any(ev.sk[n]["class"] == cls for n, _ in p.aux):
                    twin_cnt[sig] = twin_cnt.get(sig, 0) + 1
                    keep.append(p)
                    seen.add(id(p))
                    k += 1
        short[c] = keep
    slots: List[str] = []
    for c in sorted(layout, key=lambda c: -layout[c]):
        slots += [c] * layout[c]
    states: List[Tuple[GPiece, ...]] = [()]
    for c in slots:
        nxt: Dict[Tuple[int, ...], Tuple[GPiece, ...]] = {}
        for st in states:
            used = {id(p) for p in st}
            last = max((rank[id(p)] for p in st if p.type == c), default=-1)
            for p in short[c]:
                if id(p) in used:
                    continue
                if rank[id(p)] <= last:
                    continue
                s2 = st + (p,)
                k = tuple(sorted(id(x) for x in s2))
                if k not in nxt:
                    nxt[k] = s2
        if not nxt:
            continue
        states = sorted(nxt.values(), key=lambda s: -ev.partial(s))[:beam]
    best = list(max(states, key=ev.key)) if states else []
    for _ in range(6):
        cur = ev.key(best)
        improved = False
        for i in range(len(best)):
            used = {id(p) for p in best}
            for p in by_type[best[i].type]:
                if id(p) in used:
                    continue
                trial = best[:i] + [p] + best[i + 1:]
                k = ev.key(trial)
                if k > cur:
                    best, cur, improved = trial, k, True
                    used = {id(x) for x in best}
        if not improved:
            break
    order = {c: i for i, c in enumerate(CLASSES)}
    best.sort(key=lambda p: (order.get(p.type, 9), -p.points))
    b = ev.build(best, layout, core_level=core_level)
    b.support = support
    missing = {c: n - sum(1 for p in best if p.type == c) for c, n in layout.items()}
    for c, n in missing.items():
        if n > 0:
            b.notes.append("%d %s slot%s left empty: no free %s" % (n, PIECE_NAMES[c], "s" if n > 1 else "",
                                                                    PIECE_NAMES[c]))
    return b


# ---- the whole roster --------------------------------------------------------------------------------
@dataclass
class GrowthPlan:
    builds: Dict[str, Build]
    order: List[str]
    skipped: Dict[str, str]                   # doll -> why there's no build
    pieces: List[GPiece]
    problems: List[str]
    users: Dict[int, List[str]]               # piece idx -> dolls whose build uses it


def plan(pieces: Sequence[GPiece], order: Sequence[str], mates: Dict[str, Set[str]],
         support_of: Dict[str, bool], core_levels: Optional[Dict[str, int]] = None) -> GrowthPlan:
    builds: Dict[str, Build] = {}
    skipped: Dict[str, str] = {}
    users: Dict[int, List[str]] = {}
    good = [p for p in pieces if not p.problems]
    pieces_sig = tuple((p.idx, p.type, p.rarity, p.main, p.main_level, tuple(p.aux)) for p in good)
    cores = core_levels or {}
    for name in order:
        d = opt_doll(name)
        if d is None:
            skipped[name] = "not in the optimizer's data yet"
            continue
        blocked: Set[int] = set()
        team_unity: Dict[str, int] = {}
        for m in mates.get(name, set()):
            if m in builds:
                blocked |= {p.idx for p in builds[m].pieces}
                for eff_name, (lv, _, _) in builds[m].effects.items():
                    if "unity" in eff_name.lower():
                        team_unity[eff_name] = max(team_unity.get(eff_name, 0), lv)
        sup = bool(support_of.get(name, False))
        clv = int(cores.get(name, 60))
        ck = (pieces_sig, name, sup, clv, frozenset(blocked), tuple(sorted(team_unity.items())))
        with _SOLVE_CACHE_LOCK:
            b = _SOLVE_CACHE.get(ck)
        if b is None:
            pool = [p for p in good if p.idx not in blocked]
            b = solve_doll(name, d, pool, sup, team_unity=team_unity, core_level=clv)
            with _SOLVE_CACHE_LOCK:
                if len(_SOLVE_CACHE) >= _SOLVE_CACHE_MAX:
                    _SOLVE_CACHE.clear()
                _SOLVE_CACHE[ck] = b
        builds[name] = b
        for p in b.pieces:
            users.setdefault(p.idx, []).append(name)
    probs = ["%d piece%s couldn't be read fully and are left out" % (len(pieces) - len(good),
                                                                      "" if len(pieces) - len(good) == 1 else "s")] \
        if len(good) < len(pieces) else []
    return GrowthPlan(builds, list(order), skipped, list(pieces), probs, users)


def plan_for_state(pieces: Sequence[GPiece], st: dict) -> GrowthPlan:
    """Planner state (formations, upgrade list, tags) -> a plan for every doll in a team."""
    from . import planner as P
    forms = st.get("formations", [])
    order = P.doll_order(st, forms)
    mates: Dict[str, Set[str]] = {}
    for f in forms:
        names = [s[0] for s in f.get("slots", []) if s and s[0]]
        for n in names:
            mates.setdefault(n, set()).update(x for x in names if x != n)
    ref = P.reference().get("dolls", {})
    support_of = {}
    for n in order:
        cls = (ref.get(n) or {}).get("class", "")
        support_of[n] = P.doll_role(n, st, cls) == P.ROLE_SUPPORT
    in_team = [n for n in order if n in mates]
    return plan(pieces, in_team, mates, support_of, core_levels=st.get("core_levels"))