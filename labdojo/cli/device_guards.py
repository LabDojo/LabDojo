"""CLI 设备前置守卫、互锁、规格与光学校验及活跃谱系防溅子系统（从 labdojo.cli.devices 拆出）。

本模块承载设备规格/界限校验、端口/门盖/封膜/移液/读板/取消/恢复守卫、光学与调用前校验
及活跃谱系摇床防溅拦截。为保证零循环导入并兼容既有测试对 labdojo.cli.devices.<symbol>
的 monkeypatch，所有跨模块与内部引用均经薄门面 _devices_attr / _resolve 动态解析，且不修改本模块全局。
"""

from copy import deepcopy
from math import isfinite
import sys

from labdojo.simulator import lineage, liquid_model
from labdojo.simulator.absorbance_reader import READ_OPTIONS, WELL_ID
from labdojo.simulator.device_commands import (
    DEVICE_ERRORS, KNOB_FIELDS, M2_KNOBS, READER_OPTION_SETTINGS,
    DefinedExecutionError, ValidationError, arg,
)
from labdojo.simulator.plate_devices import splash_threshold_rpm

from . import visibility
from .errors import StationFault
from .move_checks import require_not_faulted, require_unoccupied, validate_move_destination
from .stations import single_channel_multi_plate
from .stations.common import StationAction


def _devices_attr(name):
    mod = sys.modules.get("labdojo.cli.devices")
    if mod is None:
        from . import devices as mod
    return getattr(mod, name)


def _resolve(name):
    local = globals()[name]
    mod = sys.modules.get("labdojo.cli.devices")
    if mod is not None and hasattr(mod, name):
        from_dev = getattr(mod, name)
        if from_dev is not _ORIGINALS.get(name):
            return from_dev
    return local


WELL_TRANSFER_UNAVAILABLE = (
    "Well to well transfers are not available in this layout.",
    "Dispense from a reservoir stock instead.",
)


def well_transfer_allowed(session):
    """宿主布局是否允许孔间转移，仅在 allows_well_transfer 明确为 False 或固定环境分段移液时禁止。"""
    return (getattr(session.workcell, "allows_well_transfer", True) is not False
            and not getattr(session, "staged_transfer", False))


def _validate_bound(device, name, field, value):
    if type(value) is int or (type(value) is float and isfinite(value)):
        return
    raise ValidationError(name, f"{device}.{name}: invalid {field} {value!r}; expected a finite int or float",
                          "correct the bound in the device specification")


def reference_value(parameters, specifications, reference):
    """解析规格里的 range_from 引用。H5：specifications.* 查目录的 specifications 表，
    其余引用和原来一样按点号后的名字查 parameters。specifications 为 None 时也查 parameters。"""
    section, name = reference.split(".", 1)
    if section == "specifications" and specifications is not None:
        return specifications[name]
    return parameters[name]


def _resolve_specs(device, specs, parameters, specifications=None):
    # 解析规格时校验声明界限和实例解析值，供会话加载和命令入口共用。
    specs = deepcopy(specs)
    for name, spec in specs.items():
        for field in ("minimum", "maximum", "exclusive_minimum", "exclusive_maximum"):
            if field in spec:
                _resolve('_validate_bound')(device, name, field, spec[field])
        if "range_from" in spec:
            for field, reference in zip(("minimum", "maximum"), spec.pop("range_from"), strict=True):
                value = _resolve('reference_value')(parameters, specifications, reference)
                _resolve('_validate_bound')(device, name, f"{field} (range_from {reference})", value)
                spec[field] = value
        spec.setdefault("required", True)
    return specs


def _resolve_action_specs(device, asset, name, parameters, station=None):
    raw = _devices_attr('_starts')(asset, station)[name].arguments
    if asset == "plate_shaker":
        duration = dict(raw["duration"])
        for field, key in (("minimum", "min_duration_s"), ("maximum", "max_duration_s")):
            if key in parameters:
                duration[field] = parameters[key]
        raw = raw | {"duration": duration}
    specs = _resolve('_resolve_specs')(device, raw, parameters)
    if asset == "liquid_handler":
        capacity = parameters["tip_capacity_ul"]
        _resolve('_validate_bound')(device, "volume", "maximum (tip_capacity_ul)", capacity)
        volume = specs["source_vol"]
        volume["maximum"] = min(volume["maximum"], capacity)
    return specs


def validate_device_bounds(device, instance, catalog, station):
    asset = instance["asset"]
    entry = catalog[asset]
    parameters = entry["parameters"] | instance.get("parameters", {})
    specifications = entry.get("specifications", {})
    _resolve('_resolve_specs')(device, entry.get("settings", {}), parameters, specifications)
    for name in _devices_attr('_starts')(asset, station):
        _resolve('_resolve_action_specs')(device, asset, name, parameters, station)
    if station is not None:
        for action in station.actions.values():
            _resolve('_station_specs')(device, action, parameters, None, specifications)


def _station_specs(device, action, parameters, plate, specifications=None):
    raw = action.arguments(device, parameters, plate) if action.arguments is not None else {}
    return _resolve('_resolve_specs')(device, raw, parameters, specifications)


STRUCTURED_KINDS = frozenset(("thermal_protocol", "choices", "object", "objects"))


NATIVE_KIND = "native"


def check_specs(session, device):
    """dry-run 规范化要用的完整规格，只含结构化类型。public_spec 会去掉它们的校验字段。"""
    def structured(specs):
        return {name: spec for name, spec in specs.items() if spec["type"] in _resolve('STRUCTURED_KINDS')}

    action_specs = {verb: structured(_resolve('argument_specs')(session, device, action))
                    for verb, action in _devices_attr('actions')(session, device).items()}
    return {"settings": structured(_resolve('settings_spec')(session, device)),
            "actions": {verb: specs for verb, specs in action_specs.items() if specs}}


def device_specifications(session, device):
    """目录里这台设备资产的公开 specifications 表（副本），没有则为空字典。"""
    return deepcopy(session.catalog[session.workcell.devices[device]["asset"]].get("specifications", {}))


def move_access(session, device):
    """显式场景下搬板要检查的门盖标志名，不检查则为 None。"""
    if session.access != "explicit" or (station := _devices_attr('_station')(session, device)) is None:
        return None
    return station.access


def sealed_fix(session):
    """封着的板移液被拒绝时的提示。布局里有能撕膜的设备就指向它。"""
    for device in sorted(session.workcell.devices):
        station = _devices_attr('_station')(session, device)
        if station is not None and station.unseal_fix is not None:
            return station.unseal_fix.format(device=device)
    return "use an unsealed plate"


def settings_spec(session, device):
    asset = session.workcell.devices[device]["asset"]
    raw = session.catalog[asset].get("settings", {})
    station = _devices_attr('_station')(session, device)
    if station is not None and station.settings_source is not None:
        # H11：设置规格由调用层提供，代替目录的 [settings] 表。
        raw = station.settings_source(session, device)
    if station is not None and station.settings is not None:
        raw = {key: spec for key, spec in raw.items() if key in station.settings}
    specifications = _resolve('device_specifications')(session, device)
    staged_lh = getattr(session, "staged_transfer", False) and asset == "liquid_handler"
    specs = _resolve('_resolve_specs')(device, {key: spec | {"required": False, "effect": (
        "modelled" if spec["effect"] == "modelled" and not (
            staged_lh and (spec.get("requires") == "pipetting" or key == "mix")
        ) else "recorded only"
    )} for key, spec in raw.items()}, _devices_attr('device_parameters')(session, device), specifications)
    if asset == "absorbance_reader" or (station is not None and station.reader_kernel == "absorbance_reader"):
        specs["focal_height"]["default"] = "autofocus"
    if station is not None and station.settings_specs is not None:
        tightened = station.settings_specs(deepcopy(specs), deepcopy(_devices_attr('device_parameters')(session, device)),
                                           specifications)
        specs = _resolve('check_tightened_specs')(device, specs, tightened)
    return specs


_LOWER_BOUNDS = ("minimum", "exclusive_minimum")


_UPPER_BOUNDS = ("maximum", "exclusive_maximum")


ALLOWED_ADDED_SPEC_FIELDS = frozenset((
    "temperature", "max_rate", "hold_seconds", "repeats", "min_rate", "melt_min_increment_c",
    "allow_melt",
))


def check_tightened_specs(device, before, after):
    """H6：settings_specs 只能收紧数值界限、缩小 enum 或补白名单内的字段，不能改名、删字段或放宽。"""
    if not isinstance(after, dict) or set(after) != set(before):
        raise ValueError(f"{device}: settings_specs must return the same setting names")
    for name, old in before.items():
        new = after[name]
        if not isinstance(new, dict):
            raise ValueError(f"{device}.{name}: settings_specs must return a spec dictionary")
        for field in new:
            if field not in old and field not in _resolve('ALLOWED_ADDED_SPEC_FIELDS'):
                raise ValueError(f"{device}.{name}: settings_specs may not add {field}")
        for field in _resolve('_LOWER_BOUNDS') + _resolve('_UPPER_BOUNDS'):
            if field in new:
                _resolve('_validate_bound')(device, name, field, new[field])
        for field, value in old.items():
            if field not in new:
                raise ValueError(f"{device}.{name}: settings_specs may not remove {field}")
            changed = new[field]
            if field in _resolve('_LOWER_BOUNDS'):
                loosened = changed < value
            elif field in _resolve('_UPPER_BOUNDS'):
                loosened = changed > value
            elif field == "enum":
                loosened = not isinstance(changed, list) or any(item not in value for item in changed)
            else:
                loosened = changed != value
            if loosened:
                raise ValueError(f"{device}.{name}: settings_specs may only tighten {field}")
    return after


def argument_specs(session, device, action):
    asset = session.workcell.devices[device]["asset"]
    if isinstance(action, StationAction):
        return _resolve('_station_specs')(device, action, _devices_attr('device_parameters')(session, device), _resolve('visibility').public_plate(session),
                              _resolve('device_specifications')(session, device))
    if action.name in ("resume_dispense", "discard_loaded_tip"):
        return {}
    name = "move" if action.name == "move_plate" else action.name
    station = _devices_attr('_station')(session, device)
    specs = _resolve('_resolve_action_specs')(device, asset, name, _devices_attr('device_parameters')(session, device), station)
    if action.name == "move_plate":
        target = specs.pop("target")
        target["enum"] = sorted({port for (_, port), route in session.workcell.routes.items()
                                 if route["mover"] == device})
        cell = session.workcell
        plate_ids = list(cell.plate_ids()) if session.multi_plate else [cell.plate.id]
        specs.update(plate=arg("string", "plate ID", enum=plate_ids), to=target)
    elif action.name == "transfer":
        specs["volume"] = specs.pop("source_vol")
        if not getattr(session, "staged_transfer", False):
            specs["targets"].pop("items")
            specs["targets"]["description"] = "destination wells, in order, at the specified volume per well"
        else:
            specs["targets"]["description"] = "single destination well at the specified volume"
        specs["dispense_flow_rates"].pop("items")
        specs["dispense_flow_rates"]["description"] = "one dispense flow rate per target, or one rate for all"
        defaults = {name: spec["default"] for name, spec in _resolve('settings_spec')(session, device).items() if "default" in spec}
        defaults.update({name: _resolve('liquid_model').KNOB_DEFAULTS[field] for name, field in KNOB_FIELDS.items()
                         if field in _resolve('liquid_model').KNOB_DEFAULTS})
        defaults.update(aspiration_flow_rate="liquid class flow", dispense_flow_rates="liquid class flow",
                        mix={"repetitions": 0})
        if getattr(session, "staged_transfer", False):
            for key in (*M2_KNOBS, "mix"):
                specs.pop(key, None)
        for key in defaults.keys() & specs.keys():
            specs[key]["default"] = defaults[key]
        specs["tip"]["default"] = "new"
    elif action.name == "read_absorbance":
        if station is not None and station.wavelength_enum is not None:
            specs["wavelength"]["enum"] = list(station.wavelength_enum)
        else:
            supported = _devices_attr('device_parameters')(session, device)["wavelengths_nm"]
            specs["wavelength"]["enum"] = [value for value in specs["wavelength"]["enum"] if value in supported]
    elif action.name == "read_fluorescence":
        specs["focal_height"]["default"] = "reader setting or autofocus"
    return specs


def port_names(session, device):
    cell = session.workcell
    return _resolve('_compatible_ports')(cell.ports, device, cell.plate.format)


def _compatible_ports(ports, device, plate_format, asset_port=None):
    return sorted(name for name, port in ports.items()
                  if port.get("device") == device and plate_format in port["accepts"] and port["capacity"] >= 1
                  and (asset_port is None or port.get("asset_port") == asset_port))


def destinations(session, device, *, plate_id=None):
    cell = session.workcell
    port = cell.location if plate_id is None else cell.port_of(plate_id)
    return sorted(target for (source, target), route in cell.routes.items()
                  if source == port and route["mover"] == device)


def _reject(error_id, message, fix):
    raise DefinedExecutionError(error_id, message, fix)


def _fault(error_id):
    if error_id in DEVICE_ERRORS:
        definition = DEVICE_ERRORS[error_id]
        return DefinedExecutionError(error_id, definition["description"], definition["fix"])
    return DefinedExecutionError("JobFailed", "The device job failed", "inspect the device and recover if faulted")


def job_failure(job):
    error_id = job.record.get("error")
    if job.faults and error_id in job.faults and error_id not in DEVICE_ERRORS:
        # H9：外部作业的故障 ID 来自本设备登记的故障表，不一定在 DEFINED_ERRORS 里，按站点故障报告。
        definition = job.faults[error_id]
        return StationFault(error_id, definition["description"], definition["fix"])
    return _resolve('_fault')(error_id)


def _require_no_running_job(session, device):
    if job := session.active_job(device):
        _resolve('require_unoccupied')(job.handle)


def blocks_while_running(action):
    """H8：同步动作是否要求本设备没有运行中的作业。allow_running 的动作（qPCR 的 analyze）不要求。"""
    return not action.allow_running


def _require_idle(session, device):
    _resolve('_require_no_running_job')(session, device)
    obj = session.device_object(device)
    if obj is not None:
        _resolve('require_not_faulted')(device, obj.inspect()["state"])


def require_plate(ports, device, plate, device_state, *, asset_port=None):
    """Validate a plate location and seating using only public state."""
    compatible = _resolve('_compatible_ports')(ports, device, plate["format"], asset_port)
    if plate["port"] not in compatible:
        _resolve('_reject')("CommandRejected", "The plate is outside the device port",
                f"move the plate to {', '.join(compatible) or 'a compatible port'}")
    seated_ids = {device_state["plate_id"]} if "plate_id" in device_state else set()
    if "secondary_plate_id" in device_state:
        seated_ids.add(device_state["secondary_plate_id"])
    if seated_ids and plate["id"] not in seated_ids:
        _resolve('_reject')("CommandRejected", "The plate is not seated", "inspect the plate position and load it by moving it")
    return plate["port"]


def require_transfer_ready(ports, device, plate, *, tip_mounted, tip, fix="use an unsealed plate",
                           source=None, well_transfer=True):
    port = _resolve('require_plate')(ports, device, plate, {}, asset_port="destination")
    if plate["sealed"]:
        _resolve('_reject')("CommandRejected", "Cannot pipette into a sealed plate", fix)
    if tip == "reuse" and not tip_mounted:
        _resolve('_reject')("CommandRejected", "No tip is mounted", "use --tip new for the first transfer")
    if well_transfer is False and source is not None and WELL_ID.fullmatch(source) is not None:
        error = DefinedExecutionError("CommandRejected", *_resolve('WELL_TRANSFER_UNAVAILABLE'))
        error.fields["parameter"] = "source"
        raise error
    return port


def require_primary_transfer(primary, destination):
    if destination["id"] != primary["id"]:
        _resolve('_reject')("CommandRejected", f"Single-channel transfer reaches plate {primary['id']} only",
                "use the 8-channel head for other plates")


def explicit_tray(action_names):
    """读板仪的托盘是否由 agent 自己开关（登记了 close_tray）。action_names 是登记动作名的集合。"""
    return "close_tray" in action_names


def station_action_names(session, device):
    return sorted(verb for verb, action in _devices_attr('actions')(session, device).items() if isinstance(action, StationAction))


def require_reader_ready(device, action, state, settings, *, explicit_tray=False):
    if state["tray_open"]:
        _resolve('_reject')("CommandRejected", "The reader tray is open",
                f"call {device} close_tray" if explicit_tray else "seat the plate and prepare the tray before reading")
    if action == "read_fluorescence" and "gain" not in settings:
        _resolve('_reject')("SettingRequired", "Fluorescence requires detector gain", f"set {device} --gain VALUE")


def require_cancel_ready(cancel_supported, status, handle):
    if not cancel_supported:
        _resolve('_reject')("CancelNotSupported", "The device cannot stop this job early", f"wait for {handle}")
    if status not in ("running", "runtime_check"):
        _resolve('_reject')("NoActiveJob", "The job is already terminal", "inspect the job status")


def require_recovery_ready(state):
    if state is None:
        _resolve('_reject')("CommandRejected", "This device has no recoverable state in the pilot workcell",
                "inspect the device and plate position")
    if state not in ("faulted", "runtime_check"):
        _resolve('_reject')("CommandRejected", "The device is not faulted", "use read to inspect its state")


def validate_transfer_flows(values):
    flows = values.get("dispense_flow_rates")
    if flows is not None and len(flows) not in (1, len(values["targets"])):
        raise ValidationError("dispense_flow_rates", "The flow list must match the targets or contain one rate",
                              "give one flow rate for all targets or one per target")


def validate_pre_wetting(settings, *, tip_capacity_ul):
    volume = settings.get("pre_wetting_volume", 0)
    if volume > tip_capacity_ul:
        raise ValidationError("pre_wetting_volume", "Pre-wetting volume exceeds tip capacity",
                              "reduce the pre-wetting volume")
    if settings.get("pre_wetting_cycles", 0) and volume <= 0:
        raise ValidationError("pre_wetting_volume", "Pre-wetting cycles require a positive volume",
                              "set a positive pre-wetting volume or use zero cycles")


def _transfer_dispenses(session, device, values):
    cell = session.workcell
    return _resolve('nominal_dispenses')(values, session.settings[device], _devices_attr('device_parameters')(session, device),
                             cell.public_well_volumes(), cell.stock_volumes, cell.plate.well_capacity_ul,
                             extended=not getattr(session, "staged_transfer", False))


def nominal_dispenses(values, settings, params, nominal_wells, stock_volumes, well_capacity_ul, *, extended=True):
    """Validate and prepare a transfer from public parameters and nominal ledgers."""
    source = values["source"]
    source_is_well = WELL_ID.fullmatch(source) is not None
    if not source_is_well and source not in stock_volumes:
        raise ValidationError("source", "Unknown stock or source well", "use a stock from list --inventory or a well ID")
    volume = values["volume"]
    available = nominal_wells.get(source, 0.0) if source_is_well else stock_volumes[source]
    if source in values["targets"]:
        raise ValidationError("source", "Source is also a target", "choose a different source or target")
    _resolve('validate_transfer_flows')(values)
    flows = values.get("dispense_flow_rates")
    settings = settings | values
    if extended:
        _resolve('validate_pre_wetting')(settings, tip_capacity_ul=params["tip_capacity_ul"])
        knob_map = KNOB_FIELDS | M2_KNOBS
    else:
        knob_map = {key: field for key, field in KNOB_FIELDS.items() if key != "mix"}
    knobs = {field: settings[name] for name, field in knob_map.items() if name in settings}
    if "mix" in knobs:
        mix = dict(knobs["mix"])
        if "volume" in mix:
            mix["volume_ul"] = mix.pop("volume")
        knobs["mix"] = mix
    for index, well in enumerate(values["targets"]):
        if volume > available:
            raise ValidationError("source", "Source has insufficient nominal volume", "reduce the total transfer volume")
        available -= volume
        after = volume + nominal_wells.get(well, 0.0)
        if after > well_capacity_ul:
            raise ValidationError("targets", "A target would exceed nominal well capacity", "reduce the volume per well")
        dispense = knobs | {"well": well, "volume_ul": volume, "tip": values["tip"] if index == 0 else "reuse",
                            "source_well" if source_is_well else "stock": source}
        if flows is not None:
            dispense["dispense_flow_ul_s"] = flows[0 if len(flows) == 1 else index]
        try:
            validated = _resolve('liquid_model').validate_knobs(dispense, min_transfer_ul=params["min_transfer_ul"],
                                                   tip_capacity_ul=params["tip_capacity_ul"],
                                                   nominal_dest_ul=after, extended=extended)
        except ValueError:
            raise ValidationError("transfer", "The transfer settings cannot be used with these wells and volume",
                                  "check liquid handling limits and the mix volume for every target") from None
        yield dispense, validated


def _reader_options(session, device, name, values):
    selected = session.settings[device] | values
    return {target: selected[key] for key, target in READER_OPTION_SETTINGS.items()
            if key in selected and target in READ_OPTIONS[name]}


def public_optics(session, device, *, plate_id=None):
    """Declared plate optics and reader channels. Sample contents are excluded."""
    cell = session.workcell
    plate = cell.plate if plate_id is None else cell.plate_by_id(plate_id)
    reader = cell.readers.get(device)
    return {
        "format": plate.format,
        "capture_450": "450" in plate.extinction_per_mM_cm,
        "absorbance_wavelengths": list(reader.parameters["wavelengths_nm"]) if reader is not None else [],
        "fluorescence_channels": [pair for pair in plate.fluorescence
                                  if all(plate.has_dye_optics(int(nm)) for nm in pair.split("/"))],
    }


def validate_public_optics(optics, name, values):
    if name == "capture" and not optics["capture_450"]:
        raise ValidationError("well", "The plate has no declared dye optics for RGB capture",
                              "use a plate with a declared 450 nm extinction coefficient")
    if name in READ_OPTIONS and optics["format"] != "microplate_96":
        raise ValidationError("wells", "The read requires a 96-well plate", "use a compatible plate")
    if name == "read_absorbance" and values["wavelength"] not in optics["absorbance_wavelengths"]:
        raise ValidationError("wavelength", "The reader does not support this wavelength",
                              "use a wavelength supported by the reader")
    if name == "read_fluorescence":
        pair = f"{values['excitation_wavelength']}/{values['emission_wavelength']}"
        if pair not in optics["fluorescence_channels"]:
            raise ValidationError("wells", "The plate does not support this read selection or option",
                                  "check the plate optics, selected wells and reader settings")


def validate_public_call(session, device, name, values):
    """Validate normalized arguments against public capabilities and nominal state."""
    cell = session.workcell
    action = _devices_attr('actions')(session, device).get(name)
    if isinstance(action, StationAction):
        if action.validate is not None:
            action.validate(_devices_attr('station_view')(session, device), values)
        return
    if name == "transfer":
        if session.multi_plate_transfer_enabled(device):
            _resolve('single_channel_multi_plate').validate_public_transfer(session, device, values)
            return
        for _ in _resolve('_transfer_dispenses')(session, device, values):
            pass
    elif name == "move_plate":
        # 显式搬板中断后板位可能未知，交给 _move 先报告工作站停止。
        if session.access != "explicit" or not cell.transfer_failed:
            pid = values["plate"] if session.multi_plate else None
            plate = cell.plate if pid is None else cell.plate_by_id(pid)
            _resolve('validate_move_destination')(_resolve('destinations')(session, device, plate_id=pid), values["to"], cell.ports,
                                      plate.format)
    elif name == "capture" or name in READ_OPTIONS:
        pid = None
        if session.multi_plate:
            snapshot = _resolve('visibility').public_snapshot(session)
            pid = _resolve('visibility').device_plate(device, snapshot, asset_port="tray" if name in READ_OPTIONS else None)["id"]
        _resolve('validate_public_optics')(_resolve('public_optics')(session, device, plate_id=pid), name, values)
    if name in READ_OPTIONS:
        try:
            cell.readers[device].validate_read_options(_resolve('_reader_options')(session, device, name, values), name)
        except ValueError:
            raise ValidationError("wells", "The plate does not support this read selection or option",
                                  "check the plate optics, selected wells and reader settings") from None


def _require_lineage_shake_safe(session, device_obj, port, values):
    """Reject unsealed shakes above the splash onset whenever sample lineage is active."""
    cell = session.workcell
    if _resolve('lineage').active(cell) is None:
        return
    plate_id = cell.occupant(port)
    target_plate = cell.plate_by_id(plate_id) if plate_id is not None else cell.plate
    if target_plate.seal != "none":
        return
    orbit_mm = getattr(device_obj, "parameters", {}).get("orbit_diameter_mm")
    speed_rpm = values.get("speed")
    if orbit_mm is None or speed_rpm is None:
        return
    capacity = target_plate.well_capacity_ul
    fills = [well.volume_ul / capacity for well in target_plate.wells.values() if well.volume_ul > 0]
    if fills and speed_rpm >= min(_resolve('splash_threshold_rpm')(fill, orbit_mm) for fill in fills):
        _resolve('_reject')(
            "CommandRejected",
            "Sample lineage: an open plate shaken above the splash onset would move liquid between "
            "wells; seal the plate or shake slower",
            "seal the plate or shake at a lower speed",
        )

_EXPORTED_SYMBOLS = (
    'ALLOWED_ADDED_SPEC_FIELDS',
    'NATIVE_KIND',
    'STRUCTURED_KINDS',
    'WELL_TRANSFER_UNAVAILABLE',
    '_LOWER_BOUNDS',
    '_UPPER_BOUNDS',
    '_compatible_ports',
    '_fault',
    '_reader_options',
    '_reject',
    '_require_idle',
    '_require_lineage_shake_safe',
    '_require_no_running_job',
    '_resolve_action_specs',
    '_resolve_specs',
    '_station_specs',
    '_transfer_dispenses',
    '_validate_bound',
    'argument_specs',
    'blocks_while_running',
    'check_specs',
    'check_tightened_specs',
    'destinations',
    'device_specifications',
    'explicit_tray',
    'job_failure',
    'move_access',
    'nominal_dispenses',
    'port_names',
    'public_optics',
    'reference_value',
    'require_cancel_ready',
    'require_plate',
    'require_primary_transfer',
    'require_reader_ready',
    'require_recovery_ready',
    'require_transfer_ready',
    'sealed_fix',
    'settings_spec',
    'station_action_names',
    'validate_device_bounds',
    'validate_pre_wetting',
    'validate_public_call',
    'validate_public_optics',
    'validate_transfer_flows',
    'well_transfer_allowed',
)
_ORIGINALS = {name: globals()[name] for name in (*_EXPORTED_SYMBOLS, 'lineage', 'liquid_model', 'require_not_faulted', 'require_unoccupied', 'single_channel_multi_plate', 'splash_threshold_rpm', 'validate_move_destination', 'visibility')}
