"""RayStation script: import a non-HU CBCT (MedCom export, Rescale Type US) into the current case.

The MedCom CBCT export (StationName GANTRY_1, 2024 samples) stores 16-bit unsigned pixel values that are not HU
(0..18649; tissue near 4400) with Rescale Type (0028,1054) 'US', slope 1 and intercept 0. RaySearch's signed import
filter "Import non HU CBCT" only changes 'US' to 'HU'; this script does the same, scales the pixels as
Script_scale_LWJ.m did (pixel / 16, rounded half up as MATLAB's uint16 division, BitsStored 12), and then lets the
CBCT imaging system and its CT-to-density table map the CBCT values to density in RayStation.

Steps:
 1. copy every CT file of the chosen folder whose Rescale Type is 'US' to a temporary folder, rewritten:
    pixels (v + 8) // 16, BitsStored 12, HighBit 11, Rescale Type 'HU', new SOP Instance UIDs and one new Series
    Instance UID per source series (the content changed, and the original may already be in RayStation);
    Smallest/Largest Image Pixel Value are removed (they would no longer match). The source files are not changed.
    Other files are skipped; nothing is imported when no file qualifies;
 2. save the patient and import the converted series into the current case (with a mismatching Patient ID only
    after confirmation);
 3. give each imported examination the chosen CBCT imaging system (RayStation then sets Modality 'CBCT') and a
    CT-to-density table: five thresholds in CBCT values (after the / 16), or the table of another CBCT image;
 4. remove the temporary folder.
Supported files: uncompressed little-endian DICOM (explicit or implicit VR), 16-bit unsigned pixels.
Verbose log to stderr with RS_CBCT_IMPORT_VERBOSE=1.
"""
import os
import shutil
import struct
import sys
import tempfile
import time
import tkinter as tk
import uuid
from array import array
from tkinter import filedialog, messagebox, ttk

from connect import get_current

SCALE = 16  # pixel divisor of Script_scale_LWJ.m
BITS_STORED = 12
THRESHOLD_NAMES = ("Air/Lung", "Lung/Adipose", "Adipose/Tissue", "Tissue/Bone", "Bone/Other")
VERBOSE = os.environ.get("RS_CBCT_IMPORT_VERBOSE") == "1"
T0 = time.time()


def log(message):
    if VERBOSE:
        print("[CBCT import %6.1fs] %s" % (time.time() - T0, message), file=sys.stderr)


# ----------------------------------------------------------------------------- DICOM rewrite (stdlib only)
# read_element and skip_to are those of rs_ct_hu_remap.py (each script is one file in RayStation).

EXPLICIT_LE, IMPLICIT_LE = "1.2.840.10008.1.2.1", "1.2.840.10008.1.2"
LONG_VRS = {b"OB", b"OD", b"OF", b"OL", b"OV", b"OW", b"SQ", b"SV", b"UC", b"UN", b"UR", b"UT", b"UV"}
UNDEFINED = 0xFFFFFFFF
ITEM, ITEM_END, SEQ_END = (0xFFFE, 0xE000), (0xFFFE, 0xE00D), (0xFFFE, 0xE0DD)
META_LENGTH, MEDIA_SOP, SYNTAX = (0x0002, 0x0000), (0x0002, 0x0003), (0x0002, 0x0010)
SOP_UID, MODALITY, STATION = (0x0008, 0x0018), (0x0008, 0x0060), (0x0008, 0x1010)
PATIENT_ID, STUDY_UID, SERIES_UID = (0x0010, 0x0020), (0x0020, 0x000D), (0x0020, 0x000E)
BITS_ALLOCATED, BITS, HIGH_BIT, PIXREP = (0x0028, 0x0100), (0x0028, 0x0101), (0x0028, 0x0102), (0x0028, 0x0103)
SMALLEST, LARGEST = (0x0028, 0x0106), (0x0028, 0x0107)
INTERCEPT, SLOPE, RESCALE_TYPE, PIXELS = (0x0028, 0x1052), (0x0028, 0x1053), (0x0028, 0x1054), (0x7FE0, 0x0010)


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


def elements(buf):
    """(explicit, {tag: (header position, value position, length, VR or None)}) of the file meta and top-level
    data elements of the DICOM file held in buf."""
    if bytes(buf[128:132]) != b"DICM":
        raise ValueError("not a DICOM file")
    found, pos = {}, 132
    while pos < len(buf):  # file meta information is always explicit VR LE
        tag, length, value = read_element(buf, pos, True)
        if tag[0] != 0x0002:
            break
        found[tag] = (pos, value, length, bytes(buf[pos + 4:pos + 6]))
        pos = value + length
    syntax = text(buf, found, SYNTAX)
    if syntax not in (EXPLICIT_LE, IMPLICIT_LE):
        raise ValueError("transfer syntax %s is not supported (only uncompressed little endian)" % syntax)
    explicit = syntax == EXPLICIT_LE
    while pos < len(buf):
        tag, length, value = read_element(buf, pos, explicit)
        if length == UNDEFINED:
            if tag == PIXELS:
                raise ValueError("compressed (encapsulated) pixel data are not supported")
            pos = skip_to(buf, value, explicit, SEQ_END)
            continue
        found[tag] = (pos, value, length, bytes(buf[pos + 4:pos + 6]) if explicit else None)
        pos = value + length
    return explicit, found


def text(buf, found, tag, default=None):
    if tag not in found:
        return default
    _, value, length, _ = found[tag]
    return bytes(buf[value:value + length]).decode("ascii", "replace").strip("\0 ")


def number(buf, found, tag):
    return struct.unpack_from("<H", buf, found[tag][1])[0]


def header(tag, vr, length, explicit):
    if not explicit:
        return struct.pack("<HHI", tag[0], tag[1], length)
    if vr in LONG_VRS:
        return struct.pack("<HH2sHI", tag[0], tag[1], vr, 0, length)
    return struct.pack("<HH2sH", tag[0], tag[1], vr, length)


def replaced(buf, found, explicit, changes):
    """A copy of buf with the values of changes ({tag: new value bytes, or None to remove the element}); the file
    meta group length follows."""
    out = bytearray(buf)
    for tag in sorted(changes, key=lambda t: found[t][0], reverse=True):  # from the end: earlier positions hold
        start, value, length, vr = found[tag]
        new = changes[tag]
        out[start:value + length] = b"" if new is None else (
            header(tag, vr, len(new), explicit or tag[0] == 0x0002) + new)
    _, meta = elements(out)
    if META_LENGTH in meta:
        end = max(v + n for t, (_, v, n, _) in meta.items() if t[0] == 0x0002)
        struct.pack_into("<I", out, meta[META_LENGTH][1], end - (meta[META_LENGTH][1] + 4))
    return out


def ui(value):
    data = value.encode("ascii")
    return data + b"\0" * (len(data) % 2)


def cs(value):
    data = value.encode("ascii")
    return data + b" " * (len(data) % 2)


def new_uid():
    return "2.25.%d" % uuid.uuid4().int


def convert(buf, series_uids):
    """The converted copy of the CBCT file held in buf (step 1 of the module docstring) and its
    (PatientID, StudyInstanceUID, new SeriesInstanceUID, StationName), or None when it is not a CT image with
    Rescale Type 'US'. series_uids ({source series UID: new UID}) is filled as series are met."""
    explicit, found = elements(buf)
    if text(buf, found, MODALITY) != "CT" or PIXELS not in found or text(buf, found, RESCALE_TYPE) != "US":
        return None
    layout = tuple(number(buf, found, t) if t in found else None for t in (BITS_ALLOCATED, BITS, PIXREP))
    if layout != (16, 16, 0):
        raise ValueError("BitsAllocated/BitsStored/PixelRepresentation %s/%s/%s, not 16/16/0" % layout)
    rescale = (float(text(buf, found, SLOPE, "1")), float(text(buf, found, INTERCEPT, "0")))
    if rescale != (1.0, 0.0):
        raise ValueError("rescale slope/intercept %g/%g, not 1/0" % rescale)
    _, value, length, _ = found[PIXELS]
    pixels = array("H")
    pixels.frombytes(bytes(buf[value:value + length]))
    if sys.byteorder == "big":
        pixels.byteswap()
    scaled = array("H", [(v + SCALE // 2) // SCALE for v in pixels])
    if scaled and max(scaled) >= 1 << BITS_STORED:
        raise ValueError("pixel value %d does not fit %d bits after / %d" % (max(pixels), BITS_STORED, SCALE))
    if sys.byteorder == "big":
        scaled.byteswap()
    sop, series = new_uid(), series_uids.setdefault(text(buf, found, SERIES_UID), new_uid())
    changes = {PIXELS: scaled.tobytes(), BITS: struct.pack("<H", BITS_STORED),
               HIGH_BIT: struct.pack("<H", BITS_STORED - 1), RESCALE_TYPE: cs("HU"), SOP_UID: ui(sop),
               SERIES_UID: ui(series)}
    if MEDIA_SOP in found:
        changes[MEDIA_SOP] = ui(sop)
    changes.update({tag: None for tag in (SMALLEST, LARGEST) if tag in found})
    return (replaced(buf, found, explicit, changes),
            (text(buf, found, PATIENT_ID, ""), text(buf, found, STUDY_UID, ""), series, text(buf, found, STATION, "")))


def convert_folder(source, target):
    """convert() on every file of source (recursively), written to target. Returns {"files": converted files,
    "skipped": other files, "series": {new series UID: files}, "patients", "studies", "stations": sets}."""
    summary = {"files": 0, "skipped": 0, "series": {}, "patients": set(), "studies": set(), "stations": set()}
    series_uids = {}
    for root, _, names in os.walk(source):
        for name in sorted(names):
            with open(os.path.join(root, name), "rb") as f:
                buf = f.read()
            try:
                result = convert(buf, series_uids)
            except ValueError as error:
                if "not a DICOM file" in str(error):
                    result = None
                else:
                    raise ValueError("%s: %s" % (name, error))
            if result is None:
                summary["skipped"] += 1
                continue
            out, (patient_id, study, series, station) = result
            with open(os.path.join(target, "%06d.dcm" % summary["files"]), "wb") as f:
                f.write(out)
            summary["files"] += 1
            summary["series"][series] = summary["series"].get(series, 0) + 1
            summary["patients"].add(patient_id)
            summary["studies"].add(study)
            summary["stations"].add(station)
    log("%d files converted, %d skipped, from %s to %s" % (summary["files"], summary["skipped"], source, target))
    if summary["files"] == 0:
        raise ValueError("no CT image with Rescale Type 'US' in %s (%d other files)" % (source, summary["skipped"]))
    return summary


def parse_thresholds(value):
    """'40, 120, 230, 330, 700' -> [40, 120, 230, 330, 700]: five increasing CBCT values."""
    values = [int(v) for v in value.replace(";", ",").split(",") if v.strip()]
    if len(values) != len(THRESHOLD_NAMES) or any(a >= b for a, b in zip(values, values[1:])):
        raise ValueError("five increasing integers are needed (%s)" % ", ".join(THRESHOLD_NAMES))
    if values[0] < 0 or values[-1] >= 1 << BITS_STORED:
        raise ValueError("thresholds must lie in 0..%d" % ((1 << BITS_STORED) - 1))
    return values


# ----------------------------------------------------------------------------- RayStation steps

def optional(call):
    """call(), or None when RayStation raises (it raises for values that do not exist, not returns None)."""
    try:
        return call()
    except Exception:
        return None


def cbct_systems(machine_db):
    """Names of the commissioned CBCT imaging systems."""
    found = machine_db.GetCbctImagingSystemsNameAndCommissionTime()
    return sorted(str(getattr(item, "Key", item)) for item in found)  # a dict, or a .NET dictionary's pairs


def density_tables(case):
    """{examination name: [five thresholds]} of the case's CBCT images that have a CT-to-density table."""
    tables = {}
    for exam in case.Examinations:
        found = optional(exam.GetDensityThresholdsForCbctImage)
        if found:  # {threshold name: CBCT value}, a dict or a .NET dictionary's pairs; increasing by definition
            values = found.values() if hasattr(found, "values") else [getattr(p, "Value", p) for p in found]
            tables[exam.Name] = sorted(int(v) for v in values)
    return tables


def import_series(patient, case, folder, summary, patient_db, allow_mismatch):
    """Steps 2-3 of the module docstring, up to the import: returns (names of the added examinations, warnings)."""
    (patient_id,) = summary["patients"]
    found = patient_db.QueryPatientsFromPath(Path=folder, SearchCriterias={"PatientID": patient_id})
    if len(found) != 1:
        raise RuntimeError("the converted files hold %d patients with ID %s, not one" % (len(found), patient_id))
    series = [s for study in patient_db.QueryStudiesFromPath(Path=folder, SearchCriterias=found[0])
              for s in patient_db.QuerySeriesFromPath(Path=folder, SearchCriterias=study)
              if s["SeriesInstanceUID"] in summary["series"]]
    if len(series) != len(summary["series"]):
        raise RuntimeError("RayStation found %d of the %d converted series" % (len(series), len(summary["series"])))
    patient.Save()
    before = {e.Name for e in case.Examinations}
    warnings = patient.ImportDataFromPath(Path=folder, SeriesOrInstances=series, CaseName=case.CaseName,
                                          AllowMismatchingPatientID=allow_mismatch)
    added = [e.Name for e in case.Examinations if e.Name not in before]
    if len(added) != len(series):
        raise RuntimeError("the import added %d examinations for %d series: %s"
                           % (len(added), len(series), ", ".join(added) or "none"))
    log("imported %s; warnings: %s" % (", ".join(added), warnings))
    return added, warnings


def set_density(case, names, system, thresholds=None, copy_from=None):
    """Step 3: the CBCT imaging system and the CT-to-density table of each examination of names."""
    for name in names:
        info = case.Examinations[name].EquipmentInfo
        info.SetImagingSystemReference(ImagingSystemName=system)
        if copy_from:
            info.CopyCtToDensityTableFromAnotherCbctImage(FromExaminationName=copy_from)
        else:
            info.SetCtToDensityTableForCbctImage(DensityThresholds=thresholds)
        log("%s: imaging system %s, density table %s" % (name, system, copy_from or thresholds))


# ----------------------------------------------------------------------------- window

class App:
    def __init__(self, master, patient, case, systems, tables):
        self.master, self.patient, self.case, self.tables = master, patient, case, tables
        master.title("Import non-HU CBCT")
        frame = ttk.Frame(master, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="CBCT folder:").grid(row=0, column=0, sticky="w")
        self.folder = tk.StringVar()
        ttk.Entry(frame, textvariable=self.folder, width=60).grid(row=0, column=1, sticky="we", pady=2)
        ttk.Button(frame, text="Browse...", command=self.browse).grid(row=0, column=2, padx=4)
        ttk.Label(frame, text="CBCT imaging system:").grid(row=1, column=0, sticky="w")
        self.system = tk.StringVar(value=systems[0])
        ttk.Combobox(frame, textvariable=self.system, values=systems, state="readonly", width=40).grid(
            row=1, column=1, sticky="w", pady=2)
        self.mode = tk.StringVar(value="copy" if tables else "thresholds")
        copy = ttk.Radiobutton(frame, text="Copy the density table of:", variable=self.mode, value="copy")
        copy.grid(row=2, column=0, sticky="w")
        self.copy_from = tk.StringVar(value=next(iter(tables), ""))
        ttk.Combobox(frame, textvariable=self.copy_from, values=list(tables), state="readonly", width=40).grid(
            row=2, column=1, sticky="w", pady=2)
        if not tables:
            copy.state(["disabled"])
        ttk.Radiobutton(frame, text="Thresholds (CBCT values):", variable=self.mode, value="thresholds").grid(
            row=3, column=0, sticky="w")
        self.thresholds = tk.StringVar(value=", ".join(map(str, next(iter(tables.values()), []))))
        ttk.Entry(frame, textvariable=self.thresholds, width=40).grid(row=3, column=1, sticky="w", pady=2)
        ttk.Label(frame, text=", ".join(THRESHOLD_NAMES)).grid(row=4, column=1, sticky="w")
        ttk.Label(frame, justify="left", text=(
            "The CT files with Rescale Type 'US' are copied with their pixels divided by %d (BitsStored %d),\n"
            "Rescale Type 'HU' and new UIDs; the source files are not changed. The patient is saved, the copy is\n"
            "imported into case %s and gets the CBCT imaging system and the density table above."
            % (SCALE, BITS_STORED, case.CaseName))).grid(row=5, column=0, columnspan=3, sticky="w", pady=8)
        self.run_button = ttk.Button(frame, text="Import", command=self.run)
        self.run_button.grid(row=6, column=2, sticky="e")

    def browse(self):
        folder = filedialog.askdirectory(parent=self.master, title="Folder with the CBCT DICOM files")
        if folder:
            self.folder.set(folder)

    def run(self):
        source, copy_from, thresholds = self.folder.get(), None, None
        try:
            if not os.path.isdir(source):
                raise ValueError("choose the folder with the CBCT files")
            if self.mode.get() == "copy":
                copy_from = self.copy_from.get()
            else:
                thresholds = parse_thresholds(self.thresholds.get())
        except ValueError as error:
            messagebox.showwarning("Input", str(error))
            return
        self.run_button.state(["disabled"])
        self.master.config(cursor="watch")
        self.master.update()
        folder = tempfile.mkdtemp(prefix="rs_cbct_import_")
        try:
            summary = convert_folder(source, folder)
            if len(summary["patients"]) != 1:
                raise ValueError("the files hold %d Patient IDs, not one" % len(summary["patients"]))
            (patient_id,) = summary["patients"]
            mismatch = patient_id != self.patient.PatientID
            question = "Save the patient and import %d CBCT slices (%d series, station %s) into case %s?" % (
                summary["files"], len(summary["series"]), ", ".join(sorted(summary["stations"])) or "-",
                self.case.CaseName)
            if mismatch:
                question += ("\n\nThe files' Patient ID %s differs from the current patient's %s."
                             % (patient_id, self.patient.PatientID))
            if not messagebox.askokcancel("Import", question, icon="warning" if mismatch else "question"):
                return
            names, warnings = import_series(self.patient, self.case, folder, summary, get_current("PatientDB"),
                                            mismatch)
            set_density(self.case, names, self.system.get(), thresholds, copy_from)
        except Exception as error:
            messagebox.showerror("Failed", str(error))
            return
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            self.master.config(cursor="")
            self.run_button.state(["!disabled"])
        messagebox.showinfo("Done", "%s imported (%d slices, %d skipped files) with imaging system %s and %s.%s\n\n"
                            "Check the density table and save the patient."
                            % (", ".join(names), summary["files"], summary["skipped"], self.system.get(),
                               "the density table of " + copy_from if copy_from else "thresholds %s" % thresholds,
                               "\n\nImport warnings: %s" % warnings if warnings else ""))
        self.master.destroy()


def main():
    systems = cbct_systems(get_current("MachineDB"))
    if not systems:
        raise RuntimeError("No CBCT imaging system is commissioned in RayStation")
    case = get_current("Case")
    root = tk.Tk()
    App(root, get_current("Patient"), case, systems, density_tables(case))
    root.mainloop()


if __name__ == "__main__":
    main()
