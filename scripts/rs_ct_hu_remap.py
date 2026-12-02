"""RayStation script: copy a CT with some CT numbers replaced (e.g. 140 -> 122 HU) and the ROI geometries.

Use: digital phantoms with uniform CT numbers (Lipiodol study, R2): the 1-9% phantoms are moved from their old CT
numbers to new ones, and doses are then computed on the copy. Every voxel whose CT number equals an old value
(within the tolerance) gets the new value; all other voxels are untouched. The original CT is not changed.

Steps (the CT copy of corpus/local_scripts/copy_CT.py and rs_machine_override.copy_examinations, confirmed in RayStation on
2026-11-24, with step 3 added):
 1. save the patient (RayStation exports saved data only);
 2. export the CT anonymized, never retaining UIDs (new UIDs and frame of reference), to a new folder in
    CT_EXPORT_ROOT;
 3. rewrite the pixel values of the exported files (standard library only, no pydicom/numpy); if any old CT number
    is not found, stop here and import nothing;
 4. import the CT into the case, rename it '<CT>-HUremap' (' 2', ' 3' when taken), link it to the original with an
    identity frame-of-reference registration, give it the original's CT imaging system (CT-to-density table) and
    copy the ROI geometries;
 5. remove the export folder (and CT_EXPORT_ROOT when this script made it and it is empty).
Supported files: uncompressed little-endian DICOM (explicit or implicit VR), 16-bit pixels.
Verbose log to stderr with RS_HU_REMAP_VERBOSE=1.
"""
import math
import os
import shutil
import struct
import sys
import tempfile
import time
import tkinter as tk
from array import array
from tkinter import messagebox, ttk

from connect import get_current

DEFAULT_MAP = "140:122, 263:244, 385:366, 504:488, 621:610, 737:732, 850:848, 961:954, 1071:1061"
COPY_SUFFIX = "-HUremap"
CT_COPY_ID = "anonymizedID"  # patient name and ID of the anonymized export, as corpus/local_scripts/copy_CT.py
CT_EXPORT_ROOT = r"\\Client\C$\RS CT backup"  # export folder of corpus/local_scripts/copy_CT.py; made (and removed) when missing
VERBOSE = os.environ.get("RS_HU_REMAP_VERBOSE") == "1"
T0 = time.time()


def log(message):
    if VERBOSE:
        print("[HU remap %6.1fs] %s" % (time.time() - T0, message), file=sys.stderr)


# ----------------------------------------------------------------------------- DICOM pixel rewrite (stdlib only)

EXPLICIT_LE, IMPLICIT_LE = "1.2.840.10008.1.2.1", "1.2.840.10008.1.2"
LONG_VRS = {b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"SV", b"UC", b"UN", b"UR", b"UT", b"UV"}
UNDEFINED = 0xFFFFFFFF
ITEM, ITEM_END, SEQ_END = (0xFFFE, 0xE000), (0xFFFE, 0xE00D), (0xFFFE, 0xE0DD)
MODALITY, BITS, PIXREP = (0x0008, 0x0060), (0x0028, 0x0100), (0x0028, 0x0103)
INTERCEPT, SLOPE, PIXELS = (0x0028, 0x1052), (0x0028, 0x1053), (0x7FE0, 0x0010)
WANTED = (MODALITY, BITS, PIXREP, INTERCEPT, SLOPE, PIXELS)


def parse_map(text):
    """'140:122, 263:244' -> {140.0: 122.0, 263.0: 244.0}."""
    mapping = {}
    for pair in text.replace(";", ",").split(","):
        if pair.strip():
            old, new = pair.split(":")
            mapping[float(old)] = float(new)
    if not mapping:
        raise ValueError("the CT number map is empty")
    return mapping


def read_element(buf, pos, explicit):
    """(tag, length, value position) of the data element at pos."""
    group, element = struct.unpack_from("<HH", buf, pos)
    if group == 0xFFFE or not explicit:  # items, delimiters and implicit VR: tag + 4-byte length
        return (group, element), struct.unpack_from("<I", buf, pos + 4)[0], pos + 8
    if bytes(buf[pos + 4:pos + 6]) in LONG_VRS:
        return (group, element), struct.unpack_from("<I", buf, pos + 8)[0], pos + 12
    return (group, element), struct.unpack_from("<H", buf, pos + 6)[0], pos + 8


def skip_to(buf, pos, explicit, end_tag):
    """Position after end_tag (item or sequence delimiter) that closes an undefined-length value starting at pos."""
    while True:
        tag, length, value = read_element(buf, pos, explicit)
        if tag == end_tag:
            return value
        if length == UNDEFINED:
            pos = skip_to(buf, value, explicit, ITEM_END if tag == ITEM else SEQ_END)
        else:
            pos = value + length


def top_elements(buf):
    """{tag: (value position, length)} of the WANTED top-level elements of a DICOM file held in buf."""
    if bytes(buf[128:132]) != b"DICM":
        raise ValueError("not a DICOM file")
    pos, syntax = 132, None
    while pos < len(buf):
        tag, length, value = read_element(buf, pos, True)  # file meta information is always explicit VR LE
        if tag[0] != 0x0002:
            break
        if tag == (0x0002, 0x0010):
            syntax = bytes(buf[value:value + length]).rstrip(b"\0 ").decode("ascii")
        pos = value + length
    if syntax not in (EXPLICIT_LE, IMPLICIT_LE):
        raise ValueError("transfer syntax %s is not supported (only uncompressed little endian)" % syntax)
    explicit, found = syntax == EXPLICIT_LE, {}
    while pos < len(buf):
        tag, length, value = read_element(buf, pos, explicit)
        if length == UNDEFINED:
            if tag == PIXELS:
                raise ValueError("compressed (encapsulated) pixel data are not supported")
            pos = skip_to(buf, value, explicit, SEQ_END)
            continue
        if tag in WANTED:
            found[tag] = (value, length)
        pos = value + length
    return found


def text_value(buf, found, tag, default=None):
    if tag not in found:
        return default
    value, length = found[tag]
    return bytes(buf[value:value + length]).decode("ascii").strip("\0 ")


def remap_pixels(buf, mapping, tolerance=0.0):
    """Rewrite the CT numbers of the CT file held in buf (a bytearray) in place: voxels within tolerance of an old
    value of mapping get its new value. Returns {old: number of voxels changed}, or None when the file is not a CT
    image. The pixel data keep their length, so no other element changes."""
    found = top_elements(buf)
    if text_value(buf, found, MODALITY) != "CT" or PIXELS not in found:
        return None
    bits, signed = (struct.unpack_from("<H", buf, found[t][0])[0] for t in (BITS, PIXREP))
    if bits != 16:
        raise ValueError("%d-bit pixels are not supported (16 only)" % bits)
    slope = float(text_value(buf, found, SLOPE, "1"))
    intercept = float(text_value(buf, found, INTERCEPT, "0"))
    if slope <= 0:
        raise ValueError("rescale slope %s is not positive" % slope)
    lowest, highest = (-32768, 32767) if signed else (0, 65535)
    value, length = found[PIXELS]
    pixels = array("h" if signed else "H")
    pixels.frombytes(bytes(buf[value:value + length]))
    if sys.byteorder == "big":
        pixels.byteswap()
    table, counts = {}, {}
    for old, new in mapping.items():
        stored = round((new - intercept) / slope)
        if not lowest <= stored <= highest:
            raise ValueError("CT number %s does not fit the %s pixels" % (new, "signed" if signed else "unsigned"))
        first = math.ceil((old - tolerance - intercept) / slope - 1e-9)
        last = math.floor((old + tolerance - intercept) / slope + 1e-9)
        counts[old] = 0
        for source in range(max(first, lowest), min(last, highest) + 1):
            counts[old] += pixels.count(source)
            table[source] = stored
    if any(counts.values()):
        pixels = array(pixels.typecode, [table.get(v, v) for v in pixels])
        if sys.byteorder == "big":
            pixels.byteswap()
        buf[value:value + length] = pixels.tobytes()
    return counts


def remap_folder(folder, mapping, tolerance=0.0):
    """remap_pixels on every file of folder (recursively); returns ({old: voxels changed}, number of CT files)."""
    totals, files = {old: 0 for old in mapping}, 0
    for root, _, names in os.walk(folder):
        for name in sorted(names):
            path = os.path.join(root, name)
            with open(path, "rb") as f:
                buf = bytearray(f.read())
            try:
                counts = remap_pixels(buf, mapping, tolerance)
            except ValueError as error:
                if "not a DICOM file" in str(error):
                    continue
                raise ValueError("%s: %s" % (name, error))
            if counts is None:
                continue
            files += 1
            for old, n in counts.items():
                totals[old] += n
            if any(counts.values()):
                with open(path, "wb") as f:
                    f.write(buf)
    log("%d CT files rewritten in %s: %s" % (files, folder, totals))
    return totals, files


# ----------------------------------------------------------------------------- RayStation steps

def copy_name(name, taken):
    """'<name>-HUremap', or with ' 2', ' 3', ... when that examination name is taken."""
    new, number = name + COPY_SUFFIX, 2
    while new in taken:
        new, number = "%s%s %d" % (name, COPY_SUFFIX, number), number + 1
    return new


def optional(obj, name):
    """obj.name, or None when RayStation has no such value (it raises, not returns None)."""
    try:
        return getattr(obj, name)
    except Exception:
        return None


def remapped_copy(patient, case, exam, mapping, tolerance, patient_db, clinic_db):
    """Steps 1-5 of the module docstring for examination exam; returns (copy name, {old: voxels}, CT files,
    imaging system name)."""
    options = clinic_db.GetSiteSettings().DicomSettings.DefaultAnonymizationOptions
    anonymization = {"Anonymize": True, "AnonymizedName": CT_COPY_ID, "AnonymizedID": CT_COPY_ID,
                     "RetainDates": options.RetainLongitudinalTemporalInformationFullDatesOption,
                     "RetainDeviceIdentity": options.RetainDeviceIdentityOption,
                     "RetainInstitutionIdentity": options.RetainInstitutionIdentityOption,
                     "RetainUIDs": False, "RetainSafePrivateAttributes": options.RetainSafePrivateOption}
    reference = optional(exam.EquipmentInfo, "ImagingSystemReference")
    system = reference.ImagingSystemName if reference is not None else ""
    made_root, folder = False, None
    try:
        if not os.path.isdir(CT_EXPORT_ROOT):
            os.mkdir(CT_EXPORT_ROOT)
            made_root = True
        folder = tempfile.mkdtemp(prefix="rs_hu_remap_%d_" % time.time(), dir=CT_EXPORT_ROOT)
        patient.Save()
        case.ScriptableDicomExport(ExportFolderPath=folder, AnonymizationSettings=anonymization,
                                   Examinations=[exam.Name], IgnorePreConditionWarnings=True)
        totals, files = remap_folder(folder, mapping, tolerance)
        missing = [old for old, n in totals.items() if n == 0]
        if files == 0 or missing:
            raise RuntimeError("Nothing was imported: %s.\n\nVoxels per CT number: %s"
                               % ("no CT files in the export" if files == 0 else
                                  "CT number(s) %s not found in %s" % (", ".join("%g" % m for m in missing),
                                                                       exam.Name),
                                  ", ".join("%g: %d" % kv for kv in totals.items())))
        found = patient_db.QueryPatientsFromPath(Path=folder, SearchCriterias={"PatientID": CT_COPY_ID})
        if len(found) != 1:
            raise RuntimeError("the export holds %d patients with ID %s, not one" % (len(found), CT_COPY_ID))
        series = [s for study in patient_db.QueryStudiesFromPath(Path=folder, SearchCriterias=found[0])
                  for s in patient_db.QuerySeriesFromPath(Path=folder, SearchCriterias=study)
                  if s["Modality"] == "CT"]
        before = {e.Name for e in case.Examinations}
        patient.ImportDataFromPath(Path=folder, SeriesOrInstances=series, CaseName=case.CaseName,
                                   AllowMismatchingPatientID=True)
        added = [e.Name for e in case.Examinations if e.Name not in before]
        if len(added) != 1:
            raise RuntimeError("the import added %d examinations, not one: %s" % (len(added), ", ".join(added)))
        copy = case.Examinations[added[0]]
        copy.Name = copy_name(exam.Name, [e.Name for e in case.Examinations])  # rs-api: Case.Examinations[0] (as copy_CT.py)
    finally:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        if made_root:
            try:
                os.rmdir(CT_EXPORT_ROOT)  # only when made here and empty
            except OSError as error:
                print("HU remap: %s not removed: %s" % (CT_EXPORT_ROOT, error), file=sys.stderr)
    case.CreateNamedIdentityFrameOfReferenceRegistration(FromExaminationName=copy.Name, ToExaminationName=exam.Name,
                                                         RegistrationName="%s identity" % copy.Name,
                                                         Description=None)
    case.SetFoRRegistrationMatrix(FromExaminationName=copy.Name, ToExaminationName=exam.Name,
                                  TransformationMatrix={"M%d%d" % (r, c): float(r == c)
                                                        for r in range(1, 5) for c in range(1, 5)})
    if system:
        copy.EquipmentInfo.SetImagingSystemReference(ImagingSystemName=system)
    rois = [g.OfRoi.Name for g in case.PatientModel.StructureSets[exam.Name].RoiGeometries if g.HasContours()]
    if rois:
        # TargetExaminationNamesToSkipAddedReg is required (RayStation: "missing required arguments")
        case.PatientModel.CopyRoiGeometries(SourceExamination=exam, TargetExaminationNames=[copy.Name],
                                            RoiNames=rois, ImageRegistrationNames=[],
                                            TargetExaminationNamesToSkipAddedReg=[copy.Name])
    log("CT %s copied to %s (%s) with %d ROI geometries" % (exam.Name, copy.Name, system or "no imaging system",
                                                            len(rois)))
    return copy.Name, totals, files, system


# ----------------------------------------------------------------------------- window

class App:
    def __init__(self, master, patient, case):
        self.master, self.patient, self.case = master, patient, case
        master.title("Copy CT with CT numbers replaced")
        frame = ttk.Frame(master, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="CT:").grid(row=0, column=0, sticky="w")
        names = [e.Name for e in case.Examinations]
        self.exam = tk.StringVar(value=optional(get_current("Examination"), "Name") or (names[0] if names else ""))
        ttk.Combobox(frame, textvariable=self.exam, values=names, state="readonly", width=40).grid(
            row=0, column=1, sticky="we", pady=2)
        ttk.Label(frame, text="CT numbers old:new").grid(row=1, column=0, sticky="w")
        self.mapping = tk.StringVar(value=DEFAULT_MAP)
        ttk.Entry(frame, textvariable=self.mapping, width=70).grid(row=1, column=1, sticky="we", pady=2)
        ttk.Label(frame, text="Tolerance (HU)").grid(row=2, column=0, sticky="w")
        self.tolerance = tk.StringVar(value="0")
        ttk.Entry(frame, textvariable=self.tolerance, width=8).grid(row=2, column=1, sticky="w", pady=2)
        ttk.Label(frame, justify="left", text=(
            "The patient is saved first. The CT is exported anonymized to %s, its CT numbers are replaced,\n"
            "and it is imported as '<CT>%s' with the original's CT-to-density table, an identity registration\n"
            "and the ROI geometries. Nothing is imported when an old CT number is not found. The original CT\n"
            "is not changed." % (CT_EXPORT_ROOT, COPY_SUFFIX))).grid(row=3, column=0, columnspan=2, sticky="w",
                                                                  pady=8)
        self.run_button = ttk.Button(frame, text="Run", command=self.run)
        self.run_button.grid(row=4, column=1, sticky="e")

    def run(self):
        try:
            mapping = parse_map(self.mapping.get())
            tolerance = float(self.tolerance.get())
        except ValueError as error:
            messagebox.showwarning("Input", "Check the CT numbers and the tolerance: %s" % error)
            return
        exam = self.case.Examinations[self.exam.get()]
        if not messagebox.askokcancel("Run", "Save the patient and copy %s with %d CT numbers replaced?"
                                      % (exam.Name, len(mapping))):
            return
        self.run_button.state(["disabled"])
        self.master.config(cursor="watch")
        self.master.update()
        try:
            name, totals, files, system = remapped_copy(self.patient, self.case, exam, mapping, tolerance,
                                                        get_current("PatientDB"), get_current("ClinicDB"))
        except Exception as error:
            messagebox.showerror("Failed", str(error))
            return
        finally:
            self.master.config(cursor="")
            self.run_button.state(["!disabled"])
        lines = ["%g -> %g HU: %d voxels" % (old, mapping[old], n) for old, n in totals.items()]
        messagebox.showinfo("Done", "%s made from %s (%d slices; CT table %s).\n\n%s\n\nCheck the ROI mean CT "
                            "numbers in RayStation before computing doses."
                            % (name, exam.Name, files, system or "not set", "\n".join(lines)))
        self.master.destroy()


def main():
    root = tk.Tk()
    App(root, get_current("Patient"), get_current("Case"))
    root.mainloop()


if __name__ == "__main__":
    main()
