"""UXR-04: Esc and Ctrl+C in a goal_flow run, on a real ``TUISession`` with a scripted model.

The model only talks: it never calls the phase's transition tool, which is what
a weak or failing model does. The run is paused at attempt 4 and resumed by a
message, then stopped; the screen says each step. Other scenarios press Ctrl+C
in a workflow run and Esc in a plain turn with a draft typed.

The scrollback is what the real ``ScrollBufferAppender`` prints for the events
the session appended; the status line is the session's own ``StatusLine``.
What this does not cover is a real terminal.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from lauren_ai._transport import Completion
from rich.console import Console
from rich.text import Text

from agenthicc.runners.tui_session import TUISession
from agenthicc.runners.workflow_recovery import run_id_ref
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState, ConversationEvent
from agenthicc.tui.input.unified_session import InputMode
from agenthicc.tui.runtime.commands import InterruptAgentCommand
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from tests.e2e.self_extension.harness import ModelRequest, reply
from tests.goal_flow_sessions import answer_exhaustion
from tests.integration.test_workflow_phase_subagents import attach_phase
from tests.subagent_sessions import ScenarioTransport, attach, send, until
from tests.subagent_sessions import session as session

pytestmark = pytest.mark.integration

_STOP = "Stop and save the run"
_PAUSE_ROW = (
    "goal_flow paused at Clarify (attempt 4 of 5). Send a message to continue, or /workflow resume."
)
_RESUME_ROW = "goal_flow resumed at Clarify; attempt budget restored (1 of 5)"


async def _no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"Unexpected worker request for {request.model}")


def _record(session: TUISession) -> list[ConversationEvent]:
    """Collect every conversation event the session appends from now on."""
    events: list[ConversationEvent] = []
    session._ctx.app_state.conversation.on_event(events.append)
    return events


def _screen(events: list[ConversationEvent]) -> str:
    """The scrollback those events print, rendered by the real appender."""
    console = Console(record=True, markup=False, no_color=True, width=240)
    appender = ScrollBufferAppender(AppState.create(), console)
    for event in events:
        appender._render_one(event)
    return console.export_text()


def _status(session: TUISession) -> str:
    return Text.from_markup(session._workspace.status.markup(240)).plain


def _stretch_activity(session: TUISession, seconds: float) -> None:
    """Make the open activity look *seconds* old (rows under one second print nothing)."""
    session._ctx.app_state.conversation._activity_start_time -= seconds


def _transients(session: TUISession) -> list[str]:
    """Every transient notice the session raises from now on."""
    raised: list[str] = []
    conv = session._ctx.app_state.conversation
    original = conv.notify_transient

    def spy(message: str, duration: float = 2.0) -> None:
        raised.append(message)
        original(message, duration)

    conv.notify_transient = spy  # type: ignore[method-assign]
    return raised


def _rows(events: list[ConversationEvent], marker: str) -> list[str]:
    """The text of the pause, resume or stop rows (system events with that marker)."""
    return [
        str(event.payload["text"])
        for event in events
        if event.kind == "system" and event.payload.get("marker") == marker
    ]


def _is_retry(event: ConversationEvent) -> bool:
    text = str(event.payload.get("text", ""))
    return event.kind == "system" and text.startswith("⟳ clarify: attempt")


def _budget(session: TUISession, attempts: int) -> None:
    session._ctx.cfg.workflows["goal_flow"] = {"max_phase_attempts": attempts}


async def test_pause_at_attempt_four_resume_by_message_then_stop(session: TUISession) -> None:
    hold = asyncio.Event()
    events = _record(session)
    notices = _transients(session)

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        if number == 4:
            await hold.wait()
        return reply("I have finished everything, all done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    await until(lambda: len(transport.main_requests) == 4)

    # Mid-run: the plan position and the attempt are told apart, and nothing is paused yet.
    running = _status(session)
    assert "Clarify phase 1 of 5, attempt 4 of 5" in running and "paused" not in running

    session.handle_interrupt(InterruptAgentCommand(source="escape", disposition="pause"))
    await turn

    handle = session._workflow_handle
    assert handle is not None and handle.lifecycle == "paused"
    assert (handle.phase_attempt, handle.phase_attempt_limit) == (4, 5)
    # One pause row, once, from the handle's transition.
    assert _rows(events, "paused") == [_PAUSE_ROW]
    screen = _screen(events)
    assert f"⏸ {_PAUSE_ROW}" in screen
    assert "Done in" not in screen
    paused = _status(session)
    assert "phase 1 of 5, attempt 4 of 5 · paused" in paused and "stopped" not in paused

    # A message resumes the run; the row says what happens to the attempt count.
    turn = await send(session, "go on")
    assert _rows(events, "resumed") == [_RESUME_ROW]
    assert f"▶ {_RESUME_ROW}" in _screen(events)
    # The attempt number after the resume is the one the row states: 1 of 5.
    assert (handle.phase_attempt, handle.phase_attempt_limit) == (1, 5)
    assert "paused" not in _status(session)

    await until(lambda: len(transport.main_requests) >= 7)
    resumed_at = next(i for i, e in enumerate(events) if e.payload.get("marker") == "resumed")
    retries = [e.payload["text"] for e in events[resumed_at:] if _is_retry(e)]
    # The retry rows after the resume count from 2 again, as the resume row said.
    assert str(retries[0]).startswith("⟳ clarify: attempt 2 of 5;")

    # Stop: the failure row, then the stopped closing row, never Done, and no "paused".
    _stretch_activity(session, 43)
    await answer_exhaustion(session, _STOP)
    await turn
    screen = _screen(events)
    assert re.search(r"✾ Stopped after 4\ds across \d turns", screen)
    assert "Done in" not in screen
    stopped = _status(session)
    assert "stopped" in stopped and "paused" not in stopped
    assert handle.lifecycle == "paused" and handle.stopped

    # One id: the saved-run sentence and the command it gives are the same text.
    ref = run_id_ref(handle.run_id)
    assert re.search(rf"Run {ref} is saved\. /workflow resume {ref} to try again\.", screen)
    # The idle row's transient mentions /workflow resume once, with that id.
    stop_notices = [text for text in notices if "stopped at" in text]
    assert stop_notices == [f"⚠ goal_flow stopped at Clarify. /workflow resume {ref} continues it."]
    # Later announcements printed no second pause or resume row.
    assert len(_rows(events, "paused")) == 1 and len(_rows(events, "resumed")) == 1


async def test_workflow_resume_takes_a_unique_prefix_of_six_characters(
    session: TUISession,
) -> None:
    _budget(session, 1)
    events = _record(session)
    notices = _transients(session)

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        return reply("All done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    await answer_exhaustion(session, _STOP)
    await turn
    handle = session._workflow_handle
    assert handle is not None and handle.lifecycle == "paused"
    requests = len(transport.main_requests)

    # Too short, even though it is unique: refused, and nothing resumes.
    assert session.route(f"/workflow resume {handle.run_id[:5]}")
    assert any("too short" in text for text in notices)
    assert handle.lifecycle == "paused" and len(transport.main_requests) == requests

    # Six characters name the run.
    assert session.route(f"/workflow resume {handle.run_id[:6]}")
    assert len(_rows(events, "resumed")) == 1
    task = session._agent_task
    assert task is not None
    await answer_exhaustion(session, _STOP)
    await task
    assert len(transport.main_requests) > requests


async def test_an_ambiguous_prefix_is_refused_with_its_candidates(session: TUISession) -> None:
    _budget(session, 1)
    notices = _transients(session)

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        return reply("All done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    await answer_exhaustion(session, _STOP)
    await turn
    handle = session._workflow_handle
    assert handle is not None

    other = handle.run_id[:7] + ("0" if handle.run_id[7] != "0" else "1") * (len(handle.run_id) - 7)
    known = session._known_workflow_run_ids
    session._known_workflow_run_ids = lambda: {*known(), other}  # type: ignore[method-assign]

    assert session.route(f"/workflow resume {handle.run_id[:6]}")
    refusal = next(text for text in notices if "more than one run" in text)
    assert handle.run_id in refusal and other in refusal
    assert handle.lifecycle == "paused"


async def test_ctrl_c_stops_the_run_and_saves_it_so_a_message_continues_it(
    session: TUISession,
) -> None:
    """LEAD 1.7: Ctrl+C ends the turn and stops the run; the run is saved, not discarded."""
    hold = asyncio.Event()
    events = _record(session)
    notices = _transients(session)

    async def only_talks(request: ModelRequest, number: int) -> Completion:
        if number == 3:
            await hold.wait()
        return reply("I have finished everything, all done.")

    transport = ScenarioTransport(only_talks, _no_worker)
    attach_phase(session, transport)
    assert session.route("/workflow goal_flow")
    turn = await send(session, "make the thing")
    await until(lambda: len(transport.main_requests) == 3)

    session.handle_interrupt(InterruptAgentCommand(source="ctrl_c", disposition="cancel"))
    await turn

    handle = session._workflow_handle
    assert handle is not None
    # Saved, not discarded: the run is paused with the reason it stopped.
    assert handle.lifecycle == "paused" and handle.pause_reason == "user_cancelled"
    assert handle.stopped and handle.checkpoint_supported
    ref = run_id_ref(handle.run_id)
    assert _rows(events, "stopped") == [
        "goal_flow stopped at Clarify (attempt 3 of 5). "
        f"Send a message to continue, or /workflow resume {ref}."
    ]
    assert _rows(events, "paused") == []
    screen = _screen(events)
    assert "Interrupted" in screen and "Done in" not in screen
    status = _status(session)
    assert "stopped" in status and "paused" not in status
    assert [text for text in notices if "stopped at" in text] == [
        f"⚠ goal_flow stopped at Clarify. /workflow resume {ref} continues it."
    ]

    # A message resumes it.
    turn = await send(session, "go on")
    assert _rows(events, "resumed") == [_RESUME_ROW]
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)


async def test_esc_in_a_plain_turn_keeps_the_draft_and_names_one_key(
    session: TUISession,
) -> None:
    hold = asyncio.Event()

    async def slow(request: ModelRequest, number: int) -> Completion:
        await hold.wait()
        return reply("never")

    transport = ScenarioTransport(slow, _no_worker)
    attach(session, transport)
    session._ctx.command_bus.register(InterruptAgentCommand, session.handle_interrupt)
    turn = await send(session, "a plain question")
    await until(lambda: len(transport.main_requests) == 1)
    composer = session._input_session
    assert composer._mode is InputMode.STREAMING

    for char in "abc":
        await composer._dispatch(Key.CHAR, char)
    hint = Text.from_markup(session._workspace.frame.hint_row(120) or "").plain
    assert "Esc stop" in hint and "Ctrl+C" not in hint and "cancel" not in hint

    await composer._dispatch(Key.ESC, "")
    await asyncio.gather(turn, return_exceptions=True)
    assert composer._buf.text == "abc"
    assert session._ctx.app_state.input.buf() == list("abc")
    assert session._agent_task is None or session._agent_task.done()
