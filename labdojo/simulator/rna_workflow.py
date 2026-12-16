"""Sample-state transforms for an abstract, sequence-free RNA standard."""

from dataclasses import replace
from math import exp, expm1, isfinite, log
from random import Random

from labdojo.simulator import sample_state as state
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.nucleic_acid_devices import value
from labdojo.simulator.sample_clock import Conditions


REPORTER, REFERENCE, TRACER_A, TRACER_B = ASSAYS = ("reporter", "reference", "tracer_a", "tracer_b")
RNA = {assay: f"pilot_rna_{assay}" for assay in ASSAYS}
CDNA = {assay: f"pilot_cdna_{assay}" for assay in ASSAYS}
BULK = "pilot_rna_bulk"
MATRIX = "pilot_rna_matrix"

CLEANUP_SOURCE = "Synthetic recovery assumption. Structure informed by doi:10.1039/D6AN00127K (DNA on beads, not RNA on columns)."
RT_SOURCE = "Synthetic conversion assumption. Transcript-dependent variability: doi:10.1016/j.bdq.2018.12.002."
MATRIX_SOURCE = "Synthetic residual-matrix assumption. Carryover precedent: doi:10.1080/07366205.2025.2473842."
PARAMETERS = {
    f"rna_pilot.{name}": {"value": amount, "unit": unit, "evidence": "assumption", "source": source, "affects": affects}
    for name, amount, unit, source, affects in (
        ("control_recovery", 0.90, "fraction", CLEANUP_SOURCE, "对照样的报告靶标、参照和外加对照回收"),
        ("control_rt_efficiency", 0.72, "fraction", RT_SOURCE, "对照样的有效 cDNA 模板生成"),
        ("bulk_recovery", 0.84, "fraction", CLEANUP_SOURCE, "背景 RNA 回收和 UV 总量"),
        ("matrix_recovery", 0.20, "fraction", MATRIX_SOURCE, "回收液中残留的基质比例"),
        ("matrix_rt_half_ng_ul", 7.5, "ng/uL", MATRIX_SOURCE, "使有效反转录量减半的虚拟基质浓度"),
        ("a230_relative", 0.50, "fraction of A260", "Assumed RNA optical shape.", "RNA 的 A230 相对响应"),
        ("a280_relative", 0.50, "fraction of A260", "Assumed RNA optical shape.", "RNA 的 A280 相对响应"),
        ("matrix_a230", 0.04, "OD per ng/uL at 10 mm", MATRIX_SOURCE, "残留基质造成的 A230 信号"),
        ("tracer_ng", 1.0, "ng", "Assumed matched virtual control stock.", "加到每份样品的对照量"),
        ("qpcr_intrinsic_efficiency", 1.0, "fraction", "Assumed ideal synthetic assay before thermal losses.",
         "qPCR 热循环模型计算每循环保留的扩增效率"),
    )
}


def parameter(name):
    return PARAMETERS[f"rna_pilot.{name}"]["value"]


a260 = 1 / value("uv.rna_factor")
rna_extinction = {"230": a260 * parameter("a230_relative"), "260": a260, "280": a260 * parameter("a280_relative")}
for name in (BULK, *RNA.values()):
    state.register(state.ComponentType(name, "solute", "ng", extinction_per_cm=rna_extinction,
                                       description="Sequence-free synthetic RNA mass."))
state.register(state.ComponentType(MATRIX, "solute", "ng", extinction_per_cm={"230": parameter("matrix_a230")},
                                   description="Generic optical and RT matrix surrogate."))
for name in CDNA.values():
    state.register(state.ComponentType(name, "solute", "ng equivalent",
                                       description="Effective qPCR template in synthetic calibration units."))


def add_tracer(well, assay, amount_ng):
    name = RNA[assay]
    return replace(well, components=state.combine(well.components, {name: amount_ng}))


def _pilot_purify(well, recovery):
    """Split the RNA into recovered solution and waste at the same solution volume.

    Carrier buffer is exchanged at the bench. Waste records component mass only.
    """
    if not 0 <= recovery <= 1:
        raise ValueError("RNA recovery must be in [0, 1]")
    fractions = {name: recovery for name in RNA.values()}
    fractions.update({BULK: parameter("bulk_recovery"), MATRIX: parameter("matrix_recovery")})
    recovered = {name: replace(item, amount=item.amount * fractions[name])
                 for name, item in well.components.items()}
    waste = state.subtract(well.components, recovered)
    return replace(well, components=state.components(recovered)), waste


def transcribe(well, efficiency):
    """Copy each reporter surrogate to effective cDNA without changing the RNA mass ledger."""
    if not 0 <= efficiency <= 1 or well.components.keys() & CDNA.values():
        raise ValueError("RT requires an unconverted sample and an efficiency in [0, 1]")
    matrix_ng_ul = well.amount(MATRIX) / well.volume_ul
    yield_fraction = efficiency / (1 + matrix_ng_ul / parameter("matrix_rt_half_ng_ul"))
    template = {CDNA[assay]: well.amount(RNA[assay]) * yield_fraction for assay in ASSAYS}
    return replace(well, components=state.combine(well.components, template))


def withdraw(well, volume_ul):
    """A homogeneous fixed aliquot, taken from the available material."""
    if not 0 < volume_ul <= well.volume_ul:
        raise ValueError("Insufficient sample for the aliquot")
    remaining, aliquot = state.split(well.components, volume_ul / well.volume_ul)
    return (replace(well, volume_ul=well.volume_ul - volume_ul, components=remaining),
            Well(volume_ul, 0.0, components=aliquot))


# =====================================================================================================
# RNA to RT-qPCR sample chain (docs/design/rna_rtqpcr_plan.md, stages R1 to R5)
#
# Synthetic and sequence-free: a virtual reporter transcript in a synthetic cell population. Every stage
# changes the shared sample state and every reading is derived from it:
#
#   R1  components and degradation   lyse, age (and the integrated clock's exposure rule), retain_aliquot
#   R2  lysis and purification       silica_step (bead or membrane), SpinColumnPlate (plate centrifuge),
#                                    KingFisher rules in cell_bead_devices, dnase_digest, dnase_on_column
#   R3  microvolume UV               component optics: RNA and genomic DNA absorb at 260 nm, chaotrope at 230 nm
#   R4  reverse transcription        reverse_transcribe (no-RT control with enzyme=False), run_reverse_transcription
#   R5  qPCR template                qpcr_template for RealTimePCR.run_template_qpcr
#
# Nothing here changes a workflow that does not hold these components. The pilot above keeps its own
# components and transforms.
# =====================================================================================================

TOTAL_RNA, REPORTER_RNA, SPIKE_RNA = "total_rna", "reporter_rna", "spike_rna"
GENOMIC_DNA, DIGESTED_DNA = "genomic_dna", "digested_dna"
REPORTER_CDNA, SPIKE_CDNA, SPIKE_DNA = "reporter_cdna", "spike_cdna", "spike_dna"
CHAOTROPE, ETHANOL, RNASE = "chaotrope_residue", "ethanol_residue", "rnase_activity"
RNAS = (TOTAL_RNA, REPORTER_RNA, SPIKE_RNA)
NUCLEIC_ACIDS = (*RNAS, GENOMIC_DNA)  # bind silica in chaotrope or ethanol
ON_SILICA = {name: f"{name}_on_silica" for name in NUCLEIC_ACIDS}
CDNA_OF = {REPORTER_RNA: REPORTER_CDNA, SPIKE_RNA: SPIKE_CDNA}
ASSAY_TARGETS = ("reporter", "spike_rna", "spike_dna")
CHAIN_COMPONENTS = (*NUCLEIC_ACIDS, DIGESTED_DNA, REPORTER_CDNA, SPIKE_CDNA, SPIKE_DNA, CHAOTROPE, ETHANOL, RNASE,
                    *ON_SILICA.values())

PLAN = "docs/design/rna_rtqpcr_plan.md"
FLEIGE = ("Fleige and Pfaffl, Mol Aspects Med 27 (2006) 126, doi:10.1016/j.mam.2005.12.003 (checked in the RNA "
          "review, 2026-11-23): RIN 10 to 4 delays CP by about 4 cycles at an unchanged efficiency near 1.7 to 1.8, so "
          "integrity lowers the yield, not the efficiency; amplicons over 400 bp need RIN 5 or more, 70 to 250 bp ones are "
          "hardly affected. The paper has no degradation kinetics")
TAKEUCHI = ("Takeuchi et al., PLoS ONE 17 (2022) e0264541, doi:10.1371/journal.pone.0264541, Table 2: first-order "
            "degradation of a synthetic 400 nt RNA diluted in the inactivation solution of a silica extraction kit "
            "(composition not stated in the paper), read by SmartAmp isothermal amplification after column "
            "extraction; Arrhenius activation energy about 50 kJ/mol (text and Fig 5)")
TEMPERATURE_DIRECTION = ("direction only, RNase-active (non-lysate) conditions: RNA degradation is faster when warmer "
                         f"and stops in a frozen sample; no primary rate data for this case ({TAKEUCHI} gives the "
                         "temperature dependence in lysis buffer only)")
VARON = ("Varon et al., Analyst 151 (2026) 3541, doi:10.1039/D6AN00127K: phenomenological exponential model of "
         "sequential silica-bead elution, measured on DNA; only the structure is borrowed")
JUE = ("Jue, Witters and Ismagilov, Sci Rep 2020, doi:10.1038/s41598-020-58586-3: guanidinium and ethanol carried "
       "over from column and bead kits inhibit reverse transcription and PCR (direction)")
NANODROP_RNA = ("Thermo Scientific NanoDrop One User Guide 269-309102, nucleic acid calculations and purity ratios: "
                "guanidine salts absorb near 230 nm and lower A260/A230 (direction)")
SCHWABER = ("Schwaber, Andersen and Nielsen, Biomol Detect Quantif 17 (2019) 100077, doi:10.1016/j.bdq.2018.12.002: "
            "reverse transcription yield measured with synthetic RNA and digital PCR varies between transcripts "
            "and replicates; constrains the structure of a per-target draw, the range itself is assumed")
MIQE_RT = ("Bustin et al., Clin Chem 55 (2009) 611-622, doi:10.1373/clinchem.2008.112797 (MIQE) and MIQE 2.0, "
           "Clin Chem 71 (2025) 634-651, doi:10.1093/clinchem/hvaf043, p. 645 and Table 1 note e (checked in the RNA "
           "review, 2026-11-23): a no-RT control is required for the first extraction and optional once DNA is "
           "shown absent; a no-template control is required; an exogenous control should be the same nucleic-acid "
           "type as the target at 3 to 10 times its detection limit, ideally added before sample processing")
SYNTHETIC_CELL = "synthetic cell model of this project; order of magnitude only, not a measured organism"
SILICA_KIT = f"silica binding in chaotrope or ethanol and release in low-salt buffer (direction, {JUE})"

CHAIN_PARAMETERS = {}


def _chain(name, value, unit, affects, source, evidence="assumption"):
    CHAIN_PARAMETERS[f"rna_chain.{name}"] = {"range" if isinstance(value, tuple) else "value": value, "unit": unit,
                                             "evidence": evidence, "source": source, "affects": affects}
    return value


AVOGADRO = _chain("avogadro_per_mol", 6.02214076e23, "1/mol", "拷贝数与质量换算",
                  "SI 2019 exact value of the Avogadro constant", evidence="spec")
NT_MASS = _chain("ribonucleotide_mass_g_mol", 320.5, "g/mol", "合成转录本每拷贝的质量（紫外吸收）",
                 "standard conversion value: Thermo Fisher (Ambion) DNA and RNA Molecular Weights and Conversions, "
                 "M.W. of ssRNA = (nucleotides x 320.5) + 159.0 (5' triphosphate); the 159 g/mol end term is left out "
                 "(under 0.04 % of a 1500 nt copy). https://www.thermofisher.com/us/en/home/references/ambion-tech-support/"
                 "rna-tools-and-calculators/dna-and-rna-molecular-weights-and-conversions.html", evidence="spec")
REPORTER_NT = _chain("reporter_length_nt", 1500.0, "nt", "报告转录本和外加 RNA 每拷贝的质量",
                     "length chosen for the synthetic reporter transcript of this project")
NG_PER_COPY = REPORTER_NT * NT_MASS / AVOGADRO * 1e9

# R1: degradation on the integrated clock (first order in integrity).
INTRINSIC_PER_S = _chain("degradation.intrinsic_per_s", 1e-7, "1/s", "非裂解液、无 RNase 时 RNA 完整度在参考温度下的缓慢下降",
                         f"{TEMPERATURE_DIRECTION}. With the activation energy below this is about 2e-6/s at 70 °C, "
                         "consistent with purified RNA in water showing no clear degradation after 6 h at 70 °C (Sidova "
                         "et al., Biomol Detect Quantif 5 (2015) 3, doi:10.1016/j.bdq.2015.08.002, as reported by the "
                         "RNA review)")
RNASE_PER_U_S = _chain("degradation.rnase_per_unit_s", 4e-4, "1/(s U/µL)",
                       "RNase 活性造成的完整度下降速率（1 U/µL 在 22 °C 约 30 min 降一半）",
                       f"{TEMPERATURE_DIRECTION}; the rate itself is chosen by this project")
DEGRADATION_REF_C = _chain("degradation.ref_c", 22.0, "°C", "非裂解液降解速率的参考温度，也是未给温度时的默认温度",
                           "selection rule of this project (room temperature of plate_devices)")
LYSATE_K_PER_H = {temperature: _chain(f"degradation.lysis_buffer_k_{temperature}c_per_h", k, "1/h",
                                      f"裂解液中 {temperature} °C 的一阶降解速率常数", TAKEUCHI, evidence="measured")
                  for temperature, k in ((4, 0.017), (25, 0.137), (37, 0.206), (45, 0.255))}
ACTIVATION_J_MOL = _chain("degradation.activation_energy_j_mol", 50000.0, "J/mol",
                          "4 到 45 °C 以外的裂解液外推，以及非裂解液降解的温度依赖", f"{TAKEUCHI}; reported fit",
                          evidence="fitted")
LYSATE_INTERPOLATION = _chain("degradation.lysis_buffer_interpolation", "ln k linear in 1/T", "-",
                              "裂解液中两实测温度之间的速率：按 ln k 对 1/T 线性插值（不用单一 Q10，实测分段 Q10 在 "
                              "4 到 25 °C 约 2.7，25 到 37 °C 约 1.4）", TAKEUCHI, evidence="fitted")
INACTIVATION_FULL_M = _chain("degradation.inactivation_full_molar", 1.0, "M",
                             "胍盐达到此浓度时 RNase 视为完全灭活、降解取裂解液实测速率；低于它时按 smoothstep 在实测速率和"
                             "RNase 活跃速率之间连续过渡",
                             "selection rule of this project, chosen for continuity: lysates of the default protocol (about "
                             "2.5 M) reach it, so the measured rates hold there unchanged; below it RNase recovers smoothly, so "
                             "diluting a lysate speeds degradation instead of creating a step or a shortcut. The shape of the "
                             f"transition is assumed (no primary data); direction from chaotropic RNase inactivation ({JUE})")
LYSATE_FLOOR_M = _chain("degradation.lysate_floor_molar", 0.1, "M",
                        "裂解液基质下限：胍盐从 0 升到此浓度时，降解速率下限按 smoothstep 升到实测裂解液速率，与细胞数无关",
                        "selection rule of this project: the measured rate belongs to the lysis-buffer matrix, which "
                        "dilution does not remove, so a lysate diluted down to this chaotrope level still decays at least "
                        "at the measured rate whatever its cell count; purified eluates (sub-mM residue) are not "
                        "affected. The shape and level are assumed. Scope: it holds only for dilution up to about 37 "
                        "fold (an R6 lysate of about 3.75 M down to 0.1 M chaotrope); no current task dilutes a "
                        "lysate that far, and a task that opens lysate dilution must recheck this floor first")
GAS_J_MOL_K = 8.314462618
FROZEN_C = _chain("degradation.frozen_c", 0.0, "°C", "不高于此温度视为冻存，完整度不再下降", TEMPERATURE_DIRECTION)
FREEZER_C = _chain("retained_aliquot.freezer_c", -20.0, "°C", "零时间点留样冻存的温度",
                   "selection rule of this project: the retained time-zero aliquot is kept at -20 °C")
LYSIS_MOLAR = _chain("lysis.chaotrope_molar", 4.0, "M", "裂解液中胍盐的默认浓度，带入 chaotrope_residue",
                     f"guanidinium lysis and binding buffers are several molar (direction, {JUE})")
CELL_RNA_NG = _chain("cells.total_rna_ng_per_viable_cell", 0.01, "ng/cell", "裂解释放的总 RNA，决定紫外读数主体",
                     SYNTHETIC_CELL)
CELL_GDNA_NG = _chain("cells.genomic_dna_ng_per_viable_cell", 0.006, "ng/cell", "裂解释放的基因组 DNA 质量", SYNTHETIC_CELL)
CELL_LOCI = _chain("cells.locus_copies_per_viable_cell", 2.0, "copies/cell", "基因组 DNA 上报告靶位点的拷贝数",
                   SYNTHETIC_CELL)
CELL_RNASE = _chain("cells.rnase_units_per_cell", 1e-5, "U/cell", "裂解时释放的 RNase 活性（胍盐不足时才起作用）",
                    f"{SYNTHETIC_CELL}; no independent per-cell value was found, so the small value is kept and the "
                    "lysis-buffer floor (degradation.lysate_floor_molar) rules out the dilution shortcut instead")

# R2: silica purification (beads on the KingFisher, membrane in a spin column).
BIND_MAX = _chain("silica.bind_max", 0.95, "1", "强结合条件下每次接触结合的游离核酸比例", f"{SILICA_KIT}; {VARON}")
BIND_HALF_M = _chain("silica.bind_half_molar", 0.1, "M", "胍盐使结合强度达到一半的浓度", SILICA_KIT)
ETHANOL_HOLD_HALF = _chain("silica.ethanol_hold_half_fraction", 0.1, "v/v", "乙醇使核酸保持结合的半强度体积分数",
                           SILICA_KIT)
HOLD_HILL = _chain("silica.hold_hill", 2.0, "1", "结合强度随胍盐或乙醇浓度上升的陡度（Hill 系数）", SILICA_KIT)
GDNA_RELATIVE = _chain("silica.genomic_dna_bind_relative", 0.3, "1", "基因组 DNA 相对 RNA 的共纯化比例（RNA 试剂盒）",
                       SILICA_KIT)
WASH_LOSS = _chain("silica.wash_loss", 0.01, "1",
                   "每次洗涤从载体脱落的结合核酸比例；多洗一次回收略降，远小于纯化损失类的变化。回收与残留相互独立："
                   "洗涤次数和干燥只决定残留",
                   f"{VARON} (sequential elution structure); value chosen by this project so that a wash loses about 1 % "
                   f"of the bound nucleic acid; {SILICA_KIT}")
ELUTE_MAX = _chain("silica.elute_max", 0.85, "1", "低盐洗脱液中每次洗脱释放的结合核酸比例", VARON)
BEAD_CAPACITY_NG_MG = _chain("silica.bead_capacity_ng_per_mg", 20000.0, "ng/mg", "磁珠核酸容量", SILICA_KIT)
COLUMN_CAPACITY_NG = _chain("column.capacity_ng", 100000.0, "ng", "每个离心柱膜的核酸容量", SILICA_KIT)
FILM_MIN_UL = _chain("column.film_min_ul", 2.0, "µL", "长时间离心后膜上仍保留的液体", f"{JUE} (carryover direction)")
FILM_EXTRA_UL = _chain("column.film_extra_ul", 18.0, "µL", "未离心时膜上额外保留的液体", f"{JUE} (carryover direction)")
FILM_G_S = _chain("column.film_g_s", 20000.0, "g s", "离心力乘时间使额外保留液衰减到 1/e", f"{JUE} (carryover direction)")
SPIN_DRY_S = _chain("column.ethanol_spin_dry_s", 120.0, "s", "离心时膜上乙醇挥发的时间常数；空柱离心降低乙醇残留",
                    f"drying removes ethanol before elution (direction, {JUE})")
AIR_DRY_S = _chain("column.ethanol_air_dry_s", 300.0, "s", "开盖晾干时乙醇挥发的时间常数",
                   f"drying removes ethanol before elution (direction, {JUE})")
COLUMN_CAPACITY_UL = _chain("column.load_capacity_ul", 800.0, "µL", "每柱单次上样的最大体积",
                            "selection rule of this project for a 96-well spin plate")
DNASE_BUFFER_MOLAR = _chain("dnase.buffer_salt_molar", 1.0, "M",
                            "柱上 DNase 反应液的盐（按胍盐当量计），使 RNA 在 DNase 静置和随后离心时仍结合在膜上",
                            "selection rule of this project after kit practice: DNase incubates on the membrane in a salt "
                            "buffer and the chaotrope wash follows, so RNA stays bound; salt expressed as chaotrope "
                            "equivalent for hold_strength, value assumed")
DNASE_PER_U_S = _chain("dnase.rate_per_unit_s", 0.01, "1/(s U/µL)", "DNase 消化基因组 DNA 的速率",
                       "selection rule of this project: a kit DNase step removes most genomic DNA within its 15 min "
                       f"incubation; no primary kinetics (MIQE only requires the no-RT check, {MIQE_RT})")
CHAOTROPE_A230 = _chain("chaotrope.extinction_230_per_molar", 10.0, "OD/cm per M", "胍盐残留压低 A260/A230",
                        NANODROP_RNA)

# R4: reverse transcription.
RT_RANGE = _chain("rt.efficiency_range", (0.3, 0.9), "1", "每个靶标反转录效率的抽样范围（θ）", SCHWABER)
RT_HOLD_S = _chain("rt.default_hold_s", 900.0, "s", "默认反转录保温时间",
                   "selection rule of this project for a typical RT program (assumption)")
RT_TAU_S = _chain("rt.tau_s", 120.0, "s", "最适温度下反转录接近完成的时间常数",
                  "selection rule of this project: a typical RT program completes within its hold; no primary kinetics "
                  "(Schwaber et al. 2019 measure yields, not time courses)")
RT_OPT_C = _chain("rt.optimum_c", 50.0, "°C", "反转录酶最适温度",
                 "selection rule of this project: a thermostable RT run near 50 °C; no measured activity curve")
RT_WIDTH_C = _chain("rt.temperature_width_c", 12.0, "°C", "偏离最适温度时活性下降的宽度",
                   "selection rule of this project: Gaussian activity window around rt.optimum_c; no primary data")
RT_INTEGRITY_EXP = _chain("rt.integrity_exponent", 1.0, "1", "完整度下降时反转录产率按完整度的幂下降（效率不变）",
                          f"{FLEIGE}. The model has no amplicon length: exponent 1 stands for a longer amplicon and "
                          "overstates the loss for a short (70 to 250 bp) one")
RT_CHAOTROPE_M = _chain("rt.chaotrope_half_molar", 0.02, "M", "使反转录产率减半的胍盐浓度", JUE)
RT_ETHANOL = _chain("rt.ethanol_half_fraction", 0.05, "v/v", "使反转录产率减半的乙醇体积分数", JUE)

# R5: qPCR inhibition, separate from RT inhibition, and the template scale of RealTimePCR.
QPCR_CHAOTROPE_M = _chain("qpcr.chaotrope_half_molar", 0.05, "M", "使 qPCR 每循环效率减半的胍盐浓度", JUE)
QPCR_ETHANOL = _chain("qpcr.ethanol_half_fraction", 0.10, "v/v", "使 qPCR 每循环效率减半的乙醇体积分数", JUE)
COPIES_PER_UNIT = _chain("qpcr.copies_per_template_unit", 250.0, "copies", "拷贝数换算为 RealTimePCR 模板量单位",
                         "calibration choice of this project: 1e4 copies give Cq near 25 at the reference efficiency")


def ng_of(name, amount):
    """Mass in ng of a nucleic-acid component amount (copies are converted with the transcript mass)."""
    return amount * NG_PER_COPY if state.component_type(name).unit == "copies" else amount


# ---------------------------------------------------------------- R1 component types

def _arrhenius(temperature_c, reference_c):
    """Rate ratio k(T) / k(T_ref) for the activation energy ACTIVATION_J_MOL."""
    return exp(-ACTIVATION_J_MOL / GAS_J_MOL_K * (1.0 / (temperature_c + 273.15) - 1.0 / (reference_c + 273.15)))


def lysis_buffer_rate_per_s(temperature_c):
    """Measured first-order rate in lysis buffer (Takeuchi 2022, Table 2): ln k linear in 1/T between the
    measured temperatures, Arrhenius with ACTIVATION_J_MOL outside 4 to 45 °C."""
    points = sorted(LYSATE_K_PER_H.items())
    low, high = points[0], points[-1]
    if temperature_c <= low[0]:
        return low[1] * _arrhenius(temperature_c, low[0]) / 3600.0
    if temperature_c >= high[0]:
        return high[1] * _arrhenius(temperature_c, high[0]) / 3600.0
    for (t0, k0), (t1, k1) in zip(points, points[1:]):
        if t0 <= temperature_c <= t1:
            x0, x1, x = (1.0 / (value + 273.15) for value in (t0, t1, temperature_c))
            return exp(log(k0) + (log(k1) - log(k0)) * (x - x0) / (x1 - x0)) / 3600.0
    raise AssertionError("temperature not bracketed")


def inactivation(chaotrope_molar):
    """0 (no chaotrope) to 1 (at and above INACTIVATION_FULL_M): smoothstep, continuous with its slope."""
    x = min(1.0, max(0.0, chaotrope_molar / INACTIVATION_FULL_M))
    return x * x * (3.0 - 2.0 * x)


def lysate_floor(chaotrope_molar):
    """0 (no lysis-buffer matrix) to 1 (at and above LYSATE_FLOOR_M): smoothstep, continuous with its slope."""
    x = min(1.0, max(0.0, chaotrope_molar / LYSATE_FLOOR_M))
    return x * x * (3.0 - 2.0 * x)


def degradation_rate(temperature_c, rnase_u_ul, chaotrope_molar):
    """First-order integrity loss rate (1/s); 0 when frozen. Continuous in the chaotrope concentration.

    s = inactivation(chaotrope) weights the measured lysis-buffer rate of Takeuchi 2022 (RNase inactivated);
    1 - s weights the RNase-active rule, a slow intrinsic rate plus RNase activity scaled from
    DEGRADATION_REF_C with the Arrhenius factor (direction only). The rate never falls below the measured
    rate times lysate_floor(chaotrope): a diluted lysate keeps its lysis-buffer chemistry whatever its cell
    count or RNase content. At lysis-buffer strength the rate is exactly the measured one."""
    if temperature_c is not None and temperature_c <= FROZEN_C:
        return 0.0
    temperature = DEGRADATION_REF_C if temperature_c is None else temperature_c
    measured = lysis_buffer_rate_per_s(temperature)
    s = inactivation(chaotrope_molar)
    active = (INTRINSIC_PER_S + RNASE_PER_U_S * rnase_u_ul) * _arrhenius(temperature, DEGRADATION_REF_C)
    return max(measured * lysate_floor(chaotrope_molar), s * measured + (1.0 - s) * active)


def _rna_exposure(item, ctype, *, elapsed_s, temperature_c, culture=False, shaking_accel_m_s2=0.0, foam_fraction=0.0,
                  rnase_u_ul=0.0, chaotrope_molar=0.0):
    rate = degradation_rate(temperature_c, rnase_u_ul, chaotrope_molar)
    if not rate or not elapsed_s or not item.amount:
        return item
    return replace(item, properties=item.properties | {"integrity": item.properties["integrity"] * exp(-rate * elapsed_s)})


def _rna_context(well):
    return {"rnase_u_ul": state.concentration(well, RNASE), "chaotrope_molar": state.concentration(well, CHAOTROPE)}


_rna_exposure.context = _rna_context
_rna_exposure.context_reads = (RNASE, CHAOTROPE, state.LIQUID)

_BOUNDS = {"integrity": (0.0, 1.0)}
_rna_extinction_per_copy = {key: value * NG_PER_COPY for key, value in rna_extinction.items()}
state.register(state.ComponentType(TOTAL_RNA, "solute", "ng", properties={"integrity": 1.0}, property_bounds=_BOUNDS,
                               extinction_per_cm=rna_extinction, rules={"exposure": _rna_exposure},
                               description="Synthetic total RNA background of the cell population."))
for _name, _text in ((REPORTER_RNA, "Virtual reporter transcript, the RT-qPCR target."),
                     (SPIKE_RNA, "External synthetic RNA control; goes through reverse transcription.")):
    state.register(state.ComponentType(_name, "solute", "copies", properties={"integrity": 1.0}, property_bounds=_BOUNDS,
                                   extinction_per_cm=_rna_extinction_per_copy, rules={"exposure": _rna_exposure},
                                   description=_text))
state.register(state.ComponentType(GENOMIC_DNA, "solute", "ng",
                               properties={"integrity": 1.0, "locus_copies_per_ng": CELL_LOCI / CELL_GDNA_NG},
                               property_bounds={**_BOUNDS, "locus_copies_per_ng": (0.0, float("inf"))},
                               spectrum="uv_dsDNA", description="Synthetic genomic DNA; carries reporter-locus copies."))
state.register(state.ComponentType(DIGESTED_DNA, "solute", "ng", spectrum="uv_dsDNA",
                               description="DNase fragments of genomic DNA: absorb, do not bind silica or amplify."))
for _name, _text in ((REPORTER_CDNA, "Reporter cDNA from reverse transcription; the qPCR template."),
                     (SPIKE_CDNA, "cDNA of the external RNA control."),
                     (SPIKE_DNA, "External synthetic DNA control added straight to the qPCR reaction.")):
    state.register(state.ComponentType(_name, "solute", "copies", description=_text))
state.register(state.ComponentType(CHAOTROPE, "solute", "µmol", extinction_per_cm={"230": CHAOTROPE_A230},
                               description="Guanidinium-like lysis and binding salt (µmol; concentration in M)."))
state.register(state.ComponentType(ETHANOL, "solute", "µL", description="Wash ethanol (µL; concentration in v/v)."))
state.register(state.ComponentType(RNASE, "solute", "U", description="RNase activity (units; concentration in U/µL)."))
for _name, _bound in ON_SILICA.items():
    _free = state.component_type(_name)
    state.register(state.ComponentType(_bound, "particulate", _free.unit, properties=_free.properties,
                                   property_bounds=_free.property_bounds,
                                   description=f"{_name} bound to silica beads or a silica membrane."))
del _name, _text, _bound, _free


def chain_amounts(*wells_or_maps):
    """name -> total amount over wells, component maps and ledgers, with bound forms counted as free."""
    totals = {}
    for item in wells_or_maps:
        mapping = item.components if hasattr(item, "components") else item
        for name, value in mapping.items():
            amount = value.amount if hasattr(value, "amount") else value
            for free, bound in ON_SILICA.items():
                if name == bound:
                    name = free
            totals[name] = totals.get(name, 0.0) + amount
    return totals


def has_chain(well):
    return any(name in CHAIN_COMPONENTS for name in getattr(well, "components", state.EMPTY))


# ---------------------------------------------------------------- R1 lysis, ageing, retained aliquot

def released_by_lysis(well, *, lysis_buffer_ul, chaotrope_molar=LYSIS_MOLAR):
    """name -> amount that lysis of the well's cell population releases (with the buffer's chaotrope)."""
    item = well.components.get(state.CELLS)
    if item is None or not isfinite(lysis_buffer_ul) or lysis_buffer_ul <= 0 or not 0 <= chaotrope_molar < 10:
        raise ValueError("Lysis needs the synthetic cell population and a positive buffer volume")
    viable = item.amount * item.properties["viability"]
    expression = state.property_of(well, state.CELLS, "reporter_expression")
    return {TOTAL_RNA: viable * CELL_RNA_NG, REPORTER_RNA: viable * expression, GENOMIC_DNA: viable * CELL_GDNA_NG,
            RNASE: item.amount * CELL_RNASE, CHAOTROPE: lysis_buffer_ul * chaotrope_molar}


def _lyse(well, *, lysis_buffer_ul, chaotrope_molar=LYSIS_MOLAR):
    released = released_by_lysis(well, lysis_buffer_ul=lysis_buffer_ul, chaotrope_molar=chaotrope_molar)
    remaining = {name: value for name, value in well.components.items() if name != state.CELLS}
    return replace(well, volume_ul=well.volume_ul + lysis_buffer_ul,
                   components=state.combine(remaining, state.components(released)))


LYSIS = state.Operation("rna_lysis", _lyse, reads=(state.LIQUID, state.CELLS),
                        changes=(state.LIQUID, state.CELLS, TOTAL_RNA, REPORTER_RNA, GENOMIC_DNA, RNASE, CHAOTROPE))


def lyse(well, *, lysis_buffer_ul, chaotrope_molar=LYSIS_MOLAR):
    """Lyse the synthetic cell population with a chaotropic buffer; returns the lysate.

    Viable cells release total RNA, the reporter transcript (population-average copies per viable cell) and
    genomic DNA in proportion to their number; every cell releases RNase, which the chaotrope suppresses.
    The population is consumed (``released_by_lysis`` gives the released amounts)."""
    return LYSIS.apply(well, lysis_buffer_ul=lysis_buffer_ul, chaotrope_molar=chaotrope_molar)


def _hold(well, duration_s, temperature_c=None):
    for name in RNAS:
        if name in well.components:
            well = state.time_rule(name, "exposure").apply(well, elapsed_s=duration_s, temperature_c=temperature_c)
    return well


HOLD = state.Operation("rna_hold", _hold, reads=(*RNAS, RNASE, CHAOTROPE, state.LIQUID), changes=RNAS)


def hold(well, duration_s, temperature_c=None):
    """Degrade the RNA of one well over a period at one temperature, outside the integrated clock (the clock
    applies the same rule as the component's exposure rule). None means the reference temperature."""
    return HOLD.apply(well, duration_s=duration_s, temperature_c=temperature_c)


def retain_aliquot(well, volume_ul, *, frozen=True):
    """Take the time-zero aliquot from a homogeneous sample. A frozen aliquot holds FREEZER_C and does not
    degrade while it stays in freezer conditions (track its plate with that temperature on the clock)."""
    remaining, aliquot = withdraw(well, volume_ul)
    return remaining, replace(aliquot, temperature_c=FREEZER_C) if frozen else aliquot


class FreezerPosition:
    """A -20 °C storage position for retained time-zero aliquots (RNA plan R1).

    A carrier placed here advances on the integrated clock under freezer conditions (FREEZER_C), so a frozen
    aliquot does not degrade however long it stays; taken out, it continues under the conditions the caller
    gives (the bench or a device). It is a storage position, not a workstation: it has no jobs, settings or
    readings, so it is not a catalogue station; a task offers it as a place to put and take a plate. Advance
    the clock to the moment of the move before calling ``store`` or ``retrieve``."""

    conditions = Conditions(temperature_c=FREEZER_C)

    def __init__(self, clock):
        self.clock = clock
        self.stored = {}

    def store(self, plate):
        if plate.id in self.stored:
            raise ValueError(f"{plate.id} is already in the freezer")
        if plate.id in self.clock.tracked():
            self.clock.untrack(plate)
        self.clock.track(plate, lambda: self.conditions)
        self.stored[plate.id] = plate
        return plate

    def retrieve(self, plate, conditions):
        """Take ``plate`` out; ``conditions()`` gives its Conditions from now on."""
        if self.stored.pop(plate.id, None) is not plate:
            raise ValueError(f"{plate.id} is not in the freezer")
        self.clock.untrack(plate)
        self.clock.track(plate, conditions)
        return plate


def add_spike(well, name, copies):
    """Add an external control (SPIKE_RNA before RT, SPIKE_DNA straight to the qPCR reaction)."""
    if name not in (SPIKE_RNA, SPIKE_DNA) or not isfinite(copies) or copies < 0:
        raise ValueError("A spike is spike_rna or spike_dna with a nonnegative copy number")
    return replace(well, components=state.combine(well.components, state.components({name: copies})))


def contaminate(well, rnase_units):
    """Introduce RNase activity (for example from an ungloved touch or a contaminated reagent)."""
    return replace(well, components=state.combine(well.components, state.components({RNASE: rnase_units})))


def assemble(volume_ul, *portions, temperature_c=None):
    """A reaction well of ``volume_ul``: the portions' components plus water to the volume."""
    used = sum(portion.volume_ul for portion in portions)
    if used > volume_ul + 1e-9:
        raise ValueError("The portions exceed the reaction volume")
    return Well(volume_ul, 0.0, components=state.combine(*(portion.components for portion in portions)),
                temperature_c=temperature_c)


# ---------------------------------------------------------------- R2 silica purification

def hold_strength(well):
    """0 (low-salt elution buffer) to 1: how strongly the liquid of a well keeps nucleic acids on silica."""
    if well.volume_ul <= 0:
        return 0.0
    chaotrope = state.concentration(well, CHAOTROPE)
    ethanol = state.concentration(well, ETHANOL)
    return max(chaotrope ** HOLD_HILL / (chaotrope ** HOLD_HILL + BIND_HALF_M ** HOLD_HILL),
               ethanol ** HOLD_HILL / (ethanol ** HOLD_HILL + ETHANOL_HOLD_HALF ** HOLD_HILL))


def _silica_step(well, *, exchange, capacity_ng, buffer_hold=None):
    """One contact of the liquid of a well with its silica (bound forms ON_SILICA in the same well).

    Free nucleic acids bind in proportion to the hold strength, limited by the free capacity; bound ones are
    released by the wash loss, and much more when the liquid has little chaotrope or ethanol. Both use the
    state before the step, so every amount moves between its free and bound forms only (mass conserved).

    ``buffer_hold`` is the hold strength of the buffer this step applies (bind, wash or elution buffer). When
    given it sets binding and release, so residue carried in from the previous step (the membrane or bead
    film) ends up in the liquid but does not change recovery: recovery and residue carryover are independent
    variables (rna_rtqpcr_plan.md R2). Without it the hold strength of the whole well is used."""
    if not 0 <= exchange <= 1 or capacity_ng < 0:
        raise ValueError("Silica contact needs an exchange in [0, 1] and a nonnegative capacity")
    if buffer_hold is not None and not 0 <= buffer_hold <= 1:
        raise ValueError("buffer_hold must lie in [0, 1]")
    hold = hold_strength(well) if buffer_hold is None else buffer_hold
    relative = {name: GDNA_RELATIVE if name == GENOMIC_DNA else 1.0 for name in NUCLEIC_ACIDS}
    demand = sum(ng_of(name, well.amount(name)) * relative[name] for name in NUCLEIC_ACIDS)
    occupied = sum(ng_of(name, well.amount(bound)) for name, bound in ON_SILICA.items())
    uptake = exchange * BIND_MAX * hold
    if demand * uptake > 0:
        uptake *= min(1.0, max(0.0, capacity_ng - occupied) / (demand * uptake))
    release = exchange * (WASH_LOSS + (ELUTE_MAX - WASH_LOSS) * (1.0 - hold))
    moves = {}
    for name, bound in ON_SILICA.items():
        free_item, bound_item = well.components.get(name), well.components.get(bound)
        bind = free_item.amount * uptake * relative[name] if free_item else 0.0
        out = bound_item.amount * release if bound_item else 0.0
        if bind or out:
            moves[name] = (free_item, bound_item, bind, out)
    if not moves:
        return well
    out_map = dict(well.components)
    for name, (free_item, bound_item, bind, out) in moves.items():
        bound = ON_SILICA[name]
        free_left = replace(free_item, amount=free_item.amount - bind) if free_item else None
        bound_left = replace(bound_item, amount=bound_item.amount - out) if bound_item else None
        to_bound = state.ComponentState(bind, free_item.properties) if bind else None
        to_free = state.ComponentState(out, bound_item.properties) if out else None
        out_map[name] = state.merge(free_left, to_free) or state.ComponentState(0.0, (free_item or bound_item).properties)
        out_map[bound] = state.merge(bound_left, to_bound) or state.ComponentState(0.0, (free_item or bound_item).properties)
    return replace(well, components=state.components(out_map))


SILICA_COMPONENTS = (*NUCLEIC_ACIDS, *ON_SILICA.values())
SILICA_STEP = state.Operation("rna_silica_step", _silica_step, reads=(state.LIQUID, CHAOTROPE, ETHANOL, *SILICA_COMPONENTS),
                            changes=SILICA_COMPONENTS)


def bead_capacity_ng(beads_mg):
    return beads_mg * BEAD_CAPACITY_NG_MG


def on_silica(well):
    """True when a well holds a nucleic acid of the chain, free or bound (the opt-in of the silica rules)."""
    return any(name in getattr(well, "components", state.EMPTY) for name in SILICA_COMPONENTS)


def dnase_fraction(units_per_ul, hold_s):
    if units_per_ul < 0 or hold_s < 0:
        raise ValueError("DNase needs nonnegative units and time")
    return -expm1(-DNASE_PER_U_S * units_per_ul * hold_s)


def _digest(well, fraction, names):
    changes = {}
    for name in names:
        item = well.components.get(name)
        if item and fraction:
            changes[name] = replace(item, amount=item.amount * (1.0 - fraction))
            changes[DIGESTED_DNA] = state.merge(changes.get(DIGESTED_DNA, well.components.get(DIGESTED_DNA)),
                                              state.state(DIGESTED_DNA, item.amount * fraction))
    return replace(well, components=state.components({**well.components, **changes})) if changes else well


def dnase_mix(volume_ul):
    """The on-membrane DNase reaction mix: enough salt (DNASE_BUFFER_MOLAR) to keep RNA bound to silica."""
    return Well(volume_ul, 0.0, components=state.components({CHAOTROPE: volume_ul * DNASE_BUFFER_MOLAR}))


def dnase_digest(well, *, units, hold_s):
    """In-solution DNase: free genomic DNA becomes DIGESTED_DNA fragments (mass conserved, not amplifiable)."""
    if well.volume_ul <= 0:
        raise ValueError("DNase digestion needs liquid")
    return _digest(well, dnase_fraction(units / well.volume_ul, hold_s), (GENOMIC_DNA,))


class SpinColumnPlate:
    """A 96-well silica membrane plate stacked on a collection plate, spun in the plate centrifuge.

    ``wells`` holds the liquid loaded above each membrane (what the centrifuge sees as the plate),
    ``membrane`` the liquid film and bound nucleic acids in each membrane, ``collection`` the flow-through
    (or the eluate after ``swap_collection``) below it. Every spin passes the loaded liquid through the
    membrane: nucleic acids bind or release (``silica_step``), then the liquid drains except a film that
    shrinks with g times seconds; ethanol in the film evaporates while it spins. The ledger keeps discarded
    flow-through and evaporated ethanol, so every amount is in exactly one place."""

    format = "microplate_96"

    def __init__(self, plate_id, *, well_area_mm2=32.0):
        self.id = plate_id
        self.seal = "none"
        self.well_area_mm2 = well_area_mm2
        self.well_capacity_ul = COLUMN_CAPACITY_UL
        self.wells = {}
        self.membrane = {}
        self.collection = {}
        self.ledger = {"waste": {}, "evaporated_ethanol_ul": 0.0, "spins": []}

    def load(self, column, liquid):
        top = self.wells.get(column, Well(0.0, 0.0))
        if top.volume_ul + liquid.volume_ul > COLUMN_CAPACITY_UL:
            raise ValueError("The load exceeds the column capacity")
        self.wells[column] = Well(top.volume_ul + liquid.volume_ul, 0.0,
                                  components=state.combine(top.components, liquid.components))

    def film(self, column):
        return self.membrane.get(column, Well(0.0, 0.0))

    def spin_through(self, rcf_g, elapsed_s):
        """Centrifuge hook (plate_devices.Centrifuge): one spin of every column; returns the hidden ledger."""
        record = {}
        target = FILM_MIN_UL + FILM_EXTRA_UL * exp(-rcf_g * elapsed_s / FILM_G_S)
        for column in sorted(set(self.wells) | set(self.membrane)):
            top, film = self.wells.pop(column, Well(0.0, 0.0)), self.film(column)
            pool = Well(film.volume_ul + top.volume_ul, 0.0, components=state.combine(film.components, top.components))
            if top.volume_ul > 0:
                # The loaded buffer sets binding or release; the film's residue only dilutes into it.
                pool = SILICA_STEP.apply(pool, exchange=1.0, capacity_ng=COLUMN_CAPACITY_NG,
                                         buffer_hold=hold_strength(top))
            keep_ul = min(pool.volume_ul, target)
            drained_ul = pool.volume_ul - keep_ul
            bound = {name: item for name, item in pool.components.items() if name in ON_SILICA.values()}
            liquid = {name: item for name, item in pool.components.items() if name not in bound}
            kept, drained = state.split(state.components(liquid), drained_ul / pool.volume_ul) if pool.volume_ul else (
                state.EMPTY, state.EMPTY)
            ethanol = kept.get(ETHANOL)
            evaporated = ethanol.amount * -expm1(-elapsed_s / SPIN_DRY_S) if ethanol else 0.0
            kept_map = dict(kept)
            if evaporated:
                kept_map[ETHANOL] = replace(ethanol, amount=ethanol.amount - evaporated)
                self.ledger["evaporated_ethanol_ul"] += evaporated
            film_ul = max(0.0, keep_ul - evaporated)
            self.membrane[column] = Well(film_ul, 0.0, components=state.combine(kept_map, bound))
            below = self.collection.get(column, Well(0.0, 0.0))
            self.collection[column] = Well(below.volume_ul + drained_ul, 0.0,
                                           components=state.combine(below.components, drained))
            record[column] = {"drained_ul": drained_ul, "film_ul": film_ul, "evaporated_ethanol_ul": evaporated}
        self.ledger["spins"].append({"rcf_g": rcf_g, "elapsed_s": elapsed_s})
        return record

    def air_dry(self, seconds):
        """Open-lid drying at the bench: ethanol leaves the membrane film."""
        for column, film in sorted(self.membrane.items()):
            ethanol = film.components.get(ETHANOL)
            if ethanol and seconds > 0:
                lost = ethanol.amount * -expm1(-seconds / AIR_DRY_S)
                self.ledger["evaporated_ethanol_ul"] += lost
                self.membrane[column] = Well(max(0.0, film.volume_ul - lost), 0.0, components=state.components(
                    {**film.components, ETHANOL: replace(ethanol, amount=ethanol.amount - lost)}))

    def dnase_on_column(self, column, *, units, volume_ul, hold_s):
        """On-membrane DNase: bound genomic DNA becomes fragments in the DNase mix, which washes away."""
        film = self.film(column)
        fraction = dnase_fraction(units / (volume_ul + film.volume_ul), hold_s)
        digested = _digest(film, fraction, (ON_SILICA[GENOMIC_DNA], GENOMIC_DNA))
        self.membrane[column] = digested
        self.load(column, dnase_mix(volume_ul))

    def discard_flow_through(self):
        """Empty the collection plate into the waste ledger (between bind and wash spins)."""
        for well in self.collection.values():
            for name, amount in chain_amounts(well).items():
                self.ledger["waste"][name] = self.ledger["waste"].get(name, 0.0) + amount
            self.ledger["waste"]["liquid_ul"] = self.ledger["waste"].get("liquid_ul", 0.0) + well.volume_ul
        self.collection = {}

    def swap_collection(self):
        """Put a clean collection plate under the columns (before elution); returns the old contents."""
        old, self.collection = self.collection, {}
        return old

    def inventory(self):
        """Every amount of the chain on this plate, membranes, collection and ledgers (mass balance)."""
        places = [*self.wells.values(), *self.membrane.values(), *self.collection.values(), self.ledger["waste"]]
        totals = chain_amounts(*places)
        totals.pop("liquid_ul", None)
        totals[ETHANOL] = totals.get(ETHANOL, 0.0) + self.ledger["evaporated_ethanol_ul"]
        return totals


# ---------------------------------------------------------------- R4 reverse transcription

def draw_rt_efficiencies(seed):
    """Hidden per-target RT efficiency (θ) of one instance: the reporter and the spike RNA draw separately."""
    return {name: Random(f"rna-chain:rt:{seed}:{name}").uniform(*RT_RANGE) for name in CDNA_OF}


def rt_inhibition(well):
    """Fraction of the RT yield left by residues in the RT reaction (chaotrope and ethanol)."""
    return 1.0 / (1.0 + state.concentration(well, CHAOTROPE) / RT_CHAOTROPE_M
                  + state.concentration(well, ETHANOL) / RT_ETHANOL)


def qpcr_inhibition(well):
    """Fraction of the per-cycle efficiency left by residues in the qPCR reaction (separate constants)."""
    return 1.0 / (1.0 + state.concentration(well, CHAOTROPE) / QPCR_CHAOTROPE_M
                  + state.concentration(well, ETHANOL) / QPCR_ETHANOL)


def rt_completion(temperature_c, hold_s):
    if not isfinite(temperature_c) or not isfinite(hold_s) or hold_s < 0:
        raise ValueError("RT needs a finite temperature and a nonnegative hold")
    activity = exp(-((temperature_c - RT_OPT_C) / RT_WIDTH_C) ** 2)
    return -expm1(-hold_s * activity / RT_TAU_S)


def _reverse_transcribe(well, *, efficiency_theta, enzyme=True, temperature_c=RT_OPT_C, hold_s=RT_HOLD_S):
    """RNA to cDNA in one RT reaction well. The RNA ledger and genomic DNA are unchanged (gDNA bypasses RT);
    without enzyme (no-RT control) no cDNA forms. cDNA copies never exceed the RNA copies.

    ``efficiency_theta`` is the hidden RT efficiency: one fraction for every target, or a mapping
    {reporter_rna, spike_rna} -> fraction (``draw_rt_efficiencies``)."""
    if well.components.keys() & set(CDNA_OF.values()):
        raise ValueError("This well already holds cDNA")
    efficiencies = (efficiency_theta if isinstance(efficiency_theta, dict)
                    else dict.fromkeys(CDNA_OF, efficiency_theta))
    completion = rt_completion(temperature_c, hold_s) if enzyme else 0.0
    inhibition = rt_inhibition(well)
    made = {}
    for name, cdna in CDNA_OF.items():
        item = well.components.get(name)
        if item is None:
            continue
        efficiency = efficiencies[name]
        if not 0 <= efficiency <= 1:
            raise ValueError("RT efficiencies are fractions")
        made[cdna] = item.amount * efficiency * item.properties["integrity"] ** RT_INTEGRITY_EXP * inhibition * completion
    return replace(well, components=state.combine(well.components, made)) if any(made.values()) else well


REVERSE_TRANSCRIPTION = state.Operation("reverse_transcription", _reverse_transcribe,
                                      reads=(state.LIQUID, CHAOTROPE, ETHANOL, *CDNA_OF), changes=tuple(CDNA_OF.values()))


def reverse_transcribe(well, *, efficiency_theta, enzyme=True, temperature_c=RT_OPT_C, hold_s=RT_HOLD_S):
    """RT as a pure transform (see _reverse_transcribe); enzyme=False is the no-RT control."""
    return REVERSE_TRANSCRIPTION.apply(well, efficiency_theta=efficiency_theta, enzyme=enzyme,
                                       temperature_c=temperature_c, hold_s=hold_s)


def run_reverse_transcription(incubator, plate, wells, *, temperature_c, hold_s, efficiency_theta, no_rt_wells=(),
                              now_s=None):
    """Run the RT program as a thermal hold on a plate incubator (plate_devices.PlateIncubator) and convert the
    named wells at the end of the job with the chamber temperature and the elapsed time. Wells in
    ``no_rt_wells`` are no-RT controls (no enzyme). Returns the job record."""
    incubator.open_door()
    incubator.load_plate(plate)
    incubator.close_door()
    job_id = incubator.incubate(temperature_c, hold_s, now_s=now_s)
    incubator.advance_to(incubator.job_result(job_id)["expected_finish_s"])
    job = incubator.job_result(job_id)
    incubator.open_door()
    incubator.unload_plate()
    if job["status"] != "completed":
        return job
    chamber_c = max(job["parameters"]["temperature_c"],
                    incubator.parameters["ambient_temperature_c"] + incubator.parameters["min_above_ambient_c"])
    for name in wells:
        plate.wells[name] = reverse_transcribe(plate.wells[name], temperature_c=chamber_c, hold_s=job["elapsed_s"],
                                               efficiency_theta=efficiency_theta, enzyme=name not in no_rt_wells)
    return job


# ---------------------------------------------------------------- R5 qPCR template from the sample state

def template_copies(well, assay):
    """Amplifiable copies of one assay in a qPCR reaction well.

    reporter   reporter cDNA plus intact reporter-locus copies on genomic DNA (gDNA needs no RT)
    spike_rna  cDNA of the external RNA control (it went through RT)
    spike_dna  the external DNA control added straight to the qPCR reaction"""
    if assay == "reporter":
        copies = well.amount(REPORTER_CDNA)
        if GENOMIC_DNA in well.components:
            copies += (well.amount(GENOMIC_DNA) * well.property(GENOMIC_DNA, "locus_copies_per_ng")
                       * well.property(GENOMIC_DNA, "integrity"))
        return copies
    if assay == "spike_rna":
        return well.amount(SPIKE_CDNA)
    if assay == "spike_dna":
        return well.amount(SPIKE_DNA)
    raise ValueError(f"Unknown assay {assay!r}; use one of {', '.join(ASSAY_TARGETS)}")


def template_amount(copies):
    """RealTimePCR template units of a copy number (RealTimePCR.run_qpcr amounts and standards)."""
    return copies / COPIES_PER_UNIT


def qpcr_template(well, assay="reporter"):
    """(template copies, qPCR inhibition factor) of one assay in a reaction well. The factor multiplies the
    per-cycle efficiency; residues inhibit with the qPCR constants only (RT inhibition is already in the cDNA)."""
    return template_copies(well, assay), qpcr_inhibition(well)


def qpcr_reaction(well, assay):
    """(template amount, per-cycle efficiency) for RealTimePCR.run_template_qpcr(template=qpcr_reaction)."""
    copies, inhibition = qpcr_template(well, assay)
    return template_amount(copies), value("qpcr.reference_efficiency") * inhibition


# ---------------------------------------------------------------- R2 purification as one transform

KIT = "selection rule of this project for a generic silica RNA kit protocol (assumption)"
BINDING_ETHANOL = _chain("protocol.binding_ethanol_fraction", 0.7, "v/v",
                         "结合前加入等体积乙醇的浓度，决定结合时的乙醇比例", KIT)
WASH1_UL = _chain("protocol.wash1_ul", 500.0, "µL", "第一次洗涤（含胍盐）的体积", KIT)
WASH1_MOLAR = _chain("protocol.wash1_chaotrope_molar", 1.0, "M", "第一次洗涤液的胍盐浓度", KIT)
WASH1_ETHANOL = _chain("protocol.wash1_ethanol_fraction", 0.35, "v/v", "第一次洗涤液的乙醇比例", KIT)
WASH2_UL = _chain("protocol.wash2_ul", 500.0, "µL", "后续乙醇洗涤的体积", KIT)
WASH2_ETHANOL = _chain("protocol.wash2_ethanol_fraction", 0.8, "v/v", "后续洗涤液的乙醇比例", KIT)
ELUTION_UL = _chain("protocol.elution_ul", 50.0, "µL", "洗脱体积，决定洗脱液浓度", KIT)
SPIN_RCF_G = _chain("protocol.column_spin_rcf_g", 3000.0, "×g", "离心柱每次离心的离心力（板式离心机上限）", KIT)
SPIN_S = _chain("protocol.column_spin_s", 60.0, "s", "离心柱每次离心的时间", KIT)
DNASE_UNITS = _chain("protocol.dnase_units", 27.0, "U", "柱上或磁珠上 DNase 的用量", KIT)
DNASE_UL = _chain("protocol.dnase_ul", 80.0, "µL", "DNase 反应液体积", KIT)
DNASE_S = _chain("protocol.dnase_s", 900.0, "s", "DNase 孵育时间", KIT)
BEADS_MG = _chain("protocol.beads_mg", 1.0, "mg", "磁珠法每份样品的磁珠量", KIT)
BEAD_FILM_UL = _chain("beads.film_ul", 2.0, "µL", "每次磁分离后随磁珠带走的液膜体积",
                      "same value as the KingFisher bead film of cell_bead_devices (beads.residual_film, assumption)")
BEAD_EXCHANGE = _chain("beads.contact_exchange", 0.95, "1", "手动磁珠法每次混匀的接触程度（结合、洗涤、洗脱）", VARON)


def binding_mix(lysate, *, ethanol_fraction=BINDING_ETHANOL):
    """Lysate plus an equal volume of ethanol at ``ethanol_fraction`` (binding conditions)."""
    return Well(2 * lysate.volume_ul, 0.0, temperature_c=lysate.temperature_c, components=state.combine(
        lysate.components, state.components({ETHANOL: lysate.volume_ul * ethanol_fraction})))


def wash_buffer(volume_ul, *, chaotrope_molar=0.0, ethanol_fraction=WASH2_ETHANOL):
    return Well(volume_ul, 0.0, components={CHAOTROPE: volume_ul * chaotrope_molar, ETHANOL: volume_ul * ethanol_fraction})


def wash_buffers(washes):
    """The wash sequence of the generic kit: a chaotrope wash first, ethanol washes after it."""
    return [wash_buffer(WASH1_UL, chaotrope_molar=WASH1_MOLAR, ethanol_fraction=WASH1_ETHANOL) if index == 0
            else wash_buffer(WASH2_UL) for index in range(washes)]


def _add(totals, amounts):
    for name, amount in amounts.items():
        totals[name] = totals.get(name, 0.0) + amount


def _column_purify(lysate, *, washes, dry_s, dnase):
    column = SpinColumnPlate("purify")
    mix = binding_mix(lysate)
    portions = max(1, -int(-mix.volume_ul // (COLUMN_CAPACITY_UL - FILM_MIN_UL - FILM_EXTRA_UL)))
    rest = mix
    for index in range(portions):
        if index == portions - 1:
            portion = rest
        else:
            rest, portion = withdraw(rest, mix.volume_ul / portions)
        column.load("A1", portion)
        column.spin_through(SPIN_RCF_G, SPIN_S)
        column.discard_flow_through()
    added = chain_amounts(state.components({ETHANOL: lysate.volume_ul * BINDING_ETHANOL}))
    buffers = wash_buffers(washes)
    if dnase:
        column.dnase_on_column("A1", units=DNASE_UNITS, volume_ul=DNASE_UL, hold_s=DNASE_S)
        _add(added, chain_amounts(dnase_mix(DNASE_UL)))
        buffers = buffers or [wash_buffer(WASH1_UL, chaotrope_molar=WASH1_MOLAR, ethanol_fraction=WASH1_ETHANOL)]
    for buffer in buffers:
        column.load("A1", buffer)
        _add(added, chain_amounts(buffer))
        column.spin_through(SPIN_RCF_G, SPIN_S)
        column.discard_flow_through()
    if dry_s:
        column.spin_through(SPIN_RCF_G, dry_s)
        column.discard_flow_through()
    column.swap_collection()
    column.load("A1", Well(ELUTION_UL, 0.0))
    column.spin_through(SPIN_RCF_G, SPIN_S)
    eluate = column.collection.get("A1", Well(0.0, 0.0))
    waste = {"method": "column", "flow_through": dict(column.ledger["waste"]),
             "support": chain_amounts(column.membrane.get("A1", Well(0.0, 0.0))),
             "evaporated": {ETHANOL: column.ledger["evaporated_ethanol_ul"]}, "added": added}
    return eluate, waste


def _separate(well, film_ul):
    """Magnetic separation: (support with bound forms and a liquid film, supernatant)."""
    bound = {name: item for name, item in well.components.items() if name in ON_SILICA.values()}
    liquid = {name: item for name, item in well.components.items() if name not in bound}
    keep = min(film_ul, well.volume_ul)
    film, supernatant = state.split(state.components(liquid), 1.0 - keep / well.volume_ul) if well.volume_ul else (
        state.EMPTY, state.EMPTY)
    return (Well(keep, 0.0, components=state.combine(film, bound)),
            Well(well.volume_ul - keep, 0.0, components=supernatant))


def _bead_purify(lysate, *, washes, dry_s, dnase):
    capacity = bead_capacity_ng(BEADS_MG)
    flow, evaporated = {}, 0.0
    added = chain_amounts(state.components({ETHANOL: lysate.volume_ul * BINDING_ETHANOL}))
    well = SILICA_STEP.apply(binding_mix(lysate), exchange=BEAD_EXCHANGE, capacity_ng=capacity)
    support, supernatant = _separate(well, BEAD_FILM_UL)
    _add(flow, chain_amounts(supernatant))
    buffers = wash_buffers(washes)
    if dnase:
        support = _digest(support, dnase_fraction(DNASE_UNITS / (DNASE_UL + support.volume_ul), DNASE_S),
                          (ON_SILICA[GENOMIC_DNA], GENOMIC_DNA))
        support = Well(support.volume_ul + DNASE_UL, 0.0, components=support.components)
        buffers = buffers or [wash_buffer(WASH1_UL, chaotrope_molar=WASH1_MOLAR, ethanol_fraction=WASH1_ETHANOL)]
    for buffer in buffers:
        _add(added, chain_amounts(buffer))
        well = Well(support.volume_ul + buffer.volume_ul, 0.0, components=state.combine(support.components, buffer.components))
        support, supernatant = _separate(SILICA_STEP.apply(well, exchange=BEAD_EXCHANGE, capacity_ng=capacity,
                                                           buffer_hold=hold_strength(buffer)), BEAD_FILM_UL)
        _add(flow, chain_amounts(supernatant))
    ethanol = support.components.get(ETHANOL)
    if dry_s and ethanol:
        evaporated = ethanol.amount * -expm1(-dry_s / AIR_DRY_S)
        support = Well(max(0.0, support.volume_ul - evaporated), 0.0, components=state.components(
            {**support.components, ETHANOL: replace(ethanol, amount=ethanol.amount - evaporated)}))
    well = Well(support.volume_ul + ELUTION_UL, 0.0, components=support.components)
    beads, eluate = _separate(SILICA_STEP.apply(well, exchange=BEAD_EXCHANGE, capacity_ng=capacity,
                                                buffer_hold=hold_strength(Well(ELUTION_UL, 0.0))), BEAD_FILM_UL)
    waste = {"method": "beads", "flow_through": flow, "support": chain_amounts(beads),
             "evaporated": {ETHANOL: evaporated}, "added": added}
    return eluate, waste


def purify(well, recovery=None, *, method=None, washes=2, dry_s=120.0, dnase=False):
    """Purification.

    ``purify(well, recovery)`` is the pilot's synthetic cleanup (above, unchanged). With ``method`` ("column"
    or "beads") the lysate goes through a generic silica kit protocol: binding with ethanol, an optional
    DNase step, ``washes`` washes (a chaotrope wash, then ethanol washes), drying for ``dry_s`` (a dry spin
    on the column, air drying of the beads), and a 50 µL low-salt elution. Returns (eluate, waste_record):
    the record lists the flow-through, what stays on the support, evaporated ethanol and the buffers added,
    so eluate plus waste equals the lysate plus the additions for every component."""
    if method is None:
        if recovery is None:
            raise ValueError("Give the pilot recovery or a purification method")
        return _pilot_purify(well, recovery)
    if recovery is not None or method not in ("column", "beads") or type(washes) is not int or washes < 0 or (
            not isfinite(dry_s) or dry_s < 0):
        raise ValueError("purify needs method 'column' or 'beads', a nonnegative wash count and drying time")
    return (_column_purify if method == "column" else _bead_purify)(well, washes=washes, dry_s=dry_s, dnase=bool(dnase))
