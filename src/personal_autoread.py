"""Optional add-on: automatic screen reading. Included in the installer, off until switched on
in the overlay's ⋯ menu.

Reads item tooltips off the screen automatically, without a key press, while the game is in
front: hover an item and it's compared; hold Shift and the worn item shown next to it is saved.

GGG's third-party policy says: "Reading from the screen or clipboard may only be performed
once per manual key press." This add-on breaks that rule. Its owner chose to use it on their
own account, for their own use only. It is off until switched on in the overlay's menu.
"""
import threading
import time
import zlib

import livemode
from core import SETTINGS_PATH, log_error, save_json

POLL_SECS = 0.4
PANEL_SECS = 3.0                # a panel seen counts as open this long (while tooltips show)
WARNING = (
    "Automatic screen reading reads the game screen a few times a second, without a key press.\n\n"
    "GGG's third-party policy says: \"Reading from the screen or clipboard may only be performed "
    "once per manual key press.\" Using this breaks that rule, and your PoE account is the one at "
    "risk.\n\nCtrl+Alt+V does the same once per key press and stays within the rules.\n\n"
    "Turn automatic reading on anyway?")


class AutoReader:
    """One look at the screen per tick(); posts ("screen_auto", result) for each new view."""

    def __init__(self, capture, ocr, foreground, cursor, exclude, q, sampler=livemode.Sampler):
        self.capture, self.ocr, self.foreground = capture, ocr, foreground
        self.cursor, self.exclude, self.q, self.sampler = cursor, exclude, q, sampler
        self._sig = None
        self._last = None
        self._cache = {}                # re-read lines, kept while the same tooltip is up
        self._panel_until = 0.0         # a panel seen recently: don't look for it again

    def tick(self):
        try:
            if not self.foreground():
                return
            frame = self.capture()
            if not frame:
                return
            px, w, h, ox, oy = frame
            sig = zlib.crc32(px[::97])
            if sig == self._sig:
                return                                  # nothing moved: skip the OCR
            self._sig = sig
            raw = self.ocr(px, w, h)
            ex, cur = self.exclude(), self.cursor()
            if ex:
                ex = (ex[0] - ox, ex[1] - oy, ex[2] - ox, ex[3] - oy)
            if not livemode.worth_reading(raw, ex):
                self._last = None                       # no tooltip: nothing more to do
                self._panel_until = 0.0
                return
            now = time.monotonic()
            if now >= self._panel_until:
                if not livemode.inventory_open(raw, px, w, h, self.ocr, ex):
                    self._last = None                   # an item on the ground: not yours yet
                    return
                self._panel_until = now + PANEL_SECS
            lines = livemode.repair(raw, px, w, h, self.ocr, cache=self._cache)
            lines = livemode.second_look(lines, px, w, h, self.ocr, ex, cache=self._cache)
            if cur:
                cur = (cur[0] - ox, cur[1] - oy)
            res = livemode.read_screen(lines, self.sampler(px, w, h), cur, ex)
            livemode.save_failed_frame(px, w, h, res)
            if not res["hovered"]:
                self._last = None                       # tooltip gone: the same item may come back
                return
            key = (res["hovered"], tuple(t for t, _ in res["worn"]))
            if key != self._last:
                self._last = key
                self.q.put(("screen_auto", res))
        except Exception as e:
            log_error("auto read", e)


class _Loop:
    def __init__(self, q, exclude):
        self.q, self.exclude = q, exclude
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        try:
            screen, ocr = livemode._Screen(), livemode.Recovering(livemode._Ocr)
            ocr(b"\0" * 4 * 64 * 64, 64, 64)
        except Exception as e:
            log_error("auto read start", e)
            self.q.put(("error", "Auto read can't start: %s" % str(e)[:80]))
            return
        state = {"hwnd": None}

        def foreground():
            state["hwnd"] = screen.game_window()
            return state["hwnd"] is not None

        reader = AutoReader(lambda: screen.capture(state["hwnd"]), ocr, foreground, screen.cursor,
                            self.exclude, self.q)
        while not self._stop.is_set():
            reader.tick()
            self._stop.wait(POLL_SECS)


_running = None


def ask_ok(ov, text):
    from tkinter import messagebox
    return messagebox.askokcancel("Automatic screen reading", text, icon="warning", parent=ov.root)


def _start(ov):
    global _running
    stop()
    _running = _Loop(ov.q, ov.screen_rect)


def start(ov):
    """Called by the overlay once its window is up: resume if it was left on."""
    if ov.settings.get("auto_read"):
        _start(ov)


def stop(ov=None):
    global _running
    if _running:
        _running.stop()
        _running = None


def toggle(ov):
    on = not ov.settings.get("auto_read")
    if on and not ov.settings.get("auto_read_warned"):
        if not ask_ok(ov, WARNING):
            return
        ov.settings["auto_read_warned"] = True
    ov.settings["auto_read"] = on
    save_json(SETTINGS_PATH, ov.settings)
    if on:
        _start(ov)
    else:
        stop()
    ov.update_bar()
    ov.message("👁 Auto read on: hover items in game. Hold Shift to save what you wear."
               if on else "Auto read off. Ctrl+Alt+V still reads the screen once per press.", "val")


def add_menu(m, ov, check):
    check(m, "👁 Auto read (breaks GGG's key-press rule)", ov.settings.get("auto_read"),
          lambda: toggle(ov))
    m.add_separator()
