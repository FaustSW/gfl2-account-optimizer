"""The app's look: a dark ttk theme with bigger text and roomier rows, state colors, and doll avatars.

Only tkinter is used (no extra packages). A doll is shown with an 80 px portrait if you put a PNG named
after her in gfl2attach/assets/dolls (e.g. ots_14.png; game art is not shipped with the app), otherwise
with a generated monogram tinted by her element. The small size is the same image halved.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Dict, Optional

# tkinter is imported where it is used, so the colors and names can be tested without a display

BG = "#16191f"          # window
PANEL = "#1e222a"       # frames, tabs
CARD = "#262b35"        # cards, tables
CARD_HI = "#313847"     # hover, buttons
CARD_SEL = "#3d3427"    # the selected card (warm, like the game's orange)
LINE = "#3a4150"        # borders
TEXT = "#e7e9ee"
MUTED = "#9aa3b2"
ACCENT = "#f08a24"      # GFL2 orange
ACCENT_DK = "#b8661a"
GREEN = "#5cc98a"
AMBER = "#e9b44c"
RED = "#ef6b6b"
BLUE = "#6aa8ff"
PURPLE = "#b98cff"     # Extreme calibrated (a rarity color above gold)

FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
BASE = 11

DOLL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "dolls")

# Element accent colors for the generated monogram avatars (used when a doll has no PNG in assets/dolls/)
ELEMENT_COL = {
    "Hydro": "#4da6ff",
    "Corrosion": "#a974ff",
    "Burn": "#ff6b4a",
    "Freeze": "#6ce5ff",
    "Electric": "#f5d04c",
    "Physical": "#f08a24",
}
_DOLL_ELEMENTS: Optional[Dict[str, str]] = None


def _doll_element_color(name: str) -> str:
    global _DOLL_ELEMENTS
    if _DOLL_ELEMENTS is None:
        _DOLL_ELEMENTS = {"Agent": "Hydro", "Asteria": "Physical", "OTs-14": "Physical"}
        try:
            import json
            for rel in (("data", "growth", "dolls.json"), ("data", "dolls.json")):
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)), *rel)
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as fh:
                        raw = json.load(fh)
                    src = raw.get("dolls", raw) if isinstance(raw, dict) else {}
                    for dn, info in src.items():
                        if isinstance(info, dict) and info.get("element"):
                            _DOLL_ELEMENTS.setdefault(dn, str(info["element"]))
        except Exception:
            pass
    el = _DOLL_ELEMENTS.get(name, "")
    return ELEMENT_COL.get(el, ACCENT)


def _initials(name: str) -> str:
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name or "") if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_").lower()


def state_color(state: str) -> str:
    """Color for a piece's state text (planner.Eval.state())."""
    s = (state or "").lower()
    if s.startswith("extreme calibrated"):
        return PURPLE
    if s.startswith("done"):
        return GREEN
    if "under 100" in s:
        return RED
    if s.startswith("calibrated"):
        return AMBER
    if s.startswith("empty") or s.startswith("(") or not s:
        return MUTED
    return TEXT


def state_tag(state: str) -> str:
    c = state_color(state)
    return {GREEN: "done", RED: "under", AMBER: "partway", MUTED: "empty", PURPLE: "purple"}.get(c, "plain")


def tag_rows(tv) -> None:
    """Row colors by state (use state_tag(...) as the row's tag)."""
    tv.tag_configure("done", foreground=GREEN)
    tv.tag_configure("under", foreground=RED)
    tv.tag_configure("partway", foreground=AMBER)
    tv.tag_configure("empty", foreground=MUTED)
    tv.tag_configure("plain", foreground=TEXT)
    tv.tag_configure("extreme", foreground=ACCENT)
    tv.tag_configure("purple", foreground=PURPLE)


class Portraits:
    """Doll portraits, loaded once per size. Generates a styled element-tinted monogram avatar when a doll
    doesn't have a PNG in assets/dolls."""

    def __init__(self, root, folder: str = DOLL_DIR):
        self.root = root
        self.folder = folder
        self.cache: Dict[tuple, object] = {}

    def _fallback_avatar(self, name: str, size: int):
        import tkinter as tk
        col = _doll_element_color(name)
        initials = _initials(name)
        try:
            from PIL import Image, ImageDraw, ImageFont, ImageTk
            im = Image.new("RGBA", (size, size), CARD)
            draw = ImageDraw.Draw(im)
            bw = max(2, size // 24)
            draw.rectangle([0, 0, size - 1, size - 1], fill=CARD, outline=col, width=bw)
            draw.rectangle([0, 0, size - 1, max(3, size // 12)], fill=col)
            fsize = max(10, int(size * 0.36))
            font = None
            for fname in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
                try:
                    font = ImageFont.truetype(fname, fsize)
                    break
                except Exception:
                    continue
            if font is None:
                font = ImageFont.load_default()
            bbox = draw.textbbox((0, 0), initials, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1] + bw), initials, fill=TEXT, font=font)
            return ImageTk.PhotoImage(im, master=self.root)
        except Exception:
            img = tk.PhotoImage(master=self.root, width=size, height=size)
            img.put(CARD, to=(0, 0, size, size))
            bw = max(2, size // 16)
            img.put(col, to=(0, 0, size, bw))
            img.put(col, to=(0, size - bw, size, size))
            img.put(col, to=(0, 0, bw, size))
            img.put(col, to=(size - bw, 0, size, size))
            return img

    def get(self, name: Optional[str], size: int = 80):
        import tkinter as tk
        if not name:
            return None
        key = (slug(name), size)
        if key in self.cache:
            return self.cache[key]
        img = None
        path = os.path.join(self.folder, key[0] + ".png")
        if os.path.exists(path):
            try:
                img = tk.PhotoImage(master=self.root, file=path)
                f = max(1, int(round(img.width() / float(size))))
                if f > 1:
                    img = img.subsample(f, f)
            except tk.TclError:
                img = None
        if img is None:
            img = self._fallback_avatar(name, size)
        self.cache[key] = img
        return img

    def blank(self, size: int = 80):
        import tkinter as tk
        key = ("", size)
        if self.cache.get(key) is None:
            img = tk.PhotoImage(master=self.root, width=size, height=size)
            img.put(CARD_HI, to=(0, 0, size, size))
            self.cache[key] = img
        return self.cache[key]


def apply(root):
    """Dark theme for every ttk widget and the plain tk ones the app uses."""
    import tkinter as tk
    from tkinter import font as tkfont
    from tkinter import ttk
    style = ttk.Style(root)
    try:
        style.theme_use("clam")                  # the only built-in theme whose colors can all be set
    except tk.TclError:
        pass
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont"):
        try:
            tkfont.nametofont(name).configure(family=FONT, size=BASE)
        except tk.TclError:
            pass
    root.configure(background=BG)
    root.option_add("*Text.background", CARD)
    root.option_add("*Text.foreground", TEXT)
    root.option_add("*Text.insertBackground", TEXT)
    root.option_add("*Text.selectBackground", ACCENT_DK)
    root.option_add("*Text.relief", "flat")
    root.option_add("*Text.borderWidth", 0)
    root.option_add("*Text.highlightThickness", 1)
    root.option_add("*Text.highlightBackground", LINE)
    root.option_add("*Text.padX", 8)
    root.option_add("*Text.padY", 6)
    root.option_add("*Listbox.background", CARD)
    root.option_add("*Listbox.foreground", TEXT)
    root.option_add("*Listbox.selectBackground", ACCENT_DK)
    root.option_add("*Listbox.relief", "flat")
    root.option_add("*Toplevel.background", BG)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_DK)
    root.option_add("*TCombobox*Listbox.font", (FONT, BASE))

    style.configure(".", background=PANEL, foreground=TEXT, fieldbackground=CARD, bordercolor=LINE,
                    darkcolor=PANEL, lightcolor=PANEL, troughcolor=BG, focuscolor=ACCENT, font=(FONT, BASE),
                    selectbackground=ACCENT_DK, selectforeground=TEXT, insertcolor=TEXT)
    style.configure("TFrame", background=PANEL)
    style.configure("Bg.TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD, relief="flat")
    style.configure("CardSel.TFrame", background=CARD_SEL)
    style.configure("Kpi.TFrame", background=CARD, relief="solid", borderwidth=1, bordercolor=LINE)
    style.configure("KpiTitle.TLabel", background=CARD, foreground=MUTED, font=(FONT, BASE - 2, "bold"))
    style.configure("KpiVal.TLabel", background=CARD, foreground=TEXT, font=(FONT, BASE + 2, "bold"))
    style.configure("KpiAccent.TLabel", background=CARD, foreground=ACCENT, font=(FONT, BASE + 2, "bold"))
    style.configure("KpiGreen.TLabel", background=CARD, foreground=GREEN, font=(FONT, BASE + 2, "bold"))
    style.configure("KpiBlue.TLabel", background=CARD, foreground=BLUE, font=(FONT, BASE + 2, "bold"))
    style.configure("KpiAmber.TLabel", background=CARD, foreground=AMBER, font=(FONT, BASE + 2, "bold"))
    style.configure("KpiSub.TLabel", background=CARD, foreground=MUTED, font=(FONT, BASE - 2))
    style.configure("TLabel", background=PANEL, foreground=TEXT)
    style.configure("Bg.TLabel", background=BG, foreground=MUTED)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Title.TLabel", font=(FONT, BASE + 5, "bold"))
    style.configure("H.TLabel", font=(FONT, BASE + 2, "bold"))
    style.configure("Warn.TLabel", foreground=AMBER)
    for nm, bg in (("Card", CARD), ("CardSel", CARD_SEL)):
        style.configure(nm + ".TLabel", background=bg, foreground=TEXT)
        style.configure(nm + "Name.TLabel", background=bg, foreground=TEXT, font=(FONT, BASE + 2, "bold"))
        style.configure(nm + "Muted.TLabel", background=bg, foreground=MUTED, font=(FONT, BASE - 1))
        style.configure(nm + "Badge.TLabel", background=bg, foreground=ACCENT, font=(FONT, BASE - 2, "bold"))
        for tag, col in (("Done", GREEN), ("Part", AMBER), ("Under", RED), ("Empty", MUTED), ("Purple", PURPLE)):
            style.configure("%s%s.TLabel" % (nm, tag), background=bg, foreground=col, font=(FONT, BASE - 1))
    style.configure("TLabelframe", background=PANEL, bordercolor=LINE, relief="solid", borderwidth=1)
    style.configure("TLabelframe.Label", background=PANEL, foreground=ACCENT, font=(FONT, BASE, "bold"))

    style.configure("TButton", background=CARD_HI, foreground=TEXT, bordercolor=LINE, padding=(12, 6),
                    relief="flat", focusthickness=0)
    style.map("TButton", background=[("disabled", PANEL), ("pressed", ACCENT_DK), ("active", "#3c4456")],
              foreground=[("disabled", "#5d6575")], bordercolor=[("active", ACCENT)])
    style.configure("Accent.TButton", background=ACCENT, foreground="#1a1206", font=(FONT, BASE, "bold"))
    style.map("Accent.TButton", background=[("disabled", PANEL), ("pressed", ACCENT_DK), ("active", "#ff9d3d")],
              foreground=[("disabled", "#5d6575")])
    style.configure("Big.TButton", padding=(16, 9), font=(FONT, BASE + 1, "bold"))
    style.configure("BigAccent.TButton", padding=(18, 9), font=(FONT, BASE + 1, "bold"), background=ACCENT,
                    foreground="#1a1206")
    style.map("BigAccent.TButton", background=[("disabled", PANEL), ("pressed", ACCENT_DK), ("active", "#ff9d3d")],
              foreground=[("disabled", "#5d6575")])
    style.configure("Team.TRadiobutton", background=PANEL, foreground=MUTED, padding=(12, 6),
                    font=(FONT, BASE, "bold"), indicatorsize=0)
    style.layout("Team.TRadiobutton", [("Radiobutton.padding", {"sticky": "nswe", "children": [
        ("Radiobutton.label", {"sticky": "nswe"})]})])
    style.map("Team.TRadiobutton", background=[("selected", ACCENT), ("active", CARD_HI)],
              foreground=[("selected", "#1a1206"), ("active", TEXT)])
    style.configure("TCheckbutton", background=PANEL, foreground=TEXT)
    style.configure("TRadiobutton", background=PANEL, foreground=TEXT)
    style.map("TCheckbutton", background=[("active", PANEL)])
    style.map("TRadiobutton", background=[("active", PANEL)])

    style.configure("TEntry", fieldbackground=CARD, foreground=TEXT, insertcolor=TEXT)
    style.configure("TSpinbox", fieldbackground=CARD, foreground=TEXT, arrowcolor=TEXT, background=CARD_HI)
    style.configure("TCombobox", fieldbackground=CARD, foreground=TEXT, arrowcolor=TEXT, background=CARD_HI)
    style.map("TCombobox", fieldbackground=[("readonly", CARD)], foreground=[("readonly", TEXT)],
              selectbackground=[("readonly", CARD)], selectforeground=[("readonly", TEXT)])

    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(6, 6, 6, 0))
    style.configure("TNotebook.Tab", background=BG, foreground=MUTED, padding=(18, 8),
                    font=(FONT, BASE + 1, "bold"), borderwidth=0)
    style.map("TNotebook.Tab", background=[("selected", PANEL), ("active", CARD)],
              foreground=[("selected", ACCENT), ("active", TEXT)])

    style.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, rowheight=30,
                    bordercolor=LINE, borderwidth=0, font=(FONT, BASE))
    style.map("Treeview", background=[("selected", ACCENT_DK)], foreground=[("selected", "#ffffff")])
    style.configure("Treeview.Heading", background=PANEL, foreground=MUTED, relief="flat",
                    font=(FONT, BASE - 1, "bold"), padding=(6, 6))
    style.map("Treeview.Heading", background=[("active", CARD_HI)])
    style.configure("Icons.Treeview", rowheight=46)
    style.configure("TPanedwindow", background=BG)
    style.configure("Sash", sashthickness=6, gripcount=0, background=BG)
    style.configure("Vertical.TScrollbar", background=CARD_HI, troughcolor=PANEL, arrowcolor=MUTED,
                    bordercolor=PANEL)
    style.configure("Horizontal.TScrollbar", background=CARD_HI, troughcolor=PANEL, arrowcolor=MUTED,
                    bordercolor=PANEL)
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=BG, bordercolor=LINE,
                    lightcolor=ACCENT, darkcolor=ACCENT_DK)
    style.configure("Ask.TLabel", background="#ffd166", foreground="#111111", padding=10,
                    font=(FONT, BASE + 1, "bold"))
    return style