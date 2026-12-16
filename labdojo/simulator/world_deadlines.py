"""Deterministic public-deadline scheduler for Phase 2 LabWorld integration.

This module intentionally imports only the Python standard library and
``labdojo.simulator.station_protocol`` so it has zero import-time side effects,
no CLI coupling, and no sample-clock coupling.

Semantics aligned with ``cli/session.py`` (``Session.advance_to``),
``cli/units.py`` (whole-microsecond rounding), and ``station_protocol.py``
(``EventDrivenDevice``, ``DeviceFault``, ``check_monotonic_time``):
1. All ledger timestamps and job deadlines use exact integer microseconds
   (``int`` in ``[0, MAX_TIME_US]`` where ``MAX_TIME_US = 10**14``, i.e. 10**8 s).
2. Active jobs with public deadlines settle deterministically by
   ``(deadline_us, admission_seq)``: earliest deadline first, ties broken by
   admission order.
3. After each settlement, remaining active jobs may have their public deadlines
   updated (via ``update_deadline`` or bound ``deadline_source`` /
   ``EventDrivenDevice.next_deadline_s()``) before the next due job is chosen.
4. Every admitted job settles at most once (including duplicate or stale
   cancellations) and is never peeked for hidden fault schedules (S18).
5. Synchronous actions spanning across intermediate deadlines settle every due
   job at its exact deadline before completing at the end of the span.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_EVEN, localcontext
from math import isfinite
from typing import Literal

from labdojo.simulator.station_protocol import (
    DeviceFault,
    EventDrivenDevice,
    JOB_TERMINAL_STATES,
    check_monotonic_time,
    is_valid_job_status,
)


MICROSECONDS_PER_SECOND: int = 10**6
MAX_TIME_US: int = 10**14  # 10**8 s, matching labdojo.cli.units.MAX_TIME_US
_DECIMAL_PRECISION: int = 800

TERMINAL_JOB_STATUSES: tuple[str, ...] = tuple(s for s in JOB_TERMINAL_STATES if s != "running")
TerminalStatus = Literal["completed", "failed", "cancelled", "stopped"]

DEADLINE_ERRORS: dict[str, str] = {
    "CommandRejected": "The deadline scheduling operation is not permitted in the current state.",
    "NoActiveJob": "The named job is not currently running.",
}


class DeadlineError(DeviceFault):
    """Station-aligned scheduler refusal with a declared error_id."""

    kind = "DefinedExecutionError"

    def __init__(self, error_id: str, message: str, fix: str | None = None) -> None:
        if error_id not in DEADLINE_ERRORS:
            raise AssertionError(f"undeclared deadline error id {error_id!r}")
        super().__init__(error_id, message, fix)
        self.fields = {"error_id": error_id, **({"fix": fix} if fix is not None else {})}

    def payload(self) -> dict[str, str]:
        return {"type": self.kind, **self.fields, "message": self.message}


def _decimal_ctx(extra_digits: int = 0):
    return localcontext(Context(prec=max(_DECIMAL_PRECISION, extra_digits + 20), rounding=ROUND_HALF_EVEN))


def _check_nonempty_str(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a non-empty string without surrounding whitespace")
    return value


def _check_optional_callable(value: object, *, name: str) -> None:
    if value is not None and not callable(value):
        raise TypeError(f"{name} must be callable or None, got {type(value).__name__}")


def check_time_us(
    value: object,
    *,
    min_us: int = 0,
    max_us: int = MAX_TIME_US,
    name: str = "time_us",
) -> int:
    """Validate an exact integer-microsecond timestamp or duration."""
    if type(value) is not int:
        raise ValueError(f"{name} must be an int number of microseconds, got {type(value).__name__}")
    if value < min_us or value > max_us:
        raise ValueError(f"{name} ({value}) must be within [{min_us}, {max_us}] microseconds")
    return value


def check_monotonic_time_us(current_us: int, target_us: object, *, name: str = "target_us") -> int:
    """Validate a monotonic integer-microsecond target timestamp."""
    check_time_us(current_us, name="current_us")
    return check_time_us(target_us, min_us=current_us, max_us=MAX_TIME_US, name=name)


def us_to_seconds(microseconds: int) -> float:
    """Convert exact integer microseconds to the nearest float seconds (matching cli.units)."""
    value = check_time_us(microseconds, name="microseconds")
    with _decimal_ctx(len(str(abs(value)))):
        return float(Decimal(value) / MICROSECONDS_PER_SECOND)


def seconds_to_us(seconds: object, *, name: str = "time_s") -> int:
    """Convert a finite real number of seconds to nearest whole microseconds (ties to even)."""
    if type(seconds) not in (int, float) or not isfinite(seconds):
        raise ValueError(f"{name} must be a finite real number of seconds, got {seconds!r}")
    if seconds < 0:
        raise ValueError(f"{name} ({seconds}) must be nonnegative")
    with _decimal_ctx():
        scaled = Decimal(seconds) * MICROSECONDS_PER_SECOND
        digits = max(0, scaled.adjusted()) + len(scaled.as_tuple().digits)
    with _decimal_ctx(digits):
        whole = int(scaled.to_integral_value(rounding=ROUND_HALF_EVEN))
    return check_time_us(whole, name=name)


def _device_public_deadline_us(device: EventDrivenDevice) -> int | None:
    """Read only the public S18 deadline of an EventDrivenDevice as integer microseconds."""
    raw = device.next_deadline_s()
    if raw is None:
        return None
    return seconds_to_us(raw, name="next_deadline_s")


@dataclass(frozen=True)
class SettlementOutcome:
    """Optional structured return from a job settlement callback."""

    status: TerminalStatus = "completed"
    result: object = None

    def __post_init__(self) -> None:
        if not is_valid_job_status(self.status) or self.status == "running":
            raise ValueError(f"Invalid terminal job status: {self.status!r}")


@dataclass(frozen=True)
class DeadlineJob:
    """Immutable public view of an admitted or settled job."""

    job_id: str
    device_id: str
    admission_seq: int
    admitted_at_us: int
    deadline_us: int | None
    status: Literal["running", "completed", "failed", "cancelled", "stopped"] = "running"
    settled_at_us: int | None = None
    settlement_seq: int | None = None
    metadata: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True)
class SettlementEvent:
    """Immutable record of a single job settlement or idempotent duplicate/stale call."""

    job_id: str
    device_id: str
    admission_seq: int
    settlement_seq: int
    deadline_us: int | None
    settled_at_us: int
    status: TerminalStatus
    applied: bool
    duplicate: bool = False
    stale: bool = False
    result: object = None


@dataclass(frozen=True)
class AdvanceReport:
    """Summary returned by ``advance_to``, ``advance_by``, and ``step_to_next_deadline``."""

    start_us: int
    end_us: int
    settled: tuple[SettlementEvent, ...]
    next_deadline_us: int | None


@dataclass(frozen=True)
class SyncSpanReport:
    """Summary returned by ``run_sync_action`` spanning across any intermediate deadlines."""

    start_us: int
    end_us: int
    duration_us: int
    settled_before_end: tuple[SettlementEvent, ...]
    action_result: object = None


@dataclass(frozen=True)
class _InternalPhaseEntry:
    """Private internal phase scheduled under an active parent job (never public)."""

    phase_seq: int
    at_us: int
    on_phase: Callable[[DeadlineJob, int], object]


@dataclass
class _ActiveJobEntry:
    job: DeadlineJob
    on_settle: Callable[[DeadlineJob, int], object] | None = None
    deadline_source: Callable[[], int | None] | None = None
    device: EventDrivenDevice | None = None
    step_applied_at_us: int | None = None
    phases: tuple[_InternalPhaseEntry, ...] = ()
    next_phase_seq: int = 0
    phase_in_flight: bool = False
    staged_phases: tuple[_InternalPhaseEntry, ...] = ()


class WorldDeadlineScheduler:
    """Deterministic integer-microsecond public job deadline scheduler."""

    def __init__(
        self,
        *,
        initial_time_us: int = 0,
        on_advance: Callable[[int], object] | None = None,
    ) -> None:
        _check_optional_callable(on_advance, name="on_advance")
        self._now_us: int = check_time_us(initial_time_us, name="initial_time_us")
        self._on_advance = on_advance
        self._active: dict[str, _ActiveJobEntry] = {}
        self._in_flight: dict[str, _ActiveJobEntry] = {}
        self._terminal: dict[str, DeadlineJob] = {}
        self._terminal_events: dict[str, SettlementEvent] = {}
        self._admission_seq: int = 0
        self._settlement_seq: int = 0
        self._advancing: bool = False
        self._refresh_pending: bool = False

    @property
    def now_us(self) -> int:
        return self._now_us

    @property
    def now_s(self) -> float:
        return us_to_seconds(self._now_us)

    @property
    def refresh_pending(self) -> bool:
        return self._refresh_pending

    @property
    def pending_commit_job_ids(self) -> tuple[str, ...]:
        pending = [entry.job for entry in self._active.values() if entry.step_applied_at_us is not None]
        pending.sort(key=lambda job: (job.deadline_us or 0, job.admission_seq))
        return tuple(job.job_id for job in pending)

    # ------------------------------------------------------------------ admission & updates

    def admit_job(
        self,
        job_id: str,
        device_id: str,
        deadline_us: int | None,
        *,
        on_settle: Callable[[DeadlineJob, int], object] | None = None,
        deadline_source: Callable[[], int | None] | None = None,
        metadata: Mapping[str, object] | None = None,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None = None,
    ) -> DeadlineJob:
        """Register a running job with an explicit public deadline (or None if unbounded)."""
        jid = _check_nonempty_str(job_id, name="job_id")
        did = _check_nonempty_str(device_id, name="device_id")
        _check_optional_callable(on_settle, name="on_settle")
        _check_optional_callable(deadline_source, name="deadline_source")
        if jid in self._active or jid in self._terminal or jid in self._in_flight:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} is already registered",
                "use a unique job_id",
            )
        checked_deadline = (
            None
            if deadline_us is None
            else check_monotonic_time_us(self._now_us, deadline_us, name="deadline_us")
        )
        frozen_meta = self._freeze_metadata(metadata)
        phase_entries, next_phase_seq = self._build_phase_entries(
            phases,
            start_seq=0,
            deadline_us=checked_deadline,
        )
        self._admission_seq += 1
        record = DeadlineJob(
            job_id=jid,
            device_id=did,
            admission_seq=self._admission_seq,
            admitted_at_us=self._now_us,
            deadline_us=checked_deadline,
            status="running",
            metadata=frozen_meta,
        )
        self._active[jid] = _ActiveJobEntry(
            job=record,
            on_settle=on_settle,
            deadline_source=deadline_source,
            phases=phase_entries,
            next_phase_seq=next_phase_seq,
        )
        return record

    def admit_device_job(
        self,
        job_id: str,
        device_id: str,
        device: EventDrivenDevice,
        *,
        on_settle: Callable[[DeadlineJob, int], object] | None = None,
        metadata: Mapping[str, object] | None = None,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None = None,
    ) -> DeadlineJob:
        """Admit a job backed by an ``EventDrivenDevice`` using only its public ``next_deadline_s()``."""
        if not isinstance(device, EventDrivenDevice):
            raise TypeError(f"device must satisfy EventDrivenDevice, got {type(device).__name__}")
        _check_optional_callable(on_settle, name="on_settle")
        public_deadline = _device_public_deadline_us(device)
        record = self.admit_job(
            job_id,
            device_id,
            public_deadline,
            on_settle=on_settle,
            deadline_source=lambda: _device_public_deadline_us(device),
            metadata=metadata,
            phases=phases,
        )
        self._active[record.job_id].device = device
        return record

    def schedule_job_phase(
        self,
        job_id: str,
        at_us: int,
        on_phase: Callable[[DeadlineJob, int], object],
    ) -> None:
        """Attach one private internal phase callback to an active parent job."""
        self.schedule_job_phases(job_id, ((at_us, on_phase),))

    def schedule_job_phases(
        self,
        job_id: str,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]],
    ) -> None:
        """Atomically attach private internal phase callbacks to an active parent job."""
        jid = _check_nonempty_str(job_id, name="job_id")
        entry = self._active.get(jid)
        in_phase = False
        if entry is None:
            inflight_entry = self._in_flight.get(jid)
            if inflight_entry is not None and inflight_entry.phase_in_flight:
                entry = inflight_entry
                in_phase = True
            elif jid in self._terminal or inflight_entry is not None:
                raise DeadlineError(
                    "NoActiveJob",
                    f"Job {jid!r} is no longer running",
                    "only active jobs can schedule internal phases",
                )
            else:
                raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "admit the job first")
        if entry.step_applied_at_us is not None:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} already applied device step_to at {entry.step_applied_at_us} us and awaits settlement retry",
                "retry advancement to finish committing the pending settlement",
            )
        if phases is None:
            raise TypeError("phases must be a sequence of (at_us, on_phase) pairs")
        new_entries, next_phase_seq = self._build_phase_entries(
            phases,
            start_seq=entry.next_phase_seq,
            deadline_us=entry.job.deadline_us,
        )
        if not new_entries:
            return
        if in_phase:
            entry.staged_phases = (*entry.staged_phases, *new_entries)
        else:
            entry.phases = tuple(
                sorted((*entry.phases, *new_entries), key=lambda item: (item.at_us, item.phase_seq))
            )
        entry.next_phase_seq = next_phase_seq

    def clear_job_phases(self, job_id: str) -> None:
        """Remove all pending private internal phases attached to an active parent job."""
        jid = _check_nonempty_str(job_id, name="job_id")
        entry = self._active.get(jid)
        if entry is None:
            inflight_entry = self._in_flight.get(jid)
            if inflight_entry is not None and inflight_entry.phase_in_flight:
                inflight_entry.phases = ()
                inflight_entry.staged_phases = ()
                return
            if jid in self._terminal or inflight_entry is not None:
                raise DeadlineError(
                    "NoActiveJob",
                    f"Job {jid!r} is no longer running",
                    "only active jobs have pending internal phases",
                )
            raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "admit the job first")
        if entry.step_applied_at_us is not None:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} already applied device step_to at {entry.step_applied_at_us} us and awaits settlement retry",
                "retry advancement to finish committing the pending settlement",
            )
        entry.phases = ()

    def pending_phase_deadlines_us(self, job_id: str) -> tuple[int, ...]:
        """Return pending private phase timestamps for an active parent job (audit helper)."""
        jid = _check_nonempty_str(job_id, name="job_id")
        entry = self._active.get(jid) or self._in_flight.get(jid)
        if entry is not None:
            return tuple(phase.at_us for phase in entry.phases)
        if jid in self._terminal:
            return ()
        raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "use an admitted job_id")

    def update_deadline(self, job_id: str, deadline_us: int | None) -> DeadlineJob:
        """Update an active job's public deadline while preserving its admission sequence."""
        jid = _check_nonempty_str(job_id, name="job_id")
        entry = self._active.get(jid)
        if entry is None:
            if jid in self._terminal or jid in self._in_flight:
                raise DeadlineError(
                    "NoActiveJob",
                    f"Job {jid!r} is no longer running",
                    "only active jobs can have their deadline updated",
                )
            raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "admit the job first")
        if entry.step_applied_at_us is not None:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} already applied device step_to at {entry.step_applied_at_us} us and awaits settlement retry",
                "retry advancement to finish committing the pending settlement",
            )
        checked = (
            None
            if deadline_us is None
            else check_monotonic_time_us(self._now_us, deadline_us, name="deadline_us")
        )
        old = entry.job
        updated = DeadlineJob(
            job_id=old.job_id,
            device_id=old.device_id,
            admission_seq=old.admission_seq,
            admitted_at_us=old.admitted_at_us,
            deadline_us=checked,
            status="running",
            metadata=old.metadata,
        )
        entry.job = updated
        return updated

    def refresh_deadlines(self) -> tuple[DeadlineJob, ...]:
        """Re-read public deadlines for all remaining active jobs that declare a deadline_source."""
        staged = self._stage_deadline_refresh()
        changed = self._apply_staged_refresh(staged)
        self._refresh_pending = False
        return changed

    def _stage_deadline_refresh(self) -> list[tuple[_ActiveJobEntry, int | None]]:
        ordered = sorted(self._active.values(), key=lambda item: item.job.admission_seq)
        staged: list[tuple[_ActiveJobEntry, int | None]] = []
        for entry in ordered:
            if entry.step_applied_at_us is not None:
                continue
            if entry.deadline_source is None:
                continue
            raw = entry.deadline_source()
            checked = (
                None
                if raw is None
                else check_monotonic_time_us(self._now_us, raw, name=f"deadline_us[{entry.job.job_id}]")
            )
            staged.append((entry, checked))
        return staged

    @staticmethod
    def _apply_staged_refresh(
        staged: list[tuple[_ActiveJobEntry, int | None]],
    ) -> tuple[DeadlineJob, ...]:
        changed: list[DeadlineJob] = []
        for entry, checked in staged:
            old = entry.job
            if old.deadline_us != checked:
                updated = DeadlineJob(
                    job_id=old.job_id,
                    device_id=old.device_id,
                    admission_seq=old.admission_seq,
                    admitted_at_us=old.admitted_at_us,
                    deadline_us=checked,
                    status="running",
                    metadata=old.metadata,
                )
                entry.job = updated
                changed.append(updated)
        return tuple(changed)

    def cancel_job(
        self,
        job_id: str,
        *,
        status: Literal["cancelled", "stopped"] = "cancelled",
        on_cancel: Callable[[DeadlineJob, int], object] | None = None,
        allow_terminal: bool = True,
    ) -> SettlementEvent:
        """Finalize an active job as cancelled/stopped at ``now_us`` so it cannot settle later."""
        jid = _check_nonempty_str(job_id, name="job_id")
        _check_optional_callable(on_cancel, name="on_cancel")
        if status not in ("cancelled", "stopped"):
            raise ValueError(f"cancel status must be 'cancelled' or 'stopped', got {status!r}")
        if jid in self._in_flight:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} is currently settling or cancelling and cannot be cancelled re-entrantly",
                "return SettlementOutcome from on_settle instead",
            )
        if jid in self._terminal:
            if not allow_terminal:
                raise DeadlineError(
                    "NoActiveJob",
                    f"Job {jid!r} already finalized as {self._terminal[jid].status!r}",
                    "inspect the terminal job instead of cancelling again",
                )
            prior = self._terminal_events[jid]
            is_dup = prior.status == status
            return SettlementEvent(
                job_id=prior.job_id,
                device_id=prior.device_id,
                admission_seq=prior.admission_seq,
                settlement_seq=prior.settlement_seq,
                deadline_us=prior.deadline_us,
                settled_at_us=prior.settled_at_us,
                status=prior.status,
                applied=False,
                duplicate=is_dup,
                stale=not is_dup,
                result=prior.result,
            )
        entry = self._active.get(jid)
        if entry is None:
            raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "use an admitted job_id")
        if entry.step_applied_at_us is not None:
            raise DeadlineError(
                "CommandRejected",
                f"Job {jid!r} already applied device step_to at {entry.step_applied_at_us} us and cannot be cancelled before settlement completes",
                "retry advancement to finish committing the pending settlement",
            )
        self._active.pop(jid)
        self._in_flight[jid] = entry
        staged_refresh: list[tuple[_ActiveJobEntry, int | None]] | None = None
        try:
            if on_cancel is not None:
                result = on_cancel(entry.job, self._now_us)
            else:
                result = None
                staged_refresh = self._stage_deadline_refresh()
        except BaseException:
            self._active[jid] = entry
            if on_cancel is not None and entry.deadline_source is not None:
                # Re-entrant refreshes skip the job while its cancellation is in flight.
                self._refresh_pending = True
            raise
        finally:
            self._in_flight.pop(jid, None)
        entry.phases = ()
        entry.staged_phases = ()
        entry.phase_in_flight = False
        event = self._record_terminal(entry.job, status=status, settled_at_us=self._now_us, result=result)
        if on_cancel is not None:
            self._refresh_pending = True
            self.refresh_deadlines()
        elif staged_refresh is not None:
            self._apply_staged_refresh(staged_refresh)
            self._refresh_pending = False
        return event

    # ------------------------------------------------------------------ advancement & settlement

    def _next_pending_commit_job(self) -> DeadlineJob | None:
        pending = [entry.job for entry in self._active.values() if entry.step_applied_at_us is not None]
        if not pending:
            return None
        return min(pending, key=lambda job: (job.deadline_us or 0, job.admission_seq))

    def _select_next_due_job(self) -> DeadlineJob | None:
        candidates = [entry.job for entry in self._active.values() if entry.job.deadline_us is not None]
        if not candidates:
            return None
        return min(candidates, key=lambda job: (job.deadline_us, job.admission_seq))

    def _select_next_due_event(
        self,
    ) -> tuple[Literal["phase", "job"], str, int, _InternalPhaseEntry | None] | None:
        best_key: tuple[int, int, int, int] | None = None
        best_event: tuple[Literal["phase", "job"], str, int, _InternalPhaseEntry | None] | None = None
        for entry in self._active.values():
            job = entry.job
            if entry.phases:
                phase = entry.phases[0]
                if job.deadline_us is None or phase.at_us <= job.deadline_us:
                    phase_key = (phase.at_us, job.admission_seq, 0, phase.phase_seq)
                    if best_key is None or phase_key < best_key:
                        best_key = phase_key
                        best_event = ("phase", job.job_id, phase.at_us, phase)
            if job.deadline_us is not None:
                job_key = (job.deadline_us, job.admission_seq, 1, 0)
                if best_key is None or job_key < best_key:
                    best_key = job_key
                    best_event = ("job", job.job_id, job.deadline_us, None)
        return best_event

    def _ensure_deadlines_fresh(self) -> None:
        if self._refresh_pending:
            self.refresh_deadlines()

    def next_due_job(self) -> DeadlineJob | None:
        """Return the earliest active job with a public deadline, breaking ties by admission_seq."""
        pending = self._next_pending_commit_job()
        if pending is not None:
            return pending
        self._ensure_deadlines_fresh()
        return self._select_next_due_job()

    def next_deadline_us(self) -> int | None:
        nxt = self.next_due_job()
        return nxt.deadline_us if nxt is not None else None

    def next_deadline_s(self) -> float | None:
        nxt = self.next_deadline_us()
        return us_to_seconds(nxt) if nxt is not None else None

    def advance_to(self, target_us: int) -> AdvanceReport:
        """Advance monotonically to ``target_us``, settling every due job in deterministic order."""
        if self._advancing:
            raise DeadlineError(
                "CommandRejected",
                "Re-entrant advance_to is not allowed while a settlement step is in progress",
                "update deadlines or admit follow-up jobs without calling advance_to recursively",
            )
        target = check_monotonic_time_us(self._now_us, target_us, name="target_us")
        start_us = self._now_us
        settled: list[SettlementEvent] = []
        self._advancing = True
        try:
            while True:
                pending = self._next_pending_commit_job()
                if pending is not None:
                    if pending.deadline_us is None or pending.deadline_us > target:
                        break
                    self._advance_clock_to(pending.deadline_us)
                    event = self._settle_active(pending.job_id)
                    settled.append(event)
                    self.refresh_deadlines()
                    continue
                self._ensure_deadlines_fresh()
                nxt_event = self._select_next_due_event()
                if nxt_event is None:
                    break
                kind, job_id, due_us, phase = nxt_event
                if due_us > target:
                    break
                self._advance_clock_to(due_us)
                if kind == "phase":
                    assert phase is not None
                    terminal_event = self._execute_phase(job_id, phase)
                    if terminal_event is not None:
                        settled.append(terminal_event)
                else:
                    event = self._settle_active(job_id)
                    settled.append(event)
                self.refresh_deadlines()
            self._ensure_deadlines_fresh()
            self._advance_clock_to(target)
        finally:
            self._advancing = False
        return AdvanceReport(
            start_us=start_us,
            end_us=self._now_us,
            settled=tuple(settled),
            next_deadline_us=self.next_deadline_us(),
        )

    def advance_to_s(self, target_s: float | int) -> AdvanceReport:
        """Advance monotonically to a finite real timestamp in seconds."""
        if self._advancing:
            raise DeadlineError(
                "CommandRejected",
                "Re-entrant advance_to_s is not allowed while a settlement step is in progress",
                "update deadlines or admit follow-up jobs without calling advance_to_s recursively",
            )
        check_monotonic_time(self.now_s, target_s, name="target_s")
        target_us = seconds_to_us(target_s, name="target_s")
        return self.advance_to(target_us)

    def advance_by(self, duration_us: int) -> AdvanceReport:
        """Advance monotonically by a nonnegative whole-microsecond duration."""
        if self._advancing:
            raise DeadlineError(
                "CommandRejected",
                "Re-entrant advance_by is not allowed while a settlement step is in progress",
                "update deadlines or admit follow-up jobs without calling advance_by recursively",
            )
        delta = check_time_us(duration_us, min_us=0, max_us=MAX_TIME_US - self._now_us, name="duration_us")
        return self.advance_to(self._now_us + delta)

    def step_to_next_deadline(self, *, max_us: int | None = None) -> AdvanceReport:
        """Advance to the next earliest public deadline (settling all same-tick jobs) or ``max_us``."""
        if self._advancing:
            raise DeadlineError(
                "CommandRejected",
                "Re-entrant step_to_next_deadline is not allowed while a settlement step is in progress",
                "update deadlines or admit follow-up jobs without stepping recursively",
            )
        cap = None if max_us is None else check_monotonic_time_us(self._now_us, max_us, name="max_us")
        nxt = self.next_deadline_us()
        if nxt is None:
            if cap is None:
                return AdvanceReport(self._now_us, self._now_us, (), None)
            return self.advance_to(cap)
        target = nxt if cap is None else min(nxt, cap)
        return self.advance_to(target)

    def run_sync_action(
        self,
        duration_us: int,
        *,
        on_complete: Callable[[int], object] | None = None,
    ) -> SyncSpanReport:
        """Execute a synchronous action spanning ``duration_us`` across any intermediate deadlines."""
        if self._advancing:
            raise DeadlineError(
                "CommandRejected",
                "Re-entrant synchronous action is not allowed while advancing deadlines",
                "complete the active settlement step first",
            )
        _check_optional_callable(on_complete, name="on_complete")
        delta = check_time_us(duration_us, min_us=0, max_us=MAX_TIME_US - self._now_us, name="duration_us")
        start_us = self._now_us
        end_us = start_us + delta
        report = self.advance_to(end_us)
        action_result = on_complete(self._now_us) if on_complete is not None else None
        return SyncSpanReport(
            start_us=start_us,
            end_us=self._now_us,
            duration_us=delta,
            settled_before_end=report.settled,
            action_result=action_result,
        )

    # ------------------------------------------------------------------ read-only queries & audit

    def has_job(self, job_id: str) -> bool:
        try:
            jid = _check_nonempty_str(job_id, name="job_id")
        except ValueError:
            return False
        return jid in self._active or jid in self._in_flight or jid in self._terminal

    def job(self, job_id: str) -> DeadlineJob:
        jid = _check_nonempty_str(job_id, name="job_id")
        entry = self._active.get(jid) or self._in_flight.get(jid)
        if entry is not None:
            return entry.job
        done = self._terminal.get(jid)
        if done is not None:
            return done
        raise DeadlineError("CommandRejected", f"Unknown job {jid!r}", "use an admitted job_id")

    def active_jobs(self) -> tuple[DeadlineJob, ...]:
        return tuple(
            sorted(
                (entry.job for entry in self._active.values()),
                key=lambda job: (job.deadline_us is None, job.deadline_us or 0, job.admission_seq),
            )
        )

    def terminal_jobs(self) -> tuple[DeadlineJob, ...]:
        return tuple(sorted(self._terminal.values(), key=lambda job: job.settlement_seq or 0))

    def snapshot(self) -> dict[str, object]:
        """Plain immutable-content snapshot for rollback and whole-vs-segmented parity checks."""
        snap: dict[str, object] = {
            "now_us": self._now_us,
            "active": {jid: entry.job for jid, entry in self._active.items()},
            "terminal": dict(self._terminal),
            "admission_seq": self._admission_seq,
            "settlement_seq": self._settlement_seq,
        }
        active_phases = {
            jid: tuple((phase.phase_seq, phase.at_us) for phase in entry.phases)
            for jid, entry in self._active.items()
            if entry.phases
        }
        if active_phases:
            snap["active_phases"] = active_phases
        return snap

    def check_invariants(self) -> None:
        """Assert time bounds, disjoint active/terminal sets, and sequence uniqueness."""
        check_time_us(self._now_us, name="now_us")
        assert not (set(self._active) & set(self._terminal))
        seen_admit: set[int] = set()
        seen_settle: set[int] = set()
        for jid, entry in self._active.items():
            job = entry.job
            assert job.job_id == jid and job.status == "running"
            assert job.settled_at_us is None and job.settlement_seq is None
            assert job.admitted_at_us <= self._now_us
            assert job.deadline_us is None or self._now_us <= job.deadline_us <= MAX_TIME_US
            assert not entry.phase_in_flight and not entry.staged_phases
            prev_phase_key: tuple[int, int] | None = None
            for phase in entry.phases:
                assert callable(phase.on_phase)
                assert self._now_us <= phase.at_us <= MAX_TIME_US
                assert 0 < phase.phase_seq <= entry.next_phase_seq
                phase_key = (phase.at_us, phase.phase_seq)
                if prev_phase_key is not None:
                    assert prev_phase_key < phase_key
                prev_phase_key = phase_key
            if entry.step_applied_at_us is not None:
                assert entry.device is not None
                assert entry.step_applied_at_us == self._now_us
                assert job.deadline_us == entry.step_applied_at_us
            assert job.admission_seq not in seen_admit
            seen_admit.add(job.admission_seq)
        for jid, job in self._terminal.items():
            assert job.job_id == jid and job.status in TERMINAL_JOB_STATUSES
            assert job.settled_at_us is not None and job.admitted_at_us <= job.settled_at_us <= self._now_us
            assert job.settlement_seq is not None and job.settlement_seq not in seen_settle
            assert job.admission_seq not in seen_admit
            seen_admit.add(job.admission_seq)
            seen_settle.add(job.settlement_seq)
            ev = self._terminal_events[jid]
            assert ev.applied and ev.status == job.status and ev.settlement_seq == job.settlement_seq

    # ------------------------------------------------------------------ internal helpers

    @staticmethod
    def _freeze_metadata(metadata: Mapping[str, object] | None) -> tuple[tuple[str, object], ...]:
        if metadata is None:
            return ()
        if not isinstance(metadata, Mapping):
            raise TypeError("metadata must be a mapping or None")
        validated = [(_check_nonempty_str(key, name="metadata key"), value) for key, value in metadata.items()]
        validated.sort(key=lambda item: item[0])
        return tuple(validated)

    def _build_phase_entries(
        self,
        phases: Sequence[tuple[int, Callable[[DeadlineJob, int], object]]] | None,
        *,
        start_seq: int,
        deadline_us: int | None,
    ) -> tuple[tuple[_InternalPhaseEntry, ...], int]:
        if phases is None:
            return (), start_seq
        if isinstance(phases, (str, bytes)) or not isinstance(phases, Sequence):
            raise TypeError(
                f"phases must be a sequence of (at_us, on_phase) pairs or None, got {type(phases).__name__}"
            )
        entries: list[_InternalPhaseEntry] = []
        seq = start_seq
        for idx, spec in enumerate(phases):
            if isinstance(spec, (str, bytes)) or not isinstance(spec, Sequence) or len(spec) != 2:
                raise TypeError(f"phases[{idx}] must be a (at_us, on_phase) pair")
            raw_at_us, raw_cb = spec[0], spec[1]
            if not callable(raw_cb):
                raise TypeError(f"phases[{idx}][1] (on_phase) must be callable, got {type(raw_cb).__name__}")
            at_us = check_monotonic_time_us(self._now_us, raw_at_us, name=f"phases[{idx}].at_us")
            if deadline_us is not None and at_us > deadline_us:
                raise ValueError(
                    f"phases[{idx}].at_us ({at_us}) cannot exceed parent job deadline_us ({deadline_us})"
                )
            seq += 1
            entries.append(_InternalPhaseEntry(phase_seq=seq, at_us=at_us, on_phase=raw_cb))
        entries.sort(key=lambda item: (item.at_us, item.phase_seq))
        return tuple(entries), seq

    def _advance_clock_to(self, target_us: int) -> None:
        if target_us == self._now_us:
            return
        if self._on_advance is not None:
            self._on_advance(target_us)
        self._now_us = target_us

    def _execute_phase(
        self,
        job_id: str,
        phase: _InternalPhaseEntry,
    ) -> SettlementEvent | None:
        entry = self._active.pop(job_id)
        entry.phases = tuple(item for item in entry.phases if item.phase_seq != phase.phase_seq)
        entry.staged_phases = ()
        entry.phase_in_flight = True
        self._in_flight[job_id] = entry
        try:
            raw = phase.on_phase(entry.job, self._now_us)
        except BaseException:
            entry = self._in_flight.pop(job_id)
            entry.phases = ()
            entry.staged_phases = ()
            entry.phase_in_flight = False
            self._record_terminal(entry.job, status="failed", settled_at_us=self._now_us, result=None)
            self._refresh_pending = True
            raise
        # A transaction rolled back by the callback may have replaced the in-flight entry.
        entry = self._in_flight.pop(job_id)
        if isinstance(raw, SettlementOutcome):
            entry.phases = ()
            entry.staged_phases = ()
            entry.phase_in_flight = False
            event = self._record_terminal(
                entry.job,
                status=raw.status,
                settled_at_us=self._now_us,
                result=raw.result,
            )
            self._refresh_pending = True
            return event
        if entry.staged_phases:
            entry.phases = tuple(
                sorted((*entry.phases, *entry.staged_phases), key=lambda item: (item.at_us, item.phase_seq))
            )
        entry.staged_phases = ()
        entry.phase_in_flight = False
        self._active[job_id] = entry
        self._refresh_pending = True
        return None

    def _settle_active(self, job_id: str) -> SettlementEvent:
        entry = self._active.pop(job_id)
        self._in_flight[job_id] = entry
        settlement_seq_before = self._settlement_seq
        try:
            if entry.device is not None and entry.step_applied_at_us is None:
                entry.device.step_to(us_to_seconds(self._now_us))
                entry.step_applied_at_us = self._now_us
            raw = entry.on_settle(entry.job, self._now_us) if entry.on_settle is not None else None
        except BaseException:
            self._active[job_id] = entry
            if entry.step_applied_at_us is not None or (
                entry.deadline_source is not None and self._settlement_seq != settlement_seq_before
            ):
                self._refresh_pending = True
            raise
        finally:
            self._in_flight.pop(job_id, None)
        entry.phases = ()
        entry.staged_phases = ()
        entry.phase_in_flight = False
        if isinstance(raw, SettlementOutcome):
            status, result = raw.status, raw.result
        else:
            status, result = "completed", raw
        event = self._record_terminal(entry.job, status=status, settled_at_us=self._now_us, result=result)
        self._refresh_pending = True
        return event

    def _record_terminal(
        self,
        job: DeadlineJob,
        *,
        status: TerminalStatus,
        settled_at_us: int,
        result: object,
    ) -> SettlementEvent:
        self._settlement_seq += 1
        done = DeadlineJob(
            job_id=job.job_id,
            device_id=job.device_id,
            admission_seq=job.admission_seq,
            admitted_at_us=job.admitted_at_us,
            deadline_us=job.deadline_us,
            status=status,
            settled_at_us=settled_at_us,
            settlement_seq=self._settlement_seq,
            metadata=job.metadata,
        )
        event = SettlementEvent(
            job_id=done.job_id,
            device_id=done.device_id,
            admission_seq=done.admission_seq,
            settlement_seq=self._settlement_seq,
            deadline_us=done.deadline_us,
            settled_at_us=settled_at_us,
            status=status,
            applied=True,
            duplicate=False,
            stale=False,
            result=result,
        )
        self._terminal[done.job_id] = done
        self._terminal_events[done.job_id] = event
        return event
