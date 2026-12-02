import contextlib
import datetime
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("rs_api_access", _ROOT / "tools" / "rs_api_access.py")
tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tool)
_PROBE_SPEC = importlib.util.spec_from_file_location("probe_rs_setters", _ROOT / "tools" / "probe_rs_setters.py")
probe = importlib.util.module_from_spec(_PROBE_SPEC)
_PROBE_SPEC.loader.exec_module(probe)

HELP_LINES = [
    " |  Data value descriptors:",
    " |  ",
    " |    BeamMU (get)",
    " |      Beam MU.",
    " |    ",
    " |    Name (get/set)",
    " |      The name.",
    " |    ",
    " |    SnoutPosition (get)",
    " |      Snout position",
    " |      in cm.",
    " |    ",
]
HELP = "\n".join(HELP_LINES)
SEGMENT_HELP = ("CreatePBSIonSegment(..)\n  Creates a PBS ion field\n  Parameters:\n"
                "    SpotSpacing - The spot spacing.\n"
                "    SpotPositions - A list of spot positions. This is filled only for single spots\n"
                "      (not scannedFieldSize/SpotSpacing)\n"
                "    NominalEnergy - The nominal energy. Must be given.")
CATALOG = {
    "sources": [{"id": "runtime:BeamSet.Beams[0]", "path": "BeamSet.Beams[0]", "documentation": HELP}],
    "members": [{"kind": "method", "owner": "BeamSet.Beams[0]", "name": "CreatePBSIonSegment",
                 "documentation": SEGMENT_HELP,
                 "arguments": [{"name": n} for n in ("SpotSpacing", "SpotPositions", "NominalEnergy")]}],
}


class RsApiAccessTests(unittest.TestCase):
    def audit(self, source):
        return tool.audit(source, "s.py", tool.properties(CATALOG), tool.methods(CATALOG))

    def test_help_access_is_parsed_with_its_text(self):
        props = tool.properties(CATALOG)
        self.assertEqual(props[("BeamSet.Beams[0]", "Name")], ("get/set", "The name."))
        self.assertEqual(props[("BeamSet.Beams[0]", "SnoutPosition")], ("get", "Snout position in cm."))

    def test_get_property_is_flagged_unless_observed(self):
        report, flagged = self.audit("beam.SnoutPosition = 3\nbeam.BeamMU = 2\nbeam.Name = 'x'\nself.other = 1\n")
        self.assertTrue(flagged)
        text = "\n".join(report)
        self.assertIn("!! set  BeamSet.Beams[0].SnoutPosition (get) lines 1", text)
        self.assertIn("ok set  BeamSet.Beams[0].BeamMU (get) lines 2", text)  # OBSERVED: settable
        self.assertIn("ok set  BeamSet.Beams[0].Name (get/set) lines 3", text)
        self.assertNotIn("other", text)

    def test_a_marked_assignment_is_checked_against_its_object_only(self):
        report, flagged = self.audit("x.SnoutPosition = 3  # rs-api: BeamSet.Beams[0]\n")
        self.assertTrue(flagged)  # the marked object's own access still counts
        report, flagged = self.audit("x.Name = 'n'  # rs-api: BeamSet.Beams[0] (renamed)\n")
        self.assertFalse(flagged)
        self.assertIn("ok set  BeamSet.Beams[0].Name (get/set) lines 1", "\n".join(report))
        report, flagged = self.audit("x.Name = 'n'  # rs-api: Patient\n")
        self.assertTrue(flagged)
        self.assertIn("!! set  Patient.Name lines 1: no such property in the catalog", "\n".join(report))

    def test_calls_show_restrictions_of_the_keywords_passed_and_refusals(self):
        report, flagged = self.audit("b.CreatePBSIonSegment(NominalEnergy=1, SpotPositions=[], SpotWeights=[])\n")
        text = "\n".join(report)
        self.assertTrue(flagged)  # SpotWeights is not in this help
        self.assertIn("keywords not in the help: SpotWeights", text)
        self.assertIn("help: NominalEnergy - The nominal energy. Must be given.", text)
        self.assertIn("(not scannedFieldSize/SpotSpacing)", text)
        self.assertNotIn("SpotSpacing - The spot spacing", text)  # not passed
        report, _ = self.audit("b.CreatePBSIonSegment(SpotSpacing=0.4, SpotPositions=[])\n")
        self.assertIn("RayStation refuses these keywords: 'Allowed data combinations", "\n".join(report))
        self.assertTrue(report[1].startswith("!! call CreatePBSIonSegment(SpotPositions, SpotSpacing)"))

    def test_v2025_required_arguments_are_hints_only(self):
        required = {"CreatePBSIonSegment": {"NominalEnergy", "SpotPositions"}}
        report, flagged = tool.audit("b.CreatePBSIonSegment(NominalEnergy=1)\n", "s.py", tool.properties(CATALOG),
                                     tool.methods(CATALOG), required)
        self.assertFalse(flagged)
        self.assertTrue(report[1].startswith("?? call CreatePBSIonSegment(NominalEnergy)"))
        self.assertIn("v2025 typing requires SpotPositions (a hint: another RayStation version)", "\n".join(report))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hints.json"
            path.write_text(json.dumps({"types": {"A": {"F": {"status": "same", "arguments": {
                "X": {"required": True}, "Y": {"required": True}}}}, "B": {"F": {"status": "same", "arguments": {
                "X": {"required": True}, "Y": {"required": False}}}, "G": {"status": "different"}}}}))
            self.assertEqual(tool.required_in_v2025(path), {"F": {"X"}})  # required by every same-named hint

    @unittest.skipUnless((_ROOT / "rs_api" / "api_catalog.json").exists(), "rs_api/ is a local, untracked capture")
    def test_repository_scripts_pass_the_audit(self):
        scripts = [str(_ROOT / "scripts" / n) for n in ("rs_machine_override.py", "rs_4ddd_batch.py")]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            status = tool.main(["audit"] + scripts)
        self.assertEqual(status, 0, out.getvalue())


class FakeBeam:
    """A RayStation-like object: help text in __doc__, properties that accept or refuse writes."""
    __doc__ = HELP + "\n |    Positions (get)\n |      Spots.\n |    \n |    Segments (get)\n |      Layers.\n"

    def __init__(self):
        self._mu, self._positions = 2.5, [SimpleNamespace(x=1.0, y=2.0)]
        self.Name = "B1"  # a plain attribute: settable
        self.Segments = [object()]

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


class RsPoint:
    """RayStation's expando objects raise KeyError, not AttributeError, for a missing attribute."""
    def __init__(self, **values):
        self.__dict__["values"] = values

    def __getattr__(self, name):
        return self.__dict__["values"][name]


class NonSequence:
    def __iter__(self):
        raise TypeError("iteration over non-sequence")


class ProbeRsSettersTests(unittest.TestCase):
    def test_values_of_raystation_objects_are_written_back_or_skipped(self):
        self.assertEqual(probe.writable_form([RsPoint(x=1.0, y=2.0)]), [{"x": 1.0, "y": 2.0}])
        self.assertEqual(probe.writable_form(RsPoint(x=1.0, y=2.0, z=3.0)), {"x": 1.0, "y": 2.0, "z": 3.0})
        for value in (NonSequence(), RsPoint(MachineName="G1")):
            with self.assertRaises(TypeError):
                probe.writable_form(value)
        self.assertTrue(probe.READ_ONLY.search("InvalidOperationException: Member BeamMU cannot be mutated directly."))

    def test_each_help_property_is_written_back_and_classified(self):
        results = probe.probe({"BeamSet": SimpleNamespace(Beams=[FakeBeam()])}, ("BeamSet.Beams[0]", "Plan"))
        got = {(r["path"], r["name"]): (r["help_access"], r["result"]) for r in results}
        self.assertEqual(got, {
            ("BeamSet.Beams[0]", "BeamMU"): ("get", "changed"),
            ("BeamSet.Beams[0]", "Name"): ("get/set", "settable"),
            ("BeamSet.Beams[0]", "SnoutPosition"): ("get", "read-only"),
            ("BeamSet.Beams[0]", "Positions"): ("get", "settable"),  # x/y objects are written back as dicts
            ("BeamSet.Beams[0]", "Segments"): ("get", "skipped"),
            ("Plan", None): (None, "unreachable"),
        })
        self.assertNotIn("40.0", json.dumps(results))  # values are never recorded
        self.assertIn("read-only (1): BeamSet.Beams[0].SnoutPosition", probe.summary(results))
        lines = probe.table(results).split("\n")
        self.assertEqual(lines[0], "result\tproperty\thelp\tdetail")
        self.assertEqual(len(lines), 1 + len(results))  # every property, not a shortened list
        self.assertIn("settable\tBeamSet.Beams[0].Name\tget/set\t", lines)
        self.assertIn("unreachable\tPlan\t-\t", "\n".join(lines))
        with tempfile.TemporaryDirectory() as folder:
            text_path, json_path = probe.write_results(folder, results, datetime.datetime(2026, 11, 24, 9, 30, 5))
            self.assertEqual(Path(text_path).name, "rs_setter_probe_20261124_093005.txt")
            text = Path(text_path).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("RayStation setter probe 2026-11-24T09:30:05"))
            self.assertIn(probe.table(results), text)
            self.assertIn("read-only (1):", text)
            self.assertEqual(json.loads(Path(json_path).read_text(encoding="utf-8"))["results"], results)

    def test_audit_uses_the_probe_results(self):
        results = {"probed": "2026-11-24T10:00:00", "results": [
            {"path": "BeamSet.Beams[0]", "name": "SnoutPosition", "help_access": "get", "result": "settable",
             "detail": ""},
            {"path": "BeamSet.Beams[0]", "name": "Name", "help_access": "get/set", "result": "refused",
             "detail": "InvalidOperationException: locked"},
            {"path": "BeamSet.Beams[0]", "name": "BeamMU", "help_access": "get", "result": "read-only",
             "detail": "x"}]}
        saved = dict(tool.OBSERVED)
        try:
            with tempfile.TemporaryDirectory() as folder:
                observed = Path(folder) / "observed_access.json"
                observed.write_text(json.dumps(results), encoding="utf-8")
                for key, text in tool.load_observed(observed).items():
                    tool.OBSERVED.setdefault(key, text)
            report, flagged = RsApiAccessTests.audit(self, "b.SnoutPosition = 1\nb.Name = 'x'\nb.BeamMU = 2\n")
        finally:
            tool.OBSERVED.clear()
            tool.OBSERVED.update(saved)
        text = "\n".join(report)
        self.assertTrue(flagged)
        self.assertIn("ok set  BeamSet.Beams[0].SnoutPosition (get)", text)  # the probe set it
        self.assertIn("!! set  BeamSet.Beams[0].Name (get/set)", text)  # help says set, RayStation refused
        self.assertIn("RayStation: refused (probe 2026-11-24T10:00:00): InvalidOperationException: locked", text)
        self.assertIn("ok set  BeamSet.Beams[0].BeamMU (get)", text)  # the log observation written here wins


if __name__ == "__main__":
    unittest.main()
