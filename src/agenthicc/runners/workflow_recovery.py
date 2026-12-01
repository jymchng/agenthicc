"""Durable workflow recovery coordination (PRD-170).

The checkpoint store owns bytes on disk; this module owns the decision about
which records are recoverable and how a checkpoint becomes one session-bound
``WorkflowRunHandle``.  Keeping that decision outside ``TUISession`` lets the
TUI, headless runner, and future session-service clients share the same
fail-closed rules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from agenthicc.runners.workflow_checkpoint_store import (
    WorkflowCheckpointStore,
)
from agenthicc.runners.workflow_stack import WorkflowFrame, workflow_child_policy
from agenthicc.workflows.checkpoint import (
    CheckpointValidationError,
    WorkflowCheckpoint,
    context_from_payload,
    resolve_workflow_checkpoint_topology,
    workflow_fingerprint,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from agenthicc.kernel.state import WorkflowFrameRecord
    from agenthicc.runners.session_conversation import SessionConversation
    from agenthicc.runners.workflow_handle import WorkflowRunHandle
    from agenthicc.runners.workflow_stack import WorkflowStack
    from agenthicc.workflows.plugin import WorkflowPlugin
    from agenthicc.workflows.registry import WorkflowRegistry

__all__ = [
    "RECOVERABLE_WORKFLOW_STATUSES",
    "RUN_ID_PREFIX_MIN",
    "RunIdMatch",
    "WorkflowRecoveryChain",
    "WorkflowRecoveryCoordinator",
    "WorkflowRecoveryLinkError",
    "WorkflowRecoveryRecord",
    "linked_workflow_recovery",
    "match_run_id",
    "recovered_workflow_frames",
    "run_id_ref",
    "workflow_recovery_leaves",
]

RECOVERABLE_WORKFLOW_STATUSES = frozenset({"running", "pausing", "paused", "resuming"})

RUN_ID_PREFIX_MIN: Final = 6
"""The fewest characters of a run id ``/workflow resume`` accepts as a prefix."""

_RUN_ID_REF_LENGTH: Final = 8


def run_id_ref(run_id: str) -> str:
    """The text that names a run in a sentence and in ``/workflow resume`` (UXR-04).

    One spelling for both: the first eight characters, which the command
    accepts as a prefix of the run id.
    """
    return run_id[:_RUN_ID_REF_LENGTH]


@dataclass(frozen=True, slots=True)
class RunIdMatch:
    """How a typed run id relates to the known run ids."""

    #: The one run the text names, exactly or as a long enough unique prefix.
    run_id: str | None = None
    #: Every run the text could mean when it is a prefix of more than one.
    candidates: tuple[str, ...] = ()
    #: The text is a prefix of a run id but shorter than :data:`RUN_ID_PREFIX_MIN`.
    too_short: bool = False


def match_run_id(requested: str, known: Iterable[str]) -> RunIdMatch:
    """Resolve *requested* against *known*: an exact id, else a unique prefix of 6+ characters.

    One rule for the top-level run and for the child workflow of a stack, so
    the two cannot drift. An ambiguous prefix selects nothing and names its
    candidates; a prefix that is too short is refused even when it is unique.
    """
    text = requested.strip()
    ids = sorted(set(known))
    if text in ids:
        return RunIdMatch(run_id=text)
    folded = text.casefold()
    prefixed = (
        tuple(run_id for run_id in ids if run_id.casefold().startswith(folded)) if text else ()
    )
    if not prefixed:
        return RunIdMatch()
    if len(text) < RUN_ID_PREFIX_MIN:
        return RunIdMatch(too_short=True)
    if len(prefixed) > 1:
        return RunIdMatch(candidates=prefixed)
    return RunIdMatch(run_id=prefixed[0])


@dataclass(frozen=True)
class WorkflowRecoveryRecord:
    """Safe inspection result for one workflow checkpoint."""

    run_id: str
    checkpoint: WorkflowCheckpoint | None = None
    error_code: str | None = None
    error: str | None = None
    interrupted: bool = False
    tool_tail_needs_repair: bool = False
    session_id: str = ""
    fallback_error: dict[str, object] | None = None

    @property
    def recoverable(self) -> bool:
        """Whether the record can be offered to a resume command."""
        return (
            self.checkpoint is not None
            and self.checkpoint.status in RECOVERABLE_WORKFLOW_STATUSES
            and self.checkpoint.context_ready
            and self.checkpoint.resumable is not False
            and self.error_code is None
        )

    @property
    def diagnostic_only(self) -> bool:
        """Whether this record explains a failure but cannot be resumed."""
        return not self.recoverable

    @property
    def workflow_name(self) -> str:
        """Return a safe workflow name for UI diagnostics."""
        if self.checkpoint is not None:
            return self.checkpoint.workflow_name
        value = self.fallback_error.get("workflow_name") if self.fallback_error else None
        return value if isinstance(value, str) else ""

    @property
    def conversation_id(self) -> str:
        """Return the durable conversation identity, if one was loaded."""
        if self.checkpoint is not None:
            return self.checkpoint.conversation_id
        return self.session_id

    @property
    def intent(self) -> str:
        """Return the bounded original intent stored in the checkpoint."""
        return self.checkpoint.intent if self.checkpoint is not None else ""

    @property
    def phase_index(self) -> int:
        """Return the last durably entered phase index."""
        if self.checkpoint is not None:
            return self.checkpoint.phase_index
        value = self.fallback_error.get("phase_index") if self.fallback_error else None
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    @property
    def checkpoint_revision(self) -> int:
        """Return the monotonic checkpoint revision."""
        if self.checkpoint is not None:
            return self.checkpoint.revision
        value = self.fallback_error.get("record_revision") if self.fallback_error else None
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    @property
    def activity_timestamp(self) -> float:
        """Return the durable activity time used for latest-run selection.

        Invalid timestamps sort as the oldest for deterministic ordering.
        """
        checkpoint = self.checkpoint
        if checkpoint is None:
            return 0.0
        value = getattr(checkpoint, "updated_at", checkpoint.created_at)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        timestamp = float(value)
        return timestamp if math.isfinite(timestamp) else 0.0

    @property
    def journal_cursor(self) -> int:
        """Return the provider-memory journal cursor recorded by the checkpoint."""
        return self.checkpoint.conversation_cursor if self.checkpoint is not None else 0

    @property
    def plugin_fingerprint(self) -> str:
        """Return the saved plugin topology fingerprint."""
        if self.checkpoint is not None:
            return self.checkpoint.plugin_fingerprint
        value = self.fallback_error.get("plugin_fingerprint") if self.fallback_error else None
        return value if isinstance(value, str) else ""

    @property
    def provider_profile(self) -> str:
        """Return the saved non-secret provider profile identity."""
        return self.checkpoint.provider_profile if self.checkpoint is not None else ""

    @property
    def workspace_root(self) -> str:
        """Return the saved canonical workspace identity."""
        return self.checkpoint.workspace_root if self.checkpoint is not None else ""

    @property
    def current_phase(self) -> str | None:
        """Return the last durably entered phase, if available."""
        if self.checkpoint is not None:
            return self.checkpoint.current_phase
        value = self.fallback_error.get("phase") if self.fallback_error else None
        return value if isinstance(value, str) else None

    @property
    def status(self) -> str:
        """Return the persisted status or ``invalid`` for corrupt records."""
        return self.checkpoint.status if self.checkpoint is not None else "failed"

    @property
    def pause_reason(self) -> str:
        """Return the structured pause disposition, if present."""
        if self.checkpoint is not None:
            return self.checkpoint.pause_reason
        return "diagnostic_only" if self.fallback_error is not None else "none"

    @property
    def failure_kind(self) -> str | None:
        """Return the structured failure kind, if present."""
        if self.checkpoint is not None:
            return self.checkpoint.failure_kind
        value = self.fallback_error.get("failure_kind") if self.fallback_error else None
        return value if isinstance(value, str) else None

    @property
    def failure_retryable(self) -> bool | None:
        """Return the independent provider retry disposition, if recorded."""
        if self.checkpoint is not None:
            return self.checkpoint.failure_retryable
        value = self.fallback_error.get("failure_retryable") if self.fallback_error else None
        return value if isinstance(value, bool) else None

    @property
    def failure_provider(self) -> str | None:
        """Return the redacted provider identifier, if recorded."""
        if self.checkpoint is not None:
            return self.checkpoint.failure_provider
        value = self.fallback_error.get("failure_provider") if self.fallback_error else None
        return value if isinstance(value, str) else None

    @property
    def failure_model(self) -> str | None:
        """Return the redacted model identifier, if recorded."""
        if self.checkpoint is not None:
            return self.checkpoint.failure_model
        value = self.fallback_error.get("failure_model") if self.fallback_error else None
        return value if isinstance(value, str) else None

    @property
    def failure_status_code(self) -> int | None:
        """Return the provider HTTP status, if recorded."""
        if self.checkpoint is not None:
            return self.checkpoint.failure_status_code
        value = self.fallback_error.get("failure_status_code") if self.fallback_error else None
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    @property
    def checkpoint_diagnostic(self) -> str:
        """Why this run resumes from an earlier state than it reached (PRD-279).

        Non-empty when the newest state could not be saved and the checkpoint
        on disk is the resume point. Such a record is still recoverable.
        """
        fallback = self.fallback_error
        if (
            self.checkpoint is None
            or fallback is None
            or fallback.get("resume_checkpoint_revision") != self.checkpoint.revision
        ):
            return ""
        message = fallback.get("failure_message")
        return message[:512] if isinstance(message, str) else ""

    @property
    def display_error(self) -> str:
        """Return a bounded user-facing diagnostic without sensitive payloads."""
        if self.error:
            return self.error
        if self.fallback_error is not None:
            message = self.fallback_error.get("failure_message")
            if isinstance(message, str) and message:
                return message[:512]
        return "workflow checkpoint is not recoverable"


@dataclass(frozen=True, slots=True)
class WorkflowRecoveryChain:
    """An ordered set of valid checkpoints and a possible missing ancestor."""

    records: tuple[WorkflowRecoveryRecord, ...]
    missing_parent_run_id: str | None = None


class WorkflowRecoveryLinkError(CheckpointValidationError):
    def __init__(self, code: str, message: str, run_ids: tuple[str, ...]) -> None:
        super().__init__(message)
        self.code = code
        self.run_ids = run_ids


def linked_workflow_recovery(
    records: Sequence[WorkflowRecoveryRecord], selected: WorkflowRecoveryRecord, *, max_depth: int
) -> WorkflowRecoveryChain:
    """Resolve parent links without claiming or running any checkpoint."""
    known = {record.run_id: record for record in records}
    upward: list[WorkflowRecoveryRecord] = []
    visited: set[str] = set()
    cursor = selected
    while True:
        if cursor.run_id in visited:
            raise WorkflowRecoveryLinkError(
                "workflow_link_cycle",
                "The checkpoint stack contains a parent-link cycle.",
                tuple(item.run_id for item in upward),
            )
        if cursor.checkpoint is None or not cursor.recoverable:
            raise WorkflowRecoveryLinkError(
                "workflow_parent_invalid",
                f"Parent run {cursor.run_id!r} is not recoverable.",
                tuple(item.run_id for item in upward),
            )
        visited.add(cursor.run_id)
        upward.append(cursor)
        parent = cursor.checkpoint.parent_run_id
        if len(upward) - 1 > max_depth:
            raise WorkflowRecoveryLinkError(
                "workflow_stack_depth",
                "The saved stack exceeds the configured depth.",
                tuple(item.run_id for item in upward),
            )
        if parent is None or parent not in known:
            return WorkflowRecoveryChain(tuple(reversed(upward)), parent)
        cursor = known[parent]


def workflow_recovery_leaves(
    records: Sequence[WorkflowRecoveryRecord],
) -> list[WorkflowRecoveryRecord]:
    """Offer recoverable children before the checkpoints waiting for them."""
    parents = {
        record.checkpoint.parent_run_id
        for record in records
        if record.checkpoint is not None and record.recoverable
    }
    return [record for record in records if record.recoverable and record.run_id not in parents]


def recovered_workflow_frames(
    chain: WorkflowRecoveryChain,
    stack: WorkflowStack,
    registry: WorkflowRegistry,
    persisted: tuple[WorkflowFrameRecord, ...],
) -> tuple[WorkflowFrame, ...]:
    """Reconstruct the runtime chain without claiming runs or invoking the provider."""
    frames: list[WorkflowFrame] = []
    first = chain.records[0].checkpoint
    assert first is not None
    first_frame = next((row for row in persisted if row.frame_id == first.frame_id), None)
    if first.parent_run_id is None and first_frame is not None:
        virtual = next(
            (
                row
                for row in persisted
                if row.frame_id == first_frame.parent_frame_id and row.depth == 0
            ),
            None,
        )
        if virtual is not None:
            frames.append(
                replace(
                    stack.base,
                    frame_id=virtual.frame_id,
                    workflow_name=virtual.workflow_name,
                    status="suspended",
                )
            )
    policy = stack.base.policy
    for record in chain.records:
        checkpoint = record.checkpoint
        assert checkpoint is not None
        definition = registry.get(checkpoint.workflow_name)
        if definition is None:
            raise ValueError(f"Workflow {checkpoint.workflow_name!r} is no longer loaded.")
        parent = frames[-1] if frames else None
        if parent is not None or checkpoint.origin != "selection":
            policy = workflow_child_policy(definition, policy)
        frames.append(
            WorkflowFrame(
                checkpoint.frame_id,
                checkpoint.workflow_name,
                checkpoint.run_id,
                parent.frame_id if parent is not None else None,
                checkpoint.origin,
                checkpoint.intent,
                len(frames),
                policy,
                "paused" if record is chain.records[-1] else "suspended",
                definition,
                phase=checkpoint.current_phase,
                awaiting_child=checkpoint.pause_reason == "workflow_call",
            )
        )
    return tuple(frames)


class WorkflowRecoveryCoordinator:
    """Inspect, validate, claim, and rehydrate one session's workflow runs."""

    def __init__(
        self,
        session_id: str,
        *,
        checkpoint_store: WorkflowCheckpointStore | None = None,
    ) -> None:
        self.store = checkpoint_store or WorkflowCheckpointStore(session_id)
        if self.store.session_id != session_id:
            raise ValueError("checkpoint store belongs to a different session")
        self.session_id = session_id

    def inspect(
        self,
        *,
        workflow_registry: "WorkflowRegistry | None" = None,
        conversation: "SessionConversation | None" = None,
        provider_profile: str | None = None,
        workspace_root: str | None = None,
        include_terminal: bool = False,
        max_stack_depth: int = 4,
    ) -> list[WorkflowRecoveryRecord]:
        """Return deterministic recovery records for this session.

        Invalid records are retained in the result so callers can display a
        useful diagnostic and leave the checkpoint available for inspection or
        explicit reset. Terminal records are omitted by default.
        """
        records: list[WorkflowRecoveryRecord] = []
        for run_id in self.store.list_run_ids():
            try:
                checkpoint = self.store.load(run_id)
            except (CheckpointValidationError, ValueError) as exc:
                records.append(
                    WorkflowRecoveryRecord(
                        run_id=run_id,
                        session_id=self.session_id,
                        error_code="checkpoint_corrupt",
                        error=str(exc),
                    )
                )
                continue
            if checkpoint is None:
                try:
                    fallback = self.store.load_recovery_error(run_id)
                except (CheckpointValidationError, ValueError) as exc:
                    records.append(
                        WorkflowRecoveryRecord(
                            run_id=run_id,
                            session_id=self.session_id,
                            error_code="recovery_diagnostic_corrupt",
                            error=str(exc),
                        )
                    )
                    continue
                if fallback is not None:
                    records.append(
                        WorkflowRecoveryRecord(
                            run_id=run_id,
                            session_id=self.session_id,
                            error_code="recovery_diagnostic_only",
                            fallback_error=fallback,
                        )
                    )
                continue
            if not include_terminal and checkpoint.status not in RECOVERABLE_WORKFLOW_STATUSES:
                # A terminal checkpoint may have a companion diagnostic from
                # a failed terminal write. Keep that diagnostic visible even
                # though the terminal checkpoint itself is not resumable.
                try:
                    fallback = self.store.load_recovery_error(run_id)
                except (CheckpointValidationError, ValueError):
                    fallback = None
                # A note that an earlier checkpoint was a resume point says
                # nothing about a run that has since ended.
                if fallback is not None and fallback.get("resumable") is not True:
                    records.append(
                        WorkflowRecoveryRecord(
                            run_id=run_id,
                            checkpoint=checkpoint,
                            session_id=self.session_id,
                            error_code="recovery_diagnostic_only",
                            fallback_error=fallback,
                        )
                    )
                continue

            error_code: str | None = None
            error: str | None = None
            if checkpoint.status in RECOVERABLE_WORKFLOW_STATUSES:
                if not checkpoint.context_ready:
                    error_code = "context_not_ready"
                    error = (
                        "workflow failed before a typed checkpoint context was initialized; "
                        "the saved diagnostic is not resumable"
                    )
                else:
                    error_code, error = self._validate_recovery(
                        checkpoint,
                        workflow_registry=workflow_registry,
                        conversation=conversation,
                        provider_profile=provider_profile,
                        workspace_root=workspace_root,
                    )
            try:
                fallback = self.store.load_recovery_error(run_id)
            except (CheckpointValidationError, ValueError):
                fallback = None
            if fallback is not None and fallback.get("resumable") is True:
                # The newest state was lost, not the run: this checkpoint is
                # the resume point the diagnostic names. A note about another
                # revision describes a write that has since been superseded.
                if fallback.get("resume_checkpoint_revision") != checkpoint.revision:
                    fallback = None
            elif fallback is not None and fallback.get("resumable") is False:
                error_code = "recovery_diagnostic_only"
                fallback_message = fallback.get("failure_message")
                error = (
                    fallback_message[:512]
                    if isinstance(fallback_message, str)
                    else "the latest workflow failure could not be checkpointed"
                )
            records.append(
                WorkflowRecoveryRecord(
                    run_id=run_id,
                    session_id=self.session_id,
                    checkpoint=checkpoint,
                    error_code=error_code,
                    error=error,
                    interrupted=checkpoint.status in {"running", "resuming"},
                    tool_tail_needs_repair=(
                        conversation is not None and conversation.journal.resume_state() is not None
                    ),
                    fallback_error=fallback,
                )
            )

        invalid_links: dict[str, WorkflowRecoveryLinkError] = {}
        for record in records:
            if record.recoverable:
                try:
                    linked_workflow_recovery(records, record, max_depth=max_stack_depth)
                except WorkflowRecoveryLinkError as exc:
                    invalid_links.update(dict.fromkeys(exc.run_ids, exc))
        records = [
            replace(
                record,
                error_code=invalid_links[record.run_id].code,
                error=str(invalid_links[record.run_id]),
            )
            if record.run_id in invalid_links
            else record
            for record in records
        ]
        records.sort(
            key=lambda item: (
                -item.activity_timestamp,
                -item.checkpoint_revision,
                item.run_id,
            )
        )
        return records

    def recoverable(
        self,
        *,
        workflow_registry: "WorkflowRegistry | None" = None,
        conversation: "SessionConversation | None" = None,
        provider_profile: str | None = None,
        workspace_root: str | None = None,
    ) -> list[WorkflowRecoveryRecord]:
        """Return only valid records eligible for `/workflow resume`."""
        return [
            record
            for record in self.inspect(
                workflow_registry=workflow_registry,
                conversation=conversation,
                provider_profile=provider_profile,
                workspace_root=workspace_root,
            )
            if record.recoverable
        ]

    def select_for_resume(
        self,
        *,
        workflow_name: str | None = None,
        workflow_registry: "WorkflowRegistry | None" = None,
        conversation: "SessionConversation | None" = None,
        provider_profile: str | None = None,
        workspace_root: str | None = None,
        max_stack_depth: int = 4,
    ) -> WorkflowRecoveryRecord | None:
        """Select one current recoverable run for a resume operation.

        Selection is intentionally separate from :meth:`rehydrate`: callers
        may use this method to render a choice, while rehydration reloads the
        checkpoint and claims it immediately before execution.  A non-empty
        recovery record with no safe resume is an error, never an implicit
        invitation to start a replacement workflow.
        """
        records = self.inspect(
            workflow_registry=workflow_registry,
            conversation=conversation,
            provider_profile=provider_profile,
            workspace_root=workspace_root,
            max_stack_depth=max_stack_depth,
        )
        candidates = workflow_recovery_leaves(records)
        if len(candidates) > 1:
            choices = ", ".join(record.run_id for record in candidates[:8])
            suffix = " …" if len(candidates) > 8 else ""
            raise ValueError(
                "multiple recoverable workflows are present; select one explicitly: "
                f"{choices}{suffix}"
            )
        if candidates:
            selected = candidates[0]
            if workflow_name is not None and selected.workflow_name != workflow_name:
                chain = linked_workflow_recovery(records, selected, max_depth=max_stack_depth)
                if not any(item.workflow_name == workflow_name for item in chain.records) and not (
                    workflow_name == "default"
                    and chain.records[0].checkpoint is not None
                    and chain.records[0].checkpoint.origin != "selection"
                ):
                    raise ValueError(
                        f"session has recoverable workflow {selected.workflow_name!r} "
                        f"(run {selected.run_id}); it cannot be replaced implicitly by "
                        f"{workflow_name!r}"
                    )
            return selected

        invalid = [record for record in records if not record.recoverable]
        if invalid:
            matching = [record for record in invalid if record.workflow_name == workflow_name]
            record = matching[0] if matching else invalid[0]
            raise ValueError(
                f"workflow recovery is unavailable for run {record.run_id!r}: "
                f"{record.error_code or 'not_recoverable'}: {record.display_error}"
            )
        return None

    def select_latest_for_resume(
        self,
        *,
        workflow_registry: "WorkflowRegistry | None" = None,
        conversation: "SessionConversation | None" = None,
        provider_profile: str | None = None,
        workspace_root: str | None = None,
        max_stack_depth: int = 4,
    ) -> WorkflowRecoveryRecord | None:
        """Select the newest eligible run for omitted-ID resume.

        Selection does not claim or mutate a run. The caller must rehydrate
        through the normal guarded path, which reloads and validates the
        checkpoint immediately before execution.
        """
        records = self.inspect(
            workflow_registry=workflow_registry,
            conversation=conversation,
            provider_profile=provider_profile,
            workspace_root=workspace_root,
            max_stack_depth=max_stack_depth,
        )
        candidates = workflow_recovery_leaves(records)
        if candidates:
            return candidates[0]

        invalid = [record for record in records if not record.recoverable]
        if invalid:
            record = invalid[0]
            raise ValueError(
                f"workflow recovery is unavailable for run {record.run_id!r}: "
                f"{record.error_code or 'not_recoverable'}: {record.display_error}"
            )
        return None

    def rehydrate(
        self,
        record: WorkflowRecoveryRecord,
        *,
        workflow: type[WorkflowPlugin],
        conversation: "SessionConversation",
        browser_manager: object | None = None,
        owner_id: str | None = None,
    ) -> "WorkflowRunHandle":
        """Claim and restore one checkpoint into the supplied session memory.

        ``inspect()`` intentionally returns a snapshot so it can be used by a
        picker without holding a filesystem lock.  A snapshot can therefore be
        older than the checkpoint by the time the user selects it (for example,
        after another client paused, completed, or reset the run).  Never
        rehydrate the snapshot itself: acquire the run claim first, reload the
        latest atomic checkpoint, and make the lifecycle decision from those
        bytes.  This is what makes repeated resume attempts safe instead of a
        one-shot operation tied to the first discovery pass.
        """
        # A record with a validation error remains fail-closed.  A valid
        # record is still only a selection hint: its checkpoint bytes are
        # reloaded below because the revision may have advanced since
        # discovery.
        if not record.recoverable or record.checkpoint is None:
            raise ValueError(record.display_error)
        if owner_id is not None:
            self.store.acquire_claim(record.run_id, owner_id)
        try:
            from agenthicc.runners.workflow_handle import WorkflowRunHandle

            # The inspected record is only a selection hint.  The store's
            # atomic load is the source of truth for every resume cycle.
            checkpoint = self.store.load(record.run_id)
            if checkpoint is None:
                raise ValueError(f"workflow checkpoint {record.run_id!r} no longer exists")
            if checkpoint.status not in RECOVERABLE_WORKFLOW_STATUSES:
                raise ValueError(
                    f"workflow run {record.run_id!r} is no longer recoverable "
                    f"(status={checkpoint.status!r})"
                )
            if checkpoint.conversation_id != conversation.conversation_id:
                raise ValueError("workflow checkpoint belongs to a different session conversation")

            # The picker record is intentionally only a snapshot. Revalidate
            # the latest bytes against the workflow supplied by the caller so
            # a topology/profile edit between inspection and Enter cannot be
            # turned into a resume with stale coordinates.
            from agenthicc.workflows.registry import WorkflowRegistry

            latest_registry = WorkflowRegistry()
            latest_registry.register(workflow)
            validation_code, validation_error = self._validate_recovery(
                checkpoint,
                workflow_registry=latest_registry,
                conversation=conversation,
                provider_profile=None,
                workspace_root=None,
            )
            if validation_code is not None:
                raise ValueError(
                    f"workflow recovery validation failed: {validation_code}: "
                    f"{validation_error or 'checkpoint is not recoverable'}"
                )

            # Reconcile the provider-facing message projection before the
            # workflow adds its resume instruction. Completed tool results are
            # already durable and are not executed again; only an unanswered
            # tail is synthesized by the canonical memory repair hook.
            journal = conversation.journal
            incomplete = journal.resume_state()
            if incomplete is not None:
                try:
                    repair = getattr(conversation.memory, "ensure_valid_and_persist", None)
                    if callable(repair):
                        repair()
                    else:
                        conversation.memory.ensure_valid()
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(
                        "conversation_tool_tail_invalid: saved tool-call history "
                        f"could not be repaired ({type(exc).__name__}: {exc})"
                    ) from exc
                # This selection is not proof that the resumed workflow has
                # completed. Keep the turn discoverable if the process dies
                # between rehydration and the next provider step; a terminal
                # ``turn_recovered`` marker belongs after the resumed work.
                journal.turn_recovery_started(incomplete.turn_id)

            handle = WorkflowRunHandle.from_checkpoint(
                checkpoint,
                workflow=workflow,
                conversation=conversation,
                checkpoint_store=self.store,
                browser_manager=browser_manager,
                recover_interrupted=checkpoint.status in {"running", "resuming"},
            )
            if owner_id is not None:
                handle.claim_owner_id = owner_id
            try:
                note = self.store.load_recovery_error(record.run_id)
            except (CheckpointValidationError, ValueError):
                note = None
            message = note.get("failure_message") if note is not None else None
            if (
                note is not None
                and note.get("resume_checkpoint_revision") == checkpoint.revision
                and isinstance(message, str)
            ):
                handle.checkpoint_diagnostic = message[:512]
            return handle
        except Exception:
            if owner_id is not None:
                self.store.release_claim(record.run_id, owner_id)
            raise

    def discard(
        self,
        record: WorkflowRecoveryRecord,
        *,
        reason: str = "reset by user",
        owner_id: str | None = None,
    ) -> WorkflowCheckpoint:
        """Persist an auditable terminal discard for a valid checkpoint.

        Incompatible but structurally valid checkpoints must remain inspectable
        after reset. A corrupt checkpoint has no trustworthy payload to turn
        into a terminal record and is therefore rejected rather than deleted.
        """
        checkpoint = record.checkpoint
        if checkpoint is None:
            raise ValueError(record.display_error)
        if checkpoint.conversation_id != self.session_id:
            raise ValueError("workflow checkpoint belongs to a different session")
        if owner_id is not None:
            self.store.acquire_claim(record.run_id, owner_id)
        try:
            discarded = replace(
                checkpoint,
                status="discarded",
                reason=reason[:512],
                revision=checkpoint.revision + 1,
            )
            self.store.save(discarded)
            return discarded
        finally:
            if owner_id is not None:
                self.store.release_claim(record.run_id, owner_id)

    @staticmethod
    def _validate_recovery(
        checkpoint: WorkflowCheckpoint,
        *,
        workflow_registry: "WorkflowRegistry | None",
        conversation: "SessionConversation | None",
        provider_profile: str | None,
        workspace_root: str | None,
    ) -> tuple[str | None, str | None]:
        if workflow_registry is not None:
            workflow = workflow_registry.get(checkpoint.workflow_name)
            if workflow is None:
                return (
                    "plugin_not_loaded",
                    f"workflow {checkpoint.workflow_name!r} is not loaded",
                )
            if workflow_fingerprint(workflow) != checkpoint.plugin_fingerprint:
                return (
                    "plugin_fingerprint_mismatch",
                    f"workflow {checkpoint.workflow_name!r} changed since this run was saved",
                )
            try:
                topology = resolve_workflow_checkpoint_topology(workflow, checkpoint.context)
            except (CheckpointValidationError, TypeError, ValueError) as exc:
                # A dynamic workflow without enough persisted selector
                # metadata cannot give phase_index a trustworthy meaning.
                return (
                    "checkpoint_topology_metadata_missing",
                    "saved workflow topology cannot be reconstructed safely: "
                    f"{type(exc).__name__}: {exc}",
                )
            has_topology_metadata = bool(
                checkpoint.topology_version
                or checkpoint.topology_fingerprint
                or checkpoint.topology_profile
                or checkpoint.topology_phase_names
            )
            if has_topology_metadata:
                if (
                    checkpoint.topology_version != topology.topology_version
                    or checkpoint.topology_fingerprint != topology.topology_fingerprint
                    or checkpoint.topology_profile != topology.profile
                    or checkpoint.topology_phase_names != topology.phase_names
                ):
                    return (
                        "checkpoint_topology_mismatch",
                        "saved checkpoint topology differs from the active workflow topology "
                        f"(saved_version={checkpoint.topology_version!r}, "
                        f"current_version={topology.topology_version!r}, "
                        f"saved_profile={checkpoint.topology_profile!r}, "
                        f"current_profile={topology.profile!r})",
                    )
            if checkpoint.current_phase is not None:
                try:
                    expected_index = topology.index_for(checkpoint.current_phase)
                except CheckpointValidationError:
                    return (
                        "checkpoint_topology_mismatch",
                        f"saved phase {checkpoint.current_phase!r} is not in the active workflow "
                        "topology",
                    )
                if expected_index != checkpoint.phase_index:
                    return (
                        "checkpoint_phase_index_mismatch",
                        "checkpoint phase index does not match the active workflow topology "
                        f"(saved={checkpoint.phase_index}, expected={expected_index})",
                    )
            if conversation is not None:
                try:
                    restored = context_from_payload(
                        checkpoint.context,
                        memory=conversation.memory,
                        workflow=workflow,
                    )
                except (CheckpointValidationError, TypeError, ValueError) as exc:
                    error_code = (
                        "custom_context_codec_missing"
                        if checkpoint.context.get("kind") == "CustomContext"
                        and not callable(getattr(workflow, "checkpoint_context_from_payload", None))
                        else "context_restore_failed"
                    )
                    return (
                        error_code,
                        f"saved workflow context cannot be restored: {type(exc).__name__}: {exc}",
                    )
                context_run_id = getattr(restored, "run_id", None)
                if context_run_id is not None and context_run_id != checkpoint.run_id:
                    return (
                        "context_identity_mismatch",
                        "saved workflow context has a different run id",
                    )
                identity_resolver = getattr(
                    workflow, "checkpoint_context_owner_workflow_name", None
                )
                if callable(identity_resolver):
                    try:
                        context_workflow = identity_resolver(restored)
                    except Exception as exc:  # noqa: BLE001 - plugin codec boundary
                        return (
                            "context_identity_metadata_invalid",
                            "saved workflow context owner identity could not be resolved: "
                            f"{type(exc).__name__}",
                        )
                    if context_workflow is not None and (
                        not isinstance(context_workflow, str) or not context_workflow.strip()
                    ):
                        return (
                            "context_identity_metadata_invalid",
                            "saved workflow context owner identity must be a non-empty string "
                            "or None",
                        )
                    if (
                        isinstance(context_workflow, str)
                        and context_workflow != checkpoint.workflow_name
                    ):
                        return (
                            "context_identity_mismatch",
                            "saved workflow context owner does not match the checkpoint owner",
                        )
                context_phase = getattr(restored, "current_phase", None)
                if not isinstance(context_phase, str) or not context_phase:
                    state = getattr(restored, "state", None)
                    state_name = getattr(state, "name", None)
                    if isinstance(state_name, str) and state_name.lower() not in {
                        "complete",
                        "exited",
                        "failed",
                    }:
                        context_phase = state_name.lower()
                if (
                    checkpoint.current_phase is not None
                    and isinstance(context_phase, str)
                    and context_phase != checkpoint.current_phase
                ):
                    return (
                        "checkpoint_phase_mismatch",
                        "checkpoint phase does not match the saved workflow context",
                    )
                context_iteration = getattr(restored, "phase_iteration", None)
                if (
                    isinstance(context_iteration, int)
                    and context_iteration != checkpoint.phase_iteration
                ):
                    return (
                        "checkpoint_iteration_mismatch",
                        "checkpoint iteration does not match the saved workflow context",
                    )
        if conversation is not None and conversation.cursor < checkpoint.conversation_cursor:
            return (
                "conversation_cursor_mismatch",
                "session conversation is older than the workflow checkpoint",
            )
        if (
            provider_profile is not None
            and checkpoint.provider_profile
            and checkpoint.provider_profile != provider_profile
        ):
            return (
                "provider_profile_mismatch",
                f"checkpoint requires provider profile {checkpoint.provider_profile!r}",
            )
        if (
            workspace_root is not None
            and checkpoint.workspace_root
            and checkpoint.workspace_root != workspace_root
        ):
            return (
                "workspace_mismatch",
                "checkpoint belongs to a different workspace root",
            )
        return None, None
