"""Opt-in CLI and official_ops station adapters for all 15 Wave R1 + R2 + R3 SimReady SBS instruments.

Registers all 10 Wave R1, 3 Wave R2, and 2 Wave R3 instruments in both ``OPT_IN_STATIONS``
(``layout_opt_in=True``) and ``OPT_IN_MODES[(asset, "official_ops")]``, and exports
``attach_simready_device`` for unified ``LabWorld`` full-family sessions.

Design invariants:
- Cold-import safe: zero top-level imports of batch simulator modules (imports
  ``world_simready_r1_adapters``, ``world_simready_r2_adapters``,
  ``world_simready_r3_adapters``, and ``simready_sbs_stations`` lazily inside functions).
- Public-only simulator access: zero private (``_...``) attribute accesses on external
  objects, passing ``validate_cli_guard`` cleanly.
- Strict S2 isolation: all returned receipts pass through plain JSON-safe public
  sanitization and strip any hidden/truth keys.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite
from typing import Any

from labdojo.simulator.device_commands import DEFINED_ERRORS, DefinedExecutionError, ValidationError, arg

from . import register
from .common import Station, StationAction


LIQUID_HANDLER_R1_ASSETS: tuple[str, ...] = (
    "hamilton_microlab_star",
    "beckman_biomek_i5_i7",
    "tecan_fluent_evo",
    "integra_viaflo_96",
    "spt_dragonfly_discovery",
    "spt_mosquito_hv",
)
CENTRIFUGE_R1_ASSETS: tuple[str, ...] = (
    "agilent_vspin_centrifuge",
    "bionex_hig_centrifuge",
)
INCUBATOR_R1_ASSETS: tuple[str, ...] = (
    "thermo_cytomat_incubator",
)
THERMAL_SHAKE_R1_ASSETS: tuple[str, ...] = (
    "inheco_scila_odtc_thermoshake",
)
SIMREADY_R1_ASSETS: tuple[str, ...] = (
    *LIQUID_HANDLER_R1_ASSETS,
    *CENTRIFUGE_R1_ASSETS,
    *INCUBATOR_R1_ASSETS,
    *THERMAL_SHAKE_R1_ASSETS,
)
CARTERRA_R2_ASSETS: tuple[str, ...] = ("carterra_lsa_lsaxt",)
LABCHIP_R2_ASSETS: tuple[str, ...] = ("revvity_labchip_gxii_touch",)
AURA_R2_ASSETS: tuple[str, ...] = ("waters_halo_aura_plus",)
SIMREADY_R2_ASSETS: tuple[str, ...] = (
    *CARTERRA_R2_ASSETS,
    *LABCHIP_R2_ASSETS,
    *AURA_R2_ASSETS,
)
BIG_TUNA_R3_ASSETS: tuple[str, ...] = ("unchained_big_tuna",)
BIOXP_R3_ASSETS: tuple[str, ...] = ("telesis_bioxp_9600",)
SIMREADY_R3_ASSETS: tuple[str, ...] = (
    *BIG_TUNA_R3_ASSETS,
    *BIOXP_R3_ASSETS,
)
ASSETS: tuple[str, ...] = (*SIMREADY_R1_ASSETS, *SIMREADY_R2_ASSETS, *SIMREADY_R3_ASSETS)

_HIDDEN_FORBIDDEN_KEYS: frozenset[str] = frozenset((
    "hidden",
    "hidden_meta",
    "hidden_state",
    "truth",
    "machine_params",
    "waste_ledger",
    "consumable_ledger",
    "job_ledger",
    "physical_positions",
    "step_truths",
))

_VOLUME_BOUNDS_UL: dict[str, tuple[float, float]] = {
    "hamilton_microlab_star": (0.5, 1000.0),
    "beckman_biomek_i5_i7": (0.5, 1000.0),
    "tecan_fluent_evo": (0.5, 1000.0),
    "integra_viaflo_96": (0.5, 1250.0),
    "spt_dragonfly_discovery": (0.2, 4000.0),
    "spt_mosquito_hv": (0.5, 5.0),
}
_RCF_BOUNDS_G: dict[str, tuple[float, float]] = {
    "agilent_vspin_centrifuge": (100.0, 3120.0),
    "bionex_hig_centrifuge": (100.0, 5000.0),
}
_FAULTS_BY_GROUP: dict[str, dict[str, str]] = {
    "liquid": {
        "DoorOpen": "close the front safety shield before running transfer_batch",
        "SlotEmpty": "load source and target SBS plates onto deck slots",
        "ConsumableExhausted": "call reload_consumables before continuing",
        "DeviceBusy": "wait for the active job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check transfer volume and liquid_class against vendor specs",
    },
    "centrifuge": {
        "DoorOpen": "close the centrifuge door before calling start_spin",
        "SlotEmpty": "load balanced SBS plates into both bucket_1 and bucket_2",
        "ImbalanceInterlock": "seat a counterweight plate in the opposite bucket",
        "rotor_imbalance": "call recover, open access, and rebalance bucket_1 and bucket_2",
        "DeviceBusy": "wait for the active spin job or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check rcf_g, duration_s, and temperature_c bounds",
    },
    "incubator": {
        "InvalidParameter": "check temperature_c (4..50), co2_pct (0..20), relative_humidity (0.40..0.95), and duration_s > 0",
        "DeviceBusy": "wait for the active incubation job or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
    },
    "inheco": {
        "SlotEmpty": "load an SBS plate onto odtc_block or thermoshake before starting",
        "InvalidParameter": "check ODTC block/lid temperature, ThermoShake rpm/temperature, and duration_s > 0",
        "DeviceBusy": "wait for the active job or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
    },
    "carterra": {
        "DoorOpen": "close the front door before starting print_array or run_kinetics",
        "DoorClosed": "open the front door before loading or unloading plates or sensor chips",
        "NoSensorChip": "latch a sensor chip (HC30M, HC200M, CMD200M, or LHC) before running",
        "SlotEmpty": "load an SBS 96- or 384-well plate onto plate_nest",
        "DeviceBusy": "wait for the active SPR job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check flow rate, contact/dissociation times, deck temperature, and cycle specs",
    },
    "labchip": {
        "DoorOpen": "close the access door before calling prime_chip or run_plate",
        "DoorClosed": "open the access door before loading or unloading plates or LabChip cartridges",
        "NoChipLoaded": "call load_chip before priming or plate electrophoresis",
        "SlotEmpty": "load an SBS 96- or 384-well plate onto plate_nest",
        "DeviceBusy": "wait for the active CE job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check assay_mode, separation_voltage_v, sip_time_s, and well names",
    },
    "aura": {
        "DoorOpen": "close the enclosure door before acquire_blank_background or filter_and_image",
        "DoorClosed": "open the enclosure door before loading or unloading 96-well membrane plates",
        "SlotEmpty": "load a 96-well SBS filter membrane plate onto plate_nest",
        "WrongFormat": "Waters Halo Aura+ accepts 96-well SBS filter plates only",
        "DeviceBusy": "wait for the active imaging job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check filter_volume_ul, channels, min_size_um, and well names",
    },
    "big_tuna": {
        "InterlockOpen": "close the front sash door before pressurizing Big Tuna",
        "InterlockClosed": "open the front sash door before loading or unloading SBS filter, buffer, or waste plates",
        "NoCarrierSeated": "load SBS 96-well filter_plate and buffer_plate before running",
        "IncompatibleCarrierFormat": "Unchained Labs Big Tuna accepts ANSI/SLAS SBS 96-well plates only",
        "WrongFormat": "use an ANSI/SLAS SBS 96-well microplate",
        "DeviceBusy": "wait for the active ultrafiltration job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check mwco_kda, pressure_psi (15..60), orbital_rpm (0..300), cycles, and well names",
    },
    "bioxp": {
        "InterlockOpen": "close the front protective hood before starting DNA or mRNA synthesis",
        "InterlockClosed": "open the front protective hood before loading or unloading deck plates",
        "NoCarrierSeated": "load SBS 96-well reagent_cartridge and output_plate before starting synthesis",
        "IncompatibleCarrierFormat": "BioXp 9600 accepts ANSI/SLAS SBS 96-well plates only",
        "WrongFormat": "use an ANSI/SLAS SBS 96-well microplate",
        "DeviceBusy": "wait for the active synthesis job to finish or cancel it",
        "DeviceFaulted": "call recover to clear the faulted state",
        "NotFaulted": "recover is only accepted while faulted",
        "InvalidParameter": "check target_length_bp, transcript_length_nt, reaction_volume_ul (20..100), temperature, and well names",
    },
}


def sanitize_public_receipt(value: Any) -> Any:
    """Recursively return a plain JSON-safe public payload with zero evaluator keys."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if isfinite(value) else None
    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            skey = str(key)
            if skey in _HIDDEN_FORBIDDEN_KEYS or skey.startswith("_"):
                continue
            clean[skey] = sanitize_public_receipt(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize_public_receipt(item) for item in value]
    return str(value)


def attach_simready_device(
    world: Any,
    asset_id: str,
    *,
    device_id: str | None = None,
    seed: int = 0,
    ambient_c: float = 22.0,
    ambient_rh: float = 0.45,
    public_meta: Mapping[str, Any] | None = None,
    hidden_meta: Mapping[str, Any] | None = None,
) -> Any:
    """Lazily instantiate and attach one of the 15 Wave R1+R2+R3 SimReady adapters onto ``world``."""
    if asset_id in SIMREADY_R3_ASSETS:
        from labdojo.simulator.world_simready_r3_adapters import create_simready_r3_adapter

        return create_simready_r3_adapter(
            asset_id,
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )
    if asset_id in SIMREADY_R2_ASSETS:
        from labdojo.simulator.world_simready_r2_adapters import create_simready_r2_adapter

        return create_simready_r2_adapter(
            asset_id,
            device_id=device_id,
            world=world,
            seed=seed,
            ambient_c=ambient_c,
            public_meta=public_meta,
            hidden_meta=hidden_meta,
        )

    from labdojo.simulator.world_simready_r1_adapters import create_simready_r1_adapter

    return create_simready_r1_adapter(
        asset_id,
        device_id=device_id,
        world=world,
        seed=seed,
        ambient_c=ambient_c,
        ambient_rh=ambient_rh,
        public_meta=public_meta,
        hidden_meta=hidden_meta,
    )


def _lazy_manual(asset_id: str) -> dict[str, Any]:
    from labdojo.simulator import simready_sbs_stations as sim_mod

    return sim_mod.manual(asset_id)


def _lazy_catalog_entry(asset_id: str) -> dict[str, Any]:
    from labdojo.simulator import simready_sbs_stations as sim_mod

    return sim_mod.catalog_entry(asset_id)


def _unified_adapter_for(session: Any, device: str) -> Any | None:
    unified = getattr(session, "unified_session", None)
    if unified is None:
        return None
    adapters = getattr(unified, "adapters", None)
    if isinstance(adapters, Mapping):
        return adapters.get(device)
    return None


def _raise_from_adapter_error(exc: Exception, device: str, action: str) -> None:
    error_id = getattr(exc, "error_id", None)
    if isinstance(error_id, str) and error_id:
        message = getattr(exc, "message", str(exc))
        fix = getattr(exc, "fix", None) or f"inspect {device} status and preconditions before {action}"
        if error_id == "InvalidParameter":
            raise ValidationError("arguments", message, fix) from None
        if error_id in DEFINED_ERRORS:
            raise DefinedExecutionError(error_id, message, fix) from None
        raise DefinedExecutionError("CommandRejected", f"{error_id}: {message}", fix) from None
    raise ValidationError("arguments", str(exc), f"check arguments for {device}.{action}") from None


def _zero_costs(_values: Mapping[str, Any]) -> dict[str, Any]:
    return {}


def _no_arguments(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
    return {}


def _legacy_public_state(session: Any, device: str) -> dict[str, Any]:
    entry = session.workcell.devices.get(device, {}) if hasattr(session, "workcell") else {}
    return sanitize_public_receipt({
        "device_id": device,
        "asset_id": entry.get("asset", device),
        "state": "idle",
        "attached": False,
        "parameters": dict(entry.get("parameters", {})),
    })


def _apply_get_status(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        return sanitize_public_receipt(adapter.inspect())
    return _legacy_public_state(session, device)


def _apply_open_access(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        try:
            return sanitize_public_receipt(adapter.open_access())
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "open_access")
    return sanitize_public_receipt({**_legacy_public_state(session, device), "access_open": True})


def _apply_close_access(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        try:
            return sanitize_public_receipt(adapter.close_access())
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "close_access")
    return sanitize_public_receipt({**_legacy_public_state(session, device), "access_open": False})


def _apply_recover(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        try:
            return sanitize_public_receipt(adapter.recover())
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "recover")
    raise DefinedExecutionError(
        "CommandRejected",
        f"NotFaulted: {device} is not faulted",
        "recover only after a device fault",
    )


def _apply_transfer_batch(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        raise DefinedExecutionError(
            "CommandRejected",
            f"{device} requires a unified LabWorld session to run transfer_batch",
            "enable unified_full_families = true in the scenario",
        )
    kwargs = {k: v for k, v in values.items() if v is not None}
    try:
        return sanitize_public_receipt(adapter.transfer_batch(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, "transfer_batch")
    return {}


def _apply_reload_consumables(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        try:
            return sanitize_public_receipt(adapter.reload_consumables(count=values.get("count")))
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "reload_consumables")
    return sanitize_public_receipt({**_legacy_public_state(session, device), "consumables_reloaded": True})


def _apply_start_spin(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        raise DefinedExecutionError(
            "CommandRejected",
            f"{device} requires a unified LabWorld session to run start_spin",
            "enable unified_full_families = true in the scenario",
        )
    kwargs = {k: v for k, v in values.items() if v is not None}
    try:
        return sanitize_public_receipt(adapter.start_spin(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, "start_spin")
    return {}


def _apply_set_environment(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        kwargs = {k: v for k, v in values.items() if v is not None}
        try:
            return sanitize_public_receipt(adapter.set_environment(**kwargs))
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "set_environment")
    return sanitize_public_receipt({**_legacy_public_state(session, device), "environment": dict(values)})


def _apply_start_incubation(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        raise DefinedExecutionError(
            "CommandRejected",
            f"{device} requires a unified LabWorld session to run start_incubation",
            "enable unified_full_families = true in the scenario",
        )
    kwargs = {k: v for k, v in values.items() if v is not None}
    try:
        return sanitize_public_receipt(adapter.start_incubation(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, "start_incubation")
    return {}


def _apply_open_odtc_lid(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        try:
            return sanitize_public_receipt(adapter.open_odtc_lid())
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "open_odtc_lid")
    return sanitize_public_receipt({**_legacy_public_state(session, device), "odtc_lid_closed": False})


def _apply_close_odtc_lid(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is not None:
        kwargs = {k: v for k, v in values.items() if v is not None}
        try:
            return sanitize_public_receipt(adapter.close_odtc_lid(**kwargs))
        except Exception as exc:
            _raise_from_adapter_error(exc, device, "close_odtc_lid")
    return sanitize_public_receipt({
        **_legacy_public_state(session, device),
        "odtc_lid_closed": True,
        "odtc_lid_temperature_c": float(values.get("lid_temperature_c", 105.0)),
    })


def _apply_start_thermal_cycle(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        raise DefinedExecutionError(
            "CommandRejected",
            f"{device} requires a unified LabWorld session to run start_thermal_cycle",
            "enable unified_full_families = true in the scenario",
        )
    kwargs = {k: v for k, v in values.items() if v is not None}
    try:
        return sanitize_public_receipt(adapter.start_thermal_cycle(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, "start_thermal_cycle")
    return {}


def _apply_start_shake(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        raise DefinedExecutionError(
            "CommandRejected",
            f"{device} requires a unified LabWorld session to run start_shake",
            "enable unified_full_families = true in the scenario",
        )
    kwargs = {k: v for k, v in values.items() if v is not None}
    try:
        return sanitize_public_receipt(adapter.start_shake(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, "start_shake")
    return {}


def _apply_r2_sync_or_job(
    session: Any,
    device: str,
    action: str,
    values: Mapping[str, Any],
    *,
    require_unified: bool,
    legacy_extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    adapter = _unified_adapter_for(session, device)
    if adapter is None:
        if require_unified:
            raise DefinedExecutionError(
                "CommandRejected",
                f"{device} requires a unified LabWorld session to run {action}",
                "enable unified_full_families = true in the scenario",
            )
        return sanitize_public_receipt({**_legacy_public_state(session, device), **dict(legacy_extra or {})})
    kwargs = {k: v for k, v in values.items() if v is not None}
    method = getattr(adapter, action)
    try:
        return sanitize_public_receipt(method(**kwargs))
    except Exception as exc:
        _raise_from_adapter_error(exc, device, action)
    return {}


def _apply_load_sensor_chip(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "load_sensor_chip", values, require_unified=False,
        legacy_extra={"sensor_chip_latched": True, "sensor_chip_type": values.get("chip_type", "HC30M")},
    )


def _apply_unload_sensor_chip(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "unload_sensor_chip", {}, require_unified=False,
        legacy_extra={"sensor_chip_latched": False, "sensor_chip_type": None},
    )


def _apply_set_deck_temperature(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "set_deck_temperature", values, require_unified=False,
        legacy_extra={"deck_temperature_c": values.get("temperature_c", 25.0)},
    )


def _apply_print_array(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "print_array", values, require_unified=True)


def _apply_run_kinetics(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "run_kinetics", values, require_unified=True)


def _apply_load_chip(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "load_chip", values, require_unified=False,
        legacy_extra={"chip_loaded": True, "chip_type": values.get("chip_type", "DNA_5K")},
    )


def _apply_unload_chip(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "unload_chip", {}, require_unified=False,
        legacy_extra={"chip_loaded": False, "chip_type": None},
    )


def _apply_prime_chip(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "prime_chip", values, require_unified=True)


def _apply_run_plate(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "run_plate", values, require_unified=True)


def _apply_acquire_blank_background(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "acquire_blank_background", values, require_unified=True)


def _apply_filter_and_image(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "filter_and_image", values, require_unified=True)


def _apply_set_membrane_mwco(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "set_membrane_mwco", values, require_unified=False,
        legacy_extra={"mwco_kda": values.get("mwco_kda", 30.0), "membrane_prewet": False},
    )


def _apply_prewet_membrane(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "prewet_membrane", values, require_unified=True)


def _apply_run_buffer_exchange(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "run_buffer_exchange", values, require_unified=True)


def _apply_concentrate_wells(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "concentrate_wells", values, require_unified=True)


def _apply_lock_cycler_lid(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "lock_cycler_lid", {}, require_unified=False,
        legacy_extra={"cycler_lid_locked": True},
    )


def _apply_unlock_cycler_lid(session: Any, device: str, _values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "unlock_cycler_lid", {}, require_unified=False,
        legacy_extra={"cycler_lid_locked": False},
    )


def _apply_configure_cartridge_lot(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(
        session, device, "configure_cartridge_lot", values, require_unified=False,
        legacy_extra={
            "cartridge_lot_id": values.get("lot_id", "LOT-DEFAULT"),
            "cartridge_expiry_s": values.get("expiry_s", 0.0),
            "cartridge_reactions_remaining": values.get("remaining_reactions", 96),
        },
    )


def _apply_synthesize_dna(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "synthesize_dna", values, require_unified=True)


def _apply_synthesize_mrna(session: Any, device: str, values: Mapping[str, Any]) -> dict[str, Any]:
    return _apply_r2_sync_or_job(session, device, "synthesize_mrna", values, require_unified=True)


def _make_common_actions() -> dict[str, StationAction]:
    return {
        "open_access": StationAction(
            name="open_access",
            description="Open the front safety shield, enclosure door, or transfer gate for SBS carrier handoff.",
            synchronous=True,
            needs_plate=False,
            allow_faulted=True,
            arguments=_no_arguments,
            costs=_zero_costs,
            duration=None,
            apply=_apply_open_access,
            preconditions="Instrument is idle or faulted (not running).",
            returns={"device_id": {"description": "instrument instance ID"}, "state": {"description": "instrument state"}},
        ),
        "close_access": StationAction(
            name="close_access",
            description="Close the safety shield, enclosure door, or transfer gate to engage the run interlock.",
            synchronous=True,
            needs_plate=False,
            allow_faulted=True,
            arguments=_no_arguments,
            costs=_zero_costs,
            duration=None,
            apply=_apply_close_access,
            preconditions="Instrument is idle or faulted (not running).",
            returns={"device_id": {"description": "instrument instance ID"}, "state": {"description": "instrument state"}},
        ),
        "get_status": StationAction(
            name="get_status",
            description="Query the sanitized public state and confirmed SBS slot occupancy of this instrument.",
            synchronous=True,
            needs_plate=False,
            allow_faulted=True,
            arguments=_no_arguments,
            costs=_zero_costs,
            duration=None,
            apply=_apply_get_status,
            preconditions="Always available.",
            returns={"device_id": {"description": "instrument instance ID"}, "state": {"description": "idle, running, or faulted"}},
        ),
        "recover": StationAction(
            name="recover",
            description="Reset a faulted instrument back to idle after resolving the cause.",
            synchronous=True,
            needs_plate=False,
            allow_faulted=True,
            arguments=_no_arguments,
            costs=_zero_costs,
            duration=None,
            apply=_apply_recover,
            preconditions="Instrument is currently in faulted state.",
            returns={"device_id": {"description": "instrument instance ID"}, "state": {"description": "reset instrument state"}},
        ),
    }


def _liquid_handler_actions(asset_id: str) -> dict[str, StationAction]:
    lo_ul, hi_ul = _VOLUME_BOUNDS_UL[asset_id]

    def _transfer_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "transfers": arg("array", "Non-empty list of SBS transfer specifications.", required=True),
            "liquid_class": arg(
                "string",
                "Nominal liquid class for the batch (default water).",
                required=False,
                enum=("water", "ethanol_80", "glycerol_50"),
            ),
            "tip_policy": arg(
                "string",
                "Tip or positive-displacement syringe reuse policy (default new).",
                required=False,
                enum=("new", "reuse"),
            ),
            "aspirate_flow_ul_s": arg("number", "Optional aspiration flow rate.", unit="uL/s", required=False, minimum=1.0, maximum=300.0),
            "dispense_flow_ul_s": arg("number", "Optional dispense flow rate.", unit="uL/s", required=False, minimum=1.0, maximum=300.0),
            "aspirate_height_mm": arg("number", "Aspiration height above well bottom (default 1.0 mm).", unit="mm", required=False, minimum=0.0, maximum=10.0),
            "dispense_height_mm": arg("number", "Dispense height above well bottom (default 1.0 mm).", unit="mm", required=False, minimum=0.0, maximum=10.0),
        }

    def _reload_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "count": arg("integer", "Optional new consumable capacity count.", unit="tips", required=False, minimum=1),
        }

    actions = _make_common_actions()
    actions["transfer_batch"] = StationAction(
        name="transfer_batch",
        description=f"Execute a multi-channel SBS batch transfer ({lo_ul} to {hi_ul} uL) on seated deck plates.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=False,
        arguments=_transfer_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_transfer_batch,
        preconditions="Safety shield closed, source and target SBS plates seated, volumes within vendor range.",
        returns={"job_id": {"description": "batch transfer job ID"}, "status": {"description": "completed or failed"}},
    )
    actions["reload_consumables"] = StationAction(
        name="reload_consumables",
        description="Replenish tips, positive-displacement syringes, or spool cartridges.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=True,
        arguments=_reload_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_reload_consumables,
        preconditions="Instrument is not running.",
        returns={"device_id": {"description": "instrument instance ID"}, "consumable_remaining": {"description": "remaining declared consumables"}},
    )
    return actions


def _centrifuge_actions(asset_id: str) -> dict[str, StationAction]:
    lo_g, hi_g = _RCF_BOUNDS_G[asset_id]

    def _spin_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "rcf_g": arg("number", f"Target relative centrifugal force ({lo_g} to {hi_g} g).", unit="g", required=True, minimum=lo_g, maximum=hi_g),
            "duration_s": arg("number", "Spin duration in seconds.", unit="s", required=True, exclusive_minimum=0.0),
            "temperature_c": arg("number", "Optional chamber temperature setpoint.", unit="C", required=False, minimum=4.0, maximum=40.0),
        }

    actions = _make_common_actions()
    actions["start_spin"] = StationAction(
        name="start_spin",
        description=f"Start a balanced dual-bucket microplate spin ({lo_g} to {hi_g} g).",
        synchronous=True,
        needs_plate=False,
        allow_faulted=False,
        arguments=_spin_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_start_spin,
        preconditions="Door closed and balanced SBS plates seated in both bucket_1 and bucket_2.",
        returns={"job_id": {"description": "spin job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


def _incubator_actions() -> dict[str, StationAction]:
    def _env_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "temperature_c": arg("number", "Chamber temperature setpoint.", unit="C", required=False, minimum=4.0, maximum=50.0),
            "co2_pct": arg("number", "Chamber CO2 volume percentage.", unit="%", required=False, minimum=0.0, maximum=20.0),
            "relative_humidity": arg("number", "Chamber relative humidity fraction.", unit="1", required=False, minimum=0.40, maximum=0.95),
        }

    def _inc_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "duration_s": arg("number", "Incubation duration in seconds.", unit="s", required=True, exclusive_minimum=0.0),
            **_env_args(_device, _parameters, _plate),
        }

    actions = _make_common_actions()
    actions["set_environment"] = StationAction(
        name="set_environment",
        description="Update chamber temperature, CO2 percentage, and relative humidity setpoints.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=True,
        arguments=_env_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_set_environment,
        preconditions="Setpoints within vendor bounds (4..50 C, 0..20% CO2, 0.40..0.95 RH).",
        returns={"setpoint_temperature_c": {"description": "temperature setpoint"}, "chamber_temperature_c": {"description": "current public chamber temperature"}},
    )
    actions["start_incubation"] = StationAction(
        name="start_incubation",
        description="Start a timed climate-controlled incubation run across carousel slots.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=False,
        arguments=_inc_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_start_incubation,
        preconditions="Instrument idle; close transfer door to prevent thermal and humidity drift.",
        returns={"job_id": {"description": "incubation job ID"}, "status": {"description": "running"}},
    )
    return actions


def _inheco_actions() -> dict[str, StationAction]:
    def _lid_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "lid_temperature_c": arg("number", "Heated lid temperature setpoint (default 105.0 C).", unit="C", required=False, minimum=30.0, maximum=110.0),
        }

    def _cycle_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "block_temperature_c": arg("number", "ODTC block temperature (default 95.0 C).", unit="C", required=False, minimum=4.0, maximum=99.0),
            "duration_s": arg("number", "Thermal cycle duration in seconds (default 600.0 s).", unit="s", required=False, exclusive_minimum=0.0),
            "cycles": arg("integer", "Number of thermal cycles (default 1).", unit="cycles", required=False, minimum=1, maximum=100),
        }

    def _shake_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "rpm": arg("number", "ThermoShake orbital shaking speed (default 1200.0 rpm).", unit="rpm", required=False, minimum=0.0, maximum=2000.0),
            "duration_s": arg("number", "Shaking duration in seconds (default 120.0 s).", unit="s", required=False, exclusive_minimum=0.0),
            "temperature_c": arg("number", "Optional ThermoShake plate temperature.", unit="C", required=False, minimum=4.0, maximum=70.0),
        }

    actions = _make_common_actions()
    actions["open_odtc_lid"] = StationAction(
        name="open_odtc_lid",
        description="Open the motorized ODTC 96 heated lid for plate handoff.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=True,
        arguments=_no_arguments,
        costs=_zero_costs,
        duration=None,
        apply=_apply_open_odtc_lid,
        preconditions="Instrument is not running.",
        returns={"odtc_lid_closed": {"description": "heated lid closed state"}},
    )
    actions["close_odtc_lid"] = StationAction(
        name="close_odtc_lid",
        description="Close the motorized ODTC 96 heated lid and configure lid temperature.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=True,
        arguments=_lid_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_close_odtc_lid,
        preconditions="Instrument is not running.",
        returns={"odtc_lid_closed": {"description": "heated lid closed state"}, "odtc_lid_temperature_c": {"description": "heated lid temperature setpoint"}},
    )
    actions["start_thermal_cycle"] = StationAction(
        name="start_thermal_cycle",
        description="Start an ODTC 96 thermal cycle on the plate seated on odtc_block.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=False,
        arguments=_cycle_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_start_thermal_cycle,
        preconditions="Plate seated on odtc_block; close heated lid before elevated temperatures to limit evaporation.",
        returns={"job_id": {"description": "thermal cycle job ID"}, "status": {"description": "running"}},
    )
    actions["start_shake"] = StationAction(
        name="start_shake",
        description="Start orbital shaking and temperature control on the plate seated on thermoshake.",
        synchronous=True,
        needs_plate=False,
        allow_faulted=False,
        arguments=_shake_args,
        costs=_zero_costs,
        duration=None,
        apply=_apply_start_shake,
        preconditions="Plate seated on thermoshake.",
        returns={"job_id": {"description": "shake job ID"}, "status": {"description": "running"}},
    )
    return actions


def _carterra_actions() -> dict[str, StationAction]:
    def _chip_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "chip_type": arg("string", "SPR sensor chip type (default HC30M).", required=False, enum=("HC30M", "HC200M", "CMD200M", "LHC")),
        }

    def _temp_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "temperature_c": arg("number", "Deck and flow-cell temperature (15 to 40 C).", unit="C", required=True, minimum=15.0, maximum=40.0),
        }

    def _print_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Optional list of source well names to print (max 96 per block).", required=False),
            "block_index": arg("integer", "Target 96-spot array block index (0 to 3).", required=False, minimum=0, maximum=3),
            "contact_time_s": arg("number", "Immobilization contact time in seconds.", unit="s", required=False, minimum=10.0, maximum=1800.0),
            "flow_rate_ul_min": arg("number", "Printhead flow rate.", unit="uL/min", required=False, minimum=10.0, maximum=100.0),
            "target_ru": arg("number", "Target ligand immobilization response level.", unit="RU", required=False, minimum=20.0, maximum=5000.0),
        }

    def _kinetics_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "cycles": arg("array", "Ordered analyte cycle specifications ({well, concentration_M}).", required=True),
            "spot_ids": arg("array", "Optional list of printed spot IDs to measure.", required=False),
            "flow_rate_ul_min": arg("number", "Single-flow-cell flow rate.", unit="uL/min", required=False, minimum=10.0, maximum=100.0),
            "contact_time_s": arg("number", "Association contact time in seconds.", unit="s", required=False, minimum=10.0, maximum=900.0),
            "dissociation_time_s": arg("number", "Dissociation monitoring time in seconds.", unit="s", required=False, minimum=30.0, maximum=3600.0),
            "regeneration_well": arg("string", "Optional plate well containing regeneration reagent.", required=False),
            "regeneration_contact_s": arg("number", "Regeneration pulse contact time.", unit="s", required=False, minimum=5.0, maximum=300.0),
            "regeneration_harshness": arg("number", "Regeneration harshness factor (0.2 to 5.0).", required=False, minimum=0.2, maximum=5.0),
            "fit_global": arg("boolean", "Whether to run global 1:1 mass-transport fit.", required=False),
        }

    actions = _make_common_actions()
    actions["load_sensor_chip"] = StationAction(
        name="load_sensor_chip", description="Latch a fresh SPR sensor chip in Carterra LSA.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_chip_args, costs=_zero_costs, duration=None, apply=_apply_load_sensor_chip,
        preconditions="Front door is open and instrument is idle.",
        returns={"sensor_chip_latched": {"description": "sensor chip latch state"}, "sensor_chip_type": {"description": "latched chip type"}},
    )
    actions["unload_sensor_chip"] = StationAction(
        name="unload_sensor_chip", description="Unlatch and remove the installed SPR sensor chip.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_no_arguments, costs=_zero_costs, duration=None, apply=_apply_unload_sensor_chip,
        preconditions="Front door is open and instrument is idle.",
        returns={"sensor_chip_latched": {"description": "sensor chip latch state"}},
    )
    actions["set_deck_temperature"] = StationAction(
        name="set_deck_temperature", description="Set Carterra LSA sample deck and flow-cell temperature.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_temp_args, costs=_zero_costs, duration=None, apply=_apply_set_deck_temperature,
        preconditions="Instrument is idle and temperature within 15 to 40 C.",
        returns={"deck_temperature_c": {"description": "configured deck temperature"}},
    )
    actions["print_array"] = StationAction(
        name="print_array", description="Immobilize up to 96 ligand wells onto a 384-spot SPR chip block.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_print_args, costs=_zero_costs, duration=None, apply=_apply_print_array,
        preconditions="Door closed, sensor chip latched, SBS plate seated on plate_nest.",
        returns={"job_id": {"description": "array print job ID"}, "status": {"description": "running or failed"}},
    )
    actions["run_kinetics"] = StationAction(
        name="run_kinetics", description="Run multi-cycle single-flow-cell analyte kinetics and global 1:1 fit.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_kinetics_args, costs=_zero_costs, duration=None, apply=_apply_run_kinetics,
        preconditions="Door closed, sensor chip latched, SBS plate seated on plate_nest.",
        returns={"job_id": {"description": "kinetics job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


def _labchip_actions() -> dict[str, StationAction]:
    def _chip_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "chip_type": arg("string", "LabChip microfluidic chip type (default DNA_5K).", required=False, enum=("DNA_5K", "DNA_1K", "RNA", "Protein_Express")),
        }

    def _prime_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "gel_dye_volume_ul": arg("number", "Gel-dye matrix priming volume (20 to 200 uL).", unit="uL", required=False, minimum=20.0, maximum=200.0),
            "marker_loaded": arg("boolean", "Whether lower and upper alignment markers are loaded.", required=False),
        }

    def _run_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Optional list of plate well names to analyze.", required=False),
            "assay_mode": arg("string", "Assay mode matching chip chemistry.", required=False, enum=("DNA_5K", "DNA_1K", "RNA", "Protein_Express")),
            "marker_well": arg("string", "Optional plate well supplying alignment marker.", required=False),
            "separation_voltage_v": arg("number", "Electrophoresis separation voltage (1200 to 3200 V).", unit="V", required=False, minimum=1200.0, maximum=3200.0),
            "sip_time_s": arg("number", "Vacuum sipper duration (0.1 to 2.0 s).", unit="s", required=False, minimum=0.1, maximum=2.0),
            "smear_regions": arg("array", "Optional list of [low, high] smear integration intervals.", required=False),
        }

    actions = _make_common_actions()
    actions["load_chip"] = StationAction(
        name="load_chip", description="Install a microfluidic assay chip in LabChip GXII Touch.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_chip_args, costs=_zero_costs, duration=None, apply=_apply_load_chip,
        preconditions="Access door is open and instrument is idle.",
        returns={"chip_loaded": {"description": "chip installed flag"}, "chip_type": {"description": "installed chip type"}},
    )
    actions["unload_chip"] = StationAction(
        name="unload_chip", description="Remove the installed microfluidic chip.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_no_arguments, costs=_zero_costs, duration=None, apply=_apply_unload_chip,
        preconditions="Access door is open and instrument is idle.",
        returns={"chip_loaded": {"description": "chip installed flag"}},
    )
    actions["prime_chip"] = StationAction(
        name="prime_chip", description="Prime microfluidic gel-dye and alignment marker channels.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_prime_args, costs=_zero_costs, duration=None, apply=_apply_prime_chip,
        preconditions="Access door closed and microfluidic chip loaded.",
        returns={"job_id": {"description": "priming job ID"}, "status": {"description": "running or failed"}},
    )
    actions["run_plate"] = StationAction(
        name="run_plate", description="Execute microfluidic CE separation across target SBS plate wells.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_run_args, costs=_zero_costs, duration=None, apply=_apply_run_plate,
        preconditions="Access door closed, chip loaded, SBS plate seated on plate_nest.",
        returns={"job_id": {"description": "electrophoresis job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


def _aura_actions() -> dict[str, StationAction]:
    def _bg_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Optional list of 96-well plate wells to calibrate.", required=False),
            "illumination_mode": arg("string", "Background illumination channel (default BMI).", required=False, enum=("BMI", "FMM_ThT", "FMM_NileRed")),
        }

    def _img_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Optional list of 96-well plate wells to filter and image.", required=False),
            "filter_volume_ul": arg("number", "Per-well vacuum filtration volume (10 to 200 uL).", unit="uL", required=False, minimum=10.0, maximum=200.0),
            "channels": arg("array", "Optical channels to acquire (BMI, FMM_ThT, FMM_NileRed).", required=False),
            "min_size_um": arg("number", "Minimum subvisible particle diameter cutoff (1 to 25 um).", unit="um", required=False, minimum=1.0, maximum=25.0),
        }

    actions = _make_common_actions()
    actions["acquire_blank_background"] = StationAction(
        name="acquire_blank_background", description="Acquire dry blank membrane background maps before sample filtration.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_bg_args, costs=_zero_costs, duration=None, apply=_apply_acquire_blank_background,
        preconditions="Enclosure door closed and 96-well filter membrane plate seated on plate_nest.",
        returns={"job_id": {"description": "blank background imaging job ID"}, "status": {"description": "running or failed"}},
    )
    actions["filter_and_image"] = StationAction(
        name="filter_and_image", description="Vacuum-filter liquid onto the membrane and quantify subvisible particles.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_img_args, costs=_zero_costs, duration=None, apply=_apply_filter_and_image,
        preconditions="Enclosure door closed and 96-well filter membrane plate seated on plate_nest.",
        returns={"job_id": {"description": "particle imaging job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


def _big_tuna_actions() -> dict[str, StationAction]:
    def _mwco_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "mwco_kda": arg("number", "Unfilter 96 membrane MWCO grade in kDa.", unit="kDa", required=True),
        }

    def _prewet_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Target 96-well coordinates to pre-wet.", required=True),
            "buffer_volume_ul": arg("number", "Conditioning buffer flush volume (20 to 200 uL).", unit="uL", required=False, minimum=20.0, maximum=200.0),
            "pressure_psi": arg("number", "Positive chamber pressure (15 to 60 psi).", unit="psi", required=False, minimum=15.0, maximum=60.0),
        }

    def _exchange_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Target 96-well coordinates on filter_plate.", required=True),
            "cycles": arg("integer", "Number of diafiltration cycles (1 to 12).", required=False, minimum=1, maximum=12),
            "percent_removal": arg("number", "Target volume removal fraction per cycle (0 to 80%).", unit="%", required=False, exclusive_minimum=0.0, maximum=80.0),
            "pressure_psi": arg("number", "Positive chamber pressure (15 to 60 psi).", unit="psi", required=False, minimum=15.0, maximum=60.0),
            "orbital_rpm": arg("number", "Orbital mixing speed (0 to 300 rpm).", unit="rpm", required=False, minimum=0.0, maximum=300.0),
            "target_concentration_factor": arg("number", "Optional final concentration factor (1 to 10).", required=False, minimum=1.0, maximum=10.0),
            "max_cycle_duration_s": arg("number", "Per-cycle maximum pressurization duration (30 to 3600 s).", unit="s", required=False, minimum=30.0, maximum=3600.0),
            "mwco_kda": arg("number", "Optional membrane MWCO grade override in kDa.", unit="kDa", required=False),
        }

    def _conc_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Target 96-well coordinates on filter_plate.", required=True),
            "target_factor": arg("number", "Target volume concentration factor (1 to 12).", required=False, exclusive_minimum=1.0, maximum=12.0),
            "pressure_psi": arg("number", "Positive chamber pressure (15 to 60 psi).", unit="psi", required=False, minimum=15.0, maximum=60.0),
            "orbital_rpm": arg("number", "Orbital mixing speed (0 to 300 rpm).", unit="rpm", required=False, minimum=0.0, maximum=300.0),
            "max_duration_s": arg("number", "Maximum concentration duration (30 to 3600 s).", unit="s", required=False, minimum=30.0, maximum=3600.0),
            "mwco_kda": arg("number", "Optional membrane MWCO grade override in kDa.", unit="kDa", required=False),
        }

    actions = _make_common_actions()
    actions["set_membrane_mwco"] = StationAction(
        name="set_membrane_mwco", description="Configure the mounted Unfilter 96 membrane MWCO grade (3 to 300 kDa).",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_mwco_args, costs=_zero_costs, duration=None, apply=_apply_set_membrane_mwco,
        preconditions="Instrument is idle.",
        returns={"mwco_kda": {"description": "configured membrane MWCO grade"}, "membrane_prewet": {"description": "pre-wet state"}},
    )
    actions["prewet_membrane"] = StationAction(
        name="prewet_membrane", description="Flush conditioning buffer through the Unfilter 96 membrane to prevent dry fouling.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_prewet_args, costs=_zero_costs, duration=None, apply=_apply_prewet_membrane,
        preconditions="Front door closed and filter_plate plus buffer_plate seated.",
        returns={"job_id": {"description": "prewet job ID"}, "status": {"description": "running or failed"}},
    )
    actions["run_buffer_exchange"] = StationAction(
        name="run_buffer_exchange", description="Run multi-cycle positive-pressure MWCO ultrafiltration buffer exchange.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_exchange_args, costs=_zero_costs, duration=None, apply=_apply_run_buffer_exchange,
        preconditions="Front door closed and filter_plate plus buffer_plate seated.",
        returns={"job_id": {"description": "diafiltration job ID"}, "status": {"description": "running or failed"}},
    )
    actions["concentrate_wells"] = StationAction(
        name="concentrate_wells", description="Run positive-pressure ultrafiltration concentration on filter_plate wells.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_conc_args, costs=_zero_costs, duration=None, apply=_apply_concentrate_wells,
        preconditions="Front door closed and filter_plate seated.",
        returns={"job_id": {"description": "concentration job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


def _bioxp_actions() -> dict[str, StationAction]:
    def _lot_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "lot_id": arg("string", "Reagent cartridge lot identifier.", required=True),
            "expiry_s": arg("number", "Cartridge expiry timestamp in world seconds.", unit="s", required=True, minimum=0.0),
            "remaining_reactions": arg("integer", "Remaining reaction quota on cartridge.", required=False, minimum=0),
        }

    def _dna_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Target 96-well coordinates on output_plate.", required=True),
            "target_length_bp": arg("integer", "Target DNA construct length (200 to 7000 bp).", unit="bp", required=False, minimum=200, maximum=7000),
            "reaction_volume_ul": arg("number", "Reaction volume per well (20 to 100 uL).", unit="uL", required=False, minimum=20.0, maximum=100.0),
            "anneal_temp_c": arg("number", "PCR/assembly annealing temperature (45 to 75 C).", unit="C", required=False, minimum=45.0, maximum=75.0),
            "cycles": arg("integer", "Assembly thermal cycles (5 to 45).", required=False, minimum=5, maximum=45),
        }

    def _mrna_args(_device: str, _parameters: Mapping[str, Any], _plate: Any) -> dict[str, Any]:
        return {
            "wells": arg("array", "Target 96-well coordinates on output_plate.", required=True),
            "transcript_length_nt": arg("integer", "Target mRNA transcript length (200 to 6000 nt).", unit="nt", required=False, minimum=200, maximum=6000),
            "reaction_volume_ul": arg("number", "IVT reaction volume per well (20 to 100 uL).", unit="uL", required=False, minimum=20.0, maximum=100.0),
            "ivt_temp_c": arg("number", "IVT incubation temperature (25 to 55 C).", unit="C", required=False, minimum=25.0, maximum=55.0),
            "incubation_minutes": arg("number", "IVT incubation time (15 to 360 min).", unit="min", required=False, minimum=15.0, maximum=360.0),
        }

    actions = _make_common_actions()
    actions["lock_cycler_lid"] = StationAction(
        name="lock_cycler_lid", description="Lock the onboard thermal cycler heated lid to prevent evaporation.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_no_arguments, costs=_zero_costs, duration=None, apply=_apply_lock_cycler_lid,
        preconditions="Instrument is idle.",
        returns={"cycler_lid_locked": {"description": "heated lid lock state"}},
    )
    actions["unlock_cycler_lid"] = StationAction(
        name="unlock_cycler_lid", description="Unlock the onboard thermal cycler heated lid.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_no_arguments, costs=_zero_costs, duration=None, apply=_apply_unlock_cycler_lid,
        preconditions="Instrument is idle.",
        returns={"cycler_lid_locked": {"description": "heated lid lock state"}},
    )
    actions["configure_cartridge_lot"] = StationAction(
        name="configure_cartridge_lot", description="Register reagent cartridge lot ID, expiry timestamp, and reaction quota.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_lot_args, costs=_zero_costs, duration=None, apply=_apply_configure_cartridge_lot,
        preconditions="Instrument is idle.",
        returns={"cartridge_lot_id": {"description": "registered lot ID"}, "cartridge_reactions_remaining": {"description": "remaining reaction quota"}},
    )
    actions["synthesize_dna"] = StationAction(
        name="synthesize_dna", description="Run automated 96-well DNA fragment assembly.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_dna_args, costs=_zero_costs, duration=None, apply=_apply_synthesize_dna,
        preconditions="Front hood closed, reagent_cartridge and output_plate seated; lock cycler lid before run.",
        returns={"job_id": {"description": "DNA assembly job ID"}, "status": {"description": "running or failed"}},
    )
    actions["synthesize_mrna"] = StationAction(
        name="synthesize_mrna", description="Run automated 96-well mRNA in vitro transcription.",
        synchronous=True, needs_plate=False, allow_faulted=False,
        arguments=_mrna_args, costs=_zero_costs, duration=None, apply=_apply_synthesize_mrna,
        preconditions="Front hood closed, reagent_cartridge and output_plate seated; lock cycler lid before run.",
        returns={"job_id": {"description": "mRNA IVT job ID"}, "status": {"description": "running or failed"}},
    )
    return actions


# Unlike ordinary station specs, this module's fault groups contain the
# existing operator hints. The public help schema uses a separate reason.
_FAULT_DESCRIPTIONS = {
    "ConsumableExhausted": "A required consumable is unavailable.",
    "DoorClosed": "The access door is closed.",
    "DoorOpen": "The access door is open.",
    "ImbalanceInterlock": "The balance interlock prevents this operation.",
    "IncompatibleCarrierFormat": "The carrier format is incompatible with this station.",
    "InterlockClosed": "The access interlock is closed.",
    "InterlockOpen": "The access interlock is open.",
    "InvalidParameter": "A parameter is outside the accepted range or format.",
    "NoCarrierSeated": "The required carrier is not seated.",
    "NoChipLoaded": "The station has no chip loaded.",
    "NoSensorChip": "The station has no sensor chip.",
    "NotFaulted": "There is no active fault to recover from.",
    "SlotEmpty": "The specified slot is empty.",
    "WrongFormat": "The supplied format is unsupported.",
    "rotor_imbalance": "The job stopped with a rotor imbalance alert.",
}


def _station_faults(faults: Mapping[str, str]) -> dict[str, dict[str, str]]:
    return {
        key: {
            "description": DEFINED_ERRORS[key] if key in DEFINED_ERRORS else _FAULT_DESCRIPTIONS[key],
            "fix": hint,
        }
        for key, hint in faults.items()
    }


def _register_all_simready_r1() -> None:
    specs: list[tuple[str, str, str, dict[str, StationAction], dict[str, str]]] = []
    for aid in LIQUID_HANDLER_R1_ASSETS:
        specs.append((aid, "hood", "shield_open", _liquid_handler_actions(aid), _FAULTS_BY_GROUP["liquid"]))
    for aid in CENTRIFUGE_R1_ASSETS:
        specs.append((aid, "door", "door_open", _centrifuge_actions(aid), _FAULTS_BY_GROUP["centrifuge"]))
    for aid in INCUBATOR_R1_ASSETS:
        specs.append((aid, "door", "door_open", _incubator_actions(), _FAULTS_BY_GROUP["incubator"]))
    for aid in THERMAL_SHAKE_R1_ASSETS:
        specs.append((aid, "door", "door_open", _inheco_actions(), _FAULTS_BY_GROUP["inheco"]))
    for aid in CARTERRA_R2_ASSETS:
        specs.append((aid, "door", "door_open", _carterra_actions(), _FAULTS_BY_GROUP["carterra"]))
    for aid in LABCHIP_R2_ASSETS:
        specs.append((aid, "door", "door_open", _labchip_actions(), _FAULTS_BY_GROUP["labchip"]))
    for aid in AURA_R2_ASSETS:
        specs.append((aid, "door", "door_open", _aura_actions(), _FAULTS_BY_GROUP["aura"]))
    for aid in BIG_TUNA_R3_ASSETS:
        specs.append((aid, "door", "door_open", _big_tuna_actions(), _FAULTS_BY_GROUP["big_tuna"]))
    for aid in BIOXP_R3_ASSETS:
        specs.append((aid, "hood", "hood_open", _bioxp_actions(), _FAULTS_BY_GROUP["bioxp"]))

    for asset_id, access_kind, access_flag, actions, faults in specs:
        station = Station(
            asset_id,
            actions=actions,
            explicit_only=False,
            layout_opt_in=True,
            access=access_kind,
            settings=(),
            recoverable=True,
            faults=_station_faults(faults),
            catalog_entry=lambda _aid=asset_id: _lazy_catalog_entry(_aid),
            manual=lambda _catalog, _aid=asset_id: _lazy_manual(_aid),
            public_state=lambda _obj, _aid=asset_id, _flag=access_flag: {
                "asset": _aid,
                "state": "idle",
                _flag: False,
            },
        )
        register(station)
        register(station, mode="official_ops")


_register_all_simready_r1()


__all__ = [
    "ASSETS",
    "AURA_R2_ASSETS",
    "BIG_TUNA_R3_ASSETS",
    "BIOXP_R3_ASSETS",
    "CARTERRA_R2_ASSETS",
    "CENTRIFUGE_R1_ASSETS",
    "INCUBATOR_R1_ASSETS",
    "LABCHIP_R2_ASSETS",
    "LIQUID_HANDLER_R1_ASSETS",
    "SIMREADY_R1_ASSETS",
    "SIMREADY_R2_ASSETS",
    "SIMREADY_R3_ASSETS",
    "THERMAL_SHAKE_R1_ASSETS",
    "attach_simready_device",
    "sanitize_public_receipt",
]
