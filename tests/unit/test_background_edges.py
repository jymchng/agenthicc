"""Failure-path and control-surface coverage for PRD-141."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.background import (
    BackgroundSession,
    BackgroundStore,
    BackgroundSupervisor,
    InvalidSessionTransition,
    SessionStatus,
)
from agenthicc.background.integration import _handoff, _last_user_text
from agenthicc.background.settings import (
    BackgroundSettings,
    background_enabled,
    load_background_settings,
)
from agenthicc.background.worker import (
    BackgroundApprovalService,
    WorkerRequest,
    _load_request,
    _run_direct_turn,
    run_worker,
)
from agenthicc.config import InstructionSettings
from agenthicc.tools.approval import ApprovalRequest
from tests.session_fakes import session_context

pytestmark = pytest.mark.unit


def _approval_request(tool_name: str) -> ApprovalRequest:
    """A real tool approval request, as the approval gate builds them."""
    return ApprovalRequest(
        tool_name=tool_name,
        tool_use_id=f"call-{tool_name}",
        tool_input={},
        capabilities=frozenset({"write"}),
        event=asyncio.Event(),
    )


def _tui_session(**fields: object) -> SimpleNamespace:
    """A stand-in TUISession carrying the handoff state TUISession declares."""
    announced: list[tuple[str, str]] = []
    state: dict[str, object] = {
        "announced": announced,
        "announce_backgrounded": lambda session_id, status: announced.append((session_id, status)),
        "_background_intent": "",
        "_background_handoff_state": "idle",
        "_background_prepared_supervisor": None,
        "_background_prepared_session_id": None,
        "_last_submitted_text": "",
        "_agent_task": None,
    }
    state.update(fields)
    return SimpleNamespace(**state)


def _record(tmp_path: Path, sid: str = "edge-session") -> BackgroundSession:
    artifact = tmp_path / "sessions" / sid
    artifact.mkdir(parents=True, exist_ok=True)
    return BackgroundSession.create(
        sid,
        title="Edge",
        cwd=str(tmp_path),
        workflow_name="demo",
        intent="do work",
        artifact_dir=str(artifact),
    )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("enabled", "yes", "enabled"),
        ("store_path", 4, "store_path"),
        ("max_workers", True, "max_workers"),
        ("max_workers", -1, "max_workers"),
        ("cancel_grace_s", "slow", "cancel_grace_s"),
        ("cancel_grace_s", float("inf"), "cancel_grace_s"),
    ],
)
def test_background_settings_reject_unsafe_values(field: str, value: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        BackgroundSettings.from_mapping({field: value})


def test_background_settings_ignore_bad_toml_and_support_disable_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenthicc.background.settings import _override_value

    assert _override_value("[") == "["
    bad = tmp_path / "bad.toml"
    bad.write_text("[background\n", encoding="utf-8")
    settings = load_background_settings(config_path=str(bad), overrides=("unrelated=true",))
    assert settings.max_workers == 4
    assert settings.max_workers_per_project == 4
    disabled = BackgroundSettings(enabled=False)
    assert not background_enabled(disabled)
    monkeypatch.setenv("AGENTHICC_DISABLE_BACKGROUND", "1")
    assert not background_enabled(BackgroundSettings())


def test_worker_request_validation_and_json_loading(tmp_path: Path) -> None:
    request = WorkerRequest.from_mapping(
        {
            "session_id": "s",
            "intent": "go",
            "cwd": str(tmp_path),
            "workflow_name": "demo",
            "set_overrides": ["execution.model=x", 3],
            "wall_timeout_s": 2,
            "max_activity_bytes": 100,
            "resume_existing_only": True,
        }
    )
    assert request.set_overrides == ("execution.model=x",)
    assert request.wall_timeout_s == 2.0
    assert request.resume_existing_only is True
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request.__dict__), encoding="utf-8")
    assert _load_request(path).session_id == "s"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        _load_request(path)
    with pytest.raises(ValueError, match="requires"):
        WorkerRequest.from_mapping({})


def test_supervisor_validates_limits_and_worker_launch_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="max_workers"):
        BackgroundSupervisor(max_workers=0)
    with pytest.raises(ValueError, match="max_workers_per_project"):
        BackgroundSupervisor(max_workers_per_project=0)
    store = BackgroundStore(tmp_path / "background")
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    with pytest.raises(ValueError, match="invalid"):
        supervisor._request_path("../escape")
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("no process")),
    )
    failed = supervisor.submit(intent="launch failure", cwd=str(tmp_path))
    assert failed.status is SessionStatus.FAILED
    assert "Worker launch failed" in (failed.error or "")


def test_supervisor_handoff_cancel_and_approval_edges(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *args, **kwargs: SimpleNamespace(pid=4321),
    )
    created = supervisor.handoff(
        session_id="handoff", intent="continue", cwd=str(tmp_path), workflow_name="demo"
    )
    assert created.status is SessionStatus.QUEUED
    from agenthicc.background.supervisor import _WorkerProcessState

    monkeypatch.setattr(
        supervisor,
        "_worker_process_state",
        lambda _session: _WorkerProcessState.LIVE,
    )
    with pytest.raises(InvalidSessionTransition, match="already managed"):
        supervisor.handoff(session_id="handoff", intent="duplicate", cwd=str(tmp_path))
    assert supervisor.cancel("handoff").status is SessionStatus.CANCELLED
    assert supervisor.cancel("handoff").status is SessionStatus.CANCELLED
    with pytest.raises(InvalidSessionTransition, match="not waiting"):
        supervisor.approve("handoff", True)
    monkeypatch.setattr(supervisor, "_alive", lambda pid: False)
    monkeypatch.setattr(supervisor, "_terminate", lambda pid: None)
    supervisor._terminate(99999)


def test_handoff_reconciles_dead_worker_only_with_current_foreground_lease(
    tmp_path: Path,
) -> None:
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store = BackgroundStore(tmp_path / "background")
    stale = _record(tmp_path, "killed-worker").evolve(
        status=SessionStatus.RUNNING,
        attempt=4,
        worker_pid=2_147_483_647,
        lease_token="old-worker-token",
    )
    store.create(stale)
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")

    with pytest.raises(InvalidSessionTransition, match="current foreground ownership"):
        supervisor.handoff(session_id=stale.session_id, intent="continue", start=False)
    assert store.get(stale.session_id).status is SessionStatus.RUNNING

    owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(stale.session_id)
    try:
        prepared = supervisor.handoff(
            session_id=stale.session_id,
            intent="continue with the selected model",
            start=False,
            resume_existing_only=True,
            foreground_owner_lease=owner,
        )
        assert prepared.session_id == stale.session_id
        assert prepared.status is SessionStatus.STARTING
        assert prepared.attempt == 4
        assert prepared.attempt_history[-1].status is SessionStatus.ORPHANED
        request = json.loads(
            (store.root / "requests" / f"{stale.session_id}.json").read_text(encoding="utf-8")
        )
        assert request["session_id"] == stale.session_id
        assert request["resume_existing_only"] is True
        assert request["intent"] == "continue with the selected model"
    finally:
        owner.release()


def test_handoff_fails_closed_for_unverifiable_worker_and_dispatch_claim(
    tmp_path: Path,
) -> None:
    from agenthicc.background.model import QueueDispatchState
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store = BackgroundStore(tmp_path / "background")
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    unknown = _record(tmp_path, "unknown-worker").evolve(
        status=SessionStatus.RUNNING,
        attempt=2,
        worker_pid=None,
        lease_token="possibly-live",
    )
    store.create(unknown)
    owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(unknown.session_id)
    try:
        with pytest.raises(InvalidSessionTransition, match="cannot be verified"):
            supervisor.handoff(
                session_id=unknown.session_id,
                intent="continue",
                start=False,
                foreground_owner_lease=owner,
            )
        assert store.get(unknown.session_id).status is SessionStatus.RUNNING

        claimed = _record(tmp_path, "claimed-without-pid").evolve(
            status=SessionStatus.STARTING,
            dispatch_state=QueueDispatchState.CLAIMED,
            dispatch_claimed_at=time.time(),
            worker_pid=None,
        )
        store.create(claimed)
        with pytest.raises(InvalidSessionTransition, match="dispatch has a live claim"):
            supervisor.handoff(
                session_id=claimed.session_id,
                intent="continue",
                start=False,
                foreground_owner_lease=owner,
            )
        assert store.get(claimed.session_id).status is SessionStatus.STARTING
    finally:
        owner.release()


def test_handoff_reconciliation_cas_race_does_not_overwrite_newer_worker_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store = BackgroundStore(tmp_path / "background")
    stale = _record(tmp_path, "worker-race").evolve(
        status=SessionStatus.RUNNING,
        attempt=3,
        worker_pid=2_147_483_647,
        lease_token="lease-a",
    )
    store.create(stale)
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(stale.session_id)
    observed: list[float] = []

    def win_race(session_id: str, **_kwargs: object) -> BackgroundSession:
        current = store.get(session_id)
        newer_timestamp = (current.last_active or 1.0) + 1.0
        observed.append(newer_timestamp)
        store.update(session_id, last_active=newer_timestamp)
        raise InvalidSessionTransition("activity changed")

    monkeypatch.setattr(store, "mark_orphaned", win_race)
    try:
        with pytest.raises(InvalidSessionTransition, match="changed during handoff"):
            supervisor.handoff(
                session_id=stale.session_id,
                intent="continue",
                start=False,
                foreground_owner_lease=owner,
            )
        current = store.get(stale.session_id)
        assert current.status is SessionStatus.RUNNING
        assert current.last_active == observed[0]
    finally:
        owner.release()


def test_mark_orphaned_cas_rejects_changed_dispatch_state(tmp_path: Path) -> None:
    from agenthicc.background.model import QueueDispatchState

    store = BackgroundStore(tmp_path / "background")
    active = _record(tmp_path, "dispatch-state-race").evolve(
        status=SessionStatus.RUNNING,
        attempt=1,
        worker_pid=2_147_483_647,
        lease_token="worker-lease",
    )
    store.create(active)
    store.update(active.session_id, dispatch_state=QueueDispatchState.FAILED)
    changed_dispatch = store.get(active.session_id)

    with pytest.raises(InvalidSessionTransition, match="dispatch state changed"):
        store.mark_orphaned(
            active.session_id,
            expected_attempt=active.attempt,
            expected_lease_token=active.lease_token,
            expected_status=active.status,
            expected_last_active=changed_dispatch.last_active,
            expected_dispatch_state=active.dispatch_state,
        )
    assert store.get(active.session_id).status is SessionStatus.RUNNING


def test_store_rejects_corrupt_events_and_applies_filters(tmp_path: Path) -> None:
    from agenthicc.background.store import _json_object

    assert _json_object("not an object") == {}
    store = BackgroundStore(tmp_path / "background")
    store.events_path.parent.mkdir(parents=True, exist_ok=True)
    store.events_path.write_text(
        json.dumps({"event_type": "created", "payload": {"session_id": ""}})
        + "\n"
        + json.dumps({"event_type": "updated", "payload": {"session_id": "unknown"}})
        + "\n",
        encoding="utf-8",
    )
    assert store.list() == []
    store.create(_record(tmp_path, "filter-session"))
    assert store.list(cwd=str(tmp_path), workflow_name="demo", status=SessionStatus.QUEUED)
    assert store.list(cwd=str(tmp_path / "other")) == []
    with pytest.raises(KeyError):
        store.get("missing")


def test_store_same_state_and_trash_manifest_edge_cases(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path, "empty-artifact").evolve(artifact_dir=""))
    store.transition("empty-artifact", SessionStatus.QUEUED, latest_activity="still queued")
    deleted = store.delete("empty-artifact", force=True)
    assert deleted.status is SessionStatus.DELETED
    with pytest.raises(InvalidSessionTransition, match="Deleted"):
        store.transition("empty-artifact", SessionStatus.RUNNING)
    assert store.restore_deleted("empty-artifact").status is SessionStatus.COMPLETED


async def _hub_for(
    store: BackgroundStore, supervisor: object, tmp_path: Path, console: object | None = None
) -> object:
    from rich.console import Console

    from agenthicc.tui.workspace.agents_hub import AgentsHub
    from agenthicc.tui.workspace.agents_hub.prefs import HubPrefs

    hub = AgentsHub(
        console if isinstance(console, Console) else Console(record=True),
        store=store,
        supervisor=supervisor,  # type: ignore[arg-type]
        prefs=HubPrefs(path=tmp_path / "hub.json"),
    )
    await hub.start()
    await hub.settle()
    return hub


async def test_hub_reports_failed_actions_and_lists_without_a_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from rich.console import Console

    from agenthicc.tui.cbreak_reader import Key
    from agenthicc.tui.workspace.agents_hub import AgentsHub, HubResult

    store = BackgroundStore(tmp_path / "background")
    session = _record(tmp_path, "manager-edge")
    store.create(session)
    store.transition("manager-edge", SessionStatus.STARTING)
    store.transition("manager-edge", SessionStatus.RUNNING)
    store.transition("manager-edge", SessionStatus.COMPLETED)

    def fail(*args: object, **kwargs: object) -> object:
        raise RuntimeError("controlled action failure")

    real = BackgroundSupervisor(store)
    bad = SimpleNamespace(
        delete=fail,
        cancel=fail,
        archive=fail,
        restore_deleted=fail,
        approve=fail,
        queue_positions=real.queue_positions,
        recover_stale=real.recover_stale,
    )
    hub = await _hub_for(store, bad, tmp_path)
    assert isinstance(hub, AgentsHub)
    try:
        hub.set_search("manager")
        hub.handle_key(Key.CHAR, "?")
        hub.render(100, 30)
        hub.handle_key(Key.ESC, "")
        hub.handle_key(Key.CHAR, "A")  # archive the finished agent
        await hub.settle()
        assert "controlled action failure" in hub.notice
        hub.handle_key(Key.CTRL_X, "")
        await hub.settle()
        assert "controlled action failure" in hub.notice
    finally:
        await hub.stop()

    backend = SimpleNamespace(is_interactive=lambda: False)
    monkeypatch.setattr("agenthicc.tui.terminal.backend.get_backend", lambda: backend)
    console = Console(record=True, width=120)
    listing = AgentsHub(console, store=store, supervisor=real)
    assert await listing.run() == HubResult("exit")
    assert "manager-edge" in console.export_text()


async def test_hub_navigates_an_empty_list_and_opens_a_failed_agent(tmp_path: Path) -> None:
    from agenthicc.tui.cbreak_reader import Key
    from agenthicc.tui.workspace.agents_hub import AgentsHub, HubResult

    store = BackgroundStore(tmp_path / "background")
    hub = await _hub_for(store, BackgroundSupervisor(store), tmp_path)
    assert isinstance(hub, AgentsHub)
    try:
        assert hub.selected_row() is None
        hub.render(100, 20)
        hub.handle_key(Key.UP, "")
        hub.handle_key(Key.DOWN, "")
        hub.handle_key(Key.CTRL_R, "")
        assert hub.handle_key(Key.ENTER, "") is None
        assert hub.handle_key(Key.CHAR, "q") == HubResult("exit")

        session = _record(tmp_path, "unavailable-activity").evolve(
            status=SessionStatus.FAILED, error="error summary"
        )
        Path(session.artifact_dir, "conversation.jsonl").write_text("bad\n{}\n", encoding="utf-8")
        store.create(session)
        hub._request_load("test", force=True)
        await hub.settle()
        assert hub.handle_key(Key.ENTER, "") is None
        await hub.settle()
        assert hub.detail_session_id == "unavailable-activity"
        from rich.console import Console

        console = Console(record=True, width=100)
        console.print(hub.render(100, 40))
        assert "error summary" in console.export_text()
    finally:
        await hub.stop()


async def test_ctrl_c_leaves_the_hub_from_any_state(tmp_path: Path) -> None:
    from agenthicc.tui.cbreak_reader import Key
    from agenthicc.tui.workspace.agents_hub import AgentsHub, HubResult

    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path, "ctrl-c"))
    hub = await _hub_for(store, BackgroundSupervisor(store), tmp_path)
    assert isinstance(hub, AgentsHub)
    try:
        hub.handle_key(Key.CHAR, "/")  # typing a search
        assert hub.handle_key(Key.CTRL_C, "") == HubResult("exit")
        hub.handle_key(Key.ESC, "")
        hub.handle_key(Key.CHAR, "?")  # help shown
        assert hub.handle_key(Key.CTRL_C, "") == HubResult("exit")
    finally:
        await hub.stop()


async def test_hub_control_surface_and_transcript_redaction(tmp_path: Path) -> None:
    from rich.console import Console

    from agenthicc.tui.cbreak_reader import Key
    from agenthicc.tui.workspace.agents_hub import AgentsHub

    store = BackgroundStore(tmp_path / "background")
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    approval = _record(tmp_path, "manager-approval")
    waiting_input = _record(tmp_path, "manager-input")
    complete = _record(tmp_path, "manager-complete")
    for item in (approval, waiting_input, complete):
        store.create(item)
        store.transition(item.session_id, SessionStatus.STARTING)
        store.transition(item.session_id, SessionStatus.RUNNING)
    store.transition(approval.session_id, SessionStatus.WAITING_APPROVAL, approval_request="write")
    store.transition(waiting_input.session_id, SessionStatus.WAITING_INPUT, input_request="answer")
    store.transition(complete.session_id, SessionStatus.COMPLETED)
    conversation = Path(approval.artifact_dir) / "conversation.jsonl"
    conversation.parent.mkdir(parents=True, exist_ok=True)
    conversation.write_text(
        "bad\n"
        + json.dumps({"kind": "text", "payload": {"text": "token=secret-value"}})
        + "\n"
        + json.dumps({"kind": "error", "payload": "not a mapping"})
        + "\n",
        encoding="utf-8",
    )
    console = Console(record=True, width=120)
    hub = await _hub_for(store, supervisor, tmp_path, console)
    assert isinstance(hub, AgentsHub)
    try:
        # An approval recorded before the inbox is resolved on the session.
        hub._selected_key = f"session:{approval.session_id}"
        hub.handle_key(Key.ENTER, "")
        await hub.settle()
        console.print(hub.render(120, 40))
        hub.handle_key(Key.CHAR, "y")
        await hub.settle()
        # The worker resumes once it reads the recorded decision.
        assert store.get(approval.session_id).approval_decision is True
        hub.handle_key(Key.ESC, "")

        hub._selected_key = f"session:{complete.session_id}"
        hub.handle_key(Key.CHAR, "p")
        hub.handle_key(Key.CHAR, "v")
        hub.handle_key(Key.CHAR, "/")
        for ch in "complete":
            hub.handle_key(Key.CHAR, ch)
        hub.handle_key(Key.BACKSPACE, "")
        hub.handle_key(Key.ESC, "")
        hub.handle_key(Key.CHAR, "z")
        assert hub.paused
        hub.handle_key(Key.CHAR, "z")
        hub.handle_key(Key.CHAR, "?")
        console.print(hub.render(120, 40))
        hub.handle_key(Key.ESC, "")
        await hub.settle()
        assert store.get(complete.session_id).pinned

        hub.marked_ids.clear()
        hub._selected_key = f"session:{complete.session_id}"
        hub.handle_key(Key.CTRL_X, "")
        await hub.settle()
        assert store.get(complete.session_id, include_deleted=True).status is SessionStatus.DELETED
        assert all(row.session_id != complete.session_id for row in hub.rows)
    finally:
        await hub.stop()
    assert "secret-value" not in console.export_text()


def test_prd141_coverage_gate_builds_the_feature_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from agenthicc.background import coverage_gate

    calls: list[list[str]] = []
    monkeypatch.setattr(
        coverage_gate.subprocess,
        "run",
        lambda command, check: calls.append(command) or SimpleNamespace(returncode=0),
    )
    assert coverage_gate.main() == 0
    assert "--cov-fail-under=90" in calls[0]


@pytest.mark.asyncio
async def test_approval_service_denies_completed_or_removed_sessions(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path))
    store.transition("edge-session", SessionStatus.STARTING)
    store.transition("edge-session", SessionStatus.RUNNING)
    store.transition("edge-session", SessionStatus.COMPLETED)
    denied = await BackgroundApprovalService(store, "edge-session").request_approval(
        _approval_request("write")
    )
    assert denied.allowed is False


@pytest.mark.asyncio
async def test_approval_service_handles_rejection_and_cancellation(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path))
    store.claim("edge-session", pid=1, lease_token="lease")
    service = BackgroundApprovalService(store, "edge-session")
    task = asyncio.create_task(service.request_approval(_approval_request("write")))
    for _ in range(100):
        if store.get("edge-session").status is SessionStatus.WAITING_APPROVAL:
            break
        await asyncio.sleep(0.01)
    store.update("edge-session", approval_decision=False)
    response = await asyncio.wait_for(task, timeout=2)
    assert response.allowed is False
    assert store.get("edge-session").status is SessionStatus.RUNNING
    service.respond(False)
    service.reset_turn_memory()

    task = asyncio.create_task(service.request_approval(_approval_request("delete")))
    for _ in range(100):
        if store.get("edge-session").status is SessionStatus.WAITING_APPROVAL:
            break
        await asyncio.sleep(0.01)
    store.transition("edge-session", SessionStatus.CANCELLING)
    response = await asyncio.wait_for(task, timeout=2)
    assert response.allowed is False


@pytest.mark.asyncio
async def test_approval_service_handles_missing_session(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path, "approval-edge"))
    store.claim("approval-edge", pid=1, lease_token="lease")
    original_get = store.get
    calls = 0

    def missing_after_claim(session_id: str, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls > 3:
            raise KeyError(session_id)
        return original_get(session_id, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(store, "get", missing_after_claim)
    response = await BackgroundApprovalService(store, "approval-edge").request_approval(
        _approval_request("write")
    )
    assert response.allowed is False and "removed" in response.message
    monkeypatch.undo()


@pytest.mark.asyncio
async def test_background_input_round_trip_and_explicit_supervisor_route(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path, "input-session"))
    store.claim("input-session", pid=1, lease_token="input-lease")
    service = BackgroundApprovalService(store, "input-session")
    request = SimpleNamespace(tool_name="Questions", kind="questions")
    task = asyncio.create_task(service.request_approval(request))
    for _ in range(100):
        if store.get("input-session").status is SessionStatus.WAITING_INPUT:
            break
        await asyncio.sleep(0.01)
    assert store.get("input-session").input_request == "Questions"
    supervisor = BackgroundSupervisor(store, artifact_root=tmp_path / "sessions")
    submitted_answer = '  {"choice":"yes"}\n'
    waiting = supervisor.provide_input("input-session", submitted_answer)
    assert waiting.status is SessionStatus.WAITING_INPUT
    response = await asyncio.wait_for(task, timeout=2)
    assert response.allowed is True
    assert response.message == submitted_answer
    assert store.get("input-session").status is SessionStatus.RUNNING


def test_metadata_labels_and_expired_trash_cleanup(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    session = _record(tmp_path, "metadata-session").evolve(
        provider="anthropic", model="test-model", source="foreground", resume_marker="r1"
    )
    store.create(session)
    renamed = store.rename("metadata-session", "  A useful title  ")
    labeled = store.set_labels("metadata-session", ("one", "one", " two "))
    assert renamed.title == "A useful title"
    assert labeled.labels == ("one", "two")
    store.transition("metadata-session", SessionStatus.STARTING)
    store.transition("metadata-session", SessionStatus.RUNNING)
    completed = store.transition("metadata-session", SessionStatus.COMPLETED)
    assert completed.state_changed_at >= completed.created_at
    assert completed.provider == "anthropic"
    deleted = store.delete("metadata-session")
    trash = Path(deleted.trash_dir)
    assert trash.exists()
    old = time.time() - 10_000
    import os

    os.utime(trash, (old, old))
    assert store.purge_trash(older_than_s=1) == ["metadata-session"]
    assert not trash.exists()


@pytest.mark.asyncio
async def test_direct_turn_requires_runner_and_delegates_to_canonical_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = WorkerRequest("s", "", "intent", "/tmp", None, (), False)
    missing = session_context(agent_runner=None)
    with pytest.raises(RuntimeError, match="No LLM"):
        await _run_direct_turn(missing, request)
    calls: list[str] = []

    async def runner(*args: object, **kwargs: object) -> None:
        calls.append(str(args[0]))

    monkeypatch.setattr("agenthicc.runners.agent_turn._run_agent_turn", runner)
    from agenthicc.agents.registry import build_agents_registry
    from agenthicc.tui.conversation_store import AppState

    app_state = AppState.create()
    app_state.agent.set("default")
    session = session_context(
        agent_runner=object(),
        agents_registry=build_agents_registry(load_external=False),
        app_state=app_state,
        cfg=SimpleNamespace(
            execution=SimpleNamespace(max_agent_turns=3),
            agents=SimpleNamespace(skill_permissions_for=lambda name: object()),
            instructions=InstructionSettings(),
        ),
        processor=object(),
        session_memory=object(),
        skills={},
        mention_cache=object(),
        mcp_registry=None,
        approval_svc=object(),
        memory_router=None,
        semantic_index=None,
    )
    await _run_direct_turn(session, request)
    assert calls == ["intent"]


@pytest.mark.asyncio
async def test_worker_build_failure_is_persisted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path))

    async def build(*args: object, **kwargs: object) -> object:
        raise RuntimeError("bad config")

    monkeypatch.setattr("agenthicc.runners.tui_session._build_session_context", build)
    request = WorkerRequest("edge-session", "", "do work", str(tmp_path), None, (), False)
    assert await run_worker(request, store) == 1
    assert "bad config" in (store.get("edge-session").error or "")


@pytest.mark.asyncio
async def test_worker_cannot_claim_terminal_session(tmp_path: Path) -> None:
    store = BackgroundStore(tmp_path / "background")
    store.create(_record(tmp_path, "terminal-worker"))
    store.transition("terminal-worker", SessionStatus.STARTING)
    store.transition("terminal-worker", SessionStatus.RUNNING)
    store.transition("terminal-worker", SessionStatus.COMPLETED)
    request = WorkerRequest("terminal-worker", "", "do work", str(tmp_path), None, (), False)
    assert await run_worker(request, store) == 1


def test_agents_cli_opens_the_hub_with_tab_session_and_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext

    opened: list[dict[str, str]] = []

    async def open_hub(
        ctx: CLIContext, *, tab: str = "", session_id: str = "", run_id: str = ""
    ) -> None:
        opened.append({"tab": tab, "session_id": session_id, "run_id": run_id})

    monkeypatch.setattr(background, "_open_hub", open_hub)
    background.agents(CLIContext())
    background.agents(CLIContext(), session_id="abc", tab="history")
    assert opened == [
        {"tab": "", "session_id": "", "run_id": ""},
        {"tab": "history", "session_id": "abc", "run_id": ""},
    ]
    with pytest.raises(SystemExit):
        background.agents(CLIContext(), tab="nowhere")
    assert not hasattr(background, "jobs")


@pytest.mark.asyncio
async def test_background_cli_run_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext

    store = BackgroundStore(tmp_path / "background")
    session = _record(tmp_path, "cli-edge")
    store.create(session)
    supervisor = SimpleNamespace(submit=lambda **kwargs: session)
    monkeypatch.setattr(background, "_store_and_supervisor", lambda ctx: (store, supervisor))
    await background.run(CLIContext(), background=False)
    await background.run(CLIContext(), background=True, intent="do it")
    assert "Use --background" in capsys.readouterr().out


def test_background_cli_list_status_and_mutations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext

    store = BackgroundStore(tmp_path / "background")
    session = _record(tmp_path, "cli-edge")
    store.create(session)
    supervisor = SimpleNamespace(
        cancel=lambda sid: session,
        resume=lambda sid, **kwargs: session,
        retry=lambda sid, **kwargs: session,
        archive=lambda sid: session,
        delete=lambda sid: session,
        restore_deleted=lambda sid: session,
        approve=lambda sid, allowed: session,
    )
    monkeypatch.setattr(background, "_store_and_supervisor", lambda ctx: (store, supervisor))
    ctx = CLIContext()
    background.agents_list(ctx, False, False, False)
    background.agents_list(ctx, True, True, True)
    background.agents_status(ctx, "missing", False)
    background.agents_status(ctx, "missing", True)
    for action in ("cancel", "resume", "retry", "archive", "delete", "restore"):
        background._mutate(ctx, "cli-edge", action)
    background.agents_approve(ctx, "cli-edge")
    background.agents_reject(ctx, "cli-edge")
    output = capsys.readouterr().out
    assert "cli-edge" in output
    assert "not_found" in output


@pytest.mark.asyncio
async def test_background_cli_manager_attach_and_handler_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.cli.commands import background
    from agenthicc.cli.context import CLIContext
    from agenthicc.tui.workspace.agents_hub import HubResult

    store = BackgroundStore(tmp_path / "background")
    session = _record(tmp_path, "attach-edge")
    store.create(session)
    handoffs: list[str] = []
    supervisor = SimpleNamespace(
        attach_foreground=lambda sid: handoffs.append(str(sid)) or session,
        cancel=lambda sid: session,
        resume=lambda sid: session,
        retry=lambda sid: session,
        archive=lambda sid: session,
        delete=lambda sid: session,
        restore_deleted=lambda sid: session,
        approve=lambda sid, allowed: session,
    )
    monkeypatch.setattr(
        background, "_store_and_supervisor", lambda ctx, settings=None: (store, supervisor)
    )
    monkeypatch.setattr(background, "_background_settings", lambda ctx: BackgroundSettings())
    monkeypatch.setattr(
        "agenthicc.tui.workspace.agents_hub.run_agents_hub",
        lambda *args, **kwargs: asyncio.sleep(0, result=HubResult("attach", "attach-edge")),
    )
    attached: list[dict[str, object]] = []

    async def resume(**kwargs: object) -> None:
        attached.append(kwargs)

    monkeypatch.setattr("agenthicc.runners.tui_session._run_tui_session", resume)
    from agenthicc.cli.context import CLIFlags

    ctx = CLIContext(
        config_path=str(tmp_path / "agenthicc.toml"),
        record_cassette=str(tmp_path / "cassette"),
        flags=CLIFlags(dangerously_skip_permissions=True),
        set_overrides=("execution.model=test",),
        set_secret_overrides=("execution.api_key=TEST_KEY",),
        effort="high",
    )
    await background._open_hub(ctx)
    assert attached == [
        {
            "resume_id": "attach-edge",
            "cwd": str(session.cwd),
            "cli_overrides": ["execution.model=test"],
            "cli_secret_overrides": ["execution.api_key=TEST_KEY"],
            "record_cassette": str(tmp_path / "cassette"),
            "cli_flags": CLIFlags(dangerously_skip_permissions=True),
            "config_path": str(tmp_path / "agenthicc.toml"),
            "config": None,
            "mode_name": None,
            "effort": "high",
        }
    ]
    assert handoffs == ["attach-edge"]

    def fail(*args: object, **kwargs: object) -> object:
        raise RuntimeError("handler failure")

    failing = SimpleNamespace(
        cancel=fail,
        resume=fail,
        retry=fail,
        archive=fail,
        delete=fail,
        restore_deleted=fail,
        approve=fail,
    )
    monkeypatch.setattr(background, "_store_and_supervisor", lambda ctx: (store, failing))
    ctx = CLIContext()
    for handler in (
        background.agents_cancel,
        background.agents_resume,
        background.agents_retry,
        background.agents_archive,
        background.agents_delete,
        background.agents_restore,
        background.agents_approve,
        background.agents_reject,
    ):
        with pytest.raises(SystemExit):
            handler(ctx, "attach-edge")
    assert "Unable to" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_foreground_tui_wrapper_uses_recorded_cwd_and_restores_process_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os

    from agenthicc.runners import tui_session

    original_cwd = os.getcwd()
    observed: list[str] = []

    async def impl(**kwargs: object) -> None:
        observed.append(os.getcwd())

    monkeypatch.setattr(tui_session, "_run_tui_session_impl", impl)
    await tui_session._run_tui_session(resume_id="same-session", cwd=str(tmp_path))

    assert observed == [str(tmp_path)]
    assert os.getcwd() == original_cwd


def test_foreground_handoff_extracts_latest_user_request_and_handles_missing_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    user_event = SimpleNamespace(kind="user_message", payload={"text": "latest request"})
    ctx = session_context(
        initial_workflow="demo",
        session_id="foreground",
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[user_event])],
                notify_transient=lambda text: None,
            ),
            active_mode=lambda: SimpleNamespace(default_workflow="demo"),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        cfg=SimpleNamespace(background=None),
        console=SimpleNamespace(print=lambda text: None),
    )
    session = _tui_session(
        _ctx=ctx,
        _input_session=SimpleNamespace(),
        _agent_task=None,
    )
    assert _last_user_text(session) == "latest request"
    monkeypatch.setattr(
        "agenthicc.background.integration.BackgroundSupervisor.handoff",
        lambda self, **kwargs: BackgroundSession.create(
            "foreground",
            title="x",
            cwd=str(tmp_path),
            workflow_name="demo",
            intent="latest request",
        ).evolve(status=SessionStatus.QUEUED),
    )
    assert _handoff(session) is True
    assert session._input_session._exit_requested is True
    empty = _tui_session(
        _ctx=SimpleNamespace(
            app_state=SimpleNamespace(conversation=SimpleNamespace(turns=list)),
            console=SimpleNamespace(print=lambda text: print(text)),
        )
    )
    _handoff(empty)
    assert "Cannot background" in capsys.readouterr().out


@pytest.mark.parametrize("active_task", [False, True])
@pytest.mark.asyncio
async def test_foreground_detach_reactivates_completed_goal_session(
    active_task: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings

    store_root = tmp_path / "background"
    store = BackgroundStore(store_root)
    completed = _record(tmp_path, "completed-goal-session").evolve(
        status=SessionStatus.COMPLETED,
        attempt=2,
        run_id="existing-goal-run",
        completed_at=time.time(),
    )
    store.create(completed)
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **kwargs: BackgroundSettings(store_path=str(store_root)),
    )
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *args, **kwargs: SimpleNamespace(pid=9876),
    )

    user_event = SimpleNamespace(kind="user_message", payload={"text": "historical goal"})
    released: list[bool] = []
    ctx = session_context(
        initial_workflow="goal_flow",
        session_id=completed.session_id,
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[user_event])],
                notify_transient=lambda _text: None,
            ),
            active_mode=lambda: SimpleNamespace(default_workflow="goal_flow"),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        cfg=SimpleNamespace(background=None),
        console=SimpleNamespace(print=lambda _text: None),
        owner_lease=SimpleNamespace(release=lambda: released.append(True)),
    )
    input_session = SimpleNamespace()
    task = asyncio.create_task(asyncio.Event().wait()) if active_task else None
    foreground = _tui_session(
        _ctx=ctx,
        _input_session=input_session,
        _agent_task=task,
    )

    assert _handoff(foreground) is True
    reactivated = store.get(completed.session_id)
    assert reactivated.status is SessionStatus.STARTING
    assert reactivated.session_id == completed.session_id
    assert reactivated.run_id == "existing-goal-run"
    assert reactivated.resume_marker == "resume:3"
    assert reactivated.attempt_history[-1].status is SessionStatus.COMPLETED
    assert released == [True]
    assert input_session._exit_requested is True
    request = json.loads(
        (store_root / "requests" / f"{completed.session_id}.json").read_text(encoding="utf-8")
    )
    assert request["session_id"] == completed.session_id
    assert request["workflow_name"] == "goal_flow"
    assert request["run_id"] == "existing-goal-run"
    assert request["resume_existing_only"] is not active_task
    if task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_foreground_handoff_reports_disabled_and_launch_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rich.console import Console

    event = SimpleNamespace(kind="user_message", payload={"text": "background me"})
    console = Console(record=True)
    ctx = session_context(
        session_id="foreground-edge",
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[event])],
                notify_transient=lambda text: None,
            ),
            active_mode=lambda: SimpleNamespace(default_workflow=""),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        cfg=SimpleNamespace(background=BackgroundSettings(enabled=False)),
        console=console,
    )
    session = _tui_session(_ctx=ctx, _input_session=SimpleNamespace())
    assert _handoff(session) is True
    assert "disabled" in console.export_text()

    ctx.cfg = SimpleNamespace(background=None)
    task = asyncio.create_task(asyncio.Event().wait())
    session._agent_task = task
    monkeypatch.setattr(
        "agenthicc.background.integration.BackgroundSupervisor.handoff",
        lambda self, **kwargs: (_ for _ in ()).throw(RuntimeError("launch failed")),
    )
    assert _handoff(session) is True
    assert not task.done()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert "launch failed" in console.export_text()


def test_detach_after_continue_preserves_owner_and_selected_configuration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from rich.console import Console

    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store_root = tmp_path / "background"
    store = BackgroundStore(store_root)
    stale = _record(tmp_path, "continue-then-detach").evolve(
        status=SessionStatus.RUNNING,
        attempt=3,
        worker_pid=2_147_483_647,
        lease_token="killed-worker-token",
    )
    store.create(stale)
    config_path = tmp_path / "custom-agenthicc.toml"
    config_path.write_text("[execution]\nmodel='selected-after-continue'\n", encoding="utf-8")
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **_kwargs: BackgroundSettings(store_path=str(store_root)),
    )
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *_args, **_kwargs: SimpleNamespace(pid=987_654_321),
    )

    owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(stale.session_id)
    event = SimpleNamespace(kind="user_message", payload={"text": "continue the same task"})
    mode = SimpleNamespace(name="Yolo", default_workflow="goal_flow")
    ctx = session_context(
        initial_workflow=mode.default_workflow,
        session_id=stale.session_id,
        config_path=str(config_path),
        cfg=SimpleNamespace(
            background=None,
            execution=SimpleNamespace(profile="modal-kimi"),
        ),
        cfg_overrides=("execution.model=selected-after-continue",),
        cfg_secret_overrides=("execution.api_key=TEST_SECRET",),
        owner_lease=owner,
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[event])],
                notify_transient=lambda _text: None,
            ),
            active_mode=lambda: mode,
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        console=Console(record=True),
    )
    input_session = SimpleNamespace()
    foreground = _tui_session(
        _ctx=ctx,
        _input_session=input_session,
        _agent_task=None,
    )

    assert _handoff(foreground) is True
    current = store.get(stale.session_id)
    request = json.loads(
        (store_root / "requests" / f"{stale.session_id}.json").read_text(encoding="utf-8")
    )
    assert current.status is SessionStatus.STARTING
    assert current.session_id == stale.session_id
    assert current.attempt == 3
    assert current.attempt_history[-1].status is SessionStatus.ORPHANED
    assert current.worker_pid == 987_654_321
    assert request["config_path"] == str(config_path)
    assert request["set_overrides"] == ["execution.model=selected-after-continue"]
    assert request["set_secret_overrides"] == ["execution.api_key=TEST_SECRET"]
    assert request["mode_name"] == "Yolo"
    assert request["requested_profile_name"] == "modal-kimi"
    assert request["workflow_name"] == "goal_flow"
    assert request["resume_existing_only"] is True
    assert owner.released
    assert input_session._exit_requested is True


def test_prd267_a_background_handoff_carries_the_flag_but_not_a_session_effort(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``--effort`` outlives the handoff; a value ``/effort`` set in this session does not."""
    from rich.console import Console

    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.effort import EffortState
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store_root = tmp_path / "background"
    store = BackgroundStore(store_root)
    stale = _record(tmp_path, "effort-handoff").evolve(
        status=SessionStatus.RUNNING,
        attempt=2,
        worker_pid=2_147_483_647,
        lease_token="killed-worker-token",
    )
    store.create(stale)
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **_kwargs: BackgroundSettings(store_path=str(store_root)),
    )
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *_args, **_kwargs: SimpleNamespace(pid=987_654_323),
    )
    owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(stale.session_id)
    event = SimpleNamespace(kind="user_message", payload={"text": "carry on"})
    mode = SimpleNamespace(name="Yolo", default_workflow="goal_flow")
    ctx = session_context(
        initial_workflow=mode.default_workflow,
        session_id=stale.session_id,
        cfg=SimpleNamespace(background=None, execution=SimpleNamespace(profile="")),
        effort=EffortState(flag="high", session="low", config="medium"),
        owner_lease=owner,
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[event])],
                notify_transient=lambda _text: None,
            ),
            active_mode=lambda: mode,
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        console=Console(record=True),
    )

    assert _handoff(_tui_session(_ctx=ctx, _input_session=SimpleNamespace(), _agent_task=None))

    request = json.loads(
        (store_root / "requests" / f"{stale.session_id}.json").read_text(encoding="utf-8")
    )
    assert request["effort"] == "high"  # the flag, not the session's "low"


def test_detach_reclaims_released_foreground_lease_for_proven_dead_worker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A resumed TUI can re-claim its lease if its in-memory handle went stale."""
    from rich.console import Console

    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store_root = tmp_path / "background"
    store = BackgroundStore(store_root)
    stale = _record(tmp_path, "released-continue-owner").evolve(
        status=SessionStatus.RUNNING,
        attempt=2,
        worker_pid=2_147_483_647,
        lease_token="stopped-worker-token",
    )
    store.create(stale)
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **_kwargs: BackgroundSettings(store_path=str(store_root)),
    )
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *_args, **_kwargs: SimpleNamespace(pid=987_654_322),
    )

    stale_owner = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(stale.session_id)
    stale_owner.release()
    user_event = SimpleNamespace(kind="user_message", payload={"text": "continue this work"})
    ctx = session_context(
        initial_workflow="goal_flow",
        session_id=stale.session_id,
        cfg=SimpleNamespace(background=None, execution=SimpleNamespace(profile="")),
        owner_lease=stale_owner,
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[user_event])],
                notify_transient=lambda _text: None,
            ),
            active_mode=lambda: SimpleNamespace(name="Yolo", default_workflow="goal_flow"),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        console=Console(record=True),
    )
    input_session = SimpleNamespace()
    foreground = _tui_session(
        _ctx=ctx,
        _input_session=input_session,
        _agent_task=None,
    )

    assert _handoff(foreground) is True

    current = store.get(stale.session_id)
    assert current.status is SessionStatus.STARTING
    assert current.attempt == 2
    assert current.attempt_history[-1].status is SessionStatus.ORPHANED
    assert ctx.owner_lease is not stale_owner
    assert ctx.owner_lease.released is True  # released only after worker handoff
    assert input_session._exit_requested is True


def test_failed_worker_launch_restores_foreground_owner_for_safe_retry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from rich.console import Console

    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings
    from agenthicc.runners.session_lease import SessionOpenCoordinator

    store_root = tmp_path / "background"
    store = BackgroundStore(store_root)
    completed = _record(tmp_path, "launch-failure-owner").evolve(
        status=SessionStatus.COMPLETED,
        attempt=1,
        completed_at=time.time(),
    )
    store.create(completed)
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **_kwargs: BackgroundSettings(store_path=str(store_root)),
    )
    monkeypatch.setattr(
        "agenthicc.background.supervisor.subprocess.Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("controlled launch failure")),
    )
    original_lease = SessionOpenCoordinator(tmp_path / "session-owners").acquire_new(
        completed.session_id
    )
    event = SimpleNamespace(kind="user_message", payload={"text": "resume after failure"})
    ctx = session_context(
        session_id=completed.session_id,
        cfg=SimpleNamespace(background=None, execution=SimpleNamespace(profile="")),
        owner_lease=original_lease,
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[event])],
                notify_transient=lambda _message: None,
            ),
            active_mode=lambda: SimpleNamespace(name="Safe", default_workflow=""),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        console=Console(record=True),
    )
    session = _tui_session(
        _ctx=ctx,
        _input_session=SimpleNamespace(),
        _agent_task=None,
    )

    assert _handoff(session) is True
    assert store.get(completed.session_id).status is SessionStatus.FAILED
    assert original_lease.released
    assert ctx.owner_lease is not original_lease
    assert ctx.owner_lease.released is False
    assert ctx.owner_lease.path.is_file()
    assert session._background_handoff_state == "idle"
    assert getattr(session._input_session, "_exit_requested", False) is False
    assert "controlled launch failure" in ctx.console.export_text()


def test_repeated_detach_in_one_tui_does_not_prepare_twice(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from agenthicc.background.integration import _handoff
    from agenthicc.background.settings import BackgroundSettings

    store_root = tmp_path / "background"
    event = SimpleNamespace(kind="user_message", payload={"text": "one request"})
    calls: list[str] = []
    record = _record(tmp_path, "idempotent-detach").evolve(status=SessionStatus.QUEUED)
    monkeypatch.setattr(
        "agenthicc.background.integration.load_background_settings",
        lambda **_kwargs: BackgroundSettings(store_path=str(store_root)),
    )

    def prepare(_self: object, *, session_id: str, **_kwargs: object) -> BackgroundSession:
        calls.append(session_id)
        return record

    monkeypatch.setattr("agenthicc.background.integration.BackgroundSupervisor.handoff", prepare)
    ctx = session_context(
        session_id=record.session_id,
        cfg=SimpleNamespace(background=None, execution=SimpleNamespace(profile="")),
        app_state=SimpleNamespace(
            conversation=SimpleNamespace(
                turns=lambda: [SimpleNamespace(events=[event])],
                notify_transient=lambda _message: None,
            ),
            active_mode=lambda: SimpleNamespace(default_workflow=""),
            cli_flags=SimpleNamespace(dangerously_skip_permissions=False),
        ),
        console=SimpleNamespace(print=lambda _message: None),
    )
    session = _tui_session(
        _ctx=ctx,
        _input_session=SimpleNamespace(),
        _agent_task=None,
    )

    assert _handoff(session) is True
    assert _handoff(session) is True
    assert calls == [record.session_id]
    assert session._background_handoff_state == "started"
    # Said once, with the session and its status, however often the command repeats.
    assert [sid for sid, _status in session.announced] == [record.session_id]


@pytest.mark.asyncio
async def test_tui_session_routes_background_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    from agenthicc.background import integration
    from agenthicc.runners.tui_session import TUISession
    from agenthicc.tui.runtime.commands import SendMessageCommand
    from tests.unit.test_tui_session_coverage import _make_session

    observed: list[TUISession] = []

    def handoff(session: TUISession) -> bool:
        observed.append(session)
        return True

    monkeypatch.setattr(integration, "_handoff", handoff)
    session, _, _, _ = _make_session()
    assert session.dispatch_slash("/bg")
    await session.handle_send(SendMessageCommand(text="/background"))
    assert observed == [session, session]


@pytest.mark.asyncio
async def test_tui_session_remembers_plain_request_for_background() -> None:
    from agenthicc.runners.tui_session import TUISession
    from agenthicc.tui.conversation_store import ConversationStore

    async def agent_task_body(_text: str) -> None:
        return

    conversation = ConversationStore()
    fake = SimpleNamespace(
        dispatch_slash=lambda text: False,
        route=lambda text: False,
        _blocked_by_credentials=lambda text: False,
        _agent_task=None,
        _runtime_loading=lambda: False,
        _ctx=SimpleNamespace(app_state=SimpleNamespace(conversation=conversation)),
        agent_task_body=agent_task_body,
    )
    await TUISession.handle_send(fake, SimpleNamespace(text="hi"))
    await fake._agent_task

    assert fake._background_intent == "hi"
    assert _last_user_text(fake) == "hi"
