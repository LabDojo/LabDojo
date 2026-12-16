"""Stage 3.4b batch 1 official_ops CLI station adapters (OPT_IN_MODES).

Registers explicit ``cli_mode = "official_ops"`` stations for three non-biological
plate-handling automation devices aligned with Stage 3A-4b1 kernels:
  - plate_hotel: external cancellable home_elevator and scan_inventory,
    open_transfer_gate/close_transfer_gate, FrontDoorOpen/ElevatorNotHomed/SlotOccupied
    interlocks, and S2-hidden external slot_collision trap.
  - plate_sealer: cancellable preheat_platen, synchronous advance_foil, cancellable seal,
    FoilNotAdvanced/FoilExhausted interlocks, and S2-hidden cold-platen leaky seal trap.
  - plate_peeler: synchronous check_tape_supply and advance_tape, cancellable peel,
    TapeNotFresh/TapeExhausted interlocks, and S2-hidden droplet film-removal boundary.
"""

from dataclasses import dataclass, replace
from functools import cache

from labdojo.cli import move_checks, stations
from labdojo.cli.errors import StationFault
from labdojo.cli.units import to_seconds
from labdojo.simulator.device_commands import arg

from .. import plate_hotel, plate_peeler, plate_sealer
from ..common import StationAction, mark_seal_unknown
from .common import (
    chain_requires,
    fault_spec,
    immediate_action,
    pick,
    preview_state,
    project_end_runtime,
    project_updates,
    register_official_station,
    reject_official,
)


# ---------------------------------------------------------------- field projections & fault tables

_HOTEL_HOME_FIELDS = ("completed", "elevator_homed")
_HOTEL_SCAN_FIELDS = ("completed", "inventory_scanned", "newly_discovered_slots", "occupied_slots")
_HOTEL_GATE_FIELDS = ("transfer_gate_open",)
_HOTEL_DOOR_FIELDS = ("front_door_open",)

_SEALER_STATE_FIELDS = (
    "platen_temperature_c",
    "platen_ready",
    "foil_remaining_seals",
    "foil_needs_advance",
)
_SEALER_PREHEAT_FIELDS = ("platen_temperature_c", "platen_ready", "target_temperature_c")
_SEALER_ADVANCE_FIELDS = ("foil_remaining_seals", "foil_needs_advance")

_PEELER_STATE_FIELDS = (
    "tape_remaining_peels",
    "tape_ready",
    "tape_checked",
    "tape_fresh",
)
_PEELER_CHECK_FIELDS = ("tape_remaining_peels", "tape_ready", "tape_checked")
_PEELER_ADVANCE_FIELDS = ("tape_remaining_peels", "tape_ready", "tape_fresh")

_HOTEL_OFFICIAL_FAULTS = {
    "slot_collision": fault_spec(
        "The plate handler collided with an unreported plate in the target slot. "
        "The plate is on the handler inside the hotel.",
        "call <device> recover, then run home_elevator and scan_inventory",
    ),
    "ElevatorNotHomed": fault_spec(
        "The plate hotel elevator is not homed.",
        "call home_elevator before scanning or moving plates",
    ),
    "FrontDoorOpen": fault_spec(
        "The plate hotel front service door is open.",
        "call close_front_door before operating the internal handler",
    ),
    "SlotOccupied": fault_spec(
        "The target storage slot is already occupied or reserved.",
        "choose an empty slot",
    ),
}

_SEALER_OFFICIAL_FAULTS = {
    "FoilExhausted": fault_spec(
        "The heat sealer foil roll is exhausted.",
        "replace the foil roll",
    ),
    "FoilNotAdvanced": fault_spec(
        "The foil roll must be advanced after a film jam or cancelled seal.",
        "call advance_foil before sealing",
    ),
}

_PEELER_OFFICIAL_FAULTS = {
    "TapeExhausted": fault_spec(
        "The adhesive peel tape roll is exhausted.",
        "replace the peel tape roll",
    ),
    "TapeNotFresh": fault_spec(
        "The adhesive peel tape segment is not fresh.",
        "call advance_tape before peeling",
    ),
}


# ---------------------------------------------------------------- lazy kernel constants

@cache
def _sealer_defaults():
    from labdojo.simulator import plate_devices as pd

    params = pd.OFFICIAL_OPS_PARAMETERS
    return (
        float(params["plate_sealer.ambient_temperature_c"]["value"]),
        int(params["plate_sealer.default_foil_seals"]["value"]),
    )


@cache
def _peeler_defaults():
    from labdojo.simulator import plate_devices as pd

    return int(pd.OFFICIAL_OPS_PARAMETERS["plate_peeler.default_tape_peels"]["value"])


def _translate_plate_official_error(error):
    error_id = getattr(error, "error_id", None) or "CommandRejected"
    fix = getattr(error, "fix", None) or "inspect read <device> before retrying"
    reject_official(error_id, str(error), fix)


# ---------------------------------------------------------------- plate_hotel (official_ops)

@dataclass
class OfficialHotel:
    hotel: plate_hotel.Hotel
    kernel: object
    hidden_occupied: frozenset[str]
    rehome_required: bool = False

    @property
    def cell(self):
        return self.hotel.cell


def _hotel_now_s(obj):
    ktime = float(obj.kernel.inspect()["time_s"])
    return max(float(obj.cell.time_s), ktime)


def _hotel_setup(session, device):
    from labdojo.simulator import transport_devices as td

    hotel = plate_hotel.setup_hotel(session, device)
    config = session.station_config(device)
    raw_hidden = config.get("hidden_occupied_slots", ())
    if not isinstance(raw_hidden, (list, tuple)) or any(
        not isinstance(slot, str) or slot not in plate_hotel.SLOT_SET for slot in raw_hidden
    ):
        raise ValueError(f"Invalid hidden_occupied_slots for {device}")
    hidden = tuple(sorted(set(raw_hidden)))
    if set(hidden) & set(hotel.reserved_slots):
        raise ValueError(f"hidden_occupied_slots overlaps reserved_slots for {device}")
    if hotel.plate_slot is not None and hotel.plate_slot in hidden:
        raise ValueError(f"hidden_occupied_slots overlaps initial_plate_slot for {device}")
    kernel = td.PlateHotel(
        instance_id=device,
        seed=config.get("seed", 0),
        reserved_slots=hotel.reserved_slots,
        hidden_occupied_slots=hidden,
        official_ops=True,
    )
    return OfficialHotel(hotel=hotel, kernel=kernel, hidden_occupied=frozenset(hidden))


def _hotel_public_state(obj):
    if obj is None:
        return preview_state(
            {
                "front_door_open": False,
                "plate_slot": None,
                "occupied_slots": [],
                "reserved_slots": [],
            },
            {
                "transfer_gate_open": False,
                "elevator_homed": False,
                "inventory_scanned": False,
            },
        )
    base_state = plate_hotel.hotel_public_state(obj.hotel)
    kview = obj.kernel.inspect()
    occupied = set(base_state["occupied_slots"]) | set(kview["occupied_slots"])
    if kview["state"] == "running":
        state_str = "running"
    elif base_state["state"] == "faulted" or kview["state"] == "faulted":
        state_str = "faulted"
    else:
        state_str = "idle"
    return {
        **base_state,
        "state": state_str,
        "front_door_open": bool(kview["front_door_open"]),
        "occupied_slots": sorted(occupied),
        "transfer_gate_open": bool(kview["transfer_gate_open"]),
        "elevator_homed": bool(kview["elevator_homed"]) and not obj.rehome_required,
        "inventory_scanned": bool(kview["inventory_scanned"]),
    }


def _hotel_evaluator_state(obj):
    if obj is None:
        return {}
    base_eval = plate_hotel.hotel_evaluator_state(obj.hotel)
    base_eval["hidden_occupied_slots"] = sorted(obj.hidden_occupied)
    base_eval["rehome_required"] = obj.rehome_required
    return base_eval


def _hotel_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.kernel.inspect()["time_s"]):
        obj.kernel.advance_to(native_s)


def _hotel_job_record(obj, _device, kernel_id):
    return obj.kernel.job_result(kernel_id)


def _hotel_job_end(obj, _device, kernel_id):
    return float(obj.kernel.job_result(kernel_id)["expected_finish_s"])


def _hotel_stop(obj, _device, _kernel_id):
    return obj.kernel.cancel(now_s=_hotel_now_s(obj))


def _hotel_require_door_closed(view, _values, checks):
    device = view["device"]
    door = view["state"].get("front_door_open")
    if door is True:
        reject_official(
            "FrontDoorOpen",
            f"{device} front service door is open",
            f"call {device} close_front_door before operating the internal handler",
        )
    elif door in (None, "runtime_check"):
        checks.append(f"Verify whether the front service door of {device} is closed.")


def _hotel_require_homed(view, _values, checks):
    device = view["device"]
    homed = view["state"].get("elevator_homed")
    if homed is False:
        reject_official(
            "ElevatorNotHomed",
            f"{device} elevator is not homed",
            f"call {device} home_elevator before scanning or moving plates",
        )
    elif homed is None:
        checks.append(f"Verify whether the elevator of {device} is homed.")


def _hotel_require_common_official(view, values, checks):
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
    _hotel_require_door_closed(view, values, checks)
    _hotel_require_homed(view, values, checks)


def _hotel_require_retrieve_official(view, values, checks):
    _hotel_require_common_official(view, values, checks)
    device = view["device"]
    slot = values["slot"]
    known = plate_hotel.plate_position_known(view, checks)
    if known and plate_hotel.plate_at(view, f"{device}.transfer") is not None:
        reject_official(
            "CommandRejected",
            "The transfer station is occupied",
            f"move the plate away from {device}.transfer",
        )
    if slot in view["state"]["reserved_slots"]:
        reject_official(
            "CommandRejected",
            f"Slot {slot} holds a plate that is not part of this task",
            "retrieve the slot in plate_slot",
        )
    stored = plate_hotel.plate_at(view, f"{device}.storage")
    if known and (stored is None or view["state"]["plate_slot"] != slot):
        reject_official("CommandRejected", f"Slot {slot} is empty", f"read {device} to see the slots")
    if known:
        plate_hotel.require_plate_identity(view, values, stored, f"in slot {slot}")


def _hotel_require_store_official(view, values, checks):
    _hotel_require_common_official(view, values, checks)
    device = view["device"]
    slot = values["slot"]
    known = plate_hotel.plate_position_known(view, checks)
    on_transfer = plate_hotel.plate_at(view, f"{device}.transfer")
    if known and on_transfer is None:
        reject_official(
            "CommandRejected",
            "The plate is not on the transfer station",
            f"move the plate to {device}.transfer",
        )
    if known:
        plate_hotel.require_plate_identity(view, values, on_transfer, "on the transfer station")
    if slot in view["state"]["reserved_slots"] or (known and slot in view["state"]["occupied_slots"]):
        reject_official("SlotOccupied", f"Slot {slot} is occupied", "choose an empty slot")
    if known:
        plate_hotel.require_storage_free(view, on_transfer)


def _hotel_home_start(obj, _device, _values, _settings):
    from labdojo.simulator import transport_devices as td

    try:
        return obj.kernel.home_elevator(now_s=_hotel_now_s(obj))
    except td.PlateHotelError as error:
        reject_official(error.error_id, str(error), error.fix or "close_front_door and retry")


def _hotel_home_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _HOTEL_HOME_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _hotel_home_settle(session, device, job):
    if job["status"] == "completed" and job["result"].get("elevator_homed") is True:
        obj = session.station_object(device)
        if obj is not None:
            obj.rehome_required = False


def _hotel_scan_start(obj, _device, _values, _settings):
    from labdojo.simulator import transport_devices as td

    try:
        return obj.kernel.scan_inventory(now_s=_hotel_now_s(obj))
    except td.PlateHotelError as error:
        reject_official(error.error_id, str(error), error.fix or "home_elevator and retry")


def _hotel_scan_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _HOTEL_SCAN_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _hotel_open_front_door_apply(session, device, _values):
    obj = session.station_object(device)
    raw = obj.kernel.open_front_door(now_s=_hotel_now_s(obj))
    obj.hotel.front_door_open = True
    return pick(raw, _HOTEL_DOOR_FIELDS)


def _hotel_close_front_door_apply(session, device, _values):
    obj = session.station_object(device)
    raw = obj.kernel.close_front_door(now_s=_hotel_now_s(obj))
    obj.hotel.front_door_open = False
    return pick(raw, _HOTEL_DOOR_FIELDS)


def _hotel_open_gate_apply(session, device, _values):
    from labdojo.simulator import transport_devices as td

    obj = session.station_object(device)
    try:
        raw = obj.kernel.open_transfer_gate(now_s=_hotel_now_s(obj))
    except td.PlateHotelError as error:
        reject_official(error.error_id, str(error), error.fix or "wait for idle state")
    return pick(raw, _HOTEL_GATE_FIELDS)


def _hotel_close_gate_apply(session, device, _values):
    from labdojo.simulator import transport_devices as td

    obj = session.station_object(device)
    try:
        raw = obj.kernel.close_transfer_gate(now_s=_hotel_now_s(obj))
    except td.PlateHotelError as error:
        reject_official(error.error_id, str(error), error.fix or "wait for idle state")
    return pick(raw, _HOTEL_GATE_FIELDS)


def _hotel_execute_official(session, device, slot, destination, plate_id, *, check_collision=False):
    obj = session.station_object(device)
    hotel = obj.hotel
    cell = hotel.cell
    origin_port = cell.location if plate_id is None else cell.port_of(plate_id)
    origin = (origin_port, hotel.plate_slot)
    action_number = hotel.call_index + 1
    kview = obj.kernel.inspect()
    collision = check_collision and (not kview["inventory_scanned"]) and (slot in obj.hidden_occupied)
    fault = "slot_collision" if collision else hotel.faults.get(action_number)
    started_at = session.exact_time()
    with session.synchronous_clock():
        plate_hotel.move_hotel_plate(cell, hotel.handler if fault else destination, plate_id)
        hotel.call_index = action_number
        here = cell.location if plate_id is None else cell.port_of(plate_id)
        hotel.plate_slot = slot if here == hotel.storage else None
        if fault in ("handler_jam", "slot_collision"):
            hotel.jam_origin = origin
            hotel.jam_plate = plate_id
            hotel.fired[action_number] = fault
            obj.rehome_required = True
    here = cell.location if plate_id is None else cell.port_of(plate_id)
    if fault is None:
        return {"plate": cell.plate.id if plate_id is None else plate_id, "port": here, "slot": slot}
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started_at), "port": here})
    if fault == "slot_collision":
        spec = _HOTEL_OFFICIAL_FAULTS["slot_collision"]
        raise StationFault("slot_collision", spec["description"], spec["fix"].replace("<device>", device))
    definition = plate_hotel.FAULTS[fault]
    raise StationFault(fault, definition["description"], definition["fix"].replace("<device>", device))


def _hotel_apply_retrieve_official(session, device, values):
    obj = session.station_object(device)
    plate_id = plate_hotel.handled_plate(obj.hotel, values, obj.hotel.storage)
    return _hotel_execute_official(session, device, values["slot"], obj.hotel.transfer, plate_id)


def _hotel_apply_store_official(session, device, values):
    obj = session.station_object(device)
    plate_id = plate_hotel.handled_plate(obj.hotel, values, obj.hotel.transfer)
    return _hotel_execute_official(
        session,
        device,
        values["slot"],
        obj.hotel.storage,
        plate_id,
        check_collision=True,
    )


def _hotel_recover_official(session, device):
    obj = session.station_object(device)
    hotel = obj.hotel
    target, slot = hotel.jam_origin
    plate_hotel.require_recovery_target_free(hotel, device, target)
    plate_hotel.move_hotel_plate(hotel.cell, target, hotel.jam_plate)
    hotel.plate_slot = slot
    hotel.jam_origin = None
    hotel.jam_plate = None


def _register_plate_hotel_official():
    base = plate_hotel.STATION
    actions = dict(base.actions)
    actions["open_front_door"] = replace(
        actions["open_front_door"],
        apply=_hotel_open_front_door_apply,
        project=project_updates({"front_door_open": True, "inventory_scanned": False}),
        preconditions="Device idle (faulted allowed). Opening the front door invalidates inventory_scanned.",
    )
    actions["close_front_door"] = replace(
        actions["close_front_door"],
        apply=_hotel_close_front_door_apply,
        project=project_updates({"front_door_open": False}),
    )
    actions["open_transfer_gate"] = immediate_action(
        "open_transfer_gate",
        "Open the rear automated transfer gate.",
        apply=_hotel_open_gate_apply,
        project=project_updates({"transfer_gate_open": True}),
        preconditions="Device idle and recovered.",
        returns={"transfer_gate_open": {"description": "Whether the rear transfer gate is open"}},
    )
    actions["close_transfer_gate"] = immediate_action(
        "close_transfer_gate",
        "Close the rear automated transfer gate.",
        apply=_hotel_close_gate_apply,
        project=project_updates({"transfer_gate_open": False}),
        preconditions="Device idle and recovered.",
        returns={"transfer_gate_open": {"description": "Whether the rear transfer gate is open"}},
    )
    actions["home_elevator"] = StationAction(
        name="home_elevator",
        description="Home the plate hotel elevator, turn drive, and fork before scanning or handling plates.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        require=_hotel_require_door_closed,
        start=_hotel_home_start,
        result=_hotel_home_result,
        settle=_hotel_home_settle,
        project_end=project_end_runtime(
            ("elevator_homed",),
            "Verify elevator_homed on {device} after home_elevator.",
        ),
        preconditions="Hotel idle, recovered, and front service door closed. Cancellable.",
        returns={
            "completed": {"description": "Whether full elevator homing completed"},
            "elevator_homed": {"description": "Whether the hotel elevator is now homed"},
            "elapsed_s": {"description": "Elapsed homing duration", "unit": "s"},
        },
    )
    actions["scan_inventory"] = StationAction(
        name="scan_inventory",
        description="Run an optical shelf-occupancy scan across all 44 hotel slots.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        require=chain_requires(_hotel_require_door_closed, _hotel_require_homed),
        start=_hotel_scan_start,
        result=_hotel_scan_result,
        project_end=project_end_runtime(
            ("inventory_scanned",),
            "Verify inventory_scanned and occupied_slots on {device} after scan_inventory.",
        ),
        preconditions="Hotel idle, recovered, front door closed, and elevator homed. Cancellable.",
        returns={
            "completed": {"description": "Whether the full 44-slot optical scan completed"},
            "inventory_scanned": {"description": "Whether the shelf inventory scan is current"},
            "newly_discovered_slots": {"description": "External occupied slots discovered by the scan"},
            "occupied_slots": {"description": "Updated sorted list of occupied storage slots"},
            "elapsed_s": {"description": "Elapsed scan duration", "unit": "s"},
        },
    )
    actions["retrieve"] = replace(
        actions["retrieve"],
        require=_hotel_require_retrieve_official,
        apply=_hotel_apply_retrieve_official,
        preconditions=(
            "Hotel idle, front door closed, elevator homed, no running job, the slot holds the task plate, "
            "and the transfer station is empty."
        ),
    )
    actions["store"] = replace(
        actions["store"],
        require=_hotel_require_store_official,
        apply=_hotel_apply_store_official,
        preconditions=(
            "Hotel idle, front door closed, elevator homed, no running job, the plate on the transfer station, "
            "and the target slot empty (run scan_inventory first to discover unreported occupied slots)."
        ),
    )
    station = replace(
        base,
        setup=_hotel_setup,
        evaluator_state=_hotel_evaluator_state,
        recover=_hotel_recover_official,
        advance=_hotel_advance,
        job_record=_hotel_job_record,
        job_end=_hotel_job_end,
        stop=_hotel_stop,
    )
    return register_official_station(
        station,
        public_state=_hotel_public_state,
        faults=_HOTEL_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- plate_sealer (official_ops)

def _sealer_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _sealer_advance(obj, native_s):
    if obj is None:
        return
    if native_s > float(obj.inspect()["time_s"]):
        obj.advance_to(native_s)


def _sealer_job_record(obj, _device, kernel_id):
    return obj.job_result(kernel_id)


def _sealer_job_end(obj, _device, kernel_id):
    return float(obj.job_result(kernel_id)["expected_finish_s"])


def _sealer_stop(obj, _device, _kernel_id):
    return obj.cancel(now_s=float(obj.inspect()["time_s"]))


def _sealer_foil_advanced(state):
    return bool((not state["foil_needs_advance"]) and int(state["foil_remaining_seals"]) > 0)


def _sealer_public_state(obj):
    if obj is None:
        ambient_c, foil_seals = _sealer_defaults()
        return preview_state(
            {"plate_id": None, "plate_seal": None},
            {
                "platen_temperature_c": ambient_c,
                "platen_ready": False,
                "foil_remaining_seals": foil_seals,
                "foil_needs_advance": False,
                "foil_advanced": bool(foil_seals > 0),
            },
        )
    raw = pick(obj.inspect(), _SEALER_STATE_FIELDS)
    raw["foil_advanced"] = _sealer_foil_advanced(raw)
    return raw


def _sealer_preheat_args(_device, _parameters, _plate):
    return {
        "target_temperature_c": arg(
            "number",
            "target heated platen temperature (defaults to temperature setting or 175 C)",
            unit="°C",
            range_from=("parameters.min_temperature_c", "parameters.max_temperature_c"),
            required=False,
        ),
    }


def _sealer_preheat_start(device_obj, _device, values, settings):
    from labdojo.simulator import plate_devices as pd

    target = values.get("target_temperature_c")
    if target is None:
        target = settings.get("temperature", 175.0)
    try:
        return device_obj.preheat_platen(target)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)


def _sealer_preheat_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = pick(raw, _SEALER_PREHEAT_FIELDS)
    if elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _sealer_require_advance_foil(view, _values, checks):
    rem = view["state"].get("foil_remaining_seals")
    if rem == 0:
        reject_official("FoilExhausted", f"{view['device']} foil roll is exhausted", "replace the foil roll")
    elif rem is None:
        checks.append(f"Verify foil_remaining_seals on {view['device']} before advancing foil.")


def _sealer_advance_foil_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.advance_foil(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)
    out = pick(raw, _SEALER_ADVANCE_FIELDS)
    out["foil_advanced"] = _sealer_foil_advanced(out)
    return out


def _sealer_advance_foil_project(view, _values, _checks):
    state = view["state"]
    rem = state.get("foil_remaining_seals")
    if isinstance(rem, int):
        new_rem = max(0, rem - 1)
        state["foil_remaining_seals"] = new_rem
        state["foil_advanced"] = bool(new_rem > 0)
    else:
        state["foil_advanced"] = None
    state["foil_needs_advance"] = False


def _sealer_seal_require_official(view, _values, checks):
    state = view["state"]
    device = view["device"]
    needs_adv = state.get("foil_needs_advance")
    if needs_adv is True:
        reject_official(
            "FoilNotAdvanced",
            f"{device} requires advance_foil after a jam or cancelled seal",
            "call advance_foil before sealing",
        )
    elif needs_adv is None:
        checks.append(f"Verify foil_needs_advance on {device} before sealing.")
    rem = state.get("foil_remaining_seals")
    if rem == 0:
        reject_official("FoilExhausted", f"{device} foil roll is exhausted", "replace the foil roll")
    elif rem is None:
        checks.append(f"Verify foil_remaining_seals on {device} before sealing.")
    if state.get("platen_ready") is not True:
        checks.append(f"Verify that preheat_platen has warmed the platen on {device} before sealing.")


def _sealer_seal_start_official(base_start, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)


def _sealer_seal_project_end(view, checks):
    mark_seal_unknown(view, checks)
    project_end_runtime(
        ("foil_remaining_seals", "foil_needs_advance", "foil_advanced"),
        "Verify foil_remaining_seals, foil_needs_advance, and foil_advanced on {device} after seal.",
    )(view, checks)


def _register_plate_sealer_official():
    base = plate_sealer.STATION
    base_seal = base.actions["seal"]
    actions = dict(base.actions)
    actions["seal"] = replace(
        base_seal,
        cancel="cancel",
        require=chain_requires(_sealer_seal_require_official, base_seal.require),
        start=lambda dev, values, settings, _base=base_seal.start: _sealer_seal_start_official(
            _base, dev, values, settings
        ),
        project_end=_sealer_seal_project_end,
        preconditions=(
            "Plate seated at this device, device idle, plate unsealed, foil available and advanced. "
            "Run preheat_platen to reach sealing temperature before sealing to avoid a leaky cold seal. "
            "Give --temperature or set it first. Cancellable."
        ),
    )
    actions["preheat_platen"] = StationAction(
        name="preheat_platen",
        description="Preheat the heat-sealer platen toward the target sealing temperature.",
        synchronous=False,
        external=True,
        needs_plate=False,
        cancel="cancel",
        arguments=_sealer_preheat_args,
        start=_sealer_preheat_start,
        result=_sealer_preheat_result,
        project_end=project_end_runtime(
            ("platen_temperature_c", "platen_ready"),
            "Verify platen_temperature_c and platen_ready on {device} after preheat_platen.",
        ),
        preconditions="Device idle and recovered (may run empty or with a plate seated). Cancellable.",
        returns={
            "platen_temperature_c": {"description": "Current platen temperature after preheat", "unit": "°C"},
            "platen_ready": {"description": "Whether the platen reached recommended minimum sealing temperature"},
            "target_temperature_c": {"description": "Target platen temperature requested", "unit": "°C"},
            "elapsed_s": {"description": "Elapsed preheat duration", "unit": "s"},
        },
    )
    actions["advance_foil"] = immediate_action(
        "advance_foil",
        "Advance the roll heat-sealer foil to a fresh clean segment after a jam or cancelled seal.",
        require=_sealer_require_advance_foil,
        apply=_sealer_advance_foil_apply,
        project=_sealer_advance_foil_project,
        preconditions="Device idle, recovered, and foil_remaining_seals > 0.",
        returns={
            "foil_remaining_seals": {"description": "Remaining seal segments on the foil roll"},
            "foil_needs_advance": {"description": "Whether foil advance is still required"},
            "foil_advanced": {"description": "Whether a fresh foil segment is advanced and ready"},
        },
    )
    station = replace(
        base,
        setup=_sealer_setup,
        advance=_sealer_advance,
        job_record=_sealer_job_record,
        job_end=_sealer_job_end,
        stop=_sealer_stop,
        allow_plate_device_external=True,
    )
    return register_official_station(
        station,
        public_state=_sealer_public_state,
        faults=_SEALER_OFFICIAL_FAULTS,
        actions=actions,
    )


# ---------------------------------------------------------------- plate_peeler (official_ops)

def _peeler_setup(session, device):
    dev = session.device_object(device)
    dev.official_ops = True
    return dev


def _peeler_public_state(obj):
    if obj is None:
        tape_peels = _peeler_defaults()
        return preview_state(
            {"plate_id": None, "plate_seal": None},
            {
                "tape_remaining_peels": tape_peels,
                "tape_ready": tape_peels > 0,
                "tape_checked": False,
                "tape_fresh": False,
            },
        )
    return pick(obj.inspect(), _PEELER_STATE_FIELDS)


def _peeler_check_tape_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.check_tape_supply(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)
    return pick(raw, _PEELER_CHECK_FIELDS)


def _peeler_check_tape_project(view, _values, _checks):
    state = view["state"]
    state["tape_checked"] = True
    rem = state.get("tape_remaining_peels")
    if isinstance(rem, int):
        state["tape_ready"] = rem > 0


def _peeler_require_advance_tape(view, _values, checks):
    rem = view["state"].get("tape_remaining_peels")
    if rem == 0:
        reject_official(
            "TapeExhausted",
            f"{view['device']} adhesive peel tape roll is exhausted",
            "replace the peel tape roll",
        )
    elif rem is None:
        checks.append(f"Verify tape_remaining_peels on {view['device']} before advancing tape.")


def _peeler_advance_tape_apply(session, device, _values):
    from labdojo.simulator import plate_devices as pd

    dev = session.device_object(device)
    try:
        raw = dev.advance_tape(now_s=session.workcell.time_s)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)
    return pick(raw, _PEELER_ADVANCE_FIELDS)


def _peeler_advance_tape_project(view, _values, _checks):
    state = view["state"]
    rem = state.get("tape_remaining_peels")
    if isinstance(rem, int):
        rem = max(0, rem - 1)
        state["tape_remaining_peels"] = rem
        state["tape_ready"] = rem > 0
    state["tape_fresh"] = True


def _peeler_peel_require_official(view, _values, checks):
    state = view["state"]
    device = view["device"]
    fresh = state.get("tape_fresh")
    rem = state.get("tape_remaining_peels")
    if fresh is False:
        if rem == 0:
            reject_official(
                "TapeExhausted",
                f"{device} adhesive peel tape roll is exhausted",
                "replace the peel tape roll",
            )
        reject_official(
            "TapeNotFresh",
            f"{device} peel tape segment is not fresh",
            "call advance_tape before peeling",
        )
    elif fresh is None:
        checks.append(f"Verify tape_fresh and tape_remaining_peels on {device} before peeling.")


def _peeler_peel_start_official(base_start, device_obj, values, settings):
    from labdojo.simulator import plate_devices as pd

    try:
        return base_start(device_obj, values, settings)
    except pd.OfficialOpsError as error:
        _translate_plate_official_error(error)


def _peeler_peel_project_end(view, checks):
    mark_seal_unknown(view, checks)
    project_end_runtime(
        ("tape_fresh", "tape_checked"),
        "Verify tape_fresh and tape_checked on {device} after peel.",
    )(view, checks)


def _register_plate_peeler_official():
    base = plate_peeler.STATION
    base_peel = base.actions["peel"]
    actions = dict(base.actions)
    actions["peel"] = replace(
        base_peel,
        cancel="cancel",
        require=chain_requires(_peeler_peel_require_official, base_peel.require),
        start=lambda dev, values, settings, _base=base_peel.start: _peeler_peel_start_official(
            _base, dev, values, settings
        ),
        project_end=_peeler_peel_project_end,
        preconditions=(
            "Plate seated at this device, device idle, plate sealed, and fresh adhesive peel tape advanced "
            "via advance_tape. Cancellable (mid-peel cancel tears the seal)."
        ),
    )
    actions["check_tape_supply"] = immediate_action(
        "check_tape_supply",
        "Inspect the adhesive peel tape roll supply and mark tape_checked.",
        apply=_peeler_check_tape_apply,
        project=_peeler_check_tape_project,
        preconditions="Device idle and recovered.",
        returns={
            "tape_remaining_peels": {"description": "Remaining peel segments on the adhesive tape roll"},
            "tape_ready": {"description": "Whether at least one peel segment remains"},
            "tape_checked": {"description": "Whether the tape supply has been checked"},
        },
    )
    actions["advance_tape"] = immediate_action(
        "advance_tape",
        "Advance a fresh adhesive peel tape segment to the peel head before peeling.",
        require=_peeler_require_advance_tape,
        apply=_peeler_advance_tape_apply,
        project=_peeler_advance_tape_project,
        preconditions="Device idle, recovered, and tape_remaining_peels > 0.",
        returns={
            "tape_remaining_peels": {"description": "Remaining peel segments after advancing"},
            "tape_ready": {"description": "Whether at least one peel segment remains"},
            "tape_fresh": {"description": "Whether a fresh tape segment is now staged at the peel head"},
        },
    )
    station = replace(base, setup=_peeler_setup)
    return register_official_station(
        station,
        public_state=_peeler_public_state,
        faults=_PEELER_OFFICIAL_FAULTS,
        actions=actions,
    )


def register_stage34b1():
    """Register all three Stage 3.4b batch 1 official_ops stations in OPT_IN_MODES."""
    return (
        _register_plate_hotel_official(),
        _register_plate_sealer_official(),
        _register_plate_peeler_official(),
    )


STAGE34B1_STATIONS = register_stage34b1()
