"""Look at a CAD model nobody has described yet, work out what it is, then measure it. Uses an offline AI on this PC.

usage: python -I analyse.py MODEL.igs OUT_DIR [--yes]
Start offline_ai/start_ai.bat first. Limits and other defaults come from the config.json next to this file.

The AI looks at pictures and says what things are. Geometry decides what is visible, what sits on what, and
every size. You see what was found and can correct it in plain words before anything is measured.
"""
import collections, json, math, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))    # -I leaves the script's own folder out
from cas_measure import RawIges, ask_ai, camera, cli, cross, dot, import_model, png, read_parts, unit

ROLES = {"button": "a push button, knob or key that a finger presses", "display": "a screen", "light": "a small warning, status or shift light",
         "panel": "the plate that directly carries the buttons and their labels", "screw": "a screw, bolt or rivet, often with a six-sided or cross-shaped hole in its head", "other": "anything else, such as a frame, cover, handle, bezel, paddle or wheel"}
TOO_SMALL, LIT_BUTTON = 7, 8      # mm: a finger cannot press less than the first; a round light wider than the second is taken as a lit button
KIND = {"button": "button", "display": "display", "light": "indicator", "panel": "panel"}      # names used by cas_measure.py
NO_NAME = re.compile(r"(part ?body|body|solid|surface|part|product|geometrical ?set|open ?body|component|msbr|manifold.*|shape|object)?[ ._#-]*[\d_. -]*|[a-z]{0,2}\d+", re.I)
COLOUR = {"panel": "#9aa5b1", "button": "#0b5cad", "display": "#5b3fa0", "indicator": "#d9480f"}


def look(P, U, V, W, centre, half, px, only=None):
    """What is in front at every pixel of a square window: part number (-1 for nothing) and brightness."""
    n, s, u0, v1 = px * px, px / (2 * half), centre[0] - half, centre[1] + half
    depth, part, shade = [-math.inf] * n, [-1] * n, bytearray(n)
    for i, p in enumerate(P):
        if only and i not in only:
            continue
        Q = [((dot(x, U) - u0) * s, (v1 - dot(x, V)) * s, dot(x, W)) for x in p["points"]]
        for a, b, c in p["triangles"]:
            (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = Q[a], Q[b], Q[c]
            lo, hi = min(y0, y1, y2), max(y0, y1, y2)
            if hi < 0 or lo > px - 1 or max(x0, x1, x2) < 0 or min(x0, x1, x2) > px - 1:
                continue
            D = (x1-x0)*(y2-y0) - (x2-x0)*(y1-y0)
            if abs(D) < 1e-12:
                continue
            gx, gy = ((z1-z0)*(y2-y0) - (z2-z0)*(y1-y0)) / D, ((x1-x0)*(z2-z0) - (x2-x0)*(z1-z0)) / D
            light = int(70 + 170 * max(0, (1 + .5*gx*s + .5*gy*s) / math.sqrt(1 + (gx*s)**2 + (gy*s)**2) / 1.23))
            for y in range(max(0, math.ceil(lo)), min(px - 1, math.floor(hi)) + 1):
                xs = [xa + (y-ya)*(xb-xa)/(yb-ya) for xa, ya, xb, yb in ((x0, y0, x1, y1), (x1, y1, x2, y2), (x2, y2, x0, y0)) if (ya <= y) != (yb <= y)]
                if len(xs) < 2:
                    continue
                for x in range(max(0, math.ceil(min(xs))), min(px - 1, math.floor(max(xs))) + 1):
                    z, k = z0 + (x-x0)*gx + (y-y0)*gy, y * px + x
                    if z > depth[k]:
                        depth[k], part[k], shade[k] = z, i, min(255, light)
    return part, shade


def picture(P, part, shade, px, pink=()):
    paint = [(p["raw"] or {}).get("colour") or (.65, .65, .65) for p in P]
    rows = []
    for y in range(px):
        r = bytearray()
        for x in range(px):
            k = y * px + x
            i, g = part[k], shade[k]
            c = paint[i] if i >= 0 else None
            edge = (x and part[k-1] != i) or (y and part[k-px] != i)
            r += b"\x20\x20\x20" if edge else b"\xff\xff\xff" if i < 0 else bytes((255, g // 4, 255)) if i in pink else bytes(int(30 + .88 * g * h) for h in c)
        rows.append(r)
    return png(px, px, rows, True)


def snapshots(design, work, jobs):
    """{name: camera} -> {name: png bytes}, taken by SolidCraft in the model's own colours."""
    def one(j):
        f = work / f"look_{j[0]}.png"
        code, log = cli("snapshot", design, "--out", f, "--camera", json.dumps(j[1]), "--no-grid", "--no-axes", "--width", 900, "--height", 900)
        if code:
            sys.exit(f"SolidCraft could not take a picture:\n{log}")
        return j[0], f.read_bytes()
    with ThreadPoolExecutor(3) as ex:
        return dict(ex.map(one, jobs.items()))


def words(answer):
    return sorted({w.upper() for w in answer["words"] if len(w.strip()) > 1})


def find_front(ai, design, work, centre, size):
    """The side with the controls: (direction, what the AI says the object is, True if it saw any control)."""
    sides = {"+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0), "+Z": (0, 0, 1), "-Z": (0, 0, -1)}
    pics = snapshots(design, work, {k: camera(w, (0, 1, 0) if w[2] else (0, 0, 1), centre, 2.2 * size) for k, w in sides.items()})
    schema = {"type": "object", "required": ["object", "buttons", "display", "words"], "properties": {
        "object": {"type": "string"}, "buttons": {"type": "integer"}, "display": {"type": "boolean"}, "words": {"type": "array", "maxItems": 12, "items": {"type": "string"}}}}
    seen = {k: ask_ai(ai, "This is a view of a CAD model from one side. Look for the controls a person uses: buttons, a display, printed or engraved words. "
                          "Name the object in at most five words, then say how many push buttons you can see from the front, whether a display is visible, and which words you can read.", schema, v)
            for k, v in pics.items()}
    score = {k: min(a["buttons"], 10) + 3 * a["display"] + 2 * len(words(a)) for k, a in seen.items()}
    best = max(score, key=score.get)
    return best, sides[best], seen[best]["object"], score[best] > 0


def find_up(ai, design, work, W, centre, size):
    """Turn the picture four ways and let the AI compare them, in 8 different orders. Returns (up, True if the votes agree)."""
    V = (0, 1, 0) if abs(W[2]) > .9 else (0, 0, 1)
    V = unit([a - dot(V, W) * w for a, w in zip(V, W)])
    U = cross(V, W)
    ways = [V, U, tuple(-x for x in V), tuple(-x for x in U)]
    pics = snapshots(design, work, {f"up{i}": camera(W, v, centre, 1.9 * size) for i, v in enumerate(ways)})
    schema = {"type": "object", "required": ["picture"], "properties": {"picture": {"enum": [1, 2, 3, 4]}}}
    votes = collections.Counter()
    for step in (1, -1):
        for start in range(4):
            order = [(start + step * i) % 4 for i in range(4)]
            a = ask_ai(ai, "The same control panel, turned four ways. Which picture is the right way up, the way the person using it sees it, with its words upright?",
                       schema, *[pics[f"up{i}"] for i in order])
            votes[order[a["picture"] - 1]] += 1
    best, n = votes.most_common(1)[0]
    return ways[best], n >= 6


def measure(p, U, V, W):
    """Middle and size from the part's edges: SolidCraft can import a rounded face too large."""
    box = [[f(dot(x, a) for x in p["outline"]) for f in (min, max)] for a in (U, V, W)]
    p["c"], p["size"] = [(a + b) / 2 for a, b in box], [b - a for a, b in box]


def sort_parts(ai, P, U, V, W):
    """Give every part a role. Hidden parts are left out by geometry, the rest are shown to the AI one shape at a time."""
    lo = [min(dot(x, a) for p in P for x in p["points"]) for a in (U, V)]
    hi = [max(dot(x, a) for p in P for x in p["points"]) for a in (U, V)]
    px, half = 500, max(h - l for l, h in zip(lo, hi)) / 2
    part, _ = look(P, U, V, W, [(l + h) / 2 for l, h in zip(lo, hi)], half * 1.02, px)
    seen, touch = collections.Counter(part), collections.defaultdict(collections.Counter)
    for k, i in enumerate(part):
        for j in ([part[k+1]] if (k + 1) % px else []) + ([part[k+px]] if k + px < px * px else []):
            if i != j and i >= 0 and j >= 0:
                touch[i][j] += 1
                touch[j][i] += 1
    shapes = collections.defaultdict(list)
    for i, p in enumerate(P):
        measure(p, U, V, W)
        p["role"], p["on"] = "hidden", touch[i].most_common(1)[0][0] if touch[i] else None
        if seen[i] * (2.04 * half / px) ** 2 > .05 * p["size"][0] * p["size"][1]:
            shapes[tuple(round(s, 1) for s in sorted(p["size"])), p["faces"]].append(i)
    schema = {"type": "object", "required": ["what", "role"], "properties": {"what": {"type": "string"}, "role": {"enum": list(ROLES)}}}
    for ids in shapes.values():
        p = P[ids[0]]
        w = max(20, 1.4 * max(p["size"][:2]))
        a = look(P, U, V, W, p["c"][:2], w, 448)
        name = f" The file calls it {p['name']}." if p["named"] else ""
        r = ask_ai(ai, f"Both pictures show the same place on a control panel or device. In the second picture one kind of part is coloured pink. There are {len(ids)} of it, "
                       f"each {p['size'][0]:.0f} x {p['size'][1]:.0f} mm and {p['size'][2]:.0f} mm deep.{name} Say in a few words what the pink part is, then choose its role: "
                       + "; ".join(f"{k} = {v}" for k, v in ROLES.items()) + ".", schema, picture(P, *a, 448), picture(P, *a, 448, ids))
        for i in ids:
            P[i]["role"], P[i]["what"] = r["role"], r["what"]
    settle(P, touch)
    return sum(len(v) for v in shapes.values())


def settle(P, touch):
    """Use what sits on what to correct the AI: one panel, buttons only on it, and a part that carries lights or a display is its frame."""
    for kind in ("light", "display"):
        for i, p in enumerate(P):
            if p["role"] == kind and any(P[j]["role"] == kind and P[j]["on"] == i and P[j]["size"][0] * P[j]["size"][1] < .8 * p["size"][0] * p["size"][1] for j in touch[i]):
                p["role"] = "other"
    for p in P:
        if p["role"] == "light" and min(p["size"][:2]) > LIT_BUTTON:
            p["role"] = "button"
        elif p["role"] == "button" and max(p["size"][:2]) < TOO_SMALL:
            p["role"] = "small"
    votes = collections.Counter(p["on"] for p in P if p["role"] == "button" and p["on"] is not None)
    called = [i for i, p in enumerate(P) if p["role"] == "panel"]
    best = max(set(votes) | set(called), key=lambda i: votes[i] + 1.5 * (i in called), default=None)
    for i, p in enumerate(P):
        if i == best:
            p["role"] = "panel"
        elif p["role"] == "panel":
            p["role"] = "other"
        elif p["role"] == "button" and p["on"] != best:
            p["role"] = "elsewhere"


def flat_normal(p, W):
    """Direction of the panel's largest flat area, for panels that are tilted in the model."""
    area = collections.Counter()
    for a, b, c in p["triangles"]:
        A, B, C = (p["points"][i] for i in (a, b, c))
        n = cross([x - y for x, y in zip(B, A)], [x - y for x, y in zip(C, A)])
        L = math.sqrt(dot(n, n))
        if L > 1e-9 and dot(n, W) / L > .5:
            area[tuple(round(x / L, 3) for x in n)] += L
    return unit(area.most_common(1)[0][0]) if area else W


def name_parts(P):
    """Keep good names from the file; otherwise number the parts from left to right."""
    used = collections.Counter(p["name"] for p in P if p["role"] in KIND)
    count = collections.Counter()
    for p in sorted((p for p in P if p["role"] in KIND), key=lambda p: (round(p["c"][0]), -p["c"][1])):
        count[p["role"]] += 1
        p["id"] = p["name"] if p["named"] and used[p["name"]] == 1 else f"{p['role'].upper()}_{count[p['role']]}"


def correct(ai, text, P):
    """Turn a person's words into changed roles; returns the changes made."""
    ids = {p.get("id") or (p["name"] if p["named"] else f"PART_{i}"): p for i, p in enumerate(P) if p["role"] != "hidden"}
    now = lambda p: p["role"] if p["role"] in KIND else "ignored"
    schema = {"type": "object", "required": ["changes"], "properties": {"changes": {"type": "array", "items": {
        "type": "object", "required": ["part", "new_role"], "properties": {"part": {"enum": list(ids)}, "new_role": {"enum": [*KIND, "ignored"]}}}}}}
    a = ask_ai(ai, "Parts of a control panel and their present role:\n"
               + "\n".join(f"{role}: " + ", ".join(f"{k} ({p['size'][0]:.0f} x {p['size'][1]:.0f} mm)" for k, p in ids.items() if now(p) == role) for role in (*KIND, "ignored"))
               + """
Change the roles as the person asks. Give only parts whose role changes. "The display" means the parts with the present role display, and so on. Use ignored for a part that must not be measured.
Examples, for parts K1 (button), K2 (button), S1 (display), R1 (ignored):
the screen is wrong, leave it out -> {"changes":[{"part":"S1","new_role":"ignored"}]}
K2 is a lamp -> {"changes":[{"part":"K2","new_role":"light"}]}
R1 can be pressed too -> {"changes":[{"part":"R1","new_role":"button"}]}
"""
               + f"The person says: {text}", schema)
    done = [(c["part"], c["new_role"]) for c in a["changes"] if now(ids[c["part"]]) != c["new_role"]]
    for part, role in done:
        if role == "panel":
            for p in P:
                p["role"] = "other" if p["role"] == "panel" else p["role"]
        ids[part]["role"] = role if role in KIND else "other"
        print(f"  {part} is now: {role}")
    return done


def tell(P):
    for role, title in (("panel", "Panel"), ("button", "Buttons"), ("display", "Display"), ("light", "Lights")):
        sizes = collections.defaultdict(list)
        for p in P:
            if p["role"] == role:
                sizes[f"{p['size'][0]:.0f} x {p['size'][1]:.0f} mm"].append(p["id"])
        print(f"  {title + ':':<10}" + ("; ".join(f"{len(n)} of about {s} ({', '.join(n)})" for s, n in sizes.items()) or "none found"))
    small = [p for p in P if p["role"] == "small"]
    if small:
        print(f"  Left out, too small for a finger: {len(small)} parts under {TOO_SMALL} mm")
    away = [p for p in P if p["role"] == "elsewhere"]
    if away:
        print(f"  Left out, looks like a button but is not on this panel: {len(away)} parts " + ", ".join(p["name"] for p in away if p["named"]))


def main(model, out, yes):
    t0 = time.time()
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf8"))
    ai = cfg.get("offline_ai") or sys.exit("Set 'offline_ai' in config.json to a model name, for example qwen3-vl:8b.")
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    print("Opening the model...", flush=True)
    raw = RawIges(model)
    solids = raw.solids()
    design, _, bodies = import_model(model, work)
    P = list(read_parts(solids, bodies, cfg["ignore_names"])[0].values())
    for p in P:
        p["named"] = p["named"] and not NO_NAME.fullmatch(p["name"])
    lo, hi = ([f(b["bbox"][m][k] for b in bodies if b.get("bbox")) for k in range(3)] for f, m in ((min, "min"), (max, "max")))
    centre, size = [(a + b) / 2 for a, b in zip(lo, hi)], max(b - a for a, b in zip(lo, hi))
    print(f"{len(P)} parts, {' x '.join(f'{b - a:.0f}' for a, b in zip(lo, hi))} mm. Looking at it from six sides...", flush=True)
    mesh = work / "coarse.json"
    with ThreadPoolExecutor(2) as ex:
        export = ex.submit(cli, "export-snapshot", design, "--out", mesh, "--tolerance", max(.2, size / 2000), *[a for p in P for a in ("--body", p["body"])])
        side, W, thing, controls = find_front(ai, design, work, centre, size)
        code, log = export.result()
    if code:
        sys.exit("SolidCraft could not export the geometry:\n" + log)
    print(f"The AI sees: {thing}. Front side: {side}.", flush=True)
    if not controls:
        sys.exit("No buttons, display or words were found on any side, so there is nothing for this tool to measure.")
    geo = {b["name"]: b for b in json.loads(mesh.read_text(encoding="utf8"))["bodies"]}
    for p in P:
        p["points"], p["triangles"] = geo[p["body"]]["positions"], [t for f in geo[p["body"]]["faces"] for t in f["triangles"]]
        p["outline"] = [x for f in p["raw"]["edges"] for de in f for x in raw.curve(de)] if p["raw"] else p["points"]
    V = (0, 1, 0) if W[2] else (0, 0, 1)
    print("Working out what each visible part is...", flush=True)
    shown = sort_parts(ai, P, cross(V, W), V, W)
    panel = next((p for p in P if p["role"] == "panel"), None)
    if not panel:
        sys.exit("The AI saw controls, but no separate part that carries them. If the whole model is one body, this tool cannot tell the buttons apart.")
    W = flat_normal(panel, W)
    mid = [(min(x[k] for x in panel["points"]) + max(x[k] for x in panel["points"])) / 2 for k in range(3)]
    V, sure = find_up(ai, design, work, W, mid, max(panel["size"][:2]))
    U = cross(V, W)
    for p in P:
        measure(p, U, V, W)
    print(f"{shown} of {len(P)} parts can be seen from the front. Found in {time.time() - t0:.0f} s:")
    if not sure:
        print("  NOT SURE which way is up. Check the picture; width and height may be swapped.")
    while True:
        name_parts(P)
        tell(P)
        body = [a for p in P for a in ("--body", p["body"] + (f":color={COLOUR[KIND[p['role']]]}" if p["role"] in KIND else ":opacity=0.12"))]
        code, log = cli("snapshot", design, "--out", out / "found.png", "--camera", json.dumps(camera(W, V, mid, 2.4 * max(panel["size"][:2]))),
                        "--no-grid", "--no-axes", "--width", 1200, "--height", 900, *body)
        print(f"Picture: {out / 'found.png'} (grey panel, blue buttons, purple display, orange lights)" if not code else "No picture: " + log[:200])
        text = "" if yes else input("Press Enter if this is right, or say what is wrong (q to stop): ").strip()
        if text.lower() == "q":
            sys.exit("Stopped. Nothing was measured.")
        if not text:
            break
        if not correct(ai, text, P):
            print("  I did not understand which part to change. Use the names in the list.")
        if sum(p["role"] == "panel" for p in P) != 1:
            print("  There must be one panel.")
    cfg.update(view_axis=[round(x, 9) for x in W], up_axis=[round(x, 9) for x in V], icon_names={}, distances=[],
               parts={p["body"]: {"name": p["id"], "role": KIND[p["role"]]} for p in P if p["role"] in KIND},
               report_notes=[f"The offline AI described this model as: {thing}. It chose the front, the panel and the parts by itself" + (" and nobody checked them." if yes else ", and a person confirmed them."),
                             "Limits marked EXAMPLE come from a public FAA document. They only show that pass/fail works."]
               + ([] if sure else ["Which way is up was not clear, so width and height may be swapped."]))
    path = out / "config.json"
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf8")
    print("Measuring...", flush=True)
    r = subprocess.run([sys.executable, "-I", HERE / "cas_measure.py", model, path, out], capture_output=True, text=True)
    print(r.stdout.strip() if not r.returncode else "Measuring failed:\n" + r.stderr[-1500:])
    if r.returncode:
        sys.exit(1)
    labels = json.loads((out / "labels.json").read_text(encoding="utf8"))
    read = [v for v in labels.values() if v]
    print("Labels read:", ", ".join(read) or "none", f"({len(labels) - len(read)} could not be read)" if len(read) < len(labels) else "")
    print(f"Report: {out / 'report.html'}\nTo change or ask something:\n  python -I assistant.py \"{model}\" \"{path}\" \"{out}\"")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--yes"]
    if len(args) != 2:
        sys.exit(__doc__)
    try:
        main(Path(args[0]).resolve(), Path(args[1]).resolve(), "--yes" in sys.argv)
    except (OSError, ValueError, KeyError) as x:
        sys.exit(f"The offline AI did not give a usable answer ({type(x).__name__}: {x}). Is start_ai.bat running?")
