"""Batch 3 biophysics shared sample state, integrated clock, device jobs, and analysis helpers."""

from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
from math import exp
from random import Random

from labdojo.simulator import protein_characterization as pc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.station_protocol import DeviceFault as _BaseDeviceFault
from labdojo.simulator import sample_types
from labdojo.simulator.biophysics.constants import FORMATS, LIGAND_DEFAULTS, PROTEIN, R_GAS, ZERO_C, _p
from labdojo.simulator.biophysics.settings import BiophysicsError, ValidationError


def eta_water_mpa_s(temperature_c):
    """Viscosity of water (Vogel fit; 0.890 mPa s at 25 °C)."""
    return 0.02939 * exp(507.88 / (temperature_c + ZERO_C - 149.3))


# ---------------------------------------------------------------- protein A observables (shared by every readout)

def theta_unfolded(tm_c, temperature_c):
    """Reversibly unfolded share of the native population: the nanoDSF logistic (same width)."""
    return 1.0 / (1.0 + exp((tm_c - temperature_c) / pc._p("nanodsf.transition_width_c")))


def unfolding_enthalpy_kj_mol(tm_c):
    """Two-state van 't Hoff enthalpy implied by the logistic width: dH = R Tm^2 / w."""
    return R_GAS * (tm_c + ZERO_C) ** 2 / pc._p("nanodsf.transition_width_c") / 1000.0


def protein_fractions(item, temperature_c):
    """Mass fractions of protein A species at a temperature: native, unfolded, aggregate, fragment."""
    p = item.properties
    intact, aggregated, folded = p["intact_fraction"], p["aggregated_fraction"], p["folded_fraction"]
    theta = theta_unfolded(p["tm_c"], temperature_c)
    monomer = intact * (1.0 - aggregated)
    return {"native": monomer * folded * (1.0 - theta), "unfolded": monomer * (1.0 - folded * (1.0 - theta)),
            "aggregate": intact * aggregated, "fragment": 1.0 - intact}


def species(item, temperature_c, volume_ul):
    """(name, mass concentration mg/mL, molar mass Da, Rh nm, intrinsic width) of protein A species in a well."""
    if item is None or volume_ul <= 0:
        return []
    conc = item.amount / volume_ul / 1000.0  # ng/µL = µg/mL; mg/mL here
    mass = _p("protein_a.molar_mass_g_mol")
    rh_n = _p("protein_a.rh_native_nm")
    shares = protein_fractions(item, temperature_c)
    table = (("native", mass, rh_n, 0.02), ("unfolded", mass, _p("protein_a.rh_unfolded_nm"), 0.05),
             ("aggregate", mass * (_p("protein_a.rh_aggregate_nm") / rh_n) ** 3, _p("protein_a.rh_aggregate_nm"), 0.15),
             ("fragment", mass * _p("protein_a.fragment_mass_ratio"), _p("protein_a.rh_fragment_nm"), 0.03))
    return [(name, conc * shares[name], m, rh, width) for name, m, rh, width in table if shares[name] > 0]


def active_sites_molar(item, volume_ul):
    """Molar concentration of active binding sites of protein A (M): the BLI active fraction times the sites."""
    if item is None or volume_ul <= 0:
        return 0.0
    return sample_types.active_protein(item) / volume_ul * 1e-3 / _p("protein_a.molar_mass_g_mol") * _p("protein_a.sites")


def ligand_constants(item, temperature_c):
    """ka (1/(M s)), kd (1/s), KD (M) and dH (J/mol) of ligand X at a temperature (van 't Hoff with the binding enthalpy)."""
    p = item.properties if item is not None else LIGAND_DEFAULTS
    ka, kd25, dh = p["ka_per_m_s"], p["kd_per_s"], p["binding_dh_kj_mol"] * 1000.0
    kd_eq = kd25 / ka * exp(dh / R_GAS * (1.0 / (temperature_c + ZERO_C) - 1.0 / 298.15))
    return ka, kd_eq * ka, kd_eq, dh


# ---------------------------------------------------------------- thermal aggregation on the clock grid

def _thermal_aggregation(well, *, elapsed_s, temperature_c):
    item = well.components.get(PROTEIN)
    if item is None or elapsed_s <= 0 or temperature_c is None or well.volume_ul <= 0:
        return well
    p = item.properties
    shares = protein_fractions(item, temperature_c)
    monomer = shares["native"] + shares["unfolded"]
    unfolded = shares["unfolded"] / monomer if monomer > 0 else 0.0
    activation = _p("aggregation.activation_kj_mol") * 1000.0 / R_GAS
    rate = (_p("aggregation.rate_at_tm_per_s") * exp(activation * (1.0 / (p["tm_c"] + ZERO_C) - 1.0 / (temperature_c + ZERO_C)))
            * (item.amount / well.volume_ul) / _p("aggregation.reference_ng_ul"))
    dose = rate * unfolded * p["stress_scale"] * elapsed_s
    if dose <= 0:
        return well
    updated = sample_types.aggregate(item, dose)
    return well if updated is item else replace(well, components=sample_state.components({**well.components, PROTEIN: updated}))


THERMAL_AGGREGATION = sample_state.Operation("thermal_aggregation", _thermal_aggregation, reads=(PROTEIN, sample_state.LIQUID),
                                             changes=(PROTEIN,))


class StationClock(sample_clock.IntegratedClock):
    """Time model 2 clock of the station; after the M6 exposure rule, protein A also aggregates thermally on the reaction grid."""

    def __init__(self, *, seed):
        step = _p("thermal.grid_step_s")
        super().__init__(seed=seed, model=2, temperature_tau_s=_p("thermal.sample_tau_s"),
                         steps={"temperature": step, "reaction": step})

    def _step_sample_types(self, process, tracked, wells, exposure, low, high):
        super()._step_sample_types(process, tracked, wells, exposure, low, high)
        if process != "reaction":
            return
        for (well_name, component), (_, started) in sorted(exposure.items()):
            if component != PROTEIN:
                continue
            well = wells[well_name]
            if PROTEIN not in well.components or well.volume_ul <= 0:
                continue
            elapsed = sum(duration for duration, _, _ in self._pieces(tracked, max(low, started), high))
            if elapsed > 0:
                wells[well_name] = THERMAL_AGGREGATION.apply(well, elapsed_s=elapsed, temperature_c=well.temperature_c)


@dataclass
class Carrier:
    """Plate-like container of the shared sample state (wells of absorbance_reader.Well)."""

    id: str
    format: str
    wells: dict = field(default_factory=dict)
    seal: str = "none"
    injections: int = 0  # cartridges: injections used

    @property
    def well_capacity_ul(self):
        return FORMATS[self.format][1]

    @property
    def well_area_mm2(self):
        return FORMATS[self.format][2]

    def view(self):
        out = {"carrier_id": self.id, "format": self.format,
               "wells": {name: {"volume_ul": round(well.volume_ul, 6)} for name, well in self.wells.items() if well.volume_ul > 0}}
        if self.format.startswith("maurice_"):
            out["injections_used"] = self.injections
        return out


class DeviceFault(_BaseDeviceFault):
    """A biophysics device-side refusal with a declared error identifier."""


def _hash_uniform(*parts):
    digest = hashlib.sha256(":".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2 ** 64


def _round(value, digits=6):
    return None if value is None else float(f"{value:.{digits}g}")


def _series(values, digits=6):
    return [float(f"{v:.{digits}g}") for v in values]


def _require_draw(well, volume_ul):
    available = 0.0 if well is None else well.volume_ul - well.droplet_ul
    if available <= 0 or volume_ul > available + 1e-9:
        raise BiophysicsError("SampleMissing", "A selected well does not have enough liquid for the method.",
                              "fill the selected well before running the method")


def _draw(well, volume_ul):
    """(remaining well, drawn components) after volume_ul leaves at the mean composition."""
    _require_draw(well, volume_ul)
    # The minimum only reconciles floating-point roundoff at the liquid boundary.
    volume_ul = min(volume_ul, well.volume_ul - well.droplet_ul)
    fraction = volume_ul / well.volume_ul
    kept, taken = sample_state.split(well.components, fraction)
    return replace(well, volume_ul=max(well.droplet_ul, well.volume_ul - volume_ul), components=kept), taken


def draw_operation(well):
    """The declared operation that removes liquid from a well: it changes the liquid and every component present."""
    return sample_state.Operation("biophysics_draw", lambda w, *, volume_ul: _draw(w, volume_ul)[0],
                                  reads=(sample_state.LIQUID, *well.components),
                                  changes=(sample_state.LIQUID, *well.components))


def draw(carrier, well_name, volume_ul):
    """Remove volume_ul from a well through the declared operation; returns the drawn components."""
    well = carrier.wells.get(well_name)
    _, taken = _draw(well, volume_ul)
    carrier.wells[well_name] = draw_operation(well).apply(well, volume_ul=volume_ul)
    return taken


def add_to_ledger(ledger, taken):
    for name, item in taken.items():
        ledger[name] = sample_state.merge(ledger.get(name), item)


# ---------------------------------------------------------------- small numerics (pure Python)

def _solve(matrix, vector):
    """Gaussian elimination with partial pivoting; raises ZeroDivisionError on a singular matrix."""
    n = len(vector)
    a = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-300:
            raise ZeroDivisionError("singular")
        a[col], a[pivot] = a[pivot], a[col]
        for r in range(col + 1, n):
            f = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= f * a[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (a[r][n] - sum(a[r][c] * x[c] for c in range(r + 1, n))) / a[r][r]
    return x


def _inverse(matrix):
    n = len(matrix)
    columns = [_solve(matrix, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[columns[j][i] for j in range(n)] for i in range(n)]


def levenberg_marquardt(fun, p0, y, lo=None, hi=None, max_iter=60, max_step=None, rel_step=1e-4):
    """Least squares on fun(p) - y. Returns (p, ssr, J)."""
    p = list(p0)
    n = len(p)

    def resid(q):
        return [a - b for a, b in zip(fun(q), y)]

    def clamp(q):
        if lo is not None:
            q = [max(v, l) for v, l in zip(q, lo)]
        if hi is not None:
            q = [min(v, h) for v, h in zip(q, hi)]
        return q

    def jacobian(q, r):
        cols = []
        for k in range(n):
            h = rel_step * max(1.0, abs(q[k]))
            qq = q[:]
            qq[k] += h
            rk = resid(qq)
            cols.append([(a - b) / h for a, b in zip(rk, r)])
        return cols

    r = resid(p)
    ssr = sum(v * v for v in r)
    lam = 1e-3
    for _ in range(max_iter):
        cols = jacobian(p, r)
        a = [[sum(x * z for x, z in zip(cols[i], cols[j])) for j in range(n)] for i in range(n)]
        g = [sum(x * z for x, z in zip(cols[i], r)) for i in range(n)]
        improved = False
        step = [0.0] * n
        for _ in range(8):
            damped = [[a[i][j] + (lam * (a[i][i] + 1e-12) if i == j else 0.0) for j in range(n)] for i in range(n)]
            try:
                step = [-v for v in _solve(damped, g)]
            except ZeroDivisionError:
                lam *= 10
                continue
            if max_step is not None:
                big = max(abs(s) / m for s, m in zip(step, max_step))
                if big > 1.0:
                    step = [s / big for s in step]
            q = clamp([v + s for v, s in zip(p, step)])
            rq = resid(q)
            sq = sum(v * v for v in rq)
            if sq < ssr:
                p, r, ssr = q, rq, sq
                lam = max(lam / 3, 1e-9)
                improved = True
                break
            lam *= 4
        if not improved or sum(s * s for s in step) < 1e-14:
            break
    return p, ssr, jacobian(p, r)


def _covariance(cols, ssr, points):
    n = len(cols)
    dof = max(1, points - n)
    a = [[sum(x * z for x, z in zip(cols[i], cols[j])) for j in range(n)] for i in range(n)]
    try:
        inv = _inverse(a)
    except ZeroDivisionError:
        return None
    return [[v * ssr / dof for v in row] for row in inv]


def _moving_average(values, half=2):
    out = []
    for i in range(len(values)):
        window = values[max(0, i - half):i + half + 1]
        out.append(sum(window) / len(window))
    return out


def _onset(xs, ys, fraction):
    """First x where y has risen by fraction of its total rise above the initial level (None if no rise)."""
    if len(ys) < 6:
        return None
    start = sum(ys[:3]) / 3
    top = max(ys)
    rise = top - start
    if rise <= 0:
        return None
    level = start + fraction * rise
    for i in range(1, len(ys)):
        if ys[i] >= level:
            x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
            return x1 if y1 == y0 else x0 + (level - y0) * (x1 - x0) / (y1 - y0)
    return None

# ---------------------------------------------------------------- device base

class Device:
    """One instrument: positions, a job state machine on the station clock, seeded noise, ledgers and truth."""

    asset = ""
    positions_spec = {}   # position -> accepted carrier formats
    holding_c = None      # temperature of an idle holding position (None: room temperature)
    faults = ("readout_failed",)

    def __init__(self, station, *, seed=0, faults=None, official_ops=False):
        self.station = station
        self.id = self.asset
        self.official_ops = bool(official_ops)
        self.positions = {name: None for name in self.positions_spec}
        self._state = "idle"
        self._jobs = {}
        self._truth = {}
        self._active = None
        self._faults = dict(faults or {})
        self._rng = Random(f"{seed}:{self.asset}")
        self._events = []
        self._sequence = 0
        self._ledger = {"waste": {}}
        self._theta = {}
        self._seed = seed

    def official_commands(self):
        return ()

    def official_immediate_commands(self):
        return ()

    def official_start_commands(self):
        return {}

    def official_command_specs(self):
        return {}

    def on_method_changed(self, method):
        """Hook called when set_parameters updates the station method."""

    # ---------------------------------------------------- positions
    def position_names(self):
        return list(self.positions_spec)

    def place(self, position, carrier):
        if position not in self.positions_spec:
            raise DeviceFault("PositionUnknown", f"{self.id} has no position {position!r}",
                              f"use one of {', '.join(self.positions_spec)}")
        if self.positions[position] is not None:
            raise DeviceFault("PositionOccupied", f"{position} already holds {self.positions[position].id}",
                              "remove that carrier first")
        if carrier.format not in self.positions_spec[position]:
            raise DeviceFault("WrongFormat", f"{position} accepts {', '.join(self.positions_spec[position])}, not {carrier.format}",
                              "use a carrier of an accepted format")
        if self._state == "running" and self._uses_position(position):
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end")
        self.positions[position] = carrier

    def remove(self, position):
        if position not in self.positions_spec:
            raise DeviceFault("PositionUnknown", f"{self.id} has no position {position!r}",
                              f"use one of {', '.join(self.positions_spec)}")
        carrier = self.positions[position]
        if carrier is None:
            raise DeviceFault("CarrierMissing", f"{position} is empty", "name an occupied position")
        if self._state == "running" and self._uses_position(position):
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for the job to end or cancel it")
        self.positions[position] = None
        return carrier

    def _uses_position(self, position):
        return True

    def carrier_at(self, position):
        carrier = self.positions.get(position)
        if carrier is None:
            raise DeviceFault("CarrierMissing", f"no carrier at {position}", "place the carrier first")
        return carrier

    def well_ref(self, ref, default_position=None):
        """(carrier, well) of 'position:well' (or 'well' when the device has one sample position)."""
        if not isinstance(ref, str):
            raise ValidationError("position", f"{ref!r} is not a well reference", "give 'position:well', e.g. 'plate1:A1'")
        position, _, well = ref.rpartition(":")
        position = position or default_position
        if position not in self.positions_spec:
            raise ValidationError("position", f"{ref!r} names no position of {self.id}", f"use one of {', '.join(self.positions_spec)}")
        carrier = self.carrier_at(position)
        if well not in FORMATS[carrier.format][0]:
            raise ValidationError("position", f"{ref!r}: {carrier.format} has no well {well!r}", "name a well of the carrier")
        return carrier, well

    # ---------------------------------------------------- clock interface
    def conditions(self, position, carrier):
        """Conditions of a carrier in a position now (idle: the holding temperature)."""
        return sample_clock.Conditions(temperature_c=self.holding_c if self.holding_c is not None else self.station.ambient_c)

    def _schedule(self, time_s, action):
        self._sequence += 1
        self._events.append((time_s, self._sequence, action))
        self._events.sort(key=lambda event: (event[0], event[1]))

    def next_event(self):
        return self._events[0][0] if self._events else None

    def handle(self, time_s):
        while self._events and self._events[0][0] <= time_s + 1e-9:
            _, _, action = self._events.pop(0)
            try:
                action()
            except BiophysicsError as error:
                if error.fields["error_id"] != "SampleMissing":
                    raise
                self.on_cancel()
                self.finish({}, error="SampleMissing")

    def view(self, carrier):
        return self.station.clock.view(carrier)

    def reserve_draw(self, planned, carrier, name, volume, *, minimum=0.0):
        """Check cumulative requirements when a method visits the same well repeatedly."""
        key = carrier.id, name
        used = planned.get(key, 0.0)
        _require_draw(self.view(carrier).get(name), used + max(volume, minimum))
        planned[key] = used + volume

    # ---------------------------------------------------- jobs
    def begin(self, command, parameters, method, duration_s):
        number = len(self._jobs) + 1
        job_id = f"{self.asset}-{number}"
        now = self.station.time_s
        self._jobs[job_id] = {"job_id": job_id, "command": command, "status": "running", "parameters": deepcopy(parameters),
                              "method": deepcopy(method), "started_s": now, "expected_finish_s": now + duration_s}
        self._truth[job_id] = {"fault": self._faults.pop(number, None)}
        self._active = job_id
        self._state = "running"
        return job_id

    def finish(self, results, *, error=None):
        job_id = self._active
        job = self._jobs[job_id]
        fault = error or self._truth[job_id]["fault"]
        job["finished_s"] = self.station.time_s
        if fault:
            job.update(status="failed", error=fault)
            self._state = "faulted"
        else:
            job.update(results)
            job["status"] = "completed"
            self._state = "idle"
        self._active = None
        self._events = []
        self.after_job()

    def after_job(self):
        pass

    def cancel(self):
        job_id = self._active
        job = self._jobs[job_id]
        self.on_cancel()
        job.update(status="cancelled", finished_s=self.station.time_s)
        self._active = None
        self._events = []
        self._state = "idle"
        self.after_job()
        return job

    def on_cancel(self):
        pass

    def recover(self):
        if self._state != "faulted":
            raise DeviceFault("NotFaulted", f"{self.id} is {self._state}", "recover only after a failed job")
        self._state = "idle"

    def job_result(self, job_id):
        return deepcopy(self._jobs[job_id])

    # ---------------------------------------------------- views
    def inspect(self):
        return {"device_id": self.id, "state": self._state, "active_job": self._active,
                "positions": {name: carrier.id for name, carrier in self.positions.items() if carrier is not None}}

    def ledger_amounts(self):
        out = {}
        for table in self._ledger.values():
            for name, item in table.items():
                out[name] = out.get(name, 0.0) + item.amount
        return out

    def truth(self):
        return {"theta": deepcopy(self._theta), "jobs": deepcopy(self._truth),
                "ledger": {key: {name: item.amount for name, item in table.items()} for key, table in self._ledger.items()}}

    def draw_theta(self, key, low, high):
        value = low + (high - low) * _hash_uniform(self._seed, self.asset, key)
        self._theta[key] = value
        return value
