"""One RayStation script for every probe of the emulator's API; one result file.

Run it from RayStation on a TEST patient with a PBS plan selected (beam with an energy layer, a computed dose,
an optimization, a verification plan, an ROI with a contour). It writes rs_probe_<date>_<time>.json in
OUTPUT_DIRECTORY (empty = folder popup) and prints a summary. RS_PROBE_VERBOSE=1 (or VERBOSE) prints progress.

The file holds, for the 19 captured types (one object path each, as tools/build_rs_contracts.py TYPES):
  objects   - each object's RayStation help text (instance header and the patient's name/ID redacted) and its
              dir() names: what tools/export_rs_api.py reads; `export_rs_api.py --from-probe FILE --output DIR`
              turns it into the usual api_catalog.json and the other export files
  items     - every contract item (property, 237) read once: value, object (its help items), collection
              (length, element type, first elements), none, unreadable or unreachable; values of Patient
              items, free-text items and any text holding the patient's name or ID are "<redacted>"
  commands  - every contract command (487), never called: help arguments and "Returns:" text, the wrapper's
              inspect.signature/__text_signature__, its attributes one level down with .NET reflection of
              any pythonnet object there (GetParameters: name, type, optional, default; ReturnType)
  anatomy   - the .NET types behind the first script object and the first command wrapper, with their
              methods and parameters (what the scripting bridge offers)
  sources   - the text of the connect package and of the installed raystation distributions (raystation.v2025
              17.0.0.0 was installed in the 2023B Python, 2026-11-27) .py/.pyi files, found without importing them
  devices   - every beam of every plan of the current case (up to MAX_BEAMS): its RangeShifterId and
              RangeModulatorId as read, whether its machine lists that ID (MachineDB.GetTreatmentMachine, read only,
              as the batch's machine_rules calls it), and its first layer's RangeShifterSetting and LeafPositions
              (type, number, and per element dtype, shape, min, max)
  bridge    - RayStation's scripting service asked directly (ScriptClient IScriptService, 2026-11-27 hints):
              GetMembers(objectHandle) for each of the 19 objects (every member's name and SignatureType:
              Property, ReadOnly, Method, List, Data), metadata only. The object handles come from
              Client.GetCurrent for the roots and from the CPythonScriptObject's non-public ObjectHandle field
              (reflection) for the rest. GetParameters is never called: RayStation 2023B throws
              NotImplementedException in its ScriptService.GetParameters and ends the script (2026-11-27 18:17)
  hints     - other routes to the API, all read only: .NET reflection over the bridge assemblies (ScriptClient
              and its service contract), the loaded assemblies with their file versions (the RayStation build),
              documentation-like files next to them (.xml/.pyi/.chm/.pdf/...; the .pyi and scripting .xml texts
              copied), the file names in the RayStation installation folder, the Python environment and its
              installed packages. INSTALL_REFLECTION = True also reflects (metadata only, nothing run) the
              installation's assemblies named like INSTALL_ASSEMBLY: check RayStation's licence terms first
  census    - every type of object reachable from the roots and the case's treatment machines (as devices reads
              them): a breadth-first walk through each object's "-> ScriptObject" and "-> ScriptCollection" help
              items, read as the items section reads them, with one record per distinct set of dir() names (the
              help names no type), its first path, how often it was met, its dir() names and its help (instance
              header and the patient's name/ID redacted). Each such item of a type is followed on up to
              CENSUS_FOLLOW objects that have it set, up to CENSUS_ELEMENTS elements of a collection each time,
              so that collections holding several types (optimization functions, ...) show them; bounded by
              MAX_CENSUS_OBJECTS and MAX_CENSUS_SECONDS. It makes only the calls the earlier sections make
  validate  - only with VALIDATE = True: every command called once with ONE made-up keyword
              (ProbeNoSuchArgument=0) so that RayStation's argument check answers instead of the command
              (RayStation checks arguments first: "missing required arguments: ..." from CopyRoiGeometries,
              2026-11-24). A calibration call on the read-only BeamSet.GetPlanningExamination must be refused
              first; the stage stops at the first call that returns; commands that would leave the session
              (save, export, import, DICOM, send, approve, load, close, ...) are never called. Close the
              patient WITHOUT saving afterwards.
  roots     - get_current for each name of ROOT_NAMES and for a made-up name (its refusal may list the valid ones):
              the Python type, or the error
  connect   - every public member of the connect module: type, signature, documentation; nothing is called
  behaviour - how the scripting bridge behaves, read only: the error for a missing member and what hasattr says,
              per collection of COLLECTIONS its type, len, iteration, indexing by number, negative number, name and
              past the end, `in`, bool; whether one object read twice is == / is / hashes alike; str and repr
  queries   - the read-only Get/Query/List commands of QUERIES, called with the arguments given (or derived from the
              open plan: an isocenter name, an ROI name, every commissioned machine for MachineFeasibilityTest and
              GetTreatmentMachine): the shape of what they return (types, keys, lengths; values only for machine,
              site and template data). Script objects returned (site settings, machines, ...) join the census roots
  census    - (above) also the kind of each value property of every type met: its Python type, object, collection
              or value, never the value itself
  setters   - only with SETTERS = True: every help property of the PATHS objects (not the databases) written back
              with its own value (`obj.Name = obj.Name`): settable, changed, read-only, refused, skipped (an object
              or collection) or unreadable; values are never recorded. Nothing is saved, but a write can still
              mark the patient modified or invalidate doses: close the patient WITHOUT saving afterwards.
              tools/rs_api_access.py reads these records from the result file (rs_api/observed_access.json)
The result file is written after every section (with "running": the section in progress), so a run that
RayStation ends keeps what was read. Without VALIDATE and SETTERS nothing is set or saved and the only commands called
are the read-only ones of QUERIES and MachineDB.GetTreatmentMachine (devices, queries); items, help and the scripting
service's metadata are read.
"""
import datetime
import importlib
import importlib.util
import inspect
import json
import os
import re
import sys
import time
from collections import deque

OUTPUT_DIRECTORY = ""  # e.g. r"D:\RS_probe"; empty = choose the folder in a popup
RS_BUILD = ""  # optional: the exact version from About RayStation, e.g. "2023B SP1"
VALIDATE = False  # the calling stage; read the docstring first
SETTERS = False  # write every property back with its own value; read the docstring first
CENSUS_UI = False  # also walk get_current("ui"), RayStation's user interface tree (large; it shares the census bounds)
INSTALL_REFLECTION = False  # reflect the RayStation installation's scripting assemblies; check the licence first
VERBOSE = os.environ.get("RS_PROBE_VERBOSE") == "1"
MAX_TEXT = 200  # characters kept of an item's text value
MAX_MESSAGE = 1000  # characters kept of an error message
SAMPLE = 3  # elements kept of a collection
MAX_NET_METHODS = 80  # .NET methods listed per anatomy record
MAX_SOURCE_CHARS = 20 * 1024 * 1024  # total characters of package sources kept
MAX_BEAMS = 300  # beams read by the devices section
MAX_INSTALL_FILES = 3000  # file names listed from the RayStation installation folder
MAX_INSTALL_TYPES = 1000  # types reflected from the installation with INSTALL_REFLECTION
MAX_BRIDGE_TYPES = 200  # .NET types reflected in the hints section
MAX_DOC_FILES = 500  # documentation-like files listed
MAX_DOC_CHARS = 5 * 1024 * 1024  # total characters of documentation files copied
MAX_CENSUS_OBJECTS = 20000  # objects visited by the census (1225 to 1323 at the limits of 2026-11-27, 3 and 10)
MAX_CENSUS_SECONDS = 900  # the census stops after this long
MAX_CENSUS_HELP_CHARS = 30 * 1024 * 1024  # total characters of help kept by the census
# objects of one type on which each of its object/collection items is followed: 3 met only a DVH function's
# parameters on 2026-11-27, although an item's type can differ per object (an EUD function's has EudParameterA)
CENSUS_FOLLOW = 10
CENSUS_ELEMENTS = 20  # elements read of a collection each time it is followed
MAX_CENSUS_ERRORS = 200  # read errors kept by the census
ZERO_GUID = "00000000-0000-0000-0000-000000000000"
BRIDGE_ASSEMBLY = re.compile(r"Script|RaySearch|RayStation", re.IGNORECASE)  # assemblies reflected and versioned
DOC_FILE = re.compile(r"\.(xml|pyi|chm|pdf|html?|txt|md|json)$", re.IGNORECASE)
COPIED_DOC = re.compile(r"(\.pyi$)|(script\w*\.xml$)", re.IGNORECASE)
INSTALL_ASSEMBLY = re.compile(r"Script", re.IGNORECASE)  # installation assemblies reflected with INSTALL_REFLECTION
BOGUS = "ProbeNoSuchArgument"
CALIBRATION = ("BeamSet", "GetPlanningExamination")
NEVER_CALL = re.compile(r"Save|Export|Import|Dicom|Send|Approve|Load|Close|Exit|Print|Lock|Transfer|Upload|Queue")
PATHS = {
    "Patient": "Patient", "Case": "Case", "Plan": "Plan", "BeamSet": "BeamSet", "Examination": "Examination",
    "PatientDB": "PatientDB", "MachineDB": "MachineDB", "ClinicDB": "ClinicDB",
    "PatientModel": "Case.PatientModel", "Beam": "BeamSet.Beams[0]", "Segment": "BeamSet.Beams[0].Segments[0]",
    "Spots": "BeamSet.Beams[0].Segments[0].Spots", "FractionDose": "BeamSet.FractionDose",
    "TotalDose": "Plan.TreatmentCourse.TotalDose", "Roi": "Case.PatientModel.RegionsOfInterest[0]",
    "RoiGeometry": "Case.PatientModel.StructureSets[0].RoiGeometries[0]",
    "PlanOptimization": "Plan.PlanOptimizations[0]",
    "OptimizationParameters": "Plan.PlanOptimizations[0].OptimizationParameters",
    "VerificationPlan": "Plan.VerificationPlans[0]",
}
DATABASES = ("PatientDB", "MachineDB", "ClinicDB")  # roots without patient data; the setters section skips them
ROOT_NAMES = tuple(sorted({p.split(".")[0] for p in PATHS.values()})) + ("ui",)
BOGUS_ROOT = "ProbeNoSuchRoot"
MISSING_MEMBER = "ProbeNoSuchMember"
COLLECTIONS = ("Patient.Cases", "Case.TreatmentPlans", "Case.Examinations", "Case.PatientModel.RegionsOfInterest",
               "Plan.BeamSets", "BeamSet.Beams", "BeamSet.Beams[0].Segments")
NAME_ITEMS = ("Name", "CaseName", "DicomPlanLabel")  # what a collection element is looked up by
MAX_DOC = 4000  # characters kept of a connect member's documentation
MAX_SHAPE_ITEMS = 40  # keys of a dictionary described by the queries section
# (object kind of PATHS, command, arguments, keep values): read-only commands of the queries section. An argument
# ("path", p) is read from the open objects at p. Values are kept for machine, site and template data only.
QUERIES = (
    ("MachineDB", "QueryCommissionedMachineInfo", {"Filter": {}}, True),
    ("MachineDB", "QueryUncommissionedMachineInfo", {"Filter": {}}, True),
    ("MachineDB", "QueryTemplateMachineInfo", {"Filter": {}}, True),
    ("MachineDB", "GetCtImagingSystemsNameAndCommissionTime", {}, True),
    ("MachineDB", "GetCbctImagingSystemsNameAndCommissionTime", {}, True),
    ("ClinicDB", "GetSiteSettings", {}, True),
    ("ClinicDB", "QueryScriptingEnvironmentInfo", {}, True),
    ("PatientDB", "GetArcTrajectoryTemplateNames", {}, True),
    ("PatientDB", "GetBeamListTemplateInfo", {}, True),
    ("PatientDB", "GetClinicalGoalTemplateInfo", {}, True),
    ("PatientDB", "GetColorMapTemplateInfo", {}, True),
    ("PatientDB", "GetMbsModelTemplateInfo", {}, True),
    ("PatientDB", "GetOptimizationFunctionTemplateInfo", {}, True),
    ("PatientDB", "GetPatientModelTemplateInfo", {}, True),
    ("PatientDB", "GetPlanExplorationTemplateInfo", {}, True),
    ("PatientDB", "GetResponseParametersTemplateInfo", {}, True),
    ("PatientDB", "GetTemplateMaterialNames", {}, True),
    ("PatientDB", "GetToleranceTableTemplateInfo", {}, True),
    ("PatientDB", "ListAllBeamCommissioningFieldNames", {}, True),
    ("Patient", "GetImagingSystemsNames", {}, True),
    ("Case", "QueryPlanInfo", {"Filter": {}}, False),
    ("Plan", "QueryBeamSetInfo", {"Filter": {}}, False),
    ("Plan", "GetTotalDoseGrid", {}, False),
    ("BeamSet", "GetPlanningExamination", {}, False),
    ("BeamSet", "GetTreatmentTechniqueType", {}, True),
    ("BeamSet", "GetDoseGrid", {}, False),
    ("BeamSet", "GetStructureSet", {}, False),
    ("BeamSet", "GetOrderedIsocenters", {}, False),
    ("BeamSet", "HasImportedDose", {}, True),
    ("BeamSet", "GetIsocenterData", {"Name": ("path", "BeamSet.Beams[0].Isocenter.Annotation.Name")}, False),
    ("Examination", "GetExaminationDateTime", {}, False),
    ("Examination", "GetProtocolName", {}, False),
    ("Examination", "GetAcquisitionDataFromDicom", {}, False),
    ("RoiGeometry", "HasContours", {}, True),
    ("RoiGeometry", "GetRoiVolume", {}, False),
    ("RoiGeometry", "GetBoundingBox", {}, False),
    ("RoiGeometry", "GetCenterOfRoi", {}, False),
    ("FractionDose", "GetDoseStatistic", {"RoiName": ("path", "Case.PatientModel.RegionsOfInterest[0].Name"),
                                          "DoseType": "Average"}, False),
)
READ_ONLY = re.compile(r"read.?only|can'?t set|cannot (be )?set|cannot be mutated|cannot assign|has no setter|"
                       r"not writable|no set method|property .* not settable", re.IGNORECASE)
# The contract items and commands (src/rs_emulator/data/contracts.json: 237 and 487);
# tests/test_probe_raystation.py keeps them equal.
ITEMS = {
    "Beam": ("ArcRotationDirection", "ArcStopGantryAngle", "BeamMU", "BeamQualityId", "Blocks", "Boli",
             "Compensator", "CouchPitchAngle", "CouchRollAngle", "CouchRotationAngle", "CreatedDuringOptimization",
             "DeliveryTechnique", "Description", "FilterTargetBeam", "FilterTargetRoi", "FilterTargetType",
             "FirstScattererId", "GantryAngle", "GazeAngles", "InitialCollimatorAngle", "InitialJawPositions",
             "IonWedge", "Isocenter", "LowerLayer", "MachineReference", "MaximumRange", "MetersetRateSettingId",
             "Name", "Number", "PatientPosition", "PlanGenerationTechnique", "PrimaryDosimeterUnit",
             "RadiationAtomicNumber", "RadiationMassNumber", "RangeModulatorId", "RangeOptionName", "RangeShifterId",
             "RepaintingOrder", "SecondScattererId", "Segments", "SnoutId", "SnoutPosition", "SobpWidth",
             "SourceAxisDistanceForDeviceScaling", "TreatmentMachineNameAlias", "UpperLayer"),
    "BeamSet": ("AccurateDoseAlgorithm", "Beams", "BrachyTreatmentSetup", "Comment", "DeliveryTechnique",
                "DependentSubStructureSet", "DicomExportProperties", "DicomPlanLabel", "DoseSpecificationPoints",
                "DrrSettings", "EnableDynamicTracking", "FractionDose", "FractionationPattern", "FrameOfReference",
                "IsRbeIncludedInIonTreatmentMachine", "MachineReference", "Modality", "ModificationInfo", "Number",
                "PatientPosition", "PatientSetup", "PlanGenerationTechnique", "PlanIntent", "Prescription",
                "PrescriptionNominalContributions", "RayCareCustomLabels", "Review"),
    "Case": ("AutoBreastSettings", "BackupPlans", "BodySite", "CaseName", "CaseSettings", "Comments", "Diagnosis",
             "EpisodeOfCare", "ExaminationGroups", "Examinations", "OcularSetupRadiographPairs", "PatientModel",
             "Photos", "Physician", "PlanExplorations", "Registrations", "RigidRegistrations",
             "StructureRegistrations", "Tags", "TreatmentDelivery", "TreatmentPlans"),
    "Examination": ("EquipmentInfo", "ImportFraction", "LaserExportReferencePoint", "Name", "PatientPosition",
                    "PostSetupCorrection", "Series", "Time"),
    "FractionDose": ("BeamDoses", "CustomDoseProperties", "DoseValues", "ForBeamSet", "ForBrachyTreatmentSetup",
                     "InDoseGrid", "ModificationInfo", "Name", "OnDensity", "PartialFractionDoseProperties",
                     "PerturbedDoseProperties", "VersioningStatus"),
    "OptimizationParameters": ("Algorithm", "BrachyTreatmentSetupSettings", "DoseCalculation", "DoseMimicParameters",
                               "FineTuningOptimizationSettings", "FluenceCalculation",
                               "PencilBeamScanningProperties", "RobustnessParameters", "TreatmentSetupSettings",
                               "TumorOverlapFraction", "UseTumorOverlapFraction"),
    "Patient": ("Cases", "Comments", "ContractInformation", "DateOfBirth", "Gender", "ImportLogs", "ModificationInfo",
                "Name", "PatientID"),
    "PatientModel": ("LinesOfInterest", "Materials", "PointsOfInterest", "RegionsOfInterest",
                     "RoiVisualizationSettings", "StructureRegistrationGroups", "StructureSets"),
    "Plan": ("AdaptionTo", "BackupPlans", "BeamSets", "Comments", "FractionNumber", "IsBackupPlan", "Name",
             "PlanGenerationProtocol", "PlanOptimizations", "PlannedBy", "Regimens", "Review", "TreatmentCourse",
             "TreatmentPhases", "VerificationPlans"),
    "PlanOptimization": ("AutoScaleManagers", "AutoScaleToPrescription", "BackgroundDose", "Constraints", "Mco",
                         "Objective", "OptimizationParameters", "OptimizationReferenceDose", "OptimizedBeamSets",
                         "OptimizedMachineLearningDose", "PlanningPhaseDose", "PlanningPhaseDoseDependencies",
                         "PreTreatment", "ProgressOfOptimization", "TotalDoseOnPartialTreatmentCourse",
                         "TreatmentCourseSource"),
    "Roi": ("Color", "DerivedRoiExpression", "ElasticityParameters", "ExcludeFromExport",
            "IsIncludedInCollisionCheck", "LockedPoiGeometries", "LockedRoiGeometries", "Name", "OrganData",
            "RoiMaterial", "RoiNumber", "RoiVisualizationSettings", "Type", "VisualizationDiameter"),
    "RoiGeometry": ("DicomImportHistory", "GeneratedGeometryStatus", "OfRoi", "PrimaryShape"),
    "Segment": ("ApertureContour", "BeamCurrentModulationId", "CollimatorAngle", "DoseRate",
                "FirstScattererUsedLollipops", "Fluence", "ImportedSourceToSurfaceDistance_ForDisplayUseOnly",
                "IonArcSegmentProperties", "JawPositions", "LeafPositions", "MaximumNozzleEquivalentThickness",
                "MaximumRange", "MinimumNozzleEquivalentThickness", "NominalEnergy", "RangeModulationGatingStartValue",
                "RangeModulationGatingStopValue", "RangeOptionId", "RangeShifterSetting", "RelativeWeight",
                "ScannedFieldSize", "SegmentNumber", "SobpWidth", "Spots", "ToshibaIntensity"),
    "Spots": ("Positions", "SpotGridSpacing", "SpotLineSpacingMode", "SpotSize", "SpotTuneId", "SpotsDelivery",
              "Weights"),
    "TotalDose": ("AutoRecomputeDoseValues", "DeleteOnDeletedConstituentDose", "DoseValues", "InDoseGrid",
                  "ModificationInfo", "Name", "OnDensity", "PerturbedDoseProperties", "VersioningStatus",
                  "WeightedDoseReferences"),
    "VerificationPlan": ("BeamSet", "DoseGrid", "DoseGridStructures", "ForTreatmentPlan", "OfRadiationSet",
                         "PhantomStudy"),
}
METHODS = {
    "Beam": ("AddEnergyLayerWithSpots", "AddOrEditCompensator", "AddOrEditIonBlock", "CenterBeamInField",
             "ComputeBeamSOBP", "ComputeCompensator", "ComputeIonBeamParameters", "ConformBlock", "ConformMlc",
             "ConvertSobpRangeAndWidthToNozzleSettings", "CreateCircularValidationBlockContour",
             "CreateMlcPositionsFromPolygon", "CreatePBSIonSegment", "CreateRectangularField",
             "CreateRectangularValidationBlockContour", "CreateSquareValidationBlockContour", "DeleteArcTrajectory",
             "DeleteSegment", "EditBeamLeafPositions", "EditGap", "EditSnoutPosition", "GetAirGap", "GetBEVImage",
             "GetBeamNP", "GetCentralAxisAirGap", "GetDRRImage", "GetDRRImageForSegment",
             "GetFirstScattererParameters", "GetIsocenterToBlockTrayDistance",
             "GetIsocenterToCompensatorTrayDistance", "GetMaximumRangeForMitsubishiAndSumitomoBeam", "GetMinAirGap",
             "GetNominalEnergy", "GetSSD", "GetSecondScattererParameters", "MakeBlockMillable", "ResetMlcPositions",
             "SetArcTrajectory", "SetArcTrajectoryFromTemplate", "SetBeamNP", "SetBolus",
             "SetDefaultSynchrotronDeliverySettings", "SetDoseSpecificationPoint", "SetGap",
             "SetInitialJawPositions", "SetIsocenter", "SetIsocenterToMidpointInExternal", "SetLayerRepainting",
             "SetSnout"),
    "BeamSet": ("AddBeamFromBeamCommissioningField", "AddCyberKnifeSegment", "AddOpposedBeam",
                "AddPoiPrescriptionDoseReference", "AddRoiPrescriptionDoseReference",
                "AddSitePrescriptionDoseReference", "AddVirtualBlock", "ApplyNamingConvention",
                "AutoBreastAddRoisAndBeams", "BeamSetIdentifier", "CheckBeamEntry", "CheckCyberKnifeDeliverability",
                "ClearBeams", "ClearROIFromTreatOrProtectUsageForAllBeams", "ClearUnusedIsocenters", "ComputeDose",
                "ComputeDoseOnAdditionalSets", "ComputePerturbedDose", "ConformAllIonApertures",
                "ConvertPBSArcBeamSetIntoPBS", "CopyAndReverseBeam", "CopyBeam", "CopyBeamFromBeamSet",
                "CopyBeamsFromBeamSet", "CreateAdaptedBeamSet", "CreateArcBeam", "CreateBnctBeam",
                "CreateBroadIonBeam", "CreateDefaultIsocenterData", "CreateDoseSpecificationPoint",
                "CreateEPIDResponse", "CreateEQD2Dose", "CreateElectronBeam", "CreatePBSIonBeam",
                "CreatePhotonBeam", "CreateQAPlan", "CreateRadiationSetScenarioGroup", "CreateReport",
                "CreateReportFromTemplateFile", "DeleteBeam", "DeleteBeamSet", "DeleteDoseSpecificationPoint",
                "DeletePrimaryPrescription", "DeleteSetupBeam", "EditBrachyRadiationSet",
                "EditShowBeamVisualization", "GenerateConformalArcSegments", "GetArcTrajectory", "GetDoseGrid",
                "GetDoseImages", "GetIsoCenterDoseImages", "GetIsocenterData", "GetOrderedIsocenters",
                "GetPlanningExamination", "GetRoiNamePixelData", "GetStructureSet", "GetTreatmentTechniqueType",
                "HasImportedDose", "IsApprovedToUseAsBackgroundDose", "MachineFeasibilityTest",
                "MergeAutoBreastBeams", "MergeBeamSegments", "PatientMarkingExport", "RemoveSetupBeams",
                "RemoveToleranceTable", "ReverseBeam", "RunAutomaticFieldInFieldPlanning", "RunAutomaticPlanning",
                "ScaleToDoseGoal", "ScaleToPrimaryPrescriptionDoseReference",
                "SelectToUseROIasTreatOrProtectForAllBeams", "SendTransferredPlanToRayGateway",
                "SetAllowIncreasedPitchCorrection", "SetAutoScaleToPrimaryPrescription", "SetBeamIsVisible",
                "SetBeamIsocenterColorVisualization", "SetCollimatorAngleInitializationSetting",
                "SetCollimatorAngleInitializationSettingForAllBeams", "SetCurrent", "SetDefaultDoseGrid",
                "SetDefaultFractionationPattern", "SetDicomExportProperties", "SetIndividualBeamColorVisualization",
                "SetJawSetback", "SetLeafPositioningThreshold", "SetMUAndComputeDose", "SetMotionSynchronization",
                "SetPatientSetupTechnique", "SetRayCareCustomLabels", "SetRbeModelReference",
                "SetRestrictCollimatorAngleForSmartAngles", "SetStandardBeamColorVisualization",
                "SetToleranceTable", "SetTreatmentTechnique", "SortSpots", "SplitBeamSegmentsIntoBeams",
                "TreatAndProtect", "UpdateDoseGrid", "UpdateSetupBeams"),
    "Case": ("AddAdaptedPlanAndBeamSets", "AddBrachyTreatmentPlan", "AddCustomEvaluationDose", "AddNewAdaptedPlan",
             "AddNewPlan", "AddNewPlanFromBeamSets", "ComputeGrayLevelBasedRigidRegistration",
             "ComputeROIBasedFoRRegistration", "CopyAndAdjustTomoPlanToNewMachine", "CopyExplorationPlanToPlanList",
             "CopyMultipleExplorationPlansToPlanList", "CopyMultiplePlansToExploration", "CopyPlan",
             "CopyPlanExploration", "CopyPlanToExploration", "Create4DCTProjection", "CreateBreastPlan",
             "CreateDefaultVSimPlan", "CreateExaminationGroup", "CreateNamedIdentityFrameOfReferenceRegistration",
             "CreateNamedIdentityImageRegistration", "CreateNewCorrectedCbct", "CreateNewVirtualCt",
             "CreateOrUpdateSettings", "CreatePlanExploration", "CreateSummedDose",
             "CreateTreatmentPlanFromValidationDataSet", "DeleteExamination", "DeleteExaminationGroup",
             "DeleteOcularSetupRadiographPair", "DeletePhoto", "DeleteStructureRegistrations",
             "EditCaseInformation", "EditPatientTags", "GenerateOrganMotionExaminationGroup",
             "GenerateOrganMotionExaminationGroupForTranslationList", "GetTotalTransformForExaminations",
             "GetTransform", "GetTransformForExaminations", "ImageSimilarityForRigidRegistration", "ImportPhoto",
             "LoadExamination", "LoadPlan", "LoadTreatmentCourse", "MapDose", "MapPoiGeometriesDeformably",
             "MapPoiGeometriesRigidly", "MapRoiGeometriesDeformably", "MapRoiGeometriesRigidly", "OutlineMbsMesh",
             "QueryPlanInfo", "RecomputeOrganMotionExaminations", "RemoveFrameOfReferenceRegistration",
             "RemoveImageRegistration", "SavePrimaryExamination", "SaveSecondaryExamination",
             "ScriptableDicomExport", "ScriptableDicomVSimImport", "ScriptableDicomVsimExport", "SetCurrent",
             "SetFoRRegistrationMatrix", "SetFoRRegistrationRigidTransformation",
             "SetRegistrationAsTreatmentPositionAlignment", "SimilarityForRigidlyMappedRoiGeometry", "SumTwoDoses",
             "TagPlan", "TagStructureSet", "TransformPointFromExaminationToExamination",
             "TransformPointFromExaminationToExaminationUsingTotalTransform", "TransformPointFromFoRToFoR",
             "UntagPlan", "UntagStructureSet"),
    "ClinicDB": ("CreateNewTag", "DeleteTag", "EditTagName", "GetSiteSettings", "ImportVolumeRenderingTemplate",
                 "QueryScriptingEnvironmentInfo"),
    "Examination": ("AssignToNewFrameOfReference", "GetAcquisitionDataFromDicom", "GetCtToDensityTableForCbctImage",
                    "GetDensityThresholdsForCbctImage", "GetExaminationDateTime", "GetProtocolName",
                    "GetStoredDicomTagValueForVerification", "RunDeepLearningSegmentationComposite",
                    "RunDeepLearningSegmentationWithCustomRoiNames", "RunOarSegmentation", "SetPrimary",
                    "SetSecondary", "SetTreatmentPositionAlignmentRegistration", "TransformCbctValueToHU",
                    "TransformHUToCbctValue", "WriteStoredDicomDataSetToFileForVerification"),
    "FractionDose": ("DeleteEvaluationDose", "GetCoordinateOfMaxDose", "GetDoseAtRelativeVolumes", "GetDoseGridRoi",
                     "GetDoseStatistic", "GetRelativeVolumeAtDoseValues", "GetTransformedAndResampledDoseValues",
                     "InterpolateDoseInPoint", "InterpolateDoseInPoints", "SetDoseValues", "SetWeightedDose",
                     "UpdateDoseGridStructures"),
    "MachineDB": ("GetCbctImagingSystemsNameAndCommissionTime", "GetCtImagingSystemsNameAndCommissionTime",
                  "GetCyberKnifeNodeSet", "GetLatestCyberKnifeMachineParametersInfo", "GetTreatmentMachine",
                  "QueryCommissionedMachineInfo", "QueryTemplateMachineInfo", "QueryUncommissionedMachineInfo"),
    "OptimizationParameters": ("SaveRobustnessParameters",),
    "Patient": ("CalculateGammaForFractionDose", "CalculateGammaForFractionDoseII", "EditRoiLineWidthVisualization",
                "EditShowDoseGridVisualization", "EditShowDoseVisualization", "GetAlphabeticPatientName",
                "GetIdeographicPatientName", "GetImagingSystemsNames", "GetPhoneticPatientName", "GetPoiVisibility",
                "GetRoiVisibility", "ImportDataFromPath", "ImportDataFromRepository",
                "ImportDataFromRepositoryByAETitle", "Save", "Set2DvisualizationForRoi", "SetAlphabeticPatientName",
                "SetContractInformation", "SetIdeographicPatientName", "SetPatientInformation",
                "SetPhoneticPatientName", "SetPoiVisibility", "SetRoiVisibility",
                "SetShowDoseGridOutlineVisualization", "SetShowDoseGridVoxelsVisualization"),
    "PatientDB": ("BackupPatient", "CopyBeamToBeamCommissioningField", "CreatePatient",
                  "CreateRTIonToleranceTableTemplate", "CreateRTToleranceTableTemplate", "CreateStructureTemplate",
                  "CreateTemplateArcTrajectory", "DeleteTemplateArcTrajectory", "GetArcTrajectoryTemplateNames",
                  "GetBeamListTemplateInfo", "GetClinicalGoalTemplateInfo", "GetColorMapTemplateInfo",
                  "GetEndpointsForRoi", "GetMbsModelTemplateInfo", "GetOptimizationFunctionTemplateInfo",
                  "GetPatientModelTemplateInfo", "GetPlanExplorationTemplateInfo", "GetRbeModel",
                  "GetResponseParametersTemplateInfo", "GetTemplateMaterialNames", "GetTemplateMaterials",
                  "GetToleranceTableTemplateInfo", "GetTumorStagesForRoi", "ImportPatientFromPath",
                  "ImportPatientFromRepository", "ImportPatientFromRepositoryByAETitle", "ImportStructureTemplate",
                  "ListAllBeamCommissioningFieldNames", "LoadBackupPlanProtocol", "LoadBeamCommissioningField",
                  "LoadPatient", "LoadTemplateArcTrajectory", "LoadTemplateBeamList", "LoadTemplateClinicalGoals",
                  "LoadTemplateColorMap", "LoadTemplateMbsModel", "LoadTemplateOptimizationFunctions",
                  "LoadTemplatePatientModel", "LoadTemplatePlanExplorations", "LoadTemplateResponseParameters",
                  "LoadTemplateToleranceTable", "LoadTreatmentCourse", "QueryCaseInfo", "QueryExaminationInfo",
                  "QueryInstancesFromPath", "QueryInstancesFromRepository", "QueryInstancesFromRepositoryByAETitle",
                  "QueryPatientInfo", "QueryPatientsFromPath", "QueryPatientsFromRepository",
                  "QueryPatientsFromRepositoryByTitle", "QueryPlanInfo", "QuerySeriesFromPath",
                  "QuerySeriesFromRepository", "QuerySeriesFromRepositoryByAETitle", "QueryStudiesFromPath",
                  "QueryStudiesFromRepository", "QueryStudiesFromRepositoryByAETitle",
                  "RemoveBeamCommissioningField", "RenameTemplateArcTrajectory", "RestoreTreatmentCourse",
                  "RunMachineLearningModel", "ScriptableBomb", "TransferPatientAnonymized",
                  "UnloadBeamCommissioningField"),
    "PatientModel": ("AdaptMbsMeshes", "ApplyAutoBreastAtlas", "ComputeBoundingBoxesFromRigidRegistration",
                     "CopyRoiGeometries", "CopyRoiGeometry", "CreateAndRegisterAvatar",
                     "CreateBiomechanicalDeformableRegistrationGroup", "CreateBoundaryConditionsForMorfeus",
                     "CreateControllingRoiGeometries", "CreateCouchPoint",
                     "CreateHybridDeformableRegistrationGroup", "CreateIsocentersFromMarkersInCtImages",
                     "CreateLoi", "CreateMaterial", "CreatePoi", "CreatePredefinedBrachyChannel", "CreateRoi",
                     "CreateStructuresFromAtlas", "CreateStructuresFromTemplate",
                     "CreateTriangleMeshesForBiomechanicalDir", "DetectBreastMarkers", "DetectChannels",
                     "GaussianSmoothingOfRoi", "GetAlgorithmSettingsForHybridDIR",
                     "GetAlgorithmSettingsForHybridDIRWithMutualInformation", "GetRoiNameWithRespectToExistingRois",
                     "GetUniqueRoiName", "MBSAutoInitializer", "MeshSeparationOfBoundaryConditionsForMorfeus",
                     "MorphologicalOpeningOfRoi", "RemoveMaterial", "RoiSubtractionPostProcessing",
                     "SetVoxelValuesForRois", "ToggleExcludeFromExport", "UpdateDerivedGeometries"),
    "Plan": ("AddNewAutomaticPlanningBeamSet", "AddNewBeamSet", "AddNewCyberKnifeMachineQaBeamSet",
             "AutomaticPlanningPreprocessing", "CopyBeamSetAndOptimizationProblemToCurrentPlan",
             "CreateAlternativePlan", "EditBrachyOptimizationSettings", "EditBrachyTreatmentPlan",
             "GetTotalDoseGrid", "GetTotalDoseStructureSet", "GetTotalPlanDoseImages",
             "InitializeDoseTrackingFromPlan", "LoadBeamSet", "QueryBeamSetInfo",
             "SetBeamSetsToOptimizeSimultaneously", "SetCurrent", "SetDefaultViewPosition",
             "SetReportViewPositions", "UnsetBeamSetsToOptimizeSimultaneously", "UpdateDependency"),
    "PlanOptimization": ("AddBiologicalOptimizationFunction", "AddMcoCreateDeliverablePlanFunctions",
                         "AddOnesidedUniformRefDoseFunction", "AddOptimizationFunction",
                         "AddOptimizationReferenceDose", "AddReferenceIsoDoseVolumeFunction",
                         "AddReferenceOptimizationFunction", "AddWeightedOptimizationFunction",
                         "ApplyOptimizationTemplate", "ClearConstituentFunctions", "CreateMco", "ResetOptimization",
                         "RunFineTuningOptimization", "RunOptimization", "RunReduceOARDoseOptimization"),
    "Roi": ("AdaptMbsMesh", "BoneSegmentationByRegionGrowing", "CreateAlgebraGeometry", "CreateBoxGeometry",
            "CreateControllingRoiGeometry", "CreateCylinderGeometry", "CreateDirectionalMarginGeometry",
            "CreateExternalGeometries", "CreateExternalGeometry", "CreateFieldOfViewROI", "CreateITV",
            "CreateMarginGeometry", "CreateRoiGeometryFromDose", "CreateSphereGeometry", "CreateWallGeometry",
            "DeleteExpression", "DeleteRoi", "EditLoi", "FlipLoi", "GrayLevelThreshold", "SetAlgebraExpression",
            "SetAsExternal", "SetMarginExpression", "SetRoiMaterial", "SetWallExpression", "TransformROI3D",
            "UpdateDerivedGeometry", "VolumeThreshold"),
    "RoiGeometry": ("DeleteRoiGeometry", "EditEyeExternal", "ExportRoiGeometryAsMetaImage",
                    "ExportRoiGeometryAsSTL", "GenerateTumorModelGeometry", "GetBoundingBox", "GetCenterOfRoi",
                    "GetCoordinateForMaxGrayLevel", "GetDependentRois", "GetRoiGeometryAsVoxels", "GetRoiVolume",
                    "HasContours", "ImportRoiGeometryFromSTL", "IsRoiGeometryEditable", "SetRepresentation"),
    "Segment": ("EditNominalEnergy", "EditSegmentIntensity", "GetBEVImageOfSegment", "RemoveEnergyLayer"),
    "Spots": ("AddSpot", "RemoveSpots"),
    "TotalDose": ("DeleteEvaluationDose", "GetCoordinateOfMaxDose", "GetDoseAtRelativeVolumes", "GetDoseGridRoi",
                  "GetDoseStatistic", "GetRelativeVolumeAtDoseValues", "GetTransformedAndResampledDoseValues",
                  "InterpolateDoseInPoint", "InterpolateDoseInPoints", "RenameCompositeEvaluationDose",
                  "SetDoseValues", "SetWeightedDose", "UpdateDoseGridStructures"),
    "VerificationPlan": ("ScriptableQADicomExport", "UpdateVerificationPlanDoseGrid"),
}
FREE_TEXT = {"Comment", "Comments", "Description", "Diagnosis", "Physician"}
HELP_LINE = re.compile(r"^\s*\| {4}([A-Za-z_]\w*) (?:\((get|set|get/set)\)|-> (ScriptObject|ScriptCollection))\s*$")
HEADER = re.compile(r"( *)([A-Za-z_]\w*)\(([^()]*)\)\s*")
SECTION = re.compile(r"( *)(Parameters|Returns|Raises|Exceptions|Example|Examples|Notes|Warnings):\s*")
INSTANCE_HEADER = re.compile(r"(?m)^[ \t]*<<ScriptObject\b[^\r\n]*")
REDACTED = "<redacted>"
START = time.perf_counter()


def log(message):
    if VERBOSE:
        print("[probe_raystation %.1fs] %s" % (time.perf_counter() - START, message))


# ---- shared helpers -------------------------------------------------------------------------------------------

def has(obj, name):
    """hasattr that also survives RayStation objects, which raise KeyError for a missing attribute."""
    try:
        getattr(obj, name)
    except Exception:
        return False
    return True


def resolve(roots, path):
    """The object at path ('BeamSet.Beams[0]'), starting from roots[first part]."""
    parts = path.split(".")
    obj = roots[parts[0]]
    for part in parts[1:]:
        match = re.fullmatch(r"(\w+)(?:\[(\d+)\])?", part)
        if match is None:
            raise ValueError("bad path part %r in %s" % (part, path))
        name, index = match.groups()
        obj = getattr(obj, name)
        if index is not None:
            obj = obj[int(index)]
    return obj


def secrets_of(patient):
    """Name parts (3+ characters) and ID of the patient, for redaction."""
    found = set()
    for name in ("Name", "PatientID"):
        try:
            found.update(p for p in re.split(r"[\^\s,]+", str(getattr(patient, name))) if len(p) >= 3)
        except Exception as error:
            print("Patient.%s unreadable (%s): only Patient items and free text are redacted" % (name, error))
    return found


def scrub(text, secrets):
    """text with every secret replaced by REDACTED."""
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


def message(error, secrets):
    """'Type: text' of an exception, cut to MAX_MESSAGE characters, with the patient's name and ID redacted."""
    return scrub("%s: %s" % (type(error).__name__, error), secrets)[:MAX_MESSAGE]


def dir_names(value):
    """Public dir() names of an object ([] when dir() fails)."""
    try:
        return sorted(n for n in dir(value) if isinstance(n, str) and not n.startswith("_"))
    except Exception as error:
        log("dir() failed on a %s: %s" % (type(value).__name__, error))
        return []


# ---- objects: help and dir() ----------------------------------------------------------------------------------

def read_objects(roots, secrets=(), paths=PATHS):
    """{kind: {path, py_type, help, dir} or {path, unreachable}} for every path."""
    found = {}
    for kind, path in paths.items():
        try:
            obj = resolve(roots, path)
        except Exception as error:
            found[kind] = {"path": path, "unreachable": message(error, secrets)}
            continue
        found[kind] = {"path": path, "py_type": type(obj).__name__, "py_module": type(obj).__module__,
                       "help": object_help(obj, secrets), "dir": dir_names(obj)}
    return found


def object_help(obj, secrets):
    """An object's RayStation help with its instance header and the patient's name/ID redacted (a non-text
    __doc__ as it is)."""
    documentation = getattr(obj, "__doc__", None)
    if not isinstance(documentation, str):
        return documentation
    return scrub(INSTANCE_HEADER.sub("<<ScriptObject instance details omitted>>", documentation), secrets)


# ---- items ----------------------------------------------------------------------------------------------------

def help_lines(text):
    """[(name, access)] of the items in a RayStation help text; access is get, get/set, ScriptObject or
    ScriptCollection."""
    lines = (text if isinstance(text, str) else "").replace("\r", "").split("\n")
    return [(m.group(1), m.group(2) or m.group(3)) for m in map(HELP_LINE.match, lines) if m]


def help_items(obj):
    """help_lines of an object's help."""
    return help_lines(getattr(obj, "__doc__", None))


def text(value, hide):
    """str(value) cut to MAX_TEXT characters, or REDACTED when hide(text) is true."""
    shown = str(value)
    return REDACTED if hide(shown) else shown[:MAX_TEXT] + ("..." if len(shown) > MAX_TEXT else "")


def scalar(value, hide):
    """The value of a number, flag, text or point as JSON, or raise TypeError for anything else."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return text(value, hide)
    if has(value, "x") and has(value, "y") and not help_items(value):
        return dict({"x": value.x, "y": value.y}, **({"z": value.z} if has(value, "z") else {}))
    raise TypeError(type(value).__name__)


def elements(value):
    """(length, first SAMPLE elements) of a list, array or collection, or None for anything else."""
    if isinstance(value, (str, bytes, dict)) or help_items(value):
        return None
    try:
        count = len(value)
        return count, [value[i] for i in range(min(count, SAMPLE))]
    except Exception:
        return None  # e.g. a .NET DateTime: not indexable


def describe(value, hide):
    """The record fields for one item's value; hide(text) says whether a text must be redacted."""
    record: dict = {"py_type": type(value).__name__}
    if value is None:
        return dict(record, result="none")
    found = elements(value)
    if found is not None:
        count, first = found
        record.update(result="collection", count=count)
        if first:
            record["element_type"] = type(first[0]).__name__
            try:
                record["sample"] = [scalar(v, hide) for v in first]
            except TypeError:
                record["members"] = help_items(first[0])
        return record
    members = help_items(value)
    if members:
        return dict(record, result="object", members=members)
    try:
        return dict(record, result="value", value=scalar(value, hide))
    except TypeError:  # e.g. a value record (MachineReference), DateTime, enum or color: no help
        return dict(record, result="value", value=text(value, hide), attributes=dir_names(value)[:40])


def probe_items(roots, secrets=(), paths=PATHS, items=ITEMS):
    """One record per contract item and per new help item, for every type that has items."""
    results = []
    for kind, path in paths.items():
        names = items.get(kind, ())
        if not names:
            continue
        try:
            obj = resolve(roots, path)
        except Exception as error:
            detail = message(error, secrets)
            results += [{"type": kind, "path": path, "name": n, "help": None, "result": "unreachable",
                         "detail": detail} for n in names]
            continue
        listed = dict(help_items(obj))
        new = [n for n in listed if n not in names]
        for name in list(names) + new:
            hidden = kind == "Patient" or name in FREE_TEXT
            hide = (lambda s, hidden=hidden: hidden or any(p in s for p in secrets))
            record = {"type": kind, "path": path, "name": name, "help": listed.get(name)}
            if name in new:
                record["new"] = True
            try:
                record.update(describe(getattr(obj, name), hide))
            except Exception as error:
                record.update(result="unreadable", detail=message(error, secrets))
            results.append(record)
        log("items %s (%s): %d, %d new" % (kind, path, len(names), len(new)))
    return results


# ---- commands -------------------------------------------------------------------------------------------------

def section(block, label):
    """The lines under 'label:' in one command's help block, up to the next section at the same depth."""
    lines, depth = [], None
    for line in block:
        match = SECTION.fullmatch(line)
        if match and depth is not None and len(match.group(1)) <= depth:
            break
        if match and depth is None and match.group(2) == label:
            depth = len(match.group(1))
        elif depth is not None:
            lines.append(line)
    return lines


def help_methods(obj):
    """{name: {header, arguments, returns}} of the 'Methods defined here:' part of an object's help."""
    lines = [re.sub(r"^[ \t]*\| ?", "", line) for line in (getattr(obj, "__doc__", None) or "").replace("\r", "")
             .split("\n")]
    start = next((i + 1 for i, line in enumerate(lines) if line.strip() == "Methods defined here:"), None)
    if start is None:
        return {}
    heads = [(i, len(m.group(1)), m.group(2), m.group(3)) for i in range(start, len(lines))
             for m in [HEADER.fullmatch(lines[i])] if m]
    if not heads:
        return {}
    indent = min(h[1] for h in heads)
    end = next((i for i in range(start, len(lines)) if len(lines[i]) - len(lines[i].lstrip()) <= indent and
                re.match(r"(Data descriptors|Data and other attributes|Properties|Attributes)", lines[i].strip())),
               len(lines))
    heads = [h for h in heads if h[1] == indent and h[0] < end]
    found = {}
    for k, (i, _, name, inside_) in enumerate(heads):
        block = [line[indent:] for line in lines[i + 1:heads[k + 1][0] if k + 1 < len(heads) else end]]
        named = [(len(m.group(1)), m.group(2)) for line in section(block, "Parameters")
                 for m in [re.match(r"( *)([A-Za-z_]\w*)\s+-\s+", line)] if m]
        depth = min((d for d, _ in named), default=0)
        found[name] = {"header": "%s(%s)" % (name, inside_), "arguments": [n for d, n in named if d == depth],
                       "returns": " ".join(line.strip() for line in section(block, "Returns")).strip()}
    return found


def net_type(value):
    """The .NET type name of a pythonnet object, or None for a plain Python object."""
    try:
        return str(value.GetType().FullName)
    except Exception:
        return None


def parameter_default(parameter):
    """str of a .NET parameter's default; a metadata-only (reflection-only) parameter refuses DefaultValue and
    answers RawDefaultValue."""
    try:
        return str(parameter.DefaultValue)
    except Exception:
        return str(parameter.RawDefaultValue)


def net_signature(method):
    """{parameters [{name, type, optional, default}], returns} of a .NET MethodInfo-like object, or None."""
    try:
        parameters = [{"name": str(p.Name), "type": str(p.ParameterType.FullName or p.ParameterType.Name),
                       "optional": bool(p.IsOptional), "default": parameter_default(p) if p.IsOptional else None}
                      for p in method.GetParameters()]
    except Exception:
        return None
    try:
        returns = str(method.ReturnType.FullName)
    except Exception:
        returns = None
    return {"parameters": parameters, "returns": returns}


def describe_value(value):
    """Python type, .NET type and, for reflection objects, the .NET signature of one attribute value."""
    record = {"py_type": type(value).__name__, "callable": callable(value)}
    kind = net_type(value)
    if kind:
        record["net_type"] = kind
        signature = net_signature(value)
        if signature:
            record["net_signature"] = signature
    return record


PRINTING = {"_help"}  # connect's _help prints the help when read (it filled the RayStation log, 2026-11-27 18:17)


def attribute_names(value):
    """Non-dunder attribute names of an object: its instance dictionary first, then dir(); never PRINTING."""
    names = [n for n in (getattr(value, "__dict__", {}) or {}) if n not in PRINTING]
    try:
        names += [n for n in dir(value) if not n.startswith("__") and n not in names and n not in PRINTING]
    except Exception as error:
        log("dir() failed on a %s: %s" % (type(value).__name__, error))
    return names


def inside(value):
    """{attribute: description} one level into an object; reads attributes, calls nothing."""
    found = {}
    for name in attribute_names(value)[:60]:
        try:
            found[name] = describe_value(getattr(value, name))
        except Exception as error:
            found[name] = {"error": "%s: %s" % (type(error).__name__, str(error)[:200])}
    return found


def python_signature(member):
    """(inspect.signature text or None, its error or None, __text_signature__ or None)."""
    text_signature = getattr(member, "__text_signature__", None)
    try:
        return str(inspect.signature(member)), None, text_signature
    except Exception as error:
        return None, "%s: %s" % (type(error).__name__, error), text_signature


def anatomy(value):
    """The .NET type behind value and behind its .NET-valued attributes: methods with parameters, properties."""
    targets = [("self", value)] + [(n, getattr(value, n, None)) for n in attribute_names(value)[:60]]
    found = {}
    for name, target in targets:
        kind = net_type(target)
        if not kind or kind in [f["net_type"] for f in found.values()]:
            continue
        net = target.GetType()
        try:
            methods = [dict(name=str(m.Name), **(net_signature(m) or {})) for m in net.GetMethods()][:MAX_NET_METHODS]
            properties = [str(p.Name) for p in net.GetProperties()][:MAX_NET_METHODS]
        except Exception as error:
            methods, properties = [], ["%s: %s" % (type(error).__name__, error)]
        found[name] = {"net_type": kind, "methods": methods, "properties": properties}
    return found


def inspect_commands(roots, secrets=(), paths=PATHS, methods=METHODS):
    """One record per contract command and per new help command (looked up, never called), and the anatomy."""
    results, anatomies = [], {}
    for kind, path in paths.items():
        try:
            obj = resolve(roots, path)
        except Exception as error:
            detail = message(error, secrets)
            results += [{"type": kind, "path": path, "name": n, "result": "unreachable", "detail": detail}
                        for n in methods[kind]]
            continue
        if "object" not in anatomies:
            anatomies["object"] = {"path": path, "py_type": type(obj).__name__, "attributes": inside(obj),
                                       "net": anatomy(obj)}
        documented = help_methods(obj)
        new = [n for n in documented if n not in methods[kind]]
        for name in list(methods[kind]) + new:
            record = {"type": kind, "path": path, "name": name, "help": documented.get(name)}
            if name in new:
                record["new"] = True
            try:
                member = getattr(obj, name)
            except Exception as error:
                record.update(result="missing", detail=message(error, secrets))
                results.append(record)
                continue
            signature, error, text_signature = python_signature(member)
            record.update(result="found", wrapper=type(member).__name__, signature=signature,
                          signature_error=error, text_signature=text_signature, inside=inside(member))
            if "command" not in anatomies:
                anatomies["command"] = {"path": path, "name": name, "py_type": type(member).__name__, "net": anatomy(member)}
            results.append(record)
        log("commands %s (%s): %d, %d new" % (kind, path, len(methods[kind]), len(new)))
    return results, anatomies


def try_bogus(obj, name, secrets):
    """('refused', message) or ('EXECUTED', result type) for one call with only the made-up keyword."""
    try:
        result = getattr(obj, name)(**{BOGUS: 0})
    except Exception as error:
        return "refused", message(error, secrets)
    return "EXECUTED", type(result).__name__


def validate_commands(roots, secrets=(), paths=PATHS, methods=METHODS):
    """The calibration call, then one made-up-keyword call per command until any call executes."""
    kind, name = CALIBRATION
    try:
        calibration = try_bogus(resolve(roots, paths[kind]), name, secrets)
    except Exception as error:
        return [{"type": kind, "name": name, "result": "unreachable", "detail": message(error, secrets)}]
    records = [{"type": kind, "name": name, "result": calibration[0], "detail": calibration[1], "calibration": True}]
    if calibration[0] != "refused":
        log("calibration executed: the made-up keyword is ignored, validation stops")
        return records
    for kind, path in paths.items():
        try:
            obj = resolve(roots, path)
        except Exception as error:
            log("%s unreachable: %s" % (path, error))
            continue
        for name in methods[kind]:
            if NEVER_CALL.search(name):
                records.append({"type": kind, "name": name, "result": "never called", "detail": NEVER_CALL.pattern})
                continue
            result, detail = try_bogus(obj, name, secrets)
            records.append({"type": kind, "name": name, "result": result, "detail": detail})
            if result == "EXECUTED":
                print("%s.%s ran with a made-up keyword: validation stops. Close the patient WITHOUT saving."
                      % (kind, name))
                return records
        log("validated %s" % kind)
    return records


# ---- sources --------------------------------------------------------------------------------------------------

def package_folders(name):
    """The folders of a package, without importing it: an imported one's __path__ or __file__ folder, else what
    importlib finds (a namespace package such as raystation has folders but no __file__)."""
    module = sys.modules.get(name)
    if module is not None:
        folders = list(getattr(module, "__path__", None) or [])
        file = getattr(module, "__file__", None)
        return folders or ([os.path.dirname(file)] if file else [])
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError) as error:
        log("%s not found: %s" % (name, error))
        return []
    if spec is None:
        return []
    return list(spec.submodule_search_locations or []) or ([os.path.dirname(spec.origin)] if spec.origin else [])


def distribution_files(prefix):
    """{distribution/relative path: absolute path} of the .py/.pyi files of installed distributions whose name
    starts with prefix (raystation.v2025)."""
    try:
        from importlib import metadata
        found = {}
        for dist in metadata.distributions():
            name = str(dist.metadata["Name"] or "")
            if name.lower().startswith(prefix):
                for file in dist.files or []:
                    if str(file).endswith((".py", ".pyi")):
                        found["%s/%s" % (name, str(file).replace(os.sep, "/"))] = str(dist.locate_file(file))
        return found
    except Exception as error:
        log("distributions unreadable: %s" % error)
        return {}


def read_sources(packages=("connect", "raystation"), distributions=("raystation",)):
    """{package/relative path: text} of the .py/.pyi files of the packages and of the distributions, up to
    MAX_SOURCE_CHARS in total (None for a file over it); nothing is imported."""
    files = {}
    for package in packages:
        for root in package_folders(package):
            for base, subdirs, names in os.walk(root):
                subdirs[:] = sorted(d for d in subdirs if d != "__pycache__")
                for file in sorted(f for f in names if f.endswith((".py", ".pyi"))):
                    path = os.path.join(base, file)
                    files["%s/%s" % (package, os.path.relpath(path, root).replace(os.sep, "/"))] = path
    for prefix in distributions:
        seen = {os.path.realpath(path) for path in files.values()}
        files.update({k: v for k, v in distribution_files(prefix).items() if os.path.realpath(v) not in seen})
    found, total = {}, 0
    for key in sorted(files):
        with open(files[key], encoding="utf-8", errors="replace") as handle:
            content = handle.read()
        if total + len(content) > MAX_SOURCE_CHARS:
            found[key] = None
            continue
        total += len(content)
        found[key] = content
    return found


# ---- devices: range shifters and leaves -----------------------------------------------------------------------

def attempt(read, secrets=()):
    """read() or {"error": message} when it raises."""
    try:
        return read()
    except Exception as error:
        return {"error": message(error, secrets)}


def element_facts(part):
    """Type, dtype, shape, length, min and max of one element of LeafPositions (an ndarray in RayStation)."""
    record = {"py_type": type(part).__name__}
    for key in ("dtype", "shape"):
        if has(part, key):
            record[key] = str(getattr(part, key))
    try:
        values = [float(v) for v in part]
    except Exception as error:
        return dict(record, error="%s: %s" % (type(error).__name__, error))
    return dict(record, length=len(values), min=min(values, default=None), max=max(values, default=None))


def array_facts(value):
    """Type, number of elements and their facts (first 4) of a LeafPositions value."""
    record = {"py_type": type(value).__name__}
    if value is None:
        return record
    try:
        parts = list(value)
    except Exception as error:
        return dict(record, error="%s: %s" % (type(error).__name__, error))
    return dict(record, count=len(parts), elements=[element_facts(p) for p in parts[:4]])


def machine_range_shifters(machine_db, name):
    """{RangeShifterId: Name} of a machine, read as the batch's machine_rules does."""
    machine = machine_db.GetTreatmentMachine(machineName=name, lockMode=None)
    return {str(r.RangeShifterId): str(r.Name) for r in machine.RangeShifters or []}


def beam_record(plan, beam_set, beam, listed, secrets):
    """What one beam says about its range shifter and its first layer's leaves."""
    shifter = attempt(lambda: beam.RangeShifterId, secrets)
    record = {"plan": attempt(lambda: scrub(str(plan.Name), secrets), secrets),
              "beam_set": attempt(lambda: scrub(str(beam_set.DicomPlanLabel), secrets), secrets),
              "beam": attempt(lambda: scrub(str(beam.Name), secrets), secrets),
              "RangeShifterId": shifter if shifter is None or isinstance(shifter, dict) else str(shifter),
              "RangeShifterId_type": type(shifter).__name__,
              "RangeModulatorId": attempt(lambda: str(beam.RangeModulatorId), secrets),
              "SnoutId": attempt(lambda: str(beam.SnoutId), secrets),
              "layers": attempt(lambda: len(beam.Segments), secrets)}
    if isinstance(listed, dict) and "error" not in listed and isinstance(record["RangeShifterId"], str):
        record["listed_by_machine"] = listed.get(record["RangeShifterId"])  # its Name, or None: not listed
    if isinstance(record["layers"], int) and record["layers"]:
        layer = beam.Segments[0]
        record["first_layer"] = {
            "RangeShifterSetting": attempt(lambda: describe(layer.RangeShifterSetting, lambda _: False), secrets),
            "LeafPositions": attempt(lambda: array_facts(layer.LeafPositions), secrets)}
    return record


def beam_devices(roots, secrets=(), limit=MAX_BEAMS):
    """{machines: {name: {RangeShifterId: Name}}, beams: [beam_record]} over every plan of the current case."""
    machines, beams = {}, []
    if "Case" not in roots:
        return {"machines": machines, "beams": beams}
    for plan in roots["Case"].TreatmentPlans:
        for beam_set in plan.BeamSets:
            name = attempt(lambda beam_set=beam_set: str(beam_set.MachineReference.MachineName), secrets)
            if isinstance(name, str) and name not in machines and "MachineDB" in roots:
                machines[name] = attempt(lambda name=name: machine_range_shifters(roots["MachineDB"], name), secrets)
            for beam in beam_set.Beams:
                if len(beams) >= limit:
                    log("devices: stopped at MAX_BEAMS %d" % limit)
                    return {"machines": machines, "beams": beams}
                beams.append(dict(beam_record(plan, beam_set, beam, machines.get(name), secrets), machine=name))
    log("devices: %d beams, %d machines" % (len(beams), len(machines)))
    return {"machines": machines, "beams": beams}


def shifter_kind(record):
    """What a beam's RangeShifterId reading is: None, the zero GUID, listed or not by its machine, or unread."""
    value = record["RangeShifterId"]
    if value is None:
        return "None"
    if isinstance(value, dict):
        return "unreadable"
    if value == ZERO_GUID:
        return "zero GUID"
    if "listed_by_machine" not in record:
        return "an ID (machine list unread)"
    return "listed by the machine" if record["listed_by_machine"] else "not listed by the machine"


def leaf_kind(record):
    """'<type> of <n>: <element type> <length>, ...' of a beam's first-layer LeafPositions."""
    facts = (record.get("first_layer") or {}).get("LeafPositions")
    if isinstance(facts, dict) and facts.get("py_type") == "NoneType":
        return "None"
    if not isinstance(facts, dict) or "count" not in facts:
        return "unread"
    parts = ["%s %s" % (e.get("dtype") or e["py_type"], e.get("length", "?")) for e in facts["elements"]]
    return "%s of %d" % (facts["py_type"], facts["count"]) + (": " + ", ".join(parts) if parts else "")


# ---- bridge: the scripting service's metadata -----------------------------------------------------------------

def dotnet():
    """The pythonnet System namespace, or None off RayStation."""
    try:
        return importlib.import_module("System")
    except ImportError as error:
        log("no pythonnet (%s)" % error)
        return None


def out_call(method, *args):
    """(return value, out value) of a .NET call with one out parameter: pythonnet 2.5 takes a placeholder (None)
    in the out position and returns both as a tuple."""
    result = method(*args)
    if isinstance(result, tuple) and len(result) == 2:
        return result[0], result[1]
    raise TypeError("expected (result, out value), got a %s" % type(result).__name__)


def checked(result):
    """The MessageResult's error text, or None when its Condition is Success."""
    condition = str(getattr(result, "Condition", "Success"))
    return None if condition in ("Success", "0") else "%s: %s" % (condition, getattr(result, "ErrorMessage", ""))


def object_handle(obj, flags):
    """The ObjectHandle held by a PyScriptObject's CPythonScriptObject: its first non-public field of that type,
    read by reflection (the bridge exposes none)."""
    target = obj._scriptObject
    kind = target.GetType()
    while kind is not None:
        for field in kind.GetFields(flags):
            if str(field.FieldType.Name) == "ObjectHandle":
                return field.GetValue(target)
        kind = kind.BaseType
    raise LookupError("no ObjectHandle field in %s" % target.GetType().FullName)


def member_records(client, handle, secrets):
    """[{name, signature_type, handles}] of one object's members from GetMembers."""
    result, members = out_call(client.GetMembers, None, handle)
    error = checked(result)
    if error:
        raise RuntimeError(error)
    return [{"name": str(m.Name), "signature_type": str(m.SignatureType),
             "handles": attempt(lambda m=m: len(m.ObjectHandles or []), secrets)} for m in members or []]


def object_handles(roots, client, flags, secrets=(), paths=PATHS):
    """{kind: ObjectHandle or {"error"}}: Client.GetCurrent(kind) for a root (as connect's get_current), else the
    handle inside the object at its path."""
    handles = {}
    for kind, path in paths.items():
        if path == kind:
            handles[kind] = attempt(lambda kind=kind: client.GetCurrent(kind), secrets)
        if path != kind or isinstance(handles[kind], dict):
            handles[kind] = attempt(lambda path=path: object_handle(resolve(roots, path), flags), secrets)
    return handles


def service_metadata(roots, secrets=(), paths=PATHS, client=None, flags=None):
    """The bridge section: {kind: {path, members} or {path, error}}. Off RayStation (no ScriptClient) {}."""
    if client is None:
        system = dotnet()
        if system is None:
            return {}
        try:
            client = importlib.import_module("ScriptClient").RayScriptService.Instance.Client
        except Exception as error:
            return {"error": "%s: %s" % (type(error).__name__, error)}
        binding = system.Reflection.BindingFlags
        flags = binding.Instance | binding.NonPublic | binding.Public
    found = {}
    for kind, handle in object_handles(roots, client, flags, secrets, paths).items():
        record = {"path": paths[kind]}
        if isinstance(handle, dict):
            found[kind] = dict(record, error=handle["error"])
            continue
        members = attempt(lambda handle=handle: member_records(client, handle, secrets), secrets)
        found[kind] = dict(record, **({"error": members["error"]} if isinstance(members, dict) else
                                      {"members": members}))
        log("bridge %s: %s" % (kind, found[kind].get("error") or "%d members" % len(members)))
    return found


# MemberType is a flags enum: RayStation 2023B returned 1, 3, 5, 8, 19 (pythonnet 2.5 gives enums as int), which
# decode one to one to the help's -> ScriptObject, (get/set), -> ScriptCollection, commands and (get) (2026-11-27 18:29)
MEMBER_FLAGS = (("Property", 1), ("Data", 2), ("List", 4), ("Method", 8), ("ReadOnly", 16))


def member_kind(value):
    """'Property|Data|ReadOnly' for a SignatureType read as its number; a name stays as it is."""
    text = str(value)
    if not text.isdigit():
        return text
    return "|".join(name for name, bit in MEMBER_FLAGS if int(text) & bit) or "Unknown"


def access_mismatches(bridge, items):
    """['Type.Name: help get, service Property|Data', ...] where the help's (get)/(get/set) and the service's
    ReadOnly flag disagree on a property."""
    services = {(kind, m["name"]): member_kind(m["signature_type"]) for kind, record in bridge.items()
                if isinstance(record, dict) for m in record.get("members", [])}
    return ["%s.%s: help %s, service %s" % (r["type"], r["name"], r["help"], services[(r["type"], r["name"])])
            for r in items if r.get("help") in ("get", "get/set") and (r["type"], r["name"]) in services
            and "Property" in services[(r["type"], r["name"])].split("|")
            and ("ReadOnly" in services[(r["type"], r["name"])].split("|")) != (r["help"] == "get")]


# ---- census: every type reachable from the roots -------------------------------------------------------------

def machine_roots(roots, names, secrets=()):
    """{"Machine:<name>": treatment machine} for the machine names, read as the devices section reads them."""
    found = {}
    for name in sorted(set(names)) if "MachineDB" in roots else ():
        machine = attempt(lambda name=name: roots["MachineDB"].GetTreatmentMachine(machineName=name, lockMode=None), secrets)
        if not (isinstance(machine, dict) and "error" in machine):
            found["Machine:" + name] = machine
    return found


def census(roots, secrets=(), limit=MAX_CENSUS_OBJECTS, seconds=MAX_CENSUS_SECONDS):
    """{visited, stopped, error_count, errors, types: [{path, seen, dir, help}]}: the census section (module
    docstring). A type is a distinct tuple of dir() names."""
    types, followed, errors = {}, {}, []
    queue = deque(sorted(roots.items(), key=lambda pair: pair[0]))
    start, visited, stopped, help_chars = time.perf_counter(), 0, "complete", 0

    def read(get, where):
        try:
            return get()
        except Exception as error:
            errors.append("%s: %s" % (where, message(error, secrets)))
            return None

    while queue:
        if visited >= limit or time.perf_counter() - start > seconds:
            stopped = "MAX_CENSUS_OBJECTS" if visited >= limit else "MAX_CENSUS_SECONDS"
            break
        path, obj = queue.popleft()
        visited += 1
        names = dir_names(obj)
        key = tuple(names)
        if key not in types:
            documentation = object_help(obj, secrets)
            listed = help_lines(documentation)
            children = [(n, a) for n, a in listed if a in ("ScriptObject", "ScriptCollection")]
            values = {n: value_kind(obj, n, secrets) for n, a in listed if a in ("get", "get/set")}
            if isinstance(documentation, str):
                help_chars += len(documentation)
                if help_chars > MAX_CENSUS_HELP_CHARS:
                    documentation = None  # over the limit; dir() and the path still say what the type is
            types[key] = {"path": path, "seen": 0, "dir": names, "help": documentation, "values": values,
                          "children": children}
            log("census: type %d at %s" % (len(types), path))
        record = types[key]
        record["seen"] += 1
        for name, access in record["children"]:
            if followed.get((key, name), 0) >= CENSUS_FOLLOW:
                continue
            value = read(lambda name=name, obj=obj: getattr(obj, name), path + "." + name)
            if value is None:
                continue
            count = read(lambda v=value: len(v), path + "." + name) if access == "ScriptCollection" else 1
            if not count:
                continue
            followed[(key, name)] = followed.get((key, name), 0) + 1
            if access == "ScriptObject":
                queue.append((path + "." + name, value))
                continue
            for index in range(min(count, CENSUS_ELEMENTS)):
                where = "%s.%s[%d]" % (path, name, index)
                element = read(lambda v=value, i=index: v[i], where)
                if element is not None:
                    queue.append((where, element))
    log("census: %d types from %d objects (%s), %d read errors" % (len(types), visited, stopped, len(errors)))
    return {"visited": visited, "stopped": stopped, "error_count": len(errors), "errors": errors[:MAX_CENSUS_ERRORS],
            "types": [{k: v for k, v in r.items() if k != "children"} for r in types.values()]}


def value_kind(obj, name, secrets=()):
    """describe() of one property without its value or sample: type, result (none, value, object, collection),
    count, element type, members; or unreadable with the error."""
    try:
        value = getattr(obj, name)
    except Exception as error:
        return {"result": "unreadable", "detail": message(error, secrets)}
    return {k: v for k, v in describe(value, lambda _: True).items() if k not in ("value", "sample")}


def census_summary(found, objects):
    """One line: the types found, how many the 19 objects of the objects section do not have, and how it ended."""
    known = {tuple(o["dir"]) for o in objects.values() if o.get("dir")}
    new = sum(tuple(t["dir"]) not in known for t in found["types"])
    return "census: %d types (%d not among the objects section's) from %d objects, stopped: %s; read errors %d" % (
        len(found["types"]), new, found["visited"], found["stopped"], found["error_count"])


# ---- roots and connect ----------------------------------------------------------------------------------------

def read_roots(get_current, names=ROOT_NAMES):
    """(roots {name: object}, records {name: Python type or {"error"}}) of get_current for each name and for
    BOGUS_ROOT, whose refusal may list the names RayStation takes."""
    roots, records = {}, {}
    for name in tuple(names) + (BOGUS_ROOT,):
        try:
            roots[name] = get_current(name)
        except Exception as error:
            records[name] = {"error": "%s: %s" % (type(error).__name__, str(error)[:MAX_MESSAGE])}
            continue
        records[name] = type(roots[name]).__name__
    roots.pop(BOGUS_ROOT, None)
    return roots, records


def connect_members(module=None):
    """{name: {py_type, callable, module, signature, signature_error, text_signature, doc}} of the public members
    of the connect module (sys.modules; {} when it is not loaded). Nothing is called."""
    module = module or sys.modules.get("connect")
    found = {}
    for name in dir_names(module) if module is not None else ():
        value = attempt(lambda name=name: getattr(module, name))
        record = {"py_type": type(value).__name__, "callable": callable(value),
                  "module": str(getattr(value, "__module__", None))}
        if callable(value) or inspect.ismodule(value):
            record.update(zip(("signature", "signature_error", "text_signature"), python_signature(value)))
            documentation = getattr(value, "__doc__", None)
            record["doc"] = documentation[:MAX_DOC] if isinstance(documentation, str) else None
        found[name] = record
    return found


# ---- behaviour: how the scripting bridge acts ------------------------------------------------------------------

def outcome(read, secrets=()):
    """{py_type[, value]} of what read() returns (the value for a bool, int or None), or {error_type, error}."""
    try:
        value = read()
    except Exception as error:
        return {"error_type": type(error).__name__, "error": message(error, secrets)}
    record: dict = {"py_type": type(value).__name__}
    if value is None or isinstance(value, (bool, int)):
        record["value"] = value
    return record


def element_name(element):
    """The first of NAME_ITEMS an element has, or None."""
    for item in NAME_ITEMS:
        if has(element, item):
            return getattr(element, item)
    return None


def collection_behaviour(collection, secrets=()):
    """How one collection answers len, iteration, indexing (number, negative, past the end, name), `in` and bool."""
    size = attempt(lambda: len(collection))
    first = attempt(lambda: collection[0])
    name = element_name(first) if not isinstance(first, dict) else None
    record = {"py_type": type(collection).__name__, "net_type": net_type(collection),
              "len": outcome(lambda: len(collection), secrets),
              "iterate": outcome(lambda: next(iter(collection)), secrets),
              "index 0": outcome(lambda: collection[0], secrets),
              "index -1": outcome(lambda: collection[-1], secrets),
              "index past the end": outcome(lambda: collection[size if isinstance(size, int) else 10 ** 6], secrets),
              "bool": outcome(lambda: bool(collection), secrets),
              "Count": outcome(lambda: collection.Count, secrets)}
    if name is not None:
        record["index by name"] = outcome(lambda: collection[name], secrets)
        record["name in"] = outcome(lambda: name in collection, secrets)
        record["element in"] = outcome(lambda: first in collection, secrets)
    return record


def bridge_behaviour(roots, secrets=(), collections=COLLECTIONS):
    """The behaviour section: {missing_member, collections, identity, text}; reads only."""
    found = {"missing_member": {}, "collections": {}, "identity": {}, "text": {}}
    for kind in sorted(roots):
        obj = roots[kind]
        found["missing_member"][kind] = {"getattr": outcome(lambda obj=obj: getattr(obj, MISSING_MEMBER), secrets),
                                         "hasattr": outcome(lambda obj=obj: hasattr(obj, MISSING_MEMBER), secrets)}
    for path in collections:
        collection = attempt(lambda path=path: resolve(roots, path), secrets)
        found["collections"][path] = (collection if isinstance(collection, dict) and "error" in collection else
                                      collection_behaviour(collection, secrets))
    for path in ("Case", "BeamSet.Beams[0]", "Case.TreatmentPlans[0]"):
        pair = attempt(lambda path=path: (resolve(roots, path), resolve(roots, path)), secrets)
        if isinstance(pair, dict):
            found["identity"][path] = pair
            continue
        found["identity"][path], found["text"][path] = identity(*pair, secrets=secrets)
    return found


def identity(a, b, secrets=()):
    """({==, is, same hash}, {str, repr}) of one object read twice (a, b)."""
    return ({"==": outcome(lambda: a == b, secrets), "is": outcome(lambda: a is b, secrets),
             "same hash": outcome(lambda: hash(a) == hash(b), secrets)},
            {"str": attempt(lambda: scrub(str(a), secrets)[:MAX_TEXT], secrets),
             "repr": attempt(lambda: scrub(repr(a), secrets)[:MAX_TEXT], secrets)})


# ---- queries: read-only commands ------------------------------------------------------------------------------

def shape(value, keep, secrets=(), depth=0):
    """What a returned value is, as JSON: its type, the keys of a dictionary, the length and first elements of a
    list; texts and numbers only when keep (texts scrubbed of the patient's name/ID)."""
    record: dict = {"py_type": type(value).__name__}
    if value is None or isinstance(value, (bool, int, float, str)):
        if keep:
            record["value"] = text(value, lambda s: any(p in s for p in secrets)) if isinstance(value, str) else value
        return record
    if depth >= 4:
        return record
    if isinstance(value, dict):
        keys = list(value)[:MAX_SHAPE_ITEMS]
        record.update(count=len(value), items={scrub(str(k), secrets): shape(value[k], keep, secrets, depth + 1)
                                               for k in keys})
        return record
    found = elements(value)
    if found is not None:
        count, first = found
        record.update(count=count, elements=[shape(v, keep, secrets, depth + 1) for v in first[:SAMPLE if keep else 1]])
        return record
    members = help_items(value)
    record.update(net_type=net_type(value), members=[n for n, _ in members] if members else dir_names(value)[:40])
    if keep:
        record["text"] = text(value, lambda s: any(p in s for p in secrets))
    return record


def returns_object(value):
    """Whether a command returned a script object (for the census), not a value, text, list or dictionary."""
    return not (value is None or isinstance(value, (bool, int, float, str, dict, list, tuple)) or
                elements(value) is not None)


def query_arguments(roots, arguments):
    """The arguments with every ("path", p) replaced by the value at p (str of it)."""
    return {k: str(resolve(roots, v[1])) if isinstance(v, tuple) and v[:1] == ("path",) else v
            for k, v in arguments.items()}


def call_query(roots, kind, name, arguments, keep, secrets=(), paths=PATHS):
    """(record, returned value or None) of one read-only command."""
    record = {"type": kind, "path": paths[kind], "name": name, "keep_values": keep}
    try:
        obj = resolve(roots, paths[kind])
        given = query_arguments(roots, arguments)
    except Exception as error:
        return dict(record, result="unreachable", detail=message(error, secrets)), None
    record["arguments"] = sorted(given) if not keep else given
    try:
        value = getattr(obj, name)(**given)
    except Exception as error:
        return dict(record, result="refused", detail=message(error, secrets)), None
    return dict(record, result="returned", shape=shape(value, keep, secrets)), value


def machine_names(commissioned, devices):
    """Every machine QueryCommissionedMachineInfo returned ([{"Name": ...}]) and the case's beam sets use."""
    names = set(devices.get("machines", {}))
    names.update(str(e["Name"]) for e in commissioned or () if isinstance(e, dict) and "Name" in e)
    return sorted(names)


def run_queries(roots, devices, secrets=(), queries=QUERIES, paths=PATHS):
    """(records, {census root name: object}): every query of QUERIES, then MachineFeasibilityTest of the current
    beam set on every machine; the script objects returned and the machines become census roots."""
    records, objects, commissioned = [], {}, None
    for kind, name, arguments, keep in queries:
        record, value = call_query(roots, kind, name, arguments, keep, secrets, paths)
        records.append(record)
        if name == "QueryCommissionedMachineInfo":
            commissioned = value
        if returns_object(value):
            objects["Query:%s.%s" % (kind, name)] = value
        log("query %s.%s: %s" % (kind, name, record["result"]))
    names = machine_names(commissioned, devices)
    for machine in names:
        record, _ = call_query(roots, "BeamSet", "MachineFeasibilityTest", {"TreatmentMachineName": machine}, True,
                               secrets, paths)
        records.append(record)
    objects.update(machine_roots(roots, names, secrets))
    return records, objects


# ---- setters: properties written back with their own value -----------------------------------------------------

def point(p):
    """{'x', 'y'[, 'z']} of a point-like object."""
    return dict({"x": p.x, "y": p.y}, **({"z": p.z} if has(p, "z") else {}))


def writable_form(value):
    """The value in a form a setter accepts, or raise TypeError for objects and collections."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    items = None
    if not isinstance(value, (bytes, dict)) and has(value, "__iter__"):
        try:
            items = list(value)
        except Exception:
            items = None  # e.g. a .NET DateTime or color: iterable in name only
    if items is not None and all(has(p, "x") and has(p, "y") for p in items):
        return [point(p) for p in items]
    if items is not None and all(v is None or isinstance(v, (bool, int, float, str)) for v in items):
        return items
    if has(value, "x") and has(value, "y"):
        return point(value)
    raise TypeError(type(value).__name__)


def set_back(obj, name, secrets=()):
    """(result, detail) of writing the property's own value back."""
    try:
        value = writable_form(getattr(obj, name))
    except TypeError as error:
        return "skipped", "value is a %s" % error
    except Exception as error:
        return "unreadable", message(error, secrets)
    try:
        setattr(obj, name, value)
    except Exception as error:
        detail = message(error, secrets).strip().split("\n")[0]
        return ("read-only" if READ_ONLY.search(detail) else "refused"), detail
    try:
        same = writable_form(getattr(obj, name)) == value
    except Exception as error:
        return "changed", "accepted, reading it back failed: %s" % message(error, secrets)
    return ("settable", "") if same else ("changed", "accepted, but the value read back differs")


def probe_setters(roots, secrets=(), paths=PATHS):
    """[{path, name, help_access, result, detail}] for every help property of the PATHS objects but the databases;
    values are never recorded."""
    results = []
    for kind, path in paths.items():
        if kind in DATABASES:
            continue
        try:
            obj = resolve(roots, path)
        except Exception as error:
            results.append({"path": path, "name": None, "help_access": None, "result": "unreachable",
                            "detail": message(error, secrets)})
            continue
        for name, access in help_items(obj):
            if access in ("get", "get/set"):
                result, detail = set_back(obj, name, secrets)
                results.append({"path": path, "name": name, "help_access": access, "result": result, "detail": detail})
        log("setters %s" % path)
    return results


# ---- hints: other routes to the API ---------------------------------------------------------------------------

def loaded_assemblies():
    """([{name, version, location, file_version, product_version, product_name}], [.NET assemblies]) of the
    assemblies in this script process that look like RaySearch's (BRIDGE_ASSEMBLY); ([], []) without pythonnet."""
    System = dotnet()
    if System is None:
        return [], []
    records, assemblies = [], []
    for assembly in System.AppDomain.CurrentDomain.GetAssemblies():
        name = str(assembly.GetName().Name)
        if not BRIDGE_ASSEMBLY.search(name):
            continue
        record = {"name": name, "version": str(assembly.GetName().Version),
                  "location": attempt(lambda assembly=assembly: str(assembly.Location))}
        if isinstance(record["location"], str) and record["location"]:
            info = attempt(lambda record=record: System.Diagnostics.FileVersionInfo.GetVersionInfo(record["location"]))
            if not isinstance(info, dict):
                record.update(file_version=str(info.FileVersion), product_version=str(info.ProductVersion),
                              product_name=str(info.ProductName))
        records.append(record)
        assemblies.append(assembly)
    return records, assemblies


def reflect_types(assemblies, limit=MAX_BRIDGE_TYPES):
    """[{assembly, type, kind, methods [{name, parameters, returns}], properties, values}] of the public types."""
    found = []
    for assembly in assemblies:
        try:
            types_ = list(assembly.GetExportedTypes())
        except Exception as error:
            found.append({"assembly": str(assembly.GetName().Name), "error": "%s: %s" % (type(error).__name__, error)})
            continue
        for net in types_:
            if len(found) >= limit:
                return found
            kind = "interface" if net.IsInterface else "enum" if net.IsEnum else "class"
            record: dict = {"assembly": str(assembly.GetName().Name), "type": str(net.FullName), "kind": kind}
            try:
                if net.IsEnum:
                    record["values"] = [str(v) for v in net.GetEnumNames()][:MAX_NET_METHODS]
                record["methods"] = [dict(name=str(m.Name), **(net_signature(m) or {}))
                                     for m in net.GetMethods()][:MAX_NET_METHODS]
                record["properties"] = [str(p.Name) for p in net.GetProperties()][:MAX_NET_METHODS]
            except Exception as error:
                record["error"] = "%s: %s" % (type(error).__name__, error)
            found.append(record)
    return found


def doc_files(folders, limit=MAX_DOC_FILES, max_chars=MAX_DOC_CHARS):
    """([{path, size}], {path: text}) of documentation-like files (DOC_FILE) in the folders and one level below;
    the text of .pyi and scripting .xml files (COPIED_DOC) is copied up to max_chars in total."""
    listed, copied, total = [], {}, 0
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for base, subdirs, files in os.walk(folder):
            subdirs[:] = sorted(subdirs) if base == folder else []
            for file in sorted(f for f in files if DOC_FILE.search(f)):
                path = os.path.join(base, file)
                if len(listed) >= limit:
                    return listed, copied
                size = os.path.getsize(path)
                listed.append({"path": path, "size": size})
                if COPIED_DOC.search(file) and total + size <= max_chars:
                    with open(path, encoding="utf-8", errors="replace") as handle:
                        copied[path] = handle.read()
                    total += len(copied[path])
    return listed, copied


def install_files(folder, limit=MAX_INSTALL_FILES):
    """[{path relative to folder, size}] of the files in the RayStation installation folder and one level below:
    names only, nothing is opened."""
    listed = []
    for base, subdirs, files in os.walk(folder):
        subdirs[:] = sorted(subdirs) if base == folder else []
        for file in sorted(files):
            if len(listed) >= limit:
                return listed
            path = os.path.join(base, file)
            listed.append({"path": os.path.relpath(path, folder).replace(os.sep, "/"), "size": os.path.getsize(path)})
    return listed


def install_assemblies(folder, files, loaded, system):
    """The installation's assemblies named like INSTALL_ASSEMBLY (not those already loaded), loaded for metadata
    only (Assembly.ReflectionOnlyLoadFrom: no code of them runs); their references resolve from the folder."""
    def resolve_reference(sender, args):
        name = str(args.Name).split(",")[0]
        for candidate in (os.path.join(folder, name + ".dll"), os.path.join(folder, "ScriptClient", name + ".dll")):
            if os.path.isfile(candidate):
                return system.Reflection.Assembly.ReflectionOnlyLoadFrom(candidate)
        return system.Reflection.Assembly.ReflectionOnlyLoad(str(args.Name))
    system.AppDomain.CurrentDomain.ReflectionOnlyAssemblyResolve += resolve_reference
    found = []
    for record in files:
        name = os.path.basename(record["path"])
        if name.lower().endswith(".dll") and INSTALL_ASSEMBLY.search(name) and name[:-4] not in loaded:
            assembly = attempt(lambda record=record: system.Reflection.Assembly.ReflectionOnlyLoadFrom(
                os.path.join(folder, record["path"])))
            if not isinstance(assembly, dict):
                found.append(assembly)
    return found


def python_environment():
    """The script interpreter, its path, the installed distributions and the RAY* environment variables."""
    try:
        from importlib import metadata
        packages = sorted({(str(d.metadata["Name"]), str(d.version)) for d in metadata.distributions()})
    except Exception as error:
        packages = "%s: %s" % (type(error).__name__, error)
    return {"executable": sys.executable, "prefix": sys.prefix, "path": list(sys.path), "packages": packages,
            "environment_names": sorted(os.environ),
            "raystation_variables": {k: v for k, v in os.environ.items() if k.upper().startswith("RAY")}}


def api_hints(roots, secrets=()):
    """The hints section: assembly versions, reflected bridge types, documentation files next to the assemblies
    and the connect package, the installation's file names (and, with INSTALL_REFLECTION, its scripting
    assemblies reflected), and the Python environment."""
    log("hints: assemblies")
    assemblies, objects = loaded_assemblies()
    folders = sorted({os.path.dirname(a["location"]) for a in assemblies
                      if isinstance(a.get("location"), str) and a["location"]})
    connect_file = getattr(sys.modules.get("connect"), "__file__", None)
    if connect_file:
        folders.append(os.path.dirname(os.path.dirname(connect_file)))
    log("hints: files in %s" % folders)
    listed, copied = doc_files(folders)
    hints = {"assemblies": assemblies, "bridge_types": reflect_types(objects), "doc_files": listed,
             "doc_texts": copied, "python": python_environment()}
    client = next((a["location"] for a in assemblies if a["name"] == "ScriptClient"
                   and isinstance(a.get("location"), str)), None)
    if client:
        folder = os.path.dirname(os.path.dirname(client))  # ...\RayStation 2023B\ScriptClient\ScriptClient.dll
        log("hints: installation %s" % folder)
        hints["install_files"] = install_files(folder)
        if INSTALL_REFLECTION:
            found = install_assemblies(folder, hints["install_files"], {a["name"] for a in assemblies}, dotnet())
            hints["install_types"] = reflect_types(found, limit=MAX_INSTALL_TYPES)
    users = {os.environ.get(k, "") for k in ("USERNAME", "USER")}
    return scrub_tree(hints, set(secrets) | {u for u in users if len(u) >= 3})  # paths name the user


def scrub_tree(value, secrets):
    """value with every text in it (keys too) scrubbed of the secrets."""
    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, dict):
        return {scrub_tree(k, secrets): scrub_tree(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_tree(v, secrets) for v in value]
    return value


# ---- result ---------------------------------------------------------------------------------------------------

def tally(values):
    """'value n, ...' of the values, sorted."""
    counts = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return ", ".join("%s %d" % kv for kv in sorted(counts.items())) or "-"


def count(records, key="result"):
    return tally(r[key] for r in records)


def summary(result):
    """Lines that say what the probe reached and found."""
    objects, items, commands = result["objects"], result["items"], result["commands"]
    new_items = ["%s.%s" % (r["type"], r["name"]) for r in items if r.get("new")]
    new_commands = ["%s.%s" % (r["type"], r["name"]) for r in commands if r.get("new")]
    missing = ["%s.%s" % (r["type"], r["name"]) for r in commands if r["result"] == "missing"]
    signed = [r for r in commands if r.get("signature") and "*" not in r["signature"]]
    net = [r for r in commands if any("net_signature" in v for v in (r.get("inside") or {}).values())]
    sources = result["sources"]
    lines = [
        "objects: %d reached, unreachable: %s" % (
            sum("unreachable" not in o for o in objects.values()),
            ", ".join(o["path"] for o in objects.values() if "unreachable" in o) or "-"),
        "items: %d (%s); new in help: %s" % (len(items), count(items), ", ".join(new_items) or "-"),
        "commands: %d (%s); new in help: %s; missing: %s" % (len(commands), count(commands),
                                                             ", ".join(new_commands) or "-", ", ".join(missing) or "-"),
        "command signatures: Python with named arguments %d, .NET inside the wrapper %d" % (len(signed), len(net)),
        "sources: %d files (%d over the size limit)" % (len(sources), sum(v is None for v in sources.values())),
    ]
    devices = result.get("devices")
    if devices is not None:
        beams = devices["beams"]
        lines.append("devices: %d beams; RangeShifterId: %s; first-layer LeafPositions: %s" % (
            len(beams), tally(map(shifter_kind, beams)), tally(map(leaf_kind, beams))))
    bridge = result.get("bridge")
    if bridge is not None:
        lines += bridge_summary(bridge, result["items"])
    hints = result.get("hints")
    if hints is not None:
        versions = ["%s %s" % (a["name"], a.get("product_version", a["version"])) for a in hints["assemblies"]]
        packages = hints["python"]["packages"]
        lines.append("hints: assemblies: %s; bridge types %d; doc files %d (%d copied); installation files %s%s; "
                     "packages %s" % (
                         ", ".join(versions) or "-", len(hints["bridge_types"]), len(hints["doc_files"]),
                         len(hints["doc_texts"]), len(hints.get("install_files", [])) if "install_files" in hints
                         else "-", ", reflected types %d" % len(hints["install_types"]) if "install_types" in hints
                         else "", len(packages) if isinstance(packages, list) else packages))
    if result.get("census") is not None:
        lines.append(census_summary(result["census"], objects))
    if result.get("roots"):
        lines.append("roots: %s" % ", ".join("%s %s" % (k, "error" if isinstance(v, dict) else v)
                                              for k, v in sorted(result["roots"].items())))
    if result.get("connect") is not None:
        lines.append("connect: %d members" % len(result["connect"]))
    if result.get("behaviour") is not None:
        missing = tally(r["getattr"].get("error_type", "no error") for r in result["behaviour"]["missing_member"].values())
        lines.append("behaviour: missing member raises %s; collections %d" % (
            missing, len(result["behaviour"]["collections"])))
    if result.get("queries"):
        lines.append("queries: %d (%s)" % (len(result["queries"]), count(result["queries"])))
    if result.get("setters"):
        lines.append("setters: %s" % count(result["setters"]))
    if result["validate"]:
        lines.append("validate: %s" % count(result["validate"]))
    return lines


def bridge_summary(bridge, items):
    """The bridge lines: objects answered, members by SignatureType, and where the service's access disagrees
    with the help."""
    if "error" in bridge and len(bridge) == 1:
        return ["bridge: %s" % bridge["error"]]
    answered = [r for r in bridge.values() if "members" in r]
    members = [m for r in answered for m in r["members"]]
    mismatches = access_mismatches(bridge, items)
    return ["bridge: %d of %d objects answered (%s); members %d (%s)" % (
                len(answered), len(bridge), ", ".join("%s: %s" % (k, r["error"][:80]) for k, r in bridge.items()
                                                       if "error" in r) or "no failure", len(members),
                tally(member_kind(m["signature_type"]) for m in members)),
            "bridge access vs help: %d disagree%s" % (len(mismatches), (": " + "; ".join(mismatches[:20]))
                                                      if mismatches else "")]


def output_directory():
    """OUTPUT_DIRECTORY when set (it must exist), else a folder chosen in a popup ('' = cancelled)."""
    if OUTPUT_DIRECTORY:
        if not os.path.isdir(OUTPUT_DIRECTORY):
            raise SystemExit("OUTPUT_DIRECTORY does not exist: %s" % OUTPUT_DIRECTORY)
        return OUTPUT_DIRECTORY
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askdirectory(parent=root, title="Folder for the probe result", mustexist=True)
    finally:
        root.destroy()


def ask(question):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return messagebox.askyesno("Probe RayStation", question, parent=root, default="no")
    finally:
        root.destroy()


def run(roots, validate=False, save=None, setters=False, root_records=None, census_ui=False):
    """Every probe on roots; the result dictionary (without the file timestamp). save(result), when given, is called
    before and after every section, the read-only and long-known ones first, then the bridge and the census, and the
    writing ones (SETTERS, VALIDATE) last. root_records is what read_roots says about each get_current name."""
    secrets = secrets_of(roots["Patient"]) if "Patient" in roots else set()
    result = {"python": sys.version.split()[0], "rs_build": RS_BUILD or "unknown", "validate_enabled": validate,
              "setters_enabled": setters, "roots": root_records or {}, "objects": {}, "items": [], "commands": [],
              "anatomy": {}, "sources": {}, "queries": [], "setters": [], "validate": []}
    found = {}  # script objects the queries returned: census roots

    def section(name, compute):
        log(name)
        result["running"] = name
        if save:
            save(result)
        value = compute()
        if name == "commands":
            result["commands"], result["anatomy"] = value
        elif name == "queries":
            result["queries"], objects = value
            found.update(objects)
        else:
            result[name] = value
        result["summary"] = summary(result)

    walked = {k: v for k, v in roots.items() if census_ui or k != "ui"}
    section("objects", lambda: read_objects(roots, secrets))
    section("items", lambda: probe_items(roots, secrets))
    section("commands", lambda: inspect_commands(roots, secrets))
    section("connect", connect_members)
    section("behaviour", lambda: bridge_behaviour(roots, secrets))
    section("sources", read_sources)
    section("devices", lambda: beam_devices(roots, secrets))
    section("queries", lambda: run_queries(roots, result["devices"], secrets))
    section("hints", lambda: api_hints(roots, secrets))
    section("bridge", lambda: service_metadata(roots, secrets))
    section("census", lambda: census(dict(walked, **found), secrets))
    if setters:
        section("setters", lambda: probe_setters(roots, secrets))
    if validate:
        section("validate", lambda: validate_commands(roots, secrets))
    del result["running"]
    if save:
        save(result)
    return result


def write_result(folder, result, now):
    """Write rs_probe_<date>_<time>.json into folder; returns its path."""
    path = os.path.join(folder, "rs_probe_" + now.strftime("%Y%m%d_%H%M%S") + ".json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(dict({"probed": now.isoformat(timespec="seconds")}, **result), handle, indent=1,
                  ensure_ascii=False, default=str)
    return path


def main():
    from connect import get_current  # RayStation only
    writes = [warning for flag, warning in (
        (SETTERS, "SETTERS writes every property of the open objects back with its own value."),
        (VALIDATE, ("VALIDATE calls every command once with only a made-up keyword, so that RayStation's argument "
                    "check answers. It stops if any call runs."))) if flag]
    if writes and not ask("\n\n".join(writes) + "\n\nUse a TEST patient and close it WITHOUT saving afterwards."
                                                "\n\nContinue?"):
        return
    folder = output_directory()
    if not folder:
        return
    roots, records = read_roots(get_current)
    for name, record in sorted(records.items()):
        if isinstance(record, dict) and name != BOGUS_ROOT:
            print("No current %s: %s" % (name, record["error"]))
    now = datetime.datetime.now()
    result = run(roots, VALIDATE, save=lambda partial: write_result(folder, partial, now), setters=SETTERS,
                 root_records=records, census_ui=CENSUS_UI)
    path = write_result(folder, result, now)
    print("\n".join(result["summary"]))
    print("Saved %s%s" % (path, "\nClose the patient WITHOUT saving." if writes else ""))


if __name__ == "__main__":
    main()
