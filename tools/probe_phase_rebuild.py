"""Probe: does rebuilding a 4DDD phase beam set with filler spots at the gaps pass ComputeDose, and how far does it
move the dose from the batch's spot removal?

Findings so far (docs/core/failure.md, decision.md, 2026-11-26):
  - 6 of 6 "line weights are outside machine limits" refusals came in the first phase that check_phases logged below
    7e-4 MU/cm, on the beam it logged. Spot removal keeps a layer's spots of one phase; RemoveSpots joins the runs left
    by a gap with one long segment carrying the MU of the spot after the gap (a spot's MU is delivered on the segment
    that ends at it), so that segment has few MU per cm. When it is not refused, that MU is still spread over the gap.
  - A rebuild with a weight-0 spot before each gap was refused (this probe's first run, 2026-11-26: same weighted
    segments and spot MU as the batch's way, which passed): RayStation takes weight 0 only as a line start.
  - The fix now tested: the spot before each gap gets the weight that puts FILL_MARGIN x the source's fewest MU per
    cm (a line weight RayStation computes in the source) on the segment crossing the gap (with_gap_fill); the spot
    after the gap is delivered on its own segment as in the source, and the line start is the removed spot before
    the first kept one. The fillers add MU along the gaps; S1 and B report how much. A beam that keeps no layer is
    left out (the empty-beam case of the batch's pre-check).
  - Only calls and arguments the batch and the override copy ran successfully, each copy in its own plan.

Steps (scratch plans "PRB<time><A|B><phase>" on the planning CT; close the patient WITHOUT SAVING):
  S1 phase sorting as the batch does it (functions copied from scripts/rs_4ddd_batch.py): per phase the layers split,
     the fewest MU per cm before and after the rebuild, the MU the fillers add and the beams with no layer; the phase
     to fix (PHASE, else the fewest MU per cm below the limit, else the most layers split) and a phase to compare
     (COMPARE_PHASE, else the most layers split among the others not below the limit)
  S2 the phase to fix: A = the batch's way (AddNewPlanFromBeamSets, keep_phase_spots, ComputeDose): refused as in the
     batch run? B = the rebuild (AddNewPlan, AddNewBeamSet, CreatePBSIonBeam, CreatePBSIonSegment as the override
     copy, with the fillers): accepted? Each spot's MU in B against A, fillers left out (should be 1)
  S3 the phase to compare (both should be accepted): the dose of B against A per beam and in sum (largest difference,
     share of voxels above 10 % of the maximum that differ by more than 2 % and 5 % of it, integral ratio): how far
     the rebuild moves the dose where the batch does not fail (the bridges' MU back on their spots, the fillers')

Open a patient that failed with the line weight error without a MachineOverride (its beam set on the current machine
version), select its source beam set, set PERIOD and START_PHASE as its batch log line ("period 4.00 s, start phase
00"), and run it from RayStation. The report goes to probe_phase_rebuild_<date>_<time>.txt in OUTPUT_DIRECTORY (empty
= folder popup), line by line as it runs; it holds no patient names or IDs. PROBE_PR_VERBOSE=1 (or VERBOSE) prints
progress. One file, as RayStation runs scripts: helpers repeat tools/probe_line_weights.py's and the batch's.
"""
import datetime
import math
import os
import sys
import time

import numpy as np

PERIOD = 4.0            # s, the breathing period of the batch run
START_PHASE = 0         # phase index the first layer starts in (0 = phase 00)
PHASE = None            # phase index to fix (S2); None = the phase of the fewest MU per cm
COMPARE_PHASE = None    # phase index to compare doses (S3); None = most layers split among phases not below the limit
FILL_MARGIN = 1.05      # fillers' MU per cm = this x the source beam set's fewest (RaySearch's segment adjustment
                        # can lengthen a segment by 3e-4 cm)
OUTPUT_DIRECTORY = ""   # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
MAX_TEXT = 400
VERBOSE = os.environ.get("PROBE_PR_VERBOSE") == "1"

# copied from scripts/rs_4ddd_batch.py (tests/test_emulator_observations.py checks that the copies agree)
N_PHASES = 10
DR_MIN_LIMIT = 1.4           # MU/s, lower dose-rate limit
LAYER_SWITCHING_TIME = 2.0   # s
DOSE_ALGORITHM = "IonMonteCarlo"
DOSE_GRID_VOXEL = {'x': 0.2, 'y': 0.2, 'z': 0.2}
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value


def log(message):
    if VERBOSE:
        print("[probe_phase_rebuild] " + message)


def short(error):
    """One line of an error: the PreConditionViolationException text when there is one."""
    message = str(error).replace("\r", " ").replace("\n", " ")
    key = "PreConditionViolationException: "
    if key in message:
        message = message.split(key)[-1].split(" --->")[0]
    return message[:MAX_TEXT]


# ----------------------------------------------------------------------------- copied from scripts/rs_4ddd_batch.py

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


def keep_phase_spots(phase_beam_set, spot_phases, phase, positions):
    """Remove spots (and layers) not delivered in this phase; returns (deleted layers, fixed starts).
    positions: the phase plans' spot positions per beam and layer before removal (keep_spots_all_phases), so a
    layer is read again only when its line start is written: then the read must match them minus the removed
    spots."""
    n_deleted = n_fixed = 0
    for beam, beam_phases, beam_positions in zip(phase_beam_set.Beams, spot_phases, positions):
        for k in range(len(beam_phases) - 1, -1, -1):
            layer = beam.Segments[k]
            remove, kept, points, changed = kept_layer(beam_phases[k], beam_positions[k], phase)
            if remove is None:
                layer.RemoveEnergyLayer()
                n_deleted += 1
                continue
            layer.Spots.RemoveSpots(Indices=remove)
            if changed:
                read = [(p.x, p.y) for p in layer.Spots.Positions]
                expected = [(beam_positions[k][i]['x'], beam_positions[k][i]['y']) for i in kept]
                if len(read) != len(expected) or any(abs(a - c) > 1e-6 or abs(b - d) > 1e-6
                                                     for (a, b), (c, d) in zip(read, expected)):
                    raise RuntimeError("beam %s layer %d: the spots left by RemoveSpots are not the source's in order; "
                                       "the line start was not changed" % (beam.Name, k + 1))
                layer.Spots.Positions = points
                n_fixed += 1
    return n_deleted, n_fixed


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


# ----------------------------------------------------------------------------- copied from tools/probe_line_weights.py

def segments(beam_mu, weights, points):
    """[(j, length cm, MU, MU per cm or None)] of the segments ending at spot j (j >= 1) of one layer; points
    [(x, y)]. MU per cm is None for a weight-0 or zero-length segment."""
    out = []
    for j in range(1, len(points)):
        length = math.hypot(points[j][0] - points[j - 1][0], points[j][1] - points[j - 1][1])
        mu = beam_mu * weights[j]
        out.append((j, length, mu, mu / length if weights[j] > 0 and length > 0 else None))
    return out


def extremes(beam_mu, layers):
    """(fewest, most) MU per cm of the weighted segments of layers [(weights, points)]; inf, 0 when none."""
    values = [m for weights, points in layers for _, _, _, m in segments(beam_mu, weights, points) if m is not None]
    return (min(values), max(values)) if values else (math.inf, 0.0)


def with_gap_fill(kept, points, weights, positions, fill):
    """Kept spots (indices kept, their points and source weights) with a filler spot at the removed spot before each
    gap between kept spots after the line start, weighted fill (weight per cm) x the length of the segment that
    crosses the gap, and the line start at the removed spot before the first kept one (fix_line_start's point when
    it moves the start along x or y; also when it cannot): (points, weights, indices of the filler spots). A weight-0
    filler was refused ("line weights are outside machine limits", 2026-11-26): RayStation takes weight 0 only as a
    line start."""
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


def chained(weights_per_layer):
    """SpotWeights to send per layer so the beam gets these weights: CreatePBSIonSegment gives a new layer the weight
    sum of the previous layer times the sum sent (rs_4ddd_batch.layer_weights)."""
    sent, previous = [], None
    for weights in weights_per_layer:
        sent.append(list(weights) if previous is None else [w / previous for w in weights])
        previous = sum(weights)
    return sent


# ----------------------------------------------------------------------------- pure

def phase_layers(layers, layer_phases, phase, fill):
    """Per source layer of one beam in one phase: None when spot removal deletes it, else (energy, points as the
    batch leaves them, the rebuild's points, the rebuild's weights, the kept source weights, the filler spots'
    indices); fill: the fillers' weight per cm (with_gap_fill)."""
    out = []
    for (energy, _, weights, points), spot_phases in zip(layers, layer_phases):
        remove, kept, kept_points, _ = kept_layer(spot_phases, [{'x': x, 'y': y} for x, y in points], phase)
        if remove is None:
            out.append(None)
            continue
        left = [(p['x'], p['y']) for p in kept_points]
        kept_weights = [weights[i] for i in kept]
        rebuilt_points, rebuilt_weights, fillers = with_gap_fill(kept, left, kept_weights, points, fill)
        out.append((energy, left, rebuilt_points, rebuilt_weights, kept_weights, fillers))
    return out


def phase_rows(beams, spot_phases, fill_per_cm):
    """S1: per phase (phase, layers split, fewest MU/cm as the batch leaves it, its beam name, the same after the
    rebuild, beams with no layer, MU the fillers add, MU of the kept spots). A layer is split when the rebuild adds
    fillers to it; fill_per_cm: the fillers' MU per cm."""
    rows = []
    for phase in range(N_PHASES):
        split, low, low_rebuilt, empty, added, kept_mu = 0, (math.inf, "-"), math.inf, [], 0.0, 0.0
        for (name, mu, layers), beam_phases in zip(beams, spot_phases):
            kept = [layer for layer in phase_layers(layers, beam_phases, phase, fill_per_cm / mu) if layer is not None]
            if not kept:
                empty.append(name)
            for _, left, rebuilt_points, rebuilt_weights, kept_weights, fillers in kept:
                split += bool(fillers)
                low = min(low, (extremes(mu, [(kept_weights, left)])[0], name))
                low_rebuilt = min(low_rebuilt, extremes(mu, [(rebuilt_weights, rebuilt_points)])[0])
                added += mu * sum(rebuilt_weights[i] for i in fillers)
                kept_mu += mu * sum(kept_weights)
        rows.append((phase, split, low[0], low[1], low_rebuilt, empty, added, kept_mu))
    return rows


def choose_phases(rows, limit):
    """(phase to fix, phase to compare or None): to fix, the phase of the fewest MU per cm below the limit, else the
    one with the most layers split; to compare, the one with the most layers split of the others not below the limit
    and with a layer in every beam."""
    below = [r for r in rows if r[2] < limit]
    fix = PHASE if PHASE is not None else (min(below, key=lambda r: r[2]) if below else
                                           max(rows, key=lambda r: r[1]))[0]
    candidates = [r for r in rows if r[0] != fix and r[2] >= limit and r[1] > 0 and not r[5]]
    compare = COMPARE_PHASE if COMPARE_PHASE is not None else (
        max(candidates, key=lambda r: r[1])[0] if candidates else None)
    return fix, compare


def dose_difference(a, b):
    """Text comparing dose grids b (rebuild) with a (batch's way), as fractions of a's maximum."""
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    if a.shape != b.shape:
        return "grids differ (%s, %s)" % (a.shape, b.shape)
    top = float(a.max())
    if top <= 0:
        return "no dose in A"
    diff = np.abs(b - a)
    field = np.maximum(a, b) > 0.1 * top
    n = int(field.sum())
    return ("max A %.4g, B %.4g; largest |B-A| %.2f %% of max A; voxels above 10 %%: %d, of them |B-A| > 2 %%: "
            "%.2f %%, > 5 %%: %.2f %%; integral B/A %.5f" % (
                top, float(b.max()), 100 * float(diff.max()) / top, n,
                100 * float((diff[field] > 0.02 * top).sum()) / max(n, 1),
                100 * float((diff[field] > 0.05 * top).sum()) / max(n, 1), float(b.sum()) / float(a.sum())))


def mu_ratios(a_layers, b_layers, fillers):
    """(min, max, count) of each weighted spot's MU in B over A, matched in order per layer: [(beam MU, weights)];
    fillers: per layer of B the indices of its filler spots, left out."""
    ratios = []
    for (mu_a, wa), (mu_b, wb), skip in zip(a_layers, b_layers, fillers):
        kept = [w for i, w in enumerate(wb) if i not in skip]
        for x, y in zip([w for w in wa if w > 0], [w for w in kept if w > 0]):
            ratios.append(mu_b * y / (mu_a * x))
    return (min(ratios), max(ratios), len(ratios)) if ratios else (math.nan, math.nan, 0)


# ----------------------------------------------------------------------------- RayStation

def read_beams(beam_set):
    """[(name, BeamMU, [(energy, spacing, weights, points [(x, y)])])], each layer's Spots read once (sort_spots)."""
    beams = []
    for beam in beam_set.Beams:
        layers = []
        for segment in beam.Segments:
            spots = segment.Spots
            layers.append((segment.NominalEnergy, spots.SpotGridSpacing, list(spots.Weights),
                           [(p.x, p.y) for p in spots.Positions]))
        beams.append((beam.Name, beam.BeamMU, layers))
    return beams


def read_layers(beam_set):
    """{beam name: [(BeamMU, weights)] per layer} after the change."""
    return {beam.Name: [(beam.BeamMU, list(segment.Spots.Weights)) for segment in beam.Segments]
            for beam in beam_set.Beams}


def read_extremes(beam_set):
    """(fewest, most) MU per cm over the beams of beam_set as RayStation holds them."""
    fewest, most = math.inf, 0.0
    for beam in beam_set.Beams:
        low, high = extremes(beam.BeamMU, [(list(s.Spots.Weights), [(p.x, p.y) for p in s.Spots.Positions])
                                           for s in beam.Segments])
        fewest, most = min(fewest, low), max(most, high)
    return fewest, most


def compute(beam_set):
    """(outcome text, accepted, seconds): ComputeDose as the batch calls it."""
    start = time.time()
    try:
        beam_set.ComputeDose(ComputeBeamDoses=True, DoseAlgorithm=DOSE_ALGORITHM, ForceRecompute=True,
                             RunEntryValidation=True)
        return "accepted", True, time.time() - start
    except Exception as error:
        return "refused: " + short(error), False, time.time() - start


def beam_doses(beam_set):
    """{beam name: dose grid} as the batch reads a beam dose (DoseValues.DoseData)."""
    return {d.ForBeam.Name: np.asarray(d.DoseValues.DoseData, dtype=np.float32)
            for d in beam_set.FractionDose.BeamDoses}


class Probe:
    def __init__(self, case, beam_set, machine_db, emit):
        self.case, self.beam_set, self.emit = case, beam_set, emit
        self.machine_name = beam_set.MachineReference.MachineName
        self.exam = beam_set.GetPlanningExamination().Name
        machine = machine_db.GetTreatmentMachine(machineName=self.machine_name, lockMode=None)
        planned = str(beam_set.MachineReference.CommissioningTime)
        if planned != str(machine.CommissionTime):
            raise ValueError("beam set %s is on an older version of %s (%s, current %s); choose a patient without a "
                             "MachineOverride" % (beam_set.DicomPlanLabel, self.machine_name, planned,
                                                  machine.CommissionTime))
        scanning = machine.BeamQualities[0].ScanningProperties
        speed = scanning.BeamScanningMaximumSpeed[0]
        self.max_speed, self.dr_max_limit = speed * 100, scanning.DoseRateMaximumLimit
        self.shortest = speed * scanning.SpotDeliveryTimeResolution * 100
        self.range_shifters = {str(r.RangeShifterId): str(r.Name) for r in machine.RangeShifters}
        self.stamp = datetime.datetime.now().strftime("%H%M%S")

    def plan_name(self, kind, phase):
        return "PRB%s%s%02d" % (self.stamp, kind, 10 * phase)

    def batch_way(self, phase, spot_phases, beams):
        """Plan A: the source beam set copied (AddNewPlanFromBeamSets) and spot removal (keep_phase_spots)."""
        name = self.plan_name("A", phase)
        self.case.AddNewPlanFromBeamSets(PlanName=name, PlannedBy="", Comment="", ExaminationName=self.exam,
                                         RadiationSets=[self.beam_set])
        beam_set = self.case.TreatmentPlans[name].BeamSets[0]
        beam_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
        positions = [[[{'x': x, 'y': y} for x, y in points] for _, _, _, points in layers] for _, _, layers in beams]
        deleted, fixed = keep_phase_spots(beam_set, spot_phases, phase, positions)
        self.emit("A %s: %d layers deleted, %d line starts corrected" % (name, deleted, fixed))
        return beam_set

    def rebuild(self, phase, spot_phases, beams):
        """Plan B: a new plan and beam set as copy_plan_to_machine makes them (same machine), each beam with its
        phase's layers (phase_layers) at the rebuild's points and weights; beams with no layer are left out."""
        name = self.plan_name("B", phase)
        source = self.beam_set
        plan = self.case.AddNewPlan(PlanName=name, PlannedBy="", Comment="", ExaminationName=self.exam)
        technique = source.DeliveryTechnique
        beam_set = plan.AddNewBeamSet(
            Name=source.DicomPlanLabel, ExaminationName=self.exam, MachineName=self.machine_name,
            Modality=source.Modality, TreatmentTechnique=TREATMENT_TECHNIQUES.get(technique, technique),
            PatientPosition=source.PatientPosition, NumberOfFractions=source.FractionationPattern.NumberOfFractions,
            CreateSetupBeams=False)
        left_out, added = [], 0.0
        self.fillers = {}
        for beam, (_, mu, layers), beam_phases in zip(source.Beams, beams, spot_phases):
            kept = [layer for layer in phase_layers(layers, beam_phases, phase, self.fill_per_cm / mu)
                    if layer is not None]
            if not kept:
                left_out.append(beam.Name)
                continue
            new = beam_set.CreatePBSIonBeam(
                ArcRotationDirection="None", ArcStopGantryAngle=None, SnoutId=beam.SnoutId,
                SpotTuneId=beam.Segments[0].Spots.SpotTuneId,
                RangeShifter=self.range_shifters.get(str(beam.RangeShifterId)) if beam.RangeShifterId is not None
                else None,
                MinimumAirGap=None, MetersetRateSetting="",
                IsocenterData=source.GetIsocenterData(Name=beam.Isocenter.Annotation.Name),
                Name=beam.Name, Description=beam.Description, GantryAngle=beam.GantryAngle,
                CouchRotationAngle=beam.CouchRotationAngle, CouchPitchAngle=beam.CouchPitchAngle,
                CouchRollAngle=beam.CouchRollAngle, CollimatorAngle=beam.InitialCollimatorAngle)
            for (energy, _, points, _, _, _), weights in zip(kept, chained([layer[3] for layer in kept])):
                new.CreatePBSIonSegment(NominalEnergy=energy, SpotPositions=[
                    {'x': x, 'y': y} for x, y in adjust_line_segments(points, self.shortest)], SpotWeights=weights)
            new.EditSnoutPosition(SnoutPosition=beam.SnoutPosition)
            new.BeamMU = mu * sum(sum(layer[3]) for layer in kept)  # the kept spots' MU plus the fillers'
            self.fillers[beam.Name] = [layer[5] for layer in kept]
            added += mu * sum(layer[3][i] for layer in kept for i in layer[5])
        beam_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
        self.emit("B %s: %d beams rebuilt, %d fillers adding %.5f MU (%.3e MU/cm)%s" % (
            name, len(list(beam_set.Beams)), sum(len(f) for fs in self.fillers.values() for f in fs), added,
            self.fill_per_cm, ", left out (no layer): " + ", ".join(left_out) if left_out else ""))
        return beam_set

    def both(self, phase, spot_phases, beams):
        """Plans A and B of phase, each computed; returns (A, accepted, B, accepted) with None for a plan not made."""
        made = []
        for kind, make in (("A", self.batch_way), ("B", self.rebuild)):
            try:
                beam_set = make(phase, spot_phases, beams)
            except Exception as error:
                self.emit("%s phase %02d: not made: %s" % (kind, 10 * phase, short(error)))
                made += [None, False]
                continue
            fewest, most = read_extremes(beam_set)
            self.emit("%s phase %02d: weighted segments %.3e..%.3e MU/cm" % (kind, 10 * phase, fewest, most))
            outcome, accepted, seconds = compute(beam_set)
            self.emit("%s phase %02d: ComputeDose %s (%.1f s)" % (kind, 10 * phase, outcome, seconds))
            made += [beam_set, accepted]
        if made[0] is not None and made[2] is not None:
            a, b = read_layers(made[0]), read_layers(made[2])
            for name in b:
                low, high, n = mu_ratios(a[name], b[name], self.fillers[name]) if name in a else (
                    math.nan, math.nan, 0)
                self.emit("   beam %s: spot MU B/A over %d spots: %.6f..%.6f" % (name, n, low, high))
        return made


def run(case, beam_set, machine_db, emit):
    probe = Probe(case, beam_set, machine_db, emit)
    limit = DR_MIN_LIMIT / probe.max_speed
    beams = read_beams(beam_set)
    unspaced = sum(1 for _, _, layers in beams for _, spacing, _, _ in layers if not spacing)
    if unspaced:
        raise ValueError("%d layers without line spacing (a rebuilt beam set?); select the source" % unspaced)
    source_low = min(extremes(mu, [(w, pts) for _, _, w, pts in layers])[0] for _, mu, layers in beams)
    probe.fill_per_cm = FILL_MARGIN * source_low
    spot_phases = [phase_sort_beam([layer[:3] for layer in layers], mu, PERIOD, START_PHASE, probe.max_speed,
                                   probe.dr_max_limit) for _, mu, layers in beams]
    emit("")
    emit("======== S1 phase sorting (period %.2f s, start phase %d, limit %.2e MU/cm, minimum scan length %.4g cm)"
         % (PERIOD, START_PHASE, limit, probe.shortest))
    emit("fillers: %.3e MU/cm = %.2f x the source's fewest (%.3e MU/cm, which RayStation computes)"
         % (probe.fill_per_cm, FILL_MARGIN, source_low))
    rows = phase_rows(beams, spot_phases, probe.fill_per_cm)
    for phase, split, low, name, low_rebuilt, empty, added, kept_mu in rows:
        emit("phase %02d: %d layers split, fewest %.2e MU/cm (beam %s)%s, after the rebuild %.2e; fillers add "
             "%.5f MU (%.3f %% of %.3f MU)%s" % (
                 10 * phase, split, low, name, " below the limit" if low < limit else "", low_rebuilt, added,
                 100 * added / kept_mu if kept_mu else 0.0, kept_mu,
                 "; no layer in beam " + ", ".join(empty) if empty else ""))
    fix, compare = choose_phases(rows, limit)
    emit("phase to fix %02d; phase to compare %s" % (10 * fix, "%02d" % (10 * compare) if compare is not None
                                                     else "none (no other phase with layers split)"))
    emit("")
    emit("======== S2 phase %02d: A the batch's way, B rebuilt with filler spots at the gaps" % (10 * fix))
    probe.both(fix, spot_phases, beams)
    if compare is None:
        return
    emit("")
    emit("======== S3 phase %02d: dose of B against A" % (10 * compare))
    a, a_ok, b, b_ok = probe.both(compare, spot_phases, beams)
    if not (a_ok and b_ok):
        emit("no comparison: a plan was refused or not made")
        return
    dose_a, dose_b = beam_doses(a), beam_doses(b)
    for name in dose_b:
        emit("beam %s: %s" % (name, dose_difference(dose_a[name], dose_b[name]) if name in dose_a else "not in A"))
    common = [name for name in dose_b if name in dose_a]
    emit("sum of beams %s: %s" % (", ".join(common), dose_difference(sum(dose_a[n] for n in common),
                                                                     sum(dose_b[n] for n in common))))


def report(emit=None):
    """The report text; each line also goes to emit(line) as it is made."""
    from connect import get_current  # RayStation only
    out = []

    def put(line):
        out.append(line)
        if emit:
            emit(line)
    case, beam_set = get_current("Case"), get_current("BeamSet")
    put("Phase rebuild probe %s, beam set %s on %s" % (datetime.datetime.now().isoformat(timespec="seconds"),
                                                       beam_set.DicomPlanLabel, beam_set.MachineReference.MachineName))
    try:
        run(case, beam_set, get_current("MachineDB"), put)
    except Exception as error:
        put("STOPPED: %s: %s" % (type(error).__name__, short(error)))
    return "\n".join(out)


def output_directory():
    if OUTPUT_DIRECTORY:
        if not os.path.isdir(OUTPUT_DIRECTORY):
            raise SystemExit("OUTPUT_DIRECTORY does not exist: %s" % OUTPUT_DIRECTORY)
        return OUTPUT_DIRECTORY
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(parent=root, title="Folder for the phase rebuild probe", mustexist=True)
    finally:
        root.destroy()


def confirmed():
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askokcancel("Phase rebuild probe", "The probe adds up to four plans PRB<time>... to this "
                                      "case and computes their doses (several minutes).\n\nClose the patient "
                                      "WITHOUT SAVING afterwards.", parent=root)
    finally:
        root.destroy()


def main():
    folder = output_directory()
    if not folder or not confirmed():
        return
    path = os.path.join(folder, "probe_phase_rebuild_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    print("Writing %s" % path, file=sys.stderr)
    with open(path, "w", encoding="utf-8") as handle:
        def write(line):  # line by line, so the file keeps what came before a RayStation error or crash
            print(line)
            handle.write(line + "\n")
            handle.flush()
        report(write)
    print("Saved %s" % path, file=sys.stderr)


if __name__ == "__main__":
    main()
