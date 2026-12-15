"""Formation run, part 5: each doll's Fire Control Preset (APC share code) in a game preset.

Mapped from a screen recording of the formation screen. A preset card's top-left
Fire Control icon opens Fire Control Presets ("Preset N - <Doll>" / "Fire Control Presets"):
- Movement Strategy + Skill Strategy dropdowns;
- Strategy table: rows (Order, Skill, Type, Priority targets);
- Bottom bar: Load Plan, Reset Plan (red, never clicked), "Update Fixed Key and Expansion Key changes"
  checkbox (never clicked), Share, Test Plan, Confirm (yellow when there are unsaved changes).
- Load Plan opens the "Share Code" popup: white text box, Cancel, Confirm. Pasting an APC:... code
  and pressing Confirm loads the plan ("Scheme successfully loaded").

Skill-level mismatch (FORMATION_SETUP.md section 3):
  Codes carry the skill level they were exported with. If a doll's skill is at a lower level (e.g.
  Basti's Landmine Girl Lv.1 vs Lv.2 in the code), that row turns red with a warning triangle
  ("Does not have current skill"). Clicking the Skill cell opens a dropdown listing only her own
  skills at her actual levels (downward for top rows, upward for lower rows); re-picking the same
  skill name fixes the row.

Per doll (only dolls with a resolved APC code or Movement Strategy):
1. Checks the card's name, clicks its Fire Control icon, verifies the header names her.
2. Check mode: reads Movement Strategy, Skill Strategy and any red warning rows, closes with X.
3. Full mode:
   - if a code is planned: clicks Load Plan -> Share Code popup -> clicks the input box -> pastes
     the APC code via Ctrl+V -> clicks Confirm -> waits for Fire Control Presets;
   - scans the strategy rows for any red warning rows; for each red row, reads its skill name (without
     the "Lv.N" suffix), opens its Skill dropdown (handling both downward and upward menus), picks the
     matching skill at her actual level, and checks the row is no longer red;
   - if a Movement Strategy is planned: sets Movement Strategy (Aggressive / Balanced / Defensive);
   - presses Confirm if lit yellow and waits for it to dim;
   - closes Fire Control Presets with X.

Never clicked: Reset Plan, Share, Test Plan, "Update Fixed Key and Expansion Key changes", Delete
Strategies, Share Code Cancel/X.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from . import layout as L
from . import screens as SC
from .control import SafetyError
from .textparse import contains_phrase, similar
from .vision import crop

OPEN_TIMEOUT = 8.0
SETTLE = 2.5
MAX_ROWS = 8                        # visible strategy rows without scrolling
APC_PRESETS_JSON = os.path.join(os.path.dirname(__file__), "data", "apc_presets.json")
MOVEMENT_OPTIONS = ("Auto (from code)", "Aggressive", "Balanced", "Defensive")
MOVEMENT_VALID = ("Aggressive", "Balanced", "Defensive")
_SUBTITLE_WORDS = ("basic attack", "active /", "ultimate /", "passive /", "/ targeted",
                   "/ healing", "/ debuff", "/ buff", "/ aoe", "/ summon", "displacement")


def load_default_presets(path: str = APC_PRESETS_JSON) -> Dict[str, Dict[str, str]]:
    """Default APC codes shipped in data/apc_presets.json, grouped by 'bossing', 'general', '_default', and 'movement'."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: dict(v) for k, v in raw.items() if isinstance(v, dict)}


def formation_mode(formation: str, st: Optional[dict] = None) -> str:
    """Resolve 'general' vs 'bossing' from the formation's explicit 'content' setting in planner.json,
    falling back to keywords in its name (Bossing/Gunsmoke is the default)."""
    if st:
        for f in st.get("formations") or []:
            if f.get("name") == formation:
                c = (f.get("content") or "").strip().lower()
                if c in ("bossing", "general"):
                    return c
                break
    low = (formation or "").lower()
    if any(w in low for w in ("general", "mob", "farm", "story", "tower", "drill", "hero", "auto")):
        return "general"
    return "bossing"


def apc_with_source(formation: str, doll: str, st: dict) -> Tuple[Optional[str], str]:
    """Resolve the APC share code for `doll` in `formation` and where it came from:
    1. planner.json per-formation override, 2. planner.json '_default' override,
    3. data/apc_presets.json for this formation's content mode ('bossing'/'general'),
    4. data/apc_presets.json '_default'."""
    codes = st.get("apc_codes") or {}
    c = ((codes.get(formation) or {}).get(doll) or "").strip()
    if c:
        return c, "saved for %s" % formation
    c = ((codes.get("_default") or {}).get(doll) or "").strip()
    if c:
        return c, "saved default"
    presets = load_default_presets()
    mode = formation_mode(formation, st)
    c = ((presets.get(mode) or {}).get(doll) or "").strip()
    if c:
        return c, "auto (%s preset)" % mode
    c = ((presets.get("_default") or {}).get(doll) or "").strip()
    if c:
        return c, "auto (default preset)"
    return None, ""


def apc_for(formation: str, doll: str, st: dict) -> Optional[str]:
    """The resolved APC share code for `doll` in `formation`, or None."""
    return apc_with_source(formation, doll, st)[0]


def movement_with_source(formation: str, doll: str, st: dict) -> Tuple[Optional[str], str]:
    """Resolve the Movement Strategy ('Aggressive'/'Balanced'/'Defensive') for `doll` in `formation`:
    1. planner.json per-formation override, 2. planner.json '_default' override,
    3. data/apc_presets.json 'movement' default."""
    moves = st.get("apc_move") or {}
    m = ((moves.get(formation) or {}).get(doll) or "").strip()
    if m in MOVEMENT_VALID:
        return m, "saved for %s" % formation
    m = ((moves.get("_default") or {}).get(doll) or "").strip()
    if m in MOVEMENT_VALID:
        return m, "saved default"
    presets = load_default_presets()
    m = ((presets.get("movement") or {}).get(doll) or "").strip()
    if m in MOVEMENT_VALID:
        return m, "auto default"
    return None, ""


def movement_for(formation: str, doll: str, st: dict) -> Optional[str]:
    return movement_with_source(formation, doll, st)[0]


def apc_plan_for(formation: str, doll: str, st: dict) -> Optional[dict]:
    """Combined Fire Control plan for `doll` in `formation`: {'code': str|None, 'movement': str|None} or None."""
    code = apc_for(formation, doll, st)
    move = movement_for(formation, doll, st)
    if not code and not move:
        return None
    return {"code": code, "movement": move}


def base_skill_name(text: str) -> str:
    """Strip trailing 'Lv.2' / 'Lvz' / 'lv )' and leading icon-OCR artifacts ('l3 ', '[~') from a skill label."""
    t = (text or "").strip()
    t = re.sub(r"\bLv\.?\s*(?:[0-9zZsSoOlI|]{1,2}|[\)\].,]).*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"\bLv\.?\s*$", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^[^A-Za-z0-9]+", "", t)
    t = re.sub(r"^[Il1\|][0-9]\s+", "", t)
    t = re.sub(r"\s+", " ", t).strip(" -:;.,~[]()")
    return t


def _alpha_len(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text or ""))


def _is_subtitle(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in _SUBTITLE_WORDS)


def _skill_text_x() -> Tuple[int, int]:
    """Horizontal slice of the Skill cell clear of the left skill icon (~x=240..300) and right caret (~x=668)."""
    x0, x1 = L.APC_SKILL_X
    if x1 - 310 >= 120:
        x0 = max(x0, 310)
    if 650 - x0 >= 120:
        x1 = min(x1, 650)
    return x0, x1


def _read_skill_cell(img: np.ndarray, ocr, cy: int) -> str:
    """Read a strategy row's skill name, avoiding the left skill icon and handling dark-red rows."""
    x0, x1 = _skill_text_x()
    inner = (x0, cy - 24, x1, cy + 24)
    full = (L.APC_SKILL_X[0], cy - 22, L.APC_SKILL_X[1], cy + 22)
    best = ""
    best_len = 0

    def _consider(cand: str) -> bool:
        nonlocal best, best_len
        cand = (cand or "").strip()
        ln = _alpha_len(base_skill_name(cand))
        if ln > best_len or (ln == best_len and len(cand) > len(best)):
            best, best_len = cand, ln
        return best_len >= 6

    t1, _ = ocr.line(img, inner)
    if _consider(t1):
        return best
    boxes = [b for b in ocr.boxes(img, inner) if b.text.strip()]
    if boxes and _consider(" ".join(b.text for b in sorted(boxes, key=lambda b: b.x0))):
        return best
    t2, _ = ocr.line(img, inner, scale=2)
    if _consider(t2):
        return best
    boxes2 = [b for b in ocr.boxes(img, inner, scale=2) if b.text.strip()]
    if boxes2 and _consider(" ".join(b.text for b in sorted(boxes2, key=lambda b: b.x0))):
        return best
    t3, _ = ocr.line(img, full)
    _consider(t3)
    return best


def _dropdown_cards(img: np.ndarray, row_cy: int) -> Tuple[List[Tuple[int, int]], Tuple[int, int]]:
    """Detect the light-gray skill cards of an open Skill dropdown, whether it opened downward (top rows)
    or upward (bottom rows like Row 5-7). Returns ([(y0, y1), ...], (text_x0, text_x1))."""
    h, w = img.shape[:2]
    dx0, dx1 = L.APC_DROP_X
    tx0 = max(dx0, 312) if dx1 - 312 >= 120 else dx0
    tx1 = min(dx1, 665) if 665 - tx0 >= 120 else dx1

    def _scan_band(y_start: int, y_end: int) -> List[Tuple[int, int]]:
        y_start = max(0, min(h - 1, y_start))
        y_end = max(y_start, min(h, y_end))
        if y_end - y_start < 28:
            return []
        strip = img[y_start:y_end, tx0:tx1].astype(np.int32)
        b, g, r = strip[:, :, 0], strip[:, :, 1], strip[:, :, 2]
        # Dropdown cards are bright neutral light gray (~200-220); dark or red table rows don't pass this.
        bright = (b > 155) & (g > 155) & (r > 155) & (np.abs(r - b) < 30) & (np.abs(r - g) < 30)
        frac = np.mean(bright, axis=1)
        cards: List[Tuple[int, int]] = []
        in_run = False
        r0 = 0
        for idx, ok in enumerate(frac >= 0.45):
            if ok and not in_run:
                in_run = True
                r0 = idx
            elif not ok and in_run:
                in_run = False
                if idx - r0 >= 26:
                    cards.append((y_start + r0, y_start + idx))
        if in_run and (len(frac) - r0) >= 26:
            cards.append((y_start + r0, y_start + len(frac)))
        return cards

    below = _scan_band(row_cy + 16, min(h - 40, row_cy + 400))
    above = _scan_band(max(320, row_cy - 400), row_cy - 16)
    below_px = sum(b - a for a, b in below)
    above_px = sum(b - a for a, b in above)
    return (above if above_px > below_px else below), (tx0, tx1)


@dataclass
class ApcRow:
    index: int                      # 0-based visible row
    cy: int
    order_text: str
    skill_text: str
    red: bool                       # red warning tint = skill level mismatch ("Does not have current skill")


def is_red_row(img: np.ndarray, cy: int) -> bool:
    """A mismatched strategy row is tinted dark red (R clearly above G and B)."""
    x0, x1 = L.APC_ROW_RED_X
    px = crop(img, (x0, cy - 16, x1, cy + 16)).reshape(-1, 3).astype(np.int32)
    if len(px) == 0:
        return False
    b, g, r = px[:, 0], px[:, 1], px[:, 2]
    red_mask = (r > 65) & (r - g > 22) & (r - b > 22)
    return float(np.mean(red_mask)) > 0.35


def read_rows(img: np.ndarray, ocr) -> List[ApcRow]:
    """Read the visible strategy rows (stops at the first empty row / '+ New Strategy')."""
    out: List[ApcRow] = []
    for i in range(MAX_ROWS):
        cy = int(round(L.APC_ROW_Y0 + i * L.APC_ROW_PITCH))
        if cy + 25 > L.APC_TABLE_BOTTOM:
            break
        red = is_red_row(img, cy)
        skill_t = _read_skill_cell(img, ocr, cy)
        if not skill_t.strip() or contains_phrase(skill_t, "New Strategy", 0.75):
            if not red:
                break
        order_t, _ = ocr.line(img, (L.APC_ORDER_X[0], cy - 20, L.APC_ORDER_X[1], cy + 20))
        if not skill_t.strip() and not re.search(r"\d", order_t) and not red:
            break
        out.append(ApcRow(i, cy, order_t.strip(), skill_t.strip(), red))
    return out


def confirm_lit(img: np.ndarray) -> bool:
    """Confirm button at the bottom right turns warm yellow when there are unsaved changes."""
    px = crop(img, L.APC_CONFIRM_RECT).reshape(-1, 3).astype(np.int32)
    return float(np.mean(px)) > 90 and float(np.median(px[:, 2] - px[:, 0])) > 55


class ApcStep:
    """Fire Control Presets for the dolls of a preset; shares GearRun's helpers (status, notes, asking)."""

    def __init__(self, gr):
        self.gr = gr
        self.fr = gr.fr
        self.ctrl = gr.ctrl
        self.ocr = gr.ocr
        self.log = gr.log
        self.dry = gr.dry

    def settled(self):
        deadline = time.time() + SETTLE
        prev = None
        while True:
            f, _ = self.ctrl.wait_for([SC.APC_SCREEN], OPEN_TIMEOUT)
            g = cv2.cvtColor(crop(f.img, L.APC_TABLE_AREA), cv2.COLOR_BGR2GRAY)
            if prev is not None and float(np.mean(np.abs(g.astype(np.int16) - prev.astype(np.int16)))) < 1.5:
                return f
            if time.time() > deadline:
                return f
            prev = g
            self.ctrl.sleep(0.2)

    # ---- opening and closing -------------------------------------------------------------------------
    def open(self, slot: int, doll: str):
        r, c = divmod(slot, 2)
        x0, y0 = L.FO_CARD_X0[c], L.FO_CARD_Y0[r]
        ax0, ay0, ax1, ay1 = L.FO_CARD_APC
        at = (x0 + (ax0 + ax1) // 2, y0 + (ay0 + ay1) // 2)
        name_rect = (x0 + L.FO_CARD_NAME[0], y0 + L.FO_CARD_NAME[1],
                     x0 + L.FO_CARD_NAME[2], y0 + L.FO_CARD_NAME[3])

        def check(img) -> Optional[str]:
            t, _ = self.ocr.line(img, name_rect)
            got = self.fr._card_doll(t)
            return None if got == doll else "card %d reads %r, not %s" % (slot + 1, t, doll)

        self.ctrl.click("fo_apc", at, why="%s's Fire Control icon" % doll, verify=check)
        f, _ = self.ctrl.wait_for([SC.APC_SCREEN], OPEN_TIMEOUT, between=[SC.PRESET])
        f = self.settled()
        head, _ = self.ocr.line(f.img, L.APC_DOLL_HEAD)
        short = doll.split(":")[-1].strip()
        if not (contains_phrase(head, short, 0.8) or contains_phrase(head, doll, 0.8)):
            raise SafetyError("Fire Control Presets shows %r, not %s" % (head, doll))
        self.log.step("read", "%s's Fire Control Presets open (%s)" % (doll, head.strip()), img=f.img)
        return f

    def close(self) -> None:
        self.ctrl.click("apc_close", why="close Fire Control Presets")
        self.ctrl.wait_for([SC.PRESET], OPEN_TIMEOUT, between=[SC.APC_SCREEN])

    # ---- loading a code & fixing red rows ------------------------------------------------------------
    def load_code(self, doll: str, code: str) -> None:
        self.ctrl.click("apc_load", why="open Share Code box for %s" % doll)
        self.ctrl.wait_for([SC.APC_CODE], OPEN_TIMEOUT, between=[SC.APC_SCREEN])
        self.ctrl.sleep(0.25)
        self.ctrl.click("apc_input", why="focus Share Code text box")
        self.ctrl.paste("apc_input", code, why="paste %s's Fire Control code" % doll)
        self.ctrl.sleep(0.3)
        f = self.ctrl.grab()
        # the input box is 310 px tall and wraps long APC codes across lines, so it is read with boxes()
        boxes = [b for b in self.ocr.boxes(f.img, L.APC_CODE_BOX) if b.text.strip()]
        shown = " ".join(b.text for b in sorted(boxes, key=lambda b: (round(b.cy / 15), b.x0)))
        if not contains_phrase(shown, "APC", 0.6):
            self.log.step("note", "Share Code box reads %r after paste" % shown, img=f.img)
            raise SafetyError("Share Code box doesn't show the pasted APC code (reads %r)" % shown)
        self.log.step("read", "Share Code pasted: %r" % shown.strip(), img=f.img)
        self.ctrl.click("apc_code_confirm", why="Confirm Share Code")
        self.ctrl.wait_for([SC.APC_SCREEN], OPEN_TIMEOUT, between=[SC.APC_CODE])
        self.ctrl.sleep(0.6)

    def fix_red_row(self, doll: str, row: ApcRow) -> bool:
        """Open the Skill dropdown on a red row (downward OR upward) and pick the same skill at her level."""
        skill_raw = row.skill_text
        want = base_skill_name(skill_raw)
        if _alpha_len(want) < 3:
            f0 = self.settled()
            skill_raw = _read_skill_cell(f0.img, self.ocr, row.cy)
            want = base_skill_name(skill_raw)
        if _alpha_len(want) < 3:
            self.gr.note("%s: red Fire Control row %d has unreadable skill %r; skipped" % (
                doll, row.index + 1, skill_raw))
            return False
        self.ctrl.click("apc_skill_cell", (L.APC_SKILL_CLICK_X, row.cy),
                        why="open skill dropdown on red row %d (%s)" % (row.index + 1, want))
        self.ctrl.sleep(0.35)
        f = self.ctrl.grab()

        best_text: Optional[str] = None
        best_py: Optional[int] = None
        best_score = 0.0
        seen_labels: List[str] = []

        # Primary: detect exact bright light-gray dropdown cards (works identically for downward & upward menus)
        cards, (tx0, tx1) = _dropdown_cards(f.img, row.cy)
        for cy0, cy1 in cards:
            title_rect = (tx0, cy0 + 2, tx1, min(cy1, cy0 + 36))
            title, _ = self.ocr.line(f.img, title_rect, scale=2)
            if _alpha_len(base_skill_name(title)) < 3:
                cboxes = [b for b in self.ocr.boxes(f.img, title_rect) if b.text.strip()]
                if cboxes:
                    title = " ".join(b.text for b in sorted(cboxes, key=lambda b: b.x0))
            title = title.strip()
            if not title or _is_subtitle(title):
                continue
            seen_labels.append(title)
            cand = base_skill_name(title)
            if _alpha_len(cand) < 3:
                continue
            sc = similar(cand, want)
            if sc > best_score:
                best_score = sc
                best_text = title
                best_py = (cy0 + cy1) // 2

        # Fallback: scan both below and above row.cy if card detection missed
        if best_text is None or best_score < 0.72:
            for d_top, d_bot in (
                (row.cy + 24, min(L.APC_TABLE_BOTTOM + 60, row.cy + 360)),
                (max(320, row.cy - 360), row.cy - 24),
            ):
                if d_bot - d_top < 30:
                    continue
                boxes = [b for b in self.ocr.boxes(f.img, (tx0, d_top, tx1, d_bot)) if b.text.strip()]
                for b in boxes:
                    if _is_subtitle(b.text):
                        continue
                    seen_labels.append(b.text.strip())
                    cand = base_skill_name(b.text)
                    if _alpha_len(cand) < 3:
                        continue
                    sc = similar(cand, want)
                    if sc > best_score:
                        best_score = sc
                        best_text = b.text.strip()
                        best_py = int(round(b.cy))

        if best_text is None or best_py is None or best_score < 0.72:
            self.log.step("note", "dropdown for %r showed: %s" % (want, seen_labels), img=f.img)
            raise SafetyError("%s: couldn't find skill %r in the red-row dropdown (saw %s)" % (
                doll, want, ", ".join(repr(x) for x in seen_labels[:6])))
        self.ctrl.click("apc_skill_pick", (L.APC_SKILL_CLICK_X, best_py),
                        why="re-pick %s at her level" % best_text)
        f = self.settled()
        if is_red_row(f.img, row.cy):
            self.log.step("note", "row %d is still red after re-picking %r" % (row.index + 1, best_text), img=f.img)
            raise SafetyError("%s: row %d stayed red after picking %r" % (doll, row.index + 1, best_text))
        self.gr.note("%s: fixed red Fire Control row %d (%s -> %s)" % (
            doll, row.index + 1, skill_raw, best_text), img=f.img)
        return True

    def set_movement(self, doll: str, want_move: str) -> bool:
        """Set the Movement Strategy dropdown to Aggressive / Balanced / Defensive if not already set."""
        if want_move not in MOVEMENT_VALID:
            return False
        f = self.settled()
        cur, _ = self.ocr.line(f.img, L.APC_MOVE_VAL)
        if similar(cur, want_move) >= 0.8 or contains_phrase(cur, want_move, 0.8):
            self.log.step("check", "%s: Movement Strategy already %s" % (doll, cur.strip()))
            return False
        self.ctrl.click("apc_move_btn", why="open Movement Strategy dropdown for %s (want %s)" % (doll, want_move))
        self.ctrl.sleep(0.35)
        f = self.ctrl.grab()
        # Read only the left text column of the dropdown so faint background 'Delete Strategies' on the
        # right edge never bleeds through the translucent menu.
        label_rect = (L.APC_MOVE_DROP[0], L.APC_MOVE_DROP[1],
                      min(L.APC_MOVE_DROP[2], L.APC_MOVE_DROP[0] + 220), L.APC_MOVE_DROP[3])
        boxes = [b for b in self.ocr.boxes(f.img, label_rect) if b.text.strip()]
        best = None
        best_score = 0.0
        for b in boxes:
            sc = similar(b.text, want_move)
            if sc > best_score:
                best_score = sc
                best = b
        if best is None or best_score < 0.75:
            self.log.step("note", "Movement Strategy dropdown showed: %s" % [b.text for b in boxes], img=f.img)
            raise SafetyError("%s: couldn't find Movement Strategy %r in dropdown (saw %s)" % (
                doll, want_move, ", ".join(repr(b.text) for b in boxes[:6])))
        px, py = int(round(best.cx)), int(round(best.cy))
        opt_x0 = max(L.APC_MOVE_DROP[0], int(best.x0) - 14)
        opt_x1 = min(L.APC_MOVE_DROP[2], max(int(best.x1) + 22, L.APC_MOVE_DROP[0] + 220))

        def check_opt(img) -> Optional[str]:
            t, _ = self.ocr.line(img, (opt_x0, py - 22, opt_x1, py + 22))
            if similar(t, want_move) >= 0.72 or contains_phrase(t, want_move, 0.75):
                return None
            return "dropdown option reads %r, not %s" % (t, want_move)

        self.ctrl.click("apc_move_pick", (px, py), why="pick Movement Strategy %s" % want_move, verify=check_opt)
        f = self.settled()
        got, _ = self.ocr.line(f.img, L.APC_MOVE_VAL)
        if similar(got, want_move) < 0.75 and not contains_phrase(got, want_move, 0.75):
            raise SafetyError("%s: Movement Strategy reads %r after picking %s" % (doll, got, want_move))
        self.gr.note("%s: Movement Strategy set to %s (was %s)" % (doll, want_move, cur.strip() or "?"), img=f.img)
        return True

    # ---- one doll ------------------------------------------------------------------------------------
    def doll(self, slot: int, doll: str, spec) -> None:
        if isinstance(spec, dict):
            code = (spec.get("code") or "").strip() or None
            want_move = (spec.get("movement") or "").strip() or None
        else:
            code = (str(spec) if spec else "").strip() or None
            want_move = None
        if not code and not want_move:
            return
        self.gr.say("%s: opening Fire Control Presets" % doll)
        f = self.open(slot, doll)
        move_s, _ = self.ocr.line(f.img, L.APC_MOVE_VAL)
        skill_s, _ = self.ocr.line(f.img, L.APC_SKILL_VAL)
        rows = read_rows(f.img, self.ocr)
        reds = [r for r in rows if r.red]
        if self.dry:
            self.gr.note("%s: Fire Control now %s / %s (%d row%s%s); would apply %s%s" % (
                doll, move_s.strip() or "?", skill_s.strip() or "?", len(rows), "" if len(rows) == 1 else "s",
                (", %d red" % len(reds)) if reds else "",
                ("code %s" % code) if code else "no code",
                (" + move %s" % want_move) if want_move else ""))
            self.close()
            return
        fixed = 0
        if code:
            self.gr.ask("Load Fire Control code %s on %s?" % (code, doll))
            self.load_code(doll, code)
            f = self.settled()
            rows = read_rows(f.img, self.ocr)
            for row in rows:
                if row.red:
                    if self.fix_red_row(doll, row):
                        fixed += 1
        moved_changed = False
        if want_move:
            moved_changed = self.set_movement(doll, want_move)
        f = self.settled()
        if confirm_lit(f.img):
            self.ctrl.click("apc_confirm", why="Confirm Fire Control preset for %s" % doll)
            deadline = time.time() + OPEN_TIMEOUT
            while time.time() < deadline:
                f = self.settled()
                if not confirm_lit(f.img):
                    break
                self.ctrl.sleep(0.3)
            self.gr.changed += 1
            parts = []
            if code:
                parts.append("code loaded (%d row%s%s)" % (
                    len(rows), "" if len(rows) == 1 else "s", (", %d red fixed" % fixed) if fixed else ""))
            if moved_changed:
                parts.append("movement %s" % want_move)
            self.gr.note("%s: Fire Control %s and confirmed" % (doll, ", ".join(parts) or "updated"), img=f.img)
        else:
            self.gr.note("%s: Fire Control already matched plan" % doll)
        self.close()