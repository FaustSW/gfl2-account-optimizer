"""The app window: Run, Log, Attachments, Keys, Planner, Upgrade queue and Growth Data tabs.

Runs happen in a worker thread; the window only shows what the worker reports (through a queue)
and passes on the Go, Pause and Stop buttons. F9 (go), F10 (pause, read-only scans) and F12 (stop)
also work while the game has the focus, because the run's watchdog reads the keyboard directly.
"""
from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from typing import Callable, Dict, List, Optional, Tuple

import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import attfilter as AF
from . import engine as E
from . import screens as SC
from . import settings as SETTINGS
from . import stats as S
from . import theme as T
from .control import Controller
from .db import Db
from .runner import Runner, SUPERVISE_ALL, SUPERVISE_DECISIONS, SUPERVISE_NONE
from .steplog import StepLog

TITLE = "GFL2 Attachment App"

# Step 6 Storeroom Catalog dropdown choices -> list of 1-based sidebar tab numbers (None = use checkboxes)
CAT_SCOPES: Tuple[Tuple[str, Optional[List[int]]], ...] = (
    ("All 7 tabs (1,3,7,8,9,11,12)", [1, 3, 7, 8, 9, 11, 12]),
    ("Tab 1: Resources & Items", [1]),
    ("Tab 3: Weapons", [3]),
    ("Tab 7: Base Components", [7]),
    ("Tab 8: Apex Component", [8]),
    ("Tab 9: Item Box", [9]),
    ("Tab 11: Curios", [11]),
    ("Tab 12: Ingredients (Food)", [12]),
    ("Custom (checked below)", None),
)
CAT_SCOPE_MAP: Dict[str, Optional[List[int]]] = dict(CAT_SCOPES)


def open_path(path: str) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class App:
    def __init__(self, root: tk.Tk, settings, desk_factory: Callable[[], object],
                 ocr_factory: Callable[[], object], db: Optional[Db] = None):
        self.root = root
        self.s = settings
        self.desk_factory = desk_factory
        self.ocr = None
        self.db = db if db is not None else Db(settings.db_path)
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.worker: Optional[threading.Thread] = None
        self.ctrl: Optional[Controller] = None
        self.last_log_dir: Optional[str] = None
        self.last_outcome = ""
        self._run_started: Optional[float] = None
        self._log_lines: List[str] = []
        self._ui_state = self._load_ui_state()
        self._build()
        self._apply_ui_state()
        threading.Thread(target=self._load_ocr, args=(ocr_factory,), name="ocr-loader", daemon=True).start()
        self.root.after(100, self._poll)

    # ---- UI state persistence -------------------------------------------------------------------
    def _ui_state_path(self) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(self.s.db_path)), "ui_state.json")

    def _load_ui_state(self) -> dict:
        try:
            p = self._ui_state_path()
            if os.path.exists(p):
                with open(p, encoding="utf-8") as fh:
                    d = json.load(fh)
                return d if isinstance(d, dict) else {}
        except Exception:
            pass
        return {}

    def _apply_ui_state(self) -> None:
        st = self._ui_state or {}
        geom = st.get("geometry")
        if isinstance(geom, str) and re.match(r"^\d+x\d+[+-]\d+[+-]\d+$", geom):
            m = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", geom)
            if m and int(m.group(1)) >= 900 and int(m.group(2)) >= 600 and abs(int(m.group(3))) < 10000:
                try:
                    self.root.geometry(geom)
                except Exception:
                    pass
        if st.get("log_milestones") and hasattr(self, "v_log_milestones"):
            self.v_log_milestones.set(True)
        if self.planner is not None:
            sash = st.get("sash")
            if isinstance(sash, int) and 280 <= sash <= 1400 and hasattr(self.planner, "pw"):
                def _set_sash():
                    try:
                        self.planner.pw.sashpos(0, sash)
                    except Exception:
                        pass
                self.root.after(80, _set_sash)

    def _save_ui_state(self) -> None:
        try:
            data = dict(self._ui_state or {})
            geom = self.root.geometry()
            if self.root.state() == "normal" and re.match(r"^\d+x\d+[+-]\d+[+-]\d+$", geom):
                data["geometry"] = geom
            if hasattr(self, "v_log_milestones"):
                data["log_milestones"] = bool(self.v_log_milestones.get())
            if self.planner is not None:
                data["cur_form"] = int(getattr(self.planner, "cur_form", 0))
                if getattr(self.planner, "q_team", None) is not None:
                    data["q_team"] = int(self.planner.q_team)
                if hasattr(self.planner, "pw"):
                    try:
                        pos = int(self.planner.pw.sashpos(0))
                        if pos >= 280:
                            data["sash"] = pos
                    except Exception:
                        pass
            p = self._ui_state_path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, p)
        except Exception:
            pass

    # ---- layout ---------------------------------------------------------------------------------
    def _build(self) -> None:
        r = self.root
        r.title(TITLE)
        r.minsize(1100, 740)
        T.apply(r)
        self.portraits = T.Portraits(r)

        top = ttk.Frame(r, padding=(14, 8, 14, 0), style="Bg.TFrame")
        top.pack(fill="x")
        ttk.Label(top, text="GFL2 Attachment App", style="Title.TLabel", background=T.BG,
                  foreground=T.ACCENT).pack(side="left")
        info = ttk.Frame(top, style="Bg.TFrame")
        info.pack(side="left", padx=(18, 0))
        self.v_ocr = tk.StringVar(value="Text reader: loading (the first start downloads about 100 MB)...")
        self.v_game = tk.StringVar(value="Game window: not checked yet")
        ttk.Label(info, textvariable=self.v_ocr, style="Bg.TLabel").pack(anchor="w")
        ttk.Label(info, textvariable=self.v_game, style="Bg.TLabel").pack(anchor="w")

        nb = ttk.Notebook(r)
        nb.pack(fill="both", expand=True, padx=10, pady=6)
        self.nb = nb
        run = ttk.Frame(nb, padding=8)
        logt = ttk.Frame(nb, padding=10)
        att = ttk.Frame(nb, padding=10)
        keyt = ttk.Frame(nb, padding=10)
        nb.add(run, text="Run")
        nb.add(logt, text="Log")
        nb.add(att, text="Attachments")
        nb.add(keyt, text="Keys")
        self._build_run(run)
        self._build_log(logt)
        self._build_attachments(att)
        self._build_keys(keyt)
        self.planner = None
        try:
            from .plannergui import PlannerTabs
            self.planner = PlannerTabs(nb, self)
            self._fill_scan()                       # the Plan column needs the planner's marks
        except Exception as e:                      # the planner must never stop the rest of the app
            traceback.print_exc()
            bad = ttk.Frame(nb, padding=10)
            nb.add(bad, text="Planner")
            ttk.Label(bad, text="The planner couldn't start: %s" % e, wraplength=700).pack(anchor="w")
        self.growth_plan = None
        self.growth = None
        try:
            from .growthgui import GrowthTab
            self.growth = GrowthTab(nb, self)
        except Exception as e:                      # Growth Data must never stop the rest of the app
            traceback.print_exc()
            bad = ttk.Frame(nb, padding=10)
            nb.add(bad, text="Growth Data")
            ttk.Label(bad, text="The Growth Data tab couldn't start: %s" % e, wraplength=700).pack(anchor="w")
        r.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_run(self, f: ttk.Frame) -> None:
        steps = ttk.LabelFrame(f, text="Practice steps", padding=6)
        steps.pack(fill="x")
        prow = ttk.Frame(steps)
        prow.pack(fill="x")
        self.b_check = ttk.Button(prow, text="Check setup (no clicks)", command=lambda: self.start("check"))
        self.b_watch = ttk.Button(prow, text="1. Watch (play normally, no clicks)",
                                  command=lambda: self.start("watch"))
        self.b_click = ttk.Button(prow, text="2. Click test (Batch popup -> Cancel)",
                                  command=lambda: self.start("click"))
        self.b_check.pack(side="left", padx=(0, 6))
        self.b_watch.pack(side="left", padx=(0, 6))
        self.b_click.pack(side="left")

        cal = ttk.LabelFrame(f, text="3. Calibrate the piece open in the game (carry piece, orange chips off)",
                             padding=6)
        cal.pack(fill="x", pady=(6, 0))
        self.v_sup = tk.IntVar(value=SUPERVISE_NONE)
        for val, text in ((SUPERVISE_NONE, "Hands-free (full auto, no F9 prompts; stop any time with F12 or a screen corner)"),
                          (SUPERVISE_DECISIONS, "Ask me before every Confirm/Restore (or Extreme commit)"),
                          (SUPERVISE_ALL, "Ask me before every Start and every Confirm/Restore")):
            ttk.Radiobutton(cal, text=text, value=val, variable=self.v_sup).pack(anchor="w")
        row = ttk.Frame(cal)
        row.pack(fill="x", pady=(4, 0))
        ttk.Label(row, text="Stop after").pack(side="left")
        self.v_batches = tk.StringVar(value="0")
        ttk.Spinbox(row, from_=0, to=99, width=4, textvariable=self.v_batches).pack(side="left", padx=4)
        ttk.Label(row, text="batches (0 = until done/capped)").pack(side="left")
        ttk.Label(row, text="Stop at").pack(side="left", padx=(16, 4))
        self.v_stop_set = tk.StringVar(value=str(self.s.rules.stop_set))
        ttk.Spinbox(row, from_=100, to=800, increment=10, width=5, textvariable=self.v_stop_set).pack(side="left")
        ttk.Label(row, text="% set /").pack(side="left", padx=(4, 4))
        self.v_stop_muzzle = tk.StringVar(value=str(self.s.rules.stop_muzzle))
        ttk.Spinbox(row, from_=100, to=800, increment=10, width=5, textvariable=self.v_stop_muzzle).pack(side="left")
        ttk.Label(row, text="% muzzle").pack(side="left", padx=(4, 8))
        self.b_stops = ttk.Button(row, text="Save stops", command=self.save_stops)
        self.b_stops.pack(side="left")
        self.v_stops_note = tk.StringVar(value="")
        ttk.Label(row, textvariable=self.v_stops_note, style="Muted.TLabel").pack(side="left", padx=8)
        self.b_cal = ttk.Button(cal, text="Calibrate", style="BigAccent.TButton", command=lambda: self.start("calibrate"))
        self.b_cal.pack(anchor="w", pady=(6, 0))

        scan = ttk.LabelFrame(f, text="4. Scan the attachments (read only - Locked filter, Acquisition Order)",
                              padding=6)
        scan.pack(fill="x", pady=(6, 0))
        row2 = ttk.Frame(scan)
        row2.pack(fill="x")
        self.b_scan = ttk.Button(row2, text="Scan all", style="BigAccent.TButton", command=lambda: self.start("scan"))
        self.b_scan.pack(side="left")
        self.b_scan_new = ttk.Button(row2, text="Scan new only", style="Big.TButton",
                                     command=lambda: self.start("scan_new"))
        self.b_scan_new.pack(side="left", padx=(6, 0))
        self.b_rescan = ttk.Button(row2, text="Quick re-scan (calibrated)", command=lambda: self.start("rescan"))
        self.b_rescan.pack(side="left", padx=(6, 0))
        ttk.Label(row2, text="Limit").pack(side="left", padx=(12, 4))
        self.v_scan_limit = tk.StringVar(value="0")
        ttk.Spinbox(row2, from_=0, to=1800, width=5, textvariable=self.v_scan_limit).pack(side="left")
        ttk.Label(row2, text="pcs (0 = full)", style="Muted.TLabel").pack(side="left", padx=(4, 0))
        ttk.Label(scan, wraplength=1020, justify="left", style="Muted.TLabel",
                  text="Scan new only reads from the top and stops as soon as 4 pieces in a row match the database, "
                       "merging new drops cleanly into your scan. Quick re-scan reads Adjusted + Locked pieces. "
                       "Pause any time with %s or by taking the mouse; %s/Go resumes." % (
                           self.s.key_pause, self.s.key_go)).pack(anchor="w", pady=(4, 0))

        ks = ttk.LabelFrame(f, text="5. Scan the keys (read only - Storeroom > Keys, Rarity order)", padding=6)
        ks.pack(fill="x", pady=(6, 0))
        row4 = ttk.Frame(ks)
        row4.pack(fill="x")
        self.b_keyscan = ttk.Button(row4, text="Scan keys", style="BigAccent.TButton",
                                    command=lambda: self.start("keyscan"))
        self.b_keyscan.pack(side="left")
        ttk.Label(row4, text="Section").pack(side="left", padx=(10, 4))
        self.v_keyscope = tk.StringVar(value="All sections")
        ttk.Combobox(row4, textvariable=self.v_keyscope, state="readonly", width=16,
                     values=("All sections", "Attribute only", "Skill only", "Affinity only")).pack(
            side="left", padx=(0, 8))
        ttk.Label(row4, wraplength=640, justify="left", style="Muted.TLabel",
                  text="Scans all 3 key sections (or just one section merged into your latest key scan). "
                       "Take the mouse or press %s to pause." % self.s.key_pause).pack(side="left", padx=(6, 0))

        cat = ttk.LabelFrame(f, text="6. Scan Storeroom resource catalog (read only -> data\\storeroom_catalog.md)",
                             padding=6)
        cat.pack(fill="x", pady=(6, 0))
        crow1 = ttk.Frame(cat)
        crow1.pack(fill="x")
        self.b_catalog = ttk.Button(crow1, text="Scan catalog", style="BigAccent.TButton",
                                    command=lambda: self.start("catalog"))
        self.b_catalog.pack(side="left")
        ttk.Label(crow1, text="Tab").pack(side="left", padx=(10, 4))
        self.v_cat_scope = tk.StringVar(value=CAT_SCOPES[0][0])
        cb_cat = ttk.Combobox(crow1, textvariable=self.v_cat_scope, state="readonly", width=26,
                              values=[k for k, _ in CAT_SCOPES])
        cb_cat.pack(side="left", padx=(0, 8))
        cb_cat.bind("<<ComboboxSelected>>", self._on_cat_scope_changed)
        self.v_cat_fodder = tk.BooleanVar(value=True)
        ttk.Checkbutton(crow1, text="Weapons: 5★ Gold only", variable=self.v_cat_fodder).pack(
            side="left", padx=(4, 8))
        ttk.Button(crow1, text="Open catalog report", command=self._open_catalog).pack(side="left")

        crow2 = ttk.Frame(cat)
        crow2.pack(fill="x", pady=(4, 0))
        ttk.Label(crow2, text="Custom tabs:", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.v_cat_tabs: Dict[int, tk.BooleanVar] = {}
        for tnum, lbl in ((1, "1 Resources"), (3, "3 Weapons"), (7, "7 Base Comp"), (8, "8 Apex"),
                          (9, "9 Item Boxes"), (11, "11 Curios"), (12, "12 Food")):
            v = tk.BooleanVar(value=True)
            self.v_cat_tabs[tnum] = v
            ttk.Checkbutton(crow2, text=lbl, variable=v, command=self._on_cat_checkbox).pack(
                side="left", padx=(0, 8))
        ttk.Label(cat, wraplength=1020, justify="left", style="Muted.TLabel",
                  text="Open any Storeroom tab first. Pick a single tab (e.g. Tab 9: Item Box) for a fast partial "
                       "scan - newly scanned tabs merge automatically with previously scanned tabs in "
                       "storeroom_catalog.md. Never clicks Use, Enhance, Details or Dismantle.").pack(
                           anchor="w", pady=(3, 0))

        ctl = ttk.Frame(f)
        ctl.pack(fill="x", pady=(8, 0))
        self.b_go = ttk.Button(ctl, text="Go (%s)" % self.s.key_go, style="Big.TButton", command=self.go)
        self.b_stop = ttk.Button(ctl, text="Stop (%s)" % self.s.key_stop, style="Big.TButton", command=self.stop)
        self.b_pause = ttk.Button(ctl, text="Pause (%s)" % self.s.key_pause, style="Big.TButton",
                                  command=self.pause_run)
        self.b_go.pack(side="left")
        self.b_pause.pack(side="left", padx=(8, 0))
        self.b_stop.pack(side="left", padx=8)

        self.v_ask = tk.StringVar(value="")
        self.l_ask = ttk.Label(f, textvariable=self.v_ask, style="Ask.TLabel", wraplength=820)

        st = ttk.LabelFrame(f, text="Status", padding=6)
        st.pack(fill="both", expand=True, pady=(6, 0))
        pb_row = ttk.Frame(st)
        pb_row.pack(fill="x", pady=(0, 3))
        self.pb = ttk.Progressbar(pb_row, mode="indeterminate", length=320)
        self.pb.pack(side="left", fill="x", expand=True)
        self.v_elapsed = tk.StringVar(value="")
        ttk.Label(pb_row, textvariable=self.v_elapsed, style="Muted.TLabel", width=10, anchor="e").pack(
            side="left", padx=(8, 0))
        self.v_state = tk.StringVar(value="Idle.")
        self.v_piece = tk.StringVar(value="")
        self.v_session = tk.StringVar(value="")
        self.v_last = tk.StringVar(value="")
        for v in (self.v_state, self.v_piece, self.v_session, self.v_last):
            ttk.Label(st, textvariable=v, wraplength=960, justify="left").pack(anchor="w", pady=1)
        self._set_buttons()

    def _on_cat_scope_changed(self, _e=None) -> None:
        """Sync the checkboxes visually when a preset scope or single tab is chosen from the dropdown."""
        picked = CAT_SCOPE_MAP.get(self.v_cat_scope.get())
        if picked is not None:
            pset = set(picked)
            for tnum, var in self.v_cat_tabs.items():
                var.set(tnum in pset)

    def _on_cat_checkbox(self) -> None:
        """Switch dropdown to Custom (or matching single tab / All 7) whenever a checkbox is toggled."""
        ticked = [t for t, v in sorted(self.v_cat_tabs.items()) if v.get()]
        for lbl, tabs in CAT_SCOPES:
            if tabs is not None and tabs == ticked:
                self.v_cat_scope.set(lbl)
                return
        self.v_cat_scope.set("Custom (checked below)")

    def _build_log(self, f: ttk.Frame) -> None:
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Button(row, text="Open this run's log folder", command=self._open_log).pack(side="left")
        ttk.Button(row, text="Open all runs", command=lambda: open_path(self.s.runs_dir)).pack(side="left", padx=6)
        ttk.Button(row, text="Open settings.ini", command=lambda: open_path(self.s.path)).pack(side="left")
        self.v_log_milestones = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Milestones only (hide verbose clicks)", variable=self.v_log_milestones,
                        command=self._refill_log).pack(side="right")
        self.t_log = ScrolledText(f, height=20, wrap="none", font=("Consolas", 10))
        self.t_log.pack(fill="both", expand=True, pady=(8, 0))
        self.t_log.configure(state="disabled")

    def _build_keys(self, f: ttk.Frame) -> None:
        """The latest key scan (Scan keys on the Run tab), one row per key."""
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Button(row, text="Refresh", command=self.refresh_keys).pack(side="left")
        self.v_keys = tk.StringVar(value="")
        ttk.Label(row, textvariable=self.v_keys, wraplength=760, justify="left").pack(side="left", padx=10)
        fb = ttk.Frame(f)
        fb.pack(fill="x", pady=(6, 4))
        ttk.Label(fb, text="Show").pack(side="left")
        self.v_kfilter = tk.StringVar(value="All")
        cb = ttk.Combobox(fb, textvariable=self.v_kfilter, state="readonly", width=26,
                          values=("All", "Universal Key: Attribute", "Universal Key: Skill", "Affinity Key",
                                  "Equipped", "Not equipped"))
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self._fill_keys())
        ttk.Label(fb, text="Name / doll").pack(side="left", padx=(10, 0))
        self.v_ktext = tk.StringVar(value="")
        self.v_ktext.trace_add("write", lambda *a: self._fill_keys())
        ttk.Entry(fb, textvariable=self.v_ktext, width=18).pack(side="left", padx=6)
        cols = ("pos", "kind", "name", "stats", "doll", "equipped", "topo", "lock")
        self.tv_keys = ttk.Treeview(f, columns=cols, show="headings", height=18)
        heads = {"pos": "#", "kind": "Kind", "name": "Key", "stats": "Stats (orange part = evolved)",
                 "doll": "Doll's key", "equipped": "Equipped by", "topo": "Copies", "lock": "Lock"}
        for c, w in zip(cols, (44, 80, 220, 330, 100, 110, 60, 50)):
            self.tv_keys.heading(c, text=heads[c])
            self.tv_keys.column(c, width=w, anchor="w")
        self.tv_keys.pack(fill="both", expand=True)
        self._key_rows: List[dict] = []
        self.refresh_keys()

    def refresh_keys(self) -> None:
        if not hasattr(self, "tv_keys") or self.db is None:
            return
        sc = self.db.latest_key_scan()
        if sc is None:
            self.v_keys.set("No key scan yet: Run tab, step 5.")
            self._key_rows = []
        else:
            self._key_rows = self.db.keys(sc["id"])
            counts = ", ".join("%s %d" % (k.split(": ")[-1], n) for k, n in sc["counts"].items())
            self.v_keys.set("Key scan #%d, %s, %s: %d keys (%s)%s" % (
                sc["id"], sc["started"], sc["status"], len(self._key_rows), counts or "no headers read",
                (". " + sc["note"]) if sc["note"] else ""))
        self._fill_keys()

    def _fill_keys(self) -> None:
        if not hasattr(self, "tv_keys"):
            return
        from . import keys as K
        tv = self.tv_keys
        tv.delete(*tv.get_children())
        flt = self.v_kfilter.get()
        txt = self.v_ktext.get().strip().lower()
        for r in self._key_rows:
            if flt in K.KINDS and r["kind"] != flt:
                continue
            if flt == "Equipped" and not r["equipped_by"]:
                continue
            if flt == "Not equipped" and r["equipped_by"]:
                continue
            if txt and txt not in ("%s %s %s" % (r["name"], r["doll"] or "", r["equipped_by"] or "")).lower():
                continue
            stats = []
            for st, v, color, base, extra in r["stats"]:
                if st == K.UNKNOWN:
                    stats.append("Unknown")
                    continue
                t = "%s %.1f%%" % (S.short(st), v / 10.0)
                if color == "orange" and base is not None and base != v:
                    t += " (from %.1f)" % (base / 10.0)
                if extra:
                    t += "*"
                stats.append(t)
            tv.insert("", "end", values=(
                r["pos"], K.SHORT.get(r["kind"], r["kind"]), re.sub(r"^[A-Za-z]+ Key - ", "", r["name"]).replace(
                    "Affinity Key - ", ""), ", ".join(stats), r["doll"] or "", r["equipped_by"] or "",
                "" if r["topologized"] is None else "%d/3" % r["topologized"],
                "" if r["locked"] is None else ("yes" if r["locked"] else "no")))

    def _build_attachments(self, f: ttk.Frame) -> None:
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Button(row, text="Refresh", command=self.refresh_attachments).pack(side="left")
        self.v_att = tk.StringVar(value="")
        ttk.Label(row, textvariable=self.v_att).pack(side="left", padx=10)
        self.b_compact = ttk.Button(row, text="Compact DB", command=self.compact_db)
        self.b_compact.pack(side="right")
        ttk.Label(f, text="Pieces the app has calibrated").pack(anchor="w", pady=(8, 2))
        cols = ("piece", "slot", "boosts", "total", "rolls", "status", "updated")
        self.tv_pieces = ttk.Treeview(f, columns=cols, show="headings", height=8)
        for c, w in zip(cols, (210, 120, 260, 60, 60, 70, 130)):
            self.tv_pieces.heading(c, text=c.capitalize())
            self.tv_pieces.column(c, width=w, anchor="w")
        self.tv_pieces.pack(fill="both", expand=True)
        self.v_scan = tk.StringVar(value="Latest Storeroom scan")
        ttk.Label(f, textvariable=self.v_scan, wraplength=820, justify="left").pack(anchor="w", pady=(8, 2))
        fb = ttk.Frame(f)
        fb.pack(fill="x", pady=(0, 4))
        fb2 = ttk.Frame(f)
        fb2.pack(fill="x", pady=(0, 6))
        self.v_f = {k: tk.StringVar(value=AF.ALL) for k in ("weapon", "calibrated", "set_name", "slot", "equipped",
                                                            "plan")}
        self.cb_f = {}
        for k, label, width in (("weapon", "Weapon", 7), ("calibrated", "Calibration", 13),
                                ("set_name", "Set", 16), ("slot", "Slot", 16), ("equipped", "Equipped", 12),
                                ("plan", "Plan", 18)):
            ttk.Label(fb, text=label).pack(side="left", padx=(0, 4))
            cb = ttk.Combobox(fb, textvariable=self.v_f[k], width=width, state="readonly")
            cb.pack(side="left", padx=(0, 10))
            cb.bind("<<ComboboxSelected>>", lambda e: self._fill_scan())
            self.cb_f[k] = cb
        self.cb_f["calibrated"]["values"] = AF.CAL_CHOICES
        self.cb_f["equipped"]["values"] = AF.EQUIP_CHOICES
        self.cb_f["plan"]["values"] = AF.PLAN_CHOICES
        ttk.Label(fb2, text="Total from").pack(side="left", padx=(0, 4))
        self.v_fmin = tk.StringVar(value="")
        self.v_fmax = tk.StringVar(value="")
        self.v_ftext = tk.StringVar(value="")
        for var, w in ((self.v_fmin, 6),):
            e = ttk.Entry(fb2, textvariable=var, width=w)
            e.pack(side="left")
        ttk.Label(fb2, text="% to").pack(side="left", padx=4)
        ttk.Entry(fb2, textvariable=self.v_fmax, width=6).pack(side="left")
        ttk.Label(fb2, text="%").pack(side="left", padx=(4, 14))
        ttk.Label(fb2, text="Name or doll").pack(side="left", padx=(0, 4))
        ttk.Entry(fb2, textvariable=self.v_ftext, width=22).pack(side="left")
        for var in (self.v_fmin, self.v_fmax, self.v_ftext):
            var.trace_add("write", lambda *a: self._fill_scan())
        ttk.Button(fb2, text="Clear filter", command=self._clear_filter).pack(side="left", padx=12)
        self.v_fnote = tk.StringVar(value="")
        ttk.Label(fb2, textvariable=self.v_fnote, style="Muted.TLabel").pack(side="left")
        cols3 = ("pos", "piece", "slot", "set", "stats", "total", "kept", "equipped", "plan")
        self.tv_scan = ttk.Treeview(f, columns=cols3, show="headings", height=12)
        self._scan_sort = ("pos", False)
        self.tv_scan.tag_configure("extreme", foreground=T.ACCENT)
        self.tv_scan.tag_configure("purple", foreground=T.PURPLE)
        for c, w in zip(cols3, (50, 190, 110, 115, 260, 60, 120, 90, 190)):
            self.tv_scan.heading(c, text={"pos": "#", "kept": "Boosts", "equipped": "Equipped by"}.get(
                c, c.capitalize()), command=lambda c=c: self._sort_scan(c))
            self.tv_scan.column(c, width=w, anchor="w")
        self.tv_scan.pack(fill="both", expand=True)
        self._scan_rows = []
        self._scan_id = None
        ttk.Label(f, text="Storeroom pieces read in watch mode").pack(anchor="w", pady=(8, 2))
        cols2 = ("piece", "slot", "stats", "equipped", "read")
        self.tv_store = ttk.Treeview(f, columns=cols2, show="headings", height=4)
        for c, w in zip(cols2, (210, 120, 330, 100, 130)):
            self.tv_store.heading(c, text={"equipped": "Equipped by"}.get(c, c.capitalize()))
            self.tv_store.column(c, width=w, anchor="w")
        self.tv_store.pack(fill="both", expand=True)
        self.refresh_attachments()

    # ---- state ----------------------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def _set_buttons(self) -> None:
        ready = self.ocr is not None and not self.busy
        for b in (self.b_check, self.b_watch, self.b_click, self.b_cal, self.b_scan, self.b_scan_new,
                  self.b_rescan, self.b_keyscan, self.b_catalog):
            b.state(["!disabled"] if ready else ["disabled"])
        if hasattr(self, "b_compact"):
            self.b_compact.state(["!disabled"] if not self.busy else ["disabled"])
        self.b_go.state(["!disabled"] if self.busy else ["disabled"])
        self.b_pause.state(["!disabled"] if self.busy else ["disabled"])
        self.b_stop.state(["!disabled"] if self.busy else ["disabled"])

    def _load_ocr(self, factory) -> None:
        try:
            ocr = factory()
            self.q.put(("ocr", ocr, "Text reader: ready (%s)" % ("GPU" if getattr(ocr, "gpu", False) else "CPU")))
        except Exception as e:
            self.q.put(("ocr", None, "Text reader FAILED to load: %s. See README (pip install easyocr)." % e))

    def refresh_attachments(self) -> None:
        for tv in (self.tv_pieces, self.tv_store, self.tv_scan):
            tv.delete(*tv.get_children())
        pieces = self.db.pieces()
        for p in pieces:
            stats = json.loads(p["stats"])
            boosts = json.loads(p["boosts"]) if p["boosts"] else None
            btxt = ("%s  (%s)" % ("/".join("%d" % boosts[s] for s in stats), "/".join(S.short(s) for s in stats))
                    if boosts else "not known")
            total = sum(boosts.values()) if boosts else ""
            self.tv_pieces.insert("", "end", values=(p["name"], p["slot"], btxt, total, p["rolls_used"],
                                                     p["status"], p["updated"]))
        store = self.db.store_pieces()
        for p in store:
            stats = json.loads(p["stats"])
            self.tv_store.insert("", "end", values=(p["name"], p["slot"],
                                                    ", ".join("%s %s" % (S.short(s), S.format_value(s, v)) for s, v in stats),
                                                    p["equipped_by"] or "", p["scanned"]))
        sc = self.db.latest_scan()
        n_scan = 0
        rows = []
        if sc is None:
            self.v_scan.set("Latest Storeroom scan: none yet")
        else:
            rows = self.db.scan_pieces(sc["id"])
            n_scan = len(rows)
            self.v_scan.set("Latest Storeroom scan: %s, %s, %d of %s pieces%s" % (
                sc["started"], sc["status"], n_scan, sc["own"] if sc["own"] is not None else "?",
                (" (%s)" % sc["note"]) if sc["status"] != "complete" and sc["note"] else ""))
        self._scan_rows = rows if sc is not None else []
        self._scan_id = sc["id"] if sc is not None else None
        for k, key, none in (("weapon", "weapon", ""), ("set_name", "set_name", "No set"), ("slot", "slot", "")):
            self.cb_f[k]["values"] = AF.choices(self._scan_rows, key, none)
        self._fill_scan()
        db_mb = (os.path.getsize(self.db.path) / (1024.0 * 1024.0)) if (
            self.db is not None and os.path.exists(self.db.path)) else 0.0
        self.v_att.set("%d calibrated, %d pieces in the latest scan, %d read in watch mode  ·  DB: %.2f MB" % (
            len(pieces), n_scan, len(store), db_mb))

    def compact_db(self) -> None:
        """Prune older duplicate scan snapshots and run SQLite VACUUM to shrink attachments.sqlite."""
        if self.busy:
            messagebox.showinfo(TITLE, "A run is going. Let it finish (or stop it) before compacting the database.")
            return
        if self.db is None or not hasattr(self.db, "compact"):
            return
        before_mb = (os.path.getsize(self.db.path) / (1024.0 * 1024.0)) if os.path.exists(self.db.path) else 0.0
        if not messagebox.askyesno(
                TITLE,
                "Compact attachments.sqlite (currently %.2f MB)?\n\n"
                "KEEPS:\n"
                "• Your latest attachment scan (with all app calibrations preserved)\n"
                "• Your latest key scan & Key Evolution log\n"
                "• Your latest Growth Data import\n"
                "• The latest data for every scanned Storeroom Catalog tab\n"
                "• All calibrated pieces, roll history & Extreme Calibration logs\n\n"
                "REMOVES:\n"
                "• Older superseded scan copies, then runs SQLite VACUUM to shrink the file on disk." % before_mb):
            return
        try:
            res = self.db.compact()
        except Exception as e:
            traceback.print_exc()
            messagebox.showerror(TITLE, "Couldn't compact the database:\n\n%s" % e)
            return
        self.refresh_attachments()
        self.refresh_keys()
        if self.planner is not None:
            try:
                self.planner.refresh(force_db=True)
            except Exception:
                traceback.print_exc()
        if self.growth is not None:
            try:
                self.growth.state_changed()
            except Exception:
                traceback.print_exc()
        b_mb = res["before_bytes"] / (1024.0 * 1024.0)
        a_mb = res["after_bytes"] / (1024.0 * 1024.0)
        pct = (100.0 * (res["before_bytes"] - res["after_bytes"]) / res["before_bytes"]) if res["before_bytes"] else 0.0
        pruned = []
        if res["scans"]:
            pruned.append("%d old attachment scan%s (%d rows)" % (
                res["scans"], "" if res["scans"] == 1 else "s", res["scan_pieces"]))
        if res["key_scans"]:
            pruned.append("%d old key scan%s (%d rows)" % (
                res["key_scans"], "" if res["key_scans"] == 1 else "s", res["keys"]))
        if res["gd_imports"]:
            pruned.append("%d old Growth Data import%s (%d rows)" % (
                res["gd_imports"], "" if res["gd_imports"] == 1 else "s", res["gd_pieces"]))
        if res["catalog_scans"] or res["catalog_items"]:
            pruned.append("%d old catalog scan%s (%d rows)" % (
                res["catalog_scans"], "" if res["catalog_scans"] == 1 else "s", res["catalog_items"]))
        summary = ", ".join(pruned) if pruned else "no old scans to remove (VACUUM still reclaimed free space)"
        messagebox.showinfo(
            TITLE,
            "Database compacted: %.2f MB -> %.2f MB (%.0f%% smaller).\n\nPruned: %s." % (b_mb, a_mb, pct, summary))

    def _sort_scan(self, col: str) -> None:
        cur, rev = self._scan_sort
        self._scan_sort = (col, (not rev) if cur == col else (col in ("total", "kept")))
        self._fill_scan()

    def _fill_scan(self) -> None:
        if not hasattr(self, "tv_scan"):
            return
        tv = self.tv_scan
        tv.delete(*tv.get_children())
        if not self._scan_rows:
            self.v_fnote.set("")
            return
        planner = getattr(self, "planner", None)
        plan = planner.plan if planner is not None else None
        same_scan = plan is not None and plan.scan is not None and plan.scan.get("id") == self._scan_id
        by_pos = {p.pos: p for p in plan.pieces} if same_scan else {}
        marks = plan.marks if same_scan else {}

        fw = self.v_f["weapon"].get()
        fcal = self.v_f["calibrated"].get()
        fset = self.v_f["set_name"].get()
        fslot = self.v_f["slot"].get()
        feq = self.v_f["equipped"].get()
        fplan = self.v_f["plan"].get()
        ftxt = self.v_ftext.get().strip().lower()
        try:
            tmin = int(self.v_fmin.get().strip()) if self.v_fmin.get().strip() else None
        except ValueError:
            tmin = None
        try:
            tmax = int(self.v_fmax.get().strip()) if self.v_fmax.get().strip() else None
        except ValueError:
            tmax = None

        items = []
        for r in self._scan_rows:
            pos = int(r["pos"])
            p = by_pos.get(pos)
            if p is not None:
                calibrated = bool(p.calibrated)
                stats_t = [(s, p.shown[s], (p.bases_now or p.bases).get(s), p.boosts.get(s)) for s in p.stats]
                total = p.total if calibrated else None
                all100 = p.all100
                is_ext = bool(p.extreme)
                mark = marks.get(p.key, "")
            else:
                calibrated = bool(r["calibrated"])
                stats_t = list(r["stats"])
                total = r["total"] if calibrated else None
                all100 = calibrated and all(x[3] is not None and x[3] >= 100 for x in stats_t)
                is_ext = "Extreme calibrated" in (r.get("notes") or "")
                mark = ""

            weapon = r.get("weapon") or ""
            set_name = r.get("set_name") or ""
            slot = r.get("slot") or ""
            name = r.get("name") or ""
            eq = r.get("equipped_by") or ""

            if fw != AF.ALL and weapon != fw:
                continue
            if fset != AF.ALL:
                if fset == "No set":
                    if set_name:
                        continue
                elif set_name != fset:
                    continue
            if fslot != AF.ALL and slot != fslot:
                continue
            if fcal != AF.ALL:
                cl = fcal.lower()
                if "not" in cl or "uncal" in cl:
                    if calibrated:
                        continue
                elif "extreme" in cl:
                    if not is_ext:
                        continue
                elif "under" in cl and "100" in cl:
                    if not (calibrated and not all100):
                        continue
                elif "100" in cl:
                    if not (calibrated and all100):
                        continue
                elif not calibrated:
                    continue
            if feq != AF.ALL:
                el = feq.lower()
                if "not" in el or "free" in el or "unequip" in el:
                    if eq:
                        continue
                elif not eq:
                    continue
            if fplan != AF.ALL:
                pl_l = fplan.lower()
                if "not" in pl_l or "unused" in pl_l or "none" in pl_l:
                    if mark:
                        continue
                elif pl_l in ("in a kit", "in kit", "planned", "used"):
                    if not mark:
                        continue
                elif pl_l not in mark.lower():
                    continue
            if tmin is not None and (total is None or total < tmin):
                continue
            if tmax is not None and (total is None or total > tmax):
                continue
            if ftxt and ftxt not in ("%s %s %s %s %s" % (name, slot, set_name, eq, mark)).lower():
                continue

            stats_txt = ", ".join("%s %s" % (S.short(x[0]), S.format_value(x[0], x[1])) for x in stats_t)
            kept_txt = "/".join("%d" % x[3] for x in stats_t if x[3] is not None) if calibrated else ""
            total_txt = ("%d%%" % total) if total is not None else ""
            tag = ("extreme",) if mark.startswith("Extreme next") else (
                ("purple",) if (is_ext or mark.startswith("Extreme calibrated")) else ())
            items.append((pos, name, slot, set_name, stats_txt, total, total_txt, kept_txt, eq, mark, tag))

        col, rev = self._scan_sort
        key_fn = {
            "pos": lambda x: x[0],
            "piece": lambda x: x[1].lower(),
            "slot": lambda x: x[2].lower(),
            "set": lambda x: x[3].lower(),
            "stats": lambda x: x[4].lower(),
            "total": lambda x: (-1 if x[5] is None else x[5]),
            "kept": lambda x: (-1 if x[5] is None else x[5]),
            "equipped": lambda x: x[8].lower(),
            "plan": lambda x: x[9].lower(),
        }.get(col, lambda x: x[0])
        items.sort(key=key_fn, reverse=rev)

        for pos, name, slot, set_name, stats_txt, _tot, total_txt, kept_txt, eq, mark, tag in items:
            tv.insert("", "end", values=(pos, name, slot, set_name, stats_txt, total_txt, kept_txt, eq, mark),
                      tags=tag)
        if len(items) == len(self._scan_rows):
            self.v_fnote.set("%d pieces" % len(items))
        else:
            self.v_fnote.set("showing %d of %d pieces" % (len(items), len(self._scan_rows)))

    def _clear_filter(self) -> None:
        for v in self.v_f.values():
            v.set(AF.ALL)
        for v in (self.v_fmin, self.v_fmax, self.v_ftext):
            v.set("")
        self._fill_scan()

    def save_stops(self) -> None:
        """The stop totals (calibration threshold) into settings.ini; every later run and the planner use them."""
        if self.busy:
            self.v_stops_note.set("finish or stop the run first")
            return
        try:
            a, b = int(self.v_stop_set.get()), int(self.v_stop_muzzle.get())
            self.s = SETTINGS.save_stops(self.s.path, a, b)
        except ValueError as e:
            messagebox.showerror(TITLE, "Stops not saved: %s" % e)
            return
        self.v_stop_set.set(str(self.s.rules.stop_set))
        self.v_stop_muzzle.set(str(self.s.rules.stop_muzzle))
        self.v_stops_note.set("saved: %d%% set / %d%% muzzle" % (self.s.rules.stop_set, self.s.rules.stop_muzzle))
        if self.planner is not None:
            try:
                self.planner.refresh()
            except Exception:
                traceback.print_exc()

    # ---- buttons --------------------------------------------------------------------------------
    def go(self) -> None:
        if self.ctrl is not None:
            self.ctrl.press_go()

    def pause_run(self) -> None:
        if self.ctrl is None:
            return
        if self.ctrl.pausable:
            self.ctrl.request_pause("Pause button")
        else:
            messagebox.showinfo(TITLE, "Only read-only Storeroom scans can pause. Use Stop (%s) to end this run." %
                                self.s.key_stop)

    def stop(self) -> None:
        if self.ctrl is not None:
            self.ctrl.request_stop("Stop button")

    def _open_log(self) -> None:
        if self.last_log_dir:
            open_path(self.last_log_dir)

    def _open_catalog(self) -> None:
        base = os.path.dirname(os.path.abspath(self.s.db_path))
        md = os.path.join(base, "storeroom_catalog.md")
        open_path(md if os.path.exists(md) else base)

    def _check_list_filter(self) -> Optional[str]:
        """Before starting a scan: is the game on the Storeroom screen with the Locked filter on?"""
        try:
            f = self.desk_factory().grab()
        except Exception:
            return None
        ok, _ = SC.is_screen(f.img, self.ocr, SC.STOREROOM)
        if not ok:
            return None
        from . import storeroom as ST
        from .textparse import similar
        chip = ST.read_chip(f.img, self.ocr)
        if similar(chip, "Locked") < 0.8:
            return ("the Storeroom list isn't filtered to Locked only (the filter chip reads %r). Pick the Locked "
                    "filter, then start the scan" % chip)
        return None

    def start(self, kind: str, pieces: Optional[dict] = None) -> None:
        """Start a run. `pieces` carries kind-specific targets (pieces, extreme, evolve, formation, batch)."""
        if self.busy or self.ocr is None:
            return
        opts = {"supervise": int(self.v_sup.get())}
        try:
            opts["max_batches"] = max(0, int(self.v_batches.get() or "0"))
            opts["scan_limit"] = max(0, int(self.v_scan_limit.get() or "0"))
        except ValueError:
            messagebox.showerror(TITLE, "'Stop after' / 'Limit' must be a number.")
            return
        try:
            desk = self.desk_factory()
            info = desk.attach()
        except Exception as e:
            self.v_game.set("Game window: %s" % e)
            messagebox.showerror(TITLE, "Can't use the game window:\n\n%s" % e)
            return
        self.v_game.set("Game window: " + info)
        uses_input = kind in ("click", "calibrate", "scan", "scan_new", "pieces", "extreme", "rescan",
                              "keyscan", "catalog", "evolve", "formation", "formations_batch")
        problems = []
        if uses_input and hasattr(desk, "input_problem"):
            p = desk.input_problem()
            if p:
                problems.append(p)
        if hasattr(desk, "client_box"):
            try:
                box = desk.client_box()
                self.root.update_idletasks()
                me = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                      self.root.winfo_rootx() + self.root.winfo_width(),
                      self.root.winfo_rooty() + self.root.winfo_height())
                if _overlap(me, box):
                    problems.append("this window covers part of the game. Move it beside the game or to another "
                                    "monitor (the app reads the game from the screen).")
            except Exception:
                pass
        if problems:
            messagebox.showerror(TITLE, "Not starting:\n\n" + "\n\n".join(problems))
            return
        opts["scan_resume"] = False
        if kind == "scan":
            filt_err = self._check_list_filter()
            if filt_err:
                messagebox.showerror(TITLE, filt_err)
                return
            last = self.db.resumable_scan()
            if last is not None:
                ans = messagebox.askyesnocancel(
                    TITLE, "The last scan (started %s) stopped after %d of %d pieces.\n\n"
                           "Yes: continue it. The app checks the pieces it already read (one per row, so it "
                           "goes quickly) and reads on from where it stopped. New pieces at the top are read "
                           "too.\n\nNo: start over from the top.\n\nCancel: don't start." % (
                               last["started"], last["pieces"], last["own"]))
                if ans is None:
                    return
                opts["scan_resume"] = bool(ans)
        if kind == "scan_new":
            filt_err = self._check_list_filter()
            if filt_err:
                messagebox.showerror(TITLE, filt_err)
                return
            if self.db.latest_scan_with_pieces() is None:
                messagebox.showinfo(TITLE, "No previous attachment scan in the database yet. Run 'Scan all' once first.")
                return
        if kind == "catalog":
            scope_tabs = CAT_SCOPE_MAP.get(self.v_cat_scope.get())
            tabs = list(scope_tabs) if scope_tabs is not None else [
                t for t, v in sorted(self.v_cat_tabs.items()) if v.get()]
            if not tabs:
                messagebox.showinfo(TITLE, "Pick a Storeroom tab from the dropdown or check at least one custom tab.")
                return
            opts["catalog_tabs"] = tabs
            opts["catalog_skip_fodder"] = bool(self.v_cat_fodder.get())
        if kind == "pieces":
            if not pieces or not pieces.get("targets"):
                return
            ts = pieces["targets"]
            lines = "\n".join("%d. #%d %s%s" % (i, t["pos"], t.get("name", ""), (" (%s)" % t["label"]) if t.get("label")
                                                else "") for i, t in enumerate(ts[:12], 1))
            if len(ts) > 12:
                lines += "\n... and %d more" % (len(ts) - 12)
            mode = {SUPERVISE_ALL: "asks you before opening each piece, before every Start and every Confirm/Restore",
                    SUPERVISE_DECISIONS: "asks you before every Confirm/Restore",
                    SUPERVISE_NONE: "HANDS-FREE: it doesn't ask"}[opts["supervise"]]
            if not messagebox.askyesno(
                    TITLE, "Find and calibrate %d piece%s, in this order:\n\n%s\n\n"
                           "Open Storeroom > Weapon Attachments first (Acquisition Order, as for the scan), or have "
                           "one of these pieces open in the calibration screen: that one is recognized by name, "
                           "slot, stats and values and calibrated first.\n\nFor each piece the app sets the "
                           "Storeroom filter (weapon type, Adjusted or Not Calibrated, Locked, its set, its region), "
                           "reads the short list where the scan's order puts the piece and checks it is the planned "
                           "piece, presses Calibrate, checks the calibration screen shows the same piece, calibrates "
                           "it with the carry rules (orange chips off) until it is done (every stat 100%%+ and %d%% "
                           "set / %d%% muzzle) or capped, and goes back to the Storeroom for the next one. A piece "
                           "already done is skipped. At the end the filter goes back to Locked only.\n\nMode (Run "
                           "tab): %s.\n\nStop any time with %s or by pushing the mouse into a screen corner. "
                           "Start?" % (
                               len(ts), "" if len(ts) == 1 else "s", lines, self.s.rules.stop_set,
                               self.s.rules.stop_muzzle, mode, self.s.key_stop)):
                return
            opts["pieces"] = pieces
        if kind == "extreme":
            if not pieces or not pieces.get("targets"):
                return
            ts = pieces["targets"]
            lines = "\n".join("%d. #%d %s (%s)" % (i, t["pos"], t.get("name", ""), t.get("label", ""))
                              for i, t in enumerate(ts[:12], 1))
            if len(ts) > 12:
                lines += "\n... and %d more" % (len(ts) - 12)
            total_chips = sum(int(c) for t in ts for _, c in (t.get("chips") or []) if c and int(c) > 0)
            total_gold = total_chips * 50000
            mode = {
                SUPERVISE_ALL: "asks for %s before committing and before confirming Caution" % self.s.key_go,
                SUPERVISE_DECISIONS: "asks for %s before committing each piece" % self.s.key_go,
                SUPERVISE_NONE: "HANDS-FREE: no F9 prompts (verifies Caution text and commits automatically)",
            }[opts["supervise"]]
            if not messagebox.askyesno(
                    TITLE, "Extreme Calibration on %d piece%s (~%d gold chips, ~%s gold):\n\n%s\n\n"
                           "Open Storeroom > Weapon Attachments (or have one of these pieces open in Calibrate) "
                           "first.\n\nMode (Run tab): %s.\n\nStop any time with %s or by pushing the mouse into "
                           "a screen corner. Start?" % (
                               len(ts), "" if len(ts) == 1 else "s", total_chips, E.fmt(total_gold),
                               lines, mode, self.s.key_stop)):
                return
            opts["extreme"] = pieces
        if kind == "evolve":
            items = (pieces or {}).get("items") or []
            if not items:
                return
            res = pieces["reserve"]
            lines = "\n".join("%d. #%d %s: %s (for %s)" % (i, it.key.pos, it.key.short_name, it.steps_text(),
                                                           ", ".join(it.users[:3])) for i, it in enumerate(items[:12], 1))
            if len(items) > 12:
                lines += "\n... and %d more" % (len(items) - 12)
            chain = sum(it.cost()[0] for it in items)
            cond = sum(it.cost()[1] for it in items)
            gold = sum(it.cost()[2] for it in items)
            mode = "asks you before every Build" if opts["supervise"] >= SUPERVISE_DECISIONS else \
                "HANDS-FREE: it doesn't ask before Build"
            if not messagebox.askyesno(
                    TITLE, "Evolve %d key%s, in this order:\n\n%s\n\nAbout %s Universal Chain Keys, %s Transcription "
                           "Conductor VI and %s gold in all (estimates; the run reads the real cost on the "
                           "Evolution screen). Reserves kept: %s chain keys, %s conductors, %s gold.\n\n"
                           "Open Storeroom > the key tab (sorted by Rarity, as for the key scan). For each key the "
                           "app walks the list to the key's place in the last key scan, checks the panel shows that "
                           "key with the scanned values, presses Proceed to Evolution, presses plus on the planned "
                           "stats (checking the count after every press), checks the preview and the gold cost, "
                           "presses Build, waits for the new values and goes back. Unlocks Unknown rows via Select "
                           "Stat Array (never Reset Stat Array, Topologize or the lock) and evolves wanted stats "
                           "to 5.0%%.\n\nMode (Run tab): %s.\n\nStop any time with %s or by pushing the "
                           "mouse into a screen corner. Start?" % (
                               len(items), "" if len(items) == 1 else "s", lines, "{:,}".format(chain),
                               "{:,}".format(cond), "{:,}".format(gold), "{:,}".format(res["chain"]),
                               "{:,}".format(res["conductor"]), "{:,}".format(res["gold"]), mode, self.s.key_stop)):
                return
            opts["evolve"] = pieces
        if kind == "formation":
            fm = pieces or {}
            if fm.get("confirmed"):
                opts["formation"] = fm
            else:
                mode = "asks you before Confirm, before the first Equip/Mount of each doll and before Save Preset" \
                    if opts["supervise"] >= SUPERVISE_DECISIONS \
                    else "HANDS-FREE: it doesn't ask before Confirm or Save Preset"
                if fm.get("only_doll"):
                    only = fm["only_doll"]
                    only_slot = fm.get("only_slot") or "?"
                    what = ("CHECK ONLY for %s: reads her weapon, attachments, keys, Growth Data and Fire Control "
                            "without changing anything." % only) if fm["mode"] == "check" else (
                        "Skips Select Dolls and updates ONLY %s (weapon, attachments, keys, Growth Data and Fire "
                        "Control), leaving the other 5 dolls untouched, then presses Save Preset.\n\nMode (Run tab): %s."
                        % (only, mode))
                    if not messagebox.askyesno(
                            TITLE, "Update ONLY %s (slot %s of %s) -> game preset %d.\n\nOpen the Formation screen and "
                                   "any preset (the app presses the arrows to reach preset %d).\n\n%s\n\n"
                                   "Stop any time with %s or by pushing the mouse into a screen corner. Start?" % (
                                       only, only_slot, fm["formation"], fm["preset"], fm["preset"], what,
                                       self.s.key_stop)):
                        return
                    opts["formation"] = fm
                else:
                    gear_txt = ("\n\nThen, per doll: clicks her card's weapon box, finds the planned weapon in her list "
                                "(Grade order) and presses Equip if needed, then for each attachment slot sets the filter "
                                "(calibrated or not, Locked, her set), reads the pieces until one matches the plan exactly "
                                "(name, stats, values) and presses Mount if needed; closes her editor with X. A planned "
                                "piece it can't find is skipped and reported. If a piece sits on a teammate, it presses "
                                "Swap and confirms the Notice. Then the Neural Helix tab: Fixed Keys, her Expansion "
                                "(Peak) Key, Affinity and Universal Keys. Then Remolding (6 Growth Data slots) and "
                                "Fire Control Presets (APC share code).")
                    if fm["mode"] == "check":
                        what = ("CHECK ONLY: the app reads the preset (and Select Dolls if the cards differ) and tells you "
                                "how it differs from the plan. Nothing is equipped, mounted, pasted or saved.")
                    else:
                        what = ("If the cards differ from the plan, the app opens Select Dolls, taps the numbered dolls off "
                                "(highest number first), taps the plan's dolls on in slot order, presses Confirm and closes "
                                "the Refitting Room popup with X (never Synchronize).%s\n\nLast it presses Save Preset and "
                                "Confirm on the Notice (never 'Don't show this again').\n\nMode (Run tab): %s."
                                % (gear_txt if fm["mode"] == "full" else "", mode))
                    if not messagebox.askyesno(
                            TITLE, "%s -> game preset %d: %s.\n\nOpen the Formation screen and any preset (the app "
                                   "presses the arrows to reach preset %d; it never renames presets).\n\n%s\n\n"
                                   "Stop any time with %s or by pushing the mouse into a screen corner. Start?" % (
                                       fm["formation"], fm["preset"], ", ".join("%d %s" % (i, d) for i, d in
                                                                                enumerate([x for x in fm["dolls"] if x], 1)),
                                       fm["preset"], what, self.s.key_stop)):
                        return
                    opts["formation"] = fm
        if kind == "formations_batch":
            items = (pieces or {}).get("items") or []
            if not items:
                return
            lines = "\n".join("%d. Preset %d - %s (%s)" % (i, it["preset"], it["formation"], it["mode"])
                              for i, it in enumerate(items, 1))
            if not messagebox.askyesno(
                    TITLE, "Sync %d preset%s in one run:\n\n%s\n\nOpen the Formation screen on any preset first. "
                           "Stop any time with %s or by pushing the mouse into a screen corner. Start?" % (
                               len(items), "" if len(items) == 1 else "s", lines, self.s.key_stop)):
                return
            opts["batch"] = items
        if kind == "rescan":
            last = self.db.latest_scan_with_pieces()
            if last is None:
                messagebox.showinfo(TITLE, "There's no Storeroom scan yet. Run a full scan (Scan all) first.")
                return
            if not messagebox.askyesno(
                    TITLE, "Quick re-scan from scan #%d (%s, %d pieces).\n\nOpen Storeroom > Weapon Attachments "
                           "(Acquisition Order), or leave a piece open in the calibration screen: the app goes back "
                           "to the Storeroom first.\n\nThe app sets the filter to Adjusted + Locked and reads every "
                           "calibrated piece, then sets it back to Locked only and reads any pieces locked since the "
                           "scan. It checks they line up with the scan and saves a new scan with the values the "
                           "game shows now; the planner and the Upgrade queue use it. Read only: nothing is calibrated, "
                           "locked, equipped or dismantled.\n\nIf you unlocked or dismantled locked pieces since the "
                           "scan, run a full scan instead.\n\nStart?" % (last["id"], last["started"], last["pieces"])):
                return
        if kind == "calibrate" and opts["supervise"] == SUPERVISE_NONE:
            if not messagebox.askyesno(TITLE, "Hands-free: the app will run batches on the open piece without asking "
                                              "you, until the piece is done, capped, a limit is reached, or "
                                              "anything looks wrong.\n\nStop any time with %s or by pushing the "
                                              "mouse into a screen corner.\n\nStart?" % self.s.key_stop):
                return
        self._clear_log()
        self.v_ask.set("")
        self.l_ask.pack_forget()
        if kind in ("pieces", "extreme", "rescan", "evolve", "formation", "formations_batch"):
            self.nb.select(0)                       # the Run tab shows the questions and the status
        self.v_state.set({"check": "Checking the setup...", "watch": "Watching (no clicks). Press Stop to end.",
                          "click": "Click test running...", "calibrate": "Calibrating...",
                          "pieces": "Finding and calibrating %d piece%s... Stop with %s." % (
                              len((pieces or {}).get("targets") or []),
                              "" if len((pieces or {}).get("targets") or []) == 1 else "s", self.s.key_stop),
                          "extreme": "Extreme Calibration (%s) on %d piece%s... Stop with %s." % (
                              "hands-free" if opts["supervise"] == SUPERVISE_NONE else "supervised",
                              len((pieces or {}).get("targets") or []),
                              "" if len((pieces or {}).get("targets") or []) == 1 else "s", self.s.key_stop),
                          "rescan": "Quick re-scan of the calibrated pieces (read only)... Stop with %s." % (
                              self.s.key_stop),
                          "keyscan": "Scanning the keys (read only)... Take the mouse or press %s to pause, %s to "
                                     "stop." % (self.s.key_pause, self.s.key_stop),
                          "catalog": "Scanning Storeroom catalog (read only, tab%s %s)... Take the mouse or press %s "
                                     "to pause, %s to stop." % (
                                         "" if len(opts.get("catalog_tabs") or []) == 1 else "s",
                                         ",".join(str(t) for t in (opts.get("catalog_tabs") or [])),
                                         self.s.key_pause, self.s.key_stop),
                          "evolve": "Evolving keys... Stop with %s." % self.s.key_stop,
                          "formation": "Setting up a preset... Stop with %s." % self.s.key_stop,
                          "formations_batch": "Syncing %d preset%s... Stop with %s." % (
                              len((pieces or {}).get("items") or []),
                              "" if len((pieces or {}).get("items") or []) == 1 else "s", self.s.key_stop),
                          "scan_new": "Scanning NEW locked attachments only (stops after 4 consecutive matches)... "
                                      "Take the mouse or press %s to pause, %s to stop." % (
                                          self.s.key_pause, self.s.key_stop),
                          "scan": "Scanning the Storeroom (read only)%s... Take the mouse or press %s to pause, "
                                  "%s to stop." % (", continuing the last scan" if opts["scan_resume"] else "",
                                                   self.s.key_pause, self.s.key_stop)}[kind])
        self._run_started = time.time()
        self.v_elapsed.set("00:00")
        self.pb.start(14)
        self.worker = threading.Thread(target=self._work, args=(kind, desk, opts), name="run-" + kind, daemon=True)
        self.worker.start()
        self._set_buttons()

    # ---- the worker -----------------------------------------------------------------------------
    def _work(self, kind: str, desk, opts: dict) -> None:
        log = StepLog(self.s.runs_dir, {"click": "clicktest", "pieces": "findcal", "evolve": "keyevolve",
                                        "extreme": "extreme", "formations_batch": "formbatch",
                                        "scan_new": "scannew"}.get(kind, kind),
                      save_shots=self.s.screenshots,
                      jpeg_quality=self.s.jpeg_quality)
        self.q.put(("logdir", log.dir))
        log.listeners.append(lambda line: self.q.put(("log", line)))
        log.kind_listeners.append(lambda k, m: self.q.put(("kind", k, m)))
        outcome = ""
        ctrl = None
        try:
            ctrl = Controller(desk, self.ocr, log, stop_key=self.s.key_stop, go_key=self.s.key_go,
                              pace=(self.s.pace_min, self.s.pace_max), pause_key=self.s.key_pause)
            self.ctrl = ctrl
            runner = Runner(ctrl, self.s, log, db=self.db, on_status=lambda d: self.q.put(("status", d)))
            if kind == "check":
                outcome = self._check(desk, log)
            elif kind == "watch":
                outcome = runner.watch()
            elif kind == "click":
                outcome = runner.click_test()
            elif kind == "scan":
                outcome = runner.scan_storeroom(opts["scan_limit"] or None, opts["scan_resume"], new_only=False)
            elif kind == "scan_new":
                outcome = runner.scan_storeroom(limit=None, resume=False, new_only=True)
            elif kind == "rescan":
                outcome = runner.rescan_calibrated()
            elif kind == "keyscan":
                from . import keys as K
                scope = {"Attribute only": K.ATTRIBUTE, "Skill only": K.SKILL,
                         "Affinity only": K.AFFINITY}.get(self.v_keyscope.get())
                outcome = runner.scan_keys(only_kind=scope)
            elif kind == "catalog":
                outcome = runner.scan_catalog(opts.get("catalog_tabs"),
                                              skip_weapon_fodder=opts.get("catalog_skip_fodder", True),
                                              merge_existing=True)
            elif kind == "formation":
                fm = opts["formation"]
                outcome = runner.setup_formation(fm["formation"], fm["preset"], fm["dolls"], fm["mode"],
                                                 opts["supervise"], fm.get("gear"),
                                                 skip_dolls=bool(fm.get("skip_dolls")))
            elif kind == "formations_batch":
                outcome = runner.setup_formations_batch(opts["batch"], opts["supervise"])
            elif kind == "evolve":
                outcome = runner.evolve_keys(opts["evolve"]["items"], opts["supervise"], opts["evolve"]["reserve"])
            elif kind == "pieces":
                outcome = runner.calibrate_pieces(opts["pieces"]["scan_id"], opts["pieces"]["targets"],
                                                  opts["supervise"])
            elif kind == "extreme":
                outcome = runner.extreme_calibrate_pieces(opts["extreme"]["scan_id"], opts["extreme"]["targets"],
                                                          supervise=opts["supervise"])
            else:
                outcome = runner.calibrate(opts["supervise"], opts["max_batches"] or None)
        except Exception as e:
            log.step("error", traceback.format_exc())
            outcome = "STOPPED, unexpected problem: %s: %s" % (type(e).__name__, e)
        finally:
            if ctrl is not None:
                ctrl.stop_watchdog()
            log.close(outcome)
            self.q.put(("done", outcome))

    def _check(self, desk, log) -> str:
        f = desk.grab()
        sid = SC.identify(f.img, self.ocr)
        log.step("check", "screen: %s" % sid.name, img=f.img, png=True)
        notes = ["the game shows: %s" % sid.name]
        if hasattr(desk, "input_problem"):
            p = desk.input_problem()
            notes.append(p if p else "clicks will reach the game")
        if sid.name == SC.UNKNOWN:
            notes.append("open an attachment's calibration screen to see it recognized")
        return "setup check: " + "; ".join(notes)

    # ---- queue polling (main thread) --------------------------------------------------------------
    def _poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        if self._run_started is not None and self.busy:
            dt = int(time.time() - self._run_started)
            self.v_elapsed.set("%02d:%02d" % (dt // 60, dt % 60))
        self.root.after(100, self._poll)

    def _handle(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "call":                          # a background job's result, run on the main thread
            msg[1]()
        elif kind == "ocr":
            self.ocr = msg[1]
            self.v_ocr.set(msg[2])
            self._set_buttons()
        elif kind == "logdir":
            self.last_log_dir = msg[1]
        elif kind == "log":
            self._append_log(msg[1])
        elif kind == "kind":
            k, m = msg[1], msg[2]
            if k == "ask":
                self.v_ask.set("Waiting for you: " + m)
                self.l_ask.pack(fill="x", pady=(10, 0), after=self.b_go.master)
                self.root.bell()
            elif k == "ok":
                self.v_ask.set("")
                self.l_ask.pack_forget()
            elif k in ("decide", "click", "scroll", "check", "read", "info", "judge"):
                self.v_last.set("Last step: " + m[:300])
        elif kind == "status":
            d = msg[1]
            piece_lbl = str(d.get("piece", ""))
            self.v_piece.set("Piece: %s%s" % (piece_lbl, (
                "  (stop at %s%%%s)" % (d["stop"], "" if d.get("eligible") else ", not every stat at 100%+ yet")
                if d.get("stop") else "")))
            if piece_lbl in ("Storeroom scan", "New attachments scan", "Storeroom catalog", "Key scan",
                             "quick re-scan") or piece_lbl.startswith("Preset "):
                self.v_session.set(d.get("note", ""))
            elif piece_lbl == "Extreme Calibration":
                self.v_session.set("%s. This run: %d gold chips, %s gold" % (
                    d.get("note", ""), d.get("rolls_session", 0), E.fmt(d.get("gold_session", 0))))
            elif piece_lbl.startswith("finding"):
                self.v_session.set("%s. This run: %d rolls, %s gold" % (
                    d.get("note", ""), d.get("rolls_session", 0), E.fmt(d.get("gold_session", 0))))
            else:
                self.v_session.set("This run: %d rolls, %s gold" % (d.get("rolls_session", 0),
                                                                     E.fmt(d.get("gold_session", 0))))
        elif kind == "done":
            self.last_outcome = msg[1]
            self.v_state.set("Finished: " + msg[1])
            self.v_ask.set("")
            self.l_ask.pack_forget()
            self.pb.stop()
            self._run_started = None
            self.ctrl = None
            self.worker = None
            self._set_buttons()
            self.refresh_attachments()
            self.refresh_keys()
            if self.planner is not None:
                try:
                    self.planner.refresh(force_db=True)
                except Exception:
                    traceback.print_exc()

    @staticmethod
    def _is_milestone(line: str) -> bool:
        """Keep high-level steps when 'Milestones only' is checked (hides noisy per-tile click/scroll/check lines)."""
        return any(tag in line for tag in (" [start] ", " [result] ", " [info] ", " [decide] ",
                                           " [ask] ", " [ok] ", " [error] ", " [judge] ", " [note] ", " [paste] "))

    def _refill_log(self) -> None:
        t = self.t_log
        t.configure(state="normal")
        t.delete("1.0", "end")
        only = self.v_log_milestones.get()
        for ln in self._log_lines:
            if not only or self._is_milestone(ln):
                t.insert("end", ln + "\n")
        t.see("end")
        t.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        self._log_lines.append(line)
        if len(self._log_lines) > 5000:
            self._log_lines = self._log_lines[-4000:]
        if self.v_log_milestones.get() and not self._is_milestone(line):
            return
        t = self.t_log
        t.configure(state="normal")
        t.insert("end", line + "\n")
        n = int(t.index("end-1c").split(".")[0])
        if n > 5000:
            t.delete("1.0", "%d.0" % (n - 4000))
        t.see("end")
        t.configure(state="disabled")

    def _clear_log(self) -> None:
        self._log_lines.clear()
        self.t_log.configure(state="normal")
        self.t_log.delete("1.0", "end")
        self.t_log.configure(state="disabled")

    def _on_close(self) -> None:
        if self.busy:
            if not messagebox.askyesno(TITLE, "A run is still going. Stop it and close?"):
                return
            self.stop()
            self.worker.join(timeout=5)
        self._save_ui_state()
        self.root.destroy()


def run_gui(settings, desk_factory, ocr_factory, db: Optional[Db] = None) -> None:
    root = tk.Tk()
    App(root, settings, desk_factory, ocr_factory, db)
    root.mainloop()