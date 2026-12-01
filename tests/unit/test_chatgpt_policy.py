"""PRD-268 sections 6.6 and 6.10: agenthicc's SIWC policy, as lauren-ai's ``ResponsesOptions``."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from lauren_ai._config import LLMConfig
from lauren_ai._transport import Message, RequestOptions, ToolSchema
from lauren_ai._transport._openai_responses import OpenAIResponsesTransport

from agenthicc.config import ExecutionSettings
from agenthicc.effort import LADDER
from agenthicc.providers.chatgpt import oauth, policy
from agenthicc.providers.chatgpt.policy import (
    CODEX_OMIT,
    SIWC_OMIT,
    SUPPORTED_EFFORTS,
    PlanAccount,
    route_for,
    unsupported_effort,
)

pytestmark = pytest.mark.unit


async def _token() -> str:
    return "token"


SIWC_CLIENT = "oaiapp_fake1"
SIWC_ROUTE = route_for(SIWC_CLIENT)


def _account(route: policy.ChatGPTRoute = SIWC_ROUTE) -> PlanAccount:
    return PlanAccount(route=route, headers={}, credentials=_token)


def _transport(route: policy.ChatGPTRoute = SIWC_ROUTE) -> OpenAIResponsesTransport:
    config = policy.build_llm_config(model="m", common={}, account=_account(route))
    return OpenAIResponsesTransport(config)


def test_prd268_the_options_are_the_siwc_policy() -> None:
    options = policy.responses_options(SIWC_ROUTE)
    assert options.store is False and options.stream_only is True
    assert options.omit == SIWC_OMIT
    assert options.request_transform == SIWC_ROUTE.guard
    # Listed as rejected by OpenAI's page, found accepted by the live probe (2026-11-30).
    assert "max_output_tokens" not in SIWC_OMIT
    assert {"temperature", "top_p", "safety_identifier", "previous_response_id"} <= SIWC_OMIT


def test_prd268_the_config_is_lauren_ais_responses_provider_with_no_sdk_retry() -> None:
    config = policy.build_llm_config(
        model="gpt-6.1-sol",
        common={"max_retries": 7, "max_tokens": 99},
        account=_account(),
    )
    assert isinstance(config, LLMConfig)
    assert config.provider == "openai_responses" and config.base_url == policy.API_BASE_URL
    assert config.api_key is _token  # the callable itself, asked before every request
    assert config.max_retries == 0 and config.max_tokens == 99
    assert config.responses_options == policy.responses_options(SIWC_ROUTE)
    assert config.default_headers is None  # a loopback account sends the bearer alone


def _build(
    request_options: RequestOptions, *, temperature: float = 1.0, top_p: float | None = None
) -> dict[str, object]:
    return _transport()._build_body(
        messages=[Message(role="user", content="hi")],
        model="m",
        system="s",
        tools=[ToolSchema(name="t", description="d", input_schema={"type": "object"})],
        tool_choice=None,
        max_tokens=10,
        temperature=temperature,
        stop_sequences=None,
        top_p=top_p,
        max_completion_tokens=None,
        request_options=request_options,
        wire_stream=True,
    )


# deadline=None: a loaded host must not make a pure property flaky (Hypothesis times each example).
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    provider=st.dictionaries(
        st.sampled_from(sorted(SIWC_OMIT) + ["service_tier", "text"]), st.text(max_size=5)
    ),
    body=st.dictionaries(st.sampled_from(sorted(SIWC_OMIT) + ["text"]), st.text(max_size=5)),
)
def test_prd268_policy_removes_every_rejected_field_for_any_input(
    provider: dict[str, str], body: dict[str, str]
) -> None:
    # provider options and extra_body may not repeat a name (lauren-ai refuses duplicates).
    extra = {key: value for key, value in body.items() if key not in provider}
    built = _build(RequestOptions(provider=provider, extra_body=extra))
    assert not set(built) & SIWC_OMIT
    assert built["store"] is False and built["stream"] is True
    assert built["max_output_tokens"] == 10 and built["instructions"] == "s"


def test_prd268_the_sampling_settings_lauren_ai_would_send_are_omitted() -> None:
    built = _build(RequestOptions(), temperature=0.2, top_p=0.5)
    assert "temperature" not in built and "top_p" not in built


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"store": True, "stream": True}, "store=false"),
        ({"store": False, "stream": False}, "must stream"),
        ({"store": False, "stream": True, "temperature": 1}, "temperature"),
        (
            {"store": False, "stream": True, "input": [{"role": "system", "content": "x"}]},
            "system-role",
        ),
        (
            {"store": False, "stream": True, "input": [{"role": "developer", "content": "x"}]},
            "system-role",
        ),
    ],
)
def test_prd268_the_final_guard_refuses_a_body_the_route_would_reject(
    body: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        SIWC_ROUTE.guard(body)


def test_prd268_the_final_guard_never_edits_a_good_body() -> None:
    body: dict[str, object] = {
        "store": False,
        "stream": True,
        "input": [{"role": "user", "content": "hi"}, {"type": "function_call_output"}],
        "tools": [{"type": "function", "name": "t"}],
    }
    assert SIWC_ROUTE.guard(dict(body)) == body


def test_prd268_effort_rungs_the_route_refuses_are_named_and_never_coerced() -> None:
    for level in LADDER:
        reason = unsupported_effort(level)
        if level in SUPPORTED_EFFORTS:
            assert reason == ""
        else:
            assert level in reason and "low, medium, high, xhigh, max" in reason
    assert {level for level in LADDER if unsupported_effort(level)} == {"none", "minimal"}
    assert unsupported_effort("") == ""
    assert unsupported_effort("custom:ultra") == ""  # the user's explicit string goes as written


def test_the_codex_route_also_omits_max_output_tokens_and_the_loopback_route_does_not() -> None:
    assert CODEX_OMIT == SIWC_OMIT | {"max_output_tokens"}
    codex = route_for(oauth.CODEX_CLIENT_ID)
    assert codex.omit == CODEX_OMIT and SIWC_ROUTE.omit == SIWC_OMIT
    assert _build_for(SIWC_ROUTE, RequestOptions())["max_output_tokens"] == 10
    built = _build_for(codex, RequestOptions())
    assert "max_output_tokens" not in built and "temperature" not in built
    assert built["store"] is False and built["stream"] is True and built["instructions"] == "s"
    with pytest.raises(ValueError, match="max_output_tokens"):
        codex.guard({"store": False, "stream": True, "max_output_tokens": 5})
    SIWC_ROUTE.guard({"store": False, "stream": True, "max_output_tokens": 5})  # accepted there


def _build_for(route: policy.ChatGPTRoute, options: RequestOptions) -> dict[str, object]:
    return _transport(route)._build_body(
        messages=[Message(role="user", content="hi")],
        model="m",
        system="s",
        tools=None,
        tool_choice=None,
        max_tokens=10,
        temperature=1.0,
        stop_sequences=None,
        top_p=None,
        max_completion_tokens=None,
        request_options=options,
        wire_stream=True,
    )


def test_routes_by_account_kind_hold_their_own_urls_headers_and_models_endpoint() -> None:
    from agenthicc.providers.chatgpt import models

    loopback, codex = SIWC_ROUTE, route_for(oauth.CODEX_CLIENT_ID)
    assert (loopback.name, loopback.base_url) == ("api", "https://api.openai.com/v1")
    assert (loopback.models_url, dict(loopback.models_query)) == (models.MODELS_URL, {})
    assert (codex.name, codex.base_url) == ("codex", "https://chatgpt.com/backend-api/codex")
    assert codex.models_url == "https://chatgpt.com/backend-api/codex/models"
    assert dict(codex.models_query) == {"client_version": models.CODEX_CLIENT_VERSION}
    assert (loopback.host, codex.host) == ("api.openai.com", "chatgpt.com")
    id_token = _id_token("acct-9")
    assert loopback.headers(id_token) == {}
    assert codex.headers(id_token) == {"chatgpt-account-id": "acct-9", "originator": "agenthicc"}


def _id_token(account: str) -> str:
    import base64
    import json

    def part(value: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    claims: dict[str, object] = (
        {oauth.AUTH_CLAIM: {"chatgpt_account_id": account}} if account else {}
    )
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def test_a_device_account_without_an_account_id_fails_closed_with_the_sign_in_line() -> None:
    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError

    with pytest.raises(ChatGPTAuthError) as raised:
        route_for(oauth.CODEX_CLIENT_ID).headers(_id_token(""))
    assert raised.value.code == "no_account_id"
    assert "agenthicc provider login chatgpt --device-code" in str(raised.value)
    assert "\n" not in str(raised.value) and len(str(raised.value)) <= 240


def test_the_configured_headers_stay_and_the_routes_win_a_name_clash() -> None:
    codex = route_for(oauth.CODEX_CLIENT_ID)
    account = PlanAccount(
        route=codex,
        headers={"chatgpt-account-id": "acct-9", "originator": "agenthicc"},
        credentials=_token,
    )
    config = policy.build_llm_config(
        model="m",
        common={"default_headers": {"X-Session": "s1", "Chatgpt-Account-Id": "someone-else"}},
        account=account,
    )
    assert config.base_url == "https://chatgpt.com/backend-api/codex"
    assert config.default_headers == {
        "X-Session": "s1",
        "chatgpt-account-id": "acct-9",
        "originator": "agenthicc",
    }


def test_prd268_signing_out_stops_the_config_with_the_login_command(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    from agenthicc.config import build_llm_config

    with pytest.raises(ValueError, match="agenthicc provider login chatgpt"):
        build_llm_config(ExecutionSettings(provider="chatgpt", model="m"))
