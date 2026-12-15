"""The calibration rules as pure functions: which roll to keep, when a piece is finished, and budget checks.

No screen, OCR or input code lives here, so every rule can be unit-tested.

Piece modes
- carry:   every stat on the piece is wanted. Orange chips off. Keep only rolls with every stat at
           100%+ whose total beats the kept roll. Stop at 460% (set piece) / 580% (muzzle).
           Caps 120 / 130 rolls.
- useless: exactly one stat is unwanted (a 3-of-4 muzzle, or a set piece with 2 good stats).
           Orange chips on for every stat on every roll; the unwanted stat is left out of the total.
           Stop when the useful stats reach 450% (three) or 300% (two). Caps 60 / 40 rolls.
- support: supports, healers, tanks. One roll with orange chips on, keep it, never reroll.

Keep rule for one batch (carry and useless):
1. A roll is eligible when every stat on the piece is at 100%+ (Extreme Calibration needs that).
2. Candidates are eligible rolls whose counted total beats the kept roll's. A kept roll that is not
   eligible counts as nothing, so any eligible roll beats it (every piece must leave Stage 1 with
   Extreme Calibration unlocked).
3. Among candidates within 20% of the best candidate's total, prefer the higher Attack Boost
   (on a muzzle Attack Boost + Critical Damage); then the higher total; then the higher rank.
4. No candidate: Restore.
The stop total (460% / 580%) is not part of this rule: an eligible upgrade below it is still kept
with Confirm; the stop only decides when the piece is finished.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from . import stats as S

MODE_CARRY = "carry"
MODE_USELESS = "useless"
MODE_SUPPORT = "support"
MODES = (MODE_CARRY, MODE_USELESS, MODE_SUPPORT)


@dataclass(frozen=True)
class Rules:
    stop_set: int = 460
    stop_muzzle: int = 580
    stop_useless_three: int = 450
    stop_useless_two: int = 300
    cap_set: int = 120
    cap_muzzle: int = 130
    cap_useless_muzzle: int = 60
    cap_useless_set: int = 40
    tie_window: int = 20
    batch_max: int = 3             # rolls per batch: the game's result list shows 3 without scrolling (and
                                   # it scrolls only ~24 px per wheel turn, so longer lists aren't read)
    roll_gold: int = 20000
    chip_gold: int = 8000
    crystals_per_roll: int = 25


@dataclass(frozen=True)
class PieceSpec:
    stats: Tuple[str, ...]          # stat names on the piece, in panel order
    is_muzzle: bool
    mode: str
    useless: Optional[str]
    stop_total: Optional[int]       # counted total that ends rolling; None for a support piece
    cap_rolls: int
    priority: Tuple[str, ...]       # tie-break stats
    tie_window: int
    batch_max: int

    @property
    def counted(self) -> Tuple[str, ...]:
        return tuple(s for s in self.stats if s != self.useless)

    @property
    def chips_on(self) -> bool:
        return self.mode in (MODE_USELESS, MODE_SUPPORT)

    def describe(self) -> str:
        if self.mode == MODE_SUPPORT:
            return "support piece: one roll with orange chips, keep it"
        kind = "muzzle" if self.is_muzzle else "set piece"
        if self.mode == MODE_USELESS:
            return "%s with useless %s: orange chips on, stop at %d%% on %s, cap %d rolls" % (
                kind, self.useless, self.stop_total, " + ".join(self.counted), self.cap_rolls)
        return "%s: orange chips off, stop at %d%%, cap %d rolls" % (kind, self.stop_total, self.cap_rolls)


def make_spec(piece_stats: Sequence[str], is_muzzle: bool, mode: str, useless: Optional[str] = None,
              rules: Rules = Rules()) -> PieceSpec:
    piece_stats = tuple(piece_stats)
    for s in piece_stats:
        if s not in S.ALL_STATS:
            raise ValueError("unknown stat %r" % (s,))
    if len(set(piece_stats)) != len(piece_stats):
        raise ValueError("duplicate stat on piece: %r" % (piece_stats,))
    want = 4 if is_muzzle else 3
    if len(piece_stats) != want:
        raise ValueError("a gold %s has %d stats, got %d" % ("muzzle" if is_muzzle else "set piece", want, len(piece_stats)))
    if mode not in MODES:
        raise ValueError("unknown mode %r" % (mode,))
    if mode == MODE_USELESS:
        if useless not in piece_stats:
            raise ValueError("useless stat %r is not on the piece" % (useless,))
    elif useless is not None:
        raise ValueError("only the useless mode takes a useless stat")
    if mode == MODE_CARRY:
        stop = rules.stop_muzzle if is_muzzle else rules.stop_set
        cap = rules.cap_muzzle if is_muzzle else rules.cap_set
    elif mode == MODE_USELESS:
        useful = len(piece_stats) - 1
        stop = rules.stop_useless_three if useful == 3 else rules.stop_useless_two
        cap = rules.cap_useless_muzzle if is_muzzle else rules.cap_useless_set
    else:
        stop, cap = None, 1
    pri = [S.ATTACK_BOOST] + ([S.CRIT_DMG] if is_muzzle else [])
    priority = tuple(p for p in pri if p in piece_stats and p != useless)
    return PieceSpec(piece_stats, is_muzzle, mode, useless, stop, cap, priority, rules.tie_window, rules.batch_max)


def suggest_mode(piece_stats: Sequence[str], wanted: Sequence[str], is_support: bool) -> Tuple[str, Optional[str]]:
    """Mode for a piece on a doll: support dolls -> support; one unwanted stat -> useless."""
    if is_support:
        return MODE_SUPPORT, None
    unwanted = [s for s in piece_stats if s not in set(wanted)]
    if not unwanted:
        return MODE_CARRY, None
    if len(unwanted) == 1:
        return MODE_USELESS, unwanted[0]
    raise ValueError("piece has %d stats the doll doesn't want (%s); it shouldn't be in her kit"
                     % (len(unwanted), ", ".join(unwanted)))


def eligible(spec: PieceSpec, boosts: Mapping[str, int]) -> bool:
    return all(boosts[s] >= 100 for s in spec.stats)


def score(spec: PieceSpec, boosts: Mapping[str, int]) -> int:
    return sum(boosts[s] for s in spec.counted)


def is_fresh(spec: PieceSpec, boosts: Mapping[str, int]) -> bool:
    return all(boosts[s] == 0 for s in spec.stats)


def is_done(spec: PieceSpec, boosts: Mapping[str, int]) -> bool:
    if spec.mode == MODE_SUPPORT:
        return not is_fresh(spec, boosts)
    return eligible(spec, boosts) and score(spec, boosts) >= spec.stop_total


def roll_gold(spec: PieceSpec, rules: Rules = Rules()) -> int:
    return rules.roll_gold + (rules.chip_gold * len(spec.stats) if spec.chips_on else 0)


def next_batch_count(spec: PieceSpec, rolls_used: int) -> int:
    """Rolls for the next batch: 1 for a support piece, else batch_max (3) but never past the cap."""
    if spec.mode == MODE_SUPPORT:
        return 1
    return max(0, min(spec.batch_max, spec.cap_rolls - rolls_used))


@dataclass(frozen=True)
class Roll:
    rank: int
    new: Mapping[str, int]


@dataclass(frozen=True)
class Decision:
    keep: Optional[Roll]
    reason: str
    candidates: Tuple[int, ...] = ()
    done_after: bool = False


def choose(spec: PieceSpec, current: Mapping[str, int], rolls: Sequence[Roll]) -> Decision:
    """Which roll of a batch to keep (or None = Restore). `current` is the kept roll before the batch."""
    if not rolls:
        return Decision(None, "the batch made no rolls")
    if spec.mode == MODE_SUPPORT:
        if not is_fresh(spec, current):
            return Decision(None, "support piece was rolled before; it is never rerolled, so Restore", done_after=True)
        if len(rolls) != 1:
            return Decision(None, "a support piece gets exactly one roll, the batch made %d" % len(rolls))
        return Decision(rolls[0], "support piece: keep its single roll", (rolls[0].rank,), done_after=True)

    cur_ok = eligible(spec, current)
    cur_score = score(spec, current) if cur_ok else None
    cands = [r for r in rolls if eligible(spec, r.new) and (cur_score is None or score(spec, r.new) > cur_score)]
    if not cands:
        n_elig = sum(1 for r in rolls if eligible(spec, r.new))
        if n_elig == 0:
            why = "no roll has every stat at 100%+"
        else:
            best = max(score(spec, r.new) for r in rolls if eligible(spec, r.new))
            why = "best eligible roll totals %d%%, not above the kept %d%%" % (best, cur_score)
        return Decision(None, why + "; Restore")
    best = max(score(spec, r.new) for r in cands)
    window = [r for r in cands if score(spec, r.new) >= best - spec.tie_window]

    def key(r: Roll):
        return (sum(r.new[p] for p in spec.priority), score(spec, r.new), -r.rank)

    pick = max(window, key=key)
    tail = ""
    if score(spec, pick.new) != best:
        tail = " (within %d%% of the best %d%%, chosen for higher %s)" % (
            spec.tie_window, best, " + ".join(spec.priority))
    if cur_score is not None:
        vs = "beats the kept %d%%" % cur_score
    elif is_fresh(spec, current):
        vs = "the piece was never calibrated"
    else:
        vs = "beats the kept roll (not every stat at 100%+)"
    done = is_done(spec, pick.new)
    if spec.stop_total is not None:          # the stop only ends rolling; it never turns a keep into a Restore
        vs += ("; reaches the %d%% stop, so the piece is done" if done else
               "; under the %d%% stop, so it is kept and rolling goes on") % spec.stop_total
    reason = "keep #%d: total %d%%%s, %s" % (pick.rank, score(spec, pick.new), tail, vs)
    return Decision(pick, reason, tuple(r.rank for r in cands), done_after=done)


# ---- checks on what the game shows -------------------------------------------------------------

@dataclass
class Entry:
    """One entry of the 'Batch Calibration Successful' list, as read from the screen."""
    rank: int
    total_shown: int
    kept: Dict[str, int]
    new: Dict[str, int]
    total_color: Optional[str] = None          # 'green' | 'white' | 'red' | None (not read)
    new_colors: Dict[str, Optional[str]] = field(default_factory=dict)

    def as_roll(self) -> Roll:
        return Roll(self.rank, dict(self.new))


def _expected_color(new: int, old: int) -> str:
    return "green" if new > old else ("red" if new < old else "white")


def check_results(spec: PieceSpec, entries: Sequence[Entry], count_requested: int,
                  expected_kept: Optional[Mapping[str, int]] = None) -> List[str]:
    """Every way the result list can disagree with itself or with what we know. Empty = all good."""
    probs: List[str] = []
    if not entries:
        return ["no entries were read"]
    n = len(entries)
    if n > count_requested:
        probs.append("%d entries for a batch of %d" % (n, count_requested))
    ranks = [e.rank for e in entries]
    if ranks != list(range(1, n + 1)):
        probs.append("ranks are %s, expected 1..%d" % (ranks, n))
    want = set(spec.stats)
    kept0 = None
    for e in entries:
        tag = "#%d" % e.rank
        if set(e.new) != want or set(e.kept) != want:
            probs.append("%s has stats %s/%s, the piece has %s" % (tag, sorted(e.kept), sorted(e.new), sorted(want)))
            continue
        for s in spec.stats:
            if not S.is_valid_boost(e.new[s]):
                probs.append("%s %s new %r is not a valid roll" % (tag, s, e.new[s]))
            if not S.is_valid_boost(e.kept[s], allow_zero=True):
                probs.append("%s %s kept %r is not a valid value" % (tag, s, e.kept[s]))
        if kept0 is None:
            kept0 = dict(e.kept)
        elif dict(e.kept) != kept0:
            probs.append("%s kept values %s differ from #1's %s" % (tag, dict(e.kept), kept0))
        if sum(e.new.values()) != e.total_shown:
            probs.append("%s total %d%% is not the sum of its rolls (%d%%)" % (tag, e.total_shown, sum(e.new.values())))
        kept_sum = sum(e.kept.values())
        if e.total_color is not None and e.total_color != _expected_color(e.total_shown, kept_sum):
            probs.append("%s total %d%% is %s, expected %s against the kept %d%%" % (
                tag, e.total_shown, e.total_color, _expected_color(e.total_shown, kept_sum), kept_sum))
        for s, col in e.new_colors.items():
            if col is not None and s in e.new and s in e.kept and col != _expected_color(e.new[s], e.kept[s]):
                probs.append("%s %s %d%% shows %s, expected %s against the kept %d%%" % (
                    tag, s, e.new[s], col, _expected_color(e.new[s], e.kept[s]), e.kept[s]))
        if spec.chips_on and any(e.new[s] < 100 for s in spec.stats if s in e.new):
            probs.append("%s has a stat under 100%% although orange chips should floor every stat" % tag)
    totals = [e.total_shown for e in entries]
    if any(a < b for a, b in zip(totals, totals[1:])):
        probs.append("list is not sorted by total: %s" % totals)
    if expected_kept is not None and kept0 is not None and dict(kept0) != {s: expected_kept[s] for s in spec.stats}:
        probs.append("kept values %s don't match the piece's known state %s" % (kept0, dict(expected_kept)))
    return probs


def expected_panel(bases: Mapping[str, int], boosts: Mapping[str, int]) -> Dict[str, int]:
    return {s: S.shown_value(bases[s], boosts[s]) for s in bases}


def derive_bases(panel: Mapping[str, int], boosts: Mapping[str, int]) -> Tuple[Dict[str, int], List[str]]:
    """Base level of each stat from the shown value and the kept boost (unique for gold pieces)."""
    bases, probs = {}, []
    for s, shown in panel.items():
        b = S.base_from_shown(s, shown, boosts[s])
        if b is None:
            probs.append("%s shows %s, which no gold base fits at %d%%" % (s, S.format_value(s, shown), boosts[s]))
        else:
            bases[s] = b
    return bases, probs


def chips_to_z(bases: Mapping[str, int], boosts: Mapping[str, int], only: Optional[Sequence[str]] = None) -> Optional[int]:
    total = 0
    for s in (only or bases.keys()):
        c = S.chips_to_max(s, bases.get(s), boosts[s])
        if c is None:
            return None
        total += c
    return total


# ---- budgets -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Budget:
    """Spending limits from settings.ini. Floors and the checkpoint are off at 0; the two session limits
    must be set above 0 before the app will calibrate anything."""
    gold_floor: int = 0                    # never let gold go below this
    halfway_gold_left: int = 0             # checkpoint: stop and ask for a review once gold would drop under it
    crystal_floor: int = 0                 # never let Focusing Crystal Clusters go below this
    session_gold_limit: int = 0            # most gold one session may spend
    session_roll_limit: int = 0            # most rolls one session may spend
    reserve_gold: int = 0                  # gold held back for a kit you plan to build later


def budget_problem(b: Budget, gold_now: int, crystals_now: int, batch_rolls: int, gold_per_roll: int,
                   crystals_per_roll: int, session_gold: int, session_rolls: int) -> Optional[str]:
    cost = batch_rolls * gold_per_roll
    need_crystals = batch_rolls * crystals_per_roll
    if b.session_gold_limit <= 0 or b.session_roll_limit <= 0:
        return ("session_gold_limit and session_roll_limit in settings.ini are still 0: set how much gold and how "
                "many rolls one session may spend, then restart the app")
    if gold_now - cost < b.gold_floor:
        return "gold %s minus this batch (%s) would go under the floor %s" % (fmt(gold_now), fmt(cost), fmt(b.gold_floor))
    if gold_now - cost < b.reserve_gold:
        return ("gold %s minus this batch (%s) would dip into the %s held back for the next kit "
                "(reserve_gold in settings.ini)" % (fmt(gold_now), fmt(cost), fmt(b.reserve_gold)))
    if gold_now - cost < b.halfway_gold_left:
        return ("halfway checkpoint: gold %s minus this batch (%s) would go under %s. Check the rolls "
                "against the plan, then lower halfway_gold_left in settings.ini to go on"
                % (fmt(gold_now), fmt(cost), fmt(b.halfway_gold_left)))
    if crystals_now - need_crystals < b.crystal_floor:
        return "crystals %s minus this batch (%d) would go under %d" % (fmt(crystals_now), need_crystals, b.crystal_floor)
    if session_gold + cost > b.session_gold_limit:
        return "this session's gold limit %s would be passed (%s spent so far)" % (fmt(b.session_gold_limit), fmt(session_gold))
    if session_rolls + batch_rolls > b.session_roll_limit:
        return "this session's roll limit %d would be passed (%d so far)" % (b.session_roll_limit, session_rolls)
    return None


def fmt(n: int) -> str:
    return "{:,}".format(n)
