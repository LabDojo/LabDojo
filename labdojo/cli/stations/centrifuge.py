"""离心机的开关盖、装卸配重和离心。接口说明见 common.py。"""

from math import ceil, nextafter, pi, sqrt

from labdojo.simulator.device_commands import DefinedExecutionError, STANDARD_GRAVITY, START_COMMANDS
from labdojo.simulator.plate_devices import vendor_catalog

from .common import Station, StationAction, access_actions, access_duration, reject, require_access


_SPIN = START_COMMANDS["centrifuge"]["spin"]


def _counterbalance_action(load):
    def require(view, values, checks):
        fix = f"call {view['device']} open_lid first"
        try:
            require_access(view, "lid", True, fix)
        except DefinedExecutionError as error:
            # 共用互锁的消息只描述门盖，装卸配重保留本动作的提示。
            raise DefinedExecutionError("CommandRejected", "The lid must be open to change the counterbalance",
                                        fix) from error
        if view["state"]["counterbalance_loaded"] is load:
            if load:
                reject("CommandRejected", "A counterbalance is already loaded", "continue without loading it")
            reject("CommandRejected", "No counterbalance is loaded", "continue without removing it")

    def project(view, values, checks):
        view["state"]["counterbalance_loaded"] = load

    return StationAction(
        name="load_counterbalance" if load else "remove_counterbalance",
        description="load a counterbalance" if load else "remove the counterbalance",
        synchronous=True, needs_plate=False, require=require, duration=access_duration, project=project,
        returns_state=("counterbalance_loaded",),
        preconditions=f"device idle, lid open, {'no counterbalance loaded' if load else 'a counterbalance loaded'}",
        returns={"counterbalance_loaded": {"description": "whether the counterbalance is loaded after the action"}},
    )


def _spin_arguments(device, parameters, plate):
    radius_m = parameters["plate_rotor_radius_mm"] / 1000
    max_rpm = parameters["max_speed_rpm"]

    def force(rpm):
        return radius_m * (2 * pi * rpm / 60) ** 2 / STANDARD_GRAVITY

    maximum = min(parameters["plate_rotor_max_rcf_g"], parameters["max_rcf_g"], force(max_rpm))
    # 内核会将离心力换回转速，避免浮点舍入让公布的上限超过最高转速。
    while max_rpm > 0 and maximum > 0 and sqrt(maximum * STANDARD_GRAVITY / radius_m) * 60 / (2 * pi) > max_rpm:
        maximum = nextafter(maximum, 0.0)

    g = dict(_SPIN.arguments["g"])
    g.pop("exclusive_minimum")
    g["minimum"] = ceil(force(parameters["min_speed_rpm"]) * 1000) / 1000
    g["maximum"] = maximum
    return _SPIN.arguments | {"g": g}


def _require_spin(view, values, checks):
    require_access(view, "lid", False, f"call {view['device']} close_lid first")
    if view["state"].get("counterbalance_loaded") is False:
        checks.append("Load a counterbalance or the spin stops at start with an imbalance fault.")


def _start_spin(device_obj, values, settings):
    return device_obj.spin(values["g"], values["duration"])


def _spin_result(record, elapsed_s):
    return {"spun_s": elapsed_s} if elapsed_s is not None else {}


def _spin_accept(record):
    return {"speed_rpm": record["parameters"]["speed_rpm"]}


def _manual(catalog):
    return vendor_catalog(catalog)["centrifuge"]["manual"]


STATION = Station("centrifuge", access="lid", manual=_manual, actions={
    **access_actions("lid"),
    "load_counterbalance": _counterbalance_action(True),
    "remove_counterbalance": _counterbalance_action(False),
    "spin": StationAction(
        name="spin", description=_SPIN.description, synchronous=False, kernel_action="spin_plate",
        arguments=_spin_arguments, require=_require_spin, start=_start_spin, duration=lambda values: values["duration"],
        result=_spin_result, accept=_spin_accept, partial="spun_s",
        preconditions=("plate seated at this device, device idle, lid closed. Without a counterbalance the run "
                       "stops at start with an imbalance fault. A spin cannot be cancelled."),
        returns={"speed_rpm": {"unit": "rpm", "description": "rotor speed reported when the spin is accepted"},
                 "spun_s": {"unit": "s", "description": "time actually spun, once terminal"}},
    ),
})
