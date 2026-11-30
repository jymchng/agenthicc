"""A background session stays alive, idle, for the work its agent started (COMM-06, SUBAGENT-35).

A detached worker used to finish the moment its agent ended its turn, and
finishing stops every terminal.  A command the agent had started with
``background: true`` was killed, and nobody was left to tell the agent anyway.
A subagent pool the agent had started in the background met the same end: the
process that owned its tasks was gone before its results could be delivered.
The hold is the missing piece: while a one-shot terminal or a background pool of
the session still runs, the worker does not finalize.  It waits, and when that
work reaches a final state it wakes the agent through the same notice and wake
path the interactive session uses.

One hold covers both kinds of work, with one set of bounds.  The wait for the
next thing to finish has a limit, the number of wake turns has a limit, the
worker's own wall timeout still applies, and a stopped or deleted session ends
the hold at once.  A hold that runs out stops the terminals, cancels the pools
and says so (:func:`deliver_hold_expiry`).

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
    from agenthicc.subagents.communication import PoolContinuationRegistry, PoolHandle
    from agenthicc.subagents.delivery import JournalNoticeSource

__all__ = [
    "HOLD_POLL_S",
    "HoldEnd",
    "HoldLimits",
    "HoldResult",
    "IdleWork",
    "deliver_hold_expiry",
    "held_pools",
    "held_terminals",
    "held_work",
    "hold_activity",
    "hold_open",
    "stop_held",
    "worker_notice_source",
]

#: How often a hold looks at whether its session was stopped, at the clock, and at the
#: journal.  It is not how a terminal or a pool is noticed: the terminal manager's change
#: signal and the end of a pool's task wake the loop at once.  A worker of a pool that
#: finished while its pool still runs, or a question, is noticed by this look.
HOLD_POLL_S = 1.0
_LABEL_CHARS = 48
_NAMED = 4
_STOP_REASON = "the session's idle-wait limit ended"
#: How long a stopped pool is given to wind its workers down before its task is cancelled.
_POOL_STOP_GRACE_S = 30.0
_POOL_NOTICE_PREFIX = "subagent-pool-hold-expired:"


class HoldEnd(StrEnum):
    """How a hold ended."""

    #: Nothing is left to wait for: no one-shot terminal or background pool runs and no
    #: notice is pending.
    RELEASED = "released"
    #: A limit ran out. The session stops the terminals and the pools that still run.
    EXPIRED = "expired"
    #: The session was cancelled, deleted or taken over. The session finalizes now.
    LOST = "lost"


@dataclass(frozen=True)
class HoldLimits:
    """The bounds of one hold; all of them are mandatory."""

    #: The longest the session waits, idle, for the next terminal or pool to finish.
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


@dataclass(frozen=True)
class IdleWork:
    """What keeps a background session open: its running terminals and background pools."""

    terminals: tuple[TerminalRecord, ...] = ()
    pools: tuple[PoolHandle, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.terminals or self.pools)

    @property
    def names(self) -> str:
        """The work in a sentence: ``term-ab12``, ``subagent pool 1a2b3c4d`` and so on."""
        parts = [record.terminal_id for record in self.terminals]
        parts += [f"subagent pool {handle.pool_id[:8]}" for handle in self.pools]
        return ", ".join(parts)

    @property
    def noun(self) -> str:
        """What the session waited for, for a reason that must read after "waited for"."""
        terminals = "a terminal" if len(self.terminals) == 1 else "terminals"
        pools = "a subagent pool" if len(self.pools) == 1 else "subagent pools"
        if self.terminals and self.pools:
            return f"{terminals} and {pools}"
        return terminals if self.terminals else pools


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


def held_pools(registry: PoolContinuationRegistry) -> list[PoolHandle]:
    """The pools that keep a session open: backgrounded, still running, and the session's own.

    A pool that is still a foreground tool call is not one of them: its parent turn is
    waiting on it, so the session is not idle.  A pool a workflow phase owns is not one
    either: the phase's own delivery waits for it.  The registry is the session's, so a
    pool of another session never appears.
    """
    return [
        handle
        for handle in registry.handles()
        if handle.backgrounded and handle.phase_owner is None and not handle.task.done()
    ]


def held_work(manager: TerminalManager | None, registry: PoolContinuationRegistry) -> IdleWork:
    """Everything that keeps the session open right now."""
    return IdleWork(
        tuple(held_terminals(manager)) if manager is not None else (),
        tuple(held_pools(registry)),
    )


def _label(record: TerminalRecord) -> str:
    return redact_text(record.label, limit=_LABEL_CHARS)


def _terminal_phrase(records: Sequence[TerminalRecord]) -> str:
    if len(records) == 1:
        record = records[0]
        return f"terminal {record.terminal_id} ({_label(record)})"
    named = ", ".join(record.terminal_id for record in records[:_NAMED])
    extra = len(records) - _NAMED
    suffix = f" and {extra} more" if extra > 0 else ""
    return f"{len(records)} terminals: {named}{suffix}"


def _pool_phrase(handles: Sequence[PoolHandle]) -> str:
    if len(handles) == 1:
        handle = handles[0]
        count = len(handle.pool.state.workers) if handle.pool is not None else 0
        size = f" ({count} worker{'s' if count != 1 else ''})" if count else ""
        return f"subagent pool {handle.pool_id[:8]}{size}"
    named = ", ".join(handle.pool_id[:8] for handle in handles[:_NAMED])
    extra = len(handles) - _NAMED
    suffix = f" and {extra} more" if extra > 0 else ""
    return f"{len(handles)} subagent pools: {named}{suffix}"


def hold_activity(work: IdleWork) -> str:
    """The activity a held session shows: what it is idle for."""
    phrases = []
    if work.terminals:
        phrases.append(_terminal_phrase(work.terminals))
    if work.pools:
        phrases.append(_pool_phrase(work.pools))
    return "Idle, waiting for " + " and ".join(phrases)


def worker_notice_source(session: SessionContext) -> JournalNoticeSource | None:
    """The notice source a background session's turns are bound to, or ``None``.

    It is the source the interactive session builds (``TUISession._install_subagent_notices``),
    so a terminal or a pool that ends is delivered at the same boundaries and recorded under
    the same message id.  Terminals are announced through it only when the session has an
    enabled terminal manager.  There is none when the conversation is not journaled, and the
    worker then neither holds nor promises a notice.
    """
    from agenthicc.memory.journaled import JournaledShortTermMemory
    from agenthicc.subagents.communication import registry_for_session
    from agenthicc.subagents.delivery import JournalNoticeSource

    manager = session.terminal_manager
    conversation = session.session_conversation
    if conversation is None or not isinstance(conversation.memory, JournaledShortTermMemory):
        return None
    registry = registry_for_session(session.session_id, session.app_state.conversation)
    return JournalNoticeSource(
        conversation.journal,
        registry,
        terminals=manager if manager is not None and manager.enabled else None,
    )


async def _wait_for_change(
    changed: asyncio.Event, pools: Sequence[PoolHandle], timeout: float
) -> None:
    """Sleep until a terminal changes, a pool's task ends, or *timeout* seconds pass."""
    signal = asyncio.ensure_future(changed.wait())
    try:
        await asyncio.wait(
            {signal, *(handle.task for handle in pools)},
            timeout=timeout,
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        signal.cancel()
        await asyncio.gather(signal, return_exceptions=True)


async def hold_open(
    manager: TerminalManager | None,
    registry: PoolContinuationRegistry,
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
    the terminal manager's change signal is subscribed once for the whole hold, so a
    terminal that ends at any point is seen: either the pass finds it, or it sets the
    event the wait is about to read.  A pool is waited for through its own task, which
    needs no signal.  The timeout is only for the stop check, the limits and the
    notices that have no signal (a pool's worker that finished while the pool runs).

    *owned* says whether this worker still owns the session (not cancelled, deleted
    or taken over).  *announce* shows what the session is idle for, or ``""`` when
    it is not idle.  *wake* runs a turn that delivers the notices for the given turn
    key and returns whether it ran.  *serve_inputs* runs the operator's queued
    messages and returns whether it ran any.
    """
    changed = asyncio.Event()
    unsubscribe = manager.changed.subscribe(changed.set) if manager is not None else None
    wakes = 0
    idle_since = clock()
    try:
        while True:
            changed.clear()
            if not owned():
                return HoldResult(HoldEnd.LOST, "the session was stopped", wakes)
            pending = source.claim()
            if pending:
                if wakes >= limits.max_wakes:
                    return HoldResult(
                        HoldEnd.EXPIRED,
                        f"the agent had already been woken {wakes} times for finished "
                        "terminals and subagent pools (background.idle_hold_max_wakes)",
                        wakes,
                    )
                announce("")
                if not await wake(wake_turn_key(notice.message_id for notice in pending)):
                    return HoldResult(
                        HoldEnd.EXPIRED,
                        "the notice of finished work could not be delivered to the agent",
                        wakes,
                    )
                wakes += 1
                idle_since = clock()
                continue
            work = held_work(manager, registry)
            if not work:
                return HoldResult(HoldEnd.RELEASED, wakes=wakes)
            idle_deadline = idle_since + limits.max_idle_s
            deadline, reason = (
                (limits.wall_deadline, "the session's wall timeout ended")
                if limits.wall_deadline is not None and limits.wall_deadline < idle_deadline
                else (
                    idle_deadline,
                    f"it had waited {limits.max_idle_s:g} seconds for {work.noun} to finish "
                    "(background.idle_hold_max_s)",
                )
            )
            remaining = deadline - clock()
            if remaining <= 0:
                return HoldResult(HoldEnd.EXPIRED, reason, wakes)
            announce(hold_activity(work))
            if await serve_inputs():
                idle_since = clock()
                continue
            await _wait_for_change(changed, work.pools, min(remaining, HOLD_POLL_S))
    finally:
        if unsubscribe is not None:
            unsubscribe()


async def _stop_pool(handle: PoolHandle) -> None:
    """Abort every worker of *handle*'s pool and wait, bounded, for its task to end."""
    if handle.pool is not None:
        handle.pool.request_pool_stop(mode="abort", source="background_hold", reason=_STOP_REASON)
        if not handle.task.done():
            await asyncio.wait({handle.task}, timeout=_POOL_STOP_GRACE_S)
    if not handle.task.done():
        handle.task.cancel()
        await asyncio.gather(handle.task, return_exceptions=True)


async def stop_held(
    manager: TerminalManager | None, registry: PoolContinuationRegistry
) -> IdleWork:
    """Stop every terminal and pool that still holds the session; return what was stopped.

    The terminals come back as their final records, the pools as the handles whose tasks
    have ended.
    """
    work = held_work(manager, registry)
    if manager is not None:
        for record in work.terminals:
            await manager.stop(record.terminal_id, reason=_STOP_REASON)
    for handle in work.pools:
        await _stop_pool(handle)
    finals = (
        manager.get(record.terminal_id) if manager is not None else None
        for record in work.terminals
    )
    return IdleWork(tuple(record for record in finals if record is not None), work.pools)


def _expiry_text(record: TerminalRecord, reason: str) -> str:
    return (
        f"The background session stopped terminal {record.terminal_id} ({_label(record)}) "
        f"and finished without its result, because {reason}. Start it again, with a longer "
        "limit if it needs one, only if its result is still needed.\n" + terminal_notice(record)
    )


def _pool_expiry_text(handle: PoolHandle, reason: str) -> str:
    pool_id = handle.pool_id[:128]
    return (
        f"The background session stopped subagent pool {pool_id} and finished without waiting "
        f"for its results, because {reason}. Call "
        f'collect_subagent_results(pool_id="{pool_id}") to read what finished before the '
        "stop. Start an unfinished task again with spawn_subagents, with a longer limit if it "
        "needs one, only if it is still needed: a worker that did not finish may have left "
        "partial changes."
    )


def deliver_hold_expiry(session: SessionContext, stopped: IdleWork, reason: str) -> int:
    """Record, in the conversation, that a hold stopped this work; return how many notices.

    A terminal's notice carries the id ``terminal:<id>:<state>`` that a finished terminal's
    notice carries, a pool's carries ``subagent-pool-hold-expired:<pool id>``, so each is
    written once, and each is in the journal when the session is resumed: the agent reads
    what became of its command or its pool instead of finding it gone.
    """
    from agenthicc.memory.journaled import JournaledShortTermMemory

    conversation = session.session_conversation
    manager = session.terminal_manager
    if (
        conversation is None
        or not conversation.tool_history_recovery.provider_ready
        or not isinstance(conversation.memory, JournaledShortTermMemory)
    ):
        return 0
    journal = conversation.journal
    now = time.time()
    notices: list[PendingNotice] = []
    for record in stopped.terminals:
        message_id = f"terminal:{record.terminal_id}:{record.state.value}"
        if manager is None or journal.has_message_id(message_id):
            continue
        notices.append(
            PendingNotice(
                message_id,
                "terminal",
                "",
                _expiry_text(record, reason),
                f"Terminal stopped at the hold limit — {_label(record)} · {record.terminal_id}",
                record.finished_at or now,
                partial(manager.observe, record.terminal_id),
                record.state.value,
            )
        )
    for handle in stopped.pools:
        message_id = _POOL_NOTICE_PREFIX + handle.pool_id[:128]
        if journal.has_message_id(message_id):
            continue
        notices.append(
            PendingNotice(
                message_id,
                "worker",
                handle.pool_id,
                _pool_expiry_text(handle, reason),
                f"Subagent pool stopped at the hold limit — pool {handle.pool_id[:8]}",
                now,
            )
        )
    deliver_notices(tuple(notices), conversation.memory, session.app_state.conversation)
    return len(notices)
