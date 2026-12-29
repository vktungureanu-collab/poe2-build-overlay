"""Run: python tests/test_app.py   (no game or GUI needed)"""
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
os.environ["POE2_OVERLAY_DATA"] = tempfile.mkdtemp(prefix="ovtest_")
sys.path.insert(0, os.path.join(ROOT, "src"))

import core          # noqa: E402
import gamelog       # noqa: E402
import importer      # noqa: E402
import updater       # noqa: E402

DATA = os.path.join(HERE, "data")
BUNDLED = os.path.join(DATA, "builds", "TestGuide")


def read(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return fh.read()


def test_item_parsing():
    it = core.parse_item(read("sword.txt"))
    assert it["name"] == "Storm Hunger" and it["base"] == "Broadsword"
    assert it["cannot_use"]
    d = core.weapon_dps(it)
    assert abs(d["total"] - 44.275) < 0.01
    ring = core.parse_item(read("ring.txt"))
    assert ring["res"] == 36 and ring["stats"]["adds # to # physical damage"] == 3.5


def test_build_and_report():
    files = [os.path.join(BUNDLED, f) for f in os.listdir(BUNDLED)]
    assert importer.import_files(files).keys() == {"Test Guide"}
    assert "Test Guide" in core.list_builds()
    vs = core.load_build(os.path.join(core.BUILDS_DIR, "Test Guide"))
    labels = [v["label"] for v in vs]
    assert labels[0] == "Starter" and labels[-1] == "Early Endgame"
    act1 = vs[1]
    it = core.parse_item(read("sword.txt"))
    old = read("old.txt")
    slot = core.fit_slots(it, act1)[0][0]
    lines, _ = core.build_report(it, act1, {slot["id"]: old})
    text = "\n".join(t for t, _ in lines)
    assert "UPGRADE" in text and "Broadsword ✓" in text
    end = vs[-1]
    w1 = next(s for s in end["slots"] if s["inv"] == "Weapon1")
    assert any(r["key"] == "#% increased physical damage" and r["min"] == 155 for r in w1["reqs"])


def test_import_groups_by_link():
    files = [os.path.join(BUNDLED, f) for f in os.listdir(BUNDLED) if f.endswith(".build")]
    res = importer.import_files(files[:2])
    assert list(res) == ["Test Guide"], res          # same guide -> same folder
    # a different guide in a zip -> new folder named from the guide title
    with open(files[0], encoding="utf-8") as fh:
        data = json.load(fh)
    data["link"] = "https://mobalytics.gg/poe-2/builds/someone-ice-witch"
    data["name"] = "Act 2 - [1.0] Frost Witch - League"
    zpath = os.path.join(tempfile.mkdtemp(), "witch.zip")
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Act 2.build", json.dumps(data))
    res = importer.import_files([zpath])
    assert res == {"Frost Witch": ["Act 2"]}, res
    # bundled overrides match by link slug
    assert core.find_overrides(os.path.join(core.BUILDS_DIR, "Frost Witch"),
                               "https://mobalytics.gg/poe-2/builds/imortilize-storm-lord-duelist")


def test_downloads_watcher():
    d = tempfile.mkdtemp()
    w = importer.DownloadsWatcher(d)
    p = os.path.join(d, "Act 1 - x.build")
    shutil.copy(os.path.join(BUNDLED, "Act 1.build"), p)
    os.utime(p, None)
    assert w.poll() == []            # first sighting: waits for size to settle
    w.pending[p] = (w.pending[p][0], time.time() - 5)
    assert w.poll() == [p]
    assert w.poll() == []            # not reported twice


def test_gamelog():
    assert gamelog.area_to_act("G2_4") == 2
    assert gamelog.area_to_act("MapBluff") == "endgame"
    assert gamelog.area_to_act("HideoutFelled") is None


def test_overview():
    vs = core.load_build(os.path.join(core.BUILDS_DIR, "Test Guide"))
    act1 = vs[1]
    eq = {"Weapon1:0": read("old.txt"), "Ring1:0": read("ring.txt")}
    lines, fit = core.build_overview(act1, eq)
    text = "\n".join(t for t, _ in lines)
    assert 0 < fit < 100 and "Biggest upgrades" in text and "Set 2 · Main hand" in text
    sword = core.parse_item(read("sword.txt"))
    rep = "\n".join(t for t, _ in core.build_report(sword, act1, eq)[0])
    assert "damage +84%" in rep, rep


def test_versions():
    assert updater.parse_version("v1.2.10") > updater.parse_version("1.2.9")
    assert updater.parse_version("1.0") == (1, 0, 0)


# --------------------------------------------------------------------------- #
#  Review hardening: updater integrity, resilient poll loops, malformed files
# --------------------------------------------------------------------------- #
import hashlib            # noqa: E402
import queue              # noqa: E402
import zipfile as _zip    # noqa: E402

GOOD_URL = ("https://github.com/vktungureanu-collab/poe2-build-overlay/releases/download/"
            "v9.9.9/PoE2BuildOverlay-Setup.exe")


class FakeResponse:
    def __init__(self, body, length=None, url=GOOD_URL):
        self._body, self._pos, self._url = body, 0, url
        self.headers = {"Content-Length": str(len(body) if length is None else length)}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n < 0:
            n = len(self._body)
        chunk = self._body[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def geturl(self):
        return self._url


def _patched(obj, name, value):
    """Context manager: temporarily replace obj.name."""
    class _P:
        def __enter__(self):
            self.had = hasattr(obj, name)
            self.old = getattr(obj, name, None)
            setattr(obj, name, value)

        def __exit__(self, *a):
            if self.had:
                setattr(obj, name, self.old)
            else:
                delattr(obj, name)
    return _P()


def _raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc:
        return True
    raise AssertionError("%s not raised" % exc.__name__)


def _download_with(body, length=None, url=GOOD_URL, served_from=GOOD_URL, **kw):
    """Runs updater.download against a fake HTTP response in a fresh temp root."""
    root = tempfile.mkdtemp(prefix="ovupd_")
    with _patched(updater, "_get", lambda u, timeout=60: FakeResponse(body, length, served_from)), \
            _patched(tempfile, "tempdir", root):
        try:
            return updater.download(url, **kw), root
        except Exception:
            leftovers = [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs]
            assert not leftovers, "failed download left files behind: %s" % leftovers
            raise


def test_updater_rejects_untrusted_urls():
    body = b"MZ" + b"x" * 100
    digest = hashlib.sha256(body).hexdigest()
    for bad in ("http://github.com/x/PoE2BuildOverlay-Setup.exe",
                "https://evil.example.com/PoE2BuildOverlay-Setup.exe",
                "https://github.com.evil.example/PoE2BuildOverlay-Setup.exe"):
        _raises(updater.UpdateError, _download_with, body, url=bad, sha256=digest)
    # a redirect that lands on an untrusted host is rejected too
    _raises(updater.UpdateError, _download_with, body, served_from="https://evil.example.com/x.exe",
            sha256=digest)


def test_updater_rejects_truncated_download():
    body = b"MZ" + b"x" * 100
    _raises(updater.UpdateError, _download_with, body, length=len(body) + 500,
            sha256=hashlib.sha256(body).hexdigest())


def test_updater_verifies_sha256():
    body = b"MZ" + b"y" * 300
    _raises(updater.UpdateError, _download_with, body, sha256="0" * 64)
    _raises(updater.UpdateError, _download_with, body, sha256=None)     # no digest: refuse
    path, root = _download_with(body, sha256=hashlib.sha256(body).hexdigest())
    with open(path, "rb") as fh:
        assert fh.read() == body
    assert os.path.dirname(path) != root, "installer must go in its own fresh folder"
    assert os.path.basename(path) == updater.ASSET_NAME


def test_updater_check_reports_digest():
    api = {"tag_name": "v99.0.0", "body": "notes", "assets": [{
        "name": updater.ASSET_NAME, "browser_download_url": GOOD_URL,
        "size": 1234, "digest": "sha256:" + "ab" * 32}]}
    with _patched(updater, "_get", lambda u, timeout=10: FakeResponse(json.dumps(api).encode())):
        info = updater.check()
    assert info["sha256"] == "ab" * 32 and info["size"] == 1234


class FakeRoot:
    def __init__(self, clip=""):
        self.scheduled, self.clip = [], clip
        self.timers, self._next = {}, 0

    def after(self, ms, fn):
        self.scheduled.append(fn)
        self._next += 1
        self.timers["t%d" % self._next] = (ms, fn)
        return "t%d" % self._next

    def after_cancel(self, tid):
        self.timers.pop(tid, None)

    def clipboard_get(self):
        return self.clip


def _bare_overlay(**attrs):
    import ui
    ov = ui.Overlay.__new__(ui.Overlay)     # no window: only what the poll loops use
    ov.root = FakeRoot()
    ov.settings = dict(core.DEFAULT_SETTINGS)
    ov.last_seq, ov.last_text = 1, None
    for k, v in attrs.items():
        setattr(ov, k, v)
    return ov


def test_poll_survives_handler_error():
    import ui
    handled = []

    def handle(kind, val):
        if kind == "boom":
            raise ValueError("bad event")
        handled.append(kind)

    q = queue.Queue()
    q.put(("boom", None))
    q.put(("info", "after the bad one"))
    ov = _bare_overlay(q=q, handle=handle)
    with _patched(ui, "clipboard_seq", lambda: 1):
        ov.poll()
    assert handled == ["info"], "events after a failing one must still be handled"
    assert ov.root.scheduled and ov.root.scheduled[-1].__name__ == "poll", "poll must reschedule"

    # an exception while parsing the clipboard must not stop the loop either
    ov = _bare_overlay(q=queue.Queue(), handle=handle)
    ov.root.clip = "Item Class: Swords"

    def bad_parse(txt):
        raise IndexError("odd item text")
    with _patched(ui, "clipboard_seq", lambda: 2), _patched(ui, "parse_item", bad_parse):
        ov.poll()
    assert ov.root.scheduled[-1].__name__ == "poll"


def test_background_polls_survive_errors():
    import ui

    class BadLog:
        def poll(self):
            raise OSError("Client.txt is locked")

    ov = _bare_overlay(log=BadLog())
    ov.settings["auto_act"] = True
    ov.poll_log()
    assert ov.root.scheduled[-1].__name__ == "poll_log"

    class Watch:
        def poll(self):
            return ["x.zip"]

    def bad_import(paths):
        raise RuntimeError("encrypted zip")
    ov = _bare_overlay(dl_watch=Watch())
    with _patched(ui.importer, "import_files", bad_import):
        ov.poll_downloads()
    assert ov.root.scheduled[-1].__name__ == "poll_downloads"


def test_logwatcher_survives_locked_file():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "Client.txt")
    with open(path, "w") as fh:
        fh.write("start\n")
    w = gamelog.LogWatcher(path)
    w.poll()                                   # remembers the size
    with open(path, "a") as fh:
        fh.write('Generating level 20 area "G2_1"\n')

    def locked(*a, **kw):
        raise PermissionError("locked by the game")
    with _patched(gamelog, "open", locked):
        assert w.poll() == []
    assert w.poll() == [("act", 2)], "the line must be read once the file is readable again"


def test_bad_zip_member_does_not_stop_import():
    good = read_bytes_of_fixture("Act 1.build")
    zpath = os.path.join(tempfile.mkdtemp(), "guide.zip")
    with _zip.ZipFile(zpath, "w") as z:
        z.writestr("bad.build", b"{}")
        z.writestr("good.build", good)
    real_read = _zip.ZipFile.read

    def flaky_read(self, name, pwd=None):
        n = getattr(name, "filename", name)
        if n == "bad.build":
            raise NotImplementedError("compression type 99")
        return real_read(self, name, pwd)
    with _patched(_zip.ZipFile, "read", flaky_read):
        payloads = list(importer._iter_payloads(zpath))
    assert payloads == [good]


def read_bytes_of_fixture(name):
    with open(os.path.join(BUNDLED, name), "rb") as fh:
        return fh.read()


def test_malformed_build_files_are_skipped():
    folder = tempfile.mkdtemp(prefix="badguide_")
    good_slot = {"inventory_id": "Helm1", "additional_text": "Iron Hat\n1. +20 to maximum Life",
                 "level_interval": [5, 30]}
    build = {"name": "Act 1 - Odd Guide", "inventory_slots": [
        "not a slot", None, good_slot,
        {"inventory_id": "Boots1", "additional_text": 5},
        {"inventory_id": "Belt1", "additional_text": "Belt", "level_interval": []},
        {"inventory_id": "Ring1", "additional_text": "Ring", "level_interval": ["x"]},
    ]}
    with open(os.path.join(folder, "Act 1.build"), "w") as fh:
        json.dump(build, fh)
    with open(os.path.join(folder, "List.build"), "w") as fh:
        json.dump([1, 2, 3], fh)
    with open(os.path.join(folder, "Slots.build"), "w") as fh:
        json.dump({"name": "Act 2 - Odd Guide", "inventory_slots": "nope"}, fh)
    with open(os.path.join(folder, "overrides.json"), "w") as fh:
        json.dump({"Act 1": {"Helm1": {"+# to maximum life": "lots", "+#% to fire resistance": 30},
                             "Boots1": ["x"]}}, fh)

    vs = core.load_build(folder)
    act1 = next(v for v in vs if v["label"] == "Act 1")
    helm = next(s for s in act1["slots"] if s["inv"] == "Helm1")
    assert helm["base"] == "Iron Hat" and helm["level"] == 5
    life = next(r for r in helm["reqs"] if "life" in r["key"])
    assert life["min"] == 20, "a non-numeric override must be ignored, not crash"
    assert any("fire" in r["key"] and r["min"] == 30 for r in helm["reqs"])
    by_inv = {s["inv"]: s for s in act1["slots"]}
    assert by_inv["Belt1"]["level"] == 1 and by_inv["Ring1"]["level"] == 1

    # an overrides file that is not an object at all
    with open(os.path.join(folder, "overrides.json"), "w") as fh:
        json.dump(["not", "a", "dict"], fh)
    assert core.load_build(folder)


def test_settings_file_of_wrong_shape():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "settings.json")
    for wrong in (["a", "list"], [["k", "v"]], 5, None):
        with open(path, "w") as fh:
            json.dump(wrong, fh)
        assert core.load_json(path, {"x": 1}) == {"x": 1}, wrong
    # Notepad and PowerShell save UTF-8 with a BOM; that must still load
    with open(path, "w", encoding="utf-8-sig") as fh:
        json.dump({"x": 2, "y": 3}, fh)
    assert core.load_json(path, {"x": 1}) == {"x": 2, "y": 3}


def test_save_json_is_atomic_and_logs_failures():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "settings.json")
    core.save_json(path, {"a": 1})
    assert core.load_json(path, {}) == {"a": 1}
    assert os.listdir(d) == ["settings.json"], "no temp files may be left behind"

    blocker = os.path.join(d, "file")
    with open(blocker, "w") as fh:
        fh.write("x")
    core.save_json(os.path.join(blocker, "sub", "settings.json"), {"a": 1})   # parent is a file
    with open(core.LOG_PATH, encoding="utf-8") as fh:
        assert "save_json" in fh.read()


# --------------------------------------------------------------------------- #
#  Review round 2: hotkey loop, single instance, races, fetch temp files,
#  guides without a link
# --------------------------------------------------------------------------- #
import threading          # noqa: E402

import winsys             # noqa: E402


def test_hotkey_loop_stops_on_getmessage_error():
    q = queue.Queue()
    replies = iter([(1, 0x0312, 7), (-1, 0, 0), (1, 0x0312, 7)])   # hotkey, error, never reached
    calls = []

    def get_message(msg):
        calls.append(1)
        ret, message, wparam = next(replies)
        msg.message, msg.wParam = message, wparam
        return ret
    winsys.pump_messages(get_message, {7: "toggle"}, q)
    got = []
    while not q.empty():
        got.append(q.get_nowait())
    assert got[0] == ("hotkey", "toggle"), got
    assert got[1][0] == "error" and len(got) == 2, got
    assert len(calls) == 2, "the loop must stop at -1 instead of spinning"


def test_hotkey_registration_messages():
    q = queue.Queue()

    def register(hid, mods, vk):
        return vk != winsys.VK["F7"]
    ids = winsys.register_hotkeys({"toggle": "F6", "equip": "F7", "bad": "Ctrl+Banana"}, register, q)
    assert sorted(ids.values()) == ["toggle"], ids
    msgs = [q.get_nowait()[1] for _ in range(q.qsize())]
    assert any("F7" in m and "taken" in m for m in msgs), msgs
    assert any("Banana" in m and "not a valid" in m for m in msgs), msgs
    assert not any("Banana" in m and "taken" in m for m in msgs), msgs


def test_win32_signatures_are_declared():
    if sys.platform != "win32":
        return
    from ctypes import wintypes
    u = winsys.user32()
    assert u.GetMessageW.restype is wintypes.BOOL and u.GetMessageW.argtypes
    assert u.RegisterHotKey.restype is wintypes.BOOL and u.RegisterHotKey.argtypes


def test_single_instance_mutex():
    if sys.platform != "win32":
        return
    import app
    name = "Local\\PoE2BuildOverlay_test_%d" % os.getpid()
    assert app.already_running(name) is False
    assert app.already_running(name) is True, "a second instance must be detected"
    assert app._MUTEXES, "the mutex handle must be kept open for the app's lifetime"


def test_run_bg_refuses_second_job_while_busy():
    ov = _bare_overlay(busy=False)
    started, release = threading.Event(), threading.Event()
    ran = []

    def job(tag):
        ran.append(tag)
        started.set()
        release.wait(5)
    assert ov.run_bg(job, "first") is True
    assert ov.busy is True, "busy must be set before run_bg returns"
    started.wait(5)
    assert ov.run_bg(job, "second") is False
    release.set()
    for _ in range(100):
        if not ov.busy:
            break
        time.sleep(0.02)
    assert ran == ["first"] and ov.busy is False


def test_imports_do_not_run_concurrently():
    active, peak = [0], [0]
    real = importer.folder_for

    def slow_folder_for(data):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(0.15)
        try:
            return real(data)
        finally:
            active[0] -= 1
    src = os.path.join(BUNDLED, "Act 1.build")
    with _patched(importer, "folder_for", slow_folder_for):
        ts = [threading.Thread(target=importer.import_files, args=([src],)) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(10)
    assert peak[0] == 1, "two imports ran at the same time"


def test_fetch_cleans_up_and_sanitizes_names():
    class FakeDownload:
        def __init__(self, name, body):
            self.suggested_filename, self.body = name, body

        def save_as(self, path):
            with open(path, "wb") as fh:
                fh.write(self.body)

    good = read_bytes_of_fixture("Act 1.build")
    out = tempfile.mkdtemp()
    paths = importer.save_downloads([FakeDownload("a/../../evil.build", good),
                                     FakeDownload("..\\..\\x.zip", b"z"), FakeDownload("", good)], out)
    for p in paths:
        assert os.path.dirname(os.path.abspath(p)) == os.path.abspath(out), p
    assert len(set(paths)) == 3

    seen = {}

    def fake_fetch(url, status=None, out_dir=None):
        seen["dir"] = out_dir
        p = os.path.join(out_dir, "Act 1.build")
        with open(p, "wb") as fh:
            fh.write(good)
        return [p]
    with _patched(importer, "fetch_from_mobalytics", fake_fetch):
        res = importer.fetch_and_import("https://mobalytics.gg/poe-2/builds/test-guide")
    assert res == {"Test Guide": ["Act 1"]}, res
    assert not os.path.exists(seen["dir"]), "temp download folder must be removed"

    def failing_fetch(url, status=None, out_dir=None):
        seen["dir"] = out_dir
        with open(os.path.join(out_dir, "partial.build"), "wb") as fh:
            fh.write(b"{")
        raise importer.FetchError("no button")
    with _patched(importer, "fetch_from_mobalytics", failing_fetch):
        _raises(importer.FetchError, importer.fetch_and_import,
                "https://mobalytics.gg/poe-2/builds/test-guide")
    assert not os.path.exists(seen["dir"]), "temp folder must be removed on failure too"


def test_guide_without_link_stays_in_one_folder():
    with open(os.path.join(BUNDLED, "Act 1.build"), encoding="utf-8-sig") as fh:
        base = json.load(fh)
    base.pop("link", None)
    zpath = os.path.join(tempfile.mkdtemp(), "nolink.zip")
    with _zip.ZipFile(zpath, "w") as z:
        for act in ("Act 1", "Act 2", "Act 3"):
            d = dict(base, name="%s - [1.0] Linkless Lancer - League" % act)
            z.writestr(act + ".build", json.dumps(d))
    res = importer.import_files([zpath])
    assert res == {"Linkless Lancer": ["Act 1", "Act 2", "Act 3"]}, res
    res = importer.import_files([zpath])                      # downloaded again
    assert list(res) == ["Linkless Lancer"], res
    assert not any(n.startswith("Linkless Lancer (") for n in os.listdir(core.BUILDS_DIR))


# --------------------------------------------------------------------------- #
#  Modern, accessible UI: theme tokens, contrast, text size, high contrast
# --------------------------------------------------------------------------- #
import theme              # noqa: E402

TEXT_ROLES = ("fg", "dim", "good", "bad", "warn", "val", "title", "h", "accent")


def test_contrast_ratio_matches_wcag_reference():
    assert abs(theme.contrast_ratio("#000000", "#ffffff") - 21.0) < 0.01
    assert abs(theme.contrast_ratio("#777777", "#ffffff") - 4.48) < 0.01
    assert theme.contrast_ratio("#123456", "#123456") == 1.0


def test_text_meets_wcag_aa_even_over_a_white_game_scene():
    # The window is translucent: worst case is a pure white scene behind it at the
    # lowest opacity the menu offers.
    for hc in (False, True):
        pal = theme.palette(hc)
        need = 7.0 if hc else 4.5
        for surface in ("bg", "surface"):
            back = theme.composite(pal[surface], "#ffffff", min(theme.OPACITY_CHOICES))
            for role in TEXT_ROLES:
                r = theme.contrast_ratio(pal[role], back)
                assert r >= need, "%s on %s (hc=%s): %.2f < %s" % (role, surface, hc, r, need)
        # button labels on button faces, and the focus ring against the window (non-text 3:1)
        for face in ("button", "button_hover"):
            assert theme.contrast_ratio(pal["fg"], pal[face]) >= need, face
        assert theme.contrast_ratio(pal["focus"], pal["bg"]) >= 3.0
        assert theme.contrast_ratio(pal["focus"], pal["surface"]) >= 3.0
        # a button whose fill matches its background needs a visible outline (non-text 3:1)
        for surface in ("bg", "surface"):
            if theme.contrast_ratio(pal["button"], pal[surface]) < 1.2:
                assert pal["button_ring"] and theme.contrast_ratio(pal["button_ring"], pal[surface]) >= 3.0, \
                    "buttons are invisible on %s (hc=%s)" % (surface, hc)


def test_text_size_is_clamped_and_scales_every_font():
    assert theme.clamp_font_size(3) == theme.MIN_FONT
    assert theme.clamp_font_size(99) == theme.MAX_FONT
    assert theme.clamp_font_size("x") == theme.DEFAULT_FONT
    small, big = theme.fonts(10, families=set()), theme.fonts(16, families=set())
    for k in small:
        assert big[k][1] > small[k][1], k
    assert small["small"][1] >= theme.MIN_FONT - 1, "no text may shrink below a readable size"


def test_fonts_prefer_modern_families_with_fallbacks():
    f = theme.fonts(11, families={"Segoe UI Variable Text", "Segoe UI", "Cascadia Mono", "Consolas"})
    assert f["ui"][0] == "Segoe UI Variable Text" and f["body"][0] == "Cascadia Mono"
    f = theme.fonts(11, families={"Segoe UI", "Consolas"})
    assert f["ui"][0] == "Segoe UI" and f["body"][0] == "Consolas"
    f = theme.fonts(11, families=set())
    assert f["ui"][0] and f["body"][0]          # still something usable


def test_system_high_contrast_is_a_safe_bool():
    assert theme.system_high_contrast() in (True, False)


def test_text_size_and_high_contrast_controls():
    rebuilt = []
    ov = _bare_overlay()
    ov.rebuild_ui = lambda: rebuilt.append(1)
    ov.settings["font_size"] = theme.MAX_FONT - 1
    ov.change_font_size(+1)
    assert ov.settings["font_size"] == theme.MAX_FONT and rebuilt
    ov.change_font_size(+1)
    assert ov.settings["font_size"] == theme.MAX_FONT, "must not grow past the maximum"
    ov.change_font_size(0)                                   # reset
    assert ov.settings["font_size"] == theme.DEFAULT_FONT
    assert core.load_json(core.SETTINGS_PATH, {})["font_size"] == theme.DEFAULT_FONT, "must persist"
    before = bool(ov.settings.get("high_contrast"))
    ov.toggle_high_contrast()
    assert ov.settings["high_contrast"] is (not before)


def test_verdict_state_drives_the_status_strip():
    import ui
    assert ui.verdict_state([("UPGRADE for Set 1", "good")]) == "good"
    assert ui.verdict_state([("x", "dim"), ("DOWNGRADE: -12 DPS", "bad")]) == "bad"
    assert ui.verdict_state([("Poor fit for this slot", "bad"), ("Build fit 0% → 14%", "dim")]) == "bad"
    assert ui.verdict_state([("nothing here", "dim")]) is None


# --------------------------------------------------------------------------- #
#  Quality of life: click-through lock, auto-collapse, resizable width, on screen
# --------------------------------------------------------------------------- #
import windowing          # noqa: E402


def test_click_through_sets_and_clears_window_styles():
    class FakeUser32:
        def __init__(self):
            self.style = 0x00080000          # already layered (translucent window)
            self.set_calls = []

        def GetWindowLongW(self, hwnd, idx):
            return self.style

        def SetWindowLongW(self, hwnd, idx, value):
            self.set_calls.append((hwnd, idx, value))
            self.style = value
            return 1
    u = FakeUser32()
    assert winsys.set_click_through(1234, True, user=u) is True
    assert u.style & winsys.WS_EX_TRANSPARENT and u.style & winsys.WS_EX_LAYERED
    assert u.set_calls[-1][:2] == (1234, winsys.GWL_EXSTYLE)
    winsys.set_click_through(1234, False, user=u)
    assert not u.style & winsys.WS_EX_TRANSPARENT
    assert u.style & winsys.WS_EX_LAYERED, "must stay layered: opacity depends on it"


def test_lock_hotkey_toggles_click_through():
    import ui
    calls = []
    ov = _bare_overlay()
    ov.window_handle = lambda: 99
    ov.update_bar = lambda: None
    ov.message = lambda *a, **k: None
    ov.settings["click_through"] = False
    with _patched(ui, "set_click_through", lambda h, on: calls.append((h, on)) or True):
        ov.handle("hotkey", "lock")
        assert ov.settings["click_through"] is True and calls[-1] == (99, True)
        ov.handle("hotkey", "lock")
        assert ov.settings["click_through"] is False and calls[-1] == (99, False)
    assert "hotkey_lock" in core.DEFAULT_SETTINGS


def test_auto_collapse_after_a_copied_item():
    ov = _bare_overlay()
    flips = []

    def fake_toggle():
        ov.settings["collapsed"] = not ov.settings.get("collapsed")
        flips.append(ov.settings["collapsed"])
    ov.toggle_collapse = fake_toggle
    ov.settings.update(auto_collapse_secs=5, collapsed=True)
    ov._collapse_timer = None
    ov.pointer_inside = False

    def fire():
        """Tk drops a timer when it runs; do the same here."""
        (tid, (ms, fn)), = ov.root.timers.items()
        del ov.root.timers[tid]
        fn()
        return ms

    ov.on_new_item_shown()
    assert flips == [False], "a collapsed overlay opens to show the new item"
    (ms, _), = ov.root.timers.values()
    assert ms == 5000
    ov.on_new_item_shown()                       # another copy restarts the countdown
    assert len(ov.root.timers) == 1

    ov.pointer_inside = True                     # reading it: don't fold under the mouse
    fire()
    assert ov.settings["collapsed"] is False and len(ov.root.timers) == 1
    ov.pointer_inside = False
    fire()
    assert ov.settings["collapsed"] is True, "folds back to the verdict bar"
    assert not ov.root.timers

    ov.settings["auto_collapse_secs"] = 0        # off
    ov.root.timers.clear()
    ov.on_new_item_shown()
    assert not ov.root.timers


def test_open_panel_folds_back_with_auto_read_too():
    ov = _bare_overlay()
    flips = []
    ov.toggle_collapse = lambda: (ov.settings.update(collapsed=not ov.settings.get("collapsed")),
                                  flips.append(ov.settings["collapsed"]))
    ov.settings.update(auto_collapse_secs=5, collapsed=False)
    ov._collapse_timer = None
    ov.pointer_inside = False
    ov.restart_collapse_timer()
    (ms, fn), = ov.root.timers.values()
    assert ms == 5000 and flips == [], "starts the countdown, doesn't open or close yet"
    ov.root.timers.clear()
    fn()
    assert flips == [True], "the open panel folds back to the bar"
    ov.restart_collapse_timer()                  # already folded: nothing to time
    assert not ov.root.timers and flips == [True]


def test_auto_read_opens_the_check_for_a_few_seconds():
    calls = []
    ov = _bare_overlay(last_item=None, view="item", equipped={}, visible=True,
                       refresh=lambda: None, message=lambda *a: None,
                       on_new_item_shown=lambda secs=None: calls.append(("open", secs)),
                       restart_collapse_timer=lambda: calls.append("timer"))
    ov.variant = lambda: _gear_variant()
    ov.settings.update(auto_peek_secs=5)
    ov.on_screen_read({"hovered": read_fixture_text("Rings", "Rune Turn", "Ruby Ring"), "worn": []},
                      auto=True)
    assert calls == [("open", 5)], calls
    calls.clear()
    ov.visible = False                                  # hidden with F6: auto read doesn't show it
    ov.on_screen_read({"hovered": read_fixture_text("Rings", "Dusk Nail", "Ruby Ring"), "worn": []},
                      auto=True)
    assert calls == [], calls


def test_new_item_opens_then_folds_after_the_given_seconds():
    ov = _bare_overlay()
    flips = []
    ov.toggle_collapse = lambda: (ov.settings.update(collapsed=not ov.settings.get("collapsed")),
                                  flips.append(ov.settings["collapsed"]))
    ov.settings.update(auto_collapse_secs=10, collapsed=True)
    ov._collapse_timer = None
    ov.pointer_inside = False
    ov.on_new_item_shown(5)
    (ms, fn), = ov.root.timers.values()
    assert ms == 5000 and flips == [False], "opens now"
    fn()
    assert flips == [False, True], "folds back to the bar"


def test_width_is_clamped_and_converted_to_columns():
    assert windowing.clamp_width(50) == windowing.MIN_WIDTH
    assert windowing.clamp_width(99999) == windowing.MAX_WIDTH
    assert windowing.clamp_width("x") == windowing.DEFAULT_WIDTH
    assert windowing.width_to_columns(500, char_px=10) == 50 - windowing.TEXT_PAD_COLS
    assert windowing.width_to_columns(10, char_px=10) >= windowing.MIN_COLUMNS


def test_drag_resize_changes_width_and_saves():
    ov = _bare_overlay()
    applied = []
    ov.apply_width = lambda px: applied.append(px)
    ov.settings["width"] = 430
    ov.resize_start(type("E", (), {"x_root": 1000})())
    ov.resize_move(type("E", (), {"x_root": 1120})())
    assert applied[-1] == 550
    ov.resize_move(type("E", (), {"x_root": 0})())
    assert applied[-1] == windowing.MIN_WIDTH
    ov.resize_end(None)
    assert core.load_json(core.SETTINGS_PATH, {})["width"] == windowing.MIN_WIDTH


def test_snap_to_screen_edges():
    area = (0, 0, 1920, 1040)                    # work area (taskbar excluded)
    assert windowing.snap(10, 300, 400, 200, [area]) == (0, 300)
    assert windowing.snap(1510, 300, 400, 200, [area]) == (1520, 300)   # right edge
    assert windowing.snap(700, 830, 400, 200, [area]) == (700, 840)     # bottom edge
    assert windowing.snap(700, 300, 400, 200, [area]) == (700, 300)     # far from edges
    two = [area, (1920, 0, 3840, 1080)]
    assert windowing.snap(1930, 5, 400, 200, two) == (1920, 0), "snaps on the second monitor"


def test_keep_on_screen_after_a_monitor_is_gone():
    primary = [(0, 0, 1920, 1040)]
    # saved on a second monitor that's no longer connected
    assert windowing.keep_visible(2500, 300, 400, 200, primary) == (1520, 300)
    assert windowing.keep_visible(-900, -50, 400, 200, primary) == (0, 0)
    # already visible: untouched
    assert windowing.keep_visible(100, 100, 400, 200, primary) == (100, 100)
    # wider than the screen: left edge stays reachable
    assert windowing.keep_visible(300, 100, 2500, 200, primary)[0] == 0


def test_monitor_areas_is_safe():
    areas = windowing.monitor_areas()
    assert areas and all(len(a) == 4 and a[2] > a[0] and a[3] > a[1] for a in areas)


def test_corner_positions():
    area = (0, 0, 1920, 1040)
    assert windowing.corner_position("upper_left", 400, 200, area) == (0, 0)
    assert windowing.corner_position("upper_right", 400, 200, area) == (1520, 0)
    assert windowing.corner_position("lower_left", 400, 200, area) == (0, 840)
    assert windowing.corner_position("lower_right", 400, 200, area) == (1520, 840)
    assert windowing.corner_position("upper_left", 400, 200, (-1920, 0, 0, 1080)) == (-1920, 0)
    assert (core.DEFAULT_SETTINGS["x"], core.DEFAULT_SETTINGS["y"]) == (0, 0), "starts upper left"


def test_move_to_corner_saves_position():
    ov = _bare_overlay()
    moved = []

    class R(FakeRoot):
        def winfo_width(self):
            return 400

        def winfo_height(self):
            return 200

        def winfo_x(self):
            return 700

        def winfo_y(self):
            return 500

        def geometry(self, g):
            moved.append(g)
    ov.root = R()
    import ui
    with _patched(ui.windowing, "monitor_areas", lambda: [(0, 0, 1920, 1040)]):
        ov.move_to_corner("upper_left")
    assert moved[-1] == "+0+0"
    assert (ov.settings["x"], ov.settings["y"]) == (0, 0)
    assert core.load_json(core.SETTINGS_PATH, {})["x"] == 0


# --------------------------------------------------------------------------- #
#  One-glance verdict headline (controller-friendly)
# --------------------------------------------------------------------------- #
def _act1():
    return core.load_build(os.path.join(core.BUILDS_DIR, "Test Guide"))[1]


def test_headline_compares_weapon_dps_with_equipped():
    sword, old = core.parse_item(read("sword.txt")), core.parse_item(read("old.txt"))
    act1 = _act1()
    text, tag = core.compare_headline(sword, act1, {"Weapon1:0": read("old.txt")})
    nd, od = core.weapon_dps(sword)["total"], core.weapon_dps(old)["total"]
    word = core.verdict(core.fit_slots(sword, act1)[0][1], sword, old, core.fit_slots(sword, act1)[0][0])[0].split()[0]
    assert word in text, text
    assert "DPS %.1f → %.1f" % (od, nd) in text, text
    assert "%+.1f" % (nd - od) in text, text
    assert tag in ("good", "bad", "warn")
    assert text[0] in "▲▼●", "a symbol too, so the verdict isn't told by colour alone"


def test_headline_without_equipped_item():
    sword = core.parse_item(read("sword.txt"))
    text, tag = core.compare_headline(sword, _act1(), {})
    assert "DPS %.1f" % core.weapon_dps(sword)["total"] in text
    assert "no equipped item" in text.lower() and "F7" in text


def test_headline_for_non_weapons_shows_stat_changes():
    ring = core.parse_item(read("ring.txt"))
    text, _ = core.compare_headline(ring, _act1(), {"Ring1:0": read("ring.txt")})
    assert "DPS" not in text and "SIDEGRADE" in text, text


def _ring_variant(both=True):
    slots = [{"id": "Ring1:0", "inv": "Ring1", "label": "Ring", "base": "Ruby Ring", "level": 1,
              "reqs": [{"key": "+# to maximum life", "min": 40}]}]
    if both:
        slots.append(dict(slots[0], id="Ring2:0", inv="Ring2"))
    return {"label": "Act 2", "slots": slots}


def _ring(name, life):
    return "Item Class: Rings\nRarity: Rare\n--------\n%s\nRuby Ring\n--------\n+%d to maximum life\n" % (name, life)


def test_ring_is_compared_with_both_worn_rings():
    new = core.parse_item(_ring("Soul Loop", 30))
    eq = {"Ring1:0": _ring("Rune Turn", 17), "Ring2:0": _ring("Miracle Grip", 40)}
    for v in (_ring_variant(), _ring_variant(both=False)):     # a guide may list one ring only
        lines, _ = core.build_report(new, v, eq)
        heads = [(t, tag) for t, tag in lines if isinstance(tag, tuple) and "headline" in tag]
        text = "\n".join(t for t, _ in heads)
        assert len(heads) == 3, heads
        assert "Better than your Left ring (Rune Turn)" in heads[0][0], heads[0]
        assert heads[0][1][0] == "good"
        left = next(t for t, _ in heads if t.lstrip("▲▼● ").startswith("Left ring"))
        right = next(t for t, _ in heads if t.lstrip("▲▼● ").startswith("Right ring"))
        assert "UPGRADE" in left and "Life +13" in left, left
        assert "DOWNGRADE" in right and "Life -10" in right, right


def test_stat_changes_list_what_is_better_and_worse():
    new = core.parse_item(_ring("Soul Loop", 30) + "+13% to Fire Resistance\n")
    old = core.parse_item(_ring("Rune Turn", 17) + "+80 to Accuracy Rating\n")
    better, worse = core.stat_changes(new, old, ["+# to maximum life", "+#% to fire resistance",
                                                 "+# to accuracy rating"])
    assert ("+13 to maximum life", 13.0) in better and ("+13% to fire resistance", 13.0) in better, better
    assert worse == [("-80 to accuracy rating", -80.0)], worse
    assert not any("total" in t.lower() for t, _ in better + worse), "no double count of res"
    assert core._signed("Gain X life per enemy killed", -6) == "Gain -6 life per enemy killed"


def test_ring_report_lists_stats_under_each_hand():
    new = core.parse_item(_ring("Soul Loop", 30))
    eq = {"Ring1:0": _ring("Rune Turn", 17), "Ring2:0": _ring("Miracle Grip", 40)}
    lines, _ = core.build_report(new, _ring_variant(), eq)
    text = [t for t, _ in lines]
    left = next(i for i, t in enumerate(text) if "Left ring (Rune Turn):" in t)
    right = next(i for i, t in enumerate(text) if "Right ring (Miracle Grip):" in t)
    assert "▲ +13 to maximum life" in text[left + 1] and lines[left + 1][1] == "good", lines[left + 1]
    assert "▼ -10 to maximum life" in text[right + 1] and lines[right + 1][1] == "bad", lines[right + 1]
    heads = [t for t, tag in lines if isinstance(tag, tuple) and "headline" in tag]
    assert heads[0].startswith("▲ Better than"), "the bar still shows the summary first"


def test_only_the_stats_the_build_asks_for_are_compared():
    v = _ring_variant()
    for slot in v["slots"]:
        slot["reqs"] = slot["reqs"] + [{"key": "+#% to fire resistance", "min": 20}]
    new = core.parse_item(_ring("Soul Loop", 30) + "+13% to Fire Resistance\n+52 to Evasion Rating\n")
    eq = {"Ring1:0": _ring("Rune Turn", 17) + "+80 to Accuracy Rating\n", "Ring2:0": _ring("Miracle Grip", 40)}
    lines, _ = core.build_report(new, v, eq)
    head = [t for t, tag in lines if isinstance(tag, tuple) and "headline" in tag]
    stats = [t.strip() for t, tag in lines if tag in ("good", "bad") and t.lstrip()[:1] in ("▲", "▼")]
    assert "▲ +13% to fire resistance" in stats and "▲ +13 to maximum life" in stats, stats
    assert not any("evasion" in t or "accuracy" in t for t in stats + head), (stats, head)
    assert "Fire res +13" in head[1], head
    assert core._short("#% increased cast speed") == "Cast speed"


def test_slot_without_guide_targets_says_so():
    v = _ring_variant()
    for slot in v["slots"]:
        slot["reqs"] = []
    eq = {"Ring1:0": _ring("Rune Turn", 17), "Ring2:0": _ring("Miracle Grip", 40)}
    lines, _ = core.build_report(core.parse_item(_ring("Soul Loop", 30)), v, eq)
    text = "\n".join(t for t, _ in lines)
    assert "maximum life" not in text.split("Rings · ")[0].replace("Life", ""), text
    assert "no stat targets" in text.lower(), text


def test_ring_summary_for_both_and_neither():
    eq = {"Ring1:0": _ring("Rune Turn", 17), "Ring2:0": _ring("Miracle Grip", 20)}
    lines, _ = core.build_report(core.parse_item(_ring("Soul Loop", 45)), _ring_variant(), eq)
    assert "Better than both your rings" in lines[1][0], lines[1]
    lines, _ = core.build_report(core.parse_item(_ring("Soul Loop", 5)), _ring_variant(), eq)
    assert "Worse than both your rings" in lines[1][0] and lines[1][1][0] == "bad", lines[1]
    lines, _ = core.build_report(core.parse_item(_ring("Soul Loop", 30)), _ring_variant(),
                                 {"Ring1:0": _ring("Rune Turn", 17)})
    text = "\n".join(t for t, _ in lines)
    assert "Right ring: nothing saved" in text, text


def test_report_starts_with_the_headline():
    sword = core.parse_item(read("sword.txt"))
    lines, _ = core.build_report(sword, _act1(), {"Weapon1:0": read("old.txt")})
    head_text, head_tag = lines[1]
    assert isinstance(head_tag, tuple) and "headline" in head_tag, lines[:3]
    assert head_text == core.compare_headline(sword, _act1(), {"Weapon1:0": read("old.txt")})[0]


# --------------------------------------------------------------------------- #
#  Live mode: read the hovered item's tooltip off the screen (Windows OCR)
# --------------------------------------------------------------------------- #
import livemode           # noqa: E402


def _helm_ocr():
    with open(os.path.join(DATA, "helm_tooltip_ocr.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _sampler(name_rgb=(215, 195, 105), red_px=0):
    """Fake pixel sampler: name lines get name_rgb, the requires line gets red_px red pixels."""
    def sample(line):
        if line["text"].upper().startswith("REQUIRES"):
            return (183, 178, 175), red_px
        return name_rgb, 0
    return sample


def test_tooltip_is_found_among_other_screen_text():
    tip = livemode.find_tooltip(_helm_ocr()["lines"])
    assert [l["text"] for l in tip["names"]] == ["SORROW CROWN", "VISORED HELM"]
    assert tip["cls"] == "Helmets"
    body = [l["text"] for l in tip["body"]]
    assert body[0] == "ARMOUR: 59" and body[-1] == "2.2 LIFE REGENERATION PER SECOND", body
    assert not any("Buy" in t or "Results" in t or "Inspect" in t for t in body)


def test_no_tooltip_on_screen():
    lines = [l for l in _helm_ocr()["lines"] if l["text"] != "HELMET"]
    assert livemode.find_tooltip(lines) is None
    assert livemode.find_tooltip([]) is None
    assert livemode.read_tooltip([], _sampler()) is None


def test_tooltip_becomes_item_text_the_parser_reads():
    data = _helm_ocr()
    text = livemode.read_tooltip(data["lines"], _sampler(red_px=data["colours"]["requires_red_px"]))
    item = core.parse_item(text)
    assert item, text
    assert (item["class"], item["rarity"]) == ("Helmets", "Rare")
    assert (item["name"], item["base"]) == ("Sorrow Crown", "Visored Helm")
    assert item["req_level"] == 16
    assert item["stats"]["__prop_armour"] == 59 and item["stats"]["__prop_evasion rating"] == 51
    assert item["stats"]["+# to maximum life"] == 46
    assert item["stats"]["#% increased critical hit chance"] == 18
    assert item["cannot_use"], "a red requirement means you can't equip it yet"
    ok = core.parse_item(livemode.read_tooltip(data["lines"], _sampler(red_px=0)))
    assert not ok["cannot_use"]


def test_rarity_from_name_colour():
    assert livemode.rarity_from((215, 195, 105), 2) == "Rare"
    assert livemode.rarity_from((175, 96, 37), 2) == "Unique"
    assert livemode.rarity_from((136, 136, 255), 1) == "Magic"
    assert livemode.rarity_from((200, 200, 200), 1) == "Normal"


def test_weapon_tooltip_gives_the_same_dps_as_a_copied_item():
    def L(text, y, w=300):
        return {"text": text, "x": 400 - w // 2, "y": y, "w": w, "h": 15}
    lines = [L("STORM HUNGER", 100, 160), L("BROADSWORD", 122, 140), L("ONE HAND SWORD", 150, 150),
             L("PHYSICAL DAMAGE: 16-28", 172), L("ELEMENTAL DAMAGE: 2-3, 1-5", 194),
             L("CRITICAL HIT CHANCE: 5.65%", 216), L("ATTACKS PER SECOND: 1.61", 238),
             L("REQUIRES: LEVEL 6, 8 STR, 9 DEX", 270), L("13% INCREASED CRITICAL HIT CHANCE", 300)]
    item = core.parse_item(livemode.read_tooltip(lines, _sampler()))
    copied = core.parse_item(read("sword.txt"))
    assert item["class"] == "One Hand Swords"
    assert abs(core.weapon_dps(item)["total"] - core.weapon_dps(copied)["total"]) < 0.05


def test_overlay_own_text_is_ignored():
    lines = _helm_ocr()["lines"]
    inside_overlay = (100, 100, 700, 450)        # the overlay sitting on top of the tooltip
    assert livemode.find_tooltip(lines, exclude=inside_overlay) is None


def test_pixel_sampler_reads_text_colour():
    w, h = 20, 10
    px = bytearray(b"\x10\x10\x10\xff" * (w * h))          # dark background (BGRA)
    for y in range(2, 8):
        for x in range(2, 18):
            i = (y * w + x) * 4
            px[i:i + 3] = bytes((105, 195, 215)) if x < 15 else bytes((40, 40, 220))
    rgb, red = livemode.Sampler(bytes(px), w, h)({"x": 0, "y": 0, "w": w, "h": h})
    assert abs(rgb[0] - 215) < 25 and abs(rgb[2] - 105) < 40, rgb
    assert red == 6 * 3










# --------------------------------------------------------------------------- #
#  Build check lists every saved piece of gear, flasks and charms included
# --------------------------------------------------------------------------- #
FLASK_TEXT = """Item Class: Mana Flasks
Rarity: Normal
--------
Greater Mana Flask
--------
Requires: Level 10
--------
Item Level: 12
"""


def _gear_variant():
    return {"label": "Act 2", "slots": [
        {"id": "Helm1:0", "inv": "Helm1", "label": "Helmet", "base": "Visored Helm", "level": 1,
         "reqs": [{"key": "+# to maximum life", "min": 30}]},
        {"id": "Flask1:0", "inv": "Flask1", "label": "Life flask", "base": "Life Flask", "level": 1,
         "reqs": []},
        {"id": "Flask1:1", "inv": "Flask1", "label": "Mana flask", "base": "Mana Flask", "level": 1,
         "reqs": []},
    ]}


def test_build_check_lists_saved_flasks():
    lines, _ = core.build_overview(_gear_variant(), {"Flask1:1": FLASK_TEXT})
    text = "\n".join(t for t, _ in lines)
    assert "Your gear" in text, text
    gear = text.split("Your gear", 1)[1]
    assert "Mana flask" in gear and "Greater Mana Flask" in gear, gear
    assert "Life flask" in gear and "not saved" in gear, "unsaved slots say so"
    assert "1 of 3 slots saved" in text, "flasks count as slots too"


def test_build_check_lists_gear_outside_the_guide():
    eq = {"Weapon2:0": read("old.txt")}         # weapon swap: no guide slot for it
    lines, _ = core.build_overview(_gear_variant(), eq)
    gear = "\n".join(t for t, _ in lines).split("Your gear", 1)[1]
    assert "Polished Broadsword" in gear, gear


def test_ocr_engine_is_rebuilt_after_a_windows_error():
    made = []

    class Engine:
        def __init__(self):
            made.append(self)
            self.fail = len(made) == 1          # the first engine breaks once

        def __call__(self, px, w, h):
            if self.fail:
                raise MemoryError("bad allocation")
            return ["ok"]
    ocr = livemode.Recovering(Engine)
    try:
        ocr(b"", 1, 1)
        assert False, "the error is still reported (and logged by the watcher)"
    except MemoryError:
        pass
    assert ocr(b"", 1, 1) == ["ok"] and len(made) == 2, "next look uses a fresh engine"
    assert ocr(b"", 1, 1) == ["ok"] and len(made) == 2, "a working engine is kept"


# --------------------------------------------------------------------------- #
#  Screen read: once per key press. Hovered item + worn items (Shift-compare / EQUIPPED)
# --------------------------------------------------------------------------- #
def _fixture(name):
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return json.load(fh)["lines"]


def _measured(line):
    """Sampler for fixtures that carry each line's measured colour."""
    return tuple(line["rgb"]), line["red"]


def test_policy_screen_is_read_only_when_asked():
    """GGG: 'Reading from the screen or clipboard may only be performed once per manual key press.'"""
    assert not hasattr(livemode, "LiveWatcher") and not hasattr(livemode, "POLL_SECS")
    calls = []
    reader = livemode.ScreenReader(capture=lambda: calls.append(1) or (b"\0" * 16, 2, 2, 0, 0),
                                   ocr=lambda px, w, h: [], foreground=lambda: True,
                                   cursor=lambda: None, exclude=lambda: None, q=queue.Queue())
    time.sleep(0.05)
    assert calls == [], "nothing is read until a key is pressed"
    reader.read()
    assert calls == [1], "one press, one screen read"


def test_worn_weapon_tooltip_is_recognised():
    tips = livemode.find_tooltips(_fixture("worn_tooltip_ocr.json"))
    assert len(tips) == 1
    tip = tips[0]
    assert tip["worn"] and tip["weapon_set"] == 1 and tip["cls"] == "Staves"
    body = " ".join(l["text"] for l in tip["body"])
    assert "EQUIPPED" not in body and "Unequip" not in body and "Inspect" not in body, body


def test_weapon_set_numbers():
    assert livemode.weapon_set("EQUIPPED: WEAPON SET I") == 1
    assert livemode.weapon_set("EQUIPPED: WEAPON SET II") == 2
    assert livemode.weapon_set("EQUIPPED: WEAPON SET Il") == 2
    assert livemode.weapon_set("EQUIPPED") is None


def test_read_screen_hovering_a_worn_item():
    res = livemode.read_screen(_fixture("worn_tooltip_ocr.json"), _measured)
    hovered = core.parse_item(res["hovered"])
    assert (hovered["name"], hovered["base"], hovered["rarity"]) == ("Dragon Mast", "Gelid Staff", "Rare")
    assert hovered["stats"]["+# to maximum mana"] == 68
    [(worn_text, wset)] = res["worn"]
    assert core.parse_item(worn_text)["name"] == "Dragon Mast" and wset == 1


def test_read_screen_shift_compare_saves_the_worn_one():
    lines = _fixture("compare_tooltip_ocr.json")
    res = livemode.read_screen(lines, _measured, cursor=(1020, 520))
    hovered = core.parse_item(res["hovered"])
    assert (hovered["name"], hovered["rarity"]) == ("Silk Robe", "Magic")
    [(worn_text, wset)] = res["worn"]
    worn = core.parse_item(worn_text)
    assert (worn["name"], worn["class"], wset) == ("Glyph Hide", "Body Armours", None)
    assert worn["stats"]["+# to maximum life"] == 25
    no_mouse = livemode.read_screen(lines, _measured)            # falls back to the rightmost
    assert core.parse_item(no_mouse["hovered"])["name"] == "Silk Robe"


def test_property_without_value_is_dropped():
    lines = _fixture("compare_tooltip_ocr.json")
    tip = [t for t in livemode.find_tooltips(lines) if t["names"][0]["text"] == "SILK ROBE"][0]
    assert not any(l["text"].startswith("ENERGY SHIELD") for l in tip["body"]), "misread '64' is gone"


def test_no_tooltip_tells_you_so():
    q = queue.Queue()
    reader = livemode.ScreenReader(capture=lambda: (b"\0" * 16, 2, 2, 0, 0), ocr=lambda px, w, h: [],
                                   foreground=lambda: True, cursor=lambda: None,
                                   exclude=lambda: None, q=q)
    reader.read()
    kind, text = q.get_nowait()
    assert kind == "info" and "hover" in text.lower()


def test_screen_read_outside_the_game_does_nothing():
    q, calls = queue.Queue(), []
    reader = livemode.ScreenReader(capture=lambda: calls.append(1), ocr=None, foreground=lambda: False,
                                   cursor=lambda: None, exclude=lambda: None, q=q)
    reader.read()
    assert calls == [] and q.get_nowait()[0] == "info"


def test_screen_reader_survives_errors():
    q = queue.Queue()

    def boom():
        raise OSError("screen locked")
    reader = livemode.ScreenReader(capture=boom, ocr=None, foreground=lambda: True,
                                   cursor=lambda: None, exclude=lambda: None, q=q)
    reader.read()
    assert q.get_nowait()[0] == "error"


def _staff(set_line=""):
    return core.parse_item("Item Class: Staves\nRarity: Rare\n--------\nDragon Mast\nGelid Staff\n"
                           "--------\n+68 to maximum mana\n")


def test_worn_slot_choice():
    v = _gear_variant()
    staff = _staff()
    assert core.worn_slot(staff, v, {}, 1) == "Weapon1:0"
    assert core.worn_slot(staff, v, {}, 2) == "Weapon2:0"
    assert core.worn_slot(staff, v, {}, None) == "Weapon1:0"
    shield = core.parse_item("Item Class: Shields\nRarity: Normal\n--------\nPlank Kite\n")
    assert core.worn_slot(shield, v, {}, 2) == "Offhand2:0"
    robe = core.parse_item(read_fixture_text("Body Armours", "Glyph Hide", "Tattered Robe"))
    assert core.worn_slot(robe, v, {}, None) == "BodyArmour1:0"
    assert core.worn_slot(core.parse_item(FLASK_TEXT), v, {}, None) == "Flask1:1"
    life = core.parse_item(FLASK_TEXT.replace("Mana", "Life"))
    assert core.worn_slot(life, v, {}, None) == "Flask1:0"


def read_fixture_text(cls, name, base):
    return "Item Class: %s\nRarity: Rare\n--------\n%s\n%s\n--------\n+25 to maximum life\n" % (cls, name, base)


def test_worn_ring_goes_to_the_matching_or_free_ring_slot():
    v = _gear_variant()
    band = core.parse_item(read_fixture_text("Rings", "Armageddon Band", "Ruby Ring"))
    grip = read_fixture_text("Rings", "Miracle Grip", "Iron Ring")
    assert core.worn_slot(band, v, {}, None) == "Ring1:0", "first free ring slot"
    assert core.worn_slot(band, v, {"Ring1:0": grip}, None) == "Ring2:0"
    assert core.worn_slot(band, v, {"Ring1:0": grip, "Ring2:0": read_fixture_text(
        "Rings", "Armageddon Band", "Ruby Ring").replace("+25", "+20")}, None) == "Ring2:0", \
        "same name: the ring you already had there, updated"
    both = {"Ring1:0": grip, "Ring2:0": read_fixture_text("Rings", "Other Ring", "Gold Ring")}
    assert core.worn_slot(band, v, both, None) is None, "can't tell which hand: leave it to F7"


def test_read_hotkey_asks_for_one_read():
    import ui
    assert "live_mode" not in core.DEFAULT_SETTINGS and core.DEFAULT_SETTINGS["hotkey_read"]
    asked = []

    class FakeReader:
        def request(self):
            asked.append(1)
    ov = _bare_overlay(reader=None, q=queue.Queue(), screen_rect=lambda: None)
    with _patched(ui.livemode, "start_reader", lambda q, exclude: FakeReader()):
        ov.handle("hotkey", "read")
        ov.handle("hotkey", "read")
    assert asked == [1, 1]


def test_screen_result_shows_hovered_and_saves_worn():
    import ui
    shown, msgs = [], []
    ov = _bare_overlay(last_item=None, view="overview", equipped={}, variant=None,
                       refresh=lambda: shown.append("refresh"), on_new_item_shown=lambda: shown.append("new"),
                       message=lambda t, *a: msgs.append(t), visible=True)
    ov.variant = lambda: _gear_variant()
    worn = read_fixture_text("Body Armours", "Glyph Hide", "Tattered Robe")
    hovered = "Item Class: Body Armours\nRarity: Magic\n--------\nSilk Robe\n"
    ov.handle("screen", {"hovered": hovered, "worn": [(worn, None)]})
    assert ov.last_item["name"] == "Silk Robe" and ov.view == "item" and "new" in shown
    assert ov.equipped["BodyArmour1:0"] == worn
    assert core.load_json(core.EQUIPPED_PATH, {})["BodyArmour1:0"] == worn
    assert any("Glyph Hide" in m for m in msgs), msgs
    msgs.clear()
    ov.handle("screen", {"hovered": hovered, "worn": [(worn, None)]})     # same again: no re-save noise
    assert not any("Saved" in m for m in msgs), msgs


def test_personal_plugin_is_optional():
    import ui
    assert ui.load_plugin("no_such_personal_module") is None
    assert ui.load_plugin("json") is None, "only modules that offer start/stop/add_menu count"


def test_automatic_read_updates_without_popping_the_panel_open():
    shown = []
    ov = _bare_overlay(last_item=None, view="overview", equipped={}, visible=False,
                       refresh=lambda: shown.append("refresh"), on_new_item_shown=lambda: shown.append("new"),
                       toggle=lambda: shown.append("show"), message=lambda *a: None,
                       restart_collapse_timer=lambda: None)
    ov.variant = lambda: _gear_variant()
    ov.handle("screen_auto", {"hovered": read("sword.txt"), "worn": []})
    assert ov.last_item["name"] == "Storm Hunger" and shown == ["refresh"], shown


def test_log_start_survives_low_memory():
    path = os.path.join(tempfile.mkdtemp(), "Client.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("x\n")
    w = gamelog.LogWatcher(path)
    import builtins
    real_open = builtins.open

    def no_memory(*a, **k):
        raise MemoryError()
    builtins.open = no_memory
    try:
        assert w.initial() == [], "out of memory: start without the act, don't crash"
    finally:
        builtins.open = real_open


# ---- rings: the tooltip only says EQUIPPED; Shift shows both worn rings, top = left
_RESTORED = {   # what the inspect-mode OCR dropped, as normal mode (Shift only) reads it
    ("TO FIRE RESISTANCE", 256): "+29% TO FIRE RESISTANCE",
    ("INCREASED RARITY OF ITEMS FOUND", 309): "7% INCREASED RARITY OF ITEMS FOUND",
    ("TO FIRE RESISTANCE", 548): "+26% TO FIRE RESISTANCE",
    ("ADDS 4(3-4) TO 7(5-8) TO ATTACKS", 601): "ADDS 4 TO 7 COLD DAMAGE TO ATTACKS",
    ("TO LIGHTNING RESISTANCE", 470): "+10% TO LIGHTNING RESISTANCE",
    ("TO FIRE RESISTANCE", 492): "+6% TO FIRE RESISTANCE",
}


def _ring_compare(restored=False):
    lines = [dict(l) for l in _fixture("ring_compare_ocr.json")]
    if restored:
        for l in lines:
            l["text"] = _RESTORED.get((l["text"], l["y"]), l["text"])
    return lines


def test_inspect_mode_class_line_is_understood():
    tips = livemode.find_tooltips(_ring_compare())
    assert [t["names"][0]["text"] for t in tips] == ["RUNE TURN", "ARMAGEDDON BAND", "MIRACLE GRIP"], tips
    assert all(t["cls"] == "Rings" for t in tips)
    assert [t["ilvl"] for t in tips] == [23, None, 20], "'IO' isn't a number: no item level"
    assert [len(t["body"]) for t in tips] == [6, 7, 7], [[l["text"] for l in t["body"]] for t in tips]
    text = livemode.tooltip_text(tips[0], "Rare")
    assert "Item Level: 23" in text and core.parse_item(text)["ilvl"] == 23


def test_two_worn_rings_top_is_the_left_ring():
    res = livemode.read_screen(_ring_compare(restored=True), _measured)
    assert core.parse_item(res["hovered"])["name"] == "Armageddon Band"
    worn = [(core.parse_item(t)["name"], hint) for t, hint in res["worn"]]
    assert worn == [("Rune Turn", 1), ("Miracle Grip", 2)], worn
    v = _gear_variant()
    eq = {"Ring1:0": read_fixture_text("Rings", "Armageddon Band", "Iron Ring"),
          "Ring2:0": read_fixture_text("Rings", "Miracle Grip", "Ruby Ring")}
    rune = core.parse_item(res["worn"][0][0])
    assert core.worn_slot(rune, v, eq, 1) == "Ring1:0", "hint 1 = left ring, even though it's a new ring"
    assert core.worn_slot(core.parse_item(res["worn"][1][0]), v, eq, 2) == "Ring2:0"


def test_tooltips_that_lost_numbers_are_not_saved():
    res = livemode.read_screen(_ring_compare(), _measured)
    assert core.parse_item(res["hovered"])["name"] == "Armageddon Band"
    assert res["worn"] == [], "inspect mode dropped numbers: saving would store wrong stats"
    assert res["skipped"] == ["Rune Turn", "Miracle Grip"]


def test_single_worn_ring_needs_shift_when_both_slots_hold_other_rings():
    res = livemode.read_screen(_fixture("ring_worn_ocr.json"), _measured)
    [(text, hint)] = res["worn"]
    rune = core.parse_item(text)
    assert rune["name"] == "Rune Turn" and hint is None
    eq = {"Ring1:0": read_fixture_text("Rings", "Armageddon Band", "Iron Ring"),
          "Ring2:0": read_fixture_text("Rings", "Miracle Grip", "Ruby Ring")}
    assert core.worn_slot(rune, _gear_variant(), eq, None) is None
    msgs = []
    ov = _bare_overlay(last_item=None, view="item", equipped=dict(eq), visible=True,
                       refresh=lambda: None, on_new_item_shown=lambda *a: None,
                       message=lambda t, *a: msgs.append(t))
    ov.variant = lambda: _gear_variant()
    ov.handle("screen", res)
    assert any("Shift" in m for m in msgs), msgs
    msgs.clear()
    res = livemode.read_screen(_ring_compare(), _measured)
    assert res["hovered_damaged"]
    ov.handle("screen", res)
    assert any("Rune Turn" in m and "Didn't save" in m for m in msgs), "says why the worn rings weren't saved"
    assert any("Armageddon Band" in m and "numbers" in m for m in msgs), "warns the comparison is incomplete"
    assert not livemode.read_screen(_ring_compare(restored=True), _measured)["hovered_damaged"]


# ---- flasks: the class line just says FLASK; OCR mangles the underlined word
def _repaired(lines, fixes):
    """Stand-in for livemode.repair: what the 2x re-read gives for these lines."""
    return [dict(l, text=fixes.get(l["text"], l["text"])) for l in lines]


def test_worn_flask_is_found_and_saved():
    lines = _fixture("flask_worn_ocr.json")
    [tip] = livemode.find_tooltips(lines)
    assert tip["cls"] == "Mana Flasks", "'FLASK' (read as '?LASK') + MANA in the name"
    assert tip["worn"], "'QUIPPED' is EQUIPPED with the E cut off"
    body = [l["text"] for l in tip["body"]]
    assert not any("BIND FLASKS" in t or "MONSTERS" in t for t in body), "flavour text isn't a mod"
    assert tip["damaged"], "'INCREASED AMOUNT RECOVERED' lost its 44%"
    fixed = _repaired(lines, {"INCREASED AMOUNT RECOVERED": "44% INCREASED AMOUNT RECOVERED"})
    res = livemode.read_screen(fixed, _measured)
    [(text, hint)] = res["worn"]
    item = core.parse_item(text)
    assert item["name"] == "Opaque Grand Mana Flask of the Foliage" and item["class"] == "Mana Flasks"
    assert core.worn_slot(item, _gear_variant(), {}, hint) == "Flask1:1"
    assert "44% increased amount recovered" in text.lower()


def test_life_or_mana_from_what_it_recovers():
    lines = [dict(l) for l in _fixture("flask_worn_ocr.json")]
    for l in lines:
        l["text"] = l["text"].replace("OPAQUE GRAND MANA FLASK OF THE FOLIAGE", "SPLENDID FLASK") \
                             .replace("158 MANA", "300 LIFE")
    [tip] = livemode.find_tooltips(lines)
    assert tip["cls"] == "Life Flasks"


def test_flask_compare_hovered_and_worn():
    res = livemode.read_screen(_fixture("flask_compare_ocr.json"), _measured, cursor=(1080, 300))
    assert core.parse_item(res["hovered"])["name"] == "Full-bodied Greater Mana Flask of the Doctor"
    assert res["skipped"] == ["Opaque Grand Mana Flask of the Foliage"], "inspect mode lost the 44%"


def test_repair_rereads_only_lines_that_lost_numbers():
    lines = _fixture("flask_worn_ocr.json")
    calls = []

    def ocr(px, w, h):
        calls.append((w, h))
        return [{"text": "44% INCREASED AMOUNT RECOVERED", "x": 0, "y": 0, "w": 9, "h": 9}]
    w, h = 1131, 576
    out = livemode.repair(lines, bytes(4 * w * h), w, h, ocr)
    assert len(calls) == 1, "one re-read, for the one damaged line"
    assert calls[0][0] % 3 == 0 and calls[0][1] % 3 == 0, "the crop is enlarged 3x first"
    texts = [l["text"] for l in out]
    assert "44% INCREASED AMOUNT RECOVERED" in texts and "INCREASED AMOUNT RECOVERED" not in texts
    assert not livemode.find_tooltips(out)[0]["damaged"]
    junk = livemode.repair(lines, bytes(4 * w * h), w, h, lambda *a: _fixture("helm_tooltip_ocr.json"))
    assert [l["text"] for l in junk] == [l["text"] for l in lines], "a re-read that doesn't fit is ignored"


def test_installer_build_includes_auto_read():
    wf = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "release.yml"),
              encoding="utf-8").read()
    assert "--hidden-import personal_autoread" in wf, "it's loaded by name, so PyInstaller must be told"


# ---- the compare view always shows ranges: "+29(20-30)% TO FIRE RESISTANCE"
_RING2_FIXES = {
    "TO FIRE RESISTANCE": None,   # three of them: fixed by position below
    "INCREASED RARITY OF ITEMS FOUND": "7(6-10)% INCREASED RARITY OF ITEMS FOUND",
    "TO EVASION RATING": "+46(39-51) TO EVASION RATING",
    "TO MAXIMUM LIFE": "+47(40-59) TO MAXIMUM LIFE",
    "TO LIGHTNING RESISTANCE": "+18(16-20)% TO LIGHTNING RESISTANCE",
}


def _ring_compare2_repaired():
    """What livemode.repair read back from the real screenshot (checked with real OCR)."""
    fire = iter(["+29(20-30)% TO FIRE RESISTANCE", "+26(20-30)% TO FIRE RESISTANCE",
                 "+23(20-30)% TO FIRE RESISTANCE"])
    out = []
    for l in sorted(_fixture("ring_compare2_ocr.json"), key=lambda l: (l["y"], l["x"])):
        t = l["text"]
        if t == "TO FIRE RESISTANCE":
            t = next(fire)
        elif _RING2_FIXES.get(t):
            t = _RING2_FIXES[t]
        out.append(dict(l, text=t))
    return out


def test_ranges_are_left_out_of_the_saved_item():
    res = livemode.read_screen(_ring_compare2_repaired(), _measured, cursor=(1180, 500))
    assert core.parse_item(res["hovered"])["name"] == "Torment Spiral"
    assert [(core.parse_item(t)["name"], hint) for t, hint in res["worn"]] == \
        [("Rune Turn", 1), ("Miracle Grip", 2)], res
    rune = res["worn"][0][0]
    assert "+29% to fire resistance" in rune.lower() and "(20-30)" not in rune, rune
    assert "7% increased rarity of items found" in rune.lower()
    assert "(" not in res["hovered"], "the hovered item too"
    assert res["skipped"] == []


def test_repair_tries_other_cleanups_until_one_reads():
    lines = _fixture("flask_worn_ocr.json")
    answers = [[], [{"text": "INCREASED AMOUNT RECOVERED"}],
               [{"text": "44(41-45)% INCREASED AMOUNT RECOVERED"}]]
    calls = []

    def ocr(px, w, h):
        calls.append((w, h))
        got = answers[len(calls) - 1] if len(calls) <= len(answers) else []
        return [dict(x=0, y=0, w=9, h=9, **g) for g in got]
    w, h = 1131, 576
    out = livemode.repair(lines, bytes(4 * w * h), w, h, ocr)
    assert len(calls) == 3, "stops at the first read that has the number"
    assert "44(41-45)% INCREASED AMOUNT RECOVERED" in [l["text"] for l in out]


def test_repair_joins_a_line_the_keyword_frame_split_in_two():
    """Live read of Rune Turn: 'INCREASED FOUND'; the re-read comes back as two pieces."""
    line = {"text": "INCREASED FOUND", "x": 770, "y": 505, "w": 284, "h": 16}

    def ocr(px, w, h):
        return [{"text": "RITY OF ITEM FOUND", "x": 330, "y": 2, "w": 300, "h": 40},
                {"text": "7(6-10)% INCREASED", "x": 0, "y": 0, "w": 320, "h": 40}]
    w, h = 1300, 700
    out = livemode.repair([line], bytes(4 * w * h), w, h, ocr)
    assert livemode.fix_framed(out[0]["text"]) == "7(6-10)% INCREASED RARITY OF ITEMS FOUND", out


# ---- the keyword frame garbles one word; buttons and flavour aren't stats
def _repaired_fixture(name):
    d = json.load(open(os.path.join(os.path.dirname(__file__), "data", name), encoding="utf-8"))
    return [dict(l, text=t) for l, t in zip(d["lines"], d["repaired"])]


def test_framed_damage_word_is_read_from_its_first_letter():
    fix = livemode.fix_damage_word
    assert fix("ADDS 4(3-4) TO 7(5-8) C@G\ufffdGAGE TO ATTACKS") == "ADDS 4(3-4) TO 7(5-8) COLD DAMAGE TO ATTACKS"
    assert fix("ADDS 2 TO 5 F#\ufffdE DAMAGE TO ATTACKS") == "ADDS 2 TO 5 FIRE DAMAGE TO ATTACKS"
    assert fix("ADDS 1 TO 9 L@?NG DAMAGE TO ATTACKS") == "ADDS 1 TO 9 LIGHTNING DAMAGE TO ATTACKS"
    assert fix("ADDS 3(2-3) TO 6(4-6) PHYSICAL DAMAGE TO ATTACKS").endswith("PHYSICAL DAMAGE TO ATTACKS")
    assert fix("ADDS 4(3-4) TO 7(5-8) TO ATTACKS") == "ADDS 4(3-4) TO 7(5-8) TO ATTACKS", "no letter: no guess"
    assert fix("ADDS 4 TO 7 X@@GE TO ATTACKS") == "ADDS 4 TO 7 X@@GE TO ATTACKS", "unknown letter: no guess"


def test_miracle_grip_is_saved_from_the_real_compare_view():
    res = livemode.read_screen(_repaired_fixture("ring_compare3_ocr.json"), _measured, cursor=(1180, 500))
    assert core.parse_item(res["hovered"])["name"] == "Torment Spiral"
    assert "equip" not in res["hovered"].lower(), "the Equip / Stash buttons aren't a stat"
    names = [(core.parse_item(t)["name"], hint) for t, hint in res["worn"]]
    assert names == [("Rune Turn", 1), ("Miracle Grip", 2)], (names, res["skipped"])
    grip = res["worn"][1][0].lower()
    assert "adds 4 to 7 cold damage to attacks" in grip and "+47" not in grip, grip
    assert "+47 to maximum life" in res["hovered"].lower(), "Torment Spiral keeps its life roll"


def test_garbled_flavour_text_is_not_a_stat():
    lines = _repaired_fixture("flask_compare2_ocr.json")
    tips = livemode.find_tooltips(lines)
    for t in tips:
        assert not any("BUTTONS" in l["text"] or "LASK TO" in l["text"] for l in t["body"]), t["body"]
    hovered = next(t for t in tips if not t["worn"])
    assert hovered["cls"] == "Mana Flasks" and not hovered["damaged"]


def test_repair_needs_a_whole_number_and_picks_the_matching_line():
    lines = [{"text": "INCREASED AMOUNT RECOVERED", "x": 281, "y": 330, "w": 261, "h": 14}]
    w, h = 800, 400
    partial = lambda *a: [{"text": "41-45)% INCREASED AMOUNT RECOVERED", "x": 0, "y": 0, "w": 9, "h": 9}]
    assert livemode.repair(lines, bytes(4 * w * h), w, h, partial)[0]["text"] == "INCREASED AMOUNT RECOVERED", \
        "'41-45)%' is part of the range: saving 41 would be wrong"
    two = lambda *a: [{"text": "REFIX", "x": 0, "y": 0, "w": 9, "h": 9},
                      {"text": "44(41-45)% INCREASED AMOUNT RECOVERED", "x": 0, "y": 0, "w": 9, "h": 9}]
    assert livemode.repair(lines, bytes(4 * w * h), w, h, two)[0]["text"] == "44(41-45)% INCREASED AMOUNT RECOVERED"


def test_auto_read_keeps_the_last_good_check_when_numbers_are_lost():
    msgs, refreshed = [], []
    ov = _bare_overlay(last_item=None, view="overview", equipped={}, visible=True,
                       refresh=lambda: refreshed.append(1), message=lambda t, *a: msgs.append(t),
                       on_new_item_shown=lambda *a: None, restart_collapse_timer=lambda: None)
    ov.variant = lambda: _gear_variant()
    ring = read_fixture_text("Rings", "Torment Spiral", "Ruby Ring")
    ov.on_screen_read({"hovered": ring, "hovered_damaged": True, "worn": []}, auto=True)
    assert ov.last_item is None and not refreshed, "a check with missing stats isn't shown"
    assert any("Torment Spiral" in m for m in msgs), msgs
    ov.on_screen_read({"hovered": ring, "hovered_damaged": True, "worn": []})
    assert ov.last_item["name"] == "Torment Spiral", "Ctrl+Alt+V still shows it, with the warning"


def test_framed_rarity_words_are_put_back():
    fix = livemode.fix_framed
    assert fix("7(6-10)% INCREASED FOUND") == "7(6-10)% INCREASED RARITY OF ITEMS FOUND"
    assert fix("7% INCREASED R@\ufffdTY OF ITEMS FOUND") == "7% INCREASED RARITY OF ITEMS FOUND"
    assert fix("12% INCREASED RARITY OF ITEMS FOUND") == "12% INCREASED RARITY OF ITEMS FOUND"
    assert fix("ADDS 4 TO 7 C@G?GAGE TO ATTACKS") == "ADDS 4 TO 7 COLD DAMAGE TO ATTACKS"


def test_rune_turn_is_saved_with_its_rarity_roll():
    res = livemode.read_screen(_repaired_fixture("ring_compare4_ocr.json"), _measured, cursor=(1180, 700))
    assert core.parse_item(res["hovered"])["name"] == "Dusk Nail"
    names = [(core.parse_item(t)["name"], hint) for t, hint in res["worn"]]
    assert names == [("Rune Turn", 1), ("Miracle Grip", 2)], (names, res["skipped"])
    assert "7% increased rarity of items found" in res["worn"][0][0].lower(), res["worn"][0][0]


def test_repair_reaches_every_lost_line_of_three_rings():
    """Three ring tooltips in inspect mode can lose more than 12 numbers in one read."""
    lines = [{"text": "TO FIRE RESISTANCE", "x": 600, "y": 20 * i, "w": 157, "h": 16} for i in range(18)]

    def ocr(px, w, h):
        return [{"text": "+24(20-30)% TO FIRE RESISTANCE", "x": 0, "y": 0, "w": 300, "h": 40}]
    w, h = 1000, 400
    out = livemode.repair(lines, bytes(4 * w * h), w, h, ocr)
    assert all(l["text"].startswith("+24") for l in out), [l["text"] for l in out]


def test_repair_reads_small_ranged_numbers_from_a_real_game_capture():
    """Glyph Hide, captured in game: blocky enlargement never reads '+10(6-10)%'; smooth does."""
    try:
        ocr = livemode._Ocr()
    except Exception:
        print("   (skipped: Windows OCR not available)")
        return
    f = open(os.path.join(DATA, "live_res_lines.bgra"), "rb").read()
    nl = f.index(b"\n")
    w, h = map(int, f[:nl].split())
    px = f[nl + 1:]
    lines = [{"text": "TO FIRE RESISTANCE", "x": 181, "y": 17, "w": 157, "h": 14},
             {"text": "TO LIGHTNING RESISTANCE", "x": 153, "y": 39, "w": 214, "h": 14}]
    out = [l["text"] for l in livemode.repair(lines, px, w, h, ocr)]
    assert out[0].startswith("+10(6-10)% TO FIRE RESISTANCE"), out
    assert out[1].startswith("+10(6-10)% TO LIGHTNING RESISTANCE"), out


def test_hovered_item_names_the_line_that_could_not_be_read():
    import ui
    lines = _repaired_fixture("ring_compare4_ocr.json")
    lines = [dict(l, text="TO LIGHTNING RESISTANCE") if l["text"].startswith("+15(") else l for l in lines]
    res = livemode.read_screen(lines, _measured, cursor=(1180, 700))
    assert res["hovered_damaged"] and res["hovered_lost"] == ["TO LIGHTNING RESISTANCE"], res
    logged = []
    ov = _bare_overlay(last_item=None, view="overview", equipped={}, visible=True, refresh=lambda: None,
                       message=lambda *a: None, on_new_item_shown=lambda *a: None,
                       restart_collapse_timer=lambda: None)
    ov.variant = lambda: _gear_variant()
    orig = ui.log_error
    ui.log_error = lambda where, err: logged.append(str(err))
    try:
        ov.on_screen_read(res, auto=True)
    finally:
        ui.log_error = orig
    assert any("Dusk Nail" in m and "TO LIGHTNING RESISTANCE" in m for m in logged), logged


def test_a_failed_read_keeps_its_capture_for_fixing():
    path = os.path.join(core.DATA_DIR, "failed_read.bgra")
    if os.path.exists(path):
        os.remove(path)
    livemode._last_saved[0] = 0
    good = {"hovered_damaged": False, "skipped": []}
    livemode.save_failed_frame(b"\x01" * 16, 2, 2, good)
    assert not os.path.exists(path), "good reads aren't kept"
    livemode.save_failed_frame(b"\x02" * 16, 2, 2, {"hovered_damaged": True, "skipped": []})
    assert open(path, "rb").read() == b"2 2\n" + b"\x02" * 16
    livemode.save_failed_frame(b"\x03" * 16, 2, 2, {"hovered_damaged": False, "skipped": ["Rune Turn"]})
    assert open(path, "rb").read().endswith(b"\x02" * 16), "at most one every few seconds"


def test_inventory_header_tells_bags_from_ground():
    lines = _fixture("ring_worn_ocr.json")
    calls = []

    def ocr(px, w, h):
        calls.append((w, h))
        return []
    assert livemode.inventory_open(lines, b"", 1920, 1080, ocr) and not calls
    no_header = [l for l in lines if "NVENT" not in l["text"].upper()]
    w, h = 200, 100
    assert not livemode.inventory_open(no_header, bytes(4 * w * h), w, h, ocr)
    assert len(calls) == 1, "one closer look at the header spot"
    assert livemode.inventory_open(no_header, bytes(4 * w * h), w, h,
                                   lambda *a: [{"text": "INVENTORY", "x": 0, "y": 0, "w": 9, "h": 9}])


def test_vendor_and_stash_count_as_your_panels():
    def line(t, x=385, y=199):
        return {"text": t, "x": x, "y": y, "w": 120, "h": 16}
    no = lambda *a: []
    for t in ("BUY OR SELL", "Buyback ) @", "3 Results Found", "STASH"):
        assert livemode.inventory_open([line(t, y=876)], b"", 1517, 1060, no), t
    overlay = (0, 0, 1100, 50)
    assert not livemode.inventory_open([line("Equip Y Stash", 400, 20)], b"", 1517, 1060, no, overlay), \
        "the overlay's own text doesn't count"


def test_controller_equip_button_means_your_item():
    """Inspect mode hides the panel headings; only your own items get Equip / Sell Item."""
    def line(t):
        return {"text": t, "x": 1190, "y": 840, "w": 80, "h": 22}
    no = lambda *a: []
    for t in ("Equip", "X Equip", "Equip Y Sell Item", "Y Sell Item"):
        assert livemode.inventory_open([line(t)], b"", 1727, 1078, no), t
    for t in ("EQUIPPED", "Pick Up", "Equip as", "vs equipped: Rage Spiral"):
        assert not livemode.inventory_open([line(t)], bytes(1727 * 1078 * 4), 1727, 1078, no), t


def test_skipped_items_name_the_line_that_could_not_be_read():
    import ui
    lines = _repaired_fixture("ring_compare4_ocr.json")
    lines = [dict(l, text="TO FIRE RESISTANCE") if l["text"].startswith("+29(") else l for l in lines]
    res = livemode.read_screen(lines, _measured, cursor=(1180, 700))
    assert res["skipped"] == ["Rune Turn"]
    assert res["lost"] == ["Rune Turn: TO FIRE RESISTANCE"], res["lost"]
    logged = []
    ov = _bare_overlay(last_item=None, view="overview", equipped={}, visible=True, refresh=lambda: None,
                       message=lambda *a: None, on_new_item_shown=lambda *a: None,
                       restart_collapse_timer=lambda: None)
    ov.variant = lambda: _gear_variant()
    orig = ui.log_error
    ui.log_error = lambda where, err: logged.append(str(err))
    try:
        ov.on_screen_read(res, auto=True)
    finally:
        ui.log_error = orig
    assert any("TO FIRE RESISTANCE" in m for m in logged), logged


def _three_rings(rescued=True):
    """Soul Loop hovered with a controller, Rage Spiral and Rune Turn shown as worn (game capture).
    Rune Turn's fire resistance sits in a keyword frame, which OCR does not see at all."""
    lines = _fixture("three_rings_ocr.json")
    if rescued:
        lines = lines + [{"text": "+29(20-30)% TO FIRE RESISTANCE", "x": 844, "y": 665, "w": 352, "h": 14}]
    return lines


def test_equipped_tooltip_is_never_the_new_item():
    # the mouse rests on Rune Turn (EQUIPPED), the controller is on Soul Loop
    res = livemode.read_screen(_three_rings(), _measured, cursor=(1020, 700))
    assert "Soul Loop" in res["hovered"], res["hovered"]
    worn = {t.splitlines()[3]: slot for t, slot in res["worn"]}
    assert worn == {"Rage Spiral": 1, "Rune Turn": 2}, worn
    assert "+29% to fire resistance" in [t for t, _ in res["worn"] if "Rune Turn" in t][0]


def test_hidden_framed_line_marks_the_item_unreadable():
    # without the rescue the labels still keep Rune Turn whole (EQUIPPED is reached) ...
    res = livemode.read_screen(_three_rings(rescued=False), _measured, cursor=(1020, 700))
    assert "Soul Loop" in res["hovered"], res["hovered"]
    # ... but it is not saved with a stat missing
    assert res["skipped"] == ["Rune Turn"], res["skipped"]
    assert res["lost"] == ["Rune Turn: (IMPLICIT line)"], res["lost"]


def test_rescue_reads_a_line_hidden_by_the_keyword_frame():
    """Rune Turn, captured in game: '+29(20-30)% to [Fire Resistance]' inside the highlight frame."""
    try:
        ocr = livemode._Ocr()
    except Exception:
        print("   (skipped: Windows OCR not available)")
        return
    f = open(os.path.join(DATA, "framed_line.bgra"), "rb").read()
    nl = f.index(b"\n")
    w, h = map(int, f[:nl].split())
    px = f[nl + 1:]
    lines = [{"text": "REQUIRES: LEVEL 8", "x": 107, "y": 9, "w": 146, "h": 16},
             {"text": "+17(10-19) TO MAXIMUM LIFE", "x": 81, "y": 71, "w": 232, "h": 18}]
    got = [l["text"] for l in livemode.rescue_framed(lines, px, w, h, ocr)]
    assert got == ["+29(20-30)% TO FIRE RESISTANCE"], got
    # a plain gap, with no frame, finds nothing
    assert livemode.rescue_framed(lines, bytes(len(px)), w, h, ocr) == []


def test_cut_off_last_word_is_completed():
    assert livemode._complete_last("+29% TO FIRE RESISTANC") == "+29% TO FIRE RESISTANCE"
    assert livemode._complete_last("+29% TO FIRE RESISTANCE") == "+29% TO FIRE RESISTANCE"
    assert livemode._complete_last("+5 TO LEVEL OF ALL") == "+5 TO LEVEL OF ALL"


def test_second_look_finds_a_tooltip_whose_class_line_was_missed():
    """Ornate Belt over the equipment panel: the full read misses BELT and REQUIRES."""
    def L(text, x, y, w, h=16):
        return {"text": text, "x": x, "y": y, "w": w, "h": h}
    first = [L("ORNATE BELT OF FRUGALITY", 841, 446, 261, 17),
             L("15% REDUCED CHARM CHARGES USED", 820, 560, 300, 15),
             L("13% REDUCED CHARM CHARGES USED", 820, 591, 300, 15),
             L("Equip", 968, 629, 46, 19)]
    assert not livemode.find_tooltips(first)
    seen = []

    def ocr(px, w, h):                      # the 2x crop: report every line, in crop pixels
        seen.append((w, h))
        x0, y0 = 970 - (300 / 2.0 + 100), 446 - 40
        full = first[:1] + [L("BELT", 951, 484, 38), L("REQUIRES: LEVEL 31", 893, 506, 155),
                            L("HAS 2 CHARM SLOTS", 889, 537, 163)] + first[1:]
        return [dict(l, x=(l["x"] - int(x0)) * 2, y=(l["y"] - y0) * 2, w=l["w"] * 2, h=l["h"] * 2) for l in full]

    w, h = 1561, 1000
    lines = livemode.second_look(first, bytes(w * h * 4), w, h, ocr)
    tips = livemode.find_tooltips(lines)
    assert len(seen) == 1 and len(tips) == 1, (seen, lines)
    assert tips[0]["cls"] == "Belts" and tips[0]["requires"]["text"] == "REQUIRES: LEVEL 31"
    assert abs(tips[0]["requires"]["x"] - 893) <= 1                 # mapped back to screen pixels
    # a tooltip that was read fine is left alone (no extra OCR)
    assert livemode.second_look(lines, b"", w, h, ocr) is lines and len(seen) == 1


def test_repair_remembers_lines_whose_pixels_did_not_change():
    calls = []

    def ocr(px, w, h):
        calls.append(1)
        return [{"text": "+10(6-10)% TO FIRE RESISTANCE", "x": 5, "y": 5, "w": 200, "h": 20}]
    w, h = 400, 100
    px = bytearray(w * h * 4)
    line = {"text": "TO FIRE RESISTANCE", "x": 180, "y": 40, "w": 150, "h": 14}
    cache = {}
    first = livemode.repair([line], bytes(px), w, h, ocr, cache=cache)
    n = len(calls)
    assert n >= 1 and first[0]["text"].startswith("+10(6-10)%"), first
    again = livemode.repair([line], bytes(px), w, h, ocr, cache=cache)
    assert len(calls) == n and again[0]["text"] == first[0]["text"]     # the same tooltip: no OCR
    px[(45 * w + 200) * 4] = 255                                          # a different item there
    livemode.repair([line], bytes(px), w, h, ocr, cache=cache)
    assert len(calls) > n


def test_compact_report_keeps_verdicts_and_build_stats_only():
    v = _ring_variant()
    new = core.parse_item(_ring("Soul Loop", 30))
    eq = {"Ring1:0": _ring("Rune Turn", 17), "Ring2:0": _ring("Miracle Grip", 40)}
    lines, _ = core.build_report(new, v, eq)
    short = core.compact_lines(lines)
    texts = [t for t, _ in short]
    assert len(short) < len(lines) / 2, (len(short), len(lines))
    assert texts[0].startswith("Soul Loop")
    assert any(t.startswith("▲ Better than") for t in texts), texts
    # a hand's verdict keeps its word, the numbers are the ▲ / ▼ lines under it
    hand = next(t for t in texts if t.startswith("▲ Left ring ("))
    assert hand == "▲ Left ring (Rune Turn): UPGRADE", hand
    assert any(t.lstrip()[:1] in ("▲", "▼") for t in texts[2:]), texts
    assert not any("Guide fit" in t or "Other slots" in t or "Build fit" in t for t in texts), texts
    # the full report still has everything, and the bar line keeps its numbers
    full = [t for t, _ in lines]
    assert any("Guide fit" in t for t in full) and any(" · " in t for t in full if "Left ring (" in t)


def test_gold_header_misreads_are_put_right():
    assert livemode._class_of("POOTS") == ("Boots", None)        # Storm Goad's class line at 3x
    assert livemode._class_of("RING") == ("Rings", None)
    assert livemode._class_of("KING") == (None, None)            # short words need an exact read
    assert livemode.fix_framed("+i8% TO COLD RESISTANCE") == "+18% TO COLD RESISTANCE"
    assert livemode.fix_framed("+h8% TO COLD RESISTANCE") == "+18% TO COLD RESISTANCE"
    assert livemode.fix_framed("+18% TO FIRE RESISTANCE") == "+18% TO FIRE RESISTANCE"


def test_second_look_tries_a_bigger_enlargement():
    """Storm Goad: at 2x the gold header's BOOTS line is still missed, at 3x it reads."""
    def L(text, x, y, w, h=15):
        return {"text": text, "x": x, "y": y, "w": w, "h": h}
    first = [L("ENERGY SHIELD: 58", 1398, 558, 150), L("REQUIRES: LEVEL 27, 38 INT", 1365, 589, 215),
             L("+18 TO MAXIMUM ENERGY SHIELD", 1338, 620, 269), L("Equip", 1471, 792, 45, 19)]
    scales = []

    def ocr(px, w, h):
        k = 2 if w % 2 == 0 and w // 2 == x1 - x0 else 3
        scales.append(k)
        names = [L("STORM GOAD", 1408, 476, 128), L("SILK SLIPPERS", 1408, 499, 128)]
        full = names + ([L("POOTS", 1447, 535, 50)] if k == 3 else []) + first
        return [dict(l, x=(l["x"] - x0) * k, y=(l["y"] - y0) * k, w=l["w"] * k, h=l["h"] * k) for l in full]

    half = 269 / 2.0 + 100
    x0, x1 = int(1473 - half), int(1473 + half)
    y0 = 558 - 100
    w, h = 1746, 1078
    lines = livemode.second_look(first, bytes(w * h * 4), w, h, ocr)
    tips = livemode.find_tooltips(lines)
    assert scales == [2, 3], scales
    assert len(tips) == 1 and tips[0]["cls"] == "Boots", tips
    assert [n["text"] for n in tips[0]["names"]] == ["STORM GOAD", "SILK SLIPPERS"]


def test_guide_stats_match_run_together_words_and_more_damage():
    staff = core.parse_item("Item Class: Staves\nRarity: Rare\n--------\nPlague Call\nDruidic Staff\n--------\n"
                            "Requires: Level 18\n--------\n19% more spell damage\n10% increased spell damage\n"
                            "+2 tolevelof all physical spell skills\n")
    assert core.item_value(staff, "#% increased spell damage") == 29      # more counts as increased
    assert core.item_value(staff, "+# to level of all physical spell skills") == 2
    assert core.item_value(staff, "+# to maximum life") == 0


def test_misread_letters_still_match_the_guide_stat():
    staff = core.parse_item("Item Class: Staves\nRarity: Rare\n--------\nPlague Call\nDruidic Staff\n--------\n"
                            "Requires: Level 18\n--------\n19% more spell damagé\n"
                            "+2 tolevevof all physical spell skills\n+30% to cold resistance\n")
    assert core.item_value(staff, "+# to level of all physical spell skills") == 2
    assert core.item_value(staff, "#% increased spell damage") == 19
    # different stats never match each other
    assert core.item_value(staff, "+#% to fire resistance") == 0
    assert core.item_value(staff, "+# to level of all cold spell skills") == 0
    assert core.item_value(staff, "+# to level of all chaos spell skills") == 0


def _staff_variant():
    return {"label": "Act 3", "slots": [{"id": "Weapon1:0", "inv": "Weapon1", "label": "Set 1 · Main hand",
             "base": "Ashen Staff", "level": 1, "reqs": [{"key": "#% increased spell damage", "min": 50},
                                                       {"key": "+# to level of all physical spell skills", "min": 2}]}]}


_PLAGUE = ("Item Class: Staves\nRarity: Rare\n--------\nPlague Call\nDruidic Staff\n--------\n"
           "Requires: Level 18\nGrants Skill: Level 8 Crushing Earth\n--------\n19% more spell damage\n"
           "46% increased critical hit chance for spells\n+2 to level of all physical spell skills\n")
_SPIRE = ("Item Class: Staves\nRarity: Rare\n--------\nChimeric Spire\nDruidic Staff\n--------\n"
          "Requires: Level 23\nGrants Skill: Level 11 Crushing Earth\n--------\n"
          "Gain 28% of damage as extra lightning damage\n39% more spell damage\n"
          "65% increased critical hit chance for spells\n+1 to level of all physical spell skills\n")


def test_trade_off_on_the_build_stats_is_mixed_not_a_downgrade():
    import ui
    v = _staff_variant()
    head, tag = core.compare_headline(core.parse_item(_SPIRE), v, {"Weapon1:0": _PLAGUE})
    assert head.startswith("● MIXED") and tag == "warn", head
    lines, _ = core.build_report(core.parse_item(_SPIRE), v, {"Weapon1:0": _PLAGUE})
    texts = [t.strip() for t, _ in lines]
    i = texts.index("Not in the guide:")
    extra = texts[i + 1:i + 5]
    assert "▲ Crushing Earth level 8 → 11" in extra, extra
    assert "▲ Gain +28% of damage as extra lightning damage" in extra, extra
    assert "▲ +19% increased critical hit chance for spells" in extra, extra
    assert ui.verdict_state(lines) == "warn"
    # better on every build stat is still an upgrade
    better = _SPIRE.replace("+1 to level", "+2 to level")
    assert core.compare_headline(core.parse_item(better), v, {"Weapon1:0": _PLAGUE})[1] == "good"


def test_unique_class_line_with_a_word_in_front():
    """The Knight-errant: 'EZOMYTE BOOTS' is its class line; a ring's 'RUBY RING' is a base name."""
    def L(text, y, w, x=None):
        return {"text": text, "x": (1165 - w / 2.0) if x is None else x, "y": y, "w": w, "h": 15,
                "rgb": [175, 96, 37], "red": 0}
    boots = [L("THE KNIGHT-ERRANT", 243, 198), L("MAIL SABATONS", 266, 149), L("EZOMYTE BOOTS", 304, 130),
             L("ARMOUR: 42", 326, 99), L("REQUIRES: LEVEL 6", 379, 146),
             L("10% INCREASED MOVEMENT SPEED", 410, 277), L("SOME SEARCH FOREVER FOR THEIR PATH.", 574, 320)]
    tips = livemode.find_tooltips(boots)
    assert len(tips) == 1 and tips[0]["cls"] == "Boots", tips
    assert [n["text"] for n in tips[0]["names"]] == ["THE KNIGHT-ERRANT", "MAIL SABATONS"]
    assert all("SEARCH" not in l["text"] for l in tips[0]["body"]), "flavour text isn't a mod"
    ring = [L("SOUL LOOP", 243, 100), L("RUBY RING", 266, 100), L("RING", 304, 40), L("+10 TO MAXIMUM LIFE", 330, 200)]
    tips = livemode.find_tooltips(ring)
    assert len(tips) == 1 and [n["text"] for n in tips[0]["names"]] == ["SOUL LOOP", "RUBY RING"], tips


def test_hovering_the_item_you_wear_lists_its_stats():
    sorrow = ("Item Class: Staves\nRarity: Rare\n--------\nSorrow Spell\nGelid Staff\n--------\n"
              "Requires: Level 6\nGrants Skill: Level 3 Freezing Shards\n--------\n44% more spell damage\n"
              "+1 to level of all cold spell skills\n21% increased critical spell damage bonus\n"
              "Gain 6 life per enemy killed\n")
    worn = sorrow.replace("Gain 6", "Gaim 6")              # a re-read differs by a letter
    lines, _ = core.build_report(core.parse_item(sorrow), _staff_variant(), {"Weapon1:0": worn})
    texts = [t.strip() for t, _ in lines]
    assert "● This is the one you wear" in texts, texts
    assert "• 44% more spell damage" in texts and "• +1 to level of all cold spell skills" in texts, texts
    assert "• grants Freezing Shards level 3" in texts
    assert not any("SIDEGRADE" in t for t in texts[:4]), texts
    # a different staff is still compared
    lines, _ = core.build_report(core.parse_item(_SPIRE), _staff_variant(), {"Weapon1:0": sorrow})
    assert not any("one you wear" in t for t, _ in lines)


if __name__ == "__main__":
    import traceback
    n, failed = 0, []
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception:
                failed.append(name)
                print("FAIL", name)
                traceback.print_exc(limit=3)
                continue
            n += 1
            print("ok", name)
    print("%d tests passed" % n)
    if failed:
        print("%d FAILED: %s" % (len(failed), ", ".join(failed)))
        sys.exit(1)
