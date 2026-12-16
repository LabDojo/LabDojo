"""批次设备（阶段 3）的工厂骨架和载具装卸动作。接口说明见 common.py 的"阶段 3 钩子"一节。

7 个批次目录的调用层只有 4 种调用协议：
  ANALYTICAL  分析族 AnalyticalStation（analytical_extra 的 AnalyticalExtraStation 继承它），调用层设备名是资产名。
  BIOPHYSICS  生物物理 BiophysicsStation，调用层设备名是资产名，带积分时钟。
  PHYSCHEM    理化族 physchem 的 StationLayer（cell_bead、synthesis 的层继承它），调用层设备名是布局设备 ID。
  COMPOUND    化合物管理 StationLayer，调用层设备名是布局设备 ID，装卸是调用层自己的命令。
每种协议是一个 BatchProtocol：只用调用层的公开方法和公开属性推进时钟、读作业记录、启动、取消、恢复、
转发设置和装卸。本模块不导入任何调用层模块，调用层对象由各批次适配器的 build 函数构造。

一个批次（Batch）的几台设备共用一个调用层：第一台设备的 setup 用 Batch.build 建好 BatchBench，
后面的设备拿到持有同一个 BatchBench 的 BatchHandle（session.station_object(device)）。batch_station
按协议填好 H9 和 H10 钩子（setup、advance、job_record、job_end、stop、recover），external_job 生成
外部作业动作，with_labware_actions 给 cli_enabled = true 的实例加上 load_labware、unload_labware。

载具装卸（设计第 1.1 节，Q2 到 Q4）：
  load_labware --labware ID --position POS，unload_labware --position POS。两个同步动作，只在布局实例
  cli_enabled = true 时登记；计 actions 1 加 moves 1（LABWARE_COSTS），时长 0 s，取
  access.action_duration_s（common.access_duration）。load 要求设备未故障、本设备没有运行中的作业
  （allow_running=True 时交给调用层判定），unload 允许设备故障。其余互锁（位置存在且空、格式、载具在台面上、
  门盖开着）由调用层在改状态前检查，拒绝时只扣尝试费，载具不动，时间不动。dry-run 只能附核对提示
  （LABWARE_CHECK）。

H9 的到期点在调用层的深拷贝上预演（forecast_end）：fork_layer 复制整个 BatchBench，在副本上按调用层自己的
expected_finish_s 推进，直到作业终态，读 finished_s。真实调用层不动，测试 validate_cli_station_hooks_s3 对
7 个调用层逐字节比对真实调用层在预演前后的状态。
"""

from copy import deepcopy
from dataclasses import dataclass, replace
import gc
import tomllib
import types
from typing import Callable

from labdojo.paths import ROOT
from labdojo.simulator.device_commands import arg

from .common import Station, StationAction, access_duration


# 预演到期点时，副本最多按调用层的 expected_finish_s 推进这么多轮（故障提前结束、占用顺延都会改变终点）。
FORECAST_STEPS = 64
# 装卸计费：载具交接与搬板同一类资源（Q3）。
LABWARE_COSTS = {"actions": 1, "moves": 1}
# dry-run 看不到调用层的位置、格式和门盖，装卸只能提示核对。
LABWARE_CHECK = "Verify that {device} accepts the labware at {position}; the device checks it when it runs."
# 调用层作业记录补齐的键，缺省为 None。
RECORD_DEFAULTS = {"finished_s": None, "error": None}


@dataclass(frozen=True)
class BatchProtocol:
    """一种调用协议。每个函数的第一个参数是调用层对象，name 是调用层里的设备名。"""

    name: str
    layer_device: Callable  # (布局设备 ID, 资产名) -> 调用层设备名
    clock: Callable  # (layer) -> 调用层秒数
    advance: Callable  # (layer, native_s) -> None，native_s 不小于 clock(layer)
    record: Callable  # (layer, name, kernel_id) -> 作业记录副本
    start: Callable  # (layer, name, verb, arguments) -> 调用层作业号
    cancel: Callable  # (layer, name) -> None
    recover: Callable  # (layer, name) -> None
    set_parameters: Callable  # (layer, name, values) -> None
    inspect: Callable  # (layer, name) -> 设备状态字典（只读）
    load: Callable  # (layer, name, labware, position) -> None
    unload: Callable  # (layer, name, position) -> 卸下的载具 ID


@dataclass(frozen=True)
class Batch:
    """一个批次：名字、协议、属于本批次的资产和建调用层的函数。

    build(session, members) 返回调用层对象，members 是 {布局设备 ID: 资产名}（本批次在布局里的全部设备）。
    它在内核工作站建好之后、第一台本批次设备的 setup 里调用一次，可以用 session.station_config(device)
    读场景隐藏表（种子、故障排期、样品成分），不能把隐藏量写进任何公开输出。
    """

    name: str
    protocol: BatchProtocol
    assets: frozenset
    build: Callable


class BatchBench:
    """一个批次的共享调用层。devices 是 {布局设备 ID: 调用层设备名}。"""

    def __init__(self, batch, protocol, layer, devices):
        self.batch = batch
        self.protocol = protocol
        self.layer = layer
        self.devices = dict(devices)


class BatchHandle:
    """一台批次设备的适配器对象。同一批次的句柄共用 bench。"""

    def __init__(self, bench, device):
        self.bench = bench
        self.device = device

    @property
    def protocol(self):
        return self.bench.protocol

    @property
    def layer(self):
        return self.bench.layer

    @property
    def layer_device(self):
        return self.bench.devices[self.device]


def catalog_entry(stem, asset):
    """批次目录 <stem>_assets.toml 里的条目，并入调用层模块的说明书（describe 要 manual）。"""
    from labdojo.simulator import station_catalog

    entry = tomllib.loads((ROOT / f"{stem}_assets.toml").read_text(encoding="utf-8"))["instruments"][asset]
    return deepcopy(entry) | {"manual": station_catalog.manual_module(asset).manual(asset)}


def normalized(record):
    """调用层作业记录补齐 finished_s 和 error。"""
    return RECORD_DEFAULTS | deepcopy(record)


_ATOMIC = (type(None), bool, int, float, complex, str, bytes, type, types.ModuleType, types.CodeType,
           types.BuiltinFunctionType)


def _filled(cell):
    try:
        cell.cell_contents
    except ValueError:
        return False
    return True


def bound_functions(root):
    """对象图里带闭包或带对象默认值的函数，例如调用层时钟登记的 lambda c=carrier: self._conditions(c)。

    copy.deepcopy 按引用复制函数，这类函数的副本仍然指向真实调用层。只沿容器、实例属性（gc.get_referents）
    和函数的闭包、默认值走，不进模块全局。
    """
    found, seen, stack = [], set(), [root]
    while stack:
        item = stack.pop()
        if isinstance(item, _ATOMIC) or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, types.FunctionType):
            contents = [cell.cell_contents for cell in item.__closure__ or () if _filled(cell)]
            defaults = [*(item.__defaults__ or ()), *(item.__kwdefaults__ or {}).values()]
            if item.__closure__ or any(not isinstance(value, _ATOMIC) for value in defaults):
                found.append(item)
            stack.extend(contents + defaults)
            continue
        stack.extend(gc.get_referents(item))
    return found


def fork_layer(bench):
    """H9 预演用的副本。只给 forecast_end 调用，测试用它的突变证明预演不碰真实调用层。

    先为每个带闭包或对象默认值的函数建一个空壳放进 deepcopy 的 memo，复制完再把闭包单元和默认值换成
    副本里的对象，这样副本的时钟回调只作用在副本上。
    """
    memo, rebuilt = {}, []
    for function in bound_functions(bench):
        cells = tuple(types.CellType() for _ in function.__closure__ or ())
        copy = types.FunctionType(function.__code__, function.__globals__, function.__name__, None, cells or None)
        copy.__qualname__ = function.__qualname__
        memo[id(function)] = copy
        rebuilt.append((function, copy))
    fork = deepcopy(bench, memo)
    for function, copy in rebuilt:
        copy.__defaults__ = deepcopy(function.__defaults__, memo)
        copy.__kwdefaults__ = deepcopy(function.__kwdefaults__, memo)
        for old, new in zip(function.__closure__ or (), copy.__closure__ or ()):
            if _filled(old):
                new.cell_contents = deepcopy(old.cell_contents, memo)
    return fork


def forecast_end(handle, kernel_id):
    """H9：在调用层副本上推进到作业终态，返回调用层秒数的结束点（中途故障是故障时点）。"""
    fork = fork_layer(handle.bench)
    protocol, layer, name = fork.protocol, fork.layer, fork.devices[handle.device]
    for _ in range(FORECAST_STEPS):
        record = protocol.record(layer, name, kernel_id)
        if record["status"] != "running":
            return normalized(record)["finished_s"]
        target = record["expected_finish_s"]
        if not target > protocol.clock(layer):
            raise RuntimeError(f"{handle.device}: job {kernel_id} is still running at its expected finish")
        protocol.advance(layer, target)
    raise RuntimeError(f"{handle.device}: job {kernel_id} did not end within {FORECAST_STEPS} forecast steps")


def _setup(batch):
    def setup(session, device):
        for other in sorted(session.station_objects):
            obj = session.station_objects[other]
            if isinstance(obj, BatchHandle) and obj.bench.batch == batch.name:
                return BatchHandle(obj.bench, device)
        members = {name: instance["asset"] for name, instance in sorted(session.workcell.devices.items())
                   if instance["asset"] in batch.assets}
        layer = batch.build(session, members)
        devices = {name: batch.protocol.layer_device(name, asset) for name, asset in members.items()}
        return BatchHandle(BatchBench(batch.name, batch.protocol, layer, devices), device)

    return setup


def _advance(obj, native_s):
    # 几台设备共用一个调用层，后面的调用是空操作。
    if native_s > obj.protocol.clock(obj.layer):
        obj.protocol.advance(obj.layer, native_s)


def _job_record(obj, device, kernel_id):
    return normalized(obj.protocol.record(obj.layer, obj.layer_device, kernel_id))


def _job_end(obj, device, kernel_id):
    return forecast_end(obj, kernel_id)


def _stop(obj, device, kernel_id):
    obj.protocol.cancel(obj.layer, obj.layer_device)
    return _job_record(obj, device, kernel_id)


def _recover(session, device):
    obj = session.station_object(device)
    obj.protocol.recover(obj.layer, obj.layer_device)


def _apply_settings(session, device, values):
    obj = session.station_object(device)
    obj.protocol.set_parameters(obj.layer, obj.layer_device, values)


def default_public_state(obj):
    """缺省只公开调用层的运行状态。适配器按契约 07 到 12 逐字段扩充。"""
    return {"state": obj.protocol.inspect(obj.layer, obj.layer_device).get("state", "idle")}


def external_job(verb, description, *, measurement=False, charge_reads=True, cancellable=False, arguments_of=None,
                 **fields):
    """一个外部作业动作：call DEVICE <verb> 调调用层的同名启动命令。

    arguments_of(values) 把规范化入参换成调用层的 arguments，None 时原样传。measurement=True 且
    charge_reads=True 时 budget 自动含 reads；charge_reads=False 时只计 actions、不扣 reads。其余字段
    （arguments、validate、require、result、accept、settle、project、preconditions、returns、charges、costs）
    原样交给 StationAction。
    """
    budget = tuple(fields.pop("budget", ()))
    if measurement and charge_reads and "reads" not in budget:
        budget = ("reads", *budget)

    def start(obj, device, values, settings):
        arguments = arguments_of(values) if arguments_of is not None else deepcopy(values)
        return obj.protocol.start(obj.layer, obj.layer_device, verb, arguments)

    return StationAction(name=verb, description=description, synchronous=False, external=True, needs_plate=False,
                         measurement=measurement, cancel="cancel" if cancellable else None, start=start,
                         budget=budget, charges_reads=charge_reads, **fields)


def batch_station(asset, batch, *, actions=None, settings_source=None, forward_settings=None, **fields):
    """一台批次设备的默认登记（不含装卸）。

    actions 是 {动作名: StationAction}，作业用 external_job 生成。settings_source 给出时 set 默认转给调用层的
    set_parameters（forward_settings=False 可关掉）。其余字段原样交给 Station，可以覆盖本函数填的钩子。
    没有 settings_source 时缺省不开放设置（settings=()），批次目录的 [settings] 表与命令层规格格式不同。
    """
    if asset not in batch.assets:
        raise ValueError(f"{asset} is not an asset of batch {batch.name}")
    forward = settings_source is not None if forward_settings is None else forward_settings
    hooks = {
        "setup": _setup(batch), "advance": _advance, "job_record": _job_record, "job_end": _job_end,
        "stop": _stop, "recover": _recover, "public_state": default_public_state,
        "settings": None if settings_source is not None else (),
        "settings_source": settings_source, "apply_settings": _apply_settings if forward else None,
    }
    return Station(asset, actions=dict(actions or {}), **(hooks | fields))


def labware_actions(positions, *, allow_running=False):
    """load_labware 和 unload_labware。positions(device, parameters) 返回本设备的位置名列表（字符串）。"""

    def position_arg(device, parameters):
        return arg("string", "position on this device", enum=[str(name) for name in positions(device, parameters)])

    def load_arguments(device, parameters, plate):
        return {"labware": arg("string", "labware ID from list --kind labware"),
                "position": position_arg(device, parameters)}

    def unload_arguments(device, parameters, plate):
        return {"position": position_arg(device, parameters)}

    def require(view, values, checks):
        checks.append(LABWARE_CHECK.format(device=view["device"], position=values["position"]))

    def load(session, device, values):
        obj = session.station_object(device)
        obj.protocol.load(obj.layer, obj.layer_device, values["labware"], values["position"])
        return {"labware": values["labware"], "position": values["position"]}

    def unload(session, device, values):
        obj = session.station_object(device)
        labware = obj.protocol.unload(obj.layer, obj.layer_device, values["position"])
        return {"labware": labware, "position": values["position"]}

    def costs(values):
        return dict(LABWARE_COSTS)

    shared = {"synchronous": True, "needs_plate": False, "require": require, "duration": access_duration,
              "costs": costs, "budget": ("moves",), "allow_running": allow_running}
    returns = {"labware": {"description": "labware ID"}, "position": {"description": "position on this device"}}
    load_action = StationAction(
        name="load_labware", description="place labware from the bench at a position of this device",
        arguments=load_arguments, apply=load, returns=returns,
        preconditions=("labware on the bench, the position free and the device not faulted; this is a manual "
                       "placement, not a plate move"), **shared)
    unload_action = StationAction(
        name="unload_labware", description="return the labware at a position of this device to the bench",
        arguments=unload_arguments, apply=unload, allow_faulted=True, returns=returns,
        preconditions="labware at the position; allowed while the device is faulted", **shared)
    return {load_action.name: load_action, unload_action.name: unload_action}


def with_labware_actions(station, positions, *, allow_running=False):
    """cli_enabled = true 的实例才用的登记：默认登记加上装卸动作（Q4）。"""
    return replace(station, layout_opt_in=True,
                   actions=station.actions | labware_actions(positions, allow_running=allow_running))


# ---------------------------------------------------------------- 4 种调用协议

def _position(station, position):
    """理化族的位置名可能是整数（1、2）或文字（aqueous），命令行给的是字符串。"""
    for name in station.POSITIONS:
        if str(name) == position:
            return name
    return position


def _set_layer_time(cell, native_s):
    if native_s > cell.time_s:
        cell.advance_to(native_s)


ANALYTICAL = BatchProtocol(
    name="analytical",
    layer_device=lambda device, asset: asset,
    clock=lambda layer: layer.time_s,
    advance=lambda layer, native_s: layer.advance(native_s),
    record=lambda layer, name, kernel_id: layer.devices[name].job_result(kernel_id),
    start=lambda layer, name, verb, arguments: layer.call(name, verb, arguments)["job_id"],
    cancel=lambda layer, name: layer.call(name, "cancel"),
    recover=lambda layer, name: layer.call(name, "recover"),
    set_parameters=lambda layer, name, values: layer.call(name, "set_parameters", values),
    inspect=lambda layer, name: layer.devices[name].inspect(),
    load=lambda layer, name, labware, position: layer.dispatch(
        {"action": "place_vial", "vial_id": labware, "device": name, "position": position}),
    unload=lambda layer, name, position: layer.dispatch(
        {"action": "remove_vial", "device": name, "position": position})["vial_id"],
)

BIOPHYSICS = BatchProtocol(
    name="biophysics",
    layer_device=lambda device, asset: asset,
    clock=lambda layer: layer.time_s,
    advance=lambda layer, native_s: layer.advance(native_s),
    record=lambda layer, name, kernel_id: layer.devices[name].job_result(kernel_id),
    start=lambda layer, name, verb, arguments: layer.call(name, verb, arguments)["job_id"],
    cancel=lambda layer, name: layer.call(name, "cancel"),
    recover=lambda layer, name: layer.call(name, "recover"),
    set_parameters=lambda layer, name, values: layer.call(name, "set_parameters", values),
    inspect=lambda layer, name: layer.devices[name].inspect(),
    load=lambda layer, name, labware, position: layer.dispatch(
        {"action": "place_carrier", "carrier_id": labware, "device": name, "position": position}),
    unload=lambda layer, name, position: layer.dispatch(
        {"action": "remove_carrier", "device": name, "position": position})["carrier_id"],
)

PHYSCHEM = BatchProtocol(
    name="physchem",
    layer_device=lambda device, asset: device,
    clock=lambda layer: layer.cell.time_s,
    advance=lambda layer, native_s: _set_layer_time(layer.cell, native_s),
    record=lambda layer, name, kernel_id: deepcopy(layer.cell.stations[name].jobs[kernel_id]),
    start=lambda layer, name, verb, arguments: layer.call(name, verb, arguments)["job_id"],
    cancel=lambda layer, name: layer.call(name, "cancel"),
    recover=lambda layer, name: layer.call(name, "recover"),
    set_parameters=lambda layer, name, values: layer.call(name, "set_parameters", values),
    inspect=lambda layer, name: layer.cell.stations[name].public_state(),
    load=lambda layer, name, labware, position: layer.cell.load(
        name, _position(layer.cell.stations[name], position), labware),
    unload=lambda layer, name, position: layer.cell.unload(name, _position(layer.cell.stations[name], position)),
)

COMPOUND = BatchProtocol(
    name="compound_management",
    layer_device=lambda device, asset: device,
    clock=lambda layer: layer.cell.time_s,
    advance=lambda layer, native_s: _set_layer_time(layer.cell, native_s),
    record=lambda layer, name, kernel_id: deepcopy(layer.cell.devices[name].job(kernel_id)),
    start=lambda layer, name, verb, arguments: layer.call(name, verb, arguments)["job_id"],
    cancel=lambda layer, name: layer.call(name, "cancel"),
    recover=lambda layer, name: layer.call(name, "recover"),
    set_parameters=lambda layer, name, values: layer.call(name, "set_parameters", values),
    inspect=lambda layer, name: layer.cell.devices[name].inspect(),
    load=lambda layer, name, labware, position: layer.call(
        name, "load_labware", {"labware_id": labware, "port": position}),
    unload=lambda layer, name, position: layer.call(
        name, "unload_labware", {"port": position})["result"]["labware_id"],
)

PROTOCOLS = {protocol.name: protocol for protocol in (ANALYTICAL, BIOPHYSICS, PHYSCHEM, COMPOUND)}
