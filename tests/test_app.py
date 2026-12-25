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


def test_report_starts_with_the_headline():
    sword = core.parse_item(read("sword.txt"))
    lines, _ = core.build_report(sword, _act1(), {"Weapon1:0": read("old.txt")})
    head_text, head_tag = lines[1]
    assert isinstance(head_tag, tuple) and "headline" in head_tag, lines[:3]
    assert head_text == core.compare_headline(sword, _act1(), {"Weapon1:0": read("old.txt")})[0]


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
