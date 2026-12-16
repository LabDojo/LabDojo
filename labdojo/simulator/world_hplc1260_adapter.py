"""Phase 3C empty-vial custody adapter for ``agilent_hplc1260`` on ``LabWorld``.

This first unified-world slice connects the Agilent 1260 Infinity III LC
(``agilent_hplc1260``, ``CHEM-097``) into ``LabWorld`` strictly for empty
``vial_2ml`` carrier custody, corresponding to legacy
``("agilent_hplc1260", "opt_in", null)`` manual load/unload behavior:

1. ``LabWorld`` remains the single owner of every ``Carrier``, ``Plate``, and
   the unified clock. This adapter stores only confirmed ``carrier_id`` strings
   across the 132 numbered tray slots ``"1"`` to ``"132"`` and never creates a
   second sample ledger or copies ``Plate`` / ``Well`` instances.
2. Public queries project only public slot occupancy, attachment state, and
   public carrier metadata (``Carrier.inspect()``). They never generate
   measurement records, never fabricate numeric zero readouts, and never leak
   ``hidden_meta`` or well contents (S2 ``DualView``).
3. Load/unload acceptance and refusal depend strictly on public carrier format
   (``vial_2ml``), public tray slot identity/occupancy, and public device state
   (``idle`` / ``running`` / ``faulted``), never inspecting hidden well contents.
4. Supports empty ``vial_2ml`` carriers with unknown internal cavity area
   (``well_area_mm2=None``) across both ``UnifiedLabClock`` models and
   ``LabWorld.transaction()`` rollback without guessing or fabricating area.
5. Strictly custody-only: zero samples, zero injections, zero analytical or
   chemical processes, zero real device I/O, and zero edits to legacy stations,
   CLI registration, or the Phase 3 acceptance ledger.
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    is_valid_device_state,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt


HPLC1260_ASSET_ID: str = "agilent_hplc1260"
HPLC1260_DEFAULT_DEVICE_ID: str = "hplc"
HPLC1260_CHEM_ID: str = "CHEM-097"
HPLC1260_LABEL: str = "HPLC system"
HPLC1260_SLOT_COUNT: int = 132
HPLC1260_SLOT_IDS: tuple[str, ...] = tuple(str(i) for i in range(1, HPLC1260_SLOT_COUNT + 1))
HPLC1260_ACCEPTED_FORMATS: tuple[str, ...] = ("vial_2ml",)
HPLC1260_VIAL_CAPACITY_UL: float = 2000.0
HPLC1260_VIAL_USABLE_VOLUME_UL: float = 1500.0
HPLC1260_TARGET_LEGACY_MODE_KEY: tuple[str, str, None] = (HPLC1260_ASSET_ID, "opt_in", None)

HPLC1260_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The HPLC tray position already holds a carrier; unload it first.",
    "CarrierMissing": "The HPLC tray position is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not one of the HPLC tray positions ('1' to '132').",
    "WrongFormat": "The carrier format is not accepted by agilent_hplc1260 (accepts vial_2ml).",
    "DeviceBusy": "The HPLC is running and does not allow loading or unloading vials.",
    "DeviceFaulted": "The HPLC is faulted and cannot accept a vial until recovered.",
    "CommandRejected": "The HPLC custody operation is not permitted in the current world or attachment state.",
}


class HPLC1260AdapterError(DeviceFault):
    """Declared agilent_hplc1260 custody refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in HPLC1260_DECLARED_ERRORS:
            raise AssertionError(f"undeclared HPLC1260 adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_hplc1260_asset(asset_id: str = HPLC1260_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the agilent_hplc1260 entry from ``analytical_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "analytical_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown analytical instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    tray = asset.get("ports", {}).get("tray")
    if not isinstance(tray, Mapping) or tray.get("capacity") != HPLC1260_SLOT_COUNT:
        raise ValueError(f"Asset {key!r} must declare a tray port with capacity {HPLC1260_SLOT_COUNT}")
    accepts = tuple(tray.get("accepts", ()))
    if not accepts:
        raise ValueError(f"Asset {key!r} tray port must declare at least one accepted carrier format")
    return asset


class WorldHPLC1260Adapter:
    """Unified ``LabWorld`` empty-vial custody adapter for ``agilent_hplc1260``.

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract). Stores only confirmed ``carrier_id`` strings per
    numbered tray slot (``"1"`` to ``"132"``) while delegating all carrier,
    ``Plate``, clock, and transaction ownership to ``LabWorld``.
    """

    KEY = HPLC1260_ASSET_ID
    SLOT_IDS = HPLC1260_SLOT_IDS

    def __init__(
        self,
        device_id: str = HPLC1260_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = HPLC1260_ASSET_ID,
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

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_hplc1260_asset(self._asset_id)
        tray_port = resolved_asset.get("ports", {}).get("tray")
        if not isinstance(tray_port, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare a 'tray' port")
        capacity = tray_port.get("capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != HPLC1260_SLOT_COUNT:
            raise ValueError(f"Asset {self._asset_id!r} tray capacity must be {HPLC1260_SLOT_COUNT}, got {capacity!r}")

        raw_formats = tuple(tray_port.get("accepts", HPLC1260_ACCEPTED_FORMATS)) if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of registered carrier format names")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", HPLC1260_CHEM_ID))
        self._label: str = str(resolved_asset.get("label", HPLC1260_LABEL))
        self._accepted_formats: tuple[str, ...] = normalized_formats
        self._slot_ids: tuple[str, ...] = HPLC1260_SLOT_IDS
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

        # Match legacy opt_in custody rules: 132 numbered slots, no door/drawer lock,
        # no loading/unloading while running, unloading permitted while faulted.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"Agilent 1260 Infinity III autosampler tray slot {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
        self._positions_view: Mapping[str, str | None] = MappingProxyType(self._positions)
        self._world: LabWorld | None = None
        self._slot_keys: tuple[SlotKey, ...] = ()

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ construction & attachment

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = HPLC1260_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldHPLC1260Adapter":
        """Create a ``WorldHPLC1260Adapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise HPLC1260AdapterError(
                "CommandRejected",
                f"HPLC adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldHPLC1260Adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise HPLC1260AdapterError(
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
            raise HPLC1260AdapterError(
                "CommandRejected",
                f"HPLC adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise HPLC1260AdapterError(
                "CommandRejected",
                f"HPLC adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed vial operations",
            )
        return self._world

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
        """Host observations for all 132 slots, used by LabWorld to confirm custody."""
        return self._positions_view

    def set_state(self, state: DeviceState) -> None:
        """Update public device lifecycle state (``idle``, ``running``, or ``faulted``)."""
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        self._state = state

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def occupied_positions(self) -> dict[str, str]:
        """Return confirmed tray occupancies as ``{slot_id: carrier_id}``."""
        occupied = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                occupied[slot_id] = cid
        return occupied

    def carrier_at(self, position: str) -> str | None:
        """Return the confirmed carrier ID, or ``None`` if there is no confirmed occupant."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        return self._positions[position]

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
        }

    def public_vials(self) -> list[dict[str, Any]]:
        """Project public carrier metadata for confirmed tray occupants."""
        out = []
        for slot_id in self._slot_ids:
            row = self.public_vial_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    def public_vial_at(self, position: str) -> dict[str, Any] | None:
        """Return public metadata for the confirmed occupant, if any."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    # ------------------------------------------------------------------ world-managed empty-vial custody

    def register_empty_vial(
        self,
        vial_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        label: str = "",
        seal: str | None = None,
        initialize_empty_well: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register an empty ``vial_2ml`` carrier in the attached ``LabWorld``.

        Preserves ``well_area_mm2=None`` (never guesses internal cavity area) and
        creates zero liquid, dye, or chemical components. ``LabWorld`` owns the
        returned ``Carrier`` and its ``Plate``.
        """
        world = self._require_world()
        if not isinstance(initialize_empty_well, bool):
            raise TypeError("initialize_empty_well must be a bool")
        wells = {"A1": Well(0.0, 0.0)} if initialize_empty_well else {}
        carrier = Carrier.from_format(
            vial_id,
            "vial_2ml",
            family="analytical",
            wells=wells,
            well_area_mm2=None,
            seal=seal,
            label=label,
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
        """Move a world-registered carrier into tray slot ``(device_id, position)``.

        Unknown tray slots are routed through ``LabWorld.move_carrier`` so world
        public slot errors apply with zero side effects. Occupied slots, wrong
        carrier formats, and busy/faulted states also refuse with zero side effects.
        """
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
        """Move the carrier seated at ``(device_id, position)`` to ``target`` via ``LabWorld``.

        Unknown tray slots surface ``LabWorld``'s public slot error with zero side
        effects. Empty valid tray slots refuse with ``CarrierMissing`` and zero
        side effects. Preserves exact ``Carrier`` and ``Plate`` identity on return.
        """
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise HPLC1260AdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is uncertain",
                    "confirm the carrier slot with confirm_carrier_slot before unloading",
                )
            raise HPLC1260AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied HPLC tray position",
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
            raise HPLC1260AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                "use a numbered HPLC tray slot string from '1' to '132'",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self._state}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public load guard (checks only slot, occupancy, format, and state)."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if self._positions[slot_id] is not None:
            raise HPLC1260AdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds carrier {self._positions[slot_id]}",
                "unload the current carrier before loading another vial",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard (checks only slot, occupant ID, and state)."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        occupant = self._positions[slot_id]
        if occupant is None:
            raise HPLC1260AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied HPLC tray slot",
            )
        if occupant != carrier.carrier_id:
            raise HPLC1260AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Confirm seating of ``carrier`` at ``position`` storing only its ``carrier_id``."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise HPLC1260AdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                "pass a CarrierDescriptor or Carrier with format vial_2ml",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed ``carrier_id`` seated at ``position``."""
        self._require_slot_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise HPLC1260AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied HPLC tray slot",
            )
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format=self._accepted_formats[0],
            category="vial",
            label="",
            sealed=False,
            well_count=1,
            well_capacity_ul=HPLC1260_VIAL_CAPACITY_UL,
            well_area_mm2=None,  # type: ignore[arg-type]
            well_names=("A1",),
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public operator projection (no hidden_meta, no wells, no fabricated zeros)."""
        occupied = self.occupied_positions()
        is_attached = self.attached
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "catalog_id": self._catalog_id,
            "label": self._label,
            "state": self._state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_range": [self._slot_ids[0], self._slot_ids[-1]],
            "accepted_formats": list(self._accepted_formats),
            "occupied_positions": occupied,
            # LabWorld also reads this field as a host observation during recovery.
            "positions": dict(self._positions),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"hplc1260.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta`` without duplicating carrier/well state."""
        return {
            **self.inspect(),
            "hidden_meta": deepcopy(self._hidden_meta),
        }


def attach_hplc1260_to_world(
    world: LabWorld,
    *,
    device_id: str = HPLC1260_DEFAULT_DEVICE_ID,
    state: DeviceState = "idle",
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldHPLC1260Adapter:
    """Create and attach a ``WorldHPLC1260Adapter`` to ``world`` in one step."""
    return WorldHPLC1260Adapter(
        device_id=device_id,
        world=world,
        state=state,
        accepted_formats=accepted_formats,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "HPLC1260AdapterError",
    "HPLC1260_ACCEPTED_FORMATS",
    "HPLC1260_ASSET_ID",
    "HPLC1260_CHEM_ID",
    "HPLC1260_DECLARED_ERRORS",
    "HPLC1260_DEFAULT_DEVICE_ID",
    "HPLC1260_LABEL",
    "HPLC1260_SLOT_COUNT",
    "HPLC1260_SLOT_IDS",
    "HPLC1260_TARGET_LEGACY_MODE_KEY",
    "HPLC1260_VIAL_CAPACITY_UL",
    "HPLC1260_VIAL_USABLE_VOLUME_UL",
    "WorldHPLC1260Adapter",
    "attach_hplc1260_to_world",
    "load_hplc1260_asset",
]
