"""COMM-06 and SUBAGENT-35: a detached worker stays alive, idle, for the work its agent started.

A real ``run_worker``, the production session builder, real subprocess terminals, real
subagent pools and a scripted provider that records every request it is sent.  The
agent starts a command with ``background: true`` (COMM-06) or a pool with
``spawn_subagents`` (SUBAGENT-35) and ends its turn.  The worker must not finalize and
must not stop the work; when it ends the agent is woken with exactly one notice,
answers it, and only then does the worker finish.

Every wait polls a condition with a generous deadline, and the terminals wait on a
gate file the test creates, so nothing depends on how fast the host is.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._transport import Completion

from agenthicc.background import BackgroundSession, BackgroundStore
from agenthicc.background.model import SessionStatus
from agenthicc.background.terminals import TerminalRecord, TerminalState
from agenthicc.background.worker import WorkerRequest, run_worker
from agenthicc.runners import tui_session
from agenthicc.runners.session_context import SessionContext
from agenthicc.subagents.communication import PoolHandle, registry_for_session
from agenthicc.subagents.spawn_mode import BACKGROUND_PROMPT
from tests.e2e.self_extension.harness import ModelRequest, reply, tool_call
from tests.integration.test_background_session_tools import _production_builder
from tests.subagent_sessions import WORKER_RESULT, ScenarioTransport, spawn_call

pytestmark = pytest.mark.integration

PY = sys.executable
SESSION = "hold-session"
NOTICE = "Background terminal "
DEADLINE_S = 90


def _gated(gate: Path, output: str) -> str:
    """A command that prints *output* once the test creates *gate*."""
    return (
        "import pathlib, time\n"
        f"gate = pathlib.Path({str(gate)!r})\n"
        "while not gate.exists():\n"
        "    time.sleep(0.05)\n"
        f"print({output!r})\n"
    )


def _background(code: str, *, use_id: str = "bg", label: str = "build") -> Completion:
    return tool_call(
        "run_command",
        {"argv": [PY, "-c", code], "background": True, "label": label},
        use_id=use_id,
    )


def _tool_results(request: ModelRequest) -> dict[str, dict[str, object]]:
    found: dict[str, dict[str, object]] = {}
    for message in request.messages:
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_result":
                loaded = json.loads(block["content"])
                assert isinstance(loaded, dict)
                found[str(block["tool_use_id"])] = loaded
    return found


def _notices(request: ModelRequest) -> list[str]:
    return [
        message["content"]
        for message in request.messages
        if message["role"] == "user"
        and isinstance(message["content"], str)
        and message["content"].startswith(NOTICE)
    ]


async def _no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"unexpected subagent request for {request.model}")


async def _until(condition: Callable[[], bool], what: str) -> None:
    try:
        async with asyncio.timeout(DEADLINE_S):
            while not condition():
                await asyncio.sleep(0.02)
    except TimeoutError:
        raise AssertionError(f"timed out waiting for {what}") from None


class _Harness:
    """One worker run: the store, the captured session, the scripted provider."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        main: Callable[[ModelRequest, int], object],
        *,
        overrides: tuple[str, ...] = (),
        worker: Callable[[ModelRequest], Awaitable[Completion]] = _no_worker,
    ) -> None:
        self.transport = ScenarioTransport(main, worker)  # type: ignore[arg-type]
        self.workspace = _production_builder(
            monkeypatch, tmp_path, AgentRunnerBase(transport=self.transport)
        )
        self.store = BackgroundStore(tmp_path / "background")
        self.sessions: list[SessionContext] = []
        built = tui_session._build_session_context

        async def capture(*args: object, **kwargs: object) -> SessionContext:
            session = await built(*args, **kwargs)  # type: ignore[arg-type]
            self.sessions.append(session)
            return session

        monkeypatch.setattr(tui_session, "_build_session_context", capture)
        artifact = tmp_path / "artifacts" / SESSION
        artifact.mkdir(parents=True)
        self.store.create(
            BackgroundSession.create(
                SESSION,
                title="holds for its build",
                cwd=str(self.workspace),
                workflow_name="",
                intent="build it in the background",
                artifact_dir=str(artifact),
            )
        )
        self.request = WorkerRequest(
            session_id=SESSION,
            workflow_name="",
            intent="build it in the background",
            cwd=str(self.workspace),
            config_path=None,
            set_overrides=overrides,
            dangerously_skip_permissions=True,
            mode_name="Yolo",
        )

    def start(self) -> asyncio.Task[int]:
        return asyncio.create_task(run_worker(self.request, self.store))

    @property
    def record(self) -> BackgroundSession:
        return self.store.get(SESSION)

    def terminals(self) -> list[TerminalRecord]:
        assert self.sessions, "the worker has not built its session yet"
        manager = self.sessions[0].terminal_manager
        assert manager is not None
        return manager.list_records()

    def idle(self) -> bool:
        return "Idle, waiting for" in self.record.latest_activity

    def pools(self) -> list[PoolHandle]:
        assert self.sessions, "the worker has not built its session yet"
        session = self.sessions[0]
        registry = registry_for_session(session.session_id, session.app_state.conversation)
        return list(registry.handles())


async def test_the_worker_holds_for_the_terminal_and_wakes_the_agent_when_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = tmp_path / "gate"

    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return _background(_gated(gate, "built ok"))
        if number == 2:
            return reply("Started the build; it will tell me when it ends.")
        return reply("The build passed.")

    harness = _Harness(monkeypatch, tmp_path, main)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle for its terminal")

    # The agent's turn is over, and the worker has neither finalized nor stopped the command.
    assert not worker.done()
    held = harness.record
    assert held.status is SessionStatus.RUNNING
    assert held.latest_activity.startswith("Idle, waiting for terminal term-")
    assert "(build)" in held.latest_activity
    (terminal,) = harness.terminals()
    assert terminal.state is TerminalState.RUNNING and terminal.active
    assert held.latest_activity == f"Idle, waiting for terminal {terminal.terminal_id} (build)"
    assert len(harness.transport.main_requests) == 2
    # The receipt promised exactly what happens next.
    receipt = _tool_results(harness.transport.main_requests[1])["bg"]
    assert receipt["completion_notice"] is True
    assert "You will be notified automatically" in str(receipt["message"])
    assert "Do not call wait_terminal" in str(receipt["message"])

    gate.write_text("go", encoding="utf-8")
    exit_code = await asyncio.wait_for(worker, DEADLINE_S)

    assert exit_code == 0, harness.record.error
    # One wake turn, whose request carries exactly one notice with the outcome and tail.
    assert len(harness.transport.main_requests) == 3
    assert _notices(harness.transport.main_requests[1]) == []
    (notice,) = _notices(harness.transport.main_requests[2])
    assert notice.startswith(f"{NOTICE}{terminal.terminal_id} (build) exited successfully")
    assert "built ok" in notice and "untrusted process data" in notice
    # The agent never had to ask, and the command was left to finish on its own.
    called = {
        str(block["name"])
        for request in harness.transport.main_requests
        for message in request.messages
        if message["role"] == "assistant" and isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_use"
    }
    assert called == {"run_command"}
    (final_terminal,) = harness.terminals()
    assert final_terminal.state is TerminalState.EXITED and final_terminal.returncode == 0
    finished = harness.record
    assert finished.status is SessionStatus.COMPLETED
    assert finished.worker_exit_reason == "turn_complete"
    assert "Idle, waiting for" not in finished.latest_activity
    assert finished.latest_activity == "The build passed."


async def test_a_cancelled_session_stops_the_terminal_and_finalizes_promptly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = tmp_path / "never"  # the command never ends on its own

    async def main(request: ModelRequest, number: int) -> Completion:
        return _background(_gated(gate, "x")) if number == 1 else reply("Started it.")

    harness = _Harness(monkeypatch, tmp_path, main)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle for its terminal")
    (terminal,) = harness.terminals()
    assert terminal.active

    # The first step of ``BackgroundSupervisor.cancel``; the worker sees it at its next look.
    harness.store.transition(
        SESSION, SessionStatus.CANCELLING, cancellation_reason="user requested cancellation"
    )
    assert await asyncio.wait_for(worker, DEADLINE_S) == 130

    (stopped,) = harness.terminals()
    assert stopped.state is TerminalState.STOPPED and not stopped.active
    assert harness.record.status is SessionStatus.CANCELLED
    assert len(harness.transport.main_requests) == 2  # the agent was never woken


async def test_a_hold_that_runs_out_stops_the_terminal_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = tmp_path / "never"

    async def main(request: ModelRequest, number: int) -> Completion:
        return _background(_gated(gate, "x"), label="slow") if number == 1 else reply("Started it.")

    harness = _Harness(monkeypatch, tmp_path, main, overrides=("background.idle_hold_max_s=1",))
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    finished = harness.record
    (terminal,) = harness.terminals()
    assert terminal.state is TerminalState.STOPPED and not terminal.active
    # The session finished, explicitly, and the record and the activity say why.
    assert finished.status is SessionStatus.COMPLETED
    assert finished.worker_exit_reason == "idle_hold_expired"
    assert f"stopped {terminal.terminal_id}" in finished.exit_reason
    assert "background.idle_hold_max_s" in finished.exit_reason
    # The conversation carries the note, so a resumed agent reads what became of its command.
    session = harness.sessions[0]
    event = session.app_state.conversation._events_by_id[f"terminal:{terminal.terminal_id}:stopped"]
    assert "stopped terminal" in str(event.payload["text"])
    assert "background.idle_hold_max_s" in str(event.payload["text"])
    assert len(harness.transport.main_requests) == 2  # the agent was not woken for it


async def test_a_service_does_not_hold_the_worker_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return tool_call(
                "run_command",
                {
                    "argv": [PY, "-c", "import time; time.sleep(300)"],
                    "background": True,
                    "lifecycle": "service",
                    "label": "dev server",
                },
                use_id="svc",
            )
        return reply("The server is up.")

    harness = _Harness(monkeypatch, tmp_path, main)
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    assert len(harness.transport.main_requests) == 2  # no wake: nothing was waited for
    assert harness.record.status is SessionStatus.COMPLETED
    assert harness.record.worker_exit_reason == "turn_complete"
    # The receipt does not claim the server survives the agent's turn.
    receipt = _tool_results(harness.transport.main_requests[1])["svc"]
    assert receipt["completion_notice"] is True
    assert "stops it when you end your turn" in str(receipt["message"])
    (server,) = harness.terminals()
    assert server.lifecycle == "service" and not server.active  # stopped at finalization, as before


async def test_a_terminal_the_agent_waited_for_is_not_announced_and_does_not_hold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return _background("print('quick result')")
        if number == 2:
            terminal_id = str(_tool_results(request)["bg"]["terminal_id"])
            return tool_call("wait_terminal", {"terminal_id": terminal_id}, use_id="wait")
        return reply("Read the result myself.")

    harness = _Harness(monkeypatch, tmp_path, main)
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    assert len(harness.transport.main_requests) == 3  # no wake turn
    assert all(_notices(request) == [] for request in harness.transport.main_requests)
    assert "quick result" in str(_tool_results(harness.transport.main_requests[2])["wait"])


async def test_a_worker_with_the_hold_turned_off_finishes_and_tells_the_agent_to_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = tmp_path / "never"

    async def main(request: ModelRequest, number: int) -> Completion:
        return _background(_gated(gate, "x")) if number == 1 else reply("Started it.")

    harness = _Harness(
        monkeypatch, tmp_path, main, overrides=("background.idle_hold_enabled=false",)
    )
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    receipt = _tool_results(harness.transport.main_requests[1])["bg"]
    assert receipt["completion_notice"] is False
    assert "No completion notice is delivered in this context" in str(receipt["message"])
    assert len(harness.transport.main_requests) == 2
    (terminal,) = harness.terminals()
    assert terminal.state is TerminalState.STOPPED  # finalization stopped it, as it always did


async def test_a_message_sent_to_the_held_session_is_answered_before_its_terminal_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agenthicc.background.input_inbox import BackgroundInputInbox

    gate = tmp_path / "gate"

    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return _background(_gated(gate, "built ok"))
        if number == 2:
            return reply("Started the build.")
        if number == 3:
            return reply("Still building.")
        return reply("The build passed.")

    harness = _Harness(monkeypatch, tmp_path, main)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle for its terminal")

    current = harness.record
    BackgroundInputInbox(harness.store).enqueue(
        SESSION,
        "how is the build going?",
        owner_attempt=current.attempt,
        lease_token=current.lease_token,
    )
    await _until(lambda: len(harness.transport.main_requests) >= 3, "the answer to the message")
    assert not worker.done() and harness.terminals()[0].active
    assert "how is the build going?" in json.dumps(harness.transport.main_requests[2].messages)

    gate.write_text("go", encoding="utf-8")
    assert await asyncio.wait_for(worker, DEADLINE_S) == 0, harness.record.error
    assert len(_notices(harness.transport.main_requests[-1])) == 1


async def test_a_record_written_before_the_hold_loads_and_lists_next_to_a_held_one(
    tmp_path: Path,
) -> None:
    """No field was added to the session record: an old store and a held session coexist."""
    from agenthicc.cli.commands.background import _public_session

    store = BackgroundStore(tmp_path / "background")
    for session_id, activity in (
        ("old-session", "Turn complete"),
        ("held-session", "Idle, waiting for terminal term-ab12cd34 (build)"),
    ):
        store.create(
            BackgroundSession.create(
                session_id, title=session_id, cwd=str(tmp_path), workflow_name="", intent="x"
            ).evolve(status=SessionStatus.RUNNING, lease_token="lease", attempt=1)
        )
        store.heartbeat(session_id, lease_token="lease", attempt=1, activity=activity)
    reopened = BackgroundStore(tmp_path / "background")

    listed = {session.session_id: _public_session(session) for session in reopened.list()}

    assert listed["old-session"]["latest_activity"] == "Turn complete"
    assert listed["held-session"]["status"] == "running"
    assert listed["held-session"]["latest_activity"].startswith("Idle, waiting for terminal")  # type: ignore[union-attr]


# ── SUBAGENT-35: the same hold, for a subagent pool the agent started ─────────

POOL_NOTICE = "Background subagent "


def _pool_notices(request: ModelRequest) -> list[str]:
    return [
        message["content"]
        for message in request.messages
        if message["role"] == "user"
        and isinstance(message["content"], str)
        and message["content"].startswith(POOL_NOTICE)
    ]


def _called(harness: _Harness) -> list[str]:
    return [
        str(block["name"])
        for request in harness.transport.main_requests[-1:]
        for message in request.messages
        if message["role"] == "assistant" and isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_use"
    ]


class _Pool:
    """A scripted main agent that spawns one worker, ends its turn, and collects on the wake."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.reached = asyncio.Event()

    async def worker(self, _request: ModelRequest) -> Completion:
        self.reached.set()
        await self.release.wait()
        return reply(WORKER_RESULT)

    async def main(self, request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return spawn_call()
        if number == 2:
            return reply("Started the investigation; it will tell me when it ends.")
        if number == 3:
            (notice,) = _pool_notices(request)
            pool_id = notice.split("pool ", 1)[1].split(" ", 1)[0]
            return tool_call("collect_subagent_results", {"pool_id": pool_id}, use_id="collect")
        return reply("Collected the evidence.")


async def test_the_worker_holds_for_its_pool_and_wakes_the_agent_when_it_finishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = _Pool()
    harness = _Harness(monkeypatch, tmp_path, script.main, worker=script.worker)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle for its pool")

    # The agent's turn is over, and the worker has neither finalized nor stopped the pool.
    assert not worker.done()
    held = harness.record
    assert held.status is SessionStatus.RUNNING
    (handle,) = harness.pools()
    assert handle.backgrounded and not handle.task.done()
    assert (
        held.latest_activity == f"Idle, waiting for subagent pool {handle.pool_id[:8]} (1 worker)"
    )
    assert len(harness.transport.main_requests) == 2
    # The receipt, the prompt and the tool description promised what happens next.
    request = harness.transport.main_requests[1]
    assert request.system is not None and BACKGROUND_PROMPT in request.system
    receipt = _tool_results(request)["spawn"]
    assert receipt["status"] == "running" and receipt["pool_id"] == handle.pool_id
    assert "You will be resumed automatically when the pool finishes" in str(receipt["results"])

    script.release.set()
    exit_code = await asyncio.wait_for(worker, DEADLINE_S)

    assert exit_code == 0, harness.record.error
    # One wake turn, whose request carries exactly one notice and not the worker's text.
    assert len(harness.transport.main_requests) == 4
    assert _pool_notices(harness.transport.main_requests[1]) == []
    (notice,) = _pool_notices(harness.transport.main_requests[2])
    assert handle.pool_id in notice and "the pool is complete" in notice
    assert WORKER_RESULT not in notice
    assert len(_pool_notices(harness.transport.main_requests[3])) == 1  # not delivered twice
    collected = _tool_results(harness.transport.main_requests[3])["collect"]
    assert WORKER_RESULT in json.dumps(collected)
    finished = harness.record
    assert finished.status is SessionStatus.COMPLETED
    assert finished.worker_exit_reason == "turn_complete"
    assert finished.latest_activity == "Collected the evidence."
    assert handle.task.done() and not handle.task.cancelled()


async def test_a_cancelled_session_stops_its_pool_and_finalizes_without_waking_the_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = _Pool()  # the worker is never released
    harness = _Harness(monkeypatch, tmp_path, script.main, worker=script.worker)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle for its pool")
    (handle,) = harness.pools()
    assert not handle.task.done()

    harness.store.transition(
        SESSION, SessionStatus.CANCELLING, cancellation_reason="user requested cancellation"
    )
    assert await asyncio.wait_for(worker, DEADLINE_S) == 130

    assert harness.record.status is SessionStatus.CANCELLED
    assert handle.task.done()  # nothing is left running in a process that is gone
    assert not script.release.is_set()
    assert len(harness.transport.main_requests) == 2  # the agent was never woken


async def test_a_hold_that_runs_out_cancels_the_pool_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    script = _Pool()  # the worker never ends on its own
    harness = _Harness(
        monkeypatch,
        tmp_path,
        script.main,
        worker=script.worker,
        overrides=("background.idle_hold_max_s=1",),
    )
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    finished = harness.record
    (handle,) = harness.pools()
    assert handle.task.done()
    assert finished.status is SessionStatus.COMPLETED
    assert finished.worker_exit_reason == "idle_hold_expired"
    assert f"stopped subagent pool {handle.pool_id[:8]}" in finished.exit_reason
    assert "background.idle_hold_max_s" in finished.exit_reason
    # The conversation says what became of the pool, so a resumed agent reads it.
    session = harness.sessions[0]
    event = session.app_state.conversation._events_by_id[
        f"subagent-pool-hold-expired:{handle.pool_id}"
    ]
    text = str(event.payload["text"])
    assert handle.pool_id in text and "background.idle_hold_max_s" in text
    assert "collect_subagent_results" in text
    assert len(harness.transport.main_requests) == 2  # the agent was not woken for it


async def test_a_pool_and_a_terminal_hold_the_session_together(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gate = tmp_path / "gate"
    script = _Pool()

    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return _background(_gated(gate, "built ok"))
        if number == 2:
            return spawn_call()
        if number == 3:
            return reply("Started the build and the investigation.")
        if number == 4:
            assert len(_pool_notices(request)) == 1 and _notices(request) == []
            return reply("The investigation is done; the build is still running.")
        assert len(_notices(request)) == 1
        return reply("Both are done.")

    harness = _Harness(monkeypatch, tmp_path, main, worker=script.worker)
    worker = harness.start()
    await _until(harness.idle, "the worker to go idle")
    (handle,) = harness.pools()
    (terminal,) = harness.terminals()
    assert harness.record.latest_activity == (
        f"Idle, waiting for terminal {terminal.terminal_id} (build) "
        f"and subagent pool {handle.pool_id[:8]} (1 worker)"
    )

    script.release.set()  # the pool ends first: one wake, and the terminal still holds the worker
    await _until(lambda: len(harness.transport.main_requests) >= 4, "the wake for the pool")
    await _until(
        lambda: (
            harness.record.latest_activity
            == f"Idle, waiting for terminal {terminal.terminal_id} (build)"
        ),
        "the worker to wait for the terminal alone",
    )
    assert not worker.done() and harness.terminals()[0].active

    gate.write_text("go", encoding="utf-8")
    assert await asyncio.wait_for(worker, DEADLINE_S) == 0, harness.record.error
    assert len(harness.transport.main_requests) == 5
    assert harness.terminals()[0].state is TerminalState.EXITED
    assert harness.record.status is SessionStatus.COMPLETED


@pytest.mark.parametrize(
    "overrides",
    [("background.idle_hold_enabled=false",), ("subagents.spawn_mode=foreground",)],
    ids=["hold-off", "foreground-setting"],
)
async def test_a_worker_that_does_not_hold_runs_its_pool_in_the_turn_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, overrides: tuple[str, ...]
) -> None:
    script = _Pool()
    script.release.set()

    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            assert request.system is not None and BACKGROUND_PROMPT not in request.system
            return spawn_call()
        return reply("The worker's result is in hand.")

    harness = _Harness(monkeypatch, tmp_path, main, worker=script.worker, overrides=overrides)
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 0, harness.record.error
    assert len(harness.transport.main_requests) == 2  # no hold, no wake: the call blocked
    assert WORKER_RESULT in json.dumps(_tool_results(harness.transport.main_requests[1])["spawn"])
    assert harness.record.worker_exit_reason == "turn_complete"
    assert all(not handle.backgrounded for handle in harness.pools())


async def test_a_worker_that_failed_its_turn_cancels_a_pool_it_left_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A pool never outlives the process that owns it: finalization cancels what is left."""
    script = _Pool()

    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return spawn_call()
        raise RuntimeError("the provider failed")

    harness = _Harness(monkeypatch, tmp_path, main, worker=script.worker)
    exit_code = await asyncio.wait_for(harness.start(), DEADLINE_S)

    assert exit_code == 1
    assert harness.record.status is SessionStatus.FAILED
    (handle,) = harness.pools()
    assert handle.task.done()
