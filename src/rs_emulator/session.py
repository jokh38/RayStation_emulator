"""Fresh synthetic sessions and JSON fixture configuration."""
import json
import math
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from .core import APIObject, Collection, ExpandoDictionary, Node, activate, positive_int, rs_time
from .dose import Grid
from .model import (
    Beam,
    BeamSet,
    Case,
    ClinicDB,
    Examination,
    MachineDB,
    Patient,
    PatientDB,
    PhotonSegment,
    Segment,
    StructureSet,
)


def proton_machine(name, commission_time=None, collimator=None, max_speed=20.0, time_resolution=0.0001,
                   range_shifters=(), mlc=None):
    """A proton machine record. GetTreatmentMachine returns the current (non-deprecated) version of a name, so its
    CommissionTime is the current one; a beam set whose MachineReference.CommissioningTime differs uses an older one.
    range_shifters: [(RangeShifterId, Name)], RangeShifters as tools/probe_batch_failures.py read them.
    mlc: (leaf pairs, retracted position in cm) for a machine with an MLC (G1_LS: 46 leaves at -/+9.4999 on every
    layer, probe 2026-11-27 18:29), kept off the machine's public members because its members were not read."""
    fields = {"Name": name, "CommissionTime": rs_time(commission_time), "Physics": Node(SourceAxisDistance=200.0),
                  "RangeShifters": Collection([Node(RangeShifterId=i, Name=n) for i, n in range_shifters]),
                  "BeamQualities": Collection([Node(ForDeliveryTechnique="LineScanning",
                      # speeds m/s and dose rates MU/s per energy interval (one energy more than values, v2025
                      # help); minimum speed and dose rates, and the energies, are assumed (not read in RayStation)
                      ScanningProperties=Node(BeamScanningMaximumSpeed=(max_speed, max_speed),
                                              BeamScanningMinimumSpeed=(0.0001, 0.0001),
                                              BeamScanningSpeedNominalEnergies=(70.0, 150.0, 230.0),
                                              SpotDeliveryTimeResolution=time_resolution,
                                              DoseRateMaximumLimit=tuple([20.0] * 400),
                                              DoseRateMinimumLimit=tuple([1.4] * 400),
                                              DoseRateLimitNominalEnergies=tuple(70.0 + 0.4 * k for k in range(401))))],
                      key=lambda b: b.ForDeliveryTechnique)}
    if collimator is not None:
        fields["SupportedCollimatorAngles"] = {"x": float(collimator[0]), "y": float(collimator[1])}
    if mlc is not None:
        fields["_mlc"] = (int(mlc[0]), float(mlc[1]))
    return Node(**fields)


class Session:
    def __init__(self, *, grid=None, inputs=()):
        self.grid = grid or Grid()
        self.inputs = list(inputs)
        self.trace = []
        self.objects = []
        self.save_count = 0
        self.unsaved = False  # changes since the last Patient.Save (core.UNCHANGING_PREFIXES)
        self.saved_state = None
        self.machines = {"SYNTHETIC_PROTON": proton_machine("SYNTHETIC_PROTON")}
        self.ct_systems = {"Synthetic": None}  # commissioned CT imaging systems: {name: commissioning time}
        # RayStation before v2025 refuses scripted line-scanning layers whose segments are multiples of the minimum
        # scan length (Beam._check_line_segments); the captured contracts come from such a version.
        self.line_segment_rule = True
        # Statistical uncertainty every beam set starts with (AccurateDoseAlgorithm): tools/probe_mc_uncertainty.py
        # (2026-12-01) found a 2018 plan without one and its AddNewBeamSet rebuild alike, while a rebuild on another
        # patient computed (failure.md, line weights probe); None models the 2018 plan.
        self.mc_uncertainty = 0.01
        self.current = dict.fromkeys(("Patient", "Case", "Plan", "BeamSet", "Examination"))
        self.current.update(PatientDB=PatientDB(self), MachineDB=MachineDB(self), ClinicDB=ClinicDB(self))

    @classmethod
    def synthetic(cls, **options):
        return cls.from_dict(options)

    @classmethod
    def from_fixture(cls, path):
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, config):
        allowed = {"schema_version", "patient", "case_name", "examination_name", "plan_name",
                   "beam_set_name", "fractions", "grid", "dose", "rois", "pois", "inputs", "photon_static",
                   "layers", "machines", "machine", "machine_commissioning_time", "ct_imaging_systems",
                   "examination_imaging_system", "examination_datetime", "four_dct", "beam", "mc_uncertainty"}
        if set(config) - allowed:
            raise ValueError("Unknown fixture fields: " + ", ".join(sorted(set(config) - allowed)))
        if config.get("schema_version", 1) != 1:
            raise ValueError("Unsupported fixture schema")
        grid = Grid(**config.get("grid", {}))
        session = cls(grid=grid, inputs=config.get("inputs", []))
        session.mc_uncertainty = config.get("mc_uncertainty", session.mc_uncertainty)
        session._configure_equipment(config)
        patient_config = config.get("patient", {})
        if set(patient_config) - {"id", "name"}:
            raise ValueError("Unknown patient fixture fields")
        patient = Patient(session, patient_config.get("id", "SYNTHETIC-001"),
                          patient_config.get("name", "Synthetic^Patient"))
        case = Case(session, patient, config.get("case_name", "SyntheticCase"))
        patient.Cases._add(case)
        system = config.get("examination_imaging_system", {"name": "Synthetic"})
        if set(system) - {"name", "commissioning_time"}:
            raise ValueError("Unknown examination_imaging_system fields")
        exam = Examination(session, config.get("examination_name", "SyntheticCT"), system=system["name"],
                           commissioning_time=system.get("commissioning_time", session.ct_systems.get(system["name"])),
                           case=case, acquired=config.get("examination_datetime"))
        case.Examinations._add(exam)
        ss = StructureSet(session, exam)
        case.PatientModel.StructureSets._add(ss)
        session._add_four_dct(case, exam, config.get("four_dct"))
        session.current.update(Patient=patient, Case=case, Examination=exam)
        for roi in config.get("rois", [{"name": "External", "type": "External", "mask": "all"},
                                        {"name": "Target", "type": "Ptv", "mask": "all"}]):
            if set(roi) - {"name", "type", "color", "mask"}:
                raise ValueError("Unknown ROI fixture fields")
            created = case.PatientModel.CreateRoi(Name=roi["name"], Color=roi.get("color", "White"),
                                                  Type=roi.get("type", "Control"))
            mask = roi.get("mask")
            if isinstance(mask, str):
                if mask not in ("all", "empty"):
                    raise ValueError("ROI mask string must be all or empty")
                mask = np.ones(grid.shape) if mask == "all" else np.zeros(grid.shape)
            if mask is not None:
                for structure_set in case.PatientModel.StructureSets:  # the phase CTs of four_dct too
                    structure_set.RoiGeometries[created.Name]._assign_mask(mask)
        for poi in config.get("pois", [{"name": "Isocenter", "point": {"x": 0, "y": 0, "z": 0}}]):
            if set(poi) - {"name", "point", "type"}:
                raise ValueError("Unknown POI fixture fields")
            case.PatientModel.CreatePoi(Name=poi["name"], Examination=exam, Point=poi.get("point"),
                                        Type=poi.get("type", "Isocenter"))
        plan = case.AddNewPlan(PlanName=config.get("plan_name", "SyntheticPlan"), ExaminationName=exam.Name)
        plan.SetCurrent()
        photon = config.get("photon_static", False)
        if not isinstance(photon, bool):
            raise TypeError("photon_static must be boolean")
        if photon:
            if "dose" in config:
                raise ValueError("photon_static does not supply a synthetic dose model")
            session._load_photon_fixture(plan, exam, config)
            session.trace.clear()
            session.unsaved = False
            return session
        machine = config.get("machine", next(iter(session.machines)))
        bs = plan.AddNewBeamSet(Name=config.get("beam_set_name", "SyntheticBeamSet"),
                               ExaminationName=exam.Name, MachineName=machine,
                               Modality="Protons", TreatmentTechnique="LineScanning",
                               NumberOfFractions=config.get("fractions", 30))
        if "machine_commissioning_time" in config:  # the plan uses an older (deprecated) version of the machine
            bs._set("MachineReference", ExpandoDictionary(MachineName=machine, Energy=None,
                                               CommissioningTime=rs_time(config["machine_commissioning_time"])))
        spec = config.get("beam", {})
        if set(spec) - {"name", "gantry", "collimator", "snout", "spot_tune", "mu", "isocenter_name"}:
            raise ValueError("Unknown beam fixture fields")
        beam = bs.CreatePBSIonBeam(Name=spec.get("name", "Beam1"), GantryAngle=spec.get("gantry", 180),
                                   CollimatorAngle=spec.get("collimator", 0), SnoutId=spec.get("snout", "Synthetic"),
                                   SpotTuneId=spec.get("spot_tune", "Synthetic"),
                                   IsocenterData={"Position": {"x": 0, "y": 0, "z": 0},
                                                  "Name": spec.get("isocenter_name", "SyntheticIsocenter")})
        beam._set("BeamMU", float(spec.get("mu", 100.0)))
        beam._scripted = False  # the fixture's beam is the plan's, not one the tested script made
        for layer in config.get("layers", [{"energy": 150, "positions": [[-0.5, 0], [0, 0], [0.5, 0]],
                                            "weights": [0.25, 0.5, 0.25], "spacing": 0.5}]):
            if set(layer) - {"energy", "positions", "weights", "spacing"}:
                raise ValueError("Unknown layer fixture fields")
            # an imported plan's layer, stored as given (scripted layers go through CreatePBSIonSegment)
            beam.Segments._add(Segment(session, beam, layer["energy"], [{"x": x, "y": y} for x, y in layer["positions"]],
                                       layer["weights"], layer.get("spacing", 0.5), "Synthetic"))
        dose = config.get("dose", {"linear_cgy": {"offset": 200, "x": 10, "y": 20, "z": 30}})
        if set(dose) == {"values"}:
            values = dose["values"]
        elif set(dose) == {"linear_cgy"}:
            coefficients = dose["linear_cgy"]
            if set(coefficients) != {"offset", "x", "y", "z"}:
                raise ValueError("Linear dose requires offset,x,y,z coefficients")
            z, y, x = grid.coordinates()
            values = coefficients["offset"] + coefficients["x"] * x + coefficients["y"] * y + coefficients["z"] * z
        else:
            raise ValueError("Dose fixture must contain values or linear_cgy")
        bs.FractionDose._assign(values)
        session._update_total(plan)
        # Fixture construction is the initial state, not part of the tested script trace.
        session.trace.clear()
        session.unsaved = False
        return session

    def _configure_equipment(self, config):
        """machines: [{name, commission_time, collimator: [lowest, highest], max_speed, time_resolution,
        range_shifters: [[RangeShifterId, Name]], mlc: [leaf pairs, retracted cm]}] replaces the
        synthetic machine; ct_imaging_systems: [{name, commission_time}] the commissioned CT imaging systems."""
        machines = config.get("machines")
        if machines is not None:
            self.machines = {}
            for m in machines:
                if set(m) - {"name", "commission_time", "collimator", "max_speed", "time_resolution",
                             "range_shifters", "mlc"}:
                    raise ValueError("Unknown machine fixture fields")
                self.machines[m["name"]] = proton_machine(m["name"], m.get("commission_time"), m.get("collimator"),
                                                          m.get("max_speed", 20.0), m.get("time_resolution", 0.0001),
                                                          [tuple(r) for r in m.get("range_shifters", [])],
                                                          m.get("mlc"))
        systems = config.get("ct_imaging_systems")
        if systems is not None:
            if any(set(s) - {"name", "commission_time"} for s in systems):
                raise ValueError("Unknown ct_imaging_systems fields")
            self.ct_systems = {s["name"]: rs_time(s.get("commission_time")) for s in systems}

    def _add_four_dct(self, case, planning, config):
        """four_dct: {group, phases: [names], same_frame: true, datetime}: phase CTs on the planning CT's imaging
        system (and frame of reference unless same_frame is false), acquired at datetime ('YYYY-MM-DD HH:MM:SS',
        none when left out), grouped in an examination group as a 4DCT."""
        if config is None:
            return
        if set(config) - {"group", "phases", "same_frame", "datetime"}:
            raise ValueError("Unknown four_dct fields")
        items = Collection(key=lambda item: item.Examination.Name)
        reference = planning.EquipmentInfo.ImagingSystemReference
        for k, name in enumerate(config["phases"]):
            frame = planning.EquipmentInfo.FrameOfReference if config.get("same_frame", True) else "SYNTHETIC-4D-FOR-%d" % k
            phase = Examination(self, name, frame=frame, system=reference.ImagingSystemName,
                                commissioning_time=reference.CommissioningTime, case=case,
                                acquired=config.get("datetime"))
            case.Examinations._add(phase)
            case.PatientModel.StructureSets._add(StructureSet(self, phase))
            items._add(Node(Examination=phase))
        case.ExaminationGroups._add(Node(Name=config.get("group", "4DCT"), Type="Collection4dct", Items=items))

    def _load_photon_fixture(self, plan, exam, config):
        """Load one static two-control-point MLC beam from in-code synthetic data."""
        name = "SYNTHETIC_PHOTON"
        timestamp = "SYNTHETIC-PHOTON-V1"
        layer = Node(LeafCenterPositions=(-0.75, -0.25, 0.25, 0.75),
                     LeafWidths=(0.5, 0.5, 0.5, 0.5))
        mlc = Node(IsApexAddOnMlc=False, LeafProjectionPlane="Isocenter", MovementDirection="X",
                   UpperLayer=layer, LowerLayer=None)
        self.machines[name] = Node(Name=name, CommissionTime=timestamp,
            PatientSupportType="Table", ReplaceCouchRotationByRingRotation=False,
            RoomViewModel="SchematicLinac",
            Physics=Node(SourceAxisDistance=100.0, MlcPhysics=mlc, JawPhysics=Node()))
        fractions = positive_int(config.get("fractions", 1), "NumberOfFractions")
        bs = BeamSet(self, plan, config.get("beam_set_name", "SyntheticPhotonBeamSet"), exam,
                     name, "Photons", "SMLC", fractions, "HeadFirstSupine")
        bs._set("EnableDynamicTracking", False)
        bs._set("MachineReference", Node(MachineName=name, CommissioningTime=timestamp))
        plan.BeamSets._add(bs)
        self._select(plan)
        beam = Beam(self, bs, "Photon1", {"x": 0., "y": 0., "z": 0.},
                    MachineReference=bs.MachineReference, GantryAngle=0., CouchRotationAngle=0.,
                    CouchPitchAngle=0., CouchRollAngle=0., GimbalPanAngle=0., GimbalTiltAngle=0.,
                    PatientPosition=bs.PatientPosition, DeliveryTechnique="SMLC",
                    Cone=None, Wedge=None, ArcRotationDirection="None", UpperLayer=layer, LowerLayer=None)
        bs.Beams._add(beam)
        for bound, weight in ((1.0, 0.75), (0.5, 0.25)):
            beam.Segments._add(PhotonSegment(self, [-bound] * 4, [bound] * 4, weight))

    def _register(self, obj):
        self.objects.append(obj)
        return "object-" + str(len(self.objects))

    def _select(self, plan):
        self.current.update(Patient=plan._case._patient, Case=plan._case, Plan=plan,
                            Examination=plan._exam, BeamSet=plan.BeamSets[0] if plan.BeamSets else None)

    def _update_total(self, plan):
        total = plan.TreatmentCourse.TotalDose
        if not plan.BeamSets or any(not bs.FractionDose._valid for bs in plan.BeamSets):
            total._invalidate()
            return
        values = sum((bs.FractionDose._require() * bs.FractionationPattern.NumberOfFractions
                      for bs in plan.BeamSets), start=np.zeros(self.grid.shape))
        total._assign(values)

    def _encode(self, value):
        if isinstance(value, APIObject):
            return {"type": value._api_type, "object_id": value._object_id}
        if isinstance(value, np.ndarray):
            return {"array_shape": list(value.shape), "dtype": str(value.dtype)}
        if isinstance(value, np.generic):
            return self._encode(value.item())
        if isinstance(value, Mapping):
            return {str(k): self._encode(v) for k, v in value.items()}
        if isinstance(value, (list, tuple, Collection)):
            return [self._encode(v) for v in value]
        if isinstance(value, Node):
            return {k: self._encode(v) for k, v in vars(value).items()}
        if type(value) is float and not math.isfinite(value):
            return {"nonfinite_float": str(value)}
        if value is None or type(value) in (str, bool, int, float):
            return value
        return {"unserialized_type": type(value).__name__}

    def _event(self, kind, obj=None, name=None, **data):
        event = {"kind": kind, "name": name, **{k: self._encode(v) for k, v in data.items()}}
        if obj is not None:
            event.update(owner=obj._api_type, object_id=obj._object_id)
        self.trace.append(event)
        return event

    def activate(self, *, modern_import=False):
        """Install temporary offline shims in this activation only."""
        return activate(self, modern_import=modern_import)

    def snapshot(self):
        patient = self.current["Patient"]
        return {"save_count": self.save_count,
                "current": {name: self._encode(value) for name, value in self.current.items()},
                "cases": [] if patient is None else [{
                    "name": case.CaseName,
                    "rois": [r.Name for r in case.PatientModel.RegionsOfInterest],
                    "pois": {ss.OnExamination.Name: {pg.OfPoi.Name: self._encode(pg.Point) for pg in ss.PoiGeometries}
                             for ss in case.PatientModel.StructureSets},
                    "plans": [{"name": p.Name, "total_dose_valid": p.TreatmentCourse.TotalDose._valid,
                               "beam_sets": [{"name": bs.DicomPlanLabel,
                                              "fraction_dose_valid": bs.FractionDose._valid,
                                              "fractions": bs.FractionationPattern.NumberOfFractions,
                                              "beams": [{"name": b.Name, **({"layers": [
                                                  {"energy": seg.NominalEnergy, "spot_count": len(seg.Spots.Positions)}
                                                  for seg in b.Segments]} if bs.Modality == "Protons" else
                                                  {"control_points": [{"relative_weight": seg.RelativeWeight}
                                                                      for seg in b.Segments]})}
                                                  for b in bs.Beams]}
                                             for bs in p.BeamSets]} for p in case.TreatmentPlans]}
                    for case in patient.Cases]}
