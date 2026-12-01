"""UXR-04: what a paused or stopped workflow run says on screen.

Covers the status segment (``phase N of M``, ``attempt N of M``, ``paused`` only
while paused, ``stopped`` after a stop), the closing row of an activity in which
a run stopped, the pause and resume rows, the handle's once-per-change reporting
and the run id prefix rule.
"""

from __future__ import annotations

import time

import pytest
from rich.console import Console
from rich.text import Text

from agenthicc.config import UISettings
from agenthicc.runners.workflow_recovery import (
    RUN_ID_PREFIX_MIN,
    RunIdMatch,
    match_run_id,
    run_id_ref,
)
from agenthicc.tui.conversation_store import AppState, ConversationEvent, ConversationStore
from agenthicc.tui.workspace.appender import ScrollBufferAppender
from agenthicc.tui.workspace.components import StatusLine
from agenthicc.workflows.phase_lifecycle import attempt_budget_restored_text, attempt_text
from agenthicc.workflows.plugin import WorkflowProgress, WorkflowRun

pytestmark = pytest.mark.unit

_TS = time.mktime((2026, 1, 1, 10, 20, 0, 0, 0, -1))


def _status(
    progress: WorkflowProgress | None,
    *,
    run_status: str = "running",
    reader: bool = False,
    width: int = 200,
) -> str:
    state = AppState.create()
    if reader:
        state.ui.set(UISettings(screen_reader=True))
    state.workflow_run.set(
        WorkflowRun(
            "run-1",
            "goal_flow",
            "x",
            "clarify",
            current_phase_index=0,
            total_phases=5,
            status=run_status,
        )
    )
    state.workflow_progress.set(progress)
    return Text.from_markup(StatusLine(state).markup(width)).plain


# ── the status segment ───────────────────────────────────────────────────────


def test_the_phase_counter_says_phase_and_the_attempt_counter_says_attempt() -> None:
    plain = _status(WorkflowProgress("run-1", "running", attempt=4, attempt_limit=5))
    assert "Clarify phase 1 of 5, attempt 4 of 5" in plain
    assert "1/5" not in plain and "4/5" not in plain


def test_the_first_attempt_is_not_shown_in_the_status_line() -> None:
    plain = _status(WorkflowProgress("run-1", "running", attempt=1, attempt_limit=5))
    assert "phase 1 of 5" in plain and "attempt" not in plain


def test_paused_shows_the_word_paused_only_while_paused() -> None:
    assert "paused" in _status(WorkflowProgress("run-1", "paused"), run_status="paused")
    assert "paused" not in _status(WorkflowProgress("run-1", "running"), run_status="paused")


def test_a_stopped_run_says_stopped_and_not_paused() -> None:
    plain = _status(WorkflowProgress("run-1", "stopped"), run_status="paused")
    assert "stopped" in plain and "paused" not in plain


def test_a_completed_run_shows_nothing() -> None:
    plain = _status(WorkflowProgress("run-1", "done"), run_status="complete")
    assert "goal_flow" not in plain
    assert "goal_flow" not in _status(WorkflowProgress("run-1", "running"), run_status="complete")


def test_a_runner_that_publishes_only_its_status_still_shows_paused() -> None:
    """A run without a handle has no progress; its own ``paused`` status stands."""
    plain = _status(None, run_status="paused")
    assert "paused" in plain and "phase 1 of 5" in plain


def test_the_progress_of_another_run_is_ignored() -> None:
    plain = _status(WorkflowProgress("other", "stopped"), run_status="running")
    assert "stopped" not in plain and "goal_flow" in plain


def test_under_a_screen_reader_the_segment_is_a_sentence_with_words() -> None:
    plain = _status(
        WorkflowProgress("run-1", "stopped", attempt=5, attempt_limit=5),
        run_status="paused",
        reader=True,
    )
    assert "workflow goal_flow, phase 1 of 5, Clarify, attempt 5 of 5, stopped" in plain


def test_a_narrow_line_drops_the_attempt_before_the_phase() -> None:
    wide = _status(WorkflowProgress("run-1", "running", attempt=4, attempt_limit=5), width=200)
    narrow = _status(WorkflowProgress("run-1", "running", attempt=4, attempt_limit=5), width=50)
    assert "attempt 4 of 5" in wide
    assert "attempt" not in narrow and "Clarify" in narrow


# ── the closing row of an activity ───────────────────────────────────────────


def _render(*events: tuple[str, dict[str, object]]) -> str:
    console = Console(record=True, markup=False, no_color=True, width=200)
    appender = ScrollBufferAppender(AppState.create(), console)
    for index, (kind, payload) in enumerate(events):
        appender._render_one(ConversationEvent(f"e{index}", kind, payload, _TS))
    return console.export_text()


def test_an_activity_that_ended_in_a_stop_reads_stopped_after() -> None:
    output = _render(
        ("turn_complete", {"elapsed_s": 8.0}),
        ("turn_complete", {"elapsed_s": 9.0}),
        ("activity_complete", {"elapsed_s": 43.0, "stopped": True}),
    )
    assert "✾ Stopped after 43s across 2 turns | 10:20 AM" in output
    assert "Done in" not in output


def test_a_one_turn_stop_still_says_it_stopped() -> None:
    output = _render(
        ("turn_complete", {"elapsed_s": 12.0}),
        ("activity_complete", {"elapsed_s": 12.2, "stopped": True}),
    )
    assert "✾ Stopped after 12s | 10:20 AM" in output and "Done in" not in output


def test_a_finished_activity_still_reads_done_in() -> None:
    output = _render(
        ("turn_complete", {"elapsed_s": 18.0}),
        ("turn_complete", {"elapsed_s": 29.0}),
        ("activity_complete", {"elapsed_s": 54.0}),
    )
    assert "Done in 54s across 2 turns" in output and "Stopped after" not in output


def test_an_interrupted_last_turn_keeps_its_own_row_and_adds_no_second_one() -> None:
    output = _render(
        ("turn_complete", {"elapsed_s": 9.0, "interrupted": True}),
        ("activity_complete", {"elapsed_s": 9.5, "stopped": True}),
    )
    assert "Interrupted after 9s" in output and "Stopped after" not in output


def test_the_store_marks_the_activity_only_while_one_is_open() -> None:
    conv = ConversationStore()
    conv.mark_activity_stopped()  # no activity: nothing to mark
    conv.begin_activity()
    conv.end_activity()
    first = [e for e in conv._events_by_id.values() if e.kind == "activity_complete"]
    assert first and "stopped" not in first[0].payload

    conv.begin_activity()
    conv.mark_activity_stopped()
    conv.end_activity()
    second = [e for e in conv._events_by_id.values() if e.kind == "activity_complete"]
    assert second[-1].payload.get("stopped") is True
    conv.begin_activity()
    conv.end_activity()
    third = [e for e in conv._events_by_id.values() if e.kind == "activity_complete"]
    assert "stopped" not in third[-1].payload


# ── the pause and resume rows ────────────────────────────────────────────────

_PAUSE = (
    "goal_flow paused at Clarify (attempt 4 of 5). Send a message to continue, or /workflow resume."
)


def test_the_pause_row_carries_its_glyph_and_the_resume_row_its_own() -> None:
    output = _render(
        ("system", {"text": _PAUSE, "severity": "info", "marker": "paused"}),
        (
            "system",
            {
                "text": "goal_flow resumed at Clarify; attempt budget restored (1 of 5)",
                "severity": "info",
                "marker": "resumed",
            },
        ),
    )
    assert f"⏸ {_PAUSE}" in output
    assert "▶ goal_flow resumed at Clarify; attempt budget restored (1 of 5)" in output


def test_under_a_screen_reader_the_rows_carry_words_not_glyphs() -> None:
    console = Console(record=True, markup=False, no_color=True, width=200)
    state = AppState.create()
    state.ui.set(UISettings(screen_reader=True))
    appender = ScrollBufferAppender(state, console)
    for index, (marker, text) in enumerate((("paused", _PAUSE), ("resumed", "goal_flow resumed"))):
        appender._render_one(
            ConversationEvent(f"e{index}", "system", {"text": text, "marker": marker}, _TS)
        )
    output = console.export_text()
    assert f"Paused: {_PAUSE}" in output and "Resumed: goal_flow resumed" in output
    assert "⏸" not in output and "▶" not in output


def test_a_system_notice_without_a_marker_is_unchanged() -> None:
    output = _render(("system", {"text": "Compacted 84 messages into 1 summary."}))
    assert "· Compacted 84 messages into 1 summary." in output


def test_attempt_wording_has_one_owner() -> None:
    assert attempt_text(4, 5) == "attempt 4 of 5"
    assert attempt_budget_restored_text(5) == "attempt budget restored (1 of 5)"


# ── run ids ──────────────────────────────────────────────────────────────────

_RUNS = (
    "23123b2f63e547f3b2513ba4ad742478",
    "23123c00aaaaaaaaaaaaaaaaaaaaaaaa",
    "9f8e7d6c5b4a39281716151413121110",
)


def test_the_sentence_and_the_command_name_a_run_by_the_same_text() -> None:
    ref = run_id_ref(_RUNS[0])
    assert ref == "23123b2f" and match_run_id(ref, _RUNS) == RunIdMatch(run_id=_RUNS[0])


def test_an_exact_id_always_matches_even_a_short_one() -> None:
    assert match_run_id("r1", ("r1", "r10")) == RunIdMatch(run_id="r1")


def test_a_unique_prefix_of_six_characters_matches() -> None:
    assert match_run_id("23123b", _RUNS) == RunIdMatch(run_id=_RUNS[0])
    assert match_run_id("9F8E7D", _RUNS) == RunIdMatch(run_id=_RUNS[2])


def test_an_ambiguous_prefix_names_its_candidates_and_selects_nothing() -> None:
    match = match_run_id("23123", _RUNS)
    assert match.too_short
    longer = match_run_id("23123", (*_RUNS, "23123b999999"))
    assert longer.run_id is None
    both = match_run_id("231230", ("231230aaaa", "231230bbbb"))
    assert both.run_id is None and both.candidates == ("231230aaaa", "231230bbbb")


def test_a_prefix_shorter_than_six_characters_is_refused_even_when_unique() -> None:
    assert RUN_ID_PREFIX_MIN == 6
    assert match_run_id("9f8e7", _RUNS) == RunIdMatch(too_short=True)


def test_text_that_starts_no_run_matches_nothing() -> None:
    assert match_run_id("deadbeef", _RUNS) == RunIdMatch()
    assert match_run_id("", _RUNS) == RunIdMatch()
