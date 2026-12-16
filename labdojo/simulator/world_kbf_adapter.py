"""Phase 2 inert BINDER KBF 115 adapter for ``LabWorld``.

This adapter connects BINDER KBF 115 (``device_id="kbf"``, ``CHEM-198``) into
``LabWorld`` for the Phase 2 inert slice (empty or pure-water ``stability_vial``
carriers only) while preserving strict separation of ownership:

1. ``LabWorld`` owns all ``Carrier`` / ``Plate`` instances and the single
   ``UnifiedLabClock``. This adapter stores only confirmed carrier IDs per
   numbered slot (``"1"`` .. ``"24"``) and never creates duplicate carrier,
   plate, or well copies.
2. Enforces door/lid load/unload interlocks (``DoorClosed`` when ``official_ops``
   is enabled, zero side effects on refusal), slot format guards
   (``WrongFormat`` for non-``stability_vial`` carriers), occupancy conflicts
   (``PositionOccupied``), and running-state load/unload permission
   (``allow_while_running=True``, matching ``ClimateChamber.loading_while_running``).
3. Integrates fixed-value settings, door actuation, ``equilibrate``, and
   ``run_program`` with ``LabWorld``'s ``WorldDeadlineScheduler`` and
   ``UnifiedLabClock`` so whole and segmented time advancement produce identical
   carrier states, chamber states, and public receipts.
4. Supports public mid-run cancellation with complete S2-safe public receipts
   (elapsed duration, truncated logger rows, MKT, and terminal status).
5. Exposes a first-integration static display anchor metadata contract aligned
   strictly with measured static display evidence (no fabricated KBF interior
   3D grasp coordinates; automated physical grasping is refused and unconfirmed
   placements require explicit manual position confirmation through
   ``LabWorld.confirm_carrier_slot``).
6. Local inert simulation only: no hardware I/O, no automated grasping, no
   solid sorption/degradation or biological hooks, and no CLI/MCP routing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from math import exp, isfinite, isnan, log
from random import Random
from types import MappingProxyType
from typing import Any

from labdojo.simulator import device_commands as dc
from labdojo.simulator.lab_world import (
    CarrierDescriptor,
    LabWorld,
    SlotCapability,
    check_station_load_guard,
    check_station_unload_guard,
    extract_theta_specs,
)
from labdojo.simulator.labware import CARRIER_FORMATS, Carrier
from labdojo.simulator.physchem.constants import MKT_DH_J_MOL, R_GAS
from labdojo.simulator.physchem.instruments_process import (
    ClimateChamber,
    KBF_DOOR_ACTUATION_S,
    KBF_DOOR_AIR_MIX,
    KBF_EQUILIBRATE_S,
    KBF_NOISE,
    KBF_RECOVERY_TAU_S,
)
from labdojo.simulator.physchem.runtime import SEALING_AIR, check as _check_physchem_spec
from labdojo.simulator.physchem.thermodynamics import saturation_pressure_pa
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.station_protocol import (
    DEVICE_STATES,
    DeviceFault,
    DeviceState,
    check_monotonic_time,
)
from labdojo.simulator.world_deadlines import (
    DeadlineJob,
    SettlementEvent,
    SettlementOutcome,
    check_monotonic_time_us,
    seconds_to_us,
    us_to_seconds,
)


KBF_ASSET_ID: str = ClimateChamber.KEY
KBF_DEFAULT_DEVICE_ID: str = ClimateChamber.DEFAULT_ID
KBF_CHEM_ID: str = ClimateChamber.CHEM_ID
KBF_LABEL: str = ClimateChamber.LABEL
KBF_SLOT_IDS: tuple[str, ...] = tuple(str(pos) for pos in ClimateChamber.POSITIONS)
KBF_INERT_FORMATS: tuple[str, ...] = ("stability_vial",)
KBF_SBS_OPTIN_FORMATS: tuple[str, ...] = ("microplate_96",)
KBF_ALL_ALLOWED_FORMATS: tuple[str, ...] = (*KBF_INERT_FORMATS, *KBF_SBS_OPTIN_FORMATS)
KBF_DEFAULT_ANCHOR_SLOT_ID: str = "1"
KBF_LOGGER_TEMP_OFFSET_THETA_KEY: str = "instrument.kbf_logger_temperature_offset_c"
KBF_LOGGER_TEMP_OFFSET_BOUNDS: tuple[float, float] = (-2.5, 2.5)

THETA_SPECS: dict[str, dict[str, Any]] = {
    "instrument.kbf_logger_temperature_offset_c": {
        "layer": "instrument",
        "unit": "°C",
        "evidence": "assumption",
        "classes": {
            "null": {"p": 0.25, "value": 0.0},
            "near_zero": {"p": 0.25, "range": (-0.2, 0.2)},
            "active": {"p": 0.50, "range": (1.0, 2.5), "signed": True},
        },
        "source": (
            "Additive logger temperature readout offset (logged_temperature_c = base_t + noise_t + offset_c) "
            "applied only to simulated BINDER KBF 115 data-logger rows and derived mean_kinetic_temperature_c "
            "when explicitly enabled; chamber control temperature and UnifiedLabClock condition broadcast "
            "remain unchanged. BINDER Model KBF 115 Data Sheet (2022-04-27, Art.-No. 9020-0320 / 9020-0321, "
            "Page 2 / 6 & Footnote 1, DIN 12880 unloaded at ICH 25 C / 60 %RH and 40 C / 75 %RH) specifies "
            "spatial temperature deviation +-0.2 K and temporal fluctuation +-0.1 K. The E6 manual "
            "(7001-0319, section 16.2) gives 60 s as the factory logger interval. The 60 to 3600 s range "
            "is an existing simulator limit. The logger sensor bias distribution and drift lack calibration data. "
            "This tri-state mixture is a simulation assumption: "
            "null is nominal 0.0 C; near_zero (-0.2 to +0.2 C) anchors its magnitude bound to the vendor "
            "+-0.2 K unloaded spatial deviation while assuming a uniform distribution; active (+-1.0 to "
            "+-2.5 C) and class weights (0.25, 0.25, 0.50) align with repository instrument.shaker_offset_c "
            "assumptions and remain uncalibrated against multi-unit KBF 115 longitudinal logger drift."
        ),
        "clue": (
            "unloaded chamber data-logger temperature rows and mean_kinetic_temperature_c compared against "
            "an independent calibrated reference thermometer at steady setpoint"
        ),
        "affects": (
            "BINDER KBF 115 世界适配器显式启用日志温度偏差时的实际采集日志温度及派生 "
            "mean_kinetic_temperature_c，不改变未启用默认路径、箱内真实控制值、温湿度条件广播与作业调度"
        ),
    },
}

# Verified static display asset metadata from docs/evidence/unified_lab_world_phase2/
# (panel_stage_layout.md, panel_stage_layout.json, stability_vial_asset.md).
KBF_DEFAULT_MODEL_PATH: str = "labdojo/panel/models/binder_kbf115.glb"
KBF_INSPECTION_MODEL_PATH: str = "labdojo/panel/models/binder_kbf115_inspection.glb"
KBF_INTERNAL_MESHES: tuple[str, ...] = ("binder_kbf115__shelves",)
KBF_STATIC_DISPLAY_ANCHOR_ID: str = "virtual_kbf_lower_shelf_center_v1"
KBF_STATIC_DISPLAY_POSITION_PANEL_M: tuple[float, float, float] = (-0.00205, 0.5968, 0.144)
STABILITY_VIAL_MODEL_PATH: str = "labdojo/panel/models/stability-vial.glb"
STABILITY_VIAL_ROOT_NODE: str = "stability_vial"
STABILITY_VIAL_DIMENSIONS_MM: tuple[float, float, float] = (28.0, 61.0, 28.0)

KBF_DECLARED_ERRORS: dict[str, str] = {
    "PositionOccupied": "The KBF slot already holds a carrier; unload it first.",
    "CarrierMissing": "The named KBF slot is empty or does not hold the expected carrier.",
    "PositionUnknown": "The named slot is not one of the KBF numbered slots ('1'..'24').",
    "WrongFormat": "The carrier format is not accepted by this inert KBF adapter.",
    "DeviceBusy": "The KBF chamber is currently running an active job.",
    "DeviceFaulted": "The KBF chamber is faulted; call recover() before starting new work.",
    "DoorClosed": "The KBF chamber door is closed; call open_door() before loading or unloading.",
    "DoorOpen": "The KBF chamber door is open; call close_door() before starting chamber jobs.",
    "NoActiveJob": "The KBF chamber has no active job to cancel.",
    "InvalidParameter": "One or more KBF settings or command arguments are invalid.",
    "CommandRejected": "The KBF command is not permitted in the current state.",
}


class KBFAdapterError(DeviceFault):
    """Declared KBF adapter refusal preserving station_protocol.DeviceFault semantics."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in KBF_DECLARED_ERRORS:
            raise AssertionError(f"undeclared KBF adapter error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def _validation_error_parts(exc: dc.ValidationError) -> tuple[str, str | None]:
    message = getattr(exc, "message", None) or str(exc)
    fix = getattr(exc, "fix", None)
    if fix is None:
        fields = getattr(exc, "fields", None)
        if isinstance(fields, Mapping):
            raw_fix = fields.get("fix")
            fix = str(raw_fix) if raw_fix is not None else None
    return str(message), fix


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _copy_plain_public(value: object, *, path: str = "public") -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError(f"{path} cannot contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_copy_plain_public(item, path=f"{path}[{idx}]") for idx, item in enumerate(value)]
    if isinstance(value, tuple):
        return [_copy_plain_public(item, path=f"{path}[{idx}]") for idx, item in enumerate(value)]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} keys must be strings")
            out[key] = _copy_plain_public(item, path=f"{path}.{key}")
        return out
    raise TypeError(f"{path} only accepts plain public values, got {type(value).__name__}")


def _validate_environment(environment: Mapping[str, Any] | None) -> dict[str, float]:
    if environment is None:
        return dict(SEALING_AIR)
    if not isinstance(environment, Mapping):
        raise TypeError("environment must be a mapping or None")
    if "temperature_c" not in environment or "relative_humidity" not in environment:
        raise ValueError("environment must define 'temperature_c' and 'relative_humidity'")
    temp = environment["temperature_c"]
    rh = environment["relative_humidity"]
    if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not isfinite(temp):
        raise ValueError(f"environment.temperature_c must be a finite real number, got {temp!r}")
    if isinstance(rh, bool) or not isinstance(rh, (int, float)) or not (isfinite(rh) and 0.0 <= rh <= 1.0):
        raise ValueError(f"environment.relative_humidity must be in [0, 1], got {rh!r}")
    return {"temperature_c": float(temp), "relative_humidity": float(rh)}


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


def _validate_kbf_logger_theta_config(
    specs: Mapping[str, Mapping[str, Any]] | Any | None,
    *,
    drifts: Mapping[str, tuple[str, str]] | None = None,
) -> None:
    """Validate declared static support for ``KBF_LOGGER_TEMP_OFFSET_THETA_KEY`` before commit."""
    if specs is None:
        return
    norm_specs, _ = extract_theta_specs(specs, drifts=drifts)
    offset_spec = norm_specs.get(KBF_LOGGER_TEMP_OFFSET_THETA_KEY)
    if offset_spec is None:
        return
    spec_lo, spec_hi = _spec_reachable_bounds(offset_spec)
    min_off, max_off = KBF_LOGGER_TEMP_OFFSET_BOUNDS
    if spec_lo < min_off - 1e-12 or spec_hi > max_off + 1e-12:
        raise ValueError(
            f"{KBF_LOGGER_TEMP_OFFSET_THETA_KEY!r} declared static support [{spec_lo}, {spec_hi}] "
            f"must lie within [{min_off}, {max_off}] degC"
        )


def _clamp_logger_temp_offset(raw_offset: float) -> tuple[float, float, bool]:
    """Map raw logger temperature offset to a finite value clamped into ``KBF_LOGGER_TEMP_OFFSET_BOUNDS``."""
    lo, hi = KBF_LOGGER_TEMP_OFFSET_BOUNDS
    raw = float(raw_offset)
    if isnan(raw):
        return 0.0, float("nan"), True
    if raw < lo:
        return lo, raw, True
    if raw > hi:
        return hi, raw, True
    return raw, raw, False


@dataclass(frozen=True)
class KBFStageAnchor:
    """First-integration static display anchor metadata for BINDER KBF 115.

    Certifies only one measured static display seating pose
    (``virtual_kbf_lower_shelf_center_v1``). Historical logical slots
    ``"1"`` .. ``"24"`` do not auto-generate physical grasp paths from this
    static display anchor, and no plate-arm gripper profile supports
    ``stability_vial``; handoff remains strictly manual or virtual with both
    doors fully open.
    """

    device_id: str = KBF_DEFAULT_DEVICE_ID
    anchor_id: str = KBF_STATIC_DISPLAY_ANCHOR_ID
    anchor_slot_id: str = KBF_DEFAULT_ANCHOR_SLOT_ID
    port_id: str = f"{KBF_DEFAULT_DEVICE_ID}.{KBF_DEFAULT_ANCHOR_SLOT_ID}"
    slot_kind: str = "incubator"
    anchor_scope: str = "measured_single_static_display_only"
    handoff_mode: str = "manual_or_virtual_only"
    device_model_path: str = KBF_INSPECTION_MODEL_PATH
    internal_meshes: tuple[str, ...] = KBF_INTERNAL_MESHES
    vial_model_path: str = STABILITY_VIAL_MODEL_PATH
    vial_root_node: str = STABILITY_VIAL_ROOT_NODE
    vial_dimensions_mm: tuple[float, float, float] = STABILITY_VIAL_DIMENSIONS_MM
    static_display_position_panel_m: tuple[float, float, float] = KBF_STATIC_DISPLAY_POSITION_PANEL_M
    physical_grasp_coordinates_m: tuple[float, float, float] | None = None
    physical_grasp_status: str = "no_vial_gripper_profile"
    supported_gripper_profiles: tuple[str, ...] = ()
    logical_slots_auto_grasp_generation: bool = False
    requires_both_doors_fully_open: bool = True
    automated_grasp_supported: bool = False
    requires_manual_position_confirmation: bool = True

    def __post_init__(self) -> None:
        _check_nonempty_str(self.device_id, name="device_id")
        _check_nonempty_str(self.anchor_id, name="anchor_id")
        _check_nonempty_str(self.anchor_slot_id, name="anchor_slot_id")
        if self.anchor_slot_id not in KBF_SLOT_IDS:
            raise ValueError(f"anchor_slot_id must be one of '1'..'24', got {self.anchor_slot_id!r}")
        _check_nonempty_str(self.port_id, name="port_id")
        if self.handoff_mode != "manual_or_virtual_only":
            raise ValueError("handoff_mode must remain 'manual_or_virtual_only' without a verified vial gripper")
        if self.physical_grasp_coordinates_m is not None:
            raise ValueError(
                "KBF physical grasp coordinates are unverified (no stability_vial gripper profile); "
                "do not supply physical_grasp_coordinates_m"
            )
        if self.supported_gripper_profiles:
            raise ValueError("supported_gripper_profiles must remain empty (existing plate arms reject stability_vial)")
        if self.logical_slots_auto_grasp_generation:
            raise ValueError("logical_slots_auto_grasp_generation must remain False for historical slots '1'..'24'")
        if not self.requires_both_doors_fully_open:
            raise ValueError("requires_both_doors_fully_open must remain True (both outer and glass doors must be 100% open)")
        if self.automated_grasp_supported:
            raise ValueError("automated_grasp_supported must remain False until a verified vial gripper lands")
        if not self.requires_manual_position_confirmation:
            raise ValueError("requires_manual_position_confirmation must remain True for KBF interior slots")

    def inspect(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "anchor_id": self.anchor_id,
            "anchor_slot": [self.device_id, self.anchor_slot_id],
            "port_id": self.port_id,
            "slot_kind": self.slot_kind,
            "anchor_scope": self.anchor_scope,
            "handoff_mode": self.handoff_mode,
            "device_model_path": self.device_model_path,
            "internal_meshes": list(self.internal_meshes),
            "vial_model_path": self.vial_model_path,
            "vial_root_node": self.vial_root_node,
            "vial_dimensions_mm": list(self.vial_dimensions_mm),
            "static_display_position_panel_m": list(self.static_display_position_panel_m),
            "physical_grasp_coordinates_m": None,
            "physical_grasp_status": self.physical_grasp_status,
            "supported_gripper_profiles": list(self.supported_gripper_profiles),
            "logical_slots_auto_grasp_generation": self.logical_slots_auto_grasp_generation,
            "requires_both_doors_fully_open": self.requires_both_doors_fully_open,
            "automated_grasp_supported": self.automated_grasp_supported,
            "requires_manual_position_confirmation": self.requires_manual_position_confirmation,
        }

    def panel_port_spec_dict(self, *, accepted_formats: Sequence[str] = KBF_INERT_FORMATS) -> dict[str, Any]:
        """Return a pure public dict compatible with ``panel_views.normalize_slot_port_map``."""
        return {
            "port_id": self.port_id,
            "device": self.device_id,
            "slot_kind": self.slot_kind,
            "native_mesh": False,
            "accepts": list(accepted_formats),
        }


@dataclass
class _KBFJobState:
    """Internal runtime state for one KBF equilibrate or run_program job."""

    job_id: str
    action: str
    started_us: int
    expected_finish_us: int
    duration_s: float
    settings: dict[str, Any]
    arguments: dict[str, Any]
    start_chamber: tuple[float, float]
    was_equilibrated: bool
    target_chamber: tuple[float, float] | None = None
    sections: tuple[dict[str, float], ...] = ()
    section_boundaries_us: tuple[int, ...] = ()
    section_index: int = 0
    disturbances: list[tuple[float, bool, tuple[float, float]]] = field(default_factory=list)
    fault_label: str | None = None
    status: str = "running"
    finished_us: int | None = None
    public_receipt: dict[str, Any] | None = None
    error: str | None = None


class WorldKBFAdapter:
    """Inert BINDER KBF 115 adapter implementing LabWorld device protocols.

    Implements ``DualView``, ``CarrierHost``, ``CarrierSlotGuard``,
    ``EventDrivenDevice``, and ``LifecycleControl`` without owning any
    ``Carrier``, ``Plate``, or ``Well`` objects.
    """

    KEY = KBF_ASSET_ID
    DEFAULT_ID = KBF_DEFAULT_DEVICE_ID
    CHEM_ID = KBF_CHEM_ID
    LABEL = KBF_LABEL
    SLOT_IDS = KBF_SLOT_IDS
    INERT_FORMATS = KBF_INERT_FORMATS

    def __init__(
        self,
        device_id: str = KBF_DEFAULT_DEVICE_ID,
        *,
        official_ops: bool = True,
        seed: Any = 0,
        environment: Mapping[str, Any] | None = None,
        accepted_formats: Sequence[str] = KBF_INERT_FORMATS,
        allow_microplate_96: bool = False,
        faults: Mapping[int, str] | None = None,
        anchor_slot_id: str = KBF_DEFAULT_ANCHOR_SLOT_ID,
        use_theta_logger: bool = False,
        world: LabWorld | None = None,
    ) -> None:
        self._device_id = _check_nonempty_str(device_id, name="device_id")
        if not isinstance(official_ops, bool):
            raise TypeError("official_ops must be a bool")
        if not isinstance(allow_microplate_96, bool):
            raise TypeError("allow_microplate_96 must be a bool")
        if not isinstance(use_theta_logger, bool):
            raise TypeError("use_theta_logger must be a bool")
        self._official_ops = official_ops
        self._allow_microplate_96 = allow_microplate_96
        self._use_theta_logger = use_theta_logger
        if use_theta_logger:
            self.THETA_SPECS = THETA_SPECS
        self._seed = seed
        self._environment = _validate_environment(environment)

        if isinstance(accepted_formats, (str, bytes)):
            raise TypeError("accepted_formats must be a sequence of format names")
        raw_formats = list(accepted_formats)
        if allow_microplate_96 and "microplate_96" not in raw_formats:
            raw_formats.append("microplate_96")
        normalized_formats = tuple(dict.fromkeys(_check_nonempty_str(fmt, name="accepted_format") for fmt in raw_formats))
        if not normalized_formats:
            raise ValueError("accepted_formats must contain at least one carrier format")
        allowed_pool = KBF_ALL_ALLOWED_FORMATS if allow_microplate_96 else KBF_INERT_FORMATS
        for fmt in normalized_formats:
            if fmt not in CARRIER_FORMATS:
                raise ValueError(f"Unknown carrier format {fmt!r}")
            if fmt not in allowed_pool:
                raise ValueError(
                    f"Phase 2 inert KBF adapter accepts only {allowed_pool}, got {fmt!r}"
                )
        self._accepted_formats = normalized_formats

        self._faults: dict[int, str] = {}
        if faults is not None:
            if not isinstance(faults, Mapping):
                raise TypeError("faults must be a mapping of job_index -> fault_label or None")
            for idx, label in faults.items():
                if isinstance(idx, bool) or not isinstance(idx, int) or idx < 1:
                    raise ValueError(f"fault key must be a positive int job index, got {idx!r}")
                self._faults[idx] = _check_nonempty_str(label, name="fault_label")

        self._stage_anchor = KBFStageAnchor(
            device_id=self._device_id,
            anchor_slot_id=anchor_slot_id,
            port_id=f"{self._device_id}.{anchor_slot_id}",
            device_model_path=KBF_INSPECTION_MODEL_PATH if official_ops else KBF_DEFAULT_MODEL_PATH,
        )

        self._capabilities: dict[str, SlotCapability] = {
            slot_id: SlotCapability(
                slot_id=slot_id,
                accepted_formats=self._accepted_formats,
                allow_while_running=True,
                allow_unload_while_faulted=True,
                require_access_open=self._official_ops,
                access_field="door_open",
                description=f"BINDER KBF 115 numbered shelf slot {slot_id} (manual placement; 3D grasp unverified)",
            )
            for slot_id in KBF_SLOT_IDS
        }
        self._positions: dict[str, str | None] = {slot_id: None for slot_id in KBF_SLOT_IDS}
        self._armed_unconfirmed_slots: set[str] = set()
        self._unconfirmed_slots: set[str] = set()

        self._state: DeviceState = "idle"
        self._chamber: tuple[float, float] = (25.0, 0.60)
        self._outer_door_open_fraction: float = 0.0
        self._glass_door_open_fraction: float = 0.0
        self._equilibrated: bool = True
        self._condensation_events: int = 0
        self._settings: dict[str, Any] = {}
        self._rng = Random(f"{self._seed}:{self._device_id}:noise")

        self._job_count: int = 0
        self._active_job_id: str | None = None
        self._jobs: dict[str, _KBFJobState] = {}
        self._last_step_s: float = 0.0
        self._world: LabWorld | None = None

        if world is not None:
            self.attach(world)

    # ------------------------------------------------------------------ world binding & static metadata

    @property
    def id(self) -> str:
        return self._device_id

    @property
    def device_id(self) -> str:
        return self._device_id

    @property
    def official_ops(self) -> bool:
        return self._official_ops

    @property
    def state(self) -> DeviceState:
        return self._state

    @property
    def outer_door_open_fraction(self) -> float:
        return self._outer_door_open_fraction

    @property
    def glass_door_open_fraction(self) -> float:
        return self._glass_door_open_fraction

    @property
    def doors_fully_open(self) -> bool:
        return self._outer_door_open_fraction >= 1.0 and self._glass_door_open_fraction >= 1.0

    @property
    def doors_fully_closed(self) -> bool:
        return self._outer_door_open_fraction <= 0.0 and self._glass_door_open_fraction <= 0.0

    @property
    def door_open(self) -> bool:
        """True only when both outer and inner glass doors are 100% open for vial handoff."""
        return self.doors_fully_open

    @property
    def equilibrated(self) -> bool:
        return self._equilibrated

    @property
    def active_job_id(self) -> str | None:
        return self._active_job_id

    @property
    def world(self) -> LabWorld | None:
        return self._world

    @property
    def stage_anchor(self) -> KBFStageAnchor:
        return self._stage_anchor

    @property
    def positions(self) -> Mapping[str, str | None]:
        """Observable public slot occupancy (omits slots awaiting manual physical confirmation)."""
        return MappingProxyType(
            {
                slot_id: self._positions[slot_id]
                for slot_id in KBF_SLOT_IDS
                if slot_id not in self._unconfirmed_slots
            }
        )

    @classmethod
    def register_in(
        cls,
        world: LabWorld,
        device_id: str = KBF_DEFAULT_DEVICE_ID,
        *,
        theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        theta_overrides: Mapping[str, Any] | None = None,
        theta_faults: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> "WorldKBFAdapter":
        """Create a ``WorldKBFAdapter``, validate static logger theta support, and register it on ``world``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        adapter = cls(device_id, world=None, **kwargs)
        adapter.attach(
            world,
            theta_specs=theta_specs,
            theta_drifts=theta_drifts,
            theta_overrides=theta_overrides,
            theta_faults=theta_faults,
        )
        return adapter

    def attach(
        self,
        world: LabWorld,
        *,
        theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
        theta_drifts: Mapping[str, tuple[str, str]] | None = None,
        theta_overrides: Mapping[str, Any] | None = None,
        theta_faults: Mapping[str, Any] | None = None,
    ) -> tuple[tuple[str, str], ...]:
        """Register this adapter on ``world`` and bind it for clock and deadline operations."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if self._world is not None and self._world is not world:
            raise KBFAdapterError(
                "CommandRejected",
                f"KBF adapter {self._device_id!r} is already attached to world {self._world.world_id!r}",
                "create a dedicated WorldKBFAdapter instance per LabWorld",
            )
        effective_specs = theta_specs if theta_specs is not None else getattr(self, "THETA_SPECS", None)
        _validate_kbf_logger_theta_config(effective_specs, drifts=theta_drifts)
        slot_keys = world.register_device(
            self._device_id,
            self,
            theta_specs=theta_specs,
            theta_drifts=theta_drifts,
            theta_overrides=theta_overrides,
            faults=theta_faults,
        )
        self._world = world
        self._last_step_s = world.time_s
        return slot_keys

    def bind_world(self, world: LabWorld) -> None:
        """Bind an adapter that was already registered via ``world.register_device``."""
        if not isinstance(world, LabWorld):
            raise TypeError(f"world must be a LabWorld instance, got {type(world).__name__}")
        if not world.has_device(self._device_id) or world.get_device(self._device_id) is not self:
            raise KBFAdapterError(
                "CommandRejected",
                f"KBF adapter {self._device_id!r} is not registered on world {world.world_id!r}",
                "call adapter.attach(world) or world.register_device(device_id, adapter) first",
            )
        if self._world is not None and self._world is not world:
            raise KBFAdapterError(
                "CommandRejected",
                f"KBF adapter {self._device_id!r} is already bound to another LabWorld",
                "use a separate adapter instance per world",
            )
        self._world = world
        self._last_step_s = world.time_s

    def _require_world(self) -> LabWorld:
        if self._world is None:
            raise KBFAdapterError(
                "CommandRejected",
                f"KBF adapter {self._device_id!r} is not attached to a LabWorld",
                "call adapter.attach(world) before running chamber operations",
            )
        if not self._world.has_device(self._device_id) or self._world.get_device(self._device_id) is not self:
            raise KBFAdapterError(
                "CommandRejected",
                f"KBF adapter {self._device_id!r} is not registered on world {self._world.world_id!r}",
                "register this adapter on the world before running chamber operations",
            )
        return self._world

    def _bound_instrument_theta(self) -> Any | None:
        """Return this exact registered adapter's instrument ``Theta``, never another object's."""
        if self._world is None:
            return None
        if not self._world.has_device(self._device_id):
            return None
        if self._world.get_device(self._device_id) is not self:
            return None
        return self._world.device_theta(self._device_id)

    def _has_logger_theta(self) -> bool:
        inst_theta = self._bound_instrument_theta()
        return inst_theta is not None and KBF_LOGGER_TEMP_OFFSET_THETA_KEY in inst_theta.draws

    def _resolve_logger_temp_offset_details(
        self, *, time_s: float | None = None
    ) -> tuple[float, dict[str, Any] | None]:
        """Resolve bounded logger temperature offset without altering default or unregistered paths."""
        if not self._has_logger_theta():
            return 0.0, None
        assert self._world is not None
        eval_s = self._world.time_s if time_s is None else float(time_s)
        raw_offset = float(
            self._world.device_theta_value(
                self._device_id, KBF_LOGGER_TEMP_OFFSET_THETA_KEY, time_s=eval_s
            )
        )
        eff_offset, raw_val, clamped = _clamp_logger_temp_offset(raw_offset)
        projection: dict[str, Any] = {
            "parameter": KBF_LOGGER_TEMP_OFFSET_THETA_KEY,
            "time_s": eval_s,
            "raw_offset_c": raw_val,
            "effective_offset_c": eff_offset,
            "bounds_c": [KBF_LOGGER_TEMP_OFFSET_BOUNDS[0], KBF_LOGGER_TEMP_OFFSET_BOUNDS[1]],
            "clamped": clamped,
        }
        return eff_offset, projection

    def panel_stage_anchor_map(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Return the measured first-integration static display anchor slot-to-port entry."""
        return {
            (self._device_id, self._stage_anchor.anchor_slot_id): self._stage_anchor.panel_port_spec_dict(
                accepted_formats=self._accepted_formats
            )
        }

    # ------------------------------------------------------------------ manual confirmation & grasp guard

    def attempt_automated_grasp(
        self,
        slot_id: str,
        carrier_id: str,
        *,
        gripper_profile: str | None = None,
    ) -> None:
        """Always refuse automated physical grasping into KBF interior slots."""
        self._require_slot_capability(slot_id)
        _check_nonempty_str(carrier_id, name="carrier_id")
        if gripper_profile is not None:
            _check_nonempty_str(gripper_profile, name="gripper_profile")
        profile_note = f" (gripper_profile={gripper_profile!r})" if gripper_profile is not None else ""
        raise KBFAdapterError(
            "CommandRejected",
            f"Automated physical grasp into {self._device_id}.{slot_id}{profile_note} is disabled: "
            "no robot arm or gripper profile supports stability_vial (existing plate arms accept only microplate_96)",
            "use manual or virtual handoff with both doors fully open and confirm position via LabWorld.confirm_carrier_slot",
        )

    def physical_grasp_path(self, slot_id: str) -> None:
        """Always refuse generating a physical robot grasp path from historical logical slots."""
        self._require_slot_capability(slot_id)
        raise KBFAdapterError(
            "CommandRejected",
            f"Historical logical slot {self._device_id}.{slot_id} cannot auto-generate a physical grasp path: "
            f"anchor {self._stage_anchor.anchor_id!r} certifies one static display pose only",
            "retain manual or virtual position confirmation until a verified vial gripper and multi-slot kinematics land",
        )

    def arm_unconfirmed_placement(self, slot_id: str) -> None:
        """Require manual physical confirmation on the next placement into ``slot_id``.

        Models an unverified physical placement whose seating must be confirmed
        manually before ``LabWorld`` releases candidate slot locks.
        """
        self._require_slot_capability(slot_id)
        self._armed_unconfirmed_slots.add(slot_id)

    def confirm_manual_slot_observation(self, slot_id: str, *, present: bool = True) -> str | None:
        """Restore physical slot observation after manual inspection of an unconfirmed placement.

        When ``present=True``, confirms that the physically seated carrier is
        present at ``slot_id``; when ``present=False``, records that ``slot_id``
        was inspected and verified empty so ``LabWorld.confirm_carrier_slot`` can
        safely reconcile the carrier back to its source slot.
        """
        self._require_slot_capability(slot_id)
        if not isinstance(present, bool):
            raise TypeError("present must be a bool")
        self._armed_unconfirmed_slots.discard(slot_id)
        self._unconfirmed_slots.discard(slot_id)
        if not present:
            self._positions[slot_id] = None
        return self._positions[slot_id]

    # ------------------------------------------------------------------ CarrierHost & CarrierSlotGuard

    def position_names(self) -> tuple[str, ...]:
        return KBF_SLOT_IDS

    def slot_capabilities(self) -> tuple[SlotCapability, ...]:
        return tuple(self._capabilities[slot_id] for slot_id in KBF_SLOT_IDS)

    def loading_while_running(self) -> bool:
        """Public permission matching ``ClimateChamber.loading_while_running()``."""
        return True

    def _require_slot_capability(self, slot_id: str) -> SlotCapability:
        if not isinstance(slot_id, str) or slot_id not in self._capabilities:
            raise KBFAdapterError(
                "PositionUnknown",
                f"{self._device_id} has no slot {slot_id!r}",
                "use a numbered slot string from '1' to '24'",
            )
        return self._capabilities[slot_id]

    def _public_guard_view(self) -> dict[str, Any]:
        view: dict[str, Any] = {"state": self._state}
        if self._official_ops:
            view["door_open"] = self.doors_fully_open
        return view

    def check_load(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        if self._positions[slot_id] is not None:
            raise KBFAdapterError(
                "PositionOccupied",
                f"{self._device_id}.{slot_id} already holds carrier {self._positions[slot_id]}",
                "unload the current carrier first",
            )
        check_station_load_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def check_unload(self, slot_id: str, carrier: CarrierDescriptor) -> None:
        cap = self._require_slot_capability(slot_id)
        occupant = self._positions[slot_id]
        if occupant is None:
            raise KBFAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} is empty",
                "specify an occupied KBF slot",
            )
        if occupant != carrier.carrier_id:
            raise KBFAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{slot_id} holds {occupant}, not {carrier.carrier_id}",
                "refresh carrier location before unloading",
            )
        check_station_unload_guard(self._device_id, cap, self._public_guard_view(), carrier)

    def place(self, position: str, carrier: CarrierDescriptor | Carrier) -> str:
        """Seat a carrier ID into ``position`` without retaining any Plate/Well reference."""
        self._require_slot_capability(position)
        if isinstance(carrier, Carrier):
            descriptor = CarrierDescriptor.from_carrier(carrier)
        elif isinstance(carrier, CarrierDescriptor):
            descriptor = carrier
        else:
            raise TypeError("carrier must be a CarrierDescriptor or labware.Carrier")
        self.check_load(position, descriptor)
        self._positions[position] = descriptor.carrier_id
        if position in self._armed_unconfirmed_slots:
            self._armed_unconfirmed_slots.discard(position)
            self._unconfirmed_slots.add(position)
            raise KBFAdapterError(
                "CommandRejected",
                f"Placement of {descriptor.carrier_id} into {self._device_id}.{position} is unconfirmed",
                "inspect the shelf manually, confirm observation, and call LabWorld.confirm_carrier_slot",
            )
        return descriptor.carrier_id

    def remove(self, position: str) -> str:
        """Remove and return the carrier ID seated at ``position``."""
        self._require_slot_capability(position)
        occupant = self._positions[position]
        if occupant is None:
            raise KBFAdapterError(
                "CarrierMissing",
                f"{self._device_id}.{position} is empty",
                "specify an occupied KBF slot",
            )
        if self._world is not None and self._world.has_carrier(occupant):
            descriptor = CarrierDescriptor.from_carrier(self._world.get_carrier(occupant))
        else:
            descriptor = CarrierDescriptor(
                carrier_id=occupant,
                format=self._accepted_formats[0],
                category="vial",
                label="",
                sealed=True,
                well_count=1,
                well_capacity_ul=20000.0,
                well_area_mm2=50.0,
                well_names=("A1",),
            )
        self.check_unload(position, descriptor)
        self._positions[position] = None
        return occupant

    # ------------------------------------------------------------------ Conditions for UnifiedLabClock

    def slot_conditions(self, slot_id: str) -> Conditions:
        """Return current chamber air Conditions for ``UnifiedLabClock`` integration."""
        self._require_slot_capability(slot_id)
        temperature, humidity = self._chamber
        return Conditions(temperature_c=temperature, relative_humidity=humidity)

    # ------------------------------------------------------------------ Settings & door controls

    def _active_setting_specs(self) -> dict[str, Any]:
        if self._official_ops:
            return ClimateChamber.SETTINGS | ClimateChamber.OFFICIAL_OPS_SETTINGS
        return dict(ClimateChamber.SETTINGS)

    def resolve_settings(self, given: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Validate and merge KBF settings against ``ClimateChamber`` specifications."""
        raw = {} if given is None else given
        if not isinstance(raw, Mapping):
            raise KBFAdapterError("InvalidParameter", "settings must be a mapping", "pass {} or named settings")
        specs = self._active_setting_specs()
        unknown = sorted(set(raw) - set(specs))
        if unknown:
            raise KBFAdapterError(
                "InvalidParameter",
                f"unknown setting {unknown[0]!r}",
                f"use only {', '.join(specs)}",
            )
        out = {name: deepcopy(item.get("default")) for name, item in specs.items()}
        out.update(self._settings)
        try:
            for name, value in raw.items():
                out[name] = _check_physchem_spec(name, specs[name], value, ClimateChamber.POSITIONS)
        except dc.ValidationError as exc:
            msg, fix = _validation_error_parts(exc)
            raise KBFAdapterError("InvalidParameter", msg, fix) from None
        if out["humidity_control"] and out["temperature"] < 10.0:
            raise KBFAdapterError(
                "InvalidParameter",
                "humidity control needs at least 10 °C",
                "raise the temperature or switch humidity_control off",
            )
        return out

    def _fixed_chamber(self, settings: Mapping[str, Any] | None = None) -> tuple[float, float]:
        resolved = self.resolve_settings({}) if settings is None else settings
        temp = float(resolved["temperature"])
        if resolved["humidity_control"]:
            return temp, float(resolved["humidity"]) / 100.0
        air_t = self._environment["temperature_c"]
        air_rh = self._environment["relative_humidity"]
        vapour = saturation_pressure_pa(air_t) * air_rh
        return temp, min(1.0, vapour / saturation_pressure_pa(temp))

    def set_parameters(self, given: Mapping[str, Any]) -> dict[str, Any]:
        """Update fixed-value chamber settings (refused while running with zero side effects)."""
        if self._active_job_id is not None:
            raise KBFAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running {self._active_job_id}",
                f"wait for {self._active_job_id} or cancel it, then change settings",
            )
        if not isinstance(given, Mapping):
            raise KBFAdapterError("InvalidParameter", "settings must be a mapping", "pass named KBF settings")
        merged = self.resolve_settings({**self._settings, **given})
        if (
            self._world is not None
            and self._world.has_device(self._device_id)
            and self._world.get_device(self._device_id) is self
        ):
            self._world.notify_condition_change(self._device_id)
        for name in given:
            self._settings[name] = deepcopy(merged[name])
        if not self._official_ops:
            self._chamber = self._fixed_chamber(merged)
        elif self.doors_fully_closed and self._equilibrated:
            target = self._fixed_chamber(merged)
            prev_t, prev_rh = self._chamber
            if abs(target[0] - prev_t) > 1e-6 or abs(target[1] - prev_rh) > 1e-6:
                self._equilibrated = False
            self._chamber = target
        return deepcopy(self._settings)

    def _disturb_toward_ambient(self) -> None:
        temp, rh = self._chamber
        air_t = self._environment["temperature_c"]
        air_rh = self._environment["relative_humidity"]
        self._chamber = (
            round(temp + KBF_DOOR_AIR_MIX * (air_t - temp), 3),
            min(1.0, max(0.0, rh + KBF_DOOR_AIR_MIX * (air_rh - rh))),
        )

    def set_door_fractions(
        self,
        *,
        outer_open_fraction: float,
        glass_open_fraction: float,
    ) -> dict[str, Any]:
        """Set explicit outer and inner glass door opening fractions in ``[0.0, 1.0]``.

        Handoff requires both doors at ``1.0`` (100% open); starting chamber jobs
        requires both doors at ``0.0`` (fully closed). Partial or single-door
        openings keep handoff blocked (``DoorClosed``) and job starts blocked
        (``DoorOpen``).
        """
        if not self._official_ops:
            raise KBFAdapterError(
                "CommandRejected",
                f"{self._device_id} does not expose door control when official_ops=False",
                "construct WorldKBFAdapter with official_ops=True",
            )
        for name, val in (
            ("outer_open_fraction", outer_open_fraction),
            ("glass_open_fraction", glass_open_fraction),
        ):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not (isfinite(val) and 0.0 <= val <= 1.0):
                raise KBFAdapterError(
                    "InvalidParameter",
                    f"{name} must be a finite number in [0.0, 1.0], got {val!r}",
                    "pass a fraction between 0.0 (closed) and 1.0 (fully open)",
                )
        world = self._require_world()
        was_closed = self.doors_fully_closed
        world.notify_condition_change(self._device_id)
        self._outer_door_open_fraction = float(outer_open_fraction)
        self._glass_door_open_fraction = float(glass_open_fraction)
        if not self.doors_fully_closed:
            self._equilibrated = False
            if was_closed:
                self._disturb_toward_ambient()
            if self._active_job_id is not None:
                self._jobs[self._active_job_id].disturbances.append((world.time_s, True, self._chamber))
        elif self._active_job_id is not None:
            self._jobs[self._active_job_id].disturbances.append((world.time_s, False, self._chamber))
        return {
            "device_id": self._device_id,
            "action": "set_door_fractions",
            "time_s": world.time_s,
            "time_us": world.time_us,
            **self._extra_public_state(),
        }

    def open_door(self) -> dict[str, Any]:
        """Fully open both outer and inner glass doors (100%) and advance actuation time."""
        if not self._official_ops:
            raise KBFAdapterError(
                "CommandRejected",
                f"{self._device_id} does not expose door control when official_ops=False",
                "construct WorldKBFAdapter with official_ops=True",
            )
        world = self._require_world()
        world.notify_condition_change(self._device_id)
        self._outer_door_open_fraction = 1.0
        self._glass_door_open_fraction = 1.0
        self._equilibrated = False
        self._disturb_toward_ambient()
        if self._active_job_id is not None:
            self._jobs[self._active_job_id].disturbances.append((world.time_s, True, self._chamber))
        world.advance_by(KBF_DOOR_ACTUATION_S)
        return {
            "device_id": self._device_id,
            "action": "open_door",
            "time_s": world.time_s,
            "time_us": world.time_us,
            **self._extra_public_state(),
        }

    def close_door(self) -> dict[str, Any]:
        """Fully close both inner glass and outer doors (0%) and advance actuation time."""
        if not self._official_ops:
            raise KBFAdapterError(
                "CommandRejected",
                f"{self._device_id} does not expose door control when official_ops=False",
                "construct WorldKBFAdapter with official_ops=True",
            )
        world = self._require_world()
        world.notify_condition_change(self._device_id)
        self._outer_door_open_fraction = 0.0
        self._glass_door_open_fraction = 0.0
        if self._active_job_id is not None:
            self._jobs[self._active_job_id].disturbances.append((world.time_s, False, self._chamber))
        world.advance_by(KBF_DOOR_ACTUATION_S)
        return {
            "device_id": self._device_id,
            "action": "close_door",
            "time_s": world.time_s,
            "time_us": world.time_us,
            **self._extra_public_state(),
        }

    # ------------------------------------------------------------------ Job scheduling & lifecycle

    def _precheck_start_job(self) -> LabWorld:
        world = self._require_world()
        if self._state == "faulted":
            raise KBFAdapterError("DeviceFaulted", f"{self._device_id} is faulted", "call recover() first")
        if self._active_job_id is not None:
            raise KBFAdapterError(
                "DeviceBusy",
                f"{self._device_id} is running {self._active_job_id}",
                "wait for the active job to finish or cancel it first",
            )
        if self._official_ops and not self.doors_fully_closed:
            raise KBFAdapterError(
                "DoorOpen",
                f"{self._device_id} chamber doors are not fully closed; close both outer and glass doors before starting a chamber job",
                "call close_door() first",
            )
        return world

    def equilibrate(
        self,
        *,
        duration_s: float | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Schedule a public equilibration job to recover chamber temperature and humidity."""
        if not self._official_ops:
            raise KBFAdapterError(
                "CommandRejected",
                f"{self._device_id} does not expose equilibrate when official_ops=False",
                "construct WorldKBFAdapter with official_ops=True",
            )
        world = self._precheck_start_job()
        resolved = self.resolve_settings(settings)
        if duration_s is not None:
            spec_dur = ClimateChamber.OFFICIAL_OPS_COMMANDS["equilibrate"]["arguments"]["duration_s"]
            try:
                checked_duration = float(_check_physchem_spec("duration_s", spec_dur, duration_s))
            except dc.ValidationError as exc:
                msg, fix = _validation_error_parts(exc)
                raise KBFAdapterError("InvalidParameter", msg, fix) from None
            args_payload: dict[str, Any] = {"duration_s": checked_duration}
        else:
            checked_duration = float(KBF_EQUILIBRATE_S[resolved["door_recovery_mode"]])
            args_payload = {}

        next_index = self._job_count + 1
        job_id = f"{self._device_id}/equilibrate-{next_index}"
        started_us = world.time_us
        duration_us = seconds_to_us(checked_duration, name="duration_s")
        expected_finish_us = check_monotonic_time_us(
            started_us, started_us + duration_us, name="expected_finish_us"
        )
        target_chamber = self._fixed_chamber(resolved)
        world.notify_condition_change(self._device_id)

        job_state = _KBFJobState(
            job_id=job_id,
            action="equilibrate",
            started_us=started_us,
            expected_finish_us=expected_finish_us,
            duration_s=checked_duration,
            settings=deepcopy(resolved),
            arguments=deepcopy(args_payload),
            start_chamber=self._chamber,
            was_equilibrated=self._equilibrated,
            target_chamber=target_chamber,
            fault_label=self._faults.get(next_index),
        )

        self._job_count = next_index
        self._jobs[job_id] = job_state
        self._active_job_id = job_id
        self._state = "running"
        try:
            world.admit_device_job(
                job_id,
                self._device_id,
                on_settle=self._on_job_settle,
                metadata={
                    "action": "equilibrate",
                    "duration_s": checked_duration,
                    "expected_finish_s": us_to_seconds(expected_finish_us),
                },
            )
        except Exception:
            self._job_count -= 1
            self._jobs.pop(job_id, None)
            self._active_job_id = None
            self._state = "idle"
            raise

        return self._acceptance_receipt(job_state)

    def run_program(
        self,
        sections: Sequence[Mapping[str, Any]],
        *,
        settings: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Schedule a public timed climate program on ``LabWorld``'s deadline scheduler."""
        world = self._precheck_start_job()
        resolved = self.resolve_settings(settings)
        sections_spec = ClimateChamber.COMMANDS["run_program"]["arguments"]["sections"]
        if not isinstance(sections, Sequence) or isinstance(sections, (str, bytes)):
            raise KBFAdapterError(
                "InvalidParameter",
                "sections must be a list of section objects",
                "pass a non-empty list of {duration, temperature, humidity} objects",
            )
        plain_sections = [dict(item) if isinstance(item, Mapping) else item for item in sections]
        try:
            checked_sections = _check_physchem_spec("sections", sections_spec, plain_sections)
        except dc.ValidationError as exc:
            msg, fix = _validation_error_parts(exc)
            raise KBFAdapterError("InvalidParameter", msg, fix) from None

        next_index = self._job_count + 1
        job_id = f"{self._device_id}/run_program-{next_index}"
        started_us = world.time_us
        boundaries_us: list[int] = []
        cursor_us = started_us
        total_duration_s = 0.0
        normalized_sections: list[dict[str, float]] = []
        for sec in checked_sections:
            dur_s = float(sec["duration"])
            temp_c = float(sec["temperature"])
            rh_pct = float(sec["humidity"])
            total_duration_s += dur_s
            cursor_us = check_monotonic_time_us(
                cursor_us,
                cursor_us + seconds_to_us(dur_s, name="section.duration"),
                name="section_boundary_us",
            )
            boundaries_us.append(cursor_us)
            normalized_sections.append({"duration": dur_s, "temperature": temp_c, "humidity": rh_pct})
        expected_finish_us = boundaries_us[-1]
        world.notify_condition_change(self._device_id)

        job_state = _KBFJobState(
            job_id=job_id,
            action="run_program",
            started_us=started_us,
            expected_finish_us=expected_finish_us,
            duration_s=total_duration_s,
            settings=deepcopy(resolved),
            arguments={"sections": deepcopy(normalized_sections)},
            start_chamber=self._chamber,
            was_equilibrated=self._equilibrated,
            sections=tuple(normalized_sections),
            section_boundaries_us=tuple(boundaries_us),
            section_index=0,
            fault_label=self._faults.get(next_index),
        )

        # Register the main public job with private parent-bound section transitions (zero public phase IDs).
        phase_specs: tuple[tuple[int, Callable[[DeadlineJob, int], object]], ...] = tuple(
            (
                boundaries_us[next_section_index - 1],
                self._make_section_boundary_callback(
                    world,
                    job_state,
                    next_section_index=next_section_index,
                ),
            )
            for next_section_index in range(1, len(normalized_sections))
        )
        prev_chamber = self._chamber
        self._job_count = next_index
        self._jobs[job_id] = job_state
        self._active_job_id = job_id
        self._state = "running"
        try:
            world.admit_device_job(
                job_id,
                self._device_id,
                on_settle=self._on_job_settle,
                metadata={
                    "action": "run_program",
                    "section_count": len(normalized_sections),
                    "duration_s": total_duration_s,
                    "expected_finish_s": us_to_seconds(expected_finish_us),
                },
                phases=phase_specs or None,
            )
        except Exception:
            self._job_count -= 1
            self._jobs.pop(job_id, None)
            self._active_job_id = None
            self._state = "idle"
            self._chamber = prev_chamber
            raise

        if not self._official_ops or self.doors_fully_closed:
            sec0 = normalized_sections[0]
            self._chamber = (sec0["temperature"], sec0["humidity"] / 100.0)

        return self._acceptance_receipt(job_state)

    def _make_section_boundary_callback(
        self,
        world: LabWorld,
        job_state: _KBFJobState,
        *,
        next_section_index: int,
    ) -> Callable[[DeadlineJob, int], None]:
        def _on_section_boundary(_job: DeadlineJob, _phase_us: int) -> None:
            if self._active_job_id != job_state.job_id or job_state.status != "running":
                return None
            world.notify_condition_change(self._device_id)
            job_state.section_index = next_section_index
            if not self._official_ops or self.doors_fully_closed:
                sec = job_state.sections[next_section_index]
                self._chamber = (sec["temperature"], sec["humidity"] / 100.0)
            return None

        return _on_section_boundary

    # ------------------------------------------------------------------ EventDrivenDevice (S18)

    def next_deadline_s(self) -> float | None:
        """Return only the active job's public planned finish deadline (never hidden faults)."""
        if self._active_job_id is None:
            return None
        job_state = self._jobs[self._active_job_id]
        if job_state.status != "running":
            return None
        return us_to_seconds(job_state.expected_finish_us)

    def step_to(self, time_s: float) -> None:
        """Advance monotonically to ``time_s`` (called by ``LabWorld`` scheduler at due deadline)."""
        checked = check_monotonic_time(self._last_step_s, time_s, name="time_s")
        self._last_step_s = checked

    def _on_job_settle(self, job: DeadlineJob, due_us: int) -> SettlementOutcome:
        world = self._require_world()
        job_state = self._jobs[job.job_id]
        if job_state.fault_label is not None:
            world.notify_condition_change(self._device_id)
            receipt = self._finalize_job(world, job_state, finish_us=due_us, status="failed", error="instrument_fault")
            return SettlementOutcome(status="failed", result=receipt)
        world.notify_condition_change(self._device_id)
        receipt = self._finalize_job(world, job_state, finish_us=due_us, status="completed", error=None)
        return SettlementOutcome(status="completed", result=receipt)

    # ------------------------------------------------------------------ LifecycleControl (S14)

    def cancel(self, job_id: str | None = None) -> dict[str, Any]:
        """Cancel the active KBF job at current world time and return a complete S2-safe receipt."""
        world = self._require_world()
        target_id = self._active_job_id if job_id is None else _check_nonempty_str(job_id, name="job_id")
        if target_id is None:
            raise KBFAdapterError("NoActiveJob", f"{self._device_id} has no running job", "nothing to cancel")
        if target_id not in self._jobs:
            raise KBFAdapterError(
                "CommandRejected",
                f"Unknown KBF job {target_id!r}",
                "pass an active or historical KBF job_id",
            )
        job_state = self._jobs[target_id]
        if job_state.status != "running":
            event: SettlementEvent = world.cancel_job(target_id, status="cancelled", allow_terminal=True)
            assert job_state.public_receipt is not None
            receipt = deepcopy(job_state.public_receipt)
            receipt["applied"] = event.applied
            receipt["duplicate"] = event.duplicate
            receipt["stale"] = event.stale
            return receipt

        def _on_cancel(_job: DeadlineJob, now_us: int) -> dict[str, Any]:
            world.notify_condition_change(self._device_id)
            return self._finalize_job(world, job_state, finish_us=now_us, status="cancelled", error=None)

        event = world.cancel_job(target_id, status="cancelled", on_cancel=_on_cancel)
        assert isinstance(event.result, Mapping)
        return deepcopy(dict(event.result))

    def recover(self) -> dict[str, Any]:
        """Reset a faulted KBF chamber to idle."""
        if self._state != "faulted":
            raise KBFAdapterError(
                "CommandRejected",
                f"{self._device_id} is not faulted",
                "recover only a faulted device",
            )
        self._state = "idle"
        return {
            "device_id": self._device_id,
            "action": "recover",
            "state": self._state,
        }

    # ------------------------------------------------------------------ Chamber settlement math (ClimateChamber parity)

    def _noise(self, sd: float) -> float:
        return self._rng.gauss(0.0, sd) if sd > 0 else 0.0

    def _acceptance_receipt(self, job_state: _KBFJobState) -> dict[str, Any]:
        return {
            "job_id": job_state.job_id,
            "device_id": self._device_id,
            "action": job_state.action,
            "status": "running",
            "started_s": us_to_seconds(job_state.started_us),
            "expected_finish_s": us_to_seconds(job_state.expected_finish_us),
            "started_us": job_state.started_us,
            "expected_finish_us": job_state.expected_finish_us,
        }

    def _finalize_job(
        self,
        world: LabWorld,
        job_state: _KBFJobState,
        *,
        finish_us: int,
        status: str,
        error: str | None,
    ) -> dict[str, Any]:
        started_s = us_to_seconds(job_state.started_us)
        finished_s = us_to_seconds(finish_us)
        elapsed_s = max(0.0, us_to_seconds(finish_us - job_state.started_us))
        is_error = error is not None

        if job_state.action == "equilibrate":
            result_fields = self._settle_equilibrate(job_state, started_s=started_s, elapsed_s=elapsed_s, is_error=is_error)
        else:
            result_fields = self._settle_run_program(job_state, started_s=started_s, elapsed_s=elapsed_s, is_error=is_error)

        job_state.status = status
        job_state.finished_us = finish_us
        job_state.error = error
        self._active_job_id = None
        self._state = "faulted" if status == "failed" else "idle"
        self._last_step_s = max(self._last_step_s, finished_s)

        receipt: dict[str, Any] = {
            "job_id": job_state.job_id,
            "device_id": self._device_id,
            "action": job_state.action,
            "status": status,
            "started_s": started_s,
            "expected_finish_s": us_to_seconds(job_state.expected_finish_us),
            "finished_s": round(finished_s, 6),
            "started_us": job_state.started_us,
            "expected_finish_us": job_state.expected_finish_us,
            "finished_us": finish_us,
        }
        if error is not None:
            receipt["error"] = error
        if result_fields is not None:
            receipt.update(result_fields)
        job_state.public_receipt = _copy_plain_public(receipt, path=f"kbf.{job_state.job_id}.receipt")
        return deepcopy(job_state.public_receipt)

    def _settle_equilibrate(
        self,
        job_state: _KBFJobState,
        *,
        started_s: float,
        elapsed_s: float,
        is_error: bool,
    ) -> dict[str, Any] | None:
        duration = max(job_state.duration_s, 1e-9)
        frac = min(1.0, max(0.0, elapsed_s / duration))
        t0, rh0 = job_state.start_chamber
        assert job_state.target_chamber is not None
        tt, rht = job_state.target_chamber
        settings = job_state.settings
        disturbances = job_state.disturbances

        if disturbances:
            end_t = started_s + max(0.0, elapsed_s)
            tau = max(KBF_RECOVERY_TAU_S[settings["door_recovery_mode"]], 1.0)
            air_t = self._environment["temperature_c"]
            air_rh = self._environment["relative_humidity"]
            cur_t, cur_rh = t0, rh0
            cur_time, opened, had_dist = started_s, False, False

            def _step_seg(dt: float) -> None:
                nonlocal cur_t, cur_rh
                if dt <= 0.0:
                    return
                if opened:
                    blend = 1.0 - exp(-dt / tau)
                    cur_t += (air_t - cur_t) * blend
                    cur_rh += (air_rh - cur_rh) * blend
                elif had_dist:
                    blend = 1.0 - exp(-dt / tau)
                    cur_t += (tt - cur_t) * blend
                    cur_rh += (rht - cur_rh) * blend
                else:
                    f0 = min(1.0, max(0.0, (cur_time - started_s) / duration))
                    f1 = min(1.0, max(0.0, (cur_time + dt - started_s) / duration))
                    if f1 > f0:
                        rem = max(1.0 - f0, 1e-9)
                        step_f = min(1.0, (f1 - f0) / rem)
                        cur_t += (tt - cur_t) * step_f
                        cur_rh += (rht - cur_rh) * step_f

            for ev_t, ev_open, _ev_chamber in disturbances:
                if ev_t > end_t + 1e-9:
                    break
                _step_seg(min(ev_t, end_t) - cur_time)
                cur_time = max(cur_time, min(ev_t, end_t))
                opened = ev_open
                if ev_open:
                    had_dist = True
                    cur_t += KBF_DOOR_AIR_MIX * (air_t - cur_t)
                    cur_rh = min(1.0, max(0.0, cur_rh + KBF_DOOR_AIR_MIX * (air_rh - cur_rh)))
            _step_seg(end_t - cur_time)
            self._chamber = (cur_t, cur_rh)
            within_tol = abs(cur_t - tt) <= 0.5 and abs(cur_rh - rht) <= 0.02
            completed = (not is_error) and elapsed_s >= duration - 1e-9 and self.doors_fully_closed and within_tol
            if completed:
                self._equilibrated = True
        else:
            if elapsed_s > 1e-9:
                self._chamber = (t0 + (tt - t0) * frac, rh0 + (rht - rh0) * frac)
            completed = (not is_error) and elapsed_s >= duration - 1e-9 and self.doors_fully_closed
            if completed:
                self._chamber = (tt, rht)
                self._equilibrated = True

        if is_error:
            return None
        return {
            "chamber_temperature_c": round(self._chamber[0], 2),
            "chamber_humidity_rh": round(self._chamber[1] * 100.0, 2),
            "equilibrated": self._equilibrated,
            "duration_s": round(elapsed_s, 3),
        }

    def _settle_run_program(
        self,
        job_state: _KBFJobState,
        *,
        started_s: float,
        elapsed_s: float,
        is_error: bool,
    ) -> dict[str, Any] | None:
        sections = job_state.sections
        settings = job_state.settings
        disturbances = job_state.disturbances
        tau = KBF_RECOVERY_TAU_S[settings["door_recovery_mode"]] if self._official_ops else 0.0

        log_rows: list[dict[str, float]] = []
        arrhenius: list[float] = []
        t = 0.0
        interval = float(settings["logger_interval"])
        max_section_index = min(job_state.section_index, len(sections) - 1)
        logger_theta_active = (not is_error) and self._has_logger_theta()
        while t <= elapsed_s + 1e-9:
            clock_s = 0.0
            section = sections[max_section_index]
            for idx in range(max_section_index + 1):
                candidate = sections[idx]
                clock_s += candidate["duration"]
                if t < clock_s:
                    section = candidate
                    break
            target_t = section["temperature"]
            target_rh = section["humidity"]
            abs_t = started_s + t
            if self._official_ops and (disturbances or not job_state.was_equilibrated):
                door_open_at_t = False
                last_state_t = started_s
                ref_chamber = job_state.start_chamber
                for ev_t, opened, ev_chamber in disturbances:
                    if ev_t <= abs_t + 1e-9:
                        door_open_at_t = opened
                        last_state_t = ev_t
                        ref_chamber = ev_chamber
                if door_open_at_t:
                    base_t = ref_chamber[0]
                    base_rh = ref_chamber[1] * 100.0
                else:
                    dt_rec = max(0.0, abs_t - last_state_t)
                    blend_rec = 1.0 - exp(-dt_rec / tau) if tau > 0 else 1.0
                    base_t = ref_chamber[0] + (target_t - ref_chamber[0]) * blend_rec
                    base_rh = ref_chamber[1] * 100.0 + (target_rh - ref_chamber[1] * 100.0) * blend_rec
            else:
                base_t, base_rh = target_t, target_rh

            temperature = base_t + self._noise(KBF_NOISE["temperature_k"])
            humidity_rh = base_rh + self._noise(KBF_NOISE["humidity_rh"])
            if logger_theta_active:
                offset_c, _ = self._resolve_logger_temp_offset_details(time_s=abs_t)
                temperature += offset_c
            log_rows.append(
                {
                    "time_s": round(t, 3),
                    "temperature_c": round(temperature, 2),
                    "humidity_rh": round(humidity_rh, 2),
                }
            )
            arrhenius.append(exp(-MKT_DH_J_MOL / (R_GAS * (temperature + 273.15))))
            t += interval

        if not self._official_ops:
            self._chamber = self._fixed_chamber()
        elif self.doors_fully_closed and self._equilibrated:
            self._chamber = self._fixed_chamber()

        if is_error:
            return None
        mkt = MKT_DH_J_MOL / R_GAS / (-log(sum(arrhenius) / len(arrhenius))) - 273.15
        return {
            "log": log_rows,
            "mean_kinetic_temperature_c": round(mkt, 2),
            "duration_s": round(elapsed_s, 3),
        }

    # ------------------------------------------------------------------ Public queries & DualView (S2)

    def job_receipt(self, job_id: str) -> dict[str, Any]:
        """Return the S2-safe public receipt for an active or terminal KBF job."""
        jid = _check_nonempty_str(job_id, name="job_id")
        job_state = self._jobs.get(jid)
        if job_state is None:
            raise KBFAdapterError("CommandRejected", f"Unknown KBF job {jid!r}", "pass a known KBF job_id")
        if job_state.public_receipt is not None:
            return deepcopy(job_state.public_receipt)
        return self._acceptance_receipt(job_state)

    def _extra_public_state(self) -> dict[str, Any]:
        temperature, humidity = self._chamber
        out: dict[str, Any] = {
            "chamber_temperature_c": round(temperature, 2) if self._official_ops else temperature,
            "chamber_humidity_rh": round(humidity * 100.0, 2),
        }
        if self._official_ops:
            out["door_open"] = self.doors_fully_open
            out["outer_door_open_fraction"] = self._outer_door_open_fraction
            out["glass_door_open_fraction"] = self._glass_door_open_fraction
            out["doors_fully_open"] = self.doors_fully_open
            out["doors_fully_closed"] = self.doors_fully_closed
            out["equilibrated"] = self._equilibrated
            out["condensation_events"] = self._condensation_events
        return out

    def inspect(self) -> dict[str, Any]:
        """S2-safe public projection exposing only operator-visible state."""
        observable_positions = {
            slot_id: self._positions[slot_id]
            for slot_id in KBF_SLOT_IDS
            if slot_id not in self._unconfirmed_slots
        }
        occupied_tray = {
            slot_id: cid
            for slot_id, cid in observable_positions.items()
            if cid is not None
        }
        view: dict[str, Any] = {
            "device_id": self._device_id,
            "asset": KBF_ASSET_ID,
            "chem_id": KBF_CHEM_ID,
            "state": self._state,
            "official_ops": self._official_ops,
            "positions": observable_positions,
            "tray": occupied_tray,
            "settings": deepcopy(self._settings),
            "active_job": self._active_job_id,
            "jobs": list(self._jobs),
            "allow_while_running": True,
            "automated_grasp_supported": False,
            "requires_manual_position_confirmation": True,
            "stage_anchor": self._stage_anchor.inspect(),
            **self._extra_public_state(),
        }
        return _copy_plain_public(view, path=f"kbf.{self._device_id}.inspect")

    def truth(self) -> dict[str, Any]:
        """Evaluator-only truth projection including unrounded chamber state and hidden schedules."""
        jobs_truth: dict[str, Any] = {}
        for jid, jstate in self._jobs.items():
            jobs_truth[jid] = {
                "action": jstate.action,
                "status": jstate.status,
                "started_us": jstate.started_us,
                "expected_finish_us": jstate.expected_finish_us,
                "finished_us": jstate.finished_us,
                "start_chamber": list(jstate.start_chamber),
                "target_chamber": list(jstate.target_chamber) if jstate.target_chamber is not None else None,
                "was_equilibrated": jstate.was_equilibrated,
                "section_index": jstate.section_index,
                "section_boundaries_us": list(jstate.section_boundaries_us),
                "disturbances": [
                    {"time_s": ev_t, "door_open": ev_open, "chamber": list(ev_ch)}
                    for ev_t, ev_open, ev_ch in jstate.disturbances
                ],
                "fault_label": jstate.fault_label,
                "error": jstate.error,
            }
        _, logger_projection = self._resolve_logger_temp_offset_details()
        out: dict[str, Any] = {
            **self.inspect(),
            "hidden_meta": {
                "seed": self._seed,
                "environment": dict(self._environment),
                "exact_chamber": list(self._chamber),
                "physical_positions": dict(self._positions),
                "armed_unconfirmed_slots": sorted(self._armed_unconfirmed_slots),
                "unconfirmed_slots": sorted(self._unconfirmed_slots),
                "faults": dict(self._faults),
                "jobs": jobs_truth,
            },
        }
        if logger_projection is not None:
            out["logger_theta_projection"] = logger_projection
        return out


def attach_kbf_to_world(
    world: LabWorld,
    *,
    device_id: str = KBF_DEFAULT_DEVICE_ID,
    official_ops: bool = True,
    seed: Any = 0,
    environment: Mapping[str, Any] | None = None,
    accepted_formats: Sequence[str] = KBF_INERT_FORMATS,
    allow_microplate_96: bool = False,
    faults: Mapping[int, str] | None = None,
    anchor_slot_id: str = KBF_DEFAULT_ANCHOR_SLOT_ID,
    use_theta_logger: bool = False,
    theta_specs: Mapping[str, Mapping[str, Any]] | Any | None = None,
    theta_drifts: Mapping[str, tuple[str, str]] | None = None,
    theta_overrides: Mapping[str, Any] | None = None,
    theta_faults: Mapping[str, Any] | None = None,
) -> WorldKBFAdapter:
    """Create and attach a ``WorldKBFAdapter`` to ``world`` in one step."""
    return WorldKBFAdapter.register_in(
        world,
        device_id=device_id,
        official_ops=official_ops,
        seed=seed,
        environment=environment,
        accepted_formats=accepted_formats,
        allow_microplate_96=allow_microplate_96,
        faults=faults,
        anchor_slot_id=anchor_slot_id,
        use_theta_logger=use_theta_logger,
        theta_specs=theta_specs,
        theta_drifts=theta_drifts,
        theta_overrides=theta_overrides,
        theta_faults=theta_faults,
    )


__all__ = [
    "KBFAdapterError",
    "KBFStageAnchor",
    "KBF_ASSET_ID",
    "KBF_CHEM_ID",
    "KBF_DECLARED_ERRORS",
    "KBF_DEFAULT_ANCHOR_SLOT_ID",
    "KBF_DEFAULT_DEVICE_ID",
    "KBF_DEFAULT_MODEL_PATH",
    "KBF_INERT_FORMATS",
    "KBF_INSPECTION_MODEL_PATH",
    "KBF_INTERNAL_MESHES",
    "KBF_LABEL",
    "KBF_LOGGER_TEMP_OFFSET_BOUNDS",
    "KBF_LOGGER_TEMP_OFFSET_THETA_KEY",
    "KBF_SLOT_IDS",
    "KBF_STATIC_DISPLAY_ANCHOR_ID",
    "KBF_STATIC_DISPLAY_POSITION_PANEL_M",
    "STABILITY_VIAL_DIMENSIONS_MM",
    "STABILITY_VIAL_MODEL_PATH",
    "STABILITY_VIAL_ROOT_NODE",
    "THETA_SPECS",
    "WorldKBFAdapter",
    "attach_kbf_to_world",
]
