"""Opt-in CLI station for the refrigerated Eppendorf Centrifuge 5910 Ri."""

from math import ceil, nextafter, pi, sqrt

from labdojo.simulator.device_commands import DefinedExecutionError, STANDARD_GRAVITY, START_COMMANDS
from labdojo.simulator.pellet_devices import ASSETS, CENTRIFUGE_5910RI_ASSET, centrifuge_5910ri_catalog

from .common import Station, StationAction, access_actions, access_duration, reject, require_access


_SPIN = START_COMMANDS["centrifuge"]["spin"]


def _counterbalance_action(load):
    def require(view, values, checks):
        fix = f"call {view['device']} open_lid first"
        try:
            require_access(view, "lid", True, fix)
        except DefinedExecutionError as error:
            raise DefinedExecutionError("CommandRejected", "The lid must be open to change the counterbalance",
                                        fix) from error
        if view["state"]["counterbalance_loaded"] is load:
            if load:
                reject("CommandRejected", "A counterbalance is already loaded", "continue without loading it")
            reject("CommandRejected", "No counterbalance is loaded", "continue without removing it")
        if load and view["state"].get("secondary_plate_id") is not None:
            reject(
                "CommandRejected",
                "Cannot load a counterbalance while a secondary plate is seated",
                f"move plate {view['state']['secondary_plate_id']} off the secondary rotor seat first",
            )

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
    while max_rpm > 0 and maximum > 0 and sqrt(maximum * STANDARD_GRAVITY / radius_m) * 60 / (2 * pi) > max_rpm:
        maximum = nextafter(maximum, 0.0)

    g = dict(_SPIN.arguments["g"])
    g.pop("exclusive_minimum")
    g["minimum"] = ceil(force(parameters["min_speed_rpm"]) * 1000) / 1000
    g["maximum"] = maximum
    return _SPIN.arguments | {"g": g}


def _require_spin(view, values, checks):
    require_access(view, "lid", False, f"call {view['device']} close_lid first")
    state = view["state"]
    if "secondary_plate_id" not in state:
        if state.get("counterbalance_loaded") is False:
            checks.append("Load a counterbalance or the spin stops at start with an imbalance fault.")
        return
    has_primary = state.get("plate_id") is not None
    has_secondary = state.get("secondary_plate_id") is not None
    balanced = (
        (has_primary and not has_secondary and state.get("counterbalance_loaded") is True)
        or (has_primary and has_secondary and state.get("counterbalance_loaded") is False)
    )
    if not balanced:
        checks.append(
            "Balance the rotor with a counterbalance or a matching second plate, "
            "or the spin stops at start with an imbalance fault."
        )


def _move_require(state, port, role, checks, *, asset_port=None):
    if role == "target" and asset_port == "rotor_b" and state.get("counterbalance_loaded") is True:
        reject(
            "CommandRejected",
            "Cannot load a plate into rotor_b while a counterbalance is loaded",
            "call remove_counterbalance first",
        )


def _workcell_factory():
    from labdojo.simulator.pellet_devices import WORKCELL

    return WORKCELL


def _start_spin(device_obj, values, settings):
    return device_obj.spin(values["g"], values["duration"])


def _spin_result(record, elapsed_s):
    return {"spun_s": elapsed_s} if elapsed_s is not None else {}


def _spin_accept(record):
    return {"speed_rpm": record["parameters"]["speed_rpm"]}


def _require_precool(view, values, checks):
    require_access(view, "lid", False, f"call {view['device']} close_lid first")


def _start_precool(device_obj, values, settings):
    return device_obj.precool()


def _precool_result(record, elapsed_s):
    if elapsed_s is None:
        return {}
    out = {"precooled_s": elapsed_s}
    displayed = record.get("result", {}).get("displayed_temperature_c")
    if displayed is not None:
        out["displayed_temperature_c"] = displayed
    return out


def _require_stop_spin(view, values, checks):
    active = view["devices"][view["device"]]["active_job"]
    if active is None or active["action"] != "spin":
        reject("NoActiveJob", "There is no running spin job", "start a spin or inspect job status")
    if active["status"] == "runtime_check":
        checks.append(f"Verify whether {active['job']} can still be stopped.")


def _project_stop_spin(view, values, checks):
    device = view["devices"][view["device"]]
    if device["active_job"]["status"] == "running":
        device["active_job"]["status"] = "cancelled"
    device["active_job"] = None
    device["public_state"]["state"] = "idle"
    device["public_state"]["running"] = False


def _stop_spin(session, device, values):
    from ..visibility import public_result

    job = session.active_job(device)
    session.device_object(device).stop_spin(now_s=session.workcell.time_s)
    session.finish(job, cancelled=True)
    return public_result(job)


def _setup(session, device):
    centrifuge = session.device_object(device)
    session.settings[device]["temperature"] = centrifuge.parameters["default_temperature"]
    return centrifuge


def _settings_source(session, device):
    centrifuge = session.device_object(device)
    settings = dict(centrifuge_5910ri_catalog()["settings"])
    settings["temperature"] = settings["temperature"] | {"default": centrifuge.parameters["default_temperature"]}
    return settings


def _apply_settings(session, device, values):
    if "temperature" in values:
        session.device_object(device).set_temperature(values["temperature"], now_s=session.workcell.time_s)


STATION = Station(
    CENTRIFUGE_5910RI_ASSET, layout_opt_in=True, explicit_only=True, access="lid",
    access_duration_s=ASSETS[CENTRIFUGE_5910RI_ASSET]["access_duration_s"],
    secondary_seat_requires_access=True,
    workcell_factory=_workcell_factory,
    catalog_entry=centrifuge_5910ri_catalog,
    setup=_setup, settings_source=_settings_source, apply_settings=_apply_settings,
    public_state=lambda centrifuge: centrifuge.chamber_state(),
    move_require=_move_require,
    actions={
        **access_actions("lid"),
        "load_counterbalance": _counterbalance_action(True),
        "remove_counterbalance": _counterbalance_action(False),
        "precool": StationAction(
            name="precool",
            description="Precool or equilibrate the centrifuge chamber to the temperature setpoint.",
            synchronous=False, kernel_action="precool_chamber",
            require=_require_precool, start=_start_precool, cancel="stop_precool",
            duration=None, result=_precool_result, partial="precooled_s",
            preconditions=(
                "plate seated at this device, device idle, lid closed. Duration is decided by the chamber ramp; "
                "cancel stops early and keeps the temperature reached so far."
            ),
            returns={
                "precooled_s": {"unit": "s", "description": "time spent precooling, once terminal"},
                "displayed_temperature_c": {"unit": "°C", "description": "displayed chamber temperature once terminal"},
            },
        ),
        "spin": StationAction(
            name="spin", description=_SPIN.description, synchronous=False, kernel_action="spin_plate",
            arguments=_spin_arguments, require=_require_spin, start=_start_spin, cancel="stop_spin",
            duration=lambda values: values["duration"], result=_spin_result, accept=_spin_accept, partial="spun_s",
            preconditions=(
                "plate seated at this device, device idle, lid closed. Without a counterbalance the run stops at "
                "start with an imbalance fault. cancel or stop_spin stops early and settles the spun dose."
            ),
            returns={
                "speed_rpm": {"unit": "rpm", "description": "rotor speed reported when the spin is accepted"},
                "spun_s": {"unit": "s", "description": "time actually spun, once terminal"},
            },
        ),
        "stop_spin": StationAction(
            name="stop_spin", description="Stop a running spin early and settle the spun dose.",
            synchronous=True, needs_plate=False, allow_running=True,
            require=_require_stop_spin, apply=_stop_spin, project=_project_stop_spin,
            preconditions="a spin job on this centrifuge is running",
            returns={
                "job": {"description": "stopped job handle"},
                "status": {"description": "cancelled"},
                "spun_s": {"unit": "s", "description": "time actually spun before stopping"},
            },
        ),
    },
)
