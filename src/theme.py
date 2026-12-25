"""Design tokens for the overlay: colours, fonts, spacing. No GUI imports.

Every text colour is checked (tests/test_app.py) against WCAG 2.2 contrast on the
background *as seen over a white game scene* at the lowest opacity the menu offers,
because the window is translucent. AA (4.5:1) for the normal theme, AAA (7:1) for
high contrast.
"""
import sys

MIN_FONT, MAX_FONT, DEFAULT_FONT = 8, 20, 11
OPACITY_CHOICES = (1.0, 0.95, 0.9, 0.85)

SPACE = {"xs": 2, "sm": 4, "md": 8, "lg": 12}    # pixels

PALETTES = {
    "dark": {
        "bg": "#111318",          # panel
        "surface": "#181b21",     # header / footer
        "border": "#2c313c",
        "button": "#262a33",
        "button_hover": "#323845",
        "fg": "#e9ebef",
        "dim": "#bfc5d0",
        "good": "#72e3a0",
        "bad": "#ffa3a3",
        "warn": "#f6d06a",
        "val": "#a6d3ff",
        "title": "#f5dba6",
        "h": "#ffffff",
        "accent": "#a5c2ff",
        "focus": "#ffd166",
        "neutral": "#4a5162",     # status strip when there's no verdict (decorative)
        "button_ring": None,      # buttons are told apart by their fill
    },
    "high_contrast": {
        "bg": "#000000",
        "surface": "#000000",
        "border": "#ffffff",
        "button": "#000000",
        "button_hover": "#1a1a1a",
        "fg": "#ffffff",
        "dim": "#e6e6e6",
        "good": "#5dff9b",
        "bad": "#ffa8a8",
        "warn": "#ffff3d",
        "val": "#5ef2ff",
        "title": "#ffffff",
        "h": "#ffffff",
        "accent": "#5ef2ff",
        "focus": "#ffff00",
        "neutral": "#ffffff",
        "button_ring": "#ffffff", # fill == background here, so outline every button
    },
}

_UI_FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "Helvetica", "Arial")
_MONO_FAMILIES = ("Cascadia Mono", "Cascadia Code", "Consolas", "Courier New")


def palette(high_contrast=False):
    return dict(PALETTES["high_contrast" if high_contrast else "dark"])


# ---------------------------------------------------------------- contrast (WCAG 2.2)
def _rgb(hex_colour):
    h = hex_colour.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(hex_colour):
    def ch(c):
        c /= 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(c) for c in _rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return round((la + 0.05) / (lb + 0.05), 2)


def composite(front, back, alpha):
    """Colour seen when `front` at opacity `alpha` sits over `back`."""
    f, b = _rgb(front), _rgb(back)
    return "#%02x%02x%02x" % tuple(round(fc * alpha + bc * (1 - alpha)) for fc, bc in zip(f, b))


# ---------------------------------------------------------------- type
def clamp_font_size(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return DEFAULT_FONT
    return max(MIN_FONT, min(MAX_FONT, n))


def _pick(preferred, families):
    for f in preferred:
        if f in families:
            return f
    return preferred[-1]


def fonts(size, families=None):
    """Font tuples for every text role at the given base size.

    families: the set of installed font names (tkinter.font.families()); None = assume
    the Windows defaults are present.
    """
    size = clamp_font_size(size)
    if families is None:
        families = set(_UI_FAMILIES + _MONO_FAMILIES)
    ui, mono = _pick(_UI_FAMILIES, families), _pick(_MONO_FAMILIES, families)
    return {
        "ui": (ui, size),
        "ui_bold": (ui, size, "bold"),
        "title": (ui, size + 3, "bold"),
        "heading": (ui, size + 1, "bold"),
        "body": (mono, size),
        "body_bold": (mono, size, "bold"),
        "small": (ui, max(MIN_FONT - 1, size - 1)),
        "icon": (ui, size + 2, "bold"),
    }


# ---------------------------------------------------------------- system
def system_high_contrast():
    """True when Windows' High Contrast (Contrast themes) is on. Never raises."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class HIGHCONTRAST(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwFlags", wintypes.DWORD),
                        ("lpszDefaultScheme", wintypes.LPWSTR)]
        hc = HIGHCONTRAST()
        hc.cbSize = ctypes.sizeof(HIGHCONTRAST)
        SPI_GETHIGHCONTRAST, HCF_HIGHCONTRASTON = 0x0042, 0x1
        ok = ctypes.WinDLL("user32").SystemParametersInfoW(
            SPI_GETHIGHCONTRAST, hc.cbSize, ctypes.byref(hc), 0)
        return bool(ok) and bool(hc.dwFlags & HCF_HIGHCONTRASTON)
    except Exception:
        return False
