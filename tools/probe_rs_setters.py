"""Find out in RayStation which properties a script can set. Run it on a TEST patient only.

For every property listed in the RayStation help of the objects in TARGETS
("Name (get)" or "Name (get/set)"), it writes the property's current value back
(`obj.Name = obj.Name`) and records what happened:
  settable   - accepted, and reading it back gives the same value
  changed    - accepted, but the value read back differs (the patient changed)
  read-only  - refused with a read-only style error
  refused    - refused with another error (message kept)
  skipped    - the value is an object or collection, which cannot be written back as is
  unreadable - reading the property failed

It never saves. Writing a value back can still mark the patient modified or
invalidate doses, so close the patient WITHOUT saving afterwards.

Results go to OUTPUT_DIRECTORY (below; empty = a folder-selection popup), as
rs_setter_probe_<date>_<time>.txt (the table, one line per property, and a
summary; also printed to the RayStation output) and a .json of the same name.
They hold object paths, property names, outcomes and error messages, never
property values. Copy the .json to rs_api/observed_access.json; tools/rs_api_access.py
reads it.

Open a test patient with a plan whose current beam set has at least one beam
with an energy layer (a PBS beam set reaches Beams[0].Segments[0].Spots), then
run this file from RayStation. Set RS_SETTER_PROBE_VERBOSE=1 (or VERBOSE below)
to print every attempt.
"""
import datetime
import json
import os
import re
import sys
import time

OUTPUT_DIRECTORY = ""  # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
VERBOSE = os.environ.get("RS_SETTER_PROBE_VERBOSE") == "1"
TARGETS = (
    "Patient", "Case", "Plan", "BeamSet", "Examination",
    "Case.PatientModel", "BeamSet.Beams[0]", "BeamSet.Beams[0].Segments[0]",
    "BeamSet.Beams[0].Segments[0].Spots", "BeamSet.FractionDose", "Plan.TreatmentCourse.TotalDose",
    "Case.PatientModel.RegionsOfInterest[0]", "Case.PatientModel.StructureSets[0].RoiGeometries[0]",
    "Plan.PlanOptimizations[0]", "Plan.PlanOptimizations[0].OptimizationParameters",
)
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
READ_ONLY = re.compile(r"read.?only|can'?t set|cannot (be )?set|cannot be mutated|cannot assign|has no setter|"
                       r"not writable|no set method|property .* not settable", re.IGNORECASE)
START = time.perf_counter()


def log(message):
    if VERBOSE:
        print("[probe_rs_setters %.1fs] %s" % (time.perf_counter() - START, message))


def help_properties(obj):
    """[(name, access)] of the value properties in an object's RayStation help."""
    lines = (getattr(obj, "__doc__", None) or "").replace("\r", "").split("\n")
    return [(m.group(1), m.group(2)) for m in map(PROPERTY_LINE.match, lines) if m]


def has(obj, name):
    """hasattr that also survives RayStation objects, which raise KeyError for a missing attribute."""
    try:
        getattr(obj, name)
    except Exception:
        return False
    return True


def point(p):
    """{'x', 'y'[, 'z']} of a point-like object."""
    return dict({"x": p.x, "y": p.y}, **({"z": p.z} if has(p, "z") else {}))


def writable_form(value):
    """The value in a form a setter accepts, or raise TypeError for objects and collections."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    items = None
    if not isinstance(value, (bytes, dict)) and has(value, "__iter__"):
        try:
            items = list(value)
        except Exception:
            items = None  # e.g. a .NET DateTime or color: iterable in name only
    if items is not None and all(has(p, "x") and has(p, "y") for p in items):
        return [point(p) for p in items]
    if items is not None and all(v is None or isinstance(v, (bool, int, float, str)) for v in items):
        return items
    if has(value, "x") and has(value, "y"):
        return point(value)
    raise TypeError(type(value).__name__)


def probe_property(obj, name):
    """(result, detail) of writing the property's own value back."""
    try:
        value = writable_form(getattr(obj, name))
    except TypeError as error:
        return "skipped", "value is a %s" % error
    except Exception as error:
        return "unreadable", "%s: %s" % (type(error).__name__, error)
    try:
        setattr(obj, name, value)
    except Exception as error:
        message = "%s: %s" % (type(error).__name__, str(error).strip().split("\n")[0])
        return ("read-only" if READ_ONLY.search(message) else "refused"), message
    try:
        same = writable_form(getattr(obj, name)) == value
    except Exception as error:
        return "changed", "accepted, reading it back failed: %s" % error
    return ("settable", "") if same else ("changed", "accepted, but the value read back differs")


def resolve(roots, path):
    """The object at path ('BeamSet.Beams[0]'), starting from roots[first part]."""
    parts = path.split(".")
    obj = roots[parts[0]]
    for part in parts[1:]:
        name, index = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", part).groups()
        obj = getattr(obj, name)
        if index is not None:
            obj = obj[int(index)]
    return obj


def probe(roots, targets=TARGETS):
    """Result records for every help property of every target that can be reached."""
    results = []
    for path in targets:
        try:
            obj = resolve(roots, path)
        except Exception as error:
            results.append({"path": path, "name": None, "help_access": None, "result": "unreachable",
                            "detail": "%s: %s" % (type(error).__name__, error)})
            log("%s: unreachable (%s)" % (path, error))
            continue
        found = help_properties(obj)
        log("%s: %d properties" % (path, len(found)))
        for name, access in found:
            result, detail = probe_property(obj, name)
            results.append({"path": path, "name": name, "help_access": access, "result": result, "detail": detail})
            log("  %s.%s (%s): %s %s" % (path, name, access, result, detail))
    return results


def table(results):
    """One line per property: result, object path.property, help access, detail (tab separated)."""
    rows = ["result\tproperty\thelp\tdetail"]
    rows += ["%s\t%s\t%s\t%s" % (r["result"], "%s.%s" % (r["path"], r["name"]) if r["name"] else r["path"],
                                   r["help_access"] or "-", r["detail"]) for r in results]
    return "\n".join(rows)


def summary(results):
    lines = []
    for kind in ("settable", "changed", "read-only", "refused", "skipped", "unreadable", "unreachable"):
        names = ["%s.%s" % (r["path"], r["name"]) if r["name"] else r["path"] for r in results if r["result"] == kind]
        if names:
            lines.append("%s (%d): %s" % (kind, len(names), ", ".join(names[:12]) + (" ..." if len(names) > 12 else "")))
    return "\n".join(lines)


def ask(question):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askyesno("Probe RayStation setters", question, parent=root, default="no")
    finally:
        root.destroy()


def output_directory():
    """OUTPUT_DIRECTORY when set (it must exist), else a folder chosen in a popup ('' = cancelled)."""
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
        return filedialog.askdirectory(parent=root, title="Folder for the probe results", mustexist=True)
    finally:
        root.destroy()


def write_results(folder, results, now):
    """Write rs_setter_probe_<date>_<time>.txt (table and summary) and .json into folder; returns the
    two paths."""
    base = os.path.join(folder, "rs_setter_probe_" + now.strftime("%Y%m%d_%H%M%S"))
    probed = now.isoformat(timespec="seconds")
    with open(base + ".txt", "w", encoding="utf-8") as handle:
        handle.write("RayStation setter probe %s (Python %s)\n\n%s\n\n%s\n"
                     % (probed, sys.version.split()[0], table(results), summary(results)))
    with open(base + ".json", "w", encoding="utf-8") as handle:
        json.dump({"probed": probed, "python": sys.version.split()[0], "results": results}, handle, indent=1)
    return base + ".txt", base + ".json"


def main():
    from connect import get_current  # RayStation only
    if not ask("This writes every property of the open patient, case, plan, beam set and examination back "
               "with its own value, to learn which ones a script can set.\n\nUse a TEST patient. Nothing is "
               "saved; close the patient WITHOUT saving afterwards.\n\nContinue?"):
        return
    folder = output_directory()
    if not folder:
        return
    roots = {}
    for name in sorted({t.split(".")[0] for t in TARGETS}):
        try:
            roots[name] = get_current(name)
        except Exception as error:
            print("No current %s: %s" % (name, error))
    results = probe(roots)
    paths = write_results(folder, results, datetime.datetime.now())
    print(table(results))
    print()
    print(summary(results))
    print("Saved %s and %s. Close the patient WITHOUT saving." % paths)


if __name__ == "__main__":
    main()
