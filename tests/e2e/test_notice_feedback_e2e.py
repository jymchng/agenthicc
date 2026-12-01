"""E2E (UXR-02): what a sighted user sees of a command's notice and of the exit hint.

A real :class:`Workspace` draws its live block into a console that ``pyte`` turns
back into the screen; a real :class:`UnifiedInputSession` (with the ``/`` picker)
reads keys from a fake backend; ``/logs`` runs the real built-in handler and the
real transcript controller, wired as ``TUISession`` wires them (``transient_notify``
and the controller's ``notify`` are ``ConversationStore.notify``).
"""

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from agenthicc.commands import CommandContext, build_builtin_registry
from agenthicc.commands.registry import UnifiedCommandRegistry
from agenthicc.config import AgenthiccConfig
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.input.unified_session import EXIT_ARM_S, EXIT_HINT, UnifiedInputSession
from agenthicc.tui.runtime import CommandBus, SendMessageCommand
from agenthicc.tui.transcript.controller import TranscriptController
from agenthicc.tui.trigger import TriggerManager
from agenthicc.tui.triggers.slash_command import SlashCommandTrigger
from agenthicc.tui.workspace.workspace import Workspace
from tests.transcript_support import FakeBackend, FakeTerminal, keys

pytestmark = pytest.mark.e2e

_EMPTY = "The diagnostics log is empty."


async def _until(
    condition: Callable[[], bool], what: str, screen: Callable[[], str], timeout: float
) -> float:
    start = time.monotonic()
    while not condition():
        assert time.monotonic() - start < timeout, f"timed out waiting for {what}\n{screen()}"
        await asyncio.sleep(0.01)
    return time.monotonic() - start


class _Session:
    """The live block, the composer and the ``/logs`` wiring of a session."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = AppState.create()
        self.backend = FakeBackend()
        self.terminal = FakeTerminal(100, 30)
        monkeypatch.setattr("agenthicc.tui.terminal.backend.get_backend", lambda: self.backend)
        self.workspace = Workspace(self.state, self.terminal.console)
        self.bus = CommandBus()
        registry = UnifiedCommandRegistry()
        logs = build_builtin_registry().get("/logs")
        assert logs is not None
        registry.register(logs)
        triggers = TriggerManager()
        triggers.register(SlashCommandTrigger(registry))
        self.input = UnifiedInputSession(
            self.state,
            self.bus,
            trigger_registry=triggers,
            overlay_host=self.workspace.overlays,
            cwd=tmp_path,
        )
        self.tasks: list[asyncio.Task[None]] = []
        self.controller = TranscriptController(
            session_id="e2e",
            console=self.terminal.console,
            state=self.state,
            handoff=self.input.run_terminal_handoff,
            spawn=lambda coroutine, name: self.tasks.append(asyncio.create_task(coroutine)),
            suspend=lambda: None,
            resume=lambda: None,
            hold=lambda: None,
            release=lambda: None,
            notify=self.state.conversation.notify,
            rewind=lambda prompt, turn: None,
            busy=lambda: False,
            backend=lambda: self.backend,
            log_path=lambda: tmp_path / "no-such.log",
        )
        self.bus.register(SendMessageCommand, self._run_slash)
        self.run_task: asyncio.Task[None] | None = None

    def _run_slash(self, command: SendMessageCommand) -> None:
        name = command.text.split()[0]
        found = build_builtin_registry().get(name)
        assert found is not None and found.handler is not None
        found.handler(
            CommandContext(
                text=command.text,
                args="",
                model="test/model",
                console=self.terminal.console,
                config=AgenthiccConfig(),
                session_id="e2e",
                open_transcript=self.controller.open,
                transient_notify=self.state.conversation.notify,
            )
        )

    def screen(self) -> str:
        return self.terminal.text()

    async def start(self) -> None:
        self.workspace.start()
        self.run_task = asyncio.create_task(self.input.run())
        await _until(lambda: self.backend.raw_entered >= 1, "the composer", self.screen, 8.0)

    async def stop(self) -> None:
        self.input.request_exit()
        assert self.run_task is not None
        await asyncio.wait_for(self.run_task, 10)
        for task in self.tasks:
            await asyncio.wait_for(task, 10)
        self.workspace.stop()


async def test_logs_with_an_empty_log_shows_the_notice_and_the_channel_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Session(tmp_path, monkeypatch)
    await session.start()
    try:
        assert _EMPTY not in session.screen()
        session.backend.feed(*keys("/logs"), (Key.ENTER, ""))
        appeared = await _until(
            lambda: _EMPTY in session.screen(), "the empty-log notice", session.screen, 3.0
        )
        assert appeared < 1.0  # the PRD says 100 ms; the margin is for a loaded host
        rows = session.screen().splitlines()
        status = next(i for i, row in enumerate(rows) if "Idle" in row)
        assert _EMPTY in rows[status + 1]  # on the row under the status line
        assert session.screen().count(_EMPTY) == 1  # drawn once
        # The channel's own 2 s timer takes it away again.
        await _until(
            lambda: _EMPTY not in session.screen(), "the notice to leave", session.screen, 6.0
        )
    finally:
        await session.stop()


async def test_the_exit_hint_lapses_and_a_late_second_ctrl_c_does_not_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _Session(tmp_path, monkeypatch)
    await session.start()
    try:
        session.backend.feed((Key.CTRL_C, ""))
        await _until(lambda: EXIT_HINT in session.screen(), "the exit hint", session.screen, 3.0)
        armed_at = time.monotonic()
        await _until(
            lambda: EXIT_HINT not in session.screen(),
            "the hint to lapse",
            session.screen,
            EXIT_ARM_S + 3.0,
        )
        assert time.monotonic() - armed_at >= EXIT_ARM_S - 0.2  # it stayed for the arming
        # Past the arming, a second Ctrl+C arms again instead of exiting.
        await asyncio.sleep(0.3)
        session.backend.feed((Key.CTRL_C, ""))
        await _until(lambda: EXIT_HINT in session.screen(), "the hint again", session.screen, 3.0)
        assert session.run_task is not None and not session.run_task.done()
    finally:
        await session.stop()
