"""PRD-267: ``[execution] effort`` and what reaches the provider on a top-level turn."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._signals import SignalBus
from lauren_ai._transport import Completion, RequestOptions, TokenUsage
from lauren_ai._transport._mock import MockTransport

from agenthicc.agents.definitions import AgentSpec
from agenthicc.config import (
    AgenthiccConfig,
    ExecutionSettings,
    RequestOptionSettings,
    build_llm_config,
    load_config,
    request_options_with_effort,
    request_options_without_effort,
    transport_provider,
)
from agenthicc.kernel import AppState, EventProcessor, SecurityPolicy, SystemSettings
from agenthicc.runners.agent_turn import _run_agent_turn
from agenthicc.subagents.pool import _worker_effort
from agenthicc.tui.conversation_store import AppState as TUIAppState

pytestmark = pytest.mark.unit


# ── configuration ─────────────────────────────────────────────────────────────


def _load(tmp_path: Path, body: str, **kwargs: object) -> AgenthiccConfig:
    toml = tmp_path / "agenthicc.toml"
    toml.write_text(body, encoding="utf-8")
    return load_config(project_path=toml, user_path=tmp_path / "missing.toml", **kwargs)  # type: ignore[arg-type]


def test_prd267_execution_effort_defaults_to_empty(tmp_path: Path) -> None:
    assert _load(tmp_path, "[execution]\nprovider = 'openai'\n").execution.effort == ""
    assert AgenthiccConfig().execution.effort == ""


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("HIGH", "high"),
        (" medium ", "medium"),
        ("max", "max"),
        ("custom:ultra", "custom:ultra"),
        ("custom:Ultra-2", "custom:Ultra-2"),  # a custom string is never casefolded
    ],
)
def test_prd267_execution_effort_loads_and_normalises(
    tmp_path: Path, raw: str, stored: str
) -> None:
    cfg = _load(tmp_path, f'[execution]\neffort = "{raw}"\n')
    assert cfg.execution.effort == stored


@pytest.mark.parametrize("raw", ["bogus", "custom:", "custom:a b", "custom:" + "a" * 65])
def test_prd267_execution_effort_rejects_bad_values_with_one_bounded_line(
    tmp_path: Path, raw: str
) -> None:
    with pytest.raises(ValueError, match=r"^execution\.effort: ") as caught:
        _load(tmp_path, f'[execution]\neffort = "{raw}"\n')
    assert "\n" not in str(caught.value)
    assert len(str(caught.value)) < 200


def test_prd267_set_override_now_takes_effect(tmp_path: Path) -> None:
    """``--set execution.effort=...`` was accepted and silently dropped before PRD-267."""
    cfg = _load(
        tmp_path, "[execution]\nprovider = 'openai'\n", cli_overrides=["execution.effort=max"]
    )
    assert cfg.execution.effort == "max"


def test_prd267_effort_appears_in_the_redacted_view_and_leaves_secrets_redacted() -> None:
    cfg = AgenthiccConfig()
    cfg.execution.effort = "high"
    cfg.execution.request_options = RequestOptionSettings(extra_headers={"x-key": "secret"})
    view = cfg.redacted_dict()["execution"]
    assert isinstance(view, dict)
    assert view["effort"] == "high"
    assert "secret" not in repr(view)


def test_prd267_unknown_key_tolerance_still_holds(tmp_path: Path) -> None:
    """Criterion 15: an older binary loads a config that carries keys it does not know."""
    cfg = _load(tmp_path, "[execution]\nnot_a_real_key = 1\n")
    assert not hasattr(cfg.execution, "not_a_real_key")


# ── the shared transformation ─────────────────────────────────────────────────

#: Every lauren-ai transport label but Anthropic's, and the empty label of a transport
#: that carries no configuration (``MockTransport``): all take the provider key.
_KEY_PROVIDERS = ["openai", "openai_responses", "ollama", "litellm", ""]


class _Labelled:
    """A transport whose configuration names *provider*, as a lauren-ai transport's does."""

    def __init__(self, provider: object) -> None:
        self._config = SimpleNamespace(provider=provider)


@pytest.mark.parametrize("provider", _KEY_PROVIDERS)
def test_prd267_request_options_with_effort_covers_each_input_shape(provider: str) -> None:
    out = request_options_with_effort(None, "high", provider=provider)
    assert isinstance(out, RequestOptions)
    assert out.provider == {"reasoning_effort": "high"}
    assert out.extra_body is None

    plain = RequestOptions(provider={"keep": 1}, extra_body={"b": 2})
    out = request_options_with_effort(plain, "low", provider=provider)
    assert isinstance(out, RequestOptions)
    assert out.provider == {"keep": 1, "reasoning_effort": "low"}
    assert out.extra_body == {"b": 2}
    assert plain.provider == {"keep": 1}  # the input is never mutated

    settings = RequestOptionSettings(provider={"reasoning_effort": "none"}, extra_body={"b": 2})
    out = request_options_with_effort(settings, "max", provider=provider)
    assert isinstance(out, RequestOptions)
    assert out.provider == {"reasoning_effort": "max"}
    assert settings.provider == {"reasoning_effort": "none"}

    sentinel = object()
    assert request_options_with_effort(sentinel, "high", provider=provider) is sentinel


def test_on_anthropic_the_effort_is_an_extra_body_field_and_never_a_provider_key() -> None:
    """The Anthropic SDK call takes no ``reasoning_effort`` keyword; the body does."""
    out = request_options_with_effort(None, "high", provider="anthropic")
    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"reasoning_effort": "high"}
    assert not out.provider

    plain = RequestOptions(
        provider={"keep": 1},
        extra_body={"trace": True},
        extra_headers={"x-a": "b"},
        timeout=7.0,
    )
    out = request_options_with_effort(plain, "Ultra.2", provider="anthropic")
    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"trace": True, "reasoning_effort": "Ultra.2"}
    assert out.provider == {"keep": 1}
    assert (out.extra_headers, out.timeout) == ({"x-a": "b"}, 7.0)
    assert plain.extra_body == {"trace": True}  # the input is never mutated

    settings = RequestOptionSettings(extra_body={"trace": True}, provider={"keep": 1})
    out = request_options_with_effort(settings, "max", provider="anthropic")
    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"trace": True, "reasoning_effort": "max"}
    assert settings.extra_body == {"trace": True}

    sentinel = object()
    assert request_options_with_effort(sentinel, "high", provider="anthropic") is sentinel


def test_on_anthropic_the_effort_replaces_a_configured_body_effort() -> None:
    """The precedence rule: the effort in use wins over ``extra_body.reasoning_effort``."""
    configured = RequestOptions(
        provider={"keep": 1},
        extra_body={"reasoning_effort": "low", "trace": True},
    )

    out = request_options_with_effort(configured, "high", provider="anthropic")

    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"reasoning_effort": "high", "trace": True}
    assert out.provider == {"keep": 1}  # the provider map is not this provider's carrier
    assert configured.extra_body == {"reasoning_effort": "low", "trace": True}


@pytest.mark.parametrize("provider", _KEY_PROVIDERS)
def test_removing_the_effort_takes_only_the_provider_key(provider: str) -> None:
    options = RequestOptions(
        provider={"reasoning_effort": "high", "keep": 1},
        extra_body={"reasoning_effort": "body", "trace": True},
    )

    out = request_options_without_effort(options, provider=provider)

    assert isinstance(out, RequestOptions)
    assert out.provider == {"keep": 1}
    assert out.extra_body == {"reasoning_effort": "body", "trace": True}
    assert request_options_without_effort(None, provider=provider) is None
    settings = RequestOptionSettings(provider={"reasoning_effort": "high"})
    resolved = request_options_without_effort(settings, provider=provider)
    assert isinstance(resolved, RequestOptions) and not resolved.provider


def test_removing_the_effort_on_anthropic_takes_only_the_body_field() -> None:
    options = request_options_with_effort(
        RequestOptions(provider={"keep": 1}, extra_body={"trace": True}),
        "high",
        provider="anthropic",
    )

    out = request_options_without_effort(options, provider="anthropic")

    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"trace": True}
    assert out.provider == {"keep": 1}
    settings = RequestOptionSettings(extra_body={"reasoning_effort": "high"})
    resolved = request_options_without_effort(settings, provider="anthropic")
    assert isinstance(resolved, RequestOptions) and not resolved.extra_body
    assert request_options_without_effort(None, provider="anthropic") is None
    sentinel = object()
    assert request_options_without_effort(sentinel, provider="anthropic") is sentinel


def test_the_provider_label_is_read_from_the_transport_through_every_wrapper() -> None:
    from agenthicc.runners.live_effort import LiveEffortTransport
    from agenthicc.subagents.fork import PrefixRecorder
    from agenthicc.subagents.pool import _UsageNormalisingTransport

    inner = _Labelled("anthropic")
    wrapped = LiveEffortTransport(
        PrefixRecorder(_UsageNormalisingTransport(inner)), baseline=None, effort=lambda: ""
    )

    assert transport_provider(inner) == "anthropic"
    assert transport_provider(wrapped) == "anthropic"
    assert transport_provider(_Labelled("openai_responses")) == "openai_responses"


def test_a_transport_without_a_configuration_has_no_provider_label() -> None:
    assert transport_provider(None) == ""
    assert transport_provider(object()) == ""
    assert transport_provider(MockTransport()) == ""
    assert transport_provider(_Labelled(None)) == ""
    assert transport_provider(MagicMock()) == ""  # an attribute of any name, never a label


def test_the_real_transports_report_the_label_that_selected_them() -> None:
    """``build_llm_config`` then lauren-ai's own builder: the label is the transport class."""
    from lauren_ai._module import _build_transport

    def label(provider: str) -> str:
        execution = ExecutionSettings(provider=provider, model="m", api_key="k")
        return transport_provider(_build_transport(build_llm_config(execution)))

    assert label("anthropic") == "anthropic"
    assert label("openai") == "openai"
    assert label("ollama") == "ollama"


def test_prd267_turn_request_options_is_the_configured_object_when_no_effort() -> None:
    options = RequestOptions(provider={"reasoning_effort": "none"})
    settings = ExecutionSettings(request_options=options)
    for transport in (MockTransport(), _Labelled("anthropic"), _Labelled("openai"), None):
        assert settings.turn_request_options(transport) is options
        assert ExecutionSettings().turn_request_options(transport) is None


@pytest.mark.parametrize(("effort", "wire"), [("xhigh", "xhigh"), ("custom:ultra", "ultra")])
def test_prd267_turn_request_options_sends_exactly_one_provider_key(effort: str, wire: str) -> None:
    for transport in (MockTransport(), _Labelled("openai"), _Labelled("openai_responses"), None):
        out = ExecutionSettings(effort=effort).turn_request_options(transport)
        assert isinstance(out, RequestOptions)
        assert out.provider == {"reasoning_effort": wire}
        assert out.extra_body is None


@pytest.mark.parametrize(("effort", "wire"), [("xhigh", "xhigh"), ("custom:ultra", "ultra")])
def test_turn_request_options_follows_the_transport_not_the_configured_provider(
    effort: str, wire: str
) -> None:
    """A session configured for one provider can hand a request to another's transport."""
    settings = ExecutionSettings(provider="openai", effort=effort)

    out = settings.turn_request_options(_Labelled("anthropic"))

    assert isinstance(out, RequestOptions)
    assert out.extra_body == {"reasoning_effort": wire}
    assert not out.provider
    anthropic_session = ExecutionSettings(provider="anthropic", effort=effort)
    keyed = anthropic_session.turn_request_options(_Labelled("openai"))
    assert isinstance(keyed, RequestOptions)
    assert keyed.provider == {"reasoning_effort": wire} and keyed.extra_body is None


# ── the effort reaches the provider call ──────────────────────────────────────


@pytest.fixture
async def processor(tmp_path: Path):
    kernel_state = AppState.create(
        settings=SystemSettings(
            event_log_path=str(tmp_path / "ev.jsonl"),
            snapshot_path=str(tmp_path / "snap.json"),
        ),
        policy=SecurityPolicy(),
    )
    proc = EventProcessor(initial_state=kernel_state, persist=False)
    task = asyncio.create_task(proc.run())
    yield proc
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _completion() -> Completion:
    return Completion(
        id="c1",
        model="mock-model",
        content="done",
        tool_calls=[],
        stop_reason="end_turn",
        usage=TokenUsage(input_tokens=1, output_tokens=1),
    )


async def _turn(processor, cfg: AgenthiccConfig) -> MockTransport:
    mock = MockTransport()
    mock.queue_response(_completion())
    app_state = TUIAppState.create()
    await _run_agent_turn(
        "do it",
        runner=AgentRunnerBase(transport=mock, signals=SignalBus()),
        processor=processor,
        session_memory=ShortTermMemory(max_tokens=cfg.execution.effective_usable_budget()),
        max_agent_turns=3,
        conv_store=app_state.conversation,
        app_state=app_state,
        exec_cfg=cfg.execution,
        skills=None,
        mention_cache=MagicMock(),
        extra_tools=[],
        mcp_registry=None,
        active_agent="auto",
        approval_svc=None,
        output_collector=[],
    )
    await processor.drain()
    return mock


async def test_prd267_toplevel_request_carries_reasoning_effort(processor) -> None:
    cfg = AgenthiccConfig()
    cfg.execution.effort = "high"
    cfg.execution.request_options = RequestOptions(
        provider={"vendor": "x"}, extra_body={"vendor_trace": True}
    )

    call = (await _turn(processor, cfg)).calls[0]

    assert call.request_options is not None
    assert call.request_options.provider == {"vendor": "x", "reasoning_effort": "high"}
    assert call.request_options.extra_body == {"vendor_trace": True}


async def test_prd267_custom_effort_is_forwarded_verbatim(processor) -> None:
    cfg = AgenthiccConfig()
    cfg.execution.effort = "custom:Ultra.2"

    call = (await _turn(processor, cfg)).calls[0]

    assert call.request_options is not None
    assert call.request_options.provider == {"reasoning_effort": "Ultra.2"}


async def test_prd267_effort_replaces_a_configured_provider_reasoning_effort(processor) -> None:
    cfg = AgenthiccConfig()
    cfg.execution.effort = "high"
    cfg.execution.request_options = RequestOptions(provider={"reasoning_effort": "none"})

    call = (await _turn(processor, cfg)).calls[0]

    assert call.request_options.provider["reasoning_effort"] == "high"


async def test_prd267_no_effort_means_no_key(processor) -> None:
    """With no effort anywhere the request is exactly today's: no options at all."""
    call = (await _turn(processor, AgenthiccConfig())).calls[0]
    assert call.request_options is None


async def test_prd267_no_effort_leaves_a_configured_provider_effort_alone(processor) -> None:
    cfg = AgenthiccConfig()
    cfg.execution.request_options = RequestOptions(provider={"reasoning_effort": "none"})

    call = (await _turn(processor, cfg)).calls[0]

    assert call.request_options.provider == {"reasoning_effort": "none"}


# ── subagents inherit nothing from the session (D-4, criterion 12) ────────────


def test_prd267_subagent_pool_options_never_carry_the_session_effort() -> None:
    options = RequestOptions(provider={"reasoning_effort": "low"})
    settings = ExecutionSettings(effort="max", request_options=options)

    inherited = settings.subagent_provider_options()

    assert inherited["request_options"] is options
    assert set(inherited) == {"temperature", "top_p", "max_completion_tokens", "request_options"}


def test_prd267_subagent_effort_resolution_unchanged() -> None:
    spec_typed = AgentSpec(name="a", description="d", prompt="p", mode="subagent", effort="high")
    spec_bare = AgentSpec(name="b", description="d", prompt="p", mode="subagent")
    settings = ExecutionSettings(effort="max")

    def worker(spec: AgentSpec, *, default: str = "", call: str | None = None) -> str:
        return _worker_effort(
            spec,
            default_effort=default,
            task_effort=call,
            provider_options=settings.subagent_provider_options(),
        )

    # type, then operator default, then the provider's own effort; never the session's.
    assert worker(spec_typed, default="low") == "high"
    assert worker(spec_bare, default="low") == "low"
    assert worker(spec_bare) == ""
    assert worker(spec_typed, default="low", call="medium") == "medium"

    settings.request_options = RequestOptions(provider={"reasoning_effort": "Minimal"})
    assert worker(spec_bare) == "minimal"
