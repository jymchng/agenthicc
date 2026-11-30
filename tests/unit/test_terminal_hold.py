"""COMM-06: a background session stays alive, idle, for the terminals its agent started.

Real subprocesses, a real terminal manager and a real journal.  The loop in
``background/terminal_hold.py`` is driven with the callbacks the worker supplies,
so each bound (idle limit, wake limit, wall timeout, a stopped session) and each
rule (a service never holds, a terminal the agent read is not announced) is
asserted on the loop itself.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

from agenthicc.background import terminal_hold
from agenthicc.background.settings import (
    DEFAULT_TERMINAL_HOLD_MAX_S,
    DEFAULT_TERMINAL_HOLD_MAX_WAKES,
    BackgroundSettings,
    load_background_settings,
)
from agenthicc.background.terminal_hold import (
    HoldEnd,
    HoldLimits,
    HoldResult,
    deliver_hold_expiry,
    held_terminals,
    hold_activity,
    hold_open,
    stop_held,
)
from agenthicc.background.terminals import (
    TerminalManager,
    TerminalRecord,
    TerminalState,
    completion_guidance,
)
from agenthicc.runners.agent_turn_context import (
    bind_terminal_hold,
    bind_turn_notices,
    turn_holds_for_terminals,
)
from agenthicc.runners.session_conversation import SessionConversation
from agenthicc.subagents.communication import PoolContinuationRegistry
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

    assert hold_activity([record("term-1", "npm test")]) == (
        "Idle, waiting for terminal term-1 (npm test)"
    )
    many = hold_activity([record(f"term-{n}", "x") for n in range(6)])
    assert many == "Idle, waiting for 6 terminals: term-0, term-1, term-2, term-3 and 2 more"
    # The label is the agent's own text: credential-shaped fragments are redacted.
    assert "hunter2" not in hold_activity([record("term-1", "deploy --password hunter2")])


# ── the loop ─────────────────────────────────────────────────────────────────


async def test_the_hold_waits_for_the_terminal_and_wakes_once_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The loop is woken by the manager's change signal, not by its own timer: with
    # the timer set far beyond the test's deadline the hold still ends promptly.
    monkeypatch.setattr(terminal_hold, "HOLD_POLL_S", 600.0)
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
        assert "background.terminal_hold_max_s" in result.reason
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
        assert "background.terminal_hold_max_wakes" in result.reason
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

        stopped = await stop_held(manager)

        assert [record.terminal_id for record in stopped] == [terminal_id]
        assert stopped[0].state is TerminalState.STOPPED
        assert held_terminals(manager) == []

        reason = "it had waited 1 seconds for a terminal to end (background.terminal_hold_max_s)"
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
        with bind_turn_notices(source), bind_terminal_hold():
            context = _CTX()
            assert context["terminal_notices"] is True and context["terminal_worker"] is True
            assert turn_holds_for_terminals() is True
        assert turn_holds_for_terminals() is False
    finally:
        reset_current_terminal_manager(token)
        conversation.close()
        await manager.close()


# ── settings ─────────────────────────────────────────────────────────────────


def test_the_hold_settings_default_to_on_and_bounded() -> None:
    settings = BackgroundSettings.from_mapping({})
    assert settings.terminal_hold_enabled is True
    assert settings.terminal_hold_max_s == DEFAULT_TERMINAL_HOLD_MAX_S == 3_600.0
    assert settings.terminal_hold_max_wakes == DEFAULT_TERMINAL_HOLD_MAX_WAKES == 50


def test_the_hold_settings_are_validated() -> None:
    parsed = BackgroundSettings.from_mapping(
        {"terminal_hold_enabled": False, "terminal_hold_max_s": 90, "terminal_hold_max_wakes": 3}
    )
    assert (parsed.terminal_hold_enabled, parsed.terminal_hold_max_s) == (False, 90.0)
    assert parsed.terminal_hold_max_wakes == 3
    for bad, message in (
        ({"terminal_hold_enabled": "yes"}, "terminal_hold_enabled must be a boolean"),
        # There is no unbounded hold: zero is refused and turning the hold off is a switch.
        ({"terminal_hold_max_s": 0}, "terminal_hold_max_s must be between 1 and 604800"),
        ({"terminal_hold_max_s": 0.5}, "terminal_hold_max_s must be between 1 and 604800"),
        ({"terminal_hold_max_s": 604_801}, "terminal_hold_max_s must be between 1 and 604800"),
        ({"terminal_hold_max_s": -1}, "terminal_hold_max_s must be finite and non-negative"),
        ({"terminal_hold_max_s": float("inf")}, "terminal_hold_max_s must be finite"),
        ({"terminal_hold_max_s": True}, "terminal_hold_max_s must be a number"),
        ({"terminal_hold_max_wakes": 0}, "terminal_hold_max_wakes must be positive"),
        ({"terminal_hold_max_wakes": 10_001}, "terminal_hold_max_wakes must be positive"),
        ({"terminal_hold_max_wakes": 1.5}, "terminal_hold_max_wakes must be an integer"),
    ):
        with pytest.raises(ValueError, match=message):
            BackgroundSettings.from_mapping(bad)


def test_the_hold_settings_load_from_config_and_overrides(tmp_path: Path) -> None:
    config = tmp_path / "agenthicc.toml"
    config.write_text("[background]\nterminal_hold_max_s = 120\n", encoding="utf-8")
    settings = load_background_settings(
        config_path=str(config),
        overrides=(
            "background.terminal_hold_enabled=false",
            "background.terminal_hold_max_wakes=7",
        ),
        cwd=tmp_path,
    )
    assert settings.terminal_hold_max_s == 120.0
    assert settings.terminal_hold_enabled is False and settings.terminal_hold_max_wakes == 7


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
