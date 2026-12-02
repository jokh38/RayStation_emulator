"""Offline checks for scripts/rs_machine_override.py (machine rebuild, CT copy, goal copy, window)."""
import copy
import datetime
import gc
import importlib.util
import math
import os
import tempfile
import time
import tkinter
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from rs_emulator import Session
from rs_emulator.tk_support import prepare_tk

ROOT = Path(__file__).resolve().parents[1]


def tk_root(test):
    """A withdrawn Tk root for a window test, or skip the test when Tk cannot run here (no display). When the test
    ends, its Tk objects are collected on the main thread: left to the cycle collector, a window's Tcl interpreter
    can be freed in a later test's background thread, and Tcl aborts ("async handler deleted by the wrong thread")."""
    test.addCleanup(gc.collect)  # registered first, so it runs after the test's own cleanups
    problem = prepare_tk()  # uv's Python 3.8 on Linux aborts on the first cursor without it
    try:
        root = tkinter.Tk()
    except Exception as error:  # no display
        test.skipTest("Tk unavailable: %s%s" % (error, "; " + problem if problem else ""))
    root.withdraw()
    return root



def load_script(name="rs_machine_override"):
    with Session.synthetic().activate():
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module



M = load_script()


class MachineProblemTests(unittest.TestCase):
    def test_machine_problem_from_commissioning_time(self):
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: SimpleNamespace(CommissionTime="T2"))
        ref = lambda t: SimpleNamespace(MachineName="G1", CommissioningTime=t)
        self.assertEqual(M.machine_problem(db, ref("T2"), ["G1"]), "")
        self.assertEqual(M.machine_problem(db, ref("T1"), ["G1"]), "deprecated version")
        self.assertEqual(M.machine_problem(db, ref("T1"), ["G2"]), "deprecated or removed")
        loaded, times = [], {}
        counting = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: loaded.append(machineName) or
                                   SimpleNamespace(CommissionTime="T2"))
        self.assertEqual([M.machine_problem(counting, ref(t), ["G1"], times) for t in ("T1", "T2", "T1")],
                         ["deprecated version", "", "deprecated version"])
        self.assertEqual((loaded, times), (["G1"], {"G1": "T2"}))  # loaded once for every beam set


def raystation_add_layer(segments, energy, positions, weights, spacing):
    """What CreatePBSIonSegment was seen doing (tools/probe_layer_copy.py, 2026-11-23): the new layer's
    weight sum is the previous layer's times the sum sent, ratios within it are kept, and the beam is
    normalized to 1; RelativeWeight is a layer's weight sum."""
    scale = sum(segments[-1].Spots.Weights) if segments else 1.0 / sum(weights)
    segments.append(SimpleNamespace(NominalEnergy=energy, RelativeWeight=0.0, Spots=SimpleNamespace(
        Positions=[SimpleNamespace(**p) for p in positions], Weights=[w * scale for w in weights],
        SpotGridSpacing=spacing)))
    total = sum(sum(s.Spots.Weights) for s in segments)
    for s in segments:
        s.Spots.Weights = [w / total for w in s.Spots.Weights]
        s.RelativeWeight = sum(s.Spots.Weights)


def fake_layer(energy, n, spacing=0.5, leaves=((), ())):
    return SimpleNamespace(NominalEnergy=energy, LeafPositions=[list(side) for side in leaves],
                           Spots=SimpleNamespace(Positions=[SimpleNamespace(x=0.5 * i - 3, y=0.25 * i) for i in range(n)],
                                                 Weights=[1.0 / n] * n, SpotGridSpacing=spacing, SpotTuneId="Tune4"),
                           RelativeWeight=1.0)


def fake_beam(name, mu, layers, collimator=0.0, **fields):
    beam = SimpleNamespace(Name=name, Description="d" + name, BeamMU=mu, InitialCollimatorAngle=collimator,
                           Segments=[fake_layer(e, n) for e, n in layers], Blocks=[], RangeShifterId=None,
                           SnoutId="Short", SnoutPosition=46.5, GantryAngle=90.0, CouchRotationAngle=0.0,
                           CouchPitchAngle=0.0, CouchRollAngle=0.0,
                           Isocenter=SimpleNamespace(Annotation=SimpleNamespace(Name="Iso")))
    beam.__dict__.update(fields)
    total = sum(sum(s.Spots.Weights) for s in beam.Segments) or 1.0
    for s in beam.Segments:  # clinical plans: weights normalized over the beam, RelativeWeight = layer sum
        s.Spots.Weights = [w / total for w in s.Spots.Weights]
        s.RelativeWeight = sum(s.Spots.Weights)
    return beam


def fake_beam_set(name, beams, machine="OLD"):
    return SimpleNamespace(DicomPlanLabel=name, Beams=list(beams), Modality="Protons",
                           DeliveryTechnique="PencilBeamScanning", PatientPosition="HeadFirstSupine",
                           FractionationPattern=SimpleNamespace(NumberOfFractions=5),
                           MachineReference=SimpleNamespace(MachineName=machine),
                           GetIsocenterData=lambda Name: {"Name": Name, "Position": {"x": 1, "y": 2, "z": 3}})


# Supported collimator angles and maximum scanning speed [m/s], as the probe printed them (G1: wobbling)
MACHINES = {"G1_LS": ((0.0, 360.0), 20.0), "G1_LS_Y": ((0.0, 360.0), 20.0), "G2": ((0.0, 0.0), 20.0),
            "G2_Y": ((0.0, 0.0), 18.0), "Other": ((0.0, 360.0), 20.0)}


# Range shifters (RangeShifterId, Name) as tools/probe_batch_failures.py printed them on 2026-11-25
SMALL, BIG = "895f6df1-993d-4365-bf4f-2e996b2cd86c", "303eeb63-ef32-45d4-860f-9cae11734ae6"
RANGE_SHIFTER_ITEMS = {"G1_LS": [(SMALL, "SNOUT_DEG_S")], "G1_LS_Y": [(SMALL, "SNOUT_DEG_S")],
                       "G2": [(SMALL, "SNOUT_DEG_S"), (BIG, "SNOUT_DEG_B")],
                       "G2_Y": [(SMALL, "SNOUT_DEG_S"), (BIG, "SNOUT_DEG_B")]}


def fake_machine(name):
    shifters = [SimpleNamespace(RangeShifterId=i, Name=n) for i, n in RANGE_SHIFTER_ITEMS.get(name, [])]
    if name == "G1":
        return SimpleNamespace(SupportedCollimatorAngles={'x': 0.0, 'y': 360.0}, RangeShifters=shifters,
                               BeamQualities=[SimpleNamespace(ScanningProperties=None)])
    (low, high), speed = MACHINES[name]
    return SimpleNamespace(SupportedCollimatorAngles={'x': low, 'y': high}, RangeShifters=shifters,
                           BeamQualities=[SimpleNamespace(ScanningProperties=SimpleNamespace(
                               BeamScanningMaximumSpeed=[speed, speed], SpotDeliveryTimeResolution=1e-4))])


MACHINE_DB = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: fake_machine(machineName))


def rules(name):
    return M.machine_rules(MACHINE_DB, name)


def raysearch_adjustment(points, shortest, tolerance):
    """adjust_line_segment_length of RaySearch's "Line Scanning - line segment adjustment.py" for one layer."""
    positions = [list(p) for p in points]
    previous_x, previous_y = positions[0]
    for i in range(1, len(positions)):
        vector_x, vector_y = positions[i][0] - previous_x, positions[i][1] - previous_y
        length = math.sqrt(vector_x * vector_x + vector_y * vector_y)
        eps = -tolerance if abs(length - shortest) < tolerance / 2 else tolerance
        previous_x, previous_y = positions[i]
        positions[i][0] = positions[i - 1][0] + (1 - eps / length) * vector_x
        positions[i][1] = positions[i - 1][1] + (1 - eps / length) * vector_y
    return [tuple(p) for p in positions]


class CopyToMachineTests(unittest.TestCase):
    """copy_plan_to_machine: beams at a supported collimator angle are copied, others rebuilt."""

    def source(self, snout="Slide_out", **fields):
        return fake_beam_set("BS1", [fake_beam("1", 100.0, [(150.0, 30), (145.2, 25)], 270.0, SnoutId=snout, **fields),
                                     fake_beam("2", 80.0, [(120.0, 12)], 0.0, SnoutId=snout)])

    def run_copy(self, source, layer_spacing=0.5, machine="G2", progress=None):
        """layer_spacing: the read-only spot spacing the fake RayStation gives each new layer; new layers
        get their weights as raystation_add_layer does."""
        calls = {"beams": []}

        def add_beam_set(**kwargs):
            calls["beam_set"] = kwargs
            new = fake_beam_set(kwargs["Name"], [], kwargs["MachineName"])

            def copy_beams(BeamSetToCopyFrom, BeamsToCopy):
                calls["beams"].append(("copied", BeamsToCopy))
                new.Beams += [copy.deepcopy(b) for b in BeamSetToCopyFrom.Beams if b.Name in BeamsToCopy]

            def create_beam(**beam_args):
                calls["beams"].append(("rebuilt", beam_args))
                beam = SimpleNamespace(Name=beam_args["Name"], BeamMU=0.0, Segments=[], SnoutId=beam_args["SnoutId"],
                                       RangeShifterId=beam_args["RangeShifter"],
                                       InitialCollimatorAngle=beam_args["CollimatorAngle"])
                beam.CreatePBSIonSegment = lambda NominalEnergy, SpotPositions, SpotWeights: raystation_add_layer(
                    beam.Segments, NominalEnergy, SpotPositions, SpotWeights, layer_spacing)
                beam.EditSnoutPosition = lambda SnoutPosition: calls.setdefault("snout", SnoutPosition)
                new.Beams.append(beam)
                return beam

            new.CopyBeamsFromBeamSet, new.CreatePBSIonBeam = copy_beams, create_beam
            calls["copy"] = new
            return new

        def add_plan(**kwargs):
            calls["plan"] = kwargs
            return SimpleNamespace(AddNewBeamSet=add_beam_set)

        _, calls["notes"] = M.copy_plan_to_machine(SimpleNamespace(AddNewPlan=add_plan), "4DDD", "CT1",
                                                   [(source, machine, "4DDD")], MACHINE_DB, progress)
        return calls

    def test_machine_rules_from_the_machine_model(self):
        self.assertEqual(rules("G1_LS"), {"name": "G1_LS", "collimator": (0.0, 360.0), "shortest_line": 0.2,
                                          "range_shifters": {SMALL: "SNOUT_DEG_S"}})
        self.assertAlmostEqual(rules("G2_Y")["shortest_line"], 0.18)
        self.assertEqual((rules("G2")["collimator"], rules("G1")["shortest_line"]), ((0.0, 0.0), None))
        bare = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: SimpleNamespace(
            BeamQualities=[SimpleNamespace(ScanningProperties=None)]))
        self.assertEqual(M.machine_rules(bare, "X")["collimator"], (0.0, 360.0))  # no SupportedCollimatorAngles

    def test_every_beam_is_rebuilt_and_a_supported_angle_kept(self):
        calls = self.run_copy(self.source(snout="Short"), machine="G1_LS")  # G1_LS supports 0..360
        self.assertEqual([(kind, args["Name"], args["CollimatorAngle"]) for kind, args in calls["beams"]],
                         [("rebuilt", "1", 270.0), ("rebuilt", "2", 0.0)])  # in order; no CopyBeamsFromBeamSet
        self.assertEqual(calls["notes"], [("BS1: 2 beams rebuilt on G1_LS; spots moved by up to 0.0000 mm by the "
                                           "line segment adjustment")])  # 0.559 cm segments: no multiple of 0.2
        self.assertEqual({k: calls["beam_set"][k] for k in ("MachineName", "ExaminationName", "TreatmentTechnique",
                                                            "NumberOfFractions")},
                         {"MachineName": "G1_LS", "ExaminationName": "CT1",
                          "TreatmentTechnique": "ProtonPencilBeamScanning", "NumberOfFractions": 5})

    def test_progress_names_the_beam_and_layer(self):
        seen = []
        self.run_copy(self.source(), progress=lambda text, done, total: seen.append((text, done, total)))
        self.assertEqual(seen[:4], [("creating plan 4DDD", 0, 3), ("BS1: beam 1 (1/2)", 0, 3),
                                    ("BS1: beam 1 (1/2), layer 1/2", 1, 3), ("BS1: beam 1 (1/2), layer 2/2", 2, 3)])
        self.assertEqual(seen[4:], [("BS1: beam 2 (2/2)", 2, 3), ("BS1: beam 2 (2/2), layer 1/1", 3, 3),
                                    ("BS1: checking the copy", 3, 3)])

    def test_unsupported_angle_becomes_the_lowest_supported_angle(self):
        source = self.source()
        calls = self.run_copy(source)  # G2 supports only 0
        (kind1, args), (kind2, args2) = calls["beams"]
        self.assertEqual((kind1, kind2, args2["CollimatorAngle"]), ("rebuilt", "rebuilt", 0.0))
        self.assertEqual({k: args[k] for k in ("Name", "CollimatorAngle", "GantryAngle", "SnoutId", "SpotTuneId",
                                               "RangeShifter", "IsocenterData")},
                         {"Name": "1", "CollimatorAngle": 0.0, "GantryAngle": 90.0, "SnoutId": "Slide_out",
                          "SpotTuneId": "Tune4", "RangeShifter": None,
                          "IsocenterData": {"Name": "Iso", "Position": {"x": 1, "y": 2, "z": 3}}})
        self.assertEqual(M.layout_difference([M.beam_layout(b) for b in source.Beams],
                                             [M.beam_layout(b) for b in calls["copy"].Beams]), "")
        self.assertEqual(calls["snout"], 46.5)
        self.assertEqual(calls["notes"], [("BS1: 2 beams rebuilt on G2, 1 (collimator 270 -> 0); spots moved by up "
                                           "to 0.0000 mm by the line segment adjustment")])
        self.assertEqual(M.angle_changes(source, rules("G1_LS")), [])

    def test_rebuilt_line_segments_are_adjusted_like_raysearch(self):
        serpentine = [(0.0, 0.0), (0.4, 0.0), (0.8, 0.0), (0.8, -0.4), (0.4, -0.4), (0.0, -0.4), (0.0, -0.6)]
        adjusted = M.adjust_line_segments(serpentine, 0.2)
        for a, b in zip(adjusted, raysearch_adjustment(serpentine, 0.2, 3e-4)):
            self.assertAlmostEqual(a[0], b[0], places=12)
            self.assertAlmostEqual(a[1], b[1], places=12)
        lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(adjusted, adjusted[1:])]
        self.assertTrue(all(abs(n / 0.2 - round(n / 0.2)) > 1e-4 for n in lengths))  # no multiple of 0.2 left
        self.assertAlmostEqual(lengths[0], 0.4 - 3e-4)
        self.assertAlmostEqual(lengths[-1], 0.2 + 3e-4)  # the shortest length is made longer instead
        self.assertEqual(M.adjust_line_segments(serpentine, 0.18), serpentine)  # G2_Y: 0.4 is no multiple
        self.assertEqual(M.adjust_line_segments(serpentine, None), serpentine)
        # a layer adjusted once (0.3997, 0.2003) with a gap filler segment of 0.6: 0.2003 must not become 0.2
        again = M.adjust_line_segments([(0.0, 0.0), (0.3997, 0.0), (0.6, 0.0), (1.2, 0.0)], 0.2)
        lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(again, again[1:])]
        self.assertTrue(all(abs(n / 0.2 - round(n / 0.2)) > 1e-4 for n in lengths))
        self.assertAlmostEqual(lengths[1], 0.2003 + 3e-4)

        layer = SimpleNamespace(NominalEnergy=139.2, LeafPositions=[[], []], RelativeWeight=0.6, Spots=SimpleNamespace(
            Positions=[SimpleNamespace(x=x, y=y) for x, y in serpentine], Weights=[0.0] + [0.1] * 6,
            SpotGridSpacing=0.4, SpotTuneId="3.0"))
        source = fake_beam_set("BS1", [fake_beam("1G045", 50.0, [], 270.0, SnoutId="Slide_out", Segments=[layer])])
        calls = self.run_copy(source, layer_spacing=0.3997)  # spacing within 0.001; check uses the points sent
        sent = [(p.x, p.y) for p in calls["copy"].Beams[0].Segments[0].Spots.Positions]
        self.assertEqual(sent, adjusted)
        self.assertRegex(calls["notes"][0], r"BS1: 1 beams rebuilt on G2, 1G045 \(collimator 270 -> 0\); spots moved "
                                            r"by up to 0\.0[0-9]{3} mm")

    def test_spacing_is_noted_and_changed_spots_stop_the_run(self):
        notes = self.run_copy(self.source(), layer_spacing=0.4)["notes"]  # spacing is read-only: noted only
        self.assertRegex(notes[0], r"spot spacing differs in 3 of 3 layers \(beam 1 layer 1: 0\.4 instead of 0\.5\); "
                                   r"4DDD phase sorting reads it, so sort the original beam set$")
        self.assertNotIn("spot spacing", self.run_copy(self.source())["notes"][0])
        source, copy_ = [M.beam_layout(b) for b in self.source().Beams], [M.beam_layout(b) for b in self.source().Beams]
        copy_[0][3][0] = copy_[0][3][0][:3] + ([0.5] + copy_[0][3][0][3][1:],)
        self.assertEqual(M.layout_difference(source, copy_),
                         "beam 1 layer 1: spot weights differ from spot 1 (0.5 instead of 0.0166667)")
        layer = SimpleNamespace(NominalEnergy=150.0, LeafPositions=[[], []], RelativeWeight=0.4, Spots=SimpleNamespace(
            Positions=[SimpleNamespace(x=0.4 * i, y=0.0) for i in range(4)], Weights=[0.0, 0.2, 0.1, 0.1],
            SpotGridSpacing=0.4, SpotTuneId="3.0"))
        beam_normalized = fake_beam_set("BS1", [fake_beam("1", 50.0, [], 0.0, SnoutId="Slide_out",
                                                          Segments=[layer, copy.deepcopy(layer)])])
        calls = self.run_copy(beam_normalized)  # layer_weights compensates RayStation's chaining
        self.assertEqual([s.RelativeWeight for s in calls["copy"].Beams[0].Segments], [0.5, 0.5])

    def test_layer_weights_undo_raystation_chaining(self):
        """Raw weights reproduce the 1st-Lung probe (0.991159, 0.00874606, 9.35965e-05); the weights
        from layer_weights come back as the source's."""
        sums = [0.00789704, 0.00882407, 0.0107016]
        source = [SimpleNamespace(Spots=SimpleNamespace(Weights=[0.0, 0.25 * t, 0.75 * t])) for t in sums]
        for weights, expected in ((None, [0.991159, 0.00874606, 9.35965e-05]), (M.layer_weights([s.Spots.Weights for s in source]), None)):
            segments = []
            for s, sent in zip(source, weights or [list(s.Spots.Weights) for s in source]):
                raystation_add_layer(segments, 100.0, [{'x': 0, 'y': 0}] * 3, sent, 0.0)
            got = [s.RelativeWeight for s in segments]
            want = expected or [t / sum(sums) for t in sums]
            for a, b in zip(got, want):
                self.assertAlmostEqual(a / b, 1.0, places=5)
        self.assertEqual(M.layer_weights([s.Spots.Weights for s in source[:1]]), [[0.0, 0.25 * sums[0], 0.75 * sums[0]]])
        empty = fake_beam_set("BS1", [fake_beam("1", 50.0, [], 0.0, SnoutId="Slide_out", Segments=[
            SimpleNamespace(LeafPositions=[[], []], Spots=SimpleNamespace(Weights=[0.0, 0.0])), copy.deepcopy(source[0])])])
        self.assertIn("beam 1: layer 1 has no spot weight; convert it by hand", M.rebuild_problems(empty, "G2"))

    def test_block_mlc_or_foreign_snout_stop_before_creating(self):
        blocked = self.source(Blocks=["block"])
        mlc = self.source(Segments=[fake_layer(150.0, 4, leaves=([-2.0], [2.0]))])
        for source in (blocked, mlc):
            with self.assertRaisesRegex(ValueError, "BS1: beam 1 has a block or MLC, which a rebuilt beam cannot carry"):
                M.copy_plan_to_machine(SimpleNamespace(), "4DDD", "CT1", [(source, "G2", "4DDD")], MACHINE_DB)
        with self.assertRaisesRegex(ValueError, "BS1: beam 1: snout Short is not a snout of G2 \\(Slide_in, Slide_out\\)"):
            M.copy_plan_to_machine(SimpleNamespace(), "4DDD", "CT1", [(self.source(snout="Short"), "G2", "4DDD")],
                                   MACHINE_DB)
        retracted = self.source(Segments=[fake_layer(150.0, 4, leaves=([-10.0], [10.0]))])
        self.assertEqual(M.rebuild_problems(retracted, "G2"), [])
        blocked_short = self.source(snout="Short", Blocks=["block"])  # refused even at a supported angle
        self.assertEqual(len(M.rebuild_problems(blocked_short, "G1_LS")), 1)

    def test_range_shifter_is_passed_by_name(self):
        """CreatePBSIonBeam(RangeShifter=...) takes the name: RayStation refused the G2 ID although G2 lists it."""
        self.assertEqual([M.machine_tag(n) for n in ("G1_LS", "PBS_G2_2026", "Other")], ["G1", "G2", None])

        def beam_set(machine, shifter_id):
            return fake_beam_set("BS1", [fake_beam("1", 50.0, [(150.0, 5)], 0.0, SnoutId="Slide_out",
                                                   RangeShifterId=shifter_id)], machine)
        for source_machine, shifter, target, sent in (
                ("G2", BIG, "G2", "SNOUT_DEG_B"),     # a newer G2 version keeps the beam's own range shifter
                ("G2", SMALL, "G2", "SNOUT_DEG_S"),
                ("OLD_G1", SMALL, "G2", "SNOUT_DEG_B"),  # another type: the target type's range shifter
                ("G2", BIG, "G1_LS", "SNOUT_DEG_S")):
            source = beam_set(source_machine, shifter)
            if target == "G1_LS":
                source.Beams[0].SnoutId = "Short"
            calls = self.run_copy(source, machine=target)
            self.assertEqual(calls["beams"][0][1]["RangeShifter"], sent, (source_machine, shifter, target))
        on_g1 = self.source(snout="Short", RangeShifterId=SMALL)
        self.assertEqual(M.rebuild_problems(on_g1, "Other"),
                         ["beam 1 has a range shifter but RANGE_SHIFTERS has none for Other"])

    def test_a_range_shifter_the_target_lacks_stops_before_creating(self):
        source = fake_beam_set("BS1", [fake_beam("1", 50.0, [(150.0, 5)], 0.0, SnoutId="Short",
                                                 RangeShifterId=SMALL)], "G1")
        bare = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: SimpleNamespace(
            SupportedCollimatorAngles={'x': 0.0, 'y': 360.0}, RangeShifters=[], BeamQualities=[SimpleNamespace(
                ScanningProperties=SimpleNamespace(BeamScanningMaximumSpeed=[20.0, 20.0],
                                                   SpotDeliveryTimeResolution=1e-4))]))
        case = SimpleNamespace(AddNewPlan=lambda **kw: self.fail("a plan was created"))
        with self.assertRaisesRegex(ValueError, "BS1: beam 1: range shifter SNOUT_DEG_S is not on G1_LS \\(none\\)"):
            M.copy_plan_to_machine(case, "4DDD", "CT1", [(source, "G1_LS", "4DDD")], bare)

    def test_missing_machine_attributes_read_as_none(self):
        class RsObject:  # RayStation raises KeyError for a missing attribute
            def __getattr__(self, name):
                raise KeyError(name)

        self.assertIsNone(M.optional(RsObject(), "SupportedCollimatorAngles"))
        self.assertIsNone(M.optional(SimpleNamespace(), "CommissionTime"))
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: RsObject())
        self.assertEqual(M.machine_problem(db, SimpleNamespace(MachineName="G2"), ["G2"]), "")
        machine = SimpleNamespace(BeamQualities=[SimpleNamespace(ScanningProperties=None)])
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: machine)
        self.assertEqual(M.machine_rules(db, "G2")["collimator"], (0.0, 360.0))  # no SupportedCollimatorAngles

    def test_collimator_ranges_and_layout_difference(self):
        self.assertEqual([M.collimator_allowed(a, (0.0, 0.0)) for a in (0.0, 360.0, -0.0, 270.0, 90.0)],
                         [True, True, True, False, False])
        self.assertTrue(all(M.collimator_allowed(a, (0.0, 360.0)) for a in (0.0, 90.0, 270.0, 359.9)))
        source = [M.beam_layout(b) for b in self.source().Beams]
        self.assertEqual(M.layout_difference(source, source), "")
        self.assertEqual(M.layout_difference(source, source[:1]), "1 beams instead of 2")
        self.assertEqual(M.layout_difference(source, [(99.0,) + source[0][1:]] + source[1:]),
                         "beam 1: MU 99.0 instead of 100.0")

class StandaloneOverrideTests(unittest.TestCase):
    """scripts/rs_machine_override.py run on its own for the open patient."""

    def rows(self):
        def row(plan, bs, target, feas=None, problems=()):
            return {"case": "C1", "plan": plan, "beam_set": bs, "exam": "CT", "target": target,
                    "feasibility": feas or {}, "rebuild_problems": {target: list(problems)}}
        return [row("1st-Lung", "BS1", "G2"), row("1st-Lung", "BS2", "G2"), row("2nd-Lung", "BS3", ""),
                row("3rd-Lung", "BS4", "G3", {"G3": "Invalid collimator angle"}),
                row("4th-Lung", "BS5", "G2"), row("5th-Lung", "BS6", "G2", problems=["beam 1 has a block or MLC"]),
                row("6th-Lung", "BS7", "G2")] + [dict(row("7th-Lung", "BS8", "G2"), ct_target="CT 2024")]

    def test_rows_of_the_emulator_patient(self):
        session = Session.synthetic()
        with session.activate():
            patient, db = session.current["Patient"], session.current["MachineDB"]
            keys, machines, systems, times = M.patient_plans(patient, db)
            rules = {}
            case = patient.Cases[keys[0][0]]
            rows = M.plan_rows(case, case.TreatmentPlans[keys[0][1]], db, machines, systems, times, rules)
        self.assertEqual((keys, machines, systems), ([(case.CaseName, "SyntheticPlan")], ["SYNTHETIC_PROTON"],
                                                     ["Synthetic"]))
        self.assertEqual(list(rules), ["SYNTHETIC_PROTON"])  # the machine rules are cached for the next plan
        # the Target starts on the beam set's own machine when it is commissioned, the CT is kept when current
        self.assertEqual([(r["plan"], r["beam_set"], r["machine"], r["problem"], r["target"], r["collimator"],
                           r["rebuild_problems"], r["ct_system"], r["ct_problem"], r["ct_target"]) for r in rows],
                         [("SyntheticPlan", "SyntheticBeamSet", "SYNTHETIC_PROTON", "", "SYNTHETIC_PROTON", "0",
                           {"SYNTHETIC_PROTON": []}, "Synthetic", "", "")])
        self.assertEqual(rows[0]["angle_changes"], {"SYNTHETIC_PROTON": []})  # no SupportedCollimatorAngles: any

    def test_only_target_machines_are_read_and_tested(self):
        loaded, tested = [], []
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: loaded.append(machineName) or
                             fake_machine(machineName))
        source = fake_beam_set("BS1", [fake_beam("1", 50.0, [(150.0, 3)], 270.0, SnoutId="Slide_out")])
        source.MachineFeasibilityTest = lambda TreatmentMachineName: tested.append(TreatmentMachineName) or \
            ("Invalid collimator angle" if TreatmentMachineName == "G2" else "")
        old, current = ({"problem": problem, "source": source, "angle_changes": {}, "feasibility": {}}
                        for problem in ("deprecated version", ""))
        rules_cache = {}
        M.check_targets([(old, "G2"), (current, "G2"), (old, "")], db, rules_cache)
        self.assertEqual((loaded, tested, list(rules_cache)), (["G2"], ["G2"], ["G2"]))  # G2 read once
        self.assertEqual((old["angle_changes"], old["feasibility"], current["feasibility"]),
                         ({"G2": ["1 (collimator 270 -> 0)"]}, {"G2": "Invalid collimator angle"}, {}))
        M.check_targets([(old, "G2"), (old, "G1_LS")], db, rules_cache)  # G2 is not checked again
        self.assertEqual((loaded, tested, old["feasibility"]), (["G2", "G1_LS"], ["G2", "G1_LS"],
                                                                {"G2": "Invalid collimator angle", "G1_LS": ""}))

    def test_beams_are_read_once_for_every_machine(self):
        source = fake_beam_set("BS1", [fake_beam("1", 50.0, [(150.0, 3)], 0.0, SnoutId="Short",
                                                 RangeShifterId="895f6df1-993d-4365-bf4f-2e996b2cd86c")])
        facts = M.beam_facts(source)
        self.assertEqual(facts, [("1", "Short", True, False, 0)])
        for machine in ("G1_LS", "G2", "Other"):  # the facts alone give the same answers, without the beams
            self.assertEqual(M.rebuild_problems(None, machine, facts), M.rebuild_problems(source, machine))
        self.assertAlmostEqual(M.largest_shift([[(0.0, 0.0), (0.4, 0.0)]], [[(0.0, 0.0), (0.4, 0.0003)]]), 0.0003)

    def test_only_selected_plans_are_copied_and_checked_before_creating(self):
        day = datetime.date(2026, 11, 25)
        self.assertEqual(M.copy_jobs(self.rows(), {"C1": []}, set(), day), ([], [], []))  # nothing ticked
        selected = {("C1", p) for p in ("1st-Lung", "2nd-Lung", "3rd-Lung", "4th-Lung", "5th-Lung", "7th-Lung")}
        jobs, errors, warnings = M.copy_jobs(self.rows(), {"C1": ["4th-Lung-261125"]}, selected, day)
        self.assertEqual(jobs, [("C1", "1st-Lung", "1st-Lung-261125", "CT", [("BS1", "G2"), ("BS2", "G2")], ""),
                                ("C1", "3rd-Lung", "3rd-Lung-261125", "CT", [("BS4", "G3")], ""),
                                ("C1", "7th-Lung", "7th-Lung-261125", "CT", [("BS8", "G2")], "CT 2024")])
        self.assertEqual(errors, ["2nd-Lung/BS3: no target machine",
                                  "4th-Lung: plan 4th-Lung-261125 already exists in case C1 (already converted)",
                                  "5th-Lung/BS6: beam 1 has a block or MLC"])
        self.assertEqual(warnings, ["3rd-Lung/BS4: MachineFeasibilityTest for G3: Invalid collimator angle"])
        self.assertEqual(M.proposed_machine("G1", "deprecated version", ["G1"]), "G1")  # no G1_LS: same name
        self.assertEqual(M.proposed_machine("G1", "", ["G1"]), "")

    def test_deprecated_machines_get_the_default_of_their_type(self):
        machines = ["G1", "G1_LS", "G1_LS_Y", "G2", "G2_Y"]
        for machine, proposed in (("G1", "G1_LS"), ("G1_LS", "G1_LS"), ("G1_LS_Y", "G1_LS"), ("G2_Y", "G2"),
                                  ("G2_OLD", "G2"), ("P3", "")):
            self.assertEqual(M.proposed_machine(machine, "deprecated version", machines), proposed, machine)
        self.assertEqual(M.proposed_machine("G1_LS", "", machines), "")  # current: no override
        self.assertEqual(M.proposed_machine("G1_LS_Y", "deprecated version", machines, {"G1": "G1_LS_Y"}), "G1_LS_Y")
        self.assertEqual(M.proposed_machine("G1", "deprecated version", ["G1", "G2"], {"G1": ""}), "G1")
        self.assertEqual(M.proposed_imaging_system("OCT3_Ti", "deprecated version", ["OCT3", "OCT3_Ti"]), "OCT3")
        self.assertEqual(M.proposed_imaging_system("OCT3", "", ["OCT3"]), "")
        self.assertEqual(M.dated_plan_name("1st-Lung", datetime.date(2026, 1, 5)), "1st-Lung-260105")

    def test_plan_drop_down_labels(self):
        one_case = [("C1", "1st-Lung"), ("C1", "2nd-Lung")]
        self.assertEqual(M.plan_choices(one_case), {"1st-Lung": ("C1", "1st-Lung"), "2nd-Lung": ("C1", "2nd-Lung")})
        self.assertEqual(list(M.plan_choices(one_case + [("C2", "1st-Lung")])),
                         ["C1 / 1st-Lung", "C1 / 2nd-Lung", "C2 / 1st-Lung"])

    def test_run_stops_at_the_first_failed_copy(self):
        made = []

        def copy_plan(case, new_plan, exam, copies, machine_db, progress=None):
            if new_plan == "2nd_new":
                raise RuntimeError("spots changed")
            made.append((new_plan, exam, [(bs.name, machine, name) for bs, machine, name in copies]))
            return Plan(new_plan), ["note " + new_plan]

        class Plan(str):  # a plan named like the fakes' notes, with one beam set
            BeamSets: ClassVar[list] = ["copy set"]

        goals = []  # read before anything is made (on a CT copy or not), copied after the rebuild
        for name, fake in (("read_goals", lambda case, plan, bs, on_copy: goals.append(("read", bs.name, on_copy))
                            or "goals of " + bs.name),
                           ("copy_goals", lambda case, plan, copy_set, goal: goals.append(("copy", goal)) or [])):
            context = patch.object(M, name, fake)
            context.start()
            self.addCleanup(context.stop)

        def copy_exam(patient, case, copies, patient_db, clinic_db):
            (exam, system), = copies  # the override copies its one planning CT
            made.append(("CT", exam, system, patient_db, clinic_db))
            return {"CT": "CT - Copy"}

        def dose(plan, sources, progress=None):
            made.append(("dose", plan, [s.name for s in sources]))

        plans = {p: SimpleNamespace(BeamSets={"BS": SimpleNamespace(name=p + "/BS")}) for p in ("0th", "1st", "2nd",
                                                                                                  "3rd")}
        patient = SimpleNamespace(Cases={"C1": SimpleNamespace(TreatmentPlans=plans, Examinations={"CT": "exam CT"})})
        jobs = [("C1", "0th", "0th_new", "CT", [("BS", "G2")], "CT 2024")]
        jobs += [("C1", p, p + "_new", "CT", [("BS", "G2")], "") for p in ("1st", "2nd", "3rd")]
        with patch.object(M, "copy_plan_to_machine", copy_plan), patch.object(M, "copy_examinations", copy_exam), \
                patch.object(M, "compute_final_dose", dose):
            created, notes, failed = M.run_copies(patient, jobs, MACHINE_DB, patient_db="PDB", clinic_db="CDB")
        self.assertEqual(created, ["C1 / 0th_new", "C1 / 1st_new"])
        self.assertEqual(notes, ["CT CT copied to CT - Copy with imaging system CT 2024", "note 0th_new",
                                 "dose computed on CT - Copy with IonMonteCarlo", "note 1st_new",
                                 "dose computed on CT with IonMonteCarlo"])
        self.assertEqual(failed, ["2nd -> 2nd_new: RuntimeError: spots changed"])
        self.assertEqual(goals, [("read", "0th/BS", True), ("copy", "goals of 0th/BS"), ("read", "1st/BS", False),
                                 ("copy", "goals of 1st/BS"), ("read", "2nd/BS", False)])
        self.assertEqual(made, [("CT", "exam CT", "CT 2024", "PDB", "CDB"),  # the plan goes on the copy of the CT
                                ("0th_new", "CT - Copy", [("0th/BS", "G2", "BS")]), ("dose", "0th_new", ["0th/BS"]),
                                ("1st_new", "CT", [("1st/BS", "G2", "BS")]), ("dose", "1st_new", ["1st/BS"])])
        made.clear()  # without the final dose
        with patch.object(M, "copy_plan_to_machine", copy_plan), patch.object(M, "compute_final_dose", dose):
            created, notes, failed = M.run_copies(patient, jobs[1:2], MACHINE_DB, compute_dose=False)
        self.assertEqual((created, notes, failed), (["C1 / 1st_new"], ["note 1st_new", "dose not computed"], []))
        self.assertEqual(made, [("1st_new", "CT", [("1st/BS", "G2", "BS")])])
        made.clear()  # without the final dose, a chosen conversion table does not copy the CT
        with patch.object(M, "copy_plan_to_machine", copy_plan), patch.object(M, "copy_examinations", copy_exam), \
                patch.object(M, "compute_final_dose", dose):
            created, notes, failed = M.run_copies(patient, jobs[:1], MACHINE_DB, compute_dose=False)
        self.assertEqual((created, notes, failed), (["C1 / 0th_new"], [
            "CT CT not copied with imaging system CT 2024 (no dose computation)", "note 0th_new",
            "dose not computed"], []))
        self.assertEqual(made, [("0th_new", "CT", [("0th/BS", "G2", "BS")])])

    def test_old_ct_imaging_system_is_found_and_a_current_one_proposed(self):
        def exam(name, time=None):
            return SimpleNamespace(EquipmentInfo=SimpleNamespace(
                ImagingSystemReference=SimpleNamespace(ImagingSystemName=name, CommissioningTime=time)))
        names, times = ["CT 2024", "CT 2025"], {"CT 2024": "2024-05-01"}
        self.assertEqual(M.imaging_problem(exam("CT 2024", "2024-05-01"), names, times), "")
        self.assertEqual(M.imaging_problem(exam("CT 2024", "2019-01-01"), names, times), "deprecated version")
        self.assertEqual(M.imaging_problem(exam("CT 2025", "2019-01-01"), names, times), "")  # no time to compare
        self.assertEqual(M.imaging_problem(exam("CT 2019"), names, times), "deprecated or removed")
        self.assertEqual(M.imaging_problem(SimpleNamespace(EquipmentInfo=SimpleNamespace(ImagingSystemReference=None)),
                                           names, times), "no imaging system")
        self.assertEqual(M.proposed_imaging_system("CT 2024", "", names), "")  # current: keep the CT
        self.assertEqual(M.proposed_imaging_system("CT 2024", "deprecated version", names), "CT 2024")
        self.assertEqual(M.proposed_imaging_system("CT 2019", "deprecated or removed", names), "CT 2024")
        self.assertEqual(M.proposed_imaging_system("CT 2019", "deprecated or removed", []), "")
        patient = SimpleNamespace(GetImagingSystemsNames=lambda: ["CT 2025", "CT 2024"])
        db = SimpleNamespace(GetCtImagingSystemsNameAndCommissionTime=lambda: {"CT 2024": 1})
        self.assertEqual(M.ct_imaging_systems(patient, db), (["CT 2024", "CT 2025"], {"CT 2024": "1"}))
        db = SimpleNamespace(GetCtImagingSystemsNameAndCommissionTime=lambda: ["CT 2024"])  # not a {name: time} dict
        with patch("sys.stderr"):
            self.assertEqual(M.ct_imaging_systems(patient, db), (["CT 2024", "CT 2025"], {}))

    def test_ct_copy_is_an_anonymized_export_imported_and_registered(self):
        calls = []
        old = SimpleNamespace(Name="CT")
        imported = SimpleNamespace(Name="CT 2", EquipmentInfo=SimpleNamespace(
            SetImagingSystemReference=lambda **kw: calls.append(("system", kw))))
        examinations = {"CT": old, "CT 1": SimpleNamespace(Name="CT 1")}

        class Examinations(dict):
            def __iter__(self):
                return iter(self.values())

            def __getitem__(self, name):  # by the examination's current name, as RayStation (it may be renamed)
                return next(e for e in self.values() if e.Name == name)

        def export(ExportFolderPath, **kw):
            calls.append(("export", kw))
            Path(ExportFolderPath, "a.dcm").write_text("")

        def import_data(Path, **kw):
            calls.append(("import", os.listdir(Path), kw))
            imported.Name = "CT 2"  # the name RayStation gives the imported series
            case.Examinations["CT 2"] = imported

        geometries = [SimpleNamespace(OfRoi=SimpleNamespace(Name=n), HasContours=lambda c=c: c)
                      for n, c in (("External", True), ("Empty", False), ("PTV", True))]
        case = SimpleNamespace(
            CaseName="C1", Examinations=Examinations(examinations), ScriptableDicomExport=export,
            CreateNamedIdentityFrameOfReferenceRegistration=lambda **kw: calls.append(("registration", kw)),
            SetFoRRegistrationMatrix=lambda **kw: calls.append(("matrix", kw)),
            PatientModel=SimpleNamespace(StructureSets={"CT": SimpleNamespace(RoiGeometries=geometries)},
                                         CopyRoiGeometries=lambda **kw: calls.append(("rois", kw))))
        patient = SimpleNamespace(Save=lambda: calls.append(("save",)), ImportDataFromPath=import_data)
        patient_db = SimpleNamespace(
            QueryPatientsFromPath=lambda Path, SearchCriterias: [("patient", SearchCriterias["PatientID"])],
            QueryStudiesFromPath=lambda Path, SearchCriterias: [("study", SearchCriterias)],
            QuerySeriesFromPath=lambda Path, SearchCriterias: [{"Modality": "CT", "of": SearchCriterias},
                                                               {"Modality": "RTSTRUCT"}])
        options = SimpleNamespace(RetainLongitudinalTemporalInformationFullDatesOption=True,
                                  RetainDeviceIdentityOption=True, RetainInstitutionIdentityOption=False,
                                  RetainUIDs=True, RetainSafePrivateOption=True)
        clinic_db = SimpleNamespace(GetSiteSettings=lambda: SimpleNamespace(
            DicomSettings=SimpleNamespace(DefaultAnonymizationOptions=options)))
        with tempfile.TemporaryDirectory() as drive:
            root = os.path.join(drive, "RS CT backup")
            with patch.object(M, "CT_EXPORT_ROOT", root):  # missing: made for the export, then removed
                M.copy_examinations(patient, case, [(old, "CT 2024")], patient_db, clinic_db)
                self.assertEqual(os.listdir(drive), [])
                case.Examinations.pop("CT 2")

                def failing_export(**kw):
                    raise RuntimeError("export refused")
                case.ScriptableDicomExport = failing_export
                with self.assertRaisesRegex(RuntimeError, "export refused"):
                    M.copy_examinations(patient, case, [(old, "CT 2024")], patient_db, clinic_db)
                self.assertEqual(os.listdir(drive), [])  # removed after a failure too
                case.ScriptableDicomExport = export
                os.mkdir(root)
                open(os.path.join(root, "kept.txt"), "w").close()  # an existing folder and its files are kept
                calls.clear()
                name = M.copy_examinations(patient, case, [(old, "CT 2024")], patient_db, clinic_db)["CT"]
                self.assertEqual(os.listdir(root), ["kept.txt"])  # only the run's own export folder is removed
        self.assertEqual((name, imported.Name), ("CT-copied", "CT-copied"))  # renamed after the original
        identity = {"M%d%d" % (r, c): float(r == c) for r in range(1, 5) for c in range(1, 5)}
        self.assertEqual(calls, [
            ("save",),
            ("export", {"AnonymizationSettings": {  # site defaults, but UIDs are never retained
                "Anonymize": True, "AnonymizedName": "anonymizedID", "AnonymizedID": "anonymizedID",
                "RetainDates": True, "RetainDeviceIdentity": True, "RetainInstitutionIdentity": False,
                "RetainUIDs": False, "RetainSafePrivateAttributes": True},
                "Examinations": ["CT"], "IgnorePreConditionWarnings": True}),
            ("save",),  # RayStation refuses an import with unsaved changes ("State must be saved.", 2026-12-01)
            ("import", ["a.dcm"], {"SeriesOrInstances": [{"Modality": "CT", "of": ("study", ("patient", "anonymizedID"))}],
                                   "CaseName": "C1", "AllowMismatchingPatientID": True}),
            ("registration", {"FromExaminationName": "CT-copied", "ToExaminationName": "CT",
                              "RegistrationName": "CT-copied identity", "Description": None}),
            ("matrix", {"FromExaminationName": "CT-copied", "ToExaminationName": "CT",
                        "TransformationMatrix": identity}),
            ("system", {"ImagingSystemName": "CT 2024"}),
            ("rois", {"SourceExamination": old, "TargetExaminationNames": ["CT-copied"], "RoiNames": ["External", "PTV"],
                      "ImageRegistrationNames": [], "TargetExaminationNamesToSkipAddedReg": ["CT-copied"]}),  # required
            ("save",)])  # the complete copy, so a later run can use it
        self.assertEqual(M.copied_name("Treatment-261111", ["Treatment-261111"]), "Treatment-261111-copied")
        self.assertEqual(M.copied_name("CT", ["CT-copied", "CT-copied 2"]), "CT-copied 3")  # a name already taken

    def test_several_cts_are_all_exported_before_any_import_each_import_after_a_save(self):
        calls, exams = [], []

        def exam(name):
            e = SimpleNamespace(Name=name)
            e.EquipmentInfo = SimpleNamespace(SetImagingSystemReference=lambda **kw: calls.append(("system", e.Name)))
            exams.append(e)
            return e

        class Examinations(list):
            def __getitem__(self, name):
                return next(e for e in self if e.Name == name)

        phases = [exam("00%"), exam("10%")]
        exported = {}

        def export(ExportFolderPath, Examinations, **kw):
            calls.append(("export", Examinations[0]))
            exported[ExportFolderPath] = Examinations[0]

        def import_data(Path, **kw):
            calls.append(("import", exported[Path]))
            case.Examinations.append(exam("CT %d" % len(case.Examinations)))  # RayStation's import name

        case = SimpleNamespace(
            CaseName="C1", Examinations=Examinations(phases), ScriptableDicomExport=export,
            CreateNamedIdentityFrameOfReferenceRegistration=lambda **kw: calls.append(
                ("registration", kw["FromExaminationName"], kw["ToExaminationName"])),
            SetFoRRegistrationMatrix=lambda **kw: None,
            PatientModel=SimpleNamespace(StructureSets={n: SimpleNamespace(RoiGeometries=[]) for n in ("00%", "10%")}))
        patient = SimpleNamespace(Save=lambda: calls.append(("save",)), ImportDataFromPath=import_data)
        patient_db = SimpleNamespace(QueryPatientsFromPath=lambda Path, SearchCriterias: ["p"],
                                     QueryStudiesFromPath=lambda Path, SearchCriterias: ["s"],
                                     QuerySeriesFromPath=lambda Path, SearchCriterias: [{"Modality": "CT"}])
        options = SimpleNamespace(RetainLongitudinalTemporalInformationFullDatesOption=True,
                                  RetainDeviceIdentityOption=True, RetainInstitutionIdentityOption=True,
                                  RetainSafePrivateOption=True)
        clinic_db = SimpleNamespace(GetSiteSettings=lambda: SimpleNamespace(
            DicomSettings=SimpleNamespace(DefaultAnonymizationOptions=options)))
        with tempfile.TemporaryDirectory() as root, patch.object(M, "CT_EXPORT_ROOT", root):
            names = M.copy_examinations(patient, case, [(phases[0], "CT 2025"), (phases[1], "CT 2025")],
                                        patient_db, clinic_db)
            self.assertEqual(os.listdir(root), [])
        self.assertEqual(names, {"00%": "00%-copied", "10%": "10%-copied"})
        # no export after an import; a save right before each import (RayStation: "State must be saved.", 2026-12-01)
        self.assertEqual(calls[:7], [("save",), ("export", "00%"), ("export", "10%"), ("save",), ("import", "00%"),
                                     ("save",), ("import", "10%")])
        self.assertEqual([c for c in calls if c[0] == "registration"],
                         [("registration", "00%-copied", "00%"), ("registration", "10%-copied", "10%")])

    def test_final_dose_on_the_source_voxel_size(self):
        calls = []
        beams = [SimpleNamespace(Name="1", BeamMU=100.0)]
        copy_set = SimpleNamespace(DicomPlanLabel="BS", Beams=beams,
                                   SetDefaultDoseGrid=lambda **kw: calls.append(("grid", kw)),
                                   ComputeDose=lambda **kw: calls.append(("dose", kw)))
        source = SimpleNamespace(GetDoseGrid=lambda: SimpleNamespace(VoxelSize=SimpleNamespace(x=0.2, y=0.2, z=0.3)),
                                 Beams=[SimpleNamespace(Name="1", BeamMU=100.0)])
        M.compute_final_dose(SimpleNamespace(BeamSets=[copy_set]), [source])
        self.assertEqual(calls, [("grid", {"VoxelSize": {"x": 0.2, "y": 0.2, "z": 0.3}}),
                                 ("dose", {"ComputeBeamDoses": True, "DoseAlgorithm": "IonMonteCarlo",
                                           "ForceRecompute": True, "RunEntryValidation": True})])

        def scaling_dose(**kw):  # e.g. auto scaled to the copied prescription
            beams[0].BeamMU = 104.0
        copy_set.ComputeDose = scaling_dose
        with self.assertRaisesRegex(RuntimeError, "changed beam MU: 1 104 instead of 100"):
            M.compute_final_dose(SimpleNamespace(BeamSets=[copy_set]), [source])


def fake_function(kind, roi, robust=False, weight=1.0, beam_specific=False, **parameters):
    dfp = SimpleNamespace(Weight=weight, **parameters)
    if kind not in ("DoseFallOff", "UniformityConstraint"):  # these have no FunctionType (RaySearch's example)
        dfp.FunctionType = kind
    return SimpleNamespace(DoseFunctionParameters=dfp, ForRegionOfInterest=SimpleNamespace(Name=roi),
                           UseRobustness=robust, UseBeamSpecificForAllBeams=beam_specific)


def fake_optimization(label, objectives=(), constraints=(), auto_scale=False):
    po = SimpleNamespace(Objective=SimpleNamespace(ConstituentFunctions=list(objectives)), Constraints=list(constraints),
                         OptimizedBeamSets=[SimpleNamespace(DicomPlanLabel=label)], AutoScaleToPrescription=auto_scale)

    def add(FunctionType, RoiName, IsConstraint, IsRobust, RestrictAllBeamsIndividually=False,
            RestrictToBeamSet=None):  # defaults
        if RestrictAllBeamsIndividually and RestrictToBeamSet != label:  # RayStation's refusal, 2026-11-25
            raise ValueError("It is not allowed to restrict to all beams individually without restricting to beam set")
        function = fake_function(FunctionType, RoiName, IsRobust, weight=1.0, beam_specific=RestrictAllBeamsIndividually)
        (po.Constraints if IsConstraint else po.Objective.ConstituentFunctions).append(function)
        return function
    po.AddOptimizationFunction = add
    return po


def fake_reference(structure, kind, dose, volume=0.0, level=1.0):
    return SimpleNamespace(OnStructure=SimpleNamespace(Name=structure) if structure else None, PrescriptionType=kind,
                           DoseValue=dose, DoseVolume=volume, RelativePrescriptionLevel=level)


class GoalCopyTests(unittest.TestCase):
    """read_goals / copy_goals: prescription and optimization functions copied to the rebuilt beam set."""

    def setUp(self):
        self.case = SimpleNamespace(PatientModel=SimpleNamespace(
            RegionsOfInterest=[SimpleNamespace(Name=n) for n in ("PTV", "CTV", "Lung", "Cord")],
            PointsOfInterest=[SimpleNamespace(Name="Ref")]))
        primary = fake_reference("PTV", "DoseAtVolume", 6000.0, 95.0)
        self.source_set = SimpleNamespace(DicomPlanLabel="BS1", Prescription=SimpleNamespace(
            PrimaryPrescriptionDoseReference=primary,
            PrescriptionDoseReferences=[fake_reference("CTV", "AverageDose", 6100.0, level=0.98), primary]))
        self.source_plan = SimpleNamespace(Name="1st-Lung", PlanOptimizations=[fake_optimization(
            "BS1", objectives=[fake_function("MinDvh", "CTV", True, 50.0, True, DoseLevel=6000.0, PercentVolume=98.0),
                               fake_function("UniformEud", "PTV", False, 5.0, DoseLevel=6000.0, EudParameterA=1.0),
                               fake_function("DoseFallOff", "Lung", False, 2.0, HighDoseLevel=6000.0,
                                             LowDoseLevel=3000.0, LowDoseDistance=1.5, AdaptToTargetDoseLevels=True,
                                             PenaltyType="Dose", RelativeLowDoseWeight=2.0, Smoothness=0.0,
                                             VicinityExponent=1.0)],
            constraints=[fake_function("MaxDose", "Cord", DoseLevel=4500.0)], auto_scale=True)])

    def copy_set(self, label="BS1"):
        references = []

        def add_roi(RoiName, DoseVolume, PrescriptionType, DoseValue, RelativePrescriptionLevel):
            references.append(fake_reference(RoiName, PrescriptionType, DoseValue, DoseVolume, RelativePrescriptionLevel))
            prescription.PrimaryPrescriptionDoseReference = references[0]  # the first one added is primary
        prescription = SimpleNamespace(PrescriptionDoseReferences=references, PrimaryPrescriptionDoseReference=None)
        copy_set = SimpleNamespace(DicomPlanLabel=label, Prescription=prescription, AddRoiPrescriptionDoseReference=add_roi)
        plan = SimpleNamespace(Name="1st-Lung_new", PlanOptimizations=[fake_optimization(label)])
        copy_set.SetAutoScaleToPrimaryPrescription = lambda AutoScale: setattr(
            plan.PlanOptimizations[0], "AutoScaleToPrescription", AutoScale)
        return plan, copy_set

    def test_prescription_and_functions_are_copied_and_read_back(self):
        goals = M.read_goals(self.case, self.source_plan, self.source_set, on_ct_copy=True)
        self.assertEqual(goals[0], [("ROI", "PTV", "DoseAtVolume", 6000.0, 95.0, 1.0),  # the primary first
                                    ("ROI", "CTV", "AverageDose", 6100.0, 0.0, 0.98)])
        self.assertEqual([f[:5] for f in goals[2]], [("MinDvh", "CTV", False, True, True),
                                                    ("TargetEud", "PTV", False, False, False),
                                                    ("DoseFallOff", "Lung", False, False, False),
                                                    ("MaxDose", "Cord", True, False, False)])
        plan, copy_set = self.copy_set()
        notes = M.copy_goals(self.case, plan, copy_set, goals)
        self.assertEqual(copy_set.Prescription.PrimaryPrescriptionDoseReference.OnStructure.Name, "PTV")
        self.assertTrue(plan.PlanOptimizations[0].AutoScaleToPrescription)
        copied = plan.PlanOptimizations[0].Objective.ConstituentFunctions
        self.assertEqual((copied[2].DoseFunctionParameters.LowDoseDistance, copied[0].DoseFunctionParameters.Weight),
                         (1.5, 50.0))
        self.assertEqual((copied[2].DoseFunctionParameters.RelativeLowDoseWeight, copied[0].UseBeamSpecificForAllBeams,
                          copied[1].UseBeamSpecificForAllBeams), (2.0, True, False))
        self.assertIn("prescription (2) and 4 optimization functions copied", notes[0])
        self.assertIn("robustness settings", notes[1])

    def test_a_copy_that_differs_stops_the_run(self):
        goals = M.read_goals(self.case, self.source_plan, self.source_set, on_ct_copy=False)
        plan, copy_set = self.copy_set()
        add = plan.PlanOptimizations[0].AddOptimizationFunction
        plan.PlanOptimizations[0].AddOptimizationFunction = lambda **kw: add(**dict(kw, IsRobust=False))
        with self.assertRaisesRegex(RuntimeError, "optimization functions of beam set BS1 differ"):
            M.copy_goals(self.case, plan, copy_set, goals)

    def test_a_dropped_beam_specific_flag_stops_the_run(self):
        goals = M.read_goals(self.case, self.source_plan, self.source_set, on_ct_copy=False)
        plan, copy_set = self.copy_set()
        add = plan.PlanOptimizations[0].AddOptimizationFunction
        plan.PlanOptimizations[0].AddOptimizationFunction = lambda **kw: add(**dict(kw, RestrictAllBeamsIndividually=False,
                                                                                    RestrictToBeamSet=None))
        with self.assertRaisesRegex(RuntimeError, "optimization functions of beam set BS1 differ"):
            M.copy_goals(self.case, plan, copy_set, goals)

    def test_what_cannot_be_copied_is_refused_before_anything_is_made(self):
        site = SimpleNamespace(DicomPlanLabel="BS1", Prescription=SimpleNamespace(
            PrimaryPrescriptionDoseReference=fake_reference(None, "DoseAtPoint", 6000.0),
            PrescriptionDoseReferences=[]))
        with self.assertRaisesRegex(ValueError, "prescription DoseAtPoint on no ROI or POI"):
            M.read_goals(self.case, self.source_plan, site, on_ct_copy=False)
        poi = SimpleNamespace(DicomPlanLabel="BS1", Prescription=SimpleNamespace(
            PrimaryPrescriptionDoseReference=fake_reference("Ref", "DoseAtPoint", 6000.0), PrescriptionDoseReferences=[]))
        self.assertEqual(M.read_goals(self.case, self.source_plan, poi, on_ct_copy=False)[0][0][:2], ("POI", "Ref"))
        with self.assertRaisesRegex(ValueError, "POIs are not copied to the CT copy"):
            M.read_goals(self.case, self.source_plan, poi, on_ct_copy=True)
        self.assertEqual(M.read_goals(self.case, self.source_plan, SimpleNamespace(DicomPlanLabel="BS1"), False)[0],
                         [])  # no prescription: nothing to copy (functions are still read)
        self.source_plan.PlanOptimizations[0].Constraints.append(fake_function("MaxLet_d", "Cord", LetLevel=2.0))
        with self.assertRaisesRegex(ValueError, "optimization function MaxLet_d on Cord cannot be copied"):
            M.read_goals(self.case, self.source_plan, self.source_set, on_ct_copy=False)


class OverrideWindowTests(unittest.TestCase):
    """The override window opens before the plan names are listed, and reads a plan only when it is chosen,
    both in a background thread."""

    def pump(self, root, until):
        """Run the Tk loop until until() is true; returns the number of turns."""
        turns, end = 0, time.time() + 10
        while not until():
            self.assertLess(time.time(), end, "timed out")
            root.update()
            turns += 1
            time.sleep(0.01)
        return turns

    def test_window_lists_plan_names_first_and_reads_a_plan_when_chosen(self):
        root = tk_root(self)
        self.addCleanup(root.destroy)
        session, plans, rows = Session.synthetic(), M.patient_plans, M.plan_rows
        read = []

        def slow_plans(patient, machine_db):
            time.sleep(0.3)
            return plans(patient, machine_db)

        def slow_rows(case, plan, *args):
            read.append(plan.Name)
            time.sleep(0.3)
            return rows(case, plan, *args)

        with patch.object(M, "patient_plans", slow_plans), patch.object(M, "plan_rows", slow_rows):
            app = M.App(root, *(session.current[k] for k in ("Patient", "MachineDB", "PatientDB", "ClinicDB")))
            self.assertEqual((list(app.plan_box["values"]), app.notes.get()), ([], "Reading the patient's plans ..."))
            self.assertTrue(app.plan_box.instate(["disabled"]) and app.convert_button.instate(["disabled"]))
            self.assertGreater(self.pump(root, lambda: app.plan_keys), 10)  # the event loop kept turning
            self.assertEqual(list(app.plan_box["values"]), ["SyntheticPlan"])
            self.assertEqual(app.machine_box["values"], ("", "SYNTHETIC_PROTON"))
            self.assertFalse(any(w.instate(["disabled"]) for w in app.controls))
            self.assertEqual((app.notes.get(), read), ("Choose a plan to convert.", []))  # no plan read yet

            app.plan.set("SyntheticPlan")
            app.show_plan()
            self.assertEqual(app.notes.get(), "Reading plan SyntheticPlan ...")
            self.assertTrue(app.convert_button.instate(["disabled"]))
            self.assertGreater(self.pump(root, lambda: app.shown), 10)
            self.assertEqual(([r["beam_set"] for r in app.shown], app.machine.get()),
                             (["SyntheticBeamSet"], "SYNTHETIC_PROTON"))
            self.assertFalse(any(w.instate(["disabled"]) for w in app.controls))
            app.plan.set("")
            app.show_plan()
            app.plan.set("SyntheticPlan")
            app.show_plan()  # read once: shown at once from the cache
            self.assertEqual((len(app.shown), read), (1, ["SyntheticPlan"]))

        def failing_rows(*args):
            raise RuntimeError("no beam sets")

        dialogs = []
        app.messagebox = SimpleNamespace(showerror=lambda title, message, **kw: dialogs.append(message))
        app.rows.clear()
        with patch.object(M, "plan_rows", failing_rows), patch("sys.stderr"):
            app.show_plan()
            self.pump(root, lambda: dialogs)
        self.assertEqual(dialogs, ["Could not read plan SyntheticPlan:\nno beam sets"])
        self.assertTrue(app.convert_button.instate(["disabled"]))
        self.assertFalse(app.plan_box.instate(["disabled"]))  # another plan can be chosen

        def failing_plans(patient, machine_db):
            raise RuntimeError("no MachineDB")

        with patch.object(M, "patient_plans", failing_plans), patch("sys.stderr"):
            app.refresh()
            self.pump(root, lambda: len(dialogs) == 2)
        self.assertEqual(dialogs[1], "Could not read the patient's plans:\nno MachineDB")
        self.assertTrue(app.plan_box.instate(["disabled"]) and app.convert_button.instate(["disabled"]))


    def test_unreachable_client_drive_stops_before_anything_is_made(self):
        root = tk_root(self)
        self.addCleanup(root.destroy)
        session = Session.synthetic()
        app = M.App(root, *(session.current[k] for k in ("Patient", "MachineDB", "PatientDB", "ClinicDB")))
        self.pump(root, lambda: app.plan_keys)
        app.plan.set("SyntheticPlan")
        app.show_plan()
        self.pump(root, lambda: app.shown)
        app.ct_target.set("Synthetic")  # a conversion table chosen: the CT would be copied
        dialogs = []
        app.messagebox = SimpleNamespace(showerror=lambda title, message, **kw: dialogs.append(("error", message)),
                                         askokcancel=lambda title, message, **kw: dialogs.append(("ask", message)))
        drive = os.path.join(tempfile.gettempdir(), "no such client drive")
        with patch.object(M, "CT_EXPORT_ROOT", os.path.join(drive, "RS CT backup")), \
                patch.object(M, "run_copies") as run:
            app.copy()
            self.assertEqual([kind for kind, _ in dialogs], ["error"])  # no confirmation asked
            self.assertIn("cannot reach %s" % drive, dialogs[0][1])
            app.compute_dose.set(False)  # without the dose the CT is not copied: the drive is not needed
            app.copy()
            self.assertEqual([kind for kind, _ in dialogs], ["error", "ask"])
            app.compute_dose.set(True)
        with patch.object(M, "CT_EXPORT_ROOT", os.path.join(tempfile.gettempdir(), "no RS CT backup yet")), \
                patch.object(M, "run_copies") as run:
            app.copy()  # a missing folder on a reachable drive is made by the copy: the run is offered
        self.assertEqual([kind for kind, _ in dialogs], ["error", "ask", "ask"])
        run.assert_not_called()  # the confirmation was declined (askokcancel returned None)


    def test_a_failed_conversion_ends_the_script(self):
        root = tk_root(self)
        session = Session.synthetic()
        app = M.App(root, *(session.current[k] for k in ("Patient", "MachineDB", "PatientDB", "ClinicDB")))
        self.pump(root, lambda: app.plan_keys)
        app.machine_box.event_generate("<<ComboboxSelected>>")  # no plan shown yet: no IndexError
        app.ct_target.set("Synthetic")
        app.show_notes()
        app.ct_target.set("")
        app.plan.set("SyntheticPlan")
        app.show_plan()
        self.pump(root, lambda: app.shown)
        dialogs = []
        app.messagebox = SimpleNamespace(askokcancel=lambda title, message, **kw: True,
                                         showerror=lambda title, message, **kw: dialogs.append(message))
        failed = ([], [], ["SyntheticPlan -> SyntheticPlan_new: RuntimeError: refused"])
        with patch.object(M, "run_copies", return_value=failed):
            app.copy()
        self.assertIn("The script ends when you close this message.", dialogs[0])
        with self.assertRaises(tkinter.TclError):  # the window is gone: no retry in a patient left dirty
            root.winfo_exists()



if __name__ == "__main__":
    unittest.main()
