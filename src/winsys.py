"""Windows global hotkeys and clipboard change detection (no-ops elsewhere)."""
import sys
import threading

# --------------------------------------------------------------------------- #
#  Windows hotkeys + clipboard
# --------------------------------------------------------------------------- #
VK = {"F%d" % i: 0x6F + i for i in range(1, 25)}
VK.update({"INSERT": 0x2D, "HOME": 0x24, "END": 0x23, "PAGEUP": 0x21, "PAGEDOWN": 0x22,
           "PAUSE": 0x13, "SCROLLLOCK": 0x91})
MODS = {"ALT": 0x1, "CTRL": 0x2, "CONTROL": 0x2, "SHIFT": 0x4, "WIN": 0x8}


def parse_hotkey(s):
    parts = [p.strip().upper() for p in s.replace("-", "+").split("+") if p.strip()]
    mods, vk = 0x4000, None   # MOD_NOREPEAT
    for p in parts:
        if p in MODS:
            mods |= MODS[p]
        elif p in VK:
            vk = VK[p]
        elif len(p) == 1 and p.isalnum():
            vk = ord(p)
    return mods, vk


def start_hotkeys(bindings, q):
    """bindings: {name: "F6"}; posts name into q when pressed. Windows only."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    def run():
        user32 = ctypes.windll.user32
        ids = {}
        for n, (name, combo) in enumerate(bindings.items(), start=1):
            mods, vk = parse_hotkey(combo)
            if vk and user32.RegisterHotKey(None, n, mods, vk):
                ids[n] = name
            else:
                q.put(("error", "Hotkey %s (%s) is taken by another app" % (combo, name)))
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312 and msg.wParam in ids:   # WM_HOTKEY
                q.put(("hotkey", ids[msg.wParam]))

    threading.Thread(target=run, daemon=True).start()


def clipboard_seq():
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.GetClipboardSequenceNumber()
    return None



