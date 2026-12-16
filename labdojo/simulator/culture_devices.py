"""Plate devices for the opt-in culture time-window workcell."""

from functools import cache
from math import isfinite
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator import culture_time_window
from labdojo.simulator.culture_clock import CultureConditions
from labdojo.simulator.plate_devices import CellImager, PlateDevice


INCUBATOR_ASSET = "culture_incubator"
IMAGER_ASSET = "culture_imager"
SETTING_UNITS = {"temperature": "°C", "co2": "%"}
with (ROOT / "simulator" / "time_window_assets.toml").open("rb") as file:
    ASSETS = tomllib.load(file)["instruments"]


def _base_catalog(asset):
    definition = ASSETS[asset]
    with (ROOT / "instrument_assets.toml").open("rb") as file:
        entry = tomllib.load(file)["instruments"][definition["base_asset"]]
    entry.update(label=definition["label"], parameters=dict(definition["parameters"]))
    return entry


@cache
def incubator_catalog():
    definition = ASSETS[INCUBATOR_ASSET]
    entry = _base_catalog(INCUBATOR_ASSET)
    entry.update(states=["idle"], capabilities=["hold_culture"])
    for command in ("incubate", "stop_incubation", "job_result", "recover"):
        del entry["commands"][command]
    for command in entry["commands"].values():
        command["states"] = ["idle"]
    entry["settings"] = {
        name: {"type": "number", "unit": unit, "default": entry["parameters"][f"default_{name}"],
               "range_from": [f"parameters.min_{name}", f"parameters.max_{name}"],
               "effect": "modelled" if name == "temperature" else "recorded",
               "description": f"chamber {name.upper() if name == 'co2' else name} setpoint"}
        for name, unit in SETTING_UNITS.items()
    }
    entry["fidelity"]["note"] = definition["note"]
    entry["simulation"] = {
        "effects": ["A seated plate continuously receives chamber conditions."],
        "constraints": ["Open the door to move the plate."], "faults": [],
    }
    entry["manual"] = {
        "purpose": "Hold a plate in a temperature and CO2 controlled chamber.",
        "principle": "The chamber supplies culture conditions continuously while the plate is seated.",
        "sources": [entry["fidelity"]["source"]],
        "limitations": [definition["note"]],
    }
    return entry


@cache
def imager_catalog():
    definition = ASSETS[IMAGER_ASSET]
    entry = _base_catalog(IMAGER_ASSET)
    entry["settings"] = {}
    for verb in ("open", "close"):
        entry["commands"][f"{verb}_tray"] = {"states": ["idle", "faulted"], "parameters": {},
                                            "returns": "device_state"}
    entry["fidelity"]["note"] = definition["note"]
    entry["simulation"]["effects"] = ["Return sampled confluence for each selected well."]
    entry["manual"] = {
        "purpose": "Estimate confluence from one field in each selected well.",
        "principle": "Confluence is the estimated fraction of the well area covered by attached cells.",
        "sources": definition["sources"],
        "limitations": [definition["note"]],
    }
    return entry


class CultureIncubator(PlateDevice):
    """Continuous chamber with discrete access events and no recovery waveform."""

    key = INCUBATOR_ASSET
    port = "shelf"
    access = "door"
    LINEAGE_ROLE = "inert"

    def __init__(self, asset, instance=None, *, seed=0, faults=None):
        super().__init__(asset, instance, seed=seed, faults=faults)
        self._setpoints = {name: self.parameters[f"default_{name}"] for name in SETTING_UNITS}
        self._validate_setpoints(self._setpoints)
        self._door_opened_s = None
        self._door_open_s = 0.0

    def _validate_setpoints(self, values):
        for name, value in values.items():
            minimum, maximum = (self.parameters[f"{limit}_{name}"] for limit in ("min", "max"))
            if type(value) not in (int, float) or not isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f"{name} setpoint must be from {minimum:g} to {maximum:g} {SETTING_UNITS[name]}")

    def _advance_sample(self):
        if self.clock is not None:
            self.clock.advance_to(self._time_s)

    def set_setpoints(self, values, *, now_s):
        self._validate_setpoints(values)
        self.advance_to(now_s)
        self._advance_sample()
        self._setpoints.update(values)

    def chamber_state(self):
        temperature = self._setpoints["temperature"]
        co2 = self._setpoints["co2"]
        floor = self.parameters["ambient_temperature_c"] + self.parameters["min_above_ambient_c"]
        return {"temperature_setpoint_c": temperature, "displayed_temperature_c": max(temperature, floor),
                "co2_setpoint_percent": co2, "displayed_co2_percent": co2}

    def plate_conditions(self, ambient):
        state = self.chamber_state()
        return CultureConditions(temperature_c=state["displayed_temperature_c"], culture=True,
                                 co2_percent=state["displayed_co2_percent"])

    def _change_door(self, command, is_open):
        self._require_state(command)
        if is_open != self._access_open:
            self._advance_sample()
            if is_open:
                self._door_opened_s = self._time_s
            else:
                self._door_open_s += self._time_s - self._door_opened_s
                self._door_opened_s = None
        return self._set_access(command, is_open)

    def open_door(self):
        return self._change_door("open_door", True)

    def close_door(self):
        return self._change_door("close_door", False)

    def door_open_duration_s(self):
        """Evaluator total, including the elapsed portion of an open door event."""
        if self._door_opened_s is None:
            return self._door_open_s
        now_s = max(self._time_s, self.clock.time_s) if self.clock is not None else self._time_s
        return self._door_open_s + (now_s - self._door_opened_s)


class CultureImager(CellImager):
    """Ambient plate seat with the culture prototype's confluence observation."""

    key = IMAGER_ASSET
    access = "tray"

    def _check_parameters(self):
        PlateDevice._check_parameters(self)
        if self.parameters["seconds_per_capture"] <= 0:
            raise ValueError("seconds_per_capture must be positive")

    def open_tray(self):
        return self._set_access("open_tray", True)

    def close_tray(self):
        return self._set_access("close_tray", False)

    def start_capture(self, wells, *, now_s=None):
        self._require_access(False)
        return super().start_capture(wells, now_s=now_s)

    def _effect(self, job, elapsed_s, error):
        if error:
            return {}, {}
        observation = culture_time_window._OBSERVATIONS["confluence"]
        rows = [
            {"well": name, "confluence": observation.observe(self._plate.wells.get(name), rng=self._rng,
                                                            area_mm2=self._plate.well_area_mm2)}
            for name in job["parameters"]["wells"]
        ]
        return {"measurements": rows}, {}
