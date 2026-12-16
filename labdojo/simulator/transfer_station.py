"""Opt-in inert labware handling. All samples remain in the caller's LabWorld."""

from copy import deepcopy
from dataclasses import asdict, replace
from types import MappingProxyType

from . import lineage, sample_state
from .lab_world import CarrierDescriptor, LabWorld, SlotCapability, SlotDevice
from .labware import Carrier, CarrierFormat, RackCarrier, Well, carrier_format
from .physchem.constants import EXCIPIENT, SOLIDS
from .physchem.thermodynamics import solid_mass_mg


# Keep the legacy labware registry immutable. A rack seat describes its removable
# insert. Its capacity is the insert's nominal volume, never a powder mass.
def _rack(name, rows, columns, child):
    return CarrierFormat(
        name=name, category="rack", rows=rows, columns=columns,
        well_names=tuple(f"{r}{i:02}" for r in "AB"[:rows] for i in range(1, columns + 1)),
        well_capacity_ul=carrier_format(child).well_capacity_ul, well_area_mm2=None,
        description=f"SBS transport rack for {child}",
    )


RACK_INSERTS = MappingProxyType({
    "sbs_capillary_rack": ("mp_capillary",),
    "sbs_xrd_rack": ("xrd_holder",),
    "sbs_pan_tray": ("tga_pan", "tzero_hermetic_pan", "dvs_pan"),
    "sbs_vial_rack_48": ("vial_2ml",),
    "sbs_tube_rack_24": ("screw_cap_tube",),
})
LIQUID = ("microplate_96", "vial_2ml", "tzero_hermetic_pan")
POWDER = ("tga_pan", "mp_capillary", "xrd_holder")
FORMATS = MappingProxyType({
    **{name: carrier_format(name) for name in (
        *LIQUID, *POWDER, "stock_vial", "dvs_pan", "screw_cap_tube",
        "sbs_vial_rack_48", "sbs_tube_rack_24", "sbs_pan_tray",
    )},
    "sbs_capillary_rack": _rack("sbs_capillary_rack", 2, 6, "mp_capillary"),
    "sbs_xrd_rack": _rack("sbs_xrd_rack", 1, 2, "xrd_holder"),
})


def make_carrier(name, fmt):
    """Use exact insert IDs, including for legacy types with a generic footprint."""
    spec = FORMATS[fmt]
    if fmt in RACK_INSERTS:
        return RackCarrier.from_format(name, spec, accepted_child_formats=RACK_INSERTS[fmt])
    return Carrier.from_format(name, spec)


class SixSeatCart(SlotDevice):
    """Six fixtures. World slots own every insert so clock and custody stay unique.

    The rack is fixed hardware for the run, never a second owner of an insert.
    A plate occupies its seat directly. Other seats expose one slot per insert.
    """

    def __init__(self, layout, device_id="cart"):
        if len(layout) != 6:
            raise ValueError("six cart fixtures required")
        slots = []
        for i, fmt in enumerate(layout):
            if fmt == "microplate_96":
                slots.append(SlotCapability(f"onboard{i}", (fmt,)))
            elif fmt in RACK_INSERTS:
                slots.extend(SlotCapability(f"onboard{i}.{well}", RACK_INSERTS[fmt])
                             for well in FORMATS[fmt].well_names)
            else:
                raise ValueError(f"invalid cart fixture {fmt!r}")
        super().__init__(device_id, slots, public_meta={"fixtures": list(layout)})


MATERIALS_CART = ("sbs_pan_tray", "sbs_xrd_rack", "sbs_vial_rack_48",
                  "sbs_pan_tray", "sbs_capillary_rack", "sbs_xrd_rack")
WATER_CART = ("sbs_vial_rack_48", "sbs_vial_rack_48", "sbs_tube_rack_24",
              "sbs_vial_rack_48", "sbs_tube_rack_24", "sbs_vial_rack_48")


class TransferStation(SlotDevice):
    """Host-only, single input and output. Do not project rejection reasons to agents.

    Expose only successful nominal receipts from the fixed inert example. A
    command interface for hidden tasks would require public inventory guards.
    """

    def __init__(self, world: LabWorld, *, max_mass_mg, device_id="transfer"):
        if world.lineage_mode != "internal":
            raise ValueError("transfer requires internal host lineage")
        # Per-task limit supplied by the caller. No density or physical fill is inferred.
        limits = dict(max_mass_mg)
        if not limits or any(f not in POWDER or not _positive(v) for f, v in limits.items()):
            raise ValueError("expected positive powder limits for supported targets")
        super().__init__(device_id, (
            SlotCapability("input", ("microplate_96", "vial_2ml", "stock_vial")),
            SlotCapability("output", (*LIQUID, *limits)),
        ))
        self.world = world
        self.limits = MappingProxyType(limits)
        world.register_device(self.id, self)

    def portion_to(self, target_id, fmt, destination, **settings):
        """Portion and stow together. A rejected destination leaves no child behind."""
        with self.world.transaction():
            receipt = self.portion(target_id, fmt, **settings)
            self.world.move_carrier(target_id, destination)
            return {**receipt, "stored_at": list(self.world.carrier_location(target_id))}

    def portion(self, target_id, fmt, *, source_well="A1", volume_ul=None, mass_mg=None, target_well="A1"):
        world = self.world
        if world.get_device(self.id) is not self:
            raise ValueError("transfer station is no longer registered")
        if world.carrier_at(self.id, "output") is not None:
            raise ValueError("clear the transfer output first")
        src = world.carrier_at(self.id, "input")
        if src is None or src.sealed or src.plate.lidded:
            raise ValueError("dock an open source before portioning")
        if not isinstance(target_id, str) or not target_id.strip():
            raise ValueError("a target ID is required")
        if (mass_mg is None) == (volume_ul is None):
            raise ValueError("choose one of volume_ul and mass_mg")
        dst = (self.id, "output")
        if volume_ul is not None:
            if src.format not in ("microplate_96", "vial_2ml") or fmt not in LIQUID:
                raise ValueError("unsupported liquid route")
            with world.transaction():
                result = world.aliquot(src.id, source_well, volume_ul, fmt, dst, target_id=target_id,
                                       target_well=target_well, instrument=self.id)
                if result.short_draw:
                    raise ValueError("incomplete portion")
                return result.inspect()

        if (src.format != "stock_vial" or source_well != "A1" or target_well != "A1"
                or fmt not in self.limits or not _positive(mass_mg) or mass_mg > self.limits[fmt]):
            raise ValueError("unsupported powder route or mass outside the task limit")
        log = world.lineage
        with world.transaction():
            self.check_unload("input", CarrierDescriptor.from_carrier(src))
            new = make_carrier(target_id, fmt)
            new.plate.wells["A1"] = Well(0., 0.)
            world.register_carrier(new, dst)
            before = world.clock.settle_wells(src.plate, ("A1",))["A1"]
            total = solid_mass_mg(before)
            if (before.volume_ul or before.dye_nmol or not set(before.components).issubset(SOLIDS)
                    or not 0 < mass_mg <= total):
                raise ValueError("cannot dispense this powder portion")
            kept, taken = sample_state.split(before.components, mass_mg / total)
            if not taken:
                raise ValueError("portion below numeric resolution")
            parent = lineage.held(log, src.id, "A1", before, time_s=world.time_s,
                                  instrument=self.id, visible=log.agent_view)
            child = log.new_node([parent], visible=log.agent_view)
            event = log.record("aliquot", instrument=self.id, time_s=world.time_s,
                               inputs=[(parent, 0.)], outputs=[(child, (target_id, "A1"), 0.)],
                               params={"mass_mg": mass_mg, "format": fmt})
            if not kept:
                log.clear(src.id, "A1")
            src.plate.wells["A1"] = lineage.tag(replace(before, components=kept), parent if kept else "")
            # A powder portion carries bulk material and its temperature, never source walls.
            empty = world.clock.settle_wells(new.plate, ("A1",))["A1"]
            portion = replace(empty, components=taken, temperature_c=before.temperature_c)
            new.plate.wells["A1"] = lineage.tag(portion, child)
            for carrier in (src, new):
                world.clock.commit_settlements(carrier.plate)
            if kept:
                lineage.record_well_component_receipts(log, event.seq, parent, "source", src.plate.wells["A1"])
            for role in ("target", "transferred"):
                lineage.record_well_component_receipts(log, event.seq, child, role, new.plate.wells["A1"])
            receipt = dict(ok=True, op="aliquot", status="completed", instrument=self.id,
                           time_s=world.time_s, time_us=world.time_us, source=[src.id, "A1"],
                           target=[target_id, "A1"], target_format=fmt, set_mass_mg=mass_mg)
            # Both lists are covered by world.transaction(), including a later stow failure.
            world._public_receipts.append(deepcopy(receipt))
            world._host_transactions.append(dict(
                deepcopy(receipt), event_seq=event.seq, source_sample_id=parent, target_sample_id=child,
                component_receipts=[asdict(c) for c in log.component_receipts(event_seq=event.seq)],
            ))
            return receipt


def _positive(n):
    return type(n) in (int, float) and 0 < n < float("inf")


def example():
    """Two independent inert inputs, five actual receipts under one clock."""
    world = LabWorld(world_id="inert-portions", lineage="internal",
                     slots=[("bench", "plate")])
    cart = SixSeatCart(MATERIALS_CART)
    world.register_device(cart.id, cart)
    seats = {"vial": "onboard2.A1", "pan": "onboard0.A1", "tga_pan": "onboard3.A1",
             "mp_capillary": "onboard4.A01", "xrd_holder": "onboard1.A01"}

    station = TransferStation(world, max_mass_mg={"tga_pan": 10, "mp_capillary": 3, "xrd_holder": 20})
    plate = Carrier.from_format("plate", "microplate_96", wells={"A1": Well(128., 16.)})
    world.register_carrier(plate, (station.id, "input"))
    receipts = []
    for name, fmt, volume in (("vial", "vial_2ml", 32), ("pan", "tzero_hermetic_pan", 16)):
        receipts.append(station.portion_to(name, fmt, (cart.id, seats[name]), volume_ul=volume))
    world.move_carrier("plate", ("bench", "plate"))
    stock = Carrier.from_format("powder", "stock_vial", seal="none")
    stock.plate.wells["A1"] = Well(0., 0., components={EXCIPIENT: 100.})
    world.register_carrier(stock, (station.id, "input"))
    for fmt, mass in (("tga_pan", 8), ("mp_capillary", 2), ("xrd_holder", 12)):
        receipts.append(station.portion_to(fmt, fmt, (cart.id, seats[fmt]), mass_mg=mass))
    return world, receipts


def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Run an isolated inert transfer station and six-seat cart.")
    parser.add_argument("--formats", action="store_true", help="list transfer formats and accepted inserts")
    if parser.parse_args().formats:
        data = {name: {"category": spec.category, "positions": spec.well_count,
                       "inserts": list(RACK_INSERTS.get(name, ()))}
                for name, spec in FORMATS.items()}
    else:
        data = example()[1]
    print(json.dumps(data, indent=2, allow_nan=False))
    return 0
