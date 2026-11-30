"""COMM-06 and SUBAGENT-35: a background session stays alive, idle, for its terminals and pools.

Real subprocesses, a real terminal manager, real pool handles and a real journal.  The
loop in ``background/idle_hold.py`` is driven with the callbacks the worker supplies,
so each bound (idle limit, wake limit, wall timeout, a stopped session) and each
rule (a service never holds, a terminal the agent read is not announced, a pool that
is still a foreground call does not hold) is asserted on the loop itself.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

from agenthicc.background import idle_hold
from agenthicc.background.settings import (
    DEFAULT_IDLE_HOLD_MAX_S,
    DEFAULT_IDLE_HOLD_MAX_WAKES,
    BackgroundSettings,
    load_background_settings,
)
from agenthicc.background.idle_hold import (
    HoldEnd,
    HoldLimits,
    HoldResult,
    IdleWork,
    deliver_hold_expiry,
    held_pools,
    held_terminals,
    held_work,
    hold_activity,
    hold_open,
    stop_held,
    worker_notice_source,
)
from agenthicc.background.terminals import (
    TerminalManager,
    TerminalRecord,
    TerminalState,
    completion_guidance,
)
from agenthicc.runners.agent_turn_context import (
    bind_idle_hold,
    bind_turn_notices,
    turn_holds_open,
)
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.subagents.communication import (
    AgentMessageBroker,
    PoolContinuationRegistry,
    PoolHandle,
    registry_for_session,
)
from agenthicc.subagents.delivery import (
    JournalNoticeSource,
    PendingNotice,
    deliver_notices,
    wake_turn_key,
)
from tests.unit.test_tui_session_coverage import _make_session

pytestmark = pytest.mark.unit

SLEEP_FOR_A_LONG_TIME = "import time; time.sleep(120)"
LIMITS = HoldLimits(max_idle_s=60.0, max_wakes=5)


def _manager(tmp_path: Path, session_id: str = "comm-06") -> TerminalManager:
    return TerminalManager(
        session_id=session_id, cwd=tmp_path, store_root=tmp_path / "registry", cancel_grace_s=0.5
    )


def _conversation(tmp_path: Path) -> SessionConversation:
    return SessionConversation.open(
        "comm-06", max_tokens=20_000, journal_path=tmp_path / "journal.jsonl"
    )


def _source(conversation: SessionConversation, manager: TerminalManager) -> JournalNoticeSource:
    return JournalNoticeSource(conversation.journal, PoolContinuationRegistry(), terminals=manager)


async def _start(
    manager: TerminalManager, code: str, *, label: str = "job", lifecycle: str = "oneshot"
) -> str:
    receipt = await manager.start(
        argv=[sys.executable, "-c", code], label=label, lifecycle=lifecycle
    )
    assert receipt["ok"] is True, receipt
    return str(receipt["terminal_id"])


async def _finished(manager: TerminalManager, terminal_id: str) -> TerminalRecord:
    async with asyncio.timeout(30):
        while True:
            record = manager.get(terminal_id)
            if record is not None and not record.active:
                return record
            await asyncio.sleep(0.01)


class _Wakes:
    """The worker's wake callback: deliver what is pending, as a wake turn does."""

    def __init__(
        self,
        conversation: SessionConversation,
        source: JournalNoticeSource,
        *,
        first_only: bool = False,
    ) -> None:
        self.conversation = conversation
        self.source = source
        self.first_only = first_only
        self.keys: list[str] = []
        self.delivered: list[str] = []

    async def __call__(self, key: str) -> bool:
        self.keys.append(key)
        notices = self.source.claim()
        if self.first_only:
            notices = notices[:1]
        deliver_notices(notices, self.conversation.memory, None)  # type: ignore[arg-type]
        self.delivered += [notice.message_id for notice in notices]
        return bool(notices)


async def _no_inputs() -> bool:
    return False


def _hold(
    manager: TerminalManager,
    source: JournalNoticeSource,
    wake: _Wakes,
    *,
    limits: HoldLimits = LIMITS,
    owned: bool = True,
    announced: list[str] | None = None,
    serve_inputs: object = _no_inputs,
) -> asyncio.Task[HoldResult]:
    log = announced if announced is not None else []
    return asyncio.create_task(
        hold_open(
            manager,
            source.registry,
            source,
            limits=limits,
            owned=lambda: owned,
            announce=log.append,
            wake=wake,
            serve_inputs=serve_inputs,  # type: ignore[arg-type]
        )
    )


# ── which terminals hold a session ───────────────────────────────────────────


async def test_only_a_running_one_shot_terminal_of_the_session_holds_it(tmp_path: Path) -> None:
    mine, other = _manager(tmp_path), _manager(tmp_path, "someone-else")
    try:
        assert held_terminals(mine) == []
        running = await _start(mine, SLEEP_FOR_A_LONG_TIME, label="build")
        await _start(other, SLEEP_FOR_A_LONG_TIME, label="not mine")
        service = await _start(mine, SLEEP_FOR_A_LONG_TIME, label="dev server", lifecycle="service")
        done = await _start(mine, "pass", label="quick")
        await _finished(mine, done)

        assert [record.terminal_id for record in held_terminals(mine)] == [running]
        assert service not in {record.terminal_id for record in held_terminals(mine)}
        # A terminal of another session in the same registry does not hold this one.
        assert {record.session_id for record in held_terminals(other)} == {"someone-else"}
    finally:
        await mine.close()
        await other.close()


async def test_a_session_with_only_a_service_is_released_at_once(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _start(manager, SLEEP_FOR_A_LONG_TIME, label="dev server", lifecycle="service")
        wakes = _Wakes(conversation, _source(conversation, manager))

        result = await asyncio.wait_for(_hold(manager, wakes.source, wakes), timeout=30)

        assert result == HoldResult(HoldEnd.RELEASED)
        assert wakes.keys == []
    finally:
        conversation.close()
        await manager.close()


def test_the_activity_names_what_the_session_is_idle_for(tmp_path: Path) -> None:
    def record(terminal_id: str, label: str) -> TerminalRecord:
        return TerminalRecord(
            terminal_id=terminal_id,
            session_id="comm-06",
            project_root=str(tmp_path),
            cwd=str(tmp_path),
            kind="exec",
            command="x",
            label=label,
            state=TerminalState.RUNNING,
            created_at=1.0,
        )

    def work(*records: TerminalRecord) -> IdleWork:
        return IdleWork(terminals=records)

    assert hold_activity(work(record("term-1", "npm test"))) == (
        "Idle, waiting for terminal term-1 (npm test)"
    )
    many = hold_activity(work(*(record(f"term-{n}", "x") for n in range(6))))
    assert many == "Idle, waiting for 6 terminals: term-0, term-1, term-2, term-3 and 2 more"
    # The label is the agent's own text: credential-shaped fragments are redacted.
    assert "hunter2" not in hold_activity(work(record("term-1", "deploy --password hunter2")))


# ── the loop ─────────────────────────────────────────────────────────────────


async def test_the_hold_waits_for_the_terminal_and_wakes_once_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The loop is woken by the manager's change signal, not by its own timer: with
    # the timer set far beyond the test's deadline the hold still ends promptly.
    monkeypatch.setattr(idle_hold, "HOLD_POLL_S", 600.0)
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source)
        announced: list[str] = []
        terminal_id = await _start(
            manager, "import time; time.sleep(0.6); print('built ok')", label="build"
        )

        result = await asyncio.wait_for(_hold(manager, source, wakes, announced=announced), 30)

        assert result == HoldResult(HoldEnd.RELEASED, wakes=1)
        assert wakes.delivered == [f"terminal:{terminal_id}:exited"]
        assert wakes.keys == [wake_turn_key(wakes.delivered)]
        assert announced[0] == f"Idle, waiting for terminal {terminal_id} (build)"
        assert announced[-1] == ""  # the session is not idle while the agent is woken
        assert conversation.journal.has_message_id(f"terminal:{terminal_id}:exited")
    finally:
        conversation.close()
        await manager.close()


async def test_a_terminal_that_ended_before_the_hold_began_is_still_announced(
    tmp_path: Path,
) -> None:
    """It ended during the agent's last provider call: nothing runs, yet the agent has not heard."""
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        terminal_id = await _start(manager, "print('fast')", label="fast")
        await _finished(manager, terminal_id)
        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(manager, source, wakes), 30)

        assert result == HoldResult(HoldEnd.RELEASED, wakes=1)
        assert wakes.delivered == [f"terminal:{terminal_id}:exited"]
    finally:
        conversation.close()
        await manager.close()


async def test_a_terminal_the_agent_waited_for_is_not_announced_again(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        terminal_id = await _start(manager, "print('read by the agent')")
        assert (await manager.wait(terminal_id))["ok"] is True
        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(manager, source, wakes), 30)

        assert result == HoldResult(HoldEnd.RELEASED)
        assert wakes.keys == []
    finally:
        conversation.close()
        await manager.close()


async def test_a_service_that_exits_is_announced_while_the_session_is_held_for_another(
    tmp_path: Path,
) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _start(manager, "import time; time.sleep(1.5)", label="build")
        service = await _start(
            manager, "import sys; sys.exit(3)", label="server", lifecycle="service"
        )
        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(manager, source, wakes), 30)

        assert result.end is HoldEnd.RELEASED
        assert f"terminal:{service}:failed" in wakes.delivered
    finally:
        conversation.close()
        await manager.close()


async def test_the_hold_expires_at_the_idle_limit_and_says_why(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _start(manager, SLEEP_FOR_A_LONG_TIME, label="never ends")
        wakes = _Wakes(conversation, _source(conversation, manager))
        began = time.monotonic()

        result = await asyncio.wait_for(
            _hold(manager, wakes.source, wakes, limits=HoldLimits(max_idle_s=0.3, max_wakes=5)),
            30,
        )

        assert result.end is HoldEnd.EXPIRED and result.wakes == 0
        assert "waited 0.3 seconds" in result.reason
        assert "background.idle_hold_max_s" in result.reason
        assert time.monotonic() - began < 20
    finally:
        conversation.close()
        await manager.close()


async def test_the_workers_wall_timeout_bounds_the_hold(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _start(manager, SLEEP_FOR_A_LONG_TIME, label="never ends")
        wakes = _Wakes(conversation, _source(conversation, manager))
        limits = HoldLimits(max_idle_s=3600.0, max_wakes=5, wall_deadline=time.monotonic() + 0.3)

        result = await asyncio.wait_for(_hold(manager, wakes.source, wakes, limits=limits), 30)

        assert result.end is HoldEnd.EXPIRED
        assert "wall timeout" in result.reason
    finally:
        conversation.close()
        await manager.close()


async def test_the_number_of_wakes_is_bounded(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        for label in ("one", "two"):
            await _finished(manager, await _start(manager, "pass", label=label))
        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source, first_only=True)

        result = await asyncio.wait_for(
            _hold(manager, source, wakes, limits=HoldLimits(max_idle_s=60.0, max_wakes=1)), 30
        )

        assert result.end is HoldEnd.EXPIRED and result.wakes == 1
        assert "background.idle_hold_max_wakes" in result.reason
        assert len(wakes.keys) == 1
    finally:
        conversation.close()
        await manager.close()


async def test_a_wake_that_cannot_deliver_ends_the_hold_instead_of_spinning(
    tmp_path: Path,
) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _finished(manager, await _start(manager, "pass"))
        source = _source(conversation, manager)

        async def declined(_key: str) -> bool:
            return False

        result = await asyncio.wait_for(
            hold_open(
                manager,
                source.registry,
                source,
                limits=LIMITS,
                owned=lambda: True,
                announce=lambda _text: None,
                wake=declined,
                serve_inputs=_no_inputs,
            ),
            30,
        )

        assert result.end is HoldEnd.EXPIRED and "could not be delivered" in result.reason
    finally:
        conversation.close()
        await manager.close()


async def test_a_stopped_session_ends_the_hold_at_once_and_leaves_the_terminal_to_the_finalizer(
    tmp_path: Path,
) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        terminal_id = await _start(manager, SLEEP_FOR_A_LONG_TIME, label="never ends")
        wakes = _Wakes(conversation, _source(conversation, manager))

        result = await asyncio.wait_for(_hold(manager, wakes.source, wakes, owned=False), 30)

        assert result.end is HoldEnd.LOST
        record = manager.get(terminal_id)
        assert record is not None and record.active  # stopping is the finalizer's job, as today
    finally:
        conversation.close()
        await manager.close()


async def test_a_message_the_operator_sends_while_the_session_waits_is_served(
    tmp_path: Path,
) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    try:
        await _start(manager, "import time; time.sleep(1.5)")
        served: list[int] = []

        async def inputs() -> bool:
            served.append(1)
            return len(served) == 1  # one queued message, then nothing

        source = _source(conversation, manager)
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(manager, source, wakes, serve_inputs=inputs), 30)

        assert result.end is HoldEnd.RELEASED and len(served) >= 2
    finally:
        conversation.close()
        await manager.close()


# ── what happens to the terminals when a limit runs out ──────────────────────


async def test_an_expired_hold_stops_the_terminals_and_leaves_a_note_for_the_agent(
    tmp_path: Path,
) -> None:
    _session, ctx, _workspace, _input = _make_session()
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    ctx.session_conversation = conversation
    ctx.terminal_manager = manager
    try:
        terminal_id = await _start(manager, SLEEP_FOR_A_LONG_TIME, label="never ends")

        stopped = await stop_held(manager, PoolContinuationRegistry())

        assert [record.terminal_id for record in stopped.terminals] == [terminal_id]
        assert stopped.terminals[0].state is TerminalState.STOPPED
        assert stopped.pools == () and stopped.names == terminal_id
        assert held_terminals(manager) == []

        reason = "it had waited 1 seconds for a terminal to finish (background.idle_hold_max_s)"
        assert deliver_hold_expiry(ctx, stopped, reason) == 1
        message_id = f"terminal:{terminal_id}:stopped"
        assert conversation.journal.has_message_id(message_id)
        # It is written once, and the regular notice does not repeat it.
        assert deliver_hold_expiry(ctx, stopped, reason) == 0
        assert _source(conversation, manager).claim() == ()
        event = ctx.app_state.conversation._events_by_id[message_id]
        assert event.payload["source"] == "terminal_notice" and event.payload["state"] == "stopped"
        text = str(event.payload["text"])
        assert "stopped terminal" in text and reason in text
        assert "untrusted process data" in text
    finally:
        conversation.close()
        await manager.close()


# ── the receipts stay true ───────────────────────────────────────────────────


def test_a_held_sessions_service_receipt_says_it_ends_with_the_session() -> None:
    held = completion_guidance("term-1", lifecycle="service", notified=True, worker=True)
    assert "only while this background session does" in held
    assert "stops it when you end your turn" in held and "notified automatically" in held
    # A one-shot terminal is waited for, so its receipt is the ordinary promise.
    assert completion_guidance(
        "term-1", lifecycle="oneshot", notified=True, worker=True
    ) == completion_guidance("term-1", lifecycle="oneshot", notified=True)
    # A turn that is not told keeps the honest wording whatever kind of session it is.
    assert "No completion notice is delivered" in completion_guidance(
        "term-1", lifecycle="service", notified=False, worker=True
    )
    # An interactive session's service really does keep running.
    assert "keeps running as a service" in completion_guidance(
        "term-1", lifecycle="service", notified=True
    )


async def test_the_exec_tools_pass_the_session_kind_to_the_receipt(tmp_path: Path) -> None:
    from agenthicc.tools.exec import RunCommandTool

    manager = _manager(tmp_path)
    context: dict[str, object] = {
        "workspace_root": str(tmp_path),
        "terminal_manager": manager,
        "terminal_notices": True,
        "terminal_worker": True,
    }
    try:
        receipt = await RunCommandTool().execute(
            {
                "argv": [sys.executable, "-c", SLEEP_FOR_A_LONG_TIME],
                "background": True,
                "lifecycle": "service",
            },
            context,
        )
        assert receipt["ok"] is True and receipt["completion_notice"] is True
        assert "stops it when you end your turn" in str(receipt["message"])
    finally:
        await manager.close()


async def test_a_workers_tool_context_promises_a_notice_only_when_the_hold_is_bound(
    tmp_path: Path,
) -> None:
    from agenthicc.background.terminals import reset_current_terminal_manager
    from agenthicc.background.terminals import set_current_terminal_manager
    from agenthicc.tools.exec.agent_tools import _CTX

    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    source = _source(conversation, manager)
    token = set_current_terminal_manager(manager)
    try:
        # Hold disabled: no source is bound, so the receipt says to wait (the older wording).
        context = _CTX()
        assert context["terminal_notices"] is False and context["terminal_worker"] is False
        # Hold enabled: the worker binds the interactive session's source and the flag.
        with bind_turn_notices(source), bind_idle_hold():
            context = _CTX()
            assert context["terminal_notices"] is True and context["terminal_worker"] is True
            assert turn_holds_open() is True
        assert turn_holds_open() is False
    finally:
        reset_current_terminal_manager(token)
        conversation.close()
        await manager.close()


# ── settings ─────────────────────────────────────────────────────────────────


def test_the_hold_settings_default_to_on_and_bounded() -> None:
    settings = BackgroundSettings.from_mapping({})
    assert settings.idle_hold_enabled is True
    assert settings.idle_hold_max_s == DEFAULT_IDLE_HOLD_MAX_S == 3_600.0
    assert settings.idle_hold_max_wakes == DEFAULT_IDLE_HOLD_MAX_WAKES == 50


def test_the_hold_settings_are_validated() -> None:
    parsed = BackgroundSettings.from_mapping(
        {"idle_hold_enabled": False, "idle_hold_max_s": 90, "idle_hold_max_wakes": 3}
    )
    assert (parsed.idle_hold_enabled, parsed.idle_hold_max_s) == (False, 90.0)
    assert parsed.idle_hold_max_wakes == 3
    for bad, message in (
        ({"idle_hold_enabled": "yes"}, "idle_hold_enabled must be a boolean"),
        # There is no unbounded hold: zero is refused and turning the hold off is a switch.
        ({"idle_hold_max_s": 0}, "idle_hold_max_s must be between 1 and 604800"),
        ({"idle_hold_max_s": 0.5}, "idle_hold_max_s must be between 1 and 604800"),
        ({"idle_hold_max_s": 604_801}, "idle_hold_max_s must be between 1 and 604800"),
        ({"idle_hold_max_s": -1}, "idle_hold_max_s must be finite and non-negative"),
        ({"idle_hold_max_s": float("inf")}, "idle_hold_max_s must be finite"),
        ({"idle_hold_max_s": True}, "idle_hold_max_s must be a number"),
        ({"idle_hold_max_wakes": 0}, "idle_hold_max_wakes must be positive"),
        ({"idle_hold_max_wakes": 10_001}, "idle_hold_max_wakes must be positive"),
        ({"idle_hold_max_wakes": 1.5}, "idle_hold_max_wakes must be an integer"),
    ):
        with pytest.raises(ValueError, match=message):
            BackgroundSettings.from_mapping(bad)


def test_the_hold_settings_load_from_config_and_overrides(tmp_path: Path) -> None:
    config = tmp_path / "agenthicc.toml"
    config.write_text("[background]\nidle_hold_max_s = 120\n", encoding="utf-8")
    settings = load_background_settings(
        config_path=str(config),
        overrides=(
            "background.idle_hold_enabled=false",
            "background.idle_hold_max_wakes=7",
        ),
        cwd=tmp_path,
    )
    assert settings.idle_hold_max_s == 120.0
    assert settings.idle_hold_enabled is False and settings.idle_hold_max_wakes == 7


# ── the wake ─────────────────────────────────────────────────────────────────


def test_a_wake_key_names_the_set_of_notices_not_their_order() -> None:
    assert wake_turn_key(["b", "a"]) == wake_turn_key(["a", "b"])
    assert wake_turn_key(["a"]) != wake_turn_key(["a", "b"])
    assert wake_turn_key(["a"]).startswith("subagent-wake:")


async def test_a_session_turn_boundary_reports_the_terminal_notices_it_delivered(
    tmp_path: Path,
) -> None:
    from agenthicc.subagents.delivery import deliver_session_background_notices

    _session, ctx, _workspace, _input = _make_session()
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    ctx.session_conversation = conversation
    ctx.terminal_manager = manager
    try:
        terminal_id = await _start(manager, "print('built')", label="build")
        await _finished(manager, terminal_id)

        assert deliver_session_background_notices(ctx) == (f"terminal:{terminal_id}:exited",)
        assert deliver_session_background_notices(ctx) == ()
    finally:
        conversation.close()
        await manager.close()


def test_the_pending_notice_type_has_no_second_terminal_kind() -> None:
    assert PendingNotice("id", "terminal", "", "text").source == "terminal_notice"


# ── SUBAGENT-35: a background pool holds the session too ─────────────────────


class _Pools:
    """Background pools as the spawn tool leaves them: journal rows, a registry, a task."""

    def __init__(
        self, conversation: SessionConversation, registry: PoolContinuationRegistry
    ) -> None:
        self.conversation = conversation
        self.registry = registry
        self.gates: dict[str, asyncio.Event] = {}
        self.tasks: list[asyncio.Task[object]] = []

    def start(
        self, pool_id: str, *, backgrounded: bool = True, phase_owner: object | None = None
    ) -> PoolHandle:
        journal = self.conversation.journal
        journal.subagent_pool_started(
            pool_id=pool_id,
            fingerprint="fp",
            parent_run_id="turn-1",
            tasks=[{"task_id": "task-0", "agent_type": "explorer"}],
        )
        gate = self.gates[pool_id] = asyncio.Event()

        async def run() -> object:
            await gate.wait()
            return None

        task = asyncio.create_task(run())
        self.tasks.append(task)
        handle = PoolHandle(
            pool_id=pool_id,
            conversation_id="comm-06",
            broker=AgentMessageBroker(
                conversation_id="comm-06", parent_run_id="turn-1", pool_id=pool_id
            ),
            task=task,
            backgrounded=False,
            phase_owner=phase_owner,  # type: ignore[arg-type]
        )
        self.registry.register(handle)
        if backgrounded:
            journal.subagent_pool_backgrounded(
                pool_id=pool_id, tool_result={"status": "running", "pool_id": pool_id}
            )
            self.registry.mark_backgrounded(pool_id)
        return handle

    def finish(self, pool_id: str) -> None:
        """The worker's result is journaled, then the pool's task ends."""
        self.conversation.journal.subagent_worker_result(
            pool_id=pool_id,
            fingerprint="fp",
            task_id="task-0",
            agent_type="explorer",
            label="explorer #1",
            ok=True,
            text="worker text",
            error="",
            duration_ms=1.0,
            tool_calls=[],
            changed_paths=[],
            status="completed",
        )
        self.gates[pool_id].set()

    async def close(self) -> None:
        for gate in self.gates.values():
            gate.set()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def _pools(conversation: SessionConversation, source: JournalNoticeSource) -> _Pools:
    return _Pools(conversation, source.registry)


async def test_only_a_running_background_pool_of_the_session_holds_it(tmp_path: Path) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        assert held_pools(source.registry) == []
        running = pools.start("pool-running")
        pools.start("pool-foreground", backgrounded=False)  # its parent call still waits on it
        pools.start("pool-of-a-phase", phase_owner=object())  # the phase's own delivery waits
        done = pools.start("pool-done")
        pools.finish("pool-done")
        await done.task

        assert held_pools(source.registry) == [running]
        assert held_work(None, source.registry).pools == (running,)
        # No terminal manager: the session simply has no terminals to hold it.
        assert held_work(None, source.registry).terminals == ()
    finally:
        await pools.close()
        conversation.close()


async def test_the_activity_names_the_pools_and_the_terminals_together(tmp_path: Path) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    manager = _manager(tmp_path)
    try:
        one = pools.start("1a2b3c4d5e6f")
        assert hold_activity(IdleWork(pools=(one,))) == "Idle, waiting for subagent pool 1a2b3c4d"
        for n in range(5):
            pools.start(f"pool-{n}-xxxxxxxx")
        many = hold_activity(held_work(None, source.registry))
        assert many == (
            "Idle, waiting for 6 subagent pools: 1a2b3c4d, pool-0-x, pool-1-x, pool-2-x and 2 more"
        )
        terminal_id = await _start(manager, SLEEP_FOR_A_LONG_TIME, label="build")
        both = hold_activity(IdleWork(tuple(held_terminals(manager)), (one,)))
        assert both == (
            f"Idle, waiting for terminal {terminal_id} (build) and subagent pool 1a2b3c4d"
        )
        work = IdleWork(tuple(held_terminals(manager)), (one,))
        assert work.noun == "a terminal and a subagent pool"
        assert work.names == f"{terminal_id}, subagent pool 1a2b3c4d"
    finally:
        await pools.close()
        conversation.close()
        await manager.close()


async def test_the_hold_waits_for_the_pool_and_wakes_once_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pool is waited for through its own task: with the timer set far beyond the
    # test's deadline the hold still ends promptly.
    monkeypatch.setattr(idle_hold, "HOLD_POLL_S", 600.0)
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        pools.start("pool-a")
        wakes = _Wakes(conversation, source)
        announced: list[str] = []
        hold = _hold(None, source, wakes, announced=announced)  # type: ignore[arg-type]
        await asyncio.sleep(0.2)
        assert not hold.done() and wakes.keys == []

        pools.finish("pool-a")
        result = await asyncio.wait_for(hold, 30)

        assert result == HoldResult(HoldEnd.RELEASED, wakes=1)
        assert len(wakes.delivered) == 1 and wakes.keys == [wake_turn_key(wakes.delivered)]
        assert announced[0] == "Idle, waiting for subagent pool pool-a"
        assert announced[-1] == ""
        text = str(conversation.memory._messages[0]["content"])  # type: ignore[attr-defined]
        assert text.startswith("Background subagent explorer #1 of pool pool-a")
        assert "the pool is complete" in text and "worker text" not in text
    finally:
        await pools.close()
        conversation.close()


async def test_a_pool_that_ended_before_the_hold_began_is_still_announced(tmp_path: Path) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        done = pools.start("pool-quick")
        pools.finish("pool-quick")
        await done.task
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(None, source, wakes), 30)  # type: ignore[arg-type]

        assert result == HoldResult(HoldEnd.RELEASED, wakes=1)
        assert len(wakes.delivered) == 1
        # Told once: the next boundary has nothing to say.
        assert source.claim() == ()
    finally:
        await pools.close()
        conversation.close()


async def test_a_pool_that_is_still_a_foreground_call_does_not_hold_the_session(
    tmp_path: Path,
) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        pools.start("pool-blocking", backgrounded=False)
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(_hold(None, source, wakes), 30)  # type: ignore[arg-type]

        assert result == HoldResult(HoldEnd.RELEASED) and wakes.keys == []
    finally:
        await pools.close()
        conversation.close()


async def test_a_pool_and_a_terminal_hold_the_session_until_both_are_done(tmp_path: Path) -> None:
    manager, conversation = _manager(tmp_path), _conversation(tmp_path)
    source = _source(conversation, manager)
    pools = _pools(conversation, source)
    try:
        pools.start("pool-a")
        terminal_id = await _start(manager, "import time; time.sleep(1.5); print('ok')")
        wakes = _Wakes(conversation, source)
        announced: list[str] = []
        hold = _hold(manager, source, wakes, announced=announced)
        await asyncio.sleep(0.2)

        pools.finish("pool-a")  # the pool ends first; the terminal still holds the session
        result = await asyncio.wait_for(hold, 30)

        assert result == HoldResult(HoldEnd.RELEASED, wakes=2)
        assert wakes.delivered[-1] == f"terminal:{terminal_id}:exited"
        assert len(wakes.delivered) == 2
        assert f"Idle, waiting for terminal {terminal_id} (job)" in announced
    finally:
        await pools.close()
        conversation.close()
        await manager.close()


async def test_the_idle_limit_names_the_pool_that_never_ends(tmp_path: Path) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        pools.start("pool-forever")
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(
            _hold(
                None,  # type: ignore[arg-type]
                source,
                wakes,
                limits=HoldLimits(max_idle_s=0.3, max_wakes=5),
            ),
            30,
        )

        assert result.end is HoldEnd.EXPIRED
        assert "waited 0.3 seconds for a subagent pool to finish" in result.reason
        assert "background.idle_hold_max_s" in result.reason
    finally:
        await pools.close()
        conversation.close()


async def test_a_stopped_session_ends_the_pool_hold_at_once(tmp_path: Path) -> None:
    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    pools = _pools(conversation, source)
    try:
        handle = pools.start("pool-forever")
        wakes = _Wakes(conversation, source)

        result = await asyncio.wait_for(
            _hold(None, source, wakes, owned=False),
            30,  # type: ignore[arg-type]
        )

        assert result.end is HoldEnd.LOST
        assert not handle.task.done()  # ending the pool is the finalizer's job, as for a terminal
    finally:
        await pools.close()
        conversation.close()


async def test_an_expired_hold_cancels_the_pools_and_leaves_a_note_for_the_agent(
    tmp_path: Path,
) -> None:
    _session, ctx, _workspace, _input = _make_session()
    conversation = _conversation(tmp_path)
    ctx.session_conversation = conversation
    ctx.terminal_manager = None
    registry = PoolContinuationRegistry()
    pools = _Pools(conversation, registry)
    try:
        handle = pools.start("pool-forever")

        stopped = await stop_held(None, registry)

        assert stopped.pools == (handle,) and handle.task.cancelled()
        assert held_pools(registry) == []
        reason = (
            "it had waited 1 seconds for a subagent pool to finish (background.idle_hold_max_s)"
        )
        assert deliver_hold_expiry(ctx, stopped, reason) == 1
        message_id = "subagent-pool-hold-expired:pool-forever"
        assert conversation.journal.has_message_id(message_id)
        assert deliver_hold_expiry(ctx, stopped, reason) == 0  # written once
        event = ctx.app_state.conversation._events_by_id[message_id]
        assert event.payload["source"] == "subagent_worker"
        text = str(event.payload["text"])
        assert "stopped subagent pool pool-forever" in text and reason in text
        assert 'collect_subagent_results(pool_id="pool-forever")' in text
    finally:
        await pools.close()
        conversation.close()


async def test_a_session_turn_boundary_delivers_a_finished_pool_only_when_its_task_ended(
    tmp_path: Path,
) -> None:
    from agenthicc.subagents.delivery import deliver_session_background_notices

    _session, ctx, _workspace, _input = _make_session()
    conversation = _conversation(tmp_path)
    ctx.session_conversation = conversation
    ctx.terminal_manager = None
    registry = registry_for_session(ctx.session_id, ctx.app_state.conversation)
    pools = _Pools(conversation, registry)
    try:
        handle = pools.start("pool-a")
        conversation.journal.subagent_worker_result(
            pool_id="pool-a",
            fingerprint="fp",
            task_id="task-0",
            agent_type="explorer",
            label="explorer #1",
            ok=True,
            text="worker text",
            error="",
            duration_ms=1.0,
            tool_calls=[],
            changed_paths=[],
            status="completed",
        )
        # The last result is durable but the pool is still cleaning up: not yet.
        assert deliver_session_background_notices(ctx) == ()

        pools.gates["pool-a"].set()
        await handle.task
        (delivered,) = deliver_session_background_notices(ctx)
        assert conversation.journal.has_message_id(delivered)
        assert deliver_session_background_notices(ctx) == ()
    finally:
        await pools.close()
        conversation.close()


def test_a_worker_notice_source_does_not_need_terminals(tmp_path: Path) -> None:
    _session, ctx, _workspace, _input = _make_session()
    conversation = _conversation(tmp_path)
    ctx.session_conversation = conversation
    ctx.terminal_manager = None
    try:
        source = worker_notice_source(ctx)
        assert source is not None and source.terminals is None
        ctx.session_conversation = None
        assert worker_notice_source(ctx) is None  # nothing journaled: nothing to hold for
    finally:
        conversation.close()


def test_pools_are_background_only_where_the_session_binds_a_way_to_wait_for_them(
    tmp_path: Path,
) -> None:
    """Headless and every other runner that binds nothing keep foreground pools."""
    from agenthicc.config import SubagentSettings
    from agenthicc.runners.agent_turn_context import bind_background_task_owner
    from agenthicc.subagents.spawn_mode import current_spawn_mode
    from agenthicc.supervised_tasks import SupervisedTasks

    conversation = _conversation(tmp_path)
    source = JournalNoticeSource(conversation.journal, PoolContinuationRegistry())
    settings = SubagentSettings()
    try:
        # A runner that binds nothing, as ``--headless`` does: the call blocks, as always.
        assert current_spawn_mode(settings, conversation.journal) == "foreground"
        with bind_turn_notices(source):  # a notice source alone is not a way to hold
            assert current_spawn_mode(settings, conversation.journal) == "foreground"
        # The worker binds both when the hold is on, and the operator can still say no.
        with (
            bind_turn_notices(source),
            bind_background_task_owner(SupervisedTasks("test"), interactive=False),
        ):
            assert current_spawn_mode(settings, conversation.journal) == "background"
            foreground = SubagentSettings(spawn_mode="foreground")
            assert current_spawn_mode(foreground, conversation.journal) == "foreground"
    finally:
        conversation.close()


def test_one_hold_has_one_set_of_settings_and_the_old_names_are_refused() -> None:
    """One hold, one set of bounds: the renamed settings cover pools and terminals alike."""
    fields = set(BackgroundSettings.__dataclass_fields__)
    assert {"idle_hold_enabled", "idle_hold_max_s", "idle_hold_max_wakes"} <= fields
    assert not {name for name in fields if "terminal_hold" in name}
    # The old names are refused with the new one, not ignored.
    for name in ("enabled", "max_s", "max_wakes"):
        with pytest.raises(
            ValueError, match=f"terminal_hold_{name} was replaced by .*idle_hold_{name}"
        ):
            BackgroundSettings.from_mapping({f"terminal_hold_{name}": 60})
