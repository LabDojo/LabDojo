"""Paid, device-scoped transfers for material v2. No model truth in dry runs."""
from __future__ import annotations

from math import isfinite

from labdojo.labworld import deck_layout
from labdojo.labworld.transport import LOCAL_ACTIONS, carriers_enabled, deck_layout_enabled, docking_enabled
from labdojo.simulator.device_commands import ValidationError
from labdojo.simulator.lab_world import DeviceFault, SlotError

from . import unified_world_positions as positions
from .errors import UnsupportedAction
from .units import MAX_TIME_US, to_microseconds, to_seconds

HOTEL_ACTIONS = frozenset(("store_plate", "retrieve_plate"))
EXCHANGE_ACTIONS = frozenset(("load_plate", "unload_plate"))
MOVE_ACTIONS = HOTEL_ACTIONS | EXCHANGE_ACTIONS | LOCAL_ACTIONS | {"move_carrier"}
ACTIONS = MOVE_ACTIONS | {"transfer_liquid", "transfer_batch"}
_HANDOFF = "bench.handoff"


def action_routes(config):
    """Expose the directed routes for each action, keeping single-action bindings intact."""
    if not config:
        return {}
    if "routes_by_action" in config:
        return config["routes_by_action"]
    return {config["action"]: config["routes"]}


def iter_routes(config):
    for action, pairs in action_routes(config).items():
        for src, dst in pairs:
            yield action, src, dst


def _hotel_routes(pairs, fail):
    store = [pair for pair in pairs if pair[0] == _HANDOFF]
    retrieve = [pair for pair in pairs if pair[1] == _HANDOFF]
    if (len(store) + len(retrieve) != len(pairs)
            or {dst for _, dst in store} != {src for src, _ in retrieve}):
        fail("InvalidConfig", f"Each plate_hotel slot needs routes to and from {_HANDOFF}")
    return {"store_plate": store, "retrieve_plate": retrieve}


def binding(asset, parameters, fail):
    """Only host-declared routes have a duration. Missing bindings grant no capability."""
    from labdojo.simulator.world_workcell_station_adapters import WORKCELL_STATION_SPECS
    spec = WORKCELL_STATION_SPECS.get(asset)
    if not spec or not {"routes", "transfer_duration_s", "move_duration_s"}.intersection(parameters):
        return None
    hotel = asset == "plate_hotel"
    if hotel and set(parameters) != {"move_duration_s", "routes"}:
        fail("InvalidConfig", "plate_hotel requires only move_duration_s and routes")
    moves = hotel or "move_plate" in spec.capabilities
    liquids = set(spec.capabilities).intersection(("pipette", "acoustic_transfer", "reagent_dispense"))
    if not moves and not liquids:
        fail("InvalidConfig", f"{asset} does not implement material transfer")
    name, key = ("move_carrier", "move_duration_s") if moves else ("transfer_liquid", "transfer_duration_s")
    seconds = parameters.get(key)
    routes = parameters.get("routes")
    if (type(seconds) not in (int, float) or not 0 < seconds <= MAX_TIME_US / 1_000_000
            or not isfinite(seconds) or to_seconds(to_microseconds(seconds)) != seconds
            or ({"transfer_duration_s", "move_duration_s"} - {key}).intersection(parameters)):
        fail("InvalidConfig", f"{asset} needs one positive {key} in whole microseconds")
    if not isinstance(routes, (tuple, list)) or not routes:
        fail("InvalidConfig", f"{asset} needs at least one route [source_port, target_port]")
    pairs, seen = [], set()
    for route in routes:
        if (not isinstance(route, (tuple, list)) or len(route) != 2 or
                any(type(pid) is not str or not pid or pid.strip() != pid for pid in route)
                or (moves and route[0] == route[1]) or tuple(route) in seen):
            fail("InvalidConfig", f"{asset} has an invalid route")
        seen.add(tuple(route))
        pairs.append(list(route))
    costs = {"actions": 1}
    if moves:
        costs["moves"] = 1
    elif "pipette" in liquids:
        costs["tips"] = 1
    if hotel:
        return {"routes_by_action": _hotel_routes(pairs, fail), "duration_s": seconds, "costs": costs}
    return {"action": name, "duration_s": seconds, "routes": pairs, "costs": costs}


def device_binding(inputs, dev, fail):
    """Keep exchanges opt-in and pinned to a station in the validated ring."""
    from labdojo.labworld.connected import FLEX_STATIONS, R1_EXCHANGES, handoff, installed, station_arm
    from labdojo.labworld.transport import DECK_VERSION, r1_enabled
    from .stations.simready_sbs_stations import LIQUID_HANDLER_R1_ASSETS
    deck = r1_enabled(inputs.layout_id, inputs.task_version) and inputs.task_version >= DECK_VERSION
    if not r1_enabled(inputs.layout_id, inputs.task_version) or dev.asset not in R1_EXCHANGES:
        config = binding(dev.asset, dev.parameters, fail)
        if deck and dev.device_id in FLEX_STATIONS:
            config["entries"] = list(dict.fromkeys(src for src, _ in config["routes"]
                                                  if src.startswith(dev.device_id + ".")))
        return config
    stop = handoff(dev.device_id, inputs.task_version)
    ports = [f"{dev.device_id}.{s}" for s in R1_EXCHANGES[dev.asset][1]]
    params = dev.parameters
    expected = tuple(edge for dst in ports for edge in ((stop, dst), (dst, stop)))
    seconds = params.get("move_duration_s")
    if (dev.device_id != dev.asset or params.get("routes") != expected
            or type(seconds) not in (int, float) or not isfinite(seconds)
            or not 0 < seconds <= MAX_TIME_US / 1_000_000 or to_seconds(to_microseconds(seconds)) != seconds):
        fail("InvalidConfig", f"Invalid station handoff for {dev.device_id}")
    config = {"routes_by_action": {"load_plate": [[stop, dst] for dst in ports],
                                    "unload_plate": [[src, stop] for src in ports]},
              "duration_s": seconds, "costs": {"actions": 1, "moves": 1}}
    if docking_enabled(inputs.layout_id, inputs.task_version):
        arm = station_arm(installed(), dev.device_id)
        if not any(d.device_id == arm and d.asset == "pf400_z750" for d in inputs.devices):
            fail("InvalidConfig", f"Missing station arm for {dev.device_id}")
        config["station_arm"] = arm
    if deck and dev.asset in LIQUID_HANDLER_R1_ASSETS:
        config["entries"] = ports
    return config


def bindings(inputs, port_to_slot, fail):
    if inputs.public_extra_meta.get("material_version") != 2:
        return {}
    result = {}
    for dev in inputs.devices:
        config = device_binding(inputs, dev, fail)
        if config:
            if any(src not in port_to_slot or dst not in port_to_slot for _, src, dst in iter_routes(config)):
                fail("InvalidConfig", f"Unknown route endpoint on {dev.device_id}")
            if "load_plate" in action_routes(config):
                owner = "dock" if docking_enabled(inputs.layout_id, inputs.task_version) else "bay"
                for stop, seat in action_routes(config)["load_plate"]:
                    if (port_to_slot[stop] != (owner, dev.device_id)
                            or port_to_slot[seat] != (dev.device_id, seat.split(".", 1)[1])):
                        fail("InvalidConfig", f"{dev.device_id} only serves its own {owner} and seats")
            if dev.asset == "plate_hotel":
                from labdojo.simulator.world_workcell_station_adapters import WORKCELL_STATION_SPECS
                slots = WORKCELL_STATION_SPECS[dev.asset].slot_formats
                # Validate the resolved physical owner too. A public port can alias another device.
                has_handoff = any(p.port_id == _HANDOFF and p.slot_key == ("bench", "handoff")
                                  for p in inputs.bench_ports)
                if not has_handoff or any(
                    port_to_slot[pid][0] != dev.device_id or port_to_slot[pid][1] not in slots
                    for _, pid in config["routes_by_action"]["store_plate"]
                ):
                    fail("InvalidConfig", f"{dev.device_id} may only serve its own slots via {_HANDOFF}")
            if "entries" in config and deck_layout_enabled(inputs.layout_id, inputs.task_version):
                spec = deck_layout.DECKS.get(dev.asset)
                if not spec or set(config["entries"]) != {f"{dev.device_id}.{s}" for s in spec.defaults}:
                    fail("InvalidConfig", f"Deck sites do not match the installed ports on {dev.device_id}")
                config["placements"] = dict(spec.defaults)
            result[dev.device_id] = config
    if carriers_enabled(inputs.layout_id, inputs.task_version):
        from labdojo.labworld.carrier_setup import assign_fixtures
        assign_fixtures(inputs, result, port_to_slot, fail)
    return result


def batch_action(asset):
    from .stations import registered_for
    return registered_for(asset, opt_in=True).actions["transfer_batch"]


def batch_schema(asset):
    action = batch_action(asset)
    args = action.arguments(asset, {}, None)
    args["transfers"]["description"] = "Non-empty array of [source plate, well, target plate, well, volume_ul]."
    return {"description": action.description, "arguments": args,
            "preconditions": action.preconditions, "synchronous": action.synchronous,
            "budget": ["actions", "tips", "time_s"]}


def deck_view(snapshot, target):
    """A supported direction is not a promise that either plate is ready."""
    from labdojo.labworld.connected import deck_routes
    dev = snapshot["devices"][target]
    ps, config = dev["public_state"], dev["transport"]
    entries = config["entries"]
    slots = {}
    for port in entries:
        slot = snapshot["slots"][port]
        name, cid = slot["slot_id"], slot["occupant"]
        carrier = snapshot["carriers"].get(cid, {})
        confirmed = (slot["confirmed"] and name in ps["confirmed_positions"] and ps["confirmed_positions"][name] == cid
                     and (cid is None or carrier.get("confirmed") and carrier.get("port_id") == port))
        reason = slot["block_reason"]
        if not confirmed:
            reason = reason or "unconfirmed"
        elif carrier.get("sealed"):
            reason = "sealed"
        slots[name] = {"carrier": cid, "confirmed": bool(confirmed), "block_reason": reason,
                       "role": name.split("_")[0] if name.startswith(("source", "target", "destination")) else "plate"}
    routes = (deck_routes(entries) if "transfer_batch" in dev["call_actions"] else
              [pair for pair in config["routes"] if all(p in entries for p in pair)])
    layout = {}
    if "placements" in config:
        layout["layout"] = deck_layout.DECKS[dev["asset"]].public()
        for key, site in config["placements"].items():
            slots[key]["site"] = site
    return {"state": dev["state"], "slots": slots, "entries": entries, "routes": routes, **layout,
            **{k: ps[k] for k in ("shield_open", "consumable_kind", "consumable_remaining") if k in ps}}


def schema(config, action=None):
    if action is None:
        action = config["action"]
    move = action in MOVE_ACTIONS
    fields = ("carrier", "to") if move else ("src_carrier", "src_well", "dst_carrier", "dst_well")
    args = {key: {"type": "string", "required": True} for key in fields}
    routes = action_routes(config)[action]
    description = "Move a carrier on a configured route." if move else "Transfer liquid on a configured route."
    preconditions = "idle device, confirmed carriers and accessible ports"
    if action in HOTEL_ACTIONS:
        description = (f"Store a plate from {_HANDOFF} in a hotel slot." if action == "store_plate"
                       else f"Retrieve a plate from a hotel slot to {_HANDOFF}.")
        description += f" Uses one move and one action in {config['duration_s']} s."
        preconditions = "idle hotel, confirmed plate at the source, accessible ports and free compatible target"
        args["to"]["enum"] = list(dict.fromkeys(dst for _, dst in routes))
    at_dock = action in EXCHANGE_ACTIONS | LOCAL_ACTIONS and any(p.startswith("dock.") for p in routes[0])
    stop = "dock" if at_dock else "bay"
    if action in EXCHANGE_ACTIONS:
        description = (f"Load a plate from the station {stop} into a selected seat." if action == "load_plate"
                       else f"Unload a plate from its seat to this station's {stop}.")
        description += f" Simulated handoff, one move and one action in {config['duration_s']} s."
        preconditions = "idle station, open access, confirmed source, free compatible destination"
        args["to"]["enum"] = list(dict.fromkeys(dst for _, dst in routes))
    if action in LOCAL_ACTIONS:
        description = {
            "pick_item": "Pick the selected item from its rack into the local exchange port.",
            "return_item": "Place the item back in its original rack pocket.",
            "load_item": "Index the item from the exchange port into the configured seat.",
            "unload_item": "Return the indexed item to the exchange port.",
            "load_special": f"Load a dedicated plate from this station's {stop}.",
            "unload_special": f"Move the dedicated plate back to this station's {stop}.",
        }[action]
        preconditions = "matching fixture, accessible endpoints, confirmed source, free compatible target"
        args["to"]["enum"] = list(dict.fromkeys(dst for _, dst in routes))
    if at_dock:
        preconditions += ", station arm idle"
    if not move:
        args.update(volume_ul={"type": "number", "minimum": 1e-6, "required": True},
                    aspirate_height_mm={"type": "number", "minimum": 0.0, "required": False})
    return {
        "description": description,
        "arguments": args, "preconditions": preconditions,
        "synchronous": True, "duration_s": config["duration_s"], "routes": routes,
        "budget": [*config["costs"], "time_s"],
    }


def slot_flags(status):
    """Mutable occupancy fields shared by full snapshots and ring hops."""
    return {"available": bool(status.available), "occupant": status.occupant,
            "confirmed": status.uncertain_carrier is None and not status.blocked,
            "uncertain_carrier": status.uncertain_carrier,
            "blocked": bool(status.blocked), "block_reason": status.block_reason}


def project_exchange_slot(device, slot):
    """Use the same public interlocks for live routes and simulated command batches."""
    if "load_plate" not in action_routes(device.get("transport")):
        return
    view = device["public_state"]
    if not slot["accepts"]:
        # Ordinarily an unspecified list is a wildcard. These are consumables only.
        slot.update(available=False, access_open=False)
        return
    opened = view.get(slot["access_field"]) is True
    if slot["slot_id"] == "odtc_block":
        opened = opened and view.get("odtc_lid_closed") is False
    slot["access_open"] = opened


def carrier_port(state, cid, key):
    from .unified_family_registry import make_exec_err
    carrier = state["carriers"].get(cid)
    if not carrier:
        raise ValidationError(key, f"Unknown carrier {cid!r}", "use list --kind carriers")
    pid = carrier["port_id"]
    if not carrier["confirmed"] or pid is None or state["slots"][pid]["occupant"] != cid:
        raise make_exec_err("CommandRejected", "Unconfirmed carrier", "confirm its position")
    if key != "carrier" and carrier["sealed"]:
        raise make_exec_err("CommandRejected", "Cannot access a sealed carrier", "use an open carrier")
    return pid


def liquid_ports(state, src_carrier, src_well, dst_carrier, dst_well, volume_ul):
    from .unified_family_registry import make_exec_err, resolve_family_carrier_format
    src = carrier_port(state, src_carrier, "src_carrier")
    dst = carrier_port(state, dst_carrier, "dst_carrier")
    for key, cid, well in (("src_well", src_carrier, src_well), ("dst_well", dst_carrier, dst_well)):
        spec = resolve_family_carrier_format(state["carriers"][cid]["format"])
        if well not in spec.well_names:
            raise ValidationError(key, "Unknown well", "check the public carrier format")
        if key == "dst_well" and volume_ul is not None and volume_ul > spec.well_capacity_ul:
            raise ValidationError("volume_ul", "Set volume exceeds well capacity",
                                  f"use at most {spec.well_capacity_ul:g} uL for this carrier")
    if src == dst and src_well == dst_well:
        raise make_exec_err("CommandRejected", "Same origin and destination", "choose different wells")
    return src, dst


def _admit_batch(snapshot, ledger, target, values):
    from labdojo.simulator.world_simready_r1_adapters import SIMREADY_R1_ADAPTER_CLASSES, SimReadyR1AdapterError
    from .unified_family_registry import make_exec_err
    dev = snapshot["devices"][target]
    deck = deck_view(snapshot, target)
    if deck["shield_open"]:
        raise make_exec_err("DoorOpen", f"{target} shield is open", "close_access before transfer_batch")
    try:
        rows, _, tips, _, duration = SIMREADY_R1_ADAPTER_CLASSES[dev["asset"]].plan_transfer_batch(
            device_id=target, remaining=deck["consumable_remaining"], **values)
    except OverflowError:
        raise ValidationError("transfers", "Number out of range", f"use describe {target} transfer_batch") from None
    except SimReadyR1AdapterError as exc:
        if exc.error_id == "InvalidParameter":
            raise ValidationError("transfers", exc.message, f"use describe {target} transfer_batch") from None
        raise make_exec_err(exc.error_id, exc.message, exc.fix) from None
    for row in rows:
        pair = liquid_ports(snapshot, row["src_carrier_id"], row["src_well"], row["dst_carrier_id"],
                            row["dst_well"], row["volume_ul"])
        if list(pair) not in deck["routes"] or any(
                deck["slots"][snapshot["slots"][p]["slot_id"]]["block_reason"] for p in pair):
            raise make_exec_err("CommandRejected", "Inaccessible plates", f"use read {target} deck")
    costs = {"actions": 1, "tips": tips}
    ledger.require_budget(costs)
    ledger.require_time_target(snapshot["time_us"] + to_microseconds(duration))
    return {"costs": costs, "duration_s": duration}, None, None


def _admit(state, ledger, target, action, values):
    from .unified_family_registry import make_exec_err
    dev = state["devices"][target]
    config = dev.get("transport")
    routes = action_routes(config).get(action)
    batch = action == "transfer_batch" and "transfer_batch" in dev["call_actions"]
    if not routes and not batch:
        raise UnsupportedAction("No compatible transfer device", "use describe on the installed device")
    if dev["state"] != "idle":
        error = "DeviceFaulted" if dev["state"] == "faulted" else "DeviceBusy"
        raise make_exec_err(error, f"{target} is unavailable", "wait or recover before retrying")

    if batch:
        return _admit_batch(state, ledger, target, values)
    if action in MOVE_ACTIONS:
        src = carrier_port(state, values["carrier"], "carrier")
        dst, _ = positions.resolve_slot_port(state["slots"], values["to"], "to")
        if action in EXCHANGE_ACTIONS and state["carriers"][values["carrier"]]["format"] != "microplate_96":
            owner = ("This loader" if docking_enabled(state.get("layout_id"), state.get("task_version"))
                     else "The ring bay")
            raise make_exec_err("WrongFormat", f"{owner} accepts microplate_96 only", "check the published ports")
        ports = state["slots"][dst]["accepts"]
        if ports and state["carriers"][values["carrier"]]["format"] not in ports:
            raise make_exec_err("WrongFormat", "Carrier format not accepted", "use a compatible port")
    else:
        src, dst = liquid_ports(state, values["src_carrier"], values["src_well"], values["dst_carrier"],
                                values["dst_well"], values["volume_ul"] if "entries" in config else None)
    if [src, dst] not in routes:
        raise make_exec_err("CommandRejected", f"{target} cannot reach that route", "check the device routes")
    if action in MOVE_ACTIONS and carriers_enabled(state.get("layout_id"), state.get("task_version")):
        from labdojo.labworld.carrier_rules import refusal
        problem = refusal(state, values["carrier"], target, action, src, dst)
        if problem:
            raise make_exec_err("CommandRejected", problem, "check lab stations and list --kind carriers")
        if state["slots"][dst]["occupant"] is not None or not state["slots"][dst]["available"]:
            raise make_exec_err("PositionOccupied", f"{dst} is not free", "choose a free accessible port")
    return admit_ports(state, ledger, config, src, dst)


def admit_ports(state, ledger, config, src, dst):
    """Check both endpoint interlocks and the available budget."""
    from .unified_family_registry import make_exec_err
    for pid in (src, dst):
        port = state["slots"][pid]
        host = state["devices"].get(port["owner"])
        if host and host["state"] != "idle":
            raise make_exec_err("DeviceBusy", f"{pid} unavailable", "wait for its owner to become idle")
        if port["blocked"] or not port["confirmed"] or (port["require_access_open"] and not port["access_open"]):
            raise make_exec_err("CommandRejected", f"{pid} is inaccessible", "check access and position first")
    ledger.require_budget(config["costs"])
    ledger.require_time_target(state["time_us"] + to_microseconds(config["duration_s"]))
    return config, src, dst


def _current_values(snapshot, action, values):
    if action in MOVE_ACTIONS and "to" in values:
        values = {**values, "to": deck_layout.resolve_site(snapshot, values["to"])}
    # Resolve a pocket only after request deduplication. Its occupant changes
    # during pick_item. The client's request identity must survive that move.
    if action != "pick_item":
        return values
    from labdojo.labworld.carrier_rules import resolve_source
    try:
        return {**values, "carrier": resolve_source(snapshot, values["carrier"])}
    except ValueError as exc:
        raise ValidationError("carrier", str(exc), "check list --kind carriers") from None


def execute(session, snapshot, target, action, values):
    values = _current_values(snapshot, action, values)
    admission = _admit(snapshot, session, target, action, values)
    return execute_admitted(session, target, action, values, admission)


def execute_admitted(session, target, action, values, admission):
    from .unified_family_registry import make_exec_err, sanitize_public_payload
    config, src, dst = admission
    us = session.unified_session
    world = us.world
    duration = config["duration_s"]
    before_us = world.time_us
    costs = config["costs"]
    try:
        if action == "transfer_batch":
            costs = {"actions": 1}
            receipt = batch_action(us.device_capabilities[target].asset).apply(session, target, values)
            if receipt["status"] != "completed":
                raise make_exec_err("DeviceFaulted", f"{target} did not complete transfer_batch", "inspect and recover the station")
            costs = config["costs"]
            result = sanitize_public_payload({**receipt["result"],
                                              "status": receipt["status"], "started_s": receipt["started_s"],
                                              "finished_s": receipt["finished_s"]})
        elif action in MOVE_ACTIONS:
            world.move_carrier_timed(values["carrier"], us.port_to_slot[dst], expected_source=us.port_to_slot[src],
                                     transport_id=target, duration_s=duration)
            result = {"carrier": values["carrier"], "from_port": src, "to_port": dst}
        else:
            tx = world.transfer_liquid(
                values["src_carrier"], values["src_well"], values["dst_carrier"], values["dst_well"],
                values["volume_ul"], instrument=target, duration_s=duration,
                aspirate_height_mm=values.get("aspirate_height_mm"),
            )
            result = sanitize_public_payload(tx.inspect())
            if "entries" in config:
                result.update(from_port=src, to_port=dst, started_s=to_seconds(before_us), finished_s=world.time_s)
    except (SlotError, DeviceFault) as exc:
        raise make_exec_err(exc.error_id, exc.message, exc.fix) from None
    except (ValueError, TypeError, KeyError):
        raise ValidationError("arguments", "Invalid transfer", "check the ports, wells and volume") from None
    finally:
        session.sync_unified_time_us(world.time_us)
        # Admission requires a positive duration and reserves every counter.
        # Failure at the destination can roll back custody, never elapsed work.
        if world.time_us > before_us:
            session.charge(costs)
    return {**result, "device": target, "action": action, "duration_s": duration, "time_s": world.time_s}


def project(proj, target, action, values):
    values = _current_values(proj.state, action, values)
    admission = _admit(proj.state, proj, target, action, values)
    return project_admitted(proj, target, action, values, admission)


def project_admitted(proj, target, action, values, admission):
    from . import unified_reader_blank as reader
    from .unified_family_registry import make_exec_err
    config, src, dst = admission
    if action in MOVE_ACTIONS:
        positions.dry_apply_move_carrier(
            proj, values["carrier"], dst, tuple(proj.state["slots"][dst]["slot"]),
            exec_error=make_exec_err, check_device_idle=reader.dry_check_reader_idle,
        )
        # Either endpoint may expose confirmed custody, independently of the mover.
        for port in (src, dst):
            slot = proj.state["slots"][port]
            host = proj.state["devices"].get(slot["owner"])
            view = host["public_state"] if host else {}
            confirmed = view.get("confirmed_positions")
            seat, occupant = slot["slot_id"], slot["occupant"]
            if isinstance(confirmed, dict) and seat in confirmed:
                confirmed[seat] = occupant
                if action in EXCHANGE_ACTIONS:
                    view["occupied_positions"] = {k: v for k, v in confirmed.items() if v}
            # Family adapters can expose a sparse occupancy map alongside
            # either positions or confirmed_positions. Keep its shape intact.
            if action in LOCAL_ACTIONS and isinstance(view.get("occupied_positions"), dict):
                if occupant is None:
                    view["occupied_positions"].pop(seat, None)
                else:
                    view["occupied_positions"][seat] = occupant
    proj.charge(config["costs"])
    proj.advance_us(to_microseconds(config["duration_s"]))
    if action == "transfer_batch":
        view = proj.state["devices"][target]["public_state"]
        tips = config["costs"]["tips"]
        if view["consumable_remaining"] is not None:
            view["consumable_remaining"] -= tips
        view["consumables_used_total"] += tips
        view["batches_completed"] += 1
        view["transfers_completed"] += len(values["transfers"])
        return {"device": target, "action": action, "status": "projected", "duration_s": config["duration_s"],
                "consumables_used": tips, "transfer_count": len(values["transfers"])}
    return {"device": target, "action": action, "status": "projected", "from_port": src, "to_port": dst,
            "duration_s": config["duration_s"], "time_s": proj.state["time_s"]}
