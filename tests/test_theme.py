"""The app's look: every doll the planner can show gets an avatar color (portrait PNGs are optional and not
shipped), and piece states get the right color. tkinter isn't needed here."""
from __future__ import annotations

from gfl2attach import planner as P
from gfl2attach import theme as T


def test_every_planner_doll_gets_an_avatar():
    dolls = set(P.OWNED_DOLLS) | set(P.PLANNED_DOLLS)
    for f in P.default_state()["formations"]:
        dolls |= {d for d, _ in f["slots"] if d}
    assert dolls, "the example roster should have dolls"
    for d in sorted(dolls):
        assert T.slug(d)                                     # the PNG name a portrait would use
        assert T._doll_element_color(d) in T.ELEMENT_COL.values() or T._doll_element_color(d).startswith("#")
        assert T._initials(d)


def test_state_colors():
    assert T.state_tag("done (610%)") == "done"
    assert T.state_tag("calibrated 430%") == "partway"
    assert T.state_tag("calibrated 240%, a stat under 100%") == "under"
    assert T.state_tag("not calibrated") == "plain"
    assert T.state_tag("empty") == "empty"
    assert T.slug("Nemesis: Gnosis") == "nemesis_gnosis" and T.slug("Mosin Nagant") == "mosin_nagant"
