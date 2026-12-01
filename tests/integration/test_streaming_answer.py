"""Integration: UXR-03 — the answer shows as it is written, through the real agent turn.

A ``MockTransport`` that streams delayed deltas runs through ``_run_agent_turn``
into a real ``ConversationStore`` and ``ScrollBufferAppender``: acceptance
criteria 1, 3 (the log and the appender), 4, 5 and 6, and the ``[ui]
stream_text`` off switch.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.config import UISettings
from agenthicc.kernel import AppState, EventProcessor, SecurityPolicy, SystemSettings
from agenthicc.tui.conversation_store import (
    AppState as TUIAppState,
    ConversationEvent,
    StreamingAnswer,
)
from agenthicc.tui.runtime.mode_manager import build_default_registry
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from agenthicc.tui.workspace.components import StatusLine
from tests.streaming_support import (
    ScriptedStreamTransport,
    paragraph,
    paragraphs,
    run_streaming_turn,
)

pytestmark = pytest.mark.integration


class _Rig:
    """A real store with a real appender printing to a string, and a record of what happened."""

    def __init__(self, ui: UISettings | None = None) -> None:
        self.state = TUIAppState.create()
        yolo = build_default_registry().get("Yolo")
        if yolo is not None:
            self.state.active_mode.set(yolo)
        if ui is not None:
            self.state.ui.set(ui)
        self.out = StringIO()
        console = Console(file=self.out, force_terminal=False, width=100, highlight=False)
        self.appender = ScrollBufferAppender(self.state, console)
        self.appender.mount()
        conv = self.state.conversation
        self.events: list[ConversationEvent] = []
        conv.on_event(self.events.append)
        self.answers: list[StreamingAnswer | None] = []
        conv.streaming_text.subscribe(lambda: self.answers.append(conv.streaming_text()))
        self.status = StatusLine(self.state)

    @property
    def printed(self) -> str:
        return self.out.getvalue()

    def status_text(self) -> str:
        return Text.from_markup(self.status.markup(120)).plain

    def kinds(self) -> list[str]:
        return [event.kind for event in self.events]

    def texts(self) -> list[ConversationEvent]:
        return [event for event in self.events if event.kind == "text"]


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


def _script(count: int) -> list[str]:
    """*count* paragraphs as deltas of one paragraph each, blank-line separated."""
    return [paragraph(index) + "\n\n" for index in range(1, count + 1)]


async def _until(condition: Callable[[], bool], what: str, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        await asyncio.sleep(0.01)


def _count(haystack: str, needle: str) -> int:
    return haystack.count(needle)


# ── acceptance criterion 1: the answer shows while the model writes ───────────


async def test_the_first_paragraphs_show_while_the_last_are_still_to_come(processor) -> None:
    rig = _Rig()
    transport = ScriptedStreamTransport(_script(30), pause_s=0.05)
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    try:
        await _until(lambda: "Paragraph 03 begins" in rig.printed, "paragraph 3 on the scrollback")
        assert "Paragraph 01 begins" in rig.printed
        assert "Paragraph 30 begins" not in rig.printed
        assert rig.texts() == []  # the one text event is written when the message ends
        assert "Writing" in rig.status_text()
        assert "Thinking" not in rig.status_text()
        assert any(answer is not None for answer in rig.answers)
    finally:
        await turn
    assert rig.state.conversation.streaming_text() is None  # cleared at the stop reason


async def test_the_state_word_is_thinking_before_the_first_delta_and_after_two_quiet_seconds(
    processor,
) -> None:
    rig = _Rig()
    conv = rig.state.conversation
    conv.begin_turn("default")
    assert "Thinking" in rig.status_text()
    conv.stream_answer("t1", "Some words arriving")
    assert conv.answer_flowing() is True
    assert "Writing" in rig.status_text()
    conv.age_answer(time.monotonic() + 1.0)
    assert "Writing" in rig.status_text()
    conv.age_answer(time.monotonic() + 3.0)
    assert "Thinking" in rig.status_text()
    conv.end_answer()
    conv.close_turn()


# ── acceptance criterion 4: every paragraph exactly once ──────────────────────


async def test_a_completed_turn_prints_every_paragraph_exactly_once(processor) -> None:
    rig = _Rig()
    count = 12
    transport = ScriptedStreamTransport(_script(count), pause_s=0.01)
    await run_streaming_turn(rig.state, processor, transport)
    await asyncio.sleep(0.05)
    for index in range(1, count + 1):
        # A 400-character paragraph wraps over several rows: count its opening words.
        assert _count(rig.printed, f"Paragraph {index:02d} begins") == 1, index
    texts = rig.texts()
    assert len(texts) == 1
    assert texts[0].payload["text"] == "\n\n".join(paragraphs(count))
    assert "interrupted" not in texts[0].payload
    assert rig.kinds().index("text") < rig.kinds().index("turn_complete")


async def test_an_answer_that_is_one_long_block_is_printed_once_at_its_end(processor) -> None:
    rig = _Rig()
    words = [f"word{index} " for index in range(400)]
    transport = ScriptedStreamTransport(words, pause_s=0.0)
    await run_streaming_turn(rig.state, processor, transport)
    await asyncio.sleep(0.05)
    assert _count(rig.printed, "word0 ") == 1
    assert _count(rig.printed, "word399") == 1


# ── acceptance criterion 3: an interrupt keeps what was shown ─────────────────


async def test_an_interrupt_keeps_the_paragraphs_and_logs_one_interrupted_text_event(
    processor,
) -> None:
    rig = _Rig()
    transport = ScriptedStreamTransport(_script(40), pause_s=0.05)
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    await _until(lambda: "Paragraph 03 begins" in rig.printed, "paragraph 3 on the scrollback")
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0.05)

    texts = rig.texts()
    assert len(texts) == 1
    payload = texts[0].payload
    assert payload["interrupted"] is True
    assert "incomplete" not in payload
    kept = str(payload["text"])
    assert kept.startswith(paragraph(1)) and "Paragraph 40" not in kept
    # Before the closing row, which says the turn was interrupted.
    assert rig.kinds().index("text") < rig.kinds().index("turn_complete")
    assert [e.payload.get("interrupted") for e in rig.events if e.kind == "turn_complete"] == [True]
    # Everything shown stays, each paragraph once, and the partial ends with the suffix.
    shown = kept.count("begins here")
    assert shown >= 3
    for index in range(1, shown + 1):
        assert _count(rig.printed, f"Paragraph {index:02d} begins") == 1, index
    assert _count(rig.printed, "(interrupted)") == 1
    assert rig.printed.index("(interrupted)") > rig.printed.index(f"Paragraph {shown:02d} begins")
    assert rig.state.conversation.streaming_text() is None


async def test_an_interrupt_in_the_middle_of_a_block_commits_the_tail_with_the_suffix(
    processor,
) -> None:
    rig = _Rig()
    # The stream stays open after the last delta, so the interrupt lands mid-block.
    transport = ScriptedStreamTransport(
        ["First paragraph, done.\n\n", "The second is half wri", "tten and never ends"],
        pause_s=0.03,
        hold_open=True,
    )
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    await _until(
        lambda: any(a is not None and "never ends" in a.tail for a in rig.answers), "the tail"
    )
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0.05)
    assert _count(rig.printed, "First paragraph, done.") == 1
    assert _count(rig.printed, "The second is half written and never ends") == 1
    assert rig.printed.index("(interrupted)") > rig.printed.index("never ends")
    (event,) = rig.texts()
    assert event.payload["text"] == (
        "First paragraph, done.\n\nThe second is half written and never ends"
    )


# ── acceptance criterion 6: a provider failure keeps what was written ─────────


async def test_a_provider_failure_after_three_paragraphs_keeps_them_and_says_incomplete(
    processor,
) -> None:
    rig = _Rig()
    transport = ScriptedStreamTransport(
        _script(3), pause_s=0.02, error=ValueError("the provider rejected the request")
    )
    with pytest.raises(Exception):  # noqa: B017 - the failure leaves the turn
        await run_streaming_turn(rig.state, processor, transport)
    await asyncio.sleep(0.05)
    (event,) = rig.texts()
    assert event.payload["interrupted"] is True and event.payload["incomplete"] is True
    assert event.payload["text"] == "\n\n".join(paragraphs(3))
    for index in (1, 2, 3):
        assert _count(rig.printed, f"Paragraph {index:02d} begins") == 1, index
    assert _count(rig.printed, "(incomplete)") == 1
    assert "(interrupted)" not in rig.printed
    kinds = rig.kinds()
    assert kinds.index("text") < kinds.index("error") < kinds.index("turn_complete")
    assert rig.state.conversation.streaming_text() is None


# ── acceptance criterion 5: a screen reader gets whole paragraphs, no tail ────


async def test_a_screen_reader_gets_whole_paragraphs_once_and_never_a_tail(processor) -> None:
    rig = _Rig(UISettings(screen_reader=True))
    deltas = [
        "First paragraph is split ",
        "across two deltas.\n\n",
        "Second paragraph also ",
        "split.\n\nThird is the one ",
        "still being written",
    ]
    transport = ScriptedStreamTransport(deltas, pause_s=0.07)
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    await _until(lambda: "across two deltas." in rig.printed, "the first paragraph")
    # Only whole paragraphs were committed: the first, never half of it.
    assert "split.\n" not in rig.printed or "Second paragraph also split." in rig.printed
    assert "Third is the one" not in rig.printed
    await turn
    await asyncio.sleep(0.05)
    assert all(answer is None or answer.tail == "" for answer in rig.answers)
    for sentence in (
        "First paragraph is split across two deltas.",
        "Second paragraph also split.",
        "Third is the one still being written",
    ):
        assert _count(" ".join(rig.printed.split()), sentence) == 1, sentence


# ── [ui] stream_text = false ──────────────────────────────────────────────────


async def test_with_stream_text_off_the_answer_prints_once_when_the_message_ends(processor) -> None:
    rig = _Rig(UISettings(stream_text=False))
    transport = ScriptedStreamTransport(_script(6), pause_s=0.05)
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    await asyncio.sleep(0.17)
    assert rig.printed == ""
    assert rig.answers == []
    assert "Thinking" in rig.status_text()
    await turn
    await asyncio.sleep(0.05)
    assert rig.answers == []  # never published
    for index in range(1, 7):
        assert _count(rig.printed, f"Paragraph {index:02d} begins") == 1
    assert len(rig.texts()) == 1


async def test_an_interrupt_with_stream_text_off_leaves_what_it_always_left(processor) -> None:
    """Off restores today's behaviour: no tap, so an interrupted step shows and logs no text."""
    rig = _Rig(UISettings(stream_text=False))
    transport = ScriptedStreamTransport(_script(40), pause_s=0.05)
    turn = asyncio.create_task(run_streaming_turn(rig.state, processor, transport))
    await asyncio.sleep(0.3)
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    await asyncio.sleep(0.05)
    assert rig.texts() == []
    assert "begins here" not in rig.printed
    assert "(interrupted)" not in rig.printed


# ── a try that breaks half-way and is retried ─────────────────────────────────


async def test_a_try_that_breaks_after_two_paragraphs_is_kept_incomplete_and_the_retry_follows(
    processor,
) -> None:
    """The deltas of the failed try were shown; the retry writes the answer again from its start."""
    from lauren_ai._exceptions import TransientTransportError

    rig = _Rig()
    transport = ScriptedStreamTransport(
        _script(4),
        pause_s=0.02,
        error=TransientTransportError("rate limited", status_code=429),
        failures=1,
        fail_after=2,
    )
    await run_streaming_turn(rig.state, processor, transport, retry_delay_s=0.0)
    await asyncio.sleep(0.05)
    assert transport.requests == 2
    broken, whole = rig.texts()
    assert broken.payload["interrupted"] is True and broken.payload["incomplete"] is True
    assert broken.payload["text"] == "\n\n".join(paragraphs(2))
    assert whole.payload == {"text": "\n\n".join(paragraphs(4))}
    # The first two paragraphs were shown twice: once for the try that broke, once for the retry.
    assert _count(rig.printed, "Paragraph 01 begins") == 2
    assert _count(rig.printed, "Paragraph 04 begins") == 1
    assert _count(rig.printed, "(incomplete)") == 1
