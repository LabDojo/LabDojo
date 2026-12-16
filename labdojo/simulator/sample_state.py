"""Shared sample state: a component registry and per-well component amounts.

Every well is ``absorbance_reader.Well``. Besides its liquid fields (``volume_ul``, ``inhomogeneity``,
``droplet_ul``) and the historical dye slot ``dye_nmol``, a well carries an immutable ``components``
mapping of component name to ``ComponentState`` (amount, properties, suspended fraction). Dye stays in
``dye_nmol`` so existing code, outputs and pickles do not change; ``well.amount("dye")`` reads it
through the same API as any other component.

Component types
    A ``ComponentType`` declares a name, a kind, a quantity unit, named properties with defaults,
    optional optical tables and optional time rules. Two kinds exist:

    solute       moves with the liquid. A transfer draws it like dye: the drawn volume fraction times
                 the stratification term of liquid_model (spec 5.3), so all solutes of a well share
                 the well's ``inhomogeneity``. Under the opt-in continuous profile (liquid_model
                 ``continuous_profile``) every solute follows the well's layered profile ``strata``.
    particulate  a population that settles. A transfer draws the drawn volume fraction times the
                 component's ``suspended`` fraction (1 fully suspended, falling towards 0 as the well
                 settles with ``settle``; mixing and ``resuspend`` raise it again).

    Properties of two portions that meet in a well or tip mix as an amount-weighted mean. A portion
    with zero amount, or identical properties, keeps the other side's values exactly.

Built-in types include ``dye`` (solute, nmol, with task-specific plate optics), ``dsDNA`` (solute, ng),
``cell_population`` (particulate, cell count) and ``culture_medium`` (solute, growth budget).
Other modules and tests register more with ``register``.

How to add an instrument
    1. Operations change named components. Wrap the state change in an ``Operation`` that declares
       the components it ``reads`` and ``changes`` (``"liquid"`` stands for volume, droplets and
       inhomogeneity, ``"dye"`` for ``dye_nmol``). ``Operation.apply`` rejects an effect that changes
       anything undeclared. Liquid moves go through ``liquid_model.transfer`` (every component moves)
       or the helpers ``split`` / ``remove_fraction`` here; time effects use the component type's
       rules through ``time_rule``.
    2. Observations read named components. An ``Observation`` declares ``reads`` and receives a
       ``SampleView`` that refuses every other component, so a device cannot peek at state it does
       not model. Optical readers sum per-component terms from ``extinction_per_cm`` and
       ``brightness_rfu`` (``absorbance_reader``).
    3. Errors, faults, noise streams, job timing and device state stay on the device
       (``plate_devices.PlateDevice``); the sample state holds only what is in the well.

Amounts are totals per well (or per tip film). Reservoir components hold concentrations (amount per
µL) in the same ``ComponentState`` shape.

Physical state of the liquid (fidelity plan 3.1, all optional; an unset value keeps every existing object,
output, hash, repr and pickle byte-identical)
    absorption spectrum  ``ComponentType.spectrum`` names a registered ``Spectrum`` (``register_spectrum``).
                         Readers then take the component's extinction from the spectrum (linear
                         interpolation between tabulated wavelengths) instead of ``extinction_per_cm``. The
                         dye keeps the plate table ``extinction_per_mM_cm`` unless the plate names a
                         ``dye_spectrum`` (absorbance_reader.Plate).
    temperature_c        well liquid temperature (``Well.temperature_c``; None = not tracked). Portions
                         that meet mix by heat capacity (``mix_temperature``); an untracked portion carries
                         no heat information and leaves the tracked side unchanged. A drained well forgets it.
    bubble_ul, bubble_position
                         gas trapped in a well, at the ``"bottom"`` or the ``"surface"``. Gas is not liquid:
                         transfers, splits and evaporation leave it in its well; draining a well clears it.
    meniscus_mm          meniscus height of a well (centre to wall, positive for a concave surface). A well
                         value overrides the plate-format table ``MENISCUS_MM``; unset means flat.
    air gap              ``liquid_model.Tip.air_gap_ul``: air held in the tip below the liquid; it stays with
                         a reused tip and is dropped with it.
Time-dependent processes act on these through the opt-in integrated clock (sample_clock.py).
"""

from dataclasses import InitVar, dataclass, replace
from math import exp, expm1, isclose, isfinite, lgamma, log, log1p
from random import Random


KINDS = ("solute", "particulate")
DYE = "dye"
LIQUID = "liquid"  # pseudo-component in Operation declarations: volume_ul, droplet_ul, inhomogeneity, strata,
                   # temperature_c, bubble_ul, bubble_position, meniscus_mm
CELLS = "cell_population"
MEDIUM = "culture_medium"
CALIBRATION_BEADS = "inert_ps_calibration_beads"

COMPONENT_PARAMETERS = {
    "dsDNA.integrity": {
        "value": 1.0, "unit": "1", "evidence": "assumption",
        "source": "default fraction of intact, amplifiable template for purified dsDNA; tasks set their own value",
    },
    f"{CALIBRATION_BEADS}.settling_tau_s": {
        "value": 120.0, "unit": "s", "evidence": "assumption",
        "source": "Synthetic resting time constant for the inert BioShake development scenario. The time "
                  "constant is not measured for this bead, plate or instrument (docs/evidence/inert_particle_readout_evidence.md).",
        "affects": "清水中惰性标珠静置时的悬浮份额及分样可取量",
    },
    f"{CALIBRATION_BEADS}.extinction_450": {
        "value": 0.032, "unit": "OD·µL/(bead·cm)", "evidence": "assumption",
        "source": "Synthetic linear attenuation of a fresh bead aliquot at 450 nm; no matched CLARIOstar calibration",
        "affects": "读板仪对分样孔里的惰性标珠总量给出的 450 nm 吸光度",
    },
}
for name, value, unit, source in (
    ("initial_viability", 1.0, "1", "Default viable fraction of a newly seeded synthetic population"),
    ("rate_per_s", (8e-6, 12e-6), "1/s", "Uniform hidden growth-rate draw per synthetic batch"),
    ("lag_s", (6000.0, 18000.0), "s", "Uniform hidden initial growth-lag draw per synthetic batch"),
    ("capacity", 80_000.0, "cells/well", "Synthetic carrying capacity of one modeled well"),
    ("crowding_onset", 0.75, "1", "Fraction of carrying capacity above which crowding reduces viability"),
    ("crowding_loss_per_s", 2e-6, "1/s", "Maximum crowding-driven viable fraction loss rate"),
    ("low_medium", 10_000.0, "cell equivalents/well", "Growth budget below which depletion reduces viability"),
    ("depletion_loss_per_s", 4e-6, "1/s", "Maximum depletion-driven viable fraction loss rate"),
    ("adhesion_tau_s", 12_000.0, "s", "E-folding time for suspended cells to settle and adhere"),
):
    COMPONENT_PARAMETERS[f"{CELLS}.{name}"] = {
        "range" if isinstance(value, tuple) else "value": value,
        "unit": unit, "evidence": "assumption", "source": source,
    }
# Optional property (RNA plan R1): only populations seeded with it carry it, so existing states are unchanged.
COMPONENT_PARAMETERS[f"{CELLS}.reporter_expression"] = {
    "value": 0.0, "unit": "copies/viable cell", "evidence": "assumption",
    "source": ("rna_rtqpcr_plan.md section 2: population-average copies of the synthetic reporter transcript per "
               "viable cell; 0 (no reporter) when a population is seeded without it. Tasks draw their own value"),
    "affects": "裂解时每个活细胞释放的报告转录本拷贝数，决定 RT-qPCR 靶标的起始量",
}


# New physical state variables (fidelity plan 3.1). Defaults are "not tracked" so existing tasks are unchanged.
STATE_PARAMETERS = {
    "state.temperature_c.default": {
        "value": None, "unit": "°C", "evidence": "assumption",
        "source": "selection rule of this project: wells and reservoirs carry no temperature unless a task sets one",
    },
    "state.bubble_ul.default": {
        "value": 0.0, "unit": "µL", "evidence": "assumption",
        "source": "selection rule of this project: wells start without trapped gas; no mechanism creates bubbles before M2",
    },
    "state.air_gap_ul.default": {
        "value": 0.0, "unit": "µL", "evidence": "assumption",
        "source": "selection rule of this project: tips start without an air gap; no knob sets one before M2",
    },
    "state.meniscus_mm.default": {
        "value": 0.0, "unit": "mm", "evidence": "assumption",
        "source": "flat liquid surface when neither the well nor the plate format sets a meniscus; no measured meniscus profiles yet",
    },
    "state.meniscus_mm.by_format": {
        "value": {"microplate_96": 0.0}, "unit": "mm", "evidence": "assumption",
        "source": ("plate-format meniscus table read by the absorbance reader (stage M3). The standard 96-well plate "
                   "of this project is untreated polystyrene, which is hydrophobic and forms no meniscus with water "
                   "(BMG how-to note on path length and meniscus); treated plates form one whose height is not "
                   "published, so a task that uses one sets it per well (od_pathlength)"),
    },
    "thermal.volumetric_heat_capacity_water_j_ml_k": {
        "value": 4.17, "unit": "J/(mL K)", "evidence": "measured",
        "source": "standard property table for liquid water at 25 °C: cp 4.18 J/(g K) times density 0.997 g/mL; "
                  "M1 treats every well liquid as water, so mixing by heat capacity reduces to volume weights",
    },
}
VOLUMETRIC_HEAT_CAPACITY_J_ML_K = STATE_PARAMETERS["thermal.volumetric_heat_capacity_water_j_ml_k"]["value"]
MENISCUS_MM = dict(STATE_PARAMETERS["state.meniscus_mm.by_format"]["value"])  # plate format -> meniscus height, mm
BUBBLE_POSITIONS = ("bottom", "surface")
TEMPERATURE_RANGE_C = (-40.0, 150.0)


def _culture_parameter(name, field="value"):
    return COMPONENT_PARAMETERS[f"{CELLS}.{name}"][field]


def _nominal_culture_parameter(name):
    limits = _culture_parameter(name, "range")
    return sum(limits) / len(limits)


class FrozenMap(dict):
    """A hashable dict that cannot be changed in place (JSON-serialisable, picklable)."""

    __slots__ = ()

    def _immutable(self, *args, **kwargs):
        raise TypeError(f"{type(self).__name__} is immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable

    def __hash__(self):
        return hash(frozenset(self.items()))

    def __reduce__(self):
        return (type(self), (dict(self),))

    def __repr__(self):
        return f"{type(self).__name__}({dict.__repr__(self)})"


EMPTY = FrozenMap()


def _number(value, name, *, low=0.0, high=float("inf")):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be a finite number between {low} and {high}")
    return value


@dataclass(frozen=True)
class Spectrum:
    """A tabulated absorption spectrum: wavelength in nm (as text) -> OD per cm per (unit / µL).

    ``at`` interpolates linearly between tabulated wavelengths and returns 0 outside the tabulated range
    (the absorber is taken as transparent there). Every spectrum carries its evidence level and source;
    ``register_spectrum`` adds it to the parameter registry (SPECTRUM_PARAMETERS)."""

    name: str
    unit: str
    points: FrozenMap
    evidence: str
    source: str

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("A spectrum needs a name")
        if self.evidence not in ("spec", "measured", "fitted", "assumption") or not self.source:
            raise ValueError(f"Spectrum {self.name} needs an evidence level and a source")
        points = {}
        for key, value in dict(self.points).items():
            if not str(key).isdigit() or int(key) <= 0:
                raise ValueError(f"Spectrum {self.name}: wavelengths are positive integers in nm")
            points[str(int(key))] = _number(value, f"{self.name}[{key}]")
        if not points:
            raise ValueError(f"Spectrum {self.name} needs at least one point")
        object.__setattr__(self, "points", FrozenMap(sorted(points.items(), key=lambda item: int(item[0]))))

    @property
    def wavelengths(self):
        return tuple(int(key) for key in self.points)

    def covers(self, wavelength_nm):
        grid = self.wavelengths
        return grid[0] <= wavelength_nm <= grid[-1]

    def at(self, wavelength_nm):
        key = str(wavelength_nm)
        if key in self.points:
            return self.points[key]
        grid = self.wavelengths
        if not grid[0] < wavelength_nm < grid[-1]:
            return 0.0
        for low, high in zip(grid, grid[1:]):
            if low < wavelength_nm < high:
                a, b = self.points[str(low)], self.points[str(high)]
                return a + (b - a) * (wavelength_nm - low) / (high - low)
        return 0.0


SPECTRA = {}
SPECTRUM_PARAMETERS = {}


def register_spectrum(spectrum, *, replace=False):
    if not isinstance(spectrum, Spectrum):
        raise TypeError("register_spectrum expects a Spectrum")
    if spectrum.name in SPECTRA and not replace and SPECTRA[spectrum.name] != spectrum:
        raise ValueError(f"Spectrum {spectrum.name!r} is already registered")
    SPECTRA[spectrum.name] = spectrum
    SPECTRUM_PARAMETERS[f"spectrum.{spectrum.name}"] = {
        "value": dict(spectrum.points), "unit": f"OD/cm per ({spectrum.unit}/µL)",
        "evidence": spectrum.evidence, "source": spectrum.source,
    }
    return spectrum


def spectrum(name):
    try:
        return SPECTRA[name]
    except KeyError:
        raise KeyError(f"Unknown spectrum {name!r}; register it with register_spectrum first") from None


@dataclass(frozen=True)
class ComponentType:
    """Declaration of one component.

    properties         name -> default value (finite numbers)
    extinction_per_cm  wavelength in nm (as text) -> OD per cm per (unit / µL)
    brightness_rfu     "excitation/emission" -> RFU at gain 1 when all excitation is absorbed by it
    settling_tau_s     particulate only: e-folding time of the suspended fraction in a resting well
    rules              rule name -> callable(state, ctype, **conditions) -> ComponentState. A rule named
                       "reaction" is applied by the integrated clock (sample_clock) on its reaction grid with
                       elapsed_s and temperature_c. The opt-in "exposure" hook also sees local
                       shaking, foam, and culture conditions.
    derived_properties read-only properties computed from the current component amount and state
    property_bounds    optional inclusive bounds of stored numeric properties
    spectrum           name of a registered Spectrum; replaces extinction_per_cm (a type declares one or the other)
    optional_properties  name -> default of properties a state carries only when it was given one. Defaults
                       are not filled in, so states without them (and their outputs) stay exactly as before;
                       ``property_of`` falls back to the default. Bounds may cover them.
    """

    name: str
    kind: str
    unit: str
    properties: FrozenMap = EMPTY
    extinction_per_cm: FrozenMap = EMPTY
    brightness_rfu: FrozenMap = EMPTY
    settling_tau_s: float | None = None
    rules: FrozenMap = EMPTY
    description: str = ""
    derived_properties: FrozenMap = EMPTY
    property_bounds: FrozenMap = EMPTY
    spectrum: str = ""
    optional_properties: FrozenMap = EMPTY

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name or self.name == LIQUID:
            raise ValueError("A component needs a name other than 'liquid'")
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        for attribute in ("properties", "extinction_per_cm", "brightness_rfu", "rules",
                          "derived_properties", "property_bounds", "optional_properties"):
            object.__setattr__(self, attribute, FrozenMap(getattr(self, attribute)))
        for table in ("properties", "extinction_per_cm", "brightness_rfu", "optional_properties"):
            for key, value in getattr(self, table).items():
                _number(value, f"{self.name}.{table}[{key}]",
                        low=-float("inf") if table in ("properties", "optional_properties") else 0.0)
        if any(not callable(rule) for rule in self.rules.values()):
            raise ValueError("Component rules must be callable")
        if self.optional_properties.keys() & (self.properties.keys() | self.derived_properties.keys()):
            raise ValueError("Optional properties must be distinct from stored and derived properties")
        if self.properties.keys() & self.derived_properties.keys() or not all(
                callable(function) for function in self.derived_properties.values()):
            raise ValueError("Derived properties must be callable and distinct from stored properties")
        if self.property_bounds.keys() - self.properties.keys() - self.optional_properties.keys():
            raise ValueError("Only stored properties can have bounds")
        self.check_properties(self.properties)
        if self.settling_tau_s is not None:
            if self.kind != "particulate":
                raise ValueError("Only particulate components settle")
            _number(self.settling_tau_s, "settling_tau_s", low=1e-12)
        if self.spectrum:
            if self.spectrum not in SPECTRA:
                raise ValueError(f"{self.name}: unknown spectrum {self.spectrum!r}; register it with register_spectrum first")
            if self.extinction_per_cm:
                raise ValueError(f"{self.name} declares both a spectrum and an extinction_per_cm table")

    def check_properties(self, properties):
        for key, (low, high) in self.property_bounds.items():
            if key in properties or key not in self.optional_properties:
                _number(properties[key], f"{self.name}.{key}", low=low, high=high)

    def allowed_properties(self):
        return self.properties.keys() | self.optional_properties.keys()


class Registry:
    def __init__(self):
        self._types = {}

    def register(self, ctype, *, replace=False):
        if not isinstance(ctype, ComponentType):
            raise TypeError("register expects a ComponentType")
        if ctype.name in self._types and not replace and self._types[ctype.name] != ctype:
            raise ValueError(f"Component {ctype.name!r} is already registered")
        self._types[ctype.name] = ctype
        return ctype

    def __getitem__(self, name):
        try:
            return self._types[name]
        except KeyError:
            raise KeyError(f"Unknown component {name!r}; register its ComponentType first") from None

    def __contains__(self, name):
        return name in self._types

    def names(self):
        return tuple(self._types)


REGISTRY = Registry()
register = REGISTRY.register


def component_type(name):
    return REGISTRY[name]


def extinction_at(ctype, wavelength_nm):
    """OD per cm per (unit / µL) of a component type at one wavelength: its spectrum when it names one,
    else its extinction_per_cm table (0 where the table has no entry)."""
    if ctype.spectrum:
        return spectrum(ctype.spectrum).at(wavelength_nm)
    return ctype.extinction_per_cm.get(str(wavelength_nm), 0.0)


register(ComponentType(DYE, "solute", "nmol", description=(
    "Absorbing dye of the dilution tasks. Stored in Well.dye_nmol; its optical tables are the plate's.")))
register(ComponentType("dsDNA", "solute", "ng", properties={"integrity": COMPONENT_PARAMETERS["dsDNA.integrity"]["value"]},
                       description="Purified, generic double-stranded DNA (nucleic_acid_devices, task_plugins/qpcr)."))
register(ComponentType(
    CALIBRATION_BEADS, "particulate", "count",
    settling_tau_s=COMPONENT_PARAMETERS[f"{CALIBRATION_BEADS}.settling_tau_s"]["value"],
    extinction_per_cm={"450": COMPONENT_PARAMETERS[f"{CALIBRATION_BEADS}.extinction_450"]["value"]},
    description="Synthetic inert polystyrene calibration beads without growth or biochemical activity.",
))

UV_SPECTRAL_SOURCE = (
    "Thermo Scientific NanoDrop One User Guide 269-309102, nucleic acid calculations and purity ratios. "
    "The three-point synthetic coefficients can be calibrated from separately measured reference mixtures."
)
UV_PROTEIN_SOURCE = (
    "Thermo Scientific NanoDrop One User Guide, Protein A280, 1 Abs = 1 mg/mL option at 10 mm. "
    "Off-peak coefficients retain the synthetic spectral shape."
)
LEGACY_UV_PROTEIN_SPECTRUM = {230: 0.004, 260: 0.008, 280: 0.048}
for _name, _points in {
    "uv_dsDNA": {230: 0.010, 260: 0.020, 280: 0.020 / 1.8},
    "uv_protein_like": {230: 0.001 / 12, 260: 0.001 / 6, 280: 0.001},
    "uv_organic_like": {230: 0.048, 260: 0.006, 280: 0.002},
}.items():
    source = UV_PROTEIN_SOURCE if _name == "uv_protein_like" else UV_SPECTRAL_SOURCE
    register_spectrum(Spectrum(_name, "ng", _points, "assumption", source))
    if _name != "uv_dsDNA":
        register(ComponentType(_name, "solute", "ng", spectrum=_name, description="Synthetic UV absorber."))


# ---------------------------------------------------------------------------
# Per-well state
# ---------------------------------------------------------------------------

_PROFILE_SUM_TOL = 1e-9
_UNSET = object()


def _normalize_profile(profile, *, suspended=None):
    """Validate and normalize optional bottom-to-surface equal-volume layer shares."""
    if profile is None or profile == ():
        return ()
    if isinstance(profile, (str, bytes)) or not isinstance(profile, (tuple, list)):
        raise TypeError("profile must be a tuple or list of nonnegative layer shares")
    if not profile:
        return ()
    shares = []
    for value in profile:
        checked = float(_number(value, "profile layer share", high=1.0))
        shares.append(0.0 if checked == 0.0 else checked)
    shares = tuple(shares)
    total = sum(shares)
    if total > 1.0 + _PROFILE_SUM_TOL:
        raise ValueError(f"profile layer shares sum to {total}, which exceeds 1.0")
    if suspended is not None and not isclose(total, suspended, rel_tol=_PROFILE_SUM_TOL, abs_tol=_PROFILE_SUM_TOL):
        raise ValueError(f"profile layer shares sum to {total}, which must match suspended fraction {suspended}")
    return shares


def _canonical_profile(shares):
    """Clamp tiny floating-point overshoot above 1.0 and return (suspended, profile_tuple)."""
    clamped = tuple(0.0 if value <= 0.0 else float(value) for value in shares)
    total = sum(clamped)
    if total > 1.0:
        if total > 1.0 + _PROFILE_SUM_TOL:
            raise ValueError(f"profile layer shares sum to {total}, which exceeds 1.0")
        clamped = tuple(value / total for value in clamped)
        total = 1.0
    return min(1.0, max(0.0, total)), clamped


@dataclass(frozen=True, eq=False, repr=False)
class ComponentState:
    amount: float
    properties: FrozenMap = EMPTY
    suspended: float = 1.0  # particulate: fraction in suspension; always 1 for solutes
    # Optional bottom-to-surface equal-volume layer shares summing to suspended (particulates only).
    # Declared as InitVar so default () stays out of fields, asdict, hash, repr, and legacy pickles,
    # while dataclasses.replace and copy.replace preserve non-empty profiles automatically.
    profile: InitVar[tuple[float, ...]] = ()

    def __post_init__(self, profile_arg=()):
        _number(self.amount, "component amount")
        _number(self.suspended, "suspended fraction", high=1.0)
        object.__setattr__(self, "properties", FrozenMap(self.properties))
        for key, value in self.properties.items():
            _number(value, f"property {key}", low=-float("inf"))
        normalized = _normalize_profile(profile_arg, suspended=self.suspended)
        if normalized:
            object.__setattr__(self, "profile", normalized)

    def __repr__(self):
        text = (
            f"{type(self).__qualname__}(amount={self.amount!r}, "
            f"properties={self.properties!r}, suspended={self.suspended!r}"
        )
        if self.profile:
            text += f", profile={self.profile!r}"
        return text + ")"

    def __eq__(self, other):
        if type(other) is not type(self):
            return NotImplemented
        return (
            self.amount == other.amount
            and self.properties == other.properties
            and self.suspended == other.suspended
            and self.profile == other.profile
        )

    def __hash__(self):
        if self.profile:
            return hash((self.amount, self.properties, self.suspended, self.profile))
        return hash((self.amount, self.properties, self.suspended))

    def __getstate__(self):
        state = dict(self.__dict__)
        if not state.get("profile"):
            state.pop("profile", None)
        return state


def uniform_profile(layers, suspended=1.0):
    """Equal-volume layer shares summing to ``suspended`` across ``layers`` vertical layers."""
    if isinstance(layers, bool) or not isinstance(layers, int) or layers < 1:
        raise ValueError("layers must be a positive integer")
    _number(suspended, "suspended fraction", high=1.0)
    if suspended == 0.0:
        return (0.0,) * layers
    share = float(suspended) / layers
    return (share,) * layers


def sediment_fraction(item):
    """Fraction of a particulate sitting in the bottom sediment pool: 1 - suspended."""
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    return max(0.0, 1.0 - item.suspended)


def sediment_amount(item):
    """Particle count or mass sitting in the bottom sediment pool: amount * (1 - suspended)."""
    return item.amount * sediment_fraction(item)


def suspended_amount(item):
    """Particle count or mass currently suspended in the liquid column: amount * suspended."""
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    return item.amount * item.suspended


def layer_amounts(item):
    """Per-layer suspended particle count or mass (bottom to surface); () in scalar mode."""
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    if not item.profile:
        return ()
    return tuple(item.amount * share for share in item.profile)


def state(name, amount, *, suspended=_UNSET, profile=(), **properties):
    """A ComponentState of a registered component with its declared property defaults filled in."""
    ctype = component_type(name)
    unknown = set(properties) - ctype.allowed_properties()
    if unknown:
        raise ValueError(f"{name} has no properties {sorted(unknown)}")
    normalized_profile = _normalize_profile(profile)
    if suspended is _UNSET:
        suspended = min(1.0, sum(normalized_profile)) if normalized_profile else 1.0
    else:
        _number(suspended, "suspended fraction", high=1.0)
    if ctype.kind == "solute":
        if suspended != 1.0:
            raise ValueError(f"{name} is a solute; it is always fully suspended")
        if normalized_profile:
            raise ValueError(f"{name} is a solute; it cannot carry a vertical particulate profile")
    properties = ctype.properties | properties
    ctype.check_properties(properties)
    return ComponentState(amount, properties, suspended, profile=normalized_profile)


def _coerce(name, value):
    if name == DYE:
        raise ValueError("Dye lives in Well.dye_nmol, not in components")
    ctype = component_type(name)
    if isinstance(value, ComponentState):
        item = value
    elif isinstance(value, dict):
        unknown = set(value) - {"amount", "properties", "suspended", "profile"}
        if unknown:
            raise ValueError(f"Unknown component fields for {name}: {sorted(unknown)}")
        if "profile" in value:
            item = state(
                name,
                value["amount"],
                suspended=value["suspended"] if "suspended" in value else _UNSET,
                profile=value["profile"],
                **dict(value.get("properties", {})),
            )
        else:
            item = state(name, value["amount"], suspended=value.get("suspended", 1.0), **dict(value.get("properties", {})))
    else:
        item = state(name, value)
    unknown = set(item.properties) - ctype.allowed_properties()
    if unknown:
        raise ValueError(f"{name} has no properties {sorted(unknown)}")
    if ctype.kind == "solute":
        if item.suspended != 1.0:
            raise ValueError(f"{name} is a solute; it is always fully suspended")
        if item.profile:
            raise ValueError(f"{name} is a solute; it cannot carry a vertical particulate profile")
    if not set(ctype.properties) <= set(item.properties):
        item = replace(item, properties=FrozenMap(ctype.properties | item.properties))
    ctype.check_properties(item.properties)
    return item


def components(mapping=None):
    """Normalise name -> ComponentState | amount | {"amount", "properties", "suspended", "profile"} into a FrozenMap.

    Entries with zero amount are dropped; the result is sorted by name so equal contents compare and
    serialise identically."""
    if not mapping:
        return EMPTY
    items = {}
    for name in sorted(mapping):
        item = _coerce(name, mapping[name])
        if item.amount > 0:
            items[name] = item
    return FrozenMap(items) if items else EMPTY


def merge(a, b):
    """Combine two portions of the same component: amounts add, properties and layers mix by amount.

    Layer-count policy for vertical ``profile``:
    - Both scalar (``()``): unchanged legacy scalar merge.
    - Equal non-empty layer counts ``n``: exact amount-weighted layer and bottom-sediment conservation.
    - One profiled (``n`` layers) and one scalar (``()``): the scalar side represents a uniform column
      and is expanded onto ``n`` equal-volume layers so total, suspended, and sediment amounts conserve.
    - Two non-empty profiles with different layer counts (``n != m``): raises ``ValueError`` rather than
      silently resampling or discarding explicit stratification.
    """
    if a is None or a.amount == 0:
        return b
    if b is None or b.amount == 0:
        return a
    total = a.amount + b.amount
    if a.properties == b.properties:
        properties = a.properties
    else:
        keys = set(a.properties) | set(b.properties)
        properties = FrozenMap({key: (a.amount * a.properties.get(key, b.properties.get(key))
                                      + b.amount * b.properties.get(key, a.properties.get(key))) / total
                                for key in sorted(keys)})
    if not a.profile and not b.profile:
        suspended = a.suspended if a.suspended == b.suspended else min(1.0, (a.amount * a.suspended + b.amount * b.suspended) / total)
        return ComponentState(total, properties, suspended)
    if a.profile and b.profile and len(a.profile) != len(b.profile):
        raise ValueError(f"Cannot merge vertical profiles with different layer counts: {len(a.profile)} vs {len(b.profile)}")
    if a.profile and b.profile and a.profile == b.profile and a.suspended == b.suspended:
        return ComponentState(total, properties, a.suspended, profile=a.profile)
    layers = len(a.profile) or len(b.profile)
    pa = a.profile if a.profile else uniform_profile(layers, a.suspended)
    pb = b.profile if b.profile else uniform_profile(layers, b.suspended)
    combined_shares = tuple((a.amount * sa + b.amount * sb) / total for sa, sb in zip(pa, pb))
    suspended, profile = _canonical_profile(combined_shares)
    return ComponentState(total, properties, suspended, profile=profile)


def combine(*mappings):
    """Merge several component mappings into one."""
    out = {}
    for mapping in mappings:
        for name, item in mapping.items():
            out[name] = merge(out.get(name), item)
    return components(out)


def split_profile(item, layer_fractions, *, sediment_fraction=0.0):
    """Exact conservation split of a particulate ComponentState across equal-volume layers and sediment.

    ``layer_fractions`` gives the fraction drawn from each layer (bottom to surface, each in [0, 1]).
    When ``item.profile`` is non-empty, ``len(layer_fractions)`` must equal ``len(item.profile)``.
    When ``item.profile`` is empty (scalar), the suspended fraction is expanded uniformly across
    ``len(layer_fractions)`` layers. Returns ``(kept, taken)`` where the drawn portion leaves
    homogenized in suspension (``suspended=1.0, profile=()``).
    """
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    if isinstance(layer_fractions, (str, bytes)) or not isinstance(layer_fractions, (tuple, list)) or not layer_fractions:
        raise ValueError("layer_fractions must be a non-empty tuple or list of fractions in [0, 1]")
    fractions = tuple(float(_number(value, "layer draw fraction", high=1.0)) for value in layer_fractions)
    _number(sediment_fraction, "sediment_fraction", high=1.0)
    if item.profile and len(fractions) != len(item.profile):
        raise ValueError(
            f"layer_fractions length ({len(fractions)}) must match profile length ({len(item.profile)})"
        )
    shares = item.profile if item.profile else uniform_profile(len(fractions), item.suspended)
    if item.amount == 0.0:
        kept = ComponentState(0.0, item.properties, 0.0, profile=(0.0,) * len(shares))
        taken = ComponentState(0.0, item.properties, 1.0)
        return kept, taken
    taken_layers = tuple(item.amount * share * frac for share, frac in zip(shares, fractions))
    kept_layers = tuple(item.amount * share * (1.0 - frac) for share, frac in zip(shares, fractions))
    sed_total = item.amount * max(0.0, 1.0 - item.suspended)
    taken_sed = sed_total * sediment_fraction
    kept_sed = sed_total * (1.0 - sediment_fraction)
    taken_total = sum(taken_layers) + taken_sed
    kept_total = sum(kept_layers) + kept_sed
    if kept_total == 0.0:
        kept = ComponentState(0.0, item.properties, 0.0, profile=(0.0,) * len(shares))
        taken = ComponentState(item.amount, item.properties, 1.0)
        return kept, taken
    if taken_total == 0.0:
        kept = ComponentState(item.amount, item.properties, item.suspended, profile=shares)
        taken = ComponentState(0.0, item.properties, 1.0)
        return kept, taken
    combined_total = taken_total + kept_total
    taken_amount = min(item.amount, item.amount * (taken_total / combined_total))
    kept_amount = max(0.0, item.amount - taken_amount)
    if kept_amount == 0.0:
        kept = ComponentState(0.0, item.properties, 0.0, profile=(0.0,) * len(shares))
        taken = ComponentState(item.amount, item.properties, 1.0)
        return kept, taken
    kept_suspended, kept_profile = _canonical_profile(tuple(mass / kept_total for mass in kept_layers))
    kept = ComponentState(kept_amount, item.properties, kept_suspended, profile=kept_profile)
    taken = ComponentState(taken_amount, item.properties, 1.0)
    return kept, taken


def split(mapping, fraction):
    """(kept, taken) when a bulk liquid fraction leaves at the mean composition.

    Solutes leave with the fraction. Particulates follow their draw rule or their suspended share
    (preserving vertical ``profile`` layers when present)."""
    _number(fraction, "fraction", high=1.0)
    kept, taken = {}, {}
    for name, item in mapping.items():
        ctype = component_type(name)
        draw = ctype.rules.get("draw")
        if draw:
            amount, kept[name], part = draw(item, ctype, fraction=fraction)
            taken[name] = ComponentState(amount, part.properties)
            continue
        if ctype.kind == "particulate" and item.profile:
            if fraction == 0.0:
                kept[name] = item
                taken[name] = ComponentState(0.0, item.properties, 1.0)
            else:
                kept[name], taken[name] = split_profile(item, (fraction,) * len(item.profile), sediment_fraction=0.0)
            continue
        share = fraction if ctype.kind == "solute" else fraction * item.suspended
        amount = min(item.amount, item.amount * share)
        remaining = item.amount - amount
        suspended = item.suspended
        if ctype.kind == "particulate":
            suspended = min(1.0, max(0.0, (item.amount * item.suspended - amount) / remaining)) if remaining > 0 else 1.0
        kept[name] = ComponentState(remaining, item.properties, suspended)
        taken[name] = ComponentState(amount, item.properties, 1.0)
    return components(kept), components(taken)


def subtract(mapping, taken):
    """Amounts of ``mapping`` minus ``taken`` (clamped at zero); properties and suspension unchanged."""
    out = dict(mapping)
    for name, item in taken.items():
        if name in out:
            out[name] = replace(out[name], amount=max(0.0, out[name].amount - item.amount))
    return components(out)


def remove_fraction(well, fraction):
    """(well, removed) after a bulk fraction of the liquid's components leaves (volume and dye untouched)."""
    if not getattr(well, "components", EMPTY):
        return well, EMPTY
    kept, taken = split(well.components, fraction)
    return replace(well, components=kept), taken


def amounts(well):
    """name -> amount of every component in a well, dye included when present."""
    out = {DYE: well.dye_nmol} if well.dye_nmol else {}
    out.update({name: item.amount for name, item in getattr(well, "components", EMPTY).items()})
    return out


def amount(well, name):
    if name == DYE:
        return well.dye_nmol
    item = getattr(well, "components", EMPTY).get(name)
    return item.amount if item else 0.0


def concentration(well, name):
    """Mean concentration over all liquid in the well (unit / µL); 0 for an empty well."""
    return amount(well, name) / well.volume_ul if well.volume_ul > 0 else 0.0


def property_of(well, name, prop):
    item = getattr(well, "components", EMPTY).get(name)
    if item is not None and prop in item.properties:
        return item.properties[prop]
    ctype = component_type(name)
    if prop in ctype.derived_properties:
        return ctype.derived_properties[prop](item)
    if prop in ctype.optional_properties:
        return ctype.optional_properties[prop]
    if prop not in ctype.properties:
        raise KeyError(f"{name} has no property {prop!r}")
    return ctype.properties[prop]


def suspended(well, name):
    item = getattr(well, "components", EMPTY).get(name)
    return item.suspended if item else 1.0


def with_amount(well, name, new_amount, **properties):
    """Copy of a well with one component's amount (and optionally properties) replaced."""
    if name == DYE:
        if properties:
            raise ValueError("Dye has no properties")
        return replace(well, dye_nmol=new_amount)
    current = getattr(well, "components", EMPTY).get(name)
    base = current.properties if current else component_type(name).properties
    item = ComponentState(
        new_amount,
        FrozenMap(base | properties),
        current.suspended if current else 1.0,
        profile=current.profile if current else (),
    )
    return replace(well, components=components({**well.components, name: item}))


# ---------------------------------------------------------------------------
# Physical state of the liquid (temperature, trapped gas, meniscus)
# ---------------------------------------------------------------------------

# Optional Well fields and their "not tracked" defaults. A field at its default stays out of the hash,
# the repr and the pickled state of a well.
LIQUID_EXTRAS = (("temperature_c", None), ("bubble_ul", 0.0), ("bubble_position", ""), ("meniscus_mm", None),
                 ("lateral_contrast", 0.0))


def liquid_extras(well):
    """name -> value of the optional physical fields of a well that differ from their defaults."""
    return {name: getattr(well, name, default) for name, default in LIQUID_EXTRAS
            if getattr(well, name, default) != default}


def check_temperature(value, name="temperature_c"):
    if value is not None:
        _number(value, name, low=TEMPERATURE_RANGE_C[0], high=TEMPERATURE_RANGE_C[1])
    return value


def check_bubble(volume_ul, position):
    _number(volume_ul, "bubble_ul")
    if volume_ul > 0 and position not in BUBBLE_POSITIONS:
        raise ValueError(f"bubble_position must be one of {BUBBLE_POSITIONS} when bubble_ul > 0")
    if volume_ul == 0 and position:
        raise ValueError("bubble_position needs bubble_ul > 0")


def mix_temperature(volume_a, temperature_a, volume_b, temperature_b, *,
                    heat_capacity_a=VOLUMETRIC_HEAT_CAPACITY_J_ML_K, heat_capacity_b=VOLUMETRIC_HEAT_CAPACITY_J_ML_K):
    """Temperature after two liquid portions meet, weighted by heat capacity (volume times volumetric heat
    capacity, J/(µL K) up to a constant). None means untracked: the other side's value is kept; two untracked
    portions stay untracked. A portion with no volume carries no heat."""
    has_a = temperature_a is not None and volume_a > 0
    has_b = temperature_b is not None and volume_b > 0
    if not has_b:
        return temperature_a if has_a or temperature_a is not None else temperature_b
    if not has_a or temperature_a == temperature_b:
        return temperature_b
    weight_a, weight_b = volume_a * heat_capacity_a, volume_b * heat_capacity_b
    return (weight_a * temperature_a + weight_b * temperature_b) / (weight_a + weight_b)


def heat_content(volume_ul, temperature_c, heat_capacity=VOLUMETRIC_HEAT_CAPACITY_J_ML_K):
    """Sensible heat relative to 0 °C in J (µL -> mL), for conservation checks; 0 when untracked."""
    return 0.0 if temperature_c is None else volume_ul / 1000.0 * heat_capacity * temperature_c


def drained(well, **changes):
    """``replace(well, **changes)``, forgetting temperature and trapped gas when no liquid is left."""
    if changes.get("volume_ul", well.volume_ul) <= 0:
        for name in ("temperature_c", "bubble_ul", "bubble_position", "lateral_contrast"):
            default = dict(LIQUID_EXTRAS)[name]
            if getattr(well, name, default) != default:
                changes[name] = default
    return replace(well, **changes) if changes else well


def meniscus_mm(well, plate_format=None):
    """Meniscus height of a well: its own value, else the plate-format table, else flat (0)."""
    value = getattr(well, "meniscus_mm", None)
    if value is not None:
        return value
    return MENISCUS_MM.get(plate_format, STATE_PARAMETERS["state.meniscus_mm.default"]["value"])


# ---------------------------------------------------------------------------
# Generic particulate behaviour
# ---------------------------------------------------------------------------

def settle_profile(item, elapsed_s, settling_tau_s):
    """Exact time-splitting-invariant downward cascade across equal-volume layers into bottom sediment.

    In scalar mode (``profile == ()``), decays ``suspended`` by ``exp(-elapsed_s / settling_tau_s)``.
    With ``n`` vertical layers (bottom ``0`` to surface ``n - 1``), each layer cascades downward at
    rate ``n / settling_tau_s`` (matching the scalar decay exactly when ``n == 1``), conserving total
    particle amount across ``sum(layer_amounts) + sediment_amount == amount``.
    """
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    _number(elapsed_s, "elapsed_s")
    _number(settling_tau_s, "settling_tau_s")
    if settling_tau_s <= 0.0:
        raise ValueError("settling_tau_s must be positive")
    if elapsed_s == 0.0:
        return item
    if not item.profile:
        return replace(item, suspended=item.suspended * exp(-elapsed_s / settling_tau_s))
    if item.suspended == 0.0:
        return item
    layers = len(item.profile)
    lam = layers * elapsed_s / settling_tau_s
    if lam <= 0.0:
        return item
    if not isfinite(lam):
        return replace(item, suspended=0.0, profile=(0.0,) * layers)
    log_lam = log(lam)
    weights = [exp(-lam)] + [exp(k * log_lam - lgamma(k + 1) - lam) for k in range(1, layers)]
    new_shares = tuple(
        sum(weights[src - dst] * item.profile[src] for src in range(dst, layers))
        for dst in range(layers)
    )
    suspended, profile = _canonical_profile(new_shares)
    return replace(item, suspended=suspended, profile=profile)


def resuspend_profile(item, efficiency):
    """Conservative vertical resuspension helper for a particulate ComponentState.

    In scalar mode (``profile == ()``), raises ``suspended`` by ``efficiency * (1 - suspended)``.
    With vertical layers, particles lift from sediment into the bottom layer continuously while
    suspended particles mix toward uniform at the same rate. Composing exposure intervals preserves
    the same profile, with ``suspended_new = 1 - (1 - suspended) * (1 - efficiency)``.
    """
    if not isinstance(item, ComponentState):
        raise TypeError("item must be a ComponentState")
    _number(efficiency, "efficiency", high=1.0)
    if efficiency == 0.0:
        return item
    if not item.profile:
        if item.suspended >= 1.0:
            return item
        return replace(item, suspended=1.0 - (1.0 - item.suspended) * (1.0 - efficiency))
    layers = len(item.profile)
    if efficiency == 1.0:
        return replace(item, suspended=1.0, profile=uniform_profile(layers, 1.0))
    remaining = 1.0 - efficiency
    # Integrate particles lifted at each instant and mixed for the remaining exposure.
    bottom_term = -remaining * log1p(-efficiency) * (1.0 - item.suspended)
    uniform_term = max(0.0, efficiency - bottom_term) / layers
    new_shares = tuple(
        remaining * item.profile[i] + uniform_term + (bottom_term if i == 0 else 0.0)
        for i in range(layers)
    )
    suspended, profile = _canonical_profile(new_shares)
    return replace(item, suspended=suspended, profile=profile)


def settle(well, elapsed_s, names=None):
    """Resting well: each particulate's suspended fraction (and optional profile) decays with settling_tau_s."""
    _number(elapsed_s, "elapsed_s")
    changed = {}
    for name, item in well.components.items():
        ctype = component_type(name)
        if (names is None or name in names) and ctype.settling_tau_s is not None and elapsed_s > 0:
            if item.profile:
                changed[name] = settle_profile(item, elapsed_s, ctype.settling_tau_s)
            else:
                changed[name] = replace(item, suspended=item.suspended * exp(-elapsed_s / ctype.settling_tau_s))
    return replace(well, components=components({**well.components, **changed})) if changed else well


def resuspend(well, efficiency, names=None):
    """Mixing: a fraction ``efficiency`` of the settled part of each particulate returns to suspension."""
    _number(efficiency, "efficiency", high=1.0)
    changed = {}
    for name, item in well.components.items():
        if names is not None and name not in names:
            continue
        ctype = component_type(name)
        hook = ctype.rules.get("resuspend")
        if hook:
            changed[name] = hook(item, ctype, efficiency=efficiency)
        elif ctype.kind == "particulate":
            if item.profile:
                if efficiency > 0.0:
                    changed[name] = resuspend_profile(item, efficiency)
            elif item.suspended < 1.0:
                changed[name] = replace(item, suspended=1.0 - (1.0 - item.suspended) * (1.0 - efficiency))
    return replace(well, components=components({**well.components, **changed})) if changed else well


# ---------------------------------------------------------------------------
# Instrument interface: operations change named components, observations read them
# ---------------------------------------------------------------------------

def _slots(well):
    """Comparable state per declarable name: 'liquid', 'dye' and each component."""
    extras = liquid_extras(well)
    slots = {LIQUID: (well.volume_ul, well.inhomogeneity, well.droplet_ul) + ((well.strata,) if getattr(well, "strata", ()) else ())
             + ((tuple(extras.items()),) if extras else ()),
             DYE: well.dye_nmol}
    slots.update(getattr(well, "components", EMPTY))
    for name, bound in getattr(well, "surface_components", EMPTY).items():
        slots[name] = (slots.get(name), bound)
    return slots


@dataclass(frozen=True)
class Operation:
    """A device's state change on one well, with the components it reads and changes declared."""

    name: str
    effect: object  # callable(well, **conditions) -> well
    reads: tuple = ()
    changes: tuple = ()

    def apply(self, well, **conditions):
        result = self.effect(well, **conditions)
        before, after = _slots(well), _slots(result)
        undeclared = sorted(name for name in set(before) | set(after)
                            if name not in self.changes and before.get(name) != after.get(name))
        if undeclared:
            raise ValueError(f"Operation {self.name} changed undeclared state: {', '.join(undeclared)}")
        return result


class SampleView:
    """Read-only view of a well restricted to the components an observation declares."""

    __slots__ = ("_well", "_reads")

    def __init__(self, well, reads):
        self._well, self._reads = well, frozenset(reads)

    def _allow(self, name):
        if name not in self._reads:
            raise PermissionError(f"This observation did not declare that it reads {name!r}")

    @property
    def volume_ul(self):
        self._allow(LIQUID)
        return self._well.volume_ul

    @property
    def column_ul(self):
        self._allow(LIQUID)
        return self._well.volume_ul - self._well.droplet_ul

    def amount(self, name):
        self._allow(name)
        return amount(self._well, name)

    def concentration(self, name):
        self._allow(name)
        return concentration(self._well, name)

    def property(self, name, prop):
        self._allow(name)
        return property_of(self._well, name, prop)

    def suspended(self, name):
        self._allow(name)
        return suspended(self._well, name)


@dataclass(frozen=True)
class Observation:
    """A device's reading of one well; ``measure(view, **conditions)`` sees only ``reads``."""

    name: str
    measure: object
    reads: tuple = ()

    def observe(self, well, **conditions):
        return self.measure(SampleView(well, self.reads), **conditions)


def time_rule(name, rule):
    """Operation applying component ``name``'s registered time rule ``rule`` (e.g. during incubation)."""
    function = component_type(name).rules.get(rule)
    if function is None:
        raise KeyError(f"{name} has no rule {rule!r}")
    # A rule may also need well-level inputs (for example the RNase activity that degrades an RNA). It then
    # carries ``context`` (callable(well) -> extra keyword arguments) and ``context_reads`` (what that reads).
    context = getattr(function, "context", None)

    def effect(well, **conditions):
        item = well.components.get(name)
        if item is None:
            return well
        if context is not None:
            conditions = conditions | context(well)
        updated = function(item, component_type(name), **conditions)
        if not isinstance(updated, ComponentState):
            raise TypeError(f"Rule {name}.{rule} must return a ComponentState")
        return replace(well, components=components({**well.components, name: updated}))

    reads = (name, *getattr(function, "context_reads", ())) if context is not None else (name,)
    return Operation(f"{name}.{rule}", effect, reads=reads, changes=(name,))


def settling(names, *, reads_liquid=False):
    """Operation form of ``settle`` for the named particulates."""
    names = tuple(names)
    return Operation("settle", lambda well, elapsed_s: settle(well, elapsed_s, names),
                     reads=names + ((LIQUID,) if reads_liquid else ()), changes=names)


# ---------------------------------------------------------------------------
# Synthetic culture rules
# ---------------------------------------------------------------------------

def _grow_cells(item, ctype, *, elapsed_s, medium):
    lag = item.properties["lag_s"]
    active_s = max(0.0, elapsed_s - lag)
    viable = item.amount * item.properties["viability"]
    space = _culture_parameter("capacity") - item.amount
    births = 0.0
    if active_s > 0 and viable > 0 and space > 0 and medium > 0:
        exponent = -item.properties["growth_rate_per_s"] * active_s
        # Exact logistic step for viable cells, treating the non-viable count as occupied space.
        births = min(medium, space * (viable / (viable + space * exp(exponent))) * -expm1(exponent))
    total = item.amount + births
    return replace(item, amount=total, properties=item.properties | {
        "lag_s": max(0.0, lag - elapsed_s), "viability": (viable + births) / total if births else item.properties["viability"],
    })


def _lose_viability(item, ctype, *, elapsed_s, medium):
    onset = _culture_parameter("crowding_onset")
    crowding = min(1.0, max(0.0, (item.amount / _culture_parameter("capacity") - onset) / (1.0 - onset)))
    depletion = max(0.0, 1.0 - medium / _culture_parameter("low_medium"))
    rate = crowding * _culture_parameter("crowding_loss_per_s") + depletion * _culture_parameter("depletion_loss_per_s")
    return replace(item, properties=item.properties | {"viability": item.properties["viability"] * exp(-rate * elapsed_s)})


def _adhere_cells(item, ctype, *, elapsed_s):
    if item.profile:
        return settle_profile(item, elapsed_s, ctype.settling_tau_s)
    return replace(item, suspended=item.suspended * exp(-elapsed_s / ctype.settling_tau_s))


def _adherent_fraction(item):
    return 1.0 - item.suspended if item else 0.0


def _nonviable_count(item):
    return item.amount * (1.0 - item.properties["viability"]) if item else 0.0


register(ComponentType(
    CELLS, "particulate", "cells",
    properties={"viability": _culture_parameter("initial_viability"),
                "growth_rate_per_s": _nominal_culture_parameter("rate_per_s"),
                "lag_s": _nominal_culture_parameter("lag_s")},
    property_bounds={"viability": (0.0, 1.0), "growth_rate_per_s": (0.0, float("inf")), "lag_s": (0.0, float("inf")),
                     "reporter_expression": (0.0, float("inf"))},
    optional_properties={"reporter_expression": COMPONENT_PARAMETERS[f"{CELLS}.reporter_expression"]["value"]},
    derived_properties={"adherent_fraction": _adherent_fraction, "nonviable_count": _nonviable_count},
    settling_tau_s=_culture_parameter("adhesion_tau_s"),
    rules={"growth": _grow_cells, "viability_loss": _lose_viability, "adhesion": _adhere_cells},
    description="Generic synthetic count with movable and surface-associated fractions.",
))
register(ComponentType(MEDIUM, "solute", "cell equivalents", description="Remaining growth budget of synthetic medium."))


def cell_population(count, *, batch_seed, viability=None, adherent_fraction=0.0, reporter_expression=None):
    """Seed a population. Reuse the batch seed across wells to share hidden growth kinetics.

    ``reporter_expression`` (optional, RNA plan R1) is the population-average reporter transcript copies per
    viable cell; left out, the state carries no such property and is identical to a population without it."""
    rng = Random(f"{batch_seed}:{CELLS}")
    _number(adherent_fraction, "adherent_fraction", high=1.0)
    extra = {} if reporter_expression is None else {"reporter_expression": reporter_expression}
    return state(CELLS, count, suspended=1.0 - adherent_fraction,
                 viability=_culture_parameter("initial_viability") if viability is None else viability,
                 growth_rate_per_s=rng.uniform(*_culture_parameter("rate_per_s", "range")),
                 lag_s=rng.uniform(*_culture_parameter("lag_s", "range")), **extra)


_CELL_GROWTH = time_rule(CELLS, "growth")
_CELL_VIABILITY_LOSS = time_rule(CELLS, "viability_loss")
_CELL_ADHESION = time_rule(CELLS, "adhesion")


def _advance_culture(well, *, elapsed_s):
    _number(elapsed_s, "elapsed_s")
    if not elapsed_s or CELLS not in well.components:
        return well
    medium = amount(well, MEDIUM) if well.volume_ul > well.droplet_ul else 0.0
    updated = _CELL_GROWTH.apply(well, elapsed_s=elapsed_s, medium=medium)
    births = amount(updated, CELLS) - amount(well, CELLS)
    if births:
        medium = max(0.0, medium - births)
        updated = with_amount(updated, MEDIUM, medium)
    updated = _CELL_VIABILITY_LOSS.apply(updated, elapsed_s=elapsed_s, medium=medium)
    return _CELL_ADHESION.apply(updated, elapsed_s=elapsed_s)


CULTURE_INCUBATION = Operation("incubate_culture", _advance_culture, reads=(CELLS, MEDIUM, LIQUID), changes=(CELLS, MEDIUM))


def _culture_step(well, *, elapsed_s):
    """Growth and viability loss over one step of the integrated clock. Adhesion is left to the clock's
    settling process (the cell type's settling_tau_s is its adhesion time), so it is not applied twice."""
    _number(elapsed_s, "elapsed_s")
    if not elapsed_s or CELLS not in well.components:
        return well
    medium = amount(well, MEDIUM) if well.volume_ul > well.droplet_ul else 0.0
    updated = _CELL_GROWTH.apply(well, elapsed_s=elapsed_s, medium=medium)
    births = amount(updated, CELLS) - amount(well, CELLS)
    if births:
        medium = max(0.0, medium - births)
        updated = with_amount(updated, MEDIUM, medium)
    return _CELL_VIABILITY_LOSS.apply(updated, elapsed_s=elapsed_s, medium=medium)


CULTURE_STEP = Operation("culture_step", _culture_step, reads=(CELLS, MEDIUM, LIQUID), changes=(CELLS, MEDIUM))


# ---------------------------------------------------------------------------
# Optics helpers for readers (dye terms stay with the plate tables)
# ---------------------------------------------------------------------------

def absorbance_terms(well, wavelength_nm):
    """[(name, extinction_per_cm, concentration)] of non-dye components that absorb at a wavelength."""
    out = []
    for name, item in getattr(well, "components", EMPTY).items():
        ctype = component_type(name)
        coefficient = extinction_at(ctype, wavelength_nm)
        hook = ctype.rules.get("extinction")
        if hook:
            coefficient = hook(item, ctype, wavelength_nm=wavelength_nm, coefficient=coefficient)
        if coefficient:
            out.append((name, coefficient, item.amount / well.volume_ul))
    return out


def fluorescence_terms(well, excitation_nm, emission_nm):
    """[(name, brightness_rfu, extinction_ex, extinction_em, concentration)] of non-dye components that
    absorb or emit in a channel."""
    key = f"{excitation_nm}/{emission_nm}"
    out = []
    for name, item in getattr(well, "components", EMPTY).items():
        ctype = component_type(name)
        brightness = ctype.brightness_rfu.get(key, 0.0)
        ex, em = extinction_at(ctype, excitation_nm), extinction_at(ctype, emission_nm)
        if brightness or ex or em:
            out.append((name, brightness, ex, em, item.amount / well.volume_ul))
    return out


__all__ = [
    "BUBBLE_POSITIONS", "CELLS", "COMPONENT_PARAMETERS", "CULTURE_INCUBATION", "CULTURE_STEP", "ComponentState",
    "ComponentType", "DYE", "EMPTY", "FrozenMap", "KINDS", "LIQUID", "LIQUID_EXTRAS", "MEDIUM", "MENISCUS_MM",
    "Observation", "Operation", "REGISTRY", "SPECTRA", "SPECTRUM_PARAMETERS", "STATE_PARAMETERS", "SampleView",
    "Spectrum", "absorbance_terms", "amount", "amounts", "cell_population", "check_bubble", "check_temperature",
    "combine", "component_type", "components", "concentration", "drained", "extinction_at", "fluorescence_terms",
    "heat_content", "layer_amounts", "liquid_extras", "meniscus_mm", "merge", "mix_temperature", "property_of",
    "register", "register_spectrum", "remove_fraction", "resuspend", "resuspend_profile", "sediment_amount",
    "sediment_fraction", "settle", "settle_profile", "settling", "spectrum", "split", "split_profile", "state",
    "subtract", "suspended", "suspended_amount", "time_rule", "uniform_profile", "with_amount",
]
