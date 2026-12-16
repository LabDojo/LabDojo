"""执行导轨滑车与标准 PF400 的单板转运。"""

from dataclasses import dataclass, field, replace
from math import isclose, isfinite

from labdojo.simulator.run_workcell import Workcell

from .. import move_checks
from ..errors import StationFault
from ..units import to_seconds
from . import OPT_IN_STATIONS, pf400
from .common import StationTiming
from .transport_common import TRANSPORT_PARAMETERS, rail_stroke_mm, rail_travel_s


PF400_STATION = OPT_IN_STATIONS["pf400_z750"]
PF400_MOVE = PF400_STATION.actions["move_plate"]
FAULTS = PF400_STATION.faults | {
    "carriage_stalled": {
        "description": "The carriage stopped on the rail. The plate is still in the gripper.",
        "fix": "call <device> recover, then move the plate from <device>.gripper",
    },
}


@dataclass
class RailArm:
    cell: Workcell
    gripper: str
    stations: dict[str, float]
    faults: dict[int, str]
    carriage_mm: float = 0.0
    faulted: bool = False
    call_index: int = 0
    fired: dict[int, str] = field(default_factory=dict)


def validate_stations(stations):
    """The carriage origin is the lower end of the rail stroke."""
    stroke = rail_stroke_mm()
    if (not isinstance(stations, dict) or not stations
            or any(type(mm) not in (int, float) or not isfinite(mm) or not 0 <= mm <= stroke
                   for mm in stations.values())):
        raise ValueError(f"Rail station coordinates must be within the rail stroke (0 to {stroke:g} mm)")


def _fault_plan(device, schedule):
    if not isinstance(schedule, dict):
        raise ValueError(f"{device} requires an indexed rail fault schedule")
    result = {}
    for key, fault in schedule.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or key.startswith("0") or not isinstance(fault, str) or fault not in FAULTS):
            raise ValueError(f"Invalid rail fault schedule for {device}")
        result[int(key)] = fault
    return result


def _prepare(device, instance, schedule):
    validate_stations(instance.get("parameters", {}).get("stations"))
    _fault_plan(device, schedule)


def _setup(session, device):
    cell = session.workcell
    gripper = f"{device}.gripper"
    stations = session.station_parameters()[device]["stations"]
    port = cell.ports.get(gripper, {})
    if port.get("device") != device or port.get("asset_port") != "gripper":
        raise ValueError(f"Missing gripper binding for {device}")
    if gripper in stations or not stations.keys() <= cell.ports.keys():
        raise ValueError(f"Invalid rail station ports for {device}")
    routes = {ends: route for ends, route in cell.routes.items() if route["mover"] == device}
    for port in stations:
        pick = routes.get((port, gripper), {})
        place = routes.get((gripper, port), {})
        failure = pick.get("pickup_failure_s")
        if not place or type(failure) not in (int, float) or not 0 < failure <= pick["duration_s"]:
            raise ValueError(f"Missing or invalid rail handoff route for {port}")
    for (source, target), route in routes.items():
        if (source != gripper and source not in stations) or (target != gripper and target not in stations):
            raise ValueError(f"Missing rail station for {source} -> {target}")
        if gripper not in (source, target):
            duration = (routes[source, gripper]["duration_s"] + rail_travel_s(stations[source], stations[target])
                        + routes[gripper, target]["duration_s"])
            if not isclose(route["duration_s"], duration):
                raise ValueError(f"Invalid rail route duration for {source} -> {target}")
    schedule = session.evaluator_state()["configuration"].get("faults", {}).get(device, {})
    return RailArm(cell, gripper, stations, _fault_plan(device, schedule))


def _public_state(arm):
    return {
        "state": "faulted" if arm.faulted else "idle",
        "carriage_mm": arm.carriage_mm,
        "holding": arm.cell.occupant(arm.gripper),
        "stations": dict(arm.stations),
    }


def _move_duration(route, stations, current_mm):
    # An ordinary route already includes the loaded leg. A placement from the
    # gripper has only the arm leg in the layout, so its approach is loaded.
    station = route["source"] if route["source"] in stations else route["target"]
    return rail_travel_s(current_mm, stations[station]) + route["duration_s"]


def _timing(view, values):
    plate = pf400.selected_plate(view, values)
    route = move_checks.validate_route(view | {"plate": plate}, values["to"])
    state = view["state"]
    duration = _move_duration(route, state["stations"], state["carriage_mm"])
    return StationTiming(nominal_s=duration, upper_bound_s=duration)


def _project(view, values, checks):
    state = view["state"]
    plate = pf400.selected_plate(view, values)
    source, target = plate["port"], values["to"]
    state["carriage_mm"] = state["stations"].get(target, state["stations"].get(source))
    PF400_MOVE.project(view, values, checks)


def _advance(cell, duration):
    if duration:
        cell.time_s += duration
        cell.settle()


def _drive(arm, target_mm):
    _advance(arm.cell, rail_travel_s(arm.carriage_mm, target_mm))
    arm.carriage_mm = target_mm


def _move_route(session, arm, target, plate_id):
    if plate_id is None:
        pf400.move_plate_on_route(session, arm, target)
    else:
        pf400.move_plate_on_route(session, arm, target, plate_id)


def _transfer(session, arm, source, target, fault, plate_id=None):
    cell = arm.cell
    if source != arm.gripper:
        _drive(arm, arm.stations[source])
        if fault == "pickup_failed":
            _advance(cell, cell.routes[source, arm.gripper]["pickup_failure_s"])
            return fault
        _move_route(session, arm, arm.gripper, plate_id)
    if target == arm.gripper:
        return None
    target_mm = arm.stations[target]
    if fault == "carriage_stalled" and arm.carriage_mm != target_mm:
        fraction = TRANSPORT_PARAMETERS["transport.rail.stall_fraction"]["value"]
        _drive(arm, arm.carriage_mm + (target_mm - arm.carriage_mm) * fraction)
        return fault
    _drive(arm, target_mm)
    if fault == "placement_failed":
        _advance(cell, cell.routes[arm.gripper, target]["duration_s"])
        return fault
    _move_route(session, arm, target, plate_id)
    return None


def _apply(session, device, values):
    arm = session.station_object(device)
    cell = arm.cell
    plate_id = pf400.selected_plate_id(cell, values) if session.multi_plate else None
    pid = cell.plate.id if plate_id is None else plate_id
    source = cell.location if plate_id is None else cell.port_of(pid)
    target = values["to"]
    duration = _move_duration(cell.routes[source, target], arm.stations, arm.carriage_mm)
    started_at = session.exact_time()
    with session.synchronous_clock(duration_s=duration):
        arm.call_index += 1
        scheduled = arm.faults.get(arm.call_index)
        fault = (_transfer(session, arm, source, target, scheduled) if plate_id is None
                 else _transfer(session, arm, source, target, scheduled, plate_id))
    here = cell.location if plate_id is None else cell.port_of(pid)
    if fault is None:
        return {"plate": pid, "port": here}
    arm.faulted = True
    arm.fired[arm.call_index] = fault
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started_at), "port": here})
    definition = FAULTS[fault]
    raise StationFault(fault, definition["description"], definition["fix"].replace("<device>", device))


STATION = replace(
    PF400_STATION, asset="rail_arm", catalog_entry=lambda: pf400.plate_mover_catalog("rail_arm"),
    prepare=_prepare, setup=_setup, public_state=_public_state, faults=FAULTS,
    actions={"move_plate": replace(
        PF400_MOVE, description="Move the plate between stations or continue with a plate already in the gripper.",
        timing=_timing, apply=_apply, project=_project,
    )},
)
