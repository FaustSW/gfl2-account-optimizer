"""The game window as the app sees it: screenshots of its client area, plus the mouse and keys.

`WinDesktop` is the real one (Windows: ctypes + mss). Tests use a simulated desktop with the same
methods, so the control and runner code is exercised without Windows.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

from . import layout as L
from . import winapi
from .vision import BlankCapture as _Blank, is_blank


class DesktopError(RuntimeError):
    """The game window can't be used right now (not found, wrong size, minimized, covered...)."""


class BlankCapture(DesktopError, _Blank):
    """A blank capture (see vision.BlankCapture): wait_for lets it pass for a few seconds."""


@dataclass
class Frame:
    img: np.ndarray                 # 1080 x 1920 x 3, BGR, client area only
    t: float                        # time.time() when captured
    origin: Tuple[int, int]         # client area's top-left on the screen when captured


class WinDesktop:
    """The real game window. Coordinates passed in are client coordinates (0..1919, 0..1079)."""

    def __init__(self, title: str = "EXILIUM", exe_hint: str = "gf2_exilium.exe", move_method: str = "setcursorpos"):
        self.title = title
        self.exe_hint = exe_hint.lower()
        self.move_method = move_method
        self.hwnd: Optional[int] = None
        self.exe: Optional[str] = None
        self._local = threading.local()

    # -- window ----------------------------------------------------------------------------------
    def attach(self) -> str:
        """Find the game window. Returns a one-line description for the log."""
        hwnds = winapi.find_windows(self.title)
        if not hwnds:
            raise DesktopError("no visible window titled %r. Start the game (windowed, 1920 x 1080) first." % self.title)
        picked = None
        notes = []
        for h in hwnds:
            exe = winapi.process_exe(winapi.window_pid(h))
            notes.append("%s (%s)" % (h, exe or "exe unknown"))
            if exe and os.path.basename(exe).lower() == self.exe_hint:
                picked = (h, exe)
                break
        if picked is None:
            if len(hwnds) > 1:
                raise DesktopError("%d windows are titled %r and none is %s: %s" % (
                    len(hwnds), self.title, self.exe_hint, "; ".join(notes)))
            picked = (hwnds[0], None)
        self.hwnd, self.exe = picked
        x, y, w, h = winapi.client_rect(self.hwnd)
        return "game window %s, exe %s, client area %dx%d at (%d, %d)" % (
            self.hwnd, self.exe or "unknown", w, h, x, y)

    def _check(self) -> Tuple[int, int, int, int]:
        if self.hwnd is None or not winapi.is_window(self.hwnd):
            raise DesktopError("the game window is gone")
        if winapi.is_minimized(self.hwnd):
            raise DesktopError("the game window is minimized")
        x, y, w, h = winapi.client_rect(self.hwnd)
        if (w, h) != (L.CLIENT_W, L.CLIENT_H):
            raise DesktopError("the game's client area is %dx%d; it must be %dx%d (windowed 1920 x 1080, "
                               "and this app must be DPI-aware)" % (w, h, L.CLIENT_W, L.CLIENT_H))
        return x, y, w, h

    def input_problem(self) -> Optional[str]:
        """Why clicks from this app wouldn't reach the game, or None."""
        if self.hwnd is None:
            return "the game window isn't found yet"
        try:
            elevated = winapi.process_elevated(winapi.window_pid(self.hwnd))
        except Exception:
            elevated = None
        if elevated is not False and not winapi.is_admin():
            return ("the game runs as administrator (or Windows won't say), so Windows would silently drop this "
                    "app's clicks. Close this app and start it with 'Run as administrator'.")
        return None

    def client_box(self) -> Tuple[int, int, int, int]:
        """(left, top, right, bottom) of the game's client area on the screen."""
        x, y, w, h = self._check()
        return x, y, x + w, y + h

    def origin(self) -> Tuple[int, int]:
        x, y, _, _ = self._check()
        return x, y

    def is_foreground(self) -> bool:
        return self.hwnd is not None and winapi.foreground_window() == int(self.hwnd)

    def activate(self) -> bool:
        return winapi.try_activate(self.hwnd)

    # -- screen ----------------------------------------------------------------------------------
    def _mss(self):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            import mss  # imported here so tests and the pure modules don't need it
            sct = mss.mss()
            self._local.sct = sct
        return sct

    def grab(self) -> Frame:
        x, y, w, h = self._check()
        shot = self._mss().grab({"left": x, "top": y, "width": w, "height": h})
        img = np.ascontiguousarray(np.asarray(shot)[:, :, :3])   # BGRA -> BGR
        if img.shape[:2] != (L.CLIENT_H, L.CLIENT_W):
            raise DesktopError("capture came back %dx%d" % (img.shape[1], img.shape[0]))
        if is_blank(img):
            raise BlankCapture("the capture is blank (game minimized, or covered by a full-screen app?)")
        return Frame(img, time.time(), (x, y))

    # -- input (client coordinates) ---------------------------------------------------------------
    def to_screen(self, cx: int, cy: int, origin: Optional[Tuple[int, int]] = None) -> Tuple[int, int]:
        ox, oy = origin if origin is not None else self.origin()
        return ox + int(cx), oy + int(cy)

    def cursor_screen(self) -> Tuple[int, int]:
        return winapi.cursor_pos()

    def move_screen(self, sx: int, sy: int) -> None:
        winapi.move_cursor(sx, sy, self.move_method)

    def left_down(self) -> None:
        winapi.left_down()

    def left_up(self) -> None:
        winapi.left_up()

    def wheel(self, notches: int) -> None:
        winapi.wheel(notches)

    def set_clipboard(self, text: str) -> None:
        winapi.set_clipboard(text)

    def paste_ctrl_v(self) -> None:
        winapi.paste_ctrl_v()

    def key_down(self, name: str) -> bool:
        return winapi.key_down(winapi.VK[name.upper()])

    def primary_corners(self):
        w, h = winapi.primary_screen_size()
        return [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]
