"""UXR-02: a command's one-line feedback reaches the screen, through a real session's context.

``TUISession.dispatch_slash`` builds the :class:`CommandContext` the way the live
session does (``transient_notify`` bound to ``ConversationStore.notify``), so these
tests run real built-in commands against it and assert the signal and the drawn row.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenthicc.commands import build_builtin_registry
from agenthicc.runners.model_switch import ModelChoice
from agenthicc.tui.workspace.live_region import lines_text
from agenthicc.tui.workspace.notice import Notice
from tests.transcript_support import FakeBackend
from tests.unit.test_tui_session_coverage import _make_session

pytestmark = pytest.mark.integration

_EMPTY = "The diagnostics log is empty."


def _session_with(*names: str) -> tuple[object, SimpleNamespace, object, object]:
    """A real TUISession whose command registry holds the built-ins in *names*."""
    session, ctx, workspace, input_session = _make_session()
    builtins = build_builtin_registry()
    for name in names:
        command = builtins.get(name)
        assert command is not None
        ctx.cmd_registry.register(command)
    return session, ctx, workspace, input_session


def _controller_ready(
    session: object, monkeypatch: pytest.MonkeyPatch
) -> list[asyncio.Future[None]]:
    """Give the fake workspace what the transcript controller takes from the real one."""
    workspace = session._workspace  # type: ignore[attr-defined]
    workspace.suspend_for_external_process = lambda: None
    workspace.resume_after_external_process = lambda: None
    workspace.scroll = SimpleNamespace(hold=lambda: None, release=lambda: None)
    started: list[asyncio.Future[None]] = []
    session._tasks = SimpleNamespace(  # type: ignore[attr-defined]
        start=lambda coroutine, name: started.append(asyncio.ensure_future(coroutine))
    )
    monkeypatch.setattr("agenthicc.tui.terminal.backend.get_backend", FakeBackend)
    return started


async def test_logs_with_an_empty_log_is_drawn_and_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    session, ctx, _workspace, _input = _session_with("/logs")
    started = _controller_ready(session, monkeypatch)

    assert session.dispatch_slash("/logs") is True  # type: ignore[attr-defined]
    await asyncio.gather(*started)

    conv = ctx.app_state.conversation
    assert conv.transient_notice() == Notice("info", _EMPTY)
    assert conv.notification() == Notice("info", _EMPTY).plain()
    assert conv.notification() is not None and conv.notification().count(_EMPTY) == 1


@pytest.mark.parametrize(
    ("command", "text"),
    [
        ("/cancel", "No active intent to cancel."),
        ("/dnd", "Do not disturb on"),
        ("/mcp", "No MCP servers are configured or available."),
        ("/ps", "Background terminal management is unavailable."),
        ("/effort low", "Effort low"),
    ],
)
async def test_a_one_line_command_confirmation_is_drawn_once(command: str, text: str) -> None:
    session, ctx, _workspace, _input = _session_with(command.split()[0])
    assert session.dispatch_slash(command) is True  # type: ignore[attr-defined]
    conv = ctx.app_state.conversation
    notice = conv.transient_notice()
    assert notice is not None and notice.title.startswith(text)
    drawn = conv.notification() or ""
    assert drawn == notice.plain()
    assert drawn.count(notice.title) == 1


async def test_model_chosen_during_a_turn_is_drawn_once_by_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``switch_model`` returns its message and no longer draws it as well."""
    session, ctx, _workspace, _input = _make_session()
    session._agent_task = asyncio.create_task(asyncio.Event().wait())  # type: ignore[attr-defined]
    try:
        choice = ModelChoice(provider="anthropic", model="claude-opus-4-8")
        message = session.switch_model(choice)  # type: ignore[attr-defined]
        assert message == "model anthropic/claude-opus-4-8 after this turn"
        assert ctx.app_state.conversation.notification() is None  # the caller says it
        from agenthicc.commands.builtins import _switch_to
        from agenthicc.commands import CommandContext

        command_ctx = CommandContext(
            text="/model x",
            args="x",
            model=ctx.model_label,
            console=ctx.console,
            config=ctx.cfg,
            switch_model=session.switch_model,  # type: ignore[attr-defined]
            transient_notify=ctx.app_state.conversation.notify,
        )
        _switch_to(command_ctx, choice, save=False)
        drawn = ctx.app_state.conversation.notification() or ""
        assert drawn.count("after this turn") == 1
    finally:
        session._agent_task.cancel()  # type: ignore[attr-defined]
        await asyncio.gather(session._agent_task, return_exceptions=True)  # type: ignore[attr-defined]


def test_the_workspace_draws_what_the_command_said(tmp_path: Path) -> None:
    from io import StringIO

    from rich.console import Console

    from agenthicc.tui.workspace.workspace import Workspace

    session, ctx, _workspace, _input = _session_with("/cancel")
    session.dispatch_slash("/cancel")  # type: ignore[attr-defined]
    ctx.app_state.conversation.model_name.set("test/model")
    console = Console(file=StringIO(), width=100, height=30, color_system=None)
    rows = lines_text(Workspace(ctx.app_state, console)._build_lines())
    assert any("No active intent to cancel." in row for row in rows)
