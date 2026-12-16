"""合成仿真的参数登记、组分、溶剂、反应动力学和时钟。

溶剂数据来源见 synthesis_devices 中的 ChemLab-Assets 数据集版本及路径。
"""

from dataclasses import replace
from math import exp, floor
import sys

from labdojo.simulator import analytical_devices  # noqa: F401, registers the shared small molecules
from labdojo.simulator import device_commands as dc
from labdojo.simulator import labware as _labware
from labdojo.simulator import physchem_devices as pc
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state


_FACADE_MODULE = "labdojo.simulator.synthesis_devices"


def _resolve_facade(name, fallback):
    """Read the current facade binding without loading it or changing local bindings."""
    facade = sys.modules.get(_FACADE_MODULE)
    return getattr(facade, name, fallback) if facade is not None else fallback


DATASET_REVISION = "3b67020dcccb22e60be3235f32b39d03da5959ab"
R_GAS = 8.314462618
ATM_BAR = 1.01325

spec, public_spec, check = pc.spec, pc.public_spec, pc.check


# ---------------------------------------------------------------- SiLA 2 errors of the stations

STATION_ERRORS = dict(pc.STATION_ERRORS)
STATION_ERRORS["PressureLimitExceeded"] = ("The method would exceed the pressure limit of the pump, cartridge or column "
                                           "at the set flow; lower the flow or the back pressure.")
OFFICIAL_STATION_ERRORS = {
    "CoverOpen": "The microwave cavity cover is open; call close_cover before starting an experiment.",
    "CoverLocked": "The microwave cavity cover is safety-interlocked above 50 °C or 1.2 bar; run vent_cavity first.",
    "TemperatureUnsafe": "The vessel or heating zone exceeds 50 °C; call cool_down before unloading.",
}


class SynthesisError(dc.DefinedExecutionError):
    """DefinedExecutionError with an identifier of STATION_ERRORS."""

    def __init__(self, error_id, message, fix=None, job=None, *, official=False):
        if error_id not in STATION_ERRORS and not (official and error_id in OFFICIAL_STATION_ERRORS):
            raise AssertionError(f"undeclared station error id {error_id}")
        dc.SilaError.__init__(self, message, error_id=error_id, fix=fix)
        self.job = job


# ---------------------------------------------------------------- evidence table (parameter_registry.py reads it)

PARAMETERS = {}


def _register(name, *, unit, evidence, source, affects, value=None, range=None, choices=None):
    entry = {"unit": unit, "evidence": evidence, "source": source, "affects": affects}
    if range is not None:
        entry["range"] = tuple(range)
    elif choices is not None:
        entry["choices"] = tuple(choices)
    else:
        entry["value"] = value
    PARAMETERS[name] = entry
    return entry.get("value", entry.get("range", entry.get("choices")))


SYNTHETIC = ("synthetic chemistry of this project (compound A + reagent R); a self-consistent assumption with no "
             "calibration; replaceable by measured kinetics of a real reaction")
LIBRARY = (f"ChemLab-Assets dataset {DATASET_REVISION[:8]} assets/reactions/antonpaar_monowave400_thermophysical_library/"
           "templates.json (NIST Chemistry WebBook Antoine fits and Cp, PubChem/HSDB densities, dielectric loss at "
           "2450 MHz as tabulated by CEM)")


# ---------------------------------------------------------------- components of the shared sample state

A, R, AB, S = "compound_A", "reagent_R", "product_AB", "side_product_S"
SMALL = (A, R, AB, S)
for _name in SMALL:
    _ctype = sample_state.component_type(_name)  # registered by analytical_devices (nmol small molecules)
    if _ctype.unit != "nmol" or "monoisotopic_mass_da" not in _ctype.properties:
        raise ValueError(f"{_name} must be the nmol small molecule of analytical_devices")

MAX_LENGTH = 60
RESIN, PEPTIDE_SIDE, SUPPORT = "peptide_resin", "peptide_side", "oligo_support"
RESIDUE_DA, UNIT_DA, WATER_DA = 110.0, 308.0, 18.02


def peptide(k):
    return f"peptide_X{k}"


def oligo(k, capped=False):
    return f"oligo_N{k}" + ("_capped" if capped else "")


PEPTIDES = tuple(peptide(k) for k in range(MAX_LENGTH + 1))
OLIGOS = tuple(oligo(k) for k in range(1, MAX_LENGTH + 1))
CAPPED = tuple(oligo(k, True) for k in range(1, MAX_LENGTH))


def _ensure(name, unit, description, properties=None):
    if name in sample_state.REGISTRY:
        existing = sample_state.component_type(name)
        if existing.unit != unit:
            raise ValueError(f"component {name} is registered with another unit")
        return
    sample_state.register(sample_state.ComponentType(name, "solute", unit, properties=properties or {},
                                                     description=description))


_ensure(RESIN, "mg", "synthetic solid-phase resin (polymer support) of the peptide synthesizer, mg")
_ensure(SUPPORT, "mg", "synthetic solid support of the oligomer synthesizer, mg")
_ensure(PEPTIDE_SIDE, "nmol", "resin-bound peptide chains lost to a generic high-temperature side reaction, nmol")
for _k in range(MAX_LENGTH + 1):
    _ensure(peptide(_k), "nmol", f"resin-bound generic peptide of {_k} neutral residues X (X0: free linker sites), nmol",
            {"residues": float(_k), "molar_mass_g_mol": WATER_DA + RESIDUE_DA * _k})
for _k in range(1, MAX_LENGTH + 1):
    _ensure(oligo(_k), "nmol", f"support-bound generic oligomer of {_k} neutral units N, nmol",
            {"units": float(_k), "molar_mass_g_mol": UNIT_DA * _k})
    if _k < MAX_LENGTH:
        _ensure(oligo(_k, True), "nmol", f"capped truncation of {_k} units of the generic oligomer, nmol",
                {"units": float(_k), "molar_mass_g_mol": UNIT_DA * _k + 42.0})
_register("peptide.residue_mass", value=RESIDUE_DA, unit="g/mol", evidence="assumption",
          source="mean residue mass of a generic peptide residue (order of magnitude of natural residues); the "
                 "neutral residue X has no real identity", affects="多肽各长度物种的摩尔质量")
_register("oligo.unit_mass", value=UNIT_DA, unit="g/mol", evidence="assumption",
          source="mean mass of one generic oligomer unit (order of magnitude of nucleotide residues); the neutral "
                 "unit N has no real identity", affects="寡聚物各长度物种的摩尔质量")


# ---------------------------------------------------------------- solvents (public labels, not components)

def _solvent(mw, cp, density, loss, eps0, viscosity, cutoff, fits):
    return {"molar_mass_g_mol": mw, "cp_j_kg_k": cp, "density_kg_m3": density, "dielectric_loss": loss,
            "eps0_silica": eps0, "viscosity_mpa_s": viscosity, "uv_cutoff_nm": cutoff, "antoine": fits}


# Antoine fits: (A, B, C, Tmin K, Tmax K) of log10(P/bar) = A - B / (T + C), NIST via the dataset library.
SOLVENTS = {
    "water": _solvent(18.015, 4184.0, 997.0, 9.889, 1.10, 0.89, 190.0,
                      ((4.6543, 1435.264, -64.848, 255.9, 373.0), (3.55959, 643.748, -198.043, 379.0, 573.0))),
    "ethanol": _solvent(46.07, 2439.8, 789.3, 22.866, 0.88, 1.07, 210.0,
                        ((5.24677, 1598.673, -46.424, 292.77, 366.63), (4.92531, 1432.526, -61.819, 364.8, 513.91))),
    "methanol": _solvent(32.042, 2481.1, 786.6, 21.483, 0.95, 0.54, 205.0,
                         ((5.20409, 1581.341, -33.5, 288.1, 356.83), (5.15853, 1569.613, -34.846, 353.5, 512.63))),
    "acetonitrile": _solvent(41.05, 2233.6, 787.4, 2.325, 0.65, 0.34, 190.0, ((4.27873, 1355.374, -37.853, 288.3, 362.3),)),
    "acetone": _solvent(58.08, 2160.0, 784.5, 1.118, 0.56, 0.31, 330.0, ((4.42448, 1312.253, -32.445, 259.16, 507.6),)),
    "dmso": _solvent(78.14, 1911.8, 1100.0, 37.125, None, 1.99, 268.0,
                     ((5.23039, 2239.161, -29.215, 293.0, 323.0), (4.49107, 1807.002, -60.995, 325.49, 442.09))),
    "toluene": _solvent(92.14, 1704.9, 862.3, 0.096, 0.29, 0.56, 284.0,
                        ((4.07827, 1343.943, -53.773, 308.52, 384.66), (4.54436, 1738.123, 0.394, 420.0, 573.15))),
    "ethyl_acetate": _solvent(88.11, 1917.4, 900.3, 0.354, 0.58, 0.43, 256.0, ((4.22809, 1245.702, -55.189, 288.73, 348.98),)),
    "heptane": _solvent(100.2, 2241.9, 679.5, None, 0.01, 0.39, 200.0,
                        ((4.084941516206583, 1301.503834765349, -52.533203125, 288.15, 493.15),)),
    "hexane": _solvent(86.18, 2270.0, 660.6, 0.038, 0.01, 0.30, 195.0, ((4.00266, 1171.53, -48.784, 286.18, 342.69),)),
    "dichloromethane": _solvent(84.93, 1204.5, 1326.0, 0.382, 0.42, 0.41, 233.0,
                                ((4.53691, 1327.016, -20.474, 233.0, 313.0),)),
    "propan_2_ol": _solvent(60.1, 2682.2, 785.0, 14.622, 0.82, 2.0, 205.0,
                            ((5.536447751559992, 1747.7080188414745, -39.404541015625, 298.15, 362.41),
                             (4.57795, 1221.423, -87.474, 395.1, 508.24))),
}
_register("solvent.table", value={name: {k: v for k, v in props.items() if k != "antoine"} for name, props in SOLVENTS.items()},
          unit="g/mol, J/(kg K), kg/m3, 1, 1, mPa s, nm", evidence="measured",
          source=LIBRARY + "; simulation settings for eps0 on silica (Snyder eps0 as the "
                 "Selekt manual cites Lange's Handbook); viscosity and UV cutoff from standard solvent property tables "
                 "(order of magnitude, not checked per lot); DMSO, DCM and 2-propanol densities from standard tables",
          affects="微波吸收、热容、蒸气压、正相洗脱强度、粘度与压降、溶剂紫外背景")
_register("solvent.antoine_bar_k", value={name: props["antoine"] for name, props in SOLVENTS.items()}, unit="bar, K",
          evidence="measured", source=LIBRARY + "; outside every fit the nearest fit is extrapolated",
          affects="密封微波瓶压力、流动反应器背压下的沸腾判定")
MW_EFFICIENCY_SCALE = _register("monowave.absorption_scale", value=30.0, unit="1", evidence="assumption",
                                source="absorbed fraction eta = eps'' / (eps'' + 30) of the dielectric loss at 2450 MHz; "
                                       "the simulation takes eta as an input in 0.01 to 1 (example 0.5 for ethanol)",
                                affects="溶剂吸收微波的比例：低损耗溶剂升温慢")
MW_POWER_DENSITY = _register("monowave.max_absorbed_w_per_ml", value=30.0, unit="W/mL", evidence="assumption",
                             source="largest power a small sample couples from the single-mode field (order of "
                                    "magnitude; heating of a few mL to 150 °C takes some tens of seconds)",
                             affects="小体积样品的升温上限")


def vapour_pressure_bar(solvent, temperature_c):
    t = temperature_c + 273.15
    fits = SOLVENTS[solvent]["antoine"]
    fit = next((f for f in fits if f[3] <= t <= f[4]), None)
    if fit is None:
        fit = min(fits, key=lambda f: min(abs(t - f[3]), abs(t - f[4])))
    a, b, c = fit[:3]
    return 10 ** (a - b / (t + c))


def solvent_range_c(solvent):
    fits = SOLVENTS[solvent]["antoine"]
    return min(f[3] for f in fits) - 273.15, max(f[4] for f in fits) - 273.15


def dominant(solvent):
    """Main solvent of a label {name: volume fraction} (ties by name)."""
    return max(sorted(solvent), key=lambda name: solvent[name]) if solvent else None


def mix_solvents(parts):
    """Volume-weighted solvent label of [(volume_ul, label)]."""
    total, out = 0.0, {}
    for volume, label in parts:
        for name, share in (label or {}).items():
            out[name] = out.get(name, 0.0) + volume * share
        total += volume if label else 0.0
    return {name: round(value / total, 6) for name, value in sorted(out.items()) if value > 0} if total > 0 else {}


# ---------------------------------------------------------------- reaction kinetics (hidden truth)

REACTION = {"t_ref_c": 150.0, "k1_m_s": 0.03, "ea1_kj": 85.0, "k2_ratio": 0.05, "ea2_kj": 110.0,
            "k3_per_s": 1.0e-5, "ea3_kj": 140.0}
for _key, _value in REACTION.items():
    _register(f"reaction.{_key}", value=_value, unit={"t_ref_c": "°C", "k1_m_s": "1/(M s)", "ea1_kj": "kJ/mol",
                                                     "k2_ratio": "1", "ea2_kj": "kJ/mol", "k3_per_s": "1/s",
                                                     "ea3_kj": "kJ/mol"}[_key],
              evidence="assumption", source=SYNTHETIC + "; second-order Arrhenius kinetics (IUPAC Gold Book, rate law "
                                                        "and Arrhenius equation)",
              affects={"t_ref_c": "速率常数的参考温度", "k1_m_s": "A + R → AB 的二级速率常数（150 °C）",
                       "ea1_kj": "主反应活化能", "k2_ratio": "副反应 A + R → S 与主反应之比（150 °C）",
                       "ea2_kj": "副反应活化能（更高：高温选择性变差）", "k3_per_s": "AB → S 异构化（150 °C）",
                       "ea3_kj": "异构化活化能（高温长时间过度反应）"}[_key])


def rate_constants(temperature_c):
    """(k1, k2 in 1/(M s); k3 in 1/s) at temperature_c."""
    inv = 1 / (temperature_c + 273.15) - 1 / (REACTION["t_ref_c"] + 273.15)
    k1 = REACTION["k1_m_s"] * _resolve_facade("exp", exp)(-REACTION["ea1_kj"] * 1e3 / R_GAS * inv)
    k2 = REACTION["k1_m_s"] * REACTION["k2_ratio"] * _resolve_facade("exp", exp)(-REACTION["ea2_kj"] * 1e3 / R_GAS * inv)
    k3 = REACTION["k3_per_s"] * _resolve_facade("exp", exp)(-REACTION["ea3_kj"] * 1e3 / R_GAS * inv)
    return k1, k2, k3


def kinetics(a, r, ab, s, volume_ul, duration_s, temperature_c, *, side_multiplier=1.0):
    """Amounts (nmol) after duration_s at a constant temperature: exact second-order A + R with two channels, then the
    first-order isomerisation of AB (operator split)."""
    if duration_s <= 0 or volume_ul <= 0:
        return a, r, ab, s
    k1, k2, k3 = _resolve_facade("rate_constants", rate_constants)(temperature_c)
    k2 *= side_multiplier
    k3 *= side_multiplier
    if a > 0 and r > 0:
        ca, cr = a / volume_ul * 1e-3, r / volume_ul * 1e-3      # nmol/µL = mmol/L
        x = (k1 + k2) * duration_s
        d = cr - ca
        if abs(d) * x < 1e-9:
            ca_t = ca / (1 + ca * x)
            cr_t = ca_t + d
        elif d > 0:
            e = _resolve_facade("exp", exp)(-d * x)
            ca_t = ca * d * e / (cr - ca * e)
            cr_t = ca_t + d
        else:
            e = _resolve_facade("exp", exp)(d * x)
            cr_t = cr * -d * e / (ca - cr * e)
            ca_t = cr_t - d
        extent = min(a, r, max(0.0, (ca - ca_t) * 1e3 * volume_ul))
        a, r = a - extent, r - extent
        ab += extent * k1 / (k1 + k2)
        s += extent * k2 / (k1 + k2)
    if ab > 0:
        moved = ab * -_resolve_facade("_expm1", _expm1)(-k3 * duration_s)
        ab, s = ab - moved, s + moved
    return a, r, ab, s


def _expm1(x):
    return _resolve_facade("exp", exp)(x) - 1 if abs(x) > 1e-5 else x + x * x / 2


def _set(well, amounts, volume_ul=None):
    parts = dict(well.components)
    for name, value in amounts.items():
        if name in parts:
            parts[name] = _resolve_facade("replace", replace)(parts[name], amount=max(0.0, value))
        elif value > 0:
            parts[name] = sample_state.state(name, value)
    return _resolve_facade("replace", replace)(well, volume_ul=well.volume_ul if volume_ul is None else volume_ul,
                   components=sample_state.components(parts))


def _react_effect(well, *, duration_s, temperature_c, side_multiplier=1.0):
    amounts = _resolve_facade("kinetics", kinetics)(well.amount(A), well.amount(R), well.amount(AB), well.amount(S), well.volume_ul, duration_s,
                       temperature_c, side_multiplier=side_multiplier)
    return _resolve_facade("_set", _set)(well, dict(zip(SMALL, amounts)))


REACT = sample_state.Operation("synthesis_reaction", _react_effect, reads=(sample_state.LIQUID, *SMALL), changes=SMALL)


def react(well, duration_s, temperature_c, *, side_multiplier=1.0):
    if well.amount(A) <= 0 and well.amount(AB) <= 0:
        return well
    return REACT.apply(well, duration_s=duration_s, temperature_c=temperature_c, side_multiplier=side_multiplier)


def molar_mass(name):
    props = sample_state.component_type(name).properties
    return props.get("molar_mass_g_mol", props.get("monoisotopic_mass_da"))


# ---------------------------------------------------------------- integrated clock: bench exposure

AMBIENT_C = _register("cell.ambient_c", value=22.0, unit="°C", evidence="assumption",
                      source="laboratory air of this workcell", affects="台面上容器的温度与缓慢反应")
BENCH_TAU_S = _register("cell.bench_tau_s", value=900.0, unit="s", evidence="assumption",
                        source="first-order cooling of a closed vial or flask on the bench (order of 10 min); no "
                               "calibration", affects="出仪器后的冷却与冷却期间的反应")
CLOCK_STEP_S = _register("clock.step_s", value=600.0, unit="s", evidence="assumption",
                         source="numerical resolution of this project: ten-minute grid, exact second-order kinetics "
                                "inside each piece at constant temperature, 60 s sub-steps while a container cools",
                         affects="台面暴露的积分网格；事件处精确结算")


class ReactionClock(sample_clock.IntegratedClock):
    """IntegratedClock whose reaction grid applies bench exposure (cooling to ambient and reaction) to containers.

    Only pieces with a temperature act (stations report Conditions() while a job runs on a container). commit()
    applies the pending pieces up to now before an event changes a container; later grid steps skip that time."""

    def __init__(self, cell, *, seed, step_s=CLOCK_STEP_S):
        super().__init__(seed=seed, steps={name: step_s for name in sample_clock.PROCESS_ORDER})
        self.cell = cell
        self._committed = {}

    def track(self, plate, conditions):
        out = super().track(plate, conditions)
        self._committed[plate.id] = self.time_s
        return out

    def _exposure_pieces(self, tracked, low, high):
        low = max(low, self._committed.get(tracked.plate.id, low))
        if high <= low:
            return []
        return [piece for piece in self._timed_pieces(tracked, low, high) if piece[2].temperature_c is not None]

    def _apply(self, name, target, tracked, low, high):
        if name == "reaction":
            container = self.cell.containers[tracked.plate.id]
            for begin, duration, conditions, _ in self._exposure_pieces(tracked, low, high):
                self.cell.expose(container, duration, conditions.temperature_c)

    def _next_active(self, tracked, name, k, time_s):
        if name != "reaction":
            return None
        step = self.steps[name]
        low = (k - 1) * step
        for start, end, conditions, _ in tracked.history:
            if end <= low or conditions.temperature_c is None:
                continue
            first = max(start, low)
            return max(k, _resolve_facade("floor", floor)(first / step) + 1 if first > 0 else 1)
        return None

    def commit(self, plate):
        tracked = self._plates[plate.id]
        step = self.steps["reaction"]
        container = self.cell.containers[plate.id]
        for begin, duration, conditions, _ in self._exposure_pieces(tracked, tracked.done["reaction"] * step,
                                                                     self.time_s):
            self.cell.expose(container, duration, conditions.temperature_c)
        self._committed[plate.id] = self.time_s


# ---------------------------------------------------------------- containers and the cell

_SYNTHESIS_CARRIER_FORMATS = _labware.family_carrier_formats("synthesis")


def _projected_container_format(name: str) -> tuple[str, float, str]:
    fmt_spec = _SYNTHESIS_CARRIER_FORMATS[name]
    return (fmt_spec.description, fmt_spec.well_capacity_ul, fmt_spec.default_seal)


CONTAINER_FORMATS = {
    # format: (description, capacity µL (liquid) or mg (solid), default seal)
    "stock_bottle": _projected_container_format("stock_bottle"),
    "g10_vial": _projected_container_format("g10_vial"),
    "g30_vial": _projected_container_format("g30_vial"),
    "asia_reservoir": _projected_container_format("asia_reservoir"),
    "asia_sample_vial": _projected_container_format("asia_sample_vial"),
    "asia_collection_tube": _projected_container_format("asia_collection_tube"),
    "mya_vessel_10ml": _projected_container_format("mya_vessel_10ml"),
    "mya_vessel_50ml": _projected_container_format("mya_vessel_50ml"),
    "mya_vessel_100ml": _projected_container_format("mya_vessel_100ml"),
    "mya_vessel_250ml": _projected_container_format("mya_vessel_250ml"),
    "mya_vessel_400ml": _projected_container_format("mya_vessel_400ml"),
    "selekt_samplet": ("Biotage Samplet dry-load cartridge (sample adsorbed on silica, no solvent)", 5000.0, "none"),
    "selekt_load_vial": _projected_container_format("selekt_load_vial"),
    # Cross-rack envelope ceiling across 8 Selekt rack types (9 to 480 mL, default 9 mL); kept legacy-only.
    "fraction_tube": ("fraction tube of a Selekt rack (volume of the rack type)", 480000.0, "none"),
    "lb_reaction_vessel": ("Liberty Blue reaction vessel with resin (30 mL)", 30000.0, "sealed"),
    "lb_reagent_bottle": ("Liberty Blue amino acid or reagent bottle", 1000000.0, "sealed"),
    "oligo_column_1_2ml": ("oligomer synthesis column packed with support, 1.2 mL bed", 1200.0, "sealed"),
    "oligo_column_6_3ml": ("oligomer synthesis column packed with support, 6.3 mL bed", 6300.0, "sealed"),
    "oligo_column_24ml": ("oligomer synthesis column packed with support, 24 mL bed", 24000.0, "sealed"),
    "oligo_reagent_bottle": ("AKTA oligosynt reagent, monomer or solvent bottle (up to 10 L)", 10000000.0, "sealed"),
}
