"""Synthetic cGy arrays; explicit grid and weighted step-DVH conventions."""
import numpy as np

from .core import APIObject, Collection, DoseUnavailableError, Node, Point, point


class Grid:
    def __init__(self, shape=(3, 4, 5), corner=None, spacing=None):
        if len(shape) != 3 or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in shape):
            raise ValueError("Grid shape must be three positive integers in z,y,x order")
        self.shape = tuple(shape)
        self.corner = point(corner or {"x": -1.25, "y": -2.0, "z": -2.25})
        self.spacing = point(spacing or {"x": 0.5, "y": 1.0, "z": 1.5})
        if any(v <= 0 for v in self.spacing.values()):
            raise ValueError("Voxel sizes must be positive")

    def record(self):
        z, y, x = self.shape
        return Node(NrVoxels=Point(x=x, y=y, z=z), Corner=self.corner.copy(),
                    VoxelSize=self.spacing.copy(), FrameOfReference="SYNTHETIC-FOR")

    def coordinates(self):
        axes = [self.corner[a] + (np.arange(n) + 0.5) * self.spacing[a]
                for a, n in zip("zyx", self.shape)]
        return np.meshgrid(*axes, indexing="ij")


class Dose(APIObject):
    def __init__(self, session, case, examination, api_type="FractionDose", beam_set=None, data=None):
        self._api_type = api_type
        self._case = case
        self._examination = examination
        self._beam_set = beam_set
        self._grid = session.grid
        self._data = None
        self._valid = False
        super().__init__(session, Name="", InDoseGrid=self._grid.record(),
                         DoseValues=None, BeamDoses=Collection(key=lambda d: d.ForBeam.Name), ForBeamSet=beam_set,
                         OnDensity=Node(FromExamination=examination), PerturbedDoseProperties=None)
        if data is not None:
            self._assign(data)

    def _assign(self, values):
        array = np.array(values, dtype=np.float64, copy=True)
        if array.shape != self._grid.shape or not np.isfinite(array).all():
            raise ValueError("Dose values must be a finite z,y,x array matching the dose grid")
        if np.any(array < 0):
            raise ValueError("Negative synthetic dose is unsupported")
        array.setflags(write=False)
        self._data, self._valid = array, True
        self._set("DoseValues", Node(DoseData=array,
                                   AlgorithmProperties=Node(DoseAlgorithm="SyntheticArray"),
                                   PhysicalData=None))

    def _invalidate(self):
        self._valid = False
        self._set("DoseValues", None)

    def _require(self):
        if not self._valid or self._data is None:
            raise DoseUnavailableError("Dose is missing or invalidated by an edit; ComputeDose has no physics backend")
        return self._data

    def _weights(self, roi_name):
        structure_set = self._case.PatientModel.StructureSets[self._examination.Name]
        geometry = structure_set.RoiGeometries[roi_name]
        return np.zeros(self._grid.shape) if geometry._mask is None else geometry._mask

    def _sample(self, position, frame):
        data = self._require()
        if frame != self._examination.EquipmentInfo.FrameOfReference:
            raise ValueError("Frame of reference does not match the synthetic dose")
        position = point(position)
        lower, upper, fractions = [], [], []
        for axis, n in zip("zyx", data.shape):
            index = (position[axis] - self._grid.corner[axis]) / self._grid.spacing[axis] - 0.5
            if index < -1e-10 or index > n - 1 + 1e-10:
                raise ValueError("Point is outside the supported voxel-center interpolation domain")
            index = min(max(index, 0.0), n - 1)
            lo = int(np.floor(index))
            lower.append(lo)
            upper.append(min(lo + 1, n - 1))
            fractions.append(index - lo)
        result = 0.0
        for iz in (0, 1):
            for iy in (0, 1):
                for ix in (0, 1):
                    bits = (iz, iy, ix)
                    indices = tuple(upper[d] if bits[d] else lower[d] for d in range(3))
                    weight = np.prod([fractions[d] if bits[d] else 1 - fractions[d] for d in range(3)])
                    result += data[indices] * weight
        return float(result)

    def _api_InterpolateDoseInPoint(self, *, Point, PointFrameOfReference):
        return self._sample(Point, PointFrameOfReference)

    def _api_InterpolateDoseInPoints(self, *, Points, PointsFrameOfReference):
        return np.array([self._sample(p, PointsFrameOfReference) for p in Points])

    def _api_GetDoseStatistic(self, *, RoiName, DoseType):
        data, weights = self._require(), self._weights(RoiName)
        if DoseType not in ("Average", "Min", "Max"):
            raise ValueError("DoseType must be Average, Min or Max")
        selected = weights > 0
        if not np.any(selected):
            return 0.0
        if DoseType == "Average":
            return float(np.sum(data * weights) / np.sum(weights))
        return float(np.min(data[selected]) if DoseType == "Min" else np.max(data[selected]))

    def _api_GetDoseAtRelativeVolumes(self, *, RoiName, RelativeVolumes):
        values = np.asarray(RelativeVolumes, dtype=float)
        if values.ndim != 1 or not np.isfinite(values).all() or np.any((values < 0) | (values > 1)):
            raise ValueError("RelativeVolumes must be a finite 1-D list in [0,1]")
        data, weights = self._require(), self._weights(RoiName)
        selected = weights > 0
        if not np.any(selected):
            return np.zeros(values.shape)
        doses, mass = data[selected], weights[selected]
        order = np.argsort(-doses, kind="stable")
        doses, mass = doses[order], mass[order]
        cumulative = np.cumsum(mass) / mass.sum()
        indices = np.minimum(np.searchsorted(cumulative, values, side="left"), len(doses) - 1)
        return doses[indices]

    def _api_GetRelativeVolumeAtDoseValues(self, *, RoiName, DoseValues):
        values = np.asarray(DoseValues, dtype=float)
        if values.ndim != 1 or not np.isfinite(values).all():
            raise ValueError("DoseValues must be a finite 1-D list")
        data, weights = self._require(), self._weights(RoiName)
        total = weights.sum()
        return np.array([float(weights[data >= value].sum() / total) if total else 0.0 for value in values])

    def _api_GetDoseGridRoi(self, *, RoiName):
        self._require()
        weights = self._weights(RoiName).ravel()
        indices = np.flatnonzero(weights > 0)
        total = weights.sum()
        return Node(RoiVolumeDistribution=Node(
            VoxelIndices=indices, RelativeVolumes=weights[indices] / total if total else np.array([]),
            TotalVolume=float(total * np.prod(list(self._grid.spacing.values())))))

    def _api_GetCoordinateOfMaxDose(self):
        index = np.unravel_index(np.argmax(self._require()), self._grid.shape)
        return point({a: self._grid.corner[a] + (i + 0.5) * self._grid.spacing[a] for a, i in zip("zyx", index)})

    def _api_SetDoseValues(self, *, Dose, CalculationInfo="", DoseAlgorithm="Undefined",
                          DoseUncertainties=None, ParticleEnergySpectraDose=None,
                          DoseAveragedLet=None, DoseAveragedAlpha=None, DoseAveragedSqrtBeta=None):
        if any(x is not None for x in (DoseUncertainties, ParticleEnergySpectraDose, DoseAveragedLet,
                                      DoseAveragedAlpha, DoseAveragedSqrtBeta)):
            raise NotImplementedError("Only dose values are supported; extra physical arrays are not implemented")
        values = np.asarray(Dose, dtype=float)
        if values.ndim != 1 or values.size != np.prod(self._grid.shape):
            raise ValueError("Dose must be a flat x-fastest array with one value per voxel")
        self._assign(values.reshape(self._grid.shape))
        if self._beam_set is not None:
            self._session._update_total(self._beam_set._plan)
