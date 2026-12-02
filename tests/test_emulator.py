"""State, numerical, import-isolation and real child-process workflow contracts."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from rs_emulator import (
    DoseUnavailableError,
    InteractionRequiredError,
    InvalidOperationException,
    Session,
    UnsupportedAPIError,
)
from rs_emulator.cli import capabilities, hint_text
from rs_emulator.cli import main as cli_main
from rs_emulator.contracts import catalog, v2025_hints

ROOT = Path(__file__).resolve().parents[1]


class EmulatorTests(unittest.TestCase):
    def setUp(self):
        self.session = Session.synthetic()
        self.case = self.session.current["Case"]
        self.plan = self.session.current["Plan"]
        self.bs = self.session.current["BeamSet"]

    def test_context_collection_identity_named_index_and_empty_context(self):
        with self.session.activate():
            from connect import get_current
            self.assertIs(get_current("Plan"), self.case.TreatmentPlans[0])
            self.assertIs(get_current("BeamSet"), self.plan.BeamSets["SyntheticBeamSet"])
            self.assertEqual(self.plan.BeamSets.Count, 1)
            self.assertEqual(list(reversed(self.plan.BeamSets)), [self.bs])
            with self.assertRaises(KeyError):
                self.plan.BeamSets["missing"]
            with self.assertRaises(ValueError):
                get_current("not_an_rs_context")
        with Session().activate():
            from connect import get_current
            with self.assertRaises(RuntimeError):
                get_current("Patient")

    def test_activation_restores_nested_sessions_and_refuses_real_connect(self):
        other = Session.synthetic(patient={"id": "OTHER", "name": "Other^Synthetic"})
        original = sys.modules.get("connect")
        with self.session.activate():
            from connect import get_current
            with other.activate():
                self.assertEqual(get_current("Patient").PatientID, "OTHER")
            self.assertEqual(get_current("Patient").PatientID, "SYNTHETIC-001")
        self.assertIs(sys.modules.get("connect"), original)
        with patch.dict(sys.modules, {"connect": types.ModuleType("connect")}), \
                self.assertRaisesRegex(RuntimeError, "Refusing to replace"), self.session.activate():
            pass

    def test_contract_member_argument_readonly_and_unsupported_checks(self):
        self.assertFalse(hasattr(self.case, "InventedProperty"))
        with self.assertRaises(TypeError):
            self.case.AddNewPlan(PlanNmae="Typo", ExaminationName="SyntheticCT")
        with self.assertRaises(TypeError):
            self.case.AddNewPlan("Positional")
        with self.assertRaises(TypeError):
            self.case.AddNewPlan(ExaminationName="SyntheticCT")
        with self.assertRaisesRegex(InvalidOperationException, "^Member DicomPlanLabel cannot be mutated directly.$"):
            self.bs.DicomPlanLabel = "Mutated"  # as RayStation refuses a "(get)" member (probe 2026-11-23)
        with self.assertRaisesRegex(UnsupportedAPIError, "ComputeDose"):
            self.bs.ComputeDose(DoseAlgorithm="IonMonteCarlo", ForceRecompute=True)
        self.assertEqual(self.session.trace[-1]["status"], "error")
        self.assertEqual(self.session.trace[-1]["error_type"], "UnsupportedAPIError")
        self.case.Comments = "Test comment"
        self.assertEqual(self.case.Comments, "Test comment")
        self.assertEqual(self.session.trace[-1]["kind"], "property_write")

    def test_plan_creation_selection_load_prescription_and_save(self):
        new = self.case.AddNewPlan(PlanName="New", ExaminationName="SyntheticCT")
        self.assertIs(self.session.current["Plan"], self.plan)
        new.SetCurrent()
        self.assertIsNone(self.session.current["BeamSet"])
        bs = new.AddNewBeamSet(Name="NewBS", ExaminationName="SyntheticCT", MachineName="SYNTHETIC_PROTON",
                              Modality="Protons", TreatmentTechnique="LineScanning", NumberOfFractions=4)
        self.assertIs(self.session.current["BeamSet"], bs)
        beam = bs.CreatePBSIonBeam(Name="NewBeam", IsocenterData=bs.CreateDefaultIsocenterData(Position={"x": 0, "y": 0, "z": 0}))
        ref = bs.AddRoiPrescriptionDoseReference(RoiName="Target", DoseValue=800)
        self.assertEqual(ref.DoseValue, 800)
        self.assertEqual(beam.Isocenter.Position.z, 0)
        info = self.case.QueryPlanInfo(Filter={"Name": "^SyntheticPlan$"})[0]
        self.assertIs(self.case.LoadPlan(PlanInfo=info), self.plan)
        self.session.current["Patient"].Save()
        self.assertEqual(self.session.save_count, 1)
        saved = self.session.saved_state
        self.case.AddNewPlan(PlanName="Later", ExaminationName="SyntheticCT")
        self.assertEqual(len(saved["cases"][0]["plans"]), 2)
        with self.assertRaises(ValueError):
            self.case.AddNewPlan(PlanName="New", ExaminationName="SyntheticCT")
        self.assertEqual(self.plan.BeamSets.Count, 1)

    def test_duplicate_names_are_explicitly_ambiguous(self):
        self.case.AddNewPlan(PlanName="SyntheticPlan", ExaminationName="SyntheticCT", AllowDuplicateNames=True)
        with self.assertRaises(KeyError):
            self.case.TreatmentPlans["SyntheticPlan"]
        self.assertEqual(len(self.case.QueryPlanInfo(Filter={"Name": "^SyntheticPlan$"})), 2)

    def test_poi_coordinates_roi_geometry_and_centers(self):
        pm = self.case.PatientModel
        exam = self.session.current["Examination"]
        pm.CreatePoi(Name="NewPOI", Examination=exam, Point={"x": 0.5, "y": 0, "z": 0})
        geom = pm.StructureSets[exam.Name].PoiGeometries["NewPOI"]
        self.assertEqual(geom.Point.x, 0.5)
        geom.Point = {"x": 0, "y": 0, "z": 0}
        self.assertEqual(dict(geom.Point), {"x": 0, "y": 0, "z": 0})
        roi = pm.CreateRoi(Name="HighDose", Type="Control")
        geometry = pm.StructureSets[exam.Name].RoiGeometries[roi.Name]
        self.assertFalse(geometry.HasContours())
        roi.CreateRoiGeometryFromDose(DoseDistribution=self.plan.TreatmentCourse.TotalDose, ThresholdLevel=6000)
        self.assertTrue(geometry.HasContours())
        self.assertGreater(geometry.GetRoiVolume(), 0)
        center = geometry.GetCenterOfRoi()
        self.assertGreater(center.z, 0)
        with self.assertRaises(ValueError):
            geom.Point = {"x": float("nan"), "y": 0, "z": 0}
        with self.assertRaises(AttributeError):
            geom.Point.x = 1

    def test_interpolation_axes_spacing_frame_and_total_fraction_scaling(self):
        dose = self.bs.FractionDose
        point = {"x": 0.25, "y": 0.25, "z": 0.75}
        self.assertAlmostEqual(dose.InterpolateDoseInPoint(Point=point, PointFrameOfReference="SYNTHETIC-FOR"), 230)
        self.assertAlmostEqual(self.plan.TreatmentCourse.TotalDose.InterpolateDoseInPoint(
            Point=point, PointFrameOfReference="SYNTHETIC-FOR"), 6900)
        self.assertEqual(dose.GetDoseStatistic(RoiName="Target", DoseType="Average"), 200)
        maximum = self.plan.TreatmentCourse.TotalDose.GetCoordinateOfMaxDose()
        self.assertEqual(dict(maximum), {"x": 1.0, "y": 1.5, "z": 1.5})
        with self.assertRaises(ValueError):
            dose.InterpolateDoseInPoint(Point=point, PointFrameOfReference="Wrong frame")
        with self.assertRaises(ValueError):
            dose.InterpolateDoseInPoint(Point={"x": 100, "y": 0, "z": 0}, PointFrameOfReference="SYNTHETIC-FOR")
        with self.assertRaises(ValueError):
            dose.GetDoseAtRelativeVolumes(RoiName="Target", RelativeVolumes=[1.01])
        with self.assertRaises(ValueError):
            dose.GetDoseStatistic(RoiName="Target", DoseType="Invented")

    def test_weighted_dvh_flattening_and_empty_roi(self):
        s = Session.synthetic(grid={"shape": [1, 1, 3], "corner": {"x": -0.5, "y": -0.5, "z": -0.5},
                                   "spacing": {"x": 1, "y": 1, "z": 1}},
                              dose={"values": [[[10, 20, 30]]]},
                              rois=[{"name": "Target", "mask": [[[0.5, 0.5, 1]]]}, {"name": "Empty"}])
        dose = s.current["BeamSet"].FractionDose
        self.assertEqual(dose.GetDoseStatistic(RoiName="Target", DoseType="Average"), 22.5)
        np.testing.assert_equal(dose.GetDoseAtRelativeVolumes(RoiName="Target", RelativeVolumes=[0, 0.5, 0.5001, 0.75, 1]),
                                [30, 30, 20, 20, 10])
        np.testing.assert_equal(dose.GetRelativeVolumeAtDoseValues(RoiName="Target", DoseValues=[0, 20, 30, 31]),
                                [1, 0.75, 0.5, 0])
        volume = dose.GetDoseGridRoi(RoiName="Target").RoiVolumeDistribution
        self.assertEqual(volume.TotalVolume, 2)
        np.testing.assert_equal(volume.VoxelIndices, [0, 1, 2])
        np.testing.assert_equal(volume.RelativeVolumes, [0.25, 0.25, 0.5])
        self.assertEqual(dose.GetDoseStatistic(RoiName="Empty", DoseType="Max"), 0)
        self.assertEqual(dose.GetDoseAtRelativeVolumes(RoiName="Empty", RelativeVolumes=[0.5])[0], 0)

    def test_spot_and_layer_edits_invalidate_both_doses(self):
        segment = self.bs.Beams[0].Segments[0]
        with self.assertRaises(IndexError):
            segment.Spots.RemoveSpots(Indices=[20])
        self.assertTrue(self.bs.FractionDose._valid)
        segment.Spots.RemoveSpots(Indices=[1])
        self.assertEqual(len(segment.Spots.Positions), 2)
        self.assertFalse(self.plan.TreatmentCourse.TotalDose._valid)
        with self.assertRaises(DoseUnavailableError):
            self.bs.FractionDose.GetDoseStatistic(RoiName="Target", DoseType="Average")
        values = np.full(np.prod(self.session.grid.shape), 100.0)
        self.bs.FractionDose.SetDoseValues(Dose=values, CalculationInfo="synthetic test")
        self.assertEqual(self.plan.TreatmentCourse.TotalDose.GetDoseStatistic(RoiName="Target", DoseType="Average"), 3000)
        with self.assertRaises(ValueError):
            self.bs.FractionDose.DoseValues.DoseData[0, 0, 0] = 1
        segment.RemoveEnergyLayer()
        self.assertEqual(self.bs.Beams[0].Segments.Count, 0)
        self.assertFalse(self.bs.FractionDose._valid)

    def test_invalid_fixture_rejected_without_fabricating_values(self):
        for fixture in ({"typo": 1}, {"fractions": 0}, {"schema_version": 99},
                        {"grid": {"shape": [0, 2, 3]}},
                        {"dose": {"values": [[[float("nan")]]]}},
                        {"rois": [{"name": "Target", "mask": "invented"}]}):
            with self.subTest(fixture=fixture), self.assertRaises(ValueError):
                Session.from_dict(fixture)

    def test_scripted_input_actions_no_rollback_and_progress(self):
        with self.session.activate():
            from connect import CompositeAction, await_user_input, set_progress
            with self.assertRaises(InteractionRequiredError):
                await_user_input("Review")
            self.session.inputs.append("ack")
            self.assertEqual(await_user_input("Review"), "ack")
            with self.assertRaises(RuntimeError), CompositeAction("group"):
                self.case.Comments = "retained"
                raise RuntimeError("stop")
            self.assertEqual(self.case.Comments, "retained")
            set_progress("Complete", percentage=100)
            with self.assertRaises(ValueError):
                set_progress("Bad", percentage=101)
        self.assertTrue(any(e["kind"] == "action_end" and e["status"] == "error" for e in self.session.trace))

    def test_derived_contract_catalog_contains_metadata_only(self):
        data = catalog()
        captured = [t for t in data["types"].values() if "census" not in t]
        self.assertEqual(len(captured), 19)
        self.assertEqual(sum(len(t["methods"]) for t in captured), 487)
        self.assertEqual(sum(len(t["properties"]) for t in captured), 237)
        census = {name: t["census"] for name, t in data["types"].items() if "census" in t}
        self.assertGreater(len(census), 100)  # the probe's census, 2026-11-27 (G2: 120 types)
        self.assertEqual(census["OptimizationFunction"]["v2025_class"], "DoseBasedRoiFunction")  # EMULATOR_NAMES
        self.assertNotIn("DoseFunctionParameters", census)  # no census type had EudParameterA: supplemental stays
        self.assertNotIn("ScriptObject id=", json.dumps(data))
        self.assertTrue(all(set(m) == {"parameters", "signature_status", "requiredness", "return_type"}
                            for t in data["types"].values() for m in t["methods"].values()))
        self.assertTrue(next(r for r in capabilities("BeamSet") if r["method"] == "CreatePBSIonBeam")["implemented"])
        self.assertFalse(next(r for r in capabilities("BeamSet") if r["method"] == "ComputeDose")["implemented"])

    def test_v2025_hints_cover_every_contract_command(self):
        hints = v2025_hints()
        self.assertEqual({t: set(m) for t, m in hints["types"].items()},
                         {t: set(spec["methods"]) for t, spec in catalog()["types"].items() if spec["methods"]})
        rows = {(r["owner"], r["method"]): r for r in capabilities()}
        self.assertEqual(hint_text(rows[("Case", "MapDose")]["v2025"]),
                         "v2025: requires DoseDistribution, StructureRegistration")
        self.assertEqual(hint_text(rows[("BeamSet", "ComputeDose")]["v2025"]), "v2025: different arguments")
        self.assertEqual(rows[("BeamSet", "ComputeDose")]["v2025"]["missing_in_v2025"],
                         ["ComputeBeamDoses", "DoseAlgorithm", "ForceRecompute"])

    def test_new_sessions_are_fresh_and_nonfinite_error_traces_serializable(self):
        self.case.Comments = "Changed"
        other = Session.synthetic()
        self.assertEqual(other.current["Case"].Comments, "")
        with self.assertRaises(ValueError):
            self.bs.AddRoiPrescriptionDoseReference(RoiName="Target", DoseValue=float("nan"))
        json.dumps(self.session.trace, allow_nan=False)


class RunnerTests(unittest.TestCase):
    def run_script(self, directory, source, *extra):
        script = directory / "script.py"
        script.write_text(source, encoding="utf-8")
        output = directory / "run"
        result = subprocess.run([sys.executable, "-m", "rs_emulator.cli", "run", str(script),
                                 "--output", str(output), *extra], capture_output=True, text=True, check=False)
        return result, output

    def test_cli_runs_unchanged_imports_with_args_helpers_and_separate_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "helper.py").write_text("VALUE=7\n")
            result, output = self.run_script(directory, '''from connect import *
import sys
from pathlib import Path
from helper import VALUE
print(get_current("Patient").PatientID, VALUE, sys.argv[1])
Path("artifact.txt").write_text("local result")
get_current("Patient").Save()
''', "--", "script-argument")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SYNTHETIC-001 7 script-argument", (output / "stdout.log").read_text())
            self.assertTrue((output / "artifact.txt").exists())
            self.assertFalse((directory / "artifact.txt").exists())
            report = json.loads((output / "report.json").read_text())
            self.assertEqual(report["status"], "ok")
            self.assertEqual(report["after"]["save_count"], 1)
            self.assertEqual(report["python_executable"], sys.executable)

    def test_cli_unsupported_method_fails_and_writes_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, output = self.run_script(Path(tmp), 'from connect import get_current\nget_current("BeamSet").ComputeDose(DoseAlgorithm="IonMonteCarlo")\n')
            self.assertEqual(result.returncode, 1)
            report = json.loads((output / "report.json").read_text())
            self.assertEqual(report["error"]["type"], "UnsupportedAPIError")
            self.assertEqual(report["trace"][-1]["status"], "error")
            self.assertTrue(report["after"]["cases"][0]["plans"][0]["total_dose_valid"])

    def test_cli_timeout_and_existing_output_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result, output = self.run_script(directory, "import time\ntime.sleep(10)\n", "--timeout", "0.5")
            self.assertEqual(result.returncode, 124)
            self.assertEqual(json.loads((output / "report.json").read_text())["status"], "timeout")
            before = (output / "report.json").read_bytes()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli_main(["run", str(directory / "script.py"), "--output", str(output)])
            self.assertEqual((output / "report.json").read_bytes(), before)

    def test_cli_fixture_and_failed_script_leave_parent_context_unmodified(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, output = self.run_script(Path(tmp), 'from connect import get_current\nprint(get_current("Case").CaseName)\n',
                                              "--fixture", str(ROOT / "fixtures/synthetic/small_case.json"))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("SyntheticCase", (output / "stdout.log").read_text())
            self.assertNotIn("connect", sys.modules)


if __name__ == "__main__":
    unittest.main()
