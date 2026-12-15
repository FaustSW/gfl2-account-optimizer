# GFL2 Account Optimizer

[![Tests](https://github.com/FaustSW/gfl2-account-optimizer/actions/workflows/tests.yml/badge.svg)](https://github.com/FaustSW/gfl2-account-optimizer/actions/workflows/tests.yml)

A Windows desktop helper for **Girls' Frontline 2: Exilium** (PC client). It reads the game screen with OCR, keeps a local database of your weapon attachments and keys, plans which pieces each doll in your teams should wear, and can drive the game's own menus to calibrate attachments and set up team presets for you, one guarded click at a time.

> **Unofficial fan project.** Not affiliated with or endorsed by the game's developer or publisher. Automating input may go against the game's Terms of Service. Use it at your own risk, on your own account.

## Why I built this

Girls' Frontline 2 has been out on the global server since December 2024, and since then it has added layer after layer of account progression: attachments with random stat rolls, Neural Helix keys, Growth Data, Fire Control presets and more. For a newer player it's hard to know what to upgrade first and what to save for later, and the actual upgrading is hours of the same menu clicks. This app puts all of that in one place. It shows what each team needs, ranks what to work on first, and can do the repetitive clicking for you.

## What it does

| Area | What the app does |
|---|---|
| **Calibration** | Runs the game's Batch Calibration on the open attachment, reads every roll, keeps only real improvements and stops at a target total or a per-stat cap. Spending limits come from `settings.ini`. Extreme Calibration is supported too. |
| **Storeroom scan** | Pages through Storeroom > Weapon Attachments and saves every locked piece (name, slot, set, stats, base levels, calibration) to SQLite. Scans can be paused and continued; "Scan new only" and "Quick re-scan" refresh just what changed. |
| **Keys** | Scans your Neural Helix keys, shows which ones each doll should run, and can evolve Universal Keys. |
| **Planner** | Builds kits for up to six dolls per formation: best set for each doll, no piece or weapon used twice in one team, an upgrade queue in priority order. |
| **Growth Data** | Imports an inventory from GrowthDataScanner and picks each doll's best six pieces. |
| **Team setup in game** | Sets a whole preset in the game: dolls in slot order, weapons, attachments, Fixed Keys, Growth Data and Fire Control (auto-battle) share codes. It can also run as a read-only check that only reports what differs. |

## Screenshots

**Planner:** one team's six slots, each doll's kit, and the pieces picked for the selected doll.

![Planner tab](docs/screenshots/planner.png)

**Upgrade queue:** what is left to do for each doll, in the order the app will do it.

![Upgrade queue tab](docs/screenshots/upgrade-queue.png)

**Attachments:** pieces the app has calibrated, and the full Storeroom scan with filters.

![Attachments tab](docs/screenshots/attachments.png)

**Keys:** the Neural Helix key scan, filtered to one doll.

![Keys tab](docs/screenshots/keys.png)

## How it works (short version)

* **Seeing:** the app takes a screenshot of the game window ([mss](https://github.com/BoboTiG/python-mss)), works out which screen is open by reading a few text spots with [EasyOCR](https://github.com/JaidedAI/EasyOCR), and reads values from fixed regions of a 1920x1080 client. Colors (orange = calibrated, the selection frame, badges) are checked with OpenCV.
* **Clicking:** every click goes through one controller (`control.py`). Each screen has a list of named targets the app may press, and a click is refused unless the screen it expects is the one open. A deny list keeps the mouse away from controls the app must never touch: Dismantle and Craft tabs, lock toggles, single-roll Calibrate, the fodder grid, Synchronize, Reset Plan, and similar.
* **Stopping:** F12, moving the mouse yourself, pushing it into a screen corner, or the game losing focus stops a run before the next click. Supervised modes wait for F9 before each commit.
* **Logging:** each run gets a folder under `runs/` with a step log and screenshots, so you can see exactly what it saw and did.

## Requirements: your PC must match this

The app reads fixed screen positions, so these are not optional:

| Must match | Why / how to fix it |
|---|---|
| **Windows 10 or 11** | Uses Win32 calls for window focus, mouse input and DPI. |
| **GFL2 PC client, global (English) server** | All the screen text the app looks for is English. Other languages won't be recognized. |
| **Game in windowed mode at exactly 1920 x 1080** | Every coordinate in `gfl2attach/layout.py` is for a 1920x1080 client area. Other sizes will misread or misclick. Leave the in-game UI scale at its default. |
| **Game window fully visible** | The app screenshots the game window, so nothing may sit on top of it. A second monitor for the app window is the easy way. |
| **Same privilege level** | If the game runs as administrator, start the app as administrator too, or Windows silently drops its clicks. The Run tab's "Check setup" tells you. |
| **Python 3.12, 64-bit, with tkinter** | 3.11 and 3.13 also work. In the installer check "Add python.exe to PATH" and "tcl/tk and IDLE". |
| **About 2 GB free disk** | PyTorch (pulled in by EasyOCR) plus about 100 MB of OCR models downloaded on the first start. A CUDA GPU speeds reading up but isn't needed. |

Settings to check in `settings.ini` before your first run. The app creates this file on its first start with the defaults shown in `settings.example.ini`, and git ignores it, so your values never clash with updates:

* `[game] window_title = EXILIUM` and `exe_name = gf2_exilium.exe`: the window and process the app attaches to. Change them if your client's differ.
* `[game] move_method`: `setcursorpos` works for most setups. Try `sendinput` if the game ignores the app's mouse moves.
* `[keys]`: stop = F12, go = F9, pause = F10. F12 is also Steam's screenshot key; pick another if that clashes.
* `[budget]`: **all zero on purpose.** Calibration refuses to start until `session_gold_limit` and `session_roll_limit` are above 0. Set the floors too if you want a safety margin (see the comments at the top of the file).
* `[rules]`: the stop totals and stat caps. The defaults follow a common "end-game carry" target (460% for three-stat pieces, 580% for muzzles).

## Install

1. Install Python 3.12 (64-bit) from [python.org](https://www.python.org/downloads/), checking **Add python.exe to PATH** and **tcl/tk and IDLE**.
2. Download this repository (Code > Download ZIP, or `git clone`) to a folder with a short path, for example `C:\gfl2-account-optimizer`.
3. Double-click **`setup.bat`**. It creates a private Python environment in `.venv` and installs the packages in `requirements.txt`. This takes a few minutes.
4. Copy `gfl2attach\data\roster.example.json` to `data\roster.json` and edit it to list your own dolls, weapons and teams (see [the user guide](docs/USER_GUIDE.md#2-tell-the-app-what-you-own)). Without it the app uses the example team.
5. Start the game, set it to windowed 1920x1080, then double-click **`start.bat`**. The first start creates `settings.ini` and downloads the OCR models, so it can take a minute.
6. Close the app, set the `[budget]` values in `settings.ini` for your account (see above), and start it again.

New to the app? Follow **[docs/USER_GUIDE.md](docs/USER_GUIDE.md)**: it walks through the first run step by step, from "Check setup" to a first supervised calibration.

## Command line

`start.bat` opens the window. The same runs work from a terminal:

```
.venv\Scripts\python.exe -m gfl2attach check          # find the game, read the screen, no clicks
.venv\Scripts\python.exe -m gfl2attach watch          # read along while you play, no clicks
.venv\Scripts\python.exe -m gfl2attach click-test     # open the Batch popup and cancel it
.venv\Scripts\python.exe -m gfl2attach calibrate --ask 2 --batches 1
.venv\Scripts\python.exe -m gfl2attach scan --limit 18
```

## Project layout

```
gfl2attach/          the app (see docs/DEVELOPMENT.md for a module map)
  data/              game data shipped with the app: dolls, key picks, Fire Control codes, example roster
  data/growth/       Growth Data tables from GrowthDataOptimizer (MIT)
  assets/            the Batch button template; optional doll portraits
tests/               pytest suite; tests that need recorded game frames skip themselves
tools/               small helper scripts (frame reader, dolls.json builder)
data/                your own files, created on first run (database, planner.json, roster.json); not in git
runs/                one folder per run with the step log and screenshots; not in git
```

## Tests

```
.venv\Scripts\python.exe -m pip install pytest
.venv\Scripts\python.exe -m pytest -q
```

The planner, engine, parser and flow tests run anywhere (no game needed). Tests that replay recorded game frames skip themselves, because the recordings are not part of the repository.

## Credits

* Growth Data tables and the inventory format: [GrowthDataOptimizer](https://github.com/aayu3/GrowthDataOptimizer) and [GrowthDataScanner](https://github.com/aayu3/GrowthDataScanner) by Aaron Yu, MIT license (copy in `gfl2attach/data/growth/LICENSE`).
* Fire Control rotations in the example team follow the community GFL2 EN Gunsmoke Frontline doll sheet.
* Key and set recommendations draw on community guides and the community doll compilation sheet.

## License

MIT, see [LICENSE](LICENSE). Game names and terms belong to their owners; no game art is shipped with the app.
