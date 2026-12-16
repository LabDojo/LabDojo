"""LGC Biosearch MerMade 192E primer synthesis and the handoff into a reagent stock (DNA chain batch B2).

Design: docs/design/dna_chain_design.md section 2.3 (device table), section 3.1 line 283 (which strands prime and
which keep the full 5' tail), section 4.1 (components), section 6.1 (fingerprint guards) and section 7 row B2
(content and acceptance).

The per-cycle chemistry is the CHEM-023 oligomer model of synthesis_devices.py, reused by subclassing
``synthesis_devices.Oligosynt`` without editing that file: detritylation, coupling, oxidation, capping and wash act
on the sequence-free length distribution ``oligo_N{k}`` plus capped truncations ``oligo_N{k}_capped``, exactly as on
the Cytiva AKTA oligosynt. Two differences of the instrument, both settings of its manual:

    default_trityl_setting   Trityl Off removes the final 5' DMT, Trityl On keeps it on the full-length chains
    default_support_type     Standard support carries the first base (n-1 couplings), Universal carries none (n)

The MerMade method is a Poseidon script of Coupling, Deblock, Oxidize, Capping and Wash steps with no native fields
in equivalents, column volumes or mL/min, so the numeric settings keep CHEM-023's names, values and ranges
(``recirculation_time`` renamed ``coupling_time``: the MerMade injects and waits inside the column instead of
recirculating). CHEM-023's ``flow_rate`` and ``uv_wavelengths`` are not offered: the MerMade has valve-controlled
injection and no online trityl monitor (LGC oligonucleotide synthesis reagents catalogue, 3rd edition, pp. 114-115,
table 6), so the DMT amount the model computes stays in the evaluator record and never enters a result, a status or
a manual. Cycle time is one fitted parameter (a 20-unit run takes about 3.5 h, the brochure's nominal figure), not a
flow rate times a volume.

Plate model. A plate position holds one container whose wells are the 96 columns (the plate-as-container of design
section 1.3); the container reuses the smallest column format of the project (``oligo_column_1_2ml``) because the
column format of the MerMade plate is not in the survey and the batch layer validates formats against
``synthesis_devices.CONTAINER_FORMATS``. Each column carries its own on-column distribution in its own well, so the
shared sample state of the workcell still owns every chain (S1).

Handoff. ``cleave_deprotect_desalt`` is a job of ``handoff.duration_s`` that only settles the batch layer and checks
preconditions; the material move is ``cleave_deprotect_desalt(station, workcell, ...)``, which settles the workcell,
lets ``align`` bring the batch layer to the same moment, harvests the column wells into one primer component and
calls ``DnaChainWorkcell.receive_stock``. The recovery of the step is a hidden draw (``handoff.recovery``); the job
receipt reports the nominal scale and concentration only.

Every chain amount and fraction in this module is evaluator state (design section 2.0, S2): public are the settings,
the progress and durations, the reagent volumes, the head door state and the nominal handoff receipt.
"""

from dataclasses import dataclass, replace
from math import exp
from random import Random

from labdojo.simulator import dna_samples as dna
from labdojo.simulator import sample_state as state
from labdojo.simulator import synthesis_devices as chem
from labdojo.simulator.absorbance_reader import Well
from labdojo.simulator.device_commands import ValidationError
from labdojo.simulator.physchem_devices import StationError, spec


PRODUCT_PAGE = ("https://www.biosearchtech.com/mermade-192e/mermade-192e%2C-96-well-format-of-columns/p/AXMM192E")
MANUAL_SOURCE = ("LGC Biosearch MerMade 192E user's manual, printed pp. 17, 27, 55, 60 and 69-70 (B2 vendor check "
                 "of design section 2.3)")
NATIVE_VALUES = "MerMade 原生数值范围未提供，沿用项目既有模型值"

PARAMETERS = {}


def _p(name, value, unit, evidence, source, affects):
    PARAMETERS[name] = {"range" if isinstance(value, tuple) else "value": value, "unit": unit, "evidence": evidence,
                        "source": source, "affects": affects}
    return value


def _s(kind, description, *, evidence, source, affects, **keys):
    return spec(kind, description, evidence=evidence, source=source, affects=affects, **keys)


def check_head_door(station):
    """The injection head access door interlock: the slide door sensor stops the deck while the door is open."""
    if station.head_door_open:
        raise StationError("CommandRejected", f"{station.device_id} has the injection head access door open",
                           "close the head door before starting a synthesis")


# ------------------------------------------------------------------------------------------- numeric model

CYCLE_TIME_S = _p(
    "mermade_192e.cycle_time_s", 630.0, "s", "fitted",
    "LGC MerMade 192E brochure page 7: a 20 nt run takes about 3.5 h (the brochure does not say whether both plates "
    "are full; the product page's '192 columns in under 3 h' gives no length). One single nominal figure is used for "
    "every cycle: 12600 s / 20 cycle equivalents (19 couplings plus the final detritylation of a 20-mer on Standard "
    "support) = 630 s per cycle. A Universal 20-mer runs one coupling more and takes 13230 s.",
    "循环时长：合成作业的总时长与进度")
HANDOFF_DURATION_S = _p(
    "handoff.duration_s", 7200.0, "s", "assumption",
    "Cleavage from the support, base deprotection and desalting are one stage (design sections 1.2 and 2.3); the "
    "vendor material gives no time for it (design section 7, B2 row). 7200 s (2 h) is one order-of-magnitude "
    "assumption of this project; the step's chemistry is not modelled.",
    "交接作业时长：柱上产物变成储液之前的等待")
HANDOFF_RECOVERY = _p(
    "handoff.recovery", (0.6, 1.0), "1", "assumption",
    "Hidden recovery of the cleavage, deprotection and desalting of this project, carried by the evaluator record "
    "only. Uniform draw over 0.6 to 1.0 with three tiers of design section 4.3 style: 0.6 (clear loss), 0.95 (near "
    "no loss) and 1.0 (no effect). No vendor or literature value for this column format.",
    "交接回收比例（隐藏）：柱上 pmol 乘回收比例得到储液 pmol")
PRIMING_MIN_NT = _p(
    "dna_pcr.priming_min_nt", 20.0, "nt", "assumption",
    "Design section 3.1 and section 3.4 table row dna_pcr.priming_min_nt: a primer needs its 3' part of 20 nt to "
    "prime; usual primer design rule. B1 did not need the value, the handoff mapping is its first use.",
    "可引发链的最短长度：低于它的链不能引发 PCR")
TAIL_NT = _p(
    "dna_pcr.tail_nt", 23.0, "nt", "assumption",
    "Design section 1.1: the forward primer is about 43 nt with a 5' T7 promoter tail and its priming part is the "
    "20 nt above, so the tail l_tail of section 3.1 is 43 - 20 = 23 nt. The retention of the tail by an uncapped "
    "deletion chain is 1 - l_tail / L (section 3.1): a deletion outside the 5' tail keeps it, one inside the tail "
    "does not. Only the forward primer carries the tail; the reverse and sequencing primers have l_tail = 0 and "
    "their full-length fraction is the share of exact full-length chains.",
    "正向引物尾段长度：决定未封端缺失链保留尾的比例（反向和测序引物为 0）")
SUPPORT_LOADING = _p(
    "mermade_192e.support_loading_umol_g", 100.0, "µmol/g", "assumption",
    "The project's existing support loading, the default of synthesis_devices.support (100 µmol/g; 1 g of support "
    "carries 100 µmol of sites). The MerMade column loading is not in the survey. It turns the support mass of a "
    "Universal column into its site count, because a Universal column carries no pre-attached base.",
    "Universal 载体的柱位数量：载体质量换算成初始位点")
TRITYL_MAP = _p(
    "mermade_192e.trityl_map", "fixed to the default trityl setting of every column", "-", "spec",
    "LGC Biosearch MerMade 192E user's manual, Trityl Map (printed pp. 55, 60 and 69-70, B2 vendor check of design "
    "section 2.3). Fixed: the per-column Trityl Map is a real setting this model does not support (rule I4 asks a "
    "setting the model cannot take to be registered as fixed with its reason), so every column follows "
    "default_trityl_setting.",
    "固定：逐柱三苯甲基设置不可调，全部柱位用 default_trityl_setting")

# The CHEM-023 chemistry constants reused unchanged (detritylation and capping in column volumes, coupling in
# contact time and excess, the per-instrument coupling ceiling).
CHEMISTRY = chem.OLIGO_CHEMISTRY

PLATE_FORMAT = "oligo_column_1_2ml"
REAGENT_FORMAT = "oligo_reagent_bottle"
REAGENTS = ("monomer_N", "activator", "oxidation", "cap_a", "cap_b", "detritylation", "wash")
COLUMNS = tuple(f"{row}{column}" for row in "ABCDEFGH" for column in range(1, 13))
PLATE_POSITIONS = ("left", "right")
PRIMER_STOCKS = {"primer_f": dna.PRIMER_F, "primer_r": dna.PRIMER_R, "primer_seq": dna.SEQ_PRIMER}


def primer_for_stock(name):
    """Primer component of a stock name (``primer_f``, ``primer_r``, ``primer_seq``); None for any other name."""
    return PRIMER_STOCKS.get(name)


# ------------------------------------------------------------------------------------------- on-column state

@dataclass(frozen=True)
class Chains:
    """On-column chains of one column: uncapped chains by length and capped truncations by length (nmol)."""

    uncapped: dict
    capped: dict

    def __add__(self, other):
        out = {**self.uncapped}
        for length, amount in other.uncapped.items():
            out[length] = out.get(length, 0.0) + amount
        capped = {**self.capped}
        for length, amount in other.capped.items():
            capped[length] = capped.get(length, 0.0) + amount
        return Chains(out, capped)

    def total_nmol(self):
        return sum(self.uncapped.values()) + sum(self.capped.values())


def column_chains(well):
    """The on-column chains of one column well (the sequence-free oligo_N{k} and oligo_N{k}_capped amounts)."""
    uncapped, capped = {}, {}
    for length in range(1, chem.MAX_LENGTH + 1):
        amount = well.amount(chem.oligo(length))
        if amount > 0:
            uncapped[length] = amount
        if length < chem.MAX_LENGTH:
            amount = well.amount(chem.oligo(length, True))
            if amount > 0:
                capped[length] = amount
    return Chains(uncapped, capped)


@dataclass(frozen=True)
class PrimerContent:
    """What one column (or a pool of equal-length columns) hands to the primer stock."""

    amount_pmol: float
    length_nt: float
    full_length_fraction: float
    priming_fraction: float


def primer_content(chains, *, length_nt, trityl_on, recovery=1.0, sites_nmol=None, priming_min_nt=None,
                   tail_nt=None):
    """Primer stock content of one column's on-column chains (design section 3.1 line 283).

    The amount and the two fractions are shares of the loaded synthesis scale (``sites_nmol``), not of the chains
    that happen to survive: the design says the support type "directly determines the full-length fraction", and a
    Universal column that loses a first coupling loses a site rather than shortening a chain. With the scale as the
    denominator, amount x full_length_fraction is the exact pmol of full-length chains and amount x priming_fraction
    the exact pmol of priming-capable chains, for both support types. ``sites_nmol`` defaults to the chain total for
    a standalone call on a distribution whose sites all carry chains (a Standard column).

    ``amount_pmol``   pmol of the loaded scale times ``recovery`` (nmol of the batch layer to pmol).
    ``priming_fraction``  share of chains of at least ``priming_min_nt`` units: chains not shorter than the 3' part
        of the primer can prime, capped or not.
    ``full_length_fraction``  share of chains that keep the complete 5' tail. Only full-length chains carry it; a
        capped truncation lost its 5' end; an uncapped deletion chain keeps the tail in the proportion 1 - l_tail / L
        (the deletion falls outside the 5' tail). A primer with no 5' tail (l_tail = 0, the reverse and sequencing
        primers) has no tail to keep, so its full-length fraction counts the exact full-length chains only and never
        the uncapped truncations. A chain that keeps its final 5' DMT (Trityl On) has no usable 5' end either, so
        with Trityl On the whole full-length fraction is 0 (assumption: a primer that keeps its DMT is not used
        downstream).

    The amplicon's promoter-intact fraction is the ratio of the two (dna_process._promoter_share), not the
    full-length fraction itself.
    """
    priming_min_nt = PRIMING_MIN_NT if priming_min_nt is None else priming_min_nt
    tail_nt = TAIL_NT if tail_nt is None else tail_nt
    if not length_nt or length_nt <= 0:
        raise ValueError("a primer needs a positive length_nt")
    total = chains.total_nmol() if sites_nmol is None else sites_nmol
    if total <= 0:
        return PrimerContent(0.0, float(length_nt), 0.0, 0.0)
    primable = sum(amount for length, amount in chains.uncapped.items() if length >= priming_min_nt)
    primable += sum(amount for length, amount in chains.capped.items() if length >= priming_min_nt)
    full = 0.0
    if not trityl_on:
        full = chains.uncapped.get(int(round(length_nt)), 0.0)
        if tail_nt > 0:
            truncated = sum(amount for length, amount in chains.uncapped.items() if length != round(length_nt))
            full += truncated * (1 - tail_nt / length_nt)
    return PrimerContent(total * 1000.0 * recovery, float(length_nt), min(1.0, full / total),
                         min(1.0, primable / total))


def column_truth(cell):
    """Evaluator view of every column of every plate in ``cell`` (the kernel truth() reads well A1 only)."""
    out = {}
    for container_id, container in sorted(cell.containers.items()):
        if container.format != PLATE_FORMAT:
            continue
        out[container_id] = {name: {"volume_ul": well.volume_ul, "temperature_c": well.temperature_c,
                                    "components": {component: item.amount
                                                   for component, item in sorted(well.components.items())}}
                             for name, well in sorted(container.plate.wells.items())}
    return out


# ------------------------------------------------------------------------------------------- plates and columns

def new_column_plate(cell, *, label="", container_id=None, bed_ul=None):
    """A plate of 96 columns: one container whose wells are the columns of the batch layer.

    ``bed_ul`` overrides the per-column bed volume of the container format (the CHEM-023 column volumes of
    detritylation, oxidation and wash are multiples of it); None keeps the format's capacity.
    """
    container_id = cell.new_container(PLATE_FORMAT, label=label, container_id=container_id)
    plate = cell.containers[container_id].plate
    if bed_ul is not None:
        plate.well_capacity_ul = float(bed_ul)
    for name in COLUMNS:
        if name not in plate.wells:
            plate.wells[name] = Well(0.0, 0.0)
    return container_id


def fill_column(cell, container_id, column, *, support_mg, support_type="Standard"):
    """Load one column: its support and, on Standard support, the first base (sites = support mass x loading)."""
    if column not in COLUMNS:
        raise ValueError(f"unknown column {column!r}")
    if support_type not in ("Standard", "Universal"):
        raise ValueError(f"unknown support type {support_type!r}")
    components = {chem.SUPPORT: state.state(chem.SUPPORT, support_mg)}
    if support_type == "Standard":
        components[chem.oligo(1)] = state.state(chem.oligo(1), support_mg * SUPPORT_LOADING)
    plate = cell.containers[container_id].plate
    plate.wells[column] = replace(plate.wells[column], components=state.components(components))
    return plate.wells[column]


# ------------------------------------------------------------------------------------------- station

VERB_SYNTHESIS = "start_synthesis"
VERB_HANDOFF = "cleave_deprotect_desalt"


class MerMadeStation(chem.Oligosynt):
    """MerMade 192E: two column plates of 96 columns each, the CHEM-023 cycle model per column, no trityl readout."""

    KEY = "mermade_192e"
    DEFAULT_ID = "mermade"
    CHEM_ID = "mermade_192e"  # catalogue key of dna_chain_assets.toml, not a CHEM number
    LABEL = "LGC Biosearch MerMade 192E oligonucleotide synthesizer"
    POSITIONS = (*PLATE_POSITIONS, *REAGENTS)
    FORMATS = (PLATE_FORMAT, REAGENT_FORMAT)
    CANCEL = True
    LINEAGE_VESSELS = ()
    FAULT_FRACTION = 0.5
    STATUS = {
        "head_door_open": "the injection head access door is open; the deck cannot move while it is open",
        "columns": "per loaded plate position, every column and whether it is empty, loaded, synthesized or harvested",
    }
    FIDELITY = {
        "note": "96 柱格式固相合成，逐循环脱三苯甲基、偶联、氧化、封端和洗涤，沿用 CHEM-023 的无序列长度分布模型；"
                "两板各 96 柱，每柱独立长度。没有在线三苯甲基监测，不提供三苯甲基读数。数值设置沿用项目既有模型值，"
                "每循环时长按宣传册 20 nt 约 3.5 h 标定，交接回收比例和交接时长是仿真假设。",
        "source": PRODUCT_PAGE}
    SETTINGS = {
        "default_trityl_setting": _s(
            "string", "remove the final 5' DMT (Trityl Off) or keep it on the full-length chains (Trityl On)",
            enum=["Trityl On", "Trityl Off"], default="Trityl Off", evidence="spec", source=MANUAL_SOURCE,
            affects="全长链的 5' 末端：保留末端 DMT 的链没有可用的启动子尾（assumption：未去 DMT 的引物不用于下游，"
                    "所以 Trityl On 时 full_length_fraction 为 0；3' 引发能力不受影响）"),
        "default_support_type": _s(
            "string", "Standard support carries the first base, so an n-unit chain needs n-1 couplings; Universal "
                      "support carries none and needs n couplings", enum=["Standard", "Universal"],
            default="Standard", evidence="spec", source=MANUAL_SOURCE,
            affects="偶联循环数与全长比例：同一长度下 Universal 多一次偶联"),
        "monomer_equivalents": _s("number", "monomer equivalents per coupling relative to the column scale", unit="eq",
                                  minimum=1.0, maximum=5.0, default=2.0, evidence="assumption", source=NATIVE_VALUES,
                                  affects="偶联效率与单体消耗"),
        "coupling_time": _s("number", "contact time of the coupling mixture inside the column (CHEM-023 "
                                      "recirculation_time, renamed)", unit="min", minimum=0.0, maximum=30.0,
                            default=5.0, evidence="assumption", source=NATIVE_VALUES, affects="偶联效率"),
        "detritylation_volume": _s("number", "detritylation solution per cycle", unit="CV", minimum=0.5, maximum=30.0,
                                   default=6.0, evidence="assumption", source=NATIVE_VALUES,
                                   affects="脱三苯甲基完成度"),
        "oxidation_volume": _s("number", "oxidation solution per cycle", unit="CV", minimum=0.5, maximum=10.0,
                               default=2.0, evidence="assumption", source=NATIVE_VALUES, affects="试剂消耗"),
        "capping_volume": _s("number", "capping solutions A plus B per cycle", unit="CV", minimum=0.0, maximum=10.0,
                             default=2.0, evidence="assumption", source=NATIVE_VALUES,
                             affects="封端效率：未封端失败链继续增长成缺失链"),
        "wash_volume": _s("number", "wash solvent after each step", unit="CV", minimum=1.0, maximum=30.0,
                          default=5.0, evidence="assumption", source=NATIVE_VALUES, affects="洗涤溶剂消耗"),
    }
    COMMANDS = {VERB_SYNTHESIS: {
        "arguments": {
            "plate": _s("string", "plate position of the run", enum=list(PLATE_POSITIONS), evidence="spec",
                        source=MANUAL_SOURCE, affects="本次运行使用的柱板"),
            "columns": _s("string", "comma-separated column names of the plate, for example \"A1,B1\"",
                          evidence="spec", source=MANUAL_SOURCE,
                          affects="哪些柱位参与本次运行，每柱各自的长度决定偶联次数"),
            "lengths": _s("string", "comma-separated lengths of the columns in units, one per column, 1 to 60",
                          evidence="assumption",
                          source="model limit of this project: 1 to 60 units, as CHEM-023 (60 units)",
                          affects="每柱偶联次数"),
        },
        "description": "for each column: detritylate, wash, couple with monomer and activator inside the column, "
                       "oxidise, cap, wash; a Standard column starts with the first base on the support and needs "
                       "n-1 couplings, a Universal column needs n. The oligomer stays on the support in the column"},
        VERB_HANDOFF: {
            "arguments": {
                "plate": _s("string", "plate position of the harvested columns", enum=list(PLATE_POSITIONS),
                            evidence="spec", source=MANUAL_SOURCE, affects="交接的柱板"),
                "columns": _s("string", "comma-separated column names to harvest, one primer length per stock",
                              evidence="spec", source=MANUAL_SOURCE, affects="哪些柱位的产物进入储液"),
                "to_stock": _s("string", "name of the workcell reagent stock to receive the primer",
                               evidence="assumption",
                               source="stock naming of this project (design section 4.2: primer_f, primer_r); a new "
                                      "name is needed once the stock has been drawn from", affects="储液名称与组分"),
                "volume_ul": _s("number", "volume of the stock solution", unit="µL", minimum=1.0, maximum=2000.0,
                                evidence="assumption",
                                source="operator choice of this project: the nominal concentration of the receipt is "
                                       "the column scale over this volume", affects="储液标称浓度"),
                "primer": _s("string", "primer component of the stock; without it the stock name must be one of "
                                       "primer_f, primer_r, primer_seq", enum=list(dna.PRIMERS), required=False,
                              evidence="assumption",
                              source="this project: a re-handoff into a new stock name names its component "
                                     "explicitly, because the stock name is the agent's", affects="储液里的引物组分"),
            },
            "description": "cleave the product from the support, remove the base protecting groups and desalt into "
                           "the named workcell stock; the step's chemistry is one duration, the recovery is hidden, "
                           "and the receipt reports the nominal scale and concentration only"},
    }
    OFFICIAL_OPS_IMMEDIATE = {
        "standby": {"arguments": {}, "description": "enter standby and clear primed/flushed state"},
    }
    OFFICIAL_OPS_COMMANDS = {
        "prime_reagent_lines": {
            "arguments": {
                "duration_s": spec("number", "line priming duration (s)", unit="s", minimum=20.0, maximum=300.0,
                                   default=120.0, required=False),
            },
            "description": "prime all 7 reagent delivery lines to clear trapped air",
            "returns": "lines_primed, standby, elapsed_s",
        },
        "flush_manifolds": {
            "arguments": {
                "duration_s": spec("number", "anhydrous wash manifold flush duration (s)", unit="s", minimum=15.0,
                                   maximum=300.0, default=90.0, required=False),
            },
            "description": "flush vacuum manifolds dry with anhydrous wash solvent",
            "returns": "manifolds_flushed, standby, elapsed_s",
        },
        "vacuum_check": {
            "arguments": {
                "plate": spec("string", "optional plate position (left or right)", required=False),
                "duration_s": spec("number", "vacuum seal check duration (s)", unit="s", minimum=10.0, maximum=120.0,
                                   default=45.0, required=False),
            },
            "description": "test plate vacuum seal integrity on loaded column plates",
            "returns": "vacuum_checked, plate_vacuum_ok, elapsed_s",
        },
    }
    RESULTS = {
        "columns": "one entry per column of a synthesis run",
        "columns[].column": "column name",
        "columns[].length": "units of the method for that column",
        "columns[].completed_cycles": "couplings finished",
        "columns[].finished": "the column reached its length and the final step ran",
        "reagents_used_ml": "volume drawn per reagent position (mL)",
        "reagents_used_ml.monomer_N": "monomer solution (mL)",
        "reagents_used_ml.activator": "activator solution (mL)",
        "reagents_used_ml.oxidation": "oxidation solution (mL)",
        "reagents_used_ml.cap_a": "capping A (mL)",
        "reagents_used_ml.cap_b": "capping B (mL)",
        "reagents_used_ml.detritylation": "detritylation solution (mL)",
        "reagents_used_ml.wash": "wash solvent (mL)",
        "duration_s": "run time (s)",
        "handoff_plate": "plate position of a handoff",
        "handoff_columns": "harvested columns of a handoff",
        "handoff_stock": "stock name of a handoff",
        "handoff_volume_ul": "stock volume of a handoff (µL)",
        "handoff_length_nt": "primer length of the handoff (nt)",
        "nominal_scale_pmol": "nominal column scale of the harvested columns (pmol)",
        "nominal_concentration_uM": "nominal primer concentration of the stock (µM)",
        "handoff_completed": "the handoff job reached its end (a stopped job moves nothing)",
    }
    MANUAL = {
        "purpose": "Solid-phase synthesis of primers in the 96-well column format, one column plate at each of two "
                   "plate positions (192 columns), each column with its own length.",
        "principle": "Each cycle removes the acid-labile 5' DMT group from the chain ends, couples the activated "
                     "monomer inside the column, oxidises the new linkage and caps chains that failed to couple. An "
                     "uncapped failure keeps growing in later cycles and ends shorter than the method length; a "
                     "capped failure stops. The product is therefore a distribution of lengths. Standard support "
                     "already carries the first base, so an n-unit primer needs n-1 couplings; Universal support "
                     "needs n. The final 5' DMT is removed (Trityl Off) or kept (Trityl On); a primer that keeps it "
                     "has no usable 5' end. The instrument has no online trityl monitor, so no per-cycle trityl "
                     "readout is reported. Delivery happens in three steps: cleave from the support, remove the base "
                     "protecting groups, desalt. Their chemistry is not modelled; the step has one duration and one "
                     "hidden recovery, and the receipt gives the nominal scale and concentration of the stock.",
        "operation": "Load a column plate at the left or right plate position and the reagent bottles, close the "
                     "injection head access door, set the method, start the synthesis with the columns and their "
                     "lengths, then run cleave_deprotect_desalt into a workcell stock.",
        "preconditions": ["injection head access door closed", "a column plate at the chosen plate position",
                          "reagent bottles holding the volumes of the run", "distinct columns, one length each",
                          "Standard columns with the first base on the support, Universal columns without it",
                          "a finished synthesis on every selected column that has yet to be harvested"],
    }

    def __init__(self, cell, device_id, *, faults=None, official_ops=False, leaky_plate=None):
        super().__init__(cell, device_id, faults=faults, official_ops=False)
        self.head_door_open = False
        self._synthesized = {}
        self._handoff = None
        if official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            self.official_ops = True
            self._ops = _ops.mermade_init_state(cell.seed, device_id, leaky_plate=leaky_plate)

    def accept(self, position, container):
        expected = PLATE_FORMAT if position in PLATE_POSITIONS else REAGENT_FORMAT
        if container.format != expected:
            raise ValidationError("container", f"{position} takes {expected} containers, not {container.format}",
                                  f"load a {expected} at {position}")
        super().accept(position, container)

    # ------------------------------------------------------------- door and state
    def open_head_door(self):
        if self.active is not None:
            raise StationError("DeviceBusy", f"{self.device_id} is running {self.active}",
                               "wait for the run to end before opening the head door")
        self.head_door_open = True
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.mermade_on_open_door(self._ops)

    def close_head_door(self):
        self.head_door_open = False

    def standby(self):
        from labdojo.simulator import dna_qc_official_ops as _ops
        return _ops.mermade_standby(self)

    def run_immediate(self, verb, args):
        if verb == "standby":
            return self.standby()
        raise NotImplementedError(verb)

    def release(self, position):
        cid = super(chem.Oligosynt, self).release(position)
        if self.official_ops and position in PLATE_POSITIONS:
            self._ops["vacuum_checked"] = False
            if isinstance(self._ops.get("plate_vacuum_ok"), dict):
                self._ops["plate_vacuum_ok"].pop(position, None)
                if not self._ops["plate_vacuum_ok"]:
                    self._ops["plate_vacuum_ok"] = None
        return cid

    def recover(self):
        super(chem.Oligosynt, self).recover()
        if self.official_ops:
            self._ops["vacuum_checked"] = False
            self._ops["plate_vacuum_ok"] = None

    def _end(self, job_id, status, error):
        super(chem.Oligosynt, self)._end(job_id, status, error)
        if self.official_ops and status == "failed":
            self._ops["vacuum_checked"] = False
            self._ops["plate_vacuum_ok"] = None

    def hidden(self):
        out = super(chem.Oligosynt, self).hidden()
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.mermade_hidden_state(self._ops)
        return out

    def extra_state(self):
        columns = {}
        for position in PLATE_POSITIONS:
            if position not in self.tray:
                continue
            plate_id = self.tray[position]
            wells = self.cell.containers[plate_id].plate.wells
            statuses = {}
            for column in COLUMNS:
                record = self._synthesized.get((plate_id, column), {})
                if record.get("harvested"):
                    statuses[column] = "harvested"
                elif record.get("finished"):
                    statuses[column] = "synthesized"
                else:
                    statuses[column] = "loaded" if state.amount(wells[column], chem.SUPPORT) > 0 else "empty"
            columns[position] = statuses
        out = {"head_door_open": self.head_door_open, "columns": columns}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.mermade_public_state(self._ops)
        return out

    def draws(self):
        out = {"coupling_ceiling": self._ce_max}
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            out["official_ops"] = _ops.mermade_hidden_state(self._ops)
        return out

    # ------------------------------------------------------------- method
    def efficiencies(self, settings):
        """(detritylation, coupling, capping) completion of one cycle, the CHEM-023 formulas with coupling_time."""
        true_eq = settings["monomer_equivalents"]
        detrit = 1 - exp(-settings["detritylation_volume"] / CHEMISTRY["detritylation_cv"])
        contact = (settings["coupling_time"] + 0.5) * true_eq / CHEMISTRY["eq_ref"]
        coupling = self._ce_max * (1 - exp(-contact / CHEMISTRY["coupling_min"]))
        capping = 1 - exp(-settings["capping_volume"] / CHEMISTRY["capping_cv"])
        return detrit, coupling, capping

    def _volumes(self, cycles, scale_umol, cv_ml, final, settings):
        """Reagent volumes of one column with ``cycles`` couplings (mL), the CHEM-023 formulas."""
        monomer = settings["monomer_equivalents"] * scale_umol / 100.0
        return {"monomer_N": monomer * cycles, "activator": 1.5 * monomer * cycles,
                "oxidation": settings["oxidation_volume"] * cv_ml * cycles,
                "cap_a": settings["capping_volume"] * cv_ml / 2 * cycles,
                "cap_b": settings["capping_volume"] * cv_ml / 2 * cycles,
                "detritylation": settings["detritylation_volume"] * cv_ml * (cycles + (1 if final else 0)),
                "wash": settings["wash_volume"] * cv_ml * (4 * cycles + (1 if final else 0))}

    # ------------------------------------------------------------- parsing and preconditions
    @staticmethod
    def _columns(arguments):
        raw = arguments.get("columns")
        names = [name.strip() for name in raw.split(",")] if isinstance(raw, str) else []
        if not names or any(not name for name in names):
            raise ValidationError("columns", "columns must list column names", 'give e.g. "A1,B1"')
        if len(set(names)) != len(names):
            raise ValidationError("columns", "columns must be distinct", "remove the repeated column")
        unknown = [name for name in names if name not in COLUMNS]
        if unknown:
            raise ValidationError("columns", f"{unknown[0]!r} is not a column of the plate",
                                  f"use names from {COLUMNS[0]} to {COLUMNS[-1]}")
        return names

    @staticmethod
    def _lengths(arguments, count):
        raw = arguments.get("lengths")
        if not isinstance(raw, str):
            raise ValidationError("lengths", "lengths must be a comma-separated list", 'give e.g. "43,20"')
        try:
            lengths = [int(piece.strip()) for piece in raw.split(",")]
        except ValueError:
            raise ValidationError("lengths", "lengths must be whole units", 'give e.g. "43,20"') from None
        if len(lengths) != count:
            raise ValidationError("lengths", f"{len(lengths)} lengths for {count} columns",
                                  "give one length per column")
        for length in lengths:
            if not 1 <= length <= chem.MAX_LENGTH:
                raise ValidationError("lengths", f"length {length} is outside 1 to {chem.MAX_LENGTH} units",
                                      f"use 1 to {chem.MAX_LENGTH}")
        return lengths

    def _plate_container(self, position):
        if position not in PLATE_POSITIONS:
            raise ValidationError("plate", f"{position!r} is not a plate position",
                                  f"use one of {', '.join(PLATE_POSITIONS)}")
        return self.container(position)

    def _initial_chains(self, well, support_type, column):
        """(chains, sites_nmol) of a column before the run; enforces the support type of the method."""
        chains = column_chains(well)
        if support_type == "Standard":
            first = well.amount(chem.oligo(1))
            if first <= 0:
                raise StationError("InsufficientSample", f"column {column} holds no pre-attached first base",
                                   "load Standard support, or set default_support_type to Universal")
            if chains.total_nmol() - first > 1e-9:
                raise StationError("CommandRejected", f"column {column} already carries a synthesized product",
                                   "harvest it or load a fresh column plate")
            return Chains({1: first}, {}), first
        if chains.total_nmol() > 1e-9:
            raise StationError("CommandRejected", f"column {column} carries chains on a Universal method",
                               "load Universal support without a pre-attached base")
        support = well.amount(chem.SUPPORT)
        if support <= 0:
            raise StationError("InsufficientSample", f"column {column} holds no support", "load a packed column")
        return Chains({0: support * SUPPORT_LOADING}, {}), support * SUPPORT_LOADING

    # ------------------------------------------------------------- plans
    def plan(self, verb, args, settings):
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            if verb in _ops.MERMADE_OFFICIAL_VERBS:
                return _ops.mermade_plan_official(self, verb, args, REAGENTS, PLATE_POSITIONS)
            _ops.mermade_check_interlocks(self, verb)
        if verb == VERB_SYNTHESIS:
            return self._synthesis_plan(args, settings)
        if verb == VERB_HANDOFF:
            return self._handoff_plan(args, settings)
        raise ValidationError("action", f"{self.device_id} has no action {verb!r}", "use start_synthesis or "
                                                                                    "cleave_deprotect_desalt")

    @staticmethod
    def _cycles(support_type, length):
        """Couplings of one column: n on Universal support, n-1 on Standard support with the first base attached."""
        return length if support_type == "Universal" else length - 1

    def _synthesis_plan(self, args, settings):
        check_head_door(self)
        plate = self._plate_container(args["plate"])
        columns = self._columns(args)
        lengths = self._lengths(args, len(columns))
        support_type = settings["default_support_type"]
        trityl_on = settings["default_trityl_setting"] == "Trityl On"
        cv_ml = plate.plate.well_capacity_ul / 1000.0
        columns_info, bottles = [], {}
        for column, length in zip(columns, lengths):
            well = plate.plate.wells[column]
            chains, sites = self._initial_chains(well, support_type, column)
            cycles = self._cycles(support_type, length)
            columns_info.append({"column": column, "length": length, "cycles": cycles,
                                 "chains": chains, "sites_nmol": sites})
            for position, volume in self._volumes(cycles, sites / 1000.0, cv_ml, not trityl_on, settings).items():
                bottles[position] = bottles.get(position, 0.0) + volume
        containers = [plate.id]
        for position, volume in sorted(bottles.items()):
            bottle = self.container(position)
            if bottle.well.volume_ul < volume * 1000.0 - 1e-6:
                raise StationError("InsufficientSample", f"{position} holds less than {volume:.2f} mL",
                                   "refill the bottle")
            containers.append(bottle.id)
        effs = self.efficiencies(settings)
        if self.official_ops:
            from labdojo.simulator import dna_qc_official_ops as _ops
            effs = _ops.mermade_effective_efficiencies(self, settings, args["plate"], *effs, CHEMISTRY)
        plan = {"verb": VERB_SYNTHESIS, "plate": args["plate"], "plate_id": plate.id, "columns": columns_info,
                "settings": settings, "support_type": support_type, "trityl_on": trityl_on,
                "cv_ml": cv_ml, "containers": containers, "bottles": bottles,
                "efficiencies": effs, "job_rng": self.job_rng().random()}
        plan["outcome"] = self.simulate(plan)
        plan["duration_s"] = plan["outcome"]["duration_s"]
        return plan

    def _handoff_plan(self, args, settings):
        plate = self._plate_container(args["plate"])
        columns = self._columns(args)
        to_stock = args["to_stock"]
        component = args.get("primer") or primer_for_stock(to_stock)
        if component is None:
            raise ValidationError("to_stock", f"{to_stock!r} is not a primer stock name",
                                  "use primer_f, primer_r or primer_seq, or give the primer argument")
        records = []
        for column in columns:
            record = self._synthesized.get((plate.id, column), {})
            if record.get("harvested"):
                raise StationError("CommandRejected", f"column {column} has already been harvested",
                                   "select synthesized columns that have yet to be harvested")
            if not record.get("finished"):
                raise StationError("CommandRejected", f"column {column} has no finished synthesis",
                                   "run start_synthesis to its end before the handoff")
            records.append({"column": column, **record})
        lengths = {record["length"] for record in records}
        if len(lengths) != 1:
            raise ValidationError("columns", "the harvested columns have different lengths",
                                  "harvest one primer length per stock")
        recovery = Random(f"{self.cell.seed}:{self.device_id}:handoff:{self._count + 1}").uniform(*HANDOFF_RECOVERY)
        scale_pmol = sum(record["sites_nmol"] for record in records) * 1000.0
        plan = {"verb": VERB_HANDOFF, "plate": args["plate"], "plate_id": plate.id,
                "columns": records, "to_stock": to_stock,
                "primer": component, "volume_ul": args["volume_ul"], "settings": settings,
                "recovery": recovery, "length_nt": lengths.pop(), "scale_pmol": scale_pmol,
                "sites_nmol": sum(row["sites_nmol"] for row in records),
                "trityl_on": records[0]["trityl_on"],
                "containers": [plate.id], "duration_s": HANDOFF_DURATION_S}
        plan["outcome"] = self.simulate(plan)
        return plan

    # ------------------------------------------------------------- simulation
    def simulate(self, plan, stop_s=None):
        if self.official_ops and plan["verb"] in ("prime_reagent_lines", "flush_manifolds", "vacuum_check"):
            from labdojo.simulator import dna_qc_official_ops as _ops
            return _ops.mermade_simulate_official(self, plan, stop_s, state)
        if plan["verb"] == VERB_HANDOFF:
            return self._simulate_handoff(plan, stop_s)
        return self._simulate_synthesis(plan, stop_s)

    @staticmethod
    def _cycle(dmt, free, capped, detrit, coupling, capping):
        released = sum(dmt.values()) * detrit
        for length in sorted(dmt):
            moved = dmt[length] * detrit
            dmt[length] -= moved
            free[length] = free.get(length, 0.0) + moved
        grown = {}
        for length in sorted(free):
            if length >= chem.MAX_LENGTH:
                continue
            added = free[length] * coupling
            free[length] -= added
            grown[length + 1] = grown.get(length + 1, 0.0) + added
        for length, amount in grown.items():
            dmt[length] = dmt.get(length, 0.0) + amount
        for length in sorted(free):
            moved = free[length] * capping
            free[length] -= moved
            capped[length] = capped.get(length, 0.0) + moved
        return released

    @staticmethod
    def _final_detritylation(dmt, free, detrit):
        released = sum(dmt.values()) * detrit
        for length in sorted(dmt):
            moved = dmt[length] * detrit
            dmt[length] -= moved
            free[length] = free.get(length, 0.0) + moved
        return released

    def _simulate_synthesis(self, plan, stop_s=None):
        cell, settings = self.cell, plan["settings"]
        detrit, coupling, capping = plan["efficiencies"]
        trityl_on = plan["trityl_on"]
        cycle_s = CYCLE_TIME_S
        stop = float("inf") if stop_s is None else stop_s
        pools = {info["column"]: [dict(info["chains"].uncapped), {}, dict(info["chains"].capped)]
                 for info in plan["columns"]}
        done = {info["column"]: 0 for info in plan["columns"]}
        released = {info["column"]: 0.0 for info in plan["columns"]}
        max_cycles = max(info["cycles"] for info in plan["columns"])
        t = 0.0
        for cycle in range(1, max_cycles + 1):
            if t + cycle_s > stop + 1e-9:
                break
            for info in plan["columns"]:
                if cycle <= info["cycles"]:
                    dmt, free, capped = pools[info["column"]]
                    released[info["column"]] += self._cycle(dmt, free, capped, detrit, coupling, capping)
                    done[info["column"]] = cycle
            t += cycle_s
        final = False
        if not trityl_on and all(done[info["column"]] == info["cycles"] for info in plan["columns"]):
            if t + cycle_s <= stop + 1e-9:
                for info in plan["columns"]:
                    dmt, free, _ = pools[info["column"]]
                    released[info["column"]] += self._final_detritylation(dmt, free, detrit)
                t += cycle_s
                final = True
        cv_ml = plan["cv_ml"]
        used, waste_ml = {}, 0.0
        column_wells, rows = {}, []
        for info in plan["columns"]:
            column, cycles, length = info["column"], done[info["column"]], info["length"]
            dmt, free, capped = pools[column]
            amounts = {chem.oligo(k): dmt.get(k, 0.0) + free.get(k, 0.0) for k in range(1, chem.MAX_LENGTH + 1)}
            amounts.update({chem.oligo(k, True): capped.get(k, 0.0) for k in range(1, chem.MAX_LENGTH)})
            well = cell.containers[plan["plate_id"]].plate.wells[column]
            column_wells[(plan["plate_id"], column)] = _set_well(well, amounts)
            volumes = self._volumes(cycles, info["sites_nmol"] / 1000.0, cv_ml, final, settings)
            for position, volume in volumes.items():
                used[position] = used.get(position, 0.0) + volume
                waste_ml += volume
            finished = cycles == info["cycles"] and (trityl_on or final)
            rows.append({"column": column, "length": length, "completed_cycles": cycles, "finished": finished})
        wells = {}
        for position, volume in sorted(used.items()):
            bottle = cell.containers[self.tray[position]]
            take = volume * 1000.0
            kept = state.split(bottle.well.components, take / bottle.well.volume_ul)[0] if bottle.well.volume_ul > 0 \
                else bottle.well.components
            wells[bottle.id] = (replace(bottle.well, volume_ul=bottle.well.volume_ul - take, components=kept), None,
                                None)
        result = {"columns": rows, "reagents_used_ml": {key: round(value, 4) for key, value in used.items()},
                  "duration_s": round(t, 3)}
        return {"wells": wells, "column_wells": column_wells, "ledger": {"waste": ({}, waste_ml * 1000.0)},
                "duration_s": round(t, 6), "result": result,
                "truth": {"detritylation": detrit, "coupling": coupling, "capping": capping,
                          "trityl_nmol": {column: released[column] for column in released},
                          "columns": {row["column"]: {"length": row["length"], "completed_cycles":
                                                      row["completed_cycles"], "finished": row["finished"]}
                                      for row in rows}}}

    def _simulate_handoff(self, plan, stop_s=None):
        completed = stop_s is None or stop_s >= plan["duration_s"] - 1e-6
        duration = plan["duration_s"] if completed else (0.0 if stop_s is None else max(0.0, stop_s))
        result = {"handoff_plate": plan["plate"], "handoff_columns": [row["column"] for row in plan["columns"]],
                  "handoff_stock": plan["to_stock"], "handoff_volume_ul": plan["volume_ul"],
                  "handoff_length_nt": plan["length_nt"], "nominal_scale_pmol": round(plan["scale_pmol"], 6),
                  "nominal_concentration_uM": round(plan["scale_pmol"] / plan["volume_ul"], 6),
                  "handoff_completed": completed, "duration_s": round(duration, 3)}
        return {"duration_s": round(duration, 6), "result": result,
                "truth": {"recovery": plan["recovery"], "finished": completed}}

    # ------------------------------------------------------------- application and records
    def apply(self, outcome):
        super().apply(outcome)
        for (container_id, column), well in outcome.get("column_wells", {}).items():
            self.cell.containers[container_id].plate.wells[column] = well

    def finish(self, job_id, elapsed_s, error):
        result = super().finish(job_id, elapsed_s, error)
        plan = self._hidden[job_id]["plan"]
        if self.official_ops and plan["verb"] in ("prime_reagent_lines", "flush_manifolds", "vacuum_check"):
            from labdojo.simulator import dna_qc_official_ops as _ops
            _ops.mermade_finish_official(self, job_id, elapsed_s, error)
            return result
        if plan["verb"] == VERB_SYNTHESIS:
            truth = self._hidden[job_id]["truth"]["columns"]
            for column, record in truth.items():
                self._synthesized[(plan["plate_id"], column)] = {
                    "length": record["length"], "cycles_done": record["completed_cycles"],
                    "finished": record["finished"] and not error,
                    "trityl_on": plan["trityl_on"],
                    "sites_nmol": next(info["sites_nmol"] for info in plan["columns"]
                                       if info["column"] == column),
                    "job": job_id}
        else:
            record = self._hidden[job_id]["truth"]
            finished = not error and elapsed_s >= plan["duration_s"] - 1e-6 and record.get("finished", False)
            self._handoff = {"job": job_id, "plate": plan["plate"], "plate_id": plan["plate_id"],
                             "columns": [row["column"] for row in plan["columns"]],
                             "to_stock": plan["to_stock"], "primer": plan["primer"],
                             "volume_ul": plan["volume_ul"], "length_nt": plan["length_nt"],
                             "trityl_on": plan["trityl_on"], "sites_nmol": plan["sites_nmol"],
                             "recovery": record["recovery"], "finished": finished, "used": False}
        return result

    # ------------------------------------------------------------- handoff guards
    def check_handoff(self, plate, columns, to_stock):
        """Require a finished handoff that still matches the loaded plate and has not been used."""
        if plate not in PLATE_POSITIONS:
            raise ValidationError("plate", f"{plate!r} is not a plate position", f"use one of {PLATE_POSITIONS}")
        if self._handoff is None:
            raise StationError("CommandRejected", "no handoff job has finished on this device",
                               "start cleave_deprotect_desalt and wait for it to end")
        if (self._handoff["plate"], self._handoff["columns"], self._handoff["to_stock"]) != \
                (plate, list(columns), to_stock):
            raise StationError("CommandRejected", "the handoff job does not match these columns and stock",
                               "use the plate, columns and stock of the handoff job")
        if not self._handoff["finished"]:
            raise StationError("CommandRejected", "the handoff job did not reach its end",
                               "rerun cleave_deprotect_desalt to its end")
        if self._handoff["used"]:
            raise StationError("CommandRejected", "this handoff has already been moved to the stock",
                               "select other synthesized columns for the next handoff")
        if self.tray.get(plate) != self._handoff["plate_id"]:
            raise StationError("CommandRejected", "the column plate has changed since the handoff job",
                               "load the original column plate at the handoff position")
        return dict(self._handoff)

    def consume_handoff(self):
        if self._handoff is not None:
            for column in self._handoff["columns"]:
                self._synthesized[(self._handoff["plate_id"], column)]["harvested"] = True
            self._handoff["used"] = True


def _set_well(well, amounts):
    """A well with ``amounts`` set for the named components (other components kept, zero amounts dropped)."""
    parts = dict(well.components)
    for name, value in amounts.items():
        if name in parts:
            parts[name] = replace(parts[name], amount=max(0.0, value))
        elif value > 0:
            parts[name] = state.state(name, value)
    return replace(well, components=state.components(parts))


def _clear_chains(well):
    """A column well without its chains (the support and any other component stay)."""
    parts = {name: item for name, item in well.components.items() if not name.startswith("oligo_N")}
    return replace(well, components=state.components(parts))


def add_station(cell, device_id=None, *, faults=None, official_ops=False, leaky_plate=None):
    """Install a MerMadeStation in a SynthesisCell (the CHEM-023 family registry is not modified)."""
    device_id = device_id or MerMadeStation.DEFAULT_ID
    if device_id in cell.stations:
        raise ValueError(f"device {device_id} exists")
    station = MerMadeStation(cell, device_id, faults=faults if faults is not None else cell._faults.get(device_id),
                             official_ops=official_ops, leaky_plate=leaky_plate)
    cell.stations[device_id] = station
    return station


# ------------------------------------------------------------------------------------------- handoff

def _move(station, workcell, record, plate, columns, to_stock, volume_ul, primer, recovery, temperature_c):
    """Harvest the column wells into the stock (the material step after the blend of both clocks)."""
    if primer is not None and primer != record["primer"]:
        raise ValidationError("primer", f"{primer!r} is not the component of the handoff job {record['primer']!r}",
                              "use the primer of the handoff job, or start a new handoff for this component")
    component = record["primer"] or primer_for_stock(to_stock)
    if component not in dna.PRIMERS:
        raise ValidationError("primer", f"{component!r} is not a primer component",
                              f"use one of {', '.join(dna.PRIMERS)}")
    wells = station.container(plate).plate.wells
    chains = Chains({}, {})
    for column in columns:
        chains = chains + column_chains(wells[column])
    share = record["recovery"] if recovery is None else recovery
    tail = TAIL_NT if component == dna.PRIMER_F else 0.0
    sites = record["sites_nmol"]
    content = primer_content(chains, length_nt=record["length_nt"], trityl_on=record["trityl_on"], recovery=share,
                             sites_nmol=sites, tail_nt=tail)
    if content.amount_pmol <= 0:
        raise StationError("CommandRejected", "the harvested columns hold no chains",
                           "run a synthesis on these columns first")
    components = {component: state.state(component, content.amount_pmol, length_nt=content.length_nt,
                                         full_length_fraction=content.full_length_fraction,
                                         priming_fraction=content.priming_fraction)}
    stock = workcell.receive_stock(to_stock, volume_ul, components, temperature_c=temperature_c, align=None)
    for column in columns:
        wells[column] = _clear_chains(wells[column])
    station.consume_handoff()
    return stock


def cleave_deprotect_desalt(station, workcell, *, plate, columns, to_stock, volume_ul, align, primer=None,
                            recovery=None, temperature_c=None):
    """Move the product of finished columns into a workcell reagent stock (design sections 1.2 and 2.3).

    Order (the mutation target of the B2 acceptance): settle the workcell, call ``align(workcell.time_s)`` so the
    batch layer reaches the same moment, then create the stock through ``DnaChainWorkcell.receive_stock``; the
    column wells are emptied only after the stock exists. ``align`` is the command layer's
    ``lambda t: batch_common._advance(obj, t)``; the simulator does not import the command layer. ``recovery``
    defaults to the hidden draw of the handoff job.
    """
    record = station.check_handoff(plate, columns, to_stock)
    if workcell.time_s < station.cell.time_s - 1e-9:
        raise StationError("CommandRejected", "the workcell clock lags the batch layer at the handoff",
                           "advance the workcell to the batch layer before the handoff")
    workcell.settle()
    if align is not None:
        align(workcell.time_s)
    return _move(station, workcell, record, plate, columns, to_stock, volume_ul, primer, recovery, temperature_c)


def _register_evidence():
    PARAMETERS.update(MerMadeStation.evidence())


_register_evidence()
