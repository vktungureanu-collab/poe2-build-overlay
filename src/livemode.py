"""Screen read: reads item tooltips off the screen with Windows' built-in OCR, once per key press.

GGG's third-party policy: "Reading from the screen or clipboard may only be performed once
per manual key press." So nothing here runs on a timer: the screen is captured only when the
user presses the screen-read hotkey (ScreenReader.read), and nothing is ever sent to the game.

One read finds every item tooltip on screen. The one next to the mouse is the hovered item
(compared like a copied item). Tooltips of items you wear are recognised too, so they can be
saved as equipped: a tooltip that says "EQUIPPED: ..." (hovering worn gear), and the extra
tooltip the game shows while you hold Shift (your worn item next to the hovered one).

OCR lines are dicts: {"text", "x", "y", "w", "h"} in pixels of the captured image.
"""
import re
import zlib
import sys
import threading
import queue

import os
import time

from core import DATA_DIR, SEPARATOR, log_error

RED_MIN_PX = 8           # this many red pixels in "Requires" = a requirement isn't met

# the tooltip's class line (singular, small caps) -> the copied item's "Item Class"
CLASS_NAMES = {
    "HELMET": "Helmets", "BODY ARMOUR": "Body Armours", "GLOVES": "Gloves", "BOOTS": "Boots",
    "AMULET": "Amulets", "RING": "Rings", "BELT": "Belts", "SHIELD": "Shields",
    "BUCKLER": "Bucklers", "FOCUS": "Foci", "QUIVER": "Quivers",
    "LIFE FLASK": "Life Flasks", "MANA FLASK": "Mana Flasks", "CHARM": "Charms",
    "FLASK": "Flasks",       # what the game shows; life or mana is worked out from the tooltip
    "ONE HAND SWORD": "One Hand Swords", "TWO HAND SWORD": "Two Hand Swords",
    "ONE HAND MACE": "One Hand Maces", "TWO HAND MACE": "Two Hand Maces",
    "ONE HAND AXE": "One Hand Axes", "TWO HAND AXE": "Two Hand Axes",
    "SPEAR": "Spears", "QUARTERSTAFF": "Quarterstaves", "BOW": "Bows", "CROSSBOW": "Crossbows",
    "CLAW": "Claws", "DAGGER": "Daggers", "FLAIL": "Flails", "SCEPTRE": "Sceptres",
    "WAND": "Wands", "STAFF": "Staves", "TRAP": "Traps", "TALISMAN": "Talismans",
}
_PROP = re.compile(r"^[A-Z][A-Z' ]+: ")
_EMPTY_PROP = re.compile(r"^[A-Z][A-Z' ]+:\W*$")     # "ENERGY SHIELD:'" - the value was misread
_FLAVOUR = re.compile(r"BIND F?LASKS?|TO BUTTONS TO DRINK|REPLENISH LIFE OR MANA|REFILL AT|^WELLS OR"
                      r"|^MONSTERS\W*$")
_RANGE = re.compile(r"\(\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*\)")   # "(20-30)" after a roll
_WORN = re.compile(r"^E?QUIPPED")             # the E is sometimes cut off
_LABEL = re.compile(r"^(IMPLICIT|PREFIX|SUFFIX)$")   # inspect mode (Alt) labels, left of the mods
_STOP = re.compile(r"buy item|results found|^(un)?equip\b|^(inspect|compare)$", re.I)   # "Equip Y Stash"
# a re-read counts only if it starts with a whole roll: "+29(20-30)%", "44%", "ADDS 4 ..." (not "41-45)%")
_WHOLE = re.compile(r"^([+-]?\d+(?:[.,]\d+)?(?:\(\s*[\d.]+\s*-\s*[\d.]+\s*\))?%?\s|ADDS\s|GAINS?\s)")
_ELEMENTS = {"C": "COLD", "F": "FIRE", "L": "LIGHTNING", "P": "PHYSICAL"}   # no chaos damage to attacks
_ADDS = re.compile(r"^(ADDS\s+\S+\s+TO\s+\S+)\s+(.+?)\s+(TO ATTACKS)$")
# "% increased ... found" on gear is only ever Rarity of Items, whose keyword frame garbles it
_FOUND = re.compile(r"^(\S+\s+INCREASED)\s+(.*?)\s*(FOUND)$")


def fix_damage_word(text):
    """The keyword frame garbles one word: 'ADDS 4 TO 7 C@G?GAGE TO ATTACKS' -> '... COLD DAMAGE ...'.

    The damage type is taken from the garbled word's first letter; with none, nothing is guessed.
    """
    m = _ADDS.match(text.strip())
    if not m:
        return text
    head, mid, tail = m.groups()
    if mid.split()[0] in _ELEMENTS.values() and "DAMAGE" in mid:
        return text
    elem = _ELEMENTS.get(mid[:1].upper())
    return "%s %s DAMAGE %s" % (head, elem, tail) if elem else text


_ONE = re.compile(r"^(\s*[+-])[iIlLhH|!](?=\d)")    # "+i8%" / "+h8%": the 1 read as a letter


def fix_framed(text):
    """Puts back the words a keyword frame garbles: damage types, and 'RARITY OF ITEMS' before FOUND.

    Also a leading 1 read as a letter ("+i8% TO COLD RESISTANCE" -> "+18% ...").
    """
    text = _ONE.sub(r"\g<1>1", text)
    text = fix_damage_word(text)
    m = _FOUND.match(text.strip())
    if m and m.group(2) != "RARITY OF ITEMS":
        return "%s RARITY OF ITEMS %s" % (m.group(1), m.group(3))
    return text


def _norm(text):
    return " ".join(text.upper().split()).strip(" .,:;")


_LOST_NUMBER = re.compile(r"^(TO|INCREASED|REDUCED|MORE|LESS)\b|^ADDS (?!.*DAMAGE).* TO ATTACKS$")


def _class_of(text):
    """'HELMET' -> ('Helmets', None); inspect mode 'RING: ITEM LEVEL 23' -> ('Rings', 23)."""
    n = _norm(text)
    ilvl = None
    if ":" in n:
        base, rest = (part.strip() for part in n.split(":", 1))
        if not rest.startswith("ITEM LEVEL"):
            return None, None
        digits = rest[len("ITEM LEVEL"):].strip()
        ilvl = int(digits) if digits.isdigit() else None
        n = base
    n = re.sub(r"^[^A-Z]+", "", n)                  # an underlined word gains junk in front
    cls = CLASS_NAMES.get(n)
    if not cls and len(n) >= 4:                     # ...or loses its first letter ("LASK")
        cls = next((v for k, v in CLASS_NAMES.items() if k[1:] == n), None)
    if not cls and len(n) >= 5:                     # ...or misreads it on the gold header ("POOTS")
        cls = next((v for k, v in CLASS_NAMES.items() if len(k) == len(n) and k[1:] == n[1:]), None)
    return cls, ilvl


def _prefixed_class(text):
    """'EZOMYTE BOOTS' (a unique's class line with a word in front) -> 'Boots', else None.

    Base names look the same ("RUBY RING"), so the caller only uses this when no plain class
    line follows.
    """
    n = re.sub(r"^[^A-Z]+", "", _norm(text))
    first, _, rest = n.partition(" ")
    if first.isalpha() and len(first) >= 4 and rest in CLASS_NAMES:
        return CLASS_NAMES[rest]
    return None


def _flask_kind(names, body):
    text = " ".join(_norm(l["text"]) for l in names + body)
    if "MANA FLASK" in text or re.search(r"RECOVERS .*\bMANA\b", text):
        return "Mana Flasks"
    return "Life Flasks"


def _cx(line):
    return line["x"] + line["w"] / 2.0


def _inside(line, rect):
    x0, y0, x1, y1 = rect
    cx, cy = _cx(line), line["y"] + line["h"] / 2.0
    return x0 <= cx < x1 and y0 <= cy < y1


def weapon_set(text):
    """'EQUIPPED: WEAPON SET II' -> 2; None if no set is named."""
    m = re.search(r"SET\s+([IL1|]+)\s*$", text.upper())
    return min(len(m.group(1)), 3) if m else None


def find_tooltips(lines, exclude=None):
    """Every item tooltip on screen, top to bottom.

    The anchor is the item class line ("HELMET"); a tooltip's text is centred on it, the name
    (1-2 lines) sits right above and the rest follows below without big gaps.
    exclude: (x0, y0, x1, y1) whose text is ignored (the overlay itself).
    Each tooltip: {names, cls, body, requires, worn, weapon_set, box}.
    """
    lines = [l for l in lines or [] if l.get("text", "").strip()
             and not (exclude and _inside(l, exclude))]
    lines.sort(key=lambda l: (l["y"], l["x"]))
    tips, used = [], set()
    for i, anchor in enumerate(lines):
        cls, ilvl = _class_of(anchor["text"])
        if not cls and id(anchor) not in used:
            cls = _prefixed_class(anchor["text"])
            below = [l for l in lines[i + 1:] if 0 < l["y"] - anchor["y"] <= 60
                     and abs(_cx(l) - _cx(anchor)) <= 40]
            if cls and any(_class_of(l["text"])[0] for l in below):
                cls = None                              # "RUBY RING" is a base name: "RING" follows
        if not cls or id(anchor) in used:
            continue
        cx, lh = _cx(anchor), max(anchor["h"], 8)
        tol = max(lh * 1.6, 12)            # a line with an icon (granted skills) sits a bit off-centre

        def centred(l):
            return abs(_cx(l) - cx) <= tol

        names, prev = [], anchor
        for l in reversed(lines[:i]):
            if len(names) == 2:
                break
            if not centred(l):
                continue
            if prev["y"] - (l["y"] + l["h"]) > lh * 2:
                break
            names.insert(0, l)
            prev = l
        if not names:
            continue
        body, prev, worn, wset, labels = [], anchor, False, None, []
        for l in lines[i + 1:]:
            if l["y"] - (prev["y"] + prev["h"]) > lh * 3:
                break                                   # a big gap ends the tooltip
            if _LABEL.match(_norm(l["text"])) and cx - 450 < l["x"] < cx:
                labels.append(l)                        # keeps the tooltip together past a hidden line
                prev = l if l["y"] > prev["y"] else prev
                continue
            # centred, or crossing the centre: OCR may drop the start of a line ("+29%")
            if not centred(l) and not (l["x"] <= cx <= l["x"] + l["w"]):
                continue
            text = l["text"].strip()
            if _STOP.search(text):
                break
            prev = l
            if _WORN.match(_norm(text)):
                worn, wset = True, weapon_set(text)
                break                                   # the last line: a stacked tooltip may follow
            if _EMPTY_PROP.match(text.upper()) or _FLAVOUR.search(_norm(text)):
                continue
            if text.endswith(".") and not re.search(r"\d", text):
                continue                                # a unique's flavour text, not a mod
            fixed = fix_framed(text)
            body.append(l if fixed == text else dict(l, text=fixed))
        if cls == "Flasks":
            cls = _flask_kind(names, body)
        part = names + [anchor] + body
        used.update(id(l) for l in part)
        box = (min(l["x"] for l in part), min(l["y"] for l in part),
               max(l["x"] + l["w"] for l in part), max(l["y"] + l["h"] for l in part))
        req = next((l for l in body if _norm(l["text"]).startswith("REQUIRES")), None)
        # inspect mode (Alt) shows ranges; OCR then drops some numbers ("TO FIRE RESISTANCE")
        lost = [_norm(l["text"]) for l in body if _lost_number(l)]
        # a label with no mod beside it: the game's keyword frame hid that line
        lost += ["(%s line)" % _norm(lb["text"]) for lb in labels
                 if not any(abs((m["y"] + m["h"] / 2.0) - (lb["y"] + lb["h"] / 2.0)) <= lh for m in body)]
        tips.append({"names": names, "cls": cls, "body": body, "requires": req, "ilvl": ilvl,
                     "worn": worn, "weapon_set": wset, "box": box, "damaged": bool(lost),
                     "lost": lost})
    return tips


def _lost_number(line):
    t = line["text"].strip().upper()
    return bool(_LOST_NUMBER.search(_norm(t))) and not _PROP.match(t)


# (enlarge, grey + contrast, room on the left), tried in order until one reads the number
# "smooth": grey, enlarged smoothly with a blank border - small ranged text ("+10(6-10)%") in game
_TRIES = ((3, False, 140), (2, False, 140), (4, False, 140), (3, True, 140), (2, True, 140), (6, False, 100),
          (2, "smooth", 120), (3, "smooth", 120))
_BORDER = 20


def _crop_smooth(px, w, h, line, scale, pad):
    """The line's area as bright grey text, enlarged with bilinear smoothing, with a blank border."""
    lx, ly, lw, lh = (int(round(line[k])) for k in ("x", "y", "w", "h"))
    x0, x1 = max(0, lx - pad), min(w, lx + lw + 10)
    y0, y1 = max(0, ly - 4), min(h, ly + lh + 4)
    sw, sh = x1 - x0, y1 - y0
    if sw <= 1 or sh <= 1:
        return b"", 0, 0
    src = [[max(px[i], px[i + 1], px[i + 2]) for i in range((y * w + x0) * 4, (y * w + x1) * 4, 4)]
           for y in range(y0, y1)]
    cw, ch = sw * scale + 2 * _BORDER, sh * scale + 2 * _BORDER
    out = bytearray(b"\x00\x00\x00\xff" * (cw * ch))
    for yy in range(sh * scale):
        fy = yy / scale
        iy = int(fy)
        ay, iy2 = fy - iy, min(iy + 1, sh - 1)
        r1, r2 = src[iy], src[iy2]
        o = ((yy + _BORDER) * cw + _BORDER) * 4
        for xx in range(sw * scale):
            fx = xx / scale
            ix = int(fx)
            ax, ix2 = fx - ix, min(ix + 1, sw - 1)
            v = ((r1[ix] * (1 - ax) + r1[ix2] * ax) * (1 - ay) + (r2[ix] * (1 - ax) + r2[ix2] * ax) * ay)
            v = min(255, int(v * 1.6))
            out[o:o + 3] = bytes((v, v, v))
            o += 4
    return bytes(out), cw, ch


def _crop(px, w, h, line, scale, grey, pad=140):
    """The line's area (plus room on the left, where the lost number sits), enlarged."""
    if grey == "smooth":
        return _crop_smooth(px, w, h, line, scale, pad)
    lx, ly, lw, lh = (int(round(line[k])) for k in ("x", "y", "w", "h"))
    x0, x1 = max(0, lx - pad), min(w, lx + lw + 20)
    y0, y1 = max(0, ly - 6), min(h, ly + lh + 6)
    rows = []
    for y in range(y0, y1):
        row = px[(y * w + x0) * 4:(y * w + x1) * 4]
        if grey:                                        # dark text on white, brightness doubled
            out = bytearray()
            for i in range(0, len(row), 4):
                v = 255 - min(255, max(row[i], row[i + 1], row[i + 2]) * 2)
                out += bytes((v, v, v, 255)) * scale
            row = bytes(out)
        else:
            row = b"".join(row[i:i + 4] * scale for i in range(0, len(row), 4))
        rows += [row] * scale
    return b"".join(rows), (x1 - x0) * scale, (y1 - y0) * scale


def _line_sig(px, w, h, l, pad=140):
    """A checksum of the pixels around a line: the same tooltip still on screen gives the same."""
    lx, ly, lw, lh = (int(round(l[k])) for k in ("x", "y", "w", "h"))
    x0, x1 = max(0, lx - pad), min(w, lx + lw + 20)
    sig = 0
    for y in range(max(0, ly - 2), min(h, ly + lh + 2)):
        sig = zlib.crc32(px[(y * w + x0) * 4:(y * w + x1) * 4], sig)
    return _norm(l["text"]), lx, ly, sig


def repair(lines, px, w, h, ocr, most=30, cache=None):   # three ring tooltips can lose 15+
    """Re-read the lines whose number OCR dropped ("TO FIRE RESISTANCE"), cropped and enlarged.

    Tries a few clean-ups and keeps the first read that is one line, ends in the same word and
    now has its number. Lines that stay unreadable are left as they are (and marked damaged).
    cache: a dict kept between reads; a line whose pixels haven't changed isn't re-read.
    """
    out, done = [], 0
    for l in lines or []:
        if done < most and _lost_number(l) and not _FLAVOUR.search(_norm(l["text"])):
            done += 1
            key = _line_sig(px, w, h, l) if cache is not None else None
            if key is not None and key in cache:
                if cache[key]:
                    l = dict(l, text=cache[key])
                out.append(l)
                continue
            old_text = l["text"]
            old_last = _norm(l["text"]).split()[-1:]
            for scale, grey, pad in _TRIES:
                data, cw, ch = _crop(px, w, h, l, scale, grey, pad)
                got = ocr(data, cw, ch) if cw and ch else []
                new = next((g["text"].strip() for g in got
                            if _norm(g["text"]).split()[-1:] == old_last), None)
                # a keyword frame can split the line in two pieces: join them left to right
                joined = " ".join(g["text"].strip() for g in sorted(got, key=lambda g: g["x"]))
                if (len(got) > 1 and _norm(joined).split()[-1:] == old_last
                        and not (new and _WHOLE.match(new.upper()))):
                    new = joined
                if (new and _WHOLE.match(new.upper()) and not _lost_number({"text": fix_framed(new)})
                        and len(new) > len(l["text"].strip())):
                    l = dict(l, text=new)
                    break
            if key is not None:
                if len(cache) > 300:
                    cache.clear()
                cache[key] = l["text"] if l["text"] != old_text else None
        out.append(l)
    return out + rescue_framed(out, px, w, h, ocr, cache)


def _bright_run(px, w, y, x0, x1):
    """The longest run of bright pixels on row y between x0 and x1."""
    best = run = 0
    for i in range((y * w + x0) * 4, (y * w + x1) * 4, 4):
        run = run + 1 if max(px[i], px[i + 1], px[i + 2]) > 150 else 0
        best = max(best, run)
    return best


def _frame_rows(px, w, h, y0, y1, x0, x1):
    """(top, bottom) border rows of a keyword frame between y0 and y1, or None."""
    rows = [y for y in range(max(0, y0), min(h, y1)) if _bright_run(px, w, y, x0, x1) >= 50]
    pairs = [(t, b) for t in rows for b in rows if 12 <= b - t <= 34]
    return min(pairs, key=lambda p: p[1] - p[0]) if pairs else None    # the tightest: decorations sit outside


_LAST_WORDS = ("RESISTANCE", "RESISTANCES", "RATING", "SPEED", "LIFE", "MANA", "DAMAGE", "STRENGTH",
               "DEXTERITY", "INTELLIGENCE", "ATTRIBUTES", "FOUND", "KILLED", "SHIELD", "SPIRIT")


def _complete_last(text):
    """The frame's edge can cut the last letter off ("TO FIRE RESISTANC")."""
    words = text.split()
    last = words[-1].upper() if words else ""
    if len(last) >= 4 and last not in _LAST_WORDS:
        full = next((wd for wd in _LAST_WORDS if wd.startswith(last) and len(wd) - len(last) <= 2), None)
        if full:
            words[-1] = full
    return " ".join(words)


def rescue_framed(lines, px, w, h, ocr, cache=None):
    """Lines the game's keyword frame hid completely ("+29% to [Fire Resistance]").

    The frame is two bright borders a line apart; OCR sees nothing between them, which leaves
    a gap in the tooltip. Re-read the gap between the borders. Returns the lines found.
    cache: a dict kept between reads; a gap whose pixels haven't changed isn't looked at again.
    """
    ls = sorted((l for l in lines or [] if l.get("text", "").strip()), key=lambda l: l["y"])
    found = []
    for i, a in enumerate(ls):
        lh, cx = max(a["h"], 8), _cx(a)
        tol = max(lh * 1.6, 12)
        b = next((l for l in ls[i + 1:] if l["y"] > a["y"] + a["h"] and abs(_cx(l) - cx) <= tol), None)
        if not b:
            continue
        gap_top, gap_bottom = int(a["y"] + a["h"]) + 4, int(b["y"]) - 4    # clear of underlines
        if not (lh * 1.8 < gap_bottom - gap_top < lh * 5):
            continue
        half = max(a["w"], b["w"]) / 2.0 + 60
        x0, x1 = max(0, int(cx - half)), min(w, int(cx + half))
        key = None
        if cache is not None:
            sig = 0
            for y in range(max(0, gap_top), min(h, gap_bottom)):
                sig = zlib.crc32(px[(y * w + x0) * 4:(y * w + x1) * 4], sig)
            key = ("frame", x0, gap_top, x1, gap_bottom, sig)
            if key in cache:
                if cache[key]:
                    found.append(cache[key])
                continue
        line = _read_frame(ls, px, w, h, ocr, gap_top, gap_bottom, x0, x1)
        if key is not None:
            cache[key] = line
        if line:
            found.append(line)
    return found


def _read_frame(ls, px, w, h, ocr, gap_top, gap_bottom, x0, x1):
    """The line inside a keyword frame in this gap, or None."""
    frame = _frame_rows(px, w, h, gap_top, gap_bottom, x0, x1)
    if not frame:
        return None
    top, bottom = frame
    if any(l["y"] < bottom and l["y"] + l["h"] > top and l["x"] < x1 and l["x"] + l["w"] > x0
           for l in ls):
        return None                                     # something was read there already
    best = None
    for t, bt, scale in ((top + 5, bottom - 3, 2), (top + 4, bottom - 2, 2), (top + 5, bottom - 3, 3)):
        spot = {"x": x0, "y": t + 4, "w": x1 - x0, "h": bt - t - 8}
        data, cw, ch = _crop_smooth(px, w, h, spot, scale, 0)
        got = ocr(data, cw, ch) if cw and ch else []
        text = " ".join(g["text"].strip() for g in sorted(got, key=lambda g: g["x"]))
        text = _complete_last("".join(c for c in text if ord(c) < 128).strip())
        if re.search(r"\d", text) and _WHOLE.match(text.upper()) and (not best or len(text) > len(best)):
            best = text
            if text.split()[-1].upper() in _LAST_WORDS:
                break                                   # a whole line: no need to try the others
    if not best:
        return None
    return {"x": x0, "y": top + 4, "w": x1 - x0, "h": bottom - top - 7, "text": best}


def find_tooltip(lines, exclude=None):
    """The first item tooltip on screen, or None."""
    tips = find_tooltips(lines, exclude)
    return tips[0] if tips else None


def rarity_from(rgb, name_lines):
    """Rarity from the name's colour: blue magic, yellow rare, orange unique, white normal."""
    r, g, b = rgb
    if b > r + 40 and b > g + 40:
        return "Magic"
    if name_lines >= 2:
        return "Unique" if (r > g + 45 and g > b) else "Rare"
    return "Normal"


_SMALL = {"of", "the", "and", "a", "an", "in", "on", "to"}


def _title(text):
    words = text.lower().split()
    return " ".join(w if (i and w in _SMALL) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def tooltip_text(tip, rarity, cannot_use=False):
    """The tooltip as copied-item text, which core.parse_item understands."""
    out = ["Item Class: %s" % tip["cls"], "Rarity: %s" % rarity]
    if cannot_use:
        out.append("You cannot use this item. Its stats will be ignored")
    out.append(SEPARATOR)
    out += [_title(l["text"]) for l in tip["names"]]
    out.append(SEPARATOR)
    if tip.get("ilvl"):
        out += ["Item Level: %d" % tip["ilvl"], SEPARATOR]
    props = [l["text"].strip() for l in tip["body"] if _PROP.match(l["text"].strip().upper())]
    mods = [l["text"].strip() for l in tip["body"] if not _PROP.match(l["text"].strip().upper())]
    if props:
        out += [p.title() for p in props]
        out.append(SEPARATOR)
    out += [m[:1] + m[1:].lower() for m in (_RANGE.sub("", m) for m in mods)]
    return "\n".join(out) + "\n"


def _tip_text(tip, sample):
    rgb, _ = sample(tip["names"][0])
    cannot = bool(tip["requires"]) and sample(tip["requires"])[1] >= RED_MIN_PX
    return tooltip_text(tip, rarity_from(rgb, len(tip["names"])), cannot)


def _distance(point, box):
    x, y = point
    dx = max(box[0] - x, 0, x - box[2])
    dy = max(box[1] - y, 0, y - box[3])
    return dx * dx + dy * dy


def read_screen(lines, sample, cursor=None, exclude=None):
    """One screen read -> {"hovered": text or None, "worn": [(text, slot hint)], "skipped": [names]}.

    sample(line) -> ((r, g, b), red_pixels). With several tooltips (Shift held), the one
    nearest the mouse is the hovered item and the others show what you wear.
    Slot hint: the weapon set for weapons; for rings and charms shown together, their order
    top to bottom (1 = left ring). Worn tooltips that lost numbers (inspect mode) are skipped.
    """
    tips = find_tooltips(lines, exclude)
    if not tips:
        return {"hovered": None, "hovered_damaged": False, "hovered_lost": [], "worn": [], "skipped": [],
                "lost": []}
    # a tooltip marked EQUIPPED is never the new item; with a controller the mouse can sit anywhere
    loose = [t for t in tips if not t["worn"]]
    pool = loose if len(tips) > 1 and loose else tips
    if len(pool) == 1:
        hovered = pool[0]
    elif cursor:
        hovered = min(pool, key=lambda t: _distance(cursor, t["box"]))
    else:
        hovered = max(pool, key=lambda t: t["box"][0])
    worn = [t for t in tips if t is not hovered] + ([hovered] if hovered["worn"] else [])
    hints = {}
    for cls in ("Rings", "Charms"):
        same = sorted((t for t in worn if t["cls"] == cls), key=lambda t: (t["box"][1], t["box"][0]))
        if len(same) >= 2:
            hints.update({id(t): i + 1 for i, t in enumerate(same)})
    return {"hovered": _tip_text(hovered, sample), "hovered_damaged": hovered["damaged"],
            "hovered_lost": hovered["lost"],
            "worn": [(_tip_text(t, sample), t["weapon_set"] or hints.get(id(t)))
                     for t in worn if not t["damaged"]],
            "skipped": [_title(t["names"][0]["text"]) for t in worn if t["damaged"]],
            "lost": ["%s: %s" % (_title(t["names"][0]["text"]), line)
                     for t in worn if t["damaged"] for line in t["lost"]]}


def read_tooltip(lines, sample, exclude=None):
    """OCR lines -> the hovered item's text, or None."""
    return read_screen(lines, sample, None, exclude)["hovered"]


# headings of the panels where your items are: bags, vendor, stash (and their search box), and
# the controller's "Equip" / "Sell Item" buttons under a tooltip, which only your own items get
# (inspect mode hides the headings)
_PANEL = re.compile(r"^\W*I?NVENTOR|\bBUY OR SELL\b|^\W*BUYBACK\b|\bRESULTS? FOUND\b|^\W*STASH\b"
                    r"|^\W*(\w\W+)?EQUIP\s*$|^\W*(\w\W+)?EQUIP\W+\w?\W*SELL ITEM\b|^\W*(\w\W+)?SELL ITEM\b")


def inventory_open(lines, px, w, h, ocr, exclude=None):
    """Is a panel with your items open (inventory, vendor, stash)? It has one of their headings.

    Tooltips of items on the ground show without one. If the full read found none, the upper
    middle of the screen (where the headings are) is read once more, enlarged.
    exclude: the overlay's own box, whose text doesn't count.
    """
    def found(ls, dx=0, dy=0, k=1):
        return any(_PANEL.search(_norm(l["text"])) for l in ls or []
                   if not (exclude and _inside({"x": l["x"] / k + dx, "y": l["y"] / k + dy,
                                                "w": l["w"] / k, "h": l["h"] / k}, exclude)))
    if found(lines):
        return True
    x0, x1, y1 = int(w * 0.1), int(w * 0.9), int(h * 0.3)
    if x1 <= x0 or y1 <= 0 or len(px) < w * y1 * 4:
        return False
    rows = []
    for y in range(y1):
        row = px[(y * w + x0) * 4:(y * w + x1) * 4]
        row = b"".join(row[i:i + 4] * 2 for i in range(0, len(row), 4))
        rows += [row, row]
    return found(ocr(b"".join(rows), (x1 - x0) * 2, y1 * 2), x0, 0, 2)


_last_saved = [0.0]


def _columns(lines):
    """Groups of 3+ lines stacked on one centre, as tooltip text is; the biggest first."""
    groups = []
    for l in sorted(lines, key=lambda l: l["y"]):
        g = next((g for g in groups if abs(_cx(l) - _cx(g[0])) <= 30
                  and l["y"] - (g[-1]["y"] + g[-1]["h"]) < 130), None)   # missed lines leave gaps
        if g:
            g.append(l)
        else:
            groups.append([l])
    return sorted((g for g in groups if len(g) >= 3), key=len, reverse=True)


def second_look(lines, px, w, h, ocr, exclude=None, tries=3, cache=None, scales=(2, 3)):
    """No tooltip found: re-read tooltip-like text enlarged (2x, then 3x).

    Over a busy background (the equipment panel) OCR can miss a tooltip's small class and
    Requires lines, and without the class line nothing counts as a tooltip.
    """
    if find_tooltips(lines, exclude):
        return lines
    own = [l for l in lines or [] if l.get("text", "").strip() and not (exclude and _inside(l, exclude))]
    for g in _columns(own)[:tries]:
        half = max(l["w"] for l in g) / 2.0 + 100
        cx = _cx(g[0])
        x0, x1 = max(0, int(cx - half)), min(w, int(cx + half))
        y0, y1 = max(0, int(g[0]["y"]) - 100), min(h, int(g[-1]["y"] + g[-1]["h"]) + 60)   # the name header
        if x1 - x0 < 20 or y1 - y0 < 20:
            continue
        sig = 0
        for y in range(y0, y1):
            sig = zlib.crc32(px[(y * w + x0) * 4:(y * w + x1) * 4], sig)
        key = ("look", x0, y0, x1, y1, sig)
        rect = (x0, y0, x1, y1)
        if cache is not None and key in cache:
            got = cache[key]                            # this exact area was read before
            if got is None:
                continue                                # ... and was no tooltip
            return repair([l for l in lines if not _inside(l, rect)] + got, px, w, h, ocr, cache=cache)
        for k in scales:                                # 2x first; small gold-header text may need 3x
            rows = []
            for y in range(y0, y1):
                row = px[(y * w + x0) * 4:(y * w + x1) * 4]
                row = b"".join(row[i:i + 4] * k for i in range(0, len(row), 4))
                rows += [row] * k
            got = [dict(l, x=l["x"] / k + x0, y=l["y"] / k + y0, w=l["w"] / k, h=l["h"] / k)
                   for l in ocr(b"".join(rows), (x1 - x0) * k, (y1 - y0) * k)]
            merged = [l for l in lines if not _inside(l, rect)] + got
            if find_tooltips(merged, exclude):
                if cache is not None:
                    cache[key] = got
                return repair(merged, px, w, h, ocr, cache=cache)
        if cache is not None:
            cache[key] = None
    return lines


def worth_reading(lines, exclude=None):
    """Is there a tooltip, or text stacked like one, on screen? If not, skip the rest."""
    if find_tooltips(lines, exclude):
        return True
    own = [l for l in lines or [] if l.get("text", "").strip() and not (exclude and _inside(l, exclude))]
    return bool(_columns(own))


def save_failed_frame(px, w, h, res, every=5.0):
    """Keeps the capture of a read that lost numbers (one file, overwritten) so it can be fixed."""
    if not (res.get("hovered_damaged") or res.get("skipped")):
        return
    now = time.time()
    if now - _last_saved[0] < every:
        return
    _last_saved[0] = now
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "failed_read.bgra"), "wb") as fh:
            fh.write(b"%d %d\n" % (w, h))
            fh.write(bytes(px))
    except OSError as e:
        log_error("save failed read", e)


class Sampler:
    """Text colour inside a line's box of a BGRA image: average bright colour + red count."""

    def __init__(self, px, w, h):
        self.px, self.w, self.h = px, w, h

    def __call__(self, line):
        px, w = self.px, self.w
        x0, y0 = max(0, int(line["x"])), max(0, int(line["y"]))
        x1, y1 = min(w, int(line["x"] + line["w"])), min(self.h, int(line["y"] + line["h"]))
        tot, n, red = [0, 0, 0], 0, 0
        for y in range(y0, y1):
            row = y * w
            for x in range(x0, x1):
                i = (row + x) * 4
                b, g, r = px[i], px[i + 1], px[i + 2]
                if r > 150 and g < 90 and b < 90:
                    red += 1
                elif max(r, g, b) > 140:
                    tot[0] += r
                    tot[1] += g
                    tot[2] += b
                    n += 1
        n = n or 1
        return (tot[0] // n, tot[1] // n, tot[2] // n), red


class ScreenReader:
    """Reads the screen exactly once per read() - call it only for a manual key press."""

    def __init__(self, capture, ocr, foreground, cursor, exclude, q, sampler=Sampler):
        self.capture, self.ocr, self.foreground = capture, ocr, foreground
        self.cursor, self.exclude, self.q, self.sampler = cursor, exclude, q, sampler

    def read(self):
        try:
            if not self.foreground():
                self.q.put(("info", "Screen read: switch to the game, hover an item, then press the key."))
                return
            frame = self.capture()
            if not frame:
                self.q.put(("info", "Screen read: couldn't capture the game window."))
                return
            px, w, h, ox, oy = frame
            lines = repair(self.ocr(px, w, h), px, w, h, self.ocr)
            ex, cur = self.exclude(), self.cursor()
            if ex:
                ex = (ex[0] - ox, ex[1] - oy, ex[2] - ox, ex[3] - oy)
            lines = second_look(lines, px, w, h, self.ocr, ex)
            if cur:
                cur = (cur[0] - ox, cur[1] - oy)
            res = read_screen(lines, self.sampler(px, w, h), cur, ex)
            save_failed_frame(px, w, h, res)
            if not res["hovered"]:
                self.q.put(("info", "Screen read: no item tooltip on screen. Hover an item, then press the key."))
                return
            self.q.put(("screen", res))
        except Exception as e:
            log_error("screen read", e)
            self.q.put(("error", "Screen read failed: %s" % str(e)[:80]))


# --------------------------------------------------------------------------- #
#  Windows parts: which window is in front, screen capture, OCR
# --------------------------------------------------------------------------- #
_GAME_EXE = re.compile(r"pathofexile", re.I)


def _win32():
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    g = ctypes.WinDLL("gdi32", use_last_error=True)
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u.GetDC.argtypes = [wintypes.HWND]
    u.GetDC.restype = wintypes.HDC
    u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                             ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    g.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g.CreateCompatibleDC.restype = wintypes.HDC
    g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g.SelectObject.restype = wintypes.HGDIOBJ
    g.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    g.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g.DeleteDC.argtypes = [wintypes.HDC]
    return ctypes, wintypes, u, k, g


class _Screen:
    def __init__(self):
        self.ctypes, self.wt, self.u, self.k, self.g = _win32()
        self._exe = {}

    def game_window(self):
        """The game's window handle if the game is the window in front, else None."""
        hwnd = self.u.GetForegroundWindow()
        if not hwnd:
            return None
        if hwnd not in self._exe:
            pid = self.wt.DWORD()
            self.u.GetWindowThreadProcessId(hwnd, self.ctypes.byref(pid))
            name = ""
            h = self.k.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = self.ctypes.create_unicode_buffer(520)
                size = self.wt.DWORD(520)
                if self.k.QueryFullProcessImageNameW(h, 0, buf, self.ctypes.byref(size)):
                    name = buf.value.rsplit("\\", 1)[-1]
                self.k.CloseHandle(h)
            self._exe[hwnd] = bool(_GAME_EXE.search(name))
        return hwnd if self._exe[hwnd] else None

    def cursor(self):
        pt = self.wt.POINT()
        return (pt.x, pt.y) if self.u.GetCursorPos(self.ctypes.byref(pt)) else None

    def capture(self, hwnd):
        """The window's client area as (BGRA bytes, w, h, screen_x, screen_y)."""
        c, wt, u, g = self.ctypes, self.wt, self.u, self.g
        rc = wt.RECT()
        if not u.GetClientRect(hwnd, c.byref(rc)):
            return None
        w, h = rc.right - rc.left, rc.bottom - rc.top
        if w < 50 or h < 50:
            return None
        pt = wt.POINT(0, 0)
        u.ClientToScreen(hwnd, c.byref(pt))
        screen = u.GetDC(None)
        mem = g.CreateCompatibleDC(screen)
        bmp = g.CreateCompatibleBitmap(screen, w, h)
        old = g.SelectObject(mem, bmp)
        try:
            g.BitBlt(mem, 0, 0, w, h, screen, pt.x, pt.y, 0x00CC0020)       # SRCCOPY

            class BITMAPINFOHEADER(c.Structure):
                _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                            ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                            ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                            ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                            ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]
            bi = BITMAPINFOHEADER(c.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            buf = c.create_string_buffer(w * h * 4)
            if not g.GetDIBits(mem, bmp, 0, h, buf, c.byref(bi), 0):          # DIB_RGB_COLORS
                return None
            return buf.raw, w, h, pt.x, pt.y
        finally:
            g.SelectObject(mem, old)
            g.DeleteObject(bmp)
            g.DeleteDC(mem)
            u.ReleaseDC(None, screen)


class _Ocr:
    def __init__(self):
        import asyncio
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.storage.streams import DataWriter
        self._mods = (BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap, DataWriter)
        self.engine = OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise RuntimeError("no OCR language installed")
        self.loop = asyncio.new_event_loop()

    def __call__(self, px, w, h):
        alpha, fmt, sbmp, writer = self._mods
        dw = writer()
        dw.write_bytes(px)
        bmp = sbmp.create_copy_from_buffer(dw.detach_buffer(), fmt.BGRA8, w, h, alpha.IGNORE)
        res = self.loop.run_until_complete(self.engine.recognize_async(bmp))
        out = []
        for line in res.lines:
            rs = [wd.bounding_rect for wd in line.words]
            if not rs:
                continue
            x0, y0 = min(r.x for r in rs), min(r.y for r in rs)
            x1, y1 = max(r.x + r.width for r in rs), max(r.y + r.height for r in rs)
            out.append({"text": line.text, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0})
        return out


class Recovering:
    """Calls an OCR engine made by factory(); after a failure the next call makes a new one.

    Windows' OCR can fail with e.g. "bad allocation"; a fresh engine usually works again.
    """

    def __init__(self, factory):
        self.factory = factory
        self.engine = None

    def __call__(self, px, w, h):
        if self.engine is None:
            self.engine = self.factory()
        try:
            return self.engine(px, w, h)
        except Exception:
            self.engine = None
            raise


class _Worker:
    """Waits for key presses; each request() is one screen read. Never reads on its own."""

    def __init__(self, q, exclude):
        self.q, self.exclude = q, exclude
        self._requests = queue.Queue(maxsize=1)
        threading.Thread(target=self._run, daemon=True).start()

    def request(self):
        try:
            self._requests.put_nowait(True)
        except queue.Full:
            pass                                   # a read is already waiting: one is enough

    def _run(self):
        reader = None
        while True:
            self._requests.get()                   # blocks until a key press
            if reader is None:
                try:
                    reader = self._make_reader()
                except Exception as e:
                    log_error("screen read start", e)
                    self.q.put(("error", "Screen read can't start: Windows text recognition isn't "
                                         "available (%s). Ctrl+Alt+C still works." % str(e)[:60]))
                    continue
            reader.read()

    def _make_reader(self):
        screen, ocr = _Screen(), Recovering(_Ocr)
        ocr(b"\0" * 4 * 64 * 64, 64, 64)             # fail now if OCR isn't available
        state = {"hwnd": None}

        def foreground():
            state["hwnd"] = screen.game_window()
            return state["hwnd"] is not None

        return ScreenReader(lambda: screen.capture(state["hwnd"]), ocr, foreground,
                            screen.cursor, self.exclude, self.q)


def start_reader(q, exclude):
    """The screen reader for the hotkey; exclude() -> the overlay's (x0, y0, x1, y1), or None."""
    if sys.platform != "win32":
        return None
    return _Worker(q, exclude)
