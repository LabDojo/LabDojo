"""Phase 3E empty-pan custody adapter for ``ta_dsc2500`` on ``LabWorld``.

This unified-world slice connects the TA Instruments Discovery DSC 2500
(``ta_dsc2500``, ``CHEM-131``) into ``LabWorld`` for empty
``tzero_hermetic_pan`` custody across the manual furnace seats
``DSC_CELL_POSITIONS`` (``sample_cell``, ``reference_cell``) and, when
explicitly enabled via ``enable_tray=True``, the 54 logical autosampler tray
slots ``DSC_TRAY_POSITIONS`` (``"1"``..``"54"``):

1. ``LabWorld`` and ``WorldSlotIndex`` remain the single owner of every
   ``Carrier``, ``Plate``, and slot confirmation state. This adapter stores only
   host slot observation IDs across active slots and never duplicates
   ``Carrier``/``Plate``/``Well`` objects or builds a second generic ledger.
2. Preserves the default manual 2-cell mode (``enable_tray=False``) field for
   field. Furnace seats reuse ``SlotCapability(require_access_open=True,
   access_field="cell_lid_open")`` so closed-lid load/unload refuses with
   ``DoorClosed`` and zero side effects. When ``enable_tray=True``, tray slots
   ``"1"``..``"54"`` reuse ``SlotCapability(require_access_open=False,
   allow_while_running=False, allow_unload_while_faulted=True)`` to match
   legacy ``DSC2500``: bench <-> tray handling is allowed with the furnace lid
   closed while tray <-> furnace transfers still require an open furnace lid.
3. Prevents a single pan from occupying multiple DSC slots at once while
   supporting independent custody and bench/tray/furnace round-trips of
   separate empty pans with exact ``Carrier`` and ``Plate`` object identity.
4. Projects public occupancy strictly from ``LabWorld``'s confirmed custody
   state (``world.occupant`` / ``world.slot_status``): before recovery via
   ``LabWorld.confirm_carrier_slot``, unconfirmed or exception-compensated
   positions are never displayed as confirmed occupied, and neither private
   metadata nor raw host exceptions leak into public views.
5. Strictly logical empty-pan custody only: mechanical autosampler trajectories,
   unmeasured coordinates, furnace temperature/heat flow, purge/equilibrate
   jobs, samples, real devices, CLI/MCP routing, and Phase 3 ledger remain out
   of scope and read-only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
import tomllib
from types import MappingProxyType
from typing import Any

from labdojo.paths import ROOT
from labdojo.simulator.biophysics.instruments_calorimetry import (
    DSC_CELL_POSITIONS,
    DSC_TRAY_POSITIONS,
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
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, Well
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    is_valid_device_state,
)
from labdojo.simulator.world_slots import SlotKey, TransferReceipt


DSC2500_ASSET_ID: str = "ta_dsc2500"
DSC2500_DEFAULT_DEVICE_ID: str = "dsc"
DSC2500_CHEM_ID: str = "CHEM-131"
DSC2500_LABEL: str = "Differential scanning calorimeter"
DSC2500_CELL_SLOTS: tuple[str, ...] = tuple(DSC_CELL_POSITIONS.keys())
DSC2500_TRAY_SLOTS: tuple[str, ...] = DSC_TRAY_POSITIONS
DSC2500_TRAY_CAPACITY: int = len(DSC2500_TRAY_SLOTS)
DSC2500_ALL_SLOTS: tuple[str, ...] = DSC2500_CELL_SLOTS + DSC2500_TRAY_SLOTS
DSC2500_ACCEPTED_FORMATS: tuple[str, ...] = ("tzero_hermetic_pan",)
DSC2500_PAN_CAPACITY_UL: float = 40.0
DSC2500_PAN_WELL_AREA_MM2: float = 20.0
DSC2500_ACCESS_FIELD: str = "cell_lid_open"

DSC2500_DECLARED_ERRORS: dict[str, str] = {
    "DoorClosed": "The DSC cell lid is closed; call open_cell_lid before loading or unloading furnace seats.",
    "PositionOccupied": "The DSC slot already holds a pan; unload it first.",
    "CarrierMissing": "The DSC slot is empty or does not hold the expected pan.",
    "PositionUnknown": "The named slot is not a valid active DSC slot ('sample_cell', 'reference_cell', or enabled tray '1'..'54').",
    "WrongFormat": "The carrier format is not accepted by DSC slots (accepts tzero_hermetic_pan).",
    "DeviceBusy": "The DSC is running and locks cell lid and pan handling.",
    "DeviceFaulted": "The DSC is faulted and cannot accept a new pan until recovered.",
    "CommandRejected": "The DSC custody operation is not permitted in the current world, occupancy, tray mode, or confirmation state.",
}


class DSC2500AdapterError(DeviceFault):
    """Declared ta_dsc2500 custody refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in DSC2500_DECLARED_ERRORS:
            raise AssertionError(f"undeclared DSC2500 adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_dsc2500_asset(asset_id: str = DSC2500_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the ta_dsc2500 entry from ``biophysics_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "biophysics_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown biophysics instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    tray = asset.get("ports", {}).get("tray")
    if not isinstance(tray, Mapping) or "tzero_hermetic_pan" not in tuple(tray.get("accepts", ())):
        raise ValueError(f"Asset {key!r} must accept tzero_hermetic_pan")
    return asset


class WorldDSC2500Adapter:
    """Unified ``LabWorld`` empty-pan custody adapter for ``ta_dsc2500``.

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract) across the two manual furnace seats
    ``("sample_cell", "reference_cell")`` by default, and optionally across the
    54 logical autosampler tray slots ``("1", ..., "54")`` when constructed
    with ``enable_tray=True``. Public projections follow ``LabWorld``'s
    confirmed custody state and never expose unconfirmed slots as confirmed
    occupied, private metadata, or raw host exceptions.
    """

    KEY = DSC2500_ASSET_ID
    CELL_SLOTS = DSC2500_CELL_SLOTS
    TRAY_SLOTS = DSC2500_TRAY_SLOTS

    def __init__(
        self,
        device_id: str = DSC2500_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = DSC2500_ASSET_ID,
        state: DeviceState = "idle",
        cell_lid_open: bool = False,
        enable_tray: bool = False,
        accepted_formats: Sequence[str] | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        if not isinstance(cell_lid_open, bool):
            raise TypeError("cell_lid_open must be a bool")
        if not isinstance(enable_tray, bool):
            raise TypeError("enable_tray must be a bool")

        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_dsc2500_asset(self._asset_id)
        tray_port = resolved_asset.get("ports", {}).get("tray")
        if not isinstance(tray_port, Mapping) or "tzero_hermetic_pan" not in tuple(tray_port.get("accepts", ())):
            raise ValueError(f"Asset {self._asset_id!r} must accept tzero_hermetic_pan")
        if enable_tray and tray_port.get("capacity") != DSC2500_TRAY_CAPACITY:
            raise ValueError(
                f"Asset {self._asset_id!r} tray capacity must be {DSC2500_TRAY_CAPACITY}, "
                f"got {tray_port.get('capacity')!r}"
            )

        default_formats = tuple(DSC_CELL_POSITIONS["sample_cell"])
        raw_formats = default_formats if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of registered carrier format names")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", DSC2500_CHEM_ID))
        self._label: str = str(resolved_asset.get("label", DSC2500_LABEL))
        self._enable_tray: bool = enable_tray
        self._slot_ids: tuple[str, ...] = DSC2500_ALL_SLOTS if enable_tray else DSC2500_CELL_SLOTS
        self._accepted_formats: tuple[str, ...] = normalized_formats
        self._state: DeviceState = state
        self._cell_lid_open: bool = cell_lid_open
        self._conditions = conditions
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        # Manual furnace custody: lid must be open for both load and unload;
        # no loading/unloading while running; unloading while faulted is allowed once lid is open.
        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=True,
                require_access_open=True,
                access_field=DSC2500_ACCESS_FIELD,
                description=f"TA Discovery DSC 2500 manual furnace {slot_id}",
            )
            for slot_id in DSC2500_CELL_SLOTS
        }
        if enable_tray:
            # Logical autosampler tray slots ("1".."54"): open tray access does not require
            # opening the furnace cell lid (matches legacy DSC2500._check_cell_access), while
            # running locks all pan handling and faulted refuses new loads but permits recovery unload.
            for slot_id in DSC2500_TRAY_SLOTS:
                self._capabilities[slot_id] = SlotCapability(
                    slot_id=slot_id,
                    accepted_formats=self._accepted_formats,
                    allow_while_running=False,
                    allow_unload_while_faulted=True,
                    require_access_open=False,
                    access_field=DSC2500_ACCESS_FIELD,
                    description=f"TA Discovery DSC 2500 autosampler tray slot {slot_id}",
                )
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
        device_id: str = DSC2500_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldDSC2500Adapter":
        """Create a ``WorldDSC2500Adapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"DSC adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldDSC2500Adapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise DSC2500AdapterError(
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
            raise DSC2500AdapterError(
                "CommandRejected",
                f"DSC adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"DSC adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed pan operations",
            )
        return self._world

    # ------------------------------------------------------------------ public properties & lid control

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
    def cell_lid_open(self) -> bool:
        return self._cell_lid_open

    @property
    def tray_enabled(self) -> bool:
        return self._enable_tray

    @property
    def cell_slots(self) -> tuple[str, ...]:
        return DSC2500_CELL_SLOTS

    @property
    def tray_slots(self) -> tuple[str, ...]:
        return DSC2500_TRAY_SLOTS if self._enable_tray else ()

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
        """Observable host cell occupancies for ``LabWorld`` reconciliation.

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

    def open_cell_lid(self) -> dict[str, bool]:
        """Open the DSC furnace cell lid (allowed while ``idle`` or ``faulted``, refused while ``running``)."""
        if self._state == "running":
            raise DSC2500AdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot open the cell lid",
                "wait for the active run to finish or stop it before opening the cell lid",
            )
        self._cell_lid_open = True
        return {"cell_lid_open": True}

    def close_cell_lid(self) -> dict[str, bool]:
        """Close the DSC furnace cell lid (allowed while ``idle`` or ``faulted``, refused while ``running``)."""
        if self._state == "running":
            raise DSC2500AdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot close the cell lid",
                "wait for the active run to finish or stop it before closing the cell lid",
            )
        self._cell_lid_open = False
        return {"cell_lid_open": False}

    # ------------------------------------------------------------------ manual observation hooks

    def arm_unconfirmed_placement(self, slot_id: str) -> None:
        """Require manual inspection on the next placement into ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(self, slot_id: str, *, present: bool = True) -> str | None:
        """Restore physical slot observation after manual inspection of an unconfirmed seat.

        When ``present=True``, keeps the physically seated carrier observable so
        ``LabWorld.confirm_carrier_slot`` can confirm it into that furnace seat.
        When ``present=False``, clears the physical host seat so
        ``LabWorld.confirm_carrier_slot`` can safely confirm the carrier back to
        its source slot.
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
            raise DSC2500AdapterError(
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
        """Return world-confirmed occupancies for both furnace seats (never shows unconfirmed seats as occupied)."""
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied furnace seats as ``{slot_id: carrier_id}``."""
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        """Return furnace seats awaiting confirmation in ``LabWorld`` or host manual observation."""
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

    def cell_view(self) -> dict[str, str | None]:
        """Confirmed public furnace seat summary (``sample_pan_id``, ``reference_pan_id``)."""
        return {
            "sample_pan_id": self.carrier_at("sample_cell"),
            "reference_pan_id": self.carrier_at("reference_cell"),
        }

    def tray_occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied autosampler tray slots as ``{slot_id: carrier_id}``."""
        if not self._enable_tray:
            return {}
        out: dict[str, str] = {}
        for slot_id in DSC2500_TRAY_SLOTS:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def attachment_state(self) -> dict[str, Any]:
        """Strictly public attachment summary for this adapter."""
        is_attached = self.attached
        return {
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "device_id": self._device_id,
            "asset_id": self._asset_id,
            "slot_names": list(self._slot_ids),
            "registered_slots": len(self._slot_keys) if is_attached else 0,
        }

    def public_pan_at(self, position: str) -> dict[str, Any] | None:
        """Return strictly public carrier metadata for the world-confirmed occupant at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_pans(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for all world-confirmed furnace pan occupants."""
        out: list[dict[str, Any]] = []
        for slot_id in self._slot_ids:
            row = self.public_pan_at(slot_id)
            if row is not None:
                out.append(row)
        return out

    # ------------------------------------------------------------------ world-managed empty-pan custody

    def register_empty_pan(
        self,
        pan_id: str,
        slot: SlotKey | str,
        slot_id: str | None = None,
        *,
        label: str = "",
        seal: str | None = None,
        initialize_empty_well: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> Carrier:
        """Create and register an empty ``tzero_hermetic_pan`` carrier in the attached ``LabWorld``."""
        world = self._require_world()
        if not isinstance(initialize_empty_well, bool):
            raise TypeError("initialize_empty_well must be a bool")
        wells = {"A1": Well(0.0, 0.0)} if initialize_empty_well else {}
        carrier = Carrier.from_format(
            pan_id,
            "tzero_hermetic_pan",
            family="biophysics",
            wells=wells,
            seal=seal,
            label=label,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
        world.register_carrier(carrier, slot, slot_id)
        return carrier

    def load_pan(
        self,
        carrier_id: str,
        position: str,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered empty pan into furnace seat ``(device_id, position)``.

        Refuses loading a pan that already occupies the other furnace seat (a
        single pan must be unloaded before reseating and can never double-occupy).
        Unknown positions route through ``LabWorld.move_carrier`` public slot errors.
        """
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_key: SlotKey = (self._device_id, position)
        if world.has_carrier(cid) and position in self._capabilities:
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != position:
                raise DSC2500AdapterError(
                    "CommandRejected",
                    f"Pan {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{position}",
                    f"unload {self._device_id}.{cur_loc[1]} to a free slot before loading {self._device_id}.{position}",
                )
        return world.move_carrier(
            cid,
            target_key,
            transfer_id=transfer_id,
            expected_source=expected_source,
        )

    def unload_pan(
        self,
        position: str,
        target: SlotKey | str,
        target_slot: str | None = None,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed pan seated at ``(device_id, position)`` back to ``target`` via ``LabWorld``."""
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise DSC2500AdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise DSC2500AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied DSC furnace cell seat",
            )
        return world.move_carrier(
            carrier.id,
            target,
            target_slot,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    def _require_tray_enabled(self) -> None:
        if not self._enable_tray:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"Autosampler tray custody is disabled on {self._device_id}",
                "construct WorldDSC2500Adapter with enable_tray=True",
            )

    def _require_tray_slot(self, tray_position: object) -> str:
        if not isinstance(tray_position, str) or tray_position not in DSC2500_TRAY_SLOTS:
            raise DSC2500AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no autosampler tray slot {tray_position!r}",
                "use a tray slot from '1' to '54'",
            )
        return tray_position

    def _require_cell_slot(self, cell_position: object) -> str:
        if not isinstance(cell_position, str) or cell_position not in DSC2500_CELL_SLOTS:
            raise DSC2500AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no furnace cell slot {cell_position!r}",
                "use 'sample_cell' or 'reference_cell'",
            )
        return cell_position

    def _move_internal_slot(
        self,
        source_position: str,
        target_position: str,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        world = self._require_world()
        source_key: SlotKey = (self._device_id, source_position)
        target_key: SlotKey = (self._device_id, target_position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if (
                world.slot_status(source_key).uncertain_carrier is not None
                or source_position in self._unconfirmed_slots
            ):
                raise DSC2500AdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{source_position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before moving",
                )
            raise DSC2500AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{source_position} is empty",
                "specify an occupied DSC source slot",
            )
        return world.move_carrier(
            carrier.id,
            target_key,
            transfer_id=transfer_id,
            expected_source=source_key,
        )

    def move_tray_to_cell(
        self,
        tray_position: str,
        cell_position: str,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Logically move the confirmed empty pan from a tray slot into a furnace seat via ``LabWorld``."""
        self._require_world()
        self._require_tray_enabled()
        src = self._require_tray_slot(tray_position)
        dst = self._require_cell_slot(cell_position)
        return self._move_internal_slot(src, dst, transfer_id=transfer_id)

    def move_cell_to_tray(
        self,
        cell_position: str,
        tray_position: str,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Logically move the confirmed empty pan from a furnace seat back into a tray slot via ``LabWorld``."""
        self._require_world()
        self._require_tray_enabled()
        src = self._require_cell_slot(cell_position)
        dst = self._require_tray_slot(tray_position)
        return self._move_internal_slot(src, dst, transfer_id=transfer_id)

    # ------------------------------------------------------------------ CarrierSlotGuard & CarrierHost

    def _require_slot_capability(self, slot_id: object) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            if self._enable_tray:
                raise DSC2500AdapterError(
                    "PositionUnknown",
                    f"{self._device_id} has no DSC slot {slot_id!r}",
                    "use 'sample_cell', 'reference_cell', or a tray slot from '1' to '54'",
                )
            raise DSC2500AdapterError(
                "PositionUnknown",
                f"{self._device_id} has no furnace cell slot {slot_id!r}",
                "use 'sample_cell' or 'reference_cell'",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self._state, DSC2500_ACCESS_FIELD: self._cell_lid_open}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public load guard reusing ``check_station_load_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before loading another pan",
            )
        if self._positions[slot_id] is not None:
            raise DSC2500AdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds pan {self._positions[slot_id]}",
                "unload the current pan before loading another",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard reusing ``check_station_unload_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise DSC2500AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied DSC furnace cell seat",
            )
        if occupant != carrier.carrier_id:
            raise DSC2500AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a pan ID into ``position``, refusing duplicate pan occupancy across both furnace cells."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise DSC2500AdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                "pass a CarrierDescriptor or Carrier with format tzero_hermetic_pan",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise DSC2500AdapterError(
                    "CommandRejected",
                    f"Pan {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot} "
                    f"and cannot simultaneously occupy {self._device_id}.{position}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise DSC2500AdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the furnace seat, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the pan ID seated at ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise DSC2500AdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the slot before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise DSC2500AdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied DSC furnace cell seat",
            )
        descriptor = CarrierDescriptor(
            carrier_id=occupant,
            format=self._accepted_formats[0],
            category="pan",
            label="",
            sealed=False,
            well_count=1,
            well_capacity_ul=DSC2500_PAN_CAPACITY_UL,
            well_area_mm2=DSC2500_PAN_WELL_AREA_MM2,
            well_names=("A1",),
        )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection following ``LabWorld`` confirmed custody state.

        Never displays unconfirmed positions as confirmed occupied, never
        fabricates thermal/heat-flow readouts, and never leaks ``hidden_meta``,
        well contents, or raw host exception details.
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
            DSC2500_ACCESS_FIELD: self._cell_lid_open,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "cell": {
                "sample_pan_id": confirmed["sample_cell"],
                "reference_pan_id": confirmed["reference_cell"],
            },
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "public_meta": deepcopy(self._public_meta),
        }
        if self._enable_tray:
            view["tray_enabled"] = True
            view["tray_occupied_positions"] = {
                slot_id: cid for slot_id in DSC2500_TRAY_SLOTS if (cid := confirmed[slot_id]) is not None
            }
        return _copy_plain_public_value(view, path=f"dsc2500.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection adding ``hidden_meta`` and physical host seat observations."""
        return {
            **self.inspect(),
            "hidden_meta": {
                **deepcopy(self._hidden_meta),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
            },
        }


def attach_dsc2500_to_world(
    world: LabWorld,
    *,
    device_id: str = DSC2500_DEFAULT_DEVICE_ID,
    state: DeviceState = "idle",
    cell_lid_open: bool = False,
    enable_tray: bool = False,
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldDSC2500Adapter:
    """Create and attach a ``WorldDSC2500Adapter`` to ``world`` in one step."""
    return WorldDSC2500Adapter(
        device_id=device_id,
        world=world,
        state=state,
        cell_lid_open=cell_lid_open,
        enable_tray=enable_tray,
        accepted_formats=accepted_formats,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "DSC2500AdapterError",
    "DSC2500_ACCEPTED_FORMATS",
    "DSC2500_ACCESS_FIELD",
    "DSC2500_ALL_SLOTS",
    "DSC2500_ASSET_ID",
    "DSC2500_CELL_SLOTS",
    "DSC2500_CHEM_ID",
    "DSC2500_DECLARED_ERRORS",
    "DSC2500_DEFAULT_DEVICE_ID",
    "DSC2500_LABEL",
    "DSC2500_PAN_CAPACITY_UL",
    "DSC2500_PAN_WELL_AREA_MM2",
    "DSC2500_TRAY_CAPACITY",
    "DSC2500_TRAY_SLOTS",
    "WorldDSC2500Adapter",
    "attach_dsc2500_to_world",
    "load_dsc2500_asset",
]
