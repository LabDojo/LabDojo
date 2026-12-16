"""Generic bench-top plate hotel (plate_hotel) CLI station adapter.

Plate position is always owned by Workcell (hotel.transfer, hotel.storage, hotel.handler).
This adapter tracks the storage slot of the plate in storage, reserved slots, front door state,
and scheduled handler_jam faults.

Multi-plate sessions (MC3-2): store and retrieve accept an optional --plate. Without it the hotel
handles the plate at the transfer station (store) or in the storage (retrieve). Workcell keeps one
plate per port, so the storage holds at most one session plate at a time; storing another plate
while one is stored is rejected. Single-plate sessions keep their arguments, receipts and state.
"""

from dataclasses import dataclass, field
from math import isfinite

from labdojo.paths import ROOT
from labdojo.simulator import transport_devices
from labdojo.simulator.device_commands import ValidationError, arg
from labdojo.simulator.run_workcell import Workcell, load_toml
from labdojo.tools.plate_hotel_spec import LEVELS, STACKERS

from .. import move_checks
from ..errors import StationFault
from ..units import to_seconds
from .common import Station, StationAction, StationTiming, access_actions, reject


ASSET = "plate_hotel"
RACKS = ("L", "R")[:STACKERS]
SLOTS = tuple(f"{rack}{level:02d}" for rack in RACKS for level in range(1, LEVELS + 1))
SLOT_SET = frozenset(SLOTS)
SLOT_RANGE = " or ".join(f"{rack}01 to {rack}{LEVELS:02d}" for rack in RACKS)
# configure 写入本设备布局实例的多板 ID 表，只供 arguments 判断是否开放 --plate，不进 agent 输出。
PLATE_IDS_PARAMETER = "multi_plate_ids"
FAULTS = {
    "handler_jam": {
        "description": "The plate handler jammed. The plate is on the handler inside the hotel.",
        "fix": "call <device> recover",
    },
}


@dataclass
class Hotel:
    cell: Workcell
    transfer: str
    storage: str
    handler: str
    reserved_slots: tuple[str, ...]
    faults: dict[int, str]
    plate_slot: str | None = None
    front_door_open: bool = False
    jam_origin: tuple[str, str | None] | None = None
    jam_plate: str | None = None
    call_index: int = 0
    fired: dict[int, str] = field(default_factory=dict)


def _catalog():
    entry = load_toml(ROOT / "transport_assets.toml")["instruments"][ASSET]
    return entry | {
        "implementation": "cli_station",
        "states": ["idle", "faulted"],
        "initial_state": "idle",
        "capabilities": ["move_plate"],
        "parameters": {"gripper_capacity": 1},
        "ports": {
            "transfer": {"accepts": ["microplate_96"], "capacity": 1},
            "storage": {"accepts": ["microplate_96"], "capacity": 1},
            "handler": {"accepts": ["microplate_96"], "capacity": 1},
        },
        "manual": transport_devices.cli_manual(ASSET),
    }


def _fault_plan(device, schedule):
    if not isinstance(schedule, dict):
        raise ValueError(f"{device} requires an indexed plate hotel fault schedule")
    result = {}
    for key, fault in schedule.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or key.startswith("0") or not isinstance(fault, str) or fault not in FAULTS):
            raise ValueError(f"Invalid plate hotel fault schedule for {device}")
        result[int(key)] = fault
    return result


def _validate_parameters(device, parameters):
    reserved = parameters.get("reserved_slots", [])
    if not isinstance(reserved, list) or any(not isinstance(slot, str) or slot not in SLOT_SET for slot in reserved):
        raise ValueError(f"Invalid reserved_slots for {device}")
    if len(set(reserved)) != len(reserved):
        raise ValueError(f"Duplicate reserved_slots for {device}")
    initial = parameters.get("initial_plate_slot")
    if initial is not None:
        if not isinstance(initial, str) or initial not in SLOT_SET:
            raise ValueError(f"Invalid initial_plate_slot for {device}")
        if initial in reserved:
            raise ValueError(f"initial_plate_slot {initial} conflicts with reserved_slots for {device}")
    return tuple(sorted(reserved)), initial


def _prepare(device, instance, schedule):
    _fault_plan(device, schedule)
    _validate_parameters(device, instance.get("parameters", {}))


def _configure(device, layout, workflow, _config):
    """Multi-plate sessions open the optional --plate argument through this device's own parameters."""
    extra = workflow.get("extra_plates")
    if not extra:
        return None
    ids = [workflow["plate"]["id"], *sorted(entry["id"] for entry in extra)]
    instance = layout["devices"][device]
    instance["parameters"] = {**instance.get("parameters", {}), PLATE_IDS_PARAMETER: ids}
    return None


def _setup(session, device):
    cell = session.workcell
    transfer = f"{device}.transfer"
    storage = f"{device}.storage"
    handler = f"{device}.handler"
    for port_id, asset_port in ((transfer, "transfer"), (storage, "storage"), (handler, "handler")):
        port = cell.ports.get(port_id, {})
        if port.get("device") != device or port.get("asset_port") != asset_port:
            raise ValueError(f"Missing {asset_port} binding for {device}")
    internal = {(source, target) for source in (transfer, storage, handler)
                for target in (transfer, storage, handler) if source != target}
    for edge, route in cell.routes.items():
        if ((route["mover"] == device and edge not in internal)
                or (route["mover"] != device and {storage, handler}.intersection(edge))):
            raise ValueError(f"Invalid plate hotel handoff route {edge[0]} -> {edge[1]} for {device}")
    durations = {}
    for source, target in sorted(internal):
        route = cell.routes.get((source, target))
        if route is None or route["mover"] != device:
            raise ValueError(f"Missing plate hotel route {source} -> {target} for {device}")
        duration = route.get("duration_s")
        if type(duration) not in (int, float) or not isfinite(duration) or duration <= 0:
            raise ValueError(f"Invalid plate hotel duration for {source} -> {target}")
        durations[source, target] = duration
    if (durations[handler, storage] != durations[handler, transfer]
            or any(durations[source, handler] > durations[source, target]
                   for source, target in ((storage, transfer), (transfer, storage)))):
        raise ValueError(f"Inconsistent plate hotel fault and recovery timing for {device}")
    if cell.occupant(handler) is not None:
        raise ValueError(f"The task plate cannot start on {handler}")
    params = cell.devices[device].get("parameters", {})
    reserved, initial = _validate_parameters(device, params)
    plate_slot = None
    if cell.occupant(storage) is not None:
        if initial is not None:
            plate_slot = initial
        else:
            free = next((slot for slot in SLOTS if slot not in reserved), None)
            if free is None:
                raise ValueError(f"No free slot available for initial plate in {device}")
            plate_slot = free
    schedule = session.evaluator_state()["configuration"].get("faults", {}).get(device, {})
    return Hotel(cell, transfer, storage, handler, reserved, _fault_plan(device, schedule), plate_slot=plate_slot)


def _public_state(hotel):
    plate_slot = hotel.plate_slot if hotel.cell.occupant(hotel.storage) is not None else None
    occupied = list(hotel.reserved_slots)
    if plate_slot is not None:
        occupied.append(plate_slot)
    return {
        "state": "faulted" if hotel.jam_origin is not None else "idle",
        "front_door_open": hotel.front_door_open,
        "plate_slot": plate_slot,
        "occupied_slots": sorted(occupied),
        "reserved_slots": list(hotel.reserved_slots),
    }


def _evaluator_state(hotel):
    if hotel is None:
        return {}
    return {
        "faults": {str(key): value for key, value in hotel.faults.items()},
        "call_index": hotel.call_index,
        "fired": {str(key): value for key, value in hotel.fired.items()},
    }


def _slot_arguments(_device, _parameters, _plate):
    return {
        "slot": arg("string", f"storage slot ID ({SLOT_RANGE})"),
    }


def _plate_argument(parameters, description):
    ids = parameters.get(PLATE_IDS_PARAMETER) if isinstance(parameters, dict) else None
    if not ids:
        return {}
    return {"plate": arg("string", description, enum=list(ids), required=False)}


def _retrieve_arguments(device, parameters, plate):
    return _slot_arguments(device, parameters, plate) | _plate_argument(
        parameters, "plate ID expected in the slot; defaults to the plate in storage")


def _store_arguments(device, parameters, plate):
    return _slot_arguments(device, parameters, plate) | _plate_argument(
        parameters, "plate ID to store; defaults to the plate on the transfer station")


def _validate_slot(_view, values):
    if values["slot"] not in SLOT_SET:
        raise ValidationError("slot", "Unknown slot", f"use {SLOT_RANGE}")


def _plates_of(view):
    """Public plates visible to the hotel: every session plate, or the single plate."""
    return view["plates"] if "plates" in view else [view["plate"]]


def _plate_at(view, port):
    return next((plate for plate in _plates_of(view) if plate["port"] == port), None)


def _plate_by_id(view, plate_id):
    return next((plate for plate in _plates_of(view) if plate["id"] == plate_id), None)


def _route_duration(routes, mover, source, target):
    for route in routes:
        if route["mover"] == mover and route["source"] == source and route["target"] == target:
            return route["duration_s"]
    raise ValueError(f"Missing plate hotel route {source} -> {target} for {mover}")


def _retrieve_timing(view, _values):
    device = view["device"]
    duration = _route_duration(view["routes"], device, f"{device}.storage", f"{device}.transfer")
    return StationTiming(nominal_s=duration, upper_bound_s=duration)


def _store_timing(view, _values):
    device = view["device"]
    duration = _route_duration(view["routes"], device, f"{device}.transfer", f"{device}.storage")
    return StationTiming(nominal_s=duration, upper_bound_s=duration)


def _recover_timing(view):
    device = view["device"]
    handler = f"{device}.handler"
    duration = _route_duration(view["routes"], device, handler, f"{device}.storage")
    if _plate_at(view, handler) is not None:
        return StationTiming(nominal_s=duration, upper_bound_s=duration)
    if view["state"]["state"] == "runtime_check":
        return StationTiming(nominal_s=0.0, upper_bound_s=duration)
    return None


def _require_common(view, checks):
    for record in view["devices"].values():
        if (job := record["active_job"]) is not None:
            handle = job["job"]
            if job["status"] == "running":
                move_checks.require_unoccupied(handle, moving=True)
            if job["status"] == "runtime_check":
                checks.append(f"Verify whether {handle} still occupies the plate or device.")
    device = view["device"]
    state = view["state"]
    move_checks.require_not_faulted(device, state["state"])
    if state["state"] == "runtime_check":
        checks.append(f"Verify whether {device} needs recovery.")
    door = state.get("front_door_open")
    if door is True:
        reject("CommandRejected", "The front door is open", f"call {device} close_front_door")
    if door in (None, "runtime_check"):
        checks.append(f"Verify whether the front door of {device} is closed.")


def _plate_position_known(view, checks):
    # Moving stations keep nominal ports in the projection. A jam or failed arm move
    # can invalidate later port and slot checks even when the hotel itself is idle.
    movers = {route["mover"] for route in view["routes"]}
    if (any(view["devices"][mover]["state"] == "runtime_check" for mover in movers)
            or _plate_at(view, f"{view['device']}.handler") is not None):
        checks.append("Verify the plate position and storage slot.")
        return False
    return True


def _require_plate_identity(view, values, plate, place):
    """--plate (multi-plate only) must name the plate the hotel would handle."""
    requested = values.get("plate")
    if requested is not None and (plate is None or plate["id"] != requested):
        reject("CommandRejected", f"Plate {requested} is not {place}",
               f"read {view['device']} and list --kind plates to locate {requested}")


def _require_storage_free(view, plate):
    """Workcell keeps one plate per port: the storage takes a plate only while it is empty."""
    stored = _plate_at(view, f"{view['device']}.storage")
    if stored is not None and (plate is None or stored["id"] != plate["id"]):
        reject("CommandRejected", f"The hotel storage already holds plate {stored['id']}",
               f"retrieve {stored['id']} from slot {view['state']['plate_slot']} first")


def _require_retrieve(view, values, checks):
    _require_common(view, checks)
    device = view["device"]
    slot = values["slot"]
    known = _plate_position_known(view, checks)
    if known and _plate_at(view, f"{device}.transfer") is not None:
        reject("CommandRejected", "The transfer station is occupied",
               f"move the plate away from {device}.transfer")
    if slot in view["state"]["reserved_slots"]:
        reject("CommandRejected", f"Slot {slot} holds a plate that is not part of this task",
               "retrieve the slot in plate_slot")
    stored = _plate_at(view, f"{device}.storage")
    if known and (stored is None or view["state"]["plate_slot"] != slot):
        reject("CommandRejected", f"Slot {slot} is empty", f"read {device} to see the slots")
    if known:
        _require_plate_identity(view, values, stored, f"in slot {slot}")


def _require_store(view, values, checks):
    _require_common(view, checks)
    device = view["device"]
    slot = values["slot"]
    known = _plate_position_known(view, checks)
    transfer = f"{device}.transfer"
    on_transfer = _plate_at(view, transfer)
    if known and on_transfer is None:
        reject("CommandRejected", "The plate is not on the transfer station",
               f"move the plate to {device}.transfer")
    if known:
        _require_plate_identity(view, values, on_transfer, "on the transfer station")
    if slot in view["state"]["reserved_slots"] or (known and slot in view["state"]["occupied_slots"]):
        reject("CommandRejected", f"Slot {slot} is occupied", "choose an empty slot")
    if known:
        _require_storage_free(view, on_transfer)


def _projected_plate(view, values, port):
    if "plates" not in view:
        # Single-plate projections keep moving the task plate, as before MC3-2.
        return view["plate"]
    if values.get("plate") is not None:
        return _plate_by_id(view, values["plate"])
    return _plate_at(view, port)


def _project_retrieve_plate(view, values):
    device = view["device"]
    plate = _projected_plate(view, values, f"{device}.storage")
    if plate is not None:
        plate["port"] = f"{device}.transfer"
    view["state"]["plate_slot"] = None
    view["state"]["occupied_slots"] = list(view["state"]["reserved_slots"])


def _project_retrieve(view, values, checks):
    _project_retrieve_plate(view, values)
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _project_store_plate(view, values):
    device = view["device"]
    slot = values["slot"]
    plate = _projected_plate(view, values, f"{device}.transfer")
    if plate is not None:
        plate["port"] = f"{device}.storage"
    view["state"]["plate_slot"] = slot
    view["state"]["occupied_slots"] = sorted({*view["state"]["reserved_slots"], slot})


def _project_store(view, values, checks):
    _project_store_plate(view, values)
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _move_hotel_plate(cell, target, plate_id=None):
    for _event, _job in cell.move_plate(target, plate_id=plate_id):
        pass


def _handled_plate(hotel, values, port):
    """Plate ID handed to Workcell. Single-plate sessions keep moving the task plate (None)."""
    if not hotel.cell.extra_plates:
        return None
    return values.get("plate") or hotel.cell.occupant(port)


def _execute_handler(session, device, slot, destination, plate_id):
    hotel = session.station_object(device)
    cell = hotel.cell
    origin_port = cell.location if plate_id is None else cell.port_of(plate_id)
    origin = (origin_port, hotel.plate_slot)
    action_number = hotel.call_index + 1
    fault = hotel.faults.get(action_number)
    started_at = session.exact_time()
    with session.synchronous_clock():
        _move_hotel_plate(cell, hotel.handler if fault else destination, plate_id)
        hotel.call_index = action_number
        here = cell.location if plate_id is None else cell.port_of(plate_id)
        hotel.plate_slot = slot if here == hotel.storage else None
        if fault == "handler_jam":
            hotel.jam_origin = origin
            hotel.jam_plate = plate_id
            hotel.fired[action_number] = fault
    here = cell.location if plate_id is None else cell.port_of(plate_id)
    if fault is None:
        return {"plate": cell.plate.id if plate_id is None else plate_id, "port": here, "slot": slot}
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started_at), "port": here})
    definition = FAULTS[fault]
    raise StationFault(fault, definition["description"], definition["fix"].replace("<device>", device))


def _apply_retrieve(session, device, values):
    hotel = session.station_object(device)
    plate_id = _handled_plate(hotel, values, hotel.storage)
    return _execute_handler(session, device, values["slot"], hotel.transfer, plate_id)


def _apply_store(session, device, values):
    hotel = session.station_object(device)
    plate_id = _handled_plate(hotel, values, hotel.transfer)
    return _execute_handler(session, device, values["slot"], hotel.storage, plate_id)


def _apply_open_front_door(session, device, _values):
    session.station_object(device).front_door_open = True


def _apply_close_front_door(session, device, _values):
    session.station_object(device).front_door_open = False


def _require_recovery_target_free(hotel, device, target):
    occupant = hotel.cell.occupant(target)
    if occupant is not None and occupant != hotel.jam_plate:
        reject("CommandRejected", f"Recovery target port {target} is occupied by plate {occupant}",
               f"move plate {occupant} off {target} before recovering {device}")


def _recover(session, device):
    hotel = session.station_object(device)
    target, slot = hotel.jam_origin
    _require_recovery_target_free(hotel, device, target)
    _move_hotel_plate(hotel.cell, target, hotel.jam_plate)
    hotel.plate_slot = slot
    hotel.jam_origin = None
    hotel.jam_plate = None


def _recover_project(view, checks):
    if _plate_at(view, f"{view['device']}.handler") is not None:
        checks.append("Verify the plate position after hotel recovery.")


def _costs(_values):
    return {"actions": 1, "moves": 1}


_DOOR_ACTIONS = access_actions(
    "front_door",
    apply_open=_apply_open_front_door,
    apply_close=_apply_close_front_door,
)

STATION = Station(
    ASSET,
    access=None,
    explicit_only=True,
    layout_opt_in=True,
    settings=(),
    catalog_entry=_catalog,
    prepare=_prepare,
    configure=_configure,
    setup=_setup,
    public_state=_public_state,
    evaluator_state=_evaluator_state,
    faults=FAULTS,
    recover=_recover,
    recover_timing=_recover_timing,
    recover_project=_recover_project,
    actions={
        "retrieve": StationAction(
            name="retrieve",
            description="Retrieve the task plate from a storage slot to the rear transfer station.",
            synchronous=True,
            category="moves",
            needs_plate=False,
            allow_faulted=True,
            time_budget_first=True,
            arguments=_retrieve_arguments,
            validate=_validate_slot,
            require=_require_retrieve,
            timing=_retrieve_timing,
            costs=_costs,
            apply=_apply_retrieve,
            preflight_project=_project_retrieve_plate,
            project=_project_retrieve,
            preconditions=("hotel idle, front door closed, no running job, the slot holds the task plate, "
                           "and the transfer station is empty."),
            returns={
                "plate": {"description": "retrieved plate ID"},
                "port": {"description": "transfer station port"},
                "slot": {"description": "storage slot the plate was retrieved from"},
            },
        ),
        "store": StationAction(
            name="store",
            description="Store the task plate from the rear transfer station into an empty storage slot.",
            synchronous=True,
            category="moves",
            needs_plate=False,
            allow_faulted=True,
            time_budget_first=True,
            arguments=_store_arguments,
            validate=_validate_slot,
            require=_require_store,
            timing=_store_timing,
            costs=_costs,
            apply=_apply_store,
            preflight_project=_project_store_plate,
            project=_project_store,
            preconditions=("hotel idle, front door closed, no running job, the plate on the transfer station, "
                           "and the target slot empty."),
            returns={
                "plate": {"description": "stored plate ID"},
                "port": {"description": "storage port"},
                "slot": {"description": "storage slot holding the plate"},
            },
        ),
        **_DOOR_ACTIONS,
    },
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
setup_hotel = _setup
hotel_public_state = _public_state
hotel_evaluator_state = _evaluator_state
handled_plate = _handled_plate
move_hotel_plate = _move_hotel_plate
require_recovery_target_free = _require_recovery_target_free
plate_position_known = _plate_position_known
plate_at = _plate_at
require_plate_identity = _require_plate_identity
require_storage_free = _require_storage_free
execute_handler = _execute_handler
