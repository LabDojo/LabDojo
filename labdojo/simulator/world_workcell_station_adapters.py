"""Phase 3A full-coverage LabWorld station adapters for all 36 Workcell and Compound devices.

Provides unified ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``,
``EventDrivenDevice``, and ``LifecycleControl`` implementations across the 36
Workcell, Compound Management, Transport, and Imaging assets on ``LabWorld``:

- Preserves 100% compatibility with existing specialized adapters
  (``world_reader_adapter``, ``world_shaker_adapter``, ``world_kbf_adapter``,
  ``world_centrifuge_empty_adapter``, ``world_plate_washer_empty_adapter``),
  with optional direct delegation when ``prefer_dedicated=True``.
- Single ownership: ``LabWorld`` and ``WorldSlotIndex`` own every ``Carrier``,
  ``Plate``, and slot confirmation state; ``UnifiedLabClock`` owns time and
  condition-driven physics; ``world.lineage`` owns all sample provenance with
  zero ``external`` cross-log edges.
- Supports full liquid, dye, and particulate bead (``inert_ps_calibration_beads``)
  operations including vertical ``ComponentState.profile`` settling and
  resuspension equivalence (scalar mode vs N-layer profile).
- Strict S2/S18 isolation: public queries and ``next_deadline_s()`` never expose
  hidden well contents, hidden mass/offset draws, or armed faults.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from math import exp, isfinite
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import cell_pelleting
from labdojo.simulator import labware as lw
from labdojo.simulator import lineage as lin
from labdojo.simulator import pellet_clock
from labdojo.simulator import sample_state as ss
from labdojo.simulator.culture_clock import CultureConditions
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, CarrierFormat, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_centrifuge_empty_adapter import WorldCentrifugeEmptyAdapter
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_kbf_adapter import WorldKBFAdapter
from labdojo.simulator.world_plate_washer_empty_adapter import WorldPlateWasherEmptyAdapter
from labdojo.simulator.world_reader_adapter import WorldAbsorbanceReaderAdapter
from labdojo.simulator.world_shaker_adapter import WorldPlateShakerAdapter
from labdojo.simulator.world_slots import OCCUPIED, SlotKey, TransferReceipt


PHASE3A_WORKCELL_DEVICE_IDS: tuple[str, ...] = (
    "absorbance_reader",
    "acoustic_dispenser",
    "analytical_balance",
    "arx_x5",
    "binder_kbf",
    "cell_imager",
    "centrifuge",
    "centrifuge_5910ri",
    "clariostar_kinetic",
    "culture_imager",
    "culture_incubator",
    "incubated_shaker",
    "liquid_handler",
    "liquid_handler_8ch",
    "liquid_handler_96",
    "maglev_line",
    "pf400_ext_z1160",
    "pf400_z1160",
    "pf400_z750",
    "planar_motor_platform",
    "plate_hotel",
    "plate_incubator",
    "plate_mover",
    "plate_peeler",
    "plate_sealer",
    "plate_shaker",
    "plate_washer",
    "powder_dosing_station",
    "rail_arm",
    "reagent_dispenser",
    "rgb_imager",
    "sample_handling_station",
    "synthetic_assay_station",
    "tube_decapper",
    "ufactory_xarm6",
    "vacuum_concentrator",
)

DEDICATED_WORLD_ADAPTERS: Mapping[str, type[Any]] = MappingProxyType(
    {
        "absorbance_reader": WorldAbsorbanceReaderAdapter,
        "plate_shaker": WorldPlateShakerAdapter,
        "binder_kbf": WorldKBFAdapter,
        "centrifuge": WorldCentrifugeEmptyAdapter,
        "plate_washer": WorldPlateWasherEmptyAdapter,
    }
)

# Module-local auxiliary carrier formats used by liquid handlers / plate carriers
# without mutating labware.CARRIER_FORMATS.
MICROPLATE_384_FORMAT: CarrierFormat = CarrierFormat(
    name="microplate_384",
    well_names=tuple(f"{chr(65 + r)}{c}" for r in range(16) for c in range(1, 25)),
    well_capacity_ul=80.0,
    well_area_mm2=10.5,
    default_seal="none",
    headspace_ml=0.0,
    category="microplate",
    description="384-well microplate format for compound management adapters",
)
REAGENT_RESERVOIR_FORMAT: CarrierFormat = CarrierFormat(
    name="reagent_reservoir",
    well_names=("A1",),
    well_capacity_ul=50000.0,
    well_area_mm2=None,
    default_seal="none",
    headspace_ml=0.0,
    category="reservoir",
    description="Single-cavity reagent reservoir for liquid handling deck slots",
)
TIP_RACK_96_FORMAT: CarrierFormat = CarrierFormat(
    name="tip_rack_96",
    well_names=(),
    well_capacity_ul=0.0,
    well_area_mm2=None,
    default_seal="none",
    headspace_ml=0.0,
    category="consumable",
    description="96-tip rack consumable carrier for liquid handler decks",
)
TIP_WASTE_BIN_FORMAT: CarrierFormat = CarrierFormat(
    name="tip_waste_bin",
    well_names=(),
    well_capacity_ul=0.0,
    well_area_mm2=None,
    default_seal="none",
    headspace_ml=0.0,
    category="waste",
    description="Tip waste bin carrier for liquid handler decks",
)

PHASE3A_EXTRA_FORMATS: Mapping[str, CarrierFormat] = MappingProxyType(
    {
        MICROPLATE_384_FORMAT.name: MICROPLATE_384_FORMAT,
        REAGENT_RESERVOIR_FORMAT.name: REAGENT_RESERVOIR_FORMAT,
        TIP_RACK_96_FORMAT.name: TIP_RACK_96_FORMAT,
        TIP_WASTE_BIN_FORMAT.name: TIP_WASTE_BIN_FORMAT,
    }
)

_ALL_PLATE_FORMATS: tuple[str, ...] = (
    "microplate_96",
    "microplate_384",
    "microplate_1536",
    "halfarea_96",
    "echo_384pp",
    "echo_384ldv",
)
_COMMON_CARRIER_FORMATS: tuple[str, ...] = (
    *_ALL_PLATE_FORMATS,
    "vial_2ml",
    "screw_cap_tube",
    "stability_vial",
    "stability_dish",
    "stock_vial",
    "dosing_vial_rack",
    "dosing_head",
    "reagent_bottle",
    "reagent_reservoir",
    "tip_rack_96",
    "tip_waste_bin",
)


@dataclass(frozen=True)
class WorkcellStationSpec:
    asset_id: str
    category: Literal["optical", "liquid", "thermal", "centrifuge", "prep", "balance", "transport", "storage"]
    label: str
    slot_formats: Mapping[str, tuple[str, ...]]
    access_field: str | None = None
    require_access_open: bool = False
    default_temperature_c: float = 22.0
    default_rh: float = 0.45
    capabilities: tuple[str, ...] = ()


def _spec(
    asset_id: str,
    category: Literal["optical", "liquid", "thermal", "centrifuge", "prep", "balance", "transport", "storage"],
    label: str,
    slot_formats: Mapping[str, tuple[str, ...]],
    *,
    access_field: str | None = None,
    require_access_open: bool = False,
    default_temperature_c: float = 22.0,
    default_rh: float = 0.45,
    capabilities: tuple[str, ...] = (),
) -> WorkcellStationSpec:
    return WorkcellStationSpec(
        asset_id=asset_id,
        category=category,
        label=label,
        slot_formats=MappingProxyType(dict(slot_formats)),
        access_field=access_field,
        require_access_open=require_access_open,
        default_temperature_c=default_temperature_c,
        default_rh=default_rh,
        capabilities=capabilities,
    )


WORKCELL_STATION_SPECS: Mapping[str, WorkcellStationSpec] = MappingProxyType(
    {
        # Optical & imaging (5)
        "absorbance_reader": _spec(
            "absorbance_reader", "optical", "Microplate absorbance and fluorescence reader",
            {"tray": ("microplate_96", "halfarea_96")},
            access_field="tray_open", require_access_open=True,
            capabilities=("read_absorbance", "read_fluorescence"),
        ),
        "clariostar_kinetic": _spec(
            "clariostar_kinetic", "optical", "BMG CLARIOstar Plus kinetic plate reader",
            {"tray": ("microplate_96", "halfarea_96")},
            access_field="tray_open", require_access_open=True,
            capabilities=("start_kinetic", "stop_kinetic", "read_absorbance"),
        ),
        "cell_imager": _spec(
            "cell_imager", "optical", "Molecular Devices ImageXpress Pico cell imager",
            {"nest": ("microplate_96",)},
            access_field="tray_open", require_access_open=True,
            capabilities=("capture_cells",),
        ),
        "culture_imager": _spec(
            "culture_imager", "optical", "Culture plate brightfield/fluorescence imager",
            {"nest": ("microplate_96",)},
            access_field="tray_open", require_access_open=True,
            capabilities=("capture",),
        ),
        "rgb_imager": _spec(
            "rgb_imager", "optical", "Transmitted RGB dye plate imager",
            {"nest": ("microplate_96",)},
            access_field="tray_open", require_access_open=True,
            capabilities=("capture_rgb",),
        ),
        # Liquid handling & assay (7)
        "liquid_handler": _spec(
            "liquid_handler", "liquid", "Opentrons Flex 1-channel liquid handler",
            {
                "source": ("reagent_reservoir", "microplate_96", "stock_vial", "vial_2ml"),
                "destination": ("microplate_96", "halfarea_96", "vial_2ml"),
                "tip_rack": ("tip_rack_96",),
                "tip_waste": ("tip_waste_bin",),
            },
            capabilities=("pipette", "mix", "resuspend"),
        ),
        "liquid_handler_8ch": _spec(
            "liquid_handler_8ch", "liquid", "Opentrons Flex 8-channel liquid handler",
            {
                "source": ("reagent_reservoir", "microplate_96"),
                "destination": ("microplate_96", "halfarea_96"),
                "tip_rack": ("tip_rack_96",),
                "tip_waste": ("tip_waste_bin",),
            },
            capabilities=("pipette", "mix", "resuspend"),
        ),
        "liquid_handler_96": _spec(
            "liquid_handler_96", "liquid", "Opentrons Flex 96-channel liquid handler",
            {
                "source": ("reagent_reservoir", "microplate_96"),
                "destination": ("microplate_96", "halfarea_96"),
                "tip_rack": ("tip_rack_96",),
                "tip_waste": ("tip_waste_bin",),
            },
            capabilities=("pipette", "mix", "resuspend"),
        ),
        "acoustic_dispenser": _spec(
            "acoustic_dispenser", "liquid", "Beckman Coulter Echo 650 acoustic liquid handler",
            {
                "source": ("echo_384pp", "echo_384ldv"),
                "destination": ("microplate_96", "microplate_384", "microplate_1536"),
            },
            capabilities=("acoustic_transfer",),
        ),
        "reagent_dispenser": _spec(
            "reagent_dispenser", "liquid", "Thermo Multidrop Combi reagent dispenser",
            {
                "plate": ("echo_384pp", "echo_384ldv", "microplate_96", "microplate_384", "microplate_1536"),
                "bottle": ("reagent_bottle", "stock_bottle"),
            },
            capabilities=("prime", "reagent_dispense"),
        ),
        "sample_handling_station": _spec(
            "sample_handling_station", "liquid", "Integrated sample screening and preparation station",
            {"deck": ("microplate_96", "vial_2ml", "screw_cap_tube")},
            capabilities=("screen", "prepare"),
        ),
        "synthetic_assay_station": _spec(
            "synthetic_assay_station", "liquid", "Synthetic multi-step assay execution station",
            {"deck": ("microplate_96", "halfarea_96")},
            capabilities=("run_assay",),
        ),
        # Thermal, shaking, incubation & climate (6)
        "plate_shaker": _spec(
            "plate_shaker", "thermal", "Orbital microplate shaker",
            {"nest": ("microplate_96", "halfarea_96")},
            capabilities=("shake_plate", "resuspend"),
        ),
        "incubated_shaker": _spec(
            "incubated_shaker", "thermal", "Heated orbital microplate shaker",
            {"platform": ("microplate_96", "halfarea_96")},
            access_field="lid_open", require_access_open=True,
            default_temperature_c=37.0,
            capabilities=("shake_plate", "heat_plate", "resuspend"),
        ),
        "plate_incubator": _spec(
            "plate_incubator", "thermal", "Temperature-controlled plate incubator",
            {"shelf": ("microplate_96", "halfarea_96")},
            access_field="door_open", require_access_open=True,
            default_temperature_c=37.0, default_rh=0.80,
            capabilities=("incubate_plate",),
        ),
        "culture_incubator": _spec(
            "culture_incubator", "thermal", "CO2 cell culture incubator",
            {"shelf": ("microplate_96",)},
            access_field="door_open", require_access_open=True,
            default_temperature_c=37.0, default_rh=0.95,
            capabilities=("incubate_plate",),
        ),
        "binder_kbf": _spec(
            "binder_kbf", "thermal", "BINDER KBF 115 constant climate chamber",
            {
                str(i): ("stability_dish", "stability_vial", "stock_vial", "xrd_holder", "dvs_pan", "lyo_vial")
                for i in range(1, 25)
            },
            access_field="door_open", require_access_open=True,
            default_temperature_c=25.0, default_rh=0.60,
            capabilities=("run_program",),
        ),
        "vacuum_concentrator": _spec(
            "vacuum_concentrator", "thermal", "Genevac miVac 2 Duo vacuum concentrator",
            {str(i): ("microplate_96", "microplate_384", "echo_384pp", "echo_384ldv") for i in range(1, 7)},
            access_field="lid_open", require_access_open=True,
            default_temperature_c=40.0,
            capabilities=("vacuum_evaporation",),
        ),
        # Centrifugation (2)
        "centrifuge": _spec(
            "centrifuge", "centrifuge", "Automated microplate centrifuge",
            {"rotor": ("microplate_96", "halfarea_96")},
            access_field="lid_open", require_access_open=True,
            capabilities=("spin_plate",),
        ),
        "centrifuge_5910ri": _spec(
            "centrifuge_5910ri", "centrifuge", "Eppendorf 5910 Ri refrigerated centrifuge",
            {"rotor_a": ("microplate_96", "halfarea_96"), "rotor_b": ("microplate_96", "halfarea_96")},
            access_field="lid_open", require_access_open=True,
            default_temperature_c=4.0,
            capabilities=("precool", "spin", "stop_spin"),
        ),
        # Plate & tube prep (4)
        "plate_sealer": _spec(
            "plate_sealer", "prep", "Azenta a4S automated heat plate sealer",
            {"carrier": ("microplate_96", "halfarea_96")},
            capabilities=("seal_plate",),
        ),
        "plate_peeler": _spec(
            "plate_peeler", "prep", "Azenta XPeel automated plate peeler",
            {"nest": ("microplate_96", "halfarea_96")},
            capabilities=("peel_plate",),
        ),
        "plate_washer": _spec(
            "plate_washer", "prep", "BioTek 405 TS microplate washer",
            {"nest": ("microplate_96", "halfarea_96")},
            capabilities=("wash_plate",),
        ),
        "tube_decapper": _spec(
            "tube_decapper", "prep", "Azenta IntelliXcap S1 tube decapper",
            {"tube": ("screw_cap_tube",)},
            capabilities=("decap_cycle",),
        ),
        # Analytical weighing & powder dosing (2)
        "analytical_balance": _spec(
            "analytical_balance", "balance", "METTLER TOLEDO XPR226DR analytical balance",
            {"pan": ("vial_2ml", "stability_vial", "stock_vial", "screw_cap_tube", "tga_pan", "dvs_pan")},
            access_field="draft_shield_open", require_access_open=True,
            capabilities=("tare", "weigh"),
        ),
        "powder_dosing_station": _spec(
            "powder_dosing_station", "balance", "METTLER TOLEDO Quantos Q2 + XPE206DR powder dosing",
            {"autosampler": ("dosing_vial_rack",), "dosing_head": ("dosing_head",)},
            access_field="draft_shield_open", require_access_open=True,
            capabilities=("zero_balance", "powder_dose"),
        ),
        # Storage (1)
        "plate_hotel": _spec(
            "plate_hotel", "storage", "Random-access microplate storage hotel",
            {f"S{i}": ("microplate_96", "halfarea_96", "microplate_384") for i in range(1, 21)},
            capabilities=("store_plate", "retrieve_plate"),
        ),
        # Transport & robotics (9)
        "plate_mover": _spec(
            "plate_mover", "transport", "Workcell plate mover arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "arx_x5": _spec(
            "arx_x5", "transport", "ARX X5 articulated manipulator arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("articulated_manipulation", "move_plate"),
        ),
        "maglev_line": _spec(
            "maglev_line", "transport", "Maglev linear plate transport shuttle",
            {"shuttle": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "pf400_ext_z1160": _spec(
            "pf400_ext_z1160", "transport", "PreciseFlex 400 extended Z-1160 SCARA arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "pf400_z1160": _spec(
            "pf400_z1160", "transport", "PreciseFlex 400 Z-1160 SCARA arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "pf400_z750": _spec(
            "pf400_z750", "transport", "PreciseFlex 400 Z-750 SCARA arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "planar_motor_platform": _spec(
            "planar_motor_platform", "transport", "Planar magnetic levitation mover platform",
            {"mover_1": _COMMON_CARRIER_FORMATS, "mover_2": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "rail_arm": _spec(
            "rail_arm", "transport", "Rail-mounted laboratory transfer arm",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
        "ufactory_xarm6": _spec(
            "ufactory_xarm6", "transport", "UFACTORY xArm 6 collaborative robot",
            {"gripper": _COMMON_CARRIER_FORMATS},
            capabilities=("move_plate",),
        ),
    }
)

assert tuple(sorted(WORKCELL_STATION_SPECS)) == PHASE3A_WORKCELL_DEVICE_IDS

WORKCELL_STATION_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The target station slot already holds a carrier.",
    "CarrierMissing": "The target station slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot does not belong to this station.",
    "WrongFormat": "The carrier format is not accepted by this station slot.",
    "DoorClosed": "The station door/lid/tray/draft shield is closed; open it first.",
    "DoorOpen": "The station door/lid/tray/draft shield is open; close it before running.",
    "DeviceBusy": "The station is currently executing a job.",
    "DeviceFaulted": "The station is faulted; call recover first.",
    "NoActiveJob": "The station has no active job to cancel.",
    "InvalidParameter": "One or more station operation parameters are invalid.",
    "CommandRejected": "The operation is not permitted in the current station or world state.",
}


class WorkcellStationAdapterError(DeviceFault):
    """Declared refusal for Phase 3A Workcell/Compound unified adapters."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in WORKCELL_STATION_DECLARED_ERRORS:
            raise AssertionError(f"undeclared Phase 3A station error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def resolve_phase3a_format(format_name: str) -> CarrierFormat:
    """Resolve a carrier format from ``labware.CARRIER_FORMATS`` or Phase 3A local formats."""
    if format_name in CARRIER_FORMATS:
        return CARRIER_FORMATS[format_name]
    if format_name in PHASE3A_EXTRA_FORMATS:
        return PHASE3A_EXTRA_FORMATS[format_name]
    raise ValueError(f"Unknown carrier format {format_name!r}")


def apply_well_particulate_resuspension(
    world: LabWorld,
    carrier_id: str,
    efficiency: float,
    *,
    wells: Sequence[str] | None = None,
    names: Sequence[str] | None = None,
) -> dict[str, float]:
    """Resuspend settled particulates across ``carrier_id`` inside ``UnifiedLabClock.settled``.

    Conserves total particle count across both scalar (``profile=()``) and N-layer
    vertical ``ComponentState.profile`` representations via ``sample_state.resuspend``.
    Returns a host-only mapping of ``well_name -> post_suspended_fraction``.
    """
    eff = float(efficiency)
    if not (0.0 <= eff <= 1.0):
        raise ValueError(f"resuspension efficiency must be in [0, 1], got {efficiency!r}")
    carrier = world.get_carrier(carrier_id)
    target_names = tuple(carrier.plate.wells.keys()) if wells is None else tuple(wells)
    post_suspended: dict[str, float] = {}
    if not target_names:
        return post_suspended
    with world.clock.settled(carrier.plate, target_names) as settled_wells:
        for wname in target_names:
            w = settled_wells.get(wname)
            if w is None or not w.components:
                continue
            updated = ss.resuspend(w, eff, names=names)
            carrier.plate.wells[wname] = updated
            part_items = [
                item for nm, item in updated.components.items()
                if ss.component_type(nm).kind == "particulate" and (names is None or nm in names)
            ]
            if part_items:
                post_suspended[wname] = sum(item.suspended for item in part_items) / len(part_items)
    return post_suspended


def apply_well_centrifugal_settling(
    world: LabWorld,
    carrier_id: str,
    duration_s: float,
    rcf_g: float,
    *,
    wells: Sequence[str] | None = None,
    names: Sequence[str] | None = None,
) -> dict[str, float]:
    """Apply RCF-accelerated settling to particulates inside ``UnifiedLabClock.settled``.

    Uses ``sample_state.settle_profile`` with effective settling time constant
    ``tau_eff = settling_tau_s / max(1.0, rcf_g)``, preserving exact mass conservation
    and scalar-vs-profile equivalence (exact match for 1-layer and monotonic downward
    cascade for N-layer profiles).
    """
    dur = float(duration_s)
    rcf = max(1.0, float(rcf_g))
    if dur < 0.0 or not isfinite(dur) or not isfinite(rcf):
        raise ValueError("duration_s and rcf_g must be finite non-negative numbers")
    carrier = world.get_carrier(carrier_id)
    target_names = tuple(carrier.plate.wells.keys()) if wells is None else tuple(wells)
    post_suspended: dict[str, float] = {}
    if not target_names or dur == 0.0:
        return post_suspended
    with world.clock.settled(carrier.plate, target_names) as settled_wells:
        for wname in target_names:
            w = settled_wells.get(wname)
            if w is None or not w.components:
                continue
            changed: dict[str, ss.ComponentState] = {}
            for cname, item in w.components.items():
                if names is not None and cname not in names:
                    continue
                ctype = ss.component_type(cname)
                if ctype.kind == "particulate":
                    base_tau = float(ctype.settling_tau_s) if ctype.settling_tau_s is not None else 600.0
                    tau_eff = max(1e-6, base_tau / rcf)
                    changed[cname] = ss.settle_profile(item, dur, tau_eff)
            if changed:
                updated = replace(w, components=ss.components({**w.components, **changed}))
                carrier.plate.wells[wname] = updated
                post_suspended[wname] = sum(c.suspended for c in changed.values()) / len(changed)
    return post_suspended


def verify_profile_two_layer_equivalence(
    component_name: str,
    amount: float,
    *,
    elapsed_s: float,
    settling_tau_s: float,
    resuspend_efficiency: float = 0.75,
    layers: int = 4,
) -> dict[str, Any]:
    """Verify conservation and scalar-vs-profile two-layer equivalence for a particulate component."""
    scalar_0 = ss.state(component_name, amount, suspended=1.0, profile=())
    prof1_0 = ss.state(component_name, amount, profile=ss.uniform_profile(1, 1.0))
    prof_n_0 = ss.state(component_name, amount, profile=ss.uniform_profile(layers, 1.0))

    scalar_s = ss.settle_profile(scalar_0, elapsed_s, settling_tau_s)
    prof1_s = ss.settle_profile(prof1_0, elapsed_s, settling_tau_s)
    prof_n_s = ss.settle_profile(prof_n_0, elapsed_s, settling_tau_s)

    scalar_r = ss.resuspend_profile(scalar_s, resuspend_efficiency)
    prof1_r = ss.resuspend_profile(prof1_s, resuspend_efficiency)
    prof_n_r = ss.resuspend_profile(prof_n_s, resuspend_efficiency)

    return {
        "scalar_settled_suspended": scalar_s.suspended,
        "layer1_settled_suspended": prof1_s.suspended,
        "layerN_settled_suspended": prof_n_s.suspended,
        "layer1_exact_match": abs(scalar_s.suspended - prof1_s.suspended) <= 1e-12
        and abs(scalar_r.suspended - prof1_r.suspended) <= 1e-12,
        "layerN_mass_conserved_settled": abs(sum(ss.layer_amounts(prof_n_s)) + ss.sediment_amount(prof_n_s) - amount) <= 1e-9,
        "layerN_mass_conserved_resuspended": abs(sum(ss.layer_amounts(prof_n_r)) + ss.sediment_amount(prof_n_r) - amount) <= 1e-9,
        "resuspension_formula_exact": abs(
            prof_n_r.suspended - (1.0 - (1.0 - prof_n_s.suspended) * (1.0 - resuspend_efficiency))
        ) <= 1e-12,
    }


@dataclass(frozen=True)
class _ArmedStationFault:
    error_code: str
    at_elapsed_us: int | None
    hidden_note: str | None = None


@dataclass
class _ActiveStationJob:
    job_id: str
    op: str
    slot_id: str | None
    carrier_id: str | None
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    params: dict[str, Any]
    plan: dict[str, Any]
    fault_us: int | None = None
    fault_code: str | None = None
    fault_hidden_note: str | None = None
    settled: bool = False


class WorldWorkcellStationAdapter:
    """Unified ``LabWorld`` adapter covering any of the 36 Phase 3A Workcell/Compound devices.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
    and ``LifecycleControl``. All carriers and clocks remain exclusively owned by ``LabWorld``.
    """

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        key = _check_nonempty_str(asset_id, name="asset_id")
        if key not in WORKCELL_STATION_SPECS:
            raise ValueError(f"Unknown Phase 3A Workcell/Compound asset_id {key!r}")
        self._spec: WorkcellStationSpec = WORKCELL_STATION_SPECS[key]
        self._asset_id: str = key
        self._device_id: str = _check_nonempty_str(device_id or key, name="device_id")
        self._slot_ids: tuple[str, ...] = tuple(self._spec.slot_formats.keys())
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._access_open: bool = False
        self._temperature_c: float = self._spec.default_temperature_c
        self._relative_humidity: float = self._spec.default_rh
        self._balance_zeroed: bool = False
        self._zero_generation: int = 0
        self._primed: bool = False
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=self._spec.require_access_open,
                access_field=self._spec.access_field or "access_open",
                description=f"{self._spec.label} slot {slot_id}",
            )
            for slot_id, formats in self._spec.slot_formats.items()
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveStationJob | None = None
        self._armed_faults: list[_ArmedStationFault] = []
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._conditions = conditions if conditions is not None else self._current_conditions

        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        lo, hi = ss.TEMPERATURE_RANGE_C
        clamped_temp = min(hi, max(lo, float(self._temperature_c)))
        if self._asset_id in ("plate_incubator", "culture_incubator"):
            return CultureConditions(
                temperature_c=clamped_temp,
                relative_humidity=self._relative_humidity,
                co2_percent=5.0,
            )
        return Conditions(temperature_c=clamped_temp, relative_humidity=self._relative_humidity)

    # ------------------------------------------------------------------ attachment & properties

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise WorkcellStationAdapterError(
                "CommandRejected",
                f"Station {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise WorkcellStationAdapterError(
                    "CommandRejected",
                    f"World already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, sid) for sid in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise WorkcellStationAdapterError(
                "CommandRejected",
                f"Station {self._device_id!r} is not attached to a LabWorld",
                "call attach(world) first",
            )
        return self._world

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
    def category(self) -> str:
        return self._spec.category

    @property
    def state(self) -> DeviceState:
        return self._state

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
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(dict(self._positions))

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[sid] for sid in self._slot_ids)

    def carrier_at(self, slot_id: str | None = None) -> str | None:
        sid = self._resolve_slot_id(slot_id)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, sid))
        return self._positions[sid]

    def _resolve_slot_id(self, slot_id: str | None) -> str:
        if slot_id is None:
            return self._slot_ids[0]
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise WorkcellStationAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self._slot_ids)}",
            )
        return slot_id

    # ------------------------------------------------------------------ access & custody guards

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError(
                "DeviceBusy", f"{self._device_id} is running and locks access", "wait or cancel first"
            )
        self._access_open = True
        if self._spec.category == "balance":
            self._balance_zeroed = False
            self._zero_generation += 1
        return {
            "device_id": self._device_id,
            "access_field": self._spec.access_field,
            "access_open": True,
        }

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError(
                "DeviceBusy", f"{self._device_id} is running and locks access", "wait or cancel first"
            )
        self._access_open = False
        return {
            "device_id": self._device_id,
            "access_field": self._spec.access_field,
            "access_open": False,
        }

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.format not in cap.accepted_formats:
            raise WorkcellStationAdapterError(
                "WrongFormat",
                f"{self._device_id}.{sid} does not accept format {carrier.format!r}",
                f"use one of {', '.join(cap.accepted_formats)}",
            )
        if self._state == "faulted":
            raise WorkcellStationAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise WorkcellStationAdapterError(
                "DoorClosed", f"{self._device_id} access is closed", "call open_access() first"
            )
        if self._positions[sid] is not None:
            raise WorkcellStationAdapterError(
                "PositionOccupied", f"{self._device_id}.{sid} holds {self._positions[sid]}", "unload first"
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if self._positions[sid] is None:
            raise WorkcellStationAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        if self._positions[sid] != carrier.carrier_id:
            raise WorkcellStationAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{sid} holds {self._positions[sid]}, not {carrier.carrier_id}",
                "refresh carrier location",
            )
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise WorkcellStationAdapterError(
                "DoorClosed", f"{self._device_id} access is closed", "call open_access() first"
            )

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        sid = self._resolve_slot_id(position)
        desc = CarrierDescriptor.from_carrier(carrier) if isinstance(carrier, Carrier) else carrier
        self.check_load(sid, desc)
        self._positions[sid] = desc.carrier_id
        if self._spec.category == "balance":
            self._balance_zeroed = False
            self._zero_generation += 1
        return desc.carrier_id

    def remove(self, position: str) -> str:
        sid = self._resolve_slot_id(position)
        occupant = self._positions[sid]
        if occupant is None:
            raise WorkcellStationAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise WorkcellStationAdapterError("DoorClosed", f"{self._device_id} access is closed", "open_access first")
        self._positions[sid] = None
        if self._spec.category == "balance":
            self._balance_zeroed = False
            self._zero_generation += 1
        return occupant

    def load_carrier(self, carrier_id: str, slot_id: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise WorkcellStationAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        return world.move_carrier(carrier_id, (self._device_id, sid))

    def unload_carrier(self, target: SlotKey | str, slot_id: str | None = None, target_slot: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise WorkcellStationAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise WorkcellStationAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        return world.move_carrier(cid, target, target_slot, expected_source=(self._device_id, sid))

    # ------------------------------------------------------------------ transport, liquid, balance & job operations

    def move_carrier(self, carrier_id: str, target_slot: SlotKey) -> TransferReceipt:
        """Execute transport move through ``LabWorld.move_carrier`` (for transport/storage assets)."""
        world = self._require_world()
        if self._state == "faulted":
            raise WorkcellStationAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running":
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is busy", "wait first")
        return world.move_carrier(carrier_id, target_slot)

    def transfer_liquid(
        self,
        src_carrier_id: str,
        src_well: str,
        dst_carrier_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        duration_s: float = 0.0,
        loss_ul: float = 0.0,
        params: Mapping[str, Any] | None = None,
    ):
        """Perform liquid/dye/bead transfer strictly via ``LabWorld.transfer_liquid``."""
        world = self._require_world()
        if self._state == "faulted":
            raise WorkcellStationAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        return world.transfer_liquid(
            src_carrier_id,
            src_well,
            dst_carrier_id,
            dst_well,
            volume_ul,
            instrument=self._device_id,
            duration_s=duration_s,
            loss_ul=loss_ul,
            params=params,
        )

    def zero_balance(self) -> dict[str, Any]:
        """Zero/tare an analytical balance or powder dosing station with draft shield closed."""
        if self._spec.category != "balance":
            raise WorkcellStationAdapterError("CommandRejected", f"{self._device_id} is not a balance", "use a balance asset")
        if self._state == "faulted":
            raise WorkcellStationAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running":
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is running", "wait first")
        if self._access_open:
            raise WorkcellStationAdapterError("DoorOpen", f"{self._device_id} draft shield is open", "close_access first")
        self._balance_zeroed = True
        return {"device_id": self._device_id, "balance_zeroed": True, "stable": True}

    def arm_fault(
        self,
        *,
        at_elapsed_s: float | None = None,
        error_code: str = "station_fault",
        hidden_note: str | None = None,
    ) -> None:
        at_us = seconds_to_us(at_elapsed_s, name="at_elapsed_s") if at_elapsed_s is not None else None
        self._armed_faults.append(_ArmedStationFault(error_code=error_code, at_elapsed_us=at_us, hidden_note=hidden_note))

    def start_operation(
        self,
        op: str,
        *,
        slot_id: str | None = None,
        duration_s: float = 10.0,
        temperature_c: float | None = None,
        relative_humidity: float | None = None,
        rcf_g: float | None = None,
        resuspend_efficiency: float | None = None,
        seal: str | None = None,
        job_id: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Admit a timed physical station operation on ``LabWorld``'s shared scheduler."""
        world = self._require_world()
        op_name = _check_nonempty_str(op, name="op")
        if self._state == "faulted":
            raise WorkcellStationAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise WorkcellStationAdapterError("DeviceBusy", f"{self._device_id} is already running", "wait or cancel first")
        if self._spec.require_access_open and self._access_open:
            raise WorkcellStationAdapterError(
                "DoorOpen", f"{self._device_id} access is open", "call close_access() before starting"
            )
        sid = self._resolve_slot_id(slot_id)
        cid = world.occupant((self._device_id, sid))
        if cid is None and self._spec.category not in ("transport", "storage"):
            raise WorkcellStationAdapterError(
                "CarrierMissing", f"{self._device_id}.{sid} has no seated carrier", "load_carrier first"
            )
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s) or duration_s <= 0:
            raise WorkcellStationAdapterError("InvalidParameter", f"invalid duration_s {duration_s!r}", "pass > 0")
        dur_us = seconds_to_us(duration_s, name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise WorkcellStationAdapterError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter duration")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)

        if temperature_c is not None:
            self._temperature_c = float(temperature_c)
        if relative_humidity is not None:
            self._relative_humidity = float(relative_humidity)

        self._job_seq += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}/{op_name}-{self._job_seq}"
        armed = self._armed_faults.pop(0) if self._armed_faults else None
        fault_us = (
            min(deadline_us, started_us + (armed.at_elapsed_us if armed.at_elapsed_us is not None else max(1, dur_us // 2)))
            if armed is not None
            else None
        )
        ctx = _ActiveStationJob(
            job_id=jid,
            op=op_name,
            slot_id=sid,
            carrier_id=cid,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            params=deepcopy(dict(params or {})),
            plan={
                "rcf_g": rcf_g,
                "resuspend_efficiency": resuspend_efficiency,
                "seal": seal,
                "temperature_c": self._temperature_c,
                "relative_humidity": self._relative_humidity,
            },
            fault_us=fault_us,
            fault_code=armed.error_code if armed is not None else None,
            fault_hidden_note=armed.hidden_note if armed is not None else None,
        )
        phases = ((fault_us, self._make_fault_cb(ctx)),) if fault_us is not None else None
        self._active_job = ctx
        self._state = "running"
        self._last_step_s = max(self._last_step_s, started_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op_name, "slot_id": sid},
            phases=phases,
        )
        receipt = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(receipt)
        self._job_ledger[jid] = {**deepcopy(receipt), "truth": {}}
        return receipt

    def _build_receipt(
        self,
        ctx: _ActiveStationJob,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        result: dict[str, Any] | None,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        fin_s = us_to_seconds(finished_us) if finished_us is not None else None
        el_us = (finished_us - ctx.started_us) if finished_us is not None else None
        return _copy_plain_public_value(
            {
                "ok": ok,
                "job_id": ctx.job_id,
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "slot_id": ctx.slot_id,
                "carrier_id": ctx.carrier_id,
                "op": ctx.op,
                "status": status,
                "started_s": ctx.started_s,
                "expected_finish_s": ctx.deadline_s,
                "finished_s": fin_s,
                "elapsed_s": us_to_seconds(el_us) if el_us is not None else None,
                "result": deepcopy(result) if result is not None else None,
                "error": error,
            },
            path=f"workcell_station.{self._device_id}.receipt",
        )

    def _apply_completion_physics(self, ctx: _ActiveStationJob, used_s: float) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._world
        pub_result: dict[str, Any] = {
            "op": ctx.op,
            "slot_id": ctx.slot_id,
            "carrier_id": ctx.carrier_id,
            "elapsed_s": round(used_s, 3),
        }
        hid_truth: dict[str, Any] = {}
        cid = ctx.carrier_id
        if world is None or cid is None or not world.has_carrier(cid):
            return pub_result, hid_truth

        carrier = world.get_carrier(cid)
        if ctx.plan.get("resuspend_efficiency") is not None or ctx.op in ("shake_plate", "mix", "resuspend"):
            eff = float(ctx.plan["resuspend_efficiency"]) if ctx.plan.get("resuspend_efficiency") is not None else min(1.0, 1.0 - exp(-used_s / 30.0))
            post = apply_well_particulate_resuspension(world, cid, eff)
            pub_result["resuspended"] = True
            hid_truth["post_suspended"] = post
        if ctx.plan.get("rcf_g") is not None or ctx.op in ("spin_plate", "spin"):
            rcf = float(ctx.plan["rcf_g"]) if ctx.plan.get("rcf_g") is not None else 1500.0
            post = apply_well_centrifugal_settling(world, cid, used_s, rcf)
            pub_result["rcf_g"] = rcf
            pub_result["temperature_c"] = round(self._temperature_c, 2)
            pub_result["pelleted_wells"] = len(carrier.plate.wells)
            hid_truth["post_suspended"] = post
        if ctx.op in ("incubate", "incubate_plate"):
            pub_result["incubated_s"] = round(used_s, 3)
            pub_result["temperature_c"] = round(self._temperature_c, 2)
            pub_result["relative_humidity"] = round(self._relative_humidity, 4)
            pub_result["wells_incubated"] = len(carrier.plate.wells)
            if self._asset_id in ("plate_incubator", "culture_incubator"):
                pub_result["co2_percent"] = 5.0
        if ctx.op in ("seal", "seal_plate") or ctx.plan.get("seal") in ("sealed", "foil", "leaky"):
            raw_seal = str(ctx.plan.get("seal") or "sealed")
            seal_val = "leaky" if raw_seal == "leaky" else "sealed"
            world.set_carrier_seal(cid, seal_val)
            pub_result["sealed"] = True
        elif ctx.op in ("peel", "peel_plate") or ctx.plan.get("seal") == "none":
            world.set_carrier_seal(cid, "none")
            pub_result["sealed"] = False
        elif ctx.op in ("read_absorbance", "capture_cells", "capture_rgb", "capture", "start_kinetic"):
            # Strictly public aggregate measurement derived from settled plate without leaking raw truth.
            settled_view = world.clock.view(carrier.plate)
            pub_result["wells_measured"] = len(settled_view)
            pub_result["signal_mean"] = round(
                sum(float(w.dye_nmol) / max(float(w.volume_ul), 1.0) for w in settled_view.values())
                / max(len(settled_view), 1),
                4,
            )
            if ctx.op in ("capture_cells", "capture"):
                cell_summary: dict[str, dict[str, Any]] = {}
                for wn in sorted(settled_view):
                    w = settled_view[wn]
                    if ss.CELLS in w.components and float(w.amount(ss.CELLS)) > 0.0:
                        raw_cells = float(w.amount(ss.CELLS))
                        viab = float(w.components[ss.CELLS].properties.get("viability", 1.0))
                        digest = sha256(f"{self._device_id}:{ctx.job_id}:{wn}".encode()).digest()
                        rng = Random(int.from_bytes(digest[:8], "big"))
                        est_cells = max(0, int(round(raw_cells * (1.0 + rng.gauss(0.0, 0.02)))))
                        est_viab_pct = round(max(0.0, min(100.0, viab * 100.0 + rng.gauss(0.0, 0.4))), 2)
                        est_conf_pct = round(max(0.0, min(100.0, (est_cells / 50000.0) * 85.0)), 2)
                        cell_summary[wn] = {
                            "estimated_cell_count": est_cells,
                            "viability_pct": est_viab_pct,
                            "confluence_pct": est_conf_pct,
                        }
                if cell_summary:
                    pub_result["cell_wells"] = cell_summary
        elif ctx.op == "vacuum_evaporation":
            evap_frac = min(0.95, used_s / max(used_s + 600.0, 1.0))
            finished_s = float(world.time_s)
            with world.clock.settled(carrier.plate, tuple(carrier.plate.wells.keys())) as sw:
                log = world.lineage
                removed_total = 0.0
                for wn, w in sw.items():
                    removed = w.volume_ul * evap_frac
                    removed_total += removed
                    new_vol = max(0.0, w.volume_ul - removed)
                    new_well = replace(w, volume_ul=new_vol, droplet_ul=min(w.droplet_ul, new_vol))
                    if removed > 0.0:
                        world.clock.record_evaporation(carrier.plate, wn, removed)
                        if log is not None:
                            sid = lin.held(
                                log,
                                carrier.id,
                                wn,
                                w,
                                time_s=finished_s,
                                origin="plate",
                                visible=log.agent_view,
                            )
                            if new_vol > 0.0 or new_well.components:
                                new_sid = log.new_node((sid,), label=None, visible=log.agent_view)
                                log.record(
                                    "transform",
                                    instrument=self._device_id,
                                    time_s=finished_s,
                                    inputs=((sid, w.volume_ul),),
                                    outputs=((new_sid, (carrier.id, wn), new_vol),),
                                    params={"slot_id": ctx.slot_id, "op": ctx.op, "job_id": ctx.job_id},
                                    loss_ul=removed,
                                )
                                new_well = lin.tag(new_well, new_sid)
                            else:
                                log.record(
                                    "consume",
                                    instrument=self._device_id,
                                    time_s=finished_s,
                                    inputs=((sid, w.volume_ul),),
                                    outputs=(),
                                    params={"slot_id": ctx.slot_id, "op": ctx.op, "job_id": ctx.job_id},
                                    loss_ul=removed,
                                )
                                log.clear(carrier.id, wn)
                                new_well = replace(new_well, sample_id="")
                    carrier.plate.wells[wn] = new_well
            pub_result["completed_cycle"] = True
            hid_truth["evaporated_ul"] = round(removed_total, 4)
        return pub_result, hid_truth

    def _settle_ctx(
        self,
        ctx: _ActiveStationJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        used_s = max(0.0, min(ctx.planned_duration_s, us_to_seconds(finished_us - ctx.started_us)))
        pub_result: dict[str, Any] | None = None
        hid_truth: dict[str, Any] = {}
        if status != "failed":
            pub_result, hid_truth = self._apply_completion_physics(ctx, used_s)
        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, us_to_seconds(finished_us))
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or "station_fault"
        else:
            self._state = "idle"
            self._fault_code = None
        receipt = self._build_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=None if status == "failed" else pub_result,
            finished_us=finished_us,
            error=error,
        )
        self._public_jobs[ctx.job_id] = deepcopy(receipt)
        self._job_ledger[ctx.job_id] = {**deepcopy(receipt), "truth": hid_truth}
        return receipt

    def _make_fault_cb(self, ctx: _ActiveStationJob) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _cb(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_job is not ctx:
                return None
            rec = self._settle_ctx(ctx, status="failed", finished_us=phase_us, error=ctx.fault_code or "station_fault")
            return SettlementOutcome(status="failed", result=rec)

        return _cb

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise WorkcellStationAdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise WorkcellStationAdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise WorkcellStationAdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise WorkcellStationAdapterError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise WorkcellStationAdapterError("CommandRejected", f"unknown job_id {job_id!r}", "use an active/completed job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def _apparent_balance_display(self) -> dict[str, Any]:
        if self._state in ("running", "faulted"):
            return {"display_weight_mg": None, "stable": False}
        now_s = float(self._world.time_s) if self._world is not None else self._last_step_s
        digest = sha256(
            f"{self._device_id}:balance:{self._zero_generation}:{round(now_s, 6)}:{int(self._access_open)}:{int(self._balance_zeroed)}".encode()
        ).digest()
        rng = Random(int.from_bytes(digest[:8], "big"))
        base = 0.0 if self._balance_zeroed else 1.65 + 0.003 * (now_s / 60.0)
        sd = 0.05 if self._access_open else 0.005
        val = round(round((base + rng.gauss(0.0, sd)) / 0.01) * 0.01, 8) + 0.0
        return {"display_weight_mg": val, "stable": not self._access_open}

    def inspect(self) -> dict[str, Any]:
        confirmed = {sid: self.carrier_at(sid) for sid in self._slot_ids}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "category": self._spec.category,
            "label": self._spec.label,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_names": list(self._slot_ids),
            "confirmed_positions": confirmed,
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        if self._spec.access_field is not None:
            view[self._spec.access_field] = self._access_open
        if self._spec.category == "thermal":
            view["temperature_c"] = round(self._temperature_c, 2)
            view["relative_humidity"] = round(self._relative_humidity, 4)
        if self._spec.category == "balance":
            view["balance_zeroed"] = self._balance_zeroed
            view.update(self._apparent_balance_display())
        return _copy_plain_public_value(view, path=f"workcell_station.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_fault_count": len(self._armed_faults),
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


def build_phase3a_station_adapter(
    asset_id: str,
    device_id: str | None = None,
    *,
    world: LabWorld | None = None,
    prefer_dedicated: bool = False,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Instantiate and optionally attach any of the 36 Phase 3A Workcell/Compound devices.

    When ``prefer_dedicated=True`` and ``asset_id`` has a dedicated existing Phase 2/3
    adapter (``absorbance_reader``, ``plate_shaker``, ``binder_kbf``, ``centrifuge``,
    ``plate_washer``), delegates cleanly to that specialized class.
    """
    key = _check_nonempty_str(asset_id, name="asset_id")
    if key not in WORKCELL_STATION_SPECS:
        raise ValueError(f"Unknown Phase 3A asset_id {key!r}")
    did = device_id or key
    if prefer_dedicated and key in DEDICATED_WORLD_ADAPTERS:
        cls = DEDICATED_WORLD_ADAPTERS[key]
        sig_params = inspect.signature(cls.__init__).parameters
        call_kwargs: dict[str, Any] = dict(kwargs)
        if "world" in sig_params:
            call_kwargs["world"] = world
        if conditions is not None and "conditions" in sig_params:
            call_kwargs["conditions"] = conditions
        if public_meta is not None and "public_meta" in sig_params:
            call_kwargs["public_meta"] = public_meta
        if hidden_meta is not None and "hidden_meta" in sig_params:
            call_kwargs["hidden_meta"] = hidden_meta
        return cls(did, **call_kwargs)
    return WorldWorkcellStationAdapter(
        key,
        did,
        world=world,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "DEDICATED_WORLD_ADAPTERS",
    "MICROPLATE_384_FORMAT",
    "PHASE3A_EXTRA_FORMATS",
    "PHASE3A_WORKCELL_DEVICE_IDS",
    "REAGENT_RESERVOIR_FORMAT",
    "TIP_RACK_96_FORMAT",
    "TIP_WASTE_BIN_FORMAT",
    "WORKCELL_STATION_DECLARED_ERRORS",
    "WORKCELL_STATION_SPECS",
    "WorkcellStationAdapterError",
    "WorkcellStationSpec",
    "WorldWorkcellStationAdapter",
    "apply_well_centrifugal_settling",
    "apply_well_particulate_resuspension",
    "build_phase3a_station_adapter",
    "resolve_phase3a_format",
    "verify_profile_two_layer_equivalence",
]
