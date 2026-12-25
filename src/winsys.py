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


WM_HOTKEY = 0x0312
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020     # mouse clicks fall through to the window below
WS_EX_LAYERED = 0x00080000         # needed for the above (and for opacity)
_USER32 = None


def user32():
    """Our own user32 handle with declared signatures (64-bit safe, last error kept)."""
    global _USER32
    if _USER32 is None:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        u.RegisterHotKey.restype = wintypes.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                  wintypes.UINT, wintypes.UINT]
        u.GetMessageW.restype = wintypes.BOOL
        u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u.GetWindowLongW.restype = wintypes.LONG
        u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
        u.SetWindowLongW.restype = wintypes.LONG
        u.GetClipboardSequenceNumber.argtypes = []
        u.GetClipboardSequenceNumber.restype = wintypes.DWORD
        _USER32 = u
    return _USER32


def register_hotkeys(bindings, register, q):
    """Registers each binding with register(id, mods, vk) -> bool. Returns {id: name}."""
    ids = {}
    for n, (name, combo) in enumerate(bindings.items(), start=1):
        mods, vk = parse_hotkey(combo)
        if vk is None:
            q.put(("error", "Hotkey %s (%s) is not a valid key; check settings.json" % (combo, name)))
        elif register(n, mods, vk):
            ids[n] = name
        else:
            q.put(("error", "Hotkey %s (%s) is taken by another app" % (combo, name)))
    return ids


def pump_messages(get_message, ids, q):
    """Runs the thread's message loop until WM_QUIT (0) or an error (-1)."""
    from ctypes import wintypes
    msg = wintypes.MSG()
    while True:
        ret = get_message(msg)
        if ret == 0:
            return
        if ret < 0:
            q.put(("error", "Hotkeys stopped working (Windows message error); restart the overlay"))
            return
        if msg.message == WM_HOTKEY and msg.wParam in ids:
            q.put(("hotkey", ids[msg.wParam]))


def start_hotkeys(bindings, q):
    """bindings: {name: "F6"}; posts name into q when pressed. Windows only."""
    if sys.platform != "win32":
        return
    import ctypes

    def run():
        u = user32()
        ids = register_hotkeys(bindings, lambda n, mods, vk: u.RegisterHotKey(None, n, mods, vk), q)
        pump_messages(lambda m: u.GetMessageW(ctypes.byref(m), None, 0, 0), ids, q)

    threading.Thread(target=run, daemon=True).start()


def set_click_through(hwnd, on, user=None):
    """Lets mouse clicks pass through the window to the game (on) or not (off)."""
    if user is None:
        if sys.platform != "win32" or not hwnd:
            return False
        user = user32()
    style = user.GetWindowLongW(hwnd, GWL_EXSTYLE) | WS_EX_LAYERED
    style = (style | WS_EX_TRANSPARENT) if on else (style & ~WS_EX_TRANSPARENT)
    user.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
    return True


def clipboard_seq():
    if sys.platform == "win32":
        return user32().GetClipboardSequenceNumber()
    return None



