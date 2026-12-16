"""Phase 3C manual empty-vial custody adapter for ``agilent_hs8697`` on ``LabWorld``.

This custody-only unified-world slice connects the Agilent 8697 Headspace Sampler
(``agilent_hs8697``, ``CHEM-108``) into ``LabWorld`` strictly for manual empty
headspace-vial custody across the 48 numbered tray slots ``"1"`` to ``"48"`` and
the three already-registered analytical headspace vial formats
``("headspace_vial_10ml", "headspace_vial_20ml", "headspace_vial_22ml")``
aligned with ``analytical_assets.toml`` (``agilent_hs8697.ports.tray``) and
``docs/evidence/unified_lab_world_phase2/headspace_vial_formats.md``:

1. Single ownership: ``LabWorld`` and ``WorldSlotIndex`` own every ``Carrier``,
   ``Plate``, unified clock entry, and confirmation state. This adapter stores
   only host tray slot observation IDs and public format names across
   ``"1"``..``"48"`` and never duplicates ``Carrier``/``Plate``/``Well`` objects
   or creates a second carrier ledger.
2. Standard ``LabWorld`` callbacks and public views (Option A S2/rollback
   boundary): ``check_load``, ``check_unload``, ``place``, ``remove``, and all
   public query methods rely strictly on public ``CarrierDescriptor``, public
   slot occupancy/confirmation state, and public device state
   (``idle`` / ``running`` / ``faulted``). They never inspect ``Plate.wells``,
   never branch on hidden sample contents, and preserve ``LabWorld.transaction()``
   and ``restore_world_snapshot()`` recovery order untouched.
3. Host-managed empty-vial enforcement scope: empty-carrier validation is
   performed exclusively in the adapter's host-side explicit empty-vial
   construction and managed custody entrypoints (``make_empty_headspace_vial``,
   ``register_empty_vial``, ``register_checked_empty_vial``, ``load_vial`` /
   ``load_empty_vial``). This check is a host-managed custody guard and is NOT
   a world-global ``LabWorld`` empty-slot invariant: direct calls to
   ``LabWorld.register_carrier``, ``LabWorld.move_carrier``, ``LabWorld.aliquot``,
   and ``LabWorld.transfer_liquid`` remain governed by ``LabWorld``'s public
   ``CarrierDescriptor`` and ``SlotCapability`` contract.
4. Format & geometry integrity: preserves ``well_area_mm2=None`` and
   ``usable_volume_ul=None`` on all three registered analytical headspace formats
   without guessing internal cavity area or usable liquid fill, and never
   registers legacy umbrella names ``"vial"`` or ``"headspace_vial"``.
5. Strictly custody-only: internal 12-position oven, GC transfer line, thermal
   or equilibration physics, jobs, analysis, geometry/coordinates, samples, legacy
   ``analytical_station`` heating/acquisition flows, CLI/MCP registration, and
   real hardware are out of scope and untouched.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
import tomllib
from types import MappingProxyType
from typing import Any

from labdojo.paths import ROOT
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, Well, carrier_format
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    is_valid_device_state,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt


HS8697_ASSET_ID: str = "agilent_hs8697"
HS8697_DEFAULT_DEVICE_ID: str = "hs8697"
HS8697_CATALOG_ID: str = "CHEM-108"
HS8697_DISPLAY_NAME: str = "Agilent 8697 Headspace Sampler"
HS8697_LABEL: str = "Headspace autosampler (48-vial tray)"
HS8697_SLOT_COUNT: int = 48
HS8697_SLOT_IDS: tuple[str, ...] = tuple(str(i) for i in range(1, HS8697_SLOT_COUNT + 1))
HS8697_CATALOG_UMBRELLA_FORMAT: str = "headspace_vial"
HS8697_FORBIDDEN_GENERIC_FORMATS: tuple[str, ...] = ("vial", HS8697_CATALOG_UMBRELLA_FORMAT)
HS8697_VIAL_SIZES_ML: tuple[int, ...] = (10, 20, 22)
HS8697_ACCEPTED_FORMATS: tuple[str, ...] = (
    "headspace_vial_10ml",
    "headspace_vial_20ml",
    "headspace_vial_22ml",
)
HS8697_FORMAT_BY_SIZE_ML: Mapping[int, str] = MappingProxyType(
    {
        10: "headspace_vial_10ml",
        20: "headspace_vial_20ml",
        22: "headspace_vial_22ml",
    }
)

# Explicit Option A scope record: empty-carrier enforcement lives in host-managed
# construction/load entrypoints, while direct LabWorld entrypoints remain governed
# by LabWorld's public CarrierDescriptor and SlotCapability contract.
HS8697_EMPTY_CHECK_SCOPE: str = "host_managed_custody_only"
HS8697_DIRECT_WORLD_ENTRYPOINTS_NOT_CONTENT_GATED: tuple[str, ...] = (
    "LabWorld.register_carrier",
    "LabWorld.move_carrier",
    "LabWorld.aliquot",
    "LabWorld.transfer_liquid",
)

HS8697_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The Agilent 8697 tray slot already holds a vial; unload it first.",
    "CarrierMissing": "The Agilent 8697 tray slot is empty or does not hold the expected vial.",
    "PositionUnknown": "The named slot is not one of the Agilent 8697 manual tray positions ('1' to '48').",
    "WrongFormat": (
        "The carrier format is not accepted by agilent_hs8697 "
        "(accepts headspace_vial_10ml, headspace_vial_20ml, headspace_vial_22ml)."
    ),
    "DeviceBusy": "The Agilent 8697 is running and locks tray loading and unloading.",
    "DeviceFaulted": "The Agilent 8697 is faulted and cannot accept a vial until recovered.",
    "CommandRejected": (
        "The Agilent 8697 custody operation is not permitted in the current world, "
        "occupancy, host-managed empty-custody, or confirmation state."
    ),
}


class HS8697EmptyAdapterError(DeviceFault):
    """Declared ``agilent_hs8697`` custody refusal preserving ``station_protocol.DeviceFault`` semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in HS8697_DECLARED_ERRORS:
            raise AssertionError(f"undeclared HS8697 empty adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_hs8697_asset(asset_id: str = HS8697_ASSET_ID) -> dict[str, Any]:
    """Load and verify an immutable copy of ``agilent_hs8697`` from ``analytical_assets.toml``.

    Reads only static catalog metadata (tray capacity 48, umbrella tray port
    declaration ``"headspace_vial"``, and vendor vial sizes ``[10, 20, 22]``).
    Never imports, reads, or calls legacy ``analytical_station`` heating,
    equilibration, transfer-line, or GC acquisition flows.
    """
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "analytical_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown analytical instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    tray = asset.get("ports", {}).get("tray")
    if not isinstance(tray, Mapping):
        raise ValueError(f"Asset {key!r} must declare a 'tray' port")
    capacity = tray.get("capacity")
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != HS8697_SLOT_COUNT:
        raise ValueError(
            f"Asset {key!r} must declare a tray port with capacity {HS8697_SLOT_COUNT}, got {capacity!r}"
        )
    accepts = tuple(tray.get("accepts", ()))
    if HS8697_CATALOG_UMBRELLA_FORMAT not in accepts:
        raise ValueError(
            f"Asset {key!r} tray port must declare {HS8697_CATALOG_UMBRELLA_FORMAT!r}, got {accepts!r}"
        )
    specs = asset.get("specifications")
    if not isinstance(specs, Mapping):
        raise ValueError(f"Asset {key!r} must declare specifications")
    raw_sizes = specs.get("vial_sizes_ml")
    if (
        isinstance(raw_sizes, (str, bytes))
        or not isinstance(raw_sizes, Sequence)
        or any(isinstance(v, bool) or not isinstance(v, int) for v in raw_sizes)
        or tuple(raw_sizes) != HS8697_VIAL_SIZES_ML
    ):
        raise ValueError(
            f"Asset {key!r} specifications.vial_sizes_ml must be {list(HS8697_VIAL_SIZES_ML)}, got {raw_sizes!r}"
        )
    return asset


def is_empty_simulated_well(well: Well) -> bool:
    """Host-side custody predicate verifying a simulated ``Well`` has zero material and zero sample tag."""
    if not isinstance(well, Well):
        raise TypeError(f"well must be a labware.Well instance, got {type(well).__name__}")
    return (
        float(well.volume_ul) == 0.0
        and float(well.dye_nmol) == 0.0
        and float(well.droplet_ul) == 0.0
        and float(well.bubble_ul) == 0.0
        and not well.components
        and not well.surface_components
        and not well.strata
        and not well.sample_id
    )


def is_empty_simulated_carrier(carrier: Carrier) -> bool:
    """Host-side custody predicate verifying every well in ``carrier.plate`` is empty.

    This predicate belongs strictly to host-managed custody entrypoints on
    ``WorldHS8697EmptyAdapter``. Standard ``LabWorld`` slot callbacks never call
    this predicate and never inspect ``Plate.wells``.
    """
    if not isinstance(carrier, Carrier):
        raise TypeError(f"carrier must be a labware.Carrier instance, got {type(carrier).__name__}")
    return all(is_empty_simulated_well(well) for well in carrier.plate.wells.values())


def resolve_headspace_vial_format(format_or_size: str | int = "headspace_vial_20ml") -> str:
    """Resolve an explicit registered headspace vial format name (or integer size 10/20/22 mL)."""
    if isinstance(format_or_size, bool):
        raise HS8697EmptyAdapterError(
            "WrongFormat",
            f"Invalid headspace vial format {format_or_size!r}",
            f"use one of {', '.join(HS8697_ACCEPTED_FORMATS)}",
        )
    if isinstance(format_or_size, int):
        resolved = HS8697_FORMAT_BY_SIZE_ML.get(format_or_size)
        if resolved is None:
            raise HS8697EmptyAdapterError(
                "WrongFormat",
                f"Unsupported headspace vial size {format_or_size} mL (supported: 10, 20, 22 mL)",
                f"use one of {', '.join(HS8697_ACCEPTED_FORMATS)}",
            )
        return resolved
    if not isinstance(format_or_size, str) or not format_or_size.strip():
        raise HS8697EmptyAdapterError(
            "WrongFormat",
            f"Invalid headspace vial format {format_or_size!r}",
            f"use one of {', '.join(HS8697_ACCEPTED_FORMATS)}",
        )
    name = format_or_size.strip()
    if name in HS8697_FORBIDDEN_GENERIC_FORMATS or name not in HS8697_ACCEPTED_FORMATS:
        raise HS8697EmptyAdapterError(
            "WrongFormat",
            f"Format {name!r} is not an explicit registered Agilent 8697 headspace vial format",
            f"use one of {', '.join(HS8697_ACCEPTED_FORMATS)}",
        )
    return name


def make_empty_headspace_vial(
    vial_id: str,
    format_name: str | int = "headspace_vial_20ml",
    *,
    label: str = "",
    seal: str | None = None,
    initialize_empty_well: bool = False,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Carrier:
    """Host-side factory constructing a strictly empty analytical headspace vial ``Carrier``.

    Accepts only the three explicit registered formats ``headspace_vial_10ml``,
    ``headspace_vial_20ml``, and ``headspace_vial_22ml`` (or integer sizes
    ``10``/``20``/``22``). Refuses legacy umbrella names (``"vial"``,
    ``"headspace_vial"``) and cross-family formats, preserves
    ``well_area_mm2=None`` and ``usable_volume_ul=None``, and creates zero
    liquid, dye, droplet, chemical, or biological material.
    """
    cid = _check_nonempty_str(vial_id, name="vial_id")
    if not isinstance(initialize_empty_well, bool):
        raise TypeError("initialize_empty_well must be a bool")
    resolved_format = resolve_headspace_vial_format(format_name)
    spec = carrier_format(resolved_format, family="analytical")
    if spec.well_area_mm2 is not None or spec.usable_volume_ul is not None:
        raise ValueError(
            f"Registered format {resolved_format!r} must preserve unknown well_area_mm2=None "
            f"and usable_volume_ul=None"
        )
    wells = {"A1": Well(0.0, 0.0)} if initialize_empty_well else {}
    return Carrier.from_format(
        cid,
        resolved_format,
        family="analytical",
        wells=wells,
        well_area_mm2=None,
        seal=seal,
        label=label,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


class WorldHS8697EmptyAdapter:
    """Unified ``LabWorld`` manual empty-vial custody adapter for ``agilent_hs8697``.

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract) across the 48 manual tray slots ``"1"``..``"48"``
    for ``("headspace_vial_10ml", "headspace_vial_20ml", "headspace_vial_22ml")``.

    Scope boundary (Option A):
    - Standard ``LabWorld`` callbacks (``check_load``, ``check_unload``, ``place``,
      ``remove``) and public views rely strictly on public ``CarrierDescriptor``,
      slot occupancy/confirmation state, and public device state; they never
      inspect ``Plate.wells`` or branch on hidden sample contents, preserving S2
      isolation and ``LabWorld.transaction()`` recovery order.
    - Empty-carrier verification is enforced strictly at the host-managed custody
      entrypoints (``make_empty_headspace_vial``, ``register_empty_vial``,
      ``register_checked_empty_vial``, ``load_vial`` / ``load_empty_vial``) and
      is explicitly documented as host-managed custody rather than a world-global
      invariant across direct ``LabWorld`` calls.
    """

    KEY = HS8697_ASSET_ID
    SLOT_IDS = HS8697_SLOT_IDS
    ACCEPTED_FORMATS = HS8697_ACCEPTED_FORMATS
    EMPTY_CHECK_SCOPE = HS8697_EMPTY_CHECK_SCOPE

    def __init__(
        self,
        device_id: str = HS8697_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = HS8697_ASSET_ID,
        state: DeviceState = "idle",
        accepted_formats: Sequence[str] | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_hs8697_asset(self._asset_id)
        tray_port = resolved_asset.get("ports", {}).get("tray")
        if not isinstance(tray_port, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare a 'tray' port")
        capacity = tray_port.get("capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != HS8697_SLOT_COUNT:
            raise ValueError(
                f"Asset {self._asset_id!r} tray capacity must be {HS8697_SLOT_COUNT}, got {capacity!r}"
            )
        tray_accepts = tuple(tray_port.get("accepts", ()))
        if HS8697_CATALOG_UMBRELLA_FORMAT not in tray_accepts:
            raise ValueError(
                f"Asset {self._asset_id!r} tray port must declare {HS8697_CATALOG_UMBRELLA_FORMAT!r}, "
                f"got {tray_accepts!r}"
            )
        specs = resolved_asset.get("specifications")
        if not isinstance(specs, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare specifications")
        raw_sizes = specs.get("vial_sizes_ml")
        if (
            isinstance(raw_sizes, (str, bytes))
            or not isinstance(raw_sizes, Sequence)
            or any(isinstance(v, bool) or not isinstance(v, int) for v in raw_sizes)
            or tuple(raw_sizes) != HS8697_VIAL_SIZES_ML
        ):
            raise ValueError(
                f"Asset {self._asset_id!r} specifications.vial_sizes_ml must be {list(HS8697_VIAL_SIZES_ML)}, "
                f"got {raw_sizes!r}"
            )

        raw_formats = HS8697_ACCEPTED_FORMATS if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of explicit headspace vial format names")
        normalized_formats = tuple(
            dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats)
        )
        forbidden_generics = [fmt for fmt in normalized_formats if fmt in HS8697_FORBIDDEN_GENERIC_FORMATS]
        if forbidden_generics:
            raise ValueError(
                f"Generic legacy umbrella format(s) must not be registered or accepted: {', '.join(forbidden_generics)}"
            )
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")
        unsupported_formats = [fmt for fmt in normalized_formats if fmt not in HS8697_ACCEPTED_FORMATS]
        if unsupported_formats:
            raise ValueError(
                f"Phase 3C agilent_hs8697 empty-custody slice accepts only {HS8697_ACCEPTED_FORMATS}, "
                f"got {', '.join(unsupported_formats)}"
            )
        for fmt in normalized_formats:
            spec = carrier_format(fmt, family="analytical")
            if spec.well_area_mm2 is not None or spec.usable_volume_ul is not None:
                raise ValueError(
                    f"Headspace vial format {fmt!r} must preserve unknown well_area_mm2=None and usable_volume_ul=None"
                )

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", HS8697_CATALOG_ID))
        self._display_name: str = str(view_meta.get("display_name", HS8697_DISPLAY_NAME))
        self._label: str = str(resolved_asset.get("label", HS8697_LABEL))
        self._slot_ids: tuple[str, ...] = HS8697_SLOT_IDS
        self._accepted_formats: tuple[str, ...] = normalized_formats
        self._state: DeviceState = state
        self._conditions = conditions
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # Manual 48-position tray custody: no door/lid precondition (operator removes
        # manual racks directly), locked while running, recovery unload permitted while faulted.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"Agilent 8697 manual tray slot {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._position_formats: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._armed_unconfirmed_slots: set[str] = set()
        self._unconfirmed_slots: set[str] = set()
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = HS8697_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldHS8697EmptyAdapter":
        """Create a ``WorldHS8697EmptyAdapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"HS8697 adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldHS8697EmptyAdapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise HS8697EmptyAdapterError(
                    "CommandRejected",
                    f"World {world.world_id!r} already registered a different device under {self._device_id!r}",
                    "choose a distinct device_id or use the registered device instance",
                )
            slot_keys = tuple((self._device_id, slot_id) for slot_id in self._slot_ids)
        else:
            slot_keys = world.register_device(self._device_id, self, conditions=self._conditions)
        self._world = world
        self._slot_keys = tuple(slot_keys)
        return self._slot_keys

    attach_world = attach

    def bind_world(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Bind an adapter already registered on ``world`` via ``world.register_device``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if not world.has_device(self._device_id) or world.get_device(self._device_id) is not self:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"HS8697 adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"HS8697 adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed vial custody operations",
            )
        return self._world

    # ------------------------------------------------------------------ public properties & state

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
    def display_name(self) -> str:
        return self._display_name

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def attached_world(self) -> LabWorld | None:
        return self._world if self.attached else None

    @property
    def attached(self) -> bool:
        return (
            self._world is not None
            and self._world.has_device(self._device_id)
            and self._world.get_device(self._device_id) is self
        )

    @property
    def is_attached(self) -> bool:
        return self.attached

    @property
    def slot_keys(self) -> tuple[SlotKey, ...]:
        return self._slot_keys if self.attached else ()

    @property
    def accepted_formats(self) -> tuple[str, ...]:
        return self._accepted_formats

    @property
    def conditions(self) -> Conditions | Callable[..., Conditions] | None:
        return self._conditions

    @property
    def positions(self) -> Mapping[str, str | None]:
        """Observable host tray occupancies for ``LabWorld`` confirmation reconciliation.

        Omits any slot currently flagged as unconfirmed/unobserved until manual
        observation is restored via ``confirm_manual_slot_observation``.
        """
        return MappingProxyType(
            {
                slot_id: self._positions[slot_id]
                for slot_id in self._slot_ids
                if slot_id not in self._unconfirmed_slots
            }
        )

    def set_state(self, state: DeviceState) -> None:
        """Update public device lifecycle state (``idle``, ``running``, or ``faulted``)."""
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        self._state = state

    # ------------------------------------------------------------------ manual observation hooks

    def arm_unconfirmed_placement(self, slot_id: str) -> None:
        """Require manual inspection on the next placement into tray slot ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(
        self,
        slot_id: str,
        *,
        present: bool = True,
    ) -> str | None:
        """Restore physical tray observation after manual inspection of a pending-confirmation slot.

        Rejects slots that are not awaiting confirmation so already-confirmed
        custody cannot be altered through recovery hooks.
        """
        self._require_slot_capability(slot_id)
        if not isinstance(present, bool):
            raise TypeError("present must be a bool")
        world = self.attached_world
        if world is None:
            pending = slot_id in self._unconfirmed_slots
        else:
            pending = (
                slot_id in self._unconfirmed_slots
                or world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
            )
        if not pending:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is not awaiting confirmation",
                "inspect pending_confirmation_slots and select a tray slot awaiting confirmation",
            )
        self._armed_unconfirmed_slots.discard(slot_id)
        self._unconfirmed_slots.discard(slot_id)
        if not present:
            self._positions[slot_id] = None
            self._position_formats[slot_id] = None
        return self._positions[slot_id]

    # ------------------------------------------------------------------ world-confirmed public queries

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def carrier_at(self, position: str) -> str | None:
        """Return world-confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        """Return world-confirmed tray occupancy (never marks a pending slot as occupied)."""
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied tray entries as ``{slot_id: carrier_id}``."""
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        """Return tray slots awaiting confirmation in ``LabWorld`` or host manual observation."""
        world = self.attached_world
        pending: list[str] = []
        for slot_id in self._slot_ids:
            is_world_uncertain = (
                world is not None
                and world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
            )
            if is_world_uncertain or slot_id in self._unconfirmed_slots:
                pending.append(slot_id)
        return pending

    def attachment_state(self) -> dict[str, Any]:
        """Strictly public attachment summary for this adapter."""
        is_attached = self.attached
        return {
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "slot_count": len(self._slot_ids),
            "slot_range": [self._slot_ids[0], self._slot_ids[-1]],
            "registered_slots": len(self._slot_keys) if is_attached else 0,
            "empty_check_scope": HS8697_EMPTY_CHECK_SCOPE,
        }

    def public_vial_at(self, position: str) -> dict[str, Any] | None:
        """Return strictly public carrier metadata for the world-confirmed vial at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_vials(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for all world-confirmed tray occupants."""
        out: list[dict[str, Any]] = []
        for slot_id in self._slot_ids:
            row = self.public_vial_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    # ------------------------------------------------------------------ host-managed empty-vial custody

    def _require_host_managed_empty_carrier(self, carrier: Carrier) -> None:
        """Host-managed custody check refusing wrong-format or non-empty simulated carriers.

        This check executes ONLY inside host-managed adapter entrypoints
        (``register_checked_empty_vial``, ``load_vial`` / ``load_empty_vial``)
        and is NEVER called from standard ``LabWorld`` slot callbacks or public views.
        """
        if not isinstance(carrier, Carrier):
            raise TypeError(f"carrier must be a labware.Carrier instance, got {type(carrier).__name__}")
        if carrier.format not in self._accepted_formats:
            raise HS8697EmptyAdapterError(
                "WrongFormat",
                f"{self._device_id} does not accept carrier format {carrier.format!r} "
                f"(accepted: {', '.join(self._accepted_formats)})",
                f"use one of {', '.join(self._accepted_formats)}",
            )
        if not is_empty_simulated_carrier(carrier):
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"Host-managed HS8697 empty custody refuses non-empty simulated carrier {carrier.id!r}",
                "supply a strictly empty headspace vial (zero volume, dye, droplets, components, and sample tags)",
            )

    def register_empty_vial(
        self,
        vial_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        format_name: str | int = "headspace_vial_20ml",
        label: str = "",
        seal: str | None = None,
        initialize_empty_well: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Host-managed entrypoint creating and registering an empty headspace vial in ``LabWorld``.

        Constructs an empty ``headspace_vial_10ml``, ``headspace_vial_20ml``, or
        ``headspace_vial_22ml`` carrier preserving ``well_area_mm2=None`` and
        ``usable_volume_ul=None`` with zero material, then registers it on the
        attached ``LabWorld``.
        """
        world = self._require_world()
        resolved_format = resolve_headspace_vial_format(format_name)
        if resolved_format not in self._accepted_formats:
            raise HS8697EmptyAdapterError(
                "WrongFormat",
                f"{self._device_id} does not accept format {resolved_format!r} "
                f"(configured accepted formats: {', '.join(self._accepted_formats)})",
                f"use one of {', '.join(self._accepted_formats)}",
            )
        carrier = make_empty_headspace_vial(
            vial_id,
            resolved_format,
            label=label,
            seal=seal,
            initialize_empty_well=initialize_empty_well,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def register_checked_empty_vial(
        self,
        carrier: Carrier,
        slot: SlotKey | str,
        slot_id: str | None = None,
    ) -> Carrier:
        """Host-managed entrypoint verifying an existing ``Carrier`` is an empty headspace vial before registration.

        Explicitly host-managed custody validation: refuses cross-family formats
        (``WrongFormat``) and non-empty simulated carriers (``CommandRejected``)
        with zero world, clock, or carrier side effects before calling
        ``LabWorld.register_carrier``. Direct ``world.register_carrier`` remains
        governed by ``LabWorld``'s public ``CarrierDescriptor`` contract.
        """
        world = self._require_world()
        self._require_host_managed_empty_carrier(carrier)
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
        """Host-managed entrypoint moving an empty registered vial into tray slot ``(device_id, position)``.

        Host-managed custody guards enforced here before delegating to
        ``LabWorld.move_carrier``:
        - Refuses duplicate same-device seating across two HS8697 tray slots
          (unload first before reseating into another tray position).
        - Verifies on the host side that the targeted registered carrier is an
          empty accepted headspace vial (refusing cross-family formats with
          ``WrongFormat`` and non-empty simulated carriers with ``CommandRejected``
          and zero side effects).

        Scope note: this emptiness check is strictly a host-managed custody check
        at this adapter entrypoint, NOT a world-global ``LabWorld`` invariant.
        Standard ``LabWorld`` callbacks (``check_load``/``place``) depend solely
        on public ``CarrierDescriptor``.
        """
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_key: SlotKey = (self._device_id, position)
        if world.has_carrier(cid) and position in self._capabilities:
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != position:
                raise HS8697EmptyAdapterError(
                    "CommandRejected",
                    f"Vial {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{position}",
                    f"unload {self._device_id}.{cur_loc[1]} to a free slot before loading {self._device_id}.{position}",
                )
            self._require_host_managed_empty_carrier(world.get_carrier(cid))
        return world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    load_empty_vial = load_vial

    def unload_vial(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the world-confirmed vial seated at ``(device_id, position)`` to ``target`` via ``LabWorld``."""
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise HS8697EmptyAdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise HS8697EmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied Agilent 8697 tray position ('1' to '48')",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise HS8697EmptyAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no tray position {slot_id!r}",
                "use a numbered Agilent 8697 tray slot string from '1' to '48'",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self._state}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public load guard depending strictly on public ``CarrierDescriptor`` and state.

        Never inspects ``Plate.wells`` or hidden metadata (S2) and preserves
        ``LabWorld.transaction()`` recovery consistency.
        """
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the tray slot before loading another vial",
            )
        if self._positions[slot_id] is not None:
            raise HS8697EmptyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds vial {self._positions[slot_id]}",
                "unload the current vial before loading another",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard depending strictly on public ``CarrierDescriptor`` and state."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the tray slot before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise HS8697EmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied Agilent 8697 tray slot ('1' to '48')",
            )
        if occupant != carrier.carrier_id:
            raise HS8697EmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a carrier ID into tray ``position`` using public ``CarrierDescriptor`` checks only.

        Refuses duplicate seating of the same ``carrier_id`` across two tray slots
        and honors armed manual-confirmation locks without inspecting ``Plate.wells``.
        """
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise HS8697EmptyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                f"pass a CarrierDescriptor or Carrier with format {', '.join(self._accepted_formats)}",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise HS8697EmptyAdapterError(
                    "CommandRejected",
                    f"Vial {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot} "
                    f"and cannot simultaneously occupy {self._device_id}.{position}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        self._position_formats[position] = descriptor.format
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the HS8697 tray slot, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed carrier ID seated at tray ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise HS8697EmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the tray slot before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise HS8697EmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied Agilent 8697 tray slot ('1' to '48')",
            )
        fmt_name = self._position_formats[position] or self._accepted_formats[0]
        spec = carrier_format(fmt_name, family="analytical")
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format=spec.name,
            category=spec.category,
            label="",
            sealed=(spec.default_seal == "sealed"),
            well_count=spec.well_count,
            well_capacity_ul=spec.well_capacity_ul,
            well_area_mm2=spec.well_area_mm2,  # type: ignore[arg-type]
            well_names=spec.well_names,
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        self._position_formats[position] = None
        return occupant

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection following ``LabWorld`` confirmed custody state.

        Never displays pending-confirmation slots as confirmed occupied, never
        exposes internal oven or transfer-line state, never fabricates thermal,
        pressure, shaking, or chromatographic readouts, and never leaks
        ``hidden_meta``, well contents, or raw host exception details.
        """
        is_attached = self.attached
        confirmed = self.confirmed_positions()
        occupied = {slot_id: cid for slot_id, cid in confirmed.items() if cid is not None}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "catalog_id": self._catalog_id,
            "display_name": self._display_name,
            "label": self._label,
            "state": self._state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_range": [self._slot_ids[0], self._slot_ids[-1]],
            "accepted_formats": list(self._accepted_formats),
            "empty_check_scope": HS8697_EMPTY_CHECK_SCOPE,
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"hs8697.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta`` and physical host tray observations."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
            },
        }


def attach_hs8697_empty_to_world(
    world: LabWorld,
    *,
    device_id: str = HS8697_DEFAULT_DEVICE_ID,
    asset: Mapping[str, Any] | None = None,
    state: DeviceState = "idle",
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldHS8697EmptyAdapter:
    """Create and attach a ``WorldHS8697EmptyAdapter`` to ``world`` in one step."""
    return WorldHS8697EmptyAdapter(
        device_id=device_id,
        world=world,
        asset=asset,
        state=state,
        accepted_formats=accepted_formats,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "HS8697EmptyAdapterError",
    "HS8697_ACCEPTED_FORMATS",
    "HS8697_ASSET_ID",
    "HS8697_CATALOG_ID",
    "HS8697_CATALOG_UMBRELLA_FORMAT",
    "HS8697_DECLARED_ERRORS",
    "HS8697_DEFAULT_DEVICE_ID",
    "HS8697_DIRECT_WORLD_ENTRYPOINTS_NOT_CONTENT_GATED",
    "HS8697_DISPLAY_NAME",
    "HS8697_EMPTY_CHECK_SCOPE",
    "HS8697_FORBIDDEN_GENERIC_FORMATS",
    "HS8697_FORMAT_BY_SIZE_ML",
    "HS8697_LABEL",
    "HS8697_SLOT_COUNT",
    "HS8697_SLOT_IDS",
    "HS8697_VIAL_SIZES_ML",
    "WorldHS8697EmptyAdapter",
    "attach_hs8697_empty_to_world",
    "is_empty_simulated_carrier",
    "is_empty_simulated_well",
    "load_hs8697_asset",
    "make_empty_headspace_vial",
    "resolve_headspace_vial_format",
]
