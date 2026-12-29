"""Item parsing, .build loading and evaluation. No GUI, no Windows APIs."""
import glob
import json
import os
import difflib
import re
import unicodedata
import shutil
import sys

APP_NAME = "PoE2BuildOverlay"


def _data_dir():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, APP_NAME)
    return os.path.join(os.path.expanduser("~"), ".poe2-build-overlay")


def resource_dir():
    """Folder holding bundled read-only files (PyInstaller unpack dir or repo root)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


DATA_DIR = os.environ.get("POE2_OVERLAY_DATA") or _data_dir()
BUILDS_DIR = os.path.join(DATA_DIR, "builds")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
EQUIPPED_PATH = os.path.join(DATA_DIR, "equipped.json")
LOG_PATH = os.path.join(DATA_DIR, "overlay.log")

DEFAULT_SETTINGS = {
    "build": None,
    "variant": None,
    "hotkey_toggle": "F6",
    "hotkey_equip": "F7",
    "hotkey_next_variant": "F8",
    "hotkey_collapse": "F9",
    "hotkey_overview": "F10",
    "hotkey_lock": "Ctrl+Alt+L",
    "click_through": False,
    "hotkey_read": "Ctrl+Alt+V",
    "auto_collapse_secs": 10,
    "auto_peek_secs": 5,          # auto read: how long a new check stays open
    "show_details": True,         # the full report; Less shows only verdicts and ▲ / ▼ stats
    "collapsed": False,
    "auto_show_on_copy": True,
    "opacity": 0.95,
    "x": 0,
    "y": 0,
    "width": 360,
    "font_size": 9,
    "high_contrast": False,
    "auto_act": True,
    "auto_act_forward_only": True,
    "client_log_path": "",
    "watch_downloads": True,
    "check_updates": True,
    "skipped_version": "",
}

TOTAL_RES = "total_ele_res"
SEPARATOR = "--------"


def ensure_data_dir():
    """Create the user data folder."""
    os.makedirs(BUILDS_DIR, exist_ok=True)


def guide_slug(link):
    return (link or "").split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1].lower()


def find_overrides(folder, link):
    """overrides.json in the build folder wins; else a bundled one matching the guide link."""
    own = os.path.join(folder, "overrides.json")
    if os.path.exists(own):
        return own
    slug = guide_slug(link)
    bundled = os.path.join(resource_dir(), "overrides", slug + ".json") if slug else ""
    return bundled if bundled and os.path.exists(bundled) else None

# --------------------------------------------------------------------------- #
#  Slots
# --------------------------------------------------------------------------- #
SLOT_LABELS = {
    "Weapon1": "Set 1 · Main hand",
    "Offhand1": "Set 1 · Off hand",
    "Weapon2": "Set 2 · Main hand",
    "Offhand2": "Set 2 · Off hand",
    "Weapon3": "Set 3 · Main hand",
    "Offhand3": "Set 3 · Off hand",
    "Helm1": "Helmet",
    "BodyArmour1": "Body armour",
    "Gloves1": "Gloves",
    "Boots1": "Boots",
    "Amulet1": "Amulet",
    "Belt1": "Belt",
    "Ring1": "Left ring",
    "Ring2": "Right ring",
    "Flask1": "Flask",
    "Charm1": "Charm",
}

WEAPON_CLASSES = {
    "one hand swords", "two hand swords", "one hand maces", "two hand maces",
    "one hand axes", "two hand axes", "spears", "quarterstaves", "bows",
    "crossbows", "claws", "daggers", "flails", "sceptres", "wands", "staves",
    "traps", "talismans",
}
OFFHAND_ONLY = {"shields", "bucklers", "foci", "quivers"}
CLASS_SLOTS = {
    "helmets": ["Helm1"],
    "body armours": ["BodyArmour1"],
    "gloves": ["Gloves1"],
    "boots": ["Boots1"],
    "amulets": ["Amulet1"],
    "belts": ["Belt1"],
    "rings": ["Ring1", "Ring2"],
    "life flasks": ["Flask1"],
    "mana flasks": ["Flask1"],
    "charms": ["Charm1"],
}
WEAPON_SLOTS = ["Weapon1", "Offhand1", "Weapon2", "Offhand2", "Weapon3", "Offhand3"]
OFFHAND_SLOTS = ["Offhand1", "Offhand2", "Offhand3"]


def candidate_inventory_ids(item_class):
    c = (item_class or "").lower()
    if c in WEAPON_CLASSES:
        return WEAPON_SLOTS
    if c in OFFHAND_ONLY:
        return OFFHAND_SLOTS
    return CLASS_SLOTS.get(c, [])


# --------------------------------------------------------------------------- #
#  Stat normalisation (shared by .build requirements and copied items)
# --------------------------------------------------------------------------- #
_RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
_TAG = re.compile(r"\s*\((implicit|rune|enchant|crafted|desecrated|fractured|augmented|unscalable value)\)\s*$", re.I)
_NUM = re.compile(r"\d+(?:\.\d+)?")
_RES = re.compile(r"^\+?(-?\d+(?:\.\d+)?)% to (.+?) Resistances?$", re.I)
ELEMENTS = ("fire", "cold", "lightning")


def clean_line(line):
    line = line.strip()
    line = _RANGE.sub("", line)          # "Adds 7(6-9) to 16(11-16)" -> "Adds 7 to 16"
    while True:
        new = _TAG.sub("", line)
        if new == line:
            break
        line = new
    line = re.sub(r" to Attacks$", "", line)   # ring/glove "Adds x to y Physical Damage to Attacks"
    return line.strip()


def stat_key(line):
    """Returns (key, value) for a mod line. 'Adds X to Y' uses the average."""
    line = clean_line(line)
    nums = [float(n) for n in _NUM.findall(line)]
    key = _NUM.sub("#", line).lower()
    if not nums:
        return key, 1.0
    if key.startswith("adds # to #") and len(nums) >= 2:
        return key, (nums[0] + nums[1]) / 2.0
    return key, nums[0]


def ele_res_amount(line):
    """Elemental resistance this line contributes to the total (all ele res x3)."""
    m = _RES.match(clean_line(line))
    if not m:
        return 0.0
    val = float(m.group(1))
    what = m.group(2).lower()
    if "all elemental" in what:
        return val * 3
    return val * sum(1 for e in ELEMENTS if e in what)


def pretty_key(key):
    if key == TOTAL_RES:
        return "Total elemental resistance"
    s = key.replace("#", "X")
    return s[:1].upper() + s[1:]


# --------------------------------------------------------------------------- #
#  .build files
# --------------------------------------------------------------------------- #
def variant_sort_key(label):
    l = label.lower()
    if l.startswith("starter"):
        return (0, 0)
    m = re.match(r"act\s*(\d+)", l)
    if m:
        return (1, int(m.group(1)))
    if "endgame" in l:
        return (3, 0 if "early" in l else 1)
    return (2, 0)


def parse_requirements(mod_lines):
    reqs, total_res = [], 0.0
    for raw in mod_lines:
        line = re.sub(r"^\s*\d+\.\s*", "", raw).strip()
        if not line:
            continue
        res = ele_res_amount(line)
        if res:
            total_res += res
            continue
        key, val = stat_key(line)
        if key.startswith("adds # to #"):
            nums = [float(n) for n in _NUM.findall(clean_line(line))]
            val = nums[0] if nums else 1.0   # trade-site style: any roll counts at this stage
        reqs.append({"key": key, "min": val, "text": line})
    if total_res:
        reqs.append({"key": TOTAL_RES, "min": total_res,
                     "text": "+%g%% total elemental resistance" % total_res})
    return reqs


def _level_of(slot):
    li = slot.get("level_interval")
    if isinstance(li, list) and li and isinstance(li[0], (int, float)) and not isinstance(li[0], bool):
        return li[0]
    return 1


def _number(v):
    """float(v) for a usable override target, else None."""
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_build(folder):
    variants = []
    for path in glob.glob(os.path.join(folder, "*.build")):
        try:
            with open(path, encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("inventory_slots"), list):
            log_error("load_build", "skipped %s: not a build file" % os.path.basename(path))
            continue
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            name = os.path.splitext(os.path.basename(path))[0]
        label = name.split(" - ")[0].strip() or name
        slots = []
        for s in data["inventory_slots"]:
            if not isinstance(s, dict):
                continue
            inv = s.get("inventory_id")
            text = s.get("additional_text")
            if not isinstance(inv, str) or not inv:
                continue
            lines = (text if isinstance(text, str) else "").split("\n")
            base = lines[0].strip()
            slot_x = s.get("slot_x", 0) if isinstance(s.get("slot_x", 0), int) else 0
            slot_id = "%s:%s" % (inv, slot_x)
            lab = SLOT_LABELS.get(inv, inv)
            if inv == "Flask1":
                lab = "Life flask" if "life" in base.lower() else ("Mana flask" if "mana" in base.lower() else "Flask")
            if inv == "Charm1" and slot_x:
                lab = "Charm %d" % (slot_x + 1)
            slots.append({
                "id": slot_id, "inv": inv, "label": lab, "base": base,
                "level": _level_of(s),
                "reqs": parse_requirements(lines[1:]),
            })
        link = data.get("link") if isinstance(data.get("link"), str) else ""
        author = data.get("author") if isinstance(data.get("author"), str) else ""
        variants.append({"label": label, "name": name, "slots": slots,
                         "author": author, "link": link})
    variants.sort(key=lambda v: variant_sort_key(v["label"]))

    # optional stricter targets (e.g. Mobalytics trade-search minimums)
    ov_path = find_overrides(folder, next((v["link"] for v in variants if v.get("link")), ""))
    if ov_path:
        try:
            with open(ov_path, encoding="utf-8-sig") as fh:
                overrides = json.load(fh)
        except (OSError, ValueError):
            overrides = {}
        if not isinstance(overrides, dict):
            log_error("load_build", "ignored %s: not a JSON object" % ov_path)
            overrides = {}
        for v in variants:
            per_slot = overrides.get(v["label"], {})
            if not isinstance(per_slot, dict):
                continue
            for slot in v["slots"]:
                targets = per_slot.get(slot["inv"])
                if not isinstance(targets, dict):
                    continue
                for k, m in targets.items():
                    if k.startswith("_"):
                        continue
                    target = _number(m)
                    if target is None:
                        log_error("load_build", "ignored override %r = %r: not a number" % (k, m))
                        continue
                    key = k if k == TOTAL_RES else k.lower()
                    text = "%s  (target %g)" % (pretty_key(key), target)
                    for r in slot["reqs"]:
                        if r["key"] == key:
                            r["min"], r["text"] = target, text
                            break
                    else:
                        slot["reqs"].append({"key": key, "min": target, "text": text})
    return variants


def list_builds():
    ensure_data_dir()
    if not os.path.isdir(BUILDS_DIR):
        return []
    return sorted(d for d in os.listdir(BUILDS_DIR)
                  if os.path.isdir(os.path.join(BUILDS_DIR, d))
                  and glob.glob(os.path.join(BUILDS_DIR, d, "*.build")))


# --------------------------------------------------------------------------- #
#  Copied item parsing
# --------------------------------------------------------------------------- #
_PROP = re.compile(r"^[A-Z][A-Za-z' ]+: ")
_PAIR = re.compile(r"(\d+)-(\d+)(?:\s*\((fire|cold|lightning|chaos)\))?", re.I)
SKIP_LINES = {"corrupted", "fractured item", "unidentified", "mirrored", "sanctified",
              "split", "unmodifiable", "desecrated item"}


def parse_item(text):
    if not text:
        return None
    lines = [l.rstrip("\r") for l in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines or not lines[0].startswith("Item Class:"):
        return None
    item = {"class": lines[0].split(":", 1)[1].strip(), "rarity": "", "name": "", "base": "",
            "cannot_use": False, "phys": None, "ele": [], "chaos": None, "crit": None,
            "aps": None, "ilvl": None, "req_level": None, "stats": {}, "res": 0.0,
            "mods": [], "raw": text}
    names, i = [], 1
    while i < len(lines) and lines[i].strip() != SEPARATOR:
        l = lines[i].strip()
        if l.startswith("Rarity:"):
            item["rarity"] = l.split(":", 1)[1].strip()
        elif l.lower().startswith("you cannot use this item"):
            item["cannot_use"] = True
        elif l:
            names.append(l)
        i += 1
    if not names:
        # e.g. "You cannot use this item" puts the name block after a separator
        j = i + 1
        block = []
        while j < len(lines) and lines[j].strip() != SEPARATOR:
            block.append(lines[j].strip())
            j += 1
        if block and not any(_PROP.match(b) for b in block) and len(block) <= 3:
            names = [b for b in block if b]
            i = j
    if len(names) >= 2:
        item["name"], item["base"] = names[0], names[1]
    elif names:
        item["name"] = item["base"] = names[0]

    tier = None
    for raw in lines[i:]:
        l = raw.strip()
        if not l or l == SEPARATOR:
            tier = None
            continue
        if l.startswith("{"):
            m = re.search(r"Tier:\s*(\d+)", l)
            tier = int(m.group(1)) if m else None
            continue
        low = l.lower()
        if low.startswith("you cannot use this item"):
            item["cannot_use"] = True
            continue
        if low in SKIP_LINES:
            continue
        if _PROP.match(l):
            k, v = l.split(":", 1)
            k = k.strip().lower()
            if k == "physical damage":
                p = _PAIR.search(v)
                if p:
                    item["phys"] = (int(p.group(1)), int(p.group(2)))
            elif k in ("elemental damage", "fire damage", "cold damage", "lightning damage"):
                for p in _PAIR.finditer(v):
                    typ = (p.group(3) or k.split()[0]).lower()
                    item["ele"].append((typ, int(p.group(1)), int(p.group(2))))
            elif k == "chaos damage":
                p = _PAIR.search(v)
                if p:
                    item["chaos"] = (int(p.group(1)), int(p.group(2)))
            elif k == "critical hit chance":
                n = _NUM.search(v)
                item["crit"] = float(n.group()) if n else None
            elif k == "attacks per second":
                n = _NUM.search(v)
                item["aps"] = float(n.group()) if n else None
            elif k == "item level":
                n = _NUM.search(v)
                item["ilvl"] = int(float(n.group())) if n else None
            elif k == "requires":
                m = re.search(r"Level (\d+)", v)
                if m:
                    item["req_level"] = int(m.group(1))
            elif k == "grants skill":
                m = re.match(r"Level (\d+) (.+)", v.strip())
                if m:
                    item["granted"] = (int(m.group(1)), m.group(2).strip())
            elif k in ("armour", "evasion rating", "energy shield", "spirit"):
                n = _NUM.search(v)
                if n:
                    item["stats"]["__prop_" + k] = float(n.group())
            continue
        # a modifier line
        item["mods"].append((clean_line(l), tier))
        res = ele_res_amount(l)
        if res:
            item["res"] += res
        key, val = stat_key(l)
        item["stats"][key] = item["stats"].get(key, 0.0) + val
    item["stats"][TOTAL_RES] = item["res"]
    return item


def weapon_dps(item):
    if not item or not item.get("aps"):
        return None
    aps = item["aps"]
    phys = (sum(item["phys"]) / 2.0 * aps) if item["phys"] else 0.0
    light = sum((a + b) / 2.0 for t, a, b in item["ele"] if t == "lightning") * aps
    ele = sum((a + b) / 2.0 for _, a, b in item["ele"]) * aps
    chaos = (sum(item["chaos"]) / 2.0 * aps) if item["chaos"] else 0.0
    return {"phys": phys, "ele": ele, "light": light, "chaos": chaos, "total": phys + ele + chaos}


# --------------------------------------------------------------------------- #
#  Evaluation
# --------------------------------------------------------------------------- #
HEADLINE = [
    ("+# to maximum life", "Life"),
    (TOTAL_RES, "Ele res"),
    ("+#% to chaos resistance", "Chaos res"),
    ("+# to armour", "Armour"),
    ("#% increased movement speed", "Move speed"),
    ("+# to level of all melee skills", "Melee lvls"),
    ("#% increased attack speed", "Attack speed"),
]


def _loose(key):
    """A stat key as matched against the guide: spaces and accents don't count (OCR runs words
    together, "+# tolevelof all ...", "damagé") and "more" counts as "increased"."""
    key = unicodedata.normalize("NFKD", key)
    key = "".join(c for c in key if not unicodedata.combining(c))
    return re.sub(r"\bmore\b", "increased", key).replace(" ", "")


def _near(a, b):
    """Two loose keys that differ only by a letter or two OCR misread ("tolevevof")."""
    if a.count("#") != b.count("#") or a[:2] != b[:2] or min(len(a), len(b)) < 16:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.93


def item_value(item, key):
    stats = item["stats"]
    if key.startswith("__") or key == TOTAL_RES:
        return stats.get(key, 0.0)
    loose = item.get("_loose")
    if loose is None:
        loose = item["_loose"] = {}
        for k, v in stats.items():
            if not k.startswith("__") and k != TOTAL_RES:
                lk = _loose(k)
                loose[lk] = loose.get(lk, 0.0) + v
    want = _loose(key)
    if want in loose:
        return loose[want]
    return sum(v for lk, v in loose.items() if _near(lk, want))


def evaluate(item, slot):
    rows, met, frac = [], 0, 0.0
    for r in slot["reqs"]:
        have = item_value(item, r["key"])
        ok = have >= r["min"] - 1e-9 and have > 0
        met += ok
        frac += min(have / r["min"], 1.0) if r["min"] > 0 else (1.0 if have > 0 else 0.0)
        rows.append((r, have, ok))
    n = len(slot["reqs"])
    score = (frac / n * 100.0) if n else 100.0
    base_ok = bool(slot["base"]) and (
        item["base"].lower() == slot["base"].lower() or slot["base"].lower() in item["name"].lower())
    return {"rows": rows, "met": met, "n": n, "score": score, "base_ok": base_ok}


def fit_slots(item, variant):
    """All slots in this variant the item could go in, best first."""
    ids = candidate_inventory_ids(item["class"])
    slots = [s for s in variant["slots"] if s["inv"] in ids]
    if item["class"].lower() in ("life flasks", "mana flasks"):
        kind = "life" if "life" in item["class"].lower() else "mana"
        slots = [s for s in slots if kind in s["base"].lower()] or slots
    out = [(s, evaluate(item, s)) for s in slots]
    out.sort(key=lambda se: (se[1]["base_ok"], se[1]["met"], se[1]["score"]), reverse=True)
    return out


def verdict(new_eval, new_item, old_item, slot):
    if old_item is None:
        s = new_eval["score"]
        if s >= 99.5:
            return "Meets every guide target", "good"
        if s >= 60:
            return "Partial fit for this slot", "warn"
        return "Poor fit for this slot", "bad"
    old_eval = evaluate(old_item, slot)
    d_score = new_eval["score"] - old_eval["score"]
    nd, od = weapon_dps(new_item), weapon_dps(old_item)
    if nd and od and od["total"] > 0:
        d_dps = (nd["total"] - od["total"]) / od["total"] * 100.0
        if d_dps > 5 and d_score > -10:
            return "UPGRADE  (+%.0f%% DPS)" % d_dps, "good"
        if d_dps < -5 and d_score < 10:
            return "DOWNGRADE  (%.0f%% DPS)" % d_dps, "bad"
    better, worse = stat_changes(new_item, old_item, _build_keys(slot))
    if better and worse and abs(d_score) <= 10:          # a trade-off: the game's DPS decides
        return "MIXED  (guide fit %+.0f)" % d_score, "warn"
    if d_score > 3:
        return "UPGRADE  (guide fit +%.0f)" % d_score, "good"
    if d_score < -3:
        return "DOWNGRADE  (guide fit %.0f)" % d_score, "bad"
    return "SIDEGRADE  (about the same)", "warn"


_VERDICT_SYMBOL = {"good": "▲", "bad": "▼", "warn": "●"}


def _vs(item, slot, old, equip_key="F7"):
    """(verdict symbol and parts, tag) for item against old in slot."""
    ev = evaluate(item, slot)
    v, tag = verdict(ev, item, old, slot)
    nd = weapon_dps(item)
    od = weapon_dps(old) if old else None
    if old is None:
        parts = [v.split("  (")[0], "no equipped item to compare (%s saves one)" % equip_key]
        if nd:
            parts.append("DPS %.1f" % nd["total"])
    else:
        parts = [v.split()[0]]
        if nd and od:
            d = nd["total"] - od["total"]
            dps = "DPS %.1f → %.1f (%+.1f" % (od["total"], nd["total"], d)
            if od["total"] > 0:
                dps += ", %+.0f%%" % (d / od["total"] * 100.0)
            parts.append(dps + ")")
        elif not slot["reqs"]:
            parts.append("no stat targets in the guide for this slot")
        else:
            changes = []
            for key in _build_keys(slot):
                a, b = item_value(item, key), item_value(old, key)
                if abs(a - b) > 1e-9:
                    changes.append("%s %+g" % (_short(key), round(a - b, 1)))
            parts.append(", ".join(changes[:3]) if changes else "same on the build's stats")
    return parts, tag


_HEADLINE_LABEL = dict(HEADLINE)
_RES_KEY = re.compile(r"^\+#% to (\w+) resistance$")


def _short(key):
    """A short name for a stat in the verdict line: 'Life', 'Fire res', 'evasion rating'."""
    if key in _HEADLINE_LABEL:
        return _HEADLINE_LABEL[key]
    m = _RES_KEY.match(key)
    if m:
        return "%s res" % m.group(1).capitalize()
    short = pretty_key(key).replace("+X% ", "").replace("+X ", "").replace("X% ", "").replace("X ", "")
    short = re.sub(r"^(to|increased|reduced) ", "", short)
    return short[:1].upper() + short[1:]


def _build_keys(slot):
    """The stats the guide asks for in this slot, in its order."""
    keys = []
    for r in slot["reqs"]:
        if r["key"] not in keys:
            keys.append(r["key"])
    return keys


def compare_headline(item, variant, equipped, equip_key="F7"):
    """One line answering "is this better than what I wear?" - (text, tag) or None.

    'UPGRADE · DPS 44.3 → 61.2 (+16.9, +38%)' for weapons; key stat changes otherwise.
    """
    fits = fit_slots(item, variant)
    if not fits:
        return None
    slot, _ = fits[0]
    old_text = equipped.get(slot["id"])
    parts, tag = _vs(item, slot, parse_item(old_text) if old_text else None, equip_key)
    return "%s %s" % (_VERDICT_SYMBOL.get(tag, "●"), " · ".join(parts)), tag


def _signed(label, d):
    num = ("%+.1f" % d).rstrip("0").rstrip(".")
    if label.startswith("+X"):
        return num + label[2:]
    if label.startswith("X"):
        return num + label[1:]
    if label.startswith("Adds X to X "):
        return "%s %s (average)" % (label[len("Adds X to X "):].capitalize(), num)
    m = re.search(r" X(%?) ", label)                   # "Gain X% of damage as ..." / "Gain X life ..."
    if m:
        return label[:m.start()] + " %s%s " % (num, m.group(1)) + label[m.end():]
    return "%s %s" % (label, num)


def stat_changes(new, old, keys):
    """Of the given stats, what the new item has more and less of: ([(text, diff)], [(text, diff)])."""
    better, worse = [], []
    for k in keys:
        d = item_value(new, k) - item_value(old, k)
        if abs(d) < 1e-9:
            continue
        (better if d > 0 else worse).append((_signed(pretty_key(k), d), round(d, 1)))
    return better, worse


def _stat_lines(new, old, slot, indent="   "):
    """▲ / ▼ lines for the stats the guide asks for in this slot."""
    better, worse = stat_changes(new, old, _build_keys(slot))
    return ([(indent + "▲ " + t, "good") for t, _ in better] +
            [(indent + "▼ " + t, "bad") for t, _ in worse])


_OFFENCE = re.compile(r"damage|critical|level of all|cast speed|attack speed")


def _extra_lines(new, old, slot, indent="   ", most=4):
    """Damage stats the guide doesn't ask for: they change the game's DPS too."""
    guide = [_loose(k) for k in _build_keys(slot)]
    keys, seen = [], set()
    for it in (new, old):
        for k in it["stats"]:
            lk = _loose(k)
            if (k.startswith("__") or k == TOTAL_RES or not _OFFENCE.search(k) or lk in seen
                    or any(lk == g or _near(lk, g) for g in guide)):
                continue
            seen.add(lk)
            keys.append(k)
    better, worse = stat_changes(new, old, keys)
    out = [(indent + "▲ " + t, "good") for t, _ in better] + [(indent + "▼ " + t, "bad") for t, _ in worse]
    gn, go = new.get("granted"), old.get("granted")
    if gn and go and gn != go:
        same = gn[1].lower() == go[1].lower()
        text = ("%s level %d → %d" % (gn[1], go[0], gn[0]) if same
                else "grants %s %d (was %s %d)" % (gn[1], gn[0], go[1], go[0]))
        up = gn[0] > go[0] if same else None
        out.insert(0, (indent + ("▲ " if up else "▼ " if up is False else "● ") + text,
                       "good" if up else "bad" if up is False else "dim"))
    if not out:
        return []
    return [(indent + "Not in the guide:", "dim")] + out[:most]


def _same_item(a, b):
    """The item you hover is the one you wear (OCR may differ by a letter or two)."""
    if (a["name"], a["base"]) != (b["name"], b["base"]):
        return False
    ka, kb = set(map(_loose, a["stats"])), set(map(_loose, b["stats"]))
    return len(ka ^ kb) <= 2


def _own_lines(item, slot, indent="   ", most=5):
    """For the item you wear: its build stats first, then its damage stats, as written on it."""
    guide = [_loose(k) for k in _build_keys(slot)]
    def text(key, v):
        label, t = pretty_key(key), _signed(pretty_key(key), v)
        return t if label.startswith("+") else t.replace("+", "", 1)
    build, other = [], []
    for key, v in item["stats"].items():
        if key.startswith("__") or key == TOTAL_RES or not v:
            continue
        lk = _loose(key)
        if any(lk == g or _near(lk, g) or _loose(re.sub(r"\bmore\b", "increased", key)) == g for g in guide):
            build.append((indent + "• " + text(key, v), "val"))
        elif _OFFENCE.search(key):
            other.append((indent + "• " + text(key, v), "dim"))
    g = item.get("granted")
    if g:
        other.append((indent + "• grants %s level %d" % (g[1], g[0]), "dim"))
    return (build + other)[:most]


_HANDS = ("Ring1", "Ring2")


def ring_headlines(item, variant, equipped, equip_key="F7"):
    """A ring against both rings you wear: [summary, left, right] as (text, tag), or None.

    Each hand uses the guide's slot for it, or the guide's best ring slot if it lists one only.
    """
    if (item.get("class") or "").lower() != "rings":
        return None
    fits = fit_slots(item, variant)
    if not fits:
        return None
    sides, better, worse, mixed = [], [], 0, 0
    for inv in _HANDS:
        slot = next((s for s, _ in fits if s["inv"] == inv), None) or dict(fits[0][0], id=inv + ":0", inv=inv)
        label = SLOT_LABELS[inv]
        old_text = equipped.get(slot["id"])
        old = parse_item(old_text) if old_text else None
        if old is None:
            sides.append(("● %s: nothing saved (%s saves one)" % (label, equip_key), "dim", None, None))
            continue
        parts, tag = _vs(item, slot, old, equip_key)
        mixed += parts[0] == "MIXED"
        if tag == "good":
            better.append("%s (%s)" % (label, old["name"]))
        worse += tag == "bad"
        sides.append(("%s %s (%s): %s" % (_VERDICT_SYMBOL.get(tag, "●"), label, old["name"],
                                          " · ".join(parts)), tag, old, slot))
    saved = sum(1 for side in sides if side[1] != "dim")
    if not saved:
        return None
    if len(better) == 2:
        head = ("▲ Better than both your rings", "good")
    elif better:
        head = ("▲ Better than your %s" % better[0], "good")
    elif worse == saved:
        head = ("▼ Worse than %s" % ("both your rings" if saved == 2 else "your saved ring"), "bad")
    elif mixed:
        head = ("● Mixed: some build stats better, some worse", "warn")
    else:
        head = ("● About the same as your rings", "warn")
    return [head + (None, None)] + sides


DETAILS = "details"     # marker line in a report: everything after it is the detail part


def compact_lines(lines):
    """The short report: name, verdicts and the build's ▲ / ▼ stats.

    A verdict with ▲ / ▼ lines under it drops the numbers after " · " (they're listed below).
    """
    cut = next((i for i, (_, tag) in enumerate(lines) if tag == DETAILS), len(lines))
    out = tidy_lines(lines[:cut])
    # a warning or the weapon's DPS right after the marker still matters
    out += [(t, tag) for t, tag in lines[cut + 1:cut + 4] if tag in ("warn", "val") and t.startswith(("⚠", "DPS"))]
    return out


def tidy_lines(lines):
    """A verdict with ▲ / ▼ lines under it drops the numbers after " · ": they're listed below."""
    out = []
    for i, (text, tag) in enumerate(lines):
        nxt = lines[i + 1][0].lstrip() if i + 1 < len(lines) else ""
        if isinstance(tag, tuple) and "headline" in tag and nxt[:1] in ("▲", "▼") and " · " in text:
            text = text.split(" · ")[0]
        out.append((text, tag))
    return out


def build_report(item, variant, equipped):
    """Returns list of (text, tag) lines plus the slot list for equip buttons."""
    out = []
    add = lambda t, tag="": out.append((t, tag))
    title = item["name"] if item["name"] == item["base"] else "%s  (%s)" % (item["name"], item["base"])
    add(title, "title")
    heads = ring_headlines(item, variant, equipped)
    if not heads:
        head = compare_headline(item, variant, equipped)
        fits0 = fit_slots(item, variant)
        slot0 = fits0[0][0] if fits0 else None
        old_text = equipped.get(slot0["id"]) if slot0 else None
        heads = [head + (parse_item(old_text) if old_text else None, slot0)] if head else []
    for text, tag, old, slot in heads:            # the answer first: verdict, then the build's stats
        if old and slot and _same_item(item, old):
            where = " (%s)" % SLOT_LABELS.get(slot["inv"], slot["inv"]) if slot["inv"] in _HANDS else ""
            add("● This is the one you wear" + where, ("dim", "headline"))
            for line in _own_lines(item, slot):
                add(*line)
            continue
        add(text, (tag, "headline"))
        if old and slot:
            for line in _stat_lines(item, old, slot) + _extra_lines(item, old, slot):
                add(*line)
    add("", DETAILS)                              # the compact panel stops here
    sub = "%s · %s" % (item["class"], item["rarity"])
    if item["req_level"]:
        sub += " · req lvl %d" % item["req_level"]
    add(sub, "dim")
    if item["cannot_use"]:
        add("⚠ You can't equip this yet (level / attributes)", "warn")

    dps = weapon_dps(item)
    if dps:
        add("DPS %.1f   phys %.1f   ele %.1f (light %.1f)   APS %.2f   crit %.2f%%" % (
            dps["total"], dps["phys"], dps["ele"], dps["light"], item["aps"], item["crit"] or 0), "val")

    fits = fit_slots(item, variant)
    if not fits:
        add("", "")
        add("The %s guide has no slot for %s." % (variant["label"], item["class"]), "dim")
        return out, []

    best_slot, best_eval = fits[0]
    add("", "")
    add("▶ %s · base %s %s · lvl %d" % (
        best_slot["label"], best_slot["base"], "✓" if best_eval["base_ok"] else "≠",
        best_slot["level"]), "h")
    if not best_slot["reqs"]:
        add("   No stat targets for this slot in %s." % variant["label"], "dim")
    for r, have, ok in best_eval["rows"]:
        mark = "✓" if ok else "✗"
        name = pretty_key(r["key"])
        name = name if len(name) <= 32 else name[:31] + "…"     # the numbers stay on the line
        add(" %s %s  %s/%g" % (mark, name, fmt(have), r["min"]),
            "good" if ok else "bad")
    add(" Guide fit %.0f%%  (%d/%d targets)" % (best_eval["score"], best_eval["met"], best_eval["n"]), "val")

    old_text = equipped.get(best_slot["id"])
    old_item = parse_item(old_text) if old_text else None
    v, tag = verdict(best_eval, item, old_item, best_slot)
    add("", "")
    if old_item:
        add("vs equipped: %s" % (old_item["name"]), "dim")
        od, nd = weapon_dps(old_item), dps
        if od and nd:
            add("   DPS %s   phys %s   ele %s" % (
                delta(nd["total"], od["total"]), delta(nd["phys"], od["phys"]),
                delta(nd["ele"], od["ele"])), "val")
        parts = []
        for key, lab in HEADLINE:
            a, b = item_value(item, key), item_value(old_item, key)
            if a or b:
                parts.append("%s %s" % (lab, delta(a, b)))
        if parts:
            add(" " + "  ".join(parts), "val")
    else:
        add("No equipped item saved for %s (F7 to set)" % best_slot["label"], "dim")
    add(v, tag)
    if best_slot["reqs"]:
        now, after = build_impact(item, best_slot, variant, equipped)
        d = after - now
        line = "Build fit %.0f%% → %.0f%%  (%s%.0f)" % (now, after, "+" if d >= 0 else "", d)
        tag = "good" if d > 0.5 else ("bad" if d < -0.5 else "dim")
        od = weapon_dps(old_item) if old_item else None
        if abs(d) <= 0.5 and dps and od and od["total"] > 0:
            pct = (dps["total"] - od["total"]) / od["total"] * 100
            line += "   same guide stats met, damage %+.0f%%" % pct
            tag = "good" if pct > 5 else ("bad" if pct < -5 else "dim")
        add(line, tag)

    if len(fits) > 1:
        add("", "")
        add("Other slots:", "dim")
        for s, e in fits[1:]:
            extra = ""
            if s["reqs"]:
                now, after = build_impact(item, s, variant, equipped)
                extra = ", build %+.0f" % (after - now)
            add(" %s (%s%s): %d/%d, fit %.0f%%%s" % (
                s["label"], s["base"], " ✓" if e["base_ok"] else "", e["met"], e["n"], e["score"], extra),
                "dim")
    return out, [s for s, _ in fits]


def fmt(x):
    return ("%.1f" % x).rstrip("0").rstrip(".") if x else "0"


def delta(new, old):
    d = new - old
    sign = "+" if d >= 0 else ""
    return "%s (%s%s)" % (fmt(new), sign, fmt(d) if d else "0")



# --------------------------------------------------------------------------- #
#  Whole-build view: which slots / stats are furthest from the guide
# --------------------------------------------------------------------------- #
# How much each slot matters to the build (weapons carry the damage; boots carry
# movement speed, the guide's #1 priority; flasks/charms barely count).
SLOT_WEIGHT = {"Weapon1": 3.0, "Offhand1": 2.0, "Weapon2": 3.0, "Offhand2": 2.0,
               "Weapon3": 1.5, "Offhand3": 1.0, "Helm1": 1.2, "BodyArmour1": 1.4,
               "Gloves1": 1.2, "Boots1": 1.5, "Amulet1": 1.4, "Belt1": 1.0,
               "Ring1": 1.2, "Ring2": 1.2, "Flask1": 0.3, "Charm1": 0.3}

_parse_cache = {}


def cached_item(text):
    if not text:
        return None
    it = _parse_cache.get(text)
    if it is None:
        it = parse_item(text)
        if len(_parse_cache) > 200:
            _parse_cache.clear()
        _parse_cache[text] = it
    return it


def build_state(variant, equipped):
    """Per slot: (slot, item|None, eval|None, weight, fit 0-100) for slots with targets."""
    rows = []
    for slot in variant["slots"]:
        if not slot["reqs"]:
            continue
        item = cached_item(equipped.get(slot["id"]))
        ev = evaluate(item, slot) if item else None
        rows.append((slot, item, ev, SLOT_WEIGHT.get(slot["inv"], 1.0), ev["score"] if ev else 0.0))
    return rows


def build_fit(variant, equipped):
    rows = build_state(variant, equipped)
    total = sum(r[3] for r in rows)
    return (sum(r[3] * r[4] for r in rows) / total) if total else 0.0


def build_impact(item, slot, variant, equipped):
    """(fit now, fit with this item in that slot)."""
    now = build_fit(variant, equipped)
    trial = dict(equipped)
    trial[slot["id"]] = item["raw"]
    return now, build_fit(variant, trial)


def worn_slot(item, variant, equipped, weapon_set=None):
    """The equipped slot id for an item you wear (read off the screen), or None if unsure.

    weapon_set is the slot hint: the weapon set for weapons; for rings and charms read
    together, their position (1 = left ring / first charm).
    Weapons go by weapon set (main hand unless it's an off-hand-only item); flasks by type;
    rings and charms by position, else to the slot that holds the same item, else a free one.
    """
    c = (item.get("class") or "").lower()
    if c in WEAPON_CLASSES or c in OFFHAND_ONLY:
        return ("Offhand%d:0" if c in OFFHAND_ONLY else "Weapon%d:0") % (weapon_set or 1)
    if c in ("life flasks", "mana flasks"):
        return "Flask1:0" if c.startswith("life") else "Flask1:1"
    if c == "charms":
        candidates = ["Charm1:0", "Charm1:1", "Charm1:2"]
    else:
        candidates = ["%s:0" % inv for inv in CLASS_SLOTS.get(c, [])]
    if len(candidates) <= 1:
        return candidates[0] if candidates else None
    if weapon_set and weapon_set <= len(candidates):
        return candidates[weapon_set - 1]      # rings shown together: 1 = top = left ring
    for cid in candidates:
        old = cached_item(equipped.get(cid))
        if old and old["name"] == item["name"]:
            return cid
    return next((cid for cid in candidates if not equipped.get(cid)), None)


def build_overview(variant, equipped, top=6):
    out = []
    add = lambda t, tag="": out.append((t, tag))
    rows = build_state(variant, equipped)
    total_w = sum(r[3] for r in rows) or 1.0
    fit = sum(r[3] * r[4] for r in rows) / total_w
    n_set = sum(1 for sl in variant["slots"] if equipped.get(sl["id"]))
    add("Build check · %s" % variant["label"], "title")
    add("Overall guide fit %.0f%%   (%d of %d slots saved with F7)" % (fit, n_set, len(variant["slots"])),
        "good" if fit >= 85 else ("warn" if fit >= 55 else "bad"))

    # ---- slots ranked by how much the whole build would gain
    add("", "")
    add("Biggest upgrades (build fit you'd gain by meeting the guide):", "h")
    ranked = sorted(rows, key=lambda r: r[3] * (100 - r[4]), reverse=True)
    shown = 0
    for slot, item, ev, w, f in ranked:
        gain = w * (100 - f) / total_w
        if gain < 0.5:
            continue
        shown += 1
        if shown > top:
            break
        name = item["name"] if item else "not saved yet"
        add(" %d. %-17s %-20s fit %3.0f%%   +%.0f%% build" % (
            shown, slot["label"], name[:20], f, gain), "bad" if f < 50 else "warn")
        if ev:
            missing = [(rq, have) for rq, have, ok in ev["rows"] if not ok]
            missing.sort(key=lambda m: (m[1] / m[0]["min"]) if m[0]["min"] else 0)
            if missing:
                add("      missing: " + ",  ".join(
                    "%s %s/%g" % (short_key(rq["key"]), fmt(have), rq["min"])
                    for rq, have in missing[:3]), "dim")
        else:
            add("      copy your %s in game (Ctrl+Alt+C) and press F7" % slot["label"].lower(), "dim")
    if shown == 0:
        add("   Every saved slot meets the guide for this act.", "good")

    # ---- stats summed over the build, furthest from target first
    agg = {}
    for slot, item, ev, w, f in rows:
        for rq in slot["reqs"]:
            have = item_value(item, rq["key"]) if item else 0.0
            a = agg.setdefault(rq["key"], {"have": 0.0, "need": 0.0, "short": []})
            a["need"] += rq["min"]
            a["have"] += min(have, rq["min"] * 2)
            if have < rq["min"]:
                a["short"].append(slot["label"].replace("Set ", "S").replace(" · ", " "))
    gaps = [(k, a) for k, a in agg.items() if a["need"] > 0 and a["have"] < a["need"]]
    gaps.sort(key=lambda ka: ka[1]["have"] / ka[1]["need"])
    add("", "")
    add("Stats furthest from the guide (whole build):", "h")
    if not gaps:
        add("   None: all targeted stats are met.", "good")
    for k, a in gaps[:top]:
        pct = a["have"] / a["need"] * 100
        add("   %-30s %s / %g  (%.0f%%)" % (short_key(k)[:30], fmt(a["have"]), a["need"], pct),
            "bad" if pct < 50 else "warn")
        if a["short"]:
            add("      fix on: " + ", ".join(a["short"][:5]), "dim")

    # ---- everything saved, including slots the guide sets no targets for (flasks, charms)
    add("", "")
    add("Your gear:", "h")
    ids = set()
    for sl in variant["slots"]:
        ids.add(sl["id"])
        item = cached_item(equipped.get(sl["id"]))
        add("   %-19s %s" % (sl["label"], item["name"] if item else "not saved (copy it, then F7)"),
            "" if item else "dim")
    for key in sorted(k for k in equipped if k not in ids):
        item = cached_item(equipped.get(key))
        if item:
            inv = key.split(":", 1)[0]
            add("   %-19s %s  (no guide slot)" % (SLOT_LABELS.get(inv, inv), item["name"]), "dim")
    return out, fit


def short_key(key):
    k = pretty_key(key)
    for a, b in (("X% increased ", "% inc "), ("+X to maximum ", "max "), ("+X% to ", ""),
                 ("Adds X to X ", "added "), ("+X to ", ""), ("Total elemental resistance", "Ele res (total)"),
                 ("+X% of armour also applies to elemental damage", "Armour→ele")):
        k = k.replace(a, b)
    return k[:1].upper() + k[1:]

# --------------------------------------------------------------------------- #
#  Persistence
# --------------------------------------------------------------------------- #
def log_error(where, err):
    """Appends a line (plus traceback for exceptions) to overlay.log. Never raises."""
    try:
        import time
        import traceback
        if isinstance(err, BaseException):
            detail = "".join(traceback.format_exception(type(err), err, err.__traceback__)).rstrip()
        else:
            detail = str(err)
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".1")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write("%s  %s: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), where, detail))
    except Exception:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8-sig") as fh:     # tolerate a BOM (Notepad, PowerShell)
            data = json.load(fh)
    except FileNotFoundError:
        return dict(default) if isinstance(default, dict) else default
    except (OSError, ValueError) as e:
        log_error("load_json %s" % path, e)
        return dict(default) if isinstance(default, dict) else default
    if isinstance(default, dict):
        if not isinstance(data, dict):
            log_error("load_json", "%s is not a JSON object; using defaults" % path)
            return dict(default)
        merged = dict(default)
        merged.update(data)
        return merged
    return data


def save_json(path, data):
    """Writes to a temp file first, then swaps it in, so a crash never leaves half a file."""
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError) as e:
        log_error("save_json %s" % path, e)
        try:
            os.remove(tmp)
        except OSError:
            pass


