"""DNA chain clock operators of batch B1a step 3 (docs/design/dna_chain_design.md sections 3.2 to 3.4).

Five well-level operators that DnaChainClock (dna_chain_workcell.py) applies on its 10 s reaction grid, at the
well temperature outside a CFX job and at the block temperature inside one (the same step function, section
2.1.2). Each piece of a grid step is one explicit substep of its own length, so the cuts depend on the absolute
grid only (S18). Every operator may change components it is not registered on; each declares what it reads and
changes (sample_state.Operation).

Temperature factor shared by every enzyme rule (section 3.2):

    q(T) = 0                          T <= degradation.frozen_c (rna_workflow, 0 C)
         = Q10 ** ((T - 37) / 10)     frozen_c < T <= 37
         = 1                          T > 37

IVT (on t7_rnap), per piece of length dt:

    E = U * activity * lot_activity             active T7 units
    P = X * pi / V                              uM (pmol/uL): X pmol of amplicon, pi its promoter_intact_fraction
    N = ntp / V                                 mM of each NTP
    r = k_txn (L_ref / L_rna) q(T) E P / (P + K_T) N / (N + K_N) (1 - p_pre)    full-length transcripts, pmol/s
    (L_ref / L_rna: elongation at a fixed nucleotide rate, so the RNA mass made per enzyme does not depend on the
    transcript length; added in step 3 for the length fit of k_txn to the E2040 yields, see dna_ivt.k_txn)
    initiations r0 = r / (1 - p_pre); short r0 p_pre (log-uniform length on [l_min, L_rna]); abortive r0 a_ab
    NTP use (each) = (L_rna full + mean_short short + l_ab abortive) / 4, rationed so it never goes below zero
    activity <- activity exp(-k_in(T) dt),  k_in(T) = k_in37 exp(beta (T - 37)),  0 when frozen
    The plasmid has no T7 promoter (it comes with the forward primer tail), so only the amplicon is transcribed.

DNase I (on dnase_i):  every DNA species X <- X exp(-k_DN u q(T) dt), u = U activity lot_activity / V; free
primers at dnase.ssdna_relative times that rate; the digested mass goes to dna_fragments (log-uniform below
dnase.fragment_max_nt). RNA is not touched. Activity heat-kills above dnase.heat_kill_min_c.

ExoSAP (on exosap):  primers (Exo I) and dNTP (SAP) first order, each with its own rate per U/uL times q(T);
activity heat-kills above exosap.heat_kill_min_c. Digested primers and dephosphorylated dNTP leave the ledger.

RNA degradation (exposure, on the three RNA species): k = rna_workflow.degradation_rate(T, RNase U/uL,
chaotrope M) is the break rate of a reference transcript of dna_samples.TRANSCRIPT_NT; one cut per break at a
uniform position, so a molecule of length l breaks at k l / L_ref and its mass goes to lengths below l with
cumulative share (l' / l)**2. Full-length mass moves into rna_short; short and abortive pieces move down the bins
of rna_short. Total RNA mass is conserved; the integrity is a derived evaluator quantity (transcript_integrity).

XTerminator (exposure, on xterminator):  free dye terminator D <- D exp(-a dt / (a_ref tau_X)), a the shaking
acceleration of the piece's conditions (0 on the bench and on the CFX block).

All amounts and the derived integrity are evaluator state; nothing here is public.
"""

from dataclasses import replace
from math import exp, expm1, log, log10

from labdojo.simulator import dna_process
from labdojo.simulator import dna_samples as dna
from labdojo.simulator import rna_workflow
from labdojo.simulator import sample_state as state
from labdojo.simulator.device_commands import ValidationError


DESIGN = "docs/design/dna_chain_design.md"
CHECKED = "checked online in the parameter review of 2026-11-29"
NEB_E2040 = ("NEB HiScribe T7 High Yield RNA Synthesis Kit (E2040) manual: 10 mM each NTP, 1 ug template, 20 uL, "
             "37 C for 2 h, incubation at 35 to 40 C without loss of yield; Fig. 2 about 160, 180 and 200 ug at "
             "120 min for 0.3, 0.8 and 1.8 kb templates; DNase step (page 5, step 4) adds 30 uL water and 2 uL "
             f"DNase I (M0303 or M0570, 2 U/uL, so 4 U), 15 min at 37 C ({CHECKED})")
ARNOLD = ("Arnold et al. 2001 (T7 RNA polymerase kinetics), Table I: K_m for NTP 0.033 to 0.076 mM, promoter "
          f"K_m 6.3 +- 2.6 nM ({CHECKED}); measured under assay conditions that differ from a 10 mM-NTP kit reaction")
EXOSAP_IT = ("Applied Biosystems ExoSAP-IT PCR Product Cleanup Reagent protocol: 2 uL reagent per 5 uL PCR product, "
             f"37 C 15 min, then 80 C 15 min to inactivate ({CHECKED})")
XTERMINATOR_GUIDE = ("Applied Biosystems BigDye XTerminator Purification Kit quick reference 4383427 Rev. C: 96-well "
                     f"plates 1,800 rpm for 20 min, 384-well 2,000 rpm for 30 min ({CHECKED}); the acceleration "
                     f"equivalence with the KS 4000 i orbit is itself an assumption ({DESIGN} §5.1 B-16)")
PARAMETERS = {}


def _p(name, value_, unit, evidence, source, affects):
    PARAMETERS[name] = {"range" if isinstance(value_, tuple) else "value": value_, "unit": unit,
                        "evidence": evidence, "source": source, "affects": affects}
    return value_


# ------------------------------------------------------------------------------------------- shared
Q10 = _p("dna_ivt.q10", 2.0, "1", "assumption",
         f"{DESIGN} §3.4: no primary data. Used by the DNase and ExoSAP rules below 37 C (IVT has its own, "
         "dna_ivt.ivt_q10); above 37 C q = 1 and heat only acts through the inactivation terms (section 3.2).",
         "DNase 与 ExoSAP 在 37 °C 以下的温度因子")
IVT_Q10 = _p("dna_ivt.ivt_q10", 1.3, "1", "assumption",
             "Q10 of the T7 transcription rate below 37 C, separate from dna_ivt.q10 (coordinator decision after "
             "the B1a code review). Calibrated by this project to the NEB E2040 manual (page 5, step 4: 35 to 40 C "
             "for 2 h without a loss of yield): the default recipe gives 0.964 of the 37 C 2 h yield at 35 C "
             "(1.2: 0.980, 1.4: 0.950, 2.0: 0.885). No primary Q10 for T7 RNAP; 22 C runs at 0.74 of the 37 C "
             "2 h yield.", "T7 转录速率在 37 °C 以下的温度因子")
REFERENCE_C = _p("dna_ivt.reference_c", 37.0, "°C", "assumption",
                 f"Reference and cap of q(T) ({DESIGN} §3.2); the kit protocols incubate at 37 C.",
                 "q(T) 的参考温度，高于它 q = 1")
NO_TEMPERATURE_C = _p("dna_ivt.no_temperature_c", rna_workflow.DEGRADATION_REF_C, "°C", "assumption",
                      "A well without a temperature in a workcell without an environment is taken at the room "
                      "temperature that rna_workflow.degradation_rate uses for the same case (degradation.ref_c).",
                      "无温度信息时酶规则取的温度")
FROZEN_C = rna_workflow.FROZEN_C  # registered as rna_chain.degradation.frozen_c; reused, not registered again


def q_factor(temperature_c, q10=None):
    """q(T) of design section 3.2; ``q10`` defaults to dna_ivt.q10 (DNase, ExoSAP), IVT passes IVT_Q10."""
    temperature = _temperature(temperature_c)
    if q10 is not None:
        dna_process._check_number("q10", q10, positive=True)
    if temperature <= FROZEN_C:
        return 0.0
    if temperature > REFERENCE_C:
        return 1.0
    return (Q10 if q10 is None else q10) ** ((temperature - REFERENCE_C) / 10.0)


def _temperature(temperature_c):
    dna_process._check_temperature(temperature_c)
    return NO_TEMPERATURE_C if temperature_c is None else temperature_c


RNA_NT_G_MOL = rna_workflow.NT_MASS  # rna_chain.ribonucleotide_mass_g_mol (spec), reused


def _rna_ng(pmol, length_nt):
    return pmol * length_nt * RNA_NT_G_MOL * 1e-3


# ------------------------------------------------------------------------------------------- IVT parameters
REFERENCE_NT = _p("dna_ivt.reference_length_nt", dna.TRANSCRIPT_NT, "nt", "assumption",
                  "Transcript length at which k_txn is quoted; the rate per enzyme scales with reference / L_rna "
                  "(fixed nucleotide elongation rate). Chosen as the 480 nt run-off transcript of the chain.",
                  "k_txn 的参考转录本长度")
K_TXN = _p("dna_ivt.k_txn", 0.105, "pmol/(s·U)", "fitted",
           f"Fitted by this project to {NEB_E2040.split(':')[0]} Fig. 2: about 160, 180 and 200 ug at 120 min for "
           "0.3, 0.8 and 1.8 kb transcripts. The rate scales with 1 / L_rna (dna_ivt.reference_length_nt), so the "
           "default recipe (2 U of mix, 1 ug template, 37 C) gives nearly the same mass for every length; the least-"
           "squares mass over the three points is about 177 ug, reached at 480 nt with 0.105. The model then gives "
           "180.0, 177.5, 173.1 and 160.7 ug at 2 h for 0.3, 0.48, 0.8 and 1.8 kb (residuals +12.5 %, -3.8 %, "
           "-19.7 % at the three vendor points; long templates lose because 1 ug holds fewer promoters). The "
           "vendor's rise with length is not reproduced. "
           "validate_dna_ivt_model prints the time table.", "IVT 全长转录本生成速率常数（参考长度下）")
K_TEMPLATE_UM = _p("dna_ivt.k_template_um", 0.0063, "µM", "measured",
                   f"{ARNOLD}. P is in uM (pmol/uL), so 6.3 nM is written 0.0063 uM (design section 3.4 had 5 nM).",
                   "启动子浓度的半饱和常数 K_T")
K_NTP_MM = _p("dna_ivt.k_ntp_mm", 0.06, "mM", "measured",
              f"{ARNOLD}; 0.06 mM taken inside 0.033 to 0.076 mM (design section 3.4 had 0.5 mM). Sets how sharply "
              "NTP exhaustion stops the run.", "NTP 的半饱和常数 K_N")
K_IN_37 = _p("dna_ivt.k_in_37_per_s", log(2.0) / (4 * 3600.0), "1/s", "assumption",
             f"ln 2 / 4 h at 37 C ({DESIGN} §3.4); no primary data. Meaningful near 37 to 42 C only: above "
             "40 C the exponential in dna_ivt.beta_per_c is an uncalibrated extrapolation (Toyobo T7 RNA "
             "polymerase Example 1 shows about 10 % activity after 5 min at 48 C, the model keeps 97.5 %). Any "
             "later trap that relies on heat inactivation of T7 RNAP is not supported until a two-stage "
             "inactivation is calibrated.", "T7 RNAP 在 37 °C 的失活速率")
BETA = _p("dna_ivt.beta_per_c", 0.05, "1/°C", "assumption",
          f"Calibrated by this project to {NEB_E2040.split(':')[0]}: 37 to 40 C for 2 h without a loss of yield. "
          "With 0.05 per C the default recipe gives 172.9 ug at 40 C against 177.5 ug at 37 C after 2 h (-2.6 %, "
          "inside the 5 % of validate_dna_ivt_model check_calibration); 0.1 gives -5.4 % and the old 0.35 per C, "
          f"which left about 37 % activity after 2 h at 40 C, is not used ({DESIGN} §3.4). The 35 C side is "
          "met through dna_ivt.ivt_q10 (1.3). Above 40 C the exponential is an uncalibrated extrapolation: a single "
          "exponential cannot meet both 40 C for 2 h without loss and the Toyobo point of about 10 % left after "
          "5 min at 48 C (the model keeps 97.5 %). Any later trap that relies on heat inactivation of T7 RNAP is not "
          "supported until a two-stage inactivation is calibrated.", "T7 RNAP 失活随温度上升的斜率（40 °C 以上为未标定外推）")
LAMBDA_T7 = _p("dna_ivt.lambda_t7", (0.5, 1.05), "1", "assumption",
               f"Hidden T7 lot factor stored as t7_rnap lot_activity ({DESIGN} sections 3.4 and 4.3: tiers 1.0, 0.97, "
               "0.5); S4 distribution chosen by this project.", "T7 批次活性（隐藏）")
P_PREMATURE = _p("dna_ivt.p_premature", (0.02, 0.15), "1", "assumption",
                 f"Hidden premature-termination share per initiation, stored as t7_rnap premature_fraction ({DESIGN} "
                 "sections 3.4 and 4.3: tiers 0.02, 0.05, 0.15).", "提前终止比例（隐藏）")
SHORT_MIN_NT = _p("dna_ivt.short_min_nt", 12.0, "nt", "assumption",
                  f"Lower end l_min of the premature transcripts, the top of the abortive band ({DESIGN} §3.2: "
                  "abortive about 2 to 12 nt, premature l_min to L_rna); chosen by this project.",
                  "提前终止转录本的最短长度")
ABORTIVE_PER_INITIATION = _p("dna_ivt.abortive_per_initiation", 1.0, "1", "assumption",
                             "Abortive oligos released per initiation that escapes into elongation. T7 RNAP releases "
                             "several abortive products per productive start, with a strong template dependence: Koh "
                             "2018 Fig. 7B gives 0.75 to 1.33 abortive molecules per full-length one, Martin 1988 "
                             "Table I 1.87 to 22 on 20 to 64 nt templates; the content of the E2040 product was not "
                             "found. 1.0 is chosen by this project (about 1.7 % of the RNA mass at 8 nt).",
                             "每次进入延伸的起始伴随的流产短 RNA 数")
PROMOTER_OFFSET_BP = _p("dna_ivt.promoter_offset_bp", 20.0, "bp", "assumption",
                        f"Run-off transcript length L_rna = amplicon length minus the promoter part of the forward "
                        f"primer tail (500 bp -> 480 nt, {DESIGN} §1.1); chosen by this project.",
                        "转录本长度相对扩增子的缩短量")
DEFAULT_RECIPE = _p("dna_ivt.default_recipe", {"volume_ul": 20.0, "ntp_mm_each": 10.0, "template_ug": 1.0,
                                               "t7_u": 2.0, "temperature_c": 37.0, "time_s": 7200.0}, "-",
                    "spec", f"{NEB_E2040}. t7_u is the 2 uL of the kit's T7 RNA Polymerase Mix, counted in units of "
                    "this project (1 U = 1 uL of mix).", "默认 IVT 配方；测试用它核对产量")
RNASE_CONTAMINATION = _p("dna_ivt.rnase_contamination_u_ul", (0.0, 0.03), "U/µL", "assumption",
                         f"Hidden RNase of the IVT mix lot, as rna_workflow rnase_activity ({DESIGN} §4.3 tiers "
                         "0, near zero 1e-4, clear 2e-2). Raised from 0 to 1e-4 by this step (section 5.1 B-10): with "
                         "rna_chain.degradation.rnase_per_unit_s the old top gave 0.21 % loss after 16 h at 4 C "
                         "against 0.15 % without RNase, which DNF-471 cannot tell apart. At 2e-2 U/uL a 16 h 4 C hold "
                         "loses about 12 % of the full-length RNA against 0.15 %. Chosen by this project.",
                         "IVT 预混液批次的 RNase 污染（隐藏）")
RNASE_TIERS = _p("dna_ivt.rnase_tiers_u_ul", [0.0, 1e-4, 2e-2], "U/µL", "assumption",
                 "No effect, near zero (the old range top) and a clear effect inside dna_ivt.rnase_contamination_u_ul.",
                 "RNase 污染的三档取值")

# ------------------------------------------------------------------------------------------- DNase parameters
DNASE_RATE = _p("dnase.ivt_rate_per_unit_s", 0.1, "1/(s U/µL)", "assumption",
                f"DNase I rate for the IVT step, separate from rna_chain.dnase.rate_per_unit_s (0.01, chosen for the "
                f"on-column step). {DESIGN} §5.1 B-13: calibrate to at least 99 % template removal by the "
                "kit's default step (4 U in 52 uL, 15 min at 37 C): exp(-0.1 x 0.077 x 900) leaves 0.1 %. With the "
                "old 0.01 the same step left 50 % (2 U/20 uL: 41 %). The 99 % is this project's calibration target: "
                "no vendor guarantee was found. Supporting evidence for M0570 only: NEB RNA Synthesis Brochure p. 12 "
                "Fig. 14, 2 U for 15 min at 37 C and a column cleanup lower the amplifiable template by 99.968 % (qPCR). "
                "The modelled path is M0303 (30 uL water added, heat-inactivable); no M0303 figure was found.", "IVT 后 DNase 消化模板 DNA 的速率")
DNASE_SSDNA_RELATIVE = _p("dnase.ssdna_relative", 0.1, "1", "assumption",
                          f"Free primers are digested at this multiple of the duplex rate ({DESIGN} §3.4).",
                          "DNase 对游离引物（ssDNA）的相对速率")
DNASE_FRAGMENT_MAX_NT = _p("dnase.fragment_max_nt", 50.0, "nt", "assumption",
                           f"Digest products are spread log-uniformly from the lowest bin edge (3.16 nt) to this length "
                           f"({DESIGN} §3.2: mostly below 50 bp; B-13: oligonucleotides down to the "
                           "tetranucleotide scale). Fragments are not digested further.", "DNase 片段的长度上限")
DNASE_KILL_MIN_C = _p("dnase.heat_kill_min_c", 75.0, "°C", "assumption",
                      f"DNase I (M0303) heat inactivation at 75 C for 10 min ({DESIGN} §5.1 B-13; the EDTA "
                      "needed to protect RNA is not modelled). M0570 is not heat-inactivable and is not modelled.",
                      "DNase 热失活的起始温度")
DNASE_KILL_PER_S = _p("dnase.heat_kill_per_s", 0.01, "1/s", "assumption",
                      "10 min at 75 C leaves 0.25 % activity; chosen by this project.", "DNase 热失活速率")
DNASE_DEFAULT = _p("dnase.default_step", {"water_ul": 30.0, "dnase_u": 4.0, "dnase_ul": 2.0, "time_s": 900.0,
                                          "temperature_c": 37.0}, "-", "spec",
                   f"{NEB_E2040}; M0303 has to be diluted first (as noted in the review), M0570 is used as supplied. "
                   f"Replaces the 2 U/20 uL of {DESIGN} §3.4 (B-13: not in the manual).",
                   "默认 DNase 处理（加到 20 µL IVT 反应）")

# ------------------------------------------------------------------------------------------- ExoSAP parameters
EXO_RATE = _p("exosap.exo_rate_per_unit_s", 0.025, "1/(s U/µL)", "assumption",
              f"Exo I removal of free primers. 1 U = 1 uL of reagent (unit of this project); the default 2 uL in 7 uL "
              f"(0.29 U/uL) removes 99.8 % in 15 min at 37 C. {EXOSAP_IT}. The 99 % is this project's calibration target "
              "(B-16): the only vendor evidence found is a qualitative gel of near-complete 24 nt primer digestion "
              "(Thermo Fisher CleanSweep versus ExoSAP-IT white paper, Fig. 2).",
              "ExoSAP 去除游离引物的速率")
SAP_RATE = _p("exosap.sap_rate_per_unit_s", 0.025, "1/(s U/µL)", "assumption",
              "SAP dephosphorylation of dNTP, a separate parameter from Exo I (B-16: two enzymes); same default "
              "removal as Exo I, chosen by this project; the residual dNTP share after the vendor step was not found. "
              "The dephosphorylated nucleosides stay in the tube in reality; the model drops them from the ledger.", "ExoSAP 去除 dNTP 的速率")
EXOSAP_KILL_MIN_C = _p("exosap.heat_kill_min_c", 75.0, "°C", "assumption",
                       f"Both enzymes inactivate during the 80 C step of the protocol; threshold chosen below 80 C. "
                       f"{EXOSAP_IT}.", "ExoSAP 热失活的起始温度")
EXOSAP_KILL_PER_S = _p("exosap.heat_kill_per_s", 0.01, "1/s", "assumption",
                       "15 min at 80 C leaves 0.01 % activity; chosen by this project.", "ExoSAP 热失活速率")
EXOSAP_DEFAULT = _p("exosap.default_step", {"reagent_ul_per_5ul_product": 2.0, "clean_s": 900.0, "clean_c": 37.0,
                                            "kill_s": 900.0, "kill_c": 80.0}, "-", "spec", EXOSAP_IT,
                    "默认 ExoSAP 流程")

# ------------------------------------------------------------------------------------------- XTerminator parameters
XT_ACCEL_REF = _p("xterminator.reference_accel_m_s2", 35.5, "m/s²", "assumption",
                  f"(2 pi x 30 Hz)^2 x 1 mm: a 1,800 rpm plate vortexer with a 2 mm orbit diameter (orbit assumed). "
                  f"{XTERMINATOR_GUIDE}. The KS 4000 i (500 rpm, 20 mm amplitude) is outside the vendor's allowed "
                  "shakers (orbit at most 4 mm, sustained 2,000 rpm; user guide pp. 12 and 17), so the longer-time "
                  "conversion by acceleration is a model of this project, not a vendor equivalence.",
                  "XTerminator 清理的参考振荡加速度")
XT_TAU_S = _p("xterminator.tau_s", 1200.0 / log(100.0), "s", "assumption",
              "20 min at the reference acceleration (the 96-well protocol) removes 99 % of the free dye terminator; "
              "the 99 % is chosen by this project.", "XTerminator 清理的时间常数")

# =========================================================================================== IVT

def _get(well, name):
    return getattr(well, "components", state.EMPTY).get(name)


def _set(components, name, item):
    if item is None or item.amount <= 0:
        components.pop(name, None)
    else:
        components[name] = item


def _with(item, **properties):
    return replace(item, properties=state.FrozenMap(item.properties | properties))


def inactivation_rate(temperature_c):
    """k_in(T) of design section 3.2; zero in a frozen sample like every other enzyme rule."""
    temperature = _temperature(temperature_c)
    if temperature <= FROZEN_C:
        return 0.0
    try:
        return K_IN_37 * exp(BETA * (temperature - REFERENCE_C))
    except OverflowError as error:
        raise ValidationError("temperature_c", "The calculated rate overflows",
                              "Provide a temperature within the device's supported range") from error


def _uniform_bins(low, high):
    """Mass fractions of the dna_samples bins for mass spread uniformly in length on [low, high]."""
    shares = {}
    for name in dna.BINS:
        a, b = dna.bin_edges(name)
        if name == dna.BINS[0]:
            a = 0.0
        overlap = min(b, high) - max(a, low)
        if overlap > 0:
            shares[name] = overlap / (high - low)
    return _normalised(shares)


def _log_uniform_bins(low, high):
    """Mass fractions for mass spread uniformly in log length on [low, high]."""
    shares = {}
    for name in dna.BINS:
        a, b = dna.bin_edges(name)
        overlap = log10(min(b, high)) - log10(max(a, low)) if min(b, high) > max(a, low) else 0.0
        if overlap > 0:
            shares[name] = overlap / (log10(high) - log10(low))
    return _normalised(shares)


def _normalised(shares):
    total = sum(shares.values())
    return {name: shares.get(name, 0.0) / total for name in dna.BINS}


def _binned(name, mass_ng, shares):
    return state.ComponentState(mass_ng, state.FrozenMap(state.component_type(name).properties | shares))


def transcript_length(well):
    return max(1.0, state.property_of(well, dna.AMPLICON, "length_bp") - PROMOTER_OFFSET_BP)


def ivt_rate(well, temperature_c):
    """Full-length transcription rate r (pmol/s) of design section 3.2, and its inputs."""
    t7, amplicon, ntp = (_get(well, name) for name in (dna.T7_RNAP, dna.AMPLICON, dna.NTP))
    if t7 is None or amplicon is None or ntp is None or well.volume_ul <= 0:
        return 0.0
    volume = well.volume_ul
    units = t7.amount * t7.properties["activity"] * t7.properties["lot_activity"]
    length_bp = amplicon.properties["length_bp"]
    promoter_um = amplicon.amount / (dna_process.MASS_NG_PER_PMOL_BP * length_bp) * amplicon.properties[
        "promoter_intact_fraction"] / volume
    ntp_mm = ntp.amount / volume
    premature = t7.properties["premature_fraction"]
    length = max(1.0, length_bp - PROMOTER_OFFSET_BP)
    return (K_TXN * REFERENCE_NT / length * q_factor(temperature_c, IVT_Q10) * units * promoter_um / (promoter_um + K_TEMPLATE_UM)
            * ntp_mm / (ntp_mm + K_NTP_MM) * (1.0 - premature))


def _ivt_effect(well, *, elapsed_s, temperature_c, conditions):
    dna_process._check_operator_inputs(well, elapsed_s, temperature_c)
    t7 = _get(well, dna.T7_RNAP)
    if t7 is None or elapsed_s <= 0 or well.volume_ul <= 0:
        return well
    components = dict(well.components)
    full = ivt_rate(well, temperature_c) * elapsed_s
    if full > 0:
        premature = t7.properties["premature_fraction"]
        length = transcript_length(well)
        initiations = full / (1.0 - premature)
        short = initiations * premature
        abortive = initiations * ABORTIVE_PER_INITIATION
        abortive_nt = dna.ABORTIVE_NT
        short_mean_nt = (length - SHORT_MIN_NT) / log(length / SHORT_MIN_NT) if length > SHORT_MIN_NT else length
        each_nmol = (full * length + short * short_mean_nt + abortive * abortive_nt) / 4.0 / 1000.0
        ntp = components[dna.NTP]
        alpha = ntp_ration(ntp.amount, each_nmol)
        full, short, abortive = alpha * full, alpha * short, alpha * abortive
        left = ntp.amount - alpha * each_nmol
        _set(components, dna.NTP, replace(ntp, amount=left if left > state_roundoff(ntp.amount) else 0.0))
        made = state.ComponentState(_rna_ng(full, length), state.FrozenMap(
            state.component_type(dna.RNA_FULL).properties | {"length_nt": length}))
        components[dna.RNA_FULL] = state.merge(components.get(dna.RNA_FULL), made)
        if short > 0 and length > SHORT_MIN_NT:
            components[dna.RNA_SHORT] = state.merge(components.get(dna.RNA_SHORT), _binned(
                dna.RNA_SHORT, _rna_ng(short, short_mean_nt), _uniform_bins(SHORT_MIN_NT, length)))
        if abortive > 0:
            components[dna.RNA_ABORTIVE] = state.merge(components.get(dna.RNA_ABORTIVE), state.ComponentState(
                _rna_ng(abortive, abortive_nt), state.FrozenMap(
                    state.component_type(dna.RNA_ABORTIVE).properties | {"length_nt": abortive_nt})))
    decay = inactivation_rate(temperature_c)
    if decay > 0:
        components[dna.T7_RNAP] = _with(t7, activity=t7.properties["activity"] * exp(-decay * elapsed_s))
    return replace(well, components=state.components(components))


def ntp_ration(have_nmol, need_nmol):
    """Share of the piece's intended synthesis the NTP left in the well can pay for (as alpha of the PCR engine)."""
    dna_process._check_number("have_nmol", have_nmol, minimum=0)
    dna_process._check_number("need_nmol", need_nmol, minimum=0)
    return min(1.0, have_nmol / need_nmol) if need_nmol > 0 else 1.0


def state_roundoff(amount):
    """A reagent drawn to within rounding of zero is set to zero (numerical, as dna_process.ROUNDOFF)."""
    return 1e-12 * amount


IVT = state.Operation("dna_ivt", _ivt_effect,
                      reads=(state.LIQUID, dna.T7_RNAP, dna.AMPLICON, dna.NTP, dna.RNA_FULL, dna.RNA_SHORT,
                             dna.RNA_ABORTIVE),
                      changes=(dna.T7_RNAP, dna.NTP, dna.RNA_FULL, dna.RNA_SHORT, dna.RNA_ABORTIVE))


# =========================================================================================== DNase I

DNASE_TARGETS = (dna.TEMPLATE, dna.AMPLICON, dna.NONSPECIFIC, dna.DIMER)
_FRAGMENT_SHARES = None


def _fragment_shares():
    global _FRAGMENT_SHARES
    if _FRAGMENT_SHARES is None:
        _FRAGMENT_SHARES = _log_uniform_bins(dna.BIN_LOW, DNASE_FRAGMENT_MAX_NT)
    return _FRAGMENT_SHARES


def _units_per_ul(item, volume):
    return item.amount * item.properties["activity"] * item.properties["lot_activity"] / volume


def _heat_kill(item, temperature_c, threshold_c, rate, elapsed_s):
    if _temperature(temperature_c) < threshold_c:
        return item
    return _with(item, activity=item.properties["activity"] * exp(-rate * elapsed_s))


def _primer_ng(item):
    return item.amount * item.properties["length_nt"] * dna.SSDNA_NT_G_MOL * 1e-3


def _dnase_effect(well, *, elapsed_s, temperature_c, conditions):
    dna_process._check_operator_inputs(well, elapsed_s, temperature_c)
    dnase = _get(well, dna.DNASE)
    if dnase is None or elapsed_s <= 0 or well.volume_ul <= 0:
        return well
    components = dict(well.components)
    exponent = DNASE_RATE * _units_per_ul(dnase, well.volume_ul) * q_factor(temperature_c) * elapsed_s
    digested = 0.0
    if exponent > 0:
        keep = exp(-exponent)
        for name in DNASE_TARGETS:
            item = components.get(name)
            if item is not None:
                digested += item.amount * (1.0 - keep)
                _set(components, name, replace(item, amount=item.amount * keep))
        keep_ss = exp(-exponent * DNASE_SSDNA_RELATIVE)
        for name in dna.PRIMERS:
            item = components.get(name)
            if item is not None:
                digested += _primer_ng(item) * (1.0 - keep_ss)
                _set(components, name, replace(item, amount=item.amount * keep_ss))
        if digested > 0:
            components[dna.FRAGMENTS] = state.merge(components.get(dna.FRAGMENTS),
                                                    _binned(dna.FRAGMENTS, digested, _fragment_shares()))
    components[dna.DNASE] = _heat_kill(dnase, temperature_c, DNASE_KILL_MIN_C, DNASE_KILL_PER_S, elapsed_s)
    return replace(well, components=state.components(components))


DNASE_DIGEST = state.Operation("dna_dnase", _dnase_effect,
                               reads=(state.LIQUID, dna.DNASE, *DNASE_TARGETS, *dna.PRIMERS, dna.FRAGMENTS),
                               changes=(dna.DNASE, *DNASE_TARGETS, *dna.PRIMERS, dna.FRAGMENTS))


# =========================================================================================== ExoSAP

def _exosap_effect(well, *, elapsed_s, temperature_c, conditions):
    dna_process._check_operator_inputs(well, elapsed_s, temperature_c)
    exosap = _get(well, dna.EXOSAP)
    if exosap is None or elapsed_s <= 0 or well.volume_ul <= 0:
        return well
    components = dict(well.components)
    dose = _units_per_ul(exosap, well.volume_ul) * q_factor(temperature_c) * elapsed_s
    if dose > 0:
        keep_primer, keep_dntp = exp(-EXO_RATE * dose), exp(-SAP_RATE * dose)
        for name in dna.PRIMERS:
            item = components.get(name)
            if item is not None:
                _set(components, name, replace(item, amount=item.amount * keep_primer))
        item = components.get(dna.DNTP)
        if item is not None:
            _set(components, dna.DNTP, replace(item, amount=item.amount * keep_dntp))
    components[dna.EXOSAP] = _heat_kill(exosap, temperature_c, EXOSAP_KILL_MIN_C, EXOSAP_KILL_PER_S, elapsed_s)
    return replace(well, components=state.components(components))


EXOSAP_CLEANUP = state.Operation("dna_exosap", _exosap_effect,
                                 reads=(state.LIQUID, dna.EXOSAP, *dna.PRIMERS, dna.DNTP),
                                 changes=(dna.EXOSAP, *dna.PRIMERS, dna.DNTP))


# =========================================================================================== RNA degradation

def _bin_mid(name):
    low, high = dna.bin_edges(name)
    return (low * high) ** 0.5


def _cut_shares(length):
    """Bin shares of the pieces of a molecule of ``length`` cut once at a uniform position: cumulative (l / L)^2.
    Mass below the lowest edge stays in the first bin."""
    shares = {}
    for name in dna.BINS:
        low, high = dna.bin_edges(name)
        if name == dna.BINS[0]:
            low = 0.0
        a, b = min(low, length), min(high, length)
        if b > a:
            shares[name] = (b * b - a * a) / (length * length)
    return shares


_BIN_CUTS = {}


def _bin_cuts():
    """For each bin: its own mid length and the shares its broken mass sends to each bin (itself included)."""
    if not _BIN_CUTS:
        for name in dna.BINS:
            _BIN_CUTS[name] = (_bin_mid(name), _cut_shares(_bin_mid(name)))
    return _BIN_CUTS


def degradation_per_nt_s(well, temperature_c):
    """Break rate per nucleotide (1/s): rna_workflow.degradation_rate for the reference transcript length."""
    rate = rna_workflow.degradation_rate(temperature_c, state.concentration(well, rna_workflow.RNASE),
                                         state.concentration(well, rna_workflow.CHAOTROPE))
    return rate / dna.TRANSCRIPT_NT


def _degradation_effect(well, *, elapsed_s, temperature_c, conditions):
    dna_process._check_operator_inputs(well, elapsed_s, temperature_c)
    components = getattr(well, "components", state.EMPTY)
    present = [name for name in dna.RNAS if name in components]
    if not present or elapsed_s <= 0 or well.volume_ul <= 0:
        return well
    per_nt = degradation_per_nt_s(well, temperature_c)
    if per_nt <= 0:
        return well
    components = dict(components)
    short = components.get(dna.RNA_SHORT)
    masses = {name: short.amount * short.properties[name] for name in dna.BINS} if short is not None else {}
    moved = {}

    def scatter(mass, shares):
        for name, share in shares.items():
            moved[name] = moved.get(name, 0.0) + mass * share

    # Short pieces first, from the masses at the start of the piece; then full-length and abortive add theirs.
    for name, mass in masses.items():
        if mass <= 0:
            continue
        mid, shares = _bin_cuts()[name]
        broken = mass * -expm1(-per_nt * mid * elapsed_s)
        if broken > 0:
            masses[name] = mass - broken
            scatter(broken, shares)
    for name in (dna.RNA_FULL, dna.RNA_ABORTIVE):
        item = components.get(name)
        if item is None:
            continue
        length = item.properties["length_nt"]
        broken = item.amount * -expm1(-per_nt * length * elapsed_s)
        if broken > 0:
            _set(components, name, replace(item, amount=item.amount - broken))
            scatter(broken, _cut_shares(length))
    for name, mass in moved.items():
        masses[name] = masses.get(name, 0.0) + mass
    total = sum(masses.values())
    if total > 0:
        components[dna.RNA_SHORT] = _binned(dna.RNA_SHORT, total, {name: masses.get(name, 0.0) / total
                                                                    for name in dna.BINS})
    return replace(well, components=state.components(components))


RNA_DEGRADATION = state.Operation("dna_rna_degradation", _degradation_effect,
                                  reads=(state.LIQUID, *dna.RNAS, rna_workflow.RNASE, rna_workflow.CHAOTROPE),
                                  changes=dna.RNAS)


def rna_mass(well):
    """Total RNA mass (ng) of the three RNA species."""
    return sum(state.amount(well, name) for name in dna.RNAS)


def transcript_integrity(well):
    """Derived evaluator quantity of design section 3.2: full length over full length plus short RNA (ng / ng)."""
    full, short = state.amount(well, dna.RNA_FULL), state.amount(well, dna.RNA_SHORT)
    return full / (full + short) if full + short > 0 else None


def short_mass_above(well, length_nt):
    """ng of rna_short in bins whose lower edge is at or above ``length_nt``."""
    dna_process._check_number("length_nt", length_nt, minimum=0)
    item = _get(well, dna.RNA_SHORT)
    if item is None:
        return 0.0
    return sum(item.amount * item.properties[name] for name in dna.BINS if dna.bin_edges(name)[0] >= length_nt)


# =========================================================================================== XTerminator

def _xterminator_effect(well, *, elapsed_s, temperature_c, conditions):
    dna_process._check_operator_inputs(well, elapsed_s, temperature_c)
    components = getattr(well, "components", state.EMPTY)
    dye = components.get(dna.BIGDYE)
    accel = getattr(conditions, "shaking_accel_m_s2", None)
    if accel is None:
        accel = 0.0
    dna_process._check_number("shaking_accel_m_s2", accel, minimum=0)
    if dna.XTERMINATOR not in components or dye is None or elapsed_s <= 0 or accel <= 0:
        return well
    keep = exp(-accel * elapsed_s / (XT_ACCEL_REF * XT_TAU_S))
    return replace(well, components=state.components({**components, dna.BIGDYE: replace(dye, amount=dye.amount * keep)}))


XTERMINATOR_CLEANUP = state.Operation("dna_xterminator", _xterminator_effect,
                                      reads=(dna.XTERMINATOR, dna.BIGDYE), changes=(dna.BIGDYE,))

REACTION = (IVT, DNASE_DIGEST, EXOSAP_CLEANUP)
EXPOSURE = (RNA_DEGRADATION, XTERMINATOR_CLEANUP)

__all__ = ["DNASE_DIGEST", "EXOSAP_CLEANUP", "EXPOSURE", "IVT", "PARAMETERS", "REACTION", "RNA_DEGRADATION",
           "XTERMINATOR_CLEANUP", "inactivation_rate", "ivt_rate", "q_factor", "rna_mass", "short_mass_above",
           "transcript_integrity"]
