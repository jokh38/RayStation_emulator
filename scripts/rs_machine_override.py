"""Deprecated-machine override for RayStation beam sets, run on the open patient.

A plan made on a deprecated machine version (or on a machine no longer
commissioned) cannot be computed. The scripting API has no "change machine"
call, and CopyBeamsFromBeamSet refuses beams of another machine version ("The
beam to copy must refer the same machine as the target Beam Set"), so every
beam is rebuilt instead: AddNewBeamSet creates a beam set on the latest
commissioned version of the chosen machine, and CreatePBSIonBeam and
CreatePBSIonSegment recreate each beam with its spot coordinates, weights,
energies, MU, angles, isocenter, snout and spot tune. Each machine supports a
collimator range (SupportedCollimatorAngles: G1 machines 0..360, G2 machines
only 0); a beam keeps its angle when supported, else gets the lowest supported
one. Range shifters and snouts are machine specific
(corpus/RS_scripts_ex/CHART_QA_2026.py, tools/probe_batch_failures.py): a beam with a
range shifter keeps it on a newer version of its machine type when the target
has it, else gets the target type's one (G1 SNOUT_DEG_S "Small", G2
SNOUT_DEG_B "Big"; CreatePBSIonBeam takes the name), and a beam whose snout
the target lacks (G1: Short, Long; G2: Slide_in, Slide_out) is refused. A beam with a block or MLC is
refused too (a rebuilt beam has no aperture): convert those by hand. Before
RayStation v2025, a layer created by script is refused when a line segment
length is a multiple of the minimum scan length (G1_LS: 20 m/s x 0.1 ms = 0.2
cm; the plans use 0.4 cm), so the layers get RaySearch's line segment
adjustment (segments 3 um shorter; the window reports how far spots moved). The
layers' weights are sent relative to the previous layer, because
CreatePBSIonSegment multiplies a new layer's weights by the previous layer's
weight sum (layer_weights). The copy is rejected when any beam's MU, energy
layers, layer weights, spot positions or weights differ from what was sent.
Scripted layers get no line spacing (SpotGridSpacing 0, which a script cannot
set); this is reported, and such a copy cannot be the 4DDD batch's input
(choose the original plan there, with a MachineOverride).

The window has a plan drop-down, empty at first. The window opens at once; the
patient's plan names (and the commissioned machines and CT imaging systems) are
listed from a background thread, and a plan's beam sets are read, again in the
background, only when that plan is chosen (once; reading every plan's beams,
layers and MachineFeasibilityTest up front was too slow), so plans are not
marked deprecated in the drop-down. Each beam's snout, range shifter, aperture
and layer weights are read once for all machines (beam_facts); a machine's model
is loaded and MachineFeasibilityTest run only when it is a beam set's Target
(check_targets, again in the background when a Target is changed). While a read
runs, the drop-downs and "Convert this plan" are off. The script log (stderr)
gets the time of each plan read and of each conversion stage. For the chosen plan only, it shows each beam set with its
machine, state, collimator angles and a Target machine (proposed for
deprecated ones: DEFAULT_MACHINES of the same machine type, G1 -> G1_LS and
G2 -> G2, else the current version of the same machine when it is still
commissioned), and the problems or warnings for those targets. "Convert this
plan" makes a new plan "<Plan>-<YYMMDD>" (today, e.g. 1st-lung-261125) holding a copy of all its beam sets on
their targets; the original plan is left unchanged; while it runs, a status
line and progress bar show the beam and layer being built. A message shows the
result, and the script ends when it is closed, after a failure too: a retry
in the same window would save what the failed run left, because the CT copy
saves the patient first. A MachineFeasibilityTest message is shown as a warning only
(it may report the collimator angle that the rebuild fixes). The patient is saved afterwards
(optional) only when every copy succeeded: RayStation scripting cannot delete
a plan, so after a failure close the patient without saving. Each copied beam
set gets the source's prescription (ROI and POI dose references, primary first,
and its auto scale setting) and optimization functions (objectives and
constraints, as RaySearch's copy example reads them), read back and compared
before the dose is computed; what cannot be copied (a site prescription, a POI
prescription on a CT copy, LET functions) is refused before anything is made.
Beam restrictions, RBE/physical dose and beam set/total dose of a function,
robustness settings and the RBE model are not copied.

A "Machine" drop-down next to the plan lists the commissioned machines and
starts on the beam sets' Target when they share one; choosing one sets every
beam set's Target, which can still be changed per beam set.

The planning CT's imaging system (its CT-to-density conversion table) is shown
too. When it is old (its name is not a commissioned CT imaging system, or its
commissioning time differs from the commissioned one), "CT conversion table"
proposes DEFAULT_CT_TABLE (OCT3) when commissioned, else the same system when
still commissioned, else the first commissioned one; empty keeps the CT. With a system chosen and "Compute the final dose"
ticked, the CT is copied first (unticked, the CT is not copied). No
scripting call copies an examination, so, as the clinical corpus/local_scripts/copy_CT.py
does, the patient is saved (RayStation exports saved data only), the CT is
exported anonymized to a new folder in copy_CT.py's export folder
CT_EXPORT_ROOT (made first when missing and then removed again; an existing
one is kept), removed after the import (RayStation gives it new UIDs and a
new frame of reference), and it is imported into the case (named "<CT>-copied",
e.g. Treatment-261111-copied) with the chosen system,
an identity frame-of-reference registration to the original CT and that CT's
ROI geometries; the new plan is made on that copy. After the copy check, when
"Compute the final dose" is ticked (the default), each new beam set gets the
voxel size of its source's dose grid and its final dose is computed with
DOSE_ALGORITHM.

The block between the ">>> shared" and "<<< shared" lines is copied verbatim
into rs_4ddd_batch.py, which must stay one file; tests/test_4ddd_batch.py fails
when the two copies differ. Edit RANGE_SHIFTERS / MACHINE_SNOUTS there in both files.

Verbose mode: set RSMO_VERBOSE=1 or pass --verbose to print each step to stderr.
"""
import datetime
import math
import os
import queue
import sys
import threading
import time
import traceback

DOSE_ALGORITHM = "IonMonteCarlo"  # as rs_4ddd_batch.py
CT_EXPORT_MISSING = ("The CT copy exports the CT to %s, but this RayStation session cannot reach %s, the C: drive "
                     "of the PC you connect from (client drive). Connect from a PC whose C: drive is shared with "
                     "the session and convert again, or untick \"Compute the final dose\" to make the plan on the "
                     "original CT without a dose.\n\nNothing was created.")
VERBOSE = os.environ.get("RSMO_VERBOSE") == "1" or "--verbose" in getattr(sys, "argv", [])
T0 = time.time()


def log(message):
    if VERBOSE:
        print("[machine override %6.1fs] %s" % (time.time() - T0, message), file=sys.stderr)


# >>> shared machine override (identical in rs_machine_override.py and rs_4ddd_batch.py)
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value
# Per machine type (the tag in its name, matched like corpus/RS_scripts_ex/CHART_QA_2026.py: "G2" in name), its
# range shifter NAME and snouts (tools/probe_batch_failures.py, 2026-11-25: CreatePBSIonBeam(RangeShifter=...)
# takes the name; G1_LS lists SNOUT_DEG_S = 895f6df1-..., G2 SNOUT_DEG_S and SNOUT_DEG_B = 303eeb63-...). A beam
# keeps its range shifter on a machine of its own type that has it, else gets its target type's one here.
RANGE_SHIFTERS = {"G1": "SNOUT_DEG_S",   # "Small"
                  "G2": "SNOUT_DEG_B"}   # "Big"
MACHINE_SNOUTS = {"G1": ("Short", "Long"), "G2": ("Slide_in", "Slide_out")}
CT_COPY_SUFFIX = "-copied"  # the CT copy is named "<CT>-copied" (e.g. Treatment-261111-copied)
CT_COPY_ID = "anonymizedID"  # patient name and ID of the anonymized CT export, as corpus/local_scripts/copy_CT.py
CT_EXPORT_ROOT = r"\\Client\C$\RS CT backup"  # CT export folder of corpus/local_scripts/copy_CT.py; made (and removed) when missing
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
# Proposed for a deprecated beam set, by the machine type (machine_tag) of its machine: G1 -> G1, G2 -> G2
DEFAULT_MACHINES = {"G1": "G1_LS", "G2": "G2"}
DEFAULT_CT_TABLE = "OCT3"  # CT imaging system (conversion table) proposed for a CT on an old one


def commissioned_machines(machine_db):
    """Names of the commissioned ion machines, sorted."""
    return sorted(str(info["Name"]) for info in machine_db.QueryCommissionedMachineInfo(Filter={'IsIonMachine': True}))


def optional(obj, name):
    """obj.name, or None when obj has no such attribute. RayStation objects raise KeyError, not
    AttributeError, for a missing one (seen by tools/probe_rs_setters.py), so getattr's default fails."""
    try:
        return getattr(obj, name)
    except (AttributeError, KeyError):
        return None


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


def angle_changes(beam_set, rules):
    """'<beam> (collimator <old> -> <new>)' for the beams whose angle the machine of rules does not support."""
    return ["%s (collimator %g -> %g)" % (b.Name, b.InitialCollimatorAngle, rebuild_angle(b, rules))
            for b in beam_set.Beams if not collimator_allowed(b.InitialCollimatorAngle, rules["collimator"])]


def rebuild_angle(beam, rules):
    """Collimator angle of a rebuilt beam: its own when supported, else the lowest supported angle."""
    angle = beam.InitialCollimatorAngle
    return angle if collimator_allowed(angle, rules["collimator"]) else rules["collimator"][0]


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
ROI_PRESCRIPTION_TYPES = ("AverageDose", "DoseAtVolume", "MedianDose", "NearMaximumDose", "NearMinimumDose")
# Optimization functions copied, as RaySearch's "sg5_copy_optimization_functions.py": parameters per type
FUNCTION_PARAMETERS = {"MinDose": ("DoseLevel",), "MaxDose": ("DoseLevel",), "UniformDose": ("DoseLevel",),
                       "MinDvh": ("DoseLevel", "PercentVolume"), "MaxDvh": ("DoseLevel", "PercentVolume"),
                       "MinEud": ("DoseLevel", "EudParameterA"), "MaxEud": ("DoseLevel", "EudParameterA"),
                       "TargetEud": ("DoseLevel", "EudParameterA"),
                       "DoseFallOff": ("HighDoseLevel", "LowDoseLevel", "LowDoseDistance", "AdaptToTargetDoseLevels",
                                       "PenaltyType", "RelativeLowDoseWeight", "Smoothness", "VicinityExponent"),
                       "UniformityConstraint": ("PercentStdDeviation",)}


def read_prescription(beam_set, roi_names, poi_names):
    """The prescription dose references of beam_set, primary first: [(ROI or POI, name, PrescriptionType,
    DoseValue, DoseVolume, RelativePrescriptionLevel)]. Raises ValueError for one that cannot be added by
    AddRoiPrescriptionDoseReference or AddPoiPrescriptionDoseReference (e.g. a site prescription)."""
    prescription = optional(beam_set, "Prescription")
    if prescription is None:
        return []
    primary = optional(prescription, "PrimaryPrescriptionDoseReference")  # read as CHART_QA_2026.py does
    references = optional(prescription, "PrescriptionDoseReferences")
    if references is None:
        references = optional(prescription, "DosePrescriptions")  # older name (DVHs.py)
    references = list(references) if references is not None else []

    def item(reference):
        structure = optional(reference, "OnStructure")
        name = optional(structure, "Name") if structure is not None else None
        kind = "ROI" if name in roi_names else "POI" if name in poi_names else None
        kind_type = str(optional(reference, "PrescriptionType"))
        if kind is None or (kind == "ROI" and kind_type not in ROI_PRESCRIPTION_TYPES):
            raise ValueError("beam set %s: prescription %s on %s cannot be copied by script; add it by hand"
                             % (beam_set.DicomPlanLabel, kind_type, name or "no ROI or POI (a site?)"))
        volume, level = optional(reference, "DoseVolume"), optional(reference, "RelativePrescriptionLevel")
        return (kind, name, kind_type, float(reference.DoseValue), float(volume or 0.0),
                1.0 if level is None else float(level))

    found = [item(r) for r in references]
    first = item(primary) if primary is not None else None
    if first is not None:  # the primary first: the first one added becomes primary
        if first in found:
            found.remove(first)
        found.insert(0, first)
    return found


def read_functions(plan_optimization, beam_set_label):
    """Objective constituents and constraints of a plan optimization: [(FunctionType, ROI, is a constraint,
    is robust, beam specific for all beams (None when RayStation has no such member), Weight, (parameter, value)
    ...)], read as RaySearch's copy example does; parameters RayStation lacks are left out. Raises ValueError for
    a function type it does not copy (FUNCTION_PARAMETERS)."""
    objective = plan_optimization.Objective
    functions = [(f, False) for f in (objective.ConstituentFunctions if objective is not None else [])]
    functions += [(f, True) for f in plan_optimization.Constraints]
    found = []
    for function, constraint in functions:
        parameters = function.DoseFunctionParameters
        kind = optional(parameters, "FunctionType")
        if kind is None:  # dose fall-off and uniformity constraint have no FunctionType (RaySearch's example)
            kind = "DoseFallOff" if optional(parameters, "HighDoseLevel") is not None else \
                "UniformityConstraint" if optional(parameters, "PercentStdDeviation") is not None else None
        kind = "TargetEud" if kind == "UniformEud" else kind
        roi = function.ForRegionOfInterest.Name
        if kind not in FUNCTION_PARAMETERS:
            raise ValueError("beam set %s: optimization function %s on %s cannot be copied by script; add it by "
                             "hand" % (beam_set_label, kind, roi))
        values = tuple((name, optional(parameters, name)) for name in FUNCTION_PARAMETERS[kind])
        beam_specific = optional(function, "UseBeamSpecificForAllBeams")  # probe_ambiguous.py, 2026-11-24
        found.append((kind, roi, constraint, bool(function.UseRobustness),
                      None if beam_specific is None else bool(beam_specific), parameters.Weight) +
                     tuple(v for v in values if v[1] is not None))
    return found


def optimization_of(plan, beam_set_label):
    """The PlanOptimization of plan that optimizes the beam set beam_set_label."""
    for plan_optimization in plan.PlanOptimizations:
        if any(b.DicomPlanLabel == beam_set_label for b in plan_optimization.OptimizedBeamSets):
            return plan_optimization
    raise ValueError("no plan optimization for beam set %s in plan %s" % (beam_set_label, plan.Name))


def read_goals(case, plan, beam_set, on_ct_copy):
    """What copy_goals copies from beam_set of plan: (prescription references, AutoScaleToPrescription,
    optimization functions). Raises ValueError, before anything is created, for what cannot be copied, and
    for a POI prescription when the plan goes on a CT copy (POIs are not copied to it)."""
    rois = {r.Name for r in case.PatientModel.RegionsOfInterest}
    pois = {p.Name for p in case.PatientModel.PointsOfInterest}
    prescription = read_prescription(beam_set, rois, pois)
    if on_ct_copy and any(kind == "POI" for kind, *_ in prescription):
        raise ValueError("beam set %s has a POI prescription, and POIs are not copied to the CT copy; convert "
                         "without a CT conversion table or add the prescription by hand" % beam_set.DicomPlanLabel)
    plan_optimization = optimization_of(plan, beam_set.DicomPlanLabel)
    return prescription, optional(plan_optimization, "AutoScaleToPrescription"), \
        read_functions(plan_optimization, beam_set.DicomPlanLabel)


def copy_goals(case, plan, copy_set, goals):
    """Give copy_set of plan the prescription, auto scale setting and optimization functions read_goals read,
    then read them back: raises RuntimeError when they differ. Returns notes on what is not copied."""
    prescription, auto_scale, functions = goals
    for kind, name, kind_type, dose, volume, level in prescription:
        if kind == "ROI":
            copy_set.AddRoiPrescriptionDoseReference(RoiName=name, DoseVolume=volume, PrescriptionType=kind_type,
                                                     DoseValue=dose, RelativePrescriptionLevel=level)
        else:
            copy_set.AddPoiPrescriptionDoseReference(PoiName=name, DoseValue=dose, RelativePrescriptionLevel=level)
    if prescription and auto_scale is not None:
        copy_set.SetAutoScaleToPrimaryPrescription(AutoScale=bool(auto_scale))
    plan_optimization = optimization_of(plan, copy_set.DicomPlanLabel)
    for kind, roi, constraint, robust, beam_specific, weight, *values in functions:
        # UseBeamSpecificForAllBeams is read as the argument RestrictAllBeamsIndividually ("applied to all beams
        # individually"); the read-back below stops the run if RayStation stores it otherwise. RayStation refuses it
        # without RestrictToBeamSet ("It is not allowed to restrict to all beams individually without restricting to
        # beam set", 2026-11-25) and passes both itself (its CopyOptimizationProblem log: RestrictToBeamSet="<label>")
        extra = {"RestrictAllBeamsIndividually": True, "RestrictToBeamSet": copy_set.DicomPlanLabel} \
            if beam_specific else {}
        function = plan_optimization.AddOptimizationFunction(FunctionType=kind, RoiName=roi, IsConstraint=constraint,
                                                             IsRobust=robust, **extra)
        parameters = function.DoseFunctionParameters
        for name, value in [("Weight", weight)] + values:  # set only what differs from the new function's default
            if not same(optional(parameters, name), value):  # (RaySearch's example sets all but AdaptToTarget...)
                setattr(parameters, name, value)
    rois = {r.Name for r in case.PatientModel.RegionsOfInterest}
    pois = {p.Name for p in case.PatientModel.PointsOfInterest}
    copied = (read_prescription(copy_set, rois, pois), optional(plan_optimization, "AutoScaleToPrescription"),
              read_functions(plan_optimization, copy_set.DicomPlanLabel))
    for item, value, copy_value in zip(("prescription", "auto scale to prescription", "optimization functions"),
                                       (prescription, auto_scale if prescription else copied[1], sorted(functions,
                                                                                               key=repr)),
                                       (copied[0], copied[1], sorted(copied[2], key=repr))):
        if not same_goal(value, copy_value):
            raise RuntimeError("the %s of beam set %s differ from the source: %s instead of %s"
                               % (item, copy_set.DicomPlanLabel, copy_value, value))
    notes = ["%s: prescription (%d) and %d optimization functions copied; restrictions to single beams, RBE or "
             "physical dose and beam set or total dose of the functions are not read by this script: check them"
             % (copy_set.DicomPlanLabel, len(prescription), len(functions))]
    if any(robust for _, _, _, robust, *_ in functions):
        notes.append("%s: robust functions copied, but not the robustness settings: set them before optimizing"
                     % copy_set.DicomPlanLabel)
    return notes


def same_goal(value, copy_value):
    """same() that also walks tuples (prescription and function entries)."""
    if isinstance(value, (list, tuple)) and isinstance(copy_value, (list, tuple)):
        return len(value) == len(copy_value) and all(same_goal(a, b) for a, b in zip(value, copy_value))
    return same(value, copy_value)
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


def dated_plan_name(plan_name, day):
    """Name of the plan made from plan_name on day (a date): '<plan>-<YYMMDD>', e.g. 1st-lung-261125."""
    return "%s-%s" % (plan_name, day.strftime("%y%m%d"))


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


# <<< shared machine override


# ----------------------------------------------------------------------------- standalone script

def patient_plans(patient, machine_db):
    """(plans [(case, plan)] in patient order, commissioned machines, CT imaging systems, their times): what the
    window needs before a plan is chosen. No beam set is read, so this is quick; plan_rows reads a chosen plan."""
    keys = [(case.CaseName, plan.Name) for case in patient.Cases for plan in case.TreatmentPlans]
    machines = commissioned_machines(machine_db)
    systems, times = ct_imaging_systems(patient, machine_db)
    log("%d plans; commissioned ion machines: %s" % (len(keys), ", ".join(machines)))
    return keys, machines, systems, times


def plan_rows(case, plan, machine_db, machines, systems, times, rules, commission_times=None):
    """One row per beam set of plan with its machine state, collimator angles, per commissioned machine the
    rebuild problems (from beam_facts, read once), the target (its own machine when commissioned) checked by
    check_targets, and its planning CT's imaging system, its state and the proposed system. "source" holds the
    beam set for later check_targets calls. rules {machine: machine_rules} is the cache check_targets fills;
    commission_times is machine_problem's cache."""
    started = time.time()
    rows = []
    for bs in plan.BeamSets:
        machine = bs.MachineReference.MachineName
        problem = machine_problem(machine_db, bs.MachineReference, machines, commission_times)
        exam = bs.GetPlanningExamination()
        reference = optional(exam.EquipmentInfo, "ImagingSystemReference")
        system = reference.ImagingSystemName if reference is not None else ""
        ct_problem = imaging_problem(exam, systems, times)
        facts = beam_facts(bs)
        rows.append({"case": case.CaseName, "plan": plan.Name, "beam_set": bs.DicomPlanLabel,
                     "exam": exam.Name, "machine": machine, "problem": problem,
                     "collimator": ", ".join(sorted({"%g" % b.InitialCollimatorAngle for b in bs.Beams})),
                     "rebuild_problems": {m: rebuild_problems(bs, m, facts) for m in machines},
                     "angle_changes": {}, "feasibility": {}, "source": bs,
                     "target": proposed_machine(machine, problem, machines) if problem else machine,
                     "ct_system": system, "ct_problem": ct_problem,
                     "ct_target": proposed_imaging_system(system, ct_problem, systems)})
    check_targets([(row, row["target"]) for row in rows], machine_db, rules)
    print("machine override: plan %s read in %.1f s: %d beam sets, %d deprecated, %d on an old CT imaging system"
          % (plan.Name, time.time() - started, len(rows), sum(bool(r["problem"]) for r in rows),
             sum(bool(r["ct_problem"]) for r in rows)), file=sys.stderr)
    return rows


def check_targets(pairs, machine_db, rules):
    """For each (row, target machine) not yet checked: the beams whose collimator angle the target does not
    support (row["angle_changes"][target]) and, when the row's machine is deprecated, MachineFeasibilityTest for
    the target (row["feasibility"]). A machine is read (machine_rules, cached in rules) and tested only when it
    is a beam set's target: loading every commissioned machine and testing each was the slow part of reading
    a plan."""
    for row, target in pairs:
        if not target or target in row["angle_changes"]:
            continue
        if target not in rules:
            rules[target] = machine_rules(machine_db, target)
        row["angle_changes"][target] = angle_changes(row["source"], rules[target])
        if row["problem"]:
            row["feasibility"].update(feasibility(row["source"], [target]))


def copy_jobs(rows, plan_names, selected, day):
    """Plans to create for the selected (case, plan) keys: ([(case, source plan, new plan, exam,
    [(beam set, target)], imaging system for a copy of the CT or '')], errors, warnings). The new plan is
    dated_plan_name(plan, day). Every beam set
    of a selected plan is copied. A plan is skipped (error) when its new name is taken, a beam set has no
    target or a beam cannot go to it, so nothing is created for it; a MachineFeasibilityTest message is
    only a warning."""
    jobs, errors, warnings, skipped = {}, [], [], set()
    for row in rows:
        key = (row["case"], row["plan"])
        if key not in selected:
            continue
        if key not in jobs:
            jobs[key] = (row["case"], row["plan"], dated_plan_name(row["plan"], day), row["exam"], [],
                         row.get("ct_target", ""))
            if jobs[key][2] in plan_names.get(row["case"], []):
                errors.append("%s: plan %s already exists in case %s (already converted)"
                              % (row["plan"], jobs[key][2], row["case"]))
                skipped.add(key)
        where = "%s/%s" % (row["plan"], row["beam_set"])
        if not row["target"]:
            errors.append("%s: no target machine" % where)
            skipped.add(key)
        problems = row["rebuild_problems"].get(row["target"], [])
        errors += ["%s: %s" % (where, p) for p in problems]
        if problems:
            skipped.add(key)
        if row["feasibility"].get(row["target"]):
            warnings.append("%s: MachineFeasibilityTest for %s: %s" % (where, row["target"],
                                                                     row["feasibility"][row["target"]]))
        jobs[key][4].append((row["beam_set"], row["target"]))
    return [job for key, job in jobs.items() if key not in skipped], errors, warnings


def compute_final_dose(plan, sources, progress=None):
    """Give each beam set of plan the voxel size of its source beam set's dose grid and compute its dose
    with DOSE_ALGORITHM, as rs_4ddd_batch.py does for its phase plans."""
    for copy_set, source in zip(plan.BeamSets, sources):
        if progress:
            progress("%s: computing the dose (%s)" % (copy_set.DicomPlanLabel, DOSE_ALGORITHM), 0, 0)
        voxel = source.GetDoseGrid().VoxelSize
        copy_set.SetDefaultDoseGrid(VoxelSize={k: getattr(voxel, k) for k in "xyz"})
        copy_set.ComputeDose(ComputeBeamDoses=True, DoseAlgorithm=DOSE_ALGORITHM, ForceRecompute=True,
                             RunEntryValidation=True)
        changed = [(b.Name, s.BeamMU, b.BeamMU) for b, s in zip(copy_set.Beams, source.Beams)
                   if not same(round(s.BeamMU, 4), round(b.BeamMU, 4))]
        if changed:  # e.g. scaled to the copied prescription
            raise RuntimeError("the dose computation of %s changed beam MU: %s" % (copy_set.DicomPlanLabel, ", ".join(
                "%s %.4g instead of %.4g" % (name, mu, source_mu) for name, source_mu, mu in changed)))


def run_copies(patient, jobs, machine_db, progress=None, patient_db=None, compute_dose=True, clinic_db=None):
    """Create the planned copies and, with compute_dose, compute their dose, each on a copy of its CT when
    the job names an imaging system; without compute_dose the CT is not copied (its table only matters for
    the dose) and the plan goes on the original CT. Returns (created plan names, notes on the copies,
    errors). Stops at the first failure. progress is passed to copy_plan_to_machine."""
    created, notes = [], []
    for case_name, plan_name, new_plan, exam, beam_sets, imaging_system in jobs:
        times, started = [], time.time()

        def lap(stage, times=times):
            nonlocal started
            times.append("%s %.1f s" % (stage, time.time() - started))
            started = time.time()

        case = patient.Cases[case_name]
        source = case.TreatmentPlans[plan_name]
        sources = [source.BeamSets[bs] for bs, _ in beam_sets]
        log("copy %s to %s: %s" % (plan_name, new_plan, ", ".join("%s on %s" % bt for bt in beam_sets)))
        try:
            on_ct_copy = bool(imaging_system and compute_dose)
            goals = [read_goals(case, source, bs, on_ct_copy) for bs in sources]  # refused before anything is made
            if imaging_system and not compute_dose:
                notes.append("CT %s not copied with imaging system %s (no dose computation)" % (exam, imaging_system))
            elif imaging_system:
                if progress:
                    progress("copying CT %s (imaging system %s)" % (exam, imaging_system), 0, 0)
                copied = copy_examinations(patient, case, [(case.Examinations[exam], imaging_system)], patient_db,
                                           clinic_db)[exam]
                notes.append("CT %s copied to %s with imaging system %s" % (exam, copied, imaging_system))
                exam = copied
                lap("CT copy")
            plan, plan_notes = copy_plan_to_machine(case, new_plan, exam,
                                                    [(bs, target, name)
                                                     for bs, (name, target) in zip(sources, beam_sets)],
                                                    machine_db, progress)
            lap("beam rebuild")
            for copy_set, goal in zip(plan.BeamSets, goals):
                if progress:
                    progress("%s: copying the prescription and optimization functions" % copy_set.DicomPlanLabel, 0, 0)
                plan_notes += copy_goals(case, plan, copy_set, goal)
            if compute_dose:
                compute_final_dose(plan, sources, progress)
                lap("dose")
        except Exception as error:
            print("machine override: %s -> %s failed:\n%s" % (plan_name, new_plan, traceback.format_exc()),
                  file=sys.stderr)
            return created, notes, ["%s -> %s: %s: %s" % (plan_name, new_plan, type(error).__name__, error)]
        print("machine override: %s -> %s took %s" % (plan_name, new_plan, ", ".join(times)), file=sys.stderr)
        created.append("%s / %s" % (case_name, new_plan))
        notes += plan_notes + ["dose computed on %s with %s" % (exam, DOSE_ALGORITHM) if compute_dose
                               else "dose not computed"]
    return created, notes, []


def plan_choices(keys):
    """{drop-down label: (case, plan)} in patient order; the case is named only when the patient has several.
    Plans are not marked deprecated: that needs their beam sets read, which is done only for the chosen plan."""
    several = len({case for case, _ in keys}) > 1
    return {("%s / %s" % key if several else key[1]): key for key in keys}


class App:
    """A plan drop-down (empty at first), a Machine drop-down that sets every Target, the planning CT
    with a CT conversion table drop-down and, for the chosen plan only, its beam sets with machine,
    state, collimator angles and a Target drop-down; "Convert this plan" copies it to "<Plan>-<YYMMDD>"
    (on a copy of the CT when a conversion table is chosen) and, optionally, computes its dose."""

    COLUMNS = ("BeamSet", "Machine", "State", "Collimator", "Target")

    def __init__(self, root, patient, machine_db, patient_db, clinic_db):
        import tkinter as tk
        from tkinter import messagebox, ttk
        self.tk, self.ttk, self.messagebox = tk, ttk, messagebox
        self.root, self.patient, self.machine_db, self.patient_db = root, patient, machine_db, patient_db
        self.clinic_db = clinic_db
        root.title("Deprecated machine override: %s" % patient.PatientID)
        top = ttk.Frame(root, padding=8)
        top.grid(row=0, column=0, sticky="we")
        ttk.Label(top, text="Plan:").grid(row=0, column=0, sticky="w")
        self.plan = tk.StringVar()
        self.plan_box = ttk.Combobox(top, textvariable=self.plan, state="readonly", width=48)
        self.plan_box.grid(row=0, column=1, padx=4, sticky="w")
        self.plan_box.bind("<<ComboboxSelected>>", lambda event: self.show_plan())
        ttk.Label(top, text="Machine:").grid(row=0, column=2, padx=(12, 0), sticky="w")
        self.machine = tk.StringVar()
        self.machine_box = ttk.Combobox(top, textvariable=self.machine, state="readonly", width=18)
        self.machine_box.grid(row=0, column=3, padx=4, sticky="w")
        self.machine_box.bind("<<ComboboxSelected>>", lambda event: self.set_targets())
        self.ct = tk.StringVar()
        ttk.Label(top, textvariable=self.ct).grid(row=1, column=0, columnspan=2, pady=(6, 0), sticky="w")
        ttk.Label(top, text="CT conversion table:").grid(row=1, column=2, padx=(12, 0), pady=(6, 0), sticky="w")
        self.ct_target = tk.StringVar()
        self.ct_box = ttk.Combobox(top, textvariable=self.ct_target, state="readonly", width=18)
        self.ct_box.grid(row=1, column=3, padx=4, pady=(6, 0), sticky="w")
        self.ct_box.bind("<<ComboboxSelected>>", lambda event: self.show_notes())
        self.table = ttk.Frame(root, padding=(8, 0))
        self.table.grid(row=1, column=0, sticky="we")
        self.notes = tk.StringVar()
        self.notes_label = ttk.Label(root, textvariable=self.notes, wraplength=600, justify="left", padding=8)
        self.notes_label.grid(row=2, column=0, sticky="w")
        bottom = ttk.Frame(root, padding=8)
        bottom.grid(row=3, column=0, sticky="we")
        self.save = tk.BooleanVar(value=True)
        ttk.Checkbutton(bottom, text="Save patient when the copy succeeds", variable=self.save).grid(
            row=0, column=0, sticky="w")
        self.compute_dose = tk.BooleanVar(value=True)
        ttk.Checkbutton(bottom, text="Compute the final dose (%s)" % DOSE_ALGORITHM, variable=self.compute_dose
                        ).grid(row=1, column=0, sticky="w")
        self.convert_button = ttk.Button(bottom, text="Convert this plan", command=self.copy)
        self.convert_button.grid(row=0, column=1, rowspan=2, padx=8)
        ttk.Label(bottom, text='The copy is named "<Plan>-<YYMMDD>" (today); the original plan is not changed.'
                  ).grid(row=2, column=0, columnspan=2, sticky="w")
        self.status = tk.StringVar(value="Idle.")
        ttk.Label(bottom, textvariable=self.status).grid(row=3, column=0, columnspan=2, pady=(8, 0), sticky="w")
        self.bar = ttk.Progressbar(bottom, length=600, maximum=100)
        self.bar.grid(row=4, column=0, columnspan=2, pady=2, sticky="we")
        self.controls = [self.plan_box, self.machine_box, self.ct_box, self.convert_button]  # off while reading
        self.rules, self.commission_times = {}, {}  # per machine, read once (machine_rules, machine_problem)
        self.refresh()

    def refresh(self):
        """List the patient's plans (names only, none chosen) from a background thread, so the window is usable at
        once; a plan's beam sets are read only when it is chosen (show_plan)."""
        self.plan_keys, self.rows = {}, {}  # rows: plan_rows per (case, plan) read so far
        self.plan.set("")
        self.show_plan()
        self.in_background("the patient's plans", lambda: patient_plans(self.patient, self.machine_db), self.listed)

    def in_background(self, what, work, done):
        """Run work() in a background thread with the controls and Target drop-downs off (one RayStation reader at
        a time) and call done(its result) on the Tk thread.
        Only the Tk thread touches the window: the thread hands its result over through a queue polled every
        100 ms. On failure the error is shown and only the plan box comes back (once plans are listed)."""
        for widget in self.controls + self.boxes:
            widget.state(["disabled"])
        self.notes.set("Reading %s ..." % what)
        self.notes_label.configure(foreground="black")
        found = queue.Queue()

        def run():
            try:
                found.put((work(), None))
            except Exception as error:
                print(traceback.format_exc(), file=sys.stderr)
                found.put((None, error))

        def poll():
            try:
                result, error = found.get_nowait()
            except queue.Empty:
                self.root.after(100, poll)
                return
            if error is None:
                for widget in self.controls + self.boxes:
                    widget.state(["!disabled"])
                done(result)
                return
            self.notes.set("Could not read %s: %s" % (what, error))
            self.notes_label.configure(foreground="red")
            if self.plan_keys:
                self.plan_box.state(["!disabled"])
            self.messagebox.showerror("Machine override", "Could not read %s:\n%s" % (what, error), parent=self.root)

        threading.Thread(target=run, name="machine override read", daemon=True).start()
        self.root.after(100, poll)

    def listed(self, result):
        """Fill the drop-downs with the plans, machines and CT imaging systems patient_plans found."""
        keys, self.machines, self.systems, self.times = result
        self.plan_keys = plan_choices(keys)
        self.plan_box["values"] = list(self.plan_keys)
        self.machine_box["values"] = [""] + self.machines
        self.ct_box["values"] = [""] + self.systems
        self.show_plan()

    def read_plan(self, key):
        """plan_rows of the plan key (case, plan), read in the RayStation thread of in_background."""
        case = self.patient.Cases[key[0]]
        return plan_rows(case, case.TreatmentPlans[key[1]], self.machine_db, self.machines, self.systems,
                         self.times, self.rules, self.commission_times)

    def show_plan(self):
        """Beam sets of the chosen plan, one row each, read in the background the first time it is chosen; the
        Machine box starts on the beam sets' Target when they all have the same one, the CT row
        on the plan's CT and its proposed conversion table."""
        for child in self.table.winfo_children():
            child.destroy()
        key = self.plan_keys.get(self.plan.get())
        self.shown, self.targets, self.boxes = self.rows.get(key, []), [], []  # boxes: the Target drop-downs
        if not self.shown:  # no plan, a plan not read yet, or one without beam sets
            for var in (self.machine, self.ct, self.ct_target):
                var.set("")
        if key is not None and key not in self.rows:
            def read(rows):
                self.rows[key] = rows
                self.show_plan()
            self.in_background("plan %s" % key[1], lambda: self.read_plan(key), read)
            return
        if not self.shown:
            self.notes.set("Choose a plan to convert." if key is None else "Plan %s has no beam sets." % key[1])
            self.notes_label.configure(foreground="black")
            return
        targets = {row["target"] for row in self.shown}
        self.machine.set(targets.pop() if len(targets) == 1 else "")
        first = self.shown[0]
        self.ct.set("CT %s: %s (%s)" % (first["exam"], first["ct_system"] or "no imaging system",
                                        first["ct_problem"] or "current"))
        self.ct_target.set(first["ct_target"])
        for c, title in enumerate(self.COLUMNS):
            self.ttk.Label(self.table, text=title, font=("TkDefaultFont", 9, "bold")).grid(
                row=0, column=c, padx=4, sticky="w")
        for r, row in enumerate(self.shown, start=1):
            values = [row["beam_set"], row["machine"], row["problem"] or "current", row["collimator"]]
            for c, value in enumerate(values):
                label = self.ttk.Label(self.table, text=value)
                label.grid(row=r, column=c, padx=4, pady=1, sticky="w")
                if c == 2 and row["problem"]:
                    label.configure(foreground="red")
            var = self.tk.StringVar(value=row["target"])
            box = self.ttk.Combobox(self.table, textvariable=var, values=[""] + self.machines, state="readonly",
                                    width=18)
            box.grid(row=r, column=4, padx=4, pady=1)
            box.bind("<<ComboboxSelected>>", lambda event: self.show_notes())
            self.targets.append(var)
            self.boxes.append(box)
        self.show_notes()

    def set_targets(self):
        """Give every shown beam set the machine chosen in the Machine box."""
        for var in self.targets:
            var.set(self.machine.get())
        self.show_notes()

    def show_notes(self):
        """Problems (red) or warnings (orange) of the shown beam sets for their chosen targets and CT; a target not
        yet checked (check_targets) is checked in the background first."""
        pending = [(row, var.get()) for row, var in zip(self.shown, self.targets)
                   if var.get() and var.get() not in row["angle_changes"]]
        if pending:
            self.in_background("machine %s" % ", ".join(sorted({target for _, target in pending})),
                               lambda: check_targets(pending, self.machine_db, self.rules), lambda _: self.show_notes())
            return
        if not self.shown:  # the Machine or CT box was changed before a plan was chosen
            return
        problems, warnings = [], []
        first = self.shown[0]
        if first["ct_problem"] and not self.ct_target.get():
            warnings.append("CT %s: imaging system %s is %s; choose a CT conversion table to compute on a copy "
                            "of the CT" % (first["exam"], first["ct_system"], first["ct_problem"]))
        for row, var in zip(self.shown, self.targets):
            target = var.get()
            problems += ["%s: %s" % (row["beam_set"], p) for p in row["rebuild_problems"].get(target, [])]
            if row["angle_changes"].get(target):
                warnings.append("%s: %s does not support the angle: %s" % (row["beam_set"], target,
                                                                            ", ".join(row["angle_changes"][target])))
            if row["feasibility"].get(target):
                warnings.append("%s: MachineFeasibilityTest for %s (warning only): %s"
                                % (row["beam_set"], target, row["feasibility"][target]))
        self.notes.set("\n".join(problems + warnings))
        self.notes_label.configure(foreground="red" if problems else "dark orange")

    def copy(self):
        key = self.plan_keys.get(self.plan.get())
        if key is None:
            self.messagebox.showwarning("Machine override", "Choose a plan first.", parent=self.root)
            return
        rows = [dict(row, target=var.get(), ct_target=self.ct_target.get())
                for row, var in zip(self.shown, self.targets)]
        plan_names = {case.CaseName: [p.Name for p in case.TreatmentPlans] for case in self.patient.Cases}
        jobs, errors, warnings = copy_jobs(rows, plan_names, {key}, datetime.date.today())
        if not jobs:
            self.messagebox.showwarning("Machine override", "Cannot convert %s:\n\n%s" % (key[1], "\n".join(errors)),
                                        parent=self.root)
            return
        _, plan, new, exam, beam_sets, system = jobs[0]
        drive = os.path.dirname(CT_EXPORT_ROOT)  # copy_examinations makes CT_EXPORT_ROOT itself when missing
        if system and self.compute_dose.get() and not os.path.isdir(drive):
            self.messagebox.showerror("Machine override", CT_EXPORT_MISSING % (CT_EXPORT_ROOT, drive), parent=self.root)
            return
        ct = ("First the patient is saved and CT %s is copied with conversion table %s; the plan is made on the "
              "copy. If a conversion failed before, cancel and close the patient without saving first: this save "
              "would keep what the failed run left.\n\n" % (exam, system)) if system and self.compute_dose.get() else ""
        notes = "\n\nWarnings:\n" + "\n".join(warnings) if warnings else ""
        dose = " and compute its dose (%s)" % DOSE_ALGORITHM if self.compute_dose.get() else " (no dose computation)"
        question = "Create %s from %s%s?\n\n%s%s%s" % (
            new, plan, dose, ct, "\n".join("%s on %s" % bt for bt in beam_sets), notes)
        if not self.messagebox.askokcancel("Machine override", question, parent=self.root):
            return
        self.convert_button.state(["disabled"])
        try:
            created, notes, failed = run_copies(self.patient, jobs, self.machine_db, self.show_progress,
                                                self.patient_db, self.compute_dose.get(), self.clinic_db)
        finally:
            self.convert_button.state(["!disabled"])
        self.status.set("Failed: %s" % failed[0] if failed else "Done: %s" % created[0])
        if failed:  # the script ends: a retry in this window could save what the failed run left (the CT copy saves)
            self.messagebox.showerror(
                "Machine override", "Failed:\n%s\n\nThe full traceback is in the script log. What this run "
                "created was not saved. Close the patient without saving to discard the incomplete plan (and CT "
                "copy), then run the script again.\n\nThe script ends when you close this message."
                % "\n".join(failed), parent=self.root)
        else:
            if self.save.get():
                self.patient.Save()
            self.messagebox.showinfo("Machine override", "Created %s.%s%s\n\nThe script ends when you close "
                                     "this message." % (created[0], "".join("\n" + note for note in notes),
                                                        "\n\nPatient saved." if self.save.get()
                                                        else "\n\nPatient NOT saved."), parent=self.root)
        self.root.destroy()  # ends mainloop, and with it the script

    def show_progress(self, text, done, total):
        """Current step (CT copy, beam and layer, dose) and the share of layers done (total 0: a step without
        layers, the bar stays); redrawn at once (RayStation calls run on this thread, so the window is not
        otherwise repainted until the copy ends)."""
        self.status.set("%s   (%d/%d layers)" % (text, done, total) if total else text)
        if total:
            self.bar["value"] = 100.0 * done / total
        log(text)
        self.root.update_idletasks()


def main():
    import tkinter as tk

    from connect import get_current
    root = tk.Tk()
    App(root, get_current("Patient"), get_current("MachineDB"), get_current("PatientDB"), get_current("ClinicDB"))
    root.mainloop()


if __name__ == "__main__":
    main()
