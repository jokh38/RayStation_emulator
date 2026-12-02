#!/usr/bin/env python3
"""Export RayStation API metadata without calling planning/dose methods.

Standard library only; CPython 3.8+. Run main([...]) from an RS console, or
select this file in RS to choose an output folder in a popup.
"""

import argparse
import ast
import datetime
import hashlib
import importlib
import inspect
import json
import math
import os
import platform
import re
import sys
import tempfile
import time
import tokenize
from pathlib import Path

OUTPUT_DIRECTORY = None  # Leave unset for the folder-selection popup.
RS_BUILD = "unknown"  # Enter the exact RS version/build from About RayStation.
SCHEMA_VERSION = "1.0"
EXPORTER_VERSION = "0.2.2"
OBJECT_DOC_LIMIT = 2 * 1024 * 1024
RESULT_FILES = ("api_catalog.json", "api_reference.md", "coverage.json",
                "diagnostics.json", "manifest.json")

# Explicit reviewed object paths and method reads. No method below is called.
# Indexes sample one object, never enumerate patient/plan names as keys.
RUNTIME_TARGETS = (
    ("Patient", ("Save", "GetAlphabeticPatientName", "SetPatientInformation")),
    ("Case", ("AddNewPlan", "AddNewPlanFromBeamSets", "QueryPlanInfo", "LoadPlan",
              "CreateSummedDose", "AddCustomEvaluationDose", "MapDose",
              "ScriptableDicomExport", "EditCaseInformation")),
    ("Plan", ("SetCurrent", "AddNewBeamSet", "GetStructureSet",
              "GetTotalDoseStructureSet", "CreateAlternativePlan",
              "CopyBeamSetAndOptimizationProblemToCurrentPlan")),
    ("BeamSet", ("GetPlanningExamination", "CreatePBSIonBeam", "ComputeDose",
                 "ComputePerturbedDose", "SetDefaultDoseGrid", "BeamSetIdentifier",
                 "CreateDefaultIsocenterData", "AddRoiPrescriptionDoseReference")),
    ("Examination", ("GetAcquisitionDataFromDicom",)),
    ("PatientDB", ("QueryPatientInfo", "GetOptimizationFunctionTemplateInfo",
                   "GetClinicalGoalTemplateInfo", "LoadTemplateOptimizationFunctions",
                   "LoadTemplateClinicalGoals", "LoadTemplateColorMap")),
    ("MachineDB", ("GetTreatmentMachine",)),
    ("ClinicDB", ("GetSiteSettings",)),
    ("Case.PatientModel", ("CreateRoi", "CreatePoi", "CopyRoiGeometries",
                           "CreateHybridDeformableRegistrationGroup")),
    ("Case.Examinations[0]", ("GetAcquisitionDataFromDicom",)),
    ("Plan.BeamSets[0]", ("ComputeDose", "CreatePBSIonBeam")),
    ("BeamSet.Beams[0]", ("CreatePBSIonSegment", "GetNominalEnergy",
                          "GetFirstScattererParameters", "GetSSD")),
    ("BeamSet.Beams[0].Segments[0]", ("RemoveEnergyLayer",)),
    ("BeamSet.Beams[0].Segments[0].Spots", ("RemoveSpots",)),
    ("BeamSet.FractionDose", ("InterpolateDoseInPoint", "InterpolateDoseInPoints",
                            "GetDoseAtRelativeVolumes", "GetRelativeVolumeAtDoseValues",
                            "GetDoseStatistic", "GetDoseGridRoi", "SetDoseValues")),
    ("Plan.TreatmentCourse.TotalDose", ("InterpolateDoseInPoint", "InterpolateDoseInPoints",
                                      "GetDoseAtRelativeVolumes", "GetRelativeVolumeAtDoseValues",
                                      "GetDoseStatistic", "GetDoseGridRoi")),
    ("Case.PatientModel.RegionsOfInterest[0]", ("CreateExternalGeometry", "CreateRoiGeometryFromDose")),
    ("Case.PatientModel.StructureSets[0].RoiGeometries[0]", ("HasContours", "GetCenterOfRoi")),
    ("Plan.PlanOptimizations[0]", ("AddOptimizationFunction", "ApplyOptimizationTemplate",
                                 "RunOptimization")),
    ("Plan.PlanOptimizations[0].OptimizationParameters", ("SaveRobustnessParameters",)),
    ("Plan.VerificationPlans[0]", ("ScriptableQADicomExport",)),
)
SPECIAL_MEMBERS = {"__init__", "__getitem__", "__setitem__", "__iter__", "__len__", "__contains__"}
ROOTS = tuple(dict.fromkeys(path.split(".")[0] for path, _ in RUNTIME_TARGETS))


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def unknown_return():
    return {"status": "unknown", "type": None, "source": None}


def text_doc(value, limit=65536):
    if not isinstance(value, str):
        return None
    # RS embeds instance IDs and patient/plan labels in these generated headers.
    # Preserve the line so help-line provenance stays stable, but omit its values.
    value = re.sub(r"(?m)^[ \t]*<<ScriptObject\b[^\r\n]*",
                   "<<ScriptObject instance details omitted>>", value)
    return value[:limit]


def safe_literal(value):
    """Never call repr/str on runtime values, collections, or RS objects."""
    if value is None or type(value) in (str, bool, int):
        return {"known": True, "value": value}
    if type(value) is float and math.isfinite(value):
        return {"known": True, "value": value}
    return {"known": False, "reason": "nonprimitive default omitted"}


def annotation_name(value):
    if value is inspect.Signature.empty:
        return None
    if value is None or value is type(None):
        return "None"
    if isinstance(value, str):
        return value
    if inspect.isclass(value):
        return value.__module__ + "." + value.__qualname__
    # Typing objects need a richer adapter; avoid arbitrary repr execution.
    return None


def raystation_help_methods(documentation):
    """Split a ScriptObject help listing without reading any method objects."""
    if not documentation:
        return {}
    lines = [re.sub(r"^[ \t]*\| ?", "", line) for line in documentation.splitlines()]
    start = next((i + 1 for i, line in enumerate(lines)
                  if line.strip() == "Methods defined here:"), None)
    if start is None:
        return {}
    candidates = []
    for i in range(start, len(lines)):
        match = re.fullmatch(r"( *)([A-Za-z_]\w*)\(([^()]*)\)\s*", lines[i])
        if match:
            candidates.append((i, len(match[1]), match[2]))
    if not candidates:
        return {}
    indent = min(item[1] for item in candidates)
    end = len(lines)
    for i in range(start, len(lines)):
        line = lines[i]
        if len(line) - len(line.lstrip()) <= indent and re.match(
                r"(?:Data descriptors|Data and other attributes|Properties|Attributes)(?: defined here)?:", line.strip()):
            end = i
            break
    headers = [item for item in candidates if item[1] == indent and item[0] < end]
    result = {}
    for index, (line_number, _, name) in enumerate(headers):
        stop = headers[index + 1][0] if index + 1 < len(headers) else end
        block = "\n".join(line[indent:] if len(line) >= indent else ""
                          for line in lines[line_number:stop]).rstrip()
        result.setdefault(name, []).append({"documentation": block, "help_line": line_number + 1})
    return result


def raystation_sections(documentation):
    """Find explicit sections; indentation keeps nested parameter notes intact."""
    lines = documentation.splitlines()
    sections = {}
    headers = []
    for i, line in enumerate(lines):
        match = re.fullmatch(r"( *)(Parameters|Returns|Raises|Exceptions|Example|Examples|Notes|Warnings):\s*", line)
        if match:
            headers.append((i, len(match[1]), match[2]))
    if not headers:
        return sections
    indent = min(h[1] for h in headers)
    headers = [h for h in headers if h[1] == indent]
    for i, (line_number, _, label) in enumerate(headers):
        stop = headers[i + 1][0] if i + 1 < len(headers) else len(lines)
        sections[label] = lines[line_number + 1:stop]
    return sections


def add_raystation_contract(record):
    """Recover documented names/descriptions without inventing types/defaults."""
    sections = raystation_sections(record.get("documentation") or "")
    lines = sections.get("Parameters", [])
    candidates = []
    for i, line in enumerate(lines):
        match = re.match(r"^( *)([A-Za-z_]\w*)\s+-\s+(.*)$", line)
        if match:
            candidates.append((i, len(match[1]), match[2], match[3]))
    documented = []
    if candidates:
        indent = min(item[1] for item in candidates)
        headers = [item for item in candidates if item[1] == indent]
        for i, (line_number, _, name, first_line) in enumerate(headers):
            stop = headers[i + 1][0] if i + 1 < len(headers) else len(lines)
            description = "\n".join([first_line] + [line[indent + 2:] if len(line) >= indent + 2 else ""
                                                     for line in lines[line_number + 1:stop]]).strip()
            documented.append({"name": name, "kind": "UNKNOWN", "type": None,
                               "type_source": None, "required": None,
                               "default": {"known": False}, "description": description,
                               "description_source": "raystation_help"})
    if documented:
        if record["signature_status"] in ("unknown", "variadic", "partial_documentation"):
            record.setdefault("proxy_signature_status", record["signature_status"])
            record["signature_status"] = "partial_documentation"
            record["arguments"] = documented
            record["argument_source"] = "raystation_help"
            record["argument_order_status"] = "documentation_order_unverified"
        else:
            by_name = {item["name"]: item for item in documented}
            for argument in record.get("arguments") or []:
                if argument["name"] in by_name:
                    argument["description"] = by_name[argument["name"]]["description"]
                    argument["description_source"] = "raystation_help"
    returns = "\n".join(line.strip() for line in sections.get("Returns", [])).strip()
    if returns:
        if record["returns"]["status"] == "unknown":
            record["returns"] = {"status": "described", "type": None, "source": "raystation_help"}
        record["returns"]["description"] = returns
        record["returns"]["description_source"] = "raystation_help"
    return record


def add_doc_contract(record):
    """Preserve documentation; recover signatures and explicit help sections."""
    doc = record.get("documentation") or ""
    # Some proxies expose only (*args, **kwargs), but include an explicit
    # single-line signature in their docstring. Parse it as syntax, never execute.
    # RayStation object help: only the header line ("Name()" or "Name(..)") can be a signature; later lines
    # are usage examples whose keywords are a subset of Parameters and whose values are not defaults.
    lines = doc.splitlines()[:1] if record["source"].get("method") == "raystation_object_help" else doc.splitlines()
    if record["kind"] in ("function", "method") and record["signature_status"] in ("unknown", "variadic"):
        pattern = r"^\s*(?:[A-Za-z_]\w*\.)*" + re.escape(record["name"]) + r"(\(.*\)(?:\s*->\s*[^\n]+)?)\s*$"
        for line in lines:
            match = re.match(pattern, line)
            if not match:
                continue
            declaration = "def " + record["name"] + match.group(1).rstrip().rstrip(":") + ":\n    pass\n"
            try:
                parsed = ast.parse(declaration).body[0]
                temporary = Collector()
                temporary.static_function(parsed, record["owner"], declaration,
                                          {"id": "docstring", "method": "docstring_signature"}, False)
                candidate = temporary.records[0]
                if candidate["signature_status"] == "declared":
                    args = candidate["arguments"]
                    if args and args[0]["name"] in ("self", "cls") and record["kind"] == "method":
                        args = args[1:]
                    record["proxy_signature_status"] = record["signature_status"]
                    record["signature_status"] = "documented"
                    record["arguments"] = args
                    record["argument_source"] = "docstring_signature"
                    record["signature_text"] = match.group(0).strip()
                    if record["returns"]["status"] == "unknown" and candidate["returns"]["status"] != "unknown":
                        record["returns"] = dict(candidate["returns"], status="documented", source="docstring_signature")
                    break
            except (SyntaxError, ValueError, IndexError):
                pass
    arg_types = dict(re.findall(r"^\s*:type\s+(\w+)\s*:\s*(.+)$", doc, re.MULTILINE))
    for param in record.get("arguments") or []:
        if not param.get("type") and param["name"] in arg_types:
            param["type"] = arg_types[param["name"]].strip()
            param["type_source"] = "docstring_sphinx"
    match = re.search(r"^\s*:rtype:\s*(.+)$", doc, re.MULTILINE)
    if record["returns"]["status"] == "unknown" and match:
        record["returns"] = {"status": "documented", "type": match.group(1).strip(),
                             "source": "docstring_sphinx"}
    sphinx_params = re.findall(r"^\s*:param\s+(\w+)\s*:", doc, re.MULTILINE)
    if sphinx_params and record["signature_status"] in ("unknown", "variadic"):
        record["proxy_signature_status"] = record["signature_status"]
        record["signature_status"] = "partial_documentation"
        record["argument_order_status"] = "documentation_order_unverified"
        record["arguments"] = [{"name": name, "kind": "UNKNOWN", "type": arg_types.get(name),
                                "type_source": "docstring_sphinx" if name in arg_types else None,
                                "required": None, "default": {"known": False}}
                               for name in dict.fromkeys(sphinx_params)]
    add_raystation_contract(record)
    # Descriptions remain distinct from declared types and full signatures.
    record["documentation_truncated"] = len(doc) >= 65536
    return record


def base_record(owner, name, kind, source):
    return {"owner": owner, "name": name, "kind": kind, "source": source,
            "arguments": None, "signature_status": "unknown",
            "returns": unknown_return(), "documentation": None,
            "behavior_status": "not_probed"}


class Collector:
    def __init__(self, max_seconds=120, max_members=50000, max_files=2000,
                 max_source_bytes=50 * 1024 * 1024):
        self.started = time.monotonic()
        self.max_seconds = max_seconds
        self.max_members = max_members
        self.max_files = max_files
        self.max_source_bytes = max_source_bytes
        self.records = []
        self.diagnostics = []
        self.files = []
        self.sources = []
        self.root_status = []
        self.seen_files = set()
        self.source_bytes = 0
        self.limits = set()
        self.runtime_available = False

    def diagnostic(self, category, location, error=None):
        # Exception messages can contain patient identifiers or raw values.
        self.diagnostics.append({"category": category, "location": location,
                                 "exception_type": type(error).__name__ if error else None})

    def within_budget(self):
        if time.monotonic() - self.started >= self.max_seconds:
            self.limits.add("elapsed_time")
        if len(self.records) >= self.max_members:
            self.limits.add("member_count")
        return not self.limits.intersection({"elapsed_time", "member_count"})

    def add(self, record):
        if self.within_budget():
            record["id"] = "|".join((record["source"]["id"], record["source"].get("path", ""), record["owner"],
                                      record["name"], str(record["source"].get("line", "")),
                                      record["kind"]))
            self.records.append(add_doc_contract(record))

    def expression(self, source, node):
        if node is None:
            return None
        return ast.get_source_segment(source, node) or "<unavailable>"

    def static_function(self, node, owner, source, origin, in_class):
        decorators = [self.expression(source, x) for x in node.decorator_list]
        kind = "method" if in_class else "function"
        if any(x and (x == "property" or x.endswith((".setter", ".getter")))
               for x in decorators):
            kind = "property"
        r = base_record(owner, node.name, kind, dict(origin, line=node.lineno))
        r["documentation"] = text_doc(ast.get_docstring(node, clean=False))
        r["decorators"] = decorators
        r["async"] = isinstance(node, ast.AsyncFunctionDef)
        r["signature_text"] = self.expression(source, node).split("\n", 1)[0]
        args = node.args
        positional = list(getattr(args, "posonlyargs", [])) + list(args.args)
        defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
        params = []
        def append(arg, kind, default=None, required=None):
            item = {"name": arg.arg, "kind": kind,
                    "type": self.expression(source, arg.annotation),
                    "type_source": "source_annotation" if arg.annotation is not None else None,
                    "required": default is None if required is None else required,
                    "default": {"known": default is not None}}
            if default is not None:
                item["default"]["expression"] = self.expression(source, default)
                try:
                    lit = ast.literal_eval(default)
                    item["default"].update(safe_literal(lit))
                    # Expression is known even if a complex value was omitted.
                    item["default"]["known"] = True
                except (ValueError, TypeError, SyntaxError):
                    pass
            params.append(item)
        for i, (arg, default) in enumerate(zip(positional, defaults)):
            append(arg, "POSITIONAL_ONLY" if i < len(getattr(args, "posonlyargs", []))
                   else "POSITIONAL_OR_KEYWORD", default)
        if args.vararg:
            append(args.vararg, "VAR_POSITIONAL", required=False)
        for arg, default in zip(args.kwonlyargs, args.kw_defaults):
            append(arg, "KEYWORD_ONLY", default)
        if args.kwarg:
            append(args.kwarg, "VAR_KEYWORD", required=False)
        r["binding_parameter"] = None
        if in_class and not any(d and d.split(".")[-1] == "staticmethod" for d in decorators) and params and params[0]["name"] in ("self", "cls"):
            r["binding_parameter"] = params.pop(0)["name"]
        r["arguments"] = params
        r["signature_status"] = "variadic" if any(p["kind"].startswith("VAR_") for p in params) else "declared"
        if node.returns is not None:
            r["returns"] = {"status": "declared", "type": self.expression(source, node.returns),
                            "source": "source_annotation"}
        if kind == "property":
            r["access"] = "setter" if any(x and x.endswith(".setter") for x in decorators) else "getter"
        self.add(r)

    def static_body(self, body, owner, source, origin, in_class=False):
        for node in body:
            if not self.within_budget():
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (not node.name.startswith("_") or node.name in SPECIAL_MEMBERS):
                self.static_function(node, owner, source, origin, in_class)
            elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                r = base_record(owner, node.name, "class", dict(origin, line=node.lineno))
                r["documentation"] = text_doc(ast.get_docstring(node, clean=False))
                r["bases"] = [self.expression(source, b) for b in node.bases]
                self.add(r)
                self.static_body(node.body, owner + "." + node.name, source, origin, True)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    exported = alias.asname or alias.name
                    if not exported.startswith("_"):
                        r = base_record(owner, exported, "import_alias", dict(origin, line=node.lineno))
                        r["target_module"] = "." * node.level + (node.module or "")
                        r["target_name"] = alias.name
                        r["resolution_status"] = "unresolved"
                        self.add(r)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and not node.target.id.startswith("_"):
                r = base_record(owner, node.target.id, "attribute", dict(origin, line=node.lineno))
                r["declared_type"] = self.expression(source, node.annotation)
                r["write_access"] = "unknown"
                self.add(r)
            elif isinstance(node, ast.Assign) and in_class:
                # Record constant/enum names, not values; aliases remain unresolved.
                for target in node.targets:
                    if isinstance(target, ast.Name) and not target.id.startswith("_"):
                        self.add(base_record(owner, target.id, "attribute", dict(origin, line=node.lineno)))
            elif isinstance(node, (ast.If, ast.Try)):
                # Both version/TYPE_CHECKING branches are candidates, not assertions of availability.
                branches = [getattr(node, "body", []), getattr(node, "orelse", []), getattr(node, "finalbody", [])]
                branches.extend(h.body for h in getattr(node, "handlers", []))
                conditional = dict(origin, availability="conditional_source_branch")
                for branch in branches:
                    self.static_body(branch, owner, source, conditional, in_class)

    def scan_source(self, path, relative, module, source_id):
        if not self.within_budget():
            return
        real = str(path.resolve())
        if real in self.seen_files:
            return
        if len(self.files) >= self.max_files:
            self.limits.add("source_file_count")
            return
        self.seen_files.add(real)
        try:
            size = path.stat().st_size
            if self.source_bytes + size > self.max_source_bytes:
                self.limits.add("source_bytes")
                self.diagnostic("source_bytes_limit", relative)
                return
            self.source_bytes += size
            with tokenize.open(str(path)) as f:
                source = f.read()
            tree = ast.parse(source, filename=relative)
            self.files.append({"source": source_id, "path": relative,
                               "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                               "status": "parsed"})
            origin = {"id": source_id, "path": relative, "method": "static_python_source",
                      "authority": "unverified_scripting_candidate"}
            self.static_body(tree.body, module, source, origin)
        except Exception as error:
            self.files.append({"source": source_id, "path": relative, "status": "failed"})
            self.diagnostic("source_parse_failed", relative, error)

    def scan_location(self, location, module):
        location = Path(location)
        source_id = "source:" + module
        self.sources.append({"id": source_id, "module": module,
                             "authority": "unverified_scripting_candidate"})
        if location.is_file():
            self.scan_source(location, location.name, module, source_id)
        elif location.is_dir():
            # Walk lazily, never follow symlinks or scan a whole installation root automatically.
            for directory, subdirs, filenames in os.walk(str(location), followlinks=False):
                subdirs[:] = sorted(d for d in subdirs if d not in ("__pycache__", ".git", ".venv")
                                    and not (Path(directory) / d).is_symlink())
                for filename in sorted(filenames):
                    if not self.within_budget() or "source_file_count" in self.limits or "source_bytes" in self.limits:
                        return
                    p = Path(directory) / filename
                    if p.suffix not in (".py", ".pyi") or p.is_symlink():
                        continue
                    relative = p.relative_to(location)
                    parts = list(relative.with_suffix("").parts)
                    if parts[-1] == "__init__":
                        parts.pop()
                    self.scan_source(p, relative.as_posix(), ".".join([module] + parts), source_id)
        else:
            self.diagnostic("metadata_location_missing", module)

    def inspect_member(self, obj, owner, name, dynamic_allowed=False, listed_by_dir=None):
        origin = {"id": "runtime:" + owner, "method": "runtime_static_lookup",
                  "authority": "observed_runtime_surface"}
        r = base_record(owner, name, "unresolved_member", origin)
        r["runtime_availability"] = "listed" if listed_by_dir else "reviewed_candidate_unconfirmed"
        r["resolution_status"] = "unresolved"
        static_method = False
        try:
            member = inspect.getattr_static(obj, name)
            static_method = isinstance(member, staticmethod)
            if isinstance(member, (staticmethod, classmethod)):
                member = member.__func__
            if isinstance(member, property):
                r["resolution_status"] = "resolved"
                r["kind"] = "property"
                r["read_access"] = member.fget is not None
                r["write_access"] = member.fset is not None
                r["documentation"] = text_doc(member.__doc__)
                if member.fget:
                    typ = annotation_name(inspect.signature(member.fget).return_annotation)
                    if typ:
                        r["returns"] = {"status": "declared", "type": typ, "source": "python_annotation"}
                self.add(r)
                return
        except AttributeError:
            if not dynamic_allowed:
                self.add(r)
                return
            try:
                # Only explicitly reviewed method paths reach this call.
                member = getattr(obj, name)
                r["source"]["method"] = "reviewed_runtime_method_lookup"
            except Exception as error:
                self.diagnostic("method_lookup_failed", owner + "." + name, error)
                self.add(r)
                return
        except Exception as error:
            self.diagnostic("static_lookup_failed", owner + "." + name, error)
            self.add(r)
            return
        r["resolution_status"] = "resolved"
        r["runtime_availability"] = "resolved"
        if not callable(member):
            # No scalar value or object repr is exported.
            r["kind"] = "attribute"
            self.add(r)
            return
        r["kind"] = "method" if not isinstance(obj, type(sys)) else "function"
        try:
            r["documentation"] = text_doc(getattr(member, "__doc__", None))
            sig = inspect.signature(member)
            params = []
            for param in sig.parameters.values():
                params.append({"name": param.name, "kind": param.kind.name,
                               "type": annotation_name(param.annotation),
                               "type_source": "python_annotation" if param.annotation is not inspect.Signature.empty else None,
                               "required": param.default is inspect.Signature.empty and param.kind not in
                               (param.VAR_POSITIONAL, param.VAR_KEYWORD),
                               "default": {"known": False} if param.default is inspect.Signature.empty else safe_literal(param.default)})
            # getattr_static returns unbound Python functions on instances.
            if not static_method and r["source"]["method"] == "runtime_static_lookup" and not isinstance(obj, (type, type(sys))) and params and params[0]["name"] in ("self", "cls"):
                params.pop(0)
            r["arguments"] = params
            r["signature_status"] = "variadic" if any(p["kind"].startswith("VAR_") for p in params) else "declared"
            result_type = annotation_name(sig.return_annotation)
            if result_type:
                r["returns"] = {"status": "declared", "type": result_type, "source": "python_annotation"}
        except Exception as error:
            self.diagnostic("runtime_signature_unavailable", owner + "." + name, error)
        self.add(r)

    def inspect_object(self, obj, owner, reviewed_methods):
        if not self.within_budget():
            return
        try:
            names = sorted({n for n in dir(obj) if isinstance(n, str) and not n.startswith("_")})
        except Exception as error:
            self.diagnostic("member_listing_failed", owner, error)
            names = []
        try:
            object_doc = text_doc(getattr(obj, "__doc__", None), limit=OBJECT_DOC_LIMIT)
        except Exception as error:
            object_doc = None
            self.diagnostic("object_documentation_unavailable", owner, error)
        self.sources.append({"id": "runtime:" + owner, "path": owner,
                             "documentation": object_doc,
                             "wrapper_type": type(obj).__module__ + "." + type(obj).__name__,
                             "listed_member_count": len(names),
                             "documentation_truncated": bool(object_doc and len(object_doc) >= OBJECT_DOC_LIMIT)})
        documented_methods = raystation_help_methods(object_doc)
        for name in sorted(set(names).union(reviewed_methods).union(documented_methods)):
            if not self.within_budget():
                break
            if name in documented_methods:
                for block in documented_methods[name]:
                    origin = {"id": "runtime:" + owner, "method": "raystation_object_help",
                              "authority": "documented_runtime_surface", "line": block["help_line"]}
                    record = base_record(owner, name, "method", origin)
                    record["documentation"] = text_doc(block["documentation"])
                    record["runtime_availability"] = "documented"
                    record["resolution_status"] = "documentation_only"
                    self.add(record)
            else:
                # Help entries require no dynamic method lookup. Other unreviewed
                # names still remain unresolved; no property getter is invoked.
                self.inspect_member(obj, owner, name, name in reviewed_methods, name in names)

    def runtime(self, module, targets=RUNTIME_TARGETS):
        namespace = vars(module)
        getter = namespace.get("get_current")
        if not callable(getter):
            self.diagnostic("get_current_unavailable", module.__name__)
            return
        self.runtime_available = True
        roots = {}
        for name in ROOTS:
            if not self.within_budget():
                break
            try:
                obj = getter(name)
                if obj is None:
                    self.root_status.append({"root": name, "status": "not_selected"})
                else:
                    roots[name] = obj
                    self.root_status.append({"root": name, "status": "available"})
            except Exception as error:
                self.root_status.append({"root": name, "status": "unavailable", "exception_type": type(error).__name__})
        for path, methods in targets:
            if not self.within_budget():
                return
            root = path.split(".")[0]
            if root not in roots:
                continue
            try:
                obj = roots[root]
                for part in path.split(".")[1:]:
                    match = re.fullmatch(r"([A-Za-z]\w*)(?:\[(\d+)\])?", part)
                    if match is None:
                        raise ValueError("Invalid reviewed path")
                    obj = getattr(obj, match.group(1))
                    if match.group(2) is not None:
                        obj = obj[int(match.group(2))]
                    if obj is None:
                        raise ValueError("No object at reviewed path")
                self.inspect_object(obj, path, methods)
            except Exception as error:
                self.diagnostic("reviewed_path_unavailable", path, error)

    def write(self, output, environment, allow_existing=False):
        output.mkdir(parents=True, exist_ok=allow_existing)
        records = sorted(self.records, key=lambda r: r["id"])
        coverage = {"scope": "discovered_subset", "total_api_members": None,
                    "total_api_coverage_percent": None,
                    "authoritative_denominator": "unavailable",
                    "member_observations": len(records),
                    "runtime_method_observations": sum(r["kind"] == "method" and r["source"]["id"].startswith("runtime:") for r in records),
                    "object_help_method_observations": sum(r["source"]["method"] == "raystation_object_help" for r in records),
                    "source_and_bridge_observations": sum(not r["source"]["id"].startswith("runtime:") or r["owner"] == environment.get("interface_module") for r in records),
                    "described_return_observations": sum(r["returns"]["status"] == "described" for r in records),
                    "unknown_return_type_observations": sum(r["returns"]["type"] is None for r in records if r["kind"] in ("function", "method", "unresolved_member")),
                    "callable_observations": sum(r["kind"] in ("function", "method") for r in records),
                    "unknown_signature_observations": sum(r["signature_status"] == "unknown" for r in records if r["kind"] in ("function", "method", "unresolved_member")),
                    "partial_documentation_observations": sum(r["signature_status"] == "partial_documentation" for r in records),
                    "variadic_signature_observations": sum(r["signature_status"] == "variadic" for r in records),
                    "unknown_return_observations": sum(r["returns"]["status"] == "unknown" for r in records if r["kind"] in ("function", "method", "unresolved_member")),
                    "unresolved_member_observations": sum(r["kind"] == "unresolved_member" for r in records),
                    "parsed_source_files": sum(f["status"] == "parsed" for f in self.files),
                    "failed_source_files": sum(f["status"] == "failed" for f in self.files),
                    "runtime_interface_available": self.runtime_available,
                    "runtime_objects_available": any(r["status"] == "available" for r in self.root_status),
                    "root_status": self.root_status,
                    "limits_reached": sorted(self.limits),
                    "object_help_truncated_paths": [s["path"] for s in self.sources
                                                    if s.get("documentation_truncated") and s.get("path")],
                    "limitations": ["Counts are observations, not deduplicated public RS methods.",
                                    "Static source includes helpers, conditional definitions and overloads; public scripting authority is unverified.",
                                    "Source import aliases, compiled-only definitions and dynamic members may be unresolved.",
                                    "Only reviewed runtime paths are read. Object-help methods are parsed without method lookup; other unreviewed getters are not read.",
                                    "Documented parameter names and return descriptions do not prove exact types, defaults or requiredness.",
                                    "No planning/dose methods were called; return values and side effects were not probed.",
                                    "The time budget is cooperative; it cannot interrupt a blocking RS call."]}
        catalog = {"schema_version": SCHEMA_VERSION, "environment": environment,
                   "sources": self.sources, "source_files": self.files, "members": records}
        def save(name, data):
            (output / name).write_text(json.dumps(data, ensure_ascii=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        save("api_catalog.json", catalog)
        save("coverage.json", coverage)
        save("diagnostics.json", {"errors": self.diagnostics,
                                  "note": "Exception messages and runtime values are intentionally omitted."})
        lines = ["# RayStation API metadata export", "", "RS build: " + environment["rs_build"], "",
                 "Scope: discovered subset. Total public API coverage is unknown.", "",
                 "Counts are observations across source files and runtime access paths; they are not unique API counts.", ""]
        for r in records:
            label = r["owner"] + "." + r["name"]
            lines.extend(["## " + label.replace("\n", " "), "", "Kind: " + r["kind"] + "; signature: " + r["signature_status"], ""])
            if r["arguments"] is not None:
                lines.append("Arguments (JSON preserves defaults and parameter kinds):")
                lines.append("")
                for p in r["arguments"]:
                    lines.append("- `" + p["name"] + "`: " + (p["type"] or "unknown type") + "; " + p["kind"] + ("; required" if p["required"] is True else "; optional/variadic" if p["required"] is False else "; requiredness unknown"))
                if not r["arguments"]:
                    lines.append("- No explicit call arguments.")
                lines.append("")
            lines.extend(["Return: " + (r["returns"]["type"] or "unknown") + " (" + r["returns"]["status"] + ").", ""])
            if r["returns"].get("description"):
                lines.extend(["Return description:", ""])
                lines.extend("    " + line for line in r["returns"]["description"].splitlines())
                lines.append("")
            if r.get("documentation"):
                # Indented block keeps arbitrary docstrings from closing a fence.
                lines.extend("    " + line for line in r["documentation"].splitlines())
                lines.append("")
        (output / "api_reference.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        save("manifest.json", {"created_utc": utc_now(), "files": {
            name: hashlib.sha256((output / name).read_bytes()).hexdigest()
            for name in RESULT_FILES if name != "manifest.json"}})
        return coverage


def reparse(folder):
    """Re-derive the object-help records of an earlier export in folder from their stored help text, with this
    exporter's parsing, and rewrite its five result files there. Needs no RayStation."""
    folder = Path(folder)
    catalog = json.loads((folder / "api_catalog.json").read_text(encoding="utf-8"))
    coverage = json.loads((folder / "coverage.json").read_text(encoding="utf-8"))
    collector = Collector()
    for old in catalog["members"]:
        if old["source"]["method"] != "raystation_object_help":
            collector.records.append(old)
            continue
        record = base_record(old["owner"], old["name"], old["kind"], old["source"])
        for key in ("id", "documentation", "runtime_availability", "resolution_status"):
            if key in old:
                record[key] = old[key]
        collector.records.append(add_doc_contract(record))
    collector.sources, collector.files = catalog["sources"], catalog["source_files"]
    collector.diagnostics = json.loads((folder / "diagnostics.json").read_text(encoding="utf-8"))["errors"]
    collector.root_status, collector.limits = coverage["root_status"], set(coverage["limits_reached"])
    collector.runtime_available = coverage["runtime_interface_available"]
    environment = dict(catalog["environment"], reparsed_with=EXPORTER_VERSION)
    return collector.write(folder, environment, allow_existing=True)


def from_probe(probe_path, output):
    """Write the five export files into output from a tools/probe_raystation.py result: its object help and
    dir() names are read as inspect_object reads live objects, its package sources as scan_location reads
    installed ones. Needs no RayStation."""
    probe = json.loads(Path(probe_path).read_text(encoding="utf-8"))
    collector = Collector()
    sources = {name: text for name, text in probe.get("sources", {}).items() if text is not None}
    with tempfile.TemporaryDirectory() as folder:
        for name, text in sources.items():
            target = Path(folder, *name.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        for package in sorted({name.split("/")[0] for name in sources}):
            collector.scan_location(Path(folder) / package, package)
    for found in probe["objects"].values():
        root = found["path"].split(".")[0]
        if "unreachable" in found:
            collector.diagnostic("reviewed_path_unavailable", found["path"])
            if root == found["path"]:
                collector.root_status.append({"root": root, "status": "unavailable"})
            continue
        if root == found["path"]:
            collector.root_status.append({"root": root, "status": "available"})
        names = list(found["dir"])
        proxy = type(found["py_type"], (), {"__doc__": found["help"], "__module__": found["py_module"],
                                            "__dir__": lambda self, names=names: names})
        collector.inspect_object(proxy(), found["path"], ())
    collector.runtime_available = True
    environment = {"rs_build": probe.get("rs_build", "unknown"),
                   "rs_build_source": "user_supplied" if probe.get("rs_build", "unknown") != "unknown" else "unknown",
                   "python_version": probe.get("python"), "python_implementation": "CPython", "os": "Windows",
                   "interface_module": "connect", "runtime_requested": True, "source_authority": "unverified",
                   "schema_version": SCHEMA_VERSION, "exporter_version": EXPORTER_VERSION,
                   "from_probe": Path(probe_path).name, "probed": probe.get("probed")}
    return collector.write(Path(output), environment, allow_existing=True)


def choose_output_directory():
    """Select the exact results folder before loading any RS interface."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox
    except ImportError as error:
        raise RuntimeError("Folder selection requires tkinter. Use --output for a console-only export.") from error
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        while True:
            selected = filedialog.askdirectory(
                parent=root, title="Save RayStation API metadata results", mustexist=True)
            if not selected:
                return None
            output = Path(selected).expanduser()
            collisions = [name for name in RESULT_FILES if (output / name).exists()]
            if not collisions or messagebox.askyesno(
                    "Replace API metadata results?",
                    "This folder already contains API result files. Replace these files?\n\n"
                    + "\n".join(collisions), parent=root, default="no"):
                return output
    except Exception as error:
        raise RuntimeError("Could not open the folder-selection popup. Use --output for a console-only export.") from error
    finally:
        if root is not None:
            root.destroy()


def show_export_result(title, message, failed=False):
    """A completion/error popup is best effort; the console always retains results."""
    root = None
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        notify = messagebox.showerror if failed else messagebox.showinfo
        notify(title, message, parent=root)
    except Exception:
        print(title + ": " + message)
    finally:
        if root is not None:
            root.destroy()


def positive_number(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("Must be a positive finite number")
    return value


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=OUTPUT_DIRECTORY, help="Console-only mode: parent directory for a new timestamped run; omitted opens a folder picker")
    parser.add_argument("--rs-build", default=RS_BUILD, help="Exact build from About RayStation; never inferred from a patient")
    parser.add_argument("--module", help="Explicit RS module, e.g. connect or raystation.v2025")
    parser.add_argument("--metadata-dir", action="append", default=[], help="Additional reviewed API source/stub file or package directory")
    parser.add_argument("--no-runtime", action="store_true", help="Read installed sources only; do not get current RS objects")
    parser.add_argument("--offline", action="store_true", help="Read --metadata-dir only; do not import an RS module")
    parser.add_argument("--max-seconds", type=positive_number, default=120)
    parser.add_argument("--max-members", type=int, default=50000)
    parser.add_argument("--max-files", type=int, default=2000)
    parser.add_argument("--max-source-mb", type=positive_number, default=50)
    parser.add_argument("--from-probe", metavar="FILE", help="Build the export files in --output from a "
                        "tools/probe_raystation.py result file; needs no RayStation")
    parser.add_argument("--reparse", metavar="DIR", help="Re-derive the object-help records of an earlier export "
                        "in DIR from its stored help text and rewrite its result files; needs no RayStation")
    args = parser.parse_args(argv)
    if args.max_members < 1 or args.max_files < 1:
        parser.error("--max-members and --max-files must be positive")
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.from_probe:
        if not args.output:
            raise SystemExit("--from-probe needs --output DIR")
        coverage = from_probe(args.from_probe, args.output)
        print("Built %s from %s: %d member observations"
              % (args.output, args.from_probe, coverage["member_observations"]))
        return Path(args.output)
    if args.reparse:
        coverage = reparse(args.reparse)
        print("Reparsed %s with exporter %s: %d member observations"
              % (args.reparse, EXPORTER_VERSION, coverage["member_observations"]))
        return Path(args.reparse)
    interactive = args.output is None
    if interactive:
        run = choose_output_directory()
        if run is None:
            print("API metadata export cancelled. No results were written.")
            return None
    else:
        parent = Path(args.output).expanduser()
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        run = parent / ("rs_api_" + stamp)
    collector = Collector(args.max_seconds, args.max_members, args.max_files,
                          int(args.max_source_mb * 1024 * 1024))
    module = None
    if not args.offline:
        for name in ([args.module] if args.module else ["raystation", "connect"]):
            try:
                module = importlib.import_module(name)
                if callable(vars(module).get("get_current")):
                    break
                collector.diagnostic("imported_module_has_no_get_current", name)
                module = None
            except Exception as error:
                collector.diagnostic("module_import_failed", name, error)
        if module is None:
            collector.diagnostic("no_rs_interface_loaded", "environment")
    if module is not None:
        # Inspect public exports statically. Imported helpers are candidates, not confirmed RS APIs.
        for name in sorted(n for n in vars(module) if not n.startswith("_")):
            if not collector.within_budget():
                break
            collector.inspect_member(module, module.__name__, name)
        packages = sorted((n, m) for n, m in list(sys.modules.items()) if m is not None
                          and (n == module.__name__ or n.startswith(module.__name__ + ".")
                               or n in ("connect_cpython", "connect_ironpython")))
        for name, package in packages:
            ns = vars(package)
            locations = ns.get("__path__")
            if locations is not None:
                for location in locations:
                    collector.scan_location(location, name)
            elif ns.get("__file__") and Path(ns["__file__"]).suffix in (".py", ".pyi"):
                collector.scan_location(ns["__file__"], name)
    for i, location in enumerate(args.metadata_dir):
        collector.scan_location(location, "metadata_" + str(i + 1))
    if module is not None and not args.no_runtime:
        collector.runtime(module)
    environment = {"rs_build": args.rs_build, "rs_build_source": "user_supplied" if args.rs_build != "unknown" else "unknown",
                   "python_version": platform.python_version(), "python_implementation": platform.python_implementation(),
                   "os": platform.system(), "interface_module": module.__name__ if module else None,
                   "runtime_requested": not args.no_runtime and not args.offline,
                   "source_authority": "unverified", "schema_version": SCHEMA_VERSION,
                   "exporter_version": EXPORTER_VERSION}
    try:
        coverage = collector.write(run, environment, allow_existing=interactive)
    except Exception:
        if interactive:
            show_export_result("API metadata export failed",
                               "Could not save all API result files to:\n" + str(run)
                               + "\nThe folder may contain partial results. See the RS console for the error.",
                               failed=True)
        raise
    print("API metadata exporter version: " + EXPORTER_VERSION)
    print("API metadata export: " + str(run))
    print("Member observations: " + str(coverage["member_observations"]))
    print("Scope: discovered subset; complete API coverage is unknown.")
    if module is None and not args.offline:
        print("No RS interface loaded. See diagnostics.json; run inside RayStation or use --metadata-dir with --offline.")
    if not coverage["member_observations"]:
        print("No members discovered. Provide installed API sources/stubs and inspect diagnostics.json.")
    expected_roots = ("Patient", "Case", "Plan", "BeamSet", "Examination")
    available_context = {r["root"] for r in collector.root_status if r["status"] == "available"}
    missing_context = ([root for root in expected_roots if root not in available_context]
                       if module is not None and not args.no_runtime else [])
    if missing_context:
        print("Patient/plan context unavailable: " + ", ".join(missing_context))
        print("Open a nonclinical patient, case, plan, beam set and examination in this RS session, then rerun for planning APIs.")
    if interactive:
        message = "API exporter " + EXPORTER_VERSION + "\nSaved the five API metadata result files to:\n" + str(run)
        if module is None and not args.offline:
            message += "\n\nNo RS interface was loaded. Review diagnostics.json; live RS metadata was not collected."
        elif not coverage["member_observations"]:
            message += "\n\nNo API members were discovered. Review coverage.json and diagnostics.json."
        if missing_context:
            message += ("\n\nPatient/plan API collection is incomplete. Unavailable context: "
                        + ", ".join(missing_context)
                        + ".\nOpen a nonclinical patient and select its plan, beam set and examination in RS, then rerun.")
        show_export_result("API metadata export finished", message)
    return run


if __name__ == "__main__":
    # RS may populate sys.argv with positional launcher arguments. Ignore those.
    # With no --output option, selecting this file opens the folder picker.
    # Optionally set RS_BUILD above, or call main([...])
    # from the RS console. Normal CLI option arguments are passed through.
    main(sys.argv[1:] if sys.argv[1:2] and sys.argv[1].startswith("--") else [])
