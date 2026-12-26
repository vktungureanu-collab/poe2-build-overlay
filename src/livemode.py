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


def fix_framed(text):
    """Puts back the words a keyword frame garbles: damage types, and 'RARITY OF ITEMS' before FOUND."""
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
    return cls, ilvl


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
        body, prev, worn, wset = [], anchor, False, None
        for l in lines[i + 1:]:
            if l["y"] - (prev["y"] + prev["h"]) > lh * 3:
                break                                   # a big gap ends the tooltip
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
        tips.append({"names": names, "cls": cls, "body": body, "requires": req, "ilvl": ilvl,
                     "worn": worn, "weapon_set": wset, "box": box, "damaged": bool(lost),
                     "lost": lost})
    return tips


def _lost_number(line):
    t = line["text"].strip().upper()
    return bool(_LOST_NUMBER.search(_norm(t))) and not _PROP.match(t)


# (enlarge, grey + contrast, room on the left), tried in order until one reads the number
_TRIES = ((3, False, 140), (2, False, 140), (4, False, 140), (3, True, 140), (2, True, 140), (6, False, 100))


def _crop(px, w, h, line, scale, grey, pad=140):
    """The line's area (plus room on the left, where the lost number sits), enlarged."""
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


def repair(lines, px, w, h, ocr, most=30):   # three ring tooltips can lose 15+
    """Re-read the lines whose number OCR dropped ("TO FIRE RESISTANCE"), cropped and enlarged.

    Tries a few clean-ups and keeps the first read that is one line, ends in the same word and
    now has its number. Lines that stay unreadable are left as they are (and marked damaged).
    """
    out, done = [], 0
    for l in lines or []:
        if done < most and _lost_number(l) and not _FLAVOUR.search(_norm(l["text"])):
            done += 1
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
        out.append(l)
    return out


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
    if len(tips) == 1:
        hovered = tips[0]
    elif cursor:
        hovered = min(tips, key=lambda t: _distance(cursor, t["box"]))
    else:
        hovered = max(tips, key=lambda t: t["box"][0])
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


_last_saved = [0.0]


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
