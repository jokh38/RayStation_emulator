"""An RS-style script: the runner provides connect without editing this script."""
from connect import get_current

patient = get_current("Patient")
beam_set = get_current("BeamSet")
examination = beam_set.GetPlanningExamination()
dose = beam_set.FractionDose
value = dose.InterpolateDoseInPoint(
    Point={"x": 0, "y": 0, "z": 0},
    PointFrameOfReference=examination.EquipmentInfo.FrameOfReference,
)
print("Patient:", patient.PatientID)
print("Fraction dose at isocenter:", value, "cGy")
print("Target average:", dose.GetDoseStatistic(RoiName="Target", DoseType="Average"), "cGy")
