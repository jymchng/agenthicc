"""The subagent panel shows a pool's and a worker's token and cost total (SUBAGENT-26)."""

from __future__ import annotations

from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._transport import Completion, TokenUsage
from rich.text import Text

from agenthicc.runners.usage_ledger import UsageLedger
from agenthicc.subagents.pool import SubagentPool, SubagentPoolState, SubagentTask, WorkerState
from agenthicc.subagents.transcripts import PoolRecord, WorkerRecord
from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.subagents.usage import (
    PoolUsage,
    pool_usage,
    pool_usage_breakdown,
    worker_run_id,
    worker_usage,
)
from agenthicc.tools.surface import ToolSurface
from agenthicc.tui.conversation_store import AppState, ConversationStore
from agenthicc.tui.rendering import visible_len
from agenthicc.tui.workspace.overlays.subagents import (
    EarlierPool,
    SubagentsOverlay,
    TranscriptTarget,
)
from agenthicc.tui.workspace.subagent_panel import cost, panel_lines, summary_line, worker_line

pytestmark = pytest.mark.unit

NOW = 1_800_000_000.0


def _plain(markup: str) -> str:
    return Text.from_markup(markup, emoji=False).plain


def _usage(
    tokens: int = 3_100, *, cost_usd: float = 0.042, status: str = "authoritative"
) -> PoolUsage:
    known = status != "unavailable"
    return PoolUsage(
        input_tokens=tokens - 100,
        output_tokens=100,
        calls=2,
        cost_usd=cost_usd if known else 0.0,
        cost_status=status,  # type: ignore[arg-type]
    )


def _worker(worker_id: str, status: str = "running", usage: PoolUsage | None = None) -> WorkerState:
    return WorkerState(
        f"explorer #{worker_id[-1]}",
        "explorer",
        status,
        worker_id=worker_id,
        started_at=NOW - 42,
        usage=usage if usage is not None else PoolUsage(),
    )


def _state(usage: PoolUsage, *workers: WorkerState) -> SubagentPoolState:
    return SubagentPoolState("pool", len(workers), workers, usage=usage)


# ── what the summary says ────────────────────────────────────────────────────


def test_the_summary_shows_the_pool_total_tokens_and_cost() -> None:
    state = _state(_usage(), _worker("task-1"))

    assert _plain(summary_line(state, 120)) == "  Subagents · 1 running · 3.1k tok · $0.042"


def test_an_estimated_cost_is_marked_as_an_estimate() -> None:
    state = _state(_usage(status="estimated"), _worker("task-1"))

    assert "· ~$0.042" in _plain(summary_line(state, 120))


def test_an_unknown_cost_is_said_to_be_unknown_never_zero() -> None:
    state = _state(_usage(status="unavailable"), _worker("task-1"))

    summary = _plain(summary_line(state, 120))

    assert summary.endswith("3.1k tok · cost unknown")
    assert "$0" not in summary and "$" not in summary


def test_a_pool_without_a_completed_call_shows_neither_tokens_nor_cost() -> None:
    summary = _plain(summary_line(_state(PoolUsage(), _worker("task-1")), 120))

    assert summary == "  Subagents · 1 running"


def test_a_screen_reader_summary_spells_the_spend_out() -> None:
    plain = summary_line(_state(_usage(), _worker("task-1")), 120, plain=True)
    unknown = summary_line(_state(_usage(status="unavailable"), _worker("task-1")), 120, plain=True)

    assert plain == "Subagents, 1 running, 3.1k tokens, cost $0.042"
    assert unknown == "Subagents, 1 running, 3.1k tokens, cost unknown"


def test_a_narrow_summary_drops_the_spend_before_a_failure() -> None:
    state = _state(
        _usage(),
        _worker("task-1", "failed"),
        _worker("task-2", "running"),
    )

    wide = _plain(summary_line(state, 120))
    narrow = _plain(summary_line(state, 36))

    assert "3.1k tok" in wide and "$0.042" in wide
    assert narrow.startswith("  Subagents · 1 fail")
    assert "$" not in narrow and visible_len(narrow) <= 36


def test_the_spend_never_overflows_any_width() -> None:
    state = _state(_usage(), _worker("task-1", "failed"), _worker("task-2"))

    for cols in (20, 30, 40, 50, 64, 80, 120, 200):
        assert visible_len(summary_line(state, cols)) <= cols


# ── what a worker row says ───────────────────────────────────────────────────


def test_a_wide_worker_row_shows_its_tokens_and_cost() -> None:
    worker = _worker("task-1", usage=_usage(1_200, cost_usd=0.009))

    row = _plain(worker_line(worker, 140, now=NOW))

    assert "0:42" in row and "1.2k" in row and "$0.009" in row


def test_a_worker_row_with_an_unknown_cost_says_unknown() -> None:
    worker = _worker("task-1", usage=_usage(1_200, status="unavailable"))

    row = _plain(worker_line(worker, 140, now=NOW))

    assert "1.2k" in row and "cost unknown" in row and "$" not in row


def test_a_worker_without_a_completed_call_shows_no_spend() -> None:
    row = _plain(worker_line(_worker("task-1"), 140, now=NOW))

    assert "0:42" in row and "tok" not in row and "$" not in row and "unknown" not in row


def test_a_screen_reader_row_speaks_tokens_and_cost() -> None:
    worker = _worker("task-1", usage=_usage(1_200, cost_usd=0.009))

    row = worker_line(worker, 140, now=NOW, plain=True)

    assert row.endswith("elapsed 0:42, 1.2k tokens, cost $0.009")


def test_the_panel_rows_fit_with_the_spend() -> None:
    state = _state(
        _usage(),
        _worker("task-1", usage=_usage(1_200)),
        _worker("task-2", "done", usage=_usage(1_900, status="unavailable")),
    )

    for cols in (40, 64, 80, 119, 120, 160):
        for row in panel_lines(state, cols, now=NOW, terminal_rows=40):
            assert visible_len(row) <= cols


def test_cost_formats_each_provenance() -> None:
    assert cost(PoolUsage()) == ""
    assert cost(_usage(cost_usd=0.5)) == "$0.500"
    assert cost(_usage(cost_usd=0.5, status="estimated")) == "~$0.500"
    assert cost(_usage(status="unavailable")) == "cost unknown"
    assert cost(_usage(cost_usd=0.5), plain=True) == "cost $0.500"


# ── the ledger aggregation behind it ─────────────────────────────────────────


def _record(
    ledger: UsageLedger, pool_id: str, task_id: str, tokens: int, *, cost_usd: float | None
) -> None:
    call = ledger.begin_call(
        run_id=worker_run_id("turn-1", pool_id, task_id),
        model="claude-sonnet-4-5",
        category="subagent",
    )
    ledger.complete(call, TokenUsage(input_tokens=tokens, output_tokens=1), cost_usd=cost_usd)


def test_the_breakdown_equals_the_per_pool_and_per_worker_totals() -> None:
    ledger = UsageLedger("session")
    _record(ledger, "pool-a", "task-0", 100, cost_usd=0.01)
    _record(ledger, "pool-a", "task-1", 300, cost_usd=0.03)
    _record(ledger, "pool-a", "task-1", 50, cost_usd=None)
    _record(ledger, "pool-b", "task-0", 7, cost_usd=0.5)

    breakdown = pool_usage_breakdown(ledger, "pool-a", ["task-0", "task-1", "task-2"])

    assert breakdown.pool == pool_usage(ledger, "pool-a")
    assert breakdown.worker("task-0") == worker_usage(ledger, "pool-a", "task-0")
    assert breakdown.worker("task-1") == worker_usage(ledger, "pool-a", "task-1")
    # A worker with no completed call is empty, not a zero spend.
    assert breakdown.worker("task-2") == PoolUsage() and not breakdown.worker("task-2").reported
    # One worker has a call of unknown cost, so it and the pool say so.
    assert breakdown.worker("task-0").cost_status != "unavailable"
    assert breakdown.worker("task-1").cost_status == "unavailable"
    assert breakdown.pool.cost_status == "unavailable"
    assert breakdown.pool.total_tokens == 100 + 1 + 300 + 1 + 50 + 1


def test_the_breakdown_without_a_ledger_is_empty() -> None:
    breakdown = pool_usage_breakdown(None, "pool-a", ["task-0"])

    assert breakdown.pool == PoolUsage() and breakdown.worker("task-0") == PoolUsage()
    assert not breakdown.pool.reported


# ── earlier pools ────────────────────────────────────────────────────────────


def _earlier(pool_id: str = "pool-old") -> EarlierPool:
    record = PoolRecord(
        pool_id=pool_id,
        created_at=NOW - 3_600,
        finished_at=NOW - 3_500,
        workers=(WorkerRecord("task-0", "explorer #1", "explorer"),),
        directory=Path("/nonexistent") / pool_id,
    )
    return EarlierPool(record, (_worker("task-0", "done"),), "completed")


def test_an_earlier_pool_reads_its_spend_from_the_ledger() -> None:
    ledger = UsageLedger("session")
    _record(ledger, "pool-old", "task-0", 2_000, cost_usd=0.02)

    pool = _earlier().with_usage(ledger)

    assert pool.usage.total_tokens == 2_001 and pool.usage.cost_usd == pytest.approx(0.02)
    assert pool.workers[0].usage.total_tokens == 2_001
    assert _earlier().with_usage(None).usage == PoolUsage()


def _overlay(earlier: tuple[EarlierPool, ...]) -> SubagentsOverlay:
    def _open(target: TranscriptTarget) -> None:
        raise AssertionError("not used")

    overlay = SubagentsOverlay(
        AppState.create(),
        earlier=earlier,
        open_transcript=_open,
        stop=lambda pool_id, worker_id: False,
        dismiss=lambda pool_id, worker_id: False,
        close=lambda: None,
        clock=lambda: NOW,
    )
    overlay.set_viewport(120, 12)
    return overlay


def _rendered(overlay: SubagentsOverlay) -> str:
    from rich.console import Console

    console = Console(width=120, record=True, force_terminal=False, color_system=None)
    console.print(overlay.render())
    return console.export_text()


def test_the_focused_panel_shows_an_earlier_pools_spend() -> None:
    ledger = UsageLedger("session")
    _record(ledger, "pool-old", "task-0", 2_000, cost_usd=0.02)

    text = _rendered(_overlay((_earlier().with_usage(ledger),)))

    assert "1 workers · completed · 2.0k tok · ~$0.020" in text


def test_the_focused_panel_says_an_earlier_pools_cost_is_unknown() -> None:
    ledger = UsageLedger("session")
    _record(ledger, "pool-old", "task-0", 2_000, cost_usd=None)

    text = _rendered(_overlay((_earlier().with_usage(ledger),)))

    assert "2.0k tok · cost unknown" in text and "$" not in text


def test_an_earlier_pool_without_ledger_records_shows_no_spend() -> None:
    text = _rendered(_overlay((_earlier().with_usage(UsageLedger("session")),)))

    assert "tok" not in text and "$" not in text and "unknown" not in text


# ── the live pool publishes its spend as calls complete ──────────────────────


class _Transport:
    """Answers every call with 1,000 input and 200 output tokens."""

    async def complete(self, messages: list[object], **kwargs: object) -> Completion:
        return Completion(
            id="final",
            model=str(kwargs.get("model", "")),
            content="done",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=1_000, output_tokens=200),
        )


class _FailOnce(_Transport):
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages: list[object], **kwargs: object) -> Completion:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("transient provider failure")
        return await super().complete(messages, **kwargs)


def _pool(
    transport: _Transport, ledger: UsageLedger | None, store: ConversationStore, workers: int = 2
) -> SubagentPool:
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(name="researcher", allowed_tools=frozenset(), system_prompt="Research.")
    )
    return SubagentPool(
        [SubagentTask(f"task-{i}", "researcher", f"research {i}") for i in range(workers)],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="claude-sonnet-4-5",
        tool_surface=ToolSurface(0, tuple([])),
        app_state=AppState.create(),
        registry=registry,
        usage_ledger=ledger,
        parent_run_id="turn-1",
        conv_store=store,
        retry_config=None,
    )


async def test_the_published_snapshot_carries_the_pool_and_worker_spend() -> None:
    store = ConversationStore()
    ledger = UsageLedger("session")
    pool = _pool(_Transport(), ledger, store)
    seen: list[int] = []

    def _watch() -> None:
        state = store.subagent_pool_state()
        if state is not None:
            seen.append(state.usage.total_tokens)

    store.subagent_pool_state.subscribe(_watch)

    result = await pool.run()

    state = store.subagent_pool_state()
    assert state is not None
    # The panel total is the report's total: one source, the ledger.
    assert state.usage == result.usage == pool_usage(ledger, pool.pool_id)
    assert state.usage.total_tokens == 2 * 1_200
    assert [worker.usage for worker in state.workers] == [
        worker_usage(ledger, pool.pool_id, f"task-{i}") for i in range(2)
    ]
    assert all(worker.usage.total_tokens == 1_200 for worker in state.workers)
    assert state.usage.cost_status == "estimated" and state.usage.cost_usd > 0
    # The total only ever grows, and was published as each call completed.
    assert seen == sorted(seen) and 1_200 in seen and seen[-1] == 2_400
    assert _plain(summary_line(state, 120)).endswith("2.4k tok · ~$0.012")


async def test_an_unknown_cost_reaches_the_panel_as_unknown() -> None:
    store = ConversationStore()
    ledger = UsageLedger("session")
    pool = _pool(_Transport(), ledger, store)
    # task-1 made a call whose usage the provider never reported.
    call = ledger.begin_call(
        run_id=worker_run_id("turn-1", pool.pool_id, "task-1"),
        model="unknown",
        category="subagent",
    )
    ledger.complete(call, None)

    await pool.run()

    state = store.subagent_pool_state()
    assert state is not None
    first, second = state.workers
    assert first.usage.cost_status == "estimated"
    assert second.usage.cost_status == "unavailable"
    assert state.usage.cost_status == "unavailable"
    assert _plain(summary_line(state, 120)).endswith("cost unknown")
    assert "cost unknown" in _plain(worker_line(second, 140, now=NOW))
    assert "cost unknown" not in _plain(worker_line(first, 140, now=NOW))


async def test_a_pool_without_a_ledger_shows_no_spend() -> None:
    store = ConversationStore()
    pool = _pool(_Transport(), None, store)

    await pool.run()

    state = store.subagent_pool_state()
    assert state is not None
    assert state.usage == PoolUsage() and all(w.usage == PoolUsage() for w in state.workers)
    summary = _plain(summary_line(state, 120))
    assert "tok" not in summary and "$" not in summary and "unknown" not in summary


async def test_a_retried_worker_adds_its_second_attempt_and_the_ledger_is_released() -> None:
    store = ConversationStore()
    ledger = UsageLedger("session")
    pool = _pool(_FailOnce(), ledger, store, workers=1)

    first = await pool.run()
    assert first.failed == 1
    before = store.subagent_pool_state()
    assert before is not None and before.usage.total_tokens == 0
    retried = await pool.retry_worker("task-0")

    assert retried is not None and retried.ok
    state = store.subagent_pool_state()
    assert state is not None
    assert state.usage.total_tokens == 1_200 == state.workers[0].usage.total_tokens
    assert state.usage == pool_usage(ledger, pool.pool_id)
    # Neither the run nor the retry leaves the pool subscribed to the ledger.
    assert not ledger._completed_subscribers
