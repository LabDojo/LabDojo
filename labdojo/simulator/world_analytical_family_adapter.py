"""Phase 3C unified ``LabWorld`` adapter family for all 12 Analytical and Analytical Extra instruments.

Covers the 6 batch-1 analytical instruments and 6 batch-5a analytical extra instruments:
  - ``agilent_hplc1260`` (Agilent 1260 Infinity III LC, 132 tray slots, ``vial_2ml``)
  - ``agilent_1290infinity`` (Agilent 1290 Infinity II GPC/SEC, 108 tray slots, ``vial_2ml``)
  - ``agilent_1260sfc`` (Agilent 1260 Infinity III SFC, 432 tray slots, ``vial_2ml``)
  - ``agilent_gc8890b`` (Agilent 8890B GC, transfer-line inlet coupled with ``agilent_hs8697``)
  - ``agilent_hs8697`` (Agilent 8697 Headspace Sampler, 48 tray slots, ``headspace_vial_10ml/20ml/22ml``)
  - ``sciex_pa800`` (SCIEX PA 800 Plus CE-SDS, 168 sample/buffer slots, ``universal_vial``)
  - ``thermo_dionexintegrion`` (Thermo Dionex Integrion HPIC, 120 tray slots, ``vial_1_5ml``)
  - ``thermo_orbitrapexploris`` (Thermo Orbitrap Exploris LC-MS, 216 tray slots, ``vial_12mm``)
  - ``elementar_varioel`` (Elementar vario EL cube CHNS, 80 carousel slots, ``tin_capsule``)
  - ``shimadzu_icpms2030`` (Shimadzu ICPMS-2030, 240 tray slots, ``tube_15ml``)
  - ``shimadzu_tocl`` (Shimadzu TOC-L CSH, 68 tray slots, ``vial_24ml``)
  - ``biotage_extrahera`` (Biotage Extrahera SPE, 389 sample/collection/solvent slots)

Design guarantees:
1. Single ownership on ``LabWorld``: every vial, tube, capsule, and solvent bottle is a
   single-well ``Carrier`` owned by ``LabWorld`` and tracked on ``world.clock`` and the
   single global ``world.lineage``. Live carrier-backed proxies bind directly to each
   ``Carrier.plate.wells["A1"]`` without duplicating sample ledgers or modifying
   ``analytical_station.py`` or ``labware.py``.
2. Compatibility with existing custody adapters: preserves slot naming, accepted formats,
   and custody guard semantics from ``world_hplc1260_adapter.py`` and
   ``world_hs8697_empty_adapter.py``, and coexists with them on the same ``LabWorld``.
3. Retained vial round-trip transfer: lifts the legacy ``host_aliquot`` restriction that
   forbade analytical stations as senders and workcells as receivers. Any retained
   analytical single-well ``Carrier`` can transfer or aliquot remaining sample back to
   Workcell, Biophysics, Physchem, or another Analytical carrier via ``LabWorld`` atomic
   transactions with one ``LineageLog`` (zero ``external`` edges), 4D conservation, and
   strict S2 isolation.
4. Strict S2 DualView and S18 event-driven scheduling: ``inspect()`` never leaks hidden
   well contents, actual volumes, ledgers, drift, or fault schedules; jobs run via
   ``LabWorld.admit_job`` on ``WorldDeadlineScheduler``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
import tomllib
from types import MappingProxyType
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import analytical_extra_devices as aed
from labdojo.simulator import analytical_station as ast
from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_state as ss
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
    check_station_load_guard,
    check_station_unload_guard,
)
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, CarrierFormat
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
    is_valid_device_state,
)
from labdojo.simulator.world_deadlines import (
    DeadlineJob,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_hplc1260_adapter import (
    HPLC1260_ACCEPTED_FORMATS,
    HPLC1260_ASSET_ID,
    HPLC1260_SLOT_IDS,
    WorldHPLC1260Adapter,
)
from labdojo.simulator.world_hs8697_empty_adapter import (
    HS8697_ACCEPTED_FORMATS,
    HS8697_ASSET_ID,
    HS8697_SLOT_IDS,
    WorldHS8697EmptyAdapter,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt
from labdojo.simulator.world_transactions import TransactionReceipt


ANALYTICAL_BATCH1_ASSETS: tuple[str, ...] = (
    "agilent_hplc1260",
    "agilent_1290infinity",
    "thermo_orbitrapexploris",
    "sciex_pa800",
    "agilent_gc8890b",
    "agilent_hs8697",
)

ANALYTICAL_EXTRA_ASSETS: tuple[str, ...] = (
    "thermo_dionexintegrion",
    "agilent_1260sfc",
    "shimadzu_icpms2030",
    "elementar_varioel",
    "shimadzu_tocl",
    "biotage_extrahera",
)

ANALYTICAL_FAMILY_ASSETS: tuple[str, ...] = (
    "agilent_hplc1260",
    "agilent_1290infinity",
    "agilent_1260sfc",
    "agilent_gc8890b",
    "agilent_hs8697",
    "sciex_pa800",
    "thermo_dionexintegrion",
    "thermo_orbitrapexploris",
    "elementar_varioel",
    "shimadzu_icpms2030",
    "shimadzu_tocl",
    "biotage_extrahera",
)

RETAINED_VIAL_TARGET_FAMILIES: tuple[str, ...] = (
    "workcell",
    "biophysics",
    "physchem",
    "analytical",
)

# Module-local single-well CarrierFormat definitions for analytical formats not yet
# registered in labware.CARRIER_FORMATS (keeps labware.py untouched for S5 locks).
_EXTRA_ANALYTICAL_FORMATS: dict[str, CarrierFormat] = {
    "vial_12mm": CarrierFormat(
        name="vial_12mm",
        well_names=("A1",),
        well_capacity_ul=2000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="vial",
        description="12 mm autosampler vial for Thermo Orbitrap Exploris / Vanquish LC-MS (single-well)",
    ),
    "universal_vial": CarrierFormat(
        name="universal_vial",
        well_names=("A1",),
        well_capacity_ul=2000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="vial",
        description="SCIEX PA 800 Plus universal sample/buffer vial (single-well)",
    ),
    "vial_1_5ml": CarrierFormat(
        name="vial_1_5ml",
        well_names=("A1",),
        well_capacity_ul=1500.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="vial",
        description="1.5 mL Dionex Integrion IC autosampler vial (single-well)",
    ),
    "tube_15ml": CarrierFormat(
        name="tube_15ml",
        well_names=("A1",),
        well_capacity_ul=15000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="tube",
        description="15 mL Shimadzu ICPMS-2030 autosampler sample tube (single-well)",
    ),
    "tin_capsule": CarrierFormat(
        name="tin_capsule",
        well_names=("A1",),
        well_capacity_ul=50.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="capsule",
        description="Elementar vario EL cube tin combustion capsule for weighed solid samples (single-well)",
    ),
    "vial_24ml": CarrierFormat(
        name="vial_24ml",
        well_names=("A1",),
        well_capacity_ul=24000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="vial",
        description="24 mL Shimadzu TOC-L CSH autosampler vial (single-well)",
    ),
    "tube_12x75": CarrierFormat(
        name="tube_12x75",
        well_names=("A1",),
        well_capacity_ul=5000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="tube",
        description="12 x 75 mm Biotage Extrahera single-well sample or collection tube",
    ),
    "solvent_bottle": CarrierFormat(
        name="solvent_bottle",
        well_names=("A1",),
        well_capacity_ul=250000.0,
        well_area_mm2=None,
        default_seal="none",
        headspace_ml=0.0,
        category="bottle",
        description="Biotage Extrahera solvent reservoir bottle (single-well)",
    ),
    "headspace_transfer_line": CarrierFormat(
        name="headspace_transfer_line",
        well_names=(),
        well_capacity_ul=0.0,
        well_area_mm2=None,
        default_seal="sealed",
        headspace_ml=0.0,
        category="transfer_line",
        description="Agilent 8890B GC heated headspace transfer-line inlet port",
    ),
}

ANALYTICAL_CARRIER_FORMATS: Mapping[str, CarrierFormat] = MappingProxyType(
    {
        "vial_2ml": CARRIER_FORMATS["vial_2ml"],
        "headspace_vial_10ml": CARRIER_FORMATS["headspace_vial_10ml"],
        "headspace_vial_20ml": CARRIER_FORMATS["headspace_vial_20ml"],
        "headspace_vial_22ml": CARRIER_FORMATS["headspace_vial_22ml"],
        **_EXTRA_ANALYTICAL_FORMATS,
    }
)

ANALYTICAL_ASSET_FORMATS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "agilent_hplc1260": HPLC1260_ACCEPTED_FORMATS,
        "agilent_1290infinity": ("vial_2ml",),
        "agilent_1260sfc": ("vial_2ml",),
        "agilent_gc8890b": ("headspace_transfer_line",),
        "agilent_hs8697": HS8697_ACCEPTED_FORMATS,
        "sciex_pa800": ("universal_vial",),
        "thermo_dionexintegrion": ("vial_1_5ml",),
        "thermo_orbitrapexploris": ("vial_12mm", "vial_2ml"),
        "elementar_varioel": ("tin_capsule",),
        "shimadzu_icpms2030": ("tube_15ml",),
        "shimadzu_tocl": ("vial_24ml",),
        "biotage_extrahera": ("tube_12x75", "vial_2ml", "solvent_bottle"),
    }
)

ANALYTICAL_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The analytical instrument slot already holds a carrier; unload it first.",
    "CarrierMissing": "The analytical instrument slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not a declared position on this analytical instrument.",
    "WrongFormat": "The carrier format is not accepted by this analytical instrument slot.",
    "DeviceBusy": "The analytical instrument is running and locks carrier handling and method edits.",
    "DeviceFaulted": "The analytical instrument is faulted and must be recovered before starting a new job.",
    "NoActiveJob": "The analytical instrument has no active job to cancel.",
    "NotFaulted": "The analytical instrument is not faulted.",
    "InvalidParameter": "An argument or method setting is outside the instrument specification.",
    "CommandRejected": "The analytical operation is not permitted in the current state.",
}


class AnalyticalFamilyAdapterError(DeviceFault):
    """Declared Phase 3C analytical adapter refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        resolved = error_id if error_id in ANALYTICAL_DECLARED_ERRORS else "CommandRejected"
        super().__init__(resolved, message, fix or ANALYTICAL_DECLARED_ERRORS[resolved])


def analytical_carrier_format(format_name: str) -> CarrierFormat:
    """Resolve an analytical single-well ``CarrierFormat`` by name."""
    name = _check_nonempty_str(format_name, name="format_name")
    if name in ANALYTICAL_CARRIER_FORMATS:
        return ANALYTICAL_CARRIER_FORMATS[name]
    if name in CARRIER_FORMATS:
        return CARRIER_FORMATS[name]
    raise ValueError(f"Unknown analytical carrier format {name!r}")


def load_analytical_asset_entry(asset_id: str) -> dict[str, Any]:
    """Load an analytical asset entry from ``analytical_assets.toml`` or ``analytical_extra_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    if key not in ANALYTICAL_FAMILY_ASSETS:
        raise ValueError(
            f"Unknown Phase 3C analytical asset {key!r}; expected one of {', '.join(ANALYTICAL_FAMILY_ASSETS)}"
        )
    catalog_file = "analytical_assets.toml" if key in ANALYTICAL_BATCH1_ASSETS else "analytical_extra_assets.toml"
    with (ROOT / catalog_file).open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Asset {key!r} missing from {catalog_file}")
    return deepcopy(instruments[key])


def make_analytical_carrier(
    carrier_id: str,
    format_name: str,
    *,
    volume_ul: float = 0.0,
    components: Mapping[str, Any] | None = None,
    dye_nmol: float = 0.0,
    label: str = "",
    seal: str | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Construct a single-well analytical ``Carrier`` (liquid vial/tube or solid tin capsule)."""
    cid = _check_nonempty_str(carrier_id, name="carrier_id")
    fmt = analytical_carrier_format(format_name)
    if not fmt.is_single_well:
        raise ValueError(f"Phase 3C analytical carriers must be single-well, got {fmt.name!r}")
    if isinstance(volume_ul, bool) or not isinstance(volume_ul, (int, float)) or not isfinite(volume_ul) or volume_ul < 0.0:
        raise ValueError(f"volume_ul must be a finite nonnegative number, got {volume_ul!r}")
    if volume_ul > fmt.well_capacity_ul + 1e-9:
        raise ValueError(f"volume_ul={volume_ul} exceeds {fmt.name} capacity {fmt.well_capacity_ul} uL")
    if isinstance(dye_nmol, bool) or not isinstance(dye_nmol, (int, float)) or not isfinite(dye_nmol) or dye_nmol < 0.0:
        raise ValueError(f"dye_nmol must be a finite nonnegative number, got {dye_nmol!r}")

    comp_map = ss.components(dict(components)) if components else ss.EMPTY
    meta_pub = dict(public_meta) if public_meta is not None else {}
    if fmt.name == "tin_capsule":
        for comp_name in comp_map:
            if ss.component_type(comp_name).unit != "mg":
                raise ValueError(f"tin_capsule accepts only solid components in mg, got {comp_name!r}")
        if volume_ul != 0.0:
            raise ValueError("tin_capsule holds dry weighed solids (volume_ul must be 0.0)")
        meta_pub.setdefault("weighed_mg", round(sum(item.amount for item in comp_map.values()), 3))

    carrier = Carrier.from_format(
        cid,
        fmt,
        seal=seal,
        label=label,
        public_meta=meta_pub or None,
        hidden_meta=hidden_meta,
    )
    if volume_ul > 0.0 or dye_nmol > 0.0 or comp_map:
        carrier.plate.wells["A1"] = Well(float(volume_ul), float(dye_nmol), components=comp_map)
    return carrier


# ------------------------------------------------------------------ live carrier-backed Vial / Capsule proxies


class _CarrierBackedVial(ad.Vial):
    """Live proxy around a ``LabWorld`` single-well ``Carrier`` with zero duplicated sample state."""

    def __init__(self, world: LabWorld, carrier_id: str) -> None:
        self._world = world
        self._carrier_id = carrier_id
        carrier = world.get_carrier(carrier_id)
        self.id = carrier.id
        self.capacity_ul = float(carrier.format_spec.well_capacity_ul)
        self.location: tuple[str, str | None] = carrier.location

    @property
    def well(self) -> Well:
        carrier = self._world.get_carrier(self._carrier_id)
        return carrier.plate.wells.get("A1", Well(0.0, 0.0))

    @well.setter
    def well(self, value: Well) -> None:
        carrier = self._world.get_carrier(self._carrier_id)
        plate = carrier.plate
        if plate.id in self._world.clock.tracked():
            with self._world.clock.settled(plate, ("A1",)):
                plate.wells["A1"] = value
        else:
            plate.wells["A1"] = value


class _CarrierBackedCapsule(aed.Capsule):
    """Live proxy around a ``LabWorld`` single-well ``tin_capsule`` ``Carrier``."""

    def __init__(self, world: LabWorld, carrier_id: str) -> None:
        self._world = world
        self._carrier_id = carrier_id
        carrier = world.get_carrier(carrier_id)
        self.id = carrier.id
        self.capacity_ul = float(carrier.format_spec.well_capacity_ul)
        w = carrier.plate.wells.get("A1", Well(0.0, 0.0))
        weighed = carrier.public_meta.get("weighed_mg")
        if weighed is None:
            weighed = round(sum(item.amount for item in w.components.values()), 3)
        self.weighed_mg = float(weighed)
        self.location: tuple[str, str | None] = carrier.location

    @property
    def well(self) -> Well:
        carrier = self._world.get_carrier(self._carrier_id)
        return carrier.plate.wells.get("A1", Well(0.0, 0.0))

    @well.setter
    def well(self, value: Well) -> None:
        carrier = self._world.get_carrier(self._carrier_id)
        plate = carrier.plate
        if plate.id in self._world.clock.tracked():
            with self._world.clock.settled(plate, ("A1",)):
                plate.wells["A1"] = value
        else:
            plate.wells["A1"] = value


# ------------------------------------------------------------------ slot & capability builders


def _ordered_slot_ids_for_asset(asset_id: str, inner_device: Any) -> tuple[str, ...]:
    if asset_id == HPLC1260_ASSET_ID:
        return HPLC1260_SLOT_IDS
    if asset_id == HS8697_ASSET_ID:
        return HS8697_SLOT_IDS
    if asset_id == "agilent_gc8890b":
        return ("inlet",)
    return tuple(inner_device.positions.keys())


ANALYTICAL_SBS_PLATE_FORMATS: tuple[str, ...] = ("microplate_96", "microplate_384")
ANALYTICAL_SBS_OPTIN_ASSETS: frozenset[str] = frozenset(
    (
        "agilent_hplc1260",
        "agilent_1290infinity",
        "thermo_orbitrapexploris",
    )
)


def _slot_accepted_formats(
    asset_id: str,
    slot_id: str,
    *,
    allow_sbs_plates: bool = False,
) -> tuple[str, ...]:
    if asset_id == "biotage_extrahera":
        if slot_id.startswith("S"):
            return ("solvent_bottle",)
        return ("tube_12x75", "vial_2ml")
    base = ANALYTICAL_ASSET_FORMATS[asset_id]
    if allow_sbs_plates and asset_id in ANALYTICAL_SBS_OPTIN_ASSETS:
        return tuple(dict.fromkeys((*base, *ANALYTICAL_SBS_PLATE_FORMATS)))
    return base


# ------------------------------------------------------------------ retained vial round-trip helpers


def _assert_carrier_not_locked_by_running_device(world: LabWorld, carrier_id: str) -> None:
    loc = world.carrier_location(carrier_id)
    host_id = loc[0]
    if world.has_device(host_id):
        dev = world.get_device(host_id)
        if getattr(dev, "state", "idle") == "running":
            raise AnalyticalFamilyAdapterError(
                "DeviceBusy",
                f"Carrier {carrier_id!r} is seated on running device {host_id!r}",
                "wait for or cancel the active analytical job before transferring retained sample",
            )


def _validate_target_family(target_family: str | None) -> str | None:
    if target_family is None:
        return None
    fam = _check_nonempty_str(target_family, name="target_family")
    if fam not in RETAINED_VIAL_TARGET_FAMILIES:
        raise AnalyticalFamilyAdapterError(
            "InvalidParameter",
            f"Unsupported retained_vial target_family {fam!r}; expected one of {', '.join(RETAINED_VIAL_TARGET_FAMILIES)}",
            f"use one of {', '.join(RETAINED_VIAL_TARGET_FAMILIES)}",
        )
    return fam


def return_retained_vial(
    world: LabWorld,
    source_carrier_id: str,
    dst_carrier_id: str,
    dst_well: str,
    volume_ul: float,
    *,
    target_family: str | None = None,
    instrument: str = "pipette",
    duration_s: float = 0.0,
    label: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> TransactionReceipt:
    """Transfer retained sample from an analytical single-well ``Carrier`` back to any target station carrier.

    Explicitly lifts legacy ``host_aliquot`` restrictions (allowing analytical senders
    and workcell/biophysics/physchem/analytical receivers) while keeping one ``LineageLog``
    (zero ``external`` edges), 4D conservation, and S2 public receipt isolation.
    """
    if not isinstance(world, LabWorld):
        raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
    src_id = _check_nonempty_str(source_carrier_id, name="source_carrier_id")
    dst_id = _check_nonempty_str(dst_carrier_id, name="dst_carrier_id")
    well_id = _check_nonempty_str(dst_well, name="dst_well")
    fam = _validate_target_family(target_family)

    if not world.has_carrier(src_id):
        raise AnalyticalFamilyAdapterError(
            "CarrierMissing",
            f"Retained analytical carrier {src_id!r} is not registered in world {world.world_id!r}",
            "register or load the analytical carrier before returning retained sample",
        )
    src_carrier = world.get_carrier(src_id)
    if not src_carrier.format_spec.is_single_well or src_carrier.format_spec.single_well_name is None:
        raise AnalyticalFamilyAdapterError(
            "WrongFormat",
            f"Source carrier {src_id!r} ({src_carrier.format}) is not a single-well analytical vial",
            "pass a single-well analytical carrier ID",
        )
    _assert_carrier_not_locked_by_running_device(world, src_id)
    if world.has_carrier(dst_id):
        _assert_carrier_not_locked_by_running_device(world, dst_id)

    tx_params = dict(params) if params is not None else {}
    tx_params.setdefault("origin_role", "retained_vial")
    if fam is not None:
        tx_params.setdefault("target_family", fam)

    return world.transfer_liquid(
        src_id,
        src_carrier.format_spec.single_well_name,
        dst_id,
        well_id,
        volume_ul,
        instrument=instrument,
        duration_s=duration_s,
        label=label,
        params=tx_params,
    )


def aliquot_retained_vial(
    world: LabWorld,
    source_carrier_id: str,
    volume_ul: float,
    target_format: str | CarrierFormat,
    target_slot: SlotKey | str,
    target_slot_id: str | None = None,
    *,
    target_id: str | None = None,
    target_well: str | None = None,
    target_family: str | None = None,
    label: str = "",
    seal: str | None = None,
    instrument: str = "pipette",
    duration_s: float = 0.0,
    params: Mapping[str, Any] | None = None,
) -> TransactionReceipt:
    """Create a destination ``Carrier`` at ``target_slot`` and atomically aliquot from a retained analytical vial."""
    if not isinstance(world, LabWorld):
        raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
    src_id = _check_nonempty_str(source_carrier_id, name="source_carrier_id")
    fam = _validate_target_family(target_family)

    if not world.has_carrier(src_id):
        raise AnalyticalFamilyAdapterError(
            "CarrierMissing",
            f"Retained analytical carrier {src_id!r} is not registered in world {world.world_id!r}",
            "register or load the analytical carrier before aliquoting retained sample",
        )
    src_carrier = world.get_carrier(src_id)
    if not src_carrier.format_spec.is_single_well or src_carrier.format_spec.single_well_name is None:
        raise AnalyticalFamilyAdapterError(
            "WrongFormat",
            f"Source carrier {src_id!r} ({src_carrier.format}) is not a single-well analytical vial",
            "pass a single-well analytical carrier ID",
        )
    _assert_carrier_not_locked_by_running_device(world, src_id)

    resolved_format: str | CarrierFormat = (
        analytical_carrier_format(target_format)
        if isinstance(target_format, str) and target_format in ANALYTICAL_CARRIER_FORMATS
        else target_format
    )
    tx_params = dict(params) if params is not None else {}
    tx_params.setdefault("origin_role", "retained_vial")
    if fam is not None:
        tx_params.setdefault("target_family", fam)

    return world.aliquot(
        src_id,
        src_carrier.format_spec.single_well_name,
        volume_ul,
        resolved_format,
        target_slot,
        target_slot_id,
        target_id=target_id,
        target_well=target_well,
        label=label,
        seal=seal,
        instrument=instrument,
        duration_s=duration_s,
        params=tx_params,
    )


# ------------------------------------------------------------------ main Phase 3C adapter


@dataclass
class _ActiveAnalyticalJob:
    world_job_id: str
    inner_job_id: str
    command: str
    started_s: float
    deadline_s: float
    deadline_us: int


class WorldAnalyticalDeviceAdapter:
    """Unified ``LabWorld`` full-behavior adapter for any of the 12 Phase 3C analytical assets.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, and ``EventDrivenDevice``.
    Delegates physical instrument simulation to ``AnalyticalExtraStation``'s instrument
    classes while keeping all ``Carrier``/``Plate`` objects, unified clock time,
    ``WorldDeadlineScheduler`` deadlines, and ``world.lineage`` strictly owned by ``LabWorld``.
    """

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float | None = None,
        faults: Mapping[int, str] | None = None,
        official_ops: bool = False,
        allow_sbs_plates: bool = False,
        gc_adapter: "WorldAnalyticalDeviceAdapter | None" = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if self._asset_id not in ANALYTICAL_FAMILY_ASSETS:
            raise ValueError(
                f"Unknown Phase 3C analytical asset {self._asset_id!r}; expected one of {', '.join(ANALYTICAL_FAMILY_ASSETS)}"
            )
        if not isinstance(allow_sbs_plates, bool):
            raise TypeError("allow_sbs_plates must be a bool")
        if allow_sbs_plates and self._asset_id not in ANALYTICAL_SBS_OPTIN_ASSETS:
            raise ValueError(
                f"allow_sbs_plates=True is only supported for {sorted(ANALYTICAL_SBS_OPTIN_ASSETS)}, "
                f"got {self._asset_id!r}"
            )
        self._allow_sbs_plates: bool = allow_sbs_plates
        self._device_id = _check_nonempty_str(device_id or self._asset_id, name="device_id")
        self._asset_meta = load_analytical_asset_entry(self._asset_id)
        view_meta = self._asset_meta.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", ""))
        self._label: str = str(self._asset_meta.get("label", self._asset_id))
        self._official_ops = bool(official_ops)
        self._conditions = conditions

        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # Construct a single-asset AnalyticalExtraStation strictly as the physics engine
        # for this instrument (never holding independent vials or a second clock).
        station_faults = {self._asset_id: dict(faults)} if faults else None
        self._engine = aed.AnalyticalExtraStation(
            seed=seed,
            assets=(self._asset_id,),
            ambient_c=ambient_c,
            faults=station_faults,
            official_ops=self._official_ops,
        )
        self._inner = self._engine.devices[self._asset_id]
        self._inner.id = self._device_id
        self._gc_adapter: WorldAnalyticalDeviceAdapter | None = None

        self._slot_ids: tuple[str, ...] = _ordered_slot_ids_for_asset(self._asset_id, self._inner)
        base_formats = ANALYTICAL_ASSET_FORMATS[self._asset_id]
        self._accepted_formats: tuple[str, ...] = (
            tuple(dict.fromkeys((*base_formats, *ANALYTICAL_SBS_PLATE_FORMATS)))
            if self._allow_sbs_plates
            else base_formats
        )
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=_slot_accepted_formats(
                    self._asset_id,
                    slot_id,
                    allow_sbs_plates=self._allow_sbs_plates,
                ),
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"{self._label} slot {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._positions_view: Mapping[str, str | None] = MappingProxyType(self._positions)

        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._active_job: _ActiveAnalyticalJob | None = None
        self._job_counter: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._truth_jobs: dict[str, dict[str, Any]] = {}

        if gc_adapter is not None:
            self.couple_gc(gc_adapter)
        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        asset_id: str,
        device_id: str | None = None,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldAnalyticalDeviceAdapter":
        return cls(asset_id, device_id=device_id, world=world, conditions=conditions, **kwargs)

    @classmethod
    def from_empty_hplc1260(
        cls,
        empty_adapter: WorldHPLC1260Adapter,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float | None = None,
        faults: Mapping[int, str] | None = None,
        official_ops: bool = False,
    ) -> "WorldAnalyticalDeviceAdapter":
        """Create a full-behavior ``agilent_hplc1260`` adapter aligned with an empty-custody adapter."""
        if not isinstance(empty_adapter, WorldHPLC1260Adapter):
            raise TypeError(f"Expected WorldHPLC1260Adapter, got {type(empty_adapter).__name__}")
        return cls(
            HPLC1260_ASSET_ID,
            device_id=device_id or f"{empty_adapter.device_id}_analytical",
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            faults=faults,
            official_ops=official_ops,
            conditions=empty_adapter.conditions,
        )

    @classmethod
    def from_empty_hs8697(
        cls,
        empty_adapter: WorldHS8697EmptyAdapter,
        *,
        device_id: str | None = None,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float | None = None,
        faults: Mapping[int, str] | None = None,
        official_ops: bool = False,
        gc_adapter: "WorldAnalyticalDeviceAdapter | None" = None,
    ) -> "WorldAnalyticalDeviceAdapter":
        """Create a full-behavior ``agilent_hs8697`` adapter aligned with an empty-custody adapter."""
        if not isinstance(empty_adapter, WorldHS8697EmptyAdapter):
            raise TypeError(f"Expected WorldHS8697EmptyAdapter, got {type(empty_adapter).__name__}")
        return cls(
            HS8697_ASSET_ID,
            device_id=device_id or f"{empty_adapter.device_id}_analytical",
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            faults=faults,
            official_ops=official_ops,
            gc_adapter=gc_adapter,
            conditions=empty_adapter.conditions,
        )

    def couple_gc(self, gc_adapter: "WorldAnalyticalDeviceAdapter") -> None:
        """Couple an ``agilent_gc8890b`` adapter to this ``agilent_hs8697`` headspace sampler."""
        if self._asset_id != HS8697_ASSET_ID:
            raise AnalyticalFamilyAdapterError(
                "CommandRejected",
                f"Only {HS8697_ASSET_ID!r} can couple a GC adapter, not {self._asset_id!r}",
                "call couple_gc on an agilent_hs8697 adapter",
            )
        if not isinstance(gc_adapter, WorldAnalyticalDeviceAdapter) or gc_adapter.asset_id != "agilent_gc8890b":
            raise TypeError("gc_adapter must be a WorldAnalyticalDeviceAdapter for 'agilent_gc8890b'")
        self._gc_adapter = gc_adapter
        self._inner.gc = gc_adapter._inner
        self._engine.devices["agilent_gc8890b"] = gc_adapter._inner
        self._engine.specs["agilent_gc8890b"] = gc_adapter._engine.specs["agilent_gc8890b"]
        self._engine.settings["agilent_gc8890b"] = gc_adapter._engine.settings["agilent_gc8890b"]

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this analytical adapter on ``world`` and bind single global ``world.lineage``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise AnalyticalFamilyAdapterError(
                "CommandRejected",
                f"Analytical adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldAnalyticalDeviceAdapter per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise AnalyticalFamilyAdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, slot_id) for slot_id in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = float(world.time_s)
        self._sync_lineage()
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise AnalyticalFamilyAdapterError(
                "CommandRejected",
                f"Analytical adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) first",
            )
        return self._world

    def _sync_lineage(self) -> None:
        if self._world is None:
            return
        self._inner.lineage = self._world.lineage
        if self._gc_adapter is not None:
            self._gc_adapter._inner.lineage = self._world.lineage

    def _sync_inner_positions(self) -> None:
        """Ensure inner analytical device positions hold live carrier-backed proxies for seated carriers."""
        world = self._require_world()
        if self._asset_id == "agilent_gc8890b":
            return
        for slot_id in self._slot_ids:
            cid = world.occupant((self._device_id, slot_id))
            self._positions[slot_id] = cid
            if cid is None:
                self._inner.positions[slot_id] = None
            else:
                carrier = world.get_carrier(cid)
                proxy = (
                    _CarrierBackedCapsule(world, cid)
                    if carrier.format == "tin_capsule"
                    else _CarrierBackedVial(world, cid)
                )
                self._inner.positions[slot_id] = proxy

    # ------------------------------------------------------------------ public properties & queries

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def asset_id(self) -> str:
        return self._asset_id

    @property
    def catalog_id(self) -> str:
        return self._catalog_id

    @property
    def label(self) -> str:
        return self._label

    @property
    def state(self) -> DeviceState:
        return self._inner._state

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def attached(self) -> bool:
        return (
            self._world is not None
            and self._world.has_device(self._device_id)
            and self._world.get_device(self._device_id) is self
        )

    @property
    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_keys if self.attached else ()

    @property
    def accepted_formats(self) -> tuple[str, ...]:
        return self._accepted_formats

    @property
    def allow_sbs_plates(self) -> bool:
        return self._allow_sbs_plates

    @property
    def positions(self) -> Mapping[str, str | None]:
        return self._positions_view

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def carrier_at(self, position: str) -> str | None:
        self._require_slot_capability(position)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, position))
        return self._positions[position]

    def occupied_positions(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def start_command_name(self) -> str:
        return aed.ALL_START[self._asset_id][0]

    # ------------------------------------------------------------------ carrier custody & retained_vial return

    def register_vial(
        self,
        vial_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        format_name: str | None = None,
        volume_ul: float = 0.0,
        components: Mapping[str, Any] | None = None,
        dye_nmol: float = 0.0,
        label: str = "",
        seal: str | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register a single-well analytical ``Carrier`` in the attached ``LabWorld``."""
        world = self._require_world()
        resolved_fmt = format_name or self._accepted_formats[0]
        carrier = make_analytical_carrier(
            vial_id,
            resolved_fmt,
            volume_ul=volume_ul,
            components=components,
            dye_nmol=dye_nmol,
            label=label,
            seal=seal,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_vial(
        self,
        carrier_id: str,
        position: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        return world.move_carrier(
            cid,
            (self._device_id, position),
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_vial(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            raise AnalyticalFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied slot on this analytical device",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    def _resolve_source_carrier_id(self, source_vial_or_slot: str) -> str:
        world = self._require_world()
        token = _check_nonempty_str(source_vial_or_slot, name="source_vial_or_slot")
        if token in self._capabilities:
            seated = self.carrier_at(token)
            if seated is not None:
                return seated
        if world.has_carrier(token):
            return token
        raise AnalyticalFamilyAdapterError(
            "CarrierMissing",
            f"No retained vial found for slot or carrier ID {token!r} on {self._device_id}",
            "pass an occupied slot ID or a registered single-well analytical carrier ID",
        )

    def return_retained_vial(
        self,
        source_vial_or_slot: str,
        dst_carrier_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        target_family: str | None = None,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Transfer remaining liquid from a retained analytical vial back to Workcell/Biophysics/Physchem/Analytical."""
        world = self._require_world()
        src_id = self._resolve_source_carrier_id(source_vial_or_slot)
        return return_retained_vial(
            world,
            src_id,
            dst_carrier_id,
            dst_well,
            volume_ul,
            target_family=target_family,
            instrument=instrument,
            duration_s=duration_s,
            label=label,
            params=params,
        )

    def aliquot_retained_vial(
        self,
        source_vial_or_slot: str,
        volume_ul: float,
        target_format: str | CarrierFormat,
        target_slot: SlotKey | str,
        target_slot_id: str | None = None,
        *,
        target_id: str | None = None,
        target_well: str | None = None,
        target_family: str | None = None,
        label: str = "",
        seal: str | None = None,
        instrument: str = "pipette",
        duration_s: float = 0.0,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Aliquot remaining liquid from a retained analytical vial into a new target carrier."""
        world = self._require_world()
        src_id = self._resolve_source_carrier_id(source_vial_or_slot)
        return aliquot_retained_vial(
            world,
            src_id,
            volume_ul,
            target_format,
            target_slot,
            target_slot_id,
            target_id=target_id,
            target_well=target_well,
            target_family=target_family,
            label=label,
            seal=seal,
            instrument=instrument,
            duration_s=duration_s,
            params=params,
        )

    # ------------------------------------------------------------------ method & job lifecycle (EventDrivenDevice)

    def set_parameters(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and apply vendor method settings using the native analytical station schema."""
        world = self._require_world()
        self._engine.time_s = float(world.time_s)
        try:
            res = self._engine.set_parameters(self._asset_id, dict(parameters))
        except dc.ValidationError as exc:
            raise AnalyticalFamilyAdapterError("InvalidParameter", str(exc)) from None
        except (dc.DefinedExecutionError, DeviceFault) as exc:
            err_id = exc.payload().get("error_id", "CommandRejected") if hasattr(exc, "payload") else getattr(exc, "error_id", "CommandRejected")
            raise AnalyticalFamilyAdapterError(str(err_id), str(exc)) from None
        out = deepcopy(res)
        out["device"] = self._device_id
        return _copy_plain_public_value(out, path=f"analytical.{self._device_id}.set_parameters")

    def start_job(
        self,
        command: str | None = None,
        arguments: Mapping[str, Any] | None = None,
        *,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start an analytical sequence/blank/SPE job and register its deadline on ``LabWorld``."""
        world = self._require_world()
        if self._active_job is not None or self._inner._state == "running":
            raise AnalyticalFamilyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is already running a job",
                "wait for or cancel the active job first",
            )
        if self._inner._state == "faulted":
            raise AnalyticalFamilyAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted",
                "call recover() before starting another job",
            )

        cmd = command or self.start_command_name()
        args = deepcopy(dict(arguments or {}))
        self._sync_lineage()
        self._sync_inner_positions()
        if self._gc_adapter is not None:
            self._gc_adapter._engine.time_s = float(world.time_s)
            self._gc_adapter._inner._time_s = float(world.time_s)
        self._engine.time_s = float(world.time_s)
        self._inner._time_s = float(world.time_s)

        try:
            started = self._engine.call(self._asset_id, cmd, args)
        except dc.ValidationError as exc:
            raise AnalyticalFamilyAdapterError("InvalidParameter", str(exc)) from None
        except (dc.DefinedExecutionError, DeviceFault) as exc:
            err_id = exc.payload().get("error_id", "CommandRejected") if hasattr(exc, "payload") else getattr(exc, "error_id", "CommandRejected")
            raise AnalyticalFamilyAdapterError(str(err_id), str(exc)) from None

        inner_job_id = str(started["job_id"])
        started_s = float(started["started_s"])
        expected_finish_s = float(started["expected_finish_s"])
        deadline_us = max(world.time_us, seconds_to_us(expected_finish_s))

        self._job_counter += 1
        world_job_id = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}:job-{self._job_counter}"
        ctx = _ActiveAnalyticalJob(
            world_job_id=world_job_id,
            inner_job_id=inner_job_id,
            command=cmd,
            started_s=started_s,
            deadline_s=expected_finish_s,
            deadline_us=deadline_us,
        )
        public_meta = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "command": cmd,
            "started_s": started_s,
            "expected_finish_s": expected_finish_s,
        }
        self._active_job = ctx
        self._last_step_s = max(self._last_step_s, started_s)
        try:
            world.admit_job(
                world_job_id,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata=public_meta,
            )
        except BaseException:
            self._active_job = None
            raise

        receipt = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "command": cmd,
            "job_id": world_job_id,
            "status": "running",
            "started_s": started_s,
            "expected_finish_s": expected_finish_s,
        }
        self._public_jobs[world_job_id] = deepcopy(receipt)
        return _copy_plain_public_value(receipt, path=f"analytical.{self._device_id}.start_job")

    def run_sequence(self, rows: Sequence[Mapping[str, Any]], *, job_id: str | None = None) -> dict[str, Any]:
        """Convenience wrapper for sequence-based analytical instruments."""
        return self.start_job("run_sequence", {"rows": [dict(r) for r in rows]}, job_id=job_id)

    def run_blank(self, *, job_id: str | None = None) -> dict[str, Any]:
        """Convenience wrapper for ``agilent_gc8890b`` blank acquisition."""
        return self.start_job("run_blank", {}, job_id=job_id)

    def run_method(self, rows: Sequence[Mapping[str, Any]], *, job_id: str | None = None) -> dict[str, Any]:
        """Convenience wrapper for ``biotage_extrahera`` SPE ``run_method``."""
        return self.start_job("run_method", {"rows": [dict(r) for r in rows]}, job_id=job_id)

    def _on_job_settle(self, job: DeadlineJob, target_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.world_job_id != job.job_id:
            return SettlementOutcome(status="completed")
        target_s = us_to_seconds(target_us)
        self._sync_lineage()
        self._sync_inner_positions()
        self._engine.time_s = max(self._engine.time_s, target_s)
        self._inner.advance_to(target_s)
        if self._gc_adapter is not None:
            self._gc_adapter._engine.time_s = max(self._gc_adapter._engine.time_s, target_s)
            self._gc_adapter._inner._time_s = max(self._gc_adapter._inner._time_s, target_s)

        raw_job = deepcopy(self._inner._jobs[ctx.inner_job_id])
        raw_job["job_id"] = ctx.world_job_id
        raw_job["device_id"] = self._device_id
        raw_job["asset_id"] = self._asset_id
        truth_rec = deepcopy(self._inner._truth.get(ctx.inner_job_id, {}))

        self._public_jobs[ctx.world_job_id] = _copy_plain_public_value(
            raw_job, path=f"analytical.{self._device_id}.job.{ctx.world_job_id}"
        )
        self._truth_jobs[ctx.world_job_id] = truth_rec
        self._active_job = None
        self._last_step_s = max(self._last_step_s, target_s)

        status = str(raw_job.get("status", "completed"))
        if status == "failed":
            return SettlementOutcome(
                status="failed",
                result=deepcopy(self._public_jobs[ctx.world_job_id]),
            )
        return SettlementOutcome(
            status="completed",
            result=deepcopy(self._public_jobs[ctx.world_job_id]),
        )

    def cancel_job(self, job_id: str | None = None) -> dict[str, Any]:
        """Cancel the active analytical job cleanly via ``LabWorld.cancel_job``."""
        world = self._require_world()
        ctx = self._active_job
        if ctx is None:
            raise AnalyticalFamilyAdapterError("NoActiveJob", f"{self._device_id} has no running job")
        if job_id is not None and job_id != ctx.world_job_id:
            raise AnalyticalFamilyAdapterError(
                "InvalidParameter",
                f"Active job is {ctx.world_job_id!r}, not {job_id!r}",
                "pass the active job_id or omit it",
            )
        self._sync_lineage()
        self._sync_inner_positions()
        now_s = float(world.time_s)
        self._engine.time_s = now_s
        cancelled = self._inner.cancel(now_s=now_s)
        cancelled["job_id"] = ctx.world_job_id
        cancelled["device_id"] = self._device_id
        cancelled["asset_id"] = self._asset_id
        self._public_jobs[ctx.world_job_id] = _copy_plain_public_value(
            cancelled, path=f"analytical.{self._device_id}.cancel.{ctx.world_job_id}"
        )
        self._truth_jobs[ctx.world_job_id] = deepcopy(self._inner._truth.get(ctx.inner_job_id, {}))
        self._active_job = None
        world.cancel_job(ctx.world_job_id)
        return deepcopy(self._public_jobs[ctx.world_job_id])

    def recover(self) -> dict[str, Any]:
        """Clear a faulted analytical device state back to ``idle``."""
        if self._inner._state != "faulted":
            raise AnalyticalFamilyAdapterError("NotFaulted", f"{self._device_id} is not faulted")
        self._inner.recover()
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        jid = _check_nonempty_str(job_id, name="job_id")
        if jid not in self._public_jobs:
            raise AnalyticalFamilyAdapterError(
                "InvalidParameter",
                f"Unknown analytical job {jid!r} on {self._device_id}",
                "pass a job_id returned by start_job",
            )
        return deepcopy(self._public_jobs[jid])

    def next_deadline_s(self) -> float | None:
        if self._active_job is None:
            return None
        return self._active_job.deadline_s

    def step_to(self, time_s: float) -> None:
        target_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target_s
        self._engine.time_s = max(self._engine.time_s, target_s)

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise AnalyticalFamilyAdapterError(
                "PositionUnknown",
                f"{self._device_id} ({self._asset_id}) has no slot {slot_id!r}",
                "use a declared slot ID from adapter.position_names()",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self.state}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if self._positions[slot_id] is not None:
            raise AnalyticalFamilyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds carrier {self._positions[slot_id]}",
                "unload the current carrier first",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        occupant = self._positions[slot_id]
        if occupant is None:
            raise AnalyticalFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied slot",
            )
        if occupant != carrier.carrier_id:
            raise AnalyticalFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        else:
            raise AnalyticalFamilyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed Carrier or CarrierDescriptor",
                "pass a Carrier or CarrierDescriptor with an accepted analytical format",
            )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if self.attached and self._world is not None and self._asset_id != "agilent_gc8890b":
            if self._world.has_carrier(descriptor.carrier_id):
                c_obj = self._world.get_carrier(descriptor.carrier_id)
                self._inner.positions[position] = (
                    _CarrierBackedCapsule(self._world, descriptor.carrier_id)
                    if c_obj.format == "tin_capsule"
                    else _CarrierBackedVial(self._world, descriptor.carrier_id)
                )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        self._require_slot_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise AnalyticalFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied slot",
            )
        if self.attached and self._world is not None and self._world.has_carrier(occupant):
            descriptor = CarrierDescriptor.from_carrier(self._world.get_carrier(occupant))
        else:
            fmt = analytical_carrier_format(_slot_accepted_formats(self._asset_id, position)[0])
            descriptor = CarrierDescriptor(
                carrier_id=occupant,
                format=fmt.name,
                category=fmt.category,
                label="",
                sealed=(fmt.default_seal == "sealed"),
                well_count=fmt.well_count,
                well_capacity_ul=fmt.well_capacity_ul,
                well_area_mm2=fmt.well_area_mm2,  # type: ignore[arg-type]
                well_names=fmt.well_names,
            )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        if self._asset_id != "agilent_gc8890b":
            self._inner.positions[position] = None
        return occupant

    # ------------------------------------------------------------------ DualView (S2)

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection (never leaks hidden well contents, ledgers, drift, or faults)."""
        is_attached = self.attached
        occupied = self.occupied_positions()
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "catalog_id": self._catalog_id,
            "label": self._label,
            "state": self.state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "occupied_positions": occupied,
            "positions": dict(self._positions),
            "active_job": self._active_job.world_job_id if self._active_job is not None else None,
            "settings": deepcopy(self._engine.settings.get(self._asset_id, {})),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"analytical.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including device ledger and hidden job diagnostics."""
        return {
            **self.inspect(),
            "hidden_meta": deepcopy(self._hidden_meta),
            "ledger": deepcopy(self._inner._ledger),
            "job_truths": deepcopy(self._truth_jobs),
            "inner_truth": deepcopy(self._inner.truth()) if hasattr(self._inner, "truth") else {},
        }


def attach_analytical_device(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float | None = None,
    faults: Mapping[int, str] | None = None,
    official_ops: bool = False,
    allow_sbs_plates: bool = False,
    gc_adapter: WorldAnalyticalDeviceAdapter | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldAnalyticalDeviceAdapter:
    """Create and attach one Phase 3C analytical adapter to ``world``."""
    return WorldAnalyticalDeviceAdapter(
        asset_id,
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        faults=faults,
        official_ops=official_ops,
        allow_sbs_plates=allow_sbs_plates,
        gc_adapter=gc_adapter,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_analytical_family(
    world: LabWorld,
    *,
    assets: Sequence[str] = ANALYTICAL_FAMILY_ASSETS,
    seed: int = 0,
    ambient_c: float | None = None,
    official_ops: bool = False,
    allow_sbs_plates: bool = False,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, WorldAnalyticalDeviceAdapter]:
    """Attach a group (default: all 12) of Phase 3C analytical adapters to ``world`` with GC/HS auto-coupling."""
    ids = dict(device_ids or {})
    created: dict[str, WorldAnalyticalDeviceAdapter] = {}
    ordered = list(assets)
    # Register GC before HS so HS can couple cleanly if both are requested.
    if "agilent_gc8890b" in ordered and "agilent_hs8697" in ordered:
        ordered = ["agilent_gc8890b"] + [a for a in ordered if a != "agilent_gc8890b"]
    for asset_id in ordered:
        gc_ref = created.get("agilent_gc8890b") if asset_id == HS8697_ASSET_ID else None
        created[asset_id] = attach_analytical_device(
            world,
            asset_id,
            device_id=ids.get(asset_id, asset_id),
            seed=seed,
            ambient_c=ambient_c,
            official_ops=official_ops,
            allow_sbs_plates=(allow_sbs_plates and asset_id in ANALYTICAL_SBS_OPTIN_ASSETS),
            gc_adapter=gc_ref,
        )
    return created


__all__ = [
    "ANALYTICAL_ASSET_FORMATS",
    "ANALYTICAL_BATCH1_ASSETS",
    "ANALYTICAL_CARRIER_FORMATS",
    "ANALYTICAL_DECLARED_ERRORS",
    "ANALYTICAL_EXTRA_ASSETS",
    "ANALYTICAL_FAMILY_ASSETS",
    "ANALYTICAL_SBS_OPTIN_ASSETS",
    "ANALYTICAL_SBS_PLATE_FORMATS",
    "AnalyticalFamilyAdapterError",
    "RETAINED_VIAL_TARGET_FAMILIES",
    "WorldAnalyticalDeviceAdapter",
    "aliquot_retained_vial",
    "analytical_carrier_format",
    "attach_analytical_device",
    "attach_analytical_family",
    "load_analytical_asset_entry",
    "make_analytical_carrier",
    "return_retained_vial",
]
