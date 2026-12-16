"""Batch 4 physchem stations: errors, PARAMETERS table, and solid/liquid components."""

from functools import wraps
from math import log

from labdojo.simulator import device_commands as dc
from labdojo.simulator import lineage
from labdojo.simulator import sample_state


DATASET_REVISION = "3b67020dcccb22e60be3235f32b39d03da5959ab"

R_GAS = 8.314462618
FARADAY_C_MOL = 96485.33212331001
WATER_MOLAR_MASS_KG_MOL = 0.01801528
WATER_MG_PER_COULOMB = WATER_MOLAR_MASS_KG_MOL / (2 * FARADAY_C_MOL) * 1e6
MKT_DH_J_MOL = 83.144e3  # ICH Q1A convention
NERNST_MV = log(10) * R_GAS * 298.15 / FARADAY_C_MOL * 1000.0


# ---------------------------------------------------------------- sample lineage (simulator/lineage.py), off by default

def lineage_label(name):
    """The agent's name for a container as a lineage label; None (tube-N) without one or for a name that reads
    like an internal ID."""
    return name if isinstance(name, str) and name and not lineage.SAMPLE_ID.fullmatch(name) else None


def lineage_guard(owner=lambda self: self):
    """A rejected command never happened: its lineage records are rolled back with it (``Workcell.pipette``).
    Without a log the command runs unchanged."""
    def decorate(method):
        @wraps(method)
        def run(self, *args, **kwargs):
            log = lineage.active(owner(self))
            if log is None:
                return method(self, *args, **kwargs)
            mark = log.checkpoint()
            try:
                return method(self, *args, **kwargs)
            except Exception:
                log.rollback(mark)
                raise
        return run
    return decorate


# ---------------------------------------------------------------- SiLA 2 errors of the stations

STATION_ERRORS = {name: dc.DEFINED_ERRORS[name] for name in
                  ("DeviceBusy", "DeviceFaulted", "NoActiveJob", "CancelNotSupported", "CommandRejected", "JobFailed")}
STATION_ERRORS |= {
    "CarrierMissing": "A required container is not loaded at the named position.",
    "PositionOccupied": "The position already holds a container; unload it first.",
    "InsufficientSample": "A loaded container holds too little sample or reagent for the method.",
    "CapacityExceeded": "The method would exceed a vessel, collector or condenser capacity.",
}
OFFICIAL_STATION_ERRORS = {
    "DoorOpen": "The chamber or enclosure door is open; close it before running this operation.",
    "DoorClosed": "The chamber or enclosure door is closed; open it before loading or unloading.",
    "CondenserNotReady": "The freeze dryer condenser has not reached readiness temperature; run pre_cool first.",
    "ChamberUnderVacuum": "The freeze dryer chamber is under vacuum; aerate to atmospheric pressure first.",
    "DefrostRequired": "Condenser ice load reached the defrost threshold; run defrost before continuing.",
    "DoorNotLocked": "The radiation safety door is not closed and locked; close and lock it first.",
    "DoorLocked": "The radiation safety door is locked; unlock it before opening or accessing samples.",
    "WarmupRequired": "The X-ray tube is cold or below required power; run warmup first.",
    "CellLidOpen": "The TGA furnace lid is open; close it before equilibrating.",
    "DeviceInStandby": "The TGA furnace is in standby; call equilibrate before running a sequence.",
}


class StationError(dc.DefinedExecutionError):
    """DefinedExecutionError with an identifier of STATION_ERRORS (the stations' own table)."""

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


SYNTHETIC = ("synthetic material of this project (compound A family); a self-consistent assumption with no "
             "calibration; it can be replaced by measured values of a real reference substance")


def _material(name, value, unit, affects, source=SYNTHETIC, evidence="assumption"):
    return _register(f"material.{name}", value=value, unit=unit, evidence=evidence, source=source, affects=affects)


# ---------------------------------------------------------------- components of the shared sample state

FORM_I, FORM_II, AMORPHOUS = "compound_A_form_I", "compound_A_form_II", "compound_A_amorphous"
FORMS = (FORM_I, FORM_II, AMORPHOUS)
CRYSTALLINE = (FORM_I, FORM_II)
IMPURITY, DEGRADANT, WATER, SOLVENT = "impurity_B_solid", "degradant_C_solid", "sorbed_water", "solvent_S"
EXCIPIENT, ICE, CHAR, HEADSPACE = "excipient_M", "ice", "char_residue", "headspace_water"
BUFFER_ACID, BUFFER_BASE = "buffer_HB", "buffer_B"
LIPID, CARGO, CARGO_IN, ETHANOL = "lipid_mix_L", "cargo_P", "cargo_P_encapsulated", "ethanol"
SOLIDS = FORMS + (IMPURITY, DEGRADANT, EXCIPIENT, CHAR)          # dry solids (mg)
DECOMPOSING = FORMS + (IMPURITY, DEGRADANT, EXCIPIENT)
MASS_COMPONENTS = SOLIDS + (WATER, SOLVENT, ICE, HEADSPACE, LIPID, CARGO, CARGO_IN)  # all in mg

_DESCRIPTIONS = {
    FORM_I: "synthetic compound A, crystalline form I (stable polymorph), solid, mg",
    FORM_II: "synthetic compound A, crystalline form II (metastable polymorph), solid, mg",
    AMORPHOUS: "synthetic compound A without crystal order (amorphous solid or dissolved), mg",
    IMPURITY: "synthetic process impurity B (isomer of compound A) in a solid, mg",
    DEGRADANT: "synthetic storage degradant C of compound A in a solid (isomeric, same molar mass), mg",
    WATER: "water sorbed on or absorbed in a solid (unfrozen water of a frozen cake), mg",
    SOLVENT: "synthetic lattice-bound crystallisation solvent S, released only on heating, mg",
    EXCIPIENT: "synthetic amorphous bulking agent M of freeze-dried formulations, mg",
    ICE: "frozen water of a pre-frozen formulation, mg",
    CHAR: "non-volatile residue of thermal decomposition, mg",
    HEADSPACE: "water vapour in the air sealed into a vial, mg",
    BUFFER_ACID: "acid form HB of a generic monoprotic buffer, µmol",
    BUFFER_BASE: "sodium salt of the conjugate base B of the generic buffer, µmol",
    LIPID: "synthetic ionisable-lipid blend L of lipid nanoparticle formulations, mg",
    CARGO: "generic synthetic polyanionic cargo P, free in solution, mg",
    CARGO_IN: "generic synthetic cargo P encapsulated in lipid particles, mg",
    ETHANOL: "ethanol of the organic phase, µL (part of the liquid volume)",
}
_PROPERTIES = {name: {"particle_size_um": 50.0} for name in FORMS}
_PROPERTIES[EXCIPIENT] = {"collapsed": 0.0}
_PROPERTIES[LIPID] = {"z_average_nm": 0.0, "pdi": 0.0}
_BOUNDS = {name: {"particle_size_um": (0.1, 2000.0)} for name in FORMS}
_BOUNDS[EXCIPIENT] = {"collapsed": (0.0, 1.0)}
_UNITS = {BUFFER_ACID: "µmol", BUFFER_BASE: "µmol", ETHANOL: "µL"}
for _name, _text in _DESCRIPTIONS.items():
    sample_state.register(sample_state.ComponentType(
        _name, "solute", _UNITS.get(_name, "mg"), properties=_PROPERTIES.get(_name, {}),
        property_bounds=_BOUNDS.get(_name, {}), description=_text))
_material("particle_size_um.default", 50.0, "µm", "粉末粒径默认值：影响熔点仪热滞后、吸湿速率和衍射颗粒统计")


# ---------------------------------------------------------------- hidden material truth (evaluator only)

def _gab(m0, c, k):
    return {"m0": m0, "c": c, "k": k}


MATERIALS = {
    FORM_I: {"mw": 310.4, "tm_c": 165.0, "dh_kj": 30.0, "gab": _gab(0.0006, 6.0, 0.85), "tau_s": 1200.0,
             "k_ref_per_day": 2e-5, "ea_kj": 100.0, "b_per_rh": 0.04},
    FORM_II: {"mw": 310.4, "tm_c": 152.0, "dh_kj": 25.0, "gab": _gab(0.003, 6.0, 0.88), "tau_s": 1800.0,
              "k_ref_per_day": 6e-5, "ea_kj": 100.0, "b_per_rh": 0.05},
    AMORPHOUS: {"mw": 310.4, "tg_c": 75.0, "gab": _gab(0.04, 8.0, 0.85), "tau_s": 5400.0,
                "k_ref_per_day": 4e-4, "ea_kj": 90.0, "b_per_rh": 0.06},
    IMPURITY: {"mw": 310.4, "gab": _gab(0.0006, 6.0, 0.85), "tau_s": 1200.0},
    DEGRADANT: {"mw": 310.4, "gab": _gab(0.02, 6.0, 0.85), "tau_s": 3600.0},
    EXCIPIENT: {"mw": 342.3, "gab": _gab(0.06, 7.0, 0.85), "tau_s": 3600.0, "collapse_c": -30.0,
                "unfrozen_water_g_g": 0.20},
    CHAR: {"gab": _gab(0.0, 1.0, 0.5), "tau_s": 1200.0},
}
for _name, _props in MATERIALS.items():
    for _key, _value in _props.items():
        if _key == "gab":
            for _gk, _gv in _value.items():
                _material(f"{_name}.gab_{_gk}", _gv, "g/g" if _gk == "m0" else "1",
                          "GAB 吸湿等温线（DVS 平衡质量、气候箱吸水、卡尔费休与 TGA 水分）",
                          source=SYNTHETIC + "; GAB model: van den Berg and Bruin (1981), Water Activity: Influences on "
                                 "Food Quality, pp. 1-61")
        else:
            unit = {"mw": "g/mol", "tm_c": "°C", "tg_c": "°C", "dh_kj": "kJ/mol", "tau_s": "s", "k_ref_per_day": "1/d",
                    "ea_kj": "kJ/mol", "b_per_rh": "1/%RH", "collapse_c": "°C", "unfrozen_water_g_g": "g/g"}[_key]
            _material(f"{_name}.{_key}", _value, unit, {
                "mw": "摩尔质量：滴定当量、熔点降低的杂质摩尔分数（公开样品单）",
                "tm_c": "纯晶型熔点（熔点仪）", "tg_c": "无定形玻璃化转变（熔点仪软化）",
                "dh_kj": "熔化焓（van 't Hoff 熔点降低）", "tau_s": "吸湿时间常数（粒径 50 µm 时）",
                "k_ref_per_day": "25 °C/60 %RH 降解速率常数", "ea_kj": "降解活化能", "b_per_rh": "降解的湿度系数",
                "collapse_c": "冻干塌陷温度", "unfrozen_water_g_g": "冷冻浓缩后未冻结水"}[_key])
PKA_A = _material("compound_A.pka", 4.60, "1", "化合物 A 的酸解离常数（电位滴定曲线、半中和点 pH）")
PKA_BUFFER = _material("buffer_HB.pka", 7.20, "1", "通用缓冲液 HB 的 pKa（pH 测定、缓冲滴定）")
DECOMP = {
    "decomposition": {"ea_kj": 170.0, "rate_ref_per_s": 1e-3, "t_ref_c": 260.0},
    "water_release": {"ea_kj": 60.0, "rate_ref_per_s": 2e-2, "t_ref_c": 100.0},
    "solvent_release": {"ea_kj": 140.0, "rate_ref_per_s": 1e-2, "t_ref_c": 160.0},
    "char_oxidation": {"ea_kj": 150.0, "rate_ref_per_s": 1e-3, "t_ref_c": 520.0},
}
for _process, _props in DECOMP.items():
    for _key, _value in _props.items():
        _material(f"thermal.{_process}.{_key}", _value, {"ea_kj": "kJ/mol", "rate_ref_per_s": "1/s", "t_ref_c": "°C"}[_key],
                  "热重失重台阶、卡尔费休干燥炉析水和熔点仪分解变暗的一级 Arrhenius 动力学",
                  source=SYNTHETIC + "; first-order Arrhenius kinetics as in ICTAC Kinetics Committee recommendations "
                         "(Vyazovkin et al., Thermochim. Acta 520 (2011) 1-19)")
VOLATILE_FRACTION = _material("thermal.decomposition.volatile_fraction", 0.65, "1", "分解产物中挥发部分（其余为残炭）")
WATER_IN_VOLATILES = _material("thermal.decomposition.water_fraction", 0.15, "1",
                               "分解挥发物中的水（卡尔费休炉温过高时偏高）")
EXCIPIENT_DECOMP_SHIFT_C = _material("thermal.excipient_shift_c", 20.0, "°C", "辅料 M 分解比化合物 A 晚的温度偏移")
DEGRADATION_SOURCE = ("humidity-corrected Arrhenius equation ln k = ln A - Ea/RT + B RH (Waterman et al., Pharm. Res. 24 "
                      "(2007) 780-790); the simulation degradation model uses 25 °C / 60 %RH as a reference; values are synthetic")
_register("climate.degradation_law", value="k = k_ref exp(-Ea/R (1/T - 1/298.15 K)) exp(B (aw*100 - 60))", unit="-",
          evidence="spec", source=DEGRADATION_SOURCE, affects="稳定性箱与暴露存放中化合物 A 到降解物 C 的速率")
VANT_HOFF_SOURCE = ("van 't Hoff melting point depression 1/F = (T0 - T) R T0^2 x / dH and the melt fraction of a "
                    "eutectic impurity (ASTM E928, purity by DSC); MP70 onset and clear point at 10 % and 90 % "
                    "transmission used in the MP70 simulation")
_register("mp70.melting_model", value="melt fraction F = x R Tm^2 / (dH (Tm - T)), x = impurity mole fraction", unit="-",
          evidence="spec", source=VANT_HOFF_SOURCE, affects="熔程随杂质 B 和降解物 C 变宽、熔点降低")
