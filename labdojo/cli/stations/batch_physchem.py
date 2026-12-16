"""理化族协议（physchem、synthesis、cell_bead）的 CLI 工厂与非生物设备适配器。

本模块按 batch_common.py 的 PHYSCHEM 协议提供可复用的工厂接口，并登记理化目录
（physchem_assets.toml）中的 8 台非生物设备和合成目录（synthesis_assets.toml）中的
4 台非生物设备：
  - physchem（8 台）：metrohm_omnis、metrohm_899、mt_mp70、ta_tga5500、sms_dvs、
    rigaku_xrd、buchi_lyo、binder_kbf
  - synthesis（4 台）：antonpaar_monowave400、syrris_asiadiscovery、radleys_mya4、
    biotage_selekt

cell_bead 设备由 batch_cell_bead 登记。ignite、cem_libertyblue 与 cytiva_oligosynt
由 batch_query_only 登记。这两组登记复用本模块的公开钩子。

内核模块（physchem_devices、synthesis_devices）只在钩子函数体内惰性导入。
"""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import replace
from functools import cache, cached_property, partial
from math import ceil
from weakref import WeakKeyDictionary

from labdojo.cli import stations
from labdojo.cli.errors import StationFault
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError, arg

from .batch_common import PHYSCHEM, Batch, batch_station, catalog_entry, external_job, with_labware_actions


PHYSCHEM_ASSETS = (
    "metrohm_omnis",
    "metrohm_899",
    "mt_mp70",
    "ta_tga5500",
    "sms_dvs",
    "rigaku_xrd",
    "buchi_lyo",
    "binder_kbf",
)
PHYSCHEM_BIO_ASSETS = ("ignite",)

SYNTHESIS_ASSETS = (
    "antonpaar_monowave400",
    "syrris_asiadiscovery",
    "radleys_mya4",
    "biotage_selekt",
)
SYNTHESIS_BIO_ASSETS = ("cem_libertyblue", "cytiva_oligosynt")

# 测量动词。
MEASUREMENT_VERBS = {
    "metrohm_omnis": frozenset(("titrate", "measure")),
    "metrohm_899": frozenset(("determine",)),
    "mt_mp70": frozenset(("start_analysis",)),
    "ta_tga5500": frozenset(("run_sequence",)),
    "sms_dvs": frozenset(("start_method",)),
    "rigaku_xrd": frozenset(("measure",)),
    "buchi_lyo": frozenset(),
    "binder_kbf": frozenset(),
    "antonpaar_monowave400": frozenset(),
    "syrris_asiadiscovery": frozenset(),
    "radleys_mya4": frozenset(),
    "biotage_selekt": frozenset(("start_run",)),
}

# 按测量释放但不另外计 reads 的动词。
UNCHARGED_MEASUREMENT_VERBS = {
    "biotage_selekt": frozenset(("start_run",)),
}

SCALAR_TYPES = frozenset(("number", "integer", "string", "boolean"))
METHOD_CHECK = "Verify the method and loaded labware on {device}; the device checks them when it runs."

# 按调用层实例弱引用保存载具的公开元数据（label、nominal_volume_ul），不改写内核对象。
_LABWARE_META = WeakKeyDictionary()

# 理化族公共故障表（describe 显示并用于外部作业 error_id 映射）。
_COMMON_FAULTS = {
    "instrument_fault": {
        "description": "The instrument encountered a runtime fault during the job.",
        "fix": "recover the device, inspect loaded labware and rerun",
    },
    "DeviceBusy": {
        "description": "This device is running a job.",
        "fix": "wait for the job to end or cancel it first",
    },
    "DeviceFaulted": {
        "description": "The device reports a fault and refuses jobs until it is reset.",
        "fix": "recover the device first",
    },
    "CarrierMissing": {
        "description": "A required container is not loaded at the named position.",
        "fix": "load the required container at the position",
    },
    "PositionOccupied": {
        "description": "The position already holds a container.",
        "fix": "unload the position or choose a free position",
    },
    "IncompatibleLabware": {
        "description": "The carrier format does not fit the requested position.",
        "fix": "load labware of a supported format",
    },
    "InsufficientSample": {
        "description": "A loaded container holds too little sample or reagent for the method.",
        "fix": "load a container with enough sample or reagent",
    },
    "CapacityExceeded": {
        "description": "The method would exceed a vessel, collector or condenser capacity.",
        "fix": "reduce the load or adjust method settings within capacity limits",
    },
    "CommandRejected": {
        "description": "The workcell or instrument refused the operation.",
        "fix": "check the device state and preconditions",
    },
}

_SYNTHESIS_EXTRA_FAULTS = {
    "PressureLimitExceeded": {
        "description": "The method would exceed the pressure limit of the pump, cartridge or column.",
        "fix": "lower the flow rate or back pressure",
    },
}


def _physchem_module():
    from labdojo.simulator import physchem_devices

    return physchem_devices


physchem_module = _physchem_module


def _synthesis_module():
    from labdojo.simulator import synthesis_devices

    return synthesis_devices


synthesis_module = _synthesis_module


def prepare_station(device, instance, faults):
    """拒绝把批次设备写进 [hidden.faults]，提示改用 [hidden.stations.<device>].faults。"""
    if faults:
        raise ValueError(
            f"{device}: configure faults for physchem-family devices under "
            f"[hidden.stations.{device}].faults instead of [hidden.faults.{device}]"
        )


def _collect_faults(configs, ordered):
    faults = {}
    for device in ordered:
        raw = configs[device].get("faults")
        if raw:
            faults[device] = {int(index): name for index, name in raw.items()}
    return faults


def _record_meta(meta, item):
    entry = {"label": item.get("label", item["id"])}
    if "nominal_volume_ul" in item:
        entry["nominal_volume_ul"] = item["nominal_volume_ul"]
    meta[item["id"]] = entry


def build_physchem_layer(session, members):
    """构造 PhyschemCell 与 StationLayer，按布局设备 ID 建站并装载隐藏表里的载具。"""
    pc = _physchem_module()
    ordered = sorted(members)
    configs = {device: session.station_config(device) for device in ordered}
    seed = configs[ordered[0]]["seed"]
    environment = None
    for device in ordered:
        if "environment" in configs[device]:
            environment = deepcopy(configs[device]["environment"])
            break
    cell = pc.PhyschemCell(seed=seed, environment=environment, faults=_collect_faults(configs, ordered))
    for device in ordered:
        if session.cli_mode(device) == "official_ops":
            cell.add_station(members[device], device, official_ops=True)
        else:
            cell.add_station(members[device], device)

    meta = {}
    preloads = []
    for device in ordered:
        for item in configs[device].get("labware", ()):
            kwargs = {
                "volume_ul": float(item.get("volume_ul", 0.0)),
                "label": item.get("label", item["id"]),
                "container_id": item["id"],
            }
            if "seal" in item:
                kwargs["seal"] = item["seal"]
            if "weighed_mg" in item:
                kwargs["weighed_mg"] = float(item["weighed_mg"])
            cid = cell.new_container(item["format"], item.get("components"), **kwargs)
            if item.get("prefreeze"):
                cell.prefreeze([cid], freezer_temperature_c=float(item.get("freezer_temperature_c", -50.0)))
            _record_meta(meta, item)
            if item.get("device") is not None:
                preloads.append((item["device"], cid, str(item["position"])))

    for device in ordered:
        if members[device] == "ta_tga5500" and "inert_balance" in configs[device]:
            config = configs[device]["inert_balance"]
            if not isinstance(config, dict) or set(config) != {"pan_masses_mg"}:
                raise ValueError("TGA inert_balance requires a pan_masses_mg table")
            cell.stations[device].configure_inert_balance(config["pan_masses_mg"])

    layer = pc.StationLayer(cell)
    _LABWARE_META[layer] = meta
    for dev_id, cid, pos in preloads:
        PHYSCHEM.load(layer, dev_id, cid, pos)
    return layer


def build_synthesis_layer(session, members):
    """构造 SynthesisCell 与 SynthesisLayer，按布局设备 ID 建站并装载隐藏表里的载具。"""
    syn = _synthesis_module()
    ordered = sorted(members)
    configs = {device: session.station_config(device) for device in ordered}
    seed = configs[ordered[0]]["seed"]
    kwargs = {"seed": seed, "faults": _collect_faults(configs, ordered)}
    for device in ordered:
        if "ambient_c" in configs[device]:
            kwargs["ambient_c"] = float(configs[device]["ambient_c"])
            break
    cell = syn.SynthesisCell(**kwargs)
    for device in ordered:
        if session.cli_mode(device) == "official_ops":
            cell.add_station(members[device], device, official_ops=True)
        else:
            cell.add_station(members[device], device)

    meta = {}
    preloads = []
    for device in ordered:
        for item in configs[device].get("labware", ()):
            ckwargs = {
                "volume_ul": float(item.get("volume_ul", 0.0)),
                "label": item.get("label", item["id"]),
                "container_id": item["id"],
            }
            if "solvent" in item:
                ckwargs["solvent"] = dict(item["solvent"])
            if "seal" in item:
                ckwargs["seal"] = item["seal"]
            if "temperature_c" in item:
                ckwargs["temperature_c"] = float(item["temperature_c"])
            cid = cell.new_container(item["format"], item.get("components"), **ckwargs)
            _record_meta(meta, item)
            if item.get("device") is not None:
                preloads.append((item["device"], cid, str(item["position"])))

    layer = syn.SynthesisLayer(cell)
    _LABWARE_META[layer] = meta
    for dev_id, cid, pos in preloads:
        PHYSCHEM.load(layer, dev_id, cid, pos)
    return layer


PHYSCHEM_BATCH = Batch("physchem", PHYSCHEM, frozenset(PHYSCHEM_ASSETS + PHYSCHEM_BIO_ASSETS), build_physchem_layer)
SYNTHESIS_BATCH = Batch("synthesis", PHYSCHEM, frozenset(SYNTHESIS_ASSETS + SYNTHESIS_BIO_ASSETS), build_synthesis_layer)


class LabwarePositions(dict):
    """Position-to-ID map with the public labware formats available to station hooks.

    The mapping keeps the existing receipt fields. Formats are the same public
    metadata returned by list --kind labware and travel with the view's copies.
    """

    def __init__(self, positions, formats):
        super().__init__(positions)
        self.formats = formats
        self.projected = dict(positions)


def public_state(obj):
    """公开设备状态。只查询登记没有调用层对象，显示空托盘的预览状态。"""
    if obj is None:
        return {"state": "preview", "tray": {}}
    raw = obj.protocol.inspect(obj.layer, obj.layer_device)
    state = {
        "state": raw["state"],
        "tray": LabwarePositions(
            {str(pos): info["container_id"] for pos, info in raw.get("tray", {}).items()},
            {item["id"]: item["format"] for item in public_labware(obj)},
        ),
    }
    station_cls = type(obj.layer.cell.stations[obj.layer_device])
    for key in station_cls.STATUS:
        if key in raw:
            state[key] = raw[key]
    return state


def mya4_block_state(obj):
    state = public_state(obj)
    if obj is not None:
        temperatures = obj.layer.cell.stations[obj.layer_device].idle_block_readback()
        if temperatures is not None:
            state["zone_temperatures_c"] = temperatures
    return state


def evaluator_state(obj):
    """评估方记录：完整真值表、设备隐藏状态和调用层时钟。"""
    cell = obj.layer.cell
    return {
        "truth": cell.truth(),
        "station_hidden": cell.stations[obj.layer_device].hidden(),
        "layer_time_s": cell.time_s,
    }


def public_labware(obj):
    """H12 载具公开清单。只查询登记不持有载具。"""
    if obj is None:
        return []
    cell = obj.layer.cell
    meta = _LABWARE_META.get(obj.layer, {})
    items = []
    for cid, container in sorted(cell.containers.items()):
        where, pos = container.location
        info = meta.get(cid, {})
        record = {
            "id": container.id,
            "format": container.format,
            "label": info.get("label", container.label or container.id),
            "device": None if where == "bench" else where,
            "position": None if pos is None else str(pos),
        }
        if "nominal_volume_ul" in info:
            record["nominal_volume_ul"] = info["nominal_volume_ul"]
        items.append(record)
    return items


@cache
def _station_class(module_loader, asset):
    return module_loader().STATIONS[asset]


station_class = _station_class


def _native_description(name, spec, positions=()):
    base = spec.get("description", name)
    kind = spec["type"]
    if kind == "positions":
        sample = ", ".join(map(str, positions[:6]))
        suffix = f" (JSON array of distinct positions from {sample}{'...' if len(positions) > 6 else ''})"
        return base + suffix
    if kind == "number_list":
        unit = f" {spec['unit']}" if spec.get("unit") else ""
        bounds = ""
        if "minimum" in spec or "maximum" in spec:
            bounds = f", each {spec.get('minimum')} to {spec.get('maximum')}{unit}"
        return f"{base} (JSON array of {spec.get('min_items', 1)} to {spec.get('max_items', 100)} numbers{bounds})"
    if kind == "records":
        fields = ", ".join(spec.get("fields", ()))
        return f"{base} (JSON array of objects with fields: {fields})"
    return base


def _to_cli_spec(name, spec, *, positions=(), for_setting=False):
    kind = spec["type"]
    if kind in SCALAR_TYPES:
        entry = {
            key: deepcopy(spec[key])
            for key in ("type", "unit", "minimum", "maximum", "exclusive_minimum",
                        "exclusive_maximum", "enum", "default", "description")
            if key in spec
        }
        if not for_setting:
            entry["required"] = spec.get("required", True) and ("default" not in spec)
    else:
        desc = _native_description(name, spec, positions=positions)
        if for_setting:
            entry = {"type": "native", "description": desc}
        else:
            required = spec.get("required", True) and ("default" not in spec)
            entry = arg("native", desc, required=required)
    if for_setting:
        affects = str(spec.get("affects", ""))
        entry["effect"] = "recorded" if affects.startswith("仅记录") else "modelled"
    return entry


def settings_source(module_loader, asset, session, device):
    """H11 设置规格：从 Station.SETTINGS 生成 CLI 规格表，复合结构转为 native。"""
    cls = _station_class(module_loader, asset)
    return {
        name: _to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=True)
        for name, spec in cls.SETTINGS.items()
    }


def _checked_native(name, spec, value, positions):
    pc = _physchem_module()
    try:
        return pc.check(name, spec, value, positions)
    except (TypeError, OverflowError):
        raise ValidationError(
            name,
            f"{name} contains an invalid field type or number.",
            "use the field types and ranges in the device description",
        ) from None


to_cli_spec = _to_cli_spec
checked_native = _checked_native


def apply_settings(module_loader, asset, apply, session, device, values):
    """H11 设置转发：先用 physchem_devices.check 预检 native 值，再交给调用层的 set_parameters。"""
    cls = _station_class(module_loader, asset)
    for name, value in values.items():
        spec = cls.SETTINGS[name]
        if spec["type"] not in SCALAR_TYPES:
            _checked_native(name, spec, value, cls.POSITIONS)
    apply(session, device, values)


def _arguments(module_loader, asset, verb, device, parameters, plate):
    cls = _station_class(module_loader, asset)
    cmd = cls.COMMANDS[verb]
    return {
        name: _to_cli_spec(name, spec, positions=cls.POSITIONS, for_setting=False)
        for name, spec in cmd["arguments"].items()
    }


def _validate(module_loader, asset, verb, extra_validator, view, values):
    cls = _station_class(module_loader, asset)
    cmd = cls.COMMANDS[verb]
    checked = {}
    for name, spec in cmd["arguments"].items():
        if name in values:
            checked[name] = _checked_native(name, spec, values[name], cls.POSITIONS)
        elif "default" in spec:
            checked[name] = deepcopy(spec["default"])
    if extra_validator is not None:
        extra_validator(asset, verb, view, checked)


def _extra_validate_synthesis(asset, verb, view, checked):
    if asset == "syrris_asiadiscovery" and verb == "start_run":
        if checked.get("collect") == "windows" and not checked.get("windows"):
            raise ValidationError("windows", "collect = windows needs windows", "give at least one window")
    elif asset == "radleys_mya4" and verb == "start_experiment":
        syn = _synthesis_module()
        syn.Mya4.check_zones(None, checked["zones"])


def _require_start(view, values, checks):
    checks.append(METHOD_CHECK.format(device=view["device"]))


def _job_result(record, elapsed_s):
    raw = record.get("result")
    if not isinstance(raw, dict):
        return {}
    out = deepcopy(raw)
    if "duration_s" in out and elapsed_s is not None:
        out["duration_s"] = elapsed_s
    return out


job_result = _job_result


def _sanitize_physchem_error(asset, error):
    details = error.payload()
    error_id = details.get("error_id")
    fix = details.get("fix", "check the device state and preconditions")
    if asset == "buchi_lyo" and error_id == "CapacityExceeded":
        return StationFault("CapacityExceeded", "Total ice load exceeds the 5 kg condenser capacity.", fix)
    if asset == "metrohm_899" and error_id == "CommandRejected":
        return StationFault("CommandRejected", "Conditioning drift is not below start_drift.", fix)
    return None


def _sanitize_synthesis_error(asset, error):
    if asset == "antonpaar_monowave400" and isinstance(error, ValidationError):
        from labdojo.simulator.synthesis.reactors import MonowaveTemperatureRangeError

        if isinstance(error, MonowaveTemperatureRangeError):
            return ValidationError(
                "temperature",
                "The target temperature is outside the supported range for the loaded sample.",
                "check the documented limits for the loaded sample and choose a compatible method",
            )
        return None
    details = error.payload()
    error_id = details.get("error_id")
    fix = details.get("fix", "check the device state and preconditions")
    if asset == "antonpaar_monowave400":
        if error_id == "InsufficientSample":
            return StationFault("InsufficientSample", "The vial fill volume is below the minimum for its format.", fix)
        if error_id == "CapacityExceeded":
            return StationFault("CapacityExceeded", "The vial fill volume exceeds the maximum for its format.", fix)
    if asset == "syrris_asiadiscovery" and error_id == "PressureLimitExceeded":
        return StationFault("PressureLimitExceeded", "The method exceeds the pump pressure limit.", fix)
    if asset == "biotage_selekt" and error_id == "PressureLimitExceeded":
        return StationFault("PressureLimitExceeded", "The method exceeds the cartridge pressure limit.", fix)
    return None


def _start_sanitized(asset, sanitizer, start, obj, device, values, settings):
    try:
        return start(obj, device, values, settings)
    except (DefinedExecutionError, ValidationError) as error:
        if sanitizer is not None:
            replacement = sanitizer(asset, error)
            if replacement is not None:
                raise replacement from None
        raise


def _planned_duration_physchem(asset, record):
    """仅依赖公开方法和参数的计划时长上界（避免受理回执泄露样品真值或噪声种子）。"""
    params = record["parameters"]
    settings = params["settings"]
    args = params["arguments"]
    if asset == "metrohm_omnis":
        if record["command"] not in ("measure", "titrate"):
            return None
        n = len(args["positions"])
        if record["command"] == "measure":
            return n * (settings["pause"] + settings["max_waiting_time"])
        pc = _physchem_module()
        max_rate = pc.CYLINDER_MAX_RATE[settings["cylinder_volume"]] / 60.0
        max_step = max((settings["cylinder_volume"] / 20.0) / max_rate, settings["max_waiting_time"])
        return n * (settings["pause"] + 5000.0 * max_step)
    if asset == "metrohm_899" and record["command"] == "determine":
        return 60.0 + settings["stabilizing_time"] + len(args["positions"]) * (7200.0 + 30.0)
    if asset == "sms_dvs" and record["command"] == "start_method":
        interval = settings["data_interval"]
        stage_cap = ceil(settings["max_stage_time"] * 60.0 / interval) * interval
        return len(settings["rh_steps"]) * settings["cycles"] * stage_cap
    if asset == "buchi_lyo" and record["command"] == "start_method":
        return sum(step["term"] for step in settings["steps"]) * 60.0
    return None


def _planned_duration_synthesis(asset, record):
    """仅依赖公开方法和参数的计划时长上界（Monowave 避免泄露装液量和红外偏差）。"""
    if asset != "antonpaar_monowave400" or record["command"] != "run_experiment":
        return None
    syn = _synthesis_module()
    params = record["parameters"]
    settings = params["settings"]
    n = len(params["arguments"]["positions"])
    heat_cap = ceil(settings["heat_time"] / 0.5) * 0.5 if settings["heating_mode"] == "heat_in_time" else 1800.0
    return n * (heat_cap + settings["hold_time"] + 3600.0 + syn.MW_AUTOSAMPLER_S)


def _job_record_planned(asset, planned_duration, record_job, obj, device, kernel_id):
    record = record_job(obj, device, kernel_id)
    bound = planned_duration(asset, record)
    if bound is not None:
        return record | {"expected_finish_s": round(record["started_s"] + bound, 6)}
    return record


def _load_checked(apply, session, device, values):
    obj = session.station_object(device)
    if values["labware"] not in obj.layer.cell.containers:
        raise StationFault(
            "CarrierMissing",
            f"unknown labware {values['labware']!r}",
            "use a labware ID from list --kind labware",
        )
    return apply(session, device, values)


def check_load_format(accepted, fault, fmt):
    if fmt is not None and fmt not in accepted:
        raise StationFault("IncompatibleLabware", fault["description"], fault["fix"])


def _require_load_format(accepted, fault, require, view, values, checks):
    tray = view["state"]["tray"]
    if values["position"] not in tray.projected:
        check_load_format(accepted, fault, tray.formats.get(values["labware"]))
    require(view, values, checks)


def _project_tray(loading, view, values, checks):
    # Track occupancy for later format checks without changing the dry-run receipt.
    tray = view["state"]["tray"]
    position = values["position"]
    if loading:
        if values["labware"] in tray.formats:
            tray.projected.setdefault(position, values["labware"])
    else:
        tray.projected.pop(position, None)


def _positions(module_loader, asset, device, parameters):
    return [str(pos) for pos in _station_class(module_loader, asset).POSITIONS]


def _returns_schema(cls):
    return {path: {"description": desc} for path, desc in cls.RESULTS.items()}


def _preconditions_text(cls):
    items = cls.MANUAL.get("preconditions", ())
    return "; ".join(items) if items else "device idle and recovered"


def _allow_running_labware(module_loader, asset):
    pc = _physchem_module()
    cls = _station_class(module_loader, asset)
    return cls.loading_while_running is not pc.Station.loading_while_running


def _fault_table(catalog_stem):
    if catalog_stem == "synthesis":
        return deepcopy(_COMMON_FAULTS | _SYNTHESIS_EXTRA_FAULTS)
    return deepcopy(_COMMON_FAULTS)


class DeferredActions(Mapping):
    """Build the station's action table when a caller first reads it."""

    def __init__(self, build):
        self.build = build

    @cached_property
    def resolved(self):
        return self.build()

    def __getitem__(self, name):
        return self.resolved[name]

    def __iter__(self):
        return iter(self.resolved)

    def __len__(self):
        return len(self.resolved)

    def __or__(self, other):
        return self.resolved | other

    def copy(self):
        return self.resolved.copy()


def _job_actions(module_loader, asset, measurement_verbs, error_sanitizer, extra_validator,
                 uncharged_measurement_verbs=frozenset()):
    cls = _station_class(module_loader, asset)
    actions = {}
    preconditions = _preconditions_text(cls)
    returns = _returns_schema(cls)
    for verb, cmd in cls.COMMANDS.items():
        extra = {"charge_reads": False} if verb in uncharged_measurement_verbs else {}
        action = external_job(
            verb,
            cmd["description"],
            measurement=verb in measurement_verbs,
            cancellable=bool(cls.CANCEL),
            arguments=partial(_arguments, module_loader, asset, verb),
            validate=partial(_validate, module_loader, asset, verb, extra_validator),
            require=_require_start,
            result=_job_result,
            preconditions=preconditions,
            returns=returns,
            **extra,
        )
        if error_sanitizer is not None:
            action = replace(action, start=partial(_start_sanitized, asset, error_sanitizer, action.start))
        actions[verb] = action
    return actions


def make_station(
    asset,
    batch,
    catalog_stem,
    module_loader,
    *,
    measurement_verbs=frozenset(),
    uncharged_measurement_verbs=frozenset(),
    planned_duration=None,
    error_sanitizer=None,
    extra_validator=None,
    faults=None,
):
    """为理化族协议的一台资产构造默认 Station（不含装卸）。供非生物和生物子任务共用。"""

    station = batch_station(
        asset,
        batch,
        catalog_entry=partial(catalog_entry, catalog_stem, asset),
        prepare=prepare_station,
        public_state=public_state,
        evaluator_state=evaluator_state,
        labware=public_labware,
        faults=deepcopy(faults) if faults is not None else _fault_table(catalog_stem),
        settings_source=partial(settings_source, module_loader, asset),
    )
    actions = DeferredActions(partial(_job_actions, module_loader, asset, measurement_verbs,
                                      error_sanitizer, extra_validator, uncharged_measurement_verbs))
    station = replace(station, actions=actions,
                      apply_settings=partial(apply_settings, module_loader, asset, station.apply_settings))
    if planned_duration is not None:
        station = replace(station, job_record=partial(_job_record_planned, asset, planned_duration, station.job_record))
    return station


def _actions_with_labware(station, module_loader, asset):
    enabled = with_labware_actions(
        station,
        partial(_positions, module_loader, asset),
        allow_running=_allow_running_labware(module_loader, asset),
    )
    load = enabled.actions["load_labware"]
    unload = enabled.actions["unload_labware"]
    accepted = _station_class(module_loader, asset).FORMATS
    return enabled.actions | {
        load.name: replace(load, require=partial(
            _require_load_format, accepted, station.faults["IncompatibleLabware"], load.require),
            apply=partial(_load_checked, load.apply), project=partial(_project_tray, True)),
        unload.name: replace(unload, project=partial(_project_tray, False)),
    }


def register_station(asset, batch, catalog_stem, module_loader, **kwargs):
    """登记一台理化族协议资产的默认版本和 cli_enabled 装卸版本。"""
    station = make_station(asset, batch, catalog_stem, module_loader, **kwargs)
    if asset == "radleys_mya4":
        station = replace(station, public_state=mya4_block_state)
    stations.register(station)
    enabled = replace(station, layout_opt_in=True,
                      actions=DeferredActions(partial(_actions_with_labware, station, module_loader, asset)))
    stations.register(enabled)
    return station, enabled


REGISTERED_STATIONS = (
    tuple(register_station(
        _asset,
        PHYSCHEM_BATCH,
        "physchem",
        _physchem_module,
        measurement_verbs=MEASUREMENT_VERBS[_asset],
        planned_duration=_planned_duration_physchem,
        error_sanitizer=_sanitize_physchem_error,
    ) for _asset in PHYSCHEM_ASSETS)
    + tuple(register_station(
        _asset,
        SYNTHESIS_BATCH,
        "synthesis",
        _synthesis_module,
        measurement_verbs=MEASUREMENT_VERBS[_asset],
        uncharged_measurement_verbs=UNCHARGED_MEASUREMENT_VERBS.get(_asset, frozenset()),
        planned_duration=_planned_duration_synthesis,
        error_sanitizer=_sanitize_synthesis_error,
        extra_validator=_extra_validate_synthesis,
    ) for _asset in SYNTHESIS_ASSETS)
)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
actions_with_labware = _actions_with_labware
planned_duration_synthesis = _planned_duration_synthesis
sanitize_synthesis_error = _sanitize_synthesis_error
extra_validate_synthesis = _extra_validate_synthesis
planned_duration_physchem = _planned_duration_physchem
sanitize_physchem_error = _sanitize_physchem_error
