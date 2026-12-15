"""Planner and Upgrade queue tabs. They plan from the latest Storeroom scan; you equip the kits by hand from
the formation screen or run Formation Setup / Calibrate / Extreme Calibrate / Key Evolution directly.

Planner: the formations (6 slots: 5 deploy + sustain), each doll's kit (with dedicated Attachments, Keys,
Growth Data and Fire Control sub-tabs, visible Set column, and top 7 ranked pieces per attachment slot).
Best-in-slot sets only: when no full set of her best set is free for her, her set slots
show "(empty: use off piece until farmed)" and nothing of that set is recommended, queued or calibrated.
Keys sub-tab: color-codes every slotted key (orange/red = 2 locked rows, needs upgrading; amber = 1 locked row,
almost done; blue = boost to 5.0%, green = ✓ Maxed) and adds Evolve this key / Evolve doll's keys /
Evolve team keys buttons.
Upgrade queue: team tabs + Show all + quick type filter (All / Keys to upgrade / Calibrate / Extreme / Hide done),
live selection cost readout, and Evolve all K in view.
"""
from __future__ import annotations

import copy
import os
import threading
import traceback
from typing import Dict, List, Optional, Sequence, Tuple

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from . import keyplan as KP
from . import planner as P
from . import stats as S
from . import theme as T


def state_path(settings) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(settings.db_path)), "planner.json")


def _stats_short(p: P.Piece) -> str:
    return p.describe_stats()


def _set_label(p: Optional[P.Piece], fallback_set: Optional[str] = None, is_muzzle: bool = False) -> str:
    if p is not None:
        return "Muzzle (no set)" if p.four else (p.set_name or "no set")
    if is_muzzle:
        return "Muzzle (no set)"
    return fallback_set or ""


def _key_urgency(ev: KP.EvolveItem) -> str:
    """'unupgraded' (2 locked rows), 'partial' (1 locked row), or 'boost' (unlocked stats under 5.0%)."""
    if hasattr(ev, "urgency"):
        return str(ev.urgency)
    n_u = len(getattr(ev, "unlocks", ()) or ())
    return "unupgraded" if n_u >= 2 else ("partial" if n_u == 1 else "boost")


def _key_badge(ev: KP.EvolveItem) -> str:
    """Short status badge for an EvolveItem."""
    if hasattr(ev, "status_badge"):
        return str(ev.status_badge)
    urg = _key_urgency(ev)
    if urg == "unupgraded":
        return "NEEDS UPGRADE (2 locked)"
    if urg == "partial":
        return "ALMOST DONE (1 locked)"
    return "BOOST TO 5.0%"


def _key_tag(ev: KP.EvolveItem) -> str:
    urg = _key_urgency(ev)
    if urg == "unupgraded":
        return "key_need"
    if urg == "partial":
        return "key_part"
    return "key_boost"


def _evolve_items_for_doll(kp: Optional[KP.KeyPlan], formation: str, doll: str) -> List[KP.EvolveItem]:
    """Return EvolveItems actually slotted on `doll` inside `formation` (deduplicated, in queue order)."""
    if kp is None or kp.scan is None:
        return []
    if hasattr(kp, "evolve_for_in"):
        return list(kp.evolve_for_in(formation, doll))
    dk = kp.for_doll(formation, doll) or kp.any_for(doll)
    if dk is None:
        return []
    mine = {k.pos for k in dk.common if k is not None}
    return [e for e in kp.evolve if e.key.pos in mine]


def _configure_key_tags(tv: ttk.Treeview) -> None:
    """Configure high-contrast color tags for key upgrade states without assuming extra theme constants."""
    amber = getattr(T, "AMBER", "#f0b849")
    need_fg = getattr(T, "ACCENT", "#ff8a4c")
    tv.tag_configure("key_need", foreground=need_fg, font=(T.FONT, T.BASE, "bold"))
    tv.tag_configure("key_part", foreground=amber, font=(T.FONT, T.BASE, "bold"))
    tv.tag_configure("key_boost", foreground=T.BLUE)
    tv.tag_configure("key_done", foreground=T.GREEN)


class PlannerTabs:
    def __init__(self, nb: ttk.Notebook, app) -> None:
        self.app = app
        self.path = state_path(app.s)
        self.load_note = ""
        try:
            self.st = P.load_state(self.path)
        except Exception as e:                       # a broken file must not stop the app
            self.st = P.default_state()
            self.load_note = "planner.json couldn't be read (%s), so the defaults are in use" % e
        self.plan: Optional[P.Plan] = None
        self.kplan: Optional[KP.KeyPlan] = None
        self.key_rows: Dict[str, KP.EvolveItem] = {}
        self.extreme_rows: Dict[str, P.ExtremeItem] = {}
        self.sel_doll: Optional[str] = None
        self.sel_slot: Optional[str] = None
        self.sel_form: Optional[Tuple[int, int]] = None
        self.kit_rows: Dict[str, str] = {}
        self.cand_rows: Dict[str, P.Eval] = {}
        self.queue_rows: Dict[str, P.QueueItem] = {}
        self.dialog: Optional[tk.Toplevel] = None
        self.pics = getattr(app, "portraits", None) or T.Portraits(app.root)
        ui_st = getattr(app, "_ui_state", None) or {}
        saved_form = ui_st.get("cur_form", 0)
        self.cur_form = int(saved_form) if isinstance(saved_form, int) and 0 <= saved_form < len(self.st.get("formations", [])) else 0
        self.v_team = tk.IntVar(value=self.cur_form)
        self.cards: List[dict] = []
        self._queue_dirty = False
        self._scan_dirty = False
        self._growth_job: Optional[str] = None
        self._growth_gen = 0
        self.key_kit_hints: Dict[str, str] = {}
        self.key_kit_map: Dict[str, Tuple[str, object]] = {}
        self.v_qfilter = tk.StringVar(value="all")   # all | keys | cal | ext | active
        fp = ttk.Frame(nb, padding=10)
        fq = ttk.Frame(nb, padding=10)
        self._tab_frame_p = fp
        self._tab_frame_q = fq
        nb.add(fp, text="Planner")
        nb.add(fq, text="Upgrade queue")
        nb.bind("<<NotebookTabChanged>>", self._on_main_tab_changed, add="+")
        self._build_planner(fp)
        self._build_queue(fq)
        saved_qt = ui_st.get("q_team")
        if isinstance(saved_qt, int) and (-1 <= saved_qt < len(self.st.get("formations", []))):
            self.q_team = saved_qt
        self.refresh()

    def _on_main_tab_changed(self, _e=None) -> None:
        """Lazily rebuild Attachments (1,500+ rows) and Upgrade queue only when the user opens those tabs."""
        if self.plan is None:
            return
        try:
            cur = self.app.nb.select()
            tab_text = self.app.nb.tab(cur, "text")
        except Exception:
            return
        if tab_text == "Planner":
            self._ensure_sash()
        elif tab_text == "Upgrade queue" and self._queue_dirty:
            self._queue_dirty = False
            self._fill_queue()
        elif tab_text == "Attachments" and self._scan_dirty:
            self._scan_dirty = False
            if hasattr(self.app, "_fill_scan"):
                self.app._fill_scan()

    def _ensure_sash(self, _e=None) -> None:
        """Keep the left Teams pane visible even on narrower windows or after starting on another tab."""
        def _fix() -> None:
            try:
                w = self.pw.winfo_width()
                if w < 600:
                    return
                cur = self.pw.sashpos(0)
                if cur < 320 or cur > w - 320:
                    self.pw.sashpos(0, max(440, min(int(w * 0.46), w - 460)))
            except Exception:
                pass
        self.app.root.after(40, _fix)

    # ---- layout ---------------------------------------------------------------------------------
    @staticmethod
    def _make_kpi(parent, title: str, val_style: str = "KpiVal.TLabel") -> Tuple[tk.StringVar, tk.StringVar]:
        card = ttk.Frame(parent, style="Kpi.TFrame", padding=(10, 5))
        card.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Label(card, text=title.upper(), style="KpiTitle.TLabel").pack(anchor="w")
        v_main = tk.StringVar(value="-")
        v_sub = tk.StringVar(value="")
        ttk.Label(card, textvariable=v_main, style=val_style).pack(anchor="w")
        ttk.Label(card, textvariable=v_sub, style="KpiSub.TLabel").pack(anchor="w")
        return v_main, v_sub

    def _build_planner(self, f: ttk.Frame) -> None:
        top = ttk.Frame(f)
        top.pack(fill="x")
        btns = ttk.Frame(top)
        btns.pack(side="left", padx=(0, 10))
        ttk.Button(btns, text="Refresh plan", command=lambda: self.refresh(force_db=True)).pack(fill="x")
        ttk.Button(btns, text="Quick re-scan", command=self.quick_rescan).pack(fill="x", pady=(4, 0))
        kpis = ttk.Frame(top)
        kpis.pack(side="left", fill="x", expand=True)
        self.v_pk_scan, self.v_pk_scan_s = self._make_kpi(kpis, "Attachments Scan", "KpiVal.TLabel")
        self.v_pk_keys, self.v_pk_keys_s = self._make_kpi(kpis, "Keys Scan", "KpiBlue.TLabel")
        self.v_pk_queue, self.v_pk_queue_s = self._make_kpi(kpis, "Calibrate Queue", "KpiAmber.TLabel")
        self.v_pk_ext, self.v_pk_ext_s = self._make_kpi(kpis, "Extreme Ready", "KpiAccent.TLabel")
        self.v_info = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.v_info, wraplength=1200, justify="left", style="Muted.TLabel").pack(
            anchor="w", pady=(4, 0))

        pw = ttk.PanedWindow(f, orient="horizontal")
        pw.pack(fill="both", expand=True, pady=(6, 0))
        self.pw = pw
        pw.bind("<Map>", self._ensure_sash, add="+")
        left = ttk.Frame(pw)
        right = ttk.Frame(pw)
        pw.add(left, weight=5)
        pw.add(right, weight=6)

        ttk.Label(left, text="Teams", style="Title.TLabel").pack(anchor="w")
        self.f_teams = ttk.Frame(left)
        self.f_teams.pack(fill="x", pady=(6, 4))
        cm_row = ttk.Frame(left)
        cm_row.pack(fill="x", pady=(0, 4))
        ttk.Label(cm_row, text="Content mode:").pack(side="left")
        self.cb_content = ttk.Combobox(cm_row, width=20, state="readonly",
                                       values=("Bossing / Gunsmoke", "General Content"))
        self.cb_content.pack(side="left", padx=6)
        self.cb_content.bind("<<ComboboxSelected>>", lambda e: self.set_formation_content())
        self.v_content_note = tk.StringVar(value="")
        ttk.Label(cm_row, textvariable=self.v_content_note, style="Muted.TLabel").pack(side="left", padx=(4, 0))
        self.v_team_info = tk.StringVar(value="")
        ttk.Label(left, textvariable=self.v_team_info, style="Muted.TLabel", wraplength=540, justify="left").pack(
            anchor="w", pady=(0, 4))
        grid = ttk.Frame(left)
        grid.pack(fill="both", expand=True)
        for c in range(2):
            grid.columnconfigure(c, weight=1, uniform="cards")
        for j in range(6):
            self.cards.append(self._make_card(grid, j))
            self.cards[-1]["frame"].grid(row=j // 2, column=j % 2, sticky="nsew", padx=3, pady=3)

        fr = ttk.Frame(left)
        fr.pack(fill="x", pady=(4, 0))
        ttk.Button(fr, text="New", command=self.new_formation).pack(side="left")
        ttk.Button(fr, text="Duplicate", command=self.duplicate_formation).pack(side="left", padx=4)
        ttk.Button(fr, text="Rename", command=self.rename_formation).pack(side="left")
        ttk.Button(fr, text="Rank", command=self.rank_formation).pack(side="left", padx=4)
        ttk.Button(fr, text="Delete", command=self.delete_formation).pack(side="left")
        fr2 = ttk.Frame(left)
        fr2.pack(fill="x", pady=(4, 0))
        ttk.Button(fr2, text="Fielded together...", command=self.edit_groups).pack(side="left")
        ttk.Button(fr2, text="Upgrade list...", command=self.edit_investment).pack(side="left", padx=4)
        ttk.Button(fr2, text="Update this doll...", command=self.update_one_doll_in_game).pack(side="left")
        ttk.Button(fr2, text="Set up in game...", style="Accent.TButton", command=self.setup_in_game).pack(
            side="left", padx=(4, 0))
        ttk.Button(fr2, text="Sync all...", command=self.sync_all_presets).pack(side="left", padx=(4, 0))

        ed = ttk.LabelFrame(left, text="Change the selected slot", padding=6)
        ed.pack(fill="x", pady=(6, 0))
        ttk.Label(ed, text="Doll").grid(row=0, column=0, sticky="w")
        self.cb_doll = ttk.Combobox(ed, width=18, state="readonly")
        self.cb_doll.grid(row=0, column=1, sticky="w", padx=4)
        self.cb_doll.bind("<<ComboboxSelected>>", lambda e: self._on_doll_picked())
        ttk.Label(ed, text="Weapon").grid(row=0, column=2, sticky="w")
        self.cb_weapon = ttk.Combobox(ed, width=22, state="readonly")
        self.cb_weapon.grid(row=0, column=3, sticky="w", padx=4)
        row = ttk.Frame(ed)
        row.grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Button(row, text="Set slot", command=self.set_slot).pack(side="left")
        ttk.Button(row, text="Empty slot", command=self.empty_slot).pack(side="left", padx=4)
        ttk.Button(row, text="Auto weapons", command=self.auto_weapons).pack(side="left", padx=4)
        ttk.Button(row, text="Reset formations", command=self.reset_formations).pack(side="left", padx=4)

        # ---- Right pane: compact doll header + separated loadout sub-tabs -------------------------
        head = ttk.Frame(right)
        head.pack(fill="x")
        self.l_kit_pic = ttk.Label(head)
        self.l_kit_pic.pack(side="left", padx=(0, 10))
        hb = ttk.Frame(head)
        hb.pack(side="left", fill="x", expand=True)
        hrow1 = ttk.Frame(hb)
        hrow1.pack(fill="x")
        self.v_kit_name = tk.StringVar(value="")
        ttk.Label(hrow1, textvariable=self.v_kit_name, style="Title.TLabel").pack(side="left")
        self.v_kit_meta = tk.StringVar(value="")
        ttk.Label(hrow1, textvariable=self.v_kit_meta, style="Muted.TLabel").pack(side="left", padx=(10, 0))
        self.v_kit = tk.StringVar(value="Pick a doll on the left.")
        ttk.Label(hb, textvariable=self.v_kit, wraplength=640, justify="left").pack(anchor="w", pady=(2, 2))
        trow = ttk.Frame(hb)
        trow.pack(fill="x")
        ttk.Label(trow, text="Tag").pack(side="left")
        self.cb_role = ttk.Combobox(trow, width=27, state="readonly", values=[P.ROLE_TEXT[r] for r in P.ROLES])
        self.cb_role.pack(side="left", padx=6)
        self.cb_role.bind("<<ComboboxSelected>>", lambda e: self.set_role())

        self.nb_kit = ttk.Notebook(right)
        self.nb_kit.pack(fill="both", expand=True, pady=(8, 0))
        f_att = ttk.Frame(self.nb_kit, padding=8)
        f_key = ttk.Frame(self.nb_kit, padding=8)
        f_gd = ttk.Frame(self.nb_kit, padding=8)
        f_apc = ttk.Frame(self.nb_kit, padding=8)
        self.nb_kit.add(f_att, text="Attachments")
        self.nb_kit.add(f_key, text="Keys")
        self.nb_kit.add(f_gd, text="Growth Data")
        self.nb_kit.add(f_apc, text="Fire Control")

        # Sub-tab 1: Attachments (with dedicated Set column)
        srow = ttk.Frame(f_att)
        srow.pack(fill="x", pady=(0, 4))
        ttk.Label(srow, text="Set").pack(side="left")
        self.cb_set = ttk.Combobox(srow, width=20, state="readonly")
        self.cb_set.pack(side="left", padx=4)
        ttk.Button(srow, text="Use this set", command=self.use_set).pack(side="left")
        ttk.Button(srow, text="Let the planner pick", command=self.auto_set).pack(side="left", padx=4)
        self.v_att_note = tk.StringVar(value="")
        ttk.Label(f_att, textvariable=self.v_att_note, style="Muted.TLabel", wraplength=640, justify="left").pack(
            anchor="w", pady=(0, 4))
        self.tv_kit = ttk.Treeview(f_att, columns=("slot", "set", "piece", "stats", "state", "plan", "shared"),
                                   show="headings", height=4)
        for c, w, t in (("slot", 80, "Slot"), ("set", 85, "Set"), ("piece", 120, "Piece"),
                        ("stats", 140, "Stats (boost)"), ("state", 100, "State"), ("plan", 85, "Plan"),
                        ("shared", 70, "Also used by")):
            self.tv_kit.heading(c, text=t)
            self.tv_kit.column(c, width=w, minwidth=40, anchor="w")
        self.tv_kit.pack(fill="x")
        T.tag_rows(self.tv_kit)
        self.tv_kit.bind("<<TreeviewSelect>>", self._on_kit)

        self.v_cand = tk.StringVar(value="Click an attachment slot above to see the top 7 pieces for it.")
        ttk.Label(f_att, textvariable=self.v_cand, wraplength=640, justify="left").pack(anchor="w", pady=(8, 2))
        self.tv_cand = ttk.Treeview(f_att, columns=("n", "set", "piece", "stats", "state", "why"),
                                    show="headings", height=6)
        for c, w, t in (("n", 26, "#"), ("set", 82, "Set"), ("piece", 120, "Piece"),
                        ("stats", 150, "Stats (boost)"), ("state", 88, "State"), ("why", 160, "Why this rank")):
            self.tv_cand.heading(c, text=t)
            self.tv_cand.column(c, width=w, minwidth=26, anchor="w")
        self.tv_cand.pack(fill="both", expand=True)
        T.tag_rows(self.tv_cand)
        self.tv_cand.bind("<<TreeviewSelect>>", self._on_cand)
        brow = ttk.Frame(f_att)
        brow.pack(fill="x", pady=(6, 0))
        ttk.Button(brow, text="Use this piece for her", command=self.pin_piece).pack(side="left")
        ttk.Button(brow, text="Unpin", command=self.unpin).pack(side="left", padx=4)
        ttk.Button(brow, text="Add to queue", command=self.add_to_queue).pack(side="left")
        ttk.Button(brow, text="Extreme done / undo", command=self.toggle_extreme_done).pack(side="left", padx=4)
        ttk.Button(brow, text="Extreme calibrate", command=self.extreme_calibrate_this).pack(
            side="right", padx=(4, 0))
        ttk.Button(brow, text="Calibrate this piece", style="Accent.TButton", command=self.calibrate_this).pack(
            side="right")
        ttk.Label(f_att, text="How to find it in the game", style="H.TLabel").pack(anchor="w", pady=(6, 2))
        self.t_hint = tk.Text(f_att, height=3, wrap="word")
        self.t_hint.pack(fill="x")
        self.t_hint.configure(state="disabled")

        # Sub-tab 2: Keys (Fixed, Expansion, Affinity, Common - clear upgrade status + evolution buttons)
        self.v_key_summary = tk.StringVar(value="Pick a doll on the left to see her Neural Helix keys.")
        ttk.Label(f_key, textvariable=self.v_key_summary, wraplength=680, justify="left").pack(
            anchor="w", pady=(0, 6))
        self.tv_key_kit = ttk.Treeview(f_key, columns=("slot", "piece", "stats", "state", "plan", "shared"),
                                       show="headings", height=9)
        for c, w, t in (("slot", 85, "Key Slot"), ("piece", 120, "Key Name"), ("stats", 135, "Current Stats"),
                        ("state", 150, "Upgrade Status"), ("plan", 85, "Upgrade Plan"), ("shared", 75, "Also used by")):
            self.tv_key_kit.heading(c, text=t)
            self.tv_key_kit.column(c, width=w, minwidth=40, anchor="w")
        self.tv_key_kit.pack(fill="both", expand=True)
        T.tag_rows(self.tv_key_kit)
        self.tv_key_kit.tag_configure("fixed", foreground=T.MUTED)
        self.tv_key_kit.tag_configure("peak", foreground=T.PURPLE)
        self.tv_key_kit.tag_configure("aff", foreground=T.GREEN)
        self.tv_key_kit.tag_configure("common", foreground=T.BLUE)
        _configure_key_tags(self.tv_key_kit)
        self.tv_key_kit.bind("<<TreeviewSelect>>", self._on_key_kit)
        self.tv_key_kit.bind("<Double-1>", lambda _e: self.evolve_this_key())
        kbrow = ttk.Frame(f_key)
        kbrow.pack(fill="x", pady=(6, 0))
        ttk.Button(kbrow, text="Set Fixed Keys...", command=self.edit_fixed_keys).pack(side="left")
        ttk.Button(kbrow, text="Evolve team keys", command=self.evolve_team_keys).pack(side="right")
        self.b_evolve_doll = ttk.Button(kbrow, text="Evolve doll's keys", style="Accent.TButton",
                                        command=self.evolve_doll_keys)
        self.b_evolve_doll.pack(side="right", padx=(0, 6))
        ttk.Button(kbrow, text="Evolve selected key", command=self.evolve_this_key).pack(side="right", padx=(0, 6))
        ttk.Label(f_key, text="Key details & location (double-click any ⚠ key row to evolve it)",
                  style="H.TLabel").pack(anchor="w", pady=(8, 2))
        self.t_key_hint = tk.Text(f_key, height=4, wrap="word")
        self.t_key_hint.pack(fill="x")
        self.t_key_hint.configure(state="disabled")

        # Sub-tab 3: Growth Data (Remolding)
        gd_top = ttk.Frame(f_gd)
        gd_top.pack(fill="x", pady=(0, 6))
        ttk.Label(gd_top, text="Core Level").pack(side="left")
        self.cb_core = ttk.Combobox(gd_top, width=18, state="readonly",
                                    values=("Lv.60 (Blossom)", "Lv.45 (Bud)", "Lv.30 (Shoot)"))
        self.cb_core.pack(side="left", padx=6)
        self.cb_core.bind("<<ComboboxSelected>>", lambda e: self.set_core_level())
        self.v_gd_summary = tk.StringVar(value="Import inventory.json on the Growth Data tab to plan her 6 pieces.")
        ttk.Label(f_gd, textvariable=self.v_gd_summary, wraplength=640, justify="left").pack(
            anchor="w", pady=(0, 6))
        self.tv_gd_kit = ttk.Treeview(f_gd, columns=("slot", "piece", "substats", "tier", "plan", "equipped"),
                                      show="headings", height=6)
        for c, w, t in (("slot", 95, "Slot"), ("piece", 140, "Main Effect"), ("substats", 165, "Substats"),
                        ("tier", 65, "Tier"), ("plan", 55, "Action"), ("equipped", 80, "Equipped on")):
            self.tv_gd_kit.heading(c, text=t)
            self.tv_gd_kit.column(c, width=w, minwidth=40, anchor="w")
        self.tv_gd_kit.pack(fill="x")
        T.tag_rows(self.tv_gd_kit)
        self.tv_gd_kit.tag_configure("gd", foreground=T.GREEN)
        ttk.Label(f_gd, text="Active Specialized Traits & Imago Factor", style="H.TLabel").pack(anchor="w", pady=(8, 2))
        self.t_gd_traits = tk.Text(f_gd, height=7, wrap="word")
        self.t_gd_traits.pack(fill="both", expand=True)
        self.t_gd_traits.configure(state="disabled")

        # Sub-tab 4: Fire Control (APC)
        self.v_apc_status = tk.StringVar(value="Pick a doll on the left to view or set her Fire Control preset.")
        ttk.Label(f_apc, textvariable=self.v_apc_status, style="H.TLabel", wraplength=640, justify="left").pack(
            anchor="w", pady=(0, 6))
        mrow = ttk.Frame(f_apc)
        mrow.pack(fill="x", pady=(0, 6))
        ttk.Label(mrow, text="Movement Strategy").pack(side="left")
        self.cb_move = ttk.Combobox(mrow, width=20, state="readonly",
                                    values=("Auto (from code)", "Aggressive", "Balanced", "Defensive"))
        self.cb_move.pack(side="left", padx=6)
        self.cb_move.bind("<<ComboboxSelected>>", lambda e: self.set_apc_movement())
        self.v_move_src = tk.StringVar(value="")
        ttk.Label(mrow, textvariable=self.v_move_src, style="Muted.TLabel").pack(side="left", padx=(4, 0))
        ttk.Label(f_apc, text="Saved APC Share Code", style="Muted.TLabel").pack(anchor="w")
        self.t_apc_code = tk.Text(f_apc, height=4, wrap="word")
        self.t_apc_code.pack(fill="x", pady=(2, 8))
        self.t_apc_code.configure(state="disabled")
        abrow = ttk.Frame(f_apc)
        abrow.pack(fill="x")
        ttk.Button(abrow, text="Set / Paste APC code...", style="Accent.TButton", command=self.edit_apc_code).pack(
            side="left")
        ttk.Button(abrow, text="Save as default", command=self.save_apc_default).pack(side="left", padx=6)
        ttk.Button(abrow, text="Clear code", command=self.clear_apc_code).pack(side="left")
        ttk.Label(f_apc, wraplength=620, justify="left", style="Muted.TLabel",
                  text="Codes resolve automatically: formation override -> _default override -> data\\apc_presets.json "
                       "(bossing vs general). Duplicate a team into Bossing and General Content presets with different "
                       "rotations and Fixed Keys while reusing the same attachments, keys and Growth Data.").pack(
                           anchor="w", pady=(10, 0))

        self.v_warn = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.v_warn, wraplength=1100, justify="left", style="Warn.TLabel").pack(
            anchor="w", pady=(8, 0))

    def _build_queue(self, f: ttk.Frame) -> None:
        """Upgrade queue: team tabs + Show all + quick type filter (All / Keys only / Calibrate / Extreme /
        Hide done), color-coded key urgency rows, live selection cost summary, and Evolve all K in view."""
        self.q_team: Optional[int] = None            # None = follow the Planner's team at the start; -1 = all
        self.v_qteam = tk.IntVar(value=0)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Teams", style="Title.TLabel").pack(side="left")
        self.f_qteams = ttk.Frame(top)
        self.f_qteams.pack(side="left", padx=(12, 0))

        flt = ttk.Frame(f)
        flt.pack(fill="x", pady=(6, 0))
        ttk.Label(flt, text="Filter:", style="H.TLabel").pack(side="left", padx=(0, 8))
        for val, lbl in (("all", "All rows"), ("keys", "⚠ Keys to upgrade (K)"), ("cal", "Calibrate (Q)"),
                         ("ext", "Extreme (E)"), ("active", "Hide done ✓")):
            ttk.Radiobutton(flt, text=lbl, value=val, variable=self.v_qfilter, style="Team.TRadiobutton",
                            command=self._fill_queue).pack(side="left", padx=(0, 6))

        qkpis = ttk.Frame(f)
        qkpis.pack(fill="x", pady=(6, 2))
        self.v_qk_cal, self.v_qk_cal_s = self._make_kpi(qkpis, "Calibrate (Q)", "KpiAmber.TLabel")
        self.v_qk_ext, self.v_qk_ext_s = self._make_kpi(qkpis, "Extreme (E)", "KpiAccent.TLabel")
        self.v_qk_key, self.v_qk_key_s = self._make_kpi(qkpis, "Key Evolve (K)", "KpiBlue.TLabel")
        self.v_qk_view, self.v_qk_view_s = self._make_kpi(qkpis, "Current View", "KpiGreen.TLabel")
        self.v_q = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.v_q, wraplength=1250, justify="left", style="Muted.TLabel").pack(
            anchor="w", pady=(2, 0))
        cols = ("n", "slot", "set", "piece", "stats", "fit", "state", "next")
        self.tv_q = ttk.Treeview(f, columns=cols, show="tree headings", height=10, selectmode="extended")
        self.tv_q.heading("#0", text="Doll")
        self.tv_q.column("#0", width=190, anchor="w")
        for c, w, t in (("n", 44, "#"), ("slot", 105, "Slot / Type"), ("set", 150, "Set / Key Status"),
                        ("piece", 190, "Piece / Key"), ("stats", 240, "Stats / Upgrade Steps"),
                        ("fit", 130, "Plan / Cost"), ("state", 165, "State / Mats"),
                        ("next", 265, "What the app does")):
            self.tv_q.heading(c, text=t)
            self.tv_q.column(c, width=w, anchor="w")
        T.tag_rows(self.tv_q)
        self.tv_q.tag_configure("doll", font=(T.FONT, T.BASE + 1, "bold"))
        self.tv_q.tag_configure("key", foreground=T.BLUE)
        _configure_key_tags(self.tv_q)
        self.tv_q.pack(fill="both", expand=True, pady=(6, 0))
        self.tv_q.bind("<<TreeviewSelect>>", self._on_queue)

        qrow = ttk.Frame(f)
        qrow.pack(fill="x", pady=(6, 0))
        ttk.Button(qrow, text="Calibrate selected", style="Accent.TButton", command=self.calibrate_selected).pack(
            side="left")
        ttk.Button(qrow, text="Extreme calibrate", command=self.extreme_calibrate_selected).pack(
            side="left", padx=(6, 0))
        ttk.Button(qrow, text="Evolve selected keys", command=self.evolve_selected).pack(side="left", padx=(6, 0))
        ttk.Button(qrow, text="Evolve all K in view", command=self.evolve_all_in_view).pack(side="left", padx=(6, 0))
        ttk.Button(qrow, text="Quick re-scan", command=self.quick_rescan).pack(side="right")
        ttk.Button(qrow, text="Key reserves...", command=self.key_reserves).pack(side="right", padx=4)
        ttk.Button(qrow, text="Mark Extreme done", command=self.mark_extreme_done).pack(side="right", padx=4)
        ttk.Button(qrow, text="Remove from queue", command=self.remove_from_queue).pack(side="right")

        self.v_qsel = tk.StringVar(value="Click a doll to select all her Q pieces & K keys; Ctrl+click or Shift+click "
                                         "picks several. Orange K rows = 2 locked rows; amber = 1 locked row; blue = boost.")
        ttk.Label(f, textvariable=self.v_qsel, wraplength=1250, justify="left", style="Muted.TLabel").pack(
            anchor="w", pady=(4, 0))
        ttk.Label(f, text="How to find it in the game", style="H.TLabel").pack(anchor="w", pady=(6, 2))
        self.t_qhint = tk.Text(f, height=3, wrap="word")
        self.t_qhint.pack(fill="x")
        self.t_qhint.configure(state="disabled")

    # ---- plan -----------------------------------------------------------------------------------
    def refresh(self, force_db: bool = False) -> None:
        if force_db:
            if hasattr(P, "clear_db_cache"):
                P.clear_db_cache()
            if hasattr(KP, "clear_db_cache"):
                KP.clear_db_cache()
        rules = self.app.s.rules
        try:
            self.plan = P.plan_from_db(self.app.db, self.st, rules.stop_set, rules.stop_muzzle)
        except Exception as e:
            self.plan = None
            self.v_info.set("The planner failed: %s" % e)
            traceback.print_exc()
            return
        try:
            self.kplan = KP.plan_from_db(self.app.db, self.st)
        except Exception:
            self.kplan = None
            traceback.print_exc()
        pl = self.plan
        if pl.scan is None:
            self.v_pk_scan.set("None")
            self.v_pk_scan_s.set("Run tab, step 4")
        else:
            own = pl.scan.get("own")
            self.v_pk_scan.set("#%d · %d pcs" % (pl.scan["id"], len(pl.pieces)))
            self.v_pk_scan_s.set("%s%s" % (pl.scan["status"], (" of %d" % own) if own and len(pl.pieces) < own else ""))
        if self.kplan is None or self.kplan.scan is None:
            self.v_pk_keys.set("None")
            self.v_pk_keys_s.set("Run tab, step 5")
        else:
            ks = self.kplan.scan
            n_need = sum(1 for e in self.kplan.evolve if _key_urgency(e) == "unupgraded")
            n_part = sum(1 for e in self.kplan.evolve if _key_urgency(e) == "partial")
            self.v_pk_keys.set("#%d · %d keys" % (ks["id"], len(self.kplan.keys)))
            if self.kplan.evolve:
                detail = "%d to upgrade (%d unupgraded, %d partial)" % (len(self.kplan.evolve), n_need, n_part)
            else:
                detail = "all slotted keys ✓ maxed"
            self.v_pk_keys_s.set(detail)
        rolls = sum(q.ev.rolls for q in pl.queue)
        gold_est = sum(q.ev.rolls * (P.GOLD_PER_ROLL + (8000 * len(q.ev.piece.stats) if q.ev.mode != "carry" else 0))
                       for q in pl.queue)
        self.v_pk_queue.set("%d piece%s" % (len(pl.queue), "" if len(pl.queue) == 1 else "s") if pl.queue else "All done")
        self.v_pk_queue_s.set("~%.0f rolls · %s gold" % (rolls, _gold(gold_est)) if pl.queue else "%d%% / %d%% stops" % (
            pl.stops["stop_set"], pl.stops["stop_muzzle"]))
        chips_est = sum(x.total_chips for x in pl.extreme)
        self.v_pk_ext.set("%d piece%s" % (len(pl.extreme), "" if len(pl.extreme) == 1 else "s") if pl.extreme else "None")
        self.v_pk_ext_s.set("~%d gold chips" % chips_est if pl.extreme else "Finish a carry kit first")
        bits = list(pl.notes) + ([self.load_note] if self.load_note else [])
        if self.kplan is not None:
            bits += [n for n in self.kplan.notes if n not in bits]
        self.v_info.set(" · ".join(bits))
        self.v_warn.set("\n".join("Check: " + w for w in pl.warnings[:8]))
        dolls = sorted(set(P.OWNED_DOLLS) | set(P.PLANNED_DOLLS))
        self.cb_doll.configure(values=[""] + dolls)
        self._fill_formations()
        try:
            cur_tab = self.app.nb.tab(self.app.nb.select(), "text")
        except Exception:
            cur_tab = "Planner"
        if cur_tab == "Upgrade queue":
            self._queue_dirty = False
            self._fill_queue()
        else:
            self._queue_dirty = True
        if cur_tab == "Attachments":
            self._scan_dirty = False
            if hasattr(self.app, "_fill_scan"):
                self.app._fill_scan()
        else:
            self._scan_dirty = True
        self._schedule_growth_sync()
        if self.sel_doll in pl.kits:
            self._show_kit(self.sel_doll)
        else:
            self._clear_kit()

    def _schedule_growth_sync(self) -> None:
        """Solve Growth Data off the UI thread so editing teams or core levels never hitches the window."""
        if self._growth_job is not None:
            try:
                self.app.root.after_cancel(self._growth_job)
            except Exception:
                pass
        self._growth_job = self.app.root.after(20, self._start_growth_thread)

    def _start_growth_thread(self) -> None:
        self._growth_job = None
        g = getattr(self.app, "growth", None)
        if g is None:
            return
        self._growth_gen += 1
        gen = self._growth_gen
        st_snap = copy.deepcopy(self.st)
        gp0 = getattr(self.app, "growth_plan", None)
        pieces_snap = list(gp0.pieces) if (gp0 is not None and gp0.pieces) else None

        def work() -> None:
            try:
                from . import growth as G
                pcs = pieces_snap
                if pcs is None and self.app.db is not None:
                    imp = self.app.db.latest_growth_import()
                    if imp is not None:
                        pcs = [G.piece_from_row(r) for r in self.app.db.growth_pieces(imp["id"])]
                if pcs:
                    G.plan_for_state(pcs, st_snap)   # pre-warms thread-safe _SOLVE_CACHE off the UI thread
            except Exception:
                traceback.print_exc()
            self.app.q.put(("call", lambda: self._finish_growth_sync(gen)))

        threading.Thread(target=work, name="growth-solve", daemon=True).start()

    def _finish_growth_sync(self, gen: int) -> None:
        if gen != self._growth_gen:
            return
        g = getattr(self.app, "growth", None)
        if g is None:
            return
        try:
            g.state_changed()                        # instant cache hit (<1 ms)
        except Exception:
            traceback.print_exc()
            return
        if self.plan is not None:
            self._update_card_growth_badges()
            if self.sel_doll in self.plan.kits:
                self._fill_gd_subtab(self.sel_doll)

    def _update_card_growth_badges(self) -> None:
        forms = self.st.get("formations", [])
        if not forms or self.cur_form >= len(forms):
            return
        f = forms[self.cur_form]
        sps = self.plan.slot_plans.get(f["name"], [])
        for j, card in enumerate(self.cards):
            sp = sps[j] if j < len(sps) else P.SlotPlan(None, None, j == 5)
            card["keys"].configure(text=" · ".join(x for x in (self._card_keys(f["name"], sp.doll),
                                                               self._card_growth(sp.doll)) if x) if sp.doll else "")

    # ---- the team board -------------------------------------------------------------------------
    def _make_card(self, parent, j: int) -> dict:
        fr = ttk.Frame(parent, style="Card.TFrame", padding=8)
        pic = ttk.Label(fr, style="Card.TLabel")
        pic.grid(row=0, column=0, rowspan=6, sticky="nw", padx=(0, 10))
        badge = ttk.Label(fr, text="SLOT %d%s" % (j + 1, "  ·  SUSTAIN" if j == 5 else ""), style="CardBadge.TLabel")
        badge.grid(row=0, column=1, sticky="w")
        name = ttk.Label(fr, style="CardName.TLabel")
        name.grid(row=1, column=1, sticky="w")
        weapon = ttk.Label(fr, style="CardMuted.TLabel")
        weapon.grid(row=2, column=1, sticky="w")
        bottom = ttk.Frame(fr, style="Card.TFrame")
        bottom.grid(row=3, column=1, sticky="w", pady=(4, 0))
        dots = [ttk.Label(bottom, text="■", style="CardEmpty.TLabel") for _ in range(4)]
        for d in dots:
            d.pack(side="left", padx=(0, 2))
        kit = ttk.Label(fr, style="CardMuted.TLabel")
        kit.grid(row=4, column=1, sticky="w")
        keys = ttk.Label(fr, style="CardMuted.TLabel", wraplength=330, justify="left")
        keys.grid(row=5, column=1, sticky="w")
        fr.columnconfigure(1, weight=1)
        card = {"frame": fr, "pic": pic, "badge": badge, "name": name, "weapon": weapon, "bottom": bottom,
                "dots": dots, "kit": kit, "keys": keys}
        for w in (fr, pic, badge, name, weapon, bottom, kit, keys, *dots):
            w.bind("<Button-1>", lambda e, j=j: self.select_slot(j))
        return card

    def _style_card(self, card: dict, selected: bool) -> None:
        pre = "CardSel" if selected else "Card"
        card["frame"].configure(style=pre + ".TFrame")
        card["bottom"].configure(style=pre + ".TFrame")
        card["pic"].configure(style=pre + ".TLabel")
        card["badge"].configure(style=pre + "Badge.TLabel")
        card["name"].configure(style=pre + "Name.TLabel")
        card["weapon"].configure(style=pre + "Muted.TLabel")
        card["kit"].configure(style=pre + "Muted.TLabel")
        card["keys"].configure(style=pre + "Muted.TLabel")
        for d, tag in zip(card["dots"], card.get("dot_tags", ["Empty"] * 4)):
            d.configure(style="%s%s.TLabel" % (pre, tag))   # tag "" = white: not calibrated yet

    def _fill_teams(self) -> None:
        for w in self.f_teams.winfo_children():
            w.destroy()
        forms = self.st["formations"]
        if self.cur_form >= len(forms):
            self.cur_form = 0
        self.v_team.set(self.cur_form)
        for i, f in enumerate(forms):
            rb = ttk.Radiobutton(self.f_teams, text=f["name"], value=i, variable=self.v_team,
                                 style="Team.TRadiobutton", command=lambda i=i: self.select_team(i))
            rb.grid(row=i // 4, column=i % 4, sticky="ew", padx=(0, 4), pady=(0, 4))

    def select_team(self, i: int) -> None:
        self.cur_form = i
        j = self.sel_form[1] if self.sel_form else 0
        self.sel_form = (i, j)
        self._fill_formations()
        self.select_slot(j)

    def _fill_formations(self) -> None:
        """The team picker and the 6 doll cards of the team picked."""
        pl = self.plan
        self._fill_teams()
        forms = self.st["formations"]
        if not forms:
            self.v_team_info.set("No teams: press New formation.")
            for c in self.cards:
                c["frame"].grid_remove()
            return
        i = self.cur_form
        f = forms[i]
        from .formapc import formation_mode
        cmode = formation_mode(f["name"], self.st)
        if hasattr(self, "cb_content"):
            self.cb_content.set("General Content" if cmode == "general" else "Bossing / Gunsmoke")
            self.v_content_note.set(
                "AoE/mobbing Fixed Keys + Default AI/Movement" if cmode == "general"
                else "Single-target Fixed Keys + Gunsmoke APC rotations")
        sps = pl.slot_plans.get(f["name"], [])
        n_done = n_all = 0
        for j, card in enumerate(self.cards):
            card["frame"].grid()
            sp = sps[j] if j < len(sps) else P.SlotPlan(None, None, j == 5)
            kit = pl.kits.get(sp.doll) if sp.doll else None
            card["name"].configure(text=sp.doll or "(empty)")
            card["weapon"].configure(text=(sp.weapon or "no weapon") + ("  *" if sp.notes else ""))
            img = self.pics.get(sp.doll, 80) if sp.doll else None
            card["pic"].configure(image=img or self.pics.blank(80))
            tags = ["Empty"] * 4
            if kit is not None:
                xkeys = {x.ev.piece.key for x in pl.extreme}
                for n, slot in enumerate(kit.slots[:4]):
                    e = kit.chosen.get(slot)
                    if e is None:
                        tags[n] = "Empty"
                    elif e.piece.key in xkeys:
                        tags[n] = "Done"
                    else:
                        tags[n] = {"done": "Done", "partway": "Part", "under": "Under", "empty": "Empty",
                                   "purple": "Purple", "plain": ""}[T.state_tag(e.state())] or ""
                n_done += sum(1 for e in kit.chosen.values() if e is not None and e.done)
                n_all += len(kit.slots)
                card["kit"].configure(text=self._card_kit(sp.doll, kit))
            else:
                card["kit"].configure(text="no kit (see the warnings)" if sp.doll else "")
            card["keys"].configure(text=" · ".join(x for x in (self._card_keys(f["name"], sp.doll),
                                                               self._card_growth(sp.doll)) if x) if sp.doll else "")
            card["dot_tags"] = [t if t else "" for t in tags]
            for d, t in zip(card["dots"], tags):
                d.configure(text="■" if t != "Empty" else "□")
            self._style_card(card, self.sel_form == (i, j))
        groups = [g for g, m in self.st.get("groups", {}).items() if f["name"] in m]
        self.v_team_info.set("Rank %s  ·  %d/%d pieces done%s\nSquares = muzzle + 3 set pieces: green done, amber "
                             "calibrated, red a stat under 100%%, white not calibrated, hollow empty" % (
                                 f.get("rank", "-"), n_done, n_all,
                                 ("  ·  in " + ", ".join(groups)) if groups else ""))

    def _card_keys(self, formation: str, doll: str) -> str:
        """Her Common Keys (3) and Affinity Key in this team, showing ✓ when all are maxed or ⚠ count to upgrade."""
        kp = self.kplan
        if kp is None or kp.scan is None:
            return ""
        dk = kp.for_doll(formation, doll)
        if dk is None:
            return ""
        evs = _evolve_items_for_doll(kp, formation, doll)
        n_c = sum(1 for k in dk.common if k is not None)
        base = "Keys %d%s" % (n_c, "+Aff" if dk.affinity else "")
        return "%s ⚠ %d to upgrade" % (base, len(evs)) if evs else ("%s ✓" % base)

    def _card_growth(self, doll: str) -> str:
        """Her Growth Data line from the last import (Growth Data tab), e.g. 'Growth Data Blossom'."""
        gp = getattr(self.app, "growth_plan", None)
        b = gp.builds.get(doll) if gp is not None else None
        return ("Growth Data %s" % b.tier_name) if b is not None and b.pieces else ""

    def _card_kit(self, doll: str, kit: P.Kit) -> str:
        """Short kit line for a card: set (farm) and pieces done."""
        n_done = sum(1 for e in kit.chosen.values() if e is not None and e.done)
        name = (kit.set_name or "no set").replace(" Boost", "")
        ext = " · Extreme" if any(x.doll == doll for x in self.plan.extreme) else ""
        tag = {P.ROLE_CARRY: "Carry", P.ROLE_SUPPORT: "Support", P.ROLE_ASIS: "As is"}[
            self.plan.roles.get(doll, P.ROLE_ASIS)]
        return "%s · %s%s · %d/%d%s" % (tag, name, " (farm)" if kit.farm else "", n_done, len(kit.slots), ext)

    def _kit_cell(self, doll: str, kit: P.Kit) -> str:
        """The Kit column: her set (or 'farm' when no full set of it is free for her) and how much is done."""
        n_done = sum(1 for e in kit.chosen.values() if e is not None and e.done)
        if not kit.set_name:
            txt = "no set, %d/%d done" % (n_done, len(kit.slots))
        elif kit.farm:
            best = [s for s, _ in self.plan.dolls[doll].sets]
            name = best[0].replace(" Boost", "") if len(best) == 1 else "%d best sets" % len(best)
            txt = "%s (farm), %d/%d done" % (name, n_done, len(kit.slots))
        else:
            txt = "%s, %d/%d done" % (kit.set_name.replace(" Boost", ""), n_done, len(kit.slots))
        if kit.slots and kit.chosen.get(kit.slots[0]) is None:
            txt += ", no %s" % kit.slots[0].split()[-1].lower()
        return txt

    def _fill_queue_teams(self) -> int:
        """The Upgrade queue's team buttons (one per formation, then Show all). Returns the view: a formation
        index, or -1 for all."""
        for w in self.f_qteams.winfo_children():
            w.destroy()
        forms = self.st["formations"]
        if self.q_team is None:
            self.q_team = self.cur_form if forms else -1
        if self.q_team >= len(forms):
            self.q_team = 0 if forms else -1
        self.v_qteam.set(self.q_team)
        for i, fm in enumerate(forms):
            ttk.Radiobutton(self.f_qteams, text=fm["name"], value=i, variable=self.v_qteam, style="Team.TRadiobutton",
                            command=lambda i=i: self._select_qteam(i)).grid(row=i // 7, column=i % 7, sticky="ew",
                                                                            padx=(0, 4), pady=(0, 4))
        n = len(forms)
        ttk.Radiobutton(self.f_qteams, text="Show all", value=-1, variable=self.v_qteam, style="Team.TRadiobutton",
                        command=lambda: self._select_qteam(-1)).grid(row=n // 7, column=n % 7, sticky="ew",
                                                                     padx=(0, 4), pady=(0, 4))
        return self.q_team

    def _select_qteam(self, i: int) -> None:
        self.q_team = i
        self._fill_queue()

    def _what_next(self, doll: str, kit: Optional[P.Kit], slot: str, e: Optional[P.Eval], qmap, xmap) -> Tuple[str, str, str, str, str, str]:
        """(kind, # column, plan, state, what the app does, color tag) for one piece of her kit. kind:
        queue (Calibrate selected runs it), extreme (gold chips), checked (nothing left), info."""
        pl = self.plan
        if e is None:
            if kit is not None and kit.farm and slot in kit.slots[1:]:
                return ("info", "", "", "empty", "farm %s (use an off-set piece until then)" % (
                    kit.set_name or "her set").replace(" Boost", ""), "empty")
            return "info", "", "", "empty", "no free piece for this slot", "empty"
        p = e.piece
        shared = [u for u in pl.users.get(p.key, []) if u != doll]
        also = ("  ·  also %s's" % ", ".join(shared)) if shared else ""
        if p.key in qmap:
            n, q = qmap[p.key]
            who = "" if q.doll == doll else " (for %s)" % q.doll
            if q.ev.mode == "support":
                what = "Q%d: one orange roll, kept whatever it gives%s" % (n, who)
            elif q.ev.mode == "useless":
                what = "Q%d: orange chips, roll to %d%% without %s%s" % (n, q.ev.stop or 0,
                                                                       S.short(q.ev.useless_stat or ""), who)
            else:
                what = "Q%d: calibrate, carry rules to %d%%%s" % (n, q.ev.stop or 0, who)
            if q.extra is not None:
                what += " (you added it)"
            return "queue", "Q%d" % n, q.ev.plan_text(), q.ev.state(), what + also, T.state_tag(q.ev.state())
        if p.key in xmap:
            n, x = xmap[p.key]
            skip_txt = " (CR skipped: crit-capped)" if getattr(x, "cr_skipped", False) else ""
            return ("extreme", "E%d" % n, "gold chips", e.state(),
                    "E%d: Extreme, gold chips %s%s%s" % (n, x.chips_text(), skip_txt, _worn_note(x)) + also, "extreme")
        role = pl.roles.get(doll, P.ROLE_ASIS)
        if p.extreme:
            what = "✓ Extreme calibrated" + (" (marked done)" if p.extreme_done else "")
            return "ticked", "✓", "Extreme done" if p.extreme_done else "Extreme maxed", e.state(), what + also, "purple"
        if e.done:
            if e.mode == "support":
                what = "✓ support roll kept"
            elif role == P.ROLE_CARRY:
                what = "✓ done, maxed"
            else:
                what = "✓ done"
            return "ticked", "✓", e.plan_text(), e.state(), what + also, "done"
        if role == P.ROLE_CARRY and e.useless:
            miss = (" (missing %s)" % "/".join(S.short(s) for s in e.missing)) if e.missing else ""
            return ("info", "", "off-stat (wait)", e.state(),
                    "off-stat %s%s: not queued - wait for perfect stats (or Add to queue in Planner)" % (
                        "/".join(S.short(s) for s in e.useless), miss) + also, T.state_tag(e.state()))
        if role == P.ROLE_ASIS:
            return ("info", "", "as it is", e.state(), "as is: not calibrated (Add to queue in the Planner to "
                    "change that)" + also, T.state_tag(e.state()))
        return "info", "", e.plan_text(), e.state(), "not queued" + also, T.state_tag(e.state())

    def _fill_queue(self) -> None:
        tv = self.tv_q
        tv.delete(*tv.get_children())
        self.queue_rows = {}
        self.key_rows = {}
        self.extreme_rows = {}
        self.q_kinds: Dict[str, str] = {}
        self.q_kids: Dict[str, List[str]] = {}
        self.q_hints: Dict[str, str] = {}
        pl = self.plan
        view = self._fill_queue_teams()
        qflt = self.v_qfilter.get()
        qmap = {}
        for n, q in enumerate(pl.queue, 1):
            qmap.setdefault(q.ev.piece.key, (n, q))
        xmap = {x.ev.piece.key: (n, x) for n, x in enumerate(pl.extreme, 1)}
        forms = self.st["formations"]
        fname = forms[view]["name"] if (0 <= view < len(forms)) else ""
        heads: List[Tuple[str, str, str]] = []       # (doll, slot label, weapon)
        if view >= 0 and forms:
            fm = forms[view]
            for j, sp in enumerate(pl.slot_plans.get(fm["name"], [])):
                if sp.doll:
                    heads.append((sp.doll, "Sustain" if j == 5 else "Slot %d" % (j + 1), sp.weapon or "no weapon"))
        else:
            seen: List[str] = []
            for q in pl.queue:
                if q.doll not in seen:
                    seen.append(q.doll)
            for x in pl.extreme:
                if x.doll not in seen:
                    seen.append(x.doll)
            kp = self.kplan
            for e in (kp.evolve if kp is not None else []):
                if e.users and e.users[0] not in seen:
                    seen.append(e.users[0])
            seen += [n for n in pl.order if n in pl.kits and n not in seen]
            weapons = {}
            for sps in pl.slot_plans.values():
                for sp in sps:
                    if sp.doll and sp.weapon:
                        weapons.setdefault(sp.doll, sp.weapon)
            heads = [(n, "", weapons.get(n, "")) for n in seen]
        n_q = n_x = n_t = n_k = 0
        for k, (doll, slot_lbl, weapon) in enumerate(heads):
            hid = "d%d" % k
            kit = pl.kits.get(doll)
            role = {P.ROLE_CARRY: "Carry", P.ROLE_SUPPORT: "Support", P.ROLE_ASIS: "As is"}[
                pl.roles.get(doll, P.ROLE_ASIS)]
            rows = []
            if kit is not None:
                for s in kit.slots:
                    rows.append((s, kit.chosen.get(s)))
            kit_keys = {e.piece.key for _, e in rows if e is not None}
            extras = [(q.slot, q.ev) for q in pl.queue if q.doll == doll and q.ev.piece.key not in kit_keys]
            done = sum(1 for _, e in rows if e is not None and e.done)
            setn = (kit.set_name or "no set") + (" (farm)" if kit is not None and kit.farm else "") \
                if kit is not None else "no kit"
            muz_slot = kit.slots[0] if kit is not None and kit.slots else None
            kids, summary, pending = [], [], []
            for s, e in rows + extras:
                kind, num, plan, state, what, tag = self._what_next(doll, kit, s, e, qmap, xmap)
                if qflt == "keys":
                    continue
                if qflt == "cal" and kind != "queue":
                    continue
                if qflt == "ext" and kind != "extreme":
                    continue
                if qflt == "active" and kind not in ("queue", "extreme"):
                    continue
                iid = "%s_%d" % (hid, len(kids))
                kids.append(iid)
                self.q_kinds[iid] = kind
                if kind == "queue":
                    self.queue_rows[iid] = qmap[e.piece.key][1]
                    self.q_hints[iid] = qmap[e.piece.key][1].hint
                    summary.append(num)
                    n_q += 1
                elif kind == "extreme":
                    x = xmap[e.piece.key][1]
                    self.extreme_rows[iid] = x
                    skip_note = " (Crit Rate skipped: crit-capped in combat)" if getattr(x, "cr_skipped", False) else ""
                    self.q_hints[iid] = x.hint + "\nExtreme Calibration, gold chips: " + x.chips_text() + skip_note
                    summary.append(num)
                    n_x += 1
                else:
                    if kind == "ticked":
                        n_t += 1
                    self.q_hints[iid] = what.replace("✓ ", "") + (
                        ".\n" + pl.hint(e.piece) if e is not None else ".")
                set_col = _set_label(e.piece if e is not None else None,
                                     kit.set_name if kit is not None else None,
                                     is_muzzle=(s == muz_slot))
                vals = (num, s, set_col, e.piece.name if e is not None else "(empty)",
                        _stats_short(e.piece) if e is not None else "", plan, state, what)
                pending.append((iid, vals, (tag,)))
            if qflt in ("all", "keys", "active"):
                n_k += self._key_rows(doll, hid, kids, summary, pending, view, fname)
            # In filtered views, hide dolls with no matching rows (except in team Keys view, where showing
            # '✓ all 3 keys maxed' per teammate makes it immediately clear who is already done.)
            if not pending and qflt in ("cal", "ext", "active"):
                continue
            if not pending and qflt == "keys" and view < 0:
                continue
            self.q_kids[hid] = [i for i in kids if self.q_kinds[i] in ("queue", "key")]
            self.q_kinds[hid] = "doll"
            if summary:
                head_next = "⚠ to do: " + ", ".join(summary)
            elif qflt == "keys":
                head_next = "✓ all slotted keys maxed"
            elif kit is not None and kit.complete and done == len(rows):
                head_next = "✓ kit & keys done"
            else:
                head_next = "nothing queued"
            self.q_hints[hid] = "%s: %s. Click her row to pick all her Q pieces and K keys." % (doll, head_next)
            tv.insert("", "end", iid=hid, text=" " + doll, image=self.pics.get(doll, 27) or "", open=True,
                      values=("", slot_lbl, setn, weapon, "%s · %d/%d pcs" % (role, done, len(rows)),
                              "", "", head_next), tags=("doll",))
            for iid, vals, tags in pending:
                tv.insert(hid, "end", iid=iid, text="", values=vals, tags=tags)
        self._queue_text(view, n_q, n_x, n_t, n_k)
        self._update_qsel_summary()

    def _key_rows(self, doll: str, hid: str, kids: List[str], summary: List[str], pending: list,
                  view: int, fname: str = "") -> int:
        """K rows under a doll: keys with unlock/evolve steps, color-coded by urgency (orange = 2 locked,
        amber = 1 locked, blue = boost to 5.0%). In a team view, shows only keys actually slotted on `doll`
        in that team; in Show all, lists each key once under its top-priority user."""
        kp = self.kplan
        if kp is None:
            return 0
        team_key_pos = None
        if view >= 0 and fname:
            dk = kp.for_doll(fname, doll)
            if dk is None:
                return 0
            team_key_pos = {k.pos for k in dk.common if k is not None}
        n = 0
        for num, e in enumerate(kp.evolve, 1):
            if team_key_pos is not None:
                if e.key.pos not in team_key_pos:
                    continue
            else:
                if not e.users or e.users[0] != doll:
                    continue
            iid = "%s_%d" % (hid, len(kids))
            kids.append(iid)
            self.q_kinds[iid] = "key"
            self.key_rows[iid] = e
            chain, cond, gold = e.cost()
            others = [u for u in e.users if u != doll]
            badge = _key_badge(e)
            ktype = "Skill Key" if e.key.kind == KP.K.SKILL else "Attr Key"
            kname = e.key.short_name + ((" (%s)" % e.key.doll) if (e.key.kind == KP.K.SKILL and e.key.doll) else "")
            self.q_hints[iid] = ("[%s] Storeroom > Keys (Rarity order), key #%d of scan #%s: %s.\n"
                                 "Upgrade: %s (%d steps · ~%d chain keys, %d Conductor VI, %s gold).%s" % (
                                     badge, e.key.pos, kp.scan["id"] if kp.scan else "?", e.key.label(),
                                     e.steps_text(), e.n_steps, chain, cond, _gold(gold),
                                     (" Also used by " + ", ".join(others) + ".") if others else ""))
            summary.append("K%d" % num)
            action = ("⚠ Unlock & evolve to 5.0%" if e.unlocks else "↑ Evolve to 5.0%") + (
                ("  ·  also " + ", ".join(others[:3])) if others else "")
            vals = ("K%d" % num, ktype, badge, kname, e.steps_text(),
                    "%d steps · %s" % (e.n_steps, _gold(gold)),
                    "~%d chain · %d cond" % (chain, cond), action)
            pending.append((iid, vals, (_key_tag(e),)))
            n += 1
        return n

    def _queue_text(self, view: int, n_q: int, n_x: int, n_t: int, n_k: int = 0) -> None:
        pl = self.plan
        rolls = sum(q.ev.rolls for q in pl.queue)
        gold = sum(q.ev.rolls * (P.GOLD_PER_ROLL + (8000 * len(q.ev.piece.stats) if q.ev.mode != "carry" else 0))
                   for q in pl.queue)
        n_sup = sum(1 for q in pl.queue if q.ev.mode == "support")
        chips = sum(x.total_chips for x in pl.extreme)
        worn = sum(1 for x in pl.extreme if _worn_note(x))
        self.v_qk_cal.set("Q1-Q%d" % len(pl.queue) if pl.queue else "None")
        self.v_qk_cal_s.set("~%.0f rolls · %s gold%s" % (
            rolls, _gold(gold), (" (%d sup)" % n_sup) if n_sup else "") if pl.queue else "%d%% / %d%% stops" % (
            pl.stops["stop_set"], pl.stops["stop_muzzle"]))
        self.v_qk_ext.set("E1-E%d" % len(pl.extreme) if pl.extreme else "None")
        self.v_qk_ext_s.set("~%d chips (ATK%%>CD>CR)%s" % (
            chips, " · %d worn elsewhere" % worn if worn else "") if pl.extreme else "No finished carry kits")
        kp = self.kplan
        if kp is None or kp.scan is None:
            self.v_qk_key.set("No scan")
            self.v_qk_key_s.set("Run tab, step 5")
        elif not kp.evolve:
            self.v_qk_key.set("All ✓ 5.0%")
            self.v_qk_key_s.set("Nothing queued")
        else:
            chain = sum(e.cost()[0] for e in kp.evolve)
            cond = sum(e.cost()[1] for e in kp.evolve)
            kgold = sum(e.cost()[2] for e in kp.evolve)
            n_need = sum(1 for e in kp.evolve if _key_urgency(e) == "unupgraded")
            n_part = sum(1 for e in kp.evolve if _key_urgency(e) == "partial")
            self.v_qk_key.set("K1-K%d (%d unup · %d part)" % (len(kp.evolve), n_need, n_part))
            self.v_qk_key_s.set("~%s chain · %s cond · %s" % ("{:,}".format(chain), "{:,}".format(cond), _gold(kgold)))
        forms = self.st.get("formations", [])
        label = forms[view]["name"] if (0 <= view < len(forms)) else "All teams"
        self.v_qk_view.set("%s: %dQ · %dE · %dK" % (label, n_q, n_x, n_k))
        self.v_qk_view_s.set("%d pieces checked done ✓" % n_t)
        notes = []
        if pl.partial:
            notes.append("Partial scan (%d of %d locked): continue Scan for full plan." % (len(pl.pieces), pl.scan["own"]))
        miss = self._missing_text().strip()
        if miss:
            notes.append(miss.replace("\n", " · "))
        self.v_q.set("  ".join(notes))

    def _missing_text(self) -> str:
        """The upgrade list's dolls with no full best-in-slot set free for them (their set slots stay empty,
        nothing of that set is queued), and kits with no free muzzle-type piece."""
        pl = self.plan
        farm, none = [], []
        for n in pl.investment:
            k = pl.kits.get(n)
            if k is None:
                continue
            if k.farm:
                farm.append("%s (%s)" % (n, " or ".join(s for s, _ in pl.dolls[n].sets)))
            if k.slots and k.chosen.get(k.slots[0]) is None:
                none.append("%s (%s)" % (n, k.slots[0]))
        out = ""
        if farm:
            out += ("\nNo full best-in-slot set is free for: %s. Their set slots stay empty (use off pieces until "
                    "farmed), and nothing of those sets is queued." % "; ".join(farm))
        if none:
            out += "\nNo free piece for: %s." % "; ".join(none)
        return out

    # ---- kit and candidates ---------------------------------------------------------------------
    def _sel_formation(self) -> Optional[int]:
        """Index of the team picked at the top of the board."""
        return self.cur_form if 0 <= self.cur_form < len(self.st["formations"]) else None

    def select_slot(self, j: int) -> None:
        i = self.cur_form
        if i >= len(self.st["formations"]):
            return
        self.sel_form = (i, j)
        for n, c in enumerate(self.cards):
            self._style_card(c, n == j)
        slots = self.st["formations"][i]["slots"]
        slot = slots[j] if j < len(slots) else [None, None]
        doll, weapon = (slot or [None, None])[:2]
        self.cb_doll.set(doll or "")
        self._fill_weapons()
        self.cb_weapon.set(weapon or "(planner picks)")
        if doll and self.plan and doll in self.plan.kits:
            self._show_kit(doll)
        else:
            self._clear_kit()
            if doll:
                self.v_kit_name.set(doll)
                self.l_kit_pic.configure(image=self.pics.get(doll, 80) or self.pics.blank(80))
                self.v_kit.set("No kit (her weapon type or sets aren't known, see the warnings).")

    def _on_doll_picked(self) -> None:
        """Reset weapon selection to '(planner picks)' when switching dolls so weapon combos auto-rebalance."""
        self._fill_weapons()
        self.cb_weapon.set("(planner picks)")

    def _fill_weapons(self) -> None:
        doll = self.cb_doll.get()
        d = P.doll_profile(doll) if doll else None
        ref = P.reference()["weapons"]
        names = []
        if d is not None:
            names = [w for w in d.weapons]
            for w, info in sorted(ref.items()):
                w2 = P.weapon_name(w)
                if info.get("type") == d.weapon_type and w2 not in names:
                    names.append(w2)
        self.cb_weapon.configure(values=["(planner picks)"] + names)

    def _clear_kit(self) -> None:
        self.sel_doll = None
        self.tv_kit.delete(*self.tv_kit.get_children())
        self.tv_cand.delete(*self.tv_cand.get_children())
        self.tv_key_kit.delete(*self.tv_key_kit.get_children())
        self.tv_gd_kit.delete(*self.tv_gd_kit.get_children())
        self.v_kit.set("Pick a doll on the left.")
        self.v_kit_name.set("")
        self.v_kit_meta.set("")
        self.v_att_note.set("")
        self.v_key_summary.set("Pick a doll on the left to see her Neural Helix keys.")
        self.v_gd_summary.set("Pick a doll on the left to see her Growth Data build.")
        self.v_apc_status.set("Pick a doll on the left to view or set her Fire Control preset.")
        self.l_kit_pic.configure(image="")
        self._set_hint(self.t_hint, "")
        self._set_hint(self.t_key_hint, "")
        self._set_hint(self.t_gd_traits, "")
        self._set_hint(self.t_apc_code, "")
        for idx, title in enumerate(("Attachments", "Keys", "Growth Data", "Fire Control")):
            self.nb_kit.tab(idx, text=title)

    def _show_kit(self, doll: str) -> None:
        pl = self.plan
        kit = pl.kits[doll]
        d = pl.dolls[doll]
        self.sel_doll = doll
        self.v_kit_name.set(doll)
        self.v_kit_meta.set("%s · %s · wants %s" % (d.level, d.weapon_type,
                                                    " > ".join(S.short(s) for s in d.stats[:4])))
        self.l_kit_pic.configure(image=self.pics.get(doll, 80) or self.pics.blank(80))
        full = P.doll_profile(doll) or d
        forced = doll in self.st.get("sets", {})
        best = [s for s, _ in d.sets]
        role = pl.roles.get(doll, P.ROLE_ASIS)
        self.cb_role.set(P.ROLE_TEXT[role])
        n_done = sum(1 for e in kit.chosen.values() if e is not None and e.done)
        role_short = {
            P.ROLE_CARRY: "Carry (460/580 rule; 1 unused stat -> orange chips 450%/300%)",
            P.ROLE_SUPPORT: "Support (1 orange roll kept per piece)",
            P.ROLE_ASIS: "As is (best pieces left, not calibrated)",
        }[role]
        self.v_kit.set("%s  ·  Set: %s%s" % (
            role_short, kit.set_name or "none",
            " (your choice)" if forced else " (BiS)" if kit.set_name else ""))

        # Sub-tab 1: Attachments
        att_notes = []
        if kit.farm:
            att_notes.append(self._farm_text(doll, kit, best))
        elif not forced and len(best) > 1:
            att_notes.append("Also BiS for her: %s." % ", ".join(s for s in best if s != kit.set_name))
        if kit.notes:
            att_notes.extend(kit.notes)
        self.v_att_note.set(" ".join(att_notes))
        self.cb_set.configure(values=[s for s, _ in full.sets])
        self.cb_set.set(kit.set_name or "")
        tv = self.tv_kit
        tv.delete(*tv.get_children())
        self.kit_rows = {}
        for n, slot in enumerate(kit.slots):
            e = kit.chosen.get(slot)
            iid = "k%d" % n
            self.kit_rows[iid] = slot
            set_col = _set_label(e.piece if e is not None else None, kit.set_name, is_muzzle=(n == 0))
            if e is None:
                if kit.farm and n > 0:
                    what, state = "(use off piece until farmed)", "empty"
                elif any(p.slot == slot and p.weapon == d.weapon_type for p in pl.pieces):
                    what, state = "(none free: used in her formations)", "empty"
                else:
                    what, state = "(no piece in the scan)", "empty"
                tv.insert("", "end", iid=iid, values=(slot, set_col, what, "", state, "", ""), tags=("empty",))
                continue
            shared = [u for u in pl.users.get(e.piece.key, []) if u != doll]
            mark = pl.marks.get(e.piece.key, "")
            is_ext_next = mark.startswith(P.EXTREME_NEXT)
            ext = is_ext_next or (mark.startswith(P.EXTREME_WAIT) and not e.piece.extreme)
            state = e.state() + ((" · " + mark.split(" (")[0]) if ext else "")
            if pl.roles.get(doll) == P.ROLE_ASIS:
                plan = "as is"
            elif pl.roles.get(doll) == P.ROLE_CARRY and e.useless and not any(
                    q.ev.piece.key == e.piece.key for q in pl.queue):
                plan = "off-stat (wait)"
            else:
                plan = e.plan_text()
            row_tag = "extreme" if is_ext_next else ("purple" if e.piece.extreme else T.state_tag(e.state()))
            tv.insert("", "end", iid=iid, values=(slot + (" (pinned)" if slot in kit.pinned else ""), set_col,
                                                  e.piece.name, _stats_short(e.piece), state, plan, ", ".join(shared)),
                      tags=(row_tag,))
        self.nb_kit.tab(0, text="Attachments (%s)" % ("farm" if kit.farm else "%d/%d" % (n_done, len(kit.slots))))

        # Sub-tabs 2, 3, 4: Keys, Growth Data, Fire Control
        self._fill_keys_subtab(doll)
        self._fill_gd_subtab(doll)
        self._fill_apc_subtab(doll)

        if self.sel_slot in kit.slots:
            iid = next(k for k, v in self.kit_rows.items() if v == self.sel_slot)
            tv.selection_set(iid)
        else:
            self.tv_cand.delete(*self.tv_cand.get_children())
            self.v_cand.set("Click an attachment slot above to see the top 7 pieces for it.")
            self._set_hint(self.t_hint, "")

    def _fill_keys_subtab(self, doll: str) -> None:
        """Populate the dedicated Keys sub-tab (Fixed 1-3, Expansion, Affinity, Common 1-3) with crystal-clear
        color-coded upgrade badges and buttons to evolve a doll's or a team's keys."""
        tv = self.tv_key_kit
        tv.delete(*tv.get_children())
        self.key_kit_hints = {}
        self.key_kit_map = {}
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else ""
        from .formapc import formation_mode
        cmode = formation_mode(fname, self.st) if fname else "bossing"
        mode_lbl = "General Content" if cmode == "general" else "Bossing / Gunsmoke"
        fks, fk_src = self._fixed_picks_with_source(doll, fname, cmode)

        for n in range(3):
            iid = "fk%d" % n
            nm = fks[n] if n < len(fks) else "(keep current)"
            tv.insert("", "end", iid=iid, values=(
                "Fixed Key %d" % (n + 1), nm, "", "assumed owned" if n < len(fks) else "",
                fk_src if n < len(fks) else "", ""),
                tags=("fixed" if n < len(fks) else "empty",))
            self.key_kit_hints[iid] = (
                "Fixed Key %d for %s (%s): %s [%s]. Switch Content mode on the left to swap Bossing vs. "
                "General Content keys, or click Set Fixed Keys... to override for %s." % (
                    n + 1, doll, mode_lbl, nm, fk_src or "default", fname or "this doll"))

        ek = self._expansion_name_for(doll)
        if ek:
            tv.insert("", "end", iid="ek0", values=("Expansion Key", ek, "", "assumed owned", "equip", ""),
                      tags=("peak",))
            self.key_kit_hints["ek0"] = "Peak / Expansion Key on global for %s: %s." % (doll, ek)

        kp = self.kplan
        n_common = 0
        has_aff = False
        doll_evs: List[KP.EvolveItem] = []
        if kp is None or kp.scan is None:
            tv.insert("", "end", iid="key_none", values=("Common Keys", "(no key scan yet: Run tab, step 5)", "",
                                                         "", "", ""), tags=("empty",))
        else:
            dk = kp.for_doll(fname, doll) or kp.any_for(doll)
            if dk is not None:
                knum = {id(e): n for n, e in enumerate(kp.evolve, 1)}
                rows = [("Affinity Key", dk.affinity, "aff")] + [
                    ("Common Key %d" % (n + 1), k, "common") for n, k in enumerate(dk.common)]
                n_common = sum(1 for k in dk.common if k is not None)
                has_aff = dk.affinity is not None
                for n, (slot, k, base_tag) in enumerate(rows):
                    iid = "key%d" % n
                    self.key_kit_map[iid] = (slot, k)
                    if k is None:
                        tv.insert("", "end", iid=iid, values=(slot, "(none free)", "", "", "", ""), tags=("empty",))
                        continue
                    stats = ", ".join("%s %.1f%%" % (KP.S.short(s), v / 10.0) for s, v in k.values().items())
                    if k.unknown_rows:
                        stats = (stats + ", " if stats else "") + ("%d Locked" % k.unknown_rows)
                    ev = next((e for e in kp.evolve if e.key is k), None)
                    if ev is not None:
                        doll_evs.append(ev)
                        chain, cond, gold = ev.cost()
                        row_tag = _key_tag(ev)
                        state = "⚠ %s · K%d: %s" % (_key_badge(ev), knum[id(ev)], ev.steps_text())
                        plan = "%d steps · %s" % (ev.n_steps, _gold(gold))
                    elif k.kind == KP.K.AFFINITY:
                        row_tag = "aff"
                        state = ("✓ Her own Affinity Key" if KP.same_doll(k.doll, doll)
                                 else "✓ Borrowed (%s's)" % (k.doll or "?"))
                        plan = "keep"
                    elif k.kind == KP.K.SKILL:
                        row_tag = "key_done"
                        state = "✓ Maxed (5.0%% ×3 · %s's skill)" % (k.doll or "?")
                        plan = "✓ done"
                    elif k.blue:
                        row_tag = "fixed"
                        state = "blue key (cannot evolve)"
                        plan = "keep"
                    elif not k.evolvable() and k.unknown_rows == 0:
                        row_tag = "key_done"
                        state = "✓ Maxed (5.0%)"
                        plan = "✓ done"
                    else:
                        row_tag = base_tag
                        state = "off-stats (no upgrade needed)"
                        plan = "keep"
                    users = [d for t in kp.teams.values() for d, x in t.items() if d != doll and k in x.keys()]
                    tv.insert("", "end", iid=iid, values=(slot, k.short_name, stats, state, plan,
                                                          ", ".join(dict.fromkeys(users))), tags=(row_tag,))
                    if ev is not None:
                        chain, cond, gold = ev.cost()
                        self.key_kit_hints[iid] = (
                            "[%s] %s in %s - Storeroom > Keys (Rarity), #%d of scan #%d (%s).\n"
                            "Plan (K%d): %s (%d steps · ~%d chain keys, %d Conductor VI, %s gold).%s" % (
                                _key_badge(ev), slot, dk.formation, k.pos, kp.scan["id"], k.label(),
                                knum[id(ev)], ev.steps_text(), ev.n_steps, chain, cond, _gold(gold),
                                (" Currently equipped by %s." % k.equipped_by) if k.equipped_by else ""))
                    else:
                        self.key_kit_hints[iid] = ("%s in %s: Storeroom > Keys, #%d of key scan #%d (%s).%s" % (
                            slot, dk.formation, k.pos, kp.scan["id"], k.label(),
                            (" Currently equipped by %s." % k.equipped_by) if k.equipped_by else ""))

        # Build crisp top summary banner + tab badge + button label
        summary = self._kit_keys_text(doll).lstrip("\n")
        head_tag = "Mode: %s · Fixed Keys: %s" % (mode_lbl, fk_src or "none")
        if kp is not None and kp.scan is not None:
            if doll_evs:
                ch = sum(e.cost()[0] for e in doll_evs)
                co = sum(e.cost()[1] for e in doll_evs)
                gd = sum(e.cost()[2] for e in doll_evs)
                upg_line = "⚠ %d key%s to upgrade on %s: %s (~%s chain · %s cond · %s gold)" % (
                    len(doll_evs), "" if len(doll_evs) == 1 else "s", doll,
                    ", ".join(e.key.short_name for e in doll_evs),
                    "{:,}".format(ch), "{:,}".format(co), _gold(gd))
            else:
                upg_line = "✓ All %d Common Keys on %s in %s are maxed - nothing to upgrade." % (
                    n_common, doll, fname or "this team")
            self.v_key_summary.set("%s\n%s\n%s" % (head_tag, upg_line, summary))
            tab_badge = "⚠ %d" % len(doll_evs) if doll_evs else "✓"
            self.nb_kit.tab(1, text="Keys (%d%s · %s)" % (n_common, "+Aff" if has_aff else "", tab_badge))
        else:
            self.v_key_summary.set("%s\nNo key scan yet: Run tab, step 5 (Scan keys)." % head_tag)
            self.nb_kit.tab(1, text="Keys")

        if hasattr(self, "b_evolve_doll"):
            self.b_evolve_doll.configure(
                text=("Evolve %s's %d key%s" % (doll, len(doll_evs), "" if len(doll_evs) == 1 else "s"))
                if doll_evs else "All keys ✓ maxed")
            self.b_evolve_doll.state(["!disabled"] if doll_evs else ["disabled"])
        self._set_hint(self.t_key_hint, "Click any key row above for its Storeroom position and cost; double-click "
                                        "an orange/amber/blue row (or press Evolve %s's keys) to evolve." % doll)

    def _fill_gd_subtab(self, doll: str) -> None:
        """Populate the dedicated Growth Data (Remolding) sub-tab."""
        tv = self.tv_gd_kit
        tv.delete(*tv.get_children())
        clv = int((self.st.get("core_levels") or {}).get(doll, 60))
        self.cb_core.set({60: "Lv.60 (Blossom)", 45: "Lv.45 (Bud)", 30: "Lv.30 (Shoot)"}.get(clv, "Lv.60 (Blossom)"))
        gp = getattr(self.app, "growth_plan", None)
        gb = gp.builds.get(doll) if gp is not None else None
        if gb is None or not gb.pieces:
            self.v_gd_summary.set("No Growth Data build yet: import inventory.json on the Growth Data tab.")
            self.nb_kit.tab(2, text="Growth Data (-)")
            self._set_hint(self.t_gd_traits, "")
            return
        from . import growth as G
        cap_note = (" (capped at Lv.%d)" % clv) if clv < 60 else ""
        self.v_gd_summary.set("Tier: %s%s  ·  Imago Factor: %s  ·  Score: %.2f%s" % (
            gb.tier_name, cap_note, gb.points_text(), gb.score,
            ("  ·  " + "; ".join(gb.notes)) if gb.notes else ""))
        for n, p in enumerate(gb.pieces):
            sub = ", ".join("%s %d" % a for a in p.aux)
            tv.insert("", "end", iid="gd%d" % n, values=(
                "Slot %d (%s)" % (n + 1, G.PIECE_NAMES.get(p.type, p.type)),
                "%s %s %d" % (p.rarity, p.main, p.main_level), sub, gb.tier_name, "equip",
                p.equipped or ""), tags=("gd",))
        lines = []
        for eff_name, (lv, cap, val) in gb.effects.items():
            lines.append("• %s: Lv.%d/%d%s" % (eff_name, lv, cap, (" (+%.1f%%)" % val) if val else ""))
        if gb.over_cap:
            lines.append("\nOver cap (still counts for Imago Factor): " + "; ".join(gb.over_cap))
        self._set_hint(self.t_gd_traits, "\n".join(lines))
        self.nb_kit.tab(2, text="Growth Data (%s)" % gb.tier_name)

    def set_core_level(self) -> None:
        """Save the selected doll's Growth Data core level (30 / 45 / 60) and re-solve her build."""
        if not self.sel_doll:
            return
        val = self.cb_core.get()
        lv = 30 if "30" in val else (45 if "45" in val else 60)
        cores = self.st.setdefault("core_levels", {})
        if lv == 60:
            cores.pop(self.sel_doll, None)
        else:
            cores[self.sel_doll] = lv
        self._save()
        self._schedule_growth_sync()

    def _kit_keys_text(self, doll: str) -> str:
        """Her keys in the team picked (else her first team): totals now and once queued evolve steps are built."""
        kp = self.kplan
        if kp is None or kp.scan is None:
            return ""
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else ""
        dk = kp.for_doll(fname, doll) or kp.any_for(doll)
        if dk is None:
            return ""
        now, after = dk.totals_text(), dk.totals_text(True)
        txt = "Keys in %s: stats now %s" % (dk.formation, now or "none")
        txt += ("; after evolving %s." % after) if after != now else "."
        if dk.notes:
            txt += " (" + "; ".join(dk.notes) + ")"
        return txt

    def _farm_text(self, doll: str, kit: P.Kit, best: List[str]) -> str:
        """Why her set slots are empty: what the scan has of her set for each of them, and who uses it."""
        pl = self.plan
        bits, used = [], False
        for slot, total, free, users in pl.set_status(doll, kit.set_name):
            txt = "%s %d" % (slot, total)
            if total and free == 0:
                txt += " (used by %s)" % ", ".join(users)
            elif free < total:
                txt += " (%d free, the rest used by %s)" % (free, ", ".join(users))
            used = used or free < total
            bits.append(txt)
        txt = ("No full %s set is free for her, so her set slots stay empty (use off-set pieces until farmed). "
               "Scan has: %s%s." % (kit.set_name, ", ".join(bits),
                                    "; a piece can't be used twice in one formation" if used else ""))
        others = [s for s in best if s != kit.set_name]
        full = [s for s in others if all(free > 0 for _, _, free, _ in pl.set_status(doll, s))]
        if full:
            txt += " A full %s set is free for her: pick it with Use this set." % " / ".join(full)
        return txt

    def _fixed_picks_with_source(self, doll: str, fname: str = "", cmode: Optional[str] = None) -> Tuple[List[str], str]:
        """Her Fixed Keys and source: per-formation override -> global override -> Bossing/General preset."""
        from .formapc import formation_mode
        from .formkeys import fixed_picks_with_source
        if not fname:
            forms = self.st.get("formations", [])
            fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else ""
        mode = cmode or (formation_mode(fname, self.st) if fname else "bossing")
        return fixed_picks_with_source(doll, mode=mode, st=self.st, formation=fname)

    def _fixed_picks_for(self, doll: str) -> List[str]:
        """Her Fixed Keys for the currently selected formation's Content mode."""
        return self._fixed_picks_with_source(doll)[0]

    def _expansion_name_for(self, doll: str) -> Optional[str]:
        import json
        from .formkeys import EXPANSION_JSON
        from .textparse import squash
        try:
            with open(EXPANSION_JSON, encoding="utf-8") as fh:
                data = json.load(fh).get("expansion_keys", {})
        except (OSError, ValueError):
            return None
        for k, v in data.items():
            if squash(k) == squash(doll) and v:
                return str(v)
        return None

    def _fill_apc_subtab(self, doll: str) -> None:
        """Populate the dedicated Fire Control (APC) sub-tab."""
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else "_default"
        from .formapc import apc_with_source, movement_with_source
        code, src = apc_with_source(fname, doll, self.st)
        move, msrc = movement_with_source(fname, doll, self.st)
        self.cb_move.set(move if move else "Auto (from code)")
        self.v_move_src.set(("(%s)" % msrc) if msrc else "")
        if code or move:
            parts = []
            if code:
                parts.append("code: %s" % src)
            if move:
                parts.append("move: %s" % move)
            self.v_apc_status.set("%s - Fire Control active (%s)" % (doll, " · ".join(parts)))
            self._set_hint(self.t_apc_code, code or "(none - Movement Strategy only)")
            self.nb_kit.tab(3, text="Fire Control (%s)" % (move[:3] if (move and not code) else "Set"))
        else:
            self.v_apc_status.set("%s - No Fire Control code or movement set for %s (skipped during setup)" % (doll, fname))
            self._set_hint(self.t_apc_code, "(none)")
            self.nb_kit.tab(3, text="Fire Control (-)")

    def set_apc_movement(self) -> None:
        """Save the selected doll's Movement Strategy (Aggressive / Balanced / Defensive) for this formation."""
        if not self.sel_doll:
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else "_default"
        val = self.cb_move.get()
        moves = self.st.setdefault("apc_move", {})
        if val in ("Aggressive", "Balanced", "Defensive"):
            moves.setdefault(fname, {})[self.sel_doll] = val
        else:
            (moves.get(fname) or {}).pop(self.sel_doll, None)
        self._save()
        self._fill_apc_subtab(self.sel_doll)

    def set_formation_content(self) -> None:
        """Assign the current formation as Bossing / Gunsmoke vs General Content (controls APC & Fixed Keys)."""
        i = self._sel_formation()
        if i is None:
            return
        f = self.st["formations"][i]
        mode = "general" if "general" in self.cb_content.get().lower() else "bossing"
        f["content"] = mode
        self._save()
        self._fill_formations()
        if self.sel_doll and self.plan and self.sel_doll in self.plan.kits:
            self._fill_keys_subtab(self.sel_doll)
            self._fill_apc_subtab(self.sel_doll)

    def _on_key_kit(self, _e=None) -> None:
        sel = self.tv_key_kit.selection()
        if sel:
            self._set_hint(self.t_key_hint, self.key_kit_hints.get(sel[0], ""))

    def _on_kit(self, _e=None) -> None:
        sel = self.tv_kit.selection()
        if not sel or self.sel_doll is None or sel[0] not in self.kit_rows:
            return
        slot = self.kit_rows.get(sel[0])
        self.sel_slot = slot
        pl = self.plan
        kit = pl.kits[self.sel_doll]
        cands = pl.candidates(self.sel_doll, slot)
        total = len(P.rank(pl.pieces, pl.dolls[self.sel_doll], slot,
                           None if slot == kit.slots[0] else kit.set_name, **pl.stops))
        if kit.farm and slot != kit.slots[0]:
            self.v_cand.set("Nothing is recommended for this slot: no full %s set is free for %s, so use an off-set "
                            "piece until it's farmed. The scan's %s %s pieces (%d), only for reference:" % (
                                kit.set_name, self.sel_doll, kit.set_name, slot, total))
        else:
            self.v_cand.set("Top %d of %d %s pieces%s for %s, best first: stats that fit her, then already done, "
                            "then best base." % (len(cands), total, slot, (" on %s" % kit.set_name)
                                                 if slot != kit.slots[0] and kit.set_name else "", self.sel_doll))
        tv = self.tv_cand
        tv.delete(*tv.get_children())
        self.cand_rows = {}
        chosen = kit.chosen.get(slot)
        for n, e in enumerate(cands, 1):
            iid = "c%d" % n
            self.cand_rows[iid] = e
            users = [u for u in pl.users.get(e.piece.key, []) if u != self.sel_doll]
            mates = [u for u in users if u in pl.mates.get(self.sel_doll, set())]
            if chosen is not None and e.piece.key == chosen.piece.key:
                mark = " (her pick)"
            elif mates:
                mark = " (taken: %s is in a formation with her)" % ", ".join(mates)
            elif users:
                mark = " (also in %s's kit)" % ", ".join(users)
            else:
                mark = ""
            set_col = _set_label(e.piece)
            tv.insert("", "end", iid=iid, values=(n, set_col, e.piece.name + mark, _stats_short(e.piece),
                                                  e.state(), e.reason()),
                      tags=(T.state_tag(e.state()),))
        self._set_hint(self.t_hint, self._why_and_hint(chosen) if chosen is not None else "")

    def _why_and_hint(self, e: P.Eval) -> str:
        return "Why this rank: %s.\n%s" % (e.reason(), self.plan.hint(e.piece))

    def _on_cand(self, _e=None) -> None:
        sel = self.tv_cand.selection()
        if sel and sel[0] in self.cand_rows:
            self._set_hint(self.t_hint, self._why_and_hint(self.cand_rows[sel[0]]))

    def _on_queue(self, _e=None) -> None:
        """Only Q, E and K rows stay picked: a doll's row picks her Q pieces and K keys, checked
        and info rows drop out. Updates both the location hint and live cost summary."""
        tv = self.tv_q
        sel = tv.selection()
        kinds = getattr(self, "q_kinds", {})
        want: List[str] = []
        for i in sel:
            k = kinds.get(i)
            if k == "doll":
                want += [c for c in self.q_kids.get(i, []) if c not in want]
            elif k in ("queue", "extreme", "key") and i not in want:
                want.append(i)
        focus = tv.focus()
        if focus in self.q_hints:
            self._set_hint(self.t_qhint, self.q_hints[focus])
        if set(want) != set(sel):
            tv.selection_set(want)
        self._update_qsel_summary(want)

    def _update_qsel_summary(self, sel: Optional[Sequence[str]] = None) -> None:
        """Show live combined cost totals for whatever Q / E / K rows are currently selected in the queue."""
        if not hasattr(self, "v_qsel"):
            return
        picked = list(sel if sel is not None else self.tv_q.selection())
        qs = list({id(self.queue_rows[i]): self.queue_rows[i] for i in picked if i in self.queue_rows}.values())
        xs = list({self.extreme_rows[i].ev.piece.pos: self.extreme_rows[i] for i in picked
                   if i in self.extreme_rows}.values())
        ks = list({id(self.key_rows[i]): self.key_rows[i] for i in picked if i in self.key_rows}.values())
        parts = []
        if qs:
            rolls = sum(q.ev.rolls for q in qs)
            gold = sum(q.ev.rolls * (P.GOLD_PER_ROLL + (8000 * len(q.ev.piece.stats) if q.ev.mode != "carry" else 0))
                       for q in qs)
            parts.append("%d Q piece%s (~%.0f rolls · %s gold)" % (
                len(qs), "" if len(qs) == 1 else "s", rolls, _gold(gold)))
        if xs:
            chips = sum(x.total_chips for x in xs)
            parts.append("%d E piece%s (~%d gold chips · %s gold)" % (
                len(xs), "" if len(xs) == 1 else "s", chips, _gold(chips * 50000)))
        if ks:
            ch = sum(e.cost()[0] for e in ks)
            co = sum(e.cost()[1] for e in ks)
            gd = sum(e.cost()[2] for e in ks)
            parts.append("%d K key%s (~%s chain · %s cond · %s gold)" % (
                len(ks), "" if len(ks) == 1 else "s", "{:,}".format(ch), "{:,}".format(co), _gold(gd)))
        if parts:
            self.v_qsel.set("Selected: " + "  |  ".join(parts))
        else:
            self.v_qsel.set("Click a doll to select all her Q pieces & K keys; Ctrl+click or Shift+click picks "
                            "several. Orange K rows = 2 locked rows; amber = 1 locked row; blue = boost.")

    @staticmethod
    def _set_hint(t: tk.Text, text: str) -> None:
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", text)
        t.configure(state="disabled")

    # ---- calibrate in the game ------------------------------------------------------------------
    def calibrate_this(self) -> None:
        """The piece selected in the list of best pieces, else her kit's piece for the selected slot. Not for a
        set slot left empty for farming (no materials go into a set she can't complete)."""
        e, slot = None, self.sel_slot
        kit = self.plan.kits.get(self.sel_doll) if self.plan is not None and self.sel_doll else None
        if kit is not None and kit.farm and slot in kit.slots[1:]:
            messagebox.showinfo("Planner", "%s's set slots are empty: no full %s set is free for her, so nothing is "
                                           "calibrated for them (use an off-set piece until it's farmed). To "
                                           "calibrate a piece another doll uses, pick it in her kit or in the "
                                           "Upgrade queue." % (self.sel_doll, kit.set_name))
            return
        sel = self.tv_cand.selection()
        if sel and sel[0] in self.cand_rows:
            e = self.cand_rows[sel[0]]
        elif self.plan is not None and self.sel_doll in self.plan.kits and slot:
            e = self.plan.kits[self.sel_doll].chosen.get(slot)
        if e is None:
            messagebox.showinfo("Planner", "Pick a doll on the left, then a slot of her kit (or a piece in the list "
                                           "under it).")
            return
        self.start_calibration([(e, "%s's %s" % (self.sel_doll, slot))])

    def calibrate_selected(self) -> None:
        """The picked Q rows, in queue order (Q1 first); a piece shared by two dolls runs once. Checked rows
        (done, support roll kept, Extreme calibrated) never get here."""
        qn = {id(q): n for n, q in enumerate(self.plan.queue)} if self.plan is not None else {}
        items = sorted({id(self.queue_rows[i]): self.queue_rows[i] for i in self.tv_q.selection()
                        if i in self.queue_rows}.values(), key=lambda q: qn.get(id(q), 0))
        if not items and self.tv_q.selection():
            messagebox.showinfo("Upgrade queue", "Only Q rows run with Calibrate selected. Use Extreme calibrate "
                                                 "for orange E rows, or Evolve selected keys for K rows.")
            return
        if not items:
            messagebox.showinfo("Upgrade queue", "Pick one or more Q rows first (click a doll for all her Q "
                                                 "pieces; Ctrl+click or Shift+click picks several). Checked rows are "
                                                 "done and can't be picked.")
            return
        self.start_calibration([(q.ev, "%s's %s" % (q.doll, q.slot)) for q in items])

    def extreme_calibrate_this(self) -> None:
        """Start Extreme Calibration on the selected piece in the Planner (follows Run tab supervision mode)."""
        pl = self.plan
        if pl is None or pl.scan is None:
            messagebox.showinfo("Planner", "No Storeroom scan yet: run step 4 (Scan) first.")
            return
        if self.app.busy:
            messagebox.showinfo("Planner", "A run is going. Let it finish (or stop it) first.")
            return
        if self.app.ocr is None:
            messagebox.showinfo("Planner", "The text reader is still loading. Try again in a moment.")
            return
        e = self._picked()
        if e is None or not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a piece in her kit list first.")
            return
        if not e.piece.all100:
            messagebox.showinfo("Planner", "#%d %s isn't eligible for Extreme Calibration yet: every stat must be "
                                           "calibrated to 100%%+ first (%s)." % (e.piece.pos, e.piece.name, e.state()))
            return
        if not e.done:
            if not messagebox.askyesno(
                    "Extreme Calibration",
                    "#%d %s is at %d%% (below your %d%% stop), so Extreme Calibration will spend extra gold chips "
                    "compared to normal calibration first.\n\nExtreme Calibrate it anyway?" % (
                        e.piece.pos, e.piece.name, e.piece.total, e.stop or 0),
                    icon="warning"):
                return
        d = pl.dolls.get(self.sel_doll)
        u_list = pl.users.get(e.piece.key, [])
        inv_set = set(pl.investment)
        raw_chips = P.extreme_chips(e.piece, d, u_list, inv_set) if d is not None else []
        chips = [(s, int(c)) for s, c in raw_chips if c is not None and int(c) > 0]
        unsure = [S.short(s) for s, c in raw_chips if c is None]
        if not chips:
            msg = "#%d %s has no gold chips planned." % (e.piece.pos, e.piece.name)
            if unsure:
                msg += " (Base level unsure for %s.)" % ", ".join(unsure)
            messagebox.showinfo("Planner", msg)
            return
        warn_bits = []
        if e.useless:
            warn_bits.append("off-stat %s" % "/".join(S.short(s) for s in e.useless))
        if e.base_max > 0 and (e.base_lv / float(e.base_max)) < 0.65:
            warn_bits.append("low base rolls (%d/%d - costs extra gold chips)" % (e.base_lv, e.base_max))
        if warn_bits:
            if not messagebox.askyesno(
                    "Low-Base / Off-Stat Extreme Warning",
                    "Heads up: #%d %s (%s) has %s.\n\nStats: %s\nPlanned chips: %s\n\n"
                    "Spend gold chips on it anyway?" % (
                        e.piece.pos, e.piece.name, self.sel_doll, "; ".join(warn_bits),
                        _stats_short(e.piece), " > ".join("%s %d" % (S.short(s), c) for s, c in chips)),
                    icon="warning"):
                return
        chip_txt = " > ".join("%s %d" % (S.short(s), c) for s, c in chips)
        self.app.start("extreme", {"scan_id": int(pl.scan["id"]), "targets": [{
            "pos": e.piece.pos, "name": e.piece.name,
            "label": "%s's %s (%s)" % (self.sel_doll, self.sel_slot or e.piece.slot, chip_txt),
            "chips": chips,
        }]})

    def extreme_calibrate_selected(self) -> None:
        """Start Extreme Calibration on the selected orange E rows in E1..En order (deduplicated by piece)."""
        pl = self.plan
        if pl is None or pl.scan is None:
            messagebox.showinfo("Upgrade queue", "No Storeroom scan yet: run step 4 (Scan) first.")
            return
        if self.app.busy:
            messagebox.showinfo("Upgrade queue", "A run is going. Let it finish (or stop it) first.")
            return
        if self.app.ocr is None:
            messagebox.showinfo("Upgrade queue", "The text reader is still loading. Try again in a moment.")
            return
        x_order = {x.ev.piece.pos: n for n, x in enumerate(pl.extreme)}
        by_pos = {}
        for i in self.tv_q.selection():
            if i in getattr(self, "extreme_rows", {}):
                x = self.extreme_rows[i]
                by_pos.setdefault(x.ev.piece.pos, x)
        xs = sorted(by_pos.values(), key=lambda x: x_order.get(x.ev.piece.pos, 999))
        if not xs:
            messagebox.showinfo("Upgrade queue", "Pick one or more orange E rows (E1, E2...) first.")
            return
        targets = []
        skipped = []
        low_base = []
        for x in xs:
            chips = [(s, int(c)) for s, c in x.chips if c is not None and int(c) > 0]
            if not chips or not x.ev.piece.all100:
                skipped.append("#%d %s" % (x.ev.piece.pos, x.ev.piece.name))
                continue
            reasons = []
            if x.ev.useless:
                reasons.append("off-stat %s" % "/".join(S.short(s) for s in x.ev.useless))
            if x.ev.base_max > 0 and (x.ev.base_lv / float(x.ev.base_max)) < 0.65:
                reasons.append("low base (%d/%d)" % (x.ev.base_lv, x.ev.base_max))
            if reasons:
                low_base.append("• #%d %s (%s's %s): %s - %s" % (
                    x.ev.piece.pos, x.ev.piece.name, x.doll, x.slot, "; ".join(reasons), x.chips_text()))
            targets.append({
                "pos": x.ev.piece.pos, "name": x.ev.piece.name,
                "label": "%s's %s (%s)" % (x.doll, x.slot, x.chips_text()),
                "chips": chips,
            })
        if not targets:
            messagebox.showinfo("Upgrade queue", "None of the selected pieces have known Extreme chips to spend: %s" %
                                ", ".join(skipped))
            return
        if low_base:
            if not messagebox.askyesno(
                    "Low-Base / Off-Stat Extreme Warning",
                    "Heads up: %d selected Extreme piece%s %s low base rolls or off-stats:\n\n%s\n\n"
                    "Continue Extreme Calibration anyway?" % (
                        len(low_base), "" if len(low_base) == 1 else "s",
                        "has" if len(low_base) == 1 else "have",
                        "\n".join(low_base[:10])),
                    icon="warning"):
                return
        self.app.start("extreme", {"scan_id": int(pl.scan["id"]), "targets": targets})

    # ---- key evolution launchers (Planner + Upgrade queue) --------------------------------------
    def evolve_this_key(self) -> None:
        """Evolve/unlock the Common Key currently selected in the Keys sub-tab."""
        kp = self.kplan
        if kp is None or kp.scan is None:
            messagebox.showinfo("Planner", "No key scan yet: run the key scan (Run tab, step 5) first.")
            return
        sel = self.tv_key_kit.selection()
        if not sel or sel[0] not in self.key_kit_map or not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a Common Key row in the Keys tab first.")
            return
        slot_lbl, k = self.key_kit_map[sel[0]]
        if k is None:
            messagebox.showinfo("Planner", "No key assigned to %s." % slot_lbl)
            return
        ev = next((e for e in kp.evolve if e.key is k), None)
        if ev is None:
            messagebox.showinfo("Planner", "%s (%s) is already ✓ maxed (no upgrades or unlocks queued)." % (
                k.short_name, slot_lbl))
            return
        self.app.start("evolve", {"items": [ev], "reserve": KP.reserve(self.st)})

    def evolve_doll_keys(self) -> None:
        """Evolve all unfinished Common Keys slotted on the currently selected doll in this team."""
        kp = self.kplan
        if kp is None or kp.scan is None:
            messagebox.showinfo("Planner", "No key scan yet: run the key scan (Run tab, step 5) first.")
            return
        if not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a doll on the left first.")
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else ""
        items = _evolve_items_for_doll(kp, fname, self.sel_doll)
        if not items:
            messagebox.showinfo("Planner", "All Common Keys on %s in %s are already ✓ maxed!" % (
                self.sel_doll, fname or "this team"))
            return
        self.app.start("evolve", {"items": items, "reserve": KP.reserve(self.st)})

    def evolve_team_keys(self) -> None:
        """Evolve all unfinished Common Keys across the currently selected team (deduplicated, in order)."""
        kp = self.kplan
        if kp is None or kp.scan is None:
            messagebox.showinfo("Planner", "No key scan yet: run the key scan (Run tab, step 5) first.")
            return
        forms = self.st.get("formations", [])
        if not forms or self.cur_form >= len(forms):
            return
        fm = forms[self.cur_form]
        fname = fm["name"]
        order = {id(e): n for n, e in enumerate(kp.evolve)}
        by_id: Dict[int, KP.EvolveItem] = {}
        for slot in fm.get("slots", []):
            doll = slot[0] if slot and slot[0] else None
            if not doll:
                continue
            for ev in _evolve_items_for_doll(kp, fname, doll):
                by_id.setdefault(id(ev), ev)
        items = sorted(by_id.values(), key=lambda e: order.get(id(e), 999))
        if not items:
            messagebox.showinfo("Planner", "All Common Keys in %s are already ✓ maxed!" % fname)
            return
        self.app.start("evolve", {"items": items, "reserve": KP.reserve(self.st)})

    def evolve_all_in_view(self) -> None:
        """Evolve all K keys currently shown in the Upgrade Queue view (deduplicated, in K order)."""
        kp = self.kplan
        if kp is None or not kp.evolve:
            messagebox.showinfo("Upgrade queue", "No keys to evolve: run the key scan (Run tab, step 5) first.")
            return
        order = {id(e): n for n, e in enumerate(kp.evolve)}
        items = sorted({id(e): e for e in self.key_rows.values()}.values(), key=lambda e: order.get(id(e), 999))
        if not items:
            messagebox.showinfo("Upgrade queue", "All keys in this view are already ✓ maxed (or switch Filter to "
                                                 "'All rows' / '⚠ Keys to upgrade').")
            return
        self.app.start("evolve", {"items": items, "reserve": KP.reserve(self.st)})

    def evolve_selected(self) -> None:
        """The picked K rows, in K order; a key shared by several dolls runs once."""
        kp = self.kplan
        if kp is None or not kp.evolve:
            messagebox.showinfo("Upgrade queue", "No keys to evolve: run the key scan (Run tab, step 5) first.")
            return
        order = {id(e): n for n, e in enumerate(kp.evolve)}
        items = sorted({id(self.key_rows[i]): self.key_rows[i] for i in self.tv_q.selection()
                        if i in self.key_rows}.values(), key=lambda e: order.get(id(e), 0))
        if not items:
            messagebox.showinfo("Upgrade queue", "Pick one or more K rows first (click a doll for all her K keys; "
                                                 "Ctrl+click or Shift+click picks several), or click 'Evolve all K "
                                                 "in view'.")
            return
        self.app.start("evolve", {"items": items, "reserve": KP.reserve(self.st)})

    def key_reserves(self) -> None:
        """What the evolve run never spends below (it stops before a Build that would go under)."""
        r = KP.reserve(self.st)
        names = (("chain", "Universal Chain Keys"), ("conductor", "Transcription Conductor VI"), ("gold", "gold"))
        new = {}
        for k, label in names:
            v = simpledialog.askinteger("Key reserves", "Keep at least this many %s (the evolve run stops before a "
                                                        "Build that would go below it):" % label,
                                        initialvalue=r[k], minvalue=0, parent=self.app.root)
            if v is None:
                return
            new[k] = v
        self.st["key_reserve"] = new
        self._save()
        self._fill_queue()

    def update_one_doll_in_game(self) -> None:
        """Open the selective Setup modal pre-checked to only the currently selected doll (Select Dolls unchecked),
        so you can update all her parts or pick just one part (e.g. Keys only / APC only) on her."""
        forms = self.st.get("formations", [])
        if not forms or self.sel_form is None:
            messagebox.showinfo("Planner", "Pick a doll card on the left first.")
            return
        i, j = self.sel_form
        if i >= len(forms):
            return
        f = forms[i]
        dolls = [s[0] if s and s[0] else None for s in f.get("slots", [])][:6]
        doll = dolls[j] if j < len(dolls) else None
        if not doll:
            messagebox.showinfo("Planner", "Slot %d of %s is empty." % (j + 1, f["name"]))
            return
        self.setup_in_game(only_slot=j)

    def sync_all_presets(self) -> None:
        """Pick multiple formations with saved preset numbers and sync them sequentially in one run."""
        forms = self.st.get("formations", [])
        eligible = [f for f in forms if f.get("preset")]
        if not eligible:
            messagebox.showinfo("Sync all presets", "No formations have a game preset # saved yet.\n\n"
                                                    "Run 'Set up in game...' on each formation once to save its "
                                                    "preset number.")
            return
        win = tk.Toplevel(self.app.root)
        win.title("Sync all presets")
        win.transient(self.app.root)
        ttk.Label(win, padding=(12, 10, 12, 4), text="Check the formations to sync in one run (in preset order):",
                  style="H.TLabel").pack(anchor="w")
        body = ttk.Frame(win, padding=(12, 4))
        body.pack(fill="both", expand=True)
        vars_list = []
        for f in sorted(eligible, key=lambda x: int(x.get("preset") or 99)):
            v = tk.BooleanVar(value=True)
            dolls = [s[0] for s in f.get("slots", []) if s and s[0]]
            ttk.Checkbutton(body, text="Preset %d - %s (%s)" % (f["preset"], f["name"], ", ".join(dolls)),
                            variable=v).pack(anchor="w", pady=2)
            vars_list.append((f, v))
        v_mode = tk.StringVar(value="full")
        mrow = ttk.Frame(win, padding=(12, 6))
        mrow.pack(fill="x")
        ttk.Radiobutton(mrow, text="Full setup (dolls + all gear)", value="full", variable=v_mode).pack(side="left")
        ttk.Radiobutton(mrow, text="Check only", value="check", variable=v_mode).pack(side="left", padx=12)

        def _go() -> None:
            items = []
            for f, v in vars_list:
                if not v.get():
                    continue
                dolls = [s[0] if s and s[0] else None for s in f.get("slots", [])][:6]
                if not any(dolls):
                    continue
                items.append({
                    "formation": f["name"], "preset": int(f["preset"]), "dolls": dolls,
                    "mode": v_mode.get(), "gear": self._formation_gear(f, dolls),
                })
            if not items:
                messagebox.showinfo("Sync all presets", "Check at least one formation.", parent=win)
                return
            win.destroy()
            self.app.start("formations_batch", {"items": items})

        brow = ttk.Frame(win, padding=12)
        brow.pack(fill="x")
        ttk.Button(brow, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(brow, text="Start batch sync", style="Accent.TButton", command=_go).pack(side="right", padx=(0, 8))
        win.grab_set()
        self.dialog = win

    def setup_in_game(self, only_slot: Optional[int] = None) -> None:
        """Structured dark Setup Preview modal: choose preset #, Apply vs Check only, toggle individual
        stages (Dolls, Weapons, Attachments, Keys, Growth Data, Fire Control) or single-part
        shortcuts (e.g. APC only, Keys only, Attachments only), pick any subset of dolls (1..6), inspect
        the live 6-slot loadout table, and start in one click."""
        forms = self.st.get("formations", [])
        if not forms:
            return
        f = forms[self.cur_form]
        dolls = [s[0] if s and s[0] else None for s in f.get("slots", [])][:6]
        if not any(dolls):
            messagebox.showinfo("Planner", "%s has no dolls." % f["name"])
            return
        gear = self._formation_gear(f, dolls)

        win = tk.Toplevel(self.app.root)
        win.title("Set up in game - %s%s" % (
            f["name"], (" (%s only)" % dolls[only_slot]) if (only_slot is not None and dolls[only_slot]) else ""))
        win.transient(self.app.root)
        win.minsize(940, 560)

        top = ttk.Frame(win, padding=(12, 10, 12, 6))
        top.pack(fill="x")
        ttk.Label(top, text=f["name"], style="Title.TLabel").pack(side="left")
        ttk.Label(top, text="Game Preset #").pack(side="left", padx=(18, 6))
        v_preset = tk.StringVar(value=str(f.get("preset") or 1))
        ttk.Spinbox(top, from_=1, to=99, width=4, textvariable=v_preset).pack(side="left")
        v_mode = tk.StringVar(value="apply")
        ttk.Radiobutton(top, text="Apply & Save", value="apply", variable=v_mode).pack(side="left", padx=(20, 6))
        ttk.Radiobutton(top, text="Check only (read-only)", value="check", variable=v_mode).pack(side="left", padx=6)

        parts = ttk.LabelFrame(win, text="1. Parts to sync (check any combination, or use a shortcut)",
                               padding=(10, 6))
        parts.pack(fill="x", padx=12, pady=(2, 6))
        scope_gear = [gear[only_slot]] if (only_slot is not None and only_slot < len(gear)) else gear
        v_dolls = tk.BooleanVar(value=(only_slot is None))
        v_weap = tk.BooleanVar(value=any(g and g.get("weapon") for g in scope_gear))
        v_att = tk.BooleanVar(value=any(g and g.get("pieces") for g in scope_gear))
        v_keys = tk.BooleanVar(value=any(g and g.get("keys") for g in scope_gear))
        v_gd = tk.BooleanVar(value=any(g and g.get("growth") for g in scope_gear))
        v_apc = tk.BooleanVar(value=any(g and g.get("apc") for g in scope_gear))

        prow1 = ttk.Frame(parts)
        prow1.pack(fill="x")
        prow2 = ttk.Frame(parts)
        prow2.pack(fill="x", pady=(6, 0))

        dolls_box = ttk.LabelFrame(win, text="2. Dolls to update (pick 1, several, or all - click a row below to toggle too)",
                                   padding=(10, 6))
        dolls_box.pack(fill="x", padx=12, pady=(0, 6))
        drow = ttk.Frame(dolls_box)
        drow.pack(fill="x")
        doll_vars: Dict[int, tk.BooleanVar] = {}
        for idx, d in enumerate(dolls):
            if not d:
                continue
            v = tk.BooleanVar(value=(True if only_slot is None else idx == only_slot))
            doll_vars[idx] = v

        cols = ("run", "slot", "doll", "weapon", "set", "keys", "gd", "apc")
        tv = ttk.Treeview(win, columns=cols, show="headings", height=6)
        for c, w, t in (("run", 48, "Run"), ("slot", 65, "Slot"), ("doll", 135, "Doll"), ("weapon", 140, "Weapon"),
                        ("set", 150, "Attachments"), ("keys", 135, "Keys"), ("gd", 105, "Growth Data"),
                        ("apc", 125, "Fire Control")):
            tv.heading(c, text=t)
            tv.column(c, width=w, anchor="w")
        tv.tag_configure("active", foreground=T.TEXT)
        tv.tag_configure("skip", foreground=T.MUTED)
        tv.pack(fill="both", expand=True, padx=12, pady=4)
        row_to_idx: Dict[str, int] = {}

        def _refresh_preview() -> None:
            tv.delete(*tv.get_children())
            row_to_idx.clear()
            for idx, (d, g) in enumerate(zip(dolls, gear)):
                slot_lbl = "Sustain" if idx == 5 else "Slot %d" % (idx + 1)
                if not d:
                    tv.insert("", "end", values=("", slot_lbl, "(empty)", "", "", "", "", ""), tags=("skip",))
                    continue
                picked = bool(doll_vars.get(idx) and doll_vars[idx].get())
                g = g or {}
                w_txt = (g.get("weapon") or "-") if (picked and v_weap.get()) else "-"
                pcs = (g.get("pieces") or {}) if (picked and v_att.get()) else {}
                set_nm = next((p["set_name"] for p in pcs.values() if p.get("set_name")), "")
                att_txt = "%d pcs%s" % (len(pcs), (" (%s)" % set_nm.replace(" Boost", "")) if set_nm else "") if pcs else "-"
                kd = (g.get("keys") or {}) if (picked and v_keys.get()) else {}
                n_fk = len(kd.get("fixed") or [])
                n_ck = sum(1 for x in (kd.get("common") or []) if x is not None)
                k_txt = "%d Fix · %d Com%s" % (n_fk, n_ck, " +Aff" if kd.get("affinity") else "") if kd else "-"
                gd_d = (g.get("growth") or {}) if (picked and v_gd.get()) else {}
                gd_txt = "%s (6 pcs)" % gd_d.get("tier", "?") if gd_d else "-"
                apc_d = g.get("apc") if (picked and v_apc.get()) else None
                if isinstance(apc_d, dict):
                    apc_bits = []
                    if apc_d.get("code"):
                        apc_bits.append("Code")
                    if apc_d.get("movement"):
                        apc_bits.append(apc_d["movement"])
                    apc_txt = " · ".join(apc_bits) or "-"
                else:
                    apc_txt = "Set" if apc_d else "-"
                has_work = any(x != "-" for x in (w_txt, att_txt, k_txt, gd_txt, apc_txt)) or v_dolls.get()
                run_lbl = "✓" if (picked and has_work) else ("dolls" if v_dolls.get() else "skip")
                iid = tv.insert("", "end", values=(run_lbl, slot_lbl, d, w_txt, att_txt, k_txt, gd_txt, apc_txt),
                                tags=("active" if (picked and has_work) else "skip",))
                row_to_idx[iid] = idx

        def _set_parts(only: Optional[str] = None) -> None:
            if only is None:
                v_dolls.set(True)
                v_weap.set(any(g and g.get("weapon") for g in gear))
                v_att.set(any(g and g.get("pieces") for g in gear))
                v_keys.set(any(g and g.get("keys") for g in gear))
                v_gd.set(any(g and g.get("growth") for g in gear))
                v_apc.set(any(g and g.get("apc") for g in gear))
            else:
                v_dolls.set(only == "dolls")
                v_weap.set(only == "weapon")
                v_att.set(only == "pieces")
                v_keys.set(only == "keys")
                v_gd.set(only == "growth")
                v_apc.set(only == "apc")
            _refresh_preview()

        def _set_dolls(val: bool) -> None:
            for var in doll_vars.values():
                var.set(val)
            _refresh_preview()

        for txt, var in (("Dolls (Select Dolls)", v_dolls), ("Weapons", v_weap), ("Attachments", v_att),
                         ("Keys (Neural Helix)", v_keys), ("Growth Data", v_gd), ("Fire Control (APC)", v_apc)):
            ttk.Checkbutton(prow1, text=txt, variable=var, command=_refresh_preview).pack(side="left", padx=(0, 14))
        ttk.Label(prow2, text="Quick:", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        for txt, key in (("All parts", None), ("Weapons only", "weapon"), ("Attachments only", "pieces"),
                         ("Keys only", "keys"), ("Growth only", "growth"), ("APC only", "apc")):
            ttk.Button(prow2, text=txt, command=lambda k=key: _set_parts(k)).pack(side="left", padx=(0, 6))

        for idx, var in doll_vars.items():
            ttk.Checkbutton(drow, text="%d. %s" % (idx + 1, dolls[idx]), variable=var,
                            command=_refresh_preview).pack(side="left", padx=(0, 12))
        ttk.Button(drow, text="None", command=lambda: _set_dolls(False)).pack(side="right")
        ttk.Button(drow, text="All dolls", command=lambda: _set_dolls(True)).pack(side="right", padx=(0, 6))

        def _on_row_click(_e=None) -> None:
            sel = tv.selection()
            if sel and sel[0] in row_to_idx:
                idx = row_to_idx[sel[0]]
                if idx in doll_vars:
                    doll_vars[idx].set(not doll_vars[idx].get())
                    _refresh_preview()

        tv.bind("<Double-1>", _on_row_click)
        _refresh_preview()

        v_note = tk.StringVar(value="Open Formation > any preset in the game before starting. Double-click any row "
                                    "to toggle that doll. Stop any time with %s." % self.app.s.key_stop)
        ttk.Label(win, textvariable=v_note, style="Muted.TLabel", padding=(12, 4)).pack(anchor="w")

        def _start() -> None:
            try:
                n = int(v_preset.get())
                if not (1 <= n <= 99):
                    raise ValueError()
            except ValueError:
                messagebox.showerror("Set up in game", "Preset # must be between 1 and 99.", parent=win)
                return
            if f.get("preset") != n:
                f["preset"] = n
                self._save()
            others = [x["name"] for x in forms if x is not f and x.get("preset") == n]
            if others and not messagebox.askyesno("Set up in game", "Preset %d is also set for %s. Use it for %s "
                                                                    "anyway?" % (n, ", ".join(others), f["name"]),
                                                  parent=win):
                return
            filt_gear = []
            for idx, g in enumerate(gear):
                if not g or not (idx in doll_vars and doll_vars[idx].get()):
                    filt_gear.append(None)
                    continue
                fg = {}
                if v_weap.get() and g.get("weapon"):
                    fg["weapon"] = g["weapon"]
                if v_att.get() and g.get("pieces"):
                    fg["pieces"] = g["pieces"]
                if v_keys.get() and g.get("keys"):
                    fg["keys"] = g["keys"]
                if v_gd.get() and g.get("growth"):
                    fg["growth"] = g["growth"]
                if v_apc.get() and g.get("apc"):
                    fg["apc"] = g["apc"]
                filt_gear.append(fg or None)
            has_gear = any(filt_gear)
            if not v_dolls.get() and not has_gear:
                messagebox.showinfo("Set up in game", "Check at least one doll and one part with planned data "
                                                      "(or check Dolls).", parent=win)
                return
            mode = "check" if v_mode.get() == "check" else ("full" if has_gear else "dolls")
            win.destroy()
            self.app.start("formation", {
                "formation": f["name"], "preset": n, "dolls": dolls, "mode": mode,
                "gear": filt_gear, "skip_dolls": not v_dolls.get(), "confirmed": True,
            })

        brow = ttk.Frame(win, padding=12)
        brow.pack(fill="x")
        ttk.Button(brow, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(brow, text="Start in game", style="Accent.TButton", command=_start).pack(side="right", padx=(0, 8))
        win.grab_set()
        self.dialog = win

    def _formation_gear(self, f: dict, dolls) -> list:
        """Per formation slot: the planned weapon and kit pieces (what the run looks for in the game)."""
        out = []
        sps = (self.plan.slot_plans.get(f["name"]) if self.plan is not None else None) or []
        for i, d in enumerate(dolls):
            if not d:
                out.append(None)
                continue
            weapon = sps[i].weapon if i < len(sps) and sps[i].doll == d else None
            pieces = {}
            kit = self.plan.kits.get(d) if self.plan is not None else None
            if kit is not None:
                for slot in kit.slots:
                    e = kit.chosen.get(slot)
                    if e is None:
                        continue
                    p = e.piece
                    pieces[slot] = {"pos": p.pos, "name": p.name, "slot": p.slot, "set_name": p.set_name,
                                    "stats": list(p.stats), "shown": dict(p.shown),
                                    "calibrated": bool(p.calibrated), "extreme": bool(p.extreme)}
            keys = None
            try:
                from .formapc import formation_mode
                from .formkeys import keys_for
                dk = self.kplan.for_doll(f["name"], d) if getattr(self, "kplan", None) is not None else None
                cmode = formation_mode(f["name"], self.st)
                keys = keys_for(d, dk, mode=cmode, st=self.st, formation=f["name"])
                if not (keys["fixed"] or any(keys["common"]) or keys["affinity"]):
                    keys = None
            except Exception:
                keys = None
            growth = None
            try:
                from .formgrowth import growth_for
                growth = growth_for(d, getattr(self.app, "growth_plan", None))
            except Exception:
                growth = None
            apc = None
            try:
                from .formapc import apc_plan_for
                apc = apc_plan_for(f["name"], d, self.st)
            except Exception:
                apc = None
            out.append({"weapon": weapon, "pieces": pieces, "keys": keys, "growth": growth, "apc": apc}
                       if (weapon or pieces or keys or growth or apc) else None)
        return out

    def mark_extreme_done(self) -> None:
        """Check off the picked E rows: Extreme Calibration finished, no more gold chips planned for them."""
        by_pos = {}
        for i in self.tv_q.selection():
            if i in getattr(self, "extreme_rows", {}):
                x = self.extreme_rows[i]
                by_pos.setdefault(x.ev.piece.pos, x)
        xs = list(by_pos.values())
        if not xs:
            messagebox.showinfo("Upgrade queue", "Pick one or more orange E rows (pieces for Extreme Calibration) "
                                                 "first. To undo a mark, pick the piece in the Planner and press "
                                                 "Extreme done / undo.")
            return
        names = "\n".join("E: %s (%s's %s)" % (x.ev.piece.name, x.doll, x.slot) for x in xs)
        if not messagebox.askyesno("Upgrade queue", "Mark as Extreme done (no more gold chips planned, checked off "
                                                    "in the queue)?\n\n%s" % names):
            return
        marks = self.st.setdefault("extreme_done", [])
        for x in xs:
            if P.is_marked(x.ev.piece, self.st, self.plan.pieces) is None:
                marks.append(P.extreme_mark(x.ev.piece, self.plan.pieces))
        self._save()
        self.refresh()

    def edit_apc_code(self) -> None:
        """Set or clear the Fire Control (APC) share code for the selected doll in this formation."""
        if not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a doll on the left first.")
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else "_default"
        from .formapc import apc_for
        cur = apc_for(fname, self.sel_doll, self.st) or ""
        val = simpledialog.askstring(
            "Fire Control Preset (APC)",
            "Paste the APC share code for %s in %s (leave blank to clear):" % (self.sel_doll, fname),
            initialvalue=cur, parent=self.app.root)
        if val is None:
            return
        val = val.strip()
        codes = self.st.setdefault("apc_codes", {})
        if val:
            codes.setdefault(fname, {})[self.sel_doll] = val
        else:
            (codes.get(fname) or {}).pop(self.sel_doll, None)
        self._save()
        self.refresh()

    def clear_apc_code(self) -> None:
        """Clear the saved Fire Control (APC) code for the selected doll in this formation."""
        if not self.sel_doll:
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else "_default"
        codes = self.st.get("apc_codes") or {}
        if (codes.get(fname) or {}).pop(self.sel_doll, None) is not None:
            self._save()
            self.refresh()

    def save_apc_default(self) -> None:
        """Save the currently active APC code for this doll as her '_default' fallback across all formations."""
        if not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a doll on the left first.")
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else "_default"
        from .formapc import apc_for
        code = apc_for(fname, self.sel_doll, self.st)
        if not code:
            messagebox.showinfo("Planner", "Set an APC code for %s first." % self.sel_doll)
            return
        self.st.setdefault("apc_codes", {}).setdefault("_default", {})[self.sel_doll] = code
        self._save()
        self.refresh()

    def edit_fixed_keys(self) -> None:
        """Override up to 3 Fixed Keys for the selected doll in this formation (blank = back to Bossing/General auto picks)."""
        if not self.sel_doll:
            messagebox.showinfo("Planner", "Pick a doll on the left first.")
            return
        forms = self.st.get("formations", [])
        fname = forms[self.cur_form]["name"] if 0 <= self.cur_form < len(forms) else ""
        cur = ", ".join(self._fixed_picks_for(self.sel_doll))
        val = simpledialog.askstring(
            "Fixed Keys",
            "Up to 3 Fixed Keys for %s in %s, separated by commas (leave blank to use auto Bossing/General picks):" % (
                self.sel_doll, fname or "all formations"),
            initialvalue=cur, parent=self.app.root)
        if val is None:
            return
        items = [x.strip() for x in val.split(",") if x.strip()][:3]
        if fname:
            ffks = self.st.setdefault("fixed_keys_form", {})
            if items:
                ffks.setdefault(fname, {})[self.sel_doll] = items
            else:
                (ffks.get(fname) or {}).pop(self.sel_doll, None)
                (self.st.get("fixed_keys") or {}).pop(self.sel_doll, None)
        else:
            fks = self.st.setdefault("fixed_keys", {})
            if items:
                fks[self.sel_doll] = items
            else:
                fks.pop(self.sel_doll, None)
        self._save()
        self.refresh()

    def toggle_extreme_done(self) -> None:
        """Planner: mark the picked piece Extreme done, or take the mark off."""
        e = self._picked()
        if e is None:
            messagebox.showinfo("Planner", "Pick a slot of her kit (or a piece in the list under it) first.")
            return
        p = e.piece
        i = P.is_marked(p, self.st, self.plan.pieces)
        if i is not None:
            if messagebox.askyesno("Planner", "Take the Extreme done mark off #%d %s?" % (p.pos, p.name)):
                del self.st["extreme_done"][i]
                self._save()
                self.refresh()
            return
        if not e.done:
            messagebox.showinfo("Planner", "#%d %s isn't done by the rules yet (%s), so it isn't ready for Extreme "
                                           "Calibration." % (p.pos, p.name, e.state()))
            return
        if messagebox.askyesno("Planner", "Mark #%d %s as Extreme done (no more gold chips planned, checked off in "
                                          "the queue, never calibrated by the app)?" % (p.pos, p.name)):
            self.st.setdefault("extreme_done", []).append(P.extreme_mark(p, self.plan.pieces))
            self._save()
            self.refresh()

    def quick_rescan(self) -> None:
        """Re-read the calibrated pieces after calibrating by hand (Run tab's Quick re-scan); the plan and the
        queue refresh when it ends."""
        if self.app.busy:
            messagebox.showinfo("Planner", "A run is going. Let it finish (or stop it) first.")
            return
        if self.app.ocr is None:
            messagebox.showinfo("Planner", "The text reader is still loading. Try again in a moment.")
            return
        self.app.start("rescan")

    def start_calibration(self, items) -> None:
        """Start the find-and-calibrate run for (Eval, label) pairs, in that order (Run tab's mode).
        Warns clearly before calibrating any piece that has unwanted off-stats (e.g. HP% on a carry)
        or low base stat levels."""
        pl = self.plan
        if pl is None or pl.scan is None:
            messagebox.showinfo("Planner", "There's no Storeroom scan to find the pieces with. Run step 4 (Scan) first.")
            return
        if self.app.busy:
            messagebox.showinfo("Planner", "A run is going. Let it finish (or stop it) first.")
            return
        if self.app.ocr is None:
            messagebox.showinfo("Planner", "The text reader is still loading. Try again in a moment.")
            return
        targets, done, imperfect, seen = [], [], [], set()
        for e, label in items:
            p = e.piece
            if p.pos in seen:
                continue
            seen.add(p.pos)
            if e.done:
                done.append("#%d %s (%s)" % (p.pos, p.name, e.state()))
            else:
                reasons = []
                if e.useless:
                    miss = (" (missing %s)" % "/".join(S.short(s) for s in e.missing)) if e.missing else ""
                    reasons.append("off-stat %s%s" % ("/".join(S.short(s) for s in e.useless), miss))
                if e.mode == "carry" and e.base_max > 0 and (e.base_lv / float(e.base_max)) < 0.65:
                    reasons.append("low base rolls (%d/%d - costs extra gold chips later)" % (e.base_lv, e.base_max))
                if reasons:
                    set_txt = " [%s]" % (p.set_name or "Muzzle")
                    imperfect.append("• #%d %s%s (%s): %s\n   Stats: %s" % (
                        p.pos, p.name, set_txt, label, "; ".join(reasons), _stats_short(p)))
            targets.append({"pos": p.pos, "name": p.name, "label": label, "mode": e.mode,
                            "useless": e.useless_stat})
        if done and len(done) == len(targets):
            if not messagebox.askyesno("Planner", "Already done:\n\n%s\n\nFind %s in the game anyway, to update "
                                                  "the record (calibrated by hand or Extreme calibrated since)? "
                                                  "Nothing is calibrated." % (
                                                      "\n".join(done), "it" if len(done) == 1 else "them")):
                return
        elif imperfect:
            if not messagebox.askyesno(
                    "Imperfect Base Stats Warning",
                    "Heads up: %d piece%s queued for calibration %s NOT have perfect base stats:\n\n%s\n\n"
                    "You may want to wait for a better drop instead of spending gold/chips on %s.\n\n"
                    "Calibrate %s anyway?" % (
                        len(imperfect), "" if len(imperfect) == 1 else "s",
                        "does" if len(imperfect) == 1 else "do",
                        "\n".join(imperfect[:10]) + ("\n... and %d more" % (len(imperfect) - 10)
                                                     if len(imperfect) > 10 else ""),
                        "it" if len(imperfect) == 1 else "them",
                        "it" if len(imperfect) == 1 else "them"),
                    icon="warning"):
                return
        self.app.start("pieces", {"scan_id": int(pl.scan["id"]), "targets": targets})

    # ---- changes (saved to planner.json) --------------------------------------------------------
    def _save(self) -> None:
        try:
            P.save_state(self.path, self.st)
        except OSError as e:
            messagebox.showerror("Planner", "Couldn't save %s: %s" % (self.path, e))

    def pin_piece(self) -> None:
        sel = self.tv_cand.selection()
        if not sel or self.sel_doll is None or self.sel_slot is None:
            messagebox.showinfo("Planner", "Pick a piece in the list first.")
            return
        p = self.cand_rows[sel[0]].piece
        same = sorted((q for q in self.plan.pieces if q.ident() == p.ident()), key=lambda q: q.pos)
        occ = next(i for i, q in enumerate(same, 1) if q.pos == p.pos)
        self.st.setdefault("pins", {}).setdefault(self.sel_doll, {})[self.sel_slot] = "%s#%d" % (p.ident(), occ)
        self._save()
        self.refresh()

    def unpin(self) -> None:
        if self.sel_doll is None or self.sel_slot is None:
            return
        pins = self.st.get("pins", {}).get(self.sel_doll, {})
        if pins.pop(self.sel_slot, None) is not None:
            if not pins:
                self.st["pins"].pop(self.sel_doll, None)
            self._save()
            self.refresh()

    def _picked(self):
        """The piece picked in the list of best pieces, else her kit's piece for the selected slot."""
        sel = self.tv_cand.selection()
        if sel and sel[0] in self.cand_rows:
            return self.cand_rows[sel[0]]
        if self.plan is not None and self.sel_doll in self.plan.kits and self.sel_slot:
            return self.plan.kits[self.sel_doll].chosen.get(self.sel_slot)
        return None

    def add_to_queue(self) -> None:
        """Put the picked piece in the Upgrade queue (at the top, after the ones you added before), for the doll
        shown; her tag decides the plan (a doll tagged As is gets the carry rules for it)."""
        e = self._picked()
        if e is None or self.sel_doll is None:
            messagebox.showinfo("Planner", "Pick a doll on the left, then a slot of her kit or a piece in the list "
                                           "under it.")
            return
        ref = P.piece_ref(e.piece, self.plan.pieces)
        extra = self.st.setdefault("extra", [])
        if any(x.get("ident") == ref for x in extra):
            messagebox.showinfo("Planner", "#%d %s is already in the queue." % (e.piece.pos, e.piece.name))
            return
        extra.append({"ident": ref, "doll": self.sel_doll, "slot": self.sel_slot or e.piece.slot})
        self._save()
        self.refresh()

    def remove_from_queue(self) -> None:
        sel = [i for i in self.tv_q.selection() if i in self.queue_rows]
        mine = sorted({self.queue_rows[i].extra for i in sel if self.queue_rows[i].extra is not None}, reverse=True)
        if not mine:
            messagebox.showinfo("Upgrade queue", "Only pieces you added (\"you added it\" in What the app does) can be "
                                                 "removed. The others come from the dolls' tags and kits: change a "
                                                 "doll's tag or the upgrade list in the Planner.")
            return
        extra = self.st.get("extra", [])
        for k in mine:
            if 0 <= k < len(extra):
                del extra[k]
        self._save()
        self.refresh()

    def set_role(self) -> None:
        """Her tag: Carry puts her at the end of the upgrade list; Support or As is takes her off it."""
        doll = self.sel_doll
        txt = self.cb_role.get()
        role = next((r for r, t in P.ROLE_TEXT.items() if t == txt), None)
        if not doll or role is None:
            return
        inv = self.st.setdefault("investment", [])
        roles = self.st.setdefault("roles", {})
        if role == P.ROLE_CARRY:
            if doll not in inv:
                inv.append(doll)
            roles.pop(doll, None)
        else:
            if doll in inv:
                inv.remove(doll)
            roles[doll] = role
        self._save()
        self.refresh()

    def use_set(self) -> None:
        if self.sel_doll and self.cb_set.get():
            self.st.setdefault("sets", {})[self.sel_doll] = self.cb_set.get()
            self._save()
            self.refresh()

    def auto_set(self) -> None:
        if self.sel_doll and self.st.get("sets", {}).pop(self.sel_doll, None) is not None:
            self._save()
            self.refresh()

    def set_slot(self) -> None:
        if self.sel_form is None:
            messagebox.showinfo("Planner", "Pick a formation slot on the left first.")
            return
        i, j = self.sel_form
        doll = self.cb_doll.get() or None
        w = self.cb_weapon.get()
        weapon = None if not w or w.startswith("(") else w
        slots = self.st["formations"][i]["slots"]
        while len(slots) < 6:
            slots.append([None, None])
        slots[j] = [doll, weapon if doll else None]
        self._save()
        self.refresh()

    def empty_slot(self) -> None:
        if self.sel_form is None:
            return
        self.cb_doll.set("")
        self.cb_weapon.set("")
        self.set_slot()

    def auto_weapons(self) -> None:
        """Clear manual weapon overrides on the current formation so the planner auto-assigns the optimal
        owned weapon combo strictly by in-formation priority."""
        i = self._sel_formation()
        if i is None:
            return
        f = self.st["formations"][i]
        for s in f.get("slots", []):
            if s and len(s) >= 2:
                s[1] = None
        self.cb_weapon.set("(planner picks)")
        self._save()
        self.refresh()

    def reset_formations(self) -> None:
        if messagebox.askyesno("Planner", "Put every formation back to the app's defaults? Your pinned pieces "
                                          "and set choices stay."):
            self.st["formations"] = P.default_state()["formations"]
            self.st["groups"] = P.default_state()["groups"]
            self.sel_form = None
            self._save()
            self.refresh()

    # ---- formations: new, duplicate, rename, rank, delete ---------------------------------------
    def _ask_name(self, title: str, initial: str = "", skip: Optional[str] = None) -> Optional[str]:
        name = simpledialog.askstring("Planner", title, initialvalue=initial, parent=self.app.root)
        if name is None:
            return None
        name = name.strip()
        if not name:
            return None
        if any(f["name"] == name for f in self.st["formations"] if f["name"] != skip):
            messagebox.showerror("Planner", "There's already a formation called %r." % name)
            return None
        return name

    def new_formation(self) -> None:
        name = self._ask_name("Name of the new formation:")
        if name is None:
            return
        ranks = [f.get("rank", 4) for f in self.st["formations"]]
        self.st["formations"].append({"name": name, "rank": max(ranks) if ranks else 1,
                                      "slots": [[None, None] for _ in range(6)]})
        self.sel_form = (len(self.st["formations"]) - 1, 0)
        self.cur_form = len(self.st["formations"]) - 1
        self._save()
        self.refresh()

    def duplicate_formation(self) -> None:
        """Clone the current formation (slots, rank, and APC codes) for Bossing vs. General Content twins."""
        i = self._sel_formation()
        if i is None:
            messagebox.showinfo("Planner", "Pick a formation on the left first.")
            return
        src = self.st["formations"][i]
        name = self._ask_name("Name of the duplicated formation:", src["name"] + " (General)")
        if name is None:
            return
        dup = {"name": name, "rank": src.get("rank", 4),
               "content": "general" if "general" in name.lower() else src.get("content", "bossing"),
               "slots": [list(s) if s else [None, None] for s in src.get("slots", [])[:6]]}
        self.st["formations"].append(dup)
        src_codes = (self.st.get("apc_codes") or {}).get(src["name"])
        if isinstance(src_codes, dict) and src_codes:
            self.st.setdefault("apc_codes", {})[name] = dict(src_codes)
        self.cur_form = len(self.st["formations"]) - 1
        self.sel_form = (self.cur_form, 0)
        self._save()
        self.refresh()

    def rename_formation(self) -> None:
        i = self._sel_formation()
        if i is None:
            messagebox.showinfo("Planner", "Pick a formation on the left first.")
            return
        old = self.st["formations"][i]["name"]
        name = self._ask_name("New name for %s:" % old, old, skip=old)
        if name is None or name == old:
            return
        self.st["formations"][i]["name"] = name
        for g, members in self.st.get("groups", {}).items():
            self.st["groups"][g] = [name if m == old else m for m in members]
        for key in ("apc_codes", "apc_move", "fixed_keys_form"):
            d = self.st.get(key) or {}
            if old in d and name not in d:
                d[name] = d.pop(old)
        self._save()
        self.refresh()

    def rank_formation(self) -> None:
        i = self._sel_formation()
        if i is None:
            messagebox.showinfo("Planner", "Pick a formation on the left first.")
            return
        f = self.st["formations"][i]
        r = simpledialog.askinteger("Planner", "Rank of %s (1 = most important; formations can share a rank). "
                                               "Dolls in better-ranked formations pick pieces and weapons first."
                                    % f["name"], initialvalue=f.get("rank", 4), minvalue=1, maxvalue=20,
                                    parent=self.app.root)
        if r is None:
            return
        f["rank"] = int(r)
        self._save()
        self.refresh()

    def delete_formation(self) -> None:
        i = self._sel_formation()
        if i is None:
            messagebox.showinfo("Planner", "Pick a formation on the left first.")
            return
        name = self.st["formations"][i]["name"]
        if not messagebox.askyesno("Planner", "Delete the formation %s? (Reset formations brings the defaults "
                                              "back.)" % name):
            return
        del self.st["formations"][i]
        self.cur_form = 0
        for g, members in self.st.get("groups", {}).items():
            self.st["groups"][g] = [m for m in members if m != name]
        self.sel_form = None
        self._save()
        self.refresh()

    # ---- formations fielded together ------------------------------------------------------------
    def edit_groups(self) -> None:
        groups: Dict[str, list] = self.st.setdefault("groups", {})
        names = [f["name"] for f in self.st["formations"]]
        win = tk.Toplevel(self.app.root)
        win.title("Formations fielded together")
        win.transient(self.app.root)
        ttk.Label(win, padding=(10, 8, 10, 0), wraplength=460, justify="left",
                  text="Content that fields several formations at once (Frontier Conquest, Gunsmoke...). A doll "
                       "can't be in two of them at the same time, so the planner warns when she is. Pick a group, "
                       "then check its formations.").pack(anchor="w")
        body = ttk.Frame(win, padding=10)
        body.pack(fill="both", expand=True)
        lb = tk.Listbox(body, height=10, width=24, exportselection=False)
        lb.grid(row=0, column=0, sticky="nsw")
        checks = ttk.Frame(body)
        checks.grid(row=0, column=1, sticky="nw", padx=(12, 0))
        tick: Dict[str, tk.BooleanVar] = {n: tk.BooleanVar(value=False) for n in names}

        def current() -> Optional[str]:
            sel = lb.curselection()
            return lb.get(sel[0]) if sel else None

        def fill(select: Optional[str] = None) -> None:
            lb.delete(0, "end")
            for g in groups:
                lb.insert("end", g)
            if select in groups:
                k = list(groups).index(select)
                lb.selection_set(k)
                lb.see(k)
            show()

        def show(_e=None) -> None:
            g = current()
            for n, v in tick.items():
                v.set(bool(g) and n in groups.get(g, []))

        def on_tick() -> None:
            g = current()
            if g is None:
                messagebox.showinfo("Planner", "Pick or add a group first.", parent=win)
                show()
                return
            groups[g] = [n for n in names if tick[n].get()]

        for n in names:
            ttk.Checkbutton(checks, text=n, variable=tick[n], command=on_tick).pack(anchor="w")
        lb.bind("<<ListboxSelect>>", show)

        def add() -> None:
            g = simpledialog.askstring("Planner", "Name of the group (for example Frontier Conquest):", parent=win)
            if g and g.strip() and g.strip() not in groups:
                groups[g.strip()] = []
                fill(g.strip())

        def rename() -> None:
            g = current()
            if g is None:
                return
            new = simpledialog.askstring("Planner", "New name for %s:" % g, initialvalue=g, parent=win)
            if new and new.strip() and new.strip() not in groups:
                items = list(groups.items())
                groups.clear()
                for k, v in items:
                    groups[new.strip() if k == g else k] = v
                fill(new.strip())

        def delete() -> None:
            g = current()
            if g is not None and messagebox.askyesno("Planner", "Delete the group %s?" % g, parent=win):
                groups.pop(g, None)
                fill()

        def close() -> None:
            self._save()
            win.destroy()
            self.refresh()

        row = ttk.Frame(win, padding=(10, 0, 10, 10))
        row.pack(fill="x")
        ttk.Button(row, text="Add group", command=add).pack(side="left")
        ttk.Button(row, text="Rename", command=rename).pack(side="left", padx=4)
        ttk.Button(row, text="Delete", command=delete).pack(side="left")
        ttk.Button(row, text="Close", command=close).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", close)
        fill(next(iter(groups), None))
        win.grab_set()
        self.dialog = win

    # ---- the upgrade list -----------------------------------------------------------------------
    def edit_investment(self) -> None:
        inv: list = self.st.setdefault("investment", [])
        win = tk.Toplevel(self.app.root)
        win.title("Upgrade list")
        win.transient(self.app.root)
        ttk.Label(win, padding=(10, 8, 10, 0), wraplength=420, justify="left",
                  text="Only these dolls get pieces calibrated, in this order: each doll's whole kit before the "
                       "next, and a doll higher up gets first pick of the pieces. Everyone else gets the best "
                       "pieces left, as they are.").pack(anchor="w")
        body = ttk.Frame(win, padding=10)
        body.pack(fill="both", expand=True)
        lb = tk.Listbox(body, height=10, width=26, exportselection=False)
        lb.grid(row=0, column=0, rowspan=4, sticky="nsw")

        def fill(select: Optional[int] = None) -> None:
            lb.delete(0, "end")
            for k, n in enumerate(inv, 1):
                lb.insert("end", "%d. %s" % (k, n))
            if select is not None and 0 <= select < len(inv):
                lb.selection_set(select)
                lb.see(select)

        def current() -> Optional[int]:
            sel = lb.curselection()
            return sel[0] if sel else None

        def move(d: int) -> None:
            k = current()
            if k is None or not 0 <= k + d < len(inv):
                return
            inv[k], inv[k + d] = inv[k + d], inv[k]
            fill(k + d)

        def remove() -> None:
            k = current()
            if k is not None:
                del inv[k]
                fill(min(k, len(inv) - 1))

        ttk.Button(body, text="Up", command=lambda: move(-1)).grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(body, text="Down", command=lambda: move(1)).grid(row=1, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(body, text="Remove", command=remove).grid(row=2, column=1, sticky="ew", padx=(8, 0))
        addrow = ttk.Frame(win, padding=(10, 0, 10, 0))
        addrow.pack(fill="x")
        cb = ttk.Combobox(addrow, width=22, state="readonly",
                          values=sorted(set(P.OWNED_DOLLS) | set(P.PLANNED_DOLLS)))
        cb.pack(side="left")

        def add() -> None:
            n = cb.get()
            if n and n not in inv:
                inv.append(n)
                fill(len(inv) - 1)

        ttk.Button(addrow, text="Add to the end", command=add).pack(side="left", padx=4)

        def close() -> None:
            self._save()
            win.destroy()
            self.refresh()

        row = ttk.Frame(win, padding=10)
        row.pack(fill="x")
        ttk.Button(row, text="Close", command=close).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", close)
        fill(0 if inv else None)
        win.grab_set()
        self.dialog = win


def _worn_note(x) -> str:
    """' (worn by OTs-14 in game)' when the scan saw the piece on a doll whose kit doesn't plan it."""
    eq = x.ev.piece.equipped_by
    return " (worn by %s in game)" % eq if eq and eq not in x.users else ""


def _gold(n: float) -> str:
    return "%.1fM" % (n / 1e6) if n >= 1e6 else "%dk" % round(n / 1e3)