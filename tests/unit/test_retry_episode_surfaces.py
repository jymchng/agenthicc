"""PRD-277: every surface that shows retries shows the episode, not its events.

The transcript view and the fullscreen pane (one item per episode, expandable),
the agents hub's transcript and Activity column, a subagent worker's panel row,
and the producer side: the events a retry records are exactly what they were.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agenthicc.background.model import BackgroundSession
from agenthicc.background.worker import _WorkerReport
from agenthicc.config import ExecutionSettings
from agenthicc.runners.agent_turn import (
    AgentTurnRunner,
    _network_retry_detail,
    _network_retry_reason,
    _TurnRecoveryEventSink,
)
from agenthicc.subagents.pool import _WorkerProgress
from agenthicc.tui.actions import DEFAULT_ACTIONS
from agenthicc.tui.cbreak_reader import Key
from agenthicc.tui.conversation_store import AppState, ConversationEvent, ConversationStore
from agenthicc.tui.keymap import Keymap
from agenthicc.tui.retry_episode import (
    RETRY_EPISODE_KIND,
    RetryCause,
    RetryEpisode,
    RetryFolder,
    fold_retry_events,
    gave_up_phrase,
    step_retry_text,
)
from agenthicc.tui.transcript.log import EVENT_FORMAT, LogIndex, is_retry_line
from agenthicc.tui.transcript.sources import SessionLogSource
from agenthicc.tui.transcript.text import plain_text
from agenthicc.tui.transcript.view import TranscriptView
from agenthicc.tui.workspace.agents_hub.detail import read_transcript, transcript_line
from tests.transcript_support import event_line, use_sessions_dir, write_session

pytestmark = pytest.mark.unit

KEYMAP = Keymap.build(DEFAULT_ACTIONS)

_ERROR: dict[str, object] = {
    "message": "Rate limited by openai; retried 10 times.",
    "kind": "rate_limited",
    "provider": "openai",
    "action": {"hint": "Wait a moment, then send the message again."},
}


def _network(attempt: int, *, limit: int = 10, detail: str = "You") -> dict[str, object]:
    return {
        "attempt": attempt,
        "max_retries": limit,
        "delay_s": 76.8,
        "reason": "Rate limit reached",
        "detail": detail,
        "status_code": 429,
    }


def _retries(attempts: int, inner: int = 10) -> list[tuple[str, dict[str, object]]]:
    """*attempts* transport retries, each after *inner* provider-step retries."""
    events: list[tuple[str, dict[str, object]]] = []
    for attempt in range(1, attempts + 1):
        events += [("system", {"text": step_retry_text(n, 10)}) for n in range(1, inner + 1)]
        events.append(("network_retry", _network(attempt)))
    return events


def _reported_session() -> list[tuple[str, dict[str, object]]]:
    return [
        ("user_message", {"text": "summarise the design"}),
        ("turn_start", {"turn_id": "t1", "agent": "default", "model": "gpt"}),
        *_retries(10),
        ("error", dict(_ERROR)),
        ("turn_complete", {"elapsed_s": 1035.0, "failed": True, "tools": 0}),
    ]


def _recovered_session() -> list[tuple[str, dict[str, object]]]:
    """The reported session, but the provider answered after the tenth attempt."""
    return [
        ("user_message", {"text": "summarise the design"}),
        ("turn_start", {"turn_id": "t1", "agent": "default", "model": "gpt"}),
        *_retries(10),
        ("text", {"text": "Here is the summary."}),
        ("turn_complete", {"elapsed_s": 1035.0, "tools": 0}),
    ]


def _source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, object]]],
    **options: bool,
) -> SessionLogSource:
    use_sessions_dir(monkeypatch, tmp_path / "sessions")
    write_session(tmp_path / "sessions", "s", events)
    source = SessionLogSource("s", **options)
    assert source.wait_ready(10)
    return source


def _screen(view: TranscriptView, width: int = 110, height: int = 40) -> list[str]:
    return [row.plain.rstrip() for row in view.render(width, height)]


def _episode_of(event: ConversationEvent | None) -> RetryEpisode:
    assert event is not None and event.kind == RETRY_EPISODE_KIND
    episode = event.payload["episode"]
    assert isinstance(episode, RetryEpisode)
    return episode


# ── the transcript view ──────────────────────────────────────────────────────


def test_the_log_index_makes_one_item_of_the_whole_episode(tmp_path: Path) -> None:
    path = write_session(tmp_path, "s", _reported_session())
    index = LogIndex(path, EVENT_FORMAT)
    index.scan()
    assert [index.kind(item) for item in range(index.count)] == [
        "user_message",
        "turn_start",
        RETRY_EPISODE_KIND,
        "error",
        "turn_complete",
    ]
    # The item starts at the first retry line and its episode ends at the last.
    lines = path.read_bytes().splitlines(keepends=True)
    offsets = [sum(len(line) for line in lines[:number]) for number in range(len(lines) + 1)]
    assert index.starts[2] == offsets[2]
    assert index.episode_ends[2] == offsets[2 + 110]
    assert sum(is_retry_line(line) for line in lines) == 110


def test_the_view_shows_the_reported_episode_as_one_row_and_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UXR-06 acceptance 4 in the transcript view: the failure is the only notice."""
    source = _source(tmp_path, monkeypatch, _reported_session())
    view = TranscriptView(source, KEYMAP)
    text = "\n".join(_screen(view))
    assert source.count() == 5
    assert "gave up after 10 attempts" not in text
    assert not source.can_expand(2) and source.rows(2, 110, False) == []
    assert "Rate limited by openai; retried 10 times." in text
    assert "Provider step failed" not in text
    assert "Network issue" not in text
    assert "attempt 1 of 10" not in text


def test_enter_on_the_episode_lists_every_attempt_and_enter_again_folds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 6: expanding the summary row of a recovered episode lists every attempt."""
    source = _source(tmp_path, monkeypatch, _recovered_session())
    view = TranscriptView(source, KEYMAP)
    view.render(110, 40)
    assert source.can_expand(2)
    view.select(2)
    view.handle_key(Key.ENTER, "")
    opened = _screen(view)
    for attempt in range(1, 11):
        row = next(row for row in opened if f"attempt {attempt} of 10" in row)
        assert "HTTP 429" in row and "wait 1m 16s" in row and "10 quick retries" in row
    assert not any("provider said" in row for row in opened)
    view.handle_key(Key.ENTER, "")
    assert not any("attempt 1 of 10" in row for row in _screen(view))


def test_copy_and_search_read_the_episode_not_its_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _source(tmp_path, monkeypatch, _recovered_session())
    copied = source.plain_text(2)
    assert copied.splitlines()[0].startswith("Rate limited · recovered after 10 retries")
    assert len(copied.splitlines()) == 11 and copied.count(" of 10 · HTTP 429") == 10
    # One retry line reads as what failed, for search.
    assert plain_text("network_retry", _network(1)) == (
        "Rate limited (HTTP 429)\nRate limit reached"
    )
    whole = _network(1, detail="You've exceeded your current quota.")
    assert plain_text("network_retry", whole).endswith("\nYou've exceeded your current quota.")
    # Search finds the episode by what its row says, and not by its folded events.
    for query, hits in (("Rate limited", [2]), ("attempt 7 of 10", [2]), ("step failed", [])):
        job = source.start_search(query)
        deadline = time.monotonic() + 10
        while not job.done:
            assert time.monotonic() < deadline, "the search did not finish"
            time.sleep(0.01)
        assert job.hits == hits, query


def test_an_episode_that_recovered_at_once_is_an_empty_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "hi"}),
        ("network_retry", {**_network(1), "delay_s": 0.5}),
        ("text", {"text": "Hello."}),
    ]
    source = _source(tmp_path, monkeypatch, events)
    assert source.index.kind(1) == RETRY_EPISODE_KIND
    assert source.rows(1, 100, False) == []
    assert not source.can_expand(1)
    assert "retry" not in "\n".join(_screen(TranscriptView(source, KEYMAP))).lower()


def test_a_running_episode_is_followed_and_its_row_changes_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opening: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "go"}),
        ("network_retry", _network(1)),
        ("network_retry", _network(2)),
    ]
    source = _source(tmp_path, monkeypatch, opening)
    view = TranscriptView(source, KEYMAP)
    first = "\n".join(_screen(view))
    assert source.count() == 2
    assert "Rate limited · attempt 2 of 10" in first
    path = tmp_path / "sessions" / "s" / "conversation.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event_line(3, "network_retry", _network(3)) + "\n")
    assert view.tick() is True
    grown = "\n".join(_screen(view))
    assert source.count() == 2
    assert "Rate limited · attempt 3 of 10" in grown and "attempt 2 of 10" not in grown
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event_line(4, "mcp_server_failure", {"text": "MCP down"}) + "\n")
        handle.write(event_line(5, "error", dict(_ERROR)) + "\n")
    assert view.tick() is True
    ended = "\n".join(_screen(view))
    assert source.count() == 4
    # The failure is the notice: the episode it ended leaves no row of its own.
    assert "gave up" not in ended and "attempt 3 of 10" not in ended
    assert "Rate limited by openai" in ended


def test_the_fullscreen_pane_leaves_a_running_episode_to_the_live_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC 2 in the fullscreen layout: the pane adds no row while the episode runs."""
    running: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "go"}),
        ("network_retry", _network(1)),
        ("network_retry", _network(2)),
    ]
    pane = _source(tmp_path, monkeypatch, running, show_open_retries=False)
    assert pane.rows(1, 100, False) == []
    path = tmp_path / "sessions" / "s" / "conversation.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(event_line(3, "text", {"text": "Done."}) + "\n")
    pane.refresh()
    rows = [row.plain.strip() for row in pane.rows(1, 100, False)]
    # One second between the two retry events, then the second one's 76.8 s wait.
    assert rows == ["⟳ Rate limited · recovered after 2 retries (1m 17s)"]


def test_the_fullscreen_layout_asks_for_no_running_episode_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenthicc.tui.transcript.fullscreen import FullscreenLayout

    use_sessions_dir(monkeypatch, tmp_path / "sessions")
    write_session(tmp_path / "sessions", "s", [("network_retry", _network(1))])
    layout = FullscreenLayout("s", lambda: KEYMAP)
    try:
        assert layout.source.wait_ready(10)
        assert layout.source.rows(0, 100, False) == []
        assert layout.noted.revision() == layout.source.revision()
    finally:
        layout.close()


@pytest.mark.parametrize("running", [True, False])
def test_leaving_fullscreen_prints_an_episode_that_began_before_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, running: bool
) -> None:
    """An episode running when the pane began had no row yet; one settled before it had."""
    from io import StringIO

    from rich.console import Console

    from agenthicc.tui.transcript.fullscreen import FullscreenLayout

    use_sessions_dir(monkeypatch, tmp_path / "sessions")
    before: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "go"}),
        ("network_retry", _network(1)),
        ("mcp_server_failure", {"text": "MCP down"}),
        ("network_retry", _network(2)),
    ]
    path = write_session(tmp_path / "sessions", "s", before)
    layout = FullscreenLayout("s", lambda: KEYMAP, episode_running=running)
    try:
        assert layout.source.wait_ready(10)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(event_line(4, "network_retry", _network(3)) + "\n")
            handle.write(event_line(5, "text", {"text": "Done."}) + "\n")
        console = Console(file=StringIO(), record=True, width=100, color_system=None)
        printed = layout.print_exit_transcript(console)
    finally:
        layout.close()
    rows = [row.rstrip() for row in console.export_text().splitlines() if row.strip()]
    if running:
        assert printed == 2
        assert rows[0].startswith(" ⟳ Rate limited · recovered after 3 retries (")
        assert "Done." in rows[1]
    else:
        assert printed == 1
        assert len(rows) == 1 and "Done." in rows[0]


def test_leaving_fullscreen_leaves_a_still_running_episode_to_the_scrollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from io import StringIO

    from rich.console import Console

    from agenthicc.tui.transcript.fullscreen import FullscreenLayout

    use_sessions_dir(monkeypatch, tmp_path / "sessions")
    path = write_session(tmp_path / "sessions", "s", [("network_retry", _network(1))])
    layout = FullscreenLayout("s", lambda: KEYMAP, episode_running=True)
    try:
        assert layout.source.wait_ready(10)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(event_line(1, "network_retry", _network(2)) + "\n")
        console = Console(file=StringIO(), record=True, width=100, color_system=None)
        assert layout.print_exit_transcript(console) == 0
    finally:
        layout.close()
    assert console.export_text().strip() == ""


# ── the agents hub ───────────────────────────────────────────────────────────


def _journal(tmp_path: Path, events: list[tuple[str, dict[str, object]]]) -> Path:
    return write_session(tmp_path, "background", events)


def test_the_hub_transcript_shows_a_failed_episode_as_the_failure_alone(tmp_path: Path) -> None:
    lines = read_transcript(_journal(tmp_path, _reported_session()), tail_bytes=1 << 20)
    assert [(line.role, line.status) for line in lines] == [("you", ""), ("error", "✗")]
    assert not any("Provider step failed" in line.text for line in lines)
    recovered = read_transcript(_journal(tmp_path, _recovered_session()), tail_bytes=1 << 20)
    rows = [line for line in recovered if line.status == "⟳"]
    assert len(rows) == 1 and rows[0].text.startswith("Rate limited · recovered after 10 retries (")


def test_a_running_sessions_last_line_is_where_its_episode_stands(tmp_path: Path) -> None:
    running: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "go"}),
        *_retries(7, inner=2),
        ("system", {"text": step_retry_text(1, 10)}),
    ]
    lines = read_transcript(_journal(tmp_path, running), tail_bytes=1 << 20)
    assert lines[-1].role == "system" and lines[-1].status == "⟳"
    assert lines[-1].text == "Rate limited · attempt 7 of 10 (1 quick retry)"


def test_the_peek_shows_the_episode_when_it_is_the_newest_thing(tmp_path: Path) -> None:
    from agenthicc.tui.workspace.agents_hub.detail import RETRY_STATUS, DetailData
    from agenthicc.tui.workspace.agents_hub.render import peek_lines

    session = BackgroundSession.create("s", title="s", cwd="/", workflow_name="", intent="i")
    running: list[tuple[str, dict[str, object]]] = [
        ("user_message", {"text": "go"}),
        ("text", {"text": "Reading the scheduler. More."}),
        *_retries(3, inner=0),
    ]
    transcript = read_transcript(_journal(tmp_path, running), tail_bytes=1 << 20)
    assert transcript[-1].status == RETRY_STATUS
    data = DetailData(session_id=session.session_id, attempt=1, transcript=transcript)
    peek = [line.plain.rstrip() for line in peek_lines(session, data, None, 100, now=0.0)]
    assert "   retry     Rate limited · attempt 3 of 10" in peek
    # Once the session has moved on, the peek is as it was.
    moved_on = read_transcript(
        _journal(tmp_path, [*running, ("text", {"text": "Done."})]), tail_bytes=1 << 20
    )
    data = DetailData(session_id=session.session_id, attempt=1, transcript=moved_on)
    peek = [line.plain for line in peek_lines(session, data, None, 100, now=0.0)]
    assert not any("retry" in line for line in peek)


def test_a_retry_event_alone_is_no_hub_line() -> None:
    assert transcript_line("network_retry", _network(1)) is None
    assert transcript_line("retry_episode", {"episode": "not an episode"}) is None


def test_the_background_workers_activity_is_the_running_retry(tmp_path: Path) -> None:
    report = _WorkerReport(
        BackgroundSession.create("s", title="s", cwd="/", workflow_name="", intent="i")
    )
    app_state = AppState.create()
    conversation = ConversationStore()
    app_state.conversation = conversation
    unbind = report.bind(SimpleNamespace(app_state=app_state, usage_ledger=None))  # type: ignore[arg-type]
    conversation.append_event("text", {"text": "Reading the scheduler. More."})
    assert report.activity == "Reading the scheduler."
    conversation.begin_turn("agent", "t1")
    conversation.begin_retry(
        2, 5, 30.0, cause=RetryCause.RATE_LIMITED, provider="openai", status_code=429
    )
    conversation.begin_step_retry(
        1.0, attempt=2, max_retries=5, cause=RetryCause.UNKNOWN, provider="openai"
    )
    assert report.activity == ("Rate limited by openai (HTTP 429) · attempt 2 of 5 (1 quick retry)")
    # A completed attempt keeps the report line, never the retry.
    assert report.line == "Reading the scheduler."
    conversation.end_retry()
    assert report.activity == "Reading the scheduler."
    unbind()
    conversation.begin_retry(3, 5, 1.0, cause=RetryCause.RATE_LIMITED)
    assert report.activity == "Reading the scheduler."


# ── a subagent worker ────────────────────────────────────────────────────────


def test_a_workers_retry_is_written_on_its_own_panel_row() -> None:
    pool = MagicMock()
    progress = _WorkerProgress(pool, "task-0", "explorer #1", "explorer")

    class RateLimited(Exception):
        status_code = 429

    progress.retry_scheduled("network_retry", 2, 5, RateLimited("slow down"))
    pool._update.assert_called_once_with(
        "task-0", activity="Rate limited (HTTP 429) · attempt 2 of 5"
    )
    pool._record.assert_not_called()
    pool.reset_mock()
    progress.retry_scheduled("provider_recovery_retry", 1, 3, ValueError("bad request"))
    pool._update.assert_called_once_with("task-0", activity="Request rejected · attempt 1 of 3")


# ── the producer: the events are unchanged ───────────────────────────────────


def _runner(conversation: ConversationStore | None, provider: str = "openai") -> AgentTurnRunner:
    runner = AgentTurnRunner.__new__(AgentTurnRunner)
    transport = SimpleNamespace(_config=SimpleNamespace(provider=provider))
    runner._ctx = SimpleNamespace(  # type: ignore[assignment]
        conv_store=conversation,
        processor=None,
        runner=SimpleNamespace(_transport=transport),
        exec_cfg=None,
        conversation_id="",
    )
    runner._intent_id = "turn-1"
    return runner


class _RateLimitError(Exception):
    status_code = 429


async def test_a_transport_retry_records_the_same_event_and_starts_the_live_line() -> None:
    """AC 7: the session log's event is exactly what it was."""
    conversation = AppState.create().conversation
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)
    await _runner(conversation)._emit_retry(1, 10, 0.8, _RateLimitError("rate limited"))
    assert [(event.kind, event.payload) for event in events] == [
        (
            "network_retry",
            {
                "attempt": 1,
                "max_retries": 10,
                "delay_s": 0.8,
                "reason": "Rate limit reached",
                "detail": "rate limited",
                "status_code": 429,
                # UXR-06: the failure's own cause is recorded with it.
                "cause": "rate_limited",
            },
        )
    ]
    notice = conversation.retry()
    assert notice is not None
    assert (notice.cause, notice.provider, notice.status_code, notice.attempt) == (
        RetryCause.RATE_LIMITED,
        "openai",
        429,
        1,
    )


async def test_a_rejected_request_retry_records_the_same_event() -> None:
    conversation = AppState.create().conversation
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)

    class BadRequest(Exception):
        status_code = 400

    await _runner(conversation, provider="")._emit_irrecoverable_retry(
        2, 5, 1.0, BadRequest("model is not available")
    )
    assert [(event.kind, event.event_id, event.payload) for event in events] == [
        (
            "provider_recovery_retry",
            "provider-recovery:turn-1:retry:2",
            {
                "recovery_id": "provider-recovery:turn-1",
                "attempt": 2,
                "max_retries": 5,
                "delay_s": 1.0,
                "reason": "Provider rejected the request",
                "detail": "model is not available",
                "status_code": 400,
                "category": "irrecoverable_provider",
            },
        )
    ]
    notice = conversation.retry()
    assert notice is not None and notice.cause is RetryCause.REJECTED and notice.provider == ""


async def test_the_kernel_still_receives_one_event_for_each_retry() -> None:
    """AC 7: the kernel event stream is what it was."""
    from agenthicc.kernel import Event

    emitted: list[Event] = []

    class Processor:
        async def emit(self, event: Event) -> None:
            emitted.append(event)

    runner = _runner(AppState.create().conversation)
    runner._ctx.processor = Processor()  # type: ignore[assignment]
    await runner._emit_retry(3, 10, 2.5, _RateLimitError("rate limited"))
    await runner._emit_irrecoverable_retry(1, 5, 1.0, ValueError("model is not available"))
    assert [(event.event_type, event.payload) for event in emitted] == [
        (
            "TransportRetryScheduled",
            {
                "scope": "agent_turn",
                "attempt": 3,
                "max_retries": 10,
                "delay_s": 2.5,
                "error_type": "_RateLimitError",
            },
        ),
        (
            "ProviderRecoveryRetryScheduled",
            {
                "scope": "agent_turn",
                "recovery_id": "provider-recovery:turn-1",
                "attempt": 1,
                "max_retries": 5,
                "delay_s": 1.0,
                "error_type": "ValueError",
                "category": "irrecoverable_provider",
            },
        ),
    ]


async def test_a_retry_with_no_conversation_store_records_nothing() -> None:
    await _runner(None)._emit_retry(1, 3, 0.0, _RateLimitError("rate limited"))


async def test_a_step_retry_records_the_same_system_text_and_counts_on_the_live_line() -> None:
    conversation = AppState.create().conversation
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)
    runner = _runner(conversation)
    sink = _TurnRecoveryEventSink(
        SimpleNamespace(), conversation, lambda step: None, None, runner._note_step_retry
    )

    class AgentStepRetryScheduled:
        run_id = "turn-1"
        step_id = "turn-1:0"
        retry_number = 2
        max_retries = 10
        delay_s = 4.0
        error_kind = "TransientTransportError"

    await sink.on_signal(AgentStepRetryScheduled())
    assert [(event.kind, event.payload) for event in events] == [
        ("system", {"text": "⟳ Provider step failed; retrying (2/10)…"})
    ]
    notice = conversation.retry()
    assert notice is not None
    assert (notice.quick_retries, notice.seconds_left, notice.provider) == (1, 4, "openai")


def test_the_providers_message_is_taken_whole() -> None:
    """AC 5: the apostrophe in ``You've`` ended the message at ``You``."""
    error = _RateLimitError(
        "Error code: 429 - {'error': {'message': \"You've exceeded your current quota, "
        "please check your plan and billing details.\", 'type': 'insufficient_quota'}}"
    )
    assert _network_retry_detail(error) == (
        "You've exceeded your current quota, please check your plan and billing details."
    )
    quoted = _RateLimitError('{"error": {"message": "The model said \\"wait\\" twice.", "x": 1}}')
    assert _network_retry_detail(quoted) == 'The model said \\"wait\\" twice.'
    single = _RateLimitError(
        "Error code: 429 - {'error': {'message': 'Service temporarily unavailable. "
        "All endpoints are currently overloaded. Please try again later.'}} | "
        "provider='openai' | secret=should-not-be-shown"
    )
    assert _network_retry_reason(single) == "Provider temporarily unavailable"
    assert _network_retry_detail(single) == (
        "Service temporarily unavailable. All endpoints are currently overloaded. "
        "Please try again later."
    )
    long = _RateLimitError(json.dumps({"message": "word " * 100}))
    cut = _network_retry_detail(long)
    assert len(cut) == 240 and cut.endswith("…")


# ── a whole turn ─────────────────────────────────────────────────────────────


class _FailingRunner:
    """A runner whose stream fails *failures* times with a 429, then answers.

    A call numbered in *answers_then_fails* sends one empty chunk first: the
    provider answered, and the stream broke before anything was recorded.
    """

    supports_step_recovery = False

    def __init__(self, failures: int, answers_then_fails: tuple[int, ...] = ()) -> None:
        self.failures = failures
        self.answers_then_fails = answers_then_fails
        self.calls = 0

    async def run_stream(self, _agent: object, message: str, **kwargs: object) -> object:
        from lauren_ai import CompletionChunk
        from lauren_ai._exceptions import TransientTransportError

        self.calls += 1
        memory = kwargs["memory"]
        memory.add_user(message)  # type: ignore[attr-defined]
        failing = self.calls <= self.failures
        answers_first = self.calls in self.answers_then_fails

        async def stream() -> object:
            if answers_first:
                yield CompletionChunk()
            if failing:
                raise TransientTransportError("rate limited", status_code=429)
            yield CompletionChunk(delta="recovered")
            yield CompletionChunk(stop_reason="end_turn")

        return stream()


def _turn(tmp_path: Path, conversation: ConversationStore, retries: int) -> AgentTurnRunner:
    from agenthicc.memory.journal import ConversationJournal
    from agenthicc.memory.journaled import JournaledShortTermMemory
    from agenthicc.runners.agent_turn_context import AgentTurnContext

    memory = JournaledShortTermMemory(ConversationJournal(tmp_path / "conversation.jsonl"))
    ctx = AgentTurnContext(
        text="continue",
        runner=SimpleNamespace(_signals=None),  # type: ignore[arg-type]
        processor=None,  # type: ignore[arg-type]
        session_memory=memory,
        conv_store=conversation,
        exec_cfg=ExecutionSettings(
            provider="openai",
            transport_max_retries=retries,
            transport_retry_base_delay_s=0.0,
        ),
    )
    runner = AgentTurnRunner(ctx)
    runner._intent_id = "retrying-turn"
    runner._agent_id = "agent-retrying"
    runner._model_id = "test-model"
    return runner


async def test_a_turn_that_gives_up_states_the_attempts_and_requests_of_its_events(
    tmp_path: Path,
) -> None:
    """AC 4: the final count matches the events the turn recorded."""
    from lauren_ai._exceptions import TransientTransportError

    conversation = AppState.create().conversation
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)
    conversation.begin_turn("agent", "t1")
    runner = _turn(tmp_path, conversation, retries=3)
    active = _FailingRunner(failures=99)
    with pytest.raises(TransientTransportError):
        await runner._stream(object(), "continue", active)  # type: ignore[arg-type]
    assert active.calls == 4
    kinds = [event.kind for event in events]
    assert kinds.count("network_retry") == 3
    error = next(event for event in events if event.kind == "error")
    # The episode that ended in the failure leaves no row: the failure says its count.
    assert not [event for event in fold_retry_events(events) if event.kind == RETRY_EPISODE_KIND]
    folder = RetryFolder()
    for event in events[: events.index(error)]:
        folder.feed(event)
    pending = folder.pending("gave_up", ended_at=error.timestamp)
    assert pending is not None
    episode = pending
    assert (len(episode.attempts), episode.requests, episode.outcome) == (3, 4, "gave_up")
    # The failure block and the summary row are counted from the same events.
    assert error.payload["message"] == f"Rate limited by openai; {gave_up_phrase(episode)}."
    assert "gave up after 3 attempts over " in str(error.payload["message"])
    assert "(4 requests)" in str(error.payload["message"])
    assert error.payload["action"] == {
        "hint": "Wait a moment, then send the message again.",
        "commands": [],
    }
    assert conversation.retry() is None


async def test_a_turn_that_recovers_takes_the_live_line_down_at_the_first_chunk(
    tmp_path: Path,
) -> None:
    conversation = AppState.create().conversation
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)
    seen: list[int | None] = []
    conversation.retry.subscribe(
        lambda: seen.append(notice.attempt if (notice := conversation.retry()) else None)
    )
    conversation.begin_turn("agent", "t1")
    runner = _turn(tmp_path, conversation, retries=3)
    active = _FailingRunner(failures=2)
    await runner._stream(object(), "continue", active)  # type: ignore[arg-type]
    assert active.calls == 3
    assert [event.kind for event in events if event.kind in ("network_retry", "text", "error")] == [
        "network_retry",
        "network_retry",
        "text",
    ]
    # One line for both attempts, gone when the provider answered.
    assert seen[0] == 1 and 2 in seen and seen[-1] is None
    assert seen.index(None) > seen.index(2)
    # A later failure of the same turn would start a new count.
    assert runner._retry_tally is not None and not runner._retry_tally.open


async def test_a_failure_after_an_answer_counts_its_own_episode_in_the_row_and_the_block(
    tmp_path: Path,
) -> None:
    """The live row and the failure block agree when a turn has two episodes."""
    from io import StringIO

    from lauren_ai._exceptions import TransientTransportError
    from rich.console import Console

    from agenthicc.tui.workspace.appender import ScrollBufferAppender

    state = AppState.create()
    conversation = state.conversation
    console = Console(file=StringIO(), record=True, width=120, color_system=None)
    appender = ScrollBufferAppender(state, console)
    appender.mount()
    events: list[ConversationEvent] = []
    conversation.on_event(events.append)
    conversation.begin_turn("agent", "t1")
    runner = _turn(tmp_path, conversation, retries=3)
    # The second request is answered, then breaks: the first episode is over.
    active = _FailingRunner(failures=99, answers_then_fails=(2,))
    with pytest.raises(TransientTransportError):
        await runner._stream(object(), "continue", active)  # type: ignore[arg-type]
    appender.unmount()
    assert [event.kind for event in events].count("network_retry") == 3
    error = next(event for event in events if event.kind == "error")
    message = str(error.payload["message"])
    assert message.startswith("Rate limited by openai; gave up after 2 attempts over ")
    assert message.endswith("(3 requests).")
    rows = [row.rstrip() for row in console.export_text().splitlines() if row.strip()]
    # The first episode recovered at once and leaves no row; the second ended in the failure,
    # which is the one notice of it.
    assert not [row for row in rows if row.startswith(" ⟳ ")]
    assert f" ✗ {message}" in rows
