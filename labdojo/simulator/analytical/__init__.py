"""Batch 1 analytical devices subpackage (re-exported by analytical_devices.py thin facade)."""

from labdojo.simulator.analytical.constants import (
    ANALYTES, COMPONENTS, CONTENTS, INJECT, OFFICIAL_ERRORS, PARAMETERS, PROTEINS, REAGENTS,
    SMALL_MOLECULES, VOLATILES,
    _ASSUME, _EXPLORIS, _G7111, _G7114, _G7116, _G7117, _G7129, _G7162,
    _GC_DS, _GC_OP, _HS_DS, _HS_OP, _LCHELP, _SYNTH, _ORBI_SETUP, _PA800_MANUAL,
    _SEC_SETUP, _USP467, _VQ_AS, _VQ_PUMP, _VQ_SYS, _e, _key, _name, _p,
    _props, _text, _value,
)
from labdojo.simulator.analytical.runtime import (
    AnalyticalDevice, DeviceFault, Vial, _grid, _round, add_components,
    aliquot_operation, amounts_of, detector_trace, eluent_viscosity_pas,
    enable_lineage, gaussian_cdf, hand_over, hand_over_aliquot, integrate,
    lineage_label, linear_fit, peakwidth_entry, protein_absorptivity,
    response_noise_sd, rounded_peaks, take_aliquot, uv_extinction,
    water_viscosity_pas,
)
from labdojo.simulator.analytical.chromatography import (
    COLUMNS, GPCSEC, HPLC1260, LiquidChromatograph, OrbitrapLCMS,
)
from labdojo.simulator.analytical.ce_gc import (
    GC8890, HS8697, PA800,
)

DEVICES = {cls.key: cls for cls in (HPLC1260, OrbitrapLCMS, GPCSEC, PA800, GC8890, HS8697)}

__all__ = [
    "ANALYTES", "AnalyticalDevice", "COLUMNS", "COMPONENTS", "CONTENTS", "DEVICES",
    "DeviceFault", "GC8890", "GPCSEC", "HPLC1260", "HS8697", "INJECT",
    "LiquidChromatograph", "OFFICIAL_ERRORS", "OrbitrapLCMS", "PA800", "PARAMETERS", "PROTEINS",
    "REAGENTS", "SMALL_MOLECULES", "VOLATILES", "Vial",
    "add_components", "aliquot_operation", "amounts_of", "detector_trace",
    "eluent_viscosity_pas", "enable_lineage", "gaussian_cdf", "hand_over",
    "hand_over_aliquot", "integrate", "lineage_label", "linear_fit",
    "peakwidth_entry", "protein_absorptivity", "response_noise_sd",
    "rounded_peaks", "take_aliquot", "uv_extinction", "water_viscosity_pas",
]
