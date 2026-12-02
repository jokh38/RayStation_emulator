"""Known synthetic ROI and static photon read cases, never used clinically."""
import unittest

import numpy as np

from rs_emulator import DoseUnavailableError, Session, UnsupportedAPIError


class RoiVoxelTests(unittest.TestCase):
    def setUp(self):
        self.session = Session.synthetic(
            grid={"shape": [2, 3, 4],
                  "corner": {"x": 2.0, "y": -4.0, "z": 10.0},
                  "spacing": {"x": 0.5, "y": 2.0, "z": 3.0}},
            rois=[{"name": "Target", "type": "Ptv",
                   "mask": [[[0, 0, 0, 0], [0, 0.5, 1, 0], [0, 0, 0, 0]],
                            [[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0.25]]]},
                  {"name": "Empty"}],
        )
        ss = self.session.current["BeamSet"].DependentSubStructureSet
        self.roi = ss.RoiGeometries["Target"]
        self.empty = ss.RoiGeometries["Empty"]

    def test_bounding_box_uses_voxel_edges(self):
        lower, upper = self.roi.GetBoundingBox()
        self.assertEqual(dict(lower), {"x": 2.5, "y": -2, "z": 10})
        self.assertEqual(dict(upper), {"x": 4.0, "y": 2, "z": 16})
        self.assertEqual(self.session.trace[-1]["status"], "ok")
        with self.assertRaisesRegex(ValueError, "no geometry"):
            self.empty.GetBoundingBox()
        self.assertEqual(self.session.trace[-1]["status"], "error")

    def test_native_grid_preserves_x_fastest_and_occupancy(self):
        grid = self.session.grid.record()
        actual = self.roi.GetRoiGeometryAsVoxels(
            Corner=grid.Corner, VoxelSize=grid.VoxelSize, NrVoxels=grid.NrVoxels)
        expected = np.zeros(24, dtype=np.uint8)
        expected[[5, 6, 23]] = [128, 255, 64]
        self.assertEqual(actual.dtype, np.uint8)
        np.testing.assert_array_equal(actual, expected)
        actual[5] = 0
        np.testing.assert_array_equal(self.roi.GetRoiGeometryAsVoxels(
            Corner=grid.Corner, VoxelSize=grid.VoxelSize, NrVoxels=grid.NrVoxels), expected)

    def test_regrids_and_zero_fills_outside(self):
        kwargs = {"Corner": {"x": 2.25, "y": -2, "z": 10},
                      "VoxelSize": {"x": 0.5, "y": 2, "z": 3}, "NrVoxels": {"x": 5, "y": 1, "z": 1}}
        np.testing.assert_array_equal(self.roi.GetRoiGeometryAsVoxels(**kwargs), [128, 255, 0, 0, 0])
        np.testing.assert_array_equal(self.empty.GetRoiGeometryAsVoxels(**kwargs), [0] * 5)

    def test_invalid_requests_fail_before_allocation(self):
        g = self.session.grid.record()
        for dims in ({"x": True, "y": 4, "z": 4}, {"x": 4.0, "y": 4, "z": 4},
                     {"x": 0, "y": 4, "z": 4}, {"x": 9999999999, "y": 4, "z": 4}, {"x": 2}):
            with self.subTest(dims=dims), self.assertRaises(ValueError):
                self.roi.GetRoiGeometryAsVoxels(Corner=g.Corner, VoxelSize=g.VoxelSize, NrVoxels=dims)
        with self.assertRaises(ValueError):
            self.roi.GetRoiGeometryAsVoxels(Corner=g.Corner,
                VoxelSize={"x": 0, "y": 4, "z": 4}, NrVoxels=g.NrVoxels)


class StaticPhotonFixtureTests(unittest.TestCase):
    def test_existing_proton_default_remains_separate(self):
        self.assertEqual(Session.synthetic().current["BeamSet"].Modality, "Protons")

    def test_read_only_mlc_fixture_and_snapshot(self):
        session = Session.synthetic(photon_static=True)
        bs = session.current["BeamSet"]
        beam = bs.Beams[0]
        segments = list(beam.Segments)
        machine = session.current["MachineDB"].GetTreatmentMachine(
            machineName=beam.MachineReference.MachineName, lockMode="Read")
        self.assertEqual(bs.Modality, "Photons")
        self.assertEqual(bs.DeliveryTechnique, "SMLC")
        self.assertFalse(bs.EnableDynamicTracking)
        self.assertEqual(machine.CommissionTime, beam.MachineReference.CommissioningTime)
        self.assertEqual(machine.Physics.MlcPhysics.UpperLayer.LeafWidths, beam.UpperLayer.LeafWidths)
        for segment in segments:
            self.assertEqual(len(segment.LeafPositions[0]), len(beam.UpperLayer.LeafWidths))
        self.assertAlmostEqual(sum(segment.RelativeWeight for segment in segments), 1.0)
        self.assertEqual(segments[1].LeafPositions, ((-0.5,) * 4, (0.5,) * 4))
        self.assertEqual(segments[1].JawPositions, (-2.0, 2.0, -2.0, 2.0))
        before = session.snapshot()
        with self.assertRaises(UnsupportedAPIError):
            beam.CreatePBSIonSegment(NominalEnergy=100, SpotPositions=[], SpotWeights=[])
        with self.assertRaises(UnsupportedAPIError):
            segments[0].RemoveEnergyLayer()
        with self.assertRaises(DoseUnavailableError):
            bs.FractionDose.GetDoseStatistic(RoiName="Target", DoseType="Average")
        self.assertEqual(session.snapshot(), before)
