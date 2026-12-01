"""UXR-03 acceptance criterion 7: a 100 000-character answer costs a frame no more than a 1 000-character one.

The tail renderer shows at most 8 rows and the stream keeps only the block in
progress, so what a frame draws and what a delta costs do not depend on how
much of the answer is behind them. Measured in CPU time (``thread_time``), which
a loaded host cannot inflate, as the median of many samples, over three shapes
of answer: paragraphs, one unbroken line and one long code block.
"""

from __future__ import annotations

import statistics
import time
from io import StringIO

import pytest
from rich.console import Console

from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.workspace import Workspace
from agenthicc.tui.workspace.streaming import MAX_TAIL_ROWS, AnswerStream

pytestmark = pytest.mark.timeout(300)

_UNITS = {
    "paragraphs": "A sentence of the answer, with some words in it.\n\n",
    "one_line": "word " * 12,
    "code_block": "value = compute(argument, other)  # a line of code\n",
}


def _deltas(shape: str, chars: int) -> list[str]:
    text = ("```python\n" if shape == "code_block" else "") + _UNITS[shape] * (
        chars // len(_UNITS[shape]) + 1
    )
    text = text[:chars]
    return [text[index : index + 60] for index in range(0, len(text), 60)]


def _measure(shape: str, chars: int) -> tuple[float, float, int]:
    """Median CPU milliseconds of a frame and of one delta, and the tail's length."""
    state = AppState.create()
    console = Console(file=StringIO(), force_terminal=True, width=120, height=40)
    workspace = Workspace(state, console)
    workspace.start()
    try:
        conv = state.conversation
        conv.begin_turn("agent", "turn-1")
        moment = [1_000.0]
        stream = AnswerStream(conv, "turn-1", clock=lambda: moment[0])
        pushes: list[float] = []
        for delta in _deltas(shape, chars):
            moment[0] += 1.0  # past the throttle: every delta publishes
            started = time.thread_time()
            stream.push(delta)
            pushes.append((time.thread_time() - started) * 1_000)
        frames: list[float] = []
        for _ in range(60):
            workspace._markup_rows.clear()
            started = time.thread_time()
            workspace._flush_redraw()
            frames.append((time.thread_time() - started) * 1_000)
        answer = conv.streaming_text()
        tail = len(answer.tail) if answer is not None else 0
        return statistics.median(frames), statistics.median(pushes), tail
    finally:
        workspace.stop()


@pytest.mark.parametrize("shape", ["paragraphs", "one_line", "code_block"])
def test_a_hundred_thousand_characters_cost_a_frame_and_a_delta_what_a_thousand_do(
    shape: str,
) -> None:
    _measure(shape, 200)  # imports, caches and the first frame are not the measurement
    small_frame, small_push, small_tail = _measure(shape, 1_000)
    large_frame, large_push, large_tail = _measure(shape, 100_000)
    # The tail never grows with the answer: a block of more than 40 rows is committed.
    assert large_tail <= max(small_tail, 4_500)
    # Not slower, within the noise of a median of CPU times (a millisecond or three times).
    assert large_frame <= max(small_frame * 3, small_frame + 1.0), (small_frame, large_frame)
    assert large_push <= max(small_push * 3, small_push + 1.0), (small_push, large_push)
    assert MAX_TAIL_ROWS == 8
