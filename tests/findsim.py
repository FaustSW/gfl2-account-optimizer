"""The Storeroom model (storesim.StoreroomSim) plus the Storeroom's Calibrate button and, behind it, the
calibration screen, for testing find.Finder and Runner.calibrate_pieces.

The only piece we have both a Storeroom panel and a calibration screen of is an [AR] Red Dot Device:
its Storeroom panel is sc_50 and its calibration screen is simdesk.Step4Sim (a supervised run: unknown to the app, a 1-roll batch, the roll is Restored). Calibrate pressed with any other piece
selected is a misclick (the finder must never press it there), unless `opens` maps that piece's panel to
"sc_50" (a game that opens the wrong piece). The calibration screen's back arrow returns to the list: as it
was (`keep_place`), or back at the top with the first piece selected. Two blank frames show while the game
changes screens.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

import numpy as np

from gfl2attach import layout as L
from gfl2attach.desktop import Frame

from simdesk import Step4Sim
from storesim import PANELS, StoreroomSim


class FindSim(StoreroomSim):
    def __init__(self, keep_place: bool = True, opens: Optional[Dict[str, str]] = None, **kw):
        super().__init__(**kw)
        self.keep_place = keep_place
        self.opens = dict(opens) if opens is not None else {"sc_50": "sc_50"}
        self.screen = "store"
        self.cal: Optional[Step4Sim] = None
        self.cals: List[Step4Sim] = []
        self.opened: List[int] = []            # list places (from 0) whose calibration screen was opened
        self.backs = 0
        self.transition = 0
        self.blank = np.zeros_like(self.base)

    def grab(self) -> Frame:
        if self.transition:
            self.transition -= 1
            self.grabs += 1
            return Frame(self.blank, float(self.grabs), (0, 0))
        if self.screen == "cal":
            f = self.cal.grab()
            self.grabs += 1
            return Frame(f.img, float(self.grabs), (0, 0))
        return super().grab()

    def left_up(self):
        x, y = self.cursor
        if self.screen == "cal":
            if (abs(x - L.BACK[0]) <= 20 and abs(y - L.BACK[1]) <= 20 and self.cal.state in ("calib", "calib_after")
                    and not self.cal.queue):
                self.down = False
                self.backs += 1
                self.screen = "store"
                self.transition = 2
                if not self.keep_place:
                    self.offset = self.target = 0.0
                    self.selected = 0
                    self.phase = []
                return
            self.down = False
            self.cal.cursor = (x, y)
            self.cal.down = True
            self.cal.left_up()
            return
        if abs(x - L.ST_CALIBRATE[0]) <= 100 and abs(y - L.ST_CALIBRATE[1]) <= 18:
            self.down = False
            key = self.panel_of(self.selected)
            if self.phase or self.offset != self.target or key not in self.opens:
                self.misclicks.append(("calibrate", key, x, y))
                return
            self.opened.append(self.selected)
            self.cal = Step4Sim()
            self.cals.append(self.cal)
            self.screen = "cal"
            self.transition = 2
            return
        super().left_up()

    def wheel(self, n):
        if self.screen == "cal":
            self.misclicks.append(("wheel on the calibration screen", n))
            return
        super().wheel(n)

    @property
    def all_misclicks(self) -> list:
        return list(self.misclicks) + [m for c in self.cals for m in c.misclicks]


def record_of(key: str) -> dict:
    """What a scan saves for the piece whose panel is `key` (checked against real scans in test_scan.py)."""
    w = PANELS[key]
    cal = "boosts" in w
    stats = [[s, v, w["bases"][s] if cal else v, w["boosts"][s] if cal else 0] for s, v in w["stats"]]
    return dict(name=w["name"], slot=w["slot"], weapon=re.match(r"^\[(\w+)\]", w["name"]).group(1),
                set_name=w["set"], stats=stats, calibrated=1 if cal else 0,
                total=sum(w["boosts"].values()) if cal else None, equipped_by=w.get("equipped"), locked=1,
                unsure=[], notes=None)


def seed_scan(db, desk: StoreroomSim, own: Optional[int] = None) -> int:
    """A complete scan of `desk`'s list in the database, as the scan would save it. Returns its id."""
    sid = db.start_scan(own if own is not None else desk.n, "Locked", "Acquisition Order")
    for i in range(desk.n):
        db.add_scan_record(sid, i + 1, i // 9 + 1, i % 9 + 1, record_of(desk.panel_of(i)))
    db.finish_scan(sid, "complete", "seeded for a test")
    return sid
