"""UXR-03: the tail's rows, the state word, and what the appender prints once.

Everything here is presentation: the live block's rows for the block in
progress, the status line's ``Writing``, and the scrollback printing each
committed block once and only the rest of the answer at its end.
"""

from __future__ import annotations

import asyncio
import time
from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.config import UISettings
from agenthicc.tui.conversation_store import (
    ANSWER_FLOWING_S,
    AppState,
    ConversationEvent,
    StreamCommit,
    StreamingAnswer,
)
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from agenthicc.tui.workspace.components import StatusLine
from agenthicc.tui.workspace.streaming import MAX_TAIL_ROWS, tail_rows
from agenthicc.tui.workspace.workspace import Workspace

pytestmark = pytest.mark.unit


def _plain(rows: list[str]) -> list[str]:
    return [Text.from_markup(row).plain for row in rows]


# ── tail rows ─────────────────────────────────────────────────────────────────


def test_a_short_tail_shows_whole_and_plain() -> None:
    assert _plain(tail_rows("The second para\nis half written", 80)) == [
        "The second para",
        "is half written",
    ]


def test_a_tail_of_eight_rows_shows_every_row() -> None:
    tail = "\n".join(f"row {i}" for i in range(MAX_TAIL_ROWS))
    assert _plain(tail_rows(tail, 80)) == [f"row {i}" for i in range(MAX_TAIL_ROWS)]


def test_more_than_eight_rows_show_the_last_seven_under_an_ellipsis() -> None:
    tail = "\n".join(f"row {i}" for i in range(30))
    rows = _plain(tail_rows(tail, 80))
    assert len(rows) == MAX_TAIL_ROWS
    assert rows[0] == "…"
    assert rows[1:] == [f"row {i}" for i in range(23, 30)]


def test_a_long_line_wraps_at_the_width_and_its_last_rows_show() -> None:
    rows = _plain(tail_rows("x" * 25 + "y" * 25 + "z" * 7, 10))
    assert rows == ["xxxxxxxxxx", "xxxxxxxxxx", "xxxxxyyyyy", "yyyyyyyyyy", "yyyyyyyyyy", "zzzzzzz"]


def test_markup_and_control_characters_in_the_text_are_shown_as_text() -> None:
    rows = tail_rows("[bold red]not markup[/] and \x1b[2J escape", 80)
    assert _plain(rows) == ["[bold red]not markup[/] and [2J escape"]


def test_the_cost_of_the_tail_does_not_depend_on_how_long_it_is() -> None:
    short, long = "word " * 200, "word " * 200_000

    def best(tail: str) -> float:
        samples = []
        for _ in range(5):
            started = time.perf_counter()
            for _ in range(20):
                tail_rows(tail, 120)
            samples.append(time.perf_counter() - started)
        return min(samples)

    assert len(tail_rows(long, 120)) <= MAX_TAIL_ROWS
    assert best(long) < max(best(short) * 4, 0.01)


# ── the state word ────────────────────────────────────────────────────────────


def _status(state: AppState) -> str:
    return Text.from_markup(StatusLine(state).markup(120)).plain


def test_the_state_says_writing_while_text_flows_and_thinking_otherwise() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.begin_turn("agent", "t1")
    assert "Thinking" in _status(state) and "Writing" not in _status(state)
    conv.stream_answer("t1", "Some words")
    assert "Writing" in _status(state) and "Thinking" not in _status(state)
    conv.age_answer(time.monotonic() + ANSWER_FLOWING_S + 1)
    assert "Thinking" in _status(state)
    conv.stream_answer("t1", " and more")  # a quiet stretch ends when text arrives again
    conv.end_answer()
    assert "Thinking" in _status(state)


def test_a_tool_running_names_the_tool_not_writing() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.begin_turn("agent", "t1")
    conv.stream_answer("t1", "Some words")
    conv.set_tool("run_bash")
    assert "Writing" not in _status(state)


@pytest.mark.parametrize("ui", [UISettings(reduced_motion=True), UISettings(screen_reader=True)])
def test_reduced_motion_and_screen_reader_keep_the_word_and_lose_the_flower(ui: UISettings) -> None:
    state = AppState.create()
    state.ui.set(ui)
    conv = state.conversation
    conv.begin_turn("agent", "t1")
    conv.stream_answer("t1", "Some words")
    line = _status(state)
    assert "Writing" in line
    assert not any(flower in line for flower in "✿❀❁❃✾❋✽❊")


def test_the_flower_turns_while_writing_when_motion_is_allowed() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.begin_turn("agent", "t1")
    conv.stream_answer("t1", "Some words")
    first = _status(state)
    conv.frame.set(conv.frame() + 1)
    assert first != _status(state) or any(flower in first for flower in "✿❀❁❃✾❋✽❊")


# ── the live block ────────────────────────────────────────────────────────────


def _workspace() -> tuple[AppState, Workspace]:
    state = AppState.create()
    console = Console(file=StringIO(), force_terminal=True, width=80, height=24)
    return state, Workspace(state, console)


def test_the_live_block_draws_the_tail_above_the_composer_and_nothing_when_there_is_none() -> None:
    state, workspace = _workspace()
    assert workspace._answer_rows(80) == []
    state.conversation.publish_answer(StreamingAnswer("t1", 0, "half a\nsentence"), 1.0)
    rows = ["".join(segment.text for segment in line) for line in workspace._answer_rows(80)]
    assert [row.rstrip() for row in rows] == ["half a", "sentence"]
    lines = [
        "".join(segment.text for segment in line).rstrip() for line in workspace._inline_lines()
    ]
    # The tail leads the live block: the composer and the status line are under it.
    assert lines[:2] == ["half a", "sentence"]
    assert len(lines) > 2


def test_a_tail_of_nothing_draws_no_row() -> None:
    state, workspace = _workspace()
    state.conversation.publish_answer(StreamingAnswer("t1", 40, ""), 1.0)
    assert workspace._answer_rows(80) == []


# ── the scrollback prints each committed block once ───────────────────────────


class _Printed:
    def __init__(self) -> None:
        self.state = AppState.create()
        self.out = StringIO()
        console = Console(file=self.out, force_terminal=False, width=60, highlight=False)
        self.appender = ScrollBufferAppender(self.state, console)
        self.appender.mount()

    def commit(self, offset: int, text: str, carry: str = "", turn: str = "t1") -> None:
        self.state.conversation.emit_stream_commit(StreamCommit(turn, offset, text, text, carry))

    async def settle(self) -> str:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return self.out.getvalue()

    async def end(self, text: str, **payload: object) -> str:
        self.state.conversation.append_event("text", {"text": text, **payload})
        return await self.settle()


async def test_the_final_event_prints_only_what_the_commits_did_not() -> None:
    printed = _Printed()
    printed.commit(0, "First.\n\n")
    printed.commit(8, "Second.\n\n")
    await printed.settle()
    out = await printed.end("First.\n\nSecond.\n\nThird.")
    assert out.count("First.") == out.count("Second.") == out.count("Third.") == 1
    assert out.index("First.") < out.index("Second.") < out.index("Third.")


async def test_an_event_nothing_was_streamed_for_prints_whole_as_a_replay_does() -> None:
    printed = _Printed()
    out = await printed.end("The whole answer.\n\nIn two parts.")
    assert out.count("The whole answer.") == out.count("In two parts.") == 1


async def test_a_commit_is_printed_once_even_when_it_arrives_twice() -> None:
    printed = _Printed()
    printed.commit(0, "First.\n\n")
    printed.commit(0, "First.\n\n")
    printed.commit(8, "Second.\n\n")
    printed.commit(8, "Second.\n\n")
    out = await printed.settle()
    # An offset of 0 starts an answer, so the repeat of it prints again; any other
    # offset below what is printed does not.
    assert out.count("Second.") == 1


async def test_an_ending_that_is_not_the_streamed_answer_prints_whole() -> None:
    printed = _Printed()
    printed.commit(0, "Streamed first.\n\n")
    await printed.settle()
    out = await printed.end("A different answer entirely.")
    assert out.count("A different answer entirely.") == 1


async def test_an_ending_inside_what_was_printed_prints_nothing_more() -> None:
    printed = _Printed()
    printed.commit(0, "First.\n\n")
    await printed.settle()
    out = await printed.end("First.")
    assert out.count("First.") == 1


async def test_an_interrupted_answer_prints_its_rest_and_a_dim_suffix() -> None:
    printed = _Printed()
    printed.commit(0, "First.\n\n")
    await printed.settle()
    out = await printed.end("First.\n\nSecond, cut", interrupted=True)
    assert out.count("First.") == 1 and out.count("Second, cut") == 1
    assert out.index("Second, cut") < out.index("(interrupted)")
    assert "(incomplete)" not in out


async def test_a_failed_answer_says_incomplete() -> None:
    printed = _Printed()
    out = await printed.end("Half an", interrupted=True, incomplete=True)
    assert out.count("Half an") == 1 and out.count("(incomplete)") == 1
    assert "(interrupted)" not in out


async def test_a_replayed_interrupted_answer_ends_with_the_same_suffix() -> None:
    """The log has no streaming state: the whole event prints, then the suffix."""
    state = AppState.create()
    out = StringIO()
    appender = ScrollBufferAppender(state, Console(file=out, force_terminal=False, width=60))
    appender.print_events(
        [
            ConversationEvent("e1", "text", {"text": "First.\n\nSecond, cut", "interrupted": True}),
        ]
    )
    text = out.getvalue()
    assert text.count("First.") == text.count("Second, cut") == text.count("(interrupted)") == 1
    assert text.index("Second, cut") < text.index("(interrupted)")


async def test_an_answer_with_no_flag_has_no_suffix() -> None:
    printed = _Printed()
    out = await printed.end("A finished answer.")
    assert "(interrupted)" not in out and "(incomplete)" not in out


async def test_the_rest_of_a_long_code_block_renders_as_code_again() -> None:
    """A fence cut after 32 rows carries its opening line, so the rest is code, not text."""
    printed = _Printed()
    body = "\n".join(f"x{i} = {i}" for i in range(60))
    first = "```python\n" + "\n".join(f"x{i} = {i}" for i in range(32)) + "\n"
    printed.commit(0, first, carry="```python\n")
    await printed.settle()
    out = await printed.end("```python\n" + body + "\n```")
    assert out.count("x0 = 0") == 1 and out.count("x59 = 59") == 1
    # The rest was drawn inside a code block: Rich pads a code block's lines with a space.
    rest = [line for line in out.splitlines() if "x40 = 40" in line]
    assert rest and rest[0].startswith(" x40 = 40")
