"""Shared material-aware CLI contracts. v1 callers keep their original API."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from math import isfinite

from labdojo.labworld import FULL_LAYOUT_IDS, deck_layout
from labdojo.simulator.device_commands import ValidationError

from . import unified_specialized as specialized
from . import unified_station_ops as station
from . import unified_sample_optics as optics
from . import unified_metered as metered
from .errors import UnsupportedAction, StationFault


def policy(public, scenario, layout, full, fail):
    # Do not reinterpret archived v1 trials. Versioned full-family tasks opt
    # into sampled optics, explicit custody and metered operations together.
    if any(isinstance(obj, Mapping) and "material_version" in obj
           for obj in (scenario, layout, scenario.get("hidden"))):
        fail("InvalidConfig", "material_version is only valid under [public]")
    default = 2 if full and public["version"] >= 2 else 1
    value = public.get("material_version", default)
    if type(value) is not int or value not in (1, 2) or (value == 2 and not full):
        fail("InvalidConfig", "material_version must be 1 or 2, with version 2 requiring unified_full_families")
    if value != default:
        fail("InvalidConfig", "Material v2 requires a new full-family task version and cannot be downgraded")
    from labdojo.labworld.transport import policy as transport_policy
    settings = transport_policy(public, scenario, layout, fail)
    return {"material_version": 2, **settings} if value == 2 else {}


def carrier_optics(spec, hidden, blank, version, fail):
    try:
        return optics.optical_kwargs(spec.carrier_id, spec.format, hidden, blank, version)
    except optics.SampleOpticsConfigError as error:
        fail(error.error_id, error.message, error.fix)


def prepare_world_ports(world, inputs, fail):
    """Bind all hosts, including rack seats, before evaluating the initial deck."""
    from labdojo.labworld.transport import carriers_enabled
    if carriers_enabled(inputs.layout_id, inputs.task_version):
        from labdojo.labworld import carrier_mount
        carrier_mount.check_interfaces(world, fail)
        carrier_mount.install(world)
    port_to_slot = {p.port_id: p.slot_key for p in (*inputs.bench_ports, *inputs.device_ports)}
    slot_to_port = {p.slot_key: p.port_id for p in (*inputs.bench_ports, *inputs.device_ports)}
    bench_accepts = {p.slot_key: p.accepts for p in inputs.bench_ports}
    for sk in world.slot_keys():
        if sk not in slot_to_port:
            pid = f"{sk[0]}.{sk[1]}"
            slot_to_port[sk] = pid
            port_to_slot.setdefault(pid, sk)
    return port_to_slot, slot_to_port, bench_accepts


def seat_initial_carrier(world, adapters, capabilities, carrier, slot):
    """At assembly only, use the station's normal access and custody checks."""
    from labdojo.labworld.connected import R1_EXCHANGES
    from .unified_world_positions import seat_unified_empty_carrier
    host = capabilities.get(slot[0])
    if (host and "transfer_batch" in host.capabilities and "load_plate" in host.capabilities
            and slot[1] in R1_EXCHANGES[host.asset][1] and not adapters[slot[0]].access_open):
        adapter = adapters[slot[0]]
        adapter.open_access()
        try:
            return seat_unified_empty_carrier(world, adapters, carrier, slot)
        finally:
            adapter.close_access()
    seat_unified_empty_carrier(world, adapters, carrier, slot)


def generic_station(asset):
    from .unified_family_registry import WORKCELL_FAMILY_ASSETS, SIMREADY_ACTIVE_ASSETS
    return (asset in WORKCELL_FAMILY_ASSETS and asset not in SIMREADY_ACTIVE_ASSETS and
            asset not in specialized.ASSETS and asset not in ("absorbance_reader", "binder_kbf"))


def schemas(asset, *, transport=None):
    from .unified_family_registry import full_family_device_action_schemas
    if asset in specialized.ASSETS:
        # Direct block sampling is a host transfer. It must not bypass a
        # metered liquid handler and the published reachability constraints.
        actions = specialized.action_schemas(asset)
        actions.pop("sample_well_to_plate", None)
        return _with_costs(asset, actions)
    actions = full_family_device_action_schemas(asset)
    if transport and "placements" in transport and deck_layout.DECKS[asset].movable_sites:
        actions[deck_layout.ACTION] = deck_layout.schema(asset)
    if transport and "entries" in transport and "load_plate" in metered.action_routes(transport):
        actions["transfer_batch"] = metered.batch_schema(asset)
    for action in metered.action_routes(transport):
        actions[action] = metered.schema(transport, action)
        if action == "load_plate" and "placements" in transport:
            # Advertise all candidate addresses. An earlier step in this same
            # batch can change which one resolves to a particular loader route.
            targets = actions[action]["arguments"]["to"]["enum"]
            sites = (f"{owner}.{site}" for owner, slot in (p.split(".", 1) for p in targets)
                     for site in deck_layout.DECKS[asset].choices(slot))
            targets.extend(dict.fromkeys(sites))
    if not generic_station(asset):
        return actions
    from labdojo.simulator.world_workcell_station_adapters import WORKCELL_STATION_SPECS
    actions.pop("start_operation", None)
    if not WORKCELL_STATION_SPECS[asset].access_field:
        for key in ("open_access", "close_access"):
            actions.pop(key, None)
    if spec := station.action_schema(asset):
        actions["start_operation"] = spec
    if asset in ("analytical_balance", "powder_dosing_station"):
        actions["zero_balance"] = {
            "description": "Zero the balance with its shield closed.", "arguments": {},
            "preconditions": "device idle and shield closed", "synchronous": True, "budget": ["actions"],
        }
    return _with_costs(asset, actions)


def _with_costs(asset, actions):
    for name, schema in actions.items():
        if measured(asset, name):
            schema["budget"] = list(costs(asset, name))
    return actions


def parse_family_values(snapshot, schema, supplied):
    from .unified_family_dispatch import normalize_family_call_arguments
    from .request_parse import _json, _json_object

    if snapshot.get("material_version") == 2:
        # Parse nested CLI JSON with the same duplicate-key / finite-value
        # checks as --args. v1 has its own historical coercion rules.
        supplied = dict(supplied)
        for key, spec in schema.get("arguments", {}).items():
            if spec["type"] in ("object", "array") and isinstance(supplied.get(key), str):
                # A v10 layout must already be an object after strict decoding.
                # A string would be parsed a second time by the legacy dispatcher.
                parse = _json_object if key == "placements" else _json
                supplied[key] = parse(supplied[key], key)
    return normalize_family_call_arguments(schema, supplied)


def help_target(snapshot):
    if snapshot.get("material_version") == 2:
        return ("Use world for advance and confirm_carrier_slot. Describe an installed "
                "mover or liquid handler to check routes, durations and resource costs.")
    return "Use 'world' with describe/read/call (move_carrier, confirm_carrier_slot)."


def world_schemas(snapshot, actions):
    if snapshot.get("material_version") == 2:
        return {key: spec for key, spec in actions.items() if key in ("advance", "confirm_carrier_slot")}
    return actions


def verify_world_action(snapshot, action):
    if snapshot.get("material_version") == 2 and action not in ("advance", "confirm_carrier_slot"):
        raise UnsupportedAction("Use a configured mover or liquid handler", "describe the device first")


def _check_json(value):
    if isinstance(value, Mapping):
        for key, sub in value.items():
            if key in {"job_id", "actual_volume_ul", "actual_remove_volume_ul", "hidden_meta", "instrument"}:
                raise ValidationError("arguments", "Reserved device argument", "use the public device schema")
            _check_json(sub)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _check_json(child)
    elif isinstance(value, float) and not isfinite(value):
        raise ValidationError("arguments", "Non-finite arguments are not supported", "use a finite number")


def validate_values(snapshot, target, action, values):
    if snapshot.get("material_version") != 2:
        return action, values
    _check_json(values)
    if target == "world":
        verify_world_action(snapshot, action)
    elif action == deck_layout.ACTION:
        deck_layout.validate(target, snapshot["devices"][target]["asset"], values)
    elif action == "start_operation":
        dev = snapshot["devices"][target]
        if generic_station(dev["asset"]):
            station.operation_kwargs(dev["asset"], values)
        elif "transfer_batch" in dev["call_actions"]:
            # Legacy calls must pass the same schema, interlocks, clock and budget.
            args = dict(values.get("arguments", {}))
            op = args.pop("operation", values.get("operation", "transfer_batch"))
            if op != values.get("operation", op):
                raise ValidationError("operation", "Conflicting operation names", "specify operation once")
            if op == "transfer_batch":
                return op, parse_family_values(snapshot, metered.batch_schema(dev["asset"]), args)
            if op != "reload_consumables":
                raise ValidationError("operation", "Unsupported station operation", "use transfer_batch")
            count = args.get("count")
            if args.keys() - {"count"} or (count is not None and (type(count) is not int or count < 1)):
                raise ValidationError("count", "Invalid reload", "omit arguments or specify a positive integer count")
    return action, values


def require_seated(snapshot, device, kwargs):
    slot = kwargs["slot_id"]
    record = next((s for s in snapshot["slots"].values()
                   if s["owner"] == device and s["slot_id"] == slot), None)
    if not record or not record["confirmed"] or record["blocked"] or not record["occupant"]:
        from .unified_family_registry import make_exec_err
        raise make_exec_err("CarrierMissing", f"A confirmed carrier is required at {device}.{slot}",
                            "seat a compatible carrier first")


def reader_action(snapshot, schema):
    if snapshot.get("material_version") == 2:
        schema.update(description="Measure absorbance on the seated plate at a supported wavelength.",
                      preconditions="reader idle, tray closed, confirmed microplate_96 on tray")
    return schema


def device_options(session, device):
    if device not in session.transport:
        return {}
    plan = session.transport[device]
    deck_info = {"entries": list(plan["entries"])} if "entries" in plan else {}
    if "placements" in plan:
        deck_info["placements"] = dict(session.deck_placements[device])
    if "routes_by_action" in plan:
        routes = {name: [list(pair) for pair in pairs] for name, pairs in plan["routes_by_action"].items()}
        return {**({"station_arm": plan["station_arm"]} if "station_arm" in plan else {}),
                **({"fixture": dict(plan["fixture"])} if "fixture" in plan else {}),
                "transport": {**deck_info, "routes_by_action": routes, "duration_s": plan["duration_s"],
                              "costs": dict(plan["costs"])}}
    return {"transport": {**deck_info, "action": plan["action"], "duration_s": plan["duration_s"],
                          "routes": [list(pair) for pair in plan["routes"]], "costs": dict(plan["costs"])}}


def measured(asset, action):
    return (action in ("measure_uv", "blank_uv", "run_tm_tagg", "run_scan")
            or action == "start_operation" and asset in ("rgb_imager", "cell_imager"))


def costs(asset, action):
    return {"actions": 1, **({"reads": 1} if measured(asset, action) else {})}


def catalog_command(snapshot, env):
    """Resolve discovery aliases only for the full lab. Keep the raw argv for replay."""
    from labdojo.labworld.catalog import parse_query

    if snapshot.get("layout_id") in FULL_LAYOUT_IDS:
        if env.tokens[:2] == ["instrument", "describe"]:
            return "describe", env.tokens[2:], None
        try:
            params = parse_query(env.tokens, layout=snapshot["layout_id"], version=snapshot.get("task_version"))
        except ValueError as exc:
            hint = "use help lab" if env.tokens[:1] == ["lab"] and env.tokens[1:2] in (["path"], ["stations"]) else "use help list"
            raise ValidationError(getattr(exc, "parameter", "arguments"), str(exc), hint) from None
        if params:
            return "list", [], params
    return env.command, env.tokens[1:], None


def state_after(snapshot):
    if snapshot.get("layout_id") not in FULL_LAYOUT_IDS:
        return snapshot
    return {k: deepcopy(snapshot[k]) for k in ("layout_id", "time_s", "sealed", "budget_remaining", "carriers")}


def read_result(snapshot, args):
    """Return only the selected fields in the same public view used for discovery."""
    from . import unified_gridion_monitor as _gm
    from . import unified_family_registry as _fr

    target, fields = args["device"], args.get("fields")
    if target == "world":
        if not fields and snapshot["layout_id"] in FULL_LAYOUT_IDS:
            from labdojo.labworld.catalog import overview
            return overview(snapshot)
        view = {"device": "world", **{k: deepcopy(snapshot[k]) for k in ("world_backend", "unified_world_schema_version", "time_s", "time_us", "families", "locations", "carriers", "slots")}}
        avail = view
    elif snapshot["devices"][target]["asset"] == _gm.GRIDION_ASSET_ID and not _fr.full_families_enabled(snapshot):
        return _gm.gridion_read_view(snapshot, target, fields)
    else:
        view = deepcopy(snapshot["devices"][target])
        if "entries" in view.get("transport", {}) and (not fields or "deck" in fields):
            view["deck"] = metered.deck_view(snapshot, target)
        avail = view["public_state"] | view
    if not fields:
        return view
    for f in fields:
        if f not in avail:
            raise ValidationError("field", f"State field {f!r} is unavailable on {target}", f"use read {target} to list fields")
    return {"device": target, **{f: avail[f] for f in fields}}


def list_result(snapshot, args):
    from labdojo.labworld.catalog import query, CatalogQueryError
    from .unified_world import UNIFIED_WORLD_BACKEND

    if "catalog" in args:
        try:
            return query(snapshot, args["catalog"], scope=snapshot["catalog_scope"])
        except CatalogQueryError as exc:
            raise StationFault(exc.error_id, str(exc), exc.fix) from None
    carriers = [deepcopy(snapshot["carriers"][cid]) for cid in sorted(snapshot["carriers"])]
    available: dict[str, Any] = {
        "world_backend": UNIFIED_WORLD_BACKEND,
        "devices": {d: {k: deepcopy(v[k]) for k in ("asset", "family", "official_ops", "handoff_mode", "state", "slots")} for d, v in sorted(snapshot["devices"].items())},
        "carriers": carriers,
        "plates": [c for c in carriers if c["format"] == "microplate_96" or c.get("kind") == "dedicated_plate"],
        "ports": deepcopy(snapshot["slots"]), "slots": deepcopy(snapshot["slots"]), "locations": deepcopy(snapshot["locations"]),
    }
    if snapshot.get("material_version") == 2:
        for device, entry in available["devices"].items():
            entry["call_actions"] = list(snapshot["devices"][device]["call_actions"])
    kind = args.get("kind")
    if kind:
        available = {"world_backend": UNIFIED_WORLD_BACKEND, kind: available[kind]}
    elif args.get("inventory"):
        available = {"world_backend": UNIFIED_WORLD_BACKEND}
    if args.get("inventory"):
        available["inventory"] = {}
    return available
