"""Gather what the 4DDD batch's 2026-11-25 failures leave open. READ ONLY: it changes nothing.

The run on RayStation 2023B (14.0.0.3338) failed in three ways (scripts/4DDD_batch_log.txt):
  - CreatePBSIonBeam(RangeShifter="303eeb63-...") on G2: "The range shifter ... does not exist for the current
    treatment machine". The help calls the argument the range shifter's NAME; the batch passes the ID that
    corpus/RS_scripts_ex/CHART_QA_2026.py compares with Beam.RangeShifterId. Is it the name, or did the ID change?
  - "Changes must be saved before export" (fixed in the batch: save, then export).
  - RayStation crashed while LoadPatient switched patients: its viewer read Snouts of an invalid
    IonTreatmentMachine (Beam.MlcIsocenterToTrayDistance -> GetSnout).

Questions:
  R1  the commissioned ion machines as QueryCommissionedMachineInfo returns them
  R2  per machine (GetTreatmentMachine): every member its help lists, the help lines about range shifters,
      snouts, spot tunes, collimators and energies (methods too), and each item of its range shifter, snout
      and spot tune lists with all of its members
  R3  the selected beam set: its machine reference and, per beam, the range shifter, snout, spot tune,
      collimator angle and energy range it uses, and every beam member about them
  R4  for each beam value (RangeShifterId, SnoutId, SpotTuneId), which machines' lists hold it and under which
      member (e.g. G2 range shifter Name "Big" or Id "303eeb63-...")
  R5  CreatePBSIonBeam's help in this RayStation (what RangeShifter, SnoutId and SpotTuneId take)
  R6  Patient members about saving or modification (is there a way to see unsaved changes?)
  R7  the script environment: Python, connect module path (it names the RayStation version)
  R8  every beam set of the open case: delivery technique, MachineReference (Prep stopped on one that is None:
      "'NoneType' object has no attribute 'MachineName'"), the first beam's MachineReference, and whether its
      layers have spots (wobbling layers have none)
  R9  every structure registration of the case: Name, FromExamination and ToExamination names (the batch reuses
      a 4DD_HDR group only when <group>N connects the planning CT with phase N; MapDose refused one of an
      earlier run on 2026-11-25: "The examination of the dose distribution does not match ...")
  R10 every evaluation dose of the case per examination: Name (the batch exports again a run whose summed dose
      named <new plan> is saved) and the registration of a mapped dose (ByStructureRegistration)
  R11 when the selected plan is a 4DDD phase plan <new plan>_<phase CT>: per beam its BeamMU and weight sum
      against <new plan>, and the spot MU (BeamMU x weight) of each kept spot against the same spot (energy and
      position) of <new plan>. RemoveEnergyLayer "re-normalizes spot weights for all energy layers in the beam"
      (help) while RemoveSpots does not: a ratio of 1 means RayStation kept each spot's MU; another ratio means
      the phase doses are scaled. Select a saved phase plan (e.g. 1st-Lung-261125_30) before running.

Open a patient whose plan is on a deprecated machine and has beams with a range shifter (e.g. one that failed
with the range shifter error); select that beam set. Run this from RayStation. The report is printed and saved
as probe_batch_failures_<date>_<time>.txt in OUTPUT_DIRECTORY (empty = folder popup). It holds no patient
names or IDs. Set PROBE_BATCH_VERBOSE=1 to print progress. One file, as RayStation runs scripts: the helpers
repeat tools/probe_ambiguous.py's.
"""
import datetime
import os
import re
import sys

MACHINES = []  # machines to read; empty = every commissioned ion machine
OUTPUT_DIRECTORY = ""  # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
MAX_TEXT = 400
MAX_ITEMS = 20
VERBOSE = os.environ.get("PROBE_BATCH_VERBOSE") == "1"
PROPERTY_LINE = re.compile(r"^ \|    (\w+) \((get|set|get/set)\)\s*$")
COMPOSITE_LINE = re.compile(r"^ \|    (\w+) -> ScriptObject\s*$")
TOPICS = re.compile(r"RangeShifter|Snout|SpotTune|Tune|Collimator|Energ|Aperture", re.IGNORECASE)
LISTS = {"range shifter": re.compile(r"RangeShifter", re.IGNORECASE), "snout": re.compile(r"Snout", re.IGNORECASE),
         "spot tune": re.compile(r"Tune", re.IGNORECASE)}
# read even when the help lists them in another format (the crash trace names IonTreatmentMachine.Snouts)
CANDIDATES = ["RangeShifters", "Snouts", "SpotTunes"]


def log(message):
    if VERBOSE:
        print("[probe_batch_failures] " + message)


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


def raw(value):
    """Python type and repr of a value, shortened."""
    return "%s %s" % (type(value).__name__, repr(value)[:MAX_TEXT])


def items_of(value):
    """The items of a list-like value, else None (a string is not a list)."""
    if isinstance(value, (str, bytes)) or value is None:
        return None
    try:
        return list(value)
    except Exception:
        return None


def text(value):
    """Short text of a value: numbers to 6 digits, lists as their length and first items."""
    if isinstance(value, float):
        return "%.6g" % value
    if isinstance(value, (bool, int, str)) or value is None:
        return str(value)[:MAX_TEXT]
    items = items_of(value)
    if items is not None:
        return "list[%d] %s" % (len(items), ", ".join(text(v) for v in items[:3]) + (" ..." if len(items) > 3 else ""))
    return raw(value)


def help_lines(obj):
    doc = attempt(lambda: obj.__doc__)
    return doc.replace("\r", "").split("\n") if isinstance(doc, str) else []


def help_names(obj, pattern=PROPERTY_LINE):
    return [m.group(1) for m in map(pattern.match, help_lines(obj)) if m]


def doc_head(obj):
    """The first non-empty line of an object's help: often its RayStation type."""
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


def section(title, build):
    """A report section; an error inside it is reported and the next section still runs."""
    log(title)
    out = ["", "=" * 8 + " " + title]
    try:
        out += build()
    except Exception as error:
        out.append("SECTION FAILED: %s: %s" % (type(error).__name__, error))
    return out


def values_of(obj):
    """{member: text} of an item's help-listed value members; a value-like item itself as {'': text}."""
    names = help_names(obj)
    if not names:
        return {"": text(obj)}
    return {name: text(read(obj, name)) for name in names}


def machine_lists(machine):
    """{kind: [(member, [item values] or the error reading it)]} for the machine's members about range
    shifters, snouts and spot tunes."""
    found = {kind: [] for kind in LISTS}
    names = help_names(machine) + help_names(machine, COMPOSITE_LINE)
    for name in names + [c for c in CANDIDATES if c not in names]:
        for kind, pattern in LISTS.items():
            if pattern.search(name):
                value = read(machine, name)
                items = items_of(value)
                found[kind].append((name, value if failed(value) else [values_of(item) for item in items[:MAX_ITEMS]]
                                    if items is not None else [values_of(value)]))
    return found


def commissioned(machine_db):
    return sorted(str(info["Name"]) for info in machine_db.QueryCommissionedMachineInfo(Filter={"IsIonMachine": True}))


def r1_machines(machine_db):
    infos = machine_db.QueryCommissionedMachineInfo(Filter={"IsIonMachine": True})
    return ["%s" % raw(dict(info) if not failed(attempt(lambda info=info: dict(info))) else info) for info in infos]


def r2_machine(machine_db, name, cache):
    machine = attempt(lambda: machine_db.GetTreatmentMachine(machineName=name, lockMode=None))
    if failed(machine):
        return ["GetTreatmentMachine(%s): %s" % (name, machine)]
    cache[name] = machine_lists(machine)
    out = dump("machine " + name, machine)
    out.append("   help lines about range shifters, snouts, spot tunes, collimators, energies:")
    out += ["      " + line.strip()[:MAX_TEXT] for line in help_lines(machine) if TOPICS.search(line)]
    for kind, members in cache[name].items():
        for member, items in members:
            if failed(items):
                out.append("   %s list %s: %s" % (kind, member, items))
                continue
            out.append("   %s list %s: %d item(s)" % (kind, member, len(items)))
            out += ["      %d: %s" % (k + 1, "; ".join("%s=%s" % kv for kv in item.items())) for k, item in
                    enumerate(items)]
    qualities = items_of(read(machine, "BeamQualities")) or []
    out.append("   BeamQualities: %d" % len(qualities))
    if qualities:
        out += dump("machine %s BeamQualities[0]" % name, qualities[0])
    return out


def beam_uses(beam_set):
    """[(beam name, {"RangeShifterId", "SnoutId", "SpotTuneId": value})] of the beam set."""
    uses = []
    for beam in beam_set.Beams:
        segments = items_of(read(beam, "Segments")) or []
        tune = read(read(segments[0], "Spots"), "SpotTuneId") if segments else "(no layers)"
        uses.append((read(beam, "Name"), {"RangeShifterId": read(beam, "RangeShifterId"),
                                          "SnoutId": read(beam, "SnoutId"), "SpotTuneId": tune}))
    return uses


def r3_beams(beam_set):
    reference = beam_set.MachineReference
    out = ["machine reference: %s, commissioning time %s" % (text(read(reference, "MachineName")),
                                                             raw(read(reference, "CommissioningTime")))]
    for beam in beam_set.Beams:
        segments = items_of(read(beam, "Segments")) or []
        energies = [read(s, "NominalEnergy") for s in segments]
        energies = [e for e in energies if isinstance(e, (int, float))]
        out.append("beam %s: collimator %s, %d layers, energy %s..%s MeV, RangeShifterSetting %s" % (
            text(read(beam, "Name")), text(read(beam, "InitialCollimatorAngle")), len(segments),
            text(min(energies)) if energies else "?", text(max(energies)) if energies else "?",
            text(read(beam, "RangeShifterSetting"))))
        out += ["   %-32s %s" % (name, text(read(beam, name))) for name in help_names(beam) if TOPICS.search(name)]
        if segments:
            out += ["   Segments[0].Spots.%-21s %s" % (name, text(read(read(segments[0], "Spots"), name)))
                    for name in help_names(read(segments[0], "Spots")) if TOPICS.search(name)]
    return out


def r4_matches(beam_set, cache):
    out = []
    kinds = {"RangeShifterId": "range shifter", "SnoutId": "snout", "SpotTuneId": "spot tune"}
    for beam, uses in beam_uses(beam_set):
        for member, value in uses.items():
            if value is None or failed(value):
                out.append("beam %s %s: %s" % (text(beam), member, text(value)))
                continue
            hits = ["%s %s[%d].%s" % (machine, list_name, k + 1, key or "(value)")
                    for machine, lists in sorted(cache.items()) for list_name, items in lists[kinds[member]]
                    if not failed(items) for k, item in enumerate(items) for key, item_value in item.items() if item_value == str(value)]
            out.append("beam %s %s %s: %s" % (text(beam), member, text(value), "; ".join(hits) or "in no machine list"))
    return out


def r5_create_beam_help(beam_set):
    lines = help_lines(attempt(lambda: beam_set.CreatePBSIonBeam))
    return [line.rstrip()[:MAX_TEXT] for line in lines if line.strip()] or ["(no help)"]


def r6_patient_saving(patient):
    names = [n for n in help_names(patient) + help_names(patient, COMPOSITE_LINE)
             if re.search(r"Modif|Save|Change|Dirty|Lock", n, re.IGNORECASE)]
    out = ["   %-32s %s" % (name, text(read(patient, name))) for name in names]
    out += ["   help: " + line.strip()[:MAX_TEXT] for line in help_lines(patient)
            if re.search(r"Save|Modif|Change", line, re.IGNORECASE)]
    return out or ["(no member about saving or modification)"]


def r7_environment():
    connect = sys.modules.get("connect")
    return ["Python %s, executable %s" % (sys.version.split()[0], sys.executable),
            "connect module: %s" % text(read(connect, "__file__"))]


def r8_beam_sets(case):
    out = []
    for plan in case.TreatmentPlans:
        for beam_set in plan.BeamSets:
            beams = items_of(read(beam_set, "Beams")) or []
            segments = items_of(read(beams[0], "Segments")) or [] if beams else []
            spots = read(segments[0], "Spots") if segments else "(no layers)"
            reference = read(beam_set, "MachineReference")
            out.append("plan %s / %s: %s, %d beams; MachineReference %s (MachineName %s); Beams[0].MachineReference "
                       "%s; Segments[0].Spots %s" % (
                           text(read(plan, "Name")), text(read(beam_set, "DicomPlanLabel")),
                           text(read(beam_set, "DeliveryTechnique")), len(beams), raw(reference),
                           text(read(reference, "MachineName")) if reference is not None else "-",
                           raw(read(beams[0], "MachineReference")) if beams else "-",
                           "None" if spots is None else "present" if not failed(spots) else spots))
    return out or ["(the case has no beam sets)"]


def exam_name(value):
    return value if failed(value) else text(read(value, "Name"))


def r9_registrations(case):
    registrations = read(case, "StructureRegistrations")
    out = ["%s: FromExamination %s, ToExamination %s" % (text(read(r, "Name")), exam_name(read(r, "FromExamination")),
                                                         exam_name(read(r, "ToExamination")))
           for r in items_of(registrations) or []]
    return out or ["StructureRegistrations: %s" % text(registrations)]


def r10_evaluation_doses(case):
    evaluations = read(read(case, "TreatmentDelivery"), "FractionEvaluations")
    out = []
    for i, evaluation in enumerate(items_of(evaluations) or []):
        for on_exam in items_of(read(evaluation, "DoseOnExaminations")) or []:
            for k, dose in enumerate(items_of(read(on_exam, "DoseEvaluations")) or []):
                registration = read(dose, "ByStructureRegistration")
                out.append("FractionEvaluations[%d] on %s, DoseEvaluations[%d]: Name %s; ByStructureRegistration %s"
                           % (i, exam_name(read(on_exam, "OnExamination")), k, text(read(dose, "Name")),
                              registration if failed(registration) else text(read(registration, "Name"))))
    return out or ["FractionEvaluations: %s" % text(evaluations)]


def r11_phase_mu(case, plan):
    name = text(read(plan, "Name"))
    plans = {text(read(p, "Name")): p for p in items_of(read(case, "TreatmentPlans")) or []}
    parent = name.rsplit("_", 1)[0] if "_" in name else ""
    if parent not in plans:
        return ["the selected plan %s is no phase plan <plan>_<phase CT> of a plan in this case; select one" % name]
    sources = {b.Name: b for b in plans[parent].BeamSets[0].Beams}
    out = []
    for beam in plan.BeamSets[0].Beams:
        source = sources.get(beam.Name)
        if source is None:
            out.append("beam %s: not in plan %s" % (beam.Name, parent))
            continue
        source_mu = {}  # (energy, x, y) -> spot MU in the source
        for layer in source.Segments:
            spots = layer.Spots
            for p, w in zip(spots.Positions, spots.Weights):
                source_mu[(round(layer.NominalEnergy, 2), round(p.x, 3), round(p.y, 3))] = source.BeamMU * w
        ratios, total = [], 0.0
        for layer in beam.Segments:
            spots = layer.Spots
            weights = list(spots.Weights)
            total += sum(weights)
            for k, (p, w) in enumerate(zip(spots.Positions, weights)):
                mu = source_mu.get((round(layer.NominalEnergy, 2), round(p.x, 3), round(p.y, 3)))
                if k and mu:  # the first spot is the line start, kept (or moved) from another phase
                    ratios.append(beam.BeamMU * w / mu)
        ratios.sort()
        out.append("beam %s: BeamMU %.4f (%s: %.4f), weight sum %.6f, %d layers (%d); spot MU phase/%s over %d spots: "
                   "min %s, median %s, max %s" % (
                       beam.Name, beam.BeamMU, parent, source.BeamMU, total, len(beam.Segments), len(source.Segments),
                       parent, len(ratios), *(("%.6f" % ratios[i]) if ratios else "-"
                                              for i in (0, len(ratios) // 2, -1))))
    return out


def report():
    from connect import get_current  # RayStation only
    patient, case, plan, beam_set = (get_current(k) for k in ("Patient", "Case", "Plan", "BeamSet"))
    machine_db = get_current("MachineDB")
    names = MACHINES or commissioned(machine_db)
    cache = {}
    out = ["Batch failure probe %s, beam set %s on %s" % (
        datetime.datetime.now().isoformat(timespec="seconds"), beam_set.DicomPlanLabel,
        beam_set.MachineReference.MachineName)]
    out += section("R1 commissioned ion machines", lambda: r1_machines(machine_db))
    for name in names:
        out += section("R2 machine %s" % name, lambda name=name: r2_machine(machine_db, name, cache))
    out += section("R3 beams of the selected beam set", lambda: r3_beams(beam_set))
    out += section("R4 beam values in the machines' lists", lambda: r4_matches(beam_set, cache))
    out += section("R5 CreatePBSIonBeam help", lambda: r5_create_beam_help(beam_set))
    out += section("R6 patient saving", lambda: r6_patient_saving(patient))
    out += section("R7 environment", r7_environment)
    out += section("R8 every beam set of the case", lambda: r8_beam_sets(case))
    out += section("R9 structure registrations of the case", lambda: r9_registrations(case))
    out += section("R10 evaluation doses of the case", lambda: r10_evaluation_doses(case))
    out += section("R11 spot MU of a phase plan", lambda: r11_phase_mu(case, plan))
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
        return filedialog.askdirectory(parent=root, title="Folder for the batch failure probe", mustexist=True)
    finally:
        root.destroy()


def main():
    folder = output_directory()
    if not folder:
        return
    text_report = report()
    print(text_report)
    path = os.path.join(folder, "probe_batch_failures_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text_report + "\n")
    print("Saved %s" % path, file=sys.stderr)


if __name__ == "__main__":
    main()
