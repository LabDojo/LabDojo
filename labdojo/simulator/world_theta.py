"""Phase 2.5 five-layer theta parameter ownership manager for LabWorld.

Directly consumes module-provided ``THETA_SPECS`` / ``THETA_DRIFTS`` mappings at
runtime (zero ``labdojo/tools/`` dependency, zero AST scanning) and delegates all
sampling and time-drift evaluation to ``labdojo.simulator.theta.sample_for`` and
``Theta.value(name, time_s)`` without duplicating sampling or drift formulas.

Ownership layers:
1. ``lab``: single world-wide owner (``lab:world``) with optional ambient
   ``Conditions(temperature_c, relative_humidity)`` broadcast across ambient slots.
2. ``consumable``: lot-scoped owners keyed by ``lot_id`` (``consumable:<lot_id>``),
   shared across carriers carrying the same lot and isolated across distinct lots.
3. ``instrument``: device-scoped owners keyed by ``device_id``
   (``instrument:<device_id>``), independently sampled per device instance and
   evaluated at ``world.time_s`` via ``Theta.value(name, time_s)``.
4. ``fault``: tri-state (``null`` / ``near_zero`` / ``active``) + legal explicit
   overrides both on standalone world faults (``fault:world``) and on co-declared
   device/lab/consumable drift or fault parameters.
5. ``truth``: world-level evaluator truth owner (``truth:world``) plus unified
   evaluator-only ``truth(time_s=...)`` aggregation across all five layers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from math import isclose, isfinite
from types import MappingProxyType
from typing import Any

from labdojo.simulator import theta
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.sample_state import TEMPERATURE_RANGE_C


LAYERS: tuple[str, ...] = theta.LAYERS
CLASSES: tuple[str, ...] = theta.CLASSES
AMBIENT_RH_BOUNDS: tuple[float, float] = (0.0, 1.0)
AMBIENT_TEMPERATURE_C_BOUNDS: tuple[float, float] = (
    float(TEMPERATURE_RANGE_C[0]),
    float(TEMPERATURE_RANGE_C[1]),
)

LAB_ALLOWED_LAYERS: frozenset[str] = frozenset(("lab", "fault"))
INSTRUMENT_ALLOWED_LAYERS: frozenset[str] = frozenset(("instrument", "fault"))
CONSUMABLE_ALLOWED_LAYERS: frozenset[str] = frozenset(("consumable", "fault"))
FAULT_ALLOWED_LAYERS: frozenset[str] = frozenset(("fault",))
TRUTH_ALLOWED_LAYERS: frozenset[str] = frozenset(("truth",))

_STANDARD_TEMP_KEYS: tuple[str, ...] = (
    "lab.room_temperature_c",
    "lab.ambient_temperature_c",
)
_STANDARD_RH_KEYS: tuple[str, ...] = (
    "lab.room_relative_humidity",
    "lab.ambient_relative_humidity",
)
_TEMP_UNITS: frozenset[str] = frozenset(("°C", "C", "degC"))
_RH_UNITS: frozenset[str] = frozenset(("1",))
_FORCED_CLASS_PROBS: tuple[tuple[str, float], ...] = (
    ("null", 0.34),
    ("near_zero", 0.33),
    ("active", 0.33),
)


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    exact = str.__str__(value)
    if not exact or exact != exact.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return exact


def _to_finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        out = float(value)
    except OverflowError:
        return None
    return out if isfinite(out) else None


def lab_owner_id() -> str:
    """Canonical owner_id for the world-unique ``lab`` layer."""
    return "lab:world"


def instrument_owner_id(device_id: str) -> str:
    """Canonical owner_id for an instrument instance."""
    return f"instrument:{_check_nonempty_str(device_id, name='device_id')}"


def consumable_owner_id(lot_id: str) -> str:
    """Canonical owner_id for a consumable lot."""
    return f"consumable:{_check_nonempty_str(lot_id, name='lot_id')}"


def fault_owner_id(scope: str = "world") -> str:
    """Canonical owner_id for standalone world fault parameters."""
    return f"fault:{_check_nonempty_str(scope, name='scope')}"


def truth_owner_id() -> str:
    """Canonical owner_id for world-level ``truth`` parameters."""
    return "truth:world"


def _normalize_drifts(
    drifts: Mapping[str, Any] | None,
) -> dict[str, tuple[str, str]]:
    if drifts is None:
        return {}
    if not isinstance(drifts, Mapping):
        raise ValueError("drifts must be a mapping or None")
    out: dict[str, tuple[str, str]] = {}
    for raw_name, link in sorted(drifts.items(), key=lambda kv: str(kv[0])):
        if not isinstance(raw_name, str) or not isinstance(link, (tuple, list)) or len(link) != 2:
            raise ValueError("each drift entry must map a parameter name to a (rate_name, onset_name) pair")
        raw_rate, raw_onset = link
        if not (isinstance(raw_rate, str) and isinstance(raw_onset, str)):
            raise ValueError("drift entry targets must be string parameter names")
        name = _check_nonempty_str(raw_name, name="drift target")
        rate = _check_nonempty_str(raw_rate, name="drift rate")
        onset = _check_nonempty_str(raw_onset, name="drift onset")
        out[name] = (rate, onset)
    return out


def extract_theta_specs(
    source: Mapping[str, Mapping[str, Any]] | Any,
    *,
    drifts: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, tuple[str, str]]]:
    """Read and validate runtime ``THETA_SPECS`` / ``THETA_DRIFTS`` from a mapping or module/object.

    Performs pure runtime object/mapping inspection only (never uses AST scanning
    or ``labdojo/tools/``) and returns defensive deep copies so external mutation
    cannot perturb world state.
    """
    raw_specs: Any
    raw_drifts: Any = drifts
    if isinstance(source, Mapping):
        raw_specs = source
    else:
        raw_specs = getattr(source, "THETA_SPECS", None)
        if not isinstance(raw_specs, Mapping):
            raise TypeError(
                "theta spec source must be a mapping or an object/module exposing a THETA_SPECS mapping"
            )
        if raw_drifts is None:
            attr_drifts = getattr(source, "THETA_DRIFTS", None)
            if attr_drifts is not None:
                raw_drifts = attr_drifts

    problems = theta.check_specs(raw_specs)
    if problems:
        raise ValueError(f"invalid theta specs: {'; '.join(problems)}")

    norm_specs: dict[str, dict[str, Any]] = {}
    for raw_name in sorted(raw_specs, key=lambda k: str.__str__(k)):
        name = str.__str__(raw_name)
        norm_specs[name] = deepcopy(dict(raw_specs[raw_name]))

    norm_drifts = _normalize_drifts(raw_drifts)
    return norm_specs, norm_drifts


def filter_theta_specs(
    source: Mapping[str, Mapping[str, Any]] | Any,
    *,
    layers: Iterable[str],
    drifts: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, tuple[str, str]]]:
    """Filter a runtime ``THETA_SPECS`` mapping/module to the requested layer subset."""
    if isinstance(layers, (str, bytes)):
        raise TypeError("layers must be an iterable of layer names, not a string")
    allowed = frozenset(_check_nonempty_str(layer, name="layer") for layer in layers)
    unknown = allowed - set(LAYERS)
    if unknown:
        raise ValueError(f"unknown theta layers: {sorted(unknown)}")

    all_specs, all_drifts = extract_theta_specs(source, drifts=drifts)
    selected_specs = {
        name: entry
        for name, entry in all_specs.items()
        if str.__str__(entry["layer"]) in allowed
    }
    selected_names = set(selected_specs)
    selected_drifts = {
        target: pair
        for target, pair in all_drifts.items()
        if target in selected_names and pair[0] in selected_names and pair[1] in selected_names
    }
    return selected_specs, selected_drifts


def _validate_allowed_layers(
    specs: Mapping[str, Mapping[str, Any]],
    allowed_layers: frozenset[str],
    *,
    scope_label: str,
) -> None:
    for name, entry in specs.items():
        layer = str.__str__(entry["layer"])
        if layer not in allowed_layers:
            raise ValueError(
                f"{scope_label} owner does not accept parameter {name!r} from layer {layer!r}; "
                f"allowed layers: {sorted(allowed_layers)}"
            )


def _value_in_class_support(value: float, class_spec: Mapping[str, Any]) -> bool:
    if "value" in class_spec:
        return isclose(value, float(class_spec["value"]), abs_tol=1e-12, rel_tol=0.0)
    lo = float(class_spec["range"][0])
    hi = float(class_spec["range"][1])
    if class_spec.get("signed", False):
        mag = abs(value)
        return (lo - 1e-12) <= mag <= (hi + 1e-12)
    return (lo - 1e-12) <= value <= (hi + 1e-12)


def _draw_forced_class_via_sample_for(
    seed: int,
    owner_id: str,
    name: str,
    spec: Mapping[str, Any],
    target_cls: str,
) -> theta.Draw:
    """Sample a forced tri-state class strictly through ``theta.sample_for`` without duplicating RNG logic."""
    class_spec = spec["classes"][target_cls]
    forced_classes = {}
    for cls_name, prob in _FORCED_CLASS_PROBS:
        cloned = deepcopy(dict(class_spec))
        cloned["p"] = prob
        forced_classes[cls_name] = cloned
    forced_entry = {
        "layer": str.__str__(spec["layer"]),
        "unit": str.__str__(spec["unit"]),
        "evidence": str.__str__(spec["evidence"]),
        "source": str.__str__(spec["source"]),
        "clue": str.__str__(spec["clue"]),
        "affects": str.__str__(spec["affects"]),
        "classes": forced_classes,
    }
    sampled = theta.sample_for(seed, owner_id, {name: forced_entry})
    drawn_val = sampled.draws[name].value
    return theta.Draw(str.__str__(spec["layer"]), name, drawn_val, target_cls)


def _normalize_override_inputs(
    specs: Mapping[str, Mapping[str, Any]],
    *,
    overrides: Mapping[str, Any] | None,
    faults: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """Validate and canonicalize ``overrides`` and ``faults`` mappings before any draw mutation.

    Returns a JSON-plain canonical dict ``name -> {"kind": ...}`` describing each legal override.
    Error messages NEVER include sampled hidden values or sampled hidden classes (S2 safe).
    """
    if overrides is not None and not isinstance(overrides, Mapping):
        raise ValueError("overrides must be a mapping or None")
    if faults is not None and not isinstance(faults, Mapping):
        raise ValueError("faults must be a mapping or None")

    merged: dict[str, tuple[Any, bool]] = {}
    for raw_name, raw_val in (overrides or {}).items():
        name = _check_nonempty_str(raw_name, name="override parameter name")
        if name not in specs:
            raise ValueError(f"override references undeclared parameter {name!r}")
        merged[name] = (raw_val, False)

    for raw_name, raw_val in (faults or {}).items():
        name = _check_nonempty_str(raw_name, name="fault override parameter name")
        if name not in specs:
            raise ValueError(f"fault override references undeclared parameter {name!r}")
        if str.__str__(specs[name]["layer"]) != "fault":
            raise ValueError(f"faults override parameter {name!r} must belong to layer 'fault'")
        if name in merged:
            raise ValueError(f"duplicate override specified for parameter {name!r} in both overrides and faults")
        merged[name] = (raw_val, True)

    canonical: dict[str, dict[str, Any]] = {}
    for name in sorted(merged):
        raw_val, via_faults = merged[name]
        spec = specs[name]
        source_tag = "faults" if via_faults else "overrides"

        if isinstance(raw_val, str):
            cls_name = str.__str__(raw_val)
            if "classes" not in spec:
                raise ValueError(
                    f"{source_tag} class override is not valid for plain-range parameter {name!r}"
                )
            if cls_name not in CLASSES:
                raise ValueError(
                    f"{source_tag} class for {name!r} must be a valid tri-state class"
                )
            canonical[name] = {"mode": "class", "class": cls_name, "source": source_tag}
            continue

        num_val = _to_finite_float(raw_val)
        if num_val is not None:
            if "range" in spec:
                lo, hi = float(spec["range"][0]), float(spec["range"][1])
                if not ((lo - 1e-12) <= num_val <= (hi + 1e-12)):
                    raise ValueError(
                        f"{source_tag} numeric value for {name!r} is outside declared range support"
                    )
                clamped = min(max(num_val, lo), hi) if (num_val < lo or num_val > hi) else num_val
                canonical[name] = {"mode": "value", "value": float(clamped), "class": None, "source": source_tag}
            else:
                matched_cls: str | None = None
                for cls_name in CLASSES:
                    if _value_in_class_support(num_val, spec["classes"][cls_name]):
                        matched_cls = cls_name
                        break
                if matched_cls is None:
                    raise ValueError(
                        f"{source_tag} numeric value for {name!r} is outside declared tri-state class support"
                    )
                canonical[name] = {
                    "mode": "value",
                    "value": float(num_val),
                    "class": matched_cls,
                    "source": source_tag,
                }
            continue

        if isinstance(raw_val, Mapping):
            bad_keys = set(raw_val) - {"class", "value"}
            if bad_keys or "class" not in raw_val:
                raise ValueError(
                    f"{source_tag} mapping override for {name!r} must specify 'class' and optional 'value'"
                )
            if "classes" not in spec:
                raise ValueError(
                    f"{source_tag} mapping class override is not valid for plain-range parameter {name!r}"
                )
            raw_cls = raw_val["class"]
            if not isinstance(raw_cls, str) or str.__str__(raw_cls) not in CLASSES:
                raise ValueError(
                    f"{source_tag} class for {name!r} must be a valid tri-state class"
                )
            cls_name = str.__str__(raw_cls)
            if "value" not in raw_val:
                canonical[name] = {"mode": "class", "class": cls_name, "source": source_tag}
            else:
                explicit_num = _to_finite_float(raw_val["value"])
                if explicit_num is None:
                    raise ValueError(f"{source_tag} explicit value for {name!r} must be a finite real number")
                if not _value_in_class_support(explicit_num, spec["classes"][cls_name]):
                    raise ValueError(
                        f"{source_tag} explicit value for {name!r} is outside support of class {cls_name!r}"
                    )
                canonical[name] = {
                    "mode": "class_value",
                    "class": cls_name,
                    "value": float(explicit_num),
                    "source": source_tag,
                }
            continue

        raise ValueError(
            f"{source_tag} for {name!r} must be a finite number, tri-state class name, or {{'class', 'value'}} mapping"
        )

    return canonical


@dataclass(frozen=True)
class _OwnerRecord:
    """Immutable sampled owner entry keeping canonical specs, drifts, overrides, and live Theta."""

    scope: str
    key: str
    owner_id: str
    specs: dict[str, dict[str, Any]]
    drifts: dict[str, tuple[str, str]]
    overrides: dict[str, dict[str, Any]]
    theta: theta.Theta

    def same_definition(self, other: "_OwnerRecord") -> bool:
        return (
            self.scope == other.scope
            and self.key == other.key
            and self.owner_id == other.owner_id
            and self.specs == other.specs
            and self.drifts == other.drifts
            and self.overrides == other.overrides
            and self.theta.as_truth() == other.theta.as_truth()
        )

    def as_truth(self, *, time_s: float) -> dict[str, Any]:
        base_truth = self.theta.as_truth()
        values_at_time = {
            name: self.theta.value(name, time_s)
            for name in sorted(self.theta.draws)
        }
        return {
            "owner_id": self.owner_id,
            "layers": base_truth["layers"],
            "classes": base_truth["classes"],
            "drifts": base_truth["drifts"],
            "values_at_time_s": values_at_time,
            "overrides": deepcopy(self.overrides),
        }


@dataclass(frozen=True)
class _PreparedCarrierLot:
    """Pre-validated carrier-to-lot binding ready for atomic commit."""

    carrier_id: str
    lot_id: str
    lot_record: _OwnerRecord
    is_new_lot: bool


def _build_owner_record(
    seed: Any,
    *,
    scope: str,
    key: str,
    owner_id: str,
    specs: Mapping[str, Mapping[str, Any]],
    drifts: Mapping[str, tuple[str, str]] | None,
    overrides: Mapping[str, Any] | None,
    faults: Mapping[str, Any] | None,
    allowed_layers: frozenset[str],
) -> _OwnerRecord:
    norm_specs, norm_drifts = extract_theta_specs(specs, drifts=drifts)
    _validate_allowed_layers(norm_specs, allowed_layers, scope_label=scope)
    base = theta.sample_for(seed, owner_id, norm_specs, drifts=norm_drifts)
    canon_overrides = _normalize_override_inputs(norm_specs, overrides=overrides, faults=faults)

    if not canon_overrides:
        effective_theta = base
    else:
        onset_names = {pair[1] for pair in base.drifts.values()}
        updated_draws = dict(base.draws)
        for name, ov in canon_overrides.items():
            layer = str.__str__(norm_specs[name]["layer"])
            if ov["mode"] == "class":
                target_cls = ov["class"]
                if updated_draws[name].cls != target_cls:
                    updated_draws[name] = _draw_forced_class_via_sample_for(
                        base.seed,
                        base.owner_id,
                        name,
                        norm_specs[name],
                        target_cls,
                    )
            else:
                updated_draws[name] = theta.Draw(layer, name, float(ov["value"]), ov["class"])

            if name in onset_names and updated_draws[name].value < 0.0:
                raise ValueError(f"override for drift onset parameter {name!r} must be non-negative")

        effective_theta = theta.Theta(
            base.seed,
            updated_draws,
            base.drifts,
            owner_id=base.owner_id,
        )

    return _OwnerRecord(
        scope=scope,
        key=key,
        owner_id=owner_id,
        specs=norm_specs,
        drifts=dict(effective_theta.drifts),
        overrides=canon_overrides,
        theta=effective_theta,
    )


def _resolve_ambient_keys(
    specs: Mapping[str, Mapping[str, Any]],
    ambient_keys: tuple[str | None, str | None] | Mapping[str, str | None] | None,
) -> tuple[str | None, str | None]:
    """Resolve optional ``(temperature_c_key, relative_humidity_key)`` from ``lab`` layer specs."""
    if ambient_keys is not None:
        if isinstance(ambient_keys, Mapping):
            bad = set(ambient_keys) - {"temperature_c", "relative_humidity"}
            if bad:
                raise ValueError(f"ambient_keys mapping contains unsupported keys: {sorted(bad)}")
            raw_temp = ambient_keys.get("temperature_c")
            raw_rh = ambient_keys.get("relative_humidity")
        elif isinstance(ambient_keys, tuple) and len(ambient_keys) == 2:
            raw_temp, raw_rh = ambient_keys
        else:
            raise ValueError(
                "ambient_keys must be a (temperature_key, relative_humidity_key) 2-tuple, mapping, or None"
            )
        temp_key = None if raw_temp is None else _check_nonempty_str(raw_temp, name="temperature_c ambient key")
        rh_key = None if raw_rh is None else _check_nonempty_str(raw_rh, name="relative_humidity ambient key")
        for label, key in (("temperature_c", temp_key), ("relative_humidity", rh_key)):
            if key is None:
                continue
            if key not in specs:
                raise ValueError(f"ambient key {key!r} for {label} is not declared in lab theta specs")
            if str.__str__(specs[key]["layer"]) != "lab":
                raise ValueError(f"ambient key {key!r} for {label} must belong to layer 'lab'")
        return temp_key, rh_key

    lab_entries = {
        name: entry
        for name, entry in specs.items()
        if str.__str__(entry["layer"]) == "lab"
    }

    temp_key = next((k for k in _STANDARD_TEMP_KEYS if k in lab_entries), None)
    if temp_key is None:
        temp_candidates = [
            name
            for name, entry in lab_entries.items()
            if str.__str__(entry["unit"]) in _TEMP_UNITS
            or name.endswith(("_temp_c", "_temperature_c"))
        ]
        if len(temp_candidates) == 1:
            temp_key = temp_candidates[0]

    rh_key = next((k for k in _STANDARD_RH_KEYS if k in lab_entries), None)
    if rh_key is None:
        rh_candidates = [
            name
            for name, entry in lab_entries.items()
            if str.__str__(entry["unit"]) in _RH_UNITS
            and (name.endswith("_rh") or "humidity" in name)
        ]
        if len(rh_candidates) == 1:
            rh_key = rh_candidates[0]

    return temp_key, rh_key


def _spec_reachable_bounds(spec: Mapping[str, Any]) -> tuple[float, float]:
    """Return the exact declared reachable ``(min_val, max_val)`` support of a validated theta spec."""
    if "range" in spec:
        return float(spec["range"][0]), float(spec["range"][1])
    lows: list[float] = []
    highs: list[float] = []
    for cls_name in CLASSES:
        cs = spec["classes"][cls_name]
        if "value" in cs:
            v = float(cs["value"])
            lows.append(v)
            highs.append(v)
        else:
            lo, hi = float(cs["range"][0]), float(cs["range"][1])
            if cs.get("signed", False):
                lows.append(-hi)
                highs.append(hi)
            else:
                lows.append(lo)
                highs.append(hi)
    return min(lows), max(highs)


def _validate_ambient_config_bounds(
    record: _OwnerRecord,
    ambient_keys: tuple[str | None, str | None],
) -> None:
    """Reject publicly declared ambient specs or base overrides outside physical bounds at config time."""
    temp_key, rh_key = ambient_keys
    if rh_key is not None:
        lo_rh, hi_rh = AMBIENT_RH_BOUNDS
        spec_lo, spec_hi = _spec_reachable_bounds(record.specs[rh_key])
        if spec_lo < lo_rh or spec_hi > hi_rh:
            raise ValueError(
                f"lab relative humidity spec {rh_key!r} declared support must lie within [{lo_rh}, {hi_rh}]"
            )
        base_rh = record.theta.draws[rh_key].value
        if not (isfinite(base_rh) and lo_rh <= base_rh <= hi_rh):
            raise ValueError(
                f"lab relative humidity base value for {rh_key!r} must lie within [{lo_rh}, {hi_rh}]"
            )
    if temp_key is not None:
        lo_t, hi_t = AMBIENT_TEMPERATURE_C_BOUNDS
        spec_lo, spec_hi = _spec_reachable_bounds(record.specs[temp_key])
        if spec_lo < lo_t or spec_hi > hi_t:
            raise ValueError(
                f"lab temperature spec {temp_key!r} declared support must lie within [{lo_t}, {hi_t}]"
            )
        base_t = record.theta.draws[temp_key].value
        if not (isfinite(base_t) and lo_t <= base_t <= hi_t):
            raise ValueError(
                f"lab temperature base value for {temp_key!r} must lie within [{lo_t}, {hi_t}]"
            )


def _clamp_ambient_value(value: float | None, bounds: tuple[float, float]) -> tuple[float | None, bool]:
    if value is None:
        return None, False
    lo, hi = bounds
    clamped = min(hi, max(lo, float(value)))
    return clamped, clamped != float(value)


def _evaluate_ambient_conditions(
    record: _OwnerRecord,
    ambient_keys: tuple[str | None, str | None],
    *,
    time_s: float,
) -> Conditions | None:
    """Evaluate physically bounded broadcast ``Conditions`` from a configured ``lab`` theta owner.

    Declared illegal ambient specs and base overrides are rejected up front at configuration time;
    runtime hidden drift beyond physical bounds is clamped into ``AMBIENT_RH_BOUNDS`` /
    ``AMBIENT_TEMPERATURE_C_BOUNDS`` so hidden drift never raises a runtime exception that forks
    public acceptance, receipts, or clock advancement (S2).
    """
    temp_key, rh_key = ambient_keys
    if temp_key is None and rh_key is None:
        return None
    raw_temp = record.theta.value(temp_key, time_s) if temp_key is not None else None
    raw_rh = record.theta.value(rh_key, time_s) if rh_key is not None else None
    eff_temp, _ = _clamp_ambient_value(raw_temp, AMBIENT_TEMPERATURE_C_BOUNDS)
    eff_rh, _ = _clamp_ambient_value(raw_rh, AMBIENT_RH_BOUNDS)
    return Conditions(temperature_c=eff_temp, relative_humidity=eff_rh)


def _ambient_projection_truth(
    record: _OwnerRecord,
    ambient_keys: tuple[str | None, str | None],
    *,
    time_s: float,
) -> dict[str, Any] | None:
    """Evaluator-side view pairing bounded broadcast ambient values with clamping flags."""
    temp_key, rh_key = ambient_keys
    if temp_key is None and rh_key is None:
        return None
    raw_temp = record.theta.value(temp_key, time_s) if temp_key is not None else None
    raw_rh = record.theta.value(rh_key, time_s) if rh_key is not None else None
    eff_temp, temp_clamped = _clamp_ambient_value(raw_temp, AMBIENT_TEMPERATURE_C_BOUNDS)
    eff_rh, rh_clamped = _clamp_ambient_value(raw_rh, AMBIENT_RH_BOUNDS)
    return {
        "temperature_c": eff_temp,
        "relative_humidity": eff_rh,
        "clamped": {
            "temperature_c": temp_clamped,
            "relative_humidity": rh_clamped,
        },
    }


class WorldThetaRegistry:
    """Authoritative five-layer theta owner registry embedded inside ``LabWorld``.

    Strictly evaluator-side: never projected into ``LabWorld.inspect()``,
    ``Carrier.inspect()``, ``Device.inspect()``, ``LineageLog.notebook()``, or
    public receipts.
    """

    def __init__(self, *, seed: Any = 0) -> None:
        self._seed: Any = seed
        self._lab: _OwnerRecord | None = None
        self._lab_ambient_keys: tuple[str | None, str | None] = (None, None)
        self._instruments: dict[str, _OwnerRecord] = {}
        self._consumables: dict[str, _OwnerRecord] = {}
        self._carrier_lots: dict[str, str] = {}
        self._carrier_injected_theta: set[str] = set()
        self._fault: _OwnerRecord | None = None
        self._truth: _OwnerRecord | None = None

    @property
    def seed(self) -> Any:
        return self._seed

    @property
    def lab_theta(self) -> theta.Theta | None:
        return self._lab.theta if self._lab is not None else None

    @property
    def fault_theta(self) -> theta.Theta | None:
        return self._fault.theta if self._fault is not None else None

    @property
    def truth_theta(self) -> theta.Theta | None:
        return self._truth.theta if self._truth is not None else None

    @property
    def lab_ambient_keys(self) -> tuple[str | None, str | None]:
        return self._lab_ambient_keys

    @property
    def carrier_lots(self) -> Mapping[str, str]:
        return MappingProxyType(self._carrier_lots)

    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._instruments))

    def consumable_lot_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._consumables))

    def instrument_theta(self, device_id: str) -> theta.Theta | None:
        dev_id = _check_nonempty_str(device_id, name="device_id")
        rec = self._instruments.get(dev_id)
        return rec.theta if rec is not None else None

    def consumable_lot_theta(self, lot_id: str) -> theta.Theta | None:
        lot = _check_nonempty_str(lot_id, name="lot_id")
        rec = self._consumables.get(lot)
        return rec.theta if rec is not None else None

    def carrier_lot_id(self, carrier_id: str) -> str | None:
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        return self._carrier_lots.get(cid)

    def carrier_theta(self, carrier_id: str) -> theta.Theta | None:
        lot = self.carrier_lot_id(carrier_id)
        if lot is None:
            return None
        rec = self._consumables.get(lot)
        return rec.theta if rec is not None else None

    def lot_carriers(self, lot_id: str) -> tuple[str, ...]:
        lot = _check_nonempty_str(lot_id, name="lot_id")
        return tuple(sorted(cid for cid, bound in self._carrier_lots.items() if bound == lot))

    def ambient_conditions(self, *, time_s: float = 0.0) -> Conditions | None:
        if self._lab is None:
            return None
        return _evaluate_ambient_conditions(self._lab, self._lab_ambient_keys, time_s=time_s)

    # ------------------------------------------------------------------ configuration & registration

    def configure_lab(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        ambient_keys: tuple[str | None, str | None] | Mapping[str, str | None] | None = None,
        replace: bool = False,
        time_s: float = 0.0,
    ) -> theta.Theta:
        if self._lab is not None and not replace:
            raise ValueError("world lab theta is already configured (pass replace=True to replace)")
        record = _build_owner_record(
            self._seed,
            scope="lab",
            key="lab",
            owner_id=lab_owner_id(),
            specs=specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            allowed_layers=LAB_ALLOWED_LAYERS,
        )
        resolved_ambient = _resolve_ambient_keys(record.specs, ambient_keys)
        # Validate declared ambient spec support and base draw before committing;
        # runtime drift evaluation clamps to physical bounds without raising S2 faults.
        _validate_ambient_config_bounds(record, resolved_ambient)
        _evaluate_ambient_conditions(record, resolved_ambient, time_s=time_s)
        self._lab = record
        self._lab_ambient_keys = resolved_ambient
        return record.theta

    def configure_fault(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> theta.Theta:
        if self._fault is not None and not replace:
            raise ValueError("world fault theta is already configured (pass replace=True to replace)")
        record = _build_owner_record(
            self._seed,
            scope="fault",
            key="world",
            owner_id=fault_owner_id("world"),
            specs=specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            allowed_layers=FAULT_ALLOWED_LAYERS,
        )
        self._fault = record
        return record.theta

    def configure_truth(
        self,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> theta.Theta:
        if self._truth is not None and not replace:
            raise ValueError("world truth theta is already configured (pass replace=True to replace)")
        record = _build_owner_record(
            self._seed,
            scope="truth",
            key="truth",
            owner_id=truth_owner_id(),
            specs=specs,
            drifts=drifts,
            overrides=overrides,
            faults=None,
            allowed_layers=TRUTH_ALLOWED_LAYERS,
        )
        self._truth = record
        return record.theta

    def prepare_instrument(
        self,
        device_id: str,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
    ) -> _OwnerRecord:
        dev_id = _check_nonempty_str(device_id, name="device_id")
        if dev_id in self._instruments:
            raise ValueError(f"instrument theta for device {dev_id!r} is already registered")
        return _build_owner_record(
            self._seed,
            scope="instrument",
            key=dev_id,
            owner_id=instrument_owner_id(dev_id),
            specs=specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            allowed_layers=INSTRUMENT_ALLOWED_LAYERS,
        )

    def commit_instrument(self, record: _OwnerRecord) -> theta.Theta:
        if record.key in self._instruments:
            raise ValueError(f"instrument theta for device {record.key!r} is already registered")
        self._instruments[record.key] = record
        return record.theta

    def unregister_instrument(self, device_id: str) -> None:
        dev_id = _check_nonempty_str(device_id, name="device_id")
        self._instruments.pop(dev_id, None)

    def register_catalog_instrument(
        self,
        device_id: str,
        *,
        categories: Iterable[str] | None = None,
        names: Iterable[str] | None = None,
        include_faults: bool = False,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
    ) -> theta.Theta:
        """Opt-in convenience registration of cross-instrument catalog specs for one device."""
        from labdojo.simulator.world_theta_catalog import select_catalog_specs

        layers = INSTRUMENT_ALLOWED_LAYERS if include_faults else ("instrument",)
        selected = select_catalog_specs(categories=categories, layers=layers, names=names)
        if not selected:
            raise ValueError("catalog selection produced no instrument theta specs")
        record = self.prepare_instrument(device_id, selected, overrides=overrides, faults=faults)
        return self.commit_instrument(record)

    def register_catalog_consumable_lot(
        self,
        lot_id: str,
        *,
        categories: Iterable[str] | None = None,
        names: Iterable[str] | None = None,
        include_faults: bool = False,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        exist_ok: bool = False,
    ) -> theta.Theta:
        """Opt-in convenience registration of cross-instrument catalog specs for a consumable lot."""
        from labdojo.simulator.world_theta_catalog import select_catalog_specs

        layers = CONSUMABLE_ALLOWED_LAYERS if include_faults else ("consumable",)
        selected = select_catalog_specs(categories=categories, layers=layers, names=names)
        if not selected:
            raise ValueError("catalog selection produced no consumable theta specs")
        return self.register_consumable_lot(
            lot_id,
            selected,
            overrides=overrides,
            faults=faults,
            exist_ok=exist_ok,
        )

    def register_catalog_specs(
        self,
        scope: str,
        *,
        owner_id: str | None = None,
        categories: Iterable[str] | None = None,
        names: Iterable[str] | None = None,
        include_faults: bool = False,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        replace: bool = False,
        exist_ok: bool = False,
        time_s: float = 0.0,
    ) -> theta.Theta:
        """Opt-in convenience registration from ``world_theta_catalog`` for any of the five scopes."""
        from labdojo.simulator.world_theta_catalog import select_catalog_specs

        if scope == "lab":
            if owner_id is not None:
                raise ValueError("lab scope does not accept an owner_id argument")
            layers = LAB_ALLOWED_LAYERS if include_faults else ("lab",)
            selected = select_catalog_specs(categories=categories, layers=layers, names=names)
            if not selected:
                raise ValueError("catalog selection produced no lab theta specs")
            return self.configure_lab(
                selected,
                overrides=overrides,
                faults=faults,
                replace=replace,
                time_s=time_s,
            )

        if scope == "instrument":
            dev_id = _check_nonempty_str(owner_id, name="owner_id (device_id)")
            return self.register_catalog_instrument(
                dev_id,
                categories=categories,
                names=names,
                include_faults=include_faults,
                overrides=overrides,
                faults=faults,
            )

        if scope == "consumable":
            lot = _check_nonempty_str(owner_id, name="owner_id (lot_id)")
            return self.register_catalog_consumable_lot(
                lot,
                categories=categories,
                names=names,
                include_faults=include_faults,
                overrides=overrides,
                faults=faults,
                exist_ok=exist_ok,
            )

        if scope == "fault":
            if owner_id is not None:
                raise ValueError("fault scope does not accept an owner_id argument")
            selected = select_catalog_specs(categories=categories, layers=("fault",), names=names)
            if not selected:
                raise ValueError("catalog selection produced no fault theta specs")
            return self.configure_fault(
                selected,
                overrides=overrides,
                faults=faults,
                replace=replace,
            )

        if scope == "truth":
            if owner_id is not None:
                raise ValueError("truth scope does not accept an owner_id argument")
            if faults:
                raise ValueError("truth scope does not accept faults overrides")
            selected = select_catalog_specs(categories=categories, layers=("truth",), names=names)
            if not selected:
                raise ValueError("catalog selection produced no truth theta specs")
            return self.configure_truth(
                selected,
                overrides=overrides,
                replace=replace,
            )

        raise ValueError(f"unknown theta scope {scope!r}; expected one of {LAYERS}")

    def register_consumable_lot(
        self,
        lot_id: str,
        specs: Mapping[str, Mapping[str, Any]] | Any,
        *,
        drifts: Mapping[str, tuple[str, str]] | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        exist_ok: bool = False,
    ) -> theta.Theta:
        lot = _check_nonempty_str(lot_id, name="lot_id")
        candidate = _build_owner_record(
            self._seed,
            scope="consumable",
            key=lot,
            owner_id=consumable_owner_id(lot),
            specs=specs,
            drifts=drifts,
            overrides=overrides,
            faults=faults,
            allowed_layers=CONSUMABLE_ALLOWED_LAYERS,
        )
        existing = self._consumables.get(lot)
        if existing is not None:
            if not exist_ok:
                raise ValueError(f"consumable lot {lot!r} is already registered")
            if not existing.same_definition(candidate):
                raise ValueError(f"consumable lot {lot!r} is already registered with conflicting specs or overrides")
            return existing.theta
        self._consumables[lot] = candidate
        return candidate.theta

    def prepare_carrier_lot_binding(
        self,
        carrier_id: str,
        carrier_hidden_meta: Mapping[str, Any],
        *,
        lot_id: str | None = None,
        consumable_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        consumable_drifts: Mapping[str, tuple[str, str]] | None = None,
        consumable_overrides: Mapping[str, Any] | None = None,
        consumable_faults: Mapping[str, Any] | None = None,
    ) -> _PreparedCarrierLot | None:
        """Pure pre-check and sampling for binding a carrier to a consumable lot without mutating state."""
        cid = _check_nonempty_str(carrier_id, name="carrier_id")
        has_extra = any(
            x is not None
            for x in (consumable_specs, consumable_drifts, consumable_overrides, consumable_faults)
        )
        if lot_id is None:
            if has_extra:
                raise ValueError("consumable_specs/drifts/overrides/faults require a non-empty lot_id")
            return None

        lot = _check_nonempty_str(lot_id, name="lot_id")
        existing = self._consumables.get(lot)
        if existing is not None:
            if consumable_specs is None:
                if consumable_drifts is not None or consumable_overrides is not None or consumable_faults is not None:
                    raise ValueError(
                        f"consumable lot {lot!r} is already registered; pass matching consumable_specs or omit overrides"
                    )
                record = existing
            else:
                candidate = _build_owner_record(
                    self._seed,
                    scope="consumable",
                    key=lot,
                    owner_id=consumable_owner_id(lot),
                    specs=consumable_specs,
                    drifts=consumable_drifts,
                    overrides=consumable_overrides,
                    faults=consumable_faults,
                    allowed_layers=CONSUMABLE_ALLOWED_LAYERS,
                )
                if not existing.same_definition(candidate):
                    raise ValueError(
                        f"consumable lot {lot!r} is already registered with conflicting specs or overrides"
                    )
                record = existing
            is_new_lot = False
        else:
            if consumable_specs is None:
                raise ValueError(
                    f"consumable lot {lot!r} is not registered; register the lot first or pass consumable_specs"
                )
            record = _build_owner_record(
                self._seed,
                scope="consumable",
                key=lot,
                owner_id=consumable_owner_id(lot),
                specs=consumable_specs,
                drifts=consumable_drifts,
                overrides=consumable_overrides,
                faults=consumable_faults,
                allowed_layers=CONSUMABLE_ALLOWED_LAYERS,
            )
            is_new_lot = True

        if "theta" in carrier_hidden_meta and carrier_hidden_meta["theta"] != record.theta.as_truth():
            raise ValueError(
                f"carrier {cid!r} already carries conflicting hidden_meta['theta'] for lot {lot!r}"
            )
        return _PreparedCarrierLot(
            carrier_id=cid,
            lot_id=lot,
            lot_record=record,
            is_new_lot=is_new_lot,
        )

    def commit_carrier_lot_binding(self, carrier: Any, prepared: _PreparedCarrierLot | None) -> None:
        if prepared is None:
            return
        if prepared.lot_id not in self._consumables:
            self._consumables[prepared.lot_id] = prepared.lot_record
        self._carrier_lots[prepared.carrier_id] = prepared.lot_id
        if "theta" not in carrier._hidden_meta:
            self._carrier_injected_theta.add(prepared.carrier_id)
        carrier._hidden_meta["theta"] = prepared.lot_record.theta.as_truth()

    def unbind_carrier(self, carrier: Any) -> None:
        cid = carrier.id
        self._carrier_lots.pop(cid, None)
        if cid in self._carrier_injected_theta:
            self._carrier_injected_theta.discard(cid)
            carrier._hidden_meta.pop("theta", None)

    def set_overrides(
        self,
        scope: str,
        *,
        owner_id: str | None = None,
        overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        carriers: Mapping[str, Any] | None = None,
        time_s: float = 0.0,
    ) -> theta.Theta:
        """Replace explicit overrides on an already registered owner after strict validation."""
        if scope == "lab":
            if owner_id is not None:
                raise ValueError("lab scope does not accept an owner_id argument")
            if self._lab is None:
                raise ValueError("world lab theta is not configured")
            updated = _build_owner_record(
                self._seed,
                scope="lab",
                key="lab",
                owner_id=self._lab.owner_id,
                specs=self._lab.specs,
                drifts=self._lab.drifts,
                overrides=overrides,
                faults=faults,
                allowed_layers=LAB_ALLOWED_LAYERS,
            )
            _validate_ambient_config_bounds(updated, self._lab_ambient_keys)
            _evaluate_ambient_conditions(updated, self._lab_ambient_keys, time_s=time_s)
            self._lab = updated
            return updated.theta

        if scope == "fault":
            if owner_id is not None:
                raise ValueError("fault scope does not accept an owner_id argument")
            if self._fault is None:
                raise ValueError("world fault theta is not configured")
            updated = _build_owner_record(
                self._seed,
                scope="fault",
                key="world",
                owner_id=self._fault.owner_id,
                specs=self._fault.specs,
                drifts=self._fault.drifts,
                overrides=overrides,
                faults=faults,
                allowed_layers=FAULT_ALLOWED_LAYERS,
            )
            self._fault = updated
            return updated.theta

        if scope == "truth":
            if owner_id is not None:
                raise ValueError("truth scope does not accept an owner_id argument")
            if self._truth is None:
                raise ValueError("world truth theta is not configured")
            if faults:
                raise ValueError("truth scope does not accept faults overrides")
            updated = _build_owner_record(
                self._seed,
                scope="truth",
                key="truth",
                owner_id=self._truth.owner_id,
                specs=self._truth.specs,
                drifts=self._truth.drifts,
                overrides=overrides,
                faults=None,
                allowed_layers=TRUTH_ALLOWED_LAYERS,
            )
            self._truth = updated
            return updated.theta

        if scope == "instrument":
            dev_id = _check_nonempty_str(owner_id, name="owner_id (device_id)")
            existing = self._instruments.get(dev_id)
            if existing is None:
                raise ValueError(f"instrument theta is not registered for device {dev_id!r}")
            updated = _build_owner_record(
                self._seed,
                scope="instrument",
                key=dev_id,
                owner_id=existing.owner_id,
                specs=existing.specs,
                drifts=existing.drifts,
                overrides=overrides,
                faults=faults,
                allowed_layers=INSTRUMENT_ALLOWED_LAYERS,
            )
            self._instruments[dev_id] = updated
            return updated.theta

        if scope == "consumable":
            lot = _check_nonempty_str(owner_id, name="owner_id (lot_id)")
            existing = self._consumables.get(lot)
            if existing is None:
                raise ValueError(f"consumable lot {lot!r} is not registered")
            updated = _build_owner_record(
                self._seed,
                scope="consumable",
                key=lot,
                owner_id=existing.owner_id,
                specs=existing.specs,
                drifts=existing.drifts,
                overrides=overrides,
                faults=faults,
                allowed_layers=CONSUMABLE_ALLOWED_LAYERS,
            )
            self._consumables[lot] = updated
            if carriers is not None:
                lot_truth = updated.theta.as_truth()
                for cid, bound_lot in self._carrier_lots.items():
                    if bound_lot == lot and cid in carriers:
                        carriers[cid]._hidden_meta["theta"] = deepcopy(lot_truth)
            return updated.theta

        raise ValueError(f"unknown theta scope {scope!r}; expected one of {LAYERS}")

    # ------------------------------------------------------------------ evaluation helpers

    def _resolve_owner_record(self, scope: str, owner_id: str | None = None) -> _OwnerRecord:
        if scope == "lab":
            if self._lab is None:
                raise KeyError("world lab theta is not configured")
            return self._lab
        if scope == "fault":
            if owner_id is None:
                if self._fault is None:
                    raise KeyError("world fault theta is not configured")
                return self._fault
            key = _check_nonempty_str(owner_id, name="owner_id")
            if key in self._instruments:
                return self._instruments[key]
            if key in self._consumables:
                return self._consumables[key]
            raise KeyError(f"no theta owner found for fault scope owner_id={key!r}")
        if scope == "truth":
            if self._truth is None:
                raise KeyError("world truth theta is not configured")
            return self._truth
        if scope == "instrument":
            dev_id = _check_nonempty_str(owner_id, name="owner_id (device_id)")
            if dev_id not in self._instruments:
                raise KeyError(f"instrument theta is not registered for device {dev_id!r}")
            return self._instruments[dev_id]
        if scope == "consumable":
            key = _check_nonempty_str(owner_id, name="owner_id (lot_id or carrier_id)")
            if key in self._consumables:
                return self._consumables[key]
            lot = self._carrier_lots.get(key)
            if lot is not None and lot in self._consumables:
                return self._consumables[lot]
            raise KeyError(f"consumable theta is not registered for {key!r}")
        raise ValueError(f"unknown theta scope {scope!r}; expected one of {LAYERS}")

    def value(
        self,
        scope: str,
        name: str,
        *,
        owner_id: str | None = None,
        time_s: float = 0.0,
    ) -> float:
        rec = self._resolve_owner_record(scope, owner_id=owner_id)
        param = _check_nonempty_str(name, name="parameter name")
        return rec.theta.value(param, time_s)

    def cls(
        self,
        scope: str,
        name: str,
        *,
        owner_id: str | None = None,
    ) -> str | None:
        rec = self._resolve_owner_record(scope, owner_id=owner_id)
        param = _check_nonempty_str(name, name="parameter name")
        return rec.theta.cls(param)

    # ------------------------------------------------------------------ snapshot, restore, truth & invariants

    def snapshot(self) -> dict[str, Any]:
        """Capture an exact rollback snapshot of all five theta layers and carrier bindings."""
        return {
            "lab": self._lab,
            "lab_ambient_keys": self._lab_ambient_keys,
            "instruments": dict(self._instruments),
            "consumables": dict(self._consumables),
            "carrier_lots": dict(self._carrier_lots),
            "carrier_injected_theta": set(self._carrier_injected_theta),
            "fault": self._fault,
            "truth": self._truth,
        }

    def restore(self, snap: Mapping[str, Any]) -> None:
        """Restore exact theta ownership state captured by ``snapshot()``."""
        self._lab = snap["lab"]
        self._lab_ambient_keys = snap["lab_ambient_keys"]
        self._instruments.clear()
        self._instruments.update(snap["instruments"])
        self._consumables.clear()
        self._consumables.update(snap["consumables"])
        self._carrier_lots.clear()
        self._carrier_lots.update(snap["carrier_lots"])
        self._carrier_injected_theta.clear()
        self._carrier_injected_theta.update(snap["carrier_injected_theta"])
        self._fault = snap["fault"]
        self._truth = snap["truth"]

    def truth(self, *, time_s: float = 0.0) -> dict[str, Any]:
        """Build a fresh, JSON-plain evaluator-only five-layer truth projection."""
        seed_val: int | None = (
            int(self._seed)
            if (isinstance(self._seed, int) and not isinstance(self._seed, bool))
            else None
        )

        lab_view: dict[str, Any] | None = None
        if self._lab is not None:
            lab_view = self._lab.as_truth(time_s=time_s)
            lab_view["ambient_keys"] = {
                "temperature_c": self._lab_ambient_keys[0],
                "relative_humidity": self._lab_ambient_keys[1],
            }
            lab_view["ambient_conditions"] = _ambient_projection_truth(
                self._lab,
                self._lab_ambient_keys,
                time_s=time_s,
            )

        instruments_view: dict[str, Any] = {
            dev_id: self._instruments[dev_id].as_truth(time_s=time_s)
            for dev_id in sorted(self._instruments)
        }

        consumables_view: dict[str, Any] = {}
        for lot_id in sorted(self._consumables):
            lot_view = self._consumables[lot_id].as_truth(time_s=time_s)
            lot_view["carriers"] = list(self.lot_carriers(lot_id))
            consumables_view[lot_id] = lot_view

        faults_by_owner: dict[str, dict[str, Any]] = {}
        all_records: list[_OwnerRecord] = []
        if self._lab is not None:
            all_records.append(self._lab)
        if self._fault is not None:
            all_records.append(self._fault)
        for dev_id in sorted(self._instruments):
            all_records.append(self._instruments[dev_id])
        for lot_id in sorted(self._consumables):
            all_records.append(self._consumables[lot_id])
        for rec in all_records:
            fault_draws = {
                name: {
                    "value": rec.theta.value(name, time_s),
                    "class": rec.theta.cls(name),
                }
                for name, draw in sorted(rec.theta.draws.items())
                if draw.layer == "fault"
            }
            if fault_draws:
                faults_by_owner[rec.owner_id] = fault_draws

        fault_world_view = self._fault.as_truth(time_s=time_s) if self._fault is not None else None
        truth_view = self._truth.as_truth(time_s=time_s) if self._truth is not None else None

        return {
            "seed": seed_val,
            "time_s": float(time_s),
            "lab": lab_view,
            "instruments": instruments_view,
            "consumables": consumables_view,
            "carrier_lots": {cid: self._carrier_lots[cid] for cid in sorted(self._carrier_lots)},
            "faults": {
                "world": fault_world_view,
                "by_owner": faults_by_owner,
            },
            "truth": truth_view,
        }

    def check_invariants(
        self,
        *,
        carriers: Mapping[str, Any] | None = None,
        device_ids: Iterable[str] | None = None,
    ) -> None:
        """Verify internal consistency across all five layers, carrier lot bindings, and device bindings."""
        if self._lab is not None:
            assert self._lab.owner_id == lab_owner_id()
            assert self._lab.theta.owner_id == lab_owner_id()
        if self._fault is not None:
            assert self._fault.owner_id == fault_owner_id("world")
            assert self._fault.theta.owner_id == fault_owner_id("world")
        if self._truth is not None:
            assert self._truth.owner_id == truth_owner_id()
            assert self._truth.theta.owner_id == truth_owner_id()

        for dev_id, rec in self._instruments.items():
            assert rec.key == dev_id
            assert rec.owner_id == instrument_owner_id(dev_id)
            assert rec.theta.owner_id == rec.owner_id
        if device_ids is not None:
            dev_set = set(device_ids)
            for dev_id in self._instruments:
                assert dev_id in dev_set, f"orphaned instrument theta binding for unregistered device {dev_id!r}"

        for lot_id, rec in self._consumables.items():
            assert rec.key == lot_id
            assert rec.owner_id == consumable_owner_id(lot_id)
            assert rec.theta.owner_id == rec.owner_id

        assert self._carrier_injected_theta <= set(self._carrier_lots), (
            "carrier_injected_theta diverged from active carrier_lots"
        )
        for cid, lot_id in self._carrier_lots.items():
            assert lot_id in self._consumables, (
                f"carrier {cid!r} references missing consumable lot {lot_id!r}"
            )
            if carriers is not None:
                assert cid in carriers, f"orphaned lot binding for unregistered carrier {cid!r}"
                expected_truth = self._consumables[lot_id].theta.as_truth()
                assert carriers[cid]._hidden_meta.get("theta") == expected_truth, (
                    f"carrier {cid!r} hidden_meta['theta'] diverged from consumable lot {lot_id!r}"
                )


ThetaOwnershipManager = WorldThetaRegistry


__all__ = [
    "AMBIENT_RH_BOUNDS",
    "AMBIENT_TEMPERATURE_C_BOUNDS",
    "CLASSES",
    "CONSUMABLE_ALLOWED_LAYERS",
    "FAULT_ALLOWED_LAYERS",
    "INSTRUMENT_ALLOWED_LAYERS",
    "LAB_ALLOWED_LAYERS",
    "LAYERS",
    "TRUTH_ALLOWED_LAYERS",
    "ThetaOwnershipManager",
    "WorldThetaRegistry",
    "consumable_owner_id",
    "extract_theta_specs",
    "fault_owner_id",
    "filter_theta_specs",
    "instrument_owner_id",
    "lab_owner_id",
    "truth_owner_id",
]
