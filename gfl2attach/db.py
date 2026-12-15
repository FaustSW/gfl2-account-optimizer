"""SQLite store: pieces the app has worked on (with their known state), every batch and every roll,
pieces read by the Storeroom scanner, key scans, Growth Data imports, Extreme Calibration history,
and Storeroom resource catalog scans."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from . import engine as E
from . import stats as S

SCHEMA = """
CREATE TABLE IF NOT EXISTS pieces (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    slot TEXT NOT NULL,
    stats TEXT NOT NULL,          -- JSON list, panel order
    is_muzzle INTEGER NOT NULL,
    bases TEXT,                   -- JSON {stat: base units}
    boosts TEXT,                  -- JSON {stat: kept boost %}
    rolls_used INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'carry',
    status TEXT NOT NULL DEFAULT 'working',   -- working | done | capped
    doll TEXT,
    first_seen TEXT NOT NULL,
    updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    piece_id INTEGER NOT NULL REFERENCES pieces(id),
    time TEXT NOT NULL,
    requested INTEGER NOT NULL,
    made INTEGER NOT NULL,
    gold_before INTEGER,
    crystals_before INTEGER,
    kept_before TEXT,
    decision TEXT NOT NULL,       -- keep | restore
    kept_rank INTEGER,
    kept_after TEXT,
    reason TEXT,
    run_dir TEXT
);
CREATE TABLE IF NOT EXISTS rolls (
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    rank INTEGER NOT NULL,
    total INTEGER NOT NULL,
    stat TEXT NOT NULL,
    kept INTEGER NOT NULL,
    new INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS store_pieces (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    slot TEXT NOT NULL,
    stats TEXT NOT NULL,          -- JSON [[stat, shown units], ...]
    equipped_by TEXT,
    page_pos TEXT,                -- where it was in the grid when scanned
    scanned TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL,
    finished TEXT,
    own INTEGER,                  -- the game's "Own N" with the filter on
    filter TEXT,
    sort TEXT,
    pieces INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',   -- running | complete | partial | stopped | mismatch
    note TEXT
);
CREATE TABLE IF NOT EXISTS scan_pieces (
    scan_id INTEGER NOT NULL REFERENCES scans(id),
    pos INTEGER NOT NULL,         -- 1 = first in the list (newest with the game's default order)
    row INTEGER NOT NULL,
    col INTEGER NOT NULL,
    name TEXT NOT NULL,
    slot TEXT NOT NULL,
    weapon TEXT,
    set_name TEXT,                -- NULL on muzzles
    stats TEXT NOT NULL,          -- JSON [[stat, shown, base, boost], ...] in panel order
    calibrated INTEGER NOT NULL,
    total INTEGER,                -- sum of kept boosts (%), when calibrated
    equipped_by TEXT,
    locked INTEGER,
    unsure TEXT,                  -- JSON list of stats whose base the bar couldn't pin
    notes TEXT,
    PRIMARY KEY (scan_id, pos)
);
CREATE TABLE IF NOT EXISTS piece_links (
    piece_id INTEGER NOT NULL REFERENCES pieces(id),   -- a piece the app calibrated ...
    scan_id INTEGER NOT NULL REFERENCES scans(id),     -- ... is the piece this scan read at this place
    pos INTEGER NOT NULL,
    linked TEXT NOT NULL,
    PRIMARY KEY (piece_id, scan_id, pos)
);
CREATE TABLE IF NOT EXISTS key_scans (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL,
    finished TEXT,
    sort TEXT,
    counts TEXT,                  -- JSON {section kind: the header's Own N}
    keys INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',   -- running | complete | partial | stopped | mismatch
    note TEXT
);
CREATE TABLE IF NOT EXISTS keys (
    scan_id INTEGER NOT NULL REFERENCES key_scans(id),
    pos INTEGER NOT NULL,         -- 1 = first key in the list (Attribute section first)
    section TEXT NOT NULL,        -- "Universal Key: Attribute" / "Universal Key: Skill" / "Affinity Key"
    row INTEGER NOT NULL,         -- row and column inside its section
    col INTEGER NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    stats TEXT NOT NULL,          -- JSON [[stat or "Unknown", value (tenths of %), color, base, unlocked 0/1], ...]
    doll TEXT,                    -- whose key it is (skill and affinity keys)
    skill_text TEXT,
    topologized INTEGER,
    equipped_by TEXT,
    locked INTEGER,
    notes TEXT,
    PRIMARY KEY (scan_id, pos)
);
CREATE TABLE IF NOT EXISTS key_evolutions (   -- every Build the app made on a key's Evolution screen
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    scan_id INTEGER NOT NULL,     -- the key scan whose record was updated
    pos INTEGER NOT NULL,
    name TEXT NOT NULL,
    before TEXT NOT NULL,         -- JSON stats before
    after TEXT NOT NULL,          -- JSON stats after
    gold INTEGER,
    note TEXT
);
CREATE TABLE IF NOT EXISTS gd_imports (       -- Growth Data: one row per imported inventory.json
    id INTEGER PRIMARY KEY,
    imported TEXT NOT NULL,
    source TEXT,                  -- the file's path
    file_time TEXT,               -- the file's modified time
    pieces INTEGER NOT NULL DEFAULT 0,
    problems TEXT                 -- JSON list
);
CREATE TABLE IF NOT EXISTS gd_pieces (
    import_id INTEGER NOT NULL REFERENCES gd_imports(id),
    idx INTEGER NOT NULL,         -- 1 = first piece in the file
    type TEXT NOT NULL,
    rarity TEXT NOT NULL,
    main TEXT NOT NULL,
    main_level INTEGER NOT NULL,
    aux TEXT NOT NULL,            -- JSON [[effect, level], ...]
    equipped TEXT,
    total_level INTEGER,
    problems TEXT,                -- JSON list
    PRIMARY KEY (import_id, idx)
);
CREATE TABLE IF NOT EXISTS extreme_calibrations (   -- every Extreme Calibration committed by the app
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    scan_id INTEGER,
    pos INTEGER,
    name TEXT NOT NULL,
    slot TEXT NOT NULL,
    before_bases TEXT,            -- JSON {stat: base units}
    before_boosts TEXT,           -- JSON {stat: kept boost %}
    after_bases TEXT,             -- JSON {stat: base units}
    after_boosts TEXT,            -- JSON {stat: kept boost %}
    chips INTEGER,
    gold INTEGER,
    run_dir TEXT
);
CREATE TABLE IF NOT EXISTS catalog_scans (
    id INTEGER PRIMARY KEY,
    started TEXT NOT NULL,
    finished TEXT,
    tabs TEXT,                    -- JSON list of scanned tab numbers
    items INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    note TEXT
);
CREATE TABLE IF NOT EXISTS catalog_items (
    scan_id INTEGER NOT NULL REFERENCES catalog_scans(id),
    tab_num INTEGER NOT NULL,
    tab_name TEXT NOT NULL,
    section TEXT NOT NULL,
    pos INTEGER NOT NULL,
    row INTEGER NOT NULL,
    col INTEGER NOT NULL,
    name TEXT NOT NULL,
    stock INTEGER,
    rarity TEXT,
    subtype TEXT,
    level TEXT,
    equipped_by TEXT,
    description TEXT,
    notes TEXT,
    PRIMARY KEY (scan_id, tab_num, pos)
);
"""


def panel_record(panel) -> dict:
    """What the database keeps of a storeroom.StorePanel (the fields of a scan_pieces row)."""
    return dict(name=panel.name, slot=panel.slot, weapon=panel.weapon, set_name=panel.set_name,
                stats=[[r.stat, r.shown, r.base, r.boost] for r in panel.rows],
                calibrated=1 if panel.calibrated else 0,
                total=sum(panel.boosts.values()) if panel.calibrated and panel.boosts else None,
                equipped_by=panel.equipped_by, locked=None if panel.locked is None else int(panel.locked),
                unsure=list(panel.unsure), notes="; ".join(panel.notes) or None)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Db:
    def __init__(self, path: str):
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.revision = 0                         # bumped on every commit so planner caches never serve stale rows
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        with self._lock:
            self.con.executescript(SCHEMA)
            self.con.commit()

    def _commit(self) -> None:
        self.con.commit()
        self.revision += 1

    def close(self) -> None:
        with self._lock:
            self.con.close()

    # -- pieces ----------------------------------------------------------------------------------
    def find_piece(self, name: str, slot: str, stats: Sequence[str], values: Mapping[str, int],
                   place: Optional[Tuple[int, int]] = None) -> Optional[dict]:
        """The piece whose stored state reproduces exactly the values on screen, or None.

        `place` = (scan id, position) when the app found the piece in the Storeroom itself: a record linked to
        that place wins, and a record linked to another place of the same scan (a look-alike piece with the
        same values) is never taken for it."""
        with self._lock:
            rows = self.con.execute(
                "SELECT * FROM pieces WHERE name=? AND slot=? AND stats=? ORDER BY updated DESC, id DESC",
                (name, slot, json.dumps(list(stats)))).fetchall()
        hits = []
        for r in rows:
            if not r["bases"] or not r["boosts"]:
                continue
            bases, boosts = json.loads(r["bases"]), json.loads(r["boosts"])
            try:
                if E.expected_panel(bases, boosts) == dict(values):
                    hits.append(dict(r))
            except (KeyError, TypeError):
                continue
        if place is not None and hits:
            with self._lock:
                links = self.con.execute("SELECT piece_id, pos FROM piece_links WHERE scan_id=?",
                                         (int(place[0]),)).fetchall()
            here = {int(r["piece_id"]) for r in links if int(r["pos"]) == int(place[1])}
            elsewhere = {int(r["piece_id"]) for r in links if int(r["pos"]) != int(place[1])} - here
            mine = [h for h in hits if int(h["id"]) in here]
            if mine:
                return mine[0]
            hits = [h for h in hits if int(h["id"]) not in elsewhere]
        return hits[0] if hits else None

    def save_piece(self, piece_id: Optional[int], name: str, slot: str, stats: Sequence[str], is_muzzle: bool,
                   bases: Optional[Mapping[str, int]], boosts: Optional[Mapping[str, int]], rolls_used: int,
                   status: str, mode: str = E.MODE_CARRY, doll: Optional[str] = None) -> int:
        now = _now()
        b = json.dumps(dict(bases)) if bases is not None else None
        k = json.dumps(dict(boosts)) if boosts is not None else None
        with self._lock:
            if piece_id is None:
                cur = self.con.execute(
                    "INSERT INTO pieces(name, slot, stats, is_muzzle, bases, boosts, rolls_used, mode, status, doll,"
                    " first_seen, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (name, slot, json.dumps(list(stats)), int(is_muzzle), b, k, rolls_used, mode, status, doll, now, now))
                piece_id = int(cur.lastrowid)
            else:
                self.con.execute(
                    "UPDATE pieces SET bases=?, boosts=?, rolls_used=?, status=?, mode=?, updated=? WHERE id=?",
                    (b, k, rolls_used, status, mode, now, piece_id))
            self._commit()
        return piece_id

    def pieces(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute("SELECT * FROM pieces ORDER BY updated DESC").fetchall()]

    def link_piece(self, piece_id: int, scan_id: int, pos: int) -> None:
        """Note that the app's piece record `piece_id` is the piece scan `scan_id` read at `pos` (the app found
        it there itself and calibrated it), so the planner updates exactly that piece."""
        with self._lock:
            self.con.execute("INSERT OR REPLACE INTO piece_links(piece_id, scan_id, pos, linked) VALUES(?,?,?,?)",
                             (int(piece_id), int(scan_id), int(pos), _now()))
            self._commit()

    def linked_pieces(self, scan_id: int) -> Dict[int, dict]:
        """Place in scan `scan_id` -> the app's record of that piece (its latest link), for pieces the app
        calibrated after finding them in the Storeroom."""
        with self._lock:
            rows = self.con.execute(
                "SELECT l.pos AS link_pos, l.linked AS link_time, p.* FROM piece_links l JOIN pieces p "
                "ON p.id = l.piece_id WHERE l.scan_id = ? ORDER BY l.linked, p.updated, p.id",
                (int(scan_id),)).fetchall()
        out: Dict[int, dict] = {}
        for r in rows:
            out[int(r["link_pos"])] = dict(r)
        return out

    def links(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute(
                "SELECT * FROM piece_links ORDER BY linked, piece_id").fetchall()]

    # -- batches ---------------------------------------------------------------------------------
    def add_batch(self, piece_id: int, requested: int, entries: Sequence[E.Entry], gold_before: Optional[int],
                  crystals_before: Optional[int], kept_before: Mapping[str, int], decision: E.Decision,
                  kept_after: Mapping[str, int], run_dir: str) -> int:
        with self._lock:
            cur = self.con.execute(
                "INSERT INTO batches(piece_id, time, requested, made, gold_before, crystals_before, kept_before,"
                " decision, kept_rank, kept_after, reason, run_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (piece_id, _now(), requested, len(entries), gold_before, crystals_before, json.dumps(dict(kept_before)),
                 "keep" if decision.keep is not None else "restore",
                 decision.keep.rank if decision.keep is not None else None,
                 json.dumps(dict(kept_after)), decision.reason, run_dir))
            bid = int(cur.lastrowid)
            for e in entries:
                for s, v in e.new.items():
                    self.con.execute("INSERT INTO rolls(batch_id, rank, total, stat, kept, new) VALUES(?,?,?,?,?,?)",
                                     (bid, e.rank, e.total_shown, s, e.kept[s], v))
            self._commit()
        return bid

    def roll_counts(self) -> Dict[int, int]:
        """How often each boost value was rolled, over every stat of every logged roll (odds check)."""
        with self._lock:
            rows = self.con.execute("SELECT new, COUNT(*) AS n FROM rolls GROUP BY new").fetchall()
        return {int(r["new"]): int(r["n"]) for r in rows}

    # -- scanner ---------------------------------------------------------------------------------
    def add_store_piece(self, name: str, slot: str, stats: Sequence, equipped_by: Optional[str],
                        page_pos: str) -> int:
        with self._lock:
            cur = self.con.execute(
                "INSERT INTO store_pieces(name, slot, stats, equipped_by, page_pos, scanned) VALUES(?,?,?,?,?,?)",
                (name, slot, json.dumps([list(x) for x in stats]), equipped_by, page_pos, _now()))
            self._commit()
            return int(cur.lastrowid)

    def has_store_piece(self, name: str, slot: str, stats: Sequence, equipped_by: Optional[str]) -> bool:
        """An identical piece is already recorded (same name, slot, stat values and owner)."""
        with self._lock:
            row = self.con.execute(
                "SELECT 1 FROM store_pieces WHERE name=? AND slot=? AND stats=? AND IFNULL(equipped_by,'')=?",
                (name, slot, json.dumps([list(x) for x in stats]), equipped_by or "")).fetchone()
        return row is not None

    def store_pieces(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute("SELECT * FROM store_pieces ORDER BY id").fetchall()]

    # -- full Storeroom scans ----------------------------------------------------------------------
    def start_scan(self, own: Optional[int], filter_text: str, sort_text: str) -> int:
        with self._lock:
            cur = self.con.execute("INSERT INTO scans(started, own, filter, sort) VALUES(?,?,?,?)",
                                   (_now(), own, filter_text, sort_text))
            self._commit()
            return int(cur.lastrowid)

    def add_scan_piece(self, scan_id: int, pos: int, row: int, col: int, panel) -> None:
        """`panel` is a storeroom.StorePanel read without problems."""
        self.add_scan_record(scan_id, pos, row, col, panel_record(panel))

    def add_scan_record(self, scan_id: int, pos: int, row: int, col: int, rec: dict) -> None:
        """`rec` has the fields of panel_record (or of a scan_pieces row, when a continued scan carries a
        piece over from the scan it continues)."""
        with self._lock:
            self.con.execute(
                "INSERT INTO scan_pieces(scan_id, pos, row, col, name, slot, weapon, set_name, stats, calibrated, "
                "total, equipped_by, locked, unsure, notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scan_id, pos, row, col, rec["name"], rec["slot"], rec["weapon"], rec["set_name"],
                 json.dumps(rec["stats"]), 1 if rec["calibrated"] else 0, rec["total"], rec["equipped_by"],
                 rec["locked"], json.dumps(rec["unsure"] or []), rec["notes"]))
            self.con.execute("UPDATE scans SET pieces = pieces + 1 WHERE id = ?", (scan_id,))
            self._commit()

    def add_whole_scan(self, own: int, filter_text: str, sort_text: str, records: Sequence[dict], status: str,
                       note: str) -> int:
        """Save a scan and all its pieces in one transaction (quick re-scan and new-only scan): `records` are
        the pieces at places 1, 2, ... (fields of panel_record). Nothing is saved if anything fails."""
        with self._lock:
            try:
                cur = self.con.execute(
                    "INSERT INTO scans(started, finished, own, filter, sort, pieces, status, note) "
                    "VALUES(?,?,?,?,?,?,?,?)", (_now(), _now(), own, filter_text, sort_text, len(records), status, note))
                sid = int(cur.lastrowid)
                for i, rec in enumerate(records):
                    self.con.execute(
                        "INSERT INTO scan_pieces(scan_id, pos, row, col, name, slot, weapon, set_name, stats, "
                        "calibrated, total, equipped_by, locked, unsure, notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, i + 1, i // 9 + 1, i % 9 + 1, rec["name"], rec["slot"], rec["weapon"], rec["set_name"],
                         json.dumps(rec["stats"]), 1 if rec["calibrated"] else 0, rec["total"], rec["equipped_by"],
                         rec["locked"], json.dumps(rec["unsure"] or []), rec["notes"]))
                self._commit()
                return sid
            except Exception:
                self.con.rollback()
                raise

    def finish_scan(self, scan_id: int, status: str, note: str) -> None:
        with self._lock:
            self.con.execute("UPDATE scans SET finished = ?, status = ?, note = ? WHERE id = ?",
                             (_now(), status, note, scan_id))
            self._commit()

    def scans(self) -> List[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute("SELECT * FROM scans ORDER BY id").fetchall()]

    def latest_scan(self, complete_only: bool = False) -> Optional[dict]:
        q = "SELECT * FROM scans %s ORDER BY id DESC LIMIT 1" % ("WHERE status = 'complete'" if complete_only else "")
        with self._lock:
            row = self.con.execute(q).fetchone()
        return dict(row) if row is not None else None

    def scan(self, scan_id: int) -> Optional[dict]:
        with self._lock:
            row = self.con.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone()
        return dict(row) if row is not None else None

    def latest_scan_with_pieces(self) -> Optional[dict]:
        """The newest scan that saved any pieces (the planner's source; a continued scan carries the earlier
        pieces over, so this is normally the fullest one too)."""
        with self._lock:
            row = self.con.execute("SELECT * FROM scans WHERE pieces > 0 ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row is not None else None

    def resumable_scan(self) -> Optional[dict]:
        """The scan a new one can continue: the latest scan that read anything, if it didn't finish (stopped,
        partial, or still 'running' because the app was closed). A scan that found the list changed under it
        ('mismatch') or a complete one is not continued."""
        with self._lock:
            row = self.con.execute("SELECT * FROM scans WHERE pieces > 0 ORDER BY id DESC LIMIT 1").fetchone()
        if row is None or row["status"] not in ("running", "stopped", "partial") or row["own"] is None:
            return None
        return dict(row)

    # -- key scans (keyscan.py) --------------------------------------------------------------------
    def start_key_scan(self, sort_text: str) -> int:
        with self._lock:
            cur = self.con.execute("INSERT INTO key_scans(started, sort) VALUES(?,?)", (_now(), sort_text))
            self._commit()
            return int(cur.lastrowid)

    def add_key(self, scan_id: int, pos: int, section: str, row: int, col: int, rec: dict) -> None:
        """`rec` is keys.record(panel)."""
        with self._lock:
            self.con.execute(
                "INSERT INTO keys(scan_id, pos, section, row, col, name, kind, stats, doll, skill_text, topologized, "
                "equipped_by, locked, notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scan_id, pos, section, row, col, rec["name"], rec["kind"], json.dumps(rec["stats"]), rec["doll"],
                 rec["skill_text"], rec["topologized"], rec["equipped_by"], rec["locked"], rec["notes"]))
            self.con.execute("UPDATE key_scans SET keys = keys + 1 WHERE id = ?", (scan_id,))
            self._commit()

    def finish_key_scan(self, scan_id: int, status: str, note: str, counts: Mapping[str, int]) -> None:
        with self._lock:
            self.con.execute("UPDATE key_scans SET finished = ?, status = ?, note = ?, counts = ? WHERE id = ?",
                             (_now(), status, note, json.dumps(dict(counts)), scan_id))
            self._commit()

    def latest_key_scan(self, complete_only: bool = False) -> Optional[dict]:
        q = "SELECT * FROM key_scans WHERE keys > 0 %s ORDER BY id DESC LIMIT 1" % (
            "AND status = 'complete'" if complete_only else "")
        with self._lock:
            row = self.con.execute(q).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["counts"] = json.loads(d["counts"]) if d["counts"] else {}
        return d

    def keys(self, scan_id: int) -> List[dict]:
        with self._lock:
            rows = self.con.execute("SELECT * FROM keys WHERE scan_id = ? ORDER BY pos", (scan_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["stats"] = json.loads(d["stats"])
            out.append(d)
        return out

    def update_key_stats(self, scan_id: int, pos: int, stats: Sequence) -> None:
        """A key the app evolved: its record in the key scan gets the new values (the plan reads them)."""
        with self._lock:
            self.con.execute("UPDATE keys SET stats = ? WHERE scan_id = ? AND pos = ?",
                             (json.dumps(list(stats)), scan_id, pos))
            self._commit()

    def add_key_evolution(self, scan_id: int, pos: int, name: str, before: Sequence, after: Sequence,
                          gold: Optional[int], note: str) -> None:
        with self._lock:
            self.con.execute("INSERT INTO key_evolutions(at, scan_id, pos, name, before, after, gold, note) "
                             "VALUES(?,?,?,?,?,?,?,?)", (_now(), scan_id, pos, name, json.dumps(list(before)),
                                                         json.dumps(list(after)), gold, note))
            self._commit()

    def key_evolutions(self) -> List[dict]:
        with self._lock:
            rows = self.con.execute("SELECT * FROM key_evolutions ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    # ---- Growth Data ----------------------------------------------------------------------------------
    def add_growth_import(self, source: str, file_time: str, records: Sequence[dict], problems: Sequence[str]) -> int:
        """Saves one imported inventory (records = growth.piece_record(p)) in one transaction."""
        with self._lock:
            cur = self.con.execute("INSERT INTO gd_imports(imported, source, file_time, pieces, problems) "
                                   "VALUES(?,?,?,?,?)", (_now(), source, file_time, len(records),
                                                         json.dumps(list(problems))))
            iid = int(cur.lastrowid)
            self.con.executemany(
                "INSERT INTO gd_pieces(import_id, idx, type, rarity, main, main_level, aux, equipped, total_level, "
                "problems) VALUES(?,?,?,?,?,?,?,?,?,?)",
                [(iid, r["idx"], r["type"], r["rarity"], r["main"], r["main_level"], json.dumps(r["aux"]),
                  r["equipped"], r["total_level"], json.dumps(r["problems"])) for r in records])
            self._commit()
            return iid

    def latest_growth_import(self) -> Optional[dict]:
        with self._lock:
            row = self.con.execute("SELECT * FROM gd_imports ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        d = dict(row)
        d["problems"] = json.loads(d["problems"]) if d["problems"] else []
        return d

    def growth_pieces(self, import_id: int) -> List[dict]:
        with self._lock:
            rows = self.con.execute("SELECT * FROM gd_pieces WHERE import_id = ? ORDER BY idx", (import_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["aux"] = json.loads(d["aux"])
            d["problems"] = json.loads(d["problems"]) if d["problems"] else []
            out.append(d)
        return out

    def scan_pieces(self, scan_id: int) -> List[dict]:
        with self._lock:
            rows = self.con.execute("SELECT * FROM scan_pieces WHERE scan_id = ? ORDER BY pos", (scan_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["stats"] = json.loads(d["stats"])
            d["unsure"] = json.loads(d["unsure"]) if d["unsure"] else []
            out.append(d)
        return out

    # -- Extreme Calibration log -------------------------------------------------------------------
    def add_extreme_calibration(self, scan_id: Optional[int], pos: Optional[int], name: str, slot: str,
                                before_bases: Mapping[str, int], before_boosts: Mapping[str, int],
                                after_bases: Mapping[str, int], after_boosts: Mapping[str, int],
                                chips: int, gold: int, run_dir: str) -> int:
        with self._lock:
            cur = self.con.execute(
                "INSERT INTO extreme_calibrations(at, scan_id, pos, name, slot, before_bases, before_boosts, "
                "after_bases, after_boosts, chips, gold, run_dir) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (_now(), scan_id, pos, name, slot, json.dumps(dict(before_bases)), json.dumps(dict(before_boosts)),
                 json.dumps(dict(after_bases)), json.dumps(dict(after_boosts)), int(chips), int(gold), run_dir))
            self._commit()
            return int(cur.lastrowid)

    def extreme_calibrations(self) -> List[dict]:
        with self._lock:
            rows = self.con.execute("SELECT * FROM extreme_calibrations ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    # -- Storeroom catalog scans (catalog.py) ------------------------------------------------------
    def start_catalog_scan(self, tabs: Sequence[int]) -> int:
        with self._lock:
            cur = self.con.execute("INSERT INTO catalog_scans(started, tabs) VALUES(?,?)",
                                   (_now(), json.dumps([int(t) for t in tabs])))
            self._commit()
            return int(cur.lastrowid)

    def add_catalog_item(self, scan_id: int, tab_num: int, tab_name: str, section: str, pos: int,
                         row: int, col: int, rec: dict) -> None:
        with self._lock:
            self.con.execute(
                "INSERT OR REPLACE INTO catalog_items(scan_id, tab_num, tab_name, section, pos, row, col, "
                "name, stock, rarity, subtype, level, equipped_by, description, notes) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scan_id, int(tab_num), tab_name, section, int(pos), int(row), int(col),
                 rec.get("name") or "", rec.get("stock"), rec.get("rarity"), rec.get("subtype"),
                 rec.get("level"), rec.get("equipped_by"), rec.get("description") or "", rec.get("notes")))
            self.con.execute("UPDATE catalog_scans SET items = (SELECT COUNT(*) FROM catalog_items WHERE scan_id = ?) "
                             "WHERE id = ?", (scan_id, scan_id))
            self._commit()

    def finish_catalog_scan(self, scan_id: int, status: str, note: str) -> None:
        with self._lock:
            self.con.execute("UPDATE catalog_scans SET finished = ?, status = ?, note = ? WHERE id = ?",
                             (_now(), status, note, scan_id))
            self._commit()

    def latest_catalog_scan(self) -> Optional[dict]:
        with self._lock:
            row = self.con.execute("SELECT * FROM catalog_scans WHERE items > 0 ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        d = dict(row)
        d["tabs"] = json.loads(d["tabs"]) if d["tabs"] else []
        return d

    def catalog_items(self, scan_id: int) -> List[dict]:
        with self._lock:
            rows = self.con.execute(
                "SELECT * FROM catalog_items WHERE scan_id = ? ORDER BY tab_num, pos", (scan_id,)).fetchall()
        return [dict(r) for r in rows]

    def latest_catalog_items_by_tab(self) -> Dict[int, List[dict]]:
        """For partial single-tab catalog scans: returns the newest saved items for every previously scanned tab."""
        with self._lock:
            tab_rows = self.con.execute(
                "SELECT tab_num, MAX(scan_id) AS sid FROM catalog_items GROUP BY tab_num ORDER BY tab_num"
            ).fetchall()
            out: Dict[int, List[dict]] = {}
            for tr in tab_rows:
                tnum, sid = int(tr["tab_num"]), int(tr["sid"])
                rows = self.con.execute(
                    "SELECT * FROM catalog_items WHERE scan_id = ? AND tab_num = ? ORDER BY pos", (sid, tnum)
                ).fetchall()
                out[tnum] = [dict(r) for r in rows]
        return out

    # -- maintenance / compaction ------------------------------------------------------------------
    def compact(self) -> dict:
        """Prune older duplicate attachment, key, Growth Data and catalog scans, then VACUUM the file.

        Preserves 100% of current state and history:
        - Keeps the newest attachment scan (first baking any newer app calibrations/Extreme upgrades
          from carried-over scan chains directly into its rows and re-linking piece_links),
        - Keeps the newest key scan,
        - Keeps the newest Growth Data import,
        - Keeps the newest saved data for EVERY Storeroom catalog tab (even across partial scans),
        - Keeps all calibrated pieces, roll history, Extreme Calibration logs, and Key Evolution logs.
        """
        carried_re = re.compile(r"carried over from scan #(\d+)")
        before_bytes = os.path.getsize(self.path) if os.path.exists(self.path) else 0
        removed = {
            "scans": 0, "scan_pieces": 0,
            "key_scans": 0, "keys": 0,
            "gd_imports": 0, "gd_pieces": 0,
            "catalog_scans": 0, "catalog_items": 0,
            "baked_updates": 0,
        }

        with self._lock:
            # 1. Attachment scans: bake any carried-over app calibrations into the latest scan first
            keep_scan = self.con.execute(
                "SELECT id, started, own FROM scans WHERE pieces > 0 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if keep_scan is not None:
                keep_sid = int(keep_scan["id"])
                scan_meta = {
                    int(r["id"]): {"started": r["started"] or "", "own": r["own"]}
                    for r in self.con.execute("SELECT id, started, own FROM scans").fetchall()
                }
                memo: Dict[int, Dict[int, List[Tuple[int, int]]]] = {}

                def walk_places(sc_id: int, depth: int = 0) -> Dict[int, List[Tuple[int, int]]]:
                    if sc_id in memo:
                        return memo[sc_id]
                    out_p: Dict[int, List[Tuple[int, int]]] = {}
                    rows_p = self.con.execute(
                        "SELECT pos, notes FROM scan_pieces WHERE scan_id = ?", (sc_id,)
                    ).fetchall()
                    for rp in rows_p:
                        pos_i = int(rp["pos"])
                        chain = [(sc_id, pos_i)]
                        m = carried_re.search(rp["notes"] or "")
                        src_id = int(m.group(1)) if m else None
                        if src_id is not None and src_id < sc_id and src_id in scan_meta and depth < 50:
                            q = pos_i - ((scan_meta[sc_id]["own"] or 0) - (scan_meta[src_id]["own"] or 0))
                            chain += walk_places(src_id, depth + 1).get(q) or [(src_id, q)]
                        out_p[pos_i] = chain
                    memo[sc_id] = out_p
                    return out_p

                places = walk_places(keep_sid)
                place_to_latest: Dict[Tuple[int, int], int] = {}
                read_at: Dict[int, str] = {}
                for pos_i, chain in places.items():
                    read_at[pos_i] = scan_meta.get(chain[-1][0], {}).get("started") or ""
                    for pl in chain:
                        place_to_latest[pl] = pos_i

                cur_rows = {
                    int(r["pos"]): dict(r)
                    for r in self.con.execute("SELECT * FROM scan_pieces WHERE scan_id = ?", (keep_sid,)).fetchall()
                }
                parsed_stats: Dict[int, list] = {p: json.loads(r["stats"]) for p, r in cur_rows.items()}
                parsed_unsure: Dict[int, set] = {
                    p: set(json.loads(r["unsure"]) if r["unsure"] else []) for p, r in cur_rows.items()
                }

                # Re-point piece_links from older scans onto keep_sid so history & roll counts stay linked
                linked_by_piece: Dict[int, Dict[int, str]] = {}
                for ln in self.con.execute("SELECT piece_id, scan_id, pos, linked FROM piece_links").fetchall():
                    pid = int(ln["piece_id"])
                    mapped = place_to_latest.get((int(ln["scan_id"]), int(ln["pos"])))
                    if mapped is not None:
                        linked_by_piece.setdefault(pid, {})[mapped] = ln["linked"]
                        if int(ln["scan_id"]) != keep_sid:
                            self.con.execute(
                                "INSERT OR REPLACE INTO piece_links(piece_id, scan_id, pos, linked) VALUES(?,?,?,?)",
                                (pid, keep_sid, mapped, ln["linked"]),
                            )

                dirty_pos: set = set()
                app_pieces = self.con.execute("SELECT * FROM pieces ORDER BY updated ASC, id ASC").fetchall()
                for rec in app_pieces:
                    if not rec["bases"] or not rec["boosts"]:
                        continue
                    bases = json.loads(rec["bases"])
                    boosts = json.loads(rec["boosts"])
                    stats_list = json.loads(rec["stats"])
                    if set(bases) != set(stats_list) or set(boosts) != set(stats_list):
                        continue
                    pid = int(rec["id"])
                    via = [
                        pos_i for pos_i in linked_by_piece.get(pid, {})
                        if pos_i in cur_rows
                        and cur_rows[pos_i]["name"] == rec["name"]
                        and cur_rows[pos_i]["slot"] == rec["slot"]
                        and [x[0] for x in parsed_stats[pos_i]] == list(stats_list)
                    ]
                    if len(via) == 1:
                        hits = via
                    else:
                        hits = [
                            pos_i for pos_i, r in cur_rows.items()
                            if r["name"] == rec["name"] and r["slot"] == rec["slot"]
                            and [x[0] for x in parsed_stats[pos_i]] == list(stats_list)
                            and all(
                                x[2] == bases.get(x[0])
                                for x in parsed_stats[pos_i] if x[0] not in parsed_unsure[pos_i]
                            )
                        ]
                    if len(hits) != 1:
                        continue
                    pos_i = hits[0]
                    row = cur_rows[pos_i]
                    if (rec["updated"] or "") > (read_at.get(pos_i) or ""):
                        parsed_stats[pos_i] = [
                            [s, S.shown_value(bases[s], boosts[s]), bases[s], boosts[s]] for s in stats_list
                        ]
                        row["calibrated"] = 1
                        row["total"] = sum(int(boosts[s]) for s in stats_list)
                        if rec["status"] == "extreme":
                            notes = [n for n in (row["notes"] or "").split("; ") if n and n != "Extreme calibrated"]
                            notes.insert(0, "Extreme calibrated")
                            row["notes"] = "; ".join(notes)
                        dirty_pos.add(pos_i)
                        removed["baked_updates"] += 1
                        self.con.execute(
                            "INSERT OR REPLACE INTO piece_links(piece_id, scan_id, pos, linked) VALUES(?,?,?,?)",
                            (pid, keep_sid, pos_i, rec["updated"] or _now()),
                        )
                    elif rec["status"] == "extreme" and row["calibrated"]:
                        if all(x[2] is None or x[2] >= bases[x[0]] for x in parsed_stats[pos_i]):
                            if "Extreme calibrated" not in (row["notes"] or ""):
                                notes = [n for n in (row["notes"] or "").split("; ") if n]
                                notes.insert(0, "Extreme calibrated")
                                row["notes"] = "; ".join(notes)
                                dirty_pos.add(pos_i)

                # Strip carried-over pointers to soon-to-be-deleted scans and save baked updates
                for pos_i, row in cur_rows.items():
                    old_notes = row["notes"] or ""
                    if carried_re.search(old_notes):
                        cleaned = [n for n in old_notes.split("; ") if n and not carried_re.search(n)]
                        row["notes"] = "; ".join(cleaned) or None
                        dirty_pos.add(pos_i)
                for pos_i in dirty_pos:
                    row = cur_rows[pos_i]
                    self.con.execute(
                        "UPDATE scan_pieces SET stats=?, calibrated=?, total=?, notes=? WHERE scan_id=? AND pos=?",
                        (json.dumps(parsed_stats[pos_i]), int(row["calibrated"]), row["total"],
                         row["notes"], keep_sid, pos_i),
                    )

                self.con.execute("DELETE FROM piece_links WHERE scan_id != ?", (keep_sid,))
                removed["scan_pieces"] = self.con.execute(
                    "DELETE FROM scan_pieces WHERE scan_id != ?", (keep_sid,)
                ).rowcount
                removed["scans"] = self.con.execute(
                    "DELETE FROM scans WHERE id != ?", (keep_sid,)
                ).rowcount
            else:
                removed["scans"] = self.con.execute("DELETE FROM scans WHERE pieces = 0").rowcount

            # 2. Key scans: keep latest key scan with keys
            keep_key = self.con.execute(
                "SELECT id FROM key_scans WHERE keys > 0 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if keep_key is not None:
                ksid = int(keep_key["id"])
                removed["keys"] = self.con.execute("DELETE FROM keys WHERE scan_id != ?", (ksid,)).rowcount
                removed["key_scans"] = self.con.execute("DELETE FROM key_scans WHERE id != ?", (ksid,)).rowcount
            else:
                removed["key_scans"] = self.con.execute("DELETE FROM key_scans WHERE keys = 0").rowcount

            # 3. Growth Data imports: keep latest import
            keep_gd = self.con.execute("SELECT id FROM gd_imports ORDER BY id DESC LIMIT 1").fetchone()
            if keep_gd is not None:
                gid = int(keep_gd["id"])
                removed["gd_pieces"] = self.con.execute(
                    "DELETE FROM gd_pieces WHERE import_id != ?", (gid,)
                ).rowcount
                removed["gd_imports"] = self.con.execute(
                    "DELETE FROM gd_imports WHERE id != ?", (gid,)
                ).rowcount

            # 4. Storeroom catalog: keep the newest scan_id per tab_num (preserves partial single-tab scans)
            cat_tabs = self.con.execute(
                "SELECT tab_num, MAX(scan_id) AS sid FROM catalog_items GROUP BY tab_num"
            ).fetchall()
            if cat_tabs:
                keep_pairs = [(int(r["tab_num"]), int(r["sid"])) for r in cat_tabs]
                for tnum, sid in keep_pairs:
                    removed["catalog_items"] += self.con.execute(
                        "DELETE FROM catalog_items WHERE tab_num = ? AND scan_id != ?", (tnum, sid)
                    ).rowcount
                keep_csids = sorted({sid for _, sid in keep_pairs})
                ph = ",".join("?" for _ in keep_csids)
                removed["catalog_scans"] = self.con.execute(
                    "DELETE FROM catalog_scans WHERE id NOT IN (%s)" % ph, keep_csids
                ).rowcount
            else:
                removed["catalog_scans"] = self.con.execute("DELETE FROM catalog_scans WHERE items = 0").rowcount

            self._commit()
            # Reclaim freed pages on disk (VACUUM must run outside an active transaction)
            if self.con.in_transaction:
                self.con.commit()
            self.con.execute("VACUUM")
            self.revision += 1

        after_bytes = os.path.getsize(self.path) if os.path.exists(self.path) else 0
        removed["before_bytes"] = before_bytes
        removed["after_bytes"] = after_bytes
        return removed