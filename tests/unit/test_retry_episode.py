"""PRD-277: the retries of one episode are one live line and one transcript row.

The durable events (``network_retry``, ``provider_recovery_retry`` and the
provider-step ``system`` text) are the record and are not changed. These tests
cover how they are folded, worded and shown in the scrollback and the live
region; ``test_retry_episode_surfaces.py`` covers the transcript view, the
agents hub and the workers.
"""

from __future__ import annotations

import re
from dataclasses import replace
from io import StringIO

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.config import UISettings
from agenthicc.runners.failure_kinds import FailureKind, failure_copy, status_failure_kind
from agenthicc.tui.conversation_store import AppState, ConversationEvent, RetryNotice
from agenthicc.tui.retry_episode import (
    MIN_ROW_SECONDS,
    RETRY_EPISODE_KIND,
    RETRY_SETTLED_KIND,
    RetryCause,
    RetryEpisode,
    RetryFolder,
    attempt_lines,
    closing_outcome,
    fold_retry_events,
    gave_up_phrase,
    is_retry_event,
    live_forms,
    provider_message,
    retry_announcement,
    retry_cause,
    retry_heading,
    step_retry_text,
    summary_text,
)
from agenthicc.tui.theme import ASCII_GLYPHS, BUILTIN_THEMES, use_theme
from agenthicc.tui.workspace.announcer import Announcer
from agenthicc.tui.workspace.appender import (
    _RENDERERS,
    ScrollBufferAppender,
    set_session_tool_detail,
)
from agenthicc.tui.workspace.components import StatusLine
from agenthicc.tui.workspace.formatters import compact_duration
from agenthicc.tui.workspace.running_rows import RING_FRAMES, retry_row, running_rows

pytestmark = pytest.mark.unit

_T0 = 1_767_243_843.0


def _transport(
    attempt: int,
    at: float,
    *,
    limit: int = 10,
    delay: float = 76.8,
    status: int | None = 429,
    reason: str = "Rate limit reached",
    detail: str = "You",
    kind: str = "network_retry",
) -> ConversationEvent:
    payload: dict[str, object] = {
        "attempt": attempt,
        "max_retries": limit,
        "delay_s": delay,
        "reason": reason,
        "detail": detail,
        "status_code": status,
    }
    return ConversationEvent(f"n{attempt}-{at}", kind, payload, at)


def _step(number: int, at: float, limit: int = 10) -> ConversationEvent:
    return ConversationEvent(
        f"s{number}-{at}", "system", {"text": step_retry_text(number, limit)}, at
    )


def _reported_episode() -> list[ConversationEvent]:
    """The episode of the report: ten transport attempts, ten step retries inside each try."""
    events: list[ConversationEvent] = []
    at = _T0
    for attempt in range(1, 11):
        for inner in range(1, 11):
            at += 9
            events.append(_step(inner, at))
        at += 1
        events.append(_transport(attempt, at))
        at += 76.8
    for inner in range(1, 11):
        at += 9
        events.append(_step(inner, at))
    events.append(
        ConversationEvent(
            "error",
            "error",
            {
                "message": "Rate limited by openai; retried 10 times.",
                "kind": "rate_limited",
                "provider": "openai",
                "action": {"hint": "Wait a moment, then send the message again."},
            },
            at + 5,
        )
    )
    return events


def _recovered_episode() -> list[ConversationEvent]:
    """The reported episode, ending in the reply instead of the failure."""
    return [
        *_reported_episode()[:-1],
        ConversationEvent("t", "text", {"text": "Here it is."}, _T0 + 1_800),
    ]


def _episode(events: list[ConversationEvent]) -> RetryEpisode:
    found = [event for event in fold_retry_events(events) if event.kind == RETRY_EPISODE_KIND]
    assert len(found) == 1
    episode = found[0].payload["episode"]
    assert isinstance(episode, RetryEpisode)
    return episode


def _gave_up_episode(events: list[ConversationEvent]) -> RetryEpisode:
    """The episode a failure ends: it leaves no row, so it is read as the failure reads it."""
    folder = RetryFolder()
    for event in events[:-1]:
        assert folder.feed(event) == ()
    episode = folder.pending("gave_up", ended_at=events[-1].timestamp)
    assert episode is not None
    return episode


def _appender(
    width: int = 100, *, ui: UISettings | None = None
) -> tuple[ScrollBufferAppender, Console, AppState]:
    state = AppState.create()
    if ui is not None:
        state.ui.set(ui)
    console = Console(file=StringIO(), record=True, width=width, color_system=None)
    return ScrollBufferAppender(state, console), console, state


def _printed(console: Console) -> list[str]:
    """Every row printed so far (the record is kept, so it can be read again)."""
    return [row.rstrip() for row in console.export_text(clear=False).splitlines()]


@pytest.fixture(autouse=True)
def _reset_detail() -> None:
    set_session_tool_detail(None)


# ── what is a retry event, and what ends an episode ──────────────────────────


def test_both_loops_retry_events_are_recognised_and_other_system_text_is_not() -> None:
    assert is_retry_event("network_retry", {})
    assert is_retry_event("provider_recovery_retry", {})
    assert is_retry_event("system", {"text": step_retry_text(3, 10)})
    assert step_retry_text(3, 10) == "⟳ Provider step failed; retrying (3/10)…"
    assert not is_retry_event("system", {"text": "Compacted 84 messages"})
    assert not is_retry_event("system", {"text": "note: Provider step failed; retrying (1/2)…"})
    assert not is_retry_event("text", {"text": step_retry_text(1, 2)})


@pytest.mark.parametrize(
    ("kind", "payload", "outcome"),
    [
        ("text", {}, "recovered"),
        ("thinking_step", {}, "recovered"),
        ("tool_complete", {}, "recovered"),
        ("file_modified", {}, "recovered"),
        # What only a tool call of the reply can record.
        ("subagent_pool_started", {}, "recovered"),
        ("question_wait_started", {}, "recovered"),
        (RETRY_SETTLED_KIND, {}, "recovered"),
        ("turn_complete", {"elapsed_s": 3.0}, "recovered"),
        ("error", {"message": "x"}, "gave_up"),
        ("turn_complete", {"failed": True}, "gave_up"),
        ("turn_complete", {"interrupted": True}, "cancelled"),
        ("user_message", {"text": "next"}, "ended"),
        ("turn_start", {}, "ended"),
        ("announcement", {"text": "Rate limited."}, None),
        ("assistant_partial", {"text": "par"}, None),
        # What a failed try wrote before it broke settles nothing (UXR-03).
        ("text", {"text": "par", "interrupted": True, "incomplete": True}, None),
        ("mcp_server_failure", {}, None),
        ("tokens", {}, None),
    ],
)
def test_an_event_closes_an_episode_only_when_it_says_how_it_went(
    kind: str, payload: dict[str, object], outcome: str | None
) -> None:
    assert closing_outcome(kind, payload) == outcome


# ── the cause: a 429 is a rate limit, and only a network error is a network issue ─


@pytest.mark.parametrize(
    ("status", "reason", "cause"),
    [
        (429, "Rate limit reached", RetryCause.RATE_LIMITED),
        # The provider's wording does not make a 429 anything else.
        (429, "Provider temporarily unavailable", RetryCause.RATE_LIMITED),
        (503, "Provider temporarily unavailable", RetryCause.OVERLOADED),
        (504, "Request timed out", RetryCause.TIMEOUT),
        (None, "Request timed out", RetryCause.TIMEOUT),
        (None, "Connection interrupted", RetryCause.NETWORK),
        (None, "Temporary network problem", RetryCause.NETWORK),
        (None, "Rate limit reached", RetryCause.RATE_LIMITED),
        (425, "Temporary network problem", RetryCause.UNKNOWN),
        (None, "Timeout", RetryCause.UNKNOWN),
    ],
)
def test_the_cause_comes_from_the_status_then_the_reason(
    status: int | None, reason: str, cause: RetryCause
) -> None:
    assert retry_cause("network_retry", {"status_code": status, "reason": reason}) is cause


def test_every_reason_the_runner_writes_has_a_cause() -> None:
    from agenthicc.runners.agent_turn import _network_retry_reason

    class Raised(Exception):
        pass

    for message in ("read timeout", "service unavailable", "rate limit", "connection reset", "?"):
        reason = _network_retry_reason(Raised(message))
        assert retry_cause("network_retry", {"reason": reason}) is not RetryCause.UNKNOWN, reason


def test_a_rejected_request_is_its_own_cause() -> None:
    assert retry_cause("provider_recovery_retry", {"status_code": 400}) is RetryCause.REJECTED


def test_the_status_table_is_the_final_failures_own() -> None:
    assert status_failure_kind(429) is FailureKind.RATE_LIMITED
    assert status_failure_kind(503) is FailureKind.OVERLOADED
    assert status_failure_kind(408) is FailureKind.TIMEOUT
    assert status_failure_kind(400) is None
    assert status_failure_kind(418) is None


def test_network_issue_heads_a_network_error_and_nothing_else() -> None:
    headings = {cause: retry_heading(cause) for cause in RetryCause}
    assert headings[RetryCause.NETWORK] == "Network issue"
    assert [cause for cause, text in headings.items() if "Network" in text] == [RetryCause.NETWORK]
    assert retry_heading(RetryCause.RATE_LIMITED, "openai", 429) == (
        "Rate limited by openai (HTTP 429)"
    )
    assert retry_heading(RetryCause.NETWORK, "openai") == "Network issue reaching openai"
    assert retry_heading(RetryCause.UNKNOWN) == "Provider request failed"


# ── folding ──────────────────────────────────────────────────────────────────


def test_the_reported_episode_folds_to_one_episode_whose_counts_match_the_events() -> None:
    events = _reported_episode()
    transport = [event for event in events if event.kind == "network_retry"]
    steps = [event for event in events if event.kind == "system"]
    episode = _gave_up_episode(events)
    assert episode.outcome == "gave_up"
    # One failure, one notice (UXR-06): the episode that failed the turn leaves no row.
    assert not [e for e in fold_retry_events(events) if e.kind == RETRY_EPISODE_KIND]
    assert len(episode.attempts) == len(transport) == 10
    assert episode.quick_retries == len(steps) == 110
    # The first request, and one more for every retry of either loop.
    assert episode.requests == 1 + len(transport) + len(steps) == 121
    assert episode.cause is RetryCause.RATE_LIMITED
    assert episode.elapsed_s == pytest.approx(events[-1].timestamp - events[0].timestamp)
    assert gave_up_phrase(episode) == (
        f"gave up after 10 attempts over {compact_duration(episode.elapsed_s)} (121 requests)"
    )


def test_a_recovered_episode_lasts_until_the_retry_that_worked() -> None:
    events = [
        _transport(1, _T0, delay=40.0),
        _transport(2, _T0 + 41, delay=80.0),
        _transport(3, _T0 + 121, delay=40.0),
        # The reply is whole a minute after the retry that worked was sent.
        ConversationEvent("t", "text", {"text": "done"}, _T0 + 221),
    ]
    episode = _episode(events)
    assert episode.outcome == "recovered"
    assert episode.elapsed_s == pytest.approx(161.0)
    # The events never name the provider; only a failed turn's error does.
    assert summary_text(episode) == "Rate limited · recovered after 3 retries (2m 41s)"


def test_a_cancelled_episode_says_the_user_stopped_it() -> None:
    events = [
        *(_transport(attempt, _T0 + attempt) for attempt in range(1, 5)),
        ConversationEvent("c", "turn_complete", {"elapsed_s": 9.0, "interrupted": True}, _T0 + 9),
    ]
    assert summary_text(_episode(events)) == "Rate limited · stopped by you after 4 retries"


def test_quick_retries_alone_make_an_episode_with_no_known_cause() -> None:
    events = [_step(1, _T0), _step(2, _T0 + 2), _step(3, _T0 + 6)]
    events.append(ConversationEvent("t", "thinking_step", {"step": "x"}, _T0 + 9))
    episode = _episode(events)
    assert (episode.attempts, episode.quick_retries, episode.requests) == ((), 3, 4)
    assert summary_text(episode) == "Provider request failed · recovered after 3 quick retries (6s)"


def test_one_instant_retry_that_worked_leaves_no_row() -> None:
    quick = [_transport(1, _T0, delay=1.0), ConversationEvent("t", "text", {"text": "ok"}, _T0 + 2)]
    assert [event.kind for event in fold_retry_events(quick)] == ["text"]
    slow = [
        _transport(1, _T0, delay=MIN_ROW_SECONDS),
        ConversationEvent("t", "text", {"text": "ok"}, _T0 + 9),
    ]
    assert [event.kind for event in fold_retry_events(slow)] == [RETRY_EPISODE_KIND, "text"]
    # A single retry that did not work is never dropped.
    failed = [_transport(1, _T0, delay=1.0), ConversationEvent("e", "error", {}, _T0 + 2)]
    assert [event.kind for event in fold_retry_events(failed)] == ["error"]


def test_events_that_say_nothing_pass_through_and_leave_the_episode_open() -> None:
    notice = ConversationEvent("m", "mcp_server_failure", {"text": "MCP down"}, _T0 + 1)
    partial = ConversationEvent("p", "assistant_partial", {"text": "par"}, _T0 + 2)
    events = [
        _transport(1, _T0),
        notice,
        partial,
        _transport(2, _T0 + 3),
        ConversationEvent("t", "text", {"text": "ok"}, _T0 + 90),
    ]
    folded = fold_retry_events(events)
    assert [event.kind for event in folded] == [
        "mcp_server_failure",
        "assistant_partial",
        RETRY_EPISODE_KIND,
        "text",
    ]
    episode = folded[2].payload["episode"]
    assert isinstance(episode, RetryEpisode) and len(episode.attempts) == 2


def test_an_episode_the_log_moved_past_or_never_closed_is_still_shown() -> None:
    moved_on = [
        _transport(1, _T0),
        _transport(2, _T0 + 3),
        ConversationEvent("u", "user_message", {"text": "hello?"}, _T0 + 60),
    ]
    assert summary_text(_episode(moved_on)) == "Rate limited · ended after 2 retries"
    running = [_transport(7, _T0), _step(1, _T0 + 1), _step(2, _T0 + 3)]
    episode = _episode(running)
    assert episode.outcome == "open"
    assert summary_text(episode) == "Rate limited · attempt 7 of 10 (2 quick retries)"


def test_two_episodes_of_one_turn_fold_separately() -> None:
    events = [
        _transport(1, _T0, delay=6.0),
        _transport(2, _T0 + 7, delay=6.0),
        ConversationEvent("t", "tool_complete", {"name": "read_file"}, _T0 + 20),
        _transport(3, _T0 + 30, delay=6.0),
        ConversationEvent("e", "error", {"kind": "overloaded", "provider": "openai"}, _T0 + 40),
    ]
    episodes = [
        event.payload["episode"]
        for event in fold_retry_events(events)
        if event.kind == RETRY_EPISODE_KIND
    ]
    # The one that ended in the failure leaves no row of its own.
    assert [(e.outcome, len(e.attempts)) for e in episodes if isinstance(e, RetryEpisode)] == [
        ("recovered", 2),
    ]


def test_the_folder_reports_the_open_episode_without_closing_it() -> None:
    folder = RetryFolder()
    assert folder.pending("gave_up", ended_at=_T0) is None
    for event in (_step(1, _T0), _transport(1, _T0 + 2), _step(1, _T0 + 90)):
        assert folder.feed(event) == ()
    pending = folder.pending("gave_up", ended_at=_T0 + 100)
    assert pending is not None and folder.open
    assert (len(pending.attempts), pending.quick_retries, pending.requests) == (1, 2, 4)
    assert pending.elapsed_s == pytest.approx(100.0)


def test_durations_read_as_the_transcripts_own() -> None:
    from agenthicc.tui.retry_episode import _span

    for seconds in (0, 0.4, 1, 59, 60, 61, 161, 1035, 3_600, 3_725, 90_061):
        assert _span(seconds) == compact_duration(seconds)


# ── the provider's message ───────────────────────────────────────────────────


def test_a_message_is_shown_whole_or_not_at_all() -> None:
    assert provider_message("You", "Rate limit reached") == ""
    assert provider_message("  Rate   limit reached ", "Rate limit reached") == ""
    assert provider_message("You've exceeded your quota.") == "You've exceeded your quota."
    assert provider_message("") == ""


def test_expanding_an_episode_lists_every_attempt_with_time_status_and_wait() -> None:
    episode = _episode(_recovered_episode())
    lines = attempt_lines(episode)
    attempts = [line for line in lines if "attempt " in line]
    assert len(attempts) == 10
    for number, line in enumerate(attempts, start=1):
        assert f"attempt {number} of 10" in line
        assert "HTTP 429" in line and "Rate limit reached" in line
        assert "wait 1m 16s" in line and "10 quick retries" in line
        assert re.match(r"^\d{1,2}:\d{2}:\d{2} [AP]M  attempt ", line), line
    assert lines[-1] == "last try · 10 quick retries"
    # The stored one-word fragment is never shown as the provider's message.
    assert not any("provider said" in line for line in lines)


def test_a_whole_provider_message_closes_the_list_once() -> None:
    message = "You've exceeded your current quota, please check your plan."
    events = [
        _transport(1, _T0, delay=6.0, detail=message),
        _transport(2, _T0 + 7, delay=0.4, detail=message),
        ConversationEvent("e", "error", {}, _T0 + 20),
    ]
    lines = attempt_lines(_gave_up_episode(events))
    assert lines[1].endswith("attempt 2 of 10 · HTTP 429 · wait 0.4s · Rate limit reached")
    assert lines[-1] == f"provider said: {message}"
    assert sum("provider said" in line for line in lines) == 1


# ── the scrollback ───────────────────────────────────────────────────────────


def test_no_renderer_prints_a_row_for_one_retry() -> None:
    assert "network_retry" not in _RENDERERS
    assert "provider_recovery_retry" not in _RENDERERS
    assert RETRY_EPISODE_KIND in _RENDERERS


def test_a_replay_of_the_reported_episode_is_one_row_and_the_failure_block() -> None:
    """AC 1 (UXR-06 acceptance 4): the stored events of the report, replayed, are the failure only."""
    appender, console, _state = _appender()
    appender.replay(_reported_episode())
    appender.flush()
    rows = [row for row in _printed(console) if row]
    assert rows == [
        " ✗ Rate limited by openai; retried 10 times.",
        "   Wait a moment, then send the message again.",
    ]
    text = console.export_text()
    assert "Provider step failed" not in text
    assert "Network issue" not in text
    # No fragment of the provider's message (the stored detail was "You").
    assert "You" not in text


def test_while_an_episode_runs_the_scrollback_does_not_grow() -> None:
    """AC 2: retry events print nothing; the closing event brings the one row."""
    appender, console, _state = _appender()
    for event in _reported_episode()[:-1]:
        appender._render_one(event)
    appender.flush()
    assert console.export_text() == ""
    appender._render_one(ConversationEvent("t", "text", {"text": "Here is the answer."}, _T0))
    appender.flush()
    rows = [row for row in _printed(console) if row]
    assert rows[0].startswith(" ⟳ Rate limited · recovered after 10 retries (")
    assert len(rows) == 2 and "Here is the answer." in rows[1]


def test_the_verbose_level_lists_the_attempts_under_the_row() -> None:
    """AC 6 in the scrollback: ``/details verbose`` expands the row."""
    appender, console, _state = _appender(width=120)
    set_session_tool_detail("verbose")
    appender.replay(_recovered_episode())
    appender.flush()
    rows = _printed(console)
    assert rows[0].startswith(" ⟳ Rate limited · recovered after 10 retries")
    children = [row for row in rows if row.startswith("  └ ")]
    assert len(children) == 11
    assert "attempt 1 of 10 · HTTP 429 · wait 1m 16s · 10 quick retries" in children[0]
    assert children[-1] == "  └ last try · 10 quick retries"


def test_cancelling_leaves_the_stopped_by_you_row_before_the_turns_closing_row() -> None:
    """AC 9: the row of an episode the user stopped."""
    appender, console, _state = _appender()
    for attempt in range(1, 5):
        appender._render_one(_transport(attempt, _T0 + attempt))
    # The session flushes the scrollback before it cancels the turn.
    appender.flush()
    assert console.export_text() == ""
    appender._render_one(
        ConversationEvent(
            "c", "turn_complete", {"elapsed_s": 22.0, "interrupted": True, "tools": 0}, _T0 + 22
        )
    )
    rows = [row for row in _printed(console) if row]
    assert rows[0] == " ⟳ Rate limited · stopped by you after 4 retries"
    assert rows[1].startswith("✾ Interrupted after 22s")


def test_the_live_sessions_row_names_its_provider_and_comes_when_the_provider_answers() -> None:
    appender, console, state = _appender()
    conv = state.conversation
    appender.mount()
    conv.begin_turn("agent", "t1")
    for attempt in (1, 2):
        conv.begin_retry(
            attempt,
            10,
            6.0,
            cause=RetryCause.RATE_LIMITED,
            provider="openai",
            status_code=429,
        )
        conv.append_event(
            "network_retry",
            {
                "attempt": attempt,
                "max_retries": 10,
                "delay_s": 6.0,
                "reason": "Rate limit reached",
                "detail": "",
                "status_code": 429,
            },
        )
    assert console.export_text() == ""
    # The first chunk of the reply: no transcript event yet, but the row is due.
    conv.end_retry()
    rows = [row for row in _printed(console) if row]
    assert len(rows) == 1
    assert rows[0].startswith(" ⟳ Rate limited by openai · recovered after 2 retries (")
    # The turn's later events add nothing about the episode.
    conv.append_event("text", {"text": "Answer."})
    conv.close_turn()
    assert sum("Rate limited" in row for row in _printed(console)) == 1
    appender.unmount()


def test_a_failed_live_turn_closes_the_episode_with_its_error_not_the_settle_signal() -> None:
    appender, console, state = _appender()
    conv = state.conversation
    appender.mount()
    conv.begin_turn("agent", "t1")
    conv.begin_retry(1, 1, 6.0, cause=RetryCause.OVERLOADED, provider="openai", status_code=503)
    conv.append_event(
        "network_retry",
        {
            "attempt": 1,
            "max_retries": 1,
            "delay_s": 6.0,
            "reason": "Provider temporarily unavailable",
            "status_code": 503,
        },
    )
    conv.append_event(
        "error",
        {"message": "openai is overloaded.", "kind": "overloaded", "provider": "openai"},
    )
    conv.close_turn()
    rows = [row for row in _printed(console) if row]
    # One failure, one notice: the episode that ended in it leaves no row of its own.
    assert rows[0] == " ✗ openai is overloaded."
    assert not any("recovered" in row or "gave up" in row for row in rows)
    assert len([row for row in rows if "overloaded" in row]) == 1
    appender.unmount()


def test_an_episode_still_open_when_the_session_ends_is_printed() -> None:
    appender, console, _state = _appender()
    appender.mount()
    appender._render_one(_transport(3, _T0))
    appender.unmount()
    assert [row for row in _printed(console) if row] == [" ⟳ Rate limited · attempt 3 of 10"]


def test_events_shown_elsewhere_still_count_in_the_episode_and_are_not_printed_twice() -> None:
    """The fullscreen pane holds the scrollback and drops what it showed itself."""
    appender, console, _state = _appender()
    appender._render_one(_transport(1, _T0, delay=6.0))
    assert appender.retry_episode_open
    appender.hold()
    appender._queue_event(_transport(2, _T0 + 7, delay=6.0))
    appender._queue_event(_transport(3, _T0 + 14, delay=6.0))
    appender.release(discard=True)
    assert console.export_text(clear=False) == "" and appender.retry_episode_open
    appender._render_one(ConversationEvent("t", "text", {"text": "Answer."}, _T0 + 30))
    rows = [row for row in _printed(console) if row]
    assert rows[0] == " ⟳ Rate limited · recovered after 3 retries (20s)"

    # An episode that ended while the pane had the screen was shown there.
    appender, console, _state = _appender()
    appender._render_one(_transport(1, _T0, delay=6.0))
    appender.hold()
    appender._queue_event(_transport(2, _T0 + 7, delay=6.0))
    appender._queue_event(ConversationEvent("t", "text", {"text": "Answer."}, _T0 + 30))
    appender.release(discard=True)
    assert not appender.retry_episode_open
    appender._render_one(ConversationEvent("t2", "text", {"text": "More."}, _T0 + 40))
    appender.flush()
    assert "Rate limited" not in console.export_text(clear=False)

    # The pane folds from the log, which has no settle signal: an episode whose
    # reply had only begun was not shown there as ended, so its row is still due.
    appender, console, _state = _appender()
    appender.hold()
    appender._queue_event(_transport(1, _T0, delay=6.0))
    appender._queue_event(_transport(2, _T0 + 7, delay=6.0))
    appender._queue_event(ConversationEvent("", RETRY_SETTLED_KIND, {}, _T0 + 14))
    appender.release(discard=True)
    assert appender.retry_episode_open and console.export_text(clear=False) == ""
    appender._render_one(ConversationEvent("t", "text", {"text": "Answer."}, _T0 + 30))
    rows = [row for row in _printed(console) if row]
    assert rows[0] == " ⟳ Rate limited · recovered after 2 retries (13s)"


def test_a_replay_feeds_the_open_episodes_events_again_and_counts_them_once() -> None:
    """Attaching to a session that is retrying replays its log into the same scrollback."""
    appender, console, _state = _appender()
    live = [_transport(1, _T0, delay=6.0), _transport(2, _T0 + 7, delay=6.0)]
    for event in live:
        appender._render_one(event)
    appender.replay_boundary(since=_T0, events=2)
    appender.replay(live)
    appender._render_one(_transport(3, _T0 + 14, delay=6.0))
    appender._render_one(ConversationEvent("t", "text", {"text": "Answer."}, _T0 + 30))
    appender.flush()
    rows = [row for row in _printed(console) if "Rate limited" in row]
    assert rows == [" ⟳ Rate limited · recovered after 3 retries (20s)"]


def test_a_screen_reader_hears_the_row_as_a_note() -> None:
    appender, console, _state = _appender(ui=UISettings(screen_reader=True))
    appender.replay([_transport(1, _T0), _transport(2, _T0 + 9), _step(1, _T0 + 90)])
    appender.print_events(
        [ConversationEvent("c", "turn_complete", {"interrupted": True}, _T0 + 99)]
    )
    rows = [row for row in _printed(console) if row]
    assert rows[0] == " Note: Rate limited · stopped by you after 2 retries"
    assert "⟳" not in console.export_text()


def test_the_ascii_glyph_set_marks_the_row_in_ascii() -> None:
    use_theme(BUILTIN_THEMES["dark"].with_glyphs(ASCII_GLYPHS))
    appender, console, _state = _appender()
    appender.replay(_recovered_episode())
    appender.flush()
    text = console.export_text()
    assert text.isascii()
    assert " ~ Rate limited - recovered after 10 retries" in text


def test_a_narrow_scrollback_cuts_the_row_and_never_wraps_it() -> None:
    appender, console, _state = _appender(width=40)
    appender.replay(_recovered_episode())
    appender.flush()
    rows = _printed(console)
    assert rows[0] == " ⟳ Rate limited · recovered after 10 re…"
    assert len(rows[0]) <= 40 and rows[1] == ""


# ── the live line ────────────────────────────────────────────────────────────


def _notice(**changes: object) -> RetryNotice:
    values: dict[str, object] = {
        "cause": RetryCause.RATE_LIMITED,
        "provider": "openai",
        "status_code": 429,
        "attempt": 7,
        "max_retries": 10,
        "quick_retries": 0,
        "seconds_left": 72,
        "next_try_at": _T0,
    }
    values.update(changes)
    return RetryNotice(**values)  # type: ignore[arg-type]


def _plain(markup: str) -> str:
    return Text.from_markup(markup).plain


def test_the_live_line_reads_cause_attempt_and_countdown() -> None:
    state = AppState.create()
    assert _plain(retry_row(state, _notice(), 130)) == (
        "⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 · next try in 1m 12s "
        "· no time limit · Esc stops"
    )
    assert _plain(retry_row(state, _notice(quick_retries=4), 130)) == (
        "⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 (4 quick retries) "
        "· next try in 1m 12s · no time limit · Esc stops"
    )
    assert _plain(retry_row(state, _notice(cause=RetryCause.NETWORK, status_code=None), 130)) == (
        "⟳ Network issue reaching openai · attempt 7 of 10 · next try in 1m 12s "
        "· no time limit · Esc stops"
    )


def test_a_ring_turns_while_the_request_is_out() -> None:
    state = AppState.create()
    out = _notice(seconds_left=0)
    marks = []
    for frame in range(RING_FRAMES):
        state.conversation.frame.set(frame)
        row = _plain(retry_row(state, out, 130))
        assert row.endswith("· attempt 7 of 10 · trying now · no time limit · Esc stops")
        marks.append(row[0])
    assert len(set(marks)) > 1 and "⟳" not in marks
    # While the wait runs the mark is still: only the seconds move.
    state.conversation.frame.set(3)
    assert _plain(retry_row(state, _notice(), 100))[0] == "⟳"


def test_a_narrow_terminal_drops_the_provider_first_and_keeps_the_wait() -> None:
    forms = live_forms(_notice(quick_retries=4))
    assert forms == (
        "Rate limited by openai (HTTP 429) · attempt 7 of 10 (4 quick retries) "
        "· next try in 1m 12s · no time limit",
        "Rate limited (HTTP 429) · attempt 7 of 10 (4 quick retries) "
        "· next try in 1m 12s · no time limit",
        "Rate limited · attempt 7 of 10 (4 quick retries) · next try in 1m 12s · no time limit",
        "Rate limited · attempt 7 of 10 · next try in 1m 12s · no time limit",
        "Rate limited · attempt 7 of 10 · next try in 1m 12s",
        "Rate limited · next try in 1m 12s",
        "next try in 1m 12s",
    )
    assert all("next try in 1m 12s" in form for form in forms)
    state = AppState.create()
    for cols in range(100, 12, -1):
        row = _plain(retry_row(state, _notice(quick_retries=4), cols))
        assert len(row) <= cols and "\n" not in row
        if cols >= len("⟳ next try in 1m 12s"):
            assert "next try in 1m 12s" in row, (cols, row)
    assert _plain(retry_row(state, _notice(quick_retries=4), 60)) == (
        "⟳ Rate limited · attempt 7 of 10 · next try in 1m 12s"
    )


def test_without_animation_the_line_changes_only_with_the_attempt() -> None:
    """AC 8: no ring, no countdown, no quick-retry count; one line per attempt."""
    state = AppState.create()
    state.ui.set(UISettings(reduced_motion=True))
    first = _plain(retry_row(state, _notice(), 100))
    assert first.startswith("⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 · next try at ")
    for seconds_left, quick, frame in ((71, 0, 1), (30, 2, 9), (1, 5, 14), (0, 9, 15)):
        state.conversation.frame.set(frame)
        row = retry_row(state, _notice(seconds_left=seconds_left, quick_retries=quick), 100)
        assert _plain(row) == first
    later = _plain(retry_row(state, _notice(attempt=8, next_try_at=_T0 + 90), 100))
    assert later != first and "attempt 8 of 10" in later and "\n" not in later
    # Before the first transport retry there is no attempt and no time to name.
    quick_only = _notice(cause=RetryCause.UNKNOWN, status_code=None, attempt=0, next_try_at=0.0)
    rows = {
        _plain(retry_row(state, replace(quick_only, quick_retries=n, seconds_left=n), 100))
        for n in range(1, 6)
    }
    assert rows == {"⟳ Request to openai failed · retrying · no time limit · Esc stops"}


def test_the_ascii_glyph_set_keeps_the_live_line_ascii() -> None:
    use_theme(BUILTIN_THEMES["dark"].with_glyphs(ASCII_GLYPHS))
    state = AppState.create()
    row = _plain(retry_row(state, _notice(), 100))
    assert row == (
        "~ Rate limited by openai (HTTP 429) - attempt 7 of 10 - next try in 1m 12s - no time limit"
    )
    # Every frame of the ASCII ring is drawn, the backslash included.
    marks = []
    for frame in (0, 5, 10, 15):
        state.conversation.frame.set(frame)
        marks.append(_plain(retry_row(state, _notice(seconds_left=0), 100))[0])
    assert marks == ["|", "/", "-", "\\"]


def test_the_live_region_holds_one_retry_row_however_many_attempts_there_were() -> None:
    state = AppState.create()
    conv = state.conversation
    assert running_rows(state, 100) == []
    conv.begin_turn("agent", "t1")
    for attempt in range(1, 8):
        conv.begin_retry(attempt, 10, 72.0, cause=RetryCause.RATE_LIMITED, provider="openai")
        conv.begin_step_retry(
            3.0, attempt=attempt + 1, max_retries=10, cause=RetryCause.UNKNOWN, provider="openai"
        )
        rows = [row for row in running_rows(state, 100) if row]
        assert len(rows) == 1 and f"attempt {attempt + 1} of 10" in _plain(rows[0])
    conv.end_retry()
    assert running_rows(state, 100) == []


def test_the_status_line_says_retrying_and_leaves_the_detail_to_the_live_line() -> None:
    state = AppState.create()
    conv = state.conversation
    conv.begin_turn("agent", "t1")
    conv.begin_retry(2, 5, 8.0, cause=RetryCause.RATE_LIMITED, provider="openai")
    line = _plain(StatusLine(state).markup(120))
    assert "Retrying" in line
    assert "(2/5)" not in line and "attempt" not in line and "8s" not in line
    conv.close_turn()
    assert "Retrying" not in _plain(StatusLine(state).markup(120))


# ── the store ────────────────────────────────────────────────────────────────


def test_the_notice_counts_down_then_stays_until_the_provider_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr("agenthicc.tui.conversation_store.time.monotonic", lambda: clock[0])
    monkeypatch.setattr("agenthicc.tui.conversation_store.time.time", lambda: _T0)
    conv = AppState.create().conversation
    conv.begin_turn("agent", "t1")
    conv.begin_retry(1, 3, 2.0, cause=RetryCause.TIMEOUT, provider="openai", status_code=504)
    notice = conv.retry()
    assert notice is not None
    assert (notice.cause, notice.provider, notice.status_code) == (
        RetryCause.TIMEOUT,
        "openai",
        504,
    )
    assert (notice.attempt, notice.max_retries, notice.seconds_left) == (1, 3, 2)
    assert notice.next_try_at == pytest.approx(_T0 + 2.0)
    clock[0] = 101.2
    conv.tick()
    assert conv.retry() is not None and conv.retry().seconds_left == 1  # type: ignore[union-attr]
    clock[0] = 102.5
    conv.tick()
    # The request is out: the line stays, with nothing left to count.
    assert conv.retry() is not None and conv.retry().seconds_left == 0  # type: ignore[union-attr]
    clock[0] = 200.0
    conv.tick()
    assert conv.retry() is not None
    conv.end_retry()
    assert conv.retry() is None


def test_step_retries_are_counted_on_the_running_attempt_and_reset_by_the_next() -> None:
    conv = AppState.create().conversation
    conv.begin_turn("agent", "t1")
    for delay in (1.0, 2.0):
        conv.begin_step_retry(
            delay, attempt=1, max_retries=10, cause=RetryCause.UNKNOWN, provider="openai"
        )
    notice = conv.retry()
    assert notice is not None
    # The step loop did not say why, so the cause is unknown; it is inside the first try.
    assert (notice.cause, notice.attempt, notice.quick_retries, notice.seconds_left) == (
        RetryCause.UNKNOWN,
        1,
        2,
        2,
    )
    assert notice.provider == "openai"
    conv.begin_retry(1, 10, 5.0, cause=RetryCause.RATE_LIMITED, provider="openai")
    assert conv.retry() is not None and conv.retry().quick_retries == 0  # type: ignore[union-attr]
    scheduled_for = conv.retry().next_try_at  # type: ignore[union-attr]
    conv.begin_step_retry(
        1.0, attempt=2, max_retries=10, cause=RetryCause.UNKNOWN, provider="openai"
    )
    again = conv.retry()
    assert again is not None
    # The next try is attempt 2; a retry that does not say why keeps the cause the episode had.
    assert (again.cause, again.attempt, again.quick_retries) == (RetryCause.RATE_LIMITED, 2, 1)
    # The attempt's own time stands; only the countdown follows the quick retry.
    assert (again.next_try_at, again.seconds_left) == (scheduled_for, 1)
    conv.close_turn()
    assert conv.retry() is None


# ── the announcer ────────────────────────────────────────────────────────────


def test_a_screen_reader_hears_each_attempt_once() -> None:
    assert retry_announcement(_notice()) == (
        "Rate limited by openai. Attempt 7 of 10. No time limit."
    )
    assert retry_announcement(_notice(attempt=0, cause=RetryCause.UNKNOWN)) == (
        "Request to openai failed. Retrying. No time limit."
    )
    appender, console, state = _appender(ui=UISettings(screen_reader=True))
    conv = state.conversation
    announcer = Announcer(state, appender)
    announcer.start()
    conv.begin_turn("agent", "t1")
    conv.begin_retry(1, 3, 30.0, cause=RetryCause.RATE_LIMITED, provider="openai")
    conv.tick()
    conv.begin_step_retry(
        4.0, attempt=2, max_retries=3, cause=RetryCause.UNKNOWN, provider="openai"
    )
    conv.begin_retry(2, 3, 30.0, cause=RetryCause.RATE_LIMITED, provider="openai")
    appender.flush()
    spoken = [row for row in _printed(console) if "Rate limited" in row]
    assert spoken == [
        "Rate limited by openai. Attempt 1 of 3. No time limit.",
        "Rate limited by openai. Attempt 2 of 3. No time limit.",
    ]
    announcer.stop()


def test_an_announcement_does_not_end_the_episode_it_announces() -> None:
    appender, console, _state = _appender()
    appender._render_one(_transport(1, _T0))
    appender.announce("Rate limited by openai. Attempt 1 of 10.")
    appender._render_one(_transport(2, _T0 + 9))
    appender._render_one(ConversationEvent("t", "text", {"text": "ok"}, _T0 + 99))
    appender.flush()
    rows = [row for row in _printed(console) if row]
    assert rows[0] == "Rate limited by openai. Attempt 1 of 10."
    assert rows[1].startswith(" ⟳ Rate limited · recovered after 2 retries")


# ── the final failure's count ────────────────────────────────────────────────


def test_the_failure_states_attempts_and_requests_and_keeps_its_advice() -> None:
    plain = failure_copy(FailureKind.RATE_LIMITED, provider="openai")
    counted = failure_copy(
        FailureKind.RATE_LIMITED,
        provider="openai",
        gave_up="gave up after 10 attempts over 17m 15s (121 requests)",
    )
    assert plain.message == "Rate limited by openai."
    assert counted.message == (
        "Rate limited by openai; gave up after 10 attempts over 17m 15s (121 requests)."
    )
    assert counted.action == plain.action
    overloaded = failure_copy(FailureKind.OVERLOADED, provider="openai", gave_up="gave up x")
    assert overloaded.message == "openai is overloaded; gave up x."
    # An interruption is not a failure that was retried to its end.
    stopped = failure_copy(FailureKind.CANCELLED, provider="openai", gave_up="gave up x")
    assert stopped.message == "The turn was interrupted."
