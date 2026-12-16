"""NanoDSF thermal ramps on a chip with a separately handled lid."""

from bisect import bisect_left, bisect_right
from dataclasses import replace
from math import exp, isfinite
from statistics import median

from . import register
from .common import Station, StationAction, reject, require_access, require_seal
from .protein_sec import SecondaryCarrier, apply_actual_volumes, configure_samples, secondary_actions, tray_actions

_ASSET = "protein_nanodsf"
_RUN = "run_nanodsf"
SIGNED_RATIO_MODE = "signed_ratio_fit_v1"
_DOCK = "bench.lid"
_POSITION = "lid"
_LID_ID = "chip-lid"
_RUNTIME_CHECK = "Verify actual capillary sample suitability at runtime."
_PRECONDITIONS = (
    "Chip seated and unsealed, device idle, tray closed, lid seated, and sample present in each selected capillary. "
    "The capillaries must be sealed for long or high-temperature runs. The job cannot be cancelled."
)
_TRACE_FIELDS = {
    "temperature_c[]": ("°C", "Temperature at each reading"),
    "time_s[]": ("s", "Time from the start of the run"),
    "f330[]": ("counts", "Fluorescence at 330 nm"),
    "f350[]": ("counts", "Fluorescence at 350 nm"),
    "ratio[]": ("1", "F350/F330"),
    "ratio_derivative[]": ("1/°C", "First derivative of F350/F330"),
    "backreflection[]": ("mAU", "Back-reflection signal"),
    "tm_c": ("°C", "Apparent unfolding temperature, when detected"),
    "ip_c[]": ("°C", "Detected fluorescence-ratio inflection points"),
    "onset_c": ("°C", "Onset of the fluorescence-ratio change, when detected"),
    "turbidity_onset_c": ("°C", "Onset of the back-reflection change on heating, when detected"),
}


_SIGNED_TRACE_FIELDS = _TRACE_FIELDS | {
    "tm_c": ("°C", "Compatibility temperature for the signed IP with greatest prominence"),
    "ip_c[]": ("°C", "Fluorescence-ratio inflection points in scan order"),
    "ip_directions[]": ("1", "Increasing or decreasing F350/F330 versus temperature for each IP"),
    "onset_c": ("°C", "First transition's 0.5% fitted baseline departure, if determined"),
    "onset_status": ("1", "Whether onset was determined, signal missing, trace insufficient, no transition or fit rejected"),
    "ratio_interpretation": ("1", "The opt-in fluorescence-ratio interpretation mode"),
}
_SMOOTH_HALF_WIDTH_C = 1.5
_SHOULDER_C = 7.0
_EDGE_MARGIN_C = 4.0
_MIN_SEPARATION_C = 3.0
_ONSET_DEPARTURE = 0.005
_ONSET_LOOKBACK_C = 26.0


def _line_fit(x, y):
    """Unweighted regression in centred coordinates, returning slope and mean."""
    count = len(x)
    x_mean, y_mean = sum(x) / count, sum(y) / count
    slope = sum((a - x_mean) * (b - y_mean) for a, b in zip(x, y, strict=True))
    return slope / sum((a - x_mean)**2 for a in x), x_mean, y_mean


def _smooth_ratio(temperature, ratios):
    values, slopes = [], []
    n = len(temperature)
    for i, point in enumerate(temperature):
        first = bisect_left(temperature, point - _SMOOTH_HALF_WIDTH_C)
        last = bisect_right(temperature, point + _SMOOTH_HALF_WIDTH_C)
        if last - first < 5:
            first = min(max(i - 2, 0), n - 5)
            last = first + 5
        slope, center, level = _line_fit(temperature[first:last], ratios[first:last])
        values.append(level + slope * (point - center))
        slopes.append(slope)
    return values, slopes


def _candidate_peaks(x, slopes, ratio_noise, ratio_scale):
    candidates = []
    # Require prominence above roughness, a scale floor and 12% of the dominant
    # transition. Filter the two directions symmetrically.
    noise_floor = max(6 * ratio_noise / _SMOOTH_HALF_WIDTH_C, 0.002 * ratio_scale / _SMOOTH_HALF_WIDTH_C)
    for i in range(1, len(x) - 1):
        slope = slopes[i]
        if slope == 0:
            continue
        sign = 1 if slope > 0 else -1
        if sign * slopes[i - 1] >= abs(slope) or sign * slopes[i + 1] > abs(slope):
            continue
        left, right = bisect_left(x, x[i] - _SHOULDER_C), bisect_right(x, x[i] + _SHOULDER_C)
        if left == i or right == i + 1 or x[i] - x[0] < _EDGE_MARGIN_C or x[-1] - x[i] < _EDGE_MARGIN_C:
            continue
        left_shoulder = min(sign * s for s in slopes[left:i])
        right_shoulder = min(sign * s for s in slopes[i + 1:right])
        # An opposite slope can bound a peak but cannot add to its prominence.
        prominence = abs(slope) - max(0.0, left_shoulder, right_shoulder)
        if prominence >= noise_floor:
            candidates.append((i, sign, prominence))
    selected = []
    for i, sign, weight in sorted(candidates, key=lambda item: (-item[2], item[0])):
        if not selected or (weight >= 0.12 * selected[0][2]
                            and all(abs(x[i] - x[j]) >= _MIN_SEPARATION_C for j, _, _ in selected)):
            selected.append((i, sign, weight))
    return sorted(selected)


def _sigmoid(point, midpoint, width):
    scaled = max(-80.0, min(80.0, (point - midpoint) / width))
    return 1 / (1 + exp(-scaled))


def _fit_onset(x, ratios, peaks, noise):
    index, sign, _ = peaks[0]
    peak_c = x[index]
    # Fit around the first transition only. The next IP can cut off the
    # falling/right shoulder; a missing shoulder is a fit failure.
    right_c = peak_c + 7.0
    if len(peaks) > 1:
        right_c = min(right_c, (peak_c + x[peaks[1][0]]) / 2)
    lo, hi = bisect_left(x, peak_c - _ONSET_LOOKBACK_C), bisect_right(x, right_c)
    if hi - lo < 12 or peak_c - x[lo] < 3.0 or x[hi - 1] - peak_c < 2.0:
        return None
    points, signal = x[lo:hi], ratios[lo:hi]
    line_slope, center, line_level = _line_fit(points, signal)
    offset = [p - center for p in points]
    residuals = [v - (line_level + line_slope * d) for v, d in zip(signal, offset, strict=True)]
    line_error = sum(value**2 for value in residuals)
    best = None
    for shift in (-0.6, -0.3, 0.0, 0.3, 0.6):
        midpoint = peak_c + shift
        for width in (0.3, 0.45, 0.65, 0.9, 1.2, 1.6, 2.1, 2.8, 3.6, 4.5, 5.8):
            basis = [_sigmoid(p, midpoint, width) for p in points]
            slope, _, level = _line_fit(points, basis)
            shape = [b - (level + slope * d) for b, d in zip(basis, offset, strict=True)]
            shape_energy = sum(q**2 for q in shape)
            if shape_energy == 0:
                continue
            amplitude = sum(y * q for y, q in zip(residuals, shape, strict=True)) / shape_energy
            if sign * amplitude <= 0:
                continue
            error = sum((y - amplitude * q)**2 for y, q in zip(residuals, shape, strict=True))
            if best is None or error < best[0]:
                best = error, amplitude, midpoint, width, line_level - amplitude * level, line_slope - amplitude * slope
    if best is None or best[0] > 0.5 * line_error:
        return None
    _, amplitude, midpoint, width, level, slope = best
    if abs(amplitude) < 6 * noise:
        return None

    def baseline(point):
        return level + slope * (point - center)

    def deviation(point):
        return abs(amplitude) * _sigmoid(point, midpoint, width) - _ONSET_DEPARTURE * baseline(point)

    left, right = points[0], midpoint
    if min(baseline(left), baseline(right)) <= 0:
        return None
    if deviation(left) >= 0 or deviation(right) < 0:
        return None
    for _ in range(32):
        middle = (left + right) / 2
        if deviation(middle) >= 0:
            right = middle
        else:
            left = middle
    return (left + right) / 2


def interpret_ratio(temperature_c, ratio):
    """Analyze only the observed F350/F330 trace. No simulator truth enters the fit."""
    result = {"ratio_interpretation": SIGNED_RATIO_MODE, "ratio_derivative": [],
              "ip_c": [], "ip_directions": [], "tm_c": None, "onset_c": None, "onset_status": "signal_missing"}
    if not ratio or any(r is None for r in ratio):
        return result
    result["onset_status"] = "insufficient_trace"
    if (len(ratio) != len(temperature_c) or len(ratio) < 9
            or not all(isfinite(t) for t in temperature_c)
            or not all(isfinite(r) and r > 0 for r in ratio)):
        return result
    scan_sign = 1 if temperature_c[-1] > temperature_c[0] else -1
    x = [t * scan_sign for t in temperature_c]
    if any(a >= b for a, b in zip(x, x[1:])) or x[-1] - x[0] < 2 * _EDGE_MARGIN_C:
        return result
    filtered = [ratio[0], *(median(ratio[i - 1:i + 2]) for i in range(1, len(ratio) - 1)), ratio[-1]]
    smooth, slopes = _smooth_ratio(x, filtered)
    residuals = [r - s for r, s in zip(ratio, smooth, strict=True)]
    center = median(residuals)
    noise = 1.4826 * median(abs(r - center) for r in residuals)
    peaks = _candidate_peaks(x, slopes, noise, median(ratio))
    result["ratio_derivative"] = [scan_sign * value for value in slopes]
    result["onset_status"] = "no_transition"
    if peaks:
        result["ip_c"] = [temperature_c[i] for i, _, _ in peaks]
        result["ip_directions"] = ["increasing" if sign * scan_sign > 0 else "decreasing" for _, sign, _ in peaks]
        result["tm_c"] = temperature_c[max(peaks, key=lambda item: item[2])[0]]
        onset = _fit_onset(x, filtered, peaks, noise)
        result["onset_c"] = onset * scan_sign if onset is not None else None
        result["onset_status"] = "determined" if onset is not None else "fit_rejected"
    return result


def _setup(session, device):
    from labdojo.simulator.protein_characterization import CapillaryLid

    apply_actual_volumes(session, device)
    return SecondaryCarrier(session.device_object(device), CapillaryLid(_LID_ID), _POSITION, "Capillary lid", "lid_id")


def _public_state(obj):
    state = obj.instrument.inspect()
    return {"lid_id": state["lid_id"],
            "lid_port": f"{state['device_id']}.{_POSITION}" if state["lid_id"] is not None else _DOCK}


def _move_require(state, port, role, checks):
    if role == "source" and state["lid_id"] is not None:
        reject("CommandRejected", "Remove the capillary lid before moving the chip",
               f"call {state['device_id']} unload_labware --position {_POSITION}")


def _arguments(device, parameters, plate):
    from labdojo.simulator.device_commands import START_COMMANDS
    from labdojo.simulator.protein_characterization import NanoDSF

    specs = {name: dict(spec) for name, spec in START_COMMANDS[_ASSET][_RUN].arguments.items()}
    low, high = NanoDSF.temperature_range(parameters)
    for name in ("start_temperature", "end_temperature"):
        del specs[name]["range_from"]
        specs[name].update(minimum=low, maximum=high,
                           description=f"{name.replace('_', ' ').capitalize()} of the thermal ramp, {low} to {high} °C")
    return specs


def _method(values):
    from labdojo.simulator.device_commands import START_COMMANDS

    specs = START_COMMANDS[_ASSET][_RUN].arguments
    return {key: values.get(key, spec["default"]) for key, spec in specs.items() if key != "wells"}


def _duration(values):
    method = _method(values)
    return (60 * (method["end_temperature"] - method["start_temperature"]) / method["heating_rate"]
            * (2 if method["refolding"] else 1))


def _validate(view, values):
    from labdojo.simulator.device_commands import ValidationError
    from labdojo.simulator.protein_characterization import PARAMETER_EVIDENCE

    if any(well[0] not in "AB" for well in values["wells"]):
        raise ValidationError("wells", "The chip has capillary positions in rows A and B",
                              "select wells from A1 to A12 and B1 to B12")
    method = _method(values)
    if method["end_temperature"] <= method["start_temperature"]:
        raise ValidationError("end_temperature", "End temperature must exceed start temperature",
                              "set a higher end temperature")
    standard_max = PARAMETER_EVIDENCE["panta.temperature_range_c"]["value"][1]
    unsealed_max = PARAMETER_EVIDENCE["panta.unsealed_max_s"]["value"]
    if not method["capillaries_sealed"] and (method["end_temperature"] > standard_max or _duration(values) > unsealed_max):
        raise ValidationError("capillaries_sealed", "This thermal ramp requires sealed capillaries",
                              "seal the capillaries or shorten the ramp and lower its end temperature")


def _require(view, values, checks):
    require_access(view, "tray", False, f"call {view['device']} close_tray")
    require_seal(view, False, checks, "The chip must be unsealed", "use a chip without a plate seal")
    if view["state"]["lid_id"] is None:
        reject("CommandRejected", "The capillary lid must be loaded", "load the capillary lid before running")
    volumes = view["plate"]["well_volume_ul"]
    if any(volumes.get(well, 0) <= 0 for well in values["wells"]):
        reject("CommandRejected", "A selected capillary has no nominal sample", "select filled capillaries")
    checks.append(_RUNTIME_CHECK)


def _start(obj, values, settings):
    try:
        return obj.run_nanodsf(values["wells"], **_method(values))
    except ValueError:
        reject("CommandRejected", "The nanoDSF method could not start with the current sample",
               "check the loaded capillaries before retrying")


def _result(record, elapsed_s, *, signed=False):
    data = (record.get("result") or {}).get("capillaries")
    if data is None:
        return {}
    fields = tuple(key.removesuffix("[]") for key in (_SIGNED_TRACE_FIELDS if signed else _TRACE_FIELDS))

    def project(trace):
        if signed:
            trace = trace | interpret_ratio(trace["temperature_c"], trace["ratio"])
        return {name: trace[name] for name in fields}

    return {"capillaries": {
        well: {phase: project(trace)
               for phase, trace in scans.items() if phase in ("unfolding", "refolding")}
        for well, scans in data.items()
    }}


def _return_specs(fields):
    return {"capillaries": {"description": "Traces by capillary position and scan phase"},
            **{f"capillaries.position.scan.{key}": {"unit": unit, "description": description}
               for key, (unit, description) in fields.items()}}


def _signed_result(record, elapsed_s):
    return _result(record, elapsed_s, signed=True)


def _manual(catalog):
    return catalog[_ASSET]["manual"]


_actions = tray_actions()
_actions[_RUN] = StationAction(
    _RUN, "Record fluorescence and back-reflection during heating and optional refolding of selected capillaries. "
    "For a simplified analysis without the vendor software's full fit, the simulation interpolates onset temperatures "
    "at a threshold deviation from the first reading and takes transition temperatures from local derivative peaks.",
    synchronous=False, kernel_action=_RUN, measurement=True, budget=("reads",), arguments=_arguments,
    validate=_validate, require=_require, start=_start, duration=_duration, result=_result, preconditions=_PRECONDITIONS,
    returns=_return_specs(_TRACE_FIELDS),
)
STATION = Station(_ASSET, _actions, access="tray", explicit_only=True, settings=(), manual=_manual,
                  configure=configure_samples, setup=_setup, public_state=_public_state, move_require=_move_require)
_enabled = register(replace(
    STATION, layout_opt_in=True, labware=SecondaryCarrier.labware,
    actions=_actions | secondary_actions(_POSITION, _LID_ID, "lid_id", "lid_port", _DOCK, "load_lid", "unload_lid",
                                         "Device idle, chip seated, tray open", needs_plate=True),
))

_signed_action = replace(
    _actions[_RUN],
    description="Record the same optical trace and analyze F350/F330 in signed_ratio_fit_v1 mode. "
                "The simulation smooths the derivative to detect signed IPs and estimates the first onset "
                "against a fitted linear baseline. The fitting and filters are a development approximation.",
    result=_signed_result,
    returns=_return_specs(_SIGNED_TRACE_FIELDS),
)
register(replace(_enabled, actions=_enabled.actions | {_RUN: _signed_action}), mode=SIGNED_RATIO_MODE)

# Public aliases for official_ops opt-in adapters (keeps validate_cli_guard clean).
setup = _setup
public_state = _public_state
ENABLED_STATION = _enabled
