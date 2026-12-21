"""Phase 4 independent world backend validator and two-family unified session builder.

Decoupled from ``labdojo.cli.core``, ``labdojo.cli.session``, and ``labdojo.cli.session_build``
(zero circular imports, strictly under 1000 lines per ``validate_cli_core_split``).
Canonical backend declaration is ``[public].world`` (absent/``legacy`` -> legacy, ``unified`` ->
real empty-carrier ``LabWorld`` reusing ``WorldAbsorbanceReaderAdapter``, ``WorldKBFAdapter``,
and ``WorldSlotIndex``). Public errors never leak ``[hidden]`` values or raw provider chains,
and ``public_manifest`` is strictly separated from host-only ``host_input_manifest`` / ``host_truth``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from stat import S_ISREG
import tomllib
from types import MappingProxyType
from typing import Any, Literal, NoReturn
from uuid import uuid4

from labdojo.paths import ROOT
from labdojo.simulator.lab_world import DeviceFault, LabWorld, SlotCapability
from labdojo.simulator.labware import Carrier
from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.world_kbf_adapter import KBF_ASSET_ID, KBF_DEFAULT_ANCHOR_SLOT_ID, KBF_INERT_FORMATS, KBF_SLOT_IDS, WorldKBFAdapter, attach_kbf_to_world
from labdojo.simulator.world_reader_adapter import READER_ASSET_ID, READER_SLOT_ID, WorldAbsorbanceReaderAdapter, load_reader_asset
from labdojo.simulator.world_slots import SlotKey, WorldSlotIndex

from . import unified_dsc2500_custody as _dc
from . import unified_family_registry as _fr
from . import unified_gridion_monitor as _gm
from . import unified_hplc1260_custody as _hc
from . import unified_mya4_custody as _mc
from . import unified_shaker_custody as _sc
from . import unified_world_positions as _wp

WorldBackend = Literal["legacy", "unified"]
_UnifiedAdapter = (
    WorldAbsorbanceReaderAdapter
    | WorldKBFAdapter
    | _sc.WorldPlateShakerAdapter
    | _gm.WorldGridIONEmptyAdapter
    | _hc.WorldHPLC1260Adapter
    | _mc.WorldMya4Adapter
    | _dc.WorldDSC2500Adapter
)

UNIFIED_WORLD_SCHEMA_VERSION: int = 1
LEGACY_WORLD_BACKEND: WorldBackend = "legacy"
UNIFIED_WORLD_BACKEND: WorldBackend = "unified"
DEFAULT_WORLD_BACKEND: WorldBackend = LEGACY_WORLD_BACKEND
WORLD_BACKENDS: tuple[WorldBackend, ...] = (LEGACY_WORLD_BACKEND, UNIFIED_WORLD_BACKEND)
SUPPORTED_UNIFIED_ASSETS: frozenset[str] = frozenset((READER_ASSET_ID, KBF_ASSET_ID))
SUPPORTED_EMPTY_CARRIER_FORMATS: frozenset[str] = frozenset(("microplate_96", "stability_vial"))

_ASSET_FAMILY: Mapping[str, str] = MappingProxyType({
    READER_ASSET_ID: "workcell",
    KBF_ASSET_ID: "physchem",
    _sc.SHAKER_ASSET_ID: _sc.SHAKER_FAMILY,
    _gm.GRIDION_ASSET_ID: _gm.GRIDION_FAMILY,
    _hc.HPLC1260_ASSET_ID: _hc.HPLC1260_FAMILY,
    _mc.MYA4_ASSET_ID: _mc.MYA4_FAMILY,
    _dc.DSC2500_ASSET_ID: _dc.DSC2500_FAMILY,
})
_OPT_FLAG_NAMES: tuple[str, ...] = (
    "reader_blank_jobs", "kbf_empty_program", "kbf_empty_equilibrate", "shaker_empty_custody",
    "gridion_empty_monitor", "hplc1260_empty_custody", "mya4_empty_custody", "dsc2500_empty_custody",
    *_fr.FAMILY_OPT_FLAGS,
)
_FORBIDDEN_SAMPLE_KEYS: frozenset[str] = frozenset(("wells", "volume_ul", "dye_nmol", "components", "weighed_mg", "reagents", "samples", "cells"))
_FORBIDDEN_PUBLIC_LEAK_KEYS: frozenset[str] = frozenset((
    "seed", "hidden", "hidden_meta", "hidden_config", "host_input_manifest", "scenario_sha256",
    "faults", "fault_on_read", "stray_light", "well_offsets_od", "plate_lot_od", "plate_lot_rfu",
    "exact_chamber", "physical_positions", "actual_stock_ul",
))
_READER_HIDDEN_KEYS: frozenset[str] = frozenset(("gain", "well_offsets_od", "stray_light", "plate_lot_od", "plate_lot_rfu", "hidden_meta"))
_KBF_HIDDEN_KEYS: frozenset[str] = frozenset(("environment", "faults", "hidden_meta"))


class UnifiedWorldConfigError(ValueError):
    """Structured public configuration refusal with zero hidden values or raw provider chains."""

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        self.error_id = str(error_id)
        self.message = str(message)
        self.fix = str(fix) if fix is not None else None
        super().__init__(f"[{self.error_id}] {self.message}")
        self.__cause__ = None
        self.__context__ = None

    def payload(self) -> dict[str, str]:
        out = {"type": "UnifiedWorldConfigError", "error_id": self.error_id, "message": self.message}
        if self.fix is not None:
            out["fix"] = self.fix
        return out


def _fail(error_id: str, message: str, fix: str | None = None) -> NoReturn:
    raise UnifiedWorldConfigError(error_id, message, fix)


def _freeze_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze_value(v) for k, v in value.items()})
    return tuple(_freeze_value(item) for item in value) if isinstance(value, (list, tuple)) else value


def _plain_copy(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain_copy(v) for k, v in value.items()}
    return [_plain_copy(item) for item in value] if isinstance(value, (list, tuple)) else deepcopy(value)


@dataclass(frozen=True)
class WorldBackendResolution:
    """Resolved backend selection from scenario/layout TOML."""
    backend: WorldBackend
    declared: bool
    source: Literal["default", "public"]
    raw_value: str | None


@dataclass(frozen=True)
class DeviceCapabilitySummary:
    """Public capability and slot summary verified against a real LabWorld adapter."""
    device_id: str
    asset: str
    family: str
    capabilities: tuple[str, ...]
    slots: Mapping[str, Mapping[str, Any]]
    handoff_mode: str
    official_ops: bool

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id, "asset": self.asset, "family": self.family,
            "capabilities": list(self.capabilities),
            "slots": {sid: _plain_copy(spec) for sid, spec in sorted(self.slots.items())},
            "handoff_mode": self.handoff_mode, "official_ops": self.official_ops,
        }


@dataclass(frozen=True)
class _ParsedDeviceSpec:
    device_id: str
    asset: str
    official_ops: bool
    timed: bool
    fixed_focus: bool
    anchor_slot_id: str
    parameters: Mapping[str, Any]
    public_meta: Mapping[str, Any]


@dataclass(frozen=True)
class _ParsedPortSpec:
    port_id: str
    slot_key: SlotKey
    device: str | None
    asset_port: str | None
    accepts: tuple[str, ...]
    label: str


@dataclass(frozen=True)
class _ParsedCarrierSpec:
    carrier_id: str
    format: str
    slot_key: SlotKey
    port_id: str | None
    label: str
    sealed: bool | None
    public_meta: Mapping[str, Any]


@dataclass(frozen=True)
class UnifiedWorldInputs:
    """Validated, immutable build plan derived from raw scenario and layout TOML."""
    backend: WorldBackendResolution
    task_id: str
    task_version: int
    brief: str
    layout_id: str
    layout_ref: str | None
    public_scenario_sha256: str
    host_scenario_sha256: str
    layout_sha256: str
    ambient_conditions: Conditions
    lineage_mode: bool | Literal["internal"]
    devices: tuple[_ParsedDeviceSpec, ...]
    bench_ports: tuple[_ParsedPortSpec, ...]
    device_ports: tuple[_ParsedPortSpec, ...]
    carriers: tuple[_ParsedCarrierSpec, ...]
    hidden_seed: int | str
    hidden_faults: Mapping[str, Mapping[int, str]]
    hidden_stations: Mapping[str, Mapping[str, Any]]
    raw_hidden: Mapping[str, Any]
    public_extra_meta: Mapping[str, Any]
    reader_blank_jobs: bool = False
    kbf_empty_program: bool = False
    kbf_empty_equilibrate: bool = False
    shaker_empty_custody: bool = False
    gridion_empty_monitor: bool = False
    hplc1260_empty_custody: bool = False
    mya4_empty_custody: bool = False
    dsc2500_empty_custody: bool = False
    unified_full_families: bool = False
    inert_depth_sampling: bool = False


def _canonical_sha256(value: Any) -> str:
    encoded: str | None = None
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        encoded = None
    if encoded is None:
        _fail("InvalidConfig", "Configuration is not JSON-serializable")
    return sha256(encoded.encode("utf-8")).hexdigest()


def _req_str(value: object, label: str, error_id: str = "InvalidConfig", *, redact: bool = False) -> str:
    if type(value) is not str or not value or value != value.strip():
        detail = "" if redact else f", got {value!r}"
        _fail(error_id, f"{label} must be a non-empty string without surrounding whitespace{detail}")
    return value


def _req_num(value: object, label: str, *, redact: bool = False) -> float:
    if type(value) not in (int, float) or not isfinite(value):
        detail = "" if redact else f", got {value!r}"
        _fail("InvalidConfig", f"{label} must be a finite number{detail}")
    return float(value)


@lru_cache(maxsize=1)
def _kbf_catalog_capabilities() -> tuple[str, ...]:
    with (ROOT / "physchem_assets.toml").open("rb") as fh:
        return tuple(str(c) for c in tomllib.load(fh)["instruments"][KBF_ASSET_ID].get("capabilities", ()))


@lru_cache(maxsize=1)
def _reader_catalog_capabilities() -> tuple[str, ...]:
    return tuple(str(c) for c in load_reader_asset(READER_ASSET_ID).get("capabilities", ()))


def load_raw_toml(source: Path | str | bytes | Mapping[str, Any], *, label: str = "config") -> tuple[dict[str, Any], str]:
    """Load raw TOML from a Path, raw TOML string/bytes, or mapping without mutating caller input."""
    if source is None:
        _fail("MissingConfig", f"Missing required raw {label} configuration")
    if isinstance(source, Mapping):
        if not source:
            _fail("MissingConfig", f"Empty {label} mapping")
        copied = deepcopy(dict(source))
        return copied, _canonical_sha256(copied)
    if isinstance(source, Path):
        if "\0" in str(source):
            _fail("InvalidConfig", f"Invalid {label} path")
        try:
            if not S_ISREG(source.stat().st_mode):
                _fail("InvalidConfig", f"{label} path is not a regular file")
            raw_bytes = source.read_bytes()
        except FileNotFoundError:
            _fail("MissingConfig", f"{label} file not found")
        except OSError:
            _fail("InvalidConfig", f"Cannot read {label} file")
    elif isinstance(source, bytes):
        raw_bytes = source
    elif isinstance(source, str):
        raw_bytes = source.encode("utf-8")
    else:
        _fail("InvalidConfig", f"{label} must be a Path, raw TOML string/bytes, or mapping, got {type(source).__name__}")
    if not raw_bytes.strip():
        _fail("MissingConfig", f"Empty raw {label} TOML content")
    parsed: dict[str, Any] | None = None
    try:
        parsed = tomllib.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        parsed = None
    if parsed is None:
        _fail("InvalidToml", f"Failed to parse {label} TOML")
    return parsed, sha256(raw_bytes).hexdigest()


def _layout_path_present(path: Path) -> bool:
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        _fail("InvalidConfig", "Cannot access layout path")
    return True


def resolve_layout_path(
    scenario: Path | str | bytes | Mapping[str, Any], layout_ref: str, *, base_dir: Path | None = None
) -> Path:
    """Keep package-relative references first, then use a file scenario's directory."""
    if not isinstance(layout_ref, str) or not layout_ref.strip() or "\0" in layout_ref:
        _fail("InvalidConfig", "public.layout contains an invalid path")
    cand = Path(layout_ref)
    if cand.is_absolute():
        return cand
    if base_dir is not None:
        return base_dir / cand
    root_cand = ROOT / cand
    if not isinstance(scenario, Path):
        return root_cand
    # A package file has priority, as in the existing strict replay resolver.
    try:
        if root_cand.is_file():
            return root_cand
    except OSError:
        _fail("InvalidConfig", "Cannot access layout path")
    return scenario.parent / cand


def resolve_world_backend(
    scenario: Path | str | bytes | Mapping[str, Any], *,
    layout: Path | str | bytes | Mapping[str, Any] | None = None,
    base_dir: Path | None = None,
) -> WorldBackendResolution:
    """Resolve and validate canonical ``[public].world`` backend selection with zero side effects."""
    scenario_data, _ = load_raw_toml(scenario, label="scenario")
    public = scenario_data.get("public")
    if not isinstance(public, Mapping):
        _fail("MissingConfig", "Scenario TOML must define a [public] table")
    hidden = scenario_data.get("hidden")
    if hidden is not None and not isinstance(hidden, Mapping):
        _fail("InvalidConfig", "Scenario [hidden] must be a table when present")
    layout_source = layout
    if layout_source is None and isinstance(public.get("layout"), str) and public["layout"].strip():
        cand = resolve_layout_path(scenario, public["layout"], base_dir=base_dir)
        if _layout_path_present(cand):
            layout_source = cand
    layout_data = load_raw_toml(layout_source, label="layout")[0] if layout_source is not None else None

    has_public = "world" in public
    extras = [
        loc for loc, present in (
            ("top-level", "world" in scenario_data),
            ("[hidden]", isinstance(hidden, Mapping) and "world" in hidden),
            ("layout", isinstance(layout_data, Mapping) and "world" in layout_data),
        ) if present
    ]
    if extras:
        loc_text = ", ".join(extras)
        if has_public or len(extras) > 1:
            _fail("ConflictingWorldDeclaration", f"Conflicting world declaration in {loc_text}; declare only [public].world", "keep world only at [public].world")
        _fail("MisplacedWorldDeclaration", f"world declared in {loc_text} is not permitted; canonical location is [public].world", "move world into [public]")

    if not has_public:
        return WorldBackendResolution(backend=DEFAULT_WORLD_BACKEND, declared=False, source="default", raw_value=None)
    raw_val = public["world"]
    if type(raw_val) is not str:
        _fail("InvalidWorldBackend", f"[public].world must be a string, got {type(raw_val).__name__}: {raw_val!r}", "set [public].world to 'legacy' or 'unified'")
    if raw_val not in WORLD_BACKENDS:
        _fail("InvalidWorldBackend", f"Unsupported [public].world backend {raw_val!r}; expected {WORLD_BACKENDS}", "set [public].world to 'legacy' or 'unified'")
    return WorldBackendResolution(backend=raw_val, declared=True, source="public", raw_value=raw_val)  # type: ignore[arg-type]


def route_scenario_backend(
    scenario: Path | str | bytes | Mapping[str, Any], *,
    layout: Path | str | bytes | Mapping[str, Any] | None = None,
    base_dir: Path | None = None,
) -> WorldBackend:
    """Thin routing helper returning strictly ``'legacy'`` or ``'unified'``."""
    return resolve_world_backend(scenario, layout=layout, base_dir=base_dir).backend


def _parse_slot_key(raw_slot: Any, *, label: str, port_to_slot: Mapping[str, SlotKey] | None = None) -> tuple[SlotKey, str | None]:
    return _wp.parse_slot_key(raw_slot, label=label, port_to_slot=port_to_slot, req_str=_req_str, fail=_fail)


def _iter_named_entries(raw: Any, *, section: str, dup_error_id: str) -> list[tuple[str, Mapping[str, Any]]]:
    entries: list[tuple[str, Mapping[str, Any]]] = []
    seen: set[str] = set()
    if isinstance(raw, Mapping):
        for key, item in raw.items():
            eid = _req_str(key, f"{section} key")
            if not isinstance(item, Mapping):
                _fail("InvalidConfig", f"{section}.{eid} must be a table")
            if "id" in item and item["id"] != eid:
                _fail("InvalidConfig", f"{section}.{eid} declares conflicting inner id {item['id']!r}")
            if eid in seen:
                _fail(dup_error_id, f"Duplicate {section} identifier: {eid!r}")
            seen.add(eid)
            entries.append((eid, item))
        return entries
    if isinstance(raw, list):
        for idx, item in enumerate(raw):
            if not isinstance(item, Mapping):
                _fail("InvalidConfig", f"{section}[{idx}] must be a table")
            eid = _req_str(item.get("id"), f"{section}[{idx}].id")
            if eid in seen:
                _fail(dup_error_id, f"Duplicate {section} identifier: {eid!r}")
            seen.add(eid)
            entries.append((eid, item))
        return entries
    _fail("InvalidConfig", f"{section} must be a table or list of tables")


def _parse_environment(raw_env: Any, label: str, *, redact: bool = False, allow_none_rh: bool = False) -> Conditions:
    if raw_env is None:
        return Conditions(temperature_c=22.0, relative_humidity=None if allow_none_rh else 0.45)
    if not isinstance(raw_env, Mapping):
        _fail("InvalidConfig", f"{label} must be a table")
    temp = _req_num(raw_env.get("temperature_c"), f"{label}.temperature_c", redact=redact)
    if allow_none_rh and raw_env.get("relative_humidity") is None:
        return Conditions(temperature_c=temp, relative_humidity=None)
    rh = _req_num(raw_env.get("relative_humidity"), f"{label}.relative_humidity", redact=redact)
    if not (0.0 <= rh <= 1.0):
        detail = "" if redact else f", got {rh!r}"
        _fail("InvalidConfig", f"{label}.relative_humidity must be in [0, 1]{detail}")
    cond: Conditions | None = None
    try:
        cond = Conditions(temperature_c=temp, relative_humidity=rh)
    except (TypeError, ValueError):
        cond = None
    if cond is None:
        _fail("InvalidConfig", f"{label} has out-of-range environment values")
    return cond


def _parse_layout_devices(
    layout_data: Mapping[str, Any], *, require_two_family: bool, allow_shaker: bool = False,
    allow_gridion: bool = False, allow_hplc: bool = False, allow_mya4: bool = False,
    allow_dsc2500: bool = False, allow_full_families: bool = False,
) -> tuple[_ParsedDeviceSpec, ...]:
    raw_devices = layout_data.get("devices")
    if raw_devices is None:
        _fail("MissingConfig", "Layout TOML must define [devices]")
    pairs = _iter_named_entries(raw_devices, section="devices", dup_error_id="DuplicateDeviceId")
    if not pairs:
        _fail("UnsupportedLayout", "Unified layout must declare at least one supported device")
    allowed_assets = (
        SUPPORTED_UNIFIED_ASSETS | ({_sc.SHAKER_ASSET_ID} if allow_shaker else set())
        | ({_gm.GRIDION_ASSET_ID} if allow_gridion else set()) | ({_hc.HPLC1260_ASSET_ID} if allow_hplc else set())
        | ({_mc.MYA4_ASSET_ID} if allow_mya4 else set()) | ({_dc.DSC2500_ASSET_ID} if allow_dsc2500 else set())
        | (_fr.ALL_UNIFIED_FAMILY_ASSETS if allow_full_families else set())
    )
    parsed: list[_ParsedDeviceSpec] = []
    seen_assets: set[str] = set()
    for dev_id, cfg in pairs:
        asset = _req_str(cfg.get("asset"), f"devices.{dev_id}.asset")
        if asset not in allowed_assets:
            _fail("UnsupportedLayout", f"Device {dev_id!r} uses unsupported asset {asset!r}; supported: {sorted(allowed_assets)}", f"use {', '.join(sorted(allowed_assets))}")
        seen_assets.add(asset)
        cli_enabled = cfg.get("cli_enabled")
        if cli_enabled is not None and type(cli_enabled) is not bool:
            _fail("InvalidConfig", f"devices.{dev_id}.cli_enabled must be a boolean")
        cli_mode = cfg.get("cli_mode")
        if cli_mode is not None:
            cli_mode = _req_str(cli_mode, f"devices.{dev_id}.cli_mode")
            if cli_enabled is False:
                _fail("InvalidConfig", f"devices.{dev_id}.cli_mode requires cli_enabled = true")
        if "official_ops" in cfg and type(cfg["official_ops"]) is not bool:
            _fail("InvalidConfig", f"devices.{dev_id}.official_ops must be a boolean")
        timed, fixed_focus = cfg.get("timed", False), cfg.get("fixed_focus", False)
        if type(timed) is not bool or type(fixed_focus) is not bool:
            _fail("InvalidConfig", f"devices.{dev_id}.timed and fixed_focus must be booleans")
        if asset == READER_ASSET_ID:
            if cli_mode is not None and cli_mode != "default":
                _fail("UnsupportedDeviceMode", f"devices.{dev_id} ({asset}) does not support cli_mode={cli_mode!r}", "omit cli_mode or use 'default'")
            if cfg.get("official_ops") is True:
                _fail("UnsupportedDeviceMode", f"devices.{dev_id} ({asset}) does not support official_ops=true in WorldAbsorbanceReaderAdapter", "omit official_ops or set official_ops=false")
            official_ops, anchor_slot_id = False, READER_SLOT_ID
        elif asset == _sc.SHAKER_ASSET_ID and not allow_full_families:
            official_ops, anchor_slot_id = _sc.validate_shaker_device_config(dev_id, cfg, cli_mode, _fail)
        elif asset == _gm.GRIDION_ASSET_ID and not allow_full_families:
            official_ops, anchor_slot_id = _gm.validate_gridion_device_config(dev_id, cfg, cli_mode, _fail)
        elif asset == _hc.HPLC1260_ASSET_ID and not allow_full_families:
            official_ops, anchor_slot_id = _hc.validate_hplc1260_device_config(dev_id, cfg, cli_mode, _fail)
        elif asset == _mc.MYA4_ASSET_ID and not allow_full_families:
            official_ops, anchor_slot_id = _mc.validate_mya4_device_config(dev_id, cfg, cli_mode, _fail)
        elif asset == _dc.DSC2500_ASSET_ID and not allow_full_families:
            official_ops, anchor_slot_id = _dc.validate_dsc2500_device_config(dev_id, cfg, cli_mode, _fail)
        elif asset != KBF_ASSET_ID and allow_full_families:
            official_ops, anchor_slot_id = bool(cfg.get("official_ops", False)), "default"
        else:
            if cli_mode is not None and cli_mode not in ("official_ops", "default"):
                _fail("UnsupportedDeviceMode", f"devices.{dev_id} ({asset}) does not support cli_mode={cli_mode!r}", "use 'official_ops' or 'default'")
            if cfg.get("official_ops") is False and cli_mode == "official_ops":
                _fail("InvalidConfig", f"devices.{dev_id} conflicts between cli_mode='official_ops' and official_ops=false")
            if cfg.get("official_ops") is True and cli_mode == "default":
                _fail("InvalidConfig", f"devices.{dev_id} conflicts between cli_mode='default' and official_ops=true")
            official_ops = bool(cfg.get("official_ops", cli_mode != "default"))
            anchor_slot_id = _req_str(cfg.get("anchor_slot_id", KBF_DEFAULT_ANCHOR_SLOT_ID), f"devices.{dev_id}.anchor_slot_id")
            if anchor_slot_id not in KBF_SLOT_IDS:
                _fail("InvalidSlot", f"devices.{dev_id}.anchor_slot_id must be in '1'..'24', got {anchor_slot_id!r}")
        params, public_meta = cfg.get("parameters", {}), cfg.get("public_meta", {})
        if not isinstance(params, Mapping) or not isinstance(public_meta, Mapping):
            _fail("InvalidConfig", f"devices.{dev_id}.parameters and public_meta must be tables")
        parsed.append(_ParsedDeviceSpec(dev_id, asset, official_ops, timed, fixed_focus, anchor_slot_id, _freeze_value(dict(params)), _freeze_value(dict(public_meta))))
    if require_two_family and not SUPPORTED_UNIFIED_ASSETS.issubset(seen_assets):
        _fail("UnsupportedLayout", f"Two-family layout missing assets: {sorted(SUPPORTED_UNIFIED_ASSETS - seen_assets)}")
    return tuple(parsed)


def _parse_layout_ports(
    layout_data: Mapping[str, Any], devices_by_id: Mapping[str, _ParsedDeviceSpec], *,
    allow_vial_2ml: bool = False, allow_mya_10ml: bool = False, allow_tzero_pan: bool = False, allow_full_families: bool = False,
) -> tuple[tuple[_ParsedPortSpec, ...], tuple[_ParsedPortSpec, ...]]:
    raw_ports = layout_data.get("ports")
    pairs = _iter_named_entries({} if raw_ports is None else raw_ports, section="ports", dup_error_id="DuplicateSlot")
    return _wp.parse_layout_ports(
        pairs, devices_by_id, base_formats=SUPPORTED_EMPTY_CARRIER_FORMATS,
        allow_vial_2ml=allow_vial_2ml, allow_mya_10ml=allow_mya_10ml, allow_tzero_pan=allow_tzero_pan,
        allow_full_families=allow_full_families, req_str=_req_str, fail=_fail, port_spec_cls=_ParsedPortSpec,
    )


def _parse_empty_carriers(
    public: Mapping[str, Any], devices_by_id: Mapping[str, _ParsedDeviceSpec],
    bench_ports: tuple[_ParsedPortSpec, ...], device_ports: tuple[_ParsedPortSpec, ...], *,
    allow_vial_2ml: bool = False, allow_mya_10ml: bool = False, allow_tzero_pan: bool = False, allow_full_families: bool = False,
) -> tuple[_ParsedCarrierSpec, ...]:
    return _wp.parse_empty_carriers(
        public, devices_by_id, bench_ports, device_ports, base_formats=SUPPORTED_EMPTY_CARRIER_FORMATS,
        forbidden_sample_keys=_FORBIDDEN_SAMPLE_KEYS, allow_vial_2ml=allow_vial_2ml, allow_mya_10ml=allow_mya_10ml,
        allow_tzero_pan=allow_tzero_pan, allow_full_families=allow_full_families,
        iter_named_entries=_iter_named_entries, req_str=_req_str, fail=_fail, freeze_value=_freeze_value, carrier_spec_cls=_ParsedCarrierSpec,
    )


def _parse_fault_table(ftable: Any, label: str, *, is_reader: bool) -> dict[int, str]:
    if not isinstance(ftable, Mapping):
        _fail("InvalidConfig", f"{label} must be a table")
    out: dict[int, str] = {}
    for k, v in ftable.items():
        idx: int | None = None
        if type(k) is not bool:
            try:
                idx = int(k)
            except (TypeError, ValueError):
                idx = None
        if idx is None:
            _fail("InvalidConfig", f"{label} keys must be positive integers")
        if idx < 1:
            _fail("InvalidConfig", f"{label} fault indices must be >= 1")
        out[idx] = _req_str(v, f"{label} fault value", redact=True)
    if is_reader and (len(out) > 1 or any(val != "read_failed" for val in out.values())):
        _fail("InvalidConfig", f"{label} reader supports at most one indexed 'read_failed' fault")
    return out


def _parse_hidden_config(
    hidden: Any, devices_by_id: Mapping[str, _ParsedDeviceSpec]
) -> tuple[int | str, Mapping[str, Mapping[int, str]], Mapping[str, Mapping[str, Any]], Mapping[str, Any]]:
    if not isinstance(hidden, Mapping):
        _fail("MissingConfig", "Scenario TOML must define a [hidden] table")
    if "seed" not in hidden:
        _fail("MissingConfig", "Scenario [hidden] must define 'seed'")
    seed = hidden["seed"]
    if type(seed) is bool or not isinstance(seed, (int, str)) or (isinstance(seed, str) and not seed.strip()):
        _fail("InvalidConfig", "[hidden].seed must be an int or non-empty string")

    raw_stations = hidden.get("stations", {})
    if not isinstance(raw_stations, Mapping):
        _fail("InvalidConfig", "[hidden.stations] must be a table")
    parsed_stations: dict[str, Mapping[str, Any]] = {}
    for dev_id, cfg in raw_stations.items():
        if dev_id not in devices_by_id:
            _fail("UnknownDevice", "[hidden.stations] references an undeclared device")
        if not isinstance(cfg, Mapping):
            _fail("InvalidConfig", f"[hidden.stations.{dev_id}] must be a table")
        if "seed" in cfg:
            _fail("InvalidConfig", f"[hidden.stations.{dev_id}] contains a reserved key")
        if "labware" in cfg and cfg["labware"]:
            _fail("UnsupportedSampleContent", f"[hidden.stations.{dev_id}] sample labware is unsupported in empty-carrier builder")
        asset = devices_by_id[dev_id].asset
        allowed = (
            _READER_HIDDEN_KEYS if asset == READER_ASSET_ID
            else _sc.SHAKER_HIDDEN_KEYS if asset == _sc.SHAKER_ASSET_ID
            else _gm.GRIDION_HIDDEN_KEYS if asset == _gm.GRIDION_ASSET_ID
            else _hc.HPLC1260_HIDDEN_KEYS if asset == _hc.HPLC1260_ASSET_ID
            else _mc.MYA4_HIDDEN_KEYS if asset == _mc.MYA4_ASSET_ID
            else _dc.DSC2500_HIDDEN_KEYS if asset == _dc.DSC2500_ASSET_ID
            else _KBF_HIDDEN_KEYS if asset == KBF_ASSET_ID else frozenset(("hidden_meta", "faults"))
        )
        if any(k not in allowed for k in cfg):
            _fail("InvalidConfig", f"[hidden.stations.{dev_id}] contains unsupported keys")
        if "hidden_meta" in cfg and not isinstance(cfg["hidden_meta"], Mapping):
            _fail("InvalidConfig", f"[hidden.stations.{dev_id}].hidden_meta must be a table")
        station_copy = deepcopy(dict(cfg))
        if asset != READER_ASSET_ID:
            if asset == KBF_ASSET_ID and "environment" in station_copy:
                cond = _parse_environment(station_copy["environment"], f"[hidden.stations.{dev_id}].environment", redact=True)
                station_copy["environment"] = {"temperature_c": cond.temperature_c, "relative_humidity": cond.relative_humidity}
            if "faults" in station_copy:
                station_copy["faults"] = _parse_fault_table(station_copy["faults"], f"[hidden.stations.{dev_id}].faults", is_reader=False)
        parsed_stations[dev_id] = _freeze_value(station_copy)

    raw_faults = hidden.get("faults", {})
    if not isinstance(raw_faults, Mapping):
        _fail("InvalidConfig", "[hidden.faults] must be a table")
    parsed_faults: dict[str, Mapping[int, str]] = {}
    for dev_id, ftable in raw_faults.items():
        if dev_id not in devices_by_id:
            _fail("UnknownDevice", "[hidden.faults] references an undeclared device")
        if devices_by_id[dev_id].asset in (_gm.GRIDION_ASSET_ID, _hc.HPLC1260_ASSET_ID, _mc.MYA4_ASSET_ID, _dc.DSC2500_ASSET_ID):
            _fail("InvalidConfig", f"[hidden.faults.{dev_id}] is not supported on {devices_by_id[dev_id].asset}")
        parsed_faults[dev_id] = _freeze_value(
            _parse_fault_table(ftable, f"[hidden.faults.{dev_id}]", is_reader=(devices_by_id[dev_id].asset == READER_ASSET_ID))
        )
    return seed, _freeze_value(parsed_faults), _freeze_value(parsed_stations), _freeze_value(dict(hidden))


def validate_unified_world_inputs(
    scenario: Path | str | bytes | Mapping[str, Any], *,
    layout: Path | str | bytes | Mapping[str, Any] | None = None,
    base_dir: Path | None = None, require_two_family: bool = False,
) -> UnifiedWorldInputs:
    """Validate raw scenario and layout TOML for unified backend construction with zero side effects."""
    scenario_data, scenario_sha = load_raw_toml(scenario, label="scenario")
    layout_ref, resolved_layout = None, layout
    public_raw = scenario_data.get("public")
    if resolved_layout is None and isinstance(public_raw, Mapping) and "layout" in public_raw:
        layout_ref = _req_str(public_raw["layout"], "public.layout")
        resolved_layout = resolve_layout_path(scenario, layout_ref, base_dir=base_dir)

    layout_for_backend = resolved_layout if (layout is not None or (isinstance(resolved_layout, Path) and _layout_path_present(resolved_layout))) else None
    backend_res = resolve_world_backend(scenario_data, layout=layout_for_backend, base_dir=base_dir)
    if backend_res.backend != UNIFIED_WORLD_BACKEND:
        _fail("WrongWorldBackend", f"Unified builder requires [public].world = 'unified', got {backend_res.backend!r} (source={backend_res.source})", "route legacy scenarios through Session/Workcell or set [public].world = 'unified'")
    if resolved_layout is None:
        _fail("MissingConfig", "Scenario must provide [public].layout or explicit layout argument")
    layout_data, layout_sha = load_raw_toml(resolved_layout, label="layout")
    if layout_for_backend is None:
        resolve_world_backend(scenario_data, layout=layout_data)

    public = scenario_data["public"]
    task_id = _req_str(public.get("id"), "public.id")
    version = public.get("version")
    if type(version) is not int or version < 1:
        _fail("InvalidConfig", f"public.version must be a positive integer, got {version!r}")
    brief = _req_str(public.get("brief"), "public.brief")
    clock_val = _req_str(public.get("clock"), "public.clock")
    if clock_val != "integrated":
        _fail("InvalidConfig", f"Unified builder requires public.clock = 'integrated', got {clock_val!r}")
    lineage_raw = public.get("lineage", False)
    if lineage_raw not in (False, True, "internal") or (isinstance(lineage_raw, int) and not isinstance(lineage_raw, bool)):
        _fail("InvalidConfig", f"public.lineage must be bool or 'internal', got {lineage_raw!r}")
    hidden_tbl = scenario_data.get("hidden")
    for flag in _OPT_FLAG_NAMES:
        if flag in scenario_data or flag in layout_data or (isinstance(hidden_tbl, Mapping) and flag in hidden_tbl):
            _fail("InvalidConfig", f"{flag} may only be declared under [public]")
        if type(public.get(flag, False)) is not bool:
            _fail("InvalidConfig", f"public.{flag} must be a boolean, got {public.get(flag)!r}")
    (
        reader_blank_jobs, kbf_empty_program, kbf_empty_equilibrate,
        shaker_empty_custody, gridion_empty_monitor, hplc1260_empty_custody,
        mya4_empty_custody, dsc2500_empty_custody, unified_full_families, inert_depth_sampling,
    ) = (bool(public.get(f, False)) for f in _OPT_FLAG_NAMES)
    ambient, layout_id = _parse_environment(public.get("environment"), "public.environment", allow_none_rh=unified_full_families), _req_str(layout_data.get("id"), "layout.id")
    if "schema_version" in layout_data and (type(layout_data["schema_version"]) is not int or layout_data["schema_version"] != 1):
        _fail("InvalidConfig", f"layout.schema_version must be 1, got {layout_data['schema_version']!r}")
    devices = _parse_layout_devices(
        layout_data, require_two_family=require_two_family, allow_shaker=shaker_empty_custody,
        allow_gridion=gridion_empty_monitor, allow_hplc=hplc1260_empty_custody, allow_mya4=mya4_empty_custody,
        allow_dsc2500=dsc2500_empty_custody, allow_full_families=unified_full_families,
    )
    for flag, ok_dev, req_msg in (
        (reader_blank_jobs, any(d.asset == READER_ASSET_ID for d in devices), "public.reader_blank_jobs = true requires at least one absorbance_reader device"),
        (kbf_empty_program, any(d.asset == KBF_ASSET_ID for d in devices), "public.kbf_empty_program = true requires at least one binder_kbf device"),
        (kbf_empty_equilibrate, any(d.asset == KBF_ASSET_ID and d.official_ops for d in devices), "public.kbf_empty_equilibrate = true requires at least one binder_kbf device with official_ops = true"),
        (shaker_empty_custody, any(d.asset == _sc.SHAKER_ASSET_ID for d in devices), "public.shaker_empty_custody = true requires at least one plate_shaker device"),
        (gridion_empty_monitor, any(d.asset == _gm.GRIDION_ASSET_ID for d in devices), "public.gridion_empty_monitor = true requires at least one gridion_mk1 device"),
        (hplc1260_empty_custody, any(d.asset == _hc.HPLC1260_ASSET_ID for d in devices), "public.hplc1260_empty_custody = true requires at least one agilent_hplc1260 device"),
        (mya4_empty_custody, any(d.asset == _mc.MYA4_ASSET_ID for d in devices), "public.mya4_empty_custody = true requires at least one radleys_mya4 device"),
        (dsc2500_empty_custody, any(d.asset == _dc.DSC2500_ASSET_ID and d.official_ops for d in devices), "public.dsc2500_empty_custody = true requires at least one ta_dsc2500 device with official_ops = true"),
    ):
        if flag and not ok_dev:
            _fail("InvalidConfig", req_msg)
    devices_by_id = {d.device_id: d for d in devices}
    bench_ports, device_ports = _parse_layout_ports(
        layout_data, devices_by_id, allow_vial_2ml=hplc1260_empty_custody, allow_mya_10ml=mya4_empty_custody,
        allow_tzero_pan=dsc2500_empty_custody, allow_full_families=unified_full_families,
    )
    carriers = _parse_empty_carriers(
        public, devices_by_id, bench_ports, device_ports, allow_vial_2ml=hplc1260_empty_custody,
        allow_mya_10ml=mya4_empty_custody, allow_tzero_pan=dsc2500_empty_custody, allow_full_families=unified_full_families,
    )
    hidden_seed, hidden_faults, hidden_stations, raw_hidden = _parse_hidden_config(scenario_data.get("hidden"), devices_by_id)
    public_scenario_sha = _canonical_sha256(public)
    opt_vals = (
        reader_blank_jobs, kbf_empty_program, kbf_empty_equilibrate, shaker_empty_custody, gridion_empty_monitor,
        hplc1260_empty_custody, mya4_empty_custody, dsc2500_empty_custody, unified_full_families, inert_depth_sampling,
    )
    opt_flags = {k: True for k, on in zip(_OPT_FLAG_NAMES, opt_vals) if on}
    extra_meta: dict[str, Any] = {"task_id": task_id, "task_version": version, "layout_id": layout_id, "world_backend": UNIFIED_WORLD_BACKEND, "clock": clock_val, **opt_flags}
    return UnifiedWorldInputs(
        backend_res, task_id, version, brief, layout_id, layout_ref, public_scenario_sha, scenario_sha, layout_sha,
        ambient, lineage_raw, devices, bench_ports, device_ports, carriers, hidden_seed, hidden_faults, hidden_stations,
        raw_hidden, _freeze_value(extra_meta), *opt_vals,
    )


def _assert_no_hidden_leak(payload: Any, *, forbidden_values: Sequence[str] = (), path: str = "public") -> None:
    if isinstance(payload, Mapping):
        for k, v in payload.items():
            if k in _FORBIDDEN_PUBLIC_LEAK_KEYS:
                raise AssertionError(f"S2 leak: forbidden hidden key {k!r} at {path}.{k}")
            _assert_no_hidden_leak(v, forbidden_values=forbidden_values, path=f"{path}.{k}")
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            _assert_no_hidden_leak(item, forbidden_values=forbidden_values, path=f"{path}[{idx}]")
    elif isinstance(payload, str) and forbidden_values:
        for secret in forbidden_values:
            if secret and secret in payload:
                raise AssertionError(f"S2 leak: host secret string leaked at {path}")


class UnifiedWorldSession:
    """Host-managed unified backend session built from raw TOML for Phase 4 CLI/MCP/replay/panel wiring."""

    def __init__(
        self, *, session_id: str, inputs: UnifiedWorldInputs, world: LabWorld,
        adapters: Mapping[str, _UnifiedAdapter],
        device_capabilities: Mapping[str, DeviceCapabilitySummary],
        port_to_slot: Mapping[str, SlotKey], slot_to_port: Mapping[SlotKey, str],
        bench_port_accepts: Mapping[SlotKey, tuple[str, ...]],
    ) -> None:
        self.session_id, self.backend, self.world = session_id, UNIFIED_WORLD_BACKEND, world
        self.task_id, self.task_version, self.brief, self.layout_id = inputs.task_id, inputs.task_version, inputs.brief, inputs.layout_id
        self.adapters: Mapping[str, _UnifiedAdapter] = MappingProxyType(dict(adapters))
        self.device_capabilities: Mapping[str, DeviceCapabilitySummary] = MappingProxyType(dict(device_capabilities))
        self.port_to_slot: Mapping[str, SlotKey] = MappingProxyType(dict(port_to_slot))
        self.slot_to_port: Mapping[SlotKey, str] = MappingProxyType(dict(slot_to_port))
        self._bench_port_accepts: Mapping[SlotKey, tuple[str, ...]] = MappingProxyType(dict(bench_port_accepts))
        self._hidden_config, self._host_scenario_sha256 = inputs.raw_hidden, inputs.host_scenario_sha256
        self.families: tuple[str, ...] = tuple(sorted({cap.family for cap in device_capabilities.values()}))
        for flag in _OPT_FLAG_NAMES:
            setattr(self, flag, bool(getattr(inputs, flag)))
        opt_flags = {k: True for k in _OPT_FLAG_NAMES if getattr(self, k)}
        public_manifest_raw = {
            "schema_version": UNIFIED_WORLD_SCHEMA_VERSION, "world_backend": UNIFIED_WORLD_BACKEND,
            "world_backend_source": inputs.backend.source, "task_id": inputs.task_id, "task_version": inputs.task_version,
            "layout_id": inputs.layout_id, "layout_ref": inputs.layout_ref, "public_scenario_sha256": inputs.public_scenario_sha256,
            "layout_sha256": inputs.layout_sha256, "devices": {d.device_id: d.asset for d in inputs.devices}, "families": self.families, **opt_flags,
        }
        self.public_manifest: Mapping[str, Any] = _freeze_value(public_manifest_raw)
        self._host_input_manifest: Mapping[str, Any] = _freeze_value({**public_manifest_raw, "scenario_sha256": inputs.host_scenario_sha256})

    @property
    def input_manifest(self) -> Mapping[str, Any]:
        """Deeply immutable S2-safe public manifest (excludes full-file hidden-dependent digests)."""
        return self.public_manifest

    @property
    def host_input_manifest(self) -> dict[str, Any]:
        """Host-only deep copy of the exact replay binding including full-scenario scenario_sha256."""
        return _plain_copy(self._host_input_manifest)

    @property
    def slot_index(self) -> WorldSlotIndex:
        return self.world.slot_index

    @property
    def host_hidden_config(self) -> dict[str, Any]:
        """Host-only deep copy of scenario [hidden] configuration. Never expose to agents."""
        return _plain_copy(self._hidden_config)

    def public_locations(self) -> dict[str, dict[str, Any]]:
        return {
            cid: {"slot": [loc[0], loc[1]] if (loc := self.world.carrier_location(cid)) is not None else None, "port_id": self.slot_to_port.get(loc) if loc is not None else None}
            for cid in sorted(self.world.carrier_ids())
        }

    def public_snapshot(self) -> dict[str, Any]:
        """S2-safe public snapshot for agent queries, dry-run inspection, and downstream CLI/MCP wiring."""
        w_view = self.world.inspect()
        slots_public: dict[str, dict[str, Any]] = {}
        for slot_key in sorted(self.world.slot_keys()):
            owner, sid = slot_key
            slot_view = w_view["slots"][owner][sid]
            cap = self.world.slot_capability(slot_key)
            default_bench = sorted(
                _wp.allowed_empty_carrier_formats(
                    SUPPORTED_EMPTY_CARRIER_FORMATS, allow_vial_2ml=self.hplc1260_empty_custody,
                    allow_mya_10ml=self.mya4_empty_custody, allow_tzero_pan=self.dsc2500_empty_custody,
                    allow_full_families=self.unified_full_families,
                )
            )
            accepts = _gm.slot_public_accepts(owner, self.adapters, list(cap.accepted_formats) if cap is not None else list(self._bench_port_accepts.get(slot_key, default_bench)))
            port_id = self.slot_to_port.get(slot_key, f"{owner}.{sid}")
            slots_public[port_id] = {
                "slot": [owner, sid], "port_id": port_id,
                "available": bool(slot_view["available"]), "occupant": slot_view["occupant"], "accepts": accepts,
            }
        return {
            "schema_version": UNIFIED_WORLD_SCHEMA_VERSION, "world_backend": UNIFIED_WORLD_BACKEND,
            "session_id": self.session_id, "world_id": w_view["world_id"],
            "task_id": self.task_id, "task_version": self.task_version, "brief": self.brief,
            "layout_id": self.layout_id, "families": list(self.families),
            "time_s": w_view["time_s"], "time_us": w_view["time_us"],
            "locations": self.public_locations(), "slots": slots_public,
            "carriers": w_view["carriers"], "devices": _gm.project_world_devices(w_view["devices"], self.adapters, time_s=w_view["time_s"]),
            "device_capabilities": {dev_id: cap.to_public_dict() for dev_id, cap in sorted(self.device_capabilities.items())},
        }

    def panel_projection_snapshot(self) -> dict[str, Any]:
        """Minimal public slot/carrier snapshot aligned with ``project_world_slots_to_panel_stage``."""
        w_view = self.world.inspect()
        return {
            "slots": {sk: self.world.occupant(sk) for sk in sorted(self.world.slot_keys())},
            "carriers": {
                cid: {"carrier_id": cid, "format": cd["format"], "category": cd["category"], "label": cd["label"], "sealed": bool(cd["sealed"])}
                for cid, cd in sorted(w_view["carriers"].items())
            },
        }

    def host_truth(self) -> dict[str, Any]:
        """Host-only evaluator truth combining ``LabWorld.truth()``, host replay binding, and hidden config."""
        return {"session_id": self.session_id, "host_input_manifest": self.host_input_manifest, "public_manifest": _plain_copy(self.public_manifest), "hidden_config": self.host_hidden_config, "world_truth": self.world.truth()}


def _summarize_adapter_capabilities(world: LabWorld, dev: _ParsedDeviceSpec, adapter: Any) -> DeviceCapabilitySummary:
    if _fr.is_full_family_adapter(adapter):
        fam, caps, slot_caps, hmode, ops = _fr.summarize_full_family_capabilities(world, dev.device_id, dev.asset, adapter, dev.official_ops)
        return DeviceCapabilitySummary(dev.device_id, dev.asset, fam, caps, _freeze_value(slot_caps), hmode, ops)
    if dev.asset == _gm.GRIDION_ASSET_ID:
        assert isinstance(adapter, _gm.WorldGridIONEmptyAdapter)
        return DeviceCapabilitySummary(dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset], _gm.gridion_monitor_capabilities(), _freeze_value(_gm.gridion_slot_cap_summaries(adapter)), _gm.GRIDION_HANDOFF_MODE, False)
    slot_caps = {
        sc.slot_id: {"accepted_formats": tuple(sc.accepted_formats), "require_access_open": bool(sc.require_access_open), "access_field": sc.access_field, "allow_while_running": bool(sc.allow_while_running)}
        for sc in adapter.slot_capabilities() if isinstance(sc, SlotCapability)
    }
    if dev.asset == _sc.SHAKER_ASSET_ID:
        return DeviceCapabilitySummary(dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset], _sc.shaker_catalog_capabilities(), _freeze_value(slot_caps), _sc.SHAKER_HANDOFF_MODE, False)
    if dev.asset == _hc.HPLC1260_ASSET_ID:
        return DeviceCapabilitySummary(dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset], _hc.hplc1260_custody_capabilities(), _freeze_value(slot_caps), _hc.HPLC1260_HANDOFF_MODE, False)
    if dev.asset == _mc.MYA4_ASSET_ID:
        return DeviceCapabilitySummary(dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset], _mc.mya4_custody_capabilities(), _freeze_value(slot_caps), _mc.MYA4_HANDOFF_MODE, False)
    if dev.asset == _dc.DSC2500_ASSET_ID:
        return DeviceCapabilitySummary(dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset], _dc.dsc2500_custody_capabilities(), _freeze_value(slot_caps), _dc.DSC2500_HANDOFF_MODE, True)
    is_reader = dev.asset == READER_ASSET_ID
    return DeviceCapabilitySummary(
        dev.device_id, dev.asset, _ASSET_FAMILY[dev.asset],
        _reader_catalog_capabilities() if is_reader else _kbf_catalog_capabilities(),
        _freeze_value(slot_caps), "vertical_plate_tray" if is_reader else "manual_or_virtual_only", bool(adapter.official_ops),
    )


def _verify_built_session(session: UnifiedWorldSession, inputs: UnifiedWorldInputs) -> None:
    world, slot_index = session.world, session.slot_index
    world.check_invariants()
    slot_index.check_invariants()
    assert world.time_us == 0, f"Initial unified session clock must start at 0 us, got {world.time_us}"
    expected = {c.carrier_id: c.slot_key for c in inputs.carriers}
    for device, adapter in session.adapters.items():
        for slot in getattr(adapter, "INTERNAL_CONSUMABLE_SLOTS", ()):
            cid = f"{device}__{slot}"
            if cid in expected or adapter.internal_carrier_ids.get(slot) != cid:
                _fail("InvalidConfig", "Invalid managed carrier identity")
            expected[cid] = (device, slot)
    expected_cids = sorted(expected)
    occupied = {sk: occ for sk, occ in world.slots.items() if occ is not None}
    if len(occupied) != len(expected) or sorted(world.carrier_ids()) != expected_cids or sorted(slot_index.carrier_ids()) != expected_cids:
        _fail("InvalidConfig", "Unexpected initial carriers")
    for cid, slot in expected.items():
        if occupied.get(slot) != cid or world.carrier_location(cid) != slot or slot_index.carrier_location(cid) != slot:
            _fail("InvalidConfig", "Unexpected initial carrier location")

    for dev in inputs.devices:
        adapter, cap_summary = session.adapters[dev.device_id], session.device_capabilities[dev.device_id]
        if _fr.is_full_family_adapter(adapter):
            assert world.has_device(dev.device_id) and world.get_device(dev.device_id) is adapter
        elif dev.asset == READER_ASSET_ID:
            assert isinstance(adapter, WorldAbsorbanceReaderAdapter) and cap_summary.capabilities == _reader_catalog_capabilities()
            assert cap_summary.official_ops is False and adapter.official_ops is False
            assert world.device_slots(dev.device_id) == ((dev.device_id, READER_SLOT_ID),)
            sc = world.slot_capability((dev.device_id, READER_SLOT_ID))
            assert sc is not None and sc.accepted_formats == ("microplate_96",) and sc.require_access_open
        elif dev.asset == _sc.SHAKER_ASSET_ID:
            _sc.verify_shaker_built_device(world, dev.device_id, adapter, cap_summary)
        elif dev.asset == _gm.GRIDION_ASSET_ID:
            _gm.verify_gridion_built_device(world, dev.device_id, adapter, cap_summary)
        elif dev.asset == _hc.HPLC1260_ASSET_ID:
            _hc.verify_hplc1260_built_device(world, dev.device_id, adapter, cap_summary)
        elif dev.asset == _mc.MYA4_ASSET_ID:
            _mc.verify_mya4_built_device(world, dev.device_id, adapter, cap_summary)
        elif dev.asset == _dc.DSC2500_ASSET_ID:
            _dc.verify_dsc2500_built_device(world, dev.device_id, adapter, cap_summary)
        else:
            assert isinstance(adapter, WorldKBFAdapter) and cap_summary.capabilities == _kbf_catalog_capabilities()
            assert cap_summary.official_ops == bool(adapter.official_ops)
            assert len(world.device_slots(dev.device_id)) == len(KBF_SLOT_IDS)
            sc = world.slot_capability((dev.device_id, "1"))
            assert sc is not None and sc.accepted_formats == KBF_INERT_FORMATS and sc.require_access_open == bool(adapter.official_ops)

    pub = session.public_snapshot()
    assert sorted(pub["locations"].keys()) == expected_cids
    for cid, slot in expected.items():
        assert pub["locations"][cid]["slot"] == list(slot)
    _assert_no_hidden_leak(pub, path="public_snapshot")
    _assert_no_hidden_leak(session.public_manifest, path="public_manifest")
    _assert_no_hidden_leak(world.inspect(), path="world.inspect")


def build_unified_world_session(
    scenario: Path | str | bytes | Mapping[str, Any], *,
    layout: Path | str | bytes | Mapping[str, Any] | None = None,
    base_dir: Path | None = None, session_id: str | None = None, require_two_family: bool = False,
) -> UnifiedWorldSession:
    """Validate raw TOML inputs and construct a real two-family empty-carrier ``UnifiedWorldSession``."""
    inputs = validate_unified_world_inputs(scenario, layout=layout, base_dir=base_dir, require_two_family=require_two_family)
    sid = _req_str(session_id, "session_id") if session_id is not None else uuid4().hex
    world = LabWorld(world_id=f"{inputs.task_id}_v{inputs.task_version}", slots=tuple(p.slot_key for p in inputs.bench_ports), seed=inputs.hidden_seed, ambient_conditions=inputs.ambient_conditions, lineage=inputs.lineage_mode, public_meta=_plain_copy(inputs.public_extra_meta), hidden_meta={"scenario_sha256": inputs.host_scenario_sha256, "public_scenario_sha256": inputs.public_scenario_sha256, "layout_sha256": inputs.layout_sha256})

    adapters: dict[str, _UnifiedAdapter] = {}
    capabilities: dict[str, DeviceCapabilitySummary] = {}
    for dev in inputs.devices:
        dev_hidden = _plain_copy(inputs.hidden_stations.get(dev.device_id, {}))
        dev_faults = _plain_copy(inputs.hidden_faults.get(dev.device_id, {}))
        dev_seed = f"{inputs.hidden_seed}:{dev.device_id}"
        adapter: _UnifiedAdapter | None = None
        try:
            if inputs.unified_full_families and dev.asset not in (READER_ASSET_ID, KBF_ASSET_ID):
                adapter = _fr.register_full_family_adapter(
                    world, device_id=dev.device_id, asset=dev.asset, official_ops=dev.official_ops, dev_seed=dev_seed,
                    ambient_c=float(inputs.ambient_conditions.temperature_c or 22.0), public_meta=_plain_copy(dev.public_meta),
                    dev_hidden=dev_hidden, dev_faults=dev_faults, existing_adapters=adapters,
                )
            elif dev.asset == READER_ASSET_ID:
                reader_kwargs: dict[str, Any] = {
                    "seed": dev_seed, "timed": dev.timed, "fixed_focus": dev.fixed_focus,
                    "parameters": _plain_copy(dev.parameters), "fault_on_read": next(iter(dev_faults.keys()), None),
                    "public_meta": _plain_copy(dev.public_meta), **{k: deepcopy(dev_hidden[k]) for k in _READER_HIDDEN_KEYS if k in dev_hidden},
                }
                adapter = WorldAbsorbanceReaderAdapter.register_in(world, dev.device_id, **reader_kwargs)
            elif dev.asset == _sc.SHAKER_ASSET_ID:
                adapter = _sc.register_shaker_adapter(world, dev.device_id, dev_seed=dev_seed, parameters=_plain_copy(dev.parameters), public_meta=_plain_copy(dev.public_meta), dev_hidden=dev_hidden, dev_faults=dev_faults)
            elif dev.asset == _gm.GRIDION_ASSET_ID:
                adapter = _gm.register_gridion_adapter(world, dev.device_id, dev_hidden=dev_hidden)
            elif dev.asset == _hc.HPLC1260_ASSET_ID:
                adapter = _hc.register_hplc1260_adapter(world, dev.device_id, public_meta=_plain_copy(dev.public_meta), dev_hidden=dev_hidden)
            elif dev.asset == _mc.MYA4_ASSET_ID:
                adapter = _mc.register_mya4_adapter(world, dev.device_id, public_meta=_plain_copy(dev.public_meta), dev_hidden=dev_hidden)
            elif dev.asset == _dc.DSC2500_ASSET_ID:
                adapter = _dc.register_dsc2500_adapter(world, dev.device_id, public_meta=_plain_copy(dev.public_meta), dev_hidden=dev_hidden)
            else:
                kbf_env = dev_hidden.get("environment") or {"temperature_c": inputs.ambient_conditions.temperature_c, "relative_humidity": inputs.ambient_conditions.relative_humidity}
                combined_faults = {**dev_faults, **dict(dev_hidden.get("faults", {}))}
                adapter = attach_kbf_to_world(world, device_id=dev.device_id, official_ops=dev.official_ops, seed=dev_seed, environment=kbf_env, accepted_formats=KBF_INERT_FORMATS, faults=combined_faults or None, anchor_slot_id=dev.anchor_slot_id)
        except (DeviceFault, ValueError, TypeError, KeyError):
            adapter = None
        if adapter is None:
            _fail("InvalidConfig", f"Invalid device configuration for {dev.device_id!r} ({dev.asset})")
        adapters[dev.device_id] = adapter
        capabilities[dev.device_id] = _summarize_adapter_capabilities(world, dev, adapter)

    blank_optics = (
        {str(wl): 0.0 for wl in sorted({int(w) for a in adapters.values() if isinstance(a, WorldAbsorbanceReaderAdapter) for w in a.inspect()["wavelengths_nm"]})}
        if inputs.reader_blank_jobs else None
    )
    hidden_carriers = inputs.raw_hidden.get("carriers", {}) if isinstance(inputs.raw_hidden, Mapping) else {}
    for cspec in inputs.carriers:
        seal_kw = ("sealed" if cspec.sealed else "none") if cspec.sealed is not None else None
        opt_kw = {"extinction_per_mM_cm": dict(blank_optics)} if (blank_optics is not None and cspec.format == "microplate_96") else {}
        if inputs.unified_full_families or inputs.inert_depth_sampling:
            hcfg = hidden_carriers.get(cspec.carrier_id) if isinstance(hidden_carriers, Mapping) else None
            carrier = _fr.build_seeded_family_carrier(cspec.carrier_id, cspec.format, seal=seal_kw, label=cspec.label, public_meta=_plain_copy(cspec.public_meta), hidden_carrier_cfg=hcfg, opt_kw=opt_kw)
        else:
            carrier = _wp.build_unified_empty_carrier(cspec.carrier_id, cspec.format, seal=seal_kw, label=cspec.label, public_meta=_plain_copy(cspec.public_meta), opt_kw=opt_kw)
        _wp.seat_unified_empty_carrier(world, adapters, carrier, cspec.slot_key)

    port_to_slot = {p.port_id: p.slot_key for p in (*inputs.bench_ports, *inputs.device_ports)}
    slot_to_port = {p.slot_key: p.port_id for p in (*inputs.bench_ports, *inputs.device_ports)}
    bench_accepts = {p.slot_key: p.accepts for p in inputs.bench_ports}
    for sk in world.slot_keys():
        if sk not in slot_to_port:
            pid = f"{sk[0]}.{sk[1]}"
            slot_to_port[sk] = pid
            port_to_slot.setdefault(pid, sk)

    session = UnifiedWorldSession(
        session_id=sid, inputs=inputs, world=world, adapters=adapters, device_capabilities=capabilities,
        port_to_slot=port_to_slot, slot_to_port=slot_to_port, bench_port_accepts=bench_accepts,
    )
    _verify_built_session(session, inputs)
    return session


__all__ = [
    "DEFAULT_WORLD_BACKEND", "DeviceCapabilitySummary", "LEGACY_WORLD_BACKEND", "SUPPORTED_EMPTY_CARRIER_FORMATS",
    "SUPPORTED_UNIFIED_ASSETS", "UNIFIED_WORLD_BACKEND", "UNIFIED_WORLD_SCHEMA_VERSION", "UnifiedWorldConfigError",
    "UnifiedWorldInputs", "UnifiedWorldSession", "WORLD_BACKENDS", "WorldBackend", "WorldBackendResolution",
    "build_unified_world_session", "load_raw_toml", "resolve_layout_path", "resolve_world_backend", "route_scenario_backend", "validate_unified_world_inputs",
]
