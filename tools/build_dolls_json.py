"""Build gfl2attach/data/dolls.json from the reference workbook (GFL2 Doll Reference.xlsx).

Dev-only (needs openpyxl): the app itself only reads the JSON. Run:
    python tools/build_dolls_json.py "/path/to/GFL2 Doll Reference.xlsx"

Per doll: weapon type (from the type of her ranked weapons), class, skill attribute, ranked weapons
(Recommended, then F2P options), recommended attachment sets (with the sheet's notes), and the
attachment substat priority as stat names the app uses.
"""
from __future__ import annotations

import json
import os
import re
import sys

import openpyxl

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "gfl2attach", "data", "dolls.json")

TYPE_TAG = {"Assault Rifle": "AR", "Submachine Gun": "SMG", "Sniper Rifle": "RF", "Handgun": "HG",
            "Machine Gun": "MG", "Shotgun": "SG", "Sword": "Blade"}

# substat tokens in the sheet -> the app's stat names (longest first)
TOKENS = [("CRIT DMG%", "Critical Damage"), ("CRIT DMG", "Critical Damage"), ("CDMG%", "Critical Damage"),
          ("CRIT%", "Crit Rate"), ("CRIT", "Crit Rate"), ("ATK%", "Attack Boost"), ("ATK", "Attack"),
          ("HP%", "Health Boost"), ("HP", "Health"), ("DEF %", "Defense Boost"), ("DEF%", "Defense Boost"),
          ("DEF", "Defense")]


def parse_stats(text: str) -> list:
    if not text:
        return []
    t = text
    if "Tank:" in t:                       # "Damage: ... Tank: ..." -> the damage build
        t = t.split("Tank:")[0]
    t = re.sub(r"\(.*?\)", "", t)
    t = t.replace("600 ATK", "ATK")       # Liushih: "600 displayed ATK first"
    out = []
    i = 0
    up = t.upper()
    while i < len(up):
        for tok, stat in TOKENS:
            if up.startswith(tok, i):
                if stat not in out:
                    out.append(stat)
                i += len(tok)
                break
        else:
            i += 1
    return out


def parse_sets(text: str) -> list:
    if not text:
        return []
    out = []
    for part in text.split(";"):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(.*?)\s*(?:\((.*)\))?$", part)
        name, note = m.group(1).strip(), (m.group(2) or "").strip()
        out.append({"set": name, "note": note})
    return out


def main(path: str) -> None:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    weapons = {}
    for r in list(wb["Weapons"].iter_rows(values_only=True))[1:]:
        if r[0]:
            weapons[r[0].strip()] = {"rarity": r[1], "type": TYPE_TAG.get(r[2], r[2]), "signature_of": r[6]}
    recs = {}
    for r in list(wb["Weapon Recs"].iter_rows(values_only=True))[1:]:
        doll, cat, rank, wname, rarity, wtype = r[0], r[1], r[2], r[4], r[6], r[7]
        if not doll or not wname:
            continue
        recs.setdefault(doll, []).append((0 if cat == "Recommended" else 1, rank or 9, wname.strip(), rarity,
                                          TYPE_TAG.get(wtype, wtype)))
        weapons.setdefault(wname.strip(), {"rarity": rarity, "type": TYPE_TAG.get(wtype, wtype), "signature_of": r[12]})
    sets = {}
    for r in list(wb["Attachments"].iter_rows(values_only=True))[1:]:
        if r[2] and r[4]:
            sets.setdefault(r[2], r[4])
    dolls = {}
    rows = list(wb["Dolls"].iter_rows(values_only=True))
    for r in rows[1:]:
        name = r[0]
        if not name or name == "Jiangyu (old)":
            continue
        rl = sorted(recs.get(name, []))
        seen, wl = set(), []
        for _, _, w, rar, typ in rl:
            if w not in seen:
                seen.add(w)
                wl.append(w)
        types = [typ for _, _, _, _, typ in rl if typ]
        wtype = max(set(types), key=types.count) if types else None
        dolls[name] = {"class": r[1], "attribute": r[7], "weapon_type": wtype, "weapons": wl,
                       "signature": r[11], "sets": parse_sets(r[12]), "stats": parse_stats(r[13]),
                       "stats_text": r[13]}
    data = {"source": os.path.basename(path), "dolls": dolls, "weapons": weapons, "set_effects": sets}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    print("wrote %s: %d dolls, %d weapons, %d sets" % (OUT, len(dolls), len(weapons), len(sets)))
    for n, d in sorted(dolls.items()):
        if not d["weapon_type"] or not d["stats"] or not d["sets"]:
            print("  CHECK", n, d["weapon_type"], d["stats"], d["sets"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python tools/build_dolls_json.py <path to the doll reference .xlsx>")
    main(sys.argv[1])
