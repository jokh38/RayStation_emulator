"""Derive names and access contracts from a local capture; omit runtime values/docs.

    uv run python tools/build_rs_contracts.py rs_api/api_catalog.json --census rs_api/probes/rs_probe_<date>_<time>.json ...

--census adds the types the census section of tools/probe_raystation.py results met (any number of results, each
from another patient or machine), named as census_names says, to the 19 captured types.
"""
import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

TYPES = {
    "Patient": "Patient", "Case": "Case", "Plan": "Plan", "BeamSet": "BeamSet",
    "Examination": "Examination", "PatientDB": "PatientDB", "MachineDB": "MachineDB",
    "ClinicDB": "ClinicDB", "Case.PatientModel": "PatientModel",
    "Case.Examinations[0]": "Examination", "Plan.BeamSets[0]": "BeamSet",
    "BeamSet.Beams[0]": "Beam", "BeamSet.Beams[0].Segments[0]": "Segment",
    "BeamSet.Beams[0].Segments[0].Spots": "Spots",
    "BeamSet.FractionDose": "FractionDose", "Plan.TreatmentCourse.TotalDose": "TotalDose",
    "Case.PatientModel.RegionsOfInterest[0]": "Roi",
    "Case.PatientModel.StructureSets[0].RoiGeometries[0]": "RoiGeometry",
    "Plan.PlanOptimizations[0]": "PlanOptimization",
    "Plan.PlanOptimizations[0].OptimizationParameters": "OptimizationParameters",
    "Plan.VerificationPlans[0]": "VerificationPlan",
}


V2025 = "raystation/v2025/typing/"  # the clinical variant of RaySearch's typed v2025 API in a probe's sources
CENSUS_MATCH = 0.5  # least Jaccard similarity of dir() names for a census type to take a v2025 class name
# Emulator type names (src/rs_emulator/model.py) a census type takes when it has all of these members: those the
# emulator listed from the scripts' evidence before the census (EquipmentInfo.SetImagingSystemReference: copy_CT.py
# and the override run of 2026-11-24; prescriptions: CHART_QA_2026.py, DVHs.py, tools/probe_ambiguous.py; optimization
# functions: RaySearch's sg5_copy_optimization_functions.py; ComparisonOfRoiGeometries: Tomita et al.,
# doi:10.7759/cureus.81307, and wrssc/ray_scripts). A set that several census types have names none of them.
EMULATOR_NAMES = {
    "EquipmentInfo": {"SetImagingSystemReference", "FrameOfReference", "ImagingSystemReference"},
    "Prescription": {"PrimaryPrescriptionDoseReference", "PrescriptionDoseReferences"},
    "PrescriptionDoseReference": {"OnStructure", "PrescriptionType", "DoseValue", "DoseVolume",
                                  "RelativePrescriptionLevel"},
    "Objective": {"ConstituentFunctions"},
    "OptimizationFunction": {"DoseFunctionParameters", "ForRegionOfInterest", "UseRobustness",
                             "UseBeamSpecificForAllBeams"},
    "DoseFunctionParameters": {"DoseLevel", "PercentVolume", "EudParameterA", "Weight", "FunctionType"},
    "DoseFallOffParameters": {"HighDoseLevel", "LowDoseLevel", "LowDoseDistance", "AdaptToTargetDoseLevels",
                              "Weight"},
    "UniformityConstraintParameters": {"PercentStdDeviation", "Weight"},
    "StructureSet": {"ComparisonOfRoiGeometries"},
}
VERBOSE = os.environ.get("BUILD_RS_CONTRACTS_VERBOSE") == "1"
START = time.perf_counter()


def log(message):
    if VERBOSE:
        print("[build_rs_contracts %.1fs] %s" % (time.perf_counter() - START, message), file=sys.stderr)


def build(capture, types_by_path=None):
    """{"types": {name: {methods, properties}}, ...} of a capture's objects, named by types_by_path (TYPES)."""
    types_by_path = types_by_path or TYPES
    types = {name: {"methods": {}, "properties": {}} for name in sorted(set(types_by_path.values()))}
    for record in capture["members"]:
        owner = types_by_path.get(record["owner"])
        if not owner or record["source"]["method"] != "raystation_object_help":
            continue
        contract = {"parameters": [p["name"] for p in record["arguments"]]
                    if record.get("arguments") is not None else None,
                    "signature_status": record["signature_status"],
                    "requiredness": "unknown", "return_type": None}
        methods = types[owner]["methods"]
        if record["name"] in methods and methods[record["name"]] != contract:
            raise ValueError("Conflicting method observations: " + owner + "." + record["name"])
        methods[record["name"]] = contract
    for source in capture["sources"]:
        owner = types_by_path.get(source.get("path"))
        if not owner:
            continue
        for line in (source.get("documentation") or "").splitlines():
            match = re.fullmatch(r"\s*\| {4}([A-Za-z_]\w*) (?:\((get(?:/set)?)\)|-> (ScriptObject|ScriptCollection))\s*", line)
            if match:
                name, access, shape = match.groups()
                prop = {"readable": True, "writable": access == "get/set",
                        "kind": shape or "value", "type": None}
                old = types[owner]["properties"].get(name)
                if old is not None and old != prop:
                    raise ValueError("Conflicting property observations: " + owner + "." + name)
                types[owner]["properties"][name] = prop
    return {"schema_version": 1, "profile": "captured-connect",
            "rs_build": capture["environment"].get("rs_build", "unknown"),
            "capture_python": capture["environment"].get("python_version"),
            "scope": "Observed subset; not an authoritative complete RS API",
            "notes": "Names/access only. No patient values, raw help, object IDs or type guesses.",
            "types": types}


def v2025_members(sources):
    """{class: member names} of the typed raystation.v2025 classes in a probe's sources."""
    found = {}
    for key, text in sorted(sources.items()):
        if not (key.startswith(V2025) and key.endswith(".py") and text):
            continue
        for cls in (n for n in ast.parse(text).body if isinstance(n, ast.ClassDef)):
            found[cls.name] = ({n.name for n in cls.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")}
                               | {n.target.id for n in cls.body
                                  if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)})
    return found


def path_name(path):
    """A type name from a census path: its last attribute ("Machine:G2.Snouts[0]" -> "Snouts")."""
    return re.sub(r"\W", "_", re.sub(r"\[\d+\]$", "", path.split(".")[-1]))


def census_types(probes):
    """{dir tuple: census record} over the probes' census sections (the first probe's record of a type is kept),
    without the types that are one of the probe's objects section (the 19 captured types)."""
    found = {}
    for probe in probes:
        known = {tuple(o["dir"]) for o in probe["objects"].values() if o.get("dir")}
        for record in probe["census"]["types"]:
            key = tuple(record["dir"])
            if key not in known:
                found.setdefault(key, record)
    return found


def census_names(found, classes, taken=()):
    """{dir tuple: {name, path, v2025_class, match}}: an EMULATOR_NAMES name for the one type with all its members;
    else the best matching v2025 class (Jaccard similarity of member names, at least CENSUS_MATCH; the better match
    wins a class two types share); else the path's last attribute, numbered when that is taken too."""
    best = {}
    for key in found:
        names = set(key)
        best[key] = max(((len(names & m) / len(names | m), c) for c, m in sorted(classes.items()) if names | m),
                        default=(0.0, None))
    named, used = {}, set(taken)
    for name, members in sorted(EMULATOR_NAMES.items()):
        holders = [k for k in found if members <= set(k)]
        if len(holders) == 1 and name not in used:
            named[holders[0]] = name
            used.add(name)
    for key in sorted(found, key=lambda k: (-best[k][0], found[k]["path"])):
        if key in named:
            continue
        score, cls = best[key]
        name = cls if cls and score >= CENSUS_MATCH and cls not in used else path_name(found[key]["path"])
        base, number = name, 1
        while name in used:
            number += 1
            name = "%s_%d" % (base, number)
        named[key] = name
        used.add(name)
    return {key: {"name": named[key], "path": found[key]["path"], "v2025_class": best[key][1],
                  "match": round(best[key][0], 2)} for key in found}


def exporter():
    """tools/export_rs_api.py, loaded by path (tools/ is not a package)."""
    spec = importlib.util.spec_from_file_location("export_rs_api", Path(__file__).with_name("export_rs_api.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def census_contracts(probes, taken=()):
    """{name: {methods, properties, census: {path, v2025_class, match}}} of the census types of probes, parsed from
    their help as the captured types are (tools/export_rs_api.py from_probe, then build)."""
    found = census_types(probes)
    classes = {}
    for probe in probes:
        classes.update(v2025_members(probe.get("sources", {})))
    names = census_names(found, classes, taken)
    log("census: %d types from %d results, %d v2025 classes" % (len(found), len(probes), len(classes)))
    objects = {info["name"]: {"path": info["path"], "py_type": "PyScriptObject", "py_module": "connect.connect_cpython",
                              "help": found[key]["help"], "dir": list(key)} for key, info in names.items()}
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "census.json"
        source.write_text(json.dumps({"python": probes[0].get("python"), "objects": objects, "sources": {}}),
                          encoding="utf-8")
        exporter().from_probe(source, Path(folder) / "export")
        capture = json.loads((Path(folder) / "export" / "api_catalog.json").read_text(encoding="utf-8"))
    types = build(capture, {o["path"]: name for name, o in objects.items()})["types"]
    for info in names.values():
        types[info["name"]]["census"] = {k: info[k] for k in ("path", "v2025_class", "match")}
    return types


def main():
    global VERBOSE
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--census", type=Path, nargs="+", default=[],
                        help="tools/probe_raystation.py results whose census types are added")
    parser.add_argument("--output", type=Path, default=Path("src/rs_emulator/data/contracts.json"))
    parser.add_argument("-v", "--verbose", action="store_true", default=VERBOSE,
                        help="progress on stderr (also BUILD_RS_CONTRACTS_VERBOSE=1)")
    args = parser.parse_args()
    VERBOSE = args.verbose
    result = build(json.loads(args.capture.read_text(encoding="utf-8")))
    result["capture_sha256"] = hashlib.sha256(args.capture.read_bytes()).hexdigest()
    if args.census:
        probes = [json.loads(path.read_text(encoding="utf-8")) for path in args.census]
        added = census_contracts(probes, result["types"])
        result["types"].update(added)
        result["census"] = [{"probed": probe.get("probed"), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                            for probe, path in zip(probes, args.census)]
        print("Census types:", len(added))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("Contract types:", len(result["types"]))
    print("Methods:", sum(len(t["methods"]) for t in result["types"].values()))
    print("Properties:", sum(len(t["properties"]) for t in result["types"].values()))


if __name__ == "__main__":
    main()
