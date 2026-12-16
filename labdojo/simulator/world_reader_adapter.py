"""Phase 2 unified-world adapter for the inert microplate absorbance/fluorescence reader.

Wraps ``AbsorbanceReader`` without mutating ``absorbance_reader.py``, legacy ``Workcell``,
or ``LabWorld`` core semantics so ``LabWorld`` retains exclusive ownership of carriers,
slots, and the shared clock:

1. Declares public slot ``(device_id, "tray")`` (default ``("reader", "tray")``) with
   ``SlotCapability`` accepting ``microplate_96``, ``require_access_open=True``
   (``access_field="tray_open"``), and ``allow_while_running=False``.
2. Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``, ``EventDrivenDevice``,
   and ``LifecycleControl`` on top of ``station_protocol``.
3. Follows the exact live ``Plate`` object identity owned by the seated ``Carrier`` in
   ``LabWorld`` (zero cloning or replacement of the tracked ``Plate``).
4. Admits and settles read jobs through ``LabWorld.admit_device_job`` and public
   deadlines:
   - Acceptance receipts never emit measurements prematurely.
   - Failed (``fault_on_read``) or cancelled/stopped jobs never emit partial readings.
   - Whole-segment and segmented advancement produce identical readings, timestamps,
     carrier state, and receipts for both untimed and timed (option-bearing) reads.
5. Public pre-checks inspect only observable device state, tray interlock, slot
   occupancy, declared plate optical metadata, and command parameter syntax/ranges
   (never peeking hidden well volumes, dye amounts, seals, or hidden optics).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from math import isfinite, isnan
import tomllib
from types import MappingProxyType
from typing import Any, Literal

from labdojo.paths import ROOT
from labdojo.simulator.absorbance_reader import AbsorbanceReader, Plate, WELL_ID
from labdojo.simulator.labware import _grid_well_names
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    _check_nonempty_str,
    _copy_hidden_mapping,
    _copy_plain_public_value,
    extract_theta_specs,
)
from labdojo.simulator.sample_clock import Conditions, _Tracked
from labdojo.simulator.station_protocol import (
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.unified_lab_clock import (
    MissingExposureHistoryError,
    UnifiedLabClock,
    _PlateHookState,
)
from labdojo.simulator.world_deadlines import (
    DeadlineError,
    DeadlineJob,
    SettlementOutcome,
    seconds_to_us,
    us_to_seconds,
)
from labdojo.simulator.world_slots import OCCUPIED, SlotError, SlotKey


READER_SLOT_ID: str = "tray"
READER_ASSET_ID: str = "absorbance_reader"
READER_OPTIN_384_FORMAT: str = "microplate_384"
_READER_96_WELL_POOL: tuple[str, ...] = _grid_well_names(8, 12)
_READER_384_WELL_SET: frozenset[str] = frozenset(_grid_well_names(16, 24))
READER_GAIN_THETA_KEY: str = "instrument.reader_absorbance_gain_deviation"
READER_GAIN_DEVIATION_BOUNDS: tuple[float, float] = (-0.08, 0.08)
READER_GAIN_BOUNDS: tuple[float, float] = (
    1.0 + READER_GAIN_DEVIATION_BOUNDS[0],
    1.0 + READER_GAIN_DEVIATION_BOUNDS[1],
)
_DEADLINE_TOL_S: float = 1e-6
_HISTORY_COVERAGE_TOL_S: float = 1e-9

THETA_SPECS: dict[str, dict[str, Any]] = {
    "instrument.reader_absorbance_gain_deviation": {
        "layer": "instrument",
        "unit": "1",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (-0.01, 0.01)},
            "active": {"p": 0.50, "range": (0.04, 0.08), "signed": True},
        },
        "source": (
            "Relative multiplicative absorbance gain deviation (effective_gain = 1 + deviation) "
            "feeding AbsorbanceReader._measure without altering the Beer-Lambert equation. "
            "BMG LABTECH CLARIOstar Plus uses a UV/Vis spectrometer (0 to 4 OD, 0.001 OD resolution, "
            "accuracy < 1% at 2 OD, precision < 0.5% at 1 OD and < 0.8% at 2 OD, linearity <= 0.8% "
            "at 2.0 OD; verified with NIST-traceable BMG Evaluation Plate) and has no PMT absorbance "
            "gain knob. This tri-state mixture is a simulation assumption: null is nominal 1.0; "
            "near_zero (-0.01 to 0.01) stays within the vendor < 1% photometric accuracy spec; "
            "active (+-0.04 to +-0.08, effective_gain in [0.92, 0.96] or [1.04, 1.08]) aligns with "
            "repository task assumptions (concentration.reader_gain [0.96, 1.04], "
            "inference.reader_gain [0.92, 1.08]) and remains uncalibrated against multi-unit "
            "CLARIOstar longitudinal drift measurements."
        ),
        "clue": (
            "absorbance readings of known-concentration inert dye standards against a matched "
            "water blank (observed-to-nominal Beer-Lambert slope ratio)"
        ),
        "affects": (
            "CLARIOstar 世界适配器显式启用 theta 采样时的吸光度乘性增益（effective_gain = 1 + deviation），"
            "不改变未启用默认路径、显式定值增益与荧光读数"
        ),
    },
}


def load_reader_asset(asset_id: str = READER_ASSET_ID) -> dict[str, Any]:
    """Load an immutable copy of the reader asset definition from ``instrument_assets.toml``."""
    key = _check_nonempty_str(asset_id, name="asset_id")
    with (ROOT / "instrument_assets.toml").open("rb") as fh:
        catalog = tomllib.load(fh)
    instruments = catalog.get("instruments", {})
    if key not in instruments:
        raise ValueError(f"Unknown instrument asset {key!r}")
    asset = deepcopy(instruments[key])
    if "read_absorbance" not in asset.get("capabilities", ()):
        raise ValueError(f"Asset {key!r} does not declare read_absorbance capability")
    return asset


def _spec_reachable_bounds(spec: Mapping[str, Any]) -> tuple[float, float]:
    """Return the declared reachable ``(min_val, max_val)`` support of a validated theta spec."""
    if "range" in spec:
        return float(spec["range"][0]), float(spec["range"][1])
    lows: list[float] = []
    highs: list[float] = []
    for cls_name in ("null", "near_zero", "active"):
        cs = spec["classes"][cls_name]
        if "value" in cs:
            val = float(cs["value"])
            lows.append(val)
            highs.append(val)
        else:
            lo, hi = float(cs["range"][0]), float(cs["range"][1])
            if cs.get("signed", False):
                lows.append(-hi)
                highs.append(hi)
            else:
                lows.append(lo)
                highs.append(hi)
    return min(lows), max(highs)


def _validate_reader_gain_theta_config(
    specs: Mapping[str, Mapping[str, Any]] | Any | None,
    *,
    drifts: Mapping[str, tuple[str, str]] | None = None,
) -> None:
    """Validate declared static support for ``READER_GAIN_THETA_KEY`` before registration commits."""
    if specs is None:
        return
    norm_specs, _ = extract_theta_specs(specs, drifts=drifts)
    gain_spec = norm_specs.get(READER_GAIN_THETA_KEY)
    if gain_spec is None:
        return
    spec_lo, spec_hi = _spec_reachable_bounds(gain_spec)
    min_dev, max_dev = READER_GAIN_DEVIATION_BOUNDS
    if spec_lo < min_dev - 1e-12 or spec_hi > max_dev + 1e-12:
        raise ValueError(
            f"{READER_GAIN_THETA_KEY!r} declared static support [{spec_lo}, {spec_hi}] "
            f"must lie within [{min_dev}, {max_dev}] "
            f"(effective gain in [{READER_GAIN_BOUNDS[0]}, {READER_GAIN_BOUNDS[1]}])"
        )


def _clamp_effective_gain(raw_deviation: float) -> tuple[float, float, bool]:
    """Map raw deviation to a finite positive gain clamped into ``READER_GAIN_BOUNDS``."""
    lo_gain, hi_gain = READER_GAIN_BOUNDS
    dev = float(raw_deviation)
    if isnan(dev):
        return 1.0, float("nan"), True
    raw_gain = 1.0 + dev
    if raw_gain < lo_gain:
        return lo_gain, raw_gain, True
    if raw_gain > hi_gain:
        return hi_gain, raw_gain, True
    return raw_gain, raw_gain, False


def _extract_carrier_id(carrier: Any) -> str:
    if isinstance(carrier, CarrierDescriptor):
        return carrier.carrier_id
    if isinstance(carrier, str):
        return _check_nonempty_str(carrier, name="carrier_id")
    cid = getattr(carrier, "id", None)
    if isinstance(cid, str) and cid and cid == cid.strip():
        return cid
    raise TypeError(f"expected CarrierDescriptor, Carrier, or carrier_id string, got {type(carrier).__name__}")


def _extract_carrier_format(carrier: Any) -> str | None:
    if isinstance(carrier, CarrierDescriptor):
        return carrier.format
    fmt = getattr(carrier, "format", None)
    return fmt if isinstance(fmt, str) else None


def _clone_single_plate_clock(
    live_clock: UnifiedLabClock,
    live_plate: Plate,
) -> tuple[UnifiedLabClock, Plate]:
    """Create an isolated scratch ``UnifiedLabClock`` + copied ``Plate`` for timed-read midpoint replay.

    Captures the plate's wells, seal, clock timestamp, and evaluated initial ``Conditions`` at
    admission time without mutating either the live ``UnifiedLabClock`` or the live ``Plate``.
    """
    live_tracked = live_clock._plates.get(live_plate.id)
    if live_tracked is None or live_tracked.plate is not live_plate:
        raise ValueError(f"Plate {live_plate.id!r} is not tracked by world.clock")
    initial_conditions = live_tracked.conditions()
    if not isinstance(initial_conditions, Conditions):
        raise TypeError("A tracked plate's conditions() must return sample_clock.Conditions")

    scratch_plate = replace(live_plate, wells=dict(live_plate.wells))
    scratch_clock = UnifiedLabClock(
        seed=live_clock.seed,
        model=live_clock.model,
        steps=dict(live_clock.steps),
        seal_factors=deepcopy(live_clock.seal_factors),
        temperature_tau_s=live_clock.temperature_tau_s if live_clock.model == 2 else None,
        content_history=live_clock.content_history,
        inert_bead_resuspension=live_clock.inert_bead_resuspension,
        inert_bead_rcf=live_clock.inert_bead_rcf,
    )
    scratch_clock.time_s = float(live_clock.time_s)
    scratch_clock._scatter = dict(live_clock._scatter)
    scratch_clock._hooks = dict(live_clock._hooks)

    scratch_tracked = _Tracked(
        scratch_plate,
        lambda _cond=initial_conditions: _cond,
        live_tracked.since,
        scratch_clock.steps,
        scratch_clock.content_history,
    )
    scratch_tracked.since = float(live_tracked.since)
    scratch_tracked.history = [list(piece) for piece in live_tracked.history]
    scratch_tracked.done = dict(live_tracked.done)
    scratch_tracked.evaporated = dict(live_tracked.evaporated)
    scratch_tracked.band = dict(live_tracked.band)
    scratch_tracked.splash = {kind: dict(values) for kind, values in live_tracked.splash.items()}
    scratch_tracked.exposure = dict(live_tracked.exposure)
    scratch_tracked.entered = dict(live_tracked.entered)
    scratch_tracked.entry_s = dict(live_tracked.entry_s)
    scratch_tracked.seen = dict(live_tracked.seen)
    scratch_tracked.pending = {}
    scratch_tracked.band_limits = deepcopy(live_tracked.band_limits)
    scratch_tracked.band_merge = live_tracked.band_merge
    scratch_clock._plates[scratch_plate.id] = scratch_tracked

    live_hs = live_clock._hook_states.get(live_plate.id)
    if live_hs is not None:
        scratch_clock._hook_states[scratch_plate.id] = _PlateHookState(
            done=dict(live_hs.done),
            started_s=dict(live_hs.started_s),
            ledger=deepcopy(live_hs.ledger),
            pending_ledger={},
        )
    else:
        scratch_clock._hook_states[scratch_plate.id] = _PlateHookState()
    return scratch_clock, scratch_plate


def _validate_contiguous_pieces(
    pieces: Sequence[tuple[float, float, Conditions, str]],
    *,
    plate_id: str,
    start_s: float,
    end_s: float,
) -> tuple[tuple[float, float, Conditions, str], ...]:
    """Verify that ``pieces`` completely and contiguously cover ``[start_s, end_s]``."""
    if end_s <= start_s + _HISTORY_COVERAGE_TOL_S:
        return ()
    clipped: list[tuple[float, float, Conditions, str]] = []
    for raw_start, raw_end, cond, seal in pieces:
        seg_start = float(raw_start)
        seg_end = float(raw_end)
        if seg_end <= start_s:
            continue
        if seg_start >= end_s:
            break
        lo = max(seg_start, start_s)
        hi = min(seg_end, end_s)
        if hi <= lo:
            continue
        clipped.append((lo, hi, cond, str(seal)))
    if not clipped or clipped[0][0] > start_s + _HISTORY_COVERAGE_TOL_S:
        missing_hi = clipped[0][0] if clipped else end_s
        raise MissingExposureHistoryError(
            f"Plate {plate_id!r} replay missing exposure history over [{start_s:.6f}, {missing_hi:.6f}] s"
        )
    for prev, nxt in zip(clipped, clipped[1:]):
        if nxt[0] > prev[1] + _HISTORY_COVERAGE_TOL_S:
            raise MissingExposureHistoryError(
                f"Plate {plate_id!r} replay has uncovered gap [{prev[1]:.6f}, {nxt[0]:.6f}] s"
            )
    if clipped[-1][1] < end_s - _HISTORY_COVERAGE_TOL_S:
        raise MissingExposureHistoryError(
            f"Plate {plate_id!r} replay missing exposure history over [{clipped[-1][1]:.6f}, {end_s:.6f}] s"
        )
    return tuple(clipped)


class _PiecewiseReplayClockProxy:
    """Replays verified contiguous ``(start, end, conditions, seal)`` pieces on an isolated scratch clock."""

    def __init__(
        self,
        scratch_clock: UnifiedLabClock,
        scratch_plate: Plate,
        pieces: Sequence[tuple[float, float, Conditions, str]],
        *,
        start_s: float,
        end_s: float,
    ) -> None:
        self._clock = scratch_clock
        self._plate = scratch_plate
        self._tracked = scratch_clock._plates[scratch_plate.id]
        self._start_s = float(start_s)
        self._end_s = float(end_s)
        self._pieces = _validate_contiguous_pieces(
            pieces,
            plate_id=scratch_plate.id,
            start_s=self._start_s,
            end_s=self._end_s,
        )

    @property
    def time_s(self) -> float:
        return self._clock.time_s

    @property
    def content_history(self) -> str:
        return self._clock.content_history

    def tracked(self) -> tuple[str, ...]:
        return self._clock.tracked()

    def view(self, plate: Plate) -> dict[str, Any]:
        target = self._plate if plate.id == self._plate.id else plate
        return self._clock.view(target)

    def advance_to(self, time_s: float) -> None:
        target = float(time_s)
        if target <= self._clock.time_s:
            return
        if target > self._end_s + _HISTORY_COVERAGE_TOL_S:
            raise MissingExposureHistoryError(
                f"Plate {self._plate.id!r} replay target {target:.6f} s exceeds retained window end {self._end_s:.6f} s"
            )
        clamped_target = min(target, self._end_s)
        for start, end, cond, seal in self._pieces:
            now = self._clock.time_s
            if now >= clamped_target - 1e-12:
                break
            if end <= now + 1e-12:
                continue
            if start > now + _HISTORY_COVERAGE_TOL_S:
                raise MissingExposureHistoryError(
                    f"Plate {self._plate.id!r} replay encountered uncovered gap [{now:.6f}, {start:.6f}] s"
                )
            if start >= clamped_target:
                break
            step_end = min(end, clamped_target)
            if step_end > now:
                self._tracked.conditions = lambda _c=cond: _c
                if self._plate.seal != seal:
                    object.__setattr__(self._plate, "seal", seal)
                self._clock.advance_to(step_end)
        if self._clock.time_s + _HISTORY_COVERAGE_TOL_S < clamped_target:
            raise MissingExposureHistoryError(
                f"Plate {self._plate.id!r} replay ended at {self._clock.time_s:.6f} s before target {clamped_target:.6f} s"
            )


@dataclass
class _ActiveReadContext:
    world_job_id: str
    inner_job_id: str
    plate_id: str
    mode: Literal["absorbance", "fluorescence"]
    started_us: int
    started_s: float
    deadline_us: int
    deadline_s: float
    request_fields: dict[str, Any]
    timed_replay: tuple[UnifiedLabClock, Plate] | None = None
    history_pin_token: str | None = None
    settled_inner_job: dict[str, Any] | None = None
    extended_384_wells: tuple[str, ...] | None = None


class WorldAbsorbanceReaderAdapter:
    """Unified ``LabWorld`` adapter wrapping ``AbsorbanceReader`` for inert microplate reads.

    The adapter never owns top-level carriers or advances ``LabWorld.clock`` on its own.
    Carriers enter and leave ``(device_id, "tray")`` through ``LabWorld.register_carrier``,
    ``LabWorld.move_carrier``, or ``LabWorld.unregister_carrier``, and read jobs complete or
    fail through ``LabWorld``'s ``EventDrivenDevice`` deadline scheduler.
    """

    def __init__(
        self,
        device_id: str = "reader",
        *,
        world: LabWorld | None = None,
        asset: Mapping[str, Any] | None = None,
        asset_id: str = READER_ASSET_ID,
        parameters: Mapping[str, Any] | None = None,
        seed: Any = 0,
        fault_on_read: int | None = None,
        gain: float | None = None,
        use_theta_gain: bool = False,
        well_offsets_od: Mapping[str, float] | None = None,
        stray_light: float = 0.0,
        plate_lot_od: float = 0.0,
        plate_lot_rfu: float = 0.0,
        timed: bool = False,
        fixed_focus: bool = False,
        allow_microplate_384: bool = False,
        public_meta: Mapping[str, Any] | None = None,
        hidden_meta: Mapping[str, Any] | None = None,
        conditions: Conditions | Callable[..., Conditions] | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        self._asset_id = _check_nonempty_str(asset_id, name="asset_id")
        if not isinstance(allow_microplate_384, bool):
            raise TypeError("allow_microplate_384 must be a bool")
        self._allow_microplate_384: bool = allow_microplate_384
        resolved_asset = deepcopy(dict(asset)) if asset is not None else load_reader_asset(self._asset_id)
        if "read_absorbance" not in resolved_asset.get("capabilities", ()):
            raise ValueError(f"Asset {self._asset_id!r} must declare 'read_absorbance'")
        tray_port = resolved_asset.get("ports", {}).get(READER_SLOT_ID)
        if not isinstance(tray_port, Mapping) or tray_port.get("capacity") != 1:
            raise ValueError("Reader asset must declare a single-capacity 'tray' port")
        accepted = tuple(tray_port.get("accepts", ("microplate_96",)))
        if not accepted:
            raise ValueError("Reader tray port must declare at least one accepted carrier format")
        if self._allow_microplate_384 and READER_OPTIN_384_FORMAT not in accepted:
            accepted = (*accepted, READER_OPTIN_384_FORMAT)
            resolved_asset.setdefault("ports", {}).setdefault(READER_SLOT_ID, {})["accepts"] = list(accepted)
        self._accepted_formats: tuple[str, ...] = accepted

        if parameters is not None and not isinstance(parameters, Mapping):
            raise TypeError("parameters must be a mapping or None")
        instance: dict[str, Any] = {"id": self._device_id}
        if parameters is not None:
            instance["parameters"] = deepcopy(dict(parameters))

        if not isinstance(use_theta_gain, bool):
            raise TypeError("use_theta_gain must be a bool")
        if gain is not None and use_theta_gain:
            raise ValueError(
                "cannot combine explicit fixed gain with use_theta_gain=True; "
                "omit gain and use theta_overrides to constrain world-owned gain"
            )
        if gain is not None and (isinstance(gain, bool) or not isinstance(gain, (int, float))):
            raise ValueError("Invalid optical gain or well offset")
        resolved_gain = 1.0 if gain is None else float(gain)
        self._explicit_gain: float | None = None if gain is None else resolved_gain
        self._base_gain: float = resolved_gain
        self._use_theta_gain: bool = use_theta_gain
        if use_theta_gain:
            self.THETA_SPECS = THETA_SPECS

        self._placeholder_plate = Plate("__unloaded__", self._accepted_formats[0], 32.0, 300.0, {}, {})
        self._reader = AbsorbanceReader(
            resolved_asset,
            instance,
            self._placeholder_plate,
            seed=seed,
            fault_on_read=fault_on_read,
            gain=resolved_gain,
            well_offsets_od=dict(well_offsets_od) if well_offsets_od is not None else None,
            stray_light=stray_light,
            plate_lot_od=plate_lot_od,
            plate_lot_rfu=plate_lot_rfu,
            timed=timed,
            fixed_focus=fixed_focus,
            official_ops=False,
        )
        self._public_meta: dict[str, Any] = (
            _copy_plain_public_value(public_meta, path=f"devices.{self._device_id}.public_meta")
            if public_meta is not None
            else {}
        )
        self._hidden_meta: dict[str, Any] = _copy_hidden_mapping(
            hidden_meta, name=f"devices.{self._device_id}.hidden_meta"
        )
        self._conditions = conditions
        self._positions: dict[str, str | None] = {READER_SLOT_ID: None}
        self._positions_view: Mapping[str, str | None] = MappingProxyType(self._positions)
        self._world: LabWorld | None = None
        self._active: _ActiveReadContext | None = None
        self._job_seq: int = 0
        self._public_jobs: dict[str, dict[str, Any]] = {}
        self._job_ledger: dict[str, dict[str, Any]] = {}

        if world is not None:
            self.attach_world(world)

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = "reader",
        *,
        conditions: Conditions | Callable[..., Conditions] | None = None,
        theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        theta_overrides: Mapping[str, Any] | None = None,
        faults: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> "WorldAbsorbanceReaderAdapter":
        """Create an adapter, register it in ``world``, attach ``world.clock``, and return it."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        adapter = cls(device_id, world=None, conditions=conditions, **kwargs)
        effective_specs = theta_specs if theta_specs is not None else getattr(adapter, "THETA_SPECS", None)
        _validate_reader_gain_theta_config(effective_specs, drifts=theta_drifts)
        world.register_device(
            adapter.id,
            adapter,
            conditions=conditions,
            theta_specs=theta_specs,
            theta_drifts=theta_drifts,
            theta_overrides=theta_overrides,
            faults=faults,
        )
        try:
            adapter.attach_world(world)
        except BaseException:
            if world.has_device(adapter.id) and world.get_device(adapter.id) is adapter:
                world.unregister_device(adapter.id)
            raise
        return adapter

    def attach_world(self, world: LabWorld) -> "WorldAbsorbanceReaderAdapter":
        """Bind this adapter to ``world`` so it follows live ``Carrier.plate`` objects and ``world.clock``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise SlotError(
                "CommandRejected",
                f"Reader {self._device_id} is already attached to world {self._world.world_id!r}",
                "create a separate adapter per LabWorld",
            )
        self._world = world
        self._reader.clock = world.clock
        if self._reader._active_job is None and world.time_s > self._reader._time_s:
            self._reader.advance_to(world.time_s)
        self._sync_seated_plate()
        return self

    def _bound_instrument_theta(self) -> Any | None:
        """Return this exact registered adapter's instrument ``Theta``, never another object's."""
        if self._world is None:
            return None
        if not self._world.has_device(self._device_id):
            return None
        if self._world.get_device(self._device_id) is not self:
            return None
        return self._world.device_theta(self._device_id)

    def _resolve_effective_gain_details(
        self, *, time_s: float | None = None
    ) -> tuple[float, dict[str, Any] | None]:
        """Resolve active absorbance gain without mutating default, fixed-gain, or unregistered paths.

        Declared illegal static supports are rejected at registration time; legal runtime hidden
        drift beyond ``READER_GAIN_BOUNDS`` is clamped into ``[0.92, 1.08]`` so public read
        admission, settlement status, and due scheduling timestamps never fork on hidden drift (S2).
        """
        if self._explicit_gain is not None:
            return self._explicit_gain, None
        inst_theta = self._bound_instrument_theta()
        if inst_theta is None or READER_GAIN_THETA_KEY not in inst_theta.draws:
            return self._base_gain, None
        assert self._world is not None
        eval_s = self._world.time_s if time_s is None else float(time_s)
        raw_delta = float(
            self._world.device_theta_value(self._device_id, READER_GAIN_THETA_KEY, time_s=eval_s)
        )
        eff_gain, raw_gain, clamped = _clamp_effective_gain(raw_delta)
        projection: dict[str, Any] = {
            "raw_deviation": raw_delta,
            "raw_gain": raw_gain,
            "effective_gain": eff_gain,
            "bounds": [READER_GAIN_BOUNDS[0], READER_GAIN_BOUNDS[1]],
            "clamped": clamped,
        }
        return eff_gain, projection

    def _resolve_effective_gain(self, *, time_s: float | None = None) -> float:
        eff_gain, _ = self._resolve_effective_gain_details(time_s=time_s)
        return eff_gain

    def _sync_effective_gain(self, *, time_s: float | None = None) -> float:
        gain = self._resolve_effective_gain(time_s=time_s)
        self._reader._gain = gain
        return gain

    # ------------------------------------------------------------------ properties

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def slot_id(self) -> str:
        return READER_SLOT_ID

    @property
    def slot_key(self) -> SlotKey:
        return (self._device_id, READER_SLOT_ID)

    @property
    def state(self) -> DeviceState:
        return self._reader._state  # type: ignore[return-value]

    @property
    def tray_open(self) -> bool:
        return bool(self._reader._tray_open)

    @property
    def positions(self) -> Mapping[str, str | None]:
        return self._positions_view

    @property
    def loaded_carrier_id(self) -> str | None:
        return self._positions[READER_SLOT_ID]

    @property
    def loaded_plate(self) -> Plate | None:
        """Return the exact live ``Plate`` object seated on ``reader/tray``, or ``None`` if empty."""
        cid = self._positions[READER_SLOT_ID]
        if cid is None:
            return None
        if self._world is not None and self._world.has_carrier(cid):
            return self._world.get_carrier(cid).plate
        return self._reader._plate if self._reader._plate_loaded else None

    @property
    def active_job_id(self) -> str | None:
        return self._active.world_job_id if self._active is not None else None

    @property
    def official_ops(self) -> bool:
        """Whether the wrapped reader exposes official_ops mode (always False on the inert adapter)."""
        return bool(self._reader.official_ops)

    @property
    def reader(self) -> AbsorbanceReader:
        """Direct access to the wrapped ``AbsorbanceReader`` for evaluator parity checks."""
        return self._reader

    @property
    def conditions(self) -> Conditions | Callable[..., Conditions] | None:
        """Optional Conditions provider automatically picked up by ``LabWorld.register_device``."""
        return self._conditions

    # ------------------------------------------------------------------ slot capability & guards

    def position_names(self) -> tuple[str, ...]:
        return (READER_SLOT_ID,)

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return (
            SlotCapability(
                slot_id=READER_SLOT_ID,
                accepted_formats=self._accepted_formats,
                require_access_open=True,
                access_field="tray_open",
                allow_while_running=False,
                allow_unload_while_faulted=False,
            ),
        )

    def _check_slot_id(self, slot_id: object) -> str:
        if slot_id != READER_SLOT_ID:
            raise DeviceFault(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                f"use {READER_SLOT_ID!r}",
            )
        return READER_SLOT_ID

    def _require_idle(self, op: str) -> None:
        st = self._reader._state
        if st == "faulted":
            raise DeviceFault(
                "DeviceFaulted",
                f"{self._device_id} is faulted and cannot execute {op}",
                f"call recover on {self._device_id} before {op}",
            )
        if st == "running":
            raise SlotError(
                "DeviceBusy",
                f"{self._device_id} is running an active read job and cannot execute {op}",
                f"wait for the active read on {self._device_id} to settle or cancel it first",
            )

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        self._check_slot_id(slot_id)
        self._require_idle("load")
        if not self._reader._tray_open:
            raise DeviceFault(
                "DoorClosed",
                f"{self._device_id}.{READER_SLOT_ID} tray is closed",
                f"call open_tray on {self._device_id} before loading",
            )
        fmt = _extract_carrier_format(carrier)
        if fmt is not None and fmt not in self._accepted_formats:
            raise DeviceFault(
                "WrongFormat",
                f"{self._device_id}.{READER_SLOT_ID} does not accept carrier format {fmt!r}",
                f"use a carrier with format in {self._accepted_formats}",
            )
        if self._positions[READER_SLOT_ID] is not None:
            raise SlotError(
                "PositionOccupied",
                f"{self._device_id}.{READER_SLOT_ID} already holds carrier {self._positions[READER_SLOT_ID]}",
                f"unload {self._device_id}.{READER_SLOT_ID} before loading another carrier",
            )

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        self._check_slot_id(slot_id)
        self._require_idle("unload")
        if not self._reader._tray_open:
            raise DeviceFault(
                "DoorClosed",
                f"{self._device_id}.{READER_SLOT_ID} tray is closed",
                f"call open_tray on {self._device_id} before unloading",
            )
        cid = _extract_carrier_id(carrier)
        seated = self._positions[READER_SLOT_ID]
        if seated is None or seated != cid:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{READER_SLOT_ID} does not hold carrier {cid}",
                f"check carrier location before unloading {self._device_id}.{READER_SLOT_ID}",
            )

    # ------------------------------------------------------------------ CarrierHost

    def _sync_seated_plate(self) -> Plate | None:
        """Bind the exact live ``Carrier.plate`` owned by ``LabWorld`` into ``self._reader``."""
        cid = self._positions[READER_SLOT_ID]
        if cid is None:
            return None
        if self._world is None or not self._world.has_carrier(cid):
            return None
        if cid not in self._world.carriers:
            return None
        live_plate = self._world.get_carrier(cid).plate
        if self._reader._plate_loaded and self._reader._plate is live_plate:
            return live_plate
        if self._reader._plate_loaded and self._reader._plate is not live_plate:
            if not self._reader._tray_open:
                raise SlotError(
                    "CommandRejected",
                    f"{self._device_id} tray plate binding diverged while tray is closed",
                    f"open tray and reload carrier {cid}",
                )
            self._reader.unload_plate()
        if not self._reader._plate_loaded:
            if self._reader._tray_open:
                self._reader.bind_plate(live_plate)
                self._reader.load_plate(cid)
            else:
                # Tray was closed before world finished registering carrier (defensive fallback).
                self._reader._plate = live_plate
                self._reader._view = None
                self._reader._plate_loaded = True
        return live_plate

    def place(self, position: str, carrier: Any) -> dict[str, Any]:
        """Seat a carrier handle into ``reader/tray`` under open-tray and empty-slot interlocks."""
        self._check_slot_id(position)
        self._require_idle("place")
        if not self._reader._tray_open:
            raise DeviceFault(
                "DoorClosed",
                f"{self._device_id}.{READER_SLOT_ID} tray is closed",
                f"call open_tray on {self._device_id} before placing a carrier",
            )
        if self._positions[READER_SLOT_ID] is not None:
            raise SlotError(
                "PositionOccupied",
                f"{self._device_id}.{READER_SLOT_ID} already holds carrier {self._positions[READER_SLOT_ID]}",
                f"remove the seated carrier from {self._device_id}.{READER_SLOT_ID} first",
            )
        cid = _extract_carrier_id(carrier)
        fmt = _extract_carrier_format(carrier)
        if fmt is not None and fmt not in self._accepted_formats:
            raise DeviceFault(
                "WrongFormat",
                f"{self._device_id}.{READER_SLOT_ID} does not accept carrier format {fmt!r}",
                f"use a carrier with format in {self._accepted_formats}",
            )
        self._positions[READER_SLOT_ID] = cid
        self._sync_seated_plate()
        return self.inspect()

    def remove(self, position: str) -> str:
        """Unload the seated carrier handle from ``reader/tray`` under open-tray interlock."""
        self._check_slot_id(position)
        self._require_idle("remove")
        if not self._reader._tray_open:
            raise DeviceFault(
                "DoorClosed",
                f"{self._device_id}.{READER_SLOT_ID} tray is closed",
                f"call open_tray on {self._device_id} before removing a carrier",
            )
        cid = self._positions[READER_SLOT_ID]
        if cid is None:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{READER_SLOT_ID} is empty",
                "place a carrier on the tray before removing it",
            )
        if self._reader._plate_loaded:
            self._reader.unload_plate()
        self._positions[READER_SLOT_ID] = None
        return cid

    # ------------------------------------------------------------------ tray & lifecycle actions

    def open_tray(self) -> dict[str, Any]:
        """Extend ``reader/tray`` when idle so ``LabWorld`` can load or unload carriers."""
        self._require_idle("open_tray")
        self._sync_seated_plate()
        self._reader.open_tray()
        return self.inspect()

    def close_tray(self) -> dict[str, Any]:
        """Retract ``reader/tray`` when idle before starting a read."""
        self._require_idle("close_tray")
        self._sync_seated_plate()
        self._reader.close_tray()
        return self.inspect()

    def recover(self) -> dict[str, Any]:
        """Recover a faulted reader back to ``idle``, retaining any seated plate."""
        if self._reader._state != "faulted":
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is {self._reader._state!r} and does not require recovery",
                "only call recover when the reader is faulted",
            )
        self._reader.recover()
        return self.inspect()

    # ------------------------------------------------------------------ read job admission & queries

    def _require_world_and_ready_for_read(self, op: str) -> tuple[LabWorld, str, Plate]:
        if self._world is None:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "register and attach the adapter to a LabWorld before starting reads",
            )
        if not self._world.has_device(self._device_id) or self._world.get_device(self._device_id) is not self:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not registered in LabWorld {self._world.world_id!r}",
                "register the adapter with world.register_device before starting reads",
            )
        self._require_idle(op)
        if self._reader._tray_open:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} tray is open and must be closed before {op}",
                f"call close_tray on {self._device_id} first",
            )
        cid = self._positions[READER_SLOT_ID]
        world_occ = self._world.occupant(self.slot_key)
        if cid is None or world_occ is None or world_occ != cid:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{READER_SLOT_ID} has no confirmed carrier for {op}",
                f"load a compatible carrier onto {self._device_id}.{READER_SLOT_ID} before {op}",
            )
        rec = self._world.carrier_record(cid)
        if rec.state != OCCUPIED or rec.slot != self.slot_key:
            raise SlotError(
                "CommandRejected",
                f"Carrier {cid} is not confirmed seated at {self._device_id}.{READER_SLOT_ID}",
                "confirm or complete the carrier move before starting a read",
            )
        live_plate = self._sync_seated_plate()
        if live_plate is None or self._reader._plate is not live_plate or not self._reader._plate_loaded:
            raise SlotError(
                "CarrierMissing",
                f"{self._device_id}.{READER_SLOT_ID} could not bind seated carrier {cid}",
                "verify carrier registration before starting a read",
            )
        return self._world, cid, live_plate

    def _resolve_new_job_id(self, world: LabWorld, explicit_job_id: str | None) -> tuple[str, int | None]:
        if explicit_job_id is not None:
            jid = _check_nonempty_str(explicit_job_id, name="job_id")
            if world.has_job(jid) or jid in self._public_jobs:
                raise DeadlineError(
                    "CommandRejected",
                    f"Job {jid!r} is already registered",
                    "use a unique job_id",
                )
            return jid, None
        seq = self._job_seq + 1
        while True:
            candidate = f"{self._device_id}/read-{seq}"
            if not world.has_job(candidate) and candidate not in self._public_jobs:
                return candidate, seq
            seq += 1

    def _admit_read_job(
        self,
        *,
        world: LabWorld,
        carrier_id: str,
        live_plate: Plate,
        mode: Literal["absorbance", "fluorescence"],
        explicit_job_id: str | None,
        request_fields: dict[str, Any],
        start_inner: Callable[[], str],
        extended_384_wells: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        world_job_id, next_seq = self._resolve_new_job_id(world, explicit_job_id)

        # Snapshot reader pre-admission state so any scheduler refusal leaves zero side effects.
        prev_time_s = self._reader._time_s
        prev_state = self._reader._state
        prev_active_inner = self._reader._active_job
        prev_job_keys = set(self._reader._jobs)

        if world.time_s > self._reader._time_s:
            self._reader.advance_to(world.time_s)
        self._reader.clock = world.clock
        pin_token: str | None = None

        try:
            inner_job_id = start_inner()
            inner_job = self._reader._jobs[inner_job_id]
            started_us = world.time_us
            started_s = us_to_seconds(started_us)
            raw_dur_s = float(inner_job["expected_finish_s"]) - float(inner_job["started_s"])
            dur_us = seconds_to_us(raw_dur_s, name="read_duration_s")
            if dur_us <= 0:
                raise ValueError(f"Read duration must be positive, got {raw_dur_s!r}")
            deadline_us = started_us + dur_us
            deadline_s = us_to_seconds(deadline_us)
            # Align inner reader timestamps to exact microsecond world ticks so float quantization
            # cannot cause missed deadlines or spurious overdue failures.
            inner_job["started_s"] = started_s
            inner_job["expected_finish_s"] = deadline_s

            timed_replay = (
                _clone_single_plate_clock(world.clock, live_plate)
                if self._reader._is_timed(inner_job)
                else None
            )
            if timed_replay is not None:
                candidate_pin = self._history_pin_token_for(world_job_id)
                world.clock.retain_plate_history(live_plate, candidate_pin, from_s=started_s)
                pin_token = candidate_pin
            ctx = _ActiveReadContext(
                world_job_id=world_job_id,
                inner_job_id=inner_job_id,
                plate_id=carrier_id,
                mode=mode,
                started_us=started_us,
                started_s=started_s,
                deadline_us=deadline_us,
                deadline_s=deadline_s,
                request_fields=deepcopy(request_fields),
                timed_replay=timed_replay,
                history_pin_token=pin_token,
                extended_384_wells=extended_384_wells,
            )
            self._active = ctx
            metadata = {
                "op": f"read_{mode}",
                "device_id": self._device_id,
                "slot": READER_SLOT_ID,
                "plate_id": carrier_id,
                "mode": mode,
                "wells": list(request_fields["wells"]),
            }
            world.admit_device_job(
                world_job_id,
                self._device_id,
                on_settle=self._on_job_settle,
                metadata=metadata,
            )
        except BaseException:
            if pin_token is not None:
                world.clock.release_plate_history(live_plate, pin_token)
            self._active = None
            for extra_key in set(self._reader._jobs) - prev_job_keys:
                del self._reader._jobs[extra_key]
            self._reader._active_job = prev_active_inner
            self._reader._state = prev_state
            self._reader._time_s = prev_time_s
            raise

        if next_seq is not None:
            self._job_seq = next_seq

        acceptance = self._build_public_job_receipt(ctx, status="running", ok=True)
        self._public_jobs[world_job_id] = deepcopy(acceptance)
        self._job_ledger[world_job_id] = {
            **deepcopy(acceptance),
            "inner_job_id": inner_job_id,
        }
        return acceptance

    @property
    def allow_microplate_384(self) -> bool:
        return self._allow_microplate_384

    def _validate_384_wells(self, live_plate: Plate, well_list: Sequence[str]) -> tuple[str, ...]:
        if not well_list:
            raise ValueError("wells must be non-empty")
        spec = live_plate.format_spec
        for well in well_list:
            if not isinstance(well, str):
                raise ValueError(f"Invalid well id: {well!r}")
            ok = spec.has_well(well) if spec is not None else (well in _READER_384_WELL_SET)
            if not ok:
                raise ValueError(f"Invalid 384-well position: {well!r}")
        return tuple(well_list)

    def start_read(
        self,
        wavelength_nm: int,
        wells: Sequence[str],
        *,
        job_id: str | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        """Start an inert absorbance read on the seated plate and admit its public deadline."""
        world, cid, live_plate = self._require_world_and_ready_for_read("start_read")
        if isinstance(wells, (str, bytes)):
            raise ValueError("wells must be a sequence of valid well position strings")
        well_list = list(wells)
        extended_384: tuple[str, ...] | None = None
        if (
            self._allow_microplate_384
            and live_plate.format == READER_OPTIN_384_FORMAT
            and any(not isinstance(w, str) or not WELL_ID.fullmatch(w) for w in well_list)
        ):
            extended_384 = self._validate_384_wells(live_plate, well_list)
            proxy_wells = list(_READER_96_WELL_POOL[: max(1, min(len(well_list), len(_READER_96_WELL_POOL)))])
            self._reader.validate_read_selection(wavelength_nm, proxy_wells)
            self._reader.validate_read_options(options, "read_absorbance")
            inner_wells = proxy_wells
        else:
            # Pure public pre-checks (ZERO mutation, ZERO clock advance, ZERO hidden well peeking).
            self._reader.validate_read_selection(wavelength_nm, well_list)
            self._reader.validate_read_options(options, "read_absorbance")
            inner_wells = well_list
        request_fields: dict[str, Any] = {
            "wavelength_nm": wavelength_nm,
            "wells": well_list,
            **({"options": deepcopy(options)} if options else {}),
        }
        return self._admit_read_job(
            world=world,
            carrier_id=cid,
            live_plate=live_plate,
            mode="absorbance",
            explicit_job_id=job_id,
            request_fields=request_fields,
            start_inner=lambda: self._reader.start_read(wavelength_nm, inner_wells, **options),
            extended_384_wells=extended_384,
        )

    def start_fluorescence_read(
        self,
        excitation_nm: int,
        emission_nm: int,
        gain: float,
        wells: Sequence[str],
        *,
        job_id: str | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        """Start an inert fluorescence read on the seated plate and admit its public deadline."""
        world, cid, live_plate = self._require_world_and_ready_for_read("start_fluorescence_read")
        if isinstance(wells, (str, bytes)):
            raise ValueError("wells must be a sequence of valid well position strings")
        well_list = list(wells)
        extended_384: tuple[str, ...] | None = None
        if (
            self._allow_microplate_384
            and live_plate.format == READER_OPTIN_384_FORMAT
            and any(not isinstance(w, str) or not WELL_ID.fullmatch(w) for w in well_list)
        ):
            extended_384 = self._validate_384_wells(live_plate, well_list)
            proxy_wells = list(_READER_96_WELL_POOL[: max(1, min(len(well_list), len(_READER_96_WELL_POOL)))])
            self._reader.validate_fluorescence_selection(excitation_nm, emission_nm, gain, proxy_wells)
            self._reader.validate_read_options(options, "read_fluorescence")
            inner_wells = proxy_wells
        else:
            # Pure public pre-checks (ZERO mutation, ZERO clock advance, ZERO hidden well peeking).
            self._reader.validate_fluorescence_selection(excitation_nm, emission_nm, gain, well_list)
            self._reader.validate_read_options(options, "read_fluorescence")
            inner_wells = well_list
        request_fields: dict[str, Any] = {
            "excitation_nm": excitation_nm,
            "emission_nm": emission_nm,
            "gain": float(gain),
            "wells": well_list,
            **({"options": deepcopy(options)} if options else {}),
        }
        return self._admit_read_job(
            world=world,
            carrier_id=cid,
            live_plate=live_plate,
            mode="fluorescence",
            explicit_job_id=job_id,
            request_fields=request_fields,
            start_inner=lambda: self._reader.start_fluorescence_read(
                excitation_nm, emission_nm, gain, inner_wells, **options
            ),
            extended_384_wells=extended_384,
        )

    def read_result(self, job_id: str) -> dict[str, Any]:
        """Return a defensive S2-safe copy of the public read job record (no measurements while running/failed)."""
        jid = _check_nonempty_str(job_id, name="job_id")
        record = self._public_jobs.get(jid)
        if record is None:
            raise SlotError(
                "CommandRejected",
                f"Unknown read job {jid!r} on {self._device_id}",
                "pass a job_id returned by start_read or start_fluorescence_read",
            )
        return deepcopy(record)

    # ------------------------------------------------------------------ EventDrivenDevice

    def next_deadline_s(self) -> float | None:
        """Public planned completion deadline of the running read, or ``None`` (never peeks faults)."""
        if self._active is None:
            return None
        return self._active.deadline_s

    def step_to(self, time_s: float) -> None:
        """Advance monotonically to ``time_s`` and settle the active read when its deadline is reached."""
        now_floor = self._reader._time_s
        target_s = check_monotonic_time(now_floor, time_s, name="time_s")
        ctx = self._active
        if ctx is None:
            if target_s > self._reader._time_s:
                self._reader.advance_to(target_s)
            return
        if target_s + _DEADLINE_TOL_S < ctx.deadline_s:
            # Still before planned completion; keep reader running with zero measurements emitted.
            if target_s > self._reader._time_s:
                self._reader.advance_to(target_s)
            return

        settle_s = max(target_s, ctx.deadline_s)
        faulted_read = ctx.inner_job_id == f"read-{self._reader._fault_on_read}"
        if ctx.mode == "absorbance" and not faulted_read:
            self._sync_effective_gain(time_s=ctx.deadline_s)
        if ctx.timed_replay is not None and abs(target_s - ctx.deadline_s) <= _DEADLINE_TOL_S:
            self._settle_timed_read(ctx, settle_s)
        else:
            if self._world is not None:
                self._reader.clock = self._world.clock
            self._reader.advance_to(settle_s)
        ctx.settled_inner_job = deepcopy(self._reader._jobs[ctx.inner_job_id])
        if (
            ctx.extended_384_wells is not None
            and ctx.settled_inner_job.get("status") == "completed"
            and self._world is not None
            and self._world.has_carrier(ctx.plate_id)
        ):
            live_plate = self._world.get_carrier(ctx.plate_id).plate
            prev_plate = self._reader._plate
            prev_options = self._reader._options
            prev_view = self._reader._view
            self._reader._plate = live_plate
            self._reader._options = dict(ctx.request_fields.get("options") or {})
            if live_plate.id in self._world.clock.tracked():
                self._reader._view = self._world.clock.view(live_plate)
            try:
                if ctx.mode == "absorbance":
                    wl = int(ctx.request_fields["wavelength_nm"])
                    meas = [self._reader._measure(w, wl) for w in ctx.extended_384_wells]
                else:
                    ex = int(ctx.request_fields["excitation_nm"])
                    em = int(ctx.request_fields["emission_nm"])
                    gn = float(ctx.request_fields["gain"])
                    meas = [self._reader._measure_fluorescence(w, ex, em, gn) for w in ctx.extended_384_wells]
            finally:
                self._reader._plate = prev_plate
                self._reader._options = prev_options
                self._reader._view = prev_view
            ctx.settled_inner_job["measurements"] = meas

    def _history_pin_token_for(self, world_job_id: str) -> str:
        return f"world_reader:{self._device_id}:{world_job_id}"

    def _release_history_pin(self, ctx: _ActiveReadContext | None) -> None:
        if ctx is None or not ctx.history_pin_token:
            return
        token = ctx.history_pin_token
        ctx.history_pin_token = None
        if self._world is not None:
            self._world.clock.release_plate_history(ctx.plate_id, token)

    def _settle_timed_read(self, ctx: _ActiveReadContext, settle_s: float) -> None:
        assert ctx.timed_replay is not None
        assert self._world is not None
        scratch_clock, scratch_plate = ctx.timed_replay
        live_plate = self._world.get_carrier(ctx.plate_id).plate
        # Strictly require complete contiguous exposure history over [started_s, settle_s]
        # before advancing the inner reader so missing segments fail explicitly without
        # mutating inner RNG/status to completed or releasing partial measurements.
        pieces = self._world.clock.plate_history(
            live_plate,
            ctx.started_s,
            settle_s,
            require_complete=True,
        )
        proxy = _PiecewiseReplayClockProxy(
            scratch_clock,
            scratch_plate,
            pieces,
            start_s=ctx.started_s,
            end_s=settle_s,
        )
        prev_clock = self._reader.clock
        prev_plate = self._reader._plate
        self._reader.clock = proxy
        self._reader._plate = scratch_plate
        try:
            self._reader.advance_to(settle_s)
        finally:
            self._reader.clock = prev_clock
            self._reader._plate = prev_plate

    def _on_job_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        ctx = self._active
        if ctx is None or ctx.world_job_id != job.job_id:
            raise SlotError(
                "CommandRejected",
                f"Reader {self._device_id} has no matching active job {job.job_id!r} to settle",
                "verify scheduler and adapter state",
            )
        try:
            inner = (
                ctx.settled_inner_job
                if ctx.settled_inner_job is not None
                else deepcopy(self._reader._jobs[ctx.inner_job_id])
            )
            finished_s = us_to_seconds(due_us)
            self._active = None

            if inner.get("status") == "completed":
                measurements = deepcopy(inner.get("measurements", []))
                receipt = self._build_public_job_receipt(
                    ctx,
                    status="completed",
                    ok=True,
                    finished_us=due_us,
                    finished_s=finished_s,
                    measurements=measurements,
                )
                self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
                self._job_ledger[ctx.world_job_id] = {
                    **deepcopy(receipt),
                    "inner_job_id": ctx.inner_job_id,
                }
                return SettlementOutcome(status="completed", result=receipt)

            # Failed read (e.g. armed fault_on_read or read_overdue): ZERO partial measurements released.
            error_code = str(inner.get("error") or "read_failed")
            receipt = self._build_public_job_receipt(
                ctx,
                status="failed",
                ok=False,
                finished_us=due_us,
                finished_s=finished_s,
                error={
                    "type": "DefinedExecutionError",
                    "error_id": "DeviceFaulted" if self._reader._state == "faulted" else "CommandRejected",
                    "code": error_code,
                    "message": f"Reader {self._device_id} job {ctx.world_job_id} failed ({error_code})",
                    "fix": (
                        f"call recover on {self._device_id} before starting another read or opening the tray"
                        if self._reader._state == "faulted"
                        else f"retry the read on {self._device_id}"
                    ),
                },
            )
            self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
            self._job_ledger[ctx.world_job_id] = {
                **deepcopy(receipt),
                "inner_job_id": ctx.inner_job_id,
                "inner_error": error_code,
            }
            return SettlementOutcome(status="failed", result=receipt)
        finally:
            self._release_history_pin(ctx)

    # ------------------------------------------------------------------ LifecycleControl.cancel

    def cancel(
        self,
        job_id: str | None = None,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
        allow_terminal: bool = True,
    ) -> dict[str, Any]:
        """Cancel or stop the running read at ``world.time_s`` without emitting partial measurements."""
        if status not in ("cancelled", "stopped"):
            raise ValueError(f"cancel status must be 'cancelled' or 'stopped', got {status!r}")
        if self._world is None:
            raise SlotError(
                "CommandRejected",
                f"{self._device_id} is not attached to a LabWorld",
                "attach the adapter to a LabWorld first",
            )
        if job_id is None:
            if self._active is None:
                raise DeadlineError(
                    "NoActiveJob",
                    f"{self._device_id} has no running read job to cancel",
                    "start a read job before cancelling",
                )
            target_job_id = self._active.world_job_id
        else:
            target_job_id = _check_nonempty_str(job_id, name="job_id")
            if target_job_id not in self._public_jobs:
                raise DeadlineError(
                    "CommandRejected",
                    f"Unknown read job {target_job_id!r} on {self._device_id}",
                    "use a job_id owned by this reader",
                )

        def _on_cancel(_job: DeadlineJob, now_us: int) -> dict[str, Any]:
            ctx = self._active
            assert ctx is not None and ctx.world_job_id == target_job_id
            now_s = us_to_seconds(now_us)
            elapsed_s = max(0.0, now_s - ctx.started_s)
            inner = self._reader._jobs[ctx.inner_job_id]
            inner.pop("measurements", None)
            inner.update(status=status, finished_s=now_s, elapsed_s=elapsed_s)
            self._reader._time_s = max(self._reader._time_s, now_s)
            self._reader._state = "idle"
            self._reader._active_job = None
            self._active = None
            self._release_history_pin(ctx)
            receipt = self._build_public_job_receipt(
                ctx,
                status=status,
                ok=False,
                finished_us=now_us,
                finished_s=now_s,
                elapsed_s=elapsed_s,
            )
            self._public_jobs[ctx.world_job_id] = deepcopy(receipt)
            self._job_ledger[ctx.world_job_id] = {
                **deepcopy(receipt),
                "inner_job_id": ctx.inner_job_id,
            }
            return receipt

        event = self._world.cancel_job(
            target_job_id,
            status=status,
            on_cancel=_on_cancel,
            allow_terminal=allow_terminal,
        )
        if isinstance(event.result, Mapping):
            return deepcopy(dict(event.result))
        return self.read_result(target_job_id)

    def _build_public_job_receipt(
        self,
        ctx: _ActiveReadContext,
        *,
        status: str,
        ok: bool,
        finished_us: int | None = None,
        finished_s: float | None = None,
        elapsed_s: float | None = None,
        measurements: list[dict[str, Any]] | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "status": status,
            "ok": ok,
            "job_id": ctx.world_job_id,
            "device_id": self._device_id,
            "slot": READER_SLOT_ID,
            "plate_id": ctx.plate_id,
            "mode": ctx.mode,
            **deepcopy(ctx.request_fields),
            "started_s": ctx.started_s,
            "started_us": ctx.started_us,
            "expected_finish_s": ctx.deadline_s,
            "expected_finish_us": ctx.deadline_us,
        }
        if finished_s is not None:
            receipt["finished_s"] = finished_s
        if finished_us is not None:
            receipt["finished_us"] = finished_us
        if elapsed_s is not None:
            receipt["elapsed_s"] = elapsed_s
        if measurements is not None:
            receipt["measurements"] = measurements
        if error is not None:
            receipt["error"] = error
        return receipt

    # ------------------------------------------------------------------ DualView

    def inspect(self) -> dict[str, Any]:
        """Strictly S2-safe public projection (never leaks hidden optics, faults, or well contents)."""
        time_s = self._world.time_s if self._world is not None else float(self._reader._time_s)
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset": self._asset_id,
            "state": self._reader._state,
            "tray_open": bool(self._reader._tray_open),
            "plate_id": self._positions[READER_SLOT_ID],
            "positions": {READER_SLOT_ID: self._positions[READER_SLOT_ID]},
            "time_s": float(time_s),
            "active_job_id": self._active.world_job_id if self._active is not None else None,
            "active_deadline_s": self.next_deadline_s(),
            "wavelengths_nm": list(self._reader.parameters["wavelengths_nm"]),
            "seconds_per_read": float(self._reader.parameters["seconds_per_read"]),
            "timed": bool(self._reader._timed),
            "fixed_focus": bool(self._reader._fixed_focus),
        }
        if self._public_meta:
            view["public_meta"] = deepcopy(self._public_meta)
        return view

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including hidden optics, fault schedule, and job ledger."""
        effective_gain, gain_projection = self._resolve_effective_gain_details()
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset": self._asset_id,
            "state": self._reader._state,
            "tray_open": bool(self._reader._tray_open),
            "positions": {READER_SLOT_ID: self._positions[READER_SLOT_ID]},
            "reader_time_s": float(self._reader._time_s),
            "fault_on_read": self._reader._fault_on_read,
            "gain": float(effective_gain),
            "well_offsets_od": deepcopy(self._reader._well_offsets_od),
            "stray_light": float(self._reader._stray_light),
            "plate_lot_od": float(self._reader._plate_lot_od),
            "plate_lot_rfu": float(self._reader._plate_lot_rfu),
            "jobs": deepcopy(self._job_ledger),
        }
        if gain_projection is not None:
            view["gain_theta_projection"] = gain_projection
        if self._hidden_meta:
            view["hidden_meta"] = deepcopy(self._hidden_meta)
        return view


__all__ = [
    "READER_ASSET_ID",
    "READER_GAIN_BOUNDS",
    "READER_GAIN_DEVIATION_BOUNDS",
    "READER_GAIN_THETA_KEY",
    "READER_OPTIN_384_FORMAT",
    "READER_SLOT_ID",
    "THETA_SPECS",
    "WorldAbsorbanceReaderAdapter",
    "load_reader_asset",
]
