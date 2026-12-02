"""Batch 4D dynamic dose (4DDD) for a list of patients in RayStation.

One window with three panels:
  Prep       Load a CSV with one column of patient IDs. Each patient is opened
             (read only) and shown as one column of a table whose rows are
             PatientID, CaseName, PlanName, BeamSetName, ExamGroupName, Machine,
             MachineOverride, PhaseCT, CTTable, PlanningExam, PhaseExams and
             Status. Choose the
             case, plan, beam set and 4DCT group in each column, then save the
             completed CSV. Every plan is offered, ordered by the "1st-",
             "2nd-", "3rd-", ... in its name (others last). Only 4DCT groups
             with phases 00..90 are offered; the group complements the plan:
             the group acquired on the planning CT's date (GetExaminationDateTime
             of the planning CT and of each group's first phase) is taken
             first, then ASSOCIATION_RULES (editable block below the
             constants; default: same acquisition date, planning CT is a
             phase, or AIP "Treatment-<tag>" of phases
             "00-<tag>".."90-<tag>" or "<tag>-00".."<tag>-90", e.g.
             Treatment-261110 and 261110-10) link a plan to its group, then the
             group nearest by date (WARNING: another date), and a plan that
             no rule links keeps a group chosen by hand with a WARNING status
             (Prep lists these patients when loading ends). Choosing a plan
             sets a group it uses; choosing a group picks a plan using it.
             Machine shows the beam set's machine and whether it is a
             deprecated version or no longer commissioned, or "newest version,
             usable" (no MachineOverride needed); a deprecated beam set
             needs a MachineOverride (a commissioned ion machine; the current
             version of the same machine is proposed). For those beam sets a
             MachineFeasibilityTest message for the proposed machine is
             shown as a warning only; another chosen machine is tested when
             the patient is computed, and its message goes to the run log. A
             beam set with a block, MLC, a snout the target machine lacks or
             a layer without weight cannot be rebuilt and is not ready. A
             beam set whose layers have no line spacing is not ready either:
             layers made by script (e.g. a plan "<Plan>-<YYMMDD>" or
             "<Plan>_new" of rs_machine_override.py) get none, and phase
             sorting divides by it; choose the original plan with a
             MachineOverride instead. Each beam set is read on its own: one
             4DDD cannot use (a wobbling beam set, whose layers have no
             spots; one without a treatment machine; one that fails to read)
             shows "not usable" and its reason when chosen, and the patient's
             other plans stay available.
             PhaseCT shows how many phase CTs of the 4DCT group have an old
             CT conversion table (imaging system no longer commissioned, or
             an older commissioning); CTTable proposes the current one (the
             same system when still commissioned). With a CTTable those
             phase CTs are copied with it when the patient is computed;
             empty keeps them, with a WARNING (the doses use the old table).
             Defaults for all patients, taken when patients are loaded:
             "Plan names" (DEFAULT_PLAN_NAME, "1st-lung, 2nd-lung, 3rd-lung,
             4th-lung") picks the plan named exactly so, ignoring case
             (1st-Lung, 1st-LUNG; not 1st-lung-RF, 1st-lung-RF2 or
             1st-lung-261125), in the case that holds it.
             Several names separated by commas are tried in order
             ("1st-lung, 1st-lung-RF": 1st-lung-RF only where no 1st-lung
             exists). A patient matching none is not ready until a plan is
             chosen by hand, and Prep lists these patients when loading ends
             (empty box: the first plan, as before). "G1 machine" and "G2
             machine" (DEFAULT_MACHINES, G1_LS and G2) are the MachineOverride
             proposed for a deprecated beam set of that machine type, and
             "CT table" (DEFAULT_CT_TABLE, OCT3) the CTTable proposed for old
             phase CTs; when one is not commissioned, the proposal above is
             used. After a RayStation load, Prep writes what it read to
             "<patient list>_plan_info.csv" (PLAN_INFO_SUFFIX); "Load plan
             info" fills Prep from such a file without opening any patient
             (e.g. later for 2nd-lung; it shows the patients as they were
             read, and the computing stage reads RayStation again).
  Computing  Select a completed CSV and the target directory for dose, set the
             respiratory period and starting phase, and start. The new plan
             of each patient is "<PlanName>-<YYMMDD>" of the start day (e.g.
             1st-lung-261125). Stop ends the batch before the next stage or
             stage step (e.g. the next phase dose); that patient's unsaved
             work is left as after a failure. Resume continues the batch of
             4DDD_status.csv in the target directory: every row not OK or
             FAILED (clear a FAILED row's Status to run it again), with the
             new plan name, period and starting phase the file holds.
  Progress   Current patient / total patients and the current 4DDD stage.

For each completed-CSV row, one after another, the script:
  1. loads the patient, case, plan and the chosen line-scanning PBS beam set;
     with a CTTable, copies each phase CT whose conversion table is old as
     rs_machine_override.py copies a CT (the patient is saved once first,
     then DICOM export and import as "<phase>-copied", identity
     frame-of-reference registration to the original, its ROI geometries)
     and computes on the copies, deformed through a registration group of
     their own; the planning CT carries no computed dose and is not copied,
  2. copies the beam set to <NewPlanName> and creates one alternative plan
     "<NewPlanName>_<phase CT>" per 4DCT phase (e.g. 1st-lung-261125_00-250430),
     so the phase plans of 1st-lung and 2nd-lung runs do not collide. A
     patient whose case already has plan <NewPlanName> fails as "already
     computed" right after loading (before the CT copy), unless its ten phase
     plans and summed dose <NewPlanName> are saved (a run that stopped at the
     export): then only step 6 runs again; taken phase plan
     names fail it before step 2 makes anything. With a MachineOverride the new beam set
     is on the latest commissioned version of that machine and every beam is
     rebuilt layer by layer as rs_machine_override.py does (the machine's
     collimator range, range shifter and snouts, RaySearch's line segment
     adjustment, layer weights sent so that RayStation stores the source's);
     the copy must match what was sent in MU, layers and spot weights,
     and it gets the source's prescription (not its optimization functions:
     the phase plans are not optimized); the beam set keeps its name,
  3. sorts every spot of the source beam set (its line spacing, the
     override machine's scanning speed and dose rates) into a respiratory
     phase from its beam-on time and keeps,
     in each phase plan, only the spots delivered in that phase; before any
     plan is made, a phase in which a beam keeps no layer fails the patient,
     and layers whose kept spots are split, line starts that cannot be
     moved and segments below 1.4 MU/s / maximum scan speed are logged
     ("check:" lines),
  4. computes Monte Carlo dose with beam doses on every phase,
  5. deforms each phase dose to the planning CT (hybrid DIR; an existing 4DD_HDR
     group is reused only when it registers these phases, else 4DD_HDR_2, ...)
     and sums them into the 4DDD evaluation dose <NewPlanName>,
  6. exports the effective (RBE) per-beam and beam-set doses of every phase
     beam set (DICOM RTDOSE), the
     summed 4DDD dose (.npy + grid .json) and a beam-dose report (CSV).

Patient-list CSV: first column only; a "PatientID" or "PatientName" header row
is optional. "Search by patient name" (checked by default) chooses what the cells hold:
  unchecked  a PatientID, matched exactly, e.g. "12345678";
  checked    a patient name, e.g. "HONG^GILDONG", "Hong Gildong", "홍길동" or
             "091234": every word must be the patient's last name, first name,
             or both written together, ignoring case and leading zeros (a word
             "091234" finds names "091234" and "91234", and "91234" finds both).
Exactly one patient must match. The completed CSV stores the PatientID that was
found. Stop ends the Prep search or load after the current patient.
With "Also search old databases" (needs the RayStation IndexService), a cell
with no match in the primary database is searched in the old (secondary)
databases too. Prep first checks that the IndexService returns patients
outside the primary database and warns if not (not connected, or nothing
else there). After confirmation, such patients are loaded with
AllowPatientUpgrade, which moves them to the primary database, and saved there.
The computing stage searches only the primary database.
Completed CSV (written by Prep; may be edited by hand):
  PatientID,CaseName,PlanName,BeamSetName,ExamGroupName,MachineOverride,CTTable,PlanningExam,PhaseExams
MachineOverride may be empty or missing (keep the beam set's machine); so
may CTTable (keep the phase CTs).
PlanningExam and PhaseExams are information only and are not read back.

Outputs in the target directory:
  4DDD_beam_dose_report.csv   one row per patient, phase and beam (MaxBeamDose: the beam dose's
                              maximum inside External)
  4DDD_patient_summary.csv    one row per patient (status, start phase, time)
  4DDD_batch_log.txt          log; progress   one-line progress file
  time_breakdown.json         wall time per patient and stage
  <PatientID>/dicom/          RTDOSE per beam and per phase beam set (only with "Save each
                              patient": RayStation exports saved data only, so the patient is
                              saved before the export)
  4DDD_status.csv             every row of the batch with its Status (pending, running, OK, FAILED,
                              stopped, not run), rewritten as each patient starts and ends: Resume
  4DDD_remaining.csv          written when the connection to RayStation is lost (RayStation
                              crashed): the batch stops, and this completed CSV lists that
                              patient and the ones after it, to start again with
  <PatientID>/<NewPlanName>_dose.npy/.json   summed 4DDD dose, cGy, (z, y, x)

The RayStation calls (Prep search and load, the batch) run in one background
thread, so the window stays responsive: Prep columns appear as each patient is
loaded and can be edited at once. Loading and Start are disabled, and the
window cannot be closed, while that thread runs.

Verbose mode: set RS4DDD_VERBOSE=1 or pass --verbose to print stage detail.
"""
import copy
import csv
import datetime
import json
import math
import os
import queue
import random
import re
import sys
import threading
import time
import traceback

import numpy as np
from connect import get_current, set_progress

N_PHASES = 10
DR_MIN_LIMIT = 1.4           # MU/s, lower dose-rate limit
FILL_MARGIN = 1.05           # gap fillers' MU per cm = this x their layer's fewest (fill_layers)
LAYER_SWITCHING_TIME = 2.0   # s
DOSE_ALGORITHM = "IonMonteCarlo"
DOSE_GRID_VOXEL = {'x': 0.2, 'y': 0.2, 'z': 0.2}
DIR_GROUP = "4DD_HDR"
# Prep's Plan names box: plan names separated by commas, tried in order; each must match a whole plan name
# (case ignored), e.g. "1st-lung, 1st-lung-RF" takes 1st-lung, else 1st-lung-RF
DEFAULT_PLAN_NAME = "1st-lung, 2nd-lung, 3rd-lung, 4th-lung"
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

STAGES = ["load", "CT copy", "phase sorting", "phase plans", "spot removal", "dose computation",
          "deformable registration", "dose accumulation", "save", "export"]  # RayStation exports saved data only
REMAINING_CSV = "4DDD_remaining.csv"  # completed-CSV rows not run when the connection to RayStation was lost
STATUS_CSV = "4DDD_status.csv"  # every row of the batch with its status, rewritten as each patient starts and ends
DONE_STATUSES = ("OK", "FAILED")  # rows Resume skips; any other status (pending, running, stopped, not run) runs again
# Text of the errors after RayStation crashed or its script service stopped: every later call fails the same way
CONNECTION_LOST = ("pipe has been ended", "Faulted state", "CommunicationObjectFaultedException")
# Seconds left to RayStation after a failed patient before the next LoadPatient: the three lost connections
# (2026-11-24, -25, -26) came at that LoadPatient seconds after a change to the failed patient's beams, with the
# 3D view rendering a beam whose machine was already invalid ("invalid object IonTreatmentMachine, property Snouts")
FAILURE_PAUSE = 5.0
# A call refused because another user holds its license (CreateAlternativePlan needs rayAdaptive: 5 patients failed
# within 14 min on 2026-11-26) is tried again every LICENSE_POLL s for up to LICENSE_WAIT s (licensed)
LICENSE_BUSY = "No licenses available"
LICENSE_POLL = 60.0
LICENSE_WAIT = 1800.0
SELECTION_COLUMNS = ["CaseName", "PlanName", "BeamSetName", "ExamGroupName"]  # required in a completed CSV
CHOICE_COLUMNS = SELECTION_COLUMNS + ["MachineOverride", "CTTable"]             # drop-down rows in Prep
COMPLETED_COLUMNS = ["PatientID"] + CHOICE_COLUMNS + ["PlanningExam", "PhaseExams"]
PLAN_INFO_SUFFIX = "_plan_info.csv"  # Prep writes <patient list>_plan_info.csv after reading RayStation
PLAN_INFO_COLUMNS = ["Record", "SearchKey", "PatientID", "PatientName", "Database", "Error", "Machines", "CTSystems",
                     "Case", "Plan", "Name", "Exam", "FrameOfReference", "Machine", "MachineProblem", "MachineState",
                     "Unusable", "Feasibility",
                     "RebuildProblems", "UnspacedLayers", "Technique", "Beams", "Exams", "FramesOfReference",
                     "ImagingSystem", "CTProblem", "AcquisitionTime"]
PLAN_INFO_LATER_COLUMNS = ("MachineState", "Unusable", "AcquisitionTime")  # missing in files written before them:
                                                                            # read as empty
ACQUISITION_FORMAT = "%Y-%m-%dT%H:%M:%S"  # acquisition times in Prep's data and the plan info CSV
PREP_ROWS = (["SearchKey", "PatientName", "Database", "PatientID"] + SELECTION_COLUMNS
             + ["Machine", "MachineOverride", "PhaseCT", "CTTable", "PlanningExam", "PhaseExams", "Status"])

START_PHASES = ["%02d" % (10 * i) for i in range(N_PHASES)] + ["random"]
REPORT_COLUMNS = ["PatientID", "CaseName", "SourcePlan", "NewPlanName", "StartPhase", "PhasePlan",
                  "PhaseExamination", "Phase", "Beam", "BeamMU", "EnergyLayers", "Fractions",
                  "MaxBeamDose_cGy_per_fx", "MaxBeamDose_cGy_total"]
SUMMARY_COLUMNS = ["PatientID", "Status", "StartPhase", "Max4DDD_cGy", "Seconds", "Message"]
STATUS_COLUMNS = COMPLETED_COLUMNS + ["NewPlanName", "Period", "StartPhase", "Status", "Message", "Updated"]

VERBOSE = os.environ.get("RS4DDD_VERBOSE") == "1" or "--verbose" in getattr(sys, "argv", [])


def log(message):
    """Verbose detail to stderr (the shared machine override block logs through it)."""
    if VERBOSE:
        print("[4DDD batch] %s" % message, file=sys.stderr)


# ----------------------------------------------------------------------------- 4DCT association rules
# Edit this block to match your naming. Prep offers a beam set for a 4DCT group
# when ANY rule in ASSOCIATION_RULES returns True for (beam_set, group):
#   beam_set: {"name", "exam" (planning CT name), "frame_of_reference", "exam_time" (its acquisition time), ...}
#   group:    {"name", "exams" (phase CT names), "frames_of_reference", "time" (the first phase's acquisition time)}
# Acquisition times are 'YYYY-MM-DDTHH:MM:SS' from GetExaminationDateTime, '' when RayStation has none.
# NAME_RULES pairs a planning-CT pattern with a phase-CT pattern. Both must
# define the named group "tag"; the rule matches when the planning CT's tag
# equals the tag of every phase CT of the group (case-insensitive patterns).
NAME_RULES = [
    # AIP "Treatment-250430" made from phases "00-250430", "10-250430", ..., "90-250430"
    (r"^Treatment-(?P<tag>.+)$", r"^\d{2}-(?P<tag>.+)$"),
    # planning CT "Treatment-261110" with phases "261110-0" or "261110-00", "261110-10", ..., "261110-90"
    (r"^Treatment-(?P<tag>.+)$", r"^(?P<tag>.+)-\d{1,2}$"),
]


def rule_planning_ct_is_phase(beam_set, group):
    """The plan was made on one of the 4DCT phases."""
    return beam_set["exam"] in group["exams"]


def rule_name_patterns(beam_set, group):
    """The planning CT and the phases carry the same tag under one of NAME_RULES."""
    for planning_pattern, phase_pattern in NAME_RULES:
        planning = re.match(planning_pattern, beam_set["exam"], re.IGNORECASE)
        phases = [re.match(phase_pattern, exam, re.IGNORECASE) for exam in group["exams"]]
        if planning and all(phases) and all(m.group("tag") == planning.group("tag") for m in phases):
            return True
    return False


def rule_same_frame_of_reference(beam_set, group):
    """The planning CT shares the phases' frame of reference (also true for a free-breathing CT
    acquired in the same frame, so it is not in the default list)."""
    return beam_set["frame_of_reference"] in group["frames_of_reference"]


def rule_same_date(beam_set, group):
    """The planning CT and the 4DCT were acquired on the same date (Prep also prefers such a group, preferred_group)."""
    return days_apart(beam_set, group) == 0


# add rule_same_frame_of_reference or your own
ASSOCIATION_RULES = [rule_same_date, rule_planning_ct_is_phase, rule_name_patterns]


# ----------------------------------------------------------------------------- input

def parse_start_phase(text):
    """'00'..'90' -> phase index 0..9; 'random' -> None."""
    text = text.strip().lower()
    if text == "random":
        return None
    if text.isdigit() and int(text) % 10 == 0 and 0 <= int(text) < 10 * N_PHASES:
        return int(text) // 10
    raise ValueError("StartPhase must be one of %s, got %r" % (", ".join(START_PHASES), text))


def parse_period(text):
    period = float(text)
    if not period > 0:
        raise ValueError("Period must be a positive number of seconds, got %r" % text)
    return period


def note_line(seen, pid, path, line_no):
    """Record the line of pid in seen {PatientID: line}; ValueError when an earlier line of path listed it."""
    if pid in seen:
        raise ValueError("%s line %d: PatientID %r already listed on line %d"
                         % (os.path.basename(path), line_no, pid, seen[pid]))
    seen[pid] = line_no


def read_patient_ids(path):
    """Patient IDs or names from the first CSV column, in file order; a PatientID or
    PatientName header row is skipped."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        cells = [(line_no, row[0].strip()) for line_no, row in enumerate(csv.reader(f), start=1) if row]
    if cells and cells[0][1].lower().replace(" ", "") in ("patientid", "patientname"):
        cells = cells[1:]
    ids, seen = [], {}
    for line_no, pid in cells:
        if not pid:
            continue
        note_line(seen, pid, path, line_no)
        ids.append(pid)
    if not ids:
        raise ValueError("No patient IDs in %s" % path)
    return ids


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


# copied from scripts/rs_4ddd_start_phases.py (tests/test_4ddd_batch.py checks that they agree)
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



def read_completed_csv(path):
    """Rows of a completed CSV as dicts of PatientID, the four selections, MachineOverride and CTTable
    (optional columns; '' keeps the beam set's machine, or the phase CTs)."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in ["PatientID"] + SELECTION_COLUMNS if c not in header]
        if missing:
            raise ValueError("%s is not a completed CSV; missing columns: %s"
                             % (os.path.basename(path), ", ".join(missing)))
        jobs, seen = [], {}
        for line_no, raw in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in raw.items() if isinstance(k, str)}
            pid = row.get("PatientID", "")
            if not pid:
                continue
            empty = [c for c in SELECTION_COLUMNS if not row.get(c)]
            if empty:
                raise ValueError("%s line %d: %s has no %s"
                                 % (os.path.basename(path), line_no, pid, ", ".join(empty)))
            note_line(seen, pid, path, line_no)
            jobs.append(dict({c: row[c] for c in ["PatientID"] + SELECTION_COLUMNS},
                             MachineOverride=row.get("MachineOverride", ""), CTTable=row.get("CTTable", "")))
    if not jobs:
        raise ValueError("No patient rows in %s" % path)
    return jobs


def write_completed_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COMPLETED_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


# ----------------------------------------------------------------------------- phase sorting (pure)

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


# ----------------------------------------------------------------------------- prep selection (pure)

def name_tokens(key):
    """Words of a patient-list cell: split at spaces and ^ , _ / ( ) [ ]."""
    return [t for t in re.split(r"[\s^,_/()\[\]]+", key) if t]


def strip_zeros(word):
    """Word without leading zeros ('091234' -> '91234'); a word of zeros keeps one."""
    return word.lstrip("0") or word[-1:]


def patient_filters(tokens):
    """QueryPatientInfo filters that can find the patient a name cell names.

    Each word may be the last or first name, with or without leading zeros
    ('091234' finds '091234' and '91234'), or both names written together in
    either order ('HONGGILDONG', 'GILDONGHONG', '홍길동'): the last two filters
    match every split of the word into two names.
    """
    filters = []
    for t in tokens:
        word = "(?i)^0*" + re.escape(strip_zeros(t)) + "$"
        filters += [{'LastName': word}, {'FirstName': word}]
        if len(t) > 1:
            heads = "(?i)^(" + "|".join(re.escape(t[:n]) for n in range(1, len(t))) + ")$"
            tails = "(?i)^(" + "|".join(re.escape(t[n:]) for n in range(1, len(t))) + ")$"
            filters += [{'LastName': heads, 'FirstName': tails}, {'FirstName': heads, 'LastName': tails}]
    return filters


def info_field(info, key):
    try:
        return str(info[key] or "")
    except (KeyError, IndexError, TypeError):
        return ""


def info_matches(info, tokens):
    """True when every word is this patient's last name, first name, or both names joined,
    ignoring case and leading zeros."""
    last, first = (info_field(info, k).lower() for k in ("LastName", "FirstName"))
    names = {strip_zeros(n) for n in (last, first, last + first, first + last) if n}
    return bool(tokens) and all(strip_zeros(t.lower()) in names for t in tokens)


def by_name(items, name):
    return next((item for item in items if item["name"] == name), None)


def valid_groups(case):
    """4DCT groups of a case whose examinations are the phases 00..90 once each."""
    return [g for g in case["groups"] if not phase_group_problem(g["exams"])] if case else []


def uses_group(beam_set, group):
    return any(rule(beam_set, group) for rule in ASSOCIATION_RULES)


def acquired(text):
    """datetime of an acquisition time text of Prep's data, None when unknown ('')."""
    return datetime.datetime.strptime(text, ACQUISITION_FORMAT) if text else None


def days_apart(beam_set, group):
    """Days between the acquisition dates of the beam set's planning CT and the 4DCT group; None when either is
    unknown (not read, or a plan info CSV written before acquisition times)."""
    planned, phases = acquired(beam_set.get("exam_time")), acquired(group.get("time"))
    return None if planned is None or phases is None else abs((phases.date() - planned.date()).days)


def dated_group(plan, groups):
    """(group, days apart) of closest_group for the planning CT of the plan's first beam set with a known
    acquisition time; None when no time is known."""
    planned = next((acquired(b["exam_time"]) for b in plan["beam_sets"] if b.get("exam_time")), None)
    found = closest_group(planned, [(g["name"], acquired(g.get("time"))) for g in groups])
    return (by_name(groups, found[0]), found[1]) if found else None


def preferred_group(plan, groups):
    """The 4DCT group for a plan (as scripts/rs_4ddd_start_phases.py chooses it): the one acquired on the date of
    its planning CT (dated_group), else the first one an ASSOCIATION_RULES rule links, else the nearest by
    acquisition date (selection_warning tells), else the first; None without groups."""
    dated = dated_group(plan, groups)
    if dated and dated[1] == 0:
        return dated[0]
    return next((g for g in groups if plan_uses(plan, g)), None) or (dated[0] if dated else None) \
        or (groups[0] if groups else None)


def plan_order(name):
    """Sort key of the institute's plan names '1st-...', '2nd-...', '3rd-...': by that number, others last."""
    match = re.search(r"(?<!\d)(\d+)(?:st|nd|rd|th)-", name, re.IGNORECASE)
    return (0, int(match.group(1))) if match else (1, 0)


def plans_of(case):
    """Plans of a case by plan_order; plans without an ordinal keep their case order, last."""
    return sorted(case["plans"], key=lambda p: plan_order(p["name"])) if case else []


def common(info):
    """Prep's common choices for this patient: {"plan": plan name rule, "machines": {machine type: machine},
    "ct_table": CT imaging system}; absent ones fall back to DEFAULT_MACHINES and DEFAULT_CT_TABLE."""
    return dict({"plan": "", "machines": DEFAULT_MACHINES, "ct_table": DEFAULT_CT_TABLE}, **info.get("common", {}))


def plan_names(rule):
    """The names of Prep's Plan names box (comma separated), in order."""
    return [name.strip() for name in rule.split(",") if name.strip()]


def rule_matches(cases, rule):
    """[(case, plan)] named as the first name of rule that any of cases has, ignoring case and surrounding
    spaces: '1st-lung' finds '1st-Lung' and '1st-LUNG', not '1st-lung-RF', '1st-lung_new' or '1st-lung-261125';
    "1st-lung, 1st-lung-RF" finds 1st-lung-RF only where no 1st-lung exists. [] when none matches."""
    for name in plan_names(rule):
        key = name.lower()
        found = [(c, p) for c in cases for p in plans_of(c) if p["name"].strip().lower() == key]
        if found:
            return found
    return []


def named_plans(case, rule):
    """Plans of one case named as the first name of rule that the case has (rule_matches)."""
    return [p for _, p in rule_matches([case], rule)] if case else []


def plan_uses(plan, group):
    return any(uses_group(b, group) for b in plan["beam_sets"])


def default_machine(info, beam_set):
    """MachineOverride proposed for a beam set (see proposed_machine)."""
    if not beam_set:
        return ""
    return proposed_machine(beam_set["machine"], beam_set.get("machine_problem"), info.get("machines", []),
                            common(info)["machines"])


def old_phase_cts(info, selection):
    """[(phase CT, its imaging system, why it is old)] of the chosen 4DCT group (info: describe_patient)."""
    case, _, _, group = chosen(info, selection)
    tables = case.get("ct", {}) if case else {}
    return [(exam,) + tuple(tables[exam]) for exam in (group["exams"] if group else []) if tables.get(exam, ("", ""))[1]]


def default_ct_table(info, selection):
    """CTTable proposed for the chosen 4DCT group: '' when its phase CTs are current, else the conversion table
    proposed_imaging_system gives for the first old one (the same system when still commissioned)."""
    old = old_phase_cts(info, selection)
    return proposed_imaging_system(old[0][1], old[0][2], info.get("ct_systems", []), common(info)["ct_table"]) \
        if old else ""


def ct_text(info, selection):
    """Conversion-table state of the chosen 4DCT group's phase CTs, for Prep."""
    _, _, _, group = chosen(info, selection)
    if not group:
        return ""
    old = old_phase_cts(info, selection)
    if not old:
        return "current"
    states = sorted({"%s (%s)" % (system or "no imaging system", problem) for _, system, problem in old})
    return "%d of %d phases: %s" % (len(old), len(group["exams"]), ", ".join(states))


def complete_selection(info, selection):
    """Keep the chosen items that exist; fill empty or stale ones.

    Every plan of the case is offered (by plan_order); the 4DCT group (phases
    00..90) complements it. With Prep's plan name rule (common), an empty plan is
    the one named so (named_plans; the case holding one when no case is chosen),
    and stays empty when there is none (selection_problem: choose one by hand).
    Without a rule and without a plan, the chosen group, else the first plan's
    group of the same acquisition date (dated_group), else the first group that
    a plan uses by ASSOCIATION_RULES, else the first plan's preferred_group
    decides: the first plan using it, else the first plan. Without a group, preferred_group: the one acquired on the
    planning CT's date, else the first group the plan uses, else the nearest by
    date, else the first group. A chosen plan and group are kept even when no rule links them
    (selection_warning tells). The beam set is the chosen one, else the first
    one using the group, else the first one. MachineOverride is kept when it is
    '' or a commissioned machine; when absent, default_machine. CTTable likewise
    ('' or a commissioned CT imaging system; when absent, default_ct_table).
    """
    cases = info["cases"]
    rule = common(info)["plan"]
    matches = rule_matches(cases, rule)
    case = by_name(cases, selection.get("CaseName")) or (matches[0][0] if matches else None) \
        or (cases[0] if cases else None)
    groups = valid_groups(case)
    plans = plans_of(case)
    plan = by_name(plans, selection.get("PlanName"))
    group = by_name(groups, selection.get("ExamGroupName"))
    if plan is None and plan_names(rule):
        plan = next(iter(named_plans(case, rule)), None)
    elif plan is None:
        same_date = (d[0] for d in (dated_group(p, groups) for p in plans) if d and d[1] == 0)
        group = group or next(same_date, None) or next((g for g in groups if any(plan_uses(p, g) for p in plans)),
                                                       None) or (preferred_group(plans[0], groups) if plans else None)
        plan = next((p for p in plans if group and plan_uses(p, group)), None) or (plans[0] if plans else None)
    if group is None and plan:
        group = preferred_group(plan, groups)
    beam_sets = plan["beam_sets"] if plan else []
    beam_set = by_name(beam_sets, selection.get("BeamSetName")) \
        or next((b for b in beam_sets if group and uses_group(b, group)), None) or (beam_sets[0] if beam_sets else None)
    result = {key: item["name"] if item else ""
              for key, item in zip(SELECTION_COLUMNS, (case, plan, beam_set, group))}
    machine = selection.get("MachineOverride")
    result["MachineOverride"] = machine if machine in [""] + info.get("machines", []) \
        else default_machine(info, beam_set)
    table = selection.get("CTTable")
    result["CTTable"] = table if table in [""] + info.get("ct_systems", []) else default_ct_table(info, result)
    return result


def apply_choice(info, selection, field, value):
    """Selection after the user picks value in a row: later choices follow the new one.

    A new plan takes a 4DCT group it uses (the current one when it uses it); a
    new group takes a plan using it unless the current plan does or no plan
    does. MachineOverride returns to its default when the beam set changes,
    CTTable when the 4DCT group changes.
    """
    previous = selection
    selection = dict(selection, **{field: value})
    case, plan, _, group = chosen(info, selection)
    if field == "CaseName":
        selection.update(ExamGroupName="", PlanName="", BeamSetName="")
    elif field == "ExamGroupName":
        if plan and group and not plan_uses(plan, group) and any(plan_uses(p, group) for p in case["plans"]):
            selection["PlanName"] = ""
        selection["BeamSetName"] = ""
    elif field == "PlanName":
        if plan and group and not plan_uses(plan, group) and any(plan_uses(plan, g) for g in valid_groups(case)):
            selection["ExamGroupName"] = ""
        selection["BeamSetName"] = ""
    result = complete_selection(info, selection)
    if field != "MachineOverride" and any(result[c] != previous.get(c) for c in ("CaseName", "PlanName",
                                                                                  "BeamSetName")):
        result = complete_selection(info, dict(result, MachineOverride=None))
    if field != "CTTable" and any(result[c] != previous.get(c) for c in ("CaseName", "ExamGroupName")):
        result = complete_selection(info, dict(result, CTTable=None))
    return result


def chosen(info, selection):
    """(case, plan, beam set, 4DCT group) dicts of a selection; None where not chosen."""
    case = by_name(info["cases"], selection.get("CaseName"))
    plan = by_name(case["plans"], selection.get("PlanName")) if case else None
    beam_set = by_name(plan["beam_sets"], selection.get("BeamSetName")) if plan else None
    group = by_name(case["groups"], selection.get("ExamGroupName")) if case else None
    return case, plan, beam_set, group


def selection_options(info, selection):
    """Choices offered in each selection row of a patient's Prep column."""
    case, plan, _, _ = chosen(info, selection)
    return {"CaseName": [c["name"] for c in info["cases"]],
            "ExamGroupName": [g["name"] for g in valid_groups(case)],
            "PlanName": [p["name"] for p in plans_of(case)],
            "BeamSetName": [b["name"] for b in plan["beam_sets"]] if plan else [],
            "MachineOverride": [""] + info.get("machines", []),
            "CTTable": [""] + info.get("ct_systems", [])}


def selection_problem(info, selection):
    """'' when the selection can be computed, else the reason shown in Prep."""
    if info["error"]:
        return info["error"]
    if not selection.get("CaseName"):
        return "no case"
    if not selection.get("PlanName"):
        names = plan_names(common(info)["plan"])
        if names and any(c["plans"] for c in info["cases"]):
            return "no plan named %s in case %s: choose a plan" % (" or ".join(names), selection["CaseName"])
        return "no plan in case %s" % selection["CaseName"]
    if not selection.get("ExamGroupName"):
        return "no 4DCT group with phases 00..90 in case %s" % selection["CaseName"]
    _, _, beam_set, _ = chosen(info, selection)
    override = selection.get("MachineOverride")
    if beam_set and beam_set.get("unusable"):
        return "beam set %s: %s" % (beam_set["name"], beam_set["unusable"])
    if beam_set and beam_set.get("unspaced_layers"):
        return ("%d energy layers have no line spacing (a plan rebuilt by script, e.g. a <Plan>-<YYMMDD> or "
                "<Plan>_new of rs_machine_override.py): choose the original plan with a MachineOverride"
                % beam_set["unspaced_layers"])
    if beam_set and beam_set.get("machine_problem") and not override:
        return "machine %s is %s: choose a MachineOverride" % (beam_set["machine"], beam_set["machine_problem"])
    if beam_set and override and beam_set.get("rebuild_problems", {}).get(override):
        return "; ".join(beam_set["rebuild_problems"][override])
    return ""


def selection_warning(info, selection):
    """'' or the warnings that do not stop the run: no ASSOCIATION_RULES link between the chosen beam set
    and 4DCT group (the chosen group is used; check it), a MachineFeasibilityTest message for the
    MachineOverride (it may report the collimator angle that the rebuild fixes), a 4DCT group acquired on another
    date than the planning CT, and phase CTs on an old
    conversion table with no CTTable (the doses would use the old table), and a plan name rule that
    several plans of the patient match (the first was taken)."""
    _, _, beam_set, group = chosen(info, selection)
    warnings = []
    named = ["%s/%s" % (c["name"], p["name"]) for c, p in rule_matches(info["cases"], common(info)["plan"])]
    if len(named) > 1:
        warnings.append("%d plans match the plan names (%s); check the plan" % (len(named), ", ".join(named)))
    if beam_set and group and not uses_group(beam_set, group):
        warnings.append("no rule links beam set %s to 4DCT group %s; check it" % (beam_set["name"], group["name"]))
    days = days_apart(beam_set, group) if beam_set and group else None
    if days:
        warnings.append("4DCT group %s was acquired %d days from planning CT %s; check it"
                        % (group["name"], days, beam_set["exam"]))
    override = selection.get("MachineOverride")
    if beam_set and override and beam_set.get("feasibility", {}).get(override):
        warnings.append("MachineFeasibilityTest for %s: %s" % (override, beam_set["feasibility"][override]))
    if old_phase_cts(info, selection) and not selection.get("CTTable"):
        warnings.append("phase CTs on an old conversion table (%s); choose a CTTable to compute on copies"
                        % ct_text(info, selection))
    return "; ".join(warnings)


def machine_state(beam_set):
    """"not usable" for a beam set 4DDD cannot use (scan_facts; Status says why), why its machine needs a
    MachineOverride, or "newest version, usable" when it is the current commissioned version (the beam set is
    computed on it as it is)."""
    if beam_set.get("unusable"):
        return "not usable"
    return beam_set.get("machine_problem") or "newest version, usable"


def machine_text(beam_set):
    """Machine of a beam set for Prep with its state (machine_state)."""
    return "%s (%s)" % (beam_set["machine"], machine_state(beam_set)) if beam_set else ""


def completed_row(info, selection):
    """One completed-CSV row: PatientID, the selections, planning CT and phase CTs."""
    _, _, beam_set, group = chosen(info, selection)
    return dict(selection, PatientID=info["PatientID"], PlanningExam=beam_set["exam"] if beam_set else "",
                PhaseExams=";".join(group["exams"]) if group else "")


def write_plan_info(path, infos):
    """Write what Prep read of each patient (describe_patient or unavailable_info) to a CSV, one row per record:
    "patient" (its machines and CT systems), "case", "plan", "beam_set", "group" and "ct" (a CT's imaging
    system and why it is old), in reading order, so read_plan_info rebuilds the same data without RayStation.
    Lists and per-machine results are JSON text in their cells; MachineState (machine_state) is for reading
    only and is not read back."""
    def row(info, record, **values):
        return dict({"Record": record, "SearchKey": info["SearchKey"], "PatientID": info["PatientID"]}, **values)

    rows = []
    for info in infos:
        rows.append(row(info, "patient", PatientName=info["PatientName"], Database=info["Database"],
                        Error=info["error"], Machines=json.dumps(info["machines"]),
                        CTSystems=json.dumps(info["ct_systems"])))
        for case in info["cases"]:
            rows.append(row(info, "case", Case=case["name"]))
            for plan in case["plans"]:
                rows.append(row(info, "plan", Case=case["name"], Plan=plan["name"]))
                rows += [row(info, "beam_set", Case=case["name"], Plan=plan["name"], Name=b["name"], Exam=b["exam"],
                             FrameOfReference=b["frame_of_reference"] or "", Machine=b["machine"],
                             MachineProblem=b["machine_problem"], MachineState=machine_state(b),
                             Unusable=b.get("unusable", ""),
                             # RayStation texts below: str() if not a str
                             Feasibility=json.dumps(b["feasibility"], default=str),
                             RebuildProblems=json.dumps(b["rebuild_problems"], default=str),
                             UnspacedLayers=b["unspaced_layers"],
                             Technique=b["technique"], Beams=b["beams"], AcquisitionTime=b.get("exam_time", ""))
                          for b in plan["beam_sets"]]
            rows += [row(info, "group", Case=case["name"], Name=g["name"], Exams=json.dumps(g["exams"]),
                         FramesOfReference=json.dumps(g["frames_of_reference"]), AcquisitionTime=g.get("time", ""))
                     for g in case["groups"]]
            rows += [row(info, "ct", Case=case["name"], Exam=exam, ImagingSystem=system, CTProblem=problem)
                     for exam, (system, problem) in case["ct"].items()]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=PLAN_INFO_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def read_plan_info(path):
    """Patients written by write_plan_info, as describe_patient returns them."""
    infos = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if [c for c in PLAN_INFO_COLUMNS if c not in PLAN_INFO_LATER_COLUMNS] != \
                [c for c in reader.fieldnames or [] if c not in PLAN_INFO_LATER_COLUMNS]:
            raise ValueError("%s is not a plan info CSV (expected columns %s)" % (path, ",".join(PLAN_INFO_COLUMNS)))
        for line, r in enumerate(reader, start=2):
            try:
                record = r["Record"]
                if record == "patient":
                    infos.append({"SearchKey": r["SearchKey"], "PatientID": r["PatientID"],
                                  "PatientName": r["PatientName"], "Database": r["Database"], "cases": [],
                                  "machines": json.loads(r["Machines"]), "ct_systems": json.loads(r["CTSystems"]),
                                  "error": r["Error"]})
                    continue
                cases = infos[-1]["cases"]
                if record == "case":
                    cases.append({"name": r["Case"], "plans": [], "groups": [], "ct": {}})
                elif record == "plan":
                    cases[-1]["plans"].append({"name": r["Plan"], "beam_sets": []})
                elif record == "beam_set":
                    cases[-1]["plans"][-1]["beam_sets"].append(
                        {"name": r["Name"], "exam": r["Exam"], "frame_of_reference": r["FrameOfReference"] or None,
                         "machine": r["Machine"], "machine_problem": r["MachineProblem"],
                         "feasibility": json.loads(r["Feasibility"]),
                         "rebuild_problems": json.loads(r["RebuildProblems"]),
                         "unspaced_layers": int(r["UnspacedLayers"]), "technique": r["Technique"],
                         "beams": int(r["Beams"]), "unusable": r.get("Unusable") or "",
                         "exam_time": r.get("AcquisitionTime") or ""})
                elif record == "group":
                    cases[-1]["groups"].append({"name": r["Name"], "exams": json.loads(r["Exams"]),
                                                "frames_of_reference": json.loads(r["FramesOfReference"]),
                                                "time": r.get("AcquisitionTime") or ""})
                elif record == "ct":
                    cases[-1]["ct"][r["Exam"]] = (r["ImagingSystem"], r["CTProblem"])
                else:
                    raise ValueError("unknown record %r" % record)
            except (IndexError, KeyError, TypeError, ValueError) as error:
                raise ValueError("%s line %d: %s" % (path, line, error))
    return infos


# ----------------------------------------------------------------------------- run bookkeeping

class StopRequested(Exception):
    """Stop was pressed: raised between stages and stage steps, never inside a RayStation call."""


def status_row(job, status="pending", message=""):
    row = {c: job.get(c, "") for c in STATUS_COLUMNS}
    row.update(Status=status, Message=message, Updated=datetime.datetime.now().isoformat(timespec="seconds"))
    return row


def write_status(path, rows):
    """Rewrite the status CSV through a temporary file, so a crash leaves the old or the new file, never half."""
    with open(path + ".tmp", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=STATUS_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(path + ".tmp", path)


def read_status(path):
    """(every row of a status CSV, the jobs Resume runs: the rows whose Status is not in DONE_STATUSES, with their
    NewPlanName, Period and StartPhase, and StatusIndex, the row they update)."""
    read_completed_csv(path)  # checks the selection columns and cells
    with open(path, newline="", encoding="utf-8-sig") as f:
        raw = list(csv.DictReader(f))
    missing = [c for c in STATUS_COLUMNS if c not in (raw[0] if raw else {})]
    if missing:
        raise ValueError("%s is not a status file; missing columns: %s" % (os.path.basename(path), ", ".join(missing)))
    rows = [{c: (r.get(c) or "").strip() for c in STATUS_COLUMNS} for r in raw if (r.get("PatientID") or "").strip()]
    jobs = [dict(row, Period=parse_period(row["Period"]), StatusIndex=i)
            for i, row in enumerate(rows) if row["Status"] not in DONE_STATUSES]
    return rows, jobs


class Run:
    """Log, progress file, report files and the current position for the progress panel."""

    def __init__(self, out_dir, n_patients, save_patient=True, listener=None, on_log=None, stop_event=None):
        self.out_dir = out_dir
        self.n_patients = n_patients
        self.stages = [s for s in STAGES if save_patient or s != "save"]
        self.n_stages = len(self.stages)
        self.stopped = ""  # why the batch stopped early (connection to RayStation lost, or Stop)
        self.stop_event = stop_event  # set by the window's Stop: checked before each stage and each stage step
        self.listener = listener or (lambda run: None)
        self.on_log = on_log or (lambda line: None)  # each log line, e.g. to the window's log panel
        self.index = self.stage_no = self.n_ok = 0
        self.patient_id = self.stage_name = self.detail = ""
        self.t0 = time.time()
        self.last_progress = 0.0
        self.log_path = os.path.join(out_dir, "4DDD_batch_log.txt")
        self.report_path = os.path.join(out_dir, "4DDD_beam_dose_report.csv")
        self.summary_path = os.path.join(out_dir, "4DDD_patient_summary.csv")
        self.time_path = os.path.join(out_dir, "time_breakdown.json")
        self.times = {}
        for path, columns in ((self.report_path, REPORT_COLUMNS), (self.summary_path, SUMMARY_COLUMNS)):
            if not os.path.exists(path):
                self._append_rows(path, columns, [])

    @staticmethod
    def _append_rows(path, columns, rows):
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            if new:
                writer.writeheader()
            writer.writerows(rows)

    def log(self, message):
        line = "%s [%7.1fs] %s" % (datetime.datetime.now().isoformat(timespec="seconds"),
                                   time.time() - self.t0, message)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        self.on_log(line)
        if VERBOSE:
            print(line, file=sys.stderr)

    def progress(self, done, stage, force=False):
        """Overwrite <out_dir>/progress ('pct stage eta updated_at'), at most every 30 s."""
        now = time.time()
        if not force and now - self.last_progress < 30:
            return
        self.last_progress = now
        pct = 100.0 * done / self.n_patients
        elapsed = now - self.t0
        eta = "%.0fs" % (elapsed * (self.n_patients - done) / done) if done else "unknown"
        with open(os.path.join(self.out_dir, "progress"), "w", encoding="utf-8") as f:
            f.write("%.1f %s %s %s\n" % (pct, stage.replace(" ", "_"), eta,
                                         datetime.datetime.now().isoformat(timespec="seconds")))

    def check_stop(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise StopRequested("stopped by the user %s %s%s" % ("in" if self.detail else "before", self.stage_name,
                                                                  " after " + self.detail if self.detail else ""))

    def set_detail(self, text):
        """Sub-step of the current stage (e.g. the phase being computed); Stop takes effect here too."""
        self.check_stop()
        self.detail = text
        self.log("      " + text)
        self.listener(self)

    def stage(self, patient_id, index, name, func, *args):
        """Run one stage, recording its wall time and updating all progress displays."""
        self.index, self.patient_id, self.stage_name, self.detail = index, patient_id, name, ""
        self.stage_no = self.stages.index(name) + 1
        self.check_stop()
        label = "patient %d/%d %s: stage %d/%d %s" % (index + 1, self.n_patients, patient_id,
                                                      self.stage_no, self.n_stages, name)
        self.log("start " + label)
        set_progress(label, percentage=100.0 * index / self.n_patients, operation="[4DDD batch]")
        self.progress(index, "%s:%s" % (patient_id, name))
        self.listener(self)
        t = time.time()
        result = func(*args)
        seconds = time.time() - t
        self.times.setdefault(patient_id, {})[name] = round(seconds, 1)
        self.log("done  %s (%.1f s)" % (label, seconds))
        return result

    def add_patient(self, summary, report_rows):
        self._append_rows(self.report_path, REPORT_COLUMNS, report_rows)
        self._append_rows(self.summary_path, SUMMARY_COLUMNS, [summary])
        with open(self.time_path, "w", encoding="utf-8") as f:
            json.dump(self.times, f, indent=1)


# ----------------------------------------------------------------------------- deprecated machine override
# Same code as scripts/rs_machine_override.py (this script must stay one file).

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


# ----------------------------------------------------------------------------- RayStation steps

def matching_patients(patient_db, key, use_index_service, by_name):
    """PatientInfos a cell names: by_name, the patients every word of the name matches
    (see patient_filters); otherwise the exact PatientID match.

    use_index_service also searches the old (secondary) databases through the
    RayStation IndexService; the result then covers primary and secondary.
    """
    def query(flt):
        if use_index_service:
            return list(patient_db.QueryPatientInfo(Filter=flt, UseIndexService=True))
        return list(patient_db.QueryPatientInfo(Filter=flt))

    if not by_name:
        return query({'PatientID': '^' + re.escape(key) + '$'})
    tokens = name_tokens(key)
    candidates = {}
    for flt in patient_filters(tokens):
        for info in query(flt):
            candidates[info_field(info, "Id") or info_field(info, "PatientID")] = info
    return [info for info in candidates.values() if info_matches(info, tokens)]


def index_service_problem(patient_db):
    """'' when the IndexService finds patients outside the primary database, else the likely reason.

    QueryPatientInfo(UseIndexService=True) searches the old databases only "if
    RayStation is configured to use index service"; otherwise it fails or quietly
    returns the primary patients. Both are told apart from a working IndexService
    by the patients it returns that the primary database lacks.
    """
    try:
        everywhere = list(patient_db.QueryPatientInfo(Filter={}, UseIndexService=True))
    except Exception as error:
        return "The IndexService search failed, so RayStation is probably not connected to an IndexService: %s" % error
    primary = {info_field(i, "PatientID") for i in patient_db.QueryPatientInfo(Filter={})}
    if all(info_field(i, "PatientID") in primary for i in everywhere):
        return ("The IndexService search found no patient outside the primary database (%d patients). RayStation "
                "is probably not connected to an IndexService, or the old databases hold no other patients."
                % len(primary))
    return ""


def find_patient_info(key, search_old_db, by_name):
    """(PatientInfo, found only in an old database) of the one patient a cell names by name or ID.

    The primary database is searched first; old databases only when it has no match.
    """
    patient_db = get_current("PatientDB")
    matches, in_old_db = matching_patients(patient_db, key, False, by_name), False
    if not matches and search_old_db:
        try:
            matches, in_old_db = matching_patients(patient_db, key, True, by_name), True
        except Exception as error:
            raise ValueError("Old-database search needs the RayStation IndexService: %s" % error)
    if len(matches) != 1:
        found = ", ".join("%s (%s^%s)" % (info_field(i, "PatientID"), info_field(i, "LastName"),
                                          info_field(i, "FirstName")) for i in matches[:10])
        where = " in the primary or old databases" if search_old_db else " in the primary database"
        raise ValueError("%r matches %d patients by %s%s%s"
                         % (key, len(matches), "name" if by_name else "ID", ": " + found if found else where,
                            "" if found or search_old_db else " (load old-database patients in Prep first)"))
    return matches[0], in_old_db


def open_patient(patient_info, upgrade):
    """Load a patient; upgrade=True moves an old-database patient to the primary database and saves it."""
    patient = get_current("PatientDB").LoadPatient(PatientInfo=patient_info, AllowPatientUpgrade=upgrade)
    if upgrade:
        patient.Save()
    return patient


def find_patient(key):
    """Load the one primary-database patient with this PatientID (used by the computing stage)."""
    return open_patient(find_patient_info(key, False, False)[0], False)


def unavailable_info(key, message, database=""):
    return {"SearchKey": key, "PatientID": "", "PatientName": "", "Database": database, "cases": [],
            "machines": [], "ct_systems": [], "error": message}


def scan_facts(bs):
    """('' for a beam set 4DDD can use, else why not; number of energy layers without a line spacing), reading
    each layer's Spots once. Not usable: no machine reference, or layers without spots (a wobbling beam set has
    Segment.Spots None, so its spot spacing cannot be read; user, 2026-11-25). Layers created by script, such as
    those of a plan converted by rs_machine_override.py, get no line spacing (SpotGridSpacing 0), and phase
    sorting divides by it."""
    if bs.MachineReference is None:
        return "no treatment machine (MachineReference is empty)", 0
    unspaced = 0
    for beam in bs.Beams:
        for segment in beam.Segments:
            spots = segment.Spots
            if spots is None:
                return "%s delivery has no spots; 4DDD needs a scanned beam set" % bs.DeliveryTechnique, 0
            unspaced += not spots.SpotGridSpacing
    return "", unspaced


def unusable_beam_set(name, reason, exam="", frame=None, machine="", technique="", beams=0):
    """describe_beam_set's data for a beam set 4DDD cannot use; Prep shows reason as its problem."""
    return {"name": name, "exam": exam, "frame_of_reference": frame, "machine": machine, "machine_problem": "",
            "feasibility": {}, "rebuild_problems": {}, "unspaced_layers": 0, "technique": technique, "beams": beams,
            "unusable": reason, "exam_time": ""}


def describe_beam_set(bs, frames, machine_db, machines, commission_times=None, defaults=DEFAULT_MACHINES):
    """Plain data of a beam set. When its machine is deprecated, MachineFeasibilityTest is run only for the
    proposed MachineOverride (proposed_machine with defaults, Prep's machine per type; none when no machine
    can be proposed): testing every
    commissioned machine was slow, and Prep cannot test later because the patient is closed by then. Another
    override is tested at the computing stage (process_patient logs it). commission_times: machine_problem's
    cache."""
    exam = bs.GetPlanningExamination().Name
    unusable, unspaced = scan_facts(bs)
    if unusable:  # read nothing that needs spots or a machine
        reference = bs.MachineReference
        return unusable_beam_set(bs.DicomPlanLabel, unusable, exam, frames.get(exam),
                                 reference.MachineName if reference is not None else "", bs.DeliveryTechnique,
                                 len(bs.Beams))
    machine = bs.MachineReference.MachineName
    problem = machine_problem(machine_db, bs.MachineReference, machines, commission_times)
    facts = beam_facts(bs)
    proposed = proposed_machine(machine, problem, machines, defaults)
    return {"name": bs.DicomPlanLabel, "exam": exam, "frame_of_reference": frames.get(exam),
            "machine": machine, "machine_problem": problem,
            "feasibility": feasibility(bs, [proposed]) if proposed else {},
            "rebuild_problems": {m: rebuild_problems(bs, m, facts) for m in machines},
            "unspaced_layers": unspaced, "technique": bs.DeliveryTechnique, "beams": len(bs.Beams),
            "unusable": "", "exam_time": ""}


def read_beam_set(bs, *args):
    """describe_beam_set, or an unusable beam set with the error when reading it fails, so one odd beam set
    (another technique, no machine) does not make the patient's other plans unavailable in Prep."""
    try:
        return describe_beam_set(bs, *args)
    except Exception as error:
        name = attempt_text(lambda: bs.DicomPlanLabel)
        print("4DDD prep: beam set %s could not be read\n%s" % (name, traceback.format_exc()), file=sys.stderr)
        return unusable_beam_set(name, "ERROR reading this beam set: %s: %s" % (type(error).__name__, error))


def attempt_text(read):
    """read() as text, or '?' when it fails."""
    try:
        return str(read())
    except Exception:
        return "?"


def acquisition_text(case, exam_name):
    """exam_time of the case's examination as ACQUISITION_FORMAT text, '' when unknown or unreadable."""
    try:
        exam = case.Examinations[exam_name]
    except Exception:  # KeyError or a .NET exception
        return ""
    value = exam_time(exam)
    return value.strftime(ACQUISITION_FORMAT) if value else ""


def add_acquisition_times(case, plans, groups):
    """Set each beam set's exam_time (its planning CT) and each 4DCT group's time (its first phase; only groups with
    phases 00..90, the ones Prep offers), reading each examination once."""
    texts = {}

    def text(exam_name):
        if exam_name not in texts:
            texts[exam_name] = acquisition_text(case, exam_name) if exam_name else ""
        return texts[exam_name]

    for plan in plans:
        for beam_set in plan["beam_sets"]:
            beam_set["exam_time"] = text(beam_set["exam"])
    for group in groups:
        group["time"] = "" if phase_group_problem(group["exams"]) else text(group["exams"][0])


def describe_patient(key, patient, commission_times=None, defaults=DEFAULT_MACHINES):
    """Cases, plans, beam sets (with machine state) and examination groups of a loaded patient, as plain
    data; "machines" lists the commissioned ion machines offered as MachineOverride. commission_times is
    machine_problem's cache, shared by the patients of one Prep load; defaults is Prep's machine per type
    (describe_beam_set). The read time goes to the script log."""
    started = time.time()
    machine_db = get_current("MachineDB")
    machines = commissioned_machines(machine_db)
    systems, times = ct_imaging_systems(patient, machine_db)
    cases = []
    for case in patient.Cases:
        frames, tables = {}, {}  # examination: its frame of reference; (its CT imaging system, why it is old or '')
        for exam in case.Examinations:
            name, equipment = exam.Name, exam.EquipmentInfo
            frames[name] = equipment.FrameOfReference
            reference = optional(equipment, "ImagingSystemReference")
            tables[name] = (reference.ImagingSystemName if reference is not None else "",
                            imaging_problem(exam, systems, times))
        plans = [{"name": plan.Name,
                  "beam_sets": [read_beam_set(bs, frames, machine_db, machines, commission_times, defaults)
                                for bs in plan.BeamSets]}
                 for plan in case.TreatmentPlans]
        groups = []
        for group in case.ExaminationGroups:
            exams = [item.Examination.Name for item in group.Items]
            groups.append({"name": group.Name, "exams": exams,
                           "frames_of_reference": sorted({frames.get(e) for e in exams} - {None}), "time": ""})
        add_acquisition_times(case, plans, groups)
        cases.append({"name": case.CaseName, "plans": plans, "groups": groups, "ct": tables})
    print("4DDD prep: %s read in %.1f s: %d plans, %d beam sets"
          % (key, time.time() - started, sum(len(c["plans"]) for c in cases),
             sum(len(p["beam_sets"]) for c in cases for p in c["plans"])), file=sys.stderr)
    return {"SearchKey": key, "PatientID": patient.PatientID, "PatientName": patient.Name, "Database": "",
            "cases": cases, "machines": machines, "ct_systems": systems, "error": ""}


def plan_name_filter(name):
    """QueryPlanInfo filter for the plan named exactly so: the filter is a regex (patients are matched with ^...$),
    and '1st-Lung' alone also matched '1st-Lung-261125' and its phase plans; plan_infos[0] was then another plan
    (2026-11-26: "The given key, '1st-Lung', is not present in the collection")."""
    return {'Name': '^' + re.escape(name) + '$'}


def load_patient(job):
    patient = find_patient(job["PatientID"])
    case = patient.Cases[job["CaseName"]]
    case.SetCurrent()
    plan_infos = case.QueryPlanInfo(Filter=plan_name_filter(job["PlanName"]))
    if not plan_infos:
        raise ValueError("Plan %r not found in case %s" % (job["PlanName"], job["CaseName"]))
    plan = case.LoadPlan(PlanInfo=plan_infos[0])
    beam_set = plan.BeamSets[job["BeamSetName"]]
    phase_exams = [item.Examination.Name for item in case.ExaminationGroups[job["ExamGroupName"]].Items]
    problem = phase_group_problem(phase_exams)
    if problem:
        raise ValueError("%s: %s" % (job["ExamGroupName"], problem))
    return patient, case, plan, beam_set, phase_exams


def sort_spots(beam_set, period, start_phase, machine_name=""):
    """Phase of every spot of every beam of the source beam set, with the scanning speed and dose-rate
    limits of machine_name ('' = the beam set's machine). Each layer is read once; a layer without line
    spacing (scan_facts) is refused before the machine is loaded. Returns (spot phases per beam and layer, the
    beams read: [(name, BeamMU, [(energy, spacing, weights, positions [{'x', 'y'}])])], the machine's maximum
    scanning speed in cm/s), so spot removal and check_phases need no second read."""
    beams = []
    for beam in beam_set.Beams:
        layers = []
        for segment in beam.Segments:
            spots = segment.Spots
            layers.append((segment.NominalEnergy, spots.SpotGridSpacing, list(spots.Weights),
                           [{'x': p.x, 'y': p.y} for p in spots.Positions]))
        beams.append((beam.Name, beam.BeamMU, layers))
    unspaced = sum(1 for _, _, layers in beams for _, spacing, _, _ in layers if not spacing)
    if unspaced:
        raise ValueError("beam set %s has %d energy layers without line spacing (rebuilt by script?); choose the "
                         "original plan with a MachineOverride" % (beam_set.DicomPlanLabel, unspaced))
    machine = get_current("MachineDB").GetTreatmentMachine(
        machineName=machine_name or beam_set.MachineReference.MachineName, lockMode=None)
    scanning = machine.BeamQualities[0].ScanningProperties
    max_speed = scanning.BeamScanningMaximumSpeed[0] * 100
    dr_max_limit = scanning.DoseRateMaximumLimit
    phases = [phase_sort_beam([layer[:3] for layer in layers], beam_mu, period, start_phase, max_speed, dr_max_limit)
              for _, beam_mu, layers in beams]
    return phases, beams, max_speed


def phase_plan_name(new_plan_name, exam_name):
    """Alternative plan of new_plan_name on a phase CT: '<new plan>_<phase CT>', e.g. 1st-lung-261125_00-250430."""
    return "%s_%s" % (new_plan_name, exam_name)


def read_prescription_goals(case, plan, beam_set):
    """read_goals without the optimization functions, for copy_goals: the phase plans are only computed, and functions
    copied without their restrictions to beams or beam sets can conflict ("Conflicting dose levels in PTV_High
    (Uniform Dose < Uniform Dose)" at ComputeDose, 2026-11-25), so the batch copies the prescription only."""
    rois = {r.Name for r in case.PatientModel.RegionsOfInterest}
    pois = {p.Name for p in case.PatientModel.PointsOfInterest}
    prescription = read_prescription(beam_set, rois, pois)
    return prescription, optional(optimization_of(plan, beam_set.DicomPlanLabel), "AutoScaleToPrescription"), []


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


def create_phase_plans(case, plan, beam_set, new_plan_name, phase_exams, machine_name="", detail=None,
                       alternatives=True):
    """Copy the beam set of plan to the new plan (on machine_name when given, with its prescription and
    prescription: read_prescription_goals, read before anything is made), then one alternative plan per phase CT
    (not when alternatives is False: rebuild_phase_plans makes the phase plans then).
    Refused before anything is made when a phase plan name (phase_plan_name) is taken (an earlier 4DDD run).
    detail(text), when given, gets a line as each rebuilt beam (with the layers rebuilt so far) and each later
    step starts, so the log's times split the stage (seconds per CreatePBSIonSegment). Returns (planning CT,
    notes on the copy)."""
    detail = detail or (lambda text: None)

    def rebuilt(text, done, total):  # copy_plan_to_machine's progress; every layer would be too many lines
        if ", layer " not in text:
            detail("%s (%d/%d layers rebuilt)" % (text, done, total))
    taken = sorted({phase_plan_name(new_plan_name, name) for name in phase_exams}
                   & {p.Name for p in case.TreatmentPlans})
    if taken:
        raise ValueError("phase plans %s exist from an earlier 4DDD run in case %s; rename them first"
                         % (", ".join(taken), case.CaseName))
    ref_exam = beam_set.GetPlanningExamination().Name
    notes = []
    if machine_name:
        goals = read_prescription_goals(case, plan, beam_set)
        # the beam set keeps its name: RayStation allows 16 characters ("1st-Mediastinum-261125" was refused, 2026-11-25)
        new_plan, notes = copy_plan_to_machine(case, new_plan_name, ref_exam,
                                               [(beam_set, machine_name, beam_set.DicomPlanLabel)],
                                               get_current("MachineDB"), rebuilt)
        detail("prescription")
        copy_goals(case, new_plan, new_plan.BeamSets[0], goals)
        notes.append("%s: prescription (%d) copied, not the optimization functions (phase plans are not optimized)"
                     % (new_plan_name, len(goals[0])))
    else:
        case.AddNewPlanFromBeamSets(PlanName=new_plan_name, PlannedBy="", Comment="",
                                    ExaminationName=ref_exam, RadiationSets=[beam_set])
    detail("External and table ROIs on the phase CTs")
    roi_names = {r.Name for r in case.PatientModel.RegionsOfInterest}
    table_rois = [name for name in TABLE_ROIS if name in roi_names]
    for exam_name in phase_exams:
        geometries = case.PatientModel.StructureSets[exam_name].RoiGeometries
        if not geometries['External'].HasContours():
            case.PatientModel.RegionsOfInterest['External'].CreateExternalGeometry(
                Examination=case.Examinations[exam_name], ThresholdLevel=-500)
        if table_rois and not geometries[table_rois[-1]].HasContours():
            case.PatientModel.CopyRoiGeometries(
                SourceExamination=case.Examinations[ref_exam], TargetExaminationNames=[exam_name],
                RoiNames=table_rois, ImageRegistrationNames=[], TargetExaminationNamesToSkipAddedReg=[exam_name])
    if not alternatives:
        return ref_exam, notes
    detail("%d alternative plans" % len(phase_exams))
    plan_info = case.QueryPlanInfo(Filter=plan_name_filter(new_plan_name))[0]
    for exam_name in phase_exams:
        licensed(lambda exam_name=exam_name: case.LoadPlan(PlanInfo=plan_info).CreateAlternativePlan(
            PlanName=phase_plan_name(new_plan_name, exam_name), ExaminationName=exam_name), detail)
    return ref_exam, notes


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


def keep_spots_all_phases(phase_plans, phase_exams, spot_phases, positions, run):
    """positions: the source's (sort_spots), or None to read them once from the first phase plan: a beam rebuilt
    on a MachineOverride has the spots adjust_line_segments moved (up to 0.2 mm, 2026-11-26), and the line start
    written must be computed from them."""
    if positions is None:
        positions = [[[{'x': p.x, 'y': p.y} for p in layer.Spots.Positions] for layer in beam.Segments]
                     for beam in phase_plans[0].BeamSets[0].Beams]
    for k, (plan, exam_name) in enumerate(zip(phase_plans, phase_exams)):
        run.set_detail("%s (%d/%d)" % (exam_name, k + 1, len(phase_plans)))
        beam_set = plan.BeamSets[0]
        beam_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
        n_deleted, n_fixed = keep_phase_spots(beam_set, spot_phases, phase_index_of(exam_name), positions)
        run.log("%s: %d layers deleted, %d line starts corrected" % (exam_name, n_deleted, n_fixed))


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


def split_phases(beams, spot_phases, phase_exams):
    """The phase CTs in which spot removal leaves a layer with a gap (a filler would go in it)."""
    return [name for name in phase_exams
            if any(layer is not None and layer[3] for (_, _, layers), beam_phases in zip(beams, spot_phases)
                   for layer in fill_layers(layers, beam_phases, phase_index_of(name), 0.0))]


def rebuild_phase_plans(case, plan, beam_set, new_plan_name, phase_exams, spot_phases, beams, machine_name, run):
    """The phase plans of a patient whose spot removal leaves layers with gaps (split_phases), made instead of
    CreateAlternativePlan and RemoveSpots: per phase CT a plan phase_plan_name on it with a beam set as
    copy_plan_to_machine makes it on machine_name (the MachineOverride, else the beam set's own machine), every beam
    rebuilt (rebuild_beam_layers) from its layers in the phase with gap fillers (fill_layers at FILL_MARGIN) and
    BeamMU keeping each spot's MU, the prescription (read_prescription_goals) and the default dose grid. Every beam
    is rebuilt because a scripted layer can only be added to a new beam (BeamMU cannot be set on an existing one);
    a beam without gaps gets the spots RemoveSpots would leave (the same dose, tools/probe_phase_rebuild.py,
    2026-11-26). Returns the phase plans in phase_exams' order."""
    rules = machine_rules(get_current("MachineDB"), machine_name)
    goals = read_prescription_goals(case, plan, beam_set)
    technique = beam_set.DeliveryTechnique
    plans = []
    for k, exam_name in enumerate(phase_exams):
        run.set_detail("%s (%d/%d)" % (exam_name, k + 1, len(phase_exams)))
        phase_plan = case.AddNewPlan(PlanName=phase_plan_name(new_plan_name, exam_name), PlannedBy="", Comment="",
                                     ExaminationName=exam_name)
        copy_set = phase_plan.AddNewBeamSet(
            Name=beam_set.DicomPlanLabel, ExaminationName=exam_name, MachineName=machine_name,
            Modality=beam_set.Modality, TreatmentTechnique=TREATMENT_TECHNIQUES.get(technique, technique),
            PatientPosition=beam_set.PatientPosition, NumberOfFractions=beam_set.FractionationPattern.NumberOfFractions,
            CreateSetupBeams=False)
        fillers, added = 0, 0.0
        for beam, (_, mu, layers), beam_phases in zip(beam_set.Beams, beams, spot_phases):
            kept = [layer for layer in fill_layers(layers, beam_phases, phase_index_of(exam_name), FILL_MARGIN)
                    if layer is not None]
            rebuild_beam_layers(copy_set, beam_set, beam, rules, [layer[:3] for layer in kept],
                                mu * sum(sum(layer[2]) for layer in kept))
            fillers += sum(len(layer[3]) for layer in kept)
            added += mu * sum(layer[2][i] for layer in kept for i in layer[3])
        copy_goals(case, phase_plan, copy_set, goals)
        copy_set.SetDefaultDoseGrid(VoxelSize=DOSE_GRID_VOXEL)
        run.log("%s: rebuilt, %d gap fillers adding %.5f MU at %.2f x each layer's fewest MU per cm"
                % (exam_name, fillers, added, FILL_MARGIN))
        plans.append(phase_plan)
    return plans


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


def compute_phase_doses(phase_plans, run, uncertainty):
    for k, plan in enumerate(phase_plans):
        run.set_detail("%s (%d/%d)" % (plan.Name, k + 1, len(phase_plans)))
        compute_dose(plan.BeamSets[0], uncertainty)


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


def accumulate_4ddd(case, ref_exam, phase_plans, dose_name, run, group=DIR_GROUP):
    """Deform every phase total dose to the planning CT and sum them; returns the summed dose."""
    n_before = len(evaluation_doses_on(case, ref_exam))
    for i, plan in enumerate(phase_plans):
        run.set_detail("map %s (%d/%d)" % (plan.Name, i + 1, len(phase_plans)))
        case.MapDose(FractionEvaluationIndex=0, DoseDistribution=plan.TreatmentCourse.TotalDose,
                     StructureRegistration=case.StructureRegistrations[group + str(i + 1)],
                     ReferenceDoseGrid=None)
    mapped = evaluation_doses_on(case, ref_exam)[n_before:]
    if len(mapped) != len(phase_plans):
        raise RuntimeError("Expected %d mapped phase doses on %s, found %d"
                           % (len(phase_plans), ref_exam, len(mapped)))
    run.set_detail("sum %d phase doses" % len(mapped))
    case.CreateSummedDose(DoseName=dose_name, FractionNumber=0, DoseDistributions=mapped,
                          Weights=[1] * len(mapped))
    return evaluation_doses_on(case, ref_exam)[-1]


def saved_4ddd(case, ref_exam, new_name):
    """(phase plans, phase CTs, summed dose) that an earlier run of new_name saved: the plans named
    phase_plan_name(new_name, <their planning CT>) for phases 00..90 once each, in phase order, and the evaluation dose
    on ref_exam named new_name (a summed dose has a Name: RaySearch's sg8 evaluation dose example); None when any
    is missing."""
    plans = [p for p in case.TreatmentPlans if p.Name.startswith(new_name + "_")]
    pairs = [(p, p.BeamSets[0].GetPlanningExamination().Name) for p in plans]
    pairs = [(p, exam) for p, exam in pairs if p.Name == phase_plan_name(new_name, exam)]
    if phase_group_problem([exam for _, exam in pairs]):
        return None
    summed = [d for d in evaluation_doses_on(case, ref_exam) if optional(d, "Name") == new_name]
    if not summed:
        return None
    pairs.sort(key=lambda pair: phase_index_of(pair[1]))
    return [p for p, _ in pairs], [exam for _, exam in pairs], summed[-1]


def export_doses(case, phase_plans, summed, patient_dir, dose_name, run, saved=True):
    """Summed 4DDD dose as .npy + .json, written first so a failing DICOM export keeps it; then DICOM RTDOSE of the
    effective (RBE) beam and beam-set doses per phase, only when the patient was saved (RayStation: "Changes must be
    saved before export."). The physical dose lists were refused for these proton beam sets ("Physical dose type is
    not supported", 2026-11-25)."""
    os.makedirs(patient_dir, exist_ok=True)
    dose = np.asarray(summed.DoseValues.DoseData, dtype=np.float32)
    grid = summed.InDoseGrid
    base_path = os.path.join(patient_dir, dose_name + "_dose")
    np.save(base_path + ".npy", dose)
    with open(base_path + ".json", "w", encoding="utf-8") as f:
        json.dump({'unit': 'cGy', 'shape_zyx': list(dose.shape),
                   'corner_cm': {k: getattr(grid.Corner, k) for k in 'xyz'},
                   'voxel_size_cm': {k: getattr(grid.VoxelSize, k) for k in 'xyz'},
                   'number_of_voxels': {k: getattr(grid.NrVoxels, k) for k in 'xyz'}}, f, indent=1)
    if saved:
        dicom_dir = os.path.join(patient_dir, "dicom")
        os.makedirs(dicom_dir, exist_ok=True)
        ids = [plan.BeamSets[0].BeamSetIdentifier() for plan in phase_plans]
        result = case.ScriptableDicomExport(ExportFolderPath=dicom_dir, EffectiveBeamDosesForBeamSets=ids,
                                            EffectiveBeamSetDoseForBeamSets=ids, IgnorePreConditionWarnings=True)
        try:
            messages = json.loads(result)
            for key in ("Warnings", "Notifications"):
                for message in messages.get(key, []):
                    run.log("DICOM export %s: %s" % (key[:-1].lower(), message))
        except (TypeError, ValueError):
            run.log("DICOM export result: %s" % result)
    else:
        run.log("DICOM export skipped: the patient is not saved (RayStation exports saved data only)")
    return float(dose.max())


def max_beam_dose(beam_dose, fallback):
    """Largest dose of a beam dose inside External (GetDoseStatistic, computed in RayStation): reading the whole
    grid (DoseValues.DoseData) to take its maximum cost about 2 s per beam dose, 57 s per patient (2026-11-25).
    fallback(error or None) is called, and the grid maximum returned, when the statistic fails or is 0 (its help:
    "An ROI lacking voxel volumes will return a dose value of zero"; a beam without spots in the phase is 0 both
    ways)."""
    try:
        value = float(beam_dose.GetDoseStatistic(RoiName="External", DoseType="Max"))
        error = None
    except Exception as exc:
        value, error = 0.0, exc
    if value > 0:
        return value
    fallback(error)
    return float(np.max(beam_dose.DoseValues.DoseData))


def beam_dose_rows(job, case_name, source_plan, phase_plans, phase_exams, start_phase, log=lambda message: None):
    """Report rows, one per phase and beam; MaxBeamDose is max_beam_dose (inside External). log gets one line
    when the grid had to be read (max_beam_dose's fallback)."""
    fell_back = []

    def fallback(error):
        if not fell_back:
            log("MaxBeamDose read from the dose grid (slow): GetDoseStatistic(External, Max) %s"
                % ("failed: %s" % error if error else "returned 0"))
        fell_back.append(error)
    rows = []
    for plan, exam_name in zip(phase_plans, phase_exams):
        beam_set = plan.BeamSets[0]
        n_fx = beam_set.FractionationPattern.NumberOfFractions
        beams = {beam.Name: beam for beam in beam_set.Beams}
        for beam_dose in beam_set.FractionDose.BeamDoses:
            beam = beams[beam_dose.ForBeam.Name]
            max_dose = max_beam_dose(beam_dose, fallback)
            rows.append({"PatientID": job["PatientID"], "CaseName": case_name,
                         "SourcePlan": source_plan, "NewPlanName": job["NewPlanName"],
                         "StartPhase": phase_text(start_phase), "PhasePlan": plan.Name,
                         "PhaseExamination": exam_name, "Phase": "%02d" % (10 * phase_index_of(exam_name)),
                         "Beam": beam.Name, "BeamMU": round(beam.BeamMU, 4),
                         "EnergyLayers": len(beam.Segments), "Fractions": n_fx,
                         "MaxBeamDose_cGy_per_fx": round(max_dose, 3),
                         "MaxBeamDose_cGy_total": round(max_dose * n_fx, 3)})
    return rows


def phase_text(start_phase):
    """'00'..'90', or '' for an unknown start phase (None)."""
    return "" if start_phase is None else "%02d" % (10 * start_phase)


def process_patient(job, index, run, save_patient):
    """Full 4DDD for one completed-CSV row; returns (start phase, max 4DDD dose, report rows). When the new plan
    exists, only a run saved up to its export (saved_4ddd) is exported again, with the CSV's start phase (None
    when random)."""
    pid, new_name = job["PatientID"], job["NewPlanName"]
    machine = job.get("MachineOverride", "")
    start_phase = parse_start_phase(job["StartPhase"])
    if start_phase is None:
        start_phase = random.randrange(N_PHASES)
    run.log("%s: case %s, plan %s, beam set %s, 4DCT %s, period %.2f s, start phase %02d, new plan %s%s"
            % (pid, job["CaseName"], job["PlanName"], job["BeamSetName"], job["ExamGroupName"],
               job["Period"], 10 * start_phase, new_name, ", machine override " + machine if machine else ""))
    patient, case, plan, beam_set, phase_exams = run.stage(pid, index, "load", load_patient, job)
    ref_exam = beam_set.GetPlanningExamination().Name
    if new_name in [p.Name for p in case.TreatmentPlans]:  # before the CT copy, which saves the patient
        saved = saved_4ddd(case, ref_exam, new_name)
        if saved is None:
            raise ValueError("already computed: plan %s exists in case %s, without all of its phase plans and summed "
                             "dose %s on %s" % (new_name, job["CaseName"], new_name, ref_exam))
        start_phase = parse_start_phase(job["StartPhase"])  # the earlier run's; a random one is not known
        run.log("%s: plan %s, its %d phase plans and summed dose are saved by an earlier run: export only (start "
                "phase %s)" % (pid, new_name, len(saved[0]), phase_text(start_phase) or "unknown"))
        phase_plans, phase_exams, summed = saved
        return export_patient(job, index, run, case, plan, phase_plans, phase_exams, summed, start_phase, True)
    uncertainty = mc_uncertainty(beam_set)
    if not uncertainty:  # before the CT copy: RayStation refuses the phase doses
        raise ValueError("beam set %s has no Monte Carlo statistical uncertainty and the site settings give none"
                         % job["BeamSetName"])
    if optional(optional(beam_set, "AccurateDoseAlgorithm"), "MCStatisticalUncertaintyForFinalDose") is None:
        run.log("%s: %s has no Monte Carlo statistical uncertainty: phase plans without one get %g (the site's "
                "maximum for clinical ion doses)" % (pid, job["PlanName"], uncertainty))
    originals = list(phase_exams)
    if job.get("CTTable"):  # before anything is made: copy_examinations saves the patient first
        phase_exams = run.stage(pid, index, "CT copy", copy_phase_cts, patient, case, phase_exams, job["CTTable"])
        copied = ["%s -> %s" % pair for pair in zip(originals, phase_exams) if pair[0] != pair[1]]
        run.log("%s: phase CTs copied with conversion table %s: %s" % (pid, job["CTTable"],
                                                                        ", ".join(copied) or "none was old"))
    group = dir_group(case, ref_exam, phase_exams, phase_exams != originals)
    run.log("%s: deformable registration group %s" % (pid, group))
    if machine:  # Prep tested only the proposed override; a warning only, as there
        message = feasibility(beam_set, [machine]).get(machine)
        if message:
            run.log("%s: MachineFeasibilityTest for %s (warning only): %s" % (pid, machine, message))
    spot_phases, beams, max_speed = run.stage(pid, index, "phase sorting", sort_spots, beam_set, job["Period"],
                                              start_phase, machine)
    empty, findings = check_phases(beams, spot_phases, max_speed, phase_exams)
    for line in findings:
        run.log("%s: check: %s" % (pid, line))
    if empty:  # RayStation refuses it ("All beams need to have non-zero MU.", 2026-11-25), so before anything is made
        raise ValueError("no layer left in phase %s; 4DDD cannot compute such a phase plan" % ", ".join(empty))
    split = split_phases(beams, spot_phases, phase_exams)
    if split:  # before anything is made
        target = machine or beam_set.MachineReference.MachineName
        problems = rebuild_problems(beam_set, target)
        if problems:
            raise ValueError("spot removal leaves layers with gaps in phase %s, so the phase plans are rebuilt, but: %s"
                             % (", ".join(split), "; ".join(problems)))
        run.log("%s: layers with gaps in phase %s: the phase plans are rebuilt with gap fillers (the check lines "
                "above describe RemoveSpots)" % (pid, ", ".join(split)))
    _, notes = run.stage(pid, index, "phase plans", create_phase_plans, case, plan, beam_set, new_name,
                         phase_exams, machine, run.set_detail, not split)
    for note in notes:
        run.log("%s: %s" % (pid, note))
    if split:
        phase_plans = run.stage(pid, index, "spot removal", rebuild_phase_plans, case, plan, beam_set, new_name,
                                phase_exams, spot_phases, beams, target, run)
    else:
        phase_plans = [case.TreatmentPlans[phase_plan_name(new_name, name)] for name in phase_exams]
        run.stage(pid, index, "spot removal", keep_spots_all_phases, phase_plans, phase_exams, spot_phases,
                  None if machine else [[layer[3] for layer in layers] for _, _, layers in beams], run)
    run.stage(pid, index, "dose computation", compute_phase_doses, phase_plans, run, uncertainty)
    run.stage(pid, index, "deformable registration", register_phases, case, ref_exam, phase_exams, group)
    summed = run.stage(pid, index, "dose accumulation", accumulate_4ddd, case, ref_exam, phase_plans,
                       new_name, run, group)
    if save_patient:  # before the export: ScriptableDicomExport refuses unsaved changes
        run.stage(pid, index, "save", patient.Save)
    return export_patient(job, index, run, case, plan, phase_plans, phase_exams, summed, start_phase, save_patient)


def export_patient(job, index, run, case, plan, phase_plans, phase_exams, summed, start_phase, saved):
    """Export stage and report rows of process_patient; returns its (start phase, max 4DDD dose, report rows)."""
    pid = job["PatientID"]
    patient_dir = os.path.join(run.out_dir, re.sub(r'[\\/:*?"<>|]', "_", pid))

    def export():  # the report rows read RayStation too, so they are timed with the export
        peak = export_doses(case, phase_plans, summed, patient_dir, job["NewPlanName"], run, saved)
        run.set_detail("beam dose report")
        return peak, beam_dose_rows(job, case.CaseName, plan.Name, phase_plans, phase_exams, start_phase,
                                    lambda message: run.log("%s: %s" % (pid, message)))
    max_4ddd, rows = run.stage(pid, index, "export", export)
    return start_phase, max_4ddd, rows


def connection_lost(error):
    """True for the errors RayStation's script connection gives once RayStation crashed or its script service
    stopped (2026-11-24/25 runs: "The pipe has been ended" in LoadPatient, then "Faulted state" in every call)."""
    message = "%s: %s" % (type(error).__name__, error)
    return any(marker in message for marker in CONNECTION_LOST)


def run_batch(jobs, out_dir, save_patient, listener=None, on_log=None, stop_event=None, status=None):
    """Process jobs serially; a failing patient is logged and the batch continues, unless the connection to
    RayStation is lost: then every later call would fail at once, so the batch stops and writes the patients
    not run (the failing one included) to REMAINING_CSV, a completed CSV to start again with. stop_event (set by
    Stop) stops it before the next stage or stage step; that patient's unsaved work is left as after a failure.
    STATUS_CSV holds every row with its status (pending, running, OK, FAILED, stopped, not run), rewritten as each
    patient starts and ends; status: its rows when resuming (read_status), each job updating row job["StatusIndex"];
    None starts a new file."""
    run = Run(out_dir, len(jobs), save_patient, listener, on_log, stop_event)
    status_path = os.path.join(out_dir, STATUS_CSV)
    if status is None:
        status = [status_row(job) for job in jobs]
    slots = [job.get("StatusIndex", index) for index, job in enumerate(jobs)]

    def mark(index, state, message=""):
        status[slots[index]] = status_row(status[slots[index]], state, message)
    write_status(status_path, status)
    run.log("batch start: %d patients, output %s, save patient %s, status file %s"
            % (len(jobs), out_dir, save_patient, status_path))
    for index, job in enumerate(jobs):
        t = time.time()
        summary = {"PatientID": job["PatientID"], "Status": "OK", "StartPhase": "",
                   "Max4DDD_cGy": "", "Message": ""}
        rows = []
        mark(index, "running")
        write_status(status_path, status)
        try:
            start_phase, max_4ddd, rows = process_patient(job, index, run, save_patient)
            summary.update(StartPhase=phase_text(start_phase), Max4DDD_cGy=round(max_4ddd, 3))
            run.n_ok += 1
            mark(index, "OK")
        except StopRequested as error:
            run.stopped = "%s at patient %s; Resume runs it and the %d after it from %s" % (
                error, job["PatientID"], len(jobs) - index - 1, status_path)
            mark(index, "stopped", str(error))
            write_status(status_path, status)
            run.log("batch stopped: " + run.stopped)
            run.index, run.stage_no, run.stage_name, run.detail = index, 0, "", ""
            run.listener(run)
            break
        except Exception as error:
            summary.update(Status="FAILED", Message=str(error).replace("\n", " ")[:500])
            run.log("FAILED %s:\n%s" % (job["PatientID"], traceback.format_exc()))
            mark(index, "FAILED", summary["Message"])
            if connection_lost(error):
                path = os.path.join(out_dir, REMAINING_CSV)
                write_completed_csv(path, [{c: j.get(c, "") for c in COMPLETED_COLUMNS} for j in jobs[index:]])
                mark(index, "not run", summary["Message"][:200])
                run.stopped = ("lost the connection to RayStation at patient %s (%s). That patient and the %d after "
                               "it are listed in %s: restart RayStation and start again with that file, or Resume" % (
                                   job["PatientID"], summary["Message"][:200], len(jobs) - index - 1, path))
            elif index + 1 < len(jobs):
                time.sleep(FAILURE_PAUSE)
        write_status(status_path, status)
        summary["Seconds"] = round(time.time() - t, 1)
        run.add_patient(summary, rows)
        run.index, run.stage_no, run.stage_name, run.detail = index + 1, 0, "", ""
        run.progress(index + 1, "patient %d/%d done" % (index + 1, len(jobs)), force=True)
        run.listener(run)
        if run.stopped:
            run.log("batch stopped: " + run.stopped)
            break
    run.log("batch end: %d OK, %d failed%s" % (run.n_ok, run.index - run.n_ok,
                                               ", %d not run" % (len(jobs) - run.index) if run.stopped else ""))
    return run


# ----------------------------------------------------------------------------- window

class App:
    """Prep, Computing and Progress panels in one window.

    RayStation work runs in one background thread at a time (see background);
    it changes widgets only through post, which hands a call to the Tk thread.
    """

    def __init__(self, root):
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
        self.tk, self.ttk, self.filedialog, self.messagebox = tk, ttk, filedialog, messagebox
        self.root = root
        self.infos, self.selections = [], []
        self.busy = False
        self.controls = []  # disabled while a background job runs
        self.events = queue.Queue()
        self.stop_event = threading.Event()  # set by Stop; the Prep thread checks it between patients
        root.title("4DDD batch computation")
        root.protocol("WM_DELETE_WINDOW", self.close)
        prep = ttk.LabelFrame(root, text="Prep: choose case, 4DCT, plan and beam set per patient", padding=8)
        compute = ttk.LabelFrame(root, text="Computing", padding=8)
        progress = ttk.LabelFrame(root, text="Progress", padding=8)
        prep.grid(row=0, column=0, padx=8, pady=8, sticky="nsew")
        compute.grid(row=0, column=1, padx=8, pady=8, sticky="nsew")
        progress.grid(row=1, column=0, columnspan=2, padx=8, pady=8, sticky="nsew")
        self.build_prep(prep)
        self.build_compute(compute)
        self.build_progress(progress)
        self.poll_id = root.after(100, self.poll)

    # --- widgets
    def button(self, parent, text, command, busy_disabled=False):
        widget = self.ttk.Button(parent, text=text, command=command)
        if busy_disabled:
            self.controls.append(widget)
        return widget

    def browse_row(self, parent, row, label, var, command):
        self.ttk.Label(parent, text=label).grid(row=row, column=0, padx=4, pady=3, sticky="w")
        self.ttk.Entry(parent, textvariable=var, width=45).grid(row=row, column=1, padx=4, pady=3, sticky="we")
        self.button(parent, "Browse...", command).grid(row=row, column=2, padx=4, pady=3)

    def build_prep(self, frame):
        tk, ttk = self.tk, self.ttk
        self.ids_path = tk.StringVar()
        self.browse_row(frame, 0, "Patient list CSV:", self.ids_path, lambda: self.ask_file(self.ids_path))
        buttons = ttk.Frame(frame)
        buttons.grid(row=0, column=3, padx=4, pady=3)
        self.button(buttons, "Load patients", self.load_patients, True).grid(row=0, column=0)
        self.stop_button = self.button(buttons, "Stop", self.stop_prep)
        self.stop_button.grid(row=0, column=1, padx=(4, 0))
        self.stop_button.state(["disabled"])
        # one column per patient; the row headers stay fixed while the patient columns scroll
        table = ttk.Frame(frame)
        table.grid(row=1, column=0, columnspan=4, padx=4, pady=4, sticky="nsew")
        self.row_header = ttk.Frame(table)
        self.row_header.grid(row=0, column=0, sticky="nw")
        for r, field in enumerate(PREP_ROWS):
            ttk.Label(self.row_header, text=field).grid(row=r, column=0, padx=4, pady=2, sticky="nw")
        self.canvas = tk.Canvas(table, width=720, height=230, highlightthickness=0)
        self.canvas.grid(row=0, column=1, sticky="nsew")
        scroll = ttk.Scrollbar(table, orient="horizontal", command=self.canvas.xview)
        scroll.grid(row=1, column=1, sticky="we")
        self.canvas.configure(xscrollcommand=scroll.set)
        self.cells_frame = ttk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.cells_frame, anchor="nw")
        self.cells_frame.bind("<Configure>", lambda event: self.fit_table())
        self.cells = []
        self.search_old_db = tk.BooleanVar(value=True)
        old_db = ttk.Checkbutton(frame, text="Also search old (secondary) databases (IndexService)",
                                 variable=self.search_old_db)
        old_db.grid(row=2, column=0, columnspan=3, padx=4, pady=3, sticky="w")
        self.controls.append(old_db)
        self.by_name = tk.BooleanVar(value=True)
        by_name = ttk.Checkbutton(frame, text="Search by patient name (unchecked: by PatientID); "
                                              "name words match with or without leading zeros",
                                  variable=self.by_name)
        by_name.grid(row=3, column=0, columnspan=4, padx=4, pady=3, sticky="w")
        self.controls.append(by_name)
        self.button(frame, "Save completed CSV...", self.save_completed, True).grid(
            row=2, column=3, padx=4, pady=3, sticky="e")
        self.info_path = tk.StringVar()
        self.browse_row(frame, 4, "Plan info CSV:", self.info_path, lambda: self.ask_file(self.info_path))
        self.button(frame, "Load plan info", self.load_plan_info, True).grid(row=4, column=3, padx=4, pady=3,
                                                                             sticky="w")
        defaults = ttk.Frame(frame)
        defaults.grid(row=5, column=0, columnspan=4, padx=4, pady=3, sticky="w")
        self.plan_rule = tk.StringVar(value=DEFAULT_PLAN_NAME)
        self.default_machines = {tag: tk.StringVar(value=DEFAULT_MACHINES.get(tag, "")) for tag in RANGE_SHIFTERS}
        self.default_table = tk.StringVar(value=DEFAULT_CT_TABLE)
        self.default_boxes = {}  # drop-downs filled with the machines and CT systems of the loaded patients
        fields = [("Plan names (comma separated, first match):",
                   ttk.Entry(defaults, textvariable=self.plan_rule, width=28))]
        for tag, var in self.default_machines.items():
            self.default_boxes[tag] = ttk.Combobox(defaults, textvariable=var, width=10)
            fields.append(("%s machine:" % tag, self.default_boxes[tag]))
        self.default_boxes["CT"] = ttk.Combobox(defaults, textvariable=self.default_table, width=10)
        fields.append(("CT table:", self.default_boxes["CT"]))
        ttk.Label(defaults, text="Defaults for all patients, used when patients are loaded:").grid(
            row=0, column=0, columnspan=2 * len(fields), sticky="w")
        for c, (label, widget) in enumerate(fields):
            ttk.Label(defaults, text=label).grid(row=1, column=2 * c, padx=(0 if c == 0 else 8, 2), sticky="w")
            widget.grid(row=1, column=2 * c + 1, sticky="w")
            self.controls.append(widget)

    def build_compute(self, frame):
        tk, ttk = self.tk, self.ttk
        self.completed_path, self.out_dir = tk.StringVar(), tk.StringVar()
        self.period = tk.StringVar(value="4")
        self.start_phase, self.save = tk.StringVar(value="random"), tk.BooleanVar(value=True)
        self.browse_row(frame, 0, "Completed CSV:", self.completed_path, lambda: self.ask_file(self.completed_path))
        self.browse_row(frame, 1, "Target directory for dose:", self.out_dir, self.ask_dir)
        for row, (label, widget) in enumerate(
                [("New plan name:", ttk.Label(frame, text="<PlanName>-<YYMMDD> of the start day, "
                                                          "e.g. 1st-lung-261125")),
                 ("Resp. period [s]:", ttk.Entry(frame, textvariable=self.period)),
                 ("Starting phase:", ttk.OptionMenu(frame, self.start_phase, "random", *START_PHASES))], start=2):
            ttk.Label(frame, text=label).grid(row=row, column=0, padx=4, pady=3, sticky="w")
            widget.grid(row=row, column=1, padx=4, pady=3, sticky="w")
        ttk.Checkbutton(frame, text="Save each patient after computation", variable=self.save).grid(
            row=5, column=0, columnspan=3, padx=4, pady=3, sticky="w")
        buttons = ttk.Frame(frame)
        buttons.grid(row=6, column=0, columnspan=3, padx=4, pady=8, sticky="e")
        self.button(buttons, "Resume", self.resume, True).grid(row=0, column=0)
        self.button(buttons, "Start 4DDD", self.start, True).grid(row=0, column=1, padx=(4, 0))
        self.stop_batch_button = self.button(buttons, "Stop", self.stop_batch)
        self.stop_batch_button.grid(row=0, column=2, padx=(4, 0))
        self.stop_batch_button.state(["disabled"])
        # run log: the lines of 4DDD_batch_log.txt as they are written; selectable and copyable
        log = ttk.Frame(frame)
        log.grid(row=7, column=0, columnspan=3, padx=4, pady=(4, 0), sticky="nsew")
        frame.rowconfigure(7, weight=1)
        frame.columnconfigure(1, weight=1)
        log.rowconfigure(1, weight=1)
        log.columnconfigure(0, weight=1)
        self.log_title = tk.StringVar(value="Run log")
        ttk.Label(log, textvariable=self.log_title, wraplength=420).grid(row=0, column=0, sticky="w")
        self.button(log, "Copy log", self.copy_log).grid(row=0, column=1, columnspan=2, sticky="e")
        self.log_text = tk.Text(log, width=60, height=12, wrap="none", state="disabled", font="TkFixedFont")
        self.log_text.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.log_text.bind("<1>", lambda event: self.log_text.focus_set())  # so Ctrl+C copies a selection
        y_bar = ttk.Scrollbar(log, orient="vertical", command=self.log_text.yview)
        y_bar.grid(row=1, column=2, sticky="ns")
        x_bar = ttk.Scrollbar(log, orient="horizontal", command=self.log_text.xview)
        x_bar.grid(row=2, column=0, columnspan=2, sticky="we")
        self.log_text.configure(yscrollcommand=y_bar.set, xscrollcommand=x_bar.set)

    def build_progress(self, frame):
        tk, ttk = self.tk, self.ttk
        self.patient_text, self.stage_text = tk.StringVar(value="Idle."), tk.StringVar()
        self.time_text = tk.StringVar()
        ttk.Label(frame, textvariable=self.patient_text).grid(row=0, column=0, padx=4, sticky="w")
        self.patient_bar = ttk.Progressbar(frame, length=900, maximum=100)
        self.patient_bar.grid(row=1, column=0, padx=4, pady=2, sticky="we")
        ttk.Label(frame, textvariable=self.stage_text).grid(row=2, column=0, padx=4, sticky="w")
        self.stage_bar = ttk.Progressbar(frame, length=900, maximum=100)
        self.stage_bar.grid(row=3, column=0, padx=4, pady=2, sticky="we")
        ttk.Label(frame, textvariable=self.time_text).grid(row=4, column=0, padx=4, sticky="w")

    # --- helpers
    def ask_file(self, var):
        path = self.filedialog.askopenfilename(parent=self.root, title="Select CSV",
                                               filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
        if path:
            var.set(path)

    def ask_dir(self):
        path = self.filedialog.askdirectory(parent=self.root, title="Select target directory for dose")
        if path:
            self.out_dir.set(path)

    def show(self, patient_text, stage_text, patient_pct, stage_pct, time_text=""):
        self.patient_text.set(patient_text)
        self.stage_text.set(stage_text)
        self.patient_bar["value"] = patient_pct
        self.stage_bar["value"] = stage_pct
        self.time_text.set(time_text)

    def append_log(self, line):
        """Add a run log line; keep the view at the end unless the user scrolled up."""
        at_end = self.log_text.yview()[1] >= 1.0
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.configure(state="disabled")
        if at_end:
            self.log_text.see("end")

    def copy_log(self):
        """Selected log text to the clipboard, or the whole log when nothing is selected."""
        ranges = self.log_text.tag_ranges("sel")
        text = self.log_text.get(*ranges) if ranges else self.log_text.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def close(self):
        if self.busy:
            self.messagebox.showwarning("4DDD batch", "Wait until the current RayStation job finishes.",
                                        parent=self.root)
            return
        self.root.after_cancel(self.poll_id)
        self.root.destroy()

    # --- background thread
    def post(self, func, *args):
        """Run func(*args) on the Tk thread (callable from the background thread)."""
        self.events.put((func, args))

    def poll(self):
        self.poll_id = self.root.after(100, self.poll)  # first, so a failing call does not stop polling
        while True:
            try:
                func, args = self.events.get_nowait()
            except queue.Empty:
                break
            func(*args)

    def background(self, title, func, args, then, stop_button=None):
        """Run func(*args) in a background thread, then then(result) on the Tk thread.

        One job at a time: the controls in self.controls stay disabled until it ends.
        stop_button (Prep's or Computing's Stop) is enabled; it sets self.stop_event for func to check.
        An unexpected error is printed with its traceback and shown in a dialog.
        """
        self.busy = True
        for widget in self.controls:
            widget.state(["disabled"])
        if stop_button is not None:
            stop_button.state(["!disabled"])

        def work():
            try:
                result, error = func(*args), None
            except Exception as exc:
                result, error = None, exc
                print(traceback.format_exc(), file=sys.stderr)
            self.post(self.finished, title, then, result, error)

        threading.Thread(target=work, name="4DDD " + title, daemon=True).start()

    def finished(self, title, then, result, error):
        self.busy = False
        for widget in self.controls:
            widget.state(["!disabled"])
        self.stop_button.state(["disabled"])
        self.stop_batch_button.state(["disabled"])
        if error is not None:
            self.show("%s stopped by an error." % title, str(error), 0, 0)
            self.messagebox.showerror("4DDD batch", "%s stopped: %s" % (title, error), parent=self.root)
        else:
            then(result)

    # --- prep
    def fit_table(self):
        """Scroll region to the patient columns; header rows to the height of the cell rows."""
        self.canvas.configure(scrollregion=self.canvas.bbox("all"),
                              height=max(self.cells_frame.winfo_reqheight(), 1))
        if self.cells:
            for r in range(len(PREP_ROWS)):
                self.row_header.rowconfigure(r, minsize=self.cells_frame.grid_bbox(0, r)[3])

    def add_column(self, k):
        cells = {}
        for r, field in enumerate(PREP_ROWS):
            var = self.tk.StringVar()
            if field in CHOICE_COLUMNS:
                widget = self.ttk.Combobox(self.cells_frame, textvariable=var, state="readonly", width=18)
                widget.bind("<<ComboboxSelected>>", lambda event, k=k, f=field: self.choose(k, f))
            else:
                widget = self.ttk.Label(self.cells_frame, textvariable=var, wraplength=140, justify="left")
            widget.grid(row=r, column=k, padx=4, pady=2, sticky="nwe")
            cells[field] = (var, widget)
        self.cells.append(cells)
        self.refresh_column(k)

    def refresh_column(self, k):
        info, selection = self.infos[k], self.selections[k]
        options = selection_options(info, selection)
        row = dict(completed_row(info, selection), SearchKey=info["SearchKey"],
                   PatientName=info["PatientName"].replace("^", " "), Database=info["Database"],
                   Machine=machine_text(chosen(info, selection)[2]), PhaseCT=ct_text(info, selection))
        problem = selection_problem(info, selection)
        warning = "" if problem else selection_warning(info, selection)
        for field, (var, widget) in self.cells[k].items():
            if field in CHOICE_COLUMNS:
                widget["values"] = options[field]
                var.set(selection[field])
            elif field == "Status":
                var.set(problem or ("WARNING: " + warning if warning else "OK"))
                widget.configure(foreground="red" if problem else "dark orange" if warning else "dark green")
            else:
                var.set(row[field].replace(";", "; "))

    def load_patients(self):
        """Search every cell in the background, ask about old-database patients, then load them."""
        try:
            keys = read_patient_ids(self.ids_path.get())
        except (OSError, ValueError) as error:
            self.messagebox.showerror("4DDD prep", str(error), parent=self.root)
            return
        self.clear_columns()
        self.stop_event.clear()
        self.background("Prep search", self.search_patients, (keys, self.search_old_db.get(), self.by_name.get()),
                        self.ask_upgrade, stop_button=self.stop_button)

    def clear_columns(self):
        """Remove the patient columns and take the common defaults (plan name, machine per type, CT table)
        for the patients loaded next."""
        for child in self.cells_frame.winfo_children():
            child.destroy()
        self.infos, self.selections, self.cells = [], [], []
        self.common = {"plan": self.plan_rule.get().strip(), "ct_table": self.default_table.get().strip(),
                       "machines": {tag: var.get().strip() for tag, var in self.default_machines.items()}}

    def load_plan_info(self):
        """Fill Prep from a plan info CSV (write_plan_info) instead of reading every patient in RayStation."""
        try:
            infos = read_plan_info(self.info_path.get())
        except (OSError, ValueError) as error:
            self.messagebox.showerror("4DDD prep", str(error), parent=self.root)
            return
        self.clear_columns()
        for info in infos:
            self.add_patient(info)
        self.prep_done(len(infos), from_file=True)

    def stop_prep(self):
        """Stop the Prep search or load after the current patient (a RayStation call cannot be interrupted)."""
        self.stop_event.set()
        self.stop_button.state(["disabled"])
        self.stage_text.set("Stopping after the current patient...")

    def search_patients(self, keys, search_old_db, by_name):
        """Background: IndexService problem ('' when fine or not asked) and, per cell,
        (key, PatientInfo or None, found only in an old database, error)."""
        problem = ""
        if search_old_db:
            self.post(self.show, "Prep: checking the IndexService connection", "", 0, 0)
            problem = index_service_problem(get_current("PatientDB"))
            if problem:
                print("4DDD prep: " + problem, file=sys.stderr)
        found = []
        for k, key in enumerate(keys):
            if self.stop_event.is_set():
                break
            self.post(self.show, "Prep: searching %d / %d:  %s" % (k + 1, len(keys), key),
                      "Searching the primary%s database" % (" and old" if search_old_db else ""),
                      50.0 * k / len(keys), 0)
            try:
                found.append((key,) + find_patient_info(key, search_old_db, by_name) + ("",))
            except Exception as error:
                found.append((key, None, False, "ERROR: %s" % error))
        return problem, found

    def ask_upgrade(self, result):
        problem, found = result
        if self.stop_event.is_set():
            self.show("Prep stopped while searching: %d patients searched, none loaded" % len(found), "", 0, 0)
            return
        if problem:
            self.messagebox.showwarning("4DDD prep", "Old databases may not have been searched.\n\n" + problem,
                                        parent=self.root)
        old = [key for key, _, in_old_db, _ in found if in_old_db]
        upgrade = bool(old) and self.messagebox.askyesno(
            "4DDD prep", "%d patients were found only in an old (secondary) database:\n%s\n\n"
            "Loading them upgrades them to the primary database (RayStation AllowPatientUpgrade) "
            "and saves them there. Upgrade and load them?" % (len(old), "\n".join(old[:20])), parent=self.root)
        self.background("Prep load", self.describe_found, (found, upgrade, self.common["machines"]), self.prep_done,
                        stop_button=self.stop_button)

    def describe_found(self, found, upgrade, defaults):
        """Background: load each found patient and post its Prep column as soon as it is read.
        Returns the number of columns posted (fewer than found when stopped)."""
        commission_times = {}  # machine_problem's cache for this load
        for k, (key, patient_info, in_old_db, error) in enumerate(found):
            if self.stop_event.is_set():
                return k
            self.post(self.show, "Prep: loading %d / %d:  %s" % (k + 1, len(found), key),
                      "Upgrading from the old database and reading" if in_old_db and upgrade else
                      "Reading cases, plans, beam sets and 4DCT groups", 50.0 + 50.0 * k / len(found), 0)
            if patient_info is None:
                info = unavailable_info(key, error)
            elif in_old_db and not upgrade:
                info = unavailable_info(key, "in an old database; not upgraded", "old")
            else:
                try:
                    info = describe_patient(key, open_patient(patient_info, in_old_db), commission_times, defaults)
                    info["Database"] = "old, upgraded" if in_old_db else "primary"
                except Exception as error:
                    print("4DDD prep: loading %r failed\n%s" % (key, traceback.format_exc()), file=sys.stderr)
                    info = unavailable_info(key, "ERROR: %s" % error, "old" if in_old_db else "")
            self.post(self.add_patient, info)
        return len(found)

    def add_patient(self, info):
        info["common"] = self.common
        self.infos.append(info)
        self.selections.append(complete_selection(info, {}))
        self.add_column(len(self.infos) - 1)

    def prep_done(self, n_patients, from_file=False):
        """Status of the loaded patients; after a RayStation read, the plan info CSV next to the patient list
        (<list>_plan_info.csv), which "Load plan info" reads later without RayStation."""
        ready = [(i, s) for i, s in zip(self.infos, self.selections) if not selection_problem(i, s)]
        warned = ["%s: %s" % (i["SearchKey"], selection_warning(i, s)) for i, s in ready if selection_warning(i, s)]
        stopped = "stopped, " if self.stop_event.is_set() and not from_file else ""
        saved = ""
        if self.infos and not from_file:
            path = os.path.splitext(self.ids_path.get())[0] + PLAN_INFO_SUFFIX
            try:
                write_plan_info(path, self.infos)
                self.info_path.set(path)
                saved = "; plan info saved to " + path
            except OSError as error:
                saved = "; plan info NOT saved: %s" % error
        machines = sorted({m for i in self.infos for m in i["machines"]})
        for tag, box in self.default_boxes.items():
            box["values"] = sorted({s for i in self.infos for s in i["ct_systems"]}) if tag == "CT" \
                else [m for m in machines if machine_tag(m) == tag]
        self.show("Prep: %s%d patients loaded%s, %d ready (%d with a warning)%s"
                  % (stopped, n_patients, " from the plan info CSV" if from_file else "", len(ready), len(warned),
                     saved), "", 100, 0)
        names = plan_names(self.common["plan"])
        unmatched = [i["SearchKey"] for i, s in zip(self.infos, self.selections)
                     if names and not i["error"] and not s["PlanName"]]
        if unmatched:
            self.messagebox.showwarning(
                "4DDD prep", "%d patients have no plan named %s; choose their plan by hand or add its name to the "
                "plan names:\n\n%s" % (len(unmatched), " or ".join(names), "\n".join(unmatched[:20])),
                parent=self.root)
        if warned:
            self.messagebox.showwarning(
                "4DDD prep", "%d ready patients have warnings (for example no ASSOCIATION_RULES link between plan and "
                "4DCT group, so the group shown was chosen without a rule); check them before saving:\n\n%s"
                % (len(warned), "\n".join(warned[:20])), parent=self.root)

    def choose(self, k, field):
        self.selections[k] = apply_choice(self.infos[k], self.selections[k], field, self.cells[k][field][0].get())
        self.refresh_column(k)

    def save_completed(self):
        ready = [k for k, (i, s) in enumerate(zip(self.infos, self.selections)) if not selection_problem(i, s)]
        if not ready:
            self.messagebox.showerror("4DDD prep", "No patient is ready. Load patients and fix their choices.",
                                      parent=self.root)
            return
        left_out = [self.infos[k]["SearchKey"] for k in range(len(self.infos)) if k not in ready]
        found = [self.infos[k]["PatientID"] for k in ready]
        repeated = sorted({pid for pid in found if found.count(pid) > 1})
        if repeated:
            self.messagebox.showerror("4DDD prep", "These patients are listed more than once (by ID and name?): %s"
                                      % ", ".join(repeated), parent=self.root)
            return
        if left_out and not self.messagebox.askyesno(
                "4DDD prep", "%d patients are not ready and will be left out:\n%s\n\nSave the other %d?"
                % (len(left_out), "\n".join(left_out[:20]), len(ready)), parent=self.root):
            return
        path = self.filedialog.asksaveasfilename(parent=self.root, title="Save completed CSV",
                                                 defaultextension=".csv", initialfile="4DDD_completed.csv",
                                                 filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        write_completed_csv(path, [completed_row(self.infos[k], self.selections[k]) for k in ready])
        self.completed_path.set(path)
        self.messagebox.showinfo("4DDD prep", "Saved %d patients to\n%s" % (len(ready), path), parent=self.root)

    # --- computing
    def start(self):
        try:
            options = {"Period": parse_period(self.period.get()), "StartPhase": self.start_phase.get()}
            if not os.path.isfile(self.completed_path.get()):
                raise ValueError("Select the completed CSV file")
            if not self.out_dir.get():
                raise ValueError("Select the target directory for dose")
            today = datetime.date.today()
            jobs = [dict(options, NewPlanName=dated_plan_name(row["PlanName"], today), **row)
                    for row in read_completed_csv(self.completed_path.get())]
            os.makedirs(self.out_dir.get(), exist_ok=True)
        except (OSError, ValueError) as error:
            self.messagebox.showerror("4DDD batch", str(error), parent=self.root)
            return
        status_path = os.path.join(self.out_dir.get(), STATUS_CSV)
        overwrite = ("\n\n%s exists from an earlier batch: Start replaces it (Resume continues that batch)."
                     % STATUS_CSV) if os.path.exists(status_path) else ""
        if not self.messagebox.askokcancel("4DDD batch", "Compute 4DDD for %d patients serially?\n\n%s%s"
                                           % (len(jobs), "\n".join("%s: %s -> %s" % (j["PatientID"], j["PlanName"],
                                                                                    j["NewPlanName"])
                                                                   for j in jobs[:20]), overwrite),
                                           parent=self.root):
            return
        self.run_jobs(jobs, None)

    def resume(self):
        """Continue the batch of STATUS_CSV in the target directory: its rows not OK or FAILED, with their own new plan
        name, period and starting phase (the boxes above are not used); Save each patient is taken from the box."""
        path = os.path.join(self.out_dir.get(), STATUS_CSV)
        try:
            if not self.out_dir.get() or not os.path.isfile(path):
                raise ValueError("Select the target directory of the batch to resume: it holds %s" % STATUS_CSV)
            rows, jobs = read_status(path)
            if not jobs:
                raise ValueError("Every patient of %s is OK or FAILED: nothing to resume. To run a FAILED patient "
                                 "again, clear its Status in the file." % path)
        except (OSError, ValueError) as error:
            self.messagebox.showerror("4DDD batch", str(error), parent=self.root)
            return
        counts = {}
        for row in rows:
            counts[row["Status"] or "pending"] = counts.get(row["Status"] or "pending", 0) + 1
        if not self.messagebox.askokcancel(
                "4DDD batch", "Resume the batch of\n%s\n\n%s\n\nRun %d patients (not OK or FAILED), with the new "
                "plan name, period and starting phase of the file?\n\n%s"
                % (path, ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items())), len(jobs),
                   "\n".join("%s: %s (%s)" % (j["PatientID"], j["NewPlanName"], j["Status"] or "pending")
                             for j in jobs[:20])), parent=self.root):
            return
        self.run_jobs(jobs, rows)

    def run_jobs(self, jobs, status):
        listener = lambda run: self.post(self.show_run, copy.copy(run))
        on_log = lambda line: self.post(self.append_log, line)
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.log_title.set("Run log (also in %s)" % os.path.join(self.out_dir.get(), "4DDD_batch_log.txt"))
        self.stop_event.clear()
        self.background("4DDD batch", run_batch, (jobs, self.out_dir.get(), self.save.get(), listener, on_log,
                                                  self.stop_event, status),
                        self.batch_done, stop_button=self.stop_batch_button)

    def stop_batch(self):
        """Stop the batch before its next stage or stage step (the RayStation call running now ends first)."""
        self.stop_event.set()
        self.stop_batch_button.state(["disabled"])
        self.stage_text.set("Stopping before the next stage or step ...")

    def batch_done(self, run):
        self.show_run(run)
        by_user = run.stopped.startswith("stopped by the user")
        show = self.messagebox.showinfo if by_user or not run.stopped else self.messagebox.showerror
        show("4DDD batch", "4DDD finished: %d OK, %d failed%s.\n\nReport: %s\nSummary: %s%s"
             % (run.n_ok, run.index - run.n_ok, ", %d not run" % (run.n_patients - run.index) if run.stopped else "",
                run.report_path, run.summary_path, "\n\nStopped: " + run.stopped if run.stopped else ""),
             parent=self.root)

    def show_run(self, run):
        """Progress panel from a snapshot of the Run (copied in the background thread)."""
        n = run.n_patients
        elapsed = int(time.time() - run.t0)
        time_text = "Elapsed %d:%02d:%02d    OK %d, failed %d" % (
            elapsed // 3600, elapsed // 60 % 60, elapsed % 60, run.n_ok, run.index - run.n_ok)
        if run.stage_no:
            self.show("Patient %d / %d:  %s" % (run.index + 1, n, run.patient_id),
                      "Stage %d / %d:  %s%s" % (run.stage_no, run.n_stages, run.stage_name,
                                                "  -  " + run.detail if run.detail else ""),
                      100.0 * (run.index + (run.stage_no - 1) / run.n_stages) / n,
                      100.0 * (run.stage_no - 1) / run.n_stages, time_text)
        else:
            self.show("Patients done: %d / %d" % (run.index, n), "", 100.0 * run.index / n, 0, time_text)


def main():
    import tkinter as tk
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
