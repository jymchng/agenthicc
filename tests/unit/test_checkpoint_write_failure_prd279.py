"""A checkpoint write that fails while a run pauses keeps the run resumable (PRD-279, G2).

Real conversation, checkpoint store and recovery coordinator; the only thing
replaced is the store's write, to make it fail.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.runners.tui_session import TUISession
from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
from agenthicc.runners.workflow_handle import WorkflowRunHandle
from agenthicc.runners.workflow_recovery import WorkflowRecoveryCoordinator
from agenthicc.tui.conversation_store import ConversationStore
from agenthicc.workflows.base_runner import BaseWorkflowRunner
from agenthicc.workflows.checkpoint import CheckpointValidationError, WorkflowCheckpoint
from agenthicc.workflows.plugin import PhaseSpec, WorkflowPlugin
from agenthicc.workflows.registry import WorkflowRegistry

pytestmark = pytest.mark.unit

SESSION = "prd-279-write-failure"
RUN = "write-failure-run"


@dataclasses.dataclass
class StepContext:
    intent: str
    run_id: str
    current_phase: str
    phase_iteration: int = 0
    notes: object = ""
    shared_memory: object | None = None


class StepRunner(BaseWorkflowRunner):
    async def run(self, intent: str) -> StepContext:
        raise AssertionError("not run in these tests")

    async def resume(self, context: object) -> object:
        return context


class StepWorkflow(WorkflowPlugin):
    name = "prd279_steps"
    description = "three phases with its own context codec"
    phases = [
        PhaseSpec(name="first", next="second"),
        PhaseSpec(name="second", next="third"),
        PhaseSpec(name="third"),
    ]

    @classmethod
    def build_runner(cls, config: object, mode_manager: object) -> StepRunner:
        return StepRunner()

    @classmethod
    def checkpoint_context_to_payload(cls, context: object) -> dict[str, object] | None:
        if not isinstance(context, StepContext):
            return None
        return {
            "intent": context.intent,
            "run_id": context.run_id,
            "current_phase": context.current_phase,
            "phase_iteration": context.phase_iteration,
            "notes": context.notes,
        }

    @classmethod
    def checkpoint_context_from_payload(
        cls, payload: dict[str, object], memory: object | None = None
    ) -> StepContext:
        iteration = payload["phase_iteration"]
        assert isinstance(iteration, int)
        return StepContext(
            intent=str(payload["intent"]),
            run_id=str(payload["run_id"]),
            current_phase=str(payload["current_phase"]),
            phase_iteration=iteration,
            notes=payload["notes"],
            shared_memory=memory,
        )


class FailingWrites:
    """Make the store's checkpoint write fail a set number of times, counting attempts."""

    def __init__(self, store: WorkflowCheckpointStore, monkeypatch: pytest.MonkeyPatch) -> None:
        self.attempts = 0
        self.failures_left = 0
        self._save = store.save
        monkeypatch.setattr(store, "save", self._write)

    def _write(self, checkpoint: WorkflowCheckpoint) -> Path:
        self.attempts += 1
        if self.failures_left > 0:
            self.failures_left -= 1
            raise OSError(28, "No space left on device")
        return self._save(checkpoint)


@pytest.fixture
def conversation(tmp_path: Path) -> Iterator[SessionConversation]:
    opened = SessionConversation.open(
        SESSION, max_tokens=10_000, journal_path=tmp_path / "journal.jsonl"
    )
    yield opened
    opened.close()


@pytest.fixture
def store(tmp_path: Path) -> WorkflowCheckpointStore:
    return WorkflowCheckpointStore(SESSION, root=tmp_path / "sessions")


def _handle(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> tuple[WorkflowRunHandle, StepContext]:
    handle = WorkflowRunHandle.create(
        run_id=RUN,
        workflow=StepWorkflow,
        conversation=conversation,
        intent="walk three phases",
        checkpoint_store=store,
    )
    context = StepContext("walk three phases", RUN, "first", shared_memory=conversation.memory)
    handle.attach_context(context)
    return handle, context


def _enter(handle: WorkflowRunHandle, context: StepContext, phase: str) -> None:
    context.current_phase = phase
    handle.update_phase(phase, StepWorkflow.phase_names().index(phase), context.phase_iteration)


def _registry() -> WorkflowRegistry:
    registry = WorkflowRegistry()
    registry.register(StepWorkflow)
    return registry


def test_a_failed_write_is_retried_once_and_the_run_pauses_on_the_last_checkpoint(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "first")
    _enter(handle, context, "second")
    saved = store.load(RUN)
    assert saved is not None and saved.current_phase == "second"
    # The run moves on in memory: phase three was never written.
    context.current_phase = "third"
    handle.update_phase("third", 2, 0, persist=False)
    writes = FailingWrites(store, monkeypatch)
    writes.failures_left = 2

    checkpoint = handle.finalize_failure(RuntimeError("the phase gave up"))

    assert writes.attempts == 2, "the write is tried once more, and only once"
    assert checkpoint is not None and checkpoint.revision == saved.revision
    assert handle.lifecycle == "paused" and handle.resumable
    assert handle.checkpoint_supported is True
    # The handle went back to what is on disk, so a resume in this process
    # starts where a resume after a restart would.
    assert handle.current_phase == "second" and handle.phase_index == 1
    restored = handle.context
    assert isinstance(restored, StepContext) and restored.current_phase == "second"
    assert restored is not context and restored.shared_memory is conversation.memory
    assert handle.checkpoint_revision == saved.revision
    diagnostic = handle.checkpoint_diagnostic
    assert diagnostic.startswith("The latest state could not be saved (OSError")
    assert "resuming continues from phase 'second' as of " in diagnostic
    assert diagnostic.endswith(" UTC.")
    assert "the phase gave up" in handle.last_error and diagnostic in handle.last_error
    assert handle.failure_message is not None and len(handle.failure_message) <= 512
    on_disk = store.load(RUN)
    assert on_disk is not None and on_disk.to_dict() == saved.to_dict()


def test_the_paused_run_is_offered_for_resume_with_its_diagnostic_after_a_restart(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "second")
    FailingWrites(store, monkeypatch).failures_left = 2
    assert handle.finalize_failure("provider went away") is not None

    note = store.load_recovery_error(RUN)
    assert note is not None
    assert note["resumable"] is True and note["diagnostic_only"] is True
    assert note["resume_checkpoint_revision"] == handle.checkpoint_revision
    assert note["failure_kind"] == "checkpoint_storage"

    coordinator = WorkflowRecoveryCoordinator(SESSION, checkpoint_store=store)
    (record,) = coordinator.inspect(workflow_registry=_registry(), conversation=conversation)
    assert record.recoverable and record.error_code is None
    assert record.checkpoint_diagnostic == handle.checkpoint_diagnostic
    selected = coordinator.select_latest_for_resume(
        workflow_registry=_registry(), conversation=conversation
    )
    assert selected is not None and selected.run_id == RUN
    resumed = coordinator.rehydrate(record, workflow=StepWorkflow, conversation=conversation)
    assert resumed.lifecycle == "paused" and resumed.current_phase == "second"
    assert resumed.checkpoint_diagnostic == handle.checkpoint_diagnostic


def test_a_write_that_succeeds_on_the_retry_saves_the_latest_state(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "second")
    before = handle.checkpoint_revision
    writes = FailingWrites(store, monkeypatch)
    writes.failures_left = 1

    checkpoint = handle.finalize_failure("transient")

    assert writes.attempts == 2
    assert checkpoint is not None and checkpoint.revision == before + 1
    assert checkpoint.status == "paused" and checkpoint.resumable is True
    assert handle.lifecycle == "paused" and handle.checkpoint_diagnostic == ""
    assert handle.context is context
    assert store.load_recovery_error(RUN) is None


def test_a_run_with_no_checkpoint_at_all_is_the_only_one_that_fails(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, _context = _handle(conversation, store)
    writes = FailingWrites(store, monkeypatch)
    writes.failures_left = 5

    assert handle.finalize_failure("failed before any boundary") is None

    assert writes.attempts == 2
    assert handle.lifecycle == "failed" and not handle.resumable
    assert handle.checkpoint_supported is False and handle.checkpoint_diagnostic == ""
    assert "checkpoint save failed" in handle.last_error
    note = store.load_recovery_error(RUN)
    assert note is not None and note["resumable"] is False
    assert "resume_checkpoint_revision" not in note
    (record,) = WorkflowRecoveryCoordinator(SESSION, checkpoint_store=store).inspect(
        workflow_registry=_registry(), conversation=conversation
    )
    assert not record.recoverable and record.error_code == "recovery_diagnostic_only"
    assert record.checkpoint_diagnostic == ""


def test_a_context_that_stops_encoding_pauses_on_the_last_checkpoint_too(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "second")
    context.notes = object()  # no codec can write this

    checkpoint = handle.finalize_failure("stopped with an unencodable context")

    assert checkpoint is not None and handle.lifecycle == "paused"
    assert "CheckpointValidationError" in handle.checkpoint_diagnostic
    restored = handle.context
    assert isinstance(restored, StepContext) and restored.notes == ""
    note = store.load_recovery_error(RUN)
    assert note is not None and note["failure_kind"] == "checkpoint_serialization"


def test_a_failed_boundary_write_does_not_switch_checkpointing_off(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "first")
    writes = FailingWrites(store, monkeypatch)
    writes.failures_left = 1

    with pytest.raises(OSError, match="No space left"):
        handle.persist_checkpoint(reason="boundary")
    assert handle.checkpoint_supported is True

    context.notes = object()
    with pytest.raises(CheckpointValidationError):
        handle.persist_checkpoint(reason="boundary")
    assert handle.checkpoint_supported is True

    context.notes = "fine again"
    saved = handle.persist_checkpoint(reason="boundary")
    assert saved is not None and saved.revision == handle.checkpoint_revision


def test_the_next_successful_save_clears_the_diagnostic_and_its_record(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "second")
    FailingWrites(store, monkeypatch).failures_left = 2
    assert handle.finalize_failure("storage was full") is not None
    assert handle.checkpoint_diagnostic and store.load_recovery_error(RUN) is not None

    handle.mark_resuming()
    resumed = handle.persist_checkpoint(reason="resuming")

    assert resumed is not None and resumed.status == "resuming"
    assert resumed.current_phase == "second"
    assert handle.checkpoint_diagnostic == ""
    assert store.load_recovery_error(RUN) is None


def test_a_note_about_an_older_revision_does_not_describe_the_current_checkpoint(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handle, context = _handle(conversation, store)
    _enter(handle, context, "first")
    FailingWrites(store, monkeypatch).failures_left = 2
    assert handle.finalize_failure("first failure") is not None
    note_path = store.recovery_error_path_for(RUN)
    stale = note_path.read_text(encoding="utf-8")

    # A later save succeeds, but the note could not be removed.
    monkeypatch.setattr(store, "delete_recovery_error", lambda run_id: None)
    handle.mark_resuming()
    handle.persist_checkpoint(reason="resuming")
    assert note_path.read_text(encoding="utf-8") == stale

    (record,) = WorkflowRecoveryCoordinator(SESSION, checkpoint_store=store).inspect(
        workflow_registry=_registry(), conversation=conversation
    )
    assert record.recoverable and record.checkpoint_diagnostic == ""
    assert record.fallback_error is None


def test_only_a_note_that_names_its_checkpoint_may_say_the_run_is_resumable(
    store: WorkflowCheckpointStore,
) -> None:
    base: dict[str, object] = {
        "run_id": RUN,
        "session_id": SESSION,
        "workflow_name": StepWorkflow.name,
        "plugin_fingerprint": "f" * 64,
        "intent_digest": "d" * 64,
        "phase": "second",
        "phase_index": 1,
        "failure_kind": "checkpoint_storage",
        "failure_message": "the latest state could not be saved",
        "record_revision": 1,
        "context_ready": True,
        "created_at": 1.0,
        "updated_at": 1.0,
    }
    store.save_recovery_error({**base, "resume_checkpoint_revision": 4})
    saved = store.load_recovery_error(RUN)
    assert saved is not None and saved["resumable"] is True
    assert saved["resume_checkpoint_revision"] == 4

    path = store.recovery_error_path_for(RUN)
    forged = {**base, "diagnostic_only": True, "resumable": True}
    path.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(CheckpointValidationError, match="disposition is invalid"):
        store.load_recovery_error(RUN)

    with pytest.raises(CheckpointValidationError, match="resume_checkpoint_revision"):
        store.save_recovery_error({**base, "resume_checkpoint_revision": -1})
    with pytest.raises(CheckpointValidationError, match="resume_checkpoint_revision"):
        store.save_recovery_error({**base, "resume_checkpoint_revision": True})


def test_the_session_writes_the_diagnostic_into_the_transcript_once(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transcript = ConversationStore()
    session = SimpleNamespace(
        _ctx=SimpleNamespace(app_state=SimpleNamespace(conversation=transcript))
    )
    handle, context = _handle(conversation, store)
    _enter(handle, context, "second")
    handle.on_change = lambda changed: TUISession._announce_unsaved_workflow_state(
        session,  # type: ignore[arg-type]
        changed,
    )
    seen: list[str] = []
    transcript.on_event(
        lambda event: (
            seen.append(str(event.payload.get("message", ""))) if event.kind == "error" else None
        )
    )
    FailingWrites(store, monkeypatch).failures_left = 2

    assert handle.finalize_failure("storage was full") is not None
    # A second observer of the same failure, and a repeated announcement, add nothing.
    assert handle.finalize_failure("storage was full") is not None
    handle._announce()

    assert len(seen) == 1
    assert seen[0].startswith(f"{StepWorkflow.name}: The latest state could not be saved")
    assert "resuming continues from phase 'second'" in seen[0]
    assert seen[0].endswith(f"/workflow resume {RUN} continues from there.")


async def test_an_escape_pause_that_cannot_be_written_leaves_the_run_paused_and_says_so(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session's own pause path: Esc, then the pause checkpoint fails to write."""
    from tests.unit.test_tui_session_coverage import _make_session

    session, ctx, _workspace, _input = _make_session()
    assert isinstance(session, TUISession)
    errors: list[str] = []
    ctx.app_state.conversation.on_event(
        lambda event: (
            errors.append(str(event.payload.get("message", ""))) if event.kind == "error" else None
        )
    )
    handle, context = _handle(conversation, store)
    _enter(handle, context, "first")
    _enter(handle, context, "second")
    saved = store.load(RUN)
    assert saved is not None
    session._workflow_handle = handle
    assert handle.request_pause()
    writes = FailingWrites(store, monkeypatch)
    writes.failures_left = 10

    await session._finalize_workflow_pause(handle)

    assert handle.lifecycle == "paused" and handle.resumable
    assert session._workflow_handle is handle, "a paused run stays attached for /workflow resume"
    assert handle.current_phase == "second"
    assert len(errors) == 1 and "resuming continues from phase 'second'" in errors[0]
    on_disk = store.load(RUN)
    assert on_disk is not None and on_disk.to_dict() == saved.to_dict()

    # Storage comes back: the same run resumes from that checkpoint.
    writes.failures_left = 0
    handle.mark_resuming()
    resumed = handle.persist_checkpoint(reason="resuming")
    assert resumed is not None and resumed.revision == saved.revision + 1
    assert resumed.status == "resuming" and resumed.current_phase == "second"
