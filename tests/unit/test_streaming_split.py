"""UXR-03 FR-3: where a streaming answer can be cut, and how often it is published.

``split_committable`` is pure: these tests feed it text, and a document cut at
every byte offset, and read what it commits. ``AnswerStream`` is driven with a
clock the test moves.
"""

from __future__ import annotations

import re

import pytest

from agenthicc.tui.conversation_store import (
    ConversationStore,
    StreamCommit,
    StreamingAnswer,
)
from agenthicc.tui.workspace.streaming import (
    COMMIT_ROWS,
    MAX_BLOCK_ROWS,
    PUBLISH_RATE_HZ,
    AnswerStream,
    split_blocks,
    split_committable,
)

pytestmark = pytest.mark.unit


# ── the boundary table ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "committed"),
    [
        pytest.param("", "", id="empty"),
        pytest.param("one line, no end", "", id="a line still being written"),
        pytest.param("First paragraph.\n", "", id="a paragraph's own newline is not its end"),
        pytest.param("First.\n\n", "First.\n\n", id="a blank line ends a paragraph"),
        pytest.param(
            "First.\n\nSecond, being", "First.\n\n", id="the paragraph in progress is the tail"
        ),
        pytest.param("A\n\n\n\nB\n\nC", "A\n\n\n\nB\n\n", id="several blank lines"),
        pytest.param(
            "First line\nsecond line\n\nthird",
            "First line\nsecond line\n\n",
            id="a paragraph of two lines",
        ),
        pytest.param("# Title\n\nBody", "# Title\n\n", id="a heading"),
    ],
)
def test_a_blank_line_ends_a_paragraph(text: str, committed: str) -> None:
    got, tail = split_committable(text)
    assert got == committed
    assert got + tail == text


@pytest.mark.parametrize(
    ("text", "committed"),
    [
        pytest.param("```py\nx = 1\n", "", id="an open fence"),
        pytest.param(
            "```py\nx = 1\n\ny = 2\n", "", id="a blank line inside a fence is not a boundary"
        ),
        pytest.param("```py\nx = 1\n```", "", id="the closing line may still grow"),
        pytest.param("```py\nx = 1\n```\n", "```py\nx = 1\n```\n", id="a closed fence"),
        pytest.param("Intro\n\n```py\nx = 1\n\ny", "Intro\n\n", id="paragraph then open fence"),
        pytest.param("~~~\ncode\n~~~\nafter", "~~~\ncode\n~~~\n", id="a tilde fence"),
        pytest.param(
            "````\n```\nnested\n```\n````\n",
            "````\n```\nnested\n```\n````\n",
            id="a longer fence holds a shorter one",
        ),
        pytest.param("text\n```py\nx\n", "text\n", id="a fence interrupts a paragraph"),
        pytest.param(
            "Use `` ` `` here\n\nnext",
            "Use `` ` `` here\n\n",
            id="inline backticks are not a fence",
        ),
    ],
)
def test_a_fenced_block_is_never_split(text: str, committed: str) -> None:
    got, tail = split_committable(text)
    assert got == committed
    assert got + tail == text


@pytest.mark.parametrize(
    ("text", "committed"),
    [
        pytest.param(
            "| a | b |\n|---|---|\n| 1 | 2 |\n", "", id="a table is open until a line is not a row"
        ),
        pytest.param(
            "| a | b |\n|---|---|\n| 1 | 2 |\n\nafter",
            "| a | b |\n|---|---|\n| 1 | 2 |\n\n",
            id="a blank line ends it",
        ),
        pytest.param(
            "| a | b |\n|---|---|\n| 1 | 2 |\nnext line",
            "| a | b |\n|---|---|\n| 1 | 2 |\n",
            id="so does a line that is not a row",
        ),
        pytest.param(
            "Intro\n\n| a |\n|---|\n| 1", "Intro\n\n", id="a row in progress stays with its table"
        ),
    ],
)
def test_a_table_is_never_split(text: str, committed: str) -> None:
    got, tail = split_committable(text)
    assert got == committed
    assert got + tail == text


@pytest.mark.parametrize(
    ("text", "committed"),
    [
        pytest.param("- a\n- b", "- a\n", id="the item before the last is complete"),
        pytest.param("- a\n- b\n- c\n", "- a\n- b\n", id="the last item is the tail"),
        pytest.param("1. a\n2. b\n3. c", "1. a\n2. b\n", id="numbered"),
        pytest.param(
            "- a\n  more of a\n- b", "- a\n  more of a\n", id="an indented line continues its item"
        ),
        pytest.param(
            "- a\n  - nested\n- b", "- a\n  - nested\n", id="a nested item stays in its parent"
        ),
        pytest.param(
            "- a\n\n  still a\n- b",
            "- a\n\n  still a\n",
            id="a blank line then an indented line continues the item",
        ),
        pytest.param(
            "- a\n\n", "", id="a blank after an item: the next line says whether it continues"
        ),
        pytest.param("- a\n\nPlain text", "- a\n\n", id="a paragraph after a list ends the list"),
        pytest.param("- a\n\n- b", "- a\n\n", id="a loose list commits item by item"),
        pytest.param("Text\n- a", "Text\n", id="a bullet interrupts a paragraph"),
        pytest.param("Born in\n1986. A year", "", id="a number that is not 1 does not"),
    ],
)
def test_a_list_item_and_its_continuation_are_never_split(text: str, committed: str) -> None:
    got, tail = split_committable(text)
    assert got == committed
    assert got + tail == text


def test_with_paragraphs_only_nothing_but_a_blank_line_commits() -> None:
    text = "- a\n- b\n\nPara\n```\nx\n\ny\n```\n\nTail"
    assert split_blocks("- a\n- b", paragraphs_only=True).committed == ""
    assert split_blocks("- a\n- b\n\nPara", paragraphs_only=True).committed == "- a\n- b\n\n"
    got = split_blocks(text, paragraphs_only=True)
    # The blank line inside the fence is no boundary; the one after it is.
    assert got.committed == "- a\n- b\n\nPara\n```\nx\n\ny\n```\n\n"
    assert got.tail == "Tail"
    # No size rule either: a block of any length waits for its blank line.
    long_block = "\n".join(f"line {i}" for i in range(500))
    assert split_blocks(long_block, paragraphs_only=True).committed == ""


# ── a block of more than 40 rows commits its first 32 ─────────────────────────


def _rows(count: int) -> str:
    return "\n".join(f"line {i:03d}" for i in range(count))


def test_a_block_of_forty_rows_waits_and_one_of_forty_one_commits_thirty_two() -> None:
    assert split_committable(_rows(MAX_BLOCK_ROWS)) == ("", _rows(MAX_BLOCK_ROWS))
    committed, tail = split_committable(_rows(MAX_BLOCK_ROWS + 1) + "\n")
    assert committed == _rows(COMMIT_ROWS) + "\n"
    assert tail.startswith(f"line {COMMIT_ROWS:03d}")


def test_a_line_longer_than_the_rows_allowed_is_cut_at_a_space() -> None:
    sentence = "word " * 2_000  # 10 000 characters, no newline: 100 nominal rows
    committed, tail = split_committable(sentence)
    assert committed and tail
    assert committed.endswith(" ") and len(committed) <= COMMIT_ROWS * 100 * 2 + 100
    assert committed + tail == sentence
    # What was left is itself under the limit once it stops growing.
    assert len(tail) <= (MAX_BLOCK_ROWS) * 100


def test_a_long_code_block_commits_in_pieces_and_each_piece_keeps_its_fence() -> None:
    body = "\n".join(f"x{i} = {i}" for i in range(100))
    text = "```python\n" + body
    first = split_blocks(text)
    assert first.committed.startswith("```python\n") and first.carry == "```python\n"
    # The rest renders as the same code block: the carry is its opening line.
    assert (first.carry + first.tail).startswith("```python\nx")
    second = split_blocks(first.tail, carry=first.carry)
    assert (first.committed + first.tail) == text
    assert second.carry in ("```python\n", "")
    # Nothing is committed twice and nothing is lost across the pieces.
    pieces, carry, rest = [first.committed], first.carry, first.tail
    for _ in range(5):
        step = split_blocks(rest, carry=carry)
        pieces.append(step.committed)
        carry, rest = step.carry, step.tail
    assert "".join(pieces) + rest == text


def test_a_long_table_commits_in_pieces_and_each_piece_repeats_its_header() -> None:
    head = "| n | square |\n|---|---|\n"
    text = head + "\n".join(f"| {i} | {i * i} |" for i in range(100))
    first = split_blocks(text)
    assert first.committed.startswith(head) and first.carry == head
    second = split_blocks(first.tail, carry=first.carry)
    assert (first.carry + second.committed).startswith(head)
    assert first.committed + first.tail == text


# ── the sweep: a document cut at every byte offset ────────────────────────────

_DOCUMENT = (
    "Intro paragraph that says what follows.\n"
    "\n"
    "```python\n"
    "def parse(text):\n"
    "\n"
    "    return text.split()\n"
    "```\n"
    "\n"
    "- first item\n"
    "- second item\n"
    "  with a continuation\n"
    "\n"
    "- third item\n"
    "\n"
    "| name | value |\n"
    "|------|-------|\n"
    "| a    | 1     |\n"
    "| b    | 2     |\n"
    "\n"
    "~~~sh\n"
    "echo done\n"
    "~~~\n"
    "\n"
    "Closing paragraph.\n"
)
_FENCE_LINE = re.compile(r"^ {0,3}(```|~~~)", re.MULTILINE)
_TABLE_LINE = re.compile(r"^ {0,3}\|", re.MULTILINE)


def _fences_balanced(text: str) -> bool:
    return len(_FENCE_LINE.findall(text)) % 2 == 0


def test_no_frame_of_a_document_cut_at_any_offset_shows_an_unmatched_fence() -> None:
    previous = ""
    for end in range(len(_DOCUMENT) + 1):
        committed, tail = split_committable(_DOCUMENT[:end])
        assert committed + tail == _DOCUMENT[:end]
        assert _fences_balanced(committed), (end, committed)
        # What was committed once is never taken back or changed.
        assert committed.startswith(previous), (end, previous, committed)
        previous = committed


def test_no_offset_splits_a_table_or_a_list_item() -> None:
    for end in range(len(_DOCUMENT) + 1):
        committed, tail = split_committable(_DOCUMENT[:end])
        if committed and tail:
            last = committed.rstrip("\n").splitlines()[-1] if committed.strip() else ""
            first = tail.splitlines()[0] if tail.splitlines() else ""
            both_table = _TABLE_LINE.match(last) and _TABLE_LINE.match(first)
            assert not both_table, (end, committed, tail)
            # An indented line is the continuation of what came before it.
            assert not (first.startswith("  ") and last.lstrip().startswith(("-", "1."))), (
                end,
                committed,
                tail,
            )


def test_the_whole_document_commits_every_block_but_the_one_still_being_written() -> None:
    committed, tail = split_committable(_DOCUMENT)
    # The closing paragraph has no blank line after it yet: it is the tail.
    assert tail == "Closing paragraph.\n"
    assert committed == _DOCUMENT[: -len(tail)]
    assert split_committable(_DOCUMENT + "\n") == (_DOCUMENT + "\n", "")


def test_a_document_streamed_in_deltas_commits_each_block_once() -> None:
    carry, pending, pieces = "", "", []
    for index in range(0, len(_DOCUMENT), 7):
        pending += _DOCUMENT[index : index + 7]
        split = split_blocks(pending, carry=carry)
        if split.committed:
            pieces.append(split.committed)
        carry, pending = split.carry, split.tail
    assert "".join(pieces) + pending == _DOCUMENT


# ── publication: at most 20 a second, and only what is not committed yet ──────


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _stream(clock: _Clock, **kwargs: bool) -> tuple[ConversationStore, AnswerStream]:
    store = ConversationStore()
    return store, AnswerStream(store, "t1", clock=clock, **kwargs)


def test_a_thousand_deltas_in_a_second_publish_at_most_twenty_times() -> None:
    clock = _Clock()
    store, stream = _stream(clock)
    published: list[StreamingAnswer | None] = []
    store.streaming_text.subscribe(lambda: published.append(store.streaming_text()))
    for index in range(1_000):
        clock.now += 0.001
        stream.push(f"word{index} ")
    assert 1 <= len(published) <= PUBLISH_RATE_HZ + 1


def test_committed_blocks_are_handed_over_once_with_their_offsets() -> None:
    clock = _Clock()
    store, stream = _stream(clock)
    commits: list[StreamCommit] = []
    store.on_stream_commit(commits.append)
    for delta in ("First.\n\nSec", "ond.\n\nThi", "rd, going"):
        clock.now += 1.0
        stream.push(delta)
    assert [(c.offset, c.text) for c in commits] == [(0, "First.\n\n"), (8, "Second.\n\n")]
    answer = store.streaming_text()
    assert answer == StreamingAnswer("t1", 17, "Third, going")


def test_leading_whitespace_is_not_counted_so_offsets_match_the_stripped_text() -> None:
    clock = _Clock()
    store, stream = _stream(clock)
    commits: list[StreamCommit] = []
    store.on_stream_commit(commits.append)
    clock.now += 1.0
    stream.push("\n\n  ")
    clock.now += 1.0
    stream.push("Hello.\n\nrest")
    assert [(c.offset, c.text) for c in commits] == [(0, "Hello.\n\n")]


def test_a_stream_for_a_screen_reader_commits_paragraphs_and_publishes_no_tail() -> None:
    clock = _Clock()
    store, stream = _stream(clock, paragraphs_only=True)
    commits: list[StreamCommit] = []
    store.on_stream_commit(commits.append)
    for delta in ("- a\n- b\n", "\nPara two\nstill two", "\n\nthree"):
        clock.now += 1.0
        stream.push(delta)
    assert [c.text for c in commits] == ["- a\n- b\n\n", "Para two\nstill two\n\n"]
    answer = store.streaming_text()
    assert answer is not None and answer.tail == ""


def test_the_text_a_stream_holds_is_the_block_in_progress_not_the_answer() -> None:
    clock = _Clock()
    store, stream = _stream(clock)
    for _ in range(2_000):
        clock.now += 1.0
        stream.push("A paragraph of some length that ends here.\n\n")
    answer = store.streaming_text()
    assert answer is not None
    assert answer.committed == 2_000 * len("A paragraph of some length that ends here.\n\n")
    assert answer.tail == ""
    assert len(stream._pending) == 0
