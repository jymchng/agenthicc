"""A device-code ChatGPT account's request path: Codex's route (PRD-268 section 17).

The owner's live probe (2026-12-01) showed a device-code token is accepted only on
``chatgpt.com/backend-api/codex``. These tests build the ``LLMConfig`` a session builds,
send it through lauren-ai's real ``openai_responses`` transport, and read what the fake
server's codex route received. **Nothing here ran against OpenAI**: the fake encodes what
the probe and Codex's source say (see ``tests/chatgpt_fake_server.py``).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import cast

import pytest
from lauren_ai._exceptions import TransportError
from lauren_ai._module import _build_transport
from lauren_ai._transport import Completion, Message, Transport

from agenthicc.config import AgenthiccConfig, ExecutionSettings, build_llm_config
from agenthicc.providers.chatgpt import models, oauth
from agenthicc.providers.chatgpt.state import DEVICE_LOGIN_COMMAND
from agenthicc.runners.model_catalog import (
    CHATGPT_KEY,
    ModelCatalog,
    ModelCatalogCache,
    ModelCatalogError,
    list_chatgpt_models,
)
from agenthicc.runners.model_switch import model_choices
from tests.chatgpt_fake_server import (
    CODEX_ACCOUNT_ID,
    CODEX_CLIENT_ID,
    FakeSIWC,
    fake_siwc,  # noqa: F401
    text_reply,
    tool_calls_reply,
)
from tests.chatgpt_session import SignedIn, device_signed_in, signed_in  # noqa: F401

pytestmark = pytest.mark.integration

MODEL = "gpt-6-luna"


def make_transport(**execution: object) -> Transport:
    settings = ExecutionSettings(provider="chatgpt", model=MODEL, **execution)  # type: ignore[arg-type]
    return _build_transport(build_llm_config(settings))


async def complete(transport: Transport, messages: list[Message], **options: object) -> Completion:
    return cast(Completion, await transport.complete(messages, model=MODEL, **options))  # type: ignore[arg-type]


async def test_a_device_turn_posts_to_the_codex_route_with_codexs_headers(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    server = device_signed_in.server
    server.codex_responses_script = [text_reply("hello")]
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
    assert server.response_requests == []  # nothing went to the public API
    (body,) = server.codex_response_requests
    assert body["model"] == MODEL and body["store"] is False and body["stream"] is True
    assert body["instructions"] == "Be brief"
    assert body["input"] == [{"role": "user", "content": "hi"}]
    # Unlike the loopback route, max_output_tokens is never sent here; temperature neither.
    for name in ("max_output_tokens", "temperature", "top_p"):
        assert name not in body, name
    (headers,) = server.codex_response_headers
    record = device_signed_in.store.load_active()
    assert record is not None and record.is_device_code
    assert headers["authorization"] == f"Bearer {record.access_token}"
    assert headers["chatgpt-account-id"] == CODEX_ACCOUNT_ID
    assert headers["originator"] == "agenthicc"


async def test_a_loopback_turn_still_goes_to_the_public_api_with_the_bearer_alone(
    signed_in: SignedIn,  # noqa: F811
) -> None:
    server = signed_in.server
    server.responses_script = [text_reply("hello")]
    await complete(make_transport(), [Message(role="user", content="hi")], max_tokens=321)

    (body,) = server.response_requests
    assert body["max_output_tokens"] == 321  # accepted on that route (the 2026-11-30 probe)
    assert server.codex_response_requests == []
    (headers,) = server.response_headers
    assert "chatgpt-account-id" not in headers and "originator" not in headers
    assert headers["authorization"].startswith("Bearer ")


async def test_a_device_account_runs_a_tool_round_trip_on_the_codex_route(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    from lauren_ai._transport import ToolSchema

    server = device_signed_in.server
    server.codex_responses_script = [
        tool_calls_reply(("call_a", "get_time", '{"zone": "UTC"}')),
        text_reply("done"),
    ]
    tools = [
        ToolSchema(
            name="get_time",
            description="Get the time.",
            input_schema={"type": "object", "properties": {"zone": {"type": "string"}}},
        )
    ]
    transport = make_transport()
    history = [Message(role="user", content="time?")]
    chunks = await transport.complete(history, model=MODEL, stream=True, tools=tools)  # type: ignore[misc]
    assert any(c.stop_reason == "tool_use" for c in [c async for c in chunks])  # type: ignore[union-attr]
    history += [
        Message(
            role="assistant",
            content=[{"type": "tool_use", "id": "call_a", "name": "get_time", "input": {}}],
        ),
        Message(
            role="user",
            content=[{"type": "tool_result", "tool_use_id": "call_a", "content": "12:00"}],
        ),
    ]
    assert (await complete(transport, history, tools=tools)).content == "done"
    first, second = server.codex_response_requests
    for body in (first, second):
        assert "max_output_tokens" not in body and body["store"] is False
        assert [t["type"] for t in body["tools"]] == ["function"]  # type: ignore[union-attr,index]
    assert len(server.codex_response_headers) == 2


async def test_the_device_token_is_refreshed_under_the_lock_and_the_new_one_is_sent(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    server = device_signed_in.server
    transport = make_transport()
    messages = [Message(role="user", content="hi")]
    await complete(transport, messages)

    record = device_signed_in.store.load(CODEX_CLIENT_ID)
    assert record is not None
    device_signed_in.store.save(dataclasses.replace(record, saved_at=record.saved_at - 7200))
    await complete(transport, messages)

    rotated = device_signed_in.store.load(CODEX_CLIENT_ID)
    assert rotated is not None and rotated.access_token != record.access_token
    assert [h["authorization"] for h in server.codex_response_headers] == [
        f"Bearer {record.access_token}",
        f"Bearer {rotated.access_token}",
    ]
    assert server.codex_refresh_grants == 1 and server.refresh_grants == 0
    assert server.response_requests == []


async def test_a_device_record_without_an_account_id_fails_closed_before_any_request(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    record = device_signed_in.store.load(CODEX_CLIENT_ID)
    assert record is not None
    from tests.unit.test_chatgpt_policy import _id_token

    device_signed_in.store.save(dataclasses.replace(record, id_token=_id_token("")))
    with pytest.raises(ValueError) as raised:
        build_llm_config(ExecutionSettings(provider="chatgpt", model=MODEL))
    assert DEVICE_LOGIN_COMMAND in str(raised.value) and "account id" in str(raised.value)
    server = device_signed_in.server
    assert server.codex_response_headers == [] and server.response_headers == []

    with pytest.raises(ModelCatalogError) as listing:
        await list_chatgpt_models(CODEX_CLIENT_ID)
    assert listing.value.failure == "not_signed_in"
    assert server.codex_models_headers == []


async def test_a_wrong_account_id_is_refused_by_the_route_not_retried(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    server = device_signed_in.server
    server.codex_account_id = "acct-someone-else"
    with pytest.raises(TransportError):
        await complete(make_transport(), [Message(role="user", content="hi")])
    assert len(server.codex_response_headers) == 1  # sdk retries are off: exactly one request


async def test_the_public_api_refuses_a_device_token_as_the_probe_found(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    import httpx

    server = device_signed_in.server
    record = device_signed_in.store.load_active()
    assert record is not None
    bearer = {"Authorization": f"Bearer {record.access_token}"}
    async with httpx.AsyncClient() as client:
        listed = await client.get(f"{server.api_base}/models", headers=bearer)
        posted = await client.post(f"{server.api_base}/responses", headers=bearer, json={})
    assert (listed.status_code, posted.status_code) == (403, 401)


# -- the model list ---------------------------------------------------------------------------------


async def test_a_device_account_lists_models_from_the_codex_route(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    server = device_signed_in.server
    listed = await list_chatgpt_models(CODEX_CLIENT_ID)

    assert [model.slug for model in listed] == ["gpt-6.1-sol", "gpt-6.1-luna"]
    assert server.models_bearers == []  # the public API's list was never asked
    (query,) = server.codex_models_queries
    assert query == {"client_version": models.CODEX_CLIENT_VERSION}
    (headers,) = server.codex_models_headers
    record = device_signed_in.store.load_active()
    assert record is not None
    assert headers["authorization"] == f"Bearer {record.access_token}"
    assert headers["chatgpt-account-id"] == CODEX_ACCOUNT_ID


async def test_the_codex_list_is_read_tolerantly_when_it_is_not_codexs_usual_shape(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    device_signed_in.server.codex_models_body = {"data": [{"id": "gpt-6-luna"}]}
    assert [m.slug for m in await list_chatgpt_models(CODEX_CLIENT_ID)] == ["gpt-6-luna"]


@pytest.mark.parametrize(
    ("failure", "expected", "detail"),
    [
        (
            (400, {"error": {"type": "invalid_request_error", "message": "bad"}}),
            "http_client_error",
            "400",
        ),
        ((503, {}), "http_server_error", "503"),
    ],
)
async def test_a_failed_codex_list_is_one_named_nonfatal_failure(
    device_signed_in: SignedIn,  # noqa: F811
    failure: tuple[int, dict[str, object]],
    expected: str,
    detail: str,
) -> None:
    device_signed_in.server.codex_models_failure = failure
    with pytest.raises(ModelCatalogError) as raised:
        await list_chatgpt_models(CODEX_CLIENT_ID)
    assert (raised.value.failure, raised.value.detail) == (expected, detail)
    assert "\n" not in raised.value.text
    # The session is unaffected: the same account still completes a turn.
    await complete(make_transport(), [Message(role="user", content="hi")])


async def test_an_unreadable_codex_list_names_the_shape_failure(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    device_signed_in.server.codex_models_body = {"object": "list"}
    with pytest.raises(ModelCatalogError) as raised:
        await list_chatgpt_models(CODEX_CLIENT_ID)
    assert raised.value.failure == "no_list"


async def test_the_catalog_and_model_choices_serve_a_device_account(
    device_signed_in: SignedIn,  # noqa: F811
    tmp_path: Path,
) -> None:
    config = AgenthiccConfig()
    catalog = ModelCatalog(config, cache=ModelCatalogCache(tmp_path / "models.json"))
    assert catalog.endpoints() == [CHATGPT_KEY]
    assert await catalog.ensure(CHATGPT_KEY) == ("gpt-6.1-sol", "gpt-6.1-luna")
    assert catalog.cached(CHATGPT_KEY) == ("gpt-6.1-sol", "gpt-6.1-luna")
    assert len(device_signed_in.server.codex_models_queries) == 1  # the second look is the cache
    choices = [
        c
        for c in model_choices(config, chatgpt_models=catalog.details(CHATGPT_KEY))
        if c.provider == "chatgpt"
    ]
    assert [(c.model, c.available) for c in choices] == [
        ("gpt-6.1-sol", True),
        ("gpt-6.1-luna", True),
    ]
    # The cache entry is per account, and the account here is Codex's client.
    assert any(CODEX_CLIENT_ID[-6:] in line for line in catalog.report())


def test_the_device_account_kind_is_what_selects_the_route(
    device_signed_in: SignedIn,  # noqa: F811
) -> None:
    assert oauth.is_device_client(device_signed_in.client_id)
    config = build_llm_config(ExecutionSettings(provider="chatgpt", model=MODEL))
    assert config.base_url == device_signed_in.server.codex_base
    assert config.default_headers == {
        "chatgpt-account-id": CODEX_ACCOUNT_ID,
        "originator": "agenthicc",
    }
    for forbidden in ("base_url", "Authorization"):
        settings = (
            ExecutionSettings(provider="chatgpt", model=MODEL, base_url="https://evil.example")
            if forbidden == "base_url"
            else ExecutionSettings(
                provider="chatgpt", model=MODEL, default_headers={"Authorization": "x"}
            )
        )
        with pytest.raises(ValueError, match="remove"):
            build_llm_config(settings)


async def test_the_fake_serves_the_public_list_to_a_loopback_account_unchanged(
    fake_siwc: FakeSIWC,  # noqa: F811
    signed_in: SignedIn,  # noqa: F811
) -> None:
    listed = await list_chatgpt_models(signed_in.client_id)
    assert [m.slug for m in listed] == ["gpt-6.1-sol", "gpt-6.1-luna"]
    assert len(signed_in.server.models_bearers) == 1
    assert signed_in.server.codex_models_queries == []
