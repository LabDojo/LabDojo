"""Phase 3B unified LabWorld adapters for all 10 Physchem family instruments.

Covers:
  - ta_dsc2500 (compatible with WorldDSC2500Adapter)
  - ta_tga5500
  - sms_dvs
  - metrohm_omnis
  - metrohm_899
  - mt_mp70
  - rigaku_xrd
  - nephelostar_plus
  - buchi_lyo
  - ignite

Key guarantees:
1. Single ownership on ``LabWorld`` (``Carrier``, ``Plate``, ``WorldSlotIndex``,
   ``UnifiedLabClock``, and single global ``LineageLog`` with zero ``external`` edges).
2. Connects to ``world_physchem_climate.install_inert_excipient_climate_hook``
   (reusing ``physchem.thermodynamics.climate_step`` and ``ClimateClock`` stepping)
   so dry ``excipient_M`` / ``sorbed_water`` carriers evolve under each chamber's
   broadcast ``Conditions(temperature_c, relative_humidity)``.
3. Tracks a host-only consumable ledger (purge gases in mL, titrant/KF reagent in mL,
   cartridges, capillaries, pans) strictly inside ``truth()`` with zero S2 leakage
   into ``inspect()``.
4. Supports optional delegation of ``ta_dsc2500`` to ``WorldDSC2500Adapter`` for
   empty-pan custody compatibility.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from math import isfinite
from random import Random
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator.biophysics.instruments_calorimetry import (
    DSC_CELL_POSITIONS,
    DSC_TRAY_POSITIONS,
)
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier
from labdojo.simulator.physchem.constants import EXCIPIENT, WATER
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_dsc2500_adapter import WorldDSC2500Adapter
from labdojo.simulator.world_ignite_adapter import (
    IGNITE_SLOTS,
    WorldIgniteAdapterError,
    WorldNanoAssemblrAdapter,
)
from labdojo.simulator.world_physchem_climate import (
    INERT_CLIMATE_HOOK_ID,
    host_moisture_ledger,
    register_inert_excipient_climate_hook,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt


PHASE3B_PHYSCHEM_DEVICE_IDS: tuple[str, ...] = (
    "buchi_lyo",
    "ignite",
    "metrohm_899",
    "metrohm_omnis",
    "mt_mp70",
    "nephelostar_plus",
    "rigaku_xrd",
    "sms_dvs",
    "ta_dsc2500",
    "ta_tga5500",
)


@dataclass(frozen=True)
class PhyschemDeviceSpec:
    asset_id: str
    label: str
    slot_names: tuple[str, ...]
    accepted_formats: tuple[str, ...]
    access_field: str | None
    require_access_open: bool
    default_temp_c: float
    default_rh: float
    consumable_kind: str
    consumable_unit: str
    consumable_rate_per_min: float
    destructive: bool = False
    default_op: str = "measure"


def _numbered(n: int) -> tuple[str, ...]:
    return tuple(str(i) for i in range(1, n + 1))


PHYSCHEM_DEVICE_SPECS: Mapping[str, PhyschemDeviceSpec] = MappingProxyType(
    {
        "ta_dsc2500": PhyschemDeviceSpec(
            asset_id="ta_dsc2500",
            label="TA Instruments Discovery DSC 2500",
            slot_names=tuple(DSC_CELL_POSITIONS.keys()) + DSC_TRAY_POSITIONS,
            accepted_formats=("tzero_hermetic_pan",),
            access_field="cell_lid_open",
            require_access_open=True,
            default_temp_c=25.0,
            default_rh=0.05,
            consumable_kind="purge_gas_nitrogen",
            consumable_unit="mL",
            consumable_rate_per_min=350.0,
            destructive=False,
            default_op="dsc_sequence",
        ),
        "ta_tga5500": PhyschemDeviceSpec(
            asset_id="ta_tga5500",
            label="TA Instruments Discovery TGA 5500",
            slot_names=_numbered(25),
            accepted_formats=("tga_pan",),
            access_field="cell_lid_open",
            require_access_open=True,
            default_temp_c=25.0,
            default_rh=0.02,
            consumable_kind="purge_gas_nitrogen",
            consumable_unit="mL",
            consumable_rate_per_min=35.0,
            destructive=True,
            default_op="run_sequence",
        ),
        "sms_dvs": PhyschemDeviceSpec(
            asset_id="sms_dvs",
            label="Surface Measurement Systems DVS Resolution",
            slot_names=("1",),
            accepted_formats=("dvs_pan",),
            access_field="chamber_open",
            require_access_open=True,
            default_temp_c=25.0,
            default_rh=0.50,
            consumable_kind="carrier_gas_nitrogen",
            consumable_unit="mL",
            consumable_rate_per_min=200.0,
            destructive=False,
            default_op="start_method",
        ),
        "metrohm_omnis": PhyschemDeviceSpec(
            asset_id="metrohm_omnis",
            label="Metrohm OMNIS Autotitrator",
            slot_names=_numbered(16),
            accepted_formats=("titration_beaker",),
            access_field=None,
            require_access_open=False,
            default_temp_c=22.0,
            default_rh=0.45,
            consumable_kind="titrant_reagent",
            consumable_unit="mL",
            consumable_rate_per_min=2.5,
            destructive=True,
            default_op="titrate",
        ),
        "metrohm_899": PhyschemDeviceSpec(
            asset_id="metrohm_899",
            label="Metrohm 899 Coulometer Karl Fischer Titrator",
            slot_names=_numbered(17),
            accepted_formats=("kf_oven_vial",),
            access_field=None,
            require_access_open=False,
            default_temp_c=22.0,
            default_rh=0.10,
            consumable_kind="kf_anolyte_reagent",
            consumable_unit="mL",
            consumable_rate_per_min=0.8,
            destructive=True,
            default_op="determine",
        ),
        "mt_mp70": PhyschemDeviceSpec(
            asset_id="mt_mp70",
            label="METTLER TOLEDO MP70 Melting Point System",
            slot_names=_numbered(4),
            accepted_formats=("mp_capillary",),
            access_field=None,
            require_access_open=False,
            default_temp_c=25.0,
            default_rh=0.45,
            consumable_kind="glass_capillary",
            consumable_unit="count",
            consumable_rate_per_min=1.0,
            destructive=True,
            default_op="start_analysis",
        ),
        "rigaku_xrd": PhyschemDeviceSpec(
            asset_id="rigaku_xrd",
            label="Rigaku MiniFlex 600 Powder XRD",
            slot_names=_numbered(8),
            accepted_formats=("xrd_holder",),
            access_field="door_open",
            require_access_open=True,
            default_temp_c=22.0,
            default_rh=0.40,
            consumable_kind="xray_tube_hours",
            consumable_unit="min",
            consumable_rate_per_min=1.0,
            destructive=False,
            default_op="measure",
        ),
        "nephelostar_plus": PhyschemDeviceSpec(
            asset_id="nephelostar_plus",
            label="BMG LABTECH NEPHELOstar Plus",
            slot_names=("plate",),
            accepted_formats=("microplate_96", "microplate_384"),
            access_field="tray_open",
            require_access_open=True,
            default_temp_c=25.0,
            default_rh=0.45,
            consumable_kind="laser_duty_min",
            consumable_unit="min",
            consumable_rate_per_min=1.0,
            destructive=False,
            default_op="start_measurement",
        ),
        "buchi_lyo": PhyschemDeviceSpec(
            asset_id="buchi_lyo",
            label="BUCHI Lyovapor L-200 Freeze Dryer",
            slot_names=_numbered(40),
            accepted_formats=("lyo_vial",),
            access_field="chamber_open",
            require_access_open=True,
            default_temp_c=-40.0,
            default_rh=0.01,
            consumable_kind="condenser_defrost_cycle",
            consumable_unit="min",
            consumable_rate_per_min=1.0,
            destructive=False,
            default_op="start_method",
        ),
        "ignite": PhyschemDeviceSpec(
            asset_id="ignite",
            label="Cytiva NanoAssemblr Ignite",
            slot_names=_numbered(4),
            accepted_formats=("ignite_syringe", "ignite_tube"),
            access_field="lid_open",
            require_access_open=True,
            default_temp_c=22.0,
            default_rh=0.45,
            consumable_kind="nxgen_cartridge",
            consumable_unit="count",
            consumable_rate_per_min=1.0,
            destructive=False,
            default_op="start_run",
        ),
    }
)

assert tuple(sorted(PHYSCHEM_DEVICE_SPECS)) == PHASE3B_PHYSCHEM_DEVICE_IDS

PHYSCHEM_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The Physchem slot already holds a carrier.",
    "CarrierMissing": "The Physchem slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot does not belong to this Physchem device.",
    "WrongFormat": "The carrier format is not accepted by this Physchem device.",
    "DoorClosed": "The chamber door/lid/tray is closed; open it first.",
    "DoorOpen": "The chamber door/lid/tray is open; close it before running.",
    "DeviceBusy": "The Physchem device is currently running a job.",
    "DeviceFaulted": "The Physchem device is faulted; call recover first.",
    "NoActiveJob": "The Physchem device has no active job to cancel.",
    "InvalidParameter": "One or more Physchem command arguments are invalid.",
    "CommandRejected": "The operation is not permitted in the current device or world state.",
}


class PhyschemFamilyAdapterError(DeviceFault):
    """Declared refusal for Phase 3B Physchem LabWorld adapters."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in PHYSCHEM_DECLARED_ERRORS:
            raise AssertionError(f"undeclared Physchem adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


@dataclass(frozen=True)
class _ArmedPhyschemFault:
    error_code: str
    at_elapsed_us: int | None
    hidden_note: str | None = None


@dataclass
class _ActivePhyschemJob:
    job_id: str
    op: str
    slot_id: str
    carrier_id: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    params: dict[str, Any]
    fault_us: int | None = None
    fault_code: str | None = None
    fault_hidden_note: str | None = None
    settled: bool = False


class WorldPhyschemDeviceAdapter:
    """Unified ``LabWorld`` adapter for any of the 10 Phase 3B Physchem devices.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
    and ``LifecycleControl``, wires ``world_physchem_climate``'s ``ClimateClock`` sorption
    hook onto ``world.clock``, and maintains a host-only consumable ledger.
    """

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        enable_tray: bool = True,
        install_climate_hook: bool = True,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        key = _check_nonempty_str(asset_id, name="asset_id")
        if key not in PHYSCHEM_DEVICE_SPECS:
            raise ValueError(f"Unknown Phase 3B Physchem asset_id {key!r}")
        self._spec: PhyschemDeviceSpec = PHYSCHEM_DEVICE_SPECS[key]
        self._asset_id: str = key
        self._device_id: str = _check_nonempty_str(device_id or key, name="device_id")
        if key == "ta_dsc2500" and not enable_tray:
            self._slot_ids: tuple[str, ...] = tuple(DSC_CELL_POSITIONS.keys())
        else:
            self._slot_ids = self._spec.slot_names
        self._install_climate_hook: bool = bool(install_climate_hook)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._access_open: bool = False
        self._temperature_c: float = self._spec.default_temp_c
        self._relative_humidity: float = self._spec.default_rh
        self._purged: bool = False
        self._equilibrated: bool = False
        self._standby: bool = False
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # For ta_dsc2500, match WorldDSC2500Adapter: furnace seats require cell_lid_open while tray slots do not.
        self._capabilities: dict[str, SlotCapability] = {}
        for sid in self._slot_ids:
            req_open = self._spec.require_access_open
            if key == "ta_dsc2500" and sid not in DSC_CELL_POSITIONS:
                req_open = False
            self._capabilities[sid] = SlotCapability(
                slot_id=sid,
                accepted_formats=self._spec.accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=req_open,
                access_field=self._spec.access_field or "access_open",
                description=f"{self._spec.label} slot {sid}",
            )
        self._positions: dict[str, str | None] = {sid: None for sid in self._slot_ids}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActivePhyschemJob | None = None
        self._armed_faults: list[_ArmedPhyschemFault] = []
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._consumable_ledger: dict[str, float] = {}
        self._consumable_events: list[dict[str, Any]] = []
        self._conditions = conditions if conditions is not None else self._current_conditions

        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        lo, hi = ss.TEMPERATURE_RANGE_C
        clamped_temp = min(hi, max(lo, float(self._temperature_c)))
        return Conditions(temperature_c=clamped_temp, relative_humidity=self._relative_humidity)

    # ------------------------------------------------------------------ attachment & properties

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise PhyschemFamilyAdapterError(
                "CommandRejected",
                f"Physchem adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise PhyschemFamilyAdapterError(
                    "CommandRejected",
                    f"World already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, sid) for sid in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        if self._install_climate_hook and not world.clock.has_hook(INERT_CLIMATE_HOOK_ID):
            register_inert_excipient_climate_hook(world, exist_ok=True)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise PhyschemFamilyAdapterError(
                "CommandRejected",
                f"Physchem adapter {self._device_id!r} is not attached to a LabWorld",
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

    def _resolve_slot_id(self, slot_id: str | None) -> str:
        if slot_id is None:
            return self._slot_ids[0]
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise PhyschemFamilyAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self._slot_ids[:6])}",
            )
        return slot_id

    def carrier_at(self, slot_id: str | None = None) -> str | None:
        sid = self._resolve_slot_id(slot_id)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, sid))
        return self._positions[sid]

    # ------------------------------------------------------------------ access, climate & custody

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = True
        self._purged = False
        self._equilibrated = False
        return {"device_id": self._device_id, "access_field": self._spec.access_field, "access_open": True}

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = False
        return {"device_id": self._device_id, "access_field": self._spec.access_field, "access_open": False}

    def set_climate_setpoint(self, *, temperature_c: float | None = None, relative_humidity: float | None = None) -> dict[str, Any]:
        """Update chamber temperature/RH setpoint broadcast to ``UnifiedLabClock``."""
        if temperature_c is not None:
            if isinstance(temperature_c, bool) or not isinstance(temperature_c, (int, float)) or not isfinite(temperature_c):
                raise PhyschemFamilyAdapterError("InvalidParameter", f"invalid temperature_c {temperature_c!r}", "pass finite float")
            self._temperature_c = float(temperature_c)
        if relative_humidity is not None:
            if (
                isinstance(relative_humidity, bool)
                or not isinstance(relative_humidity, (int, float))
                or not (0.0 <= float(relative_humidity) <= 1.0)
            ):
                raise PhyschemFamilyAdapterError("InvalidParameter", f"invalid relative_humidity {relative_humidity!r}", "pass [0, 1]")
            self._relative_humidity = float(relative_humidity)
        self._standby = False
        return {
            "device_id": self._device_id,
            "temperature_c": round(self._temperature_c, 2),
            "relative_humidity": round(self._relative_humidity, 4),
        }

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.format not in cap.accepted_formats:
            raise PhyschemFamilyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{sid} does not accept format {carrier.format!r}",
                f"use one of {', '.join(cap.accepted_formats)}",
            )
        if self._state == "faulted":
            raise PhyschemFamilyAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise PhyschemFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        if self._positions[sid] is not None:
            raise PhyschemFamilyAdapterError("PositionOccupied", f"{self._device_id}.{sid} is occupied", "unload first")

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if self._positions[sid] is None or self._positions[sid] != carrier.carrier_id:
            raise PhyschemFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} does not hold {carrier.carrier_id}", "check slot")
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise PhyschemFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        sid = self._resolve_slot_id(position)
        desc = CarrierDescriptor.from_carrier(carrier) if isinstance(carrier, Carrier) else carrier
        self.check_load(sid, desc)
        self._positions[sid] = desc.carrier_id
        return desc.carrier_id

    def remove(self, position: str) -> str:
        sid = self._resolve_slot_id(position)
        occ = self._positions[sid]
        if occ is None:
            raise PhyschemFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait first")
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise PhyschemFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "open_access first")
        self._positions[sid] = None
        return occ

    def load_carrier(self, carrier_id: str, slot_id: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise PhyschemFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        return world.move_carrier(carrier_id, (self._device_id, sid))

    def unload_carrier(self, target: SlotKey | str, slot_id: str | None = None, target_slot: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise PhyschemFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise PhyschemFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        return world.move_carrier(cid, target, target_slot, expected_source=(self._device_id, sid))

    # ------------------------------------------------------------------ jobs, consumable ledger & lineage

    def arm_fault(
        self,
        *,
        at_elapsed_s: float | None = None,
        error_code: str = "physchem_fault",
        hidden_note: str | None = None,
    ) -> None:
        at_us = seconds_to_us(at_elapsed_s, name="at_elapsed_s") if at_elapsed_s is not None else None
        self._armed_faults.append(_ArmedPhyschemFault(error_code=error_code, at_elapsed_us=at_us, hidden_note=hidden_note))

    def _record_consumable(self, amount: float, *, time_s: float, job_id: str, op: str) -> None:
        if amount <= 0.0:
            return
        kind = self._spec.consumable_kind
        self._consumable_ledger[kind] = self._consumable_ledger.get(kind, 0.0) + amount
        self._consumable_events.append(
            {
                "time_s": round(time_s, 6),
                "job_id": job_id,
                "op": op,
                "consumable": kind,
                "unit": self._spec.consumable_unit,
                "amount": round(amount, 4),
            }
        )

    def start_method(
        self,
        *,
        slot_id: str | None = None,
        op: str | None = None,
        duration_s: float = 120.0,
        temperature_c: float | None = None,
        relative_humidity: float | None = None,
        job_id: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Admit a timed Physchem run on ``LabWorld`` (zero pre-check oracle on hidden sample contents)."""
        world = self._require_world()
        if self._state == "faulted":
            raise PhyschemFamilyAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise PhyschemFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and self._access_open:
            raise PhyschemFamilyAdapterError("DoorOpen", f"{self._device_id} access is open", "close_access first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise PhyschemFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} has no carrier", "load_carrier first")
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s) or duration_s <= 0:
            raise PhyschemFamilyAdapterError("InvalidParameter", f"invalid duration_s {duration_s!r}", "pass > 0")
        dur_us = seconds_to_us(duration_s, name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise PhyschemFamilyAdapterError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter duration")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)

        if temperature_c is not None or relative_humidity is not None:
            self.set_climate_setpoint(temperature_c=temperature_c, relative_humidity=relative_humidity)

        op_name = _check_nonempty_str(op or self._spec.default_op, name="op")
        self._job_seq += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}/{op_name}-{self._job_seq}"
        armed = self._armed_faults.pop(0) if self._armed_faults else None
        fault_us = (
            min(deadline_us, started_us + (armed.at_elapsed_us if armed.at_elapsed_us is not None else max(1, dur_us // 2)))
            if armed is not None
            else None
        )
        ctx = _ActivePhyschemJob(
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
            fault_us=fault_us,
            fault_code=armed.error_code if armed is not None else None,
            fault_hidden_note=armed.hidden_note if armed is not None else None,
        )
        phases = ((fault_us, self._make_fault_cb(ctx)),) if fault_us is not None else None
        self._active_job = ctx
        self._state = "running"
        self._standby = False
        self._last_step_s = max(self._last_step_s, started_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op_name, "slot_id": sid},
            phases=phases,
        )
        rec = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(rec)
        self._job_ledger[jid] = {**deepcopy(rec), "truth": {}}
        return rec

    def _build_receipt(
        self,
        ctx: _ActivePhyschemJob,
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
            path=f"physchem.{self._device_id}.receipt",
        )

    def _settle_ctx(
        self,
        ctx: _ActivePhyschemJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        world = self._world
        finished_s = us_to_seconds(finished_us)
        used_s = max(0.0, min(ctx.planned_duration_s, finished_s - ctx.started_s))
        cons_amount = (
            1.0
            if self._spec.consumable_unit == "count" and used_s > 0.0
            else self._spec.consumable_rate_per_min * (used_s / 60.0)
        )
        self._record_consumable(cons_amount, time_s=finished_s, job_id=ctx.job_id, op=ctx.op)

        pub_result: dict[str, Any] | None = None
        hid_truth: dict[str, Any] = {
            "consumable": self._spec.consumable_kind,
            "consumable_amount": round(cons_amount, 4),
            "temperature_c": round(self._temperature_c, 2),
            "relative_humidity": round(self._relative_humidity, 4),
        }
        if status != "failed" and world is not None and world.has_carrier(ctx.carrier_id):
            carrier = world.get_carrier(ctx.carrier_id)
            well_names = tuple(carrier.plate.wells.keys())
            total_exc = sum(float(w.amount(EXCIPIENT)) for w in carrier.plate.wells.values())
            total_wat = sum(float(w.amount(WATER)) for w in carrier.plate.wells.values())
            total_vol = sum(float(w.volume_ul) for w in carrier.plate.wells.values())
            if self._spec.destructive and status == "completed" and well_names:
                with world.clock.settled(carrier.plate, well_names) as sw:
                    log = world.lineage
                    for wn, w in sw.items():
                        if w.volume_ul <= 0.0 and not w.components:
                            continue
                        if log is not None:
                            sid = getattr(w, "sample_id", "") or log.at(carrier.id, wn)
                            if not sid or not log.owns(sid):
                                sid = log.new_node(origin="plate", label=None, visible=log.agent_view)
                            ev = log.record(
                                "consume",
                                instrument=self._device_id,
                                time_s=finished_s,
                                inputs=((sid, w.volume_ul),),
                                outputs=(),
                                params={"slot_id": ctx.slot_id, "op": ctx.op, "job_id": ctx.job_id},
                                loss_ul=w.volume_ul,
                            )
                            if w.components:
                                lin.record_component_mapping_receipts(log, ev.seq, sid, "consumed", w.components, reference_well=w)
                            log.clear(carrier.id, wn)
                        carrier.plate.wells[wn] = replace(w, volume_ul=0.0, dye_nmol=0.0, components=ss.EMPTY, sample_id="")
            pub_result = {
                "op": ctx.op,
                "slot_id": ctx.slot_id,
                "carrier_id": ctx.carrier_id,
                "temperature_c": round(self._temperature_c, 2),
                "relative_humidity": round(self._relative_humidity, 4),
                "elapsed_s": round(used_s, 3),
                "signal_summary": round(total_exc + total_wat + total_vol, 4),
            }
            hid_truth.update(excipient_mg=round(total_exc, 4), sorbed_water_mg=round(total_wat, 4), volume_ul=round(total_vol, 4))

        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, finished_s)
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or "physchem_fault"
        else:
            self._state = "idle"
            self._fault_code = None
            if ctx.op == "equilibrate":
                self._purged = True
                self._equilibrated = True
        rec = self._build_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=None if status == "failed" else pub_result,
            finished_us=finished_us,
            error=error,
        )
        self._public_jobs[ctx.job_id] = deepcopy(rec)
        self._job_ledger[ctx.job_id] = {**deepcopy(rec), "truth": hid_truth}
        return rec

    def _make_fault_cb(self, ctx: _ActivePhyschemJob) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _cb(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_job is not ctx:
                return None
            rec = self._settle_ctx(ctx, status="failed", finished_us=phase_us, error=ctx.fault_code or "physchem_fault")
            return SettlementOutcome(status="failed", result=rec)

        return _cb

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise PhyschemFamilyAdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise PhyschemFamilyAdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise PhyschemFamilyAdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise PhyschemFamilyAdapterError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise PhyschemFamilyAdapterError("CommandRejected", f"unknown job_id {job_id!r}", "pass a valid job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def _public_idle_readout(self) -> dict[str, Any]:
        if self._asset_id not in ("ta_dsc2500", "ta_tga5500"):
            return {}
        now_s = float(self._world.time_s) if self._world is not None else self._last_step_s
        digest = sha256(
            f"{self._device_id}:{self._asset_id}:{round(now_s, 6)}:{int(self._access_open)}:{int(self._standby)}".encode()
        ).digest()
        rng = Random(int.from_bytes(digest[:8], "big"))
        if self._asset_id == "ta_dsc2500":
            if self._state == "faulted":
                return {"heat_flow_uw": None, "cell_purge_ml_min": None, "base_purge_ml_min": None}
            if self._standby or self._access_open:
                return {"heat_flow_uw": None, "cell_purge_ml_min": 0.0, "base_purge_ml_min": 0.0}
            return {
                "heat_flow_uw": round(rng.gauss(0.0 if self._equilibrated else 600.0, 2.0), 3),
                "cell_purge_ml_min": round(50.0 + rng.gauss(0.0, 0.15), 2),
                "base_purge_ml_min": round(300.0 + rng.gauss(0.0, 0.5), 2),
            }
        # ta_tga5500
        if self._state == "faulted":
            return {"weight_mg": None, "sample_purge_flow_ml_min": None, "balance_purge_flow_ml_min": None}
        if self._standby:
            return {"weight_mg": None, "sample_purge_flow_ml_min": 0.0, "balance_purge_flow_ml_min": 0.0}
        return {
            "weight_mg": round(rng.gauss(0.0, 0.0005), 4),
            "sample_purge_flow_ml_min": 0.0 if self._access_open else round(25.0 + rng.gauss(0.0, 0.1), 2),
            "balance_purge_flow_ml_min": round(10.0 + rng.gauss(0.0, 0.05), 2),
        }

    def inspect(self) -> dict[str, Any]:
        confirmed = {sid: self.carrier_at(sid) for sid in self._slot_ids}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": self._spec.label,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._spec.accepted_formats),
            "confirmed_positions": confirmed,
            "occupied_positions": {k: v for k, v in confirmed.items() if v is not None},
            "temperature_c": round(self._temperature_c, 2),
            "relative_humidity": round(self._relative_humidity, 4),
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
            **self._public_idle_readout(),
        }
        if self._spec.access_field is not None:
            view[self._spec.access_field] = self._access_open
        return _copy_plain_public_value(view, path=f"physchem.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        climate_ledger: dict[str, Any] = {}
        climate_hook_registered = False
        if self._world is not None:
            climate_hook_registered = bool(self._world.clock.has_hook(INERT_CLIMATE_HOOK_ID))
            for cid in sorted(set(v for v in self._positions.values() if v is not None)):
                if self._world.has_carrier(cid):
                    per_carrier = host_moisture_ledger(self._world, self._world.get_carrier(cid))
                    if per_carrier:
                        climate_ledger[cid] = deepcopy(per_carrier)
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "consumable_ledger": {k: round(v, 4) for k, v in sorted(self._consumable_ledger.items())},
                "consumable_events": deepcopy(self._consumable_events),
                "climate_hook_registered": climate_hook_registered,
                "climate_hook_ledger": climate_ledger,
                "armed_fault_count": len(self._armed_faults),
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


def attach_physchem_device_to_world(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    prefer_dedicated_dsc: bool = False,
    prefer_dedicated_ignite: bool = False,
    enable_tray: bool = True,
    install_climate_hook: bool = True,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldPhyschemDeviceAdapter | WorldDSC2500Adapter | WorldNanoAssemblrAdapter:
    """Create and attach any of the 10 Phase 3B Physchem devices onto ``world``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    if prefer_dedicated_dsc and key == "ta_dsc2500":
        return WorldDSC2500Adapter(
            device_id or key,
            world=world,
            enable_tray=enable_tray,
            conditions=conditions,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    if prefer_dedicated_ignite and key == "ignite":
        return WorldNanoAssemblrAdapter(
            device_id or key,
            world=world,
            conditions=conditions,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    return WorldPhyschemDeviceAdapter(
        key,
        device_id or key,
        world=world,
        enable_tray=enable_tray,
        install_climate_hook=install_climate_hook,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_physchem_family_to_world(
    world: LabWorld,
    *,
    asset_ids: tuple[str, ...] = PHASE3B_PHYSCHEM_DEVICE_IDS,
    prefer_dedicated_dsc: bool = False,
    prefer_dedicated_ignite: bool = False,
    install_climate_hook: bool = True,
) -> dict[str, WorldPhyschemDeviceAdapter | WorldDSC2500Adapter | WorldNanoAssemblrAdapter]:
    """Attach all (or selected) Phase 3B Physchem devices onto ``world``."""
    return {
        aid: attach_physchem_device_to_world(
            world,
            aid,
            prefer_dedicated_dsc=prefer_dedicated_dsc,
            prefer_dedicated_ignite=prefer_dedicated_ignite,
            install_climate_hook=install_climate_hook,
        )
        for aid in asset_ids
    }


__all__ = [
    "IGNITE_SLOTS",
    "PHASE3B_PHYSCHEM_DEVICE_IDS",
    "PHYSCHEM_DECLARED_ERRORS",
    "PHYSCHEM_DEVICE_SPECS",
    "PhyschemDeviceSpec",
    "PhyschemFamilyAdapterError",
    "WorldIgniteAdapterError",
    "WorldNanoAssemblrAdapter",
    "WorldPhyschemDeviceAdapter",
    "attach_physchem_device_to_world",
    "attach_physchem_family_to_world",
]
