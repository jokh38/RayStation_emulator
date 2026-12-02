"""Derive argument hints for the captured contracts from RaySearch's typed v2025 API in a probe result.

tools/probe_raystation.py copies the installed raystation.v2025 package (RayStation 2023B's Python had 17.0.0.0,
2026-11-27) into its result. Its `typing` variant declares each command's keyword arguments as a TypedDict
(`Required`/`NotRequired`, a type) and a return type. That is RayStation v2025, not the clinic's 2023B, so a hint
is written only for a contract command whose argument names are the same there; the others are listed as
"different" (with the names added and missing in v2025) or "absent". Hints are never enforced by the emulator.

    uv run python tools/build_v2025_hints.py rs_api/probes/rs_probe_<date>_<time>.json
"""
import argparse
import ast
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "src" / "rs_emulator" / "data" / "contracts.json"
OUTPUT = ROOT / "src" / "rs_emulator" / "data" / "v2025_hints.json"
PREFIX = "raystation/v2025/typing/"  # the clinical variant; development/ and research/ add non-clinical members
VERBOSE = os.environ.get("BUILD_V2025_HINTS_VERBOSE") == "1"
START = time.perf_counter()


def log(message):
    if VERBOSE:
        print("[build_v2025_hints %.1fs] %s" % (time.perf_counter() - START, message), file=sys.stderr)


def unwrap(text):
    """(required, type) of a TypedDict field annotation: NotRequired[T] is optional, Required[T] or T required."""
    for wrapper, required in (("NotRequired[", False), ("Required[", True)):
        if text.startswith(wrapper) and text.endswith("]"):
            return required, text[len(wrapper):-1]
    return True, text


def class_methods(text):
    """{(class, method): {"arguments": {name: {required, type}}, "returns": text}} of one stub file."""
    tree = ast.parse(text)
    segment = lambda node: ast.get_source_segment(text, node)
    found = {}
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        typed = {}
        for node in cls.body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("__") and node.name.endswith("Args__"):
                typed[node.name[2:-6]] = {f.target.id: dict(zip(("required", "type"), unwrap(segment(f.annotation))))
                                          for f in node.body
                                          if isinstance(f, ast.AnnAssign) and isinstance(f.target, ast.Name)}
        for node in cls.body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                found[(cls.name, node.name)] = {"arguments": typed.get(node.name, {}),
                                                "returns": segment(node.returns) if node.returns else None}
    return found


def build(probe, contracts):
    """The hints document: per contract type and command, a v2025 hint or why there is none."""
    sources = {k: v for k, v in probe["sources"].items() if k.startswith(PREFIX) and k.endswith(".py") and v}
    if not sources:
        raise SystemExit("the probe result holds no %s files (run tools/probe_raystation.py after 8663779)" % PREFIX)
    typed = {}
    for key in sorted(sources):
        typed.update(class_methods(sources[key]))
    log("%d stub files, %d typed methods" % (len(sources), len(typed)))
    owners = {}
    for (cls, method) in sorted(typed):
        owners.setdefault(method, []).append(cls)
    packages = dict(map(tuple, probe.get("hints", {}).get("python", {}).get("packages") or []))
    digest = hashlib.sha256("".join(sources[k] for k in sorted(sources)).encode("utf-8")).hexdigest()
    types = {}
    for kind, spec in sorted(contracts["types"].items()):
        for method, contract in sorted(spec["methods"].items()):
            ours = set(contract["parameters"] or [])
            same = [c for c in owners.get(method, []) if set(typed[(c, method)]["arguments"]) == ours]
            if same:
                hint = dict(status="same", v2025_classes=same, **typed[(same[0], method)])
                if any(typed[(c, method)] != typed[(same[0], method)] for c in same[1:]):
                    hint["note"] = "the v2025 classes differ in types or requiredness; the first is shown"
            elif method in owners:
                theirs = set(typed[(owners[method][0], method)]["arguments"])
                hint = {"status": "different", "v2025_classes": owners[method],
                        "added_in_v2025": sorted(theirs - ours), "missing_in_v2025": sorted(ours - theirs)}
            else:
                hint = {"status": "absent"}
            types.setdefault(kind, {})[method] = hint
    return {"schema_version": 1,
            "source": {"probe": probe.get("probed"), "package": "raystation.v2025 " + packages.get(
                "raystation.v2025", "?"), "variant": PREFIX, "stub_files": len(sources), "sha256": digest},
            "scope": "Hints from RayStation v2025's typed API for the clinic's 2023B contracts: same argument names "
                     "only; requiredness and types are not observed in 2023B and are never enforced.",
            "types": types}


def main(argv=None):
    global VERBOSE
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("probe", type=Path, help="a tools/probe_raystation.py result")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("-v", "--verbose", action="store_true", default=VERBOSE,
                        help="progress on stderr (also BUILD_V2025_HINTS_VERBOSE=1)")
    args = parser.parse_args(argv)
    VERBOSE = args.verbose
    log("probe %s" % args.probe)
    result = build(json.loads(args.probe.read_text(encoding="utf-8")),
                   json.loads(CONTRACTS.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    counts = {}
    for methods in result["types"].values():
        for hint in methods.values():
            counts[hint["status"]] = counts.get(hint["status"], 0) + 1
    print("%s: %s" % (args.output, ", ".join("%s %d" % kv for kv in sorted(counts.items()))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
