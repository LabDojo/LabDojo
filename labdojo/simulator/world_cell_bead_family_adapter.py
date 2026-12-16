"""Phase 3B unified LabWorld adapters for the 3 Cell and Magnetic Bead family instruments.

Covers:
  - cedex_hires (Roche Cedex HiRes cell counter & viability analyzer)
  - bd_facsariaiii (BD FACSAria III flow cytometer / cell sorter)
  - kingfisher_flex (Thermo KingFisher Flex magnetic bead purification system)

Key guarantees:
1. Single ownership on ``LabWorld`` (``Carrier``, ``Plate``, ``WorldSlotIndex``,
   ``UnifiedLabClock``, and single global ``LineageLog`` with zero ``external`` edges).
2. Explicit vertical ``ComponentState.profile`` particulate sedimentation and
   resuspension physics (``sample_state.settle_profile``, ``resuspend_profile``,
   ``layer_amounts``, ``sediment_amount``):
   - Resting cells settle downward across vertical layers over time, lowering
     top-layer sampling density until explicitly resuspended.
   - ``kingfisher_flex`` runs step monotonically through ``bind -> wash -> elute``
     applying magnetic bead vertical capture (``settle_profile``) and active
     mixing (``resuspend_profile``) across ``sample -> wash -> elution`` plates
     with full ``LineageLog`` provenance.
3. Strict S2/S18 isolation: zero ``dt == 0.0 s`` hidden volume/cell pre-check
   oracle; ``bd_facsariaiii`` ``run_cst`` returns operator-safe summary without
   exposing hidden PMT baseline/drift; ``next_deadline_s()`` exposes only public
   planned finish times.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal

import labdojo.simulator.cell_bead_devices  # ensure cell/bead components are registered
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, Well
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


PHASE3B_CELL_BEAD_DEVICE_IDS: tuple[str, ...] = (
    "bd_facsariaiii",
    "cedex_hires",
    "kingfisher_flex",
)

CELL_POPULATION_COMPONENT: str = ss.CELLS
MAGNETIC_BEADS_COMPONENT: str = "cell_bead_magnetic_particles"
BOUND_ANALYTE_COMPONENT: str = "cell_bead_bound_2"
BINDABLE_NUCLEIC_ACID_COMPONENTS: frozenset[str] = frozenset(
    (
        "target_mrna",
        "dsDNA_template",
        "cargo_P",
        "cargo_P_encapsulated",
    )
)


@dataclass(frozen=True)
class CellBeadDeviceSpec:
    asset_id: str
    label: str
    slot_formats: Mapping[str, tuple[str, ...]]
    access_field: str | None
    require_access_open: bool
    default_temp_c: float = 22.0
    default_rh: float = 0.45


CELL_BEAD_DEVICE_SPECS: Mapping[str, CellBeadDeviceSpec] = MappingProxyType(
    {
        "cedex_hires": CellBeadDeviceSpec(
            asset_id="cedex_hires",
            label="Roche Cedex HiRes Cell Counter and Analyzer",
            slot_formats=MappingProxyType({"multi_sample_tray": ("cedex_multi_sample_tray",)}),
            access_field="lid_open",
            require_access_open=True,
        ),
        "bd_facsariaiii": CellBeadDeviceSpec(
            asset_id="bd_facsariaiii",
            label="BD FACSAria III Flow Cytometer and Cell Sorter",
            slot_formats=MappingProxyType({"plate": ("microplate_96",)}),
            access_field="door_open",
            require_access_open=True,
        ),
        "kingfisher_flex": CellBeadDeviceSpec(
            asset_id="kingfisher_flex",
            label="Thermo Scientific KingFisher Flex Purification System",
            slot_formats=MappingProxyType(
                {
                    "sample": ("kf_96_deep_well",),
                    "wash": ("kf_96_deep_well",),
                    "elution": ("kf_96_deep_well",),
                }
            ),
            access_field="door_open",
            require_access_open=True,
        ),
    }
)

assert tuple(sorted(CELL_BEAD_DEVICE_SPECS)) == PHASE3B_CELL_BEAD_DEVICE_IDS

CELL_BEAD_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The cell/bead instrument slot already holds a carrier.",
    "CarrierMissing": "The cell/bead instrument slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot does not belong to this cell/bead instrument.",
    "WrongFormat": "The carrier format is not accepted by this cell/bead slot.",
    "DoorClosed": "The instrument lid/door is closed; open it first.",
    "DoorOpen": "The instrument lid/door is open; close it before running.",
    "DeviceBusy": "The instrument is currently executing a run.",
    "DeviceFaulted": "The instrument is faulted; call recover first.",
    "NoActiveJob": "The instrument has no active run to cancel.",
    "InvalidParameter": "One or more command arguments are invalid.",
    "CommandRejected": "The operation is not permitted in the current instrument or world state.",
}


class CellBeadFamilyAdapterError(DeviceFault):
    """Declared refusal for Phase 3B CellBead LabWorld adapters."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in CELL_BEAD_DECLARED_ERRORS:
            raise AssertionError(f"undeclared CellBead adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def make_profile_cell_carrier(
    carrier_id: str,
    *,
    format_name: str = "microplate_96",
    well_name: str = "A1",
    volume_ul: float = 200.0,
    cell_count: float = 1_000_000.0,
    viability: float = 0.94,
    layers: int = 4,
    suspended: float = 1.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create a real cell-bearing ``Carrier`` initialized with a vertical ``ComponentState.profile``."""
    fmt = CARRIER_FORMATS[format_name]
    prof = ss.uniform_profile(layers, suspended) if layers > 0 else ()
    comp = ss.state(
        CELL_POPULATION_COMPONENT,
        float(cell_count),
        profile=prof,
        viability=float(viability),
    )
    well = Well(volume_ul=float(volume_ul), dye_nmol=0.0, components=ss.components({CELL_POPULATION_COMPONENT: comp}))
    return Carrier.from_format(
        carrier_id,
        fmt,
        wells={well_name: well},
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def make_kingfisher_bead_plate(
    carrier_id: str,
    *,
    well_name: str = "A1",
    volume_ul: float = 500.0,
    bead_mg: float = 0.5,
    bound_dna_ng: float = 250.0,
    layers: int = 4,
    suspended: float = 1.0,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Create a ``kf_96_deep_well`` carrier seeded with vertical-profile magnetic beads and bound analyte."""
    fmt = CARRIER_FORMATS["kf_96_deep_well"]
    comps: dict[str, ss.ComponentState] = {}
    if bead_mg > 0.0:
        comps[MAGNETIC_BEADS_COMPONENT] = ss.state(
            MAGNETIC_BEADS_COMPONENT,
            float(bead_mg),
            profile=ss.uniform_profile(layers, suspended),
        )
    if bound_dna_ng > 0.0:
        comps[BOUND_ANALYTE_COMPONENT] = ss.state(
            BOUND_ANALYTE_COMPONENT,
            float(bound_dna_ng),
            profile=ss.uniform_profile(layers, suspended),
        )
    well = Well(volume_ul=float(volume_ul), dye_nmol=0.0, components=ss.components(comps))
    return Carrier.from_format(
        carrier_id,
        fmt,
        wells={well_name: well},
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def _top_layer_concentration_ratio(item: ss.ComponentState) -> float:
    """Sampling efficiency when aspirating from the upper liquid column (depends on vertical profile)."""
    if not item.profile:
        return float(item.suspended)
    n = len(item.profile)
    # Upper half of equal-volume layers normalized against uniform (1/n per layer).
    top_layers = item.profile[n // 2 :]
    if not top_layers:
        return float(item.suspended)
    return min(2.0, (sum(top_layers) / len(top_layers)) * n)


@dataclass(frozen=True)
class _ArmedCellBeadFault:
    error_code: str
    at_elapsed_us: int | None
    hidden_note: str | None = None


@dataclass
class _ActiveCellBeadJob:
    job_id: str
    op: str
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


class WorldCellBeadDeviceAdapter:
    """Unified ``LabWorld`` adapter for ``cedex_hires``, ``bd_facsariaiii``, and ``kingfisher_flex``."""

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
        if key not in CELL_BEAD_DEVICE_SPECS:
            raise ValueError(f"Unknown Phase 3B CellBead asset_id {key!r}")
        self._spec: CellBeadDeviceSpec = CELL_BEAD_DEVICE_SPECS[key]
        self._asset_id: str = key
        self._device_id: str = _check_nonempty_str(device_id or key, name="device_id")
        self._slot_ids: tuple[str, ...] = tuple(self._spec.slot_formats.keys())
        self._state: DeviceState = "idle"
        self._fault_code: str | None = None
        self._access_open: bool = False
        self._cst_passed: bool = False
        self._last_completed_step: str | None = None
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
                accepted_formats=fmts,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=self._spec.require_access_open,
                access_field=self._spec.access_field or "access_open",
                description=f"{self._spec.label} slot {sid}",
            )
            for sid, fmts in self._spec.slot_formats.items()
        }
        self._positions: dict[str, str | None] = {sid: None for sid in self._slot_ids}
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()
        self._last_step_s: float = 0.0
        self._job_seq: int = 0
        self._active_job: _ActiveCellBeadJob | None = None
        self._armed_faults: list[_ArmedCellBeadFault] = []
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}
        self._conditions = conditions if conditions is not None else Conditions(
            temperature_c=self._spec.default_temp_c,
            relative_humidity=self._spec.default_rh,
        )

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ attachment & properties

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise CellBeadFamilyAdapterError(
                "CommandRejected",
                f"CellBead adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "use one adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise CellBeadFamilyAdapterError(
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
            raise CellBeadFamilyAdapterError(
                "CommandRejected",
                f"CellBead adapter {self._device_id!r} is not attached to a LabWorld",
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
            raise CellBeadFamilyAdapterError(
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

    # ------------------------------------------------------------------ access & custody guards

    def open_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = True
        return {"device_id": self._device_id, "access_field": self._spec.access_field, "access_open": True}

    def close_access(self) -> dict[str, Any]:
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        self._access_open = False
        return {"device_id": self._device_id, "access_field": self._spec.access_field, "access_open": False}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if carrier.format not in cap.accepted_formats:
            raise CellBeadFamilyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{sid} does not accept format {carrier.format!r}",
                f"use one of {', '.join(cap.accepted_formats)}",
            )
        if self._state == "faulted":
            raise CellBeadFamilyAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise CellBeadFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        if self._positions[sid] is not None:
            raise CellBeadFamilyAdapterError("PositionOccupied", f"{self._device_id}.{sid} is occupied", "unload first")

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        sid = self._resolve_slot_id(slot_id)
        cap = self._capabilities[sid]
        if self._positions[sid] is None or self._positions[sid] != carrier.carrier_id:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} does not hold {carrier.carrier_id}", "check slot")
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if cap.require_access_open and not self._access_open:
            raise CellBeadFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")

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
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "nothing to remove")
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait first")
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise CellBeadFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "open_access first")
        self._positions[sid] = None
        return occ

    def load_carrier(self, carrier_id: str, slot_id: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise CellBeadFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        return world.move_carrier(carrier_id, (self._device_id, sid))

    def unload_carrier(self, target: SlotKey | str, slot_id: str | None = None, target_slot: str | None = None) -> TransferReceipt:
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        if self._capabilities[sid].require_access_open and not self._access_open:
            raise CellBeadFamilyAdapterError("DoorClosed", f"{self._device_id} access is closed", "call open_access first")
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        return world.move_carrier(cid, target, target_slot, expected_source=(self._device_id, sid))

    # ------------------------------------------------------------------ vertical profile sedimentation & resuspension

    def settle_carrier_profile(
        self,
        slot_id: str | None = None,
        *,
        elapsed_s: float,
        settling_tau_s: float | None = None,
        wells: Sequence[str] | None = None,
    ) -> dict[str, float]:
        """Advance vertical particulate ``ComponentState.profile`` settling on a seated carrier."""
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        carrier = world.get_carrier(cid)
        target_wells = tuple(carrier.plate.wells.keys()) if wells is None else tuple(wells)
        out: dict[str, float] = {}
        with world.clock.settled(carrier.plate, target_wells) as sw:
            for wn in target_wells:
                w = sw.get(wn)
                if w is None or not w.components:
                    continue
                changed: dict[str, ss.ComponentState] = {}
                for cname, item in w.components.items():
                    ctype = ss.component_type(cname)
                    if ctype.kind == "particulate":
                        tau = float(settling_tau_s) if settling_tau_s is not None else float(ctype.settling_tau_s or 1200.0)
                        changed[cname] = ss.settle_profile(item, float(elapsed_s), tau)
                if changed:
                    carrier.plate.wells[wn] = replace(w, components=ss.components({**w.components, **changed}))
                    out[wn] = sum(c.suspended for c in changed.values()) / len(changed)
        return out

    def resuspend_carrier_profile(
        self,
        slot_id: str | None = None,
        *,
        efficiency: float = 0.85,
        wells: Sequence[str] | None = None,
    ) -> dict[str, float]:
        """Actively resuspend vertical particulate ``ComponentState.profile`` on a seated carrier."""
        world = self._require_world()
        sid = self._resolve_slot_id(slot_id)
        cid = world.occupant((self._device_id, sid))
        if cid is None:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.{sid} is empty", "load first")
        carrier = world.get_carrier(cid)
        target_wells = tuple(carrier.plate.wells.keys()) if wells is None else tuple(wells)
        out: dict[str, float] = {}
        with world.clock.settled(carrier.plate, target_wells) as sw:
            for wn in target_wells:
                w = sw.get(wn)
                if w is None or not w.components:
                    continue
                updated = ss.resuspend(w, float(efficiency))
                carrier.plate.wells[wn] = updated
                parts = [item for nm, item in updated.components.items() if ss.component_type(nm).kind == "particulate"]
                if parts:
                    out[wn] = sum(p.suspended for p in parts) / len(parts)
        return out

    # ------------------------------------------------------------------ jobs, CST, live telemetry & settlement

    def arm_fault(
        self,
        *,
        at_elapsed_s: float | None = None,
        error_code: str = "cell_bead_fault",
        hidden_note: str | None = None,
    ) -> None:
        at_us = seconds_to_us(at_elapsed_s, name="at_elapsed_s") if at_elapsed_s is not None else None
        self._armed_faults.append(_ArmedCellBeadFault(error_code=error_code, at_elapsed_us=at_us, hidden_note=hidden_note))

    def _admit(
        self,
        *,
        op: str,
        duration_s: float,
        params: dict[str, Any],
        plan: dict[str, Any],
        job_id: str | None,
    ) -> dict[str, Any]:
        world = self._require_world()
        if self._state == "faulted":
            raise CellBeadFamilyAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover first")
        if self._state == "running" or self._active_job is not None:
            raise CellBeadFamilyAdapterError("DeviceBusy", f"{self._device_id} is running", "wait or cancel first")
        if self._spec.require_access_open and self._access_open:
            raise CellBeadFamilyAdapterError("DoorOpen", f"{self._device_id} access is open", "close_access first")
        if isinstance(duration_s, bool) or not isinstance(duration_s, (int, float)) or not isfinite(duration_s) or duration_s <= 0:
            raise CellBeadFamilyAdapterError("InvalidParameter", f"invalid duration_s {duration_s!r}", "pass > 0")
        dur_us = seconds_to_us(duration_s, name="duration_s")
        started_us = world.time_us
        started_s = us_to_seconds(started_us)
        if started_us + dur_us > MAX_TIME_US:
            raise CellBeadFamilyAdapterError("InvalidParameter", "deadline exceeds MAX_TIME_US", "use shorter duration")
        deadline_us = started_us + dur_us
        deadline_s = us_to_seconds(deadline_us)

        self._job_seq += 1
        jid = _check_nonempty_str(job_id, name="job_id") if job_id is not None else f"{self._device_id}/{op}-{self._job_seq}"
        armed = self._armed_faults.pop(0) if self._armed_faults else None
        fault_us = (
            min(deadline_us, started_us + (armed.at_elapsed_us if armed.at_elapsed_us is not None else max(1, dur_us // 2)))
            if armed is not None
            else None
        )
        ctx = _ActiveCellBeadJob(
            job_id=jid,
            op=op,
            started_us=started_us,
            started_s=started_s,
            planned_duration_us=dur_us,
            planned_duration_s=us_to_seconds(dur_us),
            deadline_us=deadline_us,
            deadline_s=deadline_s,
            params=deepcopy(params),
            plan=deepcopy(plan),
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
            metadata={"device_id": self._device_id, "asset_id": self._asset_id, "op": op},
            phases=phases,
        )
        rec = self._build_receipt(ctx, status="running", ok=True, result=None)
        self._public_jobs[jid] = deepcopy(rec)
        self._job_ledger[jid] = {**deepcopy(rec), "truth": {}}
        return rec

    def run_cst(self, *, duration_s: float = 90.0, job_id: str | None = None) -> dict[str, Any]:
        """Run FACSAria III Cytometer Setup and Tracking (operator-safe summary only)."""
        if self._asset_id != "bd_facsariaiii":
            raise CellBeadFamilyAdapterError("CommandRejected", "run_cst is only supported on bd_facsariaiii", "use bd_facsariaiii")
        return self._admit(op="run_cst", duration_s=duration_s, params={"duration_s": duration_s}, plan={"kind": "run_cst"}, job_id=job_id)

    def start_multi_run(
        self,
        *,
        wells: Sequence[str] = ("A1",),
        sample_volume_ul: float = 50.0,
        resuspend_before_draw: bool = False,
        resuspend_efficiency: float = 0.85,
        duration_s: float = 120.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run Cedex HiRes cell count & viability (zero dt=0.0s hidden volume/cell pre-check oracle)."""
        if self._asset_id != "cedex_hires":
            raise CellBeadFamilyAdapterError("CommandRejected", "start_multi_run is only supported on cedex_hires", "use cedex_hires")
        world = self._require_world()
        cid = world.occupant((self._device_id, "multi_sample_tray"))
        if cid is None:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.multi_sample_tray is empty", "load_carrier first")
        return self._admit(
            op="start_multi_run",
            duration_s=duration_s,
            params={"wells": list(wells), "sample_volume_ul": float(sample_volume_ul), "resuspend_before_draw": bool(resuspend_before_draw)},
            plan={
                "kind": "cedex_run",
                "carrier_id": cid,
                "wells": list(wells),
                "sample_volume_ul": float(sample_volume_ul),
                "resuspend_before_draw": bool(resuspend_before_draw),
                "resuspend_efficiency": float(resuspend_efficiency),
            },
            job_id=job_id,
        )

    def record_data(
        self,
        *,
        wells: Sequence[str] = ("A1",),
        sample_volume_ul: float = 30.0,
        agitate_before_run: bool = False,
        agitate_efficiency: float = 0.85,
        duration_s: float = 180.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run BD FACSAria III acquisition (zero dt=0.0s hidden volume/cell pre-check oracle)."""
        if self._asset_id != "bd_facsariaiii":
            raise CellBeadFamilyAdapterError("CommandRejected", "record_data is only supported on bd_facsariaiii", "use bd_facsariaiii")
        world = self._require_world()
        cid = world.occupant((self._device_id, "plate"))
        if cid is None:
            raise CellBeadFamilyAdapterError("CarrierMissing", f"{self._device_id}.plate is empty", "load_carrier first")
        return self._admit(
            op="record_data",
            duration_s=duration_s,
            params={"wells": list(wells), "sample_volume_ul": float(sample_volume_ul), "agitate_before_run": bool(agitate_before_run)},
            plan={
                "kind": "facs_record",
                "carrier_id": cid,
                "wells": list(wells),
                "sample_volume_ul": float(sample_volume_ul),
                "agitate_before_run": bool(agitate_before_run),
                "agitate_efficiency": float(agitate_efficiency),
            },
            job_id=job_id,
        )

    def start_run(
        self,
        *,
        wells: Sequence[str] = ("A1",),
        bind_s: float = 180.0,
        wash_s: float = 120.0,
        elute_s: float = 120.0,
        mix_efficiency: float = 0.90,
        capture_efficiency: float = 0.92,
        bind_nucleic_acids: bool = True,
        carryover_ul: float = 0.0,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        """Run KingFisher Flex bind -> wash -> elute magnetic bead workflow across 3 seated deep-well plates."""
        if self._asset_id != "kingfisher_flex":
            raise CellBeadFamilyAdapterError("CommandRejected", "start_run is only supported on kingfisher_flex", "use kingfisher_flex")
        world = self._require_world()
        carriers = {slot: world.occupant((self._device_id, slot)) for slot in ("sample", "wash", "elution")}
        missing = [s for s, cid in carriers.items() if cid is None]
        if missing:
            raise CellBeadFamilyAdapterError(
                "CarrierMissing",
                f"{self._device_id} missing plate(s) in slot(s): {', '.join(missing)}",
                "load kf_96_deep_well carriers into sample, wash, and elution slots",
            )
        if isinstance(carryover_ul, bool) or not isinstance(carryover_ul, (int, float)) or not isfinite(carryover_ul) or float(carryover_ul) < 0.0:
            raise CellBeadFamilyAdapterError("InvalidParameter", f"invalid carryover_ul {carryover_ul!r}", "pass finite >= 0")
        total_s = float(bind_s) + float(wash_s) + float(elute_s)
        return self._admit(
            op="start_run",
            duration_s=total_s,
            params={"wells": list(wells), "bind_s": float(bind_s), "wash_s": float(wash_s), "elute_s": float(elute_s)},
            plan={
                "kind": "kingfisher_run",
                "sample_id": carriers["sample"],
                "wash_id": carriers["wash"],
                "elution_id": carriers["elution"],
                "wells": list(wells),
                "bind_s": float(bind_s),
                "wash_s": float(wash_s),
                "elute_s": float(elute_s),
                "mix_efficiency": float(mix_efficiency),
                "capture_efficiency": float(capture_efficiency),
                "bind_nucleic_acids": bool(bind_nucleic_acids),
                "carryover_ul": float(carryover_ul),
            },
            job_id=job_id,
        )

    def _build_receipt(
        self,
        ctx: _ActiveCellBeadJob,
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
            path=f"cell_bead.{self._device_id}.receipt",
        )

    def _consume_cell_aliquot(
        self,
        world: LabWorld,
        carrier_id: str,
        wells: Sequence[str],
        *,
        sample_volume_ul: float,
        resuspend: bool,
        resuspend_efficiency: float,
        time_s: float,
        job_id: str,
        op: str,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        carrier = world.get_carrier(carrier_id)
        per_well_pub: dict[str, dict[str, Any]] = {}
        consumed_cells_total = 0.0
        consumed_ul_total = 0.0
        with world.clock.settled(carrier.plate, tuple(wells)) as sw:
            log = world.lineage
            for wn in wells:
                w = sw.get(wn)
                if w is None:
                    per_well_pub[wn] = {"status": "empty_well", "events": 0, "viability_pct": 0.0}
                    continue
                if resuspend and w.components:
                    w = ss.resuspend(w, resuspend_efficiency)
                avail_ul = float(w.volume_ul)
                taken_ul = min(avail_ul, float(sample_volume_ul))
                if avail_ul <= 0.0 or taken_ul <= 0.0:
                    carrier.plate.wells[wn] = w
                    per_well_pub[wn] = {"status": "insufficient_liquid", "events": 0, "viability_pct": 0.0}
                    continue
                base_frac = min(1.0, taken_ul / avail_ul)
                cell_item = w.components.get(CELL_POPULATION_COMPONENT)
                top_ratio = _top_layer_concentration_ratio(cell_item) if cell_item is not None else 0.0
                effective_cell_frac = min(1.0, base_frac * top_ratio) if cell_item is not None else 0.0

                kept_comps_dict = dict(w.components)
                taken_comps_dict: dict[str, ss.ComponentState] = {}
                taken_cells = 0.0
                viability = 0.0
                if cell_item is not None and cell_item.amount > 0.0:
                    taken_cells = cell_item.amount * effective_cell_frac
                    viability = float(cell_item.properties.get("viability", 1.0))
                    rem_cells = max(0.0, cell_item.amount - taken_cells)
                    if rem_cells > 0.0:
                        kept_comps_dict[CELL_POPULATION_COMPONENT] = replace(cell_item, amount=rem_cells)
                    else:
                        kept_comps_dict.pop(CELL_POPULATION_COMPONENT, None)
                    taken_comps_dict[CELL_POPULATION_COMPONENT] = replace(cell_item, amount=taken_cells)

                rem_ul = max(0.0, avail_ul - taken_ul)
                new_sid = getattr(w, "sample_id", "")
                if log is not None:
                    sid = new_sid or log.at(carrier.id, wn)
                    if not sid or not log.owns(sid):
                        sid = log.new_node(origin="plate", label=None, visible=log.agent_view)
                    outputs: tuple[Any, ...] = ()
                    if rem_ul > 0.0 or kept_comps_dict:
                        new_sid = log.new_node((sid,), label=None, visible=log.agent_view)
                        outputs = ((new_sid, (carrier.id, wn), rem_ul),)
                    else:
                        new_sid = ""
                    ev = log.record(
                        "consume",
                        instrument=self._device_id,
                        time_s=time_s,
                        inputs=((sid, taken_ul),),
                        outputs=outputs,
                        params={"well": wn, "op": op, "job_id": job_id},
                        loss_ul=taken_ul,
                    )
                    if taken_comps_dict:
                        lin.record_component_mapping_receipts(
                            log, ev.seq, sid, "consumed", ss.components(taken_comps_dict), reference_well=w
                        )
                    if not outputs:
                        log.clear(carrier.id, wn)

                carrier.plate.wells[wn] = replace(
                    w,
                    volume_ul=rem_ul,
                    components=ss.components(kept_comps_dict),
                    sample_id=new_sid,
                )
                consumed_cells_total += taken_cells
                consumed_ul_total += taken_ul
                per_well_pub[wn] = {
                    "status": "ok" if taken_ul >= sample_volume_ul - 1e-9 else "short_volume",
                    "sampled_volume_ul": round(taken_ul, 2),
                    "measured_cells_per_ml": round((taken_cells / max(taken_ul * 1e-3, 1e-9)), 1),
                    "events": int(round(taken_cells)),
                    "viability_pct": round(viability * 100.0, 2),
                }
        return per_well_pub, {
            "consumed_cells_total": round(consumed_cells_total, 4),
            "consumed_ul_total": round(consumed_ul_total, 4),
        }

    def _execute_kingfisher_transfer(
        self,
        world: LabWorld,
        plan: Mapping[str, Any],
        *,
        time_s: float,
        job_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        sample_c = world.get_carrier(plan["sample_id"])
        elution_c = world.get_carrier(plan["elution_id"])
        wells = tuple(plan["wells"])
        mix_eff = float(plan["mix_efficiency"])
        cap_eff = float(plan["capture_efficiency"])
        bind_na = bool(plan.get("bind_nucleic_acids", True))
        req_carryover_ul = max(0.0, float(plan.get("carryover_ul", 0.0)))
        transferred_total = 0.0
        retained_total = 0.0
        eluted_na_total = 0.0
        carryover_ul_total = 0.0

        with world.clock.settled(sample_c.plate, wells) as s_sw, world.clock.settled(elution_c.plate, wells) as e_sw:
            log = world.lineage
            for wn in wells:
                sw = s_sw.get(wn)
                ew = e_sw.get(wn)
                if sw is None or ew is None:
                    continue
                # Step 1 (bind): resuspend beads to capture analyte, then magnetically pellet via settle_profile.
                mixed = ss.resuspend(sw, mix_eff)
                pelleted_comps: dict[str, ss.ComponentState] = {}
                kept_dict: dict[str, ss.ComponentState] = {}
                captured_dict: dict[str, ss.ComponentState] = {}
                bead_capture_frac: float | None = None
                for cname, item in mixed.components.items():
                    if ss.component_type(cname).kind == "particulate":
                        pelleted_item = ss.settle_profile(item, 600.0, 60.0)
                        pelleted_comps[cname] = pelleted_item
                        # Magnetic rod captures pelleted magnetic/bound particulates (not supernatant).
                        pelleted_frac = max(0.0, min(1.0, 1.0 - float(pelleted_item.suspended)))
                        take_frac = max(0.0, min(1.0, cap_eff * pelleted_frac))
                        if cname == MAGNETIC_BEADS_COMPONENT:
                            bead_capture_frac = take_frac
                        taken_amt = float(pelleted_item.amount) * take_frac
                        rem_amt = max(0.0, float(pelleted_item.amount) - taken_amt)
                        if rem_amt > 0.0:
                            kept_dict[cname] = replace(pelleted_item, amount=rem_amt)
                        if taken_amt > 0.0:
                            captured_dict[cname] = replace(pelleted_item, amount=taken_amt)
                    else:
                        pelleted_comps[cname] = item
                        kept_dict[cname] = item

                # Bound nucleic-acid solute capture onto magnetic beads -> elution transfer.
                if bind_na:
                    na_take_frac = (
                        bead_capture_frac
                        if bead_capture_frac is not None
                        else max(0.0, min(1.0, cap_eff * (0.5 + 0.5 * mix_eff)))
                    )
                    if na_take_frac > 0.0:
                        for cname in tuple(kept_dict):
                            if cname not in BINDABLE_NUCLEIC_ACID_COMPONENTS:
                                continue
                            item = kept_dict[cname]
                            taken_amt = float(item.amount) * na_take_frac
                            rem_amt = max(0.0, float(item.amount) - taken_amt)
                            if rem_amt > 0.0:
                                kept_dict[cname] = replace(item, amount=rem_amt)
                            else:
                                kept_dict.pop(cname, None)
                            if taken_amt > 0.0:
                                captured_dict[cname] = replace(item, amount=taken_amt)
                                if cname in ("target_mrna", "dsDNA_template"):
                                    eluted_na_total += taken_amt

                # Optional bead-wetting liquid carryover from sample to elution (strict volume conservation).
                avail_s_ul = max(0.0, float(sw.volume_ul))
                headroom_e_ul = max(0.0, float(elution_c.well_capacity_ul) - float(ew.volume_ul))
                carried_ul = min(req_carryover_ul, avail_s_ul, headroom_e_ul)
                carryover_ul_total += carried_ul
                s_vol_after = max(0.0, avail_s_ul - carried_ul)
                e_vol_after = float(ew.volume_ul) + carried_ul

                pelleted = replace(
                    mixed,
                    volume_ul=s_vol_after,
                    droplet_ul=min(mixed.droplet_ul, s_vol_after),
                    components=ss.components(pelleted_comps),
                )
                kept = ss.components(kept_dict)
                captured = ss.components(captured_dict)
                # Step 3 (elute): resuspend captured beads/analyte into the elution plate!
                eluted_base = replace(ew, volume_ul=e_vol_after, components=ss.combine(ew.components, captured))
                eluted = ss.resuspend(eluted_base, mix_eff)

                s_sid = getattr(sw, "sample_id", "")
                e_sid = getattr(ew, "sample_id", "")
                if log is not None:
                    if not s_sid or not log.owns(s_sid):
                        s_sid = log.new_node(origin="plate", label=None, visible=log.agent_view)
                    new_s_sid = log.new_node((s_sid,), label=None, visible=log.agent_view)
                    new_e_sid = log.new_node((s_sid,), label=None, visible=log.agent_view)
                    ev = log.record(
                        "purify",
                        instrument=self._device_id,
                        time_s=time_s,
                        inputs=((s_sid, carried_ul),),
                        outputs=(
                            (new_s_sid, (sample_c.id, wn), s_vol_after),
                            (new_e_sid, (elution_c.id, wn), e_vol_after),
                        ),
                        params={"well": wn, "op": "start_run", "job_id": job_id, "carryover_ul": round(carried_ul, 4)},
                    )
                    if captured:
                        lin.record_component_mapping_receipts(log, ev.seq, new_e_sid, "eluted", captured, reference_well=eluted)
                    s_sid = new_s_sid
                    e_sid = new_e_sid

                sample_c.plate.wells[wn] = replace(pelleted, components=kept, sample_id=s_sid)
                elution_c.plate.wells[wn] = replace(eluted, sample_id=e_sid)
                if BOUND_ANALYTE_COMPONENT in captured:
                    transferred_total += float(captured[BOUND_ANALYTE_COMPONENT].amount)
                if BOUND_ANALYTE_COMPONENT in kept:
                    retained_total += float(kept[BOUND_ANALYTE_COMPONENT].amount)

        self._last_completed_step = "elute"
        return (
            {
                "steps_completed": ["bind", "wash", "elute"],
                "wells_processed": list(wells),
                "elution_plate_id": elution_c.id,
            },
            {
                "eluted_bound_analyte_ng": round(transferred_total, 4),
                "retained_bound_analyte_ng": round(retained_total, 4),
                "eluted_nucleic_acids_ng": round(eluted_na_total, 4),
                "carryover_ul_total": round(carryover_ul_total, 4),
            },
        )

    def _settle_ctx(
        self,
        ctx: _ActiveCellBeadJob,
        *,
        status: Literal["completed", "failed", "cancelled", "stopped"],
        finished_us: int,
        error: str | None,
    ) -> dict[str, Any]:
        world = self._world
        finished_s = us_to_seconds(finished_us)
        used_s = max(0.0, min(ctx.planned_duration_s, finished_s - ctx.started_s))
        pub_result: dict[str, Any] | None = None
        hid_truth: dict[str, Any] = {}
        kind = ctx.plan["kind"]

        if status != "failed":
            if kind == "run_cst":
                self._cst_passed = status == "completed"
                pub_result = {
                    "cst_passed": self._cst_passed,
                    "laser_check_status": "pass" if self._cst_passed else "incomplete",
                    "bead_cv_summary": "within_spec" if self._cst_passed else "incomplete",
                    "elapsed_s": round(used_s, 3),
                }
            elif kind == "cedex_run" and world is not None:
                wells_res, hid_truth = self._consume_cell_aliquot(
                    world,
                    ctx.plan["carrier_id"],
                    ctx.plan["wells"],
                    sample_volume_ul=ctx.plan["sample_volume_ul"],
                    resuspend=ctx.plan["resuspend_before_draw"],
                    resuspend_efficiency=ctx.plan["resuspend_efficiency"],
                    time_s=finished_s,
                    job_id=ctx.job_id,
                    op=ctx.op,
                )
                pub_result = {"wells": wells_res, "elapsed_s": round(used_s, 3)}
            elif kind == "facs_record" and world is not None:
                wells_res, hid_truth = self._consume_cell_aliquot(
                    world,
                    ctx.plan["carrier_id"],
                    ctx.plan["wells"],
                    sample_volume_ul=ctx.plan["sample_volume_ul"],
                    resuspend=ctx.plan["agitate_before_run"],
                    resuspend_efficiency=ctx.plan["agitate_efficiency"],
                    time_s=finished_s,
                    job_id=ctx.job_id,
                    op=ctx.op,
                )
                pub_result = {"cst_passed": self._cst_passed, "wells": wells_res, "elapsed_s": round(used_s, 3)}
            elif kind == "kingfisher_run" and world is not None:
                if status == "completed":
                    pub_result, hid_truth = self._execute_kingfisher_transfer(
                        world, ctx.plan, time_s=finished_s, job_id=ctx.job_id
                    )
                    pub_result["elapsed_s"] = round(used_s, 3)
                else:
                    step, last_done = self._kingfisher_progress(ctx, used_s)
                    self._last_completed_step = last_done
                    pub_result = {
                        "cancelled_during_step": step,
                        "last_completed_step": last_done,
                        "elapsed_s": round(used_s, 3),
                    }

        ctx.settled = True
        self._active_job = None
        self._last_step_s = max(self._last_step_s, finished_s)
        if status == "failed":
            self._state = "faulted"
            self._fault_code = error or "cell_bead_fault"
        else:
            self._state = "idle"
            self._fault_code = None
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

    def _kingfisher_progress(self, ctx: _ActiveCellBeadJob, elapsed_s: float) -> tuple[str | None, str | None]:
        bind_s = float(ctx.plan["bind_s"])
        wash_s = float(ctx.plan["wash_s"])
        if elapsed_s < bind_s:
            return "bind", None
        if elapsed_s < bind_s + wash_s:
            return "wash", "bind"
        return "elute", "wash"

    def _make_fault_cb(self, ctx: _ActiveCellBeadJob) -> Callable[[DeadlineJob, int], SettlementOutcome | None]:
        def _cb(_job: DeadlineJob, phase_us: int) -> SettlementOutcome | None:
            if ctx.settled or self._active_job is not ctx:
                return None
            rec = self._settle_ctx(ctx, status="failed", finished_us=phase_us, error=ctx.fault_code or "cell_bead_fault")
            return SettlementOutcome(status="failed", result=rec)

        return _cb

    def _on_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active_job
        if ctx is None or ctx.job_id != job.job_id or ctx.settled:
            raise CellBeadFamilyAdapterError("CommandRejected", f"no matching active job {job.job_id!r}", "check state")
        rec = self._settle_ctx(ctx, status="completed", finished_us=due_us, error=None)
        return SettlementOutcome(status="completed", result=rec)

    def cancel(self, job_id: str | None = None, *, status: Literal["cancelled", "stopped"] = "cancelled") -> dict[str, Any]:
        world = self._require_world()
        ctx = self._active_job
        if ctx is None or (job_id is not None and ctx.job_id != job_id):
            raise CellBeadFamilyAdapterError("NoActiveJob", f"{self._device_id} has no active job", "start a job first")
        settled: dict[str, Any] = {}

        def _on_cancel(_job: DeadlineJob, cancel_us: int) -> dict[str, Any]:
            rec = self._settle_ctx(ctx, status=status, finished_us=cancel_us, error=None)
            settled.update(rec)
            return rec

        try:
            event: SettlementEvent = world.cancel_job(ctx.job_id, status=status, on_cancel=_on_cancel, allow_terminal=False)
        except DeadlineError as exc:
            raise CellBeadFamilyAdapterError("CommandRejected", exc.message, exc.fix) from None
        return deepcopy(settled) if settled else deepcopy(event.result)

    def recover(self) -> dict[str, Any]:
        if self._state != "faulted":
            raise CellBeadFamilyAdapterError("CommandRejected", f"{self._device_id} is not faulted", "recover only when faulted")
        self._state = "idle"
        self._fault_code = None
        return self.inspect()

    def job_result(self, job_id: str) -> dict[str, Any]:
        rec = self._public_jobs.get(job_id)
        if rec is None:
            raise CellBeadFamilyAdapterError("CommandRejected", f"unknown job_id {job_id!r}", "pass a valid job_id")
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
            "label": self._spec.label,
            "state": self._state,
            "attached": self.attached,
            "world_id": self._world.world_id if self.attached and self._world is not None else None,
            "slot_names": list(self._slot_ids),
            "confirmed_positions": confirmed,
            "occupied_positions": {k: v for k, v in confirmed.items() if v is not None},
            "active_job_id": self._active_job.job_id if self._active_job is not None else None,
            "fault_code": self._fault_code,
            "next_public_deadline_s": self.next_deadline_s(),
            "public_meta": deepcopy(self._public_meta),
        }
        if self._spec.access_field is not None:
            view[self._spec.access_field] = self._access_open
        now_s = float(self._world.time_s) if self._world is not None else self._last_step_s
        if self._asset_id == "bd_facsariaiii":
            view["cst_passed"] = self._cst_passed
            if self._active_job is not None:
                view["elapsed_s"] = round(max(0.0, now_s - self._active_job.started_s), 3)
            else:
                view["elapsed_s"] = 0.0
        elif self._asset_id == "kingfisher_flex":
            if self._active_job is not None and self._active_job.plan.get("kind") == "kingfisher_run":
                elapsed = max(0.0, now_s - self._active_job.started_s)
                cur, last = self._kingfisher_progress(self._active_job, elapsed)
                view["current_step"] = cur
                view["last_completed_step"] = last
            else:
                view["current_step"] = None
                view["last_completed_step"] = self._last_completed_step
        return _copy_plain_public_value(view, path=f"cell_bead.{self._device_id}.inspect")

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


def attach_cell_bead_device_to_world(
    world: LabWorld,
    asset_id: str,
    *,
    device_id: str | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldCellBeadDeviceAdapter:
    """Create and attach one of the 3 Phase 3B CellBead devices onto ``world``."""
    return WorldCellBeadDeviceAdapter(
        asset_id,
        device_id or asset_id,
        world=world,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def attach_cell_bead_family_to_world(
    world: LabWorld,
    *,
    asset_ids: tuple[str, ...] = PHASE3B_CELL_BEAD_DEVICE_IDS,
) -> dict[str, WorldCellBeadDeviceAdapter]:
    """Attach all 3 Phase 3B CellBead devices onto ``world``."""
    return {aid: attach_cell_bead_device_to_world(world, aid) for aid in asset_ids}


__all__ = [
    "BOUND_ANALYTE_COMPONENT",
    "CELL_BEAD_DECLARED_ERRORS",
    "CELL_BEAD_DEVICE_SPECS",
    "CELL_POPULATION_COMPONENT",
    "CellBeadDeviceSpec",
    "CellBeadFamilyAdapterError",
    "MAGNETIC_BEADS_COMPONENT",
    "PHASE3B_CELL_BEAD_DEVICE_IDS",
    "WorldCellBeadDeviceAdapter",
    "attach_cell_bead_device_to_world",
    "attach_cell_bead_family_to_world",
    "make_kingfisher_bead_plate",
    "make_profile_cell_carrier",
]
