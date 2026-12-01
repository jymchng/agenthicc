"""UXR-02: a command's notice is drawn, announced once and logged; the exit hint lapses.

The stacked ``notification`` channel (``notify_transient``) is correct behaviour and
is covered by its own tests. These tests cover what ``ConversationStore.notify`` adds
to it: the notice reaches the screen through that one channel, is spoken once, is
written to the diagnostics log, is held behind a dialog, and the Ctrl+C exit hint
does not stay armed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from agenthicc.commands import CommandContext
from agenthicc.config import AgenthiccConfig
from agenthicc.tools.approval import ApprovalRequest
from agenthicc.tui import diagnostics
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import NOTIFICATION_LINE_S, AppState
from agenthicc.tui.input import unified_session as unified
from agenthicc.tui.input.capabilities import _EXIT
from agenthicc.tui.input.unified_session import EXIT_HINT, UnifiedInputSession
from agenthicc.tui.runtime.commands import CommandBus
from agenthicc.tui.workspace.announcer import Announcer
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from agenthicc.tui.workspace.live_region import lines_text
from agenthicc.tui.workspace.notice import SEVERITIES, Notice, Severity
from agenthicc.tui.workspace.workspace import Workspace

pytestmark = pytest.mark.unit

_TEXT = "The diagnostics log is empty."


def _approval() -> ApprovalRequest:
    return ApprovalRequest(
        tool_name="run_bash",
        tool_use_id="t1",
        tool_input={"command": "ls"},
        capabilities=frozenset(),
        event=asyncio.Event(),
    )


# ── FR-1: notify draws through the stacked channel ───────────────────────────


def test_notify_draws_one_stacked_line_and_sets_the_announcer_signal() -> None:
    state = AppState.create()
    notice = state.conversation.notify("info", _TEXT)
    assert state.conversation.transient_notice() == notice == Notice("info", _TEXT)
    assert state.conversation.notification() == notice.plain()


@pytest.mark.parametrize("severity", SEVERITIES)
def test_the_drawn_line_carries_the_severity_glyph(severity: Severity) -> None:
    state = AppState.create()
    notice = state.conversation.notify(severity, "Saved")
    drawn = state.conversation.notification()
    assert drawn == f"{notice.marker()} Saved"
    assert notice.marker().strip()  # a glyph, never colour alone


def test_a_notice_stacks_with_other_transient_lines() -> None:
    state = AppState.create()
    state.conversation.notify_transient("⚡ Workflow → code_plan")
    state.conversation.notify("success", "Do not disturb on")
    assert state.conversation.notification() == (
        f"⚡ Workflow → code_plan\n{Notice('success', 'Do not disturb on').plain()}"
    )


async def test_the_line_leaves_by_the_channels_own_timer() -> None:
    state = AppState.create()
    state.conversation.notify("info", "Copied", duration=0.05)
    assert state.conversation.notification() is not None
    await asyncio.sleep(0.2)
    assert state.conversation.notification() is None


async def test_the_default_line_lasts_as_long_as_a_notify_transient_line() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.notify("info", "Copied")
    conv.notify_transient("Other")
    loop = asyncio.get_running_loop()
    drawn, other = (entry.handle for entry in conv._notification_lines)
    assert drawn is not None and other is not None
    assert NOTIFICATION_LINE_S == 2.0
    assert abs((drawn.when() - loop.time()) - (other.when() - loop.time())) < 0.2
    assert NOTIFICATION_LINE_S - 0.5 < drawn.when() - loop.time() <= NOTIFICATION_LINE_S


def test_the_live_block_draws_the_notice_under_the_status_row() -> None:
    state = AppState.create()
    state.conversation.model_name.set("anthropic/claude-opus-4-8")
    console = Console(file=StringIO(), width=100, height=30, color_system=None)
    workspace = Workspace(state, console)
    assert not any(_TEXT in row for row in lines_text(workspace._build_lines()))
    state.conversation.notify("info", _TEXT)
    rows = lines_text(workspace._build_lines())
    status = next(index for index, row in enumerate(rows) if "Idle" in row)
    assert rows[status + 1].strip() == Notice("info", _TEXT).plain()


def test_a_command_notice_is_drawn_once_not_twice() -> None:
    """Regression: one notice raised once is one drawn line, wherever it enters."""
    state = AppState.create()
    context = CommandContext(
        text="/cancel",
        args="",
        model="test/model",
        console=Console(file=StringIO(), width=80),
        config=AgenthiccConfig(),
        transient_notify=state.conversation.notify,
    )
    context.notify("info", "No active intent to cancel.")
    drawn = state.conversation.notification() or ""
    assert drawn.count("No active intent to cancel.") == 1
    assert len(state.conversation._notification_lines) == 1
    # The same text raised again is a second event, drawn as a second line.
    context.notify("info", "No active intent to cancel.")
    assert (state.conversation.notification() or "").count("No active intent to cancel.") == 2


# ── FR-2: the announcer speaks a notice once ─────────────────────────────────


def test_a_notice_is_spoken_once_not_again_from_the_stacked_line() -> None:
    state = AppState.create()
    console = Console(file=StringIO(), width=80, color_system=None)
    appender = ScrollBufferAppender(state, console)
    spoken: list[str] = []
    appender._queue_event = lambda event: spoken.append(str(event.payload["text"]))  # type: ignore[method-assign]
    announcer = Announcer(state, appender)
    announcer.start()
    spoken.clear()  # the status line says "Idle." as the announcer starts
    try:
        state.conversation.notify("info", _TEXT)
        state.conversation.notify_transient("A plain transient line")
        state.conversation.notify("error", "Copy failed")
    finally:
        announcer.stop()
    assert spoken == [f"Note: {_TEXT}", "A plain transient line", "Error: Copy failed"]


def test_the_stack_text_to_announce_leaves_out_notice_lines_only() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.notify_transient("first")
    conv.notify("info", "second")
    conv.notification.set(f"{conv.notification()}\nthird")
    assert conv.notification_to_announce() == "first\nthird"


# ── FR-4: every notice is written to the diagnostics log ─────────────────────


@pytest.fixture
def log_sink(tmp_path: Path) -> Iterator[tuple[diagnostics.DiagnosticsLog, list[bool]]]:
    first_writes: list[bool] = []
    sink = diagnostics.DiagnosticsLog(tmp_path / "session.log", lambda: first_writes.append(True))
    diagnostics.install_stderr_sink(sink)
    try:
        yield sink, first_writes
    finally:
        diagnostics.uninstall_stderr_sink()


def test_every_notice_is_an_info_line_in_the_diagnostics_log(
    log_sink: tuple[diagnostics.DiagnosticsLog, list[bool]],
) -> None:
    sink, first_writes = log_sink
    state = AppState.create()
    state.conversation.notify("info", _TEXT)
    state.conversation.notify("warning", "Two\nlines")
    text = sink.path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 2
    assert lines[0].endswith(f"INFO notice[info] {_TEXT}")
    assert lines[1].endswith("INFO notice[warning] Two lines")
    # A recorded notice is not a stray write: it raises no "see /logs" notice.
    assert first_writes == []


def test_the_first_write_notice_is_not_recorded_in_the_log_it_points_to(
    log_sink: tuple[diagnostics.DiagnosticsLog, list[bool]],
) -> None:
    sink, _ = log_sink
    AppState.create().conversation.notify("info", diagnostics.DIAGNOSTICS_NOTICE)
    assert not sink.path.exists() or sink.path.read_text(encoding="utf-8") == ""


def test_a_notice_without_a_diagnostics_log_is_only_drawn() -> None:
    assert diagnostics.stderr_sink() is None
    state = AppState.create()
    state.conversation.notify("info", _TEXT)
    assert state.conversation.notification() is not None


# ── FR-5: a notice is held while a dialog owns the screen ────────────────────


def test_a_notice_raised_during_an_approval_is_drawn_when_it_closes() -> None:
    state = AppState.create()
    state.pending_approval.set(_approval())
    notice = state.conversation.notify("info", "Copied")
    assert state.conversation.notification() is None  # held
    assert state.conversation.transient_notice() == notice  # announced at once
    state.pending_approval.set(None)
    assert state.conversation.notification() == notice.plain()


def test_a_notice_raised_while_an_overlay_is_open_is_drawn_when_it_closes() -> None:
    state = AppState.create()
    state.modal_open.set(True)
    state.conversation.notify("success", "Saved")
    assert state.conversation.notification() is None
    state.modal_open.set(False)
    assert state.conversation.notification() == Notice("success", "Saved").plain()


def test_a_dialog_still_open_keeps_holding_when_another_dialog_closes() -> None:
    state = AppState.create()
    state.modal_open.set(True)
    state.pending_approval.set(_approval())
    state.conversation.notify("info", "Copied")
    state.modal_open.set(False)
    assert state.conversation.notification() is None
    state.pending_approval.set(None)
    assert state.conversation.notification() is not None


def test_an_error_is_drawn_at_once_even_during_a_dialog() -> None:
    state = AppState.create()
    state.pending_approval.set(_approval())
    state.conversation.notify("info", "Copied")
    error = state.conversation.notify("error", "Copy failed")
    assert state.conversation.notification() == error.plain()
    state.pending_approval.set(None)
    assert (state.conversation.notification() or "").splitlines() == [
        error.plain(),
        Notice("info", "Copied").plain(),
    ]


async def test_a_held_notice_gets_its_normal_timer_when_the_dialog_closes() -> None:
    state = AppState.create()
    state.pending_approval.set(_approval())
    state.conversation.notify("info", "Copied")
    await asyncio.sleep(0.05)
    state.pending_approval.set(None)
    (entry,) = state.conversation._notification_lines
    assert entry.handle is not None
    remaining = entry.handle.when() - asyncio.get_running_loop().time()
    assert NOTIFICATION_LINE_S - 0.5 < remaining <= NOTIFICATION_LINE_S


def test_held_notices_are_bounded() -> None:
    state = AppState.create()
    state.modal_open.set(True)
    for index in range(20):
        state.conversation.notify("info", f"n{index}")
    state.modal_open.set(False)
    lines = (state.conversation.notification() or "").splitlines()
    assert len(lines) == 8 and lines[-1].endswith("n19")


# ── FR-3: the exit hint lapses with its arming ───────────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _session() -> tuple[UnifiedInputSession, AppState, _Clock]:
    state = AppState.create()
    session = UnifiedInputSession(state, CommandBus())
    clock = _Clock()
    session._clock = clock
    return session, state, clock


async def test_the_first_ctrl_c_arms_the_exit_and_shows_the_hint() -> None:
    session, state, _ = _session()
    assert await session._dispatch(Key.CTRL_C, "") is None
    assert session.exit_armed()
    assert state.conversation.notification() == EXIT_HINT == "Press Ctrl+C again to exit."


async def test_a_second_ctrl_c_inside_three_seconds_exits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    session, state, clock = _session()
    await session._dispatch(Key.CTRL_C, "")
    clock.now += 2.9
    assert await session._dispatch(Key.CTRL_C, "") is _EXIT
    assert state.conversation.notification() is None
    assert not session.exit_armed()


async def test_a_second_ctrl_c_after_three_seconds_only_rearms() -> None:
    session, state, clock = _session()
    await session._dispatch(Key.CTRL_C, "")
    clock.now += 4.0
    assert not session.exit_armed()
    assert await session._dispatch(Key.CTRL_C, "") is None
    assert session.exit_armed()
    clock.now += 1.0
    assert await session._dispatch(Key.CTRL_C, "") is _EXIT


async def test_the_hint_is_gone_when_the_arming_lapses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unified, "EXIT_ARM_S", 0.05)
    state = AppState.create()
    session = UnifiedInputSession(state, CommandBus())
    await session._dispatch(Key.CTRL_C, "")
    assert state.conversation.notification() == EXIT_HINT
    await asyncio.sleep(0.2)
    assert state.conversation.notification() is None


async def test_the_hint_lapse_leaves_other_notices_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unified, "EXIT_ARM_S", 0.05)
    state = AppState.create()
    session = UnifiedInputSession(state, CommandBus())
    await session._dispatch(Key.CTRL_C, "")
    state.conversation.notify("info", "Copied", duration=5.0)
    await asyncio.sleep(0.2)
    assert state.conversation.notification() == Notice("info", "Copied").plain()


async def test_any_other_key_disarms_and_clears_the_hint() -> None:
    session, state, _ = _session()
    await session._dispatch(Key.CTRL_C, "")
    await session._dispatch(Key.CHAR, "x")
    assert not session.exit_armed()
    assert state.conversation.notification() is None
    assert await session._dispatch(Key.CTRL_C, "") is None  # armed afresh, not exiting


async def test_a_ctrl_c_clears_the_draft_only_when_it_arms() -> None:
    session, state, _ = _session()
    for ch in "draft":
        await session._dispatch(Key.CHAR, ch)
    await session._dispatch(Key.CTRL_C, "")
    assert state.input.buf() == []
