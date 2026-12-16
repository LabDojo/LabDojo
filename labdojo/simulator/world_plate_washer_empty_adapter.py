"""Phase 3A single-slot empty-plate custody adapter for ``plate_washer`` (405 TS) on ``LabWorld``.

This custody-only unified-world slice connects the Agilent BioTek 405 TS
microplate washer (``plate_washer``, ``CHEM-163``) into ``LabWorld`` strictly
for single-nest empty ``microplate_96`` handling corresponding to
``instrument_assets.toml`` (``ports.nest = { accepts = ["microplate_96"],
capacity = 1 }``, ``load_plate`` in ``idle``, ``unload_plate`` in
``idle``/``faulted``, and no lid/door/tray access precondition):

1. ``LabWorld`` and ``WorldSlotIndex`` remain the single owner of every
   ``Carrier``, ``Plate``, and slot confirmation state. This adapter stores only
   the single host slot observation ID for ``"nest"`` and never duplicates
   ``Carrier`` / ``Plate`` / ``Well`` objects or builds a second carrier ledger.
2. Reuses ``SlotCapability``, ``check_station_load_guard``, and
   ``check_station_unload_guard`` against the declared static ``load_plate`` and
   ``unload_plate`` preconditions (empty slot ``CarrierMissing``, occupied slot
   ``PositionOccupied``, incompatible carrier ``WrongFormat``, unknown slot
   ``PositionUnknown``, ``running`` ``DeviceBusy``, ``faulted`` load
   ``DeviceFaulted`` with faulted unload allowed, and pending-confirmation
   exclusivity), leaving clock time and well materials unchanged on refusal.
3. Projects public occupancy strictly from ``LabWorld``'s confirmed custody
   state (``world.occupant`` / ``world.slot_status``): pending-confirmation
   placements from manual observation hooks or failed host compensation are
   never displayed as confirmed occupied before ``LabWorld.confirm_carrier_slot``,
   and neither ``hidden_meta``, leaky seal internals, nor raw host exception
   messages leak into public views.
4. Strictly local empty-plate custody only: no wash cycles, pumps, manifolds,
   fluid dispensing/aspiration, enzymes, samples, speculative device motions,
   or real-hardware actions. Legacy station code, shared kernel, CLI/MCP,
   parameters, Phase 3 ledger, and fingerprints remain read-only.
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


PLATE_WASHER_ASSET_ID: str = "plate_washer"
PLATE_WASHER_DEFAULT_DEVICE_ID: str = "plate_washer"
PLATE_WASHER_CHEM_ID: str = "CHEM-163"
PLATE_WASHER_LABEL: str = "Microplate washer"
PLATE_WASHER_DISPLAY_NAME: str = "Agilent BioTek 405 TS"
PLATE_WASHER_SLOT_ID: str = "nest"
PLATE_WASHER_SLOT_IDS: tuple[str, ...] = (PLATE_WASHER_SLOT_ID,)
PLATE_WASHER_ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96",)

PLATE_WASHER_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The plate washer nest already holds a microplate; unload it first.",
    "CarrierMissing": "The plate washer nest is empty or does not hold the expected microplate.",
    "PositionUnknown": "The named slot is not the plate washer nest ('nest').",
    "WrongFormat": "The carrier format is not accepted by the plate washer nest (accepts microplate_96).",
    "DeviceBusy": "The plate washer is running and locks loading and unloading.",
    "DeviceFaulted": "The plate washer is faulted and cannot accept a microplate until recovered.",
    "CommandRejected": "The plate washer custody operation is not permitted in the current world, occupancy, or confirmation state.",
}


class PlateWasherEmptyAdapterError(DeviceFault):
    """Declared plate_washer empty-custody refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in PLATE_WASHER_DECLARED_ERRORS:
            raise AssertionError(f"undeclared plate_washer empty adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_plate_washer_asset(asset_id: str = PLATE_WASHER_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the ``plate_washer`` entry from ``instrument_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "instrument_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    nest = asset.get("ports", {}).get(PLATE_WASHER_SLOT_ID)
    if not isinstance(nest, Mapping) or nest.get("capacity") != 1:
        raise ValueError(f"Asset {key!r} must declare a single-capacity {PLATE_WASHER_SLOT_ID!r} port")
    accepts = tuple(nest.get("accepts", ()))
    if PLATE_WASHER_ACCEPTED_FORMATS[0] not in accepts:
        raise ValueError(
            f"Asset {key!r} {PLATE_WASHER_SLOT_ID!r} port must declare {PLATE_WASHER_ACCEPTED_FORMATS[0]!r}"
        )
    commands = asset.get("commands", {})
    if not isinstance(commands, Mapping) or "load_plate" not in commands or "unload_plate" not in commands:
        raise ValueError(f"Asset {key!r} must declare static load_plate and unload_plate commands")
    return asset


class WorldPlateWasherEmptyAdapter:
    """Unified ``LabWorld`` single-slot empty-plate custody adapter for ``plate_washer`` (405 TS).

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract) across the single open nest slot ``("nest",)``
    for empty ``microplate_96`` carriers only.
    """

    KEY = PLATE_WASHER_ASSET_ID
    SLOT_ID = PLATE_WASHER_SLOT_ID
    SLOT_IDS = PLATE_WASHER_SLOT_IDS

    def __init__(
        self,
        device_id: str = PLATE_WASHER_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = PLATE_WASHER_ASSET_ID,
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

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_plate_washer_asset(self._asset_id)
        nest_port = resolved_asset.get("ports", {}).get(PLATE_WASHER_SLOT_ID)
        if not isinstance(nest_port, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare a {PLATE_WASHER_SLOT_ID!r} port")
        capacity = nest_port.get("capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != 1:
            raise ValueError(f"Asset {self._asset_id!r} nest capacity must be 1, got {capacity!r}")
        raw_asset_accepts = nest_port.get("accepts")
        if (
            isinstance(raw_asset_accepts, (str, bytes))
            or not isinstance(raw_asset_accepts, Sequence)
            or not raw_asset_accepts
        ):
            raise ValueError(f"Asset {self._asset_id!r} nest port must declare a non-empty 'accepts' sequence")
        asset_declared_formats = tuple(
            dict.fromkeys(_check_nonempty_str(fmt, name="asset nest accepted format") for fmt in raw_asset_accepts)
        )

        commands = resolved_asset.get("commands")
        if not isinstance(commands, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare static command preconditions")
        load_cmd = commands.get("load_plate")
        unload_cmd = commands.get("unload_plate")
        if not isinstance(load_cmd, Mapping) or not isinstance(unload_cmd, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare load_plate and unload_plate commands")
        load_states = tuple(load_cmd.get("states", ()))
        unload_states = tuple(unload_cmd.get("states", ()))
        if "idle" not in load_states or "running" in load_states or "faulted" in load_states:
            raise ValueError(
                f"Asset {self._asset_id!r} load_plate static precondition must allow idle only, got {load_states!r}"
            )
        if "idle" not in unload_states or "running" in unload_states:
            raise ValueError(
                f"Asset {self._asset_id!r} unload_plate static precondition must allow idle and lock running, "
                f"got {unload_states!r}"
            )
        allow_unload_while_faulted = "faulted" in unload_states

        raw_formats = PLATE_WASHER_ACCEPTED_FORMATS if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of registered carrier format names")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")
        unsupported_formats = [fmt for fmt in normalized_formats if fmt not in PLATE_WASHER_ACCEPTED_FORMATS]
        if unsupported_formats:
            raise ValueError(
                f"Phase 3A plate_washer empty-custody slice accepts only {PLATE_WASHER_ACCEPTED_FORMATS}, "
                f"got {', '.join(unsupported_formats)}"
            )
        undeclared_formats = [fmt for fmt in normalized_formats if fmt not in asset_declared_formats]
        if undeclared_formats:
            raise ValueError(
                f"Asset {self._asset_id!r} nest port does not declare requested format(s): "
                f"{', '.join(undeclared_formats)}"
            )

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", PLATE_WASHER_CHEM_ID))
        self._display_name: str = str(view_meta.get("display_name", PLATE_WASHER_DISPLAY_NAME))
        self._label: str = str(resolved_asset.get("label", PLATE_WASHER_LABEL))
        self._slot_ids: tuple[str, ...] = PLATE_WASHER_SLOT_IDS
        self._accepted_formats: tuple[str, ...] = normalized_formats
        self._asset_declared_formats: tuple[str, ...] = asset_declared_formats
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

        # Match instrument_assets.toml static preconditions without speculative lid/door/motion hooks:
        # single open nest, load in idle only, unload in idle or faulted, both locked while running.
        self._capabilities: dict[str, SlotCapability] = {
            PLATE_WASHER_SLOT_ID: SlotCapability(
                slot_id=PLATE_WASHER_SLOT_ID,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=allow_unload_while_faulted,
                require_access_open=False,
                description="Agilent BioTek 405 TS plate washer single nest",
            )
        }
        self._positions: dict[str, str | None] = {PLATE_WASHER_SLOT_ID: None}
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
        device_id: str = PLATE_WASHER_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldPlateWasherEmptyAdapter":
        """Create a ``WorldPlateWasherEmptyAdapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"Plate washer adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldPlateWasherEmptyAdapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise PlateWasherEmptyAdapterError(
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
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"Plate washer adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"Plate washer adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed plate custody operations",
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
    def asset_declared_formats(self) -> tuple[str, ...]:
        return self._asset_declared_formats

    @property
    def conditions(self) -> Conditions | Callable[..., Conditions] | None:
        return self._conditions

    @property
    def positions(self) -> Mapping[str, str | None]:
        """Observable host nest occupancy for ``LabWorld`` confirmation reconciliation.

        Omits the slot while flagged as unconfirmed/unobserved until manual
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

    def arm_unconfirmed_placement(self, slot_id: str = PLATE_WASHER_SLOT_ID) -> None:
        """Require manual inspection on the next placement into ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(
        self,
        slot_id: str = PLATE_WASHER_SLOT_ID,
        *,
        present: bool = True,
    ) -> str | None:
        """Restore physical nest observation after manual inspection of a pending-confirmation slot.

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
            pending = world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
        if not pending:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is not awaiting confirmation",
                "inspect pending_confirmation_slots and select a slot awaiting confirmation",
            )
        self._armed_unconfirmed_slots.discard(slot_id)
        self._unconfirmed_slots.discard(slot_id)
        if not present:
            self._positions[slot_id] = None
        return self._positions[slot_id]

    # ------------------------------------------------------------------ world-confirmed public queries

    def position_names(self) -> tuple[str, ...]:
        return self._slot_ids

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in self._slot_ids)

    def carrier_at(self, position: str = PLATE_WASHER_SLOT_ID) -> str | None:
        """Return confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        """Return world-confirmed nest occupancy (never marks a pending nest as occupied)."""
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied nest entries as ``{slot_id: carrier_id}``."""
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        """Return slots awaiting confirmation in ``LabWorld`` or host manual observation."""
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
            "slot_names": list(self._slot_ids),
            "registered_slots": len(self._slot_keys) if is_attached else 0,
        }

    def public_plate_at(self, position: str = PLATE_WASHER_SLOT_ID) -> dict[str, Any] | None:
        """Return strictly public carrier metadata for the world-confirmed plate at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_plates(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for confirmed nest occupants."""
        out: list[dict[str, Any]] = []
        for slot_id in self._slot_ids:
            row = self.public_plate_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    # ------------------------------------------------------------------ world-managed empty-plate custody

    def register_empty_plate(
        self,
        plate_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        label: str = "",
        seal: str | None = None,
        initialize_empty_wells: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register an empty ``microplate_96`` carrier in the attached ``LabWorld``.

        Creates zero liquid, buffer, dye, enzyme, or sample components; ``LabWorld``
        remains the sole owner of the returned ``Carrier`` and its ``Plate``.
        """
        world = self._require_world()
        if not isinstance(initialize_empty_wells, bool):
            raise TypeError("initialize_empty_wells must be a bool")
        wells = {"A1": Well(0.0, 0.0)} if initialize_empty_wells else {}
        carrier = Carrier.from_format(
            plate_id,
            PLATE_WASHER_ACCEPTED_FORMATS[0],
            wells=wells,
            seal=seal,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_plate(
        self,
        carrier_id: str,
        position: str = PLATE_WASHER_SLOT_ID,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered empty microplate into ``(device_id, position)`` via ``LabWorld``."""
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_key: SlotKey = (self._device_id, position)
        return world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_plate(
        self,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        position: str = PLATE_WASHER_SLOT_ID,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed plate seated at ``(device_id, position)`` back to ``target`` via ``LabWorld``."""
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise PlateWasherEmptyAdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise PlateWasherEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                f"load a plate into {self._device_id}.{PLATE_WASHER_SLOT_ID} before unloading",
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
            raise PlateWasherEmptyAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use {PLATE_WASHER_SLOT_ID!r}",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self._state}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public load guard reusing ``check_station_load_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the nest before loading another plate",
            )
        if self._positions[slot_id] is not None:
            raise PlateWasherEmptyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds plate {self._positions[slot_id]}",
                "unload the current plate before loading another",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard reusing ``check_station_unload_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the nest before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise PlateWasherEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                f"load a plate into {self._device_id}.{PLATE_WASHER_SLOT_ID} before unloading",
            )
        if occupant != carrier.carrier_id:
            raise PlateWasherEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a plate ID into ``position`` after verifying public format and guard rules."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise PlateWasherEmptyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                f"pass a CarrierDescriptor or Carrier with format {', '.join(self._accepted_formats)}",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the washer nest, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed plate ID seated at ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise PlateWasherEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the nest before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise PlateWasherEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                f"load a plate into {self._device_id}.{PLATE_WASHER_SLOT_ID} before removing",
            )
        world = self.attached_world
        if world is not None and world.has_carrier(occupant):
            descriptor = CarrierDescriptor.from_carrier(world.get_carrier(occupant))
        else:
            spec = carrier_format(self._accepted_formats[0])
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
        return occupant

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection following ``LabWorld`` confirmed custody state.

        Never displays a pending-confirmation nest as confirmed occupied, never
        fabricates wash/pump/fluid/manifold readouts, and never leaks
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
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "plate_id": confirmed[PLATE_WASHER_SLOT_ID],
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"plate_washer.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta`` and physical host nest observation."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
            },
        }


def attach_plate_washer_empty_to_world(
    world: LabWorld,
    *,
    device_id: str = PLATE_WASHER_DEFAULT_DEVICE_ID,
    asset: Mapping[str, Any] | None = None,
    state: DeviceState = "idle",
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldPlateWasherEmptyAdapter:
    """Create and attach a ``WorldPlateWasherEmptyAdapter`` to ``world`` in one step."""
    return WorldPlateWasherEmptyAdapter(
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
    "PLATE_WASHER_ACCEPTED_FORMATS",
    "PLATE_WASHER_ASSET_ID",
    "PLATE_WASHER_CHEM_ID",
    "PLATE_WASHER_DECLARED_ERRORS",
    "PLATE_WASHER_DEFAULT_DEVICE_ID",
    "PLATE_WASHER_DISPLAY_NAME",
    "PLATE_WASHER_LABEL",
    "PLATE_WASHER_SLOT_ID",
    "PLATE_WASHER_SLOT_IDS",
    "PlateWasherEmptyAdapterError",
    "WorldPlateWasherEmptyAdapter",
    "attach_plate_washer_empty_to_world",
    "load_plate_washer_asset",
]
