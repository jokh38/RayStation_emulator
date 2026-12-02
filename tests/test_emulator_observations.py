"""The emulator against what RayStation showed (2026-11-23/24), and the clinic's scripts run on it without fakes."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_machine_override as T

from rs_emulator import InvalidOperationException, Session, UnsupportedAPIError
from rs_emulator.core import set_progress

ROOT = Path(__file__).resolve().parents[1]
OBSERVED = ROOT / "fixtures" / "observed" / "g1_ls_4dct.json"
CURRENT_CT = {"name": "CT 2024", "commissioning_time": "2024-05-01 00:00:00"}  # the fixture's CTs are on 2019's
M = T.M


def new_beam(beam_set, name="New"):
    return beam_set.CreatePBSIonBeam(Name=name, IsocenterData={"Position": {"x": 0, "y": 0, "z": 0}})


class LayerTests(unittest.TestCase):
    def test_scripted_layers_chain_their_weights_like_raystation(self):
        session = Session.synthetic()
        with session.activate():
            beam = new_beam(session.current["BeamSet"])
            sent = [([0.0, 0.25, 0.75], 0.5), ([0.1, 0.1], 0.3), ([0.2, 0.6], 0.25)]
            model = []
            for k, (weights, _) in enumerate(sent):
                positions = [{"x": 0.5 * i, "y": 0.0} for i in range(len(weights))]
                beam.CreatePBSIonSegment(NominalEnergy=150 - k, SpotPositions=positions, SpotWeights=weights)
                T.raystation_add_layer(model, 150 - k, positions, weights, 0.0)
            for layer, expected in zip(beam.Segments, model):
                for a, b in zip(layer.Spots.Weights, expected.Spots.Weights):
                    self.assertAlmostEqual(a, b)
                self.assertAlmostEqual(layer.RelativeWeight, sum(layer.Spots.Weights))
                self.assertEqual(layer.Spots.SpotGridSpacing, 0.0)  # set only by optimization
            self.assertAlmostEqual(sum(sum(s.Spots.Weights) for s in beam.Segments), 1.0)

    def test_refusals_seen_in_raystation(self):
        session = Session.synthetic()
        with session.activate():
            beam = new_beam(session.current["BeamSet"])
            with self.assertRaisesRegex(ValueError, "Allowed data combinations are ScannedFieldSize/SpotSpacing"):
                beam.CreatePBSIonSegment(NominalEnergy=150, SpotPositions=[{"x": 0, "y": 0}], SpotWeights=[1.0],
                                         SpotSpacing=0.4)
            with self.assertRaisesRegex(ValueError, "multiple of the minimum scan length"):  # 0.4 = 2 x 0.2 cm
                beam.CreatePBSIonSegment(NominalEnergy=150, SpotPositions=[{"x": 0, "y": 0}, {"x": 0.4, "y": 0}],
                                         SpotWeights=[0.0, 1.0])
            beam.CreatePBSIonSegment(NominalEnergy=150, SpotPositions=[{"x": 0, "y": 0}, {"x": 0.3997, "y": 0}],
                                     SpotWeights=[0.0, 1.0])  # RaySearch's adjustment passes
            session.line_segment_rule = False  # RayStation v2025 removed the constraint
            beam.CreatePBSIonSegment(NominalEnergy=140, SpotPositions=[{"x": 0, "y": 0}, {"x": 0.4, "y": 0}],
                                     SpotWeights=[0.0, 1.0])

    def test_an_isocenter_name_belongs_to_one_beam_set_of_a_plan(self):
        """RayStation 2023B refused the source's isocenter name in a second beam set of a plan (line weight probe,
        2026-11-26); beams of one beam set share it."""
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            case, bs = session.current["Case"], session.current["BeamSet"]
            iso = bs.GetIsocenterData(Name=bs.Beams[0].Isocenter.Annotation.Name)
            plan = case.AddNewPlan(PlanName="P", ExaminationName=bs.GetPlanningExamination().Name)
            sets = [plan.AddNewBeamSet(Name=name, ExaminationName=bs.GetPlanningExamination().Name,
                                       MachineName="G1_LS", Modality="Protons", TreatmentTechnique="LineScanning",
                                       PatientPosition="HeadFirstSupine", NumberOfFractions=1, CreateSetupBeams=False)
                    for name in ("A", "B")]
            sets[0].CreatePBSIonBeam(Name="1", IsocenterData=iso)
            sets[0].CreatePBSIonBeam(Name="2", IsocenterData=iso)
            with self.assertRaisesRegex(InvalidOperationException, "isocenter name must be unique within the "
                                                                   "treatment plan"):
                sets[1].CreatePBSIonBeam(Name="1", IsocenterData=iso)
            sets[1].CreatePBSIonBeam(Name="1", IsocenterData=dict(iso, Name="B", NameOfIsocenterToRef="B"))

    def test_range_shifter_is_taken_by_name(self):
        """RayStation 2023B refused G2's range shifter ID although G2 lists it (batch run and probe, 2026-11-25)."""
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            bs = session.current["BeamSet"]  # on G1_LS: SNOUT_DEG_S only
            iso = bs.GetIsocenterData(Name=bs.Beams[0].Isocenter.Annotation.Name)
            for value in ("895f6df1-993d-4365-bf4f-2e996b2cd86c", "SNOUT_DEG_B"):
                with self.assertRaisesRegex(InvalidOperationException, "The range shifter %s does not exist for the "
                                                                       "current treatment machine." % value):
                    bs.CreatePBSIonBeam(Name="RS " + value[:4], IsocenterData=iso, RangeShifter=value)
            beam = bs.CreatePBSIonBeam(Name="RS", IsocenterData=iso, RangeShifter="SNOUT_DEG_S")
            self.assertEqual(beam.RangeShifterId, "895f6df1-993d-4365-bf4f-2e996b2cd86c")  # stored as the ID

    def test_writes_raystation_allowed_and_refused(self):
        session = Session.synthetic()
        with session.activate():
            bs = session.current["BeamSet"]
            with self.assertRaisesRegex(InvalidOperationException, "Member BeamMU cannot be mutated directly."):
                bs.Beams[0].BeamMU = 50.0  # an existing beam (probe 2026-11-23)
            beam = new_beam(bs)
            beam.BeamMU = 50.0  # a beam the script just made (override run)
            self.assertEqual(beam.BeamMU, 50.0)
            spots = bs.Beams[0].Segments[0].Spots
            spots.Positions = [{"x": 1.0, "y": 0.0}, {"x": 1.5, "y": 0.0}, {"x": 2.0, "y": 0.0}]  # as 4DDD.py
            self.assertEqual(spots.Positions[0].x, 1.0)
            with self.assertRaises(ValueError):
                spots.Positions = [{"x": 0.0, "y": 0.0}]  # the spot count stays
            exam = session.current["Examination"]
            exam.Name = "Renamed"  # as copy_CT.py
            self.assertEqual(session.current["Case"].PatientModel.StructureSets["Renamed"].OnExamination, exam)
            with self.assertRaisesRegex(InvalidOperationException, "Member Weights cannot be mutated directly."):
                spots.Weights = [1.0, 1.0, 1.0]


class RecordTests(unittest.TestCase):
    def test_missing_members_and_times_as_raystation_showed(self):
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            bs, exam = session.current["BeamSet"], session.current["Examination"]
            with self.assertRaisesRegex(AttributeError, "^Object has no member 'Nothing'.$"):
                _ = bs.Nothing
            self.assertFalse(hasattr(bs, "Nothing"))
            reference = exam.EquipmentInfo.ImagingSystemReference
            with self.assertRaises(KeyError):  # a value record, as MachineReference in RayStation
                _ = reference.SystemName
            times = session.current["MachineDB"].GetCtImagingSystemsNameAndCommissionTime()
            self.assertNotEqual(times["CT 2024"], "2024-05-01 00:00:00")  # a System.DateTime, not text
            self.assertEqual(str(times["CT 2024"]), "2024-05-01 00:00:00")
            self.assertEqual(bs.GetIsocenterData(Name="Iso")["NameOfIsocenterToRef"], "Iso")

    def test_values_convert_as_connect_cpython_does(self):
        """Value types read in RayStation (tools/probe_raystation.py, 2026-11-27) and connect_cpython.py's conversion:
        every read is a new copy."""
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            bs = session.current["BeamSet"]
            reference = bs.MachineReference  # an ExpandoDictionary: a dict with attribute access
            self.assertEqual((reference["MachineName"], reference.MachineName, reference.get("Energy")),
                             (bs.MachineReference.MachineName,) * 2 + (None,))
            self.assertEqual(sorted(reference), ["CommissioningTime", "Energy", "MachineName"])
            reference.MachineName = "Other"  # allowed, on the copy only
            self.assertNotEqual(bs.MachineReference.MachineName, "Other")
            layer = bs.Beams[0].Segments[0]
            weights, positions = layer.Spots.Weights, layer.Spots.Positions
            self.assertEqual((type(weights).__name__, str(weights.dtype)), ("ndarray", "float64"))
            with self.assertRaisesRegex(ValueError, "truth value of an array"):
                bool(weights)
            weights[0] = 99.0
            positions[0]["x"] = 99.0
            self.assertEqual(type(positions), list)
            self.assertNotEqual(layer.Spots.Weights[0], 99.0)
            self.assertNotEqual(layer.Spots.Positions[0].x, 99.0)
            layer.Spots.Positions = positions  # as 4DDD.py and RaySearch's line segment adjustment write them
            self.assertEqual(layer.Spots.Positions[0].x, 99.0)
            left, right = layer.LeafPositions  # G1_LS has an MLC: 46 leaves, all retracted (probe 2026-11-27 18:29)
            self.assertEqual((len(left), float(left.min()), float(right.max())), (46, -9.4999, 9.4999))
            self.assertFalse(M.uses_aperture(bs.Beams[0]))  # the CHART_QA check: first leaf beyond -9 cm
            plan = session.current["Case"].AddNewPlan(PlanName="G2 plan", ExaminationName=bs.GetPlanningExamination().Name)
            g2 = plan.AddNewBeamSet(Name="G2", ExaminationName=bs.GetPlanningExamination().Name, MachineName="G2",
                                    Modality="Protons", TreatmentTechnique="LineScanning",
                                    PatientPosition="HeadFirstSupine", NumberOfFractions=1, CreateSetupBeams=False)
            beam = g2.CreatePBSIonBeam(Name="1", IsocenterData=dict(bs.GetIsocenterData(
                Name=bs.Beams[0].Isocenter.Annotation.Name), Name="G2 iso", NameOfIsocenterToRef="G2 iso"))
            segment = beam.CreatePBSIonSegment(NominalEnergy=150, SpotPositions=[{"x": 0, "y": 0}], SpotWeights=[1.0])
            self.assertEqual([len(side) for side in segment.LeafPositions], [0, 0])  # G2: no MLC

    def test_call_rules_of_connect_cpython(self):
        session = Session.synthetic()
        with session.activate():
            with self.assertRaisesRegex(TypeError, "^Method must be called with named arguments.$"):
                session.current["BeamSet"].GetPlanningExamination(1)
            set_progress("between -1 and 0 passes", -0.5)
            with self.assertRaisesRegex(ValueError, "^percentage must be between 0 and 100.$"):
                set_progress("too far", 101)


class GoalTests(unittest.TestCase):
    def test_prescription_and_optimization_functions(self):
        session = Session.synthetic()
        with session.activate():
            bs, plan = session.current["BeamSet"], session.current["Plan"]
            bs.AddRoiPrescriptionDoseReference(RoiName="Target", DoseValue=6000, DoseVolume=0,
                                               PrescriptionType="AverageDose", RelativePrescriptionLevel=0.98)
            bs.AddPoiPrescriptionDoseReference(PoiName="Isocenter", DoseValue=6000)
            primary = bs.Prescription.PrimaryPrescriptionDoseReference
            self.assertEqual((primary.OnStructure.Name, primary.PrescriptionType), ("Target", "AverageDose"))
            self.assertEqual([r.OnStructure.Name for r in bs.Prescription.PrescriptionDoseReferences],
                             ["Target", "Isocenter"])
            bs.SetAutoScaleToPrimaryPrescription(AutoScale=True)
            po = plan.PlanOptimizations[0]
            self.assertEqual((po.AutoScaleToPrescription, po.OptimizedBeamSets[0].DicomPlanLabel), (True, bs.DicomPlanLabel))
            falloff = po.AddOptimizationFunction(FunctionType="DoseFallOff", RoiName="External", IsConstraint=False)
            falloff.DoseFunctionParameters.LowDoseDistance = 1.5
            self.assertFalse(hasattr(falloff.DoseFunctionParameters, "FunctionType"))  # RaySearch's example relies on it
            eud = po.AddOptimizationFunction(FunctionType="TargetEud", RoiName="Target", IsConstraint=True, IsRobust=True)
            self.assertEqual((eud.DoseFunctionParameters.FunctionType, eud.UseRobustness), ("UniformEud", True))
            with self.assertRaises(UnsupportedAPIError):  # how RS stores beam restrictions is not recorded
                po.AddOptimizationFunction(FunctionType="MaxDose", RoiName="Target", RestrictToBeams=["Beam1"])
            with self.assertRaises(UnsupportedAPIError):
                po.AddOptimizationFunction(FunctionType="MaxLet_d", RoiName="Target")


class CtCopyTests(unittest.TestCase):
    def test_copy_roi_geometries_needs_every_argument(self):
        session = Session.synthetic()
        with session.activate():
            model, exam = session.current["Case"].PatientModel, session.current["Examination"]
            with self.assertRaisesRegex(TypeError, "TargetExaminationNamesToSkipAddedReg"):
                model.CopyRoiGeometries(SourceExamination=exam, TargetExaminationNames=[exam.Name], RoiNames=["Target"],
                                        ImageRegistrationNames=[])


class OverrideOnEmulatorTests(unittest.TestCase):
    """rs_machine_override.py's own functions on the observed fixture: plan reading, the CT copy, the rebuild and its
    copy check, and the goal copy; the final dose then stops, as no dose engine is emulated."""

    def test_conversion_up_to_the_dose(self):
        session = Session.from_fixture(OBSERVED)
        with session.activate(), tempfile.TemporaryDirectory() as drive:
            case, plan, bs = (session.current[k] for k in ("Case", "Plan", "BeamSet"))
            bs.AddRoiPrescriptionDoseReference(RoiName="PTV", DoseValue=6000, DoseVolume=95)
            po = plan.PlanOptimizations[0]
            with self.assertRaisesRegex(ValueError, "without restricting to beam set"):  # RayStation, 2026-11-25
                po.AddOptimizationFunction(FunctionType="MinDvh", RoiName="PTV", RestrictAllBeamsIndividually=True)
            po.AddOptimizationFunction(FunctionType="MinDvh", RoiName="PTV", RestrictAllBeamsIndividually=True,
                                       RestrictToBeamSet=bs.DicomPlanLabel).DoseFunctionParameters.DoseLevel = 6000
            po.AddOptimizationFunction(FunctionType="DoseFallOff", RoiName="External").DoseFunctionParameters.\
                RelativeLowDoseWeight = 2.0
            po.AddOptimizationFunction(FunctionType="MaxDose", RoiName="Cord", IsConstraint=True)
            machine_db = session.current["MachineDB"]
            _, machines, systems, times = M.patient_plans(session.current["Patient"], machine_db)
            rows = M.plan_rows(case, plan, machine_db, machines, systems, times, {})
            self.assertEqual((rows[0]["problem"], rows[0]["target"], rows[0]["ct_problem"], rows[0]["ct_target"]),
                             ("deprecated version", "G1_LS", "deprecated version", "CT 2024"))
            self.assertEqual(rows[0]["rebuild_problems"], {"G1_LS": [], "G2": [
                "beam 1G045: snout Short is not a snout of G2 (Slide_in, Slide_out); convert it by hand"]})
            jobs = [(case.CaseName, plan.Name, plan.Name + "_new", "Treatment-250430", [(bs.DicomPlanLabel, "G1_LS")],
                     "CT 2024")]
            with patch.object(M, "CT_EXPORT_ROOT", os.path.join(drive, "RS CT backup")), patch("sys.stderr"):
                _, notes, failed = M.run_copies(session.current["Patient"], jobs, machine_db,
                                                      patient_db=session.current["PatientDB"],
                                                      clinic_db=session.current["ClinicDB"])
            self.assertEqual(os.listdir(drive), [])  # the export folder was made and removed
        self.assertEqual(len(failed), 1)
        self.assertIn("UnsupportedAPIError: BeamSet.ComputeDose is cataloged but not implemented", failed[0])
        copy = case.TreatmentPlans[plan.Name + "_new"]
        copy_set = copy.BeamSets[0]
        self.assertEqual(copy_set.GetPlanningExamination().Name, "Treatment-250430-copied")
        self.assertEqual(str(copy_set.MachineReference.CommissioningTime), "2024-01-01 00:00:00")  # the current version
        ct = case.Examinations["Treatment-250430-copied"]
        self.assertEqual(str(ct.EquipmentInfo.ImagingSystemReference.CommissioningTime), "2024-05-01 00:00:00")
        self.assertTrue(case.PatientModel.StructureSets[ct.Name].RoiGeometries["PTV"].HasContours())
        self.assertEqual(copy_set.Prescription.PrimaryPrescriptionDoseReference.OnStructure.Name, "PTV")
        self.assertEqual(len(copy.PlanOptimizations[0].Constraints), 1)
        objectives = copy.PlanOptimizations[0].Objective.ConstituentFunctions
        self.assertEqual([f.UseBeamSpecificForAllBeams for f in objectives], [True, False])
        self.assertEqual(objectives[1].DoseFunctionParameters.RelativeLowDoseWeight, 2.0)
        self.assertEqual([round(m, 4) for m in (bs.Beams[0].BeamMU, copy_set.Beams[0].BeamMU)], [120.0, 120.0])
        self.assertEqual(copy_set.Beams[0].InitialCollimatorAngle, 270.0)  # G1 machines support 0..360
        self.assertEqual(notes, ["CT Treatment-250430 copied to Treatment-250430-copied with imaging system CT 2024"])


class ProbeTests(unittest.TestCase):
    def test_the_ambiguity_probe_reports_every_question(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe_ambiguous", ROOT / "tools" / "probe_ambiguous.py")
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            bs, plan = session.current["BeamSet"], session.current["Plan"]
            bs.AddRoiPrescriptionDoseReference(RoiName="PTV", DoseValue=6000, DoseVolume=95)
            plan.PlanOptimizations[0].AddOptimizationFunction(FunctionType="DoseFallOff", RoiName="External")
            report = probe.report()
        for k in range(1, 10):
            self.assertIn("======== Q%d " % k, report)
        self.assertIn("G2           str \"Beam '1G045' is infeasible due to the following broken rules:\\n  Invalid "
                      "collimator angle\\n\"", report)
        self.assertIn("Prescription.DosePrescriptions: <AttributeError: Object has no member 'DosePrescriptions'.>", report)
        self.assertIn("group 4DCT 250430 (Type Collection4dct)", report)
        self.assertNotIn("Synthetic^Patient", report)  # no patient names or IDs
        self.assertNotIn("SYNTHETIC-001", report)

    def test_the_batch_failure_probe_reports_every_question(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe_batch_failures", ROOT / "tools" / "probe_batch_failures.py")
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            report = probe.report()
        for k in range(1, 12):
            self.assertIn("======== R%d " % k, report)
        self.assertIn("is no phase plan <plan>_<phase CT>", report)  # the fixture's plan is a source plan
        self.assertIn("Segments[0].Spots present", report)
        self.assertNotIn("SECTION FAILED", report)
        self.assertIn("range shifter list RangeShifters: 2 item(s)", report)  # read although the help omits it
        self.assertIn("snout list Snouts: <AttributeError", report)  # a missing member is reported, not listed
        self.assertIn("beam 1G045 SnoutId Short: in no machine list", report)
        self.assertNotIn("Synthetic^Patient", report)  # no patient names or IDs
        self.assertNotIn("SYNTHETIC-001", report)

    def line_weight_probe(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe_line_weights", ROOT / "tools" / "probe_line_weights.py")
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        return probe

    def test_the_line_weight_probe_reports_every_section(self):
        probe = self.line_weight_probe()
        session = Session.from_fixture(OBSERVED)
        lines = []
        with session.activate(), patch.object(probe, "PERIOD", 1.0):  # the fixture's first layer then splits
            report = probe.report(lines.append)
        self.assertEqual("\n".join(lines), report)  # main() writes each line as it comes
        self.assertNotIn("setup failed", report)  # each trial's beam set has its own isocenter name
        for title in ("L1 ", "L2 ", "L3 ", "L4 ", "E1-E11 "):
            self.assertIn("======== " + title, report)
        self.assertNotIn("SECTION FAILED", report)
        for k in range(1, 12):
            self.assertIn("\nE%d " % k, report)
        self.assertIn("phase 00: 1 layers split, 1 layers deleted, fewest 3.21e+00 MU/cm (beam 1G045 layer 1)", report)
        # spot removal leaves a 1.6 cm line start that fix_line_start cannot move (not along x or y) and two gaps;
        # weight-0 spots at the removed spot before each bring every segment back to the source's MU per cm
        self.assertRegex(report, r"\nE4 .*MU/cm 3\.215e\+00\.\.")
        self.assertRegex(report, r"\nE5 .*MU/cm 1\.287e\+01\.\.1\.287e\+01")
        self.assertRegex(report, r"\nE7 .*MU/cm 1\.287e\+01\.\.1\.287e\+01")
        self.assertRegex(report, r"\nE3 .*MU/cm 1\.287e\+01\.\.1\.287e\+01")
        self.assertNotIn("Synthetic^Patient", report)  # no patient names or IDs
        self.assertNotIn("SYNTHETIC-001", report)

    def test_the_line_weight_probe_copies_the_override(self):
        import inspect
        probe = self.line_weight_probe()
        self.assertEqual(inspect.getsource(probe.adjust_line_segments), inspect.getsource(M.adjust_line_segments))
        for name in ("LINE_SEGMENT_TOLERANCE", "TREATMENT_TECHNIQUES"):
            self.assertEqual(getattr(probe, name), getattr(M, name), name)

    def phase_rebuild_probe(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("probe_phase_rebuild", ROOT / "tools" / "probe_phase_rebuild.py")
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        return probe

    def test_the_phase_rebuild_probe_restores_the_source_line_weights(self):
        import json
        probe = self.phase_rebuild_probe()
        config = json.loads(OBSERVED.read_text(encoding="utf-8"))
        config["machine_commissioning_time"] = "2024-01-01 00:00:00"  # the beam set on the current G1_LS
        lines = []
        with Session.from_dict(config).activate(), patch.object(probe, "PERIOD", 1.0):  # layer 1 then splits
            report = probe.report(lines.append)
        self.assertEqual("\n".join(lines), report)  # main() writes each line as it comes
        self.assertNotIn("STOPPED", report)
        self.assertIn("fillers: 1.145e+01 MU/cm = 1.05 x the source's fewest (1.091e+01 MU/cm", report)
        self.assertIn("phase 00: 1 layers split, fewest 3.21e+00 MU/cm (beam 1G045), after the rebuild 1.15e+01", report)
        self.assertIn("phase to fix 00; phase to compare 50", report)
        self.assertIn("A phase 00: weighted segments 3.214e+00..", report)  # the batch's way: bridges
        # the source's segments and the fillers at 1.05 x the source's fewest, nothing below
        self.assertIn("B phase 00: weighted segments 1.146e+01..1.287e+01 MU/cm", report)
        self.assertIn("B PRB", report)
        self.assertRegex(report, r"B PRB\d+B00: 1 beams rebuilt, 2 fillers adding ")
        self.assertIn("beam 1G045: spot MU B/A over 3 spots: 1.000000..1.000000", report)
        self.assertIn("======== S3 phase 50", report)
        self.assertNotIn("Synthetic^Patient", report)  # no patient names or IDs
        self.assertNotIn("SYNTHETIC-001", report)

    def test_the_phase_rebuild_probe_stops_on_an_older_machine_version(self):
        probe = self.phase_rebuild_probe()
        with Session.from_fixture(OBSERVED).activate():  # the fixture's beam set is on G1_LS 2021
            report = probe.report()
        self.assertIn("STOPPED: ValueError: beam set SyntheticBeamSet is on an older version of G1_LS", report)
        self.assertNotIn("PRB", report)  # nothing made

    def test_the_phase_rebuild_probe_fills_each_gap_at_the_given_line_weight(self):
        probe, weights = self.phase_rebuild_probe(), self.line_weight_probe()
        positions = [(0.4 * i, 0.0) for i in range(10)]
        source = [0.0] + [0.1] * 9
        kept = [0, 1, 2, 6, 7, 8, 9]  # spots 3-5 removed: a gap between 2 and 6
        points, kept_weights = [positions[i] for i in kept], [source[i] for i in kept]
        filled = probe.with_gap_fill(kept, points, kept_weights, positions, 0.0)
        self.assertEqual(filled[:2], weights.with_gap_spots(kept, points, kept_weights, positions))
        out_points, out_weights, fillers = probe.with_gap_fill(kept, points, kept_weights, positions, 0.05)
        self.assertEqual(fillers, [3])
        self.assertEqual(out_points[3], positions[5])  # the removed spot before the gap
        self.assertAlmostEqual(out_weights[3], 0.05 * 1.2)  # crossing from spot 2 to spot 5: 1.2 cm
        per_cm = [m for _, _, _, m in probe.segments(1.0, out_weights, out_points)]
        self.assertAlmostEqual(per_cm[2], 0.05)  # the filler segment at the given weight per cm
        self.assertTrue(all(abs(m - 0.25) < 1e-9 for k, m in enumerate(per_cm) if k != 2))  # the source's: 0.1/0.4

    def test_the_phase_rebuild_probe_dose_difference(self):
        import numpy as np
        probe = self.phase_rebuild_probe()
        a = np.ones((4, 5, 5))
        b = a.copy()
        b[0, 0, 0] = 1.03
        self.assertEqual(probe.dose_difference(a, b), "max A 1, B 1.03; largest |B-A| 3.00 % of max A; voxels above "
                         "10 %: 100, of them |B-A| > 2 %: 1.00 %, > 5 %: 0.00 %; integral B/A 1.00030")
        self.assertEqual(probe.dose_difference(a, b[:3]), "grids differ ((4, 5, 5), (3, 5, 5))")

    def test_the_phase_rebuild_probe_copies_the_override_and_the_line_weight_probe(self):
        import inspect
        probe, weights = self.phase_rebuild_probe(), self.line_weight_probe()
        self.assertEqual(inspect.getsource(probe.adjust_line_segments), inspect.getsource(M.adjust_line_segments))
        for name in ("segments", "extremes", "chained"):
            self.assertEqual(inspect.getsource(getattr(probe, name)), inspect.getsource(getattr(weights, name)), name)
        for name in ("DOSE_ALGORITHM", "LINE_SEGMENT_TOLERANCE", "TREATMENT_TECHNIQUES"):
            self.assertEqual(getattr(probe, name), getattr(M, name), name)


if __name__ == "__main__":
    unittest.main()
