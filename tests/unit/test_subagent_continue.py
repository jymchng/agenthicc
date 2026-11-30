"""SUBAGENT-27: a finished worker is continued on its own conversation."""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._transport import Completion, TokenUsage, ToolCall
from lauren_ai._transport._mock import MockTransport

import agenthicc.subagents.pool as pool_module
from agenthicc.agent_tools import AGENT_TOOLS
from agenthicc.config import SubagentSettings
from agenthicc.memory.journal import ConversationJournal
from agenthicc.subagents.communication import MAX_FINISHED_POOL_HANDLES, CommunicationError
from agenthicc.subagents.policy import SubagentExecutionPolicy
from agenthicc.subagents.pool import (
    SubagentPool,
    SubagentResult,
    SubagentTask,
    WorkerHistory,
)
from agenthicc.subagents.tool import SubagentToolSelection, make_spawn_subagents_tool
from agenthicc.subagents.transcripts import read_transcript
from agenthicc.subagents.types import (
    DEFAULT_REGISTRY,
    SubagentTypeRegistry,
    SubagentTypeSpec,
)
from agenthicc.tools.surface import ToolSurface
from agenthicc.tools.workspace_access import (
    WorkspaceAccessPolicy,
    WorkspaceScope,
    reset_current_workspace_access,
    set_current_workspace_access,
)
from agenthicc.tui.conversation_store import AppState, ConversationStore
from agenthicc.tui.runtime.mode_manager import build_default_registry

pytestmark = pytest.mark.unit


def _final(text: str, identifier: str = "final") -> Completion:
    return Completion(
        id=identifier,
        model="mock-model",
        content=text,
        tool_calls=[],
        stop_reason="end_turn",
        usage=TokenUsage(input_tokens=3, output_tokens=5),
    )


def _plain(message: object) -> str:
    """One provider message as ``role: text``, whatever its content shape."""
    if not isinstance(message, dict):
        return str(message)
    content = message.get("content")
    if isinstance(content, list):
        content = " ".join(
            str(block.get("text") or block.get("content") or block.get("name") or "")
            for block in content
            if isinstance(block, dict)
        )
    return f"{message.get('role')}: {content}"


class _Recorder(MockTransport):
    """A mock transport that keeps what each request carried, not a live list."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[list[str]] = []

    async def complete(self, messages: list[object], **kwargs: object) -> object:  # type: ignore[override]
        self.requests.append([_plain(message) for message in messages])
        return await super().complete(messages, **kwargs)  # type: ignore[arg-type]


def _researcher() -> SubagentTypeRegistry:
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(name="researcher", allowed_tools=frozenset(), system_prompt="Research.")
    )
    return registry


def _controls(spawn: object) -> dict[str, object]:
    tools = spawn.__agenthicc_subagent_communication_tools__  # type: ignore[attr-defined]
    return {getattr(item, "__name__", ""): item for item in tools}


def _policy(blocked: frozenset[str]) -> SubagentExecutionPolicy:
    return SubagentExecutionPolicy(
        mode_name="Plan",
        badge="",
        color="",
        description="",
        system_prompt_suffix="",
        blocked_capabilities=blocked,
        approval_required=frozenset(),
        visible_tool_names=frozenset(),
    )


def _pool(
    transport: MockTransport,
    *,
    transcript_root: Path | None = None,
    policy: SubagentExecutionPolicy | None = None,
    registry: SubagentTypeRegistry | None = None,
) -> SubagentPool:
    return SubagentPool(
        [SubagentTask("task-0", "researcher", "find the answer")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple([])),
        app_state=AppState.create(),
        registry=registry or _researcher(),
        transcript_root=transcript_root,
        conv_store=ConversationStore(),
        policy=policy,
        retry_config=None,
    )


# ── the conversation carries over ────────────────────────────────────────────


async def test_a_continued_worker_resumes_its_own_conversation() -> None:
    transport = _Recorder()
    for index, text in enumerate(("the answer is 42", "because 6 times 7", "and 7 times 6")):
        transport.queue_response(_final(text, f"r{index}"))
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple([]))),
        registry=_researcher(),
        conversation_id="conv",
        parent_run_id="turn-1",
        conv_store=ConversationStore(),
    )
    tools = _controls(spawn)
    first = await spawn(tasks=[{"type": "researcher", "task": "find the answer"}], timeout_s=30)  # type: ignore[operator]
    assert first["ok"] is True

    second = await tools["continue_subagent"](first["pool_id"], "task-0", "why is it 42?")  # type: ignore[operator]
    third = await tools["continue_subagent"](first["pool_id"], "task-0", "and the other way?")  # type: ignore[operator]

    assert second["ok"] is True and second["attempt"] == 2 and second["continued"] is True
    assert second["results"] == "because 6 times 7"
    assert third["attempt"] == 3 and third["results"] == "and 7 times 6"
    # The follow-up request carried the task, the worker's own answer and the
    # follow-up, in that order: the worker did not start over.
    assert transport.requests[1] == [
        "user: find the answer",
        "assistant: the answer is 42",
        "user: why is it 42?",
    ]
    assert transport.requests[2][-1] == "user: and the other way?"
    assert "assistant: because 6 times 7" in transport.requests[2]
    # A later collect shows the continued result, not the first run's.
    collected = await tools["collect_subagent_results"](first["pool_id"])  # type: ignore[operator]
    assert "and 7 times 6" in str(collected["results"])
    assert "the answer is 42" not in str(collected["results"])


async def test_a_continuation_is_a_counted_visible_attempt(tmp_path: Path) -> None:
    transport = _Recorder()
    transport.queue_response(_final("first answer", "a"))
    transport.queue_response(_final("second answer", "b"))
    pool = _pool(transport, transcript_root=tmp_path)
    await pool.run()
    first_turns = pool._results["task-0"].turns

    result = await pool.continue_worker("task-0", "go on")

    assert result is not None and result.ok and result.text == "second answer"
    lifecycle = pool.lifecycle("task-0")
    assert lifecycle is not None
    assert lifecycle.attempt == 2 and lifecycle.continued is True
    assert [item.text for item in lifecycle.previous_attempts] == ["first answer"]
    # Turns add up across the worker's whole life, so a limit sees all of them.
    assert result.turns == first_turns + 1
    events = read_transcript(tmp_path / pool.pool_id / "task-0.jsonl")
    started = [event for event in events if event.kind == "attempt_started" and event.attempt == 2]
    assert started and "continues its conversation" in started[0].text
    assert any(e.kind == "prompt" and e.attempt == 2 and e.text == "go on" for e in events)
    assert any(e.kind == "finished" and e.attempt == 2 and e.ok for e in events)
    assert pool.aggregate is not None and "second answer" in pool.aggregate.text
    store = pool._conv_store
    assert store is not None
    done = [
        event.payload
        for event in store._events_by_id.values()
        if event.kind == "subagent_worker_done"
    ]
    assert [(item["attempt"], item.get("continued", False)) for item in done] == [
        (1, False),
        (2, True),
    ]


async def test_a_retry_after_a_continuation_starts_from_the_task_again() -> None:
    class _Down(MockTransport):
        """Answers the first request, fails the second, then answers again."""

        asked = 0

        async def complete(self, messages: list[object], **kwargs: object) -> object:  # type: ignore[override]
            type(self).asked += 1
            if type(self).asked == 2:
                raise RuntimeError("provider failure")
            return await super().complete(messages, **kwargs)  # type: ignore[arg-type]

    transport = _Down()
    transport.queue_response(_final("first", "a"))
    transport.queue_response(_final("retried", "c"))
    pool = _pool(transport)
    await pool.run()
    assert await pool.continue_worker("task-0", "follow up") is not None  # fails: provider down
    assert pool.lifecycle("task-0").phase == "failed"  # type: ignore[union-attr]

    retried = await pool.retry_worker("task-0")

    assert retried is not None and retried.ok
    lifecycle = pool.lifecycle("task-0")
    assert lifecycle is not None and lifecycle.attempt == 3 and lifecycle.continued is False


async def test_a_stopped_worker_history_is_healed_before_it_is_resumed() -> None:
    memory = ShortTermMemory(max_tokens=4_000)
    memory.add_user("do it")
    memory.add_assistant(
        Completion(
            id="c1",
            model="m",
            content="",
            stop_reason="tool_use",
            usage=TokenUsage(input_tokens=1, output_tokens=1),
            tool_calls=[ToolCall(tool_use_id="t1", name="read_file", input={"path": "a"})],
        )
    )
    history = WorkerHistory.capture(memory, 4_000, turns=1)

    fresh = ShortTermMemory(max_tokens=4_000)
    history.restore_into(fresh)

    assert fresh.validate_tool_history().ok
    assert len(history.messages) == 2  # what was kept is untouched; the copy is healed


# ── policy only narrows ──────────────────────────────────────────────────────


async def test_a_continued_worker_runs_under_the_pool_policy_narrowed_by_the_parents() -> None:
    transport = _Recorder()
    for index in range(4):
        transport.queue_response(_final(f"reply {index}", f"r{index}"))
    pool = _pool(transport, policy=_policy(frozenset({"write"})))
    await pool.run()

    await pool.continue_worker("task-0", "again")
    unchanged = pool._workers["task-0"]._policy
    await pool.continue_worker("task-0", "again", policy=_policy(frozenset({"execute"})))
    narrowed = pool._workers["task-0"]._policy
    await pool.continue_worker("task-0", "again", policy=_policy(frozenset()))
    not_widened = pool._workers["task-0"]._policy

    assert unchanged is not None and unchanged.blocked_capabilities == {"write"}
    assert narrowed is not None and narrowed.blocked_capabilities == {"write", "execute"}
    # A parent that has since gained capabilities does not widen its worker.
    assert not_widened is not None and not_widened.blocked_capabilities == {"write"}


async def test_a_worker_continued_after_the_parent_lost_write_cannot_write(tmp_path: Path) -> None:
    state = AppState.create()
    registry = build_default_registry()
    state.active_mode.set(registry.get("Yolo"))
    access = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path), mode_provider=state.active_mode)
    transport = _Recorder()
    transport.queue_tool_use(
        "write_file", {"path": "out.txt", "content": "hello"}, tool_use_id="w1"
    )
    transport.queue_response(_final("wrote it", "after-write"))
    transport.queue_tool_use(
        "write_file", {"path": "out.txt", "content": "second"}, tool_use_id="w2"
    )
    transport.queue_response(_final("tried again", "after-second"))
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple(list(AGENT_TOOLS)))),
        app_state=state,
        workspace_access=access,
        conversation_id="conv",
        parent_run_id="turn-1",
        conv_store=ConversationStore(),
    )
    tools = _controls(spawn)
    token = set_current_workspace_access(access)
    try:
        first = await spawn(tasks=[{"type": "implementer", "task": "write out.txt"}], timeout_s=30)  # type: ignore[operator]
        assert first["ok"] is True and (tmp_path / "out.txt").read_text() == "hello"

        state.active_mode.set(registry.get("Plan"))
        second = await tools["continue_subagent"](first["pool_id"], "task-0", "rewrite it")  # type: ignore[operator]
    finally:
        reset_current_workspace_access(token)

    assert second["ok"] is False
    assert (tmp_path / "out.txt").read_text() == "hello"


# ── evidence is per attempt ──────────────────────────────────────────────────


async def test_a_mutating_role_that_only_talks_when_continued_fails_with_a_named_reason(
    tmp_path: Path,
) -> None:
    state = AppState.create()
    state.active_mode.set(build_default_registry().get("Yolo"))
    access = WorkspaceAccessPolicy(WorkspaceScope.create(tmp_path), mode_provider=state.active_mode)
    transport = _Recorder()
    transport.queue_tool_use(
        "write_file", {"path": "out.txt", "content": "hello"}, tool_use_id="w1"
    )
    transport.queue_response(_final("wrote it", "after-write"))
    transport.queue_response(_final("Fixed everything, trust me.", "claim"))
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple(list(AGENT_TOOLS)))),
        app_state=state,
        workspace_access=access,
        conversation_id="conv",
        parent_run_id="turn-1",
        conv_store=ConversationStore(),
    )
    token = set_current_workspace_access(access)
    try:
        first = await spawn(tasks=[{"type": "implementer", "task": "write out.txt"}], timeout_s=30)  # type: ignore[operator]
        second = await _controls(spawn)["continue_subagent"](  # type: ignore[operator]
            first["pool_id"], "task-0", "fix the three problems"
        )
    finally:
        reset_current_workspace_access(token)

    assert first["ok"] is True
    assert second["ok"] is False and second["stop_reason"] == "missing_mutation"
    assert len(transport.calls) == 3  # no hidden extra turn


# ── refusals name their reason ───────────────────────────────────────────────


async def test_refusals_carry_a_stable_code_and_change_nothing() -> None:
    transport = _Recorder()
    transport.queue_response(_final("done", "a"))
    pool = _pool(transport)
    unknown_before = pool.continue_refusal("task-0")
    await pool.run()

    assert unknown_before is not None and unknown_before.code in {"unknown_worker"}
    refusal = pool.continue_refusal("nope")
    assert refusal is not None and refusal.code == "unknown_worker"
    assert await pool.continue_worker("nope", "x") is None
    other = SimpleNamespace(_max_active_pools=1)
    pool_module._ACTIVE_POOLS["other"] = other  # type: ignore[assignment]
    try:
        limited = pool.continue_refusal("task-0")
        assert await pool.continue_worker("task-0", "x") is None
    finally:
        pool_module._ACTIVE_POOLS.pop("other", None)
    assert limited is not None and limited.code == "active_pool_limit"
    lifecycle = pool.lifecycle("task-0")
    assert lifecycle is not None and lifecycle.attempt == 1 and lifecycle.continued is False
    assert pool.continue_refusal("task-0") is None


async def test_a_worker_that_never_ran_has_no_conversation_to_continue() -> None:
    # An implementer with no tools cannot run: it fails before its conversation exists.
    pool = SubagentPool(
        [SubagentTask("task-0", "implementer", "write it")],
        parent_runner=AgentRunnerBase(transport=_Recorder()),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple([])),
        app_state=AppState.create(),
        registry=DEFAULT_REGISTRY,
        retry_config=None,
    )
    result = await pool.run()
    assert result.failed == 1

    refusal = pool.continue_refusal("task-0")

    assert refusal is not None and refusal.code == "no_history"
    assert await pool.continue_worker("task-0", "again") is None


async def test_a_running_pool_cannot_be_continued(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Slow:
        started: ClassVar[asyncio.Event]
        release: ClassVar[asyncio.Event]

        def __init__(self, task: SubagentTask, spec: object, index: int, **kwargs: object) -> None:
            self._task = task
            self.label = f"{task.agent_type} #{index}"

        async def _undelivered_message_count(self) -> int:
            return 0

        async def run(self) -> SubagentResult:
            self.started.set()
            await self.release.wait()
            return SubagentResult(self._task.task_id, self._task.agent_type, self.label, True, "ok")

    _Slow.started, _Slow.release = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(pool_module, "SubagentWorker", _Slow)
    pool = _pool(_Recorder())
    run = asyncio.create_task(pool.run())
    await asyncio.wait_for(_Slow.started.wait(), timeout=1)

    refusal = pool.continue_refusal("task-0")
    assert refusal is not None and refusal.code == "pool_running"
    assert await pool.continue_worker("task-0", "x") is None

    _Slow.release.set()
    await run


async def test_a_pool_no_longer_held_says_how_long_a_worker_stays_continuable(
    tmp_path: Path,
) -> None:
    journal = ConversationJournal(tmp_path / "journal.jsonl")
    transport = _Recorder()
    total = MAX_FINISHED_POOL_HANDLES + 2
    for index in range(total):
        transport.queue_response(_final(f"done {index}", f"r{index}"))
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple([]))),
        registry=_researcher(),
        conversation_id="conv",
        parent_run_id="turn-1",
        conversation_journal=journal,
        conv_store=ConversationStore(),
    )
    tools = _controls(spawn)
    try:
        pool_ids = [
            (await spawn(tasks=[{"type": "researcher", "task": f"t{i}"}], timeout_s=30))["pool_id"]  # type: ignore[operator]
            for i in range(total)
        ]

        dropped = await tools["continue_subagent"](pool_ids[0], "task-0", "more")  # type: ignore[operator]
        with pytest.raises(CommunicationError, match="unknown subagent pool"):
            await tools["continue_subagent"]("no-such-pool", "task-0", "more")  # type: ignore[operator]
        with pytest.raises(CommunicationError, match="non-empty"):
            await tools["continue_subagent"](pool_ids[-1], "task-0", "  ")  # type: ignore[operator]
    finally:
        journal.close()

    assert dropped["ok"] is False and dropped["error_code"] == "pool_not_held"
    assert str(MAX_FINISHED_POOL_HANDLES) in str(dropped["error"])
    assert "restart" in str(dropped["error"])


# ── isolation follows the pool's rule ────────────────────────────────────────


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True, timeout=30
    )
    return done.stdout.strip()


async def test_a_continued_file_changing_worker_gets_a_worktree_and_applies_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "notes.md").write_text("notes\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")

    state = AppState.create()
    state.active_mode.set(build_default_registry().get("Yolo"))
    access = WorkspaceAccessPolicy(WorkspaceScope.create(repo), mode_provider=state.active_mode)
    transport = _Recorder()
    for name in ("one.txt", "two.txt"):
        transport.queue_tool_use(
            "write_file", {"path": name, "content": name}, tool_use_id=f"w-{name}"
        )
        transport.queue_response(_final(f"wrote {name}", f"done-{name}"))
    spawn = make_spawn_subagents_tool(
        AgentRunnerBase(transport=transport),
        "mock-model",
        SubagentToolSelection(ToolSurface(0, tuple(list(AGENT_TOOLS)))),
        app_state=state,
        workspace_access=access,
        subagent_settings=SubagentSettings(isolation="worktree"),
        conversation_id="conv",
        parent_run_id="turn-1",
        conv_store=ConversationStore(),
    )
    token = set_current_workspace_access(access)
    try:
        first = await spawn(tasks=[{"type": "implementer", "task": "write one.txt"}], timeout_s=60)  # type: ignore[operator]
        second = await _controls(spawn)["continue_subagent"](  # type: ignore[operator]
            first["pool_id"], "task-0", "now write two.txt"
        )
    finally:
        reset_current_workspace_access(token)

    assert first["ok"] is True and second["ok"] is True, second
    assert (repo / "one.txt").read_text() == "one.txt"
    assert (repo / "two.txt").read_text() == "two.txt"
    assert "applied to your workspace" in str(second["evidence"])
    worktrees = [
        line
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if "worktree" in line
    ]
    assert len(worktrees) == 1  # the continuation's worktree is gone once applied
