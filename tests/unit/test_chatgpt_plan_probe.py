"""The PRD-268 Phase 0 probe script, against scripted answers (no network, no account)."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from openai import AsyncOpenAI

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).parents[2] / "scripts" / "chatgpt_plan_probe.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("chatgpt_plan_probe", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["chatgpt_plan_probe"] = module
    spec.loader.exec_module(module)
    return module


probe = _load()


def _input(body: dict[str, object]) -> list[object]:
    items = body["input"]
    assert isinstance(items, list)
    return items


def _sse(*events: tuple[str, dict[str, object]]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


def _completed(*items: dict[str, object]) -> str:
    done = [
        ("response.output_item.done", {"type": "response.output_item.done", "item": i})
        for i in items
    ]
    return _sse(
        ("response.created", {"type": "response.created"}),
        *done,
        ("response.completed", {"type": "response.completed", "response": {"output": list(items)}}),
    )


def _call(name: str, call_id: str) -> dict[str, object]:
    return {"type": "function_call", "name": name, "call_id": call_id, "arguments": "{}"}


def test_prd268_probe_redacts_tokens_keys_and_jwts() -> None:
    jwt_like = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1In0.c2lnbmF0dXJl"
    text = f"Bearer abc123def456 sk-abcdef123456 {jwt_like} exact-secret-value"
    cleaned = probe.redact(text, ["exact-secret-value"])
    for leaked in ("abc123def456", "sk-abcdef123456", jwt_like, "exact-secret-value"):
        assert leaked not in cleaned
    assert cleaned.count("<redacted>") == 4


def test_prd268_probe_describes_a_token_response_without_its_secrets() -> None:
    shape = probe.describe_token_body(
        {
            "access_token": "AT-SECRET",
            "refresh_token": "RT-SECRET",
            "id_token": "IT-SECRET",
            "expires_in": 3600,
            "scope": "openid",
            "earliest_refresh_at": "2026-12-01T00:00:00Z",
        }
    )
    assert "SECRET" not in json.dumps(shape)
    assert "str: '2026-12-01T00:00:00Z'" == shape["earliest_refresh_at"]
    assert shape["expires_in"] == "int: 3600"


def test_prd268_probe_parses_sse_and_error_bodies() -> None:
    events = probe.parse_sse(_completed(_call("get_time", "c1")))
    assert [name for name, _ in events] == [
        "response.created",
        "response.output_item.done",
        "response.completed",
    ]
    assert probe.parse_sse("data: [DONE]\n\n") == []
    assert probe.error_fields(
        {
            "error": {
                "code": "subscription_sharing_unsupported_capability",
                "param": "tools",
                "message": "m",
            }
        }
    ) == ("subscription_sharing_unsupported_capability", "tools", "m")
    assert probe.error_fields({"error": "invalid_grant", "error_description": "d"}) == (
        "invalid_grant",
        "",
        "d",
    )


class Scripted:
    """A ``send`` that answers by what the request declared."""

    def __init__(self, *, accept_top_level: bool = True, accept_namespace: bool = False) -> None:
        self.bodies: list[dict[str, object]] = []
        self.accept_top_level = accept_top_level
        self.accept_namespace = accept_namespace

    async def __call__(self, body: dict[str, object]) -> object:
        self.bodies.append(body)
        tools = body.get("tools")
        first_tool = tools[0] if isinstance(tools, list) and tools else {}
        if "temperature" in body or "max_output_tokens" in body:
            return probe.Exchange(
                status=400,
                body_text='{"error": {"code": "subscription_sharing_unsupported_capability"}}',
                error_code="subscription_sharing_unsupported_capability",
                error_param="temperature" if "temperature" in body else "max_output_tokens",
            )
        if isinstance(first_tool, dict) and first_tool.get("type") == "function":
            if not self.accept_top_level:
                return probe.Exchange(status=400, body_text="{}", error_code="bad_tools")
        if isinstance(first_tool, dict) and first_tool.get("type") == "namespace":
            if not self.accept_namespace:
                return probe.Exchange(status=400, body_text="{}", error_code="bad_tools")
        if tools or any(
            isinstance(i, dict) and i.get("type") == "additional_tools" for i in _input(body)
        ):
            if tools is None:
                return probe.Exchange(status=400, body_text="{}", error_code="bad_tools")
            return probe.Exchange(
                status=200,
                events=probe.parse_sse(
                    _completed(_call("get_weather", "c1"), _call("get_time", "c2"))
                ),
            )
        return probe.Exchange(status=200, events=probe.parse_sse(_completed({"type": "message"})))


async def test_prd268_probe_runs_every_question_and_every_request_stays_within_the_rules() -> None:
    send = Scripted()
    results = await probe.run_probes(send, "gpt-test")
    names = [r.name for r in results]
    assert any(n.startswith("tool shape: top_level_function_tools") for n in names)
    assert any("namespace_tools (hypothesis shape)" in n for n in names)
    assert sum(n.startswith("reasoning.effort") for n in names) == len(probe.EFFORT_LADDER)
    assert sum(n.startswith("instructions of") for n in names) == len(probe.INSTRUCTION_LENGTHS)
    assert any(n.startswith("round trip") for n in names)
    for body in send.bodies:
        assert body["store"] is False and body["stream"] is True
        assert isinstance(body["instructions"], str) and body["model"] == "gpt-test"
        assert all(isinstance(i, dict) and i.get("role") != "system" for i in _input(body))
    rejected = [r for r in results if r.name.startswith("rejected field")]
    assert all(not r.accepted and r.error_code.endswith("unsupported_capability") for r in rejected)
    assert {r.error_param for r in rejected} == {"temperature", "max_output_tokens"}


async def test_prd268_probe_round_trip_sends_every_call_with_its_output() -> None:
    send = Scripted()
    await probe.run_probes(send, "gpt-test")
    turn = next(
        b
        for b in send.bodies
        if any(isinstance(i, dict) and i.get("type") == "function_call_output" for i in _input(b))
    )
    items = turn["input"]
    assert isinstance(items, list)
    outputs = [i["call_id"] for i in items if i.get("type") == "function_call_output"]
    calls = [i["call_id"] for i in items if i.get("type") == "function_call"]
    assert outputs == calls == ["c1", "c2"]


async def test_prd268_probe_without_a_workable_shape_says_so_and_skips_the_round_trip() -> None:
    send = Scripted(accept_top_level=False)
    results = await probe.run_probes(send, "gpt-test")
    skipped = next(r for r in results if r.name == "round trip")
    assert not skipped.accepted and "skipped" in skipped.detail
    report = probe.render_markdown(
        results, model="gpt-test", plan="Plus", today="2026-12-01", login_shape={}, models_shape={}
    )
    assert "NO workable tool shape" in report and "PRD-268 closes as infeasible" in report
    assert "Usage-limit error body: not observed" in report


async def test_prd268_probe_report_follows_the_section_17_template() -> None:
    results = await probe.run_probes(Scripted(accept_namespace=True), "gpt-test")
    report = probe.render_markdown(
        results,
        model="gpt-test",
        plan="Plus",
        today="2026-12-01",
        login_shape={"earliest_refresh_at": "str: 'x'"},
        models_shape={"count": "2"},
    )
    assert report.startswith("### Phase 0 results")
    assert "- Plan: Plus" in report and "| Probe | Question | Accepted |" in report
    assert "workable tool shape(s): top_level_function_tools" in report.replace(
        "(hypothesis shape)", ""
    )
    assert "Streaming event names seen:" in report and "response.completed" in report
    as_json = probe.results_to_json(results)
    assert json.loads(json.dumps(as_json))[0]["question"] == "Q1"


def test_prd268_probe_picks_the_first_listed_model() -> None:
    models = {
        "models": [
            {"slug": "hidden", "visibility": "hide"},
            {"slug": "shown", "visibility": "list"},
        ]
    }
    assert probe._pick_model(models) == "shown"
    assert probe._pick_model({}) == ""
    shape = probe.describe_models_body(models)
    assert shape["count"] == "2" and shape["visibilities"] == "hide,list"


# -- the real OpenAI SDK, over a mock transport ---------------------------------------


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[AsyncOpenAI, list[str]]:
    seen: list[str] = []

    async def token() -> str:
        seen.append("called")
        return f"tok-{len(seen)}"

    client = AsyncOpenAI(
        api_key=token,
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return client, seen


async def test_prd268_probe_send_posts_to_v1_responses_with_a_per_request_bearer() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            text=_completed(_call("get_time", "c1")),
            headers={"content-type": "text/event-stream"},
        )

    client, seen = _client(handler)
    send = probe.make_send(client, ["tok-1"])
    first = await send(probe.base_body("m"))
    second = await send(probe.base_body("m"))
    assert first.completed and len(first.function_calls()) == 1
    assert [r.headers["authorization"] for r in requests] == ["Bearer tok-1", "Bearer tok-2"]
    assert str(requests[0].url) == "https://api.openai.com/v1/responses"
    assert json.loads(requests[0].content)["store"] is False and len(seen) == 2
    assert second.completed


async def test_prd268_probe_send_records_an_error_body_verbatim_and_redacted() -> None:
    body = {
        "error": {
            "code": "subscription_sharing_unsupported_capability",
            "param": "temperature",
            "message": "temperature is not supported; saw Bearer abcdefghij12345",
        }
    }

    client, _ = _client(lambda request: httpx.Response(400, json=body))
    exchange = await probe.make_send(client, [])(probe.base_body("m", temperature=0.2))
    assert exchange.status == 400 and not exchange.completed
    assert exchange.error_code == "subscription_sharing_unsupported_capability"
    assert exchange.error_param == "temperature"
    assert "subscription_sharing_unsupported_capability" in exchange.body_text
    assert "abcdefghij12345" not in exchange.body_text + exchange.error_message
    # No retry: exactly one request reached the transport per send.


async def test_prd268_probe_send_does_not_retry_a_rate_limit() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            429, json={"error": {"code": "subscription_sharing_usage_limit_exceeded"}}
        )

    client, _ = _client(handler)
    exchange = await probe.make_send(client, [])(probe.base_body("m"))
    assert exchange.status == 429 and len(calls) == 1
