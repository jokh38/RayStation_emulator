"""Probe: why RayStation refuses the dose of a rebuilt 4DDD phase plan ("Statistical uncertainty must be set in order
to compute dose", scripts/rs_4ddd_start_phases.py, 2026-11-30), and whether a script can set the Monte Carlo
statistical uncertainty of a new beam set.

The rebuilt phase plans are new beam sets (AddNewPlan, AddNewBeamSet), which take RayStation's defaults instead of
the source beam set's Monte Carlo settings (BeamSet.AccurateDoseAlgorithm); alternative plans copy the source's. The
help lists those members as read only (get) and no command sets them, but the help has been wrong before
(Spots.Positions is settable), so this probe tries.

Steps (one scratch plan "MCU<time>" on the source's planning CT; close the patient WITHOUT SAVING):
  R1 the site's ion defaults (ClinicDB.GetSiteSettings().IonDefaultSettings, when that member exists)
  R2 the source beam set's Monte Carlo settings (AccurateDoseAlgorithm)
  R3 the source rebuilt as the script rebuilds a phase plan (rebuild_phase_plan with every spot kept): its settings
  R4 ComputeDose as the script calls it: refused as in the run?
  R5 each Monte Carlo setting of the source written to the rebuilt beam set (the uncertainty UNCERTAINTY when the
     source has none): accepted, and what reads back
  R6 ComputeDose again: accepted now?

Select the source beam set (the plan the 4DDD run used) and run this from RayStation. The report goes to
probe_mc_uncertainty_<date>_<time>.txt in OUTPUT_DIRECTORY (empty = folder popup), line by line as it runs; it holds
no patient names or IDs. PROBE_MCU_VERBOSE=1 prints progress. One file, as RayStation runs scripts: the rebuild
functions repeat scripts/rs_4ddd_start_phases.py's (tests/test_4ddd_start_phases.py checks that they agree).
"""
import datetime
import math
import os
import sys
import time

from connect import get_current

UNCERTAINTY = 0.01      # written when the source beam set has no statistical uncertainty (1 %, the clinic's)
OUTPUT_DIRECTORY = ""   # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
MAX_TEXT = 400
VERBOSE = os.environ.get("PROBE_MCU_VERBOSE") == "1"
MC_MEMBERS = ["DoseAlgorithm", "IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose",
              "MCStatisticalUncertaintyForFinalDose", "IonMCMeanHistoriesPerSpotForFinalDose",
              "IonMCHistoriesPerSpotForOptimization"]
WRITTEN = ["IonMCMeanHistoriesPerSpotForFinalDose", "MCStatisticalUncertaintyForFinalDose",
           "IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose"]  # in this order: the flag last
SITE_MEMBERS = ["ProtonPbsFinalDoseAlgorithm", "IonMCMeanHistoriesPerSpotForFinalDose",
                "IonMCHistoriesPerSpotForOptimization", "MaxStatisticalUncertaintyForClinicalIonDose"]

# copied from scripts/rs_4ddd_start_phases.py
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value
DOSE_ALGORITHM = "IonMonteCarlo"
DOSE_GRID_VOXEL = {'x': 0.2, 'y': 0.2, 'z': 0.2}


def log(message):
    if VERBOSE:
        print("[probe_mc_uncertainty] " + message)


def short(error):
    """One line of an error: the PreConditionViolationException text when there is one."""
    message = str(error).replace("\r", " ").replace("\n", " ")
    key = "PreConditionViolationException: "
    if key in message:
        message = message.split(key)[-1].split(" --->")[0]
    return message[:MAX_TEXT]


def read(obj, name):
    """(value, '') or (None, why it could not be read)."""
    try:
        return getattr(obj, name), ""
    except Exception as error:  # KeyError, AttributeError or a .NET exception
        return None, "unreadable (%s: %s)" % (type(error).__name__, short(error))


def settings(obj, members):
    """'member = value' per member of obj."""
    lines = []
    for name in members:
        value, why = read(obj, name)
        lines.append("  %s = %s" % (name, why or repr(value)))
    return lines


# ----------------------------------------------------------------------------- copied from scripts/rs_4ddd_start_phases.py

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



# ----------------------------------------------------------------------------- the probe

def compute(beam_set):
    """(outcome text, seconds): ComputeDose as scripts/rs_4ddd_start_phases.py calls it."""
    started = time.time()
    try:
        beam_set.ComputeDose(ComputeBeamDoses=True, DoseAlgorithm=DOSE_ALGORITHM, ForceRecompute=True,
                             RunEntryValidation=True)
        return "accepted", time.time() - started
    except Exception as error:
        return "refused: %s" % short(error), time.time() - started


def run(case, beam_set, emit):
    emit("======== R1 site ion defaults")
    try:
        site = get_current("ClinicDB").GetSiteSettings()
        ion, why = read(site, "IonDefaultSettings")
        for line in [why] if ion is None else settings(ion, SITE_MEMBERS):
            emit(line)
    except Exception as error:
        emit("  site settings unreadable: %s" % short(error))
    emit("======== R2 source beam set %s" % beam_set.DicomPlanLabel)
    source, why = read(beam_set, "AccurateDoseAlgorithm")
    for line in [why] if source is None else settings(source, MC_MEMBERS):
        emit(line)

    emit("======== R3 the source rebuilt as a phase plan (every spot kept)")
    exam = beam_set.GetPlanningExamination().Name
    beams = read_layers(beam_set)
    every_spot = [[[0] * len(weights) for _, _, weights, _ in layers] for _, _, layers in beams]  # one phase: 0
    name = "MCU" + datetime.datetime.now().strftime("%H%M%S")
    log("rebuilding %s on %s" % (name, exam))
    plan, _, _ = rebuild_phase_plan(case, beam_set, name, exam, 0, beams, every_spot, 0.0, machine_of(beam_set))
    rebuilt = plan.BeamSets[0]
    emit("%s on %s: %d beams" % (name, exam, len(list(rebuilt.Beams))))
    new, why = read(rebuilt, "AccurateDoseAlgorithm")
    for line in [why] if new is None else settings(new, MC_MEMBERS):
        emit(line)

    emit("======== R4 ComputeDose of the rebuilt beam set")
    outcome, seconds = compute(rebuilt)
    emit("%s (%.1f s)" % (outcome, seconds))
    if outcome == "accepted":
        emit("RESULT: the rebuilt beam set computes as it is here; the refusal depends on other settings")
        return

    emit("======== R5 the source's Monte Carlo settings written to the rebuilt beam set")
    if new is None:
        emit("RESULT: AccurateDoseAlgorithm of the rebuilt beam set unreadable; nothing to write")
        return
    accepted = []
    for member in WRITTEN:
        value = read(source, member)[0] if source is not None else None
        if value is None and member == "MCStatisticalUncertaintyForFinalDose":
            value = UNCERTAINTY
        if value is None:
            emit("  %s: source has none, not written" % member)
            continue
        try:
            setattr(new, member, value)
            back = read(rebuilt.AccurateDoseAlgorithm, member)  # a fresh read: the bridge copies values
            emit("  %s = %r: accepted, reads back %s" % (member, value, back[1] or repr(back[0])))
            accepted.append(member)
        except Exception as error:
            emit("  %s = %r: refused (%s: %s)" % (member, value, type(error).__name__, short(error)))

    emit("======== R6 ComputeDose after the writes")
    outcome, seconds = compute(rebuilt)
    emit("%s (%.1f s)" % (outcome, seconds))
    if outcome == "accepted":
        emit("RESULT: writing %s fixes the rebuilt phase plans" % ", ".join(accepted))
    elif accepted:
        emit("RESULT: the writes were accepted but the dose is still refused")
    else:
        emit("RESULT: every write refused; a script cannot set these settings on a new beam set")


def report(emit=None):
    """The report text; each line also goes to emit(line) as it is made."""
    out = []

    def put(line):
        out.append(line)
        if emit:
            emit(line)
    case, beam_set = get_current("Case"), get_current("BeamSet")
    put("MC uncertainty probe %s, beam set %s on %s" % (datetime.datetime.now().isoformat(timespec="seconds"),
                                                        beam_set.DicomPlanLabel, beam_set.MachineReference.MachineName))
    try:
        run(case, beam_set, put)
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
        return filedialog.askdirectory(parent=root, title="Folder for the MC uncertainty probe", mustexist=True)
    finally:
        root.destroy()


def confirmed():
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askokcancel("MC uncertainty probe", "The probe adds a plan MCU<time> to this case and "
                                      "computes its dose up to twice (several minutes).\n\nClose the patient "
                                      "WITHOUT SAVING afterwards.", parent=root)
    finally:
        root.destroy()


def main():
    folder = output_directory()
    if not folder or not confirmed():
        return
    path = os.path.join(folder, "probe_mc_uncertainty_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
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
