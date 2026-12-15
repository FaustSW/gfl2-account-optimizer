"""Storeroom > Weapon Attachments: the selected piece's panel, and the grid of pieces.

Mapped from screen recordings of scrolling the locked attachment list and opening a piece's details.

The panel shows each stat's value and a bar under it. The bar is drawn to scale:
- the full bar (x 1380-1835, 456 px) is 3x the stat's top base level (top base at 200%),
- the small white check at one third (x 1531-1532) is the top base level,
- the white part is the piece's base level, the orange part (calibrated pieces only) runs to the
  shown value.
So a calibrated piece's base levels can be read from the white part, and its kept boosts follow from
base and shown value (shown = base x (1 + boost), rounded up). No roll is needed to learn them.
The Details button shows nothing more (the same bars and values, plus a description).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import layout as L
from . import stats as S
from .ocr import Ocr
from .textparse import contains_phrase, parse_ratio, parse_stat_value, similar
from .vision import Rect, brightness, crop, ink_bbox_right

VALUE_CHARS = "+0123456789.%"
WEAPON_TYPES = ("HG", "SMG", "RF", "AR", "MG", "SG", "Blade")
SPECIAL_SLOT_WORDS = ("Special",)     # slots not named after the weapon type ("[Blade] ..." -> "Special Link")
# Every weapon has one slot without a set whose pieces have 4 stats: each gun's "<type> Muzzle", and the
# Blade's "Blade Edge" (an early scan stopped on one, which is how it was found). The other three slots hold set
# pieces with 3 stats. A slot word the app hasn't seen yet goes by the stat count and is noted.
FOUR_STAT_SLOT_WORDS = ("Muzzle", "Edge")
SET_SLOT_WORDS = ("Foregrip", "Sight", "Underbarrel", "Latch", "Link", "Bipod", "Adjuster")

# Set names known to the app (from the game's set list and the panel). OCR text is matched to the nearest one;
# a name that matches none is kept as read and reported, so a new set never stops a scan.
SET_NAMES = ("Summon Boost", "Corrosion Boost", "Burn Boost", "Hydro Boost", "Freeze Boost", "Electric Boost",
             "Physical Boost", "Close Assault", "Phase Strike", "Phase Resonance", "Emergency Repair",
             "Allay Support", "Ultimate Pursuit", "Double Strategy", "Shielded Recovery", "Tactical Calculus")
SET_MATCH = 0.8

BAR_TOL = 4                     # px: how far a bar end may sit from where the value puts it
BAR_LEVELS_APART = 1.5          # px: a calibrated stat's base must be this much nearer one level than any other


# ---- panel ----------------------------------------------------------------------------------------

@dataclass
class StoreStat:
    stat: str
    shown: int
    color: Optional[str]                  # 'orange' (calibrated) or 'white'
    white_px: Optional[int]               # length of the white part of the bar
    orange_px: Optional[int]              # length of the bar up to the end of the orange part
    base: Optional[int] = None
    boost: Optional[int] = None


@dataclass
class StorePanel:
    name: str = ""
    slot: str = ""
    stats: List[Tuple[str, int]] = field(default_factory=list)   # (stat, shown units) in panel order
    rows: List[StoreStat] = field(default_factory=list)
    set_name: Optional[str] = None
    equipped_by: Optional[str] = None
    locked: Optional[bool] = None
    calibrated: Optional[bool] = None
    unsure: List[str] = field(default_factory=list)              # stats whose base level the bar can't pin
    notes: List[str] = field(default_factory=list)               # worth a look, but not a reason to stop
    problems: List[str] = field(default_factory=list)

    @property
    def stat_names(self) -> Tuple[str, ...]:
        return tuple(s for s, _ in self.stats)

    @property
    def values(self) -> Dict[str, int]:
        return {s: v for s, v in self.stats}

    @property
    def bases(self) -> Optional[Dict[str, int]]:
        if not self.rows or any(r.base is None for r in self.rows):
            return None
        return {r.stat: r.base for r in self.rows}

    @property
    def boosts(self) -> Optional[Dict[str, int]]:
        if not self.rows or any(r.boost is None for r in self.rows):
            return None
        return {r.stat: r.boost for r in self.rows}

    @property
    def weapon(self) -> Optional[str]:
        m = re.match(r"^\[([A-Za-z]{2,5})\]", self.name)
        return m.group(1) if m else None

    @property
    def is_muzzle(self) -> bool:
        return len(self.stats) == 4

    def key(self) -> tuple:
        return (self.name, self.slot, tuple(self.stats), self.set_name, self.equipped_by, self.locked,
                tuple((r.stat, r.color, r.base, r.boost) for r in self.rows))

    def describe_stats(self) -> str:
        out = []
        for r in self.rows:
            txt = "%s %s" % (S.short(r.stat), S.format_value(r.stat, r.shown))
            if r.boost:
                txt += " (base %s, %d%%)" % (S.format_value(r.stat, r.base).lstrip("+"), r.boost)
            elif r.boost is None and r.color == "orange":
                txt += " (base not sure)"
            out.append(txt)
        return ", ".join(out)

    def summary(self) -> str:
        bits = ["%s (%s): %s" % (self.name, self.slot, self.describe_stats() or "no stats")]
        if self.set_name:
            bits.append("set %s" % self.set_name)
        if self.calibrated and self.boosts:
            bits.append("calibrated %d%%" % sum(self.boosts.values()))
        elif not self.calibrated:
            bits.append("not calibrated")
        bits.append("equipped by %s" % (self.equipped_by or "nobody"))
        if self.locked is False:
            bits.append("NOT locked")
        return "; ".join(bits)


def _px_class(b: int, g: int, r: int) -> str:
    if r > 150 and r - b > 80:
        return "O"
    if min(b, g, r) > 165 and max(b, g, r) - min(b, g, r) < 45:
        return "W"
    return "."


def bar_ends(img: np.ndarray, row: int) -> Tuple[Optional[int], Optional[int], bool]:
    """(white_px, orange_px, track_seen) of the bar under stat row `row` (0-3).

    white_px: length of the white run that starts at the bar's left end (None if the bar doesn't
    start white). orange_px: length from the left end to the last orange pixel (None without orange).
    track_seen: the gray track shows at the right end, i.e. there is a bar on this row at all."""
    y = L.ST_STAT_ROW_Y[row] + L.ST_BAR_DY
    x0, x1 = L.ST_BAR_X0, L.ST_BAR_X1
    strip = np.median(img[y - 1:y + 2, x0:x1 + 1].astype(np.int32), axis=0)   # 3 rows -> 1
    cls = [_px_class(int(p[0]), int(p[1]), int(p[2])) for p in strip]
    white = None
    if cls[0] == "W":
        n = 0
        while n < len(cls) and cls[n] == "W":
            n += 1
        white = n
    oranges = [i for i, c in enumerate(cls) if c == "O"]
    orange = (oranges[-1] + 1) if len(oranges) >= 6 else None
    tail = img[y - 1:y + 2, x1 - 40:x1 - 2].astype(np.int32)
    tmax = tail.max(axis=2)
    track = bool(((tmax > 45) & (tmax < 140)).mean() > 0.6) or (orange is not None and orange > L.ST_BAR_W - 45)
    return white, orange, track


def level_px(stat: str, units: int) -> float:
    """Bar length for a value of `units`: the top base level is one third of the bar."""
    top = S.BASE_LEVELS[stat][-1]
    return L.ST_BAR_W / 3.0 * units / top


def derive_base(stat: str, shown: int, color: Optional[str], white_px: Optional[int],
                orange_px: Optional[int]) -> Tuple[Optional[int], Optional[int], Optional[str], bool]:
    """(base, boost, problem, unsure) for one stat row, from its value, color and bar."""
    levels = S.BASE_LEVELS[stat]
    if color == "white":
        if shown not in levels:
            return None, None, "%s shows %s, which isn't a gold base level" % (stat, S.format_value(stat, shown)), False
        if orange_px is not None:
            return None, None, "%s has an orange bar but a white value" % stat, False
        if white_px is None or abs(white_px - level_px(stat, shown)) > BAR_TOL:
            return None, None, "%s: the bar (%s px) doesn't fit the value %s" % (
                stat, white_px, S.format_value(stat, shown)), False
        return shown, 0, None, False
    if color == "orange":
        if orange_px is None or abs(orange_px - level_px(stat, shown)) > BAR_TOL:
            return None, None, "%s: the orange bar (%s px) doesn't fit the value %s" % (
                stat, orange_px, S.format_value(stat, shown)), False
        if white_px is None:
            return None, None, "%s: no white part in its bar" % stat, False
        fits = []
        for b in levels:
            ks = [k for k in S.BOOST_VALUES if S.shown_value(b, k) == shown]
            if ks:
                fits.append((abs(white_px - level_px(stat, b)), b, ks[0]))
        near = sorted(f for f in fits if f[0] <= BAR_TOL)
        if not near:
            return None, None, "%s: no base level fits the bar (%d px) and the value %s" % (
                stat, white_px, S.format_value(stat, shown)), False
        if len(near) > 1 and near[1][0] - near[0][0] < BAR_LEVELS_APART:
            return None, None, None, True
        return near[0][1], near[0][2], None, False
    return None, None, "%s: can't tell the color of its value" % stat, False


def value_color(img: np.ndarray, box: Rect) -> Optional[str]:
    """'orange' (a calibrated value, BGR about 48/91/174) or 'white' (about 185/183/180), or None.

    While the panel fades in, white text is still gray (~150): that reads as None, so a half-drawn
    panel is never taken for a settled one."""
    px = crop(img, box).reshape(-1, 3).astype(np.int32)
    px = px[px.max(axis=1) >= 120]
    if len(px) < 12:
        return None
    b, g, r = px[:, 0], px[:, 1], px[:, 2]
    orange = (r > b + 80) & (r > g + 40) & (r >= 130)
    white = (px.max(axis=1) - px.min(axis=1) < 30) & (px.min(axis=1) >= 120)
    if orange.mean() >= 0.7:
        return "orange"
    if white.mean() >= 0.7 and float(np.median(px.max(axis=1))) >= 172:
        return "white"
    return None


def _value(img: np.ndarray, ocr: Ocr, stat: str, y: int) -> Tuple[Optional[int], Optional[str], str]:
    rect = (L.ST_VALUE_X[0], y - 15, L.ST_VALUE_X[1], y + 13)
    box = ink_bbox_right(img, rect, min_value=95, pad=6)
    text = ""
    v = None
    if box is not None:
        text, _ = ocr.line(img, box, allow=VALUE_CHARS, scale=2)
        v = parse_stat_value(text, S.is_percent(stat))
        if v is not None and v not in S.possible_shown(stat):
            v = None
    # dark-orange calibrated numbers occasionally drop a digit on a tight crop; retry wider at 3x
    if v is None:
        text2, _ = ocr.line(img, rect, allow=VALUE_CHARS, scale=3)
        v2 = parse_stat_value(text2, S.is_percent(stat))
        if v2 is not None and v2 in S.possible_shown(stat):
            text, v = text2, v2
            if box is None:
                box = rect
    if box is None or v is None:
        return None, None, text
    return v, value_color(img, box), text


def four_stat_slot(slot: str) -> Optional[bool]:
    """True for a muzzle-type slot (4 stats, no set: "AR Muzzle", "Blade Edge"), False for a set slot
    (3 stats and a set line), None for a slot word the app hasn't seen yet."""
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", slot)}
    if words & {w.lower() for w in FOUR_STAT_SLOT_WORDS}:
        return True
    if words & {w.lower() for w in SET_SLOT_WORDS}:
        return False
    return None


def match_set(text: str) -> Tuple[Optional[str], float]:
    best = max(SET_NAMES, key=lambda n: similar(text, n))
    r = similar(text, best)
    return (best, r) if r >= SET_MATCH else (None, r)


def _name(img: np.ndarray, ocr: Ocr) -> str:
    boxes = [b for b in ocr.boxes(img, L.ST_NAME) if re.search(r"[A-Za-z0-9]", b.text)]
    return " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 12), b.x0))).strip()


def lock_state(img: np.ndarray) -> Optional[bool]:
    b, g, r = (float(v) for v in crop(img, L.ST_LOCK_RECT).reshape(-1, 3).mean(axis=0))
    if r > 110 and r - b > 50:
        return True
    if max(b, g, r) - min(b, g, r) < 30 and max(b, g, r) > 80:
        return False
    return None


def read_storeroom_panel(img: np.ndarray, ocr: Ocr) -> StorePanel:
    p = StorePanel()
    p.name = _name(img, ocr)
    p.slot = ocr.line(img, L.ST_SLOT)[0].strip()
    m = re.match(r"^\[([A-Za-z]{2,5})\]\s*\S", p.name)
    if not m or m.group(1) not in WEAPON_TYPES:
        p.problems.append("piece name %r doesn't look like '[AR] ...'" % p.name)
    else:
        # the slot names the piece's weapon type ("SG Link"), except some Blade pieces: "[Blade] Steel
        # Ejector Rivet" is a "Special Link". Another weapon type there means a
        # misread; any other first word is kept as read and reported.
        sm = re.match(r"^([A-Za-z]+) [A-Z][A-Za-z]+$", p.slot)
        first = sm.group(1) if sm else None
        if not sm or (first in WEAPON_TYPES and first != m.group(1)):
            p.problems.append("slot %r doesn't go with the name %r" % (p.slot, p.name))
        elif first != m.group(1) and first not in SPECIAL_SLOT_WORDS:
            p.notes.append("slot %r: the app hasn't seen %r as a slot's first word before; kept as read" % (
                p.slot, first))
    for i, y in enumerate(L.ST_STAT_ROW_Y):
        label, _ = ocr.line(img, (L.ST_LABEL_X[0], y - 15, L.ST_LABEL_X[1], y + 13))
        stat = None if "[" in label or contains_phrase(label, "items", 0.85) else S.canonical_stat(label)
        white, orange, track = bar_ends(img, i)
        if stat is None:
            if i < 3:
                p.problems.append("row %d: %r is not a stat" % (i + 1, label))
            elif track:
                p.problems.append("row 4 has a bar but %r is not a stat" % label)
            break
        if not track:
            p.problems.append("%s has no bar under it" % stat)
        v, color, raw = _value(img, ocr, stat, y)
        if v is None:
            p.problems.append("couldn't read the value of %s (OCR %r)" % (stat, raw))
            continue
        base, boost, prob, unsure = derive_base(stat, v, color, white, orange)
        if prob:
            p.problems.append(prob)
        if unsure:
            p.unsure.append(stat)
        p.rows.append(StoreStat(stat, v, color, white, orange, base, boost))
        p.stats.append((stat, v))
    names = p.stat_names
    if len(set(names)) != len(names):
        p.problems.append("a stat appears twice: %s" % (names,))
    if len(p.stats) not in (3, 4):
        p.problems.append("read %d stats, expected 3 or 4" % len(p.stats))
    else:
        four = four_stat_slot(p.slot)
        if four is None:
            p.notes.append("slot %r: the app hasn't seen this slot before; with %d stats it's taken as a %s" % (
                p.slot, len(p.stats), "muzzle-type piece (no set)" if len(p.stats) == 4 else "set piece"))
        elif four != (len(p.stats) == 4):
            p.problems.append("slot %r and %d stats disagree" % (p.slot, len(p.stats)))
    colors = {r.color for r in p.rows}
    if colors == {"orange"}:
        p.calibrated = True
    elif colors == {"white"}:
        p.calibrated = False
    elif p.rows:
        p.problems.append("some values are orange (calibrated) and some white")
    if len(p.stats) == 3:
        text, _ = ocr.line(img, L.ST_SET_LINE)
        sm = re.match(r"^\W*(.+?)\s*[\[\(\{]\s*3\s*items?", text, re.IGNORECASE)
        if sm:
            raw = re.sub(r"\s+", " ", sm.group(1)).strip()
            known, _ = match_set(raw)
            p.set_name = known or raw
            if not known:
                p.notes.append("set %r is not one the app knows; kept as read" % raw)
        else:
            p.problems.append("couldn't read the set line (OCR %r)" % text)
    p.locked = lock_state(img)
    if p.locked is None:
        p.problems.append("can't tell whether the piece is locked")
    if brightness(img, L.ST_EQUIPPED_BAR) > 55:
        eq, _ = ocr.line(img, L.ST_EQUIPPED)
        em = re.search(r"(.+?)\s*Already\s*Equipped", eq, re.IGNORECASE)
        if em:
            p.equipped_by = re.sub(r"^[^0-9A-Za-z]+", "", em.group(1)).strip() or None
        if not p.equipped_by:
            p.problems.append("couldn't read who has it equipped (OCR %r)" % eq)
    return p


# ---- grid -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Grid:
    """Where a Storeroom list shows its tiles. The attachment list (ATT) and the key list (keyscan.KEY_GRID)
    use the same 9 columns and tile size, but the key list scrolls its section headers with the tiles, so
    its tiles show higher up (to y 106) and lower down (to y 973, there is no filter chip)."""
    view: Rect = L.ST_VIEW                 # where tiles can show
    full_top: int = L.ST_FULL_TOP          # a tile inside full_top..full_bottom is fully visible
    full_bottom: int = L.ST_FULL_BOTTOM
    click_max_y: int = L.ST_CLICK_MAX_Y    # never click lower


ATT = Grid()


def grid_gray(img: np.ndarray) -> np.ndarray:
    x0, y0, x1, y1 = L.ST_VIEW
    return img[y0:y1, x0:x1].max(axis=2).astype(np.float32)


def _tops_in(prof: np.ndarray) -> List[int]:
    """Where a tile's left edge starts: at least 4 dark lines before it (the 11 px gap between rows, of
    which the selection frame can light up the outer 6), then at least 20 bright lines (so the frame's
    own 5 px line is never taken for a tile) and mostly bright for 100 px."""
    tops, dark = [], 0
    for i in range(len(prof)):
        if prof[i] < 80:
            dark += 1
            continue
        if (dark >= 4 and i + 100 <= len(prof) and bool((prof[i:i + 20] >= 80).all())
                and float(np.median(prof[i:i + 100])) >= 90):
            tops.append(i)
        dark = 0
    return tops


def row_tops(img: np.ndarray, grid: Grid = ATT) -> List[int]:
    """Tops of the tile rows that start inside the visible grid (client y), from the dark gaps.

    Each column is looked at on its own (a short last row has tiles only on the left, and the
    selection frame lights up the gap above one tile), and a row counts if any column shows it.
    A top counts only after dark lines (the gap between rows, or the empty band above row 1), so a
    row cut off by the top of the list is never taken for a whole one."""
    x0, y0, x1, y1 = grid.view
    band = img[y0:y1]
    g = band.max(axis=2)
    # the selection frame is orange (red well above blue); the tiles' left edge is gray
    warm = band[:, :, 2].astype(np.int16) - band[:, :, 0].astype(np.int16) > 60
    seen: List[int] = []
    for c in range(9):
        cx = col_left(c)
        prof = g[:, cx + 1:cx + 6].mean(axis=1)              # the plain left edge of the tiles
        tops = _tops_in(prof)
        if not tops:
            # the selected tile's frame lights up the gap above it; with no other tile in its row (e.g. a
            # filtered list of 1 piece) no column shows that row, so look again with the frame's orange as dark
            cool = np.where(warm[:, cx + 1:cx + 6], 0, g[:, cx + 1:cx + 6]).mean(axis=1)
            tops = _tops_in(cool)
        seen.extend(tops)
    # columns agree to a px or two; the selected or hovered tile can show its top a few px off, so
    # nearby tops are one row, placed where most columns put it
    seen.sort()
    out: List[int] = []
    group: List[int] = []
    for t in seen + [10 ** 6]:
        if group and t - group[0] > 8:
            vals, counts = np.unique(group, return_counts=True)
            best = int(vals[counts == counts.max()].max())
            out.append(y0 + best)
            group = []
        group.append(t)
    return out


def col_left(col: int) -> int:
    return int(round(L.ST_TILE_X0 + col * L.ST_PITCH_X))


def tile_rect(col: int, top: int) -> Rect:
    x = col_left(col)
    return (x, top, x + L.ST_TILE, top + L.ST_TILE)


def tile_present(img: np.ndarray, col: int, top: int, grid: Grid = ATT) -> bool:
    """A piece's tile is there (an empty cell is the dark background). Looks at the tile's plain left
    edge, above the filter chip."""
    x0, y0, x1, y1 = tile_rect(col, top)
    ya, yb = max(y0 + 45, grid.view[1]), min(y0 + 100, grid.click_max_y + 10)
    if yb - ya < 15:
        return False
    edge = img[ya:yb, x0 + 2:x0 + 8].max(axis=2)
    return float(edge.mean()) > 120


def is_selected(img: np.ndarray, col: int, top: int, grid: Grid = ATT) -> bool:
    """The orange frame the game draws around the selected tile, in the 11 px gaps beside it.

    It sits 5-10 px outside the tile, or 7-11 px when the mouse hovers the tile (white frame inside)."""
    x0, y0, x1, y1 = tile_rect(col, top)
    ya, yb = max(y0 + 20, grid.view[1]), min(y1 - 20, grid.click_max_y)
    if yb - ya < 30:
        return False
    for xa, xb in ((x0 - 11, x0), (x1 + 1, x1 + 12)):
        s = img[ya:yb, xa:xb].astype(np.int32)
        orange = (s[:, :, 2] > 170) & (s[:, :, 2] - s[:, :, 0] > 110)
        if (orange.sum(axis=1) >= 2).mean() < 0.8:
            return False
    return True


def clickable(top: int, grid: Grid = ATT) -> bool:
    """The whole tile shows, and its click point (the middle) is above the filter chip."""
    return (top >= grid.full_top and top + L.ST_TILE <= grid.full_bottom
            and click_point(0, top)[1] <= grid.click_max_y)


def click_point(col: int, top: int) -> Tuple[int, int]:
    """Where a tile is clicked: its middle, clear of the lock/set badges (top left), the calibrated
    mark (top right) and the doll face (bottom right)."""
    return col_left(col) + L.ST_TILE // 2, top + L.ST_TILE // 2


SHIFT_MAX_MATCH = 8.0           # mean gray difference of the best shift (lossless shots match to ~1-3)
SHIFT_MARGIN = 6.0              # how much worse any shift more than 60 px away must be


def _shift_score(a: np.ndarray, b: np.ndarray, s: int) -> float:
    """Mean difference of the overlap when `b` is `a` moved up by s rows; the worst 15% of lines are
    left out (the selection frame and hover glow can differ between the two shots)."""
    ov = a.shape[0] - s
    rows = np.abs(a[s:s + ov] - b[:ov]).mean(axis=1)
    rows.sort()
    return float(rows[:max(1, int(len(rows) * 0.85))].mean())


def measure_shift(before: np.ndarray, after: np.ndarray, max_shift: int,
                  grid: Grid = ATT) -> Tuple[Optional[int], str]:
    """How many px the grid content moved UP between two settled screenshots (>= 0), or None.

    Only the part above the filter chip is compared. Every shift is tried; the best must match
    closely and clearly beat every shift more than 60 px away, because the grid repeats look-alike
    pieces. Needs at least 200 px of overlap, so one move may be at most ~580 px."""
    y0, y1 = grid.view[1], grid.click_max_y + 14
    x0, x1 = grid.view[0], grid.view[2]
    a = before[y0:y1, x0:x1].max(axis=2).astype(np.float32)
    b = after[y0:y1, x0:x1].max(axis=2).astype(np.float32)
    lim = min(max_shift, a.shape[0] - 200)
    a2, b2 = a[::2, ::2], b[::2, ::2]
    coarse = sorted((_shift_score(a2, b2, s // 2), s) for s in range(0, lim + 1, 2))
    if not coarse:
        return None, "no overlap"
    c = coarse[0][1]
    fine = sorted((_shift_score(a, b, s), s) for s in range(max(0, c - 3), min(lim, c + 3) + 1))
    best_d, best_s = fine[0]
    others = [d for d, s in coarse if abs(s - best_s) > 60]
    second = min(others) if others else 255.0
    note = "moved %d px (match %.1f, next best %.1f)" % (best_s, best_d, second)
    if best_d > SHIFT_MAX_MATCH or second < best_d + SHIFT_MARGIN or second < best_d * 1.6:
        return None, note
    return best_s, note


def same_view(a: np.ndarray, b: np.ndarray, grid: Grid = ATT) -> float:
    """Mean difference of the grid between two shots (0 = identical)."""
    x0, y0, x1, y1 = grid.view
    return float(np.abs(a[y0:y1, x0:x1].astype(np.int16) - b[y0:y1, x0:x1].astype(np.int16)).mean())


def panel_diff(a: np.ndarray, b: np.ndarray) -> float:
    x0, y0, x1, y1 = L.ST_PANEL
    return float(np.abs(a[y0:y1, x0:x1].astype(np.int16) - b[y0:y1, x0:x1].astype(np.int16)).mean())


def read_own(img: np.ndarray, ocr: Ocr) -> Optional[Tuple[int, int]]:
    text, _ = ocr.line(img, L.ST_OWN)
    m = re.search(r"([0-9OoIl|]{1,4})\s*/\s*([0-9OoIl|]{3,4})", text.replace(" ", ""))
    return parse_ratio(m.group(0)) if m else None


def read_chip(img: np.ndarray, ocr: Ocr) -> str:
    return ocr.line(img, L.ST_FILTER_CHIP)[0].strip()


def read_sort(img: np.ndarray, ocr: Ocr) -> str:
    return ocr.line(img, L.ST_SORT_TEXT)[0].strip()