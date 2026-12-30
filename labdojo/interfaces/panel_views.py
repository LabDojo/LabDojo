"""Visual model selections specific to the web panel."""

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import json
from math import pi, radians, sqrt

try:
    from labdojo.model_paths import panel_path
except ModuleNotFoundError as exc:
    if exc.name != "labdojo.model_paths":
        raise
    # Standalone distributions omit the full source registry. Keep exact aliases
    # for archived world-panel snapshots without accepting arbitrary directories.
    _ARCHIVED_MODELS = {
        f"models/{folder}/{name}.glb": f"models/{name}.glb"
        for folder, names in (
            ("chemlab-assets", ("agilent_hplc1260", "binder_kbf115", "radleys_mya4", "ta_dsc2500")),
            ("chemlab-derived", ("binder_kbf115_inspection", "oxford_nanopore_gridion_mk1_ops",
                                  "radleys_mya4_ops", "ta_dsc2500_inspection")),
            ("labware", ("sbs96-standard", "stability-vial", "vial-2ml")),
        )
        for name in names
    }

    def panel_path(path):
        return _ARCHIVED_MODELS.get(path, path)


def normalize_panel_model_url(model_path: object) -> str | None:
    """Canonicalize registered model aliases before validating archived panel snapshots."""
    if type(model_path) is not str or not model_path.strip():
        return None
    trimmed = model_path.strip()
    if trimmed.startswith("labdojo/panel/"):
        return panel_path(trimmed[len("labdojo/panel/"):])
    return panel_path(trimmed.lstrip("/"))


def _canonical_view(view):
    model = view.get("model")
    if isinstance(model, str) and (canonical := panel_path(model)) != model:
        return dict(view, model=canonical)
    return view


FLEX_CHANNELS = {"liquid_handler": 1, "liquid_handler_8ch": 8, "liquid_handler_96": 96}

# Display installation for the nine connected stations. The CLI defines logical
# ports, not coordinates. Bind each port by name to a GLTFLoader node in this
# particular model. Offsets are Y-up panel mm from its top centre (or bottom
# centre for an example plate). Never derive a location from occupancy order.
_FLEX_DECK = {
    "source": {"node": "flex__slot_d2__insert", "label": "D2", "side": "top"},
    "destination": {"node": "flex__slot_d3__insert", "label": "D3", "side": "top"},
}
PIPETTING_DECKS = {
    **{asset: {"seats": _FLEX_DECK} for asset in FLEX_CHANNELS},
    "hamilton_microlab_star": {
        "seats": {
            "deck_1": {"example": "SourcePlate_-004", "side": "top"},
            "deck_2": {"example": "SourcePlate_-014", "side": "left"},
            "deck_3": {"example": "SourcePlate_-025", "side": "bottom"},
            "deck_4": {"example": "AssayPlate_96Well", "side": "right"},
        },
    },
    "beckman_biomek_i5_i7": {
        # The supports share one mesh. Site 30 is on the front grid.
        "seats": {
            "deck_1": {"example": "sbs_microplate_96", "side": "left"},
            "deck_2": {"node": "vis_base_chassis__brushed_alu", "offset_mm": [0.31, -14.95, 0], "side": "top"},
            "deck_3": {"node": "vis_base_chassis__brushed_alu", "offset_mm": [260.31, 0, 0], "side": "right"},
            "deck_4": {"node": "vis_base_chassis__deck_etched_plate", "offset_mm": [174, 0, 190],
                       "label": "30", "side": "bottom"},
        },
    },
    "tecan_fluent_evo": {
        "hide": ["sample_microplate_96_pivot"],
        "seats": {
            "deck_1": {"node": "nest_a_source_floor", "label": "A", "side": "top"},
            "deck_2": {"node": "nest_b_dest_floor", "label": "B", "side": "top"},
            # Two more holders on the free front deck, using the same authored parts.
            "deck_3": {"node": "nest_a_source_floor", "offset_mm": [0, 2, 145],
                       "adapter": ["deck_1", "nest_a_source_"], "side": "bottom"},
            "deck_4": {"node": "nest_b_dest_floor", "offset_mm": [0, 2, 145],
                       "adapter": ["deck_2", "nest_b_dest_"], "side": "bottom"},
        },
    },
    "integra_viaflo_96": {
        "hide": ["microplate_96well"],
        "seats": {
            "stage_a": {"node": "StageA_Floor", "side": "top"},
            "stage_b": {"node": "StageB_Floor", "side": "top"},
        },
    },
    "spt_dragonfly_discovery": {
        # Only the first target is on the authored moving carriage. The other
        # two are simulated holders on the 24 mm bed, in the feed bay and right bay.
        "hide": ["microplate_384", "AutoFeedReservoir"],
        "seats": {
            "source_deck": {"node": "AutoFeedReservoir", "bottom": True, "offset_mm": [0, 4.08, -4],
                            "adapter": ["target_deck_1", "StageY_PlateNest"], "side": "bottom"},
            "target_deck_1": {"node": "StageY_PlateNest", "offset_mm": [0, -9.92, 0], "side": "top"},
            "target_deck_2": {"node": "AutoFeedReservoir", "bottom": True, "offset_mm": [98, 4.08, -116],
                              "adapter": ["target_deck_1", "StageY_PlateNest"], "side": "top"},
        },
    },
    "spt_mosquito_hv": {
        "hide": ["SBS_Plate_4"],  # The fifth nest is not a fifth LabWorld port.
        "seats": {
            "deck_1": {"example": "SBS_Plate_0", "side": "top"},
            "deck_2": {"example": "SBS_Plate_1", "side": "bottom"},
            "deck_3": {"example": "Microplate_384_Pos3", "side": "top"},
            "deck_4": {"example": "SBS_Plate_3", "side": "bottom"},
        },
    },
}

# Other usable sites measured on this installation. The legacy profiles above
# are also the initial bindings. Keep the model transforms out of Agent receipts.
_EXTRA_SITES = {
    "hamilton_microlab_star": {
        "L1": {"node": "PlateCar1_Body", "offset_mm": [0, 0, -170], "side": "top"},
    },
    "beckman_biomek_i5_i7": {
        # The etched grid is offset from the chassis centre. Sites 20 and 30
        # are two printed columns apart, not mirror images about x = 0.
        "20": {"node": "vis_base_chassis__deck_etched_plate", "offset_mm": [-127, 0, 190], "side": "bottom"},
    },
    "tecan_fluent_evo": {
        "F2": {"node": "nest_a_source_floor", "offset_mm": [180, 2, 155],
               "adapter": ["deck_1", "nest_a_source_"], "side": "bottom"},
    },
}


def pipetting_deck_view(asset, slots):
    """Map this frame's port assignments to anchors. Never keep unbound sample props."""
    from labdojo.labworld.deck_layout import DECKS

    base = PIPETTING_DECKS[asset]
    if not any("site" in slot for slot in slots.values()):
        return base
    sites = {key: slot["site"] for key, slot in slots.items()}
    if asset in FLEX_CHANNELS:
        # Route both labels outwards, even when two adjacent sites are selected.
        cols = [int(site[1]) for site in sites.values()]
        seats = {}
        for key, site in sites.items():
            prefix = f"flex__slot_{site.lower()}__"
            left = int(site[1]) < max(cols) or max(cols) == 1
            seats[key] = {"node": prefix + "insert", "cover": prefix + "id",
                          "label": site, "side": "left" if left else "right"}
        return {"seats": seats}
    anchors = {site: base["seats"][key] for key, site in DECKS[asset].defaults.items()}
    anchors.update(_EXTRA_SITES.get(asset, {}))
    hidden = list(base.get("hide", []))
    hidden.extend(anchor["example"] for anchor in anchors.values() if "example" in anchor)
    seats = {key: {**anchors[site], "label": site} for key, site in sites.items()}
    for spec in seats.values():
        if asset == "hamilton_microlab_star" and spec["label"] == "L2" and "L1" in sites.values():
            spec["side"] = "right"
        if asset == "tecan_fluent_evo" and spec["label"] == "F2":
            # Point into the unused bay so adjacent labels stay legible on the small plan.
            spec["side"] = "right" if "F1" in sites.values() else "left"
    return {"seats": seats, "hide": hidden}


_FLEX_PIPETTES = {
    "liquid_handler": "Opentrons Flex Single-Channel Pipette",
    "liquid_handler_8ch": "Opentrons Flex 8-Channel Pipette (5-1000 µL)",
    "liquid_handler_96": "Opentrons Flex 96-Channel Pipette (5-1000 µL)",
}
_FLEX_MODELS = {
    "liquid_handler_8ch": "models/opentrons_flex_8ch.glb",
    "liquid_handler_96": "models/opentrons_flex_96ch.glb",
}
_FLEX_REFERENCE = "https://docs.opentrons.com/flex/system-description/pipettes/"
_C170I_SOURCE = "models/eppendorf_cellxpertc170i.glb"
_5910RI_SOURCE = "models/eppendorf_5910ri.glb"
_405TS_SOURCE = "models/biotek_405ts.glb"
_S1_SOURCE = "models/azenta_intellixcap_s1.glb"
_EXTRAHERA_SOURCE = "models/biotage_extrahera.glb"
_EXTRAHERA_CAROUSEL = "models/biotage_extrahera_classic_carousel.glb"
_BIACORE_SOURCE = "models/cytiva_biacoret200.glb"
_PA800_SOURCE = "models/sciex_pa800.glb"
_KBF_SOURCE = "models/binder_kbf115.glb"
_KBF_INSPECTION = "models/binder_kbf115_inspection.glb"
_DSC_SOURCE = "models/ta_dsc2500.glb"
_DSC_INSPECTION = "models/ta_dsc2500_inspection.glb"
_MINIFLEX_SOURCE = "models/rigaku_miniflex600.glb"
_LYOVAPOR_SOURCE = "models/buchi_lyovapor_l250.glb"
_LYOVAPOR_PREVIEW = "models/buchi_lyovapor_l250_preview.glb"
_CYTOMAT_SOURCE = "models/thermo_cytomat_incubator.glb"
_HPLC_SOURCE = "models/agilent_hplc1260.glb"
_MONOWAVE_SOURCE = "models/antonpaar_monowave400.glb"
_MONOWAVE_HINGED = "models/antonpaar_monowave400_hinged.glb"
_ICPMS_SOURCE = "models/shimadzu_icpms2030.glb"
_ICPMS_PLASMA = "models/shimadzu_icpms2030_plasma.glb"
_TGA_SOURCE = "models/ta_tga5500.glb"
_QUANTOS_SOURCE = "models/mt_quantos_q2.glb"
_STX44_DC2SA_SOURCE = "models/liconic_stx44_dc2sa.glb"
_STX44_DFSA_SOURCE = "models/liconic_stx44_dfsa.glb"
_MIVAC_SOURCE = "models/genevac_mivac2.glb"
_PLATE_HOTEL_SOURCE = "models/plate_hotel.glb"
_TOCL_SOURCE = "models/shimadzu_tocl.glb"
_TOCL_DOORS = "models/shimadzu_tocl_doors.glb"
_MP70_SOURCE = "models/mt_mp70.glb"
_MP70_LID = "models/mt_mp70_lid.glb"
_MYA4_SOURCE = "models/radleys_mya4.glb"
_MYA4_OPS = "models/radleys_mya4_ops.glb"
_ORBITRAP_SOURCE = "models/thermo_orbitrapexploris_vanquish.glb"
_ORBITRAP_STATUS = "models/thermo_orbitrapexploris_status.glb"
_HS8697_SOURCE = "models/agilent_hs8697_racks.glb"
_HS8697_HOOD = "models/agilent_hs8697_hood.glb"
_KF899_SOURCE = "models/metrohm_899_885.glb"
_KF899_SHIELD = "models/metrohm_899_885_shield.glb"
_SELEKT_SOURCE = "models/biotage_selekt.glb"
_SELEKT_VALVE = "models/biotage_selekt_valve.glb"
_LC1290_SOURCE = "models/agilent_1290infinity.glb"
_LC1290_VALVE = "models/agilent_1290infinity_valve.glb"
_SYRRIS_SOURCE = "models/syrris_asiadiscovery.glb"
_SYRRIS_PLUNGERS = "models/syrris_asiadiscovery_plungers.glb"
_PEELER_SOURCE = "models/plate_peeler.glb"
_RGB_IMAGER_SOURCE = "models/rgb_imager.glb"
_S1_OPS = "models/azenta_intellixcap_s1_ops.glb"
_A4S_SOURCE = "models/azenta_a4s.glb"
_A4S_OPS = "models/azenta_a4s_ops.glb"
_REAGENT_DISP_SOURCE = "models/reagent_dispenser.glb"
_REAGENT_DISP_OPS = "models/reagent_dispenser_ops.glb"
# Stage 3B-1 (Wave 3B-1) official_ops sources and Batch B7 derived GLBs.
_CFX_SOURCE = "models/biorad_cfxopus.glb"
_CFX_OPS = "models/biorad_cfxopus_ops.glb"
_NANODROP_SOURCE = "models/microvolume_uv.glb"
_LIBERTY_SOURCE = "models/cem_libertyblue.glb"
_OLIGOSYNT_SOURCE = "models/cytiva_ktaoligosynt.glb"
_OLIGOSYNT_OPS = "models/cytiva_ktaoligosynt_ops.glb"
_IGNITE_SOURCE = "models/cytiva_nanoassemblrignite.glb"
_GRIDION_SOURCE = "models/oxford_nanopore_gridion_mk1.glb"
_GRIDION_OPS = "models/oxford_nanopore_gridion_mk1_ops.glb"
# Stage 3B-2 (Wave 3B-2) official_ops sources and Batch B8 derived GLBs.
_BIACORE_OPEN_SLOT = "models/cytiva_biacoret200_open_slot.glb"
_PEAQITC_SOURCE = "models/biophysics_peaqitc_automated.glb"
_DYNAPRO_SOURCE = "models/biophysics_dynapro.glb"
_UNCLE_SOURCE = "models/biophysics_uncle.glb"
_MAURICE_SOURCE = "models/biophysics_maurice.glb"
_PROTEIN_BLI_SOURCE = "models/protein_bli.glb"
_PROTEIN_NANODSF_SOURCE = "models/protein_nanodsf.glb"
_PROTEIN_SEC_SOURCE = "models/protein_sec.glb"
_PROTEIN_SEC_OPS = "models/protein_sec_ops.glb"
# Stage 3B-3 & 3B-4 (Wave 3B-3 / 3B-4) official_ops sources and Batch B8 derived GLB.
_MERMADE_SOURCE = "models/mermade_192e.glb"
_AGILENT5400_SOURCE = "models/agilent_5400.glb"
_QUBIT_SOURCE = "models/qubit_flex.glb"
_SEQSTUDIO_SOURCE = "models/seqstudio.glb"
_CELL_IMAGER_SOURCE = "models/cell_imager.glb"
_FACSARIA_SOURCE = "models/bd_facsariaiii_plate_loader.glb"
_FACSARIA_OPS = "models/bd_facsariaiii_ops.glb"
_CEDEX_SOURCE = "models/cedex_hires.glb"
_KINGFISHER_SOURCE = "models/kingfisher_flex.glb"
_NEPHELOSTAR_SOURCE = "models/nephelostar_plus.glb"
# Stage 3B-5 (Wave 3B-5) official_ops sources and Batch B9 derived GLBs.
_C170I_INSPECTION = "models/eppendorf_cellxpertc170i_inspection.glb"
_PLATE_SHAKER_SOURCE = "models/plate_shaker.glb"
_IKA_KS4000_SOURCE = "models/ika_ks4000.glb"
_IKA_KS4000_OPS = "models/ika_ks4000_ops.glb"
_405TS_OPS = "models/biotek_405ts_ops.glb"

# Declarative official_ops public-state to GLB node bindings for non-bio instruments.
# Kept strictly opt-in (via cli_mode="official_ops" / official_ops_view) so default panel_view()
# and catalogue_view() stay byte-for-byte compatible with legacy workcells and official_ops=False.
OFFICIAL_OPS_DOOR_BINDINGS = {
    "agilent_hplc1260": {
        "state_fields": ("door_open",),
        "model": _HPLC_SOURCE,
        "parts": (
            {"node": "hplc1260__injector_door", "axis": [0, 1, 0], "radians": -1.5708, "stage": 0},
        ),
    },
    "rigaku_xrd": {
        "state_fields": ("door_open",),
        "model": _MINIFLEX_SOURCE,
        "parts": (
            {"node": "rigaku_miniflex600__door", "axis": [0, 0, 1], "radians": 1.570796, "stage": 0},
        ),
    },
    "ta_dsc2500": {
        "state_fields": ("cell_lid_open", "lid_open"),
        "model": _DSC_INSPECTION,
        "parts": (
            {"node": "ta_dsc2500__autolid_pickup", "translation_m": [0, 0, .0015], "stage": 0},
            {"node": "ta_dsc2500__autolid_lift", "translation_m": [0, 0, .014], "stage": 1},
            {"node": "ta_dsc2500__autolid_slide", "translation_m": [0, -.09, 0], "stage": 2},
        ),
        "fallback_model": _DSC_SOURCE,
        "fallback_parts": (
            {"node": "ta_dsc2500__lid", "translation_m": [0, .0569, .019], "stage": 0},
        ),
    },
    "binder_kbf": {
        "state_fields": ("door_open",),
        "model": _KBF_INSPECTION,
        "parts": (
            {"node": "binder_kbf115__outer_door", "axis": [0, 0, 1], "radians": radians(110), "stage": 0},
            {"node": "binder_kbf115__glass_door", "axis": [0, 0, 1], "radians": 1.65, "stage": 1},
        ),
        "fallback_model": _KBF_SOURCE,
        "fallback_parts": (
            {"node": "binder_kbf115__outer_door", "axis": [0, 0, 1], "radians": 1.75, "stage": 0},
            {"node": "binder_kbf115__glass_door", "axis": [0, 0, 1], "radians": 1.65, "stage": 1},
        ),
    },
    "biotage_extrahera": {
        "state_fields": ("door_open",),
        "model": _EXTRAHERA_SOURCE,
        # Top-hinged shield hangs along -Z at the front (-Y) face; negative X rotation swings it outward and upward.
        "parts": (
            {"node": "extrahera__safety_shield", "axis": [1, 0, 0], "radians": -radians(80), "stage": 0},
        ),
    },
    "buchi_lyo": {
        "state_fields": ("door_open",),
        "model": _LYOVAPOR_PREVIEW,
        "parts": (
            {"node": "lid_joint", "axis": [0, 0, -1], "radians": radians(105), "stage": 0},
        ),
        "fallback_model": _LYOVAPOR_SOURCE,
        "fallback_parts": (
            {"node": "lid_joint", "translation_m": [0, 0, .35], "stage": 0},
            {"node": "accessory_chamber", "translation_m": [0, 0, .35], "stage": 0},
        ),
    },
    "antonpaar_monowave400": {
        "state_fields": ("cover_open",),
        "model": _MONOWAVE_HINGED,
        # Derived rear-hinged lid swings back +85 deg around lid_hinge; never double-moves child lid.
        "parts": (
            {"node": "antonpaar_monowave400__lid_hinge", "axis": [1, 0, 0], "radians": 1.4835, "stage": 0},
        ),
        "fallback_model": _MONOWAVE_SOURCE,
        "fallback_parts": (
            {"node": "antonpaar_monowave400__lid", "translation_m": [0, 0, .15], "stage": 0},
        ),
    },
    "shimadzu_icpms2030": {
        "state_fields": ("plasma_ignited",),
        "model": _ICPMS_PLASMA,
        "parts": (),
        # Emissive plasma core inside shimadzu_icpms2030__torch; hidden unless plasma_ignited is strictly True.
        "visibility": (
            {"node": "shimadzu_icpms2030__plasma_glow", "default_visible": False},
        ),
    },
    "ta_tga5500": {
        "state_fields": ("cell_lid_open", "lid_open"),
        "model": _TGA_SOURCE,
        # Lower the vertical furnace along -Z to open the sample zone; never drive ta_tga5500__carousel.
        "parts": (
            {"node": "ta_tga5500__furnace", "translation_m": [0, 0, -.11], "stage": 0},
        ),
    },
    "powder_dosing_station": {
        "state_fields": ("draft_shield_open",),
        "model": _QUANTOS_SOURCE,
        # Synchronized 4-part Quantos draft shield; never drive quantos__sample_container.
        "parts": (
            {"node": "quantos__front_door_lever", "axis": [1, 0, 0], "radians": -2.7751, "stage": 0},
            {"node": "quantos__front_door_hinge", "axis": [1, 0, 0], "radians": 1.4226, "stage": 0},
            {"node": "quantos__side_door_left_slide", "translation_m": [0, .16, 0], "stage": 0},
            {"node": "quantos__side_door_right_slide", "translation_m": [0, .16, 0], "stage": 0},
        ),
    },
    "liconic_stx44_dc2sa": {
        "state_fields": ("transfer_gate_open", "gate_open"),
        "model": _STX44_DC2SA_SOURCE,
        # Rear automated transfer gate slides down along -Y; never drive front service_door or glass_door.
        "parts": (
            {"node": "liconic_stx44_dc2sa__auto_gate", "translation_m": [0, -.076, 0], "stage": 0},
        ),
    },
    "liconic_stx44_dfsa": {
        "state_fields": ("transfer_gate_open", "gate_open"),
        "model": _STX44_DFSA_SOURCE,
        "parts": (
            {"node": "liconic_stx44_dfsa__auto_gate", "translation_m": [0, -.076, 0], "stage": 0},
        ),
    },
    "vacuum_concentrator": {
        "state_fields": ("lid_open",),
        "model": _MIVAC_SOURCE,
        # Rear-hinged chamber lid rotates up along -X; never drive genevac_mivac2__basket_left.
        "parts": (
            {"node": "genevac_mivac2__lid", "axis": [1, 0, 0], "radians": -1.7453, "stage": 0},
        ),
    },
    "plate_hotel": {
        "state_fields": ("front_door_open",),
        "model": _PLATE_HOTEL_SOURCE,
        # Front doors open in two stages (outer -> inner glass); rear RobotGate_S10 runs independently.
        # Strictly isolates Handler* and closing-pair nodes (*_S27/*_S28) of the 50-part preview.
        "parts": (
            {"node": "FrontDoor_S0", "axis": [0, 1, 0], "radians": 1.745329252, "stage": 0},
            {"node": "GlassDoor_S1", "axis": [0, 1, 0], "radians": 1.570796327, "stage": 1},
        ),
        "extra_bindings": (
            {
                "state_fields": ("transfer_gate_open", "gate_open"),
                "parts": (
                    {"node": "RobotGate_S10", "translation_m": [0, -.11, 0], "stage": 0},
                ),
            },
        ),
    },
    "shimadzu_tocl": {
        "state_fields": ("door_open",),
        "model": _TOCL_DOORS,
        # Derived left-front hinge (-100 deg) and rear top-cover hinge (+80 deg) swing outward without colliding.
        # Base shimadzu_tocl.glb lacks hinge pivots and degrades safely to closed (never rotates un-hinged meshes).
        "parts": (
            {"node": "shimadzu_tocl__front_door_hinge", "axis": [0, 0, 1], "radians": -1.7453, "stage": 0},
            {"node": "shimadzu_tocl__top_cover_hinge", "axis": [1, 0, 0], "radians": 1.3963, "stage": 0},
        ),
        "fallback_model": _TOCL_SOURCE,
        "fallback_parts": (),
    },
    "mt_mp70": {
        "state_fields": ("lid_open", "cover_open"),
        "model": _MP70_LID,
        # Derived rear hinge (+75 deg) flips top_cover upward while capillary_insert stays stationary under housing.
        "parts": (
            {"node": "mt_mp70__top_cover_hinge", "axis": [1, 0, 0], "radians": 1.3090, "stage": 0},
        ),
        "fallback_model": _MP70_SOURCE,
        "fallback_parts": (),
    },
    "radleys_mya4": {
        "state_fields": ("shield_open",),
        "model": _MYA4_OPS,
        # Derived rear-hinged polycarbonate shield swings upward (-80 deg around X);
        # extra channel lights inert_led when inert_purged is True or purged_zones is non-empty.
        "parts": (
            {"node": "radleys_mya4__safety_shield_hinge", "axis": [1, 0, 0], "radians": -1.3963, "stage": 0},
        ),
        "fallback_model": _MYA4_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("inert_purged",),
                "non_empty_array_fields": ("purged_zones",),
                "parts": (),
                "visibility": (
                    {"node": "radleys_mya4__inert_led", "default_visible": False},
                ),
            },
        ),
    },
    "thermo_orbitrapexploris": {
        "state_fields": ("standby", "source_standby"),
        "model": _ORBITRAP_STATUS,
        "parts": (),
        # Inverted strict-boolean LED: lit only when standby/source_standby is explicitly False;
        # leaves legacy workcell_access_node="VH_SamplerDoor" unaffected.
        "visibility": (
            {"node": "thermo_orbitrapexploris__source_led", "default_visible": False, "invert": True},
        ),
        "fallback_model": _ORBITRAP_SOURCE,
        "fallback_parts": (),
    },
    "agilent_hs8697": {
        "state_fields": ("oven_hood_open", "hood_open"),
        "model": _HS8697_HOOD,
        # Derived rear hinge swings OvenHood +70 deg upward while InternalOven stays fixed under chassis.
        "parts": (
            {"node": "OvenHoodHinge", "axis": [1, 0, 0], "radians": 1.2217, "stage": 0},
        ),
        "fallback_model": _HS8697_SOURCE,
        "fallback_parts": (),
    },
    "metrohm_899": {
        "state_fields": ("shield_open",),
        "model": _KF899_SHIELD,
        # Derived top-rear hinge swings KF885_SafetyShield outward/upward (-80 deg around X);
        # leaves legacy workcell_access_node="KF885_Lift" operating independently.
        "parts": (
            {"node": "KF885_SafetyShieldHinge", "axis": [1, 0, 0], "radians": -1.3963, "stage": 0},
        ),
        "fallback_model": _KF899_SOURCE,
        "fallback_parts": (),
    },
    "biotage_selekt": {
        "state_fields": ("lines_primed",),
        "model": _SELEKT_VALVE,
        # Derived selector_valve with centroid pivot rotates +90 deg around Y when lines_primed=True;
        # independent non-door actuator coexists with legacy workcell_access_node="biotage_selekt__tray".
        "parts": (
            {"node": "biotage_selekt__selector_valve", "axis": [0, 1, 0], "radians": 1.5708, "stage": 0},
        ),
        "fallback_model": _SELEKT_SOURCE,
        "fallback_parts": (),
    },
    "agilent_1290infinity": {
        "state_fields": ("purge_valve_open",),
        "model": _LC1290_VALVE,
        # Derived purge_valve knob on pump_head_0 front face rotates +90 deg around Y when purge_valve_open=True;
        # independent non-door actuator coexists with legacy workcell_access_node="agilent_1290infinity__sample_drawer".
        "parts": (
            {"node": "agilent_1290infinity__purge_valve", "axis": [0, 1, 0], "radians": 1.5708, "stage": 0},
        ),
        "fallback_model": _LC1290_SOURCE,
        "fallback_parts": (),
    },
    "syrris_asiadiscovery": {
        "state_fields": ("pumps_primed",),
        "model": _SYRRIS_PLUNGERS,
        # Derived 4 synchronized stage-0 syringe plungers advance +25 mm along +Z when pumps_primed=True;
        # independent non-door actuators coexist with legacy workcell_access_node="syrris_asiadiscovery__chip_clamp".
        "parts": (
            {"node": "syrris_asiadiscovery__plunger_0", "translation_m": [0, 0, .025], "stage": 0},
            {"node": "syrris_asiadiscovery__plunger_1", "translation_m": [0, 0, .025], "stage": 0},
            {"node": "syrris_asiadiscovery__plunger_2", "translation_m": [0, 0, .025], "stage": 0},
            {"node": "syrris_asiadiscovery__plunger_3", "translation_m": [0, 0, .025], "stage": 0},
        ),
        "fallback_model": _SYRRIS_SOURCE,
        "fallback_parts": (),
    },
    "plate_peeler": {
        "state_fields": ("tape_fresh",),
        "model": _PEELER_SOURCE,
        # Counter-rotating peel tape reels around Z (+90/-90 deg) when tape_fresh=True;
        # keeps SafetyCover, PlateStage, and PreviewLabware strictly untouched.
        "parts": (
            {"node": "SupplyTapeHub", "axis": [0, 0, 1], "radians": 1.5708, "stage": 0},
            {"node": "SealCollectionReel", "axis": [0, 0, 1], "radians": -1.5708, "stage": 0},
        ),
    },
    "rgb_imager": {
        "state_fields": ("focus_locked",),
        "model": _RGB_IMAGER_SOURCE,
        # Objective turret elevates +8 mm along +Y when focus_locked=True (strict non-bio dye context);
        # independent non-door actuator coexists with legacy workcell_access_node="TopLoadingDoor".
        "parts": (
            {"node": "SixPositionObjectiveTurret", "translation_m": [0, .008, 0], "stage": 0},
        ),
    },
    "tube_decapper": {
        "state_fields": ("torque_calibrated",),
        "model": _S1_OPS,
        "parts": (),
        # Dual strict-boolean status LEDs on controller fascia; catalogue_view inspection GLB stays untouched.
        "visibility": (
            {"node": "intellixcap_s1__torque_cal_led", "default_visible": False},
        ),
        "fallback_model": _S1_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("caps_checked",),
                "parts": (),
                "visibility": (
                    {"node": "intellixcap_s1__cap_sensor_led", "default_visible": False},
                ),
            },
        ),
    },
    "plate_sealer": {
        "state_fields": ("platen_ready",),
        "model": _A4S_OPS,
        "parts": (),
        # Primary platen_ready LED + independent foil_advanced/foil_ready film roll axle rotation around X (-90 deg).
        "visibility": (
            {"node": "ahs__platen_ready_led", "default_visible": False},
        ),
        "fallback_model": _A4S_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("foil_advanced", "foil_ready"),
                "parts": (
                    {"node": "ahs__film_roll_axle", "axis": [1, 0, 0], "radians": -1.5708, "stage": 0},
                ),
            },
        ),
    },
    "reagent_dispenser": {
        "state_fields": ("cassette_primed",),
        "model": _REAGENT_DISP_OPS,
        # Primary cassette_primed channel drives PumpRotor (+90 deg Z) + primed_led; extra channel drives clean_led.
        # Keeps PlateCarrier and RotorCover strictly isolated.
        "parts": (
            {"node": "PumpRotor", "axis": [0, 0, 1], "radians": 1.5708, "stage": 0},
        ),
        "visibility": (
            {"node": "reagent_dispenser__primed_led", "default_visible": False},
        ),
        "fallback_model": _REAGENT_DISP_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("cassette_clean",),
                "parts": (),
                "visibility": (
                    {"node": "reagent_dispenser__clean_led", "default_visible": False},
                ),
            },
        ),
    },
    # ---- Stage 3B-1 (Wave 3B-1): 3 Class A native GLBs + 3 Batch B7 derived GLBs.
    "qpcr_cycler": {
        "state_fields": ("lid_open",),
        "model": _CFX_OPS,
        # Derived hood pocket receives the motorized heated lid sliding +180 mm along GLB +Y;
        # extra channel lights the lid-mounted amber preheat bar when lid_preheated is True.
        "parts": (
            {"node": "biorad_cfxopus__lid", "translation_m": [0, .18, 0], "stage": 0},
        ),
        # The base hood has no pocket, so the base GLB degrades safely to a closed lid.
        "fallback_model": _CFX_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("lid_preheated",),
                "parts": (),
                "visibility": (
                    {"node": "biorad_cfxopus__lid_preheated_led", "default_visible": False},
                ),
            },
        ),
    },
    "microvolume_uv": {
        "state_fields": ("arm_open",),
        "model": _NANODROP_SOURCE,
        # SampleAccess origin coincides with HingePin; same pose as the scene.js NANODROP inspection preview.
        "parts": (
            {"node": "SampleAccess", "axis": [1, 0, 0], "radians": -1.0821041362364843, "stage": 0},
        ),
    },
    "cem_libertyblue": {
        "state_fields": ("hood_open",),
        "model": _LIBERTY_SOURCE,
        # Reuses the verified two-stage inspection motion; reactor_cover is also the workcell_access_node.
        "parts": (
            {"node": "cem_libertyblue__reactor_cover", "translation_m": [0, 0, .08], "stage": 0},
            {"node": "cem_libertyblue__reactor_clamp", "translation_m": [0, 0, .04], "stage": 1},
        ),
    },
    "cytiva_oligosynt": {
        "state_fields": ("enclosure_open",),
        "model": _OLIGOSYNT_OPS,
        # Derived left-hinged acrylic enclosure door swings -106 deg around Z;
        # legacy workcell_access_node="cytiva_ktaoligosynt__column_clamp" stays independent.
        "parts": (
            {"node": "cytiva_ktaoligosynt__enclosure_door", "axis": [0, 0, 1], "radians": -1.85, "stage": 0},
        ),
        "fallback_model": _OLIGOSYNT_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("amidites_primed",),
                "parts": (),
                "visibility": (
                    {"node": "cytiva_ktaoligosynt__amidites_primed_led", "default_visible": False},
                ),
            },
            {
                "state_fields": ("lines_flushed",),
                "parts": (),
                "visibility": (
                    {"node": "cytiva_ktaoligosynt__lines_flushed_led", "default_visible": False},
                ),
            },
            {
                "state_fields": ("pressure_tested",),
                "parts": (),
                "visibility": (
                    {"node": "cytiva_ktaoligosynt__pressure_ok_led", "default_visible": False},
                ),
            },
        ),
    },
    "ignite": {
        "state_fields": ("lid_open",),
        "model": _IGNITE_SOURCE,
        # Lid origin sits on the rear-top hinge; also the workcell_access_node (shared part, wrapped once).
        "parts": (
            {"node": "cytiva_nanoassemblrignite__lid", "axis": [1, 0, 0], "radians": -1.4, "stage": 0},
        ),
    },
    "gridion_mk1": {
        "state_fields": ("lid_open",),
        "model": _GRIDION_OPS,
        # Derived GLB rests the sliding lid closed over X1-X5; opening slides it -125 mm back to the parked pose.
        "parts": (
            {"node": "Parked sliding lid", "translation_m": [0, 0, -.125], "stage": 0},
        ),
        # The base GLB rests the lid parked open, so it degrades safely without motion.
        "fallback_model": _GRIDION_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                # Summary indicator: lit while any flow cell position is sequencing (active_slots non-empty).
                "state_fields": (),
                "non_empty_array_fields": ("active_slots",),
                "parts": (),
                "visibility": (
                    {"node": "gridion_mk1__flowcell_ready_led", "default_visible": False},
                    {"node": "gridion_mk1__bay_led_x1", "default_visible": False},
                    {"node": "gridion_mk1__bay_led_x2", "default_visible": False},
                    {"node": "gridion_mk1__bay_led_x3", "default_visible": False},
                    {"node": "gridion_mk1__bay_led_x4", "default_visible": False},
                    {"node": "gridion_mk1__bay_led_x5", "default_visible": False},
                ),
            },
        ),
    },
    # ---- Stage 3B-2 (Wave 3B-2): 5 biophysics + 3 protein characterization instruments.
    "cytiva_biacoret200": {
        "state_fields": ("compartment_open",),
        "model": _BIACORE_OPEN_SLOT,
        # Sample compartment rack tray carriage slides out along GLB -Y and chip port cover hinges open +90 deg X.
        "parts": (
            {"node": "cytiva_biacoret200__rack_tray_carriage", "translation_m": [0, -.17, 0], "stage": 0},
            {"node": "cytiva_biacoret200__chip_port_cover", "axis": [1, 0, 0], "radians": 1.5708, "stage": 0},
        ),
        # Base GLB carries the same carriage node without the open-slot cut; degrade safely with empty fallback_parts.
        "fallback_model": _BIACORE_SOURCE,
        "fallback_parts": (),
    },
    "malvern_peaqitc_automated": {
        "state_fields": ("deck_cover_open",),
        "model": _PEAQITC_SOURCE,
        # Two-stage deck access: paired doors swing apart (stage 0), then TitrationArm lifts and SampleTray extends (stage 1).
        "parts": (
            {"node": "LeftDoor", "axis": [0, 1, 0], "radians": -2.0944, "stage": 0},
            {"node": "RightDoor", "axis": [0, 1, 0], "radians": 2.0944, "stage": 0},
            {"node": "TitrationArm", "translation_m": [0, .095, 0], "stage": 1},
            {"node": "SampleTray", "translation_m": [0, 0, .34], "stage": 1},
        ),
    },
    "wyatt_dynapro_pr3": {
        "state_fields": ("plate_door_open",),
        "model": _DYNAPRO_SOURCE,
        # TopDoor slides back along -Z; also the workcell_access_node. SamplePlate is never driven.
        "parts": (
            {"node": "TopDoor", "translation_m": [0, 0, -.135], "stage": 0},
        ),
    },
    "unchained_uncle": {
        "state_fields": ("tray_open",),
        "model": _UNCLE_SOURCE,
        # Three-stage Uni tray access: SampleDoor lowers (0), SampleDrawer extends (1), InsulatingLid lifts (2).
        "parts": (
            {"node": "SampleDoor", "translation_m": [0, -.19, 0], "stage": 0},
            {"node": "SampleDrawer", "translation_m": [0, 0, .23], "stage": 1},
            {"node": "InsulatingLid", "translation_m": [0, .06, 0], "stage": 2},
        ),
    },
    "proteinsimple_maurice": {
        "state_fields": ("door_open",),
        "model": _MAURICE_SOURCE,
        # Side-hinged instrument door; also the workcell_access_node. Cartridge and SamplePlate are never driven.
        "parts": (
            {"node": "Door", "axis": [0, 1, 0], "radians": 2.5559, "stage": 0},
        ),
    },
    "protein_bli": {
        "state_fields": ("tray_open",),
        "model": _PROTEIN_BLI_SOURCE,
        # Top-hinged SampleAccess hood flips open -1.15 rad around X under explicit official_ops view while
        # scene.js releases tray_node from bindReader; default workcells and ?demo=protein stay on bindReader.
        "parts": (
            {"node": "SampleAccess", "axis": [1, 0, 0], "radians": -1.15, "stage": 0},
        ),
    },
    "protein_nanodsf": {
        "state_fields": ("tray_open",),
        "model": _PROTEIN_NANODSF_SOURCE,
        # SampleAccess capillary drawer slides +140 mm along +Z under explicit official_ops view;
        # same bindReader arbitration as protein_bli so default workcells and ?demo=protein stay unchanged.
        "parts": (
            {"node": "SampleAccess", "translation_m": [0, 0, .14], "stage": 0},
        ),
    },
    "protein_sec": {
        "state_fields": ("pumps_primed",),
        "model": _PROTEIN_SEC_OPS,
        # Derived wet-side valve pointers turn +60 deg around Z and the cyan primed LED lights when
        # pumps_primed is True; bindReader keeps SampleAccess, CassetteTray, SampleCarrier and StateLamp.
        "parts": (
            {"node": "protein_sec__column_valve_pointer", "axis": [0, 0, 1], "radians": 1.0472, "stage": 0},
            {"node": "protein_sec__injection_valve_pointer", "axis": [0, 0, 1], "radians": 1.0472, "stage": 0},
            {"node": "protein_sec__outlet_valve_pointer", "axis": [0, 0, 1], "radians": 1.0472, "stage": 0},
        ),
        "visibility": (
            {"node": "protein_sec__system_primed_led", "default_visible": False},
        ),
        "fallback_model": _PROTEIN_SEC_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("column_equilibrated",),
                "parts": (),
                "visibility": (
                    {"node": "protein_sec__column_equilibrated_led", "default_visible": False},
                ),
            },
        ),
    },
    # ---- Stage 3B-3 (Wave 3B-3): 4 Class A DNA synthesis & QC/sequencing instruments.
    "mermade_192e": {
        "state_fields": ("head_door_open", "door_open"),
        "model": _MERMADE_SOURCE,
        # Two-stage access: lid and head_door flip up (stage 0), then inner_deck slides out (stage 1).
        "parts": (
            {"node": "mermade_192e__lid", "axis": [-1, 0, 0], "radians": 1.3614, "stage": 0},
            {"node": "mermade_192e__head_door", "axis": [-1, 0, 0], "radians": 1.8326, "stage": 0},
            {"node": "mermade_192e__inner_deck", "translation_m": [.115, 0, 0], "stage": 1},
        ),
    },
    "agilent_5400": {
        "state_fields": ("tray_open", "drawer_open", "door_open"),
        "model": _AGILENT5400_SOURCE,
        # Front access door and array hood open (stage 0), then all 5 drawers extend +175 mm along +Z (stage 1).
        "parts": (
            {"node": "agilent_5400__access_door", "axis": [0, 1, 0], "radians": 1.7453, "stage": 0},
            {"node": "agilent_5400__array_hood", "axis": [-1, 0, 0], "radians": 1.1868, "stage": 0},
            {"node": "agilent_5400__drawer_buffer", "translation_m": [0, 0, .175], "stage": 1},
            {"node": "agilent_5400__drawer_waste", "translation_m": [0, 0, .175], "stage": 1},
            {"node": "agilent_5400__drawer_marker", "translation_m": [0, 0, .175], "stage": 1},
            {"node": "agilent_5400__drawer_storage", "translation_m": [0, 0, .175], "stage": 1},
            {"node": "agilent_5400__drawer_sample", "translation_m": [0, 0, .175], "stage": 1},
        ),
    },
    "qubit_flex": {
        "state_fields": ("lid_open",),
        "model": _QUBIT_SOURCE,
        # Single rear-hinged lid (also workcell_access_node).
        "parts": (
            {"node": "qubit_flex__lid", "axis": [-1, 0, 0], "radians": 1.7802, "stage": 0},
        ),
    },
    "seqstudio": {
        "state_fields": ("door_open",),
        "model": _SEQSTUDIO_SOURCE,
        # Three-stage access: front door (0) -> sample tray (1, workcell_access_node) -> tray lid (2).
        "parts": (
            {"node": "seqstudio__door", "axis": [-1, 0, 0], "radians": 1.3757, "stage": 0},
            {"node": "seqstudio__sample_tray", "translation_m": [0, 0, .182], "stage": 1},
            {"node": "seqstudio__tray_lid", "axis": [-1, 0, 0], "radians": 1.7977, "stage": 2},
        ),
    },
    # ---- Stage 3B-4 (Wave 3B-4): 4 Class A + Batch B8 bd_facsariaiii_ops.glb.
    "cell_imager": {
        "state_fields": ("tray_open", "lid_open"),
        "model": _CELL_IMAGER_SOURCE,
        # Top LionheartCover flips up around X (-1.082 rad) and CellSampleStage extends +48 mm along +Z.
        "parts": (
            {"node": "LionheartCover", "axis": [1, 0, 0], "radians": -1.082, "stage": 0},
            {"node": "CellSampleStage", "translation_m": [0, 0, .048], "stage": 0},
        ),
    },
    "bd_facsariaiii": {
        "state_fields": ("flow_cell_clean",),
        "model": _FACSARIA_OPS,
        # Derived Z-up hinged sort_chamber_door (-1.68963 rad Z) and flow_cell_door (-1.25 rad X) driven by
        # FlowCytometer.flow_cell_clean; legacy workcell_access_node="PlateStage" stays independent.
        "parts": (
            {"node": "bd_facsariaiii__sort_chamber_door", "axis": [0, 0, 1], "radians": -1.68963, "stage": 0},
            {"node": "bd_facsariaiii__flow_cell_door", "axis": [1, 0, 0], "radians": -1.25, "stage": 0},
        ),
        "fallback_model": _FACSARIA_SOURCE,
        "fallback_parts": (
            {"node": "SampleInjectionShield", "axis": [0, 0, 1], "radians": 1.3963, "stage": 0},
            {"node": "bd_facsariaiii__loading_port", "translation_m": [0, 0, .07], "stage": 1},
        ),
        "extra_bindings": (
            {
                "state_fields": ("fluidics_ready",),
                "parts": (),
                "visibility": (
                    {"node": "bd_facsariaiii__fluidics_ready_led", "default_visible": False},
                ),
            },
            {
                "state_fields": ("cst_passed", "stream_stable"),
                "parts": (),
                "visibility": (
                    {"node": "bd_facsariaiii__stream_stable_led", "default_visible": False},
                ),
            },
        ),
    },
    "cedex_hires": {
        "state_fields": ("reagents_primed",),
        "model": _CEDEX_SOURCE,
        # ReagentDoor lifts +110 mm along +Y on CellCounter.reagents_primed; independent channel extends
        # SampleTray (workcell_access_node) +135 mm along +Z on chamber_clean / optics_checked.
        "parts": (
            {"node": "ReagentDoor", "translation_m": [0, .11, 0], "stage": 0},
        ),
        "extra_bindings": (
            {
                "state_fields": ("chamber_clean", "optics_checked"),
                "parts": (
                    {"node": "SampleTray", "translation_m": [0, 0, .135], "stage": 0},
                ),
            },
        ),
    },
    "kingfisher_flex": {
        "state_fields": ("door_open",),
        "model": _KINGFISHER_SOURCE,
        # Primary SlidingDoor (workcell_access_node) + independent head_verified turntable/magnet head channel.
        "parts": (
            {"node": "SlidingDoor", "axis": [0, 1, 0], "radians": 1.6581, "stage": 0},
        ),
        "extra_bindings": (
            {
                "state_fields": ("head_verified", "tip_comb_installed"),
                "parts": (
                    {"node": "PlateTurntable", "axis": [0, 1, 0], "radians": .7854, "stage": 0},
                    {"node": "MagnetHead", "translation_m": [0, -.052, 0], "stage": 1},
                ),
            },
        ),
    },
    "nephelostar_plus": {
        "state_fields": ("plate_carrier_open", "tray_open"),
        "model": _NEPHELOSTAR_SOURCE,
        # PlateCarrier (workcell_access_node) slides +260 mm along +Z; static TopCover is strictly untouched.
        "parts": (
            {"node": "PlateCarrier", "translation_m": [0, 0, .26], "stage": 0},
        ),
    },
    # ---- Stage 3B-5 (Wave 3B-5): 3 Class A + 2 Batch B9 derived GLB plate instruments.
    # Class C dedicated pipelines (liquid_handler via flex_panel, absorbance_reader via bindReader) stay excluded.
    "plate_incubator": {
        "state_fields": ("door_open",),
        "model": _C170I_INSPECTION,
        # Three-stage CO2 incubator door sequence matching Eppendorf manual section 5.3; C170iPlate* stay isolated.
        "parts": (
            {"node": "eppendorf_cellxpertc170i__outer_door", "axis": [0, 0, 1], "radians": -1.92, "stage": 0},
            {"node": "eppendorf_cellxpertc170i__inner_door_latch", "axis": [0, 1, 0], "radians": 1.5708, "stage": 1},
            {"node": "eppendorf_cellxpertc170i__inner_door", "axis": [0, 0, 1], "radians": -1.68, "stage": 2},
        ),
    },
    "centrifuge": {
        "state_fields": ("lid_open",),
        "model": _5910RI_SOURCE,
        # Uses base eppendorf_5910ri.glb directly (rear hinge lid_hinge) to avoid static C5910InspectionPlate.
        "parts": (
            {"node": "lid_hinge", "axis": [-1, 0, 0], "radians": 1.3614, "stage": 0},
        ),
    },
    "plate_shaker": {
        "state_fields": ("clamp_locked",),
        "invert": True,
        "model": _PLATE_SHAKER_SOURCE,
        # Drives ELMFront/ELMRear edge-locking clamp jaws; OrbitalDeck stays strictly isolated.
        # Rest pose (t=0) is clamped/locked; translation_m moves jaws outward (+2.2 mm) when unlocked (clamp_locked=False).
        "parts": (
            {"node": "ELMFront", "translation_m": [-.0022, 0, .0022], "stage": 0},
            {"node": "ELMRear", "translation_m": [.0022, 0, -.0022], "stage": 0},
        ),
    },
    "incubated_shaker": {
        "state_fields": ("hood_open",),
        "model": _IKA_KS4000_OPS,
        # Derived Z-up GLB adds isolated temp_ready_led; base ika_ks4000.glb preserves rear-hinged hood fallback.
        "parts": (
            {"node": "ika_ks4000__hood", "axis": [1, 0, 0], "radians": -1.05, "stage": 0},
        ),
        "fallback_model": _IKA_KS4000_SOURCE,
        "fallback_parts": (
            {"node": "ika_ks4000__hood", "axis": [1, 0, 0], "radians": -1.05, "stage": 0},
        ),
        "extra_bindings": (
            {
                "state_fields": ("chamber_preheated",),
                "parts": (),
                "visibility": (
                    {"node": "ika_ks4000__temp_ready_led", "default_visible": False},
                ),
            },
        ),
    },
    "plate_washer": {
        "state_fields": ("manifold_primed", "lines_primed"),
        "model": _405TS_OPS,
        # Derived Z-up GLB removes C405InspectionPlate, lifts C405InspectionShield (+120 mm +Z) with lines_primed_led,
        # and adds manifold_cleaned_led; base biotek_405ts.glb has no movable shield so fallback_parts is empty.
        "parts": (
            {"node": "C405InspectionShield", "translation_m": [0, 0, .12], "stage": 0},
        ),
        "visibility": (
            {"node": "biotek_405ts__lines_primed_led", "default_visible": False},
        ),
        "fallback_model": _405TS_SOURCE,
        "fallback_parts": (),
        "extra_bindings": (
            {
                "state_fields": ("nozzles_clear", "nozzles_verified", "manifold_cleaned"),
                "parts": (),
                "visibility": (
                    {"node": "biotek_405ts__manifold_cleaned_led", "default_visible": False},
                ),
            },
        ),
    },
}


def _c170i_view(view):
    # Eppendorf manual §5.3 specifies the door and latch sequence.
    # The angles and plate path are estimates for the model preview.
    return view | {
        "model": "models/eppendorf_cellxpertc170i_inspection.glb",
        "preview_labware_node": "C170iInspectionPlate",
        "inspection": {
            "open_label": "演示开门装板",
            "close_label": "演示取板关门",
            "fit_view": True,
            "parts": [
                {"node": "eppendorf_cellxpertc170i__outer_door", "stage": 0, "axis": [0, 0, 1], "radians": -1.92},
                {"node": "eppendorf_cellxpertc170i__inner_door_latch", "stage": 1, "axis": [0, 1, 0],
                 "radians": 1.570796327},
                {"node": "eppendorf_cellxpertc170i__inner_door", "stage": 2, "axis": [0, 0, 1], "radians": -1.68},
                {"node": "C170iPlateLift", "stage": 3, "translation_m": [0, 0, .030]},
                {"node": "C170iPlateReach", "stage": 4, "translation_m": [0, -.465, 0]},
                {"node": "C170iPlateLower", "stage": 5, "translation_m": [0, 0, -.507]},
                {"node": "C170iPlateInsert", "stage": 6, "translation_m": [0, .465, 0]},
                {"node": "C170iPlateSettle", "stage": 7, "translation_m": [0, 0, -.013]},
            ],
        },
    }


def _5910ri_view(view):
    return view | {
        "model": "models/eppendorf_5910ri_inspection.glb",
        "preview_labware_node": "C5910InspectionPlate",
        "inspection": {
            "open_label": "演示开盖装板",
            "close_label": "演示取板关盖",
            "fit_view": True,
            "parts": [
                {"node": "lid_hinge", "stage": 0, "axis": [-1, 0, 0], "radians": 1.36135681656},
                {"node": "C5910PlateLift", "stage": 1, "translation_m": [0, .371, 0]},
                {"node": "C5910PlateReach", "stage": 2, "translation_m": [0, 0, -.332]},
                {"node": "C5910PlateLower", "stage": 3, "translation_m": [0, -.131, 0]},
            ],
        },
    }


def _405ts_view(view):
    return view | {
        "model": "models/biotek_405ts_inspection.glb",
        "up_axis": "Y",
        "preview_labware_node": "C405InspectionPlate",
        "inspection": {
            "open_label": "演示提起挡片并装板",
            "close_label": "演示取板并放回挡片",
            "fit_view": True,
            "parts": [
                {"node": "C405InspectionShield", "stage": 0, "translation_m": [0, .120, 0]},
                {"node": "C405PlateLift", "stage": 1, "translation_m": [0, .111, 0]},
                {"node": "C405PlateReach", "stage": 2, "translation_m": [0, 0, -.167]},
                {"node": "C405PlateLower", "stage": 3, "translation_m": [0, -.041, 0]},
            ],
        },
    }


def _s1_view(view):
    # Azenta manual 393573 Rev. B pp. 19, 24: hand-held upward approach and three radial jaws.
    # These offsets are for the preview geometry. The manual does not specify the real travel.
    radial_offset = .003 * sqrt(3)
    return view | {
        "model": "models/azenta_intellixcap_s1_inspection.glb",
        "preview_labware_node": "S1EmptyTube",
        "inspection": {
            "open_label": "演示手持空管上送并合爪",
            "close_label": "演示张爪并退出空管",
            "parts": [
                {"node": "S1EmptyTube", "stage": 0, "translation_m": [0, .050, 0]},
                {"node": "S1Jaw0", "stage": 1, "translation_m": [-.006, 0, 0]},
                {"node": "S1Jaw1", "stage": 1, "translation_m": [.003, 0, -radial_offset]},
                {"node": "S1Jaw2", "stage": 1, "translation_m": [.003, 0, radial_offset]},
            ],
        },
    }


def _extrahera_view(view):
    # Biotage manual 414158, figures 2 and 3. The preview travel is fitted to the mesh.
    return view | {
        "model": _EXTRAHERA_CAROUSEL,
        "inspection": {
            "open_label": "对位并托起接收板",
            "close_label": "降下接收板并复位转盘",
            "parts": [
                {"node": "extrahera__collection_carousel", "axis": [0, 0, 1], "radians": pi / 2, "stage": 0},
                {"node": "extrahera__lifter_approach", "translation_m": [0, 0, .033], "stage": 1},
                {"node": "extrahera__guide_approach", "translation_m": [0, 0, .0165], "stage": 1},
                {"node": "extrahera__collection_plate", "translation_m": [0, 0, .096], "stage": 2},
                {"node": "extrahera__lifter", "translation_m": [0, 0, .096], "stage": 2},
                {"node": "extrahera__guide_sleeve", "translation_m": [0, 0, .048], "stage": 2},
            ],
            "secondary": view["inspection"],
        },
    }



def _kbf_inspection_view(view):
    # E6 manual section 23.8 specifies 110 degrees for the outer door.
    # The glass door retains the existing preview angle.
    browser_view = {key: value for key, value in view.items() if key != "preview_labware_node"}
    return browser_view | {
        "model": "models/binder_kbf115_inspection.glb",
        "inspection": view["inspection"] | {
            "parts": [
                {"node": "binder_kbf115__outer_door", "axis": [0, 0, 1], "radians": radians(110), "stage": 0},
                {"node": "binder_kbf115__glass_door", "axis": [0, 0, 1], "radians": 1.65, "stage": 1},
            ],
        },
    }


def _dsc_inspection_view(view):
    # The OEM material supports the state sequence. These offsets are fitted to the preview geometry.
    return view | {
        "model": "models/ta_dsc2500_inspection.glb",
        "inspection": {
            "open_label": "打开炉盖并演示空载进样头下放",
            "close_label": "退出进样头并关闭炉盖",
            "fit_view": True,
            "parts": [
                {"node": "ta_dsc2500__autolid_pickup", "translation_m": [0, 0, .0015], "stage": 0},
                {"node": "ta_dsc2500__autolid_lift", "translation_m": [0, 0, .014], "stage": 1},
                {"node": "ta_dsc2500__autolid_slide", "translation_m": [0, -.09, 0], "stage": 2},
                {"node": "ta_dsc2500__sampler_y", "translation_m": [0, -.09, 0], "stage": 3},
                {"node": "ta_dsc2500__sampler_z", "translation_m": [0, 0, -.027], "stage": 4},
            ],
        },
    }


def _miniflex_view(view):
    exterior = {
        "model": "models/rigaku_miniflex600_preview.glb",
        "catalog_id": view["catalog_id"], "display_name": view["display_name"], "up_axis": view["up_axis"],
    }
    return exterior | {"detail_previews": [
        {"id": "loading", "label": "原装卸预览", "view": view},
        {"id": "exterior", "label": "第六代外观", "view": exterior},
        {"id": "asc8", "label": "ASC-8 空载", "view": exterior | {"preview_node": view["preview_labware_node"]}},
    ]}


def _lyovapor_view(view):
    frontloader = {
        "model": "models/buchi_lyovapor_l250_preview.glb",
        "catalog_id": view["catalog_id"], "display_name": view["display_name"], "up_axis": view["up_axis"],
        "inspection": {
            "open_label": "打开 Frontloader 前门",
            "close_label": "关闭 Frontloader 前门",
            "fit_view": True,
            # BUCHI OM 11594477 D, p. 75: left hinge. 105 degrees is a checked preview pose.
            "parts": [{"node": "lid_joint", "axis": [0, 0, -1], "radians": radians(105)}],
        },
    }
    return frontloader | {"detail_previews": [
        {"id": "frontloader", "label": "Frontloader 前门", "view": frontloader},
        {"id": "round-chamber", "label": "原圆罩预览", "view": view},
    ]}


def _cytomat_view(view):
    standard_station = {
        "model": "models/cytomat_2c.glb",
        "display_name": "Thermo Scientific Cytomat 2 C-LIN",
        "up_axis": "Y",
        "source_url": "https://documents.thermofisher.com/TFS-Assets/CMD/Specification-Sheets/"
                      "PS-50081036-Cytomat-2-C-LIN-Dimensions-PS50081036-EN.pdf#page=1",
        "inspection": {
            "open_label": "升起交接闸门（空载示意）",
            "close_label": "降下交接闸门",
            "fit_view": True,
            # The lift is fitted to the display mesh. The handoff station stays fixed.
            "parts": [{"node": "cytomat__automatic_gate", "translation_m": [0, .070, 0]}],
        },
    }
    return view | {"detail_previews": [
        {"id": "original", "label": "原 Cytomat 外观", "view": view},
        {
            "id": "cytomat-2c",
            "label": "Cytomat 2 C-LIN 标准交接站",
            "view": standard_station,
            "display_details": {
                "specifications": {"envelope_whd_mm": [491, 1069, 430.5]},
                "behaviour_label": "沿用原 Cytomat 行为",
                "fidelity_note": (
                    "外廓采用厂商图纸的机身尺寸，调节脚和外伸交接机构单独计。"
                    "交接台固定，闸门抬升 70 mm 为展示估计，未经真机标定。"
                    "行为模型、命令与操作说明沿用原 Cytomat 目录条目。"
                ),
            },
        },
    ]}


_D1_CATALOGUE_DISPLAY = {
    "mermade_192e": {
        "status_label": "行为已实现 · CLI 已登",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 仅静态登记",
        "preview_summary": "外观与门盖滑台 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "当前仅核验静态目录规格、设备发现与公开帮助，冻结 CLI 归档中无目标调用见证；其余模式与带样执行路径不在本面板及当前空载覆盖范围内。",
        "fidelity_note": "静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载部件预览，已登记的 CLI 模式与未实跑覆盖边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
    "agilent_5400": {
        "status_label": "行为已实现 · CLI 已登",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 仅静态登记",
        "preview_summary": "外观与抽屉罩门 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "当前仅核验静态目录规格、设备发现与公开帮助，冻结 CLI 归档中无目标调用见证；其余模式与带样执行路径不在本面板及当前空载覆盖范围内。",
        "fidelity_note": "静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载部件预览，已登记的 CLI 模式与未实跑覆盖边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
    "qubit_flex": {
        "status_label": "行为已实现 · CLI 已登",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 仅静态登记",
        "preview_summary": "外观与仓盖管位 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "当前仅核验静态目录规格、设备发现与公开帮助，冻结 CLI 归档中无目标调用见证；其余模式与带样执行路径不在本面板及当前空载覆盖范围内。",
        "fidelity_note": "静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载部件预览，已登记的 CLI 模式与未实跑覆盖边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
    "seqstudio": {
        "status_label": "行为已实现 · CLI 已登",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 仅静态登记",
        "preview_summary": "外观与外门进样台 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "当前仅核验静态目录规格、设备发现与公开帮助，冻结 CLI 归档中无目标调用见证；其余模式与带样执行路径不在本面板及当前空载覆盖范围内。",
        "fidelity_note": "静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载部件预览，已登记的 CLI 模式与未实跑覆盖边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
    "liconic_stx44_dc2sa": {
        "status_label": "行为已实现 · 空载已验",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 空载已验",
        "preview_summary": "4 °C 目录配置，外观与门闸 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "已有空载与机械探针归档见证（23 条操作回执，含门闸与空载状态查询，公开温度读数已核验）；其余模式、带样作业与故障路径未实跑，本面板仅作空载预览。",
        "fidelity_note": "4 °C 为目录配置，静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载门闸预览，CLI 模式登记及既有空载与机械见证边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
    "liconic_stx44_dfsa": {
        "status_label": "行为已实现 · 空载已验",
        "catalog_status": "行为模型（静态目录标为 behavior_model；面板仅作 3D 部件预览，不执行仪器作业）",
        "coverage_badge": "CLI 已登 · 空载已验",
        "preview_summary": "-20 °C 目录配置，外观与门闸 3D 部件预览（面板仅展示静态规格与空载部件姿态）",
        "runtime_coverage": "已有空载与机械探针归档见证（23 条操作回执，含门闸与空载状态查询，公开温度读数已核验）；其余模式、带样作业与故障路径未实跑，本面板仅作空载预览。",
        "fidelity_note": "-20 °C 为目录配置，静态目录已登记为行为模型（behavior_model）并保留公开规格；本面板仅展示外观与空载门闸预览，CLI 模式登记及既有空载与机械见证边界见上方分项说明，厂商原始资料见下方链接。",
        "empty_commands_note": "静态目录未声明（CLI 登记见上）",
    },
}


@lru_cache(maxsize=None)
def _registered_cli_modes(asset_id):
    """Read-only summary of existing static CLI station registrations for asset_id."""
    from labdojo.cli.stations import OPT_IN_MODES, OPT_IN_STATIONS, STATIONS

    default_station = STATIONS.get(asset_id)
    opt_in_station = OPT_IN_STATIONS.get(asset_id)
    named_modes = tuple(
        (mode, len(station.actions))
        for (asset, mode), station in sorted(OPT_IN_MODES.items())
        if asset == asset_id
    )
    return (
        default_station is not None,
        len(default_station.actions) if default_station is not None else 0,
        opt_in_station is not None,
        len(opt_in_station.actions) if opt_in_station is not None else 0,
        named_modes,
    )


def _format_cli_modes(asset_id):
    default_reg, default_n, opt_in_reg, opt_in_n, named_modes = _registered_cli_modes(asset_id)
    parts = []
    if default_reg:
        parts.append(f"默认仅只读查询（{default_n} 动作）" if default_n == 0 else f"默认模式（{default_n} 动作）")
    registered = []
    if opt_in_reg:
        registered.append(f"显式启用模式（{opt_in_n} 动作）")
    for mode, count in named_modes:
        registered.append(f"{mode}（{count} 动作）")
    if registered:
        if len(registered) == 1:
            joined = registered[0]
        else:
            sep = "与 " if registered[-1][0].isascii() else "与"
            joined = "、".join(registered[:-1]) + sep + registered[-1]
        parts.append(f"已静态登记{joined}")
    return "；".join(parts)


def _d1_catalogue_display(asset_id):
    return _D1_CATALOGUE_DISPLAY[asset_id] | {"cli_modes": _format_cli_modes(asset_id)}


def catalogue_view(asset_id, view, parameters=None):
    """Resolve models for the instrument details and overview catalogue."""
    view = _canonical_view(view)
    if asset_id == "centrifuge" and view.get("model") == _5910RI_SOURCE:
        return _5910ri_view(view)
    if asset_id == "plate_washer" and view.get("model") == _405TS_SOURCE:
        return _405ts_view(view)
    if asset_id == "tube_decapper" and view.get("model") == _S1_SOURCE:
        return _s1_view(view)
    if asset_id == "biotage_extrahera" and view.get("model") == _EXTRAHERA_SOURCE:
        return _extrahera_view(view)
    if asset_id == "cytiva_biacoret200" and view.get("model") == _BIACORE_SOURCE:
        return view | {"model": "models/cytiva_biacoret200_open_slot.glb"}
    if asset_id == "binder_kbf" and view.get("model") == _KBF_SOURCE:
        return _kbf_inspection_view(view)
    if asset_id == "ta_dsc2500" and view.get("model") == _DSC_SOURCE:
        return _dsc_inspection_view(view)
    if asset_id == "rigaku_xrd" and view.get("model") == _MINIFLEX_SOURCE:
        return _miniflex_view(view)
    if asset_id == "buchi_lyo" and view.get("model") == _LYOVAPOR_SOURCE:
        return _lyovapor_view(view)
    if asset_id == "thermo_cytomat_incubator" and view.get("model") == _CYTOMAT_SOURCE:
        return _cytomat_view(view)
    if asset_id == "gridion_mk1" and not (view.get("model") or view.get("assembly")):
        return view | {"model": "models/oxford_nanopore_gridion_mk1.glb", "up_axis": "Y"}
    if asset_id in _D1_CATALOGUE_DISPLAY:
        return panel_view(asset_id, view, parameters) | {
            "panel_display": _d1_catalogue_display(asset_id),
        }
    return panel_view(asset_id, view, parameters)


def official_ops_door_binding(asset_id, model=None):
    """Return the primary JSON-serializable official_ops door/lid binding for asset_id, or None."""
    bindings = official_ops_door_bindings(asset_id, model=model)
    return bindings[0] if bindings else None


def official_ops_door_bindings(asset_id, model=None):
    """Return all JSON-serializable official_ops door/lid/gate bindings for asset_id and model."""
    spec = OFFICIAL_OPS_DOOR_BINDINGS.get(asset_id)
    if spec is None:
        return []
    use_fallback = (
        model is not None
        and "fallback_parts" in spec
        and isinstance(model, str)
        and panel_path(model) == spec.get("fallback_model")
    )
    parts = spec["fallback_parts"] if use_fallback else spec["parts"]
    primary = {
        "state_fields": list(spec["state_fields"]),
        "parts": deepcopy(list(parts)),
    }
    if spec.get("non_empty_array_fields"):
        primary["non_empty_array_fields"] = list(spec["non_empty_array_fields"])
    if not use_fallback and spec.get("visibility"):
        primary["visibility"] = deepcopy(list(spec["visibility"]))
    if spec.get("invert"):
        primary["invert"] = True
    if spec.get("suppress_legacy"):
        primary["suppress_legacy"] = True
    bindings = [primary] if (primary["parts"] or primary.get("visibility")) else []
    if not use_fallback:
        for extra in spec.get("extra_bindings", ()):
            entry = {
                "state_fields": list(extra.get("state_fields", ())),
                "parts": deepcopy(list(extra.get("parts", ()))),
            }
            if extra.get("non_empty_array_fields"):
                entry["non_empty_array_fields"] = list(extra["non_empty_array_fields"])
            if extra.get("visibility"):
                entry["visibility"] = deepcopy(list(extra["visibility"]))
            if extra.get("invert"):
                entry["invert"] = True
            if extra.get("suppress_legacy"):
                entry["suppress_legacy"] = True
            if entry["parts"] or entry.get("visibility"):
                bindings.append(entry)
    return bindings


def official_ops_view(asset_id, view, parameters=None):
    """Resolve an opt-in official_ops workcell view with state-driven door/lid bindings."""
    resolved = panel_view(asset_id, view, parameters)
    if asset_id not in OFFICIAL_OPS_DOOR_BINDINGS:
        return resolved
    if asset_id == "ta_dsc2500" and resolved.get("model") == _DSC_SOURCE:
        resolved = _dsc_inspection_view(resolved)
    elif asset_id == "binder_kbf" and resolved.get("model") == _KBF_SOURCE:
        resolved = _kbf_inspection_view(resolved)
    elif asset_id == "buchi_lyo" and resolved.get("model") == _LYOVAPOR_SOURCE:
        resolved = {
            "model": _LYOVAPOR_PREVIEW,
            "catalog_id": resolved["catalog_id"],
            "display_name": resolved["display_name"],
            "up_axis": resolved["up_axis"],
            "inspection": {
                "open_label": "打开 Frontloader 前门",
                "close_label": "关闭 Frontloader 前门",
                "fit_view": True,
                "parts": [{"node": "lid_joint", "axis": [0, 0, -1], "radians": radians(105)}],
            },
        }
    elif asset_id == "antonpaar_monowave400" and resolved.get("model") == _MONOWAVE_SOURCE:
        resolved = resolved | {
            "model": _MONOWAVE_HINGED,
            "workcell_access_node": "antonpaar_monowave400__lid_hinge",
            "inspection": {
                "open_label": "翻开反应腔盖",
                "close_label": "合上反应腔盖",
                "parts": [{"node": "antonpaar_monowave400__lid_hinge", "axis": [1, 0, 0], "radians": 1.4835}],
            },
        }
    elif asset_id == "shimadzu_icpms2030" and resolved.get("model") == _ICPMS_SOURCE:
        resolved = resolved | {"model": _ICPMS_PLASMA}
    elif asset_id == "shimadzu_tocl" and resolved.get("model") == _TOCL_SOURCE:
        resolved = resolved | {"model": _TOCL_DOORS}
    elif asset_id == "mt_mp70" and resolved.get("model") == _MP70_SOURCE:
        resolved = resolved | {"model": _MP70_LID}
    elif asset_id == "radleys_mya4" and resolved.get("model") == _MYA4_SOURCE:
        resolved = resolved | {"model": _MYA4_OPS}
    elif asset_id == "thermo_orbitrapexploris" and resolved.get("model") == _ORBITRAP_SOURCE:
        resolved = resolved | {"model": _ORBITRAP_STATUS}
    elif asset_id == "agilent_hs8697" and resolved.get("model") == _HS8697_SOURCE:
        resolved = resolved | {"model": _HS8697_HOOD}
    elif asset_id == "metrohm_899" and resolved.get("model") == _KF899_SOURCE:
        resolved = resolved | {"model": _KF899_SHIELD}
    elif asset_id == "biotage_selekt" and resolved.get("model") == _SELEKT_SOURCE:
        resolved = resolved | {"model": _SELEKT_VALVE}
    elif asset_id == "agilent_1290infinity" and resolved.get("model") == _LC1290_SOURCE:
        resolved = resolved | {"model": _LC1290_VALVE}
    elif asset_id == "syrris_asiadiscovery" and resolved.get("model") == _SYRRIS_SOURCE:
        resolved = resolved | {"model": _SYRRIS_PLUNGERS}
    elif asset_id == "tube_decapper" and resolved.get("model") == _S1_SOURCE:
        resolved = resolved | {"model": _S1_OPS}
    elif asset_id == "plate_sealer" and resolved.get("model") == _A4S_SOURCE:
        resolved = resolved | {"model": _A4S_OPS}
    elif asset_id == "reagent_dispenser" and resolved.get("model") == _REAGENT_DISP_SOURCE:
        resolved = resolved | {"model": _REAGENT_DISP_OPS}
    elif asset_id == "qpcr_cycler" and resolved.get("model") == _CFX_SOURCE:
        resolved = resolved | {"model": _CFX_OPS}
    elif asset_id == "cytiva_oligosynt" and resolved.get("model") == _OLIGOSYNT_SOURCE:
        resolved = resolved | {"model": _OLIGOSYNT_OPS}
    elif asset_id == "gridion_mk1" and (
            resolved.get("model") == _GRIDION_SOURCE
            or not (resolved.get("model") or resolved.get("assembly"))):
        # catalog_only preview has no recorded model; the opt-in official_ops view promotes the derived GLB
        # while the default panel_view() stays model-less and catalogue_view() keeps the static source GLB.
        resolved = resolved | {"model": _GRIDION_OPS, "up_axis": "Y"}
    elif asset_id == "cytiva_biacoret200" and resolved.get("model") == _BIACORE_SOURCE:
        resolved = resolved | {"model": _BIACORE_OPEN_SLOT}
    elif asset_id == "protein_sec" and resolved.get("model") == _PROTEIN_SEC_SOURCE:
        resolved = resolved | {"model": _PROTEIN_SEC_OPS}
    elif asset_id == "bd_facsariaiii" and resolved.get("model") == _FACSARIA_SOURCE:
        resolved = resolved | {"model": _FACSARIA_OPS}
    elif asset_id == "incubated_shaker" and resolved.get("model") == _IKA_KS4000_SOURCE:
        resolved = resolved | {"model": _IKA_KS4000_OPS}
    elif asset_id == "plate_washer" and resolved.get("model") == _405TS_SOURCE:
        resolved = resolved | {"model": _405TS_OPS, "up_axis": "Z"}
    bindings = official_ops_door_bindings(asset_id, resolved.get("model"))
    if not bindings:
        return resolved
    return resolved | {"workcell_state_bindings": bindings}


def panel_view(asset_id, view, parameters=None, *, cli_mode=None):
    """Resolve browser model bindings without changing the recorded device catalogue."""
    view = _canonical_view(view)
    if cli_mode == "official_ops":
        return official_ops_view(asset_id, view, parameters)
    if asset_id == "plate_incubator" and view.get("model") == _C170I_SOURCE:
        return _c170i_view(view)
    if (asset_id == "sciex_pa800" and view.get("model") == _PA800_SOURCE
            and view.get("preview_labware_node") == "sciex_pa800__sample_tray_inlet"):
        # CHEM-093 uses this mesh for the entire empty rack, which belongs to the instrument.
        browser_view = dict(view)
        del browser_view["preview_labware_node"]
        return browser_view
    if (asset_id == "binder_kbf" and view.get("model") == _KBF_SOURCE
            and view.get("preview_labware_node") == "binder_kbf115__shelves"):
        # CHEM-198 uses this mesh for the chamber's two built-in shelves, which belong to the instrument.
        browser_view = dict(view)
        del browser_view["preview_labware_node"]
        return browser_view
    if asset_id not in FLEX_CHANNELS:
        return view
    channels = (parameters or {}).get("channels", FLEX_CHANNELS[asset_id])
    pipette = {
        "channels": channels,
        "model": _FLEX_PIPETTES[asset_id],
        "mount": "dual" if channels == 96 else "single",
    }
    model = _FLEX_MODELS.get(asset_id)
    if model is None:
        return view | {"pipette": pipette}
    return view | {"model": model, "source_url": _FLEX_REFERENCE, "pipette": pipette}


# ---------------------------------------------------------------------------
# Phase 2 (§4.1): Pure public world-slot to panel-port stage projection.
# Intentionally independent of LabWorld; consumes explicit public slot
# occupancy and port mapping inputs with zero access to sample contents,
# ground truth, or hidden metadata.
# ---------------------------------------------------------------------------

PANEL_STAGE_SCHEMA_VERSION = 1
_ALLOWED_PUBLIC_SNAPSHOT_KEYS = frozenset({"slots", "carriers"})
_ALLOWED_PUBLIC_CARRIER_KEYS = frozenset({"id", "carrier_id", "format", "category", "label", "sealed", "location"})
_FORBIDDEN_STAGE_LEAK_KEYS = frozenset({
    "wells",
    "components",
    "plate",
    "truth",
    "hidden_meta",
    "public_meta",
    "theta",
    "faults",
    "sample_id",
    "samples",
    "true_volume_ul",
    "true_concentration_mg_l",
    "actual_stock_ul",
    "actual_stock_volumes",
    "temperature_offset_c",
    "delivered_ul",
    "waste_ul",
    "waste_components",
    "hidden_state",
    "fault_on_read",
})
_UNMAPPED_POLICIES = frozenset({"error", "report"})


class PanelSlotMappingError(ValueError):
    """Structured error raised on invalid or conflicting slot-to-port panel mappings."""

    def __init__(self, error_id: str, message: str, *, details: Mapping | None = None) -> None:
        super().__init__(f"{error_id}: {message}")
        self.error_id = error_id
        self.message = message
        self.details = deepcopy(dict(details)) if details is not None else {}


def _require_nonempty_str(value: object, *, name: str, error_id: str = "InvalidPortSpec") -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise PanelSlotMappingError(
            error_id,
            f"{name} must be a non-empty string without surrounding whitespace",
            details={"field": name},
        )
    return value


def _normalize_slot_key(slot: object) -> tuple[str, str]:
    if not isinstance(slot, tuple) or len(slot) != 2:
        raise PanelSlotMappingError(
            "InvalidSlotKey",
            "slot key must be a 2-tuple of (device_id, slot_id)",
            details={"slot": repr(slot)},
        )
    return (
        _require_nonempty_str(slot[0], name="device_id", error_id="InvalidSlotKey"),
        _require_nonempty_str(slot[1], name="slot_id", error_id="InvalidSlotKey"),
    )


@dataclass(frozen=True)
class PanelPortSpec:
    """Explicit public binding from one world slot to one stable panel port."""

    port_id: str
    device: str | None = None
    slot_kind: str = "deck"
    native_mesh: bool = False
    device_mesh_node: str | None = None
    device_mesh_field: str | None = None
    accepts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_nonempty_str(self.port_id, name="port_id")
        _require_nonempty_str(self.slot_kind, name="slot_kind")
        if self.device is not None:
            _require_nonempty_str(self.device, name="device")
        if not isinstance(self.native_mesh, bool):
            raise PanelSlotMappingError("InvalidPortSpec", "native_mesh must be a bool")
        if self.device_mesh_node is not None:
            _require_nonempty_str(self.device_mesh_node, name="device_mesh_node")
        if self.device_mesh_field is not None:
            _require_nonempty_str(self.device_mesh_field, name="device_mesh_field")
        if self.native_mesh:
            if self.device is None:
                raise PanelSlotMappingError(
                    "InvalidPortSpec",
                    f"native_mesh port {self.port_id!r} requires a device owner",
                    details={"port_id": self.port_id},
                )
            if self.device_mesh_node is None:
                raise PanelSlotMappingError(
                    "InvalidPortSpec",
                    f"native_mesh port {self.port_id!r} requires device_mesh_node",
                    details={"port_id": self.port_id},
                )
        elif self.device_mesh_node is not None or self.device_mesh_field is not None:
            raise PanelSlotMappingError(
                "InvalidPortSpec",
                f"non-native port {self.port_id!r} must not declare device_mesh_node or device_mesh_field",
                details={"port_id": self.port_id},
            )
        normalized_accepts = tuple(
            sorted({_require_nonempty_str(fmt, name="accepts entry") for fmt in self.accepts})
        )
        object.__setattr__(self, "accepts", normalized_accepts)


def _coerce_port_spec(spec: object) -> PanelPortSpec:
    if isinstance(spec, PanelPortSpec):
        return spec
    if isinstance(spec, str):
        return PanelPortSpec(port_id=spec)
    if isinstance(spec, Mapping):
        allowed = {"port_id", "device", "slot_kind", "native_mesh", "native", "device_mesh_node", "device_mesh_field", "accepts"}
        unknown = sorted(set(spec.keys()) - allowed)
        if unknown:
            raise PanelSlotMappingError(
                "InvalidPortSpec",
                f"unsupported port spec key(s): {unknown}",
                details={"unknown_keys": unknown},
            )
        if "native_mesh" in spec and "native" in spec and bool(spec["native_mesh"]) != bool(spec["native"]):
            raise PanelSlotMappingError("InvalidPortSpec", "conflicting native_mesh and native flags")
        native_flag = spec["native_mesh"] if "native_mesh" in spec else spec.get("native", False)
        raw_accepts = spec.get("accepts", ())
        if isinstance(raw_accepts, str) or not isinstance(raw_accepts, Iterable):
            raise PanelSlotMappingError("InvalidPortSpec", "accepts must be an iterable of format strings")
        return PanelPortSpec(
            port_id=spec.get("port_id"),
            device=spec.get("device"),
            slot_kind=spec.get("slot_kind", "deck"),
            native_mesh=native_flag,
            device_mesh_node=spec.get("device_mesh_node"),
            device_mesh_field=spec.get("device_mesh_field"),
            accepts=tuple(raw_accepts),
        )
    raise PanelSlotMappingError(
        "InvalidPortSpec",
        f"port spec must be PanelPortSpec, Mapping, or str, got {type(spec).__name__}",
    )


def _normalize_device_internal_meshes(
    device_internal_meshes: Mapping[str, Iterable[str]] | None,
) -> dict[str, tuple[str, ...]]:
    if device_internal_meshes is None:
        return {}
    if not isinstance(device_internal_meshes, Mapping):
        raise PanelSlotMappingError("InvalidPortSpec", "device_internal_meshes must be a mapping")
    normalized: dict[str, tuple[str, ...]] = {}
    for raw_device in sorted(device_internal_meshes.keys()):
        device = _require_nonempty_str(raw_device, name="device")
        raw_nodes = device_internal_meshes[raw_device]
        if isinstance(raw_nodes, str) or not isinstance(raw_nodes, Iterable):
            raise PanelSlotMappingError("InvalidPortSpec", f"internal meshes for {device!r} must be an iterable of node names")
        seen: list[str] = []
        seen_set: set[str] = set()
        for raw_node in raw_nodes:
            node = _require_nonempty_str(raw_node, name="internal mesh node")
            if node in seen_set:
                raise PanelSlotMappingError(
                    "DuplicateInternalMesh",
                    f"device {device!r} declares internal mesh {node!r} more than once",
                    details={"device": device, "node": node},
                )
            seen_set.add(node)
            seen.append(node)
        normalized[device] = tuple(sorted(seen))
    return normalized


def _normalize_carrier_models(
    carrier_models: Mapping[str, Mapping] | None,
    *,
    internal_meshes: Mapping[str, tuple[str, ...]],
) -> dict[str, dict[str, str]]:
    if carrier_models is None:
        return {}
    if not isinstance(carrier_models, Mapping):
        raise PanelSlotMappingError("InvalidPortSpec", "carrier_models must be a mapping")
    normalized: dict[str, dict[str, str]] = {}
    for raw_fmt in sorted(carrier_models.keys()):
        fmt = _require_nonempty_str(raw_fmt, name="carrier format")
        spec = carrier_models[raw_fmt]
        if not isinstance(spec, Mapping):
            raise PanelSlotMappingError("InvalidPortSpec", f"carrier model for {fmt!r} must be a mapping")
        device = _require_nonempty_str(spec.get("device"), name="carrier_models.device")
        node = _require_nonempty_str(spec.get("node"), name="carrier_models.node")
        if node in internal_meshes.get(device, ()):
            raise PanelSlotMappingError(
                "DuplicateInternalMesh",
                f"carrier format {fmt!r} cannot reuse internal device mesh {device}.{node}",
                details={"format": fmt, "device": device, "node": node},
            )
        normalized[fmt] = {"device": device, "node": node}
    return normalized


def normalize_slot_port_map(
    slot_port_map: Mapping[tuple[str, str], PanelPortSpec | Mapping | str],
    *,
    device_internal_meshes: Mapping[str, Iterable[str]] | None = None,
) -> dict[tuple[str, str], PanelPortSpec]:
    """Validate and canonicalize an explicit (device_id, slot_id) -> PanelPortSpec mapping."""
    if not isinstance(slot_port_map, Mapping):
        raise PanelSlotMappingError("InvalidPortSpec", "slot_port_map must be a mapping")
    internal_meshes = _normalize_device_internal_meshes(device_internal_meshes)
    normalized: dict[tuple[str, str], PanelPortSpec] = {}
    seen_ports: dict[str, tuple[str, str]] = {}
    seen_native_nodes: dict[tuple[str, str], str] = {}
    seen_native_fields: dict[tuple[str, str], str] = {}

    for raw_slot in sorted(slot_port_map.keys(), key=lambda item: _normalize_slot_key(item)):
        slot = _normalize_slot_key(raw_slot)
        spec = _coerce_port_spec(slot_port_map[raw_slot])
        if spec.port_id in seen_ports:
            raise PanelSlotMappingError(
                "DuplicatePortId",
                f"port_id {spec.port_id!r} is bound to both {seen_ports[spec.port_id]} and {slot}",
                details={"port_id": spec.port_id, "slots": [list(seen_ports[spec.port_id]), list(slot)]},
            )
        seen_ports[spec.port_id] = slot
        if spec.native_mesh:
            assert spec.device is not None and spec.device_mesh_node is not None
            if spec.device_mesh_node in internal_meshes.get(spec.device, ()):
                raise PanelSlotMappingError(
                    "DuplicateInternalMesh",
                    f"native port {spec.port_id!r} collides with permanent internal mesh {spec.device}.{spec.device_mesh_node}",
                    details={"port_id": spec.port_id, "device": spec.device, "node": spec.device_mesh_node},
                )
            node_key = (spec.device, spec.device_mesh_node)
            if node_key in seen_native_nodes:
                raise PanelSlotMappingError(
                    "DuplicateInternalMesh",
                    f"device mesh {spec.device}.{spec.device_mesh_node} is bound to both "
                    f"{seen_native_nodes[node_key]!r} and {spec.port_id!r}",
                    details={"device": spec.device, "node": spec.device_mesh_node},
                )
            seen_native_nodes[node_key] = spec.port_id
            if spec.device_mesh_field is not None:
                field_key = (spec.device, spec.device_mesh_field)
                if field_key in seen_native_fields:
                    raise PanelSlotMappingError(
                        "DuplicateInternalMesh",
                        f"device mesh state field {spec.device}.{spec.device_mesh_field} is bound to both "
                        f"{seen_native_fields[field_key]!r} and {spec.port_id!r}",
                        details={"device": spec.device, "field": spec.device_mesh_field},
                    )
                seen_native_fields[field_key] = spec.port_id
        normalized[slot] = spec
    return normalized


def _extract_public_carrier_visual_fields(
    carriers_map: Mapping | None,
    carrier_id: str,
    *,
    reject_non_public_keys: bool,
) -> tuple[str, str, bool]:
    """Read strictly whitelisted visual carrier fields without touching sample contents or hidden metadata."""
    if carriers_map is None or carrier_id not in carriers_map:
        return "unknown", "", False
    raw = carriers_map[carrier_id]
    if not isinstance(raw, Mapping):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"carrier metadata for {carrier_id!r} must be a mapping",
            details={"carrier_id": carrier_id},
        )
    if reject_non_public_keys:
        extra = sorted(set(raw.keys()) - _ALLOWED_PUBLIC_CARRIER_KEYS)
        if extra:
            raise PanelSlotMappingError(
                "ForbiddenSnapshotKey",
                f"carrier {carrier_id!r} contains non-public key(s): {extra}",
                details={"carrier_id": carrier_id, "keys": extra},
            )
    fmt = raw["format"] if "format" in raw else "unknown"
    if not isinstance(fmt, str) or not fmt or fmt != fmt.strip():
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"carrier {carrier_id!r} format must be a non-empty string",
            details={"carrier_id": carrier_id},
        )
    label = raw["label"] if "label" in raw else ""
    if not isinstance(label, str):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"carrier {carrier_id!r} label must be a string",
            details={"carrier_id": carrier_id},
        )
    sealed = raw["sealed"] if "sealed" in raw else False
    if not isinstance(sealed, bool):
        raise PanelSlotMappingError(
            "InvalidSnapshot",
            f"carrier {carrier_id!r} sealed must be a bool",
            details={"carrier_id": carrier_id},
        )
    return fmt, label, sealed


def project_world_slots_to_panel_stage(
    public_snapshot: Mapping,
    slot_port_map: Mapping[tuple[str, str], PanelPortSpec | Mapping | str],
    *,
    carrier_models: Mapping[str, Mapping] | None = None,
    device_internal_meshes: Mapping[str, Iterable[str]] | None = None,
    unmapped_policy: str = "error",
    require_carrier_model: bool = False,
    reject_non_public_keys: bool = False,
) -> dict:
    """Project an explicit public slot snapshot to deterministic panel port & carrier stage fields.

    Invariants enforced:
    1. Stable 1-to-1 ``port_id`` per configured slot.
    2. Empty slots produce zero entries in ``carriers``, ``carrier_locations``,
       ``stage_carrier_locations``, and ``carrier_formats``.
    3. Unconfigured slot mappings fail fast (``unmapped_policy='error'``) or are reported
       explicitly in ``unmapped_slots`` without guessing a port (``unmapped_policy='report'``).
    4. Every device internal mesh is expressed strictly once by its owning device; carriers on
       ``native_mesh=True`` ports appear in ``device_native_meshes`` and are excluded from
       ``stage_carrier_locations`` so scene meshes never duplicate device meshes.
    5. Only whitelisted public slot/carrier-form keys are read; sample contents, ground truth,
       and hidden metadata are never accessed and cannot affect the output bytes.
    """
    if unmapped_policy not in _UNMAPPED_POLICIES:
        raise ValueError(f"unmapped_policy must be one of {sorted(_UNMAPPED_POLICIES)}, got {unmapped_policy!r}")
    if not isinstance(public_snapshot, Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "public_snapshot must be a mapping")
    if reject_non_public_keys:
        extra_top = sorted(set(public_snapshot.keys()) - _ALLOWED_PUBLIC_SNAPSHOT_KEYS)
        if extra_top:
            raise PanelSlotMappingError(
                "ForbiddenSnapshotKey",
                f"public_snapshot contains non-public key(s): {extra_top}",
                details={"keys": extra_top},
            )
    if "slots" not in public_snapshot or not isinstance(public_snapshot["slots"], Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "public_snapshot must contain a 'slots' mapping")

    raw_slots = public_snapshot["slots"]
    carriers_map = public_snapshot["carriers"] if "carriers" in public_snapshot else None
    if carriers_map is not None and not isinstance(carriers_map, Mapping):
        raise PanelSlotMappingError("InvalidSnapshot", "public_snapshot['carriers'] must be a mapping or None")

    internal_meshes = _normalize_device_internal_meshes(device_internal_meshes)
    normalized_map = normalize_slot_port_map(slot_port_map, device_internal_meshes=internal_meshes)
    normalized_models = _normalize_carrier_models(carrier_models, internal_meshes=internal_meshes)

    occupants_by_slot: dict[tuple[str, str], str | None] = {}
    seen_carriers: dict[str, tuple[str, str]] = {}
    unmapped_records: list[dict] = []

    for raw_slot in sorted(raw_slots.keys(), key=lambda item: _normalize_slot_key(item)):
        slot = _normalize_slot_key(raw_slot)
        occupant = raw_slots[raw_slot]
        if occupant is not None:
            occupant = _require_nonempty_str(occupant, name="carrier_id", error_id="InvalidSnapshot")
            if occupant in seen_carriers:
                raise PanelSlotMappingError(
                    "DuplicateCarrier",
                    f"carrier {occupant!r} occupies both {seen_carriers[occupant]} and {slot}",
                    details={"carrier_id": occupant, "slots": [list(seen_carriers[occupant]), list(slot)]},
                )
            seen_carriers[occupant] = slot
        if slot not in normalized_map:
            unmapped_records.append({
                "slot": [slot[0], slot[1]],
                "carrier_id": occupant,
                "reason": "unmapped_slot",
            })
            continue
        occupants_by_slot[slot] = occupant

    if unmapped_records and unmapped_policy == "error":
        missing = [tuple(item["slot"]) for item in unmapped_records]
        raise PanelSlotMappingError(
            "UnmappedSlot",
            f"unconfigured panel port mapping for slot(s): {missing}",
            details={"unmapped_slots": unmapped_records},
        )

    ports_out: dict[str, dict] = {}
    carrier_locations: dict[str, str] = {}
    stage_carrier_locations: dict[str, str] = {}
    carrier_formats: dict[str, str] = {}
    carriers_out: dict[str, dict] = {}
    native_meshes_tmp: dict[str, dict[str, dict]] = {}
    mesh_state_tmp: dict[str, dict[str, str | None]] = {}

    ordered_bindings = sorted(normalized_map.items(), key=lambda item: item[1].port_id)
    for slot, spec in ordered_bindings:
        cid = occupants_by_slot.get(slot)
        port_entry = {
            "port_id": spec.port_id,
            "slot": [slot[0], slot[1]],
            "device": spec.device,
            "slot_kind": spec.slot_kind,
            "native": spec.native_mesh,
            "occupied": cid is not None,
            "carrier_id": cid,
        }
        if spec.native_mesh:
            port_entry["device_mesh_node"] = spec.device_mesh_node
            assert spec.device is not None and spec.device_mesh_node is not None
            native_meshes_tmp.setdefault(spec.device, {})[spec.device_mesh_node] = {
                "port_id": spec.port_id,
                "slot": [slot[0], slot[1]],
                "visible": cid is not None,
                "carrier_id": cid,
            }
            if spec.device_mesh_field is not None:
                mesh_state_tmp.setdefault(spec.device, {})[spec.device_mesh_field] = cid
        ports_out[spec.port_id] = port_entry

        if cid is None:
            continue

        fmt, label, sealed = _extract_public_carrier_visual_fields(
            carriers_map,
            cid,
            reject_non_public_keys=reject_non_public_keys,
        )
        if spec.accepts and fmt != "unknown" and fmt not in spec.accepts:
            raise PanelSlotMappingError(
                "IncompatibleCarrierFormat",
                f"carrier {cid!r} format {fmt!r} is not accepted by port {spec.port_id!r} ({list(spec.accepts)})",
                details={"carrier_id": cid, "format": fmt, "port_id": spec.port_id, "accepts": list(spec.accepts)},
            )

        carrier_locations[cid] = spec.port_id
        carrier_formats[cid] = fmt
        if spec.native_mesh:
            mesh_owner = "device"
            visual = {
                "kind": "device_native",
                "device": spec.device,
                "node": spec.device_mesh_node,
            }
        else:
            mesh_owner = "stage"
            stage_carrier_locations[cid] = spec.port_id
            model_ref = normalized_models.get(fmt)
            if model_ref is not None:
                visual = {"kind": "glb_node", "device": model_ref["device"], "node": model_ref["node"]}
            elif require_carrier_model:
                raise PanelSlotMappingError(
                    "UnmappedCarrierFormat",
                    f"no carrier model configured for carrier {cid!r} format {fmt!r}",
                    details={"carrier_id": cid, "format": fmt, "port_id": spec.port_id},
                )
            else:
                visual = {"kind": "placeholder", "format": fmt, "reason": "unmapped_carrier_format"}

        carriers_out[cid] = {
            "carrier_id": cid,
            "port_id": spec.port_id,
            "slot": [slot[0], slot[1]],
            "format": fmt,
            "label": label,
            "sealed": sealed,
            "mesh_owner": mesh_owner,
            "device_mesh_node": spec.device_mesh_node if spec.native_mesh else None,
            "visual": visual,
        }

    device_native_meshes = {
        device: {node: native_meshes_tmp[device][node] for node in sorted(native_meshes_tmp[device])}
        for device in sorted(native_meshes_tmp)
    }
    device_mesh_state = {
        device: {field: mesh_state_tmp[device][field] for field in sorted(mesh_state_tmp[device])}
        for device in sorted(mesh_state_tmp)
    }
    stage = {
        "schema_version": PANEL_STAGE_SCHEMA_VERSION,
        "ports": ports_out,
        "carrier_locations": {cid: carrier_locations[cid] for cid in sorted(carrier_locations)},
        "stage_carrier_locations": {cid: stage_carrier_locations[cid] for cid in sorted(stage_carrier_locations)},
        "carrier_formats": {cid: carrier_formats[cid] for cid in sorted(carrier_formats)},
        "carriers": {cid: carriers_out[cid] for cid in sorted(carriers_out)},
        "device_native_meshes": device_native_meshes,
        "device_mesh_state": device_mesh_state,
        "device_internal_meshes": {device: list(nodes) for device, nodes in sorted(internal_meshes.items())},
        "unmapped_slots": unmapped_records,
    }
    return stage


def canonical_panel_stage_bytes(stage: Mapping) -> bytes:
    """Serialize a projected panel stage dict to canonical UTF-8 JSON bytes."""
    return json.dumps(stage, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def verify_panel_stage_invariants(stage: Mapping) -> None:
    """Assert single-mesh ownership, empty-slot cleanliness, and zero hidden-key leakage on a stage dict."""
    def _scan_keys(obj: object, path: str) -> None:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                if key in _FORBIDDEN_STAGE_LEAK_KEYS:
                    raise AssertionError(f"forbidden key {key!r} leaked into panel stage at {path}")
                _scan_keys(value, f"{path}.{key}")
        elif isinstance(obj, list):
            for idx, item in enumerate(obj):
                _scan_keys(item, f"{path}[{idx}]")

    _scan_keys(stage, "stage")

    ports = stage["ports"]
    carrier_locations = stage["carrier_locations"]
    stage_carrier_locations = stage["stage_carrier_locations"]
    carriers = stage["carriers"]
    device_native_meshes = stage["device_native_meshes"]
    device_internal_meshes = stage["device_internal_meshes"]

    assert set(carrier_locations) == set(carriers) == set(stage["carrier_formats"])

    for port_id, port in ports.items():
        assert port["port_id"] == port_id
        if not port["occupied"]:
            assert port["carrier_id"] is None
            assert port_id not in carrier_locations.values()
            assert port_id not in stage_carrier_locations.values()
        else:
            cid = port["carrier_id"]
            assert cid in carriers and carrier_locations[cid] == port_id

    active_native_carriers: set[str] = set()
    for device, nodes in device_native_meshes.items():
        permanent = set(device_internal_meshes.get(device, ()))
        for node, entry in nodes.items():
            assert node not in permanent, f"native carrier mesh overlaps permanent device mesh {device}.{node}"
            if entry["visible"]:
                cid = entry["carrier_id"]
                assert cid is not None and cid not in active_native_carriers
                active_native_carriers.add(cid)
            else:
                assert entry["carrier_id"] is None

    for device, nodes in device_internal_meshes.items():
        assert len(nodes) == len(set(nodes)), f"duplicate internal mesh listed for {device}"

    stage_carriers = set(stage_carrier_locations)
    assert stage_carriers.isdisjoint(active_native_carriers), (
        f"duplicate mesh expression for carrier(s): {sorted(stage_carriers & active_native_carriers)}"
    )
    assert stage_carriers | active_native_carriers == set(carrier_locations), (
        "every seated carrier must be expressed strictly once by either device or stage"
    )
    for cid, entry in carriers.items():
        if entry["mesh_owner"] == "device":
            assert cid in active_native_carriers and cid not in stage_carriers
        else:
            assert entry["mesh_owner"] == "stage" and cid in stage_carriers and cid not in active_native_carriers
            if entry["visual"]["kind"] == "glb_node":
                vdev, vnode = entry["visual"]["device"], entry["visual"]["node"]
                assert vnode not in set(device_internal_meshes.get(vdev, ())), (
                    f"stage carrier {cid!r} references permanent internal device mesh {vdev}.{vnode}"
                )
