"""E2E: UXR-03 — the answer on a real screen while the model writes it.

A scripted transport streams delayed deltas through the real agent-turn runner
into the real store, appender and live block (``Workspace``); a ``pyte`` screen
turns what the console wrote back into what the user would see. The clock is
real and the pauses short: the throttle and the two-second ``Writing`` window
are unit-tested with a clock the test moves, and the generous bounds here keep
a loaded host from failing the ordering these tests are about.

Criteria 1, 3 (the screen, the log, ``/history`` and a resume) and 6.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable

import pyte
import pytest

from agenthicc.config import UISettings
from agenthicc.kernel import AppState, EventProcessor, SecurityPolicy, SystemSettings
from agenthicc.tui.conversation_store import AppState as TUIAppState
from agenthicc.tui.conversation_store import ConversationEvent
from agenthicc.tui.runtime.mode_manager import build_default_registry
from agenthicc.tui.runtime.session_log import SessionEventLog
from agenthicc.tui.workspace import Workspace
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from agenthicc.tui.workspace.live_region import lines_text
from tests.e2e.test_transcript_view_e2e import _Rig
from tests.streaming_support import (
    ScriptedStreamTransport,
    paragraph,
    paragraphs,
    run_streaming_turn,
)
from tests.transcript_support import FakeTerminal, use_sessions_dir

pytestmark = pytest.mark.e2e

_SESSION = "s-streaming"


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    use_sessions_dir(monkeypatch, root)
    return root


@pytest.fixture
async def processor(tmp_path):
    kernel_state = AppState.create(
        settings=SystemSettings(
            event_log_path=str(tmp_path / "ev.jsonl"),
            snapshot_path=str(tmp_path / "snap.json"),
        ),
        policy=SecurityPolicy(),
    )
    proc = EventProcessor(initial_state=kernel_state, persist=False)
    task = asyncio.create_task(proc.run())
    yield proc
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _screen_text(terminal: FakeTerminal) -> str:
    """The screen the user sees, with the line discipline of a real terminal: a newline
    returns the carriage too (``pyte`` does not, unless told, and Rich pads a Markdown
    line to the console's full width)."""
    screen = pyte.Screen(terminal.width, terminal.height)
    screen.set_mode(pyte.modes.LNM)
    pyte.Stream(screen).feed(terminal.raw)
    return "\n".join(line.rstrip() for line in screen.display)


class _Live:
    """A started workspace on a tall pyte screen, with the session log recording."""

    def __init__(self, *, ui: UISettings | None = None) -> None:
        self.state = TUIAppState.create()
        yolo = build_default_registry().get("Yolo")
        if yolo is not None:
            self.state.active_mode.set(yolo)
        if ui is not None:
            self.state.ui.set(ui)
        self.state.conversation.session_id.set(_SESSION)
        self.state.conversation.model_name.set("anthropic/claude-opus-4-8")
        # Tall enough that no row scrolls out of the screen the test reads.
        self.terminal = FakeTerminal(110, 420)
        self.workspace = Workspace(self.state, self.terminal.console)
        self.log = SessionEventLog(_SESSION)
        self.state.conversation.on_event(self.log.append)
        self.workspace.start()

    def screen(self) -> str:
        return _screen_text(self.terminal)

    def live_rows(self) -> list[str]:
        return lines_text(self.workspace._build_lines())

    def stop(self) -> None:
        self.workspace.stop()
        self.log.close()


async def _until(condition: Callable[[], bool], what: str, screen: Callable[[], str] = str) -> None:
    deadline = time.monotonic() + 12.0
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}\n{screen()}"
        await asyncio.sleep(0.02)


def _script(count: int) -> list[str]:
    return [paragraph(index) + "\n\n" for index in range(1, count + 1)]


def _count(screen: str, index: int) -> int:
    return len(re.findall(rf"Paragraph {index:02d} begins", screen))


def _status_row(live: _Live) -> str:
    return next((row for row in live.live_rows() if "Writing" in row or "Thinking" in row), "")


# ── acceptance criterion 1: paragraph 1 is on the screen long before paragraph 60 ──


async def test_the_first_paragraph_is_on_the_screen_while_the_last_is_still_to_come(
    processor, sessions
) -> None:
    live = _Live()
    transport = ScriptedStreamTransport(_script(60), pause_s=0.05)
    started = time.monotonic()
    turn = asyncio.create_task(run_streaming_turn(live.state, processor, transport))
    try:
        await _until(lambda: _count(live.screen(), 1) >= 1, "paragraph 1", live.screen)
        screen = live.screen()
        assert _count(screen, 60) == 0
        # The paragraph being written shows above the composer, plain, and the state says so.
        await _until(lambda: "Writing" in _status_row(live), "the Writing state", live.screen)
        assert not turn.done()
        assert time.monotonic() - started < 3.0 + 6.0  # not held back to the end of the stream
        await _until(lambda: _count(live.screen(), 5) >= 1, "paragraph 5", live.screen)
    finally:
        await turn
    await asyncio.sleep(0.2)
    final = live.screen()
    # Criterion 4 on the screen: every paragraph exactly once, none lost.
    assert [_count(final, index) for index in range(1, 61)] == [1] * 60
    assert "Writing" not in " ".join(live.live_rows())
    live.stop()


# ── acceptance criterion 3: an interrupt keeps what was shown ─────────────────


async def test_an_interrupt_leaves_the_paragraphs_a_suffix_and_the_same_text_in_history_and_resume(
    processor, sessions, monkeypatch, tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    live = _Live()
    transport = ScriptedStreamTransport(_script(60), pause_s=0.05)
    turn = asyncio.create_task(run_streaming_turn(live.state, processor, transport))
    await _until(lambda: _count(live.screen(), 6) >= 1, "paragraph 6", live.screen)
    # What Esc does (TUISession.handle_interrupt): flush the scrollback, cancel the task.
    live.workspace.flush_scroll()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0.3)
    screen = live.screen()
    shown = [index for index in range(1, 61) if _count(screen, index)]
    assert shown == list(range(1, len(shown) + 1)) and len(shown) >= 6
    assert all(_count(screen, index) == 1 for index in shown)
    assert len(re.findall(r"\(interrupted\)", screen)) == 1
    assert "Interrupted" in screen
    live.stop()

    # The log: one text event holding the partial, flagged, before the closing row.
    events = SessionEventLog.load(_SESSION, rendered=False)
    kinds = [event.kind for event in events]
    texts = [event for event in events if event.kind == "text"]
    assert len(texts) == 1 and texts[0].payload["interrupted"] is True
    assert kinds.index("text") < kinds.index("turn_complete")
    kept = str(texts[0].payload["text"])
    assert kept.startswith(paragraphs(1)[0])
    assert kept.count("begins here") >= len(shown)

    # A resume prints the same text once, then the suffix.
    resumed = _Live_replay(events)
    for index in shown:
        assert _count(resumed, index) == 1
    assert resumed.count("(interrupted)") == 1

    # /history shows it too.
    state = TUIAppState.create()
    state.conversation.session_id.set(_SESSION)
    rig = _Rig(state, _SESSION, monkeypatch, height=70)
    await rig.start()
    try:
        rig.controller.open("history")
        await rig.show("Transcript")
        await rig.show("Paragraph 01 begins")
        await rig.show("(interrupted)")
        screen = rig.screen()
        assert all(f"Paragraph {index:02d} begins" in screen for index in shown[:3])
        assert screen.count("(interrupted)") == 1
    finally:
        await rig.stop()


def _Live_replay(events: list[ConversationEvent]) -> str:
    """What resuming the session prints for *events* (a fresh appender, no streaming state)."""
    terminal = FakeTerminal(110, 420)
    state = TUIAppState.create()
    appender = ScrollBufferAppender(state, terminal.console)
    appender.print_events(events)
    return _screen_text(terminal)


# ── acceptance criterion 6: a provider failure keeps what was written ─────────


async def test_a_provider_failure_after_three_paragraphs_keeps_them_and_says_incomplete(
    processor, sessions, monkeypatch, tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    live = _Live()
    transport = ScriptedStreamTransport(
        _script(3), pause_s=0.05, error=ValueError("the provider rejected the request")
    )
    with pytest.raises(ValueError):
        await run_streaming_turn(live.state, processor, transport)
    await asyncio.sleep(0.3)
    screen = live.screen()
    assert [_count(screen, index) for index in (1, 2, 3)] == [1, 1, 1]
    assert len(re.findall(r"\(incomplete\)", screen)) == 1
    assert "(interrupted)" not in screen
    # The error notice follows the kept text.
    assert screen.index("(incomplete)") < screen.index("The turn failed")
    live.stop()


# ── acceptance criterion 5: a screen reader gets paragraphs, never a tail ─────


async def test_a_screen_reader_never_has_a_tail_in_the_live_block(processor, sessions) -> None:
    live = _Live(ui=UISettings(screen_reader=True))
    deltas = [
        paragraph(1) + "\n\n",
        paragraph(2)[:80],
        paragraph(2)[80:] + "\n\n",
        paragraph(3)[:60],
    ]
    transport = ScriptedStreamTransport(deltas, pause_s=0.15)
    turn = asyncio.create_task(run_streaming_turn(live.state, processor, transport))
    seen_unfinished = False
    while not turn.done():
        rows = " ".join(live.live_rows())
        seen_unfinished = seen_unfinished or "The parser reads" in rows
        await asyncio.sleep(0.02)
    await turn
    await asyncio.sleep(0.2)
    assert not seen_unfinished
    screen = live.screen()
    assert [_count(screen, index) for index in (1, 2, 3)] == [1, 1, 1]
    live.stop()
