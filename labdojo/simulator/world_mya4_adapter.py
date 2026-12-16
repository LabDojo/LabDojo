"""Phase 3D empty-vessel custody adapter for ``radleys_mya4`` on ``LabWorld``.

This unified-world slice connects the Radleys Mya 4 reaction station
(``radleys_mya4``, ``CHEM-021``) into ``LabWorld`` strictly for four-position
manual empty vessel custody across zones ``"1"`` to ``"4"``:

1. ``LabWorld`` and ``WorldSlotIndex`` remain the single owner of every
   ``Carrier``, ``Plate``, and slot confirmation state. This adapter stores only
   host slot observation IDs across ``("1", "2", "3", "4")`` and never copies
   ``Carrier`` / ``Plate`` / ``Well`` objects or builds a second carrier ledger.
2. Defaults to empty ``mya_vessel_10ml`` only (10000.0 uL capacity,
   ``default_seal="sealed"``, unknown internal area ``well_area_mm2=None``),
   preserving all default public fields and refusals. Callers may explicitly
   opt in to any subset of the catalog-declared empty Mya 4 vessel formats
   (``mya_vessel_10ml``, ``mya_vessel_50ml``, ``mya_vessel_100ml``,
   ``mya_vessel_250ml``, ``mya_vessel_400ml``) via ``accepted_formats``,
   validated against both registered ``synthesis`` carrier formats and the
   resolved asset's ``ports.tray.accepts`` declaration while keeping unknown
   cross-sectional area, pose, and gripping geometry unset.
3. Enforces public custody interlocks by reusing ``SlotCapability``,
   ``check_station_load_guard``, and ``check_station_unload_guard``
   (``WrongFormat``, ``PositionUnknown``, ``PositionOccupied``,
   ``CarrierMissing``, ``DeviceBusy``, ``DeviceFaulted``, and ``CommandRejected``)
   with zero state or clock side effects on refusal.
4. Projects public occupancy strictly from ``LabWorld``'s confirmed custody
   state (``world.occupant`` / ``world.slot_status``): pending-confirmation
   slots from unconfirmed placement or compensating failure remain exclusive,
   are never shown as confirmed occupied before ``LabWorld.confirm_carrier_slot``,
   reject confirmation into wrong already-confirmed slots, and reconcile cleanly
   using physical host observation.
5. Strictly custody-only: zero thermal processes, chemical reactions, stirring,
   caps, grippers, motion parameters, analytical readouts, samples, biology, or
   real-hardware actions.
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


MYA4_ASSET_ID: str = "radleys_mya4"
MYA4_DEFAULT_DEVICE_ID: str = "mya4"
MYA4_CHEM_ID: str = "CHEM-021"
MYA4_LABEL: str = "Radleys Mya 4 reaction station"
MYA4_ZONE_COUNT: int = 4
MYA4_SLOT_IDS: tuple[str, ...] = ("1", "2", "3", "4")
MYA4_ACCEPTED_FORMATS: tuple[str, ...] = ("mya_vessel_10ml",)
MYA4_DEFAULT_ACCEPTED_FORMATS: tuple[str, ...] = MYA4_ACCEPTED_FORMATS
MYA4_OPT_IN_FORMATS: tuple[str, ...] = (
    "mya_vessel_50ml",
    "mya_vessel_100ml",
    "mya_vessel_250ml",
    "mya_vessel_400ml",
)
MYA4_SUPPORTED_FORMATS: tuple[str, ...] = MYA4_DEFAULT_ACCEPTED_FORMATS + MYA4_OPT_IN_FORMATS
MYA4_PENDING_FORMATS: tuple[str, ...] = ()
MYA4_VESSEL_10ML_CAPACITY_UL: float = 10000.0
MYA4_VESSEL_10ML_DEFAULT_SEAL: str = "sealed"

MYA4_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The Mya 4 zone already holds a vessel; unload it first.",
    "CarrierMissing": "The Mya 4 zone is empty or does not hold the expected vessel.",
    "PositionUnknown": "The named slot is not one of the Mya 4 manual zone positions ('1' to '4').",
    "WrongFormat": "The carrier format is not accepted by this Mya 4 empty-custody adapter configuration.",
    "DeviceBusy": "The Mya 4 station is running and does not allow loading or unloading vessels.",
    "DeviceFaulted": "The Mya 4 station is faulted and cannot accept a vessel until recovered.",
    "CommandRejected": "The Mya 4 custody operation is not permitted in the current world, occupancy, or confirmation state.",
}


class Mya4AdapterError(DeviceFault):
    """Declared radleys_mya4 empty-custody refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in MYA4_DECLARED_ERRORS:
            raise AssertionError(f"undeclared Mya4 adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_mya4_asset(asset_id: str = MYA4_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the radleys_mya4 entry from ``synthesis_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "synthesis_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown synthesis instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    tray = asset.get("ports", {}).get("tray")
    if not isinstance(tray, Mapping) or tray.get("capacity") != MYA4_ZONE_COUNT:
        raise ValueError(f"Asset {key!r} must declare a tray port with capacity {MYA4_ZONE_COUNT}")
    accepts = tuple(tray.get("accepts", ()))
    missing = [fmt for fmt in MYA4_SUPPORTED_FORMATS if fmt not in accepts]
    if missing:
        raise ValueError(f"Asset {key!r} tray port must declare {', '.join(missing)}")
    return asset


class WorldMya4Adapter:
    """Unified ``LabWorld`` four-zone empty-vessel custody adapter for ``radleys_mya4``.

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract) across the four manual zone positions
    ``("1", "2", "3", "4")``. Accepts empty ``mya_vessel_10ml`` carriers by
    default and supports explicit opt-in to any catalog-declared Mya 4 vessel
    format via ``accepted_formats``.
    """

    KEY = MYA4_ASSET_ID
    SLOT_IDS = MYA4_SLOT_IDS

    def __init__(
        self,
        device_id: str = MYA4_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = MYA4_ASSET_ID,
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

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_mya4_asset(self._asset_id)
        tray_port = resolved_asset.get("ports", {}).get("tray")
        if not isinstance(tray_port, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare a 'tray' port")
        capacity = tray_port.get("capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != MYA4_ZONE_COUNT:
            raise ValueError(f"Asset {self._asset_id!r} tray capacity must be {MYA4_ZONE_COUNT}, got {capacity!r}")
        raw_asset_accepts = tray_port.get("accepts")
        if isinstance(raw_asset_accepts, (str, bytes)) or not isinstance(raw_asset_accepts, Sequence) or not raw_asset_accepts:
            raise ValueError(f"Asset {self._asset_id!r} tray port must declare a non-empty 'accepts' sequence")
        asset_declared_formats = tuple(
            dict.fromkeys(_check_nonempty_str(fmt, name="asset tray accepted format") for fmt in raw_asset_accepts)
        )

        raw_formats = MYA4_ACCEPTED_FORMATS if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of registered carrier format names")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")
        unsupported_formats = [fmt for fmt in normalized_formats if fmt not in MYA4_SUPPORTED_FORMATS]
        if unsupported_formats:
            raise ValueError(
                f"Phase 3D Mya 4 empty-custody slice supports only {MYA4_SUPPORTED_FORMATS}, "
                f"got {', '.join(unsupported_formats)}"
            )
        undeclared_formats = [fmt for fmt in normalized_formats if fmt not in asset_declared_formats]
        if undeclared_formats:
            raise ValueError(
                f"Asset {self._asset_id!r} tray port does not declare requested format(s): "
                f"{', '.join(undeclared_formats)}"
            )
        for fmt in normalized_formats:
            carrier_format(fmt, family="synthesis")

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", MYA4_CHEM_ID))
        self._label: str = str(resolved_asset.get("label", MYA4_LABEL))
        self._slot_ids: tuple[str, ...] = MYA4_SLOT_IDS
        self._asset_declared_formats: tuple[str, ...] = asset_declared_formats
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

        # Match legacy radleys_mya4 manual custody boundaries without speculative door/cap/thermal interlocks:
        # 4 manual zones ('1'..'4'), no load/unload while running, unload allowed while faulted.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=False,
                description=f"Radleys Mya 4 manual zone position {slot_id}",
            )
            for slot_id in self._slot_ids
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in self._slot_ids}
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
        device_id: str = MYA4_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldMya4Adapter":
        """Create a ``WorldMya4Adapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise Mya4AdapterError(
                "CommandRejected",
                f"Mya 4 adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldMya4Adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise Mya4AdapterError(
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
            raise Mya4AdapterError(
                "CommandRejected",
                f"Mya 4 adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise Mya4AdapterError(
                "CommandRejected",
                f"Mya 4 adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed vessel operations",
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
        """Observable host zone occupancies for ``LabWorld`` confirmation reconciliation.

        Omits slots currently flagged as unconfirmed/unobserved until manual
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
        """Require manual inspection on the next placement into ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(self, slot_id: str, *, present: bool = True) -> str | None:
        """Restore physical zone observation after manual inspection of a pending-confirmation slot.

        Rejects slots that are not awaiting confirmation so already-confirmed
        zones cannot be altered through recovery hooks.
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
            raise Mya4AdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is not awaiting confirmation",
                "inspect pending_confirmation_slots and select a zone awaiting confirmation",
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

    def carrier_at(self, position: str) -> str | None:
        """Return confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        """Return world-confirmed occupancies for zones '1' to '4' (never marks pending zones occupied)."""
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied zones as ``{slot_id: carrier_id}``."""
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        """Return zones awaiting confirmation in ``LabWorld`` or host manual observation."""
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

    def public_vessel_at(self, position: str) -> dict[str, Any] | None:
        """Return strictly public carrier metadata for the world-confirmed occupant at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_vessels(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for all world-confirmed zone vessel occupants."""
        out: list[dict[str, Any]] = []
        for slot_id in self._slot_ids:
            row = self.public_vessel_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    # ------------------------------------------------------------------ world-managed empty-vessel custody

    def register_empty_vessel(
        self,
        vessel_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        format_name: str | None = None,
        label: str = "",
        seal: str | None = None,
        initialize_empty_well: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register an empty Mya 4 vessel carrier in the attached ``LabWorld``.

        Defaults to ``mya_vessel_10ml`` when accepted by this adapter (or the
        first accepted format otherwise), preserves legacy capacities and
        ``default_seal="sealed"``, and keeps unknown internal cross-sectional
        area as ``well_area_mm2=None`` with zero liquid, reagents, or
        chemical/biological components.
        """
        world = self._require_world()
        if not isinstance(initialize_empty_well, bool):
            raise TypeError("initialize_empty_well must be a bool")
        if format_name is None:
            resolved_format = (
                MYA4_ACCEPTED_FORMATS[0]
                if MYA4_ACCEPTED_FORMATS[0] in self._accepted_formats
                else self._accepted_formats[0]
            )
        else:
            resolved_format = _check_nonempty_str(format_name, name="format_name")
            if resolved_format not in self._accepted_formats:
                raise Mya4AdapterError(
                    "WrongFormat",
                    f"{self._device_id} does not accept vessel format {resolved_format!r} "
                    f"(accepted: {', '.join(self._accepted_formats)})",
                    "pass an accepted Mya 4 format or configure accepted_formats explicitly",
                )
        wells = {"A1": Well(0.0, 0.0)} if initialize_empty_well else {}
        carrier = Carrier.from_format(
            vessel_id,
            resolved_format,
            family="synthesis",
            wells=wells,
            well_area_mm2=None,
            seal=seal,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_vessel(
        self,
        carrier_id: str,
        position: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered empty vessel into manual zone ``(device_id, position)``.

        Refuses direct zone-to-zone double seating within Mya 4 (unload before
        reseating) and routes slot/guard validation through ``LabWorld.move_carrier``
        so all refusals preserve world state and clock time.
        """
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_key: SlotKey = (self._device_id, position)
        if world.has_carrier(cid) and position in self._capabilities:
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != position:
                raise Mya4AdapterError(
                    "CommandRejected",
                    f"Vessel {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{position}",
                    f"unload {self._device_id}.{cur_loc[1]} to a free slot before loading {self._device_id}.{position}",
                )
        return world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_vessel(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed vessel seated at ``(device_id, position)`` to ``target`` via ``LabWorld``."""
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise Mya4AdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise Mya4AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied Mya 4 zone position ('1' to '4')",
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
            raise Mya4AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no zone position {slot_id!r}",
                "use a numbered Mya 4 manual zone string from '1' to '4'",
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
            raise Mya4AdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the zone before loading another vessel",
            )
        if self._positions[slot_id] is not None:
            raise Mya4AdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds vessel {self._positions[slot_id]}",
                "unload the current vessel before loading another",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard reusing ``check_station_unload_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise Mya4AdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the zone before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise Mya4AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied Mya 4 zone position ('1' to '4')",
            )
        if occupant != carrier.carrier_id:
            raise Mya4AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a vessel ID into ``position``, refusing duplicate occupancy across Mya 4 zones."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise Mya4AdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                f"pass a CarrierDescriptor or Carrier with an accepted format ({', '.join(self._accepted_formats)})",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise Mya4AdapterError(
                    "CommandRejected",
                    f"Vessel {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot} "
                    f"and cannot simultaneously occupy {self._device_id}.{position}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise Mya4AdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the Mya 4 zone, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed vessel ID seated at ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise Mya4AdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the zone before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise Mya4AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied Mya 4 zone position ('1' to '4')",
            )
        world = self.attached_world
        if world is not None and world.has_carrier(occupant):
            descriptor = CarrierDescriptor.from_carrier(world.get_carrier(occupant))
        else:
            fallback_spec = carrier_format(self._accepted_formats[0], family="synthesis")
            descriptor = CarrierDescriptor(
                carrier_id=occupant,
                format=fallback_spec.name,
                category=fallback_spec.category,
                label="",
                sealed=(fallback_spec.default_seal == "sealed"),
                well_count=fallback_spec.well_count,
                well_capacity_ul=fallback_spec.well_capacity_ul,
                well_area_mm2=fallback_spec.well_area_mm2,  # type: ignore[arg-type]
                well_names=fallback_spec.well_names,
            )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection following ``LabWorld`` confirmed custody state.

        Never displays pending-confirmation zones as confirmed occupied, never
        fabricates thermal/stirring/analytical readouts, and never leaks
        ``hidden_meta``, well contents, or raw host exception details.
        """
        is_attached = self.attached
        confirmed = self.confirmed_positions()
        occupied = {slot_id: cid for slot_id, cid in confirmed.items() if cid is not None}
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "catalog_id": self._catalog_id,
            "label": self._label,
            "state": self._state,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "public_meta": deepcopy(self._public_meta),
        }
        return _copy_plain_public_value(view, path=f"mya4.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta`` and physical host zone observations."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
            },
        }


def attach_mya4_to_world(
    world: LabWorld,
    *,
    device_id: str = MYA4_DEFAULT_DEVICE_ID,
    asset: Mapping[str, Any] | None = None,
    state: DeviceState = "idle",
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldMya4Adapter:
    """Create and attach a ``WorldMya4Adapter`` to ``world`` in one step."""
    return WorldMya4Adapter(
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
    "MYA4_ACCEPTED_FORMATS",
    "MYA4_ASSET_ID",
    "MYA4_CHEM_ID",
    "MYA4_DECLARED_ERRORS",
    "MYA4_DEFAULT_ACCEPTED_FORMATS",
    "MYA4_DEFAULT_DEVICE_ID",
    "MYA4_LABEL",
    "MYA4_OPT_IN_FORMATS",
    "MYA4_PENDING_FORMATS",
    "MYA4_SLOT_IDS",
    "MYA4_SUPPORTED_FORMATS",
    "MYA4_VESSEL_10ML_CAPACITY_UL",
    "MYA4_VESSEL_10ML_DEFAULT_SEAL",
    "MYA4_ZONE_COUNT",
    "Mya4AdapterError",
    "WorldMya4Adapter",
    "attach_mya4_to_world",
    "load_mya4_asset",
]
