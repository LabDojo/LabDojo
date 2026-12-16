"""三款 PF400 的单板与多板转运。板位始终由 Workcell 持有。"""

from dataclasses import dataclass, field
from functools import partial
from math import isfinite

from labdojo.paths import ROOT
from labdojo.simulator import transport_devices
from labdojo.simulator.device_commands import ValidationError, arg
from labdojo.simulator.run_workcell import Workcell, load_toml

from .. import move_checks
from ..errors import StationFault
from ..units import to_seconds
from . import STATIONS, register
from .common import Station, StationAction, StationTiming, after_move, reject
from .transport_common import require_sbs_footprint


ASSETS = ("pf400_z750", "pf400_z1160", "pf400_ext_z1160")
# configure 写入本设备布局实例的多板 ID 表，只供 arguments 展开多板 --plate 枚举，不进 agent 输出。
PLATE_IDS_PARAMETER = "multi_plate_ids"
FAULTS = {
    "pickup_failed": {
        "description": "The gripper did not pick up the plate. The plate stays at its source port.",
        "fix": "recover <device>, then retry the move",
    },
    "placement_failed": {
        "description": "The plate was not released at the target port. It is still in the gripper.",
        "fix": "recover <device>, then move the plate from its gripper",
    },
}


@dataclass
class Arm:
    cell: Workcell
    gripper: str
    reachable_ports: tuple[str, ...]
    faults: dict[int, str]
    faulted: bool = False
    call_index: int = 0
    fired: dict[int, str] = field(default_factory=dict)


def _catalog(asset):
    entry = load_toml(ROOT / "transport_assets.toml")["instruments"][asset]
    manual = transport_devices.cli_manual(asset)
    return entry | {
        "implementation": "cli_station",
        "states": ["idle", "faulted"],
        "initial_state": "idle",
        "capabilities": ["move_plate"],
        "parameters": {"gripper_capacity": 1},
        "ports": {"gripper": {"accepts": ["microplate_96"], "capacity": 1}},
        "manual": manual | {
            "principle": manual["principle"] + " This simulation transfers the plate along configured direct routes.",
        },
    }


def _fault_plan(device, schedule):
    if not isinstance(schedule, dict):
        raise ValueError(f"{device} requires an indexed PF400 fault schedule")
    result = {}
    for key, fault in schedule.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or key.startswith("0") or not isinstance(fault, str) or fault not in FAULTS):
            raise ValueError(f"Invalid PF400 fault schedule for {device}")
        result[int(key)] = fault
    return result


def _prepare(device, _instance, schedule):
    _fault_plan(device, schedule)


def _configure(device, layout, workflow, _config):
    """Multi-plate sessions expose all session plate IDs in --plate (matching plate_mover)."""
    extra = workflow.get("extra_plates")
    if not extra:
        return None
    ids = [workflow["plate"]["id"], *sorted(entry["id"] for entry in extra)]
    instance = layout["devices"][device]
    instance["parameters"] = {**instance.get("parameters", {}), PLATE_IDS_PARAMETER: ids}
    return None


def _setup(session, device):
    cell = session.workcell
    gripper = f"{device}.gripper"
    routes = [route for route in cell.routes.values() if route["mover"] == device]
    port = cell.ports.get(gripper, {})
    if port.get("device") != device or port.get("asset_port") != "gripper":
        raise ValueError(f"Missing gripper binding for {device}")
    for route in routes:
        source, target = route["source"], route["target"]
        if source != gripper:
            pickup = route.get("pickup_failure_s")
            if type(pickup) not in (int, float) or not isfinite(pickup) or not 0 < pickup <= route["duration_s"]:
                raise ValueError(f"Invalid PF400 pickup failure duration for {source} -> {target}")
            custody = cell.routes.get((source, gripper))
            if custody is None or custody["mover"] != device or custody["duration_s"] > route["duration_s"]:
                raise ValueError(f"Missing or too long PF400 custody route for {source} -> {target}")
    reachable = tuple(sorted({route[end] for route in routes for end in ("source", "target")}))
    schedule = session.evaluator_state()["configuration"].get("faults", {}).get(device, {})
    return Arm(cell, gripper, reachable, _fault_plan(device, schedule))


def _public_state(arm):
    return {
        "state": "faulted" if arm.faulted else "idle",
        "holding": arm.cell.occupant(arm.gripper),
        "reachable_ports": list(arm.reachable_ports),
    }


def _evaluator_state(arm):
    if arm is None:
        return {}
    return {"faults": {str(key): value for key, value in arm.faults.items()},
            "call_index": arm.call_index, "fired": {str(key): value for key, value in arm.fired.items()}}


def _arguments(_device, parameters, plate):
    ids = parameters.get(PLATE_IDS_PARAMETER) if isinstance(parameters, dict) else None
    plate_enum = list(ids) if ids else ([plate["id"]] if plate is not None else None)
    return {
        "plate": arg("string", "plate ID", enum=plate_enum),
        "to": arg("string", "destination port on a direct route from the current port"),
    }


def _plates_of(view):
    return view["plates"] if "plates" in view else [view["plate"]]


def _selected_plate(view, values):
    plates = _plates_of(view)
    requested = values.get("plate")
    if requested is None:
        return plates[0]
    for plate in plates:
        if plate["id"] == requested:
            return plate
    raise ValidationError("plate", "Unknown plate ID",
                          f"use one of {', '.join(plate['id'] for plate in plates)}")


def _selected_plate_id(cell, values):
    requested = values.get("plate")
    return cell.plate.id if requested is None else requested


def _port_occupant(view, port):
    return next((plate["id"] for plate in _plates_of(view) if plate["port"] == port), None)


def _validate(view, values):
    plate = _selected_plate(view, values)
    move_checks.validate_route(view | {"plate": plate}, values["to"])


def _timing(view, values):
    plate = _selected_plate(view, values)
    duration = move_checks.validate_route(view | {"plate": plate}, values["to"])["duration_s"]
    return StationTiming(nominal_s=duration, upper_bound_s=duration)


def _access_flags(devices):
    flags = {}
    for device, record in devices.items():
        if (station := STATIONS.get(record["asset"])) is not None and station.access:
            flags[device] = station.access
    return flags


def _require(view, values, checks):
    plate = _selected_plate(view, values)
    require_sbs_footprint(view, plate)
    device = view["device"]
    target = values["to"]
    source = plate["port"]
    gripper = f"{device}.gripper"
    move_checks.require_move_ready(view | {"plate": plate}, target, checks,
                                   access_flags=_access_flags(view["devices"]))
    if "plates" in view:
        movers = {route["mover"] for route in view["routes"]}
        position_uncertain = any(view["devices"][mover]["state"] == "runtime_check" for mover in movers)
        if not position_uncertain:
            move_checks.require_free_target(_port_occupant(view, target), target, plate["id"])
            if source != gripper:
                held = _port_occupant(view, gripper)
                if held is not None and held != plate["id"]:
                    reject("CommandRejected", f"The gripper of {device} already holds plate {held}",
                           f"move plate {held} off {gripper} first")
        else:
            checks.append("Verify port occupancy before moving the plate.")


def _apply_projected_move(view, plate, source, target):
    ports, devices = view["ports"], view["devices"]
    plate["port"] = target
    for port in (source, target):
        owner = ports[port].get("device")
        if owner is None:
            continue
        state = devices[owner]["public_state"]
        held = plate["id"] if port == target else None
        if "holding" in state:
            state["holding"] = held
        if "plate_id" in state:
            state["plate_id"] = held
        if "plate_seal" in state:
            seal = {True: "sealed", False: "none", None: "runtime_check"}[plate["sealed"]]
            state["plate_seal"] = seal if port == target else None


def _project_plate(view, values):
    plate = _selected_plate(view, values)
    source, target = plate["port"], values["to"]
    if "plates" in view and _port_occupant(view, target) is not None:
        return
    _apply_projected_move(view, plate, source, target)


def _project(view, values, checks):
    plate = _selected_plate(view, values)
    _apply_projected_move(view, plate, plate["port"], values["to"])
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _move(session, arm, target, plate_id=None):
    cell = arm.cell
    pid = cell.plate.id if plate_id is None else plate_id
    source = cell.location if plate_id is None else cell.port_of(pid)
    endpoints = (source, target)
    flags = _access_flags(cell.devices)

    def inspect(owner):
        obj = session.device_object(owner)
        return obj.inspect() if obj is not None else {}

    guarded = move_checks.guard_move_access(cell.ports, endpoints, flags, inspect)
    for _event, _job in (cell.move_plate(target, plate_id=pid) if session.multi_plate else cell.move_plate(target)):
        pass
    after_move(session, guarded)


def _apply(session, device, values):
    arm = session.station_object(device)
    cell = arm.cell
    plate_id = _selected_plate_id(cell, values) if session.multi_plate else None
    pid = cell.plate.id if plate_id is None else plate_id
    source = cell.location if plate_id is None else cell.port_of(pid)
    target = values["to"]
    arm.call_index += 1
    fault = arm.faults.get(arm.call_index)
    # Resuming from the gripper has no pickup, and taking custody has no placement.
    if ((fault == "pickup_failed" and source == arm.gripper)
            or (fault == "placement_failed" and target == arm.gripper)):
        fault = None
    started_at = session.exact_time()
    with session.synchronous_clock():
        if fault == "pickup_failed":
            cell.time_s += cell.routes[source, target]["pickup_failure_s"]
            cell.settle()
        elif fault == "placement_failed":
            if source == arm.gripper:
                cell.time_s += cell.routes[source, target]["duration_s"]
                cell.settle()
            else:
                _move(session, arm, arm.gripper, plate_id)
        else:
            _move(session, arm, target, plate_id)
    here = cell.location if plate_id is None else cell.port_of(pid)
    if fault is None:
        return {"plate": pid, "port": here}
    arm.faulted = True
    arm.fired[arm.call_index] = fault
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started_at), "port": here})
    definition = FAULTS[fault]
    raise StationFault(fault, definition["description"], definition["fix"].replace("<device>", device))


def _recover(session, device):
    session.station_object(device).faulted = False


def _costs(_values):
    return {"actions": 1, "moves": 1}


# Rail and fixed arms share the catalog binding, plate resolution and one kernel custody transition.
plate_mover_catalog = _catalog
move_plate_on_route = _move
selected_plate = _selected_plate
selected_plate_id = _selected_plate_id


for _asset in ASSETS:
    register(Station(
        _asset, explicit_only=True, layout_opt_in=True, settings=(), catalog_entry=partial(_catalog, _asset),
        prepare=_prepare, configure=_configure, setup=_setup, public_state=_public_state,
        evaluator_state=_evaluator_state, faults=FAULTS, recover=_recover,
        actions={"move_plate": StationAction(
            name="move_plate", description="Move the plate along a configured direct route.",
            synchronous=True, category="moves", needs_plate=False, arguments=_arguments,
            # The shared move check orders occupancy before the arm and endpoint faults.
            allow_faulted=True, time_budget_first=True,
            validate=_validate, require=_require, timing=_timing, costs=_costs, apply=_apply,
            preflight_project=_project_plate, project=_project,
            preconditions=("a direct route, no running job, and the arm and both endpoint devices ready. "
                           "Open any endpoint doors, lids, hoods or trays before moving the plate."),
            returns={"plate": {"description": "moved plate ID"}, "port": {"description": "final port"}},
        )},
    ))
