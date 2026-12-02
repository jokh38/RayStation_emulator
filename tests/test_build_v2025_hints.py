"""tools/build_v2025_hints.py on a hand-made raystation.v2025 stub."""
import importlib.util
import unittest
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "build_v2025_hints", Path(__file__).resolve().parents[1] / "tools" / "build_v2025_hints.py")
tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tool)

STUB = '''
from abc import ABC, abstractmethod
class RadiationSet(ABC):
    class __ComputeDoseArgs__(TypedDict):
        RunEntryValidation: NotRequired[bool]

    @abstractmethod
    def ComputeDose(self, **kw: Unpack[__ComputeDoseArgs__]) -> None:
        ...

    class __CreatePBSIonBeamArgs__(TypedDict):
        SnoutId: str
        Name: Required[str]
        GantryAngle: NotRequired[float]

    @abstractmethod
    def CreatePBSIonBeam(self, **kw: Unpack[__CreatePBSIonBeamArgs__]) -> IonBeam:
        ...
'''
CONTRACTS = {"types": {"BeamSet": {"methods": {
    "ComputeDose": {"parameters": ["ComputeBeamDoses", "DoseAlgorithm"]},
    "CreatePBSIonBeam": {"parameters": ["SnoutId", "Name", "GantryAngle"]},
    "GetStructureSet": {"parameters": []}}}}}


class BuildTests(unittest.TestCase):
    def test_hints_only_for_the_same_argument_names(self):
        probe = {"probed": "2026-11-27T18:29:20", "hints": {"python": {"packages": [["raystation.v2025", "17.0.0.0"]]}},
                 "sources": {"raystation/v2025/typing/generated/RadiationSet.py": STUB,
                             "raystation/v2025/research/typing/generated/RadiationSet.py": "x = (",
                             "connect/connect_cpython.py": "x = 1"}}
        hints = tool.build(probe, CONTRACTS)
        beam_set = hints["types"]["BeamSet"]
        self.assertEqual(beam_set["CreatePBSIonBeam"], {
            "status": "same", "v2025_classes": ["RadiationSet"], "returns": "IonBeam", "arguments": {
                "SnoutId": {"required": True, "type": "str"}, "Name": {"required": True, "type": "str"},
                "GantryAngle": {"required": False, "type": "float"}}})
        self.assertEqual(beam_set["ComputeDose"], {"status": "different", "v2025_classes": ["RadiationSet"],
                                                   "added_in_v2025": ["RunEntryValidation"],
                                                   "missing_in_v2025": ["ComputeBeamDoses", "DoseAlgorithm"]})
        self.assertEqual(beam_set["GetStructureSet"], {"status": "absent"})
        self.assertEqual((hints["source"]["package"], hints["source"]["stub_files"]), ("raystation.v2025 17.0.0.0", 1))
        with self.assertRaises(SystemExit):  # a probe from before raystation.v2025 was read
            tool.build({"sources": {}}, CONTRACTS)


if __name__ == "__main__":
    unittest.main()
