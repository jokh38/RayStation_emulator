"""Compare a converted plan's energy layers with its source plan. READ ONLY: it changes nothing.

After rs_machine_override.py, the converted plan showed line segments only in
its first layers, nearly all weight in the first layers and no line spacing.
This prints, for SOURCE_PLAN and COPY_PLAN (first beam set of each, beams in
order), per beam the MU and per layer: energy, RelativeWeight, the sum of the
spot weights and that sum's share of the beam, spot count, line count (rows of
equal y), spot grid spacing and line spacing mode. Then every property the
RayStation help lists for the beam, the first DUMP_LAYERS layers and their
Spots (and Spots.SpotsDelivery) of the first beam, side by side.

Open the patient (no saving needed), set the plan names below, run it from
RayStation. The report is printed and saved as probe_layer_copy_<date>_<time>.txt
in OUTPUT_DIRECTORY (empty = folder popup). It holds plan geometry and
weights, no patient names or IDs. Set PROBE_LAYER_COPY_VERBOSE=1 to print progress.
"""
import datetime
import os
import re
import sys

SOURCE_PLAN = "1st-Lung"
COPY_PLAN = "1st-Lung_new"
OUTPUT_DIRECTORY = ""  # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
DUMP_LAYERS = 4
VERBOSE = os.environ.get("PROBE_LAYER_COPY_VERBOSE") == "1"
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
COMPOSITE_LINE = re.compile(r"^ \|    (\w+) -> ScriptObject\s*$")


def log(message):
    if VERBOSE:
        print("[probe_layer_copy] " + message)


def read(obj, name):
    """obj.name, or the error as text (RayStation raises KeyError for a missing attribute)."""
    try:
        return getattr(obj, name)
    except Exception as error:
        return "<%s: %s>" % (type(error).__name__, error)


def text(value):
    """Short text of a value: numbers to 6 digits, lists as their length and first items."""
    if isinstance(value, float):
        return "%.6g" % value
    if isinstance(value, (bool, int, str)) or value is None:
        return str(value)
    try:
        items = list(value)
    except Exception:
        items = None
    if items is not None:
        return "list[%d] %s" % (len(items), ", ".join(text(v) for v in items[:3]) + (" ..." if len(items) > 3 else ""))
    if all(not str(read(value, a)).startswith("<") for a in ("x", "y")):
        return "(%s, %s)" % (text(read(value, "x")), text(read(value, "y")))
    return type(value).__name__


def help_names(obj, pattern=PROPERTY_LINE):
    lines = (getattr(obj, "__doc__", None) or "").replace("\r", "").split("\n")
    return [m.group(1) for m in map(pattern.match, lines) if m]


def side_by_side(title, source, copy):
    """Every help-listed value property of two objects, one line each, marking differences."""
    names = list(dict.fromkeys(help_names(source) + help_names(copy)))
    rows = ["-- %s" % title]
    for name in names:
        a, b = text(read(source, name)), text(read(copy, name))
        rows.append("%s %-40s source: %-30s copy: %s" % ("  " if a == b else "!!", name, a, b))
    return rows


def layer_rows(beam):
    """Per layer: (energy, RelativeWeight, weight sum, spot count, line count, spacing, line mode)."""
    rows = []
    for s in beam.Segments:
        spots = s.Spots
        weights = list(spots.Weights)
        ys = [round(p.y, 3) for p in spots.Positions]
        lines = 1 + sum(1 for a, b in zip(ys, ys[1:]) if a != b) if ys else 0
        rows.append((s.NominalEnergy, read(s, "RelativeWeight"), sum(weights), len(weights), lines,
                     read(spots, "SpotGridSpacing"), read(spots, "SpotLineSpacingMode")))
    return rows


def compare_beams(source_beam, copy_beam):
    out = ["", "== beam %s: MU source %s, copy %s" % (source_beam.Name, text(read(source_beam, "BeamMU")),
                                                     text(read(copy_beam, "BeamMU")))]
    src, cpy = layer_rows(source_beam), layer_rows(copy_beam)
    src_total = sum(r[2] for r in src) or 1.0
    cpy_total = sum(r[2] for r in cpy) or 1.0
    out.append("layer energy | RelWeight src/copy | weight sum src/copy | share of beam src/copy | "
               "spots src/copy | lines src/copy | spacing src/copy | line mode src/copy")
    for j in range(max(len(src), len(cpy))):
        a = src[j] if j < len(src) else (None,) * 7
        b = cpy[j] if j < len(cpy) else (None,) * 7
        out.append("%3d %s | %s / %s | %s / %s | %s / %s | %s / %s | %s / %s | %s / %s | %s / %s" % (
            j + 1, text(a[0]), text(a[1]), text(b[1]), text(a[2]), text(b[2]),
            text(a[2] / src_total if a[2] is not None else None), text(b[2] / cpy_total if b[2] is not None else None),
            text(a[3]), text(b[3]), text(a[4]), text(b[4]), text(a[5]), text(b[5]), text(a[6]), text(b[6])))
    return out


def report(case):
    source_set = case.TreatmentPlans[SOURCE_PLAN].BeamSets[0]
    copy_set = case.TreatmentPlans[COPY_PLAN].BeamSets[0]
    out = ["Layer copy probe %s: %s / %s vs %s / %s" % (datetime.datetime.now().isoformat(timespec="seconds"),
                                                      SOURCE_PLAN, source_set.DicomPlanLabel,
                                                      COPY_PLAN, copy_set.DicomPlanLabel)]
    out += side_by_side("beam set", source_set, copy_set)
    beams = list(zip(source_set.Beams, copy_set.Beams))
    for source_beam, copy_beam in beams:
        log("beam %s" % source_beam.Name)
        out += compare_beams(source_beam, copy_beam)
    if beams:
        source_beam, copy_beam = beams[0]
        out += [""] + side_by_side("beam %s" % source_beam.Name, source_beam, copy_beam)
        for j, (s, c) in enumerate(zip(list(source_beam.Segments)[:DUMP_LAYERS],
                                       list(copy_beam.Segments)[:DUMP_LAYERS]), start=1):
            out += side_by_side("beam %s layer %d" % (source_beam.Name, j), s, c)
            out += side_by_side("beam %s layer %d Spots" % (source_beam.Name, j), s.Spots, c.Spots)
            for name in help_names(s.Spots, COMPOSITE_LINE):
                out += side_by_side("beam %s layer %d Spots.%s" % (source_beam.Name, j, name),
                                    read(s.Spots, name), read(c.Spots, name))
    return "\n".join(out)


def output_directory():
    if OUTPUT_DIRECTORY:
        if not os.path.isdir(OUTPUT_DIRECTORY):
            raise SystemExit("OUTPUT_DIRECTORY does not exist: %s" % OUTPUT_DIRECTORY)
        return OUTPUT_DIRECTORY
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(parent=root, title="Folder for the layer copy probe", mustexist=True)
    finally:
        root.destroy()


def main():
    from connect import get_current  # RayStation only
    folder = output_directory()
    if not folder:
        return
    text_report = report(get_current("Case"))
    print(text_report)
    path = os.path.join(folder, "probe_layer_copy_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text_report + "\n")
    print("Saved %s" % path, file=sys.stderr)


if __name__ == "__main__":
    main()
