"""化合物管理批次（compound_management_assets.toml 的 5 台设备）的 CLI 适配器。

按 batch_common.py 的 COMPOUND 协议工厂为 5 台设备生成默认登记（无装卸）和
layout_opt_in=True 登记（cli_enabled = true 时开放 load_labware、unload_labware）：
  - powder_dosing_station: dose（测量，外部作业），open_draft_shield、close_draft_shield（同步）
  - tube_decapper: cycle（外部作业）
  - vacuum_concentrator: open_lid、close_lid（同步），start_run（可取消外部作业）
  - acoustic_dispenser: survey（测量，外部作业），transfer（外部作业）
  - reagent_dispenser: prime、dispense（外部作业）

每台的 recover 经 Station.recover 转发给调用层的同步命令 recover。
内核模块 compound_management_devices 只在钩子函数体内惰性导入。
"""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from weakref import WeakKeyDictionary

from labdojo.cli import stations
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError, arg

from .batch_common import COMPOUND, Batch, batch_station, catalog_entry, external_job, with_labware_actions
from .common import StationAction, StationFault, access_duration


ASSETS = (
    "powder_dosing_station",
    "tube_decapper",
    "vacuum_concentrator",
    "acoustic_dispenser",
    "reagent_dispenser",
)

# 按调用层实例弱引用保存载具的公开元数据（label、nominal_volume_ul），不改写内核对象。
_LABWARE_META = WeakKeyDictionary()

# inspect() 返回的键里与 public_device 顶层重名的字段，不放进 public_state。
_INSPECT_OMIT = frozenset(("device_id", "asset", "time_s", "active_job"))

# 各资产的故障表（仅公开作业失败 error_id）。
_FAULTS = {
    "vacuum_concentrator": {
        "Er07_rotor_imbalance": {
            "description": "Both baskets are unbalanced; the rotor stopped immediately (Er07).",
            "fix": "recover the device, open_lid, balance plates across baskets 1-3 and 4-6, close_lid and retry",
        },
    },
}

# 各资产外部作业动作的静态元信息（动词、说明、测量分类、可取消、前置条件、返回字段）。
_JOB_SPECS = {
    "powder_dosing_station": (
        {
            "verb": "dose",
            "description": "dose the target quantity of the mounted head's powder into each listed autosampler vial",
            "measurement": True,
            "cancellable": False,
            "access": "draft_shield",
            "preconditions": "device idle, draft shield closed, vial rack loaded at autosampler and dosing head loaded at dosing_head",
            "returns": {
                "dosing_head_id": {"description": "dosing head used"},
                "head_remaining_mg": {"description": "remaining quantity on the head chip, from dosed readings", "unit": "mg"},
                "positions[].position": {"description": "autosampler position"},
                "positions[].target_quantity_mg": {"description": "target quantity", "unit": "mg"},
                "positions[].dosed_quantity_mg": {"description": "balance reading of the dosed quantity (readability 0.01 mg)", "unit": "mg"},
                "positions[].tolerance_mg": {"description": "lower and upper limit of the tolerance window", "unit": "mg"},
                "positions[].within_tolerance": {"description": "reading inside the tolerance window"},
                "positions[].status": {"description": "within_tolerance, out_of_tolerance or head_empty"},
                "positions[].drift_mg_per_min": {"description": "change of the reading over the settling window after dosing", "unit": "mg/min"},
                "positions[].dosing_time_s": {"description": "dosing time for this vial", "unit": "s"},
            },
        },
    ),
    "tube_decapper": (
        {
            "verb": "cycle",
            "description": "run one decap or recap cycle on the loaded tube, as the operation mode directs",
            "measurement": False,
            "cancellable": False,
            "access": None,
            "preconditions": "device idle, screw-cap tube loaded at tube (cap diameter 11 to 40 mm), recap needs a held cap or a cap resting on the tube",
            "returns": {
                "tube_id": {"description": "tube"},
                "direction": {"description": "decap or recap"},
                "operation_mode": {"description": "operation mode"},
                "cycle_time_setting": {"description": "cycle time setting"},
                "cycle_s": {"description": "cycle time", "unit": "s"},
                "holding_cap": {"description": "the gripper holds the removed cap"},
                "closure": {"description": "tube closure after the cycle: capped, open or loose"},
            },
        },
    ),
    "vacuum_concentrator": (
        {
            "verb": "start_run",
            "description": "spin under vacuum with the SELECT settings (MANUAL or AUTO)",
            "measurement": False,
            "cancellable": True,
            "access": "lid",
            "preconditions": "device idle, lid closed, at least one unsealed plate loaded, both baskets balanced (else Er07)",
            "returns": {
                "positions": {"description": "plate at each loaded position"},
                "run_type": {"description": "run type"},
                "run_mode": {"description": "run mode"},
                "chamber_temperature_c": {"description": "chamber temperature setting, null when off", "unit": "°C"},
                "total_time_s": {"description": "TOTAL time setting", "unit": "s"},
                "heat_time_s": {"description": "HEAT time setting", "unit": "s"},
                "elapsed_s": {"description": "run time", "unit": "s"},
            },
        },
    ),
    "acoustic_dispenser": (
        {
            "verb": "survey",
            "description": "survey the source plate: fluid volume and DMSO hydration of every well",
            "measurement": True,
            "cancellable": False,
            "access": None,
            "preconditions": "device idle, source plate loaded at source, source_plate_type matches the loaded source plate",
            "returns": {
                "plate_id": {"description": "surveyed source plate"},
                "source_plate_type": {"description": "calibration used"},
                "wells[].well": {"description": "well"},
                "wells[].volume_ul": {"description": "measured fluid volume", "unit": "µL"},
                "wells[].dmso_percent": {"description": "measured DMSO percentage (DMSO calibrations); null below 70% DMSO or for aqueous calibrations"},
                "wells[].status": {"description": "ok, empty, or out_of_range (composition below the calibration range)"},
            },
        },
        {
            "verb": "transfer",
            "description": ("run a pick list from the source plate to the destination plate. "
                            "Use survey to measure well volume and DMSO content."),
            "measurement": False,
            "cancellable": False,
            "access": None,
            "preconditions": "device idle, source and destination plates loaded, source_plate_type matches the loaded source plate",
            "returns": {
                "source_plate_id": {"description": "source plate"},
                "destination_plate_id": {"description": "destination plate"},
                "source_plate_type": {"description": "calibration used"},
                "rows[].source_well": {"description": "pick-list source well"},
                "rows[].destination_well": {"description": "pick-list destination well"},
                "rows[].transfer_volume_nl": {"description": "requested volume", "unit": "nL"},
                "rows[].actual_volume_nl": {"description": "volume ejected as logged (requested or 0 for an exception)", "unit": "nL"},
                "rows[].status": {"description": "transferred or exception"},
                "rows[].exception": {"description": "insufficient_volume, volume_above_working_range, fluid_composition_out_of_range, or null"},
            },
        },
    ),
    "reagent_dispenser": (
        {
            "verb": "prime",
            "description": "prime the cassette tubing from the bottle (first prime at least the dead volume)",
            "measurement": False,
            "cancellable": False,
            "access": None,
            "preconditions": "device idle, reagent bottle loaded at bottle with sufficient volume",
            "returns": {
                "bottle_id": {"description": "reagent bottle"},
                "cassette": {"description": "cassette primed"},
                "volume_ul": {"description": "priming volume", "unit": "µL"},
            },
        },
        {
            "verb": "dispense",
            "description": "dispense one volume into every well of the selected columns",
            "measurement": False,
            "cancellable": False,
            "access": None,
            "preconditions": "device idle, plate and bottle loaded, cassette primed with the loaded bottle, plate_type matches the loaded plate",
            "returns": {
                "plate_id": {"description": "plate"},
                "plate_type": {"description": "plate type"},
                "cassette": {"description": "cassette"},
                "volume_ul": {"description": "volume per well", "unit": "µL"},
                "columns": {"description": "dispensed columns"},
                "predispense_ul": {"description": "pre-dispensed volume to waste", "unit": "µL"},
                "nominal_reagent_used_ul": {
                    "description": "programmed volume per well times the number of wells in the selected columns, plus programmed predispense",
                    "unit": "µL",
                },
            },
        },
    ),
}

# 同步门盖命令（按调用层口径）。
_ACCESS_SPECS = {
    "powder_dosing_station": (
        {
            "verb": "open_draft_shield",
            "access": "draft_shield",
            "is_open": True,
            "description": "open the draft shield before loading or unloading labware",
            "preconditions": "no dose job running; allowed while faulted",
            "lock_message": "the draft shield of {device} is locked during dosing",
            "lock_fix": "wait for the dose to end",
            "returns": {"state": {"description": "device state. Read draft_shield_open in read"}},
        },
        {
            "verb": "close_draft_shield",
            "access": "draft_shield",
            "is_open": False,
            "description": "close the draft shield before dosing",
            "preconditions": "no dose job running; allowed while faulted",
            "lock_message": "the draft shield of {device} is locked during dosing",
            "lock_fix": "wait for the dose to end",
            "returns": {"state": {"description": "device state. Read draft_shield_open in read"}},
        },
    ),
    "vacuum_concentrator": (
        {
            "verb": "open_lid",
            "access": "lid",
            "is_open": True,
            "description": "open the lid (refused while locked)",
            "preconditions": "no run active; allowed while faulted",
            "lock_message": "the lid of {device} is locked during a run",
            "lock_fix": "wait for the run to end or cancel it",
            "returns": {"lid_open": {"description": "lid state"}},
        },
        {
            "verb": "close_lid",
            "access": "lid",
            "is_open": False,
            "description": "close the lid",
            "preconditions": "no run active; allowed while faulted",
            "lock_message": "the lid of {device} is locked during a run",
            "lock_fix": "wait for the run to end or cancel it",
            "returns": {"lid_open": {"description": "lid state"}},
        },
    ),
}


def _prepare(device, instance, faults):
    if faults:
        raise ValueError(
            f"{device}: configure faults for compound management devices under "
            f"[hidden.stations.{device}].faults instead of [hidden.faults.{device}]"
        )


def _build_well(cm, spec):
    if "powder_mg" in spec:
        return cm.powder(float(spec["powder_mg"]), spec.get("component", cm.COMPOUND))
    return cm.solution(
        float(spec.get("volume_ul", 0.0)),
        solvents=spec.get("solvents"),
        solutes=spec.get("solutes"),
        temperature_c=spec.get("temperature_c"),
    )


def _resolve_lineage_namespace(configs, ordered, session, seed):
    from labdojo.simulator import lineage

    chosen = None
    for device in ordered:
        raw = configs[device].get("lineage")
        if raw is None or raw is False:
            continue
        if raw is True:
            ns = lineage.namespace(session.task, 1, seed, "compound_management")
        elif isinstance(raw, str):
            if not raw.strip():
                raise ValueError(f"{device}: lineage namespace must be a non-empty string")
            ns = raw.strip()
        elif isinstance(raw, Mapping):
            unknown = set(raw) - {"enabled", "namespace"}
            if unknown:
                raise ValueError(f"{device}: unknown lineage keys {sorted(unknown)}")
            enabled = raw.get("enabled", True)
            if type(enabled) is not bool:
                raise ValueError(f"{device}: lineage.enabled must be a boolean")
            if not enabled:
                continue
            custom = raw.get("namespace")
            if custom is None:
                ns = lineage.namespace(session.task, 1, seed, "compound_management")
            elif isinstance(custom, str) and custom.strip():
                ns = custom.strip()
            else:
                raise ValueError(f"{device}: lineage.namespace must be a non-empty string")
        else:
            raise ValueError(f"{device}: lineage must be a boolean, non-empty string, or table")
        if chosen is not None and chosen != ns:
            raise ValueError(f"{device}: conflicting compound_management lineage namespaces ({chosen!r} vs {ns!r})")
        chosen = ns
    return chosen


def active_lineage(session, device):
    """Return the active LineageLog attached to the compound-management cell of ``device``, or None."""
    from labdojo.simulator import lineage

    return lineage.active(session.station_object(device).layer.cell)


def _build(session, members):
    from labdojo.simulator import compound_management_devices as cm
    from labdojo.simulator import lineage
    from labdojo.simulator.compound_management.instruments import QuantosDosingHead

    ordered = sorted(members)
    configs = {device: session.station_config(device) for device in ordered}
    seed = configs[ordered[0]]["seed"]
    lineage_ns = _resolve_lineage_namespace(configs, ordered, session, seed)
    cell_kwargs = {"seed": seed}
    for key in ("relative_humidity", "temperature_c", "hygroscopicity"):
        for device in ordered:
            if key in configs[device]:
                cell_kwargs[key] = configs[device][key]
                break
    if any(
        session.cli_mode(device) == "official_ops" and members[device] == "tube_decapper"
        for device in ordered
    ):
        cell_kwargs["official_ops"] = True
    cell = cm.CompoundManagementCell(**cell_kwargs)
    for device in ordered:
        cfg = configs[device]
        faults = {int(number): name for number, name in cfg.get("faults", {}).items()}
        kwargs = {"faults": faults, "official_ops": session.cli_mode(device) == "official_ops"}
        if "theta" in cfg:
            kwargs["theta"] = deepcopy(cfg["theta"])
        if members[device] == "powder_dosing_station" and "head_info_fields" in cfg:
            kwargs["head_info_fields"] = cfg["head_info_fields"]
        cell.add_device(members[device], device, **kwargs)

    meta = {}
    preloads = []
    for device in ordered:
        for item in configs[device].get("labware", ()):
            wells = {name: _build_well(cm, well_spec) for name, well_spec in item.get("wells", {}).items()}
            lw_kwargs = {"seal": item.get("seal", "none"), "material": item.get("material", "polypropylene")}
            if "closure" in item:
                lw_kwargs["closure"] = item["closure"]
            if "cap_diameter_mm" in item:
                lw_kwargs["cap_diameter_mm"] = item["cap_diameter_mm"]
            if "head_info" in item:
                if item["format"] != "dosing_head":
                    raise ValueError(f"{item['id']}: head_info applies only to a Quantos dosing_head")
                labware = QuantosDosingHead(item["id"], wells, head_info=item["head_info"], **lw_kwargs)
            else:
                labware = cm.Labware(item["id"], item["format"], wells, **lw_kwargs)
            cell.add_labware(labware)
            entry = {"label": item.get("label", item["id"])}
            if "nominal_volume_ul" in item:
                entry["nominal_volume_ul"] = item["nominal_volume_ul"]
            meta[item["id"]] = entry
            if item.get("device") is not None:
                preloads.append((item["device"], item["id"], item["position"]))

    layer = cm.StationLayer(cell)
    _LABWARE_META[layer] = meta
    for dev_id, lw_id, pos in preloads:
        dev = cell.devices[dev_id]
        was_closed = dev.access is not None and not dev.access_open
        if was_closed:
            layer.call(dev_id, f"open_{dev.access}")
        layer.call(dev_id, "load_labware", {"labware_id": lw_id, "port": str(pos)})
        if was_closed:
            layer.call(dev_id, f"close_{dev.access}")
    if lineage_ns is not None:
        lineage.enable(cell, lineage_ns)
    return layer


BATCH = Batch("compound_management", COMPOUND, frozenset(ASSETS), _build)


def _public_state(obj):
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    return {key: value for key, value in raw.items() if key not in _INSPECT_OMIT}


public_state = _public_state


def _evaluator_state(obj):
    device = obj.layer.cell.devices[obj.layer_device]
    return {
        "truth": device.truth(),
        "totals": obj.layer.cell.totals(),
        "layer_time_s": obj.layer.cell.time_s,
    }


def _labware(obj):
    cell = obj.layer.cell
    meta = _LABWARE_META.get(obj.layer, {})
    items = []
    for lw_id, lw in sorted(cell.labware.items()):
        where = cell.location.get(lw_id)
        info = meta.get(lw_id, {})
        record = {
            "id": lw.id,
            "format": lw.format,
            "label": info.get("label", lw.id),
            "device": where[0] if where is not None else None,
            "position": where[1] if where is not None else None,
        }
        if "nominal_volume_ul" in info:
            record["nominal_volume_ul"] = info["nominal_volume_ul"]
        items.append(record)
    return items


def _positions(asset, device, parameters):
    from labdojo.simulator import compound_management_devices as cm

    return list(cm.DEVICE_TYPES[asset].ports)


def _settings_source(asset, session, device):
    from labdojo.simulator import compound_management_devices as cm

    specs = {}
    for name, spec in cm.SETTINGS[asset].items():
        if spec["type"] == "temperature_or_off":
            entry = {
                "type": "native",
                "description": (
                    f"{spec['description']} (number from {spec['minimum']} to {spec['maximum']} "
                    f"{spec.get('unit', '°C')}, or JSON string \"off\")"
                ),
            }
        else:
            entry = {
                key: deepcopy(spec[key])
                for key in ("type", "unit", "minimum", "maximum", "exclusive_minimum",
                            "exclusive_maximum", "enum", "default", "description")
                if key in spec
            }
        affects = spec.get("affects", "")
        entry["effect"] = "recorded" if affects.startswith("仅记录") else "modelled"
        specs[name] = entry
    return specs


def _arguments(asset, verb, device, parameters, plate):
    from labdojo.simulator import compound_management_devices as cm

    command = cm.COMMANDS[asset][verb]
    specs = {}
    for name, spec in command.arguments.items():
        kind = spec["type"]
        if kind in ("positions", "columns", "pick_list"):
            specs[name] = arg("native", spec["description"], required=spec.get("required", True))
        else:
            specs[name] = {
                key: deepcopy(spec[key])
                for key in ("type", "unit", "minimum", "maximum", "exclusive_minimum",
                            "exclusive_maximum", "enum", "required", "description")
                if key in spec
            }
    return specs


def _validate(asset, verb, view, values):
    from labdojo.simulator import compound_management_devices as cm

    command = cm.COMMANDS[asset][verb]
    stub = SimpleNamespace(devices={view["device"]: SimpleNamespace(id=view["device"], key=asset)})
    cm.validate_step(stub, {"device": view["device"], "action": command.action, **values})
    if asset == "reagent_dispenser" and verb == "dispense" and "columns" in values:
        columns = values["columns"]
        if any(type(col) is not int or col < 1 for col in columns) or len(set(columns)) != len(columns):
            raise ValidationError(
                "columns",
                "columns must be distinct positive integers",
                "give columns such as [1, 2] or leave columns out for the whole plate",
            )


def _job_require(access, view, values, checks):
    if access is not None and view["state"].get(f"{access}_open") is True:
        raise StationFault("AccessOpen", f"the {access} of {view['device']} is open", f"close_{access} first")


def _job_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = deepcopy(raw)
    if "elapsed_s" in out and elapsed_s is not None:
        out["elapsed_s"] = elapsed_s
    return out


def _transfer_result(record, elapsed_s):
    out = _job_result(record, elapsed_s)
    out.pop("overflow_wells", None)
    for row in out.get("rows", ()):
        row.pop("current_fluid_volume_ul", None)
        row.pop("fluid_composition_percent_dmso", None)
    return out


def _dispense_result(record, elapsed_s):
    from labdojo.simulator.compound_management_devices import FORMATS

    out = _job_result(record, elapsed_s)
    if out:
        out.pop("overflow_wells", None)
        out.pop("reagent_used_ul", None)
        rows = FORMATS[out["plate_type"]]["rows"]
        out["nominal_reagent_used_ul"] = out["volume_ul"] * rows * len(out["columns"]) + out["predispense_ul"]
    return out


def _start_reagent_job(start, obj, device, values, settings):
    try:
        return start(obj, device, values, settings)
    except DefinedExecutionError as error:
        details = error.payload()
        if details.get("error_id") != "InsufficientSample":
            raise
        raise StationFault("InsufficientSample", "The reagent bottle does not have enough liquid.",
                           details["fix"]) from None


def _access_action(spec):
    verb = spec["verb"]
    access = spec["access"]
    is_open = spec["is_open"]
    label = access.replace("_", " ")

    def require(view, values, checks):
        state = view["state"].get("state")
        if state == "running":
            raise StationFault("AccessLocked", spec["lock_message"].format(device=view["device"]), spec["lock_fix"])
        if state == "runtime_check":
            checks.append(f"Verify whether {view['device']} is idle before changing the {label}.")

    def apply(session, device, values):
        obj = session.station_object(device)
        reply = obj.layer.call(obj.layer_device, verb)
        return deepcopy(reply["result"])

    def project(view, values, checks):
        view["state"][f"{access}_open"] = is_open

    return StationAction(
        name=verb,
        description=spec["description"],
        synchronous=True,
        needs_plate=False,
        allow_faulted=True,
        allow_running=True,
        duration=access_duration,
        require=require,
        apply=apply,
        project=project,
        preconditions=spec["preconditions"],
        returns=spec["returns"],
    )


def _echo_job_require(verb, view, values, checks):
    loaded = view["state"].get("loaded")
    if isinstance(loaded, dict):
        if loaded.get("source") is None:
            raise StationFault("CarrierMissing", f"{view['device']} has no labware at source",
                               "load a source plate at source first")
        if verb == "transfer" and loaded.get("destination") is None:
            raise StationFault("CarrierMissing", f"{view['device']} has no labware at destination",
                               "load a destination plate at destination first")


def _with_echo_labware_projection(station):
    load_base = station.actions["load_labware"]
    unload_base = station.actions["unload_labware"]

    def load_require(view, values, checks):
        loaded = view["state"].get("loaded")
        if isinstance(loaded, dict):
            position = values["position"]
            labware = values["labware"]
            if loaded.get(position) is not None:
                raise StationFault("PortOccupied", f"{view['device']}.{position} holds {loaded[position]}",
                                   "unload it first")
            if labware in loaded.values():
                raise StationFault("PortOccupied", f"{labware} is already loaded on {view['device']}",
                                   "unload it first")
        if load_base.require is not None:
            load_base.require(view, values, checks)

    def load_project(view, values, checks):
        loaded = view["state"].get("loaded")
        if isinstance(loaded, dict):
            loaded[values["position"]] = values["labware"]

    def unload_require(view, values, checks):
        loaded = view["state"].get("loaded")
        if isinstance(loaded, dict) and loaded.get(values["position"]) is None:
            raise StationFault("CarrierMissing", f"{view['device']}.{values['position']} is empty",
                               "nothing to unload")
        if unload_base.require is not None:
            unload_base.require(view, values, checks)

    def unload_project(view, values, checks):
        loaded = view["state"].get("loaded")
        if isinstance(loaded, dict):
            loaded[values["position"]] = None

    return replace(station, actions=station.actions | {
        "load_labware": replace(load_base, require=load_require, project=load_project),
        "unload_labware": replace(unload_base, require=unload_require, project=unload_project),
    })


def _make_station(asset):
    actions = {}
    for spec in _ACCESS_SPECS.get(asset, ()):
        actions[spec["verb"]] = _access_action(spec)
    for spec in _JOB_SPECS[asset]:
        verb = spec["verb"]
        require = (partial(_echo_job_require, verb) if asset == "acoustic_dispenser"
                   else partial(_job_require, spec["access"]) if spec["access"] else None)
        action = external_job(
            verb,
            spec["description"],
            measurement=spec["measurement"],
            cancellable=spec["cancellable"],
            arguments=partial(_arguments, asset, verb),
            validate=partial(_validate, asset, verb),
            require=require,
            result={"dispense": _dispense_result, "transfer": _transfer_result}.get(verb, _job_result),
            preconditions=spec["preconditions"],
            returns=spec["returns"],
        )
        if asset == "reagent_dispenser":
            action = replace(action, start=partial(_start_reagent_job, action.start))
        actions[verb] = action
    return batch_station(
        asset,
        BATCH,
        actions=actions,
        catalog_entry=partial(catalog_entry, "compound_management", asset),
        prepare=_prepare,
        public_state=_public_state,
        evaluator_state=_evaluator_state,
        labware=_labware,
        faults=_FAULTS.get(asset, {}),
        settings_source=partial(_settings_source, asset),
    )


for _asset in ASSETS:
    _station = _make_station(_asset)
    stations.register(_station)
    _opt_in = with_labware_actions(_station, partial(_positions, _asset))
    if _asset == "acoustic_dispenser":
        _opt_in = _with_echo_labware_projection(_opt_in)
    stations.register(_opt_in)
