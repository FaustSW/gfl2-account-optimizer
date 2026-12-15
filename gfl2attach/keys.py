"""Storeroom > Keys: the selected key's details panel and the section headers of the key list.

Mapped from screen recordings of the key list and of opening a Universal Key.

Three kinds of key, one list section each (in this order in the game):
- "Universal Key: Attribute" (purple/blue, "Common Key - Critical Singularity"): 2 stats (2.0-3.0%, each
  evolvable to 5.0%) + 1 "Unknown" row that Unlock Array fills with a stat at 0.5%. Has a lock icon.
- "Universal Key: Skill" (gold, a doll's own Common Key, "Common Key - Shredding Legato"): 1 stat at 5.0%
  + 2 "Unknown" rows, a skill text ("... This one belongs to Voymastina"), "Obtain Methods: Neural Helix -
  Voymastina" and "Common Key has been Topologized 0/3 time(s)". No lock icon (gold keys can't be dismantled).
- "Affinity Key" ("Affinity Key - Scorching Protection"): 3 stats at ~3.0%, "... equipped by Krolik",
  "Obtain Methods: Krolik's Affinity".

Values are in tenths of a percent (3.0% -> 30), like stats.py. On Universal keys the bar under each stat is
to scale (full bar = 5.0%): the white part is the value it came with, an orange part (and an orange value)
is what Evolution added. An unlocked "Unknown" row starts at 0.5% (for example a Critical Damage row
evolved 0.5% -> 5.0% is all orange after a 46 px white start). Affinity key bars use another scale
(3.0% fills 301 px), so they are only recorded.

Read only: nothing here clicks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

from . import layout as L
from . import stats as S
from .ocr import Ocr
from .storeroom import lock_state, value_color
from .textparse import parse_stat_value, similar
from .vision import brightness, crop, ink_bbox_right

ATTRIBUTE = "Universal Key: Attribute"
SKILL = "Universal Key: Skill"
AFFINITY = "Affinity Key"
KINDS = (ATTRIBUTE, SKILL, AFFINITY)
SHORT = {ATTRIBUTE: "attribute", SKILL: "skill", AFFINITY: "affinity"}
NATIVE_ROWS = {ATTRIBUTE: 2, SKILL: 1, AFFINITY: 3}     # stats a key comes with; the rest are Unlock Array rows
KEY_STATS = (S.CRIT_RATE, S.CRIT_DMG, S.ATTACK_BOOST, S.HEALTH_BOOST, S.DEFENSE_BOOST)
KIND_MATCH = 0.8
BAR_TOL = 8                    # px; 0.5% is 45 px of bar
UNKNOWN = "Unknown"


def match_kind(text: str) -> Optional[str]:
    t = re.sub(r"\s+", " ", text.replace(";", ":")).strip()
    best = max(KINDS, key=lambda k: similar(t, k))
    return best if similar(t, best) >= KIND_MATCH else None


@dataclass
class KeyStat:
    stat: str                          # a stat name, or UNKNOWN (a row not unlocked yet)
    value: Optional[int] = None        # tenths of a percent
    color: Optional[str] = None        # 'orange' (evolved) or 'white'
    white_px: Optional[int] = None
    end_px: Optional[int] = None       # bar length up to the end of its orange (or white) part
    extra: bool = False                # an Unlock Array row (not one the key came with)
    plain: bool = False                # no bar at all: a blue (lower rarity) key, which can't be evolved

    @property
    def base(self) -> Optional[int]:
        """The value before Evolution, from the white part of the bar (Universal keys), in tenths."""
        if self.plain:
            return self.value
        if self.white_px is None:
            return None
        return int(round(self.white_px * 50.0 / L.KY_BAR_W / 5.0)) * 5


@dataclass
class KeyPanel:
    name: str = ""
    kind: Optional[str] = None
    rows: List[KeyStat] = field(default_factory=list)
    doll: Optional[str] = None         # whose key it is (skill: "belongs to X"; affinity: "X's Affinity")
    skill_text: Optional[str] = None   # skill keys: what the skill does
    topologized: Optional[int] = None  # skill keys: copies made, 0-3
    equipped_by: Optional[str] = None
    locked: Optional[bool] = None      # attribute keys only (the others have no lock)
    notes: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)

    @property
    def stats(self) -> List[Tuple[str, int]]:
        return [(r.stat, r.value) for r in self.rows if r.stat != UNKNOWN and r.value is not None]

    @property
    def unknown_rows(self) -> int:
        return sum(1 for r in self.rows if r.stat == UNKNOWN)

    def key(self) -> tuple:
        return (self.name, self.kind, tuple((r.stat, r.value, r.color) for r in self.rows), self.doll,
                self.topologized, self.equipped_by, self.locked)

    def describe(self) -> str:
        out = []
        for r in self.rows:
            if r.stat == UNKNOWN:
                out.append("Unknown")
            else:
                txt = "%s %.1f%%" % (S.short(r.stat), r.value / 10.0)
                if r.color == "orange" and r.base is not None and r.base != r.value and self.kind != AFFINITY:
                    txt += " (from %.1f%%)" % (r.base / 10.0)
                if r.extra:
                    txt += " [unlocked]"
                out.append(txt)
        return ", ".join(out)

    def summary(self) -> str:
        bits = ["%s (%s): %s" % (self.name, SHORT.get(self.kind, self.kind or "?"), self.describe() or "no stats")]
        if self.doll:
            bits.append("%s's" % self.doll)
        if self.topologized is not None:
            bits.append("topologized %d/3" % self.topologized)
        bits.append("equipped by %s" % (self.equipped_by or "nobody"))
        if self.locked is False:
            bits.append("not locked")
        return "; ".join(bits)


def record(p: KeyPanel) -> dict:
    """What the database keeps of a key (the fields of a `keys` row)."""
    return dict(name=p.name, kind=p.kind,
                stats=[[r.stat, r.value, r.color, r.base if p.kind != AFFINITY else None, 1 if r.extra else 0]
                       for r in p.rows],
                doll=p.doll, skill_text=p.skill_text, topologized=p.topologized, equipped_by=p.equipped_by,
                locked=None if p.locked is None else int(p.locked), notes="; ".join(p.notes) or None)


def _bar(img: np.ndarray, row: int) -> Tuple[Optional[int], Optional[int]]:
    """(white_px, end_px) of the bar under row `row`: the white run from the left end, and the length up to
    the last white or orange pixel."""
    y = L.KY_STAT_ROW_Y[row] + L.KY_BAR_DY
    x0, x1 = L.KY_BAR_X0 - 2, L.KY_BAR_X0 + L.KY_BAR_W + 6
    strip = np.median(img[y - 1:y + 2, x0:x1].astype(np.int32), axis=0)[2:]     # [0] is the bar's first px
    b, g, r = strip[:, 0], strip[:, 1], strip[:, 2]
    white = (np.minimum(np.minimum(b, g), r) > 165) & (np.maximum(np.maximum(b, g), r) - np.minimum(np.minimum(b, g), r) < 45)
    orange = (r > 150) & (r - b > 80)
    lit = white | orange
    if not lit.any():
        return None, None
    w = 1 if (not white[0] and white[1]) else 0           # the first px is often a half-lit edge
    while w < len(white) and white[w]:
        w += 1
    end = int(np.nonzero(lit)[0][-1]) + 1
    return (w if w > 0 else None), end


def _value(img: np.ndarray, ocr: Ocr, y: int) -> Tuple[Optional[int], Optional[str], str]:
    rect = (L.ST_VALUE_X[0] - 8, y - 16, L.ST_VALUE_X[1] + 6, y + 15)
    box = ink_bbox_right(img, rect, min_value=95, pad=6)
    text = ""
    v = None
    if box is not None:
        text, _ = ocr.line(img, box, allow="0123456789.%", scale=2)
        v = parse_stat_value(text, True)
    if v is None:
        text2, _ = ocr.line(img, rect, allow="0123456789.%", scale=3)
        v2 = parse_stat_value(text2, True)
        if v2 is not None:
            text, v = text2, v2
            if box is None:
                box = rect
    if box is None:
        return None, None, ""
    return v, value_color(img, box), text


def _text_lines(img: np.ndarray, ocr: Ocr) -> List[str]:
    """The panel's text under the stats, one string per line."""
    boxes = [b for b in ocr.boxes(img, L.KY_TEXT) if re.search(r"[A-Za-z0-9]", b.text)]
    lines: List[List] = []
    for b in sorted(boxes, key=lambda b: b.cy):
        if lines and abs(lines[-1][0].cy - b.cy) < 12:
            lines[-1].append(b)
        else:
            lines.append([b])
    return [" ".join(x.text for x in sorted(ln, key=lambda b: b.x0)) for ln in lines]


def _clean_doll(name: str) -> Optional[str]:
    name = re.sub(r"[^A-Za-z0-9 .:\-']+", "", name).strip(" .'-")
    return name or None


def read_key_panel(img: np.ndarray, ocr: Ocr) -> KeyPanel:
    p = KeyPanel()
    boxes = [b for b in ocr.boxes(img, L.KY_NAME) if re.search(r"[A-Za-z]", b.text)]
    p.name = re.sub(r"\s+", " ", " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 12), b.x0)))).strip()
    # OCR often drops the dash after "Common Key" ("Common Key Looking To Future Strength"), so the name is
    # rebuilt as "<Word> Key - <rest>". Not every Universal key is a "Common Key - ...": Springfield's attribute
    # key is "Fixed Key - Operation Troupe Poacher". The kind line under the name says what a key is, so the
    # name only has to read as "<Word> Key - <name>".
    m = re.match(r"^\W*([A-Za-z]+)\s*Ke[yv]\s*[-~=:\u2013\u2014_.]*\s*(\S.*)$", p.name, re.IGNORECASE)
    if m:
        p.name = "%s Key - %s" % (m.group(1).capitalize(), m.group(2).strip())
    kind_text = ocr.line(img, L.KY_KIND)[0]
    p.kind = match_kind(kind_text)
    if p.kind is None:
        p.problems.append("the line under the name (%r) isn't a key kind" % kind_text)
        return p
    if not re.match(r"^[A-Z][a-z]+ Key - \S", p.name):
        p.problems.append("key name %r doesn't look like '<Common/Fixed/Affinity> Key - ...'" % p.name)
    native = NATIVE_ROWS[p.kind]
    for i, y in enumerate(L.KY_STAT_ROW_Y):
        label, _ = ocr.line(img, (L.ST_LABEL_X[0], y - 15, L.ST_LABEL_X[1], y + 13))
        white, end = _bar(img, i)
        if contains_unknown(label):
            if i < native:
                p.problems.append("row %d reads Unknown, but a %s key has %d stats of its own" % (
                    i + 1, SHORT[p.kind], native))
            p.rows.append(KeyStat(UNKNOWN, extra=True))
            continue
        stat = S.canonical_stat(label)
        if stat is None and i == 2 and p.kind == ATTRIBUTE and re.search(r"Universal|equip", label, re.I):
            # a blue (lower rarity) attribute key has no Unknown row: its description starts there
            # (seen on "Common Key - Mobius" while the panel was still fading in, so it is only noted)
            p.notes.append("no third row (a lower rarity key)")
            break
        if stat not in KEY_STATS:
            p.problems.append("row %d: %r is not a key stat" % (i + 1, label))
            continue
        v, color, raw = _value(img, ocr, y)
        # Universal keys move in 0.5% steps; Affinity keys don't (Silent Guardianship shows 3.3% three times)
        if v is None or v <= 0 or v > (60 if p.kind == AFFINITY else 50) or (v % 5 and p.kind != AFFINITY):
            p.problems.append("couldn't read the value of %s (OCR %r)" % (stat, raw))
            continue
        if color is None:
            p.problems.append("%s: can't tell the color of its value" % stat)
        ks = KeyStat(stat, v, color, white, end, extra=i >= native)
        if p.kind == ATTRIBUTE and i < native and end is None and white is None:
            # a blue (lower rarity) attribute key shows its stats with no bars and no Unknown row
            # (e.g. "Common Key - Enduring Stability", ATK% 2.0% + HP% 2.0%)
            ks.plain = True
            if color == "orange":
                p.problems.append("%s: an evolved (orange) value but no bar" % stat)
        elif p.kind != AFFINITY:
            want = v * L.KY_BAR_W / 50.0
            if end is None or abs(end - want) > BAR_TOL:
                p.problems.append("%s: the bar (%s px) doesn't fit %.1f%% (%d px)" % (stat, end, v / 10.0, want))
            elif white is not None and end > white + BAR_TOL:
                # Game patch displays evolved native key values in white text while keeping the white+orange bar
                ks.color = "orange"
            elif color == "white" and (white is None or abs(white - want) > BAR_TOL):
                p.problems.append("%s: a white value but the bar isn't all white" % stat)
        p.rows.append(ks)
    plain = [r for r in p.rows if r.plain]
    if plain:
        if len(plain) != NATIVE_ROWS[ATTRIBUTE] or len(p.rows) != len(plain):
            p.problems.append("only some rows have a bar (%d of %d without)" % (len(plain), len(p.rows)))
        elif "no third row (a lower rarity key)" not in p.notes:
            p.problems.append("a key without bars should have no third row")
    names = [r.stat for r in p.rows if r.stat != UNKNOWN]
    if len(set(names)) != len(names):
        p.problems.append("a stat appears twice: %s" % names)
    if len(p.rows) != 3 and not (len(p.rows) == 2 and p.kind == ATTRIBUTE):
        p.problems.append("read %d rows, expected 3" % len(p.rows))
    lines = _text_lines(img, ocr)
    text = " ".join(lines)
    if p.kind == SKILL:
        m = re.search(r"Neural\s*Helix\s*[-~=:\u2013\u2014]+\s*(.+)$", text)
        m2 = re.search(r"belongs\s*to\s*([A-Za-z0-9 .:\-']+?)\s*(?:Obtain|$)", text)
        doll = _clean_doll(m.group(1).split("Common Key")[0]) if m else None
        if doll is None and m2:
            doll = _clean_doll(m2.group(1))
        p.doll = doll
        if not doll:
            p.notes.append("couldn't read whose skill key it is")
        cut = re.split(r"A\s*Universal\s*Key", text)[0].strip()
        p.skill_text = cut or None
        t = re.search(r"Topologi[sz]ed\s*([0-3])\s*/\s*3", text)
        if t:
            p.topologized = int(t.group(1))
        else:
            p.notes.append("couldn't read the Topologized count")
    elif p.kind == AFFINITY:
        after = re.split(r"Obtain\s*Methods?", text)[-1]
        m = re.search(r"([A-Za-z0-9 .:\-]+?)'?\s*s\s*Affinity\b", after)
        m2 = re.search(r"equipped\s*by\s*([A-Za-z0-9 .\-']+?)\s*(?:[.,:;]|Obtain|$)", text)
        # "Provides additional bonuses when equipped by Voymastina." first; the Obtain Methods button reads
        # "Increase Voymastina's Affinity" (the reader can return the wrong doll name here, e.g. "Increase Cheyanne's")
        doll = _clean_doll(m2.group(1)) if m2 else None
        if doll is None and m:
            doll = _clean_doll(re.sub(r"^.*\bIncrease\s*", "", m.group(1), flags=re.I))
        p.doll = doll
        if not doll:
            p.notes.append("couldn't read whose Affinity Key it is")
    if p.kind == ATTRIBUTE:
        p.locked = lock_state(img)
        if p.locked is None:
            p.notes.append("can't tell whether the key is locked")
    # the "<Doll>Already Equipped" bar sits under the text, so it is lower on panels with more text (Affinity
    # keys: y 996; attribute keys: 952). The Topologize / Proceed to Evolution buttons can be
    # in that area too, so a band only counts when it reads "Already Equipped".
    fixed_lit = brightness(img, L.ST_EQUIPPED_BAR) > 55
    bands = sorted(((brightness(img, (L.ST_EQUIPPED_BAR[0], y, L.ST_EQUIPPED_BAR[2], y + 32)), y)
                    for y in range(930, 1047, 2)), reverse=True)
    tries: List[int] = [L.ST_EQUIPPED_BAR[1]] if fixed_lit else []
    for b, y in bands:
        if b <= 55 or len(tries) >= 3:
            break
        if all(abs(y - t) > 24 for t in tries):
            tries.append(y)
    eq = ""
    for y in tries:
        eq, _ = ocr.line(img, (L.ST_EQUIPPED[0], y - 2, L.ST_EQUIPPED[2], y + 33))
        em = re.search(r"(.+?)\s*Already\s*Equipped", eq, re.IGNORECASE)
        if em:
            p.equipped_by = _clean_doll(re.sub(r"^[^0-9A-Za-z]+", "", em.group(1)))
            if p.equipped_by:
                break
    if fixed_lit and not p.equipped_by and re.search(r"Already|Equipped", eq, re.IGNORECASE):
        p.problems.append("couldn't read who has it equipped (OCR %r)" % eq)
    return p


def contains_unknown(label: str) -> bool:
    words = re.findall(r"[A-Za-z]+", label)
    return any(similar(w, UNKNOWN) >= 0.8 for w in words)


# ---- section headers --------------------------------------------------------------------------------

def header_rects(row_top: int):
    """(title rect, Own rect) of the header above a section whose first row's top is at `row_top`."""
    t, o = L.KY_HDR_TITLE, L.KY_HDR_OWN
    return ((t[0], row_top + t[1], t[2], row_top + t[3]), (o[0], row_top + o[1], o[2], row_top + o[3]))


def read_header(img: np.ndarray, ocr: Ocr, row_top: int) -> Tuple[Optional[str], Optional[int], str]:
    """(kind, own count, raw text) of the section header above a first row at `row_top` (client y)."""
    tr, orr = header_rects(row_top)
    title, _ = ocr.line(img, tr)
    own, _ = ocr.line(img, orr)
    kind = match_kind(re.sub(r"^[^A-Za-z]+", "", title))
    m = re.search(r"Own\s*([0-9OoIl|]{1,4})", own)
    n = None
    if m:
        digits = m.group(1).translate(str.maketrans("OoIl|", "00111"))
        n = int(digits) if digits.isdigit() else None
    return kind, n, "%s | %s" % (title.strip(), own.strip())


def header_blank(img: np.ndarray, ocr: Ocr, row_top: int) -> bool:
    """Nothing where a header would be: the list ended above it.
    A real header is thin text on the dark background, so its mean brightness is low ("Universal Key: Skill"
    measured 43.5, under an earlier cut-off of 45, and was taken for the end of the list). So it counts as
    blank only when no section name and no "Own N" are read AND few pixels are text-bright (the Skill
    title has 7.7% over 150, empty background 0-2.4%). The reader alone isn't enough: it makes up junk like
    "3t" on empty background."""
    kind, n, _ = read_header(img, ocr, row_top)
    if kind is not None or n is not None:
        return False
    tr, _ = header_rects(row_top)
    c = crop(img, tr)
    gray = c.max(axis=2) if c.ndim == 3 else c
    return float((gray > 150).mean()) < 0.04


def read_sort(img: np.ndarray, ocr: Ocr) -> str:
    return ocr.line(img, L.KY_SORT_TEXT)[0].strip()