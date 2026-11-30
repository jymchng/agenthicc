"""What a resumed session is told about a subagent pool a restart interrupted (PRD-279, G4).

A real journal is written, closed as a dying process leaves it, and reopened.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from lauren_ai._tools._hooks import BeforeToolHookDecision

from agenthicc.memory.journal import ConversationJournal
from agenthicc.memory.journaled import JournaledShortTermMemory
from agenthicc.subagents.communication import (
    PoolContinuationRegistry,
    make_parent_communication_tools,
)
from agenthicc.subagents.delivery import (
    JournalNoticeSource,
    deliver_notices,
    interrupted_pool_notice,
)
from agenthicc.subagents.phase import PhaseOwner, PhasePoolGate, PhasePools

pytestmark = pytest.mark.unit

OWNER = PhaseOwner("session", "run", "frame", "generate", "invocation")
TASKS = [
    {"task_id": "task-0", "agent_type": "explorer"},
    {"task_id": "task-1", "agent_type": "tester"},
    {"task_id": "task-2", "agent_type": "tester"},
]


def _result(journal: ConversationJournal, task: int, *, ok: bool, text: str) -> None:
    agent_type = str(TASKS[task]["agent_type"])
    journal.subagent_worker_result(
        pool_id="pool-1",
        fingerprint="fp",
        task_id=f"task-{task}",
        agent_type=agent_type,
        label=f"{agent_type} #{1 if task < 2 else 2}",
        ok=ok,
        text=text,
        error="" if ok else "assertion failed",
        duration_ms=1.0,
        tool_calls=[],
        changed_paths=[],
        status="completed" if ok else "failed",
    )


def _crashed_journal(path: Path, *, owner: PhaseOwner | None = None) -> ConversationJournal:
    """A background pool of three: one worker finished, one failed, one was still running."""
    journal = ConversationJournal(path)
    if owner is None:
        journal.subagent_pool_started(
            pool_id="pool-1", fingerprint="fp", parent_run_id="turn-1", tasks=TASKS
        )
    else:
        journal.subagent_pool_started(
            pool_id="pool-1",
            fingerprint="fp",
            parent_run_id="turn-1",
            tasks=TASKS,
            phase_owner=owner.record(),
        )
    journal.subagent_pool_backgrounded(
        pool_id="pool-1", tool_result={"status": "backgrounded", "pool_id": "pool-1"}
    )
    _result(journal, 0, ok=True, text="found the store")
    _result(journal, 1, ok=False, text="")
    journal.close()
    reopened = ConversationJournal(path)
    assert reopened.recover_interrupted_subagent_pools() == ["pool-1"]
    return reopened


def test_the_notice_names_what_finished_and_what_did_not() -> None:
    text = interrupted_pool_notice(
        "pool-1", ("explorer #1 (ok)", "tester #1 (failed)"), ("tester #2",)
    )

    assert text.startswith("Subagent pool pool-1 was interrupted when the session stopped.")
    assert "Finished before the stop: explorer #1 (ok), tester #1 (failed)." in text
    assert "Did not finish: tester #2." in text
    assert "Nothing was run again." in text
    assert 'collect_subagent_results(pool_id="pool-1")' in text
    assert "spawn_subagents only if it is still needed" in text
    assert "Did not finish: none." in interrupted_pool_notice("pool-1", ("explorer #1 (ok)",), ())
    many = tuple(f"worker #{index}" for index in range(30))
    crowded = interrupted_pool_notice("pool-1", (), many)
    assert "worker #23 and 6 more." in crowded and "worker #24" not in crowded


def test_an_interrupted_pool_is_announced_once_as_a_pool(tmp_path: Path) -> None:
    journal = _crashed_journal(tmp_path / "journal.jsonl")
    try:
        source = JournalNoticeSource(journal, PoolContinuationRegistry())

        (notice,) = source.claim()

        assert notice.message_id == "subagent-pool-interrupted:pool-1"
        assert notice.kind == "worker" and notice.pool_id == "pool-1"
        assert notice.summary == "Subagent pool interrupted — pool pool-1 · 2/3 finished"
        assert "Finished before the stop: explorer #1 (ok), tester #1 (failed)." in notice.text
        assert "Did not finish: tester #2." in notice.text
        # No worker's output is in the notice; it is read through the tool.
        assert "found the store" not in notice.text

        memory = JournaledShortTermMemory(journal)
        deliver_notices((notice,), memory, None)

        assert source.claim() == () and not source.has_pending()
        assert journal.delivered_subagent_worker_notifications() == {
            "subagent-worker:pool-1:task-0:1",
            "subagent-worker:pool-1:task-1:1",
            "subagent-worker:pool-1:task-2:1",
        }
        told = [m for m in memory._messages if "pool-1" in str(m.get("content", ""))]
        assert len(told) == 1
        # A second recovery pass finds nothing to mark and nothing to announce.
        assert journal.recover_interrupted_subagent_pools() == []
        assert source.claim() == ()
    finally:
        journal.close()


def test_a_notice_that_was_written_but_not_acknowledged_is_not_repeated(tmp_path: Path) -> None:
    journal = _crashed_journal(tmp_path / "journal.jsonl")
    try:
        source = JournalNoticeSource(journal, PoolContinuationRegistry())
        memory = JournaledShortTermMemory(journal)
        (notice,) = source.claim()
        # The process dies after the message is durable and before the acknowledgement.
        memory.add_user_once(notice.text, message_id=notice.message_id)

        (again,) = source.claim()
        deliver_notices((again,), memory, None)

        told = [m for m in memory._messages if "pool-1" in str(m.get("content", ""))]
        assert len(told) == 1
        assert source.claim() == ()
    finally:
        journal.close()


async def test_finished_results_stay_collectable_and_nothing_runs_again(tmp_path: Path) -> None:
    journal = _crashed_journal(tmp_path / "journal.jsonl")
    try:
        registry = PoolContinuationRegistry()
        tools = {
            getattr(tool, "__name__", ""): tool
            for tool in make_parent_communication_tools(registry, "session", journal)
        }
        collect = tools["collect_subagent_results"]

        collected = await collect("pool-1")  # type: ignore[operator]

        assert collected["status"] == "interrupted" and collected["ok"] is False
        assert (collected["total"], collected["succeeded"], collected["failed"]) == (3, 1, 2)
        assert "found the store" in collected["results"]
        assert "interrupted by process restart" in collected["results"]
        # Recovery, the notice and collection start no worker: the registry of
        # live pools is still empty and the journal holds no new pool.
        assert registry.handles() == ()
        assert [r["pool_id"] for r in journal.fold_subagent_pool_lifecycle()] == ["pool-1"]
        assert {r["status"] for r in journal.fold_subagent_pool_lifecycle()} == {"interrupted"}
    finally:
        journal.close()


async def test_a_phase_that_owned_the_pool_is_told_before_it_may_transition(
    tmp_path: Path,
) -> None:
    journal = _crashed_journal(tmp_path / "journal.jsonl", owner=OWNER)
    try:
        registry = PoolContinuationRegistry()
        # The notice is in the phase's scope, and in no other.
        assert JournalNoticeSource(journal, registry).claim() == ()
        (notice,) = JournalNoticeSource(journal, registry, OWNER).claim()
        assert notice.message_id == "subagent-pool-interrupted:pool-1"

        scope = PhasePools(OWNER, journal, frozenset({"mark_execute_complete"}), available=True)
        assert set(scope.outstanding()) == {"pool-1"}
        gate = PhasePoolGate(scope)
        ctx = SimpleNamespace(tool_name="mark_execute_complete", tool_use_id="early", tool_input={})

        decision = cast(
            "BeforeToolHookDecision",
            await gate.decide(ctx),  # type: ignore[arg-type]
        )

        assert decision._aborted is True
        payload = decision._abort_result
        assert payload["error_code"] == "subagents_pending"
        assert payload["interrupted_pools"] == ["pool-1"]
        assert "A restart interrupted pool-1" in payload["error"]
        assert "were not run again" in payload["error"]
    finally:
        journal.close()
