"""Re-measure results with SolidCraft's own Measure command, a different method from cas_measure.py's.

usage: python -I validate.py RESULTS_DIR PANEL_BODY VIEW_AXES BUTTON_ID=BODY ...
cas_measure.py runs this itself. Writes validation.csv next to the results.
"""
import csv, json, math, subprocess, sys
from pathlib import Path

res, panel = Path(sys.argv[1]), sys.argv[2]
U, V, W = json.loads(sys.argv[3])
body = dict(a.split("=", 1) for a in sys.argv[4:])
at = lambda p, axis: sum(a * b for a, b in zip(p, axis))
work = res / "work"
M = {}
for r in csv.DictReader(open(res / "measurements.csv", encoding="utf-8-sig")):
    M[r["id"], r["measure"]] = r
num = lambda i, m: float(M[i, m]["value"])


def run(steps, tag):
    s, o = work / f"{tag}.json", work / f"{tag}_out.json"
    s.write_text(json.dumps({"commands": [{"command": c, "params": p} for c, p in steps]}))
    r = subprocess.run(["solidcraft-cli", "run", s, "--in", work / "model.sc", "--results", "--allow-errors", "--json-out", o], capture_output=True, text=True)
    if r.returncode:
        sys.exit(r.stderr)
    return json.loads(o.read_text(encoding="utf8"))


top = run([("model.faces", {"body": panel}), ("model.edges", {"body": panel})] + [("model.faces", {"body": b}) for b in body.values()], "v_topology")
faces, edges = top[0]["faces"], top[1]["edges"]
disc = {i: max((f for f in t["faces"] if f["plane_normal"]), key=lambda f: f["area"]) for i, t in zip(body, top[2:])}
flat = [f for f in faces if f["plane_normal"] and abs(at(f["plane_normal"], W)) > .999]
surf = at(max((f for f in flat if at(f["plane_normal"], W) > 0), key=lambda f: f["area"])["point"], W)
depths = {round(float(m["value"]), 3) for (i, k), m in M.items() if k == "depth"}
glyph = [f for f in flat if any(abs(at(f["point"], W) - surf - d) < 2e-3 for d in depths)]     # floors or tops of the icons
face = lambda b, f: {"type": "face", "body": b, "index": f["index"], "point": f["point"]}

checks, steps = [], []
for i in body:                                       # button to its nearest button
    if (i, "space_to_next_button") not in M:
        continue
    j = M[i, "space_to_next_button"]["note"]
    checks.append((i, "space_to_next_button", "min", 0)); steps.append(("inspect.measure", {"items": [face(body[i], disc[i]), face(body[j], disc[j])]}))
icons = [i for i, m in M if m == "to_button"]
for i in icons:                                      # every shape of an icon to its button; the smallest counts
    x, y, w, h = (num(i, m) for m in ("center_x", "center_y", "width", "height"))
    b = M[i, "to_button"]["note"]
    for f in glyph:
        if abs(at(f["centroid"], U) - x) <= w / 2 and abs(at(f["centroid"], V) - y) <= h / 2:
            checks.append((i, "to_button", "min", surf - at(f["point"], W))); steps.append(("inspect.measure", {"items": [face(panel, f), face(body[b], disc[b])]}))
bars = 0
for f in glyph:                                      # letter I: four straight edges, so its width is its stroke
    own = [e for e in edges if e["name"] and f["name"] in e["name"].replace("~", "|").split("|") and abs(at(e["mid"], W) - at(f["point"], W)) < 1e-3]
    if len(own) == 4 and icons:
        long = sorted(own, key=lambda e: -e["length"])[:2]
        i = min(icons, key=lambda i: math.dist((num(i, "center_x"), num(i, "center_y")), (at(f["centroid"], U), at(f["centroid"], V))))
        checks.append((i, "stroke of a straight bar", "min", None)); bars += 1
        steps.append(("inspect.measure", {"items": [{"type": "edge", "body": panel, "index": e["index"], "point": e["mid"]} for e in long]}))
got = run(steps, "v_measure")

best = {}
for (i, m, k, dz), g in zip(checks, got):
    d = g[k]
    d = d["distance"] if isinstance(d, dict) else d
    if dz:
        d = math.sqrt(max(0, d*d - dz*dz))           # the script measures on the view plane, the tool in 3D
    best[i, m] = min(best.get((i, m), math.inf), d)
rows = []
for (i, m), d in best.items():
    if m.startswith("stroke"):
        lo, hi = num(i, "stroke_min"), num(i, "stroke_max")
        rows.append([i, m, f"{lo:.4f} to {hi:.4f}", f"{d:.4f}", "inside range" if lo - .01 <= d <= hi + .01 else "OUTSIDE"])
    else:
        rows.append([i, m, f"{num(i, m):.4f}", f"{d:.4f}", f"{num(i, m) - d:+.4f}"])
with open(res / "validation.csv", "w", newline="", encoding="utf-8-sig") as f:
    csv.writer(f).writerows([["id", "measure", "script_mm", "solidcraft_measure_tool_mm", "difference_mm"]] + rows)
for r in rows:
    print(*r, sep=" | ")
