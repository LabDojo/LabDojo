"""Phase 3A unified-world adapter for the inert orbital microplate shaker (``plate_shaker``).

Wraps ``PlateShaker`` in its legacy default pilot mode (``clock=None``, ``official_ops=False``)
without rewriting physics equations, altering default device parameters, or mutating
``plate_devices.py``, legacy ``Workcell``, or ``LabWorld`` core semantics:

1. Declares public slot ``(device_id, "nest")`` (default ``("shaker", "nest")``) with
   ``SlotCapability`` accepting ``microplate_96``, ``require_access_open=False`` (open deck,
   no lid/door), ``allow_while_running=False``, and ``allow_unload_while_faulted=False``
   (matching ``instrument_assets.toml`` where both ``load_plate`` and ``unload_plate`` require
   ``idle`` state).
2. Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
   and ``LifecycleControl`` on top of ``station_protocol``.
3. Follows the exact live ``Plate`` object identity owned by the seated ``Carrier`` in
   ``LabWorld`` (zero cloning or replacement of the tracked ``Plate``).
4. Admits and settles shake jobs through ``LabWorld.admit_device_job`` and public deadlines:
   - ``next_deadline_s()`` exposes only the public planned finish time (never peeks mid-run
     ``motion_stopped`` faults, S18).
   - Armed mid-run ``motion_stopped`` faults execute through a parent-bound private internal
     phase at the exact fault timestamp, settling partial shaking once and transitioning to
     ``faulted`` without exposing a public phase job ID or leaking fault timing.
   - Normal completion, early ``stop_shake`` / ``cancel``, and mid-run fault each settle
     ``PlateShaker`` inside ``world.clock.settled(live_plate)`` at most once so whole and
     segmented advancement, parallel devices, and ambient bench evaporation conserve liquid
     and dye exactly without double-settling.
5. Preserves S2 public/evaluator separation: ``inspect()`` exposes only public operator state
   (redacting ``"leaky"`` seals to ``"sealed"`` and omitting hidden fault schedules, splash
   ledgers, and ``hidden_meta``); ``truth()`` exposes evaluator-only ledgers and hidden state.
   Legacy ``clock`` and ``official_ops`` extensions remain deferred in the Phase 3 ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
import tomllib
from types import MappingProxyType
from typing import Any, Literal

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import Plate
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
)
from labdojo.simulator.plate_devices import PlateShaker, public_seal
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    DeadlineError,
    DeadlineJob,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import OCCUPIED, SlotError, SlotKey


SHAKER_SLOT_ID: str = "nest"
SHAKER_ASSET_ID: str = "plate_shaker"
_DEADLINE_TOL_S: float = 1e-6


def load_shaker_asset(asset_id: str = SHAKER_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the plate shaker asset definition from ``instrument_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "instrument_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    if "shake_plate" not in asset.get("capabilities", ()):
        raise ValueError(f"Asset {key!r} does not declare shake_plate capability")
    return asset


def _extract_carrier_id(carrier: Any) -> str:
    if isinstance(carrier, CarrierDescriptor):
        return carrier.carrier_id
    if isinstance(carrier, str):
        return _check_nonempty_str(carrier, name="carrier_id")
    cid = getattr(carrier, "id", None)
    if isinstance(cid, str) and cid and cid == cid.strip():
        return cid
    raise TypeError(f"expected CarrierDescriptor, Carrier, or carrier_id string, got {type(carrier).__name__}")


def _extract_carrier_format(carrier: Any) -> str | None:
    if isinstance(carrier, CarrierDescriptor):
        return carrier.format
    fmt = getattr(carrier, "format", None)
    return fmt if isinstance(fmt, str) else None


def _extract_carrier_sealed_hint(carrier: Any) -> bool | None:
    if isinstance(carrier, CarrierDescriptor):
        return bool(carrier.sealed)
    sealed = getattr(carrier, "sealed", None)
    if isinstance(sealed, bool):
        return sealed
    seal = getattr(carrier, "seal", None)
    if isinstance(seal, str):
        return seal != "none"
    return None


@dataclass
class _ActiveShakeContext:
    world_job_id: str
    inner_job_id: str
    plate_id: str
    started_us: int
    started_s: float
    deadline_us: int
    deadline_s: float
    parameters: dict[str, float]
    fault_us: int | None = None
    settled_inner_job: dict[str, Any] | None = None


class WorldPlateShakerAdapter:
    """Unified ``LabWorld`` adapter wrapping ``PlateShaker`` in legacy default pilot mode.

    The adapter never owns top-level carriers or advances ``LabWorld.clock`` on its own.
    Carriers enter and leave ``(device_id, "nest")`` through ``LabWorld.register_carrier``,
    ``LabWorld.move_carrier``, or ``LabWorld.unregister_carrier``, and shake jobs complete,
    stop, or fault through ``LabWorld``'s ``EventDrivenDevice`` deadline scheduler.
    """

    KEY = SHAKER_ASSET_ID
    SLOT_ID = SHAKER_SLOT_ID

    def __init__(
        self,
        device_id: str = "shaker",
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = SHAKER_ASSET_ID,
        parameters: Mapping[str, Any] | None = None,
        seed: Any = 0,
        faults: Mapping[int, str] | None = None,
        fault_stop_fractions: Mapping[int, float] | None = None,
        official_ops: bool = False,
        track_spilled_components: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if not isinstance(official_ops, bool):
            raise TypeError("official_ops must be a bool")
        if type(track_spilled_components) is not bool:
            raise TypeError("track_spilled_components must be a bool")
        if official_ops:
            raise ValueError(
                "plate_shaker official_ops mode is deferred in the Phase 3 acceptance ledger "
                "and is not enabled in this Phase 3A pilot slice"
            )

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_shaker_asset(self._asset_id)
        if "shake_plate" not in resolved_asset.get("capabilities", ()):
            raise ValueError(f"Asset {self._asset_id!r} must declare 'shake_plate'")
        nest_port = resolved_asset.get("ports", {}).get(SHAKER_SLOT_ID)
        if not isinstance(nest_port, Mapping) or nest_port.get("capacity") != 1:
            raise ValueError("Shaker asset must declare a single-capacity 'nest' port")
        accepted = tuple(nest_port.get("accepts", ("microplate_96",)))
        if not accepted:
            raise ValueError("Shaker nest port must declare at least one accepted carrier format")
        self._accepted_formats: tuple[str, ...] = accepted

        if parameters is not None and not isinstance(parameters, Mapping):
            raise TypeError("parameters must be a mapping or None")
        instance: dict[str, Any] = {"id": self._device_id}
        if parameters is not None:
            instance["parameters"] = deepcopy(dict(parameters))

        if faults is not None and not isinstance(faults, Mapping):
            raise TypeError("faults must be a mapping of job_number -> fault_name or None")
        resolved_faults: dict[int, str] | None = dict(faults) if faults is not None else None
        resolved_stop_fractions: dict[int, float] = {}
        if fault_stop_fractions is not None:
            if not isinstance(fault_stop_fractions, Mapping):
                raise TypeError("fault_stop_fractions must be a mapping of job_number -> float or None")
            for k, v in fault_stop_fractions.items():
                if type(k) is not int or k < 1:
                    raise ValueError("fault_stop_fractions keys must be positive integer job numbers")
                if resolved_faults is None or k not in resolved_faults:
                    raise ValueError(f"fault_stop_fractions job {k} has no matching armed fault")
                if resolved_faults[k] not in PlateShaker.midrun_faults:
                    raise ValueError(
                        f"fault_stop_fractions job {k} requires a mid-run fault, not {resolved_faults[k]!r}"
                    )
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ValueError("fault_stop_fractions values must be finite numbers strictly between 0 and 1")
                fv = float(v)
                if not isfinite(fv) or not (0.0 < fv < 1.0):
                    raise ValueError("fault_stop_fractions values must be finite numbers strictly between 0 and 1")
                resolved_stop_fractions[k] = fv

        # Keep legacy default mode (clock=None, official_ops=False) so PlateShaker retains
        # its exact historical mixing, splash, crosstalk, and under-film droplet physics.
        self._shaker = PlateShaker(
            resolved_asset,
            instance,
            seed=seed,
            faults=resolved_faults,
            official_ops=False,
            track_spilled_components=track_spilled_components,
        )
        for job_num, frac in resolved_stop_fractions.items():
            assert resolved_faults is not None
            self._shaker.inject_fault(resolved_faults[job_num], job_number=job_num, stop_fraction=frac)
        self._shaker.clock = None

        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )
        self._conditions = conditions
        self._positions: dict[str, str | None] = {SHAKER_SLOT_ID: None}
        self._positions_view: Mapping[str, str | None] = MappingProxyType(self._positions)
        self._seated_sealed_hint: bool | None = None
        self._world: LabWorld | None = None
        self._active: _ActiveShakeContext | None = None
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}

        if world is not None:
            self.attach_world(world)

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = "shaker",
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldPlateShakerAdapter":
        """Create an adapter, attach it to ``world``, register it in ``world``, and return it."""
        adapter = cls(device_id, world=world, conditions=conditions, **kwargs)
        world.register_device(adapter.id, adapter, conditions=conditions)
        return adapter

    def attach_world(self, world: LabWorld) -> "WorldPlateShakerAdapter":
        """Bind this adapter to ``world`` so it follows live ``Carrier.plate`` objects."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SlotError(
                "CommandRejected",
                f"Shaker {self._device_id} is already attached to world {self._world.world_id!r}",
                "create a separate adapter per LabWorld",
            )
        self._world = world
        self._last_step_s = max(self._last_step_s, float(world.time_s))
        if self._shaker._active is None and world.time_s > self._shaker._time_s:
            self._shaker.advance_to(world.time_s)
        self._sync_seated_plate()
        return self

    attach = attach_world

    # ------------------------------------------------------------------ properties

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def slot_id(self) -> str:
        return SHAKER_SLOT_ID

    @property
    def slot_key(self) -> SlotKey:
        return (self._device_id, SHAKER_SLOT_ID)

    @property
    def state(self) -> DeviceState:
        return self._shaker._state  # type: ignore[return-value]

    @property
    def positions(self) -> Mapping[str, str | None]:
        return self._positions_view

    @property
    def loaded_carrier_id(self) -> str | None:
        return self._positions[SHAKER_SLOT_ID]

    @property
    def loaded_plate(self) -> Plate | None:
        """Return the exact live ``Plate`` object seated on ``shaker/nest``, or ``None`` if empty."""
        cid = self._positions[SHAKER_SLOT_ID]
        if cid is None:
            return None
        synced = self._sync_seated_plate()
        if synced is not None:
            return synced
        return self._shaker._plate

    @property
    def active_job_id(self) -> str | None:
        return self._active.world_job_id if self._active is not None else None

    @property
    def shaker(self) -> PlateShaker:
        """Direct access to the wrapped ``PlateShaker`` for evaluator parity checks."""
        return self._shaker

    @property
    def conditions(self) -> Conditions | Callable[..., Conditions] | None:
        """Optional Conditions provider automatically picked up by ``LabWorld.register_device``."""
        return self._conditions

    @property
    def parameters(self) -> dict[str, Any]:
        return deepcopy(self._shaker.parameters)

    # ------------------------------------------------------------------ slot capability & guards

    def position_names(self) -> tuple[str, ...]:
        return (SHAKER_SLOT_ID,)

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return (
            SlotCapability(
                slot_id=SHAKER_SLOT_ID,
                accepted_formats=self._accepted_formats,
                require_access_open=False,
                allow_while_running=False,
                allow_unload_while_faulted=False,
                description="Microplate shaker orbital deck nest (open deck, no lid/door)",
            ),
        )

    def _check_slot_id(self, slot_id: object) -> str:
        if slot_id != SHAKER_SLOT_ID:
            raise DeviceFault(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use {SHAKER_SLOT_ID!r}",
            )
        return SHAKER_SLOT_ID

    def _require_idle(self, op: str) -> None:
        st = self._shaker._state
        if st == "faulted":
            raise DeviceFault(
                "DeviceFaulted",
                f"{self._device_id} is faulted and cannot execute {op}",
                f"call recover on {self._device_id} before {op}",
            )
        if st == "running":
            raise SlotError(
                "DeviceBusy",
                f"{self._device_id} is running an active shake job and cannot execute {op}",
                f"wait for the active shake on {self._device_id} to settle or stop it first",
            )

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        self._check_slot_id(slot_id)
        self._require_idle("load")
        fmt = _extract_carrier_format(carrier)
        if fmt is not None and fmt not in self._accepted_formats:
            raise DeviceFault(
                "WrongFormat",
                f"{self._device_id}.{SHAKER_SLOT_ID} does not accept carrier format {fmt!r}",
                f"use a carrier with format in {self._accepted_formats}",
            )
        if self._positions[SHAKER_SLOT_ID] is not None:
            raise SlotError(
                "PositionOccupied",
                f"{self._device_id}.{SHAKER_SLOT_ID} already holds carrier {self._positions[SHAKER_SLOT_ID]}",
                f"unload {self._device_id}.{SHAKER_SLOT_ID} before loading another carrier",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        self._check_slot_id(slot_id)
        self._require_idle("unload")
        cid = _extract_carrier_id(carrier)
        seated = self._positions[SHAKER_SLOT_ID]
        if seated is None or seated != cid:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} does not hold carrier {cid}",
                f"check carrier location before unloading {self._device_id}.{SHAKER_SLOT_ID}",
            )

    # ------------------------------------------------------------------ CarrierHost

    def _sync_seated_plate(self) -> Plate | None:
        """Bind the exact live ``Carrier.plate`` owned by ``LabWorld`` into ``self._shaker``."""
        cid = self._positions[SHAKER_SLOT_ID]
        if cid is None:
            return None
        if self._world is None or not self._world.has_carrier(cid):
            return None
        if cid not in self._world.carriers:
            return None
        live_plate = self._world.get_carrier(cid).plate
        if self._shaker._plate is live_plate:
            return live_plate
        if self._shaker._plate is not None and self._shaker._plate is not live_plate:
            if self._shaker._state != "idle":
                raise SlotError(
                    "CommandRejected",
                    f"{self._device_id} nest plate binding diverged while {self._shaker._state}",
                    f"resolve active state on {self._device_id} before rebinding carrier {cid}",
                )
            self._shaker.unload_plate()
        if self._shaker._plate is None:
            if self._shaker._state == "idle":
                self._shaker.load_plate(live_plate)
            else:
                self._shaker._plate = live_plate
        return live_plate

    def place(self, position: str, carrier: Any) -> dict[str, Any]:
        """Seat a carrier handle into ``shaker/nest`` under idle and empty-slot interlocks."""
        self._check_slot_id(position)
        self._require_idle("place")
        if self._positions[SHAKER_SLOT_ID] is not None:
            raise SlotError(
                "PositionOccupied",
                f"{self._device_id}.{SHAKER_SLOT_ID} already holds carrier {self._positions[SHAKER_SLOT_ID]}",
                f"remove the seated carrier from {self._device_id}.{SHAKER_SLOT_ID} first",
            )
        cid = _extract_carrier_id(carrier)
        fmt = _extract_carrier_format(carrier)
        if fmt is not None and fmt not in self._accepted_formats:
            raise DeviceFault(
                "WrongFormat",
                f"{self._device_id}.{SHAKER_SLOT_ID} does not accept carrier format {fmt!r}",
                f"use a carrier with format in {self._accepted_formats}",
            )
        self._positions[SHAKER_SLOT_ID] = cid
        self._seated_sealed_hint = _extract_carrier_sealed_hint(carrier)
        try:
            self._sync_seated_plate()
        except Exception:
            self._positions[SHAKER_SLOT_ID] = None
            self._seated_sealed_hint = None
            raise
        return self.inspect()

    def remove(self, position: str) -> str:
        """Unload the seated carrier handle from ``shaker/nest`` when idle."""
        self._check_slot_id(position)
        self._require_idle("remove")
        cid = self._positions[SHAKER_SLOT_ID]
        if cid is None:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} is empty",
                "place a carrier on the nest before removing it",
            )
        if self._shaker._plate is not None:
            self._shaker.unload_plate()
        self._positions[SHAKER_SLOT_ID] = None
        self._seated_sealed_hint = None
        return cid

    # ------------------------------------------------------------------ evaluator fault injection & lifecycle

    def inject_fault(
        self,
        name: str,
        *,
        job_number: int | None = None,
        stop_fraction: float | None = None,
    ) -> None:
        """Arm a declared future fault (e.g. ``'motion_stopped'``) on the wrapped shaker (hidden from inspect)."""
        self._shaker.inject_fault(name, job_number=job_number, stop_fraction=stop_fraction)

    def recover(self) -> dict[str, Any]:
        """Recover a faulted shaker back to ``idle``, retaining any seated plate."""
        if self._shaker._state != "faulted":
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is {self._shaker._state!r} and does not require recovery",
                "only call recover when the shaker is faulted",
            )
        self._shaker.recover()
        if self._world is not None:
            now_s = float(self._world.time_s)
            self._last_step_s = max(self._last_step_s, now_s)
            if now_s > self._shaker._time_s:
                self._shaker.advance_to(now_s)
        return self.inspect()

    # ------------------------------------------------------------------ shake admission & queries

    def _require_world_and_ready_for_shake(self, op: str) -> tuple[LabWorld, str, Plate]:
        if self._world is None:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "register and attach the adapter to a LabWorld before starting shake jobs",
            )
        if not self._world.has_device(self._device_id) or self._world.get_device(self._device_id) is not self:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not registered in LabWorld {self._world.world_id!r}",
                "register the adapter with world.register_device before starting shake jobs",
            )
        self._require_idle(op)
        cid = self._positions[SHAKER_SLOT_ID]
        world_occ = self._world.occupant(self.slot_key)
        if cid is None or world_occ is None or world_occ != cid:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} has no confirmed carrier for {op}",
                f"load a compatible carrier onto {self._device_id}.{SHAKER_SLOT_ID} before {op}",
            )
        rec = self._world.carrier_record(cid)
        if rec.state != OCCUPIED or rec.slot != self.slot_key:
            raise SlotError(
                "CommandRejected",
                f"Carrier {cid} is not confirmed seated at {self._device_id}.{SHAKER_SLOT_ID}",
                "confirm or complete the carrier move before starting a shake job",
            )
        live_plate = self._sync_seated_plate()
        if live_plate is None or self._shaker._plate is not live_plate:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} could not bind seated carrier {cid}",
                "verify carrier registration before starting a shake job",
            )
        return self._world, cid, live_plate

    def _resolve_new_job_id(self, world: LabWorld, explicit_job_id: str | None) -> tuple[str, int | None]:
        if explicit_job_id is not None:
            jid = _check_nonempty_str(explicit_job_id, name="job_id")
            if world.has_job(jid) or jid in self._public_jobs:
                raise DeadlineError(
                    "CommandRejected",
                    f"Job {jid!r} is already registered",
                    "use a unique job_id",
                )
            return jid, None
        seq = self._job_seq + 1
        while True:
            candidate = f"{self._device_id}/shake-{seq}"
            if not world.has_job(candidate) and candidate not in self._public_jobs:
                return candidate, seq
            seq += 1

    def shake(
        self,
        speed_rpm: float,
        duration_s: float,
        *,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Start an orbital shake on the seated plate and admit its public deadline into ``LabWorld``."""
        world, cid, live_plate = self._require_world_and_ready_for_shake("shake")

        # Pure public pre-checks (ZERO mutation, ZERO RNG advance, ZERO hidden well peeking).
        checked_speed = self._shaker._check_speed(speed_rpm)
        checked_duration = self._shaker._check_duration(duration_s)
        dur_us = seconds_to_us(checked_duration, name="duration_s")
        if dur_us <= 0:
            raise ValueError(f"duration_s ({checked_duration!r}) must round to at least 1 microsecond")
        world_job_id, next_seq = self._resolve_new_job_id(world, job_id)

        # Snapshot inner shaker pre-admission state so any scheduler refusal leaves zero side effects.
        prev_time_s = self._shaker._time_s
        prev_state = self._shaker._state
        prev_active_inner = self._shaker._active
        prev_job_keys = set(self._shaker._jobs)
        prev_truth_keys = set(self._shaker._truth)
        prev_faults = dict(self._shaker._faults)
        prev_fault_fractions = dict(self._shaker._fault_fractions)
        prev_last_step_s = self._last_step_s

        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)
        self._shaker.clock = None

        try:
            if started_s > self._shaker._time_s:
                self._shaker.advance_to(started_s)
            inner_job_id = self._shaker.shake(checked_speed, checked_duration, now_s=started_s)
            inner_job = self._shaker._jobs[inner_job_id]
            inner_truth = self._shaker._truth[inner_job_id]

            # Align timestamps to exact microsecond world ticks.
            inner_job["started_s"] = started_s
            inner_job["expected_finish_s"] = deadline_s

            fault_us: int | None = None
            phase_specs: tuple[tuple[int, Callable[[DeadlineJob, int], object]], ...] | None = None
            raw_fault_s = inner_truth.get("fault_s")
            if raw_fault_s is not None:
                raw_offset_s = max(0.0, float(raw_fault_s) - started_s)
                fault_offset_us = seconds_to_us(raw_offset_s, name="fault_offset_s")
                if raw_offset_s > 0.0 and fault_offset_us == 0:
                    fault_offset_us = 1
                if 0.0 < raw_offset_s < checked_duration and dur_us >= 2 and fault_offset_us >= dur_us:
                    fault_offset_us = dur_us - 1
                fault_us = max(started_us, min(deadline_us, started_us + fault_offset_us))
                inner_truth["fault_s"] = us_to_seconds(fault_us)

            ctx = _ActiveShakeContext(
                world_job_id=world_job_id,
                inner_job_id=inner_job_id,
                plate_id=cid,
                started_us=started_us,
                started_s=started_s,
                deadline_us=deadline_us,
                deadline_s=deadline_s,
                parameters={"speed_rpm": float(checked_speed), "duration_s": float(checked_duration)},
                fault_us=fault_us,
            )
            if fault_us is not None:
                phase_specs = ((fault_us, self._make_fault_phase_callback(ctx)),)

            self._active = ctx
            self._last_step_s = max(self._last_step_s, started_s)
            metadata = {
                "op": "shake",
                "device_id": self._device_id,
                "slot": SHAKER_SLOT_ID,
                "plate_id": cid,
                "speed_rpm": float(checked_speed),
                "duration_s": float(checked_duration),
            }
            world.admit_device_job(
                world_job_id,
                self._device_id,
                on_settle=self._on_job_settle,
                metadata=metadata,
                phases=phase_specs,
            )
        except BaseException:
            self._active = None
            self._last_step_s = prev_last_step_s
            for extra_key in set(self._shaker._jobs) - prev_job_keys:
                del self._shaker._jobs[extra_key]
            for extra_key in set(self._shaker._truth) - prev_truth_keys:
                del self._shaker._truth[extra_key]
            self._shaker._faults = prev_faults
            self._shaker._fault_fractions = prev_fault_fractions
            self._shaker._active = prev_active_inner
            self._shaker._state = prev_state
            self._shaker._time_s = prev_time_s
            raise

        if next_seq is not None:
            self._job_seq = next_seq

        acceptance = self._build_public_job_receipt(ctx, status="running", ok=True)
        self._public_jobs[world_job_id] = deepcopy(acceptance)
        self._job_ledger[world_job_id] = {
            **deepcopy(acceptance),
            "inner_job_id": inner_job_id,
            "inner_truth": deepcopy(self._shaker._truth[inner_job_id]),
        }
        return acceptance

    def job_result(self, job_id: str) -> dict[str, Any]:
        """Return a defensive S2-safe copy of the public shake job record."""
        jid = _check_nonempty_str(job_id, name="job_id")
        record = self._public_jobs.get(jid)
        if record is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown shake job {jid!r} on {self._device_id}",
                "pass a job_id returned by shake",
            )
        return deepcopy(record)

    # ------------------------------------------------------------------ EventDrivenDevice (S18)

    def next_deadline_s(self) -> float | None:
        """Public planned completion deadline of the running shake, or ``None`` (never peeks faults)."""
        if self._active is None:
            return None
        return self._active.deadline_s

    def step_to(self, time_s: float) -> None:
        """Advance monotonically to ``time_s`` and settle the active shake once its public deadline arrives."""
        target_s = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        ctx = self._active
        if ctx is None:
            self._last_step_s = target_s
            if target_s > self._shaker._time_s:
                self._shaker.advance_to(target_s)
            return
        if target_s + _DEADLINE_TOL_S < ctx.deadline_s:
            # Before planned finish: keep running without triggering or leaking hidden mid-run faults.
            self._last_step_s = target_s
            return
        self._settle_inner_at_deadline(ctx, settle_us=ctx.deadline_us)
        self._last_step_s = max(self._last_step_s, target_s, ctx.deadline_s)

    # ------------------------------------------------------------------ internal single-settlement helpers

    def _settle_inner_at_deadline(self, ctx: _ActiveShakeContext, *, settle_us: int) -> dict[str, Any]:
        """Settle the inner ``PlateShaker`` job at most once inside ``world.clock.settled``."""
        if ctx.settled_inner_job is not None:
            return deepcopy(ctx.settled_inner_job)
        assert self._world is not None
        live_plate = self._sync_seated_plate()
        if live_plate is None or self._shaker._plate is not live_plate:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} lost live plate binding for {ctx.plate_id!r}",
                "verify carrier slot ownership before settling shake job",
            )
        settle_s = us_to_seconds(settle_us)
        self._shaker.clock = None
        if live_plate.id in self._world.clock.tracked():
            with self._world.clock.settled(live_plate):
                self._shaker.advance_to(settle_s)
        else:
            self._shaker.advance_to(settle_s)
        inner = deepcopy(self._shaker._jobs[ctx.inner_job_id])
        ctx.settled_inner_job = inner
        self._last_step_s = max(self._last_step_s, settle_s)
        return deepcopy(inner)

    def _settle_inner_stop(
        self,
        ctx: _ActiveShakeContext,
        *,
        stop_us: int,
        status: Literal["cancelled", "stopped"],
    ) -> dict[str, Any]:
        """Stop/cancel the inner ``PlateShaker`` job at most once inside ``world.clock.settled``."""
        if ctx.settled_inner_job is not None:
            return deepcopy(ctx.settled_inner_job)
        assert self._world is not None
        live_plate = self._sync_seated_plate()
        if live_plate is None or self._shaker._plate is not live_plate:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{SHAKER_SLOT_ID} lost live plate binding for {ctx.plate_id!r}",
                "verify carrier slot ownership before stopping shake job",
            )
        self._shaker._require_state("stop_shake")
        stop_s = self._shaker._check_time(us_to_seconds(stop_us))
        self._shaker.clock = None
        clock = self._world.clock
        inner_ref = self._shaker._jobs[ctx.inner_job_id]
        # The world has already selected cancellation in admission order. The legacy stop
        # advances its own deadlines first, which can settle a later event at this same tick.
        settlement = clock.settled(live_plate) if live_plate.id in clock.tracked() else nullcontext()
        with settlement:
            self._shaker._finish(inner_ref, stop_s, status=status)
        self._shaker._time_s = stop_s
        inner = deepcopy(inner_ref)
        ctx.settled_inner_job = inner
        self._last_step_s = max(self._last_step_s, stop_s)
        return deepcopy(inner)

    def _make_fault_phase_callback(
        self,
        ctx: _ActiveShakeContext,
    ) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _on_fault_phase(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if self._active is not ctx:
                return None
            inner = self._settle_inner_at_deadline(ctx, settle_us=phase_us)
            self._active = None
            return self._finalize_from_inner(ctx, inner, fallback_us=phase_us)

        return _on_fault_phase

    def _on_job_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active
        if ctx is None or ctx.world_job_id != job.job_id:
            raise SlotError(
                "CommandRejected",
                f"Shaker {self._device_id} has no matching active job {job.job_id!r} to settle",
                "verify scheduler and adapter state",
            )
        inner = self._settle_inner_at_deadline(ctx, settle_us=due_us)
        self._active = None
        return self._finalize_from_inner(ctx, inner, fallback_us=due_us)

    def _finalize_from_inner(
        self,
        ctx: _ActiveShakeContext,
        inner: dict[str, Any],
        *,
        fallback_us: int,
    ) -> SettlementOutcome:
        finished_s = float(inner.get("finished_s", us_to_seconds(fallback_us)))
        finished_us = seconds_to_us(finished_s, name="finished_s")
        elapsed_s = float(inner.get("elapsed_s", max(0.0, finished_s - ctx.started_s)))
        public_result = deepcopy(inner.get("result", {"shaken_s": elapsed_s}))
        inner_status = str(inner.get("status", "completed"))

        if inner_status == "completed":
            receipt = self._build_public_job_receipt(
                ctx,
                status="completed",
                ok=True,
                finished_us=finished_us,
                finished_s=finished_s,
                elapsed_s=elapsed_s,
                result=public_result,
            )
            self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
            self._job_ledger[ctx.world_job_id] = {
                **deepcopy(receipt),
                "inner_job_id": ctx.inner_job_id,
                "inner_truth": deepcopy(self._shaker._truth[ctx.inner_job_id]),
            }
            return SettlementOutcome(status="completed", result=receipt)

        error_code = str(inner.get("error") or "motion_stopped")
        receipt = self._build_public_job_receipt(
            ctx,
            status="failed",
            ok=False,
            finished_us=finished_us,
            finished_s=finished_s,
            elapsed_s=elapsed_s,
            result=public_result,
            error=error_code,
        )
        self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
        self._job_ledger[ctx.world_job_id] = {
            **deepcopy(receipt),
            "inner_job_id": ctx.inner_job_id,
            "inner_truth": deepcopy(self._shaker._truth[ctx.inner_job_id]),
        }
        return SettlementOutcome(status="failed", result=receipt)

    # ------------------------------------------------------------------ LifecycleControl.cancel & stop_shake

    def stop_shake(
        self,
        job_id: str | None = None,
        *,
        allow_terminal: bool = True,
    ) -> dict[str, Any]:
        """Stop the active shake at ``world.time_s`` (``status='stopped'``), applying elapsed shaking once."""
        return self.cancel(job_id, status="stopped", allow_terminal=allow_terminal)

    def cancel(
        self,
        job_id: str | None = None,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
        allow_terminal: bool = True,
    ) -> dict[str, Any]:
        """Cancel or stop the running shake at ``world.time_s``, applying elapsed shaking at most once."""
        if status not in ("cancelled", "stopped"):
            raise ValueError(f"cancel status must be 'cancelled' or 'stopped', got {status!r}")
        if self._world is None:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "attach the adapter to a LabWorld first",
            )
        if job_id is None:
            if self._active is None:
                raise DeadlineError(
                    "NoActiveJob",
                    f"{self._device_id} has no running shake job to stop or cancel",
                    "start a shake job before stopping or cancelling",
                )
            target_job_id = self._active.world_job_id
        else:
            target_job_id = _check_nonempty_str(job_id, name="job_id")
            if target_job_id not in self._public_jobs:
                raise DeadlineError(
                    "CommandRejected",
                    f"Unknown shake job {target_job_id!r} on {self._device_id}",
                    "use a job_id owned by this shaker",
                )

        def _on_cancel(_job: DeadlineJob, now_us: int) -> dict[str, Any]:
            ctx = self._active
            assert ctx is not None and ctx.world_job_id == target_job_id
            inner = self._settle_inner_stop(ctx, stop_us=now_us, status=status)
            self._active = None
            finished_s = float(inner.get("finished_s", us_to_seconds(now_us)))
            finished_us = seconds_to_us(finished_s, name="finished_s")
            elapsed_s = float(inner.get("elapsed_s", max(0.0, finished_s - ctx.started_s)))
            public_result = deepcopy(inner.get("result", {"shaken_s": elapsed_s}))
            receipt = self._build_public_job_receipt(
                ctx,
                status=status,
                ok=False,
                finished_us=finished_us,
                finished_s=finished_s,
                elapsed_s=elapsed_s,
                result=public_result,
            )
            self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
            self._job_ledger[ctx.world_job_id] = {
                **deepcopy(receipt),
                "inner_job_id": ctx.inner_job_id,
                "inner_truth": deepcopy(self._shaker._truth[ctx.inner_job_id]),
            }
            return receipt

        event = self._world.cancel_job(
            target_job_id,
            status=status,
            on_cancel=_on_cancel,
            allow_terminal=allow_terminal,
        )
        if isinstance(event.result, Mapping):
            return deepcopy(dict(event.result))
        return self.job_result(target_job_id)

    def _build_public_job_receipt(
        self,
        ctx: _ActiveShakeContext,
        *,
        status: str,
        ok: bool,
        finished_us: int | None = None,
        finished_s: float | None = None,
        elapsed_s: float | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "status": status,
            "ok": ok,
            "job_id": ctx.world_job_id,
            "device_id": self._device_id,
            "slot": SHAKER_SLOT_ID,
            "plate_id": ctx.plate_id,
            "command": "shake",
            "parameters": deepcopy(ctx.parameters),
            "started_s": ctx.started_s,
            "started_us": ctx.started_us,
            "expected_finish_s": ctx.deadline_s,
            "expected_finish_us": ctx.deadline_us,
        }
        if finished_s is not None:
            receipt["finished_s"] = finished_s
        if finished_us is not None:
            receipt["finished_us"] = finished_us
        if elapsed_s is not None:
            receipt["elapsed_s"] = elapsed_s
        if result is not None:
            receipt["result"] = result
        if error is not None:
            receipt["error"] = error
        return receipt

    # ------------------------------------------------------------------ DualView (S2)

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection (never leaks faults, splash ledgers, raw leaky seal, or wells)."""
        cid = self._positions[SHAKER_SLOT_ID]
        live_plate = self.loaded_plate if cid is not None else None
        if cid is None:
            seal_view: str | None = None
        elif live_plate is not None:
            seal_view = public_seal(live_plate.seal)
        elif self._seated_sealed_hint is not None:
            seal_view = "sealed" if self._seated_sealed_hint else "none"
        else:
            seal_view = "none"
        time_s = self._world.time_s if self._world is not None else float(self._shaker._time_s)
        active_id = self._active.world_job_id if self._active is not None else None
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset": self._asset_id,
            "state": self._shaker._state,
            "time_s": float(time_s),
            "plate_id": cid,
            "plate_seal": seal_view,
            "positions": {SHAKER_SLOT_ID: cid},
            "active_job": active_id,
            "active_job_id": active_id,
            "active_deadline_s": self.next_deadline_s(),
            "min_speed_rpm": float(self._shaker.parameters["min_speed_rpm"]),
            "max_speed_rpm": float(self._shaker.parameters["max_speed_rpm"]),
            "orbit_diameter_mm": float(self._shaker.parameters["orbit_diameter_mm"]),
        }
        if self._public_meta:
            view["public_meta"] = deepcopy(self._public_meta)
        return view

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including hidden fault schedule, splash totals, and job ledgers."""
        shaker_truth = self._shaker.truth()
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset": self._asset_id,
            "state": self._shaker._state,
            "positions": {SHAKER_SLOT_ID: self._positions[SHAKER_SLOT_ID]},
            "shaker_time_s": float(self._shaker._time_s),
            "armed_faults": dict(self._shaker._faults),
            "totals": deepcopy(shaker_truth["totals"]),
            "jobs": deepcopy(self._job_ledger),
            "inner_jobs": deepcopy(shaker_truth["jobs"]),
        }
        if self._shaker._fault_fractions:
            view["armed_fault_stop_fractions"] = dict(self._shaker._fault_fractions)
        if self._hidden_meta:
            view["hidden_meta"] = deepcopy(self._hidden_meta)
        return view


__all__ = [
    "SHAKER_ASSET_ID",
    "SHAKER_SLOT_ID",
    "WorldPlateShakerAdapter",
    "load_shaker_asset",
]
