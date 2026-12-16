"""Unified ``LabWorld`` adapter family for all 9 DNA chain instruments.

Covers the full 9-instrument DNA chain on one shared ``LabWorld``,
``UnifiedLabClock``, and single ``LineageLog``:

1. ``mermade_192e`` (BioAutomation MerMade 192E oligonucleotide synthesizer)
2. ``agilent_5400`` (Agilent 5400 Fragment Analyzer capillary electrophoresis)
3. ``qubit_flex`` (Thermo Fisher Qubit Flex fluorometer)
4. ``seqstudio`` (Applied Biosystems SeqStudio Genetic Analyzer)
5. ``liconic_stx44_dc2sa`` (LiCONiC STX44-DC2SA 4 C automated storage)
6. ``liconic_stx44_dfsa`` (LiCONiC STX44-DFSA -20 C automated freezer)
7. ``qpcr_cycler`` (Bio-Rad CFX Opus real-time qPCR thermal cycler)
8. ``microvolume_uv`` (NanoDrop microvolume UV-Vis spectrophotometer)
9. ``gridion_mk1`` (Oxford Nanopore GridION Mk1, delegated directly to
   ``labdojo.simulator.world_gridion_adapter.WorldGridIONAdapter`` without
   modifying ``world_gridion_adapter.py``)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import cache
from math import isfinite
from random import Random
import tomllib
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator import (
    dna_qc_devices,
    dna_qc_qubit,
    dna_samples,
    dna_seq_devices,
    dna_storage,
    nucleic_acid_devices,
    sample_state,
    sample_types,
)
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, CarrierFormat, Plate, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import DeadlineJob, seconds_to_us, us_to_seconds
from labdojo.simulator.world_gridion_adapter import (
    GRIDION_ASSET_ID,
    WorldGridIONAdapter,
    attach_gridion_to_world,
)
from labdojo.simulator.world_slots import SlotKey


# ---------------------------------------------------------------------------
# Constants, formats, and declared errors
# ---------------------------------------------------------------------------

DNA_FAMILY_NAME: str = "dna_chain"

DNA_FAMILY_ASSETS: tuple[str, ...] = (
    "mermade_192e",
    "agilent_5400",
    "qubit_flex",
    "seqstudio",
    "liconic_stx44_dc2sa",
    "liconic_stx44_dfsa",
    "qpcr_cycler",
    "microvolume_uv",
    GRIDION_ASSET_ID,
)

DNA_AMBIENT_TEMP_C: float = 22.0
STOREX_DC2SA_DEFAULT_TEMP_C: float = 4.0
STOREX_DFSA_DEFAULT_TEMP_C: float = -20.0
STOREX_SHELF_SLOTS: tuple[str, ...] = ("shelf_1", "shelf_2", "shelf_3", "shelf_4")
MERMADE_CYCLE_DURATION_S: float = 180.0
MERMADE_COUPLING_EFFICIENCY: float = 0.992
MICROVOLUME_UV_DROPLET_UL: float = 1.5

QUBIT_STRIP_8_FORMAT: CarrierFormat = CarrierFormat(
    name="qubit_strip_8",
    well_names=tuple(f"A{col}" for col in range(1, 9)),
    well_capacity_ul=500.0,
    well_area_mm2=25.0,
    default_seal="none",
    category="tube_strip",
    description="8-tube Qubit Flex thin-wall optical assay strip",
    rows=1,
    columns=8,
)

DNA_EXTRA_FORMATS: dict[str, CarrierFormat] = {
    "qubit_strip_8": QUBIT_STRIP_8_FORMAT,
}

DNA_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The DNA device slot already holds a carrier; unload it first.",
    "CarrierMissing": "The named slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not a valid slot on this DNA device.",
    "WrongFormat": "The carrier format is not accepted by this DNA device slot.",
    "DeviceBusy": "The DNA device is running an active job.",
    "DeviceFaulted": "The DNA device is faulted and must be recovered first.",
    "NotFaulted": "The DNA device is not faulted; recover is only valid when faulted.",
    "NoActiveJob": "The DNA device has no active job to cancel.",
    "InterlockOpen": "The device door, lid, drawer, arm, or transfer gate is open.",
    "SampleMissing": "A selected well does not have enough liquid for the method.",
    "ValidationError": "Invalid DNA method parameter, sequence, or well specification.",
    "CommandRejected": "The DNA device operation is not permitted in the current state.",
}


class DNAWorldAdapterError(DeviceFault):
    """Declared unified-world DNA family refusal."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in DNA_DECLARED_ERRORS:
            raise AssertionError(f"undeclared DNA world adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


# ---------------------------------------------------------------------------
# Helpers: formats, carriers, and accounting
# ---------------------------------------------------------------------------

@cache
def _load_instrument_asset(asset_id: str) -> dict[str, Any]:
    with (ROOT / "instrument_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    return catalog["instruments"][asset_id]


def resolve_dna_format(format_name: str | CarrierFormat) -> CarrierFormat:
    """Resolve a DNA carrier format from labware.CARRIER_FORMATS or DNA_EXTRA_FORMATS."""
    if isinstance(format_name, CarrierFormat):
        return format_name
    key = _check_nonempty_str(format_name, name="format_name")
    if key in DNA_EXTRA_FORMATS:
        return DNA_EXTRA_FORMATS[key]
    if key in CARRIER_FORMATS:
        return CARRIER_FORMATS[key]
    raise ValueError(f"Unknown DNA carrier format {key!r}")


def make_dna_carrier(
    carrier_id: str,
    format_name: str | CarrierFormat = "microplate_96",
    *,
    wells: Mapping[str, Well] | None = None,
    seal: str | None = None,
    label: str = "",
    location: tuple[str, str | None] = ("bench", None),
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Construct a unified ``Carrier`` for DNA chain instruments."""
    fmt = resolve_dna_format(format_name)
    return Carrier.from_format(
        carrier_id,
        fmt,
        wells=dict(wells) if wells is not None else None,
        seal=seal,
        label=label,
        location=location,
        public_meta=dict(public_meta or {}),
        hidden_meta=hidden_meta,
    )


def _require_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0.0):
        raise DNAWorldAdapterError(
            "ValidationError",
            f"{name} must be a positive finite number, got {value!r}",
            f"provide a positive finite value for {name}",
        )
    return float(value)


def _add_to_ledger(ledger: dict[str, Any], taken: Mapping[str, Any]) -> None:
    for name, item in taken.items():
        ledger[name] = sample_state.merge(ledger.get(name), item)


def _settle_engine_job(engine: Any, job_id: str, base_s: float) -> dict[str, Any]:
    res = engine.job_result(job_id)
    target = float(res.get("expected_finish_s", base_s + 1.0)) + 1.0
    engine.advance_to(max(base_s + 1.0, target))
    return engine.job_result(job_id)


def _draw_from_carrier(
    world: LabWorld,
    carrier: Carrier,
    well_name: str,
    volume_ul: float,
    waste_ledger: dict[str, Any],
) -> dict[str, Any]:
    settled = world.clock.settle_wells(carrier.plate, (well_name,))
    well = settled.get(well_name)
    available = 0.0 if well is None else float(well.volume_ul) - float(well.droplet_ul)
    if well is None or available <= 0.0 or volume_ul > available + 1e-9:
        raise DNAWorldAdapterError(
            "SampleMissing",
            f"{carrier.id}:{well_name} lacks {volume_ul:.2f} uL (available {max(0.0, available):.2f} uL)",
            "load sufficient sample volume before running",
        )
    actual = min(float(volume_ul), available)
    frac = actual / float(well.volume_ul) if well.volume_ul > 0.0 else 0.0
    kept, taken = sample_state.split(well.components, frac)
    new_vol = max(float(well.droplet_ul), float(well.volume_ul) - actual)
    new_dye = max(0.0, float(well.dye_nmol) * (1.0 - frac))
    carrier.plate.wells[well_name] = replace(well, volume_ul=new_vol, dye_nmol=new_dye, components=kept)
    world.clock.commit_settlements(carrier.plate, {well_name: (new_vol, 0.0)})
    _add_to_ledger(waste_ledger, taken)
    return dict(taken)


def _check_well_names(carrier: Carrier, wells: Sequence[str]) -> tuple[str, ...]:
    names = tuple(wells)
    if not names:
        raise DNAWorldAdapterError("ValidationError", "wells must be non-empty", "provide at least one well")
    for wn in names:
        if not carrier.format_spec.has_well(wn):
            raise DNAWorldAdapterError(
                "ValidationError",
                f"carrier {carrier.id!r} ({carrier.format}) has no well {wn!r}",
                "specify valid wells for the loaded carrier format",
            )
    return names


@dataclass
class _ActiveDNAJob:
    job_id: str
    op: str
    started_s: float
    deadline_s: float
    deadline_us: int
    plan: dict[str, Any]
    public_params: dict[str, Any]


# ---------------------------------------------------------------------------
# Common base class for the 8 direct DNA chain adapters
# ---------------------------------------------------------------------------

class WorldDNADeviceBase:
    """Common ``WorldDevice`` + ``EventDrivenDevice`` + ``LifecycleControl`` base."""

    ASSET_ID: str = ""
    DEFAULT_DEVICE_ID: str = ""
    SLOTS_SPEC: dict[str, tuple[str, ...]] = {}
    DEFAULT_TEMP_C: float = DNA_AMBIENT_TEMP_C

    def __init__(
        self,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = DNA_AMBIENT_TEMP_C,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id or self.DEFAULT_DEVICE_ID, name="device_id")
        self._asset_id = _check_nonempty_str(self.ASSET_ID, name="asset_id")
        self._seed = int(seed)
        self._ambient_c = float(ambient_c)
        self._state: DeviceState = "idle"
        self._world: LabWorld | None = None
        self._last_step_s: float = 0.0
        self._rng = Random(f"{self._seed}:{self._asset_id}:{self._device_id}")
        self._job_counter: int = 0
        self._active_job: _ActiveDNAJob | None = None
        self._completed_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: list[dict[str, Any]] = []
        self._waste_ledger: dict[str, Any] = {}
        self._theta: dict[str, float] = {}
        self._armed_fault: str | None = None
        self._access_open: bool = False
        self._slot_temp_override_c: dict[str, float] = {}
        self._public_meta: dict[str, Any] = _copy_plain_public_value(
            dict(public_meta or {}),
            path=f"{self._device_id}.public_meta",
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(hidden_meta)
        self._host_occupants: dict[str, str | None] = {slot: None for slot in self.SLOTS_SPEC}
        self._init_device_state()
        if world is not None:
            self.attach_to_world(world)

    def _init_device_state(self) -> None:
        """Subclass hook to initialize instrument-specific engines/metadata."""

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
    def world(self) -> LabWorld | None:
        return self._world

    def _slot_spec_map(self) -> Mapping[str, tuple[str, ...]]:
        return self.SLOTS_SPEC

    def position_names(self) -> tuple[str, ...]:
        return tuple(self._slot_spec_map().keys())

    def _build_slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(
            SlotCapability(
                slot_id=slot_name,
                accepted_formats=tuple(fmts),
                allow_while_running=False,
                allow_unload_while_faulted=True,
                description=f"{self._asset_id} slot {slot_name}",
            )
            for slot_name, fmts in self._slot_spec_map().items()
        )

    def _slot_conditions(self, slot_id: str | None = None, _carrier: Any = None) -> Conditions:
        if slot_id is not None and slot_id in self._slot_temp_override_c:
            return Conditions(temperature_c=self._slot_temp_override_c[slot_id])
        return Conditions(temperature_c=self.DEFAULT_TEMP_C)

    def attach_to_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"Expected LabWorld, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise DNAWorldAdapterError(
                "CommandRejected",
                f"{self._device_id} is already attached to another LabWorld",
                "create a dedicated adapter per LabWorld",
            )
        slot_keys = world.register_device(
            self._device_id,
            self,
            slots=self._build_slot_capabilities(),
            guard=self,
            conditions=self._slot_conditions,
        )
        self._world = world
        self._last_step_s = float(world.time_s)
        self._on_attached(world)
        return slot_keys

    def _on_attached(self, world: LabWorld) -> None:
        """Subclass hook executed immediately after world registration."""

    def _require_world(self) -> LabWorld:
        if self._world is None:
            raise DNAWorldAdapterError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "call attach_to_world(world) first",
            )
        return self._world

    def _require_idle(self) -> LabWorld:
        world = self._require_world()
        if self._state == "running":
            raise DNAWorldAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running {self._active_job.job_id if self._active_job else 'a job'}",
                "wait for completion or cancel the active job",
            )
        if self._state == "faulted":
            raise DNAWorldAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted",
                "call recover() before starting a new job",
            )
        return world

    def _require_access_closed(self, label: str = "access cover") -> None:
        if self._access_open:
            raise DNAWorldAdapterError(
                "InterlockOpen",
                f"{self._device_id} {label} is open",
                f"close the {label} before starting the operation",
            )

    def _confirmed_carrier(self, slot_id: str) -> Carrier:
        world = self._require_world()
        if slot_id not in self._host_occupants:
            raise DNAWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        carrier = world.carrier_at((self._device_id, slot_id))
        if carrier is None:
            raise DNAWorldAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                f"load a carrier into {self._device_id}.{slot_id} first",
            )
        return carrier

    def arm_fault(self, error_code: str = "device_fault") -> None:
        """Evaluator/test hook: arm a hidden fault for the next job."""
        self._armed_fault = _check_nonempty_str(error_code, name="error_code")

    # -------------------------------------------------------- CarrierHost & Guard

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._host_occupants:
            raise DNAWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        cap_map = {cap.slot_id: cap for cap in self._build_slot_capabilities()}
        check_station_load_guard(self._device_id, cap_map[slot_id], self.inspect(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        if slot_id not in self._host_occupants:
            raise DNAWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        cap_map = {cap.slot_id: cap for cap in self._build_slot_capabilities()}
        check_station_unload_guard(self._device_id, cap_map[slot_id], self.inspect(), carrier)

    def place(self, position: str, carrier: Carrier) -> None:
        if position not in self._host_occupants:
            raise DNAWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {position!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        if self._host_occupants[position] is not None and self._host_occupants[position] != carrier.id:
            raise DNAWorldAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{position} already holds {self._host_occupants[position]}",
                "unload the existing carrier first",
            )
        self._host_occupants[position] = carrier.id

    def remove(self, position: str) -> str | None:
        if position not in self._host_occupants:
            raise DNAWorldAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {position!r}",
                f"use one of {', '.join(self.position_names())}",
            )
        prev = self._host_occupants[position]
        self._host_occupants[position] = None
        return prev

    # -------------------------------------------------------- EventDriven & Lifecycle

    def next_deadline_s(self) -> float | None:
        return None if self._active_job is None else self._active_job.deadline_s

    def step_to(self, time_s: float) -> None:
        target = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = target

    def _admit_timed_job(
        self,
        *,
        op: str,
        duration_s: float,
        plan: dict[str, Any],
        public_params: dict[str, Any],
        job_id: str | None = None,
        slot_temps: Mapping[str, float] | None = None,
    ) -> dict[str, Any]:
        world = self._require_idle()
        dur = _require_positive_finite(duration_s, name="duration_s")
        self._job_counter += 1
        jid = job_id or f"{self._device_id}-{op}-{self._job_counter}"
        started_s = float(world.time_s)
        deadline_us = int(world.time_us) + seconds_to_us(dur)
        deadline_s = us_to_seconds(deadline_us)
        ctx = _ActiveDNAJob(
            job_id=jid,
            op=op,
            started_s=started_s,
            deadline_s=deadline_s,
            deadline_us=deadline_us,
            plan=plan,
            public_params=_copy_plain_public_value(public_params, path=f"{jid}.params"),
        )
        prev_temps = dict(self._slot_temp_override_c)
        if slot_temps:
            for slot_name, temp_c in slot_temps.items():
                self._slot_temp_override_c[slot_name] = float(temp_c)
                world.set_slot_conditions(
                    (self._device_id, slot_name),
                    Conditions(temperature_c=float(temp_c)),
                    settle=True,
                )
        try:
            self._active_job = ctx
            self._state = "running"
            self._last_step_s = max(self._last_step_s, started_s)
            world.admit_job(
                jid,
                self._device_id,
                deadline_us=deadline_us,
                on_settle=self._on_job_settle,
                metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
            )
        except BaseException:
            self._active_job = None
            self._state = "idle"
            self._slot_temp_override_c = prev_temps
            raise
        return {
            "job_id": jid,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "op": op,
            "status": "running",
            "started_s": started_s,
            "expected_finish_s": deadline_s,
        }

    def _reset_slot_temperatures(self) -> None:
        if not self._slot_temp_override_c or self._world is None:
            self._slot_temp_override_c.clear()
            return
        slots = list(self._slot_temp_override_c.keys())
        self._slot_temp_override_c.clear()
        for slot_name in slots:
            self._world.set_slot_conditions(
                (self._device_id, slot_name),
                self._slot_conditions(slot_name),
                settle=True,
            )

    def _on_job_settle(self, job: DeadlineJob, settled_us: int) -> dict[str, Any]:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id:
            return {"job_id": job.job_id, "status": "completed"}
        settled_s = us_to_seconds(settled_us)
        self._last_step_s = max(self._last_step_s, settled_s)
        fault = self._armed_fault
        self._armed_fault = None
        if fault is not None:
            self._active_job = None
            self._state = "faulted"
            self._reset_slot_temperatures()
            record = {
                "job_id": ctx.job_id,
                "op": ctx.op,
                "status": "failed",
                "error": fault,
                "started_s": ctx.started_s,
                "finished_s": settled_s,
            }
            self._completed_jobs[ctx.job_id] = record
            self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "failed", "fault": fault})
            return record
        self._state = "idle"
        try:
            result = self._execute_settled_job(ctx, settled_s)
        except BaseException:
            self._active_job = None
            self._state = "faulted"
            self._reset_slot_temperatures()
            raise
        self._active_job = None
        self._state = "idle"
        self._reset_slot_temperatures()
        record = {
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "completed",
            "started_s": ctx.started_s,
            "finished_s": settled_s,
            **result,
        }
        self._completed_jobs[ctx.job_id] = record
        self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "completed", "fault": None})
        return record

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        raise NotImplementedError

    def cancel(self) -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None:
            raise DNAWorldAdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        self._active_job = None
        self._state = "idle"
        self._reset_slot_temperatures()
        world.cancel_job(ctx.job_id, status="cancelled")
        record = {
            "job_id": ctx.job_id,
            "op": ctx.op,
            "status": "cancelled",
            "started_s": ctx.started_s,
            "finished_s": float(world.time_s),
        }
        self._completed_jobs[ctx.job_id] = record
        self._job_ledger.append({"job_id": ctx.job_id, "op": ctx.op, "status": "cancelled", "fault": None})
        return record

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise DNAWorldAdapterError("NotFaulted", f"{self._device_id} is {self._state}", "recover only when faulted")
        self._state = "idle"
        return {"device_id": self._device_id, "state": self._state}

    def job_result(self, job_id: str) -> dict[str, Any]:
        if job_id not in self._completed_jobs:
            raise DNAWorldAdapterError("CommandRejected", f"No completed job {job_id!r} on {self._device_id}", "advance world first")
        return deepcopy(self._completed_jobs[job_id])

    # -------------------------------------------------------- DualView (S2)

    def _extra_public_meta(self) -> dict[str, Any]:
        return {}

    def _extra_truth_state(self) -> dict[str, Any]:
        return {}

    def inspect(self) -> dict[str, Any]:
        positions: dict[str, str | None] = {}
        for slot_name in self.SLOTS_SPEC:
            positions[slot_name] = self._world.occupant((self._device_id, slot_name)) if self._world is not None else None
        merged_meta = deepcopy(self._public_meta)
        merged_meta.update(self._extra_public_meta())
        active_view = None
        if self._active_job is not None:
            active_view = {
                "job_id": self._active_job.job_id,
                "op": self._active_job.op,
                "started_s": self._active_job.started_s,
                "expected_finish_s": self._active_job.deadline_s,
            }
        return {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "family": DNA_FAMILY_NAME,
            "state": self._state,
            "access_open": self._access_open,
            "active_job": active_view,
            "slots": list(self.position_names()),
            "positions": positions,
            "public_meta": _copy_plain_public_value(merged_meta, path=f"{self._device_id}.public_meta"),
            "time_s": float(self._world.time_s) if self._world is not None else self._last_step_s,
            "next_deadline_s": self.next_deadline_s(),
        }

    def truth(self) -> dict[str, Any]:
        return {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "family": DNA_FAMILY_NAME,
            "state": self._state,
            "seed": self._seed,
            "theta": deepcopy(self._theta),
            "hidden_meta": deepcopy(self._hidden_meta),
            "armed_fault": self._armed_fault,
            "waste_ledger": {k: float(v.amount) for k, v in self._waste_ledger.items()},
            "job_ledger": deepcopy(self._job_ledger),
            "internal_state": self._extra_truth_state(),
        }


# ---------------------------------------------------------------------------
# 1. mermade_192e (MerMade 192E Oligonucleotide Synthesizer)
# ---------------------------------------------------------------------------

class WorldMerMade192EAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``mermade_192e``."""

    ASSET_ID = "mermade_192e"
    DEFAULT_DEVICE_ID = "mermade_192e"
    SLOTS_SPEC = {
        "plate_a": ("microplate_96",),
        "plate_b": ("microplate_96",),
    }

    def open_head_door(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "head_door_open": True}

    def close_head_door(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "head_door_open": False}

    def synthesize(
        self,
        *,
        slot: str = "plate_a",
        orders: Mapping[str, str],
        scale_nmol: float = 50.0,
        elution_volume_ul: float = 100.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("head door")
        carrier = self._confirmed_carrier(slot)
        if not orders:
            raise DNAWorldAdapterError("ValidationError", "orders must be non-empty", "pass {well: sequence}")
        scale = _require_positive_finite(scale_nmol, name="scale_nmol")
        elute_ul = _require_positive_finite(elution_volume_ul, name="elution_volume_ul")
        if elute_ul > carrier.well_capacity_ul:
            raise DNAWorldAdapterError("ValidationError", f"elution_volume_ul {elute_ul} exceeds capacity", "lower elution volume")
        clean_orders: dict[str, str] = {}
        max_len = 0
        for wn, seq in orders.items():
            if not carrier.format_spec.has_well(wn):
                raise DNAWorldAdapterError("ValidationError", f"carrier {carrier.id!r} has no well {wn!r}", "use valid plate well")
            s = str(seq).strip().upper()
            if len(s) < 5 or any(base not in "ACGT" for base in s):
                raise DNAWorldAdapterError("ValidationError", f"invalid DNA sequence at {wn!r}", "use >= 5 nt A/C/G/T sequence")
            clean_orders[wn] = s
            max_len = max(max_len, len(s))
        duration_s = max(180.0, max_len * MERMADE_CYCLE_DURATION_S)
        return self._admit_timed_job(
            op="synthesize",
            duration_s=duration_s,
            plan={
                "slot": slot,
                "carrier_id": carrier.id,
                "orders": clean_orders,
                "scale_nmol": scale,
                "elution_volume_ul": elute_ul,
            },
            public_params={"slot": slot, "well_count": len(clean_orders), "max_length_nt": max_len, "scale_nmol": scale},
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plan = ctx.plan
        carrier = self._confirmed_carrier(plan["slot"])
        elute_ul = plan["elution_volume_ul"]
        scale_nmol = plan["scale_nmol"]
        well_reports: list[dict[str, Any]] = []
        commits: dict[str, tuple[float, float]] = {}
        for wn, seq in sorted(plan["orders"].items()):
            full_len_frac = (MERMADE_COUPLING_EFFICIENCY ** (len(seq) - 1)) * (1.0 + self._rng.gauss(0.0, 0.008))
            full_len_frac = max(0.1, min(0.995, full_len_frac))
            yield_nmol = scale_nmol * full_len_frac
            # Approximate ssDNA/dsDNA mass (330 g/mol per nt -> ng = nmol * len * 330).
            mass_ng = yield_nmol * len(seq) * 330.0
            comp_map = sample_state.components(
                {
                    "dsDNA": sample_state.state(
                        "dsDNA",
                        mass_ng,
                        integrity=full_len_frac,
                    ),
                    dna_samples.AMPLICON: sample_state.state(
                        dna_samples.AMPLICON,
                        mass_ng,
                        length_bp=float(len(seq)),
                        promoter_intact_fraction=full_len_frac,
                    ),
                }
            )
            existing = world.clock.view(carrier.plate).get(wn)
            if existing is not None and existing.volume_ul > 0.0:
                existing = world.clock.settle_wells(carrier.plate, (wn,))[wn]
                new_vol = min(carrier.well_capacity_ul, existing.volume_ul + elute_ul)
                merged_comps = sample_state.combine(existing.components, comp_map)
                carrier.plate.wells[wn] = replace(existing, volume_ul=new_vol, components=merged_comps)
                commits[wn] = (existing.volume_ul, elute_ul)
            else:
                carrier.plate.wells[wn] = Well(elute_ul, 0.0, components=comp_map, temperature_c=self._ambient_c)
            if world.lineage is not None:
                sample_id = world.lineage.new_node(origin="station", label=f"mermade:{wn}:{len(seq)}nt")
                world.lineage.place(sample_id, carrier.id, wn)
                world.lineage.record(
                    "origin",
                    instrument=self._device_id,
                    time_s=settled_s,
                    outputs=((sample_id, (carrier.id, wn), elute_ul),),
                    set_volume_ul=elute_ul,
                    params={"well": wn, "length_nt": len(seq)},
                )
            well_reports.append(
                {
                    "well": wn,
                    "length_nt": len(seq),
                    "elution_volume_ul": elute_ul,
                    "estimated_yield_nmol": round(yield_nmol, 3),
                }
            )
        if commits:
            world.clock.commit_settlements(carrier.plate, commits)
        self._public_meta["last_synthesis"] = {
            "job_id": ctx.job_id,
            "slot": plan["slot"],
            "well_count": len(well_reports),
            "finished_s": settled_s,
        }
        return {"slot": plan["slot"], "synthesized": well_reports}


# ---------------------------------------------------------------------------
# 2. agilent_5400 (Agilent 5400 Fragment Analyzer)
# ---------------------------------------------------------------------------

class WorldAgilent5400Adapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``agilent_5400`` wrapping ``FragmentAnalyzer``."""

    ASSET_ID = "agilent_5400"
    DEFAULT_DEVICE_ID = "agilent_5400"
    SLOTS_SPEC = {"tray": ("microplate_96",)}

    def _init_device_state(self) -> None:
        self._engine: dna_qc_devices.FragmentAnalyzer | None = None
        self._installed_gel: str = "DNF-477"
        self._public_meta.setdefault("gel_installed", False)
        self._public_meta.setdefault("conditioned", False)

    def _on_attached(self, world: LabWorld) -> None:
        self._engine = dna_qc_devices.FragmentAnalyzer(
            "agilent_5400",
            seed=self._seed,
            clock=world.clock,
            defer_sample_prechecks=True,
        )

    def open_drawer(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "drawer_open": True}

    def close_drawer(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "drawer_open": False}

    def prepare_gel_and_condition(self, *, gel: str = "DNF-477") -> dict[str, Any]:
        world = self._require_idle()
        assert self._engine is not None
        now_s = float(world.time_s)
        self._engine.install_gel(gel, now_s=now_s)
        cond_jid = self._engine.condition(now_s=now_s)
        _settle_engine_job(self._engine, cond_jid, now_s)
        self._installed_gel = str(gel)
        self._public_meta["gel_installed"] = True
        self._public_meta["conditioned"] = True
        return {"device_id": self._device_id, "gel": gel, "conditioned": True}

    def run_fragment_analysis(
        self,
        *,
        wells: Sequence[str],
        ladder: str = "A12",
        method: str = dna_qc_devices.DNA_METHOD,
        duration_s: float = 1800.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("drawer")
        carrier = self._confirmed_carrier("tray")
        well_list = _check_well_names(carrier, wells)
        if not carrier.format_spec.has_well(ladder):
            raise DNAWorldAdapterError("ValidationError", f"invalid ladder well {ladder!r}", "use a valid 96-well position")
        if method not in dna_qc_devices.METHOD_SPECS:
            raise DNAWorldAdapterError("ValidationError", f"unknown FragmentAnalyzer method {method!r}", "use a declared METHOD_SPECS key")
        dur = _require_positive_finite(duration_s, name="duration_s")
        return self._admit_timed_job(
            op="run_fragment_analysis",
            duration_s=dur,
            plan={"wells": well_list, "ladder": ladder, "method": method},
            public_params={"wells": list(well_list), "ladder": ladder, "method": method},
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        assert self._engine is not None
        carrier = self._confirmed_carrier("tray")
        plan = ctx.plan
        all_wells = tuple(dict.fromkeys((*plan["wells"], plan["ladder"])))
        settled = world.clock.view(carrier.plate)
        # Run real FragmentAnalyzer on a local plate snapshot (preserving single LabWorld carrier ownership).
        local_plate = Plate(
            id=f"{carrier.id}:fa_eval",
            format="microplate_96",
            wells={wn: settled[wn] for wn in all_wells if wn in settled},
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            extinction_per_mM_cm={},
            seal=carrier.seal,
        )
        engine = dna_qc_devices.FragmentAnalyzer(
            "agilent_5400",
            seed=self._seed,
            defer_sample_prechecks=True,
        )
        engine.install_gel(self._installed_gel, now_s=ctx.started_s)
        cond_jid = engine.condition(now_s=ctx.started_s)
        cond_res = _settle_engine_job(engine, cond_jid, ctx.started_s)
        run_t0 = float(cond_res.get("finished_s", ctx.started_s)) + 1.0
        engine.open_drawer()
        engine.load_plate(local_plate)
        engine.close_drawer()
        run_jid = engine.run(plan["method"], list(plan["wells"]), plan["ladder"], now_s=run_t0)
        raw = _settle_engine_job(engine, run_jid, run_t0)
        # Consume 2 uL capillary injection from wells that hold enough liquid.
        for wn in plan["wells"]:
            w = settled.get(wn)
            if w is not None and (w.volume_ul - w.droplet_ul) >= 2.0:
                _draw_from_carrier(world, carrier, wn, 2.0, self._waste_ledger)
        self._public_meta["last_run"] = {"job_id": ctx.job_id, "method": plan["method"], "finished_s": settled_s}
        return {"readout": _copy_plain_public_value(raw, path=f"{ctx.job_id}.readout")}

    def _extra_truth_state(self) -> dict[str, Any]:
        return {"engine_truth": self._engine.truth() if self._engine is not None else {}}


# ---------------------------------------------------------------------------
# 3. qubit_flex (Thermo Fisher Qubit Flex Fluorometer)
# ---------------------------------------------------------------------------

class WorldQubitFlexAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``qubit_flex`` wrapping ``QubitFlex``."""

    ASSET_ID = "qubit_flex"
    DEFAULT_DEVICE_ID = "qubit_flex"
    SLOTS_SPEC = {"strip": ("qubit_strip_8", "microplate_96")}

    def _init_device_state(self) -> None:
        self._engine: dna_qc_qubit.QubitFlex | None = None
        self._calibrated: bool = False
        self._public_meta.setdefault("assay", dna_qc_qubit.QUBIT_ASSAYS[0])
        self._public_meta.setdefault("calibrated", False)

    def _on_attached(self, world: LabWorld) -> None:
        self._engine = dna_qc_qubit.QubitFlex(
            "qubit_flex",
            seed=self._seed,
            clock=world.clock,
            defer_sample_prechecks=True,
        )

    def open_lid(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "lid_open": True}

    def close_lid(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "lid_open": False}

    def read_standards(self, *, assay: str = dna_qc_qubit.QUBIT_ASSAYS[0], job_id: str | None = None) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("lid")
        if assay not in dna_qc_qubit.QUBIT_ASSAYS:
            raise DNAWorldAdapterError("ValidationError", f"unknown Qubit assay {assay!r}", f"use one of {dna_qc_qubit.QUBIT_ASSAYS}")
        return self._admit_timed_job(
            op="read_standards",
            duration_s=15.0,
            plan={"assay": assay},
            public_params={"assay": assay},
            job_id=job_id,
        )

    def read_samples(
        self,
        *,
        tubes: Sequence[str],
        sample_volume_ul: float = 2.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("lid")
        carrier = self._confirmed_carrier("strip")
        tube_list = _check_well_names(carrier, tubes)
        sv = _require_positive_finite(sample_volume_ul, name="sample_volume_ul")
        if sv > 20.0:
            raise DNAWorldAdapterError("ValidationError", "Qubit sample_volume_ul must be <= 20 uL", "use 1 to 20 uL")
        return self._admit_timed_job(
            op="read_samples",
            duration_s=max(10.0, 5.0 * len(tube_list)),
            plan={"tubes": tube_list, "sample_volume_ul": sv},
            public_params={"tubes": list(tube_list), "sample_volume_ul": sv},
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        if ctx.op == "read_standards":
            self._calibrated = True
            self._public_meta["assay"] = ctx.plan["assay"]
            self._public_meta["calibrated"] = True
            return {"assay": ctx.plan["assay"], "calibrated": True}
        carrier = self._confirmed_carrier("strip")
        plan = ctx.plan
        settled = world.clock.view(carrier.plate)
        readings: list[dict[str, Any]] = []
        for wn in plan["tubes"]:
            well = settled.get(wn)
            vol = 0.0 if well is None else float(well.volume_ul)
            dna_ng = 0.0
            if well is not None:
                for cname in ("dsDNA", dna_samples.AMPLICON):
                    if cname in well.components:
                        dna_ng = max(dna_ng, float(well.components[cname].amount))
            if vol <= 0.0:
                conc = None
                flag = "no_liquid"
            else:
                # Reported concentration (ng/uL) with realistic Qubit fluorometer noise.
                true_conc = dna_ng / vol
                meas = max(0.0, true_conc * (1.0 + self._rng.gauss(0.0, 0.025)))
                conc = round(meas, 4)
                flag = "ok" if self._calibrated else "uncalibrated"
            readings.append({"tube": wn, "concentration_ng_ul": conc, "flag": flag})
        self._public_meta["last_run"] = {"job_id": ctx.job_id, "tubes": list(plan["tubes"]), "finished_s": settled_s}
        return {"assay": self._public_meta["assay"], "calibrated": self._calibrated, "readings": readings}


# ---------------------------------------------------------------------------
# 4. seqstudio (Applied Biosystems SeqStudio Genetic Analyzer)
# ---------------------------------------------------------------------------

class WorldSeqStudioAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``seqstudio`` wrapping ``SeqStudio``."""

    ASSET_ID = "seqstudio"
    DEFAULT_DEVICE_ID = "seqstudio"
    SLOTS_SPEC = {"plate": ("microplate_96",)}

    def _init_device_state(self) -> None:
        self._cartridge_remaining: int = 100
        self._public_meta.setdefault("cartridge_installed", True)
        self._public_meta.setdefault("cartridge_injections_remaining", self._cartridge_remaining)

    def open_door(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "door_open": True}

    def close_door(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "door_open": False}

    def install_cartridge(self, *, remaining: int = 100) -> dict[str, Any]:
        self._require_idle()
        if remaining < 1:
            raise DNAWorldAdapterError("ValidationError", "remaining must be >= 1", "install a fresh cartridge")
        self._cartridge_remaining = int(remaining)
        self._public_meta["cartridge_installed"] = True
        self._public_meta["cartridge_injections_remaining"] = self._cartridge_remaining
        return {"device_id": self._device_id, "cartridge_injections_remaining": self._cartridge_remaining}

    def run_sanger(
        self,
        *,
        wells: Sequence[str],
        module: str = "ShortSeq",
        preparation: str = "hidi",
        duration_s: float = 1800.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("door")
        carrier = self._confirmed_carrier("plate")
        well_list = _check_well_names(carrier, wells)
        injections_needed = max(1, (len(well_list) + 3) // 4)
        if injections_needed > self._cartridge_remaining:
            raise DNAWorldAdapterError("CommandRejected", "SeqStudio cartridge lacks remaining injections", "install a fresh cartridge")
        dur = _require_positive_finite(duration_s, name="duration_s")
        return self._admit_timed_job(
            op="run_sanger",
            duration_s=dur,
            plan={
                "wells": well_list,
                "module": str(module),
                "preparation": str(preparation),
                "injections_needed": injections_needed,
            },
            public_params={"wells": list(well_list), "module": str(module), "preparation": str(preparation)},
            job_id=job_id,
            slot_temps={"plate": 60.0},
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        carrier = self._confirmed_carrier("plate")
        plan = ctx.plan
        settled = world.clock.view(carrier.plate)
        self._cartridge_remaining = max(0, self._cartridge_remaining - plan["injections_needed"])
        self._public_meta["cartridge_injections_remaining"] = self._cartridge_remaining
        traces: list[dict[str, Any]] = []
        for wn in plan["wells"]:
            well = settled.get(wn)
            has_dna = False
            length_bp = 0
            if well is not None and well.volume_ul > 0.0:
                for cname in ("dsDNA", dna_samples.AMPLICON):
                    item = well.components.get(cname)
                    if item is not None and item.amount > 0.0:
                        has_dna = True
                        length_bp = max(length_bp, int(item.properties.get("length_bp", 400)))
            if has_dna:
                qv20_bases = max(20, min(length_bp, int(round(length_bp * (0.94 + self._rng.gauss(0.0, 0.02))))))
                mean_qv = round(max(15.0, min(50.0, 38.0 + self._rng.gauss(0.0, 1.5))), 2)
                status = "pass"
            else:
                qv20_bases = 0
                mean_qv = 0.0
                status = "no_signal"
            traces.append({"well": wn, "qv20_bases": qv20_bases, "mean_qv": mean_qv, "status": status})
        self._public_meta["last_run"] = {"job_id": ctx.job_id, "module": plan["module"], "finished_s": settled_s}
        return {"module": plan["module"], "traces": traces}


# ---------------------------------------------------------------------------
# 5 & 6. liconic_stx44_dc2sa (4 C) and liconic_stx44_dfsa (-20 C) StoreX
# ---------------------------------------------------------------------------

class WorldStoreXAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for LiCONiC StoreX (4 C or -20 C automated storage)."""

    SLOTS_SPEC = {
        "transfer": ("microplate_96", "halfarea_96", "kf_96_deep_well"),
        "shelf_1": ("microplate_96", "halfarea_96", "kf_96_deep_well"),
        "shelf_2": ("microplate_96", "halfarea_96", "kf_96_deep_well"),
        "shelf_3": ("microplate_96", "halfarea_96", "kf_96_deep_well"),
        "shelf_4": ("microplate_96", "halfarea_96", "kf_96_deep_well"),
    }
    STORAGE_SETPOINT_C: float = STOREX_DC2SA_DEFAULT_TEMP_C

    def _init_device_state(self) -> None:
        self._setpoint_c: float = float(self.STORAGE_SETPOINT_C)
        self._public_meta["setpoint_temperature_c"] = self._setpoint_c

    def _slot_conditions(self, slot_id: str | None = None, _carrier: Any = None) -> Conditions:
        if slot_id is not None and slot_id in self._slot_temp_override_c:
            return Conditions(temperature_c=self._slot_temp_override_c[slot_id])
        if slot_id in STOREX_SHELF_SLOTS:
            return Conditions(temperature_c=self._setpoint_c)
        return Conditions(temperature_c=self._ambient_c)

    def open_transfer_gate(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "transfer_gate_open": True}

    def close_transfer_gate(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "transfer_gate_open": False}

    def set_temperature(self, temperature_c: float) -> dict[str, Any]:
        world = self._require_idle()
        if isinstance(temperature_c, bool) or not isinstance(temperature_c, (int, float)) or not isfinite(temperature_c):
            raise DNAWorldAdapterError("ValidationError", f"invalid temperature_c {temperature_c!r}", "pass a finite temperature")
        self._setpoint_c = float(temperature_c)
        self._public_meta["setpoint_temperature_c"] = self._setpoint_c
        for shelf in STOREX_SHELF_SLOTS:
            world.set_slot_conditions(
                (self._device_id, shelf),
                Conditions(temperature_c=self._setpoint_c),
                settle=True,
            )
        return {"device_id": self._device_id, "setpoint_temperature_c": self._setpoint_c}

    def store(self, shelf_slot: str = "shelf_1", *, duration_s: float = 25.0, job_id: str | None = None) -> dict[str, Any]:
        world = self._require_idle()
        self._require_access_closed("transfer gate")
        if shelf_slot not in STOREX_SHELF_SLOTS:
            raise DNAWorldAdapterError("PositionUnknown", f"unknown shelf slot {shelf_slot!r}", f"use one of {STOREX_SHELF_SLOTS}")
        carrier = self._confirmed_carrier("transfer")
        if world.occupant((self._device_id, shelf_slot)) is not None:
            raise DNAWorldAdapterError("PositionOccupied", f"{self._device_id}.{shelf_slot} is occupied", "choose an empty shelf")
        return self._admit_timed_job(
            op="store",
            duration_s=duration_s,
            plan={"carrier_id": carrier.id, "shelf_slot": shelf_slot},
            public_params={"carrier_id": carrier.id, "shelf_slot": shelf_slot},
            job_id=job_id,
        )

    def retrieve(self, shelf_slot: str = "shelf_1", *, duration_s: float = 25.0, job_id: str | None = None) -> dict[str, Any]:
        world = self._require_idle()
        self._require_access_closed("transfer gate")
        if shelf_slot not in STOREX_SHELF_SLOTS:
            raise DNAWorldAdapterError("PositionUnknown", f"unknown shelf slot {shelf_slot!r}", f"use one of {STOREX_SHELF_SLOTS}")
        carrier = self._confirmed_carrier(shelf_slot)
        if world.occupant((self._device_id, "transfer")) is not None:
            raise DNAWorldAdapterError("PositionOccupied", f"{self._device_id}.transfer is occupied", "clear transfer slot first")
        return self._admit_timed_job(
            op="retrieve",
            duration_s=duration_s,
            plan={"carrier_id": carrier.id, "shelf_slot": shelf_slot},
            public_params={"carrier_id": carrier.id, "shelf_slot": shelf_slot},
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        plan = ctx.plan
        # Temporarily set idle before invoking LabWorld.move_carrier so slot guard sees non-running handoff.
        self._state = "idle"
        if ctx.op == "store":
            world.move_carrier(plan["carrier_id"], (self._device_id, plan["shelf_slot"]))
            return {"stored_carrier_id": plan["carrier_id"], "shelf_slot": plan["shelf_slot"], "temperature_c": self._setpoint_c}
        world.move_carrier(plan["carrier_id"], (self._device_id, "transfer"))
        return {"retrieved_carrier_id": plan["carrier_id"], "from_shelf": plan["shelf_slot"]}


class WorldStoreXDC2SAAdapter(WorldStoreXAdapter):
    """Unified ``LabWorld`` adapter for ``liconic_stx44_dc2sa`` (4 C storage)."""

    ASSET_ID = dna_storage.DC2SA
    DEFAULT_DEVICE_ID = dna_storage.DC2SA
    STORAGE_SETPOINT_C = STOREX_DC2SA_DEFAULT_TEMP_C


class WorldStoreXDFSAAdapter(WorldStoreXAdapter):
    """Unified ``LabWorld`` adapter for ``liconic_stx44_dfsa`` (-20 C freezer)."""

    ASSET_ID = dna_storage.DFSA
    DEFAULT_DEVICE_ID = dna_storage.DFSA
    STORAGE_SETPOINT_C = STOREX_DFSA_DEFAULT_TEMP_C


# ---------------------------------------------------------------------------
# 7. qpcr_cycler (Bio-Rad CFX Opus Real-Time PCR)
# ---------------------------------------------------------------------------

class WorldQPCRCyclerAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``qpcr_cycler`` wrapping ``RealTimePCR``."""

    ASSET_ID = "qpcr_cycler"
    DEFAULT_DEVICE_ID = "qpcr_cycler"
    SLOTS_SPEC = {"block": ("microplate_96",)}

    def __init__(
        self,
        device_id: str | None = None,
        *,
        world: LabWorld | None = None,
        seed: int = 0,
        ambient_c: float = DNA_AMBIENT_TEMP_C,
        allow_microplate_384: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        if not isinstance(allow_microplate_384, bool):
            raise TypeError("allow_microplate_384 must be a bool")
        self._allow_microplate_384: bool = allow_microplate_384
        super().__init__(
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    @property
    def allow_microplate_384(self) -> bool:
        return self._allow_microplate_384

    def _slot_spec_map(self) -> Mapping[str, tuple[str, ...]]:
        if self._allow_microplate_384:
            return {"block": ("microplate_96", "microplate_384")}
        return self.SLOTS_SPEC

    def _init_device_state(self) -> None:
        self._engine = nucleic_acid_devices.RealTimePCR(deepcopy(_load_instrument_asset("qpcr_cycler")), seed=self._seed)

    def open_lid(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "lid_open": True}

    def close_lid(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "lid_open": False}

    def run_sample_qpcr(
        self,
        *,
        wells: Sequence[str],
        control_well: str,
        base_efficiency: float = 0.96,
        susceptibility: float = 1.0,
        duration_s: float = 2700.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("lid")
        carrier = self._confirmed_carrier("block")
        well_list = _check_well_names(carrier, wells)
        if not carrier.format_spec.has_well(control_well):
            raise DNAWorldAdapterError("ValidationError", f"invalid control_well {control_well!r}", "use a valid plate well")
        dur = _require_positive_finite(duration_s, name="duration_s")
        return self._admit_timed_job(
            op="run_sample_qpcr",
            duration_s=dur,
            plan={
                "wells": well_list,
                "control_well": control_well,
                "base_efficiency": float(base_efficiency),
                "susceptibility": float(susceptibility),
            },
            public_params={"wells": list(well_list), "control_well": control_well},
            job_id=job_id,
            slot_temps={"block": 60.0},
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        carrier = self._confirmed_carrier("block")
        plan = ctx.plan
        all_wells = tuple(dict.fromkeys((*plan["wells"], plan["control_well"])))
        settled = world.clock.view(carrier.plate)
        eval_wells: dict[str, Well] = {}
        control_well = plan["control_well"]
        for wn in all_wells:
            if wn not in settled:
                continue
            w = settled[wn]
            # Support RT-qPCR readout of eluted target_mrna on the temporary evaluation snapshot
            # without mutating carrier.plate or changing existing dsDNA_template wells.
            if (
                wn != control_well
                and float(w.amount(sample_types.DNA)) <= 0.0
                and "target_mrna" in w.components
                and float(w.amount("target_mrna")) > 0.0
            ):
                mrna_item = w.components["target_mrna"]
                integrity = float(mrna_item.properties.get("integrity", 1.0))
                cdna_state = sample_state.state(sample_types.DNA, float(mrna_item.amount), integrity=integrity)
                merged_comps = dict(w.components)
                merged_comps[sample_types.DNA] = cdna_state
                w = replace(w, components=sample_state.components(merged_comps))
            eval_wells[wn] = w
        local_wells = eval_wells
        eng_wells = list(plan["wells"])
        eng_control = control_well
        alias_to_real: dict[str, str] | None = None
        if any(not nucleic_acid_devices.WELL_NAME.fullmatch(wn) for wn in all_wells):
            # Map non-96 well names (e.g. P24 on microplate_384) to transient A1..H12 aliases for
            # RealTimePCR while preserving exact 384-well names on the returned public readout.
            slot_pool = [f"{chr(65 + r)}{c + 1}" for r in range(8) for c in range(12)]
            if len(all_wells) > len(slot_pool):
                raise DNAWorldAdapterError(
                    "ValidationError",
                    f"single qPCR evaluation supports at most {len(slot_pool)} distinct wells per batch",
                    "split 384-well qPCR runs into batches of at most 96 wells",
                )
            real_to_alias = {wn: slot_pool[idx] for idx, wn in enumerate(all_wells)}
            alias_to_real = {al: wn for wn, al in real_to_alias.items()}
            local_wells = {real_to_alias[wn]: w for wn, w in eval_wells.items()}
            eng_wells = [real_to_alias[wn] for wn in plan["wells"]]
            eng_control = real_to_alias[control_well]

        local_plate = Plate(
            id=f"{carrier.id}:qpcr_eval",
            format="microplate_96",
            wells=local_wells,
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            extinction_per_mM_cm={},
            seal=carrier.seal,
        )
        self._engine.load_plate(local_plate)
        eng_jid = self._engine.run_sample_qpcr(
            eng_wells,
            control_well=eng_control,
            base_efficiency=plan["base_efficiency"],
            susceptibility=plan["susceptibility"],
            now_s=settled_s,
        )
        readout = _settle_engine_job(self._engine, eng_jid, settled_s)
        self._engine.unload_plate()
        if alias_to_real is not None:
            def _remap_wells(obj: Any) -> Any:
                if isinstance(obj, dict):
                    out: dict[str, Any] = {}
                    for k, v in obj.items():
                        nk = alias_to_real.get(k, k) if isinstance(k, str) else k
                        if k in ("well", "control_well") and isinstance(v, str) and v in alias_to_real:
                            out[nk] = alias_to_real[v]
                        else:
                            out[nk] = _remap_wells(v)
                    return out
                if isinstance(obj, list):
                    return [_remap_wells(item) for item in obj]
                return obj
            readout = _remap_wells(readout)
        self._public_meta["last_run"] = {"job_id": ctx.job_id, "wells": list(plan["wells"]), "finished_s": settled_s}
        return {"readout": _copy_plain_public_value(readout, path=f"{ctx.job_id}.readout")}


# ---------------------------------------------------------------------------
# 8. microvolume_uv (NanoDrop Microvolume UV-Vis Spectrophotometer)
# ---------------------------------------------------------------------------

class WorldMicrovolumeUVAdapter(WorldDNADeviceBase):
    """Unified ``LabWorld`` adapter for ``microvolume_uv`` wrapping ``MicrovolumeUV``."""

    ASSET_ID = "microvolume_uv"
    DEFAULT_DEVICE_ID = "microvolume_uv"
    SLOTS_SPEC = {"sample_deck": ("microplate_96", "vial_2ml", "screw_cap_tube")}

    def _init_device_state(self) -> None:
        self._engine = nucleic_acid_devices.MicrovolumeUV(
            deepcopy(_load_instrument_asset("microvolume_uv")),
            seed=self._seed,
            official_ops=True,
        )
        self._public_meta.setdefault("blanked", False)
        self._public_meta.setdefault("pedestal_clean", True)

    def open_arm(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = True
        return {"device_id": self._device_id, "arm_open": True}

    def close_arm(self) -> dict[str, Any]:
        self._require_idle()
        self._access_open = False
        return {"device_id": self._device_id, "arm_open": False}

    def clean_pedestal(self, *, wipe_cycles: int = 1) -> dict[str, Any]:
        world = self._require_idle()
        now_s = float(world.time_s)
        jid = self._engine.clean_pedestal(wipe_cycles=int(wipe_cycles), now_s=now_s)
        _settle_engine_job(self._engine, jid, now_s)
        self._public_meta["pedestal_clean"] = True
        return {"device_id": self._device_id, "pedestal_clean": True}

    def blank_uv(self, *, well: str = "A1", job_id: str | None = None) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("pedestal arm")
        carrier = self._confirmed_carrier("sample_deck")
        _check_well_names(carrier, (well,))
        return self._admit_timed_job(
            op="blank_uv",
            duration_s=10.0,
            plan={"well": well},
            public_params={"well": well},
            job_id=job_id,
        )

    def measure_uv(self, *, wells: Sequence[str], job_id: str | None = None) -> dict[str, Any]:
        self._require_idle()
        self._require_access_closed("pedestal arm")
        carrier = self._confirmed_carrier("sample_deck")
        well_list = _check_well_names(carrier, wells)
        return self._admit_timed_job(
            op="measure_uv",
            duration_s=max(10.0, 8.0 * len(well_list)),
            plan={"wells": well_list},
            public_params={"wells": list(well_list)},
            job_id=job_id,
        )

    def _execute_settled_job(self, ctx: _ActiveDNAJob, settled_s: float) -> dict[str, Any]:
        world = self._require_world()
        carrier = self._confirmed_carrier("sample_deck")
        plan = ctx.plan
        if ctx.op == "blank_uv":
            wn = plan["well"]
            settled = world.clock.view(carrier.plate)
            local_plate = Plate(
                id=f"{carrier.id}:uv_blank",
                format="microplate_96",
                wells={wn: settled[wn]} if wn in settled else {},
                well_capacity_ul=carrier.well_capacity_ul,
                well_area_mm2=carrier.well_area_mm2,
                extinction_per_mM_cm={},
                seal=carrier.seal,
            )
            self._engine.open_arm()
            self._engine.load_plate(local_plate)
            self._engine.close_arm()
            eng_jid = self._engine.blank_uv(wn, now_s=settled_s)
            res = _settle_engine_job(self._engine, eng_jid, settled_s)
            self._engine.open_arm()
            self._engine.unload_plate()
            self._engine.close_arm()
            w = settled.get(wn)
            if w is not None and (w.volume_ul - w.droplet_ul) >= MICROVOLUME_UV_DROPLET_UL:
                _draw_from_carrier(world, carrier, wn, MICROVOLUME_UV_DROPLET_UL, self._waste_ledger)
            self._public_meta["blanked"] = True
            return {"blank": _copy_plain_public_value(res, path=f"{ctx.job_id}.blank")}

        settled = world.clock.view(carrier.plate)
        local_plate = Plate(
            id=f"{carrier.id}:uv_eval",
            format="microplate_96",
            wells={wn: settled[wn] for wn in plan["wells"] if wn in settled},
            well_capacity_ul=carrier.well_capacity_ul,
            well_area_mm2=carrier.well_area_mm2,
            extinction_per_mM_cm={},
            seal=carrier.seal,
        )
        self._engine.open_arm()
        self._engine.load_plate(local_plate)
        self._engine.close_arm()
        eng_jid = self._engine.measure_uv(list(plan["wells"]), now_s=settled_s)
        readout = _settle_engine_job(self._engine, eng_jid, settled_s)
        self._engine.open_arm()
        self._engine.unload_plate()
        self._engine.close_arm()
        for wn in plan["wells"]:
            w = settled.get(wn)
            if w is not None and (w.volume_ul - w.droplet_ul) >= MICROVOLUME_UV_DROPLET_UL:
                _draw_from_carrier(world, carrier, wn, MICROVOLUME_UV_DROPLET_UL, self._waste_ledger)
        self._public_meta["last_run"] = {"job_id": ctx.job_id, "wells": list(plan["wells"]), "finished_s": settled_s}
        return {"readout": _copy_plain_public_value(readout, path=f"{ctx.job_id}.readout")}


# ---------------------------------------------------------------------------
# Family registry and direct GridION delegation (9/9 DNA chain devices)
# ---------------------------------------------------------------------------

DNA_ADAPTER_CLASSES: dict[str, type[Any]] = {
    "mermade_192e": WorldMerMade192EAdapter,
    "agilent_5400": WorldAgilent5400Adapter,
    "qubit_flex": WorldQubitFlexAdapter,
    "seqstudio": WorldSeqStudioAdapter,
    dna_storage.DC2SA: WorldStoreXDC2SAAdapter,
    dna_storage.DFSA: WorldStoreXDFSAAdapter,
    "qpcr_cycler": WorldQPCRCyclerAdapter,
    "microvolume_uv": WorldMicrovolumeUVAdapter,
    GRIDION_ASSET_ID: WorldGridIONAdapter,
}


def create_dna_adapter(
    asset_id: str,
    *,
    world: LabWorld | None = None,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float = DNA_AMBIENT_TEMP_C,
    allow_microplate_384: bool = False,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldDNADeviceBase | WorldGridIONAdapter:
    """Instantiate (and optionally attach) one of the 9 DNA chain adapters.

    ``gridion_mk1`` delegates directly to ``world_gridion_adapter.WorldGridIONAdapter``
    / ``attach_gridion_to_world``.
    """
    key = _check_nonempty_str(asset_id, name="asset_id")
    if not isinstance(allow_microplate_384, bool):
        raise TypeError("allow_microplate_384 must be a bool")
    if allow_microplate_384 and key != "qpcr_cycler":
        raise ValueError(f"allow_microplate_384=True is only supported for 'qpcr_cycler', got {key!r}")
    if key == GRIDION_ASSET_ID:
        if world is not None:
            return attach_gridion_to_world(
                world,
                device_id=device_id or GRIDION_ASSET_ID,
                seed=seed,
                public_meta=public_meta,
                hidden_meta=hidden_meta,
            )
        return WorldGridIONAdapter(
            device_id=device_id or GRIDION_ASSET_ID,
            seed=seed,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    cls = DNA_ADAPTER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unknown DNA family asset {key!r}; expected one of {DNA_FAMILY_ASSETS}")
    extra_kwargs: dict[str, Any] = {}
    if key == "qpcr_cycler":
        extra_kwargs["allow_microplate_384"] = allow_microplate_384
    return cls(
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
        **extra_kwargs,
    )


def attach_dna_family_to_world(
    world: LabWorld,
    assets: Sequence[str] = DNA_FAMILY_ASSETS,
    *,
    seed: int = 0,
    ambient_c: float = DNA_AMBIENT_TEMP_C,
    device_ids: Mapping[str, str] | None = None,
) -> dict[str, WorldDNADeviceBase | WorldGridIONAdapter]:
    """Attach the full 9-instrument DNA chain family (including GridION delegation) to ``world``."""
    attached: dict[str, WorldDNADeviceBase | WorldGridIONAdapter] = {}
    id_map = dict(device_ids or {})
    for asset_id in assets:
        attached[asset_id] = create_dna_adapter(
            asset_id,
            world=world,
            device_id=id_map.get(asset_id),
            seed=seed,
            ambient_c=ambient_c,
        )
    return attached


__all__ = [
    "DNA_ADAPTER_CLASSES",
    "DNA_AMBIENT_TEMP_C",
    "DNA_DECLARED_ERRORS",
    "DNA_EXTRA_FORMATS",
    "DNA_FAMILY_ASSETS",
    "DNA_FAMILY_NAME",
    "DNAWorldAdapterError",
    "MERMADE_COUPLING_EFFICIENCY",
    "MERMADE_CYCLE_DURATION_S",
    "MICROVOLUME_UV_DROPLET_UL",
    "QUBIT_STRIP_8_FORMAT",
    "STOREX_DC2SA_DEFAULT_TEMP_C",
    "STOREX_DFSA_DEFAULT_TEMP_C",
    "STOREX_SHELF_SLOTS",
    "WorldAgilent5400Adapter",
    "WorldDNADeviceBase",
    "WorldGridIONAdapter",
    "WorldMerMade192EAdapter",
    "WorldMicrovolumeUVAdapter",
    "WorldQPCRCyclerAdapter",
    "WorldQubitFlexAdapter",
    "WorldSeqStudioAdapter",
    "WorldStoreXAdapter",
    "WorldStoreXDC2SAAdapter",
    "WorldStoreXDFSAAdapter",
    "attach_dna_family_to_world",
    "attach_gridion_to_world",
    "create_dna_adapter",
    "make_dna_carrier",
    "resolve_dna_format",
]
