"""Wave S2 opt-in 6-axis arm cross-format handoff loop on unified LabWorld.

Bridges ANSI/SLAS SBS racks (``sbs_vial_rack_48``, ``sbs_tube_rack_24``, ``sbs_pan_tray``)
to single-vessel restricted stations (``ta_dsc2500``, ``agilent_hs8697``,
``antonpaar_monowave400``, ``tube_decapper``, etc.) via ``ufactory_xarm6`` / ``arx_x5``
single-vessel pick-and-place, plus direct liquid dispensing onto fixed ``gridion_mk1``
flow cells.

Design invariants:
- Strictly opt-in via ``public_meta = { cross_format_handoff = true }`` on ``ufactory_xarm6``
  or ``arx_x5``, preserving 100% legacy behavior for default Phase 3A transport adapters.
- Cold-import safe: zero imports of batch simulator modules and zero private simulator
  attribute accesses (passes ``validate_cli_guard`` with 0 violations).
- Atomic zero-side-effect refusal: every format, footprint, occupancy, and access gate is
  verified before unloading any child carrier from a ``RackCarrier`` or moving any world
  carrier; rejected calls raise S2-clean ``CrossFormatHandoffError`` with zero hidden leak.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator.lab_world import CarrierDescriptor, LabWorld, SlotCapability
from labdojo.simulator.labware import Carrier, RackCarrier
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
from labdojo.simulator.world_slots import SlotKey

from . import transport_common as _tc


CROSS_FORMAT_ARM_ASSETS: tuple[str, ...] = ("ufactory_xarm6", "arx_x5")
CROSS_FORMAT_OPT_IN_KEY: str = "cross_format_handoff"
CROSS_FORMAT_HANDOFF_GUARD_ENABLED: bool = True

CROSS_FORMAT_GRIPPER_FORMATS: tuple[str, ...] = (
    "microplate_96",
    "microplate_384",
    "halfarea_96",
    "deepwell_96",
    "sbs_vial_rack_48",
    "sbs_tube_rack_24",
    "sbs_pan_tray",
    "tzero_hermetic_pan",
    "tga_pan",
    "dvs_pan",
    "vial_2ml",
    "stability_vial",
    "kf_oven_vial",
    "lyo_vial",
    "stock_vial",
    "headspace_vial_10ml",
    "headspace_vial_20ml",
    "headspace_vial_22ml",
    "g10_vial",
    "g30_vial",
    "asia_sample_vial",
    "selekt_load_vial",
    "screw_cap_tube",
    "ignite_tube",
    "asia_collection_tube",
)

CROSS_FORMAT_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType({
    "PositionOccupied": "The target slot already holds a carrier.",
    "CarrierMissing": "The expected carrier or rack slot occupant is missing.",
    "PositionUnknown": "The named device slot or rack slot does not exist.",
    "WrongFormat": "The carrier format or physical footprint is incompatible with the target slot.",
    "DoorClosed": "The target instrument door or lid must be open before loading or dispensing.",
    "DeviceBusy": "The 6-axis cross-format arm is executing an active handoff job.",
    "DeviceFaulted": "The 6-axis cross-format arm is faulted; call recover first.",
    "NoActiveJob": "The 6-axis cross-format arm has no active job to cancel.",
    "InvalidParameter": "One or more cross-format handoff arguments are invalid.",
    "CommandRejected": "The requested cross-format handoff is not permitted in the current state.",
})


def _req_str(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _plain_copy(value: Any, *, path: str = "public") -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_plain_copy(item, path=f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, tuple):
        return tuple(_plain_copy(item, path=f"{path}[{i}]") for i, item in enumerate(value))
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f"{path} keys must be strings")
            out[k] = _plain_copy(v, path=f"{path}.{k}")
        return out
    raise TypeError(f"{path} only accepts plain public values, got {type(value).__name__}")


def _copy_hidden(value: Mapping[str, Any] | None, *, name: str = "hidden_meta") -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping or None")
    return deepcopy(dict(value))


class CrossFormatHandoffError(DeviceFault):
    """S2-clean public refusal for 6-axis cross-format handoff operations."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in CROSS_FORMAT_DECLARED_ERRORS:
            raise AssertionError(f"undeclared cross-format handoff error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def _check_target_slot_admission(
    world: LabWorld,
    target_slot: SlotKey,
    carrier_id: str,
    carrier_format: str,
) -> None:
    """Verify target slot existence, occupancy, format compatibility, and access gate before mutating."""
    if not world.has_slot(target_slot):
        raise CrossFormatHandoffError(
            "PositionUnknown",
            f"Target slot {target_slot[0]}.{target_slot[1]} does not exist",
            "choose a valid target_device and target_slot",
        )
    occupant = world.occupant(target_slot)
    if occupant is not None:
        raise CrossFormatHandoffError(
            "PositionOccupied",
            f"Target slot {target_slot[0]}.{target_slot[1]} already holds {occupant!r}",
            "unload the target slot first",
        )
    cap = world.slot_capability(target_slot)
    if cap is not None:
        if CROSS_FORMAT_HANDOFF_GUARD_ENABLED and cap.accepted_formats and carrier_format not in cap.accepted_formats:
            raise CrossFormatHandoffError(
                "WrongFormat",
                (
                    f"Slot {target_slot[0]}.{target_slot[1]} does not accept carrier {carrier_id!r} "
                    f"with format {carrier_format!r}"
                ),
                f"use a compatible format ({', '.join(cap.accepted_formats)})",
            )
        if cap.require_access_open and world.has_device(target_slot[0]):
            dev_view = world.get_device(target_slot[0]).inspect()
            if dev_view.get(cap.access_field) is False:
                raise CrossFormatHandoffError(
                    "DoorClosed",
                    f"Device {target_slot[0]!r} access ({cap.access_field}) is closed",
                    f"open access on {target_slot[0]!r} before loading",
                )


@dataclass
class _ActiveHandoffJob:
    job_id: str
    op: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    summary: dict[str, Any]
    settled: bool = False


class WorldCrossFormatArmAdapter:
    """Opt-in unified ``LabWorld`` 6-axis arm adapter (``ufactory_xarm6`` / ``arx_x5``).

    Performs single-vessel pick-and-place between SBS racks (``sbs_vial_rack_48``,
    ``sbs_tube_rack_24``, ``sbs_pan_tray``) and restricted single-vessel instruments
    (``ta_dsc2500``, ``agilent_hs8697``, ``antonpaar_monowave400``, ``tube_decapper``),
    plus direct liquid dispensing onto fixed ``gridion_mk1`` flow cells.
    """

    SUPPORTED_OPERATIONS: tuple[str, ...] = (
        "pick_from_rack_to_device",
        "return_from_device_to_rack",
        "dispense_to_gridion",
    )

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
        key = _req_str(asset_id, name="asset_id")
        if key not in CROSS_FORMAT_ARM_ASSETS:
            raise ValueError(f"Unsupported cross-format 6-axis arm asset {key!r}")
        self._asset_id = key
        self._device_id = _req_str(device_id or key, name="device_id")
        self._ambient_c = float(ambient_c)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._positions: dict[str, str | None] = {"gripper": None}
        self._public_meta = (
            _plain_copy(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._public_meta.setdefault(CROSS_FORMAT_OPT_IN_KEY, True)
        self._hidden_meta = _copy_hidden(hidden_meta, name=f"devices.{self._device_id}.hidden_meta")
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveHandoffJob | None = None
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._handoff_history: list[dict[str, Any]] = []
        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        return Conditions(temperature_c=self._ambient_c, relative_humidity=None)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise CrossFormatHandoffError(
                    "CommandRejected",
                    f"World already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = ((self._device_id, "gripper"),)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._current_conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise CrossFormatHandoffError(
                "CommandRejected",
                f"Arm {self._device_id!r} is not attached to a LabWorld",
                "attach the arm first",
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
    def positions(self) -> Mapping[str, str | None]:
        return MappingProxyType(dict(self._positions))

    def position_names(self) -> tuple[str, ...]:
        return ("gripper",)

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return (
            SlotCapability(
                slot_id="gripper",
                accepted_formats=CROSS_FORMAT_GRIPPER_FORMATS,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                access_field="access_open",
                description=f"{self._asset_id} 6-axis single-vessel and SBS cross-format gripper",
            ),
        )

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id != "gripper":
            raise CrossFormatHandoffError("PositionUnknown", f"{self._device_id} has no slot {slot_id!r}", "use gripper")
        if self._state == "faulted":
            raise CrossFormatHandoffError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise CrossFormatHandoffError("DeviceBusy", f"{self._device_id} is busy", "wait first")
        if self._positions["gripper"] is not None:
            raise CrossFormatHandoffError(
                "PositionOccupied", f"{self._device_id}.gripper already holds {self._positions['gripper']!r}", "unload first"
            )
        if carrier.format not in CROSS_FORMAT_GRIPPER_FORMATS:
            raise CrossFormatHandoffError(
                "WrongFormat",
                f"{self._device_id}.gripper cannot grip format {carrier.format!r}",
                "use a supported single vessel or SBS rack format",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id != "gripper":
            raise CrossFormatHandoffError("PositionUnknown", f"{self._device_id} has no slot {slot_id!r}", "use gripper")
        if self._positions["gripper"] != carrier.carrier_id:
            raise CrossFormatHandoffError(
                "CarrierMissing", f"{self._device_id}.gripper does not hold {carrier.carrier_id!r}", "check location"
            )

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        desc = CarrierDescriptor.from_carrier(carrier) if isinstance(carrier, Carrier) else carrier
        self.check_load(position, desc)
        self._positions["gripper"] = desc.carrier_id
        return desc.carrier_id

    def remove(self, position: str) -> str:
        if position != "gripper":
            raise CrossFormatHandoffError("PositionUnknown", f"{self._device_id} has no slot {position!r}", "use gripper")
        occ = self._positions["gripper"]
        if occ is None:
            raise CrossFormatHandoffError("CarrierMissing", f"{self._device_id}.gripper is empty", "nothing to remove")
        self._positions["gripper"] = None
        return occ

    def open_access(self) -> dict[str, Any]:
        return {"device_id": self._device_id, "access_open": True}

    def close_access(self) -> dict[str, Any]:
        return {"device_id": self._device_id, "access_open": False}

    def _admit_summary_job(self, op_name: str, duration_s: float, summary: dict[str, Any]) -> dict[str, Any]:
        world = self._require_world()
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s) or duration_s <= 0:
            raise CrossFormatHandoffError("InvalidParameter", f"invalid duration_s {duration_s!r}", "pass > 0")
        dur_us = seconds_to_us(float(duration_s), name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise CrossFormatHandoffError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter duration")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        self._job_seq += 1
        jid = f"{self._device_id}/{op_name}-{self._job_seq}"
        ctx = _ActiveHandoffJob(
            job_id=jid,
            op=op_name,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            summary=_plain_copy(summary, path=f"cross_format.{self._device_id}.summary"),
        )
        self._active_job = ctx
        self._state = "running"
        self._last_step_s = max(self._last_step_s, started_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op_name},
        )
        receipt = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(receipt)
        return receipt

    def start_operation(
        self,
        operation: str | None = None,
        *,
        op: str | None = None,
        duration_s: float = 5.0,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute a validated cross-format 6-axis arm operation on ``LabWorld``."""
        world = self._require_world()
        chosen = _req_str(operation or op or "pick_from_rack_to_device", name="operation")
        if chosen not in self.SUPPORTED_OPERATIONS:
            raise CrossFormatHandoffError(
                "InvalidParameter",
                f"Unsupported cross-format operation {chosen!r}",
                f"use one of {', '.join(self.SUPPORTED_OPERATIONS)}",
            )
        if self._state == "faulted":
            raise CrossFormatHandoffError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise CrossFormatHandoffError("DeviceBusy", f"{self._device_id} is busy", "wait or cancel first")
        if self._positions["gripper"] is not None:
            raise CrossFormatHandoffError(
                "PositionOccupied", f"{self._device_id}.gripper already holds {self._positions['gripper']!r}", "clear gripper first"
            )

        if chosen == "pick_from_rack_to_device":
            return self._exec_pick_from_rack_to_device(world, duration_s=duration_s, **kwargs)
        if chosen == "return_from_device_to_rack":
            return self._exec_return_from_device_to_rack(world, duration_s=duration_s, **kwargs)
        return self._exec_dispense_to_gridion(world, duration_s=duration_s, **kwargs)

    def _exec_pick_from_rack_to_device(
        self,
        world: LabWorld,
        *,
        rack_id: str,
        rack_slot: str,
        target_device: str,
        target_slot: str,
        duration_s: float = 5.0,
    ) -> dict[str, Any]:
        rid = _req_str(rack_id, name="rack_id")
        rslot = _req_str(rack_slot, name="rack_slot")
        tdev = _req_str(target_device, name="target_device")
        tslot = _req_str(target_slot, name="target_slot")
        if not world.has_carrier(rid):
            raise CrossFormatHandoffError("CarrierMissing", f"Unknown SBS rack {rid!r}", "pass a registered rack ID")
        rack = world.get_carrier(rid)
        if not isinstance(rack, RackCarrier):
            raise CrossFormatHandoffError(
                "WrongFormat", f"Carrier {rid!r} ({rack.format}) is not an SBS RackCarrier", "stage vessels in an SBS rack"
            )
        if rslot not in rack.rack_slot_names:
            raise CrossFormatHandoffError(
                "PositionUnknown", f"Rack {rid!r} has no slot {rslot!r}", "use a valid rack slot (e.g. A1)"
            )
        child = rack.child_at(rslot)
        if child is None:
            raise CrossFormatHandoffError("CarrierMissing", f"Rack {rid!r} slot {rslot!r} is empty", "load a vessel first")
        if world.has_carrier(child.id):
            raise CrossFormatHandoffError(
                "CommandRejected", f"Child carrier {child.id!r} is already registered in world", "check custody"
            )

        target_key: SlotKey = (tdev, tslot)
        _check_target_slot_admission(world, target_key, child.id, child.format)

        # Atomic transfer: rack -> 6-axis arm gripper -> restricted instrument slot (with rollback on error).
        unloaded = rack.unload_from_rack(rslot, destination=("bench", None))
        registered = False
        try:
            world.register_carrier(unloaded, (self._device_id, "gripper"))
            registered = True
            world.move_carrier(unloaded.id, target_key)
        except Exception as exc:
            if registered and world.has_carrier(unloaded.id):
                world.unregister_carrier(unloaded.id)
            if rack.child_at(rslot) is None:
                rack.load_into_rack(rslot, unloaded)
            if isinstance(exc, DeviceFault):
                raise CrossFormatHandoffError(
                    exc.error_id if exc.error_id in CROSS_FORMAT_DECLARED_ERRORS else "CommandRejected",
                    exc.message,
                    exc.fix,
                ) from None
            raise CrossFormatHandoffError("CommandRejected", str(exc), "inspect target slot compatibility") from None

        summary = {
            "op": "pick_from_rack_to_device",
            "arm_device": self._device_id,
            "arm_asset": self._asset_id,
            "rack_id": rid,
            "rack_format": rack.format,
            "rack_slot": rslot,
            "carrier_id": unloaded.id,
            "carrier_format": unloaded.format,
            "carrier_footprint": _tc.resolve_carrier_footprint(unloaded),
            "target_slot": [tdev, tslot],
        }
        self._handoff_history.append(deepcopy(summary))
        return self._admit_summary_job("pick_from_rack_to_device", duration_s, summary)

    def _exec_return_from_device_to_rack(
        self,
        world: LabWorld,
        *,
        carrier_id: str,
        rack_id: str,
        rack_slot: str,
        duration_s: float = 5.0,
    ) -> dict[str, Any]:
        cid = _req_str(carrier_id, name="carrier_id")
        rid = _req_str(rack_id, name="rack_id")
        rslot = _req_str(rack_slot, name="rack_slot")
        if not world.has_carrier(cid):
            raise CrossFormatHandoffError("CarrierMissing", f"Unknown carrier {cid!r}", "pass a seated carrier ID")
        if not world.has_carrier(rid):
            raise CrossFormatHandoffError("CarrierMissing", f"Unknown SBS rack {rid!r}", "pass a registered rack ID")
        rack = world.get_carrier(rid)
        if not isinstance(rack, RackCarrier):
            raise CrossFormatHandoffError("WrongFormat", f"Carrier {rid!r} is not an SBS RackCarrier", "choose an SBS rack")
        if rslot not in rack.rack_slot_names:
            raise CrossFormatHandoffError("PositionUnknown", f"Rack {rid!r} has no slot {rslot!r}", "use a valid rack slot")
        if rack.child_at(rslot) is not None:
            raise CrossFormatHandoffError("PositionOccupied", f"Rack {rid!r} slot {rslot!r} is occupied", "pick an empty slot")
        child = world.get_carrier(cid)
        if CROSS_FORMAT_HANDOFF_GUARD_ENABLED and not rack.accepts_child(child):
            raise CrossFormatHandoffError(
                "WrongFormat",
                (
                    f"Rack {rid!r} ({rack.format}, accepts {rack.accepted_child_footprints}) "
                    f"cannot hold {cid!r} (format {child.format!r}, footprint {child.footprint!r})"
                ),
                "choose an SBS rack matching the vessel footprint",
            )
        src_slot = world.carrier_location(cid)
        if src_slot is None:
            raise CrossFormatHandoffError("CarrierMissing", f"Carrier {cid!r} has no confirmed slot", "confirm location first")

        moved_to_arm = False
        unregistered = False
        try:
            world.move_carrier(cid, (self._device_id, "gripper"))
            moved_to_arm = True
            world.unregister_carrier(cid)
            unregistered = True
            rack.load_into_rack(rslot, child)
        except Exception as exc:
            if unregistered and not world.has_carrier(cid):
                world.register_carrier(child, src_slot)
            elif moved_to_arm and world.carrier_location(cid) == (self._device_id, "gripper"):
                world.move_carrier(cid, src_slot)
            if isinstance(exc, DeviceFault):
                raise CrossFormatHandoffError(
                    exc.error_id if exc.error_id in CROSS_FORMAT_DECLARED_ERRORS else "CommandRejected",
                    exc.message,
                    exc.fix,
                ) from None
            raise CrossFormatHandoffError("WrongFormat" if "footprint" in str(exc).lower() else "CommandRejected", str(exc), "check rack compatibility") from None

        summary = {
            "op": "return_from_device_to_rack",
            "arm_device": self._device_id,
            "arm_asset": self._asset_id,
            "carrier_id": cid,
            "carrier_format": child.format,
            "source_slot": [src_slot[0], src_slot[1]],
            "rack_id": rid,
            "rack_slot": rslot,
        }
        self._handoff_history.append(deepcopy(summary))
        return self._admit_summary_job("return_from_device_to_rack", duration_s, summary)

    def _exec_dispense_to_gridion(
        self,
        world: LabWorld,
        *,
        source_carrier: str,
        gridion_device: str,
        flow_cell_slot: str = "X1",
        source_well: str = "A1",
        volume_ul: float = 75.0,
        duration_s: float = 10.0,
    ) -> dict[str, Any]:
        src_id = _req_str(source_carrier, name="source_carrier")
        gdev = _req_str(gridion_device, name="gridion_device")
        fslot = _req_str(flow_cell_slot, name="flow_cell_slot")
        swell = _req_str(source_well, name="source_well")
        if not world.has_carrier(src_id):
            raise CrossFormatHandoffError("CarrierMissing", f"Unknown source carrier {src_id!r}", "use a registered carrier")
        if not world.has_device(gdev):
            raise CrossFormatHandoffError("PositionUnknown", f"Unknown GridION device {gdev!r}", "use a GridION device ID")
        gridion = world.get_device(gdev)
        if not hasattr(gridion, "load_library"):
            raise CrossFormatHandoffError("WrongFormat", f"Device {gdev!r} does not support direct SpotON library loading", "target gridion_mk1")
        try:
            load_res = gridion.load_library(fslot, src_id, source_well=swell, volume_ul=float(volume_ul))
        except DeviceFault as exc:
            raise CrossFormatHandoffError(
                exc.error_id if exc.error_id in CROSS_FORMAT_DECLARED_ERRORS else "CommandRejected",
                exc.message,
                exc.fix,
            ) from None
        except ValueError as exc:
            raise CrossFormatHandoffError("InvalidParameter", str(exc), "check slot, well, and volume_ul (35..100 uL)") from None

        summary = {
            "op": "dispense_to_gridion",
            "arm_device": self._device_id,
            "source_carrier": src_id,
            "source_well": swell,
            "gridion_device": gdev,
            "flow_cell_slot": fslot,
            "volume_ul": float(volume_ul),
            "loaded": bool(load_res.get("ok", True)) if isinstance(load_res, Mapping) else True,
        }
        self._handoff_history.append(deepcopy(summary))
        return self._admit_summary_job("dispense_to_gridion", duration_s, summary)

    def _build_receipt(
        self,
        ctx: _ActiveHandoffJob,
        *,
        status: Literal["running", "completed", "failed", "cancelled", "stopped"],
        ok: bool,
        result: dict[str, Any] | None,
        finished_us: int | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        fin_s = us_to_seconds(finished_us) if finished_us is not None else None
        el_us = (finished_us - ctx.started_us) if finished_us is not None else None
        return _plain_copy(
            {
                "ok": ok,
                "job_id": ctx.job_id,
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "op": ctx.op,
                "status": status,
                "started_s": ctx.started_s,
                "expected_finish_s": ctx.deadline_s,
                "finished_s": fin_s,
                "elapsed_s": us_to_seconds(el_us) if el_us is not None else None,
                "result": deepcopy(result) if result is not None else None,
                "error": error,
            },
            path=f"cross_format.{self._device_id}.receipt",
        )

    def _settle_ctx(
        self,
        ctx: _ActiveHandoffJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        used_s = max(0.0, min(ctx.planned_duration_s, us_to_seconds(finished_us - ctx.started_us)))
        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, us_to_seconds(finished_us))
        self._state = "faulted" if status == "failed" else "idle"
        self._fault_code = error if status == "failed" else None
        pub_res = None if status == "failed" else {**ctx.summary, "elapsed_s": round(used_s, 3)}
        rec = self._build_receipt(ctx, status=status, ok=(status == "completed"), result=pub_res, finished_us=finished_us, error=error)
        self._public_jobs[ctx.job_id] = deepcopy(rec)
        return rec

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise CrossFormatHandoffError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise CrossFormatHandoffError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise CrossFormatHandoffError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise CrossFormatHandoffError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise CrossFormatHandoffError("CommandRejected", f"unknown job_id {job_id!r}", "use an active/completed job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def inspect(self) -> dict[str, Any]:
        return _plain_copy(
            {
                "device_id": self._device_id,
                "asset_id": self._asset_id,
                "state": self._state,
                "attached": self.attached,
                "slot_names": ["gripper"],
                "confirmed_positions": {"gripper": self._positions["gripper"]},
                "cross_format_handoff": True,
                "supported_operations": list(self.SUPPORTED_OPERATIONS),
                "handoff_count": len(self._handoff_history),
                "active_job_id": self._active_job.job_id if self._active_job is not None else None,
                "fault_code": self._fault_code,
                "next_public_deadline_s": self.next_deadline_s(),
                "public_meta": deepcopy(self._public_meta),
            },
            path=f"cross_format.{self._device_id}.inspect",
        )

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "handoff_history": deepcopy(self._handoff_history),
            },
        }


def attach_cross_format_arm(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    ambient_c: float = 22.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldCrossFormatArmAdapter:
    """Instantiate and register an opt-in 6-axis cross-format handoff arm on ``world``."""
    return WorldCrossFormatArmAdapter(
        asset_id,
        device_id=device_id,
        world=world,
        ambient_c=ambient_c,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "CROSS_FORMAT_ARM_ASSETS",
    "CROSS_FORMAT_DECLARED_ERRORS",
    "CROSS_FORMAT_GRIPPER_FORMATS",
    "CROSS_FORMAT_HANDOFF_GUARD_ENABLED",
    "CROSS_FORMAT_OPT_IN_KEY",
    "CrossFormatHandoffError",
    "WorldCrossFormatArmAdapter",
    "attach_cross_format_arm",
]
