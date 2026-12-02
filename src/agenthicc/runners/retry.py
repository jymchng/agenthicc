"""Shared transport-retry helper with scoped memory recovery (PRD-126/182).

``run_with_transport_retry`` handles atomic/stateless calls and remains
available to workflow phases, composite calls, direct TUI turns, and subagent
workers. It snapshots the conversation memory before each callable attempt and
restores it on a transient network error. Multi-step streaming callers can
provide a checkpoint for the latest committed provider step, allowing
agenthicc to retry with installed lauren-ai versions that have no internal
provider-step retry loop.

Bounds and safety:

- **max_retries** — hard attempt cap.
- **max_total_duration_s** — wall-clock ceiling of one retry episode, counted from its
  first failure (:class:`RetryWindow`; 0 = off). Time spent working before the first
  failure never counts against it, and a caller that sees the provider answer again
  closes the window, so the next failure starts a new episode (UXR-06).
- **deadline_monotonic** — absolute ``time.monotonic()`` deadline; when a turn
  timeout wraps the caller, this prevents scheduling a retry that cannot
  meaningfully run before the timeout fires.
- **jitter** — spreads simultaneous retries to avoid a thundering herd.
- **reset_fns** — side-effect rollback callbacks (e.g. approval-state reset)
  invoked after the memory restore, before the next attempt.
- **on_retry** — observability callback (sync or async) fired once per retry.
- **on_irrecoverable_retry** — separate observability callback for the bounded
  provider-4xx recovery budget.

``CancelledError`` / ``KeyboardInterrupt`` are never retried. Permanent
provider errors may use the separate ``irrecoverable_error_max_retries``
budget; after that budget is exhausted they propagate to the workflow owner.
Unknown/local errors propagate immediately.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agenthicc.runners.failure_kinds import exception_chain, optional_attribute
from agenthicc.runners.failure_trace import record_advisory_failure
from agenthicc.runners.agent_turn import (
    _is_irrecoverable_provider_error,
    _is_transient_network_error,
)

if TYPE_CHECKING:
    from lauren_ai._memory import ShortTermMemory

__all__ = ["RetryConfig", "RetryWindow", "retry_time_left", "run_with_transport_retry"]

#: Minimum execution window (seconds) that must remain before a turn-timeout
#: deadline for a retry to be worth scheduling.
_MIN_EXEC_WINDOW_S: float = 2.0


def _finite_seconds(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return None


def _retry_after_seconds(exc: BaseException) -> float | None:
    """Return a finite, non-negative provider retry-after hint, if present.

    Read from a ``retry_after`` attribute anywhere in the exception chain, and from the
    ``Retry-After`` header of the HTTP response the provider's SDK attached to it: lauren-ai
    wraps a 429 without copying the header, so the header is where the provider's number is.
    """
    for candidate in exception_chain(exc):
        value = _finite_seconds(optional_attribute(candidate, "retry_after"))
        if value is not None:
            return value
        headers = optional_attribute(optional_attribute(candidate, "response"), "headers")
        header = optional_attribute(headers, "get")
        if callable(header):
            value = _finite_seconds(header("retry-after"))
            if value is not None:
                return value
    return None


class RetryWindow:
    """The wall-clock window of one retry episode: open from its first failure.

    :func:`run_with_transport_retry` opens it at the first failure and measures
    ``max_total_duration_s`` from there. The owner of the call closes it when the provider
    answers again (:meth:`close`), so a turn that recovered and failed again later gets a
    whole window for the new episode. A call with no owner keeps one window for its length.
    """

    def __init__(self) -> None:
        self._opened: float | None = None

    def open(self) -> None:
        """A request failed: the window starts at the first failure and stays open."""
        if self._opened is None:
            self._opened = time.monotonic()

    def close(self) -> None:
        """The provider answered: the episode is over."""
        self._opened = None

    def elapsed(self) -> float:
        """Seconds since the episode's first failure; ``0`` while no episode is open."""
        return 0.0 if self._opened is None else time.monotonic() - self._opened


def retry_time_left(max_total_s: float, window: RetryWindow) -> float | None:
    """Seconds before *window* reaches the ceiling *max_total_s*, or ``None`` with no ceiling."""
    if max_total_s <= 0:
        return None
    return max(0.0, max_total_s - window.elapsed())


@dataclass(frozen=True)
class RetryConfig:
    """Bounds for ``run_with_transport_retry``.

    :param max_retries: Maximum retry attempts after the first try.  ``0``
        disables retry (one attempt only).
    :param irrecoverable_error_max_retries: Maximum retries for
        provider-originated permanent HTTP errors. ``0``
        preserves immediate propagation.
    :param base_delay_s: First backoff delay; doubles each attempt.
    :param max_total_duration_s: Wall-clock ceiling of one retry episode, from its first
        failure. ``0.0`` = no cap (bounded only by ``max_retries`` × per-call timeout).
    :param jitter: When ``True``, each delay is multiplied by a random factor
        in ``[0.75, 1.25]`` to avoid synchronised retries.
    """

    max_retries: int = 10
    base_delay_s: float = 1.0
    max_total_duration_s: float = 0.0
    jitter: bool = True
    # Appended after the original fields so positional construction remains
    # compatible with callers of this public dataclass.
    irrecoverable_error_max_retries: int = 0


async def run_with_transport_retry(
    turn_fn: Callable[[], Awaitable[None]],
    *,
    config: RetryConfig,
    memory: ShortTermMemory | None = None,
    deadline_monotonic: float | None = None,
    on_retry: Callable[[int, int, float, BaseException], Awaitable[None] | None] | None = None,
    reset_fns: Sequence[Callable[[], None]] = (),
    checkpoint_provider: Callable[[], object | None] | None = None,
    on_irrecoverable_retry: (
        Callable[[int, int, float, BaseException], Awaitable[None] | None] | None
    ) = None,
    session_id: str = "",
    window: RetryWindow | None = None,
) -> None:
    """Run *turn_fn* with scoped retry on transient and permanent provider errors.

    :param turn_fn: Zero-arg coroutine performing one full agent turn.  It is
        responsible for any memory mutation. For atomic callables, the
        snapshot/restore here guarantees each attempt sees a clean history.
        A multi-step caller must provide ``checkpoint_provider`` and advance it
        only after a committed step.
    :param config: Retry bounds.
    :param memory: ``ShortTermMemory`` to snapshot/restore.  When ``None`` (or
        lacking ``snapshot``/``restore``) no rollback is performed — retry
        still works for stateless callables.
    :param deadline_monotonic: Optional absolute ``time.monotonic()`` deadline;
        a retry is skipped (error re-raised) if it could not run before it.
    :param on_retry: Optional callback ``(attempt, max_retries, delay, exc)``
        fired before each transient backoff sleep. May be sync or async.
    :param on_irrecoverable_retry: Optional callback with the same signature
        for permanent provider retries. Keeping this separate preserves the
        existing callback contract and allows a distinct UI event.
    :param session_id: The session whose diagnostics log records a rollback callback that
        failed (it never stops the retry); empty records the warning line only.
    :param window: The episode's clock. A caller that closes it when the provider answers (and
        reads it for the time left) passes its own; by default the call has one of its own.
    :param reset_fns: Side-effect rollback callbacks run after memory restore.
    :param checkpoint_provider: Optional callback returning the latest safe
        snapshot. When supplied, transient retry restores this snapshot rather
        than the snapshot taken before the whole callable. This is required
        when a callable contains multiple internally committed steps.
    :raises BaseException: The last error when either retry budget is
        exhausted, or immediately for cancellation/unknown errors.
    """
    episode = window if window is not None else RetryWindow()
    can_snapshot = memory is not None and hasattr(memory, "snapshot") and hasattr(memory, "restore")

    transient_retries = 0
    irrecoverable_retries = 0

    while True:
        snapshot = memory.snapshot() if can_snapshot else None  # type: ignore[union-attr]

        try:
            await turn_fn()
            return

        except (asyncio.CancelledError, KeyboardInterrupt):
            raise

        except BaseException as exc:  # noqa: BLE001
            is_transient = _is_transient_network_error(exc)
            is_irrecoverable = _is_irrecoverable_provider_error(exc)
            if is_transient:
                retry_number = transient_retries + 1
                retry_limit = config.max_retries
                transient_retries += 1
                callback = on_retry
            elif is_irrecoverable:
                retry_number = irrecoverable_retries + 1
                retry_limit = config.irrecoverable_error_max_retries
                irrecoverable_retries += 1
                callback = on_irrecoverable_retry
            else:
                raise

            episode.open()
            if retry_number > retry_limit:
                raise

            # 1. Roll back only the uncommitted portion. A step-aware caller
            # advances this checkpoint after each committed provider step;
            # falling back to the attempt snapshot preserves old atomic-call
            # behavior for stateless/one-shot users of this helper.
            recovery_snapshot = (
                checkpoint_provider() if checkpoint_provider is not None else snapshot
            )
            if recovery_snapshot is not None and memory is not None:
                memory.restore(recovery_snapshot)

            # 2. Roll back side effects (approval state, etc.).
            for fn in reset_fns:
                try:
                    fn()
                except Exception as reset_exc:  # noqa: BLE001 - the retry still proceeds
                    # A rollback that failed means the retry may repeat a side effect: say so.
                    record_advisory_failure(
                        "retry.reset_side_effects", reset_exc, session_id=session_id
                    )

            # 3. Compute backoff with optional jitter.
            delay = config.base_delay_s * (2 ** (retry_number - 1))
            retry_after = _retry_after_seconds(exc)
            if retry_after is not None and retry_after >= delay:
                # Providers use this hint to protect rate limits. Never retry
                # before the requested window has elapsed, and wait exactly as
                # long as the provider said, so the line shows its number.
                delay = retry_after
            elif config.jitter and delay > 0:
                # Exponential backoff, the fallback for errors without a hint
                # (or with a shorter one), is spread to avoid a thundering herd.
                delay = max(retry_after or 0.0, delay * random.uniform(0.75, 1.25))

            now = time.monotonic()

            # 4. Total-duration ceiling, counted from the episode's first failure.
            if config.max_total_duration_s > 0 and episode.elapsed() + delay > (
                config.max_total_duration_s
            ):
                raise

            # 5. Turn-timeout deadline awareness — don't schedule a retry that
            #    cannot meaningfully run before the deadline.
            if (
                deadline_monotonic is not None
                and (now + delay + _MIN_EXEC_WINDOW_S) >= deadline_monotonic
            ):
                raise

            # 6. Observability / user notification.
            if callback is not None:
                result = callback(retry_number, retry_limit, delay, exc)
                if inspect.isawaitable(result):
                    await result

            await asyncio.sleep(delay)
