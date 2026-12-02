"""Offline checks for scripts/rs_cbct_import.py: the stdlib CBCT rewrite on hand-built files and the RS steps."""
import importlib.util
import os
import struct
import tempfile
import unittest
from array import array
from pathlib import Path
from types import SimpleNamespace

from test_ct_hu_remap import element

from rs_emulator import Session

ROOT = Path(__file__).resolve().parents[1]
with Session.synthetic().activate():
    _spec = importlib.util.spec_from_file_location("rs_cbct_import", ROOT / "scripts" / "rs_cbct_import.py")
    assert _spec is not None and _spec.loader is not None
    C = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(C)


def cbct_file(pixels, explicit=False, series=b"1.2.3.9", rescale_type=b"US", modality=b"CT", slope=b"1", signed=0):
    """Bytes of a one-slice CBCT file shaped like the MedCom export (implicit VR by default)."""
    syntax = (C.EXPLICIT_LE if explicit else C.IMPLICIT_LE).encode()
    meta = (element((0x0002, 0x0001), b"OB", b"\0\1", True) + element((0x0002, 0x0002), b"UI", b"1.2.840.10008.5.1.4.1.1.2", True)
            + element((0x0002, 0x0003), b"UI", b"1.2.3.4.5", True) + element((0x0002, 0x0010), b"UI", syntax, True))
    meta = element((0x0002, 0x0000), b"UL", struct.pack("<I", len(meta)), True) + meta

    def us(tag, value):
        return element(tag, b"US", struct.pack("<H", value), explicit)

    data = (element((0x0008, 0x0018), b"UI", b"1.2.3.4.5", explicit) + element((0x0008, 0x0060), b"CS", modality, explicit)
            + element((0x0008, 0x1010), b"SH", b"GANTRY_1", explicit) + element((0x0010, 0x0020), b"LO", b"P1", explicit)
            + element((0x0020, 0x000D), b"UI", b"1.2.3.7", explicit) + element((0x0020, 0x000E), b"UI", series, explicit)
            + us((0x0028, 0x0100), 16) + us((0x0028, 0x0101), 16) + us((0x0028, 0x0102), 15)
            + us((0x0028, 0x0103), signed) + us((0x0028, 0x0106), 0) + us((0x0028, 0x0107), 0)
            + element((0x0028, 0x1052), b"DS", b"0", explicit) + element((0x0028, 0x1053), b"DS", slope, explicit)
            + element((0x0028, 0x1054), b"LO", rescale_type, explicit)
            + element((0x7FE0, 0x0010), b"OW", array("H", pixels).tobytes(), explicit))
    return bytes(b"\0" * 128 + b"DICM" + meta + data)


def read(buf):
    explicit, found = C.elements(buf)
    _, value, length, _ = found[C.PIXELS]
    pixels = array("H")
    pixels.frombytes(bytes(buf[value:value + length]))
    return explicit, found, list(pixels)


class ConvertTest(unittest.TestCase):
    pixels = (0, 7, 8, 23, 24, 4400, 18649)

    def test_pixels_are_divided_by_16_rounded_half_up_and_tags_follow(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit):
                out, (patient, study, series, station) = C.convert(cbct_file(self.pixels, explicit), {})
                _, found, pixels = read(out)
                self.assertEqual(pixels, [0, 0, 1, 1, 2, 275, 1166])  # as MATLAB's uint16 / 16
                self.assertEqual((C.number(out, found, C.BITS), C.number(out, found, C.HIGH_BIT)), (12, 11))
                self.assertEqual(C.text(out, found, C.RESCALE_TYPE), "HU")
                self.assertEqual((patient, study, station), ("P1", "1.2.3.7", "GANTRY_1"))
                self.assertEqual(C.text(out, found, C.SERIES_UID), series)
                sop = C.text(out, found, C.SOP_UID)
                self.assertTrue(sop.startswith("2.25.") and sop != "1.2.3.4.5")
                self.assertEqual(C.text(out, found, C.MEDIA_SOP), sop)
                self.assertNotIn(C.SMALLEST, found)
                self.assertNotIn(C.LARGEST, found)
                meta_end = max(v + n for t, (_, v, n, _) in found.items() if t[0] == 2)
                self.assertEqual(struct.unpack_from("<I", out, found[C.META_LENGTH][1])[0],
                                 meta_end - found[C.META_LENGTH][1] - 4)

    def test_one_new_series_uid_per_source_series(self):
        uids = {}
        first = C.convert(cbct_file([1]), uids)[1][2]
        again = C.convert(cbct_file([2]), uids)[1][2]
        other = C.convert(cbct_file([3], series=b"1.2.3.10"), uids)[1][2]
        self.assertEqual(first, again)
        self.assertNotEqual(first, other)

    def test_other_files_are_skipped_and_unsupported_ones_refused(self):
        self.assertIsNone(C.convert(cbct_file([1], rescale_type=b"HU"), {}))  # already HU (e.g. a planning CT)
        self.assertIsNone(C.convert(cbct_file([1], modality=b"MR"), {}))
        with self.assertRaisesRegex(ValueError, "slope/intercept 2/0"):
            C.convert(cbct_file([1], slope=b"2"), {})
        with self.assertRaisesRegex(ValueError, "16/16/1"):
            C.convert(cbct_file([1], signed=1), {})
        with self.assertRaisesRegex(ValueError, "does not fit 12 bits"):
            C.convert(cbct_file([65535]), {})

    def test_folder_conversion_leaves_the_source_and_counts(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            files = {"a.dcm": cbct_file([16]), "b.dcm": cbct_file([32]), "ct.dcm": cbct_file([1], rescale_type=b"HU"),
                     "notes.txt": b"not DICOM"}
            for name, data in files.items():
                Path(source, name).write_bytes(data)
            summary = C.convert_folder(source, target)
            self.assertEqual((summary["files"], summary["skipped"], summary["patients"]), (2, 2, {"P1"}))
            self.assertEqual(list(summary["series"].values()), [2])
            self.assertEqual(sorted(os.listdir(target)), ["000000.dcm", "000001.dcm"])
            self.assertEqual({n: Path(source, n).read_bytes() for n in files}, files)
            with self.assertRaisesRegex(ValueError, "no CT image with Rescale Type 'US'"):
                C.convert_folder(target, source)  # the converted files are HU

    def test_thresholds(self):
        self.assertEqual(C.parse_thresholds("40, 120; 230, 330, 700"), [40, 120, 230, 330, 700])
        for bad in ("1, 2, 3, 4", "5, 4, 6, 7, 8", "1, 2, 3, 4, 5000", "a, b, c, d, e"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                C.parse_thresholds(bad)


class RayStationStepsTest(unittest.TestCase):
    def test_import_then_imaging_system_and_density_table(self):
        calls, exams = [], {"Planning": None}

        class Info:
            def __init__(self, name):
                self.name = name

            def SetImagingSystemReference(self, **kw):
                calls.append(("system", self.name, kw))

            def SetCtToDensityTableForCbctImage(self, **kw):
                calls.append(("thresholds", self.name, kw))

            def CopyCtToDensityTableFromAnotherCbctImage(self, **kw):
                calls.append(("copy", self.name, kw))

        class Exams(dict):
            def __iter__(self):
                return iter(SimpleNamespace(Name=n, EquipmentInfo=Info(n)) for n in list(self.keys()))

            def __getitem__(self, name):
                return SimpleNamespace(Name=name, EquipmentInfo=Info(name))

        case = SimpleNamespace(CaseName="Case 1", Examinations=Exams(exams))

        def import_data(**kw):
            calls.append(("import", kw["CaseName"], kw["AllowMismatchingPatientID"], len(kw["SeriesOrInstances"])))
            case.Examinations["CBCT 1"] = None

        patient = SimpleNamespace(Save=lambda: calls.append(("save",)), ImportDataFromPath=import_data)
        patient_db = SimpleNamespace(
            QueryPatientsFromPath=lambda Path, SearchCriterias: [dict(SearchCriterias)],
            QueryStudiesFromPath=lambda Path, SearchCriterias: [{"StudyInstanceUID": "1.2.3.7"}],
            QuerySeriesFromPath=lambda Path, SearchCriterias: [{"SeriesInstanceUID": "2.25.1", "Modality": "CT"},
                                                              {"SeriesInstanceUID": "1.2.9", "Modality": "CT"}])
        summary = {"patients": {"P1"}, "series": {"2.25.1": 3}}
        names, _ = C.import_series(patient, case, "folder", summary, patient_db, True)
        C.set_density(case, names, "MedCom CBCT", thresholds=[40, 120, 230, 330, 700])
        C.set_density(case, names, "MedCom CBCT", copy_from="CBCT 0")
        self.assertEqual(calls, [("save",), ("import", "Case 1", True, 1),
                                 ("system", "CBCT 1", {"ImagingSystemName": "MedCom CBCT"}),
                                 ("thresholds", "CBCT 1", {"DensityThresholds": [40, 120, 230, 330, 700]}),
                                 ("system", "CBCT 1", {"ImagingSystemName": "MedCom CBCT"}),
                                 ("copy", "CBCT 1", {"FromExaminationName": "CBCT 0"})])
        with self.assertRaisesRegex(RuntimeError, "found 0 of the 1 converted series"):
            C.import_series(patient, case, "folder", {"patients": {"P1"}, "series": {"2.25.7": 1}}, patient_db,
                            False)

    def test_imaging_systems_and_existing_density_tables(self):
        pairs = [SimpleNamespace(Key="CBCT B", Value=0), SimpleNamespace(Key="CBCT A", Value=0)]
        self.assertEqual(C.cbct_systems(SimpleNamespace(GetCbctImagingSystemsNameAndCommissionTime=lambda: pairs)),
                         ["CBCT A", "CBCT B"])
        self.assertEqual(C.cbct_systems(SimpleNamespace(GetCbctImagingSystemsNameAndCommissionTime=lambda: {"X": 0})),
                         ["X"])

        def refused():
            raise RuntimeError("not a CBCT image")

        exams = [SimpleNamespace(Name="CT", GetDensityThresholdsForCbctImage=refused),
                 SimpleNamespace(Name="CBCT 0", GetDensityThresholdsForCbctImage=lambda: {"b": 120, "a": 40, "c": 230,
                                                                                          "d": 330, "e": 700})]
        self.assertEqual(C.density_tables(SimpleNamespace(Examinations=exams)), {"CBCT 0": [40, 120, 230, 330, 700]})


if __name__ == "__main__":
    unittest.main()
