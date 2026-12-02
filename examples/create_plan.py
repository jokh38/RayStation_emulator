"""Create and inspect synthetic planning state using the RS API call style."""
from connect import CompositeAction, get_current, set_progress

case = get_current("Case")
exam = get_current("Examination")
with CompositeAction("Create test plan"):
    plan = case.AddNewPlan(PlanName="NewPlan", ExaminationName=exam.Name)
    plan.SetCurrent()
    beam_set = plan.AddNewBeamSet(
        Name="NewBeamSet", ExaminationName=exam.Name,
        MachineName="SYNTHETIC_PROTON", Modality="Protons",
        TreatmentTechnique="LineScanning", NumberOfFractions=30,
    )
    isocenter = beam_set.CreateDefaultIsocenterData(Position={"x": 0, "y": 0, "z": 0})
    beam = beam_set.CreatePBSIonBeam(Name="NewBeam", IsocenterData=isocenter, GantryAngle=180)
    beam.CreatePBSIonSegment(
        NominalEnergy=150, SpotPositions=[{"x": -0.5, "y": 0}, {"x": 0.5, "y": 0}],
        SpotWeights=[0.5, 0.5],
    )
    beam_set.AddRoiPrescriptionDoseReference(RoiName="Target", DoseValue=6000)
get_current("Patient").Save()
set_progress("Test plan created", percentage=100)
print(plan.Name, beam_set.DicomPlanLabel, beam.Name)
