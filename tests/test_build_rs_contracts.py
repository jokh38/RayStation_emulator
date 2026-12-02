import importlib.util
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("build_rs_contracts", _ROOT / "tools" / "build_rs_contracts.py")
assert _SPEC is not None and _SPEC.loader is not None
builder = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(builder)

STUB = '''class Snout(ABC):
    SnoutId: str
    Weight: float
    def Move(self, **kwargs) -> None: ...
    def _hidden(self): ...

class Other(ABC):
    Unrelated: int
'''


def help_text(*lines):
    return "\n".join([" |  Data descriptors defined here:"] + [" |    " + line for line in lines])


def record(path, names, *lines):
    return {"path": path, "seen": 1, "dir": sorted(names), "help": help_text(*lines)}


class CensusContractsTests(unittest.TestCase):
    def probe(self, *types, known=("Name",)):
        return {"python": "3.8.7", "probed": "2026-11-27T19:04:37",
                "objects": {"Plan": {"dir": list(known)}},
                "sources": {"raystation/v2025/typing/x.py": STUB, "raystation/v2025/research/x.py": "class Snout: ..."},
                "census": {"types": list(types)}}

    def test_names_come_from_the_emulator_then_v2025_then_the_path(self):
        found = {tuple(sorted(r["dir"])): r for r in (
            record("Machine:G2.Snouts[0]", {"SnoutId", "Weight", "Move"}),
            record("Machine:G2.Snouts[1].Twin", {"SnoutId", "Weight"}),  # second best for Snout
            record("Case.StructureSets[0]", {"ComparisonOfRoiGeometries", "OnExamination"}),
            record("Beam.UpperLayer", {"Leaf"}), record("Plan.UpperLayer", {"Leaf", "Other"}))}
        names = {info["path"]: info["name"] for info in
                 builder.census_names(found, builder.v2025_members(self.probe()["sources"])).values()}
        self.assertEqual(names, {"Machine:G2.Snouts[0]": "Snout", "Machine:G2.Snouts[1].Twin": "Twin",
                                 "Case.StructureSets[0]": "StructureSet", "Beam.UpperLayer": "UpperLayer",
                                 "Plan.UpperLayer": "UpperLayer_2"})
        self.assertEqual(builder.v2025_members({"raystation/v2025/typing/x.py": STUB})["Snout"],
                         {"SnoutId", "Weight", "Move"})

    def test_contracts_from_census_help_skip_the_captured_types(self):
        probe = self.probe(record("Plan", {"Name"}, "Name (get)"),  # a captured type: its dir() is in objects
                           record("Machine:G2.Snouts[0]", {"SnoutId", "Weight", "Move"},
                                  "SnoutId (get)", "Weight (get/set)", "Holder -> ScriptObject"))
        types = builder.census_contracts([probe, probe])
        self.assertEqual(list(types), ["Snout"])
        self.assertEqual(types["Snout"]["census"], {"path": "Machine:G2.Snouts[0]", "v2025_class": "Snout",
                                                    "match": 1.0})
        self.assertEqual({n: (p["writable"], p["kind"]) for n, p in types["Snout"]["properties"].items()},
                         {"SnoutId": (False, "value"), "Weight": (True, "value"), "Holder": (False, "ScriptObject")})


if __name__ == "__main__":
    unittest.main()
