"""The ``chatgpt`` provider's request path, against the fake server (PRD-268 acceptance 7, 8, 9).

``build_llm_config`` builds the same ``LLMConfig`` a session builds (lauren-ai's
``provider="openai_responses"`` with agenthicc's SIWC policy), lauren-ai's own transport
sends it, and the fake ``/v1/responses`` records every body and bearer token.
"""

from __future__ import annotations

import dataclasses
from typing import cast

import pytest
from lauren_ai._exceptions import TransportError
from lauren_ai._module import _build_transport
from lauren_ai._transport import (
    Completion,
    CompletionChunk,
    Message,
    RequestOptions,
    ToolSchema,
    Transport,
)

from agenthicc.config import ExecutionSettings, build_llm_config
from agenthicc.providers.chatgpt.errors import plan_error_of
from agenthicc.providers.chatgpt.policy import SIWC_OMIT
from agenthicc.runners.retry import RetryConfig, run_with_transport_retry
from tests.chatgpt_fake_server import (
    FakeSIWC,
    error_reply,
    fake_siwc,  # noqa: F401
    stream_error_reply,
    text_reply,
    tool_calls_reply,
)
from tests.chatgpt_session import SignedIn, signed_in  # noqa: F401

pytestmark = pytest.mark.integration

MODEL = "gpt-6.1-sol"
TOOLS = [
    ToolSchema(
        name="get_weather",
        description="Get the weather.",
        input_schema={
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    ),
    ToolSchema(
        name="get_time",
        description="Get the time.",
        input_schema={
            "type": "object",
            "properties": {"zone": {"type": "string"}},
            "required": ["zone"],
        },
    ),
]


def make_transport(**execution: object) -> Transport:
    settings = ExecutionSettings(provider="chatgpt", model=MODEL, **execution)  # type: ignore[arg-type]
    return _build_transport(build_llm_config(settings))


async def complete(transport: Transport, messages: list[Message], **options: object) -> Completion:
    return cast(Completion, await transport.complete(messages, model=MODEL, **options))  # type: ignore[arg-type]


async def stream(
    transport: Transport, messages: list[Message], **options: object
) -> list[CompletionChunk]:
    chunks = await transport.complete(messages, model=MODEL, stream=True, **options)  # type: ignore[arg-type]
    return [chunk async for chunk in chunks]  # type: ignore[union-attr]


async def test_prd268_a_turn_posts_the_plan_request_shape(signed_in: SignedIn) -> None:  # noqa: F811
    server = signed_in.server
    server.responses_script = [text_reply("hello")]
    transport = make_transport(temperature=0.2, top_p=0.5)

    completion = await complete(
        transport,
        [Message(role="user", content="hi")],
        system="Be brief",
        temperature=0.2,
        top_p=0.5,
        max_tokens=321,
    )

    assert completion.content == "hello"
    (body,) = server.response_requests
    assert body["model"] == MODEL
    assert body["store"] is False and body["stream"] is True
    assert body["instructions"] == "Be brief"
    assert body["input"] == [{"role": "user", "content": "hi"}]
    # max_output_tokens was listed as rejected but the live probe found it accepted.
    assert body["max_output_tokens"] == 321
    for name in SIWC_OMIT:
        assert name not in body, name
    assert server.response_bearers == [f"Bearer {signed_in.store.load_active().access_token}"]  # type: ignore[union-attr]


async def test_prd268_the_bearer_is_read_at_request_time_and_refreshed_under_the_lock(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    server = signed_in.server
    transport = make_transport()
    messages = [Message(role="user", content="hi")]
    await complete(transport, messages)

    record = signed_in.store.load(signed_in.client_id)
    assert record is not None
    signed_in.store.save(dataclasses.replace(record, saved_at=record.saved_at - 3600))
    await complete(transport, messages)

    rotated = signed_in.store.load(signed_in.client_id)
    assert rotated is not None and rotated.access_token != record.access_token
    assert server.response_bearers == [
        f"Bearer {record.access_token}",
        f"Bearer {rotated.access_token}",
    ]
    assert server.refresh_grants == 1


async def test_prd268_parallel_tool_calls_round_trip_with_top_level_function_tools(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    server = signed_in.server
    server.responses_script = [
        tool_calls_reply(
            ("call_a", "get_weather", '{"city": "Oslo"}'),
            ("call_b", "get_time", '{"zone": "UTC"}'),
        ),
        text_reply("done"),
    ]
    transport = make_transport()
    history = [Message(role="user", content="weather and time?")]

    chunks = await stream(transport, history, tools=TOOLS)
    started = [c.tool_call_delta for c in chunks if c.tool_call_delta is not None]
    assert {(d.tool_use_id, d.name) for d in started} == {
        ("call_a", "get_weather"),
        ("call_b", "get_time"),
    }
    assert any(c.stop_reason == "tool_use" for c in chunks)

    history += [
        Message(
            role="assistant",
            content=[
                {
                    "type": "tool_use",
                    "id": "call_a",
                    "name": "get_weather",
                    "input": {"city": "Oslo"},
                },
                {"type": "tool_use", "id": "call_b", "name": "get_time", "input": {"zone": "UTC"}},
            ],
        ),
        Message(
            role="user",
            content=[
                {"type": "tool_result", "tool_use_id": "call_a", "content": "rain"},
                {"type": "tool_result", "tool_use_id": "call_b", "content": "12:00"},
            ],
        ),
    ]
    final = await complete(transport, history, tools=TOOLS)
    assert final.content == "done"

    first, second = server.response_requests
    for body in (first, second):
        tools = body["tools"]
        assert isinstance(tools, list) and [t["type"] for t in tools] == ["function", "function"]
        assert [t["name"] for t in tools] == ["get_weather", "get_time"]
        assert "additional_tools" not in str(body["input"])  # the probe: that shape is rejected
        assert "namespace" not in str(tools)
    items = second["input"]
    assert isinstance(items, list)
    kinds = [item.get("type", item.get("role")) for item in items]
    assert kinds.count("function_call") == 2 and kinds.count("function_call_output") == 2
    assert {item["call_id"] for item in items if item.get("type") == "function_call_output"} == {
        "call_a",
        "call_b",
    }
    # Round trip needs no reasoning replay and no include: nothing of the sort is sent.
    assert "include" not in second and not any(i.get("type") == "reasoning" for i in items)


async def test_prd268_effort_reaches_the_request(signed_in: SignedIn) -> None:  # noqa: F811
    server = signed_in.server
    transport = make_transport(effort="high")
    options = RequestOptions(provider={"reasoning_effort": "high"})
    await complete(transport, [Message(role="user", content="hi")], request_options=options)
    assert server.response_requests[0]["reasoning"] == {"effort": "high"}


@pytest.mark.parametrize("field", sorted(SIWC_OMIT))
async def test_prd268_policy_removes_every_rejected_field_whatever_sets_it(
    signed_in: SignedIn,  # noqa: F811
    field: str,
) -> None:
    transport = make_transport()
    for options in (
        RequestOptions(provider={field: "x"}),
        RequestOptions(extra_body={field: "x"}),
    ):
        await complete(transport, [Message(role="user", content="hi")], request_options=options)
    assert len(signed_in.server.response_requests) == 2
    assert all(field not in body for body in signed_in.server.response_requests)


# -- error rows: exactly one request, or a bounded retry (PRD-268 section 6.9, AC 9) -------------


async def run_turn(transport: Transport, *, retries: int = 3, irrecoverable: int = 5) -> None:
    async def one() -> None:
        await stream(transport, [Message(role="user", content="hi")])

    await run_with_transport_retry(
        one,
        config=RetryConfig(
            max_retries=retries,
            irrecoverable_error_max_retries=irrecoverable,
            base_delay_s=0.0,
            jitter=False,
        ),
    )


NON_RETRIED = [
    (403, {"error": {"code": "subscription_sharing_user_not_eligible", "message": "no"}}),
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}),
    (
        400,
        {
            "error": {
                "code": "subscription_sharing_unsupported_capability",
                "param": "tools",
                "message": "no",
            }
        },
    ),
    (403, {"error": {"code": "subscription_sharing_route_not_supported", "message": "no"}}),
    (401, {"error": {"code": "subscription_sharing_invalid_user", "message": "no"}}),
    (401, {"error": {"code": "invalid_token", "message": "expired"}}),
    (403, {"detail": "forbidden"}),
    (400, {"detail": "Unsupported parameter: temperature"}),
    (
        400,
        {
            "error": {
                "code": "unsupported_value",
                "param": "reasoning.effort",
                "message": "Unsupported value: 'none'",
            }
        },
    ),
    (400, {"error": {"code": "something_else", "message": "bad", "param": "input[0].role"}}),
]


@pytest.mark.parametrize(("status", "body"), NON_RETRIED)
async def test_prd268_plan_errors_are_sent_once_and_never_retried(
    signed_in: SignedIn,  # noqa: F811
    status: int,
    body: dict[str, object],
) -> None:
    signed_in.server.responses_script = [error_reply(status, body)]
    transport = make_transport()
    with pytest.raises(TransportError) as raised:
        await run_turn(transport)
    assert plan_error_of(raised.value) is not None
    assert len(signed_in.server.response_requests) == 1
    # Credentials stay: only a confirmed revocation or a terminal refresh code clears them.
    assert signed_in.store.load(signed_in.client_id) is not None
    assert signed_in.store.load(signed_in.client_id).has_tokens  # type: ignore[union-attr]


async def test_prd268_a_mid_stream_usage_limit_is_sent_once(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    signed_in.server.responses_script = [
        stream_error_reply("subscription_sharing_usage_limit_exceeded")
    ]
    with pytest.raises(TransportError):
        await run_turn(make_transport())
    assert len(signed_in.server.response_requests) == 1


@pytest.mark.parametrize(
    "code", ["subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"]
)
async def test_prd268_503_rows_back_off_and_keep_credentials(
    signed_in: SignedIn,  # noqa: F811
    code: str,
) -> None:
    signed_in.server.responses_script = [
        error_reply(503, {"error": {"code": code, "message": "later"}}),
        error_reply(503, {"error": {"code": code, "message": "later"}}),
        text_reply("back"),
    ]
    await run_turn(make_transport())
    assert len(signed_in.server.response_requests) == 3
    record = signed_in.store.load(signed_in.client_id)
    assert record is not None and record.has_tokens


async def test_prd268_a_503_gives_up_after_the_bounded_retries(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    signed_in.server.responses_script = [error_reply(503, {"error": {"code": "x", "message": "y"}})]
    with pytest.raises(TransportError):
        await run_turn(make_transport(), retries=2)
    assert len(signed_in.server.response_requests) == 3  # the first try plus two retries


async def test_prd268_a_signed_out_account_sends_nothing(
    fake_siwc: FakeSIWC,  # noqa: F811
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(ValueError, match="Not signed in to ChatGPT"):
        build_llm_config(ExecutionSettings(provider="chatgpt", model=MODEL))
    assert fake_siwc.response_requests == []


def test_prd268_the_endpoint_and_authorization_header_are_never_overridden(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    with pytest.raises(ValueError, match="fixed endpoint"):
        build_llm_config(
            ExecutionSettings(provider="chatgpt", model=MODEL, base_url="https://evil.example/v1")
        )
    with pytest.raises(ValueError, match="Authorization"):
        build_llm_config(
            ExecutionSettings(
                provider="chatgpt", model=MODEL, default_headers={"Authorization": "Bearer x"}
            )
        )
    with pytest.raises(ValueError, match="needs a model"):
        build_llm_config(ExecutionSettings(provider="chatgpt", model=""))
