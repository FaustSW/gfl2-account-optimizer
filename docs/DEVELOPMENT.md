# Development notes

How the code is put together, for anyone who wants to read it, fix a screen after a game update, or add a feature.

## The core loop

Every run, from a read-only scan to a full preset setup, is the same loop:

1. **Grab** a screenshot of the game's client area (`desktop.py`, `winapi.py`).
2. **Identify** the screen by reading a few fixed text spots (`screens.py`). If the screen isn't the one the run expects, the run stops.
3. **Read** the values it needs from fixed regions (`readers.py`, `storeroom.py`, `keys.py`), with OCR (`ocr.py`) for text and color checks for state (`vision.py`). Each reader returns a list of problems next to its values; a non-empty list stops the run instead of guessing.
4. **Decide** with pure functions that know nothing about screens (`engine.py`, `planner.py`, `keyplan.py`, `growth.py`).
5. **Click** through the controller (`control.py`), which checks the stop conditions, confirms the expected screen, refuses any target on that screen's deny list, moves, clicks, parks the mouse in an empty spot and waits for the screen to settle.
6. **Log** the step with a screenshot (`steplog.py`).

The split between reading, deciding and clicking is what makes most of the logic testable without the game.

## Code map

| Module | Role |
|---|---|
| `__main__.py` | Entry point: window by default, or the `check`, `watch`, `click-test`, `calibrate`, `scan` commands. |
| `gui.py`, `theme.py` | The main window, Run/Log/Attachments/Keys tabs, dark ttk theme and doll avatars. |
| `plannergui.py`, `growthgui.py` | Planner, Upgrade queue and Growth Data tabs. |
| `settings.py` | `settings.ini` loading and defaults. |
| `layout.py` | Every coordinate and region, for a 1920x1080 client. |
| `screens.py` | Screen identification probes. |
| `control.py` | Guarded clicks: allowed targets per screen, deny lists, stop watchdog (hotkey, corners, mouse taken, focus lost). |
| `readers.py`, `storeroom.py`, `keys.py`, `textparse.py` | Turning screenshots into values; `textparse.py` is pure text and fully unit-tested. |
| `stats.py` | Stat names, base levels, roll odds, the game's rounding of shown values. |
| `engine.py` | Calibration rules: which roll to keep, when a piece is finished, budget checks. |
| `runner.py` | The runs themselves, wiring the pieces above together. |
| `extreme.py` | Extreme Calibration. |
| `scan.py`, `rescan.py` | Storeroom attachment scan (pause/continue, scroll measurement) and the quick re-scan of calibrated pieces. |
| `filterfind.py`, `find.py` | Finding one planned piece through the game's Storeroom filter and opening it for calibration. |
| `keyscan.py`, `keyplan.py`, `keyevolve.py` | Key scan, key plan, key evolution. |
| `catalog.py` | Storeroom item catalog scan. |
| `planner.py`, `attfilter.py` | Kit planning and the Attachments tab filter. |
| `growth.py` | Growth Data import and best-six search. |
| `formation.py`, `formgear.py`, `formkeys.py`, `formgrowth.py`, `formapc.py` | Setting up a game preset: dolls, weapon and attachments, keys, Growth Data, Fire Control. |
| `db.py` | SQLite schema and queries: scans, pieces, batches, rolls, keys, Growth Data imports. |

## Data files

* `gfl2attach/data/dolls.json`: doll names, elements, classes, weapon types, signature weapons and stat wishes. Built with `tools/build_dolls_json.py` from a community-compiled reference workbook (not included).
* `gfl2attach/data/key_picks.json`, `fixed_key_picks.json`, `expansion_keys_global.json`, `apc_presets.json`: game knowledge the planner and the preset run use. Plain JSON; edit freely.
* `gfl2attach/data/roster.example.json`: the example account. The user's own copy lives in `data/roster.json`, outside the package.
* `gfl2attach/data/growth/`: tables from GrowthDataOptimizer (MIT), unchanged.

## How the Storeroom scan stays in step

The Storeroom list scrolls smoothly and the wheel step isn't fixed, so the scan never trusts a scroll amount. After each scroll it measures the actual move by matching the old and new screenshots, snaps to the detected row tops, and checks that the last tile it read (still highlighted by the game's orange frame) moved by exactly that amount. Any disagreement stops the scan rather than risk reading a row twice or skipping one. Pausing and continuing re-reads one known tile per saved row before carrying old results over.

## Calibration rules

`engine.py` holds them as pure functions. A roll is kept only if every stat on it is at 100% or more of its range and the total beats the kept roll. A piece is finished at the stop total (`[rules]` in `settings.ini`) or when it reaches the cap on rolls. Pieces with stats the doll doesn't use, and support dolls' pieces, use lower targets. Budget checks run before every batch.

## Mapping a screen after a game update

1. Record the screen in windowed 1920x1080 (OBS window capture works) and export frames.
2. `python tools/classify_frames.py <folder>` shows which frames the app already recognizes.
3. Measure the new regions and put them in `layout.py`; add or adjust the probe in `screens.py`.
4. `python tools/read_frame.py <frame.png> ...` identifies each frame's screen and prints what the reader for that screen reads (calibration, Batch popup, results, Storeroom panel).
5. Add a test that reads the frame, then run the flow with **Check only** or the most supervised mode first.

## Tests

```
python -m pytest -q
```

* Pure logic (engine, planner, text parsing, filters, rescan alignment) runs anywhere.
* Flow tests run the real runners against simulated screens (`tests/simdesk.py`, `storesim.py`, `filtersim.py`, `findsim.py`).
* Tests marked as needing recorded frames look for a `test-frames/` folder (or the `GFL2_FRAMES` environment variable) and skip when it isn't there. The recordings are of a personal account and are not published.
