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
                  build_report,
                  ensure_data_dir, list_builds, resource_dir, load_build, load_json, parse_item, save_json)
from version import __version__
from winsys import clipboard_seq, start_hotkeys

COLORS = {"bg": "#14161b", "bar": "#22252d", "fg": "#d7d9de", "dim": "#8a8f9a",
          "good": "#6fd08c", "bad": "#ef6b6b", "warn": "#e8c15a", "val": "#9fc7ff",
          "title": "#f0d39a", "h": "#ffffff", "accent": "#7aa2ff"}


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
        root.attributes("-alpha", self.settings["opacity"])
        root.configure(bg=COLORS["bg"])
        root.geometry("+%d+%d" % (self.settings["x"], self.settings["y"]))
        ico = os.path.join(resource_dir(), "assets", "icon.ico")
        try:
            root.iconbitmap(ico)
        except Exception:
            pass

        fs = self.settings["font_size"]
        top = tk.Frame(root, bg=COLORS["bar"])
        top.pack(fill="x")
        self.fold_btn = tk.Label(top, text="▾", bg=COLORS["bar"], fg=COLORS["fg"],
                                 font=("Segoe UI", fs + 2, "bold"), padx=6, cursor="hand2")
        self.fold_btn.pack(side="right")
        self.fold_btn.bind("<Button-1>", lambda e: self.toggle_collapse())
        self.update_btn = tk.Label(top, text="", bg=COLORS["bar"], fg=COLORS["accent"],
                                   font=("Segoe UI", fs - 1, "bold"), padx=6, cursor="hand2")
        self.update_btn.bind("<Button-1>", lambda e: self.install_update())
        self.bar = tk.Label(top, text="", bg=COLORS["bar"], fg=COLORS["title"],
                            font=("Segoe UI", fs, "bold"), anchor="w", padx=8, pady=4)
        self.bar.pack(side="left", fill="x", expand=True)
        self.bar.bind("<Double-Button-1>", lambda e: self.toggle_collapse())

        self.text = tk.Text(root, bg=COLORS["bg"], fg=COLORS["fg"], bd=0, highlightthickness=0,
                            font=("Consolas", fs), wrap="word", padx=8, pady=6,
                            width=max(40, self.settings["width"] // (fs - 2)), height=6,
                            cursor="arrow")
        self.text.pack(fill="both", expand=True)
        for tag, col in COLORS.items():
            self.text.tag_configure(tag, foreground=col)
        self.text.tag_configure("title", font=("Segoe UI", fs + 1, "bold"))
        self.text.tag_configure("h", font=("Consolas", fs, "bold"))
        self.buttons = tk.Frame(root, bg=COLORS["bg"])
        self.buttons.pack(fill="x", padx=6, pady=(0, 6))

        self.bar.bind("<ButtonPress-1>", self.drag_start)
        self.bar.bind("<B1-Motion>", self.drag_move)
        self.bar.bind("<ButtonRelease-1>", self.drag_end)
        for w in (self.bar, self.text, root):
            w.bind("<Button-3>", self.show_menu)

        start_hotkeys({"toggle": self.settings["hotkey_toggle"],
                       "equip": self.settings["hotkey_equip"],
                       "next_variant": self.settings["hotkey_next_variant"],
                       "collapse": self.settings["hotkey_collapse"],
                       "overview": self.settings.get("hotkey_overview", "F10")}, self.q)
        self.view = "item"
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
        root.after(250, self.poll)
        root.after(1000, self.poll_log)
        root.after(2000, self.poll_downloads)

    # ---------------------------------------------------------------- texts
    def show_welcome(self):
        s = self.settings
        lines = [("PoE2 Build Overlay v%s" % __version__, "title"),
                 ("Hover an item in PoE2 and press Ctrl+Alt+C.", "dim"),
                 ("%s show/hide · %s set equipped · %s next act · %s collapse · %s build check" % (
                     s["hotkey_toggle"], s["hotkey_equip"], s["hotkey_next_variant"],
                     s["hotkey_collapse"], s.get("hotkey_overview", "F10")), "dim"),
                 ("Right-click for the menu (add builds from Mobalytics, pick act…).", "dim"),
                 ("Run PoE2 in Windowed Fullscreen so the overlay stays on top.", "dim"),
                 (self.log_status, "dim")]
        if not self.builds:
            lines.insert(1, ("No builds yet: right-click › Add build from Mobalytics link.", "warn"))
        self.show_lines(lines)

    def message(self, text, tag="dim"):
        if self.settings.get("collapsed"):
            self.summary = text[:70]
            self.update_bar()
            return
        self.text.config(state="normal")
        self.text.insert("1.0", text + "\n", tag)
        self.text.config(state="disabled")
        self.fit_height()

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
            paths = importer.fetch_from_mobalytics(url, status=lambda m: self.q.put(("info", m)))
            self.q.put(("imported", importer.import_files(paths)))
        except Exception as e:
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
                                    progress=lambda p: self.q.put(("progress", p)))
        except Exception as e:
            self.q.put(("info", "Update download failed: %s" % str(e)[:80]))
            return
        self.q.put(("run_installer", path))

    # ---- background helper
    def run_bg(self, fn, *args, **kw):
        def wrap():
            self.busy = True
            try:
                fn(*args, **kw)
            finally:
                self.busy = False
        threading.Thread(target=wrap, daemon=True).start()

    # ---------------------------------------------------------------- bar / collapse
    def update_bar(self):
        auto = " (auto)" if self.settings.get("auto_act") and self.log else ""
        txt = "  %s  ·  %s%s" % (self.settings["build"] or "no build yet",
                                 self.settings["variant"] or "-", auto)
        if self.settings.get("collapsed") and self.summary:
            txt += "   |   " + self.summary
        self.bar.config(text=txt)
        if self.update_info:
            self.update_btn.config(text="⬆ v%s" % self.update_info["version"])
            if not self.update_btn.winfo_ismapped():
                self.update_btn.pack(side="right", before=self.fold_btn)
        elif self.update_btn.winfo_ismapped():
            self.update_btn.pack_forget()

    def toggle_collapse(self):
        c = not self.settings.get("collapsed")
        self.settings["collapsed"] = c
        if c:
            self.text.pack_forget()
            self.buttons.pack_forget()
            self.fold_btn.config(text="▸")
        else:
            self.text.pack(fill="both", expand=True)
            self.buttons.pack(fill="x", padx=6, pady=(0, 6))
            self.fold_btn.config(text="▾")
        save_json(SETTINGS_PATH, self.settings)
        self.update_bar()

    # ---------------------------------------------------------------- drawing
    def show_lines(self, lines):
        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        for txt, tag in lines:
            if txt:
                t.insert("end", txt + "\n", tag)
            else:
                t.insert("end", "\n")
        t.config(state="disabled")
        self.fit_height()

    def fit_height(self):
        t = self.text
        t.update_idletasks()
        n = int(t.index("end-1c").split(".")[0])
        t.config(height=min(max(n, 3), 40))

    def show_overview(self):
        self.view = "overview"
        for w in self.buttons.winfo_children():
            w.destroy()
        v = self.variant()
        if not v:
            self.show_lines([("No build loaded: right-click › Add build from Mobalytics link.", "warn")])
            return
        lines, fit = build_overview(v, self.equipped)
        self.summary = "Build fit %.0f%%" % fit
        self.update_bar()
        self.show_lines(lines)
        if self.last_item:
            self.tk.Button(self.buttons, text="◀ Back to copied item", font=("Segoe UI", 8),
                           bg=COLORS["bar"], fg=COLORS["fg"], bd=0, padx=6,
                           command=self.show_item_view).pack(side="left")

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
        for w in self.buttons.winfo_children():
            w.destroy()
        if not self.last_item:
            return
        v = self.variant()
        if not v:
            self.show_lines([("No build loaded: right-click › Add build from Mobalytics link.", "warn")])
            return
        lines, slots = build_report(self.last_item, v, self.equipped)
        self.last_slots = slots
        verdict_line = next((t for t, tag in reversed(lines) if tag in ("good", "bad", "warn")
                             and any(w in t for w in ("GRADE", "fit for", "Meets"))), "")
        self.summary = ("%s: %s" % (self.last_item["name"][:22], verdict_line)) if verdict_line else ""
        self.update_bar()
        self.show_lines(lines)
        tk = self.tk
        if slots:
            tk.Label(self.buttons, text="Equip as:", bg=COLORS["bg"], fg=COLORS["dim"],
                     font=("Segoe UI", 8)).pack(side="left")
            for s in slots[:4]:
                tk.Button(self.buttons, text=s["label"].replace("Set ", "S").replace(" · ", " "),
                          font=("Segoe UI", 8), bg=COLORS["bar"], fg=COLORS["fg"], bd=0,
                          activebackground="#333844", padx=6,
                          command=lambda sid=s["id"]: self.equip(sid)).pack(side="left", padx=2)
        tk.Button(self.buttons, text="Build check", font=("Segoe UI", 8), bg=COLORS["bar"],
                  fg=COLORS["accent"], bd=0, padx=6,
                  command=self.show_overview).pack(side="right", padx=2)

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
        try:
            while True:
                kind, val = self.q.get_nowait()
                self.handle(kind, val)
        except queue.Empty:
            pass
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
                elif importer.MOBA_RE.match(txt.strip()) and "/builds/" in txt:
                    self.message("Mobalytics build link copied: right-click › Add build "
                                 "from Mobalytics link to import it.", "val")
        self.root.after(250, self.poll)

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
            elif val == "next_variant":
                self.next_variant()
                if not self.visible:
                    self.toggle()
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
        if self.log and self.settings.get("auto_act"):
            for ev in self.log.poll():
                self.apply_log_event(ev)
        self.root.after(1000, self.poll_log)

    def poll_downloads(self):
        if self.dl_watch:
            found = self.dl_watch.poll()
            if found:
                self.on_imported(importer.import_files(found))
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

    def drag_move(self, e):
        self.root.geometry("+%d+%d" % (self.root.winfo_x() + e.x - self._dx,
                                       self.root.winfo_y() + e.y - self._dy))

    def drag_end(self, _e):
        self.settings["x"], self.settings["y"] = self.root.winfo_x(), self.root.winfo_y()
        save_json(SETTINGS_PATH, self.settings)

    def show_menu(self, e):
        tk = self.tk
        s = self.settings
        m = tk.Menu(self.root, tearoff=0)

        vm = tk.Menu(m, tearoff=0)
        self._variant_var = tk.StringVar(master=self.root, value=s["variant"])
        for v in self.variants:
            vm.add_radiobutton(label=v["label"], value=v["label"], variable=self._variant_var,
                               command=lambda l=v["label"]: self.set_variant(l))
        m.add_cascade(label="Act / variant", menu=vm)
        m.add_command(label=("✔ " if s.get("auto_act") else "   ") + "Auto-switch act from game log",
                      command=self.toggle_auto_act)

        bm = tk.Menu(m, tearoff=0)
        for b in self.builds:
            bm.add_command(label=("● " if b == s["build"] else "   ") + b,
                           command=lambda b=b: self.set_build(b))
        if self.builds:
            bm.add_separator()
        bm.add_command(label="Add build from Mobalytics link…", command=self.add_from_link)
        bm.add_command(label="Import .build / .zip files…", command=self.import_dialog)
        bm.add_command(label="Refresh this build from Mobalytics", command=self.refresh_build)
        bm.add_command(label=("✔ " if s.get("watch_downloads") else "   ") +
                       "Auto-import build files from Downloads", command=self.toggle_watch_downloads)
        bm.add_command(label="Open builds folder", command=self.open_builds_folder)
        bm.add_command(label="Reload builds", command=self.reload_builds)
        m.add_cascade(label="Build", menu=bm)
        m.add_command(label="Add build from Mobalytics link…", command=self.add_from_link)
        m.add_command(label="Build check: what to upgrade next (%s)" % s.get("hotkey_overview", "F10"),
                      command=self.show_overview)

        if self.last_slots:
            em = tk.Menu(m, tearoff=0)
            for sl in self.last_slots:
                em.add_command(label="%s  (%s)" % (sl["label"], sl["base"]),
                               command=lambda sid=sl["id"]: self.equip(sid))
            m.add_cascade(label="Set copied item as equipped in…", menu=em)
        m.add_command(label="Clear all equipped items", command=self.clear_equipped)

        om = tk.Menu(m, tearoff=0)
        om.add_command(label="Set Client.txt location…", command=self.choose_log)
        om.add_command(label=("✔ " if s.get("check_updates", True) else "   ") +
                       "Check for updates on start", command=self.toggle_check_updates)
        om.add_command(label="Check for updates now",
                       command=lambda: self.run_bg(self._bg_check_update, quiet=False))
        om.add_command(label="Open settings file", command=self.open_settings)
        om.add_command(label="Releases page", command=lambda: webbrowser.open(updater.RELEASES_PAGE))
        m.add_cascade(label="Options", menu=om)

        m.add_separator()
        m.add_command(label="Collapse / expand (%s)" % s["hotkey_collapse"], command=self.toggle_collapse)
        m.add_command(label="Hide (%s)" % s["hotkey_toggle"], command=self.toggle)
        m.add_command(label="Quit  (v%s)" % __version__, command=self.root.destroy)
        m.tk_popup(e.x_root, e.y_root)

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
