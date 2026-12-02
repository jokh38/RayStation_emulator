"""Offline checks for scripts/rs_spot_extent.py: per-layer spot extents on the observed fixture."""
import importlib.util
import json
import unittest
from pathlib import Path

from rs_emulator import Session

ROOT = Path(__file__).resolve().parents[1]
OBSERVED = ROOT / "fixtures" / "observed" / "g1_ls_4dct.json"

with Session.synthetic().activate():
    _spec = importlib.util.spec_from_file_location("rs_spot_extent", ROOT / "scripts" / "rs_spot_extent.py")
    assert _spec is not None and _spec.loader is not None
    spot_extent = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(spot_extent)


class LayerExtentsTest(unittest.TestCase):
    def test_fixture_layers_and_one_sided_layer(self):
        fixture = json.loads(OBSERVED.read_text())
        expected = []
        for number, layer in enumerate(fixture["layers"], start=1):
            xs, ys = [p[0] for p in layer["positions"]], [p[1] for p in layer["positions"]]
            expected.append((fixture["beam"]["name"], number, layer["energy"], max(xs), min(xs), max(ys), min(ys)))
        session = Session.from_fixture(OBSERVED)
        with session.activate():
            bs = session.current["BeamSet"]
            assert bs is not None
            iso = bs.GetIsocenterData(Name=bs.Beams[0].Isocenter.Annotation.Name)
            beam = bs.CreatePBSIonBeam(Name="left", IsocenterData=iso)
            beam.CreatePBSIonSegment(NominalEnergy=120, SpotPositions=[{"x": -9.5, "y": 3.1}, {"x": -2.3, "y": -4.7}],
                                     SpotWeights=[1, 1])
            beam.CreatePBSIonSegment(NominalEnergy=110, SpotPositions=[{"x": -1.1, "y": 0.5}], SpotWeights=[1])
            rows = spot_extent.layer_extents(bs)
        self.assertEqual(rows[:len(expected)], expected)
        self.assertEqual(rows[len(expected):], [("left", 1, 120.0, -2.3, -9.5, 3.1, -4.7),
                                                ("left", 2, 110.0, -1.1, -1.1, 0.5, 0.5)])


if __name__ == "__main__":
    unittest.main()
