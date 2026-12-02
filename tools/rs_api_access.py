"""Check how a RayStation script writes to the API before running it in RayStation.

`members` lists the properties of the exported objects with the access their
RayStation help states, "(get)" or "(get/set)". The probe of 2026-11-23 agreed
with the help for every property it could write back, but the help is not the
whole story: `Beam.BeamMU` is "(get)" and the probe was refused ("cannot be
mutated directly") on an existing beam, yet `BeamMU = ...` worked on a beam just
made by CreatePBSIonBeam. So each property also shows what RayStation logs or
RaySearch scripts showed (OBSERVED),
and what tools/probe_raystation.py with SETTERS found in RayStation (rs_api/observed_access.json,
when present: "settable" and "changed" count as settable, "read-only" and
"refused" are flagged even when the help says "(get/set)").

`audit SCRIPT...` lists, per script, every assignment to an API property and
every API method call with its keyword arguments, and flags:
  - properties the help marks "(get)" with no observation that they can be set,
  - keywords the method's help does not list,
  - sentences of the method's help that restrict its arguments (e.g.
    CreatePBSIonSegment: SpotPositions "not scannedFieldSize/SpotSpacing"),
  - refusals RayStation showed for the method (OBSERVED_CALLS).
An assignment is matched by property name, so `x.Name = ...` is checked against
every object with a Name; a line comment `# rs-api: <object path>` (e.g.
`# rs-api: Case.Examinations[0]`) says which object the line writes, and only
that one is checked for it.
It never imports or runs the script. Data: rs_api/api_catalog.json (object help in
`sources`, methods in `members`). Exit status 1 when anything is flagged.
"""
import argparse
import ast
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_CATALOG = Path(__file__).resolve().parents[1] / "rs_api" / "api_catalog.json"
DEFAULT_OBSERVED = DEFAULT_CATALOG.with_name("observed_access.json")
DEFAULT_HINTS = Path(__file__).resolve().parents[1] / "src" / "rs_emulator" / "data" / "v2025_hints.json"
SETTABLE_RESULTS = ("settable", "changed")
REFUSED_RESULTS = ("read-only", "refused")

# What RayStation (or RaySearch's own scripts) showed, keyed by (object path, property). Add entries as runs show more.
OBSERVED = {
    ("BeamSet.Beams[0]", "BeamMU"): ("settable on a beam just made by CreatePBSIonBeam: `BeamMU = ...` completed "
                                     "and the copy check matched it (machine override, RayStation log 2026-11-23); "
                                     "the probe of the same day was refused on an existing beam"),
    ("BeamSet.Beams[0].Segments[0].Spots", "Positions"): ("settable: the clinical corpus/RS_scripts_ex/4DDD.py and "
                                                          "RaySearch's 'Line Scanning - line segment adjustment.py' "
                                                          "assign it"),
}
# Refusals RayStation showed, keyed by method name: (keywords that together trigger it, or None when it depends on
# the data, not the keywords; message). A triggered refusal is flagged "!!", the others are shown as "??".
OBSERVED_CALLS = {
    "CreatePBSIonSegment": ({"SpotSpacing", "SpotPositions"}, ("'Allowed data combinations are ScannedFieldSize/"
                                                               "SpotSpacing or alternatively SpotPositions/(opt)"
                                                               "SpotWeights.'")),
    "AddEnergyLayerWithSpots": (None, "'Script not supported for machines with mlc' (G1_LS)"),
    "CopyBeamsFromBeamSet": (None, ("'The beam to copy must refer the same machine as the target Beam Set' "
                                    "(across machine versions)")),
    "CopyRoiGeometries": (None, ("'missing required arguments: TargetExaminationNamesToSkipAddedReg' when it is "
                                 "left out (rs_machine_override.py, 2026-11-24); always pass it")),
    "AddOptimizationFunction": (None, ("'It is not allowed to restrict to all beams individually without restricting "
                                       "to beam set' (4DDD batch, 2026-11-25): pass RestrictToBeamSet=<beam set "
                                       "label> with RestrictAllBeamsIndividually=True, as RayStation's own "
                                       "CopyOptimizationProblem does")),
    "ScriptableDicomExport": (None, ("'Physical dose type is not supported' for the Physical*Dose* lists of the "
                                     "4DDD proton beam sets (2026-11-25): their doses are RBE, export them with the "
                                     "Effective*Dose* lists; and 'Changes must be saved before export.'")),
    "CreatePBSIonBeam": (None, ("'The isocenter name must be unique within the treatment plan.' for an IsocenterData "
                                "Name that a beam of another beam set of the plan uses (tools/probe_line_weights.py, "
                                "2026-11-26); beams of one beam set share it")),
    "ComputeDose": (None, ("'Beam doses must be computed for IonMonteCarlo dose computations.' with "
                           "ComputeBeamDoses=False (tools/probe_line_weights.py, 2026-11-26); 'All line segments for "
                           "beam ... are not deliverable because line weights are outside machine limits' for a "
                           "weight-0 spot inside a line-scanning layer (tools/probe_phase_rebuild.py, 2026-11-26); "
                           "'Machine not found in database.' for a beam set (or its alternative plans) on a "
                           "deprecated machine version (rs_4ddd_start_phases.py, 2026-12-01): rebuild it on a "
                           "commissioned machine first (machine_problem, copy_plan_to_machine)")),
    "MapDose": (None, ("'The examination of the dose distribution does not match the structure registration "
                       "examination.' (2026-11-25, a 4DD_HDR group of an earlier run): the dose must be on the "
                       "target examination of the registration (help); check the registration's examinations")),
}
TARGET_MARK = re.compile(r"#\s*rs-api:\s*([\w.\[\]]+)")  # the object an assignment line writes
RESTRICTION = re.compile(r"\b(only|not|alternatively|must|cannot|either|combinations?|exclusive|ignored|required|"
                         r"shall)\b", re.IGNORECASE)
PARAMETER_START = re.compile(r"^\s*\w+ -\s")
START = time.perf_counter()
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
VERBOSE = False


def log(message):
    if VERBOSE:
        print("[rs_api_access %.2fs] %s" % (time.perf_counter() - START, message), file=sys.stderr)


def properties(catalog):
    """{(object path, property): (access, description)} from the object help in the catalog's sources."""
    found = {}
    for source in catalog["sources"]:
        path = source.get("path")
        lines = (source.get("documentation") or "").replace("\r", "").split("\n")
        for i, line in enumerate(lines):
            match = PROPERTY_LINE.match(line)
            if not (path and match):
                continue
            text = []
            for follow in lines[i + 1:]:
                if not follow.startswith(" |      "):
                    break
                text.append(follow[8:].strip())
            found[(path, match.group(1))] = (match.group(2), " ".join(text))
    log("%d properties from %d object help texts" % (len(found), len(catalog["sources"])))
    return found


def methods(catalog):
    """{method name: [(owner, documented argument names, documentation)]} from the catalog's members."""
    found = {}
    for member in catalog["members"]:
        if member["kind"] == "method":
            names = [a["name"] for a in member.get("arguments") or []]
            found.setdefault(member["name"], []).append((member["owner"], names, member.get("documentation") or ""))
    return found


def restrictions(documentation, keywords, width=160):
    """Parts of a method's help that restrict its arguments: its description, and the 'Argument - text'
    entries of the keywords passed; each shortened to width characters."""
    parts = [[None]]
    for line in documentation.replace("\r", "").split("\n"):
        if PARAMETER_START.match(line):
            parts.append([line.split("-")[0].strip()])
        parts[-1].append(line.strip())
    texts = [" ".join(p[1:]) for p in parts if p[0] is None or p[0] in keywords]
    return [t if len(t) <= width else t[:width - 3] + "..." for t in texts if RESTRICTION.search(t)]


def load_observed(path):
    """{(object path, property): text} from a tools/probe_raystation.py result run with SETTERS (its "setters"
    records; "results" in files of the earlier setter probe), for settable and refused properties (other results
    say nothing about access)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    found = {(r["path"], r["name"]): "%s (probe %s)%s" % (r["result"], data.get("probed", "?"),
                                                          ": " + r["detail"] if r["detail"] else "")
             for r in data.get("setters") or data.get("results") or []
             if r["result"] in SETTABLE_RESULTS + REFUSED_RESULTS}
    log("%d observations from %s" % (len(found), path))
    return found


def access_note(key, access):
    """'' when a property can be set (OBSERVED, else the help), else why it is flagged."""
    seen = OBSERVED.get(key, "")
    if seen:
        return "" if seen.startswith(SETTABLE_RESULTS) else "RayStation: " + seen
    return "" if access != "get" else "help marks it (get); no observation that it can be set"


def required_in_v2025(path):
    """{method name: arguments every same-named v2025 hint requires} from tools/build_v2025_hints.py's file."""
    found = {}
    for methods in json.loads(path.read_text(encoding="utf-8"))["types"].values():
        for name, hint in methods.items():
            if hint["status"] == "same":
                required = {a for a, spec in hint["arguments"].items() if spec["required"]}
                found[name] = found[name] & required if name in found else required
    return found


def audit(source, filename, props, calls, required=None):
    """Report lines for one script, and whether anything is flagged."""
    by_name = {}
    for (path, name), value in props.items():
        by_name.setdefault(name, []).append((path, value))
    tree = ast.parse(source, filename=filename)
    assigned, called = {}, {}
    for node in ast.walk(tree):
        targets = node.targets if isinstance(node, ast.Assign) else \
            [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else []
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr in by_name:
                assigned.setdefault(target.attr, []).append(node.lineno)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in calls:
            keywords = tuple(sorted(k.arg for k in node.keywords if k.arg))
            called.setdefault((node.func.attr, keywords), []).append(node.lineno)
    log("%s: %d property names assigned, %d call shapes" % (filename, len(assigned), len(called)))
    marks = {n: m.group(1) for n, line in enumerate(source.splitlines(), start=1) for m in [TARGET_MARK.search(line)]
             if m}
    report, flagged = ["== %s" % filename], False
    for name, all_lines in sorted(assigned.items()):
        paths = {path for path, _ in by_name[name]}
        unknown = sorted(n for n in all_lines if marks.get(n, next(iter(paths))) not in paths)
        if unknown:
            flagged = True
            report.append("!! set  %s.%s lines %s: no such property in the catalog"
                          % (marks[unknown[0]], name, ",".join(map(str, unknown))))
        for path, (access, _) in by_name[name]:
            lines = [n for n in all_lines if marks.get(n, path) == path]  # a marked line: its object only
            if not lines:
                continue
            note = access_note((path, name), access)
            flagged |= bool(note)
            seen = OBSERVED.get((path, name), "")
            report.append("%s set  %s.%s (%s) lines %s%s" % ("!!" if note else "ok", path, name, access,
                                                              ",".join(map(str, lines)),
                                                              "\n      " + (note or seen) if note or seen else ""))
    for (name, keywords), lines in sorted(called.items()):
        documented = {a for _, names, _ in calls[name] for a in names}
        unknown = [k for k in keywords if documented and k not in documented]
        notes = ["keywords not in the help: %s" % ", ".join(unknown)] if unknown else []
        notes += ["help: %s" % s for s in sorted({s for _, _, doc in calls[name] for s in restrictions(doc, keywords)})]
        trigger, message = OBSERVED_CALLS.get(name, (None, ""))
        refused = trigger is not None and trigger <= set(keywords)
        if message:
            notes.append("RayStation%s: %s" % (" refuses these keywords" if refused else "", message))
        absent = sorted((required or {}).get(name, set()) - set(keywords))
        if absent:
            notes.append("v2025 typing requires %s (a hint: another RayStation version)" % ", ".join(absent))
        bad = bool(unknown) or refused
        flagged |= bad
        report.append("%s call %s(%s) lines %s" % ("!!" if bad else ("??" if notes else "ok"), name,
                                                   ", ".join(keywords), ",".join(map(str, lines))))
        report += ["      " + n for n in notes]
    return report, flagged


def main(argv=None):
    global VERBOSE
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-v", "--verbose", action="store_true",
                        default=os.environ.get("RS_API_ACCESS_VERBOSE") == "1",
                        help="progress on stderr (also RS_API_ACCESS_VERBOSE=1)")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--observed", type=Path, default=DEFAULT_OBSERVED,
                        help="a probe_raystation.py result run with SETTERS (used when the file exists)")
    parser.add_argument("--hints", type=Path, default=DEFAULT_HINTS,
                        help="build_v2025_hints.py output: v2025's required arguments as ?? notes (when it exists)")
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("members", help="list properties with their access")
    listing.add_argument("--owner", default="", help="regex on the object path, e.g. 'Beams\\[0\\]$'")
    listing.add_argument("--access", choices=("get", "get/set", "set"))
    check = sub.add_parser("audit", help="check scripts' assignments and calls")
    check.add_argument("scripts", nargs="+", type=Path)
    args = parser.parse_args(argv)
    VERBOSE = args.verbose
    log("catalog %s" % args.catalog)
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    props = properties(catalog)
    if args.observed.exists():
        for key, text in load_observed(args.observed).items():
            OBSERVED.setdefault(key, text)  # entries written here, from real use, win
    if args.command == "members":
        for (path, name), (access, text) in sorted(props.items()):
            if re.search(args.owner, path) and args.access in (None, access):
                seen = OBSERVED.get((path, name))
                print("%-45s %-28s %-8s %s%s" % (path, name, access, text[:90], "\n" + " " * 84 + seen if seen else ""))
        return 0
    calls = methods(catalog)
    flagged = False
    required = required_in_v2025(args.hints) if args.hints.exists() else None
    for script in args.scripts:
        report, bad = audit(script.read_text(encoding="utf-8"), str(script), props, calls, required)
        print("\n".join(report))
        flagged |= bad
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main())
