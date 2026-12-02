"""Probe RayStation's line weight limit and a fix for the 4DDD phase plans that ComputeDose refuses.

The 2026-11-26 batch run (docs/core/failure.md) lost 6 patients at ComputeDose of a phase plan: "All line segments for
beam '<beam>' are not deliverable because line weights are outside machine limits", each in the first phase that the
batch's check_phases had logged as "lowest ... MU/cm (beam B layer L) below 7.00e-04". Spot removal keeps the spots a
layer delivers in one phase; when they are not one run, RemoveSpots joins the runs with one long segment that carries
the MU of the spot after the gap (a spot's MU, BeamMU x weight, is delivered on the segment that ends at it), so that
segment has few MU per cm. The fix to test: a weight-0 spot at the removed spot before each gap, so the gap is crossed
without MU and the spot after it is delivered on its own segment, as in the source.

READ ONLY:
  L1 the machine's limits: the treatment machine's members, its beam qualities and their ScanningProperties (speeds,
     dose rates, time resolution, any line weight or MU limit), and the help lines about them
  L2 the help of Beam, energy layer and Spots members, and of the calls a fix could use (AddSpot, RemoveSpots,
     RemoveEnergyLayer, CreatePBSIonSegment, DeleteBeam, ComputeDose)
  L3 line statistics of every beam set of the case (ALL_PLANS) or the selected one: weight-0 spots (first, inside,
     last), segment lengths, the fewest and most MU per cm of weighted segments, and bridges (segments longer than
     1.5 x their layer's median); a saved phase plan that RayStation computed shows which bridges it accepted
  L4 phase sorting of the selected beam set as the batch does it (functions copied from scripts/rs_4ddd_batch.py): per
     phase the layers split and the lowest MU per cm, to compare with this patient's "check:" lines in the batch log

EXPERIMENTS (EXPERIMENTS = True) WRITE a plan "ProbeLW-<time>" into the case: close the patient WITHOUT SAVING. Each
trial is a new beam set on the selected beam set's machine with one beam like the source beam (geometry, snout, spot
tune, range shifter) and the layers given, spot MU kept through BeamMU; ComputeDose (the batch's algorithm, entry
validation on) is accepted or refused, and the refusal is kept.
  E1 a source layer as it is: should be accepted
  E2 the same layer with its middle third removed (one bridge): refused when the bridge is below the limit?
  E3 E2 with a weight-0 spot at the removed spot before the gap: accepted? (the fix)
  E4 the layer with the fewest MU per cm of L4 as spot removal leaves it; E5 with a weight-0 spot at each gap
  E6 that beam in that phase as spot removal leaves it; E7 rebuilt with weight-0 spots at the gaps (layer weights
     chained as CreatePBSIonSegment does): the per-phase rebuild the batch would need
  E8 the fewest MU per cm accepted, by bisection on BeamMU of a straight line of two equal segments, for each length
     in SEGMENT_LENGTHS (is the limit MU per cm, and is it the batch's 7e-4?); E9 the most, the same way
  E10 a beam whose only layer is removed: ComputeDose, DeleteBeam, ComputeDose (a beam with no layer in a phase)
  E11 Spots.AddSpot (where the new spot goes, its weight), setting Spots.Positions to another length, Spots.Weights

Open a patient that failed with this error without a MachineOverride (failure.md, 2026-11-26), select its source
beam set (the batch's input plan, not a phase plan), set PERIOD and START_PHASE as its batch log line ("period 4.00 s,
start phase 00"), and run this from RayStation. The report is printed and saved as probe_line_weights_<date>_<time>.txt
in OUTPUT_DIRECTORY (empty = folder popup), line by line as it runs; it holds no patient names or IDs. Set
PROBE_LW_VERBOSE=1 (or VERBOSE) to print progress. One file, as RayStation runs scripts: the helpers repeat
tools/probe_batch_failures.py's.
"""
import datetime
import math
import os
import re
import sys
import time

import numpy as np

EXPERIMENTS = True      # False = read only (L1-L4)
ALL_PLANS = True        # L3 over every beam set of the case; False = the selected one
PERIOD = 4.0            # s, the breathing period of the batch run
START_PHASE = 0         # phase index the first layer starts in (0 = phase 00)
BEAM_NAME = ""          # source beam of E1-E3 and E8-E11; empty = the beam of the fewest MU per cm in L4
LAYER_NUMBER = 0        # its layer for E1-E3 (1 = first); 0 = the layer with the most spots
PHASE = None            # phase index of E4-E7; None = the phase of the fewest MU per cm in L4
DOSE_ALGORITHM = "IonMonteCarlo"  # the batch's
VOXEL = 0.5             # cm, dose grid of the trials (coarse, only the entry validation matters)
SEGMENT_LENGTHS = (0.4, 2.0)  # cm, E8
BISECT_STEPS = 6
OUTPUT_DIRECTORY = ""   # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
MAX_TEXT = 400
VERBOSE = os.environ.get("PROBE_LW_VERBOSE") == "1"
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
COMPOSITE_LINE = re.compile(r"^ \|    (\w+) -> ScriptObject\s*$")
TOPICS = re.compile(r"Line|Scan|Speed|Rate|Weight|\bMU|Meterset|Time|Limit|Minimum|Maximum|Spot", re.IGNORECASE)
REFUSAL = re.compile(r"PreConditionViolationException: (.*?)(?: --->|\r|\n|$)")

# copied from scripts/rs_4ddd_batch.py (tests/test_emulator_observations.py checks that the copies agree)
N_PHASES = 10
DR_MIN_LIMIT = 1.4           # MU/s, lower dose-rate limit
LAYER_SWITCHING_TIME = 2.0   # s
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value


def log(message):
    if VERBOSE:
        print("[probe_line_weights] " + message)


def attempt(call):
    """call(), or the error it raised as text."""
    try:
        return call()
    except Exception as error:
        return "<%s: %s>" % (type(error).__name__, str(error).replace("\r", " ").replace("\n", " ")[:MAX_TEXT])


def failed(value):
    return isinstance(value, str) and value.startswith("<") and value.endswith(">")


def read(obj, name):
    return attempt(lambda: getattr(obj, name))


def items_of(value):
    """The items of a list-like value, else None (a string is not a list)."""
    if isinstance(value, (str, bytes)) or value is None:
        return None
    try:
        return list(value)
    except Exception:
        return None


def text(value):
    """Short text of a value: numbers to 6 digits, lists as their length, range of numbers and first items."""
    if isinstance(value, float):
        return "%.6g" % value
    if isinstance(value, (bool, int, str)) or value is None:
        return str(value)[:MAX_TEXT]
    items = items_of(value)
    if items is not None:
        numbers = [v for v in items if isinstance(v, (int, float)) and not isinstance(v, bool)]
        span = " (%s..%s)" % (text(min(numbers)), text(max(numbers))) if numbers and len(numbers) == len(items) else ""
        return "list[%d]%s %s" % (len(items), span, ", ".join(text(v) for v in items[:3]) + (" ..." if len(items) > 3
                                                                                              else ""))
    return "%s %s" % (type(value).__name__, repr(value)[:MAX_TEXT])


def help_lines(obj):
    doc = attempt(lambda: obj.__doc__)
    return doc.replace("\r", "").split("\n") if isinstance(doc, str) else []


def help_names(obj, pattern=PROPERTY_LINE):
    return [m.group(1) for m in map(pattern.match, help_lines(obj)) if m]


def doc_head(obj):
    lines = [line.strip() for line in help_lines(obj) if line.strip().strip("-")]
    return lines[0][:120] if lines else "(no help)"


def dump(title, obj):
    """Every help-listed value member of obj with its value, then its composite members by name."""
    rows = ["-- %s [%s]" % (title, doc_head(obj))]
    rows += ["   %-40s %s" % (name, text(read(obj, name))) for name in help_names(obj)]
    composites = help_names(obj, COMPOSITE_LINE)
    if composites:
        rows.append("   composites: " + ", ".join(composites))
    return rows


def tree(title, obj, depth):
    """dump(obj), then each composite member to depth levels (a list by its first item)."""
    rows = dump(title, obj)
    if depth <= 0:
        return rows
    for name in help_names(obj, COMPOSITE_LINE):
        value = read(obj, name)
        items = items_of(value)
        if failed(value) or value is None:
            rows.append("-- %s.%s: %s" % (title, name, text(value)))
        elif items is not None:
            rows.append("-- %s.%s: %d item(s)" % (title, name, len(items)))
            if items:
                rows += tree("%s.%s[0]" % (title, name), items[0], depth - 1)
        else:
            rows += tree("%s.%s" % (title, name), value, depth - 1)
    return rows


def section(title, build, emit):
    """A report section, each line given to emit(line) (written at once, so a RayStation crash keeps what came
    before); an error inside it is reported and the next section still runs."""
    log(title)
    emit("")
    emit("=" * 8 + " " + title)
    try:
        for line in build():
            emit(line)
    except Exception as error:
        emit("SECTION FAILED: %s: %s" % (type(error).__name__, error))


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


# ----------------------------------------------------------------------------- line weights (pure)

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


def with_gap_spots(kept, points, weights, positions):
    """Kept spots (indices kept, their points and source weights) with a weight-0 spot at the removed spot before
    each gap between kept spots after the line start, and the line start at the removed spot before the first kept
    one (fix_line_start's point when it moves the start along x or y; also when it cannot): (points, weights)."""
    start = positions[kept[1] - 1] if kept[1] - kept[0] > 1 else points[0]
    out_points, out_weights = [start], [weights[0]]
    for k in range(1, len(kept)):
        if k > 1 and kept[k] - kept[k - 1] > 1:
            out_points.append(positions[kept[k] - 1])
            out_weights.append(0.0)
        out_points.append(points[k])
        out_weights.append(weights[k])
    return out_points, out_weights


def chained(weights_per_layer):
    """SpotWeights to send per layer so the beam gets these weights: CreatePBSIonSegment gives a new layer the weight
    sum of the previous layer times the sum sent (rs_4ddd_batch.layer_weights)."""
    sent, previous = [], None
    for weights in weights_per_layer:
        sent.append(list(weights) if previous is None else [w / previous for w in weights])
        previous = sum(weights)
    return sent


# ----------------------------------------------------------------------------- RayStation reads

def read_beams(beam_set):
    """[(beam, name, BeamMU, [(energy, spacing, weights, points [(x, y)])])], each layer's Spots read once."""
    beams = []
    for beam in beam_set.Beams:
        layers = []
        for segment in beam.Segments:
            spots = segment.Spots
            layers.append((segment.NominalEnergy, spots.SpotGridSpacing, list(spots.Weights),
                           [(p.x, p.y) for p in spots.Positions]))
        beams.append((beam, beam.Name, beam.BeamMU, layers))
    return beams


def scanning_of(machine_db, machine_name):
    """(max speed cm/s, DoseRateMaximumLimit, minimum scan length cm) as the batch reads them."""
    machine = machine_db.GetTreatmentMachine(machineName=machine_name, lockMode=None)
    scanning = machine.BeamQualities[0].ScanningProperties
    speed = scanning.BeamScanningMaximumSpeed[0]
    return speed * 100, scanning.DoseRateMaximumLimit, speed * scanning.SpotDeliveryTimeResolution * 100


def l1_machine(machine_db, name):
    machine = machine_db.GetTreatmentMachine(machineName=name, lockMode=None)
    out = tree("machine " + name, machine, 1)
    out.append("   help lines about scanning, speeds, rates, weights, MU, limits:")
    out += ["      " + line.strip()[:MAX_TEXT] for line in help_lines(machine) if TOPICS.search(line)]
    qualities = items_of(read(machine, "BeamQualities")) or []
    out.append("BeamQualities: %d" % len(qualities))
    for k in sorted({0, len(qualities) // 2, len(qualities) - 1}) if qualities else []:
        out += tree("BeamQualities[%d]" % k, qualities[k], 2)
    return out


def l2_help(beam_set):
    beam = beam_set.Beams[0]
    layer = beam.Segments[0]
    spots = layer.Spots
    out = dump("Beams[0]", beam) + dump("Beams[0].Segments[0]", layer) + dump("Beams[0].Segments[0].Spots", spots)
    calls = (("Spots", spots, ("AddSpot", "RemoveSpots")), ("Segment", layer, ("RemoveEnergyLayer",)),
             ("Beam", beam, ("CreatePBSIonSegment",)), ("BeamSet", beam_set, ("DeleteBeam", "ComputeDose")))
    for owner, obj, names in calls:
        for name in names:
            out.append("-- %s.%s help:" % (owner, name))
            out += ["   " + line.rstrip()[:MAX_TEXT] for line in help_lines(read(obj, name)) if line.strip()]
    return out


def beam_lines(name, mu, layers, limit):
    """L3 lines of one beam: layers [(energy, spacing, weights, points)]."""
    first = inside = last = 0
    rows, zero_lengths, bridges = [], [], []
    for k, (_, _, weights, points) in enumerate(layers, start=1):
        n = len(weights)
        first += n > 0 and weights[0] == 0
        inside += sum(1 for w in weights[1:-1] if w == 0)
        last += n > 1 and weights[-1] == 0
        parts = segments(mu, weights, points)
        lengths = sorted(length for _, length, _, _ in parts)
        median = lengths[len(lengths) // 2] if lengths else 0.0
        for j, length, spot_mu, per_cm in parts:
            if per_cm is None:
                zero_lengths.append(length)
                continue
            bridge = median > 0 and length > 1.5 * median
            rows.append((per_cm, k, j, length, spot_mu, bridge))
            if bridge:
                bridges.append(per_cm)
    rows.sort()
    spots = sum(len(layer[2]) for layer in layers)
    out = ["beam %s: BeamMU %.4f, %d layers, %d spots; weight-0 spots: %d first, %d inside, %d last; weight-0 segments "
           "%d (longest %.3f cm)" % (name, mu, len(layers), spots, first, inside, last, len(zero_lengths),
                                     max(zero_lengths) if zero_lengths else 0.0)]
    if rows:
        values = [r[0] for r in rows]
        out.append("   weighted segments %d: MU/cm fewest %.3e, median %.3e, most %.3e; below %.2e: %d; bridges %d"
                   "%s" % (len(rows), values[0], values[len(values) // 2], values[-1], limit,
                           sum(1 for v in values if v < limit), len(bridges),
                           " (fewest %.3e MU/cm)" % min(bridges) if bridges else ""))
        out += ["   %s layer %d spot %d: %.4f cm, %.5f MU, %.3e MU/cm%s" % (tag, k, j, length, spot_mu, per_cm,
                                                                          ", bridge" if bridge else "")
                for tag, (per_cm, k, j, length, spot_mu, bridge) in
                [("fewest", r) for r in rows[:3]] + [("most", r) for r in rows[-2:]]]
    return out


def l3_lines(case, plan, beam_set, machine_db):
    """Line statistics per beam set; limit = the batch's DR_MIN_LIMIT / max speed of each beam set's machine."""
    sets = [(p, bs) for p in case.TreatmentPlans for bs in p.BeamSets] if ALL_PLANS else [(plan, beam_set)]
    out, speeds = [], {}
    for p, bs in sets:
        label = "plan %s / beam set %s" % (text(read(p, "Name")), text(read(bs, "DicomPlanLabel")))
        technique = read(bs, "DeliveryTechnique")
        if technique != "LineScanning":
            out.append("%s: %s, skipped" % (label, text(technique)))
            continue
        machine = bs.MachineReference.MachineName
        if machine not in speeds:
            speeds[machine] = attempt(lambda machine=machine: scanning_of(machine_db, machine)[0])
        speed = speeds[machine]
        limit = DR_MIN_LIMIT / speed if not failed(speed) else 0.0
        out.append("%s on %s (limit %.2e MU/cm = %.1f MU/s at %s cm/s)" % (label, machine, limit, DR_MIN_LIMIT,
                                                                          text(speed)))
        for _, name, mu, layers in read_beams(bs):
            out += ["   " + line for line in beam_lines(name, mu, layers, limit)]
    return out


def phase_table(beams, max_speed, dr_max_limit):
    """L4 data: (spot phases per beam, [(phase, layers split, layers deleted, fewest MU/cm, beam index, layer index)])
    with the batch's phase sorting and kept_layer."""
    spot_phases = [phase_sort_beam([layer[:3] for layer in layers], mu, PERIOD, START_PHASE, max_speed, dr_max_limit)
                   for _, _, mu, layers in beams]
    rows = []
    for phase in range(N_PHASES):
        split = deleted = 0
        low = (math.inf, -1, -1)
        for b, ((_, _, mu, layers), beam_phases) in enumerate(zip(beams, spot_phases)):
            for k, ((_, _, weights, points), layer_phases) in enumerate(zip(layers, beam_phases)):
                remove, kept, kept_points, _ = kept_layer(layer_phases, [{'x': x, 'y': y} for x, y in points], phase)
                if remove is None:
                    deleted += 1
                    continue
                split += any(b2 - a > 1 for a, b2 in zip(kept[1:], kept[2:]))
                fewest = extremes(mu, [([weights[i] for i in kept], [(p['x'], p['y']) for p in kept_points])])[0]
                low = min(low, (fewest, b, k))
        rows.append((phase, split, deleted) + low)
    return spot_phases, rows


def l4_phases(beams, max_speed, dr_max_limit):
    _, rows = phase_table(beams, max_speed, dr_max_limit)
    limit = DR_MIN_LIMIT / max_speed
    out = ["period %.2f s, start phase %d, limit %.2e MU/cm" % (PERIOD, START_PHASE, limit)]
    for phase, split, deleted, fewest, b, k in rows:
        out.append("phase %02d: %d layers split, %d layers deleted, fewest %.2e MU/cm (beam %s layer %d)%s" % (
            phase * 10, split, deleted, fewest, beams[b][1] if b >= 0 else "-", k + 1,
            " below %.2e" % limit if fewest < limit else ""))
    return out


# ----------------------------------------------------------------------------- experiments (write)

def refusal_text(error):
    message = str(error)
    found = REFUSAL.findall(message)
    return (found[-1] if found else message.replace("\r", " ").replace("\n", " "))[:MAX_TEXT]


class Trials:
    """Scratch beam sets in one new plan; every trial adds a beam set with one or more beams like source. Each row
    goes to emit(row) as it is made."""

    def __init__(self, case, beam_set, machine_db, source, emit):
        self.case, self.beam_set, self.source, self.emit = case, beam_set, source, emit
        self.isocenter = beam_set.GetIsocenterData(Name=source.Isocenter.Annotation.Name)
        self.machine = beam_set.MachineReference.MachineName
        self.exam = beam_set.GetPlanningExamination().Name
        self.speed, _, self.shortest = scanning_of(machine_db, self.machine)
        machine = machine_db.GetTreatmentMachine(machineName=self.machine, lockMode=None)
        shifters = {str(r.RangeShifterId): str(r.Name) for r in (items_of(read(machine, "RangeShifters")) or [])}
        self.range_shifter = shifters.get(str(source.RangeShifterId)) if source.RangeShifterId is not None else None
        self.plan = case.AddNewPlan(PlanName="ProbeLW-" + datetime.datetime.now().strftime("%H%M%S"), PlannedBy="",
                                    Comment="line weight probe; close the patient without saving",
                                    ExaminationName=self.exam)
        self.count = self.setup_failures = 0
        self.add("scratch plan %s on %s, machine %s, source beam %s, dose %s at %.2f cm, minimum scan length %s cm"
                 % (self.plan.Name, self.exam, self.machine, source.Name, DOSE_ALGORITHM, VOXEL, text(self.shortest)))

    def add(self, row):
        self.emit(row)

    def new_beam_set(self):
        self.count += 1
        technique = self.beam_set.DeliveryTechnique
        bs = self.plan.AddNewBeamSet(
            Name="LW%02d" % self.count, ExaminationName=self.exam, MachineName=self.machine,
            Modality=self.beam_set.Modality, TreatmentTechnique=TREATMENT_TECHNIQUES.get(technique, technique),
            PatientPosition=self.beam_set.PatientPosition, NumberOfFractions=1, CreateSetupBeams=False)
        bs.SetDefaultDoseGrid(VoxelSize={'x': VOXEL, 'y': VOXEL, 'z': VOXEL})
        return bs

    def add_beam(self, bs, name, layers, beam_mu):
        """A beam like source with layers [(energy, points [(x, y)], weights)] (sent chained, points adjusted)."""
        s = self.source
        # one isocenter per beam set, named after it: RayStation refused the source's isocenter name in a second
        # beam set of the plan ("The isocenter name must be unique within the treatment plan.", 2026-11-26)
        label = bs.DicomPlanLabel
        isocenter = {'Position': self.isocenter['Position'], 'Color': self.isocenter['Color'], 'Name': label,
                     'NameOfIsocenterToRef': label}
        beam = bs.CreatePBSIonBeam(
            ArcRotationDirection="None", ArcStopGantryAngle=None, SnoutId=s.SnoutId,
            SpotTuneId=s.Segments[0].Spots.SpotTuneId, RangeShifter=self.range_shifter, MinimumAirGap=None,
            MetersetRateSetting="", IsocenterData=isocenter,
            Name=name, Description="", GantryAngle=s.GantryAngle, CouchRotationAngle=s.CouchRotationAngle,
            CouchPitchAngle=s.CouchPitchAngle, CouchRollAngle=s.CouchRollAngle,
            CollimatorAngle=s.InitialCollimatorAngle)
        for (energy, points, _), weights in zip(layers, chained([w for _, _, w in layers])):
            beam.CreatePBSIonSegment(NominalEnergy=energy, SpotPositions=[
                {'x': x, 'y': y} for x, y in adjust_line_segments(points, self.shortest)], SpotWeights=weights)
        beam.EditSnoutPosition(SnoutPosition=s.SnoutPosition)
        beam.BeamMU = beam_mu
        return beam

    def compute(self, bs):
        """('accepted' | 'line weights' | 'refused', text, seconds) of ComputeDose."""
        start = time.time()
        try:
            # ComputeBeamDoses=False: "Beam doses must be computed for IonMonteCarlo dose computations." (2026-11-26)
            bs.ComputeDose(ComputeBeamDoses=True, DoseAlgorithm=DOSE_ALGORITHM, ForceRecompute=True,
                           RunEntryValidation=True)
            return "accepted", "accepted", time.time() - start
        except Exception as error:
            message = refusal_text(error)
            kind = "line weights" if "line weights" in message else "refused"
            return kind, "refused: " + message, time.time() - start

    def trial(self, tag, label, layers, beam_mu):
        """One beam set with one beam; returns the ComputeDose kind ('setup' when making it failed)."""
        log("%s %s" % (tag, label))
        try:
            bs = self.new_beam_set()
            beam = self.add_beam(bs, "T", layers, beam_mu)
            read_back = [(list(seg.Spots.Weights), [(p.x, p.y) for p in seg.Spots.Positions]) for seg in beam.Segments]
            fewest, most = extremes(beam.BeamMU, read_back)
        except Exception as error:
            self.add("%-4s %s: setup failed: %s" % (tag, label, refusal_text(error)))
            self.setup_failures += 1
            if self.setup_failures >= 2:  # each refusal may also open a RayStation error dialog
                raise RuntimeError("two trials in a row could not be set up; the experiments stop") from error
            return "setup"
        self.setup_failures = 0
        kind, outcome, seconds = self.compute(bs)
        self.add("%-4s %s: %d layers, %d spots, BeamMU %.6g, MU/cm %.3e..%.3e: %s (%.1f s)" % (
            tag, label, len(layers), sum(len(p) for _, p, _ in layers), beam_mu, fewest, most, outcome, seconds))
        return kind

    def boundary(self, tag, label, run, good, bad):
        """Bisect (geometric) between good (MU/cm expected accepted) and bad (expected refused for line weights)."""
        if run(good) != "accepted":
            self.add("%-4s %s: not accepted at %.3e MU/cm; no bisection" % (tag, label, good))
            return
        kind = run(bad)
        if kind != "line weights":
            self.add("%-4s %s: %s at %.3e MU/cm; no bisection" % (tag, label, kind, bad))
            return
        for _ in range(BISECT_STEPS):
            mid = math.sqrt(good * bad)
            kind = run(mid)
            if kind == "accepted":
                good = mid
            elif kind == "line weights":
                bad = mid
            else:
                break
        self.add("%-4s %s: accepted at %.4e, refused (line weights) at %.4e MU/cm" % (tag, label, good, bad))


def straight_line(length, per_cm, energy):
    """A layer of a weight-0 start and two equal segments of length along x, and the BeamMU for per_cm on each."""
    return [(energy, [(0.0, 0.0), (length, 0.0), (2 * length, 0.0)], [0.0, 0.5, 0.5])], 2 * per_cm * length


def experiments(case, beam_set, machine_db, beams, max_speed, dr_max_limit, emit):
    """The trials; their rows go to emit as they are made (returns no lines)."""
    spot_phases, rows = phase_table(beams, max_speed, dr_max_limit)
    row = rows[PHASE] if PHASE is not None else min(rows, key=lambda r: r[3])
    phase = row[0]
    names = [name for _, name, _, _ in beams]
    b = names.index(BEAM_NAME) if BEAM_NAME else max(row[4], 0)
    beam, name, mu, layers = beams[b]
    limit = DR_MIN_LIMIT / max_speed
    trials = Trials(case, beam_set, machine_db, beam, emit)

    # E1-E3: one source layer, its middle third removed, then a weight-0 spot before the gap
    k = LAYER_NUMBER - 1 if LAYER_NUMBER else max(range(len(layers)), key=lambda i: len(layers[i][2]))
    energy, _, weights, points = layers[k]
    n = len(weights)
    trials.trial("E1", "beam %s layer %d as it is" % (name, k + 1), [(energy, points, weights)], mu * sum(weights))
    if n >= 9:
        i, j = n // 3, 2 * n // 3
        kept = list(range(i + 1)) + list(range(j, n))
        gap_points, gap_weights = [points[c] for c in kept], [weights[c] for c in kept]
        bridge = segments(mu, gap_weights, gap_points)[i]
        trials.trial("E2", "layer %d without spots %d-%d (bridge %.3f cm, %.3e MU/cm)" % (
            k + 1, i + 2, j, bridge[1], bridge[3] or 0.0), [(energy, gap_points, gap_weights)], mu * sum(gap_weights))
        fixed_points, fixed_weights = with_gap_spots(kept, gap_points, gap_weights, points)
        trials.trial("E3", "E2 with a weight-0 spot at spot %d" % j, [(energy, fixed_points, fixed_weights)],
                     mu * sum(gap_weights))
    else:
        trials.add("E2   layer %d has %d spots; no gap made" % (k + 1, n))

    # E4-E7: the beam in the phase (of the fewest MU per cm unless PHASE / BEAM_NAME say otherwise)
    as_left, fixed, low = [], [], (math.inf, 0)
    for (energy4, _, w4, p4), layer_phases in zip(layers, spot_phases[b]):
        remove, kept, kept_points, _ = kept_layer(layer_phases, [{'x': x, 'y': y} for x, y in p4], phase)
        if remove is None:
            continue
        pts, wts = [(p['x'], p['y']) for p in kept_points], [w4[c] for c in kept]
        as_left.append((energy4, pts, wts))
        fixed.append((energy4,) + with_gap_spots(kept, pts, wts, p4))
        low = min(low, (extremes(mu, [(wts, pts)])[0], len(as_left) - 1))
    if as_left:
        total = sum(sum(w) for _, _, w in as_left)
        layer = low[1]
        share = sum(as_left[layer][2])
        trials.trial("E4", "beam %s phase %02d, its fewest-MU/cm layer as spot removal leaves it" % (name, phase * 10),
                     [as_left[layer]], mu * share)
        trials.trial("E5", "E4 with weight-0 spots at its gaps", [fixed[layer]], mu * share)
        trials.trial("E6", "beam %s phase %02d as spot removal leaves it" % (name, phase * 10), as_left, mu * total)
        trials.trial("E7", "E6 rebuilt with weight-0 spots at the gaps", fixed, mu * total)
    else:
        trials.add("E4   beam %s keeps no layer in phase %02d" % (name, phase * 10))

    # E8, E9: the line weight limits on a straight line
    energy = layers[0][0]
    fewest, most = extremes(mu, [(w, p) for _, _, w, p in layers])
    for length in SEGMENT_LENGTHS:
        trials.boundary("E8", "fewest MU/cm on %.1f cm segments" % length,
                        lambda m, length=length: trials.trial("E8", "line of %.1f cm at %.3e MU/cm" % (length, m),
                                                              *straight_line(length, m, energy)),
                        max(fewest, 10 * limit), limit / 30)
    length = SEGMENT_LENGTHS[0]
    trials.boundary("E9", "most MU/cm on %.1f cm segments" % length,
                    lambda m: trials.trial("E9", "line of %.1f cm at %.3e MU/cm" % (length, m),
                                           *straight_line(length, m, energy)), most, most * 1e4)

    one = [(energy, layers[0][3], layers[0][2])]
    for row in e10_empty_beam(trials, one, mu * sum(layers[0][2])) + e11_spots(trials, one, mu * sum(layers[0][2])):
        trials.add(row)
    return []


def e10_empty_beam(trials, layers, beam_mu):
    """Beams A and B with layers; B's only layer removed; ComputeDose, DeleteBeam B, ComputeDose."""
    log("E10")
    try:
        bs = trials.new_beam_set()
        trials.add_beam(bs, "A", layers, beam_mu)
        b = trials.add_beam(bs, "B", layers, beam_mu)
    except Exception as error:
        return ["E10  setup failed: %s" % refusal_text(error)]
    out = ["E10  B.Segments[0].RemoveEnergyLayer(): %s" % text(attempt(lambda: b.Segments[0].RemoveEnergyLayer()))]
    out.append("E10  B layers %s, BeamMU %s; ComputeDose: %s (%.1f s)" % (
        text(len(items_of(read(b, "Segments")) or [])), text(read(b, "BeamMU")), *trials.compute(bs)[1:]))
    out.append("E10  DeleteBeam(BeamName='B'): %s" % text(attempt(lambda: bs.DeleteBeam(BeamName="B"))))
    out.append("E10  beams %s; ComputeDose: %s (%.1f s)" % (
        ", ".join(text(read(x, "Name")) for x in bs.Beams), *trials.compute(bs)[1:]))
    return out


def e11_spots(trials, layers, beam_mu):
    """AddSpot after the last spot, Spots.Positions of one point fewer, Spots.Weights set to themselves."""
    log("E11")
    try:
        spots = trials.add_beam(trials.new_beam_set(), "S", layers, beam_mu).Segments[0].Spots
    except Exception as error:
        return ["E11  setup failed: %s" % refusal_text(error)]
    before = list(spots.Weights)
    last = list(spots.Positions)[-1]
    x, y = last.x + 0.3, last.y
    added = attempt(lambda: spots.AddSpot(X=x, Y=y))
    weights = list(spots.Weights)
    positions = [(p.x, p.y) for p in spots.Positions]
    where = [i for i, (px, py) in enumerate(positions) if abs(px - x) < 1e-6 and abs(py - y) < 1e-6]
    out = ["E11  AddSpot(X=last + 0.3, Y=last): %s; spots %d -> %d, new spot at index %s, its weight %s, weight sum "
           "%.6f -> %.6f" % (text(added), len(before), len(weights), where or "?",
                             text(weights[where[0]]) if where else "?", sum(before), sum(weights))]
    shorter = [{'x': px, 'y': py} for px, py in positions[:-1]]
    result = attempt(lambda: setattr(spots, "Positions", shorter))
    out.append("E11  Spots.Positions = %d points (of %d): %s; spots now %d" % (
        len(shorter), len(positions), text(result), len(list(spots.Positions))))
    out.append("E11  Spots.Weights = the same weights: %s" % text(attempt(
        lambda: setattr(spots, "Weights", list(spots.Weights)))))
    return out


def report(emit=None):
    """The report text; each line also goes to emit(line) as it is made."""
    from connect import get_current  # RayStation only
    out = []

    def put(line):
        out.append(line)
        if emit:
            emit(line)
    case, plan, beam_set = get_current("Case"), get_current("Plan"), get_current("BeamSet")
    machine_db = get_current("MachineDB")
    machine = beam_set.MachineReference.MachineName
    put("Line weight probe %s, beam set %s on %s, period %.2f s, start phase %d" % (
        datetime.datetime.now().isoformat(timespec="seconds"), beam_set.DicomPlanLabel, machine, PERIOD, START_PHASE))
    section("L1 machine %s" % machine, lambda: l1_machine(machine_db, machine), put)
    section("L2 help of the objects and calls", lambda: l2_help(beam_set), put)
    section("L3 line statistics", lambda: l3_lines(case, plan, beam_set, machine_db), put)
    state = {}

    def phases():
        max_speed, dr_max_limit, _ = scanning_of(machine_db, machine)
        state.update(beams=read_beams(beam_set), max_speed=max_speed, dr_max_limit=dr_max_limit)
        return l4_phases(state["beams"], max_speed, dr_max_limit)
    section("L4 phase sorting of the selected beam set", phases, put)
    if EXPERIMENTS and state:
        section("E1-E11 experiments (scratch plan; close the patient WITHOUT SAVING)", lambda: experiments(
            case, beam_set, machine_db, state["beams"], state["max_speed"], state["dr_max_limit"], put), put)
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
        return filedialog.askdirectory(parent=root, title="Folder for the line weight probe", mustexist=True)
    finally:
        root.destroy()


def confirmed():
    """EXPERIMENTS writes into the open case: ask first."""
    if not EXPERIMENTS:
        return True
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askokcancel("Line weight probe", "The experiments add a plan ProbeLW-<time> with about 30 "
                                      "beam sets to this case and compute their doses (several minutes).\n\nClose the "
                                      "patient WITHOUT SAVING afterwards.", parent=root)
    finally:
        root.destroy()


def main():
    folder = output_directory()
    if not folder or not confirmed():
        return
    path = os.path.join(folder, "probe_line_weights_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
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
