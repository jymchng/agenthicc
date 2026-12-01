"""A workflow whose phase turn fails pauses in that phase and resumes into it.

The framework contract (``BaseWorkflowRunner``, ``WorkflowRunHandle.finalize_failure``) is
that an ordinary exception leaves the typed context on the phase that was running, so the
run is paused there and ``resume()`` re-enters it. A runner that turned the exception into
a terminal ``FAILED`` state instead left a paused run whose resume did nothing: the cursor
was already terminal, ``/workflow resume`` and "continue" finished in a second, and the
status line still said ``paused``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agenthicc.kernel import EventProcessor
from agenthicc.plugins.trust import ExtensionTrust, override_extension_trust
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.runners.workflow_checkpoint_store import WorkflowCheckpointStore
from agenthicc.runners.workflow_handle import WorkflowRunHandle
from agenthicc.runners.workflow_recovery import WorkflowRecoveryCoordinator
from agenthicc.workflows.registry import build_workflow_registry
from tests.integration import test_builtin_workflow_resume_prd279 as harness

pytestmark = pytest.mark.integration

#: The harness's event-processor fixture, made visible to this module.
processor = harness.processor

#: Each workflow's first phase: where its first model turn runs.
FIRST_PHASE = {"code_plan": "plan", "create_workflow": "design"}


class ProviderDown(RuntimeError):
    """An ordinary exception, as a provider outage surfaces from a phase turn."""


@pytest.mark.parametrize("workflow_name", sorted(FIRST_PHASE))
async def test_a_failed_phase_turn_pauses_in_that_phase_and_resume_runs_it_again(
    workflow_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processor: EventProcessor,
) -> None:
    workspace = harness._git_workspace(tmp_path / "workspace")
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    trust = ExtensionTrust(store_path=tmp_path / "operator" / "trust.json", trusted_roots=())
    with override_extension_trust(trust):
        await _fail_then_resume(workflow_name, tmp_path, monkeypatch, processor)


async def _fail_then_resume(
    workflow_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    processor: EventProcessor,
) -> None:
    registry = build_workflow_registry(load_external=False)
    plugin = registry.get(workflow_name)
    assert plugin is not None
    session_id = f"failure-{workflow_name}"
    run_id = f"run-{workflow_name}"
    journal_path = tmp_path / "conversation.jsonl"
    checkpoint_root = tmp_path / "sessions"
    first_phase = FIRST_PHASE[workflow_name]

    # ── the first turn of the first phase raises an ordinary exception ───────
    conversation = SessionConversation.open(
        session_id, max_tokens=10_000, journal_path=journal_path
    )
    try:
        store = WorkflowCheckpointStore(session_id, root=checkpoint_root)
        handle = WorkflowRunHandle.create(
            run_id=run_id,
            workflow=plugin,
            conversation=conversation,
            intent=harness.INTENT,
            checkpoint_store=store,
        )
        failed_phases: list[str | None] = []

        async def failing_turn(text: str, *args: object, **options: object) -> None:
            failed_phases.append(handle.current_phase)
            raise ProviderDown("the provider went away")

        harness._use_model(monkeypatch, harness.ScriptedModel(handle, ()))
        import agenthicc.runners.agent_turn as agent_turn
        import agenthicc.workflows.authoring.staged_runner as staged_runner

        monkeypatch.setattr(agent_turn, "_run_agent_turn", failing_turn)
        monkeypatch.setattr(staged_runner, "_run_agent_turn", failing_turn)
        runner = plugin.build_runner(harness._config(plugin, processor, conversation, handle), None)
        try:
            outcome = await runner.run(harness.INTENT)
        except Exception as exc:  # noqa: BLE001 - the session owner's boundary
            handle.finalize_failure(exc)
        else:
            # A runner that returns normally: the session finalises what it returned.
            handle.finalize_failure(
                getattr(outcome, "fail_reason", "") or "workflow returned unsuccessfully",
                kind="phase_execution",
            )
    finally:
        conversation.close()

    assert failed_phases and failed_phases[0] == first_phase
    checkpoint = WorkflowCheckpointStore(session_id, root=checkpoint_root).load(run_id)
    assert checkpoint is not None
    assert checkpoint.status == "paused"
    # The cursor is the phase that failed, not a terminal state.
    assert checkpoint.current_phase == first_phase
    assert str(checkpoint.context.get("state", "")).lower() != "failed"

    # ── the session reopens and resumes ──────────────────────────────────────
    reopened = SessionConversation.open(session_id, max_tokens=10_000, journal_path=journal_path)
    try:
        coordinator = WorkflowRecoveryCoordinator(
            session_id, checkpoint_store=WorkflowCheckpointStore(session_id, root=checkpoint_root)
        )
        records = coordinator.inspect(workflow_registry=registry, conversation=reopened)
        (record,) = records
        assert record.recoverable, record.display_error
        resumed = coordinator.rehydrate(
            record, workflow=plugin, conversation=reopened, owner_id="failure-test"
        )
        resumed.mark_resuming()

        second = harness.ScriptedModel(resumed, ())
        harness._use_model(monkeypatch, second)
        fresh = plugin.build_runner(harness._config(plugin, processor, reopened, resumed), None)
        with pytest.raises(harness._RunStopped):
            await fresh.resume(resumed.context)

        # The resumed run asked the model again, in the phase that had failed.
        assert second.turn_phases == [first_phase]
    finally:
        reopened.close()
