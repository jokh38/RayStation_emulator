# RayStation public script source catalog, 2026-11-21

Sources were read from pinned GitHub revisions. The [machine-readable index](public_script_catalog.json) includes raw SHA-256 digests and exact-byte comparison to the original 87-file inventory (no exact matches; transformed copies not assessed). Original MIT source files and license texts are archived in [the separate reference tree](../references/public_raystation/README.md). Listed calls are script evidence, not proof of target-build semantics or emulator numerical validity. Pins are the checked default commits. Blob IDs are Git SHA-1, not raw file SHA-256. Known MIT files are reference copies with preserved notices. GPL and unclear-license files are indexed by link only. Listing is not a claim of ecosystem-wide completeness.

## Kiragroh/PAM-BAM

Pinned commit: `34099a11384af3f93f74efaee67bdb153f2c73e3`. MIT, copyright Maximilian Grohmann; uses NumPy and Tkinter. The author shows a RayStation 2024 example and documents v2025 SP2 semantics. Neither implies validation of the target build.

- [scripts/raystation/PAM_BAM.py](https://github.com/Kiragroh/PAM-BAM/blob/34099a11384af3f93f74efaee67bdb153f2c73e3/scripts/raystation/PAM_BAM.py), blob `d0875fe3e9230f818dbb9fc83e9d6fd9efa0c543`: ROI bounding/voxels, optional native mesh, commissioned MLC, per-segment weights/leaf/jaws. The offline implementation covers a synthetic read-only subset, not full PAM-BAM execution.

## wrssc/ray_scripts

Pinned commit: `c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5`. GPLv3; reference only in this pass ([license](https://github.com/wrssc/ray_scripts/blob/c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5/LICENSE)).

- [library/StructureOperations.py](https://github.com/wrssc/ray_scripts/blob/c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5/library/StructureOperations.py), blob `d8e7ba59d32792f23120f227e44e6b544f8483e9`: ComparisonOfRoiGeometries; GetBoundingBox; SetAlgebraExpression; UpdateDerivedGeometry; CreateMarginGeometry.
- [library/BeamOperations.py](https://github.com/wrssc/ray_scripts/blob/c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5/library/BeamOperations.py), blob `a6d3f110606514dad8682e9969c27c63121dccbd`: QueryCommissionedMachineInfo; CreateArcBeam; CreatePhotonBeam; EditBeamLeafPositions; CreateDoseSpecificationPoint.
- [library/DicomExport.py](https://github.com/wrssc/ray_scripts/blob/c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5/library/DicomExport.py), blob `4cd82e1df0b77de3b00824db15fb3ac94341ef38`: ScriptableDicomExport; ScriptableQADicomExport; live I/O reference only.
- [library/OptimizationOperations.py](https://github.com/wrssc/ray_scripts/blob/c74c16fa9e77922ff7dcbdaf3bc003fbe67c01b5/library/OptimizationOperations.py), blob `04c5c03a0a54b31ae3a7a27faa766aa7776d404f`: SaveRobustnessParameters; RunOptimization; ComputeDose.

## dicom/raystation-scripts

Pinned commit: `b66795ede1caa8603ea100c34d90c4f3d861b782`. GPLv3; reference only; README says RayStation 2024B+, Python 3.11, optional or site-bound services, not CPython 3.8 drop-in ([license](https://github.com/dicom/raystation-scripts/blob/b66795ede1caa8603ea100c34d90c4f3d861b782/LICENSE)).

- [functions/objective_functions.py](https://github.com/dicom/raystation-scripts/blob/b66795ede1caa8603ea100c34d90c4f3d861b782/functions/objective_functions.py), blob `3616674d3fa638adb13430d0cfd141fa0af492dd`: GetDoseAtRelativeVolumes; AddOptimizationFunction; SaveRobustnessParameters.
- [functions/structure_set_functions.py](https://github.com/dicom/raystation-scripts/blob/b66795ede1caa8603ea100c34d90c4f3d861b782/functions/structure_set_functions.py), blob `fab23dfc51db10177c094110baf67bee8babd4a1`: GetBoundingBox; GetCenterOfRoi; GetRoiVolume.
- [scripts/create_and_export_qa_plan.py](https://github.com/dicom/raystation-scripts/blob/b66795ede1caa8603ea100c34d90c4f3d861b782/scripts/create_and_export_qa_plan.py), blob `a9343a842ecd06d1e610ec2508d7df983ba0db1f`: CreateQAPlan; ScriptableQADicomExport.
- [legacy/create_perturbed_dose.py](https://github.com/dicom/raystation-scripts/blob/b66795ede1caa8603ea100c34d90c4f3d861b782/legacy/create_perturbed_dose.py), blob `ad8a65242d6f07f8228fa2f20a6cbee3fd23ec56`: ComputePerturbedDose.

## Collinear-Ventures/RTViewer

Pinned commit: `0788d449e7d4bd72558bee29cf2010ca2b924fb9`. MIT; source candidate; Windows Forms, patient database lookup and local CT/dose/contour export; do not run against any actual clinic or patient ([license](https://github.com/Collinear-Ventures/RTViewer/blob/0788d449e7d4bd72558bee29cf2010ca2b924fb9/LICENSE)).

- [raystation_export.py](https://github.com/Collinear-Ventures/RTViewer/blob/0788d449e7d4bd72558bee29cf2010ca2b924fb9/raystation_export.py), blob `87fa79ef4b40c79b6a8b42566e8521d19e0811a2`: QueryPatientInfo; LoadPatient; Exam.Series/ImageStack PixelData; DoseValues.DoseData; BeamSet.GetDoseGrid; Plan.GetStructureSet; PrimaryShape.Contours.

## s2atoru/RayStationScripts

Pinned commit: `ffdc9217b20b13cc99d3dd52f06b2cc6c5d3fe52`. MIT; IronPython/WPF/C# source candidate only; preserve upstream notices, not runtime-ready ([license](https://github.com/s2atoru/RayStationScripts/blob/ffdc9217b20b13cc99d3dd52f06b2cc6c5d3fe52/LICENSE)).

- [GetGradientIndices/GetGradientIndices.py](https://github.com/s2atoru/RayStationScripts/blob/ffdc9217b20b13cc99d3dd52f06b2cc6c5d3fe52/GetGradientIndices/GetGradientIndices.py), blob `1145b7a8266e2c22d186806589c80fdba3f337f5`: GetStructureSet; gradient indices workflow.
- [ShiftMlcs/ShiftMlcs.py](https://github.com/s2atoru/RayStationScripts/blob/ffdc9217b20b13cc99d3dd52f06b2cc6c5d3fe52/ShiftMlcs/ShiftMlcs.py), blob `fe12fc55539b21f243f6c13f902f286cecde814d`: MLC editing workflow; verify delegated module before indexing exact mutation call.
- [CheckClinicalGoals/CheckClinicalGoals.py](https://github.com/s2atoru/RayStationScripts/blob/ffdc9217b20b13cc99d3dd52f06b2cc6c5d3fe52/CheckClinicalGoals/CheckClinicalGoals.py), blob `760901fb9bc3c33235efddd18021b3641e2bea7f`: clinical goal evaluation GUI launcher.

## KaleyWhite/med-phys-scripts

Pinned commit: `3f0d13a326d85e4e2d5c03ce86167c53518b5e46`. GPLv3; reference only; Windows clr/UI and site-dependent paths ([license](https://github.com/KaleyWhite/med-phys-scripts/blob/3f0d13a326d85e4e2d5c03ce86167c53518b5e46/LICENSE.txt)).

- [RayStation/struct_propagation_4dct.py](https://github.com/KaleyWhite/med-phys-scripts/blob/3f0d13a326d85e4e2d5c03ce86167c53518b5e46/RayStation/struct_propagation_4dct.py), blob `87fedf0c8ce70b1529f715b17f7997309948bf82`: CreateITV; CopyRoiGeometries; CreateHybridDeformableRegistrationGroup; MapRoiGeometriesDeformably; GetAcquisitionDataFromDicom.
- [RayStation/qact_adaptive_analysis.py](https://github.com/KaleyWhite/med-phys-scripts/blob/3f0d13a326d85e4e2d5c03ce86167c53518b5e46/RayStation/qact_adaptive_analysis.py), blob `596e8da1182ed414537cf3ec9765ce1d5a1ce86e`: ComputeRigidImageRegistration; ComputeDoseOnAdditionalSets; MapDose.
- [RayStation/export_dvh_curves.py](https://github.com/KaleyWhite/med-phys-scripts/blob/3f0d13a326d85e4e2d5c03ce86167c53518b5e46/RayStation/export_dvh_curves.py), blob `ad79f6482c391e5a815bde3e01db216688fae001`: UpdateDoseGridStructures; GetRelativeVolumeAtDoseValues; GetDoseAtRelativeVolumes; CreateAlgebraGeometry (not pure read-only overall).
- [RayStation/print_report.py](https://github.com/KaleyWhite/med-phys-scripts/blob/3f0d13a326d85e4e2d5c03ce86167c53518b5e46/RayStation/print_report.py), blob `0f37b95b1e14d26e162a3e90b91532a0d927de2a`: GetDoseGridRoi; GetTotalDoseStructureSet; CreateReport.

## jokh38/Txtime_DR

Pinned commit: `a7e034139292b623db2481c85e384881b91d1e52`. User-affiliated; no license in two-file root/readme; reference until reuse rights confirmed; v2025, proton line scanning, not generic PBS performance.

- [RS_script_txtime_dr.py](https://github.com/jokh38/Txtime_DR/blob/a7e034139292b623db2481c85e384881b91d1e52/RS_script_txtime_dr.py), blob `30932beacbcc8315f90ef1321ffb178bf6d458e8`: modern raystation import; GetTreatmentMachine; BeamQualities; ScanningProperties.DoseRateMaximumLimit; Segment.Spots.SpotGridSpacing/Weights; NominalEnergy.

## edithvillegas/RayStation-scripts

Pinned commit: `ddf87626218c0d46a7986fd4ae62106d5fdfd74f`. No explicit license in verified root; reference only; IronPython 2.7.

- [roi_poi_scripts/roi_comparison.py](https://github.com/edithvillegas/RayStation-scripts/blob/ddf87626218c0d46a7986fd4ae62106d5fdfd74f/roi_poi_scripts/roi_comparison.py), blob `40e3b8b0d1d6a9080e0c1dbc2f6e195730c0e6c0`: ComparisonOfRoiGeometries.
- [plan_evaluation/get_dvhs.py](https://github.com/edithvillegas/RayStation-scripts/blob/ddf87626218c0d46a7986fd4ae62106d5fdfd74f/plan_evaluation/get_dvhs.py), blob `2baad1232b422f8e18fd3a0cda91964846607fb4`: GetRelativeVolumeAtDoseValues; GetRoiVolume.

## prerakmody/dose-eval-via-existing-plan-parameters

Pinned commit: `7a9294612004e85865b8f3d973f2f3c13d897290`. No explicit license in verified root; reference only; RayStation Python 3.6 according to README.

- [src/hnDoseProtons.py](https://github.com/prerakmody/dose-eval-via-existing-plan-parameters/blob/7a9294612004e85865b8f3d973f2f3c13d897290/src/hnDoseProtons.py), blob `6353de1da8a7e9b9f1b8853a4edfecd70d87774c`: CreateRadiationSetScenarioGroup; ComputeScenarioGroupDoseValues; GetClinicalGoalValueForEvaluationDose; ComputePerturbedDose; SetDoseValues.
- [src/hnDosePhotons.py](https://github.com/prerakmody/dose-eval-via-existing-plan-parameters/blob/7a9294612004e85865b8f3d973f2f3c13d897290/src/hnDosePhotons.py), blob `fce092080991ad0ed0251c7974e0b13571b45004`: ResetOptimization; RunOptimization; SetRoiMaterial; RunOarSegmentation.

## Additional candidate status

- [GPCC-scripts/Auto-Contouring](https://github.com/GPCC-scripts/Auto-Contouring) is named in the [authors' paper](https://pmc.ncbi.nlm.nih.gov/articles/PMC12768058/) but web and GitHub connector could not verify access; do not treat as an acquired script. Workflow uses DICOM/OIS boundaries that must not be executed in an offline corpus run.
- [PyEQD2](https://github.com/chris201706/PyEQD2/tree/3d0cf761bda63cb763c54fe26d7e59ce0b1bdf23) is external voxel-wise RTDOSE conversion, not proof of a RayStation native API call. Not same as the user's EQD2_RS.
- [openAutoMCM](https://github.com/ancewer/openAutoMCM/tree/7e3453ae57448291ef1e6609aae72638a3554993) is primarily external PBS beam commissioning workflows, not in-TPS script evidence without a separately verified file.
- [RaySearch v2025 SP1 release notes](https://www.raysearchlabs.com/contentassets/e923efc8460043f8b001e0885ccc908d/rsl-d-rs-v2025-rn-en-2.1-2025-09-15-raystation-v2025-sp1-release-notes.pdf) confirm rename from connect to raystation. Use a runner-scoped alias if implemented; no globally installed stand-in.
- The strongest uniform next exercises are read-only/synthetic: ROI bounding and voxels, controlled contour geometry comparison with an explicit metrics subset, and scored read-only photon control points without pretending to calculate dose. Keep DICOM transfers, real registration/optimization and TPS plan approval unsupported. The digest audit rules out only byte-identical comparisons against the inventory; renamed/modified duplicates require semantic review. A subprocess alone is not isolation for third-party Python.

- [Tomita et al. appendix (DOI 10.7759/cureus.81307)](https://pmc.ncbi.nlm.nih.gov/articles/PMC12034332/) documents use of `ComparisonOfRoiGeometries` and the Dice result key. Only the separately documented nonempty binary same-grid Dice subset is implemented offline. No article code was copied.
