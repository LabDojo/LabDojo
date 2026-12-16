"""Explicit access to the continuous culture chamber."""

from labdojo.simulator.culture_devices import ASSETS, INCUBATOR_ASSET, SETTING_UNITS, incubator_catalog

from .common import Station, access_actions


def _workcell_factory():
    from labdojo.simulator.time_window_workcell import WORKCELL

    return WORKCELL


def _setup(session, device):
    chamber = session.device_object(device)
    session.settings[device].update({name: chamber.parameters[f"default_{name}"] for name in SETTING_UNITS})
    return chamber


def _apply_settings(session, device, values):
    session.device_object(device).set_setpoints(values, now_s=session.workcell.time_s)


def _settings_source(session, device):
    chamber = session.device_object(device)
    return {name: spec | {"default": chamber.parameters[f"default_{name}"]}
            for name, spec in incubator_catalog()["settings"].items()}


STATION = Station(
    INCUBATOR_ASSET, layout_opt_in=True, explicit_only=True, access="door", recoverable=False,
    access_duration_s=ASSETS[INCUBATOR_ASSET]["access_duration_s"], catalog_entry=incubator_catalog,
    workcell_factory=_workcell_factory, setup=_setup, settings_source=_settings_source, apply_settings=_apply_settings,
    public_state=lambda chamber: chamber.chamber_state(),
    evaluator_state=lambda chamber: {"door_open_duration_s": chamber.door_open_duration_s()},
    actions=access_actions("door"),
)
