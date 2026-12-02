"""Observed API contracts, independent from emulated behavior."""
import json
from functools import lru_cache
from pkgutil import get_data


@lru_cache(maxsize=1)
def catalog():
    return json.loads(get_data("rs_emulator", "data/contracts.json"))


def _props(writable=(), readonly=()):
    entry = lambda w: {"kind": "value", "readable": True, "type": None, "writable": w}
    return dict({n: entry(True) for n in writable}, **{n: entry(False) for n in readonly})


# Optimization function parameter types the probe's census has not met (2026-11-27: only a DVH function's
# parameters, without EudParameterA) but scripts use: RaySearch's sg5_copy_optimization_functions.py reads and sets
# these members, and the override run of 2026-11-24 did the same; dose fall-off and uniformity constraint
# parameters have no FunctionType (RaySearch's example tests hasattr). The census types that had the members the
# emulator listed here before (EquipmentInfo, prescriptions, Objective, OptimizationFunction, StructureSet) are in
# contracts.json now (tools/build_rs_contracts.py EMULATOR_NAMES).
SUPPLEMENTAL_TYPES = {
    "DoseFunctionParameters": {"methods": {}, "properties": _props(
        writable=("DoseLevel", "PercentVolume", "EudParameterA", "Weight"), readonly=("FunctionType",))},
    "DoseFallOffParameters": {"methods": {}, "properties": _props(
        writable=("HighDoseLevel", "LowDoseLevel", "LowDoseDistance", "AdaptToTargetDoseLevels", "Weight",
                  "PenaltyType", "RelativeLowDoseWeight", "Smoothness", "VicinityExponent"))},
    "UniformityConstraintParameters": {"methods": {}, "properties": _props(writable=("PercentStdDeviation", "Weight"))},
}


@lru_cache(maxsize=1)
def v2025_hints():
    """Hints from RayStation v2025's typed API for commands whose argument names match the captured 2023B ones
    (tools/build_v2025_hints.py); another version, so they are shown, never enforced."""
    return json.loads(get_data("rs_emulator", "data/v2025_hints.json"))


def v2025_hint(api_type, method):
    """The v2025 hint of one command ({"status": "same", "arguments", "returns", ...} or why there is none)."""
    return v2025_hints()["types"].get(api_type, {}).get(method)


def contract(api_type):
    return catalog()["types"].get(api_type, SUPPLEMENTAL_TYPES.get(
        api_type, {"methods": {}, "properties": {}}))
