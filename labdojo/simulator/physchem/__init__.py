"""Batch 4 physchem stations subpackage (re-exported by physchem_devices.py thin facade)."""

from labdojo.simulator.physchem.constants import (
    AMORPHOUS, BUFFER_ACID, BUFFER_BASE, CARGO, CARGO_IN, CHAR, CRYSTALLINE, DATASET_REVISION,
    DECOMP, DECOMPOSING, DEGRADANT, DEGRADATION_SOURCE, ETHANOL, EXCIPIENT, EXCIPIENT_DECOMP_SHIFT_C,
    FARADAY_C_MOL, FORMS, FORM_I, FORM_II, HEADSPACE, ICE, IMPURITY, LIPID, MASS_COMPONENTS, MATERIALS,
    MKT_DH_J_MOL, NERNST_MV, OFFICIAL_STATION_ERRORS, PARAMETERS, PKA_A, PKA_BUFFER, R_GAS, SOLIDS, SOLVENT,
    STATION_ERRORS,
    SYNTHETIC, StationError, VANT_HOFF_SOURCE, VOLATILE_FRACTION, WATER,
    WATER_IN_VOLATILES, WATER_MG_PER_COULOMB, WATER_MOLAR_MASS_KG_MOL, _BOUNDS, _DESCRIPTIONS,
    _PROPERTIES, _UNITS, _gab, _gk, _gv, _key, _material, _name, _process, _props, _register, _text,
    _value, lineage_guard, lineage_label, unit,
)
from labdojo.simulator.physchem.thermodynamics import (
    CLIMATE, HEATING, _climate, _solid_masses, _with, arrhenius_rate, climate_step, compound_moles_mmol,
    degradation_rate_per_s, equilibrium_water, gab_uptake, heat, heat_step, ice_vapour_pressure_pa,
    particle_size_um, saturation_pressure_pa, solid_mass_mg, sorption_tau_s, vapour_density_mg_ml,
    water_activity,
)
from labdojo.simulator.physchem.runtime import (
    CLOCK_STEP_S, CONTAINER_FORMATS, ClimateClock, Container, PRIVATE_SPEC_KEYS, PhyschemCell,
    SEALING_AIR, Station, _climate_active, _evidence_rows, _s, check, public_spec, spec,
)
from labdojo.simulator.physchem.instruments_titration_thermal import (
    CYLINDER_MAX_RATE, KF_DRIFT, KF_GAS_LAG_S, KF_GAS_MOISTURE, KF_RATES, KF_SOURCE, KarlFischerOven,
    MP70_LAG, MP70_SOURCE, MP70_WIDTH, MeltingPoint, OMNIS_ELECTRODE_TAU_S, OMNIS_ERC_SCALE, OMNIS_HW,
    OMNIS_NOISE_MV, OMNIS_SOURCE, OVEN_SOURCE, OmnisTitrator, TGA_BUOYANCY, TGA_FLOW_LAG, TGA_NOISE,
    TGA_OVERHEAD, TGA_SOURCE, TGA_STEP_THRESHOLD, ThermoGravimetric,
)
from labdojo.simulator.physchem.instruments_solid_state import (
    DVS_CLASSES, DVS_NOISE, DVS_RH_OFFSET, DVS_SOURCE, PowderDiffraction, VapourSorption, WAVELENGTH_A,
    XRD_ORIENTATION, XRD_PEAKS, XRD_SCALE, XRD_SOURCE, _peaks,
)
from labdojo.simulator.physchem.instruments_process import (
    ClimateChamber, DH_SUBLIMATION, FreezeDryer, IGNITE_EE, IGNITE_PDI, IGNITE_SIZE, IGNITE_SOURCE,
    KBF_NOISE, KBF_SOURCE, LYO_DESORPTION, LYO_HEAT, LYO_PIRANI, LYO_RESISTANCE, LYO_SOURCE, LYO_TDS,
    NanoAssemblr, VIAL_AREAS_M2,
)
from labdojo.simulator.physchem.layer import (
    ASSETS, ASSET_FILE, CATALOG, COMMON_RESULTS, GENERIC, STATIONS, StationLayer, _cls, _file,
    catalogue, demo, demo_lot, describe_station, main, manual, manual_text,
)

__all__ = [
    "AMORPHOUS", "ASSETS", "ASSET_FILE", "BUFFER_ACID", "BUFFER_BASE", "CARGO", "CARGO_IN", "CATALOG",
    "CHAR", "CLIMATE", "CLOCK_STEP_S", "COMMON_RESULTS", "CONTAINER_FORMATS", "CRYSTALLINE", "CYLINDER_MAX_RATE",
    "ClimateChamber", "ClimateClock", "Container", "DATASET_REVISION", "DECOMP", "DECOMPOSING",
    "DEGRADANT", "DEGRADATION_SOURCE", "DH_SUBLIMATION", "DVS_CLASSES", "DVS_NOISE", "DVS_RH_OFFSET",
    "DVS_SOURCE", "ETHANOL", "EXCIPIENT", "EXCIPIENT_DECOMP_SHIFT_C", "FARADAY_C_MOL", "FORMS",
    "FORM_I", "FORM_II", "FreezeDryer", "GENERIC", "HEADSPACE", "HEATING", "ICE", "IGNITE_EE",
    "IGNITE_PDI", "IGNITE_SIZE", "IGNITE_SOURCE", "IMPURITY", "KBF_NOISE", "KBF_SOURCE", "KF_DRIFT",
    "KF_GAS_LAG_S", "KF_GAS_MOISTURE", "KF_RATES", "KF_SOURCE", "KarlFischerOven", "LIPID", "LYO_DESORPTION",
    "LYO_HEAT", "LYO_PIRANI", "LYO_RESISTANCE", "LYO_SOURCE", "LYO_TDS", "MASS_COMPONENTS", "MATERIALS",
    "MKT_DH_J_MOL", "MP70_LAG", "MP70_SOURCE", "MP70_WIDTH", "MeltingPoint", "NERNST_MV", "NanoAssemblr",
    "OFFICIAL_STATION_ERRORS", "OMNIS_ELECTRODE_TAU_S", "OMNIS_ERC_SCALE", "OMNIS_HW", "OMNIS_NOISE_MV", "OMNIS_SOURCE", "OVEN_SOURCE",
    "OmnisTitrator", "PARAMETERS", "PKA_A", "PKA_BUFFER", "PRIVATE_SPEC_KEYS", "PhyschemCell",
    "PowderDiffraction", "R_GAS", "SEALING_AIR", "SOLIDS", "SOLVENT", "STATIONS", "STATION_ERRORS",
    "SYNTHETIC", "Station", "StationError", "StationLayer", "TGA_BUOYANCY", "TGA_FLOW_LAG", "TGA_NOISE",
    "TGA_OVERHEAD", "TGA_SOURCE", "TGA_STEP_THRESHOLD", "ThermoGravimetric",
    "VANT_HOFF_SOURCE", "VIAL_AREAS_M2", "VOLATILE_FRACTION", "VapourSorption", "WATER", "WATER_IN_VOLATILES",
    "WATER_MG_PER_COULOMB", "WATER_MOLAR_MASS_KG_MOL", "WAVELENGTH_A", "XRD_ORIENTATION", "XRD_PEAKS",
    "XRD_SCALE", "XRD_SOURCE", "arrhenius_rate", "catalogue", "check", "climate_step", "compound_moles_mmol",
    "degradation_rate_per_s", "demo", "demo_lot", "describe_station", "equilibrium_water", "gab_uptake",
    "heat", "heat_step", "ice_vapour_pressure_pa", "lineage_guard", "lineage_label", "main", "manual",
    "manual_text", "particle_size_um", "public_spec", "saturation_pressure_pa", "solid_mass_mg",
    "sorption_tau_s", "spec", "unit", "vapour_density_mg_ml", "water_activity",
]
