"""Optional multi-zone transport topology and timed carrier transfer receipt for LabWorld (P0-4).

Models cross-zone maglev / AMR carrier transit without changing existing
``LabWorld.move_carrier`` (dt = 0) semantics:
- ``ZoneTopology`` maps devices / slots to named zones, transfer docks/hotels,
  and directed or bidirectional ``TransitEdge`` durations and transit conditions.
- ``TimedTransferReceipt`` wraps the underlying ``TransferReceipt`` with transit
  timestamps, zones, transport device id, and intermediate settled events.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Any

from labdojo.simulator.sample_clock import Conditions
from labdojo.simulator.world_deadlines import SettlementEvent
from labdojo.simulator.world_slots import SlotError, SlotKey, TransferReceipt, normalize_slot


def _nonempty(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


@dataclass(frozen=True)
class TransitEdge:
    """Timed carrier transit link between two logical zones."""

    src_zone: str
    dst_zone: str
    duration_s: float
    transport_device: str = "maglev_line"
    bidirectional: bool = True
    conditions: Conditions | None = None

    def __post_init__(self) -> None:
        _nonempty(self.src_zone, name="src_zone")
        _nonempty(self.dst_zone, name="dst_zone")
        _nonempty(self.transport_device, name="transport_device")
        if (
            isinstance(self.duration_s, bool)
            or not isinstance(self.duration_s, (int, float))
            or not isfinite(self.duration_s)
            or float(self.duration_s) < 0.0
        ):
            raise ValueError(f"duration_s must be finite and >= 0, got {self.duration_s!r}")
        object.__setattr__(self, "duration_s", float(self.duration_s))
        if self.conditions is not None and not isinstance(self.conditions, Conditions):
            raise TypeError("conditions must be a Conditions instance or None")


class ZoneTopology:
    """Optional multi-zone topology attaching zones, transfer docks, and transit edges to LabWorld."""

    def __init__(
        self,
        *,
        zones: Mapping[str, Sequence[str]] = (),
        docks: Mapping[str, SlotKey | str] = (),
        transit_edges: Sequence[TransitEdge] = (),
        transit_conditions: Conditions | None = None,
    ) -> None:
        clean_zones: dict[str, tuple[str, ...]] = {}
        device_to_zone: dict[str, str] = {}
        for zname, dev_ids in dict(zones).items():
            z = _nonempty(zname, name="zone")
            if isinstance(dev_ids, (str, bytes)):
                raise TypeError(f"zones[{z!r}] must be a sequence of device ids")
            members: list[str] = []
            for did in dev_ids:
                d = _nonempty(did, name=f"zones[{z!r}] member")
                if d in device_to_zone and device_to_zone[d] != z:
                    raise ValueError(f"device {d!r} assigned to multiple zones: {device_to_zone[d]!r} and {z!r}")
                device_to_zone[d] = z
                if d not in members:
                    members.append(d)
            clean_zones[z] = tuple(members)

        clean_docks: dict[str, SlotKey] = {}
        for dname, raw_slot in dict(docks).items():
            k = _nonempty(dname, name="dock")
            clean_docks[k] = normalize_slot(raw_slot)

        clean_edges: list[TransitEdge] = []
        for edge in transit_edges:
            if not isinstance(edge, TransitEdge):
                raise TypeError(f"transit_edges entries must be TransitEdge, got {type(edge).__name__}")
            clean_edges.append(edge)

        if transit_conditions is not None and not isinstance(transit_conditions, Conditions):
            raise TypeError("transit_conditions must be a Conditions instance or None")

        self._zones: Mapping[str, tuple[str, ...]] = MappingProxyType(clean_zones)
        self._device_to_zone: Mapping[str, str] = MappingProxyType(device_to_zone)
        self._docks: Mapping[str, SlotKey] = MappingProxyType(clean_docks)
        self._edges: tuple[TransitEdge, ...] = tuple(clean_edges)
        self._transit_conditions: Conditions | None = transit_conditions

    @property
    def zones(self) -> Mapping[str, tuple[str, ...]]:
        return self._zones

    @property
    def docks(self) -> Mapping[str, SlotKey]:
        return self._docks

    @property
    def transit_edges(self) -> tuple[TransitEdge, ...]:
        return self._edges

    @property
    def transit_conditions(self) -> Conditions | None:
        return self._transit_conditions

    def zone_of_device(self, device_id: str) -> str | None:
        return self._device_to_zone.get(device_id)

    def zone_of_slot(self, slot: SlotKey) -> str | None:
        return self._device_to_zone.get(slot[0])

    def find_edge(
        self,
        src_zone: str,
        dst_zone: str,
        *,
        transport_id: str | None = None,
    ) -> TransitEdge | None:
        for edge in self._edges:
            if transport_id is not None and edge.transport_device != transport_id:
                continue
            if edge.src_zone == src_zone and edge.dst_zone == dst_zone:
                return edge
            if edge.bidirectional and edge.src_zone == dst_zone and edge.dst_zone == src_zone:
                return edge
        if transport_id is not None:
            # Fallback to any edge connecting the two zones if transport_id is an alias.
            for edge in self._edges:
                if edge.src_zone == src_zone and edge.dst_zone == dst_zone:
                    return edge
                if edge.bidirectional and edge.src_zone == dst_zone and edge.dst_zone == src_zone:
                    return edge
        return None

    def resolve_transit(
        self,
        src_slot: SlotKey,
        dst_slot: SlotKey,
        *,
        transport_id: str | None = None,
        duration_s: float | None = None,
        transit_conditions: Conditions | None = None,
    ) -> tuple[float, str | None, str | None, Conditions | None]:
        src_zone = self.zone_of_slot(src_slot)
        dst_zone = self.zone_of_slot(dst_slot)
        edge = (
            self.find_edge(src_zone, dst_zone, transport_id=transport_id)
            if (src_zone is not None and dst_zone is not None)
            else None
        )
        cond = (
            transit_conditions
            if transit_conditions is not None
            else (edge.conditions if edge is not None and edge.conditions is not None else self._transit_conditions)
        )
        if duration_s is not None:
            if (
                isinstance(duration_s, bool)
                or not isinstance(duration_s, (int, float))
                or not isfinite(duration_s)
                or float(duration_s) < 0.0
            ):
                raise ValueError(f"duration_s must be finite and >= 0, got {duration_s!r}")
            return float(duration_s), src_zone, dst_zone, cond
        if edge is not None:
            return edge.duration_s, src_zone, dst_zone, cond
        if src_zone is not None and dst_zone is not None and src_zone == dst_zone:
            return 0.0, src_zone, dst_zone, cond
        raise SlotError(
            "CommandRejected",
            f"No transit edge connects {src_slot} (zone={src_zone!r}) to {dst_slot} (zone={dst_zone!r})",
            "register a TransitEdge in ZoneTopology or pass an explicit duration_s",
        )

    def inspect(self) -> dict[str, Any]:
        return {
            "zones": {z: list(devs) for z, devs in sorted(self._zones.items())},
            "docks": {k: list(v) for k, v in sorted(self._docks.items())},
            "transit_edges": [
                {
                    "src_zone": e.src_zone,
                    "dst_zone": e.dst_zone,
                    "duration_s": e.duration_s,
                    "transport_device": e.transport_device,
                    "bidirectional": e.bidirectional,
                }
                for e in self._edges
            ],
        }


@dataclass(frozen=True)
class TimedTransferReceipt:
    """Result of ``LabWorld.move_carrier_timed`` wrapping the committed ``TransferReceipt``."""

    receipt: TransferReceipt
    transport_id: str
    started_s: float
    arrived_s: float
    duration_s: float
    source_zone: str | None
    target_zone: str | None
    settled_during_transit: tuple[SettlementEvent, ...] = ()

    @property
    def carrier_id(self) -> str:
        return self.receipt.carrier_id

    @property
    def source_slot(self) -> SlotKey:
        return self.receipt.source_slot

    @property
    def target_slot(self) -> SlotKey:
        return self.receipt.target_slot

    @property
    def confirmed_slot(self) -> SlotKey | None:
        return self.receipt.confirmed_slot

    def inspect(self) -> dict[str, Any]:
        return {
            "carrier_id": self.receipt.carrier_id,
            "transfer_id": self.receipt.transfer_id,
            "source_slot": list(self.receipt.source_slot),
            "target_slot": list(self.receipt.target_slot),
            "confirmed_slot": list(self.receipt.confirmed_slot) if self.receipt.confirmed_slot is not None else None,
            "transport_id": self.transport_id,
            "source_zone": self.source_zone,
            "target_zone": self.target_zone,
            "started_s": self.started_s,
            "arrived_s": self.arrived_s,
            "duration_s": self.duration_s,
            "settled_during_transit_count": len(self.settled_during_transit),
        }

    def truth(self) -> dict[str, Any]:
        return self.inspect()


__all__ = [
    "TimedTransferReceipt",
    "TransitEdge",
    "ZoneTopology",
]
