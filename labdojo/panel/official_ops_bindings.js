// Declarative official_ops public-state bindings for non-bio instrument door and lid nodes.
// Kept pure (no DOM/WebGL imports) so scene.js and offline Node verification share one source of truth.

const DEG = Math.PI / 180;

export const OFFICIAL_OPS_DOOR_BINDINGS = Object.freeze({
  agilent_hplc1260: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/agilent_hplc1260.glb",
    parts: Object.freeze([
      Object.freeze({ node: "hplc1260__injector_door", axis: [0, 1, 0], radians: -1.5708, stage: 0 }),
    ]),
  }),
  rigaku_xrd: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/rigaku_miniflex600.glb",
    parts: Object.freeze([
      Object.freeze({ node: "rigaku_miniflex600__door", axis: [0, 0, 1], radians: 1.570796, stage: 0 }),
    ]),
  }),
  ta_dsc2500: Object.freeze({
    state_fields: Object.freeze(["cell_lid_open", "lid_open"]),
    model: "models/ta_dsc2500_inspection.glb",
    parts: Object.freeze([
      Object.freeze({ node: "ta_dsc2500__autolid_pickup", translation_m: [0, 0, .0015], stage: 0 }),
      Object.freeze({ node: "ta_dsc2500__autolid_lift", translation_m: [0, 0, .014], stage: 1 }),
      Object.freeze({ node: "ta_dsc2500__autolid_slide", translation_m: [0, -.09, 0], stage: 2 }),
    ]),
    fallback_model: "models/ta_dsc2500.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "ta_dsc2500__lid", translation_m: [0, .0569, .019], stage: 0 }),
    ]),
  }),
  binder_kbf: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/binder_kbf115_inspection.glb",
    parts: Object.freeze([
      Object.freeze({ node: "binder_kbf115__outer_door", axis: [0, 0, 1], radians: 110 * DEG, stage: 0 }),
      Object.freeze({ node: "binder_kbf115__glass_door", axis: [0, 0, 1], radians: 1.65, stage: 1 }),
    ]),
    fallback_model: "models/binder_kbf115.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "binder_kbf115__outer_door", axis: [0, 0, 1], radians: 1.75, stage: 0 }),
      Object.freeze({ node: "binder_kbf115__glass_door", axis: [0, 0, 1], radians: 1.65, stage: 1 }),
    ]),
  }),
  biotage_extrahera: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/biotage_extrahera.glb",
    parts: Object.freeze([
      Object.freeze({ node: "extrahera__safety_shield", axis: [1, 0, 0], radians: -80 * DEG, stage: 0 }),
    ]),
  }),
  buchi_lyo: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/buchi_lyovapor_l250_preview.glb",
    parts: Object.freeze([
      Object.freeze({ node: "lid_joint", axis: [0, 0, -1], radians: 105 * DEG, stage: 0 }),
    ]),
    fallback_model: "models/buchi_lyovapor_l250.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "lid_joint", translation_m: [0, 0, .35], stage: 0 }),
      Object.freeze({ node: "accessory_chamber", translation_m: [0, 0, .35], stage: 0 }),
    ]),
  }),
  antonpaar_monowave400: Object.freeze({
    state_fields: Object.freeze(["cover_open"]),
    model: "models/antonpaar_monowave400_hinged.glb",
    parts: Object.freeze([
      Object.freeze({ node: "antonpaar_monowave400__lid_hinge", axis: [1, 0, 0], radians: 1.4835, stage: 0 }),
    ]),
    fallback_model: "models/antonpaar_monowave400.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "antonpaar_monowave400__lid", translation_m: [0, 0, .15], stage: 0 }),
    ]),
  }),
  shimadzu_icpms2030: Object.freeze({
    state_fields: Object.freeze(["plasma_ignited"]),
    model: "models/shimadzu_icpms2030_plasma.glb",
    parts: Object.freeze([]),
    visibility: Object.freeze([
      Object.freeze({ node: "shimadzu_icpms2030__plasma_glow", default_visible: false }),
    ]),
  }),
  ta_tga5500: Object.freeze({
    state_fields: Object.freeze(["cell_lid_open", "lid_open"]),
    model: "models/ta_tga5500.glb",
    parts: Object.freeze([
      Object.freeze({ node: "ta_tga5500__furnace", translation_m: [0, 0, -.11], stage: 0 }),
    ]),
  }),
  powder_dosing_station: Object.freeze({
    state_fields: Object.freeze(["draft_shield_open"]),
    model: "models/mt_quantos_q2.glb",
    parts: Object.freeze([
      Object.freeze({ node: "quantos__front_door_lever", axis: [1, 0, 0], radians: -2.7751, stage: 0 }),
      Object.freeze({ node: "quantos__front_door_hinge", axis: [1, 0, 0], radians: 1.4226, stage: 0 }),
      Object.freeze({ node: "quantos__side_door_left_slide", translation_m: [0, .16, 0], stage: 0 }),
      Object.freeze({ node: "quantos__side_door_right_slide", translation_m: [0, .16, 0], stage: 0 }),
    ]),
  }),
  liconic_stx44_dc2sa: Object.freeze({
    state_fields: Object.freeze(["transfer_gate_open", "gate_open"]),
    model: "models/liconic_stx44_dc2sa.glb",
    parts: Object.freeze([
      Object.freeze({ node: "liconic_stx44_dc2sa__auto_gate", translation_m: [0, -.076, 0], stage: 0 }),
    ]),
  }),
  liconic_stx44_dfsa: Object.freeze({
    state_fields: Object.freeze(["transfer_gate_open", "gate_open"]),
    model: "models/liconic_stx44_dfsa.glb",
    parts: Object.freeze([
      Object.freeze({ node: "liconic_stx44_dfsa__auto_gate", translation_m: [0, -.076, 0], stage: 0 }),
    ]),
  }),
  vacuum_concentrator: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/genevac_mivac2.glb",
    parts: Object.freeze([
      Object.freeze({ node: "genevac_mivac2__lid", axis: [1, 0, 0], radians: -1.7453, stage: 0 }),
    ]),
  }),
  plate_hotel: Object.freeze({
    state_fields: Object.freeze(["front_door_open"]),
    model: "models/plate_hotel.glb",
    parts: Object.freeze([
      Object.freeze({ node: "FrontDoor_S0", axis: [0, 1, 0], radians: 1.745329252, stage: 0 }),
      Object.freeze({ node: "GlassDoor_S1", axis: [0, 1, 0], radians: 1.570796327, stage: 1 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["transfer_gate_open", "gate_open"]),
        parts: Object.freeze([
          Object.freeze({ node: "RobotGate_S10", translation_m: [0, -.11, 0], stage: 0 }),
        ]),
      }),
    ]),
  }),
  shimadzu_tocl: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/shimadzu_tocl_doors.glb",
    parts: Object.freeze([
      Object.freeze({ node: "shimadzu_tocl__front_door_hinge", axis: [0, 0, 1], radians: -1.7453, stage: 0 }),
      Object.freeze({ node: "shimadzu_tocl__top_cover_hinge", axis: [1, 0, 0], radians: 1.3963, stage: 0 }),
    ]),
    fallback_model: "models/shimadzu_tocl.glb",
    fallback_parts: Object.freeze([]),
  }),
  mt_mp70: Object.freeze({
    state_fields: Object.freeze(["lid_open", "cover_open"]),
    model: "models/mt_mp70_lid.glb",
    parts: Object.freeze([
      Object.freeze({ node: "mt_mp70__top_cover_hinge", axis: [1, 0, 0], radians: 1.3090, stage: 0 }),
    ]),
    fallback_model: "models/mt_mp70.glb",
    fallback_parts: Object.freeze([]),
  }),
  radleys_mya4: Object.freeze({
    state_fields: Object.freeze(["shield_open"]),
    model: "models/radleys_mya4_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "radleys_mya4__safety_shield_hinge", axis: [1, 0, 0], radians: -1.3963, stage: 0 }),
    ]),
    fallback_model: "models/radleys_mya4.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["inert_purged"]),
        non_empty_array_fields: Object.freeze(["purged_zones"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "radleys_mya4__inert_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  thermo_orbitrapexploris: Object.freeze({
    state_fields: Object.freeze(["standby", "source_standby"]),
    model: "models/thermo_orbitrapexploris_status.glb",
    parts: Object.freeze([]),
    visibility: Object.freeze([
      Object.freeze({ node: "thermo_orbitrapexploris__source_led", default_visible: false, invert: true }),
    ]),
    fallback_model: "models/thermo_orbitrapexploris_vanquish.glb",
    fallback_parts: Object.freeze([]),
  }),
  agilent_hs8697: Object.freeze({
    state_fields: Object.freeze(["oven_hood_open", "hood_open"]),
    model: "models/agilent_hs8697_hood.glb",
    parts: Object.freeze([
      Object.freeze({ node: "OvenHoodHinge", axis: [1, 0, 0], radians: 1.2217, stage: 0 }),
    ]),
    fallback_model: "models/agilent_hs8697_racks.glb",
    fallback_parts: Object.freeze([]),
  }),
  metrohm_899: Object.freeze({
    state_fields: Object.freeze(["shield_open"]),
    model: "models/metrohm_899_885_shield.glb",
    parts: Object.freeze([
      Object.freeze({ node: "KF885_SafetyShieldHinge", axis: [1, 0, 0], radians: -1.3963, stage: 0 }),
    ]),
    fallback_model: "models/metrohm_899_885.glb",
    fallback_parts: Object.freeze([]),
  }),
  biotage_selekt: Object.freeze({
    state_fields: Object.freeze(["lines_primed"]),
    model: "models/biotage_selekt_valve.glb",
    parts: Object.freeze([
      Object.freeze({ node: "biotage_selekt__selector_valve", axis: [0, 1, 0], radians: 1.5708, stage: 0 }),
    ]),
    fallback_model: "models/biotage_selekt.glb",
    fallback_parts: Object.freeze([]),
  }),
  agilent_1290infinity: Object.freeze({
    state_fields: Object.freeze(["purge_valve_open"]),
    model: "models/agilent_1290infinity_valve.glb",
    parts: Object.freeze([
      Object.freeze({ node: "agilent_1290infinity__purge_valve", axis: [0, 1, 0], radians: 1.5708, stage: 0 }),
    ]),
    fallback_model: "models/agilent_1290infinity.glb",
    fallback_parts: Object.freeze([]),
  }),
  syrris_asiadiscovery: Object.freeze({
    state_fields: Object.freeze(["pumps_primed"]),
    model: "models/syrris_asiadiscovery_plungers.glb",
    parts: Object.freeze([
      Object.freeze({ node: "syrris_asiadiscovery__plunger_0", translation_m: [0, 0, .025], stage: 0 }),
      Object.freeze({ node: "syrris_asiadiscovery__plunger_1", translation_m: [0, 0, .025], stage: 0 }),
      Object.freeze({ node: "syrris_asiadiscovery__plunger_2", translation_m: [0, 0, .025], stage: 0 }),
      Object.freeze({ node: "syrris_asiadiscovery__plunger_3", translation_m: [0, 0, .025], stage: 0 }),
    ]),
    fallback_model: "models/syrris_asiadiscovery.glb",
    fallback_parts: Object.freeze([]),
  }),
  plate_peeler: Object.freeze({
    state_fields: Object.freeze(["tape_fresh"]),
    model: "models/plate_peeler.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SupplyTapeHub", axis: [0, 0, 1], radians: 1.5708, stage: 0 }),
      Object.freeze({ node: "SealCollectionReel", axis: [0, 0, 1], radians: -1.5708, stage: 0 }),
    ]),
  }),
  rgb_imager: Object.freeze({
    state_fields: Object.freeze(["focus_locked"]),
    model: "models/rgb_imager.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SixPositionObjectiveTurret", translation_m: [0, .008, 0], stage: 0 }),
    ]),
  }),
  tube_decapper: Object.freeze({
    state_fields: Object.freeze(["torque_calibrated"]),
    model: "models/azenta_intellixcap_s1_ops.glb",
    parts: Object.freeze([]),
    visibility: Object.freeze([
      Object.freeze({ node: "intellixcap_s1__torque_cal_led", default_visible: false }),
    ]),
    fallback_model: "models/azenta_intellixcap_s1.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["caps_checked"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "intellixcap_s1__cap_sensor_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  plate_sealer: Object.freeze({
    state_fields: Object.freeze(["platen_ready"]),
    model: "models/azenta_a4s_ops.glb",
    parts: Object.freeze([]),
    visibility: Object.freeze([
      Object.freeze({ node: "ahs__platen_ready_led", default_visible: false }),
    ]),
    fallback_model: "models/azenta_a4s.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["foil_advanced", "foil_ready"]),
        parts: Object.freeze([
          Object.freeze({ node: "ahs__film_roll_axle", axis: [1, 0, 0], radians: -1.5708, stage: 0 }),
        ]),
      }),
    ]),
  }),
  reagent_dispenser: Object.freeze({
    state_fields: Object.freeze(["cassette_primed"]),
    model: "models/reagent_dispenser_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "PumpRotor", axis: [0, 0, 1], radians: 1.5708, stage: 0 }),
    ]),
    visibility: Object.freeze([
      Object.freeze({ node: "reagent_dispenser__primed_led", default_visible: false }),
    ]),
    fallback_model: "models/reagent_dispenser.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["cassette_clean"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "reagent_dispenser__clean_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  // ---- Stage 3B-1 (Wave 3B-1): 3 Class A native GLBs + 3 Batch B7 derived GLBs.
  qpcr_cycler: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/biorad_cfxopus_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "biorad_cfxopus__lid", translation_m: [0, 0.18, 0], stage: 0 }),
    ]),
    fallback_model: "models/biorad_cfxopus.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["lid_preheated"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "biorad_cfxopus__lid_preheated_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  microvolume_uv: Object.freeze({
    state_fields: Object.freeze(["arm_open"]),
    model: "models/microvolume_uv.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SampleAccess", axis: [1, 0, 0], radians: -1.0821041362364843, stage: 0 }),
    ]),
  }),
  cem_libertyblue: Object.freeze({
    state_fields: Object.freeze(["hood_open"]),
    model: "models/cem_libertyblue.glb",
    parts: Object.freeze([
      Object.freeze({ node: "cem_libertyblue__reactor_cover", translation_m: [0, 0, 0.08], stage: 0 }),
      Object.freeze({ node: "cem_libertyblue__reactor_clamp", translation_m: [0, 0, 0.04], stage: 1 }),
    ]),
  }),
  cytiva_oligosynt: Object.freeze({
    state_fields: Object.freeze(["enclosure_open"]),
    model: "models/cytiva_ktaoligosynt_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "cytiva_ktaoligosynt__enclosure_door", axis: [0, 0, 1], radians: -1.85, stage: 0 }),
    ]),
    fallback_model: "models/cytiva_ktaoligosynt.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["amidites_primed"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "cytiva_ktaoligosynt__amidites_primed_led", default_visible: false }),
        ]),
      }),
      Object.freeze({
        state_fields: Object.freeze(["lines_flushed"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "cytiva_ktaoligosynt__lines_flushed_led", default_visible: false }),
        ]),
      }),
      Object.freeze({
        state_fields: Object.freeze(["pressure_tested"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "cytiva_ktaoligosynt__pressure_ok_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  ignite: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/cytiva_nanoassemblrignite.glb",
    parts: Object.freeze([
      Object.freeze({ node: "cytiva_nanoassemblrignite__lid", axis: [1, 0, 0], radians: -1.4, stage: 0 }),
    ]),
  }),
  gridion_mk1: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/oxford_nanopore_gridion_mk1_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "Parked sliding lid", translation_m: [0, 0, -0.125], stage: 0 }),
    ]),
    fallback_model: "models/oxford_nanopore_gridion_mk1.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze([]),
        non_empty_array_fields: Object.freeze(["active_slots"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "gridion_mk1__flowcell_ready_led", default_visible: false }),
          Object.freeze({ node: "gridion_mk1__bay_led_x1", default_visible: false }),
          Object.freeze({ node: "gridion_mk1__bay_led_x2", default_visible: false }),
          Object.freeze({ node: "gridion_mk1__bay_led_x3", default_visible: false }),
          Object.freeze({ node: "gridion_mk1__bay_led_x4", default_visible: false }),
          Object.freeze({ node: "gridion_mk1__bay_led_x5", default_visible: false }),
        ]),
      }),
    ]),
  }),
  // ---- Stage 3B-2 (Wave 3B-2): 5 biophysics + 3 protein characterization instruments.
  cytiva_biacoret200: Object.freeze({
    state_fields: Object.freeze(["compartment_open"]),
    model: "models/cytiva_biacoret200_open_slot.glb",
    parts: Object.freeze([
      Object.freeze({ node: "cytiva_biacoret200__rack_tray_carriage", translation_m: [0, -0.17, 0], stage: 0 }),
      Object.freeze({ node: "cytiva_biacoret200__chip_port_cover", axis: [1, 0, 0], radians: 1.5708, stage: 0 }),
    ]),
    fallback_model: "models/cytiva_biacoret200.glb",
    fallback_parts: Object.freeze([]),
  }),
  malvern_peaqitc_automated: Object.freeze({
    state_fields: Object.freeze(["deck_cover_open"]),
    model: "models/biophysics_peaqitc_automated.glb",
    parts: Object.freeze([
      Object.freeze({ node: "LeftDoor", axis: [0, 1, 0], radians: -2.0944, stage: 0 }),
      Object.freeze({ node: "RightDoor", axis: [0, 1, 0], radians: 2.0944, stage: 0 }),
      Object.freeze({ node: "TitrationArm", translation_m: [0, 0.095, 0], stage: 1 }),
      Object.freeze({ node: "SampleTray", translation_m: [0, 0, 0.34], stage: 1 }),
    ]),
  }),
  wyatt_dynapro_pr3: Object.freeze({
    state_fields: Object.freeze(["plate_door_open"]),
    model: "models/biophysics_dynapro.glb",
    parts: Object.freeze([
      Object.freeze({ node: "TopDoor", translation_m: [0, 0, -0.135], stage: 0 }),
    ]),
  }),
  unchained_uncle: Object.freeze({
    state_fields: Object.freeze(["tray_open"]),
    model: "models/biophysics_uncle.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SampleDoor", translation_m: [0, -0.19, 0], stage: 0 }),
      Object.freeze({ node: "SampleDrawer", translation_m: [0, 0, 0.23], stage: 1 }),
      Object.freeze({ node: "InsulatingLid", translation_m: [0, 0.06, 0], stage: 2 }),
    ]),
  }),
  proteinsimple_maurice: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/biophysics_maurice.glb",
    parts: Object.freeze([
      Object.freeze({ node: "Door", axis: [0, 1, 0], radians: 2.5559, stage: 0 }),
    ]),
  }),
  protein_bli: Object.freeze({
    state_fields: Object.freeze(["tray_open"]),
    model: "models/protein_bli.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SampleAccess", axis: [1, 0, 0], radians: -1.15, stage: 0 }),
    ]),
  }),
  protein_nanodsf: Object.freeze({
    state_fields: Object.freeze(["tray_open"]),
    model: "models/protein_nanodsf.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SampleAccess", translation_m: [0, 0, 0.14], stage: 0 }),
    ]),
  }),
  protein_sec: Object.freeze({
    state_fields: Object.freeze(["pumps_primed"]),
    model: "models/protein_sec_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "protein_sec__column_valve_pointer", axis: [0, 0, 1], radians: 1.0472, stage: 0 }),
      Object.freeze({ node: "protein_sec__injection_valve_pointer", axis: [0, 0, 1], radians: 1.0472, stage: 0 }),
      Object.freeze({ node: "protein_sec__outlet_valve_pointer", axis: [0, 0, 1], radians: 1.0472, stage: 0 }),
    ]),
    visibility: Object.freeze([
      Object.freeze({ node: "protein_sec__system_primed_led", default_visible: false }),
    ]),
    fallback_model: "models/protein_sec.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["column_equilibrated"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "protein_sec__column_equilibrated_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  // ---- Stage 3B-3 (Wave 3B-3): 4 Class A DNA synthesis & QC/sequencing instruments.
  mermade_192e: Object.freeze({
    state_fields: Object.freeze(["head_door_open", "door_open"]),
    model: "models/mermade_192e.glb",
    parts: Object.freeze([
      Object.freeze({ node: "mermade_192e__lid", axis: [-1, 0, 0], radians: 1.3614, stage: 0 }),
      Object.freeze({ node: "mermade_192e__head_door", axis: [-1, 0, 0], radians: 1.8326, stage: 0 }),
      Object.freeze({ node: "mermade_192e__inner_deck", translation_m: [0.115, 0, 0], stage: 1 }),
    ]),
  }),
  agilent_5400: Object.freeze({
    state_fields: Object.freeze(["tray_open", "drawer_open", "door_open"]),
    model: "models/agilent_5400.glb",
    parts: Object.freeze([
      Object.freeze({ node: "agilent_5400__access_door", axis: [0, 1, 0], radians: 1.7453, stage: 0 }),
      Object.freeze({ node: "agilent_5400__array_hood", axis: [-1, 0, 0], radians: 1.1868, stage: 0 }),
      Object.freeze({ node: "agilent_5400__drawer_buffer", translation_m: [0, 0, 0.175], stage: 1 }),
      Object.freeze({ node: "agilent_5400__drawer_waste", translation_m: [0, 0, 0.175], stage: 1 }),
      Object.freeze({ node: "agilent_5400__drawer_marker", translation_m: [0, 0, 0.175], stage: 1 }),
      Object.freeze({ node: "agilent_5400__drawer_storage", translation_m: [0, 0, 0.175], stage: 1 }),
      Object.freeze({ node: "agilent_5400__drawer_sample", translation_m: [0, 0, 0.175], stage: 1 }),
    ]),
  }),
  qubit_flex: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/qubit_flex.glb",
    parts: Object.freeze([
      Object.freeze({ node: "qubit_flex__lid", axis: [-1, 0, 0], radians: 1.7802, stage: 0 }),
    ]),
  }),
  seqstudio: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/seqstudio.glb",
    parts: Object.freeze([
      Object.freeze({ node: "seqstudio__door", axis: [-1, 0, 0], radians: 1.3757, stage: 0 }),
      Object.freeze({ node: "seqstudio__sample_tray", translation_m: [0, 0, 0.182], stage: 1 }),
      Object.freeze({ node: "seqstudio__tray_lid", axis: [-1, 0, 0], radians: 1.7977, stage: 2 }),
    ]),
  }),
  // ---- Stage 3B-4 (Wave 3B-4): 4 Class A + Batch B8 bd_facsariaiii_ops.glb.
  cell_imager: Object.freeze({
    state_fields: Object.freeze(["tray_open", "lid_open"]),
    model: "models/cell_imager.glb",
    parts: Object.freeze([
      Object.freeze({ node: "LionheartCover", axis: [1, 0, 0], radians: -1.082, stage: 0 }),
      Object.freeze({ node: "CellSampleStage", translation_m: [0, 0, 0.048], stage: 0 }),
    ]),
  }),
  bd_facsariaiii: Object.freeze({
    state_fields: Object.freeze(["flow_cell_clean"]),
    model: "models/bd_facsariaiii_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "bd_facsariaiii__sort_chamber_door", axis: [0, 0, 1], radians: -1.68963, stage: 0 }),
      Object.freeze({ node: "bd_facsariaiii__flow_cell_door", axis: [1, 0, 0], radians: -1.25, stage: 0 }),
    ]),
    fallback_model: "models/bd_facsariaiii_plate_loader.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "SampleInjectionShield", axis: [0, 0, 1], radians: 1.3963, stage: 0 }),
      Object.freeze({ node: "bd_facsariaiii__loading_port", translation_m: [0, 0, 0.07], stage: 1 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["fluidics_ready"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "bd_facsariaiii__fluidics_ready_led", default_visible: false }),
        ]),
      }),
      Object.freeze({
        state_fields: Object.freeze(["cst_passed", "stream_stable"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "bd_facsariaiii__stream_stable_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  cedex_hires: Object.freeze({
    state_fields: Object.freeze(["reagents_primed"]),
    model: "models/cedex_hires.glb",
    parts: Object.freeze([
      Object.freeze({ node: "ReagentDoor", translation_m: [0, 0.11, 0], stage: 0 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["chamber_clean", "optics_checked"]),
        parts: Object.freeze([
          Object.freeze({ node: "SampleTray", translation_m: [0, 0, 0.135], stage: 0 }),
        ]),
      }),
    ]),
  }),
  kingfisher_flex: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/kingfisher_flex.glb",
    parts: Object.freeze([
      Object.freeze({ node: "SlidingDoor", axis: [0, 1, 0], radians: 1.6581, stage: 0 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["head_verified", "tip_comb_installed"]),
        parts: Object.freeze([
          Object.freeze({ node: "PlateTurntable", axis: [0, 1, 0], radians: 0.7854, stage: 0 }),
          Object.freeze({ node: "MagnetHead", translation_m: [0, -0.052, 0], stage: 1 }),
        ]),
      }),
    ]),
  }),
  nephelostar_plus: Object.freeze({
    state_fields: Object.freeze(["plate_carrier_open", "tray_open"]),
    model: "models/nephelostar_plus.glb",
    parts: Object.freeze([
      Object.freeze({ node: "PlateCarrier", translation_m: [0, 0, 0.26], stage: 0 }),
    ]),
  }),
  // Stage 3B-5 (Wave 3B-5): 3 Class A + 2 Batch B9 derived GLB plate instruments.
  plate_incubator: Object.freeze({
    state_fields: Object.freeze(["door_open"]),
    model: "models/eppendorf_cellxpertc170i_inspection.glb",
    parts: Object.freeze([
      Object.freeze({ node: "eppendorf_cellxpertc170i__outer_door", axis: [0, 0, 1], radians: -1.92, stage: 0 }),
      Object.freeze({ node: "eppendorf_cellxpertc170i__inner_door_latch", axis: [0, 1, 0], radians: 1.5708, stage: 1 }),
      Object.freeze({ node: "eppendorf_cellxpertc170i__inner_door", axis: [0, 0, 1], radians: -1.68, stage: 2 }),
    ]),
  }),
  centrifuge: Object.freeze({
    state_fields: Object.freeze(["lid_open"]),
    model: "models/eppendorf_5910ri.glb",
    parts: Object.freeze([
      Object.freeze({ node: "lid_hinge", axis: [-1, 0, 0], radians: 1.3614, stage: 0 }),
    ]),
  }),
  plate_shaker: Object.freeze({
    state_fields: Object.freeze(["clamp_locked"]),
    invert: true,
    model: "models/plate_shaker.glb",
    parts: Object.freeze([
      Object.freeze({ node: "ELMFront", translation_m: [-0.0022, 0, 0.0022], stage: 0 }),
      Object.freeze({ node: "ELMRear", translation_m: [0.0022, 0, -0.0022], stage: 0 }),
    ]),
  }),
  incubated_shaker: Object.freeze({
    state_fields: Object.freeze(["hood_open"]),
    model: "models/ika_ks4000_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "ika_ks4000__hood", axis: [1, 0, 0], radians: -1.05, stage: 0 }),
    ]),
    fallback_model: "models/ika_ks4000.glb",
    fallback_parts: Object.freeze([
      Object.freeze({ node: "ika_ks4000__hood", axis: [1, 0, 0], radians: -1.05, stage: 0 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["chamber_preheated"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "ika_ks4000__temp_ready_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
  plate_washer: Object.freeze({
    state_fields: Object.freeze(["manifold_primed", "lines_primed"]),
    model: "models/biotek_405ts_ops.glb",
    parts: Object.freeze([
      Object.freeze({ node: "C405InspectionShield", translation_m: [0, 0, 0.12], stage: 0 }),
    ]),
    visibility: Object.freeze([
      Object.freeze({ node: "biotek_405ts__lines_primed_led", default_visible: false }),
    ]),
    fallback_model: "models/biotek_405ts.glb",
    fallback_parts: Object.freeze([]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["nozzles_clear", "nozzles_verified", "manifold_cleaned"]),
        parts: Object.freeze([]),
        visibility: Object.freeze([
          Object.freeze({ node: "biotek_405ts__manifold_cleaned_led", default_visible: false }),
        ]),
      }),
    ]),
  }),
});

// Wave S1 Batch 1 SBS plate instruments (staged separately from the locked 56-entry table until Wave S3 catalog cutover).
export const SBS_BATCH1_DOOR_BINDINGS = Object.freeze({
  unchained_sunscreen: Object.freeze({
    state_fields: Object.freeze(["door_open", "enclosure_open"]),
    model: "models/unchained_sunscreen.glb",
    door_node: "door_node",
    tray_node: "tray_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", axis: [1, 0, 0], radians: -1.30, stage: 0 }),
    ]),
  }),
  unchained_lunatic: Object.freeze({
    state_fields: Object.freeze(["tray_open", "plate_ejected", "door_open"]),
    model: "models/unchained_lunatic.glb",
    door_node: "door_node",
    tray_node: "tray_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", axis: [1, 0, 0], radians: -1.46, stage: 0 }),
      Object.freeze({ node: "tray_node", translation_m: [0, 0, 0.145], stage: 1 }),
    ]),
  }),
  unchained_stunner: Object.freeze({
    state_fields: Object.freeze(["tray_open", "plate_ejected", "door_open"]),
    model: "models/unchained_stunner.glb",
    door_node: "door_node",
    tray_node: "tray_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", axis: [1, 0, 0], radians: -1.46, stage: 0 }),
      Object.freeze({ node: "tray_node", translation_m: [0, 0, 0.145], stage: 1 }),
    ]),
  }),
});

// Wave S2 Batch 2 SBS plate instruments (staged separately from the locked 56-entry table until Wave S3 catalog cutover).
export const SBS_BATCH2_DOOR_BINDINGS = Object.freeze({
  unchained_aunty: Object.freeze({
    state_fields: Object.freeze(["tray_open", "plate_ejected", "door_open"]),
    model: "models/unchained_aunty.glb",
    door_node: "door_node",
    tray_node: "tray_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", axis: [1, 0, 0], radians: -1.46, stage: 0 }),
      Object.freeze({ node: "tray_node", translation_m: [0, 0, 0.145], stage: 1 }),
    ]),
  }),
  malvern_peaqdsc_automated: Object.freeze({
    state_fields: Object.freeze(["tray_open", "drawer_open", "door_open"]),
    model: "models/malvern_peaqdsc_automated.glb",
    door_node: "door_node",
    tray_node: "tray_node",
    needle_arm_node: "needle_arm_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", axis: [1, 0, 0], radians: -1.30, stage: 0 }),
      Object.freeze({ node: "tray_node", translation_m: [0, 0, 0.160], stage: 1 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["needle_deployed", "sampling_active", "running"]),
        parts: Object.freeze([
          Object.freeze({ node: "needle_arm_node", translation_m: [0.144, 0, 0], stage: 0 }),
        ]),
      }),
    ]),
  }),
  hte_96well_reactor: Object.freeze({
    state_fields: Object.freeze(["lid_open", "door_open", "unsealed"]),
    model: "models/hte_96well_reactor.glb",
    door_node: "door_node",
    plate_mount_node: "plate_mount",
    parts: Object.freeze([
      Object.freeze({ node: "door_node", translation_m: [0, 0.048, 0], stage: 0 }),
    ]),
  }),
});

// Phase C1: 15 CC BY 4.0 SBS microplate instruments imported from antoniocao/bio-lab-simready-101.
export const SIMREADY_15_DOOR_BINDINGS = Object.freeze({
  hamilton_microlab_star: Object.freeze({
    state_fields: Object.freeze(["door_open", "cover_open"]),
    model: "models/hamilton_microlab_star.glb",
    door_node: "front_cover",
    tray_node: "active_plate_carrier",
    plate_mount_node: "microplate_assay_96well",
    parts: Object.freeze([
      Object.freeze({ node: "front_cover", axis: [-1, 0, 0], radians: 1.48, stage: 0 }),
      Object.freeze({ node: "active_plate_carrier", translation_m: [0, 0, 0.21], stage: 1 }),
      Object.freeze({ node: "gantry_x_arm", translation_m: [0.24, 0, 0], stage: 1 }),
    ]),
  }),
  unchained_big_tuna: Object.freeze({
    state_fields: Object.freeze(["door_open", "sash_open"]),
    model: "models/unchained_labs_big_tuna.glb",
    door_node: "front_sash_door",
    plate_mount_node: "unfilter_plate_96",
    parts: Object.freeze([
      Object.freeze({ node: "front_sash_door", axis: [-1, 0, 0], radians: 1.35, stage: 0 }),
      Object.freeze({ node: "chamber_seal_lid", translation_m: [0, 0, 0.115], stage: 1 }),
      Object.freeze({ node: "gantry_x", translation_m: [0.22, 0, 0], stage: 1 }),
    ]),
  }),
  spt_dragonfly_discovery: Object.freeze({
    state_fields: Object.freeze(["tray_open", "stage_presented", "door_open"]),
    model: "models/spt_labtech_dragonfly_discovery.glb",
    tray_node: "stage_x",
    plate_mount_node: "microplate_384",
    parts: Object.freeze([
      Object.freeze({ node: "stage_x", translation_m: [0.118, 0, 0], stage: 0 }),
      Object.freeze({ node: "stage_y", translation_m: [0, 0, 0.035], stage: 0 }),
      Object.freeze({ node: "head_z", translation_m: [0, 0.008, 0], stage: 1 }),
    ]),
  }),
  spt_mosquito_hv: Object.freeze({
    state_fields: Object.freeze(["hood_open", "door_open", "tray_open"]),
    model: "models/spt_labtech_mosquito_hv.glb",
    door_node: "spool_hood",
    tray_node: "deck_x_stage",
    plate_mount_node: "microplate_384",
    parts: Object.freeze([
      Object.freeze({ node: "spool_hood", axis: [-1, 0, 0], radians: 1.30, stage: 0 }),
      Object.freeze({ node: "deck_x_stage", translation_m: [0.18, 0, 0], stage: 1 }),
      Object.freeze({ node: "pipette_z_head", translation_m: [0, 0.02, 0], stage: 1 }),
    ]),
  }),
  carterra_lsa_lsaxt: Object.freeze({
    state_fields: Object.freeze(["door_open", "tray_open"]),
    model: "models/carterra_lsa_lsaxt.glb",
    door_node: "front_acrylic_door",
    tray_node: "deck_stage_x",
    plate_mount_node: "sample_microplate_384",
    parts: Object.freeze([
      Object.freeze({ node: "front_acrylic_door", axis: [0, -1, 0], radians: 1.65, stage: 0 }),
      Object.freeze({ node: "deck_stage_x", translation_m: [0.06, 0, 0], stage: 1 }),
      Object.freeze({ node: "sensor_chip_latch", translation_m: [0, 0, 0.045], stage: 1 }),
    ]),
  }),
  revvity_labchip_gxii_touch: Object.freeze({
    state_fields: Object.freeze(["door_open", "chip_bay_open"]),
    model: "models/revvity_labchip_gxii_touch.glb",
    door_node: "chip_bay_door",
    tray_node: "plate_stage_x",
    plate_mount_node: "microplate_96well",
    parts: Object.freeze([
      Object.freeze({ node: "chip_bay_door", axis: [-1, 0, 0], radians: 1.48, stage: 0 }),
      Object.freeze({ node: "chip_clamp_lid", axis: [-1, 0, 0], radians: 1.36, stage: 1 }),
      Object.freeze({ node: "plate_stage_x", translation_m: [-0.045, 0, 0], stage: 1 }),
    ]),
  }),
  telesis_bioxp_9600: Object.freeze({
    state_fields: Object.freeze(["hood_open", "door_open"]),
    model: "models/telesis_bioxp_9600.glb",
    door_node: "Link_front_hood",
    tray_node: "Link_tip_drawer",
    plate_mount_node: "Link_dna_output_plate",
    parts: Object.freeze([
      Object.freeze({ node: "Link_front_hood", axis: [-1, 0, 0], radians: 1.08, stage: 0 }),
      Object.freeze({ node: "Link_tip_drawer", translation_m: [0, 0, 0.34], stage: 1 }),
      Object.freeze({ node: "Link_cycler_heated_lid", axis: [-1, 0, 0], radians: 1.48, stage: 1 }),
    ]),
  }),
  thermo_cytomat_incubator: Object.freeze({
    state_fields: Object.freeze(["transfer_gate_open", "gate_open", "door_open"]),
    model: "models/thermo_cytomat_incubator.glb",
    door_node: "outer_service_door",
    tray_node: "plate_shovel_arm",
    plate_mount_node: "microplate_slot_1",
    parts: Object.freeze([
      Object.freeze({ node: "transfer_gate_shutter", translation_m: [0, 0.125, 0], stage: 0 }),
      Object.freeze({ node: "plate_shovel_arm", translation_m: [0, 0, -0.185], stage: 1 }),
    ]),
    extra_bindings: Object.freeze([
      Object.freeze({
        state_fields: Object.freeze(["service_door_open", "front_door_open"]),
        parts: Object.freeze([
          Object.freeze({ node: "outer_service_door", axis: [0, 1, 0], radians: 1.92, stage: 0 }),
          Object.freeze({ node: "inner_glass_door", axis: [0, -1, 0], radians: 1.83, stage: 1 }),
        ]),
      }),
    ]),
  }),
  agilent_vspin_centrifuge: Object.freeze({
    state_fields: Object.freeze(["door_open", "gate_open"]),
    model: "models/agilent_vspin_centrifuge.glb",
    door_node: "pneumatic_front_door_pivot",
    tray_node: "loader_shuttle_fork_pivot",
    plate_mount_node: "microplate_sample_b1_pivot",
    parts: Object.freeze([
      Object.freeze({ node: "door_lock_pin_pivot", translation_m: [0.014, 0, 0], stage: 0 }),
      Object.freeze({ node: "pneumatic_front_door_pivot", translation_m: [0, 0.072, 0], stage: 0 }),
      Object.freeze({ node: "loader_shuttle_fork_pivot", translation_m: [0, 0, -0.18], stage: 1 }),
    ]),
  }),
  bionex_hig_centrifuge: Object.freeze({
    state_fields: Object.freeze(["door_open", "lid_open"]),
    model: "models/bionex_hig_centrifuge.glb",
    door_node: "Link_access_clamshell_door",
    plate_mount_node: "Link_microplate_sample_b1",
    parts: Object.freeze([
      Object.freeze({ node: "Link_door_lock_pin", translation_m: [0.014, 0, 0], stage: 0 }),
      Object.freeze({ node: "Link_access_clamshell_door", axis: [-1, 0, 0], radians: 0.96, stage: 0 }),
      Object.freeze({ node: "Link_rotor_spindle", axis: [0, 1, 0], radians: 0.785, stage: 1 }),
    ]),
  }),
  inheco_scila_odtc_thermoshake: Object.freeze({
    state_fields: Object.freeze(["drawer_open", "lid_open", "door_open"]),
    model: "models/inheco_scila_odtc_thermoshake.glb",
    door_node: "Link_odtc_sliding_lid",
    tray_node: "Link_scila_drawer_1",
    plate_mount_node: "Link_scila_plate_96",
    parts: Object.freeze([
      Object.freeze({ node: "Link_scila_drawer_1", translation_m: [0, 0, 0.15], stage: 0 }),
      Object.freeze({ node: "Link_odtc_sliding_lid", translation_m: [0, 0, 0.105], stage: 0 }),
      Object.freeze({ node: "Link_scila_water_pan", translation_m: [0, 0, 0.08], stage: 1 }),
    ]),
  }),
  integra_viaflo_96: Object.freeze({
    state_fields: Object.freeze(["head_engaged", "cover_open", "door_open"]),
    model: "models/integra_viaflo_96.glb",
    door_node: "manual_head_cover",
    plate_mount_node: "microplate_96well",
    parts: Object.freeze([
      Object.freeze({ node: "manual_column_x", translation_m: [-0.08, 0, 0], stage: 0 }),
      Object.freeze({ node: "head_z_carriage", translation_m: [0, -0.10, 0], stage: 1 }),
      Object.freeze({ node: "manual_head_cover", axis: [0, 1, 0], radians: 1.40, stage: 1 }),
    ]),
  }),
  waters_halo_aura_plus: Object.freeze({
    state_fields: Object.freeze(["tray_open", "plate_ejected", "door_open"]),
    model: "models/waters_halo_aura_plus.glb",
    door_node: "manual_service_cover",
    tray_node: "plate_stage_y",
    plate_mount_node: "plate_stage_x",
    parts: Object.freeze([
      Object.freeze({ node: "plate_stage_y", translation_m: [0, 0, 0.165], stage: 0 }),
      Object.freeze({ node: "plate_stage_x", translation_m: [0.035, 0, 0], stage: 1 }),
      Object.freeze({ node: "manual_service_cover", axis: [0, 1, 0], radians: 1.65, stage: 1 }),
    ]),
  }),
  beckman_biomek_i5_i7: Object.freeze({
    state_fields: Object.freeze(["door_open", "enclosure_open"]),
    model: "models/beckman_biomek_i5_i7.glb",
    door_node: "front_sliding_door",
    plate_mount_node: "sbs_microplate_96",
    parts: Object.freeze([
      Object.freeze({ node: "front_sliding_door", translation_m: [0, 0.35, 0], stage: 0 }),
      Object.freeze({ node: "pod1_x_bridge", translation_m: [0.28, 0, 0], stage: 1 }),
      Object.freeze({ node: "pod1_z_head", translation_m: [0, -0.14, 0], stage: 1 }),
      Object.freeze({ node: "pod2_x_bridge", translation_m: [-0.12, 0, 0], stage: 1 }),
    ]),
  }),
  tecan_fluent_evo: Object.freeze({
    state_fields: Object.freeze(["hood_open", "door_open"]),
    model: "models/tecan_fluent_evo.glb",
    door_node: "manual_safety_hood_pivot",
    plate_mount_node: "sample_microplate_96_pivot",
    parts: Object.freeze([
      Object.freeze({ node: "manual_safety_hood_pivot", translation_m: [0, 0.42, 0], stage: 0 }),
      Object.freeze({ node: "fca_x_carriage_pivot", translation_m: [0.20, 0, 0], stage: 1 }),
      Object.freeze({ node: "fca_z_head_pivot", translation_m: [0, -0.12, 0], stage: 1 }),
      Object.freeze({ node: "rga_x_carriage_pivot", translation_m: [-0.18, 0, 0], stage: 1 }),
    ]),
  }),
});

// Nodes animated by scene.js bindReader (tray/cover/plate/lamp/fraction). The implicit asset-table fallback
// never binds these, so default workcells, catalogue views and ?demo=protein keep bindReader as sole owner.
function readerOwnedNodes(view) {
  const owned = new Set();
  for (const key of ["tray_node", "cover_node", "plate_node", "lamp_node", "fraction_node"]) {
    if (typeof view?.[key] === "string" && view[key]) owned.add(view[key]);
  }
  return owned;
}

// Only one controller may drive each node. Some instruments define tray travel
// exclusively as a staged inspection part, with no separate reader motion.
export function readerViewWithoutOfficialClaims(view) {
  const declared = view?.workcell_state_bindings;
  const claimed = new Set();
  if (view?.tray_node && view.tray_open_m == null && view.inspection?.parts?.some(
    part => part.node === view.tray_node && part.translation_m?.length === 3
  )) claimed.add(view.tray_node);
  for (const binding of Array.isArray(declared) ? declared : []) {
    for (const part of Array.isArray(binding?.parts) ? binding.parts : []) {
      if (typeof part?.node === "string" && part.node) claimed.add(part.node);
    }
  }
  if (!claimed.size) return view;
  const released = { ...view };
  let changed = false;
  for (const key of ["tray_node", "cover_node"]) {
    if (released[key] && claimed.has(released[key])) {
      delete released[key];
      changed = true;
    }
  }
  return changed ? released : view;
}

function normalizeVisibilityEntry(entry) {
  if (!entry || typeof entry.node !== "string" || !entry.node) return null;
  return {
    node: entry.node,
    defaultVisible: Boolean(entry.default_visible ?? entry.defaultVisible ?? false),
    invert: Boolean(entry.invert ?? false),
  };
}

function normalizeBindingEntry(entry) {
  const rawFields = entry?.state_fields || entry?.stateFields || [];
  const fields = Array.isArray(rawFields) ? [...rawFields] : [];
  const rawArrayFields = entry?.non_empty_array_fields || entry?.nonEmptyArrayFields || [];
  const nonEmptyArrayFields = Array.isArray(rawArrayFields) ? [...rawArrayFields] : [];
  const parts = Array.isArray(entry?.parts) ? entry.parts : [];
  const visibility = Array.isArray(entry?.visibility) ? entry.visibility.map(normalizeVisibilityEntry).filter(Boolean) : [];
  if ((!fields.length && !nonEmptyArrayFields.length) || (!parts.length && !visibility.length)) return null;
  return {
    stateFields: fields,
    nonEmptyArrayFields,
    parts: parts.map((part) => ({ ...part })),
    visibility,
    invert: Boolean(entry?.invert ?? false),
    suppressLegacy: Boolean(entry?.suppress_legacy ?? entry?.suppressLegacy ?? false),
  };
}

// Resolve explicit view.workcell_state_bindings first, then fall back to known asset door/lid/visibility bindings
// whose nodes exist in the loaded GLB. Returns { bindings, explicit }.
export function resolveOfficialOpsBindings({ asset, view, hasNode } = {}) {
  const declared = view?.workcell_state_bindings;
  if (Array.isArray(declared) && declared.length > 0) {
    const bindings = declared.map(normalizeBindingEntry).filter(Boolean);
    return { bindings, explicit: true };
  }
  const spec = asset
    ? (
      OFFICIAL_OPS_DOOR_BINDINGS[asset]
      || SBS_BATCH1_DOOR_BINDINGS[asset]
      || SBS_BATCH2_DOOR_BINDINGS[asset]
      || SIMREADY_15_DOOR_BINDINGS[asset]
    )
    : null;
  if (!spec) return { bindings: [], explicit: false };
  const readerOwned = readerOwnedNodes(readerViewWithoutOfficialClaims(view));
  const allPresent = (items) => items.every((item) => !readerOwned.has(item.node))
    && (hasNode ? items.every((item) => Boolean(hasNode(item.node))) : true);
  const specVisibility = Array.isArray(spec.visibility) ? spec.visibility : [];
  let parts = null;
  let visibility = [];
  const fallbackModel = typeof view?.model === "string"
    ? view.model.replace(/^models\/chemlab-(?:assets|derived)\//, "models/")
    : null;
  if (fallbackModel && fallbackModel === spec.fallback_model && spec.fallback_parts) {
    if (allPresent(spec.fallback_parts)) parts = spec.fallback_parts;
  } else if (allPresent(spec.parts) && allPresent(specVisibility)) {
    parts = spec.parts;
    visibility = specVisibility;
  } else if (spec.fallback_parts && allPresent(spec.fallback_parts)) {
    parts = spec.fallback_parts;
  }
  if (parts === null || (!parts.length && !visibility.length)) return { bindings: [], explicit: false };
  const resolved = [{
    stateFields: [...(spec.state_fields || [])],
    nonEmptyArrayFields: [...(spec.non_empty_array_fields || [])],
    parts: parts.map((part) => ({ ...part })),
    visibility: visibility.map(normalizeVisibilityEntry).filter(Boolean),
    invert: Boolean(spec.invert ?? false),
    suppressLegacy: Boolean(spec.suppress_legacy ?? false),
  }];
  for (const extra of spec.extra_bindings || []) {
    const extraParts = Array.isArray(extra.parts) ? extra.parts : [];
    const extraVis = Array.isArray(extra.visibility) ? extra.visibility : [];
    if ((extraParts.length || extraVis.length) && allPresent(extraParts) && allPresent(extraVis)) {
      resolved.push({
        stateFields: [...(extra.state_fields || [])],
        nonEmptyArrayFields: [...(extra.non_empty_array_fields || [])],
        parts: extraParts.map((part) => ({ ...part })),
        visibility: extraVis.map(normalizeVisibilityEntry).filter(Boolean),
        invert: Boolean(extra.invert ?? false),
        suppressLegacy: Boolean(extra.suppress_legacy ?? false),
      });
    }
  }
  return { bindings: resolved, explicit: false };
}

function readBooleanField(container, stateFields) {
  if (!container || typeof container !== "object") return null;
  for (const field of stateFields) {
    if (typeof container[field] === "boolean") return container[field];
  }
  return null;
}

function readNonEmptyArrayField(container, arrayFields) {
  if (!container || typeof container !== "object") return null;
  for (const field of arrayFields) {
    if (Array.isArray(container[field])) return container[field].length > 0;
  }
  return null;
}

// Extract an explicit official_ops boolean state for a workcell device (or standalone instrument when deviceId == null).
// Checks strict boolean stateFields first, then optional nonEmptyArrayFields (true iff Array.isArray && length > 0).
// Returns true, false, or null when no valid explicit state field is present (official_ops=False / legacy snapshot).
export function readOfficialOpsBoolean(state, deviceId, stateFields, nonEmptyArrayFields = []) {
  const hasBool = Array.isArray(stateFields) && stateFields.length > 0;
  const hasArr = Array.isArray(nonEmptyArrayFields) && nonEmptyArrayFields.length > 0;
  if (!state || typeof state !== "object" || (!hasBool && !hasArr)) return null;
  const containers = deviceId == null
    ? [state.official_ops, state.public_state, state]
    : [
        state.official_ops?.[deviceId],
        state.devices?.[deviceId]?.official_ops,
        state.devices?.[deviceId]?.public_state,
        state.devices?.[deviceId],
        state.plate_devices?.[deviceId]?.official_ops,
        state.plate_devices?.[deviceId],
      ];
  if (hasBool) {
    for (const container of containers) {
      const value = readBooleanField(container, stateFields);
      if (value !== null) return value;
    }
  }
  if (hasArr) {
    for (const container of containers) {
      const value = readNonEmptyArrayField(container, nonEmptyArrayFields);
      if (value !== null) return value;
    }
  }
  return null;
}

function resolveVisibility(vis, explicit) {
  if (explicit === null) return vis.defaultVisible;
  return vis.invert ? !explicit : explicit;
}

function isRelatedLegacyNode(partNode, legacyNode) {
  if (!partNode || !legacyNode) return false;
  if (partNode === legacyNode) return true;
  for (let cur = legacyNode.parent; cur; cur = cur.parent) {
    if (cur === partNode) return true;
  }
  for (let cur = partNode.parent; cur; cur = cur.parent) {
    if (cur === legacyNode) return true;
  }
  const pName = typeof partNode.name === "string" ? partNode.name : "";
  const lName = typeof legacyNode.name === "string" ? legacyNode.name : "";
  return Boolean(pName && lName && (pName === `${lName}_hinge` || pName === `${lName}Hinge`));
}

// Build one unified access controller per workcell device so legacy workcell_access_node and
// official_ops state-driven parts never wrap the same GLB node twice.
export function createWorkcellAccessController({ model, deviceId, device, view, bindPart, missing }) {
  const partsByNode = new Map();
  let legacyPart = null;
  if (view?.workcell_access_node) {
    const definition = view.inspection?.parts?.find(({ node }) => node === view.workcell_access_node);
    const part = bindPart(model, definition || { node: view.workcell_access_node }, missing);
    if (part) {
      legacyPart = part;
      partsByNode.set(view.workcell_access_node, part);
    }
  }
  const hasNode = (name) => Boolean(model.getObjectByName(name));
  const { bindings, explicit } = resolveOfficialOpsBindings({ asset: device?.asset, view, hasNode });
  const officialGroups = [];
  for (const binding of bindings) {
    const groupParts = [];
    for (const def of binding.parts) {
      let part = partsByNode.get(def.node);
      if (!part) {
        part = bindPart(model, def, explicit ? missing : new Set());
        if (part) partsByNode.set(def.node, part);
      }
      if (part) groupParts.push(part);
    }
    const visibilityNodes = [];
    for (const vis of binding.visibility || []) {
      const node = model.getObjectByName(vis.node);
      if (node) {
        node.visible = Boolean(vis.defaultVisible);
        visibilityNodes.push({
          node,
          defaultVisible: Boolean(vis.defaultVisible),
          invert: Boolean(vis.invert),
        });
      } else if (explicit && missing) {
        missing.add(vis.node);
      }
    }
    if (groupParts.length || visibilityNodes.length) {
      officialGroups.push({
        stateFields: binding.stateFields,
        nonEmptyArrayFields: binding.nonEmptyArrayFields || [],
        parts: groupParts,
        visibilityNodes,
        invert: Boolean(binding.invert),
        suppressLegacy: Boolean(binding.suppressLegacy),
      });
    }
  }
  if (!legacyPart && !officialGroups.length) return null;
  const stagedGroups = officialGroups.filter((group) => group.parts.length > 0).map((group) => group.parts);
  if (legacyPart && !stagedGroups.some((parts) => parts.includes(legacyPart))) {
    stagedGroups.push([legacyPart]);
  }
  return {
    deviceId,
    legacyPart,
    officialGroups,
    stagedGroups,
    allParts: [...partsByNode.values()],
  };
}

// Update target open/close and visibility states for one workcell device. When an official_ops state field
// is present, it drives the bound group and suppresses separate legacyPart motion only when the active group
// replaces or wraps legacyPart (same node, ancestor/descendant, hinge wrapper, or explicit suppressLegacy),
// leaving independent subsystems (e.g., selector valve or status LED alongside a tray/door) unaffected.
export function applyWorkcellAccessState(controller, state, { legacyOpen = false, snap = false, inTransfer = false, updatePart } = {}) {
  const controlled = new Set();
  let visibilityActive = false;
  let suppressLegacy = false;
  const legacyNode = controller.legacyPart?.node || null;
  for (const group of controller.officialGroups) {
    const explicit = readOfficialOpsBoolean(state, controller.deviceId, group.stateFields, group.nonEmptyArrayFields);
    for (const vis of group.visibilityNodes || []) {
      vis.node.visible = resolveVisibility(vis, explicit);
      if (explicit !== null) visibilityActive = true;
    }
    if (explicit === null) continue;
    const partOpen = group.invert ? !explicit : explicit;
    if (group.suppressLegacy) suppressLegacy = true;
    for (const part of group.parts) {
      part.open = partOpen;
      controlled.add(part);
      if (legacyNode && isRelatedLegacyNode(part.node, legacyNode)) suppressLegacy = true;
      if (snap && updatePart) updatePart(part, true);
    }
  }
  if (controller.legacyPart && !controlled.has(controller.legacyPart)) {
    controller.legacyPart.open = suppressLegacy ? false : Boolean(legacyOpen);
    if ((snap || inTransfer) && updatePart) updatePart(controller.legacyPart, true);
  }
  return { officialActive: controlled.size > 0 || visibilityActive, controlledCount: controlled.size };
}

// Bind official_ops door/lid/visibility parts for a standalone single-instrument view (scene.show),
// reusing any inspection parts already bound to the same GLB nodes and grouping extra parts per channel.
export function createStandaloneOfficialOps({ model, assetId, view, inspectionParts = [], bindPart, missing }) {
  const hasNode = (name) => Boolean(model.getObjectByName(name));
  const { bindings, explicit } = resolveOfficialOpsBindings({ asset: assetId, view, hasNode });
  if (!bindings.length) return { groups: [], extraGroups: [], extraParts: [] };
  const byNode = new Map();
  for (const part of inspectionParts) {
    if (part?.node?.name && !byNode.has(part.node.name)) byNode.set(part.node.name, part);
  }
  const groups = [];
  const extraGroups = [];
  const extraParts = [];
  for (const binding of bindings) {
    const groupParts = [];
    const channelExtra = [];
    for (const def of binding.parts) {
      let part = byNode.get(def.node);
      if (!part) {
        part = bindPart(model, def, explicit ? missing : new Set());
        if (part) {
          byNode.set(def.node, part);
          extraParts.push(part);
          channelExtra.push(part);
        }
      }
      if (part) groupParts.push(part);
    }
    const visibilityNodes = [];
    for (const vis of binding.visibility || []) {
      const node = model.getObjectByName(vis.node);
      if (node) {
        node.visible = Boolean(vis.defaultVisible);
        visibilityNodes.push({
          node,
          defaultVisible: Boolean(vis.defaultVisible),
          invert: Boolean(vis.invert),
        });
      } else if (explicit && missing) {
        missing.add(vis.node);
      }
    }
    if (channelExtra.length) extraGroups.push(channelExtra);
    if (groupParts.length || visibilityNodes.length) {
      groups.push({
        stateFields: binding.stateFields,
        nonEmptyArrayFields: binding.nonEmptyArrayFields || [],
        parts: groupParts,
        visibilityNodes,
        invert: Boolean(binding.invert),
      });
    }
  }
  return { groups, extraGroups, extraParts };
}

export function applyStandaloneOfficialOps(groups, state, { snap = false, updatePart } = {}) {
  let active = false;
  for (const group of groups || []) {
    const explicit = readOfficialOpsBoolean(state, null, group.stateFields, group.nonEmptyArrayFields);
    for (const vis of group.visibilityNodes || []) {
      vis.node.visible = resolveVisibility(vis, explicit);
      if (explicit !== null) active = true;
    }
    if (explicit === null) continue;
    active = true;
    const partOpen = group.invert ? !explicit : explicit;
    for (const part of group.parts) {
      part.open = partOpen;
      if (snap && updatePart) updatePart(part, true);
    }
  }
  return active;
}

// Staged open/close coordination: opening advances stages in ascending order (0 -> 1 -> 2),
// closing advances in descending order (2 -> 1 -> 0).
export function partWaitsForStage(part, parts, settled) {
  const stage = part.stage || 0;
  return parts.some((other) => other !== part
    && (part.open ? (other.stage || 0) < stage : (other.stage || 0) > stage)
    && !settled(other));
}

export function stepStagedParts(parts, { settled, isAtTarget, updatePart }) {
  let moved = false;
  let needsDraw = false;
  for (const part of parts) {
    if (partWaitsForStage(part, parts, settled)) {
      needsDraw = true;
      continue;
    }
    const atTarget = isAtTarget ? isAtTarget(part) : settled(part);
    if (!atTarget) moved = true;
    if (updatePart(part, false)) needsDraw = true;
  }
  return { moved, needsDraw };
}

// Advance each independent binding channel of a workcell controller without cross-channel blocking
// (e.g., plate_hotel front_door_open stages 0->1 run independently of rear RobotGate_S10).
export function stepWorkcellAccess(controller, { settled, isAtTarget, updatePart }) {
  const groups = controller?.stagedGroups?.length ? controller.stagedGroups : [controller?.allParts || []];
  let moved = false;
  let needsDraw = false;
  for (const parts of groups) {
    const step = stepStagedParts(parts, { settled, isAtTarget, updatePart });
    moved ||= step.moved;
    needsDraw ||= step.needsDraw;
  }
  return { moved, needsDraw };
}

// Advance each standalone extra-part channel independently (parity with stepWorkcellAccess).
export function stepStandaloneOfficialOps(standalone, { settled, isAtTarget, updatePart }) {
  const groups = standalone?.extraGroups?.length
    ? standalone.extraGroups
    : (standalone?.extraParts?.length ? [standalone.extraParts] : []);
  let moved = false;
  let needsDraw = false;
  for (const parts of groups) {
    const step = stepStagedParts(parts, { settled, isAtTarget, updatePart });
    moved ||= step.moved;
    needsDraw ||= step.needsDraw;
  }
  return { moved, needsDraw };
}
