"""Opt-in sample transformations for synthetic protein and DNA standards."""

from dataclasses import replace
from math import ceil, exp, expm1, fsum, isclose, isfinite

from labdojo.simulator import sample_state


NATIVE = "thermal_protein_native"
UNFOLDED = "thermal_protein_unfolded"
AGGREGATE = "thermal_protein_aggregate"
PROTEIN_STATES = (NATIVE, UNFOLDED, AGGREGATE)
for name in PROTEIN_STATES:
    sample_state.register(sample_state.ComponentType(
        name, "solute", "ng", description="Mass of the indicated synthetic protein state."
    ))

FRAGMENTED_DNA = "dsDNA_length_standard"
MAX_BP = 256
LENGTH_BINS = tuple(f"bp_{bp}" for bp in range(1, MAX_BP + 1))
sample_state.register(sample_state.ComponentType(
    FRAGMENTED_DNA, "solute", "ng",
    properties={name: float(bp == MAX_BP) for bp, name in enumerate(LENGTH_BINS, 1)},
    property_bounds=dict.fromkeys(LENGTH_BINS, (0.0, 1.0)),
    description="Synthetic length-only DNA standard. The properties are mass fractions by fragment length."
))

THERMAL_SOURCE = "Assumed synthetic standard; kinetic scheme from Lepock et al., doi:10.1021/bi00165a023."
FRAGMENT_SOURCE = "Assumed synthetic standard; random scission model from Ziff and McGrady, doi:10.1088/0305-4470/18/15/026."
PARAMETERS = {
    name: {"value": value, "unit": unit, "evidence": "assumption", "source": source, "affects": affects}
    for name, value, unit, source, affects in (
        ("thermal_standard.reference_c", 60.0, "°C", THERMAL_SOURCE, "参照温度"),
        ("thermal_standard.unfold_per_s", 0.025, "1/s", THERMAL_SOURCE, "参照温度的展开速率"),
        ("thermal_standard.refold_per_s", 0.055, "1/s", THERMAL_SOURCE, "参照温度的重折叠速率"),
        ("thermal_standard.aggregate_per_s", 0.013, "1/s", THERMAL_SOURCE, "参照温度的聚集速率"),
        ("thermal_standard.unfold_activation_over_r_k", 17600.0, "K", THERMAL_SOURCE, "展开的温度敏感性"),
        ("thermal_standard.aggregate_activation_over_r_k", 12700.0, "K", THERMAL_SOURCE, "聚集的温度敏感性"),
        ("thermal_standard.integration_step_s", 0.25, "s", THERMAL_SOURCE, "固定积分步长"),
        ("thermal_standard.scan_s", 100.0, "s", THERMAL_SOURCE, "Panta 合成标准品升温时长"),
        ("thermal_standard.cool_s", 50.0, "s", THERMAL_SOURCE, "Panta 合成标准品冷却时长"),
        ("thermal_standard.max_hold_s", 180.0, "s", THERMAL_SOURCE, "合成温度轨迹允许的最大保温时长"),
        ("thermal_standard.unfolded_ratio_delta", 0.25, "1", THERMAL_SOURCE, "展开态荧光比值变化"),
        ("thermal_standard.aggregate_ratio_delta", 0.50, "1", THERMAL_SOURCE, "聚集态荧光比值变化"),
        ("fragment_standard.rate_per_bond_s", 0.0001, "1/s", FRAGMENT_SOURCE, "每个片段连接处的仿真断裂速率"),
        ("fragment_standard.max_bp", MAX_BP, "bp", FRAGMENT_SOURCE, "合成长度直方图的上界"),
        ("fragment_standard.demo_exposure_s", 100.0, "s", FRAGMENT_SOURCE, "固定脚本的合成暴露时长"),
        ("fragment_standard.demo_short_bp", 32, "bp", FRAGMENT_SOURCE, "固定脚本的短目标长度"),
        ("fragment_standard.demo_long_bp", 128, "bp", FRAGMENT_SOURCE, "固定脚本的长目标长度"),
    )
}


def parameter(name):
    return PARAMETERS[name]["value"]


def protein_masses(well):
    return tuple(sample_state.amount(well, name) for name in PROTEIN_STATES)


def _protein_step(masses, temperature_c, elapsed_s, aggregation_scale, temperature_shift_c):
    native, unfolded, aggregate = masses
    reference_c = parameter("thermal_standard.reference_c") + temperature_shift_c
    inverse_difference = 1 / (273.15 + reference_c) - 1 / (273.15 + temperature_c)
    unfold = parameter("thermal_standard.unfold_per_s") * exp(
        parameter("thermal_standard.unfold_activation_over_r_k") * inverse_difference)
    refold = parameter("thermal_standard.refold_per_s")
    aggregate_rate = parameter("thermal_standard.aggregate_per_s") * exp(
        parameter("thermal_standard.aggregate_activation_over_r_k") * inverse_difference)

    # Apply half an aggregation step on each side of the exact two-state transition.
    half_loss = -expm1(-aggregate_rate * elapsed_s / 2 * aggregation_scale)
    lost_before = unfolded * half_loss
    available = unfolded - lost_before
    mobile = native + available
    relaxation = -expm1(-(unfold + refold) * elapsed_s)
    native_after = native + relaxation * (mobile * refold / (unfold + refold) - native)
    unfolded_after = mobile - native_after
    lost_after = unfolded_after * half_loss
    return native_after, unfolded_after - lost_after, aggregate + lost_before + lost_after


def thermal_ramp(masses, start_c, end_c, elapsed_s, *, aggregation_scale=1.0, temperature_shift_c=0.0):
    """Advance masses along one linear segment, including an isothermal hold."""
    if not isfinite(elapsed_s) or elapsed_s < 0 or not all(isfinite(t) and -100 <= t <= 150 for t in (start_c, end_c)):
        raise ValueError("Invalid synthetic thermal exposure")
    if elapsed_s == 0:
        return masses
    steps = ceil(elapsed_s / parameter("thermal_standard.integration_step_s"))
    step_s = elapsed_s / steps
    for i in range(steps):
        temperature = start_c + (end_c - start_c) * (i + 0.5) / steps
        masses = _protein_step(masses, temperature, step_s, aggregation_scale, temperature_shift_c)
    return masses


def _store_protein(well, *, masses):
    components = dict(well.components)
    components.update(zip(PROTEIN_STATES, masses, strict=True))
    return replace(well, components=sample_state.components(components))


STORE_PROTEIN = sample_state.Operation("thermal_protein", _store_protein, reads=PROTEIN_STATES, changes=PROTEIN_STATES)


def fragment_masses(well):
    """Mass by exact length, with entry zero representing 1 bp."""
    component = well.components.get(FRAGMENTED_DNA)
    if component is None:
        return (0.0,) * MAX_BP
    fractions = tuple(component.properties[name] for name in LENGTH_BINS)
    if not isclose(fsum(fractions), 1.0, rel_tol=1e-12):
        raise ValueError("DNA fragment mass fractions must sum to one")
    return tuple(component.amount * fraction for fraction in fractions)


def _fragment_dna(well, *, elapsed_s, rate_per_bond_s):
    if not all(isfinite(value) and value >= 0 for value in (elapsed_s, rate_per_bond_s)):
        raise ValueError("Invalid synthetic DNA exposure")
    if FRAGMENTED_DNA not in well.components or not elapsed_s or not rate_per_bond_s:
        return well

    # Independent cuts give two possible end fragments and n-m-1 interior fragments of length m<n.
    dose = elapsed_s * rate_per_bond_s
    cut = -expm1(-dose)
    intact = [1.0] + [exp(-dose * length) for length in range(1, MAX_BP)]
    daughters = [0.0] * MAX_BP
    for n, parent in enumerate(fragment_masses(well), 1):
        if not parent:
            continue
        daughters[n - 1] += parent * intact[n - 1]
        for m in range(1, n):
            placements = cut * (2 + (n - m - 1) * cut)
            daughters[m - 1] += parent * (m / n) * intact[m - 1] * placements
    total = fsum(daughters)
    props = {name: value / total for name, value in zip(LENGTH_BINS, daughters, strict=True)}
    return sample_state.with_amount(well, FRAGMENTED_DNA, well.amount(FRAGMENTED_DNA), **props)


FRAGMENT_DNA = sample_state.Operation("fragment_dna_standard", _fragment_dna,
                                    reads=(FRAGMENTED_DNA,), changes=(FRAGMENTED_DNA,))


def intact_dna_ng(well, target_bp):
    """Mass-equivalent template with a uniformly positioned target intact, for the length standard."""
    if type(target_bp) is not int or target_bp < 1:
        raise ValueError("The target length must be a positive integer")
    return fsum(mass * (1 - (target_bp - 1) / length)
                for length, mass in enumerate(fragment_masses(well), 1) if length >= target_bp)
