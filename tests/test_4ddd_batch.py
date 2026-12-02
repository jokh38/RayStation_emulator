"""Offline checks for scripts/rs_4ddd_batch.py (pure helpers, emulator spot edits, batch loop)."""
import copy
import csv
import datetime
import gc
import importlib.util
import math
import os
import re
import shutil
import tempfile
import threading
import time
import tkinter
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

import numpy as np

from rs_emulator import Session
from rs_emulator.tk_support import prepare_tk

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = {"NewPlanName": "4DDD", "Period": 4.0, "StartPhase": "random"}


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


def load_script(name="rs_4ddd_batch"):
    with Session.synthetic().activate():
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


B = load_script()
DESCRIBE_PATIENT = B.describe_patient  # the window tests patch it
M = load_script("rs_machine_override")  # the standalone override script


def original_bot_phases(layers, beam_mu, TR, start_phase, max_speed, DR_max_limit):
    """f_bot_computation of corpus/RS_scripts_ex/4DDD.py with the RS objects replaced by tuples."""
    beam_phase_layer = []
    for ippp, (layer_E, layer_linespacing, layer_weights) in enumerate(layers):
        if ippp > 0:
            phase_shift = (beam_phase_layer[ippp - 1][-1] + 2 * 10 / TR) % 10
        else:
            phase_shift = start_phase
        tmp_min_doserate = (beam_mu / layer_linespacing) * max_speed * min(layer_weights[1:len(layer_weights) + 1])
        Energy_ind = round((layer_E - 70) / 0.4)
        if tmp_min_doserate > DR_max_limit[Energy_ind]:
            layer_doserate = DR_max_limit[Energy_ind]
        elif tmp_min_doserate < 1.4:
            layer_doserate = 1.4
        else:
            layer_doserate = tmp_min_doserate
        bot_layer_acc = np.add.accumulate(np.round(beam_mu * np.array(layer_weights) / layer_doserate, 4))
        beam_phase_layer.append(np.floor(10 * (np.add(bot_layer_acc, phase_shift * TR / 10) % TR) / TR).astype(np.int32))
    return beam_phase_layer


class InputTests(unittest.TestCase):
    def write_csv(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8-sig") as handle:
            handle.write(text)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_first_column_ids_with_optional_header(self):
        self.assertEqual(B.read_patient_ids(self.write_csv("PatientID\nP1\n\n 00123 \nP3,note\n")),
                         ["P1", "00123", "P3"])
        self.assertEqual(B.read_patient_ids(self.write_csv("P1\r\nP2\r\n")), ["P1", "P2"])
        self.assertEqual(B.read_patient_ids(self.write_csv("Patient ID\nP1\n")), ["P1"])

    def test_empty_and_duplicate_lists_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "line 4: PatientID 'P1' already listed on line 2"):
            B.read_patient_ids(self.write_csv("PatientID\nP1\nP2\nP1\n"))
        with self.assertRaisesRegex(ValueError, "No patient IDs"):
            B.read_patient_ids(self.write_csv("PatientID\n\n"))

    def test_phase_names(self):
        self.assertEqual([B.phase_index_of(n) for n in ["00%", "10% Ex", "4D CT 30%", "90"]], [0, 1, 3, 9])
        self.assertEqual([B.phase_index_of(n) for n in ["0", "00-250430", "261110-0", "261110-10", "261110-90",
                                                         "261110-40-copied", "261110-40-copied 2", "50-250430-copied"]],
                         [0, 0, 0, 1, 9, 4, 4, 5])
        self.assertEqual(B.phase_group_problem(["261110-%d" % (10 * i) for i in range(10)]), "")
        for name in ["Phase A", "15%", "100%", "261110", "Treatment-261110", "261110-15"]:
            with self.assertRaises(ValueError):
                B.phase_index_of(name)
        self.assertEqual([B.parse_start_phase(s) for s in ["00", "90", "Random"]], [0, 9, None])


class PhaseSortingTests(unittest.TestCase):
    def test_matches_original_algorithm(self):
        rng = np.random.default_rng(7)
        dr_max = list(rng.uniform(5, 30, 400))
        for _ in range(50):
            layers = [(float(rng.uniform(70, 220)), float(rng.choice([0.3, 0.5, 0.7])),
                       list(rng.uniform(0.001, 0.05, int(rng.integers(3, 40))))) for _ in range(int(rng.integers(1, 8)))]
            args = (layers, float(rng.uniform(50, 500)), float(rng.choice([3.0, 4.0])), int(rng.integers(0, 10)),
                    2000.0, dr_max)
            for new, old in zip(B.phase_sort_beam(*args), original_bot_phases(*args)):
                np.testing.assert_array_equal(new, old)

    def test_hand_computed_layer(self):
        # rate clipped to 20 MU/s -> 0.5 s per spot; period 4 s -> 0.4 s per phase
        phases = B.phase_sort_beam([(150, 0.5, [0.1] * 4)], 100.0, 4.0, 2, 2000.0, [20.0] * 400)
        np.testing.assert_array_equal(phases[0], [3, 4, 5, 7])  # 0.8 s offset + 0.5, 1.0, 1.5, 2.0 s

    def test_spot_selection(self):
        self.assertEqual(B.spots_to_remove([1, 1, 2, 2, 2, 3], 2), [1, 5])  # line start kept
        self.assertEqual(B.spots_to_remove([2, 1, 2, 2, 3, 3], 2), [1, 4, 5])
        self.assertIsNone(B.spots_to_remove([0, 2, 2, 3], 2))

    def test_line_start_correction(self):
        p = [{'x': 0.0, 'y': 0.0}, {'x': 1.5, 'y': 0.0}, {'x': 2.0, 'y': 0.0}]
        fixed, changed = B.fix_line_start(p)
        self.assertTrue(changed)
        self.assertEqual(fixed[0], {'x': 1.0, 'y': 0.0})
        _, changed = B.fix_line_start([{'x': 0.0, 'y': 0.0}, {'x': 0.5, 'y': 0.0}, {'x': 1.0, 'y': 0.0}])
        self.assertFalse(changed)


def reread_removal(beam_set, spot_phases, phase):
    """Spot removal of the batch before 2026-11-26, as the clinical 4DDD.py: each layer read again after RemoveSpots."""
    for beam, beam_phases in zip(beam_set.Beams, spot_phases):
        for k in range(len(beam_phases) - 1, -1, -1):
            layer = beam.Segments[k]
            remove = B.spots_to_remove(beam_phases[k], phase)
            if remove is None:
                layer.RemoveEnergyLayer()
                continue
            layer.Spots.RemoveSpots(Indices=remove)
            positions, changed = B.fix_line_start([{'x': p.x, 'y': p.y} for p in layer.Spots.Positions])
            if changed:
                layer.Spots.Positions = positions


def spot_table(beam_set):
    return [[(round(p.x, 9), round(p.y, 9)) for p in s.Spots.Positions] + list(s.Spots.Weights)
            for s in beam_set.Beams[0].Segments]


class EmulatorSpotEditTests(unittest.TestCase):
    def test_every_spot_is_kept_in_exactly_one_phase(self):
        n = 24
        # an imported plan's layers (line spacing 0.5): layers made by CreatePBSIonSegment get spacing 0, which
        # phase sorting refuses, as in RayStation
        layers = [{"energy": e, "positions": [[0.5 * i, 0.0] for i in range(n)],
                   "weights": [0.0] + [0.01] * (n - 1), "spacing": 0.5} for e in (150, 140)]
        session = Session.from_dict({"layers": layers})
        with session.activate():
            spot_phases, beams, _ = B.sort_spots(session.current["BeamSet"], 4.0, 0)
        positions = [[layer[3] for layer in layers] for _, _, layers in beams]
        self.assertEqual(positions[0][0][:2], [{'x': 0.0, 'y': 0.0}, {'x': 0.5, 'y': 0.0}])
        kept = []
        for phase in range(B.N_PHASES):
            session = Session.from_dict({"layers": layers})  # the full beam for every phase
            with session.activate():
                beam = session.current["BeamSet"].Beams[0]
                expected = []
                for layer_phases in spot_phases[0]:
                    remove = B.spots_to_remove(layer_phases, phase)
                    if remove is not None:
                        expected.append(len(layer_phases) - len(remove))
                with patch.object(B, "fix_line_start", side_effect=lambda p: (p, False)):
                    B.keep_phase_spots(session.current["BeamSet"], spot_phases, phase, positions)
                self.assertEqual(sorted(len(s.Spots.Positions) for s in beam.Segments), sorted(expected))
                kept.append(sum(int(np.sum(lp == phase)) for lp in spot_phases[0]))
        self.assertEqual(sum(kept), 2 * n)


    def test_spot_removal_matches_reading_the_spots_after_removal(self):
        """keep_phase_spots takes the kept positions from the source read once (sort_spots); the clinical 4DDD.py
        read every layer again after RemoveSpots. Both must leave the same spots, with the line starts moved."""
        n = 40
        layers = [{"energy": e, "positions": [[0.5 * (i % 10), 0.5 * (i // 10)] for i in range(n)],
                   "weights": [0.0] + [0.02] * (n - 1), "spacing": 0.5} for e in (150, 140, 130)]

        session = Session.from_dict({"layers": layers})
        with session.activate():
            spot_phases, beams, _ = B.sort_spots(session.current["BeamSet"], 4.0, 3)
        positions = [[layer[3] for layer in layers] for _, _, layers in beams]
        n_fixed = 0
        for phase in range(B.N_PHASES):
            results = []
            for edit in (lambda bs, phase=phase: reread_removal(bs, spot_phases, phase),
                         lambda bs, phase=phase: B.keep_phase_spots(bs, spot_phases, phase, positions)):
                session = Session.from_dict({"layers": layers})
                with session.activate():
                    counts = edit(session.current["BeamSet"])
                    results.append(spot_table(session.current["BeamSet"]))
            n_fixed += counts[1]
            self.assertEqual(results[0], results[1], "phase %d" % phase)
        self.assertGreater(n_fixed, 10)  # the comparison covers moved line starts

    def test_spot_removal_on_a_rebuilt_copy_uses_the_copy_positions(self):
        """With a MachineOverride the phase plans hold rebuilt layers whose spots adjust_line_segments moved, so
        the source positions sort_spots read do not match them (the 2026-11-26 run stopped there): spot removal
        reads the copy once and must leave what reading every layer after RemoveSpots leaves."""
        n = 40
        source = [{"energy": e, "positions": [[0.5 * (i % 10), 0.5 * (i // 10)] for i in range(n)],
                   "weights": [0.0] + [0.02] * (n - 1), "spacing": 0.5} for e in (150, 140, 130)]
        rebuilt = [dict(layer, positions=[list(p) for p in B.adjust_line_segments(
            [tuple(p) for p in layer["positions"]], 0.25)]) for layer in source]
        self.assertNotEqual(rebuilt[0]["positions"][-1], source[0]["positions"][-1])
        session = Session.from_dict({"layers": source})
        with session.activate():
            spot_phases, beams, _ = B.sort_spots(session.current["BeamSet"], 4.0, 3)
        source_positions = [[layer[3] for layer in layers] for _, _, layers in beams]
        logged = []
        run = SimpleNamespace(set_detail=lambda text: None, log=logged.append)
        refused = 0
        for phase in range(B.N_PHASES):
            exam = "%02d-250430" % (10 * phase)
            results = []
            for positions in ("reread", None):
                session = Session.from_dict({"layers": rebuilt})
                with session.activate():
                    beam_set = session.current["BeamSet"]
                    if positions == "reread":
                        reread_removal(beam_set, spot_phases, phase)
                    else:
                        B.keep_spots_all_phases([SimpleNamespace(BeamSets=[beam_set])], [exam], spot_phases, None, run)
                    results.append(spot_table(beam_set))
            self.assertEqual(results[0], results[1], "phase %d" % phase)
            session = Session.from_dict({"layers": rebuilt})
            with session.activate():  # the source positions, as in the 2026-11-26 run
                try:
                    B.keep_phase_spots(session.current["BeamSet"], spot_phases, phase, source_positions)
                except RuntimeError as error:
                    self.assertIn("not the source's in order", str(error))
                    refused += 1
        fixed = re.findall(r"(\d+) line starts corrected", "\n".join(logged))
        self.assertEqual(len(fixed), B.N_PHASES)
        self.assertGreater(sum(map(int, fixed)), 10)  # the comparison covers moved line starts
        self.assertGreater(refused, 0)

    def test_a_layer_read_back_in_another_order_is_not_written(self):
        class Spots:
            Positions: ClassVar[list] = [SimpleNamespace(x=9.0, y=0.0), SimpleNamespace(x=1.5, y=0.0), SimpleNamespace(x=2.0, y=0.0)]

            def RemoveSpots(self, Indices):
                pass
        layer = SimpleNamespace(Spots=Spots())
        beam_set = SimpleNamespace(Beams=[SimpleNamespace(Name="B1", Segments=[layer])])
        source = [[[{'x': 0.0, 'y': 0.0}, {'x': 1.0, 'y': 0.0}, {'x': 1.5, 'y': 0.0}, {'x': 2.0, 'y': 0.0}]]]
        with self.assertRaisesRegex(RuntimeError, "beam B1 layer 1: the spots left by RemoveSpots are not the source"):
            B.keep_phase_spots(beam_set, [[[2, 1, 2, 2]]], 2, source)
        self.assertEqual(layer.Spots.Positions[0].x, 9.0)


class PhaseCheckTests(unittest.TestCase):
    def test_empty_beams_split_layers_unmoved_starts_and_low_segments(self):
        line = [{'x': 0.5 * i, 'y': 0.0} for i in range(12)]
        weights = [0.0, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01, 0.01, 0.001, 0.01, 0.01, 0.01]
        diagonal = [{'x': 0.0, 'y': 0.0}, {'x': 0.0, 'y': 1.0}, {'x': 0.5, 'y': 1.5}, {'x': 1.0, 'y': 2.0},
                    {'x': 1.5, 'y': 2.5}]
        beams = [("B1", 1.0, [(150, 0.5, weights, line), (140, 0.5, [0.0] + [0.01] * 4, diagonal)]),
                 ("B2", 1.0, [(130, 0.5, [0.0, 0.01, 0.01, 0.01], line[:4])])]
        spot_phases = [[np.array([0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0]), np.array([5, 5, 1, 1, 1])],
                       [np.array([0, 0, 0, 0])]]
        empty, lines = B.check_phases(beams, spot_phases, 2000.0, ["00-250430", "10-250430"])
        self.assertEqual(empty, ["10-250430: B2"])  # its only layer has no spot in phase 10
        # phase 00: the layer delivers phase 0 twice (longer than a period): its spots 3 and 8 are joined by one
        # 2.5 cm segment carrying 0.001 MU; phase 10: the start of the diagonal layer cannot be moved along x or y
        self.assertEqual(lines, [("phase 00-250430: 1 layers split, 0 line starts not moved, lowest 4.00e-04 MU/cm "
                                  "(beam B1 layer 1) below 7.00e-04"),
                                 "phase 10-250430: 0 layers split, 1 line starts not moved",
                                 ("source lowest 2.00e-03 MU/cm (beam B1 layer 1), limit 7.00e-04 (1.4 MU/s at "
                                  "2000 cm/s)")])
        self.assertEqual(B.check_phases(beams[1:], spot_phases[1:], 2000.0, ["00-250430"]), ([], []))

    def test_an_empty_beam_fails_the_patient_before_any_plan_is_made(self):
        case = SimpleNamespace(CaseName="C1", TreatmentPlans=[])
        job = dict(DEFAULTS, PatientID="P1", CaseName="C1", PlanName="1st-lung", BeamSetName="BS",
                   ExamGroupName="4DCT", NewPlanName="1st-lung-261126", StartPhase="00")
        beams = [("B1", 1.0, [(150, 0.5, [0.0, 0.01, 0.01, 0.01], [{'x': 0.5 * i, 'y': 0.0} for i in range(4)])])]
        fakes = {"load_patient": lambda job: (None, case, None, SOURCE_SET, ["00", "10"]),
                 "dir_group": lambda *a: "4DD_HDR",
                 "sort_spots": lambda *a: ([[np.array([0, 0, 0, 0])]], beams, 2000.0),
                 "create_phase_plans": lambda *a: self.fail("a phase plan was made")}
        with tempfile.TemporaryDirectory() as out, Session.synthetic().activate(), patch.multiple(B, **fakes):
            run = B.Run(out, 1, False)
            with self.assertRaisesRegex(ValueError, "no layer left in phase 10: B1"):
                B.process_patient(job, 0, run, False)


G1 = ["%02d-250430" % (10 * i) for i in range(10)]
G2 = ["%02d-250520" % (10 * i) for i in range(10)]


def bs(name, exam, frame, beams=1):
    return {"name": name, "exam": exam, "frame_of_reference": frame, "machine": "M",
            "technique": "LineScanning", "beams": beams}


INFO = {"SearchKey": "P1", "PatientID": "P1", "PatientName": "Doe^Jane", "Database": "primary", "error": "", "cases": [
    {"name": "C1",
     "plans": [{"name": "Plan A", "beam_sets": [bs("BS1", "Treatment-250430", "FOR-1", 2)]},
               {"name": "Plan B", "beam_sets": [bs("BS2", "50-250430", "FOR-1"), bs("BS3", "FB", "FOR-FB")]},
               {"name": "Plan C", "beam_sets": [bs("BS4", "FB-250430", "FOR-1")]},
               {"name": "Plan D", "beam_sets": [bs("BS5", "Treatment-250520", "FOR-2")]},
               {"name": "Plan E", "beam_sets": [bs("BS6", "Treatment-250430", "FOR-1"),
                                                bs("BS7", "Treatment-250520", "FOR-2")]}],
     "groups": [{"name": "Breath hold", "exams": ["BH1", "BH2"], "frames_of_reference": ["FOR-1"]},
                {"name": "4DCT 250430", "exams": G1, "frames_of_reference": ["FOR-1"]},
                {"name": "4DCT 250520", "exams": G2, "frames_of_reference": ["FOR-2"]}]},
    {"name": "C2", "plans": [{"name": "Plan F", "beam_sets": [bs("BS8", "CT", "FOR-E")]}],
     "groups": [{"name": "Breath hold", "exams": ["BH1"], "frames_of_reference": ["FOR-E"]}]},
    {"name": "C3", "plans": [{"name": "Plan G", "beam_sets": [bs("BS9", "FB", "FOR-FB")]}],
     "groups": [{"name": "4DCT 250430", "exams": G1, "frames_of_reference": ["FOR-1"]}]}]}


class PrepTests(unittest.TestCase):
    def test_defaults_pick_first_valid_4dct_and_a_plan_using_it(self):
        sel = B.complete_selection(INFO, {})
        self.assertEqual(sel, {"CaseName": "C1", "PlanName": "Plan A", "BeamSetName": "BS1",
                               "ExamGroupName": "4DCT 250430", "MachineOverride": "", "CTTable": ""})
        self.assertEqual((B.selection_problem(INFO, sel), B.selection_warning(INFO, sel)), ("", ""))
        row = B.completed_row(INFO, sel)
        self.assertEqual((row["PlanningExam"], row["PhaseExams"].split(";")[3]), ("Treatment-250430", "30-250430"))

    def test_offered_groups_plans_and_beam_sets(self):
        sel = B.apply_choice(INFO, B.complete_selection(INFO, {}), "PlanName", "Plan B")
        self.assertEqual(B.selection_options(INFO, sel),
                         {"CaseName": ["C1", "C2", "C3"], "ExamGroupName": ["4DCT 250430", "4DCT 250520"],
                          "PlanName": ["Plan A", "Plan B", "Plan C", "Plan D", "Plan E"],
                          "BeamSetName": ["BS2", "BS3"], "MachineOverride": [""], "CTTable": [""]})
        self.assertEqual((sel["BeamSetName"], B.completed_row(INFO, sel)["PlanningExam"]), ("BS2", "50-250430"))

    def test_plan_sets_its_4dct_and_4dct_picks_a_plan(self):
        start = B.complete_selection(INFO, {})
        by_plan = B.apply_choice(INFO, start, "PlanName", "Plan D")
        self.assertEqual((by_plan["ExamGroupName"], by_plan["BeamSetName"]), ("4DCT 250520", "BS5"))
        by_group = B.apply_choice(INFO, start, "ExamGroupName", "4DCT 250520")
        self.assertEqual((by_group["PlanName"], by_group["BeamSetName"]), ("Plan D", "BS5"))
        both = B.apply_choice(INFO, start, "PlanName", "Plan E")      # uses both 4DCTs: current one kept
        self.assertEqual((both["ExamGroupName"], both["BeamSetName"]), ("4DCT 250430", "BS6"))
        switched = B.apply_choice(INFO, both, "ExamGroupName", "4DCT 250520")  # plan kept, beam set follows
        self.assertEqual((switched["PlanName"], switched["BeamSetName"]), ("Plan E", "BS7"))
        unlinked = B.complete_selection(INFO, {"CaseName": "C1", "ExamGroupName": "4DCT 250520", "PlanName": "Plan B"})
        self.assertEqual(unlinked["ExamGroupName"], "4DCT 250520")  # kept, with a warning
        self.assertEqual(B.selection_warning(INFO, unlinked),
                         "no rule links beam set BS2 to 4DCT group 4DCT 250520; check it")
        relinked = B.apply_choice(INFO, by_plan, "PlanName", "Plan B")  # the new plan takes the group it uses
        self.assertEqual((relinked["ExamGroupName"], B.selection_warning(INFO, relinked)), ("4DCT 250430", ""))
        manual = B.apply_choice(INFO, B.apply_choice(INFO, start, "PlanName", "Plan C"), "ExamGroupName", "4DCT 250520")
        self.assertEqual((manual["PlanName"], manual["ExamGroupName"]), ("Plan D", "4DCT 250520"))

    def test_rules_slot(self):
        group = INFO["cases"][0]["groups"][1]
        self.assertTrue(B.rule_name_patterns(bs("x", "treatment-250430", None), group))
        self.assertFalse(B.rule_name_patterns(bs("x", "Treatment-250520", None), group))
        self.assertFalse(B.rule_name_patterns(bs("x", "Treatment-250430", None),
                                              dict(group, exams=G1[:9] + ["90-250431"])))
        plan_c = B.apply_choice(INFO, B.complete_selection(INFO, {}), "PlanName", "Plan C")
        self.assertEqual((plan_c["ExamGroupName"], B.selection_problem(INFO, plan_c)), ("4DCT 250430", ""))
        self.assertTrue(B.selection_warning(INFO, plan_c))
        with patch.object(B, "ASSOCIATION_RULES", B.ASSOCIATION_RULES + [B.rule_same_frame_of_reference]):
            self.assertEqual(B.selection_warning(INFO, plan_c), "")
        tagged = {"exams": ["261110-%d" % (10 * i) for i in range(10)]}  # planning CT Treatment-<tag>, phases <tag>-NN
        self.assertTrue(B.rule_name_patterns(bs("x", "Treatment-261110", None), tagged))
        self.assertFalse(B.rule_name_patterns(bs("x", "Treatment-261111", None), tagged))
        self.assertFalse(B.rule_name_patterns(bs("x", "Treatment-261110", None),
                                              {"exams": tagged["exams"][:9] + ["261111-90"]}))
        info = dict(INFO, cases=[{"name": "C1", "plans": [{"name": "1st-lung", "beam_sets": [
            bs("BS", "Treatment-261110", "FOR-9")]}], "groups": [
            {"name": "4D", "exams": [str(10 * i) for i in range(10)], "frames_of_reference": ["FOR-8"]},
            {"name": "4D-261110", "exams": tagged["exams"], "frames_of_reference": ["FOR-9"]}]}])
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["ExamGroupName"], B.selection_warning(info, sel)), ("4D-261110", ""))
        with patch.object(B, "NAME_RULES", [(r"^AIP_(?P<tag>\w+)$", r"^\d{2}_(?P<tag>\w+)$")]):
            self.assertTrue(B.rule_name_patterns(bs("x", "AIP_A", None), {"exams": ["00_A", "10_A"]}))

    def test_problems_are_reported(self):
        no_group = B.complete_selection(INFO, {"CaseName": "C2"})
        self.assertEqual(B.selection_options(INFO, no_group)["ExamGroupName"], [])
        self.assertEqual(B.selection_problem(INFO, no_group), "no 4DCT group with phases 00..90 in case C2")
        no_plan = B.apply_choice(INFO, B.complete_selection(INFO, {}), "CaseName", "C3")
        self.assertEqual((no_plan["ExamGroupName"], no_plan["PlanName"]), ("4DCT 250430", "Plan G"))
        self.assertEqual(B.selection_problem(INFO, no_plan), "")  # 4DCT is complementary: warn only
        self.assertEqual(B.selection_warning(INFO, no_plan),
                         "no rule links beam set BS9 to 4DCT group 4DCT 250430; check it")
        empty = dict(INFO, cases=[{"name": "C4", "plans": [], "groups": INFO["cases"][2]["groups"]}])
        self.assertEqual(B.selection_problem(empty, B.complete_selection(empty, {})), "no plan in case C4")
        failed = B.unavailable_info("P9", "ERROR: not found")
        self.assertEqual(B.selection_problem(failed, B.complete_selection(failed, {})), "ERROR: not found")

    def test_completed_csv_round_trip_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "completed.csv")
            sel = B.complete_selection(INFO, {})
            B.write_completed_csv(path, [B.completed_row(INFO, sel), B.completed_row(dict(INFO, PatientID="P2"), sel)])
            jobs = B.read_completed_csv(path)
            self.assertEqual(jobs[1], dict(sel, PatientID="P2"))
            with open(path, "a", encoding="utf-8") as f:
                f.write("P3,C1,,BS1,4DCT,,\n")
            with self.assertRaisesRegex(ValueError, "line 4: P3 has no PlanName"):
                B.read_completed_csv(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write("PatientID\nP1\n")
            with self.assertRaisesRegex(ValueError, "missing columns: CaseName"):
                B.read_completed_csv(path)
            with open(path, "w", encoding="utf-8") as f:  # written before MachineOverride existed
                f.write("PatientID,CaseName,PlanName,BeamSetName,ExamGroupName\nP1,C1,Plan A,BS1,4DCT 250430\n")
            self.assertEqual(B.read_completed_csv(path)[0]["MachineOverride"], "")

    def test_describe_emulator_patient(self):
        session = Session.synthetic()
        with session.activate():
            info = B.describe_patient("Synthetic Patient", session.current["Patient"])
        self.assertEqual((info["SearchKey"], info["PatientID"], info["PatientName"]),
                         ("Synthetic Patient", "SYNTHETIC-001", "Synthetic^Patient"))
        case = info["cases"][0]
        self.assertEqual(case["name"], "SyntheticCase")
        beam_set = case["plans"][0]["beam_sets"][0]
        self.assertEqual({k: beam_set[k] for k in ("name", "exam", "technique", "beams")},
                         {"name": "SyntheticBeamSet", "exam": "SyntheticCT", "technique": "LineScanning", "beams": 1})
        self.assertTrue(beam_set["frame_of_reference"])
        self.assertEqual(B.selection_problem(info, B.complete_selection(info, {})),
                         "no 4DCT group with phases 00..90 in case SyntheticCase")
        self.assertEqual((info["machines"], beam_set["machine"], beam_set["machine_problem"]),
                         (["SYNTHETIC_PROTON"], "SYNTHETIC_PROTON", ""))
        self.assertEqual((info["ct_systems"], case["ct"]["SyntheticCT"]), (["Synthetic"], ("Synthetic", "")))

    def test_plans_follow_the_ordinal_prefix(self):
        names = ["Boost", "2nd-Lung", "10th-Lung", "1st-Lung", "3rd-Lung", "Plan_4th-x", "QA"]
        info = dict(INFO, cases=[{"name": "C", "groups": [], "plans": [
            {"name": n, "beam_sets": [bs("BS-" + n, "CT", "F")]} for n in names]}])
        self.assertEqual(B.selection_options(info, B.complete_selection(info, {}))["PlanName"],
                         ["1st-Lung", "2nd-Lung", "3rd-Lung", "Plan_4th-x", "10th-Lung", "Boost", "QA"])
        self.assertEqual(B.complete_selection(info, {})["PlanName"], "1st-Lung")


class PlanRuleTests(unittest.TestCase):
    """Prep's common Plan name: only the plan named exactly so, ignoring case; none means not ready."""

    @staticmethod
    def info(*cases):
        group = INFO["cases"][0]["groups"][1]  # 4DCT 250430
        return dict(INFO, common={"plan": "1st-lung"}, cases=[
            {"name": c, "groups": [group], "plans": [{"name": n, "beam_sets": [bs("BS-" + n, "Treatment-250430", "F")]}
                                                     for n in names]} for c, names in cases])

    def test_only_the_exact_name_is_chosen(self):
        info = self.info(("C1", ["1st-lung-RF", "1st-lung-RF2", "1st-Lung-261125", "1st-lung_new", "2nd-lung",
                                 "1st-LUNG"]))
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["PlanName"], sel["BeamSetName"], sel["ExamGroupName"]),
                         ("1st-LUNG", "BS-1st-LUNG", "4DCT 250430"))
        self.assertEqual((B.selection_problem(info, sel), B.selection_warning(info, sel)), ("", ""))
        self.assertEqual(B.complete_selection(dict(info, common={"plan": "2nd-Lung"}), {})["PlanName"], "2nd-lung")
        self.assertEqual(B.complete_selection(dict(info, common={}), {})["PlanName"], "1st-lung-RF")  # no rule: as before

    def test_the_case_holding_the_plan_is_chosen(self):
        info = self.info(("C1", ["2nd-lung"]), ("C2", ["1st-lung-RF", "1st-Lung"]))
        self.assertEqual({k: B.complete_selection(info, {})[k] for k in ("CaseName", "PlanName")},
                         {"CaseName": "C2", "PlanName": "1st-Lung"})

    def test_no_such_plan_is_not_ready_until_one_is_chosen(self):
        info = self.info(("C1", ["1st-lung-RF", "2nd-lung"]))
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["PlanName"], "")
        self.assertEqual(B.selection_problem(info, sel), "no plan named 1st-lung in case C1: choose a plan")
        self.assertEqual(B.selection_options(info, sel)["PlanName"], ["1st-lung-RF", "2nd-lung"])
        chosen = B.apply_choice(info, sel, "PlanName", "1st-lung-RF")
        self.assertEqual((chosen["PlanName"], chosen["ExamGroupName"], B.selection_problem(info, chosen)),
                         ("1st-lung-RF", "4DCT 250430", ""))

    def test_several_matches_warn(self):
        info = self.info(("C1", ["1st-lung"]), ("C2", ["1st-Lung"]))
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["CaseName"], "C1")
        self.assertEqual(B.selection_warning(info, sel), "2 plans match the plan names (C1/1st-lung, C2/1st-Lung); "
                                                         "check the plan")

    def test_default_plan_names_take_a_later_course(self):
        info = dict(self.info(("C1", ["2nd-Lung", "3rd-lung-RF"])), common={"plan": B.DEFAULT_PLAN_NAME})
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["CaseName"], sel["PlanName"]), ("C1", "2nd-Lung"))

    def test_plan_name_filter_matches_the_whole_name(self):
        pattern = re.compile(B.plan_name_filter("1st-Lung")["Name"])  # RayStation: regex, as in the emulator
        names = ["1st-Lung-261125", "1st-Lung-261125_00-250430", "1st-Lung_new", "1st-Lung"]
        self.assertEqual([n for n in names if pattern.search(n)], ["1st-Lung"])

    def test_licensed_waits_for_a_free_license(self):
        busy = RuntimeError("Failed to check out required license(s): No licenses available; feature rayAdaptive")
        results = [busy, busy, "plan"]

        def call():
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        details = []
        with patch.object(B.time, "sleep") as sleep:
            self.assertEqual(B.licensed(call, details.append), "plan")
            self.assertEqual((len(details), sleep.call_count), (2, 2))
            results[:] = [busy] * 5
            with patch.object(B, "LICENSE_WAIT", 120.0), self.assertRaisesRegex(RuntimeError, "No licenses"):
                B.licensed(call, details.append)  # given up after 120 s: tried at 0, 60 and 120 s
            self.assertEqual(len(results), 2)
            results[:] = [ValueError("other")]
            with self.assertRaisesRegex(ValueError, "other"):  # any other error at once
                B.licensed(call, details.append)
            self.assertEqual(sleep.call_count, 4)

    def test_several_names_are_tried_in_order(self):
        info = dict(self.info(("C1", ["1st-lung-RF", "2nd-lung"]), ("C2", ["1st-LUNG", "1st-lung-RF2"])),
                    common={"plan": " 1st-lung , 1st-lung-RF,,"})
        self.assertEqual(B.plan_names(info["common"]["plan"]), ["1st-lung", "1st-lung-RF"])
        sel = B.complete_selection(info, {})  # the first name wins over the case order
        self.assertEqual((sel["CaseName"], sel["PlanName"]), ("C2", "1st-LUNG"))
        in_c1 = B.apply_choice(info, sel, "CaseName", "C1")  # C1 has no 1st-lung: the next name
        self.assertEqual((in_c1["PlanName"], B.selection_problem(info, in_c1), B.selection_warning(info, in_c1)),
                         ("1st-lung-RF", "", ""))
        none = dict(info, common={"plan": "3rd-lung, 3rd-lung-RF"})
        self.assertEqual(B.selection_problem(none, B.complete_selection(none, {})),
                         "no plan named 3rd-lung or 3rd-lung-RF in case C1: choose a plan")

    def test_common_machine_and_table_are_proposed_for_old_items_only(self):
        info = machine_info("deprecated version", machines=("G1", "G1_LS", "G2"))
        self.assertEqual(B.complete_selection(info, {})["MachineOverride"], "G1_LS")  # DEFAULT_MACHINES
        self.assertEqual(B.complete_selection(dict(info, common={"machines": {"G1": "G1"}}), {})["MachineOverride"],
                         "G1")
        current = machine_info("", machines=("G1", "G1_LS", "G2"))
        self.assertEqual(B.complete_selection(current, {})["MachineOverride"], "")
        info, _ = ct_info(ct_info([])[1][:2], systems=("CT 2019", "OCT3"))
        self.assertEqual(B.complete_selection(info, {})["CTTable"], "OCT3")  # DEFAULT_CT_TABLE
        self.assertEqual(B.complete_selection(dict(info, common={"ct_table": "CT 2019"}), {})["CTTable"], "CT 2019")

    def test_plan_info_csv_round_trip(self):
        session = Session.synthetic()
        with session.activate():
            read = B.describe_patient("Synthetic Patient", session.current["Patient"])
        case = read["cases"][0]
        case["plans"][0]["beam_sets"][0].update(frame_of_reference=None, feasibility={"G1_LS": "Beam '1' is, \"x\""},
                                                rebuild_problems={"G1_LS": ["a; b"], "G2": []})
        case["groups"].append({"name": "4DCT", "exams": ["00, a", "10"], "frames_of_reference": ["F"],
                               "time": "2025-04-30T08:30:00"})
        case["plans"][0]["beam_sets"][0]["exam_time"] = "2025-04-30T09:00:00"
        case["ct"]["00, a"] = ("OCT3", "deprecated version")
        infos = [read, B.unavailable_info("P9", "ERROR: matches 0 patients"), dict(read, SearchKey="홍길동", cases=[])]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ids_plan_info.csv")
            B.write_plan_info(path, [dict(i, common={"plan": "x"}) for i in infos])  # the common choices are not data
            self.assertEqual(B.read_plan_info(path), infos)
            with open(path, newline="", encoding="utf-8-sig") as f:
                states = [r["MachineState"] for r in csv.DictReader(f) if r["Record"] == "beam_set"]
            self.assertEqual(states, ["newest version, usable"])  # the synthetic machine is current
            with open(path, "a", encoding="utf-8") as f:
                f.write("beam_set,P1,P1" + "," * 21 + "\n")
            with open(path, encoding="utf-8") as f:
                last_line = sum(1 for _ in f)
            with self.assertRaisesRegex(ValueError, "line %d" % last_line):
                B.read_plan_info(path)
            B.write_completed_csv(path, [])
            with self.assertRaisesRegex(ValueError, "not a plan info CSV"):
                B.read_plan_info(path)


class DateSelectionTests(unittest.TestCase):
    """Prep chooses the 4DCT group by acquisition date, as scripts/rs_4ddd_start_phases.py does."""

    @staticmethod
    def info(plan_exam, plan_time, times):
        """One case: plan P (planning CT plan_exam acquired at plan_time) and the groups 4DCT A (phases of
        250430), B (250520) and C (250610), acquired at times."""
        exams = {"4DCT A": G1, "4DCT B": G2, "4DCT C": ["%02d-250610" % (10 * i) for i in range(10)]}
        return dict(INFO, cases=[{"name": "C1", "plans": [{"name": "P", "beam_sets": [
            dict(bs("BS", plan_exam, "FOR-1"), exam_time=plan_time)]}], "groups": [
            {"name": name, "exams": exams[name], "frames_of_reference": ["FOR-1"], "time": time}
            for name, time in zip(exams, times)]}])

    def test_the_copies_are_the_start_phase_script_s(self):
        import inspect
        script = load_script("rs_4ddd_start_phases")
        for name in ("exam_time", "closest_group"):
            self.assertEqual(inspect.getsource(getattr(B, name)), inspect.getsource(getattr(script, name)), name)

    def test_the_group_of_the_planning_ct_date(self):
        info = self.info("TREATMENT", "2025-05-20T09:00:00",
                         ["2025-04-30T08:00:00", "2025-05-20T08:30:00", "2025-05-20T07:00:00"])
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["ExamGroupName"], "4DCT B")  # same date, nearest time
        self.assertEqual(B.selection_warning(info, sel), "")  # rule_same_date links them
        sel = B.apply_choice(info, sel, "ExamGroupName", "4DCT A")
        self.assertEqual(B.selection_warning(info, sel), "no rule links beam set BS to 4DCT group 4DCT A; check it; "
                         "4DCT group 4DCT A was acquired 20 days from planning CT TREATMENT; check it")

    def test_the_date_comes_before_the_name_rules(self):
        info = self.info("Treatment-250430", "2025-05-20T09:00:00", ["2025-04-30T08:00:00", "2025-05-20T08:30:00", ""])
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["ExamGroupName"], "4DCT B")  # NAME_RULES link 4DCT A; the date says B
        info = self.info("Treatment-250430", "2025-06-01T09:00:00", ["2025-04-30T08:00:00", "2025-05-20T08:30:00", ""])
        self.assertEqual(B.complete_selection(info, {})["ExamGroupName"], "4DCT A")  # no date matches: the rule

    def test_no_date_match_takes_the_nearest_with_a_warning(self):
        info = self.info("TREATMENT", "2025-06-12T09:00:00", ["2025-04-30T08:00:00", "", "2025-06-10T08:00:00"])
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["ExamGroupName"], "4DCT C")
        self.assertIn("4DCT group 4DCT C was acquired 2 days from planning CT TREATMENT; check it",
                      B.selection_warning(info, sel))

    def test_without_times_the_rules_decide_as_before(self):
        info = self.info("TREATMENT", "", ["", "", ""])
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["ExamGroupName"], "4DCT A")  # the first group
        self.assertEqual(B.selection_warning(info, sel), "no rule links beam set BS to 4DCT group 4DCT A; check it")

    def test_prep_reads_each_examination_once(self):
        import json
        config = json.loads((ROOT / "fixtures" / "observed" / "g1_ls_4dct.json").read_text(encoding="utf-8"))
        config.update(examination_datetime="2025-04-30 09:00:00")
        config["four_dct"]["datetime"] = "2025-04-30 08:30:00"
        session = Session.from_dict(config)
        calls = []
        with session.activate():
            exams = session.current["Case"].Examinations
            for exam in exams:
                original = exam.GetExaminationDateTime
                object.__setattr__(exam, "GetExaminationDateTime",
                                   lambda original=original, name=exam.Name: calls.append(name) or original())
            info = B.describe_patient("P", session.current["Patient"])
        case = info["cases"][0]
        self.assertEqual(case["plans"][0]["beam_sets"][0]["exam_time"], "2025-04-30T09:00:00")
        self.assertEqual(case["groups"][0]["time"], "2025-04-30T08:30:00")
        self.assertEqual(sorted(calls), ["00-250430", "Treatment-250430"])  # the planning CT and the first phase
        self.assertEqual(B.complete_selection(info, {})["ExamGroupName"], "4DCT 250430")


class UnusableBeamSetTests(unittest.TestCase):
    """A wobbling beam set (no spots), one without a machine, or one that fails to read must not make the
    patient's other plans unavailable in Prep."""

    @staticmethod
    def beam_set(name, technique="LineScanning", reference="G2", spots=True, exam="Treatment-250430"):
        segment = SimpleNamespace(Spots=SimpleNamespace(SpotGridSpacing=0.4, Weights=[1.0]) if spots else None,
                                  LeafPositions=None)
        return SimpleNamespace(DicomPlanLabel=name, DeliveryTechnique=technique, Beams=[SimpleNamespace(
            Name="1", Segments=[segment], Blocks=[], SnoutId="Slide_out", RangeShifterId=None)],
            MachineReference=SimpleNamespace(MachineName=reference, CommissioningTime=None) if reference else None,
            GetPlanningExamination=lambda: SimpleNamespace(Name=exam))

    def test_each_beam_set_is_read_on_its_own(self):
        def broken():
            raise KeyError("Segments")
        failing = self.beam_set("QA")
        failing.GetPlanningExamination = broken
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: SimpleNamespace(CommissionTime=None))
        frames = {"Treatment-250430": "FOR-1"}
        read = [B.read_beam_set(bs, frames, db, ["G1", "G2"]) for bs in (
            self.beam_set("1st-lung"), self.beam_set("Wob", "Wobbling", "G1", spots=False),
            self.beam_set("Imported", reference=None), failing)]
        self.assertEqual([b["unusable"] for b in read[:3]], [
            "", "Wobbling delivery has no spots; 4DDD needs a scanned beam set",
            "no treatment machine (MachineReference is empty)"])
        self.assertTrue(read[3]["unusable"].startswith("ERROR reading this beam set: KeyError"))
        self.assertEqual((read[1]["machine"], read[1]["exam"], read[3]["name"]), ("G1", "Treatment-250430", "QA"))
        self.assertEqual([B.machine_text(b) for b in read[:2]], ["G2 (newest version, usable)", "G1 (not usable)"])

    def test_prep_shows_the_reason_and_keeps_the_other_plans(self):
        group = INFO["cases"][0]["groups"][1]
        wobbling = B.unusable_beam_set("Wob", "Wobbling delivery has no spots; 4DDD needs a scanned beam set",
                                       "Treatment-250430", "FOR-1", "G1", "Wobbling", 1)
        info = dict(INFO, common={"plan": "1st-lung"}, cases=[{"name": "C1", "groups": [group], "plans": [
            {"name": "Old wobbling", "beam_sets": [wobbling]},
            {"name": "1st-Lung", "beam_sets": [bs("BS-1", "Treatment-250430", "FOR-1")]}]}])
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["PlanName"], B.selection_problem(info, sel)), ("1st-Lung", ""))
        wob = B.apply_choice(info, sel, "PlanName", "Old wobbling")
        self.assertEqual(B.selection_problem(info, wob),
                         "beam set Wob: Wobbling delivery has no spots; 4DDD needs a scanned beam set")

    def test_plan_info_keeps_the_reason_and_reads_older_files(self):
        session = Session.synthetic()
        with session.activate():
            info = B.describe_patient("P", session.current["Patient"])
        info["cases"][0]["plans"].append({"name": "Wob", "beam_sets": [B.unusable_beam_set(
            "Wob", "Wobbling delivery has no spots; 4DDD needs a scanned beam set", "SyntheticCT", None, "G1",
            "Wobbling", 2)]})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "plan_info.csv")
            B.write_plan_info(path, [info])
            self.assertEqual(B.read_plan_info(path), [info])
            with open(path, newline="", encoding="utf-8-sig") as f:  # as written before MachineState and Unusable
                rows = [{k: v for k, v in r.items() if k not in B.PLAN_INFO_LATER_COLUMNS} for r in csv.DictReader(f)]
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.DictWriter(f, fieldnames=[c for c in B.PLAN_INFO_COLUMNS
                                                       if c not in B.PLAN_INFO_LATER_COLUMNS])
                writer.writeheader()
                writer.writerows(rows)
            old = B.read_plan_info(path)
        self.assertEqual(old[0]["cases"][0]["plans"][-1]["beam_sets"][0]["unusable"], "")  # not known then
        self.assertEqual(old[0]["cases"][0]["plans"][0], info["cases"][0]["plans"][0])


def machine_info(problem, feasibility=None, machines=("G1", "G2")):
    beam_set = dict(bs("BS1", "Treatment-250430", "FOR-1"), machine="G1", machine_problem=problem,
                    feasibility=feasibility or {})
    case = {"name": "C1", "plans": [{"name": "1st-Lung", "beam_sets": [beam_set]},
                                    {"name": "2nd-Lung", "beam_sets": [bs("BS2", "Treatment-250430", "FOR-1")]}],
            "groups": INFO["cases"][0]["groups"]}
    return dict(INFO, cases=[case], machines=list(machines))


def ct_info(old_phases, systems=("CT 2019", "CT 2025")):
    """INFO whose 4DCT group "4DCT 250430" has old_phases on 'CT 2019' (deprecated version), the rest on
    'CT 2025'."""
    case = dict(INFO["cases"][0])
    group = next(g for g in case["groups"] if g["name"] == "4DCT 250430")
    case["ct"] = {e: ("CT 2019", "deprecated version") if e in old_phases else ("CT 2025", "") for e in group["exams"]}
    return dict(INFO, cases=[case] + INFO["cases"][1:], ct_systems=list(systems)), group["exams"]


class CtTableTests(unittest.TestCase):
    def test_old_phase_cts_propose_a_table_and_warn_without_one(self):
        info, exams = ct_info([])
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["CTTable"], B.ct_text(info, sel), B.selection_warning(info, sel)), ("", "current", ""))
        info, exams = ct_info(exams[:3])
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["CTTable"], "CT 2019")  # the same system, still commissioned
        self.assertEqual(B.ct_text(info, sel), "3 of 10 phases: CT 2019 (deprecated version)")
        self.assertEqual(B.selection_warning(info, sel), "")
        none = B.apply_choice(info, sel, "CTTable", "")
        self.assertIn("choose a CTTable to compute on copies", B.selection_warning(info, none))
        self.assertEqual(B.selection_problem(info, none), "")  # a warning, not a block
        self.assertEqual(B.apply_choice(info, none, "ExamGroupName", "4DCT 250520")["CTTable"], "")  # its default
        self.assertEqual(B.completed_row(info, sel)["CTTable"], "CT 2019")

    def test_completed_csv_carries_the_table(self):
        info, _ = ct_info(ct_info([])[1][:1])
        sel = B.complete_selection(info, {})
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "completed.csv")
            B.write_completed_csv(path, [B.completed_row(info, sel)])
            self.assertEqual(B.read_completed_csv(path)[0]["CTTable"], "CT 2019")


def registration(name, from_exam, to_exam):
    return SimpleNamespace(Name=name, FromExamination=SimpleNamespace(Name=from_exam),
                           ToExamination=SimpleNamespace(Name=to_exam))


class PhaseCtCopyTests(unittest.TestCase):
    def test_old_phase_cts_are_replaced_by_copies_in_phase_order(self):
        def exam(name, system, time):
            return SimpleNamespace(Name=name, EquipmentInfo=SimpleNamespace(ImagingSystemReference=SimpleNamespace(
                ImagingSystemName=system, CommissioningTime=time)))
        names = ["00%", "10%", "20%"]
        exams = {n: exam(n, "CT A", "old" if n != "10%" else "new") for n in names}
        case = SimpleNamespace(Examinations=exams)
        patient = SimpleNamespace(GetImagingSystemsNames=lambda: ["CT A"])
        dbs = {"MachineDB": SimpleNamespace(GetCtImagingSystemsNameAndCommissionTime=lambda: {"CT A": "new"}),
               "PatientDB": "PDB", "ClinicDB": "CDB"}
        copied = []

        def copy_examinations(patient, case, copies, patient_db, clinic_db):
            copied.append([(e.Name, table) for e, table in copies])
            return {e.Name: e.Name + "-copied" for e, _ in copies}
        with patch.multiple(B, get_current=dbs.get, copy_examinations=copy_examinations):
            self.assertEqual(B.copy_phase_cts(patient, case, names, "CT A"), ["00%-copied", "10%", "20%-copied"])
            self.assertEqual(copied, [[("00%", "CT A"), ("20%", "CT A")]])  # one call: one save
            with self.assertRaisesRegex(ValueError, "CTTable CT B is not a commissioned CT imaging system"):
                B.copy_phase_cts(patient, case, names, "CT B")

    def test_copied_phases_get_a_registration_group_of_their_own(self):
        case = SimpleNamespace(StructureRegistrations=[registration("4DD_HDR1", "Treatment", "00%"),
                                                       registration("4DD_HDR_copied1", "Treatment", "00%")])
        self.assertEqual(B.dir_group(case, "Treatment", ["00%"], False), "4DD_HDR")  # the original phases: reused
        self.assertEqual(B.dir_group(case, "Treatment", ["00%-copied"], True), "4DD_HDR_copied2")  # never another's
        made = []
        case.PatientModel = SimpleNamespace(CreateHybridDeformableRegistrationGroup=lambda **kw: made.append(
            kw["RegistrationGroupName"]))
        B.register_phases(case, "Treatment", ["00%-copied"], "4DD_HDR_copied2")
        B.register_phases(case, "Treatment", ["00%"])  # 4DD_HDR1 exists: reused
        self.assertEqual(made, ["4DD_HDR_copied2"])
        only_copied = SimpleNamespace(StructureRegistrations=[registration("4DD_HDR_copied1", "Treatment", "00%")],
                                      PatientModel=case.PatientModel)
        B.register_phases(only_copied, "Treatment", ["00%"])  # a copied group is no group of the originals
        self.assertEqual(made, ["4DD_HDR_copied2", "4DD_HDR"])

    def test_a_group_of_other_examinations_is_not_reused(self):
        # 2026-11-25: 4DD_HDR of an earlier run registered other examinations, and MapDose refused it
        phases = ["00", "10"]
        mine = [registration("4DD_HDR_2%d" % (i + 1), e, "Treatment") for i, e in enumerate(phases)]  # either order
        case = SimpleNamespace(StructureRegistrations=[registration("4DD_HDR1", "Treatment", "Treatment2-00"),
                                                       registration("4DD_HDR2", "Treatment", "Treatment2-10")])
        self.assertEqual(B.dir_group(case, "Treatment", phases, False), "4DD_HDR_2")
        case.StructureRegistrations += mine[:1]  # a group that misses a phase is not reused either
        self.assertEqual(B.dir_group(case, "Treatment", phases, False), "4DD_HDR_3")
        case.StructureRegistrations += mine[1:]
        self.assertEqual(B.dir_group(case, "Treatment", phases, False), "4DD_HDR_2")
        swapped = SimpleNamespace(StructureRegistrations=[registration("4DD_HDR1", "Treatment", "10"),
                                                          registration("4DD_HDR2", "Treatment", "00")])
        self.assertEqual(B.dir_group(swapped, "Treatment", phases, False), "4DD_HDR_2")  # numbers follow phases
        unreadable = SimpleNamespace(StructureRegistrations=[SimpleNamespace(Name="4DD_HDR1"),
                                                             SimpleNamespace(Name="4DD_HDR2")])
        self.assertEqual(B.dir_group(unreadable, "Treatment", phases, False), "4DD_HDR_2")


class MachineOverrideTests(unittest.TestCase):
    def test_current_machine_needs_no_override(self):
        info = machine_info("")
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["MachineOverride"], B.selection_problem(info, sel)), ("", ""))
        self.assertEqual(B.selection_options(info, sel)["MachineOverride"], ["", "G1", "G2"])
        chosen = B.apply_choice(info, sel, "MachineOverride", "G2")
        self.assertEqual((chosen["MachineOverride"], B.selection_problem(info, chosen)), ("G2", ""))

    def test_deprecated_version_defaults_to_the_current_one(self):
        info = machine_info("deprecated version")
        sel = B.complete_selection(info, {})
        self.assertEqual((sel["MachineOverride"], B.selection_problem(info, sel)), ("G1", ""))
        self.assertEqual(B.machine_text(B.chosen(info, sel)[2]), "G1 (deprecated version)")
        self.assertEqual(B.machine_text(B.chosen(machine_info(""), sel)[2]), "G1 (newest version, usable)")
        kept = B.apply_choice(info, sel, "MachineOverride", "")
        self.assertEqual(B.selection_problem(info, kept),
                         "machine G1 is deprecated version: choose a MachineOverride")
        other_plan = B.apply_choice(info, kept, "PlanName", "2nd-Lung")  # beam set changed: default again
        self.assertEqual(other_plan["MachineOverride"], "")
        back = B.apply_choice(info, other_plan, "PlanName", "1st-Lung")
        self.assertEqual(back["MachineOverride"], "G1")

    def test_removed_machine_must_be_chosen_and_feasibility_only_warns(self):
        info = machine_info("deprecated or removed", {"G2": "", "G3": "Invalid collimator angle"}, ("G2", "G3"))
        sel = B.complete_selection(info, {})
        self.assertEqual(sel["MachineOverride"], "")
        self.assertIn("choose a MachineOverride", B.selection_problem(info, sel))
        g2 = B.apply_choice(info, sel, "MachineOverride", "G2")
        self.assertEqual((B.selection_problem(info, g2), B.selection_warning(info, g2)), ("", ""))
        g3 = B.apply_choice(info, sel, "MachineOverride", "G3")
        self.assertEqual((B.selection_problem(info, g3), B.selection_warning(info, g3)),
                         ("", "MachineFeasibilityTest for G3: Invalid collimator angle"))
        self.assertEqual(B.completed_row(info, g2)["MachineOverride"], "G2")

    def test_beam_that_cannot_be_rebuilt_is_not_ready(self):
        info = machine_info("deprecated version")
        info["cases"][0]["plans"][0]["beam_sets"][0]["rebuild_problems"] = {"G1": ["beam 1 has a block or MLC"]}
        sel = B.complete_selection(info, {})
        self.assertEqual(B.selection_problem(info, sel), "beam 1 has a block or MLC")

    def test_plan_rebuilt_by_script_is_not_ready(self):
        info = machine_info("")
        info["cases"][0]["plans"][0]["beam_sets"][0]["unspaced_layers"] = 87
        sel = B.complete_selection(info, {})
        self.assertIn("87 energy layers have no line spacing", B.selection_problem(info, sel))
        beam_set = fake_beam_set("1st-Lung", [fake_beam("1", 50.0, [(150.0, 3), (145.2, 3)])])
        self.assertEqual(B.scan_facts(beam_set), ("", 0))
        beam_set.Beams[0].Segments[1].Spots.SpotGridSpacing = 0.0
        self.assertEqual(B.scan_facts(beam_set), ("", 1))
        with patch.object(B, "get_current", lambda name: MACHINE_DB), \
                self.assertRaisesRegex(ValueError, "1 energy layers without line spacing"):
            B.sort_spots(beam_set, 4.0, 0)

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

    def test_prep_tests_only_the_proposed_override(self):
        tested = []
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: SimpleNamespace(CommissionTime="T2"))
        exam = SimpleNamespace(Name="CT")

        def beam_set(machine):
            source = fake_beam_set("BS1", [fake_beam("1", 50.0, [(150.0, 3)])], machine)
            source.MachineReference.CommissioningTime = "T1"
            source.GetPlanningExamination = lambda: exam
            source.MachineFeasibilityTest = lambda TreatmentMachineName: tested.append(TreatmentMachineName) or ""
            return source

        old_version = B.describe_beam_set(beam_set("G1"), {}, db, ["G1", "G2", "G3"])
        self.assertEqual((old_version["machine_problem"], old_version["feasibility"], tested),
                         ("deprecated version", {"G1": ""}, ["G1"]))  # not G2, G3
        removed = B.describe_beam_set(beam_set("G0"), {}, db, ["G1", "G2"])
        self.assertEqual((removed["machine_problem"], removed["feasibility"], tested),
                         ("deprecated or removed", {}, ["G1"]))  # no proposal: tested when computing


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

    def test_phase_sorting_uses_the_override_machine(self):
        asked = []
        db = SimpleNamespace(GetTreatmentMachine=lambda machineName, lockMode: asked.append(machineName) or
                             SimpleNamespace(BeamQualities=[SimpleNamespace(ScanningProperties=SimpleNamespace(
                                 BeamScanningMaximumSpeed=[20.0], DoseRateMaximumLimit=[20.0] * 400))]))
        source = fake_beam_set("BS1", [])
        with patch.object(B, "get_current", lambda name: db):
            B.sort_spots(source, 4.0, 0, "G2")
            B.sort_spots(source, 4.0, 0)
        self.assertEqual(asked, ["G2", "OLD"])


def shared_block(name):
    text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
    return text[text.index("# >>> shared machine override"):text.index("# <<< shared machine override")]


class StandaloneOverrideTests(unittest.TestCase):
    """scripts/rs_machine_override.py run on its own for the open patient."""

    def test_batch_holds_an_identical_copy_of_the_override(self):
        source = (ROOT / "scripts" / "rs_4ddd_batch.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"import\s+rs_machine_override|import_module")  # the batch is one file
        self.assertGreater(len(shared_block("rs_machine_override.py")), 1000)
        self.assertEqual(shared_block("rs_4ddd_batch.py"), shared_block("rs_machine_override.py"))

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


SOURCE_SET = SimpleNamespace(GetPlanningExamination=lambda: SimpleNamespace(Name="Treatment"), DicomPlanLabel="BS")


class BatchGoalTests(unittest.TestCase):
    def test_an_override_copies_the_goals_before_the_phase_plans(self):
        seen = []
        geometries = {"External": SimpleNamespace(HasContours=lambda: True)}
        case = SimpleNamespace(
            PatientModel=SimpleNamespace(RegionsOfInterest=[SimpleNamespace(Name="External")],
                                         StructureSets={e: SimpleNamespace(RoiGeometries=geometries)
                                                        for e in ("00%", "10%")}),
            QueryPlanInfo=lambda Filter: [Filter["Name"]], CaseName="C1", TreatmentPlans=[SimpleNamespace(Name="1st-Lung")],
            LoadPlan=lambda PlanInfo: SimpleNamespace(CreateAlternativePlan=lambda **kw: seen.append(("phase", kw))))
        new_plan = SimpleNamespace(BeamSets=["4DDD set"])
        source = SimpleNamespace(GetPlanningExamination=lambda: SimpleNamespace(Name="Treatment"),
                                 DicomPlanLabel="1st-Mediastinum")
        goals = (["Rx"], True, [])
        fakes = {"read_prescription_goals": lambda case, plan, bs: seen.append(("read", plan)) or goals,
                 "copy_plan_to_machine": lambda *a: seen.append(("rebuild", a[1], a[3][0][1:])) or (new_plan,
                                                                                                    ["rebuilt"]),
                 "copy_goals": lambda case, plan, copy_set, goals: seen.append(("copy", copy_set, goals)) or ["goals"],
                 "get_current": lambda name: "MachineDB"}
        with patch.multiple(B, **fakes):
            ref, notes = B.create_phase_plans(case, "1st-Lung", source, "4DDD", ["00%", "10%"], "G1_LS")
        self.assertEqual((ref, notes), ("Treatment", ["rebuilt", ("4DDD: prescription (1) copied, not the optimization "
                                                                  "functions (phase plans are not optimized)")]))
        # read before anything is made; the beam set keeps its name (RayStation allows 16 characters)
        self.assertEqual(seen[:3], [("read", "1st-Lung"), ("rebuild", "4DDD", ("G1_LS", "1st-Mediastinum")),
                                    ("copy", "4DDD set", goals)])
        self.assertEqual([kind for kind, *_ in seen[3:]], ["phase", "phase"])
        self.assertEqual([kw["PlanName"] for kind, kw in seen[3:]], ["4DDD_00%", "4DDD_10%"])
        case.TreatmentPlans.append(SimpleNamespace(Name="D_10%"))  # another run's naming does not collide
        case.TreatmentPlans.append(SimpleNamespace(Name="4DDD_10%"))  # an earlier run: refused before anything
        del seen[:]
        with patch.multiple(B, **fakes), self.assertRaisesRegex(ValueError, "phase plans 4DDD_10% exist from an"):
            B.create_phase_plans(case, "1st-Lung", source, "4DDD", ["00%", "10%"], "G1_LS")
        self.assertEqual(seen, [])

    def test_an_existing_new_plan_fails_the_patient_as_already_computed(self):
        case = SimpleNamespace(TreatmentPlans=[SimpleNamespace(Name="1st-Lung"), SimpleNamespace(Name="1st-Lung-261125")])
        job = dict(DEFAULTS, PatientID="P1", CaseName="C1", PlanName="1st-Lung", BeamSetName="BS",
                   ExamGroupName="4DCT", NewPlanName="1st-Lung-261125", StartPhase="00", CTTable="CT 2024")
        copied = []
        with tempfile.TemporaryDirectory() as out, Session.synthetic().activate(), \
                patch.object(B, "load_patient", lambda job: (None, case, None, SOURCE_SET, ["00%"])), \
                patch.object(B, "copy_phase_cts", lambda *a: copied.append(a)):
            run = B.run_batch([job], out, save_patient=False)
            with open(run.summary_path, newline="") as f:
                summary = list(csv.DictReader(f))
        self.assertEqual((summary[0]["Status"], summary[0]["Message"], copied),
                         ("FAILED", ("already computed: plan 1st-Lung-261125 exists in case C1, without all of its "
                                     "phase plans and summed dose 1st-Lung-261125 on Treatment"), []))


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


PATIENTS = [{"Id": 1, "PatientID": "12345678", "LastName": "HONG", "FirstName": "GILDONG"},
            {"Id": 2, "PatientID": "22223333", "LastName": "홍", "FirstName": "길동"},
            {"Id": 3, "PatientID": "44445555", "LastName": "KIM", "FirstName": "MINJI"},
            {"Id": 4, "PatientID": "66667777", "LastName": "KIM", "FirstName": "SEOYEON"},
            {"Id": 5, "PatientID": "HONG", "LastName": "PARK", "FirstName": "JIHO"},
            {"Id": 6, "PatientID": "77778888", "LastName": "CHOI", "FirstName": "91234"}]


OLD_PATIENTS = [{"Id": 11, "PatientID": "90001111", "LastName": "LEE", "FirstName": "SUJIN"},
                {"Id": 12, "PatientID": "90002222", "LastName": "KIM", "FirstName": "MINJI"}]


class FakePatient:
    def __init__(self, info, upgraded):
        self.info, self.upgraded, self.saved = info, upgraded, False
        self.PatientID = info["PatientID"]

    def Save(self):
        self.saved = True


class FakePatientDB:
    """QueryPatientInfo with regex filters (AND over keys), like RS; the IndexService adds old databases."""

    def QueryPatientInfo(self, Filter, UseIndexService=False):
        pool = PATIENTS + (OLD_PATIENTS if UseIndexService else [])
        return [p for p in pool if all(re.search(rx, str(p[k])) for k, rx in Filter.items())]

    def LoadPatient(self, PatientInfo, AllowPatientUpgrade):
        if PatientInfo in OLD_PATIENTS and not AllowPatientUpgrade:
            raise RuntimeError("patient is in a secondary database")
        return FakePatient(PatientInfo, AllowPatientUpgrade)


class NoIndexServicePatientDB(FakePatientDB):
    """RayStation without an IndexService: UseIndexService is ignored."""

    def QueryPatientInfo(self, Filter, UseIndexService=False):
        return FakePatientDB.QueryPatientInfo(self, Filter)


class FailingIndexServicePatientDB(FakePatientDB):
    def QueryPatientInfo(self, Filter, UseIndexService=False):
        if UseIndexService:
            raise RuntimeError("IndexService is not available")
        return FakePatientDB.QueryPatientInfo(self, Filter)


class IndexServiceCheckTests(unittest.TestCase):
    def test_connected_ignored_and_failing_index_service(self):
        self.assertEqual(B.index_service_problem(FakePatientDB()), "")
        self.assertRegex(B.index_service_problem(NoIndexServicePatientDB()),
                         "found no patient outside the primary database \\(6 patients\\)")
        self.assertRegex(B.index_service_problem(FailingIndexServicePatientDB()),
                         "search failed.*IndexService is not available")


class FindPatientTests(unittest.TestCase):
    def setUp(self):
        context = patch.object(B, "get_current", lambda name: FakePatientDB())
        context.start()
        self.addCleanup(context.stop)

    def find(self, key, by_name=True):
        return B.find_patient_info(key, False, by_name)[0]["PatientID"]

    def test_id_cells(self):
        self.assertEqual(B.find_patient("12345678").PatientID, "12345678")
        self.assertEqual(self.find("HONG", by_name=False), "HONG")  # ID mode ignores names
        with self.assertRaisesRegex(ValueError, "'2345678' matches 0 patients by ID"):
            self.find("2345678", by_name=False)

    def test_name_cells(self):
        cases = {"HONG^GILDONG": "12345678", "Gildong Hong": "12345678", "honggildong": "12345678",
                 "GILDONGHONG": "12345678", "홍길동": "22223333", "홍 길동": "22223333",
                 "KIM_SEOYEON": "66667777"}
        for key, pid in cases.items():
            self.assertEqual(self.find(key), pid, key)
        with self.assertRaisesRegex(ValueError, "'12345678' matches 0 patients by name"):
            self.find("12345678")  # name mode ignores PatientIDs

    def test_name_words_ignore_leading_zeros(self):
        for key in ("091234", "91234", "0091234", "CHOI 091234"):
            self.assertEqual(self.find(key), "77778888", key)
        self.assertTrue(B.info_matches({"LastName": "PARK", "FirstName": "91234"}, ["091234"]))
        self.assertFalse(B.info_matches({"LastName": "PARK", "FirstName": "912340"}, ["91234"]))
        self.assertEqual(B.strip_zeros("000"), "0")

    def test_old_database_is_searched_only_after_the_primary(self):
        info, in_old = B.find_patient_info("LEE SUJIN", True, True)
        self.assertEqual((info["PatientID"], in_old), ("90001111", True))
        info, in_old = B.find_patient_info("KIM MINJI", True, True)  # also in an old database; primary wins
        self.assertEqual((info["PatientID"], in_old), ("44445555", False))
        with self.assertRaisesRegex(ValueError, "matches 0 patients by ID in the primary database "
                                                "\\(load old-database patients in Prep first\\)"):
            B.find_patient("90001111")
        with self.assertRaisesRegex(ValueError, "matches 0 patients by name in the primary or old databases"):
            B.find_patient_info("PARK MINSU", True, True)

    def test_upgrade_loads_and_saves(self):
        info, in_old = B.find_patient_info("90002222", True, False)
        patient = B.open_patient(info, in_old)
        self.assertEqual((patient.PatientID, patient.upgraded, patient.saved), ("90002222", True, True))
        primary = B.open_patient(B.find_patient_info("12345678", True, False)[0], False)
        self.assertEqual((primary.upgraded, primary.saved), (False, False))

    def test_no_match_and_ambiguous_names_are_reported(self):
        with self.assertRaisesRegex(ValueError, "matches 2 patients by name: 44445555 \\(KIM\\^MINJI\\), 66667777"):
            self.find("KIM")
        with self.assertRaisesRegex(ValueError, "matches 0 patients"):
            self.find("LEE")

    def test_name_rules(self):
        self.assertEqual(B.name_tokens(" 123 HONG^GIL_DONG, (x) "), ["123", "HONG", "GIL", "DONG", "x"])
        self.assertTrue(B.info_matches({"PatientID": "1", "LastName": "Hong", "FirstName": "Gildong"}, ["GILDONGHONG"]))
        self.assertFalse(B.info_matches({"PatientID": "1", "LastName": "Hong", "FirstName": ""}, []))


class BatchLoopTests(unittest.TestCase):
    def test_failure_is_recorded_and_batch_continues(self):
        jobs = [dict(DEFAULTS, PatientID=p) for p in ("P1", "BAD", "P3")]
        row = {c: "" for c in B.REPORT_COLUMNS}
        seen = []

        def fake(job, index, run, save_patient):
            if job["PatientID"] == "BAD":
                raise RuntimeError("no 4DCT")
            return 3, 812.5, [dict(row, PatientID=job["PatientID"], Beam="B1")]

        with tempfile.TemporaryDirectory() as out, patch.object(B, "process_patient", side_effect=fake), \
                patch.object(B.time, "sleep") as sleep:
            run = B.run_batch(jobs, out, save_patient=False, listener=lambda r: seen.append((r.index, r.n_ok)))
            with open(run.summary_path, newline="") as f:
                summary = list(csv.DictReader(f))
            with open(run.report_path, newline="") as f:
                report = list(csv.DictReader(f))
            with open(os.path.join(out, "progress")) as f:
                progress = f.read().split()
        self.assertEqual(run.n_ok, 2)
        self.assertEqual(run.n_stages, len(B.STAGES) - 1)
        self.assertEqual(seen, [(1, 1), (2, 1), (3, 2)])
        self.assertEqual([(s["PatientID"], s["Status"]) for s in summary],
                         [("P1", "OK"), ("BAD", "FAILED"), ("P3", "OK")])
        self.assertEqual(summary[0]["StartPhase"], "30")
        self.assertIn("no 4DCT", summary[1]["Message"])
        self.assertEqual([r["PatientID"] for r in report], ["P1", "P3"])
        self.assertEqual(progress[0], "100.0")
        sleep.assert_called_once_with(B.FAILURE_PAUSE)  # RayStation settles before the next LoadPatient

    def test_a_lost_connection_stops_the_batch_and_lists_the_rest(self):
        jobs = [dict(DEFAULTS, PatientID=p, CaseName="C", PlanName="1st-lung", BeamSetName="B", ExamGroupName="G",
                     MachineOverride="G2", CTTable="") for p in ("P1", "P2", "P3", "P4")]
        called = []

        def fake(job, index, run, save_patient):
            called.append(job["PatientID"])
            if job["PatientID"] == "P2":
                raise RuntimeError("There was an error reading from the pipe: The pipe has been ended. (109, 0x6d).")
            return 0, 1.0, []

        with tempfile.TemporaryDirectory() as out, patch.object(B, "process_patient", side_effect=fake):
            run = B.run_batch(jobs, out, save_patient=True)
            remaining = B.read_completed_csv(os.path.join(out, B.REMAINING_CSV))
            with open(run.log_path, encoding="utf-8") as f:
                log = f.read()
        self.assertEqual((called, run.n_ok, run.index), (["P1", "P2"], 1, 2))
        self.assertEqual([(j["PatientID"], j["MachineOverride"]) for j in remaining], [("P2", "G2"), ("P3", "G2"),
                                                                                       ("P4", "G2")])
        self.assertIn("lost the connection to RayStation at patient P2", run.stopped)
        self.assertIn("batch end: 1 OK, 1 failed, 2 not run", log)
        self.assertTrue(B.connection_lost(Exception("The communication object, System.ServiceModel.Channels."
                                                    "ServiceChannel, cannot be used for communication because it is "
                                                    "in the Faulted state.")))
        self.assertFalse(B.connection_lost(RuntimeError("The range shifter 303eeb63 does not exist")))

    def test_stop_and_resume_with_the_status_file(self):
        jobs = [dict(DEFAULTS, PatientID=p, CaseName="C", PlanName="1st-lung", BeamSetName="B", ExamGroupName="G",
                     MachineOverride="", CTTable="", NewPlanName="1st-lung-261126") for p in ("P1", "P2", "P3", "P4")]
        stop = threading.Event()
        called, running = [], []

        def fake(job, index, run, save_patient):
            called.append(job["PatientID"])
            with open(os.path.join(run.out_dir, B.STATUS_CSV), newline="", encoding="utf-8") as f:
                running.append([r["Status"] for r in csv.DictReader(f)][job.get("StatusIndex", index)])
            if job["PatientID"] == "P2":
                raise RuntimeError("no 4DCT")
            if job["PatientID"] == "P3" and "StatusIndex" not in job:
                stop.set()  # Stop pressed during the load of the first run
                run.stage(job["PatientID"], index, "load", lambda: None)
            return 0, 1.0, []

        def statuses(out):
            with open(os.path.join(out, B.STATUS_CSV), newline="", encoding="utf-8") as f:
                return [(r["PatientID"], r["Status"]) for r in csv.DictReader(f)]
        with tempfile.TemporaryDirectory() as out, patch.object(B, "process_patient", side_effect=fake), \
                patch.object(B.time, "sleep"):
            run = B.run_batch(jobs, out, save_patient=True, stop_event=stop)
            first = statuses(out)
            with open(run.log_path, encoding="utf-8") as f:
                log = f.read()
            with open(run.summary_path, newline="") as f:
                summary = [r["PatientID"] for r in csv.DictReader(f)]
            rows, resumed = B.read_status(os.path.join(out, B.STATUS_CSV))
            stop.clear()
            run = B.run_batch(resumed, out, save_patient=True, stop_event=stop, status=rows)
            second = statuses(out)
        self.assertEqual(first, [("P1", "OK"), ("P2", "FAILED"), ("P3", "stopped"), ("P4", "pending")])
        self.assertIn("batch stopped: stopped by the user before load at patient P3; Resume runs it and the 1 after it",
                      log)
        self.assertIn("batch end: 1 OK, 1 failed, 2 not run", log)
        self.assertEqual(summary, ["P1", "P2"])  # the stopped patient is not summarized
        self.assertEqual([(j["PatientID"], j["StatusIndex"], j["Period"], j["NewPlanName"], j["StartPhase"])
                          for j in resumed], [("P3", 2, 4.0, "1st-lung-261126", "random"),
                                              ("P4", 3, 4.0, "1st-lung-261126", "random")])
        self.assertEqual(second, [("P1", "OK"), ("P2", "FAILED"), ("P3", "OK"), ("P4", "OK")])
        self.assertEqual((called, running), (["P1", "P2", "P3", "P3", "P4"], ["running"] * 5))
        self.assertEqual(run.n_ok, 2)

    def test_the_patient_is_saved_before_the_export(self):
        class Plans(dict):  # TreatmentPlans: iterated for names, indexed by name
            def __iter__(self):
                return iter(SimpleNamespace(Name=n) for n in self.keys())

        case = SimpleNamespace(CaseName="C1", TreatmentPlans=Plans({"1st-lung-261125_00%": "p0",
                                                                    "1st-lung-261125_10%": "p1"}))
        order = []
        patient = SimpleNamespace(Save=lambda: order.append("save"))
        job = dict(DEFAULTS, PatientID="P1", CaseName="C1", PlanName="1st-lung", BeamSetName="BS",
                   ExamGroupName="4DCT", NewPlanName="1st-lung-261125", StartPhase="00")
        fakes = {"load_patient": lambda job: (patient, case, SimpleNamespace(Name="1st-lung"), SOURCE_SET,
                                              ["00%", "10%"]),
                 "dir_group": lambda case, ref_exam, phase_exams, copied: "4DD_HDR", "sort_spots": lambda *a: ([], [], 2000.0),
                 "create_phase_plans": lambda *a: ("CT", []), "keep_spots_all_phases": lambda *a: None,
                 "compute_phase_doses": lambda *a: None, "register_phases": lambda *a: None,
                 "accumulate_4ddd": lambda *a: "summed", "beam_dose_rows": lambda *a: [],
                 "export_doses": lambda *a: order.append(("export", a[-1])) or 1.0}
        for save, expected, stages in ((True, ["save", ("export", True)], 10), (False, [("export", False)], 9)):
            del order[:]
            seen = []
            with tempfile.TemporaryDirectory() as out, Session.synthetic().activate(), patch.multiple(B, **fakes):
                run = B.Run(out, 1, save, listener=lambda r, seen=seen: seen.append((r.stage_name, r.stage_no, r.n_stages)))
                B.process_patient(job, 0, run, save)
            self.assertEqual(order, expected)
            self.assertEqual(seen[-1], ("export", stages, stages))  # the last stage

    def test_layers_with_gaps_rebuild_the_phase_plans(self):
        """split_phases decides: the phase plans are rebuilt with gap fillers instead of alternative plans and
        RemoveSpots; a beam that cannot be rebuilt stops the patient before anything is made."""
        case = SimpleNamespace(CaseName="C1", TreatmentPlans=[])
        patient = SimpleNamespace(Save=lambda: None)
        job = dict(DEFAULTS, PatientID="P1", CaseName="C1", PlanName="1st-lung", BeamSetName="BS",
                   ExamGroupName="4DCT", NewPlanName="1st-lung-261126", StartPhase="00")
        source = SimpleNamespace(MachineReference=SimpleNamespace(MachineName="G2"),
                                 GetPlanningExamination=lambda: SimpleNamespace(Name="CT"))
        calls = []
        fakes = {"load_patient": lambda job: (patient, case, SimpleNamespace(Name="1st-lung"), source, ["00", "10"]),
                 "dir_group": lambda *a: "4DD_HDR", "sort_spots": lambda *a: ([], [], 2000.0),
                 "check_phases": lambda *a: ([], []), "split_phases": lambda *a: ["10"],
                 "create_phase_plans": lambda *a: calls.append(("plans", a[-1])) or ("CT", []),
                 "rebuild_phase_plans": lambda *a: calls.append(("rebuild", a[-2])) or ["p0", "p1"],
                 "keep_spots_all_phases": lambda *a: self.fail("RemoveSpots on rebuilt phase plans"),
                 "compute_phase_doses": lambda plans, run, uncertainty: calls.append(("dose", plans, uncertainty)),
                 "register_phases": lambda *a: None, "accumulate_4ddd": lambda *a: "summed",
                 "beam_dose_rows": lambda *a: [], "export_doses": lambda *a: 1.0}
        for problems, expected in (([], [("plans", False), ("rebuild", "G2"), ("dose", ["p0", "p1"], 0.01)]),
                                   (["beam 1 has a block or MLC"], [])):
            del calls[:]
            with tempfile.TemporaryDirectory() as out, Session.synthetic().activate(), \
                    patch.multiple(B, rebuild_problems=lambda *a, problems=problems: problems, **fakes):
                run = B.Run(out, 1, False)
                if problems:
                    with self.assertRaisesRegex(ValueError, "gaps in phase 10, so the phase plans are rebuilt, but: "
                                                            "beam 1 has a block or MLC"):
                        B.process_patient(job, 0, run, False)
                else:
                    B.process_patient(job, 0, run, False)
            self.assertEqual(calls, expected)

    def test_export_without_save_writes_the_dose_only(self):
        summed = SimpleNamespace(DoseValues=SimpleNamespace(DoseData=[[[1.0, 2.5]]]), InDoseGrid=SimpleNamespace(
            Corner=SimpleNamespace(x=0, y=0, z=0), VoxelSize=SimpleNamespace(x=0.2, y=0.2, z=0.2),
            NrVoxels=SimpleNamespace(x=2, y=1, z=1)))
        case = SimpleNamespace(ScriptableDicomExport=lambda **kw: self.fail("exported unsaved changes"))
        logged = []
        with tempfile.TemporaryDirectory() as out:
            folder = os.path.join(out, "P1")
            peak = B.export_doses(case, [], summed, folder, "1st-lung-261125", SimpleNamespace(log=logged.append),
                                  saved=False)
            self.assertEqual((peak, sorted(os.listdir(folder))),
                             (2.5, ["1st-lung-261125_dose.json", "1st-lung-261125_dose.npy"]))
        self.assertIn("DICOM export skipped", logged[0])

    @staticmethod
    def summed_dose(name="1st-lung-261125"):
        return SimpleNamespace(Name=name, DoseValues=SimpleNamespace(DoseData=[[[1.0, 2.5]]]), InDoseGrid=SimpleNamespace(
            Corner=SimpleNamespace(x=0, y=0, z=0), VoxelSize=SimpleNamespace(x=0.2, y=0.2, z=0.2),
            NrVoxels=SimpleNamespace(x=2, y=1, z=1)))

    def test_export_sends_the_effective_doses_and_keeps_the_dose_when_it_fails(self):
        sent = []

        def export(**kw):
            sent.append(kw)
            raise RuntimeError("Physical dose type is not supported")  # any refusal of the DICOM export
        plans = [SimpleNamespace(BeamSets=[SimpleNamespace(BeamSetIdentifier=lambda: "P_00:BS")])]
        with tempfile.TemporaryDirectory() as out:
            folder = os.path.join(out, "P1")
            with self.assertRaisesRegex(RuntimeError, "not supported"):
                B.export_doses(SimpleNamespace(ScriptableDicomExport=export), plans, self.summed_dose(), folder,
                               "1st-lung-261125", SimpleNamespace(log=lambda line: None))
            self.assertEqual(sorted(os.listdir(folder)), ["1st-lung-261125_dose.json", "1st-lung-261125_dose.npy",
                                                          "dicom"])
        self.assertEqual(sorted(k for k in sent[0] if "Dose" in k),
                         ["EffectiveBeamDosesForBeamSets", "EffectiveBeamSetDoseForBeamSets"])
        self.assertEqual(sent[0]["EffectiveBeamDosesForBeamSets"], ["P_00:BS"])

    def test_a_run_saved_up_to_its_export_is_exported_again(self):
        new = "1st-lung-261125"
        exams = ["%02d" % (10 * i) for i in range(B.N_PHASES)]

        def plan(name, exam):
            return SimpleNamespace(Name=name, BeamSets=[SimpleNamespace(
                GetPlanningExamination=lambda: SimpleNamespace(Name=exam))])
        phase_plans = [plan(B.phase_plan_name(new, e), e) for e in reversed(exams)]  # any order in RayStation
        mapped = SimpleNamespace(Name="")  # a mapped dose has no name (RaySearch's sg8 example)
        on_ct = SimpleNamespace(OnExamination=SimpleNamespace(Name="Treatment"),
                                DoseEvaluations=[mapped, self.summed_dose(new)])
        case = SimpleNamespace(CaseName="C1", TreatmentPlans=[plan("1st-lung", "Treatment"), plan(new, "Treatment")]
                               + phase_plans + [plan(new + "_old", "00")],
                               TreatmentDelivery=SimpleNamespace(FractionEvaluations=[
                                   SimpleNamespace(DoseOnExaminations=[on_ct])]))
        exported = []

        def not_again(*a):
            raise AssertionError("ran a stage of the earlier run again")
        fakes = {"load_patient": lambda job: (SimpleNamespace(Save=not_again), case, SimpleNamespace(Name="1st-lung"),
                                              SOURCE_SET, exams),
                 "sort_spots": not_again, "create_phase_plans": not_again, "copy_phase_cts": not_again,
                 "export_doses": lambda case, plans, summed, folder, name, run, saved: exported.append(
                     ([p.Name for p in plans], summed.Name, saved)) or 2.5,
                 "beam_dose_rows": lambda job, case_name, source, plans, phase_exams, start, log: [
                     (phase_exams[0], start)]}
        job = dict(DEFAULTS, PatientID="P1", CaseName="C1", PlanName="1st-lung", BeamSetName="BS",
                   ExamGroupName="4DCT", NewPlanName=new, CTTable="CT 2024")
        seen = []
        with tempfile.TemporaryDirectory() as out, Session.synthetic().activate(), patch.multiple(B, **fakes):
            run = B.Run(out, 1, True, listener=lambda r: seen.append(r.stage_name))
            result = B.process_patient(job, 0, run, save_patient=False)
            self.assertEqual(result, (None, 2.5, [("00", None)]))  # a random start phase is not known
            self.assertEqual(exported, [([B.phase_plan_name(new, e) for e in exams], new, True)])
            self.assertEqual(sorted(set(seen) - {""}), ["export", "load"])
            self.assertEqual(B.process_patient(dict(job, StartPhase="30"), 0, run, False)[0], 3)
            on_ct.DoseEvaluations.pop()  # no summed dose: refused as before
            with self.assertRaisesRegex(ValueError, "already computed: plan 1st-lung-261125 exists"):
                B.process_patient(job, 0, run, False)
            on_ct.DoseEvaluations.append(self.summed_dose(new))
            case.TreatmentPlans.remove(phase_plans[3])  # a phase plan missing
            with self.assertRaisesRegex(ValueError, "without all of its phase plans"):
                B.process_patient(job, 0, run, False)
        self.assertEqual(B.phase_text(None), "")

    def test_beam_dose_report_asks_raystation_for_the_maximum(self):
        grid_reads = []

        def beam_dose(beam, statistic):
            def get(RoiName, DoseType):
                if isinstance(statistic, Exception):
                    raise statistic
                return statistic if (RoiName, DoseType) == ("External", "Max") else -1

            class Values:  # reading DoseData is the slow part
                @property
                def DoseData(self):
                    grid_reads.append(beam)
                    return [[[0.5, 3.25]]]
            return SimpleNamespace(ForBeam=SimpleNamespace(Name=beam), GetDoseStatistic=get, DoseValues=Values())

        def plan(name, statistics):
            beams = [SimpleNamespace(Name=b, BeamMU=10.0, Segments=[1, 2]) for b in statistics]
            return SimpleNamespace(Name=name, BeamSets=[SimpleNamespace(
                FractionationPattern=SimpleNamespace(NumberOfFractions=20), Beams=beams,
                FractionDose=SimpleNamespace(BeamDoses=[beam_dose(b, v) for b, v in statistics.items()]))])
        job = dict(DEFAULTS, PatientID="P1", NewPlanName="N")
        logged = []
        rows = B.beam_dose_rows(job, "C1", "1st-lung", [plan("N_00", {"B1": 2.0, "B2": 0.0}),
                                                        plan("N_10", {"B1": RuntimeError("no voxel volumes")})],
                                ["00", "10"], 0, logged.append)
        self.assertEqual([(r["PhasePlan"], r["Beam"], r["MaxBeamDose_cGy_per_fx"], r["MaxBeamDose_cGy_total"])
                          for r in rows], [("N_00", "B1", 2.0, 40.0), ("N_00", "B2", 3.25, 65.0),
                                           ("N_10", "B1", 3.25, 65.0)])
        self.assertEqual(grid_reads, ["B2", "B1"])  # the grid only where the statistic is 0 or fails
        self.assertEqual(len(logged), 1)
        self.assertIn("GetDoseStatistic(External, Max) returned 0", logged[0])

    def test_the_phase_plans_stage_logs_its_parts(self):
        lines = []
        geometries = {"External": SimpleNamespace(HasContours=lambda: True)}
        case = SimpleNamespace(
            PatientModel=SimpleNamespace(RegionsOfInterest=[SimpleNamespace(Name="External")],
                                         StructureSets={e: SimpleNamespace(RoiGeometries=geometries) for e in ("00",)}),
            QueryPlanInfo=lambda Filter: [Filter["Name"]], CaseName="C1", TreatmentPlans=[],
            LoadPlan=lambda PlanInfo: SimpleNamespace(CreateAlternativePlan=lambda **kw: None))

        def rebuild(case, name, exam, copies, machine_db, progress):
            for text, done in (("creating plan N", 0), ("BS: beam B1 (1/2)", 0), ("BS: beam B1 (1/2), layer 1/1", 1),
                               ("BS: beam B2 (2/2)", 1), ("BS: checking the copy", 2)):
                progress(text, done, 2)
            return SimpleNamespace(BeamSets=["copy"]), []
        fakes = {"read_prescription_goals": lambda *a: ([], None, []), "copy_plan_to_machine": rebuild,
                 "copy_goals": lambda *a: [], "get_current": lambda name: "MachineDB"}
        with patch.multiple(B, **fakes):
            B.create_phase_plans(case, "1st-lung", SOURCE_SET, "N", ["00"], "G2", lines.append)
        self.assertEqual(lines, ["creating plan N (0/2 layers rebuilt)", "BS: beam B1 (1/2) (0/2 layers rebuilt)",
                                 "BS: beam B2 (2/2) (1/2 layers rebuilt)", "BS: checking the copy (2/2 layers rebuilt)",
                                 "prescription", "External and table ROIs on the phase CTs",
                                 "1 alternative plans"])

    def test_stage_and_detail_reach_the_listener(self):
        seen = []
        with tempfile.TemporaryDirectory() as out, Session.synthetic().activate():
            run = B.Run(out, 4, listener=lambda r: seen.append((r.index, r.patient_id, r.stage_no, r.stage_name, r.detail)))
            result = run.stage("P2", 1, "dose computation", lambda: run.set_detail("D_30% (4/10)") or 7)
        self.assertEqual(result, 7)
        self.assertEqual(seen, [(1, "P2", 6, "dose computation", ""), (1, "P2", 6, "dose computation", "D_30% (4/10)")])
        self.assertIn("dose computation", run.times["P2"])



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


class BackgroundWindowTests(unittest.TestCase):
    """The window keeps running its event loop while Prep and the batch work in the background."""

    def setUp(self):
        self.root = tk_root(self)
        self.addCleanup(lambda: self.__dict__.update(app=None, root=None))  # then tk_root's gc.collect frees them
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        self.db = FakePatientDB()
        for name, value in [("get_current", lambda name: self.db), ("describe_patient", self.slow_describe)]:
            context = patch.object(B, name, value)
            context.start()
            self.addCleanup(context.stop)
        self.app = B.App(self.root)
        self.addCleanup(self.app.close)
        self.dialogs = []
        record = lambda title, message, **kw: self.dialogs.append(message) or True
        self.app.messagebox = SimpleNamespace(askyesno=record, askokcancel=record, showinfo=record,
                                              showerror=record, showwarning=record)

    @staticmethod
    def slow_describe(key, patient, commission_times=None, defaults=None):
        time.sleep(0.2)
        info = B.unavailable_info(key, "")
        info.update(PatientID=patient.PatientID, PatientName="X", cases=[])
        return info

    def pump(self, until, timeout=10):
        """Run the Tk loop until until() is true; returns the columns seen at each turn."""
        seen, end = [], time.time() + timeout
        while not until():
            self.assertLess(time.time(), end, "timed out")
            self.root.update()
            seen.append(len(self.app.cells))
            time.sleep(0.01)
        return seen

    def test_prep_loads_in_background_and_upgrades_after_confirmation(self):
        path = os.path.join(self.folder, "ids.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("PatientName\nHONG GILDONG\nLEE SUJIN\nNOBODY\n")
        self.app.ids_path.set(path)
        self.app.by_name.set(True)
        self.app.load_patients()
        self.assertTrue(self.app.busy)
        self.app.close()  # refused while busy
        seen = self.pump(lambda: not self.app.busy and len(self.app.infos) == 3)
        self.assertIn(1, seen)  # a column was shown while the next patient was still loading
        self.assertGreater(len(seen), 20)  # the event loop kept turning during the loads
        self.assertEqual([i["Database"] for i in self.app.infos], ["primary", "old, upgraded", ""])
        self.assertIn("ERROR", self.app.infos[2]["error"])
        self.assertTrue(any("old (secondary) database" in d for d in self.dialogs))
        self.assertTrue(any("Wait until" in d for d in self.dialogs))
        self.assertFalse(self.app.controls[0].instate(["disabled"]))

    def test_resume_runs_the_rows_not_done_and_stop_ends_the_batch(self):
        jobs = [dict(DEFAULTS, PatientID=p, CaseName="C", PlanName="1st-lung", BeamSetName="B", ExamGroupName="G",
                     MachineOverride="", CTTable="") for p in ("P1", "P2", "P3")]
        B.write_status(os.path.join(self.folder, B.STATUS_CSV), [B.status_row(jobs[0], "OK"), B.status_row(
            jobs[1], "FAILED"), B.status_row(jobs[2], "stopped")])
        seen = []

        def fake(jobs, out_dir, save_patient, listener, on_log, stop_event, status):
            seen.append(([j["PatientID"] for j in jobs], [r["Status"] for r in status]))
            stop_event.wait(10)
            run = B.Run(out_dir, len(jobs))
            run.stopped = "stopped by the user before load at patient P3"
            return run
        self.app.out_dir.set(self.folder)
        with patch.object(B, "run_batch", fake):
            self.app.resume()
            self.pump(lambda: self.app.busy and not self.app.stop_batch_button.instate(["disabled"]))
            self.app.stop_batch()
            self.pump(lambda: not self.app.busy)
        self.assertEqual(seen, [(["P3"], ["OK", "FAILED", "stopped"])])
        self.assertIn("Run 1 patients (not OK or FAILED)", self.dialogs[0])
        self.assertIn("Stopped: stopped by the user", self.dialogs[-1])
        self.assertTrue(self.app.stop_batch_button.instate(["disabled"]))
        self.app.out_dir.set(os.path.join(self.folder, "none"))
        self.app.resume()
        self.assertIn("holds 4DDD_status.csv", self.dialogs[-1])

    def test_patients_without_a_named_plan_are_listed(self):
        session = Session.synthetic()
        with session.activate(), patch.object(B, "get_current", lambda name: session.current[name]):
            info = DESCRIBE_PATIENT("Synthetic Patient", session.current["Patient"])  # plan SyntheticPlan
        path = os.path.join(self.folder, "ids_plan_info.csv")
        B.write_plan_info(path, [info, dict(info, SearchKey="Other", cases=[dict(info["cases"][0], plans=[dict(
            info["cases"][0]["plans"][0], name="1st-Lung-RF")])])])
        self.app.info_path.set(path)
        self.app.plan_rule.set("1st-lung, 1st-lung-RF")
        self.app.load_plan_info()
        self.assertEqual([s["PlanName"] for s in self.app.selections], ["", "1st-Lung-RF"])
        listed = [d for d in self.dialogs if "have no plan named" in d]
        self.assertEqual(len(listed), 1)
        self.assertIn("1 patients have no plan named 1st-lung or 1st-lung-RF", listed[0])
        self.assertTrue(listed[0].endswith("\n\nSynthetic Patient"))

    def test_prep_warns_when_the_index_service_finds_no_old_patient(self):
        self.db = NoIndexServicePatientDB()
        path = os.path.join(self.folder, "ids.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("12345678\n90001111\n")
        self.app.ids_path.set(path)
        self.assertTrue(self.app.by_name.get())  # name search is the default
        self.app.by_name.set(False)  # the cells hold PatientIDs
        self.app.load_patients()
        self.pump(lambda: not self.app.busy and len(self.app.infos) == 2)
        os.unlink(path)
        self.assertTrue(any("Old databases may not have been searched" in d and "(6 patients)" in d
                            for d in self.dialogs))
        self.assertEqual(self.app.infos[0]["Database"], "primary")
        self.assertIn("matches 0 patients by ID", self.app.infos[1]["error"])

    def test_stop_ends_prep_load_after_the_current_patient(self):
        path = os.path.join(self.folder, "ids.csv")
        with open(path, "w", encoding="utf-8") as f:
            f.write("12345678\n22223333\n44445555\n66667777\n")
        self.app.ids_path.set(path)
        self.app.by_name.set(False)  # the cells hold PatientIDs
        self.app.load_patients()
        os.unlink(path)
        self.assertFalse(self.app.stop_button.instate(["disabled"]))
        self.pump(lambda: len(self.app.infos) == 1)
        self.app.stop_prep()
        self.pump(lambda: not self.app.busy)
        self.assertLess(len(self.app.infos), 4)
        self.assertIn("stopped", self.app.patient_text.get())
        self.assertTrue(self.app.stop_button.instate(["disabled"]))

    def test_batch_runs_in_background_and_reports(self):
        out = self.folder
        csv_path = os.path.join(out, "done.csv")
        B.write_completed_csv(csv_path, [{"PatientID": p, "CaseName": "C", "PlanName": "P", "BeamSetName": "B",
                                              "ExamGroupName": "G", "PlanningExam": "", "PhaseExams": ""} for p in ("P1", "P2")])
        self.app.completed_path.set(csv_path)
        self.app.out_dir.set(out)

        def fake(job, index, run, save_patient):
            run.stage(job["PatientID"], index, "dose computation", time.sleep, 0.2)
            return 0, 1.0, []

        with patch.object(B, "process_patient", side_effect=fake), patch.object(B, "set_progress", lambda *a, **k: None):
            self.app.start()
            self.pump(lambda: not self.app.busy)
        self.assertTrue(any("4DDD finished: 2 OK, 0 failed" in d for d in self.dialogs))
        self.assertEqual(self.app.patient_text.get(), "Patients done: 2 / 2")
        shown = self.app.log_text.get("1.0", "end-1c")
        with open(os.path.join(out, "4DDD_batch_log.txt"), encoding="utf-8") as f:
            self.assertEqual(shown, f.read())  # the panel shows the log file as it is written
        self.assertIn("start patient 2/2 P2: stage", shown)
        self.assertIn("batch end: 2 OK, 0 failed", shown)
        self.app.copy_log()
        self.assertEqual(self.root.clipboard_get(), shown)  # nothing selected: the whole log
        self.app.log_text.tag_add("sel", "1.0", "1.end")
        self.app.copy_log()
        self.assertEqual(self.root.clipboard_get(), shown.split("\n")[0])


if __name__ == "__main__":
    unittest.main()
