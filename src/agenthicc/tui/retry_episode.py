"""Retry episodes: many retry events, one line (PRD-277).

Two loops retry a failed provider request, and each records one durable event
per try: lauren-ai's provider-step loop (a ``system`` event whose text is
:func:`step_retry_text`) and agenthicc's transport loop (``network_retry`` and
``provider_recovery_retry``). The events are the record and never change. This
module decides how they are *shown*.

A **retry episode** is a run of those events. It ends at the first event that
says how it went (:func:`closing_outcome`): the provider answered, the turn
failed, the user stopped it, or the log moved on. :class:`RetryFolder` folds a
stream of events into one presentation-only ``retry_episode`` event per
episode, which carries a :class:`RetryEpisode`. The scrollback, a replay, the
transcript view and the agents hub all fold through it, so a log written before
this module existed folds the same way.

A request that fails for good ends in the one failure notice (TUX-08), which
carries the attempts, the time and the requests (:func:`gave_up_phrase`): a
failed episode leaves no row of its own (UXR-06).

The module is pure: no Rich, no terminal, no I/O. Every word of the copy it
returns is agenthicc's own; the provider's message is only ever passed through
:func:`provider_message`.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal

from agenthicc.runners.failure_kinds import (
    NETWORK_CONNECT_REASONS,
    FailureKind,
    status_failure_kind,
)
from agenthicc.tui.conversation_store import ConversationEvent

if TYPE_CHECKING:
    from agenthicc.tui.conversation_store import RetryNotice

__all__ = [
    "MIN_ROW_SECONDS",
    "QUICK_RETRY_LIMIT_S",
    "RETRY_EPISODE_KIND",
    "RETRY_SETTLED_KIND",
    "STEP_RETRY_BYTES",
    "TRANSPORT_RETRY_KINDS",
    "RetryAttempt",
    "RetryCause",
    "RetryEpisode",
    "RetryFolder",
    "RetryOutcome",
    "attempt_lines",
    "cause_of_kind",
    "closing_outcome",
    "fold_retry_events",
    "gave_up_phrase",
    "is_retry_event",
    "live_forms",
    "provider_message",
    "retry_announcement",
    "retry_bound",
    "retry_cause",
    "retry_heading",
    "retry_state_text",
    "retry_wait",
    "step_retry_text",
    "summary_text",
]

#: The presentation-only event one folded episode becomes. Never persisted.
RETRY_EPISODE_KIND: Final = "retry_episode"
#: The presentation-only event the live session sends when the provider answers.
RETRY_SETTLED_KIND: Final = "retry_settled"
#: The durable events of the transport retry loop.
TRANSPORT_RETRY_KINDS: Final = frozenset({"network_retry", "provider_recovery_retry"})
#: An episode that recovered after one retry in less than this is not worth a row.
MIN_ROW_SECONDS: Final = 5.0

RetryOutcome = Literal["recovered", "gave_up", "cancelled", "ended", "open"]

_STEP_RETRY: Final = re.compile(r"^⟳ Provider step failed; retrying \(\d+/\d+\)…$")
#: Finds a provider-step retry in a raw log line (the glyph is JSON-escaped there).
STEP_RETRY_BYTES: Final = re.compile(rb"Provider step failed; retrying \(\d+/\d+\)")

#: Kinds that show the provider answered: the episode recovered. A reply's text,
#: its reasoning, and what only a tool call of the reply can record.
_PROGRESS_KINDS: Final = frozenset(
    {
        "text",
        "thinking_step",
        "tool_complete",
        "file_modified",
        "subagent_pool_started",
        "question_wait_started",
        RETRY_SETTLED_KIND,
    }
)
#: Kinds after which the log has moved on without saying how the episode went.
_BOUNDARY_KINDS: Final = frozenset({"user_message", "turn_start", "replay_separator"})


class RetryCause(StrEnum):
    """Why the request is being retried, in the terms of the failure kinds (TUX-08)."""

    RATE_LIMITED = "rate_limited"
    OVERLOADED = "overloaded"
    NETWORK = "network"
    TIMEOUT = "timeout"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


_FAILURE_CAUSES: Final[Mapping[FailureKind, RetryCause]] = {
    FailureKind.REJECTED_CREDENTIALS: RetryCause.REJECTED,
    FailureKind.RATE_LIMITED: RetryCause.RATE_LIMITED,
    FailureKind.OVERLOADED: RetryCause.OVERLOADED,
    FailureKind.NETWORK: RetryCause.NETWORK,
    FailureKind.TIMEOUT: RetryCause.TIMEOUT,
}

#: The ``reason`` a ``network_retry`` event stores, when it has no HTTP status.
_REASON_CAUSES: Final[Mapping[str, RetryCause]] = {
    "Rate limit reached": RetryCause.RATE_LIMITED,
    "Provider temporarily unavailable": RetryCause.OVERLOADED,
    "Request timed out": RetryCause.TIMEOUT,
    "Connection interrupted": RetryCause.NETWORK,
    "Temporary network problem": RetryCause.NETWORK,
}


def cause_of_kind(kind: FailureKind) -> RetryCause:
    """The cause a retry line states for a failure of *kind*; ``UNKNOWN`` for the other kinds."""
    return _FAILURE_CAUSES.get(kind, RetryCause.UNKNOWN)


def step_retry_text(retry_number: int, max_retries: int) -> str:
    """The text of the ``system`` event a provider-step retry records."""
    return f"⟳ Provider step failed; retrying ({retry_number}/{max_retries})…"


def is_retry_event(kind: str, payload: Mapping[str, object]) -> bool:
    """Whether the event records one retry of either loop."""
    if kind in TRANSPORT_RETRY_KINDS:
        return True
    text = payload.get("text")
    return kind == "system" and isinstance(text, str) and _STEP_RETRY.match(text) is not None


def _int(payload: Mapping[str, object], key: str) -> int | None:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _float(payload: Mapping[str, object], key: str) -> float:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return max(0.0, float(value))


def _str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _status_cause(status: int | None) -> RetryCause | None:
    kind = status_failure_kind(status) if status is not None and status > 0 else None
    return _FAILURE_CAUSES.get(kind) if kind is not None else None


def retry_cause(kind: str, payload: Mapping[str, object]) -> RetryCause:
    """The cause a retry event states: the one it recorded, else its HTTP status, then its reason.

    A retry records its ``cause`` (UXR-06); a log written before that has the HTTP
    status and the reason only. A 429 is a rate limit whatever the provider's message
    says, as it is for the final failure
    (:func:`agenthicc.runners.failure_kinds.classify_turn_failure`).
    """
    if kind == "provider_recovery_retry":
        return RetryCause.REJECTED
    try:
        return RetryCause(_str(payload, "cause"))
    except ValueError:
        pass
    status = _int(payload, "status_code")
    found = _status_cause(status)
    if found is not None:
        return found
    # Only a failing status names the cause. A stream that broke after a 200 response
    # started has the status of the response, not of the failure: its reason says what it was.
    if status is not None and status >= 400:
        return RetryCause.UNKNOWN
    return _REASON_CAUSES.get(_str(payload, "reason"), RetryCause.UNKNOWN)


def closing_outcome(kind: str, payload: Mapping[str, object]) -> RetryOutcome | None:
    """How an open episode ended, when this event says; ``None`` when it does not.

    An event that says nothing (a notice from another part of the session, an
    announcement, bookkeeping) passes through and leaves the episode open.
    """
    if kind == "error":
        return "gave_up"
    if kind == "turn_complete":
        if payload.get("interrupted") is True:
            return "cancelled"
        return "gave_up" if payload.get("failed") is True else "recovered"
    if kind == "text" and payload.get("interrupted") is True:
        # What a failed try wrote before it broke (UXR-03): the provider has not
        # answered since, so it settles nothing.
        return None
    if kind in _PROGRESS_KINDS:
        return "recovered"
    if kind in _BOUNDARY_KINDS:
        return "ended"
    return None


@dataclass(frozen=True, slots=True)
class RetryAttempt:
    """One transport retry: the try that failed, and the wait before the next one."""

    number: int
    limit: int
    delay_s: float
    cause: RetryCause
    status_code: int | None
    reason: str
    detail: str
    at: float
    #: Provider-step retries made inside the try that failed.
    quick_retries: int
    #: ``host[:port]`` the failed request went to, and why it never reached it (UXR-06).
    host: str = ""
    network: str = ""


@dataclass(frozen=True, slots=True)
class RetryEpisode:
    """Every retry between the first failure of a request and its outcome."""

    attempts: tuple[RetryAttempt, ...]
    #: Provider-step retries of the try that was running when the episode ended.
    trailing_quick_retries: int
    outcome: RetryOutcome
    cause: RetryCause
    provider: str
    status_code: int | None
    started_at: float
    ended_at: float
    host: str = ""
    network: str = ""

    @property
    def quick_retries(self) -> int:
        """Provider-step retries of the whole episode."""
        return self.trailing_quick_retries + sum(item.quick_retries for item in self.attempts)

    @property
    def retries(self) -> int:
        """Every retry event of the episode, of both loops."""
        return len(self.attempts) + self.quick_retries

    @property
    def requests(self) -> int:
        """Provider requests the events account for: the first, and one for each retry."""
        return 1 + self.retries

    @property
    def elapsed_s(self) -> float:
        return max(0.0, self.ended_at - self.started_at)

    @property
    def worth_a_row(self) -> bool:
        """Whether the episode leaves a row.

        A single instant retry that worked is noise. An episode that ended in a
        failure leaves none: the failure notice says why, with the same attempts,
        time and requests (:func:`gave_up_phrase`), and one failure is one notice (UXR-06).
        """
        if self.outcome == "gave_up":
            return False
        if self.outcome != "recovered":
            return True
        return self.retries > 1 or self.elapsed_s >= MIN_ROW_SECONDS


# ── folding ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Failure:
    """What the latest retry event says failed."""

    cause: RetryCause
    status_code: int | None
    host: str
    network: str


class RetryFolder:
    """Fold a stream of events: each run of retry events becomes one ``retry_episode``.

    :meth:`feed` returns the events to show in place of the one fed: nothing
    while an episode collects, the episode and then the event that closed it,
    or the event unchanged. *provider* names the provider of a retry that is
    live in this process, for an episode whose events do not (only a failed
    turn's ``error`` event stores it).
    """

    def __init__(self, *, provider: Callable[[], str] | None = None) -> None:
        self._provider_source = provider
        self._attempts: list[RetryAttempt] = []
        self._quick = 0
        self._count = 0
        self._started_at = 0.0
        self._last_at = 0.0
        self._last_delay = 0.0
        self._provider = ""
        self._latest: _Failure | None = None

    @property
    def open(self) -> bool:
        """Whether an episode is collecting."""
        return self._count > 0

    def feed(self, event: ConversationEvent) -> tuple[ConversationEvent, ...]:
        if is_retry_event(event.kind, event.payload):
            self._collect(event)
            return ()
        settled = event.kind == RETRY_SETTLED_KIND
        if not self.open:
            return () if settled else (event,)
        outcome = closing_outcome(event.kind, event.payload)
        if outcome is None:
            return (event,)
        episode = self._take(outcome, event)
        shown = (_episode_event(episode),) if episode.worth_a_row else ()
        return shown if settled else (*shown, event)

    def pending(self, outcome: RetryOutcome, *, ended_at: float) -> RetryEpisode | None:
        """The open episode as it would close now with *outcome*; it stays open."""
        if not self.open:
            return None
        return self._episode(outcome, ended_at, self._provider, RetryCause.UNKNOWN)

    def close(self) -> tuple[ConversationEvent, ...]:
        """End the stream: an episode nothing closed is shown as it stands."""
        if not self.open:
            return ()
        return (_episode_event(self._take("open", None)),)

    def reset(self) -> None:
        """Forget the open episode: its events are about to be fed again (a replay)."""
        self._attempts = []
        self._quick = self._count = 0
        self._provider = ""
        self._latest = None

    def _collect(self, event: ConversationEvent) -> None:
        if not self.open:
            self._started_at = event.timestamp
        self._count += 1
        self._last_at = event.timestamp
        if self._provider_source is not None:
            self._provider = self._provider_source() or self._provider
        payload = event.payload
        status = _int(payload, "status_code")
        failure = _Failure(
            cause=retry_cause(event.kind, payload),
            status_code=status if status is not None and status >= 400 else None,
            host=_str(payload, "host"),
            network=_str(payload, "network"),
        )
        # The latest failure of either loop that says why is the one the episode's heading
        # names: a provider-step retry from a log that records no cause says nothing.
        if failure.cause is not RetryCause.UNKNOWN or self._latest is None:
            self._latest = failure
        if event.kind not in TRANSPORT_RETRY_KINDS:
            self._quick += 1
            self._last_delay = 0.0
            return
        number = max(1, _int(payload, "attempt") or 1)
        self._last_delay = _float(payload, "delay_s")
        self._attempts.append(
            RetryAttempt(
                number=number,
                limit=max(number, _int(payload, "max_retries") or number),
                delay_s=self._last_delay,
                cause=failure.cause,
                status_code=status,
                reason=_str(payload, "reason"),
                detail=_str(payload, "detail"),
                at=event.timestamp,
                quick_retries=self._quick,
                host=failure.host,
                network=failure.network,
            )
        )
        self._quick = 0

    def _take(self, outcome: RetryOutcome, closing: ConversationEvent | None) -> RetryEpisode:
        provider, cause = self._provider, RetryCause.UNKNOWN
        ended_at = self._last_at + self._last_delay
        if closing is not None and outcome != "recovered":
            ended_at = max(self._last_at, closing.timestamp)
        if closing is not None and closing.kind == "error":
            stored = _str(closing.payload, "provider")
            provider = stored if stored and stored != "unknown" else provider
            kind = _str(closing.payload, "kind")
            cause = next(
                (found for known, found in _FAILURE_CAUSES.items() if known.value == kind), cause
            )
        episode = self._episode(outcome, ended_at, provider, cause)
        self.reset()
        return episode

    def _episode(
        self, outcome: RetryOutcome, ended_at: float, provider: str, fallback: RetryCause
    ) -> RetryEpisode:
        latest = self._latest
        cause = latest.cause if latest is not None else RetryCause.UNKNOWN
        return RetryEpisode(
            attempts=tuple(self._attempts),
            trailing_quick_retries=self._quick,
            outcome=outcome,
            # What the final failure says is the cause when the retries did not know it.
            cause=cause if cause is not RetryCause.UNKNOWN else fallback,
            provider=provider,
            status_code=latest.status_code if latest is not None else None,
            started_at=self._started_at,
            ended_at=ended_at,
            host=latest.host if latest is not None else "",
            network=latest.network if latest is not None else "",
        )


def _episode_event(episode: RetryEpisode) -> ConversationEvent:
    return ConversationEvent(
        event_id="",
        kind=RETRY_EPISODE_KIND,
        payload={"episode": episode},
        timestamp=episode.ended_at,
    )


def fold_retry_events(events: Iterable[ConversationEvent]) -> list[ConversationEvent]:
    """*events* with every retry episode folded; one still open at the end is kept."""
    folder = RetryFolder()
    folded: list[ConversationEvent] = []
    for event in events:
        folded.extend(folder.feed(event))
    folded.extend(folder.close())
    return folded


# ── copy ─────────────────────────────────────────────────────────────────────


def _span(seconds: float) -> str:
    """``2m 41s``: the transcript's duration format, without importing the workspace."""
    remaining = max(0, int(seconds))
    hours, remaining = divmod(remaining, 3_600)
    minutes, rest = divmod(remaining, 60)
    units = [f"{hours}h"] if hours else []
    if minutes:
        units.append(f"{minutes}m")
    if rest or not units:
        units.append(f"{rest}s")
    return " ".join(units)


def _plural(count: int, word: str, plural: str = "") -> str:
    return f"{count} {word if count == 1 else plural or word + 's'}"


def _clock(timestamp: float) -> str:
    """``10:21:13 AM``: the local time, to the second."""
    moment = time.localtime(timestamp)
    hour = moment.tm_hour % 12 or 12
    half = "AM" if moment.tm_hour < 12 else "PM"
    return f"{hour}:{moment.tm_min:02d}:{moment.tm_sec:02d} {half}"


#: The HTTP statuses of a server that is busy, as opposed to one that failed.
_BUSY_STATUSES: Final = frozenset({503, 529})


def retry_heading(
    cause: RetryCause,
    provider: str = "",
    status_code: int | None = None,
    *,
    host: str = "",
    network: str = "",
    show_status: bool = True,
) -> str:
    """What is being retried: ``Rate limited by openai (HTTP 429)``.

    The cause is the TUX-08 failure kind, and the status follows it where there is one:
    ``Server error from anthropic (HTTP 500)``, ``Cannot connect to 127.0.0.1:9 (connection
    refused)``. *host* is ``host[:port]`` only, and *network* one of the fixed phrases of
    :func:`agenthicc.runners.failure_kinds.network_reason` (UXR-06). ``Request to X failed`` is
    the heading of an unclassified failure and of nothing else. With *show_status* false the
    status and the network reason are left out of the text but still choose its words, so a
    short form of the line never says something else.
    """
    detail = f"HTTP {status_code}" if status_code else ""
    match cause:
        case RetryCause.RATE_LIMITED:
            head = f"Rate limited by {provider}" if provider else "Rate limited"
        case RetryCause.OVERLOADED:
            busy = status_code is None or status_code in _BUSY_STATUSES
            if busy:
                head = f"{provider} is overloaded" if provider else "Provider overloaded"
            else:
                head = f"Server error from {provider}" if provider else "Server error"
        case RetryCause.NETWORK:
            detail = network
            lost = bool(network) and network not in NETWORK_CONNECT_REASONS
            if host:
                head = f"Lost connection to {host}" if lost else f"Cannot connect to {host}"
            else:
                head = f"Network issue reaching {provider}" if provider else "Network issue"
        case RetryCause.TIMEOUT:
            head = f"{provider} did not answer in time" if provider else "Request timed out"
        case RetryCause.REJECTED:
            head = f"Request rejected by {provider}" if provider else "Request rejected"
        case _:
            head = f"Request to {provider} failed" if provider else "Provider request failed"
    return f"{head} ({detail})" if detail and show_status else head


def _quick_phrase(count: int, *, slow: bool) -> str:
    """``2 quick retries``; ``quick`` is dropped when the wait is long (UXR-06)."""
    return (
        _plural(count, "retry", "retries")
        if slow
        else _plural(count, "quick retry", "quick retries")
    )


def retry_state_text(
    cause: RetryCause,
    *,
    provider: str = "",
    status_code: int | None = None,
    attempt: int = 0,
    max_retries: int = 0,
    quick_retries: int = 0,
    host: str = "",
    network: str = "",
    slow: bool = False,
    show_status: bool = True,
    sep: str = "·",
) -> str:
    """Where a retry stands: ``Rate limited by openai (HTTP 429) · attempt 7 of 10 (4 quick retries)``.

    The quick retries are the provider-step retries inside the attempt, so they sit with it;
    before the first attempt they stand alone. *slow* drops the word ``quick``.
    """
    parts = [
        retry_heading(
            cause, provider, status_code, host=host, network=network, show_status=show_status
        )
    ]
    quick = _quick_phrase(quick_retries, slow=slow) if quick_retries > 0 else ""
    if attempt > 0:
        text = f"attempt {attempt} of {max(attempt, max_retries)}"
        parts.append(f"{text} ({quick})" if quick else text)
    elif quick:
        parts.append(quick)
    return f" {sep} ".join(parts)


def _retries(episode: RetryEpisode, word: str) -> str:
    """``3 retries``; ``4 quick retries`` when only the provider-step loop retried."""
    if episode.attempts:
        return _plural(len(episode.attempts), word, "retries" if word == "retry" else "")
    return _plural(episode.quick_retries, "quick retry", "quick retries")


def summary_text(episode: RetryEpisode, *, sep: str = "·") -> str:
    """The one row an episode leaves: ``Rate limited by openai · recovered after 3 retries (2m 41s)``.

    An episode that gave up leaves no row (:attr:`RetryEpisode.worth_a_row`): the failure
    notice carries its attempts, time and requests (:func:`gave_up_phrase`).
    """
    head = retry_heading(
        episode.cause,
        episode.provider,
        episode.status_code,
        host=episode.host,
        network=episode.network,
        show_status=False,
    )
    took = _span(episode.elapsed_s)
    match episode.outcome:
        case "recovered":
            tail = f"recovered after {_retries(episode, 'retry')} ({took})"
        case "cancelled":
            tail = f"stopped by you after {_retries(episode, 'retry')}"
        case "ended":
            tail = f"ended after {_retries(episode, 'retry')}"
        case _:
            last = episode.attempts[-1] if episode.attempts else None
            return retry_state_text(
                episode.cause,
                provider=episode.provider,
                status_code=episode.status_code,
                host=episode.host,
                network=episode.network,
                show_status=False,
                attempt=last.number if last is not None else 0,
                max_retries=last.limit if last is not None else 0,
                quick_retries=episode.trailing_quick_retries,
                sep=sep,
            )
    return f"{head} {sep} {tail}"


def gave_up_phrase(episode: RetryEpisode) -> str:
    """The clause the final failure carries: ``gave up after 10 attempts over 17m 15s (121 requests)``."""
    return (
        f"gave up after {_retries(episode, 'attempt')} over {_span(episode.elapsed_s)} "
        f"({_plural(episode.requests, 'request')})"
    )


def provider_message(detail: str, reason: str = "") -> str:
    """The provider's own message when it is worth a line, else ``""``.

    A message is shown whole (the row cuts it with an ellipsis) or not at all:
    one word is a fragment of a message, and one that repeats the reason adds
    nothing.
    """
    text = " ".join(detail.split())
    if len(text.split()) < 2 or text.casefold() == reason.casefold():
        return ""
    return text


def attempt_lines(episode: RetryEpisode, *, sep: str = "·") -> tuple[str, ...]:
    """One line for each transport attempt: its time, status, wait and quick retries.

    Provider-step retries are counted on the attempt they belong to. The
    provider's message closes the list once, when it is worth a line.
    """
    lines: list[str] = []
    for item in episode.attempts:
        parts = [
            f"attempt {item.number} of {item.limit}",
            f"HTTP {item.status_code}" if item.status_code else "",
            f"wait {_span(item.delay_s) if item.delay_s >= 1 else f'{item.delay_s:.1f}s'}",
            _plural(item.quick_retries, "quick retry", "quick retries")
            if item.quick_retries
            else "",
            # Last: a narrow row cuts from the end, and the heading says it already.
            item.reason,
        ]
        lines.append(f"{_clock(item.at)}  " + f" {sep} ".join(part for part in parts if part))
    if episode.trailing_quick_retries:
        count = _plural(episode.trailing_quick_retries, "quick retry", "quick retries")
        lines.append(f"last try {sep} {count}" if episode.attempts else count)
    message = next(
        (
            found
            for item in reversed(episode.attempts)
            if (found := provider_message(item.detail, item.reason))
        ),
        "",
    )
    if message:
        lines.append(f"provider said: {message}")
    return tuple(lines)


# ── the live line ────────────────────────────────────────────────────────────

#: A wait longer than this is no longer a *quick* retry (UXR-06).
QUICK_RETRY_LIMIT_S: Final = 10


def _until(seconds: float) -> str:
    """``8m`` while a minute or more is left, else ``45s``: the bound is read, not timed."""
    left = max(0.0, seconds)
    return f"{math.ceil(left / 60)}m" if left >= 60 else f"{math.ceil(left)}s"


def retry_bound(notice: RetryNotice, *, ticking: bool, now: float) -> str:
    """How long the retries go on: ``gives up in 8m``, ``gives up at 10:31:00 AM``, ``no time limit``.

    The ceiling is ``[execution] transport_retry_max_total_s`` counted from the episode's first
    failure (``RetryNotice.gives_up_at``; ``0`` is no ceiling). Without *ticking* the time of
    day is shown, so the line changes only when the attempt does.
    """
    if notice.gives_up_at <= 0:
        return "no time limit"
    if not ticking:
        return f"gives up at {_clock(notice.gives_up_at)}"
    return f"gives up in {_until(notice.gives_up_at - now)}"


def retry_wait(notice: RetryNotice, *, ticking: bool = True) -> str:
    """``next try in 4s``, ``trying now`` or, without *ticking*, ``next try at 10:21:13 AM``."""
    if not ticking:
        return f"next try at {_clock(notice.next_try_at)}" if notice.attempt > 0 else "retrying"
    if notice.seconds_left > 0:
        return f"next try in {_span(notice.seconds_left)}"
    return "trying now"


def live_forms(
    notice: RetryNotice,
    *,
    sep: str = "·",
    ticking: bool = True,
    stop_hint: str = "",
    now: float | None = None,
) -> tuple[str, ...]:
    """The live line of a running episode, fullest first.

    ``Server error from anthropic (HTTP 500) · attempt 3 of 10 (2 quick retries) · next try
    in 4s · gives up in 8m · Esc stops``: the cause and its status, the attempt and its
    limit, the wait, how long the retries go on (UXR-06), and the key that stops them
    (*stop_hint*, from the keymap).

    Each later form drops one field for a narrower terminal: the key, the provider's name, the
    HTTP status, the quick retries, the bound, the attempt. The wait stays to the end. With
    *ticking* the wait counts down and says ``trying now`` while the request is out. Without it
    (reduced motion, a screen reader) the line changes only when the attempt does: the wait is
    the time the attempt's request was scheduled for, and quick retries, which come and go
    within an attempt, are left out.
    """
    moment = time.time() if now is None else now
    quick = notice.quick_retries if ticking else 0
    wait = retry_wait(notice, ticking=ticking)
    bound = retry_bound(notice, ticking=ticking, now=moment)
    slow = notice.delay_s > QUICK_RETRY_LIMIT_S

    def state(provider: str, detailed: bool, quick: int, attempt: int) -> str:
        return retry_state_text(
            notice.cause,
            provider=provider,
            status_code=notice.status_code,
            attempt=attempt,
            max_retries=notice.max_retries,
            quick_retries=quick,
            host=notice.host,
            network=notice.network,
            slow=slow,
            show_status=detailed,
            sep=sep,
        )

    def form(state_text: str, *, bounded: bool, stop: bool) -> str:
        tail = [wait, *([bound] if bounded else []), *([stop_hint] if stop and stop_hint else [])]
        return f" {sep} ".join([state_text, *tail])

    attempt = notice.attempt
    forms = (
        form(state(notice.provider, True, quick, attempt), bounded=True, stop=True),
        form(state(notice.provider, True, quick, attempt), bounded=True, stop=False),
        form(state("", True, quick, attempt), bounded=True, stop=False),
        form(state("", False, quick, attempt), bounded=True, stop=False),
        form(state("", False, 0, attempt), bounded=True, stop=False),
        form(state("", False, 0, attempt), bounded=False, stop=False),
        form(state("", False, 0, 0), bounded=False, stop=False),
    )
    return tuple(dict.fromkeys([*forms, wait]))


def retry_announcement(notice: RetryNotice) -> str:
    """What a screen reader hears, once per attempt: ``Rate limited by openai. Attempt 7 of 10. Gives up at 10:31:00 AM.``"""
    head = retry_heading(
        notice.cause,
        notice.provider,
        notice.status_code,
        host=notice.host,
        network=notice.network,
        show_status=False,
    )
    bound = retry_bound(notice, ticking=False, now=0.0)
    bound = bound[:1].upper() + bound[1:]
    if notice.attempt > 0:
        return f"{head}. Attempt {notice.attempt} of {max(notice.attempt, notice.max_retries)}. {bound}."
    return f"{head}. Retrying. {bound}."
