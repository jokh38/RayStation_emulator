"""Stateful synthetic planning/modeling objects; no clinical services."""
import json
import math
import os
import re
from collections.abc import Mapping

import numpy as np

from .core import (
    APIObject,
    Collection,
    ExpandoDictionary,
    InvalidOperationException,
    Node,
    UnsupportedAPIError,
    finite_number,
    point,
    positive_int,
    rs_time,
)
from .dose import Dose

IDENTITY = {"M%d%d" % (r, c): float(r == c) for r in range(1, 5) for c in range(1, 5)}
EXPORT_MANIFEST = "rs_emulator_export.json"  # what ScriptableDicomExport writes in place of DICOM files


class EquipmentInfo(APIObject):
    """An examination's frame of reference and CT imaging system (its CT-to-density table)."""
    _api_type = "EquipmentInfo"

    def __init__(self, session, frame, system, commissioning_time):
        super().__init__(session, FrameOfReference=frame, ImagingSystemReference=ExpandoDictionary(
            ImagingSystemName=system, CommissioningTime=rs_time(commissioning_time)))

    def _api_SetImagingSystemReference(self, *, ImagingSystemName):
        if ImagingSystemName not in self._session.ct_systems:
            raise ValueError(str(ImagingSystemName) + " is not a commissioned CT imaging system")
        self._set("ImagingSystemReference", ExpandoDictionary(ImagingSystemName=ImagingSystemName,
                                                 CommissioningTime=self._session.ct_systems[ImagingSystemName]))


class Examination(APIObject):
    _api_type = "Examination"
    _writable = frozenset({"Name"})  # settable: tools/probe_rs_setters.py and corpus/local_scripts/copy_CT.py rename examinations

    def __init__(self, session, name="SyntheticCT", patient_position="HFS", frame="SYNTHETIC-FOR",
                 system="Synthetic", commissioning_time=None, case=None, acquired=None):
        self._case = case
        self._acquired = rs_time(acquired)
        super().__init__(session, Name=name, PatientPosition=patient_position,
                         EquipmentInfo=EquipmentInfo(session, frame, system, commissioning_time))

    def _write_Name(self, value):
        if not isinstance(value, str) or not value:
            raise ValueError("An examination name must be a nonempty string")
        if self._case is not None and any(e is not self and e.Name == value for e in self._case.Examinations):
            raise ValueError("An examination named " + value + " already exists")
        self._set("Name", value)

    def _api_GetAcquisitionDataFromDicom(self):
        return {"StudyModule": {"StudyID": "SYNTHETIC"}}

    def _api_GetExaminationDateTime(self):
        """The fixture's acquisition time as a System.DateTime, None without one (the help: "or null otherwise")."""
        return self._acquired


class PrescriptionDoseReference(APIObject):
    _api_type = "PrescriptionDoseReference"

    def __init__(self, session, structure, kind, dose, volume, level):
        super().__init__(session, OnStructure=structure, PrescriptionType=kind, DoseValue=dose, DoseVolume=volume,
                         RelativePrescriptionLevel=level)


class Prescription(APIObject):
    """A beam set's prescription; the first reference added becomes primary (AddRoiPrescriptionDoseReference help).
    RayStation has PrescriptionDoseReferences, not DosePrescriptions (tools/probe_ambiguous.py, 2026-11-24)."""
    _api_type = "Prescription"

    def __init__(self, session):
        references = Collection(key=lambda r: r.OnStructure.Name)
        super().__init__(session, PrimaryPrescriptionDoseReference=None, PrescriptionDoseReferences=references)

    def _add(self, reference):
        self.PrescriptionDoseReferences._add(reference, allow_duplicate=True)
        if self.PrimaryPrescriptionDoseReference is None:
            self._set("PrimaryPrescriptionDoseReference", reference)


def _number_writer(name):
    def write(self, value):
        self._set(name, finite_number(value, name))
    return write


class DoseFunctionParameters(APIObject):
    _api_type = "DoseFunctionParameters"
    _writable = frozenset({"DoseLevel", "PercentVolume", "EudParameterA", "Weight"})
    _write_DoseLevel, _write_PercentVolume = _number_writer("DoseLevel"), _number_writer("PercentVolume")
    _write_EudParameterA, _write_Weight = _number_writer("EudParameterA"), _number_writer("Weight")


class DoseFallOffParameters(APIObject):
    """Members as tools/probe_ambiguous.py listed them in RayStation (2026-11-24)."""
    _api_type = "DoseFallOffParameters"
    _writable = frozenset({"HighDoseLevel", "LowDoseLevel", "LowDoseDistance", "AdaptToTargetDoseLevels", "Weight",
                           "PenaltyType", "RelativeLowDoseWeight", "Smoothness", "VicinityExponent"})
    _write_HighDoseLevel, _write_LowDoseLevel = _number_writer("HighDoseLevel"), _number_writer("LowDoseLevel")
    _write_LowDoseDistance, _write_Weight = _number_writer("LowDoseDistance"), _number_writer("Weight")
    _write_RelativeLowDoseWeight = _number_writer("RelativeLowDoseWeight")
    _write_Smoothness, _write_VicinityExponent = _number_writer("Smoothness"), _number_writer("VicinityExponent")

    def _write_PenaltyType(self, value):
        if not isinstance(value, str):
            raise TypeError("PenaltyType must be text (RayStation showed 'Dose')")
        self._set("PenaltyType", value)

    def _write_AdaptToTargetDoseLevels(self, value):
        if not isinstance(value, bool):
            raise TypeError("AdaptToTargetDoseLevels must be boolean")
        self._set("AdaptToTargetDoseLevels", value)


class UniformityConstraintParameters(APIObject):
    _api_type = "UniformityConstraintParameters"
    _writable = frozenset({"PercentStdDeviation", "Weight"})
    _write_PercentStdDeviation, _write_Weight = _number_writer("PercentStdDeviation"), _number_writer("Weight")


DOSE_FUNCTIONS = ("MinDose", "MaxDose", "MinDvh", "MaxDvh", "UniformDose", "MinEud", "MaxEud", "TargetEud")


def dose_function_parameters(session, kind):
    """New parameters of an optimization function of kind. The starting values are emulator conventions (RayStation's
    are not recorded); a TargetEud function reports FunctionType UniformEud, as RaySearch's copy example expects."""
    if kind in DOSE_FUNCTIONS:
        values = {"FunctionType": "UniformEud" if kind == "TargetEud" else kind, "DoseLevel": 0.0, "Weight": 1.0}
        if "Dvh" in kind:
            values["PercentVolume"] = 0.0
        if "Eud" in kind:
            values["EudParameterA"] = 1.0
        return DoseFunctionParameters(session, **values)
    if kind == "DoseFallOff":
        return DoseFallOffParameters(session, HighDoseLevel=0.0, LowDoseLevel=0.0, LowDoseDistance=1.0,
                                     AdaptToTargetDoseLevels=False, Weight=1.0, PenaltyType="Dose",
                                     RelativeLowDoseWeight=1.0, Smoothness=0.0, VicinityExponent=1.0)
    if kind == "UniformityConstraint":
        return UniformityConstraintParameters(session, PercentStdDeviation=0.0, Weight=1.0)
    raise UnsupportedAPIError("Optimization function " + str(kind) + " is not emulated")


class OptimizationFunction(APIObject):
    _api_type = "OptimizationFunction"


class PlanOptimization(APIObject):
    """One beam set's optimization problem: objective constituents and constraints are only stored; no optimizer."""
    _api_type = "PlanOptimization"

    def __init__(self, session, beam_set):
        self._beam_set = beam_set
        super().__init__(session, OptimizedBeamSets=Collection([beam_set], key=lambda b: b.DicomPlanLabel),
                         Objective=None, Constraints=Collection(key=lambda f: f._object_id),
                         AutoScaleToPrescription=False)

    def _api_AddOptimizationFunction(self, *, FunctionType, RoiName, IsConstraint=False, IsRobust=False,
                                     RestrictAllBeamsIndividually=False, RestrictToBeams=None, RestrictToBeamSet=None,
                                     UseRbeDose=None):
        """RestrictAllBeamsIndividually is stored as UseBeamSpecificForAllBeams, the member RayStation lists
        (tools/probe_ambiguous.py, 2026-11-24; the pairing is read from the names). RayStation refuses it without
        RestrictToBeamSet and passes both itself, RestrictToBeamSet the beam set's label (RayStation log
        2026-11-25). No member shows the other restrictions or RBE/physical dose, so these are refused."""
        if RestrictAllBeamsIndividually and RestrictToBeamSet is None:
            raise ValueError("It is not allowed to restrict to all beams individually without restricting to beam set")
        if RestrictToBeamSet is not None and not RestrictAllBeamsIndividually:
            raise UnsupportedAPIError("A restriction to a beam set alone is not emulated: how RayStation stores it is "
                                      "not recorded")
        if RestrictToBeamSet is not None and RestrictToBeamSet not in [b.DicomPlanLabel for b in self.OptimizedBeamSets]:
            raise ValueError("RestrictToBeamSet %r is not a beam set of this optimization" % RestrictToBeamSet)
        if RestrictToBeams is not None or UseRbeDose is not None:
            raise UnsupportedAPIError("Beam restrictions and RBE/physical dose of functions are not emulated: how "
                                      "RayStation stores them is not recorded")
        roi = self._beam_set._plan._case.PatientModel.RegionsOfInterest[RoiName]
        function = OptimizationFunction(self._session, ForRegionOfInterest=roi, UseRobustness=bool(IsRobust),
                                        UseBeamSpecificForAllBeams=bool(RestrictAllBeamsIndividually),
                                        DoseFunctionParameters=dose_function_parameters(self._session, FunctionType))
        if IsConstraint:
            self.Constraints._add(function)
        else:
            if self.Objective is None:
                self._set("Objective", Node(ConstituentFunctions=Collection(key=lambda f: f._object_id)))
            self.Objective.ConstituentFunctions._add(function)
        return function


class PoiGeometry(APIObject):
    _api_type = "PoiGeometry"
    # Point is "(get)" in the help (probe census, 2026-11-27), yet corpus/RS_scripts_ex/plan_gen.py assigns it (lines 229
    # and 2025), as scripts commonly do to move a POI.
    _observed_writable = frozenset({"Point"})

    def __init__(self, session, poi, coordinates=None):
        super().__init__(session, OfPoi=poi, Point=point(coordinates) if coordinates is not None else None)

    def _write_Point(self, value):
        self._set("Point", point(value) if value is not None else None)


class StructureSet(APIObject):
    _api_type = "StructureSet"

    def __init__(self, session, examination):
        super().__init__(session, OnExamination=examination,
                         RoiGeometries=Collection(key=lambda g: g.OfRoi.Name),
                         PoiGeometries=Collection(key=lambda g: g.OfPoi.Name))


    def _api_ComparisonOfRoiGeometries(self, *, RoiA, RoiB, ComputeDistanceToAgreementMeasures):
        """Synthetic binary overlap only; deliberately not the full native result."""
        if not isinstance(ComputeDistanceToAgreementMeasures, bool):
            raise TypeError("ComputeDistanceToAgreementMeasures must be boolean")
        if ComputeDistanceToAgreementMeasures:
            raise UnsupportedAPIError("Surface and distance metrics are not implemented")
        for name in (RoiA, RoiB):
            if not isinstance(name, str) or not name:
                raise ValueError("ROI names must be nonempty strings")
        a, b = (self.RoiGeometries[name]._mask for name in (RoiA, RoiB))
        if a is None or b is None or not np.any(a) or not np.any(b):
            raise UnsupportedAPIError("Empty ROI comparison semantics are not verified")
        if any(np.any((mask != 0) & (mask != 1)) for mask in (a, b)):
            raise UnsupportedAPIError("Fractional ROI comparison semantics are not verified")
        overlap = np.count_nonzero(a.astype(bool) & b.astype(bool))
        return {"DiceSimilarityCoefficient": 2.0 * overlap / (np.count_nonzero(a) + np.count_nonzero(b))}


class RoiGeometry(APIObject):
    _api_type = "RoiGeometry"

    def __init__(self, session, roi):
        self._mask = None
        super().__init__(session, OfRoi=roi, PrimaryShape=None)

    def _assign_mask(self, values):
        mask = np.array(values, dtype=float, copy=True)
        if mask.shape != self._session.grid.shape or not np.isfinite(mask).all() or np.any((mask < 0) | (mask > 1)):
            raise ValueError("ROI occupancy must match the grid and lie in [0,1]")
        mask.setflags(write=False)
        self._mask = mask
        self._set("PrimaryShape", Node(Representation="SyntheticVoxelOccupancy") if np.any(mask) else None)

    def _api_HasContours(self):
        return self._mask is not None and bool(np.any(self._mask))

    def _api_GetBoundingBox(self):
        """Bounds of occupied voxel cells, not bounds of voxel centers."""
        if not self._api_HasContours():
            raise ValueError("ROI has no geometry")
        grid = self._session.grid
        occupied = self._mask > 0
        lower, upper = {}, {}
        for i, axis in enumerate("zyx"):
            indices = np.flatnonzero(occupied.any(axis=tuple(j for j in range(3) if j != i)))
            lower[axis] = grid.corner[axis] + int(indices[0]) * grid.spacing[axis]
            upper[axis] = grid.corner[axis] + (int(indices[-1]) + 1) * grid.spacing[axis]
        return point(lower), point(upper)

    def _api_GetRoiGeometryAsVoxels(self, *, Corner, VoxelSize, NrVoxels):
        """Sample synthetic occupancy at destination centers; return flat uint8, x fastest."""
        corner, spacing = point(Corner), point(VoxelSize)
        if any(v <= 0 for v in spacing.values()):
            raise ValueError("VoxelSize must be positive")
        if not isinstance(NrVoxels, Mapping) or set(NrVoxels) != set("xyz"):
            raise ValueError("NrVoxels must contain exactly xyz")
        shape = tuple(positive_int(NrVoxels[a], "NrVoxels." + a) for a in "zyx")
        if any(n > 16_000_000 for n in shape) or shape[0] * shape[1] * shape[2] > 16_000_000:
            raise ValueError("Synthetic ROI voxel request exceeds 16000000 cells")
        if any(not np.isfinite(corner[a] + n * spacing[a]) for a, n in zip("zyx", shape)):
            raise ValueError("Destination voxel grid extent must be finite")

        result = np.zeros(shape, dtype=np.uint8)
        if self._mask is None:
            return result.ravel()
        grid = self._session.grid
        dest, source = [], []
        for axis, n, length in zip("zyx", shape, grid.shape):
            centers = corner[axis] + (np.arange(n, dtype=float) + 0.5) * spacing[axis]
            lo, step = grid.corner[axis], grid.spacing[axis]
            indices = np.flatnonzero((centers >= lo) & (centers < lo + length * step))
            dest.append(indices)
            source.append(np.minimum(np.floor((centers[indices] - lo) / step).astype(np.intp), length - 1))
        if all(values.size for values in dest):
            # Keep temporary floating arrays bounded even for a large export.
            slab = max(1, 1_000_000 // (dest[1].size * dest[2].size))
            for start in range(0, dest[0].size, slab):
                block = slice(start, start + slab)
                occupied = self._mask[np.ix_(source[0][block], source[1], source[2])]
                result[np.ix_(dest[0][block], dest[1], dest[2])] = np.rint(255 * occupied)
        return result.ravel()

    def _api_GetCenterOfRoi(self):
        if self._mask is None or not np.any(self._mask):
            raise ValueError("ROI has no geometry")
        coordinates = self._session.grid.coordinates()
        return point({a: float(np.sum(coords * self._mask) / self._mask.sum())
                      for a, coords in zip("zyx", coordinates)})

    def _api_GetRoiVolume(self):
        return float(0 if self._mask is None else self._mask.sum() * np.prod(list(self._session.grid.spacing.values())))


class Roi(APIObject):
    _api_type = "Roi"

    def __init__(self, session, model, name, color, roi_type):
        self._model = model
        super().__init__(session, Name=name, Color=color, Type=roi_type,
                         OrganData=Node(OrganType="Target" if roi_type in ("Ptv", "Ctv", "Gtv") else "OrganAtRisk"))

    def _api_CreateRoiGeometryFromDose(self, *, DoseDistribution, ThresholdLevel):
        threshold = finite_number(ThresholdLevel, "ThresholdLevel")
        if not isinstance(DoseDistribution, Dose) or DoseDistribution._session is not self._session:
            raise ValueError("DoseDistribution must belong to this emulator session")
        data = DoseDistribution._require()
        if threshold < 0 or threshold >= data.max():
            raise ValueError("Threshold must be nonnegative and below the maximum dose")
        geometry = self._model.StructureSets[DoseDistribution._examination.Name].RoiGeometries[self.Name]
        geometry._assign_mask(data > threshold)


class PatientModel(APIObject):
    _api_type = "PatientModel"

    def __init__(self, session, case):
        self._case = case
        super().__init__(session, RegionsOfInterest=Collection(), PointsOfInterest=Collection(),
                         StructureSets=Collection(key=lambda ss: ss.OnExamination.Name),
                         StructureRegistrationGroups=Collection())

    def _api_CopyRoiGeometries(self, *, SourceExamination, TargetExaminationNames, RoiNames, ImageRegistrationNames,
                               TargetExaminationNamesToSkipAddedReg):
        """Copies ROI occupancy to other examinations of the same frame of reference or of an identity
        frame-of-reference registration. Every argument is required: RayStation refused a call without
        TargetExaminationNamesToSkipAddedReg ("missing required arguments", 2026-11-24)."""
        if ImageRegistrationNames:
            raise UnsupportedAPIError("Copying through image registrations is not emulated")
        source = self.StructureSets[SourceExamination.Name]
        for name in TargetExaminationNames:
            target = self._case.Examinations[name]
            frames = (SourceExamination.EquipmentInfo.FrameOfReference, target.EquipmentInfo.FrameOfReference)
            if frames[0] != frames[1]:
                registration = self._case._registration(*frames)
                if registration is None:
                    raise ValueError("No registration between %s and %s" % (SourceExamination.Name, name))
                if registration.RigidTransformationMatrix != IDENTITY:
                    raise UnsupportedAPIError("Copying through a non-identity registration is not emulated")
            for roi in RoiNames:
                mask = source.RoiGeometries[roi]._mask
                if mask is not None:
                    self.StructureSets[name].RoiGeometries[roi]._assign_mask(mask)

    def _add_structure_set(self, exam):
        ss = StructureSet(self._session, exam)
        for roi in self.RegionsOfInterest:
            ss.RoiGeometries._add(RoiGeometry(self._session, roi))
        for poi in self.PointsOfInterest:
            ss.PoiGeometries._add(PoiGeometry(self._session, poi))
        self.StructureSets._add(ss)
        return ss

    def _api_CreateRoi(self, *, Name, Color="White", Type="Control", TissueName=None,
                       RbeCellTypeName=None, RoiMaterial=None):
        if any(v is not None for v in (TissueName, RbeCellTypeName, RoiMaterial)):
            raise UnsupportedAPIError("Tissue, RBE and material assignment are not implemented")
        if not isinstance(Name, str) or not Name:
            raise ValueError("ROI name is required")
        roi = Roi(self._session, self, Name, Color, Type)
        self.RegionsOfInterest._add(roi)
        for ss in self.StructureSets:
            ss.RoiGeometries._add(RoiGeometry(self._session, roi))
        return roi

    def _api_CreatePoi(self, *, Name, Color="Red", Type="Control", Examination=None,
                       Point=None, VisualizationDiameter=1.0):
        if not isinstance(Name, str) or not Name:
            raise ValueError("POI name is required")
        if Examination is not None and Examination not in self._case.Examinations:
            raise ValueError("Examination must belong to this case")
        coordinates = point(Point) if Examination is not None and Point is not None else None
        poi = Node(Name=Name, Color=Color, Type=Type,
                   VisualizationDiameter=finite_number(VisualizationDiameter, "VisualizationDiameter"))
        self.PointsOfInterest._add(poi)
        for ss in self.StructureSets:
            ss.PoiGeometries._add(PoiGeometry(self._session, poi,
                                             coordinates if ss.OnExamination is Examination else None))
        return poi


class Spots(APIObject):
    _api_type = "Spots"
    # Positions is "(get)" in the help, yet corpus/RS_scripts_ex/4DDD.py and RaySearch's "Line Scanning - line segment
    # adjustment.py" assign it (tools/rs_api_access.py OBSERVED).
    _observed_writable = frozenset({"Positions"})

    def __init__(self, session, segment, positions, weights, spacing=0.5, spot_tune="SYNTHETIC"):
        self._segment = segment
        positions = [point(p, "xy") for p in positions]
        weights = [finite_number(w, "SpotWeight") for w in weights]
        if len(positions) != len(weights) or any(w < 0 for w in weights):
            raise ValueError("Spot positions and nonnegative weights must have equal lengths")
        super().__init__(session, Positions=tuple(positions), Weights=tuple(weights), SpotGridSpacing=spacing,
                         SpotTuneId=spot_tune, SpotLineSpacingMode="Synthetic")

    # Each read converts anew, as connect_cpython.py does (probe 2026-11-27): Weights, a .NET double array, becomes a
    # new float64 ndarray; Positions, a list of ExpandoObjects, a new list of ExpandoDictionary. So `if spots.Weights:`
    # fails as in RayStation, and changing what was read changes nothing until Positions is assigned.
    @property
    def Weights(self):
        return np.array(self._fields["Weights"], dtype=np.float64)

    @property
    def Positions(self):
        return [ExpandoDictionary(p) for p in self._fields["Positions"]]

    def _write_Positions(self, value):
        positions = tuple(point(p, "xy") for p in value)
        if len(positions) != len(self._fields["Weights"]):
            raise ValueError("Spot positions must keep the layer's spot count")
        self._set("Positions", positions)
        self._segment._beam._beam_set._invalidate()

    def _api_RemoveSpots(self, *, Indices):
        indices = list(Indices)
        positions, weights = self._fields["Positions"], self._fields["Weights"]
        if any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(positions) for i in indices):
            raise IndexError("Spot index out of range")
        if len(indices) != len(set(indices)):
            raise ValueError("Duplicate spot index")
        selected = set(indices)
        self._set("Positions", tuple(p for i, p in enumerate(positions) if i not in selected))
        self._set("Weights", tuple(w for i, w in enumerate(weights) if i not in selected))
        if indices:
            self._segment._beam._beam_set._invalidate()


class PhotonSegment(APIObject):
    """Read-only snapshot of a synthetic step-and-shoot control point."""
    _api_type = "Segment"

    def __init__(self, session, left, right, relative_weight):
        super().__init__(session, LeafPositions=(tuple(left), tuple(right)),
                         RelativeWeight=relative_weight,
                         JawPositions=(-2.0, 2.0, -2.0, 2.0), CollimatorAngle=0.0)

    def _api_RemoveEnergyLayer(self):
        raise UnsupportedAPIError("Photon control points are read-only fixture data")


class Segment(APIObject):
    _api_type = "Segment"

    def __init__(self, session, beam, energy, positions, weights, spacing=0.5, spot_tune="SYNTHETIC"):
        self._beam = beam
        super().__init__(session, NominalEnergy=finite_number(energy, "NominalEnergy"),
                         RelativeWeight=float(sum(weights)))
        self._set("Spots", Spots(session, self, positions, weights, spacing, spot_tune))

    @property
    def LeafPositions(self):
        """Two float64 arrays, the leaf banks (an array_list of ndarrays in RayStation): empty on a machine without
        an MLC (G2), else every leaf retracted (G1_LS: 46 at -9.4999 and 9.4999 cm; probe 2026-11-27 18:29). A
        layer RayStation's batch run left on G2 read None (18:00 run); which call does that is not known."""
        machine = self._session.machines.get(self._beam._beam_set.MachineReference.MachineName)
        pairs, retracted = getattr(machine, "_mlc", (0, 0.0))
        return [np.full(pairs, -retracted), np.full(pairs, retracted)]

    def _api_RemoveEnergyLayer(self):
        self._beam.Segments._remove(self)
        self._beam._beam_set._invalidate()


class Beam(APIObject):
    _api_type = "Beam"
    # BeamMU is "(get)" in the help; RayStation set it on a beam just made by CreatePBSIonBeam (machine override,
    # 2026-11-23 and the run confirmed 2026-11-24) and refused it on an existing beam (tools/probe_rs_setters.py).
    _observed_writable = frozenset({"BeamMU"})

    def __init__(self, session, beam_set, name, position, isocenter_name="SyntheticIsocenter", **fields):
        self._beam_set = beam_set
        self._scripted = False  # made by CreatePBSIonBeam in the running script
        values = {"BeamMU": 100.0, "SnoutPosition": 40.0, "RangeShifterId": None, "Blocks": Collection(), "Compensator": None}
        values.update(fields)
        super().__init__(session, Name=name, Number=beam_set.Beams.Count + 1,
                         Isocenter=Node(Position=point(position), Annotation=Node(Name=isocenter_name)),
                         Segments=Collection(key=lambda s: s._object_id), **values)

    def _write_BeamMU(self, value):
        if not self._scripted:
            raise InvalidOperationException("Member BeamMU cannot be mutated directly.")
        mu = finite_number(value, "BeamMU")
        if mu <= 0:
            raise ValueError("BeamMU must be positive")
        self._set("BeamMU", mu)
        self._beam_set._invalidate()

    def _api_EditSnoutPosition(self, *, SnoutPosition):
        self._set("SnoutPosition", finite_number(SnoutPosition, "SnoutPosition"))
        self._beam_set._invalidate()

    def _check_line_segments(self, positions):
        """RayStation before v2025 refuses a scripted line-scanning layer when a line segment length is a multiple of
        the machine's minimum scan length (maximum scanning speed x spot delivery time resolution x 100 cm; seen on
        G1_LS 2026-11-23: 20 m/s x 0.1 ms = 0.2 cm and 0.4 cm segments; RayStation v2025 SP1 notes remove it)."""
        if self._beam_set.DeliveryTechnique != "LineScanning" or not self._session.line_segment_rule:
            return
        machine = self._session.machines[self._beam_set.MachineReference.MachineName]
        scanning = machine.BeamQualities[0].ScanningProperties
        shortest = scanning.BeamScanningMaximumSpeed[0] * scanning.SpotDeliveryTimeResolution * 100
        for k, (a, b) in enumerate(zip(positions, positions[1:]), start=1):
            length = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
            count = round(length / shortest)
            if count >= 1 and abs(length - count * shortest) < 1e-6:
                raise ValueError("Line segment %d is %.4g cm, a multiple of the minimum scan length %.4g cm: line "
                                 "lengths must not be a multiple of the minimum scan length" % (k, length, shortest))

    def _api_CreatePBSIonSegment(self, *, NominalEnergy, SpotPositions=None, SpotWeights=None, ScannedFieldSize=None,
                                 SpotSpacing=None, CenterCoordinate=None, UseHexagonalPattern=None):
        """A layer with the spots given. As RayStation was seen doing (tools/probe_layer_copy.py, 2026-11-23): the new
        layer's weight sum is the previous layer's times the sum sent, ratios within it are kept, the beam is
        normalized to 1, a layer's RelativeWeight is its weight sum, and the layer gets SpotGridSpacing 0 (set only
        by optimization)."""
        if self._beam_set.Modality != "Protons":
            raise UnsupportedAPIError("PBS segments require a proton beam")
        if SpotPositions is not None and (ScannedFieldSize is not None or SpotSpacing is not None):
            raise ValueError("Allowed data combinations are ScannedFieldSize/SpotSpacing or alternatively "
                             "SpotPositions/(opt)SpotWeights.")
        if SpotPositions is None or CenterCoordinate is not None or UseHexagonalPattern is not None:
            raise UnsupportedAPIError("Only spot-position layers are emulated, not rectangular fields")
        positions = [point(p, "xy") for p in SpotPositions]
        weights = [finite_number(w, "SpotWeight") for w in (SpotWeights if SpotWeights is not None
                                                            else [1.0] * len(positions))]
        if not sum(weights) > 0:
            raise ValueError("A layer needs a positive weight sum")
        self._check_line_segments(positions)
        layers = list(self.Segments)
        scale = sum(layers[-1].Spots.Weights) if layers else 1.0 / sum(weights)
        segment = Segment(self._session, self, NominalEnergy, positions, [w * scale for w in weights], spacing=0.0,
                          spot_tune=self._fields.get("SpotTuneId", "SYNTHETIC"))
        self.Segments._add(segment)
        total = sum(sum(layer.Spots.Weights) for layer in self.Segments)
        for layer in self.Segments:
            layer.Spots._set("Weights", tuple(w / total for w in layer.Spots.Weights))
            layer._set("RelativeWeight", float(sum(layer.Spots.Weights)))
        self._beam_set._invalidate()
        return segment

    def _api_GetNominalEnergy(self):
        if self._beam_set.Modality != "Protons":
            raise UnsupportedAPIError("Photon energies are not modeled in the fixture")
        if not self.Segments:
            raise ValueError("Beam has no energy layers")
        return max(s.NominalEnergy for s in self.Segments)


ROI_PRESCRIPTION_TYPES = ("AverageDose", "DoseAtVolume", "MedianDose", "NearMaximumDose", "NearMinimumDose")


class AccurateDoseAlgorithm(APIObject):
    """A beam set's dose algorithm settings, as tools/probe_mc_uncertainty.py read them (2026-12-01) on a 2018 plan
    and on a beam set AddNewBeamSet made: pencil beam, the statistical uncertainty instead of histories, the
    uncertainty the same on both (none there). Where a new beam set's settings come from is not observed, so every
    beam set starts with the session's uncertainty (Session.mc_uncertainty)."""
    _api_type = "AccurateDoseAlgorithm"
    # "(get)" in the help, but RayStation took both writes and read them back (the probe, 2026-12-01)
    _observed_writable = frozenset({"MCStatisticalUncertaintyForFinalDose",
                                    "IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose"})

    def __init__(self, session):
        super().__init__(session, DoseAlgorithm="SpotWeightPencilBeam",
                         IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose=True,
                         MCStatisticalUncertaintyForFinalDose=session.mc_uncertainty,
                         IonMCMeanHistoriesPerSpotForFinalDose=None,
                         IonMCHistoriesPerSpotForOptimization=None)

    def _write_MCStatisticalUncertaintyForFinalDose(self, value):
        if finite_number(value, "MCStatisticalUncertaintyForFinalDose") <= 0:
            raise ValueError("MCStatisticalUncertaintyForFinalDose must be positive")
        self._set("MCStatisticalUncertaintyForFinalDose", float(value))

    def _write_IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose(self, value):
        if not isinstance(value, bool):
            raise TypeError("IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose must be boolean")
        self._set("IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose", value)


class BeamSet(APIObject):
    _api_type = "BeamSet"

    def __init__(self, session, plan, name, exam, machine, modality, technique, fractions, patient_position, comment=""):
        self._plan, self._exam = plan, exam
        super().__init__(session, DicomPlanLabel=name, Modality=modality, DeliveryTechnique=technique,
                         PatientPosition=patient_position, Comment=comment, Number=plan.BeamSets.Count + 1,
                         FrameOfReference=exam.EquipmentInfo.FrameOfReference,
                         MachineReference=ExpandoDictionary(MachineName=machine, Energy=None, CommissioningTime=getattr(
                             session.machines.get(machine), "CommissionTime", None)), Beams=Collection(),
                         FractionationPattern=Node(NumberOfFractions=fractions),
                         DependentSubStructureSet=plan._case.PatientModel.StructureSets[exam.Name],
                         Prescription=Prescription(session), AccurateDoseAlgorithm=AccurateDoseAlgorithm(session))
        self._voxel = dict(session.grid.spacing)
        self._set("FractionDose", Dose(session, plan._case, exam, beam_set=self))

    def _invalidate(self):
        self.FractionDose._invalidate()
        self._plan.TreatmentCourse.TotalDose._invalidate()

    def _api_GetPlanningExamination(self):
        return self._exam

    def _refuse_ComputeDose(self, DoseAlgorithm=None, **_):
        """RayStation's refusals seen before any calculation (tools/probe_mc_uncertainty.py, 2026-12-01, in this
        order); APIObject._invoke then refuses the calculation itself."""
        settings = self.AccurateDoseAlgorithm
        if (DoseAlgorithm == "IonMonteCarlo" and settings.MCStatisticalUncertaintyForFinalDose is None
                and settings.IonMCUseStatisticalUncertaintyInsteadOfHistoriesForFinalDose):
            raise RuntimeError("PreConditionViolationException: Statistical uncertainty must be set in order to "
                               "compute dose")
        if not self._exam.EquipmentInfo.ImagingSystemReference.ImagingSystemName:
            raise RuntimeError("SanityCheckException: No CT to density conversion table is selected for the image "
                               "set. Please, select the proper conversion table.")

    def _api_BeamSetIdentifier(self):
        return self._plan.Name + "/" + self.DicomPlanLabel

    def _api_CreateDefaultIsocenterData(self, *, Position):
        return {"Position": point(Position), "Name": "SyntheticIsocenter", "NameOfIsocenterToRef": "", "Color": "White"}

    def _plan_optimization(self):
        return next(po for po in self._plan.PlanOptimizations if po._beam_set is self)

    def _api_GetIsocenterData(self, *, Name):
        for beam in self.Beams:
            if beam.Isocenter.Annotation.Name == Name:
                return {"Position": dict(beam.Isocenter.Position), "Name": Name, "NameOfIsocenterToRef": Name,
                        "Color": "White"}  # RayStation: NameOfIsocenterToRef the same name, Color a System.Drawing.Color
        raise ValueError("No isocenter named " + str(Name) + " in beam set " + self.DicomPlanLabel)

    def _api_MachineFeasibilityTest(self, *, TreatmentMachineName):
        """'' when the beams fit the machine, else RayStation's message (tools/probe_ambiguous.py, 2026-11-24): per
        beam "Beam '<name>' is infeasible due to the following broken rules:" and the rules, indented. Only the
        collimator range is checked (SupportedCollimatorAngles); its rule text is an emulator convention, as no
        probe has shown it (RayStation's seen rules: Delivery technique, MLC physical characteristics, Invalid
        spottune ID)."""
        if TreatmentMachineName not in self._session.machines:
            raise ValueError(str(TreatmentMachineName) + " is not a commissioned machine")
        angles = getattr(self._session.machines[TreatmentMachineName], "SupportedCollimatorAngles", None)
        if not angles or angles["y"] - angles["x"] >= 360 - 1e-3:
            return ""
        bad = [b.Name for b in self.Beams
               if not angles["x"] - 1e-3 <= (b.InitialCollimatorAngle % 360) <= angles["y"] + 1e-3]
        return "\n".join("Beam '%s' is infeasible due to the following broken rules:\n  Invalid collimator angle\n"
                         % name for name in bad)

    def _api_GetDoseGrid(self):
        return Node(VoxelSize=point(self._voxel))

    def _api_SetDefaultDoseGrid(self, *, VoxelSize):
        voxel = point(VoxelSize)
        if any(v <= 0 for v in voxel.values()):
            raise ValueError("VoxelSize must be positive")
        self._voxel = dict(voxel)
        self._invalidate()

    def _api_SetAutoScaleToPrimaryPrescription(self, *, AutoScale):
        if not isinstance(AutoScale, bool):
            raise TypeError("AutoScale must be boolean")
        self._plan_optimization()._set("AutoScaleToPrescription", AutoScale)

    def _copy_to(self, plan, exam):
        """A copy of this beam set in plan on exam: beams, layers and spots as stored, prescription and optimization
        functions (AddNewPlanFromBeamSets, CreateAlternativePlan)."""
        copy = BeamSet(self._session, plan, self.DicomPlanLabel, exam, self.MachineReference.MachineName, self.Modality,
                       self.DeliveryTechnique, self.FractionationPattern.NumberOfFractions, self.PatientPosition,
                       self.Comment)
        copy._set("MachineReference", self.MachineReference)
        plan.BeamSets._add(copy)
        plan.PlanOptimizations._add(PlanOptimization(self._session, copy))
        for beam in self.Beams:
            fields = {k: v for k, v in beam._fields.items() if k not in ("Name", "Number", "Isocenter", "Segments")}
            new = Beam(self._session, copy, beam.Name, beam.Isocenter.Position, beam.Isocenter.Annotation.Name,
                       **fields)
            for layer in beam.Segments:
                segment = Segment(self._session, new, layer.NominalEnergy, layer.Spots.Positions, layer.Spots.Weights,
                                  layer.Spots.SpotGridSpacing, layer.Spots.SpotTuneId)
                segment._set("RelativeWeight", layer.RelativeWeight)
                new.Segments._add(segment)
            copy.Beams._add(new)
        for reference in self.Prescription.PrescriptionDoseReferences:
            copy.Prescription._add(PrescriptionDoseReference(
                self._session, reference.OnStructure, reference.PrescriptionType, reference.DoseValue,
                reference.DoseVolume, reference.RelativePrescriptionLevel))
        source, target = self._plan_optimization(), copy._plan_optimization()
        target._set("AutoScaleToPrescription", source.AutoScaleToPrescription)
        functions = [(f, False) for f in (source.Objective.ConstituentFunctions if source.Objective else [])]
        for function, constraint in functions + [(f, True) for f in source.Constraints]:
            parameters = function.DoseFunctionParameters
            kind = parameters._fields.get("FunctionType") or ("DoseFallOff" if "HighDoseLevel" in parameters._fields
                                                              else "UniformityConstraint")
            added = target.AddOptimizationFunction(FunctionType="TargetEud" if kind == "UniformEud" else kind,
                                                   RoiName=function.ForRegionOfInterest.Name, IsConstraint=constraint,
                                                   IsRobust=function.UseRobustness)
            for name, value in parameters._fields.items():
                if name != "FunctionType":
                    added.DoseFunctionParameters._set(name, value)
        return copy

    def _range_shifter_id(self, name):
        """RangeShifterId of the machine's range shifter called name (RangeShifter takes the name: RayStation 2023B
        refused G2's ID 303eeb63-... with this message although G2 lists it, tools/probe_batch_failures.py)."""
        if name is None:
            return None
        machine = self._session.machines.get(self.MachineReference.MachineName)
        found = [r for r in getattr(machine, "RangeShifters", []) if r.Name == name]
        if not found:
            raise InvalidOperationException("The range shifter %s does not exist for the current treatment machine."
                                            % name)
        return found[0].RangeShifterId

    def _api_CreatePBSIonBeam(self, *, Name, IsocenterData, GantryAngle=0, CouchRotationAngle=0,
                             CouchPitchAngle=0, CouchRollAngle=0, CollimatorAngle=0,
                             Description="", SnoutId="Synthetic", SpotTuneId="Synthetic",
                             RangeShifter=None, MinimumAirGap=None, MetersetRateSetting="",
                             ArcRotationDirection="None", ArcStopGantryAngle=None):
        if self.Modality != "Protons" or self.DeliveryTechnique not in ("LineScanning", "ProtonPencilBeamScanning"):
            raise UnsupportedAPIError("This handler supports synthetic proton line/PBS beams only")
        if ArcRotationDirection != "None" or ArcStopGantryAngle is not None or MinimumAirGap is not None or MetersetRateSetting:
            raise UnsupportedAPIError("Arc, air-gap and meterset-rate behavior is not implemented")
        if not isinstance(Name, str) or not Name:
            raise ValueError("Beam name is required")
        angles = {key: finite_number(value, key) for key, value in {
            "GantryAngle": GantryAngle, "CouchRotationAngle": CouchRotationAngle, "CouchPitchAngle": CouchPitchAngle,
            "CouchRollAngle": CouchRollAngle, "InitialCollimatorAngle": CollimatorAngle}.items()}
        isocenter = IsocenterData.get("Name", "SyntheticIsocenter")
        if any(b.Isocenter.Annotation.Name == isocenter for bs in self._plan.BeamSets if bs is not self
               for b in bs.Beams):  # RayStation 2023B, a second beam set of tools/probe_line_weights.py (2026-11-26)
            raise InvalidOperationException("Validation failure: Validate isocenter name: The isocenter name must be "
                                            "unique within the treatment plan.")
        beam = Beam(self._session, self, Name, IsocenterData["Position"], isocenter, Description=Description,
                    SnoutId=SnoutId, SpotTuneId=SpotTuneId, **angles)
        beam._set("RangeShifterId", self._range_shifter_id(RangeShifter))
        beam._scripted = True
        self.Beams._add(beam)
        self._invalidate()
        return beam

    def _api_AddRoiPrescriptionDoseReference(self, *, RoiName, DoseValue, DoseVolume=95,
                                             PrescriptionType="DoseAtVolume", RelativePrescriptionLevel=1.0):
        """The five types of the help; the first reference added becomes primary."""
        roi = self._plan._case.PatientModel.RegionsOfInterest[RoiName]
        dose = finite_number(DoseValue, "DoseValue")
        volume = finite_number(DoseVolume, "DoseVolume")
        if dose <= 0 or not 0 <= volume <= 100 or PrescriptionType not in ROI_PRESCRIPTION_TYPES:
            raise ValueError("A positive dose, a volume in [0,100] and one of %s are required"
                             % ", ".join(ROI_PRESCRIPTION_TYPES))
        ref = PrescriptionDoseReference(self._session, roi, PrescriptionType, dose, volume,
                                        finite_number(RelativePrescriptionLevel, "RelativePrescriptionLevel"))
        self.Prescription._add(ref)
        return ref

    def _api_AddPoiPrescriptionDoseReference(self, *, PoiName, DoseValue, RelativePrescriptionLevel=1.0):
        """PrescriptionType "DoseAtPoint" is an emulator convention (tools/probe_ambiguous.py asks RayStation)."""
        poi = self._plan._case.PatientModel.PointsOfInterest[PoiName]
        dose = finite_number(DoseValue, "DoseValue")
        if dose <= 0:
            raise ValueError("DoseValue must be positive")
        ref = PrescriptionDoseReference(self._session, poi, "DoseAtPoint", dose, 0.0,
                                        finite_number(RelativePrescriptionLevel, "RelativePrescriptionLevel"))
        self.Prescription._add(ref)
        return ref


class Plan(APIObject):
    _api_type = "Plan"

    def __init__(self, session, case, name, exam, planned_by="", comment=""):
        self._case, self._exam = case, exam
        super().__init__(session, Name=name, PlannedBy=planned_by, Comments=comment,
                         BeamSets=Collection(key=lambda bs: bs.DicomPlanLabel),
                         PlanOptimizations=Collection(key=lambda po: po._object_id),
                         VerificationPlans=Collection(), IsBackupPlan=False, AdaptionTo=None)
        self._set("TreatmentCourse", Node(TotalDose=Dose(session, case, exam, "TotalDose")))

    def _api_SetCurrent(self):
        self._session._select(self)

    def _api_AddNewBeamSet(self, *, Name, ExaminationName, MachineName, Modality, TreatmentTechnique,
                          NumberOfFractions, PatientPosition="HeadFirstSupine", CreateSetupBeams=False, Comment=""):
        exam = self._case.Examinations[ExaminationName]
        if exam is not self._exam:
            raise UnsupportedAPIError("A plan's beam sets must share its synthetic planning examination")
        self._session.machines[MachineName]
        fractions = positive_int(NumberOfFractions, "NumberOfFractions")
        if CreateSetupBeams:
            raise UnsupportedAPIError("Setup beam generation is not implemented")
        if Modality != "Protons" or TreatmentTechnique not in ("LineScanning", "ProtonPencilBeamScanning"):
            raise UnsupportedAPIError("Only the synthetic proton fixture is implemented in this release")
        bs = BeamSet(self._session, self, Name, exam, MachineName, Modality, TreatmentTechnique,
                     fractions, PatientPosition, Comment)
        self.BeamSets._add(bs)
        self.PlanOptimizations._add(PlanOptimization(self._session, bs))
        self.TreatmentCourse.TotalDose._invalidate()
        if self._session.current["Plan"] is self:
            self._session.current["BeamSet"] = bs
        return bs

    def _api_CreateAlternativePlan(self, *, PlanName, ExaminationName):
        """A plan on another examination of the case with copies of this plan's beam sets (stored data only)."""
        return self._case._plan_from(PlanName, ExaminationName, list(self.BeamSets))

    def _api_GetTotalDoseStructureSet(self):
        return self._case.PatientModel.StructureSets[self._exam.Name]


class Case(APIObject):
    _api_type = "Case"
    _writable = frozenset({"CaseName", "BodySite", "Comments", "Diagnosis"})

    def __init__(self, session, patient, name):
        self._patient = patient
        super().__init__(session, CaseName=name, BodySite="Synthetic", Comments="", Diagnosis="",
                         TreatmentPlans=Collection(), Examinations=Collection(), ExaminationGroups=Collection(),
                         Registrations=Collection(), StructureRegistrations=Collection(),
                         TreatmentDelivery=Node(FractionEvaluations=Collection()))
        self._set("PatientModel", PatientModel(session, self))

    def _api_AddNewPlan(self, *, PlanName, ExaminationName, PlannedBy="", Comment="",
                        IsMedicalOncologyPlan=False, AllowDuplicateNames=False):
        exam = self.Examinations[ExaminationName]
        if not isinstance(PlanName, str) or not PlanName:
            raise ValueError("PlanName is required")
        if IsMedicalOncologyPlan:
            raise UnsupportedAPIError("Medical oncology planning is not implemented")
        if not isinstance(AllowDuplicateNames, bool):
            raise TypeError("AllowDuplicateNames must be boolean")
        plan = Plan(self._session, self, PlanName, exam, PlannedBy, Comment)
        self.TreatmentPlans._add(plan, allow_duplicate=AllowDuplicateNames)
        return plan

    def _plan_from(self, name, exam_name, beam_sets):
        exam = self.Examinations[exam_name]
        if not isinstance(name, str) or not name:
            raise ValueError("PlanName is required")
        plan = Plan(self._session, self, name, exam)
        self.TreatmentPlans._add(plan)
        for beam_set in beam_sets:
            beam_set._copy_to(plan, exam)
        return plan

    def _api_AddNewPlanFromBeamSets(self, *, PlanName, ExaminationName, RadiationSets, PlannedBy="", Comment=""):
        if not RadiationSets or any(not isinstance(bs, BeamSet) or bs._plan._case is not self for bs in RadiationSets):
            raise ValueError("RadiationSets must be beam sets of this case")
        plan = self._plan_from(PlanName, ExaminationName, RadiationSets)
        plan._set("PlannedBy", PlannedBy)
        plan._set("Comments", Comment)
        return plan

    def _registration(self, frame_a, frame_b):
        """The frame-of-reference registration between two frames (either direction), or None."""
        return next((r for r in self.Registrations if {r.FromFrameOfReference, r.ToFrameOfReference} == {frame_a, frame_b}),
                    None)

    def _api_CreateNamedIdentityFrameOfReferenceRegistration(self, *, FromExaminationName, ToExaminationName,
                                                             RegistrationName, Description=None):
        frames = [self.Examinations[n].EquipmentInfo.FrameOfReference for n in (FromExaminationName, ToExaminationName)]
        if frames[0] == frames[1]:
            raise ValueError("The examinations share a frame of reference")
        if self._registration(*frames) is not None:
            raise ValueError("A frame-of-reference registration between these examinations exists")
        self.Registrations._add(Node(Name=RegistrationName, Description=Description, FromFrameOfReference=frames[0],
                                     ToFrameOfReference=frames[1], RigidTransformationMatrix=dict(IDENTITY)))

    def _api_SetFoRRegistrationMatrix(self, *, FromExaminationName, ToExaminationName, TransformationMatrix):
        frames = [self.Examinations[n].EquipmentInfo.FrameOfReference for n in (FromExaminationName, ToExaminationName)]
        registration = self._registration(*frames)
        if registration is None:
            raise ValueError("No frame-of-reference registration between these examinations")
        if set(TransformationMatrix) != set(IDENTITY):
            raise ValueError("TransformationMatrix needs M11..M44")
        matrix = {k: finite_number(v, k) for k, v in TransformationMatrix.items()}
        self.Registrations._remove(registration)
        self.Registrations._add(Node(**dict(vars(registration), RigidTransformationMatrix=matrix,
                                            FromFrameOfReference=frames[0], ToFrameOfReference=frames[1])))

    def _api_ScriptableDicomExport(self, *, ExportFolderPath, Examinations=(), AnonymizationSettings=None,
                                   IgnorePreConditionWarnings=False, **others):
        """Writes a synthetic export manifest (no DICOM files) that the PatientDB Query*FromPath calls and
        Patient.ImportDataFromPath read; only examinations are exported."""
        if any(v not in (None, [], ()) for v in others.values()):
            raise UnsupportedAPIError("Only examinations are exported by the emulator")
        if self._session.unsaved:  # RayStation, 2026-11-25
            raise RuntimeError("Changes must be saved before export.")
        if not os.path.isdir(ExportFolderPath):
            raise ValueError("ExportFolderPath does not exist: " + str(ExportFolderPath))
        patient, settings = self._patient, AnonymizationSettings or {}
        anonymous = bool(settings.get("Anonymize"))
        uid = "SYNTHETIC-%d" % len(self._session.objects)
        series = []
        for k, name in enumerate(Examinations, start=1):
            exam = self.Examinations[name]
            reference = exam.EquipmentInfo.ImagingSystemReference
            series.append({"Modality": "CT", "SeriesInstanceUID": "%s.%d" % (uid, k), "examination": exam.Name,
                           "frame": exam.EquipmentInfo.FrameOfReference,
                           "system": reference.ImagingSystemName,
                           "system_time": None if reference.CommissioningTime is None else str(reference.CommissioningTime),
                           "retained_uids": bool(settings.get("RetainUIDs", not anonymous))})
        manifest = {"PatientID": settings.get("AnonymizedID") if anonymous else patient.PatientID,
                    "PatientName": settings.get("AnonymizedName") if anonymous else patient.Name,
                    "StudyInstanceUID": uid, "series": series}
        with open(os.path.join(ExportFolderPath, EXPORT_MANIFEST), "w", encoding="utf-8") as f:
            json.dump(manifest, f)

    def _api_QueryPlanInfo(self, *, Filter=None):
        filters = Filter or {}
        if set(filters) - {"Name"}:
            raise UnsupportedAPIError("Synthetic plan queries support the Name regex filter only")
        pattern = re.compile(filters.get("Name", ".*"))
        return [{"Name": p.Name, "Id": p._object_id} for p in self.TreatmentPlans if pattern.search(p.Name)]

    def _api_LoadPlan(self, *, PlanInfo):
        matches = [p for p in self.TreatmentPlans if p._object_id == PlanInfo.get("Id")]
        if len(matches) != 1:
            raise ValueError("PlanInfo must identify exactly one plan in this session")
        self._session._select(matches[0])
        return matches[0]


class Patient(APIObject):
    _api_type = "Patient"
    _writable = frozenset({"Comments"})

    def __init__(self, session, patient_id, name):
        super().__init__(session, PatientID=patient_id, Name=name, Comments="", Gender="Unknown",
                         DateOfBirth=None, Cases=Collection(key=lambda c: c.CaseName))

    def _api_Save(self):
        self._session.unsaved = False
        self._session.save_count += 1
        self._session.saved_state = self._session.snapshot()

    def _api_GetImagingSystemsNames(self):
        return list(self._session.ct_systems)

    def _api_ImportDataFromPath(self, *, Path, SeriesOrInstances, CaseName=None, AllowMismatchingPatientID=False,
                                ImportFilter=None, BrachyPlanImportOverrides=None):
        """Imports the CT series of a synthetic export manifest as new examinations named "CT 1", "CT 2", ... (an
        emulator convention), each with a frame of reference of its own and empty ROI geometries."""
        if ImportFilter is not None or BrachyPlanImportOverrides is not None:
            raise UnsupportedAPIError("Import filters and brachy overrides are not emulated")
        if self._session.unsaved:  # RayStation, 2026-12-01 (rs_4ddd_start_phases.py, the first of ten CT copies)
            raise RuntimeError("SanityCheckException: State must be saved.")
        manifest = read_manifest(Path)
        if manifest["PatientID"] != self.PatientID and not AllowMismatchingPatientID:
            raise ValueError("The import's PatientID %s is not the patient's" % manifest["PatientID"])
        case = self.Cases[CaseName] if CaseName else self._session.current["Case"]
        wanted = {s["SeriesInstanceUID"] for s in SeriesOrInstances}
        for series in manifest["series"]:
            if series["SeriesInstanceUID"] not in wanted:
                continue
            number = 1
            while any(e.Name == "CT %d" % number for e in case.Examinations):
                number += 1
            frame = series["frame"] if series["retained_uids"] else "SYNTHETIC-FOR-IMPORT-%d" % len(self._session.objects)
            exam = Examination(self._session, "CT %d" % number, frame=frame, system=series["system"],
                               commissioning_time=series["system_time"], case=case)
            case.Examinations._add(exam)
            case.PatientModel._add_structure_set(exam)


class Database(APIObject):
    def __init__(self, session, api_type):
        self._api_type = api_type
        super().__init__(session)


def read_manifest(path):
    try:
        with open(os.path.join(path, EXPORT_MANIFEST), encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        raise ValueError("No emulator export in " + str(path)) from None


class PatientDB(Database):
    def __init__(self, session):
        super().__init__(session, "PatientDB")

    def _api_QueryPatientsFromPath(self, *, Path, SearchCriterias):
        manifest = read_manifest(Path)
        found = {"PatientID": manifest["PatientID"], "Name": manifest["PatientName"]}
        return [found] if all(found.get(k) == v for k, v in SearchCriterias.items()) else []

    def _api_QueryStudiesFromPath(self, *, Path, SearchCriterias):
        manifest = read_manifest(Path)
        if SearchCriterias.get("PatientID") != manifest["PatientID"]:
            return []
        return [{"PatientID": manifest["PatientID"], "StudyInstanceUID": manifest["StudyInstanceUID"]}]

    def _api_QuerySeriesFromPath(self, *, Path, SearchCriterias):
        manifest = read_manifest(Path)
        if SearchCriterias.get("StudyInstanceUID") != manifest["StudyInstanceUID"]:
            return []
        return [{"PatientID": manifest["PatientID"], "StudyInstanceUID": manifest["StudyInstanceUID"],
                 "SeriesInstanceUID": s["SeriesInstanceUID"], "Modality": s["Modality"]} for s in manifest["series"]]


class ClinicDB(Database):
    def __init__(self, session):
        super().__init__(session, "ClinicDB")

    def _api_GetSiteSettings(self):
        """Synthetic site settings: every anonymization retain option off; the ion defaults the clinic's RayStation
        showed (tools/probe_mc_uncertainty.py, 2026-12-01)."""
        options = Node(RetainLongitudinalTemporalInformationFullDatesOption=False, RetainDeviceIdentityOption=False,
                       RetainInstitutionIdentityOption=False, RetainUIDs=False, RetainSafePrivateOption=False)
        ion = Node(ProtonPbsFinalDoseAlgorithm="SpotWeightPencilBeam", IonMCMeanHistoriesPerSpotForFinalDose=10000,
                   IonMCHistoriesPerSpotForOptimization=10000, MaxStatisticalUncertaintyForClinicalIonDose=0.01)
        return Node(DicomSettings=Node(DefaultAnonymizationOptions=options), IonDefaultSettings=ion)


class MachineDB(Database):
    def __init__(self, session):
        super().__init__(session, "MachineDB")

    def _api_GetTreatmentMachine(self, *, machineName, lockMode=None):
        if lockMode not in (None, "Read"):
            raise ValueError("Only Read or None lockMode is supported")
        return self._session.machines[machineName]

    def _api_QueryCommissionedMachineInfo(self, *, Filter=None):
        filters = Filter or {}
        if set(filters) - {"IsIonMachine"}:
            raise UnsupportedAPIError("Synthetic machine queries support the IsIonMachine filter only")
        machines = self._session.machines.values()
        if "IsIonMachine" in filters:
            machines = [m for m in machines if hasattr(m, "BeamQualities") == bool(filters["IsIonMachine"])]
        return [{"Name": m.Name} for m in machines]

    def _api_GetCtImagingSystemsNameAndCommissionTime(self):
        """{name: commissioning time}, the shape the override script read in RayStation (2026-11-24)."""
        return dict(self._session.ct_systems)
