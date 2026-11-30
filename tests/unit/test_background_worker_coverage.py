"""Worker process orchestration coverage with fully local fakes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.background import BackgroundSession, BackgroundStore, SessionStatus
from agenthicc.background.worker import (
    WorkerRequest,
    _confirmed_idle_after_thinking,
    _finalize_worker,
)
from agenthicc.tui.conversation_store import ConversationStore
from tests.session_fakes import session_context

pytestmark = pytest.mark.unit


def _session(tmp_path: Path, session_id: str) -> BackgroundSession:
    artifact = tmp_path / "sessions" / session_id
    artifact.mkdir(parents=True, exist_ok=True)
    return BackgroundSession.create(
        session_id,
        title=session_id,
        cwd=str(tmp_path),
        workflow_name="",
        intent="work",
        artifact_dir=str(artifact),
    )


def _fake_context() -> SimpleNamespace:
    stop = asyncio.Event()

    class Processor:
        async def run(self) -> None:
            await stop.wait()

        async def drain(self) -> None:
            return None

    from agenthicc.tui.conversation_store import AppState

    return session_context(
        processor=Processor(),
        app_state=AppState.create(),
        cfg=SimpleNamespace(),
        mode_manager=SimpleNamespace(active_name="Safe"),
    )


def test_confirmed_idle_requires_a_closed_turn_and_rejects_pending_work() -> None:
    from agenthicc.subagents.pool import SubagentPoolState, WorkerState
    from agenthicc.tui.conversation_store import AppState

    app_state = AppState.create()
    conversation = app_state.conversation
    session = session_context(app_state=app_state)
    assert not _confirmed_idle_after_thinking(session)  # no closed turn yet

    conversation.begin_turn("default", turn_id="turn-1")
    conversation.close_turn()
    assert _confirmed_idle_after_thinking(session)
    conversation.active_tool.set("read_file")
    assert not _confirmed_idle_after_thinking(session)
    conversation.active_tool.set("")
    pool = SubagentPoolState(
        pool_id="pool", total=1, workers=(WorkerState("w", "explorer", worker_id="w"),)
    )
    conversation.subagent_pool_state.set(pool)
    assert not _confirmed_idle_after_thinking(session)
    # A finished pool can stay on the panel; it no longer vetoes idle (AGX-08).
    conversation.subagent_pool_state.set(
        pool.with_worker(WorkerState("w", "explorer", "done", worker_id="w"))
    )
    assert _confirmed_idle_after_thinking(session)


def test_worker_request_round_trips_detached_marker() -> None:
    request = WorkerRequest.from_mapping(
        {
            "session_id": "session",
            "intent": "goal",
            "cwd": "/tmp",
            "detached_goal": True,
            "mode_name": "Yolo",
        }
    )
    assert request.detached_goal is True
    assert request.mode_name == "Yolo"
    empty_mode = WorkerRequest.from_mapping(
        {"session_id": "empty", "intent": "goal", "cwd": "/tmp", "mode_name": ""}
    )
    assert empty_mode.mode_name == ""


def test_finalizer_completes_a_racing_cancellation(tmp_path: Path) -> None:
    from agenthicc.background.worker import _WorkerOutcome

    store = BackgroundStore(tmp_path / "background")
    store.create(_session(tmp_path, "cancel-race"))
    store.claim("cancel-race", pid=99, lease_token="lease")
    store.transition(
        "cancel-race",
        SessionStatus.CANCELLING,
        cancellation_reason="user requested cancellation",
    )
    request = WorkerRequest("cancel-race", "", "goal", str(tmp_path), None, (), False)

    _finalize_worker(
        store,
        request,
        lease_token="lease",
        expected_attempt=store.get("cancel-race").attempt,
        outcome=_WorkerOutcome(
            status=SessionStatus.COMPLETED,
            error=None,
            activity="Workflow complete",
            exit_reason="workflow_complete",
            exit_code=0,
        ),
        worker_pid=99,
    )

    cancelled = store.get("cancel-race")
    assert cancelled.status is SessionStatus.CANCELLED
    assert cancelled.worker_exit_reason == "cancelled"
    assert cancelled.worker_exit_code == 130


def test_finalizer_projects_terminal_metadata_to_goal_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.worker import _WorkerOutcome
    from agenthicc.runs.model import GoalRun, GoalRunStatus
    from agenthicc.runs.store import RunStore

    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    run_store = RunStore()
    run_store.create(GoalRun.create("detached goal", repository=str(tmp_path), run_id="run_test"))

    store = BackgroundStore(tmp_path / "background")
    store.create(_session(tmp_path, "goal-session"))
    request = WorkerRequest(
        "goal-session",
        "goal_flow",
        "detached goal",
        str(tmp_path),
        None,
        (),
        False,
        run_id="run_test",
        detached_goal=True,
    )
    store.claim(request.session_id, pid=123, lease_token="lease")

    _finalize_worker(
        store,
        request,
        lease_token="lease",
        expected_attempt=store.get(request.session_id).attempt,
        outcome=_WorkerOutcome(
            status=SessionStatus.COMPLETED,
            error=None,
            activity="Workflow complete",
            exit_reason="workflow_complete",
            exit_code=0,
        ),
        worker_pid=123,
    )

    run = run_store.get("run_test")
    assert run.status is GoalRunStatus.COMPLETED
    assert run.worker_pid == 123
    assert run.worker_exit_reason == "workflow_complete"
    assert run.agents[0].process_id == 123


@pytest.mark.asyncio
async def test_worker_success_workflow_failure_and_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import agenthicc.background.worker as worker
    import agenthicc.runners.headless as headless
    import agenthicc.runners.tui_session as tui_session
    import agenthicc.tui.runtime.session_log as session_log

    contexts: list[SimpleNamespace] = []

    async def build(*args: object, **kwargs: object) -> SimpleNamespace:
        context = _fake_context()
        contexts.append(context)
        return context

    async def close(session: object, processor_task: object, registry: object) -> None:
        return None

    monkeypatch.setattr(tui_session, "_build_session_context", build)
    monkeypatch.setattr(headless, "_close_headless_session", close)
    monkeypatch.setattr(session_log, "register_session", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "_run_direct_turn", lambda *args, **kwargs: asyncio.sleep(0))

    store = BackgroundStore(tmp_path / "background")
    store.create(_session(tmp_path, "worker-success"))
    request = WorkerRequest("worker-success", "", "work", str(tmp_path), None, (), False)
    assert await worker.run_worker(request, store) == 0
    assert store.get("worker-success").status is SessionStatus.COMPLETED

    store.create(_session(tmp_path, "worker-workflow"))
    monkeypatch.setattr(
        headless,
        "execute_workflow",
        lambda *args, **kwargs: asyncio.sleep(
            0, result=SimpleNamespace(status="complete", error=None)
        ),
    )
    workflow_request = WorkerRequest(
        "worker-workflow", "demo", "work", str(tmp_path), None, (), False
    )
    assert await worker.run_worker(workflow_request, store) == 0

    store.create(_session(tmp_path, "worker-paused"))
    monkeypatch.setattr(
        headless,
        "execute_workflow",
        lambda *args, **kwargs: asyncio.sleep(
            0, result=SimpleNamespace(status="paused", error="provider checkpoint saved")
        ),
    )
    paused_request = WorkerRequest("worker-paused", "demo", "work", str(tmp_path), None, (), False)
    assert await worker.run_worker(paused_request, store) == 1
    paused = store.get("worker-paused")
    assert paused.status is SessionStatus.FAILED
    assert paused.worker_exit_reason == "recoverable_error"
    assert paused.failure_category == "recoverable_workflow"

    store.create(_session(tmp_path, "worker-compaction-recovery"))
    monkeypatch.setattr(
        headless,
        "execute_workflow",
        lambda *args, **kwargs: asyncio.sleep(
            0,
            result=SimpleNamespace(
                status="paused",
                error="Conversation compaction requires recovery",
                failure_category="compaction_persistence_failed",
            ),
        ),
    )
    compaction_request = WorkerRequest(
        "worker-compaction-recovery",
        "demo",
        "work",
        str(tmp_path),
        None,
        (),
        False,
        detached_goal=True,
    )
    assert await worker.run_worker(compaction_request, store) == 0
    compaction_session = store.get("worker-compaction-recovery")
    assert compaction_session.status is SessionStatus.ORPHANED
    assert compaction_session.failure_category == "compaction_persistence_failed"
    assert compaction_session.worker_exit_reason == "compaction_persistence_failed"

    store.create(_session(tmp_path, "worker-history-recovery"))
    monkeypatch.setattr(
        headless,
        "execute_workflow",
        lambda *args, **kwargs: asyncio.sleep(
            0,
            result=SimpleNamespace(
                status="blocked",
                error="Conversation history requires repair",
                failure_category="tool_history_recovery_required",
            ),
        ),
    )
    history_request = WorkerRequest(
        "worker-history-recovery",
        "demo",
        "work",
        str(tmp_path),
        None,
        (),
        False,
        detached_goal=True,
    )
    assert await worker.run_worker(history_request, store) == 0
    history_session = store.get("worker-history-recovery")
    assert history_session.status is SessionStatus.ORPHANED
    assert history_session.failure_category == "tool_history_recovery_required"
    assert history_session.worker_exit_reason == "tool_history_recovery_required"
    assert history_session.latest_activity == "Conversation history needs recovery"

    from agenthicc.memory.compactor import CompactionOutcome, CompactionRecoveryRequired

    async def fail_compaction(*args: object, **kwargs: object) -> None:
        raise CompactionRecoveryRequired(
            CompactionOutcome("blocked_durability_error", 900, 900, durable=False)
        )

    monkeypatch.setattr(worker, "_run_direct_turn", fail_compaction)
    store.create(_session(tmp_path, "worker-direct-compaction-recovery"))
    direct_compaction_request = WorkerRequest(
        "worker-direct-compaction-recovery",
        "",
        "work",
        str(tmp_path),
        None,
        (),
        False,
        detached_goal=True,
    )
    assert await worker.run_worker(direct_compaction_request, store) == 0
    direct_compaction_session = store.get("worker-direct-compaction-recovery")
    assert direct_compaction_session.status is SessionStatus.ORPHANED
    assert direct_compaction_session.failure_category == "compaction_persistence_failed"

    store.create(_session(tmp_path, "worker-failed"))

    async def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("worker failure")

    monkeypatch.setattr(worker, "_run_direct_turn", fail)
    failed_request = WorkerRequest("worker-failed", "", "work", str(tmp_path), None, (), False)
    assert await worker.run_worker(failed_request, store) == 1
    assert store.get("worker-failed").status is SessionStatus.FAILED

    async def wait_forever(*args: object, **kwargs: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(worker, "_run_direct_turn", wait_forever)
    store.create(_session(tmp_path, "worker-timeout"))
    timeout_request = WorkerRequest(
        "worker-timeout", "", "work", str(tmp_path), None, (), False, wall_timeout_s=0.01
    )
    assert await worker.run_worker(timeout_request, store) == 1
    assert store.get("worker-timeout").status is SessionStatus.FAILED


@pytest.mark.asyncio
async def test_detached_worker_retains_pid_and_writes_one_exit_event(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import agenthicc.background.worker as worker
    import agenthicc.runners.headless as headless
    import agenthicc.runners.tui_session as tui_session
    import agenthicc.tui.runtime.session_log as session_log

    context = _fake_context()
    context.app_state.conversation = ConversationStore()
    context.app_state.workflow_run = lambda: None

    async def build(*args: object, **kwargs: object) -> SimpleNamespace:
        return context

    async def close(*args: object, **kwargs: object) -> None:
        return None

    async def direct(*args: object, **kwargs: object) -> None:
        context.app_state.conversation.begin_turn("default", turn_id="turn-1")
        context.app_state.conversation.close_turn()

    monkeypatch.setattr(tui_session, "_build_session_context", build)
    monkeypatch.setattr(headless, "_close_headless_session", close)
    monkeypatch.setattr(session_log, "register_session", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker, "_run_direct_turn", direct)

    store = BackgroundStore(tmp_path / "background")
    store.create(_session(tmp_path, "detached-session"))
    request = WorkerRequest(
        "detached-session",
        "",
        "goal",
        str(tmp_path),
        None,
        (),
        False,
        detached_goal=True,
    )

    assert await worker.run_worker(request, store) == 0
    completed = store.get("detached-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.worker_pid is not None
    assert completed.worker_pid > 0
    assert completed.worker_exit_code == 0
    assert completed.worker_exit_reason == "idle_after_thinking"
    assert completed.worker_finished_at is not None
    assert completed.worker_finalization_attempts == 1
    events = store._read_events()
    assert sum(event.get("event_type") == "worker_exited" for event in events) == 1

    # A repeated finalizer callback is a no-op once finalization metadata is
    # already durable.
    _finalize_worker(
        store,
        request,
        lease_token="stale",
        expected_attempt=completed.attempt,
        outcome=worker._WorkerOutcome(
            status=SessionStatus.COMPLETED,
            error=None,
            activity="Turn complete",
            exit_reason="idle_after_thinking",
            exit_code=0,
        ),
        worker_pid=completed.worker_pid,
    )
    assert sum(event.get("event_type") == "worker_exited" for event in store._read_events()) == 1


def test_background_session_delivers_each_finished_worker_notice_like_the_tui(tmp_path) -> None:
    """SUBAGENT-11 goal 9: a background session notifies its turn once per finished worker."""
    from types import SimpleNamespace

    from agenthicc.subagents.delivery import deliver_session_background_notices
    from agenthicc.memory.journal import ConversationJournal
    from agenthicc.memory.journaled import JournaledShortTermMemory
    from agenthicc.tui.conversation_store import ConversationStore

    journal = ConversationJournal(tmp_path / "journal.jsonl")
    memory = JournaledShortTermMemory(journal, max_tokens=32_000)
    journal.subagent_pool_started(
        pool_id="pool-1",
        fingerprint="fp",
        parent_run_id="turn-1",
        tasks=[
            {"task_id": "task-0", "agent_type": "explorer"},
            {"task_id": "task-1", "agent_type": "explorer"},
        ],
    )
    journal.subagent_pool_backgrounded(
        pool_id="pool-1", tool_result={"status": "backgrounded", "pool_id": "pool-1"}
    )

    def finish(index: int) -> None:
        journal.subagent_worker_result(
            pool_id="pool-1",
            fingerprint="fp",
            task_id=f"task-{index}",
            agent_type="explorer",
            label=f"explorer #{index + 1}",
            ok=True,
            text="worker text",
            error="",
            duration_ms=1.0,
            tool_calls=[],
            changed_paths=[],
            status="completed",
        )

    finish(0)
    readiness = SimpleNamespace(provider_ready=False)
    session = SimpleNamespace(
        session_conversation=SimpleNamespace(
            journal=journal, memory=memory, tool_history_recovery=readiness
        ),
        app_state=SimpleNamespace(conversation=ConversationStore()),
        terminal_manager=None,  # a session context always has the field; this one has no terminals
        session_id="worker-notices",
    )
    try:
        # History that is not provider-ready is left alone, as in the TUI.
        deliver_session_background_notices(session)  # type: ignore[arg-type]
        assert memory._messages == []

        readiness.provider_ready = True
        deliver_session_background_notices(session)  # type: ignore[arg-type]
        deliver_session_background_notices(session)  # type: ignore[arg-type]
        assert len(memory._messages) == 1
        first = str(memory._messages[0]["content"])
        assert (
            "explorer #1 of pool pool-1 completed (1/2 workers of this pool have finished)" in first
        )

        finish(1)
        deliver_session_background_notices(session)  # type: ignore[arg-type]
        deliver_session_background_notices(session)  # type: ignore[arg-type]
        assert len(memory._messages) == 2
        second = str(memory._messages[1]["content"])
        assert "explorer #2 of pool pool-1 completed" in second
        assert "(2/2 workers of this pool have finished; the pool is complete)" in second
        assert all("worker text" not in str(message["content"]) for message in memory._messages)
    finally:
        journal.close()


def test_background_session_without_a_conversation_delivers_nothing() -> None:
    """A session that has no durable conversation has no pools to announce."""
    from types import SimpleNamespace

    from agenthicc.subagents.delivery import deliver_session_background_notices

    deliver_session_background_notices(SimpleNamespace(session_conversation=None))  # type: ignore[arg-type]
