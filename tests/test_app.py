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


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
            print("ok", name)
    print("%d tests passed" % n)
