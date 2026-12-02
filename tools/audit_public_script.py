"""Inventory attribute calls without importing or executing a RayStation script.

This is a triage tool, not a type checker. A matching name is not evidence
that the receiver, semantics, or offline handler are compatible.
"""
import argparse
import ast
import hashlib
import io
import json
import tokenize
from pathlib import Path

DEFAULT_CATALOG = (
    Path(__file__).resolve().parents[1] / "src" / "rs_emulator"
    / "data" / "contracts.json"
)


def audit(source, catalog, filename="<source>"):
    """Return a deterministic inventory. Never resolve imports or call targets."""
    encoding, _ = tokenize.detect_encoding(io.BytesIO(source).readline)
    tree = ast.parse(source.decode(encoding), filename=filename)
    by_name = {}
    for type_name, contract in catalog["types"].items():
        for method, signature in contract.get("methods", {}).items():
            by_name.setdefault(method, []).append((type_name, signature))

    calls = []
    roots = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if (isinstance(node.func, ast.Name) and node.func.id == "get_current" and node.args
                and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            roots.append(node.args[0].value)
        if not isinstance(node.func, ast.Attribute):
            continue
        name = node.func.attr
        keywords = sorted(item.arg for item in node.keywords if item.arg is not None)
        dynamic = any(item.arg is None for item in node.keywords) or any(
            isinstance(item, ast.Starred) for item in node.args
        )
        owners = []
        for owner, signature in sorted(by_name.get(name, ())):
            parameters = signature.get("parameters")
            undocumented = None if parameters is None else sorted(set(keywords) - set(parameters))
            owners.append({
                "type": owner,
                "signature_status": signature.get("signature_status"),
                "keywords_not_in_capture": undocumented,
            })
        calls.append({
            "line": node.lineno,
            "column": node.col_offset,
            "member": name,
            "keywords": keywords,
            "has_dynamic_arguments": dynamic,
            "name_matches": owners,
        })
    calls.sort(key=lambda call: (call["line"], call["column"]))
    return {
        "source_sha256": hashlib.sha256(source).hexdigest(),
        "catalog_profile": catalog.get("profile"),
        "declared_current_roots": sorted(set(roots)),
        "attribute_calls": calls,
        "limitations": (
            "Name matches only. Unmatched calls may be ordinary Python, dependencies, "
            "or uncaptured APIs. Property access and receiver types are not inferred; "
            "keyword mismatches are not proof of incompatibility."
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    args = parser.parse_args(argv)
    try:
        with args.catalog.open(encoding="utf-8") as handle:
            catalog = json.load(handle)
        report = audit(args.script.read_bytes(), catalog, str(args.script))
    except (OSError, SyntaxError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"audit failed: {exc}\n")
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
