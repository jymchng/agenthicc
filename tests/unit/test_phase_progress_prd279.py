"""Counters a phase asks a resume to keep (PRD-279, G3).

A resumed phase starts again from its beginning. ``phase_progress`` is where a
runner puts a counter that must not start again with it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
from agenthicc.runners.workflow_handle import WorkflowRunHandle
from agenthicc.runners.workflow_recovery import WorkflowRecoveryCoordinator
from agenthicc.workflows.checkpoint import (
    MAX_PHASE_COUNTERS,
    CheckpointValidationError,
    WorkflowCheckpoint,
)
from agenthicc.workflows.plugin import PhaseSpec, WorkflowContext, WorkflowPlugin

pytestmark = pytest.mark.unit

SESSION = "prd-279-progress"
RUN = "progress-run"


class Attempts(WorkflowPlugin):
    name = "prd279_attempts"
    phases = [PhaseSpec(name="draft", next="review"), PhaseSpec(name="review")]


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


def _started(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> tuple[WorkflowRunHandle, WorkflowContext]:
    handle = WorkflowRunHandle.create(
        run_id=RUN,
        workflow=Attempts,
        conversation=conversation,
        intent="write it",
        checkpoint_store=store,
    )
    context = WorkflowContext("write it", RUN, Attempts.name, current_phase="draft")
    handle.attach_context(context)
    handle.update_phase("draft", 0, 0)
    return handle, context


def test_a_counter_is_saved_when_it_is_set_and_read_back_by_a_resumed_phase(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> None:
    handle, _context = _started(conversation, store)
    assert handle.phase_counter("attempts") == 0
    before = handle.checkpoint_revision

    handle.set_phase_counter("attempts", 3)

    assert handle.checkpoint_revision == before + 1
    saved = store.load(RUN)
    assert saved is not None and saved.phase_progress == {"attempts": 3}
    assert saved.reason == "phase_progress:attempts"
    # Setting the same value again writes nothing.
    handle.set_phase_counter("attempts", 3)
    assert handle.checkpoint_revision == before + 1

    # The process restarts. The resumed runner re-enters the same phase.
    coordinator = WorkflowRecoveryCoordinator(SESSION, checkpoint_store=store)
    (record,) = coordinator.inspect(conversation=conversation)
    resumed = coordinator.rehydrate(record, workflow=Attempts, conversation=conversation)
    assert resumed.phase_counter("attempts") == 3
    resumed.mark_resuming()
    resumed.update_phase("draft", 0, 0)
    assert resumed.phase_counter("attempts") == 3
    resumed.set_phase_counter("attempts", 4)
    latest = store.load(RUN)
    assert latest is not None and latest.phase_progress == {"attempts": 4}


def test_counters_end_with_the_phase_that_recorded_them(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> None:
    handle, context = _started(conversation, store)
    handle.set_phase_counter("attempts", 2)
    # A new iteration of the same phase is still that phase.
    handle.update_phase("draft", 0, 1, persist=False)
    assert handle.phase_counter("attempts") == 2

    context.current_phase = "review"
    handle.update_phase("review", 1, 0)

    assert handle.phase_progress == {} and handle.phase_counter("attempts") == 0
    saved = store.load(RUN)
    assert saved is not None and saved.current_phase == "review"
    assert saved.phase_progress == {}
    assert "phase_progress" not in saved.to_dict()


def test_a_checkpoint_without_counters_keeps_the_bytes_it_always_had(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> None:
    handle, _context = _started(conversation, store)
    plain = store.load(RUN)
    assert plain is not None
    raw = plain.to_dict()
    assert "phase_progress" not in raw
    # A checkpoint written before the field existed has no key and loads as empty.
    assert WorkflowCheckpoint.from_dict(raw).phase_progress == {}

    handle.set_phase_counter("attempts", 1)
    counted = store.load(RUN)
    assert counted is not None
    assert WorkflowCheckpoint.from_dict(counted.to_dict()).phase_progress == {"attempts": 1}


@pytest.mark.parametrize(
    ("name", "value"),
    [("", 1), ("  ", 1), ("x" * 65, 1), ("attempts", -1), ("attempts", True), ("attempts", 1.5)],
)
def test_a_counter_is_a_short_name_and_a_count(
    conversation: SessionConversation,
    store: WorkflowCheckpointStore,
    name: str,
    value: object,
) -> None:
    handle, _context = _started(conversation, store)
    before = handle.checkpoint_revision

    with pytest.raises(CheckpointValidationError):
        handle.set_phase_counter(name, value)  # type: ignore[arg-type]

    assert handle.phase_progress == {} and handle.checkpoint_revision == before


def test_a_phase_records_a_bounded_number_of_counters(
    conversation: SessionConversation, store: WorkflowCheckpointStore
) -> None:
    handle, _context = _started(conversation, store)
    for index in range(MAX_PHASE_COUNTERS):
        handle.phase_progress[f"counter-{index}"] = index

    with pytest.raises(CheckpointValidationError, match="at most"):
        handle.set_phase_counter("one-too-many", 1)
    # An existing counter may still change.
    handle.set_phase_counter("counter-0", 9)
    assert handle.phase_counter("counter-0") == 9


@pytest.mark.parametrize(
    "progress",
    [
        [],
        {"attempts": -1},
        {"attempts": "three"},
        {"attempts": True},
        {"": 1},
        {f"counter-{index}": 1 for index in range(MAX_PHASE_COUNTERS + 1)},
    ],
)
def test_a_checkpoint_with_malformed_counters_is_rejected(
    conversation: SessionConversation, store: WorkflowCheckpointStore, progress: object
) -> None:
    import hashlib
    import json

    _started(conversation, store)
    saved = store.load(RUN)
    assert saved is not None
    raw = saved.to_dict()
    del raw["content_hash"]
    raw["phase_progress"] = progress
    raw["content_hash"] = hashlib.sha256(
        json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(CheckpointValidationError, match="phase"):
        WorkflowCheckpoint.from_dict(raw)
