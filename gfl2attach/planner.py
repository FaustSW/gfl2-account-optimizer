"""Team planner: formations, one attachment kit per doll, ranked pieces per slot, how to find a piece in
the game, and what to calibrate next. Read only: it plans from the Storeroom scan and never clicks.

Rules:
- A formation has 6 slots: up to 5 deploy, the 6th is an open optional sustain slot (or empty). The loadout
  (weapon + attachments) belongs to the formation slot, and the only rule is no weapon or attachment twice
  inside one formation. Across formations anything can be reused, so each doll gets one kit, used in every
  formation she's in, and dolls that never share a formation can share pieces.
- A kit is the weapon type's muzzle-type piece (4 stats, no set: "AR Muzzle", "Blade Edge") plus 3 pieces
  of one set, one in each of the weapon type's 3 set slots.
- Best-in-slot sets only: a doll's set slots get pieces only when a full 3-piece set of her best set (the
  top-valued set below, or the one picked with "Use this set") is free for her. Otherwise they stay empty
  ("use off piece until farmed") and nothing of that set is recommended or queued: no fallback sets, no
  partial sets (Voymastina's set is Close Assault, never Phase Strike). Muzzles have no set, so they're
  unaffected.
- Only the dolls on the investment list (the roster's upgrade order) get upgrades; everyone else gets the
  best pieces left, as they are.
- Priority order (doll_order): the investment list first, then by formation rank, with damage dealers ahead
  of buffers and sustains (a buffer that acts first in slot 1 shouldn't take gear from the main damage
  dealer in slot 4). Weapons, attachments, keys and Growth Data all follow this order.
- Weapons (plan_weapons): handed out in priority order. When a higher-priority doll joins a team, she
  gets her best owned weapon and a lower-priority teammate who wanted it moves to her next-best one.
- Ranking of pieces for a doll's slot: stat fit first (the stats she wants, in her priority order), so no
  resources go into pieces with the wrong stats; then pieces already done (at the stop, 460% set / 580%
  muzzle, every stat 100%+); then the best base (each missing base level costs a gold chip later); then
  calibration progress.
- Per-doll exceptions to the reference sheet (weapons, sets, stats) are in the *_OVERRIDES tables below.
"""
from __future__ import annotations

import copy
import itertools
import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import engine as E
from . import stats as S
from .scan import CARRIED, EXTREME_NOTE

HERE = os.path.dirname(os.path.abspath(__file__))
DOLLS_JSON = os.path.join(HERE, "data", "dolls.json")

PHASE_SETS = ("Corrosion Boost", "Burn Boost", "Hydro Boost", "Freeze Boost", "Electric Boost")
RANK_WEIGHTS = (1.0, 0.75, 0.55, 0.4, 0.3, 0.2)
GOLD_PER_ROLL = 20000
TOP_N = 7                                   # candidates shown per slot

ROLE_CARRY = "carry"
ROLE_SUPPORT = "support"
ROLE_ASIS = "as is"
ROLES = (ROLE_CARRY, ROLE_SUPPORT, ROLE_ASIS)
ROLE_TEXT = {ROLE_CARRY: "Carry: 460/580 rule", ROLE_SUPPORT: "Support: one orange roll, kept",
             ROLE_ASIS: "As is: not calibrated"}
SUPPORT_CLASSES = ("Support", "Bulwark")     # healers, buffers and tanks by default
SUSTAIN_PRIORITY_LAST = {"Suomi", "Springfield", "Centaureissi", "Cheeta", "Colphne", "Ksenia",
                         "Sabrina", "Groza", "Andoris"}

# Slots per weapon type, from the Region list of the game's Storeroom filter:
# the muzzle-type slot (4 stats, no set) first, then the 3 set slots.
KNOWN_SLOTS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "AR": ("AR Muzzle", ("AR Sight", "AR Underbarrel", "AR Foregrip")),
    "SMG": ("SMG Muzzle", ("SMG Sight", "SMG Underbarrel", "SMG Foregrip")),
    "MG": ("MG Muzzle", ("MG Sight", "MG Underbarrel", "MG Bipod")),
    "RF": ("RF Muzzle", ("RF Sight", "RF Underbarrel", "RF Bipod")),
    "SG": ("SG Muzzle", ("SG Sight", "SG Link", "SG Latch")),
    "HG": ("HG Muzzle", ("HG Sight", "HG Link", "HG Latch")),
    "Blade": ("Blade Edge", ("Blade Adjuster", "Special Link", "Special Latch")),
}
COMPLETE_BONUS = 10.0
SET_WEIGHT = 2.0
DONE_TIE = 0.003
BASE_TIE = 0.0005

WEAPON_ALIASES = {"AK-15": "6P71", "Crowned Jackelope": "Crowned Jackalope", "Njoror": "Njörðr",
                  "Njordr": "Njörðr", "Omen's Key": "Key of Omens",
                  "Ominious Key": "Key of Omens", "Ominous Key": "Key of Omens"}

# Reference entries for dolls not yet in data/dolls.json (released on the Chinese server first)
EXTRA_DOLLS = {
    "Agent": {
        "class": "Sentinel",
        "element": "Hydro",
        "weapon_type": "MG",
        "stats": [S.ATTACK_BOOST, S.ATTACK, S.CRIT_RATE, S.CRIT_DMG],
        "sets": [{"set": "Hydro Boost"}, {"set": "Close Assault"}, {"set": "Phase Strike"}],
        "weapons": ["Key of Omens", "Njörðr", "Mjölnir"],
    },
}
EXTRA_WEAPONS = {
    "Key of Omens": {"type": "MG", "rarity": "5*"},
}

# ---- Your roster ------------------------------------------------------------------------------------
# Which dolls and weapons you own, who gets upgrades first, and the starting formations all come from a
# roster file, so nothing about one particular account lives in the code. The app reads data/roster.json
# next to the database if you have made one, otherwise the example roster shipped in
# gfl2attach/data/roster.example.json (one Corrosion team at V0R1). Formation edits made in the Planner tab
# are saved separately in data/planner.json and win over the roster's starting formations.
ROSTER_EXAMPLE = os.path.join(HERE, "data", "roster.example.json")
ROSTER_FILE = os.path.join(os.path.dirname(HERE), "data", "roster.json")


def _load_roster() -> dict:
    path = ROSTER_FILE if os.path.exists(ROSTER_FILE) else ROSTER_EXAMPLE
    with open(path, encoding="utf-8") as f:
        return json.load(f)


_ROSTER = _load_roster()
OWNED_DOLLS: Dict[str, str] = dict(_ROSTER.get("dolls", {}))              # name -> level, e.g. "V0R1"
PLANNED_DOLLS: Dict[str, str] = dict(_ROSTER.get("planned_dolls", {}))    # not owned yet, but planned for
OWNED_WEAPONS: Dict[str, int] = dict(_ROSTER.get("weapons", {}))          # name -> copies owned
PLANNED_WEAPONS: Dict[str, int] = dict(_ROSTER.get("planned_weapons", {}))
INVESTMENT: List[str] = list(_ROSTER.get("investment", []))               # upgrade order, carries only

# Weapon preferences that differ from the reference sheet's order, based on community damage tests:
# - Asteria: 6P71 edges out Compass of Repentance (about 2%) thanks to higher base Attack.
# - Agent: Key of Omens, then Njörðr. Optical Illusion's Crit Rate substat overcaps her and loses damage.
# - Yoohee: Golden Melody / Planeta beat Guerno (higher base Attack for her heals and damage).
# - Mityl and Lainie (SMG): Svarog / Classified Manuscript.
WEAPON_OVERRIDES: Dict[str, List[str]] = {
    "Asteria": ["6P71", "Capitoline", "Compass of Repentance", "Planeta", "Golden Melody", "Skylla"],
    "Agent": ["Key of Omens", "Njörðr", "Mjölnir"],
    "Yoohee": ["Golden Melody", "Planeta", "6P71", "Skylla", "Capitoline", "Chernobog"],
    "Sharkry": ["Planeta", "Golden Melody", "Skylla", "6P71", "Capitoline", "Chernobog"],
    "Mityl": ["Svarog", "Classified Manuscript"],
    "Lainie": ["Svarog", "Classified Manuscript"],
    "Andoris": ["Golden Melody", "Planeta", "Chernobog", "Skylla", "6P71"],
}

# Attachment set preferences, best first with a relative value, where the reference sheet is out of date:
# - OTs-14 deals Resonance damage, so any +20% phase set counts fully for her. Corrosion Boost comes first:
#   it matches the Corrosion teams she usually plays in, and a set of a different element than her teammates'
#   can be overwritten by their stronger buff. Phase Strike is the fallback that always works.
# - Agent: Hydro Boost first, Close Assault as the general fallback (her clones are not summons, so Summon
#   Boost does nothing for them).
# - Tololo: Hydro Boost until her second Expansion Key, then Summon Boost (pick it with "Use this set").
# - Leva (SMG): Close Assault. Andoris (AR): Summon Boost for damage, Allay Support for pure tanking.
SET_OVERRIDES: Dict[str, List[Tuple[str, float]]] = {
    "Agent": [("Hydro Boost", 1.0), ("Close Assault", 0.9), ("Phase Strike", 0.75)],
    "OTs-14": [("Corrosion Boost", 1.0)] + [(s, 0.95) for s in PHASE_SETS if s != "Corrosion Boost"]
              + [("Phase Strike", 0.9), ("Close Assault", 0.8)],
    "Asteria": [("Close Assault", 1.0), ("Physical Boost", 0.9)],
    "Voymastina": [("Close Assault", 1.0), ("Physical Boost", 0.9)],
    "Yoohee": [("Physical Boost", 1.0), ("Phase Strike", 0.85)],
    "Lainie": [("Physical Boost", 1.0), ("Close Assault", 0.85)],
    "Cheyanne": [("Physical Boost", 1.0), ("Phase Strike", 0.85)],
    "Leva": [("Close Assault", 1.0), ("Electric Boost", 0.95)],
    "Koleda": [("Summon Boost", 1.0), ("Hydro Boost", 0.85)],
    "Mityl": [("Summon Boost", 1.0), ("Hydro Boost", 0.85)],
    "Liushih": [("Summon Boost", 1.0), ("Close Assault", 0.85)],
    "Springfield": [("Summon Boost", 1.0), ("Hydro Boost", 0.8)],
    "Tololo": [("Hydro Boost", 1.0), ("Summon Boost", 0.95), ("Phase Strike", 0.75)],
    "Qiongjiu": [("Burn Boost", 1.0), ("Tactical Calculus", 0.98), ("Phase Strike", 0.75)],
    "Sharkry": [("Burn Boost", 1.0), ("Phase Strike", 0.75)],
    "Nemesis: Gnosis": [("Corrosion Boost", 1.0)],
    "Suomi": [("Freeze Boost", 1.0), ("Phase Strike", 0.95)],
    "Centaureissi": [("Burn Boost", 1.0), ("Emergency Repair", 0.9), ("Phase Strike", 0.85)],
    "Andoris": [("Summon Boost", 1.0), ("Allay Support", 0.95), ("Electric Boost", 0.9)],
    "Lenna": [("Electric Boost", 1.0), ("Phase Strike", 0.95)],
    "Jiangyu": [("Electric Boost", 1.0), ("Phase Strike", 0.95)],
    "Belka": [("Electric Boost", 1.0), ("Phase Strike", 0.95)],
    "Mosin Nagant": [("Electric Boost", 1.0), ("Phase Strike", 0.95)],
}

# Stat priorities that differ from the usual Attack-first order.
# Liushih's Load Attack replaces ATK with 20% Max HP for both multiplier and penetration (600 initial ATK cap
# is reached naturally with any RF equipped), so she takes HP% > HP > CR > CD just like Springfield.
STAT_OVERRIDES: Dict[str, List[str]] = {
    "Liushih": [S.HEALTH_BOOST, S.HEALTH, S.CRIT_RATE, S.CRIT_DMG],
    "Springfield": [S.HEALTH_BOOST, S.HEALTH, S.CRIT_RATE, S.CRIT_DMG],
    "Sabrina": [S.DEFENSE_BOOST, S.DEFENSE, S.HEALTH_BOOST, S.HEALTH],
}

# Carries with +30% to +40% Crit Rate from their own skills already reach 100% Crit Rate in combat with a
# muzzle, keys and calibrated set pieces. Extreme Calibration therefore skips Crit Rate gold chips on their
# 3-stat set pieces. Muzzles are shared between carries, so they still get Crit Rate maxed.
CRIT_CAP_SKIP_SET_CR = frozenset({"Asteria", "Voymastina", "Makiatto", "Liushih"})

# Starting formations come from the roster file. A formation's slot order is its autoplay action order,
# and slot 6 is an optional sustain slot.
DEFAULT_FORMATIONS: List[dict] = list(_ROSTER.get("formations", []))
DEFAULT_GROUPS: Dict[str, List[str]] = dict(_ROSTER.get("groups", {}))

# Cache of the latest scan with the app's calibrations applied, so editing a formation doesn't re-read the database
_DB_CACHE: Dict[str, object] = {}


def clear_db_cache() -> None:
    _DB_CACHE.clear()


def default_state() -> dict:
    return {"formations": copy.deepcopy(DEFAULT_FORMATIONS), "investment": list(INVESTMENT),
            "groups": copy.deepcopy(DEFAULT_GROUPS), "pins": {}, "sets": {},
            "roles": {},
            "extra": [],
            "extreme_done": [],
            "key_reserve": {},
            "apc_codes": {},
            "apc_move": {},
            "fixed_keys": {},
            "fixed_keys_form": {},
            "core_levels": {}}


def doll_role(name: str, st: dict, cls: str = "") -> str:
    if name in st.get("investment", []):
        return ROLE_CARRY
    r = st.get("roles", {}).get(name)
    if r in (ROLE_SUPPORT, ROLE_ASIS):
        return r
    return ROLE_SUPPORT if cls in SUPPORT_CLASSES else ROLE_ASIS


def load_state(path: str) -> dict:
    st = default_state()
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        for k in st:
            if k in saved:
                st[k] = saved[k]
    return st


def save_state(path: str, st: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


@lru_cache(maxsize=1)
def reference() -> dict:
    with open(DOLLS_JSON, encoding="utf-8") as f:
        data = json.load(f)
    dolls = data.setdefault("dolls", {})
    for name, entry in EXTRA_DOLLS.items():
        if name not in dolls or not dolls[name].get("weapon_type"):
            dolls[name] = copy.deepcopy(entry)
    weapons = data.setdefault("weapons", {})
    for wname, winfo in EXTRA_WEAPONS.items():
        weapons.setdefault(wname, dict(winfo))
    return data


def weapon_name(w: Optional[str]) -> Optional[str]:
    return WEAPON_ALIASES.get(w, w) if w else w


# ---- pieces -----------------------------------------------------------------------------------------
@dataclass
class Piece:
    pos: int
    name: str
    slot: str
    weapon: Optional[str]
    set_name: Optional[str]
    stats: List[str]
    shown: Dict[str, int]
    bases: Dict[str, Optional[int]]
    boosts: Dict[str, Optional[int]]
    calibrated: bool
    equipped_by: Optional[str] = None
    unsure: List[str] = field(default_factory=list)
    updated_by_app: bool = False
    extreme: bool = False
    bases_now: Optional[Dict[str, int]] = None
    extreme_done: bool = False

    @property
    def key(self) -> str:
        return "#%d" % self.pos

    @property
    def four(self) -> bool:
        return len(self.stats) == 4

    @property
    def all100(self) -> bool:
        return self.calibrated and all(self.boosts.get(s) is not None and self.boosts[s] >= 100 for s in self.stats)

    @property
    def total(self) -> int:
        return sum(self.boosts.get(s) or 0 for s in self.stats) if self.calibrated else 0

    def ident(self) -> str:
        return "%s|%s|%s|%s" % (self.name, self.slot, self.set_name or "",
                                ",".join("%s:%s" % (s, self.bases.get(s)) for s in self.stats))

    def describe_stats(self) -> str:
        out = []
        for s in self.stats:
            txt = "%s %s" % (S.short(s), S.format_value(s, self.shown[s]).lstrip("+"))
            if self.calibrated and self.boosts.get(s) is not None:
                txt += " (%d%%)" % self.boosts[s]
            out.append(txt)
        return ", ".join(out)


def piece_from_row(r: dict) -> Piece:
    stats = [x[0] for x in r["stats"]]
    return Piece(pos=r["pos"], name=r["name"], slot=r["slot"], weapon=r.get("weapon"), set_name=r.get("set_name"),
                 stats=stats, shown={x[0]: x[1] for x in r["stats"]}, bases={x[0]: x[2] for x in r["stats"]},
                 boosts={x[0]: x[3] for x in r["stats"]}, calibrated=bool(r["calibrated"]),
                 equipped_by=r.get("equipped_by"), unsure=list(r.get("unsure") or []),
                 extreme=EXTREME_NOTE in (r.get("notes") or ""))


def _mark_hits(m: dict, pieces: Sequence[Piece]) -> List[Piece]:
    bases = m.get("bases") or {}
    return sorted((p for p in pieces if p.name == m.get("name") and p.slot == m.get("slot")
                   and (p.set_name or "") == (m.get("set") or "") and p.stats == list(m.get("stats") or [])
                   and all(p.bases.get(s) is None or b is None or p.bases[s] >= b for s, b in bases.items())),
                  key=lambda p: p.pos)


def extreme_mark(p: Piece, pieces: Sequence[Piece]) -> dict:
    m = {"name": p.name, "slot": p.slot, "set": p.set_name or "", "stats": list(p.stats),
         "bases": {s: p.bases.get(s) for s in p.stats}}
    hits = _mark_hits(m, pieces)
    m["occ"] = next((i for i, q in enumerate(hits, 1) if q.pos == p.pos), 1)
    return m


def find_mark(m: dict, pieces: Sequence[Piece]) -> Optional[Piece]:
    hits = _mark_hits(m, pieces)
    occ = int(m.get("occ") or 1)
    return hits[occ - 1] if len(hits) >= occ else None


def is_marked(p: Piece, st: dict, pieces: Sequence[Piece]) -> Optional[int]:
    for i, m in enumerate(st.get("extreme_done", [])):
        q = find_mark(m, pieces)
        if q is not None and q.pos == p.pos:
            return i
    return None


def scan_places(db, scan: dict) -> Dict[int, List[Tuple[int, int]]]:
    memo: Dict[int, Dict[int, List[Tuple[int, int]]]] = {}

    def walk(sc: dict, depth: int = 0) -> Dict[int, List[Tuple[int, int]]]:
        if sc["id"] in memo:
            return memo[sc["id"]]
        out: Dict[int, List[Tuple[int, int]]] = {}
        for r in db.scan_pieces(sc["id"]):
            chain = [(int(sc["id"]), int(r["pos"]))]
            m = re.search(re.escape(CARRIED) + r"(\d+)", r.get("notes") or "")
            src = db.scan(int(m.group(1))) if m and int(m.group(1)) < sc["id"] and depth < 50 else None
            if src is not None:
                q = int(r["pos"]) - ((sc.get("own") or 0) - (src.get("own") or 0))
                chain += walk(src, depth + 1).get(q) or [(int(src["id"]), q)]
            out[int(r["pos"])] = chain
        memo[sc["id"]] = out
        return out

    return walk(scan)


def read_times(db, scan: dict, places: Optional[Dict[int, List[Tuple[int, int]]]] = None) -> Dict[int, str]:
    started: Dict[int, str] = {int(scan["id"]): scan["started"]}

    def when(sid: int) -> str:
        if sid not in started:
            sc = db.scan(sid)
            started[sid] = sc["started"] if sc else ""
        return started[sid]

    return {pos: when(chain[-1][0]) for pos, chain in (places or scan_places(db, scan)).items()}


def apply_app_calibrations(pieces: List[Piece], app_pieces: Sequence[dict], read_at: Dict[int, str],
                           links: Sequence[dict] = (),
                           places: Optional[Dict[int, List[Tuple[int, int]]]] = None) -> List[str]:
    notes = []
    at_place: Dict[Tuple[int, int], Piece] = {}
    if places:
        here = {p.pos: p for p in pieces}
        for pos, chain in places.items():
            if pos in here:
                for pl in chain:
                    at_place[(int(pl[0]), int(pl[1]))] = here[pos]
    linked: Dict[int, List[Tuple[int, int]]] = {}
    for ln in links:
        linked.setdefault(int(ln["piece_id"]), []).append((int(ln["scan_id"]), int(ln["pos"])))
    for rec in sorted(app_pieces, key=lambda r: r.get("updated") or ""):
        if not rec.get("bases") or not rec.get("boosts"):
            continue
        bases, boosts, stats = json.loads(rec["bases"]), json.loads(rec["boosts"]), json.loads(rec["stats"])
        if set(bases) != set(stats) or set(boosts) != set(stats):
            continue
        via = {}
        for pl in linked.get(rec.get("id"), []) if rec.get("id") is not None else []:
            p = at_place.get(pl)
            if p is not None and p.name == rec["name"] and p.slot == rec["slot"] and p.stats == list(stats):
                via[p.pos] = p
        if len(via) == 1:
            hits = list(via.values())
        else:
            hits = [p for p in pieces if p.name == rec["name"] and p.slot == rec["slot"] and p.stats == list(stats)
                    and all(p.bases.get(s) == bases.get(s) for s in stats if s not in p.unsure)]
            if len(hits) > 1:
                notes.append("%s: calibrated by the app, but %d scanned pieces look the same, so none was updated"
                             % (rec["name"], len(hits)))
        if len(hits) == 1:
            p = hits[0]
            if (rec.get("updated") or "") > (read_at.get(p.pos) or ""):
                p.boosts = {s: boosts.get(s) for s in stats}
                p.calibrated = True
                p.shown = {s: S.shown_value(bases[s], boosts[s]) for s in stats}
                p.updated_by_app = True
                if rec.get("status") == "extreme":
                    p.extreme = True
                    p.bases_now = {s: bases[s] for s in stats}
            elif rec.get("status") == "extreme" and p.calibrated:
                if all(p.bases.get(s) is None or p.bases[s] >= bases[s] for s in stats):
                    p.extreme = True
    return notes


def _is_all_maxed(p: Piece) -> bool:
    """True when every stat on a calibrated piece is at its max base level and 200% boost (600% set / 800% muzzle)."""
    if not p.calibrated or not p.stats:
        return False
    bases_eff = p.bases_now or p.bases
    for s in p.stats:
        levels = S.BASE_LEVELS.get(s)
        if not levels:
            return False
        if bases_eff.get(s) != levels[-1] or (p.boosts.get(s) or 0) < S.MAX_BOOST:
            return False
    return True


# ---- dolls ------------------------------------------------------------------------------------------
@dataclass
class Doll:
    name: str
    weapon_type: Optional[str]
    stats: List[str]
    sets: List[Tuple[str, float]]
    weapons: List[str]
    owned: bool = False
    level: str = ""
    cls: str = ""

    @property
    def bis(self) -> Set[str]:
        if not self.sets:
            return set()
        top = max(v for _, v in self.sets)
        return {s for s, v in self.sets if v == top}

    def weight(self, stat: str) -> float:
        return RANK_WEIGHTS[self.stats.index(stat)] if stat in self.stats[:len(RANK_WEIGHTS)] else 0.0

    def best_fit(self, four: bool) -> float:
        ws = sorted((self.weight(s) for s in S.ALL_STATS if four or s != S.CRIT_DMG), reverse=True)
        return sum(ws[:4 if four else 3]) or 1.0


def doll_profile(name: str) -> Optional[Doll]:
    ref = reference()["dolls"].get(name)
    if ref is None:
        return None
    if name in SET_OVERRIDES:
        sets = list(SET_OVERRIDES[name])
    else:
        names = [x["set"] for x in ref["sets"] if x["set"] != "Any Phase Boost"]
        sets = [(n, 1.0 if i == 0 else 0.95) for i, n in enumerate(names)]
    stats = list(STAT_OVERRIDES[name]) if name in STAT_OVERRIDES else list(ref["stats"])
    if name in WEAPON_OVERRIDES:
        weapons = [weapon_name(w) for w in WEAPON_OVERRIDES[name]]
    else:
        weapons = [weapon_name(w) for w in ref["weapons"]]
    return Doll(name, ref["weapon_type"], stats, sets, weapons,
                owned=name in OWNED_DOLLS, level=OWNED_DOLLS.get(name) or PLANNED_DOLLS.get(name, "not owned"),
                cls=ref.get("class") or "")


# ---- calibration cost -------------------------------------------------------------------------------
@lru_cache(maxsize=8)
def _rolls_table(n: int, stop: int, chips: bool = False) -> Tuple[Dict[int, float], float]:
    good = {v: S.ODDS_PERCENT[v] / 100.0 for v in S.BOOST_VALUES if v >= 100}
    if chips:
        good[100] = sum(S.ODDS_PERCENT[v] for v in S.BOOST_VALUES if v <= 100) / 100.0
    dist = {0: 1.0}
    for _ in range(n):
        nxt: Dict[int, float] = {}
        for t, p in dist.items():
            for v, q in good.items():
                nxt[t + v] = nxt.get(t + v, 0.0) + p * q
        dist = nxt
    totals = sorted(dist)
    e: Dict[int, float] = {}
    for t in sorted(set(range(100 * n, 200 * n + 1, 10)) | set(totals), reverse=True):
        if t >= stop:
            e[t] = 0.0
            continue
        up = [(u, dist[u]) for u in totals if u > t]
        pu = sum(p for _, p in up)
        e[t] = (1.0 + sum(p * e[u] for u, p in up)) / pu if pu > 0 else float("inf")
    pall = sum(dist.values())
    fresh = (1.0 + sum(p * e[u] for u, p in dist.items())) / pall
    return e, fresh


def expected_rolls(p: Piece, stop: int) -> float:
    if p.all100 and p.total >= stop:
        return 0.0
    table, fresh = _rolls_table(len(p.stats), stop)
    if p.all100:
        return table.get(int(p.total // 10 * 10), fresh)
    return fresh


# ---- ranking ----------------------------------------------------------------------------------------
@dataclass
class Eval:
    piece: Piece
    fit: float
    done: bool
    base_lv: int
    base_max: int
    progress: int
    rolls: float
    missing: List[str]
    useless: List[str]
    now: float = 0.0
    invest: bool = True
    mode: str = E.MODE_CARRY
    useless_stat: Optional[str] = None
    stop: Optional[int] = None
    chips_left: Optional[int] = None
    cr_skipped: bool = False

    @property
    def counted(self) -> int:
        p = self.piece
        return sum(p.boosts.get(s) or 0 for s in p.stats if s != self.useless_stat) if p.calibrated else 0

    def plan_text(self) -> str:
        if self.mode == E.MODE_SUPPORT:
            return "one orange roll, kept"
        if self.mode == E.MODE_USELESS:
            return "orange chips, %d%% w/o %s" % (self.stop or 0, S.short(self.useless_stat or ""))
        return "carry, stop %d%%" % (self.stop or 0)

    def key(self) -> tuple:
        if not self.invest:
            return (round(self.now, 3), round(self.fit, 3), self.done, self.base_lv, -self.piece.pos)
        if self.done:
            chips = -self.chips_left if self.chips_left is not None else -999
            return (round(self.fit, 3), True, chips, self.base_lv, round(self.now, 3), -self.piece.pos)
        return (round(self.fit, 3), self.done, self.base_lv, self.progress, round(self.now, 3), -self.piece.pos)

    def state(self) -> str:
        p = self.piece
        if p.extreme:
            return "extreme calibrated (%d%%)" % p.total
        if self.mode == E.MODE_SUPPORT:
            return ("done: support roll kept (%d%%)" % p.total) if p.calibrated else "support: one orange roll"
        if self.mode == E.MODE_USELESS and self.done:
            return "done (%d%% w/o %s)" % (self.counted, S.short(self.useless_stat or ""))
        if self.done:
            return "done (%d%%)" % p.total
        if p.all100:
            return "calibrated %d%%" % p.total
        if p.calibrated:
            return "calibrated %d%%, a stat under 100%%" % p.total
        return "not calibrated"

    def reason(self) -> str:
        bits = ["perfect stats" if not self.useless else "%s not wanted" % "/".join(S.short(s) for s in self.useless)]
        if not self.invest:
            bits.insert(0, "as it is: %.0f%% of a maxed perfect piece" % (100 * self.now))
        bits.append(self.state())
        if self.piece.calibrated and not self.piece.all100:
            bits.append("a kept roll with a stat under 100% counts as nothing, so it starts over")
        bits.append("base %d/%d" % (self.base_lv, self.base_max))
        if self.done and self.chips_left is not None:
            bits.append("%d gold chips to max%s" % (
                self.chips_left, " (CR skipped: crit-capped)" if self.cr_skipped else ""))
        if self.piece.unsure:
            bits.append("base not sure: %s" % "/".join(S.short(s) for s in self.piece.unsure))
        if not self.done:
            bits.append("~%.0f rolls to the stop" % self.rolls)
        return "; ".join(bits)


def _max_shown(stat: str) -> int:
    return S.shown_value(S.BASE_LEVELS[stat][-1], S.MAX_BOOST)


def evaluate(p: Piece, d: Doll, stop_set: int = 460, stop_muzzle: int = 580, invest: bool = True) -> Eval:
    wanted = [s for s in p.stats if d.weight(s) > 0]
    fit = sum(d.weight(s) for s in p.stats) / d.best_fit(p.four)
    now = sum(d.weight(s) * min(1.0, (p.shown.get(s) or 0) / float(_max_shown(s))) for s in wanted) / d.best_fit(p.four)
    lv, mx = 0, 0
    bases_eff = p.bases_now or p.bases
    for s in wanted:
        b = bases_eff.get(s)
        lvl = S.base_level(s, b) if b is not None else None
        lv += lvl or 0
        mx += S.max_level(s)
    stop = stop_muzzle if p.four else stop_set
    done = (p.all100 and p.total >= stop) or p.extreme
    allowed = [s for s in d.stats if p.four or s != S.CRIT_DMG]
    missing = [s for s in allowed if s not in p.stats][:max(0, len(p.stats) - len(wanted))]
    ext_stats = extreme_wanted_stats(p, d)
    cr_skipped = (not p.four) and (S.CRIT_RATE in wanted) and (S.CRIT_RATE not in ext_stats)
    chips = None
    if p.calibrated:
        cs = [S.chips_to_max(s, (p.bases_now or p.bases).get(s), p.boosts.get(s) or 0) for s in ext_stats]
        chips = sum(cs) if all(c is not None for c in cs) else None
    return Eval(p, fit, done, lv, mx, p.total if p.all100 else 0, expected_rolls(p, stop), missing,
                [s for s in p.stats if d.weight(s) == 0], now, invest, stop=stop, chips_left=chips,
                cr_skipped=cr_skipped)


def set_mode(e: Eval, role: str) -> Eval:
    p = e.piece
    if role == ROLE_SUPPORT or len(e.useless) >= 2:
        e.mode, e.useless_stat, e.stop = E.MODE_SUPPORT, None, None
        e.done = p.calibrated
        e.rolls = 0.0 if e.done else 1.0
    elif len(e.useless) == 1:
        rules = E.Rules()
        n_useful = len(p.stats) - 1
        e.mode, e.useless_stat = E.MODE_USELESS, e.useless[0]
        e.stop = rules.stop_useless_three if n_useful == 3 else rules.stop_useless_two
        ok = p.all100
        e.done = (ok and e.counted >= e.stop) or p.extreme
        if e.done:
            e.rolls = 0.0
        else:
            table, fresh = _rolls_table(n_useful, e.stop, chips=True)
            e.rolls = table.get(int(e.counted // 10 * 10), fresh) if ok else fresh
    return e


def rank(pieces: Sequence[Piece], d: Doll, slot: str, set_name: Optional[str], invest: bool = True,
         **stops) -> List[Eval]:
    out = [evaluate(p, d, invest=invest, **stops) for p in pieces
           if p.slot == slot and p.weapon == d.weapon_type and (p.four or p.set_name == set_name)]
    out.sort(key=lambda e: e.key(), reverse=True)
    return out


def filter_steps(p: Piece) -> List[Tuple[str, str]]:
    steps = [("Calibrate", "Adjusted" if p.calibrated else "Not Calibrated"), ("Lock Status", "Locked")]
    if p.set_name:
        steps.append(("Combination", p.set_name))
    steps.append(("Region", p.slot))
    return steps


def list_place(p: Piece, pieces: Sequence[Piece]) -> Tuple[int, int]:
    same = sorted((q for q in pieces if q.slot == p.slot and q.set_name == p.set_name and q.calibrated == p.calibrated),
                  key=lambda q: q.pos)
    k = next(i for i, q in enumerate(same, 1) if q.pos == p.pos)
    return k, len(same)


def find_hint(p: Piece, pieces: Sequence[Piece], partial: bool = False) -> str:
    k, n = list_place(p, pieces)
    weapon = p.weapon or (p.slot.split()[0] if p.slot else "?")
    head = " · ".join(x for x in (weapon, p.set_name or "no set (muzzle)", p.slot) if x)
    more = ["Adjusted" if p.calibrated else "Not Calibrated",
            "piece %d of %s" % (k, ("%d+" % n) if partial else n)]
    if p.equipped_by:
        more.append("on %s" % p.equipped_by)
    return "%s\n%s" % (head, " · ".join(more))


# ---- formations, weapons and kits -------------------------------------------------------------------
@dataclass
class SlotPlan:
    doll: Optional[str]
    weapon: Optional[str]
    sustain: bool
    notes: List[str] = field(default_factory=list)


@dataclass
class Kit:
    doll: str
    set_name: Optional[str]
    set_value: float
    slots: List[str]
    chosen: Dict[str, Optional[Eval]]
    pinned: Set[str] = field(default_factory=set)
    notes: List[str] = field(default_factory=list)
    invest: bool = True

    @property
    def complete(self) -> bool:
        return len(self.slots) == 4 and all(self.chosen.get(s) is not None for s in self.slots)

    @property
    def set_complete(self) -> bool:
        return len(self.slots) == 4 and all(self.chosen.get(s) is not None for s in self.slots[1:])

    @property
    def farm(self) -> bool:
        return bool(self.set_name) and len(self.slots) > 1 and not self.set_complete

    def value(self) -> float:
        v = (COMPLETE_BONUS + SET_WEIGHT * self.set_value) if self.set_complete else 0.0
        for e in self.chosen.values():
            if e is None:
                continue
            if self.invest:
                v += e.fit + DONE_TIE * e.done + BASE_TIE * (e.base_lv / float(e.base_max or 1))
            else:
                v += e.now
        return round(v, 6)

    def rolls(self) -> float:
        return sum(e.rolls for e in self.chosen.values() if e is not None)


@dataclass
class QueueItem:
    doll: str
    slot: str
    ev: Eval
    users: List[str]
    hint: str
    extra: Optional[int] = None


EXTREME_ORDER = (S.ATTACK_BOOST, S.CRIT_DMG, S.CRIT_RATE, S.ATTACK)
EXTREME_NEXT = "Extreme next"
EXTREME_WAIT = "Extreme after her kit"
EXTREME_MAXED = "maxed"
EXTREME_DONE = "Extreme calibrated"
CALIBRATE_NEXT = "Calibrate next"
PLAN_MARKS = (EXTREME_NEXT, EXTREME_WAIT, CALIBRATE_NEXT, EXTREME_MAXED, EXTREME_DONE)


def skips_set_cr(p: Piece, d: Doll, users: Sequence[str] = (), inv: Optional[Set[str]] = None) -> bool:
    """True when `p` is a 3-stat set piece whose carry users are all crit-capped in combat, so Extreme
    Calibration automatically skips spending gold chips on Crit Rate."""
    if p.four or S.CRIT_RATE not in p.stats:
        return False
    check_users = [u for u in users if inv is None or u in inv] if users else [d.name]
    if not check_users:
        check_users = [d.name]
    return all(u in CRIT_CAP_SKIP_SET_CR for u in check_users)


def extreme_wanted_stats(p: Piece, d: Doll, users: Sequence[str] = (),
                         inv: Optional[Set[str]] = None) -> List[str]:
    """Stats on `p` eligible for Extreme Calibration gold chips for `d` (wanted stats only; skips Crit Rate
    on 3-stat set pieces for crit-capped carries)."""
    wanted = [s for s in EXTREME_ORDER if s in p.stats and d.weight(s) > 0]
    wanted += sorted((s for s in p.stats if s not in wanted and d.weight(s) > 0), key=lambda s: -d.weight(s))
    if skips_set_cr(p, d, users, inv):
        wanted = [s for s in wanted if s != S.CRIT_RATE]
    return wanted


def extreme_chips(p: Piece, d: Doll, users: Sequence[str] = (),
                  inv: Optional[Set[str]] = None) -> List[Tuple[str, Optional[int]]]:
    out = []
    for s in extreme_wanted_stats(p, d, users, inv):
        c = S.chips_to_max(s, (p.bases_now or p.bases).get(s), p.boosts.get(s) or 0)
        if c is None or c > 0:
            out.append((s, c))
    return out


@dataclass
class ExtremeItem:
    doll: str
    slot: str
    ev: Eval
    chips: List[Tuple[str, Optional[int]]]
    users: List[str]
    hint: str
    cr_skipped: bool = False

    @property
    def total_chips(self) -> int:
        return sum(c for _, c in self.chips if c)

    def chips_text(self) -> str:
        return " > ".join("%s %s" % (S.short(s), "?" if c is None else c) for s, c in self.chips)


@dataclass
class Plan:
    scan: Optional[dict]
    pieces: List[Piece]
    dolls: Dict[str, Doll]
    formations: List[dict]
    slot_plans: Dict[str, List[SlotPlan]]
    order: List[str]
    kits: Dict[str, Kit]
    users: Dict[str, List[str]]
    queue: List[QueueItem]
    warnings: List[str]
    notes: List[str]
    stops: Dict[str, int]
    investment: List[str] = field(default_factory=list)
    mates: Dict[str, Set[str]] = field(default_factory=dict)
    extreme: List[ExtremeItem] = field(default_factory=list)
    marks: Dict[str, str] = field(default_factory=dict)
    roles: Dict[str, str] = field(default_factory=dict)

    @property
    def partial(self) -> bool:
        return bool(self.scan is not None and self.scan.get("own") and len(self.pieces) < self.scan["own"])

    def candidates(self, doll: str, slot: str, n: int = TOP_N) -> List[Eval]:
        d, kit = self.dolls[doll], self.kits.get(doll)
        set_name = kit.set_name if kit else (d.sets[0][0] if d.sets else None)
        muz = kit.slots[0] if kit and kit.slots else None
        role = self.roles.get(doll, ROLE_ASIS)
        out = rank(self.pieces, d, slot, None if slot == muz else set_name, doll in self.investment,
                   **self.stops)[:n]
        return [set_mode(e, role) for e in out] if role != ROLE_ASIS else out

    def hint(self, p: Piece) -> str:
        return find_hint(p, self.pieces, self.partial)

    @property
    def farm(self) -> Dict[str, List[str]]:
        return {n: [s for s, _ in self.dolls[n].sets] for n in self.order if n in self.kits and self.kits[n].farm}

    def set_status(self, doll: str, set_name: Optional[str]) -> List[Tuple[str, int, int, List[str]]]:
        d, kit = self.dolls.get(doll), self.kits.get(doll)
        if d is None or kit is None or not set_name:
            return []
        mates = self.mates.get(doll, set())
        out = []
        for slot in kit.slots[1:]:
            ps = [p for p in self.pieces if p.slot == slot and p.weapon == d.weapon_type and not p.four
                  and p.set_name == set_name]
            using: Set[str] = set()
            free = 0
            for p in ps:
                us = {u for u in self.users.get(p.key, []) if u in mates}
                using |= us
                free += 0 if us else 1
            out.append((slot, len(ps), free, [u for u in self.order if u in using]))
        return out


def slots_for(weapon_type: Optional[str], pieces: Sequence[Piece]) -> Tuple[Optional[str], List[str]]:
    muz, sets = KNOWN_SLOTS.get(weapon_type or "", (None, ()))
    seen_muz = sorted({p.slot for p in pieces if p.weapon == weapon_type and p.four})
    seen_set = sorted({p.slot for p in pieces if p.weapon == weapon_type and not p.four})
    if muz is None and seen_muz:
        muz = seen_muz[0]
    out = list(sets)
    for s in seen_set:
        if s not in out:
            out.append(s)
    return muz, out


def _weapon_info(ref_w: dict, w: str) -> dict:
    return ref_w.get(w) or ref_w.get(next((k for k, v in WEAPON_ALIASES.items() if v == w), ""), {})


def plan_weapons(formation: dict, order: Sequence[str], dolls: Dict[str, Doll]) -> List[SlotPlan]:
    """Assign the best available weapon combo to each doll in `formation` strictly in priority `order`.

    Higher-priority carries (e.g. OTs-14 above Qiongjiu) always claim their best owned 5* weapon first;
    if a lower-priority teammate previously held that weapon (even if saved on her slot), she is
    automatically demoted to her next-best free owned 5* weapon (or a same-type owned 5* stat stick,
    then 4* fallback) so no team ever double-books a 1-copy weapon."""
    ref_w = reference()["weapons"]
    have = dict(OWNED_WEAPONS)
    have.update(PLANNED_WEAPONS)
    used: Dict[str, int] = {}
    used_by: Dict[str, List[str]] = {}
    slots = [SlotPlan(s[0], weapon_name(s[1]), i == 5) for i, s in enumerate(formation["slots"][:6])]
    while len(slots) < 6:
        slots.append(SlotPlan(None, None, len(slots) == 5))

    pos = {n: i for i, n in enumerate(order)}
    by_prio = sorted((s for s in slots if s.doll), key=lambda s: pos.get(s.doll, 999))

    def _free_count(w: str) -> int:
        info = _weapon_info(ref_w, w)
        if info.get("rarity") == "5*":
            return have.get(w, 0) - used.get(w, 0)
        return 9 - used.get(w, 0)

    def _claim(sp: SlotPlan, w: str, note: Optional[str] = None) -> None:
        sp.weapon = w
        used[w] = used.get(w, 0) + 1
        used_by.setdefault(w, []).append(sp.doll or "")
        if note:
            sp.notes.append(note)

    for sp in by_prio:
        d = dolls.get(sp.doll)
        pinned = sp.weapon
        if pinned:
            if _free_count(pinned) > 0:
                _claim(sp, pinned)
                continue
            holders = ", ".join(used_by.get(pinned, []))
            sp.weapon = None
            sp.notes.append("demoted from %s (claimed by %s)" % (pinned, holders or "higher-priority doll"))

        picked = False
        for w in (d.weapons if d else []):
            info = _weapon_info(ref_w, w)
            five = info.get("rarity") == "5*"
            if _free_count(w) > 0:
                note = ("%s is a %s weapon, taken as owned" % (w, info.get("rarity") or "4*")) if not five else None
                _claim(sp, w, note)
                picked = True
                break
        if picked:
            continue

        if d is not None and d.weapon_type:
            for w in have:
                info = _weapon_info(ref_w, w)
                if info.get("type") == d.weapon_type and info.get("rarity") == "5*" and _free_count(w) > 0:
                    _claim(sp, w, "%s assigned as free owned 5* %s" % (w, d.weapon_type))
                    picked = True
                    break
        if not picked:
            sp.notes.append("no free weapon from %s's list" % sp.doll)

    for sp in slots:
        if sp.doll and sp.weapon:
            if sp.weapon in PLANNED_WEAPONS and sp.weapon not in OWNED_WEAPONS:
                sp.notes.append("%s isn't owned yet (planned)" % sp.weapon)
    return slots


def doll_order(st: dict, formations: Sequence[dict]) -> List[str]:
    """Global priority order used by Weapons, Attachments, Keys and Growth Data:
    1. Upgrade list carries (`st["investment"]`), in exact order;
    2. Remaining dolls grouped by formation rank (1 = highest), with DPS carries always prioritized
       ahead of buffers and sustains/Slot-6 healers (so Turn 1 autoplay buffers in Slots 1-2 never
       steal gear from main carries in Slots 3-5)."""
    order: List[str] = [d for d in st.get("investment", [])]
    seen: Set[str] = set(order)
    ref_dolls = reference().get("dolls", {})
    by_rank: Dict[int, List[dict]] = {}
    for f in formations:
        by_rank.setdefault(int(f.get("rank", 9)), []).append(f)

    for r in sorted(by_rank):
        cands: List[Tuple[int, int, int, str]] = []
        for fi, f in enumerate(by_rank[r]):
            for si, s in enumerate(f.get("slots", [])[:6]):
                if not s or not s[0] or s[0] in seen:
                    continue
                name = s[0]
                cls = (ref_dolls.get(name) or {}).get("class", "")
                role = doll_role(name, st, cls)
                if role != ROLE_SUPPORT and cls not in SUPPORT_CLASSES and si < 5:
                    tier = 0
                elif name not in SUSTAIN_PRIORITY_LAST and cls != "Bulwark" and si < 5:
                    tier = 1
                else:
                    tier = 2
                cands.append((tier, fi, si, name))
        cands.sort(key=lambda t: (t[0], t[1], t[2]))
        for _, _, _, name in cands:
            if name not in seen:
                seen.add(name)
                order.append(name)
    return order


def _assign(order: Sequence[str], dolls: Dict[str, Doll], mates: Dict[str, Set[str]],
            ranked: Dict[Tuple[str, str, Optional[str]], List[Eval]], slot_names: Dict[str, Tuple[Optional[str], List[str]]],
            set_choice: Dict[str, List[Tuple[str, float]]], pins: Dict[str, Dict[str, str]],
            invest: Set[str]) -> Dict[str, Kit]:
    kits: Dict[str, Kit] = {}
    users: Dict[str, Set[str]] = {}
    for name in order:
        d = dolls.get(name)
        if d is None or not d.weapon_type:
            continue
        blocked = {k for k, us in users.items() if us & mates.get(name, set())}
        muz, set_slots = slot_names[d.weapon_type]
        best: Optional[Kit] = None
        for set_name, value in set_choice.get(name) or [(None, 0.0)]:
            slots = ([muz] if muz else []) + list(set_slots[:3])
            kit = Kit(name, set_name, value, slots, {}, invest=name in invest)
            if not muz or len(set_slots) < 3:
                kit.notes.append("the app hasn't seen all of the %s slots yet" % d.weapon_type)
            taken: Set[str] = set()
            for slot in slots:
                pool = ranked.get((name, slot, None if slot == muz else set_name), [])
                pick = None
                pin = (pins.get(name) or {}).get(slot)
                if pin:
                    ident, _, occ_txt = pin.rpartition("#") if "#" in pin else (pin, "", "1")
                    pinned = sorted((e for e in pool if e.piece.ident() == ident), key=lambda e: e.piece.pos)
                    occ = int(occ_txt) if occ_txt.isdigit() else 1
                    if len(pinned) >= occ and pinned[occ - 1].piece.key not in blocked | taken:
                        pick = pinned[occ - 1]
                        kit.pinned.add(slot)
                    else:
                        kit.notes.append("the piece pinned for %s isn't available (not in this scan, another "
                                         "set, or used by a doll in the same formation)" % slot)
                if pick is None:
                    pick = next((e for e in pool if e.piece.key not in blocked | taken), None)
                kit.chosen[slot] = pick
                if pick is not None:
                    taken.add(pick.piece.key)
            held = [s for s in slots if s != muz]
            if any(kit.chosen.get(s) is None for s in held):
                for s in held:
                    if s in kit.pinned:
                        kit.pinned.discard(s)
                        kit.notes.append("the piece pinned for %s waits: no full %s set is free for her" % (
                            s, set_name))
                    kit.chosen[s] = None
            if best is None or (kit.value(), -kit.rolls()) > (best.value(), -best.rolls()):
                best = kit
        kits[name] = best
        for e in best.chosen.values():
            if e is not None:
                users.setdefault(e.piece.key, set()).add(name)
    return kits


def make_plan(pieces: List[Piece], st: dict, scan: Optional[dict] = None, stop_set: int = 460,
              stop_muzzle: int = 580, notes: Optional[List[str]] = None) -> Plan:
    stops = {"stop_set": stop_set, "stop_muzzle": stop_muzzle}
    formations = st["formations"]
    order = doll_order(st, formations)
    dolls: Dict[str, Doll] = {}
    warnings: List[str] = []
    for m in st.get("extreme_done", []):
        p = find_mark(m, pieces)
        if p is None:
            if pieces:
                warnings.append("a piece you marked Extreme done (%s, %s) isn't in this scan" % (
                    m.get("name"), m.get("slot")))
            continue
        p.extreme = p.extreme_done = True
    for p in pieces:
        if _is_all_maxed(p):
            p.extreme = True
    for n in order:
        d = doll_profile(n)
        if d is None:
            warnings.append("%s isn't in the reference sheet, so the planner can't plan her kit" % n)
            continue
        if n in st.get("sets", {}):
            d.sets = [(st["sets"][n], 1.0)]
        else:
            d.sets = [(s, v) for s, v in d.sets if s in d.bis]
        dolls[n] = d
    slot_plans = {f["name"]: plan_weapons(f, order, dolls) for f in formations}
    mates: Dict[str, Set[str]] = {}
    for f in formations:
        members = [s[0] for s in f["slots"] if s and s[0]]
        for a in members:
            mates.setdefault(a, set()).update(m for m in members if m != a)
        dup = sorted({m for m in members if members.count(m) > 1})
        if dup:
            warnings.append("%s has %s twice" % (f["name"], ", ".join(dup)))
    by_ws: Dict[Tuple[Optional[str], str], List[Piece]] = {}
    for p in pieces:
        by_ws.setdefault((p.weapon, p.slot), []).append(p)
    slot_names = {d.weapon_type: slots_for(d.weapon_type, pieces) for d in dolls.values() if d.weapon_type}
    inv = [n for n in st["investment"] if n in dolls]
    ranked: Dict[Tuple[str, str, Optional[str]], List[Eval]] = {}
    for d in dolls.values():
        muz, set_slots = slot_names[d.weapon_type]
        if muz:
            ranked[(d.name, muz, None)] = rank(by_ws.get((d.weapon_type, muz), ()), d, muz, None,
                                               d.name in inv, **stops)
        for set_name, _ in d.sets:
            for slot in set_slots:
                ranked[(d.name, slot, set_name)] = rank(by_ws.get((d.weapon_type, slot), ()), d, slot, set_name,
                                                        d.name in inv, **stops)
    pins = st.get("pins", {})
    multi = [n for n in inv if n not in st.get("sets", {})
             and sum(1 for _, v in dolls[n].sets if v == max(v2 for _, v2 in dolls[n].sets)) > 1]
    options = [[[sv] for sv in dolls[n].sets] for n in multi]
    best_kits, best_score = None, None
    for combo in itertools.product(*options) if multi else [()]:
        choice = {n: list(dolls[n].sets) for n in dolls}
        for n, c in zip(multi, combo):
            choice[n] = c
        kits = _assign(order, dolls, mates, ranked, slot_names, choice, pins, set(inv))
        seen: Set[str] = set()
        rolls = 0.0
        for n in inv:
            k = kits.get(n)
            for e in (k.chosen.values() if k else []):
                if e is not None and e.piece.key not in seen:
                    seen.add(e.piece.key)
                    rolls += e.rolls
        score = (round(sum(max(0.5, 1.0 - 0.05 * i) * kits[n].value() for i, n in enumerate(inv) if n in kits), 3),
                 -round(rolls, 1), round(sum(k.value() for n, k in kits.items() if n not in inv), 3))
        if best_score is None or score > best_score:
            best_kits, best_score = kits, score
    kits = best_kits or {}
    roles = {n: doll_role(n, st, d.cls) for n, d in dolls.items()}
    for n, k in kits.items():
        if roles.get(n) != ROLE_ASIS:
            for e in k.chosen.values():
                if e is not None:
                    set_mode(e, roles[n])
    users: Dict[str, List[str]] = {}
    for n in order:
        k = kits.get(n)
        for e in (k.chosen.values() if k else []):
            if e is not None:
                users.setdefault(e.piece.key, []).append(n)
    partial = bool(scan is not None and scan.get("own") and len(pieces) < scan["own"])
    queue: List[QueueItem] = []
    queued: Set[str] = set()
    for i, x in enumerate(st.get("extra", [])):
        e = _extra_eval(x, pieces, dolls, roles, stops)
        if e is None:
            warnings.append("a piece you added to the queue for %s (%s) isn't in this scan" % (
                x.get("doll"), x.get("slot")))
            continue
        if e.piece.key in queued:
            continue
        queued.add(e.piece.key)
        queue.append(QueueItem(x["doll"], x.get("slot") or e.piece.slot, e, users.get(e.piece.key, []),
                               find_hint(e.piece, pieces, partial), extra=i))
    for n in inv:
        k = kits.get(n)
        if k is None:
            continue
        # Never auto-queue Carry pieces that have unwanted off-stats (e.g. HP on Koleda's Foregrip) - keep
        # them as temporary placeholders until a clean piece drops (or user adds them manually via Add to queue).
        items = [(s, e) for s, e in k.chosen.items()
                 if e is not None and not e.done and not e.useless and e.piece.key not in queued]
        items.sort(key=lambda se: (-len(users.get(se[1].piece.key, [])), k.slots.index(se[0])))
        for s, e in items:
            queued.add(e.piece.key)
            queue.append(QueueItem(n, s, e, users.get(e.piece.key, []), find_hint(e.piece, pieces, partial)))
    carry_keys = {e.piece.key for n, k in kits.items() if roles.get(n) == ROLE_CARRY
                  for e in k.chosen.values() if e is not None}
    for n in order:
        k = kits.get(n)
        if k is None or roles.get(n) != ROLE_SUPPORT:
            continue
        for s in k.slots:
            e = k.chosen.get(s)
            if e is None or e.done or e.piece.key in queued or e.piece.key in carry_keys:
                continue
            queued.add(e.piece.key)
            queue.append(QueueItem(n, s, e, users.get(e.piece.key, []), find_hint(e.piece, pieces, partial)))
    extreme, marks = extreme_plan(inv, kits, dolls, users, queue, pieces, partial)
    fnames = {f["name"] for f in formations}
    for g, members in st.get("groups", {}).items():
        seen_in: Dict[str, List[str]] = {}
        for f in formations:
            if f["name"] in members:
                for s in f["slots"]:
                    if s and s[0]:
                        seen_in.setdefault(s[0], []).append(f["name"])
        for doll, fs in seen_in.items():
            if len(fs) > 1:
                warnings.append("%s: %s is in %s, which are fielded together" % (g, doll, " and ".join(fs)))
        for m in members:
            if m not in fnames:
                warnings.append("%s lists a formation called %r that doesn't exist" % (g, m))
    top = sorted(formations, key=lambda f: f.get("rank", 9))[:3]
    sus = [(f["name"], f["slots"][5][0]) for f in top if len(f["slots"]) > 5 and f["slots"][5] and f["slots"][5][0]]
    for (fa, a), (fb, b) in itertools.combinations(sus, 2):
        if a == b:
            warnings.append("%s is the sustain in both %s and %s" % (a, fa, fb))
    for n in order:
        if n in dolls and not dolls[n].owned and n not in PLANNED_DOLLS:
            warnings.append("%s isn't owned" % n)
    if partial:
        warnings.insert(0, "the scan has %d of your %d locked pieces; pieces it hasn't reached can't be planned yet"
                        % (len(pieces), scan["own"]))
    return Plan(scan, pieces, dolls, formations, slot_plans, order, kits, users, queue, warnings, notes or [], stops,
                inv, mates, extreme, marks, roles)


def piece_ref(p: Piece, pieces: Sequence[Piece]) -> str:
    same = sorted((q for q in pieces if q.ident() == p.ident()), key=lambda q: q.pos)
    occ = next((i for i, q in enumerate(same, 1) if q.pos == p.pos), 1)
    return "%s#%d" % (p.ident(), occ)


def find_ref(ref: str, pieces: Sequence[Piece]) -> Optional[Piece]:
    ident, _, occ_txt = ref.rpartition("#") if "#" in ref else (ref, "", "1")
    same = sorted((q for q in pieces if q.ident() == ident), key=lambda q: q.pos)
    occ = int(occ_txt) if occ_txt.isdigit() else 1
    if len(same) >= occ:
        return same[occ - 1]
    bits = ident.split("|")
    if len(bits) != 4:
        return None
    try:
        bases = {k: (None if v == "None" else int(v)) for k, v in (x.rsplit(":", 1) for x in bits[3].split(","))}
    except ValueError:
        return None
    m = {"name": bits[0], "slot": bits[1], "set": bits[2], "stats": list(bases), "bases": bases, "occ": occ}
    return find_mark(m, pieces)


def _extra_eval(x: dict, pieces: Sequence[Piece], dolls: Dict[str, Doll], roles: Dict[str, str],
                stops: dict) -> Optional[Eval]:
    p = find_ref(x.get("ident") or "", pieces)
    if p is None:
        return None
    name = x.get("doll") or ""
    d = dolls.get(name) or doll_profile(name)
    if d is None:
        return None
    role = roles.get(name) or doll_role(name, {}, d.cls)
    return set_mode(evaluate(p, d, invest=True, **stops), ROLE_CARRY if role == ROLE_ASIS else role)


def extreme_plan(inv: Sequence[str], kits: Dict[str, Kit], dolls: Dict[str, Doll], users: Dict[str, List[str]],
                 queue: Sequence[QueueItem], pieces: Sequence[Piece], partial: bool
                 ) -> Tuple[List[ExtremeItem], Dict[str, str]]:
    marks: Dict[str, str] = {}
    for q in queue:
        marks.setdefault(q.ev.piece.key, "%s (%s)" % (CALIBRATE_NEXT, q.doll))
    items: List[ExtremeItem] = []
    seen: Set[str] = set()
    inv_set = set(inv)
    for n in inv:
        k = kits.get(n)
        if k is None:
            continue
        # Never auto-queue off-stat pieces for Extreme Calibration gold chips
        done_slots = [s for s in k.slots if k.chosen.get(s) is not None and k.chosen[s].done and not k.chosen[s].useless]
        done_slots.sort(key=lambda s: (-len(users.get(k.chosen[s].piece.key, [])), k.slots.index(s)))
        for slot in done_slots:
            e = k.chosen.get(slot)
            if e is None or e.piece.key in seen:
                continue
            seen.add(e.piece.key)
            u_list = users.get(e.piece.key, [])
            cr_skip = skips_set_cr(e.piece, dolls[n], u_list, inv_set)
            chips = [] if e.piece.extreme_done else extreme_chips(e.piece, dolls[n], u_list, inv_set)
            if not chips:
                marks.setdefault(e.piece.key, "%s (%s)" % (EXTREME_DONE if e.piece.extreme else EXTREME_MAXED, n))
                continue
            marks[e.piece.key] = "%s (%s)" % (
                (EXTREME_NEXT + " · partial") if e.piece.extreme else EXTREME_NEXT, n)
            items.append(ExtremeItem(n, slot, e, chips, u_list, find_hint(e.piece, pieces, partial),
                                     cr_skipped=cr_skip))
    for key, us in users.items():
        marks.setdefault(key, "In a kit (%s)" % ", ".join(us))
    for p in pieces:
        cur_mark = marks.get(p.key, "")
        if p.extreme and not cur_mark.startswith(EXTREME_NEXT) and not cur_mark.startswith(EXTREME_DONE):
            us = users.get(p.key, [])
            marks[p.key] = EXTREME_DONE + (" (%s)" % ", ".join(us) if us else "")
    return items, marks


def plan_from_db(db, st: dict, stop_set: int = 460, stop_muzzle: int = 580) -> Plan:
    scan = db.latest_scan_with_pieces()
    if scan is None:
        return make_plan([], st, None, stop_set, stop_muzzle, ["No Storeroom scan with pieces yet: run step 4 first."])
    app_pieces = db.pieces()
    links = db.links() if hasattr(db, "links") else []
    sig = (id(db), getattr(db, "revision", None), scan["id"], scan.get("pieces"), scan.get("status"),
           scan.get("finished"), len(app_pieces),
           max((r.get("updated") or "" for r in app_pieces), default=""), len(links))
    if _DB_CACHE.get("sig") == sig:
        pieces = [copy.copy(p) for p in _DB_CACHE["pieces"]]
        notes = list(_DB_CACHE["notes"])
    else:
        pieces = [piece_from_row(r) for r in db.scan_pieces(scan["id"])]
        places = scan_places(db, scan)
        notes = apply_app_calibrations(pieces, app_pieces, read_times(db, scan, places), links, places)
        n_app = sum(1 for p in pieces if p.updated_by_app)
        if n_app:
            notes.append("%d piece%s updated from the app's own calibrations since the scan" % (
                n_app, "" if n_app == 1 else "s"))
        _DB_CACHE["sig"] = sig
        _DB_CACHE["pieces"] = [copy.copy(p) for p in pieces]
        _DB_CACHE["notes"] = list(notes)
    return make_plan(pieces, st, scan, stop_set, stop_muzzle, notes)