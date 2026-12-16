"""Shared admission and public interlocks for CLI plate moves."""

from contextlib import contextmanager

from labdojo.simulator.device_commands import DefinedExecutionError, ValidationError

from .errors import EXECUTION_REJECTIONS


def validate_move_destination(allowed, target, ports, plate_format):
    if target not in allowed:
        raise ValidationError("to", "No direct route from the current port",
                              f"use a reachable port: {', '.join(allowed) or 'none'}")
    port = ports[target]
    if plate_format not in port["accepts"] or port["capacity"] < 1:
        raise ValidationError("to", "The target port cannot accept the plate", "choose a compatible port")


def validate_route(view, target):
    """Check a station view's direct route and return its public record for timing."""
    plate = view["plate"]
    routes = {route["target"]: route for route in view["routes"]
              if route["source"] == plate["port"] and route["mover"] == view["device"]}
    validate_move_destination(sorted(routes), target, view["ports"], plate["format"])
    return routes[target]


def require_unoccupied(handle, *, moving=False):
    message = "The plate is held by a running job" if moving else "The device is running a job"
    fix = f"wait for {handle} before moving it" if moving else f"wait for {handle}"
    raise DefinedExecutionError("DeviceBusy", message, fix)


def require_not_faulted(device, state):
    if state == "faulted":
        raise DefinedExecutionError("DeviceFaulted", "The device is faulted", f"recover {device}")


def require_mover_ready(halted):
    """Check the pilot workcell's global halt after an interrupted transfer."""
    if halted:
        raise DefinedExecutionError("CommandRejected", "The workcell is halted after a transfer failure",
                                    "inspect the plate position")


def require_free_target(occupant, target, plate_id):
    if occupant is not None and occupant != plate_id:
        raise DefinedExecutionError("CommandRejected", "The target port holds another plate",
                                    f"move plate {occupant} off {target} first")


def endpoint_owners(ports, ends):
    for end in ends:
        if (owner := ports[end].get("device")) is not None:
            yield owner


def require_endpoints_idle(ports, ends, check_idle):
    """Check the source owner first, then the target owner."""
    for owner in endpoint_owners(ports, ends):
        check_idle(owner)


def require_move_access(device, state, flag):
    if state.get(f"{flag}_open") is False:
        raise DefinedExecutionError("CommandRejected", f"The {flag} of {device} is closed",
                                    f"call {device} open_{flag} before moving the plate")


def guard_move_access(ports, ends, access_flags, public_state, *, check_access=require_move_access):
    """Check each declared gate once and return the gates to keep open after moving."""
    guarded = []
    for owner in endpoint_owners(ports, ends):
        if owner in access_flags and (gate := (owner, access_flags[owner])) not in guarded:
            check_access(owner, public_state(owner), gate[1])
            guarded.append(gate)
    return guarded


def require_move_ready(view, target, checks, *, access_flags=None):
    """Check station interlocks after route validation, using the public view.

    access_flags maps endpoint device IDs to gate names in an explicit scene.
    Unknown projected job or device status adds a runtime check.
    """
    devices = view["devices"]
    for record in devices.values():
        if (job := record["active_job"]) is not None:
            handle = job["job"]
            if job["status"] == "running":
                require_unoccupied(handle, moving=True)
            if job["status"] == "runtime_check":
                checks.append(f"Verify whether {handle} still occupies the plate or device.")

    def public_state(device):
        return devices[device]["public_state"]

    def require_ready(device):
        state = public_state(device)["state"]
        require_not_faulted(device, state)
        if state == "runtime_check":
            checks.append(f"Verify whether {device} needs recovery.")

    def check_access(device, state, flag):
        if state["state"] == "runtime_check" or state.get(f"{flag}_open") in (None, "runtime_check"):
            checks.append(f"Verify whether the {flag} of {device} is open.")
        else:
            require_move_access(device, state, flag)

    mover = view["device"]
    require_ready(mover)
    ends = (view["plate"]["port"], target)
    require_endpoints_idle(view["ports"], ends, require_ready)
    if access_flags:
        guard_move_access(view["ports"], ends, access_flags, public_state, check_access=check_access)


@contextmanager
def charge_rejected_attempt(session, costs):
    """Check attempt capacity before interlocks and debit an interlock rejection."""
    session.require_budget(costs)
    try:
        yield
    except EXECUTION_REJECTIONS:
        session.charge(costs)
        raise


def require_kernel_time(session, duration_s, *, parameter=None):
    """Check the predicted kernel end, with an optional public budget parameter."""
    try:
        session.require_kernel_duration(duration_s)
    except DefinedExecutionError as error:
        if parameter is not None and error.fields["error_id"] == "BudgetExhausted":
            error.fields["parameter"] = parameter
        raise


def charge_timed_attempt(session, costs, duration_s):
    """Debit an admitted attempt only after its predicted kernel end fits."""
    require_kernel_time(session, duration_s)
    session.charge(costs)
