"""Tests for the PERSONAL automatic-read add-on (src/personal_autoread.py).

Not part of the app: both files are excluded from git on this machine. Run with:
    python tests/test_personal.py
"""
import json
import os
import queue
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
os.environ["POE2_OVERLAY_DATA"] = tempfile.mkdtemp(prefix="poe2ov_personal_")

import core                 # noqa: E402
import personal_autoread    # noqa: E402

DATA = os.path.join(HERE, "data")


_HEADER = {"text": "INVENTORY", "x": 909, "y": 1, "w": 100, "h": 12}


def _lines(name, inventory=True):
    """A fixture's OCR lines; with the inventory open its header is on screen too."""
    with open(os.path.join(DATA, name), encoding="utf-8") as fh:
        lines = json.load(fh)["lines"]
    return lines + [_HEADER] if inventory else lines


def _measured(*_):
    return lambda line: (tuple(line.get("rgb", (215, 195, 105))), line.get("red", 0))


def _reader(state, q):
    def capture():
        state["captures"] += 1
        return state["frame"], 32, 32, 0, 0

    def ocr(px, w, h):
        state["ocr"] += 1
        return state["lines"]
    return personal_autoread.AutoReader(capture, ocr, lambda: state["fg"], lambda: state["cursor"],
                                        lambda: None, q, sampler=_measured)


def test_reports_each_new_item_once():
    q = queue.Queue()
    st = {"fg": True, "frame": b"A" * 4096, "captures": 0, "ocr": 0, "cursor": (1020, 520),
          "lines": _lines("compare_tooltip_ocr.json")}
    r = _reader(st, q)
    r.tick()
    kind, res = q.get_nowait()
    assert kind == "screen_auto"
    assert core.parse_item(res["hovered"])["name"] == "Silk Robe"
    assert core.parse_item(res["worn"][0][0])["name"] == "Glyph Hide"
    r.tick()
    assert st["ocr"] == 1 and q.empty(), "same picture: no OCR"
    st["frame"] = b"B" * 4096
    r.tick()
    assert st["ocr"] == 2 and q.empty(), "picture moved, same items: nothing new"
    st["lines"] = _lines("worn_tooltip_ocr.json")
    st["frame"] = b"C" * 4096
    r.tick()
    assert core.parse_item(q.get_nowait()[1]["hovered"])["name"] == "Dragon Mast"


def test_items_on_the_ground_are_ignored():
    q = queue.Queue()
    st = {"fg": True, "frame": b"A" * 4096, "captures": 0, "ocr": 0, "cursor": (1020, 520),
          "lines": _lines("compare_tooltip_ocr.json", inventory=False)}
    r = _reader(st, q)
    r.tick()
    assert q.empty(), "no inventory open: a tooltip on the ground"
    assert st["ocr"] == 2, "looked again at the header spot before giving up"
    st["lines"] = _lines("compare_tooltip_ocr.json")
    st["frame"] = b"B" * 4096
    r.tick()
    assert core.parse_item(q.get_nowait()[1]["hovered"])["name"] == "Silk Robe"


def test_only_while_the_game_is_in_front():
    q = queue.Queue()
    st = {"fg": False, "frame": b"A" * 4096, "captures": 0, "ocr": 0, "cursor": None,
          "lines": _lines("helm_tooltip_ocr.json")}
    _reader(st, q).tick()
    assert st["captures"] == 0 and q.empty()


def test_errors_are_logged_not_raised():
    q = queue.Queue()

    def boom():
        raise OSError("screen locked")
    personal_autoread.AutoReader(boom, None, lambda: True, lambda: None, lambda: None, q).tick()
    assert q.empty()


def test_a_panel_seen_is_remembered_while_tooltips_stay_up():
    q = queue.Queue()
    st = {"fg": True, "frame": b"A" * 4096, "captures": 0, "ocr": 0, "cursor": (1020, 520),
          "lines": _lines("compare_tooltip_ocr.json")}
    r = _reader(st, q)
    r.tick()
    assert not q.empty()
    # tooltips now cover the header: no second look for it, the panel was just seen
    st.update(lines=_lines("compare_tooltip_ocr.json", inventory=False), frame=b"B" * 4096, ocr=0)
    r.tick()
    assert st["ocr"] == 1, st["ocr"]
    # nothing on screen: forgotten, so a tooltip without the panel is ignored again
    st.update(lines=[], frame=b"C" * 4096)
    r.tick()
    st.update(lines=_lines("compare_tooltip_ocr.json", inventory=False), frame=b"D" * 4096)
    while not q.empty():
        q.get_nowait()
    r.tick()
    assert q.empty(), "the panel has to be seen again"


class _Overlay:
    def __init__(self):
        self.settings = dict(core.DEFAULT_SETTINGS)
        self.q = queue.Queue()
        self.root = None
        self.msgs = []

    def screen_rect(self):
        return None

    def update_bar(self):
        pass

    def message(self, text, *a):
        self.msgs.append(text)


def test_switching_on_warns_once_and_cancel_keeps_it_off():
    asked = []
    started = []
    orig_ask, orig_loop = personal_autoread.ask_ok, personal_autoread._Loop
    try:
        personal_autoread._Loop = lambda q, exclude: started.append(1) or type(
            "L", (), {"stop": lambda self: None})()
        ov = _Overlay()
        personal_autoread.ask_ok = lambda ov, text: asked.append(text) or False
        personal_autoread.toggle(ov)
        assert not ov.settings.get("auto_read") and not started, "cancelled: stays off"
        assert "once per manual key press" in asked[0], "the warning quotes GGG's rule"
        personal_autoread.ask_ok = lambda ov, text: asked.append(text) or True
        personal_autoread.toggle(ov)
        assert ov.settings["auto_read"] and started == [1]
        assert core.load_json(core.SETTINGS_PATH, {})["auto_read"] is True
        personal_autoread.toggle(ov)
        assert not ov.settings["auto_read"]
        personal_autoread.toggle(ov)
        assert len(asked) == 2, "warned until accepted once, then not again"
    finally:
        personal_autoread.ask_ok, personal_autoread._Loop = orig_ask, orig_loop
        personal_autoread.stop()


def test_off_by_default():
    assert not core.DEFAULT_SETTINGS.get("auto_read")


if __name__ == "__main__":
    failed = []
    tests = sorted((n, f) for n, f in globals().items() if n.startswith("test_") and callable(f))
    for name, fn in tests:
        try:
            fn()
            print("ok", name)
        except Exception:
            failed.append(name)
            print("FAIL", name)
            traceback.print_exc()
    print("%d personal tests passed" % (len(tests) - len(failed)))
    if failed:
        print("%d FAILED: %s" % (len(failed), ", ".join(failed)))
        sys.exit(1)
