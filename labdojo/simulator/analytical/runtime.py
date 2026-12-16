"""Batch 1 analytical devices: shared sample transfer, optics, peak integration, and AnalyticalDevice base."""

from copy import deepcopy
from dataclasses import replace
from math import erf, exp, isfinite, log, sqrt
from random import Random

from labdojo.simulator import lineage
from labdojo.simulator import sample_state
from labdojo.simulator.analytical.constants import COMPONENTS, INJECT, _p
from labdojo.simulator.station_protocol import DeviceFault as _BaseDeviceFault


def aliquot_operation(well):
    """The draw of a mean-composition aliquot from ``well``: it changes the liquid and every component the vial holds
    (this station's analytes and any other batch's components, such as solvents or an SPE eluate's matrix)."""
    held = tuple(sorted(set(getattr(well, "components", sample_state.EMPTY)) - set(COMPONENTS)))
    if not held:
        return INJECT
    names = (*COMPONENTS, *held)
    return sample_state.Operation("analytical_inject", INJECT.effect,
                                  reads=(sample_state.LIQUID, *names), changes=(sample_state.LIQUID, *names))


def take_aliquot(well, volume_ul):
    """(remaining well, taken components) after ``volume_ul`` leaves at the mean composition."""
    if volume_ul <= 0 or well.volume_ul <= 0:
        return well, sample_state.EMPTY
    fraction = min(1.0, volume_ul / well.volume_ul)
    kept, taken = sample_state.split(well.components, fraction)
    result = replace(well, volume_ul=max(0.0, well.volume_ul - volume_ul), components=kept)
    return aliquot_operation(well).apply(well, result=result), taken


def enable_lineage(station, namespace, *, agent_view=True, exact_locations=False, host_receipts=False):
    """Sample lineage for an analytical station (the analytical cell, off by default): one log that the station
    owns and its devices share, since a device records its own draws and has no reference to the station."""
    log = lineage.enable(station, namespace, agent_view=agent_view, exact_locations=exact_locations,
                         host_receipts=host_receipts)
    for device in station.devices.values():
        device.lineage = log
    return log


def hand_over(sender, well, station, vial_id, *, capacity_ul=None):
    """Put a sample from another cell (a Well, for example a CellBeadCell bench aliquot) on the analytical
    station's bench as a vial; the vial is returned. Lineage only: the vial keeps the incoming sample_id, so
    ``lineage.held`` on the station's log starts a root whose external link is the sender's node, and the sender's
    log records the sample leaving (consume, to "analytical"). Without logs this is ``station.add_vial`` with the
    well's volume and components."""
    vial = station.add_vial(vial_id, well.volume_ul, well.components, capacity_ul=capacity_ul, sample_id=well.sample_id)
    log = lineage.active(sender)
    if log is not None and log.owns(well.sample_id):
        log.record("consume", instrument="bench", time_s=sender.time_s, inputs=[(well.sample_id, well.volume_ul)],
                   loss_ul=well.volume_ul, params={"to": "analytical", "vial_id": vial_id})
    return vial


def hand_over_aliquot(sender, source_container, source_position, volume_ul, station, vial_id, *, capacity_ul=None,
                      label="", registry=None):
    """Host-side atomic liquid aliquot handover from sender into an analytical station vial."""
    return lineage.host_aliquot(
        sender, source_container, source_position, volume_ul, station,
        target_id=vial_id, capacity_ul=capacity_ul, label=label, registry=registry,
    )


def lineage_label(name):
    """A vial ID (the vial's label) as a lineage label; None (tube-N) for one that reads like an internal ID."""
    return name if isinstance(name, str) and name and not lineage.SAMPLE_ID.fullmatch(name) else None


def add_components(ledger, mapping, scale=1.0):
    for name, item in mapping.items():
        ledger[name] = ledger.get(name, 0.0) + item.amount * scale


def amounts_of(mapping):
    return {name: item.amount for name, item in mapping.items()}


# ---------------------------------------------------------------- physical helpers

def water_viscosity_pas(temperature_c):
    a, b, c = _p("liquid.water_vogel")
    return a * 10 ** (b / (temperature_c + 273.15 - c))


def eluent_viscosity_pas(phi, temperature_c):
    """Water/acetonitrile mixture: log-mean of the pure solvents with an excess term, scaled with temperature."""
    water = water_viscosity_pas(temperature_c)
    acn = _p("liquid.acetonitrile_viscosity_mpas") * 1e-3 * water / water_viscosity_pas(25.0)
    return exp((1 - phi) * log(water) + phi * log(acn)) * (1 + _p("liquid.mixture_excess_viscosity") * phi * (1 - phi))


def uv_extinction(props, wavelength_nm):
    """Molar absorptivity (L/(mol cm)) of a small molecule: Gaussian band plus far-UV end absorption."""
    band = props["epsilon_max_l_mol_cm"] * exp(-0.5 * ((wavelength_nm - props["lambda_max_nm"]) / props["band_sigma_nm"]) ** 2)
    return band + props["epsilon_end_l_mol_cm"] * exp(-(wavelength_nm - 190.0) / 12.0)


def protein_absorptivity(props, wavelength_nm):
    """Mass absorptivity (mL/(mg cm)) of a protein: aromatic band at 280 nm plus peptide absorption below 230 nm."""
    aromatic = props["a280_ml_mg_cm"] * exp(-0.5 * ((wavelength_nm - 278.0) / 12.0) ** 2)
    peptide = props["a214_ml_mg_cm"] * exp(-(wavelength_nm - 214.0) / 9.0) if wavelength_nm >= 200 else props["a214_ml_mg_cm"] * 2.5
    return aromatic + peptide


def gaussian_cdf(x, mean, sd):
    return 0.5 * (1 + erf((x - mean) / (sqrt(2) * sd)))


def peakwidth_entry(peakwidth_min):
    for entry in _p("detector.peakwidth_ladder"):
        if abs(entry[0] - peakwidth_min) < 1e-12:
            return entry
    raise ValueError(f"unknown peak width setting {peakwidth_min}")


def detector_trace(times_s, ideal, response_s, noise_sd, drift_per_s, rng, offset=0.0):
    """First-order detector filter (time constant = response / 2.2), then white noise and linear drift."""
    tau = response_s / _p("detector.astm_time_constant_factor")
    out, state = [], ideal[0] if ideal else 0.0
    previous = times_s[0] if times_s else 0.0
    for time_s, value in zip(times_s, ideal):
        dt = time_s - previous
        previous = time_s
        state += (1 - exp(-dt / tau)) * (value - state) if tau > 0 else value - state
        out.append(state + offset + drift_per_s * time_s + rng.gauss(0.0, noise_sd))
    return out


def response_noise_sd(spec_noise, response_s):
    reference = _p("detector.reference_response_s")
    return spec_noise * _p("detector.astm_noise_to_sd") * (reference / response_s) ** _p("detector.response_noise_exponent")


# ---------------------------------------------------------------- data system: peak detection and integration

def integrate(times, values, *, noise_window, baseline_window, height_reject=0.0, area_reject=0.0, area_scale=60.0,
              min_signal_to_noise=3.0):
    """Peak table of a raw trace (the data-system step; it sees only the trace).

    times in the trace's axis unit (min, mL), values in signal units. Noise is the standard deviation and the
    peak-to-peak band of the trace inside ``noise_window`` (axis units). The baseline is a running low percentile over
    ``baseline_window``; contiguous regions above baseline + 2 SD are peak clusters, split at local minima
    (perpendicular drop). Each peak reports apex (parabolic interpolation), height and area above the cluster's
    straight baseline (area in signal x seconds when area_scale converts the axis to seconds), width at half height,
    plates N = 5.54 (t/w50)^2, resolution 1.18 (t2 - t1)/(w50,1 + w50,2) to the previous peak (EP half-height
    formula), USP tailing at 5 % height, signal-to-noise 2H/h (EP, h the peak-to-peak noise). Peaks under the
    signal-to-noise limit, the height reject or the area reject are not reported."""
    n = len(values)
    if n < 8:
        return {"noise_sd": None, "noise_peak_to_peak": None, "peaks": []}
    window = [values[i] for i in range(n) if noise_window[0] <= times[i] <= noise_window[1]]
    if len(window) < 5:
        window = values[: max(5, n // 20)]
    mean = sum(window) / len(window)
    sd = sqrt(sum((v - mean) ** 2 for v in window) / (len(window) - 1)) or 1e-30
    peak_to_peak = (max(window) - min(window)) or sd
    dt = (times[-1] - times[0]) / (n - 1)
    half = max(3, int(baseline_window / dt / 2))
    # running 20th percentile on a coarse stride
    stride = max(1, half // 4)
    anchors, levels = [], []
    for centre in range(0, n, stride):
        segment = sorted(values[max(0, centre - half): min(n, centre + half + 1)])
        anchors.append(centre)
        levels.append(segment[len(segment) // 5])
    baseline = []
    k = 0
    for i in range(n):
        while k + 1 < len(anchors) - 1 and anchors[k + 1] <= i:
            k += 1
        if len(anchors) == 1 or i <= anchors[0]:
            baseline.append(levels[0])
            continue
        if i >= anchors[-1]:
            baseline.append(levels[-1])
            continue
        a0, a1 = anchors[k], anchors[k + 1]
        baseline.append(levels[k] + (levels[k + 1] - levels[k]) * (i - a0) / (a1 - a0))
    residual = [values[i] - baseline[i] for i in range(n)]
    above = [r > 2 * sd for r in residual]
    clusters, i = [], 0
    while i < n:
        if not above[i]:
            i += 1
            continue
        start = i
        while i < n and above[i]:
            i += 1
        end = i - 1
        # extend to where the residual falls back to the baseline band
        while start > 0 and residual[start - 1] > 0.5 * sd and residual[start - 1] <= residual[start] + 3 * sd:
            start -= 1
        while end < n - 1 and residual[end + 1] > 0.5 * sd and residual[end + 1] <= residual[end] + 3 * sd:
            end += 1
        if clusters and start <= clusters[-1][1] + 1:
            clusters[-1] = (clusters[-1][0], max(end, clusters[-1][1]))
        else:
            clusters.append((start, end))
    peaks = []
    for start, end in clusters:
        if end - start < 2:
            continue
        line_start, line_end = values[start], values[end]

        def line(j, start=start, end=end, line_start=line_start, line_end=line_end):
            return line_start + (line_end - line_start) * (j - start) / (end - start)

        corrected = [values[j] - line(j) for j in range(start, end + 1)]
        smooth = [sum(corrected[max(0, j - 1): j + 2]) / len(corrected[max(0, j - 1): j + 2]) for j in range(len(corrected))]
        maxima = [j for j in range(1, len(smooth) - 1) if smooth[j] >= smooth[j - 1] and smooth[j] > smooth[j + 1]
                  and smooth[j] > 3 * sd]
        if not maxima:
            maxima = [max(range(len(smooth)), key=smooth.__getitem__)]
        # keep maxima separated by a valley deeper than 3 SD (prominence)
        kept = [maxima[0]]
        for j in maxima[1:]:
            valley = min(smooth[kept[-1]: j + 1])
            if min(smooth[kept[-1]], smooth[j]) - valley > 3 * sd:
                kept.append(j)
            elif smooth[j] > smooth[kept[-1]]:
                kept[-1] = j
        bounds = [0]
        for a, b in zip(kept, kept[1:]):
            bounds.append(min(range(a, b + 1), key=smooth.__getitem__))
        bounds.append(len(corrected) - 1)
        for index, apex in enumerate(kept):
            lo, hi = bounds[index], bounds[index + 1]
            a = max(lo, min(hi, max(range(lo, hi + 1), key=corrected.__getitem__)))
            y0 = corrected[a - 1] if a > lo else corrected[a]
            y1, y2 = corrected[a], corrected[a + 1] if a < hi else corrected[a]
            denominator = y0 - 2 * y1 + y2
            shift = 0.5 * (y0 - y2) / denominator if denominator < 0 else 0.0
            shift = max(-0.5, min(0.5, shift))
            apex_time = times[start + a] + shift * dt
            height = y1 - 0.25 * (y0 - y2) * shift
            area = sum((corrected[j] + corrected[j + 1]) / 2 for j in range(lo, hi)) * dt * area_scale

            if height <= 0 or corrected[a] <= height / 2:
                continue

            def crossing(level, direction):
                j = a
                while lo < j < hi and corrected[j] > level:
                    j += direction
                if corrected[j] > level or j == a:
                    return None
                inner = j - direction
                y_in, y_out = corrected[inner], corrected[j]
                fraction = (y_in - level) / (y_in - y_out) if y_in != y_out else 0.0
                return times[start + inner] + direction * fraction * dt

            left, right = crossing(height / 2, -1), crossing(height / 2, 1)
            width = right - left if left is not None and right is not None else None
            left5, right5 = crossing(0.05 * height, -1), crossing(0.05 * height, 1)
            tailing = ((right5 - left5) / (2 * (apex_time - left5)) if left5 is not None and right5 is not None
                       and apex_time > left5 else None)
            snr = 2 * height / peak_to_peak
            if snr < min_signal_to_noise or height < height_reject or area < area_reject:
                continue
            peaks.append({"time": apex_time, "height": height, "area": area, "width_50": width,
                          "plates": 5.54 * (apex_time / width) ** 2 if width else None,
                          "tailing_factor": tailing, "signal_to_noise": snr,
                          "start": times[start + lo], "end": times[start + hi]})
    total = sum(peak["area"] for peak in peaks) or 1.0
    for index, peak in enumerate(peaks):
        peak["area_percent"] = 100.0 * peak["area"] / total
        previous = peaks[index - 1] if index else None
        peak["resolution"] = (1.18 * (peak["time"] - previous["time"]) / (peak["width_50"] + previous["width_50"])
                              if previous and peak["width_50"] and previous["width_50"] else None)
    return {"noise_sd": sd, "noise_peak_to_peak": peak_to_peak, "peaks": peaks}


def _round(value, digits=6):
    if value is None:
        return None
    if isinstance(value, float):
        return float(f"{value:.{digits}g}")
    return value


def rounded_peaks(table, keys, axis_round=4):
    out = []
    for peak in table["peaks"]:
        row = {}
        for key, name in keys.items():
            value = peak.get(key)
            row[name] = round(value, axis_round) if key in ("time", "start", "end") and value is not None else _round(value)
        out.append(row)
    return out


def linear_fit(xs, ys):
    """Least-squares line (intercept, slope, r squared)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    intercept = my - slope * mx
    sst = sum((y - my) ** 2 for y in ys)
    sse = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    return intercept, slope, max(0.0, 1 - sse / sst) if sst > 0 else 1.0


# ---------------------------------------------------------------- vials and devices

class Vial:
    """A labelled vial; ``well`` is the shared sample state (absorbance_reader.Well)."""

    def __init__(self, vial_id, well, capacity_ul):
        self.id, self.well, self.capacity_ul = vial_id, well, capacity_ul

    def view(self):
        """What an operator sees: the label and the liquid level, not the composition."""
        return {"vial_id": self.id, "volume_ul": round(self.well.volume_ul, 3)}


class DeviceFault(_BaseDeviceFault):
    """A device-side refusal with a declared error identifier (mapped to a SiLA DefinedExecutionError)."""


class AnalyticalDevice:
    """Shared state machine: tray positions, one sequence job at a time, injected faults, ledgers and hidden draws."""

    key = ""
    states = ("idle", "running", "faulted")
    faults = ("readout_failed",)
    vial_capacity_ul = 2000.0

    def __init__(self, *, instance_id=None, seed=0, faults=None, ambient_c=None, official_ops=False):
        self.id = instance_id or self.key
        self.ambient_c = _p("lab.ambient_temperature_c") if ambient_c is None else ambient_c
        self.official_ops = bool(official_ops)
        self._state = "idle"
        self._time_s = 0.0
        self._jobs = {}
        self._truth = {}
        self._active = None
        self._official_job = None
        self._rng = Random(f"{self.key}:{seed}")
        self._faults = dict(faults or {})
        self._ledger = {"injected": {}, "flow_path": {}, "carryover": {}, "waste": {}, "vented": {}, "moved_ul": 0.0}
        self.positions = {name: None for name in self.position_names()}
        self.method = None
        self._theta = self._draw_theta(Random(f"{self.key}:{seed}:theta"))

    # ---------------------------------------------------------- layout
    def position_names(self):
        raise NotImplementedError

    def _draw_theta(self, rng):
        return {}

    def official_commands(self):
        return ()

    def official_command_specs(self):
        return {}

    def on_method_changed(self, method):
        """Hook called when set_parameters updates the station method."""

    # ---------------------------------------------------------- public view
    def inspect(self):
        return {"device_id": self.id, "asset": self.key, "state": self._state, "time_s": self._time_s,
                "active_job": self._active,
                "positions": {name: vial.view() for name, vial in self.positions.items() if vial is not None}}

    def truth(self):
        """Evaluator-only: hidden draws, per-job injected amounts and the material ledger."""
        return {"theta": deepcopy(self._theta), "jobs": deepcopy(self._truth), "ledger": deepcopy(self._ledger)}

    def job_result(self, job_id):
        if job_id not in self._jobs:
            raise KeyError(job_id)
        return deepcopy(self._jobs[job_id])

    def ledger_amounts(self):
        """Per component: amount inside the device's books (flow path, carry-over, waste, vented)."""
        out = {}
        for book in ("flow_path", "carryover", "waste", "vented"):
            for name, value in self._ledger[book].items():
                out[name] = out.get(name, 0.0) + value
        return out

    # ---------------------------------------------------------- vials
    def place(self, position, vial):
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running a sequence", "wait for the sequence to end")
        if position not in self.positions:
            raise DeviceFault("PositionUnknown", f"{self.id} has no position {position!r}",
                              f"use one of {self.position_names()[0]} to {self.position_names()[-1]}")
        if self.positions[position] is not None:
            raise DeviceFault("PositionOccupied", f"{position} on {self.id} already holds {self.positions[position].id}",
                              "remove that vial first or choose an empty position")
        if vial.well.volume_ul > self.capacity_for(position) + 1e-9:
            raise DeviceFault("VialOverfilled", f"{vial.id} holds more than {self.capacity_for(position)} µL",
                              "use a vial filled within the tray's vial volume")
        self.positions[position] = vial

    def remove(self, position):
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running a sequence", "wait for the sequence to end")
        vial = self.positions.get(position)
        if vial is None:
            raise DeviceFault("VialMissing", f"no vial at {position} on {self.id}", "name an occupied position")
        self.positions[position] = None
        return vial

    def capacity_for(self, position):
        return self.vial_capacity_ul

    # ---------------------------------------------------------- jobs
    def _check_time(self, now_s):
        if now_s is None:
            return self._time_s
        if type(now_s) not in (int, float) or not isfinite(now_s) or now_s < self._time_s - 1e-9:
            raise ValueError("The station clock must advance monotonically")
        return max(float(now_s), self._time_s)

    def start_sequence(self, rows, method, *, now_s=None, command="run_sequence"):
        now_s = self._check_time(now_s)
        if self._state == "running":
            raise DeviceFault("DeviceBusy", f"{self.id} is running {self._active}", "wait for it to end or cancel it")
        if self._state == "faulted":
            raise DeviceFault("DeviceFaulted", f"{self.id} is faulted", "call recover first")
        self._validate_sequence(rows, method)
        self.method = deepcopy(method)
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        plan, clock = [], now_s
        for index, row in enumerate(rows):
            entry = self._plan_row(index, row, clock)
            plan.append(entry)
            clock = entry["next_s"]
        fault = self._faults.pop(number, None)
        finish = max([clock] + [entry["end_s"] for entry in plan])
        job = {"job_id": job_id, "command": command, "status": "running", "parameters": {"rows": deepcopy(rows)},
               "method": deepcopy(method), "started_s": now_s, "expected_finish_s": finish, "injections": []}
        self._jobs[job_id] = job
        self._truth[job_id] = {"fault": fault, "injections": []}
        self._plan = plan
        self._active, self._state, self._time_s = job_id, "running", now_s
        self.advance_to(now_s)
        return job_id

    def _validate_sequence(self, rows, method):
        """Check instrument-specific setup before registering the job."""

    def _plan_row(self, index, row, clock):
        raise NotImplementedError

    def advance_to(self, now_s):
        now_s = self._check_time(now_s)
        if self._active is not None:
            job = self._jobs[self._active]
            if self._official_job is not None:
                if now_s >= job["expected_finish_s"] - 1e-9:
                    finish_s = job["expected_finish_s"]
                    elapsed_s = max(0.0, finish_s - job["started_s"])
                    result = self._settle_official_job(job, elapsed_s, cancelled=False)
                    job.update(status="completed", finished_s=finish_s, **(result or {}))
                    self._official_job = None
                    self._active = None
                    self._state = "idle"
                    self._time_s = max(self._time_s, finish_s)
            else:
                for entry in self._plan:
                    if entry["status"] == "planned" and entry["inject_s"] <= now_s + 1e-9:
                        self._inject_entry(entry)
                    if entry["status"] == "injected" and entry["end_s"] <= now_s + 1e-9:
                        self._acquire_entry(job, entry)
                        if self._state == "faulted":
                            break
                    if entry["status"] in ("planned", "injected"):
                        break
                if self._state != "faulted" and all(entry["status"] not in ("planned", "injected") for entry in self._plan):
                    self._finish(job, job["expected_finish_s"], "completed")
        self._time_s = max(self._time_s, now_s)
        return self.inspect()

    def _start_official_job(self, command, arguments, duration_s, state, *, now_s=None):
        now_s = self._check_time(now_s)
        number = len(self._jobs) + 1
        job_id = f"{self.key}-{number}"
        finish = round(now_s + duration_s, 6)
        job = {"job_id": job_id, "command": command, "status": "running", "parameters": dict(arguments),
               "started_s": now_s, "expected_finish_s": finish}
        self._jobs[job_id] = job
        self._official_job = dict(state, duration_s=float(duration_s))
        self._plan = []
        self._active = job_id
        self._state = "running"
        self._time_s = now_s
        return {"job_id": job_id, "status": "running", "started_s": now_s, "expected_finish_s": finish}

    def _settle_official_job(self, job, elapsed_s, *, cancelled):
        raise NotImplementedError

    def _inject_entry(self, entry):
        vial = self.positions.get(entry["position"])
        if vial is None:
            entry["status"] = "skipped"
            self._jobs[self._active]["injections"].append(
                {"row": entry["row"], "position": entry["position"], "status": "vial_not_found",
                 "message": f"no vial at {entry['position']}; the row was skipped"})
            return
        before = vial.well
        taken = self._draw(vial, entry)
        self._lineage_inject(vial, before, entry, taken=taken)
        entry["taken"] = taken
        entry["vial_id"] = vial.id
        entry["status"] = "injected"
        add_components(self._ledger["injected"], taken)
        self._truth[self._active]["injections"].append(
            {"row": entry["row"], "position": entry["position"], "vial_id": vial.id, "injected": amounts_of(taken)})

    def _draw(self, vial, entry):
        vial.well, taken = take_aliquot(vial.well, entry["volume_ul"])
        self._ledger["moved_ul"] += entry["volume_ul"]
        return taken

    # ---------------------------------------------------------- lineage hooks (simulator/lineage.py)
    def _lineage_vial(self, log, vial, well, time_s):
        """The lineage node of a vial's contents (``well``: before the command changed them). A vial is a one-well
        vessel at (vial ID, "A1"); contents that predate the log become a station origin named after the vial, and
        contents handed over from another cell's log a root whose external link is the sender's node."""
        return lineage.held(log, vial.id, "A1", well, time_s=time_s, origin="station", label=lineage_label(vial.id))

    def _lineage_job(self):
        return self._jobs[self._active]

    def _lineage_params(self, entry, **extra):
        """The agent's command for one sequence row: the command name and the row as given (public)."""
        job = self._lineage_job()
        return {"command": job["command"], **job["parameters"]["rows"][entry["row"] - 1], **extra}

    def _lineage_inject(self, vial, before, entry, *, taken=None):
        """The drawn or injected sample ends in the instrument (flow path, carry-over, waste): consume, no new node.
        Every subclass draws through _inject_entry, so this is the one hook for INJECT and the draws of the
        analytical_extra instruments (a draw that moves no liquid, such as headspace gas, consumes 0 µL). The set
        volume is the injection volume of the agent's row or method; instruments without one (uptake, loop, capsule,
        capillary injection) have none."""
        log = lineage.active(self)
        if log is None:
            return
        job = self._lineage_job()
        sample = self._lineage_vial(log, vial, before, job["started_s"])
        drawn = max(0.0, before.volume_ul - vial.well.volume_ul)
        vial.well = lineage.tag(vial.well, sample)
        row = job["parameters"]["rows"][entry["row"] - 1]
        commanded = row.get("injection_volume", (self.method or {}).get("injection_volume"))  # None: no set volume
        ev = log.record("consume", instrument=self.id, time_s=job["started_s"], inputs=[(sample, drawn)], loss_ul=drawn,
                        params=self._lineage_params(entry, to="instrument"), set_volume_ul=commanded)
        if log._exact_location_fields and vial.well.volume_ul <= 0:
            log.clear(vial.id, "A1")
            vial.well = lineage.tag(vial.well, "")
        if log._host_receipts:
            if vial.well.components or vial.well.dye_nmol > 0:
                lineage.record_well_component_receipts(log, ev.seq, sample, "vial", vial.well)
            drawn_components = taken if taken is not None else sample_state.subtract(before.components, vial.well.components)
            lineage.record_component_mapping_receipts(
                log, ev.seq, sample, "device", drawn_components, reference_well=before
            )
            dye_drawn = max(0.0, before.dye_nmol - vial.well.dye_nmol)
            if dye_drawn > 0:
                log.record_component_receipt(
                    ev.seq, sample, "device", sample_state.DYE,
                    sample_state.component_type(sample_state.DYE).unit, dye_drawn,
                )

    def _acquire_entry(self, job, entry):
        fault = self._truth[job["job_id"]]["fault"]
        books = self._route(entry)
        if fault == "readout_failed":
            entry["status"] = "failed"
            job["injections"].append({"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                                      "status": "failed", "error": "readout_failed"})
            self._finish(job, entry["end_s"], "failed", error="readout_failed")
            return books
        record = self._measure(entry, books)
        entry["status"] = "acquired"
        job["injections"].append(record)
        return books

    def _route(self, entry):
        """Book the injected material: carry-over share kept for the next injection, the rest to waste."""
        carry = self._carryover_fraction()
        previous = dict(self._ledger["carryover"])
        self._ledger["carryover"] = {}
        sample = {}
        for name, item in entry["taken"].items():
            sample[name] = item.amount
        for name, amount in previous.items():
            sample[name] = sample.get(name, 0.0) + amount
        entry["eluted"] = sample
        for name, amount in sample.items():
            kept = amount * carry
            self._ledger["carryover"][name] = self._ledger["carryover"].get(name, 0.0) + kept
            self._ledger["waste"][name] = self._ledger["waste"].get(name, 0.0) + amount - kept
        return sample

    def _carryover_fraction(self):
        return 0.0

    def _finish(self, job, end_s, status, error=None):
        job.update(status=status, finished_s=end_s)
        if error:
            job["error"] = error
        for entry in self._plan:
            if entry["status"] == "planned":
                entry["status"] = "not_run"
                job["injections"].append({"row": entry["row"], "position": entry["position"], "status": "not_run"})
        self._state = "faulted" if status == "failed" else "idle"
        self._active = None
        self._time_s = max(self._time_s, end_s)

    def cancel(self, *, now_s=None):
        """Abort the sequence now: acquired rows stay, the row on the column is lost to waste, later rows do not run."""
        now_s = self._check_time(now_s)
        if self._active is None:
            raise DeviceFault("NoActiveJob", f"{self.id} has no running job", "nothing to cancel")
        job = self._jobs[self._active]
        self.advance_to(now_s)
        if self._active is None:
            return deepcopy(job)
        if self._official_job is not None:
            elapsed_s = max(0.0, now_s - job["started_s"])
            result = self._settle_official_job(job, elapsed_s, cancelled=True)
            job.update(status="cancelled", finished_s=now_s, **(result or {}))
            self._official_job = None
            self._active = None
            self._state = "idle"
            self._time_s = max(self._time_s, now_s)
            return deepcopy(job)
        for entry in self._plan:
            if entry["status"] == "injected":
                self._route(entry)
                entry["status"] = "aborted"
                job["injections"].append({"row": entry["row"], "position": entry["position"], "vial_id": entry["vial_id"],
                                          "status": "aborted"})
        self._finish(job, now_s, "cancelled")
        self._state = "idle"
        return deepcopy(job)

    def recover(self):
        if self._state != "faulted":
            raise DeviceFault("NotFaulted", f"{self.id} is not faulted", "recover only clears a fault")
        self._state = "idle"
        return self.inspect()

    def _measure(self, entry, sample):
        raise NotImplementedError


def _grid(stop, rate_hz, unit_s=60.0):
    """Sample times (seconds) on a grid anchored at 0 with the detector data rate, up to ``stop`` (axis units)."""
    count = int(stop * unit_s * rate_hz + 1e-9) + 1
    return [i / rate_hz for i in range(count)]
