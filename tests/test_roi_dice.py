"""Supplemental same-grid binary Dice contract (no clinical equivalence)."""
import unittest

from rs_emulator import Session, UnsupportedAPIError
from rs_emulator.contracts import catalog


class SyntheticDiceTests(unittest.TestCase):
    def setUp(self):
        self.session = Session.synthetic(
            grid={"shape": [1, 1, 4]},
            rois=[{"name": "A", "mask": [[[1, 1, 1, 0]]]},
                  {"name": "B", "mask": [[[0, 0, 1, 1]]]},
                  {"name": "C", "mask": [[[0, 0, 0, 1]]]},
                  {"name": "Fractional", "mask": [[[1, 0.5, 0, 0]]]},
                  {"name": "Empty", "mask": "empty"}],
        )
        self.ss = self.session.current["BeamSet"].DependentSubStructureSet

    def compare(self, left, right, distances=False):
        return self.ss.ComparisonOfRoiGeometries(
            RoiA=left, RoiB=right, ComputeDistanceToAgreementMeasures=distances)

    def test_partial_overlap_is_symmetric_and_does_not_invent_other_metrics(self):
        self.assertEqual(self.compare("A", "B"), {"DiceSimilarityCoefficient": 0.4})
        self.assertEqual(self.compare("B", "A"), {"DiceSimilarityCoefficient": 0.4})
        self.assertEqual(self.compare("A", "C"), {"DiceSimilarityCoefficient": 0.0})
        self.assertEqual(self.compare("B", "B"), {"DiceSimilarityCoefficient": 1.0})
        self.assertEqual(self.session.trace[-1]["status"], "ok")

    def test_unknown_unsupported_and_uncaptured_remain_explicit(self):
        # the probe's census (2026-11-27) met the method the external examples showed, with their arguments
        self.assertEqual(catalog()["types"]["StructureSet"]["methods"]["ComparisonOfRoiGeometries"]["parameters"],
                         ["RoiA", "RoiB", "ComputeDistanceToAgreementMeasures"])
        for left, right, distances in (("A", "B", True), ("A", "Fractional", False),
                                       ("Empty", "A", False)):
            with self.subTest(left=left, right=right), self.assertRaises(UnsupportedAPIError):
                self.compare(left, right, distances)
        with self.assertRaises(TypeError):
            self.compare("A", "B", 0)
        with self.assertRaises(KeyError):
            self.compare("A", "Unknown")
