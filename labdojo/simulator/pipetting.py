"""Pipetting error mechanisms (fidelity plan 3.2 item 1, stage M2): operation-level effects of one transfer.

Opt-in. ``liquid_model.transfer`` calls these functions only for a machine that carries a ``pipetting`` table
(``with_pipetting``); every existing machine lacks it and keeps its behaviour bit for bit. Each mechanism is an
exact no-op at its null parameter (no temperature difference, no excess viscosity, no foaming, no volatility,
a contact dispense), so a pipetting machine with null parameters reproduces the old transfer
(validate_pipetting.py checks both).

Mechanisms (all volumes in uL; s is the instance scatter, g a hash-derived standard normal per transfer and
purpose, so a systematic bias always carries an irregular part that a single correction factor cannot remove):

  liquid properties  viscosity mu(w, T) of glycerol-water by Cheng (2008); surface tension, vapour pressure,
                     film fraction and foaming flow per liquid type (LIQUID_TYPES, PIPETTING_PARAMETERS).
  conditioning       c in [0, c_max]: how far the tip's air cushion has equilibrated with the liquid (vapour and
                     temperature). A fresh tip has c = 0; every aspirate-dispense cycle of the same liquid
                     (pre-wetting cycles included) gives c <- c_max - (c_max - c)(1 - e_cond).
  pre-wetting        n cycles of pre_wetting_volume V_pw drawn from the source and returned: the wall film
                     f_film * max(wet_max, V_pw) forms from the source before the real draw (so the dose no
                     longer pays for it) and the cushion conditions n times.
  thermal bias       dV_T = V_ct * (T_room - T_liq) / (T_room + 273.15) * (1 - c) * (1 + s g): ideal-gas
                     contraction of the air cushion that a cold liquid cools (more liquid drawn) or a warm one
                     heats (less). Zero when T_liq = T_room or the liquid carries no temperature.
  viscous lag        deficit d = exp(-t_fill / tau) * (1 + s g), tau = tau_ref * ((mu/mu_w)^alpha - 1) /
                     ((mu_ref/mu_w)^alpha - 1), t_fill = V / Q_asp + settling_time. tau = 0 for water.
  foaming            a foaming liquid aspirated faster than its foam flow Q_f draws air: fraction
                     f_air = min(f_max, k_f (Q_asp / Q_f - 1)) * (1 + s g) of the drawn volume. The air leaves
                     the tip with the dispense and stays in the destination as a surface bubble.
  near-surface air   a draw from a well whose tip opening ends less than d_crit below the falling surface
                     entrains air: f_air = f_max * (1 - d_end / d_crit), d_crit = d_ref * sqrt(Q / Q_ref).
                     With liquid-level detection the tip follows the real surface at immersion_depth (no
                     deck offset), never below the minimum clearance.
  volatile drip      vapour expands an unconditioned cushion by V_push = V_cv * p_vap / p_atm * (1 - c) *
                     (1 - exp(-t_tip / tau_v)) * (1 + s g), t_tip = V / Q_asp + settling_time + transit; what
                     exceeds the transport air gap hangs on the orifice and a share u ~ U(0, 1) of it falls off
                     before the dispense (the rest is dispensed).
  dispense residual  a viscous liquid still drains when the plunger stops: V_res = k_res * V_out *
                     exp(-t_disp / tau), t_disp = V / Q_disp. Blowout air expels up to its own volume of it;
                     a smaller blowout is incomplete. The rest stays in the tip (film of a reused tip).
  hanging drop       a free dispense (tip opening above the final surface by more than one drop diameter)
                     ends with a drop held on the orifice: V_drop = f_HB * 2 pi r_o gamma / (rho g) (Tate's law
                     with the Harkins-Brown factor), retained u * V_drop with u ~ U(0, 1). A jet dispense
                     (jet = true) above the dripping-to-jetting Weber number We = rho v^2 d / gamma >= We_c
                     retains only k_tail of it. A contact dispense retains none.
  gas                air expelled below the liquid surface of a contact dispense (drawn air, transport air,
                     blowout air) rises; a share stays as a surface bubble (air.retained_clear, or
                     air.retained_foaming for a foaming liquid) and the rest vents. The plate reader scatters on
                     the bubble (absorbance_reader.bubble_fraction), so air under the liquid corrupts reads.
  profile mixing     under the continuous profile (liquid_model.continuous_profile) each mix cycle mixes the
                     layers within reach of the tip (bottom up to the top of the drawn slab) with the per-cycle
                     efficiency of liquid_model.mix_efficiency; layers above the reach mix with weight
                     exp(-distance / draw_zone_mm). With every layer in reach this is exactly the existing
                     amplitude decay u (1 - eta)^n.

Knobs (validate): PyLabRobot names where PLR 0.2.2 has one (STAR backend aspirate/dispense: settling_time,
pre_wetting_volume, transport_air_volume, immersion_depth, jet; LiquidHandler.aspirate/dispense:
blow_out_air_volume), plus pre_wetting_cycles (Opentrons liquid classes call it pre-wet).
"""

import hashlib
from math import exp, isfinite, pi, sqrt
import random


LIQUID_TYPES = ("water", "ethanol_80", "glycerol_50", "glycerol_buffer", "solvent_mix", "detergent_buffer",
                "storage_buffer")
SYNTHETIC = ("glycerol_buffer", "solvent_mix", "detergent_buffer", "storage_buffer")
GRAVITY = 9.80665
ATMOSPHERE_KPA = 101.325

PIPETTING_PARAMETERS = {
    # ---- liquid properties
    "liquid.viscosity_formula": {
        "value": "cheng_2008", "unit": "-", "evidence": "measured",
        "source": ("Cheng N.-S. (2008) Ind. Eng. Chem. Res. 47:3285, mu = mu_w^a mu_g^(1-a) for glycerol-water "
                   "0 to 100 % and 0 to 100 °C, fitted to the standard tables (Segur and Oberstar 1951); gives "
                   "1.005 mPa s for water and 6.0 mPa s for 50 % w/w at 20 °C"),
    },
    "liquid.water.surface_tension_mn_m": {
        "value": 72.75, "unit": "mN/m", "evidence": "measured",
        "source": "Vargaftik, Volkov and Voljak (1983) J. Phys. Chem. Ref. Data 12:817, water at 20 °C",
    },
    "liquid.water.vapour_pressure_kpa": {
        "value": 2.339, "unit": "kPa", "evidence": "measured",
        "source": "saturation pressure of water at 20 °C (IAPWS-95 tables, NIST Chemistry WebBook)",
    },
    "liquid.water.density_g_ml": {
        "value": 0.998, "unit": "g/mL", "evidence": "measured",
        "source": "water at 20 °C, standard property tables",
    },
    "liquid.glycerol_50.mass_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "liquid_model name glycerol_50 read as 50 % w/w glycerol in water",
    },
    "liquid.glycerol.surface_tension_mn_m": {
        "value": 69.0, "unit": "mN/m", "evidence": "measured",
        "source": ("Ferrari and Pastore (2008), arXiv:0812.4361, linear fit of the Dow and Morrow glycerol-water data: "
                   "sigma = 72.76 - 9.04 x mN/m at 20 °C, 68.2 mN/m at x = 0.5 w/w; 69.0 is within about 1 %"),
    },
    "liquid.glycerol.density_slope_g_ml": {
        "value": 0.26, "unit": "g/mL", "evidence": "measured",
        "source": "density of glycerol-water rises from 0.998 to 1.261 g/mL over 0 to 100 % w/w at 20 °C (standard tables), linear approximation",
    },
    "liquid.glycerol.film_fraction_at_50": {
        "value": 0.027, "unit": "1", "evidence": "measured",
        "source": "Rainin white paper: 50 % glycerol leaves 2.7 % of 200 uL in a standard tip (survey 2.2); scaled linearly with the mass fraction above water",
    },
    "liquid.ethanol_80.viscosity_mpas": {
        "value": 1.8, "unit": "mPa·s", "evidence": "measured",
        "source": ("80 % w/w ethanol-water 1.88 mPa·s near 25 °C (Langmuir 34 (2018), doi:10.1021/acs.langmuir.7b03355, "
                   "Table 1); liquid_model mu_ethanol_80_mpas, about 4 % lower"),
    },
    "liquid.solvent.surface_tension_mn_m": {
        "range": (23.0, 28.0), "unit": "mN/m", "evidence": "measured",
        "source": "ethanol-water 60 to 90 % w/w at 20 to 25 °C is 23 to 28 mN/m (Vazquez, Alvarez and Navaza 1995, J. Chem. Eng. Data 40:611)",
    },
    "liquid.solvent.vapour_pressure_kpa": {
        "range": (3.5, 5.9), "unit": "kPa", "evidence": "assumption",
        "source": "between ethanol-water mixtures and pure ethanol 5.95 kPa at 20 °C (NIST Chemistry WebBook); a synthetic solvent-like liquid of this project",
    },
    "liquid.solvent.viscosity_mpas": {
        "value": 1.8, "unit": "mPa·s", "evidence": "assumption",
        "source": "as liquid.ethanol_80.viscosity_mpas (Langmuir 2018, doi:10.1021/acs.langmuir.7b03355); a synthetic solvent-like liquid",
    },
    "liquid.solvent.film_fraction": {
        "value": 0.01, "unit": "1", "evidence": "measured",
        "source": "Rainin white paper: 50 % acetonitrile about 1 % in a standard tip (survey 2.2)",
    },
    "liquid.detergent.surface_tension_mn_m": {
        "range": (30.0, 38.0), "unit": "mN/m", "evidence": "assumption",
        "source": "order of aqueous nonionic and anionic surfactants above their critical micelle concentration (about 30 to 40 mN/m); synthetic liquid of this project",
    },
    "liquid.detergent.film_fraction": {
        "value": 0.014, "unit": "1", "evidence": "measured",
        "source": "Rainin white paper: 5 % Tween 20 about 1.4 % in a standard tip (survey 2.2)",
    },
    "liquid.detergent.foam_flow_ul_s": {
        "range": (25.0, 100.0), "unit": "µL/s", "evidence": "assumption",
        "source": "aspirate flow above which the foaming liquid draws air; no measurement (survey 2.5: bubble probability not found); calibratable gravimetrically",
    },
    # ---- cushion, conditioning, scatter
    "cushion.room_c": {
        "value": 21.0, "unit": "°C", "evidence": "assumption",
        "source": "room temperature of the reference condition (Artel 2007 warm and cold liquid study used 21 °C)",
    },
    "cushion.thermal_ul": {
        "range": (60.0, 160.0), "unit": "µL", "evidence": "assumption",
        "source": ("effective air cushion that takes the liquid temperature; ideal-gas form; magnitude set so that "
                   "a fresh 200 uL tip taking a 10 uL dose of 4 °C liquid over-delivers about 35 to 90 % before pre-wetting, the order of Artel 2007 (cold 3 °C "
                   "liquid over-delivered by 37 % at 0.2 uL in a 2 uL pipette, 1 % at full scale; warm 45 °C under-delivered 24 %)"),
    },
    "cushion.vapour_ul": {
        "range": (150.0, 400.0), "unit": "µL", "evidence": "assumption",
        "source": ("effective air cushion that a volatile liquid saturates (a fraction of the air between piston and "
                   "liquid of a 1000 uL channel with a 200 uL tip); Opentrons volatile liquid app note: vapour expands "
                   "the cushion and pushes liquid out (survey 2.6), no volume given; calibratable gravimetrically"),
    },
    "cushion.vapour_tau_s": {
        "value": 3.0, "unit": "s", "evidence": "assumption",
        "source": ("time constant of the vapour push while the liquid sits in the tip; Opentrons volatile app note: "
                   "droplets form after aspiration, mitigated by a trailing air gap and short handling (survey 2.6); calibratable"),
    },
    "time.transit_s": {
        "value": 2.0, "unit": "s", "evidence": "assumption",
        "source": "time the loaded tip spends between leaving the source and reaching the destination; not measured",
    },
    "cushion.condition_per_cycle": {
        "value": 0.45, "unit": "1", "evidence": "assumption",
        "source": ("fraction of the remaining cushion disequilibrium removed per aspirate-dispense cycle; Artel: "
                   "pre-wetting reduces but does not remove the error, at least 5 times in dry heat (survey 2.8)"),
    },
    "cushion.condition_max": {
        "value": 0.8, "unit": "1", "evidence": "measured",
        "source": ("largest share of the cushion disequilibrium that cycling removes; Artel 2007 Death Valley study: "
                   "pre-wetting a 20 uL pipette cut the 2 uL error in dry heat from 35 % to 7.4 % (about 0.8 removed; vendor press release, survey 2.8)"),
    },
    "scatter.thermal_share": {
        "value": 0.15, "unit": "1", "evidence": "assumption",
        "source": ("the thermal bias is an ideal-gas effect fixed by the handling times, so it scatters less than "
                   "the fluid mechanisms (lag, foam, drip, residual); share of the instance scatter it carries"),
    },
    "scatter": {
        "range": (0.2, 0.6), "unit": "1", "evidence": "assumption",
        "source": ("relative irregular part of every mechanism bias; Artel 2007: no one-size correction factor, the "
                   "error depends on speed and container; calibratable as the CV of repeated gravimetric transfers"),
    },
    # ---- viscous lag and residual
    "lag.tau_ref_s": {
        "value": 0.6, "unit": "s", "evidence": "assumption",
        "source": ("lag time constant of 50 % glycerol at the excess-viscosity form (liquid_model uses 0.4 s for its own "
                   "glycerol_50 rule). Pessimistic: with it the Opentrons P1000 recommendation for 90 % glycerol (165 uL/s, "
                   "10 s delay, survey 2.6) still leaves 13 % of a 300 uL draw missing; needs gravimetric calibration"),
    },
    "lag.mu_ref_mpas": {
        "value": 6.0, "unit": "mPa·s", "evidence": "measured",
        "source": "viscosity of 50 % w/w glycerol at 20 °C (Cheng 2008, standard tables), the reference of lag.tau_ref_s",
    },
    "lag.alpha": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "liquid_model alpha; survey 5.7: Opentrons recommended delays grow much slower than viscosity",
    },
    "lag.residual_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": ("share of the still-draining liquid that stays in the tip when the plunger stops; Opentrons viscous "
                   "app note recommends slow dispense and slow blowout for glycerol (survey 2.6); no volume given"),
    },
    # ---- foaming and near-surface air
    "air.foam_gain": {
        "value": 0.15, "unit": "1", "evidence": "assumption",
        "source": ("air fraction per unit of relative excess flow above the foam flow. Direction: foaming liquids need slow, "
                   "uniform piston movement (Eppendorf Lab Academy, electronic pipetting guide); the magnitude is not measured"),
    },
    "air.max_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "upper limit of the drawn air fraction; no measurement",
    },
    "air.surface_depth_ref_mm": {
        "value": 1.0, "unit": "mm", "evidence": "assumption",
        "source": ("submersion below which a draw at the reference flow entrains air; Albert 2007 and ASTM E1154 "
                   "recommend 2 to 3 mm (survey 2.4); calibratable"),
    },
    "air.surface_flow_ref_ul_s": {
        "value": 150.0, "unit": "µL/s", "evidence": "assumption",
        "source": "reference flow of air.surface_depth_ref_mm (the water liquid-class default); d_crit grows as sqrt(Q / Q_ref)",
    },
    "lld.min_clearance_mm": {
        "value": 0.5, "unit": "mm", "evidence": "assumption",
        "source": "lowest tip opening above the detected bottom while following the surface; project choice",
    },
    "air.retained_clear": {
        "value": 0.1, "unit": "1", "evidence": "assumption",
        "source": ("share of the air released below the surface of a liquid without surfactant that stays as a surface "
                   "bubble; most rises and bursts (film drainage without surfactant is fast: Atasi et al., Langmuir 36 (2020) 7749, "
                   "doi:10.1021/acs.langmuir.9b03597). Share not measured; calibratable by imaging or with the reader's bubble scatter"),
    },
    "air.retained_foaming": {
        "value": 0.6, "unit": "1", "evidence": "assumption",
        "source": ("as air.retained_clear for a foaming (surfactant) liquid, whose bubbles a surfactant film stabilises "
                   "(Marangoni elasticity slows drainage: Atasi et al., Langmuir 36 (2020) 7749); share not measured"),
    },
    # ---- dispense geometry
    "drop.orifice_outer_radius_mm": {
        "value": 0.48, "unit": "mm", "evidence": "spec",
        "source": ("outer radius of the 200 uL tip orifice wetted by a pendant drop: Opentrons Flex 200 uL Tips "
                   "Technical Data Sheet (2024), tip end outer diameter 0.96 mm"),
    },
    "drop.orifice_inner_diameter_mm": {
        "value": 0.5, "unit": "mm", "evidence": "assumption",
        "source": ("inner orifice diameter of a 200 uL tip, sets the exit velocity; not published (the Opentrons Flex "
                   "200 uL datasheet gives only the 0.96 mm outer diameter, so 0.5 mm means a 0.23 mm wall)"),
    },
    "drop.harkins_brown": {
        "value": 0.6, "unit": "1", "evidence": "measured",
        "source": "Harkins and Brown (1919) J. Am. Chem. Soc. 41:499: detached share of Tate's ideal drop is about 0.6 for these radius to drop-size ratios",
    },
    "drop.weber_jet": {
        "value": 4.0, "unit": "1", "evidence": "measured",
        "source": "dripping-to-jetting transition of a liquid leaving a small nozzle at a Weber number of order 4 (Clanet and Lasheras 1999, J. Fluid Mech. 383:307)",
    },
    "drop.jet_tail": {
        "value": 0.1, "unit": "1", "evidence": "assumption",
        "source": ("share of the pendant drop a jet break-off still leaves; the dripping-to-jetting transition is "
                   "Clanet and Lasheras (1999), J. Fluid Mech. 383:307, the remaining share is not measured"),
    },
    "time.blowout_flow_ul_s": {
        "value": 50.0, "unit": "µL/s", "evidence": "assumption",
        "source": "blowout air flow for timing only; Opentrons recommends 4 to 10 uL/s for viscous liquids (survey 2.6)",
    },
    # ---- knob limits
    "knob.settling_time_s": {
        "range": (0.0, 30.0), "unit": "s", "evidence": "assumption",
        "source": "interface limit; PyLabRobot STAR aspirate argument settling_time",
    },
    "knob.pre_wetting_cycles": {
        "range": (0, 10), "unit": "cycles", "evidence": "assumption",
        "source": "interface limit; Opentrons liquid classes pre-wet, STAR pre_wetting_volume is one cycle",
    },
    "knob.air_volume_ul": {
        "range": (0.0, 50.0), "unit": "µL", "evidence": "assumption",
        "source": "interface limit of transport_air_volume and blow_out_air_volume (M5 setting range of blow_out_air_volume)",
    },
    "knob.immersion_depth_mm": {
        "range": (0.0, 5.0), "unit": "mm", "evidence": "assumption",
        "source": "interface limit; default 2 mm from ASTM E1154 as quoted by Artel (2 to 3 mm, survey 2.4)",
    },
}

DEFAULT_IMMERSION_MM = 2.0
EXTENDED_KNOBS = ("settling_time", "pre_wetting_volume", "pre_wetting_cycles", "transport_air_volume",
                  "blow_out_air_volume", "jet", "immersion_depth")
SAMPLE_KNOBS = ("tip_material",)


def _p(name):
    entry = PIPETTING_PARAMETERS[name]
    return entry["value"] if "value" in entry else entry["range"]


def _centre(name):
    low, high = PIPETTING_PARAMETERS[name]["range"]
    return (low + high) / 2


# ---------------------------------------------------------------- machine table

def with_pipetting(machine, *, liquids=None, **overrides):
    """Copy of a liquid_model machine with the M2 mechanisms switched on.

    ``liquids`` maps synthetic liquid types to their instance properties (mass_fraction for glycerol_buffer,
    vapour_pressure_kpa and surface_tension_mn_m for solvent_mix, surface_tension_mn_m and foam_flow_ul_s for
    detergent_buffer; storage_buffer takes any of them, each absent one at its water value). The old viscous lag rule is replaced by the M2 lag, so viscous_lag_liquids is emptied."""
    table = {
        "room_c": _p("cushion.room_c"), "thermal_ul": _centre("cushion.thermal_ul"),
        "vapour_ul": _centre("cushion.vapour_ul"), "condition": _p("cushion.condition_per_cycle"),
        "condition_max": _p("cushion.condition_max"), "surface_depth_mm": _p("air.surface_depth_ref_mm"),
        "scatter": _centre("scatter"), "lld": False, "liquids": {},
    }
    table.update(overrides)
    table["liquids"] = {**table["liquids"], **(liquids or {})}
    for name in table["liquids"]:
        if name not in SYNTHETIC:
            raise ValueError(f"liquid {name!r} is not a synthetic liquid type ({', '.join(SYNTHETIC)})")
    out = dict(machine, pipetting=table, viscous_lag_liquids=())
    films = dict(machine["f_film"])
    for name in LIQUID_TYPES:
        if name not in films:
            films[name] = properties(name, None, out)["f_film"] if name in table["liquids"] or name not in SYNTHETIC else 0.0
    out["f_film"] = films
    return out


def null_pipetting(machine):
    """A pipetting machine whose every mechanism parameter is null (reduces to the old transfer)."""
    return with_pipetting(machine, thermal_ul=0.0, vapour_ul=0.0, scatter=0.0, surface_depth_mm=0.0)


def active(machine):
    return bool(machine.get("pipetting"))


# ---------------------------------------------------------------- liquid properties

def cheng_viscosity_mpas(mass_fraction, temperature_c):
    """Viscosity of glycerol-water (Cheng 2008), mPa s, for mass fraction 0 to 1 and 0 to 100 °C."""
    w, t = float(mass_fraction), float(temperature_c)
    mu_w = 1.790 * exp((-1230.0 - t) * t / (36100.0 + 360.0 * t))
    if w <= 0:
        return mu_w
    mu_g = 12100.0 * exp((-1233.0 + t) * t / (9900.0 + 70.0 * t))
    a = 0.705 - 0.0017 * t
    b = (4.9 + 0.036 * t) * a ** 2.5
    alpha = 1.0 - w + a * b * w * (1.0 - w) / (a * w + b * (1.0 - w))
    return mu_w ** alpha * mu_g ** (1.0 - alpha)


def properties(liquid, temperature_c, machine):
    """{mu, mu_w, gamma, rho, p_vap, f_film, foam_flow} of a liquid at its temperature (None: room)."""
    table = machine["pipetting"]
    t = table["room_c"] if temperature_c is None else temperature_c
    mu_w = cheng_viscosity_mpas(0.0, t)
    water = {"mu": mu_w, "mu_w": mu_w, "gamma": _p("liquid.water.surface_tension_mn_m"),
             "rho": _p("liquid.water.density_g_ml"), "p_vap": 0.0, "f_film": machine["f_film"].get("water", 0.0),
             "foam_flow": None,
             # A machine table may fix the tip's outer orifice radius (task versions that ran with another value).
             "orifice_r_mm": table.get("orifice_outer_radius_mm", _p("drop.orifice_outer_radius_mm"))}
    if liquid == "water":
        return water
    if liquid in ("glycerol_50", "glycerol_buffer"):
        w = (_p("liquid.glycerol_50.mass_fraction") if liquid == "glycerol_50"
             else table["liquids"][liquid]["mass_fraction"])
        film = (machine["f_film"].get(liquid) if liquid == "glycerol_50" else None)
        if film is None:
            film = water["f_film"] + (_p("liquid.glycerol.film_fraction_at_50") - water["f_film"]) * w / 0.5
        return water | {"mu": cheng_viscosity_mpas(w, t), "gamma": _p("liquid.glycerol.surface_tension_mn_m"),
                        "rho": water["rho"] + _p("liquid.glycerol.density_slope_g_ml") * w, "f_film": film}
    if liquid in ("ethanol_80", "solvent_mix"):
        spec = table["liquids"].get(liquid, {})
        p_vap = spec.get("vapour_pressure_kpa", _centre("liquid.solvent.vapour_pressure_kpa"))
        gamma = spec.get("surface_tension_mn_m", _centre("liquid.solvent.surface_tension_mn_m"))
        film = machine["f_film"].get(liquid) if liquid == "ethanol_80" else _p("liquid.solvent.film_fraction")
        mu = _p("liquid.ethanol_80.viscosity_mpas") if liquid == "ethanol_80" else _p("liquid.solvent.viscosity_mpas")
        return water | {"mu": mu, "gamma": gamma, "rho": 0.86, "p_vap": p_vap, "f_film": film}
    if liquid == "detergent_buffer":
        spec = table["liquids"][liquid]
        return water | {"gamma": spec["surface_tension_mn_m"], "f_film": _p("liquid.detergent.film_fraction"),
                        "foam_flow": spec["foam_flow_ul_s"]}
    if liquid == "storage_buffer":
        # A buffer that may hold glycerol, a volatile solvent and a surfactant at once. Each film excess over
        # water adds; the lowest surface tension wins; viscosity and density follow the glycerol fraction.
        spec = table["liquids"][liquid]
        w = spec.get("mass_fraction", 0.0)
        film = water["f_film"] + (_p("liquid.glycerol.film_fraction_at_50") - water["f_film"]) * w / 0.5
        gamma = water["gamma"] if not w else _p("liquid.glycerol.surface_tension_mn_m")
        if spec.get("vapour_pressure_kpa"):
            film += _p("liquid.solvent.film_fraction") - water["f_film"]
        if spec.get("foam_flow_ul_s") is not None:
            film += _p("liquid.detergent.film_fraction") - water["f_film"]
        gamma = min(gamma, spec.get("surface_tension_mn_m", gamma))
        return water | {"mu": cheng_viscosity_mpas(w, t), "gamma": gamma,
                        "rho": water["rho"] + _p("liquid.glycerol.density_slope_g_ml") * w,
                        "p_vap": spec.get("vapour_pressure_kpa", 0.0), "f_film": film,
                        "foam_flow": spec.get("foam_flow_ul_s")}
    raise ValueError(f"liquid must be one of {', '.join(LIQUID_TYPES)}")


# ---------------------------------------------------------------- knobs

def _real(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return float(value)


def validate(transfer, knobs, *, sensor, tip_capacity_ul):
    """The M2 knobs of one transfer dict (defaults: no pre-wet, no air, the preset delay, no jet)."""
    settle = transfer.get("settling_time", knobs["delay_s"])
    out = {"settling_time": _real(settle, "settling_time", *_p("knob.settling_time_s"))}
    volume = _real(transfer.get("pre_wetting_volume", 0.0), "pre_wetting_volume", 0.0, tip_capacity_ul)
    cycles = transfer.get("pre_wetting_cycles", 1 if volume > 0 else 0)
    low, high = _p("knob.pre_wetting_cycles")
    if isinstance(cycles, bool) or not isinstance(cycles, int) or not low <= cycles <= high:
        raise ValueError(f"pre_wetting_cycles must be an integer from {low} to {high}")
    if cycles and volume <= 0:
        raise ValueError("pre_wetting_cycles needs pre_wetting_volume > 0")
    out["pre_wetting_volume"], out["pre_wetting_cycles"] = (volume, cycles) if cycles else (0.0, 0)
    for name in ("transport_air_volume", "blow_out_air_volume"):
        out[name] = _real(transfer.get(name, 0.0), name, *_p("knob.air_volume_ul"))
    jet = transfer.get("jet", False)
    if not isinstance(jet, bool):
        raise ValueError("jet must be a boolean")
    out["jet"] = jet
    if "tip_material" in transfer:
        material = transfer["tip_material"]
        if material not in ("standard", "low_binding") or knobs["tip"] != "new":
            raise ValueError("tip_material must be standard or low_binding and requires a new tip")
        out["tip_material"] = material
    lld = transfer.get("lld", False)
    if lld and not sensor:
        raise ValueError("Liquid-level detection is disabled in this simulation profile; lld must be false")
    out["lld"] = bool(lld)
    if "immersion_depth" in transfer and not lld:
        raise ValueError("immersion_depth needs lld: true")
    out["immersion_depth"] = _real(transfer.get("immersion_depth", DEFAULT_IMMERSION_MM), "immersion_depth",
                                   *_p("knob.immersion_depth_mm"))
    return out


# ---------------------------------------------------------------- noise

def gauss(seed, event_key, purpose):
    digest = hashlib.sha256(repr((int(seed), event_key, "pipetting", str(purpose))).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big")).gauss(0.0, 1.0)


def uniform(seed, event_key, purpose):
    digest = hashlib.sha256(repr((int(seed), event_key, "pipetting", str(purpose))).encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big")).random()


def scattered(value, machine, event_key, purpose, share=1.0):
    """value * (1 + share s g), never changing sign; exactly value when s = 0 or value = 0."""
    s = machine["pipetting"]["scatter"] * share
    if not value or not s:
        return value
    return value * max(0.0, 1.0 + s * gauss(machine["seed"], event_key, purpose))


# ---------------------------------------------------------------- mechanisms

def conditioned(c, cycles, machine):
    """Cushion conditioning after `cycles` more aspirate-dispense cycles of the same liquid."""
    e, top = machine["pipetting"]["condition"], machine["pipetting"]["condition_max"]
    return max(c, top - (top - c) * (1.0 - e) ** cycles) if cycles else c


def thermal_bias_ul(temperature_c, c, machine, event_key):
    """Extra liquid drawn because the liquid cools (positive) or heats (negative) the air cushion."""
    table = machine["pipetting"]
    if temperature_c is None or temperature_c == table["room_c"] or not table["thermal_ul"] or c >= 1.0:
        return 0.0
    bias = table["thermal_ul"] * (table["room_c"] - temperature_c) / (table["room_c"] + 273.15) * (1.0 - c)
    return scattered(bias, machine, event_key, "thermal", _p("scatter.thermal_share"))


def lag_tau_s(props):
    """Excess-viscosity lag time constant (0 for water)."""
    ratio = props["mu"] / props["mu_w"]
    if ratio <= 1.0:
        return 0.0
    alpha = _p("lag.alpha")
    return _p("lag.tau_ref_s") * (ratio ** alpha - 1.0) / ((_p("lag.mu_ref_mpas") / props["mu_w"]) ** alpha - 1.0)


def lag_deficit(volume_ul, flow_ul_s, settling_s, props, machine, event_key):
    """Fraction of the commanded draw still missing when the channel leaves the liquid."""
    tau = lag_tau_s(props)
    if tau <= 0:
        return 0.0
    deficit = exp(-(volume_ul / flow_ul_s + settling_s) / tau)
    return min(1.0, scattered(deficit, machine, event_key, "lag"))


def foam_air_fraction(flow_ul_s, props, machine, event_key):
    q = props["foam_flow"]
    if q is None or flow_ul_s <= q:
        return 0.0
    fraction = min(_p("air.max_fraction"), _p("air.foam_gain") * (flow_ul_s / q - 1.0))
    return min(_p("air.max_fraction"), scattered(fraction, machine, event_key, "foam"))


def surface_air_fraction(depth_end_mm, flow_ul_s, machine):
    """Air share of a draw whose tip ends depth_end_mm below the surface (negative: above it)."""
    d_crit = machine["pipetting"]["surface_depth_mm"] * sqrt(flow_ul_s / _p("air.surface_flow_ref_ul_s"))
    if d_crit <= 0 or depth_end_mm >= d_crit:
        return 0.0
    return _p("air.max_fraction") * min(1.0, (d_crit - depth_end_mm) / d_crit)


def drip_ul(held_ul, props, c, air_gap_ul, tip_time_s, machine, event_key):
    """Volatile liquid pushed out of the tip before the dispense (tip_time_s: time the liquid spends in the tip)."""
    table = machine["pipetting"]
    if not props["p_vap"] or not table["vapour_ul"] or c >= 1.0 or held_ul <= 0:
        return 0.0
    saturation = 1.0 - exp(-(tip_time_s + _p("time.transit_s")) / _p("cushion.vapour_tau_s"))
    push = scattered(table["vapour_ul"] * props["p_vap"] / ATMOSPHERE_KPA * (1.0 - c) * saturation,
                     machine, event_key, "drip")
    # The pushed liquid hangs on the orifice as a growing drop that may or may not fall before the dispense:
    # the lost share of what the air gap does not hold back is uniform on [0, 1] per transfer.
    excess = max(0.0, push - air_gap_ul)
    return min(held_ul, excess * uniform(machine["seed"], event_key, "drip_fall")) if excess else 0.0


def residual_ul(out_ul, flow_ul_s, props, machine, event_key):
    tau = lag_tau_s(props)
    if tau <= 0 or out_ul <= 0:
        return 0.0
    value = _p("lag.residual_fraction") * out_ul * exp(-(out_ul / flow_ul_s) / tau)
    return min(out_ul, scattered(value, machine, event_key, "residual"))


def retained_gas_ul(air_ul, props):
    """Air released below the surface that stays in the well as a bubble."""
    if air_ul <= 0:
        return 0.0
    share = _p("air.retained_foaming") if props["foam_flow"] is not None else _p("air.retained_clear")
    return air_ul * share


def drop_volume_ul(props):
    """Tate's law with the Harkins-Brown factor: the largest drop the orifice holds (uL)."""
    r = props.get("orifice_r_mm", _p("drop.orifice_outer_radius_mm")) * 1e-3
    volume_m3 = _p("drop.harkins_brown") * 2.0 * pi * r * props["gamma"] * 1e-3 / (props["rho"] * 1e3 * GRAVITY)
    return volume_m3 * 1e9


def drop_diameter_mm(props):
    return (6.0 * drop_volume_ul(props) / pi) ** (1.0 / 3.0)


def weber(flow_ul_s, props):
    d = _p("drop.orifice_inner_diameter_mm") * 1e-3
    velocity = flow_ul_s * 1e-9 / (pi * d * d / 4.0)
    return props["rho"] * 1e3 * velocity ** 2 * d / (props["gamma"] * 1e-3)


def hanging_drop_ul(out_ul, z_tip_mm, level_after_mm, flow_ul_s, jet, props, machine, event_key):
    """(retained uL, mode) of a dispense: 'contact' when the growing drop reaches the liquid or the bottom."""
    if z_tip_mm <= level_after_mm + drop_diameter_mm(props) or out_ul <= 0:
        return 0.0, "contact"
    drop = drop_volume_ul(props) * uniform(machine["seed"], event_key, "hanging_drop")
    if jet and weber(flow_ul_s, props) >= _p("drop.weber_jet"):
        return min(out_ul, drop * _p("drop.jet_tail")), "jet"
    return min(out_ul, drop), "free"


# ---------------------------------------------------------------- profile mixing

def profile_mix(strata, u, z_mix_mm, mix_ul, eta, reps, volume_ul, area_mm2, draw_zone_mm):
    """(strata, u) after `reps` mix cycles at z_mix with per-cycle efficiency eta.

    Layers within reach (bottom up to the top of the drawn slab) mix with eta; layers above with
    eta * exp(-distance / draw_zone_mm). Equal-volume layers, so the mean deviation stays zero (dye and
    every solute are conserved). With every layer in reach: (strata, u (1 - eta)^reps), the old rule."""
    if reps <= 0 or u <= 0 or not strata:
        return strata, u * (1.0 - eta) ** reps if reps > 0 else u
    layers = len(strata)
    height = volume_ul / area_mm2
    thickness = min(height, max(mix_ul / area_mm2, draw_zone_mm))
    low = min(max(z_mix_mm - thickness / 2.0, 0.0), height - thickness)
    top = low + thickness
    weights = []
    for index in range(layers):
        centre = (index + 0.5) * height / layers
        weights.append(1.0 if centre <= top else exp(-(centre - top) / draw_zone_mm) if draw_zone_mm > 0 else 0.0)
    if all(w == 1.0 for w in weights):
        return strata, u * (1.0 - eta) ** reps
    deviation = [u * s for s in strata]
    total_w = sum(weights)
    for _ in range(reps):
        mean = sum(w * d for w, d in zip(weights, deviation)) / total_w
        deviation = [d * (1.0 - eta * w) + eta * w * mean for w, d in zip(weights, deviation)]
    old_peak = max(abs(s) for s in strata)
    peak = max(abs(d) for d in deviation)
    if peak <= 0 or old_peak <= 0:
        return (), 0.0
    new_u = peak / old_peak
    return tuple(d / new_u for d in deviation), new_u


__all__ = [
    "EXTENDED_KNOBS", "LIQUID_TYPES", "PIPETTING_PARAMETERS", "SYNTHETIC", "active", "cheng_viscosity_mpas",
    "conditioned", "drip_ul", "drop_diameter_mm", "drop_volume_ul", "foam_air_fraction", "hanging_drop_ul",
    "lag_deficit", "lag_tau_s", "null_pipetting", "profile_mix", "properties", "residual_ul", "scattered",
    "surface_air_fraction", "thermal_bias_ul", "validate", "weber", "with_pipetting",
]
