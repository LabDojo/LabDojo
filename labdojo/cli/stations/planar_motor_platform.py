"""单板与多板平面磁浮台，格占用与内核板位分开维护。"""

from dataclasses import dataclass, replace
from itertools import product
from math import isclose

from labdojo.simulator import transport_devices
from labdojo.simulator.device_commands import arg

from .. import move_checks
from ..errors import StationFault
from ..units import to_microseconds, to_seconds
from . import OPT_IN_STATIONS, STATIONS, pf400
from .common import StationAction, StationTiming, reject
from .transport_common import TRANSPORT_PARAMETERS, mover_leg_s, mover_travel_s, require_sbs_footprint


ASSET = "planar_motor_platform"
DOCKS = ("dock_load", "dock_reader", "dock_imager")
MOVER_IDS = ("A", "B", "C", "D")
INSTRUMENT_DOCKS = {"dock_reader": "reader.tray", "dock_imager": "imager.nest"}
PF400 = OPT_IN_STATIONS["pf400_z750"]
PF400_MOVE = PF400.actions["move_plate"]
FAULTS = PF400.faults | {
    "mover_stopped": {
        "description": "The mover stopped before its target. A carried plate stays on the mover.",
        "fix": "call <device> recover, then resume with move_plate or move_mover",
    },
}


def tile_name(tile):
    return f"tile_{tile[0]}_{tile[1]}"


def validate_topology(parameters):
    grid = parameters["grid_tiles"]
    if tuple(grid) != TRANSPORT_PARAMETERS["transport.planar.grid_tiles"]["value"]:
        raise ValueError("Planar grid size must be 3 x 3")
    tiles = {tile_name(tile): tile for tile in product(*(range(size) for size in grid))}
    docks, movers, paths = (parameters[name] for name in ("docks", "initial_movers", "paths"))
    if (set(docks) != set(DOCKS) or set(movers) != set(MOVER_IDS)
            or len(movers) != TRANSPORT_PARAMETERS["transport.planar.mover_count"]["value"]):
        raise ValueError("Planar dock or mover IDs do not match the layout design")
    for label, positions in (("docks", docks.values()), ("movers", movers.values())):
        if not set(positions) <= tiles.keys() or len(set(positions)) != len(positions):
            raise ValueError(f"Planar {label} must occupy distinct grid tiles")
    crossing = parameters["crossing"]
    parking = parameters["parking"]
    if (crossing != tile_name(tuple(size // 2 for size in grid)) or crossing in docks.values()
            or not parking or len(set(parking)) != len(parking)
            or not set(parking) <= tiles.keys() - set(docks.values()) - {crossing}):
        raise ValueError("Planar crossing or parking tiles are invalid")
    if set(paths) != set(tiles):
        raise ValueError("Planar paths must cover all grid starts")
    for source, targets in paths.items():
        if set(targets) != tiles.keys() - {source}:
            raise ValueError("Planar paths must cover all distinct grid destinations")
        for target, path in targets.items():
            if (not path or path[0] != source or path[-1] != target or len(set(path)) != len(path)
                    or not set(path) <= tiles.keys()
                    or any(sum(abs(start - end) for start, end in zip(tiles[before], tiles[after])) != 1
                           for before, after in zip(path, path[1:]))):
                raise ValueError(f"Planar path leaves the grid or skips a tile: {source} -> {target}")


@dataclass(kw_only=True)
class Platform(pf400.Arm):
    device: str
    topology: dict
    tiles: dict


def _catalog():
    entry = pf400.plate_mover_catalog(ASSET)
    plate_port = entry["ports"]["gripper"]
    manual = transport_devices.cli_manual("planar_motor_platform_executable")
    return entry | {"manual": manual, "ports": entry["ports"] | {
        name: plate_port for name in (*DOCKS, *(f"mover_{mover}" for mover in MOVER_IDS))
    }}


def _fault_plan(device, schedule):
    if not isinstance(schedule, dict):
        raise ValueError(f"{device} requires an indexed planar fault schedule")
    result = {}
    for key, fault in schedule.items():
        if (not isinstance(key, str) or not key.isascii() or not key.isdecimal()
                or key.startswith("0") or not isinstance(fault, str) or fault not in FAULTS):
            raise ValueError(f"Invalid planar fault schedule for {device}")
        result[int(key)] = fault
    return result


def _prepare(device, _instance, schedule):
    _fault_plan(device, schedule)


def drive_edges(device):
    docks = [f"{device}.{dock}" for dock in DOCKS]
    for source, target in product(docks, repeat=2):
        if source != target:
            yield source, target
    for dock, mover in product(docks, MOVER_IDS):
        port = f"{device}.mover_{mover}"
        yield dock, port
        yield port, dock


def handoff_edges(device):
    gripper = f"{device}.gripper"
    for dock, instrument in INSTRUMENT_DOCKS.items():
        dock = f"{device}.{dock}"
        yield from ((dock, instrument), (instrument, dock), (dock, gripper), (gripper, dock),
                    (instrument, gripper), (gripper, instrument))


def _setup(session, device):
    cell = session.workcell
    parameters = cell.devices[device]["parameters"]
    validate_topology(parameters)
    routes = {ends: route for ends, route in cell.routes.items() if route["mover"] == device}
    drive, handoff = set(drive_edges(device)), set(handoff_edges(device))
    if set(routes) != drive | handoff:
        raise ValueError(f"Incomplete planar drive or handoff routes for {device}")
    if any(not isclose(routes[edge]["duration_s"], mover_leg_s()) for edge in drive):
        raise ValueError(f"Invalid planar drive kernel leg duration for {device}")
    gripper = f"{device}.gripper"
    for source, target in handoff:
        if source != gripper:
            route = routes[source, target]
            pickup = route.get("pickup_failure_s")
            if (type(pickup) not in (float, int) or not 0 < pickup <= route["duration_s"]
                    or routes[source, gripper]["duration_s"] > route["duration_s"]):
                raise ValueError(f"Invalid planar PF400 pickup phase for {source} -> {target}")
    for port in ("gripper", *DOCKS, *(f"mover_{mover}" for mover in MOVER_IDS)):
        binding = cell.ports[f"{device}.{port}"]
        if binding.get("device") != device or binding.get("asset_port") != port:
            raise ValueError(f"Invalid planar port binding for {device}.{port}")
    tiles = dict(parameters["initial_movers"])
    docks = parameters["docks"]
    empty_docks = {f"{device}.{dock}" for dock in docks if docks[dock] not in tiles.values()}
    initial_ports = {cell.port_of(pid) for pid in cell.plate_ids()} if session.multi_plate else {cell.location}
    if initial_ports & empty_docks:
        raise ValueError(f"The initial planar plate dock has no mover for {device}")
    schedule = session.evaluator_state()["configuration"].get("faults", {}).get(device, {})
    topology = {key: parameters[key] for key in ("grid_tiles", "crossing", "parking", "docks", "paths")}
    return Platform(cell, gripper, tuple(sorted({port for ends in handoff for port in ends})),
                    _fault_plan(device, schedule), device=device, topology=topology, tiles=tiles)


def _plates_of(view):
    return view["plates"] if "plates" in view else [view["plate"]]


def _port_occupant(view, port):
    return next((plate["id"] for plate in _plates_of(view) if plate["port"] == port), None)


def _access_flags(devices):
    flags = {}
    for device, record in devices.items():
        if (station := STATIONS.get(record["asset"])) is not None and station.access:
            flags[device] = station.access
    return flags


def _dock_at(docks, tile):
    return next((dock for dock, position in docks.items() if position == tile), None)


def _mover_state(device, docks, mover, tile, occupant_of):
    dock = _dock_at(docks, tile)
    plate_id = occupant_of(f"{device}.mover_{mover}")
    if plate_id is None and dock:
        plate_id = occupant_of(f"{device}.{dock}")
    return {"tile": tile, "dock": dock, "plate": plate_id}


def _public_movers(platform):
    occupant = platform.cell.occupant
    return {mover: _mover_state(platform.device, platform.topology["docks"], mover, tile, occupant)
            for mover, tile in platform.tiles.items()}


def _public_state(platform):
    return PF400.public_state(platform) | {"movers": _public_movers(platform), "topology": platform.topology}


def _dock_port(device, port):
    return next((dock for dock in DOCKS if port == f"{device}.{dock}"), None)


def _loaded_mover(movers, plate_id=None):
    if plate_id is None:
        return next((mover for mover, status in movers.items() if status["plate"]), None)
    return next((mover for mover, status in movers.items() if status["plate"] == plate_id), None)


def _validate_move_plate(view, values):
    plate = pf400.selected_plate(view, values)
    device, source, target = view["device"], plate["port"], values["to"]
    docks = [f"{device}.{dock}" for dock in DOCKS]
    allowed = {end for start, end in handoff_edges(device) if start == source}
    if source in docks or source in (f"{device}.mover_{mover}" for mover in MOVER_IDS):
        allowed.update(docks)
    move_checks.validate_move_destination(sorted(allowed), target, view["ports"], plate["format"])


def _mover_arguments(_device, parameters, _plate):
    return {"mover": arg("string", "empty mover ID", enum=list(MOVER_IDS)),
            "to": arg("string", "tile name or dock name", enum=sorted((*parameters["paths"], *DOCKS)))}


def _drive_plan(view, mover, destination):
    parameters = view["parameters"]
    tile = parameters["docks"].get(destination, destination)
    source = view["state"]["movers"][mover]["tile"]
    path = [source] if source == tile else parameters["paths"][source][tile]
    return path, _dock_at(parameters["docks"], tile)


def _drive_dock(device, source, target):
    if _dock_port(device, source) or source in (f"{device}.mover_{mover}" for mover in MOVER_IDS):
        return _dock_port(device, target)
    return None


def _drive_timing(view, mover, target):
    path = _drive_plan(view, mover, target)[0] if mover is not None else ()
    duration = mover_travel_s(len(path) - 1) if path else 0.
    if view["state"]["state"] == "runtime_check":
        parameters = view["parameters"]
        tile = parameters["docks"].get(target, target)
        furthest = max(len(targets[tile]) - 1 for targets in parameters["paths"].values() if tile in targets)
        return StationTiming(nominal_s=duration, upper_bound_s=mover_travel_s(furthest))
    return StationTiming(nominal_s=duration, upper_bound_s=duration)


def _plate_timing(view, values):
    plate = pf400.selected_plate(view, values)
    if dock := _drive_dock(view["device"], plate["port"], values["to"]):
        return _drive_timing(view, _loaded_mover(view["state"]["movers"], plate["id"]), dock)
    return PF400_MOVE.timing(view, values)


def _empty_timing(view, values):
    return _drive_timing(view, values["mover"], values["to"])


def _occupant(movers, tile, *, except_mover=None):
    return next((mover for mover, status in movers.items()
                 if mover != except_mover and status["tile"] == tile), None)


def _require_drive(view, mover, destination, *, empty):
    movers = view["state"]["movers"]
    if empty and (plate := movers[mover]["plate"]):
        reject("CommandRejected", f"Mover {mover} carries {plate}", "use move_plate")
    path, dock = _drive_plan(view, mover, destination)
    if len(path) == 1:
        reject("CommandRejected", f"Mover {mover} is already at {dock or destination}",
               "continue without moving it")
    if dock and (occupied := _occupant(movers, path[-1], except_mover=mover)):
        reject("CommandRejected", f"Dock {dock} is occupied by mover {occupied}",
               f"move mover {occupied} away first")
    for tile in path[1:]:
        if blocker := _occupant(movers, tile, except_mover=mover):
            coordinates = tuple(map(int, tile.split("_")[1:]))
            reject("CommandRejected", f"Mover {blocker} blocks the path at tile {coordinates}",
                   f"move mover {blocker} to a free tile first")


def _require_plate(view, values, checks):
    plate = pf400.selected_plate(view, values)
    require_sbs_footprint(view, plate)
    device, source, target = view["device"], plate["port"], values["to"]
    dock = _drive_dock(device, source, target)
    if dock is not None:
        # Driving a loaded mover does not use the PF400 handoff arm, so a plate held in the
        # handoff gripper after a failed placement must not deadlock driving another mover away.
        move_checks.require_move_ready(view | {"plate": plate}, target, checks,
                                       access_flags=_access_flags(view["devices"]))
        if view["state"]["state"] == "runtime_check":
            checks.append("Verify the mover and dock occupancy.")
            return
        if "plates" in view:
            movers = {route["mover"] for route in view["routes"]}
            position_uncertain = any(view["devices"][mover]["state"] == "runtime_check" for mover in movers)
            if position_uncertain:
                checks.append("Verify port occupancy before moving the plate.")
            else:
                move_checks.require_free_target(_port_occupant(view, target), target, plate["id"])
        mover = _loaded_mover(view["state"]["movers"], plate["id"])
        if mover is None:
            reject("CommandRejected", f"No mover carries {plate['id']}",
                   f"inspect {device} mover positions before moving the plate")
        _require_drive(view, mover, dock, empty=False)
        return

    PF400_MOVE.require(view, values, checks)
    if view["state"]["state"] == "runtime_check":
        checks.append("Verify the mover and dock occupancy.")
        return
    if dock := _dock_port(device, target):
        carrier = _occupant(view["state"]["movers"], view["parameters"]["docks"][dock])
        if not carrier:
            reject("CommandRejected", f"No mover at {dock}",
                   f"call {device} move_mover --mover M --to {dock}")
        carried = view["state"]["movers"][carrier].get("plate")
        if carried is not None and carried != plate["id"]:
            reject("CommandRejected", f"Mover {carrier} at {dock} already carries {carried}",
                   f"move plate {carried} off mover {carrier} first")


def _require_empty(view, values, checks):
    state = view["state"]["state"]
    move_checks.require_not_faulted(view["device"], state)
    if state == "runtime_check":
        checks.extend((f"Verify whether {view['device']} needs recovery.", "Verify the mover and dock occupancy."))
        return
    _require_drive(view, values["mover"], values["to"], empty=True)


def _project_movers(view, *, mover=None, tile=None):
    device, movers, docks = view["device"], view["state"]["movers"], view["parameters"]["docks"]
    occupant = lambda port: _port_occupant(view, port)
    for name, status in movers.items():
        movers[name] = _mover_state(device, docks, name, tile if name == mover else status["tile"], occupant)
    view["state"]["holding"] = occupant(f"{device}.gripper")


def _project_plate(view, values):
    plate = pf400.selected_plate(view, values)
    dock = _drive_dock(view["device"], plate["port"], values["to"])
    mover = _loaded_mover(view["state"]["movers"], plate["id"]) if dock else None
    PF400_MOVE.preflight_project(view, values)
    moved = plate["port"] == values["to"]
    _project_movers(view, mover=mover if moved else None,
                    tile=view["parameters"]["docks"].get(dock) if moved else None)


def _project_empty(view, values):
    mover, target = values["mover"], values["to"]
    path, _dock = _drive_plan(view, mover, target)
    _project_movers(view, mover=mover, tile=path[-1])


def _mark_unknown(view, checks):
    view["state"]["state"] = "runtime_check"
    checks.append("Verify the plate position.")


def _dry_plate(view, values, checks):
    _project_plate(view, values)
    _mark_unknown(view, checks)


def _dry_empty(view, values, checks):
    _project_empty(view, values)
    _mark_unknown(view, checks)


def _advance(cell, seconds):
    if seconds > 0:
        cell.time_s += seconds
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


def _drive(session, platform, mover, target, fault, *, loaded, plate_id=None):
    cell = platform.cell
    origin = platform.tiles[mover]
    docks = platform.topology["docks"]
    destination = docks.get(target, target)
    path = platform.topology["paths"][origin][destination]
    legs = len(path) - 1
    stopped = fault == "mover_stopped"
    steps = int(legs * TRANSPORT_PARAMETERS["transport.mover.stop_fraction"]["value"]) if stopped else legs
    elapsed = mover_travel_s(steps, stopped=stopped)
    port = f"{platform.device}.mover_{mover}" if stopped else f"{platform.device}.{target}"
    source = (cell.location if plate_id is None else cell.port_of(plate_id)) if loaded else None
    route = cell.routes[source, port] if loaded and source != port else None
    with session.synchronous_clock(duration_s=elapsed):
        if loaded:
            _advance(cell, elapsed - route["duration_s"] if route else elapsed)
            if route:
                if plate_id is None:
                    pf400.move_plate_on_route(session, platform, port)
                else:
                    pf400.move_plate_on_route(session, platform, port, plate_id)
        else:
            _advance_empty(session, elapsed)
        platform.tiles[mover] = path[steps]
    return fault if stopped else None


def _handoff(session, platform, target, fault, plate_id=None):
    cell, gripper = platform.cell, platform.gripper
    source = cell.location if plate_id is None else cell.port_of(plate_id)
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
                pf400.move_plate_on_route(session, platform, gripper)
            else:
                pf400.move_plate_on_route(session, platform, gripper, plate_id)
        elif plate_id is None:
            pf400.move_plate_on_route(session, platform, target)
        else:
            pf400.move_plate_on_route(session, platform, target, plate_id)
    return fault


def _next_fault(platform):
    platform.call_index += 1
    return platform.faults.get(platform.call_index)


def _raise_fault(session, platform, fault, started_at, *, mover=None, loaded=True, plate_id=None):
    platform.faulted = True
    platform.fired[platform.call_index] = fault
    here = platform.cell.location if plate_id is None else platform.cell.port_of(plate_id)
    session.side_effects({"elapsed_s": to_seconds(session.exact_time() - started_at), "port": here})
    definition = FAULTS[fault]
    message, fix = definition["description"], definition["fix"].replace("<device>", platform.device)
    if fault == "mover_stopped":
        message = f"Mover {mover} stopped before its target."
        if loaded:
            message += " The plate is on the mover."
        fix = f"call {platform.device} recover, then {'move the plate' if loaded else 'move the empty mover'}"
    raise StationFault(fault, message, fix)


def _apply_plate(session, device, values):
    platform = session.station_object(device)
    cell = platform.cell
    plate_id = pf400.selected_plate_id(cell, values) if session.multi_plate else None
    pid = cell.plate.id if plate_id is None else plate_id
    source = cell.location if plate_id is None else cell.port_of(pid)
    target, started_at = values["to"], session.exact_time()
    fault = _next_fault(platform)
    mover = _loaded_mover(_public_movers(platform), pid)
    if target_dock := _drive_dock(device, source, target):
        fault = _drive(session, platform, mover, target_dock, fault, loaded=True, plate_id=plate_id)
    elif plate_id is None:
        fault = _handoff(session, platform, target, fault)
    else:
        fault = _handoff(session, platform, target, fault, plate_id)
    if fault:
        _raise_fault(session, platform, fault, started_at, mover=mover, plate_id=plate_id)
    here = cell.location if plate_id is None else cell.port_of(pid)
    return {"plate": pid, "port": here}


def _apply_empty(session, device, values):
    platform = session.station_object(device)
    started_at = session.exact_time()
    mover = values["mover"]
    fault = _drive(session, platform, mover, values["to"], _next_fault(platform), loaded=False)
    if fault:
        _raise_fault(session, platform, fault, started_at, mover=mover, loaded=False)
    return {"movers": _public_movers(platform)}


STATION = replace(
    PF400, asset=ASSET, catalog_entry=_catalog, prepare=_prepare, setup=_setup, public_state=_public_state,
    faults=FAULTS, actions={
        "move_plate": replace(
            PF400_MOVE, description="Drive the loaded mover to a dock or hand the plate between a dock and its instrument.",
            validate=_validate_move_plate, require=_require_plate, timing=_plate_timing, apply=_apply_plate,
            preflight_project=_project_plate, project=_dry_plate,
            preconditions="The fixed path and destination dock are free, or the handoff dock has a mover. "
                          "No running job, the platform and endpoint devices are ready, and instrument gates are open.",
        ),
        "move_mover": StationAction(
            name="move_mover", description="Drive an empty mover to a tile or dock along its fixed path.",
            synchronous=True, needs_plate=False, arguments=_mover_arguments, time_budget_first=True,
            require=_require_empty, timing=_empty_timing, costs=lambda _values: {"actions": 1}, apply=_apply_empty,
            preflight_project=_project_empty, project=_dry_empty,
            preconditions="The platform is ready, the mover is empty, and the fixed path and dock are free.",
            returns={"movers": {"description": "Tiles, docks and plate custody for all movers."}},
        ),
    },
)
