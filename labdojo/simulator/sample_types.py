"""Opt-in handling rules for generic synthetic samples."""
from dataclasses import replace
from math import exp, expm1, pi, sqrt

from labdojo.simulator import sample_state as state

PROTEIN = "protein_a"
CELLS = "synthetic_adherent_cells"
DNA = "dsDNA_template"
INHIBITOR = "synthetic_inhibitor"
TURBIDITY = "synthetic_turbidity"
CELL_TYPES = (state.CELLS, CELLS)
SURFACES = ("standard", "low_binding")

PROTEIN_SURFACE = ("Goebel-Stengel et al. 2011, https://pmc.ncbi.nlm.nih.gov/articles/PMC3290000/; "
                   "Eppendorf LoBind application note 180, "
                   "https://www.eppendorf.com/product-media/doc/en/118990_Application-Note/"
                   "Eppendorf_Consumables_Application-Note_180_LoBind-Tubes_Deepwell-Plates_Eppendorf-LoBind-Evaluation-protein-recovery-Eppendorf-Protein-LoBind-Tubes-Plates.pdf")
DNA_SURFACE = "Eppendorf DNA LoBind, https://www.eppendorf.com/us-en/Products/Lab-Consumables/Lab-Tubes/DNA-LoBind-Tubes-p-PF-56252"
AGITATION = "Measured agitation and interface effects, https://doi.org/10.1038/s41598-023-28412-7"
FREEZE_THAW = "Rodrigues et al. 2025, https://doi.org/10.1016/j.ejpb.2025.114905"
PROTEIN_STORAGE = "Experimental storage and SEC study, https://pubmed.ncbi.nlm.nih.gov/24964383/"
MELTING = "NanoTemper Prometheus Panta product manual, intrinsic fluorescence and melting transitions"
CELL_SHEAR = "Hallow et al., measured shear-associated viability loss, https://pubmed.ncbi.nlm.nih.gov/17879304/"
CELL_SETTLING = ("Thermo Fisher Countess II FL cell counting accuracy and precision application note, "
                 "https://documents.thermofisher.com/TFS-Assets/LSG/Application-Notes/Countess-II-FL-FourPillars-WhitePaper.pdf")
CELL_TEMPERATURE = "Wang et al. 2017, https://pmc.ncbi.nlm.nih.gov/articles/PMC5395231/"
DNA_STORAGE = "Lindahl and Nyberg 1972, thermally dependent aqueous DNA damage, https://doi.org/10.1021/bi00769a018"
PCR_INHIBITION = "Huggett et al. 2008, https://doi.org/10.1186/1756-0500-1-70"
UV = "Thermo Scientific NanoDrop One User Guide, 269-309101, nucleic acid and protein spectral measurements"

PARAMETERS = {
    name: {"value": value, "unit": unit, "evidence": "assumption",
           "source": f"{source}. Synthetic coefficient or default, without a fit to these data."}
    for name, value, unit, source in (
        ("surface.low_binding_factor", 0.15, "1", f"{PROTEIN_SURFACE}; {DNA_SURFACE}"),
        ("surface.tip_radius_mm", 0.85, "mm", PROTEIN_SURFACE),
        ("protein.adsorption_capacity_ng_mm2", 0.20, "ng/mm²", PROTEIN_SURFACE),
        ("protein.adsorption_half_ng_ul", 2.0, "ng/µL", PROTEIN_SURFACE),
        ("protein.aggregate_per_pass", 0.018, "1/cycle", AGITATION),
        ("protein.foam_gain", 9.0, "1", AGITATION),
        ("protein.shake_onset_m_s2", 7.0, "m/s²", AGITATION),
        ("protein.shake_damage_s2_m", 0.00025, "s/m", AGITATION),
        ("protein.fold_loss_per_c_s", 0.001, "1/(°C s)", MELTING),
        ("protein.tm_c", 63.0, "°C", MELTING),
        ("protein.freeze_c", 0.0, "°C", FREEZE_THAW),
        ("protein.thaw_loss", 0.13, "1/cycle", FREEZE_THAW),
        ("protein.degradation_per_s", 0.000015, "1/s", PROTEIN_STORAGE),
        ("protein.extinction_280", 0.001, "OD/cm per (ng/µL)", UV),
        ("protein.scattering_gain", 0.8, "1", AGITATION),
        ("protein.sec_aggregate_recovery", 0.72, "1", PROTEIN_STORAGE),
        ("protein.sec_fragment_recovery", 0.15, "1", PROTEIN_STORAGE),
        ("protein.dsf_detection_sigma", 3.0, "1", MELTING),
        ("cells.shear_threshold_ul_s", 40.0, "µL/s", CELL_SHEAR),
        ("cells.shear_response_per_ul_s", 0.005, "1/(µL/s)", CELL_SHEAR),
        ("cells.settling_tau_s", 95.0, "s", CELL_SETTLING),
        ("cells.temperature_target_c", 36.0, "°C", CELL_TEMPERATURE),
        ("cells.temperature_tolerance_c", 3.0, "°C", CELL_TEMPERATURE),
        ("cells.viability_loss_per_c_s", 0.00006, "1/(°C s)", CELL_TEMPERATURE),
        ("cells.turbidity_extinction_600", 0.04, "OD/cm per (unit/µL)", CELL_SETTLING),
        ("dna.adsorption_capacity_ng_mm2", 0.20, "ng/mm²", DNA_SURFACE),
        ("dna.adsorption_half_ng_ul", 1.0, "ng/µL", DNA_SURFACE),
        ("dna.degradation_per_s", 0.000008, "1/s", DNA_STORAGE),
        ("dna.degradation_ref_c", 22.0, "°C", DNA_STORAGE),
        ("dna.degradation_q10", 2.0, "1", DNA_STORAGE),
        ("dna.q10_interval_c", 10.0, "°C", DNA_STORAGE),
        ("dna.inhibitor_half_units_ul", 1.0, "units/µL", PCR_INHIBITION),
        ("dna.fragment_a260_gain", 0.25, "1", UV),
        ("dna.inhibitor_extinction_230", 0.25, "OD/cm per (unit/µL)", UV),
        ("dna.qpcr_rfu_per_ng", 0.00001, "RFU/ng", PCR_INHIBITION),
        ("dna.qpcr_plateau_rfu", 2.0, "RFU", PCR_INHIBITION),
        ("dna.qpcr_melt_c", 84.0, "°C", PCR_INHIBITION),
    )
}


def parameter(name):
    return PARAMETERS[name]["value"]


def update(item, **properties):
    changes = item.properties | properties
    return item if changes == item.properties else replace(item, properties=changes)


def adsorption(item, ctype, *, volume_ul, area_mm2, surface, already_bound):
    """Partition contact material between mobile liquid and an irreversible surface ledger."""
    scale = item.properties["adsorption_scale"]
    if not (item.amount and volume_ul and area_mm2 and scale):
        return item, None
    family = "protein" if ctype.name == PROTEIN else "dna"
    half = parameter(f"{family}.adsorption_half_ng_ul")
    affinity = parameter("surface.low_binding_factor") if surface == "low_binding" else 1.0
    # Finite surface uptake (Langmuir form). Dividing by the supplied amount gives
    # a fractional loss bounded by one that increases as concentration decreases.
    capacity = scale * affinity * area_mm2 * parameter(f"{family}.adsorption_capacity_ng_mm2")
    target = item.amount * capacity / (half * volume_ul + item.amount)
    loss = min(item.amount, max(0.0, target - already_bound))
    return (replace(item, amount=item.amount - loss), replace(item, amount=loss)) if loss else (item, None)


def adsorb(portions, ledger, *, volume_ul, area_mm2, surface):
    mobile, bound = {}, dict(ledger)
    changed = False
    for name, item in portions.items():
        ctype = state.component_type(name)
        hook = ctype.rules.get("adsorption")
        mobile[name] = item
        if hook:
            previous = bound.get(name)
            mobile[name], loss = hook(item, ctype, volume_ul=volume_ul, area_mm2=area_mm2, surface=surface,
                                      already_bound=previous.amount if previous else 0.0)
            if loss is not None:
                bound[name] = state.merge(previous, loss)
                changed = True
    return (state.components(mobile), state.components(bound)) if changed else (portions, ledger)


def tip_area_mm2(volume_ul):
    radius = parameter("surface.tip_radius_mm")
    return pi * radius ** 2 + 2 * volume_ul / radius


def well_area_mm2(bottom_mm2, wetted_ul):
    return bottom_mm2 + 2 * sqrt(pi / bottom_mm2) * wetted_ul


def handles_transfer(portions):
    return any({"adsorption", "pipetting", "draw"} & state.component_type(name).rules.keys() for name in portions)


def stress(portions, **conditions):
    changed = {}
    for name, item in portions.items():
        ctype = state.component_type(name)
        hook = ctype.rules.get("pipetting")
        if hook:
            changed[name] = hook(item, ctype, **conditions)
    return state.components(portions | changed) if changed else portions


def aggregate(item, dose):
    initial = item.properties["aggregated_fraction"]
    return update(item, aggregated_fraction=initial + (1.0 - initial) * -expm1(-dose))


def protein_pipetting(item, ctype, *, cycles, flow_ul_s, foam_fraction, share):
    dose = (cycles * share * item.properties["stress_scale"] * parameter("protein.aggregate_per_pass")
            * (1.0 + parameter("protein.foam_gain") * foam_fraction))
    return aggregate(item, dose)


def protein_shaking(item, ctype, *, elapsed_s, acceleration, foam_fraction):
    excess = max(0.0, acceleration - parameter("protein.shake_onset_m_s2"))
    dose = (elapsed_s * excess * parameter("protein.shake_damage_s2_m") * item.properties["stress_scale"]
            * (1.0 + parameter("protein.foam_gain") * foam_fraction))
    return aggregate(item, dose)


def exposure_components(well):
    return {name: item for name, item in getattr(well, "components", state.EMPTY).items() if "exposure" in state.component_type(name).rules}


def protein_exposure(item, ctype, *, elapsed_s, temperature_c, culture, shaking_accel_m_s2, foam_fraction):
    p = item.properties
    rate = p["degradation_scale"] * parameter("protein.degradation_per_s")
    item = update(item, intact_fraction=p["intact_fraction"] * exp(-rate * elapsed_s))
    if temperature_c is not None:
        frozen = float(temperature_c <= parameter("protein.freeze_c"))
        thaws = p["frozen_fraction"] * (1.0 - frozen)
        heat = elapsed_s * max(0.0, temperature_c - p["tm_c"]) * parameter("protein.fold_loss_per_c_s")
        fold_dose = p["stress_scale"] * (heat + thaws * parameter("protein.thaw_loss"))
        if p["stress_scale"]:
            item = update(item, frozen_fraction=frozen, freeze_thaw_count=p["freeze_thaw_count"] + thaws,
                          folded_fraction=p["folded_fraction"] * exp(-fold_dose))
    if shaking_accel_m_s2:
        item = protein_shaking(item, ctype, elapsed_s=elapsed_s, acceleration=shaking_accel_m_s2,
                               foam_fraction=foam_fraction)
    return item


def shaking(well, *, elapsed_s, acceleration):
    for name in getattr(well, "components", state.EMPTY):
        if "shaking" in state.component_type(name).rules:
            well = state.time_rule(name, "shaking").apply(well, elapsed_s=elapsed_s, acceleration=acceleration,
                                                          foam_fraction=foam_fraction(well))
    return well


def foam_fraction(well):
    return min(1.0, well.bubble_ul / well.volume_ul) if well.volume_ul else 0.0


def active_protein(item):
    p = item.properties
    return item.amount * p["intact_fraction"] * (1.0 - p["aggregated_fraction"]) * p["folded_fraction"] * p["binding_activity"]


def protein_extinction(item, ctype, *, wavelength_nm, coefficient):
    return coefficient * (1.0 + item.properties["aggregated_fraction"] * parameter("protein.scattering_gain"))


def cell_pipetting(item, ctype, *, cycles, flow_ul_s, foam_fraction, share):
    p = item.properties
    excess = max(0.0, flow_ul_s - parameter("cells.shear_threshold_ul_s"))
    dose = cycles * share * p["shear_scale"] * excess * parameter("cells.shear_response_per_ul_s")
    return update(item, viability=p["viability"] * exp(-dose))


def cell_exposure(item, ctype, *, elapsed_s, temperature_c, culture, shaking_accel_m_s2, foam_fraction):
    p = item.properties
    mobile = min(item.suspended, p["mobile_fraction"])
    if not shaking_accel_m_s2:
        mobile *= exp(-elapsed_s * p["settling_scale"] / parameter("cells.settling_tau_s"))
    viability = p["viability"]
    if temperature_c is not None and not culture:
        excursion = max(0.0, abs(temperature_c - parameter("cells.temperature_target_c"))
                        - parameter("cells.temperature_tolerance_c"))
        viability *= exp(-elapsed_s * excursion * p["temperature_scale"] * parameter("cells.viability_loss_per_c_s"))
    return update(item, mobile_fraction=mobile, viability=viability)


def cell_resuspension(item, ctype, *, efficiency):
    mobile = min(item.suspended, item.properties["mobile_fraction"])
    return update(item, mobile_fraction=mobile + (item.suspended - mobile) * efficiency)


def cell_draw(item, ctype, *, fraction):
    mobile = min(item.suspended, item.properties["mobile_fraction"])
    drawn = item.amount * mobile * fraction
    left = item.amount - drawn
    if not drawn or not left:
        return drawn, item if not drawn else replace(item, amount=0.0), update(item, mobile_fraction=1.0)
    unattached_left = (item.amount * item.suspended - drawn) / left
    remaining = update(replace(item, amount=left, suspended=min(1.0, unattached_left)),
                       mobile_fraction=min(1.0, (item.amount * mobile - drawn) / left))
    return drawn, remaining, update(item, mobile_fraction=1.0)


def dna_exposure(item, ctype, *, elapsed_s, temperature_c, culture, shaking_accel_m_s2, foam_fraction):
    p = item.properties
    reference = parameter("dna.degradation_ref_c")
    temperature = reference if temperature_c is None else temperature_c
    rate = p["degradation_scale"] * parameter("dna.degradation_per_s") * parameter("dna.degradation_q10") ** (
        (temperature - reference) / parameter("dna.q10_interval_c"))
    return update(item, integrity=p["integrity"] * exp(-rate * elapsed_s))


def dna_extinction(item, ctype, *, wavelength_nm, coefficient):
    if wavelength_nm == 260:
        return coefficient * (1.0 + (1.0 - item.properties["integrity"]) * parameter("dna.fragment_a260_gain"))
    return coefficient


def pcr_efficiency(well, base_efficiency, susceptibility=1.0):
    inhibitor = state.concentration(well, INHIBITOR)
    return base_efficiency / (1.0 + susceptibility * inhibitor / parameter("dna.inhibitor_half_units_ul"))


def cell_counter(view):
    """Counter estimates for a sampled aliquot, expressed in cells per microlitre."""
    count = sum(view.amount(name) for name in CELL_TYPES)
    live = sum(view.amount(name) * view.property(name, "viability") for name in CELL_TYPES)
    return {"cells_per_ul": count / view.volume_ul if view.volume_ul else None,
            "viable_fraction": live / count if count else None}


CELL_COUNTER = state.Observation("cell_counter", cell_counter, reads=(state.LIQUID, *CELL_TYPES))


def _register(name, kind, unit, properties, rules, **options):
    bounds = {
        key: (0.0, 1.0) for key in properties
        if key.endswith("_fraction") or key in ("viability", "integrity", "binding_activity")
    }
    bounds |= {key: (0.0, float("inf")) for key in properties if key.endswith("_scale") or key == "freeze_thaw_count"}
    if "tm_c" in properties:
        bounds["tm_c"] = state.TEMPERATURE_RANGE_C
    state.register(state.ComponentType(name, kind, unit, properties=properties, rules=rules,
                                       property_bounds=bounds, **options))


_register(PROTEIN, "solute", "ng", {
    "aggregated_fraction": 0.0, "folded_fraction": 1.0, "binding_activity": 1.0, "intact_fraction": 1.0,
    "tm_c": parameter("protein.tm_c"), "frozen_fraction": 0.0, "freeze_thaw_count": 0.0,
    "adsorption_scale": 1.0, "degradation_scale": 1.0, "stress_scale": 1.0,
}, {"adsorption": adsorption, "pipetting": protein_pipetting, "shaking": protein_shaking,
    "exposure": protein_exposure, "extinction": protein_extinction},
    extinction_per_cm={"280": parameter("protein.extinction_280")}, description="Synthetic protein A.")

_register(CELLS, "particulate", "cells", {
    **state.component_type(state.CELLS).properties, "mobile_fraction": 1.0,
    "shear_scale": 1.0, "settling_scale": 1.0, "temperature_scale": 1.0,
}, {"pipetting": cell_pipetting, "exposure": cell_exposure, "resuspend": cell_resuspension,
    "draw": cell_draw, "growth": state.component_type(state.CELLS).rules["growth"],
    "viability_loss": state.component_type(state.CELLS).rules["viability_loss"]},
    derived_properties=state.component_type(state.CELLS).derived_properties,
    description="Synthetic adherent cell population.")

_register(DNA, "solute", "ng", {"integrity": 1.0, "adsorption_scale": 1.0, "degradation_scale": 1.0},
          {"adsorption": adsorption, "exposure": dna_exposure, "extinction": dna_extinction},
          spectrum="uv_dsDNA", description="Generic dsDNA template.")
_register(INHIBITOR, "solute", "units", {}, {}, extinction_per_cm={"230": parameter("dna.inhibitor_extinction_230")},
          description="Generic synthetic inhibitor tracer.")
_register(TURBIDITY, "solute", "units", {}, {}, extinction_per_cm={"600": parameter("cells.turbidity_extinction_600")},
          description="Generic synthetic optical fault tracer.")


def grow_cells(well, elapsed_s):
    """Use the existing culture kinetics and medium balance for the opt-in population."""
    item = well.components.get(CELLS)
    if item is None:
        return well
    medium = state.amount(well, state.MEDIUM) if well.volume_ul > well.droplet_ul else 0.0
    grown = state.time_rule(CELLS, "growth").apply(well, elapsed_s=elapsed_s, medium=medium)
    births = grown.amount(CELLS) - item.amount
    if births:
        medium -= births
        grown = state.with_amount(grown, state.MEDIUM, max(0.0, medium))
    return state.time_rule(CELLS, "viability_loss").apply(grown, elapsed_s=elapsed_s, medium=medium)


CULTURE = state.Operation("sample_type_culture", grow_cells, reads=(state.LIQUID, CELLS, state.MEDIUM),
                          changes=(CELLS, state.MEDIUM))
