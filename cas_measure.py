"""Measure the HMI features (buttons, engraved/raised icons and labels, displays) in an IGES file.

usage: python -I cas_measure.py MODEL.igs config.json OUT_DIR
Needs solidcraft-cli on PATH. Standard library only. Writes measurements.csv, report.html and pictures.

SolidCraft imports the file and supplies the geometry. Every size is then checked against the edge
curves read straight from the IGES text, because an import can be wrong without an error.
"""
import base64, collections, csv, html, json, math, re, statistics, struct, subprocess, sys, time, urllib.request, zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CHORD = 0.005     # mm, how closely SolidCraft's mesh follows curves; a distance between two curves can be off by twice this
RAW_TOL = 0.02    # mm, largest accepted gap between SolidCraft and the raw file


# ---------- vectors ----------
def dot(a, b): return sum(x * y for x, y in zip(a, b))
def cross(a, b): return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])
def unit(a):
    n = math.sqrt(dot(a, a))
    return tuple(x / n for x in a)


# ---------- raw IGES: names, units and edge curves, independent of SolidCraft ----------
class RawIges:
    UNIT_MM = {1: 25.4, 2: 1.0, 4: 304.8, 6: 1000.0, 8: 0.0254, 9: 1e-3, 10: 10.0, 11: 2.54e-5}

    def __init__(self, path):
        sec = collections.defaultdict(list)
        for l in path.read_text(encoding="latin1").splitlines():
            sec[l[72:73]].append(l)
        self.D, self.P = sec["D"], sec["P"]
        if not self.D or not self.P:
            sys.exit(f"{path.name}: not a fixed-format ASCII IGES file")
        g = self.split("".join(l[:72] for l in sec["G"]))
        self.system, self.unit_flag, self.unit_name = g[4], int(g[13] or 1), g[14]
        self.mm = self.UNIT_MM.get(self.unit_flag)
        if self.mm is None:
            sys.exit(f"{path.name}: unit flag {self.unit_flag} ({self.unit_name}) is not supported")
        self.types = collections.Counter(self.type(de) for de in self.entities())
        self.unread = collections.Counter()

    @staticmethod
    def split(s, sep=",", end=";"):
        """Split a parameter string, respecting nH strings that may hold separators."""
        out, cur, i = [], "", 0
        while i < len(s):
            m = re.match(r"\s*(\d+)H", s[i:]) if not cur.strip() else None
            if m:
                a = i + m.end()
                cur, i = s[a:a + int(m[1])], a + int(m[1])
            elif s[i] in sep + end:
                out.append(cur.strip())
                cur = ""
                if s[i] == end:
                    return out
                i += 1
            else:
                cur += s[i]
                i += 1
        return out + [cur.strip()]

    def entities(self): return range(1, len(self.D) + 1, 2)
    def type(self, de): return int(self.D[de - 1][:8])
    def form(self, de): return int(self.D[de][32:40] or 0)

    def par(self, de):
        s, n = int(self.D[de - 1][8:16]) - 1, int(self.D[de][24:32])
        return self.split("".join(l[:64] for l in self.P[s:s + n]))[1:]

    def nums(self, de): return [float(x.upper().replace("D", "E")) if x else 0.0 for x in self.par(de)]

    def place(self, de, pts):
        x = int(self.D[de - 1][48:56] or 0)
        while x:
            m = self.nums(x)
            pts = [tuple(dot(m[r:r + 3], p) + m[r + 3] for r in (0, 4, 8)) for p in pts]
            x = int(self.D[x - 1][48:56] or 0)
        return [tuple(c * self.mm for c in p) for p in pts]

    def curve(self, de, n=180):
        """Points along a curve entity, in mm."""
        t, v = self.type(de), self.nums(de)
        if t == 110:
            return self.place(de, [tuple(v[0:3]), tuple(v[3:6])])
        if t == 100:
            z, cx, cy, x0, y0, x1, y1 = v[:7]
            r, a, b = math.hypot(x0 - cx, y0 - cy), math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
            if b <= a + 1e-9:
                b += 2 * math.pi
            return self.place(de, [(cx + r * math.cos(a + (b-a)*i/n), cy + r * math.sin(a + (b-a)*i/n), z) for i in range(n + 1)])
        if t == 126:
            k, m = int(v[0]), int(v[1])
            T, W = v[6:6 + k + m + 2], v[8 + k + m:9 + 2*k + m]
            q = v[9 + 2*k + m:]
            C, (u0, u1) = [q[3*i:3*i + 3] for i in range(k + 1)], q[3*k + 3:3*k + 5]
            def at(u):
                s = max(i for i in range(m, k + 1) if T[i] <= u or i == m)
                while s > m and T[s] == T[s + 1]:
                    s -= 1
                d = [[c * W[j] for c in C[j]] + [W[j]] for j in range(s - m, s + 1)]
                for r in range(1, m + 1):
                    for j in range(m, r - 1, -1):
                        den = T[j + 1 + s - r] - T[j + s - m]
                        al = (u - T[j + s - m]) / den if den else 0
                        d[j] = [(1 - al) * a + al * b for a, b in zip(d[j - 1], d[j])]
                return tuple(c / d[m][3] for c in d[m][:3])
            n = max(n // 4, 4 * (k + 1)) if m > 1 else k
            us = sorted(set([u0 + (u1 - u0) * i / n for i in range(n + 1)] + [t for t in T if u0 <= t <= u1]))
            return self.place(de, [at(u) for u in us])
        self.unread[t] += 1   # shortcut: lines, arcs and NURBS only; add 104/106/112 when a file needs them
        return []

    def colour(self, de):
        """(red, green, blue) from 0 to 1, or None if the file gives none."""
        c = int(self.D[de][16:24] or 0)
        if c < 0:
            return tuple(min(1, x / 100) for x in self.nums(-c)[:3])
        return {1: (0, 0, 0), 2: (1, 0, 0), 3: (0, 1, 0), 4: (0, 0, 1), 5: (1, 1, 0), 6: (1, 0, 1), 7: (0, 1, 1), 8: (1, 1, 1)}.get(c)

    def solids(self):
        """[{names, edges: curves of each face, colour: the most common face colour}] for each B-rep solid (186), in file order."""
        groups = collections.defaultdict(list)
        for de in self.entities():
            if self.type(de) == 402 and self.form(de) in (1, 7, 14, 15):
                p = self.par(de)
                k = int(p[0])
                names = [self.par(int(x))[1] for x in p[k + 1:] if x.isdigit() and int(x) and self.type(int(x)) == 406 and self.form(int(x)) == 15]
                for m in p[1:k + 1]:
                    groups[int(m)] += names
        lists, out = {}, []
        for de in self.entities():
            if self.type(de) != 186:
                continue
            p, faces, seen = self.nums(de), [], collections.Counter()
            for sh in [int(p[0])] + [int(x) for x in p[3:3 + 2*int(p[2]):2]]:
                q = self.nums(sh)
                for f in q[1:1 + 2*int(q[0]):2]:
                    fp, pts = self.nums(int(f)), []
                    seen[self.colour(int(f)) or self.colour(de)] += 1
                    for loop in fp[3:3 + int(fp[1])]:
                        lp, i = self.nums(int(loop)), 1
                        for _ in range(int(lp[0])):
                            kind, ptr, idx, _, nk = (int(x) for x in lp[i:i + 5])
                            i += 5 + 2 * nk
                            if kind == 0:
                                if ptr not in lists:
                                    e = self.nums(ptr)
                                    lists[ptr] = [int(e[1 + 5*j]) for j in range(int(e[0]))]
                                pts.append(lists[ptr][idx - 1])
                    faces.append(pts)
            out.append({"names": groups.get(de, []), "edges": faces, "colour": seen.most_common(1)[0][0] if seen else None})
        return out


# ---------- SolidCraft ----------
def cli(*args):
    r = subprocess.run(["solidcraft-cli", *map(str, args)], capture_output=True, text=True, encoding="utf8", errors="replace")
    return r.returncode, r.stderr + r.stdout


def import_model(model, work):
    script, out, design = work / "import.json", work / "import_result.json", work / "model.sc"
    todo = json.dumps({"commands": [
        {"command": "file.insert_step", "params": {"path": str(model), "link": False, "flatten": True}},
        {"command": "inspect.measure", "params": {}}]})
    age = lambda p: p.stat().st_mtime if p.exists() else 0
    # an earlier import is used again only if neither the CAD file nor the saved design changed since
    if script.exists() and script.read_text() == todo and age(design) > age(model) and 0 < age(out) and abs(age(design) - age(out)) < 10:
        ins, meas = json.loads(out.read_text(encoding="utf8"))[:2]
        return design, ins, meas["bodies"]
    script.write_text(todo)
    # --allow-errors: a body SolidCraft cannot measure must not hide the others; they are listed in the report
    code, log = cli("run", script, "--save", design, "--results", "--allow-errors", "--json-out", out)
    if code or not design.exists():
        sys.exit("SolidCraft could not import the file:\n" + log)
    ins, meas = json.loads(out.read_text(encoding="utf8"))[:2]
    return design, ins, meas["bodies"]


def read_parts(solids, bodies, ignore):
    """Real part names: SolidCraft shows a layer name, the raw file links that layer to the part name.
    One solid on several layers is imported once per layer, so only the first copy is kept."""
    skip = re.compile(ignore)
    by_layer = {n: i for i, s in enumerate(solids) for n in s["names"]}
    parts, copies = {}, 0
    for b in bodies:
        i = by_layer.get(b["name"].split(":")[0])
        key = i if i is not None else (b["name"], json.dumps(b.get("bbox")))
        if key in parts:
            copies += 1
            continue
        names = [n for n in solids[i]["names"] if not skip.search(n)] if i is not None else []
        parts[key] = {"body": b["name"], "name": (names or [b["name"]])[-1], "named": bool(names), "raw": solids[i] if i is not None else None,
                      "error": b.get("error"), "faces": b.get("faces")}
    return parts, copies


def camera(W, V, target, distance):
    """SolidCraft camera looking along -W with V pointing up in the picture."""
    yaw, pitch = math.atan2(-W[0], -W[1]), math.asin(max(-1, min(1, W[2])))
    base_up = (0, 0, 1) if abs(W[2]) < .99 else (math.sin(yaw), math.cos(yaw), 0)
    base_right = cross(tuple(-x for x in W), base_up)
    return {"target": list(target), "yaw": yaw, "pitch": pitch, "distance": distance, "roll": -math.atan2(dot(V, base_right), dot(V, base_up))}


# ---------- 2D geometry on the view plane ----------
def loops_of(tris):
    """Closed boundary loops (vertex ids) of a set of triangles."""
    e = {(t[i], t[(i + 1) % 3]) for t in tris for i in range(3)}
    nxt = collections.defaultdict(list)
    for a, b in e:
        if (b, a) not in e:
            nxt[a].append(b)
    out = []
    while nxt:
        a = next(iter(nxt))
        loop = [a]
        while nxt.get(loop[-1]):
            b = nxt[loop[-1]].pop()
            if not nxt[loop[-1]]:
                del nxt[loop[-1]]
            if b == a:
                break
            loop.append(b)
        out.append(loop)
    return [l for l in out if len(l) > 2]


def area2(l): return sum(a[0]*b[1] - b[0]*a[1] for a, b in zip(l, l[1:] + l[:1])) / 2
def segs(l): return list(zip(l, l[1:] + l[:1]))
def letter_height(hs):
    """Smallest height shared by two shapes: skips lone signs (+ -) and round letters, which are drawn slightly taller."""
    s = sorted(hs)
    return next((a for a, b in zip(s, s[1:]) if b - a <= RAW_TOL), statistics.median_low(s))
def box(pts): return [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]


def inside(p, l):
    c = False
    for (x0, y0), (x1, y1) in segs(l):
        if (y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0:
            c = not c
    return c


def pt_seg(p, s):
    (x0, y0), (x1, y1) = s
    dx, dy = x1 - x0, y1 - y0
    L = dx*dx + dy*dy
    t = max(0, min(1, ((p[0]-x0)*dx + (p[1]-y0)*dy) / L)) if L else 0
    return math.hypot(p[0] - x0 - t*dx, p[1] - y0 - t*dy)


def gap(A, B):
    """Smallest distance between two sets of segments that do not cross."""
    return min(min(min(pt_seg(p, s) for s in B) for p, _ in A), min(min(pt_seg(p, s) for s in A) for p, _ in B))


def nearest(item, others):
    """(edge-to-edge distance, id) of the closest other item; bounding boxes rule out the far ones."""
    best = (math.inf, None)
    for o in sorted(others, key=lambda o: box_gap(item["box"], o["box"])):
        if box_gap(item["box"], o["box"]) > best[0]:
            break
        best = min(best, (gap(item["segs"], o["segs"]), o["id"]))
    return best


def box_gap(a, b): return math.hypot(max(0, a[0]-b[2], b[0]-a[2]), max(0, a[1]-b[3], b[1]-a[3]))


def stroke(loops):
    """Width across the shape seen from its outline: (median, share of the outline within 15% of it)."""
    S, hits = [s for l in loops for s in segs(l)], []
    for (x0, y0), (x1, y1) in S:
        L = math.hypot(x1 - x0, y1 - y0)
        if L < 1e-9:
            continue
        nx, ny = -(y1 - y0) / L, (x1 - x0) / L    # inward: loops run with the material on their left
        n = max(1, int(L / 0.1))
        for i in range(n):
            px, py, best = x0 + (x1-x0)*(i+.5)/n, y0 + (y1-y0)*(i+.5)/n, None
            for (a, b), (c, d) in S:
                ex, ey = c - a, d - b
                den = nx*ey - ny*ex
                if abs(den) < 1e-12:
                    continue
                t, s = ((a-px)*ey - (b-py)*ex) / den, ((a-px)*ny - (b-py)*nx) / den
                if t > 1e-6 and 0 <= s <= 1 and (best is None or t < best):
                    best = t
            if best:
                hits.append((best, L / n))
    total, run = sum(w for _, w in hits), 0
    for d, w in sorted(hits):
        run += w
        if run >= total / 2:
            return d, sum(w2 for d2, w2 in hits if abs(d2 - d) <= .15 * d) / total


# ---------- optional offline AI: names labels and suggests roles, never measures ----------
def png(w, h, rows, colour):
    chunk = lambda n, d: struct.pack(">I", len(d)) + n + d + struct.pack(">I", zlib.crc32(n + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2 if colour else 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(r) for r in rows))) + chunk(b"IEND", b""))


def label_png(loops, b, scale=20, pad=20):
    """Black shapes on white, so the model sees only the label."""
    S = [s for l in loops for s in segs(l)]
    w, h = int((b[2]-b[0])*scale) + 2*pad, int((b[3]-b[1])*scale) + 2*pad
    img = []
    for j in range(h):
        y, row = b[3] - (j + .5 - pad) / scale, bytearray(b"\xff" * w)
        xs = sorted(x0 + (y-y0) * (x1-x0) / (y1-y0) for (x0, y0), (x1, y1) in S if (y0 > y) != (y1 > y))
        for a, c in zip(xs[::2], xs[1::2]):
            i, k = (round((x - b[0]) * scale) + pad for x in (a, c))
            row[i:k] = bytes(k - i)
        img.append(row)
    return png(w, h, img, False)


def ask_ai(model, prompt, schema, *pngs):
    """Ask Ollama on this PC. The address is fixed and proxies are off, so CAD data cannot leave the machine."""
    if "cloud" in model:
        sys.exit("config 'offline_ai': cloud models run on someone else's server, use a local one")
    web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    # an answer can run out of room before it is complete; a little randomness gets it out
    for seed, heat in enumerate((0, .5, .8)):
        body = {"model": model, "stream": False, "format": schema, "options": {"temperature": heat, "seed": seed, "num_ctx": 8192, "num_predict": 1500}}
        # shortcut: Qwen's own chat format with the thinking step left empty, 10 to 100 times faster; another model family needs its own
        pics = "".join(f"[img-{i}]" for i in range(len(pngs)))
        body |= {"prompt": f"<|im_start|>user\n{pics}{prompt}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n", "raw": True,
                 "images": [base64.b64encode(p).decode() for p in pngs]}
        with web.open(urllib.request.Request("http://127.0.0.1:11434/api/generate", json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=180) as r:
            text = json.load(r)["response"]
        try:
            return json.loads(text)
        except ValueError:
            pass
    raise ValueError("no complete answer in 3 tries")


def read_label(model, pic):
    s = {"type": "object", "properties": {"kind": {"enum": ["text", "picture"]}, "content": {"type": "string"}}, "required": ["kind", "content"]}
    a = ask_ai(model, "This is one label or icon from a control panel. If it is text, give exactly the characters you see, including signs such as + or -. "
                      "If it is a picture, describe it in at most four words.", s, pic)
    return a["content"].strip() if a["kind"] == "text" else f"picture: {a['content'].strip()}"


def suggest_roles(model, names):
    kinds = {"panel": "the one plate that carries the buttons", "button": "push buttons", "display": "screens", "indicator": "warning or shift lights"}
    s = {"type": "object", "properties": {k: {"type": "array", "items": {"enum": names}} for k in kinds}, "required": list(kinds)}
    a = ask_ai(model, f"These are part names from a CAD file: {json.dumps(names)}. Sort them into " + ", ".join(f"{k} ({v})" for k, v in kinds.items())
               + ". Leave out every part that is none of these.", s)
    return {k: "^(" + "|".join(re.escape(n) for n in sorted(set(v))) + ")$" for k, v in a.items() if v}


def main(model, cfg_path, out):
    t0 = time.time()
    cfg = json.loads(cfg_path.read_text(encoding="utf8"))
    ai = cfg.get("offline_ai")
    out.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    work.mkdir(exist_ok=True)
    W = unit(cfg["view_axis"])
    V = unit([a - dot(cfg["up_axis"], W) * w for a, w in zip(cfg["up_axis"], W)])
    U = cross(V, W)
    uvw = lambda p: (dot(p, U), dot(p, V), dot(p, W))

    raw = RawIges(model)
    solids = raw.solids()
    design, ins, bodies = import_model(model, work)

    parts, copies = read_parts(solids, bodies, cfg["ignore_names"])
    role = {}
    for p in parts.values():
        if cfg.get("parts"):       # written by analyse.py; it lists every part to measure, so the name rules do not apply
            fixed = cfg["parts"].get(p["body"], {"name": p["name"], "role": None})
            p["name"], p["role"] = fixed["name"], fixed["role"]
        else:
            p["role"] = next((r for r, rx in cfg["roles"].items() if re.search(rx, p["name"])), None)
        if p["role"]:
            role.setdefault(p["role"], []).append(p)
    if len(role.get("panel", [])) != 1:
        names = sorted({p["name"] for p in parts.values()})
        hint = ""
        if ai:
            try:
                hint = f"\n\nSuggested by {ai} on this PC. Check it, then paste it into the config:\n" + json.dumps({"roles": suggest_roles(ai, names)}, indent=2)
            except (OSError, ValueError, KeyError) as x:
                hint = f"\n\nNo suggestion, the offline AI did not answer: {x}"
        sys.exit("config 'roles' must match exactly one panel. Try analyse.py, which finds the parts itself. Parts in this file:\n  " + "\n  ".join(names) + hint)

    used = [p for ps in role.values() for p in ps]
    snap = work / "geometry.json"
    code, log = cli("export-snapshot", design, "--out", snap, "--tolerance", CHORD, *[a for p in used for a in ("--body", p["body"])])
    if code:
        sys.exit("SolidCraft could not export the geometry:\n" + log)
    print(f"SolidCraft import and geometry: {time.time()-t0:.0f} s")
    geo = {b["name"]: b for b in json.loads(snap.read_text(encoding="utf8"))["bodies"]}

    def bbox3(pts):
        q = [uvw(p) for p in pts]
        return [min(p[k] for p in q) for k in range(3)] + [max(p[k] for p in q) for k in range(3)]

    for p in used:
        g = geo[p["body"]]
        p["geo"], p["P"] = g, [uvw(x) for x in g["positions"]]
        real = [e for e in g["edges"] if "between" in e["bounds"]]       # seams are not real edges
        p["curves"] = [([uvw(g["positions"][i]) for i in e["path"]], e["curve"]) for e in real]
        q = [x for c, _ in p["curves"] for x in c]
        p["box"] = [min(x[k] for x in q) for k in range(3)] + [max(x[k] for x in q) for k in range(3)]
        m = [min(x[k] for x in p["P"]) for k in range(3)] + [max(x[k] for x in p["P"]) for k in range(3)]
        p["bulge"] = max(abs(a - b) for a, b in zip(m, p["box"]))        # surface reaching past its own edges
        p["mesh_box"] = m
        if p["raw"]:
            p["raw_box"] = bbox3([x for f in p["raw"]["edges"] for de in f for x in raw.curve(de)])

    # ---------- panel ----------
    panel = role["panel"][0]
    P = panel["P"]
    flats = []
    for f in panel["geo"]["faces"]:
        T = f["triangles"]
        ws = [P[i][2] for t in T for i in t]
        if max(ws) - min(ws) > 1e-3:
            continue
        L = [[P[i][:2] for i in l] for l in loops_of(T)]
        A = sum(area2(l) for l in L)
        if A < 0 and panel["geo"]["closed"]:
            continue                                                      # faces away from the viewer
        flats.append({"w": ws[0], "loops": L if A > 0 else [l[::-1] for l in L], "area": abs(A)})
    main_face = max(flats, key=lambda f: f["area"])
    surf, outer = main_face["w"], max(main_face["loops"], key=lambda l: abs(area2(l)))
    outer_s = segs(outer)

    rows = []
    limits = cfg["limits"]

    def add(fid, kind, measure, value, method, raw_value=None, note="", unit_="mm"):
        lim = limits.get(f"{kind}.{measure}", {})
        lo, hi = lim.get("min"), lim.get("max")
        err = None if value is None or raw_value is None else value - raw_value
        if value is None:
            st = "NOT MEASURED"
        elif err is not None and abs(err) > RAW_TOL:
            st = "REVIEW"
            note = (note + "; " if note else "") + "SolidCraft and the raw file disagree"
        elif lo is None and hi is None:
            st = "NO LIMIT SET"
        else:
            st = "PASS" if (lo is None or value >= lo) and (hi is None or value <= hi) else "FAIL"
        rows.append({"id": fid, "type": kind, "measure": measure, "value": value, "unit": unit_, "method": method,
                     "raw_file_value": raw_value, "difference": err, "limit_min": lo, "limit_max": hi,
                     "limit_source": lim.get("source", ""), "status": st, "note": note})

    # ---------- solid parts: buttons, display, lights ----------
    items = []
    for r in ("button", "display", "indicator"):
        for p in sorted(role.get(r, []), key=lambda p: p["name"]):
            b, rb = p["box"], p.get("raw_box")
            it = {"id": p["name"], "kind": r, "box": [b[0], b[1], b[3], b[4]], "c": ((b[0]+b[3])/2, (b[1]+b[4])/2), "p": p}
            it["segs"] = [(a[:2], c[:2]) for pts, _ in p["curves"] for a, c in zip(pts, pts[1:]) if math.dist(a[:2], c[:2]) > 1e-9]
            note, deep, m = "", "", p["mesh_box"]
            if p["bulge"] > RAW_TOL and max(abs(m[k] - b[k]) for k in (0, 1, 3, 4)) <= RAW_TOL:
                deep = f"SolidCraft's surface reaches {p['bulge']:.2f} past the part's edges in depth, a likely import fault; height taken from the edges"
            elif p["bulge"] > RAW_TOL:
                note = (f"import defect: SolidCraft's surface measures {m[3]-m[0]:.2f} x {m[4]-m[1]:.2f}, past its own edges; "
                        "size taken from the edges")
            R = lambda f: f(rb) if rb else None
            ex = "extent of the part's edge curves on the view plane"
            add(it["id"], r, "width", b[3] - b[0], ex, R(lambda q: q[3] - q[0]), note)
            add(it["id"], r, "height", b[4] - b[1], ex, R(lambda q: q[4] - q[1]), note)
            add(it["id"], r, "center_x", it["c"][0], "middle of the extent", R(lambda q: (q[0]+q[3])/2))
            add(it["id"], r, "center_y", it["c"][1], "middle of the extent", R(lambda q: (q[1]+q[4])/2))
            add(it["id"], r, "top_above_panel", b[5] - surf, "highest edge point minus the panel's main surface",
                R(lambda q: q[5] - surf), deep or note)
            rad = sorted({round(c["radius"], 4) for _, c in p["curves"] if c["type"] == "circle" and abs(dot(c["axis"], W)) > .999})
            it["round"] = len(rad) == 1 and abs(2*rad[0] - (b[3]-b[0])) < .01 and abs(2*rad[0] - (b[4]-b[1])) < .01
            add(it["id"], r, "outline_radius", rad[0] if rad else None, "exact radius of the outline's arc edges, smallest one",
                note="round outline" if it["round"] else "" if rad else "no arcs facing the viewer: sharp corners or freeform curves")
            items.append(it)
    buttons = [i for i in items if i["kind"] == "button"]
    for it in buttons:
        near = [l for f in flats for l in f["loops"] if inside(it["c"], l)]
        near = [l for l in near if box(l)[0] <= it["box"][0] + 1e-3 and box(l)[2] >= it["box"][2] - 1e-3]
        if near:
            l = min(near, key=lambda l: abs(area2(l)))
            hole = segs(l)
            lo = min(min(pt_seg(q, s) for s in hole) for q, _ in it["segs"])
            out_pts = [q for q, _ in it["segs"] if min(pt_seg(q, s) for s in hole) < lo + 3]
            hi = max(min(pt_seg(q, s) for s in it["segs"]) for q in l)
            add(it["id"], "button", "gap_min", lo, "smallest distance from the button outline to the opening around it")
            add(it["id"], "button", "gap_max", hi, "largest distance from the opening to the button outline")
            it["hole"] = l
        else:
            add(it["id"], "button", "gap_min", None, "", note="no opening found around the button")
        others = [o for o in buttons if o is not it]
        if others:
            g, n = nearest(it, others)
            c = math.dist(it["c"], next(o["c"] for o in others if o["id"] == n))
            add(it["id"], "button", "space_to_next_button", g, "free space between buttons, edge to edge, nearest button", note=n)
            add(it["id"], "button", "pitch_to_next_button", c, "centre to centre, same pair", note=n)
        add(it["id"], "button", "to_panel_edge", gap(it["segs"], outer_s), "edge to edge, to the panel's outer outline")

    # ---------- engraved or raised icons and lettering ----------
    d0, d1 = cfg["icon_depth_mm"]
    glyphs = []
    raw_faces = []
    if panel["raw"]:
        for f in panel["raw"]["edges"]:
            pts = [uvw(x) for de in f for x in raw.curve(de)]
            if pts and max(p[2] for p in pts) - min(p[2] for p in pts) < 1e-3:
                raw_faces.append((box(pts), pts[0][2]))
    for f in flats:
        if d0 <= abs(f["w"] - surf) <= d1:
            b = box([p for l in f["loops"] for p in l])
            rf = min((r for r in raw_faces if abs(r[1] - f["w"]) < 1e-3), default=None,
                     key=lambda r: sum(abs(x - y) for x, y in zip(r[0], b)))
            glyphs.append({"loops": f["loops"], "box": b, "depth": f["w"] - surf, "raw": rf, "segs": [s for l in f["loops"] for s in segs(l)]})
    # shapes closer than label_gap x the taller one belong to one icon or word
    label = list(range(len(glyphs)))
    for i, a in enumerate(glyphs):
        for j in range(i):
            b = glyphs[j]
            if box_gap(a["box"], b["box"]) <= cfg["label_gap"] * max(a["box"][3]-a["box"][1], b["box"][3]-b["box"][1]):
                label = [label[j] if x == label[i] else x for x in label]
    icons = []
    for k in dict.fromkeys(label):
        G = sorted((g for g, l in zip(glyphs, label) if l == k), key=lambda g: g["box"][0])
        b = box([(g["box"][0], g["box"][1]) for g in G] + [(g["box"][2], g["box"][3]) for g in G])
        icons.append({"glyphs": G, "box": b, "c": ((b[0]+b[2])/2, (b[1]+b[3])/2), "segs": [s for g in G for s in g["segs"]], "kind": "icon"})
    icons.sort(key=lambda i: (-round(i["c"][1]), i["c"][0]))
    for n, ic in enumerate(icons, 1):
        ic["id"] = f"ICON_{n}"
    for ic in icons:
        ic["text"], ic["ai"] = cfg["icon_names"].get(ic["id"], ""), False
        pic = label_png([l for g in ic["glyphs"] for l in g["loops"]], ic["box"])
        (work / f"{ic['id']}.png").write_bytes(pic)
        if ai and not ic["text"]:
            try:
                ic["text"], ic["ai"] = read_label(ai, pic), True
            except (ValueError, KeyError) as x:
                print(f"offline AI could not read {ic['id']}: {x}")
            except OSError as x:
                print(f"offline AI is not running, labels stay unnamed: {x}")
                ai = None
        b, G = ic["box"], ic["glyphs"]
        rb = box([p for g in G for p in ((g["raw"][0][0], g["raw"][0][1]), (g["raw"][0][2], g["raw"][0][3]))]) if all(g["raw"] for g in G) else None
        R = lambda f: f(rb) if rb else None
        add(ic["id"], "icon", "width", b[2]-b[0], "extent of the outline on the view plane", R(lambda q: q[2]-q[0]))
        add(ic["id"], "icon", "height", b[3]-b[1], "whole label, lowest to highest point", R(lambda q: q[3]-q[1]))
        hs = [g["box"][3]-g["box"][1] for g in G]
        add(ic["id"], "icon", "letter_height", letter_height(hs), "smallest height that two or more shapes in the label share",
            letter_height([g["raw"][0][3]-g["raw"][0][1] for g in G]) if rb else None,
            f"single shapes are {min(hs):.2f} to {max(hs):.2f} high" if max(hs) - min(hs) > RAW_TOL else "")
        add(ic["id"], "icon", "center_x", ic["c"][0], "middle of the extent", R(lambda q: (q[0]+q[2])/2))
        add(ic["id"], "icon", "center_y", ic["c"][1], "middle of the extent", R(lambda q: (q[1]+q[3])/2))
        add(ic["id"], "icon", "depth", statistics.mean(g["depth"] for g in G), "icon surface minus panel surface; negative is engraved",
            (statistics.mean(g["raw"][1] for g in G) - surf) if rb else None)
        for g in G:
            g["stroke"], g["even"] = stroke(g["loops"])
        ok = [g["stroke"] for g in G if g["even"] >= .5]
        why = f"derived from {len(ok)} of {len(G)} shapes; the others have no constant stroke"
        m = "median width across each shape, measured square to its outline"
        add(ic["id"], "icon", "stroke_min", min(ok) if ok else None, m, note=why)
        add(ic["id"], "icon", "stroke_max", max(ok) if ok else None, m, note=why)
        inner = [box_gap(a["box"], c["box"]) for a, c in zip(G, G[1:])]
        add(ic["id"], "icon", "shape_spacing_min", min(inner) if inner else None, "smallest gap between neighbouring letters or strokes",
            note="" if inner else "single shape")
        if buttons:
            g, n_ = nearest(ic, buttons)
            add(ic["id"], "icon", "to_button", g, "edge to edge, nearest button", note=n_)
        if len(icons) > 1:
            g, n_ = nearest(ic, [o for o in icons if o is not ic])
            add(ic["id"], "icon", "to_next_icon", g, "edge to edge, nearest icon", note=n_)
        add(ic["id"], "icon", "to_panel_edge", gap(ic["segs"], outer_s), "edge to edge, to the panel's outer outline")

    # ---------- distances asked for in the config ----------
    known = {i["id"]: i for i in items + icons}
    distances = []
    for a, b in cfg.get("distances", []):
        A, B, did = known.get(a), known.get(b), f"{a} to {b}"
        distances.append(did)
        lost = "" if A and B else "not in this model: " + ", ".join(n for n, i in ((a, A), (b, B)) if not i)
        for m, how, f in (("edge_gap", "shortest distance between the outlines, on the view plane", lambda: gap(A["segs"], B["segs"])),
                          ("center_distance", "centre to centre, on the view plane", lambda: math.dist(A["c"], B["c"])),
                          ("across", "centre to centre, sideways only", lambda: abs(A["c"][0] - B["c"][0])),
                          ("up", "centre to centre, up and down only", lambda: abs(A["c"][1] - B["c"][1]))):
            add(did, "distance", m, None if lost else f(), how, note=lost)
    (out / "labels.json").write_text(json.dumps({i["id"]: i["text"] for i in icons}, indent=1), encoding="utf8")

    # ---------- pictures ----------
    keep = {p["body"] for p in used}
    hide = [a for b in bodies if b["name"] not in keep for a in ("--body", b["name"] + ":opacity=0")]
    c3 = [sum(uv * ax[k] for uv, ax in zip(((panel["box"][0]+panel["box"][3])/2, (panel["box"][1]+panel["box"][4])/2, surf), (U, V, W))) for k in range(3)]
    size = max(panel["box"][3] - panel["box"][0], panel["box"][4] - panel["box"][1])
    cam = camera(W, V, c3, 1.88 * size)
    pic = ["--no-grid", "--no-axes", "--width", 1500, "--height", 950]
    jobs = {"whole_model.png": ["--view", "iso", *pic], "whole_front.png": ["--camera", json.dumps({**cam, "distance": 4.5 * size}), *pic],
            "panel.png": ["--camera", json.dumps(cam), *pic, *hide]}
    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(lambda j: cli("snapshot", design, "--out", out / j[0], *j[1]), jobs.items()))
    for (name, _), (code, log) in zip(jobs.items(), res):
        if code:
            print(f"picture {name} failed: {log[:300]}")

    # ---------- outputs ----------
    with open(out / "measurements.csv", "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.DictWriter(f, rows[0].keys())
        wr.writeheader()
        wr.writerows({k: (f"{v:.4f}" if isinstance(v, float) else v) for k, v in r.items()} for r in rows)
    info = {"model": model.name, "system": raw.system, "unit": raw.unit_name, "solids": len(solids), "bodies": len(bodies), "copies": copies,
            "parts": len(parts), "unmeasured": sorted({p["name"] for p in parts.values() if p["error"]}), "warnings": ins.get("warnings", []),
            "types": dict(raw.types), "unread": dict(raw.unread), "surf": surf, "seconds": time.time() - t0, "distances": distances}
    # parts whose surface reaches past their raw edges, over the whole model
    bad = []
    boxes = {b["name"]: b.get("bbox") for b in bodies}
    for p in parts.values():
        bb = boxes[p["body"]]
        if bb and p["raw"]:
            q = [x for f in p["raw"]["edges"] for de in f for x in raw.curve(de)]
            if q:
                d = max(max(abs(bb["min"][k] - min(x[k] for x in q)), abs(bb["max"][k] - max(x[k] for x in q))) for k in range(3))
                if d > .1:
                    bad.append((p["name"], d, [bb["max"][k]-bb["min"][k] for k in range(3)], [max(x[k] for x in q)-min(x[k] for x in q) for k in range(3)]))
    info["bad"] = sorted(bad, key=lambda x: -x[1])
    write = lambda: (out / "report.html").write_text(report(info, rows, items, icons, outer, flats, main_face, out, cfg), encoding="utf8")
    write()
    names = {i["id"]: i["p"]["body"] for i in items if i["kind"] == "button"}
    r = subprocess.run([sys.executable, "-I", Path(__file__).with_name("validate.py"), out, panel["body"], json.dumps([U, V, W]), *[f"{k}={v}" for k, v in names.items()]], capture_output=True, text=True)
    print("second check with SolidCraft's Measure command:", "done" if r.returncode == 0 else "FAILED\n" + r.stderr[-500:])
    write()
    st = collections.Counter(r["status"] for r in rows)
    chk = [abs(r["difference"]) for r in rows if r["difference"] is not None]
    print(f"{len(items)} parts and {len(icons)} icons ({len(glyphs)} shapes), {len(rows)} measurements in {time.time()-t0:.0f} s")
    print("status:", dict(st), "| checked against the raw file:", len(chk), "largest difference", f"{max(chk):.5f} mm" if chk else "-")
    return info, rows, items, icons


def drawing(items, icons, outer, main_face, flats):
    """Labelled outline drawing of what was measured, straight from the measured curves."""
    x0, y0, x1, y1 = box(outer + [q for i in items for q in ((i["box"][0], i["box"][1]), (i["box"][2], i["box"][3]))])
    m = 8
    path = lambda l: "M" + "L".join(f"{p[0]:.3f} {-p[1]:.3f}" for p in l) + "Z"
    s = [f'<svg viewBox="{x0-m:.2f} {-y1-m:.2f} {x1-x0+2*m:.2f} {y1-y0+2*m:.2f}" role="img" aria-label="Measured outlines with IDs">']
    s.append(f'<path class="pan" fill-rule="evenodd" d="{"".join(path(l) for l in main_face["loops"])}"/>')
    for i in items:
        s.append(f'<path class="{i["kind"]}" d="{"".join(f"M{a[0]:.3f} {-a[1]:.3f}L{b[0]:.3f} {-b[1]:.3f}" for a, b in i["segs"])}"/>')
        if i["kind"] != "indicator":
            s.append(f'<text x="{i["c"][0]:.2f}" y="{-i["c"][1]+.8:.2f}">{html.escape(i["id"])}</text>')
    for i in icons:
        b = i["box"]
        s.append(f'<path class="icon" fill-rule="evenodd" d="{"".join(path(l) for g in i["glyphs"] for l in g["loops"])}"/>')
        s.append(f'<rect class="bx" x="{b[0]-.5:.2f}" y="{-b[3]-.5:.2f}" width="{b[2]-b[0]+1:.2f}" height="{b[3]-b[1]+1:.2f}"/>')
        s.append(f'<text class="it" x="{i["c"][0]:.2f}" y="{-b[3]-1:.2f}">{i["id"]}</text>')
    return "".join(s) + "</svg>"


def report(info, rows, items, icons, outer, flats, main_face, out, cfg):
    e = html.escape
    val = {(r["id"], r["measure"]): r for r in rows}

    def table(ids, cols, first="ID"):
        cols = [c for c in cols if c not in cfg.get("hide_columns", [])]
        h = "".join(f"<th>{e(c.replace('_', ' '))}</th>" for c in cols)
        body = ""
        for i, extra in ids:
            body += f"<tr><th>{e(i)}{f'<small>{e(extra)}</small>' if extra else ''}</th>"
            for c in cols:
                r = val.get((i, c))
                if not r:
                    body += "<td>-</td>"
                    continue
                t = "not measured" if r["value"] is None else f"{r['value']:.2f}"
                body += f'<td class="{r["status"].split()[0].lower()}" title="{e(r["status"] + ". " + r["method"] + ". " + r["note"])}">{t}</td>'
            body += "</tr>"
        return f'<div class="scroll"><table><thead><tr><th>{first}</th>{h}</tr></thead><tbody>{body}</tbody></table></div>'

    def img(n, alt):
        p = out / n
        return f'<figure><img alt="{e(alt)}" src="data:image/png;base64,{base64.b64encode(p.read_bytes()).decode()}"><figcaption>{e(alt)}</figcaption></figure>' if p.exists() else ""

    st = collections.Counter(r["status"] for r in rows)
    chk = [r for r in rows if r["difference"] is not None]
    worst = max((abs(r["difference"]) for r in chk), default=0)
    judged = [r for r in rows if r["status"] in ("PASS", "FAIL", "REVIEW")]
    jr = "".join(f'<tr><th>{e(r["id"])}</th><td>{e(r["measure"].replace("_", " "))}</td><td>{r["value"]:.2f}</td><td>{"" if r["limit_min"] is None else r["limit_min"]}</td>'
                 f'<td>{"" if r["limit_max"] is None else r["limit_max"]}</td><td class="{r["status"].lower()}">{r["status"]}</td><td class="l">{e(r["limit_source"])}</td></tr>' for r in judged)
    vals = "".join(f'<tr><th>{e(r["id"])}</th><td>{e(r["measure"].replace("_", " "))}</td><td>{r["value"]:.4f}</td><td>{r["raw_file_value"]:.4f}</td><td>{r["difference"]:+.5f}</td></tr>'
                   for r in sorted(chk, key=lambda r: -abs(r["difference"]))[:12])
    defects = "".join(f"<tr><th>{e(n)}</th><td>{' x '.join(f'{x:.1f}' for x in a)}</td><td>{' x '.join(f'{x:.1f}' for x in b)}</td></tr>" for n, _, a, b in info["bad"])
    by_ai = [i["id"] for i in icons if i["ai"]]
    names = (f"<p>The words under {'the icon IDs' if len(by_ai) == len(icons) else e(', '.join(by_ai))} were read by {e(cfg['offline_ai'])}, an AI model running on this PC. "
             "Check them by eye. The AI only names labels, it does not measure.</p>" if by_ai else
             "<p>The words under the icon IDs were read by eye and typed into the config. The script finds shapes, it does not read them.</p>" if cfg["icon_names"] else "")
    notes = "".join(f"<li>{e(n)}</li>" for n in cfg.get("report_notes", []))
    second, vf = "", out / "validation.csv"
    if vf.exists() and vf.stat().st_mtime > (out / "work" / "model.sc").stat().st_mtime:
        head, *vr = csv.reader(open(vf, encoding="utf-8-sig"))
        second = ("<p>Spacing and stroke are not stored in the file, so they were measured again with SolidCraft's own Measure command:</p>"
                  '<div class="scroll"><table><thead><tr>' + "".join(f"<th>{e(h.replace('_', ' '))}</th>" for h in head) + "</tr></thead><tbody>"
                  + "".join(f"<tr><th>{e(x[0])}</th>" + "".join(f"<td>{e(c.replace('_', ' '))}</td>" for c in x[1:]) + "</tr>" for x in vr) + "</tbody></table></div>")
    empty = sorted({f'{r["type"]}.{r["measure"]}' for r in rows if r["status"] == "NO LIMIT SET"})
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HMI measurement report: {e(info['model'])}</title><style>
:root{{color-scheme:light}}body{{font:16px/1.5 Barlow,Bahnschrift,"DIN Alternate","Segoe UI",sans-serif;color:#161616;background:#fff;max-width:1240px;margin:0 auto;padding:36px max(3vw,18px)}}
h1{{font-size:42px;line-height:1.05;margin:0 0 10px;padding-top:18px;border-top:14px solid #ffe100}}h2{{font-size:28px;line-height:1.1;margin:48px 0 10px;border-top:2px solid #161616;padding-top:18px}}p,li{{max-width:75ch}}
.scroll{{overflow-x:auto}}table{{border-collapse:collapse;font-size:14px;font-variant-numeric:tabular-nums;margin:8px 0}}
th,td{{border-bottom:1px solid #e3e7ed;padding:6px 10px;text-align:right;vertical-align:top}}th:first-child,.l{{text-align:left}}thead th{{border-bottom:2px solid #161616;vertical-align:bottom}}
small{{display:block;font-weight:400;color:#566273}}.pass{{background:#e0f3e6}}.fail{{background:#fbdcd9;font-weight:600}}.review{{background:#fff0c9;font-weight:600}}.not{{color:#8a4b00}}
.key span{{padding:2px 8px;margin-right:8px;font-size:14px}}img{{width:100%;height:auto;border:1px solid #d5dbe3}}figure{{margin:12px 0}}figcaption{{font-size:14px;color:#566273}}
svg{{width:100%;height:auto;border:1px solid #d5dbe3;background:#fbfcfd}}svg path{{fill:none;stroke:#7b8794;stroke-width:.2}}svg .pan{{fill:#e4e4e0}}svg .button{{stroke:#161616;stroke-width:.4}}
svg .display{{stroke:#161616;stroke-width:.4}}svg .icon{{fill:#b3261e;stroke:none}}svg .bx{{fill:none;stroke:#b3261e;stroke-width:.12;stroke-dasharray:.6 .4}}
svg text{{font:2.1px system-ui;text-anchor:middle;fill:#0b3d73}}svg .it{{fill:#8c1d18}}.two{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}@media(max-width:700px){{.two{{grid-template-columns:1fr}}}}</style>
<h1>HMI measurement report</h1><p>{e(info['model'])}, exported from {e(info['system'])}, units {e(info['unit'])}. Measured in {info['seconds']:.0f} seconds.</p>
<p><b>{len([i for i in items if i['kind'] == 'button'])} buttons, {len(icons)} icons and labels, {len([i for i in items if i['kind'] not in ('button',)])} other parts, {len(rows)} measurements.</b>
{len(chk)} of them were checked against the raw IGES curves; the largest difference was {worst:.4f} mm.</p>
<p class="key"><span class="pass">{st['PASS']} pass</span><span class="fail">{st['FAIL']} fail</span><span class="review">{st['REVIEW']} review</span><span>{st['NO LIMIT SET']} no limit set</span><span class="not">{st['NOT MEASURED']} not measured</span></p>
<ul>{notes}</ul>
<h2>What was measured</h2>{drawing(items, icons, outer, main_face, flats)}<p>Drawn from the measured curves. Red: icons and labels. Black: buttons and display.</p>
<h2>Icons and labels</h2>{names}<p>All values in mm. X and Y are on the viewing plane, from the model's origin. <b>Height</b> is the whole label, from its lowest to its highest point. <b>Letter height</b> is one letter; if a label has two letter sizes, it is the smaller one. Hover over a value for how it was obtained.</p>
{table([(i['id'], i['text']) for i in icons], ['width', 'height', 'letter_height', 'stroke_min', 'stroke_max', 'center_x', 'center_y', 'depth', 'shape_spacing_min', 'to_button', 'to_next_icon', 'to_panel_edge'])}
<h2>Buttons</h2>{table([(i['id'], '') for i in items if i['kind'] == 'button'], ['width', 'height', 'outline_radius', 'center_x', 'center_y', 'top_above_panel', 'gap_min', 'gap_max', 'space_to_next_button', 'pitch_to_next_button', 'to_panel_edge'])}
<h2>Display and lights</h2>{table([(i['id'], '') for i in items if i['kind'] != 'button'], ['width', 'height', 'outline_radius', 'center_x', 'center_y', 'top_above_panel'])}
{"<h2>Extra distances</h2>" + table([(d, "") for d in info["distances"]], ["edge_gap", "center_distance", "across", "up"], "from and to") if info["distances"] else ""}
<h2>Pass and fail</h2><p>Only limits filled in the config are judged. These still have no limit: {e(', '.join(empty))}.</p>
<div class="scroll"><table><thead><tr><th>ID</th><th>measure</th><th>value</th><th>min</th><th>max</th><th>result</th><th class="l">limit from</th></tr></thead><tbody>{jr}</tbody></table></div>
<h2>Accuracy check</h2><p>The same sizes were calculated a second way, from the curves in the IGES text without SolidCraft. The 12 largest differences:</p>
<div class="scroll"><table><thead><tr><th>ID</th><th>measure</th><th>SolidCraft</th><th>raw file</th><th>difference</th></tr></thead><tbody>{vals}</tbody></table></div>
{second}<h2>Import problems found</h2><p>SolidCraft made {info['bodies']} bodies from {info['solids']} solids: {info['copies']} are repeat copies, which the script removed.
It could not calculate a volume for: {e(', '.join(info['unmeasured']) or 'none')}. For these parts SolidCraft's surface reaches past the part's own edges. That is usually an import fault, but a bulging surface can also do it, so look at them (overall X x Y x Z, mm):</p>
<div class="scroll"><table><thead><tr><th>part</th><th>SolidCraft surface</th><th>edges in the file</th></tr></thead><tbody>{defects or '<tr><td>none</td></tr>'}</tbody></table></div>
<p>For measured parts the script uses the edge curves, which came in correctly. {len(info['warnings'])} import warnings are in work/import_result.json.{' Curve types not read in the raw check: ' + e(str(info['unread'])) if info['unread'] else ''}</p>
<h2>Limits of this method</h2><ul>
<li>Icons are found only when they are real geometry: flat shapes, raised or engraved by {cfg['icon_depth_mm'][0]} to {cfg['icon_depth_mm'][1]} mm, parallel to the viewing plane. Icons on curved or tilted surfaces, printed icons (images) and icons drawn only as curves are not found.</li>
<li>Someone must name the panel, button and display parts and the viewing direction in the config, once per program or naming standard.</li>
<li>Letter height is the smallest height that at least two shapes in a label share. This skips single signs such as + and -, but also a single letter that is too small; the note in the CSV gives the smallest and largest shape. It means nothing for picture icons.</li>
<li>Stroke is worked out from the outline. Where a shape has no constant stroke it is left out, and the note in the CSV says so.</li>
<li>Surface feel, reflections, readability and meaning are not judged.</li></ul>
<h2>The model</h2><div class="two">{img('whole_front.png', 'Whole model in SolidCraft. Badly imported parts, such as the handles, are visible here.')}{img('whole_model.png', 'Whole model, three-quarter view')}</div>{img('panel.png', 'Measured parts in full colour, everything else faded')}
</html>"""


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3]))
