"""E2E: what the person sees when Esc and Ctrl+C are pressed (UXR-04 criteria 1-4).

A real ``TUISession`` with a scripted model that never calls a goal_flow phase's
transition tool, a real composer, and a real ``Workspace`` drawing into a
``pyte`` screen: the rows below are read from that screen, as a terminal would
show them. Not covered: a real terminal emulator process, real key bytes, a
real provider, or a screen reader.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from lauren_ai._transport import Completion

from agenthicc.runners.tui_session import TUISession
from agenthicc.runners.workflow_recovery import run_id_ref
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.runtime.commands import InterruptAgentCommand
from agenthicc.tui.workspace import Workspace
from tests.e2e.self_extension.harness import ModelRequest, reply
from tests.goal_flow_sessions import answer_exhaustion
from tests.integration.test_workflow_phase_subagents import attach_phase
from tests.subagent_sessions import ScenarioTransport, send, tui, until
from tests.transcript_support import FakeTerminal
from tests.tui_frames import settle_frames

pytestmark = pytest.mark.e2e

_STOP = "Stop and save the run"


async def _no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"Unexpected worker request for {request.model}")


@pytest.fixture
async def screen_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A real session whose workspace draws into a pyte screen."""
    async with tui(tmp_path, monkeypatch) as session:
        terminal = FakeTerminal(width=170, height=45)
        workspace = Workspace(session._ctx.app_state, terminal.console)
        session._workspace = workspace
        workspace.start()
        session._ctx.command_bus.register(InterruptAgentCommand, session.handle_interrupt)
        try:
            yield session, terminal
        finally:
            workspace.stop()


async def _type(session: TUISession, text: str) -> None:
    for char in text:
        await session._input_session._dispatch(Key.CHAR, char)


async def _screen(session: TUISession, terminal: FakeTerminal, *expected: str) -> str:
    """The screen once it shows every *expected* text (frames are rate limited)."""
    text = ""
    async with asyncio.timeout(10):
        while True:
            await settle_frames(session._workspace)
            text = terminal.text()
            if all(part in text for part in expected):
                return text
            await asyncio.sleep(0.05)


async def test_the_screen_says_what_each_key_does_and_keeps_the_draft(screen_session) -> None:
    session, terminal = screen_session
    hold = asyncio.Event()

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        if number == 4:
            await hold.wait()
        return reply("I have finished everything, all done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)

    # Criterion 1: a plain turn lists one key; a workflow run names both effects.
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    await until(lambda: len(transport.main_requests) == 4)
    # Criterion 2: a draft typed during the run survives Esc.
    await _type(session, "abc")
    running = await _screen(session, terminal, "Esc pause run", "Ctrl+C stop run")
    assert "Esc pause run" in running and "Ctrl+C stop run" in running
    assert "Clarify phase 1 of 5, attempt 4 of 5" in running

    await session._input_session._dispatch(Key.ESC, "")
    await turn
    # Criterion 4: the paused screen has the pause row and the word paused.
    paused = await _screen(session, terminal)
    assert "paused at Clarify (attempt 4 of 5). Send a message to continue, or /workflow" in paused
    assert "· paused" in paused
    assert "❯ abc" in paused, "the composer still holds the draft"
    assert session._input_session._buf.text == "abc"

    # A message resumes the run and the screen says so.
    session._input_session.set_text("")
    turn = await send(session, "go on")
    resumed = await _screen(session, terminal)
    assert "resumed at Clarify; attempt budget restored (1 of 5)" in resumed
    assert "· paused" not in resumed

    # Stop: Stopped after, no Done in, no paused.
    await until(lambda: len(transport.main_requests) >= 7)
    session._ctx.app_state.conversation._activity_start_time -= 43
    await answer_exhaustion(session, _STOP)
    await turn
    stopped = await _screen(session, terminal)
    assert "Stopped after 4" in stopped
    assert "Done in" not in stopped
    assert "· stopped" in stopped and "paused" not in stopped.split("Stopped after")[1]
    # The row wraps at the screen's edge; read it with the whitespace removed.
    compact = "".join(stopped.split())
    ref = run_id_ref(session._workflow_handle.run_id)
    assert f"Run{ref}issaved./workflowresume{ref}totryagain." in compact


async def test_a_plain_turn_lists_one_key_and_ctrl_c_on_an_idle_composer_keeps_the_draft(
    screen_session,
) -> None:
    session, terminal = screen_session
    hold = asyncio.Event()

    async def slow(request: ModelRequest, number: int) -> Completion:
        await hold.wait()
        return reply("never")

    from tests.subagent_sessions import attach

    attach(session, ScenarioTransport(slow, _no_worker))
    turn = await send(session, "a plain question")
    await until(lambda: session._input_session._mode.name == "STREAMING")
    await _type(session, "abc")
    plain = await _screen(session, terminal)
    assert "Esc stop" in plain and "Ctrl+C" not in plain and "Esc pause" not in plain

    await session._input_session._dispatch(Key.ESC, "")
    await asyncio.gather(turn, return_exceptions=True)
    after = await _screen(session, terminal)
    assert "❯ abc" in after

    # Idle: Ctrl+C clears the draft, says so, and the up arrow brings it back.
    await session._input_session._dispatch(Key.CTRL_C, "")
    cleared = await _screen(session, terminal)
    assert "❯ abc" not in cleared
    assert session._ctx.app_state.conversation.notification() == (
        "Draft cleared; up arrow restores it. Ctrl+C again to exit."
    )
    await session._input_session._dispatch(Key.UP, "")
    restored = await _screen(session, terminal)
    assert "❯ abc" in restored
