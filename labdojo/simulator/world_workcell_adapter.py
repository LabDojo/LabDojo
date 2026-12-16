"""Phase 3A unified ``LabWorld`` adapter for multi-plate Workcell ownership.

Maps legacy ``Workcell`` primary ``plate``, ``extra_plates``, and starting port
input semantics into a single ``LabWorld`` instance under an explicitly enabled
synthetic layout, ensuring:

1. **Single ownership across IDs, ``Plate`` objects, slots, and clock.**
   Every plate (primary and every extra plate) is registered as exactly one
   ``Carrier`` in one ``LabWorld`` owning one ``Plate`` object, one slot in
   ``WorldSlotIndex``, and one shared ``UnifiedLabClock`` (``world.clock``).
   No parallel legacy ``Workcell`` or second clock is ever instantiated or
   retained.
2. **Reuse of existing unified-world facilities.**
   Reuses ``LabWorld`` carrier registration, ``WorldSlotIndex`` transport,
   ``LabWorld.transfer_liquid`` / ``LabWorld.transaction`` inert liquid
   transactions, and ``WorldAbsorbanceReaderAdapter`` for reader tray
   interlocks, dynamic live-plate binding, and deadline-scheduled reads.
3. **Strict inert synthetic input boundary.**
   Accepts only verified empty ``microplate_96`` plates, pure water, or inert
   dye (zero biological components, surface components, optical components,
   stocks, assays, beads, real motion trajectories, or non-reader devices).
   Requires explicit opt-in via ``enable_multiplate=True`` or
   ``layout["unified_multiplate"] = True`` and rejects ``extra_plates`` under
   ``clock = "discrete"`` just like legacy ``Workcell``.
4. **Frozen legacy files stay untouched.**
   Does not modify ``run_workcell.py``, production layouts, CLI/MCP, scoring,
   or fingerprints.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from math import isfinite
from types import MappingProxyType
from typing import Any, Literal

from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state as ss
from labdojo.simulator.absorbance_reader import Plate
from labdojo.simulator.lab_world import (
    LabWorld,
    _check_nonempty_str,
    _copy_plain_public_value,
)
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier, Well
from labdojo.simulator.station_protocol import DeviceFault
from labdojo.simulator.unified_lab_clock import UnifiedLabClock
from labdojo.simulator.world_deadlines import AdvanceReport
from labdojo.simulator.world_reader_adapter import (
    READER_ASSET_ID,
    READER_SLOT_ID,
    WorldAbsorbanceReaderAdapter,
)
from labdojo.simulator.world_slots import SlotError, SlotKey, TransferReceipt
from labdojo.simulator.world_transactions import TransactionReceipt
from labdojo.simulator.world_workcell_station_adapters import (
    PHASE3A_WORKCELL_DEVICE_IDS,
    WORKCELL_STATION_SPECS,
    WorldWorkcellStationAdapter,
    build_phase3a_station_adapter,
    verify_profile_two_layer_equivalence,
)


WORKCELL_SLOT_NAMESPACE: str = "workcell"
WORKCELL_ACCEPTED_FORMATS: tuple[str, ...] = ("microplate_96",)
WORKCELL_CONSUMABLE_FIELDS: tuple[str, ...] = (
    "format",
    "well_area_mm2",
    "well_capacity_ul",
    "plate_type",
)
WORKCELL_ALLOWED_WELL_KEYS: frozenset[str] = frozenset(
    {
        "volume_ul",
        "dye_nmol",
        "droplet_ul",
        "inhomogeneity",
        "temperature_c",
        "components",
        "surface_components",
    }
)
WORKCELL_ALLOWED_PLATE_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "format",
        "well_area_mm2",
        "well_capacity_ul",
        "extinction_per_mM_cm",
        "seal",
        "plate_type",
        "label",
        "public_meta",
        "hidden_meta",
        "optical_components",
        "dye_spectrum",
        "fluorescence",
    }
)
WORKCELL_ALLOWED_READER_OPTIC_KEYS: frozenset[str] = frozenset(
    {
        "fault_on_read",
        "gain",
        "well_offsets_od",
        "stray_light",
        "plate_lot_od",
        "plate_lot_rfu",
        "timed",
        "fixed_focus",
    }
)
WORKCELL_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The target workcell port already holds a plate.",
    "CarrierMissing": "The named plate is not registered in this unified workcell.",
    "PositionUnknown": "The named port is not declared in this synthetic workcell layout.",
    "WrongFormat": "Only inert microplate_96 carriers are accepted by this Phase 3A multi-plate slice.",
    "DoorClosed": "The reader tray is closed; call open_reader_tray before moving a plate.",
    "DeviceBusy": "The target device is busy and locks tray or plate handling.",
    "DeviceFaulted": "The target device is faulted until recovered.",
    "CommandRejected": "The workcell custody or read operation is not permitted in the current state.",
}

_MICROPLATE_96_SPEC = CARRIER_FORMATS["microplate_96"]
_MICROPLATE_96_WELLS: frozenset[str] = frozenset(_MICROPLATE_96_SPEC.well_names)


class WorkcellWorldAdapterError(DeviceFault):
    """Declared unified workcell multi-plate refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in WORKCELL_DECLARED_ERRORS:
            raise AssertionError(f"undeclared workcell world adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)


def _check_finite_number(value: Any, name: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"Invalid {name}: {value!r}")
    num = float(value)
    if minimum is not None and num < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {num!r}")
    if maximum is not None and num > maximum:
        raise ValueError(f"{name} must be <= {maximum}, got {num!r}")
    return num


def _validate_inert_well(
    well_name: Any,
    raw_well: Any,
    *,
    well_capacity_ul: float,
    room_temperature_c: float | None,
    allow_particulates: bool = False,
) -> Well:
    if not isinstance(well_name, str) or well_name not in _MICROPLATE_96_WELLS:
        raise ValueError(f"Invalid 96-well position: {well_name!r}")
    if not isinstance(raw_well, Mapping):
        raise ValueError(f"Well {well_name!r} specification must be a mapping")
    unknown_keys = sorted(set(raw_well.keys()) - WORKCELL_ALLOWED_WELL_KEYS)
    if unknown_keys:
        raise ValueError(f"Well {well_name!r} has unsupported field(s): {', '.join(unknown_keys)}")

    raw_components = raw_well.get("components")
    parsed_components = ss.EMPTY
    if raw_components:
        if not allow_particulates:
            raise ValueError(
                f"Well {well_name!r} contains non-inert components; only empty wells, pure water, and inert dye are allowed"
            )
        if not isinstance(raw_components, Mapping):
            raise ValueError(f"Well {well_name!r} components must be a mapping")
        built: dict[str, ss.ComponentState] = {}
        for cname, cspec in raw_components.items():
            if isinstance(cspec, ss.ComponentState):
                built[str(cname)] = cspec
            elif isinstance(cspec, Mapping):
                amt = _check_finite_number(cspec.get("amount", 0.0), f"{well_name}.components.{cname}.amount", minimum=0.0)
                kwargs: dict[str, Any] = {}
                if "profile" in cspec and cspec["profile"] is not None:
                    kwargs["profile"] = tuple(float(x) for x in cspec["profile"])
                elif "suspended" in cspec and cspec["suspended"] is not None:
                    kwargs["suspended"] = float(cspec["suspended"])
                for k, v in (cspec.get("properties") or {}).items():
                    kwargs[str(k)] = v
                built[str(cname)] = ss.state(str(cname), amt, **kwargs)
            else:
                amt = _check_finite_number(cspec, f"{well_name}.components.{cname}", minimum=0.0)
                built[str(cname)] = ss.state(str(cname), amt)
        parsed_components = ss.components(built)
    surface_components = raw_well.get("surface_components")
    if surface_components:
        raise ValueError(
            f"Well {well_name!r} contains surface_components; only empty wells, pure water, and inert dye are allowed"
        )

    volume_ul = _check_finite_number(raw_well.get("volume_ul", 0.0), f"{well_name}.volume_ul", minimum=0.0)
    if volume_ul > well_capacity_ul + 1e-12:
        raise ValueError(f"{well_name}.volume_ul ({volume_ul}) exceeds well_capacity_ul ({well_capacity_ul})")
    dye_nmol = _check_finite_number(raw_well.get("dye_nmol", 0.0), f"{well_name}.dye_nmol", minimum=0.0)
    if volume_ul == 0.0 and dye_nmol > 0.0:
        raise ValueError(f"{well_name}.dye_nmol cannot be positive when volume_ul is 0")
    droplet_ul = _check_finite_number(raw_well.get("droplet_ul", 0.0), f"{well_name}.droplet_ul", minimum=0.0)
    if droplet_ul > volume_ul + 1e-12:
        raise ValueError(f"{well_name}.droplet_ul ({droplet_ul}) exceeds volume_ul ({volume_ul})")
    inhomogeneity = _check_finite_number(
        raw_well.get("inhomogeneity", 0.0),
        f"{well_name}.inhomogeneity",
        minimum=0.0,
        maximum=1.0,
    )
    raw_temp = raw_well.get("temperature_c")
    temperature_c: float | None
    if raw_temp is None:
        temperature_c = room_temperature_c if (room_temperature_c is not None and volume_ul > 0.0) else None
    else:
        temperature_c = _check_finite_number(raw_temp, f"{well_name}.temperature_c", minimum=-80.0, maximum=150.0)

    return Well(
        volume_ul=volume_ul,
        dye_nmol=dye_nmol,
        droplet_ul=droplet_ul,
        inhomogeneity=inhomogeneity,
        temperature_c=temperature_c,
        components=parsed_components,
    )


def _build_inert_plate_carrier(
    plate_spec: Mapping[str, Any],
    initial_wells: Mapping[str, Any] | None,
    *,
    room_temperature_c: float | None,
    allow_particulates: bool = False,
) -> tuple[Carrier, float, float]:
    if not isinstance(plate_spec, Mapping):
        raise ValueError("plate specification must be a mapping")
    unknown_keys = sorted(set(plate_spec.keys()) - WORKCELL_ALLOWED_PLATE_KEYS)
    if unknown_keys:
        raise ValueError(f"plate specification has unsupported field(s): {', '.join(unknown_keys)}")

    pid = _check_nonempty_str(plate_spec.get("id"), name="plate.id")
    fmt = plate_spec.get("format", WORKCELL_ACCEPTED_FORMATS[0])
    if fmt not in WORKCELL_ACCEPTED_FORMATS:
        raise ValueError(
            f"Plate {pid!r} format must be one of {WORKCELL_ACCEPTED_FORMATS}, got {fmt!r}"
        )
    if plate_spec.get("optical_components"):
        raise ValueError(f"Plate {pid!r} must not declare optical_components in this inert multi-plate slice")
    if plate_spec.get("dye_spectrum"):
        raise ValueError(f"Plate {pid!r} must use explicit inert extinction_per_mM_cm instead of dye_spectrum")
    if plate_spec.get("fluorescence"):
        raise ValueError(f"Plate {pid!r} fluorescence optics are out of scope for this inert absorbance slice")

    raw_cap = plate_spec.get("well_capacity_ul")
    well_capacity_ul = (
        float(_MICROPLATE_96_SPEC.well_capacity_ul)
        if raw_cap is None
        else _check_finite_number(raw_cap, f"{pid}.well_capacity_ul", minimum=1e-9)
    )
    raw_area = plate_spec.get("well_area_mm2")
    well_area_mm2 = (
        float(_MICROPLATE_96_SPEC.well_area_mm2)
        if raw_area is None
        else _check_finite_number(raw_area, f"{pid}.well_area_mm2", minimum=1e-9)
    )

    raw_ext = plate_spec.get("extinction_per_mM_cm", {})
    if not isinstance(raw_ext, Mapping):
        raise ValueError(f"{pid}.extinction_per_mM_cm must be a mapping")
    extinction: dict[str, float] = {
        _check_nonempty_str(str(wl), name=f"{pid}.wavelength"): _check_finite_number(
            val, f"{pid}.extinction_per_mM_cm[{wl!r}]", minimum=0.0
        )
        for wl, val in raw_ext.items()
    }

    wells: dict[str, Well] = {}
    if initial_wells is not None:
        if not isinstance(initial_wells, Mapping):
            raise ValueError(f"{pid}.initial_wells must be a mapping")
        for well_name, raw_well in initial_wells.items():
            wells[str(well_name)] = _validate_inert_well(
                well_name,
                raw_well,
                well_capacity_ul=well_capacity_ul,
                room_temperature_c=room_temperature_c,
                allow_particulates=allow_particulates,
            )

    carrier = Carrier.from_format(
        pid,
        WORKCELL_ACCEPTED_FORMATS[0],
        wells=wells,
        well_area_mm2=well_area_mm2,
        well_capacity_ul=well_capacity_ul,
        extinction_per_mM_cm=extinction,
        seal=plate_spec.get("seal"),
        plate_type=str(plate_spec.get("plate_type", "")),
        label=str(plate_spec.get("label", "")),
        public_meta=plate_spec.get("public_meta"),
        hidden_meta=plate_spec.get("hidden_meta"),
    )
    init_vol = sum(w.volume_ul for w in carrier.wells.values())
    init_dye = sum(w.dye_nmol for w in carrier.wells.values())
    return carrier, init_vol, init_dye


class WorldWorkcellAdapter:
    """Unified ``LabWorld`` ownership adapter for primary ``plate`` and ``extra_plates``.

    Replaces parallel multi-plate workcell ownership with a single ``LabWorld``
    owning every ``Carrier``, ``Plate``, port slot, inert liquid transaction,
    ``WorldAbsorbanceReaderAdapter``, and ``UnifiedLabClock``.
    """

    def __init__(
        self,
        layout: Mapping[str, Any],
        workflow: Mapping[str, Any],
        *,
        enable_multiplate: bool = False,
        enable_full_stations: bool = False,
        prefer_dedicated_adapters: bool = False,
        lineage: bool | Literal["internal"] = False,
    ) -> None:
        if not isinstance(enable_multiplate, bool):
            raise TypeError("enable_multiplate must be a bool")
        if not isinstance(enable_full_stations, bool):
            raise TypeError("enable_full_stations must be a bool")
        if not isinstance(prefer_dedicated_adapters, bool):
            raise TypeError("prefer_dedicated_adapters must be a bool")
        if not isinstance(layout, Mapping) or not isinstance(workflow, Mapping):
            raise TypeError("layout and workflow must be mappings")
        full_mode = enable_full_stations or (layout.get("unified_phase3a") is True)
        if not full_mode and not enable_multiplate and layout.get("unified_multiplate") is not True:
            raise ValueError(
                "WorldWorkcellAdapter requires explicit opt-in via enable_multiplate=True, "
                "enable_full_stations=True, or layout['unified_multiplate']=True"
            )
        if layout.get("schema_version", 1) != 1 or workflow.get("schema_version", 1) != 1:
            raise ValueError("Unsupported workcell or workflow schema version")

        self._layout_id = _check_nonempty_str(layout.get("id"), name="layout.id")
        self._workflow_id = _check_nonempty_str(workflow.get("id"), name="workflow.id")
        self._seed: Any = workflow.get("seed", 0)
        self._full_stations_mode: bool = full_mode

        # Reject legacy non-inert or out-of-scope workflow features when running the strict inert slice.
        if workflow.get("assay_state") is not None and not full_mode:
            raise ValueError("assay_state is out of scope for this inert multi-plate slice")
        if workflow.get("inert_bead_resuspension") and not full_mode:
            raise ValueError("inert_bead_resuspension is out of scope for this multi-plate slice")
        if workflow.get("inert_bead_rcf") and not full_mode:
            raise ValueError("inert_bead_rcf is out of scope for this multi-plate slice")
        if workflow.get("stocks") and not full_mode:
            raise ValueError("workflow stocks are out of scope; use cross-plate transfer_liquid between carriers")

        # Align clock validation boundaries directly with legacy run_workcell.Workcell.
        raw_extra_plates = workflow.get("extra_plates")
        if raw_extra_plates is not None and (
            isinstance(raw_extra_plates, (str, bytes)) or not isinstance(raw_extra_plates, Sequence)
        ):
            raise ValueError("workflow.extra_plates must be a sequence of plate mappings")
        extra_entries = list(raw_extra_plates or ())

        clock_mode = workflow.get("clock", sample_clock.CLOCK_PARAMETERS["clock.mode_default"]["value"])
        if clock_mode not in sample_clock.MODES:
            raise ValueError(f"clock must be one of {', '.join(sample_clock.MODES)}")
        if clock_mode == "discrete" and extra_entries:
            raise ValueError("extra plates need clock = 'integrated'")

        time_model = workflow.get("time_model", sample_clock.M4_PARAMETERS["clock.time_model_default"]["value"])
        if time_model not in sample_clock.MODELS or (time_model != 1 and clock_mode != "integrated"):
            raise ValueError("time_model 2 needs clock = 'integrated'")

        content_history = workflow.get(
            "content_history",
            sample_clock.CLOCK_PARAMETERS["clock.content_history_default"]["value"],
        )
        if content_history not in sample_clock.CONTENT_HISTORIES:
            raise ValueError("content_history must be 'legacy' or 'event_settled'")
        if clock_mode == "discrete" and content_history == "event_settled":
            raise ValueError("content_history 'event_settled' needs clock = 'integrated'")

        environment = workflow.get("environment")
        room_temp_c: float | None = None
        if environment is not None:
            if not isinstance(environment, Mapping):
                raise ValueError("workflow.environment must be a mapping or None")
            env_temp = _check_finite_number(environment.get("temperature_c"), "environment.temperature_c", minimum=-20.0)
            _check_finite_number(
                environment.get("relative_humidity"),
                "environment.relative_humidity",
                minimum=0.0,
                maximum=1.0,
            )
            if time_model == 2:
                room_temp_c = env_temp
        ambient = sample_clock.ambient_conditions(environment)

        # Validate synthetic devices: inert slice accepts only absorbance_reader; full Phase 3A accepts all 36 assets.
        raw_devices = layout.get("devices", {})
        if not isinstance(raw_devices, Mapping):
            raise ValueError("layout.devices must be a mapping")
        reader_configs: dict[str, dict[str, Any]] = {}
        station_configs: dict[str, dict[str, Any]] = {}
        for dev_id, dev_cfg in raw_devices.items():
            did = _check_nonempty_str(dev_id, name="device_id")
            if not isinstance(dev_cfg, Mapping):
                raise ValueError(f"Device {did!r} configuration must be a mapping")
            asset_id = _check_nonempty_str(dev_cfg.get("asset"), name=f"devices.{did}.asset")
            if asset_id == READER_ASSET_ID:
                reader_configs[did] = deepcopy(dict(dev_cfg))
            elif full_mode and asset_id in WORKCELL_STATION_SPECS:
                station_configs[did] = deepcopy(dict(dev_cfg))
            else:
                raise ValueError(
                    f"Synthetic multi-plate slice supports only {READER_ASSET_ID!r} devices, "
                    f"got {asset_id!r} for {did!r}"
                )

        # Validate layout ports and map each port 1-to-1 to a LabWorld SlotKey.
        raw_ports = layout.get("ports")
        if not isinstance(raw_ports, Mapping) or not raw_ports:
            raise ValueError("layout.ports must be a non-empty mapping")
        port_to_slot: dict[str, SlotKey] = {}
        slot_to_port: dict[SlotKey, str] = {}
        deck_slots: list[SlotKey] = []
        reader_ports: dict[str, str] = {}
        station_ports: dict[str, tuple[str, str]] = {}
        bound_device_ports: set[tuple[str, str]] = set()

        for raw_pid, raw_port in raw_ports.items():
            port_id = _check_nonempty_str(raw_pid, name="port_id")
            if not isinstance(raw_port, Mapping):
                raise ValueError(f"Port {port_id!r} specification must be a mapping")
            if "device" in raw_port:
                did = _check_nonempty_str(raw_port.get("device"), name=f"ports.{port_id}.device")
                if did in reader_configs:
                    asset_port = _check_nonempty_str(raw_port.get("asset_port", READER_SLOT_ID), name=f"ports.{port_id}.asset_port")
                    if asset_port != READER_SLOT_ID:
                        raise ValueError(f"Reader port {port_id!r} must bind asset_port={READER_SLOT_ID!r}, got {asset_port!r}")
                    binding = (did, asset_port)
                    if binding in bound_device_ports:
                        raise ValueError(f"Duplicate asset port binding: {binding}")
                    bound_device_ports.add(binding)
                    slot_key: SlotKey = (did, READER_SLOT_ID)
                    reader_ports[port_id] = did
                elif did in station_configs:
                    st_spec = WORKCELL_STATION_SPECS[station_configs[did]["asset"]]
                    default_port = next(iter(st_spec.slot_formats.keys()))
                    asset_port = _check_nonempty_str(raw_port.get("asset_port", default_port), name=f"ports.{port_id}.asset_port")
                    if asset_port not in st_spec.slot_formats:
                        raise ValueError(f"Station port {port_id!r} unknown asset_port {asset_port!r} for {did!r}")
                    binding = (did, asset_port)
                    if binding in bound_device_ports:
                        raise ValueError(f"Duplicate asset port binding: {binding}")
                    bound_device_ports.add(binding)
                    slot_key = (did, asset_port)
                    station_ports[port_id] = (did, asset_port)
                else:
                    raise ValueError(f"Port {port_id!r} references unknown reader device {did!r}")
            else:
                cap = raw_port.get("capacity", 1)
                if isinstance(cap, bool) or not isinstance(cap, int) or cap != 1:
                    raise ValueError(f"Deck port {port_id!r} capacity must be 1, got {cap!r}")
                accepts = raw_port.get("accepts", WORKCELL_ACCEPTED_FORMATS)
                if isinstance(accepts, (str, bytes)) or not isinstance(accepts, Sequence) or WORKCELL_ACCEPTED_FORMATS[0] not in accepts:
                    raise ValueError(f"Deck port {port_id!r} must accept {WORKCELL_ACCEPTED_FORMATS[0]!r}")
                slot_key = (WORKCELL_SLOT_NAMESPACE, port_id)
                deck_slots.append(slot_key)
            port_to_slot[port_id] = slot_key
            slot_to_port[slot_key] = port_id

        # Validate primary plate, extra plates, start ports, duplicate IDs, and consumable refs BEFORE world mutation.
        primary_spec = workflow.get("plate")
        primary_carrier, primary_vol, primary_dye = _build_inert_plate_carrier(
            primary_spec,
            workflow.get("initial_wells"),
            room_temperature_c=room_temp_c,
            allow_particulates=full_mode,
        )
        primary_start = _check_nonempty_str(workflow.get("start_port"), name="workflow.start_port")
        if primary_start not in port_to_slot:
            raise ValueError(f"Unknown start_port for primary plate {primary_carrier.id!r}: {primary_start!r}")
        if primary_start in reader_ports:
            raise ValueError("The initial plate position must be outside the reader")

        planned_carriers: list[tuple[Carrier, str, float, float]] = [
            (primary_carrier, primary_start, primary_vol, primary_dye)
        ]
        seen_ids: dict[str, Carrier] = {primary_carrier.id: primary_carrier}
        occupied_ports: dict[str, str] = {primary_start: primary_carrier.id}
        declared_ids: set[str] = {primary_carrier.id}
        for entry in extra_entries:
            if not isinstance(entry, Mapping):
                raise ValueError("Each extra_plates entry must be a mapping")
            entry_id = entry.get("id")
            if isinstance(entry_id, str):
                declared_ids.add(entry_id)

        for entry in extra_entries:
            data = dict(entry)
            if "start_port" not in data:
                raise ValueError(f"Extra plate {data.get('id')!r} requires start_port")
            start_port = _check_nonempty_str(data.pop("start_port"), name="extra_plate.start_port")
            initial_wells = data.pop("initial_wells", None)
            has_same_consumable = "same_consumable_as" in data
            same_consumable_ref = data.pop("same_consumable_as", None)

            carrier, vol, dye = _build_inert_plate_carrier(
                data,
                initial_wells,
                room_temperature_c=room_temp_c,
                allow_particulates=full_mode,
            )
            pid = carrier.id
            if pid in seen_ids:
                raise ValueError(f"Duplicate plate ID: {pid}")
            if start_port not in port_to_slot:
                raise ValueError(f"Unknown start port for plate {pid}: {start_port}")
            if start_port in reader_ports:
                raise ValueError(f"The initial position of plate {pid} must be outside the reader")
            if start_port in occupied_ports:
                raise ValueError(f"Port {start_port} holds plate {occupied_ports[start_port]}")
            if has_same_consumable:
                if not isinstance(same_consumable_ref, str) or same_consumable_ref not in declared_ids:
                    raise ValueError(f"extra plate {pid}: same_consumable_as names unknown plate {same_consumable_ref}")
                if same_consumable_ref not in seen_ids:
                    raise ValueError(f"extra plate {pid}: same_consumable_as must name an earlier plate")
                ref_plate = seen_ids[same_consumable_ref].plate
                for field in WORKCELL_CONSUMABLE_FIELDS:
                    if getattr(carrier.plate, field) != getattr(ref_plate, field):
                        raise ValueError(f"extra plate {pid}: differs from {same_consumable_ref} in {field}")

            seen_ids[pid] = carrier
            occupied_ports[start_port] = pid
            planned_carriers.append((carrier, start_port, vol, dye))

        # Build the SINGLE LabWorld, SINGLE UnifiedLabClock, and WorldAbsorbanceReaderAdapter(s) + Phase 3A stations.
        clock = UnifiedLabClock(
            seed=self._seed,
            model=time_model,
            seal_factors=workflow.get("seal_factors"),
            temperature_tau_s=workflow.get("plate_thermal_tau_s") if time_model == 2 else None,
            content_history=content_history,
            inert_bead_resuspension=bool(workflow.get("inert_bead_resuspension", False)) if full_mode else False,
            inert_bead_rcf=bool(workflow.get("inert_bead_rcf", False)) if full_mode else False,
        )
        world = LabWorld(
            world_id=self._workflow_id,
            slots=tuple(deck_slots),
            ambient_conditions=ambient,
            clock=clock,
            seed=self._seed,
            lineage=lineage,
            public_meta={
                "layout_id": self._layout_id,
                "workflow_id": self._workflow_id,
                "clock_mode": clock_mode,
            },
        )

        raw_reader_optics = workflow.get("reader_optics", {})
        if not isinstance(raw_reader_optics, Mapping):
            raise ValueError("workflow.reader_optics must be a mapping")
        readers: dict[str, WorldAbsorbanceReaderAdapter] = {}
        stations_map: dict[str, Any] = {}
        for did, dev_cfg in reader_configs.items():
            optics_raw = raw_reader_optics.get(did, {})
            if not isinstance(optics_raw, Mapping):
                raise ValueError(f"workflow.reader_optics[{did!r}] must be a mapping")
            bad_optics = sorted(set(optics_raw.keys()) - WORKCELL_ALLOWED_READER_OPTIC_KEYS)
            if bad_optics:
                raise ValueError(f"Reader {did!r} has unsupported optics key(s): {', '.join(bad_optics)}")
            readers[did] = WorldAbsorbanceReaderAdapter.register_in(
                world,
                did,
                parameters=dev_cfg.get("parameters"),
                seed=f"{self._seed}:{did}",
                conditions=ambient,
                **dict(optics_raw),
            )
            stations_map[did] = readers[did]
        for did, dev_cfg in station_configs.items():
            stations_map[did] = build_phase3a_station_adapter(
                dev_cfg["asset"],
                did,
                world=world,
                prefer_dedicated=prefer_dedicated_adapters,
                conditions=ambient,
            )

        # Register all validated carriers into the single LabWorld.
        initial_plate_totals: dict[str, dict[str, float]] = {}
        total_init_vol = 0.0
        total_init_dye = 0.0
        for carrier, start_port, vol, dye in planned_carriers:
            world.register_carrier(carrier, port_to_slot[start_port])
            initial_plate_totals[carrier.id] = {"volume_ul": vol, "dye_nmol": dye}
            total_init_vol += vol
            total_init_dye += dye

        self._world: LabWorld = world
        self._clock_mode: str = clock_mode
        self._time_model: int = time_model
        self._room_temperature_c: float | None = room_temp_c
        self._primary_plate_id: str = primary_carrier.id
        self._extra_plate_ids: list[str] = [c.id for c, _, _, _ in planned_carriers[1:]]
        self._port_to_slot: dict[str, SlotKey] = port_to_slot
        self._slot_to_port: dict[SlotKey, str] = slot_to_port
        self._deck_ports: tuple[str, ...] = tuple(
            p for p in port_to_slot if p not in reader_ports and p not in station_ports
        )
        self._reader_ports: dict[str, str] = reader_ports
        self._station_ports: dict[str, tuple[str, str]] = station_ports
        self._readers: dict[str, WorldAbsorbanceReaderAdapter] = readers
        self._stations: dict[str, Any] = stations_map
        self._initial_plate_totals: dict[str, dict[str, float]] = initial_plate_totals
        self._initial_volume_ul: float = total_init_vol
        self._initial_dye_nmol: float = total_init_dye

    # ------------------------------------------------------------------ single-ownership properties & views

    @property
    def world(self) -> LabWorld:
        return self._world

    @property
    def clock(self) -> UnifiedLabClock:
        """The single active ``UnifiedLabClock`` owned by ``LabWorld``."""
        return self._world.clock

    @property
    def layout_id(self) -> str:
        return self._layout_id

    @property
    def workflow_id(self) -> str:
        return self._workflow_id

    @property
    def clock_mode(self) -> str:
        return self._clock_mode

    @property
    def primary_plate_id(self) -> str:
        return self._primary_plate_id

    @property
    def extra_plate_ids(self) -> tuple[str, ...]:
        return tuple(pid for pid in self._extra_plate_ids if self._world.has_carrier(pid))

    def plate_ids(self) -> tuple[str, ...]:
        """Primary plate ID followed by extra plate IDs in declaration order."""
        return (self._primary_plate_id, *self.extra_plate_ids)

    @property
    def plate(self) -> Plate:
        """Live primary ``Plate`` object owned directly by ``LabWorld``."""
        return self._world.get_carrier(self._primary_plate_id).plate

    @property
    def extra_plates(self) -> Mapping[str, Plate]:
        """Read-only view of live extra ``Plate`` objects owned directly by ``LabWorld``."""
        return MappingProxyType({pid: self._world.get_carrier(pid).plate for pid in self.extra_plate_ids})

    def plate_by_id(self, plate_id: str) -> Plate:
        """Return the live ``Plate`` object for ``plate_id`` owned by ``LabWorld``."""
        return self.carrier_by_id(plate_id).plate

    def carrier_by_id(self, plate_id: str) -> Carrier:
        """Return the live ``Carrier`` object for ``plate_id`` owned by ``LabWorld``."""
        pid = _check_nonempty_str(plate_id, name="plate_id")
        if pid != self._primary_plate_id and pid not in self.extra_plate_ids:
            raise WorkcellWorldAdapterError(
                "CarrierMissing",
                f"Plate {pid!r} is not registered in workcell {self._workflow_id!r}",
                f"select one of {', '.join(self.plate_ids())}",
            )
        return self._world.get_carrier(pid)

    def port_names(self) -> tuple[str, ...]:
        return tuple(self._port_to_slot.keys())

    def deck_port_names(self) -> tuple[str, ...]:
        return self._deck_ports

    def reader_port_names(self) -> tuple[str, ...]:
        return tuple(self._reader_ports.keys())

    def port_slot(self, port_id: str) -> SlotKey:
        if not isinstance(port_id, str) or port_id not in self._port_to_slot:
            raise WorkcellWorldAdapterError(
                "PositionUnknown",
                f"Unknown workcell port {port_id!r}",
                f"select one of {', '.join(self._port_to_slot)}",
            )
        return self._port_to_slot[port_id]

    def port_of(self, plate_id: str) -> str | None:
        """Return the declared layout port holding ``plate_id``, or ``None`` if uncertain."""
        self.carrier_by_id(plate_id)
        loc = self._world.carrier_location(plate_id)
        if loc[0] == "uncertain":
            return None
        return self._slot_to_port.get(loc)

    def locations(self) -> dict[str, str | None]:
        """Return confirmed port locations for primary and all extra plates."""
        return {pid: self.port_of(pid) for pid in self.plate_ids()}

    @property
    def readers(self) -> Mapping[str, WorldAbsorbanceReaderAdapter]:
        return MappingProxyType(self._readers)

    @property
    def stations(self) -> Mapping[str, Any]:
        """Read-only view of all attached Phase 3A station adapters (readers and non-readers)."""
        return MappingProxyType(self._stations)

    def station(self, device_id: str) -> Any:
        did = _check_nonempty_str(device_id, name="device_id")
        if did not in self._stations:
            raise WorkcellWorldAdapterError(
                "PositionUnknown",
                f"Unknown workcell station {did!r}",
                f"select one of {', '.join(self._stations) or '(none)'}",
            )
        return self._stations[did]

    @staticmethod
    def supported_device_ids() -> tuple[str, ...]:
        """Return all 36 Phase 3A Workcell/Compound asset IDs supported in full station mode."""
        return PHASE3A_WORKCELL_DEVICE_IDS

    def reader(self, device_id: str | None = None) -> WorldAbsorbanceReaderAdapter:
        if device_id is None:
            if len(self._readers) != 1:
                raise WorkcellWorldAdapterError(
                    "CommandRejected",
                    f"Expected exactly one reader when device_id is omitted, found {len(self._readers)}",
                    "pass an explicit reader_id",
                )
            return next(iter(self._readers.values()))
        did = _check_nonempty_str(device_id, name="reader_id")
        if did not in self._readers:
            raise WorkcellWorldAdapterError(
                "PositionUnknown",
                f"Unknown reader device {did!r}",
                f"select one of {', '.join(self._readers) or '(none)'}",
            )
        return self._readers[did]

    # ------------------------------------------------------------------ unified custody, transport, reads & liquid

    def register_plate(
        self,
        plate_spec: Mapping[str, Any],
        *,
        start_port: str,
        initial_wells: Mapping[str, Any] | None = None,
        same_consumable_as: str | None = None,
    ) -> Carrier:
        """Atomically validate and register an additional inert 96-well plate in ``LabWorld``.

        Duplicate plate IDs, unknown/reader/occupied start ports, consumable
        mismatches, and non-inert specs refuse atomically with zero side effects.
        """
        if self._clock_mode == "discrete":
            raise WorkcellWorldAdapterError(
                "CommandRejected",
                "Cannot add extra plates while clock mode is 'discrete'",
                "configure workflow['clock'] = 'integrated' for multi-plate workcells",
            )
        slot_key = self.port_slot(start_port)
        if start_port in self._reader_ports:
            raise WorkcellWorldAdapterError(
                "CommandRejected",
                f"Initial position of an extra plate must be outside reader port {start_port!r}",
                "choose a free non-reader deck port",
            )
        carrier, vol, dye = _build_inert_plate_carrier(
            plate_spec,
            initial_wells,
            room_temperature_c=self._room_temperature_c,
            allow_particulates=self._full_stations_mode,
        )
        if self._world.has_carrier(carrier.id):
            raise WorkcellWorldAdapterError(
                "CommandRejected",
                f"Duplicate plate ID: {carrier.id}",
                "choose a unique plate ID",
            )
        if self._world.occupant(slot_key) is not None or self._world.slot_status(slot_key).uncertain_carrier is not None:
            raise WorkcellWorldAdapterError(
                "PositionOccupied",
                f"Port {start_port!r} already holds or reserves a plate",
                "choose an unoccupied deck port",
            )
        if same_consumable_as is not None:
            ref_plate = self.plate_by_id(same_consumable_as)
            for field in WORKCELL_CONSUMABLE_FIELDS:
                if getattr(carrier.plate, field) != getattr(ref_plate, field):
                    raise ValueError(f"extra plate {carrier.id}: differs from {same_consumable_as} in {field}")

        self._world.register_carrier(carrier, slot_key)
        if carrier.id in self._extra_plate_ids:
            self._extra_plate_ids.remove(carrier.id)
        self._extra_plate_ids.append(carrier.id)
        self._initial_plate_totals[carrier.id] = {"volume_ul": vol, "dye_nmol": dye}
        return carrier

    def move_plate(
        self,
        plate_id: str,
        target_port: str,
        *,
        transfer_id: str | None = None,
    ) -> TransferReceipt:
        """Atomically move ``plate_id`` to ``target_port`` through ``LabWorld.move_carrier``."""
        self.carrier_by_id(plate_id)
        target_slot = self.port_slot(target_port)
        return self._world.move_carrier(plate_id, target_slot, transfer_id=transfer_id)

    def open_reader_tray(self, reader_id: str | None = None) -> dict[str, Any]:
        return self.reader(reader_id).open_tray()

    def close_reader_tray(self, reader_id: str | None = None) -> dict[str, Any]:
        return self.reader(reader_id).close_tray()

    def start_read(
        self,
        wavelength_nm: int,
        wells: Sequence[str],
        *,
        reader_id: str | None = None,
        job_id: str | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        """Start an inert absorbance read on the seated plate via ``WorldAbsorbanceReaderAdapter``."""
        return self.reader(reader_id).start_read(wavelength_nm, wells, job_id=job_id, **options)

    def read_result(self, job_id: str, *, reader_id: str | None = None) -> dict[str, Any]:
        return self.reader(reader_id).read_result(job_id)

    def transfer_liquid(
        self,
        src_plate_id: str,
        src_well: str,
        dst_plate_id: str,
        dst_well: str,
        volume_ul: float,
        *,
        duration_s: float = 0.0,
        actual_volume_ul: float | None = None,
        loss_ul: float = 0.0,
        instrument: str = "pipette",
        label: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> TransactionReceipt:
        """Atomically transfer inert liquid within or across plates through ``LabWorld.transfer_liquid``."""
        self.carrier_by_id(src_plate_id)
        self.carrier_by_id(dst_plate_id)
        return self._world.transfer_liquid(
            src_plate_id,
            src_well,
            dst_plate_id,
            dst_well,
            volume_ul,
            duration_s=duration_s,
            actual_volume_ul=actual_volume_ul,
            loss_ul=loss_ul,
            instrument=instrument,
            label=label,
            params=params,
        )

    def transaction(self):
        """Return ``LabWorld.transaction()`` atomic rollback context manager."""
        return self._world.transaction()

    def advance_to(self, time_s: float) -> AdvanceReport:
        return self._world.advance_to(time_s)

    def advance_to_us(self, time_us: int) -> AdvanceReport:
        return self._world.advance_to_us(time_us)

    def advance_by(self, delta_s: float) -> AdvanceReport:
        return self._world.advance_by(delta_s)

    # ------------------------------------------------------------------ public / truth / material ledger projections

    def material_ledger(self) -> dict[str, Any]:
        """Compute per-plate and global inert liquid & dye conservation ledger from ``LabWorld``."""
        ledger_plates = self._world.clock.ledger().get("plates", {})
        per_plate: dict[str, dict[str, Any]] = {}
        remaining_vol = 0.0
        remaining_dye = 0.0
        evaporated_vol = 0.0

        for pid in self.plate_ids():
            plate = self.plate_by_id(pid)
            p_vol = sum(float(w.volume_ul) for w in plate.wells.values())
            p_dye = sum(float(w.dye_nmol) for w in plate.wells.values())
            p_evap = sum(float(v) for v in ledger_plates.get(pid, {}).get("evaporated_ul", {}).values())
            remaining_vol += p_vol
            remaining_dye += p_dye
            evaporated_vol += p_evap
            per_plate[pid] = {
                "initial_volume_ul": round(self._initial_plate_totals[pid]["volume_ul"], 9),
                "initial_dye_nmol": round(self._initial_plate_totals[pid]["dye_nmol"], 9),
                "remaining_volume_ul": round(p_vol, 9),
                "remaining_dye_nmol": round(p_dye, 9),
                "evaporated_ul": round(p_evap, 9),
                "wells": {
                    wname: {
                        "volume_ul": round(float(w.volume_ul), 9),
                        "dye_nmol": round(float(w.dye_nmol), 9),
                    }
                    for wname, w in sorted(plate.wells.items())
                },
            }

        init_vol_total = sum(self._initial_plate_totals[pid]["volume_ul"] for pid in self.plate_ids())
        init_dye_total = sum(self._initial_plate_totals[pid]["dye_nmol"] for pid in self.plate_ids())
        tx_loss_ul = sum(float(tx.get("loss_ul", 0.0)) for tx in self._world.host_transactions)
        vol_residual = init_vol_total - (remaining_vol + evaporated_vol + tx_loss_ul)
        dye_residual = init_dye_total - remaining_dye
        return {
            "time_us": self._world.time_us,
            "initial_volume_ul": round(init_vol_total, 9),
            "remaining_volume_ul": round(remaining_vol, 9),
            "evaporated_ul": round(evaporated_vol, 9),
            "transaction_loss_ul": round(tx_loss_ul, 9),
            "volume_residual_ul": round(vol_residual, 12),
            "initial_dye_nmol": round(init_dye_total, 9),
            "remaining_dye_nmol": round(remaining_dye, 9),
            "dye_residual_nmol": round(dye_residual, 12),
            "plates": per_plate,
        }

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection derived from ``LabWorld.inspect()``."""
        world_view = self._world.inspect()
        view: dict[str, Any] = {
            "layout_id": self._layout_id,
            "workflow_id": self._workflow_id,
            "world_id": self._world.world_id,
            "clock_mode": self._clock_mode,
            "time_s": world_view["time_s"],
            "time_us": world_view["time_us"],
            "primary_plate_id": self._primary_plate_id,
            "extra_plate_ids": list(self.extra_plate_ids),
            "plate_ids": list(self.plate_ids()),
            "locations": self.locations(),
            "ports": list(self._port_to_slot.keys()),
            "readers": {did: adapter.inspect() for did, adapter in sorted(self._readers.items())},
            "world": world_view,
        }
        return _copy_plain_public_value(view, path=f"workcell.{self._workflow_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection backed directly by ``LabWorld.truth()``."""
        return {
            "layout_id": self._layout_id,
            "workflow_id": self._workflow_id,
            "primary_plate_id": self._primary_plate_id,
            "extra_plate_ids": list(self.extra_plate_ids),
            "locations": self.locations(),
            "material_ledger": self.material_ledger(),
            "world": self._world.truth(),
        }


def build_world_workcell(
    layout: Mapping[str, Any],
    workflow: Mapping[str, Any],
    *,
    enable_multiplate: bool = False,
    enable_full_stations: bool = False,
    prefer_dedicated_adapters: bool = False,
    lineage: bool | Literal["internal"] = False,
) -> WorldWorkcellAdapter:
    """Build a unified ``WorldWorkcellAdapter`` owning primary and extra plates in one ``LabWorld``."""
    return WorldWorkcellAdapter(
        layout,
        workflow,
        enable_multiplate=enable_multiplate,
        enable_full_stations=enable_full_stations,
        prefer_dedicated_adapters=prefer_dedicated_adapters,
        lineage=lineage,
    )


__all__ = [
    "PHASE3A_WORKCELL_DEVICE_IDS",
    "WORKCELL_ACCEPTED_FORMATS",
    "WORKCELL_ALLOWED_PLATE_KEYS",
    "WORKCELL_ALLOWED_READER_OPTIC_KEYS",
    "WORKCELL_ALLOWED_WELL_KEYS",
    "WORKCELL_CONSUMABLE_FIELDS",
    "WORKCELL_DECLARED_ERRORS",
    "WORKCELL_SLOT_NAMESPACE",
    "WORKCELL_STATION_SPECS",
    "WorkcellWorldAdapterError",
    "WorldWorkcellAdapter",
    "WorldWorkcellStationAdapter",
    "build_phase3a_station_adapter",
    "build_world_workcell",
    "verify_profile_two_layer_equivalence",
]
