"""Command-line check without the game:  app.exe --test item.txt "Act 1" [equipped.txt] [build]"""
import os

from core import BUILDS_DIR, build_report, fit_slots, list_builds, load_build, parse_item


def cli_test(item_path, variant_label=None, equipped_path=None, build=None):
    builds = list_builds()
    build = build or (builds[0] if builds else None)
    if not build:
        print("No builds installed.")
        return
    variants = load_build(os.path.join(BUILDS_DIR, build))
    v = next((x for x in variants if x["label"] == variant_label), variants[0])
    with open(item_path, encoding="utf-8") as fh:
        item = parse_item(fh.read())
    if not item:
        print("Not a PoE2 item text")
        return
    equipped = {}
    if equipped_path:
        with open(equipped_path, encoding="utf-8") as fh:
            old = fh.read()
        slots = fit_slots(item, v)
        if slots:
            equipped[slots[0][0]["id"]] = old
    print("== %s / %s ==" % (build, v["label"]))
    for t, _tag in build_report(item, v, equipped)[0]:
        print(t)
