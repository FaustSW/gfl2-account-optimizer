"""Growth Data tab: import the GrowthDataScanner's inventory.json and show each team doll's best 6 pieces.

Read only: nothing here touches the game. The plan follows the planner's teams and order (Planner tab), and
the Planner cards show each doll's line ("Growth Data: Blossom (S 19/18, V 6/6, B 5/5)").
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
import webbrowser
from typing import Dict, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import growth as G

SCANNER_URL = "https://github.com/aayu3/GrowthDataScanner/releases"
HOW_TO = ("How to get inventory.json: download GrowthDataScanner (GitHub releases, the dist_slim zip), extract it, "
          "open Growth Data in the game (1080p, 1440p or 4K window, HDR off), start the scanner and switch to "
          "the game. It takes about 15 minutes and uses the mouse; F8 stops it. Then press Import here. "
          "The app doesn't move the mouse for this.")


class GrowthTab:
    def __init__(self, nb: ttk.Notebook, app) -> None:
        self.app = app
        self.plan: Optional[G.GrowthPlan] = None
        self.pieces = []
        self.imp: Optional[dict] = None
        self._busy = False
        self._again = False
        self.rows: Dict[str, str] = {}
        f = ttk.Frame(nb, padding=10)
        nb.add(f, text="Growth Data")
        self._build(f)
        self.load()

    # ---- layout ---------------------------------------------------------------------------------
    def _build(self, f: ttk.Frame) -> None:
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Button(top, text="Import inventory.json...", command=self.import_file).pack(side="left")
        ttk.Button(top, text="Plan again", command=self.replan).pack(side="left", padx=6)
        ttk.Button(top, text="Get the scanner", command=lambda: webbrowser.open(SCANNER_URL)).pack(side="left")
        self.v_info = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.v_info, wraplength=900, justify="left").pack(anchor="w", pady=(6, 0))
        ttk.Label(f, text=HOW_TO, wraplength=900, justify="left", style="Muted.TLabel").pack(anchor="w", pady=(2, 6))
        pw = ttk.PanedWindow(f, orient="vertical")
        pw.pack(fill="both", expand=True)
        up = ttk.Frame(pw)
        down = ttk.Frame(pw)
        pw.add(up, weight=3)
        pw.add(down, weight=2)
        cols = ("doll", "teams", "tier", "points", "best", "note")
        self.tv = ttk.Treeview(up, columns=cols, show="headings", height=12)
        heads = {"doll": "Doll", "teams": "Teams", "tier": "Imagoform", "points": "Points (have/target)",
                 "best": "Top effects", "note": "Note"}
        for c, w in zip(cols, (130, 150, 80, 230, 330, 200)):
            self.tv.heading(c, text=heads[c])
            self.tv.column(c, width=w, anchor="w")
        self.tv.pack(fill="both", expand=True)
        self.tv.bind("<<TreeviewSelect>>", self._on_doll)
        self.v_doll = tk.StringVar(value="Pick a doll to see her 6 pieces.")
        ttk.Label(down, textvariable=self.v_doll, wraplength=900, justify="left").pack(anchor="w", pady=(6, 2))
        cols = ("slot", "piece", "now")
        self.tv_p = ttk.Treeview(down, columns=cols, show="headings", height=7)
        for c, t, w in zip(cols, ("Slot", "Piece (main + substats)", "Worn now by (Refitting Room)"), (80, 560, 220)):
            self.tv_p.heading(c, text=t)
            self.tv_p.column(c, width=w, anchor="w")
        self.tv_p.pack(fill="x")
        self.v_eff = tk.StringVar(value="")
        ttk.Label(down, textvariable=self.v_eff, wraplength=900, justify="left").pack(anchor="w", pady=(6, 0))

    # ---- data -----------------------------------------------------------------------------------
    def load(self) -> None:
        db = self.app.db
        if db is None:
            self.v_info.set("No database.")
            return
        self.imp = db.latest_growth_import()
        if self.imp is None:
            self.pieces = []
            self.v_info.set("No Growth Data imported yet.")
            self._fill()
            return
        self.pieces = [G.piece_from_row(r) for r in db.growth_pieces(self.imp["id"])]
        self.replan()

    def import_file(self) -> None:
        last = getattr(self.app.s, "path", "") or ""
        path = filedialog.askopenfilename(
            title="GrowthDataScanner's inventory.json", initialdir=os.path.dirname(last) if last else None,
            filetypes=[("JSON", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            pieces, problems = G.load_inventory_file(path)
        except Exception as e:
            messagebox.showerror("Growth Data", "Couldn't read %s:\n%s" % (path, e))
            return
        if not pieces:
            messagebox.showerror("Growth Data", "No pieces in %s.%s" % (path, ("\n" + problems[0]) if problems else ""))
            return
        ft = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
        self.app.db.add_growth_import(path, ft, [G.piece_record(p) for p in pieces], problems)
        self.load()

    def _state(self) -> dict:
        pl = getattr(self.app, "planner", None)
        if pl is not None:
            return pl.st
        from . import planner as P
        return P.default_state()

    def _sig(self) -> str:
        """What the Growth Data plan depends on in the planner: teams, their order, tags and core levels."""
        st = self._state()
        return json.dumps([st.get(k) for k in ("formations", "investment", "roles", "core_levels")],
                          sort_keys=True, default=str)

    def state_changed(self) -> None:
        """Called after every Planner refresh: plans again only when the teams, order, tags or core levels changed."""
        if self.pieces and self._sig() != getattr(self, "_last_sig", None):
            self.replan()

    def replan(self) -> None:
        """Plans in the background (a few seconds for every team doll)."""
        if not self.pieces:
            self._fill()
            return
        if self._busy:
            self._again = True
            return
        self._busy = True
        self.v_info.set(self._info_text() + "  Planning...")
        self._last_sig = self._sig()
        pieces, st = list(self.pieces), json.loads(json.dumps(self._state(), default=str))

        def work():
            try:
                gp = G.plan_for_state(pieces, st)
                err = None
            except Exception as e:
                traceback.print_exc()
                gp, err = None, e
            self.app.q.put(("call", lambda: self._done(gp, err)))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, gp, err) -> None:
        self._busy = False
        if err is not None:
            self.v_info.set(self._info_text() + "  Planning failed: %s" % err)
        else:
            self.plan = gp
            self.app.growth_plan = gp
            self._fill()
            pl = getattr(self.app, "planner", None)
            if pl is not None and pl.plan is not None:
                try:
                    pl._fill_formations()
                    if pl.sel_doll in pl.plan.kits and hasattr(pl, "_fill_gd_subtab"):
                        pl._fill_gd_subtab(pl.sel_doll)
                except Exception:
                    traceback.print_exc()
        if self._again:
            self._again = False
            self.replan()

    def _info_text(self) -> str:
        if self.imp is None:
            return "No Growth Data imported yet."
        n = len(self.pieces)
        gold = sum(1 for p in self.pieces if p.rarity == "T4")
        bits = ["Import #%d (%s, file from %s): %d pieces, %d gold." % (
            self.imp["id"], self.imp["imported"], self.imp["file_time"] or "?", n, gold)]
        if self.imp["problems"]:
            bits.append("%d piece%s couldn't be read fully and are left out (first: %s)." % (
                len(self.imp["problems"]), "" if len(self.imp["problems"]) == 1 else "s", self.imp["problems"][0]))
        if self.plan is not None:
            nb = sum(1 for b in self.plan.builds.values() if b.tier == 6)
            bits.append("Blossom for %d of %d team dolls." % (nb, len(self.plan.builds)))
            if self.plan.skipped:
                bits.append("Not planned: %s." % ", ".join("%s (%s)" % kv for kv in self.plan.skipped.items()))
        bits.append("Aims at Blossom (Lv60), Bud (Lv45) or Shoot (Lv30) per doll's Core Level; levels over an "
                    "effect's cap still count as points (as the game's Imago Factor shows) but add no effect.")
        return " ".join(bits)

    def _teams(self) -> Dict[str, str]:
        out: Dict[str, list] = {}
        for f in self._state().get("formations", []):
            for s in f.get("slots", []):
                if s and s[0]:
                    out.setdefault(s[0], []).append(f["name"])
        return {k: ", ".join(v) for k, v in out.items()}

    def _fill(self) -> None:
        self.v_info.set(self._info_text())
        tv = self.tv
        sel = self._sel()
        tv.delete(*tv.get_children())
        self.rows = {}
        if self.plan is None:
            return
        teams = self._teams()
        for n in self.plan.order:
            b = self.plan.builds.get(n)
            if b is None:
                continue
            top = sorted(((v * self._w(n, e), e, lv, cap, v) for e, (lv, cap, v) in b.effects.items()), reverse=True)
            best = ", ".join("%s %d (%.1f%%)" % (e, lv, v) for _, e, lv, cap, v in top[:3] if lv)
            iid = tv.insert("", "end", values=(n, teams.get(n, ""), b.tier_name, b.points_text(), best,
                                               "; ".join(b.notes)))
            self.rows[iid] = n
        for iid, n in self.rows.items():
            if n == sel:
                tv.selection_set(iid)
                tv.see(iid)

    def _w(self, doll: str, eff: str) -> float:
        d = G.opt_doll(doll)
        b = self.plan.builds.get(doll) if self.plan is not None else None
        if d is None or b is None:
            return 1.0
        return G.doll_weights(d, b.support, doll).get(eff, 0.0) or 0.01

    def _sel(self) -> Optional[str]:
        s = self.tv.selection()
        return self.rows.get(s[0]) if s else None

    def _on_doll(self, _e=None) -> None:
        n = self._sel()
        tv = self.tv_p
        tv.delete(*tv.get_children())
        if n is None or self.plan is None or n not in self.plan.builds:
            return
        b = self.plan.builds[n]
        lay = ", ".join("%d %s" % (k, G.PIECE_NAMES[c]) for c, k in b.layout.items())
        self.v_doll.set("%s: %s, %s. Layout %s. %s" % (n, b.tier_name, b.points_text(), lay,
                                                       " ".join(b.notes)))
        for p in b.pieces:
            others = [d for d in self.plan.users.get(p.idx, []) if d != n]
            now = p.equipped or ""
            if others:
                now += ("; " if now else "") + "also planned for " + ", ".join(others)
            tv.insert("", "end", values=(G.PIECE_NAMES.get(p.type, p.type), p.describe(), now))
        effs = ["%s Lv%d/%d = %.1f%%" % (e, lv, cap, v) for e, (lv, cap, v) in b.effects.items() if lv]
        txt = "Effects: " + "; ".join(effs)
        if b.over_cap:
            txt += "\nWasted levels: " + "; ".join(b.over_cap)
        self.v_eff.set(txt)