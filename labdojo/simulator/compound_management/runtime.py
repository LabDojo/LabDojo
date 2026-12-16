"""Shared sample operations, labware, integrated clock and station device runtime."""

from copy import deepcopy
from dataclasses import dataclass, replace
from math import exp, isfinite
import re

from labdojo.simulator import labware, lineage, sample_state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.compound_management.constants import COMPOUND, IMPURITY, P, SOLVENT, SOLVENTS
from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, SilaError, ValidationError
from labdojo.simulator.liquid_model import rng_for
from labdojo.simulator.sample_clock import _completed_steps


def molar_mass(name, well=None):
    return sample_state.property_of(well, name, "monoisotopic_mass_da") if well is not None else \
        sample_state.component_type(name).properties["monoisotopic_mass_da"]


def solvent_volume(well):
    return sum(sample_state.amount(well, SOLVENT[name]) for name in SOLVENTS)


def solution(volume_ul, solvents=None, solutes=None, *, temperature_c=None):
    """A well of ``volume_ul`` with solvent volume fractions (default pure DMSO) and solute amounts (nmol)."""
    solvents = {"dmso": 1.0} if solvents is None else solvents
    total = sum(solvents.values())
    if volume_ul < 0 or total <= 0 or any(name not in SOLVENTS or share < 0 for name, share in solvents.items()):
        raise ValueError("solution needs a nonnegative volume and positive shares of known solvents")
    parts = {SOLVENT[name]: volume_ul * share / total for name, share in solvents.items()}
    return Well(float(volume_ul), 0.0, components=sample_state.components({**parts, **dict(solutes or {})}),
                temperature_c=temperature_c)


def powder(mass_mg, name=COMPOUND):
    """A dry well holding ``mass_mg`` of a powder component."""
    return Well(0.0, 0.0, components=sample_state.components({name: sample_state.state(name, mass_mg / molar_mass(name) * 1e6)}))


def powder_mass_mg(well, names=(COMPOUND, IMPURITY)):
    return sum(sample_state.amount(well, name) * molar_mass(name, well) / 1e6
               for name in names if sample_state.amount(well, name))


def _take(well, volume_ul):
    """(kept, taken) when ``volume_ul`` of liquid leaves a well at its mean composition."""
    if volume_ul <= 0 or well.volume_ul <= 0:
        return well, Well(0.0, 0.0)
    fraction = min(1.0, volume_ul / well.volume_ul)
    kept, taken = sample_state.split(well.components, fraction)
    moved = well.volume_ul * fraction
    rest = sample_state.drained(well, volume_ul=max(0.0, well.volume_ul - moved), components=kept,
                                droplet_ul=min(well.droplet_ul, max(0.0, well.volume_ul - moved)))
    return rest, Well(moved, 0.0, components=taken, temperature_c=well.temperature_c)


def _add(well, portion):
    """A well after a portion (a Well) arrives; temperatures mix by heat capacity."""
    temperature = well.temperature_c
    if portion.temperature_c is not None and well.volume_ul > 0 and well.temperature_c is not None:
        temperature = sample_state.mix_temperature(well.volume_ul, well.temperature_c, portion.volume_ul, portion.temperature_c)
    elif well.volume_ul <= 0:
        temperature = portion.temperature_c
    return replace(well, volume_ul=well.volume_ul + portion.volume_ul,
                   components=sample_state.combine(well.components, portion.components), temperature_c=temperature)


def _fill(cell, labware, name, portion):
    """Put a portion into one well of ``labware``; liquid beyond the well capacity runs over the rim into the cell waste.

    Shared by the Echo and the Multidrop (parameter ``labware.overflow``): neither instrument knows what the well already
    holds, so the arithmetic of the sample state decides. Returns the spilled volume in µL (0.0 when the well holds it)."""
    well = _add(labware.well(name), portion)
    excess = well.volume_ul - labware.well_capacity_ul
    if excess <= 0:
        labware.wells[name] = well
        return 0.0
    well, spilled = _take(well, excess)
    if well.volume_ul > labware.well_capacity_ul:  # rounding of volume - volume * fraction
        well = sample_state.drained(well, volume_ul=labware.well_capacity_ul, droplet_ul=min(well.droplet_ul, labware.well_capacity_ul))
    labware.wells[name] = well
    cell.to_waste(spilled)
    return spilled.volume_ul


def _set_solvent(well, name, new_ul):
    """A well with one solvent's volume changed; volume_ul follows."""
    delta = new_ul - sample_state.amount(well, SOLVENT[name])
    if not delta:
        return well
    well = sample_state.with_amount(well, SOLVENT[name], max(0.0, new_ul))
    volume = max(0.0, well.volume_ul + delta)
    return sample_state.drained(well, volume_ul=volume, droplet_ul=min(well.droplet_ul, volume))


def _has_contents(well):
    return well.volume_ul > 0 or bool(well.components)


def _lineage_tag(holder, position, sample_id):
    """Tag the well at a labware position (a filled one only) with its lineage node."""
    if position in holder.wells:
        holder.wells[position] = lineage.tag(holder.wells[position], sample_id)


# ---------------------------------------------------------------- labware

ROW_NAMES = tuple([chr(65 + i) for i in range(26)] + [f"A{chr(65 + i)}" for i in range(6)])
_COMPOUND_CARRIER_FORMATS = labware.family_carrier_formats("compound_management")
PLATE_FORMATS = tuple(name for name, spec in _COMPOUND_CARRIER_FORMATS.items() if spec.rows is not None)


def _format_entry(spec: labware.CarrierFormat) -> dict:
    if spec.rows is not None and spec.columns is not None:
        return {
            "rows": spec.rows,
            "columns": spec.columns,
            "well_area_mm2": spec.well_area_mm2,
            "well_capacity_ul": spec.well_capacity_ul,
        }
    if spec.category == "rack":
        return {
            "positions": spec.well_count,
            "well_area_mm2": spec.well_area_mm2,
            "well_capacity_ul": spec.well_capacity_ul,
        }
    entry = {"well_area_mm2": spec.well_area_mm2, "well_capacity_ul": spec.well_capacity_ul}
    if spec.cap_diameter_mm is not None:
        entry["cap_diameter_mm"] = spec.cap_diameter_mm
    return entry


FORMATS = {name: _format_entry(spec) for name, spec in _COMPOUND_CARRIER_FORMATS.items()}
CLOSURES = ("capped", "open", "loose")


def plate_positions(rows, columns):
    return tuple(f"{ROW_NAMES[r]}{c + 1}" for r in range(rows) for c in range(columns))


def _well_rc(name):
    match = re.fullmatch(r"(A[A-F]|[A-Z])(\d{1,2})", name)
    return (ROW_NAMES.index(match[1]), int(match[2]) - 1) if match else None


class Labware:
    """A plate, vial rack, tube, bottle or dosing head of the cell. ``wells`` holds the filled positions."""

    def __init__(self, labware_id, fmt, wells=None, *, seal="none", material="polypropylene", closure=None,
                 cap_diameter_mm=None):
        if fmt not in FORMATS:
            raise ValueError(f"unknown labware format {fmt}")
        spec = FORMATS[fmt]
        carrier_spec = _COMPOUND_CARRIER_FORMATS.get(fmt)
        self.id, self.format, self.seal, self.material = labware_id, fmt, seal, material
        if "rows" in spec:
            self.rows, self.columns = spec["rows"], spec["columns"]
            self.positions = carrier_spec.well_names if carrier_spec is not None else plate_positions(self.rows, self.columns)
        elif fmt == "dosing_vial_rack":
            self.rows, self.columns = 1, spec["positions"]
            self.positions = carrier_spec.well_names if carrier_spec is not None else tuple(str(i + 1) for i in range(spec["positions"]))
        else:
            self.rows = self.columns = 1
            self.positions = (
                carrier_spec.well_names
                if carrier_spec is not None
                else ({"screw_cap_tube": "A1", "reagent_bottle": "bottle", "dosing_head": "head"}[fmt],)
            )
        self.well_area_mm2, self.well_capacity_ul = spec["well_area_mm2"], spec["well_capacity_ul"]
        self.closure = closure if fmt == "screw_cap_tube" else None
        if fmt == "screw_cap_tube" and closure not in CLOSURES:
            self.closure = "capped"
        self.cap_diameter_mm = cap_diameter_mm if cap_diameter_mm is not None else spec.get("cap_diameter_mm")
        self.wells = {}
        for name, well in (wells or {}).items():
            if name not in self.positions:
                raise ValueError(f"{labware_id} has no position {name}")
            self.wells[name] = well

    def well(self, name):
        return self.wells.get(name, Well(0.0, 0.0))

    def exposure(self):
        """Gas exchange of the container: 1 open, the leaky factor, or the sealed factor."""
        if self.format == "screw_cap_tube":
            state = {"capped": self.seal if self.seal != "none" else "sealed", "loose": "leaky", "open": "none"}[self.closure]
        else:
            state = self.seal
        return {"none": 1.0, "leaky": P("exposure.leaky_factor"), "sealed": P("exposure.sealed_factor")}[state]

    def view(self):
        out = {"labware_id": self.id, "format": self.format, "seal": "none" if self.seal == "none" else "sealed",
               "filled_positions": sorted(self.wells, key=self.positions.index)}
        if self.closure is not None:
            out["closure"] = self.closure
        return out


# ---------------------------------------------------------------- vapour pressure

def saturation_pa(solvent, temperature_c):
    """Antoine vapour pressure (Pa) of a solvent; the fit whose range holds T, else the nearest fit."""
    t = temperature_c + 273.15
    fits = P("solvent.antoine_bar_k")[solvent]
    fit = min(fits, key=lambda f: 0.0 if f[3] <= t <= f[4] else min(abs(t - f[3]), abs(t - f[4])))
    a, b, c = fit[:3]
    return 1e5 * 10 ** (a - b / (t + c))


# ---------------------------------------------------------------- integrated grid clock

@dataclass(frozen=True)
class Exposure:
    """Surroundings of a container between events."""
    relative_humidity: float
    temperature_c: float
    open_factor: float = 1.0
    vacuum_duty: float = 0.0      # pump-on fraction of a running concentrator (0 elsewhere)
    chamber_c: float | None = None  # heating setpoint while heating, else None
    vacuum_pressure_pa: float | None = None  # effective ultimate pressure override under official_ops warm cold trap
    ambient_evap: bool = False    # opt-in ambient volatile solvent evaporation for stationary/storage checks (official_ops)


PROCESS_ORDER = ("vacuum_evaporation", "hydration")


class _Tracked:
    __slots__ = ("labware", "conditions", "history", "since", "done")

    def __init__(self, labware, conditions, time_s, steps):
        self.labware, self.conditions = labware, conditions
        self.history, self.since = [], float(time_s)
        self.done = {name: _completed_steps(time_s, steps[name]) for name in PROCESS_ORDER}


class GridClock:
    def __init__(self, steps=None):
        self.steps = {name: P(f"clock.step.{name}_s") for name in PROCESS_ORDER} | dict(steps or {})
        self.time_s = 0.0
        self._tracked = {}
        self.ledger = {"removed": {}, "absorbed_water_ul": 0.0}
        self.hygroscopicity = {}  # component -> water capacity of the cell's powder lot (g/g at RH 1)

    def track(self, labware, conditions):
        if labware.id in self._tracked:
            raise ValueError(f"labware {labware.id} is already tracked")
        self._tracked[labware.id] = _Tracked(labware, conditions, self.time_s, self.steps)

    def advance_to(self, time_s):
        if type(time_s) not in (int, float) or not isfinite(time_s) or time_s < self.time_s:
            raise ValueError("The grid clock must advance monotonically")
        time_s = float(time_s)
        if time_s == self.time_s:
            return
        for key in sorted(self._tracked):
            tracked = self._tracked[key]
            conditions = tracked.conditions()
            history = tracked.history
            if history and history[-1][1] == tracked.since and history[-1][2] == conditions:
                history[-1][1] = time_s
            else:
                history.append([tracked.since, time_s, conditions])
            tracked.since = time_s
            self._advance(tracked, time_s)
        self.time_s = time_s

    def _advance(self, tracked, time_s):
        due = []
        for order, name in enumerate(PROCESS_ORDER):
            step = self.steps[name]
            for k in range(tracked.done[name] + 1, _completed_steps(time_s, step) + 1):
                due.append((k * step, order, name, k))
            tracked.done[name] = max(tracked.done[name], _completed_steps(time_s, step))
        for _, _, name, k in sorted(due):
            step = self.steps[name]
            low, high = (k - 1) * step, k * step
            pieces = [(min(end, high) - max(start, low), conditions) for start, end, conditions in tracked.history
                      if end > low and start < high and min(end, high) - max(start, low) > 0]
            if pieces:
                getattr(self, f"_step_{name}")(tracked.labware, pieces)
        keep = min(tracked.done[name] * self.steps[name] for name in PROCESS_ORDER)
        while tracked.history and tracked.history[0][1] <= keep:
            tracked.history.pop(0)

    def _step_hydration(self, labware, pieces):
        k, slope, tau = P("hydration.uptake_ul_mm2_h"), P("hydration.equilibrium_water_per_rh"), P("hydration.powder_tau_s")
        for name in sorted(labware.wells):
            well = labware.wells[name]
            dmso = sample_state.amount(well, SOLVENT["dmso"])
            water = sample_state.amount(well, SOLVENT["water"])
            liquid_other = solvent_volume(well) - dmso - water
            start = water
            if dmso > 0:
                for duration, c in pieces:
                    if c.open_factor <= 0 or c.vacuum_duty > 0:
                        continue
                    fraction = water / (water + dmso)
                    water = max(0.0, water + k * labware.well_area_mm2 * c.open_factor * (slope * c.relative_humidity - fraction)
                                * duration / 3600.0)
            elif liquid_other <= 0 and sample_state.amount(well, COMPOUND) > 0:
                capacity = self.hygroscopicity.get(COMPOUND, P("component.hygroscopic_capacity_default"))
                if capacity <= 0:
                    continue
                mass = powder_mass_mg(well, (COMPOUND,))
                for duration, c in pieces:
                    if c.open_factor <= 0 or c.vacuum_duty > 0:
                        continue
                    water += (capacity * c.relative_humidity * mass - water) * -_expm1(-c.open_factor * duration / tau)
            if water != start:
                labware.wells[name] = _set_solvent(well, "water", water)
                self.ledger["absorbed_water_ul"] += water - start
            if any(c.ambient_evap and c.open_factor > 0 and c.vacuum_duty <= 0 for _, c in pieces):
                density, molar = P("solvent.density_g_ml"), P("solvent.molar_mass_g_mol")
                k_evap = P("evaporation.ambient_mol_s_pa_mm2")
                well = labware.wells[name]
                for duration, c in pieces:
                    if not c.ambient_evap or c.open_factor <= 0 or c.vacuum_duty > 0:
                        continue
                    temp_c = well.temperature_c if well.temperature_c is not None else c.temperature_c
                    moles = {s: sample_state.amount(well, SOLVENT[s]) * density[s] / 1000.0 / molar[s] for s in SOLVENTS}
                    if not any(moles.values()):
                        break
                    solutes = sum(item.amount for key, item in well.components.items() if not key.startswith("solvent_")) * 1e-9
                    total = sum(moles.values()) + solutes
                    for s in ("water", "methanol", "acetonitrile"):
                        if moles[s] <= 0:
                            continue
                        p_sat = saturation_pa(s, temp_c)
                        p_drive = max(0.0, (moles[s] / total) * p_sat - (c.relative_humidity * p_sat if s == "water" else 0.0))
                        removed = min(moles[s], k_evap * labware.well_area_mm2 * c.open_factor * p_drive * duration)
                        if removed <= 0:
                            continue
                        ul = sample_state.amount(well, SOLVENT[s])
                        gone = ul if removed >= moles[s] else removed * molar[s] * 1000.0 / density[s]
                        well = _set_solvent(well, s, ul - gone)
                        self.ledger["removed"][SOLVENT[s]] = self.ledger["removed"].get(SOLVENT[s], 0.0) + gone
                labware.wells[name] = well

    def _step_vacuum_evaporation(self, labware, pieces):
        density, molar = P("solvent.density_g_ml"), P("solvent.molar_mass_g_mol")
        k, p_ult, tau = P("mivac.mass_transfer_mol_s_pa_mm2"), P("mivac.ultimate_pressure_pa"), P("mivac.sample_tau_s")
        for name in sorted(labware.wells):
            well = labware.wells[name]
            for duration, c in pieces:
                if c.vacuum_duty <= 0:
                    continue
                temperature = well.temperature_c if well.temperature_c is not None else c.temperature_c
                if c.chamber_c is not None:
                    temperature += (c.chamber_c - temperature) * -_expm1(-duration / tau)
                moles = {s: sample_state.amount(well, SOLVENT[s]) * density[s] / 1000.0 / molar[s] for s in SOLVENTS}
                if not any(moles.values()):
                    break
                solutes = sum(item.amount for key, item in well.components.items() if not key.startswith("solvent_")) * 1e-9
                total = sum(moles.values()) + solutes
                partial = {s: moles[s] / total * saturation_pa(s, temperature) for s in SOLVENTS if moles[s] > 0}
                bubble = sum(partial.values())
                p_eff = p_ult if c.vacuum_pressure_pa is None else c.vacuum_pressure_pa
                factor = max(0.0, 1.0 - p_eff / bubble)
                for s, pressure in partial.items():
                    removed = min(moles[s], k * labware.well_area_mm2 * c.vacuum_duty * pressure * factor * duration)
                    if removed <= 0:
                        continue
                    ul = sample_state.amount(well, SOLVENT[s])
                    gone = ul if removed >= moles[s] else removed * molar[s] * 1000.0 / density[s]
                    well = _set_solvent(well, s, ul - gone)
                    self.ledger["removed"][SOLVENT[s]] = self.ledger["removed"].get(SOLVENT[s], 0.0) + gone
                if well.volume_ul > 0:
                    well = replace(well, temperature_c=temperature)
            labware.wells[name] = well


def _expm1(x):
    return exp(x) - 1.0 if abs(x) > 1e-5 else x + x * x / 2.0


# ---------------------------------------------------------------- errors

STATION_ERRORS = {key: DEFINED_ERRORS[key] for key in ("DeviceBusy", "DeviceFaulted", "SettingRequired", "NoActiveJob",
                                                      "CancelNotSupported", "CommandRejected", "JobFailed")}
STATION_ERRORS |= {
    "AccessOpen": "The lid or door is open; close it before starting.",
    "AccessLocked": "The lid is locked while the rotor runs or the chamber is under vacuum.",
    "CarrierMissing": "A required plate, tube, cap, bottle or dosing head is not in place.",
    "PortOccupied": "The position already holds labware.",
    "InsufficientSample": "The bottle, dosing head or source well holds too little for the command.",
    "CassetteNotPrimed": "The dispensing cassette has not been primed with the loaded reagent.",
}
OFFICIAL_STATION_ERRORS = {
    "TransducerNotHomed": "The acoustic transducer has not been homed; run home_transducer before survey or transfer.",
    "SurveyRequired": "The loaded source plate has not been surveyed; run survey before transfer.",
}


class StationError(DefinedExecutionError):
    """SiLA 2 DefinedExecutionError with an identifier of STATION_ERRORS (or OFFICIAL_STATION_ERRORS)."""

    def __init__(self, error_id, message, fix=None, job=None):
        if error_id not in STATION_ERRORS and error_id not in OFFICIAL_STATION_ERRORS:
            raise AssertionError(f"undeclared error id {error_id}")
        SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


# ---------------------------------------------------------------- devices

class StationDevice:
    """Device state, ports, jobs, faults and truth ledger. Sample state belongs to the cell."""

    key = ""
    label = ""
    ports = ("nest",)
    accepts = {}
    access = None
    cancellable = False
    faults = ()

    def __init__(self, cell, device_id, *, seed=0, theta=None, faults=None, official_ops=False):
        self.cell, self.id, self.seed = cell, device_id, seed
        self.official_ops = bool(official_ops)
        self.state = "idle"
        self.access_open = False
        self.held = {port: None for port in self.ports}
        self._jobs, self._truth, self._active = {}, {}, None
        self._timed = 0  # timed jobs started so far; injected faults are armed by this number
        self.theta = self.draw_theta(seed) if theta is None else deepcopy(theta)
        self._faults = {}
        for job_number, name in (faults or {}).items():
            if name not in self.faults:
                raise ValueError(f"{self.key} has no fault {name!r}")
            self._faults[job_number] = name

    @staticmethod
    def draw_theta(seed):
        return {}

    # -- public state
    def inspect(self):
        view = {"device_id": self.id, "asset": self.key, "state": self.state, "time_s": self.cell.time_s,
                "loaded": {port: labware for port, labware in self.held.items()}, "active_job": self._active}
        if self.access:
            view[f"{self.access}_open"] = self.access_open
        return view | self._extra_view()

    def _extra_view(self):
        return {}

    def truth(self):
        return {"jobs": deepcopy(self._truth), "theta": deepcopy(self.theta)}

    def job(self, job_id):
        return self._jobs[job_id]

    # -- labware
    def labware(self, port, *, required=None):
        labware_id = self.held.get(port)
        if labware_id is None:
            if required:
                raise StationError("CarrierMissing", f"{self.id} has no labware at {port}", f"load {required} at {port} first")
            return None
        return self.cell.labware[labware_id]

    def check_load(self, port, labware):
        if port not in self.ports:
            raise ValidationError("port", f"{self.id} has no position {port!r}", f"use one of {', '.join(self.ports)}")
        accepted = self.accepts.get(port, self.accepts.get("*", ()))
        if labware.format not in accepted:
            raise ValidationError("labware_id", f"{labware.id} ({labware.format}) does not fit {self.id}.{port}",
                                  f"load one of {', '.join(accepted)}")
        if self.held[port] is not None:
            raise StationError("PortOccupied", f"{self.id}.{port} holds {self.held[port]}", "unload it first")
        if self.state == "running":
            raise StationError("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end")
        if self.access and not self.access_open:
            raise StationError("AccessOpen", f"open the {self.access} of {self.id} before loading", f"open_{self.access}")

    def check_unload(self, port):
        if self.held.get(port) is None:
            raise StationError("CarrierMissing", f"{self.id}.{port} is empty", "nothing to unload")
        if self.state == "running":
            raise StationError("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end")
        if self.access and not self.access_open:
            raise StationError("AccessOpen", f"open the {self.access} of {self.id} before unloading", f"open_{self.access}")

    def exposure(self, labware, base):
        return replace(base, open_factor=labware.exposure())

    # -- jobs
    def require_ready(self):
        if self.state == "faulted":
            raise StationError("DeviceFaulted", f"{self.id} is faulted", "reset the device with recover")
        if self.state == "running":
            raise StationError("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")
        if self.access and self.access_open:
            raise StationError("AccessOpen", f"the {self.access} of {self.id} is open", f"close_{self.access} first")

    def start_job(self, command, parameters, duration_s, *, truth=None):
        number = len(self._jobs) + 1
        self._timed += 1
        job_id = f"{self.id}/{command}-{number}"
        now = self.cell.time_s
        job = {"job_id": job_id, "device": self.id, "command": command, "status": "running",
               "parameters": deepcopy(parameters), "started_s": now, "expected_finish_s": now + duration_s}
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": self._faults.pop(self._timed, None), **(truth or {})}
        self._active = job_id
        self.state = "running"
        return job_id

    def finish_time(self):
        return None if self._active is None else self._jobs[self._active]["expected_finish_s"]

    def event_times(self):
        """Times inside the running job at which the device changes the conditions of its labware."""
        return ()

    def finish(self, end_s, *, status="completed"):
        job = self._jobs[self._active]
        log = lineage.active(self.cell)
        if log is None:
            public, hidden = self.effect(job, end_s - job["started_s"], status)
        else:
            # A job is atomic for the lineage: an effect that raises part way leaves neither records nor sample
            # changes (the log is rolled back and the cell state restored), so the log and the wells always agree.
            mark, saved = log.checkpoint(), self.cell.lineage_saved()
            try:
                public, hidden = self.effect(job, end_s - job["started_s"], status)
            except Exception:
                log.rollback(mark)
                self.cell.lineage_restore(saved)
                raise
        job.update(status=status, finished_s=end_s, elapsed_s=end_s - job["started_s"], result=public)
        self._truth[job["job_id"]].update(hidden)
        self._active = None
        self.state = "idle"

    def fail(self, error):
        job = self._jobs[self._active]
        job["error"] = error
        job["status"] = "failed"
        self.state = "faulted"

    def effect(self, job, elapsed_s, status):
        raise NotImplementedError

    def recover(self):
        if self.state != "faulted":
            raise StationError("CommandRejected", f"{self.id} is not faulted", "recover only resets a faulted device")
        self.state = "idle"

    def _rng(self, job, purpose):
        return rng_for(self.seed, (self.key, job["job_id"]), purpose)
