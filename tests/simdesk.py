"""Test doubles for desktop.WinDesktop, built from recordings of real calibration runs.

ReplayDesktop plays frames in order (watch mode). SimDesktop, Step4Sim and FreshSim are tiny models
of the calibration screens: clicks on the right spots move them between real frames, and any click
anywhere else is recorded as a misclick (tests fail on it).
"""
from __future__ import annotations

import os
from typing import Dict, List, Sequence, Tuple

import numpy as np

from gfl2attach import layout as L
from gfl2attach.desktop import Frame

HERE = os.path.dirname(os.path.abspath(__file__))
_BUNDLED = os.path.join(HERE, "..", "test-frames")   # recorded game frames, if you have them (not published)
FRAMES = os.environ.get("GFL2_FRAMES", _BUNDLED if os.path.isdir(_BUNDLED) else os.path.join(HERE, "..", "..", "frames"))


def frame_path(clip: str, name: str) -> str:
    return os.path.join(FRAMES, clip, "f", name + ".png")


def have_frames() -> bool:
    return os.path.exists(frame_path("clip4", "f_001"))


def load(clip: str, name: str) -> np.ndarray:
    import cv2
    img = cv2.imread(frame_path(clip, name))
    if img is None:
        raise FileNotFoundError(frame_path(clip, name))
    return np.ascontiguousarray(img[:L.CLIENT_H])


class EndOfReplay(Exception):
    pass


class _Base:
    def __init__(self):
        self.cursor = (500, 500)
        self.down = False
        self.events: List[tuple] = []

    # window
    def attach(self) -> str:
        return "simulated game window"

    def origin(self):
        return (0, 0)

    def is_foreground(self) -> bool:
        return True

    def activate(self) -> bool:
        return True

    def to_screen(self, cx, cy, origin=None):
        return int(cx), int(cy)

    def cursor_screen(self):
        return self.cursor

    def move_screen(self, sx, sy):
        self.cursor = (int(sx), int(sy))

    def key_down(self, name: str) -> bool:
        return False

    def primary_corners(self):
        return []


class ReplayDesktop(_Base):
    """Returns the frames one by one on each grab(); no input allowed."""

    def __init__(self, clip: str, names: Sequence[str]):
        super().__init__()
        self.clip, self.names, self.i = clip, list(names), 0

    def grab(self) -> Frame:
        if self.i >= len(self.names):
            raise EndOfReplay()
        img = load(self.clip, self.names[self.i])
        self.i += 1
        return Frame(img, float(self.i), (0, 0))

    def left_down(self):
        raise AssertionError("watch mode must not click")

    def left_up(self):
        raise AssertionError("watch mode must not click")

    def wheel(self, n):
        raise AssertionError("watch mode must not scroll")


# The piece SimDesktop plays: an [AR] Tactical Range Finder before its 3rd batch.
SIM_PIECE, SIM_SLOT = "[AR] Tactical Range Finder", "AR Underbarrel"
SIM_STATS = ("Attack", "Crit Rate", "Attack Boost")
SIM_BASES = {"Attack": 19, "Crit Rate": 40, "Attack Boost": 30}
SIM_BOOSTS = {"Attack": 110, "Crit Rate": 10, "Attack Boost": 190}
SIM_KEEP_1 = {"Attack": 120, "Crit Rate": 130, "Attack Boost": 120}   # the only roll with every stat 100%+


class SimDesktop(_Base):
    """A 3-roll batch on the [AR] Tactical Range Finder (kept 110/10/190): the list is #1 370% (120/130/120),
    #2 330% (80/140/110), #3 240% (100/70/70), and the right call is to check #1 and Confirm.

    Frames (frames/app): a recording of a real run, with the 4-entry list cut to 3 entries and the crystal
    count 3 rolls apart; the Batch popup at every count from a supervised run. The popup follows minus, plus and the two jump buttons; Start is taken at 3 rolls
    only. Restore goes back to the calibration screen, through the Revert Calibration dialog when
    `revert_dialog` is set. A 3-entry list fits on screen, so a wheel turn is a misclick too."""

    def __init__(self, revert_dialog: bool = False):
        super().__init__()
        self.revert_dialog = revert_dialog
        a = "app"
        self.img: Dict[str, np.ndarray] = {
            "calib": load(a, "t3_calib"),                   # crystals 183,937
            "run1": load(a, "t3_running"),
            "flash": load(a, "t3_flash"),                   # the calibration screen shows for a moment
            "results": load(a, "t3_results"),
            "ticked": load(a, "t3_results_ticked"),
            "stale": load(a, "t3_calib"),                   # the panel before it shows the kept roll
            "calib_after": load(a, "t3_calib_after"),       # 120/130/120, crystals 183,862
            "revert": load(a, "obs_revert"),                # fully faded in
            "revert_fading": load(a, "w_revert_fading"),    # half faded in: not clickable yet
        }
        self.popup = {n: load(a, "s4_popup%d" % n) for n in range(1, 11)}
        self.state = "calib"
        self.count = 10
        self.queue: List[str] = []      # frames to show before `state` (transitions)
        self.ticked = False
        self.misclicks: List[tuple] = []
        self.clicks: List[Tuple[str, Tuple[int, int]]] = []
        self.t = 0.0

    def _frame_for_state(self) -> np.ndarray:
        if self.state == "popup":
            return self.popup[self.count]
        if self.state == "results":
            return self.img["ticked" if self.ticked else "results"]
        return self.img[self.state]

    def grab(self) -> Frame:
        self.t += 0.25
        if self.queue:
            name = self.queue.pop(0)
            return Frame(self.img[name], self.t, (0, 0))
        return Frame(self._frame_for_state(), self.t, (0, 0))

    def left_down(self):
        self.down = True

    def left_up(self):
        assert self.down
        self.down = False
        x, y = self.cursor

        def near(pt, r=20):
            return abs(x - pt[0]) <= r and abs(y - pt[1]) <= r

        s, c = self.state, self.count
        if s == "calib" and near(L.CAL_BATCH_BTN):
            self.clicks.append(("batch", (x, y)))
            self.state, self.count = "popup", 10
        elif s == "popup" and near(L.BP_MINUS) and c > 1:
            self.clicks.append(("minus", (x, y)))
            self.count -= 1
        elif s == "popup" and near(L.BP_PLUS) and c < 10:
            self.clicks.append(("plus", (x, y)))
            self.count += 1
        elif s == "popup" and near(L.BP_TO_ONE, 30) and c > 1:
            self.clicks.append(("to_one", (x, y)))
            self.count = 1
        elif s == "popup" and near(L.BP_TO_TEN, 30) and c < 10:
            self.clicks.append(("to_ten", (x, y)))
            self.count = 10
        elif s == "popup" and near(L.BP_START, 40) and c == 3:
            self.clicks.append(("start", (x, y)))
            self.queue = ["run1", "run1", "run1", "flash"]
            self.state, self.ticked = "results", False
        elif s == "popup" and near(L.BP_CANCEL, 40):
            self.clicks.append(("cancel", (x, y)))
            self.state = "calib"
        elif s == "results" and near((L.RES_CHECK_X, 400), 10) and not self.ticked:
            self.clicks.append(("tick1", (x, y)))
            self.ticked = True
        elif s == "results" and near(L.RES_CONFIRM, 40) and self.ticked:
            self.clicks.append(("confirm", (x, y)))
            self.queue = ["stale", "stale", "stale"]
            self.state = "calib_after"
        elif s == "results" and near(L.RES_RESTORE, 40) and not self.ticked:
            self.clicks.append(("restore", (x, y)))
            if self.revert_dialog:
                self.queue = ["revert_fading", "revert_fading"]
                self.state = "revert"
            else:
                self.state = "calib"
        elif s == "revert" and near(L.RV_CONFIRM, 40):
            self.clicks.append(("revert_confirm", (x, y)))
            self.queue = ["revert_fading"]
            self.state = "calib"
        else:
            self.misclicks.append((s, c, (x, y)))

    def wheel(self, n: int):
        self.misclicks.append(("wheel", self.state, n))


class Step4Sim(_Base):
    """The first supervised batch on a real client: the [AR] Red Dot Device, unknown to
    the app, so a 1-roll batch; the roll was 120/50/100 and the right call is Restore.

    Frames: the app's own screenshots of that run (calibration screen, the popup at every count from 10
    down to 1) and an OBS recording of it (running, the 1-entry result list, the screen after Restore).
    The popup follows minus, plus and the two jump buttons; anything else is a misclick."""

    def __init__(self):
        super().__init__()
        a = "app"
        self.img: Dict[str, np.ndarray] = {
            "calib": load(a, "s4_calib"), "running": load(a, "s4_running"),
            "results": load(a, "s4_results"), "calib_after": load(a, "s4_calib_after"),
        }
        self.popup = {n: load(a, "s4_popup%d" % n) for n in range(1, 11)}
        self.state = "calib"
        self.count = 10
        self.queue: List[str] = []
        self.clicks: List[str] = []
        self.misclicks: List[tuple] = []
        self.t = 0.0

    def grab(self) -> Frame:
        self.t += 0.25
        if self.queue:
            return Frame(self.img[self.queue.pop(0)], self.t, (0, 0))
        img = self.popup[self.count] if self.state == "popup" else self.img[self.state]
        return Frame(img, self.t, (0, 0))

    def left_down(self):
        self.down = True

    def left_up(self):
        assert self.down
        self.down = False
        x, y = self.cursor

        def near(pt, r=20):
            return abs(x - pt[0]) <= r and abs(y - pt[1]) <= r

        s, c = self.state, self.count
        if s == "calib" and near(L.CAL_BATCH_BTN):
            self.clicks.append("batch")
            self.state, self.count = "popup", 10
        elif s == "popup" and near(L.BP_MINUS) and c > 1:
            self.clicks.append("minus")
            self.count -= 1
        elif s == "popup" and near(L.BP_PLUS) and c < 10:
            self.clicks.append("plus")
            self.count += 1
        elif s == "popup" and near(L.BP_TO_ONE, 30) and c > 1:
            self.clicks.append("to_one")
            self.count = 1
        elif s == "popup" and near(L.BP_TO_TEN, 30) and c < 10:
            self.clicks.append("to_ten")
            self.count = 10
        elif s == "popup" and near(L.BP_CANCEL, 40):
            self.clicks.append("cancel")
            self.state = "calib"
        elif s == "popup" and near(L.BP_START, 40) and c == 1:
            self.clicks.append("start")
            self.queue = ["running", "running", "running"]
            self.state = "results"
        elif s == "results" and near(L.RES_RESTORE, 40):
            self.clicks.append("restore")
            self.state = "calib_after"
        else:
            self.misclicks.append((s, c, (x, y)))

    def wheel(self, n: int):
        self.misclicks.append(("wheel", self.state, n))


class FreshSim(_Base):
    """A run on the [AR] Vertical Foregrip, a piece that was never calibrated: the app
    doesn't know it, so it rolls once (popup 10 -> the button labeled Max -> 1, Start). The result line
    shows no kept value ("[Crit Rate] increases by an additional 190%"). Frames from its recording;
    clicks after the result list are misclicks (the tests stop at the decision)."""

    def __init__(self):
        super().__init__()
        a = "app"
        self.img: Dict[str, np.ndarray] = {
            "calib": load(a, "vf_calib"), "running": load(a, "vf_running"), "flash": load(a, "vf_flash"),
            "results": load(a, "vf_results"),
        }
        self.popup = {10: load(a, "vf_popup10"), 1: load(a, "vf_popup1")}
        self.state = "calib"
        self.count = 10
        self.queue: List[str] = []
        self.clicks: List[str] = []
        self.misclicks: List[tuple] = []
        self.t = 0.0

    def grab(self) -> Frame:
        self.t += 0.25
        if self.queue:
            return Frame(self.img[self.queue.pop(0)], self.t, (0, 0))
        img = self.popup[self.count] if self.state == "popup" else self.img[self.state]
        return Frame(img, self.t, (0, 0))

    def left_down(self):
        self.down = True

    def left_up(self):
        assert self.down
        self.down = False
        x, y = self.cursor

        def near(pt, r=20):
            return abs(x - pt[0]) <= r and abs(y - pt[1]) <= r

        s, c = self.state, self.count
        if s == "calib" and near(L.CAL_BATCH_BTN):
            self.clicks.append("batch")
            self.state, self.count = "popup", 10
        elif s == "popup" and near(L.BP_TO_ONE, 30) and c == 10:
            self.clicks.append("to_one")
            self.count = 1
        elif s == "popup" and near(L.BP_START, 40) and c == 1:
            self.clicks.append("start")
            self.queue = ["running", "running", "running", "flash"]
            self.state = "results"
        else:
            self.misclicks.append((s, c, (x, y)))

    def wheel(self, n: int):
        self.misclicks.append(("wheel", self.state, n))
