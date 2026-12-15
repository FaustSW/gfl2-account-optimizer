"""Turn a screenshot of a known screen into numbers. Every reader returns a `problems` list:
anything it could not read for certain goes there, and the runner stops (or re-reads) on it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import layout as L
from . import stats as S
from .engine import Entry
from .ocr import DIGITS, Box, Ocr
from .textparse import (contains_phrase, parse_header, parse_int, parse_line_name, parse_percent,
                        parse_ratio, parse_stat_value)
from .vision import checkbox_state, dark_bbox, ink_bbox, ink_bbox_right, text_color

VALUE_CHARS = "+0123456789.%"


# ---- calibration screen ----------------------------------------------------------------------

@dataclass
class CalibPanel:
    name: str = ""
    slot: str = ""
    stats: List[Tuple[str, int]] = field(default_factory=list)   # (stat, shown units) in panel order
    crystals: Optional[int] = None               # Focusing Crystal Clusters in stock
    crystals_picked: int = 0                     # crystals picked by hand (the tile reads "25/184137")
    material: Optional[Tuple[int, int]] = None
    problems: List[str] = field(default_factory=list)

    @property
    def stat_names(self) -> Tuple[str, ...]:
        return tuple(s for s, _ in self.stats)

    @property
    def values(self) -> Dict[str, int]:
        return {s: v for s, v in self.stats}

    def summary(self) -> str:
        vals = ", ".join("%s %s" % (s, S.format_value(s, v)) for s, v in self.stats)
        out = "%s (%s): %s; crystals %s" % (self.name, self.slot, vals,
                                           "{:,}".format(self.crystals) if self.crystals is not None else "?")
        if self.crystals_picked:
            out += " (%d picked by hand)" % self.crystals_picked
        return out


def _read_value(img: np.ndarray, ocr: Ocr, stat: str, rect) -> Tuple[Optional[int], str]:
    box = ink_bbox_right(img, rect, min_value=110, pad=5)
    if box is None:
        return None, ""
    text, _ = ocr.line(img, box, allow=VALUE_CHARS, scale=2)
    v = parse_stat_value(text, S.is_percent(stat))
    if v is None or v not in S.possible_shown(stat):
        return None, text
    return v, text


def read_stat_rows(img: np.ndarray, ocr: Ocr, area, label_x, value_x, max_rows: int = 4) -> Tuple[List[Tuple[str, int]], List[str]]:
    """Find stat labels in a panel column and read the value on each label's row."""
    probs: List[str] = []
    rows: List[Tuple[str, int]] = []
    boxes = ocr.boxes(img, (label_x[0], area[1], label_x[1], area[3]))
    for b in boxes:
        if b.x0 > label_x[0] + 60:      # labels start at the left edge; skip text further right
            continue
        if contains_phrase(b.text, "random attribute", 0.75) or contains_phrase(b.text, "items", 0.9):
            break
        stat = S.canonical_stat(b.text)
        if stat is None:
            if rows:
                break                   # first non-stat line after the stats ends the block
            continue
        yc = int(round(b.cy))
        # text is about 18 px tall; the stat's bar sits 17-21 px below its center, so keep it out
        v, raw = _read_value(img, ocr, stat, (value_x[0], yc - 15, value_x[1], yc + 13))
        if v is None:
            probs.append("couldn't read the value of %s (OCR %r)" % (stat, raw))
            continue
        rows.append((stat, v))
        if len(rows) >= max_rows:
            break
    names = [s for s, _ in rows]
    if len(set(names)) != len(names):
        probs.append("a stat appears twice: %s" % names)
    if len(rows) not in (3, 4):
        probs.append("read %d stats, expected 3 or 4" % len(rows))
    return rows, probs


def read_calibration(img: np.ndarray, ocr: Ocr) -> CalibPanel:
    p = CalibPanel()
    p.name = ocr.line(img, L.CAL_NAME)[0].strip()
    p.slot = ocr.line(img, L.CAL_SLOT)[0].strip()
    if not re.match(r"^\[[A-Za-z]{2,5}\]", p.name):
        p.problems.append("piece name %r doesn't look like '[AR] ...'" % p.name)
    p.stats, probs = read_stat_rows(img, ocr, L.CAL_STATS_AREA, L.CAL_STAT_LABEL_X, L.CAL_STAT_VALUE_X)
    p.problems += probs
    cbox = ink_bbox(img, L.CAL_CRYSTAL_COUNT, min_value=170, pad=3)
    ctext = ""
    if cbox is not None:
        ctext = ocr.line(img, cbox, allow="0123456789/", scale=2)[0]
        p.crystals, p.crystals_picked = parse_crystals(ctext)
    if p.crystals is None:
        p.problems.append("couldn't read the crystal count (OCR %r)" % ctext)
    mbox = ink_bbox(img, L.CAL_MATERIAL_COUNT, min_value=110, pad=3)
    if mbox is not None:
        p.material = parse_ratio(ocr.line(img, mbox, allow="0123456789/", scale=2)[0])
    return p


def parse_crystals(text: str) -> Tuple[Optional[int], int]:
    """Crystal tile -> (stock, picked by hand): '184137' -> (184137, 0); '25/184112' -> (184112, 25)."""
    t = text.strip().replace(" ", "").replace(",", "")
    if "/" in t:
        r = parse_ratio(t)
        return (r[1], r[0]) if r is not None else (None, 0)
    return parse_int(t), 0


# ---- Batch Calibration popup -------------------------------------------------------------------

@dataclass
class BatchPopup:
    count: Optional[int] = None
    gold: Optional[int] = None
    cost: Optional[int] = None
    box_chips: str = "unknown"
    box_crystals: str = "unknown"
    box_early_stop: str = "unknown"
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        return ("count %s, gold %s, cost %s, orange chips %s, crystals first %s, early stop %s" % (
            self.count, "{:,}".format(self.gold) if self.gold is not None else "?",
            "{:,}".format(self.cost) if self.cost is not None else "?",
            self.box_chips, self.box_crystals, self.box_early_stop))


def read_batch_count(img: np.ndarray, ocr: Ocr) -> Tuple[Optional[int], str]:
    """The number in the white box. Only the tight box around the dark digits is read: on the whole
    white box the reader sometimes made up a leading digit (a 9 came back as '79')."""
    box = dark_bbox(img, L.BP_COUNT, max_value=110, pad=6)
    if box is None:
        return None, ""
    text, _ = ocr.line(img, box, allow=DIGITS, scale=3)
    return parse_int(text), text


def read_batch_popup(img: np.ndarray, ocr: Ocr, roll_gold: int = 20000) -> BatchPopup:
    bp = BatchPopup()
    bp.count, text = read_batch_count(img, ocr)
    if bp.count is None or not (1 <= bp.count <= 10):
        bp.problems.append("couldn't read the batch count (OCR %r)" % text)
        bp.count = None
    etext, _ = ocr.line(img, L.BP_EXPENDS, allow="0123456789/", scale=2)
    r = parse_ratio(etext)
    if r is None:
        bp.problems.append("couldn't read the Expends line (OCR %r)" % etext)
    else:
        bp.gold, bp.cost = r
    bp.box_chips = checkbox_state(img, *L.BP_BOX_CHIPS)
    bp.box_crystals = checkbox_state(img, *L.BP_BOX_CRYSTALS)
    bp.box_early_stop = checkbox_state(img, *L.BP_BOX_EARLY_STOP)
    for name, st in (("orange chip", bp.box_chips), ("crystal", bp.box_crystals), ("early stop", bp.box_early_stop)):
        if st == "unknown":
            bp.problems.append("can't tell whether the %s box is checked" % name)
    for rect, phrase in ((L.BP_LABEL_CHIPS, "Precision Boost Chips"), (L.BP_LABEL_CRYSTALS, "Focusing Crystal"),
                         (L.BP_LABEL_EARLY_STOP, "Ends ahead of time")):
        t, _ = ocr.line(img, rect)
        if not contains_phrase(t, phrase, 0.75):
            bp.problems.append("box label %r not found where expected (OCR %r)" % (phrase, t))
    # the count must fit the cost: exactly roll_gold per roll with orange chips off, and a whole
    # number of rolls with them on
    if bp.count is not None and bp.cost is not None:
        if bp.box_chips == "off" and bp.cost != bp.count * roll_gold:
            bp.problems.append("count %d doesn't fit the cost %s (%s gold per roll)" % (
                bp.count, "{:,}".format(bp.cost), "{:,}".format(roll_gold)))
        elif bp.box_chips == "on" and bp.cost % bp.count != 0:
            bp.problems.append("count %d doesn't divide the cost %s" % (bp.count, "{:,}".format(bp.cost)))
    return bp


# ---- Batch Calibration Successful list ---------------------------------------------------------

@dataclass
class SeenEntry:
    rank: Optional[int]
    total: int
    header_cy: int
    cells: Dict[str, Tuple[int, int]]            # stat -> (kept, new)
    total_color: Optional[str]
    new_colors: Dict[str, Optional[str]]
    complete_rows: int                           # rows fully inside the visible list (0-2)
    raw: List[str] = field(default_factory=list)

    @property
    def check_xy(self) -> Tuple[int, int]:
        return (L.RES_CHECK_X, self.header_cy + L.RES_CHECK_DY)


@dataclass
class ResultsView:
    entries: List[SeenEntry]
    problems: List[str]
    boxes: List[Box]


_PCT_RE = re.compile(r"([0-9OoIl|]{1,3})\s*%")
_KEPT_RE = re.compile(r"addit[A-Za-z]*\s*([0-9OoIl|]{1,3})\s*%", re.IGNORECASE)
# with orange chips the game words a line '[Stat] receives an additional N% increase (boost active)'
# the words after the last number carry no value
_CHIP_TAIL_RE = re.compile(r"\s*[il1|]?ncrease\b.*$|\s*\(?\s*boost\s*act\w*\s*\)?\s*$", re.IGNORECASE)


def _parse_cell(texts: List[Box]) -> Tuple[Optional[str], Optional[int], Optional[int], Optional[Box], bool]:
    """One stat line (one row, one column).

    '[Stat] increases by an additional K% > N%': K is the kept boost, N the new roll (colored).
    '[Stat] increases by an additional N%': the piece was never calibrated, so nothing is kept and
    the game shows only the new roll, in plain white.

    EasyOCR may return a line as one box or split it (text part, kept %, new %). Returns
    (stat, kept, new, box holding the colored new value or None, never-calibrated line)."""
    joined = " ".join(b.text for b in texts)
    stat = parse_line_name(joined)
    m = _KEPT_RE.search(joined)
    if stat is None or m is None:
        return stat, None, None, None, False
    first = parse_percent(m.group(1) + "%")
    rest = _CHIP_TAIL_RE.sub("", joined[m.end():])
    if not rest.strip():
        return stat, 0, first, None, True
    after = _PCT_RE.findall(rest)
    new = parse_percent(after[-1] + "%") if len(after) == 1 else None
    new_box = None
    texts = [b for b in texts if not re.fullmatch(r"\s*[il1|]?ncrease.*|\s*\(?\s*boost.*", b.text, re.IGNORECASE)] or texts
    last = texts[-1]
    if new is not None and re.fullmatch(r"\s*[0-9OoIl|]{1,3}\s*%\s*", last.text):
        new_box = last
    return stat, first, new, new_box, False


def join_lines(boxes: Sequence[Box], max_gap: int = 40, max_dy: int = 9) -> List[Box]:
    """Join OCR boxes that sit on one text line next to each other ('10(Total Stat' + '150%)')."""
    lines: List[List[Box]] = []
    for b in sorted(boxes, key=lambda b: (b.cy, b.x0)):
        for ln in lines:
            last = ln[-1]
            if abs(b.cy - last.cy) <= max_dy and 0 <= b.x0 - last.x1 <= max_gap:
                ln.append(b)
                break
        else:
            lines.append([b])
    out = []
    for ln in lines:
        ln.sort(key=lambda b: b.x0)
        out.append(Box(" ".join(b.text for b in ln), min(b.conf for b in ln), min(b.x0 for b in ln),
                       min(b.y0 for b in ln), max(b.x1 for b in ln), max(b.y1 for b in ln)))
    return out


def read_results_view(img: np.ndarray, ocr: Ocr, rect=None) -> ResultsView:
    """Read the visible part of the result list (or only `rect` inside it)."""
    probs: List[str] = []
    rect = rect or L.RES_LIST
    boxes = ocr.boxes(img, rect)
    headers = []
    for b in join_lines(boxes):
        h = parse_header(b.text)
        if h is not None and b.x0 < 300:
            headers.append((b, h))
    headers.sort(key=lambda t: t[0].cy)
    entries: List[SeenEntry] = []
    line_kinds = {True: 0, False: 0}             # never-calibrated lines / lines with a kept value
    for hb, (rank, total) in headers:
        hy = int(round(hb.cy))
        cells: Dict[str, Tuple[int, int]] = {}
        colors: Dict[str, Optional[str]] = {}
        raw = [hb.text]
        complete = 0
        for dy in (L.RES_ROW1_DY, L.RES_ROW2_DY):
            ry = hy + dy
            if ry + 20 > L.RES_LIST_BOTTOM or ry - 20 < L.RES_LIST_TOP:
                continue
            complete += 1
            row_boxes = [b for b in boxes if abs(b.cy - ry) <= 14 and b.x0 >= 195]
            for left in (True, False):
                col = [b for b in row_boxes if (b.x0 < L.RES_SPLIT_X) == left]
                if not col:
                    continue
                col.sort(key=lambda b: b.x0)
                stat, kept, new, nbox, fresh = _parse_cell(col)
                raw.append(" ".join(b.text for b in col))
                if stat is None or kept is None or new is None:
                    probs.append("entry at y=%d: couldn't parse %r" % (hy, " ".join(b.text for b in col)))
                    continue
                line_kinds[fresh] += 1
                if stat in cells:
                    probs.append("entry at y=%d lists %s twice" % (hy, stat))
                cells[stat] = (kept, new)
                colors[stat] = text_color(img, (nbox.x0, nbox.y0, nbox.x1, nbox.y1)) if nbox is not None else None
        # color of "+X%" in the header: the right part of the header box
        w = hb.x1 - hb.x0
        tcol = text_color(img, (hb.x0 + int(0.62 * w), hb.y0, hb.x1 - int(0.05 * w), hb.y1))
        entries.append(SeenEntry(rank, total, hy, cells, tcol, colors, complete, raw))
    # a never-calibrated piece has no kept value on any line; a mix means a line was misread
    if line_kinds[True] and line_kinds[False]:
        probs.append("%d line%s show%s no kept value but %d do; a never-calibrated piece has none on any line" % (
            line_kinds[True], "" if line_kinds[True] == 1 else "s", "s" if line_kinds[True] == 1 else "",
            line_kinds[False]))
    # fill unreadable ranks from readable neighbors (entries are 170 px apart)
    known = [(e.header_cy, e.rank) for e in entries if e.rank is not None]
    for e in entries:
        if e.rank is None and known:
            cy, rk = known[0]
            steps = (e.header_cy - cy) / float(L.RES_ENTRY_PITCH)
            if abs(steps - round(steps)) < 0.15:
                e.rank = rk + int(round(steps))
    for e in entries:
        if e.rank is None:
            probs.append("couldn't read the rank of the entry at y=%d" % e.header_cy)
    # ranks must step by one per entry pitch; a misread rank ('10' read as '1') shows up here
    ranked = [e for e in entries if e.rank is not None]
    for a, b in zip(ranked, ranked[1:]):
        steps = (b.header_cy - a.header_cy) / float(L.RES_ENTRY_PITCH)
        if abs(steps - round(steps)) > 0.08 or b.rank - a.rank != int(round(steps)):
            probs.append("entries #%d (y=%d) and #%d (y=%d) don't fit the list spacing" % (
                a.rank, a.header_cy, b.rank, b.header_cy))
    return ResultsView(entries, probs, boxes)


def read_entry_at(img: np.ndarray, ocr: Ocr, header_cy: int) -> Optional[SeenEntry]:
    """Re-read only the entry whose header is at `header_cy` (used right before a check or Confirm)."""
    top = max(L.RES_LIST_TOP, header_cy - 30)
    bottom = min(L.RES_LIST_BOTTOM, header_cy + L.RES_ROW2_DY + 30)
    v = read_results_view(img, ocr, (L.RES_LIST[0], top, L.RES_LIST[2], bottom))
    hits = [e for e in v.entries if abs(e.header_cy - header_cy) <= 6]
    return hits[0] if len(hits) == 1 else None


def result_scrollbar(img: np.ndarray) -> Optional[Tuple[int, int]]:
    """(top, bottom) of the result list's scrollbar thumb, or None when there is none (short list)."""
    x0, x1 = L.RES_SCROLLBAR_X
    col = img[300:965, x0:x1].max(axis=2).max(axis=1)
    bright = col > 100
    best, start = None, None
    for i, b in enumerate(list(bright) + [False]):
        if b and start is None:
            start = i
        elif not b and start is not None:
            if best is None or i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    if best is None or best[1] - best[0] < 20:
        return None
    return best[0] + 300, best[1] - 1 + 300


def estimate_entries(thumb: Tuple[int, int]) -> float:
    """Entries in the list, from the thumb length (fitted on recordings: 10 entries -> 232 px, 6 -> 389 px)."""
    length = thumb[1] - thumb[0] + 1
    track = L.RES_SCROLL_TRACK[1] - L.RES_SCROLL_TRACK[0] + 1
    return (track * 622.0 / length + 20.0) / L.RES_ENTRY_PITCH


class ResultsMerger:
    """Collects entries over several scroll positions.

    Strict (the app's own runs, mouse parked out of the way): the same entry must read the same every
    time, or it is a problem. Voting (watch mode, where the player's cursor can cover a number): every
    reading is kept and the most believable one wins: kept values that agree with the other
    entries first, then a total that equals the sum of the rolls, then the reading seen most often.
    """

    def __init__(self, n_stats: Optional[int] = None, vote: bool = False):
        self.n_stats = n_stats
        self.vote = vote
        self.by_rank: Dict[int, SeenEntry] = {}
        self.problems: List[str] = []
        self.notes: List[str] = []
        self._reads: Dict[int, Dict[tuple, list]] = {}     # rank -> reading key -> [count, entry, last seen]
        self._n = 0

    @staticmethod
    def _key(e: SeenEntry) -> tuple:
        return (e.total, tuple(sorted(e.cells.items())))

    def add(self, view: ResultsView) -> int:
        new = 0
        self._n += 1
        for e in view.entries:
            if e.rank is None or e.complete_rows < 2:
                continue
            if self.n_stats is not None and len(e.cells) != self.n_stats:
                continue
            reads = self._reads.setdefault(e.rank, {})
            k = self._key(e)
            if k in reads:
                reads[k][0] += 1
                reads[k][2] = self._n
            else:
                reads[k] = [1, e, self._n]
            old = self.by_rank.get(e.rank)
            if old is None:
                self.by_rank[e.rank] = e
                new += 1
            elif old.total != e.total or old.cells != e.cells:
                msg = "entry #%d read differently at two scroll positions: %s vs %s" % (
                    e.rank, (old.total, old.cells), (e.total, e.cells))
                (self.notes if self.vote else self.problems).append(msg)
        return new

    def _pick(self) -> Dict[int, SeenEntry]:
        if not self.vote:
            return dict(self.by_rank)
        # the kept values shared by most readings across all ranks (they are the same for every entry)
        kept_votes: Dict[tuple, int] = {}
        for reads in self._reads.values():
            for cnt, e, _ in reads.values():
                kk = tuple(sorted((st, kv) for st, (kv, nv) in e.cells.items()))
                kept_votes[kk] = kept_votes.get(kk, 0) + cnt
        common = max(kept_votes.items(), key=lambda t: t[1])[0] if kept_votes else None
        out = {}
        for rank, reads in self._reads.items():
            def score(item):
                cnt, e, last = item
                kk = tuple(sorted((st, kv) for st, (kv, nv) in e.cells.items()))
                return (kk == common, sum(nv for kv, nv in e.cells.values()) == e.total, cnt, last)
            out[rank] = max(reads.values(), key=score)[1]
        return out

    def entries(self) -> List[Entry]:
        out = []
        picked = self._pick()
        for rank in sorted(picked):
            e = picked[rank]
            out.append(Entry(rank, e.total, {s: k for s, (k, n) in e.cells.items()},
                             {s: n for s, (k, n) in e.cells.items()}, e.total_color, dict(e.new_colors)))
        return out

    @property
    def ranks(self) -> List[int]:
        return sorted(self._reads) if self.vote else sorted(self.by_rank)


# ---- Storeroom right panel ---------------------------------------------------------------------

@dataclass
class StorePanel:
    name: str = ""
    slot: str = ""
    stats: List[Tuple[str, int]] = field(default_factory=list)
    equipped_by: Optional[str] = None
    problems: List[str] = field(default_factory=list)

    def summary(self) -> str:
        vals = ", ".join("%s %s" % (s, S.format_value(s, v)) for s, v in self.stats)
        return "%s (%s): %s; equipped by %s" % (self.name, self.slot, vals, self.equipped_by or "nobody")


def read_storeroom_panel(img: np.ndarray, ocr: Ocr) -> StorePanel:
    p = StorePanel()
    name_boxes = ocr.boxes(img, L.ST_NAME)
    p.name = " ".join(b.text for b in sorted(name_boxes, key=lambda b: (round(b.cy / 12), b.x0))).strip()
    p.slot = ocr.line(img, L.ST_SLOT)[0].strip()
    if not re.match(r"^\[[A-Za-z]{2,5}\]", p.name):
        p.problems.append("piece name %r doesn't look like '[AR] ...'" % p.name)
    p.stats, probs = read_stat_rows(img, ocr, L.ST_STATS_AREA, (1375, 1650), (1660, 1842))
    p.problems += probs
    eq, _ = ocr.line(img, L.ST_EQUIPPED)
    m = re.search(r"(.+?)\s*Already\s*Equipped", eq, re.IGNORECASE)
    if m:
        p.equipped_by = re.sub(r"^[^0-9A-Za-z]+", "", m.group(1)).strip() or None
    return p
