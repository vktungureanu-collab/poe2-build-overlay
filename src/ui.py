"""The overlay window."""
import os
import queue
import sys
import threading
import time
import webbrowser

import gamelog
import importer
import updater
from core import (BUILDS_DIR, DEFAULT_SETTINGS, EQUIPPED_PATH, SETTINGS_PATH, build_overview,
                  build_report, compact_lines, tidy_lines, DETAILS,
                  ensure_data_dir, list_builds, resource_dir, load_build, load_json, log_error, parse_item, save_json, SLOT_LABELS, worn_slot)
from version import __version__
from winsys import clipboard_seq, set_click_through, start_hotkeys

import livemode


def load_plugin(name="personal_autoread"):
    """The optional auto read add-on (a module with start/stop/add_menu), or None if absent."""
    try:
        import importlib
        mod = importlib.import_module(name)
    except ImportError:
        return None
    except Exception as e:
        log_error("plugin %s" % name, e)
        return None
    return mod if all(hasattr(mod, f) for f in ("start", "stop", "add_menu")) else None
import theme
import windowing

TEXT_TAGS = ("fg", "dim", "good", "bad", "warn", "val", "title", "h", "accent")
_VERDICT_WORDS = ("GRADE", "MIXED", "fit for", "Meets", "Poor fit", "Good fit")


def verdict_state(lines):
    """'good' / 'bad' / 'warn' from the report's verdict line, else None."""
    for txt, tag in reversed(lines):
        if tag in ("good", "bad", "warn") and any(w in txt for w in _VERDICT_WORDS):
            return tag
    return None


class Tooltip:
    """Small hint shown on mouse hover or keyboard focus; names the hotkey too."""

    def __init__(self, ui, widget, text):
        self.ui, self.widget, self.text, self.tip = ui, widget, text, None
        for ev in ("<Enter>", "<FocusIn>"):
            widget.bind(ev, self.show, add="+")
        for ev in ("<Leave>", "<FocusOut>", "<ButtonPress>"):
            widget.bind(ev, self.hide, add="+")

    def show(self, _e=None):
        if self.tip or not self.text:
            return
        tk, C = self.ui.tk, self.ui.C
        self.tip = tk.Toplevel(self.widget)
        self.tip.overrideredirect(True)
        self.tip.attributes("-topmost", True)
        x = self.widget.winfo_rootx()
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip.geometry("+%d+%d" % (x, y))
        tk.Label(self.tip, text=self.text, bg=C["surface"], fg=C["fg"], font=self.ui.F["small"],
                 padx=8, pady=4, highlightthickness=1, highlightbackground=C["border"]).pack()

    def hide(self, _e=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


class Overlay:
    def __init__(self):
        import tkinter as tk
        self.tk = tk
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
        ensure_data_dir()
        self.settings = load_json(SETTINGS_PATH, DEFAULT_SETTINGS)
        self.equipped = load_json(EQUIPPED_PATH, {})
        self.builds = list_builds()
        if self.settings["build"] not in self.builds:
            self.settings["build"] = self.builds[0] if self.builds else None
        self.variants = []
        self.load_current_build()
        self.last_item = None
        self.last_slots = []
        self.last_seq = None
        self.last_text = None
        self.visible = True
        self.summary = ""
        self.update_info = None
        self.busy = False
        self.q = queue.Queue()

        root = self.root = tk.Tk()
        root.title("PoE2 Build Overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.geometry("+%d+%d" % (self.settings["x"], self.settings["y"]))
        ico = os.path.join(resource_dir(), "assets", "icon.ico")
        try:
            root.iconbitmap(ico)
        except Exception:
            pass
        self.view = "item"
        self.verdict = None
        self.pointer_inside = False
        self._collapse_timer = None
        self.reader = None
        self.plugin = load_plugin()
        self._rect = None
        self.build_ui()
        self._bind_keys()

        start_hotkeys({"toggle": self.settings["hotkey_toggle"],
                       "equip": self.settings["hotkey_equip"],
                       "next_variant": self.settings["hotkey_next_variant"],
                       "collapse": self.settings["hotkey_collapse"],
                       "overview": self.settings.get("hotkey_overview", "F10"),
                       "lock": self.settings.get("hotkey_lock", "Ctrl+Alt+L"),
                       "read": self.settings.get("hotkey_read", "Ctrl+Alt+V")}, self.q)
        self.log = None
        self.log_status = ""
        self.setup_log()
        self.dl_watch = importer.DownloadsWatcher() if self.settings.get("watch_downloads") else None
        self.update_bar()
        self.show_welcome()
        if self.settings.get("collapsed"):
            self.settings["collapsed"] = False
            self.toggle_collapse()
        if self.settings.get("check_updates", True):
            self.run_bg(self._bg_check_update, quiet=True)
        root.after(150, self._after_mapped)
        root.after(250, self.poll)
        root.after(1000, self.poll_log)
        root.after(2000, self.poll_downloads)

    # ---------------------------------------------------------------- look & feel
    def build_ui(self):
        """(Re)creates every widget from the current theme, text size and contrast mode."""
        tk, s, root = self.tk, self.settings, self.root
        s["font_size"] = theme.clamp_font_size(s.get("font_size"))
        hc = bool(s.get("high_contrast")) or theme.system_high_contrast()
        self.C = C = theme.palette(hc)
        try:
            import tkinter.font as tkfont
            families = set(tkfont.families(root))
        except Exception:
            families = None
        self.F = F = theme.fonts(s["font_size"], families)
        fs = s["font_size"]
        for w in root.winfo_children():
            w.destroy()
        # never more see-through than the contrast checks allow; solid in high contrast
        opacity = 1.0 if hc else max(min(theme.OPACITY_CHOICES), float(s.get("opacity") or 1.0))
        root.attributes("-alpha", opacity)
        root.configure(bg=C["border"])                      # 1 px frame round the window
        frame = self.frame = tk.Frame(root, bg=C["bg"])
        frame.pack(fill="both", expand=True, padx=1, pady=1)

        top = self.top = tk.Frame(frame, bg=C["surface"])
        top.pack(fill="x")
        self.menu_btn = self.make_button(top, "⋯", self.open_menu_from_button,
                                         "Menu  (right-click anywhere · Shift+F10)", kind="icon")
        self.menu_btn.pack(side="right", padx=(2, 4), pady=1)
        self.fold_btn = self.make_button(top, "▾", self.toggle_collapse,
                                         "Collapse / expand  (%s · Esc)" % s["hotkey_collapse"], kind="icon")
        self.fold_btn.pack(side="right", pady=1)
        self.update_btn = self.make_button(top, "", self.install_update,
                                           "Download, verify and install the update", kind="primary")
        self.bar = tk.Label(top, text="", bg=C["surface"], fg=C["title"], font=F["ui_bold"],
                            anchor="w", padx=8, pady=3, cursor="fleur")
        self.bar.pack(side="left", fill="x", expand=True)
        self.bar.bind("<Double-Button-1>", lambda e: self.toggle_collapse())
        Tooltip(self, self.bar, "Drag to move · double-click to collapse")

        # messages ("✔ Saved ...") get their own line below the report (packed when shown):
        # anything that moves the report text can leave stale pixels on this see-through window
        self.status = tk.Label(frame, text="", bg=C["bg"], fg=C["dim"], font=F["small"], anchor="w",
                               justify="left", padx=8, pady=1, wraplength=max(200, s.get("width", 360) - 20))
        self._msgs = []
        self.body = tk.Frame(frame, bg=C["bg"])
        self.body.pack(fill="both", expand=True)
        self.strip = tk.Frame(self.body, bg=C["neutral"], width=4)   # verdict colour at a glance
        self.strip.pack(side="left", fill="y")
        s["width"] = windowing.clamp_width(s.get("width"))
        self.grip = tk.Frame(self.body, bg=C["border"], width=5, cursor="sb_h_double_arrow")
        self.grip.pack(side="right", fill="y")
        self.grip.bind("<ButtonPress-1>", self.resize_start)
        self.grip.bind("<B1-Motion>", self.resize_move)
        self.grip.bind("<ButtonRelease-1>", self.resize_end)
        Tooltip(self, self.grip, "Drag to resize the width")
        self.text = tk.Text(self.body, bg=C["bg"], fg=C["fg"], bd=0, highlightthickness=0,
                            font=F["body"], wrap="word", padx=6, pady=3, spacing1=0, spacing3=0,
                            width=windowing.width_to_columns(s["width"], self._char_px()), height=6,
                            cursor="arrow", takefocus=0, insertwidth=0,
                            selectbackground=C["button_hover"], selectforeground=C["fg"])
        self.text.pack(side="left", fill="both", expand=True)
        for tag in TEXT_TAGS:
            self.text.tag_configure(tag, foreground=C[tag])
        self.text.tag_configure("title", font=F["title"], spacing3=1)
        self.text.tag_configure("h", font=F["body_bold"])
        self.text.tag_configure("headline", font=F["heading"], spacing1=0, spacing3=0)
        self.buttons = tk.Frame(frame, bg=C["surface"])
        self.buttons.pack(fill="x")

        self.bar.bind("<ButtonPress-1>", self.drag_start)
        self.bar.bind("<B1-Motion>", self.drag_move)
        self.bar.bind("<ButtonRelease-1>", self.drag_end)
        for w in (self.bar, self.text, top, frame, self.body, root):
            w.bind("<Button-3>", self.show_menu)

    def make_button(self, parent, text, command, tip=None, kind="secondary"):
        """Flat button with hover colour, a visible keyboard-focus ring, and Enter/Space."""
        tk, C, F = self.tk, self.C, self.F
        if kind == "primary":
            bg, hover, fg, font = C["accent"], C["focus"], C["bg"], F["ui_bold"]
        else:
            bg, hover = C["button"], C["button_hover"]
            fg = C["accent"] if kind == "accent" else C["fg"]
            font = F["icon"] if kind == "icon" else F["small"]
        # Tk on Windows ignores a Button's highlight ring, so the ring is a 2 px frame
        # around it: the focus colour when it has keyboard focus, else the resting outline.
        rest = C.get("button_ring") or parent["bg"]
        ring = tk.Frame(parent, bg=rest, padx=1, pady=1)
        b = tk.Button(ring, text=text, command=command, font=font, bg=bg, fg=fg,
                      activebackground=hover, activeforeground=fg, relief="flat", bd=0,
                      padx=5 if kind == "icon" else 7, pady=0 if kind == "icon" else 1,
                      cursor="hand2", takefocus=1, highlightthickness=0)
        b.pack()
        b.outer = ring
        # callers place the ring, not the bare button
        b.pack, b.pack_forget, b.winfo_ismapped = ring.pack, ring.pack_forget, ring.winfo_ismapped
        b.bind("<Enter>", lambda e: b.config(bg=hover))
        b.bind("<Leave>", lambda e: b.config(bg=bg))
        b.bind("<FocusIn>", lambda e: ring.config(bg=C["focus"]), add="+")
        b.bind("<FocusOut>", lambda e: ring.config(bg=rest), add="+")
        b.bind("<Return>", lambda e: b.invoke())
        b.bind("<KP_Enter>", lambda e: b.invoke())
        if tip:
            Tooltip(self, b, tip)
        return b

    def _bind_keys(self):
        """Keyboard access while the overlay has focus (click it, or Tab into it)."""
        r = self.root
        for seq in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            r.bind(seq, lambda e: self.change_font_size(+1))
        for seq in ("<Control-minus>", "<Control-KP_Subtract>"):
            r.bind(seq, lambda e: self.change_font_size(-1))
        r.bind("<Control-0>", lambda e: self.change_font_size(0))
        r.bind("<Escape>", lambda e: self.toggle_collapse())
        r.bind("<Shift-F10>", lambda e: self.open_menu_from_button())
        r.bind("<App>", lambda e: self.open_menu_from_button())
        # a borderless window doesn't take keyboard focus by itself on Windows
        r.bind_all("<ButtonPress-1>", lambda e: r.focus_force(), add="+")
        r.bind_all("<Enter>", self._track_pointer, add="+")
        r.bind_all("<Leave>", self._track_pointer, add="+")

    def _char_px(self):
        try:
            import tkinter.font as tkfont
            return tkfont.Font(root=self.root, font=self.F["body"]).measure("0") or 8
        except Exception:
            return 8

    def _remember_rect(self, _e=None):
        r = self.root
        try:
            x, y = r.winfo_rootx(), r.winfo_rooty()
            self._rect = (x, y, x + r.winfo_width(), y + r.winfo_height())
        except Exception:
            self._rect = None

    def screen_rect(self):
        """Where the overlay is, so live mode ignores its own text. Safe from any thread."""
        return self._rect

    # ---- screen read (one read per key press: GGG's overlay rule)
    def read_screen(self):
        if self.reader is None:
            self.reader = livemode.start_reader(self.q, exclude=self.screen_rect)
        if self.reader is None:
            self.message("Screen read only works on Windows.", "warn")
            return
        self.reader.request()

    def on_screen_read(self, res, auto=False):
        """Shows the hovered item and saves the items you wear that were on screen too.

        auto: read without a key press (personal add-on): update quietly, don't pop open.
        """
        saved = []
        variant = self.variant()
        for text, wset in res.get("worn") or []:
            item = parse_item(text)
            if not item:
                continue
            sid = worn_slot(item, variant, self.equipped, wset)
            if not sid:
                if item["class"].lower() == "rings":
                    self.message("Couldn't tell which hand %s is on: hold Shift over any ring in your "
                                 "bags to update both rings." % item["name"], "warn")
                else:
                    self.message("Couldn't tell which slot %s is in: hold Shift over a %s in your bags, "
                                 "or copy it and pick the slot." % (item["name"], item["class"].lower()),
                                 "warn")
                continue
            if self.equipped.get(sid) == text:
                continue
            self.equipped[sid] = text
            inv = sid.split(":")[0]
            saved.append("%s (%s)" % (item["name"], SLOT_LABELS.get(inv, inv)))
        if saved:
            save_json(EQUIPPED_PATH, self.equipped)
        hovered = parse_item(res.get("hovered") or "")
        if hovered and res.get("hovered_damaged"):
            log_error("screen read", "%s, unreadable: %s" % (hovered["name"], "; ".join(res.get("hovered_lost") or [])))
        if hovered and auto and res.get("hovered_damaged"):
            self.message("Couldn't read every number on %s, so the check wasn't updated. Move off it and "
                         "back, or press Ctrl+Alt+V." % hovered["name"], "warn")
            hovered = None
        if hovered:
            self.last_item = hovered
            self.view = "item"
            self.refresh()
            if not auto:
                if not self.visible and self.settings.get("auto_show_on_copy"):
                    self.toggle()
                self.on_new_item_shown()
            elif self.visible:                         # open for a few seconds, then back to the bar
                self.on_new_item_shown(self.settings.get("auto_peek_secs", 5))
        if saved:
            self.message("✔ Saved what you wear: " + ", ".join(saved), "good")
        if hovered and res.get("hovered_damaged"):
            self.message("Some numbers on %s couldn't be read, so this check may miss stats. "
                         "Hover it again to re-read." % hovered["name"], "warn")
        if res.get("skipped"):
            log_error("screen read", "didn't save, unreadable: " + "; ".join(res.get("lost") or res["skipped"]))
            self.message("Didn't save %s: some numbers couldn't be read, and wrong stats would be "
                         "saved. Hover again, or copy it (Ctrl+Alt+C) and press F7." % ", ".join(res["skipped"]),
                         "warn")

    def _after_mapped(self):
        """Once the window exists on screen: keep it reachable, then apply the lock."""
        try:
            r = self.root
            r.update_idletasks()
            x, y = windowing.keep_visible(r.winfo_x(), r.winfo_y(), r.winfo_width(),
                                          r.winfo_height(), windowing.monitor_areas())
            if (x, y) != (r.winfo_x(), r.winfo_y()):
                r.geometry("+%d+%d" % (x, y))
                self.settings["x"], self.settings["y"] = x, y
                save_json(SETTINGS_PATH, self.settings)
        except Exception as e:
            log_error("keep on screen", e)
        if self.settings.get("click_through"):
            set_click_through(self.window_handle(), True)
        self._remember_rect()
        self.root.bind("<Configure>", self._remember_rect, add="+")
        self.restart_collapse_timer()                 # open at start: fold back like after a copy
        if self.plugin:
            try:
                self.plugin.start(self)
            except Exception as e:
                log_error("plugin start", e)

    # ---- click-through lock
    def window_handle(self):
        try:
            return int(self.root.wm_frame(), 16)
        except Exception:
            return 0

    def toggle_click_through(self):
        on = not self.settings.get("click_through")
        self.settings["click_through"] = on
        set_click_through(self.window_handle(), on)
        save_json(SETTINGS_PATH, self.settings)
        self.update_bar()
        key = self.settings.get("hotkey_lock", "Ctrl+Alt+L")
        self.message(("🔒 Locked: clicks go through to the game. %s to unlock." if on else
                      "🔓 Unlocked: you can drag and click the overlay again (%s locks it).") % key,
                     "val")

    # ---- auto-collapse
    def _track_pointer(self, _e=None):
        try:
            w = self.root.winfo_containing(*self.root.winfo_pointerxy())
            self.pointer_inside = w is not None
        except Exception:
            self.pointer_inside = False

    def on_new_item_shown(self, secs=None):
        """A new item is on screen: open the panel, then fold back to the bar after secs."""
        if self._collapse_timer:
            self.root.after_cancel(self._collapse_timer)
            self._collapse_timer = None
        if secs is None:
            secs = self.settings.get("auto_collapse_secs") or 0
        if secs <= 0:
            return
        if self.settings.get("collapsed"):
            self.toggle_collapse()
        self._collapse_timer = self.root.after(int(secs * 1000), self._auto_collapse_due)

    def restart_collapse_timer(self):
        """If the panel is open, fold it back to the bar after the auto-collapse delay."""
        if self._collapse_timer:
            self.root.after_cancel(self._collapse_timer)
            self._collapse_timer = None
        secs = self.settings.get("auto_collapse_secs") or 0
        if secs > 0 and not self.settings.get("collapsed"):
            self._collapse_timer = self.root.after(int(secs * 1000), self._auto_collapse_due)

    def _auto_collapse_due(self):
        self._collapse_timer = None
        if self.pointer_inside:                       # still reading: check again shortly
            self._collapse_timer = self.root.after(1500, self._auto_collapse_due)
            return
        if not self.settings.get("collapsed"):
            self.toggle_collapse()

    def set_auto_collapse(self, secs):
        self.settings["auto_collapse_secs"] = secs
        save_json(SETTINGS_PATH, self.settings)

    # ---- position
    def move_to_corner(self, corner):
        r = self.root
        w, h = r.winfo_width(), r.winfo_height()
        area = windowing._area_for(r.winfo_x(), r.winfo_y(), w, h, windowing.monitor_areas())
        x, y = windowing.corner_position(corner, w, h, area)
        r.geometry("+%d+%d" % (x, y))
        self.settings["x"], self.settings["y"] = x, y
        save_json(SETTINGS_PATH, self.settings)

    # ---- width
    def resize_start(self, e):
        self._resize_from = (e.x_root, windowing.clamp_width(self.settings.get("width")))
        self._resize_px = self._resize_from[1]

    def resize_move(self, e):
        x0, w0 = self._resize_from
        self._resize_px = windowing.clamp_width(w0 + e.x_root - x0)
        self.apply_width(self._resize_px)

    def resize_end(self, _e):
        self.settings["width"] = self._resize_px
        save_json(SETTINGS_PATH, self.settings)

    def apply_width(self, px):
        self.text.config(width=windowing.width_to_columns(px, self._char_px()))
        self.status.config(wraplength=max(200, px - 20))
        self.fit_height()

    def rebuild_ui(self):
        self.build_ui()
        if self.settings.get("collapsed"):
            self._apply_collapsed(True)
        self.update_bar()
        self.redraw()

    def redraw(self):
        if self.view == "overview":
            self.show_overview()
        elif self.last_item:
            self.refresh()
        else:
            self.show_welcome()

    def change_font_size(self, delta):
        """delta +1 / -1 changes the text size one step; 0 resets it."""
        s = self.settings
        cur = theme.clamp_font_size(s.get("font_size", theme.DEFAULT_FONT))
        new = theme.DEFAULT_FONT if delta == 0 else theme.clamp_font_size(cur + delta)
        s["font_size"] = new
        save_json(SETTINGS_PATH, s)
        if new != cur or delta == 0:
            self.rebuild_ui()

    def toggle_high_contrast(self):
        self.settings["high_contrast"] = not self.settings.get("high_contrast")
        save_json(SETTINGS_PATH, self.settings)
        self.rebuild_ui()

    def set_opacity(self, alpha):
        self.settings["opacity"] = alpha
        save_json(SETTINGS_PATH, self.settings)
        if not (self.settings.get("high_contrast") or theme.system_high_contrast()):
            self.root.attributes("-alpha", alpha)

    def _clear_buttons(self):
        for w in self.buttons.winfo_children():
            w.destroy()

    def _set_strip(self, state):
        self.verdict = state
        self.strip.config(bg=self.C[state] if state else self.C["neutral"])

    # ---------------------------------------------------------------- texts
    def show_welcome(self):
        s = self.settings
        lines = [("PoE2 Build Overlay v%s" % __version__, "title"),
                 ("Hover an item in PoE2 and press Ctrl+Alt+C.", "dim"),
                 ("%s show/hide · %s set equipped · %s next act · %s collapse · %s build check" % (
                     s["hotkey_toggle"], s["hotkey_equip"], s["hotkey_next_variant"],
                     s["hotkey_collapse"], s.get("hotkey_overview", "F10")), "dim"),
                 ("Menu: ⋯ button, right-click, or Shift+F10.  Text size: Ctrl + / Ctrl − / Ctrl 0.", "dim"),
                 ("Run PoE2 in Windowed Fullscreen so the overlay stays on top.", "dim"),
                 (self.log_status, "dim")]
        if not self.builds:
            lines.insert(1, ("No builds yet: use “Add build” below, or the menu.", "warn"))
        self._set_strip(None)
        self.show_lines(lines)
        self._clear_buttons()
        self.make_button(self.buttons, "Add build from Mobalytics link…", self.add_from_link,
                         "Paste a mobalytics.gg/poe-2 build link",
                         kind="primary" if not self.builds else "secondary").pack(
            side="left", padx=8, pady=6)

    def message(self, text, tag="dim"):
        if self.settings.get("collapsed"):
            self.summary = text[:70]
            self.update_bar()
            return
        self._msgs = (self._msgs + [(text, tag)])[-3:]
        self.status.config(text="\n".join(t for t, _ in self._msgs),
                           fg=self.C.get(self._msgs[-1][1], self.C["fg"]))
        if not self.status.winfo_ismapped():
            self.status.pack(fill="x", after=self.body)   # below: the report never shifts

    # ---------------------------------------------------------------- builds
    def load_current_build(self):
        b = self.settings["build"]
        self.variants = load_build(os.path.join(BUILDS_DIR, b)) if b else []
        labels = [v["label"] for v in self.variants]
        if self.settings["variant"] not in labels:
            self.settings["variant"] = labels[0] if labels else None

    def variant(self):
        return next((v for v in self.variants if v["label"] == self.settings["variant"]), None)

    def set_variant(self, label):
        self.settings["variant"] = label
        save_json(SETTINGS_PATH, self.settings)
        self.update_bar()
        self.refresh()

    def next_variant(self):
        labels = [v["label"] for v in self.variants]
        if labels:
            i = labels.index(self.settings["variant"]) if self.settings["variant"] in labels else -1
            self.set_variant(labels[(i + 1) % len(labels)])

    def set_build(self, name):
        self.settings["build"] = name
        self.settings["variant"] = None
        self.load_current_build()
        if self.log:
            for ev in self.log.initial():
                self.apply_log_event(ev)
        save_json(SETTINGS_PATH, self.settings)
        self.update_bar()
        self.refresh()

    def reload_builds(self, select=None):
        self.builds = list_builds()
        if select in self.builds:
            self.set_build(select)
            return
        if self.settings["build"] not in self.builds:
            self.settings["build"] = self.builds[0] if self.builds else None
        self.load_current_build()
        self.update_bar()
        self.refresh()

    def on_imported(self, result):
        if not result:
            self.message("No build files found in that download.", "warn")
            return
        folder = next(iter(result))
        self.reload_builds(select=folder)
        self.message("✔ Imported %s: %s" % (folder, ", ".join(result[folder])), "good")

    # ---- Mobalytics
    def add_from_link(self, url=None):
        from tkinter import simpledialog
        if url is None:
            url = simpledialog.askstring(
                "Add build", "Paste a Mobalytics PoE2 build link:", parent=self.root)
        if not url:
            return
        url = url.strip()
        if not importer.MOBA_RE.match(url):
            self.message("That isn't a mobalytics.gg/poe-2/ build link.", "bad")
            return
        if self.busy:
            self.message("Still working on the previous build…", "warn")
            return
        self.message("Fetching build from Mobalytics…", "val")
        self.run_bg(self._bg_fetch, url)

    def _bg_fetch(self, url):
        try:
            self.q.put(("imported", importer.fetch_and_import(
                url, status=lambda m: self.q.put(("info", m)))))
        except Exception as e:
            log_error("Mobalytics fetch", e)
            self.q.put(("fetch_failed", (url, str(e))))

    def fetch_failed(self, url, err):
        # fall back to the user's own browser + Downloads watcher
        if not self.dl_watch:
            self.dl_watch = importer.DownloadsWatcher()
        self.dl_watch.started = min(self.dl_watch.started, time.time() - 2)
        webbrowser.open(url)
        self.message("Couldn't fetch it directly (%s)" % err[:90], "warn")
        self.message("Opened the guide in your browser: click “Download Build File” "
                     "and I'll import it from Downloads automatically.", "val")

    def import_dialog(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(
            title="Choose Mobalytics .build files (or a .zip)",
            filetypes=[("Build files", "*.build *.zip"), ("All files", "*.*")])
        if paths:
            self.on_imported(importer.import_files(paths))

    def refresh_build(self):
        b = self.settings["build"]
        link = importer.link_of_folder(b) if b else None
        if not link:
            self.message("This build has no Mobalytics link to refresh from.", "warn")
            return
        self.add_from_link(link)

    def open_builds_folder(self):
        os.makedirs(BUILDS_DIR, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(BUILDS_DIR)
        else:
            webbrowser.open("file://" + BUILDS_DIR)

    # ---- updates
    def _bg_check_update(self, quiet=False):
        try:
            info = updater.check()
        except Exception as e:
            if not quiet:
                self.q.put(("info", "Update check failed: %s" % str(e)[:80]))
            return
        self.q.put(("update_info", (info, quiet)))

    def install_update(self):
        if not self.update_info or self.busy:
            return
        self.message("Downloading v%s…" % self.update_info["version"], "val")
        self.run_bg(self._bg_install)

    def _bg_install(self):
        try:
            path = updater.download(self.update_info["url"],
                                    progress=lambda p: self.q.put(("progress", p)),
                                    sha256=self.update_info.get("sha256"),
                                    size=self.update_info.get("size"))
        except updater.UpdateError as e:
            log_error("update download", e)
            self.q.put(("info", "Update not installed: %s" % e))
            return
        except Exception as e:
            log_error("update download", e)
            self.q.put(("info", "Update download failed: %s" % str(e)[:80]))
            return
        self.q.put(("run_installer", path))

    # ---- background helper
    def run_bg(self, fn, *args, **kw):
        """Runs fn on a worker thread, one job at a time. Returns False if one is running."""
        if self.busy:
            return False
        self.busy = True            # set here, on the Tk thread, so two quick clicks can't both start

        def wrap():
            try:
                fn(*args, **kw)
            except Exception as e:
                log_error("background job %s" % getattr(fn, "__name__", fn), e)
            finally:
                self.busy = False
        threading.Thread(target=wrap, daemon=True).start()
        return True

    # ---------------------------------------------------------------- bar / collapse
    def update_bar(self):
        auto = " (auto)" if self.settings.get("auto_act") and self.log else ""
        lock = "🔒 " if self.settings.get("click_through") else ""
        if getattr(self, "plugin", None) and self.settings.get("auto_read"):
            lock += "👁 "
        txt = lock + "%s  ·  %s%s" % (self.settings["build"] or "No build yet",
                               self.settings["variant"] or "–", auto)
        if self.settings.get("collapsed") and self.summary:
            txt += "   │   " + self.summary
        self.bar.config(text=txt)
        # the window title carries the same text, so screen readers and Alt+Tab tools see it
        self.root.title("PoE2 Build Overlay – " + (self.summary or txt))
        if self.update_info:
            self.update_btn.config(text="⬆ Update to v%s" % self.update_info["version"])
            if not self.update_btn.winfo_ismapped():
                self.update_btn.pack(side="right", after=self.fold_btn.outer, padx=6, pady=4)
        elif self.update_btn.winfo_ismapped():
            self.update_btn.pack_forget()

    def toggle_collapse(self):
        c = not self.settings.get("collapsed")
        self.settings["collapsed"] = c
        self._apply_collapsed(c)
        save_json(SETTINGS_PATH, self.settings)
        self.update_bar()

    def _apply_collapsed(self, c):
        if c:
            self.status.pack_forget()
            self.body.pack_forget()
            self.buttons.pack_forget()
            self.fold_btn.config(text="▸")
        else:
            self.body.pack(fill="both", expand=True)
            self.buttons.pack(fill="x")
            self.fold_btn.config(text="▾")
            self.fit_height()          # measured while hidden it was wrong: measure again now
            # the bar text (and so the window width) changes right after; measure once
            # more when the layout has settled
            self.root.after(120, self.fit_height)

    # ---------------------------------------------------------------- drawing
    def show_lines(self, lines):
        self._msgs = []
        self.status.pack_forget()       # a new report: earlier messages are done
        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        for txt, tag in lines:
            if tag == DETAILS:
                continue                # only marks where the details start
            if txt:
                t.insert("end", txt + "\n", tag)
            else:
                t.insert("end", "\n")
        while t.get("end-2c") == "\n" and t.index("end-2c") != "1.0":
            t.delete("end-2c")          # no blank lines at the bottom
        t.config(state="disabled")
        self.fit_height()
        # the bar text changes with the report, which can change the window width and so
        # the wrapping: measure again once the layout has settled
        self.root.after(120, self.fit_height)

    def fit_height(self):
        """Size the panel to its content, counting wrapped lines and line spacing."""
        if self.settings.get("collapsed"):
            return                     # hidden text can't be measured; expanding re-measures
        t = self.text
        t.update_idletasks()
        try:
            import tkinter.font as tkfont
            line_px = tkfont.Font(root=self.root, font=self.F["body"]).metrics("linespace")
            px = t.count("1.0", "end", "update", "ypixels")   # to "end": the last line counts too
            px = px[0] if isinstance(px, tuple) else px
            n = -(-int(px or 0) // max(1, line_px))            # ceil
        except Exception:
            n = int(t.index("end-1c").split(".")[0])
        t.config(height=min(max(n, 3), 40))
        self._repaint()

    def _repaint(self):
        """Have Windows redraw the whole window: after a resize the see-through (layered)
        window sometimes keeps old pixels, which showed as the top lines twice."""
        try:
            import ctypes
            self.root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            # RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW
            ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x1 | 0x4 | 0x80 | 0x100)
        except Exception:
            pass

    def show_overview(self):
        self.view = "overview"
        self._clear_buttons()
        v = self.variant()
        if not v:
            self.show_lines([("No build loaded: right-click › Add build from Mobalytics link.", "warn")])
            return
        lines, fit = build_overview(v, self.equipped)
        self.summary = "Build fit %.0f%%" % fit
        self._set_strip("good" if fit >= 80 else ("warn" if fit >= 50 else "bad"))
        self.update_bar()
        self.show_lines(lines)
        if self.last_item:
            self.make_button(self.buttons, "◀ Back to copied item", self.show_item_view,
                             "Show the last copied item again (%s)" % self.settings.get(
                                 "hotkey_overview", "F10")).pack(side="left", padx=8, pady=6)

    def show_item_view(self):
        self.view = "item"
        if self.last_item:
            self.refresh()
        else:
            self.show_welcome()

    def toggle_overview(self):
        if self.view == "overview":
            self.show_item_view()
        else:
            self.show_overview()
        if not self.visible:
            self.toggle()
        if self.settings.get("collapsed"):
            self.toggle_collapse()

    def refresh(self):
        if getattr(self, "view", "item") == "overview":
            self.show_overview()
            return
        self._clear_buttons()
        if not self.last_item:
            return
        v = self.variant()
        if not v:
            self.show_lines([("No build loaded: right-click › Add build from Mobalytics link.", "warn")])
            return
        lines, slots = build_report(self.last_item, v, self.equipped)
        self.last_slots = slots
        # collapsed bar: the headline (verdict + DPS before → after) is the whole answer
        head = next((t for t, tag in lines if isinstance(tag, tuple) and "headline" in tag), "")
        if not head:
            head = next((t for t, tag in reversed(lines) if tag in ("good", "bad", "warn")
                         and any(w in t for w in _VERDICT_WORDS)), "")
        self.summary = ("%s: %s" % (self.last_item["name"][:22], head)) if head else ""
        self._set_strip(verdict_state(lines))
        self.update_bar()
        details = self.settings.get("show_details", True)
        self.show_lines(tidy_lines(lines) if details else compact_lines(lines))
        C, F = self.C, self.F
        if slots:
            self.tk.Label(self.buttons, text="Equip as", bg=C["surface"], fg=C["dim"],
                          font=F["small"]).pack(side="left", padx=(8, 2), pady=3)
            for i, s in enumerate(slots[:4]):
                hint = "Save the copied item as your equipped %s" % s["label"]
                if i == 0:
                    hint += "  (%s)" % self.settings["hotkey_equip"]
                self.make_button(self.buttons, s["label"].replace("Set ", "S").replace(" · ", " "),
                                 lambda sid=s["id"]: self.equip(sid), hint).pack(
                    side="left", padx=1, pady=3)
        self.make_button(self.buttons, "Build check", self.show_overview,
                         "What to upgrade next across the build (%s)" % self.settings.get(
                             "hotkey_overview", "F10"), kind="accent").pack(side="right", padx=(2, 6), pady=3)
        self.make_button(self.buttons, "Less" if details else "Details", self.toggle_details,
                         "Hide the guide targets and other slots" if details
                         else "Show the guide targets, build fit and other slots").pack(
            side="right", padx=1, pady=3)

    def toggle_details(self):
        self.settings["show_details"] = not self.settings.get("show_details", True)
        save_json(SETTINGS_PATH, self.settings)
        self.refresh()

    def equip(self, slot_id=None):
        if not self.last_item:
            return
        if slot_id is None:
            if not self.last_slots:
                return
            slot_id = self.last_slots[0]["id"]
        self.equipped[slot_id] = self.last_item["raw"]
        save_json(EQUIPPED_PATH, self.equipped)
        self.refresh()
        self.message("✔ Saved as equipped: %s" % slot_id.split(":")[0], "good")

    # ---------------------------------------------------------------- auto act
    def setup_log(self):
        self.log = None
        if not self.settings.get("auto_act"):
            self.log_status = "Auto act: off (right-click to turn on)"
            return
        path = gamelog.find_client_log(self.settings.get("client_log_path", ""))
        if not path:
            self.log_status = ("Auto act: couldn't find PoE2's logs\\Client.txt "
                               "(right-click › Set Client.txt location)")
            return
        self.log = gamelog.LogWatcher(path)
        self.log_status = "Auto act: following %s" % path
        for ev in self.log.initial():
            self.apply_log_event(ev)

    def apply_log_event(self, ev):
        if ev[0] == "level":
            if ev[1] <= 2 and self.variants and self.settings["variant"] != self.variants[0]["label"]:
                self.set_variant(self.variants[0]["label"])
            return
        target = gamelog.variant_for_act(self.variants, ev[1])
        if not target or target == self.settings["variant"]:
            return
        labels = [v["label"] for v in self.variants]
        cur = labels.index(self.settings["variant"]) if self.settings["variant"] in labels else -1
        if self.settings.get("auto_act_forward_only", True) and labels.index(target) < cur:
            return
        self.set_variant(target)

    def toggle_auto_act(self):
        self.settings["auto_act"] = not self.settings.get("auto_act")
        save_json(SETTINGS_PATH, self.settings)
        self.setup_log()
        self.update_bar()
        self.message(self.log_status)

    def choose_log(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(title="Find PoE2 logs\\Client.txt",
                                          filetypes=[("Client.txt", "Client.txt"), ("All", "*.*")])
        if path:
            self.settings["client_log_path"] = os.path.normpath(path)
            self.settings["auto_act"] = True
            save_json(SETTINGS_PATH, self.settings)
            self.setup_log()
            self.update_bar()
            self.message(self.log_status)

    def toggle_watch_downloads(self):
        on = not self.settings.get("watch_downloads")
        self.settings["watch_downloads"] = on
        self.dl_watch = importer.DownloadsWatcher() if on else None
        save_json(SETTINGS_PATH, self.settings)

    # ---------------------------------------------------------------- loops
    def poll(self):
        """Runs every 250 ms on the Tk thread. Must always reschedule itself."""
        try:
            while True:
                try:
                    kind, val = self.q.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.handle(kind, val)
                except Exception as e:
                    log_error("handling %r" % (kind,), e)
            try:
                self._check_clipboard()
            except Exception as e:
                log_error("clipboard check", e)
        finally:
            self.root.after(250, self.poll)

    def _check_clipboard(self):
        seq = clipboard_seq()
        if seq is None or seq != self.last_seq:
            self.last_seq = seq
            try:
                txt = self.root.clipboard_get()
            except Exception:
                txt = None
            if txt and txt != self.last_text:
                self.last_text = txt
                item = parse_item(txt)
                if item:
                    self.last_item = item
                    self.view = "item"
                    self.refresh()
                    if not self.visible and self.settings["auto_show_on_copy"]:
                        self.toggle()
                    self.on_new_item_shown()
                elif importer.MOBA_RE.match(txt.strip()) and "/builds/" in txt:
                    self.message("Mobalytics build link copied: right-click › Add build "
                                 "from Mobalytics link to import it.", "val")

    def handle(self, kind, val):
        if kind == "hotkey":
            if val == "toggle":
                self.toggle()
            elif val == "equip":
                self.equip()
            elif val == "collapse":
                self.toggle_collapse()
            elif val == "overview":
                self.toggle_overview()
            elif val == "lock":
                self.toggle_click_through()
            elif val == "read":
                self.read_screen()
            elif val == "next_variant":
                self.next_variant()
                if not self.visible:
                    self.toggle()
        elif kind == "screen":
            self.on_screen_read(val)
        elif kind == "screen_auto":
            self.on_screen_read(val, auto=True)
        elif kind in ("error", "info"):
            self.message(val, "warn" if kind == "error" else "val")
        elif kind == "imported":
            self.on_imported(val)
        elif kind == "fetch_failed":
            self.fetch_failed(*val)
        elif kind == "update_info":
            info, quiet = val
            if info and info["version"] != self.settings.get("skipped_version"):
                self.update_info = info
                self.update_bar()
                self.message("Update v%s available: click ⬆ on the bar to install." % info["version"],
                             "val")
            elif not quiet:
                self.message("You're on the latest version (v%s)." % __version__, "good")
        elif kind == "progress":
            self.summary = "Downloading update %d%%" % val
            if val % 20 == 0:
                self.message("Downloading update… %d%%" % val, "dim")
        elif kind == "run_installer":
            try:
                updater.run_installer(val)
                self.root.after(300, self.root.destroy)
            except Exception as e:
                self.message("Couldn't start the installer: %s" % str(e)[:80], "bad")

    def poll_log(self):
        try:
            if self.log and self.settings.get("auto_act"):
                for ev in self.log.poll():
                    self.apply_log_event(ev)
        except Exception as e:
            log_error("game log poll", e)
        finally:
            self.root.after(1000, self.poll_log)

    def poll_downloads(self):
        try:
            if self.dl_watch:
                found = self.dl_watch.poll()
                if found:
                    self.on_imported(importer.import_files(found))
        except Exception as e:
            log_error("Downloads import", e)
        finally:
            self.root.after(2000, self.poll_downloads)

    # ---------------------------------------------------------------- window
    def toggle(self):
        if self.visible:
            self.root.withdraw()
        else:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
        self.visible = not self.visible

    def drag_start(self, e):
        self._dx, self._dy = e.x, e.y
        self._areas = windowing.monitor_areas()

    def drag_move(self, e):
        r = self.root
        x, y = r.winfo_x() + e.x - self._dx, r.winfo_y() + e.y - self._dy
        x, y = windowing.snap(x, y, r.winfo_width(), r.winfo_height(), getattr(self, "_areas", []))
        r.geometry("+%d+%d" % (x, y))

    def drag_end(self, _e):
        self.settings["x"], self.settings["y"] = self.root.winfo_x(), self.root.winfo_y()
        save_json(SETTINGS_PATH, self.settings)

    def open_menu_from_button(self, _e=None):
        b = self.menu_btn
        self._popup_menu(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def show_menu(self, e):
        self._popup_menu(e.x_root, e.y_root)

    def _popup_menu(self, x, y):
        tk, C, F = self.tk, self.C, self.F
        s = self.settings
        self._menu_vars = []

        def menu(parent):
            return tk.Menu(parent, tearoff=0, bg=C["surface"], fg=C["fg"], activebackground=C["button_hover"],
                           activeforeground=C["fg"], selectcolor=C["focus"], font=F["ui"], bd=0)

        def check(mn, label, on, command):
            v = tk.BooleanVar(master=self.root, value=bool(on))
            self._menu_vars.append(v)
            mn.add_checkbutton(label=label, variable=v, onvalue=True, offvalue=False, command=command)

        m = menu(self.root)
        if self.plugin:
            try:
                self.plugin.add_menu(m, self, check)
            except Exception as e:
                log_error("plugin menu", e)

        vm = menu(m)
        self._variant_var = tk.StringVar(master=self.root, value=s["variant"])
        for v in self.variants:
            vm.add_radiobutton(label=v["label"], value=v["label"], variable=self._variant_var,
                               command=lambda l=v["label"]: self.set_variant(l))
        m.add_cascade(label="Act / variant", menu=vm)
        check(m, "Auto-switch act from game log", s.get("auto_act"), self.toggle_auto_act)

        bm = menu(m)
        for b in self.builds:
            bm.add_command(label=("● " if b == s["build"] else "   ") + b,
                           command=lambda b=b: self.set_build(b))
        if self.builds:
            bm.add_separator()
        bm.add_command(label="Add build from Mobalytics link…", command=self.add_from_link)
        bm.add_command(label="Import .build / .zip files…", command=self.import_dialog)
        bm.add_command(label="Refresh this build from Mobalytics", command=self.refresh_build)
        check(bm, "Auto-import build files from Downloads", s.get("watch_downloads"),
              self.toggle_watch_downloads)
        bm.add_command(label="Open builds folder", command=self.open_builds_folder)
        bm.add_command(label="Reload builds", command=self.reload_builds)
        m.add_cascade(label="Build", menu=bm)
        m.add_command(label="Add build from Mobalytics link…", command=self.add_from_link)
        m.add_command(label="Build check: what to upgrade next (%s)" % s.get("hotkey_overview", "F10"),
                      command=self.show_overview)

        if self.last_slots:
            em = menu(m)
            for sl in self.last_slots:
                em.add_command(label="%s  (%s)" % (sl["label"], sl["base"]),
                               command=lambda sid=sl["id"]: self.equip(sid))
            m.add_cascade(label="Set copied item as equipped in…", menu=em)
        m.add_command(label="Clear all equipped items", command=self.clear_equipped)

        am = menu(m)
        am.add_command(label="Larger text", accelerator="Ctrl +", command=lambda: self.change_font_size(+1))
        am.add_command(label="Smaller text", accelerator="Ctrl −", command=lambda: self.change_font_size(-1))
        am.add_command(label="Reset text size", accelerator="Ctrl 0", command=lambda: self.change_font_size(0))
        am.add_separator()
        check(am, "High contrast", s.get("high_contrast"), self.toggle_high_contrast)
        pm = menu(am)
        self._opacity_var = tk.DoubleVar(master=self.root, value=float(s.get("opacity") or 1.0))
        for a in theme.OPACITY_CHOICES:
            pm.add_radiobutton(label="%d%%%s" % (a * 100, "  (solid)" if a == 1.0 else ""), value=a,
                               variable=self._opacity_var, command=lambda a=a: self.set_opacity(a))
        am.add_cascade(label="Opacity", menu=pm)
        cm = menu(am)
        self._collapse_var = tk.IntVar(master=self.root, value=int(s.get("auto_collapse_secs") or 0))
        for secs in (0, 5, 10, 20, 30):
            cm.add_radiobutton(label="Off" if not secs else "After %d s" % secs, value=secs,
                               variable=self._collapse_var, command=lambda v=secs: self.set_auto_collapse(v))
        am.add_cascade(label="Auto-collapse after a copied item", menu=cm)
        mm = menu(am)
        for corner in windowing.CORNERS:
            mm.add_command(label=corner.replace("_", " ").capitalize(),
                           command=lambda c=corner: self.move_to_corner(c))
        am.add_cascade(label="Move to corner", menu=mm)
        m.add_cascade(label="Appearance", menu=am)
        check(m, "Lock (clicks go through to the game)", s.get("click_through"),
              self.toggle_click_through)
        m.entryconfigure("end", accelerator=s.get("hotkey_lock", "Ctrl+Alt+L"))

        om = menu(m)
        om.add_command(label="Set Client.txt location…", command=self.choose_log)
        check(om, "Check for updates on start", s.get("check_updates", True), self.toggle_check_updates)
        om.add_command(label="Check for updates now",
                       command=lambda: self.run_bg(self._bg_check_update, quiet=False))
        om.add_command(label="Open settings file", command=self.open_settings)
        om.add_command(label="Releases page", command=lambda: webbrowser.open(updater.RELEASES_PAGE))
        m.add_cascade(label="Options", menu=om)

        m.add_separator()
        m.add_command(label="Collapse / expand", accelerator="%s · Esc" % s["hotkey_collapse"],
                      command=self.toggle_collapse)
        m.add_command(label="Hide", accelerator=s["hotkey_toggle"], command=self.toggle)
        m.add_command(label="Quit  (v%s)" % __version__, command=self.root.destroy)
        try:
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    def toggle_check_updates(self):
        self.settings["check_updates"] = not self.settings.get("check_updates", True)
        save_json(SETTINGS_PATH, self.settings)

    def open_settings(self):
        save_json(SETTINGS_PATH, self.settings)
        if sys.platform == "win32":
            os.startfile(SETTINGS_PATH)

    def clear_equipped(self):
        self.equipped = {}
        save_json(EQUIPPED_PATH, self.equipped)
        self.refresh()

    def run(self):
        self.root.mainloop()
