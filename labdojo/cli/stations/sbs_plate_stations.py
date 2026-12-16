"""Wave S1 Batch 1 SBS-native station adapters and opt-in CLI station registrations.

Covers ``unchained_sunscreen``, ``unchained_lunatic``, and ``unchained_stunner`` using
only public ``LabWorld`` and ``station_protocol`` contracts (zero private simulator
accesses and zero eager imports of batch simulator modules).

Catalog metadata lives in the official ``labdojo/sbs_plate_assets.toml``
(auto-scanned by ``station_catalog.py`` as part of the 83-instrument catalogue).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from random import Random
import tomllib
from types import MappingProxyType
from typing import Any, Literal

from labdojo.paths import ROOT
from labdojo.simulator.lab_world import CarrierDescriptor, LabWorld, SlotCapability
from labdojo.simulator.labware import Carrier
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import DeviceFault, DeviceState, check_monotonic_time
from labdojo.simulator.world_deadlines import (
    MAX_TIME_US,
    DeadlineError,
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt

from ..errors import StationFault
from . import register
from . import transport_common as _tc
from .common import Station, StationAction


SBS_CATALOG_PATH: Path = ROOT / "sbs_plate_assets.toml"
STAGING_CATALOG_PATH: Path = SBS_CATALOG_PATH
STAGING_CATALOG_BATCH2_PATH: Path = SBS_CATALOG_PATH

BATCH1_SBS_PLATE_ASSETS: tuple[str, ...] = (
    "unchained_sunscreen",
    "unchained_lunatic",
    "unchained_stunner",
)
BATCH2_SBS_PLATE_ASSETS: tuple[str, ...] = (
    "unchained_aunty",
    "malvern_peaqdsc_automated",
    "hte_96well_reactor",
)
ALL_SBS_PLATE_ASSETS: tuple[str, ...] = (*BATCH1_SBS_PLATE_ASSETS, *BATCH2_SBS_PLATE_ASSETS)
ASSETS: tuple[str, ...] = ALL_SBS_PLATE_ASSETS

BATCH1_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType({
    "PositionOccupied": "The target SBS plate slot already holds a carrier.",
    "CarrierMissing": "The required SBS plate slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot does not belong to this Batch 1 SBS station.",
    "WrongFormat": "Only ANSI/SLAS SBS 96-well microplates (microplate_96) are accepted on this slot.",
    "DoorClosed": "The station door or motorized SBS tray is closed; call open_access first.",
    "DoorOpen": "The station door or motorized SBS tray is open; call close_access before running.",
    "DeviceBusy": "The station is currently executing an active job.",
    "DeviceFaulted": "The station is faulted; call recover first.",
    "NoActiveJob": "The station has no active job to cancel.",
    "InvalidParameter": "One or more station operation or method parameters are invalid.",
    "CommandRejected": "The requested operation is not permitted in the current station state.",
})


@dataclass(frozen=True)
class SBSPlateStationSpec:
    """Static public specification of one Wave S1 Batch 1 SBS-native instrument."""

    asset_id: str
    family: str
    label: str
    slot_formats: Mapping[str, tuple[str, ...]]
    required_run_slots: tuple[str, ...]
    access_field: str
    handoff_mode: str
    default_operation: str
    supported_operations: tuple[str, ...]
    default_duration_s: float
    default_parameters: Mapping[str, Any]
    capabilities: tuple[str, ...]


BATCH1_SBS_PLATE_SPECS: Mapping[str, SBSPlateStationSpec] = MappingProxyType({
    "unchained_sunscreen": SBSPlateStationSpec(
        asset_id="unchained_sunscreen",
        family="workcell",
        label="Unchained Labs Sunscreen LNP microfluidic formulation system",
        slot_formats=MappingProxyType({
            "source_plate": ("microplate_96",),
            "collection_plate": ("microplate_96",),
        }),
        required_run_slots=("collection_plate",),
        access_field="door_open",
        handoff_mode="front_hinged_door_sbs_deck",
        default_operation="formulate_lnp",
        supported_operations=("formulate_lnp",),
        default_duration_s=180.0,
        default_parameters=MappingProxyType({
            "tfr_ml_min": 12.0,
            "frr": 3.0,
            "collection_volume_ul": 400.0,
            "inline_dilution_factor": 1.0,
            "prime_cycles": 1,
        }),
        capabilities=("formulate_lnp",),
    ),
    "unchained_lunatic": SBSPlateStationSpec(
        asset_id="unchained_lunatic",
        family="biophysics",
        label="Unchained Labs Lunatic 96-well micro-volume UV/Vis spectrophotometer",
        slot_formats=MappingProxyType({
            "plate": ("microplate_96",),
        }),
        required_run_slots=("plate",),
        access_field="tray_open",
        handoff_mode="front_motorized_sbs_tray",
        default_operation="read_uv_vis",
        supported_operations=("read_uv_vis",),
        default_duration_s=300.0,
        default_parameters=MappingProxyType({
            "wavelength_nm": 260,
            "plate_mode": "high_dual_0.1_0.7mm",
            "sample_volume_ul": 2.0,
            "unmix_enabled": True,
        }),
        capabilities=("read_uv_vis",),
    ),
    "unchained_stunner": SBSPlateStationSpec(
        asset_id="unchained_stunner",
        family="biophysics",
        label="Unchained Labs Stunner 96-well UV/Vis and DLS/SLS nanoparticle analyzer",
        slot_formats=MappingProxyType({
            "plate": ("microplate_96",),
        }),
        required_run_slots=("plate",),
        access_field="tray_open",
        handoff_mode="front_motorized_sbs_tray",
        default_operation="read_uv_vis_dls",
        supported_operations=("read_uv_vis", "read_uv_vis_dls"),
        default_duration_s=600.0,
        default_parameters=MappingProxyType({
            "mode": "uv_vis_dls",
            "wavelength_nm": 260,
            "dls_acquisitions": 4,
            "acquisition_time_s": 5.0,
            "sample_volume_ul": 2.0,
        }),
        capabilities=("read_uv_vis", "read_uv_vis_dls"),
    ),
})

BATCH2_SBS_PLATE_SPECS: Mapping[str, SBSPlateStationSpec] = MappingProxyType({
    "unchained_aunty": SBSPlateStationSpec(
        asset_id="unchained_aunty",
        family="biophysics",
        label="Unchained Labs Aunty 96-well quartz-plate stability platform",
        slot_formats=MappingProxyType({
            "plate": ("microplate_96",),
        }),
        required_run_slots=("plate",),
        access_field="tray_open",
        handoff_mode="front_motorized_sbs_tray",
        default_operation="run_thermal_stability",
        supported_operations=("run_thermal_stability", "run_isothermal_stability"),
        default_duration_s=900.0,
        default_parameters=MappingProxyType({
            "start_temp_c": 25.0,
            "end_temp_c": 95.0,
            "ramp_rate_c_min": 1.0,
            "hold_minutes": 0.0,
            "dls_enabled": True,
            "sample_volume_ul": 8.0,
        }),
        capabilities=("run_thermal_stability", "run_isothermal_stability"),
    ),
    "malvern_peaqdsc_automated": SBSPlateStationSpec(
        asset_id="malvern_peaqdsc_automated",
        family="biophysics",
        label="Malvern MicroCal PEAQ-DSC Automated 6-plate capillary DSC",
        slot_formats=MappingProxyType({
            f"plate_{i}": ("microplate_96", "deepwell_96") for i in range(1, 7)
        }),
        required_run_slots=("plate_1",),
        access_field="door_open",
        handoff_mode="front_six_plate_sbs_autosampler",
        default_operation="run_dsc_plate",
        supported_operations=("run_dsc_plate",),
        default_duration_s=1200.0,
        default_parameters=MappingProxyType({
            "start_temp_c": 20.0,
            "end_temp_c": 110.0,
            "scan_rate_c_h": 60.0,
            "autosampler_temp_c": 10.0,
            "wash_cycles": 2,
        }),
        capabilities=("run_dsc_plate",),
    ),
    "hte_96well_reactor": SBSPlateStationSpec(
        asset_id="hte_96well_reactor",
        family="synthesis",
        label="Analytical Sales Para-dox 96-Well SBS parallel synthesis reactor",
        slot_formats=MappingProxyType({
            "reactor_block": ("microplate_96",),
        }),
        required_run_slots=("reactor_block",),
        access_field="door_open",
        handoff_mode="top_bolted_sbs_compression_lid",
        default_operation="run_parallel_reaction",
        supported_operations=("run_parallel_reaction",),
        default_duration_s=1800.0,
        default_parameters=MappingProxyType({
            "temperature_c": 80.0,
            "pressure_bar": 1.0,
            "stir_rpm": 500,
            "reaction_minutes": 60.0,
            "lid_sealed": True,
        }),
        capabilities=("run_parallel_reaction",),
    ),
})

ALL_SBS_PLATE_SPECS: Mapping[str, SBSPlateStationSpec] = MappingProxyType({
    **BATCH1_SBS_PLATE_SPECS,
    **BATCH2_SBS_PLATE_SPECS,
})


def load_sbs_plate_catalog(path: Path | None = None) -> dict[str, Any]:
    """Load and return the official 6-instrument SBS plate catalog TOML."""
    target = SBS_CATALOG_PATH if path is None else Path(path)
    with target.open("rb") as fh:
        data = tomllib.load(fh)
    if data.get("schema_version") != 1:
        raise ValueError(f"Expected schema_version = 1 in {target}")
    instruments = data.get("instruments")
    if not isinstance(instruments, Mapping):
        raise ValueError(f"Missing [instruments] table in {target}")
    return data


def load_batch1_staging_catalog(path: Path | None = None) -> dict[str, Any]:
    """Load and return the Batch 1 subset of the official SBS plate catalog TOML."""
    data = load_sbs_plate_catalog(path)
    if path is None:
        return {
            **data,
            "instruments": {
                k: v for k, v in data["instruments"].items() if k in BATCH1_SBS_PLATE_SPECS
            },
        }
    return data


def load_batch2_staging_catalog(path: Path | None = None) -> dict[str, Any]:
    """Load and return the Batch 2 subset of the official SBS plate catalog TOML."""
    data = load_sbs_plate_catalog(path)
    if path is None:
        return {
            **data,
            "instruments": {
                k: v for k, v in data["instruments"].items() if k in BATCH2_SBS_PLATE_SPECS
            },
        }
    return data


def sbs_plate_catalog_entry(asset: str) -> dict[str, Any]:
    """Return a deep copy of one Batch 1 or Batch 2 instrument entry from the official catalog."""
    if asset in ALL_SBS_PLATE_SPECS:
        return deepcopy(load_sbs_plate_catalog()["instruments"][asset])
    raise KeyError(f"Unknown SBS plate Batch 1/2 asset {asset!r}")


def batch1_catalog_entry(asset: str) -> dict[str, Any]:
    """Return a deep copy of one Batch 1 instrument entry from the official catalog."""
    if asset not in BATCH1_SBS_PLATE_SPECS:
        raise KeyError(f"Unknown Wave S1 Batch 1 asset {asset!r}")
    return deepcopy(load_sbs_plate_catalog()["instruments"][asset])


def manual(asset: str) -> dict[str, Any]:
    """Return the agent-visible manual dictionary for a Batch 1 or Batch 2 SBS instrument."""
    entry = sbs_plate_catalog_entry(asset)
    raw_manual = entry.get("manual", {})
    return {
        "asset": asset,
        "label": entry.get("label", ""),
        "purpose": str(raw_manual.get("purpose", "")),
        "principle": str(raw_manual.get("principle", "")),
        "parameters": deepcopy(entry.get("parameters", {})),
        "specifications": deepcopy(entry.get("specifications", {})),
        "official_ops": deepcopy(entry.get("official_ops", {})),
    }


def manual_text(asset: str) -> str:
    """Return a plain-text summary manual for a Batch 1 SBS instrument."""
    info = manual(asset)
    return f"{info['label']} ({asset}): {info['purpose']} {info['principle']}".strip()


def _require_nonempty_str(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _plain_public_copy(value: Any, *, path: str = "public") -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_plain_public_copy(item, path=f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, tuple):
        return tuple(_plain_public_copy(item, path=f"{path}[{i}]") for i, item in enumerate(value))
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f"{path} keys must be strings")
            out[k] = _plain_public_copy(v, path=f"{path}.{k}")
        return out
    raise TypeError(f"{path} only accepts plain JSON-safe values, got {type(value).__name__}")


def _copy_hidden_dict(value: Mapping[str, Any] | None, *, name: str = "hidden_meta") -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping or None")
    for k in value:
        if not isinstance(k, str):
            raise ValueError(f"{name} keys must be strings")
    return deepcopy(dict(value))


def _check_finite_range(value: Any, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise SBSPlateStationError("InvalidParameter", f"{name} must be a finite number", f"pass {lo}..{hi}")
    fval = float(value)
    if not (lo <= fval <= hi):
        raise SBSPlateStationError("InvalidParameter", f"{name}={fval} out of range [{lo}, {hi}]", f"use [{lo}, {hi}]")
    return fval


class SBSPlateStationError(DeviceFault):
    """Declared S2-safe refusal for Batch 1 SBS-native unified station adapters."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in BATCH1_DECLARED_ERRORS:
            raise AssertionError(f"undeclared Batch 1 station error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


@dataclass
class _ActiveSBSJob:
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
    wells: tuple[str, ...] | None
    fault_us: int | None = None
    fault_code: str | None = None
    settled: bool = False


class WorldSBSPlateStationAdapter:
    """Unified ``LabWorld`` adapter for Wave S1 Batch 1 SBS-native instruments.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, and ``EventDrivenDevice``.
    """

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = 22.0,
        faults: Mapping[int, str] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        key = _require_nonempty_str(asset_id, name="asset_id")
        if key not in ALL_SBS_PLATE_SPECS:
            raise ValueError(f"Unknown Batch 1/2 SBS plate asset_id {key!r}")
        self._spec = ALL_SBS_PLATE_SPECS[key]
        self._asset_id = key
        self._device_id = _require_nonempty_str(device_id or key, name="device_id")
        self._slot_ids = tuple(self._spec.slot_formats.keys())
        self._seed = int(seed)
        self._ambient_c = float(ambient_c)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._access_open: bool = False
        self._settings: dict[str, Any] = dict(self._spec.default_parameters)
        self._public_meta: dict[str, Any] = (
            _plain_public_copy(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_dict(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )
        self._fault_schedule: dict[int, str] = {int(k): str(v) for k, v in (faults or {}).items()}
        self._capabilities: dict[str, SlotCapability] = {
            sid: SlotCapability(
                slot_id=sid,
                accepted_formats=formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=True,
                access_field=self._spec.access_field,
                description=f"{self._spec.label} SBS slot {sid}",
            )
            for sid, formats in self._spec.slot_formats.items()
        }
        self._positions: dict[str, str | None] = {sid: None for sid in self._slot_ids}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveSBSJob | None = None
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}

        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        return Conditions(temperature_c=self._ambient_c, relative_humidity=0.45)

    # ------------------------------------------------------------------ attachment & properties

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SBSPlateStationError(
                "CommandRejected",
                f"Station {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SBSPlateStationError(
                    "CommandRejected",
                    f"World already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, sid) for sid in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._current_conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise SBSPlateStationError(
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
            return self._spec.required_run_slots[0]
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise SBSPlateStationError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self._slot_ids)}",
            )
        return slot_id

    def carrier_at(self, slot_id: str | None = None) -> str | None:
        sid = self._resolve_slot_id(slot_id)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, sid))
        return self._positions[sid]

    # ------------------------------------------------------------------ access & slot guards

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = True
        return {
            "device_id": self._device_id,
            "access_field": self._spec.access_field,
            "access_open": True,
            self._spec.access_field: True,
        }

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = False
        return {
            "device_id": self._device_id,
            "access_field": self._spec.access_field,
            "access_open": False,
            self._spec.access_field: False,
        }

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.format not in cap.accepted_formats:
            raise SBSPlateStationError(
                "WrongFormat",
                f"{self._device_id}.{sid} does not accept format {carrier.format!r}",
                f"use one of {', '.join(cap.accepted_formats)}",
            )
        if self._state == "faulted":
            raise SBSPlateStationError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if not self._access_open:
            raise SBSPlateStationError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        if self._positions[sid] is not None:
            raise SBSPlateStationError(
                "PositionOccupied", f"{self._device_id}.{sid} holds {self._positions[sid]}", "unload first"
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        if self._positions[sid] is None:
            raise SBSPlateStationError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        if self._positions[sid] != carrier.carrier_id:
            raise SBSPlateStationError(
                "CarrierMissing",
                f"{self._device_id}.{sid} holds {self._positions[sid]}, not {carrier.carrier_id}",
                "refresh carrier location",
            )
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if not self._access_open:
            raise SBSPlateStationError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        sid = self._resolve_slot_id(position)
        desc = CarrierDescriptor.from_carrier(carrier) if isinstance(carrier, Carrier) else carrier
        self.check_load(sid, desc)
        self._positions[sid] = desc.carrier_id
        return desc.carrier_id

    def remove(self, position: str) -> str:
        sid = self._resolve_slot_id(position)
        occupant = self._positions[sid]
        if occupant is None:
            raise SBSPlateStationError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if not self._access_open:
            raise SBSPlateStationError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        self._positions[sid] = None
        return occupant

    def load_carrier(self, carrier_id: str, slot_id: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if not self._access_open:
            raise SBSPlateStationError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        return world.move_carrier(carrier_id, (self._device_id, sid))

    def unload_carrier(
        self, target: SlotKey | str, slot_id: str | None = None, target_slot: str | None = None
    ) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if not self._access_open:
            raise SBSPlateStationError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise SBSPlateStationError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        return world.move_carrier(cid, target, target_slot, expected_source=(self._device_id, sid))

    # ------------------------------------------------------------------ parameters & operations

    def set_parameters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if not isinstance(params, Mapping) or not params:
            raise SBSPlateStationError("InvalidParameter", "params must be a non-empty mapping", "pass key-value pairs")
        allowed = set(self._spec.default_parameters)
        unknown = sorted(set(params) - allowed)
        if unknown:
            raise SBSPlateStationError(
                "InvalidParameter",
                f"Unknown parameters for {self._asset_id}: {', '.join(unknown)}",
                f"use keys from {', '.join(sorted(allowed))}",
            )
        updated = dict(self._settings)
        for key, raw in params.items():
            if self._asset_id == "unchained_sunscreen":
                if key == "tfr_ml_min":
                    updated[key] = _check_finite_range(raw, key, 0.1, 30.0)
                elif key == "frr":
                    updated[key] = _check_finite_range(raw, key, 1.0, 5.0)
                elif key == "collection_volume_ul":
                    updated[key] = _check_finite_range(raw, key, 200.0, 2000.0)
                elif key == "inline_dilution_factor":
                    updated[key] = _check_finite_range(raw, key, 1.0, 10.0)
                elif key == "prime_cycles":
                    if type(raw) is not int or not (0 <= raw <= 5):
                        raise SBSPlateStationError("InvalidParameter", "prime_cycles must be an int in 0..5", "use 0..5")
                    updated[key] = raw
            elif self._asset_id == "unchained_lunatic":
                if key == "wavelength_nm":
                    updated[key] = int(round(_check_finite_range(raw, key, 230.0, 750.0)))
                elif key == "plate_mode":
                    if raw not in ("standard_0.5mm", "high_dual_0.1_0.7mm"):
                        raise SBSPlateStationError(
                            "InvalidParameter",
                            f"Invalid plate_mode {raw!r}",
                            "use 'standard_0.5mm' or 'high_dual_0.1_0.7mm'",
                        )
                    updated[key] = raw
                elif key == "sample_volume_ul":
                    updated[key] = _check_finite_range(raw, key, 1.5, 5.0)
                elif key == "unmix_enabled":
                    if type(raw) is not bool:
                        raise SBSPlateStationError("InvalidParameter", "unmix_enabled must be a bool", "use true/false")
                    updated[key] = raw
            elif self._asset_id == "unchained_stunner":
                if key == "mode":
                    if raw not in ("uv_vis", "uv_vis_dls"):
                        raise SBSPlateStationError("InvalidParameter", f"Invalid mode {raw!r}", "use 'uv_vis' or 'uv_vis_dls'")
                    updated[key] = raw
                elif key == "wavelength_nm":
                    updated[key] = int(round(_check_finite_range(raw, key, 230.0, 750.0)))
                elif key == "dls_acquisitions":
                    if type(raw) is not int or not (1 <= raw <= 20):
                        raise SBSPlateStationError("InvalidParameter", "dls_acquisitions must be an int in 1..20", "use 1..20")
                    updated[key] = raw
                elif key == "acquisition_time_s":
                    updated[key] = _check_finite_range(raw, key, 1.0, 30.0)
                elif key == "sample_volume_ul":
                    updated[key] = _check_finite_range(raw, key, 1.5, 5.0)
            elif self._asset_id == "unchained_aunty":
                if key in ("start_temp_c", "end_temp_c"):
                    updated[key] = _check_finite_range(raw, key, 15.0, 95.0)
                elif key == "ramp_rate_c_min":
                    updated[key] = _check_finite_range(raw, key, 0.1, 10.0)
                elif key == "hold_minutes":
                    updated[key] = _check_finite_range(raw, key, 0.0, 1440.0)
                elif key == "dls_enabled":
                    if type(raw) is not bool:
                        raise SBSPlateStationError("InvalidParameter", "dls_enabled must be a bool", "use true/false")
                    updated[key] = raw
                elif key == "sample_volume_ul":
                    updated[key] = _check_finite_range(raw, key, 4.0, 20.0)
            elif self._asset_id == "malvern_peaqdsc_automated":
                if key in ("start_temp_c", "end_temp_c"):
                    updated[key] = _check_finite_range(raw, key, 2.0, 130.0)
                elif key == "scan_rate_c_h":
                    updated[key] = _check_finite_range(raw, key, 1.0, 240.0)
                elif key == "autosampler_temp_c":
                    updated[key] = _check_finite_range(raw, key, 4.0, 40.0)
                elif key == "wash_cycles":
                    if type(raw) is not int or not (1 <= raw <= 10):
                        raise SBSPlateStationError("InvalidParameter", "wash_cycles must be an int in 1..10", "use 1..10")
                    updated[key] = raw
            elif self._asset_id == "hte_96well_reactor":
                if key == "temperature_c":
                    updated[key] = _check_finite_range(raw, key, -78.0, 180.0)
                elif key == "pressure_bar":
                    updated[key] = _check_finite_range(raw, key, 0.1, 50.0)
                elif key == "stir_rpm":
                    if type(raw) is not int or not (0 <= raw <= 1500):
                        raise SBSPlateStationError("InvalidParameter", "stir_rpm must be an int in 0..1500", "use 0..1500")
                    updated[key] = raw
                elif key == "reaction_minutes":
                    updated[key] = _check_finite_range(raw, key, 1.0, 2880.0)
                elif key == "lid_sealed":
                    if type(raw) is not bool:
                        raise SBSPlateStationError("InvalidParameter", "lid_sealed must be a bool", "use true/false")
                    updated[key] = raw
        if self._asset_id in ("unchained_aunty", "malvern_peaqdsc_automated"):
            if float(updated["end_temp_c"]) <= float(updated["start_temp_c"]):
                raise SBSPlateStationError(
                    "InvalidParameter",
                    f"end_temp_c ({updated['end_temp_c']}) must exceed start_temp_c ({updated['start_temp_c']})",
                    "set end_temp_c > start_temp_c",
                )
        self._settings = updated
        return {"device_id": self._device_id, "asset_id": self._asset_id, "settings": deepcopy(self._settings)}

    def start_operation(
        self,
        operation: str | None = None,
        *,
        op: str | None = None,
        slot_id: str | None = None,
        duration_s: float | None = None,
        wells: Sequence[str] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Admit a timed Batch 1 SBS operation on ``LabWorld``'s shared scheduler."""
        world = self._require_world()
        chosen_op = operation or op or self._spec.default_operation
        chosen_op = _require_nonempty_str(chosen_op, name="operation")
        if chosen_op not in self._spec.supported_operations:
            raise SBSPlateStationError(
                "InvalidParameter",
                f"{self._asset_id} does not support operation {chosen_op!r}",
                f"use one of {', '.join(self._spec.supported_operations)}",
            )
        if self._state == "faulted":
            raise SBSPlateStationError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise SBSPlateStationError("DeviceBusy", f"{self._device_id} is already running", "wait or cancel first")
        if self._access_open:
            raise SBSPlateStationError(
                "DoorOpen", f"{self._device_id} access is open", "call close_access before starting"
            )
        sid = self._resolve_slot_id(slot_id)
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise SBSPlateStationError(
                "CarrierMissing", f"{self._device_id}.{sid} has no seated microplate_96", "load a 96-well plate first"
            )
        dur = self._spec.default_duration_s if duration_s is None else duration_s
        if isinstance(dur, bool) or not isinstance(dur, (int, float)) or not isfinite(dur) or dur <= 0:
            raise SBSPlateStationError("InvalidParameter", f"invalid duration_s {dur!r}", "pass a positive number")
        if params:
            self.set_parameters(params)
        well_tuple: tuple[str, ...] | None = None
        if wells is not None:
            if isinstance(wells, (str, bytes)) or not isinstance(wells, Sequence):
                raise SBSPlateStationError("InvalidParameter", "wells must be a list of well IDs", "pass e.g. ['A1']")
            well_tuple = tuple(_require_nonempty_str(w, name="well") for w in wells)

        dur_us = seconds_to_us(float(dur), name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise SBSPlateStationError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter duration_s")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)

        self._job_seq += 1
        jid = f"{self._device_id}/{chosen_op}-{self._job_seq}"
        fault_code = self._fault_schedule.get(self._job_seq)
        fault_us = min(deadline_us, started_us + max(1, dur_us // 2)) if fault_code is not None else None
        ctx = _ActiveSBSJob(
            job_id=jid,
            op=chosen_op,
            slot_id=sid,
            carrier_id=cid,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            params=deepcopy(self._settings),
            wells=well_tuple,
            fault_us=fault_us,
            fault_code=fault_code,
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
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": chosen_op, "slot_id": sid},
            phases=phases,
        )
        receipt = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(receipt)
        self._job_ledger[jid] = {**deepcopy(receipt), "truth": {}}
        return receipt

    def _build_receipt(
        self,
        ctx: _ActiveSBSJob,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        result: dict[str, Any] | None,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        fin_s = us_to_seconds(finished_us) if finished_us is not None else None
        el_us = (finished_us - ctx.started_us) if finished_us is not None else None
        return _plain_public_copy(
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
            path=f"sbs_plate_station.{self._device_id}.receipt",
        )

    def _compute_public_result(self, ctx: _ActiveSBSJob, used_s: float) -> tuple[dict[str, Any], dict[str, Any]]:
        world = self._world
        pub: dict[str, Any] = {
            "op": ctx.op,
            "slot_id": ctx.slot_id,
            "carrier_id": ctx.carrier_id,
            "elapsed_s": round(used_s, 3),
        }
        hid: dict[str, Any] = {"settings_used": deepcopy(ctx.params)}
        if world is None or not world.has_carrier(ctx.carrier_id):
            return pub, hid

        carrier = world.get_carrier(ctx.carrier_id)
        settled_view = world.clock.view(carrier.plate)
        target_wells = sorted(ctx.wells) if ctx.wells is not None else sorted(settled_view.keys())

        if self._asset_id == "unchained_sunscreen":
            tfr = float(ctx.params["tfr_ml_min"])
            frr = float(ctx.params["frr"])
            col_ul = float(ctx.params["collection_volume_ul"])
            # Deterministic uncalibrated nominal sizing heuristic for Wave S1 routing verification.
            digest = sha256(f"{self._seed}:{self._device_id}:{ctx.job_id}:{tfr}:{frr}".encode()).digest()
            rng = Random(int.from_bytes(digest[:8], "big"))
            est_size_nm = round(max(40.0, min(200.0, 125.0 - 2.2 * tfr - 4.5 * frr + rng.gauss(0.0, 1.5))), 2)
            est_pdi = round(max(0.03, min(0.35, 0.08 + 0.002 * abs(tfr - 12.0) + rng.gauss(0.0, 0.006))), 4)
            pub.update({
                "formulations_count": max(1, len(target_wells)),
                "tfr_ml_min": tfr,
                "frr": frr,
                "collection_volume_ul": col_ul,
                "estimated_z_average_nm": est_size_nm,
                "estimated_pdi": est_pdi,
                "physics_evidence": "uncalibrated_physics",
            })
            hid["source_plate_id"] = self.carrier_at("source_plate")
            return pub, hid

        if self._asset_id == "unchained_aunty":
            start_c = float(ctx.params["start_temp_c"])
            end_c = float(ctx.params["end_temp_c"])
            ramp = float(ctx.params["ramp_rate_c_min"])
            digest = sha256(f"{self._seed}:{self._device_id}:{ctx.job_id}:{start_c}:{end_c}:{ramp}".encode()).digest()
            rng = Random(int.from_bytes(digest[:8], "big"))
            tm_c = round(max(start_c + 5.0, min(end_c - 3.0, 64.5 + rng.gauss(0.0, 0.6))), 2)
            tonset_c = round(tm_c - 6.2 + rng.gauss(0.0, 0.3), 2)
            tagg_c = round(tm_c + 1.8 + rng.gauss(0.0, 0.4), 2)
            pub.update({
                "wells_measured": max(1, len(target_wells)),
                "start_temp_c": start_c,
                "end_temp_c": end_c,
                "ramp_rate_c_min": ramp,
                "tm_mean_c": tm_c,
                "tonset_mean_c": tonset_c,
                "tagg_mean_c": tagg_c,
                "physics_evidence": "uncalibrated_physics",
            })
            if ctx.params.get("dls_enabled", True):
                pub["dls_laser_nm"] = 660
                pub["z_average_mean_nm"] = round(max(1.0, 11.4 + rng.gauss(0.0, 0.4)), 2)
            return pub, hid

        if self._asset_id == "malvern_peaqdsc_automated":
            start_c = float(ctx.params["start_temp_c"])
            end_c = float(ctx.params["end_temp_c"])
            rate_c_h = float(ctx.params["scan_rate_c_h"])
            digest = sha256(f"{self._seed}:{self._device_id}:{ctx.job_id}:{start_c}:{end_c}:{rate_c_h}".encode()).digest()
            rng = Random(int.from_bytes(digest[:8], "big"))
            tm_c = round(max(start_c + 5.0, min(end_c - 3.0, 68.2 + rng.gauss(0.0, 0.4))), 2)
            pub.update({
                "wells_measured": max(1, len(target_wells)),
                "start_temp_c": start_c,
                "end_temp_c": end_c,
                "scan_rate_c_h": rate_c_h,
                "autosampler_temp_c": float(ctx.params["autosampler_temp_c"]),
                "tm_mean_c": tm_c,
                "tonset_mean_c": round(tm_c - 7.1 + rng.gauss(0.0, 0.2), 2),
                "delta_h_mean_kcal_mol": round(112.0 + rng.gauss(0.0, 2.5), 2),
                "physics_evidence": "uncalibrated_physics",
            })
            return pub, hid

        if self._asset_id == "hte_96well_reactor":
            temp_c = float(ctx.params["temperature_c"])
            pres_bar = float(ctx.params["pressure_bar"])
            rpm = int(ctx.params["stir_rpm"])
            digest = sha256(f"{self._seed}:{self._device_id}:{ctx.job_id}:{temp_c}:{pres_bar}:{rpm}".encode()).digest()
            rng = Random(int.from_bytes(digest[:8], "big"))
            conv = round(max(5.0, min(99.5, 62.0 + 0.25 * max(0.0, temp_c - 20.0) + rng.gauss(0.0, 1.8))), 2)
            pub.update({
                "wells_reacted": max(1, len(target_wells)),
                "temperature_c": temp_c,
                "pressure_bar": pres_bar,
                "stir_rpm": rpm,
                "lid_sealed": bool(ctx.params["lid_sealed"]),
                "conversion_mean_pct": conv,
                "physics_evidence": "uncalibrated_physics",
            })
            return pub, hid

        readings: dict[str, dict[str, Any]] = {}
        od_values: list[float] = []
        size_values: list[float] = []
        pdi_values: list[float] = []
        wl = int(ctx.params.get("wavelength_nm", 260))
        path_mm = 0.5 if ctx.params.get("plate_mode") == "standard_0.5mm" else 0.7

        for wn in target_wells:
            w = settled_view.get(wn)
            vol = float(w.volume_ul) if w is not None else 0.0
            solute = float(w.dye_nmol) + sum(float(item.amount) for item in w.components.values()) if w is not None else 0.0
            conc_proxy = solute / max(vol, 1.0) if vol > 0.0 else 0.0
            digest = sha256(f"{self._seed}:{self._device_id}:{ctx.job_id}:{wn}:{wl}".encode()).digest()
            rng = Random(int.from_bytes(digest[:8], "big"))
            od_10mm = round(max(0.0, min(275.0, conc_proxy * 0.45 + max(0.0, rng.gauss(0.002, 0.0005)))), 4)
            od_values.append(od_10mm)
            entry: dict[str, Any] = {
                "absorbance_10mm_od": od_10mm,
                "pathlength_mm": path_mm,
                "sufficient_volume": vol >= 2.0,
            }
            if self._asset_id == "unchained_stunner" and ctx.op == "read_uv_vis_dls":
                z_avg = round(max(0.3, min(1000.0, 78.0 + min(40.0, conc_proxy * 0.8) + rng.gauss(0.0, 1.2))), 2)
                pdi = round(max(0.02, min(0.6, 0.09 + rng.gauss(0.0, 0.008))), 4)
                entry["z_average_nm"] = z_avg
                entry["pdi"] = pdi
                size_values.append(z_avg)
                pdi_values.append(pdi)
            readings[wn] = entry

        pub.update({
            "wavelength_nm": wl,
            "wells_measured": len(readings),
            "absorbance_mean_od": round(sum(od_values) / len(od_values), 4) if od_values else 0.0,
            "well_readings": readings,
        })
        if size_values:
            pub["dls_laser_nm"] = 660
            pub["z_average_mean_nm"] = round(sum(size_values) / len(size_values), 2)
            pub["pdi_mean"] = round(sum(pdi_values) / len(pdi_values), 4)
        return pub, hid

    def _settle_ctx(
        self,
        ctx: _ActiveSBSJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        used_s = max(0.0, min(ctx.planned_duration_s, us_to_seconds(finished_us - ctx.started_us)))
        pub_res: dict[str, Any] | None = None
        hid_truth: dict[str, Any] = {}
        if status != "failed":
            pub_res, hid_truth = self._compute_public_result(ctx, used_s)
        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, us_to_seconds(finished_us))
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or "readout_failed"
        else:
            self._state = "idle"
            self._fault_code = None
        receipt = self._build_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=None if status == "failed" else pub_res,
            finished_us=finished_us,
            error=error,
        )
        self._public_jobs[ctx.job_id] = deepcopy(receipt)
        self._job_ledger[ctx.job_id] = {**deepcopy(receipt), "truth": hid_truth}
        return receipt

    def _make_fault_cb(self, ctx: _ActiveSBSJob) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _cb(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_job is not ctx:
                return None
            rec = self._settle_ctx(ctx, status="failed", finished_us=phase_us, error=ctx.fault_code or "readout_failed")
            return SettlementOutcome(status="failed", result=rec)

        return _cb

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise SBSPlateStationError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise SBSPlateStationError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise SBSPlateStationError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SBSPlateStationError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise SBSPlateStationError("CommandRejected", f"unknown job_id {job_id!r}", "use an active/completed job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def inspect(self) -> dict[str, Any]:
        confirmed = {sid: self.carrier_at(sid) for sid in self._slot_ids}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "family": self._spec.family,
            "label": self._spec.label,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_names": list(self._slot_ids),
            "confirmed_positions": confirmed,
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "settings": deepcopy(self._settings),
            "handoff_mode": self._spec.handoff_mode,
            self._spec.access_field: self._access_open,
            "public_meta": deepcopy(self._public_meta),
        }
        return _plain_public_copy(view, path=f"sbs_plate_station.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "seed": self._seed,
                "physical_positions": dict(self._positions),
                "fault_schedule": {str(k): v for k, v in self._fault_schedule.items()},
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


def attach_sbs_plate_device(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    faults: Mapping[int, str] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldSBSPlateStationAdapter:
    """Instantiate and register a Wave S1 Batch 1 SBS-native adapter on ``world``."""
    return WorldSBSPlateStationAdapter(
        asset_id,
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        faults=faults,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


SBS_FOOTPRINT_ACCEPTED_FORMATS: tuple[str, ...] = (
    "microplate_96",
    "microplate_384",
    "halfarea_96",
    "deepwell_96",
    "echo_384pp",
    "echo_384ldv",
    "microplate_1536",
    "kf_96_deep_well",
    "sbs_vial_rack_48",
    "sbs_tube_rack_24",
    "sbs_pan_tray",
)
_SBS_MOVER_SLOT_IDS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "maglev_line": ("shuttle",),
    "planar_motor_platform": ("mover_1", "mover_2"),
    "pf400_z750": ("gripper",),
    "pf400_z1160": ("gripper",),
    "pf400_ext_z1160": ("gripper",),
})
_UNFILTERED_FALLBACK_FORMATS: tuple[str, ...] = (
    *SBS_FOOTPRINT_ACCEPTED_FORMATS,
    "vial_2ml",
    "stability_vial",
    "screw_cap_tube",
    "tzero_hermetic_pan",
    "tga_pan",
)


class WorldSBSMoverAdapter:
    """Opt-in unified ``LabWorld`` mover adapter enforcing ``footprint == 'sbs'`` on handoff."""

    def __init__(
        self,
        asset_id: str,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        ambient_c: float = 22.0,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        key = _require_nonempty_str(asset_id, name="asset_id")
        if key not in _SBS_MOVER_SLOT_IDS:
            raise ValueError(f"Unsupported SBS mover asset_id {key!r}")
        self._asset_id = key
        self._device_id = _require_nonempty_str(device_id or key, name="device_id")
        self._slot_ids = _SBS_MOVER_SLOT_IDS[key]
        self._ambient_c = float(ambient_c)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._positions: dict[str, str | None] = {sid: None for sid in self._slot_ids}
        self._public_meta = (
            _plain_public_copy(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._public_meta.setdefault(_tc.SBS_FOOTPRINT_OPT_IN_PARAMETER, True)
        self._hidden_meta = _copy_hidden_dict(hidden_meta, name=f"devices.{self._device_id}.hidden_meta")
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        return Conditions(temperature_c=self._ambient_c, relative_humidity=0.45)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise SBSPlateStationError(
                    "CommandRejected", f"Device {self._device_id!r} already exists", "choose a distinct device_id"
                )
            slot_keys = tuple((self._device_id, sid) for sid in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._current_conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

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
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(dict(self._positions))

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        accepted = SBS_FOOTPRINT_ACCEPTED_FORMATS if _tc.SBS_FOOTPRINT_GUARD_ENABLED else _UNFILTERED_FALLBACK_FORMATS
        return tuple(
            SlotCapability(
                slot_id=sid,
                accepted_formats=accepted,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                access_field="access_open",
                description=f"{self._asset_id} SBS-enforced mover slot {sid}",
            )
            for sid in self._slot_ids
        )

    def _resolve_slot_id(self, slot_id: str | None) -> str:
        sid = self._slot_ids[0] if slot_id is None else slot_id
        if sid not in self._positions:
            raise SBSPlateStationError("PositionUnknown", f"{self._device_id} has no slot {sid!r}", "use a valid slot")
        return sid

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        try:
            _tc.require_sbs_footprint(
                {"device": self._device_id, "parameters": {_tc.SBS_FOOTPRINT_OPT_IN_PARAMETER: True}},
                {"id": carrier.carrier_id, "format": carrier.format},
            )
        except StationFault as exc:
            raise SBSPlateStationError(exc.error_id, str(exc), exc.fix) from None
        if self._state == "faulted":
            raise SBSPlateStationError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._positions[sid] is not None:
            raise SBSPlateStationError("PositionOccupied", f"{self._device_id}.{sid} is occupied", "unload first")

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        if self._positions[sid] != carrier.carrier_id:
            raise SBSPlateStationError("CarrierMissing", f"{self._device_id}.{sid} does not hold {carrier.carrier_id}", "check location")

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
            raise SBSPlateStationError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        self._positions[sid] = None
        return occ

    def open_access(self) -> dict[str, Any]:
        return {"device_id": self._device_id, "access_open": True}

    def close_access(self) -> dict[str, Any]:
        return {"device_id": self._device_id, "access_open": False}

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise SBSPlateStationError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def next_deadline_s(self) -> float | None:
        return None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def inspect(self) -> dict[str, Any]:
        confirmed = {
            sid: (self._world.occupant((self._device_id, sid)) if self.attached and self._world is not None else self._positions[sid])
            for sid in self._slot_ids
        }
        return _plain_public_copy(
            {
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "state": self._state,
                "attached": self.attached,
                "slot_names": list(self._slot_ids),
                "confirmed_positions": confirmed,
                "require_sbs_footprint": True,
                "required_footprint": _tc.SBS_REQUIRED_FOOTPRINT,
                "fault_code": self._fault_code,
                "public_meta": deepcopy(self._public_meta),
            },
            path=f"sbs_mover.{self._device_id}.inspect",
        )

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
            },
        }


def attach_sbs_mover_device(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    ambient_c: float = 22.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldSBSMoverAdapter:
    """Instantiate and register an opt-in SBS-enforcing mover adapter on ``world``."""
    return WorldSBSMoverAdapter(
        asset_id,
        device_id=device_id,
        world=world,
        ambient_c=ambient_c,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def _preview_zero_costs(_values: Mapping[str, Any]) -> dict[str, Any]:
    return {}


def _preview_no_arguments(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
    return {}


def _apply_preview_get_status(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    asset = session.workcell.devices[device]["asset"]
    return {
        "asset": asset,
        "state": "preview",
        "display_only": True,
        "status": "This asset is available for preview queries.",
    }


_PREVIEW_GET_STATUS = StationAction(
    name="get_status",
    description="Query the public preview status of this SBS plate instrument.",
    synchronous=True,
    needs_plate=False,
    allow_faulted=True,
    arguments=_preview_no_arguments,
    costs=_preview_zero_costs,
    duration=None,
    apply=_apply_preview_get_status,
    preconditions="Opt-in legacy workcell query mode enabled via cli_enabled = true.",
    returns={
        "asset": {"description": "registered catalog asset ID"},
        "state": {"description": "preview device state"},
        "display_only": {"description": "whether this legacy workcell registration is read-only"},
        "status": {"description": "human-readable preview status text"},
    },
)


for _asset_id, _spec in ALL_SBS_PLATE_SPECS.items():
    _access_name = "door" if _spec.access_field == "door_open" else "tray"
    _access_flag = f"{_access_name}_open"
    register(Station(
        _asset_id,
        actions={"get_status": _PREVIEW_GET_STATUS},
        explicit_only=False,
        layout_opt_in=True,
        access=_access_name,
        settings=(),
        recoverable=False,
        catalog_entry=lambda _aid=_asset_id: sbs_plate_catalog_entry(_aid),
        manual=lambda _catalog, _aid=_asset_id: manual(_aid),
        public_state=lambda _obj, _aid=_asset_id, _flag=_access_flag: {
            "asset": _aid,
            "state": "preview",
            "display_only": True,
            _flag: False,
        },
    ))


__all__ = [
    "ALL_SBS_PLATE_ASSETS",
    "ALL_SBS_PLATE_SPECS",
    "ASSETS",
    "BATCH1_DECLARED_ERRORS",
    "BATCH1_SBS_PLATE_ASSETS",
    "BATCH1_SBS_PLATE_SPECS",
    "BATCH2_SBS_PLATE_ASSETS",
    "BATCH2_SBS_PLATE_SPECS",
    "SBS_FOOTPRINT_ACCEPTED_FORMATS",
    "SBSPlateStationError",
    "SBSPlateStationSpec",
    "STAGING_CATALOG_BATCH2_PATH",
    "STAGING_CATALOG_PATH",
    "WorldSBSMoverAdapter",
    "WorldSBSPlateStationAdapter",
    "attach_sbs_mover_device",
    "attach_sbs_plate_device",
    "batch1_catalog_entry",
    "load_batch1_staging_catalog",
    "load_batch2_staging_catalog",
    "manual",
    "manual_text",
    "sbs_plate_catalog_entry",
]
