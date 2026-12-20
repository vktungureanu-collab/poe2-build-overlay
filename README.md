# PoE2 Build Overlay

A small always-on-top overlay for **Path of Exile 2** that checks every item you copy
(hover + **Ctrl+Alt+C**) against the gear targets of a **Mobalytics** build guide, for the
act you're in, and against the item you have equipped in that slot.

- Every slot: weapon **Set 1 / Set 2** (main and off hand), helmet, body, gloves, boots,
  amulet, belt, both rings, flasks, charms
- Per-act targets (Starter → Act 1…6 → Early Endgame), picked automatically from the game's
  `Client.txt` log
- Weapon DPS (physical / elemental / lightning), upgrade / downgrade verdicts
- Build check (F10): overall guide fit, slots ranked by how much upgrading them helps, stats
  furthest from target across the whole build; every copied item shows its build-fit impact
- Builds pulled from Mobalytics: paste a build link, or just click **Download Build File** on
  the guide and the app imports it from your Downloads folder
- Updates itself from this repo's Releases

It only reads the clipboard text the game creates and the game's log file. It never reads game
memory or sends input to the game.

## Install
Download **PoE2BuildOverlay-Setup.exe** from [Releases](../../releases/latest) and run it.
Windows may say *"Windows protected your PC"* because the installer isn't code-signed:
click **More info → Run anyway**. Run PoE2 in **Windowed Fullscreen**.

## Keys
| Key | Action |
|---|---|
| Ctrl+Alt+C (in game) | copy the hovered item → overlay checks it |
| F6 | show / hide |
| F7 | save the copied item as equipped |
| F8 | next act manually |
| F9 | collapse / expand |
| F10 | build check: which slots and stats are furthest from the guide, and what to upgrade next |

Right-click the overlay for everything else (builds, acts, equip into a specific slot, updates).

## Adding builds
- **Right-click → Add build from Mobalytics link…** and paste the guide URL. The app opens it in
  Edge in the background and presses *Download Build File* itself (experimental). If that
  fails it opens the page in your browser; click the button and the files are imported from
  Downloads automatically.
- Or **Build → Import .build / .zip files…**
- Builds live in `%APPDATA%\PoE2BuildOverlay\builds\<guide>\`. An optional `overrides.json`
  there sets stricter targets. Overrides for known guides ship in `overrides/<guide-slug>.json`
  and apply automatically (e.g. imortilize's Stormlord Duelist Early Endgame trade minimums).
- No guide content is bundled: you import the guides you follow.

## Development
```
pip install -r requirements.txt
python src/app.py                 # run
python tests/test_app.py          # tests
python src/app.py --test tests/data/sword.txt "Act 1"
```
Release: bump `src/version.py` and push to `main`. GitHub Actions builds the installer and, if
that version has no release yet, publishes `vX.Y.Z`; installed apps pick it up on next start.
