"""Phase 2.2 unified registrable sample clock (UnifiedLabClock and ProcessHook).

Extends ``labdojo.simulator.sample_clock.IntegratedClock`` with registrable
``ProcessHook`` rules while keeping ``sample_clock.py`` untouched:

1. Defaults to ``content_history="event_settled"`` and preserves all six
   ``IntegratedClock`` stages (``mixing``, ``temperature``, ``evaporation``,
   ``settling``, ``reaction``, ``culture``) and per-well settlement semantics.
2. Each ``ProcessHook`` declares an independent fixed grid ``step_s`` anchored
   at ``t = 0``, a stage, an integer priority, a stable ``hook_id``, explicit
   read/write scopes, and trigger predicates (condition / component / well).
3. Same-timestamp grid boundaries execute in strict total order:
   ``(boundary_s, stage_index, is_hook, priority, identifier)`` where built-in
   stages precede hooks within the same stage and hooks sort by
   ``(priority, hook_id)``.
4. History pruning and ``entered`` cutoffs track the minimum reached boundary
   across both built-in grids and all registered hooks so slower hook grids
   never lose history or double-settle already-settled wells.
5. ``advance_to`` is atomic via full clock snapshot/rollback so a mid-advance
   failure (e.g., hook exception, write-scope violation, or unsettled content
   change) leaves zero partial mutations and retries never double-settle.
6. Provides world-layer event-boundary helpers (``migrate_plate``,
   ``set_conditions``, ``before_condition_change``, ``before_seal_change``,
   ``flush_plate``, ``rollback_settlements``, ``next_grid_boundary_s``,
   ``event_order``) without coupling to devices, slots, lineage, or scenarios.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import dataclass, field
from math import isfinite
from types import MappingProxyType
from typing import Any

from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state
from labdojo.simulator.labware import Well, require_well_area_mm2
from labdojo.simulator.sample_clock import (
    CLOCK_PARAMETERS,
    CONTENT_HISTORIES,
    MODELS,
    PROCESS_ORDER,
    Conditions,
    IntegratedClock,
    UnsettledContentChange,
    _NO_CONDITIONS,
    _active,
    _completed_steps,
    _copy_tracked_state,
    relax_temperature,
)
from labdojo.simulator.station_protocol import check_monotonic_time


STAGES: tuple[str, ...] = PROCESS_ORDER
STAGE_INDEX: Mapping[str, int] = MappingProxyType({name: idx for idx, name in enumerate(STAGES)})

WELL_FIELDS: tuple[str, ...] = (
    "volume_ul",
    "dye_nmol",
    "inhomogeneity",
    "droplet_ul",
    "components",
    "strata",
    "temperature_c",
    "bubble_ul",
    "bubble_position",
    "meniscus_mm",
    "surface_components",
    "surface_material",
    "lateral_contrast",
    "sample_id",
)

CONTEXT_READ_FIELDS: tuple[str, ...] = (
    "conditions",
    "seal",
    "well_area_mm2",
    "well_capacity_ul",
    "plate_id",
    "well_name",
    "time_s",
    "elapsed_s",
    "entry_s",
)

VALID_READ_FIELDS: frozenset[str] = frozenset((*WELL_FIELDS, *CONTEXT_READ_FIELDS))
VALID_WRITE_FIELDS: frozenset[str] = frozenset((*WELL_FIELDS, "ledger"))


class HookScopeViolation(RuntimeError):
    """Raised when a ProcessHook mutates a well field or ledger outside its declared writes."""


class MissingExposureHistoryError(RuntimeError):
    """Raised when requested exposure history has already been pruned or has an uncovered gap."""


_HISTORY_COVERAGE_TOL_S: float = 1e-9


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _check_positive_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value > 0):
        raise ValueError(f"{name} must be a finite positive real number, got {value!r}")
    return float(value)


def _check_nonnegative_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not (isfinite(value) and value >= 0.0):
        raise ValueError(f"{name} must be a finite nonnegative real number, got {value!r}")
    return float(value)


def _normalize_scope(
    values: Iterable[str],
    *,
    allowed: frozenset[str],
    name: str,
) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{name} must be a sequence of field names, not {type(values).__name__}")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        token = _check_nonempty_str(item, name=name)
        if token not in allowed:
            raise ValueError(f"Unknown {name} token {token!r}; allowed: {sorted(allowed)}")
        if token in seen:
            raise ValueError(f"Duplicate {name} token {token!r}")
        seen.add(token)
        out.append(token)
    return tuple(out)


def _normalize_components(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"components must be a sequence of component names, not {type(values).__name__}")
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        token = _check_nonempty_str(item, name="component")
        if token in seen:
            raise ValueError(f"Duplicate component filter {token!r}")
        seen.add(token)
        out.append(token)
    return tuple(out)


@dataclass(frozen=True)
class HookPiece:
    """One constant-condition active history sub-interval passed to a ProcessHook."""

    start_s: float
    end_s: float
    duration_s: float
    conditions: Conditions
    seal: str


@dataclass(frozen=True)
class HookContext:
    """Immutable per-well invocation context passed to ``ProcessHook.apply``."""

    hook_id: str
    stage: str
    plate_id: str
    well_name: str
    window_start_s: float
    window_end_s: float
    elapsed_s: float
    well_area_mm2: float | None
    well_capacity_ul: float | None
    entry_s: float | None
    seed: Any


@dataclass(frozen=True)
class HookResult:
    """Explicit return envelope for a ProcessHook updating a well and/or numeric ledger deltas."""

    well: Well | None = None
    ledger: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        if self.well is not None and not isinstance(self.well, Well):
            raise TypeError(f"HookResult.well must be a Well or None, got {type(self.well).__name__}")
        if self.ledger is None:
            object.__setattr__(self, "ledger", MappingProxyType({}))
            return
        if not isinstance(self.ledger, Mapping):
            raise TypeError("HookResult.ledger must be a mapping of metric -> finite number, or None")
        clean: dict[str, float] = {}
        for key, raw_val in self.ledger.items():
            metric = _check_nonempty_str(key, name="ledger metric")
            if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)) or not isfinite(raw_val):
                raise ValueError(f"HookResult.ledger[{metric!r}] must be a finite real number, got {raw_val!r}")
            clean[metric] = float(raw_val)
        object.__setattr__(self, "ledger", MappingProxyType(clean))


@dataclass(frozen=True)
class EventOrderEntry:
    """Canonical tie-breaking entry for one built-in stage or registered ProcessHook."""

    stage: str
    stage_index: int
    is_hook: bool
    priority: int
    identifier: str
    step_s: float

    @property
    def tie_key(self) -> tuple[int, int, int, str]:
        return (self.stage_index, 1 if self.is_hook else 0, self.priority, self.identifier)


@dataclass(frozen=True)
class ProcessHook:
    """Declarative fixed-grid process hook for ``UnifiedLabClock``."""

    hook_id: str
    stage: str
    step_s: float
    apply: Callable[[Well, tuple[HookPiece, ...], HookContext], Well | HookResult | None]
    priority: int = 0
    reads: tuple[str, ...] = ("conditions",)
    writes: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    write_components: tuple[str, ...] = ()
    condition_filter: Callable[[Conditions], bool] | None = None
    well_filter: Callable[[Well, Any], bool] | None = None
    description: str = ""

    def __post_init__(self) -> None:
        _check_nonempty_str(self.hook_id, name="hook_id")
        if not isinstance(self.stage, str) or self.stage not in STAGE_INDEX:
            raise ValueError(f"stage must be one of {STAGES}, got {self.stage!r}")
        object.__setattr__(self, "step_s", _check_positive_finite(self.step_s, name="step_s"))
        if not callable(self.apply):
            raise TypeError("apply must be callable")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise TypeError(f"priority must be an int, got {self.priority!r}")
        object.__setattr__(self, "reads", _normalize_scope(self.reads, allowed=VALID_READ_FIELDS, name="reads"))
        object.__setattr__(self, "writes", _normalize_scope(self.writes, allowed=VALID_WRITE_FIELDS, name="writes"))
        object.__setattr__(self, "components", _normalize_components(self.components))
        object.__setattr__(self, "write_components", _normalize_components(self.write_components))
        if self.condition_filter is not None and not callable(self.condition_filter):
            raise TypeError("condition_filter must be callable or None")
        if self.well_filter is not None and not callable(self.well_filter):
            raise TypeError("well_filter must be callable or None")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")

    @property
    def stage_index(self) -> int:
        return STAGE_INDEX[self.stage]

    @property
    def sort_key(self) -> tuple[int, int, str]:
        """Deterministic intra-timestamp hook order: (stage_index, priority, hook_id)."""
        return (self.stage_index, self.priority, self.hook_id)

    def is_active(self, conditions: Conditions) -> bool:
        if self.condition_filter is None:
            return True
        return bool(self.condition_filter(conditions))

    def matches_well(self, well: Well, plate: Any) -> bool:
        if self.components:
            well_comps = getattr(well, "components", sample_state.EMPTY)
            if not any(comp in well_comps for comp in self.components):
                return False
        if self.well_filter is not None:
            return bool(self.well_filter(well, plate))
        return True

    def inspect(self) -> dict[str, Any]:
        """Static public hook metadata (JSON-plain, excludes internal callables)."""
        return {
            "hook_id": self.hook_id,
            "stage": self.stage,
            "priority": self.priority,
            "step_s": self.step_s,
            "reads": list(self.reads),
            "writes": list(self.writes),
            "components": list(self.components),
            "description": self.description,
        }

    def __deepcopy__(self, memo: dict[int, Any]) -> "ProcessHook":
        return self


@dataclass
class _PlateHookState:
    """Mutable per-plate hook grid progress, committed ledgers, and pending settlement deltas."""

    done: dict[str, int] = field(default_factory=dict)
    started_s: dict[str, float] = field(default_factory=dict)
    ledger: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)
    pending_ledger: dict[str, dict[str, dict[str, float]]] = field(default_factory=dict)


class _AreaCheck:
    """Track possible hook writes through one unknown-area plate's dry run."""

    def __init__(self) -> None:
        self.writes_by_well: dict[str, set[str]] = {}
        self.written_components_by_well: dict[str, set[str]] = {}
        self.opaque_components_written: set[str] = set()
        self.temperature_ceiling: dict[str, float] = {}

    def check_hook(self, hook: ProcessHook, well: Well, plate: Any, well_name: str) -> None:
        writes = self.writes_by_well.get(well_name, ())
        opaque_comp = well_name in self.opaque_components_written
        written_comps = self.written_components_by_well.get(well_name, ())
        component_ready = (
            not hook.components
            or opaque_comp
            or any(component in well.components or component in written_comps for component in hook.components)
        )
        if not component_ready:
            return
        # A well_filter can inspect any well on the plate, so any prior plate well write
        # may open it (avoiding calling well_filter on stale pre-hook state). The component
        # gate only inspects this well, so it only opens on a local component write.
        may_open_by_prior_write = (
            (bool(self.writes_by_well) and hook.well_filter is not None)
            or ("components" in writes and bool(hook.components) and hook.well_filter is None)
        )
        if not may_open_by_prior_write and not hook.matches_well(well, plate):
            return

        if "well_area_mm2" in hook.reads:
            require_well_area_mm2(plate, operation=f"process hook {hook.hook_id!r}")
        well_writes = set(WELL_FIELDS).intersection(hook.writes)
        if well_writes:
            self.writes_by_well.setdefault(well_name, set()).update(well_writes)
            if "components" in well_writes:
                if hook.write_components:
                    self.written_components_by_well.setdefault(well_name, set()).update(hook.write_components)
                else:
                    self.opaque_components_written.add(well_name)

    def check_builtin(
        self, clock: UnifiedLabClock, stage: str, target: Any, tracked: Any, low: float, high: float
    ) -> None:
        if not self.writes_by_well or stage not in ("temperature", "evaporation", "settling"):
            return
        if stage == "settling" and not clock.inert_bead_rcf:
            return

        entered = tracked.entered if clock.content_history == "event_settled" else {}
        for name, well in target.plate.wells.items():
            writes = self.writes_by_well.get(name)
            if not writes:
                continue
            well_low = max(low, entered.get(name, low))
            column_may_change = not {"volume_ul", "droplet_ul"}.isdisjoint(writes)
            if stage == "temperature":
                # An opaque volume write can make thermal relaxation optional.
                if (clock.model == 2 and "volume_ul" in writes and "temperature_c" not in writes
                        and well.temperature_c is not None):
                    initial_c = self.temperature_ceiling.get(name, well.temperature_c)
                    current_c = initial_c
                    for start, duration, cond, _ in clock._timed_pieces(tracked, well_low, high):
                        if _active(stage, cond):
                            current_c = relax_temperature(current_c, cond, start, duration, clock.temperature_tau_s)
                    self.temperature_ceiling[name] = max(initial_c, current_c)
                continue
            if not column_may_change and well.volume_ul <= well.droplet_ul:
                continue

            if stage == "settling":
                particles = well.components.get(sample_state.CALIBRATION_BEADS)
                if "components" not in writes and not (
                    column_may_change and particles is not None and particles.suspended
                ):
                    continue
                pieces = [piece for piece in clock._pieces(tracked, well_low, high) if _active(stage, piece[1])]
                if clock._rcf_dose(pieces):
                    require_well_area_mm2(target.plate, operation="RCF settling liquid height")
                continue

            temperature_written = clock.model == 2 and "temperature_c" in writes
            if not (column_may_change or temperature_written):
                continue
            if clock.model == 2:
                pieces = [piece for piece in clock._timed_pieces(tracked, well_low, high) if _active(stage, piece[2])]
                surface_c = self.temperature_ceiling.get(name, well.temperature_c)
                if temperature_written:
                    # Hooks can set any valid well temperature or leave it untracked.
                    depth = max(
                        clock._evaporation_surface_depth_mm(pieces, sample_state.TEMPERATURE_RANGE_C[1]),
                        clock._evaporation_surface_depth_mm(pieces, None),
                    )
                else:
                    depth = clock._evaporation_surface_depth_mm(pieces, surface_c)
            else:
                pieces = [piece for piece in clock._pieces(tracked, well_low, high) if _active(stage, piece[1])]
                depth = clock._evaporation_depth_mm(pieces)
            if depth > 0:
                require_well_area_mm2(target.plate, operation="evaporation")


def _merge_hook_ledger_deltas(
    target: dict[str, dict[str, dict[str, float]]],
    well_name: str,
    deltas_by_hook: Mapping[str, Mapping[str, float]],
) -> None:
    for hook_id, metrics in deltas_by_hook.items():
        if not metrics:
            continue
        hook_wells = target.setdefault(hook_id, {})
        well_metrics = hook_wells.setdefault(well_name, {})
        for metric, delta in metrics.items():
            if delta:
                well_metrics[metric] = well_metrics.get(metric, 0.0) + delta


def _validate_hook_well_change(
    hook: ProcessHook,
    old_well: Well,
    new_well: Well,
    *,
    well_capacity_ul: float | None,
) -> None:
    for attr in WELL_FIELDS:
        if getattr(new_well, attr) != getattr(old_well, attr) and attr not in hook.writes:
            raise HookScopeViolation(
                f"Hook {hook.hook_id!r} modified undeclared well field {attr!r}; declared writes={hook.writes}"
            )
    if well_capacity_ul is not None and new_well.volume_ul > well_capacity_ul:
        raise HookScopeViolation(
            f"Hook {hook.hook_id!r} set well volume {new_well.volume_ul} uL above capacity {well_capacity_ul} uL"
        )
    if hook.write_components and new_well.components != old_well.components:
        allowed_comps = set(hook.write_components)
        for comp_name in set(old_well.components) | set(new_well.components):
            if old_well.components.get(comp_name) != new_well.components.get(comp_name) and comp_name not in allowed_comps:
                raise HookScopeViolation(
                    f"Hook {hook.hook_id!r} modified undeclared component {comp_name!r}; "
                    f"declared write_components={hook.write_components}"
                )


_MANAGED_CLOCK_ATTRS: frozenset[str] = frozenset(
    {
        "time_s",
        "_scatter",
        "_plates",
        "_hooks",
        "_hook_states",
        "_history_pins",
        "_scratch_hook_ledger",
    }
)


def _restore_tracked_state(tracked: Any, saved: Mapping[str, Any]) -> None:
    # Preserve both the Plate object identity and the Plate.wells dict identity.
    tracked.plate.wells.clear()
    tracked.plate.wells.update(saved["wells"])
    tracked.conditions = saved["conditions"]
    tracked.done = dict(saved["done"])
    tracked.evaporated = dict(saved["evaporated"])
    tracked.history = [list(piece) for piece in saved["history"]]
    tracked.since = saved["since"]
    tracked.band = dict(saved["band"])
    tracked.band_limits = saved["band_limits"]
    tracked.splash = deepcopy(saved["splash"])
    tracked.exposure = dict(saved["exposure"])
    for attr in ("entered", "seen", "pending", "entry_s", "band_merge"):
        if attr in saved:
            val = saved[attr]
            setattr(tracked, attr, dict(val) if isinstance(val, dict) else val)


class UnifiedLabClock(IntegratedClock):
    """Unified registrable sample clock extending ``IntegratedClock`` (Phase 2.2).

    Defaults to ``content_history="event_settled"`` and adds deterministic,
    fixed-grid ``ProcessHook`` execution with per-well event settlement,
    atomic rollback on failure, and world-layer condition/migration seams.
    """

    _AREA_CHECK_MANAGED_ATTRS: frozenset[str] = IntegratedClock._AREA_CHECK_MANAGED_ATTRS | frozenset(
        {
            "_hooks",
            "_hook_states",
            "_history_pins",
            "_scratch_hook_ledger",
        }
    )

    def __init__(
        self,
        *,
        seed: Any,
        steps: Mapping[str, float] | None = None,
        model: int = 1,
        seal_factors: Mapping[str, float] | None = None,
        temperature_tau_s: float | None = None,
        content_history: str = "event_settled",
        inert_bead_resuspension: bool = False,
        inert_bead_rcf: bool = False,
        hooks: Iterable[ProcessHook] = (),
    ) -> None:
        super().__init__(
            seed=seed,
            steps=steps,
            model=model,
            seal_factors=seal_factors,
            temperature_tau_s=temperature_tau_s,
            content_history=content_history,
            inert_bead_resuspension=inert_bead_resuspension,
            inert_bead_rcf=inert_bead_rcf,
        )
        self._hooks: dict[str, ProcessHook] = {}
        self._hook_states: dict[str, _PlateHookState] = {}
        self._history_pins: dict[str, dict[str, float]] = {}
        self._scratch_hook_ledger: dict[str, dict[str, dict[str, float]]] | None = None
        if hooks:
            validated: list[ProcessHook] = []
            seen_ids: set[str] = set()
            for item in hooks:
                if not isinstance(item, ProcessHook):
                    raise TypeError(f"Each hook must be a ProcessHook, got {type(item).__name__}")
                if item.hook_id in seen_ids:
                    raise ValueError(f"Duplicate ProcessHook hook_id {item.hook_id!r}")
                seen_ids.add(item.hook_id)
                validated.append(item)
            for item in validated:
                self._hooks[item.hook_id] = item

    # ------------------------------------------------------------------ hook registry

    def _require_no_pending_settlements(self, *, action: str) -> None:
        if self.content_history != "event_settled":
            return
        for plate_id, tracked in self._plates.items():
            if tracked.pending:
                raise RuntimeError(
                    f"Cannot {action} while plate {plate_id!r} has uncommitted pending settlements"
                )

    def register_hook(self, hook: ProcessHook, *, exist_ok: bool = False) -> ProcessHook:
        """Register a ``ProcessHook`` anchored on its fixed grid from t = 0.

        If plates are already tracked at ``self.time_s``, the hook begins acting
        from ``self.time_s`` without retroactively altering past history.
        """
        if not isinstance(hook, ProcessHook):
            raise TypeError(f"hook must be a ProcessHook, got {type(hook).__name__}")
        self._require_no_pending_settlements(action="register_hook")
        existing = self._hooks.get(hook.hook_id)
        if existing is not None:
            if exist_ok and existing == hook:
                return existing
            raise ValueError(f"ProcessHook {hook.hook_id!r} is already registered")
        self._hooks[hook.hook_id] = hook
        done_steps = _completed_steps(self.time_s, hook.step_s)
        for plate_id in self._plates:
            hstate = self._hook_states.setdefault(plate_id, _PlateHookState())
            hstate.done[hook.hook_id] = done_steps
            hstate.started_s[hook.hook_id] = self.time_s
        return hook

    def unregister_hook(self, hook_id: str) -> ProcessHook:
        """Remove a registered ``ProcessHook`` by stable ``hook_id``."""
        hid = _check_nonempty_str(hook_id, name="hook_id")
        self._require_no_pending_settlements(action="unregister_hook")
        if hid not in self._hooks:
            raise KeyError(f"Unknown ProcessHook {hid!r}")
        removed = self._hooks.pop(hid)
        for hstate in self._hook_states.values():
            hstate.done.pop(hid, None)
            hstate.started_s.pop(hid, None)
        return removed

    def has_hook(self, hook_id: str) -> bool:
        try:
            hid = _check_nonempty_str(hook_id, name="hook_id")
        except ValueError:
            return False
        return hid in self._hooks

    def get_hook(self, hook_id: str) -> ProcessHook:
        hid = _check_nonempty_str(hook_id, name="hook_id")
        if hid not in self._hooks:
            raise KeyError(f"Unknown ProcessHook {hid!r}")
        return self._hooks[hid]

    def hooks(self, *, stage: str | None = None) -> tuple[ProcessHook, ...]:
        """Return registered hooks in canonical ``(stage_index, priority, hook_id)`` order."""
        if stage is not None and stage not in STAGE_INDEX:
            raise ValueError(f"stage must be one of {STAGES}, got {stage!r}")
        selected = (
            h for h in self._hooks.values() if stage is None or h.stage == stage
        )
        return tuple(sorted(selected, key=lambda item: item.sort_key))

    def event_order(self) -> tuple[EventOrderEntry, ...]:
        """Return canonical same-timestamp tie-breaking order across built-in stages and hooks."""
        entries: list[EventOrderEntry] = []
        for idx, stage_name in enumerate(STAGES):
            entries.append(
                EventOrderEntry(
                    stage=stage_name,
                    stage_index=idx,
                    is_hook=False,
                    priority=0,
                    identifier=stage_name,
                    step_s=float(self.steps[stage_name]),
                )
            )
            for hook in self.hooks(stage=stage_name):
                entries.append(
                    EventOrderEntry(
                        stage=stage_name,
                        stage_index=idx,
                        is_hook=True,
                        priority=hook.priority,
                        identifier=hook.hook_id,
                        step_s=hook.step_s,
                    )
                )
        return tuple(entries)

    # ------------------------------------------------------------------ plate registration & boundaries

    def _require_tracked(self, plate: Any) -> Any:
        tracked = self._plates.get(plate.id)
        if tracked is None or tracked.plate is not plate:
            raise ValueError(f"Plate {plate.id} is not tracked")
        return tracked

    def track(self, plate: Any, conditions: Callable[[], Conditions]) -> Any:
        """Track ``plate`` from ``self.time_s`` on all built-in and registered hook grids."""
        if not callable(conditions):
            raise TypeError("conditions must be a callable returning sample_clock.Conditions")
        out = super().track(plate, conditions)
        self._history_pins.pop(plate.id, None)
        self._hook_states[plate.id] = _PlateHookState(
            done={hid: _completed_steps(self.time_s, hook.step_s) for hid, hook in self._hooks.items()},
            started_s={hid: self.time_s for hid in self._hooks},
        )
        return out

    def untrack(self, plate: Any) -> None:
        tracked = self._plates.get(plate.id)
        if tracked is None or tracked.plate is not plate:
            return
        if self.content_history == "event_settled" and tracked.pending:
            raise RuntimeError(f"Cannot untrack plate {plate.id!r} with uncommitted pending settlements")
        super().untrack(plate)
        self._hook_states.pop(plate.id, None)
        self._history_pins.pop(plate.id, None)

    # ------------------------------------------------------------------ per-plate history retention

    def _extract_history_pieces(
        self,
        tracked: Any,
        start_s: float,
        end_s: float,
        *,
        require_complete: bool,
    ) -> tuple[tuple[float, float, Conditions, str], ...]:
        if end_s <= start_s + _HISTORY_COVERAGE_TOL_S:
            return ()
        pieces: list[tuple[float, float, Conditions, str]] = []
        for raw_start, raw_end, cond, seal in tracked.history:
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
            seal_str = str(seal)
            if (
                pieces
                and abs(pieces[-1][1] - lo) <= _HISTORY_COVERAGE_TOL_S
                and pieces[-1][2] == cond
                and pieces[-1][3] == seal_str
            ):
                pieces[-1] = (pieces[-1][0], hi, cond, seal_str)
            else:
                pieces.append((lo, hi, cond, seal_str))

        if require_complete:
            plate_id = tracked.plate.id
            if not pieces or pieces[0][0] > start_s + _HISTORY_COVERAGE_TOL_S:
                missing_hi = pieces[0][0] if pieces else end_s
                raise MissingExposureHistoryError(
                    f"Plate {plate_id!r} missing exposure history over [{start_s:.6f}, {missing_hi:.6f}] s "
                    f"(requested [{start_s:.6f}, {end_s:.6f}] s)"
                )
            for prev, nxt in zip(pieces, pieces[1:]):
                if nxt[0] > prev[1] + _HISTORY_COVERAGE_TOL_S:
                    raise MissingExposureHistoryError(
                        f"Plate {plate_id!r} has uncovered exposure history gap [{prev[1]:.6f}, {nxt[0]:.6f}] s "
                        f"inside [{start_s:.6f}, {end_s:.6f}] s"
                    )
            if pieces[-1][1] < end_s - _HISTORY_COVERAGE_TOL_S:
                raise MissingExposureHistoryError(
                    f"Plate {plate_id!r} missing exposure history over [{pieces[-1][1]:.6f}, {end_s:.6f}] s "
                    f"(requested [{start_s:.6f}, {end_s:.6f}] s)"
                )
        return tuple(pieces)

    def retain_plate_history(
        self,
        plate: Any,
        token: str,
        *,
        from_s: float | None = None,
    ) -> float:
        """Retain exposure history for ``plate`` from ``from_s`` (default ``self.time_s``) under ``token``.

        Tightens only this plate's history pruning floor without changing ``_plate_min_reached``,
        ``tracked.entered`` cleanup, other carriers' history windows, ``next_grid_boundary_s()``,
        or public/ledger projections. Included in ``snapshot()`` / ``restore()``.
        """
        tracked = self._require_tracked(plate)
        pin_token = _check_nonempty_str(token, name="token")
        existing_pins = self._history_pins.get(plate.id)
        if existing_pins is not None and pin_token in existing_pins:
            raise ValueError(f"History retention token {pin_token!r} is already active for plate {plate.id!r}")
        if from_s is None:
            floor_s = float(self.time_s)
        else:
            raw_from = _check_nonnegative_finite(from_s, name="from_s")
            if raw_from > self.time_s + _HISTORY_COVERAGE_TOL_S:
                raise ValueError(f"from_s ({raw_from}) cannot exceed current clock time ({self.time_s})")
            floor_s = min(raw_from, float(self.time_s))
            if floor_s < self.time_s - _HISTORY_COVERAGE_TOL_S:
                self._extract_history_pieces(tracked, floor_s, float(self.time_s), require_complete=True)
        self._history_pins.setdefault(plate.id, {})[pin_token] = floor_s
        return floor_s

    def release_plate_history(self, plate_or_id: Any, token: str) -> bool:
        """Idempotently release ``token`` for ``plate_or_id`` and immediately prune expired history."""
        pin_token = _check_nonempty_str(token, name="token")
        if isinstance(plate_or_id, str):
            pid = _check_nonempty_str(plate_or_id, name="plate_or_id")
        else:
            pid = getattr(plate_or_id, "id", None)
            if not isinstance(pid, str) or not pid or pid != pid.strip():
                raise TypeError("plate_or_id must be a tracked Plate or non-empty plate_id string")
            existing = self._plates.get(pid)
            if existing is not None and existing.plate is not plate_or_id:
                raise ValueError(f"Plate {pid} is not tracked")
        pins = self._history_pins.get(pid)
        if pins is None or pin_token not in pins:
            return False
        del pins[pin_token]
        if not pins:
            del self._history_pins[pid]
        tracked = self._plates.get(pid)
        if tracked is not None:
            self._prune_plate_history(tracked)
        return True

    def plate_history(
        self,
        plate: Any,
        start_s: float,
        end_s: float,
        *,
        require_complete: bool = True,
    ) -> tuple[tuple[float, float, Conditions, str], ...]:
        """Return clipped ``(start_s, end_s, Conditions, seal)`` pieces for ``plate`` over ``[start_s, end_s]``.

        When ``require_complete=True`` (default), raises ``MissingExposureHistoryError`` if any
        sub-interval of ``[start_s, end_s]`` is missing or uncovered.
        """
        tracked = self._require_tracked(plate)
        lo = _check_nonnegative_finite(start_s, name="start_s")
        hi = _check_nonnegative_finite(end_s, name="end_s")
        if hi < lo - _HISTORY_COVERAGE_TOL_S:
            raise ValueError(f"end_s ({hi}) must be >= start_s ({lo})")
        if hi > self.time_s + _HISTORY_COVERAGE_TOL_S:
            raise ValueError(f"end_s ({hi}) exceeds current clock time ({self.time_s})")
        eff_lo = min(lo, float(self.time_s))
        eff_hi = max(eff_lo, min(hi, float(self.time_s)))
        return self._extract_history_pieces(tracked, eff_lo, eff_hi, require_complete=require_complete)

    def history_pins(self, plate: Any) -> dict[str, float]:
        """Return a defensive copy of active ``token -> from_s`` retention pins for ``plate``."""
        tracked = self._require_tracked(plate)
        return dict(self._history_pins.get(tracked.plate.id, {}))

    def history_retention_floor_s(self, plate: Any) -> float | None:
        """Return the earliest active retention floor for ``plate``, or ``None`` if unpinned."""
        tracked = self._require_tracked(plate)
        pins = self._history_pins.get(tracked.plate.id)
        return min(pins.values()) if pins else None

    def _check_all_content_changes(self) -> None:
        if self.content_history != "event_settled":
            return
        for plate_id in sorted(self._plates):
            tracked = self._plates[plate_id]
            self._check_content_changes(tracked, sorted(tracked.seen.keys() | tracked.plate.wells.keys()))

    def _prepare_boundary(self, plate: Any, *, time_s: float | None, settle: bool) -> Any:
        tracked = self._require_tracked(plate)
        if self.content_history == "event_settled" and tracked.pending:
            raise RuntimeError(f"Plate {plate.id!r} has uncommitted pending settlements")
        # Run unsettled-content precheck BEFORE taking rollback snapshot so _check_content_changes
        # recovery (restoring tracked.plate.wells[name] = old) is preserved on UnsettledContentChange.
        if time_s is not None:
            check_monotonic_time(self.time_s, time_s, name="time_s")
            self._check_all_content_changes()
        elif self.content_history == "event_settled":
            self._check_content_changes(tracked, sorted(tracked.seen.keys() | plate.wells.keys()))
        snap = self.snapshot()
        try:
            if time_s is not None:
                self.advance_to(time_s)
            if settle:
                self.flush_plate(plate)
            return tracked
        except Exception:
            self.restore(snap)
            raise

    def set_conditions(
        self,
        plate: Any,
        conditions: Callable[[], Conditions],
        *,
        time_s: float | None = None,
        settle: bool = False,
    ) -> None:
        """Close old exposure up to ``time_s`` (if given) and switch ``plate``'s conditions callable."""
        if not callable(conditions):
            raise TypeError("conditions must be a callable returning sample_clock.Conditions")
        tracked = self._prepare_boundary(plate, time_s=time_s, settle=settle)
        tracked.conditions = conditions

    def before_condition_change(
        self,
        plate: Any,
        *,
        time_s: float | None = None,
        settle: bool = False,
    ) -> None:
        """Close old exposure before external world/device state changes ``plate``'s Conditions."""
        self._prepare_boundary(plate, time_s=time_s, settle=settle)

    def before_seal_change(
        self,
        plate: Any,
        *,
        time_s: float | None = None,
        settle: bool = False,
    ) -> None:
        """Close old exposure before changing ``plate.seal``."""
        self._prepare_boundary(plate, time_s=time_s, settle=settle)

    def migrate_plate(
        self,
        plate: Any,
        conditions: Callable[[], Conditions],
        *,
        time_s: float | None = None,
        settle: bool = False,
    ) -> Any:
        """World-layer migration seam: track a new plate or settle old exposure before switching conditions."""
        if not callable(conditions):
            raise TypeError("conditions must be a callable returning sample_clock.Conditions")
        existing = self._plates.get(plate.id)
        if existing is None:
            if time_s is not None:
                check_monotonic_time(self.time_s, time_s, name="time_s")
                self._check_all_content_changes()
            snap = self.snapshot()
            try:
                if time_s is not None:
                    self.advance_to(time_s)
                return self.track(plate, conditions)
            except Exception:
                self.restore(snap)
                raise
        if existing.plate is not plate:
            raise ValueError(f"Another plate with ID {plate.id} is already tracked")
        self.set_conditions(plate, conditions, time_s=time_s, settle=settle)
        return plate

    def flush_plate(self, plate: Any, names: Iterable[str] | str | None = None) -> dict[str, Well]:
        """Materialize and commit current partial exposure up to ``self.time_s`` without double-settling.

        Idempotent when called repeatedly at the same ``self.time_s``. Subsequent grid steps
        integrate only ``[self.time_s, boundary_s]`` for every flushed well.
        """
        tracked = self._require_tracked(plate)
        if self.content_history == "legacy":
            return self.view(plate)
        if tracked.pending:
            raise RuntimeError(f"Plate {plate.id!r} has uncommitted pending settlements")
        if names is None:
            check_names = sorted(tracked.seen.keys() | plate.wells.keys())
        elif isinstance(names, str):
            check_names = [names]
        else:
            check_names = sorted(set(names))
        self._check_content_changes(tracked, check_names)
        snap = self.snapshot()
        try:
            settled_wells = self.settle_wells(plate, check_names)
            hstate = self._hook_states.setdefault(plate.id, _PlateHookState())
            for name in sorted(tracked.pending):
                _, settled, increments = tracked.pending.pop(name)
                self._merge_settlement(tracked, name, increments)
                deltas = hstate.pending_ledger.pop(name, None)
                if deltas:
                    _merge_hook_ledger_deltas(hstate.ledger, name, deltas)
                tracked.seen[name] = settled
                tracked.plate.wells[name] = settled
                tracked.entered[name] = self.time_s
            return settled_wells
        except Exception:
            self.restore(snap)
            raise

    # ------------------------------------------------------------------ per-well settlement & rollback

    def settle_wells(self, plate: Any, names: Iterable[str] | str | None = None) -> dict[str, Well]:
        tracked = self._require_tracked(plate)
        if self.content_history == "legacy":
            return super().settle_wells(plate, names)
        if names is None:
            selected_names = sorted(tracked.seen.keys() | plate.wells.keys())
        elif isinstance(names, str):
            selected_names = [names]
        else:
            selected_names = sorted(set(names))
        unsettled = [name for name in selected_names if name not in tracked.pending]
        if unsettled:
            # Check unsettled content changes BEFORE snapshotting so recovery to old well is preserved.
            self._check_content_changes(tracked, unsettled)
            self._check_plate_area_requirements(tracked, names=unsettled, settle=True)
            # Confirm any pre-existing newly filled empty wells on this plate before starting a new pending set,
            # so a rollback later discards only wells populated after settle_wells began.
            if not tracked.pending:
                pre_filled = [
                    name
                    for name, well in sorted(plate.wells.items())
                    if name not in unsettled
                    and well is not tracked.seen.get(name)
                    and self._empty_well(tracked.seen.get(name))
                ]
                if pre_filled:
                    self._confirm_content_changes(tracked, pre_filled)
            snap = self.snapshot()
            try:
                self._confirm_content_changes(tracked, unsettled)
                scratch = sample_clock._Scratch(plate, unsettled)
                scratch.band_limits = tracked.band_limits
                scratch_hook_ledger: dict[str, dict[str, dict[str, float]]] = {}
                prev_scratch_ledger = self._scratch_hook_ledger
                self._scratch_hook_ledger = scratch_hook_ledger
                try:
                    self._apply_partial_steps(scratch, tracked)
                finally:
                    self._scratch_hook_ledger = prev_scratch_ledger
                hstate = self._hook_states.setdefault(plate.id, _PlateHookState())
                for name, settled in scratch.plate.wells.items():
                    increments = sample_clock._SettlementIncrements(
                        tracked.entered.get(name),
                        scratch.evaporated.get(name, 0.0),
                        scratch.band.get(name, 0.0),
                        {kind: amounts[name] for kind, amounts in scratch.splash.items() if name in amounts},
                    )
                    tracked.pending[name] = (plate.wells[name], settled, increments)
                    well_hook_deltas: dict[str, dict[str, float]] = {}
                    for hook_id, by_well in scratch_hook_ledger.items():
                        if name in by_well and by_well[name]:
                            well_hook_deltas[hook_id] = dict(by_well[name])
                    if well_hook_deltas:
                        hstate.pending_ledger[name] = well_hook_deltas
                    else:
                        hstate.pending_ledger.pop(name, None)
                    plate.wells[name] = tracked.seen[name] = settled
                    tracked.entered[name] = self.time_s
            except Exception:
                self.restore(snap)
                raise
        return {name: plate.wells[name] for name in selected_names if name in plate.wells}

    @contextmanager
    def settled(self, plate: Any, names: Iterable[str] | str | None = None):
        """Yield settled wells; commit on normal exit or roll back all pending wells on exception."""
        if self.content_history == "legacy":
            selected = plate.wells if names is None else (names,) if isinstance(names, str) else names
            yield {name: plate.wells[name] for name in selected if name in plate.wells}
            return
        wells = self.settle_wells(plate, names)
        try:
            yield wells
        except Exception:
            self.rollback_settlements(plate)
            raise
        else:
            self.commit_settlements(plate)

    def rollback_settlements(self, plate: Any) -> None:
        """Restore all pending settled wells on ``plate`` to their pre-settlement state."""
        if self.content_history == "legacy":
            return
        tracked = self._require_tracked(plate)
        self._rollback_pending(tracked)

    def _rollback_pending(self, tracked: Any) -> None:
        hstate = self._hook_states.get(tracked.plate.id)
        for name in sorted(tracked.pending):
            base, _, increments = tracked.pending.pop(name)
            self._restore_pending_well(tracked, name, base, increments)
            if hstate is not None:
                hstate.pending_ledger.pop(name, None)
        # Also remove/restore any non-pending wells populated or altered since last confirmed seen state.
        for name in sorted(tracked.plate.wells.keys() - tracked.seen.keys()):
            del tracked.plate.wells[name]
        for name, seen_well in tracked.seen.items():
            if tracked.plate.wells.get(name) is not seen_well:
                tracked.plate.wells[name] = seen_well

    def _confirm_content_changes(self, tracked: Any, names: Iterable[str]) -> None:
        self._check_content_changes(tracked, names)
        wells = tracked.plate.wells
        hstate = self._hook_states.setdefault(tracked.plate.id, _PlateHookState())
        for name in names:
            current = wells.get(name)
            if name in tracked.pending:
                base, settled, increments = tracked.pending.pop(name)
                pending_hook_deltas = hstate.pending_ledger.pop(name, None)
                if current is settled:
                    self._restore_pending_well(tracked, name, base, increments)
                    continue
                self._merge_settlement(tracked, name, increments)
                if pending_hook_deltas:
                    _merge_hook_ledger_deltas(hstate.ledger, name, pending_hook_deltas)
                old_volume = settled.volume_ul
            elif current is tracked.seen.get(name):
                continue
            else:
                tracked.entered[name] = tracked.since
                old_volume = 0.0
            self._merge_entry_time(tracked, name, old_volume, current.volume_ul if current is not None else 0.0)
            if current is None:
                tracked.seen.pop(name, None)
            else:
                tracked.seen[name] = current

    # ------------------------------------------------------------------ time advancement & snapshot

    def snapshot(self) -> dict[str, Any]:
        """Take a complete transactional snapshot of clock, tracked plates/wells/conditions, hooks, and dynamic attrs."""
        return {
            "time_s": self.time_s,
            "scatter": dict(self._scatter),
            "hooks": dict(self._hooks),
            "plates": {pid: (tracked, _copy_tracked_state(tracked)) for pid, tracked in self._plates.items()},
            "hook_states": {
                pid: _PlateHookState(
                    done=dict(hs.done),
                    started_s=dict(hs.started_s),
                    ledger=deepcopy(hs.ledger),
                    pending_ledger=deepcopy(hs.pending_ledger),
                )
                for pid, hs in self._hook_states.items()
            },
            "history_pins": {pid: dict(pins) for pid, pins in self._history_pins.items()},
            "dict_keys": frozenset(self.__dict__),
            "extra_attrs": {
                key: deepcopy(val)
                for key, val in self.__dict__.items()
                if key not in _MANAGED_CLOCK_ATTRS
            },
        }

    def restore(self, snap: Mapping[str, Any]) -> None:
        """Restore clock, exact tracked Plate membership/identity/wells/conditions, hooks, and prune dynamic attrs."""
        saved_keys = snap["dict_keys"]
        for key in list(self.__dict__):
            if key not in saved_keys:
                del self.__dict__[key]
        for key, val in snap["extra_attrs"].items():
            self.__dict__[key] = deepcopy(val)

        self.time_s = float(snap["time_s"])
        self._scatter = dict(snap["scatter"])
        self._hooks = dict(snap["hooks"])
        self._scratch_hook_ledger = None

        restored_plates: dict[str, Any] = {}
        for pid, (tracked, saved_tracked) in snap["plates"].items():
            _restore_tracked_state(tracked, saved_tracked)
            restored_plates[pid] = tracked
        self._plates.clear()
        self._plates.update(restored_plates)

        self._hook_states = {
            pid: _PlateHookState(
                done=dict(hs.done),
                started_s=dict(hs.started_s),
                ledger=deepcopy(hs.ledger),
                pending_ledger=deepcopy(hs.pending_ledger),
            )
            for pid, hs in snap["hook_states"].items()
        }
        self._history_pins = {pid: dict(pins) for pid, pins in snap.get("history_pins", {}).items()}

    def next_grid_boundary_s(self, *, after_s: float | None = None) -> float | None:
        """Return the earliest grid boundary strictly after ``after_s`` (default ``self.time_s``).

        Purely derived from public static grids (never inspects hidden state or fault schedules).
        Returns ``None`` if no plates are tracked.
        """
        if not self._plates:
            return None
        origin = self.time_s if after_s is None else check_monotonic_time(0.0, after_s, name="after_s")
        grid_steps = [float(self.steps[name]) for name in STAGES]
        grid_steps.extend(hook.step_s for hook in self._hooks.values())
        return min((_completed_steps(origin, step) + 1) * step for step in grid_steps)

    def _copy_for_area_check(self, checked: Any) -> UnifiedLabClock:
        clock = super()._copy_for_area_check(checked)
        plate_id = checked.plate.id
        clock._hooks = dict(self._hooks)
        hstate = self._hook_states.get(plate_id)
        clock._hook_states = {} if hstate is None else {plate_id: deepcopy(hstate)}
        pins = self._history_pins.get(plate_id)
        clock._history_pins = {} if pins is None else {plate_id: dict(pins)}
        clock._scratch_hook_ledger = None
        return clock

    def _run_area_check(self, tracked: Any, *, incoming, target_s, names, settle) -> None:
        # This method runs on the isolated clock copy. Keep the real hook progress and ledger untouched.
        plate_id = tracked.plate.id
        hstate = self._hook_states.get(plate_id)
        self._hook_states = {} if hstate is None else {plate_id: deepcopy(hstate)}
        self._scratch_hook_ledger = None
        super()._run_area_check(
            tracked, incoming=incoming, target_s=target_s, names=names, settle=settle, area_check=_AreaCheck()
        )

    def advance_to(self, time_s: float) -> None:
        """Atomically advance every tracked plate to ``time_s`` across all built-in and hook grids.

        Any exception during recording, built-in steps, or hook execution rolls back all plates
        and clock state completely so retries never double-settle.
        """
        target_s = check_monotonic_time(self.time_s, time_s, name="time_s")
        if target_s == self.time_s:
            return
        # Run unsettled-content precheck BEFORE snapshotting so _check_content_changes recovery stays intact.
        self._check_all_content_changes()
        prechecked_conditions = self._preflight_unknown_areas(target_s)
        snap = self.snapshot()
        try:
            for plate_id in sorted(self._plates):
                tracked = self._plates[plate_id]
                self._record_with_conditions(
                    tracked, target_s, prechecked_conditions.get(plate_id, _NO_CONDITIONS)
                )
                self._advance_plate(tracked, target_s)
                tracked.accept_exposure()
                if self.content_history == "event_settled":
                    tracked.seen = dict(tracked.plate.wells)
                    reached = self._plate_min_reached(tracked)
                    tracked.entered = {name: start for name, start in tracked.entered.items() if start > reached}
                    tracked.entry_s = {
                        name: start
                        for name, start in tracked.entry_s.items()
                        if name in tracked.seen and tracked.seen[name].volume_ul > 0
                    }
            self.time_s = target_s
        except Exception:
            self.restore(snap)
            raise

    def _plate_min_reached(self, tracked: Any) -> float:
        boundaries = [tracked.done[name] * self.steps[name] for name in STAGES]
        hstate = self._hook_states.get(tracked.plate.id)
        if hstate is not None:
            for hook_id, hook in self._hooks.items():
                done_k = hstate.done.get(hook_id, 0)
                boundaries.append(done_k * hook.step_s)
        return min(boundaries)

    def _plate_history_floor(self, tracked: Any) -> float:
        keep_from = self._plate_min_reached(tracked)
        pins = self._history_pins.get(tracked.plate.id)
        if pins:
            keep_from = min(keep_from, min(pins.values()))
        return keep_from

    def _prune_plate_history(self, tracked: Any) -> None:
        keep_from = self._plate_history_floor(tracked)
        while tracked.history and tracked.history[0][1] <= keep_from:
            tracked.history.pop(0)

    def _next_hook_active(self, tracked: Any, hook: ProcessHook, hstate: _PlateHookState, k: int) -> int | None:
        step = hook.step_s
        low = max((k - 1) * step, hstate.started_s.get(hook.hook_id, 0.0))
        for start, end, conditions, _ in tracked.history:
            if end <= low or not hook.is_active(conditions):
                continue
            first = max(start, low)
            return max(k, _completed_steps(first, step) + 1)
        return None

    def _advance_plate(self, tracked: Any, time_s: float, *, area_check: _AreaCheck | None = None) -> None:
        hstate = self._hook_states.setdefault(
            tracked.plate.id,
            _PlateHookState(
                done={hid: _completed_steps(tracked.since, hook.step_s) for hid, hook in self._hooks.items()},
                started_s={hid: tracked.since for hid in self._hooks},
            ),
        )
        # Keys: (is_hook: int, identifier: str) -> next step index k
        pending: dict[tuple[int, str], int] = {}
        for name in STAGES:
            k = self._next_active(tracked, name, tracked.done[name] + 1, time_s)
            if k is None:
                tracked.done[name] = max(tracked.done[name], _completed_steps(time_s, self.steps[name]))
            else:
                pending[(0, name)] = k
        for hook in self.hooks():
            done_k = hstate.done.get(hook.hook_id, 0)
            k = self._next_hook_active(tracked, hook, hstate, done_k + 1)
            if k is None:
                hstate.done[hook.hook_id] = max(done_k, _completed_steps(time_s, hook.step_s))
            else:
                pending[(1, hook.hook_id)] = k

        def _event_sort_key(item: tuple[int, str]) -> tuple[float, int, int, int, str]:
            is_hook, ident = item
            k_val = pending[item]
            if not is_hook:
                return (k_val * self.steps[ident], STAGE_INDEX[ident], 0, 0, ident)
            hook_obj = self._hooks[ident]
            return (k_val * hook_obj.step_s, hook_obj.stage_index, 1, hook_obj.priority, ident)

        while pending:
            key = min(pending, key=_event_sort_key)
            is_hook, ident = key
            k = pending[key]
            if not is_hook:
                step = self.steps[ident]
                if k * step > time_s:
                    tracked.done[ident] = max(tracked.done[ident], k - 1)
                    del pending[key]
                    continue
                if area_check is not None:
                    area_check.check_builtin(self, ident, tracked, tracked, (k - 1) * step, k * step)
                self._apply(ident, tracked, tracked, (k - 1) * step, k * step)
                if tracked.exposure and ident in ("reaction", "culture"):
                    self._step_sample_types(
                        ident, tracked, tracked.plate.wells, tracked.exposure, (k - 1) * step, k * step
                    )
                tracked.done[ident] = k
                following = self._next_active(tracked, ident, k + 1, time_s)
                if following is None:
                    tracked.done[ident] = max(k, _completed_steps(time_s, step))
                    del pending[key]
                else:
                    pending[key] = following
            else:
                hook_obj = self._hooks[ident]
                step = hook_obj.step_s
                if k * step > time_s:
                    hstate.done[ident] = max(hstate.done.get(ident, 0), k - 1)
                    del pending[key]
                    continue
                self._apply_hook(
                    hook_obj, tracked, tracked, hstate, (k - 1) * step, k * step,
                    scratch_ledger=None, area_check=area_check,
                )
                hstate.done[ident] = k
                following = self._next_hook_active(tracked, hook_obj, hstate, k + 1)
                if following is None:
                    hstate.done[ident] = max(k, _completed_steps(time_s, step))
                    del pending[key]
                else:
                    pending[key] = following

        self._prune_plate_history(tracked)

    # ------------------------------------------------------------------ hook execution & partial steps

    def _apply_hook(
        self,
        hook: ProcessHook,
        target: Any,
        tracked: Any,
        hstate: _PlateHookState,
        low: float,
        high: float,
        *,
        scratch_ledger: dict[str, dict[str, dict[str, float]]] | None,
        area_check: _AreaCheck | None = None,
    ) -> None:
        if area_check is not None and "well_area_mm2" not in hook.reads and set(WELL_FIELDS).isdisjoint(hook.writes):
            return
        effective_low = max(low, hstate.started_s.get(hook.hook_id, 0.0))
        if effective_low >= high:
            return
        wells = target.plate.wells
        well_area = target.plate.well_area_mm2
        well_cap = getattr(target.plate, "well_capacity_ul", None)
        entered = tracked.entered if self.content_history == "event_settled" else {}
        entry_map = tracked.entry_s if self.content_history == "event_settled" else {}

        for well_name in sorted(wells):
            well_low = max(effective_low, entered.get(well_name, 0.0))
            if well_low >= high:
                continue
            raw_pieces = self._timed_pieces(tracked, well_low, high)
            active_pieces = tuple(
                HookPiece(
                    start_s=begin,
                    end_s=begin + duration,
                    duration_s=duration,
                    conditions=cond,
                    seal=seal,
                )
                for begin, duration, cond, seal in raw_pieces
                if duration > 0 and hook.is_active(cond)
            )
            if not active_pieces:
                continue
            well = wells[well_name]
            if area_check is not None:
                area_check.check_hook(hook, well, target.plate, well_name)
                continue
            if not hook.matches_well(well, target.plate):
                continue
            if "well_area_mm2" in hook.reads:
                require_well_area_mm2(target.plate, operation=f"process hook {hook.hook_id!r}")

            ctx = HookContext(
                hook_id=hook.hook_id,
                stage=hook.stage,
                plate_id=target.plate.id,
                well_name=well_name,
                window_start_s=well_low,
                window_end_s=high,
                elapsed_s=sum(piece.duration_s for piece in active_pieces),
                well_area_mm2=well_area,
                well_capacity_ul=well_cap,
                entry_s=entry_map.get(well_name),
                seed=self.seed,
            )
            outcome = hook.apply(well, active_pieces, ctx)
            if outcome is None:
                continue
            if isinstance(outcome, Well):
                new_well: Well | None = outcome
                ledger_deltas: Mapping[str, float] = {}
            elif isinstance(outcome, HookResult):
                new_well = outcome.well
                ledger_deltas = outcome.ledger or {}
            else:
                raise HookScopeViolation(
                    f"Hook {hook.hook_id!r} returned {type(outcome).__name__}; expected Well, HookResult, or None"
                )

            if ledger_deltas:
                if "ledger" not in hook.writes:
                    raise HookScopeViolation(
                        f"Hook {hook.hook_id!r} emitted ledger deltas without declaring 'ledger' in writes"
                    )
                dest_ledger = hstate.ledger if scratch_ledger is None else scratch_ledger
                _merge_hook_ledger_deltas(dest_ledger, well_name, {hook.hook_id: ledger_deltas})

            if new_well is not None and new_well is not well:
                _validate_hook_well_change(hook, well, new_well, well_capacity_ul=well_cap)
                wells[well_name] = new_well

    def _apply_partial_steps(
        self, scratch: Any, tracked: Any, *, area_check: _AreaCheck | None = None
    ) -> None:
        exposure = tracked.exposure_at_event()
        if self.content_history == "event_settled":
            exposure = {key: value for key, value in exposure.items() if key[0] in scratch.plate.wells}
        hstate = self._hook_states.get(tracked.plate.id)
        scratch_ledger = self._scratch_hook_ledger
        if scratch_ledger is None:
            # Read-only view(): discard any ledger deltas emitted on scratch.
            scratch_ledger = {}

        for stage_name in STAGES:
            low = tracked.done[stage_name] * self.steps[stage_name]
            if any(self._process_active(stage_name, piece[1]) for piece in self._pieces(tracked, low, self.time_s)):
                if area_check is not None:
                    area_check.check_builtin(self, stage_name, scratch, tracked, low, self.time_s)
                self._apply(stage_name, scratch, tracked, low, self.time_s)
            if exposure and stage_name in ("reaction", "culture"):
                self._step_sample_types(stage_name, tracked, scratch.plate.wells, exposure, low, self.time_s)
            if hstate is not None:
                for hook in self.hooks(stage=stage_name):
                    hook_low = hstate.done.get(hook.hook_id, 0) * hook.step_s
                    self._apply_hook(
                        hook,
                        scratch,
                        tracked,
                        hstate,
                        hook_low,
                        self.time_s,
                        scratch_ledger=scratch_ledger,
                        area_check=area_check,
                    )

    # ------------------------------------------------------------------ queries & ledgers

    def hook_steps(self, plate: Any) -> dict[str, int]:
        """Return completed fixed-grid step counts per registered hook for ``plate``."""
        hstate = self._hook_states.get(plate.id)
        if hstate is None:
            return {}
        return {hook.hook_id: hstate.done.get(hook.hook_id, 0) for hook in self.hooks()}

    def record_evaporation(self, plate: Any, well_name: str, volume_ul: float) -> None:
        """Record device-driven evaporation (e.g. vacuum concentrator) in the clock ledger."""
        vol = _check_nonnegative_finite(volume_ul, name="volume_ul")
        if vol <= 0.0:
            return
        tracked = self._plates.get(getattr(plate, "id", None))
        if tracked is None:
            return
        key = _check_nonempty_str(well_name, name="well_name")
        tracked.evaporated[key] = float(tracked.evaporated.get(key, 0.0)) + vol

    def hook_ledger(self, plate: Any) -> dict[str, dict[str, dict[str, float]]]:
        """Return committed per-hook, per-well numeric ledger totals for ``plate``."""
        hstate = self._hook_states.get(plate.id)
        if hstate is None:
            return {}
        return deepcopy(hstate.ledger)

    def ledger(self) -> dict[str, Any]:
        """Evaluator view extending ``IntegratedClock.ledger()`` with hook steps and ledgers."""
        result = super().ledger()
        if self._hooks:
            result["hooks"] = [hook.inspect() for hook in self.hooks()]
            for plate_id, plate_ledger in result["plates"].items():
                hstate = self._hook_states.get(plate_id)
                if hstate is not None:
                    plate_ledger["hook_steps"] = {
                        hook.hook_id: hstate.done.get(hook.hook_id, 0) for hook in self.hooks()
                    }
                    plate_ledger["hook_ledger"] = deepcopy(hstate.ledger)
        return result


__all__ = [
    "CLOCK_PARAMETERS",
    "CONTENT_HISTORIES",
    "CONTEXT_READ_FIELDS",
    "Conditions",
    "EventOrderEntry",
    "HookContext",
    "HookPiece",
    "HookResult",
    "HookScopeViolation",
    "MODELS",
    "MissingExposureHistoryError",
    "PROCESS_ORDER",
    "ProcessHook",
    "STAGES",
    "STAGE_INDEX",
    "UnifiedLabClock",
    "UnsettledContentChange",
    "VALID_READ_FIELDS",
    "VALID_WRITE_FIELDS",
    "WELL_FIELDS",
]
