"""Shared Well, Plate, neutral CarrierFormat registry, and unified Carrier definitions."""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import InitVar, dataclass, field
import importlib
from math import isfinite
import re
import sys
from types import MappingProxyType, ModuleType
import weakref

from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator import sample_types


WELL_ID = re.compile(r"[A-H](?:[1-9]|1[0-2])")
FLUORESCENCE_KEY = re.compile(r"[1-9][0-9]*/[1-9][0-9]*")
SEALS = ("none", "sealed", "leaky")
PLATE_TYPES = ("clear_ps", "clear_ps_tc", "uv_transparent", "black", "white")
OPAQUE_PLATES = ("black", "white")
FOOTPRINTS = ("sbs", "vial", "tube", "pan", "cartridge", "flow_cell")
_EXTENDED_ROW_NAMES = tuple([chr(65 + i) for i in range(26)] + [f"A{chr(65 + i)}" for i in range(6)])


def _grid_well_names(rows: int, columns: int) -> tuple[str, ...]:
    if isinstance(rows, bool) or not isinstance(rows, int) or not 1 <= rows <= len(_EXTENDED_ROW_NAMES):
        raise ValueError(f"rows must be an int between 1 and {len(_EXTENDED_ROW_NAMES)}")
    if isinstance(columns, bool) or not isinstance(columns, int) or columns < 1:
        raise ValueError("columns must be a positive int")
    return tuple(f"{_EXTENDED_ROW_NAMES[r]}{c + 1}" for r in range(rows) for c in range(columns))


def _check_finite_number(value, *, name, allow_zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be finite")
    if allow_zero:
        if value < 0:
            raise ValueError(f"{name} must be nonnegative")
    elif value <= 0:
        raise ValueError(f"{name} must be positive")
    return float(value)


def _check_nonempty_str(value, *, name):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _check_location(location):
    if (
        not isinstance(location, tuple)
        or len(location) != 2
        or not isinstance(location[0], str)
        or not location[0]
        or location[0] != location[0].strip()
        or (
            location[1] is not None
            and (not isinstance(location[1], str) or not location[1] or location[1] != location[1].strip())
        )
    ):
        raise ValueError("location must be a 2-tuple of (non-empty host, None or non-empty slot)")
    return location


def _copy_plain_public_value(value, *, path="public_meta"):
    """Validate and copy JSON-plain values so public_meta cannot hold internal simulator objects."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_copy_plain_public_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value)]
    if isinstance(value, tuple):
        return tuple(_copy_plain_public_value(item, path=f"{path}[{idx}]") for idx, item in enumerate(value))
    if isinstance(value, Mapping):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} keys must be strings")
            out[key] = _copy_plain_public_value(item, path=f"{path}.{key}")
        return out
    raise TypeError(f"{path} only accepts plain public values, got {type(value).__name__}")


def _validate_well_entry(name, well, *, well_capacity_ul, allowed_wells=None):
    valid_name = (
        isinstance(name, str) and (name in allowed_wells if allowed_wells is not None else bool(WELL_ID.fullmatch(name)))
    )
    if not valid_name or not 0 <= well.volume_ul <= well_capacity_ul:
        raise ValueError(f"Invalid well or volume: {name}")
    if not isfinite(well.dye_nmol) or well.dye_nmol < 0:
        raise ValueError(f"Invalid dye amount: {name}")
    if well.volume_ul == 0 and well.dye_nmol > 0:
        raise ValueError(f"An empty well cannot contain dye: {name}")
    if well.volume_ul == 0 and getattr(well, "components", None):
        raise ValueError(f"An empty well cannot contain components: {name}")


@dataclass(frozen=True)
class CarrierFormat:
    """Neutral static specification of a physical sample carrier."""

    name: str
    well_names: tuple[str, ...]
    well_capacity_ul: float
    well_area_mm2: float | None
    default_seal: str = "none"
    headspace_ml: float = 0.0
    category: str = "plate"
    description: str = ""
    rows: int | None = None
    columns: int | None = None
    cap_diameter_mm: float | None = None
    # Optional recommended usable fill volume (uL); omitted from pickled state when None
    # so existing CarrierFormat protocol-4 pickles remain byte-identical.
    usable_volume_ul: float | None = None
    # Physical carrier footprint; omitted from pickled state when "sbs" so existing
    # CarrierFormat protocol-4 pickles (e.g. EXPLICIT_96_PARENT_HEX) remain byte-identical.
    footprint: str = "sbs"

    def __post_init__(self):
        _check_nonempty_str(self.name, name="name")
        if isinstance(self.well_names, (str, bytes)) or not isinstance(self.well_names, (tuple, list)):
            raise TypeError("well_names must be a tuple or list of well name strings")
        normalized_wells = tuple(_check_nonempty_str(well_name, name="well_name") for well_name in self.well_names)
        if len(set(normalized_wells)) != len(normalized_wells):
            raise ValueError(f"Duplicate well names in CarrierFormat {self.name!r}")
        object.__setattr__(self, "well_names", normalized_wells)

        allow_zero = len(normalized_wells) == 0
        object.__setattr__(
            self,
            "well_capacity_ul",
            _check_finite_number(self.well_capacity_ul, name="well_capacity_ul", allow_zero=allow_zero),
        )
        if self.well_area_mm2 is not None:
            object.__setattr__(
                self,
                "well_area_mm2",
                _check_finite_number(self.well_area_mm2, name="well_area_mm2", allow_zero=allow_zero),
            )
        if self.default_seal not in SEALS:
            raise ValueError(f"default_seal must be one of {SEALS}")
        object.__setattr__(
            self,
            "headspace_ml",
            _check_finite_number(self.headspace_ml, name="headspace_ml", allow_zero=True),
        )
        _check_nonempty_str(self.category, name="category")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")
        if (self.rows is None) != (self.columns is None):
            raise ValueError("rows and columns must both be set or both be None")
        if self.rows is not None:
            for dim_name, dim_val in (("rows", self.rows), ("columns", self.columns)):
                if isinstance(dim_val, bool) or not isinstance(dim_val, int) or dim_val <= 0:
                    raise ValueError(f"{dim_name} must be a positive int")
            if self.rows * self.columns != len(normalized_wells):
                raise ValueError(
                    f"rows * columns ({self.rows * self.columns}) must match well_count ({len(normalized_wells)})"
                )
        if self.cap_diameter_mm is not None:
            object.__setattr__(
                self,
                "cap_diameter_mm",
                _check_finite_number(self.cap_diameter_mm, name="cap_diameter_mm"),
            )
        if self.usable_volume_ul is not None:
            usable = _check_finite_number(self.usable_volume_ul, name="usable_volume_ul")
            if usable > self.well_capacity_ul:
                raise ValueError(
                    f"usable_volume_ul ({usable}) cannot exceed well_capacity_ul ({self.well_capacity_ul})"
                )
            object.__setattr__(self, "usable_volume_ul", usable)
        if self.footprint not in FOOTPRINTS:
            raise ValueError(f"footprint must be one of {FOOTPRINTS}")

    def __getstate__(self):
        state = dict(self.__dict__)
        if state.get("usable_volume_ul") is None:
            state.pop("usable_volume_ul", None)
        if state.get("footprint", "sbs") == "sbs":
            state.pop("footprint", None)
        return state

    @property
    def well_count(self) -> int:
        return len(self.well_names)

    @property
    def is_single_well(self) -> bool:
        return len(self.well_names) == 1

    @property
    def single_well_name(self) -> str | None:
        return self.well_names[0] if len(self.well_names) == 1 else None

    def has_well(self, name: str) -> bool:
        return isinstance(name, str) and name in self.well_names


_CARRIER_FORMATS: dict[str, CarrierFormat] = {}
CARRIER_FORMATS: Mapping[str, CarrierFormat] = MappingProxyType(_CARRIER_FORMATS)
_FAMILY_CARRIER_FORMATS: dict[str, dict[str, CarrierFormat]] = {}
_FAMILY_CARRIER_FORMAT_VIEWS: dict[str, Mapping[str, CarrierFormat]] = {}
FAMILY_CARRIER_FORMATS: Mapping[str, Mapping[str, CarrierFormat]] = MappingProxyType(_FAMILY_CARRIER_FORMAT_VIEWS)
_SBS_RACK_FORMATS: dict[str, CarrierFormat] = {}
SBS_RACK_FORMATS: Mapping[str, CarrierFormat] = MappingProxyType(_SBS_RACK_FORMATS)


def register_carrier_format(
    spec: CarrierFormat,
    *,
    exist_ok: bool = False,
    family: str | None = None,
    shared: bool = True,
) -> CarrierFormat:
    """Register a neutral CarrierFormat in CARRIER_FORMATS and/or a family-scoped table.

    Formats with conflicting definitions across families (such as ``microplate_384``) register
    with ``family=<family>, shared=False`` so no single global default overwrites another family.
    """
    if not isinstance(spec, CarrierFormat):
        raise TypeError("spec must be a CarrierFormat")
    if family is not None:
        _check_nonempty_str(family, name="family")
    if family is None and not shared:
        raise ValueError("shared=False requires a family name")

    registered = spec
    if shared:
        for other_family, table in _FAMILY_CARRIER_FORMATS.items():
            other = table.get(spec.name)
            if other is not None and (spec.name not in _CARRIER_FORMATS or other != spec):
                raise ValueError(
                    f"CarrierFormat {spec.name!r} is family-scoped in {other_family!r}; "
                    "cannot register a single global default"
                )
        existing_global = _CARRIER_FORMATS.get(spec.name)
        if existing_global is not None:
            if exist_ok and existing_global == spec:
                registered = existing_global
            else:
                raise ValueError(f"CarrierFormat {spec.name!r} is already registered")
    if family is not None:
        existing_family = _FAMILY_CARRIER_FORMATS.get(family, {}).get(spec.name)
        if existing_family is not None:
            if exist_ok and existing_family == registered:
                registered = existing_family
            else:
                raise ValueError(f"CarrierFormat {spec.name!r} is already registered in family {family!r}")

    if shared:
        _CARRIER_FORMATS.setdefault(spec.name, registered)
        registered = _CARRIER_FORMATS[spec.name]
    if family is not None:
        if family not in _FAMILY_CARRIER_FORMATS:
            _FAMILY_CARRIER_FORMATS[family] = {}
            _FAMILY_CARRIER_FORMAT_VIEWS[family] = MappingProxyType(_FAMILY_CARRIER_FORMATS[family])
        _FAMILY_CARRIER_FORMATS[family][spec.name] = registered
    return registered


def family_carrier_formats(family: str) -> Mapping[str, CarrierFormat]:
    """Return the read-only CarrierFormat table registered for one workstation family."""
    if not isinstance(family, str) or family not in _FAMILY_CARRIER_FORMAT_VIEWS:
        raise ValueError(f"Unknown carrier format family: {family!r}")
    return _FAMILY_CARRIER_FORMAT_VIEWS[family]


def carrier_format(name_or_spec: str | CarrierFormat, *, family: str | None = None) -> CarrierFormat:
    """Resolve a registered CarrierFormat by name (globally or within ``family``) or return an explicit spec."""
    if family is not None:
        table = family_carrier_formats(family)
        if isinstance(name_or_spec, CarrierFormat):
            return name_or_spec
        if not isinstance(name_or_spec, str) or name_or_spec not in table:
            raise ValueError(f"Unknown carrier format {name_or_spec!r} in family {family!r}")
        return table[name_or_spec]
    if isinstance(name_or_spec, CarrierFormat):
        return name_or_spec
    if isinstance(name_or_spec, str) and name_or_spec in _CARRIER_FORMATS:
        return _CARRIER_FORMATS[name_or_spec]
    if isinstance(name_or_spec, str) and name_or_spec in _SBS_RACK_FORMATS:
        return _SBS_RACK_FORMATS[name_or_spec]
    if isinstance(name_or_spec, str):
        matching = sorted(fam for fam, table in _FAMILY_CARRIER_FORMATS.items() if name_or_spec in table)
        if matching:
            raise ValueError(
                f"Carrier format {name_or_spec!r} is family-scoped (available in {', '.join(matching)}); "
                "pass family=... or an explicit CarrierFormat"
            )
    raise ValueError(f"Unknown carrier format: {name_or_spec!r}")


_MICROPLATE_96 = register_carrier_format(
    CarrierFormat(
        name="microplate_96",
        well_names=_grid_well_names(8, 12),
        well_capacity_ul=360.0,
        well_area_mm2=32.0,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="96-well microplate (A1-H12)",
        rows=8,
        columns=12,
    )
)

# Physchem family (12 single-well A1 containers; runtime well_area_mm2 = 50.0).
_PHYSCHEM_FOOTPRINT_BY_CAT = {
    "vial": "vial",
    "tube": "tube",
    "pan": "pan",
}
for _pc_name, _pc_desc, _pc_cap, _pc_seal, _pc_headspace, _pc_cat in (
    ("titration_beaker", "75 mL titration beaker of the OMNIS Sample Robot rack", 75000.0, "none", 0.0, "beaker"),
    ("kf_oven_vial", "6 mL crimp-sealed oven sample vial (Metrohm 6.2420.007 type)", 6000.0, "sealed", 6.0, "vial"),
    ("mp_capillary", "melting point glass capillary, 1.0 mm inner diameter", 30.0, "none", 0.0, "capillary"),
    ("tga_pan", "platinum, ceramic or aluminium TGA pan (100 µL)", 100.0, "none", 0.0, "pan"),
    ("dvs_pan", "DVS sample pan", 1000.0, "none", 0.0, "pan"),
    ("xrd_holder", "zero-background powder holder of the sample changer", 200.0, "none", 0.0, "holder"),
    ("lyo_vial", "10R tubing vial, 24 mm outer diameter", 10000.0, "none", 0.0, "vial"),
    ("stability_dish", "open stability dish", 20000.0, "none", 0.0, "dish"),
    ("stability_vial", "closed stability vial", 20000.0, "sealed", 0.0, "vial"),
    ("ignite_syringe", "Ignite syringe (1, 3, 5 or 10 mL; 20 or 30 mL for the dilution line)", 30000.0, "sealed", 0.0, "syringe"),
    ("ignite_tube", "Ignite collection tube (15 or 50 mL)", 50000.0, "sealed", 0.0, "tube"),
    ("stock_vial", "bulk sample vial of a lot", 100000.0, "none", 0.0, "vial"),
):
    register_carrier_format(
        CarrierFormat(
            name=_pc_name,
            well_names=("A1",),
            well_capacity_ul=_pc_cap,
            well_area_mm2=50.0,
            default_seal=_pc_seal,
            headspace_ml=_pc_headspace,
            category=_pc_cat,
            description=_pc_desc,
            footprint=_PHYSCHEM_FOOTPRINT_BY_CAT.get(_pc_cat, "sbs"),
        ),
        family="physchem",
    )

# Compound management family (9 formats; microplate_384 stays family-scoped with shared=False so
# biophysics (10.0 mm2 / 110.0 uL) and cell_bead (10.0 mm2 / 120.0 uL) keep distinct values).
_WELLS_384 = _grid_well_names(16, 24)
_WELLS_1536 = _grid_well_names(32, 48)
register_carrier_format(
    CarrierFormat(
        name="echo_384pp",
        well_names=_WELLS_384,
        well_capacity_ul=80.0,
        well_area_mm2=12.25,
        category="plate",
        description="Echo qualified 384-well polypropylene source plate (A1-P24)",
        rows=16,
        columns=24,
    ),
    family="compound_management",
)
register_carrier_format(
    CarrierFormat(
        name="echo_384ldv",
        well_names=_WELLS_384,
        well_capacity_ul=20.0,
        well_area_mm2=6.0,
        category="plate",
        description="Echo qualified 384-well low-dead-volume source plate (A1-P24)",
        rows=16,
        columns=24,
    ),
    family="compound_management",
)
register_carrier_format(_MICROPLATE_96, exist_ok=True, family="compound_management")
register_carrier_format(
    CarrierFormat(
        name="microplate_384",
        well_names=_WELLS_384,
        well_capacity_ul=130.0,
        well_area_mm2=13.0,
        category="plate",
        description="384-well microplate for compound management (A1-P24, 130 uL)",
        rows=16,
        columns=24,
    ),
    family="compound_management",
    shared=False,
)
register_carrier_format(
    CarrierFormat(
        name="microplate_1536",
        well_names=_WELLS_1536,
        well_capacity_ul=13.0,
        well_area_mm2=2.25,
        category="plate",
        description="1536-well microplate (A1-AF48)",
        rows=32,
        columns=48,
    ),
    family="compound_management",
)
register_carrier_format(
    CarrierFormat(
        name="dosing_vial_rack",
        well_names=tuple(str(i + 1) for i in range(30)),
        well_capacity_ul=4000.0,
        well_area_mm2=110.0,
        category="rack",
        description="30-position powder dosing vial rack (1-30)",
    ),
    family="compound_management",
)
register_carrier_format(
    CarrierFormat(
        name="screw_cap_tube",
        well_names=("A1",),
        well_capacity_ul=15000.0,
        well_area_mm2=150.0,
        category="tube",
        description="15 mL screw-cap tube (20 mm cap)",
        cap_diameter_mm=20.0,
        footprint="tube",
    ),
    family="compound_management",
)
register_carrier_format(
    CarrierFormat(
        name="reagent_bottle",
        well_names=("bottle",),
        well_capacity_ul=1_000_000.0,
        well_area_mm2=2000.0,
        category="bottle",
        description="1 L bulk reagent bottle",
    ),
    family="compound_management",
)
register_carrier_format(
    CarrierFormat(
        name="dosing_head",
        well_names=("head",),
        well_capacity_ul=100_000.0,
        well_area_mm2=1.0,
        category="head",
        description="powder dosing head reservoir",
    ),
    family="compound_management",
)

# Analytical family: generic 2 mL autosampler vial (12x32 mm outer envelope).
# Public nominal capacity is 2000.0 uL and standard flat-bottom device usable fill volume is
# 1500.0 uL (residual <170 uL); effective internal cavity cross-sectional area stays None
# (unknown) unless an explicit per-instance measured well_area_mm2 override is supplied.
register_carrier_format(
    CarrierFormat(
        name="vial_2ml",
        well_names=("A1",),
        well_capacity_ul=2000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="vial",
        description=(
            "Generic 2 mL autosampler vial (12x32 mm envelope; 2000 uL nominal capacity, "
            "1500 uL usable fill volume; effective internal area unknown)"
        ),
        usable_volume_ul=1500.0,
        footprint="vial",
    ),
    family="analytical",
)

# Analytical family: generic 10 / 20 / 22 mL GC headspace vials (Agilent 8697 adaptor-free sizes;
# 22.40 to 23.10 mm outer width, screw or crimp top, flat or rounded bottom).
# Nominal vial sizes are 10000 / 20000 / 22000 uL with matching nominal headspace_ml (10 / 20 / 22 mL);
# liquid usable fill depends on SKU and method phase ratio (e.g. HS8697 requires liquid_ml < vial_size),
# closure finish spans 18 mm screw and 20 mm crimp, and effective internal cross-sectional area stays None
# (unknown) unless an explicit per-instance measured well_area_mm2 override is supplied.
register_carrier_format(
    CarrierFormat(
        name="headspace_vial_10ml",
        well_names=("A1",),
        well_capacity_ul=10000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=10.0,
        category="vial",
        description=(
            "Generic 10 mL GC headspace vial (10000 uL nominal capacity, >=47.0 mm closed height; "
            "method-dependent liquid fill; effective internal area unknown)"
        ),
        footprint="vial",
    ),
    family="analytical",
)
register_carrier_format(
    CarrierFormat(
        name="headspace_vial_20ml",
        well_names=("A1",),
        well_capacity_ul=20000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=20.0,
        category="vial",
        description=(
            "Generic 20 mL GC headspace vial (20000 uL nominal capacity, <=79.0 mm closed height; "
            "method-dependent liquid fill; effective internal area unknown)"
        ),
        footprint="vial",
    ),
    family="analytical",
)
register_carrier_format(
    CarrierFormat(
        name="headspace_vial_22ml",
        well_names=("A1",),
        well_capacity_ul=22000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=22.0,
        category="vial",
        description=(
            "Generic 22 mL GC headspace vial (22000 uL nominal capacity, <=79.0 mm closed height; "
            "method-dependent liquid fill; effective internal area unknown)"
        ),
        footprint="vial",
    ),
    family="analytical",
)

# Biophysics family (9 formats matching biophysics/constants.py insertion order).
# microplate_96 reuses global _MICROPLATE_96 (preserving frozen pickle description "96-well microplate (A1-H12)");
# microplate_384 (110 uL / 10 mm^2 vs compound_management 130 / 13 and cell_bead 120 / 10),
# deepwell_96 (1000 uL / 50 mm^2 vs protein_sec/protein_pipeline 2000 uL), and
# instrument_cell (ITC internal cell/syringe carrier) remain family-scoped (shared=False).
# All 9 formats keep default_seal="none", headspace_ml=0.0, and usable_volume_ul=None.
register_carrier_format(_MICROPLATE_96, exist_ok=True, family="biophysics")
register_carrier_format(
    CarrierFormat(
        name="halfarea_96",
        well_names=_MICROPLATE_96.well_names,
        well_capacity_ul=190.0,
        well_area_mm2=15.6,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="96-well half-area plate (Corning 3880)",
        rows=8,
        columns=12,
    ),
    family="biophysics",
)
register_carrier_format(
    CarrierFormat(
        name="microplate_384",
        well_names=_WELLS_384,
        well_capacity_ul=110.0,
        well_area_mm2=10.0,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="384-well plate (Corning 3540)",
        rows=16,
        columns=24,
    ),
    family="biophysics",
    shared=False,
)
register_carrier_format(
    CarrierFormat(
        name="deepwell_96",
        well_names=_MICROPLATE_96.well_names,
        well_capacity_ul=1000.0,
        well_area_mm2=50.0,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="96-well deep-well plate",
        rows=8,
        columns=12,
    ),
    family="biophysics",
    shared=False,
)
register_carrier_format(
    CarrierFormat(
        name="tzero_hermetic_pan",
        well_names=("A1",),
        well_capacity_ul=40.0,
        well_area_mm2=20.0,
        default_seal="none",
        headspace_ml=0.0,
        category="pan",
        description="Tzero hermetic aluminium pan with lid",
        footprint="pan",
    ),
    family="biophysics",
)
register_carrier_format(
    CarrierFormat(
        name="uncle_uni",
        well_names=_grid_well_names(8, 2),
        well_capacity_ul=9.0,
        well_area_mm2=2.0,
        default_seal="none",
        headspace_ml=0.0,
        category="cuvette_array",
        description="Uni: 16 sealed 9 µL quartz micro-cuvettes",
        rows=8,
        columns=2,
        footprint="cartridge",
    ),
    family="biophysics",
)
register_carrier_format(
    CarrierFormat(
        name="instrument_cell",
        well_names=("A1",),
        well_capacity_ul=400.0,
        well_area_mm2=50.0,
        default_seal="none",
        headspace_ml=0.0,
        category="cell",
        description="instrument-internal liquid volume",
    ),
    family="biophysics",
    shared=False,
)
register_carrier_format(
    CarrierFormat(
        name="maurice_cief_cartridge",
        well_names=(),
        well_capacity_ul=0.0,
        well_area_mm2=1.0,
        default_seal="none",
        headspace_ml=0.0,
        category="cartridge",
        description="Maurice cIEF cartridge",
        footprint="cartridge",
    ),
    family="biophysics",
)
register_carrier_format(
    CarrierFormat(
        name="maurice_cesds_cartridge",
        well_names=(),
        well_capacity_ul=0.0,
        well_area_mm2=1.0,
        default_seal="none",
        headspace_ml=0.0,
        category="cartridge",
        description="Maurice CE-SDS cartridge",
        footprint="cartridge",
    ),
    family="biophysics",
)

# Cell/bead empty multiwell family (4 formats matching cell_bead_common.FORMATS insertion order).
# microplate_96 reuses global _MICROPLATE_96 (preserving frozen pickle description "96-well microplate (A1-H12)");
# microplate_384 (120 uL / 10 mm^2 vs compound_management 130 / 13 and biophysics 110 / 10) remains
# family-scoped (shared=False); cedex_multi_sample_tray and kf_96_deep_well have globally unique names
# and stay shared across global and family lookups with static defaults (default_seal="none", headspace_ml=0.0).
register_carrier_format(_MICROPLATE_96, exist_ok=True, family="cell_bead")
register_carrier_format(
    CarrierFormat(
        name="microplate_384",
        well_names=_WELLS_384,
        well_capacity_ul=120.0,
        well_area_mm2=10.0,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="384-well plate",
        rows=16,
        columns=24,
    ),
    family="cell_bead",
    shared=False,
)
register_carrier_format(
    CarrierFormat(
        name="cedex_multi_sample_tray",
        well_names=_grid_well_names(1, 20),
        well_capacity_ul=330.0,
        well_area_mm2=80.0,
        default_seal="none",
        headspace_ml=0.0,
        category="tray",
        description="Multi Sample Tray, up to 20 Cedex Sample Cups",
        rows=1,
        columns=20,
    ),
    family="cell_bead",
)
register_carrier_format(
    CarrierFormat(
        name="kf_96_deep_well",
        well_names=_MICROPLATE_96.well_names,
        well_capacity_ul=1000.0,
        well_area_mm2=64.0,
        default_seal="none",
        headspace_ml=0.0,
        category="plate",
        description="KingFisher Flex 96 deep-well plate",
        rows=8,
        columns=12,
    ),
    family="cell_bead",
)

# Synthesis family (Phase 1 static empty volume vessels: 5 Mya 4 formats + 6 Monowave/Asia/Selekt liquid formats).
# Preserves legacy capacities and default_seal values from synthesis/constants.py while keeping
# unknown internal cross-sectional area as None and headspace_ml as 0.0.
# Monowave G10/G30 two-sided microwave fill ranges (2-6 mL / 6-20 mL in MW_VIALS) stay at station level
# (usable_volume_ul=None). Selekt fraction_tube is intentionally excluded because its legacy 480000.0 uL
# is a cross-rack envelope ceiling across 8 Selekt rack sizes (9 to 480 mL, default 9 mL), not a single
# tube format's fixed capacity.
register_carrier_format(
    CarrierFormat(
        name="mya_vessel_10ml",
        well_names=("A1",),
        well_capacity_ul=10000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="tube",
        description="Mya 4 reaction tube, 10 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="mya_vessel_50ml",
        well_names=("A1",),
        well_capacity_ul=50000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="flask",
        description="Mya 4 round-bottom flask, 50 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="mya_vessel_100ml",
        well_names=("A1",),
        well_capacity_ul=100000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="flask",
        description="Mya 4 round-bottom flask, 100 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="mya_vessel_250ml",
        well_names=("A1",),
        well_capacity_ul=250000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="flask",
        description="Mya 4 round-bottom flask, 250 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="mya_vessel_400ml",
        well_names=("A1",),
        well_capacity_ul=400000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="flask",
        description="Mya 4 round-bottom flask, 400 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="g10_vial",
        well_names=("A1",),
        well_capacity_ul=10000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="vial",
        description="Monowave G10 vial, 10 mL, filled with 2 to 6 mL, with snap cap and septum",
        footprint="vial",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="g30_vial",
        well_names=("A1",),
        well_capacity_ul=30000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="vial",
        description="Monowave G30 vial, 30 mL, filled with 6 to 20 mL, with snap cap and septum",
        footprint="vial",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="asia_reservoir",
        well_names=("A1",),
        well_capacity_ul=250000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="bottle",
        description="Asia reagent or solvent reservoir bottle (up to 250 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="asia_sample_vial",
        well_names=("A1",),
        well_capacity_ul=20000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="vial",
        description="sample vial at an Asia reagent injector (the loop is filled from it)",
        footprint="vial",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="asia_collection_tube",
        well_names=("A1",),
        well_capacity_ul=20000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="tube",
        description="Asia automated collector vial, 20 mL",
        footprint="tube",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_load_vial",
        well_names=("A1",),
        well_capacity_ul=20000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="vial",
        description="liquid sample for injection onto the cartridge",
        footprint="vial",
    ),
    family="synthesis",
)
# Biotage Selekt fraction racks (8 rack types from synthesis/purification.py RACKS).
# Each rack format encodes exact position count (1..N) and nominal per-position capacity (uL)
# while keeping internal well_area_mm2, grid rows/columns, cap_diameter_mm, and usable_volume_ul
# unknown (None) so no tube wall thickness or rack grid geometry is fabricated.
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_9ml",
        well_names=tuple(str(i + 1) for i in range(48)),
        well_capacity_ul=9000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 48x13x100 mm (9 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_14ml",
        well_names=tuple(str(i + 1) for i in range(35)),
        well_capacity_ul=14000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 35x16x100 mm (14 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_22ml",
        well_names=tuple(str(i + 1) for i in range(35)),
        well_capacity_ul=22000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 35x16x150 mm (22 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_27ml",
        well_names=tuple(str(i + 1) for i in range(28)),
        well_capacity_ul=27000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 28x18x150 mm (27 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_45ml",
        well_names=tuple(str(i + 1) for i in range(15)),
        well_capacity_ul=45000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 15x25x150 mm (45 mL)",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_120ml",
        well_names=tuple(str(i + 1) for i in range(6)),
        well_capacity_ul=120000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 6x120 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_240ml",
        well_names=tuple(str(i + 1) for i in range(10)),
        well_capacity_ul=240000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 10x240 mL",
    ),
    family="synthesis",
)
register_carrier_format(
    CarrierFormat(
        name="selekt_fraction_rack_480ml",
        well_names=tuple(str(i + 1) for i in range(8)),
        well_capacity_ul=480000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="Biotage Selekt fraction rack, 8x480 mL",
    ),
    family="synthesis",
)
# Synthesis family: generic empty stock bottle (Phase 1 static registration).
# Preserves legacy description, well_capacity_ul=1000000.0 (existing simulation nominal ceiling only),
# and default_seal="sealed" from synthesis/constants.py. Internal cross-sectional area, specific SKU,
# and usable fill volume remain unknown (well_area_mm2=None, usable_volume_ul=None).
register_carrier_format(
    CarrierFormat(
        name="stock_bottle",
        well_names=("A1",),
        well_capacity_ul=1000000.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="bottle",
        description="reagent or solvent bottle",
    ),
    family="synthesis",
)

# Generic ANSI/SLAS SBS rack formats (127.76 x 85.48 mm outer footprint, category="rack").
# Registered in SBS_RACK_FORMATS and resolved transparently by carrier_format() so the frozen
# Phase 1 CARRIER_FORMATS / FAMILY_CARRIER_FORMATS key sets in validate_labware remain intact.
for _sbs_rack_spec in (
    CarrierFormat(
        name="sbs_vial_rack_48",
        well_names=_grid_well_names(6, 8),
        well_capacity_ul=2000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="ANSI/SLAS SBS 48-position vial rack (6x8, 127.76x85.48 mm, 2 mL vials)",
        rows=6,
        columns=8,
        footprint="sbs",
    ),
    CarrierFormat(
        name="sbs_tube_rack_24",
        well_names=_grid_well_names(4, 6),
        well_capacity_ul=15000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="ANSI/SLAS SBS 24-position tube rack (4x6, 127.76x85.48 mm, sample tubes)",
        rows=4,
        columns=6,
        footprint="sbs",
    ),
    CarrierFormat(
        name="sbs_pan_tray",
        well_names=_grid_well_names(4, 6),
        well_capacity_ul=1000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="rack",
        description="ANSI/SLAS SBS 24-position thermal pan tray (4x6, 127.76x85.48 mm, DSC/TGA/DVS pans)",
        rows=4,
        columns=6,
        footprint="sbs",
    ),
):
    _SBS_RACK_FORMATS[_sbs_rack_spec.name] = _sbs_rack_spec

SBS_RACK_ACCEPTED_CHILD_FOOTPRINTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "sbs_vial_rack_48": ("vial",),
        "sbs_tube_rack_24": ("tube",),
        "sbs_pan_tray": ("pan",),
    }
)


def require_well_area_mm2(carrier_or_plate, *, operation: str = "area-dependent calculation") -> float:
    """Return a positive finite effective well cross-sectional area (mm^2) or refuse explicitly."""
    area = getattr(carrier_or_plate, "well_area_mm2", None)
    if area is None:
        carrier_id = getattr(carrier_or_plate, "id", repr(carrier_or_plate))
        fmt = getattr(carrier_or_plate, "format", None)
        fmt_note = f" ({fmt})" if fmt else ""
        raise ValueError(
            f"Carrier {carrier_id!r}{fmt_note} has unknown well_area_mm2 (None); "
            f"{operation} requires an explicit per-instance measured positive finite well_area_mm2"
        )
    if isinstance(area, bool) or not isinstance(area, (int, float)) or not (isfinite(area) and area > 0):
        carrier_id = getattr(carrier_or_plate, "id", repr(carrier_or_plate))
        raise ValueError(
            f"Carrier {carrier_id!r} has invalid well_area_mm2={area!r}; "
            f"{operation} requires a positive finite well_area_mm2"
        )
    return float(area)


def liquid_height_mm(carrier_or_plate, well_or_name: "Well | str | None" = None) -> float:
    """Compute nominal liquid column height in mm (column_ul / well_area_mm2), refusing unknown area early."""
    area = require_well_area_mm2(carrier_or_plate, operation="liquid height calculation")
    if isinstance(well_or_name, Well):
        well = well_or_name
    elif isinstance(carrier_or_plate, Carrier):
        well = carrier_or_plate.well if well_or_name is None else carrier_or_plate.get_well(well_or_name)
    else:
        if not isinstance(well_or_name, str):
            raise TypeError("well_or_name must be a Well or well name string")
        wells = getattr(carrier_or_plate, "wells", None)
        if not isinstance(wells, Mapping) or well_or_name not in wells:
            raise KeyError(well_or_name)
        well = wells[well_or_name]
    column_ul = max(0.0, well.volume_ul - getattr(well, "droplet_ul", 0.0))
    return column_ul / area


@dataclass(frozen=True, repr=False)
class Well:
    volume_ul: float
    dye_nmol: float
    inhomogeneity: float = 0.0  # 0 (uniform) to 1
    droplet_ul: float = 0.0  # Liquid outside the light path, at the mean well concentration
    # Non-dye components (sample_state.py): name -> ComponentState. While empty it is left out of the
    # hash, the repr and the pickled state, so dye-only wells behave exactly as before it existed.
    components: sample_state.FrozenMap = field(default=sample_state.EMPTY, hash=False)
    # Continuous vertical profile (liquid_model, opt-in): deviation shape per equal-volume layer from the
    # bottom, local concentration = mean * (1 + inhomogeneity * strata[i]) for every solute. Empty under
    # the binary rule; like components, an empty profile stays out of the hash, the repr and the pickle.
    strata: tuple = field(default=(), hash=False)
    # Physical state (fidelity plan 3.1, sample_state.LIQUID_EXTRAS). Each one at its default ("not tracked")
    # stays out of the hash, the repr and the pickle, like components and strata.
    temperature_c: float | None = field(default=None, hash=False)  # liquid temperature, °C
    bubble_ul: float = field(default=0.0, hash=False)  # trapped gas, not part of volume_ul
    bubble_position: str = field(default="", hash=False)  # "bottom" or "surface" while bubble_ul > 0
    meniscus_mm: float | None = field(default=None, hash=False)  # overrides the plate-format meniscus

    surface_components: sample_state.FrozenMap = field(default=sample_state.EMPTY, hash=False)
    surface_material: str = field(default="standard", hash=False)

    # Equal-area left/right columns of dye, relative to their mean optical depth.
    lateral_contrast: float = field(default=0.0, hash=False)
    # Lineage node of the contents (simulator/lineage.py, evaluator only). Empty unless the task enables lineage;
    # empty, it stays out of the hash, the repr and the pickle, and it never takes part in equality.
    sample_id: str = field(default="", hash=False, compare=False)

    def __post_init__(self):
        if (type(self.lateral_contrast) not in (float, int)
                or not -1 <= self.lateral_contrast <= 1):
            raise ValueError("lateral_contrast must be finite and between -1 and 1")
        if self.surface_material not in sample_types.SURFACES:
            raise ValueError("Unknown well surface material")
        if not isinstance(self.sample_id, str) or (self.sample_id and not lineage.SAMPLE_ID.fullmatch(self.sample_id)):
            raise ValueError("sample_id must be empty or a lineage ID")
        object.__setattr__(self, "surface_components", sample_state.components(self.surface_components))
        for name in ("inhomogeneity", "droplet_ul"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        if self.inhomogeneity > 1:
            raise ValueError("inhomogeneity must be between 0 and 1")
        if self.droplet_ul > self.volume_ul:
            raise ValueError("droplet_ul cannot exceed volume_ul")
        object.__setattr__(self, "components", sample_state.components(self.components))
        if self.strata:
            strata = tuple(float(value) for value in self.strata)
            if not all(isfinite(value) for value in strata):
                raise ValueError("strata must be finite")
            object.__setattr__(self, "strata", strata)
        elif not isinstance(self.strata, tuple):
            object.__setattr__(self, "strata", ())
        sample_state.check_temperature(self.temperature_c)
        sample_state.check_bubble(self.bubble_ul, self.bubble_position)
        if self.meniscus_mm is not None:
            if isinstance(self.meniscus_mm, bool) or not isinstance(self.meniscus_mm, (int, float)) or not (
                    isfinite(self.meniscus_mm) and -10.0 <= self.meniscus_mm <= 10.0):
                raise ValueError("meniscus_mm must be a finite height between -10 and 10 mm")

    def __repr__(self):
        text = (f"{type(self).__qualname__}(volume_ul={self.volume_ul!r}, dye_nmol={self.dye_nmol!r}, "
                f"inhomogeneity={self.inhomogeneity!r}, droplet_ul={self.droplet_ul!r}")
        text += f", components={dict(self.components)!r}" if self.components else ""
        text += f", strata={self.strata!r}" if self.strata else ""
        for name, value in sample_state.liquid_extras(self).items():
            text += f", {name}={value!r}"
        if self.surface_components:
            text += f", surface_components={dict(self.surface_components)!r}"
        if self.surface_material != "standard":
            text += f", surface_material={self.surface_material!r}"
        if self.sample_id:
            text += f", sample_id={self.sample_id!r}"
        return text + ")"

    def __getstate__(self):
        state = dict(self.__dict__)
        if state.get("surface_material") == "standard":
            state.pop("surface_material")
        if not state.get("sample_id"):
            state.pop("sample_id", None)
        for name in ("components", "strata", "surface_components"):
            if not state.get(name):
                state.pop(name, None)
        for name, default in sample_state.LIQUID_EXTRAS:
            if name in state and state[name] == default:
                state.pop(name)
        return state

    # Component API; "dye" reads dye_nmol.
    def amount(self, name):
        return sample_state.amount(self, name)

    def amounts(self):
        return sample_state.amounts(self)

    def concentration(self, name):
        return sample_state.concentration(self, name)

    def property(self, name, prop):
        return sample_state.property_of(self, name, prop)


@dataclass(frozen=True)
class Plate:
    id: str
    format: str
    well_area_mm2: float | None
    well_capacity_ul: float
    extinction_per_mM_cm: dict[str, float]
    wells: dict[str, Well]
    seal: str = "none"
    # "excitation/emission" -> {"brightness_rfu": K}
    fluorescence: dict[str, dict[str, float]] = field(default_factory=dict)
    # Optional registered spectrum of the dye (sample_state.register_spectrum). Empty: the dye uses
    # extinction_per_mM_cm, as before; an empty value stays out of the repr and the pickle.
    dye_spectrum: str = field(default="", repr=False)
    # Optional plate material (PLATE_TYPES): sets the plate background of absorbance and fluorescence reads
    # and the fluorescence signal factor. Empty: no plate model, as before; stays out of the repr and pickle.
    plate_type: str = field(default="", repr=False)
    optical_components: tuple[str, ...] = field(default=(), repr=False)
    # Optional explicit CarrierFormat for non-96-well or explicitly typed construction. InitVar keeps
    # dataclasses.fields(Plate) and dataclasses.asdict(plate) byte-identical for legacy replay.
    carrier_format: InitVar[CarrierFormat | str | None] = None
    # Optional lid state for delid/relid workflows. InitVar keeps fields/asdict/repr/pickle identical
    # when False (the default for all legacy tasks and replays).
    lidded: InitVar[bool] = False

    @property
    def format_spec(self) -> CarrierFormat | None:
        return self.__dict__.get("carrier_format")

    @classmethod
    def from_format(
        cls,
        id: str,
        fmt: str | CarrierFormat,
        *,
        family: str | None = None,
        wells: dict[str, Well] | None = None,
        well_area_mm2: float | None = None,
        well_capacity_ul: float | None = None,
        extinction_per_mM_cm: dict[str, float] | None = None,
        seal: str | None = None,
        fluorescence: dict[str, dict[str, float]] | None = None,
        dye_spectrum: str = "",
        plate_type: str = "",
        optical_components: tuple[str, ...] = (),
        lidded: bool = False,
    ) -> "Plate":
        spec = carrier_format(fmt, family=family)
        return cls(
            id=id,
            format=spec.name,
            well_area_mm2=spec.well_area_mm2 if well_area_mm2 is None else well_area_mm2,
            well_capacity_ul=spec.well_capacity_ul if well_capacity_ul is None else well_capacity_ul,
            extinction_per_mM_cm={} if extinction_per_mM_cm is None else dict(extinction_per_mM_cm),
            wells={} if wells is None else dict(wells),
            seal=spec.default_seal if seal is None else seal,
            fluorescence={} if fluorescence is None else deepcopy(fluorescence),
            dye_spectrum=dye_spectrum,
            plate_type=plate_type,
            optical_components=optical_components,
            carrier_format=spec,
            lidded=lidded,
        )

    def __getstate__(self):
        state = dict(self.__dict__)
        for name in ("dye_spectrum", "plate_type", "optical_components", "carrier_format", "lidded"):
            if not state.get(name):
                state.pop(name, None)
        return state

    def dye_extinction(self, wavelength_nm):
        """Dye extinction (per mM per cm) at a wavelength: the dye spectrum if named, else the plate table."""
        if self.dye_spectrum:
            return sample_state.spectrum(self.dye_spectrum).at(wavelength_nm)
        return self.extinction_per_mM_cm[str(wavelength_nm)]

    def has_dye_optics(self, wavelength_nm):
        if self.dye_spectrum:
            return sample_state.spectrum(self.dye_spectrum).covers(wavelength_nm)
        return str(wavelength_nm) in self.extinction_per_mM_cm

    def __post_init__(self, carrier_format_arg: CarrierFormat | str | None = None, lidded_arg: bool = False):
        if type(lidded_arg) is not bool:
            raise ValueError("lidded must be a bool")
        if lidded_arg:
            object.__setattr__(self, "lidded", True)
        if isinstance(self.optical_components, list):
            object.__setattr__(self, "optical_components", tuple(self.optical_components))
        if not isinstance(self.optical_components, tuple):
            raise ValueError("optical_components must be a sequence of registered component names")
        for name in self.optical_components:
            if not isinstance(name, str) or name not in sample_state.REGISTRY:
                raise ValueError(f"Unknown optical component {name!r}")
        if self.dye_spectrum and self.dye_spectrum not in sample_state.SPECTRA:
            raise ValueError(f"Unknown dye spectrum {self.dye_spectrum!r}; register it with sample_state.register_spectrum")
        if self.seal not in SEALS:
            raise ValueError(f"seal must be one of {SEALS}")
        if self.plate_type and self.plate_type not in PLATE_TYPES:
            raise ValueError(f"plate_type must be one of {PLATE_TYPES}")
        for key, entry in self.fluorescence.items():
            brightness = entry.get("brightness_rfu") if isinstance(entry, dict) else None
            if not isinstance(key, str) or not FLUORESCENCE_KEY.fullmatch(key):
                raise ValueError(f"Fluorescence keys must be 'excitation/emission': {key!r}")
            if isinstance(brightness, bool) or not isinstance(brightness, (int, float)):
                raise ValueError(f"Missing brightness_rfu for fluorescence {key}")
            if not isfinite(brightness) or brightness < 0:
                raise ValueError(f"brightness_rfu must be finite and nonnegative: {key}")

        spec = None
        if carrier_format_arg is not None:
            spec = carrier_format(carrier_format_arg)
            object.__setattr__(self, "carrier_format", spec)
            if self.format != spec.name:
                raise ValueError(f"Plate format {self.format!r} does not match CarrierFormat {spec.name!r}")
            if spec.well_count == 0:
                cap_bad = (
                    isinstance(self.well_capacity_ul, bool)
                    or not isinstance(self.well_capacity_ul, (int, float))
                    or not isfinite(self.well_capacity_ul)
                    or self.well_capacity_ul < 0
                )
                if self.well_area_mm2 is None:
                    area_bad = spec.well_area_mm2 is not None
                else:
                    area_bad = (
                        isinstance(self.well_area_mm2, bool)
                        or not isinstance(self.well_area_mm2, (int, float))
                        or not isfinite(self.well_area_mm2)
                        or self.well_area_mm2 < 0
                    )
                if cap_bad or area_bad:
                    raise ValueError("Well area and capacity must be nonnegative and finite")
                if self.wells:
                    raise ValueError(f"Format {spec.name!r} has no wells")
            else:
                cap_bad = (
                    isinstance(self.well_capacity_ul, bool)
                    or not isinstance(self.well_capacity_ul, (int, float))
                    or not isfinite(self.well_capacity_ul)
                    or self.well_capacity_ul <= 0
                )
                if self.well_area_mm2 is None:
                    area_bad = spec.well_area_mm2 is not None
                else:
                    area_bad = (
                        isinstance(self.well_area_mm2, bool)
                        or not isinstance(self.well_area_mm2, (int, float))
                        or not isfinite(self.well_area_mm2)
                        or self.well_area_mm2 <= 0
                    )
                if cap_bad or area_bad:
                    raise ValueError("Well area and capacity must be positive and finite")
        else:
            if (
                isinstance(self.well_area_mm2, bool)
                or not isinstance(self.well_area_mm2, (int, float))
                or isinstance(self.well_capacity_ul, bool)
                or not isinstance(self.well_capacity_ul, (int, float))
                or not all(isfinite(n) and n > 0 for n in (self.well_area_mm2, self.well_capacity_ul))
            ):
                raise ValueError("Well area and capacity must be positive and finite")

        if any(not isfinite(n) or n < 0 for n in self.extinction_per_mM_cm.values()):
            raise ValueError("Extinction coefficients must be finite and nonnegative")

        allowed_wells = frozenset(spec.well_names) if spec is not None else None
        for name, well in self.wells.items():
            _validate_well_entry(
                name,
                well,
                well_capacity_ul=self.well_capacity_ul,
                allowed_wells=allowed_wells,
            )


class Carrier:
    """Unified physical sample carrier keeping stable Plate identity and S2 DualView boundaries."""

    def __init__(
        self,
        id: str,
        format: str | CarrierFormat,
        plate: Plate,
        label: str = "",
        location: tuple[str, str | None] = ("bench", None),
        public_meta: Mapping | None = None,
        hidden_meta: Mapping | None = None,
    ):
        _check_nonempty_str(id, name="id")
        spec = carrier_format(format)
        if not isinstance(plate, Plate):
            raise TypeError("plate must be a Plate instance")
        if plate.id != id:
            raise ValueError(f"Carrier id {id!r} must match plate.id {plate.id!r}")
        if plate.format != spec.name:
            raise ValueError(f"Plate format {plate.format!r} does not match carrier format {spec.name!r}")
        if plate.format_spec is not None and plate.format_spec != spec:
            raise ValueError(f"Plate format_spec {plate.format_spec.name!r} does not match {spec.name!r}")
        allowed = frozenset(spec.well_names)
        if spec.well_count == 0 and plate.wells:
            raise ValueError(f"Format {spec.name!r} has no wells")
        for well_name, well in plate.wells.items():
            if not isinstance(well, Well):
                raise TypeError(f"Well {well_name!r} must be a Well instance")
            _validate_well_entry(well_name, well, well_capacity_ul=plate.well_capacity_ul, allowed_wells=allowed)
        if not isinstance(label, str):
            raise TypeError("label must be a string")
        checked_location = _check_location(location)
        if public_meta is None:
            copied_public = {}
        elif isinstance(public_meta, Mapping):
            copied_public = _copy_plain_public_value(public_meta, path="public_meta")
        else:
            raise TypeError("public_meta must be a mapping or None")
        if hidden_meta is None:
            copied_hidden = {}
        elif isinstance(hidden_meta, Mapping):
            for key in hidden_meta:
                if not isinstance(key, str):
                    raise ValueError("hidden_meta keys must be strings")
            copied_hidden = deepcopy(dict(hidden_meta))
        else:
            raise TypeError("hidden_meta must be a mapping or None")

        self._id = id
        self._format = spec.name
        self._format_spec = spec
        self._well_set = allowed
        self._plate = plate
        self._label = label
        self._location = checked_location
        self._public_meta = copied_public
        self._hidden_meta = copied_hidden

    @classmethod
    def from_format(
        cls,
        id: str,
        fmt: str | CarrierFormat,
        *,
        family: str | None = None,
        wells: dict[str, Well] | None = None,
        well_area_mm2: float | None = None,
        well_capacity_ul: float | None = None,
        extinction_per_mM_cm: dict[str, float] | None = None,
        seal: str | None = None,
        fluorescence: dict[str, dict[str, float]] | None = None,
        dye_spectrum: str = "",
        plate_type: str = "",
        optical_components: tuple[str, ...] = (),
        label: str = "",
        location: tuple[str, str | None] = ("bench", None),
        public_meta: Mapping | None = None,
        hidden_meta: Mapping | None = None,
    ) -> "Carrier":
        spec = carrier_format(fmt, family=family)
        plate = Plate.from_format(
            id,
            spec,
            wells=wells,
            well_area_mm2=well_area_mm2,
            well_capacity_ul=well_capacity_ul,
            extinction_per_mM_cm=extinction_per_mM_cm,
            seal=seal,
            fluorescence=fluorescence,
            dye_spectrum=dye_spectrum,
            plate_type=plate_type,
            optical_components=optical_components,
        )
        return cls(
            id=id,
            format=spec,
            plate=plate,
            label=label,
            location=location,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    @property
    def id(self) -> str:
        return self._id

    @property
    def format(self) -> str:
        return self._format

    @property
    def format_spec(self) -> CarrierFormat:
        return self._format_spec

    @property
    def footprint(self) -> str:
        return self._format_spec.footprint

    @property
    def plate(self) -> Plate:
        return self._plate

    @property
    def wells(self) -> dict[str, Well]:
        return self._plate.wells

    @property
    def well_names(self) -> tuple[str, ...]:
        return self._format_spec.well_names

    @property
    def well_capacity_ul(self) -> float:
        return self._plate.well_capacity_ul

    @property
    def usable_volume_ul(self) -> float | None:
        return self._format_spec.usable_volume_ul

    @property
    def well_area_mm2(self) -> float | None:
        return self._plate.well_area_mm2

    @property
    def seal(self) -> str:
        return self._plate.seal

    @property
    def sealed(self) -> bool:
        return self._plate.seal != "none"

    @property
    def label(self) -> str:
        return self._label

    @property
    def location(self) -> tuple[str, str | None]:
        return self._location

    def _set_location(self, location: tuple[str, str | None]) -> None:
        """Internal location projection hook for world-level slot management."""
        self._location = _check_location(location)

    @property
    def public_meta(self) -> dict:
        return deepcopy(self._public_meta)

    @property
    def hidden_meta(self) -> dict:
        return deepcopy(self._hidden_meta)

    def get_well(self, name: str) -> Well:
        if not isinstance(name, str) or name not in self._well_set:
            raise ValueError(f"Well {name!r} is not valid for carrier format {self._format!r}")
        return self._plate.wells[name]

    def set_well(self, name: str, well: Well) -> None:
        if not isinstance(name, str) or name not in self._well_set:
            raise ValueError(f"Well {name!r} is not valid for carrier format {self._format!r}")
        if not isinstance(well, Well):
            raise TypeError("well must be a Well instance")
        _validate_well_entry(
            name,
            well,
            well_capacity_ul=self._plate.well_capacity_ul,
            allowed_wells=self._well_set,
        )
        self._plate.wells[name] = well

    @property
    def well(self) -> Well:
        if not self._format_spec.is_single_well:
            raise ValueError(
                f"Carrier {self._id!r} ({self._format}) has {self._format_spec.well_count} wells; "
                "single-well access requires a single-well format"
            )
        return self.get_well(self._format_spec.well_names[0])

    @well.setter
    def well(self, value: Well) -> None:
        if not self._format_spec.is_single_well:
            raise ValueError(
                f"Carrier {self._id!r} ({self._format}) has {self._format_spec.well_count} wells; "
                "single-well access requires a single-well format"
            )
        self.set_well(self._format_spec.well_names[0], value)

    def inspect(self) -> dict:
        """S2-safe public projection. Excludes hidden_meta, true ledger, and internal well state."""
        return {
            "id": self._id,
            "format": self._format,
            "category": self._format_spec.category,
            "label": self._label,
            "location": self._location,
            "sealed": self._plate.seal != "none",
            "well_count": self._format_spec.well_count,
            "well_capacity_ul": self._plate.well_capacity_ul,
            "well_area_mm2": self._plate.well_area_mm2,
            "public_meta": deepcopy(self._public_meta),
        }

    def truth(self) -> dict:
        """Evaluator-only truth projection including real well states, seal state, and hidden_meta."""
        return {
            "id": self._id,
            "format": self._format,
            "category": self._format_spec.category,
            "label": self._label,
            "location": self._location,
            "seal": self._plate.seal,
            "sealed": self._plate.seal != "none",
            "well_count": self._format_spec.well_count,
            "well_capacity_ul": self._plate.well_capacity_ul,
            "well_area_mm2": self._plate.well_area_mm2,
            "plate_type": self._plate.plate_type,
            "wells": dict(self._plate.wells),
            "public_meta": deepcopy(self._public_meta),
            "hidden_meta": deepcopy(self._hidden_meta),
        }

    def __repr__(self) -> str:
        return (
            f"Carrier(id={self._id!r}, format={self._format!r}, "
            f"label={self._label!r}, location={self._location!r})"
        )


_MOUNTED_IN_RACK: "weakref.WeakKeyDictionary[Carrier, tuple[str, str]]" = weakref.WeakKeyDictionary()


class RackCarrier(Carrier):
    """Lightweight ANSI/SLAS SBS rack holding nested child Carriers with slot exclusivity.

    Preserves single-owner Plate identity for both the rack itself and every loaded child
    Carrier, enforces format/footprint compatibility and slot exclusivity, and keeps
    ``inspect()`` strictly S2-clean while reserving well contents and ``hidden_meta`` for
    ``truth()``.
    """

    def __init__(
        self,
        id: str,
        format: str | CarrierFormat,
        plate: Plate,
        label: str = "",
        location: tuple[str, str | None] = ("bench", None),
        public_meta: Mapping | None = None,
        hidden_meta: Mapping | None = None,
        *,
        accepted_child_footprints: tuple[str, ...] | list[str] | None = None,
        accepted_child_formats: tuple[str, ...] | list[str] | None = None,
    ):
        super().__init__(
            id=id,
            format=format,
            plate=plate,
            label=label,
            location=location,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        if self._format_spec.category != "rack":
            raise ValueError(
                f"RackCarrier requires a format with category='rack', got {self._format_spec.category!r}"
            )
        if self._format_spec.footprint != "sbs":
            raise ValueError(
                f"RackCarrier requires an SBS footprint ('sbs'), got {self._format_spec.footprint!r}"
            )
        if accepted_child_footprints is None:
            default_fps = SBS_RACK_ACCEPTED_CHILD_FOOTPRINTS.get(self._format, ())
            if not default_fps and accepted_child_formats is None:
                raise ValueError(
                    f"RackCarrier format {self._format!r} requires accepted_child_footprints or accepted_child_formats"
                )
            norm_fps = tuple(default_fps)
        else:
            if isinstance(accepted_child_footprints, (str, bytes)):
                raise TypeError("accepted_child_footprints must be a sequence of footprint names")
            norm_fps = tuple(dict.fromkeys(accepted_child_footprints))
            for fp in norm_fps:
                if fp not in FOOTPRINTS or fp == "sbs":
                    raise ValueError(f"Invalid child footprint {fp!r}; expected non-sbs entry in {FOOTPRINTS}")
        if accepted_child_formats is None:
            norm_fmts: tuple[str, ...] | None = None
        else:
            if isinstance(accepted_child_formats, (str, bytes)):
                raise TypeError("accepted_child_formats must be a sequence of format names")
            norm_fmts = tuple(dict.fromkeys(_check_nonempty_str(f, name="accepted_child_format") for f in accepted_child_formats))
            if not norm_fmts:
                raise ValueError("accepted_child_formats must be non-empty when provided")

        self._accepted_child_footprints: tuple[str, ...] = norm_fps
        self._accepted_child_formats: tuple[str, ...] | None = norm_fmts
        self._rack_slots: dict[str, Carrier | None] = {slot: None for slot in self._format_spec.well_names}
        self._child_slot_by_id: dict[str, str] = {}

    @classmethod
    def from_format(
        cls,
        id: str,
        fmt: str | CarrierFormat,
        *,
        family: str | None = None,
        wells: dict[str, Well] | None = None,
        well_area_mm2: float | None = None,
        well_capacity_ul: float | None = None,
        extinction_per_mM_cm: dict[str, float] | None = None,
        seal: str | None = None,
        fluorescence: dict[str, dict[str, float]] | None = None,
        dye_spectrum: str = "",
        plate_type: str = "",
        optical_components: tuple[str, ...] = (),
        label: str = "",
        location: tuple[str, str | None] = ("bench", None),
        public_meta: Mapping | None = None,
        hidden_meta: Mapping | None = None,
        accepted_child_footprints: tuple[str, ...] | list[str] | None = None,
        accepted_child_formats: tuple[str, ...] | list[str] | None = None,
    ) -> "RackCarrier":
        spec = carrier_format(fmt, family=family)
        plate = Plate.from_format(
            id,
            spec,
            wells=wells,
            well_area_mm2=well_area_mm2,
            well_capacity_ul=well_capacity_ul,
            extinction_per_mM_cm=extinction_per_mM_cm,
            seal=seal,
            fluorescence=fluorescence,
            dye_spectrum=dye_spectrum,
            plate_type=plate_type,
            optical_components=optical_components,
        )
        return cls(
            id=id,
            format=spec,
            plate=plate,
            label=label,
            location=location,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
            accepted_child_footprints=accepted_child_footprints,
            accepted_child_formats=accepted_child_formats,
        )

    @property
    def rack_slot_names(self) -> tuple[str, ...]:
        return self._format_spec.well_names

    @property
    def accepted_child_footprints(self) -> tuple[str, ...]:
        return self._accepted_child_footprints

    @property
    def accepted_child_formats(self) -> tuple[str, ...] | None:
        return self._accepted_child_formats

    def child_at(self, slot: str) -> Carrier | None:
        if not isinstance(slot, str) or slot not in self._rack_slots:
            raise ValueError(f"Slot {slot!r} does not exist on rack {self._id!r} ({self._format})")
        return self._rack_slots[slot]

    def slot_of(self, carrier_id: str) -> str | None:
        return self._child_slot_by_id.get(carrier_id)

    def loaded_carriers(self) -> Mapping[str, Carrier]:
        return MappingProxyType({s: c for s, c in self._rack_slots.items() if c is not None})

    def accepts_child(self, child: Carrier) -> bool:
        if not isinstance(child, Carrier) or isinstance(child, RackCarrier) or child is self:
            return False
        if self._accepted_child_formats is not None:
            return child.format in self._accepted_child_formats
        return child.footprint in self._accepted_child_footprints

    def load_into_rack(self, slot: str, child: Carrier) -> Carrier:
        """Load a compatible child Carrier into an empty rack slot, preserving single Plate identity."""
        if not isinstance(child, Carrier):
            raise TypeError("child must be a labware.Carrier instance")
        if isinstance(child, RackCarrier) or child is self:
            raise ValueError("Cannot nest a RackCarrier inside another RackCarrier")
        if not isinstance(slot, str) or slot not in self._rack_slots:
            raise ValueError(f"Unknown rack slot {slot!r} on rack {self._id!r} ({self._format})")
        if not self.accepts_child(child):
            expected = (
                f"formats {self._accepted_child_formats}"
                if self._accepted_child_formats is not None
                else f"footprints {self._accepted_child_footprints}"
            )
            raise ValueError(
                f"Carrier {child.id!r} (format={child.format!r}, footprint={child.footprint!r}) "
                f"is incompatible with rack {self._id!r} ({self._format}, accepts {expected})"
            )
        existing = self._rack_slots[slot]
        if existing is not None:
            raise ValueError(f"Rack slot {slot!r} on {self._id!r} is already occupied by {existing.id!r}")
        if child.id in self._child_slot_by_id:
            prev_slot = self._child_slot_by_id[child.id]
            raise ValueError(f"Carrier {child.id!r} is already loaded in rack {self._id!r} at slot {prev_slot!r}")
        mounted = _MOUNTED_IN_RACK.get(child)
        if mounted is not None:
            raise ValueError(
                f"Carrier {child.id!r} is already mounted in rack {mounted[0]!r} at slot {mounted[1]!r}"
            )
        if child.location != ("bench", None):
            raise ValueError(
                f"Carrier {child.id!r} cannot be loaded into rack {self._id!r} while seated at "
                f"location {child.location!r}; expected free carrier at ('bench', None)"
            )

        self._rack_slots[slot] = child
        self._child_slot_by_id[child.id] = slot
        _MOUNTED_IN_RACK[child] = (self._id, slot)
        child._set_location((self._id, slot))
        return child

    def unload_from_rack(
        self,
        slot: str,
        *,
        destination: tuple[str, str | None] = ("bench", None),
    ) -> Carrier:
        """Unload and return the child Carrier from a rack slot, preserving single Plate identity."""
        if not isinstance(slot, str) or slot not in self._rack_slots:
            raise ValueError(f"Unknown rack slot {slot!r} on rack {self._id!r} ({self._format})")
        child = self._rack_slots[slot]
        if child is None:
            raise ValueError(f"Rack slot {slot!r} on {self._id!r} is empty")
        checked_dst = _check_location(destination)
        self._rack_slots[slot] = None
        self._child_slot_by_id.pop(child.id, None)
        _MOUNTED_IN_RACK.pop(child, None)
        child._set_location(checked_dst)
        return child

    def inspect(self) -> dict:
        """S2-safe public projection: base Carrier fields plus sanitized child public views."""
        view = super().inspect()
        view["rack_slots"] = {
            slot: (child.inspect() if child is not None else None)
            for slot, child in self._rack_slots.items()
        }
        view["occupied_slots"] = len(self._child_slot_by_id)
        view["accepted_child_footprints"] = list(self._accepted_child_footprints)
        return view

    def truth(self) -> dict:
        """Evaluator-only truth projection including nested child Carrier truths (wells + hidden_meta)."""
        view = super().truth()
        view["rack_slots"] = {
            slot: (child.truth() if child is not None else None)
            for slot, child in self._rack_slots.items()
        }
        view["occupied_slots"] = len(self._child_slot_by_id)
        view["accepted_child_footprints"] = list(self._accepted_child_footprints)
        return view


def load_into_rack(rack: RackCarrier, slot: str, child: Carrier) -> Carrier:
    """Module-level convenience wrapper for ``RackCarrier.load_into_rack``."""
    if not isinstance(rack, RackCarrier):
        raise TypeError("rack must be a labware.RackCarrier instance")
    return rack.load_into_rack(slot, child)


def unload_from_rack(
    rack: RackCarrier,
    slot: str,
    *,
    destination: tuple[str, str | None] = ("bench", None),
) -> Carrier:
    """Module-level convenience wrapper for ``RackCarrier.unload_from_rack``."""
    if not isinstance(rack, RackCarrier):
        raise TypeError("rack must be a labware.RackCarrier instance")
    return rack.unload_from_rack(slot, destination=destination)


def _alias_getattr(name):
    if name.startswith("__") and name.endswith("__"):
        raise AttributeError(f"module 'absorbance_reader' has no attribute {name!r}")
    module = importlib.import_module("labdojo.simulator.absorbance_reader")
    return getattr(module, name)


def _ensure_legacy_alias():
    # These names are embedded in stored pickles. Keep those records readable and
    # retain their byte representation even though Well and Plate moved to labware.
    Well.__module__ = Plate.__module__ = "absorbance_reader"
    if "absorbance_reader" not in sys.modules:
        alias = ModuleType("absorbance_reader")
        alias.__file__ = __file__
        alias._labdojo_labware_alias = True
        alias.WELL_ID = WELL_ID
        alias.FLUORESCENCE_KEY = FLUORESCENCE_KEY
        alias.SEALS = SEALS
        alias.PLATE_TYPES = PLATE_TYPES
        alias.OPAQUE_PLATES = OPAQUE_PLATES
        alias.Well = Well
        alias.Plate = Plate
        alias.__getattr__ = _alias_getattr
        sys.modules["absorbance_reader"] = alias


if __name__ != "__main__":
    _ensure_legacy_alias()
