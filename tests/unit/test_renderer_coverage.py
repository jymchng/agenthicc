"""BEAU-1 / TUX-06: every registered event kind has a renderer and a snapshot.

Each case renders through ``ScrollBufferAppender`` at 80 columns in all three
tool detail levels and is compared with ``tests/fixtures/tux06/snapshots``.
A new renderer must add a case here in the same change that registers it.

Regenerate the snapshots after an intended visual change with::

    AGENTHICC_UPDATE_SNAPSHOTS=1 pytest tests/unit/test_renderer_coverage.py
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from agenthicc.tui.conversation_store import AppState, ConversationEvent
from agenthicc.tui.retry_episode import RetryAttempt, RetryCause, RetryEpisode, RetryOutcome
from agenthicc.tui.workspace.appender import (
    _RENDERERS,
    TOOL_DETAIL_LEVELS,
    ScrollBufferAppender,
    set_session_tool_detail,
)

pytestmark = pytest.mark.unit

_SNAPSHOTS = Path(__file__).resolve().parents[1] / "fixtures" / "tux06" / "snapshots"
_T0 = 1_767_243_843.0  # 2026-01-01 05:04:03 UTC

_TOOL = {
    "tool_use_id": "t",
    "name": "run_bash",
    "success": True,
    "state": "exited",
    "ready": None,
    "summary": "uv run pytest -q",
    "summary_detail": "in agenthicc/",
    "args": {"command": "cd agenthicc && uv run pytest -q"},
    "duration_ms": 2_400,
    "output_lines": ["collected 3 items", "", "...", "3 passed in 0.10s"],
    "output_head": 4,
    "output_total": 4,
    "exit_code": 0,
    "error_code": None,
}


def _episode(
    outcome: RetryOutcome, *, attempts: int, provider: str = "", trailing: int = 0
) -> RetryEpisode:
    """An episode of *attempts* rate-limited tries, 40 s apart, each after two quick retries."""
    tries = tuple(
        RetryAttempt(
            number=number,
            limit=5,
            delay_s=38.4,
            cause=RetryCause.RATE_LIMITED,
            status_code=429,
            reason="Rate limit reached",
            detail="You've exceeded your current quota, please check your plan.",
            at=_T0 + 40 * number,
            quick_retries=2,
        )
        for number in range(1, attempts + 1)
    )
    return RetryEpisode(
        attempts=tries,
        trailing_quick_retries=trailing,
        outcome=outcome,
        cause=RetryCause.RATE_LIMITED,
        provider=provider,
        status_code=429,
        started_at=_T0,
        ended_at=_T0 + 40 * attempts + 38.4,
    )


#: One or more payloads per kind: the second form exercises another branch.
CASES: dict[str, list[dict[str, object]]] = {
    "turn_start": [{"agent": "reviewer", "model": "sonnet-4.6", "agent_name": "x"}],
    "user_message": [{"text": "Fix the failing tests in @src/app.py please"}],
    "text": [
        {"text": "I'll run the tests first."},
        {"text": "Then the lint, which I will cut s", "interrupted": True},
        {"text": "Half an answer when the provider fa", "interrupted": True, "incomplete": True},
    ],
    # The finished blocks of an answer still being written (UXR-03): printed once.
    "text_stream": [
        {"turn_id": "t1", "offset": 0, "text": "First.\n\n", "markdown": "First.\n\n", "carry": ""},
        {
            "turn_id": "t1",
            "offset": 8,
            "text": "Second.\n\n",
            "markdown": "Second.\n\n",
            "carry": "",
        },
        {
            "turn_id": "t1",
            "offset": 8,
            "text": "Second.\n\n",
            "markdown": "Second.\n\n",
            "carry": "",
        },
    ],
    "model_changed": [
        {"provider": "openai", "model": "gpt-4o", "profile": "", "previous": "anthropic/x"},
        {"provider": "openai", "model": "gpt-w", "profile": "work", "previous": "openai/gpt-4o"},
    ],
    "thinking_step": [{"step": "Comparing the recovery flow", "done": False}],
    "mention_chips": [
        {
            "chips": [
                {"raw": "@src/app.py", "kind": "file", "ok": True},
                {
                    "raw": "@docs/missing.md",
                    "kind": "unresolved",
                    "ok": False,
                    "reason": "not found",
                },
            ]
        }
    ],
    "tool_complete": [
        _TOOL,
        {
            **_TOOL,
            "state": "failed",
            "exit_code": 1,
            "output_lines": ["FAIL src/App.test.tsx", "  Unable to find the text"],
            "output_head": 2,
            "output_total": 2,
        },
    ],
    "file_modified": [
        {
            "path": "src/app.py",
            "old_lines": ["a = 1", "b = 2"],
            "new_lines": ["a = 1", "b = 3"],
            "tool": "patch_file",
        },
        {"path": "src/new.py", "old_lines": [], "new_lines": ["x = 1"], "tool": "write_file"},
    ],
    "error": [{"message": "Agent turn failed", "detail": "Provider returned HTTP 400"}],
    "system": [{"text": "Compacted 12 messages"}],
    "authored_published": [
        {
            "summary": "skill release-notes · 7c1fb2d6d919 · loaded · /authored rollback release-notes"
        }
    ],
    "workflow_frame": [
        {
            "name": "create_tools",
            "action": "entered",
            "origin": "agent",
            "text": (
                "Activate the create_tools workflow so the user can author one "
                "or more new agenthicc tools for this project."
            ),
        },
        {"name": "create_tools", "action": "returned", "text": "Prepared two [draft] tools"},
        {"name": "release", "action": "abandoned"},
    ],
    "background_handoff": [{"session_id": "6b9f7614-8ca1-4d2e", "status": "running"}],
    "compaction_status": [
        {"status": "started", "before_tokens": 9000},
        {
            "status": "compacted_summary",
            "after_tokens": 849,
            "elapsed_s": 3.2,
            "label": "Compacted → ~849 tokens",
        },
        {
            "status": "blocked_irreducible_context",
            "elapsed_s": 3.4,
            "label": "Compaction blocked: no protocol-safe history boundary can fit",
        },
    ],
    "announcement": [{"text": "Agent finished."}],
    "tool_recovery": [{"text": "Tool execution was interrupted."}],
    "mcp_server_failure": [{"text": "MCP server github is unavailable.", "required": False}],
    # Presentation only: the retry events of one episode, folded (PRD-277).
    "retry_episode": [
        {"episode": _episode("recovered", attempts=3)},
        {"episode": _episode("gave_up", attempts=2, provider="openai", trailing=4)},
        {"episode": _episode("cancelled", attempts=1)},
        {"episode": _episode("open", attempts=2, trailing=1)},
    ],
    "goal_list_mutated": [{"operation": "append", "index": 2, "goal_count": 3}],
    "phase_control_requested": [
        {"operation": "postpone", "phase_id": "build", "reason": "waiting"}
    ],
    "phase_plan_mutated": [{"operation": "skip", "phase_id": "build", "disposition": "skipped"}],
    "phase_control_rejected": [
        {"operation": "delete", "phase_id": "build", "error_code": "active"}
    ],
    "turn_complete": [{"elapsed_s": 53.0}],
    "activity_complete": [{"elapsed_s": 54.0}],
    "replay_separator": [{"edge": "start", "since": _T0, "events": 827}, {"edge": "end"}],
    "subagent_pool_started": [
        {"total": 2, "workers": [{"label": "Reviewer 1", "task": "Review PRDs"}]}
    ],
    "subagent_worker_done": [
        {
            "ok": True,
            "label": "Reviewer 1",
            "done": 1,
            "total": 2,
            "duration_ms": 12_400,
            "text": "Found 4 gaps",
        }
    ],
    "subagent_worker_failed": [
        {"ok": False, "label": "Reviewer 2", "done": 2, "total": 2, "error": "test failed"}
    ],
    "subagent_transcript_degraded": [{"transcript_write_failures": 2}],
    "subagent_pool_done": [{"succeeded": 1, "total": 2, "failed": 1}],
}


@pytest.fixture(autouse=True)
def _utc() -> Iterator[None]:
    previous = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    yield
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()
    set_session_tool_detail(None)


def _render(kind: str, level: str) -> str:
    console = Console(file=StringIO(), record=True, width=80, color_system=None)
    appender = ScrollBufferAppender(AppState.create(), console)
    set_session_tool_detail(level)
    for index, payload in enumerate(CASES[kind]):
        appender._render_one(ConversationEvent(f"{kind}-{index}", kind, dict(payload), _T0 + index))
    appender.flush()
    return "\n".join(row.rstrip() for row in console.export_text().splitlines())


def _snapshot(kind: str) -> str:
    # One final newline, as the repository's end-of-file hook keeps it.
    text = "\n".join(f"── {level} ──\n{_render(kind, level)}\n" for level in TOOL_DETAIL_LEVELS)
    return text.rstrip("\n") + "\n"


def test_every_registered_kind_has_a_case() -> None:
    assert set(CASES) == set(_RENDERERS)


@pytest.mark.parametrize("kind", sorted(CASES))
def test_every_kind_matches_its_snapshot_in_all_three_detail_levels(kind: str) -> None:
    path = _SNAPSHOTS / f"{kind}.txt"
    rendered = _snapshot(kind)
    if os.environ.get("AGENTHICC_UPDATE_SNAPSHOTS"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
    assert path.is_file(), f"missing snapshot {path.name}; set AGENTHICC_UPDATE_SNAPSHOTS=1"
    assert rendered == path.read_text(encoding="utf-8")
    for level in TOOL_DETAIL_LEVELS:
        assert _render(kind, level).strip(), f"{kind} renders nothing at {level}"


def test_every_snapshot_belongs_to_a_registered_kind() -> None:
    assert {path.stem for path in _SNAPSHOTS.glob("*.txt")} <= set(_RENDERERS)
