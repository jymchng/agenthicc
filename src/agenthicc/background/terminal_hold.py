"""A background session stays alive, idle, for the terminals its agent started (COMM-06).

A detached worker used to finish the moment its agent ended its turn, and
finishing stops every terminal.  A command the agent had started with
``background: true`` was killed, and nobody was left to tell the agent anyway.
The hold is the missing piece: while a one-shot terminal of the session still
runs, the worker does not finalize.  It waits for the terminal manager to report
a change, and when a terminal reaches a final state it wakes the agent through
the same notice and wake path the interactive session uses.

Everything here is bounded.  The wait for the next terminal has a limit, the
number of wake turns has a limit, the worker's own wall timeout still applies,
and a stopped or deleted session ends the hold at once.  A hold that runs out
stops the terminals and says so (:func:`deliver_hold_expiry`).

The module holds the decisions and the loop; ``background/worker.py`` supplies
the callbacks that touch the session record and run a turn.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

from agenthicc.background.terminals import TerminalRecord, redact_text
from agenthicc.subagents.delivery import (
    NoticeSource,
    PendingNotice,
    deliver_notices,
    terminal_notice,
    wake_turn_key,
)

if TYPE_CHECKING:
    from agenthicc.background.terminals import TerminalManager
    from agenthicc.runners.session_context import SessionContext
    from agenthicc.subagents.delivery import JournalNoticeSource

__all__ = [
    "HOLD_POLL_S",
    "HoldEnd",
    "HoldLimits",
    "HoldResult",
    "deliver_hold_expiry",
    "held_terminals",
    "hold_activity",
    "hold_open",
    "stop_held",
    "worker_notice_source",
]

#: How often a hold looks at whether its session was stopped, and at the clock.  It
#: is not how a terminal is noticed: the manager's change signal wakes the loop at once.
HOLD_POLL_S = 1.0
_LABEL_CHARS = 48
_NAMED_TERMINALS = 4
_STOP_REASON = "the session's idle-wait limit ended"


class HoldEnd(StrEnum):
    """How a hold ended."""

    #: Nothing is left to wait for: no one-shot terminal runs and no notice is pending.
    RELEASED = "released"
    #: A limit ran out. The session stops the terminals that still run.
    EXPIRED = "expired"
    #: The session was cancelled, deleted or taken over. The session finalizes now.
    LOST = "lost"


@dataclass(frozen=True)
class HoldLimits:
    """The bounds of one hold; all of them are mandatory."""

    #: The longest the session waits, idle, for the next terminal to end.
    max_idle_s: float
    #: The most wake turns the hold runs.
    max_wakes: int
    #: Where the worker's wall timeout ends, on the hold's clock; ``None`` for no timeout.
    wall_deadline: float | None = None


@dataclass(frozen=True)
class HoldResult:
    """Why a hold ended, in words the session record and the agent can show."""

    end: HoldEnd
    reason: str = ""
    wakes: int = 0


def held_terminals(manager: TerminalManager) -> list[TerminalRecord]:
    """The terminals that keep a session open: running, one-shot, and the session's own.

    A service is never one of them. It runs for as long as the session does and
    ends with it; its unexpected exit is announced only while the session is alive
    for another reason.  Records come from the manager's own session only, so a
    terminal of another session in the same project does not hold this one.
    """
    return sorted(
        (
            record
            for record in manager.list_records()
            if record.active and record.lifecycle != "service"
        ),
        key=lambda record: record.created_at,
    )


def _label(record: TerminalRecord) -> str:
    return redact_text(record.label, limit=_LABEL_CHARS)


def hold_activity(records: Sequence[TerminalRecord]) -> str:
    """The activity a held session shows: what it is idle for."""
    if len(records) == 1:
        record = records[0]
        return f"Idle, waiting for terminal {record.terminal_id} ({_label(record)})"
    named = ", ".join(record.terminal_id for record in records[:_NAMED_TERMINALS])
    extra = len(records) - _NAMED_TERMINALS
    suffix = f" and {extra} more" if extra > 0 else ""
    return f"Idle, waiting for {len(records)} terminals: {named}{suffix}"


def worker_notice_source(session: SessionContext) -> JournalNoticeSource | None:
    """The notice source a background session's turns are bound to, or ``None``.

    It is the source the interactive session builds (``TUISession._install_subagent_notices``),
    so a terminal that ends is delivered at the same boundaries and recorded under the
    same message id.  There is none when terminals are off or the conversation is not
    journaled, and the worker then neither holds nor promises a notice.
    """
    from agenthicc.memory.journaled import JournaledShortTermMemory
    from agenthicc.subagents.communication import registry_for_session
    from agenthicc.subagents.delivery import JournalNoticeSource

    manager = session.terminal_manager
    conversation = session.session_conversation
    if (
        manager is None
        or not manager.enabled
        or conversation is None
        or not isinstance(conversation.memory, JournaledShortTermMemory)
    ):
        return None
    registry = registry_for_session(session.session_id, session.app_state.conversation)
    return JournalNoticeSource(conversation.journal, registry, terminals=manager)


async def hold_open(
    manager: TerminalManager,
    source: NoticeSource,
    *,
    limits: HoldLimits,
    owned: Callable[[], bool],
    announce: Callable[[str], None],
    wake: Callable[[str], Awaitable[bool]],
    serve_inputs: Callable[[], Awaitable[bool]],
    clock: Callable[[], float] = time.monotonic,
) -> HoldResult:
    """Wait, idle, until the session has nothing left to wait for.

    Each pass reads the state with no ``await`` between the read and the wait, and
    the change signal is subscribed once for the whole hold, so a terminal that ends
    at any point is seen: either the pass finds it, or it sets the event the wait
    is about to read.  The timeout is only for the stop check and the limits.

    *owned* says whether this worker still owns the session (not cancelled, deleted
    or taken over).  *announce* shows what the session is idle for, or ``""`` when
    it is not idle.  *wake* runs a turn that delivers the notices for the given turn
    key and returns whether it ran.  *serve_inputs* runs the operator's queued
    messages and returns whether it ran any.
    """
    changed = asyncio.Event()
    unsubscribe = manager.changed.subscribe(changed.set)
    wakes = 0
    idle_since = clock()
    try:
        while True:
            changed.clear()
            if not owned():
                return HoldResult(HoldEnd.LOST, "the session was stopped", wakes)
            finished = [notice for notice in source.claim() if notice.kind == "terminal"]
            if finished:
                if wakes >= limits.max_wakes:
                    return HoldResult(
                        HoldEnd.EXPIRED,
                        f"the agent had already been woken {wakes} times for finished "
                        "terminals (background.terminal_hold_max_wakes)",
                        wakes,
                    )
                announce("")
                if not await wake(wake_turn_key(notice.message_id for notice in finished)):
                    return HoldResult(
                        HoldEnd.EXPIRED,
                        "the notice of a finished terminal could not be delivered to the agent",
                        wakes,
                    )
                wakes += 1
                idle_since = clock()
                continue
            held = held_terminals(manager)
            if not held:
                return HoldResult(HoldEnd.RELEASED, wakes=wakes)
            idle_deadline = idle_since + limits.max_idle_s
            deadline, reason = (
                (limits.wall_deadline, "the session's wall timeout ended")
                if limits.wall_deadline is not None and limits.wall_deadline < idle_deadline
                else (
                    idle_deadline,
                    f"it had waited {limits.max_idle_s:g} seconds for a terminal to end "
                    "(background.terminal_hold_max_s)",
                )
            )
            remaining = deadline - clock()
            if remaining <= 0:
                return HoldResult(HoldEnd.EXPIRED, reason, wakes)
            announce(hold_activity(held))
            if await serve_inputs():
                idle_since = clock()
                continue
            try:
                await asyncio.wait_for(changed.wait(), timeout=min(remaining, HOLD_POLL_S))
            except TimeoutError:
                pass
    finally:
        unsubscribe()


async def stop_held(manager: TerminalManager) -> list[TerminalRecord]:
    """Stop every terminal that still holds the session; return their final records."""
    stopped = held_terminals(manager)
    for record in stopped:
        await manager.stop(record.terminal_id, reason=_STOP_REASON)
    finals = (manager.get(record.terminal_id) for record in stopped)
    return [record for record in finals if record is not None]


def _expiry_text(record: TerminalRecord, reason: str) -> str:
    return (
        f"The background session stopped terminal {record.terminal_id} ({_label(record)}) "
        f"and finished without its result, because {reason}. Start it again, with a longer "
        "limit if it needs one, only if its result is still needed.\n" + terminal_notice(record)
    )


def deliver_hold_expiry(
    session: SessionContext, records: Sequence[TerminalRecord], reason: str
) -> int:
    """Record, in the conversation, that a hold stopped these terminals; return how many.

    The notice carries the id ``terminal:<id>:<state>`` that a finished terminal's
    notice carries, so it is written once, and it is in the journal when the session
    is resumed: the agent reads what became of its command instead of finding it gone.
    """
    from agenthicc.memory.journaled import JournaledShortTermMemory

    conversation = session.session_conversation
    manager = session.terminal_manager
    if (
        conversation is None
        or manager is None
        or not conversation.tool_history_recovery.provider_ready
        or not isinstance(conversation.memory, JournaledShortTermMemory)
    ):
        return 0
    journal = conversation.journal
    notices = tuple(
        PendingNotice(
            message_id,
            "terminal",
            "",
            _expiry_text(record, reason),
            f"Terminal stopped at the hold limit — {_label(record)} · {record.terminal_id}",
            record.finished_at or time.time(),
            partial(manager.observe, record.terminal_id),
            record.state.value,
        )
        for record in records
        if not journal.has_message_id(
            message_id := f"terminal:{record.terminal_id}:{record.state.value}"
        )
    )
    deliver_notices(notices, conversation.memory, session.app_state.conversation)
    return len(notices)
