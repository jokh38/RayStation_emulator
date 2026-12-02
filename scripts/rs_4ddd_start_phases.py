"""4DDD over every starting phase: one 4D dynamic dose per starting phase 00..90 of the open case, and their mean.

Each starting phase runs the 4DDD of scripts/4DDD.py: phase sorting of the chosen plan's spots from that starting
phase, ten phase plans (alternative plans with RemoveSpots as the original 4DDD.py; with "Rebuild phase plans with
gap fillers" ticked, plans rebuilt with gap fillers when a phase leaves a layer gap), a Monte Carlo dose on each phase CT, the deformable registration of the planning CT to the phases (made once,
or reused), each phase dose mapped to the planning CT and summed into '<new plan>_S<start>'. Then all mapped doses
are summed with weight 1/10 into '<new plan>_mean', the mean of the ten 4DDDs (each phase plan holds only the spots
of its phase, so one 4DDD sums its ten mapped doses with weight 1).

RayStation calls run in one background thread (as rs_4ddd_batch.py); the window shows the starting phase, the
stage, the phase CT, the overall progress, the elapsed and the estimated remaining time, and a log.
"""
import bisect
import datetime
import math
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

import numpy as np
from connect import get_current

N_PHASES = 10
DR_MIN_LIMIT = 1.4             # MU/s, lower dose-rate limit
LAYER_SWITCHING_TIME = 2.0     # s
FILL_MARGIN = 1.05             # fillers' MU per cm = this x their layer's fewest (fill_layers)
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value
CT_COPY_SUFFIX = "-copied"     # phase_index_of reads a CT copy of the batch ("<CT>-copied") too
CT_COPY_ID = "anonymizedID"  # patient name and ID of the anonymized CT export, as corpus/local_scripts/copy_CT.py
CT_EXPORT_ROOT = r"\\Client\C$\RS CT backup"  # CT export folder of corpus/local_scripts/copy_CT.py; made (and removed) when missing
DEFAULT_CT_TABLE = "OCT3"  # CT imaging system (conversion table) proposed for a CT on an old one
DOSE_ALGORITHM = "IonMonteCarlo"
DOSE_GRID_VOXEL = {'x': 0.2, 'y': 0.2, 'z': 0.2}
DIR_GROUP = "4DD_HDR"
TABLE_ROIS = ["Inside Table", "Table Shell"]
DIR_SETTINGS = {'NumberOfResolutionLevels': 3,
                'InitialResolution': {'x': 0.5, 'y': 0.5, 'z': 0.5},
                'FinalResolution': {'x': 0.25, 'y': 0.25, 'z': 0.25},
                'InitialGaussianSmoothingSigma': 2,
                'FinalGaussianSmoothingSigma': 0.333333333333333,
                'InitialGridRegularizationWeight': 400,
                'FinalGridRegularizationWeight': 400,
                'ControllingRoiWeight': 0.5,
                'ControllingPoiWeight': 0.1,
                'MaxNumberOfIterationsPerResolutionLevel': 1000,
                'ImageSimilarityMeasure': "CorrelationCoefficient",
                'DeformationStrategy': "Default",
                'ConvergenceTolerance': 1E-05}
LICENSE_BUSY = "No licenses available"  # CreateAlternativePlan is retried while RayStation says so
LICENSE_POLL = 60.0
LICENSE_WAIT = 1800.0
STARTS = list(range(N_PHASES))  # every starting phase, 00..90
VERBOSE = os.environ.get("RS4DDD_VERBOSE") == "1"


def log(message):
    """Verbose detail to stderr (the CT copy copied from the batch logs through it)."""
    if VERBOSE:
        print("[4DDD start phases] %s" % message, file=sys.stderr)


# Machine override, as scripts/rs_4ddd_batch.py and scripts/rs_machine_override.py (a plan on a deprecated machine
# version is refused at ComputeDose: "Machine not found in database.", 2026-12-01).
# Per machine type (the tag in its name, matched like corpus/RS_scripts_ex/CHART_QA_2026.py: "G2" in name), its
# range shifter NAME and snouts (tools/probe_batch_failures.py, 2026-11-25: CreatePBSIonBeam(RangeShifter=...)
# takes the name; G1_LS lists SNOUT_DEG_S = 895f6df1-..., G2 SNOUT_DEG_S and SNOUT_DEG_B = 303eeb63-...). A beam
# keeps its range shifter on a machine of its own type that has it, else gets its target type's one here.
RANGE_SHIFTERS = {"G1": "SNOUT_DEG_S",   # "Small"
                  "G2": "SNOUT_DEG_B"}   # "Big"
MACHINE_SNOUTS = {"G1": ("Short", "Long"), "G2": ("Slide_in", "Slide_out")}
# Proposed for a deprecated beam set, by the machine type (machine_tag) of its machine: G1 -> G1, G2 -> G2
DEFAULT_MACHINES = {"G1": "G1_LS", "G2": "G2"}


# Functions copied from scripts/rs_4ddd_batch.py and scripts/4DDD.py (RayStation runs scripts as single files;
# tests/test_4ddd_start_phases.py checks that they stay the same)

def plan_name_filter(name):
    """QueryPlanInfo filter for the plan named exactly so: the filter is a regex (patients are matched with ^...$),
    and '1st-Lung' alone also matched '1st-Lung-261125' and its phase plans; plan_infos[0] was then another plan
    (2026-11-26: "The given key, '1st-Lung', is not present in the collection")."""
    return {'Name': '^' + re.escape(name) + '$'}


def layer_dose_rate(beam_mu, spot_spacing, weights, max_speed, dr_max):
    """Layer dose rate from the slowest-weighted spot, clipped to the machine limits."""
    rate = (beam_mu / spot_spacing) * max_speed * min(weights[1:])
    if rate > dr_max:
        return dr_max
    if rate < DR_MIN_LIMIT:
        return DR_MIN_LIMIT
    return rate


def phase_sort_beam(layers, beam_mu, period, start_phase, max_speed, dr_max_limit):
    """Phase index (0..9) of every spot from the accumulated beam-on time.

    layers: [(nominal_energy, spot_spacing, weights)] in delivery order.
    The first layer starts at start_phase; each next layer starts after the
    layer switching time from the phase of the previous layer's last spot.
    """
    phases = []
    phase_shift = start_phase
    for energy, spacing, weights in layers:
        if phases:
            phase_shift = (phases[-1][-1] + LAYER_SWITCHING_TIME * N_PHASES / period) % N_PHASES
        dr_max = dr_max_limit[round((energy - 70) / 0.4)]
        rate = layer_dose_rate(beam_mu, spacing, weights, max_speed, dr_max)
        beam_on = np.round(beam_mu * np.asarray(weights, dtype=float) / rate, 4)
        t = (np.add.accumulate(beam_on) + phase_shift * period / N_PHASES) % period
        phases.append(np.floor(N_PHASES * t / period).astype(np.int32))
    return phases


def spots_to_remove(layer_phases, phase):
    """Spot indices to remove for one phase, or None when the layer must be deleted.

    A layer with two or fewer spots in the phase is deleted. The first spot is
    the line start point and is kept even when it belongs to another phase.
    """
    remove = [i for i, p in enumerate(layer_phases) if p != phase]
    if len(layer_phases) - len(remove) <= 2:
        return None
    return remove[1:] if remove and remove[0] == 0 else remove


def fix_line_start(positions):
    """Reset the line start point when its segment is longer than the next one.

    positions: [{'x', 'y'}]; returns (positions, changed).
    """
    p0, p1, p2 = positions[0], positions[1], positions[2]
    dx0, dy0 = p1['x'] - p0['x'], p1['y'] - p0['y']
    dx1, dy1 = p2['x'] - p1['x'], p2['y'] - p1['y']
    if math.hypot(dx0, dy0) - math.hypot(dx1, dy1) <= 0.0001:
        return positions, False
    if abs(dx1) < 0.0001:
        start = {'x': p1['x'], 'y': p1['y'] - dy1}
    elif abs(dy1) < 0.0001:
        start = {'x': p1['x'] - dx1, 'y': p1['y']}
    else:
        return positions, False
    return [start] + positions[1:], True


def kept_layer(layer_phases, positions, phase):
    """(spot indices removed or None when the layer is deleted (spots_to_remove), the kept spots' indices, their
    positions after fix_line_start, whether the start was moved) of one layer in one phase."""
    remove = spots_to_remove(layer_phases, phase)
    if remove is None:
        return None, [], [], False
    removed = set(remove)
    kept = [i for i in range(len(layer_phases)) if i not in removed]
    points, changed = fix_line_start([positions[i] for i in kept])
    return remove, kept, points, changed


def lowest_line_weight(beam_mu, weights, indices, points):
    """Fewest MU per cm of the weighted segments of the spots indices at points (a spot's MU, BeamMU x weight, is
    delivered on the segment that ends at it); inf when none."""
    lowest = math.inf
    for j in range(1, len(indices)):
        length = math.hypot(points[j]['x'] - points[j - 1]['x'], points[j]['y'] - points[j - 1]['y'])
        if weights[indices[j]] > 0 and length > 0:
            lowest = min(lowest, beam_mu * weights[indices[j]] / length)
    return lowest


def check_phases(beams, spot_phases, max_speed, phase_names):
    """What spot removal will leave in each phase, from the source spots (no RayStation call): (beams with no layer
    left, as 'phase: beam'; one line per phase with findings). Findings: layers whose kept spots are not one run
    (a gap is bridged by one segment), line starts fix_line_start cannot move (not along x or y), and the weighted
    segment with the fewest MU per cm when below DR_MIN_LIMIT / max_speed (the slowest dose rate at the fastest
    scan), with the source's lowest for comparison. Assumes the phase plans keep each spot's MU (probe R11 checks)."""
    limit = DR_MIN_LIMIT / max_speed
    empty, lines = [], []
    for phase_name in phase_names:
        phase = phase_index_of(phase_name)
        split = unfixed = 0
        low = (math.inf, "", 0)
        for (name, mu, layers), beam_phases in zip(beams, spot_phases):
            n_layers = 0
            for k, ((_, _, weights, positions), layer_phases) in enumerate(zip(layers, beam_phases)):
                remove, kept, points, changed = kept_layer(layer_phases, positions, phase)
                if remove is None:
                    continue
                n_layers += 1
                split += any(b - a > 1 for a, b in zip(kept[1:], kept[2:]))
                first = math.hypot(points[1]['x'] - points[0]['x'], points[1]['y'] - points[0]['y'])
                second = math.hypot(points[2]['x'] - points[1]['x'], points[2]['y'] - points[1]['y'])
                unfixed += kept[1] > 1 and not changed and first - second > 0.0001
                low = min(low, (lowest_line_weight(mu, weights, kept, points), name, k + 1))
            if not n_layers:
                empty.append("%s: %s" % (phase_name, name))
        if split or unfixed or low[0] < limit:
            lines.append("phase %s: %d layers split, %d line starts not moved%s" % (
                phase_name, split, unfixed, ", lowest %.2e MU/cm (beam %s layer %d) below %.2e" % (low + (limit,))
                if low[0] < limit else ""))
    if lines:
        source_low = min((lowest_line_weight(mu, weights, range(len(weights)), points), name, k + 1)
                         for name, mu, layers in beams for k, (_, _, weights, points) in enumerate(layers))
        lines.append("source lowest %.2e MU/cm (beam %s layer %d), limit %.2e (%.1f MU/s at %.0f cm/s)"
                     % (source_low + (limit, DR_MIN_LIMIT, max_speed)))
    return empty, lines


def with_gap_fill(kept, points, weights, positions, fill):
    """Kept spots (indices kept, their points and source weights) with a filler spot at the removed spot before each
    gap between kept spots after the line start, weighted fill (weight per cm) x the length of the segment that
    crosses the gap, and the line start at the removed spot before the first kept one (fix_line_start's point when
    it moves the start along x or y; also when it cannot): (points, weights, indices of the filler spots). The spot
    after a gap is then delivered on its own segment, as in the source, where RemoveSpots joins the runs with one
    segment that spreads its MU over the gap and can fall below the line weight limit ("line weights are outside
    machine limits", 6 patients, 2026-11-26). A weight-0 filler was refused too: RayStation takes weight 0 only as
    a line start (tools/probe_phase_rebuild.py, 2026-11-26)."""
    start = positions[kept[1] - 1] if kept[1] - kept[0] > 1 else points[0]
    out_points, out_weights, fillers = [start], [weights[0]], []
    for k in range(1, len(kept)):
        if k > 1 and kept[k] - kept[k - 1] > 1:
            before, last = positions[kept[k] - 1], out_points[-1]
            fillers.append(len(out_points))
            out_points.append(before)
            out_weights.append(fill * math.hypot(before[0] - last[0], before[1] - last[1]))
        out_points.append(points[k])
        out_weights.append(weights[k])
    return out_points, out_weights, fillers


def fill_layers(layers, layer_phases, phase, margin):
    """Per layer of one beam (sort_spots' [(energy, spacing, weights, positions [{'x', 'y'}])]) in one phase: None
    when spot removal deletes it (kept_layer), else (energy, points [(x, y)], weights, filler indices) with
    with_gap_fill's fillers at margin x the layer's own fewest weight per cm (lowest_line_weight; none weighted: 0).
    Per layer, not the source's fewest over all beams: such a filler, far lighter than the rest of its layer,
    widened the layer's MU per cm range past the machine's scan speeds ("line scanning speeds are smaller than
    machine limit", rs_4ddd_start_phases.py 2026-12-01: beam 1G180 layers at 279-326x, the source's at most 132x);
    with fillers inside the layer's own range, the kept segments being the source's, a phase layer spans no wider a
    range than its source layer."""
    out = []
    for (energy, _, weights, positions), spot_phases in zip(layers, layer_phases):
        remove, kept, kept_points, _ = kept_layer(spot_phases, positions, phase)
        if remove is None:
            out.append(None)
            continue
        low = lowest_line_weight(1.0, weights, range(len(weights)), positions)
        out.append((energy,) + with_gap_fill(kept, [(q['x'], q['y']) for q in kept_points], [weights[i] for i in kept],
                                             [(q['x'], q['y']) for q in positions],
                                             margin * low if math.isfinite(low) else 0.0))
    return out


def layer_weights(weights_per_layer):
    """The SpotWeights to send per layer so that the rebuilt layers get these weights (per layer, in order).

    CreatePBSIonSegment gives a new layer the weight sum of the previous layer times the sum of the
    weights sent, keeps the ratios within the layer, and normalizes the beam to 1 (RayStation,
    2026-11-23, tools/probe_layer_copy.py: layer k / layer k-1 = sum sent for layer k, e.g.
    0.00874606 / 0.991159 = 0.008824 for 1st-Lung beam 1G045). So the first layer is sent as is and
    each later one divided by the weight sum of the layer before it."""
    sent, previous = [], None
    for weights in weights_per_layer:
        weights = list(weights)
        sent.append(weights if previous is None else [w / previous for w in weights])
        previous = sum(weights)
    return sent


def adjust_line_segments(points, shortest, tolerance=LINE_SEGMENT_TOLERANCE):
    """Spot points [(x, y)] of a line-scanning layer, changed so that no line segment length is a multiple
    of the minimum scan length `shortest` (RayStation before v2025 refuses such layers when they are
    created by script). As in RaySearch's line segment adjustment script, each segment becomes
    `tolerance` shorter, and a segment of the shortest length `tolerance` longer; later points follow. A segment
    that this would turn into a multiple (one adjusted before, e.g. 0.2003 cm) changes the other way instead.
    Unchanged when shortest is None or no segment is such a multiple."""
    def multiple(length):
        count = round(length / shortest)
        return count >= 1 and abs(length - count * shortest) < 1e-6

    lengths = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:])]
    if shortest is None or not any(multiple(length) for length in lengths):
        return list(points)
    adjusted = [points[0]]
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        eps = -tolerance if abs(length - shortest) < tolerance / 2 else tolerance
        if multiple(length - eps):  # e.g. 0.2003 cm, already adjusted once: shortening would make it 0.2 again
            eps = -eps
        scale = 1 - eps / length if length else 1.0
        adjusted.append((adjusted[-1][0] + scale * (b[0] - a[0]), adjusted[-1][1] + scale * (b[1] - a[1])))
    return adjusted


def optional(obj, name):
    """obj.name, or None when obj has no such attribute. RayStation objects raise KeyError, not
    AttributeError, for a missing one (seen by tools/probe_rs_setters.py), so getattr's default fails."""
    try:
        return getattr(obj, name)
    except (AttributeError, KeyError):
        return None


def phase_index_of(exam_name):
    """Phase index 0..9 from a 4DCT phase name such as '00%', '10% Ex', 'CT 4D 30%', '0', '00-250430' (leading
    phase) or '261110-10' (trailing phase after the 4DCT's tag), also of its CT copy ('261110-10-copied'). The
    first of these readings that gives 00..90 is taken."""
    base = re.sub(r"%s(?: \d+)?$" % re.escape(CT_COPY_SUFFIX), "", exam_name)
    for match in (re.search(r"(\d+)\s*%", base), re.match(r"(\d+)", base), re.search(r"-(\d{1,2})$", base)):
        value = int(match.group(1)) if match else -1
        if value % 10 == 0 and 0 <= value < 10 * N_PHASES:
            return value // 10
    raise ValueError("Cannot read the respiratory phase (00..90) from examination name %r" % exam_name)


def phase_group_problem(exam_names):
    """'' when the examination names are the phases 00..90 once each, else the reason."""
    try:
        phases = sorted(phase_index_of(name) for name in exam_names)
    except ValueError as error:
        return str(error)
    if phases != list(range(N_PHASES)):
        return "4DCT group needs phases 00..90 once each, has: %s" % ", ".join(exam_names)
    return ""


def registers_phases(case, group, ref_exam, phase_exams):
    """True when the registrations <group>1 .. <group>N each connect ref_exam with the phase of the same number, as
    CreateHybridDeformableRegistrationGroup made them for accumulate_4ddd. MapDose refuses any other registration
    ("The examination of the dose distribution does not match the structure registration examination.", 2026-11-25:
    a 4DD_HDR group of an earlier run on other examinations). Registrations whose examinations cannot be read
    (FromExamination/ToExamination, as RaySearch's sg5_dicom_export.py reads them) do not count."""
    registrations = {r.Name: r for r in case.StructureRegistrations}
    for i, exam_name in enumerate(phase_exams):
        registration = registrations.get(group + str(i + 1))
        names = {optional(optional(registration, k), "Name") for k in ("FromExamination", "ToExamination")}
        if names != {ref_exam, exam_name}:
            return False
    return True


def dir_group(case, ref_exam, phase_exams, copied):
    """Name of the deformable registration group for the phases: the first of DIR_GROUP, DIR_GROUP_2, ... (with
    copied phase CTs DIR_GROUP_copied, DIR_GROUP_copied2, ...) that no registration uses yet or whose registrations
    are those of ref_exam and phase_exams (registers_phases: reused)."""
    names = {r.Name for r in case.StructureRegistrations}
    base = DIR_GROUP + "_copied" if copied else DIR_GROUP
    group, number = base, 2
    while group + "1" in names and not registers_phases(case, group, ref_exam, phase_exams):
        group, number = "%s%s%d" % (base, "" if copied else "_", number), number + 1  # <group>1 .. <group>10
    return group


def register_phases(case, ref_exam, phase_exams, group=DIR_GROUP):
    """Make the registration group (dir_group) unless an earlier run made it."""
    if group + "1" in {r.Name for r in case.StructureRegistrations}:
        return
    case.PatientModel.CreateHybridDeformableRegistrationGroup(
        RegistrationGroupName=group, ReferenceExaminationName=ref_exam,
        TargetExaminationNames=phase_exams, ControllingRoiNames=[], ControllingPoiNames=[],
        FocusRoiNames=[], AlgorithmSettings=DIR_SETTINGS)


def evaluation_doses_on(case, exam_name):
    evaluations = case.TreatmentDelivery.FractionEvaluations
    if not len(evaluations):
        return []
    for dose_on_exam in evaluations[0].DoseOnExaminations:
        if dose_on_exam.OnExamination.Name == exam_name:
            return list(dose_on_exam.DoseEvaluations)
    return []

def licensed(call, detail):
    """call(), tried again every LICENSE_POLL s while RayStation refuses it for want of a free license
    (LICENSE_BUSY), up to LICENSE_WAIT s; then that error is raised. RayStation checks the license before the
    action, so a refused call makes nothing. detail(text) logs each wait (Run.set_detail: Stop takes effect there,
    so within LICENSE_POLL s)."""
    waited = 0.0
    while True:
        try:
            return call()
        except Exception as error:
            if LICENSE_BUSY not in str(error) or waited >= LICENSE_WAIT:
                raise
        detail("no license free, trying again in %.0f s (%.0f of %.0f s waited)"
               % (LICENSE_POLL, waited, LICENSE_WAIT))
        time.sleep(LICENSE_POLL)
        waited += LICENSE_POLL


def read_layers(beam_set):
    """[(beam name, BeamMU, [(energy, spacing, weights, positions [{'x', 'y'}])])] of beam_set, each layer read once."""
    beams = []
    for beam in beam_set.Beams:
        layers = [(s.NominalEnergy, s.Spots.SpotGridSpacing, list(s.Spots.Weights),
                   [{'x': q.x, 'y': q.y} for q in s.Spots.Positions]) for s in beam.Segments]
        beams.append((beam.Name, beam.BeamMU, layers))
    return beams


def machine_of(beam_set):
    """{'name', 'shortest' (minimum line scan length, cm), 'range_shifters' {RangeShifterId: Name}} of the beam set's
    machine; the scan length as RaySearch's line segment adjustment script computes it."""
    name = beam_set.MachineReference.MachineName
    machine = get_current("MachineDB").GetTreatmentMachine(machineName=name, lockMode=None)
    scanning = machine.BeamQualities[0].ScanningProperties
    return {'name': name, 'shortest': scanning.BeamScanningMaximumSpeed[0] * scanning.SpotDeliveryTimeResolution * 100,
            'range_shifters': {str(r.RangeShifterId): str(r.Name) for r in machine.RangeShifters}}


def commissioned_machines(machine_db):
    """Names of the commissioned ion machines, sorted."""
    return sorted(str(info["Name"]) for info in machine_db.QueryCommissionedMachineInfo(Filter={'IsIonMachine': True}))


def machine_problem(machine_db, reference, commissioned, current_times=None):
    """'' when a beam set's machine reference is the current commissioned version, else why not.

    GetTreatmentMachine returns the non-deprecated version of a name when there
    is one, so a different commissioning time means the plan uses an older one.
    current_times {machine: its CommissionTime}, when given, keeps that time, so
    each machine is loaded once for all beam sets (and patients) checked with it.
    """
    if reference.MachineName not in commissioned:
        return "deprecated or removed"
    planned = optional(reference, "CommissioningTime")
    times = {} if current_times is None else current_times
    if reference.MachineName not in times:
        times[reference.MachineName] = optional(
            machine_db.GetTreatmentMachine(machineName=reference.MachineName, lockMode=None), "CommissionTime")
    current = times[reference.MachineName]
    if planned is not None and current is not None and str(planned) != str(current):
        return "deprecated version"
    return ""


def proposed_machine(machine, problem, commissioned, defaults=DEFAULT_MACHINES):
    """Target proposed for a beam set: '' (keep its machine) unless that machine is deprecated; then the
    default machine of its type (defaults, keyed by machine_tag: G1 -> G1_LS, G2 -> G2) when commissioned, else
    the current version of the same machine when commissioned, else '' (the user must choose)."""
    if not problem:
        return ""
    default = defaults.get(machine_tag(machine))
    if default in commissioned:
        return default
    return machine if machine in commissioned else ""


def feasibility(beam_set, machines):
    """{machine: '' when RayStation can change the beam set to it, else why not}. A machine whose
    MachineFeasibilityTest call fails is left out (not checked) and the failure is printed."""
    result = {}
    for name in machines:
        try:
            result[name] = beam_set.MachineFeasibilityTest(TreatmentMachineName=name) or ""
        except Exception as error:
            print("machine override: MachineFeasibilityTest(%s) on beam set %s failed: %s"
                  % (name, beam_set.DicomPlanLabel, error), file=sys.stderr)
    return result


def machine_tag(machine_name):
    """'G1' or 'G2' when that tag is in the machine name, else None (no range shifter or snout rules)."""
    return next((tag for tag in RANGE_SHIFTERS if tag in machine_name), None)


def machine_rules(machine_db, machine_name):
    """What a copy to machine_name must respect: {"name", "collimator": (lowest, highest) supported angle,
    "shortest_line": minimum line scan length in cm or None, "range_shifters": {RangeShifterId: Name}}.

    The angles come from the machine's SupportedCollimatorAngles (x = lowest,
    y = highest; 0..360 = any). The minimum scan length is maximum scanning
    speed x spot delivery time resolution x 100, as in RaySearch's line segment
    adjustment script (speed in m/s; RayStation v2025 changes the unit to cm/s).
    """
    machine = machine_db.GetTreatmentMachine(machineName=machine_name, lockMode=None)
    angles = optional(machine, "SupportedCollimatorAngles")
    scanning = machine.BeamQualities[0].ScanningProperties
    shortest = None
    if scanning is not None:
        shortest = scanning.BeamScanningMaximumSpeed[0] * scanning.SpotDeliveryTimeResolution * 100
    return {"name": machine_name, "collimator": (float(angles['x']), float(angles['y'])) if angles else (0.0, 360.0),
            "shortest_line": shortest,
            "range_shifters": {str(r.RangeShifterId): str(r.Name) for r in optional(machine, "RangeShifters") or []}}


def range_shifter_name(beam_set, beam, rules):
    """Name to pass as CreatePBSIonBeam(RangeShifter=...) for beam on the machine of rules, None without one.
    The beam keeps its range shifter when the target is of the source machine's type and has it (a newer
    version of the same machine); otherwise it gets the target type's RANGE_SHIFTERS name."""
    if beam.RangeShifterId is None:
        return None
    tag = machine_tag(rules["name"])
    if tag == machine_tag(beam_set.MachineReference.MachineName):
        kept = rules["range_shifters"].get(str(beam.RangeShifterId))
        if kept:
            return kept
    return RANGE_SHIFTERS.get(tag)


def collimator_allowed(angle, limits):
    """True when the collimator angle lies in the supported (lowest, highest) range (360 counts as 0)."""
    lowest, highest = limits
    if highest - lowest >= 360 - 1e-3:
        return True
    angle %= 360
    if angle > 360 - 1e-3:
        angle = 0.0
    return lowest - 1e-3 <= angle <= highest + 1e-3


def uses_aperture(beam):
    """True when the beam has a block, or MLC leaves in the field (first leaf beyond -9 cm, the
    CHART_QA_2026 check)."""
    if beam.Blocks:
        return True
    leaves = beam.Segments[0].LeafPositions if len(beam.Segments) else None
    return leaves is not None and len(leaves) > 0 and len(leaves[0]) > 0 and leaves[0][0] > -9


def beam_facts(beam_set):
    """Per beam what rebuild_problems checks, read from RayStation once for any number of machines: (name,
    snout, has a range shifter, has a block or MLC, number of the first layer without spot weight before
    another layer or 0)."""
    facts = []
    for beam in beam_set.Beams:
        layers = list(beam.Segments)[:-1]
        empty = next((j for j, s in enumerate(layers, start=1) if not sum(s.Spots.Weights)), 0)
        facts.append((beam.Name, beam.SnoutId, beam.RangeShifterId is not None, uses_aperture(beam), empty))
    return facts


def rebuild_problems(beam_set, machine_name, facts=None):
    """Why beams of beam_set cannot be rebuilt on machine_name ([] when all can): a snout the machine lacks
    (MACHINE_SNOUTS), a block or MLC (a rebuilt beam has no aperture), a range shifter when the machine has
    none in RANGE_SHIFTERS, or a layer without weight before another layer (layer_weights divides by it).
    Only the machine's name is needed; facts (beam_facts of beam_set) saves reading the beams again."""
    tag = machine_tag(machine_name)
    problems = []
    for name, snout, range_shifter, aperture, empty in facts or beam_facts(beam_set):
        if tag in MACHINE_SNOUTS and snout not in MACHINE_SNOUTS[tag]:
            problems.append("beam %s: snout %s is not a snout of %s (%s); convert it by hand"
                            % (name, snout, machine_name, ", ".join(MACHINE_SNOUTS[tag])))
        if aperture:
            problems.append("beam %s has a block or MLC, which a rebuilt beam cannot carry; convert it by hand" % name)
        if range_shifter and tag not in RANGE_SHIFTERS:
            problems.append("beam %s has a range shifter but RANGE_SHIFTERS has none for %s" % (name, machine_name))
        if empty:
            problems.append("beam %s: layer %d has no spot weight; convert it by hand" % (name, empty))
    return problems


def angle_changes(beam_set, rules):
    """'<beam> (collimator <old> -> <new>)' for the beams whose angle the machine of rules does not support."""
    return ["%s (collimator %g -> %g)" % (b.Name, b.InitialCollimatorAngle, rebuild_angle(b, rules))
            for b in beam_set.Beams if not collimator_allowed(b.InitialCollimatorAngle, rules["collimator"])]


def rebuild_angle(beam, rules):
    """Collimator angle of a rebuilt beam: its own when supported, else the lowest supported angle."""
    angle = beam.InitialCollimatorAngle
    return angle if collimator_allowed(angle, rules["collimator"]) else rules["collimator"][0]


def rebuild_beam(copy_set, beam_set, beam, rules, layer_done=None):
    """Recreate beam of beam_set in copy_set (rebuild_beam_layers) with all of its layers and its MU. Returns (the
    source's spot points, the points sent), per layer; the source positions are read once."""
    layers = list(beam.Segments)
    read = [[(p.x, p.y) for p in layer.Spots.Positions] for layer in layers]
    sent = rebuild_beam_layers(copy_set, beam_set, beam, rules, [
        (layer.NominalEnergy, points, list(layer.Spots.Weights)) for layer, points in zip(layers, read)],
        beam.BeamMU, layer_done)
    return read, sent


def rebuild_beam_layers(copy_set, beam_set, beam, rules, layers, beam_mu, layer_done=None):
    """Make beam of beam_set again in copy_set at rebuild_angle, with gantry and couch angles, isocenter, snout,
    snout position and spot tune, a range shifter by range_shifter_name, BeamMU beam_mu and layers [(energy,
    spot points [(x, y)], spot weights)] (weights sent as layer_weights, points after adjust_line_segments).
    Calls layer_done(layer number, layer count) after each layer. Returns the points sent, per layer."""
    new = copy_set.CreatePBSIonBeam(
        ArcRotationDirection="None", ArcStopGantryAngle=None, SnoutId=beam.SnoutId,
        SpotTuneId=beam.Segments[0].Spots.SpotTuneId,
        RangeShifter=range_shifter_name(beam_set, beam, rules),
        MinimumAirGap=None, MetersetRateSetting="",
        IsocenterData=beam_set.GetIsocenterData(Name=beam.Isocenter.Annotation.Name),
        Name=beam.Name, Description=beam.Description, GantryAngle=beam.GantryAngle,
        CouchRotationAngle=beam.CouchRotationAngle, CouchPitchAngle=beam.CouchPitchAngle,
        CouchRollAngle=beam.CouchRollAngle, CollimatorAngle=rebuild_angle(beam, rules))
    sent = []
    for j, ((energy, points, _), weights) in enumerate(zip(layers, layer_weights([w for _, _, w in layers])),
                                                       start=1):
        # AddEnergyLayerWithSpots: "not supported for machines with mlc"
        points = adjust_line_segments(points, rules["shortest_line"])
        new.CreatePBSIonSegment(NominalEnergy=energy, SpotPositions=[{'x': x, 'y': y} for x, y in points],
                                SpotWeights=weights)
        sent.append(points)
        if layer_done:
            layer_done(j, len(layers))
    new.EditSnoutPosition(SnoutPosition=beam.SnoutPosition)
    new.BeamMU = beam_mu
    return sent


def beam_layout(beam, points=None):
    """(MU, snout, has a range shifter, per layer (energy, layer weight, spot positions, spot weights)) of a
    beam; points replaces the spot positions per layer (the positions sent for a rebuilt beam).

    The stored spot weights themselves are compared: clinical scripts take a spot's MU as BeamMU x its
    weight (4DDD, CHART_QA_2026), and a layer's RelativeWeight is the sum of its weights. A copy whose
    layers RayStation normalized to themselves (seen: 0.066262 for a source weight of 0.000528) is a
    different plan: saved once, it put nearly all weight in its first layers. The spot spacing is left
    out: it is set by optimization, RayStation refuses setting it ("cannot be mutated directly") and
    CreatePBSIonSegment refuses SpotSpacing with SpotPositions; spacing_changes reports it."""
    points = points or [[(p.x, p.y) for p in s.Spots.Positions] for s in beam.Segments]
    return (round(beam.BeamMU, 4), beam.SnoutId, beam.RangeShifterId is not None,
            [(round(s.NominalEnergy, 3), s.RelativeWeight, [(round(x, 4), round(y, 4)) for x, y in layer_points],
              list(s.Spots.Weights)) for s, layer_points in zip(beam.Segments, points)])


def same(value, copy_value):
    """Equal, numbers to a relative 1e-6 (an absolute 1e-9 near zero), lists item by item."""
    if isinstance(value, float):
        return math.isclose(value, copy_value, rel_tol=1e-6, abs_tol=1e-9)
    if isinstance(value, list):
        return len(value) == len(copy_value) and all(same(a, b) for a, b in zip(value, copy_value))
    return value == copy_value


def layout_difference(source, copy):
    """'' when two lists of beam_layout results match, else the first difference."""
    if len(copy) != len(source):
        return "%d beams instead of %d" % (len(copy), len(source))
    for k, (beam, copy_beam) in enumerate(zip(source, copy), start=1):
        for item, value, copy_value in zip(("MU", "snout", "range shifter"), beam[:3], copy_beam[:3]):
            if not same(value, copy_value):
                return "beam %d: %s %s instead of %s" % (k, item, copy_value, value)
        layers, copy_layers = beam[3], copy_beam[3]
        if len(copy_layers) != len(layers):
            return "beam %d: %d energy layers instead of %d" % (k, len(copy_layers), len(layers))
        for j, (layer, copy_layer) in enumerate(zip(layers, copy_layers), start=1):
            found = [item_difference(item, value, copy_value) for item, value, copy_value in
                     zip(("energy", "layer weight", "spot positions", "spot weights"), layer, copy_layer)
                     if not same(value, copy_value)]
            if found:
                return "beam %d layer %d: %s" % (k, j, "; ".join(found))
    return ""


def item_difference(item, value, copy_value):
    """'<item> <copy> instead of <source>', for a spot list the first differing spot."""
    if not isinstance(value, list):
        return "%s %.6g instead of %.6g" % (item, copy_value, value) if isinstance(value, float) else \
            "%s %s instead of %s" % (item, copy_value, value)
    if len(copy_value) != len(value):
        return "%s: %d spots instead of %d" % (item, len(copy_value), len(value))
    i, a, b = next((i, a, b) for i, (a, b) in enumerate(zip(value, copy_value), start=1) if not same(a, b))
    return "%s differ from spot %d (%s instead of %s)" % (item, i, "%.6g" % b if isinstance(b, float) else b,
                                                         "%.6g" % a if isinstance(a, float) else a)


def spacing_changes(beam_set, copy_set):
    """'' when every copied layer has its source's spot spacing (to 0.001 cm), else a note on how many
    layers differ, with the first one."""
    pairs = [(b.Name, j, s.Spots.SpotGridSpacing, c.Spots.SpotGridSpacing)
             for b, copy_beam in zip(beam_set.Beams, copy_set.Beams)
             for j, (s, c) in enumerate(zip(b.Segments, copy_beam.Segments), start=1)]
    changed = [p for p in pairs if round(p[2], 3) != round(p[3], 3)]
    if not changed:
        return ""
    name, j, value, copy_value = changed[0]
    return ("spot spacing differs in %d of %d layers (beam %s layer %d: %g instead of %g); 4DDD phase sorting "
            "reads it, so sort the original beam set" % (len(changed), len(pairs), name, j, copy_value, value))


def largest_shift(read, sent):
    """Largest distance [cm] between a beam's spot points (per layer, as rebuild_beam read them) and the points
    sent for its rebuilt copy."""
    return max([math.hypot(a[0] - b[0], a[1] - b[1]) for points, new in zip(read, sent)
                for a, b in zip(points, new)] or [0.0])


def copy_plan_to_machine(case, plan_name, exam_name, copies, machine_db, progress=None):
    """New plan plan_name on exam_name with a copy of each (beam set, machine, new beam set name) in copies,
    on the latest commissioned version of that machine; returns (plan, notes on the copies).
    progress(text, layers done, layer count), when given, is called as each beam starts and each
    layer is done, e.g. "1st-Lung: beam 1G045 (1/3), layer 5/47".

    CopyBeamsFromBeamSet refuses beams of another machine version ("The beam to
    copy must refer the same machine as the target Beam Set"), so every beam is
    rebuilt (rebuild_beam), in order. Nothing is created when rebuild_problems
    finds a beam that cannot be rebuilt. Raises when a copy differs from what
    was sent in MU, snout, range shifter presence, energy layers, spot positions
    or weights (a changed spot spacing is only noted); the new plan then stays
    in the case (no scripting call deletes a plan).
    """
    problems = ["%s: %s" % (bs.DicomPlanLabel, p) for bs, machine, _ in copies
                for p in rebuild_problems(bs, machine)]
    if problems:
        raise ValueError("; ".join(problems))
    rules = {machine: machine_rules(machine_db, machine) for _, machine, _ in copies}
    missing = []
    for bs, machine, _ in copies:
        shifters = rules[machine]["range_shifters"].values()
        for beam in bs.Beams:
            name = range_shifter_name(bs, beam, rules[machine])
            if beam.RangeShifterId is not None and name not in shifters:
                missing.append("%s: beam %s: range shifter %s is not on %s (%s)" % (
                    bs.DicomPlanLabel, beam.Name, name, machine, ", ".join(sorted(shifters)) or "none"))
    if missing:  # before anything is made
        raise ValueError("; ".join(missing))
    total = sum(len(beam.Segments) for beam_set, _, _ in copies for beam in beam_set.Beams)
    done = 0

    def report(text):
        if progress:
            progress(text, done, total)

    report("creating plan %s" % plan_name)
    plan = case.AddNewPlan(PlanName=plan_name, PlannedBy="", Comment="", ExaminationName=exam_name)
    notes = []
    for beam_set, machine_name, name in copies:
        target = rules[machine_name]
        copy_set = plan.AddNewBeamSet(
            Name=name, ExaminationName=exam_name, MachineName=machine_name, Modality=beam_set.Modality,
            TreatmentTechnique=TREATMENT_TECHNIQUES.get(beam_set.DeliveryTechnique, beam_set.DeliveryTechnique),
            PatientPosition=beam_set.PatientPosition,
            NumberOfFractions=beam_set.FractionationPattern.NumberOfFractions, CreateSetupBeams=False)
        expected, shift = [], 0.0
        beams = list(beam_set.Beams)
        for k, beam in enumerate(beams, start=1):
            label = "%s: beam %s (%d/%d)" % (beam_set.DicomPlanLabel, beam.Name, k, len(beams))

            def layer_done(j, count, label=label):
                nonlocal done
                done += 1
                report("%s, layer %d/%d" % (label, j, count))

            report(label)
            try:
                read, sent = rebuild_beam(copy_set, beam_set, beam, target, layer_done)
            except Exception as error:
                raise RuntimeError("beam %s of %s: %s" % (beam.Name, beam_set.DicomPlanLabel, error)) from error
            expected.append(beam_layout(beam, sent))
            shift = max(shift, largest_shift(read, sent))
        report("%s: checking the copy" % beam_set.DicomPlanLabel)
        difference = layout_difference(expected, [beam_layout(b) for b in copy_set.Beams])
        if difference:
            raise RuntimeError("the copy of beam set %s on machine %s differs from what was sent: %s"
                               % (beam_set.DicomPlanLabel, machine_name, difference))
        changes = angle_changes(beam_set, target)
        spacing = spacing_changes(beam_set, copy_set)
        notes.append("%s: %d beams rebuilt on %s%s; spots moved by up to %.4f mm by the line segment adjustment%s"
                     % (beam_set.DicomPlanLabel, len(expected), machine_name,
                        ", " + ", ".join(changes) if changes else "", 10 * shift, "; " + spacing if spacing else ""))
    return plan, notes


# CT copy, as the batch: phase CTs on an old conversion table are computed on copies (RayStation refused a CT
# without one: "No CT to density conversion table is selected for the image set.", tools/probe_mc_uncertainty.py)

def ct_imaging_systems(patient, machine_db):
    """(names, {name: commissioning time}) of the commissioned CT imaging systems, which hold the CT-to-density
    tables. The times are empty when GetCtImagingSystemsNameAndCommissionTime does not return a {name: time}
    dictionary (its help says only "a dictionary with names and commission times"); then only names are checked."""
    names = sorted(str(name) for name in patient.GetImagingSystemsNames())
    found = machine_db.GetCtImagingSystemsNameAndCommissionTime()
    try:
        times = {str(name): str(time) for name, time in found.items()}
    except (AttributeError, TypeError, ValueError):
        print("machine override: CT imaging system times not read from %r" % (found,), file=sys.stderr)
        times = {}
    log("commissioned CT imaging systems: %s; times: %s" % (", ".join(names), times))
    return names, times


def imaging_problem(exam, names, times):
    """'' when the CT's imaging system is a commissioned one in its current version, else why not."""
    reference = optional(exam.EquipmentInfo, "ImagingSystemReference")
    if reference is None:
        return "no imaging system"
    if reference.ImagingSystemName not in names:
        return "deprecated or removed"
    planned, current = optional(reference, "CommissioningTime"), times.get(reference.ImagingSystemName)
    if planned is not None and current is not None and str(planned) != current:
        return "deprecated version"
    return ""


def proposed_imaging_system(name, problem, names, default=DEFAULT_CT_TABLE):
    """Imaging system proposed for the copy of a CT: '' (keep the CT) when it has no problem, else default when
    commissioned, else the same system when commissioned, else the first commissioned one."""
    if not problem:
        return ""
    if default in names:
        return default
    return name if name in names else (names[0] if names else "")


def copied_name(name, taken):
    """'<name>-copied' (CT_COPY_SUFFIX), or with ' 2', ' 3', ... when that examination name is taken."""
    new = name + CT_COPY_SUFFIX
    number = 2
    while new in taken:
        new, number = "%s%s %d" % (name, CT_COPY_SUFFIX, number), number + 1
    return new


def remove_made_root(made_root):
    """Remove CT_EXPORT_ROOT when copy_examinations made it, and only while it is empty (os.rmdir), so nothing
    else is ever deleted; a failure is printed, not raised."""
    if made_root:
        try:
            os.rmdir(CT_EXPORT_ROOT)
        except OSError as error:
            print("machine override: %s not removed: %s" % (CT_EXPORT_ROOT, error), file=sys.stderr)


def copy_examinations(patient, case, copies, patient_db, clinic_db):
    """Copy each (examination, imaging system) of copies with that system as its CT-to-density table and the
    examination's ROI geometries; returns {examination name: copy name}, the copies named copied_name (e.g.
    Treatment-261111-copied; corpus/local_scripts/copy_CT.py renames its copy the same way).

    No scripting call copies an examination, so, as the clinical corpus/local_scripts/copy_CT.py does, each CT is exported
    anonymized (the site's default anonymization options, but never retaining UIDs, so RayStation gives the copy
    new UIDs and a new frame of reference) to a folder of its own in CT_EXPORT_ROOT (copy_CT.py's export folder,
    made first when missing; the folders, and CT_EXPORT_ROOT when made here, are removed after the import; an
    existing CT_EXPORT_ROOT is kept), imported into the case despite the anonymized PatientID, and registered to
    its original with an identity frame-of-reference registration, which CopyRoiGeometries uses. The patient is
    saved first (RayStation exports saved data only) and again right before each import: RayStation refuses an
    import while changes are unsaved ("State must be saved.", 2026-12-01, the first of ten phase CTs, after the save
    and the exports), and each import adds and renames an examination. It is saved once more at the end, so a saved
    copy is complete (registration, imaging system, ROI geometries) and a later run can use it; callers copy first,
    so nothing else they make is saved."""
    import shutil
    import tempfile
    options = clinic_db.GetSiteSettings().DicomSettings.DefaultAnonymizationOptions
    anonymization = {"Anonymize": True, "AnonymizedName": CT_COPY_ID, "AnonymizedID": CT_COPY_ID,
                     "RetainDates": options.RetainLongitudinalTemporalInformationFullDatesOption,
                     "RetainDeviceIdentity": options.RetainDeviceIdentityOption,
                     "RetainInstitutionIdentity": options.RetainInstitutionIdentityOption,
                     "RetainUIDs": False, "RetainSafePrivateAttributes": options.RetainSafePrivateOption}
    made_root, folders, names = False, [], {}
    try:
        if not os.path.isdir(CT_EXPORT_ROOT):
            os.mkdir(CT_EXPORT_ROOT)
            made_root = True
            log("made %s; it is removed after the import" % CT_EXPORT_ROOT)
        for _ in copies:
            folders.append(tempfile.mkdtemp(prefix="rs_ct_copy_%d_" % time.time(), dir=CT_EXPORT_ROOT))
        patient.Save()
        for folder, (exam, _) in zip(folders, copies):
            case.ScriptableDicomExport(ExportFolderPath=folder, AnonymizationSettings=anonymization,
                                       Examinations=[exam.Name], IgnorePreConditionWarnings=True)
        for folder, (exam, _) in zip(folders, copies):
            found = patient_db.QueryPatientsFromPath(Path=folder, SearchCriterias={"PatientID": CT_COPY_ID})
            if len(found) != 1:
                raise RuntimeError("the export of CT %s holds %d patients with ID %s, not one"
                                   % (exam.Name, len(found), CT_COPY_ID))
            series = [s for study in patient_db.QueryStudiesFromPath(Path=folder, SearchCriterias=found[0])
                      for s in patient_db.QuerySeriesFromPath(Path=folder, SearchCriterias=study)
                      if s["Modality"] == "CT"]
            before = {e.Name for e in case.Examinations}
            patient.Save()  # an import with unsaved changes is refused (see above)
            patient.ImportDataFromPath(Path=folder, SeriesOrInstances=series, CaseName=case.CaseName,
                                       AllowMismatchingPatientID=True)
            added = [e.Name for e in case.Examinations if e.Name not in before]
            if len(added) != 1:
                raise RuntimeError("the import of CT %s added %d examinations, not one: %s"
                                   % (exam.Name, len(added), ", ".join(added)))
            copy = case.Examinations[added[0]]
            copy.Name = copied_name(exam.Name, [e.Name for e in case.Examinations])  # rs-api: Case.Examinations[0] (as copy_CT.py)
            names[exam.Name] = copy.Name
    finally:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        remove_made_root(made_root)
    for exam, imaging_system in copies:
        copy = case.Examinations[names[exam.Name]]
        case.CreateNamedIdentityFrameOfReferenceRegistration(FromExaminationName=copy.Name,
                                                             ToExaminationName=exam.Name,
                                                             RegistrationName="%s identity" % copy.Name,
                                                             Description=None)
        case.SetFoRRegistrationMatrix(FromExaminationName=copy.Name, ToExaminationName=exam.Name,
                                      TransformationMatrix={"M%d%d" % (r, c): float(r == c)
                                                            for r in range(1, 5) for c in range(1, 5)})
        copy.EquipmentInfo.SetImagingSystemReference(ImagingSystemName=imaging_system)
        rois = [g.OfRoi.Name for g in case.PatientModel.StructureSets[exam.Name].RoiGeometries if g.HasContours()]
        if rois:
            # TargetExaminationNamesToSkipAddedReg is required (RayStation: "missing required arguments"), as in
            # copy_CT.py, 4DDD.py and rs_4ddd_batch.py: the identity frame-of-reference registration is used
            case.PatientModel.CopyRoiGeometries(SourceExamination=exam, TargetExaminationNames=[copy.Name],
                                                RoiNames=rois, ImageRegistrationNames=[],
                                                TargetExaminationNamesToSkipAddedReg=[copy.Name])
        log("CT %s copied to %s on %s with %d ROI geometries" % (exam.Name, copy.Name, imaging_system, len(rois)))
    patient.Save()
    return names


def copy_phase_cts(patient, case, phase_exams, table):
    """Phase CTs to compute on: each one whose conversion table is old (imaging_problem) replaced by a copy with
    table (copy_examinations: one save, then export and import, identity frame-of-reference registration to its
    original, ROI geometries), the current ones kept, in phase order."""
    machine_db = get_current("MachineDB")
    systems, times = ct_imaging_systems(patient, machine_db)
    if table not in systems:
        raise ValueError("CTTable %s is not a commissioned CT imaging system (%s)" % (table, ", ".join(systems)))
    old = [name for name in phase_exams if imaging_problem(case.Examinations[name], systems, times)]
    if not old:
        return list(phase_exams)
    copies = copy_examinations(patient, case, [(case.Examinations[name], table) for name in old],
                               get_current("PatientDB"), get_current("ClinicDB"))
    return [copies.get(name, name) for name in phase_exams]


# ----------------------------------------------------------------------------- the run (background thread)

def start_text(start):
    """'00'..'90' of a starting phase index."""
    return "%02d" % (10 * start)


def phase_plan_name(new_name, start, exam_name):
    """Phase plan of a starting phase on a phase CT: '<new plan>_S<start>_<phase CT>', e.g. 4DDD_S30_00-250430."""
    return "%s_S%s_%s" % (new_name, start_text(start), exam_name)


def start_dose_name(new_name, start):
    """Summed 4DDD of one starting phase: '<new plan>_S<start>', e.g. 4DDD_S30."""
    return "%s_S%s" % (new_name, start_text(start))


def mean_dose_name(new_name):
    """Mean of the 4DDDs of every starting phase: '<new plan>_mean'."""
    return new_name + "_mean"


def listed(items, separator=", ", shown=5):
    """The first `shown` items joined, and how many more."""
    more = len(items) - shown
    return separator.join(items[:shown]) + (" and %d more" % more if more > 0 else "")


def plan_named(case, name):
    return next(p for p in case.TreatmentPlans if p.Name == name)


def rebuild_phase_plan(case, beam_set, plan_name, exam_name, phase, beams, phase_beam, fill, machine):
    """scripts/4DDD.py's rebuild_phase_plan with the phase index given (phase_index_of) instead of read from the
    first two characters of exam_name: new plan plan_name on exam_name with a beam set like beam_set on its machine,
    every beam made again from its layers in phase with gap fillers (fill_layers; fill: their margin) and BeamMU
    keeping each spot's MU; returns (plan, fillers, MU they add)."""
    plan = case.AddNewPlan(PlanName=plan_name, PlannedBy="", Comment="", ExaminationName=exam_name)
    technique = beam_set.DeliveryTechnique
    new_set = plan.AddNewBeamSet(
        Name=beam_set.DicomPlanLabel, ExaminationName=exam_name, MachineName=machine['name'],
        Modality=beam_set.Modality, TreatmentTechnique=TREATMENT_TECHNIQUES.get(technique, technique),
        PatientPosition=beam_set.PatientPosition, NumberOfFractions=beam_set.FractionationPattern.NumberOfFractions,
        CreateSetupBeams=False)
    fillers, added = 0, 0.0
    for beam, (_, mu, layers), layer_phases in zip(beam_set.Beams, beams, phase_beam):
        kept = [layer for layer in fill_layers(layers, layer_phases, phase, fill) if layer is not None]
        new = new_set.CreatePBSIonBeam(
            ArcRotationDirection="None", ArcStopGantryAngle=None, SnoutId=beam.SnoutId,
            SpotTuneId=beam.Segments[0].Spots.SpotTuneId,
            RangeShifter=machine['range_shifters'].get(str(beam.RangeShifterId)) if beam.RangeShifterId is not None
            else None,
            MinimumAirGap=None, MetersetRateSetting="",
            IsocenterData=beam_set.GetIsocenterData(Name=beam.Isocenter.Annotation.Name),
            Name=beam.Name, Description=beam.Description, GantryAngle=beam.GantryAngle,
            CouchRotationAngle=beam.CouchRotationAngle, CouchPitchAngle=beam.CouchPitchAngle,
            CouchRollAngle=beam.CouchRollAngle, CollimatorAngle=beam.InitialCollimatorAngle)
        for (energy, points, _, _), weights in zip(kept, layer_weights([layer[2] for layer in kept])):
            new.CreatePBSIonSegment(NominalEnergy=energy, SpotPositions=[
                {'x': x, 'y': y} for x, y in adjust_line_segments(points, machine['shortest'])], SpotWeights=weights)
        new.EditSnoutPosition(SnoutPosition=beam.SnoutPosition)
        new.BeamMU = mu * sum(sum(layer[2]) for layer in kept)
        fillers += sum(len(layer[3]) for layer in kept)
        added += mu * sum(layer[2][i] for layer in kept for i in layer[3])
    new_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
    return plan, fillers, added


def remove_phase_spots(beam_set, phase_beam, phase):
    """scripts/4DDD.py's spot removal on an alternative plan's beam set: in each layer, last layer first, the spots
    of other phases are removed (spots_to_remove; a layer keeping two or fewer is deleted) and the line start is
    reset when its segment is longer than the next one (fix_line_start)."""
    for beam, layer_phases in zip(beam_set.Beams, phase_beam):
        for layer, spot_phases in reversed(list(zip(beam.Segments, layer_phases))):
            remove = spots_to_remove(spot_phases, phase)
            if remove is None:
                layer.RemoveEnergyLayer()
                continue
            if remove:
                layer.Spots.RemoveSpots(Indices=remove)
            positions, changed = fix_line_start([{'x': q.x, 'y': q.y} for q in layer.Spots.Positions])
            if changed:
                layer.Spots.Positions = positions


def limit_at(energies, values, energy):
    """A per-energy machine limit at energy: values[k] holds from energies[k] to energies[k + 1] (ScanningProperties
    list one energy more than values, RayStation's v2025 help); outside them the first or last value."""
    k = bisect.bisect_right(list(energies), energy) - 1
    values = list(values)
    return values[min(max(k, 0), len(values) - 1)]


def scan_limits(scanning):
    """{'speed': (energies, minimum, maximum cm/s), 'rate': (energies, minimum, maximum MU/s)} of a machine's
    ScanningProperties (speeds read in m/s, as BeamScanningMaximumSpeed[0] * 100 elsewhere), or None when a member
    cannot be read."""
    names = ("BeamScanningSpeedNominalEnergies", "BeamScanningMinimumSpeed", "BeamScanningMaximumSpeed",
             "DoseRateLimitNominalEnergies", "DoseRateMinimumLimit", "DoseRateMaximumLimit")
    values = [optional(scanning, name) for name in names]
    if any(value is None for value in values):
        return None
    e_speed, v_min, v_max, e_rate, r_min, r_max = (list(value) for value in values)
    return {'speed': (e_speed, [100 * v for v in v_min], [100 * v for v in v_max]), 'rate': (e_rate, r_min, r_max)}


def layer_scan_problem(mu, energy, points, weights, limits):
    """'' when one dose rate lets every weighted segment of a line-scanning layer be scanned within the machine's
    speeds and dose rates (limits: scan_limits), else the numbers. A segment of c MU per cm at dose rate R is scanned
    at R / c, so R must lie in [v_min x max c, v_max x min c] and in [R_min, R_max]: the model of layer_dose_rate and
    check_phases (DR_MIN_LIMIT / max speed), not RayStation's documented rule. points [(x, y)] cm, weights of BeamMU
    mu (a spot's MU on the segment that ends at it)."""
    per_cm = [mu * w / length for (a, b), w in zip(zip(points, points[1:]), weights[1:])
              for length in [math.hypot(b[0] - a[0], b[1] - a[1])] if w > 0 and length > 0]
    if not per_cm:
        return ""
    v_min, v_max = (limit_at(limits['speed'][0], values, energy) for values in limits['speed'][1:])
    r_min, r_max = (limit_at(limits['rate'][0], values, energy) for values in limits['rate'][1:])
    low, high = min(per_cm), max(per_cm)
    if max(r_min, v_min * high) <= min(r_max, v_max * low):
        return ""
    return ("%.3g-%.3g MU/cm (x%.0f) scans at %.3g-%.3g cm/s only from %.3g to %.3g MU/s; machine %.3g-%.3g MU/s"
            % (low, high, high / low, v_min, v_max, v_min * high, v_max * low, r_min, r_max))


def scan_problems(beams, phase_beam, phase_exams, limits, rebuilt):
    """layer_scan_problem of every layer of every phase plan of one starting phase, as the run makes them: rebuilt
    with gap fillers (fill_layers at FILL_MARGIN) or alternative plans after RemoveSpots (kept_layer); lines
    'phase CT: beam layer k (energy MeV): problem'."""
    lines = []
    for exam_name in phase_exams:
        phase = phase_index_of(exam_name)
        for (beam_name, mu, layers), layer_phases in zip(beams, phase_beam):
            for k, ((energy, _, weights, positions), spot_phases) in enumerate(zip(layers, layer_phases)):
                if rebuilt:
                    layer = fill_layers([layers[k]], [spot_phases], phase, FILL_MARGIN)[0]
                    if layer is None:
                        continue
                    points, kept_weights = layer[1], layer[2]
                else:
                    remove, kept, kept_points, _ = kept_layer(spot_phases, positions, phase)
                    if remove is None:
                        continue
                    points, kept_weights = [(q['x'], q['y']) for q in kept_points], [weights[i] for i in kept]
                problem = layer_scan_problem(mu, energy, points, kept_weights, limits)
                if problem:
                    lines.append("%s: %s layer %d (%g MeV): %s" % (exam_name, beam_name, k + 1, energy, problem))
    return lines


def reusable_copy(case, exam_name, systems, times):
    """The latest complete copy an earlier run made of exam_name (copy_examinations saves it complete: named
    copied_name, on a current conversion table, registered to its original by frame of reference), or None."""
    pattern = re.compile(re.escape(exam_name + CT_COPY_SUFFIX) + r"(?: (\d+))?$")
    frame = case.Examinations[exam_name].EquipmentInfo.FrameOfReference
    registered = {f for r in case.Registrations for f in (r.FromFrameOfReference, r.ToFrameOfReference)
                  if frame in (r.FromFrameOfReference, r.ToFrameOfReference)}
    found = [(int(match.group(1) or 1), exam.Name) for exam in case.Examinations
             for match in [pattern.match(exam.Name)]
             if match and exam.EquipmentInfo.FrameOfReference in registered - {frame}
             and not imaging_problem(exam, systems, times)]
    return max(found)[1] if found else None


def mc_uncertainty(beam_set):
    """Monte Carlo statistical uncertainty for phase beam sets without one (compute_dose): beam_set's, else the
    site's maximum for clinical ion doses (IonDefaultSettings), else None."""
    site = get_current("ClinicDB").GetSiteSettings()
    return (optional(optional(beam_set, "AccurateDoseAlgorithm"), "MCStatisticalUncertaintyForFinalDose")
            or optional(optional(site, "IonDefaultSettings"), "MaxStatisticalUncertaintyForClinicalIonDose"))


def compute_dose(beam_set, uncertainty):
    """ComputeDose as the batch, after giving beam_set the Monte Carlo statistical uncertainty `uncertainty` when it
    has none: RayStation refuses IonMonteCarlo without one ("Statistical uncertainty must be set in order to compute
    dose"), and a plan last computed with pencil beam has none (tools/probe_mc_uncertainty.py, 2026-12-01: the 2018
    1st-Lung source and its rebuild; the help lists the member as read only, but RayStation took the write)."""
    settings = beam_set.AccurateDoseAlgorithm
    if settings.MCStatisticalUncertaintyForFinalDose is None:
        settings.MCStatisticalUncertaintyForFinalDose = uncertainty
    beam_set.ComputeDose(ComputeBeamDoses=True, DoseAlgorithm=DOSE_ALGORITHM, ForceRecompute=True,
                         RunEntryValidation=True)


def prepare(case, plan_name, group_name, new_name, period, rebuild=False, starts=STARTS):
    """What the run needs, read before anything is made (the plan is loaded, nothing else changes): a dict of the
    source beam set, planning CT, phase CTs (in the 4DCT group's order), layers read once, the spot phases and
    whether a phase leaves a layer gap per starting phase, the gap fillers' MU per cm, whether such phases are
    rebuilt (rebuild) and the machine for them, the layers of the source and of each starting phase's phase plans that
    no dose rate scans within the machine's limits (layer_scan_problem; none when scan_limits cannot read them),
    check_phases' findings per starting phase (what RemoveSpots leaves:
    a phase below the line weight limit was refused in the batch, 2026-11-26), the Monte Carlo statistical uncertainty for phase beam sets without
    one (compute_dose: the source's, else the site's maximum for clinical ion doses), the phase CTs on an old
    conversion table (imaging_problem) that an earlier run copied (reusable_copy: used instead), and the others with
    the CT imaging system their copies get (proposed_imaging_system, as the batch's CTTable). A beam set on a deprecated machine version (machine_problem; its dose is refused: "Machine not found
    in database.", 2026-12-01) gets an override: the machine of its type (proposed_machine), on which run rebuilds
    the new plan as the batch does (copy_plan_to_machine); phase sorting then uses that machine's scanning
    properties, and MachineFeasibilityTest's message is kept as a warning. ValueError when the run cannot be done:
    a 4DCT group without phases 00..90 once each, a plan name taken (phase plans are named after the CT copies),
    no uncertainty to give, old phase CTs and no commissioned CT imaging system, layers without line spacing, a deprecated
    machine with no commissioned machine of its type or beams that cannot be rebuilt on it, or a phase in which a
    beam keeps no layer from some starting phase."""
    phase_exams = [item.Examination.Name for item in case.ExaminationGroups[group_name].Items]
    problem = phase_group_problem(phase_exams)
    if problem:
        raise ValueError(problem)
    machine_db = get_current("MachineDB")
    systems, times = ct_imaging_systems(get_current("Patient"), machine_db)
    old_cts = {e: imaging_problem(case.Examinations[e], systems, times) for e in phase_exams}
    old_cts = {e: why for e, why in old_cts.items() if why}
    reused = {e: reusable_copy(case, e, systems, times) for e in old_cts}
    reused = {e: copy for e, copy in reused.items() if copy}
    old_cts = {e: why for e, why in old_cts.items() if e not in reused}  # still to copy
    ct_table = ""
    if old_cts:
        first = next(iter(old_cts))
        reference = optional(case.Examinations[first].EquipmentInfo, "ImagingSystemReference")
        ct_table = proposed_imaging_system(optional(reference, "ImagingSystemName") or "", old_cts[first], systems)
        if not ct_table:
            raise ValueError("Phase CTs %s are on an old conversion table and no CT imaging system is commissioned"
                             % listed(sorted(old_cts)))
    exam_names = [e.Name for e in case.Examinations]
    dose_exams = [reused.get(e) or (copied_name(e, exam_names) if e in old_cts else e)  # as copy_examinations
                  for e in phase_exams]
    names = {p.Name for p in case.TreatmentPlans}
    taken = [n for n in [new_name] + [phase_plan_name(new_name, s, e) for s in starts for e in dose_exams]
             if n in names]
    if taken:  # RayStation scripting cannot delete a plan
        raise ValueError("Plans %s exist already; choose another new plan name" % listed(taken))
    case.LoadPlan(PlanInfo=case.QueryPlanInfo(Filter=plan_name_filter(plan_name))[0])
    beam_set = get_current('BeamSet')
    beams = read_layers(beam_set)
    unspaced = sum(1 for _, _, layers in beams for _, spacing, _, _ in layers if not spacing)
    if unspaced:
        raise ValueError("Beam set %s has %d energy layers without line spacing (rebuilt by script?); choose the "
                         "original plan" % (beam_set.DicomPlanLabel, unspaced))
    own = beam_set.MachineReference.MachineName
    commissioned = commissioned_machines(machine_db)
    problem = machine_problem(machine_db, beam_set.MachineReference, commissioned)
    override = proposed_machine(own, problem, commissioned)
    if problem and not override:
        raise ValueError("Machine %s of beam set %s is %s and no commissioned machine of its type (%s) can replace "
                         "it; convert the plan with rs_machine_override.py by hand"
                         % (own, beam_set.DicomPlanLabel, problem, ", ".join(commissioned) or "none"))
    problems = rebuild_problems(beam_set, override) if override else []
    if problems:
        raise ValueError("Machine %s of beam set %s is %s, but its beams cannot be rebuilt on %s: %s"
                         % (own, beam_set.DicomPlanLabel, problem, override, "; ".join(problems)))
    scanning = machine_db.GetTreatmentMachine(
        machineName=override or own, lockMode=None).BeamQualities[0].ScanningProperties
    max_speed, dr_max_limit = scanning.BeamScanningMaximumSpeed[0] * 100, scanning.DoseRateMaximumLimit
    exam_phases = [phase_index_of(e) for e in phase_exams]
    phases, gaps, empty, checks = {}, {}, [], {}
    for s in starts:
        phase_beam = [phase_sort_beam([layer[:3] for layer in layers], mu, period, s, max_speed, dr_max_limit)
                      for _, mu, layers in beams]
        checks[s] = check_phases(beams, phase_beam, max_speed, phase_exams)[1]
        has_gap = False
        for exam_name, phase in zip(phase_exams, exam_phases):
            for (beam_name, _, layers), layer_phases in zip(beams, phase_beam):
                kept = [layer for layer in fill_layers(layers, layer_phases, phase, 0.0) if layer is not None]
                if not kept:
                    empty.append("start %s, %s: %s" % (start_text(s), exam_name, beam_name))
                has_gap = has_gap or any(layer[3] for layer in kept)
        phases[s], gaps[s] = phase_beam, has_gap
    if empty:  # RayStation refuses a beam without MU ("All beams need to have non-zero MU.")
        raise ValueError("No layer left in %s; 4DDD cannot compute such a phase plan" % listed(empty, "; "))
    fill = FILL_MARGIN
    rebuilt = rebuild and any(gaps.values())
    limits = scan_limits(scanning)
    source_scan = [] if limits is None else [
        "%s layer %d (%g MeV): %s" % (name, k + 1, energy, problem) for name, mu, layers in beams
        for k, (energy, _, weights, positions) in enumerate(layers)
        for problem in [layer_scan_problem(mu, energy, [(q['x'], q['y']) for q in positions], weights, limits)]
        if problem]
    scans = {} if limits is None else {s: scan_problems(beams, phases[s], phase_exams, limits, rebuild and gaps[s])
                                       for s in starts}
    uncertainty = mc_uncertainty(beam_set)
    if not uncertainty:
        raise ValueError("Beam set %s has no Monte Carlo statistical uncertainty and the site settings give none; set "
                         "one in the plan" % beam_set.DicomPlanLabel)
    return {'beam_set': beam_set, 'template': beam_set, 'ref_exam': beam_set.GetPlanningExamination().Name,
            'phase_exams': phase_exams, 'exam_phases': exam_phases, 'beams': beams, 'phases': phases, 'gaps': gaps,
            'fill': fill,
            'rebuild': rebuild, 'machine': machine_of(beam_set) if rebuilt and not override else None,
            'machine_problem': problem, 'override': override,
            'feasibility': feasibility(beam_set, [override]).get(override, "") if override else "",
            'new_name': new_name, 'starts': list(starts), 'checks': checks, 'scan_limits': limits,
            'source_scan': source_scan, 'scans': scans, 'uncertainty': uncertainty,
            'old_cts': old_cts, 'reused_cts': reused, 'ct_table': ct_table}


class Progress:
    """Counts the run's steps and hands each one, before it starts, to send as a dict (the window shows it):
    stage, item of items in the stage, detail, the starting phase (None outside one), steps done of the total,
    steps done of the starting phase's, starting phases done and when the first began and the last ended."""

    def __init__(self, send, n_starts, ct_copy=False, clock=time.time):
        self.send, self.clock = send, clock
        self.per_start = 3 * N_PHASES + 1           # phase plans, doses, mappings, sum
        # CT copy, new plan, contours, registration, mean
        self.total = int(ct_copy) + 1 + N_PHASES + 1 + n_starts * self.per_start + 1
        self.done, self.start, self.start_done, self.starts_done = 0, None, 0, 0
        self.first_began = self.last_ended = None
        self.last = {}

    def step(self, stage, item, items, detail, start=None):
        if start != self.start:
            if self.start is not None:
                self.starts_done, self.last_ended = self.starts_done + 1, self.clock()
            if start is not None and self.first_began is None:
                self.first_began = self.clock()
            self.start, self.start_done = start, 0
        self.last = {'stage': stage, 'item': item, 'items': items, 'detail': detail, 'start': start,
                     'done': self.done, 'total': self.total, 'start_done': self.start_done,
                     'start_total': self.per_start, 'starts_done': self.starts_done,
                     'first_began': self.first_began, 'last_ended': self.last_ended}
        self.send(self.last)
        self.done += 1
        self.start_done += 1
        if item == 1:
            self.log("%s%s: %s" % ("" if start is None else "start %s, " % start_text(start), stage, detail))

    def log(self, text):
        self.send({'log': text})


def make_phase_plans(case, job, start, progress):
    """The ten phase plans of one starting phase, in the 4DCT group's order, each yielded as soon as it is made (run
    computes its dose before the next is made, so a refused dose stops the run after one phase plan, not ten as on
    2026-11-30 and 2026-12-01): rebuilt with gap fillers when job
    rebuilds and a phase leaves a layer gap, else alternative plans of the new plan with RemoveSpots (as the original
    4DDD.py: the runs a gap leaves are joined by one segment). A rebuilt plan takes its beams' settings from
    job['template'] (the source beam set, or its copy on the override machine) and the spots from the source."""
    names = [phase_plan_name(job['new_name'], start, e) for e in job['phase_exams']]
    phase_beam = job['phases'][start]
    items = list(zip(job['phase_exams'], job['exam_phases'], names))
    if job['rebuild'] and job['gaps'][start]:
        for i, (exam_name, phase, name) in enumerate(items):
            progress.step("Phase plans", i + 1, len(items), "rebuild %s" % name, start)
            _, fillers, added = rebuild_phase_plan(case, job['template'], name, exam_name, phase, job['beams'],
                                                   phase_beam, job['fill'], job['machine'])
            progress.log("%s: %d gap fillers adding %.5f MU" % (name, fillers, added))
            yield plan_named(case, name)
    else:
        info = case.QueryPlanInfo(Filter=plan_name_filter(job['new_name']))[0]
        for i, (exam_name, phase, name) in enumerate(items):
            progress.step("Phase plans", i + 1, len(items), "alternative plan %s" % name, start)
            licensed(lambda name=name, exam_name=exam_name: case.LoadPlan(PlanInfo=info).CreateAlternativePlan(
                PlanName=name, ExaminationName=exam_name), progress.log)
            beam_set = plan_named(case, name).BeamSets[0]
            beam_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
            remove_phase_spots(beam_set, phase_beam, phase)
            yield plan_named(case, name)


def map_and_sum(case, job, start, plans, group, progress):
    """Map each phase plan's dose to the planning CT through <group><n> and sum them into the starting phase's
    4DDD; returns the mapped doses."""
    ref_exam = job['ref_exam']
    n_before = len(evaluation_doses_on(case, ref_exam))
    for i, plan in enumerate(plans):
        progress.step("Dose deformation", i + 1, len(plans), "%s -> %s" % (plan.Name, ref_exam), start)
        case.MapDose(FractionEvaluationIndex=0, DoseDistribution=plan.TreatmentCourse.TotalDose,
                     StructureRegistration=case.StructureRegistrations[group + str(i + 1)], ReferenceDoseGrid=None)
    mapped = evaluation_doses_on(case, ref_exam)[n_before:]
    if len(mapped) != len(plans):
        raise RuntimeError("Expected %d mapped phase doses on %s, found %d" % (len(plans), ref_exam, len(mapped)))
    name = start_dose_name(job['new_name'], start)
    progress.step("Dose sum", 1, 1, name, start)
    case.CreateSummedDose(DoseName=name, FractionNumber=0, DoseDistributions=mapped, Weights=[1] * len(mapped))
    return mapped


def run(case, job, progress):
    """The 4DDD of every starting phase of job (prepare) and their mean; returns the summed doses' names. Phase CTs
    on an old conversion table are replaced by an earlier run's copies (reusable_copy) or first copied
    (copy_phase_cts, as the batch; it saves the patient, which then holds nothing else this run made). With an override the new plan is the source beam set rebuilt on that
    machine (copy_plan_to_machine, as the batch; no prescription or optimization functions: phase plans are not
    optimized), so its alternative plans use it too. The phase CTs are registered after the first starting phase's
    doses (counted as a step of that starting phase)."""
    ref_exam, phase_exams, new_name = job['ref_exam'], job['phase_exams'], job['new_name']
    beam_set, override = job['beam_set'], job['override']
    copied = dict(job['reused_cts'])
    if job['old_cts']:
        progress.step("CT copy", 1, 1, "%s with conversion table %s" % (listed(sorted(job['old_cts'])),
                                                                         job['ct_table']))
        old = [e for e in phase_exams if e in job['old_cts']]
        copied.update(zip(old, copy_phase_cts(get_current("Patient"), case, old, job['ct_table'])))
        progress.log("phase CTs copied with conversion table %s: %s" % (job['ct_table'], listed(
            ["%s -> %s" % (e, copied[e]) for e in old])))
    if copied:
        phase_exams = [copied.get(e, e) for e in phase_exams]
        job = dict(job, phase_exams=phase_exams)  # the caller's job stays as prepare made it
    progress.step("New plan", 1, 1, new_name + (" rebuilt on %s" % override if override else ""))
    if override:
        def rebuilt(text, done, total):  # every layer would be too many lines
            if ", layer " not in text:
                progress.log("%s (%d/%d layers rebuilt)" % (text, done, total))
        plan, notes = copy_plan_to_machine(case, new_name, ref_exam, [(beam_set, override, beam_set.DicomPlanLabel)],
                                           get_current("MachineDB"), rebuilt)
        for note in notes:
            progress.log(note)
        job = dict(job)  # the caller's job stays as prepare made it
        job['template'] = plan.BeamSets[0]
        if job['rebuild'] and any(job['gaps'].values()):
            job['machine'] = machine_of(job['template'])
    else:
        case.AddNewPlanFromBeamSets(PlanName=new_name, PlannedBy="", Comment="", ExaminationName=ref_exam,
                                    RadiationSets=[beam_set])
    roi_names = {r.Name for r in case.PatientModel.RegionsOfInterest}
    table_rois = [name for name in TABLE_ROIS if name in roi_names]
    for i, exam_name in enumerate(phase_exams):
        progress.step("External and table ROIs", i + 1, len(phase_exams), exam_name)
        geometries = case.PatientModel.StructureSets[exam_name].RoiGeometries
        if not geometries['External'].HasContours():
            case.PatientModel.RegionsOfInterest['External'].CreateExternalGeometry(
                Examination=case.Examinations[exam_name], ThresholdLevel=-500)
        if table_rois and not geometries[table_rois[-1]].HasContours():
            case.PatientModel.CopyRoiGeometries(
                SourceExamination=case.Examinations[ref_exam], TargetExaminationNames=[exam_name],
                RoiNames=table_rois, ImageRegistrationNames=[], TargetExaminationNamesToSkipAddedReg=[exam_name])
    group = dir_group(case, ref_exam, phase_exams, bool(copied))
    all_mapped, doses = [], []
    for start in job['starts']:
        plans = []
        for i, plan in enumerate(make_phase_plans(case, job, start, progress)):
            progress.step("Dose computation", i + 1, len(phase_exams), "%s on %s" % (plan.Name, phase_exams[i]),
                          start)
            compute_dose(plan.BeamSets[0], job['uncertainty'])
            plans.append(plan)
        if start == job['starts'][0]:  # after the first doses, as the batch: a refused dose stops the run before it
            reused = group + "1" in {r.Name for r in case.StructureRegistrations}
            progress.step("Deformable registration", 1, 1, "%s %s" % (
                group, "reused" if reused else "planning CT -> phases"), start)
            register_phases(case, ref_exam, phase_exams, group)
        all_mapped += map_and_sum(case, job, start, plans, group, progress)
        doses.append(start_dose_name(new_name, start))
    mean = mean_dose_name(new_name)
    progress.step("Mean dose", 1, 1, "%s: %d mapped doses x 1/%d" % (mean, len(all_mapped), len(job['starts'])))
    case.CreateSummedDose(DoseName=mean, FractionNumber=0, DoseDistributions=all_mapped,
                          Weights=[1.0 / len(job['starts'])] * len(all_mapped))
    return doses + [mean]


# ----------------------------------------------------------------------------- window (Tk thread)

def clock_text(seconds):
    seconds = int(max(seconds, 0))
    return "%d:%02d:%02d" % (seconds // 3600, seconds // 60 % 60, seconds % 60)


def remaining_seconds(state, now, n_starts):
    """Remaining time from the starting phases done (their mean time) minus the time spent since the last ended;
    None before the first ends."""
    if not state.get('starts_done'):
        return None
    per_start = (state['last_ended'] - state['first_began']) / state['starts_done']
    return per_start * (n_starts - state['starts_done']) - (now - state['last_ended'])


def exam_time(exam):
    """Acquisition time of an examination as a datetime: GetExaminationDateTime (the first of AcquisitionDateTime,
    the earliest ContentDateTime, SeriesDateTime, StudyDateTime, else null), read from the System.DateTime's Year ..
    Second (pythonnet exposes .NET properties), else a yyyy-mm-dd date in its text (its format is not recorded);
    None when RayStation has none or it cannot be read."""
    try:
        value = exam.GetExaminationDateTime()
    except Exception:  # a .NET exception of unknown type
        return None
    if value is None:
        return None
    try:
        return datetime.datetime(int(value.Year), int(value.Month), int(value.Day), int(value.Hour),
                                 int(value.Minute), int(value.Second))
    except (AttributeError, KeyError, TypeError, ValueError):
        match = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", str(value))
        return datetime.datetime(*(int(g) for g in match.groups())) if match else None


def closest_group(plan_time, group_times):
    """(name, days apart) of the 4DCT group acquired closest to the planning CT: one on the same date first, then
    the nearest in time, the first in case order on a tie; None when the planning CT's or every group's time is
    unknown. group_times: [(name, datetime or None)]."""
    known = [(name, t) for name, t in group_times if t is not None]
    if plan_time is None or not known:
        return None
    name, t = min(known, key=lambda g: (g[1].date() != plan_time.date(), abs((g[1] - plan_time).total_seconds())))
    return name, abs((t.date() - plan_time.date()).days)


def auto_group(case, plan_name, times):
    """(4DCT group for the plan or None, a note for the window): closest_group of the planning CT of the plan's first
    beam set and the 4DCT groups with phases 00..90 (phase_group_problem), each dated by its first phase.
    times caches exam_time by examination name, so changing the plan reads each examination once."""
    def time_of(exam):
        if exam.Name not in times:
            times[exam.Name] = exam_time(exam)
        return times[exam.Name]

    try:
        planning = next(p for p in case.TreatmentPlans if p.Name == plan_name).BeamSets[0].GetPlanningExamination()
    except Exception:  # no such plan or beam set, or a .NET exception
        return None, "No planning CT read for %s: choose the 4DCT group by hand." % plan_name
    groups = [g for g in case.ExaminationGroups
              if not phase_group_problem([item.Examination.Name for item in g.Items])]
    plan_time = time_of(planning)
    choice = closest_group(plan_time, [(g.Name, time_of(g.Items[0].Examination)) for g in groups])
    if choice is None:
        return None, ("No acquisition date of %s or of a 4DCT group with phases 00..90: choose the 4DCT group by "
                      "hand." % planning.Name)
    name, days = choice
    if days == 0:
        return name, "Auto: acquired on the date of planning CT %s (%s)." % (planning.Name, plan_time.date())
    return name, ("Auto: no 4DCT on the date of planning CT %s (%s); the nearest is %d days apart: check it."
                  % (planning.Name, plan_time.date(), days))


class App:
    """Inputs as scripts/4DDD.py (new plan name, breathing period, plan, 4DCT group) without the starting phase, and
    the progress of the run. Choosing a plan chooses its 4DCT group by acquisition date (auto_group). RayStation is
    called only from the run's thread while it runs; it hands its steps to the Tk thread through a queue polled
    every 100 ms."""

    def __init__(self, root, case):
        self.root, self.case = root, case
        self.events, self.busy, self.began, self.state = queue.Queue(), False, None, {}
        root.title("4DDD over every starting phase")
        inputs = ttk.LabelFrame(root, text="Input")
        inputs.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")
        self.new_name, self.period = tk.StringVar(value="4DDD"), tk.StringVar(value="4")
        plans = [p.Name for p in case.TreatmentPlans]
        groups = [g.Name for g in case.ExaminationGroups]
        self.plan_name = tk.StringVar(value=plans[0] if plans else "")
        self.group_name = tk.StringVar(value=groups[0] if groups else "")
        rows = [("New plan name", ttk.Entry(inputs, textvariable=self.new_name, width=24)),
                ("Resp. period (s)", ttk.Entry(inputs, textvariable=self.period, width=24)),
                ("Plan", ttk.OptionMenu(inputs, self.plan_name, self.plan_name.get(), *plans)),
                ("4DCT group", ttk.OptionMenu(inputs, self.group_name, self.group_name.get(), *groups))]
        for row, (label, widget) in enumerate(rows):
            ttk.Label(inputs, text=label).grid(row=row, column=0, padx=5, pady=3, sticky="w")
            widget.grid(row=row, column=1, padx=5, pady=3, sticky="we")
        self.group_note = tk.StringVar()
        self.group_label = ttk.Label(inputs, textvariable=self.group_note, wraplength=300)
        self.group_label.grid(row=len(rows), column=0, columnspan=2, padx=5, pady=3, sticky="w")
        # on, as the batch and 4DDD.py: RemoveSpots across a gap was refused below the line weight limit (failure.md)
        self.rebuild = tk.BooleanVar(value=True)
        ttk.Checkbutton(inputs, text="Rebuild phase plans with gap fillers", variable=self.rebuild).grid(
            row=len(rows) + 1, column=0, columnspan=2, padx=5, pady=3, sticky="w")
        ttk.Label(inputs, text="Starting phases 00..90: 10 4DDDs and their mean").grid(
            row=len(rows) + 2, column=0, columnspan=2, padx=5, pady=3, sticky="w")
        self.start_button = ttk.Button(inputs, text="Start", command=self.start)
        self.start_button.grid(row=len(rows) + 3, column=0, columnspan=2, padx=5, pady=5)
        self.times, self.auto_choice = {}, None
        self.choose_group()
        self.plan_name.trace_add("write", lambda *args: self.choose_group())
        self.group_name.trace_add("write", lambda *args: self.group_changed())

        frame = ttk.LabelFrame(root, text="Progress")
        frame.grid(row=0, column=1, padx=10, pady=10, sticky="nsew")
        self.texts, self.bars = {}, {}
        for row, key in enumerate(("overall", "start", "stage")):
            self.texts[key] = tk.StringVar(value="Waiting for Start." if key == "overall" else "")
            ttk.Label(frame, textvariable=self.texts[key]).grid(row=2 * row, column=0, padx=5, sticky="w")
            self.bars[key] = ttk.Progressbar(frame, length=520, maximum=100)
            self.bars[key].grid(row=2 * row + 1, column=0, padx=5, pady=2, sticky="we")
        self.texts["time"] = tk.StringVar()
        ttk.Label(frame, textvariable=self.texts["time"]).grid(row=6, column=0, padx=5, pady=3, sticky="w")
        self.log_text = tk.Text(frame, width=80, height=14, state="disabled", wrap="none")
        self.log_text.grid(row=7, column=0, padx=5, pady=5, sticky="nsew")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_id = root.after(100, self.poll)

    def choose_group(self):
        """Set the 4DCT group for the chosen plan (auto_group), or leave it and say why."""
        name, note = auto_group(self.case, self.plan_name.get(), self.times)
        self.auto_choice = name
        if name is not None:
            self.group_name.set(name)
        self.show_group_note(note, warn=name is None or "check it" in note)

    def group_changed(self):
        if self.auto_choice is not None and self.group_name.get() != self.auto_choice:
            self.show_group_note("Chosen by hand (by date: %s)." % self.auto_choice, warn=True)

    def show_group_note(self, note, warn):
        self.group_note.set(note)
        self.group_label.configure(foreground="#c05000" if warn else "")

    def start(self):
        new_name = self.new_name.get().strip()
        try:
            period = float(self.period.get())
        except ValueError:
            period = 0.0
        if not new_name or period <= 0:
            messagebox.showerror("4DDD", "Give a new plan name and a breathing period above 0 s.", parent=self.root)
            return
        self.busy, self.began, self.state = True, time.time(), {}
        self.start_button.state(["disabled"])
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        args = (self.plan_name.get(), self.group_name.get(), new_name, period, self.rebuild.get())
        threading.Thread(target=self.work, args=args, name="4DDD start phases", daemon=True).start()

    def work(self, plan_name, group_name, new_name, period, rebuild):
        """The run, in the background thread; never touches Tk."""
        send = self.events.put
        send({'log': "Checks: %s, %s, period %g s, %s" % (plan_name, group_name, period, "rebuilt phase plans" if
                                                            rebuild else "alternative plans")})
        try:
            job = prepare(self.case, plan_name, group_name, new_name, period, rebuild)
        except ValueError as error:  # a check before anything is made
            send({'end': "Nothing was made: %s" % error, 'error': True})
            return
        except Exception as error:
            print(traceback.format_exc(), file=sys.stderr)
            send({'end': "Checks failed: %s" % error, 'error': True})
            return
        if job['override']:
            send({'log': "Machine %s of %s is %s: the new plan %s is rebuilt on %s (as rs_machine_override.py)%s" % (
                job['beam_set'].MachineReference.MachineName, plan_name, job['machine_problem'], new_name,
                job['override'], "; MachineFeasibilityTest (warning only): " + job['feasibility']
                if job['feasibility'] else "")})
        if job['reused_cts']:
            send({'log': "Phase CTs on an old conversion table computed on an earlier run's copies: %s" % listed(
                ["%s -> %s" % pair for pair in sorted(job['reused_cts'].items())])})
        if job['old_cts']:
            send({'log': "Phase CTs on an old conversion table (%s): the run saves the patient, then computes on copies "
                         "with conversion table %s (as the batch's CTTable)" % (listed(
                             ["%s %s" % pair for pair in sorted(job['old_cts'].items())]), job['ct_table'])})
        if optional(job['beam_set'].AccurateDoseAlgorithm, "MCStatisticalUncertaintyForFinalDose") is None:
            send({'log': "%s has no Monte Carlo statistical uncertainty: phase plans without one get %g (the site's "
                         "maximum for clinical ion doses)" % (plan_name, job['uncertainty'])})
        gapped = ", ".join(start_text(s) for s in job['starts'] if job['gaps'][s]) or "none"
        if rebuild:
            send({'log': "%d starting phases; phase plans rebuilt with gap fillers for: %s" % (
                len(job['starts']), gapped)})
        else:
            send({'log': "%d starting phases; alternative plans with RemoveSpots; layers with gaps in: %s (their runs "
                         "are joined by one segment; RayStation may refuse it: line weights outside machine limits)"
                         % (len(job['starts']), gapped)})
        if job['scan_limits'] is None:
            send({'log': "Scan check skipped: the machine's scan speed and dose rate limits could not be read"})
        if job['source_scan']:
            send({'log': "Scan check: %d layers of %s cannot be scanned within the machine's limits, so its phase "
                         "plans may be refused too: %s" % (len(job['source_scan']), plan_name,
                                                           listed(job['source_scan'], "; ", 3))})
        for s in job['starts']:
            if job['scans'].get(s):
                send({'log': "start %s, scan check: %d phase plan layers cannot be scanned within the machine's "
                             "limits (RayStation may refuse them): %s" % (start_text(s), len(job['scans'][s]),
                                                                          listed(job['scans'][s], "; ", 3))})
        for s in job['starts']:  # what RemoveSpots leaves, where the phase plans are alternative plans
            if not (rebuild and job['gaps'][s]):
                for line in job['checks'][s]:
                    send({'log': "start %s, check: %s" % (start_text(s), line)})
        progress = Progress(send, len(job['starts']), bool(job['old_cts']))
        try:
            doses = run(self.case, job, progress)
        except Exception as error:
            print(traceback.format_exc(), file=sys.stderr)
            last = progress.last
            where = "%s (%d/%d) %s" % (last['stage'], last['item'], last['items'], last['detail']) if last else "start"
            send({'end': "Stopped by an error at %s: %s" % (where, error), 'error': True})
            return
        send({'end': "Done: %s" % ", ".join(doses), 'error': False})

    def poll(self):
        self.poll_id = self.root.after(100, self.poll)  # first, so a failing update does not stop polling
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            self.handle(event)
        if self.busy:
            self.show_time(time.time())

    def handle(self, event):
        if 'log' in event:
            self.append_log(event['log'])
        elif 'end' in event:
            self.finish(event['end'], event['error'])
        else:
            self.state = event
            self.show(event)

    def show(self, state):
        """The texts and bars of a Progress step."""
        n_starts = len(STARTS)
        self.texts["overall"].set("Overall: step %d of %d (%.0f %%)" % (
            state['done'] + 1, state['total'], 100.0 * state['done'] / state['total']))
        self.bars["overall"]["value"] = 100.0 * state['done'] / state['total']
        start = state['start']
        if start is None:
            self.texts["start"].set("Starting phase: - (%d of %d done)" % (state['starts_done'], n_starts))
            self.bars["start"]["value"] = 100.0 * state['starts_done'] / n_starts
        else:
            self.texts["start"].set("Starting phase %s (%d of %d)" % (start_text(start), start + 1, n_starts))
            self.bars["start"]["value"] = 100.0 * state['start_done'] / state['start_total']
        self.texts["stage"].set("%s (%d/%d): %s" % (state['stage'], state['item'], state['items'], state['detail']))
        self.bars["stage"]["value"] = 100.0 * (state['item'] - 1) / state['items']

    def show_time(self, now):
        text = "Elapsed %s" % clock_text(now - self.began)
        remaining = remaining_seconds(self.state, now, len(STARTS))
        if remaining is not None:
            text += " | remaining about %s" % clock_text(remaining)
        elif self.state:
            text += " | remaining: known after the first starting phase"
        self.texts["time"].set(text)

    def append_log(self, line):
        at_end = self.log_text.yview()[1] >= 1.0
        self.log_text.configure(state="normal")
        self.log_text.insert("end", "%s  %s\n" % (clock_text(time.time() - (self.began or time.time())), line))
        self.log_text.configure(state="disabled")
        if at_end:
            self.log_text.see("end")
        print("4DDD: " + line)

    def finish(self, message, error):
        self.busy = False
        self.start_button.state(["!disabled"])
        self.show_time(time.time())
        self.append_log(message)
        if error:
            messagebox.showerror("4DDD", message, parent=self.root)
        else:
            for key in self.bars:
                self.bars[key]["value"] = 100
            self.texts["overall"].set("Done.")
            messagebox.showinfo("4DDD", message, parent=self.root)

    def close(self):
        if self.busy:
            messagebox.showwarning("4DDD", "Wait until the run ends.", parent=self.root)
            return
        self.root.after_cancel(self.poll_id)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root, get_current("Case"))
    root.mainloop()
