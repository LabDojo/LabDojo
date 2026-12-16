"""Unified LabWorld adapter delegating Cytiva NanoAssemblr Ignite to native NanoAssemblr.

Bridges ``labdojo.simulator.physchem.instruments_process.NanoAssemblr`` onto the
single ``LabWorld``, single ``UnifiedLabClock``, and single ``LineageLog`` with:
- Real microfluidic physics (``IGNITE_SIZE``, ``IGNITE_PDI``, ``IGNITE_EE``) and
  hidden ``official_ops`` degradation when ``prime_lines`` / ``purge_bubbles`` or
  ``start_waste_volume`` thresholds are skipped.
- Real start/end waste splitting into host-only waste ledgers and ``LineageLog``.
- Write-back of ``LIPID(z_average_nm, pdi)``, ``CARGO``, ``CARGO_IN``, and
  ``ETHANOL`` into the target ``collection`` carrier well with <= 1e-9 volume,
  lipid, and cargo conservation error.
- Strict S2 isolation: hidden size, PDI, EE, N/P ratio, degradation multipliers,
  and waste components stay strictly inside ``truth()``, never in ``inspect()``
  or public job results.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import lineage as lin
from labdojo.simulator import sample_state as ss
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import Carrier, Well
from labdojo.simulator.physchem.constants import CARGO, CARGO_IN, ETHANOL, LIPID
from labdojo.simulator.physchem.instruments_process import NanoAssemblr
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
from labdojo.simulator.world_slots import SlotKey, TransferReceipt


IGNITE_SLOTS: tuple[str, ...] = ("aqueous", "organic", "dilution", "collection")
IGNITE_SLOT_FORMATS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "aqueous": ("ignite_syringe",),
        "organic": ("ignite_syringe",),
        "dilution": ("ignite_syringe",),
        "collection": ("ignite_tube",),
    }
)

IGNITE_DECLARED_ERRORS: Mapping[str, str] = MappingProxyType(
    {
        "PositionOccupied": "The Ignite slot already holds a carrier.",
        "CarrierMissing": "The Ignite slot is empty or does not hold the expected carrier.",
        "PositionUnknown": "The named slot does not belong to Ignite.",
        "WrongFormat": "The carrier format is not accepted by this Ignite slot.",
        "DoorClosed": "The Ignite lid is closed; call open_lid first.",
        "DoorOpen": "The Ignite lid is open; call close_lid first.",
        "CartridgeMissing": "No NxGen cartridge is installed.",
        "CartridgeAlreadyUsed": "The installed NxGen cartridge has already been used.",
        "CartridgeNotVerified": "The installed NxGen cartridge has not been verified.",
        "DeviceBusy": "Ignite is currently running a job.",
        "DeviceFaulted": "Ignite is faulted; call recover first.",
        "NoActiveJob": "Ignite has no active job to cancel.",
        "InvalidParameter": "One or more Ignite parameters are invalid.",
        "InsufficientSample": "A loaded syringe holds too little liquid for the commanded step.",
        "CapacityExceeded": "The product exceeds the collection tube capacity.",
        "CommandRejected": "The operation is not permitted in the current Ignite state.",
    }
)


class WorldIgniteAdapterError(DeviceFault):
    """Declared refusal for WorldNanoAssemblrAdapter."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        code = error_id if error_id in IGNITE_DECLARED_ERRORS else "CommandRejected"
        super().__init__(code, message, fix)
        self.fields = {"error_id": code, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def _single_well_name(carrier: Carrier) -> str:
    name = carrier.format_spec.single_well_name
    if name is not None:
        return name
    if "A1" in carrier.plate.wells:
        return "A1"
    return carrier.format_spec.well_names[0]


class _CarrierBackedContainer:
    """Thin view adapting a LabWorld Carrier well to NanoAssemblr's Container interface."""

    def __init__(self, carrier: Carrier, well: Well, port: str, device_id: str) -> None:
        self.carrier = carrier
        self.id = carrier.id
        self.format = carrier.format
        self.well = well
        self.location = (device_id, port)


class _WorldIgniteCellBridge:
    """Minimal cell shim satisfying NanoAssemblr without creating a second clock or lineage log."""

    def __init__(self, seed: Any) -> None:
        self.seed = seed
        self.containers: dict[str, _CarrierBackedContainer] = {}
        self.lineage = None
        self.waste_entries: list[tuple[str, Well]] = []

    def to_waste(self, container_id: str, well: Well) -> None:
        self.waste_entries.append((container_id, well))


@dataclass
class _ActiveIgniteJob:
    job_id: str
    op: str
    started_us: int
    started_s: float
    planned_duration_us: int
    planned_duration_s: float
    deadline_us: int
    deadline_s: float
    args: dict[str, Any]
    settings: dict[str, Any]
    plan: dict[str, Any]
    slot_carriers: dict[str, str]
    settled: bool = False


class WorldNanoAssemblrAdapter:
    """Unified LabWorld adapter delegating ``ignite`` to native ``NanoAssemblr``."""

    ASSET_ID: str = "ignite"

    def __init__(
        self,
        device_id: str = "ignite",
        *,
        world: LabWorld | None = None,
        seed: Any = None,
        official_ops: bool = True,
        temperature_c: float = 22.0,
        relative_humidity: float = 0.45,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = self.ASSET_ID
        self._official_ops = bool(official_ops)
        self._explicit_seed = seed
        self._temperature_c = float(temperature_c)
        self._relative_humidity = float(relative_humidity)
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )
        self._capabilities: dict[str, SlotCapability] = {
            sid: SlotCapability(
                slot_id=sid,
                accepted_formats=IGNITE_SLOT_FORMATS[sid],
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=True,
                access_field="lid_open",
                description=f"Cytiva NanoAssemblr Ignite {sid} slot",
            )
            for sid in IGNITE_SLOTS
        }
        self._positions: dict[str, str | None] = {sid: None for sid in IGNITE_SLOTS}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveIgniteJob | None = None
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._waste_volume_ul: float = 0.0
        self._waste_components: dict[str, float] = {}
        self._waste_events: list[dict[str, Any]] = []
        self._consumable_ledger: dict[str, float] = {}
        self._conditions = conditions if conditions is not None else self._current_conditions

        init_seed = seed if seed is not None else (world.seed if world is not None else 0)
        self._bridge = _WorldIgniteCellBridge(seed=init_seed)
        self._engine = NanoAssemblr(self._bridge, self._device_id, official_ops=self._official_ops)
        if world is not None:
            self.attach(world)

    def _current_conditions(self, *_args: Any) -> Conditions:
        return Conditions(temperature_c=self._temperature_c)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise WorldIgniteAdapterError(
                "CommandRejected",
                f"Ignite adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if self._explicit_seed is None and self._bridge.seed != world.seed and self._job_seq == 0:
            self._bridge = _WorldIgniteCellBridge(seed=world.seed)
            self._engine = NanoAssemblr(self._bridge, self._device_id, official_ops=self._official_ops)
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise WorldIgniteAdapterError(
                    "CommandRejected",
                    f"World already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id",
                )
            slot_keys = tuple((self._device_id, sid) for sid in IGNITE_SLOTS)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        return self._slot_keys

    attach_world = attach

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise WorldIgniteAdapterError(
                "CommandRejected",
                f"Ignite adapter {self._device_id!r} is not attached to a LabWorld",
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

    @property
    def engine(self) -> NanoAssemblr:
        return self._engine

    def position_names(self) -> tuple[str, ...]:
        return IGNITE_SLOTS

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[sid] for sid in IGNITE_SLOTS)

    def _resolve_slot_id(self, slot_id: str) -> str:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise WorldIgniteAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(IGNITE_SLOTS)}",
            )
        return slot_id

    def carrier_at(self, slot_id: str) -> str | None:
        sid = self._resolve_slot_id(slot_id)
        if self.attached and self._world is not None:
            return self._world.occupant((self._device_id, sid))
        return self._positions[sid]

    def _translate_engine_error(self, exc: Exception) -> WorldIgniteAdapterError:
        payload = exc.payload() if hasattr(exc, "payload") else {}
        err_id = str(payload.get("error_id") or getattr(exc, "error_id", None) or "CommandRejected")
        if err_id == "AccessOpen":
            err_id = "DoorOpen"
        elif err_id not in IGNITE_DECLARED_ERRORS:
            err_id = "InvalidParameter" if type(exc).__name__ == "ValidationError" else "CommandRejected"
        msg = str(payload.get("message") or getattr(exc, "message", str(exc)))
        fix = payload.get("fix") or getattr(exc, "fix", None)
        return WorldIgniteAdapterError(err_id, msg, str(fix) if fix is not None else None)

    # ------------------------------------------------------------------ immediate controls

    def open_lid(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        return dict(self._engine.run_immediate("open_lid", {}))

    def close_lid(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        return dict(self._engine.run_immediate("close_lid", {}))

    open_access = open_lid
    close_access = close_lid

    def load_cartridge(self, cartridge_id: str, *, cartridge_type: str = "NxGen") -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        try:
            res = self._engine.run_immediate(
                "load_cartridge",
                {"cartridge_id": cartridge_id, "cartridge_type": cartridge_type},
            )
        except Exception as exc:
            raise self._translate_engine_error(exc) from None
        self._consumable_ledger["nxgen_cartridge"] = self._consumable_ledger.get("nxgen_cartridge", 0.0) + 1.0
        return dict(res)

    def eject_cartridge(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        try:
            return dict(self._engine.run_immediate("eject_cartridge", {}))
        except Exception as exc:
            raise self._translate_engine_error(exc) from None

    def verify_cartridge(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        try:
            return dict(self._engine.run_immediate("verify_cartridge", {}))
        except Exception as exc:
            raise self._translate_engine_error(exc) from None

    def set_parameters(self, settings: Mapping[str, Any]) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        try:
            return dict(self._engine.set_parameters(dict(settings)))
        except Exception as exc:
            raise self._translate_engine_error(exc) from None

    # ------------------------------------------------------------------ carrier custody

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.format not in cap.accepted_formats:
            raise WorldIgniteAdapterError(
                "WrongFormat",
                f"{self._device_id}.{sid} does not accept format {carrier.format!r}",
                f"use {', '.join(cap.accepted_formats)}",
            )
        if self._state == "faulted":
            raise WorldIgniteAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if self._official_ops and not self._engine._lid_open:
            raise WorldIgniteAdapterError("DoorClosed", f"{self._device_id} lid is closed", "call open_lid first")
        if self._positions[sid] is not None:
            raise WorldIgniteAdapterError("PositionOccupied", f"{self._device_id}.{sid} is occupied", "unload first")

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        if self._positions[sid] is None or self._positions[sid] != carrier.carrier_id:
            raise WorldIgniteAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{sid} does not hold {carrier.carrier_id}",
                "check slot",
            )
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if self._official_ops and not self._engine._lid_open:
            raise WorldIgniteAdapterError("DoorClosed", f"{self._device_id} lid is closed", "call open_lid first")

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        sid = self._resolve_slot_id(position)
        desc = CarrierDescriptor.from_carrier(carrier) if isinstance(carrier, Carrier) else carrier
        self.check_load(sid, desc)
        self._positions[sid] = desc.carrier_id
        self._engine.tray[sid] = desc.carrier_id
        if self._official_ops and sid in ("aqueous", "organic"):
            self._engine._lines_primed = False
            self._engine._primed_volume_ml = 0.0
            self._engine._bubbles_purged = False
            self._engine._purged_volume_ml = 0.0
        return desc.carrier_id

    def remove(self, position: str) -> str:
        sid = self._resolve_slot_id(position)
        occ = self._positions[sid]
        if occ is None:
            raise WorldIgniteAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait first")
        if self._official_ops and not self._engine._lid_open:
            raise WorldIgniteAdapterError("DoorClosed", f"{self._device_id} lid is closed", "call open_lid first")
        self._positions[sid] = None
        self._engine.tray.pop(sid, None)
        if self._official_ops and sid in ("aqueous", "organic"):
            self._engine._lines_primed = False
            self._engine._primed_volume_ml = 0.0
            self._engine._bubbles_purged = False
            self._engine._purged_volume_ml = 0.0
        return occ

    def load_carrier(self, carrier_id: str, slot_id: str) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._official_ops and not self._engine._lid_open:
            raise WorldIgniteAdapterError("DoorClosed", f"{self._device_id} lid is closed", "call open_lid first")
        return world.move_carrier(carrier_id, (self._device_id, sid))

    def unload_carrier(self, target: SlotKey | str, slot_id: str, target_slot: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._official_ops and not self._engine._lid_open:
            raise WorldIgniteAdapterError("DoorClosed", f"{self._device_id} lid is closed", "call open_lid first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise WorldIgniteAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        return world.move_carrier(cid, target, target_slot, expected_source=(self._device_id, sid))

    # ------------------------------------------------------------------ microfluidic jobs

    def _sync_bridge_containers(self, world: LabWorld, ports: tuple[str, ...]) -> dict[str, tuple[Carrier, str, _CarrierBackedContainer]]:
        self._bridge.containers.clear()
        self._engine.tray.clear()
        mapping: dict[str, tuple[Carrier, str, _CarrierBackedContainer]] = {}
        for port in ports:
            cid = self.carrier_at(port)
            if cid is None:
                continue
            carrier = world.get_carrier(cid)
            wname = _single_well_name(carrier)
            settled_well = world.clock.view(carrier.plate).get(wname, Well(0.0, 0.0))
            proxy = _CarrierBackedContainer(carrier, settled_well, port, self._device_id)
            self._bridge.containers[cid] = proxy
            self._engine.tray[port] = cid
            mapping[port] = (carrier, wname, proxy)
        return mapping

    def _admit_ignite_op(
        self,
        op: str,
        *,
        args: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        world = self._require_world()
        if self._state == "faulted":
            raise WorldIgniteAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise WorldIgniteAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")

        try:
            resolved_settings = self._engine.resolve_settings(dict(settings or {}))
            cmd_spec = self._engine.active_commands().get(op)
            if cmd_spec is None:
                raise WorldIgniteAdapterError("InvalidParameter", f"unsupported Ignite op {op!r}", "use prime_lines, purge_bubbles, or start_run")
            validated_args = self._engine._validate_command_arguments(cmd_spec, dict(args or {}))
        except WorldIgniteAdapterError:
            raise
        except Exception as exc:
            raise self._translate_engine_error(exc) from None

        needed_ports = ("aqueous", "organic") if op in ("prime_lines", "purge_bubbles") else (
            ("aqueous", "organic", "collection", "dilution")
            if float(resolved_settings.get("dilution_ratio", 0.0)) > 0.0
            else ("aqueous", "organic", "collection")
        )
        mapping = self._sync_bridge_containers(world, needed_ports)
        try:
            plan = self._engine.plan(op, validated_args, resolved_settings)
        except Exception as exc:
            raise self._translate_engine_error(exc) from None

        dur_s = float(plan["duration_s"])
        if not (isfinite(dur_s) and dur_s > 0.0):
            raise WorldIgniteAdapterError("InvalidParameter", f"invalid planned duration {dur_s!r}", "check settings")
        dur_us = seconds_to_us(dur_s, name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise WorldIgniteAdapterError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter run")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)

        self._job_seq += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}/{op}-{self._job_seq}"
        ctx = _ActiveIgniteJob(
            job_id=jid,
            op=op,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            args=deepcopy(validated_args),
            settings=deepcopy(resolved_settings),
            plan=deepcopy(plan),
            slot_carriers={port: mapping[port][0].id for port in mapping},
        )
        self._active_job = ctx
        self._state = "running"
        self._last_step_s = max(self._last_step_s, started_s)
        world.admit_job(
            jid,
            self._device_id,
            deadline_us=deadline_us,
            on_settle=self._on_settle,
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
        )
        rec = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(rec)
        self._job_ledger[jid] = {**deepcopy(rec), "truth": {}}
        return rec

    def prime_lines(
        self,
        *,
        volume_ml: float = 0.4,
        settings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        return self._admit_ignite_op(
            "prime_lines",
            args={"volume_ml": float(volume_ml)},
            settings=settings,
            job_id=job_id,
        )

    def purge_bubbles(
        self,
        *,
        volume_ml: float = 0.2,
        settings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        return self._admit_ignite_op(
            "purge_bubbles",
            args={"volume_ml": float(volume_ml)},
            settings=settings,
            job_id=job_id,
        )

    def start_run(
        self,
        *,
        total_volume: float | None = None,
        total_flow_rate: float | None = None,
        flow_rate_ratio: float | None = None,
        start_waste_volume: float | None = None,
        end_waste_volume: float | None = None,
        dilution_ratio: float | None = None,
        settings: Mapping[str, Any] | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        merged = dict(settings or {})
        for key, val in (
            ("total_volume", total_volume),
            ("total_flow_rate", total_flow_rate),
            ("flow_rate_ratio", flow_rate_ratio),
            ("start_waste_volume", start_waste_volume),
            ("end_waste_volume", end_waste_volume),
            ("dilution_ratio", dilution_ratio),
        ):
            if val is not None:
                merged[key] = float(val)
        return self._admit_ignite_op("start_run", args={}, settings=merged, job_id=job_id)

    def _build_receipt(
        self,
        ctx: _ActiveIgniteJob,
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
                "op": ctx.op,
                "status": status,
                "started_s": ctx.started_s,
                "expected_finish_s": ctx.deadline_s,
                "finished_s": fin_s,
                "elapsed_s": us_to_seconds(el_us) if el_us is not None else None,
                "result": deepcopy(result) if result is not None else None,
                "error": error,
            },
            path=f"ignite.{self._device_id}.receipt",
        )

    def _record_world_lineage(
        self,
        world: LabWorld,
        ctx: _ActiveIgniteJob,
        *,
        finished_s: float,
        before_wells: dict[str, tuple[Carrier, str, Well]],
        after_wells: dict[str, tuple[Carrier, str, Well]],
        waste_entries: list[tuple[str, Well]],
    ) -> None:
        log = world.lineage
        if log is None:
            return
        src_ids: dict[str, str] = {}
        for port, (carrier, wname, before_w) in before_wells.items():
            if port == "collection" and before_w.volume_ul <= 0.0 and not before_w.components:
                continue
            sid = lin.held(
                log,
                carrier.id,
                wname,
                before_w,
                time_s=ctx.started_s,
                origin="plate",
                visible=log.agent_view,
            )
            src_ids[port] = sid

        waste_vol = sum(float(w.volume_ul) for _, w in waste_entries)
        waste_comps: dict[str, ss.ComponentState] = {}
        for _, w in waste_entries:
            waste_comps = dict(ss.combine(waste_comps, w.components))

        if ctx.op in ("prime_lines", "purge_bubbles"):
            inputs = []
            for port in ("aqueous", "organic"):
                if port in src_ids:
                    b_vol = before_wells[port][2].volume_ul
                    a_vol = after_wells[port][2].volume_ul
                    drawn = max(0.0, b_vol - a_vol)
                    inputs.append((src_ids[port], drawn))
            if inputs:
                ev = log.record(
                    "consume",
                    instrument=self._device_id,
                    time_s=finished_s,
                    inputs=tuple(inputs),
                    outputs=(),
                    params={"op": ctx.op, "job_id": ctx.job_id},
                    loss_ul=waste_vol,
                )
                if waste_comps:
                    lin.record_component_mapping_receipts(
                        log, ev.seq, inputs[0][0], "waste", ss.components(waste_comps)
                    )
            return

        # Formulation run: transform syringes -> collection tube (+ evaluator waste accounting).
        inputs = []
        parents: list[str] = []
        for port in ("aqueous", "organic", "dilution"):
            if port in src_ids:
                b_vol = before_wells[port][2].volume_ul
                a_vol = after_wells[port][2].volume_ul
                drawn = max(0.0, b_vol - a_vol)
                if drawn > 0.0:
                    inputs.append((src_ids[port], drawn))
                    parents.append(src_ids[port])
        if "collection" in src_ids:
            inputs.append((src_ids["collection"], before_wells["collection"][2].volume_ul))
            parents.append(src_ids["collection"])
        if not inputs:
            return
        col_carrier, col_wname, col_after = after_wells["collection"]
        if col_after.volume_ul > 0.0:
            prod_id = log.new_node(tuple(dict.fromkeys(parents)), label=None, visible=log.agent_view)
            ev = log.record(
                "transform",
                instrument=self._device_id,
                time_s=finished_s,
                inputs=tuple(inputs),
                outputs=((prod_id, (col_carrier.id, col_wname), col_after.volume_ul),),
                params={
                    "op": ctx.op,
                    "job_id": ctx.job_id,
                    "total_flow_rate": ctx.settings.get("total_flow_rate"),
                    "flow_rate_ratio": ctx.settings.get("flow_rate_ratio"),
                },
                loss_ul=waste_vol,
            )
            col_tagged = lin.tag(col_after, prod_id)
            col_carrier.plate.wells[col_wname] = col_tagged
            if col_after.components:
                lin.record_component_mapping_receipts(
                    log, ev.seq, prod_id, "product", col_after.components, reference_well=col_tagged
                )
            if waste_comps:
                lin.record_component_mapping_receipts(
                    log, ev.seq, prod_id, "waste", ss.components(waste_comps)
                )
        else:
            ev = log.record(
                "consume",
                instrument=self._device_id,
                time_s=finished_s,
                inputs=tuple(inputs),
                outputs=(),
                params={"op": ctx.op, "job_id": ctx.job_id},
                loss_ul=waste_vol,
            )
            if waste_comps:
                lin.record_component_mapping_receipts(
                    log, ev.seq, inputs[0][0], "waste", ss.components(waste_comps)
                )

    def _settle_ctx(
        self,
        ctx: _ActiveIgniteJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        world = self._require_world()
        finished_s = us_to_seconds(finished_us)
        used_s = max(0.0, min(ctx.planned_duration_s, finished_s - ctx.started_s))
        ports = tuple(ctx.slot_carriers.keys())

        before_wells: dict[str, tuple[Carrier, str, Well]] = {}
        after_wells: dict[str, tuple[Carrier, str, Well]] = {}
        self._bridge.containers.clear()
        self._bridge.waste_entries.clear()
        self._engine.tray.clear()

        carriers_by_port: dict[str, tuple[Carrier, str]] = {}
        for port in ports:
            carrier = world.get_carrier(ctx.slot_carriers[port])
            wname = _single_well_name(carrier)
            carriers_by_port[port] = (carrier, wname)

        # Settle all participating carriers cleanly on the single UnifiedLabClock.
        for port, (carrier, wname) in carriers_by_port.items():
            settled = world.clock.settle_wells(carrier.plate, (wname,))[wname]
            before_wells[port] = (carrier, wname, settled)
            proxy = _CarrierBackedContainer(carrier, settled, port, self._device_id)
            self._bridge.containers[carrier.id] = proxy
            self._engine.tray[port] = carrier.id

        self._engine.jobs[ctx.job_id] = {
            "command": ctx.op,
            "started_s": ctx.started_s,
            "parameters": {"arguments": ctx.args, "settings": ctx.settings},
        }
        self._engine._hidden[ctx.job_id] = {"plan": ctx.plan, "fault_s": None, "fault": None}
        raw_result = self._engine.finish(ctx.job_id, used_s, error if status == "failed" else None)

        # Write back evolved wells to the LabWorld carriers and commit clock settlements.
        for port, (carrier, wname) in carriers_by_port.items():
            updated_w = self._bridge.containers[carrier.id].well
            carrier.plate.wells[wname] = updated_w
            after_wells[port] = (carrier, wname, updated_w)

        waste_entries = list(self._bridge.waste_entries)
        step_waste_ul = 0.0
        step_waste_comps: dict[str, float] = {}
        for cid, wwell in waste_entries:
            step_waste_ul += float(wwell.volume_ul)
            self._waste_volume_ul += float(wwell.volume_ul)
            for cname, item in wwell.components.items():
                step_waste_comps[cname] = step_waste_comps.get(cname, 0.0) + float(item.amount)
                self._waste_components[cname] = self._waste_components.get(cname, 0.0) + float(item.amount)
        if step_waste_ul > 0.0 or step_waste_comps:
            self._waste_events.append(
                {
                    "time_s": round(finished_s, 6),
                    "job_id": ctx.job_id,
                    "op": ctx.op,
                    "volume_ul": round(step_waste_ul, 9),
                    "components": {k: round(v, 9) for k, v in sorted(step_waste_comps.items())},
                }
            )

        self._record_world_lineage(
            world,
            ctx,
            finished_s=finished_s,
            before_wells=before_wells,
            after_wells=after_wells,
            waste_entries=waste_entries,
        )
        for port, (carrier, _wname) in carriers_by_port.items():
            world.clock.commit_settlements(carrier.plate)

        # Strictly filter public result (S2 isolation: zero hidden size/PDI/EE/N:P).
        pub_result: dict[str, Any] | None = None
        if raw_result is not None and status != "failed":
            pub_result = {
                k: v
                for k, v in raw_result.items()
                if k
                in (
                    "lines_primed",
                    "primed_volume_ml",
                    "bubbles_purged",
                    "purged_volume_ml",
                    "aqueous_volume_ml",
                    "organic_volume_ml",
                    "dilution_volume_ml",
                    "waste_volume_ml",
                    "collected_volume_ml",
                    "ethanol_percent",
                    "duration_s",
                    "elapsed_s",
                )
            }
            pub_result["op"] = ctx.op
            pub_result["cartridge_id"] = self._engine._cartridge_id

        engine_truth = deepcopy(self._engine._hidden.get(ctx.job_id, {}).get("truth", {}))
        if not engine_truth and "collection" in after_wells:
            col_w = after_wells["collection"][2]
            lipid_item = col_w.components.get(LIPID)
            if lipid_item is not None:
                c_in = float(col_w.amount(CARGO_IN))
                c_free = float(col_w.amount(CARGO))
                ee = c_in / (c_in + c_free) if (c_in + c_free) > 0.0 else 0.0
                engine_truth = {
                    "z_average_nm": float(lipid_item.properties.get("z_average_nm", 0.0)),
                    "pdi": float(lipid_item.properties.get("pdi", 0.0)),
                    "encapsulation_efficiency": round(ee, 6),
                    "lines_primed": bool(self._engine._lines_primed),
                    "bubbles_purged": bool(self._engine._bubbles_purged),
                }
        hid_truth = {
            **engine_truth,
            "waste_volume_ul": round(step_waste_ul, 9),
            "waste_components": {k: round(v, 9) for k, v in sorted(step_waste_comps.items())},
        }

        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, finished_s)
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or "ignite_fault"
        else:
            self._state = "idle"
            self._fault_code = None

        rec = self._build_receipt(
            ctx,
            status=status,
            ok=(status == "completed"),
            result=pub_result,
            finished_us=finished_us,
            error=error,
        )
        self._public_jobs[ctx.job_id] = deepcopy(rec)
        self._job_ledger[ctx.job_id] = {**deepcopy(rec), "truth": hid_truth}
        return rec

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise WorldIgniteAdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise WorldIgniteAdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise WorldIgniteAdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise WorldIgniteAdapterError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise WorldIgniteAdapterError("CommandRejected", f"unknown job_id {job_id!r}", "pass a valid job_id")
        return deepcopy(rec)

    def next_deadline_s(self) -> float | None:
        return self._active_job.deadline_s if self._active_job is not None else None

    def step_to(self, time_s: float) -> None:
        self._last_step_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")

    def waste_ledger(self) -> dict[str, Any]:
        """Host-only microfluidic waste totals (volume uL + components)."""
        return {
            "volume_ul": self._waste_volume_ul,
            "components": dict(self._waste_components),
            "events": deepcopy(self._waste_events),
        }

    def inspect(self) -> dict[str, Any]:
        confirmed = {sid: self.carrier_at(sid) for sid in IGNITE_SLOTS}
        extra = self._engine.extra_state()
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "label": "Cytiva NanoAssemblr Ignite",
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_count": len(IGNITE_SLOTS),
            "slot_names": list(IGNITE_SLOTS),
            "accepted_formats": ["ignite_syringe", "ignite_tube"],
            "confirmed_positions": confirmed,
            "occupied_positions": {k: v for k, v in confirmed.items() if v is not None},
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
            **extra,
        }
        return _copy_plain_public_value(view, path=f"ignite.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "consumable_ledger": {k: round(v, 4) for k, v in sorted(self._consumable_ledger.items())},
                "waste_ledger": self.waste_ledger(),
                "engine_hidden": deepcopy(self._engine.hidden()),
                "job_ledger": deepcopy(self._job_ledger),
            },
        }


__all__ = [
    "IGNITE_DECLARED_ERRORS",
    "IGNITE_SLOTS",
    "IGNITE_SLOT_FORMATS",
    "WorldIgniteAdapterError",
    "WorldNanoAssemblrAdapter",
]
