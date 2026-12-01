"""Session-owned workflow lifecycle handle (PRD-156)."""

from __future__ import annotations

import hashlib
import re
import time
import uuid
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Literal

from agenthicc.runners.failure_kinds import exception_chain
from agenthicc.runners.failure_trace import record_advisory_failure
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
from agenthicc.runners.prompt_contract import PromptContract
from agenthicc.workflows.checkpoint import (
    MAX_PHASE_COUNTERS,
    CheckpointValidationError,
    WorkflowCheckpoint,
    WorkflowCheckpointTopology,
    context_from_payload,
    context_to_payload,
    resolve_workflow_checkpoint_topology,
    validate_phase_counter,
    workflow_fingerprint,
)

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from agenthicc.runners.workflow_stack import FrameOrigin
    from agenthicc.workflows.plugin import WorkflowPlugin

__all__ = ["WorkflowFailureKind", "WorkflowRunHandle", "WorkflowLifecycle"]

WorkflowLifecycle = Literal[
    "running",
    "pausing",
    "paused",
    "resuming",
    "complete",
    "failed",
    "discarded",
]


#: Pause reasons that mean the person (or a workflow call) paused the run. Any
#: other reason is the failure kind that stopped it (:attr:`WorkflowRunHandle.stopped`).
_PAUSED_BY_CHOICE = frozenset({"none", "escape", "workflow_call", "process_interrupted"})


class WorkflowFailureKind(str, Enum):
    """Stable failure categories persisted in workflow checkpoints."""

    PROVIDER_TRANSIENT = "provider_transient"
    PROVIDER_CONFIGURATION = "provider_configuration"
    PROVIDER_REQUEST = "provider_request"
    PROVIDER_HISTORY = "provider_history"
    TOOL_TRANSIENT = "tool_transient"
    PHASE_EXECUTION = "phase_execution"
    USER_CANCELLED = "user_cancelled"
    PROCESS_INTERRUPTED = "process_interrupted"
    CONFIGURATION = "configuration"
    TIMEOUT = "timeout"
    CHECKPOINT_SERIALIZATION = "checkpoint_serialization"
    CHECKPOINT_STORAGE = "checkpoint_storage"
    WORKFLOW_INVARIANT = "workflow_invariant"
    PLUGIN_INCOMPATIBLE = "plugin_incompatible"
    WORKFLOW_ERROR = "workflow_error"


def _optional_attribute(value: object, name: str, default: object = None) -> object:
    """Read extension metadata without adding an untyped dynamic call."""
    try:
        return object.__getattribute__(value, name)
    except AttributeError:
        return default


@dataclass(frozen=True, slots=True)
class WorkflowFailureDisposition:
    """Sanitized, two-axis classification of one workflow failure.

    ``retryable`` describes whether the identical provider request may be
    sent automatically.  It deliberately does not decide whether the
    workflow can be resumed: that decision remains a property of the typed
    context and checkpoint store on :class:`WorkflowRunHandle`.
    """

    kind: str
    retryable: bool
    provider: str | None = None
    model: str | None = None
    status_code: int | None = None


def _exception_chain(error: object) -> tuple[BaseException, ...]:
    """The chain of *error* when it is an exception (a failure may also be a plain message)."""
    return exception_chain(error) if isinstance(error, BaseException) else ()


def _failure_status_code(error: object) -> int | None:
    for candidate in _exception_chain(error):
        value = _optional_attribute(candidate, "status_code")
        if isinstance(value, int) and not isinstance(value, bool) and 100 <= value <= 599:
            return value
        response = _optional_attribute(candidate, "response")
        response_status = _optional_attribute(response, "status_code")
        if (
            isinstance(response_status, int)
            and not isinstance(response_status, bool)
            and 100 <= response_status <= 599
        ):
            return response_status
    # Phase contexts often retain only the bounded exception text. Recover a
    # status from the standard transport prefixes without treating arbitrary
    # numbers in a prompt or tool result as HTTP metadata.
    text = str(error)
    match = re.search(
        r"(?:status[_ ]?code|error code|transporterror|http)\s*[:=]?\s*(\d{3})",
        text,
        flags=re.IGNORECASE,
    )
    if match:
        status = int(match.group(1))
        if 100 <= status <= 599:
            return status
    return None


def _safe_identifier(value: object) -> str | None:
    """Keep only short provider/model identifiers, never request payloads."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 128:
        return None
    if not re.fullmatch(r"[A-Za-z0-9._:/@+-]+", value):
        return None
    return value


def _failure_identifiers(error: object) -> tuple[str | None, str | None]:
    """Extract safe provider/model labels from exception metadata or text."""
    import re as _re

    provider: str | None = None
    model: str | None = None
    candidates: tuple[object, ...] = _exception_chain(error) or (error,)
    for candidate in candidates:
        provider = provider or _safe_identifier(
            _optional_attribute(candidate, "provider")
            or _optional_attribute(candidate, "provider_name")
        )
        model = model or _safe_identifier(
            _optional_attribute(candidate, "model") or _optional_attribute(candidate, "model_id")
        )
        text = str(candidate)
        if provider is None:
            match = _re.search(r"\bprovider\s*=\s*['\"]?([A-Za-z0-9._:/@+-]+)", text)
            if match:
                provider = _safe_identifier(match.group(1))
        if model is None:
            match = _re.search(
                r"(?:['\"]model['\"]|\bmodel(?:_id)?)\s*[:=]\s*['\"]?"
                r"([A-Za-z0-9._:/@+-]+)",
                text,
            )
            if match:
                model = _safe_identifier(match.group(1))
    return provider, model


def classify_workflow_failure(
    error: object,
    *,
    default_kind: WorkflowFailureKind | str = WorkflowFailureKind.WORKFLOW_ERROR,
) -> WorkflowFailureDisposition:
    """Classify provider retryability independently from workflow recovery.

    HTTP 400--499 (except 429) are never retried.  Configuration-shaped
    failures such as an unsupported model, profile, endpoint, or credentials
    receive ``provider_configuration``; other non-retryable provider requests
    receive ``provider_request``.  A malformed provider conversation is
    classified as ``provider_history`` so callers can apply the stricter
    history-repair policy.  The function is deliberately wording-tolerant and
    uses status/exception metadata before bounded text markers.
    """
    text = " ".join(str(item).lower() for item in (_exception_chain(error) or (error,)))
    status = _failure_status_code(error)
    provider, model = _failure_identifiers(error)
    requested = (
        default_kind.value if isinstance(default_kind, WorkflowFailureKind) else str(default_kind)
    )
    history_markers = (
        "conversation history",
        "tool call history",
        "tool-call history",
        "message history",
        "invalid message",
        "malformed conversation",
        "missing tool result",
    )
    configuration_markers = (
        "model not found",
        "unknown model",
        "unsupported model",
        "model_access_denied",
        "model access denied",
        "invalid model",
        "invalid profile",
        "unknown profile",
        "invalid endpoint",
        "unsupported endpoint",
        "invalid api key",
        "invalid api_key",
        "authentication",
        "unauthorized",
        "credential",
        "configuration",
    )
    if any(marker in text for marker in history_markers):
        kind = WorkflowFailureKind.PROVIDER_HISTORY.value
        retryable = False
    elif status is not None and 400 <= status < 500 and status != 429:
        kind = (
            WorkflowFailureKind.PROVIDER_CONFIGURATION.value
            if status in {401, 403, 404}
            or any(marker in text for marker in configuration_markers)
            or (status == 400 and model is not None)
            else WorkflowFailureKind.PROVIDER_REQUEST.value
        )
        retryable = False
    elif status == 429 or status is not None and status >= 500:
        kind = WorkflowFailureKind.PROVIDER_TRANSIENT.value
        retryable = True
    elif any(
        marker in text
        for marker in (
            "timeout",
            "timed out",
            "connection",
            "rate limit",
            "temporarily unavailable",
        )
    ):
        kind = WorkflowFailureKind.PROVIDER_TRANSIENT.value
        retryable = True
    elif requested in {
        WorkflowFailureKind.PROVIDER_TRANSIENT.value,
        WorkflowFailureKind.TOOL_TRANSIENT.value,
    }:
        kind = requested
        retryable = requested == WorkflowFailureKind.PROVIDER_TRANSIENT.value
    else:
        kind = (
            requested
            if requested in {item.value for item in WorkflowFailureKind}
            else WorkflowFailureKind.WORKFLOW_ERROR.value
        )
        retryable = False
    return WorkflowFailureDisposition(
        kind=kind,
        retryable=retryable,
        provider=provider,
        model=model,
        status_code=status,
    )


def _normalize_failure_kind(kind: WorkflowFailureKind | str) -> str:
    """Convert extension-provided labels to the stable persisted vocabulary."""
    value = kind.value if isinstance(kind, WorkflowFailureKind) else str(kind)
    try:
        return WorkflowFailureKind(value).value
    except ValueError:
        return WorkflowFailureKind.WORKFLOW_ERROR.value


@dataclass
class WorkflowRunHandle:
    """Durable workflow identity and context, referencing session memory."""

    run_id: str
    workflow_name: str
    conversation: SessionConversation
    original_intent: str
    plugin_fingerprint: str
    checkpoint_store: WorkflowCheckpointStore
    frame_id: str = ""
    parent_run_id: str | None = None
    origin: FrameOrigin = "selection"
    workflow: type[WorkflowPlugin] | None = None
    context: object | None = None
    lifecycle: WorkflowLifecycle = "running"
    current_phase: str | None = None
    phase_index: int = 0
    phase_iteration: int = 0
    phase_invocation: str = ""
    _resume_phase_invocation: bool = field(default=False, init=False, repr=False)
    checkpoint_revision: int = 0
    #: False only once a failure found neither a way to save this run nor an
    #: earlier checkpoint to resume from. A failed write alone never clears it
    #: (PRD-279): the next save is attempted, and success sets it again.
    checkpoint_supported: bool = True
    #: Why the newest state is not on disk, while the run is paused on an
    #: earlier checkpoint. Empty when the last save succeeded. Never persisted
    #: in a checkpoint; the store keeps it beside the checkpoint it refers to.
    checkpoint_diagnostic: str = ""
    #: Counters of the current phase that a resume must not restart, by name
    #: (PRD-279). Saved with every checkpoint; cleared when the phase changes.
    phase_progress: dict[str, int] = field(default_factory=dict)
    pause_requested: bool = False
    active_turn_id: str | None = None
    continuation_messages: list[str] = field(default_factory=list)
    last_error: str = ""
    created_at: float = field(default_factory=time.time)
    browser_manager: object | None = None
    provider_profile: str = ""
    provider_profile_fingerprint: str = ""
    provider_profile_origin: str = ""
    provider_profile_history: tuple[str, ...] = ()
    workspace_root: str = ""
    cache_contract_version: str = ""
    cache_epoch: str = ""
    stable_prompt_fingerprint: str = ""
    dynamic_prompt_fingerprint: str = ""
    cache_provider_capability: str = ""
    cache_status: str = ""
    cache_invalidation_reason: str = ""
    # The bootstrap context is sufficient to identify a run, but not to
    # resume a specialized runner. It becomes true when a runner attaches its
    # typed context or a rehydrated checkpoint has already passed validation.
    context_ready: bool = False
    pause_reason: str = "none"
    failure_kind: str | None = None
    failure_message: str | None = None
    failure_retryable: bool | None = None
    failure_provider: str | None = None
    failure_model: str | None = None
    failure_status_code: int | None = None
    last_safe_boundary: str | None = None
    error_revision: int = 0
    topology_version: str = ""
    topology_fingerprint: str = ""
    topology_profile: str = ""
    topology_phase_names: tuple[str, ...] = ()
    claim_owner_id: str | None = field(default=None, repr=False)
    #: Called after the phase or lifecycle changes, so presentation can follow
    #: (the TUI status line's workflow segment). Never persisted.
    on_change: Callable[[WorkflowRunHandle], None] | None = field(
        default=None, repr=False, compare=False
    )
    #: The attempt at the current phase, and the attempts the phase allows, as its
    #: runner counts them (``0`` until it counts one). Presentation only: never
    #: persisted, and a resumed phase starts its budget again (PRD-275).
    phase_attempt: int = field(default=0, repr=False, compare=False)
    phase_attempt_limit: int = field(default=0, repr=False, compare=False)
    #: The latest resume gave the phase a fresh attempt budget after attempts were spent.
    attempt_budget_restored: bool = field(default=False, repr=False, compare=False)
    #: The lifecycle presentation last saw, and how many changes it has seen.
    _seen_lifecycle: str = field(default="", init=False, repr=False, compare=False)
    lifecycle_changes: int = field(default=0, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._seen_lifecycle = self.lifecycle

    @classmethod
    def create(
        cls,
        *,
        run_id: str,
        workflow: type[WorkflowPlugin],
        conversation: SessionConversation,
        intent: str,
        checkpoint_store: WorkflowCheckpointStore,
        browser_manager: object | None = None,
        provider_profile: str = "",
        provider_profile_fingerprint: str = "",
        workspace_root: str = "",
        frame_id: str | None = None,
        parent_run_id: str | None = None,
        origin: FrameOrigin = "selection",
    ) -> "WorkflowRunHandle":
        """Create a handle for a new workflow run."""
        return cls(
            run_id=run_id,
            frame_id=frame_id or run_id,
            parent_run_id=parent_run_id,
            origin=origin,
            workflow_name=str(getattr(workflow, "name", workflow.__name__)),
            conversation=conversation,
            original_intent=intent,
            plugin_fingerprint=workflow_fingerprint(workflow),
            checkpoint_store=checkpoint_store,
            workflow=workflow,
            browser_manager=browser_manager,
            provider_profile=provider_profile,
            provider_profile_fingerprint=provider_profile_fingerprint,
            provider_profile_origin=provider_profile or "<legacy execution settings>",
            provider_profile_history=(provider_profile or "<legacy execution settings>",),
            workspace_root=workspace_root,
        )

    def select_provider_profile(self, profile_name: str, fingerprint: str) -> None:
        """Record a validated provider binding selected for workflow resume."""
        previous_label = self.provider_profile or "<legacy execution settings>"
        selected_label = profile_name or "<legacy execution settings>"
        if not self.provider_profile_origin:
            self.provider_profile_origin = previous_label
        history = self.provider_profile_history or (previous_label,)
        if history[-1] != selected_label:
            history = (*history, selected_label)[-32:]
        self.provider_profile = profile_name
        self.provider_profile_fingerprint = fingerprint
        self.provider_profile_history = history

    def attach_context(self, context: object) -> None:
        """Attach the typed context created by a runner."""
        self.context = context
        self.context_ready = True

    def attach_bootstrap_context(self, context: object) -> None:
        """Attach an identity-only context before runner construction.

        A bootstrap context makes setup failures attributable to a durable run,
        but is intentionally not considered sufficient for resume until the
        runner attaches its specialized context.
        """
        self.context = context
        self.context_ready = False

    @property
    def resumable(self) -> bool:
        """Whether this run currently has the prerequisites for resume.

        Resumability is a workflow capability, not an exception classification.
        A ``ValueError``, provider error, tool error, timeout, cancellation, or
        an unknown workflow exception follows the same decision: if the runner
        attached a valid typed context and the checkpoint store is available,
        the failure can be paused and resumed.  The property deliberately does
        not inspect ``failure_kind``.
        """
        return self.context_ready and self.context is not None and self.checkpoint_supported

    def set_checkpoint_topology(self, topology: WorkflowCheckpointTopology) -> None:
        """Attach the run's active topology metadata to this handle."""
        if topology.workflow_name != self.workflow_name:
            raise CheckpointValidationError(
                "checkpoint topology workflow name does not match the run handle"
            )
        self.topology_version = topology.topology_version
        self.topology_fingerprint = topology.topology_fingerprint
        self.topology_profile = topology.profile
        self.topology_phase_names = topology.phase_names

    def _resolve_checkpoint_topology(self) -> WorkflowCheckpointTopology | None:
        """Resolve and remember the graph for the currently attached context."""
        if self.workflow is None or self.context is None:
            return None
        payload = context_to_payload(self.context, workflow=self.workflow)
        topology = resolve_workflow_checkpoint_topology(self.workflow, payload)
        self.set_checkpoint_topology(topology)
        return topology

    def sync_context_cursor(self) -> bool:
        """Synchronize the handle with the latest forward context cursor.

        A provider error can escape from a runner before its normal phase-loop
        boundary calls :meth:`update_phase`.  In that window the typed context
        may already identify the active phase while the handle still contains
        the bootstrap phase.  Failure finalization must checkpoint the active
        phase, not the workflow's initial default.

        This helper is deliberately forward-only.  It will not turn a stale
        or partially restored context into an implicit rewind.  Backward
        movement is owned by an explicit evidence-invalidation/reconciliation
        decision in the workflow runner.
        """
        context = self.context
        if context is None:
            return False

        phase_value = getattr(context, "current_phase", None)
        phase_from_context = phase_value.strip().lower() if isinstance(phase_value, str) else ""
        state = getattr(context, "state", None)
        state_name = getattr(state, "name", None)
        try:
            topology = self._resolve_checkpoint_topology()
        except (CheckpointValidationError, TypeError, ValueError):
            # Keep the typed cursor available for the failure diagnostic. The
            # subsequent checkpoint build remains strict and will fail closed
            # rather than persisting an index whose topology is unknown.
            topology = None
        phase_names = (
            list(topology.phase_names)
            if topology is not None
            else [
                str(getattr(candidate, "name", "")).strip().lower()
                for candidate in tuple(getattr(self.workflow, "phases", ()))
            ]
        )
        phase_from_state = state_name.strip().lower() if isinstance(state_name, str) else ""
        # Some custom typed contexts expose both fields but use an enum whose
        # member names are not the declarative PhaseSpec names. Prefer that
        # enum only when it maps to the workflow graph; otherwise use the
        # explicit current_phase cursor rather than losing a valid later phase.
        phase = (
            phase_from_state
            if phase_from_state and (not phase_names or phase_from_state in phase_names)
            else phase_from_context
        )
        if not phase:
            return False
        if phase_names and phase not in phase_names:
            return False
        candidate_index = phase_names.index(phase) if phase in phase_names else self.phase_index
        if self.current_phase is not None and candidate_index < self.phase_index:
            return False

        changed = self.current_phase != phase or self.phase_index != candidate_index
        self.current_phase = phase
        self.phase_index = candidate_index
        iteration = getattr(context, "phase_iteration", self.phase_iteration)
        if isinstance(iteration, int) and not isinstance(iteration, bool) and iteration >= 0:
            if iteration != self.phase_iteration:
                changed = True
            self.phase_iteration = iteration
        return changed

    def take_lifecycle_change(self) -> tuple[str, str] | None:
        """``(before, after)`` once per change of lifecycle since presentation last asked.

        Presentation calls this from :attr:`on_change`, which fires many times
        within one lifecycle, so a pause or a resume is reported exactly once.
        """
        before = self._seen_lifecycle
        if before == self.lifecycle:
            return None
        self._seen_lifecycle = self.lifecycle
        self.lifecycle_changes += 1
        return before, self.lifecycle

    @property
    def stopped(self) -> bool:
        """The run is saved because something stopped it, not because the person paused it.

        A failure, a phase that gave up, or a cancelled turn leave the run
        ``paused`` and resumable; the failure kind is its ``pause_reason``.
        """
        if self.lifecycle == "failed":
            return True
        return self.lifecycle == "paused" and self.pause_reason not in _PAUSED_BY_CHOICE

    def note_attempt(self, attempt: int, limit: int) -> None:
        """A phase began attempt *attempt* of *limit* (its runner counts them)."""
        if (attempt, limit) == (self.phase_attempt, self.phase_attempt_limit):
            return
        self.phase_attempt = attempt
        self.phase_attempt_limit = limit
        self._announce()

    def _announce(self) -> None:
        """Tell the presentation listener, if any, that phase or lifecycle moved."""
        listener = self.on_change
        if listener is None:
            return
        try:
            listener(self)
        except Exception:  # noqa: BLE001 - presentation never breaks a workflow
            log.exception("workflow presentation listener failed")

    def is_resuming_phase(self, phase: str | None) -> bool:
        return self._resume_phase_invocation and self.current_phase == phase

    def update_phase(
        self,
        phase: str | None,
        index: int = 0,
        iteration: int = 0,
        *,
        persist: bool = True,
    ) -> None:
        """Publish and, by default, durably persist the current phase.

        Phase entry is the minimum safe recovery boundary.  Every built-in
        runner attaches its typed context before calling this method, so a
        process that disappears inside the phase can resume that exact state
        instead of falling back to the first phase.
        """
        same_phase = self.current_phase == phase
        resume_same_phase = self.is_resuming_phase(phase)
        self._resume_phase_invocation = False
        if not same_phase:
            # Counters belong to the phase that recorded them.
            self.phase_progress.clear()
            self.phase_attempt = self.phase_attempt_limit = 0
        if phase is None:
            self.phase_invocation = ""
        elif (
            not self.phase_invocation
            or not same_phase
            or (self.phase_iteration != iteration and not resume_same_phase)
        ):
            self.phase_invocation = uuid.uuid4().hex
        self.current_phase = phase
        self.phase_index = index
        self.phase_iteration = iteration
        if self.context is not None:
            topology = self._resolve_checkpoint_topology()
            if topology is not None and phase is not None:
                # The caller's index is a progress hint. The named active
                # topology is authoritative, which prevents profile-filtered
                # runs from persisting a registry-relative index.
                self.phase_index = topology.index_for(phase)
        if persist and self.context is not None and self.checkpoint_supported:
            self.persist_checkpoint(reason="phase_started")
        self._announce()

    def phase_counter(self, name: str) -> int:
        """Return a counter the current phase saved, or ``0`` if it saved none.

        A phase re-entered by a resume starts again from its beginning, and a
        counter kept in a local variable starts again with it. A runner whose
        counter must survive (a budget that a restart would refill) reads it
        here and writes it with :meth:`set_phase_counter`.
        """
        return self.phase_progress.get(name, 0)

    def set_phase_counter(self, name: str, value: int) -> None:
        """Record a counter of the current phase and save it with the run.

        The counter is written into the next checkpoint, and one is saved now
        when the run has a context. It is dropped when the run enters another
        phase.
        """
        validate_phase_counter(name, value)
        if name not in self.phase_progress and len(self.phase_progress) >= MAX_PHASE_COUNTERS:
            raise CheckpointValidationError(
                f"a phase may record at most {MAX_PHASE_COUNTERS} counters"
            )
        if self.phase_progress.get(name) == value:
            return
        self.phase_progress[name] = value
        self.persist_checkpoint(reason=f"phase_progress:{name}")

    def claim(self, owner_id: str) -> None:
        """Acquire the durable run lease for this process."""
        self.checkpoint_store.acquire_claim(self.run_id, owner_id)
        self.claim_owner_id = owner_id

    def release_claim(self) -> None:
        """Release this handle's durable run lease, if it owns one."""
        owner_id = self.claim_owner_id
        if owner_id is None:
            return
        self.checkpoint_store.release_claim(self.run_id, owner_id)
        self.claim_owner_id = None

    def record_prompt_contract(self, contract: PromptContract) -> None:
        """Record redacted cache metadata for the next workflow checkpoint."""

        previous_epoch = self.cache_epoch
        previous_stable_fingerprint = self.stable_prompt_fingerprint
        self.cache_contract_version = contract.contract_version
        self.cache_epoch = contract.cache_epoch.value
        self.stable_prompt_fingerprint = contract.stable_fingerprint
        self.dynamic_prompt_fingerprint = contract.dynamic_fingerprint
        self.cache_provider_capability = contract.provider_capability
        self.cache_status = contract.cache_status
        self.cache_invalidation_reason = (
            "initial"
            if not previous_epoch
            else (
                "phase_context_changed"
                if previous_epoch == self.cache_epoch
                else (
                    "stable_contract_changed"
                    if previous_stable_fingerprint != contract.stable_fingerprint
                    else "connection_changed"
                )
            )
        )

    def request_pause(self) -> bool:
        """Request a cooperative pause exactly once."""
        if self.lifecycle not in {"running", "resuming"}:
            return False
        self.pause_requested = True
        self.lifecycle = "pausing"
        return True

    def is_pause_requested(self) -> bool:
        """Return whether cancellation should be interpreted as a pause."""
        return self.pause_requested and self.lifecycle in {"pausing", "paused"}

    def mark_paused(self, *, reason: str = "escape") -> None:
        """Mark the run paused after its checkpoint is durably written."""
        self.lifecycle = "paused"
        self.pause_requested = True
        self.last_error = reason
        self.pause_reason = reason
        self._announce()

    def mark_resuming(self) -> None:
        """Move a paused run into active continuation."""
        if self.lifecycle not in {"paused", "pausing", "resuming"}:
            raise RuntimeError(f"workflow {self.run_id} is not paused")
        self._resume_phase_invocation = True
        self.lifecycle = "resuming"
        self.pause_requested = False
        # The phase is entered again and its runner counts from the first
        # attempt (PRD-275): say so when attempts had been spent.
        self.attempt_budget_restored = self.phase_attempt > 1 and self.phase_attempt_limit > 0
        if self.attempt_budget_restored:
            self.phase_attempt = 1
        self._announce()

    def suspend_for_child(self) -> None:
        """Persist a completed agent turn boundary before a child starts."""
        if not self.checkpoint_supported:
            raise ValueError("This workflow has no resumable checkpoint context.")
        self.mark_paused(reason="workflow_call")
        self.save_checkpoint(reason="workflow_call")
        self.release_claim()

    def mark_terminal(self, status: WorkflowLifecycle, *, error: str = "") -> None:
        """Set a terminal workflow lifecycle."""
        if status not in {"complete", "failed", "discarded"}:
            raise ValueError(f"not a terminal lifecycle: {status}")
        self.lifecycle = status
        self.last_error = error
        self.pause_requested = False
        if status == "complete":
            # A successful resumed run supersedes the previous paused error.
            # Keep the revision counter for audit ordering, but do not publish
            # stale failure metadata on a terminal success checkpoint.
            self.pause_reason = "none"
            self.failure_kind = None
            self.failure_message = None
            self.failure_retryable = None
            self.failure_provider = None
            self.failure_model = None
            self.failure_status_code = None
            self.last_safe_boundary = None
        self._announce()

    @staticmethod
    def _safe_failure_message(error: object) -> str:
        """Return a bounded, single-line diagnostic safe for persistence/UI."""
        from agenthicc.runners.failure_kinds import reported_failure

        # A failed agent turn's exception carries agenthicc's own copy for its
        # failure kind; the provider's text never reaches a checkpoint (TUX-08).
        reported = reported_failure(error) if isinstance(error, BaseException) else None
        text = re.sub(r"\s+", " ", str(reported["message"] if reported else error)).strip()
        # Do not retain common credential-bearing fields if an exception
        # includes a provider request dump. The full exception remains a log
        # concern, never a checkpoint concern.
        text = re.sub(
            r"(?i)(authorization|api[_ -]?key|token|password)\s*[:=]\s*[^,;]+",
            r"\1=[redacted]",
            text,
        )
        return text[:512]

    def _save_failure_diagnostic(
        self, *, error: str, kind: str, resume_from: WorkflowCheckpoint | None = None
    ) -> None:
        """Best-effort durable record for a failure whose state was not saved.

        With *resume_from*, the record says that checkpoint is still the
        resume point; without it, the run cannot be resumed.
        """
        resume_point: dict[str, object] = (
            {"resume_checkpoint_revision": resume_from.revision} if resume_from is not None else {}
        )
        try:
            self.checkpoint_store.save_recovery_error(
                {
                    **resume_point,
                    "run_id": self.run_id,
                    "session_id": self.conversation.conversation_id,
                    "workflow_name": self.workflow_name,
                    "plugin_fingerprint": self.plugin_fingerprint,
                    "intent_digest": hashlib.sha256(
                        self.original_intent.encode("utf-8", errors="replace")
                    ).hexdigest(),
                    "phase": self.current_phase,
                    "phase_index": self.phase_index,
                    "failure_kind": kind,
                    "failure_message": error,
                    "failure_retryable": self.failure_retryable,
                    "failure_provider": self.failure_provider,
                    "failure_model": self.failure_model,
                    "failure_status_code": self.failure_status_code,
                    "record_revision": self.error_revision,
                    "context_ready": self.context_ready,
                    "created_at": time.time(),
                    "updated_at": time.time(),
                }
            )
        except Exception as exc:
            # The in-memory fields and UI event still explain the failure when
            # the filesystem cannot accept even the fallback record; the log says so.
            record_advisory_failure(
                "workflow_handle.save_failure_diagnostic",
                exc,
                session_id=self.conversation.conversation_id,
            )
            return

    def _prepare_context_for_failure_resume(self) -> None:
        """Keep a returned FAILED projection resumable at the active phase.

        Specialized runners commonly use a terminal ``FAILED`` enum as their
        local return value. That enum is a reporting projection, not the
        durable resume cursor: if it were serialized unchanged, the next
        ``resume()`` would see a terminal state and skip the phase loop. The
        handle's phase cursor is authoritative at this boundary, so restore a
        matching enum member when one exists and leave the failure reason as
        diagnostic context.
        """
        context = self.context
        phase = self.current_phase.strip().lower() if isinstance(self.current_phase, str) else ""
        if context is None or not phase:
            return
        current_state = _optional_attribute(context, "state")
        state_type = type(current_state)
        members = _optional_attribute(state_type, "__members__", {})
        candidate = members.get(phase.upper()) if isinstance(members, Mapping) else None
        # Workflow contexts are plugin-defined types; mirror the phase only
        # where the context declares and accepts these attributes. Use setattr
        # to preserve descriptors and plugin-defined assignment behavior.
        if candidate is not None:
            try:
                setattr(context, "state", candidate)  # noqa: B010
            except (AttributeError, TypeError):
                pass
        try:
            setattr(context, "current_phase", phase)  # noqa: B010
        except (AttributeError, TypeError):
            pass

    def finalize_failure(
        self,
        error: object,
        *,
        kind: WorkflowFailureKind | str = WorkflowFailureKind.WORKFLOW_ERROR,
        recoverable: bool = True,
        boundary: str | None = None,
    ) -> WorkflowCheckpoint | None:
        """Persist one idempotent workflow failure disposition.

        Valid typed contexts become ``paused`` and remain eligible for exact
        resume, regardless of the exception category. A context that is
        missing or unsupported becomes a terminal diagnostic with a fallback
        envelope. Repeated callers return without changing a committed
        terminal/paused disposition.

        A failed checkpoint write does not end the run (PRD-279). The write is
        tried once more. If it fails again and an earlier checkpoint of this
        run is on disk, the handle goes back to that checkpoint, the run is
        ``paused``, ``checkpoint_diagnostic`` says which phase and time a
        resume continues from, and that checkpoint is returned. Only a run
        with no checkpoint to go back to becomes ``failed``.

        ``recoverable`` is retained as a source-compatible, deprecated
        argument for older integrations. It is intentionally not used to
        disable resumability: exception classification is diagnostic, while
        the typed-context/checkpoint capability is authoritative.
        """
        normalized_kind = _normalize_failure_kind(kind)
        if self.lifecycle in {"complete", "discarded"}:
            return None
        if self.lifecycle == "failed" and self.failure_kind and self.last_error:
            # A prior finalizer already committed a terminal disposition (and
            # possibly a fallback envelope). Do not replace its more precise
            # storage/invariant diagnostic with a later cleanup message.
            return None
        if self.lifecycle == "paused" and self.failure_kind and self.last_error:
            # A runner, TUI wrapper, timeout handler, and cleanup callback can
            # all observe the same exception.  Once a paused disposition has
            # been committed, preserve its first precise cursor/category even
            # if a later observer classifies the same error differently.
            load_checkpoint = getattr(self.checkpoint_store, "load", None)
            if callable(load_checkpoint):
                try:
                    checkpoint = load_checkpoint(self.run_id)
                    if isinstance(checkpoint, WorkflowCheckpoint):
                        return checkpoint
                except Exception as exc:
                    record_advisory_failure(
                        "workflow_handle.load_paused_checkpoint",
                        exc,
                        session_id=self.conversation.conversation_id,
                    )
            return None

        # Keep the failure checkpoint anchored to the runner's typed cursor.
        # The handle is initialized at the first phase before the runner has
        # had a chance to enter its real phase loop, so relying only on the
        # handle fields can incorrectly save INIT after a later-phase error.
        self.sync_context_cursor()
        safe_error = self._safe_failure_message(error)
        self.last_error = safe_error
        self.failure_kind = normalized_kind
        self.failure_message = safe_error
        disposition = classify_workflow_failure(error, default_kind=normalized_kind)
        # The exception-derived category is authoritative for generic phase
        # wrappers. Explicit provider categories remain stable when a caller
        # already classified the exception before reaching this boundary.
        if normalized_kind in {
            WorkflowFailureKind.WORKFLOW_ERROR.value,
            WorkflowFailureKind.PHASE_EXECUTION.value,
            WorkflowFailureKind.CONFIGURATION.value,
        } or normalized_kind.startswith("provider_"):
            self.failure_kind = disposition.kind
        self.failure_retryable = disposition.retryable
        self.failure_provider = disposition.provider
        self.failure_model = disposition.model
        self.failure_status_code = disposition.status_code
        normalized_kind = self.failure_kind or WorkflowFailureKind.WORKFLOW_ERROR.value
        self.last_safe_boundary = boundary or self.current_phase
        self.pause_reason = normalized_kind
        self.error_revision += 1

        # Keep the legacy parameter source-compatible, but do not let a caller
        # accidentally downgrade an otherwise resumable workflow. All ordinary
        # exception kinds use the same policy; only durable capability decides.
        del recoverable
        if self.context_ready and self.context is not None:
            self._prepare_context_for_failure_resume()
            self.lifecycle = "paused"
            self.pause_requested = True
            # An earlier failed write is not a verdict on this one.
            self.checkpoint_supported = True
            save_error: Exception | None = None
            for _attempt in range(2):
                try:
                    checkpoint = self.save_checkpoint(reason=normalized_kind)
                except Exception as exc:  # noqa: BLE001 - storage and codec errors alike
                    save_error = exc
                    continue
                self._announce()
                return checkpoint
            assert save_error is not None
            checkpoint_failure_kind = (
                WorkflowFailureKind.CHECKPOINT_SERIALIZATION.value
                if isinstance(save_error, (CheckpointValidationError, TypeError, ValueError))
                else WorkflowFailureKind.CHECKPOINT_STORAGE.value
            )
            save_failure = self._safe_failure_message(save_error)
            saved = self._return_to_saved_checkpoint()
            if saved is not None:
                self.checkpoint_diagnostic = (
                    "The latest state could not be saved "
                    f"({type(save_error).__name__}: {save_failure[:160]}); resuming continues "
                    f"from phase {saved.current_phase or 'the saved state'!r} as of "
                    f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(saved.updated_at))}."
                )
                self.last_error = f"{safe_error[:200]}. {self.checkpoint_diagnostic}"
                self.failure_message = self.last_error[:512]
                self._save_failure_diagnostic(
                    error=self.checkpoint_diagnostic[:512],
                    kind=checkpoint_failure_kind,
                    resume_from=saved,
                )
                self._announce()
                return saved
            self.checkpoint_supported = False
            self.lifecycle = "failed"
            self.pause_requested = False
            self.last_error = f"{safe_error}; checkpoint save failed: {save_failure}"
            self.failure_message = self.last_error[:512]
            self._save_failure_diagnostic(
                error=self.failure_message,
                kind=checkpoint_failure_kind,
            )
            self._announce()
            return None

        self.lifecycle = "failed"
        self.pause_requested = False
        self._save_failure_diagnostic(error=safe_error, kind=normalized_kind)
        self._announce()
        return None

    def _return_to_saved_checkpoint(self) -> WorkflowCheckpoint | None:
        """Point this handle at the checkpoint on disk a resume can still start from.

        Called when the newest state could not be written. The run's phase,
        context and counters become the saved ones, so what a resume continues
        from in this process is what it would continue from after a restart.
        ``None`` when no checkpoint of this run is on disk or it cannot be
        resumed; the handle is then unchanged.
        """
        from agenthicc.runners.workflow_recovery import RECOVERABLE_WORKFLOW_STATUSES

        try:
            saved = self.checkpoint_store.load(self.run_id)
            if (
                saved is None
                or saved.status not in RECOVERABLE_WORKFLOW_STATUSES
                or not saved.context_ready
                or saved.resumable is False
            ):
                return None
            context = context_from_payload(
                saved.context, memory=self.conversation.memory, workflow=self.workflow
            )
        except Exception as exc:  # noqa: BLE001 - an unreadable checkpoint is no resume point
            record_advisory_failure(
                "workflow_handle.read_saved_checkpoint",
                exc,
                session_id=self.conversation.conversation_id,
            )
            return None
        self.context = context
        self.context_ready = True
        self.current_phase = saved.current_phase
        self.phase_index = saved.phase_index
        self.phase_iteration = saved.phase_iteration
        self.phase_invocation = saved.phase_invocation
        self.phase_progress = dict(saved.phase_progress)
        self.checkpoint_revision = saved.revision
        self.topology_version = saved.topology_version
        self.topology_fingerprint = saved.topology_fingerprint
        self.topology_profile = saved.topology_profile
        self.topology_phase_names = saved.topology_phase_names
        return saved

    def append_continuation(self, text: str) -> None:
        """Record a queued continuation exactly once in FIFO order."""
        self.continuation_messages.append(text)

    def pop_continuation(self) -> str | None:
        """Claim the oldest queued continuation."""
        if not self.continuation_messages:
            return None
        return self.continuation_messages.pop(0)

    def build_checkpoint(self, *, reason: str = "") -> WorkflowCheckpoint:
        """Build a checkpoint from the current context and journal.

        Checkpoint context has no framework-imposed serialized byte ceiling.
        The context still must use a declared JSON-compatible codec, while
        the checkpoint store and the backing filesystem determine practical
        capacity.
        """
        if self.context is None:
            raise ValueError("cannot checkpoint a workflow before its context exists")
        context_payload = context_to_payload(self.context, workflow=self.workflow)
        topology = self._resolve_checkpoint_topology()
        if topology is not None and self.current_phase is not None:
            self.phase_index = topology.index_for(self.current_phase)
        browser_payload: dict[str, object] = {}
        if self.browser_manager is not None:
            exporter = getattr(self.browser_manager, "checkpoint_payload", None)
            if callable(exporter):
                candidate = exporter()
                if isinstance(candidate, dict):
                    browser_payload = candidate
        return WorkflowCheckpoint(
            run_id=self.run_id,
            frame_id=self.frame_id or self.run_id,
            parent_run_id=self.parent_run_id,
            origin=self.origin,
            workflow_name=self.workflow_name,
            conversation_id=self.conversation.conversation_id,
            intent=self.original_intent,
            status=self.lifecycle,
            current_phase=self.current_phase,
            phase_index=self.phase_index,
            phase_iteration=self.phase_iteration,
            phase_invocation=self.phase_invocation,
            conversation_cursor=self.conversation.cursor,
            context=context_payload,
            plugin_fingerprint=self.plugin_fingerprint,
            revision=self.checkpoint_revision + 1,
            reason=reason or self.last_error,
            browser=browser_payload,
            provider_profile=self.provider_profile,
            provider_profile_fingerprint=self.provider_profile_fingerprint,
            provider_profile_origin=(
                self.provider_profile_origin
                or self.provider_profile
                or "<legacy execution settings>"
            ),
            provider_profile_history=(
                self.provider_profile_history
                or (self.provider_profile or "<legacy execution settings>",)
            ),
            workspace_root=self.workspace_root,
            cache_contract_version=self.cache_contract_version,
            cache_epoch=self.cache_epoch,
            stable_prompt_fingerprint=self.stable_prompt_fingerprint,
            dynamic_prompt_fingerprint=self.dynamic_prompt_fingerprint,
            cache_provider_capability=self.cache_provider_capability,
            cache_status=self.cache_status,
            cache_invalidation_reason=self.cache_invalidation_reason,
            context_ready=self.context_ready,
            pause_reason=self.pause_reason,
            failure_kind=self.failure_kind,
            failure_message=self.failure_message,
            failure_retryable=self.failure_retryable,
            failure_provider=self.failure_provider,
            failure_model=self.failure_model,
            failure_status_code=self.failure_status_code,
            # A typed running checkpoint is also a valid crash-resume
            # boundary. The status gate in WorkflowRecoveryCoordinator keeps
            # terminal checkpoints out of the resume picker.
            resumable=self.resumable,
            last_safe_boundary=self.last_safe_boundary,
            error_revision=self.error_revision,
            topology_version=self.topology_version,
            topology_fingerprint=self.topology_fingerprint,
            topology_profile=self.topology_profile,
            topology_phase_names=self.topology_phase_names,
            phase_progress=dict(self.phase_progress),
        )

    def save_checkpoint(self, *, reason: str = "") -> WorkflowCheckpoint:
        """Atomically persist the current run and update its revision."""
        checkpoint = self.build_checkpoint(reason=reason)
        self.checkpoint_store.save(checkpoint)
        self.checkpoint_supported = True
        self.checkpoint_diagnostic = ""
        delete_recovery_error = getattr(self.checkpoint_store, "delete_recovery_error", None)
        if callable(delete_recovery_error):
            try:
                delete_recovery_error(self.run_id)
            except Exception:
                # The primary checkpoint is already durable. A stale fallback
                # is less harmful than misclassifying this successful save as
                # a storage failure; the recovery coordinator prefers the
                # validated primary record on the next inspection.
                pass
        self.checkpoint_revision = checkpoint.revision
        return checkpoint

    def persist_checkpoint(self, *, reason: str = "") -> WorkflowCheckpoint | None:
        """Persist a recoverable boundary and fail closed on codec errors.

        ``None`` means no context exists, or the run already failed with
        nothing to resume from. A codec or storage error is raised so the
        owning failure finalizer decides what the run can still resume from;
        it must not disappear as a successful transition, and it does not
        switch checkpointing off for the rest of the run.
        """
        if self.context is None or not self.checkpoint_supported:
            return None
        return self.save_checkpoint(reason=reason)

    def persist_context_transition(self, *, reason: str = "phase_transition") -> None:
        """Persist a typed context's newly selected non-terminal state.

        Specialized runners often return the next enum value from a phase
        method before their next loop iteration. This helper closes that small
        crash window without serializing live resources or making the handle a
        second workflow state machine.
        """
        context = self.context
        state = getattr(context, "state", None)
        state_name = getattr(state, "name", None)
        if not isinstance(state_name, str) or state_name.lower() in {
            "complete",
            "exited",
            "failed",
        }:
            return
        phase = state_name.lower()
        self.current_phase = phase
        iteration = getattr(context, "phase_iteration", self.phase_iteration)
        if isinstance(iteration, int) and iteration >= 0:
            self.phase_iteration = iteration
        self.sync_context_cursor()
        self.persist_checkpoint(reason=reason)

    @classmethod
    def from_checkpoint(
        cls,
        checkpoint: WorkflowCheckpoint,
        *,
        workflow: type[WorkflowPlugin],
        conversation: SessionConversation,
        checkpoint_store: WorkflowCheckpointStore,
        browser_manager: object | None = None,
        recover_interrupted: bool = False,
    ) -> "WorkflowRunHandle":
        """Rehydrate a handle and typed context from a validated checkpoint."""
        expected = workflow_fingerprint(workflow)
        if checkpoint.plugin_fingerprint != expected:
            raise ValueError("workflow plugin fingerprint does not match checkpoint")
        if checkpoint.conversation_id != conversation.conversation_id:
            raise ValueError("workflow checkpoint belongs to a different session conversation")
        if conversation.cursor < checkpoint.conversation_cursor:
            raise ValueError("session conversation is older than the workflow checkpoint")
        restored_lifecycle: WorkflowLifecycle = checkpoint.status  # type: ignore[assignment]
        interrupted = recover_interrupted and checkpoint.status in {"running", "resuming"}
        if interrupted:
            restored_lifecycle = "paused"
        handle = cls(
            run_id=checkpoint.run_id,
            frame_id=checkpoint.frame_id,
            parent_run_id=checkpoint.parent_run_id,
            origin=checkpoint.origin,
            workflow_name=checkpoint.workflow_name,
            conversation=conversation,
            original_intent=checkpoint.intent,
            plugin_fingerprint=checkpoint.plugin_fingerprint,
            checkpoint_store=checkpoint_store,
            workflow=workflow,
            lifecycle=(
                "paused" if checkpoint.status in {"paused", "pausing"} else restored_lifecycle
            ),
            current_phase=checkpoint.current_phase,
            phase_index=checkpoint.phase_index,
            phase_iteration=checkpoint.phase_iteration,
            phase_invocation=checkpoint.phase_invocation,
            checkpoint_revision=checkpoint.revision,
            pause_requested=checkpoint.status in {"paused", "pausing"} or interrupted,
            last_error=(
                checkpoint.failure_message
                or checkpoint.reason
                or ("process_interrupted" if interrupted else "")
            ),
            browser_manager=browser_manager,
            provider_profile=checkpoint.provider_profile,
            provider_profile_fingerprint=checkpoint.provider_profile_fingerprint,
            provider_profile_origin=checkpoint.provider_profile_origin,
            provider_profile_history=checkpoint.provider_profile_history,
            workspace_root=checkpoint.workspace_root,
            cache_contract_version=checkpoint.cache_contract_version,
            cache_epoch=checkpoint.cache_epoch,
            stable_prompt_fingerprint=checkpoint.stable_prompt_fingerprint,
            dynamic_prompt_fingerprint=checkpoint.dynamic_prompt_fingerprint,
            cache_provider_capability=checkpoint.cache_provider_capability,
            cache_status=checkpoint.cache_status,
            cache_invalidation_reason=checkpoint.cache_invalidation_reason,
            context_ready=checkpoint.context_ready,
            pause_reason=checkpoint.pause_reason,
            failure_kind=checkpoint.failure_kind,
            failure_message=checkpoint.failure_message,
            failure_retryable=checkpoint.failure_retryable,
            failure_provider=checkpoint.failure_provider,
            failure_model=checkpoint.failure_model,
            failure_status_code=checkpoint.failure_status_code,
            last_safe_boundary=checkpoint.last_safe_boundary,
            error_revision=checkpoint.error_revision,
            topology_version=checkpoint.topology_version,
            topology_fingerprint=checkpoint.topology_fingerprint,
            topology_profile=checkpoint.topology_profile,
            topology_phase_names=checkpoint.topology_phase_names,
            phase_progress=dict(checkpoint.phase_progress),
        )
        if browser_manager is not None:
            importer = getattr(browser_manager, "restore_checkpoint", None)
            if callable(importer):
                importer(checkpoint.browser)
        handle.context = context_from_payload(
            checkpoint.context,
            memory=conversation.memory,
            workflow=workflow,
        )
        # Direct callers of from_checkpoint receive the same topology
        # validation as the recovery coordinator.
        saved_topology = (
            handle.topology_version,
            handle.topology_fingerprint,
            handle.topology_profile,
            handle.topology_phase_names,
        )
        topology = handle._resolve_checkpoint_topology()
        if topology is not None:
            saved_has_topology = bool(
                saved_topology[0] or saved_topology[1] or saved_topology[2] or saved_topology[3]
            )
            if saved_has_topology and saved_topology != (
                topology.topology_version,
                topology.topology_fingerprint,
                topology.profile,
                topology.phase_names,
            ):
                raise ValueError("workflow checkpoint topology does not match its context")
            if checkpoint.current_phase is not None:
                expected_index = topology.index_for(checkpoint.current_phase)
                if expected_index != checkpoint.phase_index:
                    raise ValueError(
                        "workflow checkpoint phase index does not match its active topology"
                    )
        return handle
