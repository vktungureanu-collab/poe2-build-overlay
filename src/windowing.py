"""Window placement and size rules (no GUI imports): snapping, staying on screen, width.

Areas are monitor work areas as (left, top, right, bottom), taskbar excluded.
"""
import sys

MIN_WIDTH, MAX_WIDTH, DEFAULT_WIDTH = 320, 1400, 430
MIN_COLUMNS = 30
TEXT_PAD_COLS = 4          # text padding + side strips, in character columns
SNAP_PX = 16               # how close to an edge before the window sticks to it


def clamp_width(px):
    try:
        px = int(px)
    except (TypeError, ValueError):
        return DEFAULT_WIDTH
    return max(MIN_WIDTH, min(MAX_WIDTH, px))


def width_to_columns(px, char_px):
    return max(MIN_COLUMNS, clamp_width(px) // max(1, int(char_px)) - TEXT_PAD_COLS)


def _area_for(x, y, w, h, areas):
    """The work area holding the window's centre, else the nearest one."""
    cx, cy = x + w / 2.0, y + h / 2.0
    for a in areas:
        if a[0] <= cx < a[2] and a[1] <= cy < a[3]:
            return a

    def dist(a):
        dx = max(a[0] - cx, 0, cx - a[2])
        dy = max(a[1] - cy, 0, cy - a[3])
        return dx * dx + dy * dy
    return min(areas, key=dist)


def snap(x, y, w, h, areas, threshold=SNAP_PX):
    """Sticks the window to the edges of its monitor's work area when it's close."""
    if not areas:
        return x, y
    left, top, right, bottom = _area_for(x, y, w, h, areas)
    if abs(x - left) <= threshold:
        x = left
    elif abs(x + w - right) <= threshold:
        x = right - w
    if abs(y - top) <= threshold:
        y = top
    elif abs(y + h - bottom) <= threshold:
        y = bottom - h
    return x, y


CORNERS = ("upper_left", "upper_right", "lower_left", "lower_right")


def corner_position(corner, w, h, area):
    """Top-left (x, y) that puts a w x h window in a corner of the work area."""
    left, top, right, bottom = area
    x = right - w if corner.endswith("right") else left
    y = bottom - h if corner.startswith("lower") else top
    return x, y


def _on_some_monitor(px, y, areas):
    return any(a[0] <= px < a[2] and a[1] <= y <= a[3] - 30 for a in areas)


def keep_visible(x, y, w, h, areas):
    """Moves the window back onto a monitor unless both ends of its title bar are on one.

    Both ends matter: dragging is on the left of the bar, the buttons are on the right.
    The two ends may be on different monitors.
    """
    if not areas:
        return x, y
    if _on_some_monitor(x, y, areas) and _on_some_monitor(x + w - 1, y, areas):
        return x, y
    left, top, right, bottom = _area_for(x, y, w, h, areas)
    x = max(left, min(x, right - w))          # wider than the screen: left edge wins
    y = max(top, min(y, bottom - h))
    return x, y


def monitor_areas():
    """Work areas of all connected monitors. Never raises; falls back to 1920x1080."""
    fallback = [(0, 0, 1920, 1080)]
    if sys.platform != "win32":
        return fallback
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        u = ctypes.WinDLL("user32")
        areas = []
        Proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                  ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

        def cb(hmon, _hdc, _rect, _data):
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if u.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                r = mi.rcWork
                areas.append((r.left, r.top, r.right, r.bottom))
            return True
        u.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.c_void_p, Proc, wintypes.LPARAM]
        u.EnumDisplayMonitors(None, None, Proc(cb), 0)
        return [a for a in areas if a[2] > a[0] and a[3] > a[1]] or fallback
    except Exception:
        return fallback
