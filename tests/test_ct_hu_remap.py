"""Offline checks for scripts/rs_ct_hu_remap.py: the stdlib DICOM pixel rewrite on hand-built files."""
import importlib.util
import struct
import tempfile
import unittest
from array import array
from pathlib import Path

from rs_emulator import Session

ROOT = Path(__file__).resolve().parents[1]
with Session.synthetic().activate():
    _spec = importlib.util.spec_from_file_location("rs_ct_hu_remap", ROOT / "scripts" / "rs_ct_hu_remap.py")
    assert _spec is not None and _spec.loader is not None
    R = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(R)

LONG = {b"OB", b"OW", b"SQ", b"UN", b"UT"}
OLD = [140, 263, 385, 504, 621, 737, 850, 961, 1071]


def even(value):
    return value + (b"\0" if len(value) % 2 else b"")


def element(tag, vr, value, explicit, length=None):
    value = even(value)
    n = len(value) if length is None else length
    if explicit and tag[0] != 0xFFFE:
        if vr in LONG:
            return struct.pack("<HH2sHI", tag[0], tag[1], vr, 0, n) + value
        return struct.pack("<HH2sH", tag[0], tag[1], vr, n) + value
    return struct.pack("<HHI", tag[0], tag[1], n) + value


def nested_sequence(explicit):
    """An undefined-length sequence holding an undefined-length item with a nested undefined-length sequence."""
    inner_item = element((0xFFFE, 0xE000), None, element((0x0008, 0x1155), b"UI", b"1.2.3", explicit), explicit)
    inner = (element((0x0008, 0x1140), b"SQ", b"", explicit, R.UNDEFINED) + inner_item
             + struct.pack("<HHI", 0xFFFE, 0xE0DD, 0))
    item = (struct.pack("<HHI", 0xFFFE, 0xE000, R.UNDEFINED) + element((0x0008, 0x1150), b"UI", b"1.2.4", explicit)
            + inner + struct.pack("<HHI", 0xFFFE, 0xE00D, 0))
    return element((0x0008, 0x1115), b"SQ", b"", explicit, R.UNDEFINED) + item + struct.pack("<HHI", 0xFFFE, 0xE0DD, 0)


def ct_file(hu, explicit=True, signed=False, modality=b"CT", intercept=None):
    """Bytes of a one-slice DICOM file with the CT numbers hu (list)."""
    intercept = (0 if signed else -1024) if intercept is None else intercept
    syntax = (R.EXPLICIT_LE if explicit else R.IMPLICIT_LE).encode()
    meta = (element((0x0002, 0x0001), b"OB", b"\0\1", True) + element((0x0002, 0x0002), b"UI", b"1.2.840.10008.5.1.4.1.1.2", True)
            + element((0x0002, 0x0003), b"UI", b"1.2.5", True) + element((0x0002, 0x0010), b"UI", syntax, True))
    meta = element((0x0002, 0x0000), b"UL", struct.pack("<I", len(meta)), True) + meta
    pixels = array("h" if signed else "H", [int(v - intercept) for v in hu]).tobytes()
    data = (element((0x0008, 0x0060), b"CS", modality, explicit) + nested_sequence(explicit)
            + element((0x0028, 0x0100), b"US", struct.pack("<H", 16), explicit)
            + element((0x0028, 0x0103), b"US", struct.pack("<H", int(signed)), explicit)
            + element((0x0028, 0x1052), b"DS", str(intercept).encode(), explicit)
            + element((0x0028, 0x1053), b"DS", b"1", explicit)
            + element((0x7FE0, 0x0010), b"OW", pixels, explicit))
    return bytearray(b"\0" * 128 + b"DICM" + meta + data)


def hu_of(buf):
    found = R.top_elements(buf)
    value, length = found[R.PIXELS]
    signed = struct.unpack_from("<H", buf, found[R.PIXREP][0])[0] == 1
    pixels = array("h" if signed else "H")
    pixels.frombytes(bytes(buf[value:value + length]))
    return [v + float(R.text_value(buf, found, R.INTERCEPT)) for v in pixels]


class RemapTest(unittest.TestCase):
    mapping = R.parse_map(R.DEFAULT_MAP)
    hu = [-1000, 0, 0] + [v for v in OLD for _ in range(3)] + [141, 139]

    def test_default_map_is_the_r2_table(self):
        self.assertEqual(self.mapping, dict(zip(map(float, OLD), (122.0, 244.0, 366.0, 488.0, 610.0, 732.0, 848.0,
                                                                 954.0, 1061.0))))

    def test_rewrite_explicit_implicit_signed_unsigned(self):
        expected = [-1000, 0, 0] + [self.mapping[v] for v in OLD for _ in range(3)] + [141, 139]
        for explicit in (True, False):
            for signed in (False, True):
                with self.subTest(explicit=explicit, signed=signed):
                    buf = ct_file(self.hu, explicit, signed)
                    size = len(buf)
                    counts = R.remap_pixels(buf, self.mapping)
                    self.assertEqual(counts, {float(v): 3 for v in OLD})
                    self.assertEqual(hu_of(buf), expected)
                    self.assertEqual(len(buf), size)

    def test_tolerance_takes_neighbours(self):
        buf = ct_file(self.hu)
        counts = R.remap_pixels(buf, {140.0: 122.0}, tolerance=1)
        self.assertEqual(counts, {140.0: 5})
        self.assertEqual(hu_of(buf)[-2:], [122, 122])

    def test_missing_value_counts_zero_and_changes_nothing(self):
        buf = ct_file([0, 5, 7])
        before = bytes(buf)
        self.assertEqual(R.remap_pixels(buf, {140.0: 122.0}), {140.0: 0})
        self.assertEqual(bytes(buf), before)

    def test_other_modality_and_non_dicom_are_skipped(self):
        self.assertIsNone(R.remap_pixels(ct_file(self.hu, modality=b"MR"), self.mapping))
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.dcm").write_bytes(ct_file(self.hu))
            Path(folder, "b.dcm").write_bytes(ct_file(self.hu, explicit=False, signed=True))
            Path(folder, "notes.txt").write_bytes(b"x" * 200)
            totals, files = R.remap_folder(folder, self.mapping)
            self.assertEqual((totals, files), ({float(v): 6 for v in OLD}, 2))
            self.assertEqual(hu_of(bytearray(Path(folder, "a.dcm").read_bytes()))[3], 122)

    def test_unsupported_files_are_refused(self):
        buf = ct_file(self.hu)
        at = buf.find(R.EXPLICIT_LE.encode())
        buf[at:at + 19] = b"1.2.840.10008.1.2.2"  # explicit big endian
        with self.assertRaisesRegex(ValueError, "not supported"):
            R.remap_pixels(buf, self.mapping)
        with self.assertRaisesRegex(ValueError, "does not fit"):
            R.remap_pixels(ct_file(self.hu), {140.0: -2000.0})

    def test_copy_name(self):
        self.assertEqual(R.copy_name("CT1", ["CT1"]), "CT1-HUremap")
        self.assertEqual(R.copy_name("CT1", ["CT1", "CT1-HUremap"]), "CT1-HUremap 2")


if __name__ == "__main__":
    unittest.main()
