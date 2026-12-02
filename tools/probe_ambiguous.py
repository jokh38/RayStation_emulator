"""Answer the RayStation questions the offline emulator still guesses at. READ ONLY: it changes nothing.

The emulator (src/rs_emulator) now follows what RayStation showed in 2026-11 (layer weight chaining,
refusal messages, writable members, prescriptions, the CT copy). For these it still guesses:

  Q1  the exception for a missing member, and what hasattr returns (KeyError seen for reads; RaySearch's
      sg5_copy_optimization_functions.py relies on hasattr(DoseFunctionParameters, "FunctionType") being False
      for a dose fall-off)
  Q2  the prescription list name (PrescriptionDoseReferences or DosePrescriptions), what OnStructure is for
      ROI and POI prescriptions, and a POI prescription's PrescriptionType
  Q3  every member RayStation lists for each kind of optimization function and its DoseFunctionParameters
      (where beam restriction, RBE or physical dose and beam set or total dose are kept)
  Q4  OptimizationParameters.RobustnessParameters members
  Q5  the frame of reference of each 4DCT phase against the planning CT, their rigid transform, and their CT
      imaging systems (the batch assumes the phases share the planning CT's frame of reference)
  Q6  the raw types and text of GetCtImagingSystemsNameAndCommissionTime, GetImagingSystemsNames,
      CommissioningTime and CommissionTime
  Q7  MachineFeasibilityTest's return for every commissioned ion machine on this beam set
  Q8  GetIsocenterData's return
  Q9  the site's DICOM anonymization settings (GetSiteSettings().DicomSettings)

Open a patient whose plan has a prescription, optimization functions (a dose fall-off among them if
possible) and a 4DCT group; select that plan. Run this from RayStation. The report is printed and saved as
probe_ambiguous_<date>_<time>.txt in OUTPUT_DIRECTORY (empty = folder popup). It holds no patient names or
IDs and shows frame-of-reference UIDs only as labels (A, B, ...). Set PROBE_AMBIGUOUS_VERBOSE=1 to print
progress.
"""
import datetime
import operator
import os
import re
import sys

GROUP_NAME = ""  # the 4DCT examination group; empty = every group
OUTPUT_DIRECTORY = ""  # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
MAX_TEXT = 400
VERBOSE = os.environ.get("PROBE_AMBIGUOUS_VERBOSE") == "1"
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
COMPOSITE_LINE = re.compile(r"^ \|    (\w+) -> ScriptObject\s*$")
MISSING = "NoSuchMember_probe"


def log(message):
    if VERBOSE:
        print("[probe_ambiguous] " + message)


def attempt(call):
    """call(), or the error it raised as text."""
    try:
        return call()
    except Exception as error:
        return "<%s: %s>" % (type(error).__name__, str(error).replace("\r", " ").replace("\n", " ")[:MAX_TEXT])


def read(obj, name):
    return attempt(lambda: getattr(obj, name))


def raw(value):
    """Python type and repr of a value, shortened."""
    return "%s %s" % (type(value).__name__, repr(value)[:MAX_TEXT])


def text(value):
    """Short text of a value: numbers to 6 digits, lists as their length and first items."""
    if isinstance(value, float):
        return "%.6g" % value
    if isinstance(value, (bool, int, str)) or value is None:
        return str(value)[:MAX_TEXT]
    try:
        items = list(value)
    except Exception:
        items = None
    if items is not None:
        return "list[%d] %s" % (len(items), ", ".join(text(v) for v in items[:3]) + (" ..." if len(items) > 3 else ""))
    return raw(value)


def help_names(obj, pattern=PROPERTY_LINE):
    lines = (attempt(lambda: obj.__doc__) or "")
    lines = lines.replace("\r", "").split("\n") if isinstance(lines, str) else []
    return [m.group(1) for m in map(pattern.match, lines) if m]


def doc_head(obj):
    """The first non-empty line of an object's help: often its RayStation type."""
    doc = attempt(lambda: obj.__doc__)
    lines = [line.strip() for line in doc.replace("\r", "").split("\n")
             if line.strip().strip("-")] if isinstance(doc, str) else []  # RayStation's help starts with a rule
    return lines[0][:120] if lines else "(no help)"


def dump(title, obj, skip=()):
    """Every help-listed value member of obj with its value, then its composite members by name."""
    rows = ["-- %s [%s]" % (title, doc_head(obj))]
    rows += ["   %-40s %s" % (name, text(read(obj, name))) for name in help_names(obj) if name not in skip]
    composites = help_names(obj, COMPOSITE_LINE)
    if composites:
        rows.append("   composites: " + ", ".join(composites))
    return rows


def section(title, build):
    """A report section; an error inside it is reported and the next section still runs."""
    log(title)
    out = ["", "=" * 8 + " " + title]
    try:
        out += build()
    except Exception as error:
        out.append("SECTION FAILED: %s: %s" % (type(error).__name__, error))
    return out


def q1_missing_member(beam_set, functions):
    out = ["getattr(BeamSet, missing):    " + read(beam_set, MISSING),
           "hasattr(BeamSet, missing):    " + text(attempt(lambda: hasattr(beam_set, MISSING))),
           "getattr(BeamSet, missing, 0): " + text(attempt(lambda: getattr(beam_set, MISSING, 0)))]
    for kind, function in functions:
        parameters = read(function, "DoseFunctionParameters")
        out.append("%-24s hasattr(DoseFunctionParameters, 'FunctionType'): %s; read: %s" % (
            kind, text(attempt(lambda parameters=parameters: hasattr(parameters, "FunctionType"))), text(read(parameters, "FunctionType"))))
    return out


def q2_prescription(beam_set):
    prescription = beam_set.Prescription
    out = dump("BeamSet.Prescription", prescription)
    for name in ("PrescriptionDoseReferences", "DosePrescriptions"):
        out.append("Prescription.%s: %s" % (name, text(read(prescription, name))))
    references = read(prescription, "PrescriptionDoseReferences")
    if isinstance(references, str):
        references = read(prescription, "DosePrescriptions")
    primary = read(prescription, "PrimaryPrescriptionDoseReference")
    for k, reference in enumerate(references if not isinstance(references, str) else []):
        structure = read(reference, "OnStructure")
        out += dump("reference %d (primary: %s)" % (k + 1, text(attempt(lambda reference=reference: reference == primary))), reference)
        out += dump("reference %d OnStructure" % (k + 1), structure)
        out.append("   OnStructure: OrganData %s, Point %s" % (
            "readable" if not str(read(structure, "OrganData")).startswith("<") else read(structure, "OrganData"),
            "readable" if not str(read(structure, "Point")).startswith("<") else read(structure, "Point")))
    return out


def functions_of(plan_optimization):
    objective = plan_optimization.Objective
    found = [("objective", f) for f in (objective.ConstituentFunctions if objective is not None else [])]
    return found + [("constraint", f) for f in plan_optimization.Constraints]


def function_kind(function):
    parameters = read(function, "DoseFunctionParameters")
    kind = read(parameters, "FunctionType")
    return kind if not str(kind).startswith("<") else doc_head(parameters)


def q3_functions(functions):
    out, seen = [], set()
    for role, function in functions:
        kind = function_kind(function)
        if (role, kind) in seen:
            continue
        seen.add((role, kind))
        out += dump("%s %s: function" % (role, kind), function)
        for name in help_names(function, COMPOSITE_LINE):
            out += dump("%s %s: function.%s" % (role, kind, name), read(function, name))
    return out or ["(the plan has no optimization functions)"]


def q4_robustness(plan_optimization):
    parameters = plan_optimization.OptimizationParameters
    robustness = read(parameters, "RobustnessParameters")
    out = dump("OptimizationParameters", parameters) + dump("RobustnessParameters", robustness)
    for name in help_names(robustness, COMPOSITE_LINE):
        out += dump("RobustnessParameters." + name, read(robustness, name))
    return out


def q5_four_dct(case, planning, beam_set):
    labels = {}

    def frame(exam):
        uid = read(read(exam, "EquipmentInfo"), "FrameOfReference")
        return labels.setdefault(uid, chr(ord("A") + len(labels))) if not str(uid).startswith("<") else uid

    def system(exam):
        reference = read(read(exam, "EquipmentInfo"), "ImagingSystemReference")
        return "%s / %s" % (text(read(reference, "SystemName")), raw(read(reference, "CommissioningTime")))

    out = ["planning CT %s: FoR %s, imaging system %s, BeamSet FoR %s" % (
        planning.Name, frame(planning), system(planning), labels.get(read(beam_set, "FrameOfReference"), "other"))]
    for group in case.ExaminationGroups:
        if GROUP_NAME and group.Name != GROUP_NAME:
            continue
        out.append("group %s (Type %s)" % (group.Name, text(read(group, "Type"))))
        for item in group.Items:
            exam = item.Examination
            transform = attempt(lambda exam=exam: case.GetTransformForExaminations(FromExamination=exam.Name,
                                                                         ToExamination=planning.Name))
            out.append("   %-24s FoR %s, to planning CT: %s, imaging system %s" % (
                exam.Name, frame(exam), text(transform), system(exam)))
    registrations = read(case, "Registrations")
    out.append("Case.Registrations: %s" % text(registrations))
    for k, registration in enumerate(registrations if not isinstance(registrations, str) else []):
        out.append("   %d: from FoR %s to FoR %s" % (
            k + 1, text(labels.get(read(registration, "FromFrameOfReference"), "other")),
            text(labels.get(read(registration, "ToFrameOfReference"), "other"))))
    return out


def q6_formats(patient, machine_db, beam_set, planning):
    systems = attempt(lambda: machine_db.GetCtImagingSystemsNameAndCommissionTime())
    first = attempt(lambda: next(iter(systems)))
    machine = beam_set.MachineReference.MachineName
    return ["GetCtImagingSystemsNameAndCommissionTime(): " + raw(systems),
            "   first item: %s; its value: %s" % (raw(first), raw(attempt(lambda: operator.getitem(systems, first)))),
            "Patient.GetImagingSystemsNames(): " + raw(attempt(lambda: patient.GetImagingSystemsNames())),
            "ImagingSystemReference.CommissioningTime: " + raw(
                read(read(planning.EquipmentInfo, "ImagingSystemReference"), "CommissioningTime")),
            "MachineReference.CommissioningTime: " + raw(read(beam_set.MachineReference, "CommissioningTime")),
            "GetTreatmentMachine(%s).CommissionTime: %s" % (machine, raw(
                read(attempt(lambda: machine_db.GetTreatmentMachine(machineName=machine, lockMode=None)),
                     "CommissionTime")))]


def q7_feasibility(machine_db, beam_set):
    names = sorted(str(info["Name"]) for info in
                   machine_db.QueryCommissionedMachineInfo(Filter={"IsIonMachine": True}))
    return ["%-12s %s" % (name, raw(attempt(lambda name=name: beam_set.MachineFeasibilityTest(TreatmentMachineName=name))))
            for name in names]


def q8_isocenter(beam_set):
    beam = beam_set.Beams[0]
    data = attempt(lambda: beam_set.GetIsocenterData(Name=beam.Isocenter.Annotation.Name))
    return ["GetIsocenterData: " + raw(data)]


def q9_site_settings(clinic_db):
    dicom = clinic_db.GetSiteSettings().DicomSettings
    return dump("DicomSettings", dicom) + [
        "DefaultAnonymizationOptions: " + raw(read(dicom, "DefaultAnonymizationOptions"))]


def report():
    from connect import get_current  # RayStation only
    patient, case, plan, beam_set = (get_current(k) for k in ("Patient", "Case", "Plan", "BeamSet"))
    machine_db, clinic_db = get_current("MachineDB"), get_current("ClinicDB")
    planning = beam_set.GetPlanningExamination()
    plan_optimization = next((po for po in plan.PlanOptimizations
                              if any(b.DicomPlanLabel == beam_set.DicomPlanLabel for b in po.OptimizedBeamSets)),
                             None)
    functions = functions_of(plan_optimization) if plan_optimization is not None else []
    kinds = {}
    for _, function in functions:
        kinds.setdefault(function_kind(function), function)
    out = ["Ambiguity probe %s, Python %s, beam set %s on %s" % (
        datetime.datetime.now().isoformat(timespec="seconds"), sys.version.split()[0], beam_set.DicomPlanLabel,
        beam_set.MachineReference.MachineName)]
    out += section("Q1 missing member", lambda: q1_missing_member(beam_set, list(kinds.items())))
    out += section("Q2 prescription", lambda: q2_prescription(beam_set))
    out += section("Q3 optimization functions", lambda: q3_functions(functions))
    out += section("Q4 robustness", lambda: q4_robustness(plan_optimization))
    out += section("Q5 4DCT frames of reference", lambda: q5_four_dct(case, planning, beam_set))
    out += section("Q6 raw formats", lambda: q6_formats(patient, machine_db, beam_set, planning))
    out += section("Q7 MachineFeasibilityTest", lambda: q7_feasibility(machine_db, beam_set))
    out += section("Q8 GetIsocenterData", lambda: q8_isocenter(beam_set))
    out += section("Q9 DICOM site settings", lambda: q9_site_settings(clinic_db))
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
        return filedialog.askdirectory(parent=root, title="Folder for the ambiguity probe", mustexist=True)
    finally:
        root.destroy()


def main():
    folder = output_directory()
    if not folder:
        return
    text_report = report()
    print(text_report)
    path = os.path.join(folder, "probe_ambiguous_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text_report + "\n")
    print("Saved %s" % path, file=sys.stderr)


if __name__ == "__main__":
    main()
