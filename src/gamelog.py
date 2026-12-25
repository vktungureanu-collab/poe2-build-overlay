"""Follows PoE2's logs/Client.txt to know which act the player is in."""
import os

from core import log_error
import re
import sys

# --------------------------------------------------------------------------- #
#  Game log (Client.txt) -> current act
# --------------------------------------------------------------------------- #
_AREA = re.compile(r'Generating level (\d+) area "([^"]+)"')
_LEVELUP = re.compile(r": (.+?) \((\w+)\) is now level (\d+)")


def find_client_log(configured=""):
    if configured and os.path.isfile(configured):
        return configured
    roots = []
    if sys.platform == "win32":
        try:
            import winreg
            for hive, sub in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                              (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                roots.append(winreg.QueryValueEx(k, name)[0])
                            except OSError:
                                pass
                except OSError:
                    pass
        except ImportError:
            pass
    roots += [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]
    libraries = []
    for r in roots:
        r = os.path.normpath(r)
        if r not in libraries:
            libraries.append(r)
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        try:
            with open(vdf, encoding="utf-8", errors="ignore") as fh:
                for m in re.finditer(r'"path"\s+"([^"]+)"', fh.read()):
                    lib = os.path.normpath(m.group(1).replace("\\\\", "\\"))
                    if lib not in libraries:
                        libraries.append(lib)
        except OSError:
            pass
    candidates = [os.path.join(l, "steamapps", "common", "Path of Exile 2", "logs", "Client.txt")
                  for l in libraries]
    for drive in "CDEFG":
        candidates.append(drive + r":\SteamLibrary\steamapps\common\Path of Exile 2\logs\Client.txt")
    candidates += [r"C:\Program Files (x86)\Grinding Gear Games\Path of Exile 2\logs\Client.txt",
                   r"C:\Program Files\Grinding Gear Games\Path of Exile 2\logs\Client.txt"]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def area_to_act(area_id):
    """'G2_4' -> 2, 'G1_town' -> 1, 'C_G1_1' -> 4 (old cruel), 'MapBluff' -> 'endgame'."""
    a = area_id.strip()
    low = a.lower()
    if "hideout" in low:
        return None
    m = re.match(r"^(C_)?G(\d+)_", a)
    if m:
        act = int(m.group(2))
        return act + 3 if m.group(1) else act
    if low.startswith("map"):
        return "endgame"
    return None


class LogWatcher:
    """Tails Client.txt. poll() returns a list of ("act", n|"endgame") / ("level", n, name)."""

    def __init__(self, path):
        self.path = path
        self.pos = None

    def _events(self, text):
        out = []
        for line in text.splitlines():
            m = _AREA.search(line)
            if m:
                act = area_to_act(m.group(2))
                if act is not None:
                    out.append(("act", act))
                continue
            m = _LEVELUP.search(line)
            if m:
                out.append(("level", int(m.group(3)), m.group(1)))
        return out

    def initial(self):
        """Last known act from the end of the log (does not move the read position)."""
        try:
            size = os.path.getsize(self.path)
            with open(self.path, "rb") as fh:
                fh.seek(max(0, size - 4 * 1024 * 1024))
                text = fh.read().decode("utf-8", errors="ignore")
            self.pos = size
        except (OSError, MemoryError) as e:     # locked file, or Windows out of memory
            if isinstance(e, MemoryError):
                log_error("read Client.txt", "out of memory; starting without the current act")
            return []
        ev = self._events(text)
        last_act = next((e for e in reversed(ev) if e[0] == "act"), None)
        return [last_act] if last_act else []

    def poll(self):
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return []
        if self.pos is None or size < self.pos:      # first run or log was cleared
            self.pos = size
            return []
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.pos)
                data = fh.read(size - self.pos)
        except OSError:            # locked or being rotated: try again next poll
            return []
        cut = data.rfind(b"\n")
        if cut < 0:
            return []
        self.pos += cut + 1
        return self._events(data[:cut + 1].decode("utf-8", errors="ignore"))


def variant_for_act(variants, act):
    """Pick the variant label for a game act (highest 'Act N' <= act; endgame variant for maps)."""
    labels = [v["label"] for v in variants]
    if act == "endgame":
        end = [l for l in labels if "endgame" in l.lower()]
        return end[0] if end else (labels[-1] if labels else None)
    best = None
    for l in labels:
        m = re.match(r"act\s*(\d+)", l.lower())
        if m and int(m.group(1)) <= act:
            best = l
    if best is None:
        start = [l for l in labels if l.lower().startswith("starter")]
        best = start[0] if start else None
    return best

