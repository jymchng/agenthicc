"""SUBAGENT-30: a task may run its worker on another saved provider profile.

The route is opt-in per profile (``subagents.provider_profiles``), goes through
the saved profile and its credential check, obeys the session's Safe/Plan/Yolo
ceiling, and never lets a credential reach a task, a prompt, a tool result, an
event or a resume fingerprint.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import agenthicc.subagents.pool as pool_module
from agenthicc.config import (
    AgenthiccConfig,
    ProviderProfile,
    SubagentSettings,
    _dict_to_config,
)
from agenthicc.subagents.pool import (
    AggregatedResult,
    SubagentAdmissionError,
    SubagentPool,
    SubagentResult,
    SubagentTask,
    SubagentWorker,
)
from agenthicc.subagents.providers import ProviderRefusal, ProviderRoute, ProviderRouter
from agenthicc.subagents.tool import (
    SubagentToolSelection,
    _tasks_fingerprint,
    make_spawn_subagents_tool,
)
from agenthicc.subagents.types import DEFAULT_REGISTRY
from agenthicc.tools.approval import ApprovalRequest, ApprovalResponse
from agenthicc.tools.surface import ToolSurface
from agenthicc.tui.conversation_store import AppState
from agenthicc.tui.runtime.mode_manager import build_default_registry

pytestmark = pytest.mark.unit

SECRET = "sk-SECRET-SENTINEL-0123456789"


def _config(**profiles: dict[str, object]) -> AgenthiccConfig:
    cfg = AgenthiccConfig()
    cfg.execution.provider = "anthropic"
    cfg.execution.model = "session-model"
    cfg.providers = {
        name: ProviderProfile.from_mapping(name, raw) for name, raw in profiles.items()
    }
    return cfg


def _router(cfg: AgenthiccConfig | None = None, *allowed: str) -> ProviderRouter:
    cfg = cfg or _config(
        cheap={
            "provider": "openai",
            "model": "gpt-cheap",
            "api_key": SECRET,
            "temperature": 0.2,
            "request_options": {"extra_headers": {"x-route": "cheap"}},
        }
    )
    return ProviderRouter(cfg, allowed or ("cheap",), conversation_id="conv", environ={})


# ── configuration ─────────────────────────────────────────────────────────────


def test_provider_profiles_load_and_must_name_saved_profiles() -> None:
    cfg = _dict_to_config(
        {
            "providers": {"cheap": {"provider": "openai", "api_key": "k"}},
            "subagents": {"provider_profiles": ["cheap"]},
        }
    )
    assert cfg.subagents.provider_profiles == ("cheap",)
    assert _dict_to_config({}).subagents.provider_profiles == ()

    with pytest.raises(ValueError, match="names 'ghost', which is not a"):
        _dict_to_config({"subagents": {"provider_profiles": ["ghost"]}})
    with pytest.raises(ValueError, match="list of provider profile names"):
        _dict_to_config({"subagents": {"provider_profiles": "cheap"}})
    with pytest.raises(ValueError, match="unique"):
        SubagentSettings(provider_profiles=("a", "a"))
    assert cfg.redacted_dict()["subagents"]["provider_profiles"] == ["cheap"]  # type: ignore[index]


# ── the router ────────────────────────────────────────────────────────────────


def test_a_listed_saved_profile_routes_with_its_own_provider_and_model() -> None:
    route = _router().route("cheap")

    assert isinstance(route, ProviderRoute)
    assert (route.profile, route.provider, route.model) == ("cheap", "openai", "gpt-cheap")
    assert SECRET not in repr(route)
    options = route.provider_options()
    assert options["temperature"] == 0.2
    assert _router().route("cheap") is not None


@pytest.mark.parametrize(
    ("name", "code"),
    [("other", "provider_not_allowed")],
)
def test_a_profile_the_operator_did_not_list_is_refused(name: str, code: str) -> None:
    refusal = _router().route(name)

    assert isinstance(refusal, ProviderRefusal)
    assert refusal.code == code
    assert "subagents.provider_profiles" in refusal.message


def test_a_listed_name_that_is_not_saved_is_unknown() -> None:
    refusal = ProviderRouter(_config(), ("ghost",), conversation_id="c", environ={}).route("ghost")

    assert isinstance(refusal, ProviderRefusal) and refusal.code == "provider_unknown"


def test_a_profile_without_a_credential_names_the_variable_and_never_a_value() -> None:
    cfg = _config(keyless={"provider": "openai", "model": "gpt-x"})

    refusal = ProviderRouter(cfg, ("keyless",), conversation_id="c", environ={}).route("keyless")

    assert isinstance(refusal, ProviderRefusal)
    assert refusal.code == "provider_credentials_missing"
    assert "OPENAI_API_KEY" in refusal.message
    ok = ProviderRouter(
        cfg, ("keyless",), conversation_id="c", environ={"OPENAI_API_KEY": SECRET}
    ).route("keyless")
    assert isinstance(ok, ProviderRoute)
    assert SECRET not in repr(ok)


def test_a_profile_that_cannot_run_tools_is_unusable() -> None:
    cfg = _config(
        plain={"provider": "openai", "api_key": "k", "capabilities": {"tools": False}},
    )

    refusal = ProviderRouter(cfg, ("plain",), conversation_id="c", environ={}).route("plain")

    assert isinstance(refusal, ProviderRefusal) and refusal.code == "provider_unusable"


def test_the_transport_is_built_once_per_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    import lauren_ai._module as module

    built: list[object] = []

    def fake_build(config: object) -> object:
        built.append(config)
        return SimpleNamespace(name="transport")

    monkeypatch.setattr(module, "_build_transport", fake_build)
    router = _router()
    route = router.route("cheap")
    assert isinstance(route, ProviderRoute)

    first = router.transport(route)
    second = router.transport(route)

    assert first is second and len(built) == 1
    assert getattr(built[0], "provider", "") == "openai"


# ── the tool ──────────────────────────────────────────────────────────────────


class _Runner:
    _transport = None


class _Approvals:
    def __init__(self, allow: bool) -> None:
        self.allow = allow
        self.requests: list[ApprovalRequest] = []

    async def request_approval(self, req: ApprovalRequest) -> ApprovalResponse:
        self.requests.append(req)
        return ApprovalResponse(allowed=self.allow)

    def reset_turn_memory(self) -> None:
        return None


def _tool(
    *,
    mode: str | None = None,
    router: ProviderRouter | None = None,
    approvals: object | None = None,
) -> object:
    app_state = None
    if mode is not None:
        app_state = AppState.create()
        app_state.active_mode.set(build_default_registry().get(mode))
    return make_spawn_subagents_tool(
        _Runner(),  # type: ignore[arg-type]
        "session-model",
        SubagentToolSelection(ToolSurface(0, ())),
        provider="anthropic",
        app_state=app_state,
        approval_svc=approvals,  # type: ignore[arg-type]
        provider_router=router,
        subagent_settings=SubagentSettings(allow_call_overrides=True),
    )


def _task_properties(fn: object) -> dict[str, dict[str, object]]:
    schema = fn.__lauren_ai_tool__.parameters["input_schema"]  # type: ignore[attr-defined]
    return schema["properties"]["tasks"]["items"]["properties"]


def test_the_task_schema_offers_provider_only_with_listed_profiles() -> None:
    assert "provider" not in _task_properties(_tool())
    properties = _task_properties(_tool(router=_router()))
    assert properties["provider"]["enum"] == ["cheap"]


async def test_a_provider_without_routing_configured_is_refused_by_name() -> None:
    result = await _tool()(  # type: ignore[operator]
        tasks=[{"type": "explorer", "task": "x", "provider": "cheap"}]
    )

    assert result["ok"] is False
    assert result["error_code"] == "provider_not_allowed"
    assert "tasks[0].provider" in str(result["error"])


async def test_an_unlisted_or_uncredentialed_profile_is_refused_at_the_task() -> None:
    cfg = _config(
        keyless={"provider": "openai", "model": "m"},
        cheap={"provider": "openai", "api_key": SECRET},
    )
    fn = _tool(router=ProviderRouter(cfg, ("cheap", "keyless"), conversation_id="c", environ={}))

    unlisted = await fn(tasks=[{"type": "explorer", "task": "x", "provider": "nope"}])  # type: ignore[operator]
    missing = await fn(tasks=[{"type": "explorer", "task": "x", "provider": "keyless"}])  # type: ignore[operator]

    assert unlisted["error_code"] == "provider_not_allowed"
    assert missing["error_code"] == "provider_credentials_missing"
    assert "OPENAI_API_KEY" in str(missing["error"])
    assert SECRET not in str(unlisted) + str(missing)


async def _spawn_capturing(
    fn: object, monkeypatch: pytest.MonkeyPatch, **kwargs: object
) -> tuple[dict[str, object], list[SubagentTask], list[dict[str, object]]]:
    tasks: list[SubagentTask] = []
    options: list[dict[str, object]] = []
    original = SubagentPool.__init__

    def capture(pool: SubagentPool, *args: object, **kw: object) -> None:
        captured = kw["tasks"]
        assert isinstance(captured, list)
        tasks.extend(captured)
        options.append(dict(kw))
        original(pool, *args, **kw)

    async def run(self: SubagentPool, **_: object) -> AggregatedResult:
        return AggregatedResult("p", len(tasks), len(tasks), 0, "ok", ())

    monkeypatch.setattr(SubagentPool, "__init__", capture)
    monkeypatch.setattr(SubagentPool, "run", run)
    return await fn(**kwargs), tasks, options  # type: ignore[operator]


async def test_yolo_sends_work_to_the_listed_profile_without_asking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approvals = _Approvals(True)
    result, tasks, _ = await _spawn_capturing(
        _tool(mode="Yolo", router=_router(), approvals=approvals),
        monkeypatch,
        tasks=[
            {"type": "explorer", "task": "a", "provider": "cheap", "effort": "low"},
            {"type": "explorer", "task": "b"},
        ],
        model="session-model",
    )

    assert result["ok"] is True, result
    assert [(t.provider, t.model, t.effort) for t in tasks] == [
        ("cheap", None, "low"),  # the call-wide model names a session-provider model
        (None, "session-model", None),
    ]
    assert approvals.requests == []


async def test_plan_mode_blocks_routing_to_another_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, tasks, _ = await _spawn_capturing(
        _tool(mode="Plan", router=_router()),
        monkeypatch,
        tasks=[{"type": "explorer", "task": "a", "provider": "cheap"}],
    )

    assert result["error_code"] == "provider_blocked_by_mode"
    assert "Plan mode" in str(result["error"])
    assert result["ok"] is False
    assert tasks == []  # no pool was built


async def test_safe_mode_asks_once_for_the_profiles_and_honours_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    approvals = _Approvals(True)
    allowed, tasks, _ = await _spawn_capturing(
        _tool(mode="Safe", router=_router(), approvals=approvals),
        monkeypatch,
        tasks=[
            {"type": "explorer", "task": "a", "provider": "cheap"},
            {"type": "explorer", "task": "b", "provider": "cheap"},
        ],
    )

    assert allowed["ok"] is True
    assert len(approvals.requests) == 1
    request = approvals.requests[0]
    assert request.tool_input == {"provider_profiles": ["cheap"]}
    assert request.capabilities == frozenset({"network"})
    assert SECRET not in repr(request)

    denied_approvals = _Approvals(False)
    denied, _, _ = await _spawn_capturing(
        _tool(mode="Safe", router=_router(), approvals=denied_approvals),
        monkeypatch,
        tasks=[{"type": "explorer", "task": "a", "provider": "cheap"}],
    )
    assert denied["error_code"] == "provider_not_approved"

    no_channel, _, _ = await _spawn_capturing(
        _tool(mode="Safe", router=_router()),
        monkeypatch,
        tasks=[{"type": "explorer", "task": "a", "provider": "cheap"}],
    )
    assert no_channel["error_code"] == "provider_not_approved"


async def test_a_call_without_a_provider_task_never_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    approvals = _Approvals(False)
    result, _, _ = await _spawn_capturing(
        _tool(mode="Safe", router=_router(), approvals=approvals),
        monkeypatch,
        tasks=[{"type": "explorer", "task": "a"}],
    )

    assert result["ok"] is True and approvals.requests == []


async def test_no_credential_reaches_the_tool_result_the_tasks_or_the_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, tasks, options = await _spawn_capturing(
        _tool(mode="Yolo", router=_router()),
        monkeypatch,
        tasks=[{"type": "explorer", "task": "a", "provider": "cheap"}],
    )

    assert SECRET not in repr(result)
    assert SECRET not in repr(tasks)
    assert SECRET not in str(options[0]["task_fingerprint"])
    fingerprint = _tasks_fingerprint(tasks)
    assert SECRET not in fingerprint
    plain = _tasks_fingerprint([SubagentTask(tasks[0].task_id, "explorer", "a")])
    assert fingerprint != plain  # the profile is part of what a cached result depends on


# ── the worker ────────────────────────────────────────────────────────────────


def _worker(
    task: SubagentTask,
    router: ProviderRouter | None,
    *,
    default_effort: str = "high",
    allowed: frozenset[str] | None = None,
) -> SubagentWorker:
    spec = DEFAULT_REGISTRY.get("explorer")
    assert spec is not None
    return SubagentWorker(
        task=task,
        spec=spec,
        index=1,
        parent_runner=SimpleNamespace(_transport="session-transport"),
        parent_model="session-model",
        tool_surface=ToolSurface(0, ()),
        provider="anthropic",
        default_model="session-default",
        default_effort=default_effort,
        provider_options={"temperature": 1.0, "request_options": None},
        allowed_models=allowed,
        provider_router=router,
    )


def test_a_routed_worker_uses_the_profiles_provider_model_and_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = _router()
    transport = SimpleNamespace(name="cheap-transport")
    monkeypatch.setattr(router, "transport", lambda route: transport)

    routed = _worker(SubagentTask("a", "explorer", "x", provider="cheap"), router)
    plain = _worker(SubagentTask("b", "explorer", "x"), router)

    assert routed._provider == "openai"
    assert routed._model_id == "gpt-cheap"  # not the session default or the parent's model
    assert routed._provider_options["temperature"] == 0.2  # the profile's, not the session's
    assert routed._transport() is transport
    assert routed._effective_effort == ""  # the operator's effort is for the session provider
    assert routed._has_effort_override is False
    assert plain._provider == "anthropic"
    assert plain._model_id == "session-default"
    assert plain._transport() == "session-transport"
    assert plain._effective_effort == "high"


def test_a_routed_task_may_pick_its_model_and_effort() -> None:
    router = _router()

    worker = _worker(
        SubagentTask("a", "explorer", "x", provider="cheap", model="gpt-better", effort="low"),
        router,
    )

    assert (worker._model_id, worker._effective_effort) == ("gpt-better", "low")
    assert worker._has_effort_override is True


def test_a_routed_models_allow_list_check_uses_the_profiles_provider() -> None:
    router = _router()
    task = SubagentTask("a", "explorer", "x", provider="cheap", model="gpt-better")

    assert _worker(task, router, allowed=frozenset({"openai/gpt-better"}))._model_error == ""
    assert _worker(task, router, allowed=frozenset({"anthropic/gpt-better"}))._model_error != ""


async def test_a_routed_worker_has_no_nested_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _worker(SubagentTask("a", "explorer", "x", provider="cheap"), _router())
    worker._max_depth = 3

    assert worker._nested_spawn_tools(()) == ()


async def test_a_worker_whose_route_cannot_start_fails_by_name_and_runs_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = _router()

    def broken(route: object) -> object:
        raise RuntimeError(f"cannot connect with {SECRET}")

    monkeypatch.setattr(router, "transport", broken)
    result = await _worker(SubagentTask("a", "explorer", "x", provider="cheap"), router).run()

    assert result.ok is False
    assert result.error_code == "provider_unavailable"
    assert result.not_started is True
    assert SECRET not in result.error  # only the exception type is reported


async def test_a_worker_naming_a_profile_without_a_router_fails_by_name() -> None:
    result = await _worker(SubagentTask("a", "explorer", "x", provider="cheap"), None).run()

    assert result.error_code == "provider_not_allowed"


def test_the_pool_refuses_a_provider_task_without_a_router() -> None:
    with pytest.raises(SubagentAdmissionError, match="provider_not_allowed"):
        SubagentPool(
            [SubagentTask("a", "explorer", "x", provider="cheap")],
            parent_runner=_Runner(),  # type: ignore[arg-type]
            parent_model="m",
            tool_surface=ToolSurface(0, ()),
        )


async def test_the_started_event_names_the_profile_and_the_resolved_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenthicc.kernel import Event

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

    monkeypatch.setattr(pool_module, "SubagentWorker", _Worker)
    pool = SubagentPool(
        [
            SubagentTask("a", "explorer", "x", provider="cheap", effort="low"),
            SubagentTask("b", "explorer", "y"),
        ],
        parent_runner=_Runner(),  # type: ignore[arg-type]
        parent_model="session-model",
        tool_surface=ToolSurface(0, ()),
        processor=SimpleNamespace(emit=emit, drain=drain),  # type: ignore[arg-type]
        provider_router=_router(),
    )

    await pool.run()

    started = {
        event.payload["worker_id"]: event.payload
        for event in emitted
        if event.event_type == "SubagentStarted"
    }
    assert (started["a"]["provider"], started["a"]["model"], started["a"]["effort"]) == (
        "cheap",
        "gpt-cheap",
        "low",
    )
    assert "provider" not in started["b"]
    assert SECRET not in repr([event.payload for event in emitted])
