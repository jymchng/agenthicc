"""Typed background-session lifecycle models for PRD-141."""

from __future__ import annotations

import math

import time
from dataclasses import dataclass
from enum import Enum
from typing import Mapping


class SessionStatus(str, Enum):
    ATTACHED = "attached"
    HANDOFF_PREPARED = "handoff_prepared"
    QUEUED = "queued"
    STARTING = "starting"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"
    RETRYING = "retrying"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ORPHANED = "orphaned"
    ARCHIVED = "archived"
    DELETED = "deleted"


class ModeApplicationStatus(str, Enum):
    """Resolution state for a session's requested/effective runtime mode."""

    PENDING = "pending"
    APPLIED = "applied"
    FAILED = "failed"


class QueuePriority(str, Enum):
    """Small stable priority vocabulary for background admission."""

    URGENT = "urgent"
    NORMAL = "normal"
    LOW = "low"


class QueueDispatchState(str, Enum):
    """Durable scheduler state, separate from the worker lifecycle status."""

    LEGACY = "legacy"
    PENDING = "pending"
    CLAIMED = "claimed"
    LAUNCHED = "launched"
    STARTED = "started"
    CANCELLED = "cancelled"
    FAILED = "failed"


def _queue_priority(value: object, default: QueuePriority = QueuePriority.NORMAL) -> QueuePriority:
    if isinstance(value, QueuePriority):
        return value
    if isinstance(value, str):
        try:
            return QueuePriority(value)
        except ValueError:
            pass
    return default


def _queue_dispatch_state(
    value: object, default: QueueDispatchState = QueueDispatchState.LEGACY
) -> QueueDispatchState:
    if isinstance(value, QueueDispatchState):
        return value
    if isinstance(value, str):
        try:
            return QueueDispatchState(value)
        except ValueError:
            pass
    return default


def _mode_application_status(
    value: object, default: ModeApplicationStatus
) -> ModeApplicationStatus:
    if isinstance(value, ModeApplicationStatus):
        return value
    if isinstance(value, str):
        try:
            return ModeApplicationStatus(value)
        except ValueError:
            pass
    return default


ACTIVE_STATUSES = frozenset(
    {
        SessionStatus.HANDOFF_PREPARED,
        SessionStatus.QUEUED,
        SessionStatus.STARTING,
        SessionStatus.RUNNING,
        SessionStatus.WAITING_APPROVAL,
        SessionStatus.WAITING_INPUT,
        SessionStatus.RETRYING,
        SessionStatus.CANCELLING,
    }
)
TERMINAL_STATUSES = frozenset(
    {
        SessionStatus.COMPLETED,
        SessionStatus.FAILED,
        SessionStatus.CANCELLED,
        SessionStatus.ORPHANED,
        SessionStatus.ARCHIVED,
        SessionStatus.DELETED,
    }
)
ATTEMPT_HISTORY_LIMIT = 16

_TRANSITIONS: dict[SessionStatus, frozenset[SessionStatus]] = {
    SessionStatus.ATTACHED: frozenset(
        {SessionStatus.HANDOFF_PREPARED, SessionStatus.COMPLETED, SessionStatus.ORPHANED}
    ),
    SessionStatus.HANDOFF_PREPARED: frozenset(
        {SessionStatus.ATTACHED, SessionStatus.RUNNING, SessionStatus.ORPHANED}
    ),
    SessionStatus.QUEUED: frozenset(
        {
            SessionStatus.STARTING,
            SessionStatus.CANCELLING,
            SessionStatus.CANCELLED,
            SessionStatus.ORPHANED,
            SessionStatus.FAILED,
        }
    ),
    SessionStatus.STARTING: frozenset(
        {
            SessionStatus.QUEUED,
            SessionStatus.RUNNING,
            SessionStatus.CANCELLING,
            SessionStatus.ORPHANED,
            SessionStatus.FAILED,
        }
    ),
    SessionStatus.RUNNING: frozenset(
        {
            SessionStatus.ATTACHED,
            SessionStatus.WAITING_APPROVAL,
            SessionStatus.WAITING_INPUT,
            SessionStatus.RETRYING,
            SessionStatus.CANCELLING,
            SessionStatus.COMPLETED,
            SessionStatus.FAILED,
            SessionStatus.ORPHANED,
        }
    ),
    SessionStatus.WAITING_APPROVAL: frozenset(
        {SessionStatus.RUNNING, SessionStatus.CANCELLING, SessionStatus.ATTACHED}
    ),
    SessionStatus.WAITING_INPUT: frozenset(
        {SessionStatus.RUNNING, SessionStatus.CANCELLING, SessionStatus.ATTACHED}
    ),
    SessionStatus.RETRYING: frozenset(
        {
            SessionStatus.QUEUED,
            SessionStatus.STARTING,
            SessionStatus.CANCELLING,
            SessionStatus.ORPHANED,
            SessionStatus.FAILED,
        }
    ),
    SessionStatus.CANCELLING: frozenset({SessionStatus.CANCELLED, SessionStatus.ORPHANED}),
    SessionStatus.COMPLETED: frozenset({SessionStatus.STARTING, SessionStatus.ARCHIVED}),
    SessionStatus.FAILED: frozenset(
        {SessionStatus.RETRYING, SessionStatus.STARTING, SessionStatus.ARCHIVED}
    ),
    SessionStatus.CANCELLED: frozenset({SessionStatus.STARTING, SessionStatus.ARCHIVED}),
    SessionStatus.ORPHANED: frozenset(
        {SessionStatus.STARTING, SessionStatus.CANCELLING, SessionStatus.ARCHIVED}
    ),
    SessionStatus.ARCHIVED: frozenset(
        {SessionStatus.STARTING, SessionStatus.COMPLETED, SessionStatus.FAILED}
    ),
    SessionStatus.DELETED: frozenset(),
}


def legal_transition(current: SessionStatus, target: SessionStatus) -> bool:
    """Return whether *current* may move to *target*."""

    return target in _TRANSITIONS.get(current, frozenset())


def _count(value: object) -> int:
    """A non-negative token count; anything else is 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _amount(value: object) -> float:
    """A non-negative, finite cost in US dollars; anything else is 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    amount = float(value)
    return amount if math.isfinite(amount) and amount > 0 else 0.0


def _string_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return tuple(value)
    return ()


def _status(value: object) -> SessionStatus:
    if isinstance(value, SessionStatus):
        return value
    if isinstance(value, str):
        try:
            return SessionStatus(value)
        except ValueError:
            pass
    return SessionStatus.FAILED


@dataclass(frozen=True)
class BackgroundAttempt:
    """Bounded summary of one finished attempt for a background session."""

    attempt: int
    status: SessionStatus
    started_at: float | None = None
    completed_at: float | None = None
    error: str | None = None
    failure_category: str = ""
    exit_reason: str = ""
    worker_exit_code: int | None = None
    latest_activity: str = ""
    requested_mode_name: str | None = None
    mode_name: str = ""
    mode_application_status: ModeApplicationStatus = ModeApplicationStatus.PENDING
    mode_application_error: str = ""

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "BackgroundAttempt":
        attempt = value.get("attempt", 0)
        started_at = value.get("started_at")
        completed_at = value.get("completed_at")
        error = value.get("error")
        exit_code = value.get("worker_exit_code")
        raw_failure_category = value.get("failure_category")
        raw_exit_reason = value.get("exit_reason")
        raw_latest_activity = value.get("latest_activity")
        raw_requested_mode = value.get("requested_mode_name")
        raw_mode_error = value.get("mode_application_error")
        raw_mode_name = value.get("mode_name")
        mode_name = raw_mode_name[:128] if isinstance(raw_mode_name, str) else ""
        mode_status = _mode_application_status(
            value.get("mode_application_status"),
            ModeApplicationStatus.APPLIED if mode_name else ModeApplicationStatus.PENDING,
        )
        if mode_status is not ModeApplicationStatus.APPLIED or not mode_name:
            mode_name = ""
            if mode_status is ModeApplicationStatus.APPLIED:
                mode_status = ModeApplicationStatus.PENDING
        return cls(
            attempt=attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else 0,
            status=_status(value.get("status")),
            started_at=(
                float(started_at)
                if isinstance(started_at, (int, float)) and not isinstance(started_at, bool)
                else None
            ),
            completed_at=(
                float(completed_at)
                if isinstance(completed_at, (int, float)) and not isinstance(completed_at, bool)
                else None
            ),
            error=error[:2_000] if isinstance(error, str) else None,
            failure_category=raw_failure_category[:128]
            if isinstance(raw_failure_category, str)
            else "",
            exit_reason=raw_exit_reason[:128] if isinstance(raw_exit_reason, str) else "",
            worker_exit_code=(
                exit_code
                if isinstance(exit_code, int) and not isinstance(exit_code, bool)
                else None
            ),
            latest_activity=raw_latest_activity[:512]
            if isinstance(raw_latest_activity, str)
            else "",
            requested_mode_name=raw_requested_mode[:128]
            if isinstance(raw_requested_mode, str)
            else None,
            mode_name=mode_name,
            mode_application_status=mode_status,
            mode_application_error=raw_mode_error[:1_024]
            if isinstance(raw_mode_error, str)
            else "",
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "attempt": self.attempt,
            "status": self.status.value,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "error": self.error,
            "failure_category": self.failure_category,
            "exit_reason": self.exit_reason,
            "worker_exit_code": self.worker_exit_code,
            "latest_activity": self.latest_activity,
            "requested_mode_name": self.requested_mode_name,
            "mode_name": self.mode_name,
            "mode_application_status": self.mode_application_status.value,
            "mode_application_error": self.mode_application_error,
        }

    @classmethod
    def from_session(cls, session: "BackgroundSession") -> "BackgroundAttempt":
        return cls(
            attempt=session.attempt,
            status=session.status,
            started_at=session.attempt_started_at or session.started_at,
            completed_at=session.completed_at,
            error=session.error,
            failure_category=session.failure_category,
            exit_reason=session.exit_reason or session.worker_exit_reason,
            worker_exit_code=session.worker_exit_code,
            latest_activity=session.latest_activity,
            requested_mode_name=session.requested_mode_name,
            mode_name=session.mode_name,
            mode_application_status=session.mode_application_status,
            mode_application_error=session.mode_application_error,
        )


@dataclass(frozen=True)
class PriorityChange:
    """One durable priority audit entry for a background session."""

    previous: QueuePriority
    current: QueuePriority
    changed_at: float
    changed_by: str = "local-user"

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "PriorityChange":
        changed_at = value.get("changed_at")
        changed_by = value.get("changed_by")
        return cls(
            previous=_queue_priority(value.get("previous")),
            current=_queue_priority(value.get("current")),
            changed_at=(
                float(changed_at)
                if isinstance(changed_at, (int, float)) and not isinstance(changed_at, bool)
                else 0.0
            ),
            changed_by=changed_by[:128] if isinstance(changed_by, str) else "local-user",
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "previous": self.previous.value,
            "current": self.current.value,
            "changed_at": self.changed_at,
            "changed_by": self.changed_by,
        }


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """How a background session's worker is configured (AGI-04).

    Recorded once, when the session is created or explicitly relaunched with
    new flags, and reused by every resume and retry. Secret overrides are
    ``KEY=ENV_VAR`` references: only the variable's name is stored, and the
    value is read from the launching process's environment.
    """

    config_path: str | None = None
    set_overrides: tuple[str, ...] = ()
    set_secret_overrides: tuple[str, ...] = ()
    dangerously_skip_permissions: bool = False
    #: ``--effort`` in its stored form; empty when the flag was not given (PRD-267).
    #: A record written before the field existed loads with the empty default.
    effort: str = ""

    def secret_variables(self) -> tuple[tuple[str, str], ...]:
        """``(ENV_VAR, override)`` for each secret reference, in order."""
        pairs: list[tuple[str, str]] = []
        for override in self.set_secret_overrides:
            _key, separator, name = override.partition("=")
            if separator and name.strip():
                pairs.append((name.strip(), override))
        return tuple(pairs)

    def to_dict(self) -> dict[str, object]:
        return {
            "config_path": self.config_path,
            "set_overrides": list(self.set_overrides),
            "set_secret_overrides": list(self.set_secret_overrides),
            "dangerously_skip_permissions": self.dangerously_skip_permissions,
            "effort": self.effort,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "LaunchSpec":
        def strings(key: str) -> tuple[str, ...]:
            raw = value.get(key, ())
            if not isinstance(raw, (list, tuple)):
                return ()
            return tuple(item for item in raw if isinstance(item, str))

        config_path = value.get("config_path")
        effort = value.get("effort")
        return cls(
            config_path=config_path if isinstance(config_path, str) and config_path else None,
            set_overrides=strings("set_overrides"),
            set_secret_overrides=strings("set_secret_overrides"),
            dangerously_skip_permissions=value.get("dangerously_skip_permissions") is True,
            effort=effort if isinstance(effort, str) else "",
        )


@dataclass(frozen=True)
class LiveHandoff:
    """Durable controller authority for a session with one hosted writer."""

    owner_id: str
    generation: int
    request_id: str
    accepted_sequence: int
    expires_at: float

    def to_dict(self) -> dict[str, object]:
        return {
            "owner_id": self.owner_id,
            "generation": self.generation,
            "request_id": self.request_id,
            "accepted_sequence": self.accepted_sequence,
            "expires_at": self.expires_at,
        }

    @classmethod
    def from_mapping(cls, value: object) -> "LiveHandoff | None":
        if not isinstance(value, Mapping):
            return None
        owner_id = value.get("owner_id")
        generation = value.get("generation")
        request_id = value.get("request_id")
        accepted_sequence = value.get("accepted_sequence")
        expires_at = value.get("expires_at")
        if (
            not isinstance(owner_id, str)
            or not 0 < len(owner_id) <= 256
            or type(generation) is not int
            or generation < 0
            or not isinstance(request_id, str)
            or not 0 < len(request_id) <= 128
            or type(accepted_sequence) is not int
            or accepted_sequence < 0
            or not isinstance(expires_at, (int, float))
            or isinstance(expires_at, bool)
            or not math.isfinite(expires_at)
        ):
            return None
        return cls(owner_id, generation, request_id, accepted_sequence, float(expires_at))


@dataclass(frozen=True)
class BackgroundSession:
    """One durable background execution and its recoverable metadata."""

    session_id: str
    title: str
    cwd: str
    workflow_name: str
    intent: str
    status: SessionStatus = SessionStatus.QUEUED
    created_at: float = 0.0
    started_at: float | None = None
    last_active: float = 0.0
    state_changed_at: float = 0.0
    completed_at: float | None = None
    provider: str = ""
    model: str = ""
    source: str = "cli"
    current_phase: str = ""
    phase_history: tuple[str, ...] = ()
    latest_activity: str = "Accepted"
    error: str | None = None
    failure_category: str = ""
    cancellation_reason: str = ""
    exit_reason: str = ""
    resume_marker: str = ""
    approval_request: str = ""
    approval_decision: bool | None = None
    input_request: str = ""
    input_value: str | None = None
    worker_pid: int | None = None
    # PRD-205: detached goal-process lifecycle metadata.  ``worker_pid`` is
    # intentionally retained after exit so operators can correlate the run
    # with logs and the launch response; it is not an assertion that the PID
    # is still alive.
    lease_token: str = ""
    attempt: int = 0
    retry_count: int = 0
    labels: tuple[str, ...] = ()
    pinned: bool = False
    artifact_dir: str = ""
    trash_dir: str = ""
    original_artifact_dir: str = ""
    # Parallel orchestration metadata. Empty values preserve the ordinary
    # background-session contract for non-worker jobs.
    parent_session_id: str = ""
    role: str = ""
    task_id: str = ""
    worktree_id: str = ""
    branch: str = ""
    base_commit: str = ""
    # New lifecycle fields are appended so positional construction of the
    # pre-PRD-205 public dataclass remains source-compatible.
    detached_goal: bool = False
    worker_started_at: float | None = None
    worker_finished_at: float | None = None
    worker_exit_code: int | None = None
    worker_exit_reason: str = ""
    worker_finalization_attempts: int = 0
    worker_cleanup_error: str = ""
    run_id: str = ""
    # PRD-208 deletion lifecycle metadata. These fields are appended to keep
    # positional construction of the historical public dataclass compatible.
    delete_operation_id: str = ""
    delete_phase: str = ""
    delete_error: str = ""
    delete_requested_at: float | None = None
    delete_attempt: int = 0
    # Canonical mode used to construct the session runtime. Appended to retain
    # source compatibility for positional construction of older records.
    mode_name: str = ""
    # Attempt-local fields are appended for compatibility with positional
    # construction and legacy event records.
    attempt_started_at: float | None = None
    attempt_history: tuple[BackgroundAttempt, ...] = ()
    heartbeat_stale: bool = False
    # Requested invocation state is kept separate from the canonical effective
    # mode. Application state is scoped to ``mode_application_attempt``.
    requested_mode_name: str | None = None
    mode_application_status: ModeApplicationStatus = ModeApplicationStatus.PENDING
    mode_application_attempt: int = 0
    mode_application_error: str = ""
    # PRD-225 queue fields are appended to preserve positional construction
    # and to let old event logs replay with the legacy dispatch behavior.
    priority: QueuePriority = QueuePriority.NORMAL
    idempotency_key: str = ""
    owner_id: str = ""
    requested_profile_name: str = ""
    dispatch_state: QueueDispatchState = QueueDispatchState.LEGACY
    dispatch_token: str = ""
    dispatch_claimed_at: float | None = None
    priority_history: tuple[PriorityChange, ...] = ()
    # PRD-227 inbox identities are appended to preserve positional construction
    # of the public dataclass and legacy event records.
    approval_item_id: str = ""
    input_item_id: str = ""
    # PRD-229: bounded JSON receipts contain command IDs, manifest digest,
    # timestamps, exit codes, and result states only (never command/env values).
    environment_receipts: tuple[str, ...] = ()
    # AGX-07 §5.5: provider usage accumulated by the worker across attempts.
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    # AGI-04: a retry is a new session linked to the failed one.
    retried_from: str = ""
    retried_as: str = ""
    live_handoff: LiveHandoff | None = None

    @classmethod
    def create(
        cls,
        session_id: str,
        *,
        title: str,
        cwd: str,
        workflow_name: str,
        intent: str,
        artifact_dir: str = "",
        now: float | None = None,
        parent_session_id: str = "",
        role: str = "",
        task_id: str = "",
        worktree_id: str = "",
        branch: str = "",
        base_commit: str = "",
        run_id: str = "",
        detached_goal: bool = False,
        requested_mode_name: str | None = None,
        priority: QueuePriority | str = QueuePriority.NORMAL,
        idempotency_key: str = "",
        owner_id: str = "",
        requested_profile_name: str = "",
        dispatch_state: QueueDispatchState | str = QueueDispatchState.LEGACY,
        environment_receipts: tuple[str, ...] = (),
    ) -> "BackgroundSession":
        timestamp = time.time() if now is None else now
        return cls(
            session_id=session_id,
            title=title or intent[:80] or "Background session",
            cwd=cwd,
            workflow_name=workflow_name,
            intent=intent,
            created_at=timestamp,
            last_active=timestamp,
            state_changed_at=timestamp,
            artifact_dir=artifact_dir,
            original_artifact_dir=artifact_dir,
            parent_session_id=parent_session_id,
            run_id=run_id,
            role=role,
            detached_goal=detached_goal,
            task_id=task_id,
            worktree_id=worktree_id,
            branch=branch,
            base_commit=base_commit,
            requested_mode_name=(
                requested_mode_name[:128] if isinstance(requested_mode_name, str) else None
            ),
            mode_application_status=ModeApplicationStatus.PENDING,
            priority=_queue_priority(priority),
            idempotency_key=idempotency_key[:256],
            owner_id=owner_id[:256],
            requested_profile_name=requested_profile_name[:128],
            dispatch_state=_queue_dispatch_state(dispatch_state),
            environment_receipts=tuple(environment_receipts[-64:]),
        )

    def evolve(self, **changes: object) -> "BackgroundSession":
        """Return a copy with validated enum/string values normalized."""

        def _str(name: str, current: str) -> str:
            value = changes.get(name, current)
            return value if isinstance(value, str) else current

        def _bounded_str(name: str, current: str, limit: int) -> str:
            value = changes.get(name, current)
            return value[:limit] if isinstance(value, str) else current

        def _float(name: str, current: float | None) -> float | None:
            value = changes.get(name, current)
            return (
                float(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else current
            )

        def _clearable_float(name: str, current: float | None) -> float | None:
            value = changes.get(name, current)
            if value is None:
                return None
            return (
                float(value)
                if isinstance(value, (int, float)) and not isinstance(value, bool)
                else current
            )

        def _int(name: str, current: int | None) -> int | None:
            value = changes.get(name, current)
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else current

        def _optional_int(name: str, current: int | None) -> int | None:
            value = changes.get(name, current)
            if value is None:
                return None
            return int(value) if isinstance(value, int) and not isinstance(value, bool) else current

        def _optional_str(name: str, current: str | None) -> str | None:
            value = changes.get(name, current)
            return value if isinstance(value, str) or value is None else current

        def _bool(name: str, current: bool) -> bool:
            value = changes.get(name, current)
            return value if isinstance(value, bool) else current

        effective_mode = _bounded_str("mode_name", self.mode_name, 128)
        mode_status = _mode_application_status(
            changes.get("mode_application_status", self.mode_application_status),
            self.mode_application_status,
        )
        if (
            "mode_name" in changes
            and "mode_application_status" not in changes
            and effective_mode != self.mode_name
        ):
            # Changing a name is a request to change runtime state, not proof
            # that the worker resolved and durably applied it.
            mode_status = ModeApplicationStatus.PENDING
        if mode_status is not ModeApplicationStatus.APPLIED:
            effective_mode = ""
        elif not effective_mode:
            # An applied state without a canonical mode is not meaningful.
            mode_status = ModeApplicationStatus.PENDING

        def _optional_bool(name: str, current: bool | None) -> bool | None:
            value = changes.get(name, current)
            return value if isinstance(value, bool) or value is None else current

        raw_history = changes.get("attempt_history", self.attempt_history)
        history_items: list[BackgroundAttempt] = []
        if isinstance(raw_history, (list, tuple)):
            for item in raw_history:
                if isinstance(item, BackgroundAttempt):
                    history_items.append(item)
                elif isinstance(item, Mapping):
                    history_items.append(BackgroundAttempt.from_mapping(item))
        history = tuple(history_items[-ATTEMPT_HISTORY_LIMIT:])
        raw_priority_history = changes.get("priority_history", self.priority_history)
        priority_history_items: list[PriorityChange] = []
        if isinstance(raw_priority_history, (list, tuple)):
            for item in raw_priority_history:
                if isinstance(item, PriorityChange):
                    priority_history_items.append(item)
                elif isinstance(item, Mapping):
                    priority_history_items.append(PriorityChange.from_mapping(item))
        priority_history = tuple(priority_history_items[-32:])

        return BackgroundSession(
            session_id=self.session_id,
            title=_str("title", self.title),
            cwd=_str("cwd", self.cwd),
            workflow_name=_str("workflow_name", self.workflow_name),
            intent=_str("intent", self.intent),
            status=_status(changes.get("status", self.status)),
            created_at=_float("created_at", self.created_at) or 0.0,
            started_at=_clearable_float("started_at", self.started_at),
            last_active=_float("last_active", self.last_active) or 0.0,
            state_changed_at=_float("state_changed_at", self.state_changed_at) or 0.0,
            completed_at=_clearable_float("completed_at", self.completed_at),
            provider=_str("provider", self.provider),
            model=_str("model", self.model),
            source=_str("source", self.source),
            current_phase=_str("current_phase", self.current_phase),
            phase_history=_string_tuple(changes.get("phase_history", self.phase_history)),
            latest_activity=_str("latest_activity", self.latest_activity),
            error=_optional_str("error", self.error),
            failure_category=_str("failure_category", self.failure_category),
            cancellation_reason=_str("cancellation_reason", self.cancellation_reason),
            exit_reason=_str("exit_reason", self.exit_reason),
            resume_marker=_str("resume_marker", self.resume_marker),
            approval_request=_str("approval_request", self.approval_request),
            approval_decision=_optional_bool("approval_decision", self.approval_decision),
            approval_item_id=_str("approval_item_id", self.approval_item_id),
            input_request=_str("input_request", self.input_request),
            input_value=_optional_str("input_value", self.input_value),
            input_item_id=_str("input_item_id", self.input_item_id),
            worker_pid=_optional_int("worker_pid", self.worker_pid),
            detached_goal=_bool("detached_goal", self.detached_goal),
            worker_started_at=_clearable_float("worker_started_at", self.worker_started_at),
            worker_finished_at=_clearable_float("worker_finished_at", self.worker_finished_at),
            worker_exit_code=_optional_int("worker_exit_code", self.worker_exit_code),
            worker_exit_reason=_str("worker_exit_reason", self.worker_exit_reason),
            worker_finalization_attempts=_int(
                "worker_finalization_attempts", self.worker_finalization_attempts
            )
            or 0,
            worker_cleanup_error=_str("worker_cleanup_error", self.worker_cleanup_error),
            lease_token=_str("lease_token", self.lease_token),
            attempt=_int("attempt", self.attempt) or 0,
            retry_count=_int("retry_count", self.retry_count) or 0,
            labels=_string_tuple(changes.get("labels", self.labels)),
            pinned=_bool("pinned", self.pinned),
            artifact_dir=_str("artifact_dir", self.artifact_dir),
            trash_dir=_str("trash_dir", self.trash_dir),
            original_artifact_dir=_str("original_artifact_dir", self.original_artifact_dir),
            parent_session_id=_str("parent_session_id", self.parent_session_id),
            run_id=_str("run_id", self.run_id),
            role=_str("role", self.role),
            task_id=_str("task_id", self.task_id),
            worktree_id=_str("worktree_id", self.worktree_id),
            branch=_str("branch", self.branch),
            base_commit=_str("base_commit", self.base_commit),
            delete_operation_id=_str("delete_operation_id", self.delete_operation_id),
            delete_phase=_str("delete_phase", self.delete_phase),
            delete_error=_str("delete_error", self.delete_error),
            delete_requested_at=_clearable_float("delete_requested_at", self.delete_requested_at),
            delete_attempt=_int("delete_attempt", self.delete_attempt) or 0,
            mode_name=effective_mode,
            attempt_started_at=_clearable_float("attempt_started_at", self.attempt_started_at),
            attempt_history=history,
            heartbeat_stale=_bool("heartbeat_stale", self.heartbeat_stale),
            requested_mode_name=(
                _bounded_str("requested_mode_name", self.requested_mode_name or "", 128)
                if changes.get("requested_mode_name", self.requested_mode_name) is not None
                else None
            ),
            mode_application_status=mode_status,
            mode_application_attempt=_int("mode_application_attempt", self.mode_application_attempt)
            or 0,
            mode_application_error=_bounded_str(
                "mode_application_error", self.mode_application_error, 1_024
            ),
            priority=_queue_priority(changes.get("priority", self.priority), self.priority),
            idempotency_key=_bounded_str("idempotency_key", self.idempotency_key, 256),
            owner_id=_bounded_str("owner_id", self.owner_id, 256),
            requested_profile_name=_bounded_str(
                "requested_profile_name", self.requested_profile_name, 128
            ),
            dispatch_state=_queue_dispatch_state(
                changes.get("dispatch_state", self.dispatch_state), self.dispatch_state
            ),
            dispatch_token=_bounded_str("dispatch_token", self.dispatch_token, 128),
            dispatch_claimed_at=_clearable_float("dispatch_claimed_at", self.dispatch_claimed_at),
            priority_history=priority_history,
            environment_receipts=_string_tuple(
                changes.get("environment_receipts", self.environment_receipts)
            )[-64:],
            tokens_in=_count(changes.get("tokens_in", self.tokens_in)),
            tokens_out=_count(changes.get("tokens_out", self.tokens_out)),
            cost_usd=_amount(changes.get("cost_usd", self.cost_usd)),
            retried_from=_bounded_str("retried_from", self.retried_from, 128),
            retried_as=_bounded_str("retried_as", self.retried_as, 128),
            live_handoff=(
                LiveHandoff.from_mapping(changes["live_handoff"])
                if "live_handoff" in changes
                else self.live_handoff
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "session_id": self.session_id,
            "title": self.title,
            "cwd": self.cwd,
            "workflow_name": self.workflow_name,
            "intent": self.intent,
            "status": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "last_active": self.last_active,
            "state_changed_at": self.state_changed_at,
            "completed_at": self.completed_at,
            "provider": self.provider,
            "model": self.model,
            "source": self.source,
            "current_phase": self.current_phase,
            "phase_history": list(self.phase_history),
            "latest_activity": self.latest_activity,
            "error": self.error,
            "failure_category": self.failure_category,
            "cancellation_reason": self.cancellation_reason,
            "exit_reason": self.exit_reason,
            "resume_marker": self.resume_marker,
            "approval_request": self.approval_request,
            "approval_decision": self.approval_decision,
            "approval_item_id": self.approval_item_id,
            "input_request": self.input_request,
            "input_value": self.input_value,
            "input_item_id": self.input_item_id,
            "environment_receipts": list(self.environment_receipts),
            "worker_pid": self.worker_pid,
            "detached_goal": self.detached_goal,
            "worker_started_at": self.worker_started_at,
            "worker_finished_at": self.worker_finished_at,
            "worker_exit_code": self.worker_exit_code,
            "worker_exit_reason": self.worker_exit_reason,
            "worker_finalization_attempts": self.worker_finalization_attempts,
            "worker_cleanup_error": self.worker_cleanup_error,
            "lease_token": self.lease_token,
            "attempt": self.attempt,
            "retry_count": self.retry_count,
            "labels": list(self.labels),
            "pinned": self.pinned,
            "artifact_dir": self.artifact_dir,
            "trash_dir": self.trash_dir,
            "original_artifact_dir": self.original_artifact_dir,
            "parent_session_id": self.parent_session_id,
            "run_id": self.run_id,
            "role": self.role,
            "task_id": self.task_id,
            "worktree_id": self.worktree_id,
            "branch": self.branch,
            "base_commit": self.base_commit,
            "delete_operation_id": self.delete_operation_id,
            "delete_phase": self.delete_phase,
            "delete_error": self.delete_error,
            "delete_requested_at": self.delete_requested_at,
            "delete_attempt": self.delete_attempt,
            "mode_name": self.mode_name,
            "attempt_started_at": self.attempt_started_at,
            "attempt_history": [item.to_dict() for item in self.attempt_history],
            "heartbeat_stale": self.heartbeat_stale,
            "requested_mode_name": self.requested_mode_name,
            "mode_application_status": self.mode_application_status.value,
            "mode_application_attempt": self.mode_application_attempt,
            "mode_application_error": self.mode_application_error,
            "priority": self.priority.value,
            "idempotency_key": self.idempotency_key,
            "owner_id": self.owner_id,
            "requested_profile_name": self.requested_profile_name,
            "dispatch_state": self.dispatch_state.value,
            "dispatch_token": self.dispatch_token,
            "dispatch_claimed_at": self.dispatch_claimed_at,
            "priority_history": [item.to_dict() for item in self.priority_history],
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": self.cost_usd,
            "retried_from": self.retried_from,
            "retried_as": self.retried_as,
            "live_handoff": self.live_handoff.to_dict() if self.live_handoff else None,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "BackgroundSession":
        raw_retried_from = value.get("retried_from")
        raw_retried_as = value.get("retried_as")
        session_id = value.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("background session record has no session_id")

        def _float_or_none(item: object, default: float | None = None) -> float | None:
            return (
                float(item)
                if isinstance(item, (int, float)) and not isinstance(item, bool)
                else default
            )

        def _float_value(item: object, default: float) -> float:
            value = _float_or_none(item)
            return default if value is None else value

        def _int_or_none(item: object, default: int | None = None) -> int | None:
            return int(item) if isinstance(item, int) and not isinstance(item, bool) else default

        def _int_value(item: object, default: int) -> int:
            value = _int_or_none(item)
            return default if value is None else value

        def _optional_str(item: object) -> str | None:
            return item if isinstance(item, str) or item is None else None

        def _optional_bool(item: object) -> bool | None:
            return item if isinstance(item, bool) or item is None else None

        raw_attempt_history = value.get("attempt_history", ())
        attempt_history = (
            tuple(
                BackgroundAttempt.from_mapping(item)
                for item in raw_attempt_history[-ATTEMPT_HISTORY_LIMIT:]
                if isinstance(item, Mapping)
            )
            if isinstance(raw_attempt_history, (list, tuple))
            else ()
        )
        raw_mode_name = value.get("mode_name")
        mode_name = raw_mode_name[:128] if isinstance(raw_mode_name, str) else ""
        raw_requested_mode = value.get("requested_mode_name")
        raw_mode_error = value.get("mode_application_error")
        raw_mode_status = value.get("mode_application_status")
        legacy_mode_status = (
            ModeApplicationStatus.APPLIED if mode_name else ModeApplicationStatus.PENDING
        )
        mode_status = _mode_application_status(raw_mode_status, legacy_mode_status)
        if mode_status is not ModeApplicationStatus.APPLIED:
            mode_name = ""
        elif not mode_name:
            mode_status = ModeApplicationStatus.PENDING
        raw_mode_attempt = value.get("mode_application_attempt")
        mode_attempt = (
            raw_mode_attempt
            if isinstance(raw_mode_attempt, int) and not isinstance(raw_mode_attempt, bool)
            else _int_value(value.get("attempt"), 0)
            if mode_status is ModeApplicationStatus.APPLIED
            else 0
        )
        raw_priority_history = value.get("priority_history", ())
        priority_history = (
            tuple(
                PriorityChange.from_mapping(item)
                for item in raw_priority_history[-32:]
                if isinstance(item, Mapping)
            )
            if isinstance(raw_priority_history, (list, tuple))
            else ()
        )
        raw_idempotency_key = value.get("idempotency_key", "")
        raw_owner_id = value.get("owner_id", "")
        raw_profile_name = value.get("requested_profile_name", "")
        raw_dispatch_token = value.get("dispatch_token", "")

        return cls(
            session_id=session_id,
            title=str(value.get("title", "Background session")),
            cwd=str(value.get("cwd", "")),
            workflow_name=str(value.get("workflow_name", "")),
            intent=str(value.get("intent", "")),
            status=_status(value.get("status")),
            created_at=_float_value(value.get("created_at"), 0.0),
            started_at=_float_or_none(value.get("started_at")),
            last_active=_float_value(value.get("last_active"), 0.0),
            state_changed_at=_float_value(value.get("state_changed_at"), 0.0),
            completed_at=_float_or_none(value.get("completed_at")),
            provider=str(value.get("provider", "")),
            model=str(value.get("model", "")),
            source=str(value.get("source", "cli")),
            current_phase=str(value.get("current_phase", "")),
            phase_history=_string_tuple(value.get("phase_history")),
            latest_activity=str(value.get("latest_activity", "")),
            error=_optional_str(value.get("error")),
            failure_category=str(value.get("failure_category", "")),
            cancellation_reason=str(value.get("cancellation_reason", "")),
            exit_reason=str(value.get("exit_reason", "")),
            resume_marker=str(value.get("resume_marker", "")),
            approval_request=str(value.get("approval_request", "")),
            approval_decision=_optional_bool(value.get("approval_decision")),
            approval_item_id=str(value.get("approval_item_id", "")),
            input_request=str(value.get("input_request", "")),
            input_value=_optional_str(value.get("input_value")),
            input_item_id=str(value.get("input_item_id", "")),
            # ``pid`` was used by early run projections; accept it when
            # replaying a legacy background record, while emitting the typed
            # ``worker_pid`` field for new records.
            worker_pid=_int_or_none(value.get("worker_pid", value.get("pid"))),
            detached_goal=bool(value.get("detached_goal", False)),
            worker_started_at=_float_or_none(value.get("worker_started_at")),
            worker_finished_at=_float_or_none(value.get("worker_finished_at")),
            worker_exit_code=_int_or_none(value.get("worker_exit_code")),
            worker_exit_reason=str(value.get("worker_exit_reason", "")),
            worker_finalization_attempts=_int_value(value.get("worker_finalization_attempts"), 0),
            worker_cleanup_error=str(value.get("worker_cleanup_error", "")),
            lease_token=str(value.get("lease_token", "")),
            attempt=_int_value(value.get("attempt"), 0),
            retry_count=_int_value(value.get("retry_count"), 0),
            labels=_string_tuple(value.get("labels")),
            pinned=bool(value.get("pinned", False)),
            artifact_dir=str(value.get("artifact_dir", "")),
            trash_dir=str(value.get("trash_dir", "")),
            original_artifact_dir=str(value.get("original_artifact_dir", "")),
            parent_session_id=str(value.get("parent_session_id", "")),
            run_id=str(value.get("run_id", "")),
            role=str(value.get("role", "")),
            task_id=str(value.get("task_id", "")),
            worktree_id=str(value.get("worktree_id", "")),
            branch=str(value.get("branch", "")),
            base_commit=str(value.get("base_commit", "")),
            delete_operation_id=str(value.get("delete_operation_id", "")),
            delete_phase=str(value.get("delete_phase", "")),
            delete_error=str(value.get("delete_error", "")),
            delete_requested_at=_float_or_none(value.get("delete_requested_at")),
            delete_attempt=_int_value(value.get("delete_attempt"), 0),
            mode_name=mode_name,
            attempt_started_at=_float_or_none(value.get("attempt_started_at")),
            attempt_history=attempt_history,
            heartbeat_stale=bool(value.get("heartbeat_stale", False)),
            requested_mode_name=raw_requested_mode[:128]
            if isinstance(raw_requested_mode, str)
            else None,
            mode_application_status=mode_status,
            mode_application_attempt=mode_attempt,
            mode_application_error=raw_mode_error[:1_024]
            if isinstance(raw_mode_error, str)
            else "",
            priority=_queue_priority(value.get("priority")),
            idempotency_key=raw_idempotency_key[:256]
            if isinstance(raw_idempotency_key, str)
            else "",
            owner_id=raw_owner_id[:256] if isinstance(raw_owner_id, str) else "",
            requested_profile_name=raw_profile_name[:128]
            if isinstance(raw_profile_name, str)
            else "",
            dispatch_state=_queue_dispatch_state(value.get("dispatch_state")),
            dispatch_token=raw_dispatch_token[:128] if isinstance(raw_dispatch_token, str) else "",
            dispatch_claimed_at=_float_or_none(value.get("dispatch_claimed_at")),
            priority_history=priority_history,
            environment_receipts=_string_tuple(value.get("environment_receipts"))[-64:],
            tokens_in=_count(value.get("tokens_in")),
            tokens_out=_count(value.get("tokens_out")),
            cost_usd=_amount(value.get("cost_usd")),
            retried_from=raw_retried_from[:128] if isinstance(raw_retried_from, str) else "",
            retried_as=raw_retried_as[:128] if isinstance(raw_retried_as, str) else "",
            live_handoff=LiveHandoff.from_mapping(value.get("live_handoff")),
        )
