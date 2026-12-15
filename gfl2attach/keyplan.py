"""Key plan: which Universal and Affinity keys each doll of each team uses, and which key stats to evolve.

Rules:
- A doll's Neural Helix: Fixed Keys 1-3 and her Expansion (Peak) Key are her own and always assumed owned
  (never scanned, not planned here). The Affinity slot takes an Affinity Key; the 3 Common slots take
  Universal Keys (Skill or Attribute). A key only goes in a slot of its own type.
- Keys are per formation preset: one key can sit in several teams at once, but only once inside one team
  (a Topologized key has extra copies for that), and never twice on one doll.
- Affinity slot: her own Affinity Key ("Boost active") first. When a doll's own Affinity Key isn't in the
  scan yet (she hasn't reached Affinity Lv.5), pick the best other Affinity Key without taking a
  teammate's own Affinity Key in the same formation.
- Common slots: her best Gold Skill Keys from data/key_picks.json first, then any remaining free keys
  ranked by their current stats (preferring already-maxed 5.0% x3 Gold Skill Keys and already-maxed
  Attribute Keys like Stacks of Cash ahead of un-evolved 3.0% Purple keys, without ever pulling un-evolved
  low-tier Skill Keys into the evolve queue).
- Evolution (EVOLVE_SKILL_ONLY = True): only 5* Gold Skill Keys (Universal Key: Skill) are ever queued for
  evolution/unlocking. Purple Attribute Keys cost nearly the exact same Conductors & Chain Keys while giving
  0% skill passive, so they are never evolved or queued in the planner.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import keys as K
from . import stats as S

HERE = os.path.dirname(os.path.abspath(__file__))
PICKS_JSON = os.path.join(HERE, "data", "key_picks.json")
MAX_VALUE = 50                      # 5.0% in tenths
UNLOCK_START = 5                    # 0.5% after Unlock Array
STEP = 5                            # +0.5% per Evolution step
CHAIN_PER_STEP = 65 / 4.0
CONDUCTOR_PER_STEP = 50 / 4.0
GOLD_PER_STEP = 9000
UNLOCK_CHAIN = 10
UNLOCK_CONDUCTOR = 20
UNLOCK_GOLD = 67000                 # 9 steps from 0.5% -> 5.0% (67,000 for 1 row, 134,000 for 2)
EVOLVE_ORDER = (S.ATTACK_BOOST, S.CRIT_DMG, S.CRIT_RATE, S.HEALTH_BOOST, S.DEFENSE_BOOST)
DAMAGE_WEIGHT = {S.ATTACK_BOOST: 1.0, S.CRIT_DMG: 0.9, S.CRIT_RATE: 0.8}
DEFAULT_RESERVE = {"chain": 0, "conductor": 200, "gold": 1000000}
EVOLVE_SKILL_ONLY = True            # Never evolve Purple Attribute Keys (Gold Skill Keys give same 5/5/5 + 10-20% DMG)

# Dolls whose stat scaling deviates from generic ATK% > CD > CR
PURE_HP_SCALERS = {"Springfield", "Liushih"}
PURE_DEF_SCALERS = {"Sabrina", "Andoris"}
CRIT_RICH_DOLLS = {"Makiatto", "Asteria", "Voymastina", "Klukai"}

_KEY_DB_CACHE: Dict[str, object] = {}


def clear_db_cache() -> None:
    _KEY_DB_CACHE.clear()


def load_picks(path: str = PICKS_JSON) -> Dict[str, List[str]]:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return {k: list(v) for k, v in d.items() if not k.startswith("_") or k == "_default"}
    except Exception:
        return {"_default": []}


def _norm(n: Optional[str]) -> str:
    return "".join(ch for ch in (n or "").lower() if ch.isalnum())


def same_doll(a: Optional[str], b: Optional[str]) -> bool:
    x, y = _norm(a), _norm(b)
    if not x or not y:
        return False
    return x == y or (len(x) > 4 and len(y) > 4 and (x.endswith(y) or y.endswith(x)))   # "Gnosis" ~ "Nemesis: Gnosis"


@dataclass
class OwnedKey:
    pos: int
    name: str
    kind: str
    stats: List[list]                  # [stat or Unknown, value tenths, color, base, extra 0/1]
    doll: Optional[str]
    topologized: Optional[int]
    equipped_by: Optional[str]

    @property
    def short_name(self) -> str:
        n = self.name.split(" - ", 1)
        return n[1] if len(n) == 2 else self.name

    @property
    def copies(self) -> int:
        return 1 + (self.topologized or 0)

    @property
    def blue(self) -> bool:
        """A lower rarity attribute key: 2 stats, no Unknown row, no bars, can't evolve."""
        return self.kind == K.ATTRIBUTE and not any(s[0] == K.UNKNOWN for s in self.stats) and len(self.stats) == 2

    @property
    def unknown_rows(self) -> int:
        return sum(1 for s in self.stats if s[0] == K.UNKNOWN)

    @property
    def maxed_all(self) -> bool:
        """True when an Attribute or Skill key has all 3 rows unlocked and at 5.0%."""
        if self.kind not in (K.ATTRIBUTE, K.SKILL) or self.blue:
            return False
        return (len(self.stats) >= 3 and self.unknown_rows == 0
                and all(s[0] != K.UNKNOWN and s[1] is not None and int(s[1]) >= MAX_VALUE for s in self.stats))

    def values(self) -> Dict[str, int]:
        return {s[0]: int(s[1]) for s in self.stats if s[0] != K.UNKNOWN and s[1] is not None}

    def evolvable(self) -> List[str]:
        """Stats Evolution can raise (Gold Skill Keys only when EVOLVE_SKILL_ONLY is enabled)."""
        allowed = (K.SKILL,) if EVOLVE_SKILL_ONLY else (K.ATTRIBUTE, K.SKILL)
        if self.kind not in allowed or self.blue:
            return []
        return [s[0] for s in self.stats if s[0] != K.UNKNOWN and s[1] is not None and s[1] < MAX_VALUE]

    def potential(self) -> Dict[str, int]:
        v = self.values()
        for st in self.evolvable():
            v[st] = MAX_VALUE
        return v

    def label(self) -> str:
        v = ", ".join("%s %.1f%%" % (S.short(s), x / 10.0) for s, x in self.values().items())
        u = self.unknown_rows
        if u:
            v = (v + ", " if v else "") + ("%d Unknown" % u)
        return "%s (%s)" % (self.short_name, v)


def key_from_row(r: dict) -> OwnedKey:
    return OwnedKey(int(r["pos"]), r["name"], r["kind"], [list(s) for s in r["stats"]], r.get("doll"),
                    r.get("topologized"), r.get("equipped_by"))


def doll_weights(name: str) -> Dict[str, float]:
    """How much she wants each key stat (per 1%): pure HP/DEF scalers put HP%/DEF% first, crit-capped
    carries favor ATK%/CD over CR, and standard ATK carries follow ATK% > CD > CR."""
    if name in PURE_HP_SCALERS:
        return {S.HEALTH_BOOST: 1.0, S.CRIT_DMG: 0.85, S.CRIT_RATE: 0.75,
                S.ATTACK_BOOST: 0.2 if name == "Liushih" else 0.1, S.DEFENSE_BOOST: 0.1}
    if name in PURE_DEF_SCALERS:
        return {S.DEFENSE_BOOST: 1.0, S.HEALTH_BOOST: 0.65, S.CRIT_DMG: 0.35, S.CRIT_RATE: 0.3,
                S.ATTACK_BOOST: 0.1}
    from . import planner as P
    ref = P.reference().get("dolls", {}).get(name) or {}
    listed = list(ref.get("stats") or [S.ATTACK_BOOST, S.CRIT_RATE, S.CRIT_DMG])
    w = {}
    for st in K.KEY_STATS:
        if st in DAMAGE_WEIGHT:
            w[st] = DAMAGE_WEIGHT[st] if (st in listed or S.ATTACK_BOOST in listed) else 0.3
        elif st in listed:
            w[st] = 0.75 if listed.index(st) < 2 else 0.55
        else:
            w[st] = 0.05
    if name in CRIT_RICH_DOLLS:
        w[S.ATTACK_BOOST] = 1.0
        w[S.CRIT_DMG] = 0.95
        w[S.CRIT_RATE] = 0.55
    elif S.CRIT_RATE not in listed and S.CRIT_DMG not in listed:
        w[S.CRIT_RATE] = min(w[S.CRIT_RATE], 0.3)
        w[S.CRIT_DMG] = min(w[S.CRIT_DMG], 0.3)
    return w


def wanted(name: str) -> List[str]:
    """Wanted stats in this doll's exact priority order (highest weight first, then EVOLVE_ORDER)."""
    w = doll_weights(name)
    keep = [s for s in EVOLVE_ORDER if w.get(s, 0) >= 0.5]
    keep.sort(key=lambda s: (-w.get(s, 0.0), EVOLVE_ORDER.index(s)))
    return keep


def score(k: OwnedKey, w: Dict[str, float], potential: bool = True) -> float:
    v = k.potential() if potential else k.values()
    return sum(w.get(s, 0.0) * x / 10.0 for s, x in v.items())


@dataclass
class DollKeys:
    doll: str
    formation: str
    common: List[Optional[OwnedKey]]
    affinity: Optional[OwnedKey]
    notes: List[str] = field(default_factory=list)

    def keys(self) -> List[OwnedKey]:
        return [k for k in self.common + [self.affinity] if k is not None]

    def totals(self, after: bool = False) -> Dict[str, int]:
        t: Counter = Counter()
        want = wanted(self.doll)
        want_set = set(want)
        allowed = (K.SKILL,) if EVOLVE_SKILL_ONLY else (K.ATTRIBUTE, K.SKILL)
        for k in self.keys():
            v = k.values()
            if after and k.kind in allowed and not k.blue:
                for s in k.evolvable():
                    if s in want_set:
                        v[s] = MAX_VALUE
                if k.unknown_rows > 0:
                    cands = [s for s in want if s not in v]
                    for s in cands[:k.unknown_rows]:
                        v[s] = MAX_VALUE
            for s, x in v.items():
                t[s] += x
        return dict(t)

    def totals_text(self, after: bool = False) -> str:
        t = self.totals(after)
        return ", ".join("%s %.1f%%" % (S.short(s), t[s] / 10.0) for s in EVOLVE_ORDER if t.get(s))

    def short(self) -> str:
        c = [k.short_name if k else "-" for k in self.common]
        a = self.affinity.short_name if self.affinity else "-"
        return "Keys: %s | Aff: %s" % (", ".join(c), a)


@dataclass
class EvolveItem:
    key: OwnedKey
    users: List[str]                   # dolls whose plan uses it (best first)
    steps: List[Tuple[str, int, int]]  # (stat, from tenths, to tenths)
    rank: int                          # the best user's place in the planner order
    unlocks: List[str] = field(default_factory=list)  # stats to unlock via Unlock Array then evolve to 5.0%

    @property
    def n_steps(self) -> int:
        return sum((b - a) // STEP for _, a, b in self.steps) + len(self.unlocks) * ((MAX_VALUE - UNLOCK_START) // STEP)

    @property
    def urgency(self) -> str:
        """'unupgraded' (2 locked rows), 'partial' (1 locked row), or 'boost' (unlocked stats under 5.0%)."""
        if len(self.unlocks) >= 2:
            return "unupgraded"
        if len(self.unlocks) == 1:
            return "partial"
        return "boost"

    @property
    def status_badge(self) -> str:
        """Short scannable status label for Planner & Upgrade Queue."""
        if len(self.unlocks) >= 2:
            return "NEEDS UPGRADE (2 locked)"
        if len(self.unlocks) == 1:
            return "ALMOST DONE (1 locked)"
        return "BOOST TO 5.0%"

    def cost(self) -> Tuple[int, int, int]:
        n = sum((b - a) // STEP for _, a, b in self.steps)
        u = len(self.unlocks)
        u_steps = u * ((MAX_VALUE - UNLOCK_START) // STEP)
        return (int(round((n + u_steps) * CHAIN_PER_STEP + u * UNLOCK_CHAIN)),
                int(round((n + u_steps) * CONDUCTOR_PER_STEP + u * UNLOCK_CONDUCTOR)),
                n * GOLD_PER_STEP + u * UNLOCK_GOLD)

    def steps_text(self) -> str:
        parts = ["%s %.1f->%.1f%%" % (S.short(s), a / 10.0, b / 10.0) for s, a, b in self.steps]
        parts += ["Unlock %s -> 5.0%%" % S.short(s) for s in self.unlocks]
        return ", ".join(parts)


@dataclass
class KeyPlan:
    scan: Optional[dict]
    keys: List[OwnedKey]
    teams: Dict[str, Dict[str, DollKeys]]       # formation -> doll -> her keys there
    evolve: List[EvolveItem]
    notes: List[str]

    def for_doll(self, formation: str, doll: str) -> Optional[DollKeys]:
        return self.teams.get(formation, {}).get(doll)

    def any_for(self, doll: str) -> Optional[DollKeys]:
        for t in self.teams.values():
            if doll in t:
                return t[doll]
        return None

    def evolve_for(self, doll: str) -> List[EvolveItem]:
        return [e for e in self.evolve if doll in e.users]

    def evolve_for_in(self, formation: str, doll: str) -> List[EvolveItem]:
        """Only the EvolveItems actually slotted on `doll` inside `formation`."""
        dk = self.for_doll(formation, doll) or self.any_for(doll)
        if dk is None:
            return []
        mine = {k.pos for k in dk.common if k is not None}
        return [e for e in self.evolve if e.key.pos in mine]


def make_plan(rows: Sequence[dict], st: dict, scan: Optional[dict] = None,
              picks: Optional[Dict[str, List[str]]] = None) -> KeyPlan:
    from . import planner as P
    picks = picks if picks is not None else load_picks()
    keys = [key_from_row(r) for r in rows]
    notes: List[str] = []
    if scan is None:
        notes.append("No key scan yet: Run tab, step 5 (Scan keys).")
    elif scan.get("status") != "complete":
        notes.append("Key scan #%d is %s: keys it didn't reach aren't planned." % (scan["id"], scan.get("status")))
    forms = sorted(st.get("formations", []), key=lambda f: f.get("rank", 9))
    order = P.doll_order(st, forms)
    rank = {d: i for i, d in enumerate(order)}
    skill = [k for k in keys if k.kind == K.SKILL]
    attr = [k for k in keys if k.kind == K.ATTRIBUTE]
    aff = [k for k in keys if k.kind == K.AFFINITY]
    earlier: Dict[str, Set[int]] = {}            # doll -> keys she has in a team planned before
    teams: Dict[str, Dict[str, DollKeys]] = {}
    for f in forms:
        used: Counter = Counter()
        names = [s[0] for s in f.get("slots", []) if s and s[0]]
        team: Dict[str, DollKeys] = {}
        for doll in sorted(names, key=lambda d: rank.get(d, 99)):
            w = doll_weights(doll)
            mine: List[OwnedKey] = []
            dk = DollKeys(doll, f["name"], [], None)
            for owner in picks.get(doll, picks.get("_default", [])):
                if len(mine) >= 3:
                    break
                for k in skill:
                    if same_doll(k.doll, owner) and used[k.pos] < k.copies and k not in mine:
                        mine.append(k)
                        used[k.pos] += 1
                        break
            n_skill = len(mine)
            prev = earlier.get(doll, set())
            # Fill remaining slots by ACTUAL current stat score: already-maxed 5.0% x3 Gold Skill Keys
            # and already-maxed Attribute Keys (e.g. Stacks of Cash on Liushih) beat un-evolved 3.0% Purples,
            # while never dragging un-evolved, low-value Skill Keys into the evolve queue.
            free = [k for k in skill if k.maxed_all and used[k.pos] < k.copies and k not in mine]
            free += [k for k in attr if used[k.pos] < k.copies and k not in mine]
            free.sort(key=lambda k: (
                -round(score(k, w, False), 3),
                -(k.kind == K.SKILL),
                -(k.pos in prev),
                -int(same_doll(k.equipped_by, doll)),
                k.pos,
            ))
            for k in free:
                if len(mine) >= 3:
                    break
                if k in mine:
                    continue
                mine.append(k)
                used[k.pos] += 1
            if n_skill < 3 and picks.get(doll, picks.get("_default", [])):
                dk.notes.append("%d skill key%s from her pick list free here" % (n_skill, "" if n_skill == 1 else "s"))
            dk.common = mine + [None] * (3 - len(mine))
            own = [k for k in aff if same_doll(k.doll, doll) and used[k.pos] < k.copies]
            if own:
                dk.affinity = own[0]
            else:
                teammates = [m for m in names if m != doll]
                cand = [k for k in aff if used[k.pos] < k.copies]
                # Never steal an Affinity Key belonging to a teammate in this same formation when another exists
                cand.sort(key=lambda k: (
                    any(same_doll(k.doll, m) for m in teammates),
                    -round(score(k, w, False), 3),
                    -(k.pos in prev),
                    k.pos,
                ))
                dk.affinity = cand[0] if cand else None
                dk.notes.append("her own Affinity Key isn't in the scan" if not any(same_doll(k.doll, doll) for k in aff)
                                else "her own Affinity Key is taken in this team")
            if dk.affinity is not None:
                used[dk.affinity.pos] += 1
            earlier.setdefault(doll, set()).update(k.pos for k in dk.keys())
            team[doll] = dk
        teams[f["name"]] = team
    # evolve queue: only Gold Skill Keys (never Purple Attribute Keys when EVOLVE_SKILL_ONLY is enabled)
    allowed_kinds = (K.SKILL,) if EVOLVE_SKILL_ONLY else (K.ATTRIBUTE, K.SKILL)
    users: Dict[int, List[str]] = {}
    by_pos = {k.pos: k for k in keys}
    for team in teams.values():
        for doll, dk in team.items():
            for k in dk.common:
                if k is not None and k.kind in allowed_kinds and doll not in users.setdefault(k.pos, []):
                    users[k.pos].append(doll)
    evolve: List[EvolveItem] = []
    for pos, us in users.items():
        k = by_pos[pos]
        if k.blue:
            continue
        us.sort(key=lambda d: rank.get(d, 99))
        want_list: List[str] = []
        for d in us:
            for s in wanted(d):
                if s not in want_list:
                    want_list.append(s)
        want = set(want_list)
        vals = k.values()
        steps = [(s, vals[s], MAX_VALUE) for s in want_list if s in k.evolvable() and s in want]
        unlocks: List[str] = []
        if k.unknown_rows > 0:
            cands = [s for s in want_list if s not in vals]
            unlocks = cands[:k.unknown_rows]
        if steps or unlocks:
            evolve.append(EvolveItem(k, us, steps, rank.get(us[0], 99), unlocks))
    evolve.sort(key=lambda e: (e.rank, -sum(DAMAGE_WEIGHT.get(s, 0.5) for s, _, _ in e.steps)
                               - sum(DAMAGE_WEIGHT.get(s, 0.5) for s in e.unlocks), e.key.pos))
    return KeyPlan(scan, keys, teams, evolve, notes)


def plan_from_db(db, st: dict) -> KeyPlan:
    scan = db.latest_key_scan()
    if scan is None:
        return make_plan([], st, None)
    sig = (id(db), getattr(db, "revision", None), scan["id"], scan.get("keys"), scan.get("status"), scan.get("finished"))
    if _KEY_DB_CACHE.get("sig") == sig:
        rows = _KEY_DB_CACHE["rows"]
    else:
        rows = db.keys(scan["id"])
        _KEY_DB_CACHE["sig"] = sig
        _KEY_DB_CACHE["rows"] = rows
    return make_plan(rows, st, scan)


def reserve(st: dict) -> Dict[str, int]:
    r = dict(DEFAULT_RESERVE)
    r.update({k: int(v) for k, v in (st.get("key_reserve") or {}).items() if k in r})
    return r