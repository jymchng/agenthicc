"""The answer as it is written (UXR-03): where to cut it, what to show, how often.

While the model writes, the finished blocks of its answer go to the scrollback
once, and the block still being written shows in the live region above the
status line. Three parts make that work, none of them a renderer:

- :func:`split_blocks` (and :func:`split_committable`) decide *where* the text
  can be cut: never inside a fenced code block, a ``|`` table or a list item,
  and a block longer than :data:`MAX_BLOCK_ROWS` rows commits its first
  :data:`COMMIT_ROWS`;
- :class:`AnswerStream` takes the deltas, commits and publishes at most
  :data:`PUBLISH_RATE_HZ` times a second, and keeps only the text that is not
  committed yet, so a frame costs the same for a 100 000-character answer as
  for a 1 000-character one;
- :func:`tail_rows` shows the tail as at most :data:`MAX_TAIL_ROWS` plain rows.

This module is imported on the first delta of an answer: it is not on the
first-prompt path.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agenthicc.tui.conversation_store import StreamCommit, StreamingAnswer

if TYPE_CHECKING:
    from agenthicc.tui.conversation_store import ConversationStore

__all__ = [
    "COMMIT_ROWS",
    "MAX_BLOCK_ROWS",
    "MAX_TAIL_ROWS",
    "PUBLISH_RATE_HZ",
    "AnswerStream",
    "Split",
    "split_blocks",
    "split_committable",
    "tail_rows",
]

#: A block of more than this many rows commits early.
MAX_BLOCK_ROWS = 40
#: ...its first this many rows.
COMMIT_ROWS = 32
#: The widest a row is assumed to be when counting a long line's rows. The real
#: width is the terminal's; this only decides where an over-long block is cut.
ROW_CELLS = 100
#: Rows of the block in progress the live region shows (``…`` stands for the rest).
MAX_TAIL_ROWS = 8
#: The most publications a second: deltas in between join the next one.
PUBLISH_RATE_HZ = 20

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\n]*)$")
_TABLE_ROW = re.compile(r"^ {0,3}\|")
_LIST_ITEM = re.compile(r"^( *)(?:[-*+]|\d{1,9}[.)])(?: |$)")
#: The start of a line that could still become a list item, a fence or text.
_UNDECIDED = re.compile(r" *(?:[-*+]|\d{1,9}[.)]?|[`~]{1,2})?")
_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@dataclass(frozen=True, slots=True)
class Split:
    """An answer cut at a block boundary."""

    committed: str
    """The finished blocks: they will not change."""
    tail: str
    """The block in progress."""
    carry: str
    """What the tail continues in when a long block was cut: the opening line of
    its code fence, or its table header. Render ``carry + tail`` for the block."""


def _rows(length: int) -> int:
    """Rows a line of *length* characters takes at the nominal width."""
    return max(1, -(-length // ROW_CELLS))


def _opens_fence(line: str) -> tuple[str, int] | None:
    found = _FENCE.match(line)
    if found is None:
        return None
    marker = found.group(1)
    if marker[0] == "`" and "`" in found.group(2):
        return None  # an inline span, not a fence
    return marker[0], len(marker)


def _closes_fence(line: str, char: str, size: int) -> bool:
    found = _FENCE.match(line)
    return (
        found is not None
        and found.group(1)[0] == char
        and len(found.group(1)) >= size
        and not found.group(2).strip()
    )


def _marker_indent(line: str) -> int | None:
    found = _LIST_ITEM.match(line)
    return len(found.group(1)) if found is not None else None


def _interrupts_paragraph(line: str) -> bool:
    """A list item that can start in the middle of a paragraph: a bullet, or ``1.``."""
    if _marker_indent(line) is None:
        return False
    item = line.lstrip()
    return item[0] in "-*+" or item.startswith(("1.", "1)"))


class _Scan:
    """One pass over the text: the last place it can be cut, and what the tail continues in."""

    def __init__(self, work: str, base: int, *, paragraphs_only: bool, carry: str) -> None:
        self.work = work
        self.paragraphs_only = paragraphs_only
        self.boundary = base
        self.carry = carry
        # The block in progress: its kind, and its lines as (start, stop, rows).
        self.kind = ""
        self.lines: list[tuple[int, int, int]] = []
        self.rows = 0
        self.fence = ("", 0)
        self.opener = ""
        self.table_head = ""
        self.list_indent = 0
        # A blank line after a list item is a boundary only once the next line
        # shows the item did not continue.
        self.pending_blank: int | None = None

    # ── block bookkeeping ────────────────────────────────────────────────────

    def _reset(self) -> None:
        self.kind = ""
        self.lines = []
        self.rows = 0
        self.pending_blank = None

    def _end(self, at: int, *, blank: bool = False) -> None:
        """The block ended at *at*; it is a boundary unless only whole paragraphs commit."""
        if blank or not self.paragraphs_only:
            self.boundary = at
            self.carry = ""
        self._reset()

    def _add(self, start: int, stop: int, length: int) -> None:
        rows = _rows(length)
        self.lines.append((start, stop, rows))
        self.rows += rows
        if self.kind == "table" and len(self.lines) == 2 and not self.table_head:
            self.table_head = self.work[self.lines[0][0] : stop]
        if not self.paragraphs_only:
            while self.rows > MAX_BLOCK_ROWS:
                self._cut()

    def _cut(self) -> None:
        """A block of more than :data:`MAX_BLOCK_ROWS` rows commits its first :data:`COMMIT_ROWS`."""
        used = 0
        at = self.lines[0][0]
        for index, (start, stop, rows) in enumerate(self.lines):
            if used + rows > COMMIT_ROWS:
                if index == 0:
                    at = self._cut_inside(start)
                break
            used += rows
            at = stop
        self.boundary = at
        self.carry = (
            self.opener if self.kind == "fence" else self.table_head if self.kind == "table" else ""
        )
        # What is left of the block, counted again.
        remaining: list[tuple[int, int, int]] = []
        for start, stop, _before in self.lines:
            if stop <= at:
                continue
            first = max(start, at)
            length = stop - first - (1 if self.work[stop - 1] == "\n" else 0)
            remaining.append((first, stop, _rows(length)))
        self.lines = remaining
        self.rows = sum(rows for _s, _e, rows in remaining)

    def _cut_inside(self, start: int) -> int:
        """Where to cut a single line of more than :data:`COMMIT_ROWS` rows: at a space."""
        limit = start + COMMIT_ROWS * ROW_CELLS
        space = self.work.rfind(" ", start + 1, limit)
        return space + 1 if space > start else limit

    # ── lines ────────────────────────────────────────────────────────────────

    def run(self) -> None:
        work = self.work
        pos = 0
        size = len(work)
        while pos < size:
            newline = work.find("\n", pos)
            complete = newline != -1
            stop = newline + 1 if complete else size
            line = work[pos:newline] if complete else work[pos:]
            if not complete:
                # The line still being written. Once its first characters say
                # what it is (a list item, a table row, text) it ends or
                # continues the block before it like a whole line; until then,
                # and inside a fence, it only counts for the block's rows (an
                # answer with no newline at all must still be cut).
                if line.strip():
                    if self.kind != "fence" and not _UNDECIDED.fullmatch(line):
                        self._line(pos, stop, line)
                    else:
                        if not self.kind:
                            self.kind = "para"
                        self._add(pos, stop, len(line))
                break
            self._line(pos, stop, line)
            pos = stop

    def _line(self, start: int, stop: int, line: str) -> None:
        if self.kind == "fence":
            self._add(start, stop, len(line))
            if _closes_fence(line, *self.fence):
                self._end(stop)
            return
        if not line.strip():
            self._blank(stop)
            return
        if self.pending_blank is not None:
            indent = len(line) - len(line.lstrip())
            marker = _marker_indent(line)
            if (marker is not None and marker <= self.list_indent) or (
                marker is None and indent < 2
            ):
                # The list ended at the blank line: it is the boundary.
                self.boundary, self.carry = self.pending_blank, ""
                self._reset()
            else:
                self.pending_blank = None  # an item's continuation
        if self.kind == "table":
            if _TABLE_ROW.match(line):
                self._add(start, stop, len(line))
                return
            self._end(start)
        elif self.kind == "list":
            marker = _marker_indent(line)
            if marker is not None and marker <= self.list_indent:
                self._end(start)  # the item before it is complete
            else:
                self._add(start, stop, len(line))
                return
        elif self.kind == "para":
            if _opens_fence(line) is not None or _interrupts_paragraph(line):
                self._end(start)  # a fence or a list starts a block of its own
            else:
                self._add(start, stop, len(line))
                return
        self._begin(start, stop, line)

    def _blank(self, stop: int) -> None:
        if self.kind == "list":
            if self.pending_blank is None:
                self.pending_blank = stop
        elif self.kind:
            self._end(stop, blank=True)
        else:
            self.boundary, self.carry = stop, ""

    def _begin(self, start: int, stop: int, line: str) -> None:
        opened = _opens_fence(line)
        if opened is not None:
            self.kind, self.fence = "fence", opened
            self.opener = line + "\n"
        elif _TABLE_ROW.match(line):
            self.kind = "table"
            self.table_head = ""
        elif _marker_indent(line) is not None:
            self.kind = "list"
            self.list_indent = _marker_indent(line) or 0
        else:
            self.kind = "para"
        self._add(start, stop, len(line))


def split_blocks(text: str, *, paragraphs_only: bool = False, carry: str = "") -> Split:
    """Cut *text* after the last block that is finished.

    A block is finished by a blank line outside a code fence; by the closing of
    its fence; by the next item of a list, or the end of it; or by the first line
    that is not a row of its ``|`` table. Never inside any of those. A block of
    more than :data:`MAX_BLOCK_ROWS` rows commits its first :data:`COMMIT_ROWS`
    (a long line counts as several rows), and the *carry* it leaves says what its
    rest continues in. With *paragraphs_only* nothing but a blank line cuts.

    *carry* is the carry of an earlier split of the same answer: *text* is what
    followed it. The cost is linear in *text*.
    """
    work = carry + text
    base = len(carry)
    scan = _Scan(work, base, paragraphs_only=paragraphs_only, carry=carry)
    scan.run()
    boundary = max(scan.boundary, base)
    return Split(work[base:boundary], work[boundary:], scan.carry if boundary > base else carry)


def split_committable(text: str) -> tuple[str, str]:
    """``(committed, tail)``: *text* cut after its last finished block (UXR-03 FR-3)."""
    split = split_blocks(text)
    return split.committed, split.tail


class AnswerStream:
    """The answer of one message while the model writes it.

    Deltas arrive many times a second; at most :data:`PUBLISH_RATE_HZ` times a
    second the stream cuts what it holds, hands the finished blocks to the
    store (:meth:`ConversationStore.emit_stream_commit`) and publishes the tail.
    Text committed is dropped, so what is held and what is scanned stay as small
    as the block in progress.
    """

    def __init__(
        self,
        store: ConversationStore,
        turn_id: str,
        *,
        paragraphs_only: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._turn_id = turn_id
        self._paragraphs_only = paragraphs_only
        self._clock = clock
        self._interval = 1.0 / PUBLISH_RATE_HZ
        self._pending = ""
        self._committed = 0
        self._carry = ""
        self._started = False
        self._last_publish = float("-inf")
        self._timer: asyncio.TimerHandle | None = None

    def push(self, delta: str) -> None:
        if not self._started:
            # The final text event is stripped: offsets count from its first character.
            delta = delta.lstrip()
            if not delta:
                return
            self._started = True
        self._pending += delta
        now = self._clock()
        wait = self._interval - (now - self._last_publish)
        if wait <= 0:
            self._publish(now)
        elif self._timer is None:
            self._schedule(wait)

    def close(self) -> None:
        """Stop: no publication follows, and what was not published is dropped."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self, wait: float) -> None:
        try:
            self._timer = asyncio.get_running_loop().call_later(wait, self._on_timer)
        except RuntimeError:
            pass  # no loop to wait on (a synchronous caller): the next delta publishes

    def _on_timer(self) -> None:
        self._timer = None
        self._publish(self._clock())

    def _publish(self, now: float) -> None:
        self._last_publish = now
        split = split_blocks(
            self._pending, paragraphs_only=self._paragraphs_only, carry=self._carry
        )
        store = self._store
        if split.committed:
            commit = StreamCommit(
                self._turn_id,
                self._committed,
                split.committed,
                self._carry + split.committed,
                split.carry,
            )
            self._committed += len(split.committed)
            self._pending, self._carry = split.tail, split.carry
            store.emit_stream_commit(commit)
        # With whole paragraphs only there is no tail to draw.
        tail = "" if self._paragraphs_only else self._pending
        store.publish_answer(StreamingAnswer(self._turn_id, self._committed, tail), now)


def _wrap(line: str, cols: int) -> list[str]:
    """*line* cut into rows of at most *cols* cells."""
    from rich.cells import cell_len

    if cell_len(line) <= cols:
        return [line]
    rows: list[str] = []
    current: list[str] = []
    used = 0
    for char in line:
        width = cell_len(char)
        if used + width > cols and current:
            rows.append("".join(current))
            current, used = [], 0
        current.append(char)
        used += width
    rows.append("".join(current))
    return rows


def tail_rows(tail: str, cols: int, *, max_rows: int = MAX_TAIL_ROWS) -> list[str]:
    """The block in progress as at most *max_rows* markup rows: plain, the last ones.

    ``…`` takes the first row when earlier rows of the block are left out. Only
    the end of the tail is wrapped, so the cost does not depend on its length.
    """
    from rich.markup import escape

    from agenthicc.tui.theme import glyphs, palette

    width = max(1, cols)
    # More than max_rows rows can never show: the end of the text is enough.
    budget = max_rows * width * 2
    text = tail[-(budget + 1) :].rstrip("\n")
    clipped = len(tail) > budget + 1 or len(text) > budget
    text = _CONTROL.sub("", text[-budget:].expandtabs(4))
    rows: list[str] = []
    for line in text.split("\n"):
        rows.extend(_wrap(line, width))
    more = clipped or len(rows) > max_rows
    if more:
        rows = rows[-(max_rows - 1) :]
    shown = [escape(row) for row in rows]
    if more:
        muted = palette().muted
        mark = glyphs().ellipsis
        shown.insert(0, f"[{muted}]{mark}[/]" if muted not in ("", "none") else mark)
    return shown
