"""Sample lineage, light version (docs/design/sample_lineage_plan.md).

Every sample is a node with an internal ID and the list of its parents (edges); an append-only event log records
what happened to which sample (operation, time, instrument, volumes, the agent's own command parameters). The log
does not recompute compositions and does not apportion a merged sample to its sources.

Off by default. A workcell carries a ``LineageLog`` only when its task spec declares ``lineage = true``
(``enable``; the agent then sees the notebook) or its plugin sets ``LINEAGE = "internal"`` (an evaluator-only log:
rna_relative_expression reads its provenance from it, the agent view and the report stay as they were); every hook
asks ``active(owner)`` first and returns at once without one, so tasks without lineage keep their outputs byte for
byte. ``Well.sample_id`` stays the empty string then, which is left out of
the hash, the repr and the pickle.

Two views (``redact``):

    evaluator  internal IDs ("{namespace}.s{n}", the namespace names task, seed and version), actual
               volumes, containers and parameters: the lineage truth.
    agent      opaque labels only: the name the agent gave a sample, or "tube-N" in the creation order of the
               samples the agent can see (waste and bound forms are not counted), the parents' labels, the
               operation, instrument, container, the commanded (set) volume, the time and the parameters of
               the agent's own command. No internal ID, seed, actual volume or composition.

Nodes are made when the identity of the contents changes (aliquot, merge, transform, purification product,
fraction); moving, holding, heating and freezer storage only add events.
"""

from copy import deepcopy
from dataclasses import dataclass, field, replace
from math import isfinite
import re

OPS = ("origin", "transfer", "aliquot", "merge", "purify", "fractionate", "transform", "consume", "store",
       "retrieve", "hold")
ORIGINS = ("stock", "cells", "station", "plate")
SAMPLE_ID = re.compile(r"^[a-z0-9_.-]+\.s[0-9]+$")
# A log's ID space: task, seed, version and owner (namespace()); the owner has no dot, so owns() and held() can tell
# two logs apart by their prefix.
NAMESPACE = re.compile(r"^[a-z0-9_-]+\.-?[0-9]+\.v[0-9]+\.[a-z0-9_-]+$")
OWNER = re.compile(r"^[a-z0-9_-]+$")
TUBE_LABEL = re.compile(r"^tube-[1-9][0-9]*$")


class LineageQueryError(Exception):
    """Base error for cross-owner lineage validation and read-only queries."""


class MissingSampleError(LineageQueryError, KeyError):
    """A queried or referenced sample ID, owner or location does not exist."""


class DuplicateSampleError(LineageQueryError, ValueError):
    """A namespace, owner alias or sample ID is duplicated across sessions."""


class LineageCycleError(LineageQueryError, ValueError):
    """A cycle was encountered while following local parents or external edges."""


class UnregisteredSessionError(LineageQueryError, ValueError):
    """A session or external reference does not belong to a registered LineageLog."""


@dataclass(frozen=True)
class ComponentReceipt:
    """Evaluator-only per-component ledger entry linked to a lineage event and full sample ID."""

    event_seq: int
    sample_id: str
    role: str
    component: str
    unit: str
    amount: float
    properties: tuple = ()


def _frozen_value(key, value):
    if isinstance(value, dict):
        return tuple((name, _frozen_value(name, item)) for name, item in sorted(value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_frozen_value(key, item) for item in value)
    if not isinstance(value, (str, int, float, bool, type(None))):
        raise ValueError(f"lineage parameter {key!r} must hold public scalars")
    return value


def _thawed(value):
    if isinstance(value, tuple) and value and all(isinstance(item, tuple) and len(item) == 2
                                                  and isinstance(item[0], str) for item in value):
        return {name: _thawed(item) for name, item in value}
    if isinstance(value, tuple):
        return [_thawed(item) for item in value]
    return value


def _frozen_params(params):
    """dict -> sorted tuple of (key, value) pairs (nested dicts and lists frozen to tuples): the parameters of
    the agent's own command, which the agent already knows."""
    return tuple((key, _frozen_value(key, value)) for key, value in sorted((params or {}).items())
                 if isinstance(key, str))


@dataclass(frozen=True)
class SampleNode:
    id: str
    parents: tuple
    created_seq: int
    origin: str = ""  # stock, cells, station or plate for a root node; empty for a derived one
    label: str = ""   # agent label; empty for a node the agent cannot see (waste, bound forms)
    external: str = ""  # for a root node: the node of another owner's log the contents came from (evaluator only)


@dataclass(frozen=True)
class LineageEvent:
    seq: int
    time_s: float
    op: str
    instrument: str
    inputs: tuple   # ((sample_id, actual volume taken in uL), ...)
    outputs: tuple  # ((sample_id, container, actual volume in uL), ...), one row per output vessel
    params: tuple = ()  # ((key, value), ...): parameters of the agent's own command (public)
    set_volume_ul: float | None = None  # the commanded volume (public); None where the agent set none
    loss_ul: float = 0.0  # volume that leaves the record (evaporation, dead volume) besides the outputs

    def param(self, name, default=None):
        return dict(self.params).get(name, default)


@dataclass
class LineageLog:
    """Nodes, edges and the append-only event log of one session. Owned by the workcell (or session)."""

    namespace: str
    # False: an evaluator-only log (a task that reads provenance from it without showing the agent a notebook).
    agent_view: bool = True
    _nodes: dict = field(default_factory=dict)
    _events: list = field(default_factory=list)
    _locations: dict = field(default_factory=dict)  # (container, position) -> sample_id
    _visible: int = 0  # agent-visible nodes made so far (tube numbering)
    _serial: int = 0  # nodes ever made: IDs are never reused, not even after a rollback
    pending: object = None  # checkpoint of a command not yet written back to the samples (rolled back if it never is)
    _exact_location_fields: bool = field(default=False, repr=False)
    _host_receipts: bool = field(default=False, repr=False)
    _location_history: dict = field(default_factory=dict, repr=False)
    _sample_locations: dict = field(default_factory=dict, repr=False)
    _component_receipts: list = field(default_factory=list, repr=False)
    _registry: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if not isinstance(self.namespace, str) or not NAMESPACE.fullmatch(self.namespace):
            raise ValueError("a lineage namespace is task.seed.vN.owner (lineage.namespace); the task and owner use "
                             "lower-case letters, digits, '_' or '-'")

    # ---------------------------------------------------------------- read access (immutable views)

    @property
    def events(self):
        return tuple(self._events)

    @property
    def nodes(self):
        return dict(self._nodes)

    def node(self, sample_id):
        return self._nodes[sample_id]

    def label(self, sample_id):
        return self._nodes[sample_id].label

    def at(self, container, position):
        """The sample currently held at a container position, or ''."""
        return self._locations.get((container, position), "")

    def location_history(self, container, position):
        """Chronological sample IDs recorded at an exact (container, position) pair."""
        entries = self._location_history.get((str(container), str(position)), ())
        return tuple(dict.fromkeys(sample_id for _, sample_id in entries))

    def component_receipts(self, *, event_seq=None, sample_id=None, role=None):
        """Read-only view of internal per-component receipts."""
        return tuple(
            receipt for receipt in self._component_receipts
            if (event_seq is None or receipt.event_seq == event_seq)
            and (sample_id is None or receipt.sample_id == sample_id)
            and (role is None or receipt.role == role)
        )

    def ancestors(self, sample_id):
        """Every node reachable through parents (the node itself excluded)."""
        seen, stack = set(), list(self._nodes[sample_id].parents)
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(self._nodes[current].parents)
        return seen

    # ---------------------------------------------------------------- writing

    def new_node(self, parents=(), *, origin="", label=None, visible=True, external=""):
        """Create a node. ``label``: the agent's own name for it; None numbers a visible node tube-N.
        ``external``: for a root node, the ID of the node of another owner's log the contents came from."""
        parents = tuple(parents)
        if origin and origin not in ORIGINS:
            raise ValueError(f"unknown lineage origin {origin!r}")
        if not origin and not parents:
            raise ValueError("a derived node needs parents")
        missing = [parent for parent in parents if parent not in self._nodes]
        if missing:
            raise ValueError(f"unknown parent samples {missing}")
        if external:
            if not origin or not SAMPLE_ID.fullmatch(external) or self.owns(external):
                raise ValueError("external names a node of another log, on a root node")
            if self._registry is not None:
                self._registry.validate_external(external, receiver_log=self)
        self._serial += 1
        sample_id = f"{self.namespace}.s{self._serial}"
        if visible:
            if label is None:
                self._visible += 1
                label = f"tube-{self._visible}"
            elif not isinstance(label, str) or not label or SAMPLE_ID.fullmatch(label):
                raise ValueError("an agent label must be a non-empty name that is not an internal ID")
        else:
            label = ""
        self._nodes[sample_id] = SampleNode(sample_id, parents, len(self._events), origin, label, external)
        return sample_id

    def owns(self, sample_id):
        """Whether ``sample_id`` is a live node of this log (its namespace, and not rolled back)."""
        return isinstance(sample_id, str) and sample_id.startswith(self.namespace + ".s") and sample_id in self._nodes

    def record(self, op, *, instrument, time_s, inputs=(), outputs=(), params=None, set_volume_ul=None,
               loss_ul=0.0):
        """Append one event; outputs place their samples at (container, position)."""
        if op not in OPS:
            raise ValueError(f"unknown lineage operation {op!r}")
        inputs = tuple((sample_id, float(volume)) for sample_id, volume in inputs)
        rows, locations, recorded_locations = [], {}, []
        for sample_id, container, volume in outputs:
            if isinstance(container, tuple):
                location = (str(container[0]), str(container[1]))
                display = ":".join(location)
            else:
                location = None
                display = str(container)
            if location is not None and self._exact_location_fields:
                locations[location] = sample_id
                recorded_locations.append((sample_id, location))
            elif not self._exact_location_fields and ":" in display:
                locations[tuple(display.split(":", 1))] = sample_id
            rows.append((sample_id, display, float(volume)))
        for sample_id in [row[0] for row in inputs] + [row[0] for row in rows]:
            if sample_id not in self._nodes:
                raise ValueError(f"unknown sample {sample_id!r} in a lineage event")
        event = LineageEvent(len(self._events) + 1, float(time_s), op, str(instrument), inputs, tuple(rows),
                             _frozen_params(params), None if set_volume_ul is None else float(set_volume_ul),
                             float(loss_ul))
        self._events.append(event)
        self._locations.update(locations)
        if self._exact_location_fields:
            for sample_id, location in recorded_locations:
                self._sample_locations[sample_id] = location
                history = self._location_history.setdefault(location, [])
                if not history or history[-1] != (event.seq, sample_id):
                    history.append((event.seq, sample_id))
        return event

    def record_component_receipt(self, event_seq, sample_id, role, component, unit, amount, properties=None):
        """Record one internal per-component receipt bound to a committed event and full sample ID."""
        from labdojo.simulator import sample_state

        if type(event_seq) is not int or not 1 <= event_seq <= len(self._events):
            raise ValueError(f"unknown lineage event seq {event_seq!r}")
        if not self.owns(sample_id):
            raise ValueError(f"component receipt requires a live sample_id owned by {self.namespace!r}: {sample_id!r}")
        ctype = sample_state.component_type(component)
        if unit != ctype.unit:
            raise ValueError(f"component {component!r} requires unit {ctype.unit!r}, got {unit!r}")
        value = float(amount)
        if not isfinite(value) or value < 0.0:
            raise ValueError(f"component receipt amount must be non-negative and finite: {amount!r}")
        props = tuple(sorted((str(k), float(v)) for k, v in dict(properties or {}).items()))
        receipt = ComponentReceipt(event_seq, sample_id, str(role), str(component), ctype.unit, value, props)
        self._component_receipts.append(receipt)
        return receipt

    def checkpoint(self):
        """State to roll back to when a command is rejected (a rejected command never happened)."""
        return (
            len(self._nodes),
            len(self._events),
            dict(self._locations),
            self._visible,
            {loc: list(entries) for loc, entries in self._location_history.items()},
            dict(self._sample_locations),
            list(self._component_receipts),
        )

    def rollback(self, mark):
        nodes, events, locations, visible, loc_history, sample_locs, receipts = mark
        for sample_id in list(self._nodes)[nodes:]:
            del self._nodes[sample_id]
        del self._events[events:]
        self._locations = dict(locations)
        self._visible = visible
        self._location_history = {loc: list(entries) for loc, entries in loc_history.items()}
        self._sample_locations = dict(sample_locs)
        self._component_receipts = list(receipts)

    def place(self, sample_id, container, position):
        loc = (str(container), str(position)) if self._exact_location_fields else (container, position)
        self._locations[loc] = sample_id
        if self._exact_location_fields:
            self._sample_locations[sample_id] = loc
            history = self._location_history.setdefault(loc, [])
            if not history or history[-1][1] != sample_id:
                history.append((len(self._events), sample_id))

    def clear(self, container, position):
        self._locations.pop((container, position), None)
        if self._exact_location_fields:
            self._locations.pop((str(container), str(position)), None)

    # ---------------------------------------------------------------- views

    def redact(self, event, view):
        """One event as a view sees it: the full record (evaluator) or notebook rows (agent)."""
        if view == "evaluator":
            return {"seq": event.seq, "time_s": event.time_s, "op": event.op, "instrument": event.instrument,
                    "inputs": [list(row) for row in event.inputs], "outputs": [list(row) for row in event.outputs],
                    "params": {key: _thawed(value) for key, value in event.params}, "set_volume_ul": event.set_volume_ul, "loss_ul": event.loss_ul}
        if view != "agent":
            raise ValueError("view must be 'agent' or 'evaluator'")
        rows = []
        visible = [(sample_id, container) for sample_id, container, _ in event.outputs if self.label(sample_id)]
        if not visible:  # consume, store, retrieve: the event is about the samples it takes in
            visible = [(sample_id, "") for sample_id, _ in event.inputs if self.label(sample_id)]
            parents = lambda sample_id: []  # noqa: E731
        else:
            parents = lambda sample_id: [self.label(parent) for parent in self.node(sample_id).parents  # noqa: E731
                                         if self.label(parent)]
        for sample_id, container in visible:
            rows.append({"label": self.label(sample_id), "parents": parents(sample_id), "op": event.op,
                         "instrument": event.instrument, "container": container,
                         "set_volume_ul": event.set_volume_ul, "time_s": event.time_s,
                         "params": {key: _thawed(value) for key, value in event.params}})
        return rows

    def notebook(self):
        """The agent's lab notebook: the redacted event log, in order."""
        return [row for event in self._events for row in self.redact(event, "agent")]

    def truth(self):
        """Evaluator view (surface lineage_truth)."""
        return {"namespace": self.namespace,
                "events": [self.redact(event, "evaluator") for event in self._events],
                "samples": {sample_id: {"parents": list(node.parents), "origin": node.origin, "label": node.label,
                                        **({"external": node.external} if node.external else {})}
                            for sample_id, node in self._nodes.items()}}


# ---------------------------------------------------------------- owner helpers (hooks)

def active(owner):
    """The owner's LineageLog, or None when lineage is off (every hook returns at once then)."""
    return getattr(owner, "lineage", None)


def enable(owner, namespace, *, agent_view=True, exact_locations=False, host_receipts=False):
    """Give ``owner`` a log. Refused when the owner reports devices that would change samples without lineage
    records (``lineage_gaps``), so a log is never silently incomplete."""
    gaps = owner.lineage_gaps() if hasattr(owner, "lineage_gaps") else []
    if gaps:
        raise ValueError(f"Sample lineage does not cover these devices yet: {', '.join(gaps)}")
    owner.lineage = LineageLog(
        namespace,
        agent_view=agent_view,
        _exact_location_fields=bool(exact_locations),
        _host_receipts=bool(host_receipts),
    )
    return owner.lineage


def enable_multichannel(owner, namespace, *, agent_view=True, exact_locations=False, host_receipts=False):
    """Enable a LineageLog on a single-plate or multi-plate workcell driven by multichannel heads.

    Keeps ``enable()`` rejecting ``"extra plates"`` on plain single-channel workcells without touching frozen
    ``run_workcell.py``. Any other lineage gap is still refused, and multi-plate opt-in requires at least one
    ``liquid_handler_8ch`` or ``liquid_handler_96`` device in the workcell.
    """
    gaps = list(owner.lineage_gaps()) if hasattr(owner, "lineage_gaps") else []
    extra_gaps = [gap for gap in gaps if gap != "extra plates"]
    if extra_gaps:
        raise ValueError(f"Sample lineage does not cover these devices yet: {', '.join(extra_gaps)}")
    if "extra plates" in gaps:
        devices = getattr(owner, "devices", {})
        assets = {instance.get("asset") for instance in devices.values() if isinstance(instance, dict)}
        if not (assets & {"liquid_handler_8ch", "liquid_handler_96"}):
            raise ValueError("Sample lineage does not cover these devices yet: extra plates")
    owner.lineage = LineageLog(
        namespace,
        agent_view=agent_view,
        _exact_location_fields=bool(exact_locations),
        _host_receipts=bool(host_receipts),
    )
    return owner.lineage


def enable_single_channel_multi_plate(owner, namespace, *, agent_view=True, exact_locations=False, host_receipts=False):
    """Enable a LineageLog on a single-plate or multi-plate workcell with opt-in Flex multi-plate transfer.

    Keeps ``enable()`` rejecting ``"extra plates"`` by default without touching frozen ``run_workcell.py``.
    Any other lineage gap is still refused, and multi-plate opt-in requires at least one ``liquid_handler``
    device declared with ``multi_plate_transfer = true`` on the workcell.
    """
    gaps = list(owner.lineage_gaps()) if hasattr(owner, "lineage_gaps") else []
    extra_gaps = [gap for gap in gaps if gap != "extra plates"]
    if extra_gaps:
        raise ValueError(f"Sample lineage does not cover these devices yet: {', '.join(extra_gaps)}")
    if "extra plates" in gaps:
        devices = getattr(owner, "devices", {})
        enabled = getattr(owner, "multi_plate_transfer_devices", ())
        valid = [
            dev for dev in enabled
            if isinstance(devices.get(dev), dict) and devices[dev].get("asset") == "liquid_handler"
        ]
        if not valid:
            raise ValueError("Sample lineage does not cover these devices yet: extra plates")
    owner.lineage = LineageLog(
        namespace,
        agent_view=agent_view,
        _exact_location_fields=bool(exact_locations),
        _host_receipts=bool(host_receipts),
    )
    return owner.lineage


def enable_workcell_multi_plate(owner, namespace, *, agent_view=True, exact_locations=False, host_receipts=False):
    """Unified multi-plate lineage entry for workcells with opt-in 1ch Flex, 8ch/96ch heads, or both.

    Keeps ``enable()`` rejecting ``"extra plates"`` by default without touching frozen ``run_workcell.py``.
    Any other lineage gap is still refused, and multi-plate opt-in requires at least one multi-plate-capable
    pipetting head (``liquid_handler_8ch``, ``liquid_handler_96``, or a ``liquid_handler`` declared with
    ``multi_plate_transfer = true``).
    """
    gaps = list(owner.lineage_gaps()) if hasattr(owner, "lineage_gaps") else []
    extra_gaps = [gap for gap in gaps if gap != "extra plates"]
    if extra_gaps:
        raise ValueError(f"Sample lineage does not cover these devices yet: {', '.join(extra_gaps)}")
    if "extra plates" in gaps:
        devices = getattr(owner, "devices", {})
        assets = {instance.get("asset") for instance in devices.values() if isinstance(instance, dict)}
        has_multichannel = bool(assets & {"liquid_handler_8ch", "liquid_handler_96"})
        enabled_1ch = getattr(owner, "multi_plate_transfer_devices", ())
        has_1ch_mp = any(
            isinstance(devices.get(dev), dict) and devices[dev].get("asset") == "liquid_handler"
            for dev in enabled_1ch
        )
        if not (has_multichannel or has_1ch_mp):
            raise ValueError("Sample lineage does not cover these devices yet: extra plates")
    owner.lineage = LineageLog(
        namespace,
        agent_view=agent_view,
        _exact_location_fields=bool(exact_locations),
        _host_receipts=bool(host_receipts),
    )
    return owner.lineage


def enable_host_lineage(owner, namespace, *, agent_view=False, registry=None):
    """Explicitly opt ``owner`` into host-side exact locations and internal per-component receipts."""
    log = enable(owner, namespace, agent_view=agent_view, exact_locations=True, host_receipts=True)
    if _owner_kind(owner) == "analytical":
        for device in owner.devices.values():
            device.lineage = log
    if registry is not None:
        registry.register(owner)
    return log


def shown(owner):
    """The log whose notebook the agent sees (a lineage task), or None (no log, or an evaluator-only one)."""
    log = active(owner)
    return log if log is not None and log.agent_view else None


def namespace(task, seed, version, owner):
    """The ID space of one log: task, seed, version and the owner (workcell, a device cell), so two logs of one
    session never share IDs. The owner is required: several logs must use different owners, and two logs of the
    same owner cannot hand samples to each other."""
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise ValueError("a lineage namespace needs the owner of the log (workcell or a device cell name) in "
                         "lower-case letters, digits, '_' or '-'")
    return f"{task}.{seed}.v{version}.{owner}".lower().replace(" ", "_")


def held(log, container, position, well, *, time_s, origin="plate", label=None, instrument=None, visible=True):
    """The lineage node of the contents at (container, position): the well's own sample_id, else the log's
    record of that position, else a new origin node (contents that existed before the log, or a station's
    preparation) with an origin event for its volume. ``label``: the agent's name for it (None: tube-N)."""
    carried = getattr(well, "sample_id", "")
    if log.owns(carried):
        return carried
    # A tag of another owner's log is a sample handed over: it starts a root here that keeps the foreign ID as its
    # external link (evaluator only). A tag of this log that is no longer a node (rolled back) is ignored.
    external = carried if SAMPLE_ID.fullmatch(carried or "") and not carried.startswith(log.namespace + ".s") else ""
    sample_id = log.at(container, position)
    if sample_id and (not external or log.node(sample_id).external == external):
        return sample_id
    sample_id = log.new_node(origin=origin, label=label, external=external, visible=visible)
    log.record("origin", instrument=instrument or origin, time_s=time_s,
               outputs=[(sample_id, (container, position), getattr(well, "volume_ul", 0.0))])
    return sample_id


def tag(well, sample_id):
    """The well carrying ``sample_id`` (a new frozen object; the same one when it already carries it)."""
    return well if getattr(well, "sample_id", "") == sample_id else replace(well, sample_id=sample_id)


# ---------------------------------------------------------------- host-side receipts, registry and queries

class SessionRegistry:
    """Registry of active owner sessions for external reference validation and zero-side-effect queries."""

    def __init__(self, *owners):
        self._logs = {}
        self._owners = {}
        for owner in owners:
            self.register(owner)

    def register(self, owner):
        log = owner if isinstance(owner, LineageLog) else active(owner)
        if log is None:
            raise UnregisteredSessionError("session owner does not have an active LineageLog")
        existing = self._logs.get(log.namespace)
        if existing is not None and existing is not log:
            raise DuplicateSampleError(f"duplicate lineage namespace {log.namespace!r}")
        for other_ns, other_log in self._logs.items():
            if other_log is log:
                continue
            overlap = set(log._nodes) & set(other_log._nodes)
            if overlap:
                raise DuplicateSampleError(f"duplicate sample_id {sorted(overlap)[0]!r} between {log.namespace!r} and {other_ns!r}")
        self._logs[log.namespace] = log
        self._owners[log.namespace] = owner
        log._registry = self
        return log

    def logs(self):
        return tuple(self._logs.values())

    def validate_external(self, sample_id, *, expected_log=None, receiver_log=None):
        if not isinstance(sample_id, str) or not SAMPLE_ID.fullmatch(sample_id):
            raise UnregisteredSessionError(f"invalid external sample_id {sample_id!r}")
        owners = [log for log in self._logs.values() if log.owns(sample_id)]
        if not owners:
            raise UnregisteredSessionError(f"external sample_id {sample_id!r} is not in any registered session")
        if len(owners) > 1:
            raise DuplicateSampleError(f"duplicate external sample_id {sample_id!r} across registered sessions")
        owner_log = owners[0]
        if receiver_log is not None and owner_log is receiver_log:
            raise ValueError("external sample_id must belong to a different owner log")
        if expected_log is not None and owner_log is not expected_log:
            raise UnregisteredSessionError(
                f"external sample_id {sample_id!r} belongs to {owner_log.namespace!r}, expected {expected_log.namespace!r}"
            )
        return owner_log

    def query(self, sample_id=None, *, location=None):
        return query_lineage(self, sample_id=sample_id, location=location)


def record_well_component_receipts(log, event_seq, sample_id, role, well):
    """Record per-component receipts from a Well's committed components (and dye_nmol when non-zero)."""
    from labdojo.simulator import sample_state

    for name, item in getattr(well, "components", sample_state.EMPTY).items():
        log.record_component_receipt(
            event_seq, sample_id, role, name, sample_state.component_type(name).unit, item.amount, item.properties
        )
    dye = getattr(well, "dye_nmol", 0.0)
    if dye > 0:
        log.record_component_receipt(
            event_seq, sample_id, role, sample_state.DYE, sample_state.component_type(sample_state.DYE).unit, dye
        )


def record_component_mapping_receipts(log, event_seq, sample_id, role, mapping, *, reference_well=None):
    """Record per-component receipts from a component->ComponentState or component->amount mapping."""
    from labdojo.simulator import sample_state

    ref_components = getattr(reference_well, "components", sample_state.EMPTY) if reference_well is not None else sample_state.EMPTY
    for name, value in mapping.items():
        if isinstance(value, sample_state.ComponentState):
            amount, props = value.amount, value.properties
        else:
            amount = float(value)
            ref = ref_components.get(name)
            props = ref.properties if ref is not None else ()
        if amount > 0:
            log.record_component_receipt(
                event_seq, sample_id, role, name, sample_state.component_type(name).unit, amount, props
            )


def record_workcell_transfer_receipts(cell, *, event_seq=None, source_well_id="A1", target_well_id="A2"):
    """Generate internal per-component receipts from committed Workcell source, target, tip and liquid_records."""
    from labdojo.simulator import sample_state

    log = active(cell)
    if log is None or not log._host_receipts:
        raise ValueError("host component receipts must be explicitly enabled on the workcell")
    if not log.events:
        raise ValueError("no lineage events recorded on workcell")
    seq = log.events[-1].seq if event_seq is None else event_seq
    event = log.events[seq - 1]
    source = cell.plate.wells.get(source_well_id) if source_well_id else None
    target = cell.plate.wells.get(target_well_id) if target_well_id else None
    source_id = ""
    if source_well_id:
        source_id = (source.sample_id if source and source.sample_id else log.at(cell.plate.id, source_well_id))
    elif event.inputs:
        source_id = event.inputs[-1][0]
    target_id = ""
    if target_well_id:
        target_id = (target.sample_id if target and target.sample_id else log.at(cell.plate.id, target_well_id))
    if source is not None and log.owns(source_id):
        record_well_component_receipts(log, seq, source_id, "source", source)
    if target is not None and log.owns(target_id):
        record_well_component_receipts(log, seq, target_id, "target", target)
    tip = getattr(cell, "tip", None)
    tip_owner = source_id if log.owns(source_id) else target_id
    if tip is not None and log.owns(tip_owner):
        tip_components = sample_state.combine(tip.film_components, tip.surface_components)
        record_component_mapping_receipts(log, seq, tip_owner, "tip", tip_components)
        if getattr(tip, "film_dye_nmol", 0.0) > 0:
            log.record_component_receipt(
                seq, tip_owner, "tip", sample_state.DYE,
                sample_state.component_type(sample_state.DYE).unit, tip.film_dye_nmol,
            )
    records = getattr(cell, "liquid_records", None)
    if records and target is not None and log.owns(target_id):
        dispensed = records[-1].get("components") or {}
        record_component_mapping_receipts(
            log, seq, target_id, "dispensed",
            {name: item["dispensed"] for name, item in dispensed.items() if item.get("dispensed", 0.0) > 0},
            reference_well=target,
        )
    return log.component_receipts(event_seq=seq)


def _owner_kind(owner):
    if hasattr(owner, "plate") and hasattr(owner, "stocks"):
        return "workcell"
    if hasattr(owner, "containers") and hasattr(owner, "_build_container"):
        return "physchem"
    if hasattr(owner, "bench") and hasattr(owner, "add_vial"):
        return "analytical"
    raise ValueError(f"unsupported owner type for host_aliquot: {type(owner).__name__}")


def _resolve_registry(sender_log, receiver_log, registry):
    reg = registry if registry is not None else (sender_log._registry or receiver_log._registry)
    if reg is not None:
        if sender_log not in reg.logs():
            raise UnregisteredSessionError(f"sender log {sender_log.namespace!r} is not registered")
        if receiver_log not in reg.logs():
            raise UnregisteredSessionError(f"receiver log {receiver_log.namespace!r} is not registered")
    return reg


STAGE3_INERT_PLACEHOLDERS = (
    ("inert_small_molecule", "solute", "nmol", {"marker": 0.0},
     "opt-in inert small-molecule placeholder for stage 3 sample transfer"),
    ("inert_protein", "solute", "µg", {"marker": 0.0},
     "opt-in inert generic protein placeholder for stage 3 sample transfer"),
    ("inert_dna", "solute", "ng", {"marker": 0.0},
     "opt-in inert generic DNA placeholder for stage 3 sample transfer"),
    ("inert_cell_particle", "particulate", "count", {"marker": 0.0},
     "opt-in inert synthetic cell particle placeholder for stage 3 sample transfer"),
)


def register_inert_placeholders():
    """Explicitly register the four opt-in inert placeholder types (small molecule, protein, DNA, cell particle)."""
    from labdojo.simulator import sample_state

    names = []
    for name, kind, unit, properties, description in STAGE3_INERT_PLACEHOLDERS:
        if name not in sample_state.REGISTRY:
            sample_state.register(sample_state.ComponentType(
                name, kind, unit, properties=properties, description=description
            ))
        names.append(name)
    return tuple(names)


def _tracked_attrs(tracked):
    if hasattr(tracked, "__dict__"):
        return list(tracked.__dict__.keys())
    attrs = []
    for cls in type(tracked).__mro__:
        slots = getattr(cls, "__slots__", ())
        if isinstance(slots, str):
            attrs.append(slots)
        else:
            attrs.extend(slots)
    return attrs


def _copy_tracked_field(key, value):
    if key == "seen":
        return dict(value)
    if key == "pending":
        return {name: (row[0], row[1], deepcopy(row[2])) for name, row in value.items()}
    return deepcopy(value)


def _snapshot_clock(clock):
    if clock is None:
        return None
    state = {}
    for key, value in clock.__dict__.items():
        if key == "_plates":
            plates = {}
            for pid, tracked in value.items():
                fields = {
                    t_key: _copy_tracked_field(t_key, getattr(tracked, t_key))
                    for t_key in _tracked_attrs(tracked)
                    if t_key not in ("plate", "conditions") and hasattr(tracked, t_key)
                }
                plates[pid] = (tracked, fields)
            state[key] = plates
        else:
            state[key] = deepcopy(value)
    return state


def _restore_clock(clock, snapshot):
    if clock is None or snapshot is None:
        return
    for key, value in snapshot.items():
        if key == "_plates":
            current = clock._plates
            for pid in list(current):
                if pid not in value:
                    del current[pid]
            for pid, (snap_tracked, tracked_state) in value.items():
                tracked = current.get(pid)
                if tracked is None:
                    tracked = snap_tracked
                    current[pid] = tracked
                for t_key, t_val in tracked_state.items():
                    setattr(tracked, t_key, _copy_tracked_field(t_key, t_val))
        else:
            clock.__dict__[key] = deepcopy(value)


def host_aliquot(sender, source_container, source_position, volume_ul, receiver, *, target_format=None, target_id=None,
                 target_position="A1", label="", seal=None, capacity_ul=None, registry=None):
    """Atomically transfer a liquid aliquot between host-enabled owners (or within PhyschemCell).

    Validates source volume, dry residue, target ID, structured location, capacity boundary and external
    references before settling the sender, splitting components or committing either owner's state,
    clock, locations or per-component receipts.
    """
    from labdojo.simulator import analytical_devices as ad
    from labdojo.simulator import physchem_devices as pc
    from labdojo.simulator import sample_state
    from labdojo.simulator.absorbance_reader import Well

    if isinstance(volume_ul, bool) or not isinstance(volume_ul, (int, float)) or not isfinite(volume_ul) or volume_ul <= 0:
        raise ValueError("host_aliquot requires a finite positive volume_ul")
    volume_ul = float(volume_ul)

    sender_log = active(sender)
    receiver_log = active(receiver)
    if sender_log is None or receiver_log is None:
        raise UnregisteredSessionError("both sender and receiver must have active LineageLogs")
    if not (sender_log._exact_location_fields and sender_log._host_receipts
            and receiver_log._exact_location_fields and receiver_log._host_receipts):
        raise ValueError("host_aliquot requires host-side exact locations and receipts to be explicitly enabled")
    reg = _resolve_registry(sender_log, receiver_log, registry)

    sender_kind = _owner_kind(sender)
    receiver_kind = _owner_kind(receiver)
    if sender is not receiver and sender_log.namespace == receiver_log.namespace:
        raise ValueError("cross-owner handover requires distinct namespaces")

    # 1. Pre-flight validation without touching clocks or mutating state.
    if sender_kind == "workcell":
        if source_container != sender.plate.id or source_position not in sender.plate.wells:
            raise ValueError(f"unknown workcell source ({source_container!r}, {source_position!r})")
        source_well = sender.plate.wells[source_position]
        source_label = ""
    elif sender_kind == "physchem":
        if source_position != "A1" or source_container not in sender.containers:
            raise ValueError(f"unknown physchem source ({source_container!r}, {source_position!r})")
        source_obj = sender.containers[source_container]
        source_well = source_obj.well
        source_label = source_obj.label
    else:
        raise ValueError("analytical station cannot be a host_aliquot sender")

    if source_well.volume_ul <= 0:
        raise ValueError("cannot draw liquid aliquot from a dry or empty source")
    if volume_ul > source_well.volume_ul:
        raise ValueError(f"requested {volume_ul} uL exceeds available source volume {source_well.volume_ul} uL")
    if source_well.sample_id and not sender_log.owns(source_well.sample_id) and reg is not None:
        reg.validate_external(source_well.sample_id)

    # 2. Validate target ID, position and capacity before touching clocks or splitting.
    if target_position != "A1":
        raise ValueError(f"host_aliquot target_position must be 'A1', got {target_position!r}")
    if receiver_kind == "physchem":
        if target_format not in pc.CONTAINER_FORMATS:
            raise ValueError(f"unknown container format {target_format!r}")
        _, fmt_capacity, _, _ = pc.CONTAINER_FORMATS[target_format]
        eff_capacity = fmt_capacity if capacity_ul is None else float(capacity_ul)
        if not isfinite(eff_capacity) or eff_capacity <= 0 or eff_capacity > fmt_capacity:
            raise ValueError(f"invalid capacity {capacity_ul!r} for format {target_format!r}")
        if volume_ul > eff_capacity:
            raise ValueError(f"volume {volume_ul} uL exceeds {target_format} capacity {eff_capacity} uL")
        resolved_target_id = target_id or f"{target_format}-{receiver._counter + 1}"
        if resolved_target_id in receiver.containers or resolved_target_id in receiver.clock.tracked():
            raise ValueError(f"container {resolved_target_id} exists")
    elif receiver_kind == "analytical":
        if not isinstance(target_id, str) or not target_id:
            raise ValueError("analytical receiver requires a non-empty vial_id")
        if (target_id in receiver.bench
                or any(v is not None and v.id == target_id for d in receiver.devices.values() for v in d.positions.values())):
            raise ValueError(f"vial {target_id} exists already")
        if capacity_ul is not None:
            eff_capacity = float(capacity_ul)
            if not isfinite(eff_capacity) or eff_capacity <= 0 or volume_ul > eff_capacity:
                raise ValueError(f"volume {volume_ul} uL exceeds vial capacity {eff_capacity} uL")
        else:
            eff_capacity = max(volume_ul, 2000.0)
        resolved_target_id = target_id
    else:
        raise ValueError("workcell cannot be a host_aliquot receiver")

    # 3. Snapshot both owners and logs, then touch/settle sender BEFORE sample_state.split.
    sender_mark = sender_log.checkpoint()
    receiver_mark = receiver_log.checkpoint() if receiver_log is not sender_log else None
    if sender_kind == "workcell":
        sender_wells_snapshot = dict(sender.plate.wells)
        sender_settled_snapshot = sender._settled_s
        sender_clock_snapshot = _snapshot_clock(sender.clock)
        sender_nominal_snapshot = dict(sender.nominal_ul) if getattr(sender, "nominal_ul", None) is not None else None
    else:
        sender_well_snapshot = sender.containers[source_container].well
        sender_clock_snapshot = _snapshot_clock(sender.clock)
    if receiver_kind == "physchem":
        recv_counter_snapshot = receiver._counter
        recv_containers_snapshot = dict(receiver.containers)
        recv_clock_snapshot = _snapshot_clock(receiver.clock)
    else:
        recv_bench_snapshot = dict(receiver.bench)
        recv_initial_snapshot = dict(receiver._initial)

    def _split_and_build(settled_well):
        if settled_well.volume_ul <= 0:
            raise ValueError("cannot draw liquid aliquot from a dry or empty source")
        if volume_ul > settled_well.volume_ul:
            raise ValueError(f"requested {volume_ul} uL exceeds available source volume {settled_well.volume_ul} uL")
        if settled_well.sample_id and not sender_log.owns(settled_well.sample_id) and reg is not None:
            reg.validate_external(settled_well.sample_id)
        fraction = volume_ul / settled_well.volume_ul
        kept, taken = sample_state.split(settled_well.components, fraction)
        dye_taken = settled_well.dye_nmol * fraction
        dye_kept = max(0.0, settled_well.dye_nmol - dye_taken)
        remaining = sample_state.drained(
            settled_well,
            volume_ul=settled_well.volume_ul - volume_ul,
            dye_nmol=dye_kept,
            components=kept,
        )
        if receiver_kind == "physchem":
            built = receiver._build_container(
                target_format,
                taken,
                volume_ul=volume_ul,
                dye_nmol=dye_taken,
                label=label or source_label,
                container_id=resolved_target_id,
                seal=seal,
            )
        else:
            built = ad.Vial(resolved_target_id, Well(volume_ul, dye_taken, components=taken), eff_capacity)
        return remaining, taken, built

    try:
        settled_retained = None
        source_sample_id = None
        if sender_kind == "physchem":
            sender._touch(source_container)
            settled_well = sender.containers[source_container].well
            remaining_well, taken, target_obj = _split_and_build(settled_well)
        elif sender.clock is not None and sender.clock.content_history == "event_settled":
            sender.settle()
            with sender.clock.settled(sender.plate, source_position) as settled_wells:
                settled_well = settled_wells[source_position]
                remaining_well, taken, target_obj = _split_and_build(settled_well)
                source_sample_id = held(
                    sender_log, source_container, source_position, settled_well,
                    time_s=sender.time_s, origin="plate", label=None,
                )
                if reg is not None:
                    reg.validate_external(source_sample_id, expected_log=sender_log, receiver_log=receiver_log)
                settled_retained = tag(remaining_well, source_sample_id if remaining_well.volume_ul > 0 else "")
                sender.plate.wells[source_position] = settled_retained
        else:
            if sender.clock is not None or (sender.environment and sender.time_s > sender._settled_s):
                sender.settle()
            settled_well = sender.plate.wells[source_position]
            remaining_well, taken, target_obj = _split_and_build(settled_well)

        origin_kind = "plate" if sender_kind == "workcell" else "station"
        src_node_label = None if sender_kind == "workcell" else (
            source_label if source_label and not SAMPLE_ID.fullmatch(source_label) else None
        )
        if source_sample_id is None:
            source_sample_id = held(
                sender_log, source_container, source_position, settled_well,
                time_s=sender.time_s, origin=origin_kind, label=src_node_label,
            )
        if sender is receiver:
            node_label = label if (isinstance(label, str) and label and not SAMPLE_ID.fullmatch(label)) else None
            child_id = sender_log.new_node([source_sample_id], label=node_label, visible=sender_log.agent_view)
            ev = sender_log.record(
                "aliquot",
                instrument="bench",
                time_s=sender.time_s,
                inputs=[(source_sample_id, volume_ul)],
                outputs=[(child_id, (resolved_target_id, target_position), volume_ul)],
                params={"format": target_format},
                set_volume_ul=volume_ul,
                loss_ul=0.0,
            )
            if remaining_well.volume_ul > 0:
                retained = tag(remaining_well, source_sample_id)
                sender_log.place(source_sample_id, source_container, source_position)
            else:
                retained = tag(remaining_well, "")
                sender_log.clear(source_container, source_position)
            sender.containers[source_container].well = retained
            target_obj.well = tag(target_obj.well, child_id)
            receiver._register_container(target_obj)
            if retained.components or retained.dye_nmol > 0:
                record_well_component_receipts(sender_log, ev.seq, source_sample_id, "source", retained)
            record_well_component_receipts(sender_log, ev.seq, child_id, "target", target_obj.well)
            record_well_component_receipts(sender_log, ev.seq, child_id, "transferred", target_obj.well)
            return resolved_target_id

        if reg is not None:
            reg.validate_external(source_sample_id, expected_log=sender_log, receiver_log=receiver_log)
        sender_ev = sender_log.record(
            "consume",
            instrument="bench",
            time_s=sender.time_s,
            inputs=[(source_sample_id, volume_ul)],
            outputs=(),
            params={"to": receiver_log.namespace.rsplit(".", 1)[1], "container": resolved_target_id},
            set_volume_ul=volume_ul,
            loss_ul=volume_ul,
        )
        if remaining_well.volume_ul > 0:
            retained = settled_retained if settled_retained is not None else tag(remaining_well, source_sample_id)
            sender_log.place(source_sample_id, source_container, source_position)
        else:
            retained = settled_retained if settled_retained is not None else tag(remaining_well, "")
            sender_log.clear(source_container, source_position)
        if sender_kind == "workcell":
            sender.plate.wells[source_position] = retained
            if getattr(sender, "nominal_ul", None) is not None and source_position in sender.nominal_ul:
                sender.nominal_ul[source_position] = max(0.0, sender.nominal_ul[source_position] - volume_ul)
        else:
            sender.containers[source_container].well = retained
        record_component_mapping_receipts(sender_log, sender_ev.seq, source_sample_id, "transferred", taken,
                                          reference_well=target_obj.well)
        if retained.components or retained.dye_nmol > 0:
            record_well_component_receipts(sender_log, sender_ev.seq, source_sample_id, "source", retained)

        raw_label = label or source_label or resolved_target_id
        recv_label = raw_label if (isinstance(raw_label, str) and raw_label and not SAMPLE_ID.fullmatch(raw_label)) else None
        recv_node = receiver_log.new_node(
            origin="station", label=recv_label, visible=receiver_log.agent_view, external=source_sample_id
        )
        recv_ev = receiver_log.record(
            "origin",
            instrument="bench",
            time_s=receiver.time_s,
            outputs=[(recv_node, (resolved_target_id, target_position), volume_ul)],
            params={"from": sender_log.namespace.rsplit(".", 1)[1], "source": source_container, "position": source_position},
        )
        target_obj.well = tag(target_obj.well, recv_node)
        if receiver_kind == "physchem":
            receiver._register_container(target_obj)
            record_well_component_receipts(receiver_log, recv_ev.seq, recv_node, "target", target_obj.well)
            return resolved_target_id
        receiver.bench[resolved_target_id] = target_obj
        for name, item in target_obj.well.components.items():
            receiver._initial[name] = receiver._initial.get(name, 0.0) + item.amount
        record_well_component_receipts(receiver_log, recv_ev.seq, recv_node, "target", target_obj.well)
        return target_obj
    except Exception:
        sender_log.rollback(sender_mark)
        if receiver_mark is not None:
            receiver_log.rollback(receiver_mark)
        if sender_kind == "workcell":
            sender.plate.wells.clear()
            sender.plate.wells.update(sender_wells_snapshot)
            sender._settled_s = sender_settled_snapshot
            _restore_clock(sender.clock, sender_clock_snapshot)
            if sender_nominal_snapshot is not None:
                sender.nominal_ul = sender_nominal_snapshot
        else:
            sender.containers[source_container].well = sender_well_snapshot
            _restore_clock(sender.clock, sender_clock_snapshot)
        if receiver_kind == "physchem":
            receiver._counter = recv_counter_snapshot
            receiver.containers = recv_containers_snapshot
            _restore_clock(receiver.clock, recv_clock_snapshot)
        else:
            receiver.bench = recv_bench_snapshot
            receiver._initial = recv_initial_snapshot
        raise


def _collect_logs(sessions):
    if isinstance(sessions, SessionRegistry):
        raw_logs = sessions.logs()
    elif isinstance(sessions, dict):
        raw_logs = list(sessions.values())
    else:
        raw_logs = list(sessions)
    logs = []
    seen_namespaces = {}
    sample_to_log = {}
    owner_groups = {}
    for entry in raw_logs:
        log = entry if isinstance(entry, LineageLog) else active(entry)
        if log is None:
            raise UnregisteredSessionError("session entry does not have an active LineageLog")
        if log.namespace in seen_namespaces:
            if seen_namespaces[log.namespace] is not log:
                raise DuplicateSampleError(f"duplicate lineage namespace {log.namespace!r}")
            continue
        seen_namespaces[log.namespace] = log
        logs.append(log)
        short_owner = log.namespace.rsplit(".", 1)[1]
        owner_groups.setdefault(short_owner, []).append(log)
        for sample_id in log._nodes:
            if sample_id in sample_to_log:
                raise DuplicateSampleError(f"duplicate sample_id {sample_id!r} across sessions")
            sample_to_log[sample_id] = log
    return logs, seen_namespaces, owner_groups, sample_to_log


def query_lineage(sessions, *, sample_id=None, location=None):
    """Read-only cross-owner query by full sample_id or exact (owner, container, position).

    Follows local parents and external links without advancing clocks, implicitly registering
    samples or triggering device jobs. Explicitly distinguishes currently held locations from
    emptied history and raises dedicated errors on missing, duplicate or cyclic graphs.
    """
    if (sample_id is None) == (location is None):
        raise ValueError("query_lineage requires exactly one of sample_id or location")
    _, by_namespace, owner_groups, sample_to_log = _collect_logs(sessions)

    if location is not None:
        if not isinstance(location, tuple) or len(location) != 3:
            raise ValueError("location must be a 3-tuple (owner, container, position)")
        owner_key, container, position = str(location[0]), str(location[1]), str(location[2])
        if owner_key in by_namespace:
            owning_log = by_namespace[owner_key]
        else:
            matches = owner_groups.get(owner_key, ())
            if not matches:
                raise UnregisteredSessionError(f"unknown lineage owner {owner_key!r}")
            if len(matches) > 1:
                raise DuplicateSampleError(f"ambiguous lineage owner {owner_key!r}; pass full namespace")
            owning_log = matches[0]
        loc = (container, position)
        active_id = owning_log._locations.get(loc, "")
        history_ids = owning_log.location_history(container, position)
        if active_id:
            if active_id not in owning_log._nodes:
                raise MissingSampleError(f"missing active sample {active_id!r} at {loc!r}")
            target_id = active_id
            currently_held = True
            status = "held"
            current_sample_id = active_id
        elif history_ids:
            target_id = history_ids[-1]
            if target_id not in owning_log._nodes:
                raise MissingSampleError(f"missing historical sample {target_id!r} at {loc!r}")
            currently_held = False
            status = "emptied"
            current_sample_id = None
        else:
            raise MissingSampleError(f"no sample held or recorded at ({owner_key!r}, {container!r}, {position!r})")
        resolved_location = loc
    else:
        if not isinstance(sample_id, str) or not SAMPLE_ID.fullmatch(sample_id):
            raise MissingSampleError(f"invalid or missing sample_id {sample_id!r}")
        owning_log = sample_to_log.get(sample_id)
        if owning_log is None:
            raise MissingSampleError(f"unknown sample_id {sample_id!r}")
        target_id = sample_id
        held_locs = [loc for loc, sid in owning_log._locations.items() if sid == target_id]
        currently_held = bool(held_locs)
        status = "held" if currently_held else "emptied"
        current_sample_id = target_id if currently_held else None
        resolved_location = held_locs[0] if held_locs else owning_log._sample_locations.get(target_id)
        history_ids = (owning_log.location_history(*resolved_location) if resolved_location is not None else ())

    visiting = set()
    visited = set()
    ancestors = []
    edges = []
    origin_ids = []
    nodes_info = {}

    def visit(sid):
        if sid in visiting:
            raise LineageCycleError(f"cycle detected in sample lineage at {sid!r}")
        log = sample_to_log.get(sid)
        if log is None:
            raise MissingSampleError(f"missing referenced sample {sid!r}")
        if sid in visited:
            return
        visiting.add(sid)
        node = log._nodes[sid]
        nodes_info[sid] = {
            "sample_id": sid,
            "namespace": log.namespace,
            "owner": log.namespace.rsplit(".", 1)[1],
            "origin": node.origin,
            "label": node.label,
            "parents": tuple(node.parents),
            "external": node.external,
            "location": log._sample_locations.get(sid),
        }
        for parent_id in node.parents:
            if parent_id not in log._nodes:
                raise MissingSampleError(f"missing local parent {parent_id!r} of {sid!r} in {log.namespace!r}")
            if parent_id in visiting:
                raise LineageCycleError(f"cycle detected in sample lineage at {parent_id!r}")
            edges.append((sid, parent_id, "parent"))
            if parent_id not in ancestors and parent_id != target_id:
                ancestors.append(parent_id)
            visit(parent_id)
        if node.external:
            ext_id = node.external
            if ext_id in visiting:
                raise LineageCycleError(f"cycle detected across owners at {ext_id!r}")
            ext_log = sample_to_log.get(ext_id)
            if ext_log is None:
                raise MissingSampleError(f"missing external sample {ext_id!r} referenced by {sid!r}")
            if ext_log is log:
                raise LineageCycleError(f"self-referencing external edge {ext_id!r} in {log.namespace!r}")
            edges.append((sid, ext_id, "external"))
            if ext_id not in ancestors and ext_id != target_id:
                ancestors.append(ext_id)
            visit(ext_id)
        if not node.parents and not node.external and sid not in origin_ids:
            origin_ids.append(sid)
        visiting.remove(sid)
        visited.add(sid)

    visit(target_id)
    receipts = []
    for log in by_namespace.values():
        for receipt in log._component_receipts:
            if receipt.sample_id in visited:
                receipts.append(receipt)
    return {
        "sample_id": target_id,
        "owner": owning_log.namespace.rsplit(".", 1)[1],
        "namespace": owning_log.namespace,
        "status": status,
        "currently_held": currently_held,
        "current_sample_id": current_sample_id,
        "location": resolved_location,
        "history_sample_ids": history_ids,
        "chain": (target_id, *ancestors),
        "ancestors": tuple(ancestors),
        "origin_ids": tuple(origin_ids),
        "edges": tuple(edges),
        "nodes": nodes_info,
        "receipts": tuple(receipts),
    }
