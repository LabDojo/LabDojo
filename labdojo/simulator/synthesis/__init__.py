"""Batch 5b synthesis devices, also available through synthesis_devices."""

from types import FunctionType as _FunctionType

from labdojo.simulator.synthesis.constants import (
    A, AB, AMBIENT_C, ATM_BAR, BENCH_TAU_S, CAPPED, CLOCK_STEP_S, CONTAINER_FORMATS, DATASET_REVISION, LIBRARY,
    MAX_LENGTH, MW_EFFICIENCY_SCALE, MW_POWER_DENSITY, OLIGOS, PARAMETERS, PEPTIDES, PEPTIDE_SIDE, R, REACT,
    REACTION, RESIDUE_DA, RESIN, R_GAS, ReactionClock, S, SMALL, SOLVENTS, STATION_ERRORS, SUPPORT, SYNTHETIC,
    SynthesisError, UNIT_DA, WATER_DA, _FACADE_MODULE, _ctype, _ensure, _expm1, _k, _key, _name,
    _react_effect, _register, _set, _solvent, _value, check, dominant, kinetics, mix_solvents, molar_mass, oligo,
    peptide, public_spec, rate_constants, react, solvent_range_c, spec, vapour_pressure_bar,
)
from labdojo.simulator.synthesis.runtime import (
    Container, Station, SynthesisCell, _amounts, _downsample, _has_contents, _lineage_label, _range_check, _s,
)
from labdojo.simulator.synthesis.reactors import (
    ASIA_CELLS, ASIA_DEAD_UL, ASIA_MARGIN, ASIA_NOISE_BAR, ASIA_PUMP_LIMIT_BAR, ASIA_REACTORS, ASIA_RESISTANCE,
    ASIA_SOURCE, AsiaDiscovery, MW_AUTOSAMPLER_S, MW_IR_DEVIATION, MW_NOISE, MW_SOURCE, MW_SPEC, MW_UNLOCK,
    MW_VIALS, MYA_COOLANT_C, MYA_SOURCE, MYA_STEP_S, MYA_STIR, MYA_THERMAL, Monowave, Mya4, SYRINGES,
)
from labdojo.simulator.synthesis.purification import (
    CARTRIDGES, RACKS, SELEKT_DWELL_ML, SELEKT_MAX_BAR, SELEKT_PACKING, SELEKT_PATH_CM, SELEKT_PLATES,
    SELEKT_SATURATION_AU, SELEKT_SILICA, SELEKT_SOURCE, SOLVENT_UV, Selekt, gaussian_cdf,
)
from labdojo.simulator.synthesis.biopolymer import (
    DMT_SPECTRUM, LB_AGGREGATION, LB_KINETICS, LB_METHOD, LB_OVERHEAD, LB_SOURCE, LB_VOLUMES, LibertyBlue,
    OLIGO_CE_MAX, OLIGO_CHEMISTRY, OLIGO_FLOW_PER_CV, OLIGO_METHOD, OLIGO_OVERHEAD_S, OLIGO_SOURCE, OLIGO_UV,
    Oligosynt,
)
from labdojo.simulator.synthesis.layer import (
    ASSETS, ASSET_FILE, STATIONS, SynthesisLayer, TRAY_FIELDS, _cls, bottle, catalogue, demo, manual, manual_text,
    reaction_mixture, resin, support,
)


def _preserve_pickle_paths():
    """Keep writing the original module path for the moved classes and functions."""
    for symbol in globals().values():
        if not isinstance(symbol, (type, _FunctionType)) or not symbol.__module__.startswith(f"{__name__}."):
            continue
        symbol.__module__ = _FACADE_MODULE
        if isinstance(symbol, type):
            for method in vars(symbol).values():
                if isinstance(method, (classmethod, staticmethod)):
                    method = method.__func__
                if isinstance(method, _FunctionType):
                    method.__module__ = _FACADE_MODULE


_preserve_pickle_paths()
