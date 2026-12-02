"""Offline checks for scripts/rs_4ddd_start_phases.py: the 4DDD of every starting phase and their mean."""
import datetime
import inspect
import math
import os
import tempfile
import time
import unittest
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

import test_4ddd_batch as T
from test_emulator_observations import SinglePatientScriptTests

from rs_emulator import Session, UnsupportedAPIError
from rs_emulator.core import DateTime

B = T.B                                 # scripts/rs_4ddd_batch.py
D = T.load_script("4DDD")               # scripts/4DDD.py
S = T.load_script("rs_4ddd_start_phases")


def load_probe():
    import importlib.util
    with Session.synthetic().activate():
        spec = importlib.util.spec_from_file_location("probe_mc_uncertainty", T.ROOT / "tools" / "probe_mc_uncertainty.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


P = load_probe()                        # tools/probe_mc_uncertainty.py
GROUP = "4DCT 250430"
EXAMS = ["%02d-250430" % (10 * k) for k in range(10)]


def current_ct_config(period_layers=True, **fields):
    """SinglePatientScriptTests' fixture with its CTs on the current version of CT 2024 (the fixture's are on an
    older one, whose phase CTs run copies first: CtCopyTests), and fields added."""
    config = SinglePatientScriptTests.config(period_layers)
    config["examination_imaging_system"] = {"name": "CT 2024", "commissioning_time": "2024-05-01 00:00:00"}
    return dict(config, **fields)


def current_case(session):
    case = session.current["Case"]
    assert case is not None
    return case


def beam_sets_spots(case, names):
    """{plan name: [(BeamMU, [(energy, positions, weights)])]} of the plans' first beam sets, rounded."""
    plans = {p.Name: p for p in case.TreatmentPlans}
    return {name: [(round(beam.BeamMU, 6), [(layer.NominalEnergy,
                                             [(round(q.x, 6), round(q.y, 6)) for q in layer.Spots.Positions],
                                             [round(w, 9) for w in layer.Spots.Weights]) for layer in beam.Segments])
                   for beam in plans[name].BeamSets[0].Beams] for name in names}


class CopiedFunctionTests(unittest.TestCase):
    def test_the_copied_functions_are_the_originals(self):
        for name in ("plan_name_filter", "layer_dose_rate", "phase_sort_beam", "spots_to_remove", "fix_line_start",
                     "kept_layer", "lowest_line_weight", "check_phases", "with_gap_fill", "fill_layers", "layer_weights",
                     "adjust_line_segments", "optional", "phase_index_of", "phase_group_problem", "registers_phases",
                     "dir_group", "register_phases", "evaluation_doses_on", "licensed",
                     # the machine override (shared block of the batch and rs_machine_override.py)
                     "commissioned_machines", "machine_problem", "proposed_machine", "feasibility", "machine_tag",
                     "machine_rules", "range_shifter_name", "collimator_allowed", "uses_aperture", "beam_facts",
                     "rebuild_problems", "angle_changes", "rebuild_angle", "rebuild_beam", "rebuild_beam_layers",
                     "beam_layout", "same", "layout_difference", "item_difference", "spacing_changes",
                     "largest_shift", "copy_plan_to_machine",
                     # the CT copy
                     "ct_imaging_systems", "imaging_problem", "proposed_imaging_system", "copied_name",
                     "remove_made_root", "copy_examinations", "copy_phase_cts",
                     # the Monte Carlo uncertainty
                     "mc_uncertainty", "compute_dose"):
            self.assertEqual(inspect.getsource(getattr(S, name)), inspect.getsource(getattr(B, name)), name)
        for name in ("read_layers", "machine_of", "reusable_copy"):
            self.assertEqual(inspect.getsource(getattr(S, name)), inspect.getsource(getattr(D, name)), name)
        for name in ("N_PHASES", "DR_MIN_LIMIT", "LAYER_SWITCHING_TIME", "FILL_MARGIN", "LINE_SEGMENT_TOLERANCE",
                     "TREATMENT_TECHNIQUES", "CT_COPY_SUFFIX", "DOSE_ALGORITHM", "DOSE_GRID_VOXEL", "DIR_GROUP",
                     "TABLE_ROIS", "DIR_SETTINGS", "LICENSE_BUSY", "LICENSE_POLL", "LICENSE_WAIT",
                     "RANGE_SHIFTERS", "MACHINE_SNOUTS", "DEFAULT_MACHINES", "CT_COPY_ID", "CT_EXPORT_ROOT",
                     "DEFAULT_CT_TABLE"):
            self.assertEqual(getattr(S, name), getattr(B, name), name)


class PhasePlanTests(unittest.TestCase):
    """The phase plans of a starting phase are those scripts/4DDD.py makes for that starting phase."""

    def phase_plans(self, period, start, rebuild=False):
        config = current_ct_config()
        session = Session.from_dict(config)
        with session.activate(), patch("builtins.print"):
            D.case = current_case(session)  # 4DDD.py reads the global case
            app = SinglePatientScriptTests.app(D, period)
            app.var_start_phase = SimpleNamespace(get=lambda: "%02d" % (10 * start))
            app.create_plan_copy_beamset()
            original = beam_sets_spots(D.case, ["D_" + e for e in EXAMS])
        session = Session.from_dict(config)
        with session.activate():
            case = current_case(session)
            job = S.prepare(case, "SyntheticPlan", GROUP, "ALL", float(period), rebuild)
            case.AddNewPlanFromBeamSets(PlanName="ALL", PlannedBy="", Comment="", ExaminationName=job['ref_exam'],
                                        RadiationSets=[job['beam_set']])
            events = []
            plans = list(S.make_phase_plans(case, job, start, S.Progress(events.append, 10)))
            self.assertEqual([p.Name for p in plans], ["ALL_S%02d_%s" % (10 * start, e) for e in EXAMS])
            self.assertEqual([p.BeamSets[0].GetPlanningExamination().Name for p in plans], EXAMS)
            mine = beam_sets_spots(case, [p.Name for p in plans])
        return job, original, mine, events

    def assert_spots_removed(self, job, start, mine):
        """The alternative plans hold each phase's kept spots (kept_layer). Compared with kept_layer, not 4DDD.py:
        4DDD.py finds its alternative plans by AdaptionTo, which the emulator leaves None, so on the emulator it
        removes no spot."""
        for exam, phase, beam_sets in zip(EXAMS, job['exam_phases'], mine.values()):
            for (_, mu, layers), layer_phases, (beam_mu, made) in zip(job['beams'], job['phases'][start], beam_sets):
                expected = []
                for (energy, _, weights, positions), spot_phases in zip(layers, layer_phases):
                    remove, kept, points, _ = S.kept_layer(spot_phases, positions, phase)
                    if remove is not None:
                        expected.append((energy, [(round(q['x'], 6), round(q['y'], 6)) for q in points],
                                         [round(weights[i], 9) for i in kept]))
                self.assertEqual((beam_mu, made), (round(mu, 6), expected), (start, exam))

    def test_alternative_plans_with_removed_spots(self):
        for start in (0, 3):
            job, _, mine, events = self.phase_plans("4", start)
            self.assertFalse(any(job['gaps'].values()))
            self.assert_spots_removed(job, start, mine)
            self.assertEqual([(e['stage'], e['item'], e['start']) for e in events if 'stage' in e],
                             [("Phase plans", k + 1, start) for k in range(10)])

    def test_layer_gaps_keep_the_alternative_plans_unless_rebuilt(self):
        job, _, mine, events = self.phase_plans("0.2", 2)
        self.assertTrue(all(job['gaps'].values()))
        self.assertIsNone(job['machine'])
        self.assert_spots_removed(job, 2, mine)  # the original 4DDD.py's way: RemoveSpots joins the runs
        self.assertTrue(all(e['detail'].startswith("alternative plan") for e in events if 'stage' in e))
        # the batch's check_phases, per starting phase, before anything is made: here every phase has split layers
        self.assertEqual(job['checks'][2][:-1], S.check_phases(job['beams'], job['phases'][2], 2000.0, EXAMS)[1][:-1])
        self.assertRegex(job['checks'][2][0], r"^phase 00-250430: \d+ layers split")

    def test_rebuilt_phase_plans_with_gap_fillers(self):
        for start in (0, 7):
            job, original, mine, _ = self.phase_plans("0.2", start, rebuild=True)
            self.assertTrue(all(job['gaps'].values()))
            self.assertEqual(list(mine.values()), list(original.values()), start)

    def test_start_phase_shifts_the_phase_of_each_spot(self):
        job, _, _, _ = self.phase_plans("4", 0)
        for start in S.STARTS:
            for beam0, beam in zip(job['phases'][0], job['phases'][start]):
                for layer0, layer in zip(beam0, beam):
                    self.assertEqual(list(layer), [(p + start) % 10 for p in layer0])


class CheckTests(unittest.TestCase):
    def test_checks_stop_before_anything_is_made(self):
        for period, taken, message in ((10.0, None, r"No layer left in start 00, 10-250430: 1G045; .* and \d+ more"),
                                       (4.0, "ALL_S50_30-250430", "Plans ALL_S50_30-250430 exist already"),
                                       (4.0, "ALL", "Plans ALL exist already")):
            session = Session.from_dict(current_ct_config())
            with session.activate():
                case = current_case(session)
                if taken:
                    case.AddNewPlan(PlanName=taken, ExaminationName="Treatment-250430")
                before = [p.Name for p in case.TreatmentPlans]
                with self.assertRaisesRegex(ValueError, message):
                    S.prepare(case, "SyntheticPlan", GROUP, "ALL", period)
                self.assertEqual([p.Name for p in case.TreatmentPlans], before)

    def test_the_emulator_stops_the_run_at_the_first_dose(self):
        """The first phase plan's dose comes before the registration (as the batch), so a refused dose stops the run
        after one phase plan; the emulator computes no dose."""
        session = Session.from_dict(current_ct_config())
        with session.activate():
            case = current_case(session)
            job = S.prepare(case, "SyntheticPlan", GROUP, "ALL", 4.0)
            events = []
            with self.assertRaisesRegex(UnsupportedAPIError, "ComputeDose"):
                S.run(case, job, S.Progress(events.append, 10))
            self.assertIn("ALL", [p.Name for p in case.TreatmentPlans])
            self.assertEqual(list(case.StructureRegistrations), [])
        steps = [(e['stage'], e['item']) for e in events if 'stage' in e]
        self.assertEqual(steps, [("New plan", 1)] + [("External and table ROIs", k + 1) for k in range(10)]
                         + [("Phase plans", 1), ("Dose computation", 1)])


class MachineOverrideTests(unittest.TestCase):
    """A plan on a deprecated machine version is rebuilt on the machine of its type (RayStation refused its dose:
    "Machine not found in database.", 2026-12-01), as the batch does."""

    @staticmethod
    def deprecated_config(period_layers=True):
        config = current_ct_config(period_layers)
        config["machine_commissioning_time"] = "2021-01-01 00:00:00"  # G1_LS is commissioned 2024-01-01
        return config

    def run_start_00(self, rebuild=False, period=4.0):
        """prepare and run for starting phase 00 only, the registration, doses and mapping skipped: run makes all ten
        phase plans and stops before mapping (the emulator computes no dose). Returns (job, case, log lines)."""
        class Mapping(Exception):
            pass

        def stop(*args):
            raise Mapping()
        session = Session.from_dict(self.deprecated_config())
        with session.activate(), patch.object(S, "register_phases"), patch.object(S, "compute_dose"), \
                patch.object(S, "map_and_sum", stop):
            case = current_case(session)
            job = S.prepare(case, "SyntheticPlan", GROUP, "ALL", period, rebuild, starts=[0])
            events = []
            with self.assertRaises(Mapping):
                S.run(case, job, S.Progress(events.append, 1))
            return job, case, [e['log'] for e in events if 'log' in e]

    def test_a_deprecated_machine_is_found_before_anything_is_made(self):
        session = Session.from_dict(self.deprecated_config())
        with session.activate():
            case = current_case(session)
            before = [p.Name for p in case.TreatmentPlans]
            job = S.prepare(case, "SyntheticPlan", GROUP, "ALL", 4.0)
            self.assertEqual((job['machine_problem'], job['override']), ("deprecated version", "G1_LS"))
            self.assertEqual([p.Name for p in case.TreatmentPlans], before)
        session = Session.from_dict(current_ct_config())  # the current version: no override
        with session.activate():
            job = S.prepare(current_case(session), "SyntheticPlan", GROUP, "ALL", 4.0)
            self.assertEqual((job['machine_problem'], job['override']), ("", ""))

    def test_no_replacement_or_beams_it_cannot_take_stop_the_checks(self):
        for patched, message in ((("commissioned_machines", lambda db: ["G2"]),
                                  "G1_LS of beam set .* is deprecated or removed and no commissioned machine"),
                                 (("proposed_machine", lambda *a: "G2"),
                                  "cannot be rebuilt on G2: beam 1G045: snout Short is not a snout of G2")):
            session = Session.from_dict(self.deprecated_config())
            with session.activate(), patch.object(S, *patched):
                case = current_case(session)
                before = [p.Name for p in case.TreatmentPlans]
                with self.assertRaisesRegex(ValueError, message):
                    S.prepare(case, "SyntheticPlan", GROUP, "ALL", 4.0)
                self.assertEqual([p.Name for p in case.TreatmentPlans], before)

    def test_the_new_plan_and_its_alternative_plans_are_on_the_current_version(self):
        job, case, logs = self.run_start_00()
        names = ["ALL"] + [S.phase_plan_name("ALL", 0, e) for e in EXAMS]
        plans = {p.Name: p for p in case.TreatmentPlans}
        for name in names:
            reference = plans[name].BeamSets[0].MachineReference
            self.assertEqual((reference.MachineName, str(reference.CommissioningTime)),
                             ("G1_LS", "2024-01-01 00:00:00"), name)
        self.assertTrue(any(line.startswith("SyntheticBeamSet: 1 beams rebuilt on G1_LS") for line in logs), logs)
        # RemoveSpots on the rebuilt copy keeps each phase's spots (kept_layer): the weights exactly, the positions
        # as adjust_line_segments moved them (0.3 mm at most)
        for exam, phase, name in zip(EXAMS, job['exam_phases'], names[1:]):
            beams = plans[name].BeamSets[0].Beams
            for (_, mu, layers), layer_phases, beam in zip(job['beams'], job['phases'][0], beams):
                expected = [S.kept_layer(spot_phases, positions, phase) + (weights,)
                            for (_, _, weights, positions), spot_phases in zip(layers, layer_phases)]
                expected = [(points, [weights[i] for i in kept]) for remove, kept, points, _, weights in expected
                            if remove is not None]
                self.assertAlmostEqual(beam.BeamMU, mu, 6)
                self.assertEqual(len(beam.Segments), len(expected), exam)
                for layer, (points, weights) in zip(beam.Segments, expected):
                    self.assertEqual([round(w, 9) for w in layer.Spots.Weights], [round(w, 9) for w in weights])
                    self.assertTrue(all(math.hypot(q.x - p['x'], q.y - p['y']) < 0.03
                                        for q, p in zip(layer.Spots.Positions, points)), exam)

    def test_rebuilt_phase_plans_take_the_copy_s_machine(self):
        job, case, _ = self.run_start_00(rebuild=True, period=0.2)
        self.assertTrue(job['gaps'][0])
        plans = {p.Name: p for p in case.TreatmentPlans}
        for exam in EXAMS:
            reference = plans[S.phase_plan_name("ALL", 0, exam)].BeamSets[0].MachineReference
            self.assertEqual(str(reference.CommissioningTime), "2024-01-01 00:00:00", exam)


class OldPlanTests(unittest.TestCase):
    """The 2018 1st-Lung plan (2026-12-01): no Monte Carlo statistical uncertainty and phase CTs on an old
    conversion table; RayStation refused its first phase dose after every plan was made, twice."""

    def test_the_run_copies_the_cts_and_computes_the_first_phase_plan_at_once(self):
        session = Session.from_dict(dict(SinglePatientScriptTests.config(), mc_uncertainty=None))  # CTs on 2019's
        with session.activate(), patch.object(S, "register_phases"), tempfile.TemporaryDirectory() as drive, \
                patch.object(S, "CT_EXPORT_ROOT", os.path.join(drive, "RS CT backup")):
            case = current_case(session)
            job = S.prepare(case, "SyntheticPlan", GROUP, "ALL", 4.0)
            self.assertEqual(job['old_cts'], {e: "deprecated version" for e in EXAMS})
            self.assertEqual((job['ct_table'], job['uncertainty']), ("CT 2024", 0.01))  # the site's maximum
            events = []
            # the emulator's refusals of a missing uncertainty or CT table come before this one (_refuse_ComputeDose)
            with self.assertRaisesRegex(UnsupportedAPIError, "ComputeDose is cataloged but not implemented"):
                S.run(case, job, S.Progress(events.append, 10, ct_copy=True))
            phase_plans = [p for p in case.TreatmentPlans if p.Name.startswith("ALL_S")]
            self.assertEqual([p.Name for p in phase_plans], ["ALL_S00_00-250430-copied"])  # one, not ten
            beam_set = phase_plans[0].BeamSets[0]
            self.assertEqual(beam_set.GetPlanningExamination().Name, "00-250430-copied")
            self.assertEqual(beam_set.AccurateDoseAlgorithm.MCStatisticalUncertaintyForFinalDose, 0.01)
            self.assertEqual(os.listdir(drive), [])  # the export folder was made and removed
            # a second run uses these copies (saved complete), copies nothing and makes no other ones
            again = S.prepare(case, "SyntheticPlan", GROUP, "ALL2", 4.0)
            self.assertEqual((again['old_cts'], again['reused_cts']), ({}, {e: e + "-copied" for e in EXAMS}))
            exams = len(case.Examinations)
            with self.assertRaisesRegex(UnsupportedAPIError, "ComputeDose is cataloged but not implemented"):
                S.run(case, again, S.Progress(lambda event: None, 10))
            self.assertEqual(len(case.Examinations), exams)
            self.assertEqual([p.Name for p in case.TreatmentPlans if p.Name.startswith("ALL2_S")],
                             ["ALL2_S00_00-250430-copied"])
        steps = [(e['stage'], e['item']) for e in events if 'stage' in e]
        self.assertEqual(steps[:2], [("CT copy", 1), ("New plan", 1)])
        self.assertEqual(steps[-3:], [("External and table ROIs", 10), ("Phase plans", 1), ("Dose computation", 1)])
        self.assertTrue(any("00-250430 -> 00-250430-copied" in e.get('log', "") for e in events))

    def test_a_phase_beam_set_keeps_its_own_uncertainty(self):
        settings = SimpleNamespace(MCStatisticalUncertaintyForFinalDose=0.02)
        calls = []
        S.compute_dose(SimpleNamespace(AccurateDoseAlgorithm=settings, ComputeDose=lambda **kw: calls.append(kw)), 0.01)
        self.assertEqual(settings.MCStatisticalUncertaintyForFinalDose, 0.02)
        self.assertEqual(calls, [{'ComputeBeamDoses': True, 'DoseAlgorithm': "IonMonteCarlo", 'ForceRecompute': True,
                                  'RunEntryValidation': True}])


class ScanCheckTests(unittest.TestCase):
    """layer_scan_problem: one dose rate must scan every segment of a layer within the machine's speeds and dose rates
    ("line scanning speeds are smaller than machine limit", 2026-12-01, after gap fillers at the source's fewest)."""
    LIMITS = MappingProxyType({'speed': ([70.0, 230.0], [10.0], [2000.0]),
                               'rate': ([70.0, 150.0, 230.0], [1.4, 1.4], [20.0, 30.0])})

    def test_limits_per_energy_interval(self):
        self.assertEqual([S.limit_at([70, 150, 230], [1, 2], e) for e in (60, 70, 149.9, 150, 229, 240)],
                         [1, 1, 1, 2, 2, 2])

    def test_a_layer_is_refused_when_no_dose_rate_scans_all_its_segments(self):
        line = [(0.4 * k, 0.0) for k in range(5)]
        self.assertEqual(S.layer_scan_problem(1.0, 160.0, line, [0, .01, .02, .01, .03], self.LIMITS), "")
        # 0.025..0.75 MU/cm (x30) within 2000/10 = x200: rates from 7.5 to 50 MU/s, the machine 1.4-30
        wide = S.layer_scan_problem(1.0, 160.0, line, [0, .0001, .02, .01, .03], self.LIMITS)
        self.assertRegex(wide, r"^0\.00025-0\.075 MU/cm \(x300\) scans at 10-2e\+03 cm/s only from 0\.75 to 0\.5 MU/s")
        light = S.layer_scan_problem(1.0, 160.0, line, [0, 1e-7, 1e-7, 1e-7, 1e-7], self.LIMITS)
        self.assertIn("only from 2.5e-06 to 0.0005 MU/s; machine 1.4-30 MU/s", light)  # below 1.4 MU/s at 2000 cm/s

    def test_fillers_at_the_layer_s_fewest_keep_its_range_where_the_source_s_fewest_did_not(self):
        positions = [{'x': 0.4 * k, 'y': 0.0} for k in range(12)]
        heavy = [0.0] + [0.05] * 11            # 0.125 MU/cm per 0.4 cm segment at BeamMU 1
        layers = [(160.0, 0.4, heavy, positions)]
        phases = [[0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0]]  # phase 0 keeps two runs: a gap
        filled = S.fill_layers(layers, phases, 0, S.FILL_MARGIN)[0]
        self.assertEqual(len(filled[3]), 1)
        self.assertEqual(S.layer_scan_problem(1.0, 160.0, filled[1], filled[2], self.LIMITS), "")
        # the earlier filler: 1.05 x a light beam's fewest (0.0002 MU/cm), 625x below this layer
        kept = [0, 1, 2, 3, 8, 9, 10, 11]
        points, weights, _ = S.with_gap_fill(kept, [(positions[i]['x'], 0.0) for i in kept], [heavy[i] for i in kept],
                                             [(q['x'], q['y']) for q in positions], 1.05 * 0.0002)
        self.assertIn("scans at", S.layer_scan_problem(1.0, 160.0, points, weights, self.LIMITS))


class FakeRegistrations(dict):
    def __getitem__(self, name):
        return name


class FakeCase:
    """The calls run makes after the registration, recorded; MapDose adds an evaluation dose on the planning CT."""

    def __init__(self):
        self.calls, self.doses = [], []
        self.TreatmentPlans = []
        self.StructureRegistrations = FakeRegistrations()
        geometry = SimpleNamespace(HasContours=lambda: True)
        self.PatientModel = SimpleNamespace(RegionsOfInterest=[], StructureSets={
            e: SimpleNamespace(RoiGeometries={'External': geometry}) for e in EXAMS})
        on_exam = SimpleNamespace(OnExamination=SimpleNamespace(Name="Plan CT"), DoseEvaluations=self.doses)
        self.TreatmentDelivery = SimpleNamespace(FractionEvaluations=[SimpleNamespace(DoseOnExaminations=[on_exam])])

    def AddNewPlanFromBeamSets(self, **kw):
        self.calls.append(("plan", kw["PlanName"]))

    def MapDose(self, DoseDistribution, StructureRegistration, **kw):
        self.calls.append(("map", DoseDistribution, StructureRegistration))
        self.doses.append("mapped %s" % DoseDistribution)

    def CreateSummedDose(self, DoseName, DoseDistributions, Weights, **kw):
        self.calls.append(("sum", DoseName, list(DoseDistributions), list(Weights)))
        self.doses.append(DoseName)


class RunTests(unittest.TestCase):
    def test_ten_4ddds_and_their_mean(self):
        case = FakeCase()
        computed = []

        def fake_plans(case_, job, start, progress):
            plans = []
            for i, exam in enumerate(EXAMS):
                progress.step("Phase plans", i + 1, 10, exam, start)
                name = S.phase_plan_name("ALL", start, exam)
                compute = lambda name=name, **kw: computed.append(name)
                settings = SimpleNamespace(MCStatisticalUncertaintyForFinalDose=0.02)
                plans.append(SimpleNamespace(Name=name, TreatmentCourse=SimpleNamespace(TotalDose=name),
                                             BeamSets=[SimpleNamespace(ComputeDose=compute,
                                                                       AccurateDoseAlgorithm=settings)]))
            return plans

        job = {'ref_exam': "Plan CT", 'phase_exams': EXAMS, 'new_name': "ALL", 'beam_set': None, 'override': "",
               'starts': S.STARTS, 'old_cts': {}, 'reused_cts': {}, 'uncertainty': 0.01}
        events, clock = [], iter(range(1000))
        with patch.object(S, "make_phase_plans", fake_plans), patch.object(S, "register_phases"), \
                patch.object(S, "dir_group", lambda *a: "4DD_HDR"):
            doses = S.run(case, job, S.Progress(events.append, 10, clock=lambda: next(clock)))
        self.assertEqual(doses, ["ALL_S%02d" % (10 * s) for s in S.STARTS] + ["ALL_mean"])
        self.assertEqual(len(computed), 100)
        maps = [c for c in case.calls if c[0] == "map"]
        self.assertEqual(len(maps), 100)
        self.assertEqual([c[2] for c in maps[:10]], ["4DD_HDR%d" % (k + 1) for k in range(10)])  # phase k <-> <group>k
        self.assertEqual(maps[30][1], "ALL_S30_00-250430")
        sums = [c for c in case.calls if c[0] == "sum"]
        self.assertEqual(len(sums), 11)
        for s, (_, name, distributions, weights) in zip(S.STARTS, sums):
            self.assertEqual(name, "ALL_S%02d" % (10 * s))
            self.assertEqual(distributions, ["mapped ALL_S%02d_%s" % (10 * s, e) for e in EXAMS])
            self.assertEqual(weights, [1] * 10)
        _, name, distributions, weights = sums[-1]
        self.assertEqual(name, "ALL_mean")
        self.assertEqual(len(distributions), 100)
        self.assertNotIn("ALL_S00", distributions)  # the mapped doses, not the starting phases' sums
        self.assertEqual(weights, [0.1] * 100)
        steps = [e for e in events if 'stage' in e]
        self.assertEqual(len(steps), steps[0]['total'])  # every step counted once
        self.assertEqual([e['done'] for e in steps], list(range(len(steps))))
        stages = [e['stage'] for e in steps]  # the registration after start 00's ten doses, before its mapping
        i = stages.index("Deformable registration")
        self.assertEqual((stages[i - 1], stages[i + 1], stages[:i].count("Dose computation")),
                         ("Dose computation", "Dose deformation", 10))
        within = [e['start_done'] for e in steps if e['start'] == 4]
        self.assertEqual(within, list(range(steps[0]['start_total'])))
        self.assertEqual([e['starts_done'] for e in steps if e['stage'] == "Mean dose"], [10])
        self.assertEqual(steps[-1]['first_began'], 0)
        self.assertEqual(steps[-1]['last_ended'], 10)  # the clock read when each starting phase ended


class TimeTests(unittest.TestCase):
    def test_remaining_time_from_the_starting_phases_done(self):
        self.assertIsNone(S.remaining_seconds({}, 50.0, 10))
        self.assertIsNone(S.remaining_seconds({'starts_done': 0}, 50.0, 10))
        state = {'starts_done': 2, 'first_began': 100.0, 'last_ended': 700.0}  # 300 s per starting phase
        self.assertEqual(S.remaining_seconds(state, 760.0, 10), 300 * 8 - 60)
        self.assertEqual(S.clock_text(3725.4), "1:02:05")
        self.assertEqual(S.clock_text(-3), "0:00:00")


def dated_session(plan_time, groups):
    """The fixture with the planning CT acquired at plan_time and the 4DCT groups [(name, tag, time, phases)] after
    its own '4DCT 250430' (acquired 2025-04-28 08:00)."""
    config = current_ct_config()
    config["examination_datetime"] = plan_time
    config["four_dct"]["datetime"] = "2025-04-28 08:00:00"
    session = Session.from_dict(config)
    case = current_case(session)
    planning = case.Examinations["Treatment-250430"]
    for name, tag, acquired, phases in groups:
        session._add_four_dct(case, planning, {"group": name, "datetime": acquired,
                                               "phases": ["%02d-%s" % (10 * k, tag) for k in range(phases)]})
    return session


class DateTests(unittest.TestCase):
    """The 4DCT group is chosen by comparing its acquisition date with the planning CT's."""

    def test_closest_group(self):
        t = datetime.datetime
        plan = t(2025, 4, 30, 23, 0)
        self.assertEqual(S.closest_group(plan, [("next day", t(2025, 5, 1, 0, 30)), ("same day", t(2025, 4, 30, 8, 0))]),
                         ("same day", 0))  # the same date wins over a nearer time
        self.assertEqual(S.closest_group(plan, [("a", t(2025, 4, 26)), ("b", None), ("c", t(2025, 5, 2))]), ("c", 2))
        self.assertEqual(S.closest_group(plan, [("a", t(2025, 4, 30, 9)), ("b", t(2025, 4, 30, 9))]), ("a", 0))
        self.assertIsNone(S.closest_group(None, [("a", t(2025, 4, 30))]))
        self.assertIsNone(S.closest_group(plan, [("a", None)]))

    def test_exam_time_reads_a_system_datetime_or_its_text(self):
        def exam(value):
            return SimpleNamespace(GetExaminationDateTime=lambda: value)

        def refused():
            raise RuntimeError("no DICOM data")

        self.assertEqual(S.exam_time(exam(DateTime("2025-04-30 09:15:02"))), datetime.datetime(2025, 4, 30, 9, 15, 2))
        text = type("Text", (), {"__str__": lambda self: "2025-04-30 오전 9:15:02"})()  # no Year: the date in its text
        self.assertEqual(S.exam_time(exam(text)), datetime.datetime(2025, 4, 30))
        self.assertIsNone(S.exam_time(exam(None)))
        self.assertIsNone(S.exam_time(SimpleNamespace(GetExaminationDateTime=refused)))

    def test_the_group_of_the_planning_ct_date(self):
        session = dated_session("2025-04-30 09:00:00", [("partial", "250430p", "2025-04-30 08:50:00", 3),
                                                        ("4DCT same day", "250430b", "2025-04-30 08:30:00", 10)])
        with session.activate():
            case, times = current_case(session), {}
            name, note = S.auto_group(case, "SyntheticPlan", times)
            self.assertEqual(name, "4DCT same day")  # the partial group lacks phases 00..90
            self.assertEqual(note, "Auto: acquired on the date of planning CT Treatment-250430 (2025-04-30).")
            self.assertEqual(sorted(times), ["00-250430", "00-250430b", "Treatment-250430"])  # one phase per group
            name, note = S.auto_group(case, "No such plan", times)
            self.assertIsNone(name)
            self.assertIn("choose the 4DCT group by hand", note)

    def test_no_group_on_the_date_takes_the_nearest_with_a_warning(self):
        session = dated_session("2025-05-02 09:00:00", [("4DCT 250425", "250425", "2025-04-25 08:00:00", 10)])
        with session.activate():
            name, note = S.auto_group(current_case(session), "SyntheticPlan", {})
        self.assertEqual(name, "4DCT 250430")
        self.assertEqual(note, "Auto: no 4DCT on the date of planning CT Treatment-250430 (2025-05-02); the nearest "
                               "is 4 days apart: check it.")

    def test_no_dates_choose_nothing(self):
        session = Session.from_dict(current_ct_config())  # no acquisition times
        with session.activate():
            name, note = S.auto_group(current_case(session), "SyntheticPlan", {})
        self.assertIsNone(name)
        self.assertRegex(note, "^No acquisition date of Treatment-250430")


class McUncertaintyProbeTests(unittest.TestCase):
    """tools/probe_mc_uncertainty.py: does writing the source's Monte Carlo settings let a rebuilt beam set compute?"""

    def test_the_probe_rebuilds_as_the_script(self):
        for name in ("spots_to_remove", "fix_line_start", "kept_layer", "lowest_line_weight", "with_gap_fill", "fill_layers",
                     "layer_weights",
                     "adjust_line_segments", "read_layers", "machine_of", "rebuild_phase_plan"):
            self.assertEqual(inspect.getsource(getattr(P, name)), inspect.getsource(getattr(S, name)), name)
        for name in ("LINE_SEGMENT_TOLERANCE", "TREATMENT_TECHNIQUES", "DOSE_ALGORITHM", "DOSE_GRID_VOXEL"):
            self.assertEqual(getattr(P, name), getattr(S, name), name)

    def test_the_probe_on_the_emulator(self):
        """The emulator, set up as the clinic's 2018 plan (no uncertainty), answers as RayStation did (2026-12-01)."""
        session = Session.from_dict(dict(current_ct_config(), mc_uncertainty=None))
        with session.activate():
            report = P.report()
            plans = [p.Name for p in current_case(session).TreatmentPlans]
        self.assertNotIn("STOPPED", report)
        self.assertRegex(report, r"MCU\d{6} on Treatment-250430: 1 beams")
        self.assertEqual(len(plans), 2)  # the source and one scratch plan
        self.assertEqual(report.count("  MCStatisticalUncertaintyForFinalDose = None"), 2)  # R2 and R3
        self.assertIn("refused: Statistical uncertainty must be set in order to compute dose", report)  # R4
        self.assertIn("  MCStatisticalUncertaintyForFinalDose = 0.01: accepted, reads back 0.01", report)  # R5
        self.assertIn("refused: BeamSet.ComputeDose is cataloged but not implemented", report)  # R6: no dose here
        self.assertNotIn("Synthetic^Patient", report)
        self.assertNotIn("SYNTHETIC-001", report)

    def run_probe(self, source_settings, writable):
        """The probe's report with a fake source and rebuilt beam set: ComputeDose refuses until the rebuilt one has
        a statistical uncertainty; members in writable accept writes."""
        class Settings:
            def __init__(self, values, writable=()):
                object.__setattr__(self, "values", dict(values))
                object.__setattr__(self, "writable", writable)

            def __getattr__(self, name):
                return self.values[name]

            def __setattr__(self, name, value):
                if name not in self.writable:
                    raise RuntimeError("Member %s cannot be mutated directly." % name)
                self.values[name] = value

        new = Settings({"DoseAlgorithm": "IonMonteCarlo", "MCStatisticalUncertaintyForFinalDose": None,
                        "IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose": True,
                        "IonMCMeanHistoriesPerSpotForFinalDose": 1000, "IonMCHistoriesPerSpotForOptimization": 500},
                       writable)

        def compute(**kw):
            if new.values["MCStatisticalUncertaintyForFinalDose"] is None:
                raise RuntimeError("---> RaySearch.CorePlatform.Framework.PreConditionViolationException: Statistical "
                                   "uncertainty must be set in order to compute dose ---> more")

        rebuilt = SimpleNamespace(AccurateDoseAlgorithm=new, Beams=[1, 2], ComputeDose=compute)
        source = SimpleNamespace(AccurateDoseAlgorithm=Settings(source_settings), DicomPlanLabel="1st-Lung",
                                 GetPlanningExamination=lambda: SimpleNamespace(Name="TREATMENT"))
        lines = []
        clinic = SimpleNamespace(GetSiteSettings=lambda: SimpleNamespace(IonDefaultSettings=SimpleNamespace(
            ProtonPbsFinalDoseAlgorithm="SpotWeightMonteCarlo", IonMCMeanHistoriesPerSpotForFinalDose=1000,
            IonMCHistoriesPerSpotForOptimization=500, MaxStatisticalUncertaintyForClinicalIonDose=0.02)))
        with patch.object(P, "read_layers", lambda beam_set: [("1G180", 10.0, [(100.0, 0.4, [0.0, 1.0], [])])]), \
                patch.object(P, "machine_of", lambda beam_set: {}), patch.object(P, "get_current", lambda name: clinic), \
                patch.object(P, "rebuild_phase_plan", lambda *a: (SimpleNamespace(BeamSets=[rebuilt]), 0, 0.0)):
            P.run(None, source, lines.append)
        return lines

    def test_the_probe_writes_the_source_settings_then_computes(self):
        source = {"DoseAlgorithm": "IonMonteCarlo", "MCStatisticalUncertaintyForFinalDose": 0.01,
                  "IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose": True,
                  "IonMCMeanHistoriesPerSpotForFinalDose": 1000, "IonMCHistoriesPerSpotForOptimization": 500}
        lines = self.run_probe(source, writable=set(P.WRITTEN))
        self.assertIn("  MaxStatisticalUncertaintyForClinicalIonDose = 0.02", lines)
        self.assertIn("  MCStatisticalUncertaintyForFinalDose = None", lines)  # R3: the rebuilt beam set's
        self.assertIn("refused: Statistical uncertainty must be set in order to compute dose (0.0 s)", lines)
        self.assertIn("  MCStatisticalUncertaintyForFinalDose = 0.01: accepted, reads back 0.01", lines)
        self.assertEqual(lines[-1], "RESULT: writing IonMCMeanHistoriesPerSpotForFinalDose, "
                         "MCStatisticalUncertaintyForFinalDose, IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose"
                         " fixes the rebuilt phase plans")

    def test_refused_writes_say_a_script_cannot_set_them(self):
        lines = self.run_probe({"MCStatisticalUncertaintyForFinalDose": None}, writable=set())
        self.assertIn("  IonMCMeanHistoriesPerSpotForFinalDose: source has none, not written", lines)
        self.assertIn("  MCStatisticalUncertaintyForFinalDose = 0.01: refused (RuntimeError: Member "
                      "MCStatisticalUncertaintyForFinalDose cannot be mutated directly.)", lines)  # UNCERTAINTY
        self.assertEqual(lines[-1], "RESULT: every write refused; a script cannot set these settings on a new beam set")


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.root = T.tk_root(self)
        self.addCleanup(lambda: self.__dict__.update(app=None, root=None))
        self.session = Session.from_dict(current_ct_config())
        self.dialogs = []
        record = lambda title, message, **kw: self.dialogs.append(message)
        context = patch.object(S, "messagebox", SimpleNamespace(showinfo=record, showerror=record,
                                                                showwarning=record))
        context.start()
        self.addCleanup(context.stop)
        with self.session.activate():
            self.app = S.App(self.root, current_case(self.session))
        self.addCleanup(lambda: self.app.busy or self.app.close())
        work = self.app.work

        def work_in_session(*args):  # the session is a context variable, which a new thread does not inherit
            with self.session.activate():
                work(*args)
        self.app.work = work_in_session

    def pump(self, until, limit=500):
        for _ in range(limit):
            self.root.update()
            if until():
                return
            time.sleep(0.01)
        self.fail("timed out")

    def test_progress_texts_and_bars(self):
        app = self.app
        app.began = 0.0
        app.handle({'stage': "Dose computation", 'item': 6, 'items': 10, 'detail': "ALL_S30_50-250430 on 50-250430",
                    'start': 3, 'done': 120, 'total': 323, 'start_done': 15, 'start_total': 31, 'starts_done': 3,
                    'first_began': 100.0, 'last_ended': 700.0})
        self.assertEqual(app.texts["overall"].get(), "Overall: step 121 of 323 (37 %)")
        self.assertEqual(app.texts["start"].get(), "Starting phase 30 (4 of 10)")
        self.assertEqual(app.texts["stage"].get(), "Dose computation (6/10): ALL_S30_50-250430 on 50-250430")
        self.assertAlmostEqual(app.bars["stage"]["value"], 50.0)
        self.assertAlmostEqual(app.bars["start"]["value"], 100.0 * 15 / 31)
        app.show_time(760.0)
        self.assertEqual(app.texts["time"].get(), "Elapsed 0:12:40 | remaining about 0:22:20")
        with patch("builtins.print"):
            app.handle({'log': "start 30, Dose computation: x"})
        self.assertIn("start 30, Dose computation: x", app.log_text.get("1.0", "end"))

    def test_a_refused_check_makes_nothing_and_reenables_start(self):
        self.app.period.set("10")  # a beam keeps no layer in some phase
        with patch("builtins.print"):
            self.app.start()
            self.assertTrue(self.app.busy)
            self.pump(lambda: not self.app.busy)
        self.assertRegex(self.dialogs[-1], "^Nothing was made: No layer left")
        self.assertFalse(self.app.start_button.instate(["disabled"]))

    def test_the_run_reports_the_step_it_stopped_at(self):
        with patch("builtins.print"), patch("sys.stderr"):
            self.app.start()
            self.pump(lambda: not self.app.busy)
        self.assertEqual(self.app.texts["stage"].get(), "Dose computation (1/10): 4DDD_S00_00-250430 on 00-250430")
        self.assertRegex(self.dialogs[-1], r"^Stopped by an error at Dose computation \(1/10\)")

    def test_the_plan_chooses_its_4dct_group(self):
        session = dated_session("2025-04-30 09:00:00", [("4DCT same day", "250430b", "2025-04-30 08:30:00", 10)])
        with session.activate():
            app = S.App(S.tk.Toplevel(self.root), current_case(session))  # a window of its own on setUp's Tk
            self.assertEqual(app.group_name.get(), "4DCT same day")
            self.assertEqual(str(app.group_label.cget("foreground")), "")
            self.assertTrue(app.rebuild.get())  # gap fillers by default, as the batch (failure.md: line weights)
            app.group_name.set("4DCT 250430")
            self.assertEqual(app.group_note.get(), "Chosen by hand (by date: 4DCT same day).")
            self.assertEqual(str(app.group_label.cget("foreground")), "#c05000")
            app.plan_name.set("SyntheticPlan")  # choosing a plan chooses by date again
            self.assertEqual(app.group_name.get(), "4DCT same day")
        app.close()

    def test_the_scan_check_is_logged_before_anything_is_made(self):
        with patch("builtins.print"), patch("sys.stderr"), patch.object(S, "layer_scan_problem", lambda *a: "too wide"):
            self.app.start()
            self.pump(lambda: not self.app.busy)
        log = self.app.log_text.get("1.0", "end")
        self.assertRegex(log, r"Scan check: \d+ layers of SyntheticPlan cannot be scanned within the machine's limits")
        self.assertRegex(log, r"start 00, scan check: \d+ phase plan layers cannot be scanned .*: 00-250430: "
                              r"1G045 layer 1 \(150 MeV\): too wide")
        self.assertLess(log.index("scan check"), log.index("New plan"))

    def test_invalid_inputs_start_nothing(self):
        self.app.period.set("0")
        self.app.start()
        self.assertFalse(self.app.busy)
        self.assertEqual(self.dialogs, ["Give a new plan name and a breathing period above 0 s."])


if __name__ == "__main__":
    unittest.main()
