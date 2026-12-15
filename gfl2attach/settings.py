"""settings.ini: stop totals, caps, budget limits, timing and paths. Missing values use the defaults
below; the file is written with every default the first time the app starts."""
from __future__ import annotations

import configparser
import os
from dataclasses import dataclass
from typing import Optional

from .engine import Budget, Rules

DEFAULTS = {
    "rules": {
        "stop_set": "460", "stop_muzzle": "580", "stop_useless_three": "450", "stop_useless_two": "300",
        "cap_set": "120", "cap_muzzle": "130", "cap_useless_muzzle": "60", "cap_useless_set": "40",
        "tie_window": "20", "batch_size": "3",
    },
    "budget": {
        "gold_floor": "0", "halfway_gold_left": "0", "crystal_floor": "0",
        "session_gold_limit": "0", "session_roll_limit": "0", "reserve_gold": "0",
    },
    "game": {"window_title": "EXILIUM", "exe_name": "gf2_exilium.exe", "move_method": "setcursorpos"},
    "timing": {"pace_min": "0.35", "pace_max": "0.80", "watch_interval": "0.40"},
    "keys": {"stop": "F12", "go": "F9", "pause": "F10"},
    "paths": {"runs": "runs", "database": "data/attachments.sqlite"},
    "log": {"screenshots": "yes", "jpeg_quality": "90"},
    "ocr": {"gpu": "auto"},
}

HEADER = """; GFL2 attachment app settings. Lines starting with ; are comments.
; rules: when a piece counts as finished (stop totals) and how far a single stat may go (caps)
;   batch_size = rolls per Batch Calibration, 1 to 3: the game's result list shows 3 rolls without
;   scrolling, and it scrolls only a sliver per wheel turn, so the app never runs longer batches
; budget: set these to your own account before calibrating; the app stops before any would be passed
;   gold_floor, crystal_floor = never let gold / Focusing Crystal Clusters drop below this (0 = off)
;   halfway_gold_left = a checkpoint: stop and review once gold would drop under it (0 = off)
;   reserve_gold = gold held back for a future kit (0 = off)
;   session_gold_limit, session_roll_limit = most gold / rolls one session may spend. These must be
;   set above 0: while they are 0 the app refuses to calibrate
; game: move_method = setcursorpos (default) or sendinput, if the game ignores the first
; keys: stop = stop everything now; go = approve the next step in supervised runs (and carry on after a
;   pause); pause = pause the Storeroom scan (press it again, or go, to carry on)
"""


@dataclass
class Settings:
    path: str
    rules: Rules
    budget: Budget
    window_title: str
    exe_name: str
    move_method: str
    pace_min: float
    pace_max: float
    watch_interval: float
    key_stop: str
    key_go: str
    key_pause: str
    runs_dir: str
    db_path: str
    screenshots: bool
    jpeg_quality: int
    gpu: Optional[bool]


def load(path: str) -> Settings:
    cp = configparser.ConfigParser()
    for sec, vals in DEFAULTS.items():
        cp[sec] = dict(vals)
    if os.path.exists(path):
        cp.read(path, encoding="utf-8")
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(HEADER)
            cp.write(f)
    base = os.path.dirname(os.path.abspath(path))

    def i(sec, key):
        return cp.getint(sec, key)

    rules = Rules(stop_set=i("rules", "stop_set"), stop_muzzle=i("rules", "stop_muzzle"),
                  stop_useless_three=i("rules", "stop_useless_three"), stop_useless_two=i("rules", "stop_useless_two"),
                  cap_set=i("rules", "cap_set"), cap_muzzle=i("rules", "cap_muzzle"),
                  cap_useless_muzzle=i("rules", "cap_useless_muzzle"), cap_useless_set=i("rules", "cap_useless_set"),
                  tie_window=i("rules", "tie_window"), batch_max=i("rules", "batch_size"))
    if not 1 <= rules.batch_max <= 3:
        raise ValueError("settings.ini: batch_size = %d must be 1, 2 or 3 (the game's result list shows 3 rolls "
                         "without scrolling)" % rules.batch_max)
    budget = Budget(gold_floor=i("budget", "gold_floor"), halfway_gold_left=i("budget", "halfway_gold_left"),
                    crystal_floor=i("budget", "crystal_floor"), session_gold_limit=i("budget", "session_gold_limit"),
                    session_roll_limit=i("budget", "session_roll_limit"), reserve_gold=i("budget", "reserve_gold"))
    for name, v in (("stop_set", rules.stop_set), ("stop_muzzle", rules.stop_muzzle)):
        try:
            check_stop(name, v)
        except ValueError as e:
            raise ValueError("settings.ini: %s" % e)
    gpu_s = cp.get("ocr", "gpu").strip().lower()
    gpu = None if gpu_s == "auto" else gpu_s in ("1", "yes", "true", "on")
    mm = cp.get("game", "move_method").strip().lower()
    if mm not in ("setcursorpos", "sendinput"):
        raise ValueError("settings.ini: move_method must be setcursorpos or sendinput")
    pmin, pmax = cp.getfloat("timing", "pace_min"), cp.getfloat("timing", "pace_max")
    if not (0.05 <= pmin <= pmax <= 5):
        raise ValueError("settings.ini: need 0.05 <= pace_min <= pace_max <= 5")
    return Settings(
        path=os.path.abspath(path), rules=rules, budget=budget,
        window_title=cp.get("game", "window_title"), exe_name=cp.get("game", "exe_name"), move_method=mm,
        pace_min=pmin, pace_max=pmax, watch_interval=cp.getfloat("timing", "watch_interval"),
        key_stop=cp.get("keys", "stop").upper(), key_go=cp.get("keys", "go").upper(),
        key_pause=cp.get("keys", "pause").upper(),
        runs_dir=os.path.join(base, cp.get("paths", "runs")), db_path=os.path.join(base, cp.get("paths", "database")),
        screenshots=cp.getboolean("log", "screenshots"), jpeg_quality=cp.getint("log", "jpeg_quality"), gpu=gpu)


def check_stop(name: str, v: int) -> None:
    if not (100 <= v <= 800) or v % 10:
        raise ValueError("%s = %d must be a multiple of 10 between 100 and 800" % (name, v))


def save_stops(path: str, stop_set: int, stop_muzzle: int) -> Settings:
    """Write new stop totals into settings.ini (the Run tab lets you change the 460 / 580 thresholds),
    keeping every other line and comment as it is, and return the settings read back."""
    import re
    check_stop("stop_set", stop_set)
    check_stop("stop_muzzle", stop_muzzle)
    load(path)                                       # writes the file with defaults if it isn't there yet
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines(True)
    want = {"stop_set": stop_set, "stop_muzzle": stop_muzzle}
    section, header, done = "", None, set()
    for i, ln in enumerate(lines):
        m = re.match(r"\s*\[([^\]]+)\]", ln)
        if m:
            section = m.group(1).strip().lower()
            if section == "rules":
                header = i
            continue
        km = re.match(r"\s*(stop_set|stop_muzzle)\s*[=:]", ln)
        if section == "rules" and km:
            lines[i] = "%s = %d\n" % (km.group(1), want[km.group(1)])
            done.add(km.group(1))
    extra = ["%s = %d\n" % (k, v) for k, v in want.items() if k not in done]
    if extra:
        if header is None:
            lines += ["\n[rules]\n"] + extra
        else:
            lines[header + 1:header + 1] = extra
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, path)
    return load(path)