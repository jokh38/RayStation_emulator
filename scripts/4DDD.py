
import math
import os
import random
import re
import sys
import time
import tkinter as tk
from tkinter import messagebox, ttk

import numpy as np
from connect import *
from connect import get_current, set_progress

# 2026-11-26 revision (scripts/rs_4ddd_batch.py does the same, docs/core/decision.md): when the spots a phase keeps
# leave a layer with a gap, RemoveSpots joins the runs with one segment that carries the next spot's MU over the gap.
# RayStation refuses it below the line weight limit ("All line segments for beam ... are not deliverable because
# line weights are outside machine limits") and spreads that MU over the gap when it passes. Such a patient's phase
# plans are rebuilt instead: each beam from its phase layers with a filler spot before each gap (with_gap_fill),
# weighted for FILL_MARGIN x the source's fewest MU per cm on the segment crossing the gap, and BeamMU keeping each
# spot's MU. A patient without gaps keeps the alternative plans and RemoveSpots of the original.
FILL_MARGIN = 1.05             # fillers' MU per cm = this x their layer's fewest (fill_layers)
LINE_SEGMENT_TOLERANCE = 3e-4  # cm, as in RaySearch's "Line Scanning - line segment adjustment.py"
TREATMENT_TECHNIQUES = {"PencilBeamScanning": "ProtonPencilBeamScanning"}  # DeliveryTechnique -> AddNewBeamSet value
# 2026-12-01 revision (e1.txt: "Statistical uncertainty must be set in order to compute dose" at D_00 of the 2018
# 1st-Lung plan, as rs_4ddd_start_phases.py met it): phase beam sets without a Monte Carlo statistical uncertainty
# get the source's, else the site's (compute_dose), and phase CTs on an old conversion table are computed on copies
# (copy_phase_cts, or an earlier run's: reusable_copy), as the batch and rs_4ddd_start_phases.py do.
CT_COPY_SUFFIX = "-copied"     # phase_index_of reads a CT copy of the batch ("<CT>-copied") too
CT_COPY_ID = "anonymizedID"  # patient name and ID of the anonymized CT export, as corpus/local_scripts/copy_CT.py
CT_EXPORT_ROOT = r"\\Client\C$\RS CT backup"  # CT export folder of corpus/local_scripts/copy_CT.py; made (and removed) when missing
DEFAULT_CT_TABLE = "OCT3"  # CT imaging system (conversion table) proposed for a CT on an old one
DOSE_ALGORITHM = "IonMonteCarlo"
DIR_GROUP = "4DD_HDR"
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
VERBOSE = os.environ.get("RS4DDD_VERBOSE") == "1"


# Functions copied from scripts/rs_4ddd_batch.py (tests/test_4ddd_batch.py checks that they stay the same)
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


def phase_of(exam_name):
    """Phase index of a 4DCT phase, read as the original reads it from 'D_<phase CT>'[2:4]."""
    return int(int(exam_name[:2]) / 10)


def machine_of(beam_set):
    """{'name', 'shortest' (minimum line scan length, cm), 'range_shifters' {RangeShifterId: Name}} of the beam set's
    machine; the scan length as RaySearch's line segment adjustment script computes it."""
    name = beam_set.MachineReference.MachineName
    machine = get_current("MachineDB").GetTreatmentMachine(machineName=name, lockMode=None)
    scanning = machine.BeamQualities[0].ScanningProperties
    return {'name': name, 'shortest': scanning.BeamScanningMaximumSpeed[0] * scanning.SpotDeliveryTimeResolution * 100,
            'range_shifters': {str(r.RangeShifterId): str(r.Name) for r in machine.RangeShifters}}


def rebuild_phase_plan(case, beam_set, plan_name, exam_name, beams, phase_beam, fill, machine):
    """New plan plan_name on exam_name with a beam set like beam_set on its machine, every beam made again (as the
    machine override copy does) from its layers in the phase of exam_name with gap fillers (fill_layers; fill: their
    margin) and BeamMU keeping each spot's MU; returns (plan, fillers, MU they add). Every beam is made again because a
    scripted layer can only go into a new beam (BeamMU cannot be set on an existing one)."""
    phase = phase_of(exam_name)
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
    new_set.SetDefaultDoseGrid(VoxelSize={'x': 0.2, 'y': 0.2, 'z': 0.2})
    return plan, fillers, added


def evaluation_doses_on(case, exam_name):
    """The evaluation doses on exam_name (rs_4ddd_batch.py), [] when none."""
    evaluations = case.TreatmentDelivery.FractionEvaluations
    if not len(evaluations):
        return []
    for dose_on_exam in evaluations[0].DoseOnExaminations:
        if dose_on_exam.OnExamination.Name == exam_name:
            return list(dose_on_exam.DoseEvaluations)
    return []

def log(message):
    """Verbose detail to stderr (RS4DDD_VERBOSE=1; the copied CT functions log through it)."""
    if VERBOSE:
        print("[4DDD] %s" % message, file=sys.stderr)


# Functions copied from scripts/rs_4ddd_batch.py (and reusable_copy from scripts/rs_4ddd_start_phases.py;
# tests/test_emulator_observations.py checks that they stay the same)
def optional(obj, name):
    """obj.name, or None when obj has no such attribute. RayStation objects raise KeyError, not
    AttributeError, for a missing one (seen by tools/probe_rs_setters.py), so getattr's default fails."""
    try:
        return getattr(obj, name)
    except (AttributeError, KeyError):
        return None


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



class GUIProgram:
    def __init__(self, master):
        # self.resp_points = []
        # self.var_plan_name = tk.StringVar()
        # self.var_4DCT_name = tk.StringVar()
        self.orig_exam_name = []
        self.s4DGlist = []
        self.list_mcPN = []

        self.master = master
        self.master.title("4D dynamic dose calculator")
        self.create_widgets()

    def create_widgets(self):
        case = get_current("Case")
        # ------------------------------------------------------------------------------------
        # Frame: Input parameters
        self.frame_a0 = ttk.LabelFrame(self.master, text="Write:")
        self.frame_a0.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")

        self.var_new_name = tk.StringVar(value = '4DDD')
        new_plan_name_label = ttk.Label(self.frame_a0, text = "[New plan name]: ")
        new_plan_name_label.grid(row=0, column=0, padx=5, pady=5, sticky="nsew")
        entry = tk.Entry(self.frame_a0, textvariable = self.var_new_name)
        entry.grid(row=1, column=0, padx=5, pady=5, sticky="nsew")

        self.var_period = tk.StringVar(value = '4')
        rep_period_label = ttk.Label(self.frame_a0, text = "[Resp. period]: ")
        rep_period_label.grid(row=2, column=0, padx=5, pady=5, sticky="nsew")
        entry_period = tk.Entry(self.frame_a0, textvariable=self.var_period)
        entry_period.grid(row=3, column=0, padx=5, pady=5, sticky="nsew")

        # ------------------------------------------------------------------------------------
        # Select plans and CTs:
        self.frame_a = ttk.LabelFrame(self.master, text="Select:")
        self.frame_a.grid(row=0, column=1, padx=10, pady=10, sticky="nsew")

        # ipp = 0
        self.var_plan_name = tk.StringVar(value = case.TreatmentPlans[0].Name)
        options_plan = []
        for i_plan in case.TreatmentPlans:
            options_plan.append(i_plan.Name)

        dd_plan_label = ttk.Label(self.frame_a, text = "[PLAN]                    ")
        dd_plan_label.grid(row=0, column=0, padx=5, pady=5, sticky="nsew")

        dd_plan = ttk.OptionMenu(self.frame_a, self.var_plan_name, options_plan[0], *options_plan)
        dd_plan.grid(row=1, column=0, padx=5, pady=5, sticky="nsew")

        self.var_4DCT_name = tk.StringVar(value = case.ExaminationGroups[0].Name)
        options_4DCT = []

        for i_exam in case.ExaminationGroups:
            options_4DCT.append(i_exam.Name)

        dd_4DCT_label = ttk.Label(self.frame_a, text = "[4DCT]                    ")
        dd_4DCT_label.grid(row=2, column=0, padx=5, pady=5, sticky="nsew")

        dd_4DCT = ttk.OptionMenu(self.frame_a, self.var_4DCT_name, options_4DCT[0], *options_4DCT)
        dd_4DCT.grid(row=3, column=0, padx=5, pady=5, sticky="nsew")

        # ------------------------------------------------------------------------------------
        # Frame B:
        self.frame_b = ttk.LabelFrame(self.master, text="Starting phase")
        self.frame_b.grid(row=0, column=2, padx=10, pady=10, sticky="nsew")

        dd_4DCT_label = ttk.Label(self.frame_b, text = "[Starting phase]          ")
        dd_4DCT_label.grid(row=0, column=0, padx=5, columnspan=2, pady=5, sticky="nsew")

        list_start_phase = ["00", "10", "20", "30", "40", "50", "60", "70", "80", "90", "random"]

        self.var_start_phase = tk.StringVar(value = list_start_phase[-1])
        pop_down_start_phase = ttk.OptionMenu(self.frame_b, self.var_start_phase, list_start_phase[-1], *list_start_phase)
        pop_down_start_phase.grid(row=1, column=0, padx=5, columnspan=2, pady=5, sticky="nsew")

        del_eval_dose_label = ttk.Label(self.frame_b, text = "[Final dose only] ")
        del_eval_dose_label.grid(row=2, column=0, padx=5, columnspan=2, pady=5, sticky="nsew")

        self.var_del_eval_dose = tk.IntVar(value=0)
        ttk.Radiobutton(self.frame_b, text="No", variable=self.var_del_eval_dose, value=0).grid(row=3, column=0, sticky="nsew")
        ttk.Radiobutton(self.frame_b, text="Yes", variable=self.var_del_eval_dose, value=1).grid(row=3, column=1, sticky="nsew")

        # ------------------------------------------------------------------------------------
        # Frame: Button for computing 4DDD
        self.frame_d0 = ttk.LabelFrame(self.master, text="Compute 4DDD")
        self.frame_d0.grid(row=0, column=3, padx=10, pady=10, sticky="nsew")

        self.btn_start = ttk.Button(self.frame_d0, text="Start", command=self.compute_4DDD).grid(row=0, column=0, padx=5, pady=5)

        # # ------------------------------------------------------------------------------------
        # # Frame:
        # self.frame_b0 = ttk.LabelFrame(self.master, text="Some")
        # self.frame_b0.grid(row=1, column=0, padx=10, pady=10, sticky="nsew")
        #
        # # ------------------------------------------------------------------------------------
        # # Frame: Switch - Dose for each phase
        # self.frame_c0 = ttk.LabelFrame(self.master, text="Phase vs Amp.")
        # self.frame_c0.grid(row=1, column=1, padx=10, pady=10, sticky="nsew")
        #
        # self.var_phase_amp = tk.IntVar(value=0)
        # ttk.Radiobutton(self.frame_c0, text="Phase", variable=self.var_phase_amp, value=0).grid(row=0, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_c0, text="Amplitude", variable=self.var_phase_amp, value=1).grid(row=1, column=0, sticky="w")
        #
        # # ------------------------------------------------------------------------------------
        # # Frame C:
        # self.frame_c = ttk.LabelFrame(self.master, text="Resp. signal")
        # self.frame_c.grid(row=1, column=2, padx=10, pady=10, sticky="nsew")
        #
        # self.var_rsp_pattern = tk.IntVar(value=3)
        # ttk.Radiobutton(self.frame_c, text="Sine", variable=self.var_rsp_pattern, value=1, command=self.update_resp_signal).grid(row=0, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_c, text="Tail", variable=self.var_rsp_pattern, value=2, command=self.update_resp_signal).grid(row=1, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_c, text="Long-tail", variable=self.var_rsp_pattern, value=3, command=self.update_resp_signal).grid(row=2, column=0, sticky="w")
        #
        # # ------------------------------------------------------------------------------------
        # # Frame D:
        # self.frame_d = ttk.LabelFrame(self.master, text="Gating window")
        # self.frame_d.grid(row=1, column=3, padx=10, pady=10, sticky="nsew")
        #
        # self.var_gating_window = tk.IntVar(value=20)
        # ttk.Radiobutton(self.frame_d, text="5%", variable=self.var_gating_window, value=5).grid(row=0, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_d, text="10%", variable=self.var_gating_window, value=10).grid(row=1, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_d, text="15%", variable=self.var_gating_window, value=15).grid(row=2, column=0, sticky="w")
        # ttk.Radiobutton(self.frame_d, text="20%", variable=self.var_gating_window, value=20).grid(row=3, column=0, sticky="w")

        # ------------------------------------------------------------------------------------
        # Frame E:
        self.frame_g = ttk.LabelFrame(self.master, text="Progress")
        self.frame_g.grid(row=2, column=0, padx=10, columnspan=3, pady=10, sticky="nsew")

        self.status_text = tk.Label(self.frame_g, text = "Waiting for the input.")
        self.status_text.grid(row=0, column=0, padx=10, pady=10, sticky="nsew")

        self.status_text.config(text="Waiting for order.")

        # ------------------------------------------------------------------------------------
        # # Frame E:
        # self.frame_e = ttk.LabelFrame(self.master, text="Signal drawing")
        # self.frame_e.grid(row=3, column=0, padx=10, columnspan=4, pady=10, sticky="nsew")
        #
        # self.canvas = tk.Canvas(self.frame_e, width=500, height=150, bg="white")
        # self.canvas.pack()

        # self.update_resp_signal()

    # def resp_signal(self, resp_x):
    #     if self.var_rsp_pattern.get() == 1:
    #         resp_y = [math.sin(math.radians(i)) ** 2 for i in resp_x]
    #     elif self.var_rsp_pattern.get() == 2:
    #         resp_y = [(math.sin(math.radians(i)) + math.sin(math.radians(i) + 3.14) ** 2 + 0.5 * math.sin(
    #             math.radians(i) + 1.57) ** 2 + 0.5 * math.sin(math.radians(i) + 0.785) ** 2) for i in resp_x]
    #     elif self.var_rsp_pattern.get() == 3:
    #         resp_y = [(math.sin(math.radians(i)) + math.sin(math.radians(i) + 0.223) ** 2 + 0.5 * math.sin(
    #             math.radians(i) - 1.13) ** 2) for i in resp_x]
    #
    #     arr = np.array(resp_y)
    #     res = (100 * arr // max(resp_y)).tolist()
    #     return (res)

    # def update_resp_signal(self):
    #     self.resp_points = []
    #     resp_x = list(range(-400, 550, 1))
    #     resp_y = self.resp_signal(resp_x)
    #
    #     tmp_img_sf = 140
    #     np_rs_y = np.array(resp_y)
    #     disp_rs_y = np.subtract(tmp_img_sf, np_rs_y).tolist()
    #
    #     # image shift value = 50
    #     self.resp_points = [coord for pair in zip(resp_x, disp_rs_y) for coord in pair]
    #     # Clear the canvas before redrawing
    #     self.canvas.delete("all")
    #     # Draw the line
    #     self.canvas.create_line(self.resp_points, fill="black", smooth=True, width=2)

    def compute_beamsets_on_CTs(self):
        # --------------------------------  dose computation on each phase --------------------------------
        plans = case.TreatmentPlans
        N_bs = len(self.list_mcPN)
        set_progress('Start dose computation of total %d' %self.list_mcPN[0], percentage=-1)
        for iii in range(N_bs):
            plan = plans[self.list_mcPN[iii]]
            iii_perc = (iii+1)*10
            set_progress('Phase %d' %iii_perc, percentage= iii_perc, operation='[5/8] [Dose computation]')
            # print(plan.AdaptionTo)
            compute_dose(plan.BeamSets[0], self.uncertainty)
        set_progress('End: Dose computations', percentage=-1)

        # --------------------------------  Deformable image registration from original CT to each phase of 4DCT
        set_progress('[6/8] Start: deformable registration', percentage=-1)
        group = dir_group(case, self.orig_exam_name, self.s4DGlist, self.copied)
        if group + "1" in {r.Name for r in case.StructureRegistrations}:
            set_progress('Deformable registration was done already.', percentage=-1)
        register_phases(case, self.orig_exam_name, self.s4DGlist, group)
        print("4DDD: deformable registration group %s" % group)

        set_progress('End: deformable registration', percentage=-1)

        # -------------------------------- dose deformation to original CT --------------------------------
        n_before = len(evaluation_doses_on(case, self.orig_exam_name))  # doses of earlier runs are not summed
        for ii in range(N_bs):
            deform_reg_name = group + str(ii + 1)
            set_progress('%d th phase.' %(ii+1), percentage= ((ii+1) * 10), operation='[7/8] [Dose deformation]')
            case.MapDose(FractionEvaluationIndex=0, DoseDistribution = plans[self.list_mcPN[ii]].TreatmentCourse.TotalDose,
                         StructureRegistration = case.StructureRegistrations[deform_reg_name], ReferenceDoseGrid=None)
        set_progress('End: Dose deformation', percentage=-1)

        mapped = evaluation_doses_on(case, self.orig_exam_name)[n_before:]
        if len(mapped) != N_bs:
            raise RuntimeError("Expected %d mapped phase doses on %s, found %d" % (N_bs, self.orig_exam_name,
                                                                                 len(mapped)))
        # Dose sum
        set_progress('[8/8] Start: Dose sum', percentage=-1)
        case.CreateSummedDose(DoseName=self.var_new_name.get(), FractionNumber=0, DoseDistributions=mapped,
                              Weights=[1] * len(mapped))
        set_progress('[8/8] End: Dose sum', percentage=-1)

    def create_plan_copy_beamset(self):
        self.status_text.config(text="Creating a new plan.")
        sel_4DG_list = [i_exam.Examination.Name for i_exam in case.ExaminationGroups[self.var_4DCT_name.get()].Items]
        # phase CTs on an old conversion table (RayStation: "No CT to density conversion table is selected for the
        # image set.") are computed on an earlier run's copies (reusable_copy) or on copies made below
        systems, times = ct_imaging_systems(get_current("Patient"), get_current("MachineDB"))
        old_cts = {ct: imaging_problem(case.Examinations[ct], systems, times) for ct in sel_4DG_list}
        old_cts = {ct: why for ct, why in old_cts.items() if why}
        reused = {ct: reusable_copy(case, ct, systems, times) for ct in old_cts}
        reused = {ct: copy for ct, copy in reused.items() if copy}
        old_cts = {ct: why for ct, why in old_cts.items() if ct not in reused}  # still to copy
        ct_table = ""
        if old_cts:
            first = next(iter(old_cts))
            reference = optional(case.Examinations[first].EquipmentInfo, "ImagingSystemReference")
            ct_table = proposed_imaging_system(optional(reference, "ImagingSystemName") or "", old_cts[first], systems)
            if not ct_table:
                raise ValueError("Phase CTs %s are on an old conversion table and no CT imaging system is "
                                 "commissioned" % ", ".join(sorted(old_cts)))
        exam_names = [e.Name for e in case.Examinations]
        dose_cts = [reused.get(ct) or (copied_name(ct, exam_names) if ct in old_cts else ct)  # as copy_examinations
                    for ct in sel_4DG_list]
        names = [p.Name for p in case.TreatmentPlans]
        taken = [n for n in [self.var_new_name.get()] + ['D_' + ct for ct in dose_cts] if n in names]
        if taken:  # before anything is made (an earlier 4DDD run)
            raise ValueError("Plans %s exist already; rename or remove them, or choose another new plan name"
                             % ", ".join(taken))
        selected_plan = self.var_plan_name.get()
        plan_infos = case.QueryPlanInfo(Filter={'Name': '^' + re.escape(selected_plan) + '$'})
        case.LoadPlan(PlanInfo=plan_infos[0])

        beam_set = get_current('BeamSet')
        exam = get_current('Examination')
        self.orig_exam_name = exam.Name
        self.uncertainty = mc_uncertainty(beam_set)
        if not self.uncertainty:
            raise ValueError("Beam set %s has no Monte Carlo statistical uncertainty and the site settings give none; "
                             "set one in the plan" % beam_set.DicomPlanLabel)

        # phase sorting of the selected beam set (the new plan copies it) and the checks, before anything is made
        source_set = beam_set
        TR_f = float(self.var_period.get())
        str_phase_st = self.var_start_phase.get()
        if str_phase_st == "random":
            phase_st = int(np.floor(10*random.random()))
        else:
            phase_st = int(int(str_phase_st)/10)
        phase_beam = [self.f_bot_computation(beam, TR_f, phase_st) for beam in source_set.Beams]
        print("4DDD: start phase %d, period %.2f s" % (phase_st, TR_f))
        beams = read_layers(source_set)
        kept = {ct: [[layer for layer in fill_layers(layers, layer_phases, phase_of(ct), 0.0) if layer is not None]
                     for (_, _, layers), layer_phases in zip(beams, phase_beam)] for ct in sel_4DG_list}
        empty = ["%s: %s" % (ct, name) for ct in sel_4DG_list for (name, _, _), k in zip(beams, kept[ct]) if not k]
        if empty:  # RayStation refuses a beam without MU ("All beams need to have non-zero MU.")
            raise ValueError("No layer left in phase %s; 4DDD cannot compute such a phase plan" % ", ".join(empty))
        self.gaps = [dose_ct for ct, dose_ct in zip(sel_4DG_list, dose_cts) if any(layer[3] for k in kept[ct] for layer in k)]

        if optional(beam_set.AccurateDoseAlgorithm, "MCStatisticalUncertaintyForFinalDose") is None:
            print("4DDD: %s has no Monte Carlo statistical uncertainty: phase plans without one get %g (the site's "
                  "maximum for clinical ion doses)" % (selected_plan, self.uncertainty))
        if reused:
            print("4DDD: phase CTs on an old conversion table computed on an earlier run's copies: %s"
                  % ", ".join("%s -> %s" % pair for pair in sorted(reused.items())))
        copied = dict(reused)
        if old_cts:  # before the new plan: copy_examinations saves the patient, which then holds nothing this run made
            self.status_text.config(text="Copying the phase CTs on an old conversion table.")
            set_progress('[1/8] Copying phase CTs %s with conversion table %s' % (", ".join(sorted(old_cts)), ct_table),
                         percentage=-1)
            old = [ct for ct in sel_4DG_list if ct in old_cts]
            copied.update(zip(old, copy_phase_cts(get_current("Patient"), case, old, ct_table)))
            print("4DDD: phase CTs on an old conversion table (%s) copied with conversion table %s: %s" % (
                ", ".join("%s %s" % pair for pair in sorted(old_cts.items())), ct_table,
                ", ".join("%s -> %s" % (ct, copied[ct]) for ct in old)))
        sel_4DG_list = [copied.get(ct, ct) for ct in sel_4DG_list]
        self.copied = bool(copied)

        self.status_text.config(text="A new plan is created.")
        case.AddNewPlanFromBeamSets(PlanName=self.var_new_name.get(), PlannedBy="", Comment="", ExaminationName=exam.Name,
                                    RadiationSets=[beam_set])
        self.status_text.config(text="Copying beam sets.")

        plan_infos = case.QueryPlanInfo(Filter={'Name': '^' + re.escape(self.var_new_name.get()) + '$'})
        plan = case.LoadPlan(PlanInfo=plan_infos[0])

        set_progress('Start: External contouring', percentage=-1)
        self.s4DGlist = sel_4DG_list

        # --------------------------------  Create external/Table ROI for dose computation
        for FDG_l in sel_4DG_list:
            set_progress('[2/8] Contouring on '+ FDG_l + ' phase.', percentage=-1)
            if not(case.PatientModel.StructureSets[FDG_l].RoiGeometries['External'].HasContours()):
                case.PatientModel.RegionsOfInterest['External'].CreateExternalGeometry(
                    Examination=case.Examinations[FDG_l], ThresholdLevel=-500)
            if not(case.PatientModel.StructureSets[FDG_l].RoiGeometries['Table Shell'].HasContours()):
                case.PatientModel.CopyRoiGeometries(
                    SourceExamination=case.Examinations[self.orig_exam_name], TargetExaminationNames=[FDG_l],
                    RoiNames=["Inside Table", "Table Shell"],
                    ImageRegistrationNames=[], TargetExaminationNamesToSkipAddedReg=[FDG_l])
        set_progress('End: Copying contours', percentage=-1)
        plan_infos = case.QueryPlanInfo(Filter={'Name': '^' + re.escape(self.var_new_name.get()) + '$'})

        if self.gaps:
            self.rebuild_phase_plans(source_set, sel_4DG_list, phase_beam, beams, self.gaps)
            return
        print("4DDD: no layer with a gap: alternative plans and RemoveSpots")

        for iii, name_CT in enumerate(sel_4DG_list):
            plan = case.LoadPlan(PlanInfo=plan_infos[0])
            plan.CreateAlternativePlan(PlanName=('D_'+name_CT), ExaminationName=name_CT)
            set_progress('Plan generation of %d th phase.' %(iii+1), percentage = (iii+1)*10, operation = '[3/8] [Copying beamsets]')

        self.status_text.config(text="Copying beamsets is finished.")
        set_progress('End: Creation of plan for each generation', percentage=-1)

        self.status_text.config(text="Phase-sorting is finished.")

        progress_num = 0
        plans = case.TreatmentPlans
        N_bs = len(plans)

        tmp_list_adPN = [plans[i].AdaptionTo for i in range(N_bs)]
        list_adPN = [[ii, item.Name] for ii, item in enumerate(tmp_list_adPN) if item is not None]
        list_matchedPN = [item[0] for item in list_adPN if item[1] == self.var_new_name.get()]
        self.list_mcPN = list_matchedPN

        N_bs = len(list_matchedPN)
        for iii in range(N_bs):
            plan = plans[list_matchedPN[iii]]
            tmp_beamset = plan.BeamSets[0]
            tmp_beamset.SetDefaultDoseGrid(VoxelSize={'x': 0.2, 'y': 0.2, 'z': 0.2})
            str_phase_num = plan.Name
            phase_num = int(int(str_phase_num[2:4])/10)

            beams = tmp_beamset.Beams
            N_field = len(beams)
            for jjj, beam in enumerate(beams):
                progress_num = progress_num+1
                num_progress = 100*progress_num/(N_bs*N_field)
                layers = beam.Segments
                N_deleted_layer = 0
                N_corrected_starting_point = 0
                N_layer = len(layers)
                for kkk, layer in enumerate(reversed(layers)):
                    kkk_inv = N_layer -1 -kkk
                    set_progress('[Beamsets: %d/%d] [Fields: %d/%d] [Layers: %d/%d] [N_del: %d] [N_cor: %d]'
                                 %(iii+1, N_bs, jjj+1, N_field, kkk_inv, N_layer, N_deleted_layer, N_corrected_starting_point),
                                 percentage = num_progress, operation='[4/8] [Removing spots]')

                    match_phase = []
                    match_phase = list(filter(lambda x: phase_beam[jjj][kkk_inv][x] != phase_num, range(len(phase_beam[jjj][kkk_inv]))))
                    if len(phase_beam[jjj][kkk_inv]) - len(match_phase) > 2:
                        if len(match_phase) > 0  and match_phase[0] == 0:
                            layer.Spots.RemoveSpots(Indices=match_phase[1:])
                        else:
                            layer.Spots.RemoveSpots(Indices=match_phase)
                        positions = layer.Spots.Positions
                        vec_ls_x0 = positions[1].x - positions[0].x
                        vec_ls_y0 = positions[1].y - positions[0].y
                        vec_ls_x1 = positions[2].x - positions[1].x
                        vec_ls_y1 = positions[2].y - positions[1].y

                        if math.sqrt(vec_ls_x0 ** 2 + vec_ls_y0 ** 2) - math.sqrt(
                                vec_ls_x1 ** 2 + vec_ls_y1 ** 2) > 0.0001:
                            N_corrected_starting_point = N_corrected_starting_point + 1
                            if abs(vec_ls_x1) < 0.0001:
                                positions[0].x = positions[1].x
                                positions[0].y = positions[1].y - vec_ls_y1
                            elif abs(vec_ls_y1) < 0.0001:
                                positions[0].x = positions[1].x - vec_ls_x1
                                positions[0].y = positions[1].y
                        layer.Spots.Positions = self.recast_expando_objects(positions)
                    else:
                        N_deleted_layer = N_deleted_layer + 1
                        layer.RemoveEnergyLayer()
        self.status_text.config(text="Spot-Removing is finished")

    def rebuild_phase_plans(self, new_set, sel_4DG_list, phase_beam, beams, gaps):
        """The phase plans D_<phase CT> made again with gap fillers (rebuild_phase_plan) instead of alternative plans
        and RemoveSpots, in the order of sel_4DG_list."""
        fill = FILL_MARGIN
        machine = machine_of(new_set)
        print("4DDD: layers with gaps in phase %s: phase plans rebuilt with gap fillers at %.2f x each layer's fewest "
              "MU per cm on %s" % (", ".join(gaps), fill, machine['name']))
        self.status_text.config(text="Rebuilding the phase plans with gap fillers.")
        for iii, name_CT in enumerate(sel_4DG_list):
            set_progress('Rebuilding the plan of %d th phase.' % (iii+1), percentage=(iii+1)*10,
                         operation='[3/8] [Rebuilding phase plans]')
            _, fillers, added = rebuild_phase_plan(case, new_set, 'D_' + name_CT, name_CT, beams, phase_beam, fill,
                                                   machine)
            print("4DDD: D_%s: %d gap fillers adding %.5f MU" % (name_CT, fillers, added))
        names = [p.Name for p in case.TreatmentPlans]
        self.list_mcPN = [names.index('D_' + name_CT) for name_CT in sel_4DG_list]
        self.status_text.config(text="Rebuilding the phase plans is finished.")

    def recast_expando_objects(self, expando_list):
        return [{'x': eo.x, 'y': eo.y} for eo in expando_list]

    def f_bot_computation(self, beam, TR, start_phase):
        # Retrieve machine properties
        machine_db = get_current("MachineDB")
        beam_set = get_current('BeamSet')
        name = beam_set.MachineReference.MachineName
        machine = machine_db.GetTreatmentMachine(machineName=name,lockMode=None)
        bqs = machine.BeamQualities
        bq = bqs[0]
        max_speeds = bq.ScanningProperties.BeamScanningMaximumSpeed
        max_speed = max_speeds[0] * 100
        DR_max_limit = bq.ScanningProperties.DoseRateMaximumLimit
        DR_min_limit = 1.4

        # beam_BOT = 0
        tot_beam_MU = beam.BeamMU

        beam_phase_layer = []
        phase_shift = 0
        layer_switching_time = 2
        ippp = 0

        # self.str_remeas = "No"
        for segment in beam.Segments:
            bot_layer = []
            beam_phase = []
            beam_phase_f = []
            bot_layer_acc = []

            if ippp > 0:
                phase_shift = (beam_phase_layer[ippp-1][-1] + layer_switching_time*10/TR)%10
            else:
                phase_shift = start_phase

            layer_linespacing = segment.Spots.SpotGridSpacing
            layer_weights = segment.Spots.Weights

            tmp_min_doserate = (tot_beam_MU/layer_linespacing) * max_speed * min(layer_weights[1:len(layer_weights) +1])
            layer_E = segment.NominalEnergy
            Energy_ind = round((layer_E - 70)/0.4)

            if tmp_min_doserate > DR_max_limit[Energy_ind]:
                layer_doserate = DR_max_limit[Energy_ind]
            elif tmp_min_doserate < DR_min_limit:
                layer_doserate = DR_min_limit
            else:
                layer_doserate = tmp_min_doserate
            arr_weights = np.array(layer_weights)
            bot_layer = np.round(tot_beam_MU * arr_weights / layer_doserate, 4)
            bot_layer_acc = np.add.accumulate(bot_layer)

            moding_v = np.add(bot_layer_acc, phase_shift*TR/10)%TR
            beam_phase_f = np.floor(10 * moding_v / TR)
            beam_phase = beam_phase_f.astype(np.int32)
            # beam_BOT.append(bot_layer)
            beam_phase_layer.append(beam_phase)
            ippp = ippp + 1
        return beam_phase_layer

    def compute_4DDD(self):
        try:
            self.create_plan_copy_beamset()
        except ValueError as error:  # a check before anything is made
            messagebox.showerror("4DDD", str(error))
            return
        self.status_text.config(text="Beamset copying is done.")
        set_progress('saving current data', percentage=-1)
        #patient.Save()
        self.compute_beamsets_on_CTs()
        self.status_text.config(text="Deform is done.")
        messagebox.showinfo("Information", '4DDD computation is done.')
        root.destroy()

if __name__ == "__main__":
    # plan = get_current("Plan")
    # beam_set = get_current("BeamSet")
    patient = get_current("Patient")
    case = get_current('Case')

    root = tk.Tk()
    app = GUIProgram(root)
    root.mainloop()
