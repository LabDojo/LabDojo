"""Refrigerated plate centrifuge device for the centrifuge pelleting time window."""

from contextlib import ExitStack, contextmanager
from dataclasses import replace
from functools import cache
from math import isfinite
import tomllib

from labdojo.paths import ROOT
from labdojo.simulator.pellet_conditions import SpinConditions
from labdojo.simulator.plate_devices import Centrifuge, _format_out_of_range_rpm
from labdojo.simulator.run_workcell import Workcell
from labdojo.simulator.sample_clock import Conditions, air_temperature


CENTRIFUGE_5910RI_ASSET = "centrifuge_5910ri"
with (ROOT / "simulator" / "time_window_assets.toml").open("rb") as _file:
    ASSETS = tomllib.load(_file)["instruments"]


@cache
def centrifuge_5910ri_catalog():
    """Catalog entry for the refrigerated Eppendorf Centrifuge 5910 Ri opt-in station."""
    definition = ASSETS[CENTRIFUGE_5910RI_ASSET]
    with (ROOT / "instrument_assets.toml").open("rb") as file:
        entry = tomllib.load(file)["instruments"][definition["base_asset"]]
    parameters = entry["parameters"] | dict(definition["parameters"])
    entry["label"] = definition["label"]
    entry["parameters"] = parameters
    entry["ports"] = dict(entry["ports"]) | {"rotor_b": dict(entry["ports"]["rotor"])}
    entry["capabilities"] = list(dict.fromkeys([*entry["capabilities"], "precool_chamber"]))
    entry["commands"] = entry["commands"] | {
        "precool": {"states": ["idle"], "parameters": {}, "returns": "job_id"},
        "stop_precool": {"states": ["running"], "parameters": {}, "returns": "job_record"},
        "stop_spin": {"states": ["running"], "parameters": {}, "returns": "job_record"},
    }
    entry["settings"] = dict(entry.get("settings", {})) | {
        "temperature": {
            "type": "number",
            "unit": "°C",
            "default": parameters["default_temperature"],
            "range_from": ["parameters.min_temperature", "parameters.max_temperature"],
            "effect": "modelled",
            "description": "chamber temperature setpoint",
        },
    }
    entry["fidelity"] = dict(entry.get("fidelity", {})) | {"note": definition["note"]}
    entry["simulation"] = {
        "effects": [
            "Maintain chamber temperature along a linear ramp towards the setpoint while the lid is closed and hold it when idle.",
            "Precool the chamber to the temperature setpoint (Fast Temp); a plate inside the rotor cools with the chamber.",
            "Spin a seated plate at the requested RCF, supplying SpinConditions with rcf_g while spinning and 1.0 otherwise.",
            "Stopping a spin early settles the duration actually spun.",
        ],
        "constraints": [
            "The lid must be open to load or unload plates or change the counterbalance, and closed to precool or spin.",
            "Temperature setpoint range -11 to 40 C follows Eppendorf Centrifuge 5910 Ri operating manual sections 6.1.2 and 13.5.",
            "Without a counterbalance a spin stops at start with an imbalance fault and the plate is unchanged.",
        ],
        "faults": list(entry["simulation"]["faults"]),
    }
    entry["manual"] = {
        "purpose": "Precool and centrifuge a 96-well plate in a temperature-controlled S-4x750 plate rotor.",
        "principle": (
            "The refrigerated chamber tracks its temperature setpoint along a linear ramp when the lid is closed "
            "and holds the setpoint while idle. During a spin the seated plate receives SpinConditions with rcf_g "
            "equal to the spin RCF; otherwise rcf_g is 1.0."
        ),
        "sources": list(definition["sources"]),
        "limitations": [definition["note"]],
    }
    return entry


def _as_spin_conditions(ambient, *, rcf_g=1.0, **overrides):
    fields = {
        "temperature_c": None if ambient is None else ambient.temperature_c,
        "relative_humidity": None if ambient is None else ambient.relative_humidity,
        "shaking_accel_m_s2": 0.0 if ambient is None else ambient.shaking_accel_m_s2,
        "culture": False if ambient is None else ambient.culture,
        "ramp": None if ambient is None else ambient.ramp,
        "vapour_hpa": None if ambient is None else ambient.vapour_hpa,
        "drift": None if ambient is None else ambient.drift,
        "floor_c": None if ambient is None else ambient.floor_c,
        "rcf_g": float(rcf_g),
    }
    fields.update(overrides)
    return SpinConditions(**fields)


class Centrifuge5910Ri(Centrifuge):
    """Refrigerated Eppendorf 5910 Ri plate centrifuge with chamber ramp, precool and stop_spin."""

    key = CENTRIFUGE_5910RI_ASSET
    LINEAGE_ROLE = "inert"  # lineage (Workcell.lineage_gaps): cooling and spin keep each well's sample in place

    def __init__(self, asset, instance=None, *, seed=0, faults=None):
        super().__init__(asset, instance, seed=seed, faults=faults)
        rate = self.parameters["cooling_rate_c_min"]
        if type(rate) not in (int, float) or not isfinite(rate) or rate <= 0:
            raise ValueError("cooling_rate_c_min must be a positive finite number")
        ambient_c = self.parameters["ambient_temperature_c"]
        if type(ambient_c) not in (int, float) or not isfinite(ambient_c):
            raise ValueError("ambient_temperature_c must be a finite number")
        self._temperature_setpoint_c = self._validate_temperature(self.parameters["default_temperature"])
        start_c = float(ambient_c)
        if not self._access_open and start_c != self._temperature_setpoint_c:
            self._chamber_state = (self._temperature_setpoint_c, (0.0, start_c, self._cooling_rate_c_s()))
        else:
            self._chamber_state = (start_c, None)
        self._secondary_plate = None
        seats = instance.get("seats") if isinstance(instance, dict) else None
        self._secondary_seats = tuple(sorted(seats)) if isinstance(seats, dict) else ()

    @property
    def secondary_plate_id(self):
        return None if self._secondary_plate is None else self._secondary_plate.id

    def _extra_view(self):
        view = super()._extra_view()
        if self._secondary_seats:
            view["secondary_plate_id"] = self.secondary_plate_id
        return view

    def _validate_temperature(self, value):
        minimum = self.parameters["min_temperature"]
        maximum = self.parameters["max_temperature"]
        if type(value) not in (int, float) or not isfinite(value) or not minimum <= value <= maximum:
            raise ValueError(f"temperature setpoint must be from {minimum:g} to {maximum:g} °C")
        return float(value)

    def _cooling_rate_c_s(self):
        return float(self.parameters["cooling_rate_c_min"]) / 60.0

    def _advance_sample(self):
        if self.clock is not None and self._time_s >= self.clock.time_s:
            self.clock.advance_to(self._time_s)

    @contextmanager
    def _sync_clock(self, time_s):
        clock = self.clock
        if clock is not None and time_s >= clock.time_s:
            clock.advance_to(time_s)
        if clock is None or clock.content_history != "event_settled":
            yield
            return
        tracked = clock.tracked()
        plates = [plate for plate in (self._plate, self._secondary_plate) if plate is not None and plate.id in tracked]
        with ExitStack() as stack:
            for plate in plates:
                stack.enter_context(clock.settled(plate))
            yield

    def chamber_temperature_c(self, time_s=None):
        """Current chamber temperature in °C along the linear ramp, holding the setpoint when idle."""
        if time_s is None:
            time_s = max(self._time_s, self.clock.time_s) if self.clock is not None else self._time_s
        target_c, ramp = self._chamber_state
        return air_temperature(Conditions(temperature_c=target_c, ramp=ramp), time_s)

    def _update_chamber(self, now_s, *, active):
        current_c = self.chamber_temperature_c(now_s)
        if not active:
            self._chamber_state = (current_c, None)
            return
        target_c = self._temperature_setpoint_c
        ramp = None if current_c == target_c else (now_s, current_c, self._cooling_rate_c_s())
        self._chamber_state = (target_c, ramp)

    def chamber_state(self):
        """Public chamber state for CLI read and snapshots."""
        state = {
            "temperature_setpoint_c": self._temperature_setpoint_c,
            "displayed_temperature_c": self.chamber_temperature_c(),
            "running": self._state == "running",
        }
        if self._secondary_seats:
            state["secondary_plate_id"] = self.secondary_plate_id
        return state

    def load_secondary_plate(self, plate, asset_port="rotor_b"):
        self._require_state("load_plate")
        self._require_access(True)
        if asset_port != "rotor_b":
            raise ValueError(f"Unsupported secondary centrifuge seat: {asset_port}")
        if self._secondary_plate is not None:
            raise ValueError(f"Secondary rotor seat {asset_port} already holds plate {self._secondary_plate.id}")
        if plate.format not in self._accepts:
            raise ValueError(f"{self.id} does not accept {plate.format}")
        if self._counterbalance:
            raise ValueError(
                "Cannot load a plate into rotor_b while a counterbalance is loaded; remove_counterbalance first"
            )
        if self._plate is plate:
            raise ValueError(f"Plate {plate.id} is already seated in the primary rotor seat")
        self._secondary_plate = plate
        return self.inspect()

    def unload_secondary_plate(self, asset_port="rotor_b"):
        self._require_state("unload_plate")
        self._require_access(True)
        if asset_port != "rotor_b":
            raise ValueError(f"Unsupported secondary centrifuge seat: {asset_port}")
        if self._secondary_plate is None:
            raise ValueError(f"No plate is seated in secondary rotor seat {asset_port}")
        plate = self._secondary_plate
        self._secondary_plate = None
        return plate

    def load_counterbalance(self):
        self._require_state("load_counterbalance")
        self._require_access(True)
        if self._secondary_plate is not None:
            raise ValueError(
                f"Cannot load a counterbalance while plate {self._secondary_plate.id} is seated in rotor_b"
            )
        self._counterbalance = True
        return self.inspect()

    def _rotor_balanced(self):
        if self._plate is not None and self._secondary_plate is None:
            return self._counterbalance is True
        if self._plate is not None and self._secondary_plate is not None:
            return self._counterbalance is False and self._plate.format == self._secondary_plate.format
        return False

    def spin(self, rcf_g, duration_s, *, now_s=None):
        if self._secondary_plate is None:
            return super().spin(rcf_g, duration_s, now_s=now_s)
        self._require_state("spin")
        now_s = self._check_time(now_s)
        self._require_access(False)
        limit = min(self.parameters["plate_rotor_max_rcf_g"], self.parameters["max_rcf_g"])
        if type(rcf_g) not in (int, float) or not isfinite(rcf_g) or not 0 <= rcf_g <= limit:
            raise ValueError(f"rcf_g must be from 0 to {limit:g}")
        rcf_g = float(rcf_g)
        speed = self.speed_rpm_for(rcf_g)
        min_rpm = self.parameters["min_speed_rpm"]
        max_rpm = self.parameters["max_speed_rpm"]
        if not min_rpm <= speed <= max_rpm:
            shown_rpm = _format_out_of_range_rpm(speed, min_rpm, max_rpm)
            raise ValueError(f"rcf_g={rcf_g} needs {shown_rpm} rpm, outside the rotor speed range")
        min_dur = self.parameters["min_duration_s"]
        max_dur = self.parameters["max_duration_s"]
        if type(duration_s) not in (int, float) or not isfinite(duration_s) or not min_dur <= duration_s <= max_dur:
            raise ValueError(f"duration_s must be from {min_dur:g} to {max_dur:g}")
        duration_s = float(duration_s)
        if not self._rotor_balanced():
            self._faults.setdefault(len(self._jobs) + 1, "imbalance")
        parameters = {"rcf_g": rcf_g, "duration_s": duration_s, "speed_rpm": round(speed, 1)}
        return self._start_job("spin", now_s, duration_s, parameters)

    def set_temperature(self, temperature_c, *, now_s=None):
        """Update the chamber temperature setpoint, advancing the sample clock before changing conditions."""
        if self._state == "running":
            raise ValueError("Cannot change temperature while a job is running")
        value = self._validate_temperature(temperature_c)
        now_s = self._check_time(now_s)
        self.advance_to(now_s)
        self._advance_sample()
        self._temperature_setpoint_c = value
        if not self._access_open:
            self._update_chamber(self._time_s, active=True)
        return self.chamber_state()

    def _change_lid(self, command, is_open):
        self._require_state(command)
        if is_open != self._access_open:
            self._advance_sample()
            self._update_chamber(self._time_s, active=not is_open)
        return self._set_access(command, is_open)

    def open_lid(self):
        return self._change_lid("open_lid", True)

    def close_lid(self):
        return self._change_lid("close_lid", False)

    def precool(self, *, now_s=None):
        """Start a Fast Temp precool job; duration is derived from the chamber ramp to the setpoint.

        Allowed both with an empty rotor and with a plate seated in the rotor.
        """
        self._require_state("precool")
        now_s = self._check_time(now_s)
        self._require_access(False)
        self.advance_to(now_s)
        current_c = self.chamber_temperature_c(now_s)
        target_c = self._temperature_setpoint_c
        duration_s = abs(target_c - current_c) / self._cooling_rate_c_s() if current_c != target_c else 0.0
        parameters = {"target_temperature_c": target_c, "start_temperature_c": current_c, "duration_s": duration_s}
        job_id = self._start_job("precool", now_s, duration_s, parameters)
        self._update_chamber(now_s, active=True)
        if duration_s == 0.0 and self._active == job_id:
            self._finish(self._jobs[job_id], now_s)
        return job_id

    def stop_precool(self, *, now_s=None):
        """Stop an active precool job early, preserving the chamber temperature reached so far."""
        self._require_state("stop_precool")
        if self._active is None or self._jobs[self._active]["command"] != "precool":
            raise ValueError("No precool job is running")
        return self._stop("stop_precool", now_s)

    def stop_spin(self, *, now_s=None):
        """Stop an active spin job early and settle the dose actually spun."""
        self._require_state("stop_spin")
        if self._active is None or self._jobs[self._active]["command"] != "spin":
            raise ValueError("No spin job is running")
        return self._stop("stop_spin", now_s)

    def plate_conditions(self, ambient):
        """Return SpinConditions for a plate seated in the rotor.

        When the lid is open, the plate sees ambient conditions with rcf_g = 1.0.
        When the lid is closed, the plate sees the chamber temperature ramp (under time model 2)
        and rcf_g equal to the spin RCF while spinning, or 1.0 otherwise.
        """
        if self._access_open:
            return _as_spin_conditions(ambient, rcf_g=1.0)
        rcf_g = 1.0
        if self._active is not None:
            job = self._jobs[self._active]
            if job["command"] == "spin":
                rcf_g = float(job["parameters"]["rcf_g"])
        if self._model2():
            target_c, ramp = self._chamber_state
            return _as_spin_conditions(ambient, temperature_c=target_c, ramp=ramp, drift=None, floor_c=None,
                                       rcf_g=rcf_g)
        return _as_spin_conditions(ambient, temperature_c=self.chamber_temperature_c(), ramp=None, drift=None,
                                   floor_c=None, rcf_g=rcf_g)

    def _effect(self, job, elapsed_s, error):
        if job["command"] == "precool":
            end_s = job["started_s"] + elapsed_s
            displayed_c = self.chamber_temperature_c(end_s)
            return ({"precooled_s": elapsed_s, "displayed_temperature_c": displayed_c},
                    {"chamber_temperature_c": displayed_c})
        if error == "imbalance":
            return {"spun_s": 0.0}, {"droplets_recovered_ul": {}}
        if self._plate is None:
            return {"spun_s": elapsed_s}, {"droplets_recovered_ul": {}}
        public, hidden = super()._effect(job, elapsed_s, error)
        if self._secondary_plate is not None:
            fraction = min(1.0, job["parameters"]["rcf_g"] * elapsed_s / self.parameters["droplet_recovery_g_s"])
            sec_recovered = {}
            for name in sorted(self._secondary_plate.wells):
                well = self._secondary_plate.wells[name]
                if well.droplet_ul > 0:
                    back = well.droplet_ul if fraction >= 1 else well.droplet_ul * fraction
                    self._secondary_plate.wells[name] = replace(well, droplet_ul=well.droplet_ul - back)
                    sec_recovered[name] = back
            hidden["secondary_droplets_recovered_ul"] = sec_recovered
            spin_through = getattr(self._secondary_plate, "spin_through", None)
            if spin_through is not None:
                hidden["secondary_spin_columns"] = spin_through(job["parameters"]["rcf_g"], elapsed_s)
        return public, hidden


class DualSeatCentrifugeWorkcell(Workcell):
    """Workcell subclass propagating chamber ramp and spin RCF to both primary and secondary rotor seats."""

    LINEAGE_ROLE = "tracked"  # lineage (Workcell.lineage_gaps): inherits tracked pipetting; dual-seat routing is inert

    def _seat_initial_plate(self, port_id, plate):
        device = self.plate_devices.get(self.ports[port_id].get("device"))
        if isinstance(device, Centrifuge5910Ri):
            seat = self._transfer_seat(port_id, device, None)
            opened = self.set_access(device, True)
            try:
                self._load_device_plate(device, seat, plate)
            finally:
                if opened:
                    self.set_access(device, False)
            return
        super()._seat_initial_plate(port_id, plate)

    def plate_conditions(self):
        port = self.ports.get(self.location) if self.location is not None else None
        device = self.plate_devices.get(port.get("device")) if port else None
        if device is not None and (
            device._plate is self.plate
            or (isinstance(device, Centrifuge5910Ri) and device._secondary_plate is self.plate)
        ):
            return device.plate_conditions(self.ambient)
        return self.ambient

    def _extra_conditions(self, pid):
        port = self.ports.get(self.extra_locations[pid])
        device = self.plate_devices.get(port.get("device")) if port else None
        plate = self.extra_plates[pid]
        if device is not None and (
            device._plate is plate
            or (isinstance(device, Centrifuge5910Ri) and device._secondary_plate is plate)
        ):
            return device.plate_conditions(self.ambient)
        return self.ambient


def WORKCELL(catalog, layout, workflow):
    """H4 workcell factory: use DualSeatCentrifugeWorkcell only when a 5910 Ri declares seats."""
    has_dual_seat = any(
        instance.get("asset") == CENTRIFUGE_5910RI_ASSET
        and instance.get("cli_enabled") is True
        and bool(instance.get("seats"))
        for instance in layout.get("devices", {}).values()
    )
    if has_dual_seat:
        return DualSeatCentrifugeWorkcell(catalog, layout, workflow)
    return Workcell(catalog, layout, workflow)
