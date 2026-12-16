"""PyLabRobot 0.2.2 reference path: tip consumption and nominal volume accounting for the 8-channel head and the 96-channel head.

Uses only the public PLR 0.2.2 interfaces and adds no error terms from the host liquid model.
"""
import asyncio
from importlib.metadata import version

if version("pylabrobot") != "0.2.2":
    raise ValueError("This simulation adapter requires pylabrobot==0.2.2")

from pylabrobot.liquid_handling import LiquidHandler, LiquidHandlerChatterboxBackend
from pylabrobot.resources import (
    Coordinate, cor_96_wellplate_360uL_Fb, hamilton_96_tiprack_300uL,
)
from pylabrobot.resources.hamilton import STARLetDeck

from labdojo.simulator.plr_devices import tracking


ROWS = "ABCDEFGH"
_CHANNELS = {"liquid_handler_8ch": 8, "liquid_handler_96": 96}
_DEFAULT_RACKS = 1


def _backend(asset):
    # num_channels selects the regular head; the 96-channel head is enabled separately by head96_installed. Both share one chatterbox backend.
    backend = LiquidHandlerChatterboxBackend(num_channels=8)
    if asset == "liquid_handler_96" and not getattr(backend, "head96_installed", False):
        try:
            backend.head96_installed = True
        except AttributeError as error:
            raise RuntimeError("PLR 0.2.2 chatterbox backend cannot enable head96_installed") from error
    return backend


def _resolve(asset, source_wells, targets, channels):
    """Return (source well names, names per target column), matching the host channel-to-row convention."""
    if asset == "liquid_handler_96":
        locations = [f"{row}{column}" for column in range(1, 13) for row in ROWS]
        return locations, [locations]
    if channels is None:
        selected = list(range(1, 9))
    elif isinstance(channels, str) and "-" in channels:
        first, last = (int(part) for part in channels.split("-"))
        selected = list(range(first, last + 1))
    elif isinstance(channels, str):
        selected = [int(part) for part in channels.split(",")]
    else:
        selected = list(channels)
    rows = [ROWS[channel - 1] for channel in selected]
    source_column = source_wells.split(":")[0][1:]
    from_wells = [f"{row}{source_column}" for row in rows]
    columns = [address.split(":")[0][1:] for address in targets.split(",")]
    to_wells = [[f"{row}{column}" for row in rows] for column in columns]
    return from_wells, to_wells


class PLRMultichannel:
    """Build a PLR LiquidHandler from the asset name; this object owns the resources."""

    def __init__(self, asset):
        if asset not in _CHANNELS:
            raise ValueError(f"unknown asset: {asset}")
        self.asset = asset
        self.count = _CHANNELS[asset]
        self.deck = STARLetDeck()
        self.handler = LiquidHandler(_backend(asset), self.deck)
        self.racks = []
        for index in range(_DEFAULT_RACKS):
            rack = hamilton_96_tiprack_300uL(name=f"tips_{index}")
            self.deck.assign_child_resource(rack, location=Coordinate(100 + 150 * index, 100, 100))
            self.racks.append(rack)
        self.source = cor_96_wellplate_360uL_Fb(name="plr_source")
        self.target = cor_96_wellplate_360uL_Fb(name="plr_target")
        self.deck.assign_child_resource(self.source, location=Coordinate(400, 100, 100))
        self.deck.assign_child_resource(self.target, location=Coordinate(550, 100, 100))
        asyncio.run(self.handler.setup())

    def _free_spots(self, count):
        spots = [spot for rack in self.racks for spot in rack.get_all_items() if spot.has_tip()]
        if len(spots) < count:
            raise ValueError("PLR tip rack exhausted")
        return spots[:count]

    def _free_rack(self):
        for rack in self.racks:
            if all(spot.has_tip() for spot in rack.get_all_items()):
                return rack
        raise ValueError("PLR 96 tip rack exhausted")

    def tips_used(self):
        """Tips taken from the PLR tip racks so far, read from the racks (not from the host's ledger)."""
        return sum(1 for rack in self.racks for spot in rack.get_all_items() if not spot.has_tip())

    def well_volumes(self, target, names):
        return {name: target.get_well(name).tracker.get_used_volume() for name in names}

    def transfer(self, source, target, *, volume_ul, tip="new", source_wells=None,
                 targets=None, channels=None):
        """Same parameters as Multichannel.transfer; returns the tips this command took and the target well volumes."""
        if tip not in ("new", "reuse"):
            raise ValueError("tip must be 'new' or 'reuse'")
        from_wells, to_wells = _resolve(self.asset, source_wells, targets, channels)
        tips_before = self.tips_used()
        with tracking():
            if self.count == 96:
                if tip == "new":
                    asyncio.run(self.handler.pick_up_tips96(self._free_rack()))
                elif not any(self.handler.head96[index].has_tip for index in range(96)):
                    raise ValueError("96 head has no mounted tips")
                asyncio.run(self.handler.aspirate96(source, volume=float(volume_ul)))
                asyncio.run(self.handler.dispense96(target, volume=float(volume_ul)))
            else:
                channels0 = [ROWS.index(name[0]) for name in from_wells]
                if tip == "new":
                    if any(self.handler.head[index].has_tip for index in channels0):
                        asyncio.run(self.handler.discard_tips(use_channels=channels0))
                    spots = self._free_spots(len(channels0))
                    asyncio.run(self.handler.pick_up_tips(spots, use_channels=channels0))
                elif any(not self.handler.head[index].has_tip for index in channels0):
                    raise ValueError("selected channels have no mounted tips")
                sources = [source.get_well(name) for name in from_wells]
                vols = [float(volume_ul)] * len(channels0)
                for destinations in to_wells:
                    asyncio.run(self.handler.aspirate(sources, vols=vols, use_channels=channels0))
                    wells = [target.get_well(name) for name in destinations]
                    asyncio.run(self.handler.dispense(wells, vols=vols, use_channels=channels0))
        touched = [name for destinations in to_wells for name in destinations]
        return {
            "tips_used": self.tips_used() - tips_before,
            "tips_used_total": self.tips_used(),
            "well_volumes": self.well_volumes(target, touched),
        }
