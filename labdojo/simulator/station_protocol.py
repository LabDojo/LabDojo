"""Shared lightweight workstation device protocols, status constants, and base fault.

This module intentionally imports only the Python standard library so it has zero
import-time side effects, zero global registry mutations, and zero dependency cycles.
It codifies the minimal cross-family contracts documented in
``docs/reviews/workstation_base_semantics.md`` (section 3):

1. EventDrivenDevice (S18 time and deadline contract):
   - ``next_deadline_s()`` returns only a public planned deadline or public phase
     boundary and must never peek at hidden fault schedules.
   - ``step_to(time_s)`` advances monotonically using finite timestamps.
2. LifecycleControl (S14 recovery and cancellation contract):
   - ``recover()`` resets a faulted device to ``"idle"``.
   - ``cancel(...)`` settles substeps at or before ``time_s`` before halting
     in-flight work and preserving consumed sample and partial outputs.
3. CarrierHost (carrier loading contract):
   - ``place(position, carrier)``, ``remove(position)``, and ``position_names()``
     for multi-position carrier stations (analytical and biophysics families).
4. DualView (S2 public/evaluator split contract):
   - ``inspect()`` returns strictly public operator state (never hidden draws or
     evaluator ledgers).
   - ``truth()`` returns evaluator-only ledgers and hidden parameters.
"""

from math import isfinite
from typing import Any, Literal, Protocol, runtime_checkable


DEVICE_STATES: tuple[str, ...] = ("idle", "running", "faulted")
JOB_TERMINAL_STATES: tuple[str, ...] = ("running", "completed", "failed", "cancelled", "stopped")

DeviceState = Literal["idle", "running", "faulted"]
JobStatus = Literal["running", "completed", "failed", "cancelled", "stopped"]


class DeviceFault(Exception):
    """Shared lightweight base exception for device-side refusals with a declared error_id.

    Individual device families (analytical, biophysics) subclass this base so callers
    can catch either a family-specific fault or the shared ``station_protocol.DeviceFault``
    without collapsing exception isolation between families.
    """

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        super().__init__(message)
        self.error_id = error_id
        self.message = message
        self.fix = fix

    def __reduce__(self):
        return (type(self), (self.error_id, self.message, self.fix))


def is_valid_device_state(state: object) -> bool:
    """Return True if ``state`` is a standard device lifecycle state string."""
    return isinstance(state, str) and state in DEVICE_STATES


def is_valid_job_status(status: object) -> bool:
    """Return True if ``status`` is a standard job status string."""
    return isinstance(status, str) and status in JOB_TERMINAL_STATES


def check_monotonic_time(current_s: float, target_s: float, *, name: str = "time_s") -> float:
    """Validate that ``target_s`` is a finite real number and not earlier than ``current_s``.

    Rejects booleans masquerading as ints, NaN/Inf, and backward time jumps.
    """
    if isinstance(target_s, bool) or not isinstance(target_s, (int, float)) or not isfinite(target_s):
        raise ValueError(f"{name} must be a finite real number, got {target_s!r}")
    if isinstance(current_s, bool) or not isinstance(current_s, (int, float)) or not isfinite(current_s):
        raise ValueError(f"current_s must be a finite real number, got {current_s!r}")
    value = float(target_s)
    if value < float(current_s):
        raise ValueError(f"{name} ({value}) must not move backward from {float(current_s)}")
    return value


@runtime_checkable
class EventDrivenDevice(Protocol):
    """Target S18 event-driven scheduling contract for new or migrated stations.

    Implementers expose only public planned deadlines via ``next_deadline_s()``
    (never peeking hidden fault schedules) and advance monotonically via ``step_to(time_s)``.
    """

    def next_deadline_s(self) -> float | None:
        ...

    def step_to(self, time_s: float) -> None:
        ...


@runtime_checkable
class LifecycleControl(Protocol):
    """S14 device recovery and cancellation lifecycle contract."""

    def recover(self) -> Any:
        ...

    def cancel(self, *args: Any, **kwargs: Any) -> Any:
        ...


@runtime_checkable
class CarrierHost(Protocol):
    """Carrier placement contract for multi-position workstation devices."""

    def place(self, position: Any, carrier: Any) -> Any:
        ...

    def remove(self, position: Any) -> Any:
        ...

    def position_names(self) -> Any:
        ...


@runtime_checkable
class DualView(Protocol):
    """S2 separation between public operator state and evaluator-only truth ledgers."""

    def inspect(self) -> dict[str, Any]:
        ...

    def truth(self) -> dict[str, Any]:
        ...


__all__ = [
    "CarrierHost",
    "DEVICE_STATES",
    "DeviceFault",
    "DeviceState",
    "DualView",
    "EventDrivenDevice",
    "JOB_TERMINAL_STATES",
    "JobStatus",
    "LifecycleControl",
    "check_monotonic_time",
    "is_valid_device_state",
    "is_valid_job_status",
]
