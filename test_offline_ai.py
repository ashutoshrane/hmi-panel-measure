"""Check the offline AI on the steering wheel: does it read the labels and understand requests?

usage: python test_offline_ai.py [OUT_DIR]     (needs start_ai.bat running and one finished cas_measure.py run)
Only asks the AI. It changes no settings and measures nothing.
"""
import json, sys, time
from pathlib import Path

sys.dont_write_bytecode = True
import assistant as A
from cas_measure import read_label

HERE = Path(__file__).resolve().parent
out = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "results"
cfg = json.loads((HERE / "config.json").read_text(encoding="utf8"))
labels = json.loads((out / "labels.json").read_text(encoding="utf8"))
rows = [r for r in A.load(out) if r["type"] != "distance"]

# request -> the parts of the answer that must match; None means it must be refused
CASES = [
    ("Change the minimum letter height to 3 mm", [dict(do="set_limit", limit="icon.letter_height", min=3, max="keep")]),
    ("buttons must be at least 15 apart", [dict(do="set_limit", limit="button.space_to_next_button", min=15, max="keep")]),
    ("engraving stroke should be between 0.35 and 0.6 mm", [dict(do="set_limit", limit="icon.stroke_min", min=.35), dict(do="set_limit", limit="icon.stroke_max", max=.6)]),
    ("remove the limit for button width", [dict(do="set_limit", limit="button.width", min="none", max="none")]),
    ("measure from page + to the display", [dict(do="measure_distance", start="ICON_5", end="LCD")]),
    ("how far is RADIO from PIT", [dict(do="measure_distance", start="ICON_1", end="ICON_2")]),
    ("how tall are the letters in gear", [dict(do="show", items=["ICON_7"], measures=["letter_height"])]),
    ("what failed?", [dict(do="show", status=["FAIL"])]),
    ("dont show depth in the report", [dict(do="hide_column", measure="depth")]),
    ("ICON_2 should be called PIT LIMITER", [dict(do="rename_label", item="ICON_2", text="PIT LIMITER")]),
    ("add a note that this is a draft for review", [dict(do="add_note")]),
    ("set letter height min to 3 and hide the depth column", [dict(do="set_limit", limit="icon.letter_height", min=3), dict(do="hide_column", measure="depth")]),
    ("measure the surface roughness of the panel", None),
    ("make the limit stricter", None),
    ("email the report to my manager", None),
    ("measure the angle of the steering column", None),
]
# written after the prompt was finished and never used to improve it
NEW = [
    ("letters should not be smaller than 2.8", [dict(do="set_limit", limit="icon.letter_height", min=2.8, max="keep")]),
    ("buttons can be at most 14 mm wide", [dict(do="set_limit", limit="button.width", min="keep", max=14)]),
    ("labels must stay 2 mm away from the panel edge", [dict(do="set_limit", limit="icon.to_panel_edge", min=2, max="keep")]),
    ("distance between the display and the gear label", [dict(do="measure_distance", start="LCD", end="ICON_7")]),
    ("show everything about button 3", [dict(do="show", items=["BUTTON_3"], measures=[])]),
    ("which measurements could not be taken", [dict(do="show", status=["NOT MEASURED"])]),
    ("bring the depth column back", [dict(do="unhide_column", measure="depth")]),
    ("hide center x and center y", [dict(do="hide_column", measure="center_x"), dict(do="hide_column", measure="center_y")]),
    ("rename the radio label to TALK", [dict(do="rename_label", item="ICON_1", text="TALK")]),
    ("measure how shiny the display is", None),
    ("delete all the results", None),
    ("set the letter height to about half a button", None),
    ("set the minimum letter height to 0.3 cm", None),
    ("how heavy is button 2", None),
]


def same(got, want, req):
    if want is None:
        return all(a["do"] == "cannot" or A.check(a, req) for a in got)
    return len(got) == len(want) and all(any(all(g.get(k) == v for k, v in w.items()) for g in got) for w in want)


good = 0
for i, name in labels.items():
    t = time.time()
    try:
        got = read_label(cfg["offline_ai"], (out / "work" / f"{i}.png").read_bytes())
    except ValueError as x:
        got = f"({x})"
    ok = "".join(got.split()).upper() == "".join(name.split()).upper()
    good += ok
    print("ok  " if ok else "MISS", f"{i}: {name!r} read as {got!r} ({time.time()-t:.1f} s)", flush=True)
print(f"labels: {good} of {len(labels)}\n")
for title, cases in (("requests used while building", CASES), ("new requests", NEW)):
    good = 0
    for req, want in cases:
        t = time.time()
        try:
            got = A.interpret(req, cfg, rows, labels)
        except (ValueError, KeyError) as x:
            got = [{"do": f"bad answer: {x}"}]
        ok = same(got, want, req)
        good += ok
        print("ok  " if ok else "MISS", f"{req!r} -> {json.dumps(got)} ({time.time()-t:.1f} s)", flush=True)
    print(f"{title}: {good} of {len(cases)}\n")
