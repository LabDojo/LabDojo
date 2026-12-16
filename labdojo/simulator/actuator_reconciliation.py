"""Opt-in reconciliation for an inert, single-channel water/dye workcell.

Use ExternalActuatorSession.execute for the command entry point and replay_jsonl
for its evaluator log. Each session owns its station, correlation keys, and
callback. The default callback is an independent in-memory actuator simulator.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from functools import partial
from hashlib import sha256
from math import isfinite
from pathlib import Path
from types import FunctionType, SimpleNamespace

from labdojo.cli import devices, replay, visibility
from labdojo.cli.core import Core, _envelope
from labdojo.cli.errors import StationFault
from labdojo.cli.receipt import canonical_json
from labdojo.cli.session import Session
from labdojo.cli.stations.common import Station, StationAction
from labdojo.simulator import lineage, liquid_model
from labdojo.simulator.device_commands import DefinedExecutionError, UndefinedExecutionError, ValidationError
from labdojo.simulator.run_workcell import Workcell, load_toml
from labdojo.simulator.transfer_execution import DispenseInterrupted, TransferExecution


@dataclass(frozen=True)
class Actuation:
    correlation_key: str
    action: str
    plate_id: str
    well: str
    stock: str
    volume_ul: float
    new_tip: bool


@dataclass(frozen=True)
class Observation:
    plate_id: str
    well: str
    stage: str
    actual_dispensed_ul: float
    actual_stock_ul: float
    stock_drawn_ul: float
    tip_ul: float
    waste_ul: float
    tips_used: int
    executor_handle: str


class CallbackActuator:
    """Controlled callback with its own volume ledger and a keyed status query.

    The callback receives nominal commands only. Transport failures leave the
    status query authoritative: it returns a committed receipt or None if the
    command was never received. DefinedExecutionError means no physical commit.
    """

    def __init__(self, cell, outcomes=()):
        self.stocks = dict(cell.stock_volumes)
        self.wells = {(pid, well): volume for pid in cell.plate_ids()
                      for well, volume in cell.public_well_volumes_of(pid).items()}
        self.tip_ul = 0.0
        self.waste_ul = 0.0
        self.tips_used = 0
        self.calls = []
        self.lookups = []
        self._completed = {}
        self._outcomes = tuple(outcomes)

    def lookup(self, correlation_key):
        self.lookups.append(correlation_key)
        previous = self._completed.get(correlation_key)
        return None if previous is None else previous[1]

    def execute(self, command):
        self.calls.append(command)
        if previous := self._completed.get(command.correlation_key):
            if previous[0] != command:
                raise DefinedExecutionError("CommandRejected", "Conflicting actuator command")
            return previous[1]
        index = len(self.calls) - 1
        outcome = self._outcomes[index] if index < len(self._outcomes) else "normal"
        if outcome == "reject":
            raise DefinedExecutionError("CommandRejected", "Actuator refused the command before execution")
        if outcome in ("disconnect_before", "timeout_before"):
            error = TimeoutError if outcome == "timeout_before" else ConnectionError
            raise error("The command did not reach the actuator")

        observation = self._commit(command, outcome)
        self._completed[command.correlation_key] = command, observation
        if outcome == "interrupt":
            raise DispenseInterrupted("The actuator stopped after aspiration")
        if outcome in ("disconnect_after", "timeout_after"):
            error = TimeoutError if outcome == "timeout_after" else ConnectionError
            raise error("The response was lost after execution")
        return observation

    def _commit(self, command, outcome):
        stage = "completed"
        delivered = drawn = discarded = 0.0
        tip = self.tip_ul
        tips = int(command.new_tip)
        if command.action == "transfer":
            drawn = command.volume_ul
            if isinstance(outcome, (float, int)):
                drawn += outcome
            if drawn < 0 or drawn > self.stocks[command.stock]:
                raise DefinedExecutionError("CommandRejected", "Actuator refused the requested draw")
            if outcome == "interrupt":
                stage, tip = "aspirated", drawn
            else:
                delivered, tip = drawn, 0.0
        elif command.action == "resume_dispense":
            delivered, tip = tip, 0.0
        else:
            discarded, tip = tip, 0.0
        location = (command.plate_id, command.well)
        if delivered:
            self.wells[location] = self.wells.get(location, 0.0) + delivered
        self.stocks[command.stock] -= drawn
        self.tip_ul = tip
        self.tips_used += tips
        self.waste_ul += discarded
        return Observation(*location, stage, delivered, self.stocks[command.stock],
                           drawn, tip, discarded, tips, f"ea-{len(self._completed) + 1}")


@dataclass
class _Uncertain:
    key: tuple[str, str]
    payload_hash: str
    command: Actuation
    synchronized: bool = False
    observation: Observation | None = None


@dataclass(frozen=True)
class _Request:
    caller: str
    request_id: str
    payload_hash: str
    seq: int
    batch_child: bool


class _RequestLog:
    """Track the active Core request, including children of a real Core batch."""

    def __init__(self, log):
        self._log = log
        self._active = []

    def __getattr__(self, name):
        return getattr(self._log, name)

    @property
    def current(self):
        return self._active[-1] if self._active else None

    def append(self, kind, **fields):
        record = self._log.append(kind, **fields)
        if kind == "request":
            arguments = dict(record["arguments"])
            metadata = arguments.pop("_cli_request")
            identity = canonical_json({"command": record["command"], "arguments": arguments})
            self._active.append(_Request(metadata["caller"], record["request_id"], _digest(identity),
                                         record["seq"], metadata["batch_child"]))
        elif kind == "receipt":
            assert self.current.seq == record["request_seq"]
            self._active.pop()
        return record


def _digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _fault():
    return DefinedExecutionError("DeviceFaulted", "The liquid handler requires recovery.",
                                 "inspect the liquid handler and run recover")


class ActuatorReconciliation(TransferExecution):
    """Reconcile an independent callback against the committed virtual phases."""

    @classmethod
    def attach(cls, cell, *, scope, executor=None, outcomes=(), tolerance_ul=0.5):
        if (type(cell) is not Workcell or cell.time_s or cell.tip is not None or cell.tips_used
                or cell.transfer_execution is not None or lineage.active(cell) is not None
                or cell.environment is not None or not cell.error_model or cell.assay_state is not None):
            raise ValueError("External reconciliation needs a fresh inert dye Workcell with nominal tracking")
        if not isinstance(scope, str) or not scope:
            raise ValueError("External reconciliation requires a unique nonempty session scope")
        if type(tolerance_ul) not in (int, float) or not isfinite(tolerance_ul) or tolerance_ul < 0:
            raise ValueError("External reconciliation tolerance must be finite and nonnegative")
        if any(not ((type(outcome) is str and outcome in {
            "normal", "interrupt", "reject", "disconnect_before", "disconnect_after",
            "timeout_before", "timeout_after",
        }) or (type(outcome) in (int, float) and isfinite(outcome))) for outcome in outcomes):
            raise ValueError("Invalid external actuator outcome")
        namespace = lineage.namespace("external_actuator", 0, 1, _digest(scope))
        log = lineage.LineageLog(namespace, agent_view=False,
                                 _exact_location_fields=True)
        adapter = cls(scope, CallbackActuator(cell, outcomes) if executor is None else executor,
                      tolerance_ul, cell.stock_volumes)
        cell.machine = liquid_model.IDEAL
        cell.lineage = log
        cell.transfer_execution = adapter
        return adapter

    def __init__(self, scope, executor, tolerance_ul, stocks):
        super().__init__(None, None, lineage_tracers=frozenset())
        self.scope = scope
        self.executor = executor
        self.tolerance_ul = tolerance_ul
        self._observed_stock_ul = dict(stocks)
        self.requests = {}
        self.audit = {}
        self.uncertain = None
        self.pending_plate_id = None
        self.faulted = False
        self._request = None

    @contextmanager
    def request(self, caller, request_id, arguments, *, seq, batch_child=False):
        """Bind a host request to Workcell execution, with canonical public arguments."""
        identity = canonical_json({"command": "call", "arguments": arguments})
        with self._bind(_Request(caller, request_id, _digest(identity), seq, batch_child)):
            yield

    @contextmanager
    def _bind(self, request):
        previous, self._request = self._request, request
        try:
            yield
        finally:
            self._request = previous

    def _external(self, cell, transfer, action):
        request = self._request
        if request is None:
            raise ValueError("External execution requires a bound request")
        key = request.caller, request.request_id
        digest = request.payload_hash
        if key in self.requests and digest != self.requests[key]:
            raise ValidationError("request_id", "Request ID already belongs to another request",
                                  "use the original content or supply a new request ID")
        if self.faulted or (self.uncertain is not None and
                            (self.uncertain.key != key or not self.uncertain.synchronized)):
            raise _fault()
        command = Actuation(_digest(canonical_json([self.scope, *key, digest])), action, cell.plate.id,
                            transfer.command["well"], transfer.command["stock"],
                            transfer.command["volume_ul"], action == "transfer" and transfer.knobs["tip"] == "new")
        uncertain = self.uncertain
        if uncertain is not None and uncertain.command != command:
            raise _fault()
        if uncertain is None and key in self.requests:
            raise DefinedExecutionError("CommandRejected", "The actuator request has already terminated.",
                                        "use its original command receipt")
        self.requests[key] = digest
        try:
            if uncertain is not None and uncertain.observation is not None:
                observed = uncertain.observation
            else:
                try:
                    observed = self.executor.execute(command)
                except DispenseInterrupted:
                    try:
                        observed = self.executor.lookup(command.correlation_key)
                    except Exception as error:
                        raise ConnectionError("Could not confirm interrupted actuation") from error
            if not isinstance(observed, Observation):
                raise TypeError("Missing actuator observation")
        except DefinedExecutionError:
            self.uncertain = None
            self.audit[request.seq] = {"correlation_key": command.correlation_key, "stage": "rejected"}
            raise DefinedExecutionError("CommandRejected", "The external actuator refused the command.",
                                        "inspect the device before trying a new request") from None
        except Exception as error:
            self.uncertain = _Uncertain(key, digest, command)
            self.audit[request.seq] = {"correlation_key": command.correlation_key, "stage": "unknown",
                                       "transport_kind": type(error).__name__}
            raise UndefinedExecutionError("Actuator outcome is unknown") from None
        self.uncertain = None
        return command, observed

    def synchronize(self, seq):
        if self.uncertain is not None:
            pending = self.uncertain
            try:
                observation = self.executor.lookup(pending.command.correlation_key)
                if observation is not None and not isinstance(observation, Observation):
                    raise TypeError("Invalid actuator status")
            except Exception as error:
                self.audit[seq] = {"correlation_key": pending.command.correlation_key, "stage": "unknown",
                                   "transport_kind": type(error).__name__}
                raise UndefinedExecutionError("Actuator outcome is unknown") from None
            pending.observation = observation
            pending.synchronized = True
            self.audit[seq] = {"correlation_key": pending.command.correlation_key,
                               "stage": "missing" if pending.observation is None else "confirmed"}
        self.faulted = False

    def _reconcile(self, command, observed, *, stage, expected_ul, drawn_ul, tip_ul, waste_ul):
        numbers = (observed.actual_dispensed_ul, observed.actual_stock_ul, observed.stock_drawn_ul,
                   observed.tip_ul, observed.waste_ul)
        valid = all(type(value) in (float, int) and isfinite(value) and value >= 0 for value in numbers)
        delta = observed.actual_dispensed_ul - expected_ul if valid else None
        stock_before = self._observed_stock_ul[command.stock]
        within = valid and all(abs(a - b) <= self.tolerance_ul for a, b in (
            (observed.actual_dispensed_ul, expected_ul), (observed.stock_drawn_ul, drawn_ul),
            (observed.tip_ul, tip_ul), (observed.waste_ul, waste_ul),
            (observed.actual_stock_ul, stock_before - drawn_ul)))
        if valid:
            self._observed_stock_ul[command.stock] = observed.actual_stock_ul
        expected_tips = int(command.new_tip)
        matched = (within and type(observed.tips_used) is int and observed.tips_used == expected_tips
                   and (observed.plate_id, observed.well, observed.stage) == (command.plate_id, command.well, stage))
        physical = {key: value if (type(value) in (str, int) or
                                  (type(value) is float and isfinite(value))) else None
                    for key, value in asdict(observed).items()}
        audit = physical | {"correlation_key": command.correlation_key, "expected_ul": expected_ul,
                            "observed_ul": physical["actual_dispensed_ul"], "delta_ul": delta,
                            "expected_tips": expected_tips, "within_tolerance": within, "matched": matched}
        self.audit[self._request.seq] = audit
        self.lineage_receipts[-1]["reconciliation"] = deepcopy(audit)
        if not matched:
            # A confirmed physical phase can no longer be rolled back. Keep both
            # ledgers available to the evaluator and stop the device.
            self.faulted = True
            raise _fault()

    def run(self, cell, transfers, *, after_write=None):
        if self.pending is not None:
            raise DefinedExecutionError("CommandRejected", "A dispense is pending for this plate.",
                                        "resume the dispense or discard the loaded tip")
        if len(transfers) != 1 or "stock" not in transfers[0].command:
            raise ValueError("External reconciliation supports one reservoir transfer per command")
        transfer = transfers[0]
        command, observed = self._external(cell, transfer, "transfer")
        interrupted = observed.stage == "aspirated"
        self.fail_dispense = self.aspirations + 1 if interrupted else None
        try:
            super().run(cell, transfers, after_write=after_write)
        except DispenseInterrupted:
            self.pending_plate_id = cell.plate.id
            self._reconcile(command, observed, stage="aspirated", expected_ul=0.0,
                            drawn_ul=transfer.stock_drawn_ul, tip_ul=cell.tip.film_ul, waste_ul=0.0)
            raise
        finally:
            self.fail_dispense = None
        self._reconcile(command, observed, stage="completed", expected_ul=transfer.record["dispensed_ul"],
                        drawn_ul=transfer.stock_drawn_ul, tip_ul=cell.tip.film_ul, waste_ul=0.0)

    def finish(self, cell):
        transfer = self.pending
        if transfer is None or self.pending_plate_id != cell.plate.id:
            raise ValueError("No interrupted dispense")
        command, observed = self._external(cell, transfer, "resume_dispense")
        super().finish(cell)
        self.pending_plate_id = None
        self._reconcile(command, observed, stage="completed", expected_ul=transfer.record["dispensed_ul"],
                        drawn_ul=0.0, tip_ul=cell.tip.film_ul, waste_ul=0.0)

    def discard(self, cell):
        if self.pending is None or self.pending_plate_id != cell.plate.id:
            raise ValueError("No interrupted dispense")
        command, observed = self._external(cell, self.pending, "discard_loaded_tip")
        before = self.waste_ul
        super().discard(cell)
        self.pending_plate_id = None
        self._reconcile(command, observed, stage="completed", expected_ul=0.0, drawn_ul=0.0,
                        tip_ul=0.0, waste_ul=self.waste_ul - before)


@contextmanager
def _working_plate(cell, pid):
    """Select the seated plate for the kernel's existing single-channel operation."""
    if pid == cell.plate.id:
        yield
        return
    original = cell.plate.id
    tracked = None
    if cell.clock is not None:
        main_track, selected_track = (cell.clock._plates[plate_id] for plate_id in (original, pid))
        tracked = main_track.conditions, selected_track.conditions
        # Retain the same per-plate integration history while rebinding the
        # Workcell callbacks that resolve the primary and secondary seats.
        main_track.conditions = partial(cell._extra_conditions, original)
        selected_track.conditions = cell.plate_conditions
    cell.plate, cell.extra_plates[original] = cell.extra_plates.pop(pid), cell.plate
    cell.location, cell.extra_locations[original] = cell.extra_locations.pop(pid), cell.location
    cell.nominal_ul, cell.extra_nominal_ul[original] = cell.extra_nominal_ul.pop(pid), cell.nominal_ul
    try:
        yield
    finally:
        cell.plate, cell.extra_plates[pid] = cell.extra_plates.pop(original), cell.plate
        cell.location, cell.extra_locations[pid] = cell.extra_locations.pop(original), cell.location
        cell.nominal_ul, cell.extra_nominal_ul[pid] = cell.extra_nominal_ul.pop(original), cell.nominal_ul
        if tracked is not None:
            main_track.conditions, selected_track.conditions = tracked


def _plan(view, values):
    values = {"tip": "new"} | values
    if len(values["targets"]) != 1:
        raise ValidationError("targets", "Select one destination well", "transfer to one well per command")
    if values["source"] not in view["inventory"]:
        raise ValidationError("source", "Select a reservoir stock", "use a stock from list --inventory")
    inventory = {name: row["volume_ul"] for name, row in view["inventory"].items()}
    plate = view["plate"]
    return next(devices.nominal_dispenses(values, view["settings"], view["parameters"], plate["well_volume_ul"],
                                          inventory, plate["well_capacity_ul"], extended=False))


def _costs(values, _pricing, _view):
    return {}, {"actions": 1, "tips": int(values.get("tip", "new") == "new"), "inventory": 1}


def _project(view, values, checks):
    plate = view["plate"]
    well = values["targets"][0]
    plate["well_volume_ul"][well] = plate["well_volume_ul"].get(well, 0.0) + values["volume"]
    view["inventory"][values["source"]]["volume_ul"] -= values["volume"]
    view["state"]["tip_mounted"] = True
    checks.append("Verify actual transfer delivery and duration.")


def _require_transfer(view, values, checks):
    devices.require_transfer_ready(view["ports"], view["device"], view["plate"], tip=values.get("tip", "new"),
                                   tip_mounted=view["state"]["tip_mounted"])


def _from_context(session, device, action, values):
    cell, adapter, request = session.workcell, session.reconciliation, session.log.current
    view = devices.station_view(session, device)
    pid = view["plate"]["id"]
    if action == "transfer":
        view["parameters"] = devices.device_parameters(session, device)
        dispense, knobs = _plan(view, values)
        port = view["plate"]["port"]
        duration = devices._transfer_duration(session, [(dispense, knobs)])
    else:
        if adapter.pending is None or pid != adapter.pending_plate_id:
            raise DefinedExecutionError("CommandRejected", "No interrupted dispense at this device.",
                                        f"inspect read {device}")
        dispense = None
        duration = adapter.pending.dispense_s if action == "resume_dispense" else 0.0
    session.require_kernel_duration(duration)
    session.require_budget({"actions": 1})
    mark = len(adapter.lineage_receipts)
    tips_before = cell.tips_used
    try:
        # Restore the primary binding before synchronizing other device deadlines.
        with adapter._bind(request), session.synchronous_clock(), _working_plate(cell, pid):
            if action == "transfer":
                for _ in cell.pipette({"action": "pipette", "port": port, "dispenses": [dispense]}):
                    pass
            elif action == "resume_dispense":
                adapter.finish(cell)
            else:
                adapter.discard(cell)
    except DispenseInterrupted:
        raise StationFault("dispense_interrupted", "Dispense interrupted after aspiration; inspect the loaded tip.",
                           f"inspect read {device}, then call {device} resume_dispense or discard_loaded_tip") from None
    except UndefinedExecutionError:
        if not request.batch_child and "batches" in session.limits:
            session.spent["batches"] -= 1
        raise
    finally:
        if len(adapter.lineage_receipts) != mark:
            session.charge({"actions": 1, "tips": cell.tips_used - tips_before,
                            "inventory": int(action == "transfer")})
    result = {"tip_mounted": cell.tip is not None}
    if action != "discard_loaded_tip":
        result["transfers"] = 1
    if action != "transfer":
        result["pending_dispense"] = adapter.inspect()
    return result


def _recover(session, device):
    session.reconciliation.synchronize(session.log.current.seq)


def _move_require(state, port, role, checks):
    if state.get("pending_dispense") is not None or state["state"] == "faulted":
        raise _fault()


def _public_state(adapter):
    needs_sync = adapter.uncertain is not None and not adapter.uncertain.synchronized
    return {"state": "faulted" if adapter.faulted or needs_sync else "idle"}


def _station(arguments, parameters):
    def validate(view, values):
        _plan(view | {"parameters": parameters | view["parameters"]}, values)

    transfer = StationAction(
        "transfer", "Transfer liquid from a reservoir to the seated plate", True, kernel_action="pipette",
        arguments=lambda *_: arguments, validate=validate, needs_plate=False, require=_require_transfer,
        charges=_costs, budget=("tips", "inventory"), project=_project,
        apply=lambda session, device, values: _from_context(session, device, "transfer", values),
        preconditions="An unsealed plate is seated at the destination port and the device is idle.",
        returns={"transfers": {"description": "nominal completed dispenses"},
                 "tip_mounted": {"description": "tip attached"}},
    )

    def recovery_action(name, description, *, transfers):
        returns = {"tip_mounted": {"description": "tip attached"},
                   "pending_dispense": {"description": "pending dispense after recovery, or null"}}
        if transfers:
            returns["transfers"] = {"description": "nominal completed dispenses"}
        return StationAction(name, description, True, needs_plate=False, costs=lambda _: {},
                             apply=lambda session, device, values: _from_context(session, device, name, values),
                             preconditions="An interrupted dispense is pending on this device.", returns=returns)

    return Station(
        "liquid_handler", actions={"transfer": transfer, **{action.name: action for action in (
            recovery_action("resume_dispense", "Complete the pending dispense", transfers=True),
            recovery_action("discard_loaded_tip", "Discard the loaded tip and its liquid", transfers=False),
        )}}, public_state=_public_state, recover=_recover, move_require=_move_require,
    )


class ExternalActuatorSession(Session):
    """Explicit command and replay entry point for a reconciled Workcell."""

    def __init__(self, scenario, *, executor=None, session_id=None, source_commit=None):
        data = scenario if isinstance(scenario, dict) else load_toml(Path(scenario))
        config = data["hidden"].get("external_actuator", {})
        if not isinstance(config, dict) or config.keys() - {"outcomes", "tolerance_ul"}:
            raise ValueError("Invalid external actuator configuration")
        self._actuator_station = None
        super().__init__(data, session_id=session_id, source_commit=source_commit)
        handlers = [key for key, device in self.workcell.devices.items() if device["asset"] == "liquid_handler"]
        if len(handlers) != 1:
            raise ValueError("External reconciliation requires one single-channel liquid handler")
        self._actuator_device = handlers[0]
        self.staged_transfer = True
        self.reconciliation = ActuatorReconciliation.attach(self.workcell, scope=self.session_id,
                                                              executor=executor, **config)
        action = devices.action_spec(self, self._actuator_device, "transfer")
        arguments = devices.argument_specs(self, self._actuator_device, action)
        parameters = devices.device_parameters(self, self._actuator_device)
        self._actuator_station = _station(arguments, parameters)
        self.station_objects[self._actuator_device] = self.reconciliation
        self.log = _RequestLog(self.log)

    def station(self, device):
        if self._actuator_station is not None and device == self._actuator_device:
            return self._actuator_station
        return super().station(device)

    def evaluator_state(self):
        state = super().evaluator_state()
        current = self.log.current
        if current is not None and (entry := self.reconciliation.audit.get(current.seq)):
            state["reconciliation"] = deepcopy(entry)
        return state

    def execute(self, tokens, *, interface="cli", caller="agent", received_seq=None, publish=None):
        with self.lock:
            pending = self.reconciliation.uncertain
            if pending is not None and pending.synchronized and not self.sealed:
                envelope = _envelope(tokens)
                key = caller, envelope.request_id
                if key == pending.key and envelope.error is None:
                    try:
                        digest = _digest(Core.normalize(self, tokens).canonical)
                    except (ValidationError, ValueError):
                        pass
                    else:
                        if digest == pending.payload_hash:
                            self.request_cache.pop(key, None)
            return Core.execute(self, tokens, interface=interface, caller=caller, received_seq=received_seq,
                                publish=publish)


def replay_jsonl(text, *, scenario=None):
    """Run the stock CLI replay algorithm with the opt-in session and entry point."""
    original = replay.replay_jsonl
    core = SimpleNamespace(execute=ExternalActuatorSession.execute)
    # Bind the two entry points locally so default replays and other sessions
    # can run concurrently with this replay.
    offline = FunctionType(original.__code__, original.__globals__ | {"Session": ExternalActuatorSession, "Core": core},
                           original.__name__)
    return offline(text, scenario=scenario)
