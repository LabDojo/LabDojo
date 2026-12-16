"""Standalone Flex multichannel transfers over caller-owned plate snapshots."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
import json
from math import isfinite
import re
from threading import Lock

from labdojo.simulator import liquid_model, sample_state
from labdojo.simulator.absorbance_reader import Plate, Well


ASSETS = ("liquid_handler_8ch", "liquid_handler_96")
_VENDOR = "https://docs.opentrons.com/flex/system-description/pipettes/"
_CHANNELS = dict(zip(ASSETS, (8, 96)))
_VOLUME_RANGE_UL = (5.0, 200.0)
_ROWS = "ABCDEFGH"
_COLUMN = re.compile(r"A([1-9]|1[0-2]):H\1")
_EMPTY_WELL = Well(0.0, 0.0)

MULTICHANNEL_PARAMETERS = {
    "liquid_handler_8ch.b_rel": {
        "range": (-0.006, 0.006), "evidence": "fitted",
        "source": f"{_VENDOR} (200 µL tip at 200 µL): ±0.003 × 1.00 / 0.50",
        "note": "Scale the single-channel fitted systematic bias range by the vendor %D ratio.",
        "affects": "proportional systematic error of the 8-channel head",
    },
    "liquid_handler_8ch.c_rel": {
        "value": 0.00136 * 0.25 / 0.15, "evidence": "fitted",
        "source": f"{_VENDOR} (200 µL tip at 200 µL): 0.00136 × 0.25 / 0.15",
        "note": "Scale the single-channel proportional noise coefficient by the vendor CV ratio.",
        "affects": "volume-dependent random error of the 8-channel head",
    },
    "liquid_handler_96.b_rel": {
        "range": (-0.009, 0.009), "evidence": "fitted",
        "source": f"{_VENDOR} (200 µL tip at 200 µL): ±0.003 × 1.50 / 0.50",
        "note": "Scale the single-channel fitted systematic bias range by the vendor %D ratio.",
        "affects": "proportional systematic error of the 96-channel head",
    },
    "liquid_handler_96.c_rel": {
        "value": 0.00136 * 1.25 / 0.15, "evidence": "fitted",
        "source": f"{_VENDOR} (200 µL tip at 200 µL): 0.00136 × 1.25 / 0.15",
        "note": "Scale the single-channel proportional noise coefficient by the vendor CV ratio.",
        "affects": "volume-dependent random error of the 96-channel head",
    },
    "multichannel.home_duration_s": {
        "value": 12.0, "unit": "s", "evidence": "assumption",
        "source": "synthetic Flex gantry and plunger homing cycle time under official_ops",
        "note": "Duration added by home_head() before multichannel transfers are allowed.",
        "affects": "移液头回零耗时",
    },
    "multichannel.tip_pickup_s": {
        "value": 3.0, "unit": "s", "evidence": "assumption",
        "source": "synthetic tip rack pickup cycle time for load_tips() under official_ops",
        "note": "Duration added by load_tips() when mounting fresh tips.",
        "affects": "装载吸头耗时",
    },
    "multichannel.tip_eject_s": {
        "value": 3.0, "unit": "s", "evidence": "assumption",
        "source": "synthetic tip ejection cycle time into waste chute for eject_tips() under official_ops",
        "note": "Duration added by eject_tips() when dropping mounted tips to waste.",
        "affects": "退弃吸头耗时",
    },
    "multichannel.carryover_film_fraction": {
        "value": 0.015, "unit": "1", "evidence": "assumption",
        "source": "synthetic residual aqueous wall-film fraction per dirty tip reuse under official_ops",
        "note": "Minimum f_film_water enforced under official_ops so reusing dirty tips without eject_tips causes mass-conserving cross-contamination.",
        "affects": "未退换脏吸头复用时的跨孔残留污染比例",
    },
}


class ValidationError(ValueError):
    """Invalid input with an actionable fix."""

    def __init__(self, parameter, message, fix):
        super().__init__(f"{parameter}: {message}. Fix: {fix}")
        self.parameter = parameter
        self.fix = fix


class OfficialOpsError(ValueError):
    """Operational precondition or interlock error in official_ops mode."""

    def __init__(self, error_id, message, fix):
        super().__init__(f"{error_id}: {message}. Fix: {fix}")
        self.error_id = error_id
        self.parameter = error_id
        self.fix = fix


def _channel_count(asset):
    if not isinstance(asset, str) or asset not in _CHANNELS:
        raise ValidationError("asset", "unknown pipette", f"use {' or '.join(ASSETS)}")
    return _CHANNELS[asset]


def _bounded_number(value, low, high):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and low <= value <= high and isfinite(value))


def sample_machine(asset, seed):
    """Build the host's base machine before applying any channel faults."""
    _channel_count(asset)
    if type(seed) is not int:
        raise ValidationError("seed", "seed must be an int", "use seed=0 or another integer")
    machine = liquid_model.sample_machine(seed, quirk="mild")
    machine["b_rel"] = liquid_model.rng_for(seed, "machine", "b_rel").uniform(
        *MULTICHANNEL_PARAMETERS[f"{asset}.b_rel"]["range"])
    machine["c_rel"] = MULTICHANNEL_PARAMETERS[f"{asset}.c_rel"]["value"]
    return machine


def channel_event_key(event_key, channel, target_index=1):
    """Add the 1-based physical channel and, after the first column, the target index."""
    base = event_key if isinstance(event_key, tuple) else (event_key,)
    if not base or any(type(part) not in (str, int) for part in base):
        raise ValidationError("event_key", "invalid event_key", "use a string, an int, or a non-empty tuple of strings and ints")
    if target_index == 1:
        return (*base, channel)
    return (*base, "target", target_index, channel)


@dataclass(frozen=True)
class ChannelBlockage:
    """A partial or complete blockage triggered by probability or a 1-based aspiration index."""

    aspiration_fraction: float
    probability: float | None = None
    aspiration_number: int | None = None

    def __post_init__(self):
        if not _bounded_number(self.aspiration_fraction, 0.0, 1.0):
            raise ValidationError("aspiration_fraction", "fraction out of range", "use a value from 0 to 1")
        if (self.probability is None) == (self.aspiration_number is None):
            raise ValidationError("blockage", "need one trigger", "set either probability or aspiration_number")
        if self.probability is not None and not _bounded_number(self.probability, 0.0, 1.0):
            raise ValidationError("probability", "probability out of range", "use a value from 0 to 1")
        number = self.aspiration_number
        if number is not None and (type(number) is not int or number < 1):
            raise ValidationError("aspiration_number", "invalid aspiration number", "use an integer starting at 1")


@dataclass(frozen=True)
class ChannelFaults:
    """Evaluator configuration indexed by 1-based physical channel."""

    bias_factors: Mapping[int, float] = field(default_factory=dict)
    blockages: Mapping[int, ChannelBlockage] = field(default_factory=dict)


@dataclass(frozen=True, repr=False)
class TransferResult:
    """Host result. Only agent_receipt is intended for the public interface."""

    source: Plate | liquid_model.Reservoir
    target: Plate
    agent_receipt: dict
    evaluator_receipt: dict | None


def describe(asset, *, official_ops=False):
    count = _channel_count(asset)
    if count == 8:
        addressing = "Source is one column (A1:H1) or one reservoir; targets are one column or several comma-separated columns (A2:H2,A3:H3). Channels 1 to 8 map to rows A to H. Use channels='1-4' to select a subset."
        tip_rules = "new consumes one tip per selected channel, shared across target columns. reuse keeps the tips already mounted on the selected channels."
    else:
        addressing = "Source is a full 96-well plate or one reservoir; target is a full 96-well plate. Wells are addressed by column (A1, B1 to H1, A2, up to H12), always using all 96 nozzles."
        tip_rules = "new consumes one full rack of 96 tips. reuse keeps the already mounted full set."
    out = {
        "model": f"Opentrons Flex {count}-Channel Pipette (5-1000 µL)",
        "channels": count,
        "addressing": addressing,
        "volume_range_ul": list(_VOLUME_RANGE_UL),
        "tip_rules": tip_rules,
    }
    if official_ops:
        out["official_ops"] = True
        out["commands"] = ["home_head", "load_tips", "transfer", "eject_tips", "get_status"]
    return out


_RECEIPT_FIELDS = {
    "volume_ul": "set volume per channel and target column, in µL",
    "channels": "numbers of the channels used",
    "source": "source labware and addressing",
    "target": "target labware and addressing",
    "tip": "'new' or 'reuse'",
    "tips_used": "tips consumed by this command",
    "tips_remaining": "tips remaining after this command",
    "elapsed_s": "command duration in seconds",
}


def manual(asset, *, official_ops=False):
    info = describe(asset, official_ops=official_ops)
    addressing = {"source_wells": "string", "targets": "string", "channels": "string"} if info["channels"] == 8 else {}
    commands = {"transfer": {
        "description": "Transfer liquid using the selected addressing and tip rule.",
        "parameters": addressing | {"volume_ul": "number", "tip": "string"},
        "returns": dict(_RECEIPT_FIELDS),
    }}
    preconditions = ["Source and target plates use matching 96-well layouts and are unsealed.", info["tip_rules"]]
    errors = {"ValidationError": "an argument, labware or tip is invalid; see fix for the correction"}
    if official_ops:
        ch_param = {"channels": "string"} if info["channels"] == 8 else {}
        commands = {
            "home_head": {"description": "Home the pipette gantry and plungers before loading tips or transferring.",
                          "parameters": {}, "returns": {"homed": "boolean", "elapsed_s": "number"}},
            "load_tips": {"description": "Mount fresh tips onto the selected channels.",
                          "parameters": dict(ch_param), "returns": {"tips_used": "integer", "tips_remaining": "integer", "elapsed_s": "number"}},
            "transfer": commands["transfer"],
            "eject_tips": {"description": "Eject mounted tips to waste and clear dirty tip state.",
                           "parameters": dict(ch_param), "returns": {"ejected_tips": "integer", "waste_ul": "number", "elapsed_s": "number"}},
            "get_status": {"description": "Inspect head homing, tip loading, dirty state, and carryover counters.",
                           "parameters": {}, "returns": {"homed": "boolean", "tips_loaded": "array", "tips_dirty": "array", "carryover_events": "integer"}},
        }
        preconditions = ["Run home_head() before load_tips(), transfer(), or eject_tips().",
                         "Eject dirty tips with eject_tips() and mount fresh tips with load_tips() between incompatible reagents to avoid cross-contamination."] + preconditions
        errors["OfficialOpsError"] = "official_ops interlock failed (HeadNotHomed, TipsAlreadyMounted, NoTipsMounted, TipRackExhausted)"
    return {
        "asset": asset,
        "label": info["model"],
        "purpose": "Transfer the same set volume between 96-well plates or from a reservoir to a 96-well plate.",
        "principle": "Aspirate and dispense in parallel, with each nozzle mapped to a fixed well.",
        "operation": [info["addressing"], "Use 200 µL tips. Set 5 to 200 µL per channel.", info["tip_rules"]],
        "preconditions": preconditions,
        "commands": commands,
        "returns": {"transfer": dict(_RECEIPT_FIELDS)},
        "errors": errors,
    }


def manual_text(asset, *, official_ops=False):
    return json.dumps(manual(asset, official_ops=official_ops), ensure_ascii=False, indent=1)


def nominal_transfer_duration(volume_ul, tip, target_count):
    """Return the command duration for validated public transfer settings."""
    knobs = liquid_model.validate_knobs({"tip": tip})
    # Channels move together, with one cycle per target and at most one tip change.
    cycle = volume_ul / knobs["aspirate_flow_ul_s"] + volume_ul / knobs["dispense_flow_ul_s"] + knobs["delay_s"]
    tip_time = liquid_model.PARAMETERS["tip_change_s"]["value"] if tip == "new" else 0.0
    return cycle * target_count + tip_time


def _select_channels(value, count):
    if value is None:
        return list(range(1, count + 1))
    if count == 96:
        raise ValidationError("channels", "the 96-channel head uses all nozzles", "omit channels and pass a full plate")
    if isinstance(value, str):
        raw = value.strip()
        if re.fullmatch(r"[1-8]-[1-8]", raw):
            first, last = map(int, raw.split("-"))
            value = list(range(first, last + 1))
        elif re.fullmatch(r"[1-8](?:\s*,\s*[1-8])*", raw):
            value = list(map(int, raw.split(",")))
    if (not isinstance(value, (list, tuple)) or not value
            or any(type(channel) is not int or not 1 <= channel <= count for channel in value)
            or len(set(value)) != len(value)):
        raise ValidationError("channels", "invalid channel selection", "use channels='1-4' or channels=[1, 3, 5]")
    return sorted(value)


def _column(address, parameter):
    match = _COLUMN.fullmatch(address) if isinstance(address, str) else None
    if not match:
        raise ValidationError(parameter, "need a single-column address", "use a same-column range like A1:H1, with columns 1 to 12")
    return match.group(1)


def _plate(plate, parameter):
    if not isinstance(plate, Plate) or plate.format != "microplate_96":
        raise ValidationError(parameter, "need a 96-well plate", "pass a Plate with format='microplate_96'")
    if plate.seal != "none":
        raise ValidationError(parameter, "plate is sealed", "remove the seal and retry")


def _addresses(source, target, source_wells, targets, reservoir_id, channels, count):
    _plate(target, "target")
    is_plate = isinstance(source, Plate)
    if is_plate:
        _plate(source, "source")
        if source.well_area_mm2 != target.well_area_mm2:
            raise ValidationError("source", "source and target plates have different well bottom areas", "choose 96-well plates with the same well bottom area")
        if source is not target and source.id == target.id:
            raise ValidationError("target", "two plate objects share one ID", "pass the same object for one plate and a distinct ID for the other")
        source_id = source.id
    else:
        if not isinstance(source, liquid_model.Reservoir):
            raise ValidationError("source", "invalid source labware type", "pass a Plate or Reservoir")
        if source_wells is not None:
            raise ValidationError("source_wells", "a reservoir has no well column address", "omit source_wells")
        if not isinstance(reservoir_id, str) or not reservoir_id.strip():
            raise ValidationError("reservoir_id", "need a reservoir ID", "use reservoir_id='reservoir_1'")
        source_id = reservoir_id

    if count == 96:
        if source_wells is not None or targets is not None or source is target:
            raise ValidationError("target", "the 96-channel head needs a full-plate transfer between two different labware",
                                  "pass a distinct source and target plate, or a reservoir and a target plate, and omit source_wells and targets")
        locations = [f"{row}{column}" for column in range(1, 13) for row in _ROWS]
        from_wells = locations if is_plate else [None] * count
        return source_id, target.id, from_wells, [locations]

    source_column = _column(source_wells, "source_wells") if is_plate else None
    if not isinstance(targets, str):
        raise ValidationError("targets", "need a target column address", "use targets='A2:H2' or targets='A2:H2,A3:H3'")
    target_addresses = [address.strip() for address in targets.split(",")]
    target_columns = [_column(address, "targets") for address in target_addresses]
    if len(set(target_columns)) != len(target_columns):
        raise ValidationError("targets", "duplicate target column", "list each column once, as in targets='A2:H2,A3:H3'")
    if source is target and source_column in target_columns:
        raise ValidationError("targets", "source and target columns overlap in a same-plate transfer", "choose a target column different from the source column")
    rows = [_ROWS[channel - 1] for channel in channels]
    from_wells = [f"{row}{source_column}" for row in rows] if is_plate else [None] * len(rows)
    to_wells = [[f"{row}{column}" for row in rows] for column in target_columns]
    source_label = f"{source_id}/{source_wells}" if is_plate else source_id
    return source_label, f"{target.id}/" + ",".join(target_addresses), from_wells, to_wells


def _channel_machine(machine, bias_factor, fraction, *, min_film_fraction=0.0):
    # Blockage affects aspiration only and bypasses the height check in _blocked_factor.
    # Scale all three terms of the aspiration equation. Keep the exact base
    # b_rel on the no-fault path to avoid changing its floating-point bits.
    derived = machine.copy()
    if bias_factor != 1.0 or fraction != 1.0:
        derived.update(
            b_rel=(1.0 + machine["b_rel"]) * bias_factor * fraction - 1.0,
            b_abs_ul=machine["b_abs_ul"] * fraction,
            k_noise=machine["k_noise"] * fraction,
        )
    if min_film_fraction > 0.0:
        film = dict(machine["f_film"])
        if film.get("water", 0.0) < min_film_fraction:
            film["water"] = min_film_fraction
            derived["f_film"] = film
    return derived


def _limit_well(well, capacity):
    """Collect excess as waste at the well's mean composition, as in the plate spill model."""
    overflow = well.volume_ul - capacity
    if overflow <= 0.0:
        return well, {}
    fraction = overflow / well.volume_ul
    kept, lost = sample_state.split(well.components, fraction)
    lost_dye = well.dye_nmol * fraction
    return replace(well, volume_ul=capacity, dye_nmol=well.dye_nmol - lost_dye, components=kept), {
        "overflow_ul": overflow, "overflow_dye_nmol": lost_dye,
        "overflow_components": {name: component.amount for name, component in lost.items()},
    }


def _plate_snapshot(plate, wells):
    # Evaporation leaves dry solutes in existing wells. Plate construction
    # validates liquid wells, so restore those residues through its wells map.
    dry_residues = {name: well for name, well in wells.items()
                    if well.volume_ul == 0 and isfinite(well.dye_nmol) and well.dye_nmol >= 0
                    and (well.dye_nmol or well.components)}
    if not dry_residues:
        return replace(plate, wells=wells)
    validated = wells | {name: replace(well, dye_nmol=0.0, components=sample_state.EMPTY)
                         for name, well in dry_residues.items()}
    snapshot = replace(plate, wells=validated)
    snapshot.wells.update(dry_residues)
    return snapshot


class Multichannel:
    """A Flex head with mounted tips and inventory. The caller owns all labware."""

    def __init__(self, asset, *, seed=0, loose_tips=0, full_tip_racks=0, faults=None, official_ops=False):
        count = _channel_count(asset)
        if type(official_ops) is not bool:
            raise ValidationError("official_ops", "need a bool", "use official_ops=True or official_ops=False")
        for name, value in (("loose_tips", loose_tips), ("full_tip_racks", full_tip_racks)):
            if type(value) is not int or value < 0:
                raise ValidationError(name, "inventory must be a non-negative int", f"use {name}=0 or a larger integer")
        if count == 8 and full_tip_racks:
            raise ValidationError("full_tip_racks", "the 8-channel head counts tips individually", "put the available tip count in loose_tips")
        faults = ChannelFaults() if faults is None else faults
        if (not isinstance(faults, ChannelFaults) or not isinstance(faults.bias_factors, Mapping)
                or not isinstance(faults.blockages, Mapping)):
            raise ValidationError("faults", "invalid channel configuration", "use ChannelFaults with mappings keyed by channel number")
        for channel in (*faults.bias_factors, *faults.blockages):
            if type(channel) is not int or not 1 <= channel <= count:
                raise ValidationError("faults", "channel number out of range", f"use an integer from 1 to {count}")
        if any(not _bounded_number(value, 0.0, float("inf")) for value in faults.bias_factors.values()):
            raise ValidationError("bias_factors", "invalid channel factor", "use a finite non-negative number, for example 1.0")
        if any(not isinstance(rule, ChannelBlockage) for rule in faults.blockages.values()):
            raise ValidationError("blockages", "invalid blockage rule", "provide a ChannelBlockage keyed by channel number")
        self._asset = asset
        self._official_ops = official_ops
        self._machine = sample_machine(asset, seed)
        self._faults = ChannelFaults(dict(faults.bias_factors), dict(faults.blockages))
        self._tips = {}
        self._aspiration_counts = {}
        self._loose_tips = loose_tips
        self._full_tip_racks = full_tip_racks
        self._homed = False
        self._dirty_tips = set()
        self._carryover_events = 0
        self._ejected_tips = 0
        self._waste_ul = 0.0
        self._waste_dye_nmol = 0.0
        self._waste_components = {}
        self._elapsed_s = 0.0
        self._lock = Lock()

    def describe(self):
        return describe(self._asset, official_ops=self._official_ops)

    def manual(self):
        return manual(self._asset, official_ops=self._official_ops)

    def get_status(self):
        """Return deterministic public status of tip inventory and (if enabled) official_ops state."""
        with self._lock:
            remaining = self._loose_tips + 96 * self._full_tip_racks
            base = {
                "asset": self._asset,
                "channels": _CHANNELS[self._asset],
                "tips_remaining": remaining,
            }
            if not self._official_ops:
                return base
            return base | {
                "official_ops": True,
                "homed": self._homed,
                "tips_loaded": sorted(self._tips),
                "tips_dirty": sorted(self._dirty_tips),
                "carryover_events": self._carryover_events,
                "ejected_tips": self._ejected_tips,
                "waste_ul": round(self._waste_ul, 6),
                "waste_dye_nmol": round(self._waste_dye_nmol, 6),
                "waste_components": {k: round(v, 9) for k, v in sorted(self._waste_components.items()) if v},
                "elapsed_s": round(self._elapsed_s, 6),
            }

    def snapshot(self):
        """Return a rollback snapshot of mutable tip and aspiration state."""
        with self._lock:
            base = (
                dict(self._tips),
                dict(self._aspiration_counts),
                self._loose_tips,
                self._full_tip_racks,
            )
            if not self._official_ops:
                return base
            return (
                *base,
                self._homed,
                set(self._dirty_tips),
                self._carryover_events,
                self._ejected_tips,
                self._waste_ul,
                self._waste_dye_nmol,
                dict(self._waste_components),
                self._elapsed_s,
            )

    def restore(self, state):
        """Restore mutable tip and aspiration state from snapshot()."""
        with self._lock:
            if len(state) == 4:
                tips, counts, loose_tips, full_tip_racks = state
            else:
                (
                    tips, counts, loose_tips, full_tip_racks,
                    homed, dirty_tips, carryover_events, ejected_tips,
                    waste_ul, waste_dye_nmol, waste_components, elapsed_s,
                ) = state
                self._homed = homed
                self._dirty_tips = set(dirty_tips)
                self._carryover_events = carryover_events
                self._ejected_tips = ejected_tips
                self._waste_ul = waste_ul
                self._waste_dye_nmol = waste_dye_nmol
                self._waste_components = dict(waste_components)
                self._elapsed_s = elapsed_s
            self._tips = dict(tips)
            self._aspiration_counts = dict(counts)
            self._loose_tips = loose_tips
            self._full_tip_racks = full_tip_racks

    def _require_official_ops(self, dry_run, *, require_homed=True):
        if not self._official_ops:
            raise OfficialOpsError("CommandRejected", f"{self._asset} official_ops mode is not enabled",
                                   "construct Multichannel(..., official_ops=True)")
        if not isinstance(dry_run, bool):
            raise ValidationError("dry_run", "need a bool", "use dry_run=True or dry_run=False")
        if require_homed and not self._homed:
            raise OfficialOpsError("HeadNotHomed", f"{self._asset} head has not been homed",
                                   "call home_head() first")

    def home_head(self, *, dry_run=False):
        """Home the pipette head gantry and plungers before tip or liquid operations."""
        self._require_official_ops(dry_run, require_homed=False)
        duration = float(MULTICHANNEL_PARAMETERS["multichannel.home_duration_s"]["value"])
        with self._lock:
            if not dry_run:
                self._homed = True
                self._elapsed_s += duration
            return {
                "command": "home_head",
                "asset": self._asset,
                "homed": True if not dry_run else self._homed,
                "elapsed_s": duration,
                "total_elapsed_s": round(self._elapsed_s, 6),
            }

    def load_tips(self, channels=None, *, dry_run=False):
        """Mount fresh tips onto the selected channels."""
        self._require_official_ops(dry_run, require_homed=True)
        count = _CHANNELS[self._asset]
        selected = _select_channels(channels, count)
        duration = float(MULTICHANNEL_PARAMETERS["multichannel.tip_pickup_s"]["value"])
        with self._lock:
            already = [c for c in selected if c in self._tips]
            if already:
                raise OfficialOpsError("TipsAlreadyMounted",
                                       f"channels {', '.join(map(str, already))} already have mounted tips",
                                       "call eject_tips() before loading new tips")
            remaining = self._loose_tips + 96 * self._full_tip_racks
            if count == 96 and self._full_tip_racks == 0:
                raise OfficialOpsError("TipRackExhausted", f"no full tip rack, {remaining} tips remaining",
                                       "provide a full rack of 96 tips")
            if count != 96 and self._loose_tips < len(selected):
                raise OfficialOpsError("TipRackExhausted", f"need {len(selected)} tips, {self._loose_tips} remaining",
                                       f"add {len(selected)} tips or reduce channels")
            if not dry_run:
                if count == 96:
                    self._full_tip_racks -= 1
                else:
                    self._loose_tips -= len(selected)
                for c in selected:
                    self._tips[c] = liquid_model.Tip()
                    self._dirty_tips.discard(c)
                self._elapsed_s += duration
            return {
                "command": "load_tips",
                "asset": self._asset,
                "channels": selected,
                "tips_used": len(selected),
                "tips_remaining": remaining - len(selected),
                "elapsed_s": duration,
                "total_elapsed_s": round(self._elapsed_s, 6),
            }

    def eject_tips(self, channels=None, *, dry_run=False):
        """Eject mounted tips into waste, accounting for retained film volume and solutes."""
        self._require_official_ops(dry_run, require_homed=True)
        count = _CHANNELS[self._asset]
        selected = _select_channels(channels, count)
        duration = float(MULTICHANNEL_PARAMETERS["multichannel.tip_eject_s"]["value"])
        with self._lock:
            missing = [c for c in selected if c not in self._tips]
            if missing:
                raise OfficialOpsError("NoTipsMounted",
                                       f"channels {', '.join(map(str, missing))} have no mounted tips",
                                       "mount tips with load_tips() first")
            ejected_ul = 0.0
            ejected_dye = 0.0
            ejected_comp = {}
            for c in selected:
                tip = self._tips[c]
                ejected_ul += tip.film_ul
                ejected_dye += tip.film_dye_nmol
                for name, item in sample_state.combine(tip.film_components, tip.surface_components).items():
                    ejected_comp[name] = ejected_comp.get(name, 0.0) + item.amount
            if not dry_run:
                for c in selected:
                    self._tips.pop(c, None)
                    self._dirty_tips.discard(c)
                self._ejected_tips += len(selected)
                self._waste_ul += ejected_ul
                self._waste_dye_nmol += ejected_dye
                for name, amt in ejected_comp.items():
                    self._waste_components[name] = self._waste_components.get(name, 0.0) + amt
                self._elapsed_s += duration
            return {
                "command": "eject_tips",
                "asset": self._asset,
                "channels": selected,
                "ejected_tips": len(selected),
                "waste_ul": round(ejected_ul, 6),
                "waste_dye_nmol": round(ejected_dye, 6),
                "waste_components": {k: round(v, 9) for k, v in sorted(ejected_comp.items()) if v},
                "elapsed_s": duration,
                "total_elapsed_s": round(self._elapsed_s, 6),
            }

    def transfer(self, source, target, *, volume_ul, tip="new", source_wells=None, targets=None, channels=None,
                 reservoir_id="reservoir_1", event_key=0, dry_run=False, reservoir_available_ul=None):
        """One aspiration and dispense per channel per target, with one tip set for the command.

        A sparse Plate.wells mapping denotes empty wells at its unlisted positions.
        For same-plate transfers, both returned plate references are the same updated snapshot.
        Dry runs return the input labware and only the projected agent receipt.
        """
        count = _CHANNELS[self._asset]
        selected = _select_channels(channels, count)
        if not _bounded_number(volume_ul, *_VOLUME_RANGE_UL):
            raise ValidationError("volume_ul", "need one scalar volume for every channel", "use a value from 5 to 200 µL, for example volume_ul=50")
        if tip not in ("new", "reuse"):
            raise ValidationError("tip", "invalid tip mode", "use tip='new' or tip='reuse'")
        if not isinstance(dry_run, bool):
            raise ValidationError("dry_run", "need a bool", "use dry_run=True or dry_run=False")
        if self._official_ops and not self._homed:
            raise OfficialOpsError("HeadNotHomed", f"{self._asset} head has not been homed", "call home_head() first")
        channel_event_key(event_key, selected[0])
        source_label, target_label, from_wells, to_wells = _addresses(
            source, target, source_wells, targets, reservoir_id, selected, count)
        if reservoir_available_ul is not None:
            if not isinstance(source, liquid_model.Reservoir):
                raise ValidationError(
                    "reservoir_available_ul",
                    "inventory limit applies only to a reservoir source",
                    "omit reservoir_available_ul when transferring from a plate",
                )
            if not _bounded_number(reservoir_available_ul, 0.0, float("inf")):
                raise ValidationError(
                    "reservoir_available_ul",
                    "inventory must be a finite non-negative number",
                    "use a finite non-negative volume in µL, or omit reservoir_available_ul",
                )
        with self._lock:
            dirty_at_start = {c for c in selected if c in self._dirty_tips} if self._official_ops else set()
            if self._official_ops and tip == "new":
                mounted = [c for c in selected if c in self._tips]
                if mounted:
                    raise OfficialOpsError(
                        "TipsAlreadyMounted",
                        f"channels {', '.join(map(str, mounted))} already have mounted tips",
                        "use tip='reuse' with freshly loaded tips or call eject_tips() before mounting new tips",
                    )
            receipt = self._agent_receipt(volume_ul, tip, count, selected, source_label, target_label, len(to_wells))
            if dry_run:
                return TransferResult(source, target, receipt, None)
            result = self._execute(
                source, target, receipt, from_wells, to_wells, event_key,
                reservoir_available_ul=reservoir_available_ul,
                dirty_at_start=dirty_at_start,
            )
            if tip == "new":
                if count == 96:
                    self._full_tip_racks -= 1
                else:
                    self._loose_tips -= len(selected)
            if self._official_ops:
                self._dirty_tips.update(selected)
                self._carryover_events += len(dirty_at_start)
                self._elapsed_s += receipt["elapsed_s"]
            return result

    def _agent_receipt(self, volume, tip, count, channels, source_label, target_label, target_count):
        remaining = self._loose_tips + 96 * self._full_tip_racks
        used = len(channels) if tip == "new" else 0
        if tip == "reuse":
            missing = [str(channel) for channel in channels if channel not in self._tips]
            if missing:
                raise ValidationError("tip", f"channels {', '.join(missing)} have no mounted tips", "mount tips first with tip='new'")
        elif count == 96 and self._full_tip_racks == 0:
            raise ValidationError("tip", f"no full tip rack, {remaining} tips remaining", "provide a full rack of 96 tips")
        elif remaining < used:
            raise ValidationError("tip", f"need {used} tips, {remaining} remaining", f"add {used} tips or reduce the channel range")

        return {
            "volume_ul": float(volume), "channels": channels, "source": source_label, "target": target_label,
            "tip": tip, "tips_used": used, "tips_remaining": remaining - used,
            "elapsed_s": nominal_transfer_duration(volume, tip, target_count),
        }

    def _execute(self, source, target, receipt, from_wells, to_wells, event_key,
                 reservoir_available_ul=None, dirty_at_start=()):
        source_is_plate = isinstance(source, Plate)
        target_state = dict(target.wells)
        source_state = (target_state if source is target else dict(source.wells)) if source_is_plate else None
        tips = self._tips.copy()
        counts = self._aspiration_counts.copy()
        records = []
        remaining = None if reservoir_available_ul is None else float(reservoir_available_ul)
        min_film = float(MULTICHANNEL_PARAMETERS["multichannel.carryover_film_fraction"]["value"]) if self._official_ops else 0.0
        for index, destinations in enumerate(to_wells, start=1):
            knobs = liquid_model.validate_knobs({"tip": receipt["tip"] if index == 1 else "reuse"})
            for channel, from_well, to_well in zip(receipt["channels"], from_wells, destinations):
                key = channel_event_key(event_key, channel, index)
                counts[channel] = counts.get(channel, 0) + 1
                rule = self._faults.blockages.get(channel)
                blocked = False
                if rule is not None:
                    if rule.probability is None:
                        blocked = counts[channel] == rule.aspiration_number
                    else:
                        block_key = (*key, counts[channel])
                        blocked = liquid_model.rng_for(self._machine["seed"], block_key, "channel_blockage").random() < rule.probability
                fraction = rule.aspiration_fraction if blocked else 1.0
                bias = self._faults.bias_factors.get(channel, 1.0)
                previous_dest = target_state.get(to_well, _EMPTY_WELL)
                prior_tip = tips.get(channel)
                before_tip_film_ul = 0.0 if (knobs["tip"] == "new" or prior_tip is None) else float(prior_tip.film_ul)
                result = liquid_model.transfer(
                    source_state.get(from_well, _EMPTY_WELL) if source_is_plate else source,
                    previous_dest, prior_tip, receipt["volume_ul"], knobs,
                    _channel_machine(self._machine, bias, fraction, min_film_fraction=min_film),
                    well_area_mm2=target.well_area_mm2, event_key=key,
                    reservoir_available_ul=remaining, aspirate_column=True,
                )
                if source_is_plate:
                    source_state[from_well] = result.source
                entry = {
                    "channel": channel, "source_well": from_well, "target_well": to_well,
                    "aspirated_ul": result.record["aspirated_ul"], "dispensed_ul": result.record["dispensed_ul"],
                    "bias_factor": bias, "blocked": blocked, "aspiration_fraction": fraction,
                    "before_tip_film_ul": before_tip_film_ul,
                    "discarded_tip_ul": result.record["discarded_tip_ul"],
                    "discarded_tip_dye_nmol": result.record["discarded_tip_dye_nmol"],
                    "discarded_tip_components": {
                        name: values["discarded_tip"] for name, values in result.record.get("components", {}).items()
                        if values["discarded_tip"]
                    },
                }
                if self._official_ops and index == 1 and channel in dirty_at_start and prior_tip is not None:
                    entry["carryover_contaminated"] = True
                    entry["carryover_prior_film_ul"] = before_tip_film_ul
                    entry["carryover_prior_dye_nmol"] = float(prior_tip.film_dye_nmol)
                dest, tip = result.dest, result.tip
                if dest.volume_ul == 0:
                    # At zero outflow the concentration round trip can leave a
                    # solute remainder. Keep all the loaded solute in the tip film.
                    retained_dye = result.record["dye_dispensed_nmol"]
                    retained_components = {name: values["dispensed"]
                                           for name, values in result.record.get("components", {}).items()
                                           if values["dispensed"]}
                    if retained_dye or retained_components:
                        entry["zero_volume_retained_dye_nmol"] = retained_dye
                        entry["zero_volume_retained_components"] = retained_components
                        tip = replace(tip, film_dye_nmol=result.loaded_tip.film_dye_nmol,
                                      film_components=result.loaded_tip.film_components)
                        dest = replace(dest, dye_nmol=previous_dest.dye_nmol, components=previous_dest.components)
                entry["after_tip_film_ul"] = float(tip.film_ul)
                target_state[to_well], overflow = _limit_well(dest, target.well_capacity_ul)
                tips[channel] = tip
                entry.update(overflow)
                if remaining is not None:
                    drawn = result.stock_drawn_ul
                    remaining = max(0.0, remaining - drawn)
                    entry["stock_drawn_ul"] = drawn
                records.append(entry)

        updated_target = _plate_snapshot(target, target_state)
        if source is target:
            updated_source = updated_target
        elif source_is_plate:
            updated_source = _plate_snapshot(source, source_state)
        else:
            updated_source = source
        self._tips = tips
        self._aspiration_counts = counts
        evaluator_receipt = {"channels": records}
        if remaining is not None:
            evaluator_receipt["stock_drawn_ul"] = sum(entry["stock_drawn_ul"] for entry in records)
        return TransferResult(updated_source, updated_target, receipt, evaluator_receipt)
