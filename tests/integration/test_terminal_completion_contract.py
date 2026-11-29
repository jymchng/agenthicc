"""PRD-270: a backgrounded command is announced, and its receipt says so.

A real ``TUISession``, real subprocesses and a scripted model.  The model never
calls ``wait_terminal``; every request it is sent is recorded, so each test
asserts on what the provider actually received.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator

import pytest
from lauren_ai._transport import Completion, ToolCall

from agenthicc.background.terminals import (
    TerminalManager,
    reset_current_terminal_manager,
    set_current_terminal_manager,
)
from agenthicc.runners.tui_session import TUISession
from tests.e2e.self_extension.harness import ModelRequest, reply, tool_call
from tests.integration.test_workflow_phase_subagents import attach_phase, select_generate
from tests.subagent_sessions import ScenarioTransport, attach, send, until
from tests.subagent_sessions import session as session

pytestmark = pytest.mark.integration

PY = sys.executable
NOTICE = "Background terminal "


@pytest.fixture(autouse=True)
def bound_manager(session: TUISession) -> Iterator[TerminalManager]:
    """Bind the session's manager as the interactive run loop does."""
    manager = session._ctx.terminal_manager
    token = set_current_terminal_manager(manager)
    try:
        yield manager
    finally:
        reset_current_terminal_manager(token)


async def no_worker(request: ModelRequest) -> Completion:
    pytest.fail(f"Unexpected worker request for {request.model}")


def background(code: str, *, use_id: str = "bg", label: str = "build") -> Completion:
    return tool_call(
        "run_command",
        {"argv": [PY, "-c", code], "background": True, "label": label},
        use_id=use_id,
    )


def foreground(code: str, *, use_id: str) -> Completion:
    return tool_call("run_command", {"argv": [PY, "-c", code], "timeout": 30}, use_id=use_id)


def receipt(request: ModelRequest, use_id: str) -> dict[str, object]:
    """The tool result the model was sent for *use_id*."""
    for message in request.messages:
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") == "tool_result" and block.get("tool_use_id") == use_id:
                loaded = json.loads(block["content"])
                assert isinstance(loaded, dict)
                return loaded
    raise AssertionError(f"no tool result for {use_id}")


def notices(request: ModelRequest) -> list[str]:
    return [
        message["content"]
        for message in request.messages
        if message["role"] == "user"
        and isinstance(message["content"], str)
        and message["content"].startswith(NOTICE)
    ]


def tools_called(transport: ScenarioTransport) -> set[str]:
    names: set[str] = set()
    for request in transport.main_requests:
        for message in request.messages:
            content = message["content"]
            if message["role"] == "assistant" and isinstance(content, list):
                names |= {
                    str(block["name"]) for block in content if block.get("type") == "tool_use"
                }
    return names


async def test_the_notice_follows_the_next_tool_result_and_the_receipt_promised_it(
    session: TUISession,
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return background("print('fast done')")
        if number == 2:
            return foreground("import time; time.sleep(0.6)", use_id="other-work")
        return reply("done")

    transport = ScenarioTransport(main, no_worker)
    attach(session, transport)
    await (await send(session, "build in the background, then do other work"))

    started = receipt(transport.main_requests[1], "bg")
    assert started["completion_notice"] is True
    message = str(started["message"])
    assert "You will be notified automatically" in message
    assert "Do not call wait_terminal" in message
    terminal_id = str(started["terminal_id"])

    assert notices(transport.main_requests[1]) == []
    (notice,) = notices(transport.main_requests[2])
    assert notice.startswith(f"{NOTICE}{terminal_id} (build) exited successfully")
    assert "fast done" in notice
    assert tools_called(transport) == {"run_command"}


async def test_an_agent_that_ends_its_turn_is_woken_when_the_command_ends(
    session: TUISession, bound_manager: TerminalManager
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return background("import time; time.sleep(0.4); print('built ok')")
        if number == 2:
            return reply("Started the build.")
        return reply("The build passed.")

    transport = ScenarioTransport(main, no_worker)
    attach(session, transport)
    await (await send(session, "build it in the background"))
    assert len(transport.main_requests) == 2

    await until(lambda: len(transport.main_requests) == 3)

    (notice,) = notices(transport.main_requests[2])
    assert "built ok" in notice and "exited successfully" in notice
    await until(lambda: bound_manager.unannounced_finished() == [])
    assert tools_called(transport) == {"run_command"}


async def test_a_command_the_user_moves_with_ctrl_b_is_announced_and_its_receipt_says_so(
    session: TUISession, bound_manager: TerminalManager
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return foreground("import time; time.sleep(1.0); print('long done')", use_id="fg")
        if number == 2:
            return reply("It is running in the background.")
        return reply("It finished.")

    transport = ScenarioTransport(main, no_worker)
    attach(session, transport)
    task = await send(session, "run the long command")
    await until(lambda: bool(bound_manager.foreground_commands()))
    assert bound_manager.request_background_foreground() == 1  # what Ctrl+B does
    await task

    moved = receipt(transport.main_requests[1], "fg")
    assert moved["backgrounded"] is True and moved["completion_notice"] is True
    message = str(moved["message"])
    assert message.startswith("The user moved this command to the background")
    assert "Use wait_terminal" not in message
    assert "You will be notified automatically" in message

    await until(lambda: len(transport.main_requests) == 3)
    (notice,) = notices(transport.main_requests[2])
    assert notice.startswith(f"{NOTICE}{moved['terminal_id']} ")
    assert "long done" in notice
    assert tools_called(transport) == {"run_command"}


async def test_a_workflow_phase_is_told_at_its_next_tool_boundary(
    session: TUISession, bound_manager: TerminalManager
) -> None:
    async def main(request: ModelRequest, number: int) -> Completion:
        if number == 1:
            return background("print('phase build done')")
        if number == 2:
            return foreground("import time; time.sleep(0.6)", use_id="other-work")
        if number == 3:
            return Completion(
                content="",
                tool_calls=[
                    ToolCall(
                        tool_use_id="finish", name="mark_execute_complete", input={"summary": "ok"}
                    )
                ],
                stop_reason="tool_use",
                model="scripted",
                input_tokens=1,
                output_tokens=1,
            )
        return reply("after the phase")

    transport = ScenarioTransport(main, no_worker)
    attach_phase(session, transport)
    select_generate(session)
    await (await send(session, "generate"))

    started = receipt(transport.main_requests[1], "bg")
    assert started["completion_notice"] is True
    (notice,) = notices(transport.main_requests[2])
    assert notice.startswith(f"{NOTICE}{started['terminal_id']} (build) exited successfully")
    assert "phase build done" in notice
    # Announced once: neither the phase source nor the session source holds it now.
    assert bound_manager.unannounced_finished() == []
    source = session._install_subagent_notices()
    assert source is not None and source.claim() == ()
    assert sum(len(notices(request)) for request in transport.main_requests[2:3]) == 1
