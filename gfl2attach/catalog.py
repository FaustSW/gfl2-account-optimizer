"""Read-only Storeroom catalog scanner (tabs 1, 3, 7, 8, 9, 11, 12 - full or single-tab partial scans).

Scans any selected Storeroom tab(s) to build a complete inventory of:
  - Tab 1:  Resources & Items (multi-section: Resources + Items; scrolling headers, no bottom sort bar)
  - Tab 3:  Weapons (tracks 5★ Gold weapons only by default; stops once it reaches 4★/lower weapons)
  - Tab 7:  Base Components
  - Tab 8:  Apex Component
  - Tab 9:  Item Box (reads full multi-line name, Stock count, and full contents description)
  - Tab 11: Curios
  - Tab 12: Ingredients (Food Materials)

Skipped by default: Tab 2 (Neural Archive), Tab 4 (Weapon Attachments -> scan.py), Tab 5 (Keys ->
keyscan.py), Tab 6 (Growth Data: use the separate GrowthDataScanner tool and import its JSON), Tab 10
(Collection).

Partial / Single-Tab Scans:
  - Pass a single tab (e.g. `tabs=[9]` for Item Boxes only, or `tabs=[3]` for Weapons only) or any
    subset of tabs.
  - When `merge_existing=True` (default), the exported `data/storeroom_catalog.md` and
    `data/storeroom_catalog.json` merge the freshly scanned tab(s) with the newest
    saved data from all previously scanned tabs in SQLite, so scanning one tab never wipes the rest.

Safety:
  - Read-only: only clicks the left sidebar tab icons (`cat_tab`), grid tiles (`cat_cell`),
    and turns the mouse wheel over the grid (`cat_scroll`).
  - `Use`, `Proceed to enhance`, `Details`, `Lock Plan`, `Dismantle`, `Craft`, the lock icon, and
    the sort bar are all blocked in `control.DENY[SC.CATALOG]`.
  - Pausable (F10 / mouse move / Pause button) and stoppable (F12 / screen corner / Stop button).
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import layout as L
from . import screens as SC
from . import storeroom as ST
from .control import Paused, SafetyError
from .vision import brightness, crop

COLS = 9
STEP_PX = 380
MAX_SHIFT = 580
UP_NOTCHES = 12
MAX_UP_EVENTS = 160
PANEL_TIMEOUT = 3.5
SETTLE_TIMEOUT = 5.0
CELL_PACE = (0.02, 0.05)
ROW_SNAP_PX = 14
SECTION_GAP_MIN = 165            # vertical content-y jump between rows on Tab 1 (Resources -> Items)
FODDER_STREAK_STOP = 3           # stop Weapons tab after this many consecutive non-5★ weapons

# Per-tab grid geometry:
# - Tab 1: scrolling section headers (viewport starts at y=106), no bottom sort bar (bottom row center ~y=982)
# - Tabs 9, 11, 12: pinned top header (viewport starts at y=156 so clipped rows never fake a row top), no bottom sort bar
# - Tabs 3, 7, 8: pinned top header (y=156) AND bottom sort bar (y>=990, click_max_y=930)
GRID_SCROLL_HDR_TALL = ST.Grid(view=(172, 106, 1303, 1055), full_top=106, full_bottom=1055, click_max_y=988)
GRID_PINNED_TALL = ST.Grid(view=(172, 156, 1303, 1055), full_top=156, full_bottom=1055, click_max_y=988)
GRID_PINNED_SORT = ST.Grid(view=L.ST_VIEW, full_top=L.ST_FULL_TOP, full_bottom=L.ST_FULL_BOTTOM,
                           click_max_y=L.ST_CLICK_MAX_Y)


def grid_for_tab(tab_num: int) -> ST.Grid:
    if tab_num == 1:
        return GRID_SCROLL_HDR_TALL
    if tab_num in (9, 11, 12):
        return GRID_PINNED_TALL
    return GRID_PINNED_SORT


# 1-based Storeroom left-sidebar tabs
TAB_NAMES: Dict[int, str] = {
    1: "Resources",
    2: "Neural Archive",
    3: "Weapons",
    4: "Weapon Attachments",
    5: "Keys",
    6: "Growth Data",
    7: "Base Components",
    8: "Apex Component",
    9: "Item Box",
    10: "Collection",
    11: "Curios",
    12: "Ingredients",
}

DEFAULT_TABS: Tuple[int, ...] = (1, 3, 7, 8, 9, 11, 12)


@dataclass
class CatItem:
    tab_num: int
    tab_name: str
    section: str
    pos: int
    row: int
    col: int
    name: str
    stock: Optional[int] = None
    rarity: Optional[str] = None
    subtype: Optional[str] = None
    level: Optional[str] = None
    equipped_by: Optional[str] = None
    description: str = ""
    notes: List[str] = field(default_factory=list)

    def to_record(self) -> dict:
        return {
            "tab_num": self.tab_num,
            "tab_name": self.tab_name,
            "section": self.section,
            "pos": self.pos,
            "row": self.row,
            "col": self.col,
            "name": self.name,
            "stock": self.stock,
            "rarity": self.rarity,
            "subtype": self.subtype,
            "level": self.level,
            "equipped_by": self.equipped_by,
            "description": self.description,
            "notes": "; ".join(self.notes) or None,
        }

    @classmethod
    def from_row(cls, r: dict) -> "CatItem":
        notes = [n for n in (r.get("notes") or "").split("; ") if n]
        return cls(
            tab_num=int(r["tab_num"]),
            tab_name=str(r.get("tab_name") or TAB_NAMES.get(int(r["tab_num"]), "")),
            section=str(r.get("section") or ""),
            pos=int(r["pos"]),
            row=int(r["row"]),
            col=int(r["col"]),
            name=str(r.get("name") or ""),
            stock=r.get("stock"),
            rarity=r.get("rarity"),
            subtype=r.get("subtype"),
            level=r.get("level"),
            equipped_by=r.get("equipped_by"),
            description=str(r.get("description") or ""),
            notes=notes,
        )

    def summary(self) -> str:
        bits = [self.name or "(unnamed)"]
        if self.rarity:
            bits.append(self.rarity)
        if self.level:
            bits.append(self.level)
        if self.subtype:
            bits.append(self.subtype)
        if self.stock is not None:
            bits.append("Stock %s" % "{:,}".format(self.stock))
        if self.equipped_by:
            bits.append("on %s" % self.equipped_by)
        if self.description:
            short = self.description if len(self.description) <= 95 else (self.description[:92] + "...")
            bits.append(short)
        return " | ".join(bits)


# ---- visual helpers ------------------------------------------------------------------------------

def _tab_warm_score(img: np.ndarray, tab_num: int) -> float:
    """Orange highlight score (median R - B) on left sidebar tab `tab_num` (1..12)."""
    cy = L.CAT_TAB_Y[tab_num - 1]
    rect = (12, max(120, cy - 26), 118, min(1060, cy + 26))
    px = crop(img, rect).reshape(-1, 3).astype(np.int32)
    if len(px) == 0:
        return 0.0
    return float(np.median(px[:, 2] - px[:, 0]))


def active_tab(img: np.ndarray) -> Optional[int]:
    """Which of the 12 Storeroom left-sidebar tabs is currently highlighted orange, or None."""
    best_t, best_v = None, 0.0
    for t in range(1, 13):
        v = _tab_warm_score(img, t)
        if v > best_v:
            best_t, best_v = t, v
    return best_t if best_v >= 25.0 else None


def tile_rarity(img: np.ndarray, col0: int, top: int) -> Optional[str]:
    """Read a tile's rarity stripe along its bottom edge (`col0` is 0-based: 0..8)."""
    x0 = ST.col_left(col0)
    y0 = max(0, min(L.CLIENT_H - 7, top + L.ST_TILE - 7))
    y1 = min(L.CLIENT_H, top + L.ST_TILE)
    band = crop(img, (x0 + 18, y0, x0 + L.ST_TILE - 18, y1)).astype(np.int32)
    if band.size == 0:
        return None
    # Pick the most saturated horizontal line inside the bottom 7 px so +-2 px vertical jitter never misses the stripe
    row_meds = np.median(band, axis=1)
    spreads = row_meds.max(axis=1) - row_meds.min(axis=1)
    best = row_meds[int(np.argmax(spreads))]
    b, g, r = float(best[0]), float(best[1]), float(best[2])
    if r >= 165 and g >= 95 and r - b >= 80:
        return "5★ Gold"
    if b >= 115 and r >= 95 and (b - g >= 20 or r - g >= 20):
        return "4★ Purple"
    if b >= 130 and b - r >= 35 and g >= 80:
        return "3★ Blue"
    if g >= 120 and g - r >= 25 and g - b >= 15:
        return "2★ Green"
    return None


def _clean_text(s: str) -> str:
    s = re.sub(r"\s+", " ", (s or "")).strip()
    return s.strip("|~`")


def _group_lines(boxes, tol: int = 14) -> List[str]:
    """Group EasyOCR boxes into clean left-to-right text lines."""
    lines: List[List] = []
    for b in sorted(boxes, key=lambda b: (b.cy, b.x0)):
        if not b.text.strip():
            continue
        if lines and abs(lines[-1][0].cy - b.cy) <= tol:
            lines[-1].append(b)
        else:
            lines.append([b])
    out: List[str] = []
    for grp in lines:
        grp.sort(key=lambda b: b.x0)
        ln = _clean_text(" ".join(b.text.strip() for b in grp))
        if ln:
            out.append(ln)
    return out


def _read_name_accurate(img: np.ndarray, ocr, is_weapon: bool) -> str:
    """High-accuracy multi-line name reader (2x upscale, 3x fallback on low confidence or empty)."""
    rect = L.CAT_W_NAME if is_weapon else L.CAT_NAME
    best_name = ""
    best_conf = -1.0
    for scale in (2, 3):
        boxes = [b for b in ocr.boxes(img, rect, scale=scale)
                 if re.search(r"[A-Za-z0-9]", b.text) and b.cy >= 152]
        # Filter out stray 'INFO..//' header if it clipped into the top edge
        boxes = [b for b in boxes if not re.match(r"^info\W*$", b.text.strip(), re.IGNORECASE)]
        # On non-weapon tabs, stop before subtitle line if a distinct smaller subtitle sits well below
        if not is_weapon and len(boxes) >= 2:
            kept = []
            by_y = sorted(boxes, key=lambda b: (b.y0, b.x0))
            for b in by_y:
                if kept and b.y0 - max(k.y1 for k in kept) > 22:
                    break
                kept.append(b)
            boxes = kept
        if not boxes:
            continue
        lines = [ln for ln in _group_lines(boxes, tol=16)
                 if not re.match(r"^(Apex|Base)\s+Components?$", ln, re.IGNORECASE)]
        name = _clean_text(" ".join(lines))
        conf = min(b.conf for b in boxes)
        if name and conf > best_conf:
            best_name, best_conf = name, conf
        if best_name and best_conf >= 0.65:
            break
    return best_name


def _read_stock(img: np.ndarray, ocr, col0: int, top: int) -> Optional[int]:
    """Read 'Stock: 9371863' from the right panel, falling back to the tile's bottom count label (`col0` 0..8)."""
    boxes = ocr.boxes(img, L.CAT_STOCK, scale=2)
    text = " ".join(_group_lines(boxes, tol=14))
    m = re.search(r"Stock\s*[:;.\-]?\s*([0-9OoIl|,]+)", text, re.IGNORECASE)
    if m:
        digits = m.group(1).translate(str.maketrans("OoIl|", "00111")).replace(",", "")
        if digits.isdigit():
            return int(digits)
    # Fallback: read the number centered in the dark band at the bottom of the tile itself
    x0 = ST.col_left(col0)
    band = (x0 + 8, top + L.ST_TILE - 30, x0 + L.ST_TILE - 8, top + L.ST_TILE - 5)
    raw, _ = ocr.line(img, band, allow="0123456789", scale=2)
    raw = raw.strip()
    if raw.isdigit():
        return int(raw)
    return None


def _read_equipped(img: np.ndarray, ocr) -> Optional[str]:
    if brightness(img, L.ST_EQUIPPED_BAR) <= 55:
        return None
    eq, _ = ocr.line(img, L.ST_EQUIPPED)
    m = re.search(r"(.+?)\s*Already\s*Equipped", eq, re.IGNORECASE)
    if m:
        return re.sub(r"^[^0-9A-Za-z]+", "", m.group(1)).strip() or None
    return None


def _clean_weapon_subtype(raw: str) -> Optional[str]:
    """Clean OCR of 'Medium Ammo / AR', 'Shotgun Ammo / SG', 'Heavy Ammo / RF', etc."""
    t = _clean_text(raw)
    low = t.lower()
    if "melee" in low or "blade" in low or "diaue" in low:
        return "Melee / Blade"
    if "shotgun" in low or "snolgun" in low or "sholgun" in low:
        return "Shotgun Ammo / SG"
    if "medium" in low:
        return "Medium Ammo / AR"
    if "heavy" in low:
        if re.search(r"\brf\b", low):
            return "Heavy Ammo / RF"
        return "Heavy Ammo / MG"
    if "light" in low or "lignt" in low:
        if re.search(r"\bhg\b", low) or "rio" in low:
            return "Light Ammo / HG"
        return "Light Ammo / SMG"
    return t or None


def _read_weapon_rank_level(img: np.ndarray, ocr, col0: int, top: int, body_lines: Sequence[str]) -> Optional[str]:
    """Read weapon refinement ('R1'..'R6') from passive skill title (100% reliable) and level ('Lv.1'..'Lv.60')
    from the crisp white-on-black tile bottom band (falling back to the right panel)."""
    parts: List[str] = []
    # 1. Refinement rank: passive skill title always reads '<Skill>Lv.1'..'Lv.6' (or 'Lv:1')
    cal = None
    for ln in body_lines:
        m_r = re.search(r"Lv\s*[:.,;]?\s*([1-6])\b", ln, re.IGNORECASE)
        if m_r:
            cal = m_r.group(1)
            break
    if cal:
        parts.append("R%s" % cal)

    # 2. Weapon level (1..60): crisp white text on the dark bar at the bottom of the tile
    lv_val: Optional[int] = None
    x0 = ST.col_left(col0)
    tile_band = (x0 + 6, top + L.ST_TILE - 32, x0 + L.ST_TILE - 6, top + L.ST_TILE - 4)
    for rect in (tile_band, (1422, 304, 1530, 344)):
        raw, _ = ocr.line(img, rect, allow="Lv.0123456789", scale=3)
        m_lv = re.search(r"Lv\.?\s*(\d{1,2})", raw, re.IGNORECASE) or re.search(r"(\d{1,2})", raw)
        if m_lv:
            v = int(m_lv.group(1))
            if 1 <= v <= 60:
                lv_val = v
                break
    if lv_val is not None:
        parts.append("Lv.%d" % lv_val)
    return " ".join(parts) or None


def read_catalog_panel(img: np.ndarray, ocr, tab_num: int, tab_name: str, section: str,
                       pos: int, row: int, col0: int, top: int) -> CatItem:
    """Read the selected item's right-hand panel (`col0` is 0-based 0..8; stored as 1-based `col0 + 1`)."""
    is_weapon = (tab_num == 3)
    name = _read_name_accurate(img, ocr, is_weapon=is_weapon)
    rarity = tile_rarity(img, col0, top)
    item = CatItem(tab_num=tab_num, tab_name=tab_name, section=section, pos=pos, row=row, col=col0 + 1,
                   name=name, rarity=rarity)
    if is_weapon:
        sub_raw, _ = ocr.line(img, (1374, 210, 1590, 246), scale=2)
        item.subtype = _clean_weapon_subtype(sub_raw)
        body_lines = _group_lines(ocr.boxes(img, (1374, 355, 1858, 520)), tol=14)
        item.level = _read_weapon_rank_level(img, ocr, col0, top, body_lines)
        item.equipped_by = _read_equipped(img, ocr)
        item.description = " ; ".join(body_lines[:4])
    else:
        # Base Components (7) and Apex Components (8) are individual gear items, not stackable stock
        if tab_num not in (7, 8):
            item.stock = _read_stock(img, ocr, col0, top)
        if tab_num in (7, 8):
            sub_t, _ = ocr.line(img, (1374, 232, 1685, 272))
            if sub_t.strip() and "component" in sub_t.lower():
                item.subtype = _clean_text(sub_t)
            lv_t, _ = ocr.line(img, (1374, 290, 1450, 336), allow="0123456789", scale=2)
            if lv_t.strip().isdigit():
                item.level = "Lv.%s" % lv_t.strip()
        body_boxes = ocr.boxes(img, L.CAT_BODY)
        lines = _group_lines(body_boxes, tol=14)
        kept: List[str] = []
        for ln in lines:
            low = ln.lower()
            if "obtain method" in low or "already equipped" in low:
                break
            if re.match(r"^stock\s*[:;.\-]?\s*\d", low):
                continue
            if re.match(r"^[0-9.\- /]{4,}$", ln):      # decorative UI serial watermark
                continue
            kept.append(ln)
        item.description = " ".join(kept).strip()
        item.equipped_by = _read_equipped(img, ocr)
    if not item.name:
        item.notes.append("name unreadable")
    return item


def read_section_header(img: np.ndarray, ocr, row_top: int) -> Tuple[Optional[str], Optional[int], str]:
    """Read a section header ('Resources  Own 12', 'Item Box  Own 229', 'Weapons  Own 1255/1500') above `row_top`."""
    tr = (180, max(82, row_top - 62), 860, max(100, row_top - 16))
    orr = (1060, max(82, row_top - 62), 1310, max(100, row_top - 16))
    title, _ = ocr.line(img, tr)
    own_raw, _ = ocr.line(img, orr)
    title = re.sub(r"^[^A-Za-z]+", "", title).strip()
    m = re.search(r"Own\s*([0-9OoIl|]{1,4})", own_raw, re.IGNORECASE)
    n = None
    if m:
        digits = m.group(1).translate(str.maketrans("OoIl|", "00111"))
        n = int(digits) if digits.isdigit() else None
    return (title or None), n, "%s | %s" % (title, own_raw.strip())


# ---- exporter ------------------------------------------------------------------------------------

def export_catalog(items: Sequence[CatItem], out_dir: str, scan_id: Optional[int] = None,
                   tab_notes: Optional[Dict[int, str]] = None) -> Tuple[str, str]:
    """Write `storeroom_catalog.json` and `storeroom_catalog.md` into `out_dir`."""
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "storeroom_catalog.json")
    md_path = os.path.join(out_dir, "storeroom_catalog.md")

    payload = {
        "scan_id": scan_id,
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_items": len(items),
        "tab_notes": {str(k): v for k, v in (tab_notes or {}).items()},
        "items": [it.to_record() for it in items],
    }
    tmp_j = json_path + ".tmp"
    with open(tmp_j, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_j, json_path)

    # Markdown grouped by tab, then section
    by_tab: Dict[int, List[CatItem]] = {}
    for it in items:
        by_tab.setdefault(it.tab_num, []).append(it)

    lines = [
        "# Storeroom Resource Catalog",
        "",
        "- **Generated**: %s%s" % (payload["generated"], (" (Catalog scan #%d)" % scan_id) if scan_id else ""),
        "- **Total entries**: %d across %d tab%s" % (len(items), len(by_tab), "" if len(by_tab) == 1 else "s"),
        "",
    ]
    for tnum in sorted(by_tab):
        tname = TAB_NAMES.get(tnum, "Tab %d" % tnum)
        titems = by_tab[tnum]
        note = (tab_notes or {}).get(tnum, "")
        lines.append("## Tab %d - %s (%d entries)%s" % (tnum, tname, len(titems), (" - " + note) if note else ""))
        lines.append("")
        by_sec: Dict[str, List[CatItem]] = {}
        for it in titems:
            by_sec.setdefault(it.section or tname, []).append(it)
        for sec, sitems in by_sec.items():
            if len(by_sec) > 1 or sec != tname:
                lines.append("### %s (%d)" % (sec, len(sitems)))
                lines.append("")
            if tnum == 3:
                lines.append("| # | Weapon | Rarity | Type | Lv / Cal | Equipped | Details |")
                lines.append("| --- | --- | --- | --- | --- | --- | --- |")
                for it in sitems:
                    lines.append("| %d | %s | %s | %s | %s | %s | %s |" % (
                        it.pos, it.name, it.rarity or "", it.subtype or "", it.level or "",
                        it.equipped_by or "", (it.description or "").replace("|", "/")))
            else:
                lines.append("| # | Name | Stock | Rarity | Details / Contents |")
                lines.append("| --- | --- | --- | --- | --- |")
                for it in sitems:
                    stk = "{:,}".format(it.stock) if it.stock is not None else ""
                    extra = it.level or it.subtype or ""
                    desc = ((extra + " - ") if extra else "") + (it.description or "")
                    if it.equipped_by:
                        desc = ("(on %s) " % it.equipped_by) + desc
                    lines.append("| %d | %s | %s | %s | %s |" % (
                        it.pos, it.name, stk, it.rarity or "", desc.replace("|", "/")))
            lines.append("")

    tmp_m = md_path + ".tmp"
    with open(tmp_m, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.replace(tmp_m, md_path)
    return json_path, md_path


# ---- scanner -------------------------------------------------------------------------------------

class CatalogScan:
    """Read-only single-tab or multi-tab Storeroom catalog scanner."""

    def __init__(self, run, tabs: Optional[Sequence[int]] = None, skip_weapon_fodder: bool = True,
                 merge_existing: bool = True):
        self.run = run
        self.ctrl = run.ctrl
        self.ocr = run.ocr
        self.log = run.log
        self.db = run.db
        self.tabs = [int(t) for t in (tabs if tabs is not None else DEFAULT_TABS) if int(t) in TAB_NAMES]
        self.skip_weapon_fodder = bool(skip_weapon_fodder)
        self.merge_existing = bool(merge_existing)
        self.scan_id: Optional[int] = None
        self.items: List[CatItem] = []
        self.tab_notes: Dict[int, str] = {}
        self.px_per_notch: Optional[float] = None
        self.notches = 1
        self.pauses = 0
        self.json_path: Optional[str] = None
        self.md_path: Optional[str] = None

    def _status(self, note: str) -> None:
        try:
            self.run.on_status({"piece": "Storeroom catalog", "note": note, "rolls_session": 0, "gold_session": 0})
        except Exception:
            pass

    def _settled(self, grid: ST.Grid, timeout: float = SETTLE_TIMEOUT, first_wait: float = 0.25):
        self.ctrl.sleep(first_wait)
        deadline = time.time() + timeout
        prev = self.ctrl.grab()
        same = 0
        while True:
            self.ctrl.sleep(0.10)
            cur = self.ctrl.grab()
            same = same + 1 if ST.same_view(prev.img, cur.img, grid) < 0.5 else 0
            if same >= 2:
                return cur
            if time.time() > deadline:
                return cur
            prev = cur

    def _to_top(self, grid: ST.Grid):
        f = self._settled(grid, first_wait=0.15)
        for i in range(MAX_UP_EVENTS):
            self.ctrl.scroll("cat_scroll", UP_NOTCHES, why="back to top of list" if i == 0 else "",
                             shot=False, pace=(0.02, 0.05))
            g = self._settled(grid, first_wait=0.20)
            if ST.same_view(f.img, g.img, grid) < 0.5:
                return g
            f = g
        raise SafetyError("list kept moving after %d wheel turns up" % (MAX_UP_EVENTS * UP_NOTCHES))

    def _switch_tab(self, tab_num: int, grid: ST.Grid) -> np.ndarray:
        tname = TAB_NAMES[tab_num]
        f = self._settled(grid, first_wait=0.15)
        cur = active_tab(f.img)
        if cur != tab_num:
            cy = L.CAT_TAB_Y[tab_num - 1]
            self.ctrl.click("cat_tab", (L.CAT_TAB_X, cy), why="open Storeroom tab %d (%s)" % (tab_num, tname))
            deadline = time.time() + 5.0
            while True:
                f = self._settled(grid, first_wait=0.20)
                if active_tab(f.img) == tab_num:
                    break
                if time.time() > deadline:
                    raise SafetyError("Storeroom tab %d (%s) did not highlight orange after clicking (%d, %d)" % (
                        tab_num, tname, L.CAT_TAB_X, cy))
                self.ctrl.sleep(0.2)
        self.log.step("info", "=== Tab %d: %s ===" % (tab_num, tname), img=f.img)
        return f.img

    def _tile_check(self, col0: int, top: int, grid: ST.Grid):
        def check(img) -> Optional[str]:
            tops = ST.row_tops(img, grid)
            if not any(abs(t - top) <= 2 for t in tops):
                return "the row at y %d moved (rows now at %s)" % (top, tops[:7])
            if not ST.tile_present(img, col0, top, grid):
                return "no tile at row y %d, column %d" % (top, col0 + 1)
            return None
        return check

    def _read_tile(self, tab_num: int, tab_name: str, section: str, pos: int,
                   row_i: int, col0: int, top: int, grid: ST.Grid) -> Tuple[CatItem, np.ndarray]:
        x, y = ST.click_point(col0, top)
        self.ctrl.click("cat_cell", (x, y), why="tab %d %s #%d (r%d c%d)" % (tab_num, section, pos, row_i, col0 + 1),
                        verify=self._tile_check(col0, top, grid), shot=False, pace=CELL_PACE, park=False)
        deadline = time.time() + PANEL_TIMEOUT
        prev = None
        same_panel = 0
        last_item: Optional[CatItem] = None
        while True:
            f = self.ctrl.grab()
            if ST.is_selected(f.img, col0, top, grid) and prev is not None and ST.panel_diff(prev.img, f.img) < 0.8:
                same_panel += 1
                if same_panel >= 2:
                    item = read_catalog_panel(f.img, self.ocr, tab_num, tab_name, section, pos, row_i, col0, top)
                    last_item = item
                    if item.name:
                        return item, f.img
            else:
                same_panel = 0
            if time.time() > deadline:
                if last_item is not None:
                    return last_item, f.img
                item = read_catalog_panel(f.img, self.ocr, tab_num, tab_name, section, pos, row_i, col0, top)
                return item, f.img
            prev = f
            self.ctrl.sleep(0.06)

    def _scroll_down(self, grid: ST.Grid) -> Tuple[int, np.ndarray]:
        self.ctrl.park()
        before = self.ctrl.grab().img
        self.ctrl.scroll("cat_scroll", -self.notches, why="next rows", shot=False, pace=(0.02, 0.05))
        f = self._settled(grid, first_wait=0.22)
        if ST.same_view(before, f.img, grid) < 0.5:
            return 0, f.img
        s, note = ST.measure_shift(before, f.img, MAX_SHIFT, grid)
        if s is None:
            if self.px_per_notch is not None:
                est = int(round(self.px_per_notch * self.notches))
                self.log.step("info", "ambiguous scroll shift (%s); estimating %d px" % (note, est))
                return est, f.img
            raise SafetyError("couldn't measure scroll shift (%s)" % note)
        if s > 0 and self.px_per_notch is None:
            self.px_per_notch = s / float(self.notches)
            self.notches = max(1, min(12, int(STEP_PX // max(1.0, self.px_per_notch))))
            self.log.step("info", "one wheel turn moves %d px; turning %d at a time" % (
                int(round(self.px_per_notch)), self.notches))
        return s, f.img

    def _scan_one_tab(self, tab_num: int) -> None:
        tab_name = TAB_NAMES[tab_num]
        grid = grid_for_tab(tab_num)
        self._status("Tab %d: %s" % (tab_num, tab_name))
        self._switch_tab(tab_num, grid)
        img = self._to_top(grid).img
        tops0 = ST.row_tops(img, grid)
        if not tops0:
            hdr_t, hdr_n, _ = read_section_header(img, self.ocr, L.ST_TOP0)
            note = "empty (0 items)" if (hdr_n == 0 or hdr_n is None) else "no tiles visible (Own %d)" % hdr_n
            self.tab_notes[tab_num] = note
            self.log.step("info", "Tab %d (%s): %s" % (tab_num, tab_name, note), img=img)
            return

        cur_section, cur_own, raw_h = read_section_header(img, self.ocr, tops0[0])
        cur_section = cur_section or tab_name
        self.log.step("info", "Tab %d header: %s" % (tab_num, raw_h))

        offset = 0.0
        known_rows: List[Tuple[float, str]] = []   # (content_y, section_name) of rows already scanned
        max_cy = -1e9                              # only ever move down the list: never click a row above the last one read
        pos = 0
        row_idx = 0
        fodder_streak = 0
        fodder_stopped = False

        while True:
            tops = ST.row_tops(img, grid)
            for t in tops:
                # Ignore any clipped row touching the very top viewport edge or extending below click_max_y
                if t <= grid.view[1] + 2 or not ST.clickable(t, grid):
                    continue
                cy = t + offset
                if cy <= max_cy + ROW_SNAP_PX or any(abs(cy - ky) <= ROW_SNAP_PX for ky, _ in known_rows):
                    continue
                # Only Tab 1 (Resources + Items) has multiple scrolling sections
                if tab_num == 1 and known_rows and (cy - known_rows[-1][0]) >= SECTION_GAP_MIN:
                    sec_t, sec_n, sec_raw = read_section_header(img, self.ocr, t)
                    if sec_t and re.search(r"[a-z]", sec_t):
                        cur_section = sec_t
                        self.log.step("info", "Tab %d section: %s" % (tab_num, sec_raw))
                row_idx += 1
                for col0 in range(COLS):
                    if not ST.tile_present(img, col0, t, grid):
                        break
                    # Weapons 5★-only mode: check rarity stripe before clicking so 4★/3★ weapons are never clicked or saved
                    if tab_num == 3 and self.skip_weapon_fodder:
                        rar = tile_rarity(img, col0, t)
                        if rar is not None and not rar.startswith("5★"):
                            fodder_streak += 1
                            if fodder_streak >= FODDER_STREAK_STOP:
                                fodder_stopped = True
                                self.tab_notes[tab_num] = "5★ Gold weapons only (%d read; Own %s total)" % (
                                    pos, cur_own if cur_own is not None else "?")
                                self.log.step("info", "Tab 3 (Weapons): hit %d consecutive non-5★ weapons (%s); "
                                              "stopping Weapons scan (%d 5★ weapons read)" % (
                                                  FODDER_STREAK_STOP, rar, pos))
                                break
                            continue
                        fodder_streak = 0
                    pos += 1
                    item, img = self._read_tile(tab_num, tab_name, cur_section, pos, row_idx, col0, t, grid)
                    if tab_num == 3 and self.skip_weapon_fodder and not (item.rarity or "").startswith("5★"):
                        pos -= 1
                        fodder_streak += 1
                        if fodder_streak >= FODDER_STREAK_STOP:
                            fodder_stopped = True
                            self.tab_notes[tab_num] = "5★ Gold weapons only (%d read; Own %s total)" % (
                                pos, cur_own if cur_own is not None else "?")
                            self.log.step("info", "Tab 3 (Weapons): hit %d consecutive non-5★ weapons; "
                                          "stopping Weapons scan (%d 5★ weapons read)" % (FODDER_STREAK_STOP, pos))
                            break
                        continue
                    self.items.append(item)
                    if self.db is not None and self.scan_id is not None:
                        self.db.add_catalog_item(self.scan_id, tab_num, tab_name, cur_section, pos,
                                                 row_idx, col0 + 1, item.to_record())
                    self.log.step("read", "T%d #%d [%s] %s" % (tab_num, pos, cur_section, item.summary()))
                    self._status("Tab %d (%s): %d read (%d total)" % (tab_num, tab_name, pos, len(self.items)))
                known_rows.append((cy, cur_section))
                if cy > max_cy:
                    max_cy = cy
                self.ctrl.park()
                if fodder_stopped:
                    break
            if fodder_stopped:
                break
            s, img = self._scroll_down(grid)
            if s <= 0:
                break
            offset += s
            # Snap offset to any previously scanned row still visible on screen so rounding never drifts
            new_tops = ST.row_tops(img, grid)
            for t in new_tops:
                if t <= grid.view[1] + 2:
                    continue
                cy = t + offset
                for ky, _ in known_rows:
                    if abs(cy - ky) <= ROW_SNAP_PX:
                        offset = ky - t
                        break
                else:
                    continue
                break

        if tab_num not in self.tab_notes:
            self.tab_notes[tab_num] = "%d entries read%s" % (
                pos, (" (Own %d)" % cur_own) if cur_own is not None else "")

    def _build_export_items(self) -> Tuple[List[CatItem], Dict[int, str]]:
        """Combine freshly scanned tab(s) with the latest saved items for any other tabs in SQLite."""
        fresh_tabs = {it.tab_num for it in self.items} | set(self.tab_notes)
        merged_items: List[CatItem] = list(self.items)
        merged_notes: Dict[int, str] = {}
        for tnum, n in self.tab_notes.items():
            merged_notes[tnum] = "%s (fresh - scan #%s)" % (n, self.scan_id or "?")

        if self.merge_existing and self.db is not None and hasattr(self.db, "latest_catalog_items_by_tab"):
            prior = self.db.latest_catalog_items_by_tab()
            for tnum, rows in prior.items():
                if tnum in fresh_tabs or not rows:
                    continue
                merged_items.extend(CatItem.from_row(r) for r in rows)
                merged_notes[tnum] = "carried over from catalog scan #%s (%d entries)" % (
                    rows[0].get("scan_id", "?"), len(rows))
        merged_items.sort(key=lambda it: (it.tab_num, it.pos))
        return merged_items, merged_notes

    def run_scan(self) -> str:
        if not self.tabs:
            raise SafetyError("no Storeroom tabs selected")
        f, _ = self.ctrl.wait_for([SC.CATALOG], 6)
        self.log.step("info", "Storeroom catalog scan starting on tab%s: %s" % (
            "" if len(self.tabs) == 1 else "s",
            ", ".join("%d:%s" % (t, TAB_NAMES[t]) for t in self.tabs)), img=f.img)
        if self.db is not None:
            self.scan_id = self.db.start_catalog_scan(self.tabs)
        self.ctrl.pausable = True
        status = "complete"
        note = ""
        try:
            for t in self.tabs:
                while True:
                    try:
                        self._scan_one_tab(t)
                        break
                    except Paused as e:
                        self.pauses += 1
                        self.log.step("info", "paused on tab %d (%s): %s" % (t, TAB_NAMES[t], e))
                        self._status("PAUSED on %s. Press %s/Go to carry on, %s to stop." % (
                            TAB_NAMES[t], self.ctrl.go_key, self.ctrl.stop_key))
                        self.ctrl.wait_unpause()
                        self.items = [it for it in self.items if it.tab_num != t]
        except Exception as e:
            status = "stopped"
            note = str(e)
            raise
        finally:
            self.ctrl.pausable = False
            out_dir = os.path.dirname(os.path.abspath(self.run.settings.db_path))
            export_items, export_notes = self._build_export_items()
            self.json_path, self.md_path = export_catalog(export_items, out_dir, self.scan_id, export_notes)
            merged_extra = len(export_items) - len(self.items)
            summary = "catalog scan %s: %d entries read across %d tab%s%s -> %s" % (
                status, len(self.items), len(self.tabs), "" if len(self.tabs) == 1 else "s",
                (" (+%d merged from prior tabs)" % merged_extra) if merged_extra > 0 else "",
                os.path.basename(self.md_path))
            if self.db is not None and self.scan_id is not None:
                self.db.finish_catalog_scan(self.scan_id, status, note or summary)
        return summary