"""Batch 5a analytical instruments: shared material accounting, calibration, migration, and ExtraDevice base."""

from copy import deepcopy
from dataclasses import replace
from math import erf, exp, isfinite, sqrt

from labdojo.simulator import analytical_devices as ad
from labdojo.simulator import device_commands as dc
from labdojo.simulator import sample_state
from labdojo.simulator.analytical_extra.constants import (
    ACETONITRILE, ATOMIC, CARBON_STANDARD, CHIRAL, FORMULAS, METHANOL, SOLVENT_CARBON_UG_PER_UL,
)


def mass_fraction(name, element):
    formula, molar_mass = FORMULAS[name]
    return formula.get(element, 0) * ATOMIC[element] / molar_mass


def carbon_ug(name, amount):
    """Carbon (µg) of an amount of a component, or 0 for carbon-free components."""
    if name in ("inorganic_carbon", CARBON_STANDARD):
        return amount * 12.011e-3
    if name in ad.SMALL_MOLECULES:
        return amount * ad.SMALL_MOLECULES[name]["carbon_atoms"] * 12.011e-3
    if name in CHIRAL:
        return amount * CHIRAL[name]["carbon_atoms"] * 12.011e-3
    if name in SOLVENT_CARBON_UG_PER_UL:
        return amount * SOLVENT_CARBON_UG_PER_UL[name]
    if name in ad.VOLATILES:
        return amount * ad.VOLATILES[name]["carbon_mass_fraction"]
    if name in FORMULAS:
        return amount * 1000.0 * mass_fraction(name, "C")
    return 0.0


def _operation(name, *wells):
    """A declared sample-state operation over the components present in ``wells`` (and the liquid volume)."""
    names = sorted({component for well in wells for component in well.components})
    return sample_state.Operation(name, lambda well, **conditions: conditions["result"],
                                  reads=(sample_state.LIQUID, *names), changes=(sample_state.LIQUID, *names))


def take(well, volume_ul):
    """(remaining well, taken components) after ``volume_ul`` leaves at the mean composition (declared draw)."""
    if volume_ul <= 0 or well.volume_ul <= 0:
        return well, sample_state.EMPTY
    fraction = min(1.0, volume_ul / well.volume_ul)
    kept, taken = sample_state.split(well.components, fraction)
    result = replace(well, volume_ul=max(0.0, well.volume_ul - volume_ul), components=kept)
    return _operation("analytical_extra_draw", well, result).apply(well, result=result), taken


def deliver(well, volume_ul, mapping):
    """``well`` after ``volume_ul`` of liquid with components ``mapping`` arrives (declared collection)."""
    result = replace(well, volume_ul=well.volume_ul + volume_ul, components=sample_state.combine(well.components, mapping))
    return _operation("spe_collect", well, result).apply(well, result=result)


def amounts(mapping):
    return {name: (item.amount if hasattr(item, "amount") else item) for name, item in mapping.items()}


def book(ledger, mapping, scale=1.0):
    for name, value in amounts(mapping).items():
        if value:
            ledger[name] = ledger.get(name, 0.0) + value * scale


def phi_organic(mapping, volume_ul):
    """Organic volume fraction of a liquid: methanol and acetonitrile over the liquid volume (rest is water)."""
    if volume_ul <= 0:
        return 0.0
    values = amounts(mapping)
    return min(1.0, (values.get(METHANOL, 0.0) + values.get(ACETONITRILE, 0.0)) / volume_ul)


def gaussian_cdf(x):
    return 0.5 * (1 + erf(x / sqrt(2)))


def linear_calibration(points):
    """(slope, intercept, r squared) of (x, response) points; one or two points give a line through the origin."""
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    if len(points) < 3 or len(set(xs)) < 3:
        sxx = sum(x * x for x in xs)
        slope = sum(x * y for x, y in points) / sxx if sxx > 0 else None
        return slope, 0.0, None
    intercept, slope, r2 = ad.linear_fit(xs, ys)
    return slope, intercept, r2


class Calibration:
    """Calibration curves built from the agent's standard rows (the data-system step; it sees responses only).

    A standard row adds one point (declared concentration, measured response) per analyte it names; the first
    standard row of a sequence that names an analyte starts a new curve for it. Three or more distinct levels give a
    least-squares line with intercept, fewer a line through the origin."""

    def __init__(self, x_name):
        self.x_name = x_name
        self.points, self.started = {}, {}

    def add(self, job_id, key, x, y):
        if self.started.get(key) != job_id:
            self.points[key], self.started[key] = [], job_id
        self.points[key].append((x, y))

    def fit(self, key):
        points = self.points.get(key)
        if not points:
            return None
        slope, intercept, r2 = linear_calibration(points)
        if slope is None or slope <= 0:
            return None
        return slope, intercept, r2, max(x for x, _ in points)

    def quantify(self, key, response):
        """(concentration or None, flag)."""
        fit = self.fit(key)
        if fit is None:
            return None, "not_calibrated"
        slope, intercept, _, top = fit
        value = (response - intercept) / slope
        return value, "above_calibration" if value > 1.1 * top else "ok"

    def public(self):
        out = []
        for key in sorted(self.points):
            fit = self.fit(key)
            out.append({"analyte": key, "points": [{self.x_name: ad._round(x), "response": ad._round(y)} for x, y in self.points[key]],
                        "slope": ad._round(fit[0]) if fit else None, "intercept": ad._round(fit[1]) if fit else None,
                        "r_squared": ad._round(fit[2]) if fit and fit[2] is not None else None})
        return out


def poisson(rng, mean):
    """Poisson draw (Knuth below 30, normal approximation above)."""
    if mean <= 0:
        return 0
    if mean < 30:
        limit, k, product = exp(-mean), 0, rng.random()
        while product > limit:
            k += 1
            product *= rng.random()
        return k
    return max(0, int(round(rng.gauss(mean, sqrt(mean)))))


def migrate(k_at, t0_s, dwell_s, stop_s, step_s):
    """Band migration on a fixed grid from t = 0: dx/dt = 1 / (t0 (1 + k)), k evaluated at the program time the band
    sees (t - dwell - x t0). Returns (retention s, k at elution, k at injection) or (None, None, k at injection)."""
    x, t = 0.0, 0.0
    k_initial = k_at(0.0)
    while t < stop_s:
        k = k_at(max(0.0, t - dwell_s - x * t0_s))
        rate = 1 / (t0_s * (1 + k))
        if x + rate * step_s >= 1.0:
            return t + (1.0 - x) / rate, k, k_initial
        x += rate * step_s
        t += step_s
    return None, None, k_initial


def program_value(initial, rows, key, time_min):
    """Programmed value at ``time_min`` (timetable rows {time, key}, linear between rows, hold after the last)."""
    points = [(0.0, initial)] + [(row["time"], row[key]) for row in rows]
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if time_min <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (time_min - t0) / (t1 - t0)
    return points[-1][1]


class ExtraDevice(ad.AnalyticalDevice):
    """Batch-1 state machine with sequence rows that carry a sample type and the standard's concentrations."""

    def __init__(self, **kwargs):
        self._seed = kwargs.get("seed", 0)
        super().__init__(**kwargs)
        self.calibration = Calibration(self.x_name)

    x_name = "concentration"

    def _row_entry(self, index, row, inject, end, next_s, volume=0.0):
        return {"row": index + 1, "position": row["position"], "sample_name": row.get("sample_name", ""),
                "sample_type": row.get("sample_type", "sample"), "standard": dict(row.get("standard", {})),
                "dilution_factor": row.get("dilution_factor", 1.0), "volume_ul": volume, "inject_s": inject,
                "end_s": end, "next_s": next_s, "status": "planned", **{k: row[k] for k in ("weight_mg", "analysis") if k in row}}

    def _head(self, entry):
        return {"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"], "sample_name": entry["sample_name"],
                "sample_type": entry["sample_type"], "status": "completed", "injected_s": entry["inject_s"]}

    def _draw(self, vial, entry):
        """Draw the aliquot (entry volume) from the vial; the part beyond the injected volume goes to waste."""
        total = entry.get("draw_ul", entry["volume_ul"])
        vial.well, taken = take(vial.well, total)
        self._ledger["moved_ul"] += total
        if total > entry["volume_ul"] > 0:
            share = entry["volume_ul"] / total
            injected = {name: item.amount * share for name, item in taken.items()}
            book(self._ledger["waste"], {name: item.amount - injected[name] for name, item in taken.items()})
            return sample_state.components(injected)
        return taken

    def _calibrate(self, entry, responses):
        """Standard rows add (concentration, response) points; returns the public calibration after the row."""
        if entry["sample_type"] == "standard":
            for key, value in entry["standard"].items():
                if key in responses and responses[key] is not None:
                    self.calibration.add(self._active, key, value, responses[key])

    def public_status(self):
        return {"calibration": self.calibration.public()}


class OfficialStartMixin:
    """Shared opt-in official_ops command/job lifecycle for analytical_extra devices."""

    OFFICIAL_IMMEDIATE = ()
    OFFICIAL_START = ()

    def official_commands(self):
        return (*self.OFFICIAL_IMMEDIATE, *self.OFFICIAL_START) if self.official_ops else ()

    def official_start_commands(self):
        return self.OFFICIAL_START if self.official_ops else ()

    def _require_ready(self, now_s=None, *, allow_faulted=False):
        if not self.official_ops:
            raise ad.DeviceFault("CommandRejected", f"{self.id} official_ops mode is not enabled", "set official_ops=True")
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise ad.DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted" and not allow_faulted:
            raise ad.DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        return now_s

    @staticmethod
    def _validate_official_args(arguments, specs):
        unknown = sorted(set(arguments) - set(specs))
        if unknown:
            raise dc.ValidationError(unknown[0], f"unknown argument {unknown[0]!r}",
                                     f"use only {', '.join(specs) or 'no arguments'}")
        out = {}
        for name, spec in specs.items():
            if name not in arguments:
                if spec.get("required") and "default" not in spec:
                    raise dc.ValidationError(name, f"missing argument {name!r}", f"add {name}")
                out[name] = deepcopy(spec["default"])
                continue
            val = arguments[name]
            kind = spec["type"]
            if kind == "boolean":
                if type(val) is not bool:
                    raise dc.ValidationError(name, f"{name} must be a boolean", "pass true or false")
            elif kind == "number":
                if type(val) not in (int, float) or not isfinite(val):
                    raise dc.ValidationError(name, f"{name} must be a finite number", "pass a number")
                lo, hi = spec.get("minimum"), spec.get("maximum")
                if (lo is not None and val < lo) or (hi is not None and val > hi):
                    raise dc.ValidationError(name, f"{name}={val!r} is outside {lo} to {hi}", f"use {lo} to {hi}")
                val = float(val)
            elif kind == "string":
                if not isinstance(val, str):
                    raise dc.ValidationError(name, f"{name} must be a string", "pass a string")
            if "enum" in spec and val not in spec["enum"]:
                raise dc.ValidationError(name, f"{name}={val!r} is invalid", f"use one of {spec['enum']}")
            out[name] = val
        return out

    def start_official(self, command, arguments, *, method=None, now_s=None):
        now_s = self._require_ready(now_s)
        spec = self.official_command_specs()[command]
        args = self._validate_official_args(arguments, spec.get("arguments", {}))
        duration_s, state = self._plan_official(command, args, method=method)
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        fault = self._faults.pop(number, None)
        job = {"job_id": job_id, "command": command, "status": "running", "parameters": deepcopy(args),
               "method": deepcopy(method or {}), "started_s": now_s, "expected_finish_s": round(now_s + duration_s, 6)}
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": fault, "kind": command, "duration_s": float(duration_s), "state": state}
        self._plan = []
        self._active, self._state, self._time_s = job_id, "running", now_s
        return job_id

    def _finish_official_job(self, job, now_s, status, error=None):
        truth = self._truth[job["job_id"]]
        elapsed_s = max(0.0, min(truth["duration_s"], now_s - job["started_s"]))
        result = self._apply_official_job(truth["kind"], truth["state"], elapsed_s, status=status)
        job.update(status=status, finished_s=now_s, **(result or {}))
        if error:
            job["error"] = error
        self._state = "faulted" if status == "failed" else "idle"
        self._active = None
        self._time_s = max(self._time_s, now_s)

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        if self._active is not None:
            job = self._jobs[self._active]
            if job["command"] in self.OFFICIAL_START:
                truth = self._truth[job["job_id"]]
                if truth.get("fault") and now_s >= job["started_s"] + truth["duration_s"] * 0.5 - 1e-9:
                    self._finish_official_job(job, job["started_s"] + truth["duration_s"] * 0.5, "failed", error=truth["fault"])
                elif now_s >= job["expected_finish_s"] - 1e-9:
                    self._finish_official_job(job, job["expected_finish_s"], "completed")
                self._time_s = max(self._time_s, now_s)
                return self.inspect()
        return super().advance_to(now_s)

    def cancel(self, *, now_s=None):
        now_s = self._check_time(now_s)
        if self._active is None:
            raise ad.DeviceFault("NoActiveJob", f"{self.id} has no running job", "nothing to cancel")
        job = self._jobs[self._active]
        self.advance_to(now_s)
        if self._active is not None and job["command"] in self.OFFICIAL_START:
            self._finish_official_job(job, now_s, "cancelled")
            return deepcopy(job)
        return super().cancel(now_s=now_s)
