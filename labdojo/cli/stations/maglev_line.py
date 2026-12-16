"""单板与多板的顺时针磁浮环线。Workcell 持有板位，适配器只保存动子格和故障状态。"""

from dataclasses import dataclass, field, replace
from itertools import permutations
from math import isclose

from labdojo.simulator import transport_devices
from labdojo.simulator.device_commands import arg
from labdojo.simulator.run_workcell import Workcell

from .. import move_checks
from ..errors import StationFault
from ..units import to_microseconds, to_seconds
from . import OPT_IN_STATIONS, pf400
from .common import StationAction, StationTiming, reject
from .transport_common import TRANSPORT_PARAMETERS, mover_leg_s, mover_travel_s, require_sbs_footprint


ASSET = "maglev_line"
DOCKS = ("hotel", "flex", "mda4s", "ksA", "ksB", "manual", "centrifuge", "lionheart", "xpeel", "readerA", "readerB")
ARMS = ("h", "m1", "m2", "m3", "m4", "m5", "m6", "m7")
PORTS = ("mover", *(f"dock_{name}" for name in DOCKS), *(f"gripper_{arm}" for arm in ARMS))
PF400 = OPT_IN_STATIONS["pf400_z750"]
PF400_MOVE = PF400.actions["move_plate"]
FAULTS = PF400.faults | {
    "mover_stopped": {
        "description": "The mover stopped before its target. A carried plate stays on the mover.",
        "fix": "call <device> recover, then move the plate or empty mover",
    },
}


@dataclass
class Line:
    cell: Workcell
    device: str
    topology: dict
    tile: str
    faults: dict[int, str]
    faulted: bool = False
    call_index: int = 0
    fired: dict[int, str] = field(default_factory=dict)


def _dock_at(topology, tile):
    return next((name for name, dock in topology["docks"].items() if dock["tile"] == tile), None)


def drive_path(topology, source, target):
    """Return inclusive tile names, using at most one clockwise lap."""
    docks, lane = topology["docks"], topology["outer_lane"]
    start = docks.get(_dock_at(topology, source))
    end = docks.get(target)
    destination = end["tile"] if end else target
    if source == destination:
        return [source]
    first = lane.index(start["approach"] if start else source)
    last = lane.index(end["approach"] if end else destination)
    count = (last - first) % len(lane)
    return ([source] if start else []) + [
        lane[(first + step) % len(lane)] for step in range(count + 1)
    ] + ([destination] if end else [])


def drive_edges(device, topology):
    docks = [f"{device}.{name}" for name in topology["docks"]]
    yield from permutations(docks, 2)
    for dock in docks:
        yield dock, f"{device}.mover"
        yield f"{device}.mover", dock


def handoffs(device, topology):
    """Each instrument has exactly one dock and shares its arm's custody port."""
    for name, dock in topology["docks"].items():
        if instrument := dock.get("instrument"):
            yield name, (f"{device}.{name}", instrument, f"{device}.gripper_{dock['arm']}")


def handoff_edges(device, topology):
    for _, ports in handoffs(device, topology):
        yield from permutations(ports, 2)


def _catalog():
    entry = pf400.plate_mover_catalog(ASSET)
    return entry | {
        "manual": transport_devices.cli_manual("maglev_line_executable"),
        "ports": {name: entry["ports"]["gripper"] for name in PORTS},
    }


def _fault_plan(device, schedule):
    if not isinstance(schedule, dict):
        raise ValueError(f"{device} requires an indexed maglev fault schedule")
    result = {}
    for key, fault in schedule.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or key.startswith("0") or not isinstance(fault, str) or fault not in FAULTS):
            raise ValueError(f"Invalid maglev fault schedule for {device}")
        result[int(key)] = fault
    return result


def _prepare(device, _instance, schedule):
    _fault_plan(device, schedule)


def _setup(session, device):
    cell = session.workcell
    topology = cell.devices[device]["parameters"]
    expected_ports = {"mover", *topology["docks"], *(f"gripper_{arm}" for arm in topology["arms"])}
    if expected_ports != set(PORTS):
        raise ValueError(f"Incomplete maglev dock or arm bindings for {device}")
    for port in expected_ports:
        binding = cell.ports.get(f"{device}.{port}", {})
        if binding.get("device") != device or binding.get("asset_port") != port:
            raise ValueError(f"Invalid maglev port binding for {device}.{port}")

    lane, docks = topology["outer_lane"], topology["docks"]
    dock_tiles = {dock["tile"] for dock in docks.values()}
    initial = topology["initial_dock"]
    if (len(set(lane)) != len(lane) or not lane or dock_tiles.intersection(lane)
            or len(dock_tiles) != len(docks) or initial not in docks
            or any(dock["approach"] not in lane or dock.get("arm") not in (None, *topology["arms"])
                   or (dock.get("instrument") and not dock.get("arm")) for dock in docks.values())):
        raise ValueError(f"Invalid maglev topology for {device}")
    initial_ports = {cell.port_of(pid) for pid in cell.plate_ids()} if session.multi_plate else {cell.location}
    for dock in docks:
        if f"{device}.{dock}" in initial_ports and dock != initial:
            raise ValueError(f"The initial maglev plate dock has no mover for {device}")

    routes = {ends: route for ends, route in cell.routes.items() if route["mover"] == device}
    drive = set(drive_edges(device, topology))
    if set(routes) != drive | set(handoff_edges(device, topology)):
        raise ValueError(f"Incomplete maglev drive or handoff routes for {device}")
    if any(not isclose(routes[edge]["duration_s"], mover_leg_s()) for edge in drive):
        raise ValueError(f"Invalid maglev drive kernel leg duration for {device}")
    for _, (dock, instrument, grip) in handoffs(device, topology):
        for source, target in ((dock, instrument), (instrument, dock), (dock, grip), (instrument, grip)):
            route = routes[source, target]
            pickup = route.get("pickup_failure_s")
            if (type(pickup) not in (int, float) or not 0 < pickup <= route["duration_s"]
                    or routes[source, grip]["duration_s"] > route["duration_s"]):
                raise ValueError(f"Invalid maglev PF400 pickup phase for {source} -> {target}")

    schedule = session.evaluator_state()["configuration"].get("faults", {}).get(device, {})
    return Line(cell, device, topology, docks[initial]["tile"], _fault_plan(device, schedule))


def _plates_of(view):
    return view["plates"] if "plates" in view else [view["plate"]]


def _port_occupant(view, port):
    return next((plate["id"] for plate in _plates_of(view) if plate["port"] == port), None)


def _mover_state(device, topology, tile, occupant_of):
    dock = _dock_at(topology, tile)
    plate_id = occupant_of(f"{device}.mover")
    if plate_id is None and dock:
        plate_id = occupant_of(f"{device}.{dock}")
    return {"tile": tile, "dock": dock, "plate": plate_id}


def _holding(device, topology, occupant_of):
    return {arm: occupant_of(f"{device}.gripper_{arm}") for arm in topology["arms"]}


def _public_state(line):
    occupant = line.cell.occupant
    return {
        "state": "faulted" if line.faulted else "idle",
        "mover": _mover_state(line.device, line.topology, line.tile, occupant),
        "holding": _holding(line.device, line.topology, occupant),
    }


def _dock_port(device, topology, port):
    prefix = f"{device}."
    name = port.removeprefix(prefix)
    return name if port.startswith(prefix) and name in topology["docks"] else None


def _drive_source(device, topology, port):
    return port == f"{device}.mover" or _dock_port(device, topology, port) is not None


def _drive_target(device, topology, source, target):
    return _dock_port(device, topology, target) if _drive_source(device, topology, source) else None


def _handoff_for(device, topology, source, target):
    return next(((dock, ports[2]) for dock, ports in handoffs(device, topology)
                 if source != target and source in ports and target in ports), None)


def _validate_plate(view, values):
    plate = pf400.selected_plate(view, values)
    device, topology = view["device"], view["parameters"]
    source, target = plate["port"], values["to"]
    allowed = {end for start, end in handoff_edges(device, topology) if start == source}
    if _drive_source(device, topology, source):
        allowed.update(f"{device}.{name}" for name in topology["docks"])
    move_checks.validate_move_destination(sorted(allowed), target, view["ports"], plate["format"])


def _empty_arguments(_device, topology, _plate):
    return {"to": arg("string", "outer-lane tile or dock name",
                      enum=[*topology["outer_lane"], *topology["docks"]])}


def _drive_timing(view, target):
    topology = view["parameters"]
    path = drive_path(topology, view["state"]["mover"]["tile"], target)
    nominal = mover_travel_s(len(path) - 1)
    if view["state"]["state"] == "runtime_check":
        return StationTiming(nominal_s=nominal, upper_bound_s=mover_travel_s(len(topology["outer_lane"]) + 1))
    return StationTiming(nominal_s=nominal, upper_bound_s=nominal)


def _plate_timing(view, values):
    plate = pf400.selected_plate(view, values)
    if dock := _drive_target(view["device"], view["parameters"], plate["port"], values["to"]):
        return _drive_timing(view, dock)
    return PF400_MOVE.timing(view, values)


def _empty_timing(view, values):
    return _drive_timing(view, values["to"])


def _require_drive(view, target, *, empty):
    mover = view["state"]["mover"]
    if empty and mover["plate"]:
        reject("CommandRejected", f"Mover carries {mover['plate']}", "use move_plate")
    if len(drive_path(view["parameters"], mover["tile"], target)) == 1:
        reject("CommandRejected", f"Mover is already at {target}", "continue without moving it")


def _require_plate(view, values, checks):
    require_sbs_footprint(view, pf400.selected_plate(view, values))
    PF400_MOVE.require(view, values, checks)
    if view["state"]["state"] == "runtime_check":
        checks.append("Verify the mover's position and plate custody.")
        return
    plate = pf400.selected_plate(view, values)
    device, topology, source, target = view["device"], view["parameters"], plate["port"], values["to"]
    if dock := _drive_target(device, topology, source, target):
        carried = view["state"]["mover"].get("plate")
        if carried != plate["id"]:
            reject("CommandRejected", f"Mover does not carry {plate['id']}",
                   f"inspect {device} mover position and plate custody")
        _require_drive(view, dock, empty=False)
    else:
        dock, gripper = _handoff_for(device, topology, source, target)
        if view["state"]["mover"]["dock"] != dock:
            reject("CommandRejected", f"No mover at {dock}", f"call {device} move_mover --to {dock}")
        if target == f"{device}.{dock}":
            carried = view["state"]["mover"].get("plate")
            if carried is not None and carried != plate["id"]:
                reject("CommandRejected", f"Mover at {dock} already carries {carried}",
                       f"move plate {carried} off the mover first")
        if "plates" in view and source != gripper:
            held = _port_occupant(view, gripper)
            if held is not None and held != plate["id"]:
                reject("CommandRejected", f"Arm gripper {gripper} already holds plate {held}",
                       f"move plate {held} off {gripper} first")


def _require_empty(view, values, checks):
    state = view["state"]["state"]
    move_checks.require_not_faulted(view["device"], state)
    if state == "runtime_check":
        checks.extend((f"Verify whether {view['device']} needs recovery.", "Verify the mover is empty and can depart."))
        return
    _require_drive(view, values["to"], empty=True)


def _project(view, tile):
    device, topology = view["device"], view["parameters"]
    occupant = lambda port: _port_occupant(view, port)
    view["state"]["mover"] = _mover_state(device, topology, tile, occupant)
    view["state"]["holding"] = _holding(device, topology, occupant)


def _project_plate(view, values):
    plate = pf400.selected_plate(view, values)
    topology = view["parameters"]
    dock = _drive_target(view["device"], topology, plate["port"], values["to"])
    PF400_MOVE.preflight_project(view, values)
    moved = plate["port"] == values["to"]
    tile = topology["docks"][dock]["tile"] if dock and moved else view["state"]["mover"]["tile"]
    _project(view, tile)


def _project_empty(view, values):
    path = drive_path(view["parameters"], view["state"]["mover"]["tile"], values["to"])
    _project(view, path[-1])


def _dry_plate(view, values, checks):
    _project_plate(view, values)
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _dry_empty(view, values, checks):
    _project_empty(view, values)
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _advance(cell, elapsed):
    if elapsed > 0:
        cell.time_s += elapsed
        cell.settle()


def _advance_empty(session, elapsed):
    cell = session.workcell
    end_s = cell.time_s + elapsed
    end_us = to_microseconds(end_s)
    last_due = max(
        (job.due_at for job in session.jobs.values() if job.status == "running" and job.due_at <= end_us),
        default=None,
    )
    if last_due is not None:
        session.advance_to(max(session.exact_time(), last_due))
    # Keep the native end time for the remaining travel, unless settlement already reached it.
    if cell.time_s < end_s:
        cell.time_s = end_s
        cell.settle()


def _drive(session, line, target, fault, *, loaded, plate_id=None):
    path = drive_path(line.topology, line.tile, target)
    stopped = fault == "mover_stopped"
    legs = len(path) - 1
    steps = int(legs * TRANSPORT_PARAMETERS["transport.mover.stop_fraction"]["value"]) if stopped else legs
    elapsed = mover_travel_s(steps, stopped=stopped)
    cell = line.cell
    port = f"{line.device}.{'mover' if stopped else target}"
    source = (cell.location if plate_id is None else cell.port_of(plate_id)) if loaded else None
    route = cell.routes[source, port] if loaded and source != port else None
    with session.synchronous_clock(duration_s=elapsed):
        if loaded:
            _advance(cell, elapsed - route["duration_s"] if route else elapsed)
            if route:
                if plate_id is None:
                    pf400.move_plate_on_route(session, line, port)
                else:
                    pf400.move_plate_on_route(session, line, port, plate_id)
        else:
            _advance_empty(session, elapsed)
        line.tile = path[steps]
    return fault if stopped else None


def _handoff(session, line, target, fault, plate_id=None):
    cell = line.cell
    source = cell.location if plate_id is None else cell.port_of(plate_id)
    _, gripper = _handoff_for(line.device, line.topology, source, target)
    route = cell.routes[source, target]
    if ((fault == "pickup_failed" and source == gripper)
            or (fault == "placement_failed" and target == gripper) or fault == "mover_stopped"):
        fault = None
    with session.synchronous_clock(duration_s=route["duration_s"]):
        if fault == "pickup_failed":
            _advance(cell, route["pickup_failure_s"])
        elif fault == "placement_failed":
            if source == gripper:
                _advance(cell, route["duration_s"])
            elif plate_id is None:
                pf400.move_plate_on_route(session, line, gripper)
            else:
                pf400.move_plate_on_route(session, line, gripper, plate_id)
        elif plate_id is None:
            pf400.move_plate_on_route(session, line, target)
        else:
            pf400.move_plate_on_route(session, line, target, plate_id)
    return fault


def _execute(session, device, target, *, loaded, plate_id=None):
    line = session.station_object(device)
    cell = line.cell
    started = session.exact_time()
    line.call_index += 1
    fault = line.faults.get(line.call_index)
    source = (cell.location if plate_id is None else cell.port_of(plate_id)) if loaded else None
    dock = _drive_target(device, line.topology, source, target) if loaded else target
    if dock:
        fault = _drive(session, line, dock, fault, loaded=loaded, plate_id=plate_id)
    elif plate_id is None:
        fault = _handoff(session, line, target, fault)
    else:
        fault = _handoff(session, line, target, fault, plate_id)
    if fault is None:
        return
    line.faulted = True
    line.fired[line.call_index] = fault
    here = cell.location if plate_id is None else cell.port_of(plate_id)
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started), "port": here})
    definition = FAULTS[fault]
    message, fix = definition["description"], definition["fix"].replace("<device>", device)
    if fault == "mover_stopped":
        message = "Mover stopped before its target." + (" The plate is on the mover." if loaded else "")
        fix = f"call {device} recover, then {'move the plate' if loaded else 'move the empty mover'}"
    raise StationFault(fault, message, fix)


def _apply_plate(session, device, values):
    cell = session.workcell
    plate_id = pf400.selected_plate_id(cell, values) if session.multi_plate else None
    pid = cell.plate.id if plate_id is None else plate_id
    _execute(session, device, values["to"], loaded=True, plate_id=plate_id)
    here = cell.location if plate_id is None else cell.port_of(pid)
    return {"plate": pid, "port": here}


def _apply_empty(session, device, values):
    _execute(session, device, values["to"], loaded=False)
    return {"mover": _public_state(session.station_object(device))["mover"]}


STATION = replace(
    PF400, asset=ASSET, catalog_entry=_catalog, prepare=_prepare, setup=_setup, public_state=_public_state,
    faults=FAULTS, actions={
        "move_plate": replace(
            PF400_MOVE, description="Drive the loaded mover clockwise to a dock or hand off at that dock.",
            validate=_validate_plate, require=_require_plate, timing=_plate_timing, apply=_apply_plate,
            preflight_project=_project_plate, project=_dry_plate,
            preconditions="The mover is at the handoff dock, or carries the plate for driving. "
                          "No running job, the line and endpoint devices are ready, and instrument gates are open.",
        ),
        "move_mover": StationAction(
            name="move_mover", description="Drive the single empty mover clockwise to an outer-lane tile or dock.",
            synchronous=True, needs_plate=False, arguments=_empty_arguments, time_budget_first=True,
            require=_require_empty, timing=_empty_timing, costs=lambda _values: {"actions": 1}, apply=_apply_empty,
            preflight_project=_project_empty, project=_dry_empty,
            preconditions="The line is ready, the mover is empty, and the destination differs from its current position.",
            returns={"mover": {"description": "Tile, dock and plate custody of the mover."}},
        ),
    },
)
