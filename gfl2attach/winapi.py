"""Windows calls through ctypes: the game window, its client area, the mouse and the keyboard state.

Importing this module works on any OS (so the rest of the app can be tested); calling a function
anywhere but on Windows raises WinApiError. Every handle-returning call has explicit restype and
argtypes, so 64-bit handles are never truncated.
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import List, Optional, Tuple

IS_WINDOWS = sys.platform == "win32"


class WinApiError(RuntimeError):
    pass


def _need_windows() -> None:
    if not IS_WINDOWS:
        raise WinApiError("this part of the app only runs on Windows")


if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = wintypes.SHORT
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    shell32.IsUserAnAdmin.argtypes = []
    shell32.IsUserAnAdmin.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

SM_CXSCREEN, SM_CYSCREEN = 0, 1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ELEVATION_CLASS = 20

VK = {"F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77,
      "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B, "PAUSE": 0x13, "SCROLLLOCK": 0x91}


# ---- process and window --------------------------------------------------------------------------

def set_dpi_aware() -> str:
    """Make this process DPI-aware so window and screen coordinates are real pixels.

    Must run before any window is created (before tkinter starts). Returns what was set; if the
    process was already DPI-aware (e.g. set by a library), the existing setting stays, and the
    game's client size check catches any mismatch later."""
    _need_windows()
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):          # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return "per-monitor v2"
    except AttributeError:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        if shcore.SetProcessDpiAwareness(2) == 0:   # PROCESS_PER_MONITOR_DPI_AWARE
            return "per-monitor"
    except (OSError, AttributeError):
        pass
    try:
        if user32.SetProcessDPIAware():
            return "system"
    except AttributeError:
        pass
    return "unchanged (already set, or not supported)"


def is_admin() -> bool:
    _need_windows()
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def window_title(hwnd: int) -> str:
    _need_windows()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def find_windows(title: str) -> List[int]:
    """Visible top-level windows whose title is exactly `title` (case-insensitive)."""
    _need_windows()
    found: List[int] = []
    want = title.strip().lower()

    @WNDENUMPROC
    def cb(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd) and window_title(hwnd).strip().lower() == want:
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(cb, 0)
    return found


def window_pid(hwnd: int) -> int:
    _need_windows()
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def process_exe(pid: int) -> Optional[str]:
    """Full path of a process's exe, or None if Windows won't say."""
    _need_windows()
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return None
    finally:
        kernel32.CloseHandle(h)


def process_elevated(pid: int) -> Optional[bool]:
    """True if the process runs as admin, False if not, None if Windows won't say (that usually
    means it is elevated and this app isn't)."""
    _need_windows()
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    tok = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
            return None
        try:
            elevated = wintypes.DWORD(0)
            ret = wintypes.DWORD(0)
            if not advapi32.GetTokenInformation(tok, TOKEN_ELEVATION_CLASS, ctypes.byref(elevated),
                                                ctypes.sizeof(elevated), ctypes.byref(ret)):
                return None
            return bool(elevated.value)
        finally:
            kernel32.CloseHandle(tok)
    finally:
        kernel32.CloseHandle(h)


def is_window(hwnd: int) -> bool:
    _need_windows()
    return bool(user32.IsWindow(hwnd))


def is_minimized(hwnd: int) -> bool:
    _need_windows()
    return bool(user32.IsIconic(hwnd))


def client_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """(left, top, width, height) of the window's client area, in screen pixels."""
    _need_windows()
    r = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(r)):
        raise WinApiError("GetClientRect failed (error %d)" % ctypes.get_last_error())
    pt = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        raise WinApiError("ClientToScreen failed (error %d)" % ctypes.get_last_error())
    return int(pt.x), int(pt.y), int(r.right - r.left), int(r.bottom - r.top)


def foreground_window() -> int:
    _need_windows()
    return int(user32.GetForegroundWindow() or 0)


def try_activate(hwnd: int) -> bool:
    """Ask Windows to bring the game to the front. Windows often refuses for background apps;
    the caller then asks the user to click the game's title bar."""
    _need_windows()
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.25)
    return foreground_window() == int(hwnd)


def primary_screen_size() -> Tuple[int, int]:
    _need_windows()
    return int(user32.GetSystemMetrics(SM_CXSCREEN)), int(user32.GetSystemMetrics(SM_CYSCREEN))


def virtual_screen() -> Tuple[int, int, int, int]:
    _need_windows()
    return (int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN)), int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN)),
            int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)), int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))


# ---- mouse and keyboard --------------------------------------------------------------------------

def cursor_pos() -> Tuple[int, int]:
    _need_windows()
    pt = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        raise WinApiError("GetCursorPos failed (error %d)" % ctypes.get_last_error())
    return int(pt.x), int(pt.y)


def _send_mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    n = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if n != 1:
        raise WinApiError("SendInput was refused (error %d). If the game runs as admin, run this app as admin too."
                          % ctypes.get_last_error())


def move_cursor(x: int, y: int, method: str = "setcursorpos") -> None:
    """Put the cursor on screen pixel (x, y)."""
    _need_windows()
    if method == "sendinput":
        vx, vy, vw, vh = virtual_screen()
        ax = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
        ay = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
        _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        if cursor_pos() != (x, y):          # rounding can land a pixel off; correct it
            user32.SetCursorPos(int(x), int(y))
    else:
        if not user32.SetCursorPos(int(x), int(y)):
            raise WinApiError("SetCursorPos failed (error %d)" % ctypes.get_last_error())


def left_down() -> None:
    _need_windows()
    _send_mouse(MOUSEEVENTF_LEFTDOWN)


def left_up() -> None:
    _need_windows()
    _send_mouse(MOUSEEVENTF_LEFTUP)


def wheel(notches: int) -> None:
    """Scroll the wheel at the cursor. Negative = down (toward the user), like a real wheel."""
    _need_windows()
    _send_mouse(MOUSEEVENTF_WHEEL, data=int(notches) * WHEEL_DELTA)


def key_down(vk: int) -> bool:
    """Is the key held right now? Works whichever window has focus."""
    _need_windows()
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_A = 0x41
VK_V = 0x56
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def set_clipboard(text: str) -> None:
    """Put Unicode `text` on the Windows clipboard (for pasting Fire Control APC codes)."""
    _need_windows()
    data = (text + "\0").encode("utf-16-le")
    h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h:
        raise WinApiError("GlobalAlloc failed")
    ptr = kernel32.GlobalLock(h)
    if not ptr:
        kernel32.GlobalFree(h)
        raise WinApiError("GlobalLock failed")
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(h)
    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(h)
        raise WinApiError("OpenClipboard failed")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)
            raise WinApiError("SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def _send_key(vk: int, up: bool = False) -> None:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if up else 0, 0, 0)
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise WinApiError("SendInput (keyboard) refused (error %d)" % ctypes.get_last_error())


def paste_ctrl_v() -> None:
    """Send Ctrl+A then Ctrl+V to replace the focused box with the clipboard."""
    _need_windows()
    for key in (VK_A, VK_V):
        _send_key(VK_CONTROL, False)
        time.sleep(0.03)
        _send_key(key, False)
        time.sleep(0.03)
        _send_key(key, True)
        time.sleep(0.03)
        _send_key(VK_CONTROL, True)
        time.sleep(0.05)
