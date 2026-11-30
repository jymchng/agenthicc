"""SUBAGENT-28: a task names its own model and effort.

Only ``model`` and ``effort`` are per-task options (the owner's decision on
issue #61). Each follows the call-wide rules: it needs the operator's
``subagents.allow_call_overrides``, must be an identifier on the session
provider that passes ``subagents.allowed_models``, and overrides the call-wide
value for that task alone.
"""

from __future__ import annotations

import pytest

from agenthicc.config import SubagentSettings
from agenthicc.subagents.pool import AggregatedResult, SubagentPool, SubagentTask, SubagentWorker
from agenthicc.subagents.tool import (
    SubagentToolSelection,
    _tasks_fingerprint,
    make_spawn_subagents_tool,
)
from agenthicc.subagents.types import DEFAULT_REGISTRY
from agenthicc.tools.surface import ToolSurface

pytestmark = pytest.mark.unit


class _Runner:
    _transport = None


def _tool(*, enabled: bool = True, allowed: frozenset[str] | None = None) -> object:
    return make_spawn_subagents_tool(
        _Runner(),  # type: ignore[arg-type]
        "parent-model",
        SubagentToolSelection(ToolSurface(0, ())),
        provider="anthropic",
        subagent_settings=SubagentSettings(allow_call_overrides=enabled),
        allowed_models=allowed,
    )


def _item_properties(fn: object) -> tuple[dict[str, dict[str, object]], list[str]]:
    schema = fn.__lauren_ai_tool__.parameters["input_schema"]  # type: ignore[attr-defined]
    items = schema["properties"]["tasks"]["items"]
    return items["properties"], items["required"]


def test_task_schema_offers_model_and_effort_only_when_the_operator_enables_them() -> None:
    disabled, _ = _item_properties(_tool(enabled=False))
    assert "model" not in disabled and "effort" not in disabled

    enabled, required = _item_properties(_tool(enabled=True))
    assert "model" in enabled and "effort" in enabled
    assert "model" not in required and "effort" not in required
    assert "none" in enabled["effort"]["enum"]  # type: ignore[operator]
    # Nothing else is a per-task option: no timeout, turn limit or budget (issue #61).
    assert not {"timeout_s", "max_turns", "token_budget", "isolation", "cwd"} & set(enabled)


async def _spawn(fn: object, **kwargs: object) -> tuple[dict[str, object], list[SubagentTask]]:
    captured: list[SubagentTask] = []
    original = SubagentPool.__init__

    def capture(pool: SubagentPool, *args: object, **kw: object) -> None:
        tasks = kw["tasks"]
        assert isinstance(tasks, list)
        captured.extend(tasks)
        original(pool, *args, **kw)

    fake = AggregatedResult("p", 1, 1, 0, "ok", ())
    mp = pytest.MonkeyPatch()
    try:
        mp.setattr(SubagentPool, "__init__", capture)

        async def run(self: SubagentPool, **_: object) -> AggregatedResult:
            return fake

        mp.setattr(SubagentPool, "run", run)
        result = await fn(**kwargs)  # type: ignore[operator]
    finally:
        mp.undo()
    return result, captured


async def test_each_task_carries_its_own_model_and_effort_over_the_call_wide_value() -> None:
    result, tasks = await _spawn(
        _tool(allowed=frozenset({"anthropic/cheap", "anthropic/strong", "anthropic/default"})),
        tasks=[
            {"type": "explorer", "task": "search", "model": "cheap", "effort": "low"},
            {"type": "planner", "task": "build", "model": "anthropic/strong"},
            {"type": "reviewer", "task": "review"},
        ],
        model="default",
        effort="medium",
    )

    assert result["ok"] is True, result
    assert [(task.model, task.effort) for task in tasks] == [
        ("cheap", "low"),
        ("strong", "medium"),
        ("default", "medium"),
    ]


async def test_tasks_without_any_option_keep_the_role_and_operator_choice() -> None:
    result, tasks = await _spawn(_tool(), tasks=[{"type": "explorer", "task": "search"}])

    assert result["ok"] is True
    assert [(task.model, task.effort) for task in tasks] == [(None, None)]


@pytest.mark.parametrize(
    ("task", "fragment"),
    [
        ({"model": "bad model!"}, "tasks[1].model: model must be a model identifier"),
        ({"model": "openai/gpt"}, "tasks[1].model: model provider 'openai' does not match"),
        ({"model": "unlisted"}, "tasks[1].model: model 'unlisted' is not in"),
        ({"effort": "turbo"}, "tasks[1].effort: effort must be one of"),
        ({"model": 7}, "tasks[1].model must be a string"),
    ],
)
async def test_an_invalid_task_option_is_refused_naming_the_task_and_field(
    task: dict[str, object], fragment: str
) -> None:
    fn = _tool(allowed=frozenset({"anthropic/cheap"}))
    result = await fn(  # type: ignore[operator]
        tasks=[{"type": "explorer", "task": "ok"}, {"type": "explorer", "task": "bad", **task}]
    )

    assert result["ok"] is False
    assert fragment in str(result["error"])


async def test_a_task_option_is_refused_unless_the_operator_enabled_overrides() -> None:
    result = await _tool(enabled=False)(  # type: ignore[operator]
        tasks=[{"type": "explorer", "task": "search", "model": "cheap"}]
    )

    assert result["ok"] is False
    assert "tasks[0].model" in str(result["error"])
    assert "allow_call_overrides" in str(result["error"])


def test_the_resume_fingerprint_tells_two_task_routings_apart() -> None:
    def fingerprint(model: str | None, effort: str | None) -> str:
        return _tasks_fingerprint(
            [SubagentTask("task-0", "explorer", "search", model=model, effort=effort)]
        )

    assert fingerprint("cheap", None) != fingerprint("strong", None)
    assert fingerprint(None, "low") != fingerprint(None, "high")
    assert fingerprint("cheap", "low") == fingerprint("cheap", "low")


def test_a_worker_resolves_its_task_model_and_effort_before_the_role_and_parent() -> None:
    spec = DEFAULT_REGISTRY.get("explorer")
    assert spec is not None

    def worker(task: SubagentTask, **kw: object) -> SubagentWorker:
        return SubagentWorker(
            task=task,
            spec=spec,
            index=1,
            parent_runner=_Runner(),  # type: ignore[arg-type]
            parent_model="parent-model",
            tool_surface=ToolSurface(0, ()),
            provider="anthropic",
            **kw,  # type: ignore[arg-type]
        )

    plain = worker(SubagentTask("a", "explorer", "x"))
    own = worker(SubagentTask("b", "explorer", "x", model="task-model", effort="high"))

    assert plain._model_id == "parent-model" and plain._effective_effort == ""
    assert own._model_id == "task-model" and own._effective_effort == "high"
    assert own._has_effort_override is True


async def test_a_task_model_outside_the_pool_allow_list_fails_that_worker_by_name() -> None:
    spec = DEFAULT_REGISTRY.get("explorer")
    assert spec is not None
    worker = SubagentWorker(
        task=SubagentTask("a", "explorer", "x", model="not-allowed"),
        spec=spec,
        index=1,
        parent_runner=_Runner(),  # type: ignore[arg-type]
        parent_model="parent-model",
        tool_surface=ToolSurface(0, ()),
        provider="anthropic",
        allowed_models=frozenset({"anthropic/permitted"}),
    )

    result = await worker.run()

    assert result.ok is False
    assert result.error == "model 'not-allowed' is not allowed by subagents.allowed_models"


async def test_the_worker_started_event_reports_the_model_and_effort_the_runtime_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agenthicc.subagents.pool as pool_module
    from agenthicc.kernel import Event
    from agenthicc.subagents.pool import SubagentResult

    class _Worker:
        def __init__(self, task: SubagentTask, spec: object, index: int, **_: object) -> None:
            self._task = task
            self.label = f"{task.agent_type} #{index}"

        async def run(self) -> SubagentResult:
            return SubagentResult(self._task.task_id, self._task.agent_type, self.label, True, "ok")

    emitted: list[Event] = []

    async def emit(event: Event) -> None:
        emitted.append(event)

    async def drain() -> None:
        return None

    from types import SimpleNamespace

    monkeypatch.setattr(pool_module, "SubagentWorker", _Worker)
    pool = SubagentPool(
        [
            SubagentTask("a", "explorer", "search", model="cheap", effort="low"),
            SubagentTask("b", "explorer", "search more"),
        ],
        parent_runner=_Runner(),  # type: ignore[arg-type]
        parent_model="parent-model",
        tool_surface=ToolSurface(0, ()),
        processor=SimpleNamespace(emit=emit, drain=drain),  # type: ignore[arg-type]
        registry=DEFAULT_REGISTRY,
    )

    await pool.run()

    started = {
        event.payload["worker_id"]: event.payload
        for event in emitted
        if event.event_type == "SubagentStarted"
    }
    assert (started["a"]["model"], started["a"]["effort"]) == ("cheap", "low")
    assert (started["b"]["model"], started["b"]["effort"]) == ("parent-model", "")
