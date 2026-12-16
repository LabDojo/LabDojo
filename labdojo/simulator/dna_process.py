"""DNA chain process models of batch B1 (docs/design/dna_chain_design.md sections 2.1 and 3.1).

Preparative PCR engine. Per amplifying cycle n of a CFX program (section 3.1):

    g_i = lambda_pol * G_c(1, L_i) * a_n * phi_inh                                   i in {X, Y, D}
    s_i = d / (d + K_d) * c_E U / (c_E U + M) * 1 / (1 + [i] / K_i)
    intents   dX~ = (T + X) g_X s_X (1 - nu f_off)
              dY~ = Y g_Y s_Y + nu f_off (T + X) g_X s_X
              dD~ = D g_D s_D + k_D nu F R V a_n U / U_0
    alpha = min(1, F V / sum, R V / sum, d V / (B / 4)),  B = sum_i d_i~ (2 L_i - l_F - l_R)
    made  = alpha * intents; primers drop by sum(made) each, every dNTP by alpha B / 4

K_d is the apparent half-saturating dNTP concentration (dna_pcr.k_dntp_um), not a dissociation constant; at
measured magnitudes the d / (d + K_d) soft limit sets the low-dNTP plateau and alpha's dNTP branch only guards
conservation (design section 3.1). G_c is ThermalCycle.gain, nu the existing ThermalCycle.nonspecific_fraction times the hidden pair factor, phi_inh
the inhibition term of sample_types.pcr_efficiency (its base efficiency set to 1: no second base efficiency). T is
the plasmid template (pmol of target regions); it never counts as product and is not consumed. Products are pmol of
duplex; mass is 0.66 ng per pmol and bp. Taq loses activity on every second the block is at denaturing
temperature, U <- U 2^(-dt / t_half), which over one cycle is U_{n+1} = U_n 2^(-t_hot / t_half).

CFX ownership (section 2.1.1). While a PreparativeCycler job runs, its plate reports BlockConditions: no
temperature and no humidity (the clock neither relaxes the well temperature nor evaporates it, the sealed plate
does not evaporate in the block), plus the job window and the compiled block program. DnaChainClock
(dna_chain_workcell.py) settles reaction and exposure on its own fixed grid of k h: every grid step that overlaps
the window is expanded with ``block_entries`` into spans at the block temperature (holds, ramps cut every
dna_cfx.ramp_piece_c) and the cycle-end and plate-read events of the program, and the same step function applies
the same well operators to them in the same order as outside the block. The CFX therefore never integrates on a
grid of its own: the cuts are absolute k h boundaries (section 2.1.2), a stop simply ends the window (only
completed cycles, continuous rules up to the stop, S14), a clock that runs past end_s treats the rest as ambient,
and the products are in the plate wells when the job ends (S17). At the end of a job the well temperatures are
written back to the ambient temperature (dna_cfx.writeback_well_c), not to the last block temperature.

Everything in the component ledger is evaluator state; only cycles_completed, durations and the qPCR readings of
run_protocol are public.
"""

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import ceil, exp, floor, sqrt
from sys import float_info

from labdojo.simulator import dna_samples as dna
from labdojo.simulator import sample_clock
from labdojo.simulator import sample_state as state
from labdojo.simulator import sample_types
from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError
from labdojo.simulator.nucleic_acid_devices import RealTimePCR, cycle_profile, melt_derivative, value


DESIGN = "docs/design/dna_chain_design.md"
NEB_TAQ = ("NEB Taq DNA Polymerase with Standard Taq Buffer (M0273) protocol, Reaction setup table: 0.2 uM each "
           "primer, 200 uM each dNTP, 1.25 U per 50 uL, 1.5 mM MgCl2; 1 pg to 10 ng plasmid template is the "
           "recommended amount (checked online in the parameter review of 2026-11-29)")
PARAMETERS = {}


def _p(name, value_, unit, evidence, source, affects):
    PARAMETERS[name] = {"range" if isinstance(value_, tuple) else "value": value_, "unit": unit,
                        "evidence": evidence, "source": source, "affects": affects}
    return value_


# ------------------------------------------------------------------------------------------- PCR parameters
MASS_NG_PER_PMOL_BP = _p(
    "dna_pcr.mass_ng_per_pmol_bp", 0.66, "ng/(pmol bp)", "assumption",
    f"1 bp of duplex DNA is about 660 g/mol (sodium salt), so 1 pmol of an L bp duplex is 0.66 L ng; consistent with "
    f"the common 1 ug of 1000 bp = 1.52 pmol. {DESIGN} §3.1 rechecks the arithmetic; no primary source was "
    "checked in this step.", "PCR 产物 pmol 与 ng 的换算，决定引物上限对应的产量（10 pmol 每条引物约 3.3 µg 500 bp）")
LAMBDA_POL = _p(
    "dna_pcr.lambda_pol", (0.6, 1.05), "1", "assumption",
    f"Hidden polymerase lot factor, stored as taq_polymerase lot_activity. {DESIGN} sections 3.4 and 4.3: the range "
    "holds no effect (1.0), near zero (0.97) and a clear effect (0.6); S4 distribution chosen by this project.",
    "PCR 每循环增益的批次因子（隐藏）")
K_DNTP_UM = _p(
    "dna_pcr.k_dntp_um", 8.0, "µM", "assumption",
    "Apparent half-saturating dNTP concentration of the per-cycle gain (not a dissociation constant), each dNTP. "
    "Anchored on the steady-state single-nucleotide incorporation Km of Taq: Pospisil et al. 2022 Table 4 (dCTP 5.65, "
    "dTTP 9.37 uM) and Lutz et al. 1999 NAR 27:2792 Table 1 (dTTP 8.98 uM); Kim et al. 2016 PLoS One 11:e0147234 "
    "fit an apparent per-cycle K of 33.3 uM with the concentration basis not stated. This value is not a measurement "
    "of the model parameter itself; sensitivity range 5 to 33 uM (parameter review of 2026-11-29). At 8 uM the "
    f"dNTP branch of alpha never binds in the usual recipes: 20 uM dNTP plateaus through the d / (d + K) soft limit "
    f"({DESIGN} §3.1), alpha's dNTP branch only guards conservation. Replaces the 1 uM of B1a step 2.",
    "dNTP 不足时每循环增益下降的形状（表观半饱和常数），20 µM 时平台由软限制给出")
CAPACITY_NG_PER_U = _p(
    "dna_pcr.capacity_ng_per_u", 8000.0, "ng/U", "assumption",
    f"Calibration rule of {DESIGN} §3.4: with the default recipe (1.25 U per 50 uL) c_E U = 10 ug, at least "
    "three times the 3.3 ug primer-limited yield, so the polymerase capacity term never sets the plateau. No vendor "
    "yield-per-unit figure exists (parameter review of 2026-11-29); the NEB unit (15 nmol dNTP incorporated in "
    "30 min at 75 C) is an activity definition of another dimension and cannot be converted into this value.", "聚合酶容量项，酶失活后增益下降")
K_REANNEAL_NM = _p(
    "dna_pcr.k_reanneal_nm", 10.0, "nM", "assumption",
    f"Product concentration that halves a species' gain by reannealing ({DESIGN} §3.4). No primary data; "
    "with 10 ng plasmid the 500 bp product reaches the primer limit near cycle 37 (validate_dna_pcr_model table).",
    "产物复性对增益的抑制，按物种分开，决定平台前的线性段和杂产物占比上升")
TAQ_HALF_LIFE_S = _p(
    "dna_pcr.taq_half_life_95c_s", 2850.0, "s", "measured",
    "Taq half-life at 95 C: Lawyer et al. 1993, PCR Methods Appl 2:275, page 282 and Fig. 7, about 45 to 50 min "
    "(2,700 to 3,000 s; 97.5 C about 9 min), checked online in the parameter review of 2026-11-29. The former 40 min "
    "came from a vendor FAQ of another product. Applied to every second the block is at or above "
    "qpcr.denature_min_c, ramp pieces, the initial denaturation and melt steps included (design section 3.1 counts "
    "only the hold time t_hot); its use at 90 to 100 C other than 95 C is an extrapolation (assumption).",
    "Taq 在变性段的失活")
MISPRIMING_PAIR = _p(
    "dna_pcr.mispriming_pair", (0.2, 3.0), "1", "assumption",
    f"Hidden primer-pair factor on nu ({DESIGN} sections 3.4 and 4.3), carried as the primers' mispriming "
    "property (geometric mean of the two). Includes 1.0; S4 distribution chosen by this project.",
    "非特异引发的引物对因子（隐藏）")
NONSPECIFIC_BP = _p(
    "dna_pcr.nonspecific_bp", (150.0, 1200.0), "bp", "assumption",
    f"Hidden length of the off-target product of a primer pair ({DESIGN} §3.4), carried as the primers' "
    "offtarget_bp property (mean of the two). Chosen to fall inside DNF-477 50 to 1,500 bp.",
    "非特异产物长度（隐藏）")
MISPRIMING_EXTENDABLE = _p(
    "dna_pcr.mispriming_extendable", 0.003, "1", "assumption",
    "Share of the priming events under nonspecific conditions that extend into an amplifiable off-target product "
    f"(f_off, {DESIGN} §3.1). Fitted by this project to the B1 numbers: 54 C annealing gives an off-target "
    "share near 0.20 at the plateau, 56 C about 0.15, 57 C and above none (nu = 0). No primary data.",
    "低退火温度下非特异产物的播种量")
DIMER_SEED = _p(
    "dna_pcr.dimer_seed", 1e-7, "pmol/(µM² µL)", "assumption",
    f"De novo primer-dimer seeding k_D ({DESIGN} §3.4: measurable dimer after 35 cycles below 55 C). With "
    "the default recipe it gives about 10 to 20 ng of 58 bp dimer at 52 to 54 C annealing and none at 60 C. "
    "Chosen by this project; no primary data.", "引物二聚体的播种量")
DEFAULT_RECIPE = _p(
    "dna_pcr.default_recipe", {"primer_um": 0.2, "dntp_um": 200.0, "taq_u": 1.25, "volume_ul": 50.0,
                               "mgcl2_mm": 1.5, "template_ng": [0.001, 10.0]}, "-", "spec",
    NEB_TAQ, "默认 PCR 配方（场景储液）；测试用它核对产量区间")
ROUNDOFF = 1e-12  # relative: a reagent drawn to within rounding of zero is set to zero (numerical, not physics)

# ------------------------------------------------------------------------------------------- CFX parameters
WRITEBACK = _p(
    "dna_cfx.writeback_well_c", "ambient temperature of the workcell", "°C", "assumption",
    f"{DESIGN} sections 2.1 and 2.1.1 item 5: a 20 uL thin-wall well leaves the block and reaches room temperature "
    "within tens of seconds, so the clock must not relax it from the last block temperature (that would count heat "
    "damage a second time).", "作业结束后写回的孔温")
WRITEBACK_FALLBACK_C = _p(
    "dna_cfx.writeback_fallback_c", 22.0, "°C", "assumption",
    "Used only when the cycler has not yet seen the ambient conditions (no clock advance during the job); the "
    "default workcell room temperature of this project.", "无环境温度时写回的孔温")
RAMP_PIECE_C = _p(
    "dna_cfx.ramp_piece_c", 1.0, "°C", "assumption",
    "Numerical resolution of this project: a ramp is cut where the block crosses each multiple of 1 C and every "
    "piece acts at its mid temperature, so temperature-dependent rules see the ramp to within 0.5 C. The cuts "
    "depend on the program only, so they never move with the clock calls.", "升降温段的分片分辨率")
WELL_FOLLOWS_BLOCK = _p(
    "dna_cfx.well_follows_block", "well temperature equals block temperature", "-", "assumption",
    "20 to 50 uL in a thin-wall PCR plate on the CFX block; the lag of a few seconds is left out. Chosen by this "
    "project.", "CFX 作业期间孔温取热块温度")
BLOCK_EVAPORATION = _p(
    "dna_cfx.block_evaporation", 0.0, "µL", "assumption",
    f"{DESIGN} §2.1.1: a heat-sealed plate under the heated lid does not evaporate during the run.",
    "CFX 作业期间不结算蒸发")
SYBR_RFU_PER_NG = _p(
    "dna_cfx.sybr_rfu_per_ng", 1e-3, "RFU/ng", "assumption",
    "SYBR Green signal per ng of duplex DNA in a run_protocol well, on the scale of the existing synthetic qPCR "
    "traces (threshold 0.1 RFU near 100 ng). Chosen by this project; reading noise follows design section 5.1 "
    "B-14 later.", "run_protocol 荧光随双链 DNA 质量的标度")


# =========================================================================================== PCR engine

@dataclass(frozen=True)
class PcrState:
    """Amounts the PCR engine works on (pmol unless stated); evaluator state only."""

    template: float      # T, target regions on the plasmid template
    target: float        # X, duplex
    nonspecific: float   # Y, duplex
    dimer: float         # D, duplex
    primer_f: float      # priming-capable forward primer
    primer_r: float      # priming-capable reverse primer
    dntp: float          # each of the four dNTPs
    units: float         # surviving polymerase units U
    units0: float        # nominal polymerase units U_0
    volume_ul: float


@dataclass(frozen=True)
class PcrLengths:
    target: float
    nonspecific: float
    dimer: float
    primer_f: float
    primer_r: float

    def bases(self, length):
        """New nucleotides per duplex: two extended strands, each without its primer."""
        return 2 * length - self.primer_f - self.primer_r


def intents(pcr, cycle, *, activation, lot, inhibition, mispriming, lengths):
    """(dX~, dY~, dD~) of one cycle (design section 3.1 step 1)."""
    volume = pcr.volume_ul
    if volume <= 0:
        return 0.0, 0.0, 0.0
    dntp_um = pcr.dntp / volume
    capacity_ng = CAPACITY_NG_PER_U * pcr.units
    mass_ng = MASS_NG_PER_PMOL_BP * (lengths.target * (pcr.template + pcr.target)
                                     + lengths.nonspecific * pcr.nonspecific + lengths.dimer * pcr.dimer)
    capacity = capacity_ng / (capacity_ng + mass_ng) if capacity_ng > 0 else 0.0
    common = dntp_um / (dntp_um + K_DNTP_UM) * capacity

    def saturation(amount):  # reannealing: each species only sees its own concentration (nM)
        return common / (1.0 + amount / volume * 1000.0 / K_REANNEAL_NM)

    def gain(length):
        return lot * cycle.gain(1.0, length) * activation * inhibition

    nu = min(1.0, cycle.nonspecific_fraction() * mispriming)
    primed = (pcr.template + pcr.target) * gain(lengths.target) * saturation(pcr.target)
    seeded = nu * MISPRIMING_EXTENDABLE * primed
    target = primed - seeded
    nonspecific = pcr.nonspecific * gain(lengths.nonspecific) * saturation(pcr.nonspecific) + seeded
    enzyme = pcr.units / pcr.units0 if pcr.units0 > 0 else 0.0
    dimer = (pcr.dimer * gain(lengths.dimer) * saturation(pcr.dimer)
             + DIMER_SEED * nu * (pcr.primer_f / volume) * (pcr.primer_r / volume) * volume * activation * enzyme)
    return target, nonspecific, dimer


def ration(pcr, intended, bases):
    """alpha of design section 3.1 step 2: no reagent can be drawn below what is left in the well."""
    demand = sum(intended)
    limits = [1.0]
    if demand > 0:
        limits += [pcr.primer_f / demand, pcr.primer_r / demand]
    if bases > 0:
        limits.append(pcr.dntp / (bases / 4))
    return min(limits)


def consumption(intended, bases, alpha):
    """(primer pmol used from each primer, pmol used of each dNTP) for the rationed increments."""
    return alpha * sum(intended), alpha * bases / 4


def _draw(have, used):
    left = have - used
    if left < 0 and -left <= ROUNDOFF * max(have, used):
        return 0.0
    return left


def pcr_cycle(pcr, cycle, *, activation, lot, inhibition, mispriming, lengths):
    """(new PcrState, (made X, Y, D), alpha) after one amplifying cycle (design section 3.1 step 3)."""
    intended = intents(pcr, cycle, activation=activation, lot=lot, inhibition=inhibition, mispriming=mispriming,
                       lengths=lengths)
    bases = sum(amount * lengths.bases(length)
                for amount, length in zip(intended, (lengths.target, lengths.nonspecific, lengths.dimer)))
    alpha = ration(pcr, intended, bases)
    made = tuple(alpha * amount for amount in intended)
    primers, dntp = consumption(intended, bases, alpha)
    return replace(pcr, target=pcr.target + made[0], nonspecific=pcr.nonspecific + made[1],
                   dimer=pcr.dimer + made[2], primer_f=_draw(pcr.primer_f, primers),
                   primer_r=_draw(pcr.primer_r, primers), dntp=_draw(pcr.dntp, dntp)), made, alpha


def taq_decay(activity, seconds):
    return activity * 2.0 ** (-seconds / TAQ_HALF_LIFE_S)


# ------------------------------------------------------------------------------------------- well <-> engine

def _length(well, name, prop, default):
    item = well.components.get(name)
    return item.properties[prop] if item is not None else default


def _pair(well, prop, combine):
    values = [state.property_of(well, name, prop) for name in (dna.PRIMER_F, dna.PRIMER_R)]
    return combine(values)


def pcr_inputs(well):
    """(PcrState, PcrLengths, lot, mispriming, inhibition) of a well; None when the PCR engine does not act."""
    components = getattr(well, "components", state.EMPTY)
    if dna.TAQ not in components or dna.BIGDYE in components or well.volume_ul <= 0:
        return None
    primer_f = state.property_of(well, dna.PRIMER_F, "length_nt")
    primer_r = state.property_of(well, dna.PRIMER_R, "length_nt")
    target_bp = _length(well, dna.AMPLICON, "length_bp",
                        _length(well, dna.TEMPLATE, "target_bp", dna.AMPLICON_BP))
    nonspecific_bp = _length(well, dna.NONSPECIFIC, "length_bp",
                             _pair(well, "offtarget_bp", lambda pair: sum(pair) / 2))
    dimer_bp = _length(well, dna.DIMER, "length_bp", primer_f + primer_r - 5.0)
    lengths = PcrLengths(target_bp, nonspecific_bp, dimer_bp, primer_f, primer_r)
    plasmid_bp = state.property_of(well, dna.TEMPLATE, "length_bp")
    taq = components[dna.TAQ]

    def pmol(name, length_bp):
        return state.amount(well, name) / (MASS_NG_PER_PMOL_BP * length_bp)

    def priming(name):
        return state.amount(well, name) * state.property_of(well, name, "priming_fraction")

    pcr = PcrState(template=pmol(dna.TEMPLATE, plasmid_bp), target=pmol(dna.AMPLICON, target_bp),
                   nonspecific=pmol(dna.NONSPECIFIC, nonspecific_bp), dimer=pmol(dna.DIMER, dimer_bp),
                   primer_f=priming(dna.PRIMER_F), primer_r=priming(dna.PRIMER_R),
                   dntp=state.amount(well, dna.DNTP) * 1000.0, units=taq.amount * taq.properties["activity"],
                   units0=taq.amount, volume_ul=well.volume_ul)
    mispriming = _pair(well, "mispriming", lambda pair: sqrt(pair[0] * pair[1]))
    inhibition = sample_types.pcr_efficiency(well, 1.0)
    return pcr, lengths, taq.properties["lot_activity"], mispriming, inhibition


def _primer_after(item, left_priming):
    """Primer ComponentState once its priming-capable strands are down to ``left_priming`` pmol."""
    priming = item.amount * item.properties["priming_fraction"]
    full = item.amount * item.properties["full_length_fraction"]
    amount = item.amount - priming + left_priming
    if amount <= 0:
        return None
    full_left = full * (left_priming / priming) if priming > 0 else full
    return state.ComponentState(amount, state.FrozenMap(item.properties | {
        "priming_fraction": left_priming / amount, "full_length_fraction": min(1.0, full_left / amount)}))


def _add_product(components, name, pmol, length_bp, **properties):
    if pmol <= 0:
        return
    portion = state.ComponentState(MASS_NG_PER_PMOL_BP * length_bp * pmol, state.FrozenMap(
        state.component_type(name).properties | {"length_bp": length_bp, **properties}))
    components[name] = state.merge(components.get(name), portion)


def _promoter_share(well):
    item = well.components[dna.PRIMER_F]
    priming = item.properties["priming_fraction"]
    return min(1.0, item.properties["full_length_fraction"] / priming) if priming > 0 else 0.0


def _pcr_cycle_effect(well, *, cycle, activation, conditions):
    inputs = pcr_inputs(well)
    if inputs is None or dna.PRIMER_F not in well.components or dna.PRIMER_R not in well.components:
        return well
    pcr, lengths, lot, mispriming, inhibition = inputs
    after, made, _ = pcr_cycle(pcr, cycle, activation=activation, lot=lot, inhibition=inhibition,
                               mispriming=mispriming, lengths=lengths)
    if not any(made):
        return well
    components = dict(well.components)
    promoter = _promoter_share(well)
    for name, left in ((dna.PRIMER_F, after.primer_f), (dna.PRIMER_R, after.primer_r)):
        updated = _primer_after(components[name], left)
        if updated is None:
            components.pop(name)
        else:
            components[name] = updated
    left = after.dntp / 1000.0
    if left > 0:
        components[dna.DNTP] = replace(components[dna.DNTP], amount=left)
    else:
        components.pop(dna.DNTP, None)
    _add_product(components, dna.AMPLICON, made[0], lengths.target, promoter_intact_fraction=promoter)
    _add_product(components, dna.NONSPECIFIC, made[1], lengths.nonspecific)
    _add_product(components, dna.DIMER, made[2], lengths.dimer)
    return replace(well, components=state.components(components))


def _taq_decay_effect(well, *, elapsed_s, temperature_c, conditions):
    _check_operator_inputs(well, elapsed_s, temperature_c)
    item = getattr(well, "components", state.EMPTY).get(dna.TAQ)
    if item is None or temperature_c is None or temperature_c < value("qpcr.denature_min_c") or elapsed_s <= 0:
        return well
    activity = taq_decay(item.properties["activity"], elapsed_s)
    return replace(well, components=state.components(
        {**well.components, dna.TAQ: replace(item, properties=state.FrozenMap(item.properties | {"activity": activity}))}))


_PCR_READS = (state.LIQUID, dna.TEMPLATE, dna.TAQ, dna.BIGDYE, sample_types.INHIBITOR, dna.PRIMER_F, dna.PRIMER_R,
              dna.DNTP, dna.AMPLICON, dna.NONSPECIFIC, dna.DIMER)
PCR_CYCLE = state.Operation("dna_pcr_cycle", _pcr_cycle_effect, reads=_PCR_READS,
                            changes=(dna.PRIMER_F, dna.PRIMER_R, dna.DNTP, dna.AMPLICON, dna.NONSPECIFIC, dna.DIMER))
TAQ_HEAT_DECAY = state.Operation("dna_taq_heat_decay", _taq_decay_effect, reads=(dna.TAQ,), changes=(dna.TAQ,))


def sybr_signal(well):
    """SYBR Green RFU of a well: duplex DNA mass times dna_cfx.sybr_rfu_per_ng, zero without the dye."""
    components = getattr(well, "components", state.EMPTY)
    if dna.SYBR not in components:
        return 0.0
    mass = sum(state.amount(well, name) for name in (dna.TEMPLATE, dna.AMPLICON, dna.NONSPECIFIC, dna.DIMER))
    return SYBR_RFU_PER_NG * mass


# =========================================================================================== CFX program

@dataclass(frozen=True)
class BlockProgram:
    """A compiled CFX program, times relative to the job start (s).

    segments  contiguous (t0, t1, start_c, end_c) from 0 to duration_s: ramps, holds and plate scans
    cycles    (t, ThermalCycle, n) end of the n-th amplifying cycle
    reads     t of each plate read (end of its scan)
    """

    segments: tuple
    cycles: tuple
    reads: tuple
    melt_temperatures: tuple
    melt_times: tuple
    duration_s: float
    initial_hot_s: float
    ends: tuple = field(default=(), compare=False, repr=False)  # t1 of each segment, for bisection

    def __post_init__(self):
        object.__setattr__(self, "ends", tuple(segment[1] for segment in self.segments))

    def activation(self, cycle):  # ThermalRun.activation of nucleic_acid_devices
        initial = min(1.0, self.initial_hot_s / value("qpcr.activation_s"))
        return 1.0 - (1.0 - initial) * exp(-(cycle - 1) / value("qpcr.activation_cycles"))

    def completed(self, started_s, end_s):
        """Amplifying cycles that ended by ``end_s`` of a job started at ``started_s``."""
        return sum(1 for time, _, _ in self.cycles if started_s + time <= end_s)

    def reads_by(self, started_s, end_s):
        return sum(1 for time in self.reads if started_s + time <= end_s)


def _check_number(parameter, number, *, minimum=-float_info.max, maximum=float_info.max, positive=False):
    if (type(number) not in (int, float) or not minimum <= number <= maximum
            or (positive and number <= 0)):
        fix = "Enter a finite number"
        if positive:
            fix += " greater than zero"
        if minimum != -float_info.max:
            fix += f" and at least {minimum}"
        if maximum != float_info.max:
            fix += f" and at most {maximum}"
        raise ValidationError(parameter, f"Invalid numeric value for {parameter}", fix)


def _check_temperature(temperature_c):
    if temperature_c is not None:
        _check_number("temperature_c", temperature_c, minimum=-273.15)


def _check_operator_inputs(well, elapsed_s, temperature_c):
    if not hasattr(well, "volume_ul"):
        raise ValidationError("well", "An operator needs a well state", "Pass a well, including an empty well if needed")
    _check_number("elapsed_s", elapsed_s, minimum=0)
    _check_temperature(temperature_c)


def _check_keys(path, entry, allowed):
    if entry.keys() - allowed:
        raise ValidationError(path, f"{path} contains unsupported fields", f"Use only {', '.join(sorted(allowed))}")


def _melt_steps(melt):
    return int((melt["end_temperature"] - melt["start_temperature"]) / melt["increment"] + 1e-9)


def _check_protocol(protocol, specifications):
    stages = protocol.get("stages") if isinstance(protocol, dict) else None
    if not isinstance(stages, (list, tuple)) or not stages:
        raise ValidationError("protocol.stages", "A thermal program needs at least one stage",
                              "Provide a sequence of stage objects")
    _check_keys("protocol", protocol, {"stages", "melt"})
    required = {"min_block_temperature_c", "max_block_temperature_c", "average_ramp_rate_c_s", "max_ramp_rate_c_s",
                "scan_single_channel_s"}
    if not isinstance(specifications, Mapping) or not required <= specifications.keys():
        raise ValidationError("specifications", "The thermal block specifications are incomplete",
                              "Pass the loaded device's complete specifications")
    low, high = specifications["min_block_temperature_c"], specifications["max_block_temperature_c"]
    average_rate = specifications["average_ramp_rate_c_s"]
    max_rate = specifications["max_ramp_rate_c_s"]
    _check_number("specifications.min_block_temperature_c", low)
    _check_number("specifications.max_block_temperature_c", high, minimum=low)
    _check_number("specifications.max_ramp_rate_c_s", max_rate, positive=True)
    _check_number("specifications.average_ramp_rate_c_s", average_rate, maximum=max_rate, positive=True)
    _check_number("specifications.scan_single_channel_s", specifications["scan_single_channel_s"], minimum=0)
    for index, stage in enumerate(stages):
        path = f"protocol.stages[{index}]"
        steps = stage.get("steps") if isinstance(stage, Mapping) else None
        if not isinstance(steps, (list, tuple)) or not steps:
            raise ValidationError(f"{path}.steps", "Each stage needs at least one step",
                                  "Provide a stage object with a sequence of steps")
        _check_keys(path, stage, {"steps", "repeats"})
        repeats = stage.get("repeats")
        if type(repeats) is not int or repeats < 1:
            raise ValidationError(f"{path}.repeats", "Each stage needs a positive integer repeat count",
                                  "Set repeats to a positive integer")
        for step_index, step in enumerate(steps):
            step_path = f"{path}.steps[{step_index}]"
            if not isinstance(step, Mapping):
                raise ValidationError(step_path, "A step must be an object", "Provide temperature and hold_seconds")
            _check_keys(step_path, step, {"temperature", "hold_seconds", "rate", "plate_read"})
            _check_number(f"{step_path}.temperature", step.get("temperature"), minimum=low, maximum=high)
            _check_number(f"{step_path}.hold_seconds", step.get("hold_seconds"), minimum=0)
            _check_number(f"{step_path}.rate", step.get("rate", average_rate), maximum=max_rate, positive=True)
            if type(step.get("plate_read", False)) is not bool:
                raise ValidationError(f"{step_path}.plate_read", "plate_read must be a boolean", "Use true or false")

    melt = protocol.get("melt")
    if melt is not None:
        if not isinstance(melt, Mapping):
            raise ValidationError("protocol.melt", "The melt scan must be an object", "Provide a melt scan object")
        _check_keys("protocol.melt", melt, {"start_temperature", "end_temperature", "increment", "hold_seconds", "rate"})
        for key in ("start_temperature", "end_temperature"):
            _check_number(f"protocol.melt.{key}", melt.get(key), minimum=low, maximum=high)
        _check_number("protocol.melt.increment", melt.get("increment"), minimum=value("qpcr.melt_min_increment_c"))
        _check_number("protocol.melt.hold_seconds", melt.get("hold_seconds"), minimum=0)
        _check_number("protocol.melt.rate", melt.get("rate", average_rate), maximum=max_rate, positive=True)
        if _melt_steps(melt) < 1:
            raise ValidationError("protocol.melt.end_temperature", "A melt scan needs at least two points",
                                  "Increase end_temperature or choose a smaller increment")


def compile_program(protocol, specifications):
    """Block temperature program of ``protocol``.

    The time arithmetic follows nucleic_acid_devices.thermal_run (with amplify_non_read_cycles) addition for
    addition, so cycle ends, reads and the duration are the same numbers; unlike thermal_run it accepts programs
    without a plate read (preparative PCR, holds)."""
    _check_protocol(protocol, specifications)
    block_c = value("qpcr.start_temperature_c")
    now_s = 0.0
    average_rate = specifications["average_ramp_rate_c_s"]
    scan_s = specifications["scan_single_channel_s"]
    hot_c = value("qpcr.denature_min_c")
    initial_hot_s = 0.0
    segments, events, reads, melt_times, melt_temperatures = [], [], [], [], []

    def move(target_c, hold_s, rate):
        nonlocal block_c, now_s
        ramp_s = abs(target_c - block_c) / rate
        start = now_s
        now_s += ramp_s + hold_s
        if ramp_s > 0:
            segments.append((start, start + ramp_s, block_c, target_c))
        if now_s > start + ramp_s:
            segments.append((start + ramp_s, now_s, target_c, target_c))
        block_c = target_c

    def scan():
        nonlocal now_s
        start = now_s
        now_s += scan_s
        segments.append((start, now_s, block_c, block_c))

    for stage in protocol["stages"]:
        steps = stage["steps"]
        read_index = next((index for index, step in enumerate(steps) if step.get("plate_read")), None)
        if read_index is not None:
            ordered = steps[read_index + 1:] + steps[:read_index + 1]
            read_cycle = cycle_profile(ordered, hot_c, average_rate)
            first_cycle = (cycle_profile(steps[:read_index + 1], hot_c, average_rate)
                           if read_index < len(steps) - 1 else read_cycle)
            non_read_cycle = None
        else:
            profile = cycle_profile(steps, hot_c, average_rate)
            non_read_cycle = profile if profile.can_amplify() else None
        for repeat in range(stage["repeats"]):
            for step in steps:
                temperature, hold = step["temperature"], step["hold_seconds"]
                move(temperature, hold, step.get("rate", average_rate))
                if (not reads and not events and read_index is None
                        and non_read_cycle is None and temperature >= hot_c):
                    initial_hot_s += hold
                if step.get("plate_read"):
                    scan()
                    reads.append(now_s)
                    profile = read_cycle if repeat else first_cycle
                    events.append((now_s, profile if profile.can_amplify() else None))
            if non_read_cycle is not None:
                events.append((now_s, non_read_cycle))
    if melt := protocol.get("melt"):
        low, increment = melt["start_temperature"], melt["increment"]
        count = _melt_steps(melt)
        melt_temperatures = [round(low + index * increment, 9) for index in range(count + 1)]
        for temperature in melt_temperatures:
            move(temperature, melt["hold_seconds"], melt.get("rate", average_rate))
            scan()
            melt_times.append(now_s)
    cycles, number = [], 0
    for time_s, profile in events:
        if profile is not None:
            number += 1
            cycles.append((time_s, profile, number))
    _check_number("protocol.duration_s", now_s, minimum=0)
    return BlockProgram(tuple(segments), tuple(cycles), tuple(reads), tuple(melt_temperatures), tuple(melt_times),
                        now_s, initial_hot_s)


# =========================================================================================== block settlement

@dataclass(frozen=True)
class BlockConditions(sample_clock.Conditions):
    """Conditions of a plate on the CFX block during a job (design section 2.1.1).

    temperature_c and relative_humidity stay None: the clock neither moves the well temperature nor evaporates
    the plate inside the window. The window [start_s, end_s] (end_s the expected finish) and the program let
    DnaChainClock settle reaction and exposure at the block temperature on its own grid; ``after`` are the
    surroundings once the window has closed (a clock that runs past end_s before the cycler records the rest
    with them). ``reads`` collects run_protocol plate reads by (well, index)."""

    on_block: bool = True
    start_s: float = 0.0
    end_s: float = 0.0
    job_id: str = ""
    program: BlockProgram | None = field(default=None, compare=False, repr=False)
    after: sample_clock.Conditions | None = field(default=None, compare=False, repr=False)
    reads: dict | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Span:
    """A stretch of one grid step at one well temperature; ``conditions`` are the recorded ones."""

    start_s: float
    end_s: float
    temperature_c: float | None
    conditions: object

    @property
    def duration(self):
        return self.end_s - self.start_s

    @property
    def on_block(self):
        return isinstance(self.conditions, BlockConditions)


@dataclass(frozen=True)
class CycleEnd:
    time_s: float
    cycle: object
    number: int
    activation: float
    conditions: object


@dataclass(frozen=True)
class ReadPoint:
    time_s: float
    index: int
    conditions: object


def _ramp_cuts(t0, t1, c0, c1, low, high):
    """Times in (low, high) where a ramp from c0 at t0 to c1 at t1 crosses a multiple of dna_cfx.ramp_piece_c."""
    step = RAMP_PIECE_C
    lo, hi = sorted((c0, c1))
    first, last = floor(lo / step) + 1, ceil(hi / step) - 1
    cuts = []
    for k in range(first, last + 1):
        time_s = t0 + (k * step - c0) / (c1 - c0) * (t1 - t0)
        if low < time_s < high:
            cuts.append(time_s)
    return sorted(cuts)


def block_entries(block, low, high):
    """Spans and events of ``block``'s program inside [low, high] (absolute s), in time order."""
    program, origin = block.program, block.start_s
    low, high = max(low, origin), min(high, block.end_s)
    if high <= low:
        return []
    entries = []
    # Bisect on relative times, then compare absolute times exactly (two segments of slack for rounding).
    for index in range(max(0, bisect_right(program.ends, low - origin) - 2), len(program.segments)):
        t0, t1, c0, c1 = program.segments[index]
        s0, s1 = origin + t0, origin + t1
        if s0 >= high:
            break
        a, b = max(low, s0), min(high, s1)
        if b <= a:
            continue
        if c0 == c1:
            entries.append(Span(a, b, c0, block))
            continue
        edges = [a, *_ramp_cuts(s0, s1, c0, c1, a, b), b]
        for u, v in zip(edges, edges[1:]):
            mid = (u + v) / 2
            entries.append(Span(u, v, c0 + (c1 - c0) * (mid - s0) / (s1 - s0), block))
    events = [CycleEnd(origin + time, cycle, number, program.activation(number), block)
              for time, cycle, number in program.cycles if low < origin + time <= high]
    events += [ReadPoint(origin + time, index, block) for index, time in enumerate(program.reads)
               if low < origin + time <= high]
    # An event at t comes after the span that ends at t and before the one that starts there.
    keyed = [((entry.start_s, 1), entry) for entry in entries] + [((entry.time_s, 0), entry) for entry in events]
    return [entry for _, entry in sorted(keyed, key=lambda pair: pair[0])]


def merge_spans(entries):
    """Join neighbouring block spans at the same temperature, so a program split into equal holds settles like one
    hold (design section 2.1.2: 1800 s in one step equals 900 s plus 900 s). Clock spans are left as recorded."""
    out = []
    for entry in entries:
        previous = out[-1] if out else None
        if (isinstance(entry, Span) and isinstance(previous, Span) and entry.on_block and previous.on_block
                and previous.end_s == entry.start_s and previous.temperature_c == entry.temperature_c):
            out[-1] = Span(previous.start_s, entry.end_s, entry.temperature_c, entry.conditions)
        else:
            out.append(entry)
    return out


# =========================================================================================== the cycler

def _rejected(name):
    def method(self, *args, **kwargs):
        raise DefinedExecutionError(
            "CommandRejected", f"{name} is not available on the DNA chain cycler: its block program cannot be "
            "settled on the clock grid", "use run_thermal_program, or run_protocol for a SYBR qPCR read")
    method.__name__ = name
    method.__doc__ = f"Rejected in DNA layouts (design section 2.1.1 item 7): {name} runs a kernel-built program."
    return method


class PreparativeCycler(RealTimePCR):
    """CFX Opus 96 of the DNA chain (design section 2.1): thermal programs that act on every filled well.

    run_thermal_program runs a program without measurement; run_protocol runs one with plate reads and returns a
    SYBR qPCR analysis of the selected wells (analyze re-analyses it). Both settle through BlockConditions on the
    clock grid. The inherited synthetic-template jobs are rejected (design section 2.1.1 item 7)."""

    PROGRAM_COMMANDS = ("run_thermal_program", "run_protocol")
    TARGET = "dsDNA"

    def __init__(self, asset, instance=None, *, seed=0, faults=None, **options):
        super().__init__(asset, instance, seed=seed, faults=faults, **options)
        # The catalogue entry (evaluation fingerprint) only lists run_qpcr: both new jobs share its states.
        self._commands = {**self._commands, **{name: self._commands["run_qpcr"] for name in self.PROGRAM_COMMANDS}}
        self._programs = {}
        self._ambient = None

    run_qpcr = _rejected("run_qpcr")
    start = run_qpcr
    run_template_qpcr = _rejected("run_template_qpcr")
    run_sample_qpcr = _rejected("run_sample_qpcr")
    run_fragment_qc = _rejected("run_fragment_qc")

    # ---------------------------------------------------------------- jobs

    def _check_fill(self, nominal_volume_ul, block_max_volume):
        if block_max_volume is not None:
            _check_number("block_max_volume", block_max_volume, positive=True)
        if nominal_volume_ul is None:
            filled = [well.volume_ul for well in self._plate.wells.values() if well.volume_ul > 0]
            nominal_volume_ul = max(filled) if filled else None
        if nominal_volume_ul is not None:
            _check_number("nominal_volume_ul", nominal_volume_ul, positive=True)
            self.check_reaction_fill(nominal_volume_ul, block_max_volume)

    @staticmethod
    def _check_analysis(window, threshold, cycles):
        if threshold is not None:
            _check_number("threshold_rfu", threshold, positive=True)
        RealTimePCR._check_analysis(window, threshold, cycles)

    def _check_time(self, now_s):
        if now_s is not None:
            _check_number("now_s", now_s, minimum=0)
        return super()._check_time(now_s)

    def run_thermal_program(self, protocol=None, *, now_s=None, nominal_volume_ul=None, block_max_volume=None):
        """Run a block program on the whole plate. Returns the job id."""
        self._require_state("run_thermal_program")
        self._require_plate()
        protocol = deepcopy(self.protocol if protocol is None else protocol)
        program = compile_program(protocol, self._specifications)
        self._check_fill(nominal_volume_ul, block_max_volume)
        now_s = self._check_time(now_s)
        job_id = self._start_job("run_thermal_program", now_s, program.duration_s,
                                 {"protocol": protocol, "cycles": len(program.cycles)})
        self._programs[job_id] = (program, {})
        return job_id

    def run_protocol(self, wells, *, control, panel, standards=None, now_s=None, nominal_volume_ul=None,
                     block_max_volume=None, baseline_window=None, threshold_rfu=None):
        """Run the configured program with plate reads; SYBR signal of ``wells`` and ``control`` from the process
        model. The whole plate is heated and settled, not only the read wells."""
        self._require_state("run_protocol")
        self._require_plate()
        if not isinstance(wells, Iterable) or isinstance(wells, (str, bytes, bytearray, Mapping)):
            raise ValidationError("wells", "Reaction wells must be a sequence of well names",
                                  "Provide the names in acquisition order")
        wells = tuple(wells)
        if any(not isinstance(name, str) or not name for name in wells):
            raise ValidationError("wells", "Each reaction well must be a nonempty string", "Provide well names")
        if not isinstance(control, str) or not control:
            raise ValidationError("control", "The control must name one well", "Provide a nonempty well name")
        if not isinstance(panel, str) or not panel.strip():
            raise ValidationError("panel", "The panel must have a label", "Provide a nonempty string label")
        selected = (*wells, control)
        if not wells or len(set(selected)) != len(selected) or any(name not in self._plate.wells for name in selected):
            raise ValueError("run_protocol needs distinct loaded reaction wells and a separate control well")
        for name in selected:
            if self._plate.wells[name].volume_ul <= 0:
                parameter = "control" if name == control else "wells"
                raise ValidationError(parameter, f"Selected well {name} is empty",
                                      "Select wells that contain liquid")
        if standards is not None and not isinstance(standards, Mapping):
            raise ValidationError("standards", "Standards must map well names to amounts",
                                  "Provide a mapping or omit standards")
        standards = dict(standards or {})
        if not standards.keys() <= set(wells):
            raise ValueError("Each standard must name a reaction well")
        for name, amount in standards.items():
            _check_number(f"standards.{name}", amount, positive=True)
        protocol = deepcopy(self.protocol)
        program = compile_program(protocol, self._specifications)
        if not program.reads:
            raise ValueError("run_protocol needs a program with a plate read; use run_thermal_program otherwise")
        self._check_analysis(baseline_window, threshold_rfu, len(program.reads))
        self._check_fill(nominal_volume_ul, block_max_volume)
        now_s = self._check_time(now_s)
        with self._sync_clock(now_s):
            baseline = {name: sybr_signal(self._plate.wells[name]) for name in selected}
        job_id = self._start_job("run_protocol", now_s, program.duration_s, {
            "panel": panel, "replicates": 1, "baseline_window": list(baseline_window) if baseline_window else None,
            "threshold_rfu": threshold_rfu, "cycles": len(program.cycles)})
        self._truth[job_id].update(reactions={(name, self.TARGET): None for name in selected}, baseline=baseline,
                                   standards={(name, self.TARGET): amount for name, amount in standards.items()},
                                   trace_control=(control, self.TARGET))
        self._programs[job_id] = (program, {})
        return job_id

    def analyze(self, job_id, *, baseline_window=None, threshold_rfu=None):
        """Re-analyse a run_protocol job. A finished job of this cycler without plate reads (run_thermal_program, or
        run_protocol stopped before its first read) is rejected with a defined error; its cycles_completed stays as
        reported (S14), it simply has nothing to re-analyse."""
        if not isinstance(job_id, str) or not job_id:
            raise ValidationError("job_id", "A job identifier must be a nonempty string",
                                  "Use the identifier returned when the job was started")
        job = self.job_result(job_id)
        if (job["command"] in self.PROGRAM_COMMANDS and job["status"] in ("completed", "stopped")
                and not self._acquisitions.get(job_id)):
            raise DefinedExecutionError(
                "CommandRejected", f"Job {job_id} has no plate reads, so there is nothing to re-analyse",
                "run run_protocol with a plate read and let it pass at least one read before stopping")
        return super().analyze(job_id, baseline_window=baseline_window, threshold_rfu=threshold_rfu)

    # ---------------------------------------------------------------- clock interface

    def _job_conditions(self, job, ambient):
        self._ambient = ambient
        entry = self._programs.get(job["job_id"])
        if entry is None:
            return super()._job_conditions(job, ambient)
        program, reads = entry
        # end_s is the expected finish: the CFX has no mid-run faults (catalogue), and stop_run ends the job and so
        # the window early. If a mid-run fault is ever added, end_s must become the fault time (S14).
        return BlockConditions(start_s=job["started_s"], end_s=job["expected_finish_s"], job_id=job["job_id"],
                               program=program, after=ambient, reads=reads)

    def _writeback_c(self):
        ambient = self._ambient.temperature_c if self._ambient is not None else None
        return WRITEBACK_FALLBACK_C if ambient is None else ambient

    def _effect(self, job, elapsed_s, error):
        entry = self._programs.pop(job["job_id"], None)
        if entry is None:
            return super()._effect(job, elapsed_s, error)
        program, reads = entry
        end_s = job["started_s"] + elapsed_s
        writeback = self._writeback_c()
        for name in sorted(self._plate.wells):
            well = self._plate.wells[name]
            if well.volume_ul > 0:
                self._plate.wells[name] = replace(well, temperature_c=writeback)
        public = {"cycles_completed": program.completed(job["started_s"], end_s), "program_s": program.duration_s}
        hidden = {"writeback_c": writeback, "segments": len(program.segments)}
        if job["command"] == "run_protocol":
            public |= self._protocol_result(job, program, reads, end_s)
        return public, hidden

    def _protocol_result(self, job, program, reads, end_s):
        ledger = self._truth[job["job_id"]]
        count = program.reads_by(job["started_s"], end_s)
        settings = job["parameters"]
        if count == 0:
            return {"panel": settings["panel"], "measurements": []}
        melt_steps = sum(1 for time in program.melt_times if job["started_s"] + time <= end_s)
        temperatures = program.melt_temperatures[:melt_steps]
        raw, melts = {}, {}
        for key in ledger["reactions"]:
            name = key[0]
            raw[key] = [[ledger["baseline"][name], *(reads[name, index] for index in range(count))]]
            if temperatures:
                well = self._plate.wells[name]
                scale = SYBR_RFU_PER_NG if dna.SYBR in well.components else 0.0
                peaks = ((value("qpcr.target_melt_c"), scale * state.amount(well, dna.AMPLICON)),
                         (value("qpcr.off_target_melt_c"), scale * state.amount(well, dna.NONSPECIFIC)),
                         (value("qpcr.dimer_melt_c"), scale * state.amount(well, dna.DIMER)))
                melts[key] = melt_derivative(peaks, temperatures, self.parameters["melt_width_c"])
        acquisition = {"cycles": count, "raw_traces": raw, "melt_temperatures": temperatures, "melt_derivatives": melts}
        self._acquisitions[job["job_id"]] = acquisition
        window = settings["baseline_window"]
        if window is not None and window[1] > count:
            window = None
        return self._analyze(job, ledger, acquisition, window, settings["threshold_rfu"])


def read_point(reads, well_name, index, well):
    """Record a run_protocol plate read (called by the clock step; repeated settlement writes the same value)."""
    reads[well_name, index] = sybr_signal(well)


__all__ = ["BLOCK_EVAPORATION", "BlockConditions", "BlockProgram", "CycleEnd", "PCR_CYCLE", "PARAMETERS", "PcrLengths",
           "PcrState", "PreparativeCycler", "ReadPoint", "Span", "TAQ_HEAT_DECAY", "block_entries", "compile_program",
           "intents", "merge_spans", "pcr_cycle", "pcr_inputs", "ration", "sybr_signal"]
