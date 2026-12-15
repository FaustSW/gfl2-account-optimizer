"""Filtering the Attachments tab's scan list the way the game's own Storeroom filter works: weapon type,
Adjusted / Not Calibrated, set, slot, equipped, a range for the calibrated total %, and a name search."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional

ALL = "All"
CAL_CHOICES = (ALL, "Adjusted", "Not Calibrated")
EQUIP_CHOICES = (ALL, "Equipped", "Not equipped")
PLAN_CHOICES = (ALL, "Extreme next", "Extreme after her kit", "Extreme calibrated", "Calibrate next", "maxed",
                "In a kit", "No kit")


@dataclass
class ScanFilter:
    weapon: str = ALL
    calibrated: str = ALL                 # All / Adjusted / Not Calibrated
    set_name: str = ALL
    slot: str = ALL
    equipped: str = ALL
    min_total: Optional[int] = None       # calibrated total, % (a piece that isn't calibrated has none)
    max_total: Optional[int] = None
    text: str = ""                        # part of the name (or of who has it equipped)
    plan: str = ALL                       # the planner's mark (row["plan"]), e.g. "Extreme next (OTs-14)"

    def active(self) -> bool:
        return self != ScanFilter()


def parse_pct(text: str) -> Optional[int]:
    """'460', '460%' or '' -> 460 / None. Anything else raises ValueError."""
    t = (text or "").strip().rstrip("%").strip()
    if not t:
        return None
    v = int(t)
    if v < 0:
        raise ValueError("a total can't be negative")
    return v


def matches(row: dict, f: ScanFilter) -> bool:
    if f.weapon != ALL and (row.get("weapon") or "").lower() != f.weapon.lower():
        return False
    cal = bool(row.get("calibrated"))
    if f.calibrated == "Adjusted" and not cal:
        return False
    if f.calibrated == "Not Calibrated" and cal:
        return False
    if f.set_name != ALL and (row.get("set_name") or "No set") != f.set_name:
        return False
    if f.slot != ALL and (row.get("slot") or "") != f.slot:
        return False
    eq = row.get("equipped_by") or ""
    if f.equipped == "Equipped" and not eq:
        return False
    if f.equipped == "Not equipped" and eq:
        return False
    if f.min_total is not None or f.max_total is not None:
        total = row.get("total") if cal else None
        if total is None:
            return False
        if f.min_total is not None and total < f.min_total:
            return False
        if f.max_total is not None and total > f.max_total:
            return False
    if f.plan != ALL:
        mark = row.get("plan") or ""
        if f.plan == "In a kit":
            if not mark:
                return False
        elif f.plan == "No kit":
            if mark:
                return False
        elif not mark.startswith(f.plan):
            return False
    if f.text:
        t = f.text.strip().lower()
        if t and t not in (row.get("name") or "").lower() and t not in eq.lower():
            return False
    return True


def apply(rows: Iterable[dict], f: ScanFilter) -> List[dict]:
    return [r for r in rows if matches(r, f)]


def choices(rows: Iterable[dict], key: str, none_label: str = "") -> List[str]:
    """All plus the values the rows have for `key`, sorted (empty ones as `none_label`, left out if '')."""
    vals = set()
    for r in rows:
        v = r.get(key) or none_label
        if v:
            vals.add(v)
    return [ALL] + sorted(vals)
