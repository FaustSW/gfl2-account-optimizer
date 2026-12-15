"""The Attachments tab's filter (attfilter.py)."""
from gfl2attach import attfilter as AF

ROWS = [
    dict(pos=1, name="[AR] Red Dot Device", weapon="AR", slot="AR Underbarrel", set_name="Summon Boost",
         calibrated=1, total=430, equipped_by="OTs-14"),
    dict(pos=2, name="[AR] Compact Suppressor", weapon="AR", slot="AR Muzzle", set_name=None,
         calibrated=1, total=640, equipped_by=None),
    dict(pos=3, name="[SMG] Dovetail Rail", weapon="SMG", slot="SMG Sight", set_name="Corrosion Boost",
         calibrated=0, total=None, equipped_by=None),
    dict(pos=4, name="[AR] High Magnification Scope", weapon="AR", slot="AR Sight", set_name="Corrosion Boost",
         calibrated=1, total=240, equipped_by="Klukai"),
]


def pos(f):
    return [r["pos"] for r in AF.apply(ROWS, f)]


def test_like_the_game_filter():
    assert pos(AF.ScanFilter()) == [1, 2, 3, 4] and not AF.ScanFilter().active()
    assert pos(AF.ScanFilter(weapon="AR")) == [1, 2, 4]
    assert pos(AF.ScanFilter(calibrated="Adjusted")) == [1, 2, 4]
    assert pos(AF.ScanFilter(calibrated="Not Calibrated")) == [3]
    assert pos(AF.ScanFilter(set_name="Corrosion Boost")) == [3, 4]
    assert pos(AF.ScanFilter(set_name="No set")) == [2]
    assert pos(AF.ScanFilter(slot="AR Sight")) == [4]
    assert pos(AF.ScanFilter(equipped="Equipped")) == [1, 4]
    assert pos(AF.ScanFilter(equipped="Not equipped")) == [2, 3]
    assert pos(AF.ScanFilter(text="klukai")) == [4] and pos(AF.ScanFilter(text="dot")) == [1]


def test_by_the_total_reached():
    assert pos(AF.ScanFilter(min_total=460)) == [2]                 # not calibrated pieces have no total
    assert pos(AF.ScanFilter(max_total=459)) == [1, 4]
    assert pos(AF.ScanFilter(min_total=400, max_total=500)) == [1]
    assert pos(AF.ScanFilter(weapon="AR", calibrated="Adjusted", max_total=459)) == [1, 4]
    assert AF.parse_pct(" 460% ") == 460 and AF.parse_pct("") is None


def test_choices():
    assert AF.choices(ROWS, "set_name", "No set") == ["All", "Corrosion Boost", "No set", "Summon Boost"]
    assert AF.choices(ROWS, "weapon") == ["All", "AR", "SMG"]
