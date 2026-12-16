"""Opt-in official_ops control layer of the Wave 3B-2a biophysics instruments.

Covers the Biacore T200, PEAQ-ITC Automated, DynaPro PR3, Uncle and Maurice. With official_ops=False nothing here
adds instance state, draws noise or changes a result: every hook returns early. With official_ops=True a device gets
its vendor door interlock, standby, cancellable preparation jobs (partial settlement on early cancel) and hidden
preparation deficits that the run models turn into observable artefacts. Hidden magnitudes come from hashed draws so
the device noise stream (_rng) keeps its consumption order.
"""

from copy import deepcopy

from labdojo.simulator.biophysics.constants import (
    _BIACORE_IH, _BIACORE_SH, _DLS_UG, _ITC_BR, _ITC_G, _MAURICE, _UNCLE_BR,
)
from labdojo.simulator.biophysics.runtime import DeviceFault, _hash_uniform
from labdojo.simulator.biophysics.settings import ValidationError

_PROJECT_OPS = "official_ops calibration choice of this project"

# Standalone evidence table (not a *PARAMETERS table: biophysics_devices.PARAMETERS and parameter_evidence.md stay unchanged).
OFFICIAL_OPS_DEFAULTS = {
    "spr.prime_min_s": {"value": 120.0, "unit": "s", "evidence": "assumption",
                        "source": f"{_BIACORE_IH}: Prime before a run; {_PROJECT_OPS}"},
    "spr.normalize_min_s": {"value": 60.0, "unit": "s", "evidence": "assumption",
                            "source": f"{_BIACORE_SH}: Normalize with 70 % glycerol; {_PROJECT_OPS}"},
    "spr.desorb_min_s": {"value": 90.0, "unit": "s", "evidence": "assumption",
                         "source": f"{_BIACORE_IH}: Desorb maintenance of the IFC and needle; {_PROJECT_OPS}"},
    "spr.bubble_spike_ru": {"range": (15.0, 40.0), "unit": "RU", "evidence": "assumption",
                            "source": f"{_BIACORE_IH}: air spikes in unprimed flow cells (S2 hidden amplitude)"},
    "spr.bubble_spikes_per_cycle": {"value": 3, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "spr.bubble_drift_ru_min": {"value": 2.5, "unit": "RU/min", "evidence": "assumption", "source": _PROJECT_OPS},
    "spr.detector_mismatch": {"range": (0.08, 0.15), "unit": "1", "evidence": "assumption",
                              "source": f"{_BIACORE_SH}: un-normalized refractive response between flow cells (S2 hidden)"},
    "spr.ifc_carryover_ru": {"range": (8.0, 20.0), "unit": "RU", "evidence": "assumption",
                             "source": f"{_BIACORE_IH}: protein carryover in an un-desorbed IFC (S2 hidden)"},
    "spr.carryover_decay_per_cycle": {"value": 0.6, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "itc.wash_min_s": {"value": 120.0, "unit": "s", "evidence": "assumption",
                       "source": f"{_ITC_BR}: automated detergent and methanol cell cleaning; {_PROJECT_OPS}"},
    "itc.rinse_effectiveness": {"value": 0.3, "unit": "1", "evidence": "assumption",
                                "source": f"{_ITC_G}: water rinse leaves adsorbed ligand; {_PROJECT_OPS}"},
    "itc.equilibrate_min_s": {"value": 90.0, "unit": "s", "evidence": "assumption",
                              "source": f"{_ITC_G}: thermal equilibration before the first injection; {_PROJECT_OPS}"},
    "itc.temperature_tolerance_c": {"value": 0.5, "unit": "°C", "evidence": "assumption", "source": _PROJECT_OPS},
    "itc.residue_site_fraction": {"range": (0.22, 0.35), "unit": "1", "evidence": "assumption",
                                  "source": f"{_ITC_G}: binding sites blocked by residual ligand (S2 hidden)"},
    "itc.equilibration_drift_ucal_s_h": {"range": (0.8, 1.6), "unit": "µcal/s/h", "evidence": "assumption",
                                         "source": f"{_ITC_G}: baseline drift of an unequilibrated cell (S2 hidden)"},
    "itc.thermal_ripple_ucal_s": {"range": (0.4, 0.8), "unit": "µcal/s", "evidence": "assumption",
                                  "source": f"{_ITC_G}: thermal ripple of an unequilibrated cell (S2 hidden)"},
    "dls.equilibrate_min_s": {"value": 90.0, "unit": "s", "evidence": "assumption",
                              "source": f"{_DLS_UG}: plate temperature equilibration; {_PROJECT_OPS}"},
    "dls.optics_min_s": {"value": 30.0, "unit": "s", "evidence": "assumption",
                         "source": f"{_DLS_UG}: laser power and APD dark count check; {_PROJECT_OPS}"},
    "dls.temperature_tolerance_c": {"value": 0.5, "unit": "°C", "evidence": "assumption", "source": _PROJECT_OPS},
    "dls.convection_radius_bias": {"range": (0.12, 0.2), "unit": "1", "evidence": "assumption",
                                   "source": f"{_DLS_UG}: convection in an unequilibrated well (S2 hidden)"},
    "dls.convection_pdi_add": {"range": (0.08, 0.12), "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "dls.convection_sos_factor": {"value": 4.0, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "dls.laser_drift_fraction": {"range": (0.6, 0.8), "unit": "1", "evidence": "assumption",
                                 "source": f"{_DLS_UG}: correlation amplitude lost before the optics check (S2 hidden)"},
    "uncle.laser_min_s": {"value": 60.0, "unit": "s", "evidence": "assumption",
                          "source": f"{_UNCLE_BR}: 266/473/660 nm laser warm-up; {_PROJECT_OPS}"},
    "uncle.seal_min_s": {"value": 20.0, "unit": "s", "evidence": "assumption",
                         "source": f"{_UNCLE_BR}: Uni seal inspection; {_PROJECT_OPS}"},
    "uncle.unready_noise_factor": {"value": 3.0, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "uncle.leak_onset_c": {"value": 65.0, "unit": "°C", "evidence": "assumption",
                           "source": f"{_UNCLE_BR}: evaporation of a leaking Uni at high temperature; {_PROJECT_OPS}"},
    "uncle.leak_sls_gain_per_c": {"value": 0.25, "unit": "1/°C", "evidence": "assumption", "source": _PROJECT_OPS},
    "uncle.leak_bcm_drop_nm_per_c": {"value": 0.08, "unit": "nm/°C", "evidence": "assumption", "source": _PROJECT_OPS},
    "maurice.prime_min_s": {"value": 90.0, "unit": "s", "evidence": "assumption",
                            "source": f"{_MAURICE}: cartridge priming before a batch; {_PROJECT_OPS}"},
    "maurice.check_min_s": {"value": 30.0, "unit": "s", "evidence": "assumption",
                            "source": f"{_MAURICE}: cartridge read and high-voltage check; {_PROJECT_OPS}"},
    "maurice.unprimed_sigma_factor": {"value": 2.4, "unit": "1", "evidence": "assumption",
                                      "source": f"{_MAURICE}: focusing broadening in an unprimed capillary"},
    "maurice.faulty_noise_factor": {"value": 4.0, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "maurice.faulty_sigma_factor": {"value": 1.3, "unit": "1", "evidence": "assumption", "source": _PROJECT_OPS},
    "maurice.hidden_fault_probability": {"value": 0.4, "unit": "1", "evidence": "assumption",
                                         "source": "share of bench cartridges with a hidden high-impedance capillary (S2)"},
    "maurice.guaranteed_injections": {"value": 100, "unit": "injections", "evidence": "spec", "source": _MAURICE},
}


def _v(name):
    return OFFICIAL_OPS_DEFAULTS[name]["value"]


def _range(name):
    return OFFICIAL_OPS_DEFAULTS[name]["range"]


def _number(description, unit, low, high, default):
    return {"type": "number", "unit": unit, "minimum": low, "maximum": high, "required": False,
            "description": f"{description} (default {default} {unit})"}


def _make_start(verb):
    def start(self, arguments, method):
        return self._start_prep(verb, arguments, method)
    start.__name__ = f"_official_start_{verb}"
    return start


class OfficialOpsMixin:
    """Door interlock, standby and preparation jobs; the class attribute OFFICIAL describes one instrument."""

    OFFICIAL = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        spec = cls.__dict__.get("OFFICIAL")
        if spec:
            for verb in spec["preps"]:
                setattr(cls, f"_official_start_{verb}", _make_start(verb))

    def __init__(self, station, **options):
        super().__init__(station, **options)
        if self.official_ops:
            self._ops = self._official_initial()

    # ---------------------------------------------------- state
    def _ambient(self):
        return self.station.ambient_c if self.station is not None else 22.0

    def _hidden_draw(self, key, name):
        low, high = _range(name)
        return low + (high - low) * _hash_uniform(self._seed, self.asset, "official_ops", key)

    def _official_hidden(self):
        return {}

    def _official_initial(self):
        spec = self.OFFICIAL
        ops = {"door_open": spec["door"]["initial"], "standby": False, "res": {}, "temp": {}, "flag": {},
               "reveal": {}, "prep": None, "hidden": self._official_hidden()}
        for prep in spec["preps"].values():
            if prep["kind"] == "residual":
                ops["res"][prep["key"]] = 1.0
            elif prep["kind"] == "temperature":
                ops["temp"][prep["key"]] = self._ambient()
                ops["flag"][prep["flag"]] = False
            else:
                ops["flag"][prep["flag"]] = False
        return ops

    def _official_reset(self, name):
        ops = self._ops
        if name in ops["res"]:
            ops["res"][name] = 1.0
        elif name in ops["flag"]:
            ops["flag"][name] = False
            ops["reveal"].pop(name, None)

    # ---------------------------------------------------- command surface
    def official_commands(self):
        if not self.official_ops:
            return ()
        return (*self.official_immediate_commands(), *self.official_start_commands())

    def official_immediate_commands(self):
        if not self.official_ops:
            return ()
        door = self.OFFICIAL["door"]
        return (door["open"], door["close"], "standby")

    def official_start_commands(self):
        if not self.official_ops:
            return {}
        out = {}
        for verb, prep in self.OFFICIAL["preps"].items():
            args = {"duration_s": _number("preparation duration", "s", prep["min_s"], prep["max_s"], prep["default_s"])}
            if prep["kind"] == "temperature":
                low, high, default = prep["target"]
                args = {"target_temperature_c": _number("target temperature", "°C", low, high, default)} | args
            if "enum" in prep:
                name, values, default = prep["enum"]
                args[name] = {"type": "string", "required": False,
                              "description": f"one of {', '.join(values)} (default {default})"}
            out[verb] = (prep["description"], args, f"_official_start_{verb}")
        return out

    def official_command_specs(self):
        if not self.official_ops:
            return {}
        door = self.OFFICIAL["door"]
        specs = {
            door["open"]: {"kind": "official_op", "uses_command": False, "arguments": {},
                           "description": f"open the {door['label']} (allowed when idle or faulted)"},
            door["close"]: {"kind": "official_op", "uses_command": False, "arguments": {},
                            "description": f"close the {door['label']} before preparations or runs (allowed when idle or faulted)"},
            "standby": {"kind": "official_op", "uses_command": False, "arguments": {},
                        "description": "put the instrument into standby (its preparations must be repeated)"},
        }
        for verb, (description, args, _) in self.official_start_commands().items():
            specs[verb] = {"kind": "start", "description": description, "uses_command": True, "arguments": args}
        return specs

    def execute_official_immediate(self, verb, arguments):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        self.station._no_arguments(arguments)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")
        ops, door = self._ops, self.OFFICIAL["door"]
        if verb == door["open"]:
            ops["door_open"] = True
            for name in door["clears"]:
                self._official_reset(name)
            return {door["flag"]: True}
        if verb == door["close"]:
            ops["door_open"] = False
            return {door["flag"]: False}
        if verb == "standby":
            if self._state == "faulted":
                raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
            ops["standby"] = True
            for name in self.OFFICIAL["standby_clears"]:
                self._official_reset(name)
            for key in ops["temp"]:
                ops["temp"][key] = self._ambient()
            return {"standby": True}
        raise AssertionError(verb)

    # ---------------------------------------------------- preparation jobs
    def _official_require_door_closed(self, action):
        door = self.OFFICIAL["door"]
        if self._ops["door_open"]:
            raise DeviceFault(door["error"], f"{self.id} {door['label']} is open", f"call {door['close']} before {action}")

    def _start_prep(self, verb, arguments, method):
        if not self.official_ops:
            raise DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        prep, ops = self.OFFICIAL["preps"][verb], self._ops
        self._official_require_door_closed(verb)
        if prep.get("awake") and ops["standby"]:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby",
                              f"run {self.OFFICIAL['wake']} before {verb}")
        if prep.get("carrier") and self.positions.get(prep["carrier"]) is None:
            raise DeviceFault("CartridgeMissing" if prep["carrier"] == "cartridge" else "CarrierMissing",
                              f"no carrier at {prep['carrier']}", f"place a carrier at {prep['carrier']} first")
        mode = None
        if "enum" in prep:
            name, values, default = prep["enum"]
            mode = arguments.get(name, default)
            if mode not in values:
                raise ValidationError(name, f"{name}={mode!r} is not allowed", f"use one of {', '.join(values)}")
        duration = float(arguments.get("duration_s", prep["default_s"]))
        target = None
        if prep["kind"] == "temperature":
            target = float(arguments.get("target_temperature_c", prep["target"][2]))
        job_id = self.begin(verb, arguments, method, duration)
        if prep.get("wakes"):
            ops["standby"] = False
        t0 = self.station.time_s
        ops["prep"] = {"verb": verb, "t0": t0, "duration_s": duration, "mode": mode, "target": target,
                       "start_temp": ops["temp"].get(prep.get("key")) if prep["kind"] == "temperature" else None}
        self._schedule(t0 + duration, self._finish_prep)
        return job_id

    def _official_effectiveness(self, prep_state):
        return 1.0

    def _official_reveal(self, flag):
        return {}

    def _settle_prep(self, elapsed, completed):
        ops = self._ops
        state, ops["prep"] = ops["prep"], None
        prep = self.OFFICIAL["preps"][state["verb"]]
        threshold = prep["threshold"]
        enough = completed and elapsed >= threshold - 1e-9
        result = {"elapsed_s": round(elapsed, 3)}
        if prep["kind"] == "residual":
            key = prep["key"]
            effectiveness = self._official_effectiveness(state)
            if enough and effectiveness >= 1.0:
                ops["res"][key] = 0.0
                for name in prep.get("clears_on_done", ()):
                    self._official_reset(name)
            else:
                remaining = ops["res"][key] * (1.0 - effectiveness * min(1.0, elapsed / threshold))
                # An interrupted job never reports a ready state.
                ops["res"][key] = remaining if completed or ops["res"][key] <= 0 else max(remaining, 1e-3)
            result[prep["flag"]] = ops["res"][key] <= 0
            if state["mode"] is not None:
                result[prep["enum"][0]] = state["mode"]
        elif prep["kind"] == "temperature":
            fraction = min(1.0, elapsed / max(state["duration_s"], 1e-9))
            temperature = state["start_temp"] + (state["target"] - state["start_temp"]) * fraction
            ops["temp"][prep["key"]] = temperature
            ops["flag"][prep["flag"]] = enough
            result[prep["flag"]] = enough
            result[prep["temp_flag"]] = round(temperature, 3)
        else:
            ops["flag"][prep["flag"]] = enough
            reveal = self._official_reveal(prep["flag"]) if enough else None
            if reveal:
                ops["reveal"][prep["flag"]] = reveal
            else:
                ops["reveal"].pop(prep["flag"], None)
            result[prep["flag"]] = enough
            result.update(reveal or {key: None for key in prep["reveal_keys"]})
        result["standby"] = ops["standby"]
        return result

    def _finish_prep(self):
        state = self._ops["prep"]
        if state is None:
            return
        failed = bool(self._truth[self._active].get("fault"))
        result = self._settle_prep(self.station.time_s - state["t0"], not failed)
        self.finish(result)

    def cancel(self):
        if self.official_ops and self._ops["prep"] is not None:
            self._settle_prep(max(0.0, self.station.time_s - self._ops["prep"]["t0"]), False)
        return super().cancel()

    # ---------------------------------------------------- runs, positions and views
    def _official_run_context(self, ops, method):
        return {}

    def _official_gate(self, method, action):
        """Interlocks of a run command; returns the preparation snapshot the run models use (official_ops only)."""
        ops = self._ops
        self._official_require_door_closed(action)
        if ops["standby"]:
            raise DeviceFault("DeviceInStandby", f"{self.id} is in standby", f"run {self.OFFICIAL['wake']} before {action}")
        snapshot = {"res": dict(ops["res"]), "flag": dict(ops["flag"]), "temp": dict(ops["temp"]),
                    "hidden": dict(ops["hidden"])}
        snapshot.update(self._official_run_context(snapshot, method))
        return snapshot

    def _official_position_changed(self, position):
        pass

    def place(self, position, carrier):
        super().place(position, carrier)
        if self.official_ops:
            self._official_position_changed(position)

    def remove(self, position):
        carrier = super().remove(position)
        if self.official_ops:
            self._official_position_changed(position)
        return carrier

    def _official_view(self):
        ops, spec = self._ops, self.OFFICIAL
        view = {spec["door"]["flag"]: ops["door_open"], "standby": ops["standby"]}
        for prep in spec["preps"].values():
            if prep["kind"] == "residual":
                view[prep["flag"]] = ops["res"][prep["key"]] <= 0
            elif prep["kind"] == "temperature":
                view[prep["flag"]] = ops["flag"][prep["flag"]]
                view[prep["temp_flag"]] = round(ops["temp"][prep["key"]], 3)
            else:
                view[prep["flag"]] = ops["flag"][prep["flag"]]
                reveal = ops["reveal"].get(prep["flag"])
                for key in prep["reveal_keys"]:
                    view[key] = deepcopy(reveal[key]) if reveal else None
        return view

    def inspect(self):
        view = super().inspect()
        if self.official_ops:
            view["official_ops"] = self._official_view()
        return view

    def truth(self):
        out = super().truth()
        if self.official_ops:
            out["official_ops"] = {"residuals": dict(self._ops["res"]), "hidden": deepcopy(self._ops["hidden"]),
                                   "temperatures": dict(self._ops["temp"])}
        return out


def biacore_spec():
    return {
        "door": {"flag": "compartment_open", "open": "open_compartment", "close": "close_compartment",
                 "error": "CompartmentOpen", "label": "sample compartment door", "initial": False, "clears": ("bubble",)},
        "wake": "prime_system",
        "preps": {
            "prime_system": {"kind": "residual", "key": "bubble", "flag": "system_primed", "threshold": _v("spr.prime_min_s"),
                             "default_s": 180.0, "min_s": 20.0, "max_s": 600.0, "wakes": True,
                             "description": "prime the IFC and flow cells with running buffer to remove air"},
            "normalize_detector": {"kind": "residual", "key": "mismatch", "flag": "detector_normalized",
                                   "threshold": _v("spr.normalize_min_s"), "default_s": 90.0, "min_s": 15.0, "max_s": 300.0,
                                   "awake": True, "description": "normalize the detector response with 70 % glycerol"},
            "desorb": {"kind": "residual", "key": "carryover", "flag": "desorbed", "threshold": _v("spr.desorb_min_s"),
                       "default_s": 120.0, "min_s": 20.0, "max_s": 600.0, "wakes": True, "clears_on_done": ("bubble",),
                       "description": "desorb protein carryover from the IFC and needle (prime again afterwards)"},
        },
        "standby_clears": ("bubble", "mismatch"),
    }


def itc_spec():
    return {
        "door": {"flag": "deck_cover_open", "open": "open_deck_cover", "close": "close_deck_cover", "error": "DeckCoverOpen",
                 "label": "deck cover", "initial": False, "clears": ("cell_equilibrated",)},
        "wake": "equilibrate_cell",
        "preps": {
            "wash_cell": {"kind": "residual", "key": "residue", "flag": "cell_clean", "threshold": _v("itc.wash_min_s"),
                          "default_s": 180.0, "min_s": 20.0, "max_s": 600.0, "wakes": True,
                          "enum": ("wash_mode", ("rinse", "detergent", "methanol"), "detergent"),
                          "description": "clean the sample cell and syringe (detergent or methanol remove residual ligand)"},
            "equilibrate_cell": {"kind": "temperature", "key": "cell", "flag": "cell_equilibrated",
                                 "temp_flag": "cell_temperature_c", "threshold": _v("itc.equilibrate_min_s"),
                                 "default_s": 120.0, "min_s": 15.0, "max_s": 600.0, "target": (2.0, 80.0, 25.0),
                                 "wakes": True, "description": "equilibrate the calorimeter cell at the target temperature"},
        },
        "standby_clears": ("cell_equilibrated",),
    }


def dls_spec():
    return {
        "door": {"flag": "plate_door_open", "open": "open_plate_door", "close": "close_plate_door", "error": "PlateDoorOpen",
                 "label": "plate door", "initial": False, "clears": ("temperature_equilibrated",)},
        "wake": "equilibrate_temperature",
        "preps": {
            "equilibrate_temperature": {"kind": "temperature", "key": "plate", "flag": "temperature_equilibrated",
                                        "temp_flag": "plate_temperature_c", "threshold": _v("dls.equilibrate_min_s"),
                                        "default_s": 120.0, "min_s": 15.0, "max_s": 600.0, "target": (4.0, 85.0, 25.0),
                                        "wakes": True, "description": "equilibrate the plate chamber at the target temperature"},
            "check_optics": {"kind": "residual", "key": "laser", "flag": "optics_checked", "threshold": _v("dls.optics_min_s"),
                             "default_s": 45.0, "min_s": 10.0, "max_s": 180.0, "awake": True,
                             "description": "check laser power and APD dark counts"},
        },
        "standby_clears": ("temperature_equilibrated", "laser"),
    }


def uncle_spec():
    return {
        "door": {"flag": "tray_open", "open": "open_tray", "close": "close_tray", "error": "TrayOpen", "label": "Uni tray",
                 "initial": False, "clears": ("uni_seal_verified",)},
        "wake": "initialize_lasers",
        "preps": {
            "initialize_lasers": {"kind": "residual", "key": "laser", "flag": "lasers_ready", "threshold": _v("uncle.laser_min_s"),
                                  "default_s": 90.0, "min_s": 15.0, "max_s": 300.0, "wakes": True,
                                  "description": "warm up and stabilize the 266, 473 and 660 nm lasers"},
            "verify_uni_seal": {"kind": "check", "flag": "uni_seal_verified", "threshold": _v("uncle.seal_min_s"),
                                "default_s": 30.0, "min_s": 10.0, "max_s": 120.0, "awake": True, "reveal_keys": ("uni_status",),
                                "description": "optically inspect the silicone seal of every loaded Uni"},
        },
        "standby_clears": ("laser",),
    }


def maurice_spec():
    return {
        "door": {"flag": "door_open", "open": "open_door", "close": "close_door", "error": "DoorOpen",
                 "label": "instrument door", "initial": False, "clears": ("prime", "cartridge_checked")},
        "wake": "prime_cartridge",
        "preps": {
            "prime_cartridge": {"kind": "residual", "key": "prime", "flag": "cartridge_primed", "threshold": _v("maurice.prime_min_s"),
                                "default_s": 120.0, "min_s": 20.0, "max_s": 300.0, "wakes": True, "carrier": "cartridge",
                                "description": "prime the capillary and electrolyte reservoirs of the cartridge"},
            "check_cartridge": {"kind": "check", "flag": "cartridge_checked", "threshold": _v("maurice.check_min_s"),
                                "default_s": 45.0, "min_s": 10.0, "max_s": 180.0, "carrier": "cartridge",
                                "reveal_keys": ("cartridge_ok", "remaining_guaranteed_injections"),
                                "description": "read the cartridge and test its high-voltage path"},
        },
        "standby_clears": ("prime",),
    }
