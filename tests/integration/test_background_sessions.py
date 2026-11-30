"""Integration coverage for PRD-141 control and worker contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.tools.approval import ApprovalRequest

from agenthicc.background import (
    BackgroundSession,
    BackgroundStore,
    BackgroundSupervisor,
    QueueDispatchState,
    SessionStatus,
)
from agenthicc.background.worker import (
    BackgroundApprovalService,
    WorkerRequest,
    _assess_direct_turn_recovery,
    _run_direct_turn,
    run_worker,
)
from agenthicc.background.settings import BackgroundSettings
from agenthicc.kernel import Event
from agenthicc.tui.conversation_store import AppState as TUIAppState, ConversationEvent
from tests.session_fakes import session_context

pytestmark = pytest.mark.integration


def _approval_request(tool_name: str = "write", **fields: object) -> ApprovalRequest:
    """A real tool approval request, as the approval gate builds them."""
    return ApprovalRequest(
        tool_name=tool_name,
        tool_use_id=f"call-{tool_name}",
        tool_input={},
        capabilities=frozenset({"write"}),
        event=asyncio.Event(),
        **fields,  # type: ignore[arg-type]
    )


def _queued(tmp_path: Path, store: BackgroundStore) -> BackgroundSession:
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    session = BackgroundSession.create(
        "worker-session",
        title="Worker test",
        cwd=str(tmp_path),
        workflow_name="",
        intent="do deterministic work",
        artifact_dir=str(artifact),
    )
    store.create(session)
    return session


class _Processor:
    def __init__(self) -> None:
        self._sinks: list[Callable[[Event], None]] = []

    async def run(self) -> None:
        await asyncio.Event().wait()

    async def drain(self) -> None:
        return None

    def add_sink(self, sink: Callable[[Event], None]) -> Callable[[], None]:
        self._sinks.append(sink)
        return lambda: self._sinks.remove(sink) if sink in self._sinks else None

    async def emit(self, event: Event, *_args: object, **_kwargs: object) -> None:
        """Stand-in for an applied event: notify every sink at once."""
        for sink in list(self._sinks):
            sink(event)


class _Conversation:
    def __init__(self) -> None:
        from agenthicc.reactive import Signal
        from agenthicc.tui.conversation_store import RetryNotice

        self.cli_flags = None
        #: The live retry episode the worker follows (PRD-277): none is running.
        self.retry: Signal[RetryNotice | None] = Signal(None, name="retry")
        self.events: list[tuple[str, dict[str, object], str | None]] = []
        self.subscribers: list[Callable[[ConversationEvent], None]] = []

    def append_event(
        self,
        kind: str,
        payload: dict[str, object],
        event_id: str | None = None,
    ) -> None:
        self.events.append((kind, payload, event_id))
        event = ConversationEvent(
            event_id=event_id or str(len(self.events)), kind=kind, payload=payload
        )
        for subscriber in list(self.subscribers):
            subscriber(event)

    def on_event(self, fn: Callable[[ConversationEvent], None]) -> Callable[[], None]:
        self.subscribers.append(fn)
        return lambda: self.subscribers.remove(fn)


class _AppState:
    def __init__(self) -> None:
        from agenthicc.reactive import Signal

        self.conversation = _Conversation()
        self.cli_flags = None
        self.agent = Signal("default", name="agent")


class _Session:
    def __init__(self, app_state: TUIAppState | None = None) -> None:
        from agenthicc.agents.registry import build_agents_registry
        from agenthicc.commands import build_builtin_registry

        # Start from every SessionContext field at its default, as the worker
        # reads them directly; the fields below are the ones this fake drives.
        vars(self).update(vars(session_context(app_state=app_state)))
        self.session_id = "worker-session"
        self.processor = _Processor()
        self.app_state = app_state if app_state is not None else _AppState()
        self.agents_registry = build_agents_registry(load_external=False)
        self.agent_runner = object()
        # A real configuration: ``/status`` reads it for the pre-flight rows (TUX-03).
        from agenthicc.config import AgenthiccConfig

        self.cfg = AgenthiccConfig()
        self.cfg.execution.max_agent_turns = 5
        self.session_memory = object()
        self.session_conversation = None
        self.workspace_scope = None
        self.skills = {}
        self.cmd_registry = build_builtin_registry()
        self.workflow_registry = object()
        self.terminal_manager = None
        self.mention_cache = object()
        self.mcp_registry = None
        self.approval_svc = object()
        self.memory_router = None
        self.semantic_index = None

        def resolve_name(name: str) -> str:
            if name.casefold() == "yolo":
                return "Yolo"
            raise ValueError(f"Unknown mode {name!r}")

        self.mode_manager = SimpleNamespace(active_name="Yolo", resolve_name=resolve_name)


@pytest.mark.asyncio
async def test_worker_uses_canonical_direct_turn_and_finalizes(monkeypatch, tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        assert kwargs["mode_name"] == "Yolo"
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        assert request.intent == "do deterministic work"
        current = store.get(request.session_id)
        assert current.mode_application_status.value == "applied"
        assert current.mode_name == "Yolo"
        assert current.mode_application_attempt == current.attempt
        assert session.mode_manager.active_name == current.mode_name

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )
    exit_code = await run_worker(request, store)
    assert exit_code == 0, store.get("worker-session").error
    completed = store.get("worker-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.mode_name == "Yolo"
    assert completed.requested_mode_name == "Yolo"


@pytest.mark.asyncio
async def test_direct_turn_adapter_forwards_resume_identity_and_ledger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_session = _Session()
    plan = SimpleNamespace(turn_id="turn-stable", ledger=object())
    captured: dict[str, object] = {}

    async def capture(*args: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", capture)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="original interrupted request",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    await _run_direct_turn(fake_session, request, resume_plan=plan)  # type: ignore[arg-type]

    assert captured["resume_turn_id"] == "turn-stable"
    assert captured["resume_ledger"] is plan.ledger


@pytest.mark.asyncio
async def test_direct_turn_surfaces_local_provider_configuration_failure(
    tmp_path: Path,
) -> None:
    fake_session = _Session()
    fake_session.agent_runner = None
    fake_session.llm_config_error = (
        "OpenCode Go requires x-opencode-session; set "
        'providers.opencode_go.session_header = "x-opencode-session"'
    )
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="input",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    with pytest.raises(RuntimeError, match="providers.opencode_go.session_header"):
        await _run_direct_turn(fake_session, request)


@pytest.mark.asyncio
async def test_worker_finalization_dispatches_next_durable_queue_item(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    launches: list[object] = []

    def popen(*args: object, **kwargs: object) -> SimpleNamespace:
        launches.append((args, kwargs))
        return SimpleNamespace(pid=60_000 + len(launches))

    monkeypatch.setattr("agenthicc.background.supervisor.subprocess.Popen", popen)
    store = BackgroundStore(tmp_path / "background")
    supervisor = BackgroundSupervisor(
        store,
        max_workers=1,
        max_workers_per_project=1,
        queue_enabled=True,
    )
    first = supervisor.submit(intent="first worker", cwd=str(tmp_path))
    second = supervisor.submit(intent="queued worker", cwd=str(tmp_path))
    assert second.status is SessionStatus.QUEUED
    assert second.dispatch_state is QueueDispatchState.PENDING
    assert len(launches) == 1

    fake_session = _Session()

    async def build(*_args: object, **_kwargs: object) -> _Session:
        return fake_session

    async def direct(*_args: object, **_kwargs: object) -> None:
        return None

    async def close(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    monkeypatch.setattr(
        "agenthicc.background.settings.load_background_settings",
        lambda **_kwargs: BackgroundSettings(
            queue_enabled=True,
            max_workers=1,
            max_workers_per_project=1,
        ),
    )
    request = WorkerRequest(
        session_id=first.session_id,
        workflow_name="",
        intent="first worker",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        dispatch_token=first.dispatch_token,
    )

    assert await run_worker(request, store) == 0
    assert store.get(first.session_id).status is SessionStatus.COMPLETED
    started = store.get(second.session_id)
    assert started.status is SessionStatus.STARTING
    assert started.dispatch_state is QueueDispatchState.LAUNCHED
    assert len(launches) == 2


@pytest.mark.asyncio
async def test_recovered_worker_processes_deferred_input_without_replaying_original_intent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "continue from the last saved point",
        expected_attempt=0,
        expected_lease_token="",
        message_id="deferred-direct-recovery",
    )
    fake_session = _Session()
    observed_intents: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(_session: object, request: WorkerRequest) -> None:
        observed_intents.append(request.intent)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="original request must not replay first",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)
    assert exit_code == 0, store.get("worker-session").error
    assert observed_intents == ["continue from the last saved point"]
    receipt = inbox.receipts("worker-session")[0]
    assert receipt.state == "completed"
    assert store.get("worker-session").status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_worker_resumes_pending_direct_turn_before_delivering_deferred_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.runners.agent_turn_context import (
        current_provider_diagnostic_context,
        current_queued_message_source,
    )
    from agenthicc.memory.journal import ConversationJournal
    from agenthicc.runners.durable_ledger import DurableIdempotencyLedger
    from agenthicc.runners.run_coordinator import RunCoordinator
    from lauren_ai import ToolResult

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "new input must follow the interrupted turn",
        expected_attempt=0,
        expected_lease_token="",
        message_id="deferred-after-resume",
    )
    fake_session = _Session()
    journal_path = tmp_path / "conversation-journal.jsonl"
    journal = ConversationJournal(journal_path)
    journal.turn_started("interrupted-turn-17", "finish the original request", 0)
    journal.step_started(
        "interrupted-turn-17",
        "interrupted-turn-17:0",
        "interrupted-turn-17:0:attempt-1",
        step_index=0,
    )
    ledger = DurableIdempotencyLedger(journal, "interrupted-turn-17")
    ledger.record(
        "write_file",
        {"path": "artifact.txt"},
        ToolResult(tool_use_id="tool-already-ran", content="created", is_error=False),
    )
    journal.step_committed(
        "interrupted-turn-17",
        "interrupted-turn-17:0",
        step_index=0,
        message_count=2,
    )
    journal.close()
    journal = ConversationJournal(journal_path)
    incomplete = RunCoordinator.detect_incomplete_turn(journal)
    assert incomplete is not None
    resume_plan = RunCoordinator.build_resume_plan(journal, incomplete)
    fake_session.pending_resume = resume_plan
    order: list[tuple[str, str]] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(
        _session: object,
        request: WorkerRequest,
        *,
        resume_plan: object | None = None,
    ) -> None:
        assert resume_plan is fake_session.pending_resume
        replayed = resume_plan.ledger.lookup("write_file", {"path": "artifact.txt"})
        assert replayed is not None and replayed.tool_use_id == "tool-already-ran"
        assert request.intent == "finish the original request"
        order.append(("resume", request.intent))
        diagnostics = current_provider_diagnostic_context()
        assert diagnostics is not None
        assert diagnostics["phase"] == "recovering_prior_turn"
        assert diagnostics["interrupted_turn_id"] == "interrupted-turn-17"
        assert diagnostics["input_message_id"] == "deferred-after-resume"
        queued = current_queued_message_source()
        assert queued is not None
        text = queued.claim()
        assert text == "new input must follow the interrupted turn"
        assert diagnostics["phase"] == "processing_input"
        order.append(("input", text))

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="old launch intent must not run",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)

    assert exit_code == 0, store.get("worker-session").error
    assert order == [
        ("resume", "finish the original request"),
        ("input", "new input must follow the interrupted turn"),
    ]
    receipt = inbox.receipts("worker-session")[0]
    assert receipt.message_id == "deferred-after-resume"
    assert receipt.state == "completed"
    assert store.get("worker-session").status is SessionStatus.COMPLETED
    journal.close()


@pytest.mark.asyncio
async def test_failed_worker_resume_keeps_deferred_input_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "preserve this exact message",
        expected_attempt=0,
        expected_lease_token="",
        message_id="preserved-input",
    )
    fake_session = _Session()
    fake_session.pending_resume = SimpleNamespace(
        turn_id="interrupted-turn-18",
        user_message="recover prior work",
        ledger=object(),
    )
    resume_calls: list[tuple[str, str]] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def fail_resume(
        _session: object,
        request: WorkerRequest,
        *,
        resume_plan: object | None = None,
    ) -> None:
        assert resume_plan is fake_session.pending_resume
        resume_calls.append((request.intent, resume_plan.turn_id))
        raise RuntimeError("provider still unavailable")

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", fail_resume)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="must not replace the pending recovery",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)

    assert exit_code == 1
    assert resume_calls == [("recover prior work", "interrupted-turn-18")]
    receipt = inbox.receipts("worker-session")[0]
    assert receipt.message_id == "preserved-input"
    assert receipt.text == "preserve this exact message"
    assert receipt.state == "accepted"
    assert receipt.deferred is True


def test_unlinked_interrupted_turn_with_active_workflow_is_unresolved() -> None:
    from agenthicc.kernel.state import NodeStatus
    from agenthicc.background.recovery import RecoveryOwner

    active_state = SimpleNamespace(
        workflows={
            "workflow-run": SimpleNamespace(
                name="create_workflow", status=NodeStatus.running, run_id="workflow-run"
            )
        }
    )
    session = SimpleNamespace(
        processor=SimpleNamespace(get_state=lambda: active_state),
        session_conversation=None,
    )

    assessment = _assess_direct_turn_recovery(
        session,
        SimpleNamespace(turn_id="old-turn", workflow_run_id=None),
    )

    assert assessment.owner is RecoveryOwner.UNRESOLVED
    assert assessment.related_run_ids == ("workflow-run",)


@pytest.mark.asyncio
async def test_recovery_control_reaches_target_behind_blocked_fifo_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.background.worker import _BackgroundWorkflowCommandResult
    from agenthicc.kernel.state import NodeStatus

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    ordinary_text = "preserve this earlier ordinary input"
    command_text = "  /workflow resume workflow-run-17  "
    ordinary = inbox.enqueue_deferred(
        "worker-session",
        ordinary_text,
        expected_attempt=0,
        expected_lease_token="",
        message_id="ordinary-blocked",
    )
    command = inbox.enqueue_deferred(
        "worker-session",
        command_text,
        expected_attempt=0,
        expected_lease_token="",
        message_id="workflow-resume-command",
    )
    assert ordinary.deferred and command.deferred

    fake_session = _Session()
    fake_session.pending_resume = SimpleNamespace(
        turn_id="legacy-interrupted-turn",
        user_message="old workflow phase request",
        ledger=object(),
        workflow_run_id=None,
    )
    active_state = SimpleNamespace(
        workflows={
            "workflow-run-17": SimpleNamespace(
                name="reconstruct_site",
                status=NodeStatus.running,
                run_id="workflow-run-17",
            )
        }
    )
    fake_session.processor.get_state = lambda: active_state
    routed: list[tuple[str, str]] = []

    async def build(*_args: object, **_kwargs: object) -> _Session:
        return fake_session

    async def direct(*_args: object, **_kwargs: object) -> None:
        pytest.fail("ambiguous recovery must not issue a direct provider turn")

    async def route(
        _session: object,
        args: str,
        **_kwargs: object,
    ) -> _BackgroundWorkflowCommandResult:
        routed.append((args, command_text))
        return _BackgroundWorkflowCommandResult(
            message="target handled explicit workflow recovery command",
            selection_only=True,
        )

    async def close(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.background.worker._handle_background_workflow_command", route)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="must not replace pending recovery",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)

    assert exit_code == 0
    assert routed == [("resume workflow-run-17", command_text)]
    user_events = [
        payload
        for kind, payload, _event_id in fake_session.app_state.conversation.events
        if kind == "user_message"
    ]
    assert user_events == [
        {"text": command_text, "source": "agents-manager"},
    ]
    receipts = {item.message_id: item for item in inbox.receipts("worker-session")}
    assert receipts[command.message_id].state == "completed"
    assert receipts[ordinary.message_id].state == "accepted"
    assert receipts[ordinary.message_id].deferred
    assert "/workflow resume <run-id>" in receipts[ordinary.message_id].recovery_error
    current = store.get("worker-session")
    assert current.status is SessionStatus.ORPHANED
    assert current.failure_category == ""


def test_legacy_recovery_assessment_correlates_exact_workflow_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenthicc.background.recovery import RecoveryOwner

    record = SimpleNamespace(
        run_id="workflow-run-17",
        recoverable=True,
        workflow_name="goal_flow",
        conversation_id="worker-session",
        intent="original workflow request",
    )

    class _RecoveryCoordinator:
        def __init__(self, session_id: str) -> None:
            assert session_id == "worker-session"

        def inspect(self, **_kwargs: object) -> list[object]:
            return [record]

    monkeypatch.setattr(
        "agenthicc.runners.workflow_recovery.WorkflowRecoveryCoordinator",
        _RecoveryCoordinator,
    )
    session = SimpleNamespace(
        session_id="worker-session",
        processor=SimpleNamespace(get_state=lambda: SimpleNamespace(workflows={})),
        session_conversation=object(),
        cfg=SimpleNamespace(execution=SimpleNamespace(profile="")),
        workflow_registry=object(),
        workspace_scope=SimpleNamespace(primary_root="/workspace"),
    )
    assessment = _assess_direct_turn_recovery(
        session,
        SimpleNamespace(turn_id="legacy-turn", workflow_run_id=None),
        configured_workflow_name="goal_flow",
        session_intent="original workflow request",
    )
    assert assessment.owner is RecoveryOwner.WORKFLOW
    assert assessment.workflow_run_id == "workflow-run-17"


@pytest.mark.asyncio
async def test_worker_resumes_uniquely_owned_workflow_before_forwarding_waiting_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.background.recovery import RecoveryAssessment, RecoveryOwner
    from agenthicc.background.worker import _BackgroundWorkflowCommandResult

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "please continue the existing task",
        expected_attempt=0,
        expected_lease_token="",
        message_id="pending-user-input",
    )
    fake_session = _Session()
    fake_session.pending_resume = SimpleNamespace(
        turn_id="legacy-workflow-turn",
        user_message="original workflow phase request",
        ledger=object(),
        workflow_run_id=None,
        execution_kind=None,
    )
    workflow_calls: list[str] = []
    direct_calls: list[str] = []

    def assess(_session: object, pending: object, **_kwargs: object) -> RecoveryAssessment:
        return (
            RecoveryAssessment(
                owner=RecoveryOwner.WORKFLOW,
                turn_id="legacy-workflow-turn",
                workflow_run_id="workflow-run-17",
            )
            if pending is not None
            else RecoveryAssessment(owner=RecoveryOwner.NONE)
        )

    async def build(*_args: object, **_kwargs: object) -> _Session:
        return fake_session

    async def resume_workflow(
        _session: object,
        command_args: str,
        **_kwargs: object,
    ) -> _BackgroundWorkflowCommandResult:
        workflow_calls.append(command_args)
        fake_session.pending_resume = None
        return _BackgroundWorkflowCommandResult(
            workflow_name="goal_flow",
            message="existing workflow turn recovered",
        )

    async def direct(_session: object, direct_request: WorkerRequest) -> None:
        direct_calls.append(direct_request.intent)

    async def close(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._assess_direct_turn_recovery", assess)
    monkeypatch.setattr(
        "agenthicc.background.worker._handle_background_workflow_command", resume_workflow
    )
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="goal_flow",
        intent="original workflow request",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    assert workflow_calls == ["resume workflow-run-17"]
    assert direct_calls == ["please continue the existing task"]
    user_messages = [
        payload["text"]
        for kind, payload, _event_id in fake_session.app_state.conversation.events
        if kind == "user_message"
    ]
    assert user_messages == ["please continue the existing task"]
    receipt = inbox.receipts("worker-session")[0]
    assert receipt.state == "completed"
    assert store.get("worker-session").status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_completed_session_reactivation_delivers_only_the_new_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.background.supervisor import BackgroundRequest

    store = BackgroundStore(tmp_path / "background")
    queued = _queued(tmp_path, store)
    starting = store.transition(queued.session_id, SessionStatus.STARTING)
    running = store.claim(
        starting.session_id,
        pid=4321,
        lease_token="previous-attempt-lease",
    )
    completed = store.transition(
        running.session_id,
        SessionStatus.COMPLETED,
        expected_status=SessionStatus.RUNNING,
        expected_attempt=running.attempt,
        expected_lease_token=running.lease_token,
    )
    inbox = BackgroundInputInbox(store)
    user_text = "  /workflow goal_flow  \nexact target text"
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "artifacts")
    launched: list[tuple[BackgroundRequest, BackgroundSession]] = []

    def capture_launch(request: BackgroundRequest, record: BackgroundSession) -> BackgroundSession:
        launched.append((request, record))
        return record

    monkeypatch.setattr(supervisor, "_launch", capture_launch)
    accepted = supervisor.enqueue_input_or_recover(
        completed.session_id,
        user_text,
        expected_attempt=completed.attempt,
        expected_lease_token=completed.lease_token,
        message_id="completed-turn-input",
    )
    assert accepted.deferred and not accepted.recovery_error
    assert len(launched) == 1
    prepared, prepared_session = launched[0]
    assert prepared_session.status is SessionStatus.STARTING
    assert prepared.run_id == ""
    assert not prepared.detached_goal

    fake_session = _Session()
    observed_intents: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(_session: object, request: WorkerRequest) -> None:
        observed_intents.append(request.intent)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    worker_request = WorkerRequest(
        session_id=prepared.session_id,
        workflow_name=prepared.workflow_name,
        intent=prepared.intent,
        cwd=prepared.cwd,
        config_path=prepared.config_path,
        set_overrides=prepared.set_overrides,
        dangerously_skip_permissions=prepared.dangerously_skip_permissions,
        wall_timeout_s=prepared.wall_timeout_s,
        max_activity_bytes=prepared.max_activity_bytes,
        source=prepared.source,
        set_secret_overrides=prepared.set_secret_overrides,
        detached_goal=prepared.detached_goal,
        run_id=prepared.run_id,
        mode_name=prepared.mode_name,
    )

    exit_code = await run_worker(worker_request, store)

    assert exit_code == 0, store.get(completed.session_id).error
    assert observed_intents == [user_text]
    final = store.get(completed.session_id)
    assert final.session_id == completed.session_id
    assert final.status is SessionStatus.COMPLETED
    assert final.attempt == completed.attempt + 1
    assert final.attempt_history[-1].status is SessionStatus.COMPLETED
    receipt = inbox.receipts(completed.session_id)
    assert len(receipt) == 1
    assert receipt[0].text == user_text
    assert receipt[0].state == "completed"

    # A retry carrying the same stable message ID is idempotent even after the
    # target has completed the new turn; it cannot launch an empty worker that
    # would fall through and replay the previous request intent.
    duplicate = supervisor.enqueue_input_or_recover(
        completed.session_id,
        user_text,
        expected_attempt=final.attempt,
        expected_lease_token=final.lease_token,
        message_id="completed-turn-input",
    )
    assert duplicate.state == "completed"
    assert len(launched) == 1
    assert store.get(completed.session_id).attempt == final.attempt


@pytest.mark.asyncio
async def test_forwarded_workflow_command_and_following_text_reach_target_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The command is handled by the target; following prose stays a normal turn."""
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "/workflow goal_flow",
        expected_attempt=0,
        expected_lease_token="",
        message_id="select-workflow",
    )
    inbox.enqueue_deferred(
        "worker-session",
        "implement the requested goal",
        expected_attempt=0,
        expected_lease_token="",
        message_id="workflow-intent",
    )
    fake_session = _Session()
    fake_session.workflow_registry = SimpleNamespace(
        get=lambda name: SimpleNamespace(name=name) if name == "goal_flow" else None,
        names=lambda: ["goal_flow"],
    )
    observed: list[tuple[str, str, str | None]] = []
    delivered_to_agent_turn: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def execute(
        _session: object,
        workflow_name: str,
        intent: str,
        *,
        resume_run_id: str | None = None,
    ) -> object:
        observed.append((workflow_name, intent, resume_run_id))
        return SimpleNamespace(status="complete", error=None, phases=("intake",))

    async def agent_turn(text: str, *_args: object, **_kwargs: object) -> None:
        delivered_to_agent_turn.append(text)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", agent_turn)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="old launch intent must not replay",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )

    assert await run_worker(request, store) == 0, store.get("worker-session").error
    saved = store.get("worker-session")
    assert saved.status is SessionStatus.COMPLETED
    assert saved.workflow_name == "goal_flow"
    assert observed == []
    assert delivered_to_agent_turn == ["implement the requested goal"]
    user_events = [
        (payload, event_id)
        for kind, payload, event_id in fake_session.app_state.conversation.events
        if kind == "user_message"
    ]
    assert user_events == [
        (
            {"text": "/workflow goal_flow", "source": "agents-manager"},
            "select-workflow",
        ),
        (
            {"text": "implement the requested goal", "source": "agents-manager"},
            "workflow-intent",
        ),
    ]
    assert not any(
        kind == "system" and "[WORKFLOW RESUME]" in str(payload.get("text", ""))
        for kind, payload, _event_id in fake_session.app_state.conversation.events
    )
    receipts = inbox.receipts("worker-session")
    assert [(receipt.message_id, receipt.state) for receipt in receipts] == [
        ("select-workflow", "completed"),
        ("workflow-intent", "completed"),
    ]


@pytest.mark.asyncio
async def test_workflow_selection_alone_leaves_session_recoverable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Selecting a workflow is configuration, not a completed user task."""
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "/workflow goal_flow",
        expected_attempt=0,
        expected_lease_token="",
        message_id="select-only",
    )
    fake_session = _Session()
    fake_session.workflow_registry = SimpleNamespace(
        get=lambda name: SimpleNamespace(name=name) if name == "goal_flow" else None,
        names=lambda: ["goal_flow"],
    )

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="old launch intent must not replay",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )

    assert await run_worker(request, store) == 0
    saved = store.get("worker-session")
    assert saved.status is SessionStatus.ORPHANED
    assert saved.workflow_name == "goal_flow"
    assert saved.worker_exit_reason == "target_input_handled"
    assert inbox.receipts("worker-session")[0].state == "completed"


@pytest.mark.asyncio
async def test_recovered_workflow_input_is_forwarded_as_a_normal_session_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Recover workflow",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="original workflow intent must not replay",
            artifact_dir=str(artifact),
        ).evolve(status=SessionStatus.STARTING, attempt=2)
    )
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "  continue at the saved phase \ninclude this too\t",
        expected_attempt=2,
        expected_lease_token="",
        message_id="deferred-workflow-recovery",
    )
    fake_session = _Session()
    delivered_to_agent_turn: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    def select(*args: object, **kwargs: object) -> str | None:
        raise AssertionError("ordinary input must not inspect workflow checkpoints")

    async def execute(
        _session: object,
        _workflow_name: str,
        intent: str,
        **kwargs: object,
    ) -> object:
        raise AssertionError("ordinary input must not start or resume a workflow")

    async def agent_turn(text: str, *_args: object, **_kwargs: object) -> None:
        delivered_to_agent_turn.append(text)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._select_headless_workflow_resume", select)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    # Keep the real worker -> _run_direct_turn -> canonical agent-turn path in
    # this test. Capturing at the LLM boundary proves the opaque inbox payload,
    # not merely a reconstructed WorkerRequest, reaches the target unchanged.
    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", agent_turn)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="demo",
        intent="original workflow intent must not replay",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)
    assert exit_code == 0, store.get("worker-session").error
    submitted = "  continue at the saved phase \ninclude this too\t"
    assert delivered_to_agent_turn == [submitted]
    assert inbox.receipts("worker-session")[0].state == "completed"
    assert store.get("worker-session").status is SessionStatus.COMPLETED
    user_events = [
        (payload, event_id)
        for kind, payload, event_id in fake_session.app_state.conversation.events
        if kind == "user_message"
    ]
    assert user_events == [
        ({"text": submitted, "source": "agents-manager"}, "deferred-workflow-recovery")
    ]
    assert not any(
        kind == "system" and "[WORKFLOW RESUME]" in str(payload.get("text", ""))
        for kind, payload, _event_id in fake_session.app_state.conversation.events
    )


@pytest.mark.asyncio
async def test_recovered_workflow_input_never_starts_a_new_workflow_implicitly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="No checkpoint",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="never restart from INIT",
            artifact_dir=str(artifact),
        ).evolve(status=SessionStatus.STARTING, attempt=1)
    )
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "resume where I left off",
        expected_attempt=1,
        expected_lease_token="",
        message_id="deferred-without-checkpoint",
    )
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    def select(*args: object, **kwargs: object) -> str | None:
        raise AssertionError("ordinary input must not inspect workflow checkpoints")

    async def execute(
        _session: object,
        workflow_name: str,
        intent: str,
        **kwargs: object,
    ) -> object:
        raise AssertionError("ordinary input must not start or resume a workflow")

    delivered: list[str] = []

    async def direct(_session: object, direct_request: WorkerRequest) -> None:
        delivered.append(direct_request.intent)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._select_headless_workflow_resume", select)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="demo",
        intent="never restart from INIT",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0, store.get("worker-session").error
    receipt = inbox.receipts("worker-session")[0]
    assert receipt.state == "completed"
    assert delivered == ["resume where I left off"]
    saved = store.get("worker-session")
    assert saved.status is SessionStatus.COMPLETED
    assert saved.error is None


@pytest.mark.asyncio
async def test_invalid_workflow_checkpoint_does_not_interfere_with_forwarded_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ordinary input bypasses checkpoint selection and reaches the target turn."""
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Unsafe workflow checkpoint",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="do not replay this launch intent",
            artifact_dir=str(artifact),
        ).evolve(status=SessionStatus.STARTING, attempt=1)
    )
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "continue from the current state",
        expected_attempt=1,
        expected_lease_token="",
        message_id="unsafe-workflow-input",
    )
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    def select(*args: object, **kwargs: object) -> str | None:
        raise ValueError("checkpoint_phase_mismatch")

    async def execute(*args: object, **kwargs: object) -> object:
        raise AssertionError("an unsafe checkpoint must not be executed")

    delivered: list[str] = []

    async def direct(_session: object, direct_request: WorkerRequest) -> None:
        delivered.append(direct_request.intent)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._select_headless_workflow_resume", select)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)

    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="demo",
        intent="do not replay this launch intent",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )
    assert await run_worker(request, store) == 0

    receipt = inbox.receipts("worker-session")[0]
    saved = store.get("worker-session")
    assert receipt.state == "completed"
    assert saved.status is SessionStatus.COMPLETED
    assert delivered == ["continue from the current state"]
    assert any(
        kind == "user_message" for kind, _payload, _id in fake_session.app_state.conversation.events
    )
    assert not any(
        kind == "assistant_message"
        and "Workflow continuation was not safe" in str(payload.get("text"))
        for kind, payload, _id in fake_session.app_state.conversation.events
    )


@pytest.mark.asyncio
async def test_forwarded_workflow_resume_without_checkpoint_does_not_fail_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The target router handles a command warning; the manager did deliver it."""
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Workflow command",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="old launch intent",
            artifact_dir=str(artifact),
        ).evolve(status=SessionStatus.STARTING, attempt=1)
    )
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        "/workflow resume",
        expected_attempt=1,
        expected_lease_token="",
        message_id="workflow-resume-no-checkpoint",
    )
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="demo",
        intent="old launch intent",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )

    assert await run_worker(request, store) == 0
    receipt = inbox.receipts("worker-session")[0]
    saved = store.get("worker-session")
    assert receipt.state == "completed"
    assert saved.status is SessionStatus.ORPHANED
    assert saved.worker_exit_reason == "target_input_handled"
    assert any(
        kind == "user_message"
        and payload.get("text") == "/workflow resume"
        and event_id == "workflow-resume-no-checkpoint"
        for kind, payload, event_id in fake_session.app_state.conversation.events
    )
    assert any(
        kind == "assistant_message" and "durable session conversation" in str(payload.get("text"))
        for kind, payload, _id in fake_session.app_state.conversation.events
    )


@pytest.mark.asyncio
async def test_invalid_workflow_command_is_delivered_unchanged_and_handled_by_target(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    text = "/workflow no_such_workflow"
    message_id = "unknown-workflow-input"
    inbox = BackgroundInputInbox(store)
    inbox.enqueue_deferred(
        "worker-session",
        text,
        expected_attempt=0,
        expected_lease_token="",
        message_id=message_id,
    )
    fake_session = _Session()
    fake_session.workflow_registry = SimpleNamespace(
        get=lambda _name: None,
        names=lambda: ["goal_flow"],
    )

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="old launch intent must not replay",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    receipt = inbox.receipts("worker-session")[0]
    assert (receipt.message_id, receipt.text, receipt.state) == (
        message_id,
        text,
        "completed",
    )
    user_events = [
        (payload, event_id)
        for kind, payload, event_id in fake_session.app_state.conversation.events
        if kind == "user_message"
    ]
    assert user_events == [({"text": text, "source": "agents-manager"}, message_id)]
    assert any(
        kind == "assistant_message" and "Unknown workflow" in str(payload.get("text"))
        for kind, payload, _event_id in fake_session.app_state.conversation.events
    )
    assert store.get("worker-session").status is SessionStatus.ORPHANED


@pytest.mark.asyncio
async def test_worker_binds_live_input_to_shared_agent_turn_boundary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.runners.agent_turn_context import AgentTurnContext

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        current = store.get(request.session_id)
        inbox = BackgroundInputInbox(store)
        inbox.enqueue(
            request.session_id,
            "continue with the next workflow step",
            owner_attempt=current.attempt,
            lease_token=current.lease_token,
            message_id="manager-command-1",
        )
        context = AgentTurnContext(
            text=request.intent,
            runner=object(),  # type: ignore[arg-type]
            processor=object(),  # type: ignore[arg-type]
        )
        assert context.next_queued_message is not None
        assert context.next_queued_message() == "continue with the next workflow step"
        assert fake_session.app_state.conversation.events == [
            (
                "user_message",
                {
                    "text": "continue with the next workflow step",
                    "source": "agents-manager",
                },
                "manager-command-1",
            )
        ]

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    receipt = BackgroundInputInbox(store).receipts(request.session_id)[0]
    assert receipt.state == "completed"
    assert store.get(request.session_id).status is SessionStatus.COMPLETED


@pytest.mark.asyncio
async def test_live_slash_input_is_handled_by_target_router_and_session_stays_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The worker forwards command text to its own registry, not the manager."""
    from agenthicc.background.input_inbox import BackgroundInputInbox
    from agenthicc.runners.agent_turn_context import AgentTurnContext

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()
    fake_session.model_label = "test-model"

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(_session: object, request: WorkerRequest) -> None:
        current = store.get(request.session_id)
        BackgroundInputInbox(store).enqueue(
            request.session_id,
            "/status",
            owner_attempt=current.attempt,
            lease_token=current.lease_token,
            message_id="forwarded-status-command",
        )
        context = AgentTurnContext(
            text=request.intent,
            runner=object(),  # type: ignore[arg-type]
            processor=object(),  # type: ignore[arg-type]
        )
        assert context.next_queued_message is not None
        assert context.next_queued_message() is None

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    exit_code = await run_worker(request, store)
    assert exit_code == 0, store.get(request.session_id).error
    saved = store.get(request.session_id)
    receipt = BackgroundInputInbox(store).receipts(request.session_id)[0]
    assert saved.status is SessionStatus.ORPHANED
    assert saved.worker_exit_reason == "target_input_handled"
    assert receipt.state == "completed"
    assert any(
        kind == "assistant_message" and "worker-session" in str(payload.get("text"))
        for kind, payload, _id in fake_session.app_state.conversation.events
    )


@pytest.mark.asyncio
async def test_worker_drains_input_arriving_after_last_agent_safe_boundary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()
    observed_intents: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        observed_intents.append(request.intent)
        if len(observed_intents) == 1:
            current = store.get(request.session_id)
            BackgroundInputInbox(store).enqueue(
                request.session_id,
                "arrived just after the final tool boundary",
                owner_attempt=current.attempt,
                lease_token=current.lease_token,
                message_id="late-manager-command",
            )

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    assert observed_intents == [
        "do deterministic work",
        "arrived just after the final tool boundary",
    ]
    receipt = BackgroundInputInbox(store).receipts(request.session_id)[0]
    assert receipt.state == "completed"
    assert fake_session.app_state.conversation.events[0][2] == "late-manager-command"


@pytest.mark.asyncio
async def test_late_manager_input_during_workflow_is_forwarded_as_normal_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Workflow worker",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="start the workflow",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session()
    workflow_calls: list[str] = []
    delivered: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    def select(*args: object, **kwargs: object) -> str | None:
        return None

    async def execute(
        session: object,
        workflow_name: str,
        intent: str,
        **kwargs: object,
    ) -> object:
        workflow_calls.append(intent)
        if len(workflow_calls) == 1:
            current = store.get("worker-session")
            BackgroundInputInbox(store).enqueue(
                "worker-session",
                "continue from the saved phase",
                owner_attempt=current.attempt,
                lease_token=current.lease_token,
                message_id="late-workflow-input",
            )
        return SimpleNamespace(status="complete", error=None)

    async def direct(_session: object, direct_request: WorkerRequest) -> None:
        delivered.append(direct_request.intent)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._select_headless_workflow_resume", select)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="demo",
        intent="start the workflow",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    assert workflow_calls == ["start the workflow"]
    assert delivered == ["continue from the saved phase"]
    receipt = BackgroundInputInbox(store).receipts(request.session_id)[0]
    assert receipt.state == "completed"


@pytest.mark.asyncio
async def test_worker_first_turn_sees_attested_mode_from_production_session_builder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real turn adapter sees attested AppState before fake provider dispatch."""
    from agenthicc.agents import registry as agents_registry
    from agenthicc.agents.registry import build_agents_registry as build_builtin_agents_registry
    from agenthicc.commands import plugin_loader
    from agenthicc.memory import journal as memory_journal
    from agenthicc.memory import layers
    from agenthicc.plugins import discovery
    from agenthicc.plugins.discovery import PluginToolSet
    from agenthicc.commands.plugin_loader import CommandPluginSet
    from agenthicc.runners import tui_session
    from agenthicc.skills import bootstrap, loader
    from agenthicc.skills.loader import SkillDiscoveryResult
    from agenthicc.session_service import SessionService
    from agenthicc.workflows import registry as workflows_registry
    from agenthicc.workflows.registry import WorkflowRegistry

    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    session_root = home / ".agenthicc" / "sessions"
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(tui_session, "_SESSIONS_DIR", session_root)
    monkeypatch.setattr("agenthicc.tui.runtime.session_log._SESSIONS_DIR", session_root)
    monkeypatch.setattr(
        "agenthicc.tui.runtime.session_log._SESSION_INDEX", session_root / "index.json"
    )
    monkeypatch.setattr(memory_journal, "_SESSIONS_DIR", session_root)
    monkeypatch.setattr(
        "agenthicc.session_service.SessionService",
        lambda: SessionService(store_root=tmp_path / "service"),
    )
    monkeypatch.chdir(workspace)
    fake_agent_runner = object()
    monkeypatch.setattr(
        tui_session, "_build_agent_runner", lambda *args, **kwargs: fake_agent_runner
    )
    monkeypatch.setattr(bootstrap, "bootstrap_default_skills", lambda **kwargs: 0)
    monkeypatch.setattr(
        loader, "discover_skills_with_diagnostics", lambda **kwargs: SkillDiscoveryResult({}, ())
    )
    workflow_registry = WorkflowRegistry()
    monkeypatch.setattr(
        workflows_registry, "build_workflow_registry", lambda **kwargs: workflow_registry
    )
    monkeypatch.setattr(
        agents_registry,
        "build_agents_registry",
        lambda **kwargs: build_builtin_agents_registry(load_external=False),
    )
    monkeypatch.setattr(discovery, "discover_project_tools", lambda **kwargs: PluginToolSet())
    monkeypatch.setattr(discovery, "warn_conflicts", lambda tools: None)
    monkeypatch.setattr(
        plugin_loader, "discover_command_plugins", lambda **kwargs: CommandPluginSet()
    )
    monkeypatch.setattr(layers, "GlobalMemoryLayer", lambda: layers.SessionMemoryLayer())

    config_file = workspace / "agenthicc.toml"
    config_file.write_text("[tools]\n", encoding="utf-8")
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    first_turn_observations: list[tuple[str, str, str, bool]] = []

    async def fake_provider_turn(*args: object, **kwargs: object) -> None:
        app_state = kwargs["app_state"]
        mode_manager = app_state.active_mode()
        active_mode = mode_manager.name
        durable = store.get("worker-session")
        assert args[0] == "deterministic first turn"
        assert args[1] is fake_agent_runner
        assert durable.mode_application_status.value == "applied"
        assert durable.mode_application_attempt == durable.attempt
        first_turn_observations.append(
            (
                active_mode,
                mode_manager.name,
                durable.mode_name,
                app_state.cli_flags.dangerously_skip_permissions,
            )
        )

    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", fake_provider_turn)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="deterministic first turn",
        cwd=str(workspace),
        config_path=str(config_file),
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="YOLO",
    )

    exit_code = await run_worker(request, store)
    assert exit_code == 0, store.get("worker-session").error
    assert first_turn_observations == [("Yolo", "Yolo", "Yolo", False)]
    persisted = BackgroundStore(store.root).get("worker-session")
    assert persisted.requested_mode_name == "YOLO"
    assert persisted.mode_name == "Yolo"
    assert persisted.mode_application_status.value == "applied"


@pytest.mark.asyncio
async def test_worker_records_failure_without_resurrecting_cancelled_job(
    monkeypatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        raise RuntimeError("controlled failure")

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )
    assert await run_worker(request, store) == 1
    failed = store.get("worker-session")
    assert failed.status is SessionStatus.FAILED
    assert failed.error == "RuntimeError: controlled failure"


@pytest.mark.asyncio
@pytest.mark.parametrize("requested_mode", ["DefinitelyNotAMode", ""])
async def test_invalid_requested_mode_is_a_durable_startup_failure(
    monkeypatch, tmp_path: Path, requested_mode: str
) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    agent_invocations: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        assert kwargs["mode_name"] == requested_mode
        raise ValueError(f"Unknown mode {requested_mode!r}. Choose one of: Safe, Plan, Yolo.")

    async def direct(session: object, request: WorkerRequest) -> None:
        agent_invocations.append(request.session_id)

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)

    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name=requested_mode,
    )

    assert await run_worker(request, store) == 1
    failed = store.get("worker-session")
    assert failed.status is SessionStatus.FAILED
    assert f"Unknown mode {requested_mode!r}" in (failed.error or "")
    assert failed.mode_application_status.value == "failed"
    assert failed.mode_name == ""
    assert agent_invocations == []


@pytest.mark.asyncio
async def test_worker_refuses_first_turn_when_mode_attestation_cannot_be_persisted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    agent_invocations: list[str] = []
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        agent_invocations.append(request.session_id)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    def fail_attestation(*args: object, **kwargs: object) -> object:
        raise OSError("durable store unavailable")

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    monkeypatch.setattr(store, "record_mode_application", fail_attestation)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="must not execute before attestation",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )

    assert await run_worker(request, store) == 1
    failed = store.get("worker-session")
    assert failed.status is SessionStatus.FAILED
    assert failed.mode_application_status.value == "failed"
    assert failed.mode_name == ""
    assert "durable store unavailable" in failed.mode_application_error
    assert agent_invocations == []


@pytest.mark.asyncio
async def test_worker_wall_timeout_is_recorded(monkeypatch, tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def direct(session: object, request: WorkerRequest) -> None:
        await asyncio.sleep(0.05)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", direct)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="",
        intent="do deterministic work",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        wall_timeout_s=0.001,
    )
    assert await run_worker(request, store) == 1
    failed = store.get("worker-session")
    assert failed.status is SessionStatus.FAILED
    assert failed.error is not None and "TimeoutError" in failed.error


@pytest.mark.asyncio
async def test_worker_uses_headless_workflow_result(monkeypatch, tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "workflow-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "workflow-session",
            title="Workflow test",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="run workflow",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        assert kwargs["mode_name"] == "Yolo"
        return fake_session

    async def execute(session: object, workflow_name: str, intent: str) -> object:
        assert workflow_name == "demo"
        assert intent == "run workflow"
        assert session.mode_manager.active_name == "Yolo"
        return SimpleNamespace(status="complete", error=None)

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="workflow-session",
        workflow_name="demo",
        intent="run workflow",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
    )
    assert await run_worker(request, store) == 0
    completed = store.get("workflow-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.mode_name == "Yolo"


@pytest.mark.asyncio
async def test_resume_only_worker_does_not_replay_completed_goal_without_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Completed goal",
            cwd=str(tmp_path),
            workflow_name="goal_flow",
            intent="do not replay this completed goal",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session()
    executed: list[str] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def should_not_execute(*args: object, **kwargs: object) -> object:
        executed.append("called")
        raise AssertionError("resume-only handoff must not start a fresh workflow")

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", should_not_execute)
    monkeypatch.setattr("agenthicc.background.worker._run_direct_turn", should_not_execute)
    monkeypatch.setattr(
        "agenthicc.runners.headless._select_headless_workflow_resume", lambda *_: None
    )
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)

    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="goal_flow",
        intent="do not replay this completed goal",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
        resume_existing_only=True,
    )
    assert await run_worker(request, store) == 0
    completed = store.get("worker-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.latest_activity == "No resumable workflow work"
    assert completed.worker_exit_reason == "no_resumable_work"
    assert executed == []


@pytest.mark.asyncio
async def test_resume_only_worker_continues_the_existing_goal_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "worker-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "worker-session",
            title="Recover goal",
            cwd=str(tmp_path),
            workflow_name="goal_flow",
            intent="historical session intent",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session()
    observed: list[tuple[str, str, str | None]] = []

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def execute(
        _session: object,
        workflow_name: str,
        intent: str,
        *,
        resume_run_id: str | None = None,
    ) -> object:
        observed.append((workflow_name, intent, resume_run_id))
        return SimpleNamespace(status="complete", error=None, phases=("implement",))

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr(
        "agenthicc.runners.headless._select_headless_workflow_resume",
        lambda _session, _workflow: "saved-later-phase-run",
    )
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)

    request = WorkerRequest(
        session_id="worker-session",
        workflow_name="goal_flow",
        intent="historical session intent is not a new prompt",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
        mode_name="Yolo",
        resume_existing_only=True,
    )
    assert await run_worker(request, store) == 0
    completed = store.get("worker-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.phase_history == ("implement",)
    assert observed == [("goal_flow", request.intent, "saved-later-phase-run")]


@pytest.mark.asyncio
async def test_worker_persists_workflow_phase_history(monkeypatch, tmp_path: Path) -> None:
    """A background workflow leaves phase metadata in the durable registry."""

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "phase-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "phase-session",
            title="Phase history",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="run phases",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session()

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def execute(session: object, workflow_name: str, intent: str) -> object:
        assert workflow_name == "demo"
        assert intent == "run phases"
        return SimpleNamespace(
            status="complete",
            error=None,
            phases=("plan", "execute"),
        )

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless.execute_workflow", execute)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="phase-session",
        workflow_name="demo",
        intent="run phases",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    completed = store.get("phase-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.current_phase == "execute"
    assert completed.phase_history == ("plan", "execute")
    assert completed.exit_reason == "Workflow complete"


@pytest.mark.asyncio
async def test_project_workflow_runs_through_background_worker(monkeypatch, tmp_path: Path) -> None:
    """A real project-local workflow plugin uses the background execution path."""

    workflow_dir = tmp_path / ".agenthicc" / "workflows"
    workflow_dir.mkdir(parents=True)
    (workflow_dir / "project_flow.py").write_text(
        "from agenthicc.kernel import Event\n"
        "from agenthicc.workflows.plugin import PhaseRunRecord, PhaseSpec, WorkflowPlugin, WorkflowRun\n"
        "\n"
        "class ProjectFlow(WorkflowPlugin):\n"
        "    name = 'project_flow'\n"
        "    phases = [PhaseSpec(name='plan', agent_type='human')]\n"
        "\n"
        "    @classmethod\n"
        "    def build_runner(cls, config, mode_manager):\n"
        "        class Runner:\n"
        "            async def run(self, intent):\n"
        "                run_id = 'project-run'\n"
        "                config.app_state.workflow_run.set(WorkflowRun(\n"
        "                    run_id=run_id, workflow_name=cls.name, intent=intent,\n"
        "                    current_phase=None, status='complete',\n"
        "                    phase_history=[PhaseRunRecord(\n"
        "                        phase_name='plan', role='human', approved=True,\n"
        "                        output_summary='project output', iteration=1, duration_s=0.01\n"
        "                    )]\n"
        "                ))\n"
        "                await config.processor.emit(Event.create(\n"
        "                    'WorkflowPhaseCompleted',\n"
        "                    {'run_id': run_id, 'phase_name': 'plan'},\n"
        "                ))\n"
        "\n"
        "            async def resume(self, context):\n"
        "                return None\n"
        "        return Runner()\n",
        encoding="utf-8",
    )

    from agenthicc.workflows.registry import build_workflow_registry

    registry = build_workflow_registry(
        project_dir=tmp_path / ".agenthicc",
        user_dir=tmp_path / "user" / ".agenthicc",
    )
    assert registry.get_entry("project_flow") is not None
    assert registry.get_entry("project_flow").source == "project"  # type: ignore[union-attr]

    store = BackgroundStore(tmp_path / "background")
    artifact = tmp_path / "sessions" / "project-session"
    artifact.mkdir(parents=True)
    store.create(
        BackgroundSession.create(
            "project-session",
            title="Project workflow",
            cwd=str(tmp_path),
            workflow_name="project_flow",
            intent="inspect project workflow",
            artifact_dir=str(artifact),
        )
    )
    fake_session = _Session(TUIAppState.create())
    fake_session.workflow_registry = registry
    fake_session.agents_registry = object()
    fake_session.mode_manager = SimpleNamespace(active_name="Safe")

    async def build(*args: object, **kwargs: object) -> _Session:
        return fake_session

    async def close(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    monkeypatch.setattr("agenthicc.runners.headless._close_headless_session", close)
    request = WorkerRequest(
        session_id="project-session",
        workflow_name="project_flow",
        intent="inspect project workflow",
        cwd=str(tmp_path),
        config_path=None,
        set_overrides=(),
        dangerously_skip_permissions=False,
    )

    assert await run_worker(request, store) == 0
    completed = store.get("project-session")
    assert completed.status is SessionStatus.COMPLETED
    assert completed.phase_history == ("plan",)
    assert completed.latest_activity == "Workflow complete"

    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *args, **kwargs: SimpleNamespace(pid=4321),
    )
    supervisor.archive("project-session")
    resumed = supervisor.resume("project-session")
    assert resumed.status is SessionStatus.STARTING
    assert resumed.phase_history == ("plan",)
    assert resumed.resume_marker == "resume:2"


def test_cli_handlers_return_redacted_status(monkeypatch, tmp_path: Path, capsys) -> None:
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext

    store = BackgroundStore(tmp_path / "background")
    session = BackgroundSession.create(
        "cli-session",
        title="CLI session",
        cwd=str(tmp_path),
        workflow_name="demo",
        intent="private prompt",
    )
    store.create(session)
    monkeypatch.setattr(background, "_store_and_supervisor", lambda ctx: (store, object()))
    background.agents_status(CLIContext(), "cli-session", True)
    output = capsys.readouterr().out
    assert "cli-session" in output
    assert "private prompt" not in output


def test_cli_status_redacts_secret_patterns(monkeypatch, tmp_path: Path, capsys) -> None:
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext

    store = BackgroundStore(tmp_path / "background")
    store.create(
        BackgroundSession.create(
            "secret-session",
            title="Bearer sk-ant-1234567890123456",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="ignored",
        ).evolve(error="Bearer sk-ant-1234567890123456")
    )
    monkeypatch.setattr(background, "_store_and_supervisor", lambda ctx: (store, object()))
    background.agents_status(CLIContext(), "secret-session", True)
    output = capsys.readouterr().out
    assert "sk-ant-1234567890123456" not in output
    assert "<redacted>" in output


@pytest.mark.asyncio
async def test_background_approval_waits_for_manager_decision(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    _queued(tmp_path, store)
    store.claim("worker-session", pid=1, lease_token="worker")
    service = BackgroundApprovalService(store, "worker-session")
    task = asyncio.create_task(service.request_approval(_approval_request("write_file")))
    deadline = asyncio.get_running_loop().time() + 2.0
    while store.get("worker-session").status is not SessionStatus.WAITING_APPROVAL:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("approval request did not become visible")
        await asyncio.sleep(0.01)
    store.update("worker-session", approval_decision=True)
    response = await asyncio.wait_for(task, timeout=2.0)
    assert response.allowed is True
    assert store.get("worker-session").status is SessionStatus.RUNNING
