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
| Ctrl+Alt+V (in game) | screen read: check the hovered item without copying it, and save what you wear (see below) |
| Ctrl+Alt+L | lock: clicks go through the overlay to the game (press again to unlock) |
| Ctrl + / Ctrl − / Ctrl 0 | bigger / smaller / default text (overlay focused) |

Right-click the overlay or press **⋯** for everything else (builds, acts, equip into a specific
slot, text size, opacity, auto-collapse, move to a corner, updates).

The first line of every item check answers the question: **▲ UPGRADE**, **▼ DOWNGRADE**,
**● MIXED** or **● SIDEGRADE** against the item you saved as equipped (F7), with weapon DPS
before → after, e.g. `▼ DOWNGRADE · DPS 44.3 → 24.0 (-20.3, -46%)`. The collapsed bar shows the
same line. For other gear only the stats your guide asks for in that slot are compared, and each
one is listed under the verdict: **▲** better, **▼** worse.
- **MIXED**: better on some of the guide's stats and worse on others. The overlay can't work out
  spell DPS, so the game's skill panel decides.
- **Not in the guide**: damage stats the guide doesn't list (extra damage, more / increased damage,
  crit, skill levels, the granted skill's level) are shown under the verdict too.
- Hovering the item you already wear lists its stats instead of comparing it with itself.
- Stats match even when text recognition garbles a letter, an accent or a space;
  "more" damage counts toward an "increased" target.

The panel shows the full report by default. **Less** shows only the verdict and the ▲ / ▼
stats; **Details** brings the rest back.

## Screen read (Ctrl+Alt+V)
Hover an item and press **Ctrl+Alt+V**. The overlay reads the tooltip off the screen once, with
Windows' built-in text recognition, and compares the item like a copied one. It also keeps your
saved gear up to date without F7:
- **Hold Shift** while you press it: the game shows your worn item next to the hovered one, and
  the overlay saves that worn item.
- **Hover something you wear** (its tooltip says *Equipped*): the overlay saves it.

**Rings:** a worn ring's tooltip doesn't say which hand. Hold Shift over any ring in your bags:
the game shows both worn rings (top = left, bottom = right) and the overlay saves both.
A new ring is then checked against both: one verdict per hand, plus a line saying which one it beats.
A tooltip that says *Equipped* is never taken as the new item, wherever the mouse is (controller).
**Flasks:** hover the flask you wear. Life or mana is worked out from the tooltip.
**Uniques:** a class line with a word in front ("Ezomyte Boots") is read; flavour text is skipped.
**Inspect mode / controller:** the Equip and Sell Item buttons count as an open panel.

Value ranges (inspect mode, and the controller's compare view) make text recognition drop some
numbers; the overlay re-reads those lines closer up. The game's highlight frame around a keyword
can hide a whole line; the overlay reads inside the frame. A tooltip over a busy background is
looked at again, enlarged. An item whose numbers still can't be read isn't saved, so wrong stats
never get stored, and the line is written to `overlay.log`.

The screen is read only when you press the key, never on a timer. GGG's third-party policy says
reading the screen "may only be performed once per manual key press". Nothing is sent to the game.

## Auto read (optional, breaks GGG's rule)
`src/personal_autoread.py` reads tooltips automatically, without a key press, while the game is
in front. **This breaks GGG's "once per manual key press" rule; your account is the one at risk.**
It's off by default. Switch it on in the ⋯ menu: **👁 Auto read**. It warns once before it
starts. Ctrl+Alt+V does the same within the rules.

- It only acts while one of your panels is open (Inventory, a vendor's Buy or Sell, Stash), so
  items on the ground are ignored.
- A new item opens the check for a few seconds (`auto_peek_secs`, 5 by default), then it folds
  back to the bar.
- Lines it has re-read are remembered while the same tooltip stays on screen, so it stays quick.

## Controller (one button to check an item)
The overlay never reads your controller and never sends keys to the game. Instead, let Steam
press **Ctrl+Alt+C** for you when you press a controller button:

1. In Steam: **Library → Path of Exile 2 → ⚙ → Controller settings** (or Shift+Tab in game →
   Controller layout) and open **Edit layout**.
2. Pick a button the game doesn't use, such as a back paddle or a stick click. If every button is
   used, give one a second job: open that button's **⚙ → Add activator → Long press**.
3. Set its command to **Keyboard → C**. Then use **⚙ → Add extra command** twice and add
   **Left Ctrl** and **Left Alt**, so that one press sends Ctrl+Alt+C.
4. Hover an item and press the button. The overlay opens with the verdict line first, then folds
   back to the bar after the auto-collapse time (⋯ → Appearance).

Do the same with **Ctrl+Alt+V** (screen read) or **Ctrl+Alt+L** (lock) if you want buttons for those.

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
