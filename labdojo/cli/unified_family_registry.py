"""Unified CLI/MCP full-family adapter registry, inert-depth sampling, and dry-run routing.

Opt-in behind ``[public].unified_full_families = true`` and/or
``[public].inert_depth_sampling = true``. Default and existing unified scenarios
(528..539 frozen replays and empty-carrier modes) stay 100% untouched.

Design invariants:
1. Cold-import safe: zero top-level imports of batch simulator modules (all Wave U2
   family adapters are imported lazily on demand), passing ``validate_cli_guard`` and
   ``validate_tools_import_boundary`` with 0 violations.
2. Public-only simulator calls: accesses zero private (``_...``) simulator attributes.
3. Strict S2 isolation: host-only sample/bead/component seeding lives exclusively in
   ``[hidden.carriers]`` and never enters ``public_manifest``, ``public_snapshot``,
   CLI/MCP receipts, or dry-run projections.
4. Supports all 7 Wave U2 families (Workcell/Compound 36, Physchem 10, CellBead 3,
   Analytical/Extra 12 with ``retained_vial`` round-trip, Synthesis 6 with
   ``ReactionClock``, Biophysics 8 with ``THERMAL_AGGREGATION`` and Maurice
   ``public_meta.injections``, DNA 9 including full ``WorldGridIONAdapter``), formal
   unified ``inert-depth`` sampling (``aspirate_height_mm``), pure public dry-run,
   and strict deterministic offline replay.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from types import MappingProxyType
from typing import Any

from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError
from labdojo.simulator.lab_world import LabWorld, SlotCapability
from labdojo.simulator.labware import CARRIER_FORMATS, SBS_RACK_FORMATS, Carrier, CarrierFormat, RackCarrier, Well
from labdojo.simulator.sample_clock import Conditions

from .errors import StationFault, UnsupportedAction


UNIFIED_FULL_FAMILIES_FLAG: str = "unified_full_families"
INERT_DEPTH_SAMPLING_FLAG: str = "inert_depth_sampling"
FAMILY_OPT_FLAGS: tuple[str, ...] = (UNIFIED_FULL_FAMILIES_FLAG, INERT_DEPTH_SAMPLING_FLAG)

BATCH1_SBS_PLATE_ASSETS: tuple[str, ...] = (
    "unchained_sunscreen",
    "unchained_lunatic",
    "unchained_stunner",
)
BATCH2_SBS_PLATE_ASSETS: tuple[str, ...] = (
    "unchained_aunty",
    "malvern_peaqdsc_automated",
    "hte_96well_reactor",
)
ALL_SBS_PLATE_ASSETS: tuple[str, ...] = (*BATCH1_SBS_PLATE_ASSETS, *BATCH2_SBS_PLATE_ASSETS)
SIMREADY_R1_ASSETS: tuple[str, ...] = (
    "hamilton_microlab_star",
    "beckman_biomek_i5_i7",
    "tecan_fluent_evo",
    "integra_viaflo_96",
    "spt_dragonfly_discovery",
    "spt_mosquito_hv",
    "agilent_vspin_centrifuge",
    "bionex_hig_centrifuge",
    "thermo_cytomat_incubator",
    "inheco_scila_odtc_thermoshake",
)
SIMREADY_R2_ASSETS: tuple[str, ...] = (
    "carterra_lsa_lsaxt",
    "revvity_labchip_gxii_touch",
    "waters_halo_aura_plus",
)
SIMREADY_R3_ASSETS: tuple[str, ...] = (
    "unchained_big_tuna",
    "telesis_bioxp_9600",
)
SIMREADY_ACTIVE_ASSETS: tuple[str, ...] = (*SIMREADY_R1_ASSETS, *SIMREADY_R2_ASSETS, *SIMREADY_R3_ASSETS)
WORKCELL_FAMILY_ASSETS: tuple[str, ...] = (
    "absorbance_reader", "acoustic_dispenser", "agilent_vspin_centrifuge", "analytical_balance", "arx_x5",
    "beckman_biomek_i5_i7", "binder_kbf", "bionex_hig_centrifuge", "carterra_lsa_lsaxt", "cell_imager", "centrifuge",
    "centrifuge_5910ri", "clariostar_kinetic", "culture_imager", "culture_incubator", "hamilton_microlab_star",
    "hte_96well_reactor", "incubated_shaker", "inheco_scila_odtc_thermoshake", "integra_viaflo_96",
    "liquid_handler", "liquid_handler_8ch", "liquid_handler_96", "maglev_line", "malvern_peaqdsc_automated",
    "pf400_ext_z1160", "pf400_z1160", "pf400_z750", "planar_motor_platform", "plate_hotel", "plate_incubator",
    "plate_mover", "plate_peeler", "plate_sealer", "plate_shaker", "plate_washer", "powder_dosing_station",
    "rail_arm", "reagent_dispenser", "revvity_labchip_gxii_touch", "rgb_imager", "sample_handling_station",
    "spt_dragonfly_discovery", "spt_mosquito_hv", "synthetic_assay_station", "tecan_fluent_evo",
    "telesis_bioxp_9600", "thermo_cytomat_incubator", "tube_decapper", "ufactory_xarm6", "unchained_aunty",
    "unchained_big_tuna", "unchained_lunatic", "unchained_stunner", "unchained_sunscreen", "vacuum_concentrator",
    "waters_halo_aura_plus",
)
PHYSCHEM_FAMILY_ASSETS: tuple[str, ...] = (
    "ta_dsc2500", "ta_tga5500", "sms_dvs", "metrohm_omnis", "metrohm_899",
    "mt_mp70", "rigaku_xrd", "nephelostar_plus", "buchi_lyo", "ignite",
)
CELL_BEAD_FAMILY_ASSETS: tuple[str, ...] = (
    "cedex_hires", "bd_facsariaiii", "kingfisher_flex",
)
ANALYTICAL_FAMILY_ASSETS: tuple[str, ...] = (
    "agilent_hplc1260", "agilent_1290infinity", "agilent_1260sfc", "agilent_gc8890b",
    "agilent_hs8697", "sciex_pa800", "thermo_dionexintegrion", "thermo_orbitrapexploris",
    "elementar_varioel", "shimadzu_icpms2030", "shimadzu_tocl", "biotage_extrahera",
)
SYNTHESIS_FAMILY_ASSETS: tuple[str, ...] = (
    "radleys_mya4", "syrris_asiadiscovery", "antonpaar_monowave400",
    "biotage_selekt", "cem_libertyblue", "cytiva_oligosynt",
)
BIOPHYSICS_FAMILY_ASSETS: tuple[str, ...] = (
    "protein_nanodsf", "protein_bli", "protein_sec", "cytiva_biacoret200",
    "malvern_peaqitc_automated", "proteinsimple_maurice", "unchained_uncle", "wyatt_dynapro_pr3",
)
DNA_FAMILY_ASSETS: tuple[str, ...] = (
    "mermade_192e", "agilent_5400", "qubit_flex", "seqstudio", "liconic_stx44_dc2sa",
    "liconic_stx44_dfsa", "qpcr_cycler", "microvolume_uv", "gridion_mk1",
)

ALL_FAMILY_ASSET_GROUPS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "workcell": WORKCELL_FAMILY_ASSETS,
    "physchem": PHYSCHEM_FAMILY_ASSETS,
    "cell_bead": CELL_BEAD_FAMILY_ASSETS,
    "analytical": ANALYTICAL_FAMILY_ASSETS,
    "synthesis": SYNTHESIS_FAMILY_ASSETS,
    "biophysics": BIOPHYSICS_FAMILY_ASSETS,
    "dna": DNA_FAMILY_ASSETS,
})

ALL_UNIFIED_FAMILY_ASSETS: frozenset[str] = frozenset(
    a for group in ALL_FAMILY_ASSET_GROUPS.values() for a in group
)

FAMILY_ASSET_TO_FAMILY: Mapping[str, str] = MappingProxyType({
    **{a: "workcell" for a in WORKCELL_FAMILY_ASSETS},
    "binder_kbf": "physchem",
    "unchained_lunatic": "biophysics",
    "unchained_stunner": "biophysics",
    "unchained_aunty": "biophysics",
    "malvern_peaqdsc_automated": "biophysics",
    "hte_96well_reactor": "synthesis",
    **{a: "physchem" for a in PHYSCHEM_FAMILY_ASSETS},
    **{a: "cell_bead" for a in CELL_BEAD_FAMILY_ASSETS},
    **{a: "analytical" for a in ANALYTICAL_FAMILY_ASSETS},
    **{a: "synthesis" for a in SYNTHESIS_FAMILY_ASSETS},
    **{a: "biophysics" for a in BIOPHYSICS_FAMILY_ASSETS},
    **{a: "dna" for a in DNA_FAMILY_ASSETS},
})

BIOPHYSICS_PRIMARY_METHOD: Mapping[str, str] = MappingProxyType({
    "protein_nanodsf": "run_nanodsf",
    "protein_bli": "run_bli",
    "protein_sec": "run_sec",
    "cytiva_biacoret200": "run_kinetics",
    "malvern_peaqitc_automated": "run_experiments",
    "proteinsimple_maurice": "run_batch",
    "unchained_uncle": "run_experiment",
    "wyatt_dynapro_pr3": "read_plate",
})

DNA_PRIMARY_METHOD: Mapping[str, str] = MappingProxyType({
    "mermade_192e": "synthesize",
    "agilent_5400": "run_fragment_analysis",
    "qubit_flex": "read_samples",
    "seqstudio": "run_sanger",
    "liconic_stx44_dc2sa": "store",
    "liconic_stx44_dfsa": "store",
    "qpcr_cycler": "run_sample_qpcr",
    "microvolume_uv": "measure_uv",
})

_RETAINED_TARGET_FAMILIES: tuple[str, ...] = ("workcell", "biophysics", "physchem", "analytical")

_HIDDEN_FORBIDDEN_KEYS: frozenset[str] = frozenset((
    "seed", "hidden", "hidden_meta", "hidden_config", "host_input_manifest", "scenario_sha256",
    "faults", "fault_on_read", "stray_light", "well_offsets_od", "plate_lot_od", "plate_lot_rfu",
    "exact_chamber", "physical_positions", "actual_stock_ul", "actual_volume_ul",
    "delivered_volume_ul", "component_receipts", "source_sample_id", "target_sample_id",
    "ledger", "job_truths", "inner_truth", "station_hidden",
))

FULL_FAMILY_WORLD_ACTIONS: tuple[str, ...] = (
    "transfer_liquid",
    "aliquot",
    "return_retained_vial",
    "aliquot_retained_vial",
    "advance",
)
INERT_DEPTH_WORLD_ACTIONS: tuple[str, ...] = (
    "transfer_liquid",
    "aliquot",
    "advance",
)


def full_families_enabled(target: Any) -> bool:
    """Return True if ``unified_full_families`` is enabled on a Session, UnifiedWorldSession, or snapshot."""
    if isinstance(target, Mapping):
        return bool(target.get(UNIFIED_FULL_FAMILIES_FLAG, False))
    us = getattr(target, "unified_session", target)
    return bool(getattr(us, UNIFIED_FULL_FAMILIES_FLAG, False))


def inert_depth_enabled(target: Any) -> bool:
    """Return True if ``inert_depth_sampling`` is enabled on a Session, UnifiedWorldSession, or snapshot."""
    if isinstance(target, Mapping):
        return bool(target.get(INERT_DEPTH_SAMPLING_FLAG, False))
    us = getattr(target, "unified_session", target)
    return bool(getattr(us, INERT_DEPTH_SAMPLING_FLAG, False))


def any_family_extension_enabled(target: Any) -> bool:
    return full_families_enabled(target) or inert_depth_enabled(target)


def sanitize_public_payload(value: Any) -> Any:
    """Strip any forbidden hidden/evaluator keys recursively so public CLI/MCP output stays S2-clean."""
    if isinstance(value, Mapping):
        return {
            str(k): sanitize_public_payload(v)
            for k, v in value.items()
            if str(k) not in _HIDDEN_FORBIDDEN_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_public_payload(item) for item in value]
    return deepcopy(value)


def make_exec_err(error_id: str, message: str, fix: str | None = None) -> Exception:
    from labdojo.simulator.device_commands import DEFINED_ERRORS
    return DefinedExecutionError(error_id, message, fix) if error_id in DEFINED_ERRORS else StationFault(error_id, message, fix)


def _seed_to_int(seed: int | str) -> int:
    if isinstance(seed, int) and not isinstance(seed, bool):
        return seed
    return sum((i + 1) * ord(ch) for i, ch in enumerate(str(seed))) % (2**31 - 1)


def resolve_family_carrier_format(name: str) -> CarrierFormat:
    """Resolve any carrier format across labware.CARRIER_FORMATS, SBS_RACK_FORMATS, and Wave U2 family adapters."""
    if name in CARRIER_FORMATS:
        return CARRIER_FORMATS[name]
    if name in SBS_RACK_FORMATS:
        return SBS_RACK_FORMATS[name]
    from labdojo.simulator.world_analytical_family_adapter import ANALYTICAL_CARRIER_FORMATS
    if name in ANALYTICAL_CARRIER_FORMATS:
        return ANALYTICAL_CARRIER_FORMATS[name]
    from labdojo.simulator.world_synthesis_family_adapter import SYNTHESIS_CARRIER_FORMATS
    if name in SYNTHESIS_CARRIER_FORMATS:
        return SYNTHESIS_CARRIER_FORMATS[name]
    from labdojo.simulator.world_workcell_station_adapters import PHASE3A_EXTRA_FORMATS
    if name in PHASE3A_EXTRA_FORMATS:
        return PHASE3A_EXTRA_FORMATS[name]
    from labdojo.simulator.world_biophysics_family_adapter import BIOPHYSICS_EXTRA_FORMATS
    if name in BIOPHYSICS_EXTRA_FORMATS:
        return BIOPHYSICS_EXTRA_FORMATS[name]
    from labdojo.simulator.world_dna_family_adapter import DNA_EXTRA_FORMATS
    if name in DNA_EXTRA_FORMATS:
        return DNA_EXTRA_FORMATS[name]
    from labdojo.simulator.world_gridion_adapter import GRIDION_FLOW_CELL_FORMAT, GRIDION_FLOW_CELL_FORMAT_NAME
    if name == GRIDION_FLOW_CELL_FORMAT_NAME:
        return GRIDION_FLOW_CELL_FORMAT
    raise ValueError(f"Unknown unified carrier format {name!r}")


def all_known_carrier_format_names() -> frozenset[str]:
    """Return every known carrier format name across labware and all Wave U2 family adapters."""
    from labdojo.simulator.world_analytical_family_adapter import ANALYTICAL_CARRIER_FORMATS
    from labdojo.simulator.world_biophysics_family_adapter import BIOPHYSICS_EXTRA_FORMATS
    from labdojo.simulator.world_dna_family_adapter import DNA_EXTRA_FORMATS
    from labdojo.simulator.world_gridion_adapter import GRIDION_FLOW_CELL_FORMAT_NAME
    from labdojo.simulator.world_synthesis_family_adapter import SYNTHESIS_CARRIER_FORMATS
    from labdojo.simulator.world_workcell_station_adapters import PHASE3A_EXTRA_FORMATS

    return (
        frozenset(CARRIER_FORMATS)
        | frozenset(SBS_RACK_FORMATS)
        | frozenset(ANALYTICAL_CARRIER_FORMATS)
        | frozenset(SYNTHESIS_CARRIER_FORMATS)
        | frozenset(PHASE3A_EXTRA_FORMATS)
        | frozenset(BIOPHYSICS_EXTRA_FORMATS)
        | frozenset(DNA_EXTRA_FORMATS)
        | frozenset((GRIDION_FLOW_CELL_FORMAT_NAME,))
    )


def register_full_family_adapter(
    world: LabWorld,
    *,
    device_id: str,
    asset: str,
    official_ops: bool,
    dev_seed: int | str,
    ambient_c: float,
    public_meta: Mapping[str, Any],
    dev_hidden: Mapping[str, Any],
    dev_faults: Mapping[int, str],
    existing_adapters: Mapping[str, Any],
) -> Any:
    """Instantiate and register any Wave U2 family adapter on ``world`` using public factories only."""
    seed_int = _seed_to_int(dev_seed)
    hidden_meta = dict(dev_hidden.get("hidden_meta", {})) if isinstance(dev_hidden.get("hidden_meta"), Mapping) else {}
    pub_meta = dict(public_meta)

    if asset in ANALYTICAL_FAMILY_ASSETS:
        from labdojo.simulator.world_analytical_family_adapter import (
            WorldAnalyticalDeviceAdapter,
            attach_analytical_device,
        )
        gc_ref = None
        if asset == "agilent_hs8697":
            for cand in existing_adapters.values():
                if isinstance(cand, WorldAnalyticalDeviceAdapter) and cand.asset_id == "agilent_gc8890b":
                    gc_ref = cand
                    break
        adapter = attach_analytical_device(
            world,
            asset,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            faults=dict(dev_faults) if dev_faults else None,
            official_ops=official_ops,
            gc_adapter=gc_ref,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )
        if asset == "agilent_gc8890b":
            for cand in existing_adapters.values():
                if isinstance(cand, WorldAnalyticalDeviceAdapter) and cand.asset_id == "agilent_hs8697":
                    cand.couple_gc(adapter)
        return adapter

    if asset in SYNTHESIS_FAMILY_ASSETS:
        from labdojo.simulator.world_synthesis_family_adapter import attach_synthesis_device
        return attach_synthesis_device(
            world,
            asset,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            faults=dict(dev_faults) if dev_faults else None,
            official_ops=official_ops,
            register_reaction_hook=True,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in BIOPHYSICS_FAMILY_ASSETS:
        from labdojo.simulator.world_biophysics_family_adapter import create_biophysics_adapter
        return create_biophysics_adapter(
            asset,
            world=world,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in DNA_FAMILY_ASSETS:
        from labdojo.simulator.world_dna_family_adapter import create_dna_adapter
        return create_dna_adapter(
            asset,
            world=world,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in CELL_BEAD_FAMILY_ASSETS:
        from labdojo.simulator.world_cell_bead_family_adapter import attach_cell_bead_device_to_world
        return attach_cell_bead_device_to_world(
            world,
            asset,
            device_id=device_id,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in PHYSCHEM_FAMILY_ASSETS:
        from labdojo.simulator.world_physchem_family_adapter import attach_physchem_device_to_world
        return attach_physchem_device_to_world(
            world,
            asset,
            device_id=device_id,
            prefer_dedicated_dsc=False,
            install_climate_hook=True,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in ALL_SBS_PLATE_ASSETS:
        from .stations.sbs_plate_stations import attach_sbs_plate_device
        return attach_sbs_plate_device(
            world,
            asset,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            faults=dict(dev_faults) if dev_faults else None,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    if asset in SIMREADY_ACTIVE_ASSETS:
        from .stations.simready_sbs_stations import attach_simready_device
        return attach_simready_device(
            world,
            asset,
            device_id=device_id,
            seed=seed_int,
            ambient_c=ambient_c,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    from .stations.sbs_cross_format_handoff import CROSS_FORMAT_ARM_ASSETS, CROSS_FORMAT_OPT_IN_KEY
    if asset in CROSS_FORMAT_ARM_ASSETS and pub_meta.get(CROSS_FORMAT_OPT_IN_KEY) is True:
        from .stations.sbs_cross_format_handoff import attach_cross_format_arm
        return attach_cross_format_arm(
            world,
            asset,
            device_id=device_id,
            ambient_c=ambient_c,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    from .stations.transport_common import SBS_FOOTPRINT_OPT_IN_PARAMETER, SBS_MOVER_ASSETS
    if asset in SBS_MOVER_ASSETS and pub_meta.get(SBS_FOOTPRINT_OPT_IN_PARAMETER) is True:
        from .stations.sbs_plate_stations import attach_sbs_mover_device
        return attach_sbs_mover_device(
            world,
            asset,
            device_id=device_id,
            ambient_c=ambient_c,
            public_meta=pub_meta or None,
            hidden_meta=hidden_meta or None,
        )

    from labdojo.simulator.world_workcell_station_adapters import build_phase3a_station_adapter
    return build_phase3a_station_adapter(
        asset,
        device_id=device_id,
        world=world,
        prefer_dedicated=False,
        public_meta=pub_meta or None,
        hidden_meta=hidden_meta or None,
    )


def build_seeded_family_carrier(
    carrier_id: str,
    format_name: str,
    *,
    seal: str | None = None,
    label: str = "",
    public_meta: Mapping[str, Any] | None = None,
    hidden_carrier_cfg: Mapping[str, Any] | None = None,
    opt_kw: Mapping[str, Any] | None = None,
) -> Carrier:
    """Build a ``Carrier`` from public declaration + optional host-only ``[hidden.carriers.<id>]`` seeding."""
    cfg = dict(hidden_carrier_cfg or {})
    pub_meta = dict(public_meta or {})
    hid_meta = dict(cfg.get("hidden_meta", {})) if isinstance(cfg.get("hidden_meta"), Mapping) else {}

    from labdojo.simulator.world_gridion_adapter import GRIDION_FLOW_CELL_FORMAT_NAME, make_flow_cell_carrier
    if format_name == GRIDION_FLOW_CELL_FORMAT_NAME:
        pores_val = cfg.get("active_pores", cfg.get("initial_pores"))
        return make_flow_cell_carrier(
            carrier_id,
            flow_cell_type=str(cfg.get("flow_cell_type", "FLO-MIN114")),
            active_pores=float(pores_val) if pores_val is not None else None,
            label=label,
            public_meta=pub_meta or None,
            hidden_meta=hid_meta or None,
        )

    from labdojo.simulator.world_synthesis_family_adapter import SYNTHESIS_CARRIER_FORMATS, make_synthesis_carrier
    if format_name in SYNTHESIS_CARRIER_FORMATS and ("solvent" in cfg or "temperature_c" in cfg or "components" in cfg or "volume_ul" in cfg):
        return make_synthesis_carrier(
            carrier_id,
            format_name,
            volume_ul=float(cfg.get("volume_ul", 0.0)),
            components=cfg.get("components"),
            solvent=cfg.get("solvent"),
            temperature_c=float(cfg["temperature_c"]) if "temperature_c" in cfg and cfg["temperature_c"] is not None else None,
            label=label,
            seal=seal,
            public_meta=pub_meta or None,
            hidden_meta=hid_meta or None,
        )

    from labdojo.simulator import sample_state as ss
    fmt = resolve_family_carrier_format(format_name)
    raw_wells = cfg.get("wells")
    wells_obj: dict[str, Well] = {}
    if isinstance(raw_wells, Mapping):
        for wname, wspec in raw_wells.items():
            if not isinstance(wspec, Mapping):
                continue
            vol = float(wspec.get("volume_ul", 0.0))
            dye = float(wspec.get("dye_nmol", 0.0))
            comps = ss.components(dict(wspec["components"])) if wspec.get("components") else ss.EMPTY
            temp = float(wspec["temperature_c"]) if wspec.get("temperature_c") is not None else None
            wells_obj[str(wname)] = Well(vol, dye, components=comps, temperature_c=temp)
    elif fmt.is_single_well and ("volume_ul" in cfg or "dye_nmol" in cfg or "components" in cfg):
        vol = float(cfg.get("volume_ul", 0.0))
        dye = float(cfg.get("dye_nmol", 0.0))
        comps = ss.components(dict(cfg["components"])) if cfg.get("components") else ss.EMPTY
        temp = float(cfg["temperature_c"]) if cfg.get("temperature_c") is not None else None
        if fmt.single_well_name is not None:
            wells_obj[fmt.single_well_name] = Well(vol, dye, components=comps, temperature_c=temp)
        if fmt.name == "tin_capsule" and comps:
            pub_meta.setdefault("weighed_mg", round(sum(item.amount for item in comps.values()), 3))

    if format_name in SBS_RACK_FORMATS:
        rack = RackCarrier.from_format(
            carrier_id,
            fmt,
            label=label,
            public_meta=pub_meta or None,
            hidden_meta=hid_meta or None,
        )
        raw_children = cfg.get("rack_children")
        if isinstance(raw_children, Mapping):
            for rslot, cspec in raw_children.items():
                if not isinstance(cspec, Mapping):
                    continue
                child = build_seeded_family_carrier(
                    str(cspec["id"]),
                    str(cspec["format"]),
                    seal=("sealed" if cspec.get("sealed") else ("none" if cspec.get("sealed") is False else None)),
                    label=str(cspec.get("label", "")),
                    public_meta=cspec.get("public_meta") if isinstance(cspec.get("public_meta"), Mapping) else None,
                    hidden_carrier_cfg=cspec,
                )
                rack.load_into_rack(str(rslot), child)
        return rack

    extra_kw = dict(opt_kw or {})
    if "well_area_mm2" in cfg and cfg["well_area_mm2"] is not None:
        extra_kw["well_area_mm2"] = float(cfg["well_area_mm2"])
    carrier = Carrier.from_format(
        carrier_id,
        fmt,
        seal=seal,
        label=label,
        public_meta=pub_meta or None,
        hidden_meta=hid_meta or None,
        **extra_kw,
    )
    for wname, wobj in wells_obj.items():
        carrier.plate.wells[wname] = wobj
    return carrier


def is_full_family_adapter(adapter: Any) -> bool:
    """Return True if ``adapter`` is one of the Wave U2 full-family adapters (not legacy 7 empty slices)."""
    cls_mod = type(adapter).__module__
    return cls_mod in (
        "labdojo.simulator.world_workcell_station_adapters",
        "labdojo.simulator.world_physchem_family_adapter",
        "labdojo.simulator.world_cell_bead_family_adapter",
        "labdojo.simulator.world_analytical_family_adapter",
        "labdojo.simulator.world_synthesis_family_adapter",
        "labdojo.simulator.world_biophysics_family_adapter",
        "labdojo.simulator.world_dna_family_adapter",
        "labdojo.simulator.world_gridion_adapter",
        "labdojo.cli.stations.sbs_plate_stations",
        "labdojo.cli.stations.sbs_cross_format_handoff",
        "labdojo.simulator.world_simready_r1_adapters",
        "labdojo.simulator.world_simready_r2_adapters",
        "labdojo.simulator.world_simready_r3_adapters",
    )


def summarize_full_family_capabilities(
    world: LabWorld, device_id: str, asset: str, adapter: Any, official_ops: bool,
) -> tuple[str, tuple[str, ...], dict[str, dict[str, Any]], str, bool]:
    """Return ``(family, capabilities, slot_caps, handoff_mode, official_ops)`` for a full-family adapter."""
    family = FAMILY_ASSET_TO_FAMILY.get(asset, "workcell")
    slot_caps: dict[str, dict[str, Any]] = {}
    for sk in world.device_slots(device_id):
        sc = world.slot_capability(sk)
        if isinstance(sc, SlotCapability):
            slot_caps[sc.slot_id] = {
                "accepted_formats": tuple(sc.accepted_formats),
                "require_access_open": bool(sc.require_access_open),
                "access_field": sc.access_field,
                "allow_while_running": bool(sc.allow_while_running),
            }
    actions = tuple(full_family_device_action_schemas(asset, adapter).keys())
    return family, actions or ("custody",), slot_caps, "unified_world_family", official_ops


# ------------------------------------------------------------------ world & device action schemas


def extra_world_action_schemas(snapshot: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return opt-in ``world`` action schemas when ``unified_full_families`` or ``inert_depth_sampling`` is enabled."""
    full_on = full_families_enabled(snapshot)
    depth_on = inert_depth_enabled(snapshot)
    if not (full_on or depth_on):
        return {}
    actions: dict[str, dict[str, Any]] = {
        "transfer_liquid": {
            "description": "Atomically transfer liquid between carriers (supports inert-depth aspirate_height_mm).",
            "arguments": {
                "src_carrier": {"type": "string", "required": True},
                "src_well": {"type": "string", "required": True},
                "dst_carrier": {"type": "string", "required": True},
                "dst_well": {"type": "string", "required": True},
                "volume_ul": {"type": "number", "minimum": 1e-6, "required": True},
                "aspirate_height_mm": {"type": "number", "minimum": 0.0, "required": False},
                "duration_s": {"type": "number", "minimum": 0.0, "required": False},
                "label": {"type": "string", "required": False},
            },
            "preconditions": "source and destination carriers confirmed and not locked by running devices",
            "synchronous": True,
            "budget": ["actions", "time_s"],
        },
        "aliquot": {
            "description": "Create a destination carrier at a free slot and atomically aliquot liquid into it.",
            "arguments": {
                "src_carrier": {"type": "string", "required": True},
                "src_well": {"type": "string", "required": True},
                "volume_ul": {"type": "number", "minimum": 1e-6, "required": True},
                "target_format": {"type": "string", "required": True},
                "target_slot": {"type": "string", "required": True},
                "target_id": {"type": "string", "required": False},
                "target_well": {"type": "string", "required": False},
                "aspirate_height_mm": {"type": "number", "minimum": 0.0, "required": False},
                "duration_s": {"type": "number", "minimum": 0.0, "required": False},
                "label": {"type": "string", "required": False},
            },
            "preconditions": "source confirmed, target slot free and format-compatible",
            "synchronous": True,
            "budget": ["actions", "time_s"],
        },
        "advance": {
            "description": "Advance the unified LabWorld clock by duration_s seconds, settling scheduled hooks and jobs.",
            "arguments": {
                "duration_s": {"type": "number", "minimum": 0.0, "required": True},
            },
            "preconditions": "finite non-negative duration within time_s budget",
            "synchronous": True,
            "budget": ["actions", "time_s"],
        },
    }
    if full_on:
        actions["return_retained_vial"] = {
            "description": "Return retained analytical single-well vial liquid to Workcell, Biophysics, Physchem, or Analytical.",
            "arguments": {
                "carrier": {"type": "string", "required": True},
                "dst_carrier": {"type": "string", "required": True},
                "dst_well": {"type": "string", "required": True},
                "volume_ul": {"type": "number", "minimum": 1e-6, "required": True},
                "target_family": {"type": "string", "enum": list(_RETAINED_TARGET_FAMILIES), "required": False},
                "duration_s": {"type": "number", "minimum": 0.0, "required": False},
                "label": {"type": "string", "required": False},
            },
            "preconditions": "single-well analytical carrier not locked by running device",
            "synchronous": True,
            "budget": ["actions", "time_s"],
        }
        actions["aliquot_retained_vial"] = {
            "description": "Aliquot retained analytical single-well vial liquid into a new destination carrier.",
            "arguments": {
                "carrier": {"type": "string", "required": True},
                "volume_ul": {"type": "number", "minimum": 1e-6, "required": True},
                "target_format": {"type": "string", "required": True},
                "target_slot": {"type": "string", "required": True},
                "target_id": {"type": "string", "required": False},
                "target_well": {"type": "string", "required": False},
                "target_family": {"type": "string", "enum": list(_RETAINED_TARGET_FAMILIES), "required": False},
                "duration_s": {"type": "number", "minimum": 0.0, "required": False},
                "label": {"type": "string", "required": False},
            },
            "preconditions": "single-well analytical carrier idle, target slot free",
            "synchronous": True,
            "budget": ["actions", "time_s"],
        }
    return actions


def full_family_device_action_schemas(asset: str, adapter: Any | None = None) -> dict[str, dict[str, Any]]:
    """Return public CLI/MCP call action schemas for a Wave U2 full-family device."""
    _ = adapter
    if asset in ANALYTICAL_FAMILY_ASSETS:
        actions: dict[str, dict[str, Any]] = {
            "set_parameters": {
                "description": f"Configure vendor method settings on {asset}.",
                "arguments": {"params": {"type": "object", "required": True}},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }
        if asset == "agilent_gc8890b":
            actions["run_blank"] = {
                "description": "Start a blank GC run on the unified LabWorld clock.",
                "arguments": {},
                "preconditions": "device idle",
                "synchronous": False,
                "budget": ["actions"],
            }
        elif asset == "biotage_extrahera":
            actions["run_method"] = {
                "description": "Start an SPE method on seated sample/collection/solvent carriers.",
                "arguments": {"rows": {"type": "array", "required": True}},
                "preconditions": "device idle and required carriers seated",
                "synchronous": False,
                "budget": ["actions"],
            }
        else:
            actions["run_sequence"] = {
                "description": f"Start an analytical sequence on {asset}.",
                "arguments": {"rows": {"type": "array", "required": True}},
                "preconditions": "device idle and target vials seated",
                "synchronous": False,
                "budget": ["actions"],
            }
        return actions

    if asset in SYNTHESIS_FAMILY_ASSETS:
        return {
            "set_parameters": {
                "description": f"Configure synthesis settings on {asset}.",
                "arguments": {"params": {"type": "object", "required": True}},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            },
            "start_job": {
                "description": f"Start a synthesis job on {asset} using unified LabWorld carriers and ReactionClock.",
                "arguments": {
                    "command": {"type": "string", "required": False},
                    "arguments": {"type": "object", "required": False},
                    "settings": {"type": "object", "required": False},
                },
                "preconditions": "device idle and required vessels seated",
                "synchronous": False,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }

    if asset in BIOPHYSICS_FAMILY_ASSETS:
        return {
            "run_assay": {
                "description": f"Start a biophysics measurement on {asset} ({BIOPHYSICS_PRIMARY_METHOD[asset]}).",
                "arguments": {"arguments": {"type": "object", "required": False}},
                "preconditions": "device idle and required carrier seated",
                "synchronous": False,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }

    if asset == "gridion_mk1":
        return {
            "open_slot_lid": {"description": "Open a GridION Mk1 slot lid (X1..X5).", "arguments": {"slot": {"type": "string", "required": True}}, "preconditions": "slot idle", "synchronous": True, "budget": ["actions"]},
            "close_slot_lid": {"description": "Close a GridION Mk1 slot lid (X1..X5).", "arguments": {"slot": {"type": "string", "required": True}}, "preconditions": "slot idle", "synchronous": True, "budget": ["actions"]},
            "prime_flow_cell": {"description": "Prime a seated flow cell on slot X1..X5.", "arguments": {"slot": {"type": "string", "required": True}, "buffer_ul": {"type": "number", "minimum": 0.0, "required": False}}, "preconditions": "flow cell seated and lid closed", "synchronous": False, "budget": ["actions"]},
            "check_flow_cell": {"description": "Run flow-cell QC pore check on slot X1..X5.", "arguments": {"slot": {"type": "string", "required": True}, "duration_s": {"type": "number", "minimum": 1.0, "required": False}}, "preconditions": "flow cell seated and lid closed", "synchronous": False, "budget": ["actions"]},
            "load_library": {"description": "Transfer sequencing library onto the seated flow cell SpotON port.", "arguments": {"slot": {"type": "string", "required": True}, "carrier": {"type": "string", "required": True}, "volume_ul": {"type": "number", "minimum": 1e-6, "required": False}}, "preconditions": "flow cell seated and lid open", "synchronous": True, "budget": ["actions"]},
            "start_sequencing": {"description": "Start real-time sequencing on slot X1..X5.", "arguments": {"slot": {"type": "string", "required": True}, "run_duration_h": {"type": "number", "minimum": 0.01, "required": False}}, "preconditions": "library loaded and lid closed", "synchronous": False, "budget": ["actions"]},
            "wash_flow_cell": {"description": "Wash a flow cell on slot X1..X5.", "arguments": {"slot": {"type": "string", "required": True}, "duration_s": {"type": "number", "minimum": 1.0, "required": False}}, "preconditions": "flow cell seated and lid closed", "synchronous": False, "budget": ["actions"]},
            "recover": {"description": "Recover a faulted GridION slot.", "arguments": {"slot": {"type": "string", "required": True}}, "preconditions": "slot faulted", "synchronous": True, "budget": ["actions"]},
        }

    if asset in DNA_FAMILY_ASSETS:
        return {
            "run_assay": {
                "description": f"Run primary DNA-chain operation on {asset} ({DNA_PRIMARY_METHOD[asset]}).",
                "arguments": {"arguments": {"type": "object", "required": False}},
                "preconditions": "device idle and required carrier seated",
                "synchronous": False,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }

    if asset in PHYSCHEM_FAMILY_ASSETS:
        return {
            "open_access": {"description": f"Open sample access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
            "close_access": {"description": f"Close sample access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
            "start_method": {"description": f"Start a physchem method on {asset}.", "arguments": {"arguments": {"type": "object", "required": False}}, "preconditions": "device idle and sample seated", "synchronous": False, "budget": ["actions"]},
            "recover": {"description": f"Clear faulted state on {asset}.", "arguments": {}, "preconditions": "device faulted", "synchronous": True, "budget": ["actions"]},
        }

    if asset in CELL_BEAD_FAMILY_ASSETS:
        return {
            "open_access": {"description": f"Open sample access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
            "close_access": {"description": f"Close sample access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
            "run_assay": {"description": f"Start cell/bead assay on {asset}.", "arguments": {"arguments": {"type": "object", "required": False}}, "preconditions": "device idle and carrier seated", "synchronous": False, "budget": ["actions"]},
            "recover": {"description": f"Clear faulted state on {asset}.", "arguments": {}, "preconditions": "device faulted", "synchronous": True, "budget": ["actions"]},
        }

    if asset in ALL_SBS_PLATE_ASSETS:
        ops_by_asset = {
            "unchained_sunscreen": ["formulate_lnp"],
            "unchained_lunatic": ["read_uv_vis"],
            "unchained_stunner": ["read_uv_vis", "read_uv_vis_dls"],
            "unchained_aunty": ["run_thermal_stability", "run_isothermal_stability"],
            "malvern_peaqdsc_automated": ["run_dsc_plate"],
            "hte_96well_reactor": ["run_parallel_reaction"],
        }
        return {
            "open_access": {
                "description": f"Open SBS plate door or motorized tray on {asset}.",
                "arguments": {},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            },
            "close_access": {
                "description": f"Close SBS plate door or retract motorized tray on {asset}.",
                "arguments": {},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            },
            "set_parameters": {
                "description": f"Configure vendor method parameters on {asset}.",
                "arguments": {"params": {"type": "object", "required": True}},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            },
            "start_operation": {
                "description": f"Run an SBS 96-well plate operation on {asset}.",
                "arguments": {
                    "operation": {"type": "string", "enum": ops_by_asset[asset], "required": False},
                    "arguments": {"type": "object", "required": False},
                },
                "preconditions": "device idle, access closed, and SBS microplate_96 seated",
                "synchronous": False,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }

    if asset in SIMREADY_ACTIVE_ASSETS:
        simready_ops = {
            "hamilton_microlab_star": ["transfer_batch", "reload_consumables"],
            "beckman_biomek_i5_i7": ["transfer_batch", "reload_consumables"],
            "tecan_fluent_evo": ["transfer_batch", "reload_consumables"],
            "integra_viaflo_96": ["transfer_batch", "reload_consumables"],
            "spt_dragonfly_discovery": ["transfer_batch", "reload_consumables"],
            "spt_mosquito_hv": ["transfer_batch", "reload_consumables"],
            "agilent_vspin_centrifuge": ["start_spin"],
            "bionex_hig_centrifuge": ["start_spin"],
            "thermo_cytomat_incubator": ["start_incubation", "set_environment"],
            "inheco_scila_odtc_thermoshake": ["start_thermal_cycle", "start_shake", "open_odtc_lid", "close_odtc_lid"],
            "carterra_lsa_lsaxt": ["print_array", "run_kinetics", "load_sensor_chip", "unload_sensor_chip", "set_deck_temperature"],
            "revvity_labchip_gxii_touch": ["load_chip", "unload_chip", "prime_chip", "run_plate"],
            "waters_halo_aura_plus": ["acquire_blank_background", "filter_and_image"],
            "unchained_big_tuna": ["set_membrane_mwco", "prewet_membrane", "run_buffer_exchange", "concentrate_wells"],
            "telesis_bioxp_9600": ["lock_cycler_lid", "unlock_cycler_lid", "configure_cartridge_lot", "synthesize_dna", "synthesize_mrna"],
        }
        actions: dict[str, dict[str, Any]] = {
            "open_access": {
                "description": f"Open front safety shield, enclosure door, or transfer gate on {asset}.",
                "arguments": {},
                "preconditions": "device idle or faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
            "close_access": {
                "description": f"Close safety shield, enclosure door, or transfer gate on {asset}.",
                "arguments": {},
                "preconditions": "device idle or faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
            "start_operation": {
                "description": f"Run a SimReady SBS operation on {asset}.",
                "arguments": {
                    "operation": {"type": "string", "enum": simready_ops[asset], "required": False},
                    "arguments": {"type": "object", "required": False},
                },
                "preconditions": "device idle and required SBS plates seated",
                "synchronous": False,
                "budget": ["actions"],
            },
            "recover": {
                "description": f"Clear faulted state on {asset}.",
                "arguments": {},
                "preconditions": "device faulted",
                "synchronous": True,
                "budget": ["actions"],
            },
        }
        if asset in ("thermo_cytomat_incubator", "inheco_scila_odtc_thermoshake", "carterra_lsa_lsaxt", "unchained_big_tuna", "telesis_bioxp_9600"):
            actions["set_parameters"] = {
                "description": f"Update environment, deck temperature, membrane MWCO, cartridge, or lid/chamber setpoints on {asset}.",
                "arguments": {"params": {"type": "object", "required": True}},
                "preconditions": "device idle",
                "synchronous": True,
                "budget": ["actions"],
            }
        return actions

    return {
        "open_access": {"description": f"Open carrier access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
        "close_access": {"description": f"Close carrier access on {asset}.", "arguments": {}, "preconditions": "device idle", "synchronous": True, "budget": ["actions"]},
        "start_operation": {"description": f"Start a workcell station operation on {asset}.", "arguments": {"operation": {"type": "string", "required": False}, "arguments": {"type": "object", "required": False}}, "preconditions": "device idle", "synchronous": False, "budget": ["actions"]},
        "recover": {"description": f"Clear faulted state on {asset}.", "arguments": {}, "preconditions": "device faulted", "synchronous": True, "budget": ["actions"]},
    }


def describe_full_family_target(snapshot: Mapping[str, Any], target: str, action: str | None = None) -> dict[str, Any]:
    """Return describe schema for a Wave U2 full-family device."""
    dev = snapshot["devices"][target]
    actions = full_family_device_action_schemas(dev["asset"])
    if action is not None:
        if action not in actions:
            raise UnsupportedAction(f"Action {action!r} is not enabled on {target!r}", f"use describe {target}")
        return {"device": target, "asset": dev["asset"], "action": action, **actions[action]}
    return {
        "device": target, "asset": dev["asset"], "family": dev["family"], "official_ops": dev["official_ops"],
        "handoff_mode": dev["handoff_mode"], "capabilities": list(dev["capabilities"]),
        "slots": list(dev["slots"]), "actions": actions, "settings": {},
    }


__all__ = [
    "ALL_FAMILY_ASSET_GROUPS",
    "ALL_SBS_PLATE_ASSETS",
    "ALL_UNIFIED_FAMILY_ASSETS",
    "ANALYTICAL_FAMILY_ASSETS",
    "BATCH1_SBS_PLATE_ASSETS",
    "BATCH2_SBS_PLATE_ASSETS",
    "BIOPHYSICS_FAMILY_ASSETS",
    "BIOPHYSICS_PRIMARY_METHOD",
    "CELL_BEAD_FAMILY_ASSETS",
    "DNA_FAMILY_ASSETS",
    "DNA_PRIMARY_METHOD",
    "FAMILY_ASSET_TO_FAMILY",
    "FAMILY_OPT_FLAGS",
    "FULL_FAMILY_WORLD_ACTIONS",
    "INERT_DEPTH_SAMPLING_FLAG",
    "INERT_DEPTH_WORLD_ACTIONS",
    "PHYSCHEM_FAMILY_ASSETS",
    "SIMREADY_ACTIVE_ASSETS",
    "SIMREADY_R1_ASSETS",
    "SIMREADY_R2_ASSETS",
    "SIMREADY_R3_ASSETS",
    "SYNTHESIS_FAMILY_ASSETS",
    "UNIFIED_FULL_FAMILIES_FLAG",
    "WORKCELL_FAMILY_ASSETS",
    "all_known_carrier_format_names",
    "any_family_extension_enabled",
    "build_seeded_family_carrier",
    "describe_full_family_target",
    "extra_world_action_schemas",
    "full_families_enabled",
    "full_family_device_action_schemas",
    "inert_depth_enabled",
    "is_full_family_adapter",
    "make_exec_err",
    "register_full_family_adapter",
    "resolve_family_carrier_format",
    "sanitize_public_payload",
    "summarize_full_family_capabilities",
]
