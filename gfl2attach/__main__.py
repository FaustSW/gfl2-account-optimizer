"""Start the app:  python -m gfl2attach            (the window)
               python -m gfl2attach watch      (same runs from a terminal)
               python -m gfl2attach click-test
               python -m gfl2attach calibrate --ask 2 --batches 1
               python -m gfl2attach scan --limit 18
               python -m gfl2attach scan --resume   (continue the last unfinished scan)
               python -m gfl2attach check
"""
from __future__ import annotations

import argparse
import os
import sys
import time

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _dpi_first() -> str:
    """Windows: make the process DPI-aware before any window or screenshot (real pixel coordinates)."""
    if sys.platform != "win32":
        return "not Windows"
    from . import winapi
    return winapi.set_dpi_aware()


def _make_ocr(settings):
    from .ocr import Ocr
    return Ocr(gpu=settings.gpu)


def _make_desk(settings):
    from .desktop import WinDesktop
    return WinDesktop(settings.window_title, settings.exe_name, settings.move_method)


def _cli_run(settings, cmd: str, args) -> int:
    from .control import Controller
    from .db import Db
    from .runner import Runner
    from .steplog import StepLog
    from . import screens as SC

    print("Loading the text reader (the first start downloads about 100 MB)...")
    ocr = _make_ocr(settings)
    desk = _make_desk(settings)
    print(desk.attach())
    if cmd in ("click-test", "calibrate", "scan"):
        p = desk.input_problem()
        if p:
            print("Not starting:", p)
            return 2
    log = StepLog(settings.runs_dir, {"click-test": "clicktest"}.get(cmd, cmd), settings.screenshots,
                  settings.jpeg_quality)
    log.listeners.append(print)
    db = Db(settings.db_path)
    ctrl = Controller(desk, ocr, log, settings.key_stop, settings.key_go, (settings.pace_min, settings.pace_max),
                      pause_key=settings.key_pause)
    run = Runner(ctrl, settings, log, db)
    out = ""
    try:
        if cmd == "check":
            f = desk.grab()
            sid = SC.identify(f.img, ocr)
            log.step("check", "screen: %s" % sid.name, img=f.img, png=True)
            out = "setup check: the game shows %s; %s" % (sid.name, desk.input_problem() or "clicks will reach the game")
        elif cmd == "watch":
            print("Watching. Press %s to stop." % settings.key_stop)
            out = run.watch(seconds=args.seconds or None)
        elif cmd == "click-test":
            out = run.click_test()
        elif cmd == "calibrate":
            if args.ask == 0:
                print("Hands-free in 5 seconds. Press %s (or push the mouse into a screen corner) to stop." %
                      settings.key_stop)
                time.sleep(5)
            out = run.calibrate(args.ask, args.batches or None)
        elif cmd == "scan":
            out = run.scan_storeroom(args.limit or None, args.resume)
    except KeyboardInterrupt:
        ctrl.request_stop("Ctrl+C")
        out = "stopped with Ctrl+C"
    finally:
        ctrl.stop_watchdog()
        log.close(out)
    print("\n" + out)
    print("Log folder:", log.dir)
    return 0 if not out.startswith("STOPPED") else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gfl2attach", description="GFL2 attachment calibration app")
    ap.add_argument("--settings", default=os.path.join(APP_DIR, "settings.ini"), help="path to settings.ini")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("gui", help="the app window (default)")
    sub.add_parser("check", help="find the game window, read the screen, no clicks")
    w = sub.add_parser("watch", help="read along while you play; no clicks")
    w.add_argument("--seconds", type=float, default=0, help="stop after this many seconds (default: until F12)")
    sub.add_parser("click-test", help="open the Batch popup, nudge the count, Cancel; spends nothing")
    c = sub.add_parser("calibrate", help="calibrate the piece open on the calibration screen")
    c.add_argument("--ask", type=int, choices=(0, 1, 2), default=2,
                   help="2 = ask before every Start and Confirm/Restore (default), 1 = before Confirm/Restore, "
                        "0 = hands-free")
    c.add_argument("--batches", type=int, default=1, help="stop after this many batches (0 = until done)")
    sc = sub.add_parser("scan", help="read every piece in Storeroom > Weapon Attachments (Locked filter); read only")
    sc.add_argument("--limit", type=int, default=0, help="stop after this many pieces (default: the whole list)")
    sc.add_argument("--resume", action="store_true", help="continue the last unfinished scan")
    args = ap.parse_args(argv)

    _dpi_first()
    from . import settings as SETTINGS
    settings = SETTINGS.load(args.settings)
    cmd = args.cmd or "gui"
    if cmd != "gui":
        return _cli_run(settings, cmd, args)

    from .gui import run_gui
    run_gui(settings, lambda: _make_desk(settings), lambda: _make_ocr(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
