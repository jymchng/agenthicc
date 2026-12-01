"""Integration coverage for PRD-143 command routing during a slow run."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agenthicc.commands import build_builtin_registry
from agenthicc.runners import tui_session as tui_session_module
from agenthicc.runners.tui_session import TUISession
from agenthicc.tui.runtime.commands import SendMessageCommand

from tests.unit.test_tui_session_coverage import _make_session

if TYPE_CHECKING:
    from agenthicc.runners.session_context import SessionContext

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_slow_agent_run_accepts_usage_immediately_then_releases_fifo_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, ctx, _workspace, _input = _make_session()
    usage = build_builtin_registry().get("/usage")
    assert usage is not None
    ctx.cmd_registry.register(usage)

    bus = ctx.command_bus
    bus.register(SendMessageCommand, session.handle_send)
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def fake_agent_turn(text: str, *args: object, **kwargs: object) -> None:
        del args, kwargs
        calls.append(text)
        if text == "first request":
            started.set()
            await release.wait()

    monkeypatch.setattr(tui_session_module, "_run_agent_turn", fake_agent_turn)
    monkeypatch.setattr("agenthicc.runners.session_tools.session_tools", lambda *args, **kwargs: [])

    await bus.dispatch_async(SendMessageCommand(text="first request"))
    first_task = session._agent_task
    assert first_task is not None
    await asyncio.wait_for(started.wait(), timeout=1)

    ctx.app_state.conversation.set_tokens(10, 4, 0.12)
    await bus.dispatch_async(SendMessageCommand(text="/usage"))
    await bus.dispatch_async(SendMessageCommand(text="second request"))

    assert (
        "Usage: input=10 output=4 total=14 cost=$0.1200 state=running" in ctx.console.export_text()
    )
    assert session._msg_queue.texts() == ["second request"]
    assert calls == ["first request"]

    release.set()
    await first_task
    second_task = session._agent_task
    if second_task is not None:
        await second_task

    assert calls == ["first request", "second request"]
    assert session._msg_queue.texts() == []


async def _start_slow_run(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TUISession, SessionContext, asyncio.Event, asyncio.Task[None]]:
    """A session whose first turn blocks until the returned event is set."""
    session, ctx, _workspace, _input = _make_session()
    assert isinstance(session, TUISession)
    effort = build_builtin_registry().get("/effort")
    assert effort is not None
    ctx.cmd_registry.register(effort)
    ctx.command_bus.register(SendMessageCommand, session.handle_send)
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_agent_turn(text: str, *args: object, **kwargs: object) -> None:
        del args, kwargs
        if text == "first request":
            started.set()
            await release.wait()

    monkeypatch.setattr(tui_session_module, "_run_agent_turn", fake_agent_turn)
    monkeypatch.setattr("agenthicc.runners.session_tools.session_tools", lambda *args, **kwargs: [])
    await ctx.command_bus.dispatch_async(SendMessageCommand(text="first request"))
    task = session._agent_task
    assert task is not None
    await asyncio.wait_for(started.wait(), timeout=1)
    return session, ctx, release, task


async def _finish(session: TUISession, release: asyncio.Event, task: asyncio.Task[None]) -> None:
    release.set()
    await task
    follow_up = session._agent_task
    if follow_up is not None and follow_up is not task:
        await follow_up


@pytest.mark.asyncio
async def test_effort_change_during_a_slow_run_runs_now_and_is_not_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, ctx, release, task = await _start_slow_run(monkeypatch)
    conversation = ctx.app_state.conversation
    assert ctx.cfg.execution.effort == ""

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort max"))

    # Nothing waits behind the run, and the turn is still going.
    assert session._msg_queue.texts() == []
    assert not task.done()
    assert ctx.cfg.execution.effort == "max"
    assert ctx.effort.session == "max"
    assert conversation.effort() == "max"
    assert session._live_effort() == "max"
    notice = conversation.transient_notice()
    assert notice is not None
    assert "max (from session) applies from the next provider request" in notice.title

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort custom Ultra.2"))
    assert session._msg_queue.texts() == []
    assert conversation.effort() == "custom:Ultra.2"
    assert session._live_effort() == "custom:Ultra.2"

    await _finish(session, release, task)


@pytest.mark.asyncio
async def test_effort_save_during_a_slow_run_stays_queued_and_writes_nothing_yet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    saved: list[str] = []
    monkeypatch.setattr(
        "agenthicc.tui.preferences.save_config_value",
        lambda section, key, value: saved.append(f"{section}.{key}={value}") or tmp_path,
    )
    session, ctx, release, task = await _start_slow_run(monkeypatch)
    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort high"))

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort save"))

    assert session._msg_queue.texts() == ["/effort save"]
    assert saved == []

    await _finish(session, release, task)
    assert saved == ["execution.effort=high"]
    assert session._msg_queue.texts() == []


@pytest.mark.asyncio
async def test_effort_unsupported_on_the_chatgpt_plan_is_refused_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, ctx, release, task = await _start_slow_run(monkeypatch)
    ctx.cfg.execution.provider = "chatgpt"
    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort high"))

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort minimal"))

    assert session._msg_queue.texts() == []
    assert "do not support reasoning effort minimal" in ctx.console.export_text()
    # The value in force is untouched: never coerced to another rung.
    assert ctx.effort.session == "high"
    assert ctx.cfg.execution.effort == "high"
    assert ctx.app_state.conversation.effort() == "high"
    assert session._live_effort() == "high"

    await _finish(session, release, task)


@pytest.mark.asyncio
async def test_effort_flag_still_outranks_a_change_made_during_a_slow_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, ctx, release, task = await _start_slow_run(monkeypatch)
    ctx.effort.flag = "low"
    ctx.cfg.execution.effort = "low"
    ctx.app_state.conversation.effort.set("low")

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="/effort max"))

    assert session._msg_queue.texts() == []
    assert "--effort low wins until restart" in ctx.console.export_text()
    assert ctx.effort.session == "max"  # recorded
    assert ctx.cfg.execution.effort == "low"  # but the flag is what the turn sends
    assert ctx.app_state.conversation.effort() == "low"
    assert session._live_effort() == "low"

    await _finish(session, release, task)


@pytest.mark.asyncio
async def test_the_session_hands_its_live_effort_to_direct_and_workflow_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, ctx, _workspace, _input = _make_session()
    assert isinstance(session, TUISession)
    ctx.command_bus.register(SendMessageCommand, session.handle_send)
    seen: list[object] = []

    async def fake_agent_turn(text: str, *args: object, **kwargs: object) -> None:
        del text, args
        seen.append(kwargs.get("live_effort"))

    monkeypatch.setattr(tui_session_module, "_run_agent_turn", fake_agent_turn)
    monkeypatch.setattr("agenthicc.runners.session_tools.session_tools", lambda *args, **kwargs: [])

    await ctx.command_bus.dispatch_async(SendMessageCommand(text="hello"))
    task = session._agent_task
    assert task is not None
    await task

    (direct,) = seen
    assert callable(direct)
    live_for_workflows = session._wf_config_base.live_effort
    assert live_for_workflows is not None
    ctx.effort.session = "high"
    # Both read the session's effective effort at the moment a request is sent.
    assert direct() == "high"
    assert live_for_workflows() == "high"
