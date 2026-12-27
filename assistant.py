"""Change the measurements or the report by asking in plain words. Uses an offline AI on this PC.

usage: python -I assistant.py MODEL.igs config.json OUT_DIR ["request"] [--yes]
Without a request it keeps asking. Start offline_ai/start_ai.bat first, and run cas_measure.py once.

The AI only turns the request into one of the actions below. It never gives a measured number: those are
always read from measurements.csv. Nothing is changed before you say yes.
"""
import csv, json, re, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))    # -I leaves the script's own folder out
from cas_measure import ask_ai


def load(out):
    with open(out / "measurements.csv", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def interpret(request, cfg, rows, labels):
    ids = list(dict.fromkeys(r["id"] for r in rows if r["type"] != "distance"))
    measures = list(dict.fromkeys(r["measure"] for r in rows))
    meaning = {f'{r["type"]}.{r["measure"]}': r["method"] for r in rows if r["method"]}
    limits = sorted({f'{r["type"]}.{r["measure"]}' for r in rows})
    one = lambda do, **f: {"type": "object", "properties": {"do": {"const": do}, **f}, "required": ["do", *f]}
    some = lambda v: {"type": "array", "items": {"enum": v}}
    lim = {"anyOf": [{"type": "number"}, {"enum": ["keep", "none"]}]}
    text = {"type": "string"}
    schema = {"type": "object", "required": ["actions"], "properties": {"actions": {"type": "array", "minItems": 1, "items": {"anyOf": [
        one("show", items=some(ids), measures=some(measures), status=some(["PASS", "FAIL", "REVIEW", "NO LIMIT SET", "NOT MEASURED"])),
        one("set_limit", limit={"enum": limits}, min=lim, max=lim),
        one("measure_distance", start={"enum": ids}, end={"enum": ids}),
        one("rename_label", item={"enum": list(labels) or [""]}, text=text),
        one("hide_column", measure={"enum": measures}),
        one("unhide_column", measure={"enum": measures}),
        one("add_note", text=text),
        one("cannot", reason=text)]}}}}
    named = [f"{i} ({labels[i]})" if labels.get(i) else i for i in ids]
    prompt = f"""You control a tool that measures a CAD control panel. Turn the request into actions.
Parts: {', '.join(named)}
Measures, as type.measure (icon means a label or icon, indicator means a light):
{chr(10).join(f"{k}: {meaning.get(k, '')}" for k in limits)}
Actions:
show: look up results. Leave a list empty to mean all.
set_limit: change a pass/fail limit in mm. A range for the stroke needs two: icon.stroke_min with the min, icon.stroke_max with the max. Use "keep" for a side the request does not mention and "none" to remove a side.
measure_distance: add a new distance between two parts.
rename_label: correct the words of a label.
hide_column, unhide_column: leave a measure out of the report tables or bring it back.
add_note: add a sentence to the top of the report.
cannot: use this for everything else, such as a new kind of measurement, and when a part or number is unclear. Never guess.
Examples of requests and answers:
minimum button width 10 -> {{"actions":[{{"do":"set_limit","limit":"button.width","min":10,"max":"keep"}}]}}
label width must be 5 to 9 mm -> {{"actions":[{{"do":"set_limit","limit":"icon.width","min":5,"max":9}}]}}
no more limit on display height -> {{"actions":[{{"do":"set_limit","limit":"display.height","min":"none","max":"none"}}]}}
distance between the first two buttons -> {{"actions":[{{"do":"measure_distance","start":"BUTTON","end":"BUTTON_1"}}]}}
how wide is the display -> {{"actions":[{{"do":"show","items":["LCD"],"measures":["width"],"status":[]}}]}}
which results passed -> {{"actions":[{{"do":"show","items":[],"measures":[],"status":["PASS"]}}]}}
drop center x from the tables -> {{"actions":[{{"do":"hide_column","measure":"center_x"}}]}}
measure the weight of the panel -> {{"actions":[{{"do":"cannot","reason":"weight is not something this tool measures"}}]}}
increase the button limit -> {{"actions":[{{"do":"cannot","reason":"the request does not say which limit or what number"}}]}}
Request: {request}"""
    return ask_ai(cfg["offline_ai"], prompt, schema)["actions"]


def check(a, request):
    """Reason to refuse an action, or None. A limit must be a number the person really typed."""
    if a["do"] == "set_limit":
        if re.search(r"\d\s*(cm|m|in|inch|inches|ft|\"|%)(?![a-z])", request.lower()):
            return "limits are in mm, so give the number in mm"
        typed = {float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", request)}
        for side in ("min", "max"):
            if isinstance(a[side], (int, float)) and a[side] not in typed:
                return f"the AI came up with {a[side]}, which is not in your request. Give the limit in mm"
        if a["min"] == a["max"] == "keep":
            return "no new limit was given"
        if all(isinstance(a[s], (int, float)) for s in ("min", "max")) and a["min"] > a["max"]:
            return "the minimum is larger than the maximum"
    if a["do"] == "measure_distance" and a["start"] == a["end"]:
        return "both ends are the same part"
    return None


def describe(a, labels, meaning):
    n = lambda i: f"{i} ({labels[i]})" if labels.get(i) else i
    return {"set_limit": lambda: f"set the limit {a['limit']} ({meaning.get(a['limit'], 'no description')}): min {a['min']}, max {a['max']}",
            "measure_distance": lambda: f"measure from {n(a['start'])} to {n(a['end'])}",
            "rename_label": lambda: f"rename {n(a['item'])} to \"{a['text']}\"",
            "hide_column": lambda: f"hide the column {a['measure']}", "unhide_column": lambda: f"show the column {a['measure']} again",
            "add_note": lambda: f"add the note \"{a['text']}\""}[a["do"]]()


def apply(a, cfg, request):
    if a["do"] == "set_limit":
        old = cfg["limits"].get(a["limit"], {})
        new = {s: old.get(s) if a[s] == "keep" else None if a[s] == "none" else a[s] for s in ("min", "max")}
        cfg["limits"][a["limit"]] = {**new, "source": f"Set by request: {request}"}
    elif a["do"] == "measure_distance":
        if [a["start"], a["end"]] not in cfg.setdefault("distances", []):
            cfg["distances"].append([a["start"], a["end"]])
    elif a["do"] == "rename_label":
        cfg["icon_names"][a["item"]] = a["text"]
    elif a["do"] == "hide_column":
        cfg["hide_columns"] = sorted({*cfg.get("hide_columns", []), a["measure"]})
    elif a["do"] == "unhide_column":
        cfg["hide_columns"] = [m for m in cfg.get("hide_columns", []) if m != a["measure"]]
    elif a["do"] == "add_note":
        cfg.setdefault("report_notes", []).append(a["text"])


def show(rows, labels):
    for r in rows:
        name = f"{r['id']} {labels.get(r['id'], '')}".strip()
        lim = f"  (min {r['limit_min'] or '-'}, max {r['limit_max'] or '-'})" if r["limit_min"] or r["limit_max"] else ""
        print(f"  {name:<28} {r['measure'].replace('_', ' '):<22} {(r['value'] + ' ' + r['unit']) if r['value'] else 'not measured':<14} {r['status']}{lim}")


def handle(request, model, cfg_path, out, yes):
    cfg = json.loads(cfg_path.read_text(encoding="utf8"))
    rows, labels = load(out), json.loads((out / "labels.json").read_text(encoding="utf8"))
    changes = []
    for a in interpret(request, cfg, rows, labels):
        if a["do"] == "cannot":
            print("Cannot do that:", a["reason"])
        elif a["do"] == "show":
            hit = [r for r in rows if all(not a[k] or r[f] in a[k] for k, f in (("items", "id"), ("measures", "measure"), ("status", "status")))]
            print(f"{len(hit)} results:" if hit else "No results match.")
            show(hit, labels)
        elif why := check(a, request):
            print("Not done:", why + ".")
        else:
            changes.append(a)
    if not changes:
        return
    meaning = {f'{r["type"]}.{r["measure"]}': r["method"] for r in rows if r["method"]}
    print("Planned changes:", *(f"  - {describe(a, labels, meaning)}" for a in changes), sep="\n")
    if not yes and input("Make these changes and measure again? (y/n) ").strip().lower() != "y":
        print("Nothing changed.")
        return
    for a in changes:
        apply(a, cfg, request)
    shutil.copy2(cfg_path, cfg_path.with_suffix(".json.bak"))
    cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf8")
    r = subprocess.run([sys.executable, "-I", HERE / "cas_measure.py", model, cfg_path, out], capture_output=True, text=True)
    if r.returncode:
        shutil.copy2(cfg_path.with_suffix(".json.bak"), cfg_path)
        print("Measuring failed, so the old settings were put back:\n" + r.stderr[-800:])
        return
    old = {(x["id"], x["measure"]): (x["value"], x["status"]) for x in rows}
    diff = [x for x in load(out) if old.get((x["id"], x["measure"])) != (x["value"], x["status"])]
    print(f"Done. New report: {out / 'report.html'}\n{len(diff)} results are new or changed:")
    show(diff, labels)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--yes"]
    if len(args) not in (3, 4):
        sys.exit(__doc__)
    model, cfg_path, out = (Path(a).resolve() for a in args[:3])
    if not (out / "labels.json").exists():
        sys.exit("Run cas_measure.py once first.")
    if not json.loads(cfg_path.read_text(encoding="utf8")).get("offline_ai"):
        sys.exit("Set 'offline_ai' in the config to a model name, for example qwen3-vl:8b.")
    try:
        while request := args[3] if len(args) == 4 else input("\nWhat should I do? (Enter to stop) ").strip():
            try:
                handle(request, model, cfg_path, out, "--yes" in sys.argv)
            except (OSError, ValueError, KeyError) as x:
                print(f"The offline AI did not give a usable answer ({x}). Is start_ai.bat running?")
            if len(args) == 4:
                break
    except (EOFError, KeyboardInterrupt):
        pass
