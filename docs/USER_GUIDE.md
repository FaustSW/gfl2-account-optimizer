# User guide

This guide assumes you have never used the app. It starts with what the app is for, then walks through a first session, then covers each tab. If you haven't installed it yet, do the steps in the [README](../README.md#install) first.

## 0. What the app is for

GFL2 has a lot of slow, repetitive menu work: rerolling attachments with Batch Calibration and deciding which roll to keep, working out which of hundreds of attachments belongs on which doll, evolving keys, and rebuilding team presets after every change. The app does this work for you by looking at the game window and clicking the same buttons you would.

It works in three layers, and you can stop at any layer:

1. **Read only.** Scan your attachments and keys into a local database, and look at them in tables. Nothing in the game changes.
2. **Plan.** Tell the app which dolls and teams you use. It works out each doll's kit and an upgrade queue. Still nothing in the game changes.
3. **Act.** Let the app calibrate pieces, evolve keys and set up presets in the game, either asking you before each step (supervised) or on its own (hands-free).

Everything the app knows about you lives in two places: the `data\` folder next to `start.bat` (your database and plans) and `runs\` (a log folder per run). Delete them and the app is back to new.

## 1. Before every session

* Start the game, windowed at 1920 x 1080, and put the app window where it doesn't cover the game.
* If you started the game as administrator, start the app as administrator too.
* Know how to stop a run (these always work):
  * **F12**, even while the game has focus;
  * push the mouse into any **corner of the main screen**;
  * **move the mouse yourself**: the run stops before its next click;
  * the **Stop** button in the app.

  After a stop the game is left exactly where it was, so you can finish by hand. Scans **pause** instead of stopping (F10, the Pause button, or taking the mouse), and F9 or Go carries on.

## 2. Tell the app what you own

The planner needs your roster. Copy `gfl2attach\data\roster.example.json` to `data\roster.json` (create the `data` folder if it isn't there yet) and edit it:

```json
{
 "dolls":   { "Klukai": "V2R1", "OTs-14": "V0R1" },
 "weapons": { "Skylla": 1, "Capitoline": 1 },
 "investment": ["OTs-14", "Klukai"],
 "formations": [
  {"name": "Corrosion", "rank": 1, "content": "bossing", "slots": [
   ["Nemesis: Gnosis", "Sybil"], ["Basti", null], ["Lind", null],
   ["OTs-14", "Capitoline"], ["Klukai", "Skylla"], [null, null]]}
 ],
 "groups": {}
}
```

* **dolls**: every doll you own and her level as `V<n>R<n>` (Vertebrae and weapon refinement). Names must be spelled as in `gfl2attach\data\dolls.json`.
* **weapons**: every weapon you own and how many copies. Two copies let two teams that fight together both use it.
* **investment**: the dolls that get calibration upgrades, most important first. Dolls not on this list still get a kit, just no upgrades.
* **formations**: your teams. Each slot is `[doll, weapon]`; `null` as the weapon lets the planner pick the best one you own. Slot order is the order the dolls act in auto-battle. Slot 6 is meant for a sustain doll and may stay empty. `content` is `bossing` or `general` and decides which Fixed Keys are used.
* **groups**: teams you field at the same time (Frontier Conquest, Gunsmoke and similar), so the planner doesn't give one piece to two of them. You can also set this later in the app with **Fielded together...**.

The roster only seeds the app. Once you change teams inside the Planner tab, your edits are saved to `data\planner.json` and win over the roster. **Reset formations** in the Planner goes back to the roster.

The example roster is a Corrosion team at V0R1 (Nemesis: Gnosis, Basti, Lind, OTs-14, Klukai) with their signature weapons, Fixed Keys and Fire Control codes filled in. It's a good way to see every tab with real data before you put in your own.

## 3. First run, step by step

Do these in order the first time. Each step only uses what the step before it proved works.

### Step 1: Check setup (no clicks)

On the **Run** tab press **Check setup (no clicks)**. The app finds the game window, checks its size, takes one screenshot and says which screen it thinks is open. Fix anything it reports before going on: wrong size, window covered, or "start the app as administrator".

### Step 2: Watch (no clicks)

Press **1. Watch (play normally, no clicks)** and use the game normally for a minute: open the Storeroom, click a few attachments, open a calibration screen. The Log tab shows what the app reads. Check that names and stat values look right. Press F12 to stop.

### Step 3: Click test

Open any attachment's calibration screen in the game, then press **2. Click test (Batch popup -> Cancel)**. The app opens the Batch Calibration popup, nudges the batch count and presses Cancel. It spends nothing. If this works, clicks are reaching the game.

### Step 4: Scan your attachments

1. In the game open **Storeroom > Weapon Attachments**.
2. Set the filter to **Locked** only and the sort to **Acquisition Order**. The app reads locked pieces only, so lock everything you want it to consider.
3. Press **Scan all**. The app clicks each tile and reads the details panel, about 0.6 seconds per piece. You can pause (F10) and carry on later; if you close the app, starting the scan again offers to continue where it stopped.

Later, use **Scan new only** after you get new pieces (it stops once it reaches pieces it already knows), and **Quick re-scan (calibrated)** after you calibrate something by hand.

Look at the result on the **Attachments** tab: filter by weapon, set, slot, calibrated or not, equipped, or a total % range.

### Step 5: Look at the plan

Open the **Planner** tab. You'll see your teams as buttons and six doll cards per team: weapon, the four attachment slots, keys and Growth Data. Click a card to see why each piece was picked. The **Upgrade queue** tab lists, per team, which pieces to calibrate next.

### Step 6: A first supervised calibration

1. Set `session_gold_limit` and `session_roll_limit` in `settings.ini` (press **Open settings.ini**), save the file and restart the app. Calibration refuses to start while they are 0.
2. In the game open the calibration screen of a piece you want to improve. Turn the orange chips off.
3. On the Run tab choose **Ask me before every Start and every Confirm/Restore**, set **Stop after** to 1, and press **Calibrate**.
4. The app shows what it's about to do and waits. Press **F9** (or Go) to let each step happen.

The app only uses Batch Calibration with 3 rolls per batch. After each batch it reads the three results and keeps the best one only if every stat on it is at 100% or more and the total beats what the piece already has. It stops when the piece reaches the stop total (460% for set pieces, 580% for muzzles by default), when a stat reaches its cap, or when the budget would be passed.

When you trust it, switch to **Ask me before every Confirm/Restore**, and later to **Hands-free**.

## 4. The tabs

### Run

| Control | What it does |
|---|---|
| Check setup | One screenshot, reports problems, no clicks. |
| Watch | Reads along while you play. No clicks. |
| Click test | Opens and cancels the Batch popup. Spends nothing. |
| Calibrate | Calibrates the piece open on the calibration screen. **Stop after** limits the number of batches (0 = until the piece is done). |
| Supervision | Hands-free; ask before every Confirm/Restore; ask before every Start and every Confirm/Restore. The same choice is used by every run that clicks (formation setup, key evolution). |
| Scan all / Scan new only / Quick re-scan | Attachment scans, see step 4. |
| Scan keys | Reads Storeroom > Keys (sort by Rarity) for the Keys tab. You can scan one key section and merge it into the last scan. |
| Scan catalog | Reads the Storeroom's item tabs (materials, crystals, conductors and so on) into a report, `data\storeroom_catalog.md`. Open any Storeroom tab first. |
| Compact DB | Keeps your latest scans and all calibration history, removes older scan copies and shrinks the database file. |
| Save stops | Saves the stop totals you typed on the tab to `settings.ini`. |
| Weapons: 5★ Gold only | Limits the planner's weapon picks to 5-star weapons. |

### Log

Every step of the current run in plain words. **Milestones only** hides the individual clicks. **Open this run's log folder** shows the screenshots the app took.

### Attachments

Your latest scan as a table. Click a heading to sort. The Plan column shows what the planner wants with a piece (calibrate next, Extreme next, in a kit, no kit).

### Keys

Your latest key scan: every Universal Key with its stats, evolved values and which doll has it. Rows marked ⚠ can be evolved further; double-click one to evolve it.

### Planner

* **Teams** on the left: pick, add, duplicate, rename, rank and delete formations. **Content mode** switches a team between bossing and general Fixed Keys.
* **Change the selected slot**: choose a doll and weapon for a card. **Auto weapons** fills empty weapon slots with the best weapon you own.
* The kit area on the right has four sub-tabs:
  * **Attachments**: the doll's kit. **Use this set** forces a set; **Let the planner pick** undoes that. **Use this piece for her** pins a piece to her, and the pin survives new scans.
  * **Keys**: her Fixed Keys, Expansion Key, Affinity Key and the Universal Keys picked for her. **Set Fixed Keys...** overrides the defaults.
  * **Growth Data**: her best six pieces from your imported inventory.
  * **Fire Control**: her auto-battle share code (APC). Codes come from `gfl2attach\data\apc_presets.json`; **Set / Paste APC code...** overrides one for a team.
* **Upgrade list...** edits the investment order. **Fielded together...** edits the groups of teams used at the same time.

#### Set up in game

**Set up in game...** builds the selected team in one of the game's presets. Start with the game on the **Formation** screen (any preset). In the dialog:

1. Choose the **Game Preset #**. It is saved with the team.
2. **Apply & Save** changes the preset; **Check only (read-only)** reads the preset and lists what differs, without changing anything.
3. Check the parts to sync: Dolls, Weapons, Attachments, Keys, Growth Data, Fire Control. The shortcut buttons pick one part (for example "APC only").
4. Check which dolls to update. The table below shows the planned loadout for each.
5. Press **Start in game**.

What each part does:

* **Dolls**: moves to the preset number, opens Select Dolls and taps the dolls in slot order, then closes the Refitting Room popup with X. It never presses Synchronize and never renames a preset.
* **Weapons and attachments**: opens each doll's editor, equips the planned weapon, then for each slot filters the list and mounts the exact planned piece. When the game asks to take a piece from a teammate in the same preset, the app confirms; when identical copies exist, it prefers one nobody wears over one worn in another team.
* **Keys**: fills her Neural Helix with the planned keys. Keys already on her stay; it never presses Remove.
* **Growth Data**: equips her six planned pieces.
* **Fire Control**: pastes her share code, then re-picks any skill row the game marks red (the code was made at a different skill level).
* Finally **Save Preset**.

**Update this doll...** does the same for one doll. **Sync all...** runs several teams in a row, using each team's saved preset number.

Run a new part with **Check only** first, then supervised, then hands-free.

### Upgrade queue

The work left on your teams, team by team. Rows:

* **Q n**: calibrate this piece. Select rows and press **Calibrate selected**: the app finds each piece in the Storeroom with the game's filter and calibrates it, in queue order.
* **E n**: Extreme Calibration candidates, once a carry's whole kit is finished. **Mark Extreme done** checks them off.
* **K**: keys worth evolving. **Evolve team keys** runs them; **Key reserves...** sets what the key run must never spend below.
* A check mark means done.

### Growth Data

1. Press **Get the scanner** and download GrowthDataScanner from its releases page (a separate tool by another author).
2. Run it; it reads your Growth Data and writes `inventory.json`.
3. Press **Import inventory.json...** and pick that file.

The tab then shows each team doll's best six pieces and the points they give.

## 5. Files you may want to edit

| File | What's in it |
|---|---|
| `settings.ini` | Stop totals, caps, budget, game window name, hotkeys, timing, logging. Read the comments at the top. |
| `data\roster.json` | Your dolls, weapons, investment order and starting teams (copied from the example). |
| `gfl2attach\data\key_picks.json` | Which Universal Skill Keys each doll wants, best first. |
| `gfl2attach\data\fixed_key_picks.json` | Each doll's three Fixed Keys for bossing and general content. |
| `gfl2attach\data\apc_presets.json` | Default Fire Control share codes per doll. |
| `gfl2attach\data\expansion_keys_global.json` | Which dolls have an Expansion Key on the global server. |

`data\planner.json`, `data\attachments.sqlite` and the files in `runs\` are written by the app; you don't need to touch them.

## 6. Troubleshooting

* **"The game isn't the active window"**: another window took focus. Click the game and press F9 or start again.
* **Clicks do nothing**: start the app as administrator, or set `move_method = sendinput` in `settings.ini`.
* **Wrong or garbled readings**: check the window is exactly 1920 x 1080 and the in-game language is English. Look at the screenshots in the run's log folder to see what the app saw.
* **A run stops with "unknown screen"**: a popup the app doesn't know appeared (event notice, daily login). Close it by hand and start again.
* **Calibrate refuses to start**: set the session limits in `settings.ini` and restart the app.
* **Fire Control dropdown**: dolls with five or more skills may need the skill row scrolled by hand if the code's skill is below the visible part of the list.
