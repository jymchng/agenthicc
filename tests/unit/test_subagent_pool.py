"""Unit tests for PRD-124 — concurrent subagents: types, pool, aggregation, tool."""

from __future__ import annotations

import dataclasses

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from agenthicc.subagents.tool import SubagentToolSelection
from agenthicc.tools.surface import ToolSurface
from agenthicc.subagents.pool import (
    AggregatedResult,
    SubagentPool,
    SubagentResult,
    SubagentTask,
    _aggregate,
    _make_child_app_state,
    _make_child_workspace_access,
    _UnknownTypeWorker,
)
from agenthicc.subagents.tool import _find_cached_result, _tasks_fingerprint
from agenthicc.subagents.types import (
    DEFAULT_REGISTRY,
    SubagentTypeRegistry,
    SubagentTypeSpec,
    _build_default_registry,
)
from agenthicc.tools.fs.agent_tools import write_file
from agenthicc.tools.workspace_access import WorkspaceAccessPolicy, WorkspaceScope
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.runtime.mode_manager import build_default_registry

pytestmark = pytest.mark.unit


def test_subagent_policy_state_inherits_parent_mode_without_mutating_signal() -> None:
    parent = AppState.create()
    parent.active_mode.set(build_default_registry().get("Plan"))

    from agenthicc.subagents.policy import SubagentExecutionPolicy

    child = _make_child_app_state(SubagentExecutionPolicy.from_app_state(parent))

    assert child is not None
    assert child is not parent
    assert child.active_mode().name == "Plan"
    assert parent.active_mode().name == "Plan"


def test_headless_subagent_policy_state_remains_absent() -> None:
    assert _make_child_app_state(None) is None


@pytest.mark.asyncio
async def test_subagent_workspace_policy_inherits_safe_without_changing_parent(tmp_path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    scope = WorkspaceScope.create(workspace)

    parent = AppState.create()
    parent.active_mode.set(build_default_registry().get("Safe"))

    class DenyApproval:
        async def request_approval(self, _request: object) -> object:
            from agenthicc.tools.approval import ApprovalResponse

            return ApprovalResponse(allowed=False)

    parent_policy = WorkspaceAccessPolicy(
        scope,
        mode_provider=parent.active_mode,
        approval_service=DenyApproval(),  # type: ignore[arg-type]
    )
    from agenthicc.subagents.policy import SubagentExecutionPolicy

    child = _make_child_app_state(SubagentExecutionPolicy.from_app_state(parent))
    child_policy = _make_child_workspace_access(parent_policy, child, DenyApproval())

    assert child is not None
    assert child_policy is not None
    result = await child_policy.authorize_tool("write_file", {"path": str(outside / "created.txt")})

    assert result.allowed is False
    assert child_policy.mode_name == "Safe"
    assert parent_policy.mode_name == "Safe"


# ── SubagentTypeRegistry ──────────────────────────────────────────────────────


class TestSubagentTypeRegistry:
    def test_default_registry_has_nine_types(self) -> None:
        # Use a fresh registry to avoid pollution from plugin tests.
        fresh = _build_default_registry()
        assert len(fresh.names()) == 9

    def test_all_builtin_types_present(self) -> None:
        fresh = _build_default_registry()
        expected = {
            "explorer",
            "planner",
            "implementer",
            "executor",
            "tester",
            "reviewer",
            "documenter",
            "verifier",
            "researcher",
        }
        assert expected == set(fresh.names())

    def test_get_known_type_returns_spec(self) -> None:
        spec = DEFAULT_REGISTRY.get("explorer")
        assert spec is not None
        assert spec.name == "explorer"

    def test_get_unknown_type_returns_none(self) -> None:
        assert DEFAULT_REGISTRY.get("does_not_exist") is None

    def test_contains_operator(self) -> None:
        assert "explorer" in DEFAULT_REGISTRY
        assert "unknown" not in DEFAULT_REGISTRY

    def test_register_custom_type(self) -> None:
        reg = SubagentTypeRegistry()
        spec = SubagentTypeSpec(
            name="custom",
            allowed_tools=frozenset({"read_file"}),
            system_prompt="You are custom.",
        )
        reg.register(spec)
        assert "custom" in reg
        assert reg.get("custom") is spec

    def test_register_replaces_existing(self) -> None:
        reg = SubagentTypeRegistry()
        s1 = SubagentTypeSpec("x", frozenset(), "v1")
        s2 = SubagentTypeSpec("x", frozenset(), "v2")
        reg.register(s1)
        reg.register(s2)
        assert reg.get("x") is s2

    def test_names_returns_list(self) -> None:
        reg = SubagentTypeRegistry()
        reg.register(SubagentTypeSpec("a", frozenset(), ""))
        reg.register(SubagentTypeSpec("b", frozenset(), ""))
        assert set(reg.names()) == {"a", "b"}


# ── SubagentTypeSpec ──────────────────────────────────────────────────────────


class TestSubagentTypeSpec:
    def test_implementer_inherits_every_parent_tool(self) -> None:
        spec = DEFAULT_REGISTRY.get("implementer")
        assert spec is not None
        assert spec.allowed_tools is None  # SUBAGENT-12: behaves like the main agent
        assert spec.completion_evidence == "mutation"

    def test_executor_inherits_every_parent_tool_and_requires_action_evidence(self) -> None:
        spec = DEFAULT_REGISTRY.get("executor")
        assert spec is not None
        assert spec.allowed_tools is None
        assert spec.completion_evidence == "action"

    def test_tester_inherits_every_parent_tool(self) -> None:
        spec = DEFAULT_REGISTRY.get("tester")
        assert spec is not None
        assert spec.allowed_tools is None
        assert spec.completion_evidence == "action"

    def test_output_schema_is_normalized_on_type_registration(self) -> None:
        schema: dict[str, object] = {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
        }

        spec = SubagentTypeSpec("reporter", frozenset(), "", output_schema=schema)
        schema["properties"] = {}

        assert spec.output_schema == {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
        }

    def test_invalid_output_schema_is_rejected_on_type_registration(self) -> None:
        with pytest.raises(ValueError, match="secret-shaped"):
            SubagentTypeSpec(
                "reporter",
                frozenset(),
                1,
                "",
                output_schema={
                    "type": "object",
                    "properties": {"access_token": {"type": "string"}},
                },
            )


# ── SubagentTask ──────────────────────────────────────────────────────────────


class TestSubagentTask:
    def test_construction(self) -> None:
        t = SubagentTask("id-1", "explorer", "Find auth files", context="extra")
        assert t.task_id == "id-1"
        assert t.agent_type == "explorer"
        assert t.context == "extra"

    def test_default_context_empty(self) -> None:
        t = SubagentTask("id-1", "explorer", "Find files")
        assert t.context == ""


# ── _aggregate ────────────────────────────────────────────────────────────────


class TestAggregate:
    def _r(self, n: int, ok: bool, text: str = "output", dur: float = 100.0) -> SubagentResult:
        return SubagentResult(
            task_id=f"task-{n}",
            agent_type="explorer",
            label=f"explorer #{n}",
            ok=ok,
            text=text,
            error="" if ok else "network error",
            duration_ms=dur,
        )

    def test_all_succeeded(self) -> None:
        results = [self._r(1, True), self._r(2, True)]
        agg = _aggregate("pool-1", results)
        assert agg.succeeded == 2
        assert agg.failed == 0
        assert agg.total == 2

    def test_partial_failure(self) -> None:
        results = [self._r(1, True), self._r(2, False)]
        agg = _aggregate("pool-1", results)
        assert agg.succeeded == 1
        assert agg.failed == 1

    def test_text_contains_labels(self) -> None:
        results = [self._r(1, True, "found 3 files"), self._r(2, False)]
        agg = _aggregate("pool-1", results)
        assert "=== explorer #1" in agg.text
        assert "=== explorer #2" in agg.text

    def test_text_contains_output(self) -> None:
        results = [self._r(1, True, "auth.py found at line 42")]
        agg = _aggregate("pool-1", results)
        assert "auth.py found at line 42" in agg.text

    def test_failed_shows_error(self) -> None:
        r = SubagentResult(
            "t1", "explorer", "explorer #1", ok=False, text="", error="timeout after 120s"
        )
        agg = _aggregate("p", [r])
        assert "timeout after 120s" in agg.text

    def test_text_preserves_complete_worker_output(self) -> None:
        long_text = "x" * 5_000
        results = [self._r(1, True, long_text)]
        agg = _aggregate("p", results)
        # Only the TUI/kernel display projections are bounded. The parent
        # receives the complete artefact so it can persist or apply it.
        assert long_text in agg.text

    def test_structured_values_survive_aggregation_in_order(self) -> None:
        first = SubagentResult(
            task_id="task-1",
            agent_type="reporter",
            label="reporter #1",
            ok=True,
            text='{"count":1}',
            value={"count": 1},
        )
        second = SubagentResult(
            task_id="task-2",
            agent_type="reporter",
            label="reporter #2",
            ok=True,
            text='{"count":2}',
            value={"count": 2},
        )

        aggregated = _aggregate("pool", [first, second])

        assert aggregated.values == (
            {
                "task_id": "task-1",
                "agent_type": "reporter",
                "label": "reporter #1",
                "value": {"count": 1},
            },
            {
                "task_id": "task-2",
                "agent_type": "reporter",
                "label": "reporter #2",
                "value": {"count": 2},
            },
        )

    def test_failed_results_do_not_contribute_structured_values(self) -> None:
        result = SubagentResult(
            task_id="task-1",
            agent_type="reporter",
            label="reporter #1",
            ok=False,
            text="",
            error="invalid result",
            value={"count": 1},
        )

        assert _aggregate("pool", [result]).values == ()

    def test_pool_id_stored(self) -> None:
        agg = _aggregate("my-pool-id", [self._r(1, True)])
        assert agg.pool_id == "my-pool-id"

    def test_empty_results(self) -> None:
        agg = _aggregate("p", [])
        assert agg.total == 0
        assert agg.succeeded == 0


# ── SubagentPool with mock workers ────────────────────────────────────────────


class _MockWorker:
    """Fake SubagentWorker for pool tests."""

    def __init__(
        self, task_id: str, agent_type: str, text: str, ok: bool = True, delay: float = 0.0
    ) -> None:
        self._task_id = task_id
        self._agent_type = agent_type
        self._text = text
        self._ok = ok
        self._delay = delay
        self.label = f"{agent_type} #1"

    async def run(self) -> SubagentResult:
        if self._delay:
            await asyncio.sleep(self._delay)
        return SubagentResult(
            task_id=self._task_id,
            agent_type=self._agent_type,
            label=self.label,
            ok=self._ok,
            text=self._text,
            error="" if self._ok else "mock error",
        )


class _MockPool(SubagentPool):
    """SubagentPool subclass that injects mock workers instead of real ones."""

    def __init__(self, mock_workers: list, **kwargs) -> None:  # type: ignore[override]
        # Minimal init — skip parent __init__ to avoid needing a real runner.
        self.pool_id = "mock-pool"
        self._tasks = []
        self._parent_runner = None  # type: ignore[assignment]
        self._parent_model = ""
        self._tool_surface = ToolSurface(0, ())
        self._max_concurrent = kwargs.get("max_concurrent", 4)
        self._app_state = None
        self._processor = None
        self._registry = DEFAULT_REGISTRY
        self._mock_workers = mock_workers

    async def run(self) -> AggregatedResult:
        semaphore = asyncio.Semaphore(self._max_concurrent)

        async def _bounded(w: _MockWorker) -> SubagentResult:
            async with semaphore:
                return await w.run()

        raw = await asyncio.gather(
            *[_bounded(w) for w in self._mock_workers], return_exceptions=True
        )
        results: list[SubagentResult] = [r for r in raw if isinstance(r, SubagentResult)]
        return _aggregate(self.pool_id, results)


class TestSubagentPoolConcurrency:
    async def test_all_workers_run(self) -> None:
        workers = [_MockWorker(f"t{i}", "explorer", f"result {i}") for i in range(4)]
        pool = _MockPool(workers)
        result = await pool.run()
        assert result.total == 4
        assert result.succeeded == 4
        assert result.failed == 0

    async def test_semaphore_limits_concurrency(self) -> None:
        """Verify that concurrency is actually bounded by max_concurrent."""
        active: list[int] = []
        max_seen: list[int] = [0]

        class _CountingWorker:
            def __init__(self, idx: int) -> None:
                self.label = f"explorer #{idx}"
                self._task_id = f"t{idx}"
                self._agent_type = "explorer"

            async def run(self) -> SubagentResult:
                active.append(1)
                max_seen[0] = max(max_seen[0], len(active))
                await asyncio.sleep(0.02)
                active.pop()
                return SubagentResult(self._task_id, self._agent_type, self.label, True, "ok")

        workers = [_CountingWorker(i) for i in range(8)]
        pool = _MockPool(workers, max_concurrent=3)
        await pool.run()
        assert max_seen[0] <= 3

    async def test_partial_failure_aggregated(self) -> None:
        workers = [
            _MockWorker("t1", "explorer", "ok result", ok=True),
            _MockWorker("t2", "tester", "", ok=False),
            _MockWorker("t3", "reviewer", "all good", ok=True),
        ]
        pool = _MockPool(workers)
        result = await pool.run()
        assert result.succeeded == 2
        assert result.failed == 1

    async def test_result_order_matches_spawn_order(self) -> None:
        """Results appear in spawn order regardless of completion order."""
        workers = [
            _MockWorker("t1", "explorer", "first", delay=0.05),
            _MockWorker("t2", "tester", "second", delay=0.0),
            _MockWorker("t3", "reviewer", "third", delay=0.02),
        ]
        pool = _MockPool(workers, max_concurrent=3)
        result = await pool.run()
        # Workers t2 and t3 finish before t1 but should still appear in order
        assert result.text.index("explorer #1") < result.text.index("tester #1")
        assert result.text.index("tester #1") < result.text.index("reviewer #1")


class TestSubagentPoolGovernance:
    @staticmethod
    def _pool(**overrides: object) -> SubagentPool:
        options: dict[str, object] = {
            "tasks": [SubagentTask("t1", "explorer", "inspect")],
            "parent_runner": SimpleNamespace(_transport=object()),
            "parent_model": "model",
            "tool_surface": ToolSurface(0, ()),
        }
        options.update(overrides)
        return SubagentPool(**options)  # type: ignore[arg-type]

    def test_depth_over_limit_is_refused_before_worker_construction(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.subagents import pool as pool_module

        def unexpected_worker(*_args: object, **_kwargs: object) -> object:
            pytest.fail("workers must not be constructed for a refused pool")

        monkeypatch.setattr(pool_module, "SubagentWorker", unexpected_worker)

        with pytest.raises(
            pool_module.SubagentAdmissionError,
            match=r"current depth 2, limit 1\. Remaining nesting levels: 0\..*subagents.max_depth",
        ):
            self._pool(depth=2, max_depth=1)

    def test_depth_specific_task_limit_is_refused_before_worker_construction(self) -> None:
        from agenthicc.config import SubagentDepthLimit, SubagentSettings
        from agenthicc.subagents.pool import SubagentAdmissionError

        settings = SubagentSettings(
            max_tasks=64,
            depth_limits={2: SubagentDepthLimit(max_tasks=1)},
        )
        task_limit, _, task_source, _ = settings.limits_for_depth(2)
        assert task_limit == 1
        assert task_source == "subagents.depth_limits.2.max_tasks"

        tasks = [
            SubagentTask("t1", "explorer", "first"),
            SubagentTask("t2", "explorer", "second"),
        ]
        depth_one_pool = self._pool(tasks=tasks, depth=1, max_depth=2, max_tasks=64)
        assert len(depth_one_pool._tasks) == 2

        with pytest.raises(
            SubagentAdmissionError,
            match=r"requested 2, limit 1 from subagents.depth_limits.2.max_tasks",
        ):
            self._pool(
                tasks=tasks,
                depth=2,
                max_depth=2,
                max_tasks=task_limit,
                max_tasks_source=task_source,
            )

    async def test_process_wide_pool_limit_reports_active_pools(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        from agenthicc.memory.journal import ConversationJournal
        from agenthicc.subagents import pool as pool_module

        journal = ConversationJournal(tmp_path / "conversation-journal.jsonl")
        monkeypatch.setattr(
            pool_module,
            "_ACTIVE_POOLS",
            {"running-pool": SimpleNamespace(_max_active_pools=1)},
        )
        pool = self._pool(
            max_active_pools=1,
            conversation_journal=journal,
            task_fingerprint="pool-fingerprint",
            parent_run_id="parent-run",
        )

        with pytest.raises(
            pool_module.SubagentAdmissionError,
            match=r"Active subagent pool limit 1 reached; running pools: running-pool",
        ):
            await pool.run()
        assert journal.fold_subagent_pool_lifecycle() == []

    def test_repeated_task_signature_is_refused_with_ancestry_chain(self) -> None:
        from agenthicc.subagents.pool import SubagentAdmissionError

        with pytest.raises(
            SubagentAdmissionError,
            match=r"Repeated subagent task in ancestry: explorer: inspect -> explorer: inspect",
        ):
            self._pool(
                depth=2,
                max_depth=2,
                ancestry=(("explorer", "inspect"),),
            )


# ── _UnknownTypeWorker ────────────────────────────────────────────────────────


class TestUnknownTypeWorker:
    async def test_returns_failed_result(self) -> None:
        w = _UnknownTypeWorker(SubagentTask("t1", "invalid_type", "do something"))
        result = await w.run()
        assert not result.ok
        assert "invalid_type" in result.error

    async def test_label_has_question_mark(self) -> None:
        w = _UnknownTypeWorker(SubagentTask("t1", "mystery", "task"))
        assert "#?" in w.label


class TestSubagentWorkerHasNoDeadline:
    async def test_a_slow_worker_runs_to_completion_and_is_never_timed_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from agenthicc.subagents import pool as pool_module

        async def slow(_worker: object) -> str:
            await asyncio.sleep(0.05)
            return "finished its long task"

        monkeypatch.setattr(pool_module.SubagentWorker, "_execute", slow)
        spec = SubagentTypeSpec(name="patient", allowed_tools=frozenset(), system_prompt="")
        worker = pool_module.SubagentWorker(
            task=SubagentTask("t1", "patient", "take your time"),
            spec=spec,
            index=1,
            parent_runner=object(),
            parent_model="model",
            tool_surface=ToolSurface(0, tuple([])),
        )

        result = await worker.run()

        assert result.ok is True and result.text == "finished its long task"
        assert result.stop_reason != "timeout" and "timed out" not in result.error

    def test_nothing_in_the_worker_or_the_pool_accepts_a_time_limit(self) -> None:
        import inspect

        from agenthicc.subagents import pool as pool_module

        for target in (pool_module.SubagentWorker, pool_module.SubagentPool, pool_module.run_pool):
            assert "timeout_s" not in inspect.signature(target).parameters
        assert not hasattr(SubagentTypeSpec("t", frozenset(), ""), "max_turn_time_s")
        assert "timeout_s" not in {
            field.name for field in dataclasses.fields(pool_module.WorkerState)
        }


class TestSubagentWorkerRouting:
    async def _run_with_capture(
        self,
        monkeypatch: pytest.MonkeyPatch,
        worker: object,
        *,
        first_error: Exception | None = None,
    ) -> dict[str, object]:
        import lauren_ai._agents as agents_module
        from lauren_ai._agents._runner import AgentRunnerBase
        from agenthicc.runners import tool_populator

        captured: dict[str, object] = {}

        def agent_decorator(*, model: str, system: str) -> object:
            captured["model"] = model
            captured["system"] = system
            return lambda cls: cls

        def use_tools(*tools: object) -> object:
            captured["tools"] = tools
            return lambda cls: cls

        async def run(
            _runner: object,
            _agent: object,
            _message: str,
            **kwargs: object,
        ) -> SimpleNamespace:
            captured["memory"] = kwargs["memory"]
            captured["config"] = kwargs["config_override"]
            configs = captured.setdefault("configs", [])
            assert isinstance(configs, list)
            configs.append(kwargs["config_override"])
            if first_error is not None and len(configs) == 1:
                raise first_error
            return SimpleNamespace(content="worker output", turns=1, stop_reason="end_turn")

        monkeypatch.setattr(agents_module, "agent", agent_decorator)
        monkeypatch.setattr(agents_module, "use_tools", use_tools)
        monkeypatch.setattr(tool_populator, "populate_agent_tools", lambda *_args: ())
        monkeypatch.setattr(AgentRunnerBase, "run", run)
        assert await worker._execute() == "worker output"  # type: ignore[attr-defined]
        return captured

    async def test_spawn_tool_visibility_tracks_worker_depth(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.config import SubagentSettings
        from agenthicc.subagents.pool import SubagentWorker
        from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
        from agenthicc.tools.base import tool_name

        spec = SubagentTypeSpec(
            name="delegating",
            allowed_tools=frozenset({"spawn_subagents"}),
            system_prompt="Delegate focused work.",
        )
        registry = SubagentTypeRegistry()
        registry.register(spec)

        async def visible_tool_names(*, depth: int, max_depth: int) -> set[str]:
            worker = SubagentWorker(
                task=SubagentTask("t1", "delegating", "inspect"),
                spec=spec,
                index=1,
                parent_runner=SimpleNamespace(_transport=object()),
                parent_model="model",
                tool_surface=ToolSurface(0, tuple([])),
                depth=depth,
                pool_id="pool-parent",
                max_depth=max_depth,
                subagent_settings=SubagentSettings(max_depth=max_depth),
                subagent_registry=registry,
            )
            captured = await self._run_with_capture(monkeypatch, worker)
            tools = captured["tools"]
            assert isinstance(tools, tuple)
            return {tool_name(tool) for tool in tools}

        assert "spawn_subagents" in await visible_tool_names(depth=1, max_depth=2)
        assert "spawn_subagents" not in await visible_tool_names(depth=2, max_depth=2)

    async def test_worker_prompt_states_the_nesting_levels_it_has_left(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SUBAGENT-23: the notice follows the tool the worker really has."""
        from agenthicc.config import SubagentSettings
        from agenthicc.subagents.pool import SubagentWorker
        from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
        from agenthicc.tools.base import tool_name

        delegating = SubagentTypeSpec(
            name="delegating",
            allowed_tools=frozenset({"spawn_subagents"}),
            system_prompt="Delegate focused work.",
        )
        plain = SubagentTypeSpec(
            name="plain", allowed_tools=frozenset(), system_prompt="Work alone."
        )
        registry = SubagentTypeRegistry()
        registry.register(delegating)
        registry.register(plain)

        async def run(
            spec: SubagentTypeSpec, *, depth: int, max_depth: int
        ) -> tuple[str, set[str]]:
            worker = SubagentWorker(
                task=SubagentTask("t1", spec.name, "inspect"),
                spec=spec,
                index=1,
                parent_runner=SimpleNamespace(_transport=object()),
                parent_model="model",
                tool_surface=ToolSurface(0, tuple([])),
                depth=depth,
                pool_id="pool-parent",
                max_depth=max_depth,
                subagent_settings=SubagentSettings(max_depth=max_depth),
                subagent_registry=registry,
            )
            captured = await self._run_with_capture(monkeypatch, worker)
            tools = captured["tools"]
            assert isinstance(tools, tuple)
            return str(captured["system"]), {tool_name(tool) for tool in tools}

        # The default depth limit: no levels left, and the tool is not there.
        system, tools = await run(delegating, depth=1, max_depth=1)
        assert "## NESTING DEPTH" in system
        assert "depth 1 of at most 1" in system
        assert "You have 0 nesting levels left" in system
        assert "spawn_subagents is not available to you" in system
        assert "spawn_subagents" not in tools

        # Nesting enabled and the tool offered: the levels left, and what the pool gets.
        system, tools = await run(delegating, depth=1, max_depth=3)
        assert "spawn_subagents" in tools
        assert "You have 2 nesting levels left" in system
        assert "runs at depth 2, and its workers have 1 left" in system
        system, tools = await run(delegating, depth=2, max_depth=3)
        assert "You have 1 nesting level left" in system
        assert "its workers have 0 left" in system

        # Levels remain but the role withholds the tool: it is told, not promised.
        system, tools = await run(plain, depth=1, max_depth=3)
        assert "spawn_subagents" not in tools
        assert "You have 2 nesting levels left" in system
        assert "not available to you in this role or mode" in system

    async def test_builtin_workers_never_expose_spawn_tool_at_default_depth(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.subagents.pool import SubagentWorker
        from agenthicc.tools.base import tool_name

        tool_names = set().union(
            *(
                spec.allowed_tools
                for spec in (DEFAULT_REGISTRY.get(name) for name in DEFAULT_REGISTRY.names())
                if spec is not None and spec.allowed_tools is not None
            )
        )
        tool_names |= {"spawn_subagents", "write_file"}  # the working roles inherit these
        all_tools = [SimpleNamespace(name=name) for name in sorted(tool_names)]

        for name in DEFAULT_REGISTRY.names():
            spec = DEFAULT_REGISTRY.get(name)
            assert spec is not None
            worker = SubagentWorker(
                task=SubagentTask(f"task-{name}", name, "inspect"),
                spec=spec,
                index=1,
                parent_runner=SimpleNamespace(_transport=object()),
                parent_model="model",
                tool_surface=ToolSurface(0, tuple(all_tools)),
            )
            captured = await self._run_with_capture(monkeypatch, worker)
            tools = captured["tools"]
            assert isinstance(tools, tuple)
            assert "spawn_subagents" not in {tool_name(tool) for tool in tools}

    async def test_depth_tier_narrows_worker_tools_and_models(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.config import SubagentDepthTier, SubagentSettings
        from agenthicc.subagents.pool import SubagentWorker
        from agenthicc.subagents.types import SubagentTypeSpec
        from agenthicc.tools.base import tool_name

        spec = SubagentTypeSpec(
            name="tiered_worker",
            allowed_tools=frozenset({"read_file", "write_file"}),
            system_prompt="Use only tools allowed at this depth.",
            model="inherit",
        )
        settings = SubagentSettings(
            allowed_models=("model-a", "model-b"),
            max_depth=3,
            depth_tiers={
                2: {
                    "tiered_worker": SubagentDepthTier(
                        allowed_tools=("read_file",),
                        allowed_models=("model-a",),
                    )
                }
            },
        )
        worker = SubagentWorker(
            task=SubagentTask("tiered-task", "tiered_worker", "inspect"),
            spec=spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="model-a",
            tool_surface=ToolSurface(
                0, tuple([SimpleNamespace(name="read_file"), SimpleNamespace(name="write_file")])
            ),
            depth=2,
            max_depth=3,
            allowed_models=frozenset({"model-a", "model-b"}),
            subagent_settings=settings,
        )

        captured = await self._run_with_capture(monkeypatch, worker)
        tools = captured["tools"]
        assert isinstance(tools, tuple)
        assert {tool_name(tool) for tool in tools} == {"read_file"}
        assert worker._allowed_models == frozenset({"model-a"})

        inherited_outside_tier = SubagentWorker(
            task=SubagentTask("outside-tier", "tiered_worker", "inspect"),
            spec=spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="model-b",
            tool_surface=ToolSurface(0, tuple([])),
            depth=2,
            max_depth=3,
            allowed_models=frozenset({"model-a", "model-b"}),
            subagent_settings=settings,
        )
        assert "model 'model-b' is not allowed" in inherited_outside_tier._model_error

    async def test_defaults_inherit_parent_model_and_usable_window_memory_budget(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from lauren_ai._transport import RequestOptions
        from agenthicc.subagents.pool import SubagentWorker

        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider_options={
                "request_options": RequestOptions(
                    provider={"reasoning_effort": "medium", "custom_option": "preserved"}
                )
            },
        )

        captured = await self._run_with_capture(monkeypatch, worker)

        assert captured["model"] == "parent-model"
        # SUBAGENT-22: no role or operator budget means the model's usable window,
        # the library window (200,000) less the reply (32,768) and head-room (8,000).
        assert captured["memory"]._max_tokens == 159_232
        assert captured["config"].memory_window_tokens == 159_232
        assert captured["config"].context_window == 200_000
        assert captured["config"].request_options.provider == {
            "reasoning_effort": "medium",
            "custom_option": "preserved",
        }

    async def test_default_memory_follows_the_models_window_and_the_sessions_reply_size(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.config import ExecutionSettings
        from agenthicc.subagents.pool import SubagentWorker

        settings = ExecutionSettings(
            context_windows={"big-model": 1_000_000}, max_output_tokens=64_000
        )
        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="big-model",
            tool_surface=ToolSurface(0, tuple([])),
            execution_settings=settings,
        )

        captured = await self._run_with_capture(monkeypatch, worker)

        # window 1,000,000 less the 64,000-token reply and 40,000 head-room (window // 25),
        # the same figure the main session's live window uses.
        expected = 1_000_000 - 64_000 - 40_000
        assert settings.effective_usable_budget() == expected
        assert captured["memory"]._max_tokens == expected
        assert captured["config"].memory_window_tokens == expected

    async def test_a_roles_own_context_beats_the_operator_default_and_is_clamped(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.config import ExecutionSettings
        from agenthicc.subagents.pool import SubagentWorker

        settings = ExecutionSettings(context_windows={"small-model": 10_000})

        async def memory_for(spec_context: int | None, default_context: int | None) -> int:
            spec = SubagentTypeSpec(
                name="sized",
                allowed_tools=frozenset(),
                system_prompt="",
                context=spec_context,
            )
            worker = SubagentWorker(
                task=SubagentTask("t1", "sized", "inspect"),
                spec=spec,
                index=1,
                parent_runner=SimpleNamespace(_transport=object()),
                parent_model="small-model",
                tool_surface=ToolSurface(0, tuple([])),
                default_context=default_context,
                execution_settings=settings,
            )
            captured = await self._run_with_capture(monkeypatch, worker)
            return int(captured["memory"]._max_tokens)  # type: ignore[attr-defined]

        assert await memory_for(3_000, 6_000) == 3_000
        assert await memory_for(None, 6_000) == 6_000
        assert await memory_for(50_000, None) == 10_000  # clamped to the model's window
        assert await memory_for(None, 50_000) == 10_000

    async def test_operator_routing_defaults_and_explicit_model_inherit(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from lauren_ai._transport import RequestOptions
        from agenthicc.config import ExecutionSettings
        from agenthicc.subagents.pool import SubagentWorker

        settings = ExecutionSettings(context_windows={"routed-model": 12_000})
        spec = SubagentTypeSpec(
            name="operator_defaulted",
            allowed_tools=frozenset(),
            system_prompt="",
        )
        worker = SubagentWorker(
            task=SubagentTask("t1", "operator_defaulted", "inspect"),
            spec=spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider="openai",
            default_model="routed-model",
            default_effort="high",
            default_context=16000,
            execution_settings=settings,
            provider_options={
                "request_options": RequestOptions(
                    provider={"reasoning_effort": "none", "custom_option": "preserved"}
                )
            },
        )

        captured = await self._run_with_capture(monkeypatch, worker)
        config = captured["config"]
        assert captured["model"] == "routed-model"
        assert captured["memory"]._max_tokens == 12_000
        assert config.context_window == 12_000
        assert config.request_options.provider == {
            "reasoning_effort": "high",
            "custom_option": "preserved",
        }

        inherit_spec = SubagentTypeSpec(
            name="parent_model_worker",
            allowed_tools=frozenset(),
            system_prompt="",
            model="inherit",
        )
        inherit_worker = SubagentWorker(
            task=SubagentTask("t2", "parent_model_worker", "inspect"),
            spec=inherit_spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            default_model="routed-model",
        )

        inherited = await self._run_with_capture(monkeypatch, inherit_worker)
        assert inherited["model"] == "parent-model"

        call_spec = SubagentTypeSpec(
            name="call_override_worker",
            allowed_tools=frozenset(),
            system_prompt="",
            model="type-model",
            effort="high",
        )
        call_worker = SubagentWorker(
            task=SubagentTask(
                "t3", "call_override_worker", "inspect", model="call-model", effort="low"
            ),
            spec=call_spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
        )

        overridden = await self._run_with_capture(monkeypatch, call_worker)
        assert overridden["model"] == "call-model"
        assert overridden["config"].request_options.provider == {"reasoning_effort": "low"}

    async def test_type_model_effort_and_context_are_applied_and_context_is_clamped(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from lauren_ai._transport import RequestOptions
        from agenthicc.config import ExecutionSettings
        from agenthicc.subagents.pool import SubagentWorker

        spec = SubagentTypeSpec(
            name="routed",
            allowed_tools=frozenset(),
            system_prompt="",
            model="routed-model",
            effort="high",
            context=9_000,
        )
        worker = SubagentWorker(
            task=SubagentTask("t1", "routed", "inspect"),
            spec=spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider="openai",
            execution_settings=ExecutionSettings(context_windows={"routed-model": 5000}),
            provider_options={
                "request_options": RequestOptions(
                    provider={"reasoning_effort": "none", "custom_option": "preserved"}
                )
            },
        )

        captured = await self._run_with_capture(monkeypatch, worker)
        config = captured["config"]

        assert captured["model"] == "routed-model"
        assert captured["memory"]._max_tokens == 5_000
        assert config.memory_window_tokens == 5_000
        assert config.context_window == 5_000
        assert config.request_options.provider == {
            "reasoning_effort": "high",
            "custom_option": "preserved",
        }

    async def test_unsupported_effort_retries_once_without_only_that_option(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        from lauren_ai._transport import RequestOptions
        from agenthicc.subagents.pool import SubagentWorker

        spec = SubagentTypeSpec(
            name="effort_worker",
            allowed_tools=frozenset(),
            system_prompt="",
            effort="high",
        )
        worker = SubagentWorker(
            task=SubagentTask("t1", "effort_worker", "inspect"),
            spec=spec,
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider_options={
                "request_options": RequestOptions(
                    provider={"reasoning_effort": "none", "custom_option": "preserved"}
                )
            },
        )

        captured = await self._run_with_capture(
            monkeypatch,
            worker,
            first_error=ValueError("reasoning_effort is unsupported"),
        )
        configs = captured["configs"]
        assert isinstance(configs, list)
        first_options = configs[0].request_options.provider
        retry_options = configs[1].request_options.provider

        assert len(configs) == 2
        assert first_options == {"reasoning_effort": "high", "custom_option": "preserved"}
        assert retry_options == {"custom_option": "preserved"}
        assert "does not support reasoning effort 'high'" in caplog.text

    async def test_unsupported_effort_with_nothing_inherited_retries_with_no_options(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The effort was the only option sent, so the retry sends none at all."""
        from agenthicc.subagents.pool import SubagentWorker

        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect", effort="high"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=object()),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
        )

        captured = await self._run_with_capture(
            monkeypatch,
            worker,
            first_error=ValueError("reasoning_effort is unsupported"),
        )
        configs = captured["configs"]
        assert isinstance(configs, list) and len(configs) == 2

        assert configs[0].request_options.provider == {"reasoning_effort": "high"}
        assert configs[1].request_options is None

    async def test_an_anthropic_worker_sends_its_effort_as_a_body_field(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The Anthropic SDK call takes no ``reasoning_effort`` keyword; the retry strips the field."""
        from lauren_ai._transport import RequestOptions
        from agenthicc.subagents.pool import SubagentWorker

        anthropic = SimpleNamespace(_config=SimpleNamespace(provider="anthropic"))
        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect", effort="max"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=anthropic),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider="anthropic",
            provider_options={
                "request_options": RequestOptions(
                    provider={"custom_option": "preserved"},
                    extra_body={"trace": True, "reasoning_effort": "low"},
                )
            },
        )

        captured = await self._run_with_capture(
            monkeypatch,
            worker,
            first_error=ValueError("reasoning_effort: Extra inputs are not permitted (invalid)"),
        )
        configs = captured["configs"]
        assert isinstance(configs, list) and len(configs) == 2
        first, retry = (config.request_options for config in configs)

        # The worker's own effort replaces the body field its profile configured.
        assert first.extra_body == {"trace": True, "reasoning_effort": "max"}
        assert first.provider == {"custom_option": "preserved"}
        assert retry.extra_body == {"trace": True}
        assert retry.provider == {"custom_option": "preserved"}
        assert "does not support reasoning effort 'max'" in caplog.text

    async def test_an_anthropic_worker_with_nothing_inherited_retries_with_no_options(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from agenthicc.subagents.pool import SubagentWorker

        anthropic = SimpleNamespace(_config=SimpleNamespace(provider="anthropic"))
        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect", effort="high"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=anthropic),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider="anthropic",
        )

        captured = await self._run_with_capture(
            monkeypatch,
            worker,
            first_error=ValueError("reasoning_effort is unsupported"),
        )
        configs = captured["configs"]
        assert isinstance(configs, list) and len(configs) == 2

        assert configs[0].request_options.extra_body == {"reasoning_effort": "high"}
        assert not configs[0].request_options.provider
        assert configs[1].request_options is None

    async def test_an_anthropic_worker_without_an_effort_sends_its_options_untouched(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from lauren_ai._transport import RequestOptions
        from agenthicc.subagents.pool import SubagentWorker

        anthropic = SimpleNamespace(_config=SimpleNamespace(provider="anthropic"))
        inherited = RequestOptions(extra_body={"trace": True})
        worker = SubagentWorker(
            task=SubagentTask("t1", "explorer", "inspect"),
            spec=DEFAULT_REGISTRY.get("explorer"),
            index=1,
            parent_runner=SimpleNamespace(_transport=anthropic),
            parent_model="parent-model",
            tool_surface=ToolSurface(0, tuple([])),
            provider="anthropic",
            provider_options={"request_options": inherited},
        )

        captured = await self._run_with_capture(monkeypatch, worker)

        assert captured["config"].request_options is inherited

    async def test_a_routed_workers_effort_follows_its_own_transport_not_the_sessions(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The profile's transport decides the shape, in both directions."""
        from agenthicc.config import AgenthiccConfig, ProviderProfile
        from agenthicc.subagents.pool import SubagentWorker
        from agenthicc.subagents.providers import ProviderRouter

        config = AgenthiccConfig()
        config.providers = {
            "gateway": ProviderProfile.from_mapping(
                "gateway",
                {
                    "provider": "anthropic",
                    "model": "gpt-6-luna",
                    "api_key": "k",
                    "base_url": "http://127.0.0.1:18765",
                },
            ),
            "cheap": ProviderProfile.from_mapping(
                "cheap", {"provider": "openai", "model": "gpt-cheap", "api_key": "k"}
            ),
        }
        router = ProviderRouter(config, ("gateway", "cheap"), conversation_id="c", environ={})

        async def options_of(profile: str, session_provider: str) -> object:
            session = SimpleNamespace(_config=SimpleNamespace(provider=session_provider))
            worker = SubagentWorker(
                task=SubagentTask("t1", "explorer", "inspect", provider=profile, effort="high"),
                spec=DEFAULT_REGISTRY.get("explorer"),
                index=1,
                parent_runner=SimpleNamespace(_transport=session),
                parent_model="parent-model",
                tool_surface=ToolSurface(0, tuple([])),
                provider=session_provider,
                provider_router=router,
            )
            return (await self._run_with_capture(monkeypatch, worker))["config"].request_options

        to_anthropic = await options_of("gateway", "openai")
        to_openai = await options_of("cheap", "anthropic")

        assert to_anthropic.extra_body == {"reasoning_effort": "high"}  # type: ignore[attr-defined]
        assert not to_anthropic.provider  # type: ignore[attr-defined]
        assert to_openai.provider == {"reasoning_effort": "high"}  # type: ignore[attr-defined]
        assert to_openai.extra_body is None  # type: ignore[attr-defined]


# ── spawn_subagents tool validation ──────────────────────────────────────────


class TestSpawnSubagentsTool:
    def _make_tool(self, registry: SubagentTypeRegistry | None = None) -> object:
        from agenthicc.subagents.tool import make_spawn_subagents_tool

        class FakeRunner:
            _transport = None

        return make_spawn_subagents_tool(
            FakeRunner(),
            "test-model",
            SubagentToolSelection(ToolSurface(0, tuple([]))),
            registry=registry,
        )

    async def test_empty_tasks_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=[])
        assert not result["ok"]
        assert "empty" in result["error"].lower()

    async def test_unknown_type_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=[{"type": "unicorn", "task": "do magic"}])
        assert not result["ok"]
        assert "unicorn" in result["error"]

    async def test_research_is_a_distinct_registered_type(self) -> None:
        from agenthicc.subagents.pool import SubagentPool
        from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec

        registry = SubagentTypeRegistry()
        registry.register(
            SubagentTypeSpec(
                name="research",
                description="Research a focused technical question.",
                allowed_tools=frozenset(),
                system_prompt="Research the requested topic.",
            )
        )
        fn = self._make_tool(registry)
        captured_tasks: list[list[SubagentTask]] = []
        original_init = SubagentPool.__init__

        def capture_init(pool: SubagentPool, *args: object, **kwargs: object) -> None:
            raw_tasks = kwargs.get("tasks", args[0] if args else [])
            captured_tasks.append(raw_tasks if isinstance(raw_tasks, list) else [])
            original_init(pool, *args, **kwargs)

        fake_result = AggregatedResult(
            pool_id="pool-research",
            total=1,
            succeeded=1,
            failed=0,
            text="research complete",
            values=(),
        )
        with (
            patch.object(SubagentPool, "__init__", new=capture_init),
            patch.object(SubagentPool, "run", new=AsyncMock(return_value=fake_result)),
        ):
            result = await fn(tasks=[{"type": "research", "task": "research Chapter 1"}])

        assert result["ok"] is True
        assert result["results"] == "research complete"
        assert captured_tasks[0][0].agent_type == "research"

    def test_tool_schema_advertises_builtin_names_without_research_alias(self) -> None:
        fn = self._make_tool()
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        schema = meta.parameters["input_schema"]
        type_schema = schema["properties"]["tasks"]["items"]["properties"]["type"]
        assert "researcher" in type_schema["enum"]
        assert "research" not in type_schema["enum"]

    def test_tool_description_lists_registered_type_descriptions(self) -> None:
        from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec

        registry = SubagentTypeRegistry()
        registry.register(
            SubagentTypeSpec(
                name="focused_reviewer",
                description="Reviews API compatibility risks.",
                allowed_tools=frozenset(),
                system_prompt="Review APIs.",
            )
        )
        fn = self._make_tool(registry)
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        schema = meta.parameters["input_schema"]
        type_schema = schema["properties"]["tasks"]["items"]["properties"]["type"]

        assert type_schema["enum"] == ["focused_reviewer"]
        # The parent also sees what the type can do in this session.
        line = "focused_reviewer [no tools]: Reviews API compatibility risks."
        assert line in meta.description
        assert line in meta.parameters["description"]

    def test_tool_schema_offers_no_time_limit(self) -> None:
        fn = self._make_tool()
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        properties = meta.parameters["input_schema"]["properties"]
        assert "timeout_s" not in properties
        assert "timeout" not in meta.description.lower()

    def test_routing_changes_invalidate_resume_fingerprint(self) -> None:
        tasks = [SubagentTask("t1", "explorer", "inspect")]
        base = _tasks_fingerprint(tasks, routing_policy={"model": "cheap-model"})
        changed = _tasks_fingerprint(tasks, routing_policy={"model": "strong-model"})
        assert base != changed

    async def test_output_schema_changes_the_effective_task_fingerprint(self) -> None:
        from unittest.mock import AsyncMock, patch

        from agenthicc.subagents.pool import SubagentPool
        from agenthicc.subagents.tool import make_spawn_subagents_tool

        fingerprints: list[str] = []
        original_init = SubagentPool.__init__

        def capture_init(pool: SubagentPool, *args: object, **kwargs: object) -> None:
            fingerprint = kwargs.get("task_fingerprint")
            assert isinstance(fingerprint, str)
            fingerprints.append(fingerprint)
            original_init(pool, *args, **kwargs)

        for summary_limit in (100, 200):
            registry = SubagentTypeRegistry()
            registry.register(
                SubagentTypeSpec(
                    "reporter",
                    frozenset(),
                    1,
                    "Return a report.",
                    output_schema={
                        "type": "object",
                        "properties": {"summary": {"type": "string", "maxLength": summary_limit}},
                        "required": ["summary"],
                        "additionalProperties": False,
                    },
                )
            )
            tool_fn = make_spawn_subagents_tool(
                object(),
                "test-model",
                SubagentToolSelection(ToolSurface(0, tuple([]))),
                registry=registry,
            )
            fake_result = AggregatedResult(
                pool_id="pool-schema",
                total=1,
                succeeded=1,
                failed=0,
                text="done",
                values=(),
            )
            with (
                patch.object(SubagentPool, "__init__", new=capture_init),
                patch.object(SubagentPool, "run", new=AsyncMock(return_value=fake_result)),
            ):
                result = await tool_fn(tasks=[{"type": "reporter", "task": "report"}])
            assert result["ok"] is True

        assert len(fingerprints) == 2
        assert fingerprints[0] != fingerprints[1]

    def test_call_override_schema_is_hidden_until_operator_enables_it(self) -> None:
        from agenthicc.config import SubagentSettings
        from agenthicc.subagents.tool import make_spawn_subagents_tool

        disabled = make_spawn_subagents_tool(
            object(), "model", SubagentToolSelection(ToolSurface(0, tuple([])))
        )
        disabled_schema = disabled.__lauren_ai_tool__.parameters["input_schema"]
        assert "model" not in disabled_schema["properties"]
        assert "effort" not in disabled_schema["properties"]

        enabled = make_spawn_subagents_tool(
            object(),
            "model",
            SubagentToolSelection(ToolSurface(0, tuple([]))),
            subagent_settings=SubagentSettings(allow_call_overrides=True),
        )
        enabled_schema = enabled.__lauren_ai_tool__.parameters["input_schema"]
        assert "model" in enabled_schema["properties"]
        # PRD-267 FR-1: the ladder appends ``max`` to the six existing values.
        assert enabled_schema["properties"]["effort"]["enum"] == [
            "none",
            "minimal",
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        ]

    async def test_per_call_model_override_is_rejected_by_default(self) -> None:
        result = await self._make_tool()(
            tasks=[{"type": "explorer", "task": "inspect"}],
            model="other-model",
        )

        assert result["ok"] is False
        assert "PRD-197" in result["error"]

    async def test_operator_enabled_call_overrides_reach_pool(self) -> None:
        from agenthicc.config import SubagentSettings
        from agenthicc.subagents.pool import SubagentPool
        from agenthicc.subagents.tool import make_spawn_subagents_tool

        captured: dict[str, object] = {}
        original_init = SubagentPool.__init__

        def capture_init(pool: SubagentPool, *args: object, **kwargs: object) -> None:
            captured.update(kwargs)
            original_init(pool, *args, **kwargs)

        fake_result = AggregatedResult(
            pool_id="pool-routing",
            total=1,
            succeeded=1,
            failed=0,
            text="routed",
            values=(),
        )
        fn = make_spawn_subagents_tool(
            object(),
            "parent-model",
            SubagentToolSelection(ToolSurface(0, tuple([]))),
            provider="anthropic",
            subagent_settings=SubagentSettings(allow_call_overrides=True),
            allowed_models=frozenset({"anthropic/routed-model"}),
        )
        with (
            patch.object(SubagentPool, "__init__", new=capture_init),
            patch.object(SubagentPool, "run", new=AsyncMock(return_value=fake_result)),
        ):
            result = await fn(
                tasks=[{"type": "explorer", "task": "inspect"}],
                model="anthropic/routed-model",
                effort="high",
            )

        assert result["ok"] is True
        # The call-wide values become each task's own (SUBAGENT-28).
        assert [(task.model, task.effort) for task in captured["tasks"]] == [
            ("routed-model", "high")
        ]

    def test_tool_schema_uses_dynamic_registry_names(self) -> None:
        from agenthicc.subagents.tool import make_spawn_subagents_tool
        from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec

        registry = SubagentTypeRegistry()
        registry.register(
            SubagentTypeSpec(
                name="security_researcher",
                description="Review security-sensitive changes and report evidence.",
                allowed_tools=frozenset(),
                system_prompt="research",
            )
        )
        fn = make_spawn_subagents_tool(
            object(), "model", SubagentToolSelection(ToolSurface(0, tuple([]))), registry=registry
        )
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        type_schema = meta.parameters["input_schema"]["properties"]["tasks"]["items"]["properties"][
            "type"
        ]
        assert type_schema["enum"] == ["security_researcher"]
        assert (
            "security_researcher [no tools]: Review security-sensitive changes and report evidence."
            in (meta.description)
        )
        assert "security_researcher" in meta.parameters["description"]

    async def test_executor_role_is_accepted(self) -> None:
        from agenthicc.subagents.tool import make_spawn_subagents_tool

        class FakeRunner:
            _transport = None

        fn = make_spawn_subagents_tool(
            FakeRunner(), "test-model", SubagentToolSelection(ToolSurface(0, tuple([write_file])))
        )
        fake_result = AggregatedResult(
            pool_id="pool-executor",
            total=1,
            succeeded=1,
            failed=0,
            text="compiled",
            values=(),
        )
        with patch(
            "agenthicc.subagents.pool.SubagentPool.run",
            new=AsyncMock(return_value=fake_result),
        ):
            result = await fn(tasks=[{"type": "executor", "task": "compile the project"}])

        assert result["ok"] is True
        assert result["succeeded"] == 1
        assert result["results"] == "compiled"

    async def test_failed_pool_is_not_reported_as_success_or_cached(self) -> None:
        from agenthicc.subagents.tool import make_spawn_subagents_tool
        from agenthicc.tui.conversation_store import ConversationStore

        class FakeRunner:
            _transport = None

        conv = ConversationStore()
        conv.begin_turn("agent", "t1")
        fn = make_spawn_subagents_tool(
            FakeRunner(),
            "test-model",
            SubagentToolSelection(ToolSurface(0, tuple([write_file]))),
            conv_store=conv,
        )
        fake_result = AggregatedResult(
            pool_id="pool-timeout",
            total=1,
            succeeded=0,
            failed=1,
            text="=== executor #1 (✗ failed) ===",
            values=(),
        )
        with patch(
            "agenthicc.subagents.pool.SubagentPool.run",
            new=AsyncMock(return_value=fake_result),
        ):
            result = await fn(tasks=[{"type": "executor", "task": "compile the project"}])

        assert result["ok"] is False
        assert result["failed"] == 1
        assert "failed" in result["error"]
        assert (
            _find_cached_result(
                conv, _tasks_fingerprint([SubagentTask("t0", "executor", "compile the project")])
            )
            is None
        )

    async def test_missing_type_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=[{"task": "no type given"}])
        assert not result["ok"]

    async def test_missing_task_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=[{"type": "explorer"}])
        assert not result["ok"]

    async def test_non_dict_task_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=["not a dict"])  # type: ignore[arg-type]
        assert not result["ok"]

    async def test_non_list_tasks_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(tasks=None)  # type: ignore[arg-type]
        assert not result["ok"]
        assert "list" in result["error"]

    async def test_non_integer_concurrency_returns_error(self) -> None:
        fn = self._make_tool()
        result = await fn(
            tasks=[{"type": "explorer", "task": "inspect"}],
            max_concurrent="2",  # type: ignore[arg-type]
        )
        assert not result["ok"]
        assert "max_concurrent" in result["error"]

    def test_tool_has_correct_name(self) -> None:
        fn = self._make_tool()
        assert fn.__name__ == "spawn_subagents"  # type: ignore[union-attr]

    def test_tool_schema_has_tasks_field(self) -> None:
        fn = self._make_tool()
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        schema = meta.parameters.get("input_schema", {})
        assert "tasks" in schema.get("properties", {})

    def test_tool_schema_tasks_is_required(self) -> None:
        fn = self._make_tool()
        meta = getattr(fn, "__lauren_ai_tool__", None)
        assert meta is not None
        schema = meta.parameters.get("input_schema", {})
        assert "tasks" in schema.get("required", [])


# ── SUBAGENT-10 WP-1 (B-3): every sink redacts and marks truncation ───────────

_WORKER_SECRET = "sk-ant-" + "a1B2c3D4e5F6g7H8i9J0"
_TASK_SECRET = "abcd1234efgh5678"


def _capture_pool(
    tasks: list[SubagentTask],
    *,
    transcript_root: Path | None = None,
    transport: object | None = None,
) -> tuple[SubagentPool, list[object], list[object]]:
    """Build a real pool whose kernel and scroll events are recorded."""
    from lauren_ai._agents._runner import AgentRunnerBase

    kernel_events: list[object] = []
    scroll_events: list[object] = []

    async def emit(event: object) -> None:
        kernel_events.append(event)

    async def drain() -> None:
        return None

    app = AppState.create()
    app.conversation.on_event(scroll_events.append)
    pool = SubagentPool(
        tasks,
        parent_runner=AgentRunnerBase(transport=transport)
        if transport is not None
        else SimpleNamespace(_transport=None),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple([])),
        processor=SimpleNamespace(emit=emit, drain=drain),
        conv_store=app.conversation,
        registry=DEFAULT_REGISTRY,
        transcript_root=transcript_root,
    )
    return pool, kernel_events, scroll_events


def _kernel(events: list[object], event_type: str) -> list[dict[str, object]]:
    return [
        event.payload  # type: ignore[attr-defined]
        for event in events
        if event.event_type == event_type  # type: ignore[attr-defined]
    ]


def _scroll(events: list[object], kind: str) -> list[dict[str, object]]:
    return [event.payload for event in events if event.kind == kind]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_worker_secret_is_masked_identically_in_every_sink(tmp_path: Path) -> None:
    """A secret a worker returns never reaches a kernel, scroll or transcript sink."""
    from lauren_ai._transport import Completion, TokenUsage
    from lauren_ai._transport._mock import MockTransport

    from agenthicc.subagents.transcripts import list_pools, read_transcript

    transport = MockTransport()
    transport.queue_response(
        Completion(
            id="final",
            model="mock-model",
            content=f"The key in config/.env is {_WORKER_SECRET}.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=5, output_tokens=5),
        )
    )
    pool, kernel_events, scroll_events = _capture_pool(
        [SubagentTask("task-0", "explorer", f"Check config/.env, token={_TASK_SECRET}")],
        transcript_root=tmp_path / "subagents",
        transport=transport,
    )

    result = await pool.run()

    # The provider-facing aggregate keeps the complete answer.
    assert _WORKER_SECRET in result.text
    completed = _kernel(kernel_events, "SubagentCompleted")[0]
    pool_completed = _kernel(kernel_events, "SubagentPoolCompleted")[0]
    started = _kernel(kernel_events, "SubagentStarted")[0]
    pool_started = _kernel(kernel_events, "SubagentPoolStarted")[0]
    done = _scroll(scroll_events, "subagent_worker_done")[0]
    record = list_pools(tmp_path / "subagents")[0]
    transcript_text = " ".join(
        event.text for event in read_transcript(record.transcript_path("task-0"))
    )

    for sink in (completed["text"], pool_completed["text"], done["text"], transcript_text):
        assert isinstance(sink, str)
        assert _WORKER_SECRET not in sink
        assert "<redacted>" in sink
    # The same value is masked the same way in the kernel and scroll payloads.
    assert completed["text"] == done["text"]
    assert _TASK_SECRET not in str(started["task"])
    assert _TASK_SECRET not in str(pool_started["workers"])


@pytest.mark.asyncio
async def test_long_worker_text_is_cut_visibly_and_short_text_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agenthicc.subagents.pool as pool_module

    long_text = "x" * (pool_module._MAX_DISPLAY_RESULT_CHARS + 500)

    class FakeWorker:
        def __init__(self, task: SubagentTask, spec: object, index: int, **kwargs: object) -> None:
            self._task = task
            self.label = f"{task.agent_type} #{index}"

        async def run(self) -> SubagentResult:
            text = long_text if self._task.task_id == "long" else "short"
            return SubagentResult(self._task.task_id, self._task.agent_type, self.label, True, text)

    monkeypatch.setattr(pool_module, "SubagentWorker", FakeWorker)
    pool, kernel_events, scroll_events = _capture_pool(
        [SubagentTask("long", "explorer", "a"), SubagentTask("short", "explorer", "b")]
    )

    await pool.run()

    by_task = {
        payload["worker_id"]: payload for payload in _kernel(kernel_events, "SubagentCompleted")
    }
    assert by_task["long"]["text"] == long_text[: pool_module._MAX_DISPLAY_RESULT_CHARS]
    assert by_task["long"]["truncated"] is True
    assert by_task["long"]["text_length"] == len(long_text)
    assert "truncated" not in by_task["short"] and "text_length" not in by_task["short"]

    by_label = {
        payload["label"]: payload for payload in _scroll(scroll_events, "subagent_worker_done")
    }
    long_done = next(p for p in by_label.values() if p["text"] != "short")
    short_done = next(p for p in by_label.values() if p["text"] == "short")
    assert long_done["truncated"] is True and long_done["text_length"] == len(long_text)
    assert "truncated" not in short_done


@pytest.mark.asyncio
async def test_failed_worker_error_is_redacted_in_scroll_and_kernel_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agenthicc.subagents.pool as pool_module

    class FakeWorker:
        def __init__(self, task: SubagentTask, spec: object, index: int, **kwargs: object) -> None:
            self._task = task
            self.label = f"{task.agent_type} #{index}"

        async def run(self) -> SubagentResult:
            return SubagentResult(
                self._task.task_id,
                self._task.agent_type,
                self.label,
                False,
                "",
                f"provider rejected Authorization: Bearer {_WORKER_SECRET}",
            )

    monkeypatch.setattr(pool_module, "SubagentWorker", FakeWorker)
    pool, kernel_events, scroll_events = _capture_pool([SubagentTask("t", "explorer", "a")])

    await pool.run()

    failed = _kernel(kernel_events, "SubagentFailed")[0]
    done = _scroll(scroll_events, "subagent_worker_failed")[0]
    for error in (failed["error"], done["error"]):
        assert isinstance(error, str)
        assert _WORKER_SECRET not in error
        assert error.startswith("provider rejected")


def test_display_redaction_is_idempotent() -> None:
    pool, _kernel_events, _scroll_events = _capture_pool([SubagentTask("t", "explorer", "a")])
    text = f"token={_TASK_SECRET} and {_WORKER_SECRET} " + "y" * 3_000

    once = pool._display_fields("text", text, 2_000)
    twice = pool._display_fields("text", str(once["text"]), 2_000)

    assert twice["text"] == once["text"]
    assert _WORKER_SECRET not in str(once["text"]) and _TASK_SECRET not in str(once["text"])
    assert once["truncated"] is True
    assert pool._display_fields("error", "e" * 10, 5) == {
        "error": "eeeee",
        "error_truncated": True,
        "error_length": 10,
    }


# ── SUBAGENT-05 criterion 4 / SUBAGENT-10 criterion 14 ────────────────────────


@pytest.mark.asyncio
async def test_worker_refuses_a_denied_capability_tool_through_its_own_gate() -> None:
    """The type denies ``write``; the tool is still offered; the worker's gate refuses it.

    Exercised through a real pool and worker rather than a hand-built gate, so
    the test fails if the pool ever stops installing the type-aware
    ``ToolCapabilityGate`` in the worker's hook chain.
    """
    from lauren_ai._agents._runner import AgentRunnerBase
    from lauren_ai._tools import tool
    from lauren_ai._transport import Completion, TokenUsage
    from lauren_ai._transport._mock import MockTransport

    from agenthicc.subagents.types import SubagentPermissionConstraints
    from agenthicc.tools.capabilities import tool_write

    executed: list[str] = []

    @tool_write
    @tool()
    async def write_note(path: str, content: str) -> dict[str, object]:
        """Write a note."""
        executed.append(path)
        return {"ok": True, "path": path}

    transport = MockTransport()
    transport.queue_tool_use(
        "write_note", {"path": "notes.md", "content": "x"}, tool_use_id="write-1"
    )
    transport.queue_response(
        Completion(
            id="final",
            model="mock-model",
            content="The write was refused.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=1, output_tokens=1),
        )
    )
    app_state = AppState.create()
    app_state.active_mode.set(build_default_registry().get("Yolo"))  # writes need no approval
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="writer",
            allowed_tools=frozenset({"write_note"}),
            system_prompt="Write the note.",
            permissions=SubagentPermissionConstraints(deny_capabilities=frozenset({"write"})),
        )
    )
    pool = SubagentPool(
        [SubagentTask("task-0", "writer", "Write the note")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple([write_note])),
        app_state=app_state,
        registry=registry,
    )

    await pool.run()

    def offered(call: object) -> list[str]:
        return [
            str(item["name"]) if isinstance(item, dict) else str(getattr(item, "name", item))
            for item in getattr(call, "tools", None) or []
        ]

    # The denied tool is still in the worker's filtered tool list ...
    assert "write_note" in offered(transport.calls[0])
    # ... yet it never runs: the worker's own gate refuses the call.
    assert executed == []
    tool_results = [
        block
        for message in getattr(transport.calls[-1], "messages", [])
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for block in message["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    assert len(tool_results) == 1
    refusal = str(tool_results[0]["content"])
    assert "blocked by the writer type's permissions.deny_capabilities constraint" in refusal
    assert "cannot be widened" in refusal


# ── SUBAGENT-06 / SUBAGENT-10 WP-7: usage attribution through a real pool ─────


class _UsageByTaskTransport:
    """Answers each worker once, with token usage chosen by its task text."""

    def __init__(self, usage_by_task: dict[str, tuple[int, int]], model: str = "mock-model"):
        self._usage_by_task = usage_by_task
        self._model = model

    async def complete(self, messages: list[object], **kwargs: object) -> object:
        from lauren_ai._transport import Completion, TokenUsage

        task = next(
            str(message.get("content"))
            for message in messages
            if isinstance(message, dict) and message.get("role") == "user"
        )
        input_tokens, output_tokens = self._usage_by_task[task]
        return Completion(
            id=f"final-{task}",
            model=self._model,
            content=f"answer for {task}",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens),
        )


def _ledger_pool(
    usage_by_task: dict[str, tuple[int, int]],
    ledger: object,
    *,
    model: str = "mock-model",
    **kwargs: object,
) -> SubagentPool:
    from lauren_ai._agents._runner import AgentRunnerBase

    return SubagentPool(
        [SubagentTask(task, "researcher", task) for task in usage_by_task],
        parent_runner=AgentRunnerBase(transport=_UsageByTaskTransport(usage_by_task, model)),
        parent_model=model,
        tool_surface=ToolSurface(0, tuple([])),
        registry=DEFAULT_REGISTRY,
        usage_ledger=ledger,
        parent_run_id="turn-1",
        **kwargs,
    )


@pytest.mark.asyncio
async def test_each_worker_reports_its_own_spend_and_the_pool_reports_the_total() -> None:
    from agenthicc.runners.usage_ledger import UsageLedger

    ledger = UsageLedger("session")
    pool = _ledger_pool({"cheap": (100, 10), "expensive": (5_000, 900)}, ledger)

    result = await pool.run()

    by_task = {task_id: worker.usage for task_id, worker in pool._results.items()}
    assert by_task["cheap"].total_tokens == 110
    assert by_task["expensive"].total_tokens == 5_900
    assert result.usage.total_tokens == 6_010
    assert result.usage.calls == 2
    # Tokens are counted (from the ledger) but never limited: no token budget.
    assert not hasattr(pool, "_max_tokens")


@pytest.mark.asyncio
async def test_two_pools_in_one_parent_run_are_accounted_separately() -> None:
    from agenthicc.runners.usage_ledger import UsageLedger

    ledger = UsageLedger("session")
    first = await _ledger_pool({"a": (10, 1)}, ledger).run()
    second = await _ledger_pool({"a": (20, 2)}, ledger).run()

    assert first.usage.total_tokens == 11
    assert second.usage.total_tokens == 22
    assert ledger.snapshot().input_tokens == 30
    run_ids = {record.run_id for record in ledger.records()}
    assert len(run_ids) == 2
    assert all(":subagent:a" in run_id for run_id in run_ids)


@pytest.mark.asyncio
async def test_a_type_declared_policy_narrows_the_first_attempt() -> None:
    """A type declared read-only cannot write, even under a Yolo parent.

    The first attempt used to be built without the type's own policy, so the
    narrowing only took effect on a retry (SUBAGENT-05 narrow-only invariant).
    """
    from lauren_ai._agents._runner import AgentRunnerBase
    from lauren_ai._tools import tool
    from lauren_ai._transport import Completion, TokenUsage
    from lauren_ai._transport._mock import MockTransport

    from agenthicc.subagents.policy import SubagentExecutionPolicy
    from agenthicc.tools.capabilities import tool_write

    executed: list[str] = []

    @tool_write
    @tool()
    async def write_note(path: str, content: str) -> dict[str, object]:
        """Write a note."""
        executed.append(path)
        return {"ok": True}

    transport = MockTransport()
    transport.queue_tool_use("write_note", {"path": "n.md", "content": "x"}, tool_use_id="w-1")
    transport.queue_response(
        Completion(
            id="final",
            model="mock-model",
            content="done",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=1, output_tokens=1),
        )
    )
    app_state = AppState.create()
    app_state.active_mode.set(build_default_registry().get("Yolo"))
    read_only = SubagentExecutionPolicy(
        mode_name="Plan",
        badge="",
        color="",
        description="",
        system_prompt_suffix="",
        blocked_capabilities=frozenset({"write"}),
        approval_required=frozenset(),
        visible_tool_names=frozenset(),
    )
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="reader",
            allowed_tools=frozenset({"write_note"}),
            system_prompt="Read only.",
            policy=read_only,
        )
    )
    pool = SubagentPool(
        [SubagentTask("task-0", "reader", "try to write")],
        parent_runner=AgentRunnerBase(transport=transport),
        parent_model="mock-model",
        tool_surface=ToolSurface(0, tuple([write_note])),
        app_state=app_state,
        registry=registry,
    )

    await pool.run()

    assert executed == []
    worker = pool._workers["task-0"]
    assert worker._policy is not None and "write" in worker._policy.blocked_capabilities


# ── SUBAGENT-09: the event contract ─────────────────────────────────────────


def _fake_worker_class(results: dict[str, SubagentResult]) -> type:
    class FakeWorker:
        def __init__(self, task: SubagentTask, spec: object, index: int, **kwargs: object) -> None:
            self._task = task
            self.label = f"{task.agent_type} #{index}"

        async def run(self) -> SubagentResult:
            return results[self._task.task_id]

    return FakeWorker


@pytest.mark.asyncio
async def test_every_subagent_record_carries_the_contract_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criteria 1, 3 and 4: one record shape, versioned and correlated, in every sink."""
    import agenthicc.subagents.pool as pool_module
    from agenthicc.subagents.events import SUBAGENT_EVENT_SCHEMA_VERSION, SubagentEventKind

    results = {
        "ok": SubagentResult("ok", "explorer", "explorer #1", True, "found it"),
        "bad": SubagentResult("bad", "explorer", "explorer #2", False, "", "broke"),
    }
    monkeypatch.setattr(pool_module, "SubagentWorker", _fake_worker_class(results))
    pool, kernel_events, scroll_events = _capture_pool(
        [SubagentTask("ok", "explorer", "a"), SubagentTask("bad", "explorer", "b")]
    )
    pool._conversation_id = "conv-1"
    pool._parent_run_id = "turn-1"

    await pool.run()

    kinds = {kind.value for kind in SubagentEventKind}
    records = [event.to_dict() for event in kernel_events]  # type: ignore[attr-defined]
    assert records and all(record["schema_version"] == 1 for record in records)
    payloads = [record["payload"] for record in records] + [
        event.payload  # type: ignore[attr-defined]
        for event in scroll_events
        if event.kind.startswith("subagent_")  # type: ignore[attr-defined]
    ]
    for payload in payloads:
        assert isinstance(payload, dict)
        assert payload["schema_version"] == SUBAGENT_EVENT_SCHEMA_VERSION
        assert payload["event"] in kinds
        assert payload["pool_id"] == pool.pool_id
        assert payload["session_id"] == "conv-1"
        assert isinstance(payload["event_id"], str) and payload["event_id"]
        assert isinstance(payload["at"], float)
    worker_scoped = [
        payload
        for payload in payloads
        if isinstance(payload, dict) and payload["event"] not in {"pool_opened", "pool_finished"}
    ]
    assert worker_scoped
    for payload in worker_scoped:
        assert payload["worker_id"] in {"ok", "bad"}
        assert payload["attempt"] == 1
        assert payload["run_id"] == f"turn-1:{pool.pool_id}:subagent:{payload['worker_id']}"
    started = _scroll(scroll_events, "subagent_pool_started")[0]
    assert [worker["worker_id"] for worker in started["workers"]] == ["ok", "bad"]  # type: ignore[index]


@pytest.mark.asyncio
async def test_pool_opened_carries_no_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SUBAGENT-31: no worker has a limit, so the opening event reports none."""
    import agenthicc.subagents.pool as pool_module

    results = {
        "w": SubagentResult("w", "implementer", "implementer #1", True, "ok"),
        "r": SubagentResult("r", "explorer", "explorer #1", True, "ok"),
    }
    monkeypatch.setattr(pool_module, "SubagentWorker", _fake_worker_class(results))
    pool, kernel_events, scroll_events = _capture_pool(
        [SubagentTask("w", "implementer", "a"), SubagentTask("r", "explorer", "b")]
    )

    await pool.run()

    started = _scroll(scroll_events, "subagent_pool_started")[0]
    assert "timeout_s" not in started
    assert all("timeout_s" not in w for w in started["workers"])  # type: ignore[attr-defined]
    assert all(
        "timeout_s" not in w for w in _kernel(kernel_events, "SubagentPoolStarted")[0]["workers"]
    )  # type: ignore[attr-defined]


def test_an_event_without_a_version_argument_stays_valid() -> None:
    """Criterion 3: the version is declared once and defaults for other producers."""
    from agenthicc.kernel import Event
    from agenthicc.kernel.events import EVENT_SCHEMA_VERSIONS

    assert Event.create("SubagentStarted", {}).to_dict()["schema_version"] == 1
    assert Event.create("WorkflowPhaseStarted", {}).schema_version == 1
    assert Event.create("WorkflowPhaseStarted", {}, schema_version=3).schema_version == 3
    assert set(EVENT_SCHEMA_VERSIONS) == {
        "SubagentCompleted",
        "SubagentFailed",
        "SubagentHookDecided",
        "SubagentPoolCompleted",
        "SubagentPoolStarted",
        "SubagentStarted",
    }
    stored = Event.create("SubagentStarted", {"pool_id": "p"}).to_dict()
    assert Event.from_dict(stored) == Event.from_dict(stored)
    legacy = {key: value for key, value in stored.items() if key != "schema_version"}
    assert Event.from_dict(legacy).schema_version == 1
    with pytest.raises(ValueError, match="schema_version"):
        Event.from_dict({**stored, "schema_version": 0})


@pytest.mark.asyncio
async def test_success_and_failure_differ_only_in_kind_and_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 6: subagent_worker_done and subagent_worker_failed are distinct kinds."""
    import agenthicc.subagents.pool as pool_module

    payloads: dict[bool, dict[str, object]] = {}
    for ok in (True, False):
        result = SubagentResult("w", "explorer", "explorer #1", ok, "same text", "")
        monkeypatch.setattr(pool_module, "SubagentWorker", _fake_worker_class({"w": result}))
        pool, _kernel_events, scroll_events = _capture_pool([SubagentTask("w", "explorer", "a")])
        await pool.run()
        kind = "subagent_worker_done" if ok else "subagent_worker_failed"
        assert (
            _scroll(scroll_events, "subagent_worker_done" if not ok else "subagent_worker_failed")
            == []
        )
        payloads[ok] = _scroll(scroll_events, kind)[0]

    identity = {"event_id", "at", "pool_id", "duration_ms"}
    done = {key: value for key, value in payloads[True].items() if key not in identity}
    failed = {key: value for key, value in payloads[False].items() if key not in identity}
    differing = {key for key in done.keys() | failed.keys() if done.get(key) != failed.get(key)}
    assert differing == {"event", "ok"}
    assert (done["event"], failed["event"]) == ("worker_finished", "worker_failed")


@pytest.mark.asyncio
async def test_a_worker_secret_is_masked_in_the_panel_activity_too(tmp_path: Path) -> None:
    """Criterion 8: the fourth sink, the panel row, masks the same value."""
    from lauren_ai._transport import Completion, TokenUsage
    from lauren_ai._transport._mock import MockTransport

    transport = MockTransport()
    transport.queue_response(
        Completion(
            id="final",
            model="mock-model",
            content=f"The key is {_WORKER_SECRET}.",
            tool_calls=[],
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=5, output_tokens=5),
        )
    )
    pool, kernel_events, _scroll_events = _capture_pool(
        [SubagentTask("task-0", "explorer", "look")], transport=transport
    )

    await pool.run()

    activity = pool.state.workers[0].activity
    assert _WORKER_SECRET not in activity and "<redacted>" in activity
    assert activity == str(_kernel(kernel_events, "SubagentCompleted")[0]["text"]).splitlines()[0]


def test_pool_diagnostics_report_elapsed_time_and_success_rates_with_no_time_limit() -> None:
    """Criterion 11: derived counters from existing fields, no new meter and no limit."""
    from agenthicc.subagents.pool import SubagentPoolState, WorkerState

    now = 1_000.0
    state = SubagentPoolState(
        "pool",
        3,
        workers=(
            WorkerState("a #1", "explorer", "running", "a", started_at=now - 5_000),
            WorkerState("b #1", "explorer", "waiting", "b", started_at=now - 10),
            WorkerState("d #1", "tester", "done", "d", started_at=now - 50, finished_at=now - 40),
        ),
        started_at=now - 6_000,
    )

    diagnostics = state.diagnostics(now)
    assert diagnostics["wall_clock_s"] == 6_000.0
    assert diagnostics["success_rate_by_type"] == {"tester": 1.0}
    assert set(diagnostics) == {
        "wall_clock_s",
        "success_rate_by_type",
        "transcript_write_failures",
        "workers",
    }
    workers = diagnostics["workers"]
    assert isinstance(workers, dict)
    # A worker that has run for 5,000 s is just a worker that is still working.
    assert workers["a"] == {"elapsed_s": 5_000.0}
    assert workers["d"] == {"elapsed_s": 10.0}


@pytest.mark.asyncio
async def test_the_pool_snapshot_and_completion_report_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 11: the counters appear on the pool's completion record."""
    import agenthicc.subagents.pool as pool_module

    result = SubagentResult("w", "explorer", "explorer #1", True, "ok")
    monkeypatch.setattr(pool_module, "SubagentWorker", _fake_worker_class({"w": result}))
    pool, kernel_events, scroll_events = _capture_pool([SubagentTask("w", "explorer", "a")])
    await pool.run()

    assert "stuck_workers" not in _kernel(kernel_events, "SubagentPoolCompleted")[0]
    assert _scroll(scroll_events, "subagent_pool_done")[0]["transcript_write_failures"] == 0
    assert pool.state.started_at is not None
