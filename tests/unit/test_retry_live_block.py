"""PRD-277 on a terminal: the live block's one retry line, and the row it leaves.

A real :class:`Workspace` draws into a pyte screen. The retry events are the
ones the agent turn records; nothing is printed for them while the episode
runs, and one line of the live block changes in place.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agenthicc.config import UISettings
from agenthicc.tui.conversation_store import AppState, ConversationStore
from agenthicc.tui.retry_episode import RetryCause, step_retry_text
from agenthicc.tui.workspace.workspace import Workspace
from tests.transcript_support import FakeTerminal, use_sessions_dir
from tests.tui_frames import settle_frames, settle_startup

pytestmark = pytest.mark.unit


@pytest.fixture
def sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "sessions"
    use_sessions_dir(monkeypatch, root)
    yield root


def _rig(ui: UISettings | None = None) -> tuple[AppState, Workspace, FakeTerminal]:
    state = AppState.create()
    state.conversation.session_id.set("s")
    if ui is not None:
        state.ui.set(ui)
    terminal = FakeTerminal(110, 30)
    return state, Workspace(state, terminal.console), terminal


def _retry(conversation: ConversationStore, attempt: int, delay: float = 72.0) -> None:
    """One transport retry, as ``AgentTurnRunner._emit_retry`` records it."""
    conversation.begin_retry(
        attempt, 10, delay, cause=RetryCause.RATE_LIMITED, provider="openai", status_code=429
    )
    conversation.append_event(
        "network_retry",
        {
            "attempt": attempt,
            "max_retries": 10,
            "delay_s": delay,
            "reason": "Rate limit reached",
            "detail": "",
            "status_code": 429,
        },
    )


def _step_retry(conversation: ConversationStore, number: int, attempt: int) -> None:
    """A quick retry inside the try that follows transport retry *attempt* (so try attempt + 1)."""
    conversation.begin_step_retry(
        4.0, attempt=attempt + 1, max_retries=10, cause=RetryCause.UNKNOWN, provider="openai"
    )
    conversation.append_event("system", {"text": step_retry_text(number, 10)})


async def _drawn(workspace: Workspace) -> None:
    await asyncio.sleep(0)  # the appender's batch
    await settle_frames(workspace)


def _pass(conversation: ConversationStore, seconds: float) -> None:
    """Let *seconds* of the scheduled wait go by, then tick as the session does.

    The deadline moves instead of the clock: the frame scheduler reads the
    same monotonic clock and must keep running.
    """
    deadline = conversation._retry_deadline
    if deadline is not None:
        conversation._retry_deadline = deadline - seconds
    conversation.tick()


def _retry_rows(terminal: FakeTerminal) -> list[str]:
    return [row for row in terminal.screen() if "Rate limited" in row]


async def test_an_episode_is_one_line_that_updates_and_then_one_row(sessions: Path) -> None:
    """AC 2: while the episode is live the transcript does not grow."""
    state, workspace, terminal = _rig()
    conversation = state.conversation
    workspace.start()
    try:
        await settle_startup(workspace)
        conversation.append_event("user_message", {"text": "summarise the design"})
        conversation.begin_turn("assistant (gpt)", "t1")
        await _drawn(workspace)
        quiet = [row for row in terminal.screen() if row.strip()]

        seen: list[str] = []
        for attempt in range(1, 8):
            _retry(conversation, attempt)
            for number in (1, 2):
                _step_retry(conversation, number, attempt)
            await _drawn(workspace)
            rows = _retry_rows(terminal)
            assert len(rows) == 1, rows
            seen.append(rows[0].strip())
            text = terminal.text()
            assert "Provider step failed" not in text and "Network issue" not in text
        # The rig is narrow: the stop hint is the first part the line gives up.
        assert seen[0] == (
            "⟳ Rate limited by openai (HTTP 429) · attempt 2 of 10 (2 quick retries) "
            "· next try in 4s · no time limit"
        )
        assert [row.split(" · ")[1].split(" (")[0] for row in seen] == [
            f"attempt {attempt + 1} of 10" for attempt in range(1, 8)
        ]
        # Nothing was added above the live block: only its one row is new.
        live = [row for row in terminal.screen() if row.strip()]
        assert len(live) == len(quiet) + 1
        assert "Retrying" in terminal.text()

        # The provider answers: the line comes down and one row is left.
        conversation.end_retry()
        conversation.append_event("text", {"text": "Here is the summary."})
        conversation.close_turn()
        await _drawn(workspace)
        rows = _retry_rows(terminal)
        assert len(rows) == 1
        assert rows[0].startswith(" ⟳ Rate limited by openai · recovered after 7 retries (")
        text = terminal.text()
        assert "attempt 7 of 10" not in text and "Retrying" not in text
        assert text.index("recovered after 7 retries") < text.index("Here is the summary.")
    finally:
        workspace.stop()


async def test_the_countdown_moves_the_one_line_and_nothing_else(sessions: Path) -> None:
    state, workspace, terminal = _rig()
    conversation = state.conversation
    workspace.start()
    try:
        await settle_startup(workspace)
        conversation.begin_turn("assistant (gpt)", "t1")
        _retry(conversation, 7, delay=72.0)
        await _drawn(workspace)
        assert _retry_rows(terminal)[0].endswith(
            "attempt 7 of 10 · next try in 1m 12s · no time limit · Esc stops"
        )
        _pass(conversation, 61.0)
        await _drawn(workspace)
        assert _retry_rows(terminal)[0].endswith(
            "attempt 7 of 10 · next try in 11s · no time limit · Esc stops"
        )
        _pass(conversation, 30.0)
        await _drawn(workspace)
        rows = _retry_rows(terminal)
        assert len(rows) == 1 and rows[0].endswith(
            "attempt 7 of 10 · trying now · no time limit · Esc stops"
        )
        assert not rows[0].lstrip().startswith("⟳")  # the ring turns while the request is out
    finally:
        workspace.stop()


async def test_with_reduced_motion_nothing_is_written_between_attempts(sessions: Path) -> None:
    """AC 8: the line changes with the attempt, and only then."""
    state, workspace, terminal = _rig(replace(UISettings(), reduced_motion=True))
    conversation = state.conversation
    workspace.start()
    try:
        await settle_startup(workspace)
        conversation.begin_turn("assistant (gpt)", "t1")
        _retry(conversation, 1, delay=72.0)
        await _drawn(workspace)
        first = _retry_rows(terminal)
        assert len(first) == 1
        assert "attempt 1 of 10 · next try at " in first[0] and "next try in" not in first[0]
        written = len(terminal.raw)
        for step in range(1, 4):
            _pass(conversation, 20.0)
            _step_retry(conversation, step, 0)
            await _drawn(workspace)
        _pass(conversation, 60.0)
        await _drawn(workspace)
        # The countdown, the request going out and three quick retries wrote nothing.
        assert len(terminal.raw) == written
        _retry(conversation, 2, delay=72.0)
        await _drawn(workspace)
        second = _retry_rows(terminal)
        assert len(second) == 1 and "attempt 2 of 10 · next try at " in second[0]
        assert len(terminal.raw) > written
    finally:
        workspace.stop()


async def test_stopping_the_turn_leaves_the_stopped_by_you_row(sessions: Path) -> None:
    """AC 9: Esc during a wait."""
    state, workspace, terminal = _rig()
    conversation = state.conversation
    workspace.start()
    try:
        await settle_startup(workspace)
        conversation.begin_turn("assistant (gpt)", "t1")
        for attempt in range(1, 5):
            _retry(conversation, attempt)
        await _drawn(workspace)
        # What the session does on Esc: flush the scrollback, then cancel the turn.
        workspace.flush_scroll()
        assert len(_retry_rows(terminal)) == 1
        conversation.close_turn(interrupted=True)
        await _drawn(workspace)
        rows = _retry_rows(terminal)
        assert rows == [" ⟳ Rate limited by openai · stopped by you after 4 retries"]
        assert "attempt 4 of 10" not in terminal.text()
    finally:
        workspace.stop()
