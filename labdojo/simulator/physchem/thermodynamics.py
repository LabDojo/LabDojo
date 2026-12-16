"""Batch 4 physchem stations: vapour pressure, GAB sorption, climate degradation, and thermal models."""

from dataclasses import replace
from math import exp, log

from labdojo.simulator import sample_state
from labdojo.simulator.physchem.constants import (
    CHAR, DECOMP, DECOMPOSING, DEGRADANT, EXCIPIENT, EXCIPIENT_DECOMP_SHIFT_C,
    FORMS, FORM_I, HEADSPACE, ICE, MASS_COMPONENTS, MATERIALS, PARAMETERS,
    R_GAS, SOLIDS, SOLVENT, VOLATILE_FRACTION, WATER, WATER_IN_VOLATILES,
    WATER_MOLAR_MASS_KG_MOL,
)


# ---------------------------------------------------------------- shared physics

def saturation_pressure_pa(temperature_c):
    """IAPWS SR1-86 saturation vapour pressure over liquid water."""
    temperature_k = temperature_c + 273.15
    tau = 1 - temperature_k / 647.096
    return 22.064e6 * exp(647.096 / temperature_k * sum(
        a * tau ** b for a, b in zip([-7.85951783, 1.84408259, -11.7866497, 22.6807411, -15.9618719, 1.80122502],
                                     [1, 1.5, 3, 3.5, 4, 7.5])))


def ice_vapour_pressure_pa(temperature_k):
    """Vapour pressure over hexagonal ice, Murphy and Koop (2005) eq. 7."""
    return exp(9.550426 - 5723.265 / temperature_k + 3.53068 * log(temperature_k) - 0.00728332 * temperature_k)


def vapour_density_mg_ml(temperature_c, relative_humidity):
    return saturation_pressure_pa(temperature_c) * relative_humidity * WATER_MOLAR_MASS_KG_MOL / (
        R_GAS * (temperature_c + 273.15))


def gab_uptake(component, aw):
    """Equilibrium water (g per g dry solid) of one component at water activity aw (GAB isotherm)."""
    g = MATERIALS[component]["gab"]
    ka = g["k"] * min(max(aw, 0.0), 0.999)
    return g["m0"] * g["c"] * ka / ((1 - ka) * (1 - ka + g["c"] * ka))


def _solid_masses(well):
    return {name: well.amount(name) for name in SOLIDS if well.amount(name) > 0}


def equilibrium_water(well, aw):
    return sum(mass * gab_uptake(name, aw) for name, mass in _solid_masses(well).items())


def water_activity(well):
    """Water activity of a solid sample from its water content (inverse of the mixture isotherm)."""
    water = well.amount(WATER)
    if water <= 0 or not _solid_masses(well):
        return 0.0
    low, high = 0.0, 0.999
    if equilibrium_water(well, high) <= water:
        return high
    for _ in range(60):
        middle = (low + high) / 2
        if equilibrium_water(well, middle) < water:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def particle_size_um(well):
    total = sum(well.amount(name) for name in FORMS)
    if total <= 0:
        return PARAMETERS["material.particle_size_um.default"]["value"]
    return sum(well.amount(name) * well.property(name, "particle_size_um") for name in FORMS) / total


def sorption_tau_s(well):
    """Mass-weighted sorption time constant, scaled with the square of the particle size (diffusion, Crank)."""
    masses = _solid_masses(well)
    total = sum(masses.values())
    if total <= 0:
        return MATERIALS[FORM_I]["tau_s"]
    tau = sum(mass * MATERIALS[name]["tau_s"] for name, mass in masses.items()) / total
    return tau * (particle_size_um(well) / 50.0) ** 2


def degradation_rate_per_s(component, temperature_c, aw):
    props = MATERIALS[component]
    k = props["k_ref_per_day"] / 86400.0
    return k * exp(-props["ea_kj"] * 1e3 / R_GAS * (1 / (temperature_c + 273.15) - 1 / 298.15)) * exp(
        props["b_per_rh"] * (100.0 * aw - 60.0))


def _with(well, **amounts):
    parts = dict(well.components)
    for name, value in amounts.items():
        if name in parts:
            parts[name] = replace(parts[name], amount=max(0.0, value))
        elif value > 0:
            parts[name] = sample_state.state(name, value)
    return replace(well, components=sample_state.components(parts))


def _climate(well, *, duration_s, temperature_c, relative_humidity, open_):
    if duration_s <= 0 or well.volume_ul > 0 or well.amount(ICE) > 0 or not _solid_masses(well):
        return well
    aw = water_activity(well)
    changes = {}
    lost = 0.0
    for name in FORMS:
        mass = well.amount(name)
        if mass > 0:
            kept = mass * exp(-degradation_rate_per_s(name, temperature_c, aw) * duration_s)
            changes[name], lost = kept, lost + mass - kept
    if lost:
        changes[DEGRADANT] = well.amount(DEGRADANT) + lost
    if open_:
        target = equilibrium_water(well, relative_humidity)
        water = well.amount(WATER)
        changes[WATER] = target + (water - target) * exp(-duration_s / sorption_tau_s(well))
    return _with(well, **changes)


CLIMATE = sample_state.Operation("climate_exposure", _climate, reads=SOLIDS + (WATER, ICE, sample_state.LIQUID),
                                 changes=FORMS + (DEGRADANT, WATER))


def climate_step(well, duration_s, temperature_c, relative_humidity, open_=True):
    """Exposure of a solid sample for duration_s at constant air temperature and humidity.

    Water approaches the GAB equilibrium of the air with the sample's sorption time constant (open containers
    only); compound A converts to degradant C with the humidity-corrected Arrhenius rate at the water activity of
    the sample at the start of the interval. Solutions and frozen samples are not changed."""
    return CLIMATE.apply(well, duration_s=duration_s, temperature_c=temperature_c,
                         relative_humidity=relative_humidity, open_=open_)


def arrhenius_rate(process, temperature_c, shift_c=0.0):
    props = DECOMP[process]
    t = temperature_c + 273.15 - shift_c
    return props["rate_ref_per_s"] * exp(-props["ea_kj"] * 1e3 / R_GAS * (1 / t - 1 / (props["t_ref_c"] + 273.15)))


def heat_step(well, duration_s, temperature_c, *, oxidising=False, flow_lag_s=0.0):
    """(well, evolved) after heating a solid for duration_s at temperature_c (TGA, KF oven, MP70).

    Sorbed water, lattice solvent and headspace water leave; compound A, B, C and the bulking agent decompose
    first-order into volatiles (a fraction of them water) and char; char burns in air. evolved maps
    water / solvent / volatiles / char_burnt to mg left the sample."""
    if duration_s <= 0:
        return well, {}
    tau_scale = MATERIALS[FORM_I]["tau_s"] / sorption_tau_s(well) if _solid_masses(well) else 1.0

    def survive(rate):
        rate = rate / (1 + rate * flow_lag_s)
        return exp(-rate * duration_s)

    changes, evolved = {}, {}
    water_kept = well.amount(WATER) * survive(arrhenius_rate("water_release", temperature_c) * tau_scale)
    evolved["water"] = well.amount(WATER) - water_kept + well.amount(HEADSPACE)
    solvent_kept = well.amount(SOLVENT) * survive(arrhenius_rate("solvent_release", temperature_c))
    evolved["solvent"] = well.amount(SOLVENT) - solvent_kept
    char = well.amount(CHAR)
    volatiles = 0.0
    for name in DECOMPOSING:
        mass = well.amount(name)
        if mass <= 0:
            continue
        kept = mass * survive(arrhenius_rate("decomposition", temperature_c,
                                             EXCIPIENT_DECOMP_SHIFT_C if name == EXCIPIENT else 0.0))
        changes[name] = kept
        volatiles += (mass - kept) * VOLATILE_FRACTION
        char += (mass - kept) * (1 - VOLATILE_FRACTION)
    evolved["decomposition_water"] = volatiles * WATER_IN_VOLATILES
    evolved["volatiles"] = volatiles * (1 - WATER_IN_VOLATILES)
    if oxidising and char > 0:
        burnt = char * (1 - survive(arrhenius_rate("char_oxidation", temperature_c)))
        evolved["char_burnt"], char = burnt, char - burnt
    changes.update({WATER: water_kept, SOLVENT: solvent_kept, CHAR: char, HEADSPACE: 0.0})
    return _with(well, **changes), evolved


HEATING = sample_state.Operation("heating", lambda well, **kw: heat_step(well, **kw)[0],
                                 reads=DECOMPOSING + (WATER, SOLVENT, CHAR, HEADSPACE),
                                 changes=DECOMPOSING + (WATER, SOLVENT, CHAR, HEADSPACE))


def heat(well, duration_s, temperature_c, *, oxidising=False, flow_lag_s=0.0):
    out, evolved = heat_step(well, duration_s, temperature_c, oxidising=oxidising, flow_lag_s=flow_lag_s)
    HEATING.apply(well, duration_s=duration_s, temperature_c=temperature_c, oxidising=oxidising, flow_lag_s=flow_lag_s)
    return out, evolved


def solid_mass_mg(well):
    return sum(well.amount(name) for name in MASS_COMPONENTS)


def compound_moles_mmol(well, names=FORMS):
    return sum(well.amount(name) / MATERIALS[name]["mw"] for name in names)
