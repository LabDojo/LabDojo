"""Phase 3A empty-plate logical custody adapter for Eppendorf Centrifuge 5910 Ri on ``LabWorld``.

This custody-only unified-world slice connects the Eppendorf Centrifuge 5910 Ri
(``centrifuge`` / ``centrifuge_5910ri``, ``CHEM-010``) into ``LabWorld``
strictly for empty ``microplate_96`` custody, synthetic lid state, and
counterbalance mutual-exclusion interlocks aligned with
``instrument_assets.toml`` and ``centrifuge_5910ri_catalog``:

1. ``LabWorld`` and ``WorldSlotIndex`` remain the single owner of every
   ``Carrier``, ``Plate``, and slot confirmation state. This adapter stores only
   host slot observation IDs across ``("rotor",)`` by default or
   ``("rotor", "rotor_b")`` when constructed with ``enable_secondary_slot=True``,
   and never duplicates ``Carrier`` / ``Plate`` / ``Well`` objects or builds a
   second carrier ledger.
2. Enforces the declared static preconditions from ``instrument_assets.toml``
   and ``centrifuge_5910ri_catalog`` by reusing ``SlotCapability``
   (``require_access_open=True``, ``access_field="lid_open"``,
   ``allow_while_running=False``, ``allow_unload_while_faulted=False``),
   ``check_station_load_guard``, and ``check_station_unload_guard``:
   - ``open_lid`` / ``close_lid`` are permitted in ``idle`` and ``faulted`` and
     refused while ``running`` (``DeviceBusy``).
   - ``load_plate``, ``unload_plate``, ``load_counterbalance``, and
     ``remove_counterbalance`` require ``state == "idle"`` and ``lid_open=True``
     (closed lid refuses with ``DoorClosed``; ``running`` refuses with
     ``DeviceBusy``; ``faulted`` refuses with ``DeviceFaulted``).
   - Accepts only empty ``microplate_96`` carriers (``WrongFormat`` otherwise).
3. Enforces counterbalance and secondary-slot (``rotor_b``) mutual exclusion in
   explicit dual-slot mode: loading a plate into ``rotor_b`` while
   ``counterbalance_loaded=True`` refuses with ``PositionOccupied``, and calling
   ``load_counterbalance`` while ``rotor_b`` is occupied (or pending
   confirmation) refuses with ``PositionOccupied`` (or ``CommandRejected``),
   with zero state or clock side effects.
4. Projects public occupancy strictly from ``LabWorld``'s confirmed custody
   state (``world.occupant`` / ``world.slot_status``): pending-confirmation
   slots from manual observation hooks or failed host compensation remain
   exclusive, are never displayed as confirmed occupied before
   ``LabWorld.confirm_carrier_slot``, and never leak ``hidden_meta``, leaky
   seal internals, or raw host exception details.
5. Strictly logical empty custody only: zero centrifugation/spinning, chamber
   temperature/precooling, motion trajectories, parameter setters, samples,
   real hardware, or legacy station/catalog/CLI/fingerprint mutations.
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


CENTRIFUGE_BASE_ASSET_ID: str = "centrifuge"
CENTRIFUGE_DUAL_ASSET_ID: str = "centrifuge_5910ri"
CENTRIFUGE_DEFAULT_DEVICE_ID: str = "centrifuge"
CENTRIFUGE_CHEM_ID: str = "CHEM-010"
CENTRIFUGE_LABEL: str = "Plate centrifuge"
CENTRIFUGE_DISPLAY_NAME: str = "Eppendorf Centrifuge 5910 Ri"
CENTRIFUGE_PRIMARY_SLOT_ID: str = "rotor"
CENTRIFUGE_SECONDARY_SLOT_ID: str = "rotor_b"
CENTRIFUGE_SINGLE_SLOTS: tuple[str, ...] = (CENTRIFUGE_PRIMARY_SLOT_ID,)
CENTRIFUGE_DUAL_SLOTS: tuple[str, ...] = (
    CENTRIFUGE_PRIMARY_SLOT_ID,
    CENTRIFUGE_SECONDARY_SLOT_ID,
)
CENTRIFUGE_ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96",)
CENTRIFUGE_ACCESS_FIELD: str = "lid_open"

CENTRIFUGE_DECLARED_ERRORS: dict[str, str] = {
    "DoorClosed": "The centrifuge lid is closed; call open_lid before plate or counterbalance handling.",
    "PositionOccupied": "The centrifuge rotor seat is already occupied (or rotor_b holds the counterbalance).",
    "CarrierMissing": "The centrifuge rotor seat is empty or does not hold the expected microplate.",
    "PositionUnknown": "The named slot is not an active centrifuge rotor seat ('rotor', or 'rotor_b' when enabled).",
    "WrongFormat": "The carrier format is not accepted by the centrifuge rotor (accepts microplate_96).",
    "DeviceBusy": "The centrifuge is running and locks lid, plate, and counterbalance handling.",
    "DeviceFaulted": "The centrifuge is faulted and locks plate and counterbalance handling until recovered.",
    "CommandRejected": "The centrifuge custody operation is not permitted in the current world, occupancy, or confirmation state.",
}


class CentrifugeEmptyAdapterError(DeviceFault):
    """Declared 5910 Ri empty-custody refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in CENTRIFUGE_DECLARED_ERRORS:
            raise AssertionError(f"undeclared centrifuge empty adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def load_centrifuge_asset(
    *,
    enable_secondary_slot: bool = False,
    asset_id: str | None = None,
) -> dict[str, Any]:
    """Load an immutable copy of the centrifuge catalog entry.

    Uses ``instrument_assets.toml`` (``centrifuge``) for single-slot default
    custody and ``centrifuge_5910ri_catalog()`` (``centrifuge_5910ri``) when
    ``enable_secondary_slot=True``.
    """
    if not isinstance(enable_secondary_slot, bool):
        raise TypeError("enable_secondary_slot must be a bool")
    if enable_secondary_slot:
        expected_id = CENTRIFUGE_DUAL_ASSET_ID if asset_id is None else _check_nonempty_str(asset_id, name="asset_id")
        if expected_id != CENTRIFUGE_DUAL_ASSET_ID:
            raise ValueError(
                f"Dual-slot centrifuge catalog requires asset_id={CENTRIFUGE_DUAL_ASSET_ID!r}, got {expected_id!r}"
            )
        from labdojo.simulator.pellet_devices import centrifuge_5910ri_catalog

        asset = deepcopy(centrifuge_5910ri_catalog())
        expected_ports = CENTRIFUGE_DUAL_SLOTS
    else:
        key = CENTRIFUGE_BASE_ASSET_ID if asset_id is None else _check_nonempty_str(asset_id, name="asset_id")
        with (ROOT / "instrument_assets.toml").open("rb") as fh:
            catalog = tomllib.load(fh)
        instruments = catalog.get("instruments", {})
        if key not in instruments:
            raise ValueError(f"Unknown instrument asset {key!r}")
        asset = deepcopy(instruments[key])
        expected_ports = CENTRIFUGE_SINGLE_SLOTS

    ports = asset.get("ports", {})
    if not isinstance(ports, Mapping):
        raise ValueError("Centrifuge asset must declare a 'ports' mapping")
    for port_name in expected_ports:
        port = ports.get(port_name)
        if not isinstance(port, Mapping) or port.get("capacity") != 1:
            raise ValueError(f"Centrifuge asset must declare single-capacity port {port_name!r}")
        if CENTRIFUGE_ACCEPTED_FORMATS[0] not in tuple(port.get("accepts", ())):
            raise ValueError(
                f"Centrifuge asset port {port_name!r} must declare {CENTRIFUGE_ACCEPTED_FORMATS[0]!r}"
            )
    commands = asset.get("commands", {})
    for cmd_name in (
        "open_lid",
        "close_lid",
        "load_counterbalance",
        "remove_counterbalance",
        "load_plate",
        "unload_plate",
    ):
        if not isinstance(commands, Mapping) or cmd_name not in commands:
            raise ValueError(f"Centrifuge asset must declare static command {cmd_name!r}")
    return asset


class WorldCentrifugeEmptyAdapter:
    """Unified ``LabWorld`` empty-plate logical custody adapter for Eppendorf Centrifuge 5910 Ri.

    Implements ``DualView``, ``CarrierHost``, and ``CarrierSlotGuard`` (the
    ``WorldDevice`` contract) across ``("rotor",)`` by default and across
    ``("rotor", "rotor_b")`` when ``enable_secondary_slot=True``.
    """

    KEY = CENTRIFUGE_BASE_ASSET_ID
    PRIMARY_SLOT_ID = CENTRIFUGE_PRIMARY_SLOT_ID
    SECONDARY_SLOT_ID = CENTRIFUGE_SECONDARY_SLOT_ID
    SINGLE_SLOTS = CENTRIFUGE_SINGLE_SLOTS
    DUAL_SLOTS = CENTRIFUGE_DUAL_SLOTS

    def __init__(
        self,
        device_id: str = CENTRIFUGE_DEFAULT_DEVICE_ID,
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str | None = None,
        enable_secondary_slot: bool = False,
        state: DeviceState = "idle",
        lid_open: bool = False,
        counterbalance_loaded: bool | None = None,
        accepted_formats: Sequence[str] | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        if not isinstance(enable_secondary_slot, bool):
            raise TypeError("enable_secondary_slot must be a bool")
        default_asset_id = CENTRIFUGE_DUAL_ASSET_ID if enable_secondary_slot else CENTRIFUGE_BASE_ASSET_ID
        self._asset_id = default_asset_id if asset_id is None else _check_nonempty_str(asset_id, name="asset_id")
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        if not isinstance(lid_open, bool):
            raise TypeError("lid_open must be a bool")
        if counterbalance_loaded is not None and not isinstance(counterbalance_loaded, bool):
            raise TypeError("counterbalance_loaded must be a bool or None")

        resolved_asset = (
            deepcopy(dict(asset))
            if asset is not None
            else load_centrifuge_asset(enable_secondary_slot=enable_secondary_slot, asset_id=self._asset_id)
        )
        expected_slots = CENTRIFUGE_DUAL_SLOTS if enable_secondary_slot else CENTRIFUGE_SINGLE_SLOTS
        ports = resolved_asset.get("ports")
        if not isinstance(ports, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare a 'ports' mapping")

        port_declared_formats: dict[str, tuple[str, ...]] = {}
        for slot_id in expected_slots:
            port = ports.get(slot_id)
            if not isinstance(port, Mapping):
                raise ValueError(f"Asset {self._asset_id!r} must declare port {slot_id!r}")
            capacity = port.get("capacity")
            if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity != 1:
                raise ValueError(f"Asset {self._asset_id!r} port {slot_id!r} capacity must be 1, got {capacity!r}")
            raw_accepts = port.get("accepts")
            if isinstance(raw_accepts, (str, bytes)) or not isinstance(raw_accepts, Sequence) or not raw_accepts:
                raise ValueError(
                    f"Asset {self._asset_id!r} port {slot_id!r} must declare a non-empty 'accepts' sequence"
                )
            port_declared_formats[slot_id] = tuple(
                dict.fromkeys(_check_nonempty_str(fmt, name="asset port accepted format") for fmt in raw_accepts)
            )

        commands = resolved_asset.get("commands")
        if not isinstance(commands, Mapping):
            raise ValueError(f"Asset {self._asset_id!r} must declare static command preconditions")
        for required_cmd in (
            "open_lid",
            "close_lid",
            "load_counterbalance",
            "remove_counterbalance",
            "load_plate",
            "unload_plate",
        ):
            if not isinstance(commands.get(required_cmd), Mapping):
                raise ValueError(f"Asset {self._asset_id!r} must declare static command {required_cmd!r}")

        load_states = tuple(commands["load_plate"].get("states", ()))
        unload_states = tuple(commands["unload_plate"].get("states", ()))
        open_lid_states = tuple(commands["open_lid"].get("states", ()))
        close_lid_states = tuple(commands["close_lid"].get("states", ()))
        cb_load_states = tuple(commands["load_counterbalance"].get("states", ()))
        cb_remove_states = tuple(commands["remove_counterbalance"].get("states", ()))

        if "idle" not in load_states or "running" in load_states or "faulted" in load_states:
            raise ValueError(
                f"Asset {self._asset_id!r} load_plate static precondition must allow idle only, got {load_states!r}"
            )
        if "idle" not in unload_states or "running" in unload_states:
            raise ValueError(
                f"Asset {self._asset_id!r} unload_plate static precondition must allow idle and lock running, "
                f"got {unload_states!r}"
            )
        if "idle" not in open_lid_states or "running" in open_lid_states:
            raise ValueError(f"Asset {self._asset_id!r} open_lid must allow idle and lock running")
        if "idle" not in close_lid_states or "running" in close_lid_states:
            raise ValueError(f"Asset {self._asset_id!r} close_lid must allow idle and lock running")
        if "idle" not in cb_load_states or "running" in cb_load_states or "faulted" in cb_load_states:
            raise ValueError(f"Asset {self._asset_id!r} load_counterbalance must allow idle only")
        if "idle" not in cb_remove_states or "running" in cb_remove_states or "faulted" in cb_remove_states:
            raise ValueError(f"Asset {self._asset_id!r} remove_counterbalance must allow idle only")

        allow_unload_while_faulted = "faulted" in unload_states
        self._allow_lid_while_faulted: bool = ("faulted" in open_lid_states) and ("faulted" in close_lid_states)

        raw_formats = CENTRIFUGE_ACCEPTED_FORMATS if accepted_formats is None else tuple(accepted_formats)
        if not raw_formats or isinstance(accepted_formats, (str, bytes)):
            raise ValueError("accepted_formats must be a non-empty sequence of registered carrier format names")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        unknown_formats = [fmt for fmt in normalized_formats if fmt not in CARRIER_FORMATS]
        if unknown_formats:
            raise ValueError(f"Unregistered carrier format(s) for {self._device_id}: {', '.join(unknown_formats)}")
        unsupported_formats = [fmt for fmt in normalized_formats if fmt not in CENTRIFUGE_ACCEPTED_FORMATS]
        if unsupported_formats:
            raise ValueError(
                f"Phase 3A centrifuge empty-custody slice accepts only {CENTRIFUGE_ACCEPTED_FORMATS}, "
                f"got {', '.join(unsupported_formats)}"
            )
        for slot_id in expected_slots:
            undeclared = [fmt for fmt in normalized_formats if fmt not in port_declared_formats[slot_id]]
            if undeclared:
                raise ValueError(
                    f"Asset {self._asset_id!r} port {slot_id!r} does not declare requested format(s): "
                    f"{', '.join(undeclared)}"
                )

        default_cb = resolved_asset.get("parameters", {}).get("counterbalance_loaded", True)
        if not isinstance(default_cb, bool):
            raise ValueError("Asset parameters.counterbalance_loaded must be a bool")

        view_meta = resolved_asset.get("view", {})
        self._catalog_id: str = str(view_meta.get("catalog_id", CENTRIFUGE_CHEM_ID))
        self._display_name: str = str(view_meta.get("display_name", CENTRIFUGE_DISPLAY_NAME))
        self._label: str = str(resolved_asset.get("label", CENTRIFUGE_LABEL))
        self._enable_secondary_slot: bool = enable_secondary_slot
        self._slot_ids: tuple[str, ...] = expected_slots
        self._accepted_formats: tuple[str, ...] = normalized_formats
        self._state: DeviceState = state
        self._lid_open: bool = lid_open
        self._counterbalance_loaded: bool = default_cb if counterbalance_loaded is None else counterbalance_loaded
        self._conditions = conditions
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )

        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=False,
                allow_unload_while_faulted=allow_unload_while_faulted,
                require_access_open=True,
                access_field=CENTRIFUGE_ACCESS_FIELD,
                description=f"Eppendorf Centrifuge 5910 Ri rotor seat {slot_id}",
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
        device_id: str = CENTRIFUGE_DEFAULT_DEVICE_ID,
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        **kwargs: Any,
    ) -> "WorldCentrifugeEmptyAdapter":
        """Create a ``WorldCentrifugeEmptyAdapter``, register and bind it on ``world``, and return it."""
        return cls(device_id, world=world, conditions=conditions, **kwargs)

    def attach(self, world: LabWorld) -> tuple[SlotKey, ...]:
        """Register this adapter on ``world`` (or bind idempotently if already registered there)."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"Centrifuge adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldCentrifugeEmptyAdapter instance per LabWorld",
            )
        if world.has_device(self._device_id):
            if world.get_device(self._device_id) is not self:
                raise CentrifugeEmptyAdapterError(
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
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"Centrifuge adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        return self.attach(world)

    def _require_world(self) -> LabWorld:
        if not self.attached or self._world is None:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"Centrifuge adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before world-managed plate custody operations",
            )
        return self._world

    # ------------------------------------------------------------------ public properties & controls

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
    def lid_open(self) -> bool:
        return self._lid_open

    @property
    def counterbalance_loaded(self) -> bool:
        return self._counterbalance_loaded

    @property
    def dual_slot_enabled(self) -> bool:
        return self._enable_secondary_slot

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
        """Observable host rotor occupancies for ``LabWorld`` confirmation reconciliation.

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
        """Update synthetic device lifecycle state (``idle``, ``running``, or ``faulted``)."""
        if not is_valid_device_state(state):
            raise ValueError(f"state must be one of {DEVICE_STATES}, got {state!r}")
        self._state = state

    def open_lid(self) -> dict[str, bool]:
        """Open the synthetic centrifuge lid (allowed in ``idle`` or ``faulted``, refused while ``running``)."""
        if self._state == "running":
            raise CentrifugeEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot open the lid",
                "wait for the active run to finish before opening the lid",
            )
        if self._state == "faulted" and not self._allow_lid_while_faulted:
            raise CentrifugeEmptyAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted and cannot open the lid",
                "recover the centrifuge before opening the lid",
            )
        self._lid_open = True
        return {"lid_open": True}

    def close_lid(self) -> dict[str, bool]:
        """Close the synthetic centrifuge lid (allowed in ``idle`` or ``faulted``, refused while ``running``)."""
        if self._state == "running":
            raise CentrifugeEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot close the lid",
                "wait for the active run to finish before closing the lid",
            )
        if self._state == "faulted" and not self._allow_lid_while_faulted:
            raise CentrifugeEmptyAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted and cannot close the lid",
                "recover the centrifuge before closing the lid",
            )
        self._lid_open = False
        return {"lid_open": False}

    def _check_counterbalance_preconditions(self, op: str) -> None:
        if self._state == "running":
            raise CentrifugeEmptyAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running and cannot {op}",
                "wait for the active run to finish before changing the counterbalance",
            )
        if self._state == "faulted":
            raise CentrifugeEmptyAdapterError(
                "DeviceFaulted",
                f"{self._device_id} is faulted and cannot {op}",
                "recover the centrifuge before changing the counterbalance",
            )
        if not self._lid_open:
            raise CentrifugeEmptyAdapterError(
                "DoorClosed",
                f"{self._device_id} lid is closed; open the lid before {op}",
                "call open_lid before changing the counterbalance",
            )

    def load_counterbalance(self) -> dict[str, bool]:
        """Seat the synthetic counterbalance (requires ``idle``, open lid, and free/confirmed ``rotor_b``)."""
        self._check_counterbalance_preconditions("load_counterbalance")
        if self._enable_secondary_slot:
            world = self.attached_world
            sec_pending = (
                CENTRIFUGE_SECONDARY_SLOT_ID in self._unconfirmed_slots
                or (
                    world is not None
                    and world.slot_status((self._device_id, CENTRIFUGE_SECONDARY_SLOT_ID)).uncertain_carrier
                    is not None
                )
            )
            if sec_pending:
                raise CentrifugeEmptyAdapterError(
                    "CommandRejected",
                    f"{self._device_id}.{CENTRIFUGE_SECONDARY_SLOT_ID} is pending confirmation; "
                    "cannot load counterbalance until confirmed",
                    "confirm rotor_b with LabWorld.confirm_carrier_slot before loading a counterbalance",
                )
            sec_occupant = self.carrier_at(CENTRIFUGE_SECONDARY_SLOT_ID)
            if sec_occupant is None:
                sec_occupant = self._positions.get(CENTRIFUGE_SECONDARY_SLOT_ID)
            if sec_occupant is not None:
                raise CentrifugeEmptyAdapterError(
                    "PositionOccupied",
                    f"Cannot load a counterbalance while plate {sec_occupant} is seated in "
                    f"{self._device_id}.{CENTRIFUGE_SECONDARY_SLOT_ID}",
                    "unload rotor_b before calling load_counterbalance",
                )
        self._counterbalance_loaded = True
        return {"counterbalance_loaded": True}

    def remove_counterbalance(self) -> dict[str, bool]:
        """Remove the synthetic counterbalance (requires ``idle`` and open lid)."""
        self._check_counterbalance_preconditions("remove_counterbalance")
        self._counterbalance_loaded = False
        return {"counterbalance_loaded": False}

    # ------------------------------------------------------------------ manual observation hooks

    def arm_unconfirmed_placement(self, slot_id: str = CENTRIFUGE_PRIMARY_SLOT_ID) -> None:
        """Require manual inspection on the next placement into ``slot_id``."""
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(
        self,
        slot_id: str = CENTRIFUGE_PRIMARY_SLOT_ID,
        *,
        present: bool = True,
    ) -> str | None:
        """Restore physical rotor seat observation after manual inspection of a pending slot."""
        self._require_slot_capability(slot_id)
        if not isinstance(present, bool):
            raise TypeError("present must be a bool")
        world = self.attached_world
        if world is None:
            pending = slot_id in self._unconfirmed_slots
        else:
            pending = world.slot_status((self._device_id, slot_id)).uncertain_carrier is not None
        if not pending:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} is not awaiting confirmation",
                "inspect pending_confirmation_slots and select a rotor seat awaiting confirmation",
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

    def carrier_at(self, position: str = CENTRIFUGE_PRIMARY_SLOT_ID) -> str | None:
        """Return confirmed ``carrier_id`` at ``position``, or ``None`` if empty or unconfirmed."""
        self._require_slot_capability(position)
        world = self.attached_world
        if world is not None:
            return world.occupant((self._device_id, position))
        if position in self._unconfirmed_slots:
            return None
        return self._positions[position]

    def confirmed_positions(self) -> dict[str, str | None]:
        """Return world-confirmed occupancies across active rotor seats."""
        return {slot_id: self.carrier_at(slot_id) for slot_id in self._slot_ids}

    def occupied_positions(self) -> dict[str, str]:
        """Return only world-confirmed occupied rotor seats as ``{slot_id: carrier_id}``."""
        out: dict[str, str] = {}
        for slot_id in self._slot_ids:
            cid = self.carrier_at(slot_id)
            if cid is not None:
                out[slot_id] = cid
        return out

    def pending_confirmation_slots(self) -> list[str]:
        """Return rotor seats awaiting confirmation in ``LabWorld`` or host manual observation."""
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

    def public_plate_at(self, position: str = CENTRIFUGE_PRIMARY_SLOT_ID) -> dict[str, Any] | None:
        """Return strictly public carrier metadata for the world-confirmed plate at ``position``."""
        cid = self.carrier_at(position)
        if cid is None:
            return None
        world = self.attached_world
        if world is not None:
            return {"slot_id": position, **world.get_carrier(cid).inspect()}
        return {"slot_id": position, "id": cid, "location": (self._device_id, position)}

    def public_plates(self) -> list[dict[str, Any]]:
        """Project strictly public metadata for all world-confirmed rotor plate occupants."""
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
        """Create and register an empty ``microplate_96`` carrier in the attached ``LabWorld``."""
        world = self._require_world()
        if not isinstance(initialize_empty_wells, bool):
            raise TypeError("initialize_empty_wells must be a bool")
        wells = {"A1": Well(0.0, 0.0)} if initialize_empty_wells else {}
        carrier = Carrier.from_format(
            plate_id,
            CENTRIFUGE_ACCEPTED_FORMATS[0],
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
        position: str = CENTRIFUGE_PRIMARY_SLOT_ID,
        *,
        transfer_id: str | None = None,
        expected_source: SlotKey | None = None,
    ) -> TransferReceipt:
        """Move a world-registered empty microplate into ``(device_id, position)`` via ``LabWorld``.

        Refuses loading a plate that already occupies another seat on the same
        centrifuge so a single plate cannot double-occupy ``rotor`` and ``rotor_b``.
        """
        world = self._require_world()
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        target_key: SlotKey = (self._device_id, position)
        if world.has_carrier(cid) and position in self._capabilities:
            cur_loc = world.carrier_location(cid)
            if cur_loc[0] == self._device_id and cur_loc[1] in self._capabilities and cur_loc[1] != position:
                raise CentrifugeEmptyAdapterError(
                    "CommandRejected",
                    f"Plate {cid!r} is already seated at {self._device_id}.{cur_loc[1]} "
                    f"and cannot also occupy {self._device_id}.{position}",
                    f"unload {self._device_id}.{cur_loc[1]} before loading {self._device_id}.{position}",
                )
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
        position: str = CENTRIFUGE_PRIMARY_SLOT_ID,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Move the confirmed plate seated at ``(device_id, position)`` back to ``target`` via ``LabWorld``."""
        world = self._require_world()
        source_key: SlotKey = (self._device_id, position)
        carrier = world.carrier_at(source_key)
        if carrier is None:
            if world.slot_status(source_key).uncertain_carrier is not None:
                raise CentrifugeEmptyAdapterError(
                    "CommandRejected",
                    f"Carrier location at {self._device_id}.{position} is pending confirmation",
                    "confirm the carrier slot with LabWorld.confirm_carrier_slot before unloading",
                )
            raise CentrifugeEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied centrifuge rotor seat",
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
            hint = "'rotor' or 'rotor_b'" if self._enable_secondary_slot else "'rotor'"
            raise CentrifugeEmptyAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no rotor seat {slot_id!r}",
                f"use {hint}",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        return {"state": self._state, CENTRIFUGE_ACCESS_FIELD: self._lid_open}

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public load guard reusing ``check_station_load_guard`` and counterbalance interlock."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_load requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the rotor seat before loading another plate",
            )
        if self._positions[slot_id] is not None:
            raise CentrifugeEmptyAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds plate {self._positions[slot_id]}",
                "unload the current plate before loading another",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)
        if slot_id == CENTRIFUGE_SECONDARY_SLOT_ID and self._counterbalance_loaded:
            raise CentrifugeEmptyAdapterError(
                "PositionOccupied",
                f"Cannot load a plate into {self._device_id}.{slot_id} while a counterbalance is loaded",
                "call remove_counterbalance before loading rotor_b",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        """Side-effect-free public unload guard reusing ``check_station_unload_guard``."""
        cap = self._require_slot_capability(slot_id)
        if not isinstance(carrier, CarrierDescriptor):
            raise TypeError("check_unload requires a public CarrierDescriptor")
        if slot_id in self._unconfirmed_slots:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{slot_id} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the rotor seat before unloading",
            )
        occupant = self._positions[slot_id]
        if occupant is None:
            raise CentrifugeEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied centrifuge rotor seat",
            )
        if occupant != carrier.carrier_id:
            raise CentrifugeEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier | str) -> str:
        """Seat a plate ID into ``position``, preventing duplicate occupancy across rotor seats."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        elif isinstance(carrier, str):
            _check_nonempty_str(carrier, name="carrier_id")
            raise CentrifugeEmptyAdapterError(
                "WrongFormat",
                f"{self._device_id}.{position} requires a typed CarrierDescriptor or Carrier to verify format",
                f"pass a CarrierDescriptor or Carrier with format {', '.join(self._accepted_formats)}",
            )
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        for other_slot, seated_id in self._positions.items():
            if other_slot != position and seated_id == descriptor.carrier_id:
                raise CentrifugeEmptyAdapterError(
                    "CommandRejected",
                    f"Plate {descriptor.carrier_id!r} already occupies {self._device_id}.{other_slot} "
                    f"and cannot simultaneously occupy {self._device_id}.{position}",
                    f"remove {descriptor.carrier_id!r} from {self._device_id}.{other_slot} first",
                )
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} requires manual confirmation",
                "inspect the rotor seat, restore observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the confirmed plate ID seated at ``position``."""
        self._require_slot_capability(position)
        if position in self._unconfirmed_slots:
            raise CentrifugeEmptyAdapterError(
                "CommandRejected",
                f"{self._device_id}.{position} has an unconfirmed placement awaiting manual inspection",
                "inspect and confirm the rotor seat before removing",
            )
        occupant = self._positions[position]
        if occupant is None:
            raise CentrifugeEmptyAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied centrifuge rotor seat",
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

        Never displays pending-confirmation seats as confirmed occupied, never
        fabricates spin/temperature/trajectory readouts, and never leaks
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
            CENTRIFUGE_ACCESS_FIELD: self._lid_open,
            "counterbalance_loaded": self._counterbalance_loaded,
            "attached": is_attached,
            "world_id": self._world.world_id if is_attached and self._world is not None else None,
            "slot_count": len(self._slot_ids),
            "slot_names": list(self._slot_ids),
            "accepted_formats": list(self._accepted_formats),
            "plate_id": confirmed[CENTRIFUGE_PRIMARY_SLOT_ID],
            "confirmed_positions": confirmed,
            "occupied_positions": occupied,
            "pending_confirmation_slots": self.pending_confirmation_slots(),
            "public_meta": deepcopy(self._public_meta),
        }
        if self._enable_secondary_slot:
            view["secondary_plate_id"] = confirmed[CENTRIFUGE_SECONDARY_SLOT_ID]
        return _copy_plain_public_value(view, path=f"centrifuge.{self._device_id}.inspect")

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


def attach_centrifuge_empty_to_world(
    world: LabWorld,
    *,
    device_id: str = CENTRIFUGE_DEFAULT_DEVICE_ID,
    asset: Mapping[str, Any] | None = None,
    asset_id: str | None = None,
    enable_secondary_slot: bool = False,
    state: DeviceState = "idle",
    lid_open: bool = False,
    counterbalance_loaded: bool | None = None,
    accepted_formats: Sequence[str] | None = None,
    conditions: Conditions | Callable[..., Conditions] | None = None,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> WorldCentrifugeEmptyAdapter:
    """Create and attach a ``WorldCentrifugeEmptyAdapter`` to ``world`` in one step."""
    return WorldCentrifugeEmptyAdapter(
        device_id=device_id,
        world=world,
        asset=asset,
        asset_id=asset_id,
        enable_secondary_slot=enable_secondary_slot,
        state=state,
        lid_open=lid_open,
        counterbalance_loaded=counterbalance_loaded,
        accepted_formats=accepted_formats,
        conditions=conditions,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


__all__ = [
    "CENTRIFUGE_ACCEPTED_FORMATS",
    "CENTRIFUGE_ACCESS_FIELD",
    "CENTRIFUGE_BASE_ASSET_ID",
    "CENTRIFUGE_CHEM_ID",
    "CENTRIFUGE_DECLARED_ERRORS",
    "CENTRIFUGE_DEFAULT_DEVICE_ID",
    "CENTRIFUGE_DISPLAY_NAME",
    "CENTRIFUGE_DUAL_ASSET_ID",
    "CENTRIFUGE_DUAL_SLOTS",
    "CENTRIFUGE_LABEL",
    "CENTRIFUGE_PRIMARY_SLOT_ID",
    "CENTRIFUGE_SECONDARY_SLOT_ID",
    "CENTRIFUGE_SINGLE_SLOTS",
    "CentrifugeEmptyAdapterError",
    "WorldCentrifugeEmptyAdapter",
    "attach_centrifuge_empty_to_world",
    "load_centrifuge_asset",
]
