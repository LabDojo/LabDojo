"""describe --instance 实例投影表与辅助函数（从 labdojo.cli.core 拆出）。

本模块承载全部 _INSTANCE_* 投影表、_project_* / _instance_* 辅助函数与 _describe_instance。
为了在零循环导入的前提下完全兼容既有测试对 labdojo.cli.core.<symbol> 的 monkeypatch，
所有跨模块与内部引用均通过薄门面 _core_attr / _resolve 动态解析，且不修改本模块全局绑定。
"""

from collections.abc import Mapping
from math import isfinite
import re
import sys

from . import devices, visibility
from . import instance_tables as _instance_tables
from .instance_mermade import (
    mermade_command_specs, project_mermade_instance_status, project_mermade_settings,
    project_mermade_status as _project_mermade_status,
)
from .instance_sample_handling import project_sample_handling_status
from .instance_tables import (
    _INSTANCE_ANALYTICAL_POSITIONS, _INSTANCE_ARM_STATE_TYPES, _INSTANCE_BATCH_COMMANDS,
    _INSTANCE_BATCH_OPT_IN_ASSETS, _INSTANCE_BATCH_R_COMMANDS, _INSTANCE_BIACORE_FLOW_CELLS,
    _INSTANCE_CULTURE_NUMBER_FIELDS, _INSTANCE_DNA_ACCESS, _INSTANCE_DNA_COMMANDS,
    _INSTANCE_FIXED_ARMS, _INSTANCE_HOTEL_SLOTS, _INSTANCE_LIQUID_HANDLER_COMMANDS,
    _INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS, _INSTANCE_LOADED_POSITIONS, _INSTANCE_MAGLEV_PLATFORMS,
    _INSTANCE_MULTICHANNEL_CHANNELS, _INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY, _INSTANCE_NUCLEIC_SETTINGS,
    _INSTANCE_OPTICAL_COMMANDS, _INSTANCE_OPTICAL_SETTINGS, _INSTANCE_PLATE_STATE_TYPES,
    _INSTANCE_STATE_FIELDS, _INSTANCE_STATE_TYPES, _INSTANCE_STOREX_ASSETS,
    _INSTANCE_STOREX_SLOTS, _INSTANCE_TRANSPORT_ARMS, _INSTANCE_TRAY_POSITIONS,
    _INSTANCE_TRAY_STATE_TYPES, _INSTANCE_WEIGHING_ACTIONS, _INSTANCE_WEIGHING_COMMANDS,
    _INSTANCE_WELL_RE,
)


def _core_attr(name):
    mod = sys.modules.get("labdojo.cli.core")
    if mod is None:
        from . import core as mod
    return getattr(mod, name)


def _resolve(name):
    orig = _ORIGINALS.get(name)
    mod = sys.modules.get("labdojo.cli.core")
    if mod is not None and hasattr(mod, name):
        from_core = getattr(mod, name)
        if from_core is not orig:
            return from_core
    local = globals()[name]
    if local is not orig:
        return local
    if hasattr(_instance_tables, name):
        from_tables = getattr(_instance_tables, name)
        if from_tables is not orig:
            return from_tables
    return local


def _project_mover_entry(entry, valid_tiles, valid_docks):
    if not isinstance(entry, Mapping):
        return None
    tile = entry.get("tile")
    dock = entry.get("dock")
    plate = entry.get("plate")
    if (type(tile) is not str or tile not in valid_tiles
            or not (dock is None or (type(dock) is str and dock in valid_docks))
            or type(plate) not in (str, type(None))):
        return None
    return {"tile": tile, "dock": dock, "plate": plate}


def _project_planar_topology(raw_topo, params):
    if not isinstance(raw_topo, Mapping):
        return None
    valid_tiles = set(params["paths"])
    valid_docks = set(params["docks"])
    grid = raw_topo.get("grid_tiles")
    crossing = raw_topo.get("crossing")
    parking = raw_topo.get("parking")
    docks = raw_topo.get("docks")
    paths = raw_topo.get("paths")
    if (not isinstance(grid, list) or len(grid) != 2 or any(type(v) is not int for v in grid)
            or type(crossing) is not str or crossing not in valid_tiles
            or not isinstance(parking, list) or any(type(t) is not str or t not in valid_tiles for t in parking)
            or not isinstance(docks, Mapping) or set(docks) != valid_docks
            or any(type(t) is not str or t not in valid_tiles for t in docks.values())
            or not isinstance(paths, Mapping) or set(paths) != valid_tiles):
        return None
    projected_paths = {}
    for src, targets in params["paths"].items():
        raw_targets = paths.get(src)
        if not isinstance(raw_targets, Mapping) or set(raw_targets) != set(targets):
            return None
        projected_targets = {}
        for dst in targets:
            steps = raw_targets.get(dst)
            if not isinstance(steps, list) or any(type(t) is not str or t not in valid_tiles for t in steps):
                return None
            projected_targets[dst] = list(steps)
        projected_paths[src] = projected_targets
    return {
        "grid_tiles": list(grid),
        "crossing": crossing,
        "parking": list(parking),
        "docks": {name: docks[name] for name in params["docks"]},
        "paths": projected_paths,
    }


def _project_nucleic_manual(asset, definitions):
    setting_names = _resolve('_INSTANCE_NUCLEIC_SETTINGS')[asset]
    arguments = definitions["set"]["arguments"]
    set_arguments = {key: arguments[key] for key in setting_names if key in arguments}
    excluded = "factor" if asset == "microvolume_uv" else "threshold_rfu"
    for name, schema in definitions.items():
        if name == "set":
            continue
        definitions[name] = schema | {
            field: {key: spec for key, spec in schema[field].items() if key != excluded}
            for field in ("arguments", "returns")
        }
    if asset == "qpcr_cycler" and "protocol" in set_arguments:
        set_arguments["protocol"] = {
            key: value for key, value in set_arguments["protocol"].items() if key != "default"
        }
    definitions["set"] = definitions["set"] | {"arguments": set_arguments}
    return {name: {key: spec[key] for key in ("type", "unit") if key in spec}
            for name, spec in set_arguments.items()}


def _project_multichannel_manual(asset, session, description, definitions):
    if not session.multi_plate or "transfer" not in definitions:
        return
    purpose, transfer_description, arg_descriptions = _resolve('_INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY')[asset]
    description["purpose"] = purpose
    schema = definitions["transfer"]
    arguments = {
        key: (spec | {"description": arg_descriptions[key]} if key in arg_descriptions else spec)
        for key, spec in schema["arguments"].items()
    }
    definitions["transfer"] = schema | {"description": transfer_description, "arguments": arguments}


def _project_multichannel_status(asset, raw_state, public_state):
    tips = raw_state.get("tips_remaining")
    if type(tips) is int and tips >= 0:
        public_state["tips_remaining"] = tips
    channels = raw_state.get("mounted_channels")
    limit = _resolve('_INSTANCE_MULTICHANNEL_CHANNELS')[asset]
    if (type(channels) is list
            and all(type(channel) is int and 1 <= channel <= limit for channel in channels)
            and len(set(channels)) == len(channels)):
        public_state["mounted_channels"] = list(channels)


def _project_synthetic_assay_status(raw_state, public_state):
    progress = raw_state.get("assay_progress")
    if isinstance(progress, Mapping):
        projected = {
            key: progress[key]
            for key in ("stages_completed", "diagnostics_remaining")
            if type(progress.get(key)) is int and progress[key] >= 0
        }
        if len(projected) == 2:
            public_state["assay_progress"] = projected


def _instance_enum(value, choices):
    return type(value) is str and value in choices


def _instance_nonnegative_number(value):
    return (type(value) is int or type(value) is float and isfinite(value)) and value >= 0


def _instance_count(value):
    return type(value) is int and value >= 0


def _project_fragment_status(raw, state, gels):
    if "gel" in raw and (raw["gel"] is None or _resolve('_instance_enum')(raw["gel"], gels)):
        state["gel"] = raw["gel"]
    if "gel_installed_s" in raw and (
        raw["gel_installed_s"] is None or _resolve('_instance_nonnegative_number')(raw["gel_installed_s"])
    ):
        state["gel_installed_s"] = raw["gel_installed_s"]
    if type(raw.get("conditioned")) is bool:
        state["conditioned"] = raw["conditioned"]
    for key in ("gel_remaining", "array_injections", "array_injections_max", "buffer_remaining", "marker_plate_remaining"):
        if _resolve('_instance_count')(raw.get(key)):
            state[key] = raw[key]


def _project_qubit_status(raw, state, assays):
    calibrations = raw.get("calibrations")
    if not isinstance(calibrations, Mapping):
        return
    records = {}
    for assay in assays:
        record = calibrations.get(assay)
        if not isinstance(record, Mapping) or type(record.get("calibrated")) is not bool:
            continue
        if "calibrated_s" in record:
            when = record["calibrated_s"]
            if when is None or _resolve('_instance_nonnegative_number')(when):
                records[assay] = {"calibrated": record["calibrated"], "calibrated_s": when}
    state["calibrations"] = records


def _project_seqstudio_plan(plan, plate_ids, arguments):
    if not isinstance(plan, Mapping):
        return None
    if not (_resolve('_instance_enum')(plan.get("plate_id"), plate_ids)
            and _resolve('_instance_enum')(plan.get("module"), arguments["module"]["enum"])
            and _resolve('_instance_enum')(plan.get("preparation"), arguments["preparation"]["enum"])
            and _resolve('_instance_nonnegative_number')(plan.get("started_s"))
            and _resolve('_instance_count')(plan.get("groups_started"))
            and _resolve('_instance_count')(plan.get("groups_completed"))):
        return None
    groups = plan.get("groups")
    if (type(groups) is not list or not groups
            or any(type(group) is not list or not group
                   or any(type(well) is not str or not re.fullmatch(r"[A-H](?:[1-9]|1[0-2])", well)
                          for well in group)
                   for group in groups)):
        return None
    if not 0 <= plan["groups_completed"] <= plan["groups_started"] <= len(groups):
        return None
    return {key: plan[key] for key in ("plate_id", "module", "preparation", "started_s",
                                       "groups_started", "groups_completed")} | {
        "groups": [list(group) for group in groups],
    }


def _project_seqstudio_status(raw, state, plate_ids, jobs, arguments):
    cartridge = raw.get("cartridge")
    if "cartridge" in raw and cartridge is None:
        state["cartridge"] = None
    elif (isinstance(cartridge, Mapping) and _resolve('_instance_nonnegative_number')(cartridge.get("installed_s"))
          and _resolve('_instance_nonnegative_number')(cartridge.get("expires_s")) and _resolve('_instance_count')(cartridge.get("remaining"))):
        state["cartridge"] = {key: cartridge[key] for key in ("installed_s", "expires_s", "remaining")}
    septa = raw.get("septa_plates")
    if type(septa) is list and all(_resolve('_instance_enum')(plate, plate_ids) for plate in septa):
        state["septa_plates"] = list(septa)
    plans = raw.get("sequence_jobs")
    if isinstance(plans, Mapping):
        state["sequence_jobs"] = {
            job: plan for job in jobs if (plan := _resolve('_project_seqstudio_plan')(plans.get(job), plate_ids, arguments)) is not None
        }


def _project_dna_status(session, device, asset, raw, jobs, definitions):
    plate_ids = session.workcell.plate_ids()
    access = _resolve('_INSTANCE_DNA_ACCESS')[asset]
    states = ("idle", "reading") if asset == "qubit_flex" else ("idle", "running", "faulted")
    state = {}
    if _resolve('_instance_enum')(raw.get("device_id"), (device,)):
        state["device_id"] = device
    if _resolve('_instance_enum')(raw.get("state"), states):
        state["state"] = raw["state"]
    for key, choices in (("plate_id", plate_ids), ("plate_seal", ("none", "sealed"))):
        if key in raw and (raw[key] is None or _resolve('_instance_enum')(raw[key], choices)):
            state[key] = raw[key]
    if type(raw.get(access)) is bool:
        state[access] = raw[access]
    if asset == "agilent_5400":
        _resolve('_project_fragment_status')(raw, state, definitions["install_gel"]["arguments"]["gel"]["enum"])
    elif asset == "qubit_flex":
        _resolve('_project_qubit_status')(raw, state, definitions["set"]["arguments"]["assay"]["enum"])
    else:
        _resolve('_project_seqstudio_status')(raw, state, plate_ids, jobs, definitions["run"]["arguments"])
    return state


def _project_storex_status(session, device, status, definitions, temperature_spec):
    raw = status["public_state"] if isinstance(status["public_state"], Mapping) else {}
    slots = definitions["store"]["arguments"]["slot"]["enum"]
    plate_ids = session.workcell.plate_ids()
    public = {}
    if _resolve('_instance_enum')(raw.get("device_id"), (device,)):
        public["device_id"] = device
    if _resolve('_instance_enum')(raw.get("state"), ("idle", "running", "faulted")):
        public["state"] = raw["state"]
    for key, choices in (("plate_id", plate_ids), ("plate_seal", ("none", "sealed"))):
        if key in raw and (raw[key] is None or _resolve('_instance_enum')(raw[key], choices)):
            public[key] = raw[key]
    for key in ("auto_gate_open", "transfer_gate_open", "climate_alarm_active"):
        if type(raw.get(key)) is bool:
            public[key] = raw[key]
    displayed = raw.get("displayed_temperature_c")
    if type(displayed) in (int, float) and isfinite(displayed):
        public["displayed_temperature_c"] = displayed
    if isinstance(occupancy := raw.get("slots"), Mapping):
        public["slots"] = {
            slot: occupancy[slot] for slot in slots
            if slot in occupancy and (occupancy[slot] is None or _resolve('_instance_enum')(occupancy[slot], plate_ids))
        }
    if isinstance(timestamps := raw.get("stored_since_s"), Mapping):
        public["stored_since_s"] = {
            slot: timestamps[slot] for slot, plate in public.get("slots", {}).items()
            if plate is not None and _resolve('_instance_nonnegative_number')(timestamps.get(slot))
        }
    port = raw.get("transfer_port")
    if type(port) is str:
        binding = session.workcell.ports.get(port, {})
        if binding.get("device") == device and binding.get("asset_port") == "transfer_station":
            public["transfer_port"] = port

    active = session.active_job(device)
    transfer = raw.get("transfer_job")
    if "transfer_job" in raw and transfer is None:
        public["transfer_job"] = None
    elif (isinstance(transfer, Mapping) and active is not None
          and _resolve('_instance_enum')(transfer.get("job"), (active.handle,))
          and _resolve('_instance_enum')(transfer.get("slot"), slots)
          and _resolve('_instance_enum')(transfer.get("plate_id"), plate_ids)):
        public["transfer_job"] = {key: transfer[key] for key in ("job", "slot", "plate_id")}

    selected = {}
    current = status["settings"]
    if isinstance(current, Mapping):
        value = current.get("temperature")
        if ((type(value) is int or type(value) is float and isfinite(value))
                and temperature_spec["minimum"] <= value <= temperature_spec["maximum"]):
            selected["temperature"] = value
    return {
        "device": device, "asset": session.workcell.devices[device]["asset"], "time_s": session.time_s,
        "state": public.get("state"), "public_state": public, "settings": selected,
        "jobs": [job.handle for job in session.jobs.values() if job.device == device],
        "active_job": None if active is None else {"job": active.handle, "status": "running"},
    }


def _project_liquid_handler_mix(value, mix_spec, volume_spec):
    if not isinstance(value, Mapping) or value.keys() != {"volume", "repetitions"}:
        return None
    volume, repetitions = value["volume"], value["repetitions"]
    if not (type(volume) is int or type(volume) is float and isfinite(volume)):
        return None
    if not volume_spec["minimum"] <= volume <= volume_spec["maximum"]:
        return None
    if type(repetitions) is not int:
        return None
    if not mix_spec["repetitions_minimum"] <= repetitions <= mix_spec["repetitions_maximum"]:
        return None
    return {"volume": volume, "repetitions": repetitions}


def _project_pending_dispense(raw):
    pending = raw.get("pending_dispense")
    if not isinstance(pending, Mapping):
        return None
    stage = pending.get("stage")
    target_well = pending.get("target_well")
    nominal_tip_ul = pending.get("nominal_tip_ul")
    if (type(stage) is str and bool(stage.strip())
            and type(target_well) is str and bool(_resolve('_INSTANCE_WELL_RE').fullmatch(target_well))
            and (type(nominal_tip_ul) is int or type(nominal_tip_ul) is float and isfinite(nominal_tip_ul))
            and nominal_tip_ul >= 0):
        return {"stage": stage, "target_well": target_well, "nominal_tip_ul": nominal_tip_ul}
    return None


def _project_liquid_handler_status(session, device, status, mix_spec, volume_spec, *, staged):
    raw = status["public_state"] if isinstance(status["public_state"], Mapping) else {}
    public = {}
    if _resolve('_instance_enum')(raw.get("state"), ("idle", "running", "faulted")):
        public["state"] = raw["state"]
    if type(raw.get("tip_mounted")) is bool:
        public["tip_mounted"] = raw["tip_mounted"]
    if staged and (pending := _resolve('_project_pending_dispense')(raw)) is not None:
        public["pending_dispense"] = pending
    selected = {}
    current = status["settings"]
    if isinstance(current, Mapping) and "mix" in current:
        projected_mix = _resolve('_project_liquid_handler_mix')(current["mix"], mix_spec, volume_spec)
        if projected_mix is not None:
            selected["mix"] = projected_mix
    active = session.active_job(device)
    return {
        "device": device, "asset": session.workcell.devices[device]["asset"], "time_s": session.time_s,
        "state": public.get("state"), "public_state": public, "settings": selected,
        "jobs": [job.handle for job in session.jobs.values() if job.device == device],
        "active_job": None if active is None else {"job": active.handle, "status": "running"},
    }


def _project_weighing_status(session, device, status):
    raw = status["public_state"] if isinstance(status["public_state"], Mapping) else {}
    public = {}
    if _resolve('_instance_enum')(raw.get("state"), ("idle", "running", "faulted")):
        public["state"] = raw["state"]
    if type(raw.get("draft_shield_open")) is bool:
        public["draft_shield_open"] = raw["draft_shield_open"]
    if "labware_id" in raw:
        labware_id = raw["labware_id"]
        if labware_id is None or (type(labware_id) is str and bool(labware_id.strip())):
            public["labware_id"] = labware_id
    selected = {}
    current = status["settings"]
    if isinstance(current, Mapping) and type(current.get("antistatic")) is bool:
        selected["antistatic"] = current["antistatic"]
    active = session.active_job(device)
    return {
        "device": device, "asset": session.workcell.devices[device]["asset"], "time_s": session.time_s,
        "state": public.get("state"), "public_state": public, "settings": selected,
        "jobs": [job.handle for job in session.jobs.values() if job.device == device],
        "active_job": None if active is None else {"job": active.handle, "status": "running"},
    }


def _instance_guide(description, device, definitions, settings, status):
    commands = {
        name: {"argv": [name, device] if name in _core_attr('_ACTION_OPTIONS') else ["call", device, name],
               "help_argv": ["describe", device, name], "schema": schema}
        for name, schema in definitions.items()
    }
    if "cancel" in commands:
        commands["cancel"].update(argv=["cancel", "JOB"], help_argv=["help"])
    return description | {"settings": settings, "commands": commands, "status": status}


def _describe_instance(session, device):
    """从已有公开投影选取实例说明，不把样品作业的配置带进查询。"""
    status = _core_attr('_read')(session, device, None)
    asset = session.workcell.devices[device]["asset"]
    station = session.station(device)
    description = {"device": device, "asset": asset, "ports": _resolve('devices').port_names(session, device)}
    if station is not None and station.layout_opt_in and station.instance_actions:
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        actions = _resolve('devices').actions(session, device)
        definitions = {"read": manual["actions"]["read"]}
        definitions.update({name: manual["actions"][name] for name in station.instance_actions if name in actions})
        active = status["active_job"]
        guide_status = {key: status[key] for key in ("device", "asset", "time_s", "state", "jobs")}
        guide_status["active_job"] = None if active is None else {key: active[key] for key in ("job", "status")}
        guide_status["settings"] = {}
        public_state = status["public_state"]
        guide_status["public_state"] = {
            key: public_state[key] for key in ("state", *station.instance_state_fields) if key in public_state
        }
        return _resolve('_instance_guide')(description, device, definitions, {}, guide_status)
    if asset == "sample_handling_station":
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        definitions = {name: manual["actions"][name] for name in _resolve('_INSTANCE_BATCH_COMMANDS')[asset]}
        instance_status = project_sample_handling_status(session, device, status)
        return _resolve('_instance_guide')(description, device, definitions, {}, instance_status)
    if asset == "mermade_192e" and station is not None and station.layout_opt_in:
        from labdojo.simulator.dna_synthesis import PLATE_FORMAT

        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        definitions, settings = mermade_command_specs(manual, cancel_actions=session.pricing["cancel_actions"])
        plate_ids = {item["id"] for item in _resolve('visibility').public_labware(session)
                     if item.get("format") == PLATE_FORMAT}
        public_state = {}
        _resolve('_project_mermade_status')(status.get("public_state"), public_state, plate_ids=plate_ids)
        selected = project_mermade_settings(status.get("settings"), settings)
        instance_status = project_mermade_instance_status(session, device, public_state, selected)
        return _resolve('_instance_guide')(description, device, definitions, settings, instance_status)
    if (asset in _resolve('_INSTANCE_STOREX_ASSETS') and station is not None
            and {"store", "retrieve"} <= station.actions.keys()):
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        definitions = {name: manual["actions"][name] for name in ("read", "store", "retrieve", "set", "recover")}
        temperature = manual["settings"]["temperature"]
        instance_status = _resolve('_project_storex_status')(session, device, status, definitions, temperature)
        return _resolve('_instance_guide')(description, device, definitions, {"temperature": temperature}, instance_status)
    if (asset == "analytical_balance" and station is not None
            and _resolve('_INSTANCE_WEIGHING_ACTIONS') <= station.actions.keys()):
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        definitions = {name: manual["actions"][name] for name in _resolve('_INSTANCE_WEIGHING_COMMANDS')
                       if name in manual["actions"]}
        if not _resolve('devices').recoverable(session, device):
            definitions.pop("recover", None)
        antistatic = manual["settings"]["antistatic"]
        instance_status = _resolve('_project_weighing_status')(session, device, status)
        return _resolve('_instance_guide')(description, device, definitions, {"antistatic": antistatic}, instance_status)
    if asset == "liquid_handler" and station is None:
        staged = bool(getattr(session, "staged_transfer", False))
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        allowed = _resolve('_INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS') if staged else _resolve('_INSTANCE_LIQUID_HANDLER_COMMANDS')
        definitions = {name: manual["actions"][name] for name in allowed if name in manual["actions"]}
        mix_spec = manual["settings"]["mix"]
        settings = {"mix": mix_spec}
        definitions["set"] = definitions["set"] | {"arguments": settings}
        volume_spec = definitions["transfer"]["arguments"]["volume"]
        instance_status = _resolve('_project_liquid_handler_status')(
            session, device, status, mix_spec, volume_spec, staged=staged,
        )
        return _resolve('_instance_guide')(description, device, definitions, settings, instance_status)

    active_hotel = asset == "plate_hotel" and station is not None and "retrieve" in station.actions
    active_storex = asset in _resolve('_INSTANCE_STOREX_ASSETS') and station is not None and "query_slot" in station.actions
    active_arm = asset in _resolve('_INSTANCE_TRANSPORT_ARMS') and station is not None and "move_plate" in station.actions
    active_maglev = asset in _resolve('_INSTANCE_MAGLEV_PLATFORMS') and station is not None and "move_mover" in station.actions
    active_dna = asset in _resolve('_INSTANCE_DNA_COMMANDS') and station is not None and station.layout_opt_in
    preview = (asset == "plate_hotel" and not active_hotel
               or asset in _resolve('_INSTANCE_STOREX_ASSETS') and not active_storex
               or asset in _resolve('_INSTANCE_TRANSPORT_ARMS') and not active_arm
               or asset in _resolve('_INSTANCE_MAGLEV_PLATFORMS') and not active_maglev
               or asset == "mermade_192e"
               or asset in _resolve('_INSTANCE_DNA_COMMANDS') and not active_dna)
    inactive_batch_r = asset in _resolve('_INSTANCE_BATCH_R_COMMANDS') and station is None
    batch_projection = asset in _resolve('_INSTANCE_BATCH_COMMANDS') and (
        asset not in _resolve('_INSTANCE_BATCH_OPT_IN_ASSETS')
        or (station is not None and station.layout_opt_in)
    ) and not (preview or inactive_batch_r)
    definitions = {"read": _core_attr('_describe')(session, device, "read")}
    for key in ("device", "asset", "action"):
        del definitions["read"][key]
    settings = {}
    if asset in ("absorbance_reader", "mt_mp70") or batch_projection:
        manual = _core_attr('_describe')(session, device, None)
        description.update(purpose=manual["purpose"], principle=manual["principle"])
        if asset == "absorbance_reader":
            definitions = {name: manual["actions"][name] for name in _resolve('_INSTANCE_OPTICAL_COMMANDS')
                           if name in manual["actions"]}
            settings = {key: manual["settings"][key] for key in _resolve('_INSTANCE_OPTICAL_SETTINGS')
                        if key in manual["settings"]}
            if settings:
                definitions["set"] = definitions["set"] | {"arguments": settings}
            else:
                definitions.pop("set", None)
            if not _resolve('devices').recoverable(session, device):
                definitions.pop("recover", None)
        else:
            settings = {name: {key: spec[key] for key in ("type", "unit") if key in spec}
                        for name, spec in manual["settings"].items()}
            if batch_projection:
                definitions = {name: manual["actions"][name] for name in _resolve('_INSTANCE_BATCH_COMMANDS')[asset]
                               if name in manual["actions"]}
                if not _resolve('devices').recoverable(session, device):
                    definitions.pop("recover", None)
                if active_dna:
                    settings = manual["settings"]
                    if "recover" in definitions and (recovery := station.actions.get("recover")) is not None:
                        definitions["recover"] = definitions["recover"] | {
                            "description": recovery.description,
                            "arguments": {key: _resolve('visibility').public_spec(spec) for key, spec in
                                          _resolve('devices').argument_specs(session, device, recovery).items()},
                            "returns": {key: dict(spec) for key, spec in recovery.returns.items()},
                        }
                elif asset in _resolve('_INSTANCE_NUCLEIC_SETTINGS'):
                    settings = _resolve('_project_nucleic_manual')(asset, definitions)
                elif asset in _resolve('_INSTANCE_MULTICHANNEL_CHANNELS'):
                    _resolve('_project_multichannel_manual')(asset, session, description, definitions)
    active = status["active_job"]
    instance_status = {key: status[key] for key in ("device", "asset", "time_s", "state", "jobs")}
    instance_status["active_job"] = None if active is None else {key: active[key] for key in ("job", "status")}
    raw_state = status["public_state"]
    if preview:
        public_state = {key: raw_state[key] for key in ("state", "display_only")
                        if key in raw_state and type(raw_state[key]) in (str, bool)}
    elif active_dna:
        public_state = _resolve('_project_dna_status')(session, device, asset, raw_state, status["jobs"], definitions)
        instance_status["state"] = public_state.get("state")
    elif asset in _resolve('_INSTANCE_STATE_TYPES') and not inactive_batch_r:
        public_state = {key: raw_state[key] for key, allowed in _resolve('_INSTANCE_STATE_TYPES')[asset].items()
                        if key in raw_state and type(raw_state[key]) in allowed}
    else:
        public_state = {key: raw_state[key] for key in _resolve('_INSTANCE_STATE_FIELDS')
                        if key in raw_state and type(raw_state[key]) in (str, bool, type(None))}
    if asset in _resolve('_INSTANCE_MULTICHANNEL_CHANNELS'):
        _resolve('_project_multichannel_status')(asset, raw_state, public_state)
    elif asset == "synthetic_assay_station":
        _resolve('_project_synthetic_assay_status')(raw_state, public_state)
    elif active_hotel:
        if "plate_slot" in raw_state:
            slot = raw_state["plate_slot"]
            if slot is None or (type(slot) is str and slot in _resolve('_INSTANCE_HOTEL_SLOTS')):
                public_state["plate_slot"] = slot
        for key in ("occupied_slots", "reserved_slots"):
            slots = raw_state.get(key)
            if isinstance(slots, list) and all(type(slot) is str and slot in _resolve('_INSTANCE_HOTEL_SLOTS') for slot in slots):
                public_state[key] = list(slots)
    elif active_storex:
        if "plate_slot" in raw_state:
            slot = raw_state["plate_slot"]
            if slot is None or (type(slot) is str and slot in _resolve('_INSTANCE_STOREX_SLOTS')):
                public_state["plate_slot"] = slot
        for key in ("occupied_slots", "reserved_slots"):
            slots = raw_state.get(key)
            if isinstance(slots, list) and all(type(slot) is str and slot in _resolve('_INSTANCE_STOREX_SLOTS') for slot in slots):
                public_state[key] = list(slots)
    elif asset == "centrifuge_5910ri":
        for key in ("temperature_setpoint_c", "displayed_temperature_c"):
            value = raw_state.get(key)
            if type(value) in (int, float) and isfinite(value):
                public_state[key] = value
        if ("secondary_plate_id" in raw_state
                and any(owner == device for owner, _ in session.workcell.seat_methods)):
            secondary = raw_state["secondary_plate_id"]
            if secondary is None or (type(secondary) is str and bool(secondary.strip())):
                public_state["secondary_plate_id"] = secondary
    elif asset == "protein_sec" and "fraction_positions_used" in public_state:
        from labdojo.simulator.protein_characterization import SEC

        positions = public_state.pop("fraction_positions_used")
        if all(type(position) is str and position in SEC.method_slots for position in positions):
            public_state["fraction_positions_used"] = list(positions)
    elif batch_projection and asset == "culture_incubator":
        for key in _resolve('_INSTANCE_CULTURE_NUMBER_FIELDS'):
            if key in public_state and not isfinite(public_state[key]):
                del public_state[key]
    elif active_arm:
        if asset == "rail_arm":
            carriage = raw_state.get("carriage_mm")
            if type(carriage) in (int, float) and isfinite(carriage):
                public_state["carriage_mm"] = carriage
            stations = raw_state.get("stations")
            if isinstance(stations, Mapping):
                configured = session.station_parameters()[device]["stations"]
                public_state["stations"] = {
                    port: mm for port, mm in stations.items()
                    if port in configured and type(mm) in (int, float) and isfinite(mm)
                }
        else:
            ports = raw_state.get("reachable_ports")
            reachable = {port for ends, route in session.workcell.routes.items()
                         if route["mover"] == device for port in ends}
            if isinstance(ports, list) and all(type(port) is str and port in reachable for port in ports):
                public_state["reachable_ports"] = list(ports)
    elif active_maglev:
        params = session.station_parameters()[device]
        if asset == "planar_motor_platform":
            ports = raw_state.get("reachable_ports")
            reachable = {port for ends, route in session.workcell.routes.items()
                         if route["mover"] == device for port in ends}
            if isinstance(ports, list) and all(type(port) is str and port in reachable for port in ports):
                public_state["reachable_ports"] = list(ports)
            valid_tiles = set(params["paths"])
            valid_docks = set(params["docks"])
            raw_movers = raw_state.get("movers")
            if isinstance(raw_movers, Mapping):
                projected_movers = {}
                for mover_id in params["initial_movers"]:
                    item = _resolve('_project_mover_entry')(raw_movers.get(mover_id), valid_tiles, valid_docks)
                    if item is not None:
                        projected_movers[mover_id] = item
                if len(projected_movers) == len(params["initial_movers"]):
                    public_state["movers"] = projected_movers
            topology = _resolve('_project_planar_topology')(raw_state.get("topology"), params)
            if topology is not None:
                public_state["topology"] = topology
        else:
            valid_docks = set(params["docks"])
            valid_tiles = set(params["outer_lane"]) | {dock["tile"] for dock in params["docks"].values()}
            mover = _resolve('_project_mover_entry')(raw_state.get("mover"), valid_tiles, valid_docks)
            if mover is not None:
                public_state["mover"] = mover
            raw_holding = raw_state.get("holding")
            arms = params["arms"]
            if isinstance(raw_holding, Mapping) and all(
                arm in raw_holding and type(raw_holding[arm]) in (str, type(None)) for arm in arms
            ):
                public_state["holding"] = {arm: raw_holding[arm] for arm in arms}
    elif asset in _resolve('_INSTANCE_TRAY_POSITIONS'):
        tray = raw_state.get("tray")
        if isinstance(tray, Mapping):
            public_state["tray"] = {pos: tray[pos] for pos in _resolve('_INSTANCE_TRAY_POSITIONS')[asset]
                                    if pos in tray and type(tray[pos]) is str}
        if asset == "binder_kbf":
            for key in ("chamber_temperature_c", "chamber_humidity_rh"):
                if key in raw_state and type(raw_state[key]) in (int, float):
                    public_state[key] = raw_state[key]
    elif asset in _resolve('_INSTANCE_LOADED_POSITIONS'):
        positions = _resolve('_INSTANCE_LOADED_POSITIONS')[asset]
        loaded = raw_state.get("loaded")
        if isinstance(loaded, Mapping) and all(
            pos in loaded and type(loaded[pos]) in (str, type(None))
            for pos in positions
        ):
            public_state["loaded"] = {pos: loaded[pos] for pos in positions}
    elif batch_projection and asset in _resolve('_INSTANCE_ANALYTICAL_POSITIONS'):
        positions = raw_state.get("positions")
        if isinstance(positions, Mapping):
            public_state["positions"] = {pos: positions[pos] for pos in _resolve('_INSTANCE_ANALYTICAL_POSITIONS')[asset]
                                         if pos in positions and type(positions[pos]) is str}
        if asset == "cytiva_biacoret200":
            flow_cells = raw_state.get("flow_cells")
            if isinstance(flow_cells, Mapping):
                public_state["flow_cells"] = {
                    cell: {"ligand_loaded": flow_cells[cell]["ligand_loaded"]}
                    for cell in _resolve('_INSTANCE_BIACORE_FLOW_CELLS')
                    if isinstance(flow_cells.get(cell), Mapping)
                    and type(flow_cells[cell].get("ligand_loaded")) is bool
                }
        elif asset == "proteinsimple_maurice" and "cartridge" in public_state.get("positions", {}):
            injections = raw_state.get("cartridge_injections")
            if type(injections) is int:
                public_state["cartridge_injections"] = injections
    elif (asset == "liquid_handler" and bool(getattr(session, "staged_transfer", False))
          and (pending := _resolve('_project_pending_dispense')(raw_state)) is not None):
        public_state["pending_dispense"] = pending
    instance_status["public_state"] = public_state
    instance_status["settings"] = {key: status["settings"][key] for key in _resolve('_INSTANCE_OPTICAL_SETTINGS')
                                    if key in settings and key in status["settings"] and asset == "absorbance_reader"}
    if active_dna and asset == "qubit_flex":
        assay = status["settings"].get("assay")
        if _resolve('_instance_enum')(assay, settings["assay"]["enum"]):
            instance_status["settings"]["assay"] = assay
    return _resolve('_instance_guide')(description, device, definitions, settings, instance_status)


_EXPORTED_SYMBOLS = (
    '_INSTANCE_ANALYTICAL_POSITIONS', '_INSTANCE_ARM_STATE_TYPES', '_INSTANCE_BATCH_COMMANDS',
    '_INSTANCE_BATCH_OPT_IN_ASSETS', '_INSTANCE_BATCH_R_COMMANDS', '_INSTANCE_BIACORE_FLOW_CELLS',
    '_INSTANCE_CULTURE_NUMBER_FIELDS', '_INSTANCE_DNA_ACCESS', '_INSTANCE_DNA_COMMANDS',
    '_INSTANCE_FIXED_ARMS', '_INSTANCE_HOTEL_SLOTS', '_INSTANCE_LIQUID_HANDLER_COMMANDS',
    '_INSTANCE_LIQUID_HANDLER_STAGED_COMMANDS', '_INSTANCE_LOADED_POSITIONS', '_INSTANCE_MAGLEV_PLATFORMS',
    '_INSTANCE_MULTICHANNEL_CHANNELS', '_INSTANCE_MULTICHANNEL_MULTI_PLATE_COPY', '_INSTANCE_NUCLEIC_SETTINGS',
    '_INSTANCE_OPTICAL_COMMANDS', '_INSTANCE_OPTICAL_SETTINGS', '_INSTANCE_PLATE_STATE_TYPES',
    '_INSTANCE_STATE_FIELDS', '_INSTANCE_STATE_TYPES', '_INSTANCE_STOREX_ASSETS',
    '_INSTANCE_STOREX_SLOTS', '_INSTANCE_TRANSPORT_ARMS', '_INSTANCE_TRAY_POSITIONS',
    '_INSTANCE_TRAY_STATE_TYPES', '_INSTANCE_WEIGHING_ACTIONS', '_INSTANCE_WEIGHING_COMMANDS',
    '_INSTANCE_WELL_RE', '_describe_instance', '_instance_count', '_instance_enum',
    '_instance_guide', '_instance_nonnegative_number', '_project_dna_status', '_project_fragment_status',
    '_project_liquid_handler_mix', '_project_liquid_handler_status', '_project_mermade_status',
    '_project_mover_entry', '_project_multichannel_manual', '_project_multichannel_status',
    '_project_nucleic_manual', '_project_pending_dispense', '_project_planar_topology',
    '_project_qubit_status', '_project_seqstudio_plan', '_project_seqstudio_status',
    '_project_storex_status', '_project_synthetic_assay_status', '_project_weighing_status',
)
_ORIGINALS = {name: globals()[name] for name in (*_EXPORTED_SYMBOLS, "devices", "visibility")}
