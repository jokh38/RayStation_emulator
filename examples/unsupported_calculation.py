"""Expected to fail with UnsupportedAPIError; no fake dose calculation."""
from connect import get_current

get_current("BeamSet").ComputeDose(DoseAlgorithm="IonMonteCarlo", ForceRecompute=True)
