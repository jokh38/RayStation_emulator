import datetime
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

from rs_emulator import Session

_ROOT = Path(__file__).resolve().parents[1]
_CATALOG = _ROOT / "rs_api" / "api_catalog.json"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _ROOT / "tools" / (name + ".py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load("probe_raystation")
contracts_tool = _load("build_rs_contracts")
exporter = _load("export_rs_api")


class Helped:
    """A RayStation-like script object: its help lists its items."""
    def __init__(self, help_lines, **values):
        self.__doc__ = "\n".join([" |  Data value descriptors:"] + [" |    " + line for line in help_lines])
        self.__dict__.update(values)


class BeamWithRecord(Helped):
    @property
    def MachineReference(self):
        raise KeyError("x")  # as RayStation's value records do


class RsPoint:
    """RayStation's expando objects raise KeyError, not AttributeError, for a missing attribute."""
    def __init__(self, **values):
        self.__dict__["values"] = values

    def __getattr__(self, name):
        return self.__dict__["values"][name]


class NetType:
    def __init__(self, name, methods=()):
        self.FullName, self.Name, self._methods = name, name.split(".")[-1], list(methods)

    def GetMethods(self):
        return self._methods

    def GetProperties(self):
        return [SimpleNamespace(Name="Name")]


class NetParameter:
    def __init__(self, name, kind, optional=False, default=None):
        self.Name, self.ParameterType, self.IsOptional, self.DefaultValue = name, NetType(kind), optional, default


class NetMethodInfo:
    """A pythonnet MethodInfo: reflection only, never invoked by the probe."""
    def __init__(self, name, parameters, returns):
        self.Name, self._parameters, self.ReturnType = name, parameters, NetType(returns)

    def GetType(self):
        return NetType("System.Reflection.RuntimeMethodInfo")

    def GetParameters(self):
        return self._parameters


class Wrapper:
    """A command wrapper like connect's PyScriptMethod; calling it records the call."""
    def __init__(self, info, calls, refuse=True):
        self._method, self._calls, self._refuse = info, calls, refuse

    def __call__(self, **kwargs):
        self._calls.append(kwargs)
        if self._refuse:
            raise ValueError("Unexpected argument ProbeNoSuchArgument for DOE plan; valid: PlanName")
        return 1


HELP_LINES = [
    "<<ScriptObject 0x1234 Plan DOE^JANE>>",
    " |  Methods defined here:",
    " |  ",
    " |  AddNewPlan(..)",
    " |    Adds a plan.",
    " |    Example:",
    " |      case.AddNewPlan(PlanName='x')",
    " |    Parameters:",
    " |      PlanName - The name.",
    " |        Parameters:",
    " |          * Nested - not an argument.",
    " |      PlannedBy - The planner.",
    " |    Returns:",
    " |      The new plan.",
    " |  ",
    " |  NewCommand()",
    " |    Not in the contracts.",
    " |  ",
    " |  Data descriptors defined here:",
    " |    Name (get)",
]
HELP = "\n".join(HELP_LINES)


class Scripted:
    def __init__(self, **commands):
        self.__doc__ = HELP
        self.__dict__.update(commands)


class ContractsTests(unittest.TestCase):
    def test_items_commands_and_paths_follow_the_contracts(self):
        types_ = {k: v for k, v in json.loads((_ROOT / "src" / "rs_emulator" / "data" / "contracts.json").read_text())
                  ["types"].items() if "census" not in v}  # the probe reads the 19 captured types, not the census's
        self.assertEqual({k: tuple(sorted(v)) for k, v in probe.ITEMS.items()},
                         {k: tuple(sorted(v["properties"])) for k, v in types_.items() if v["properties"]})
        self.assertEqual({k: tuple(sorted(v)) for k, v in probe.METHODS.items()},
                         {k: tuple(sorted(v["methods"])) for k, v in types_.items()})
        self.assertEqual((sum(map(len, probe.ITEMS.values())), sum(map(len, probe.METHODS.values()))), (237, 487))
        self.assertEqual(set(probe.PATHS), set(probe.METHODS))
        for kind, path in probe.PATHS.items():
            self.assertEqual(contracts_tool.TYPES[path], kind)


class ItemsTests(unittest.TestCase):
    def test_each_item_is_read_and_described(self):
        segment = Helped(["NominalEnergy (get)"], NominalEnergy=150.0)
        beam = BeamWithRecord(["BeamMU (get)", "Name (get/set)", "Segments -> ScriptCollection",
                               "Isocenter -> ScriptObject", "NewThing (get)"],
                              BeamMU=40.0, Name="Beam DOE 1", Segments=[segment, segment],
                              Isocenter=Helped(["Position (get)"], Position=RsPoint(x=1.0, y=2.0, z=3.0)),
                              NewThing=None, Description="free text", GantryAngle=90,
                              InitialJawPositions=[-5.0, 5.0, -5.0, 5.0], Number=1)
        patient = Helped(["Name (get)"], Name="DOE^JANE", PatientID="12345", Cases=[1])
        paths = {"Patient": "Patient", "Beam": "BeamSet.Beams[0]", "Plan": "Plan", "ClinicDB": "ClinicDB"}
        items = {"Patient": ("Name", "Cases"), "Plan": ("Name",),
                 "Beam": ("BeamMU", "Name", "Segments", "Isocenter", "Description", "GantryAngle",
                          "InitialJawPositions", "MachineReference", "Number")}
        results = probe.probe_items({"Patient": patient, "BeamSet": SimpleNamespace(Beams=[beam])},
                                    probe.secrets_of(patient), paths, items)
        got = {(r["type"], r["name"]): r for r in results}
        self.assertEqual(got[("Patient", "Name")]["value"], probe.REDACTED)
        self.assertEqual(got[("Patient", "Cases")]["count"], 1)  # counts stay, values go
        self.assertEqual(got[("Beam", "BeamMU")], {"type": "Beam", "path": "BeamSet.Beams[0]", "name": "BeamMU",
                                                   "help": "get", "py_type": "float", "result": "value",
                                                   "value": 40.0})
        self.assertEqual(got[("Beam", "Name")]["value"], probe.REDACTED)  # holds a part of the patient's name
        self.assertEqual(got[("Beam", "Description")]["value"], probe.REDACTED)  # free text
        jaws = got[("Beam", "InitialJawPositions")]
        self.assertEqual((jaws["count"], jaws["sample"]), (4, [-5.0, 5.0, -5.0]))
        segments = got[("Beam", "Segments")]
        self.assertEqual((segments["result"], segments["count"], segments["members"]),
                         ("collection", 2, [("NominalEnergy", "get")]))
        self.assertEqual(got[("Beam", "Isocenter")]["result"], "object")
        self.assertEqual(got[("Beam", "MachineReference")]["result"], "unreadable")
        self.assertIsNone(got[("Beam", "GantryAngle")]["help"])  # a contract item the help does not list
        self.assertTrue(got[("Beam", "NewThing")]["new"])
        self.assertEqual(got[("Plan", "Name")]["result"], "unreachable")
        self.assertNotIn("ClinicDB", {r["type"] for r in results})  # no items
        self.assertNotIn("DOE", json.dumps(results))
        self.assertNotIn("12345", json.dumps(results))
        record = probe.describe(SimpleNamespace(MachineName="G1", CommissioningTime="t"), lambda _: False)
        self.assertEqual((record["result"], record["attributes"]), ("value", ["CommissioningTime", "MachineName"]))


class CommandsTests(unittest.TestCase):
    @unittest.skipUnless(_CATALOG.exists(), "rs_api/ is a local, untracked capture")
    def test_help_parsing_matches_every_captured_command(self):
        catalog = json.loads(_CATALOG.read_text(encoding="utf-8"))
        docs = {s["path"]: s["documentation"] for s in catalog["sources"] if s.get("path") in contracts_tool.TYPES}
        parsed = {path: probe.help_methods(SimpleNamespace(__doc__=doc)) for path, doc in docs.items()}
        checked = 0
        for record in catalog["members"]:
            if record["source"]["method"] != "raystation_object_help" or record["owner"] not in docs:
                continue
            found = parsed[record["owner"]][record["name"]]
            self.assertEqual([a["name"] for a in record["arguments"] or []], found["arguments"],
                             record["owner"] + "." + record["name"])
            checked += 1
        self.assertEqual(checked, 602)

    def test_help_sections_and_nested_parameters(self):
        found = probe.help_methods(SimpleNamespace(__doc__=HELP))
        self.assertEqual(found["AddNewPlan"], {"header": "AddNewPlan(..)", "arguments": ["PlanName", "PlannedBy"],
                                               "returns": "The new plan."})
        self.assertEqual(found["NewCommand"]["arguments"], [])

    def test_inspect_reads_wrappers_and_reflection_without_calling(self):
        calls = []
        info = NetMethodInfo("AddNewPlan", [NetParameter("PlanName", "System.String"),
                                            NetParameter("Comment", "System.String", True, "")], "Plan")
        case = Scripted(AddNewPlan=Wrapper(info, calls), NewCommand=Wrapper(info, calls))
        results, anatomies = probe.inspect_commands(
            {"Case": case}, (), {"Case": "Case", "Plan": "Plan"}, {"Case": ("AddNewPlan", "Gone"), "Plan": ("X",)})
        self.assertEqual(calls, [])  # commands are looked up, never called
        got = {(r["type"], r["name"]): r for r in results}
        add = got[("Case", "AddNewPlan")]
        self.assertEqual((add["result"], add["wrapper"], add["help"]["arguments"]),
                         ("found", "Wrapper", ["PlanName", "PlannedBy"]))
        self.assertEqual(add["inside"]["_method"]["net_signature"], {
            "parameters": [{"name": "PlanName", "type": "System.String", "optional": False, "default": None},
                           {"name": "Comment", "type": "System.String", "optional": True, "default": ""}],
            "returns": "Plan"})
        self.assertEqual(got[("Case", "Gone")]["result"], "missing")
        self.assertTrue(got[("Case", "NewCommand")]["new"])
        self.assertEqual(got[("Plan", "X")]["result"], "unreachable")
        self.assertEqual(anatomies["command"]["net"]["_method"]["net_type"], "System.Reflection.RuntimeMethodInfo")

    def test_validate_calibrates_skips_and_stops(self):
        calls = []
        info = NetMethodInfo("x", [], "Void")
        beam_set = Scripted(GetPlanningExamination=Wrapper(info, calls), CopyBeam=Wrapper(info, calls),
                            ScriptableDicomExport=Wrapper(info, calls), RemoveBeam=Wrapper(info, calls, refuse=False),
                            Last=Wrapper(info, calls))
        paths = {"BeamSet": "BeamSet"}
        methods = {"BeamSet": ("CopyBeam", "ScriptableDicomExport", "RemoveBeam", "Last")}
        records = probe.validate_commands({"BeamSet": beam_set}, {"DOE"}, paths, methods)
        self.assertEqual([(r["name"], r["result"]) for r in records], [
            ("GetPlanningExamination", "refused"), ("CopyBeam", "refused"),
            ("ScriptableDicomExport", "never called"), ("RemoveBeam", "EXECUTED")])  # stops: Last is not called
        self.assertEqual(calls, [{probe.BOGUS: 0}] * 3)
        self.assertIn("<redacted> plan", records[0]["detail"])
        ignored = Scripted(GetPlanningExamination=Wrapper(info, calls, refuse=False), CopyBeam=Wrapper(info, calls))
        records = probe.validate_commands({"BeamSet": ignored}, (), paths, {"BeamSet": ("CopyBeam",)})
        self.assertEqual([(r["name"], r["result"]) for r in records], [("GetPlanningExamination", "EXECUTED")])


class ResultTests(unittest.TestCase):
    def test_objects_sources_and_one_result_file(self):
        case = Scripted()
        objects = probe.read_objects({"Case": case}, {"DOE", "JANE"}, {"Case": "Case", "Plan": "Plan"})
        self.assertEqual(objects["Plan"]["path"], "Plan")
        self.assertIn("unreachable", objects["Plan"])
        self.assertTrue(objects["Case"]["help"].startswith("<<ScriptObject instance details omitted>>"))
        self.assertNotIn("DOE", objects["Case"]["help"])
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "connect"
            (package / "sub").mkdir(parents=True)
            (package / "__init__.py").write_text("x = 1\n")
            (package / "sub" / "types.pyi").write_text("y: int\n")
            (package / "data.bin").write_bytes(b"\0")
            fake = types.ModuleType("connect")
            fake.__file__ = str(package / "__init__.py")
            saved = sys.modules.get("connect")
            sys.modules["connect"] = fake
            try:
                sources = probe.read_sources(("connect",))
            finally:
                if saved is None:
                    sys.modules.pop("connect")
                else:
                    sys.modules["connect"] = saved
            self.assertEqual(sources, {"connect/__init__.py": "x = 1\n", "connect/sub/types.pyi": "y: int\n"})
            result = {"objects": objects, "items": [], "commands": [], "validate": [], "sources": sources}
            result["summary"] = probe.summary(result)
            path = probe.write_result(folder, result, datetime.datetime(2026, 11, 27, 10, 0, 0))
            self.assertEqual(Path(path).name, "rs_probe_20261127_100000.json")
            saved_result = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(saved_result["probed"], "2026-11-27T10:00:00")
            self.assertIn("objects: 1 reached, unreachable: Plan", saved_result["summary"])

    def test_run_on_the_emulator_and_build_the_export_from_its_file(self):
        session = Session.from_fixture(_ROOT / "fixtures" / "observed" / "g1_ls_4dct.json")
        with session.activate():
            from connect import get_current
            roots = {name: get_current(name) for name in ("Patient", "Case", "Plan", "BeamSet", "Examination")}
            before = len(session.trace)
            saved = []
            result = probe.run(roots, save=lambda partial: saved.append((partial.get("running"),
                                                                         sorted(partial))))
            called = {t["name"] for t in session.trace[before:]}
        self.assertEqual(len([r for r in result["items"] if not r.get("new")]), 237)
        self.assertEqual(len([r for r in result["commands"] if not r.get("new")]), 487)
        # without VALIDATE and SETTERS only the read-only queries are called
        self.assertEqual({t["kind"] for t in session.trace[before:]}, {"call"})
        self.assertLessEqual(called, {name for _, name, _, _ in probe.QUERIES} | {"MachineFeasibilityTest"})
        self.assertIn("GetIsocenterData", called)  # its Name read from the beam's isocenter
        self.assertEqual((result["validate"], result["setters"]), ([], []))
        self.assertEqual([running for running, _ in saved], ["objects", "items", "commands", "connect", "behaviour",
                                                             "sources", "devices", "queries", "hints", "bridge",
                                                             "census", None])
        self.assertIn("queries", saved[9][1])  # a run ended in the bridge section keeps every section before it
        self.assertNotIn("running", result)
        self.assertEqual({probe.leaf_kind(b) for b in result["devices"]["beams"]}, {"list of 2: float64 46, float64 46"})
        self.assertEqual(result["devices"]["machines"], {})  # no MachineDB root: GetTreatmentMachine is not called
        self.assertEqual(result["bridge"], {})  # no pythonnet: the scripting service is not asked
        lines = {line.split(":")[0]: line for line in result["summary"]}
        self.assertTrue(lines["hints"].startswith("hints: assemblies: -; bridge types 0;"))
        # the emulator's objects give no RayStation help, so the census meets the roots and what the queries
        # returned (no MachineDB root: no machine), each with its dir()
        self.assertEqual(lines["census"], "census: 3 types (3 not among the objects section's) from 8 objects, "
                                          "stopped: complete; read errors 0")
        self.assertEqual(lines["behaviour"], "behaviour: missing member raises AttributeError 5; collections 7")
        with tempfile.TemporaryDirectory() as folder:
            path = probe.write_result(folder, result, datetime.datetime(2026, 11, 27, 10, 0, 0))
            exporter.from_probe(path, Path(folder) / "export")  # the emulator lists no dir() names or RS help
            environment = json.loads((Path(folder) / "export" / "api_catalog.json").read_text())["environment"]
            self.assertEqual(environment["from_probe"], "rs_probe_20261127_100000.json")
            self.assertEqual(sorted(p.name for p in (Path(folder) / "export").iterdir()), sorted(exporter.RESULT_FILES))

    @unittest.skipUnless(_CATALOG.exists(), "rs_api/ is a local, untracked capture")
    def test_from_probe_rebuilds_the_captured_contracts(self):
        catalog = json.loads(_CATALOG.read_text(encoding="utf-8"))
        docs = {s["path"]: s["documentation"] for s in catalog["sources"] if s.get("path")}
        listed = {}
        for member in catalog["members"]:
            if member["source"]["method"] == "runtime_static_lookup" and member.get("runtime_availability") == "listed":
                listed.setdefault(member["owner"], set()).add(member["name"])
        objects = {kind: {"path": path, "py_type": "PyScriptObject", "py_module": "connect.connect_cpython",
                          "help": docs[path], "dir": sorted(listed.get(path, ()))}
                   for kind, path in probe.PATHS.items()}
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "probe.json"
            source.write_text(json.dumps({"python": "3.8.7", "objects": objects, "sources": {}}), encoding="utf-8")
            exporter.from_probe(source, Path(folder) / "export")
            rebuilt = contracts_tool.build(json.loads((Path(folder) / "export" / "api_catalog.json").read_text()))
        expected = json.loads((_ROOT / "src" / "rs_emulator" / "data" / "contracts.json").read_text())
        self.assertEqual(rebuilt["types"], {k: v for k, v in expected["types"].items() if "census" not in v})


def fake_beam(name, shifter, leaves=None):
    layer = SimpleNamespace(RangeShifterSetting=None, LeafPositions=leaves)
    return SimpleNamespace(Name=name, RangeShifterId=shifter, RangeModulatorId=probe.ZERO_GUID, SnoutId="Slide_out",
                           Segments=[layer] if leaves is not None else [])


class DevicesTests(unittest.TestCase):
    def test_range_shifter_readings_and_leaves_of_every_beam(self):
        import numpy as np
        listed = "303eeb63-ef32-45d4-860f-9cae11734ae6"
        g2 = SimpleNamespace(DicomPlanLabel="1st-Lung", MachineReference=RsPoint(MachineName="G2"), Beams=[
            fake_beam("1G000", listed, [np.zeros(3), np.array([1.0, -2.0, 0.5])]),
            fake_beam("2G090", None, [np.zeros(0), np.zeros(0)]), fake_beam("3G180", probe.ZERO_GUID, []),
            fake_beam("4G270", "11111111-0000-0000-0000-000000000000")])
        case = SimpleNamespace(TreatmentPlans=[SimpleNamespace(Name="1st-Lung DOE", BeamSets=[g2])])
        calls = []

        def machine(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(RangeShifters=[SimpleNamespace(RangeShifterId=listed, Name="SNOUT_DEG_B")])
        roots = {"Case": case, "MachineDB": SimpleNamespace(GetTreatmentMachine=machine)}
        found = probe.beam_devices(roots, {"DOE"})
        self.assertEqual(calls, [{"machineName": "G2", "lockMode": None}])  # once per machine
        self.assertEqual(found["machines"], {"G2": {listed: "SNOUT_DEG_B"}})
        beams = found["beams"]
        self.assertEqual(beams[0]["plan"], "1st-Lung <redacted>")
        self.assertEqual([probe.shifter_kind(b) for b in beams],
                         ["listed by the machine", "None", "zero GUID", "not listed by the machine"])
        self.assertEqual(beams[0]["first_layer"]["LeafPositions"]["elements"][1],
                         {"py_type": "ndarray", "dtype": "float64", "shape": "(3,)", "length": 3, "min": -2.0,
                          "max": 1.0})
        self.assertEqual([probe.leaf_kind(b) for b in beams],
                         ["list of 2: float64 3, float64 3", "list of 2: float64 0, float64 0", "list of 0", "unread"])
        self.assertEqual(len(probe.beam_devices(roots, limit=2)["beams"]), 2)
        line = probe.summary({"objects": {}, "items": [], "commands": [], "validate": [], "sources": {},
                              "devices": found})[-1]
        self.assertEqual(line, "devices: 4 beams; RangeShifterId: None 1, listed by the machine 1, not listed by "
                               "the machine 1, zero GUID 1; first-layer LeafPositions: list of 0 1, list of 2: float64 0, "
                               "float64 0 1, list of 2: float64 3, float64 3 1, unread 1")


class Client:
    """IScriptService as the 2026-11-27 hints reflected it; pythonnet 2.5 returns (result, out value)."""
    def __init__(self, members):
        self.members, self.calls = members, []

    def GetCurrent(self, kind):
        if kind == "Case":
            raise ValueError("no current Case")
        return "handle:" + kind

    def GetMembers(self, out, handle):
        self.calls.append(("GetMembers", handle))
        return SimpleNamespace(Condition="Success", ErrorMessage=""), self.members.get(handle, [])

    def GetParameters(self, out, member):
        raise AssertionError("RayStation 2023B ends the script here (NotImplementedException, 2026-11-27 18:17)")


def handle_holder(handle):
    """A PyScriptObject whose CPythonScriptObject keeps its ObjectHandle in a non-public field."""
    field = SimpleNamespace(FieldType=SimpleNamespace(Name="ObjectHandle"), GetValue=lambda target: handle)
    other = SimpleNamespace(FieldType=SimpleNamespace(Name="String"), GetValue=lambda target: "x")
    kind = SimpleNamespace(FullName="ScriptClient.CPythonScriptObject", BaseType=None,
                           GetFields=lambda flags: [other, field])
    return SimpleNamespace(_scriptObject=SimpleNamespace(GetType=lambda: kind))


class BridgeTests(unittest.TestCase):
    def test_members_and_their_access_from_the_service(self):
        member = lambda name, kind, handles=(): SimpleNamespace(Name=name, SignatureType=kind, ObjectHandles=handles)
        client = Client({"handle:Plan": [member("Name", "ReadOnly"), member("Comments", "Property"),
                                         member("AddNewPlan", "Method"), member("Broken", "Method")],
                         "handle:Beam": [member("BeamMU", "ReadOnly")]})
        roots = {"Plan": Scripted(), "Case": handle_holder("handle:Case")}
        roots["Case"].Beam = handle_holder("handle:Beam")
        paths = {"Plan": "Plan", "Case": "Case", "Beam": "Case.Beam", "Gone": "Case.Nothing"}
        found = probe.service_metadata(roots, {"DOE"}, paths, client=client, flags=0)
        self.assertEqual(found["Gone"]["path"], "Case.Nothing")
        self.assertIn("error", found["Gone"])
        self.assertEqual([m["signature_type"] for m in found["Beam"]["members"]], ["ReadOnly"])
        self.assertEqual(found["Case"]["members"], [])  # GetCurrent failed: the field's handle was used
        self.assertEqual(found["Plan"]["members"][2], {"name": "AddNewPlan", "signature_type": "Method", "handles": 0})
        self.assertEqual({c[0] for c in client.calls}, {"GetMembers"})
        items = [{"type": "Plan", "name": "Name", "help": "get"}, {"type": "Plan", "name": "Comments", "help": "get"},
                 {"type": "Beam", "name": "BeamMU", "help": "get"}]
        self.assertEqual(probe.access_mismatches(found, items), ["Plan.Comments: help get, service Property"])
        lines = probe.bridge_summary(found, items)
        self.assertTrue(lines[0].startswith("bridge: 3 of 4 objects answered (Gone: "))
        self.assertTrue(lines[0].endswith("members 5 (Method 2, Property 1, ReadOnly 2)"))
        self.assertEqual(lines[1], "bridge access vs help: 1 disagree: Plan.Comments: help get, service Property")
        numbers = {"Plan": {"members": [{"name": "Name", "signature_type": "19"}, {"name": "Comments",
                                                                                 "signature_type": "3"},
                                        {"name": "BeamSets", "signature_type": "5"}]}}
        self.assertEqual([probe.member_kind(m["signature_type"]) for m in numbers["Plan"]["members"]],
                         ["Property|Data|ReadOnly", "Property|Data", "Property|List"])
        self.assertEqual(probe.access_mismatches(numbers, items + [{"type": "Plan", "name": "BeamSets",
                                                                    "help": "ScriptCollection"}]),
                         ["Plan.Comments: help get, service Property|Data"])  # as RayStation 2023B returns them
        self.assertEqual(probe.service_metadata(roots), {})  # off RayStation: no pythonnet


class Broken(Helped):
    @property
    def Gone(self):
        raise RuntimeError("invalid object DOE")


class CensusTests(unittest.TestCase):
    def test_walks_every_reachable_type_once_within_its_bounds(self):
        spot = lambda: Helped(["Weights (get)"], Weights=1)
        layer = lambda: Helped(["Spots -> ScriptObject"], Spots=spot())
        line = Helped(["Speed (get)"], Speed=2)  # a second element type in the same collection
        beam = Helped(["Segments -> ScriptCollection", "Name (get)"], Segments=[layer() for _ in range(probe.CENSUS_ELEMENTS + 2)], Name="B")
        other = Helped(["Segments -> ScriptCollection", "Name (get)"], Segments=[line], Name="C")
        empty = Helped(["Segments -> ScriptCollection", "Name (get)"], Segments=[], Name="D")
        plan = Broken(["Beams -> ScriptCollection", "Gone -> ScriptObject", "Optimization -> ScriptObject"],
                      Beams=[empty, beam, other], Optimization=None)
        plan.__doc__ = "<<ScriptObject id=-1, 'DOE^JOHN'>>\n" + str(plan.__doc__)
        found = probe.census({"Plan": plan}, {"DOE"})
        paths = [t["path"] for t in found["types"]]
        self.assertEqual(paths, ["Plan", "Plan.Beams[0]", "Plan.Beams[1].Segments[0]", "Plan.Beams[2].Segments[0]",
                                 "Plan.Beams[1].Segments[0].Spots"])
        self.assertEqual(found["types"][1]["seen"], 3)
        self.assertEqual(found["types"][2]["seen"], probe.CENSUS_ELEMENTS)  # 2 layers more than are read
        self.assertEqual(found["types"][4]["seen"], probe.CENSUS_FOLLOW)  # Spots followed on CENSUS_FOLLOW layers only
        self.assertNotIn("DOE", found["types"][0]["help"])
        self.assertEqual(found["error_count"], 1)
        self.assertTrue(found["errors"][0].startswith("Plan.Gone: RuntimeError: invalid object <redacted>"))
        self.assertEqual(found["stopped"], "complete")
        self.assertEqual(probe.census({"Plan": plan}, limit=2)["stopped"], "MAX_CENSUS_OBJECTS")
        objects = {"Plan": {"dir": found["types"][0]["dir"]}}
        self.assertEqual(probe.census_summary(found, objects),
                         "census: 5 types (4 not among the objects section's) from %d objects, stopped: complete; "
                         "read errors 1" % found["visited"])

    def test_machines_become_roots(self):
        calls = []
        machine_db = SimpleNamespace(GetTreatmentMachine=lambda **kw: calls.append(kw) or ("machine", kw["machineName"]))
        found = probe.machine_roots({"MachineDB": machine_db}, ["G2", "G1_LS", "G2"])
        self.assertEqual(found, {"Machine:G1_LS": ("machine", "G1_LS"), "Machine:G2": ("machine", "G2")})
        self.assertEqual(calls[0], {"machineName": "G1_LS", "lockMode": None})
        self.assertEqual(probe.machine_roots({}, ["G2"]), {})

    def test_value_kinds_of_every_type_never_values(self):
        plan = Helped(["Name (get/set)", "Dose (get)", "Beams -> ScriptCollection", "Gone (get)"], Name="DOE plan",
                      Dose=1.5, Beams=[])
        found = probe.census({"Plan": plan}, {"DOE"})
        values = found["types"][0]["values"]
        self.assertEqual(values["Name"], {"py_type": "str", "result": "value"})
        self.assertEqual(values["Dose"], {"py_type": "float", "result": "value"})
        self.assertEqual(values["Gone"]["result"], "unreadable")
        self.assertNotIn("Beams", values)  # followed by the census, not described
        self.assertNotIn("DOE", json.dumps(values))
        self.assertNotIn("1.5", json.dumps(values))


class PrintingHelpTests(unittest.TestCase):
    def test_help_property_is_never_read(self):
        """connect's _help prints the help when read: it filled the RayStation log of 2026-11-27 18:17."""
        class Wrapped:
            _scriptMethod = 1

            @property
            def _help(self):
                raise AssertionError("printed the help")
        self.assertEqual(list(probe.inside(Wrapped())), ["_scriptMethod"])


class SourcesTests(unittest.TestCase):
    def test_namespace_package_and_distribution_read_without_import(self):
        """raystation.v2025 (installed in the 2023B Python) is a distribution whose raystation package has no
        __init__: the 2026-11-27 18:00 run read none of it."""
        with tempfile.TemporaryDirectory() as folder:
            site = Path(folder)
            (site / "raystation" / "v2025").mkdir(parents=True)
            (site / "raystation" / "v2025" / "__init__.py").write_text("raise RuntimeError('imported')\n")
            (site / "raystation" / "v2025" / "beam_set.pyi").write_text("def ComputeDose(DoseAlgorithm: str): ...\n")
            (site / "extra").mkdir()
            (site / "extra" / "only_in_record.pyi").write_text("x: int\n")
            info = site / "raystation.v2025-17.0.0.0.dist-info"
            info.mkdir()
            (info / "METADATA").write_text("Metadata-Version: 2.1\nName: raystation.v2025\nVersion: 17.0.0.0\n")
            (info / "RECORD").write_text("raystation/v2025/__init__.py,,\nraystation/v2025/beam_set.pyi,,\n"
                                         "extra/only_in_record.pyi,,\n")
            sys.path.insert(0, folder)
            try:
                sources = probe.read_sources(("raystation",), ("raystation",))
            finally:
                sys.path.remove(folder)
                sys.modules.pop("raystation", None)
            self.assertNotIn("raystation.v2025", sys.modules)
        self.assertEqual(sorted(sources), ["raystation.v2025/extra/only_in_record.pyi",
                                           "raystation/v2025/__init__.py", "raystation/v2025/beam_set.pyi"])
        self.assertEqual(sources["raystation/v2025/beam_set.pyi"], "def ComputeDose(DoseAlgorithm: str): ...\n")


class Event:
    """A .NET event as pythonnet offers it: handlers are added with +=."""
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class HintsTests(unittest.TestCase):
    def test_documentation_files_types_and_scrubbing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "sub" / "deeper").mkdir(parents=True)
            (root / "ScriptClient.xml").write_text("<doc/>")
            (root / "Other.xml").write_text("<x/>")
            (root / "ScriptClient.dll").write_bytes(b"\0")
            (root / "sub" / "api.pyi").write_text("def f(x: int) -> None: ...")
            (root / "sub" / "deeper" / "too_deep.pyi").write_text("")
            listed, copied = probe.doc_files([folder, str(root / "missing")])
            self.assertEqual([Path(f["path"]).relative_to(root).as_posix() for f in listed],
                             ["Other.xml", "ScriptClient.xml", "sub/api.pyi"])
            self.assertEqual({Path(k).name: v for k, v in copied.items()},
                             {"ScriptClient.xml": "<doc/>", "api.pyi": "def f(x: int) -> None: ..."})
            self.assertEqual(len(probe.doc_files([folder], limit=1)[0]), 1)
        method = NetMethodInfo("GetCurrent", [NetParameter("objectType", "System.String")], "System.Object")
        service = SimpleNamespace(FullName="ScriptClient.IScriptClient", IsInterface=True, IsEnum=False,
                                  GetMethods=lambda: [method], GetProperties=list)
        assembly = SimpleNamespace(GetName=lambda: SimpleNamespace(Name="ScriptClient"),
                                   GetExportedTypes=lambda: [service, service])
        types_ = probe.reflect_types([assembly], limit=1)
        self.assertEqual(types_, [{"assembly": "ScriptClient", "type": "ScriptClient.IScriptClient",
                                   "kind": "interface", "methods": [{"name": "GetCurrent", "parameters": [
                                       {"name": "objectType", "type": "System.String", "optional": False,
                                        "default": None}], "returns": "System.Object"}], "properties": []}])
        self.assertEqual(probe.loaded_assemblies(), ([], []))  # no pythonnet here
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "ScriptClient" / "deeper").mkdir(parents=True)
            for name in ("RaySearch.Scripting.dll", "RayStation.exe", "ScriptClient/ScriptClient.dll",
                         "ScriptClient/deeper/hidden.dll"):
                (root / name).write_bytes(b"MZ")
            files = probe.install_files(folder)
            self.assertEqual([f["path"] for f in files], ["RaySearch.Scripting.dll", "RayStation.exe",
                                                          "ScriptClient/ScriptClient.dll"])
            loaded, event = [], Event()
            assembly = SimpleNamespace(ReflectionOnlyLoadFrom=lambda path: loaded.append(Path(path).name) or path)
            system = SimpleNamespace(Reflection=SimpleNamespace(Assembly=assembly),
                                     AppDomain=SimpleNamespace(CurrentDomain=SimpleNamespace(
                                         ReflectionOnlyAssemblyResolve=event)))
            found = probe.install_assemblies(folder, files, {"ScriptClient"}, system)
            self.assertEqual(loaded, ["RaySearch.Scripting.dll"])  # metadata only; the loaded ScriptClient skipped
            self.assertEqual(len(found), 1)
            self.assertEqual(len(event.handlers), 1)  # references resolve from the installation folder
            reference = event.handlers[0](None, SimpleNamespace(Name="ScriptClient, Version=14.0.0.0"))
            self.assertEqual(Path(reference).relative_to(root).as_posix(), "ScriptClient/ScriptClient.dll")
        self.assertEqual(probe.scrub_tree({"C:/Users/jdoe/a": ["jdoe", 1]}, {"jdoe"}),
                         {"C:/Users/<redacted>/a": ["<redacted>", 1]})


OBSERVED = _ROOT / "fixtures" / "observed" / "g1_ls_4dct.json"


def observed_roots():
    from connect import get_current
    return probe.read_roots(get_current)


class RootsAndConnectTests(unittest.TestCase):
    def test_every_root_name_and_a_made_up_one_are_asked(self):
        asked = []

        def get_current(name):
            asked.append(name)
            if name in ("ui", probe.BOGUS_ROOT):
                raise ValueError("Unknown context %s; valid: Patient, Case" % name)
            return Helped([], Name=name)
        roots, records = probe.read_roots(get_current)
        self.assertEqual(asked, list(probe.ROOT_NAMES) + [probe.BOGUS_ROOT])
        self.assertEqual(sorted(roots), sorted(n for n in probe.ROOT_NAMES if n != "ui"))
        self.assertEqual(records["Case"], "Helped")
        self.assertEqual(records[probe.BOGUS_ROOT], {"error": "ValueError: Unknown context ProbeNoSuchRoot; valid: "
                                                              "Patient, Case"})

    def test_connect_members_are_described_and_never_called(self):
        def get_current(name):
            """Returns the current object."""
            raise AssertionError("called")
        module = types.ModuleType("connect")
        module.__dict__.update(get_current=get_current, VERSION="1.0", _hidden=1)
        found = probe.connect_members(module)
        self.assertEqual(sorted(found), ["VERSION", "get_current"])
        self.assertEqual(found["get_current"]["signature"], "(name)")
        self.assertEqual(found["get_current"]["doc"], "Returns the current object.")
        self.assertEqual(found["VERSION"], {"py_type": "str", "callable": False, "module": "None"})


class BehaviourTests(unittest.TestCase):
    def test_bridge_behaviour_on_the_emulator(self):
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            roots, _ = observed_roots()
            found = probe.bridge_behaviour(roots)
        self.assertEqual(found["missing_member"]["Case"]["getattr"]["error_type"], "AttributeError")
        self.assertEqual(found["missing_member"]["Case"]["hasattr"], {"py_type": "bool", "value": False})
        plans = found["collections"]["Case.TreatmentPlans"]
        self.assertEqual(plans["len"], {"py_type": "int", "value": 1})
        self.assertEqual(plans["index past the end"]["error_type"], "IndexError")
        self.assertEqual(plans["index by name"], {"py_type": "Plan"})
        self.assertEqual(found["identity"]["Case"]["is"], {"py_type": "bool", "value": True})
        self.assertIn("str", found["text"]["Case"])

    def test_a_raystation_style_missing_member_is_recorded_not_raised(self):
        point = RsPoint(x=1.0)  # raises KeyError: hasattr itself raises then
        found = probe.bridge_behaviour({"Point": point}, collections=("Point.Nothing",))
        self.assertEqual(found["missing_member"]["Point"]["getattr"]["error_type"], "KeyError")
        self.assertEqual(found["missing_member"]["Point"]["hasattr"]["error_type"], "KeyError")
        self.assertIn("error", found["collections"]["Point.Nothing"])


class QueriesTests(unittest.TestCase):
    def test_queries_on_the_emulator(self):
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            roots, _ = observed_roots()
            records, objects = probe.run_queries(roots, {"machines": {}}, {"SYNTHETIC-001"})
        by_name = {}
        for record in records:
            by_name.setdefault(record["name"], []).append(record)
        machines = by_name["QueryCommissionedMachineInfo"][0]
        self.assertEqual(machines["shape"]["elements"][0]["items"]["Name"], {"py_type": "str", "value": "G1_LS"})
        plans = by_name["QueryPlanInfo"][0]
        self.assertEqual(plans["shape"]["elements"][0]["items"]["Name"], {"py_type": "str"})  # patient data: no value
        self.assertEqual(plans["arguments"], ["Filter"])
        self.assertEqual(by_name["GetIsocenterData"][0]["result"], "returned")
        self.assertIn("not implemented", by_name["QueryTemplateMachineInfo"][0]["detail"])
        feasibility = {r["arguments"]["TreatmentMachineName"]: r["shape"]["value"]
                       for r in by_name["MachineFeasibilityTest"]}
        self.assertEqual(sorted(feasibility), ["G1_LS", "G2"])  # every commissioned machine
        self.assertIn("Invalid collimator angle", feasibility["G2"])
        self.assertLessEqual({"Machine:G1_LS", "Machine:G2", "Query:ClinicDB.GetSiteSettings"}, set(objects))
        self.assertNotIn("Query:Case.QueryPlanInfo", objects)  # a list is no census root
        self.assertNotIn("SYNTHETIC-001", json.dumps(records))

    def test_unreachable_objects_and_arguments(self):
        queries = (("Case", "QueryPlanInfo", {"Filter": {}}, False),
                   ("BeamSet", "GetIsocenterData", {"Name": ("path", "BeamSet.Beams[0].Isocenter.Annotation.Name")},
                    False))
        records, objects = probe.run_queries({"BeamSet": SimpleNamespace(Beams=[])}, {}, queries=queries)
        self.assertEqual([r["result"] for r in records], ["unreachable", "unreachable"])
        self.assertEqual(objects, {})

    def test_shapes_keep_values_only_when_asked(self):
        value = {"CT": [1.5, "DOE scan"], "n": None}
        self.assertEqual(probe.shape(value, False), {"py_type": "dict", "count": 2, "items": {
            "CT": {"py_type": "list", "count": 2, "elements": [{"py_type": "float"}]}, "n": {"py_type": "NoneType"}}})
        kept = probe.shape(value, True, {"DOE"})
        self.assertEqual(kept["items"]["CT"]["elements"], [{"py_type": "float", "value": 1.5},
                                                           {"py_type": "str", "value": "<redacted>"}])


class FakeBeam:
    """A RayStation-like object: help text in __doc__, properties that accept or refuse writes."""
    __doc__ = (" |  Data value descriptors:\n |    BeamMU (get)\n |    Name (get/set)\n |    SnoutPosition (get)\n"
               " |    Positions (get)\n |    Segments -> ScriptCollection\n |    Rows (get)")

    def __init__(self):
        self._mu, self._positions = 2.5, [SimpleNamespace(x=1.0, y=2.0)]
        self.Name = "B1"  # a plain attribute: settable
        self.Segments, self.Rows = [object()], [object()]

    @property
    def BeamMU(self):
        return self._mu

    @BeamMU.setter
    def BeamMU(self, value):
        self._mu = value + 1  # accepts, but stores another value

    @property
    def SnoutPosition(self):
        return 40.0  # no setter: AttributeError "can't set attribute"

    @property
    def Positions(self):
        return self._positions

    @Positions.setter
    def Positions(self, value):
        if not isinstance(value[0], dict):
            raise TypeError("expected dictionaries")
        self._positions = [SimpleNamespace(**p) for p in value]


class NonSequence:
    def __iter__(self):
        raise TypeError("iteration over non-sequence")


class SettersTests(unittest.TestCase):
    def test_values_of_raystation_objects_are_written_back_or_skipped(self):
        self.assertEqual(probe.writable_form([RsPoint(x=1.0, y=2.0)]), [{"x": 1.0, "y": 2.0}])
        self.assertEqual(probe.writable_form(RsPoint(x=1.0, y=2.0, z=3.0)), {"x": 1.0, "y": 2.0, "z": 3.0})
        for value in (NonSequence(), RsPoint(MachineName="G1")):
            with self.assertRaises(TypeError):
                probe.writable_form(value)
        self.assertTrue(probe.READ_ONLY.search("InvalidOperationException: Member BeamMU cannot be mutated directly."))

    def test_each_help_property_is_written_back_and_classified(self):
        paths = {"Beam": "BeamSet.Beams[0]", "Plan": "Plan", "MachineDB": "MachineDB"}
        machine_db = SimpleNamespace(__doc__=" |    Name (get/set)", Name="db")
        results = probe.probe_setters({"BeamSet": SimpleNamespace(Beams=[FakeBeam()]), "MachineDB": machine_db},
                                      paths=paths)
        got = {(r["path"], r["name"]): (r["help_access"], r["result"]) for r in results}
        self.assertEqual(got, {
            ("BeamSet.Beams[0]", "BeamMU"): ("get", "changed"),
            ("BeamSet.Beams[0]", "Name"): ("get/set", "settable"),
            ("BeamSet.Beams[0]", "SnoutPosition"): ("get", "read-only"),
            ("BeamSet.Beams[0]", "Positions"): ("get", "settable"),  # x/y objects are written back as dicts
            ("BeamSet.Beams[0]", "Rows"): ("get", "skipped"),
            ("Plan", None): (None, "unreachable"),
        })  # the databases are never written, nor object/collection items
        self.assertNotIn("40.0", json.dumps(results))  # values are never recorded

    def test_a_run_with_setters_writes_last_and_says_so(self):
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            roots, records = observed_roots()
            result = probe.run(roots, setters=True, root_records=records)
        self.assertTrue(result["setters_enabled"])
        self.assertTrue(result["setters"])
        self.assertTrue(any(line.startswith("setters: ") for line in result["summary"]))
        self.assertEqual(result["roots"]["ui"], {"error": "ValueError: Unknown RS context: ui"})


if __name__ == "__main__":
    unittest.main()
