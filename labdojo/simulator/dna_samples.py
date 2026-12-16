"""Sample components of the DNA chain (docs/design/dna_chain_design.md section 4.1): sequence-free, coarse.

Every DNA and RNA species of the chain primer synthesis -> PCR -> IVT -> QC -> sequencing is declared here
through ``sample_state.register``, the same path rna_workflow and sample_types use. No species carries a
sequence: products are described by length (a property, or log-spaced length bins) and quality fractions.

The rules on t7_rnap, dnase_i and exosap ("reaction") and on the RNA species and xterminator ("exposure") return
the state unchanged. They exist so the integrated clock opens its reaction grid (design section 3.2): the state
change itself is made by the well-level operators of DnaChainClock (dna_chain_workcell.py; PCR in dna_process,
IVT, DNase, ExoSAP, RNA degradation and XTerminator in dna_ivt), which run inside the reaction step for every
well holding one of these components. Registering a "reaction" rule opens the reaction grid of every
integrated clock in the process (sample_clock._active); the guard of design section 6.1 item 3 checks that this
leaves every default output byte-identical.

Every component ledger amount and property here is evaluator state (design section 2.0, S2). Hidden batch
quantities (polymerase lot activity, primer full-length fraction, primer-pair mispriming, ...) live in these properties and are never
public; agents see nominal volumes, settings and readings only.
"""

from math import log10

from labdojo.simulator import rna_workflow
from labdojo.simulator import sample_state as state


DESIGN = "docs/design/dna_chain_design.md"
PARAMETERS = {}


def _p(name, value, unit, evidence, source, affects):
    PARAMETERS[f"dna_samples.{name}"] = {"range" if isinstance(value, tuple) else "value": value, "unit": unit,
                                         "evidence": evidence, "source": source, "affects": affects}
    return value


# ---------------------------------------------------------------------------------------------- names
PRIMER_F, PRIMER_R, SEQ_PRIMER = PRIMERS = ("dna_primer_f", "dna_primer_r", "dna_seq_primer")
TEMPLATE = "dna_template_plasmid"
AMPLICON = "dna_amplicon"
NONSPECIFIC = "dna_nonspecific"
DIMER = "dna_primer_dimer"
FRAGMENTS = "dna_fragments"
DNTP, NTP = "dntp", "ntp"
TAQ, T7_RNAP, DNASE, EXOSAP = ENZYMES = ("taq_polymerase", "t7_rnap", "dnase_i", "exosap")
RNA_FULL, RNA_ABORTIVE, RNA_SHORT = RNAS = ("rna_transcript", "rna_abortive", "rna_short")
BUFFER_SALT = "buffer_salt"
SYBR = "sybr_green"
QUBIT_DSDNA_DYE, QUBIT_RNA_DYE = "qubit_dye_dsdna_hs", "qubit_dye_rna_hs"
FA_MARKER, FA_LADDER = "fa_marker", "fa_ladder"
BIGDYE = "bigdye_terminator"
SEQ_PRODUCTS = "seq_products"
XTERMINATOR = "xterminator"

# Components whose rule only opens a clock grid; DnaChainClock routes them to its well-level operators.
REACTION_COMPONENTS = frozenset({T7_RNAP, DNASE, EXOSAP})
EXPOSURE_COMPONENTS = frozenset({RNA_FULL, RNA_ABORTIVE, RNA_SHORT, XTERMINATOR})

# ---------------------------------------------------------------------------------------------- bounds
FRACTION_BOUNDS = _p("bounds.fraction", (0.0, 1.0), "1", "assumption",
                     "Definitional: a share of the amount of one component lies in [0, 1]. No external source needed.",
                     "全长比例、可引发比例、启动子完整比例、测序目标占比和分箱质量分数的合法范围")
LENGTH_BOUNDS = _p("bounds.length", (1.0, 100_000.0), "nt or bp", "assumption",
                   "Validity range chosen by this project: one residue up to well above the ~3 kb plasmid template, "
                   f"the longest species of the chain ({DESIGN} section 3.5). Not a physical limit.",
                   "引物、模板、扩增子、杂产物、转录本和测序产物长度属性的合法范围")
ACTIVITY_BOUNDS = _p("bounds.activity", (0.0, 2.0), "1", "assumption",
                     "Heat-surviving share of the nominal units (activity) and hidden lot factor (lot_activity). "
                     "The upper end leaves room "
                     f"above the highest hidden lot draws (1.05, {DESIGN} section 3.4); chosen by this project.",
                     "四种酶 activity 与 lot_activity 属性的合法范围")
ABORTIVE_BOUNDS = _p("rna_abortive.length_nt_bounds", (2.0, 12.0), "nt", "assumption",
                     f"Length band of T7 abortive initiation oligos as written in {DESIGN} section 3.2 (about 2 to 12 "
                     "nt). Not checked against a primary T7 RNAP source in this step.",
                     "流产起始短 RNA 的长度属性范围")

# ---------------------------------------------------------------------------------------------- lengths
PRIMER_LENGTHS = {
    PRIMER_F: _p("primer_f.length_nt", 43.0, "nt", "assumption",
                 f"Design choice ({DESIGN} section 1.1): forward primer with a 5' T7 promoter tail, about 43 nt.",
                 "正向引物默认长度，决定每 pmol 的质量与 260 nm 吸收"),
    PRIMER_R: _p("primer_r.length_nt", 20.0, "nt", "assumption",
                 f"Design choice ({DESIGN} section 1.1): reverse primer about 20 nt.",
                 "反向引物默认长度，决定每 pmol 的质量与 260 nm 吸收"),
    SEQ_PRIMER: _p("seq_primer.length_nt", 20.0, "nt", "assumption",
                   f"Design choice ({DESIGN} section 1.1, optional sequencing primer), same length as the reverse primer.",
                   "测序引物默认长度，决定每 pmol 的质量与 260 nm 吸收"),
}
TEMPLATE_BP = _p("template_plasmid.length_bp", 3000.0, "bp", "assumption",
                 f"Linearised plasmid of the 3 kb class given by the scenario ({DESIGN} sections 1.1 and 3.5).",
                 "质粒模板默认长度（片段分析 above_range、紫外按质量计）")
AMPLICON_BP = _p("amplicon.length_bp", 500.0, "bp", "assumption",
                 f"Design choice ({DESIGN} section 1.1): 500 bp class, inside DNF-477 50 to 1,500 bp and the "
                 "MediumSeq read length.", "目标扩增子默认长度")
NONSPECIFIC_BP = _p("nonspecific.length_bp", 300.0, "bp", "assumption",
                    f"Placeholder inside the hidden per-pair range 150 to 1,200 bp ({DESIGN} section 3.4, "
                    "dna_pcr.nonspecific_bp); the PCR engine (B1a step 2) sets the drawn value.",
                    "非特异产物默认长度")
DIMER_BP = _p("primer_dimer.length_bp", PRIMER_LENGTHS[PRIMER_F] + PRIMER_LENGTHS[PRIMER_R] - 5.0, "bp",
              "assumption", f"l_F + l_R - 5 ({DESIGN} section 3.4 dna_pcr.dimer_bp): 3' complementarity of 5 nt.",
              "引物二聚体默认长度")
TRANSCRIPT_NT = _p("rna_transcript.length_nt", 480.0, "nt", "assumption",
                   f"Design choice ({DESIGN} section 1.1): run-off transcript of the 500 bp amplicon, about 480 nt.",
                   "全长转录本默认长度")
ABORTIVE_NT = _p("rna_abortive.length_nt", 8.0, "nt", "assumption",
                 "Placeholder inside the 2 to 12 nt band above; chosen by this project.", "流产起始短 RNA 默认长度")
SEQ_PRODUCT_NT = _p("seq_products.mean_length_nt", AMPLICON_BP, "nt", "assumption",
                    "Default mean extension length equals the amplicon length; the sequencing model (B5) sets it.",
                    "测序延伸产物默认平均长度")

# Hidden primer-pair quantities of the PCR engine (dna_process, design sections 3.4 and 4.3). They are carried by
# both primers so they mix with the reagent; the engine takes the geometric mean of the mispriming factors and the
# mean of the off-target lengths. A scenario writes the drawn pair value on both primers.
MISPRIMING_BOUNDS = _p("primer.mispriming_bounds", (0.0, 10.0), "1", "assumption",
                       f"Validity range of the per-pair mispriming factor; the hidden draw is 0.2 to 3 ({DESIGN} "
                       "section 3.4 dna_pcr.mispriming_pair). Chosen by this project.",
                       "引物对错配倾向属性的合法范围")

# Hidden premature-termination share p_pre of T7 initiations (design sections 3.2 and 4.3), carried by t7_rnap so
# it mixes with the IVT mix; the IVT operator (dna_ivt) reads it. The hidden draw is dna_ivt.p_premature.
PREMATURE_DEFAULT = _p("t7_rnap.premature_fraction", 0.05, "1", "assumption",
                       f"Default inside the hidden range 0.02 to 0.15 of {DESIGN} section 3.4 (dna_ivt.p_premature), "
                       "the middle tier of section 4.3; chosen by this project.", "T7 每次起始提前终止的默认比例")

# Log-length bins of dna_fragments and rna_short: edges 10**(k / BINS_PER_DECADE).
BINS_PER_DECADE = _p("bins.per_decade", 12, "bins per decade", "assumption",
                     f"{DESIGN} section 4.1: 12 bins per decade; numerical resolution chosen by this project.",
                     "DNase 片段和短 RNA 的对数长度分箱分辨率")
BIN_LOW, BIN_HIGH = _p("bins.edges", (10 ** 0.5, 1e4), "nt or bp", "assumption",
                       f"{DESIGN} section 4.1 gives 10 bp to 10 kb; section 5.1 B-13 moves the lower edge down to the "
                       "tetranucleotide scale (DNase I unit definition: most fragments four nucleotides or shorter), "
                       "so the grid starts at 10**0.5 = 3.16 nt. Chosen by this project.",
                       "对数长度分箱的上下限")
_FIRST_BIN, _LAST_EDGE = round(log10(BIN_LOW) * BINS_PER_DECADE), round(log10(BIN_HIGH) * BINS_PER_DECADE)
BINS = tuple(f"mass_fraction_b{k:02d}" for k in range(_FIRST_BIN, _LAST_EDGE))


def bin_edges(name):
    """(low, high) length of the bin property ``name`` (nt or bp)."""
    k = int(name.removeprefix("mass_fraction_b"))
    return 10 ** (k / BINS_PER_DECADE), 10 ** ((k + 1) / BINS_PER_DECADE)


def bin_of(length):
    """Bin property holding ``length`` (nt or bp); lengths outside the grid go to its first or last bin."""
    k = int(log10(length) * BINS_PER_DECADE + 1e-9) if length > 0 else _FIRST_BIN
    return f"mass_fraction_b{min(max(k, _FIRST_BIN), _LAST_EDGE - 1):02d}"


# A new binned state puts its mass in the first bin; the operators that create mass always set the bins.
BIN_DEFAULTS = {name: 1.0 if index == 0 else 0.0 for index, name in enumerate(BINS)}

# ---------------------------------------------------------------------------------------------- optics
NANODROP_GUIDE = ("Thermo Scientific NanoDrop One/OneC Microvolume UV-Vis Spectrophotometers User Guide, 269-309102 "
                  "Rev H (October 2022), chapter 4, printed page 33, Factors Used: ssDNA 33 ng-cm/µL (checked online in "
                  "the parameter review of 2026-11-29)")
SSDNA_FACTOR = _p("ssdna.factor_ng_ul_per_od", 33.0, "ng/µL per OD at 10 mm", "spec", NANODROP_GUIDE,
                  "引物（ssDNA）在 260 nm 的吸收")
SSDNA_NT_G_MOL = _p("ssdna.nucleotide_mass_g_mol", 303.7, "g/mol", "spec",
                    "Thermo Fisher (Ambion) DNA and RNA Molecular Weights and Conversions: ssDNA MW = nt x 303.7 + "
                    "79.0 g/mol (checked online in the parameter review of 2026-11-29). The 79.0 g/mol 5' end term is "
                    "left out; the equimolar residue mean is 308.95 g/mol, 1.7 % higher, small against the base-"
                    "composition spread of the 33 factor.", "引物每 pmol 的质量，换算 260 nm 吸收")
NUCLEOTIDE_EPSILON = _p("nucleotide.epsilon_260_per_mM_cm", 11.0, "1/(mM cm)", "measured",
                        "Cavaluzzi and Borer 2004, NAR 32:e13, Table 1, nucleoside monophosphates at pH 7 and 260 nm: "
                        "dAMP 15.06, dCMP 7.10, dGMP 12.18, dTMP 8.56 (mean 10.73); AMP 15.02, CMP 7.07, GMP 12.08, "
                        "UMP 9.66 (mean 10.96) per mM per cm (checked online in the parameter review of 2026-11-29). "
                        "Valid for equimolar mixtures only: single nucleotides lie between 7 and 15; dntp and ntp here "
                        "are equimolar and use 4 x this value.", "dNTP 和 NTP 在 260 nm 的吸收（每种核苷酸取同一值）")
SSDNA_SHAPE = _p("ssdna.a260_a280_a230", [1.8, 2.0], "1", "assumption",
                 "A260/A280 and A260/A230 of the oligo stocks taken equal to the uv_dsDNA shape of sample_state "
                 "(1.8 and 2.0); chosen by this project.", "引物在 230 和 280 nm 的吸收")


def _ssdna_extinction(length_nt):
    a260 = length_nt * SSDNA_NT_G_MOL * 1e-3 / SSDNA_FACTOR  # OD per cm per (pmol/µL)
    return {"230": a260 / SSDNA_SHAPE[1], "260": a260, "280": a260 / SSDNA_SHAPE[0]}


# dntp and ntp amounts count nmol of each of the four (equimolar) nucleotides; nmol/µL is mM.
_NUCLEOTIDE_EXTINCTION = {"260": 4 * NUCLEOTIDE_EPSILON}

# ---------------------------------------------------------------------------------------------- rules
def _grid_only(item, ctype, **conditions):
    """Grid-opening rule: changes nothing. DnaChainClock's operators (dna_process, dna_ivt) do the work."""
    return item


_RULES = {"reaction": _grid_only}
_EXPOSURE = {"exposure": _grid_only}

# ---------------------------------------------------------------------------------------------- registration
_FRACTION, _LENGTH = FRACTION_BOUNDS, LENGTH_BOUNDS
_BIN_BOUNDS = {name: _FRACTION for name in BINS}

for _name, _text in ((PRIMER_F, "Forward PCR primer with 5' T7 promoter tail (ssDNA, pmol)."),
                     (PRIMER_R, "Reverse PCR primer (ssDNA, pmol)."),
                     (SEQ_PRIMER, "Sequencing primer (ssDNA, pmol).")):
    state.register(state.ComponentType(
        _name, "solute", "pmol",
        properties={"length_nt": PRIMER_LENGTHS[_name], "full_length_fraction": 1.0, "priming_fraction": 1.0,
                    "mispriming": 1.0, "offtarget_bp": NONSPECIFIC_BP},
        property_bounds={"length_nt": _LENGTH, "full_length_fraction": _FRACTION, "priming_fraction": _FRACTION,
                         "mispriming": MISPRIMING_BOUNDS, "offtarget_bp": _LENGTH},
        extinction_per_cm=_ssdna_extinction(PRIMER_LENGTHS[_name]), description=_text))
for _name, _length, _extra, _text in (
        (TEMPLATE, TEMPLATE_BP, {"target_bp": AMPLICON_BP},
         "Linearised plasmid PCR template from the scenario (dsDNA, ng); target_bp is the primed region."),
        (AMPLICON, AMPLICON_BP, {"promoter_intact_fraction": 1.0}, "Target PCR product (dsDNA, ng)."),
        (NONSPECIFIC, NONSPECIFIC_BP, {}, "Nonspecific PCR product (dsDNA, ng)."),
        (DIMER, DIMER_BP, {}, "Primer dimer (dsDNA, ng).")):
    state.register(state.ComponentType(
        _name, "solute", "ng", properties={"length_bp": _length, **_extra},
        property_bounds={"length_bp": _LENGTH,
                         **{key: _LENGTH if key == "target_bp" else _FRACTION for key in _extra}},
        spectrum="uv_dsDNA", description=_text))
state.register(state.ComponentType(FRAGMENTS, "solute", "ng", properties=BIN_DEFAULTS, property_bounds=_BIN_BOUNDS,
                                   spectrum="uv_dsDNA",
                                   description="DNase digestion fragments (ng), mass fractions in log-length bins."))
state.register(state.ComponentType(DNTP, "solute", "nmol", extinction_per_cm=_NUCLEOTIDE_EXTINCTION,
                                   description="dNTP mix, nmol of each of the four (concentration of each in mM)."))
state.register(state.ComponentType(NTP, "solute", "nmol", extinction_per_cm=_NUCLEOTIDE_EXTINCTION,
                                   description="NTP mix, nmol of each of the four (concentration of each in mM)."))
# activity: share of the nominal units that survived heat (starts at 1); lot_activity: the hidden lot factor
# (lambda_pol, lambda_T7 of design section 3.4) that scales the rate, not the units.
for _name, _rules, _text in ((TAQ, {}, "Taq DNA polymerase (U); activity is the heat-surviving share of the units."),
                             (T7_RNAP, _RULES, "T7 RNA polymerase (U); its reaction rule drives IVT on the clock."),
                             (DNASE, _RULES, "DNase I (U); its reaction rule digests DNA on the clock."),
                             (EXOSAP, _RULES, "ExoSAP enzyme mix (U); its reaction rule removes primers and dNTP.")):
    _extra = {"premature_fraction": PREMATURE_DEFAULT} if _name == T7_RNAP else {}
    state.register(state.ComponentType(_name, "solute", "U",
                                       properties={"activity": 1.0, "lot_activity": 1.0, **_extra},
                                       property_bounds={"activity": ACTIVITY_BOUNDS, "lot_activity": ACTIVITY_BOUNDS,
                                                        **{key: FRACTION_BOUNDS for key in _extra}},
                                       rules=_rules, description=_text))
state.register(state.ComponentType(RNA_FULL, "solute", "ng", properties={"length_nt": TRANSCRIPT_NT},
                                   property_bounds={"length_nt": _LENGTH}, rules=_EXPOSURE,
                                   extinction_per_cm=rna_workflow.rna_extinction,
                                   description="Full-length IVT transcript only (ng); degradation moves mass to rna_short."))
state.register(state.ComponentType(RNA_ABORTIVE, "solute", "ng", properties={"length_nt": ABORTIVE_NT},
                                   property_bounds={"length_nt": ABORTIVE_BOUNDS}, rules=_EXPOSURE,
                                   extinction_per_cm=rna_workflow.rna_extinction,
                                   description="T7 abortive initiation oligos (ng)."))
state.register(state.ComponentType(RNA_SHORT, "solute", "ng", properties=BIN_DEFAULTS, property_bounds=_BIN_BOUNDS,
                                   rules=_EXPOSURE, extinction_per_cm=rna_workflow.rna_extinction,
                                   description="Premature-termination and degradation RNA (ng), log-length bins."))
for _name, _unit, _text in ((BUFFER_SALT, "µmol", "Reaction buffer salt (µmol); Qubit matrix quench input."),
                            (SYBR, "units", "SYBR Green I dsDNA dye of the CFX runs."),
                            (QUBIT_DSDNA_DYE, "units", "Qubit 1X dsDNA HS working-solution dye."),
                            (QUBIT_RNA_DYE, "units", "Qubit RNA HS working-solution dye."),
                            (FA_MARKER, "units", "Fragment Analyzer diluent marker."),
                            (FA_LADDER, "units", "Fragment Analyzer sizing ladder."),
                            (BIGDYE, "pmol", "BigDye dye terminators (pmol).")):
    state.register(state.ComponentType(_name, "solute", _unit, description=_text))
state.register(state.ComponentType(
    SEQ_PRODUCTS, "solute", "pmol",
    properties={"target_share": 1.0, "residual_dntp_ratio": 0.0, "mean_length_nt": SEQ_PRODUCT_NT},
    property_bounds={"target_share": _FRACTION, "residual_dntp_ratio": (0.0, float("inf")), "mean_length_nt": _LENGTH},
    description="Dye-terminated extension products of the sequencing reaction (pmol)."))
state.register(state.ComponentType(XTERMINATOR, "particulate", "mg", rules=_EXPOSURE,
                                   description="BigDye XTerminator beads (mg); exposure rule reads shaking."))
del _name, _length, _extra, _text, _rules, _unit

COMPONENTS = (*PRIMERS, TEMPLATE, AMPLICON, NONSPECIFIC, DIMER, FRAGMENTS, DNTP, NTP, *ENZYMES, *RNAS, BUFFER_SALT,
              SYBR, QUBIT_DSDNA_DYE, QUBIT_RNA_DYE, FA_MARKER, FA_LADDER, BIGDYE, SEQ_PRODUCTS, XTERMINATOR)
