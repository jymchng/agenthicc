"""A reasoning effort on the anthropic provider: what the HTTP request really carries.

A user on an Anthropic-format gateway (``execution.provider = "anthropic"`` with a
``base_url``) set ``/effort max`` and every turn failed with ``TypeError:
AsyncMessages.create() got an unexpected keyword argument 'reasoning_effort'``. agenthicc
sent the effort as a ``RequestOptions.provider`` key, lauren-ai's Anthropic transport passes
each such key to the SDK call as a keyword, and the SDK declares no such keyword. The effort
tests then all ran on ``MockTransport``, which accepts any options, so nothing saw it.

Everything here goes through the transport agenthicc actually builds
(``config.build_llm_config`` then lauren-ai's ``_build_transport``: the real
``AnthropicTransport`` and the real ``anthropic.AsyncAnthropic`` client it creates) against
a local HTTP server standing in for the gateway, and asserts on the request bodies that
server received. On Anthropic the effort is one top-level ``reasoning_effort`` body field.

The gateway's replies are written here, not recorded: nothing was captured from a real
gateway or from Anthropic's API.

No ``from __future__ import annotations``: ``@tool()`` inspects real annotations.
"""

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._memory import ShortTermMemory
from lauren_ai._module import _build_transport
from lauren_ai._tools import tool
from lauren_ai._transport import Message
from lauren_ai._transport._mock import MockTransport

from agenthicc.config import (
    AgenthiccConfig,
    ExecutionSettings,
    ProviderProfile,
    RequestOptionSettings,
    build_llm_config,
    transport_provider,
)
from agenthicc.kernel.processor import EventProcessor
from agenthicc.runners.agent_turn import _run_agent_turn
from agenthicc.runners.live_effort import LiveEffortTransport
from agenthicc.subagents.pool import SubagentPool, SubagentTask
from agenthicc.subagents.providers import ProviderRouter
from agenthicc.subagents.types import SubagentTypeRegistry, SubagentTypeSpec
from agenthicc.tools.surface import ToolSurface

pytestmark = pytest.mark.integration

MODEL = "gpt-6-luna"
FIELD = "reasoning_effort"

_Json = dict[str, object]
#: One scripted answer: HTTP status and the events (200) or the error body (any other).
_Reply = tuple[int, list[tuple[str, _Json]] | _Json]


# ── the gateway ───────────────────────────────────────────────────────────────


def _events(blocks: list[tuple[_Json, _Json]], stop_reason: str) -> list[tuple[str, _Json]]:
    message: _Json = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 3, "output_tokens": 0},
    }
    events: list[tuple[str, _Json]] = [
        ("message_start", {"type": "message_start", "message": message})
    ]
    for index, (block, delta) in enumerate(blocks):
        events += [
            (
                "content_block_start",
                {"type": "content_block_start", "index": index, "content_block": block},
            ),
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": index, "delta": delta},
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": index}),
        ]
    events += [
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return events


def _says(text: str) -> _Reply:
    return 200, _events(
        [({"type": "text", "text": ""}, {"type": "text_delta", "text": text})], "end_turn"
    )


def _calls(name: str) -> _Reply:
    block: _Json = {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": {}}
    return 200, _events([(block, {"type": "input_json_delta", "partial_json": "{}"})], "tool_use")


def _refuses_the_field() -> _Reply:
    """HTTP 400 in Anthropic's documented error envelope, for a field the API does not know."""
    error = {"type": "invalid_request_error", "message": f"{FIELD}: Extra inputs are not permitted"}
    return 400, {"type": "error", "error": error}


@dataclass
class _Gateway:
    """An Anthropic-format endpoint on the loopback that records what it is sent."""

    base_url: str = ""
    #: Replies for the next requests, in order; when it runs out every request gets text.
    script: list[_Reply] = field(default_factory=list)
    #: Answers a request that carries the effort field, instead of the script.
    when_effort: Callable[[], _Reply] | None = None
    #: Each request body, as bytes and as the JSON object it decodes to.
    raw: list[bytes] = field(default_factory=list)
    bodies: list[_Json] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def efforts(self) -> list[object]:
        """The effort each request carried at the top level of its body (``None``: no field)."""
        return [body.get(FIELD) for body in self.bodies]

    def answer(self, raw: bytes) -> tuple[int, str, bytes]:
        body = json.loads(raw)
        with self._lock:  # concurrent workers: keep ``raw`` and ``bodies`` index-aligned
            self.raw.append(raw)
            self.bodies.append(body)
            if self.when_effort is not None and FIELD in body:
                status, payload = self.when_effort()
            else:
                status, payload = self.script.pop(0) if self.script else _says("done")
        if isinstance(payload, dict):
            return status, "application/json", json.dumps(payload).encode()
        if body.get("stream"):
            sse = b"".join(
                f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in payload
            )
            return status, "text/event-stream", sse
        text = "".join(
            str(data["delta"].get("text", ""))  # type: ignore[union-attr]
            for name, data in payload
            if name == "content_block_delta"
        )
        message = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
        return status, "application/json", json.dumps(message).encode()


@contextmanager
def _serving(gateway: _Gateway) -> Iterator[_Gateway]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length", "0")))
            status, content_type, payload = gateway.answer(raw)
            self.send_response(status)
            self.send_header("content-type", content_type)
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    gateway.base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield gateway
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def gateway() -> Iterator[_Gateway]:
    with _serving(_Gateway()) as started:
        yield started


def _execution(gateway: _Gateway, effort: str = "", **settings: object) -> ExecutionSettings:
    """The user's setup: the anthropic provider pointed at a gateway, as a session resolves it."""
    config = AgenthiccConfig()
    execution = config.execution
    execution.provider = "anthropic"
    execution.model = MODEL
    execution.api_key = "sk-ant-gate"
    execution.base_url = gateway.base_url
    execution.llm_sdk_max_retries = 0
    execution.effort = effort
    for name, value in settings.items():
        setattr(execution, name, value)
    return execution


def _transport(execution: ExecutionSettings) -> object:
    """The transport a session builds: lauren-ai's ``AnthropicTransport`` and its own client."""
    transport = _build_transport(build_llm_config(execution))
    assert type(transport).__name__ == "AnthropicTransport"
    assert transport_provider(transport) == "anthropic"
    return transport


class _Live:
    """A mutable effort source standing in for the session's ``EffortState``."""

    def __init__(self, value: str) -> None:
        self.value = value

    def __call__(self) -> str:
        return self.value


def _setter(live: _Live, name: str, value: str):
    @tool(name=name)
    async def change() -> dict:
        """Change the live effort, as an immediate /effort does."""
        live.value = value
        return {"changed": True}

    return change


async def _turn(
    processor: EventProcessor,
    execution: ExecutionSettings,
    *,
    live_effort: Callable[[], str] | None = None,
    tools: list | None = None,
) -> None:
    """One top-level turn through the real runner, as a session sends it."""
    await _run_agent_turn(
        "Do the work.",
        runner=AgentRunnerBase(transport=_transport(execution)),
        processor=processor,
        session_memory=ShortTermMemory(),
        exec_cfg=execution,
        extra_tools=tools or [],
        live_effort=live_effort,
    )


def _without_effort(body: _Json) -> _Json:
    return {name: value for name, value in body.items() if name != FIELD}


def _assert_one_top_level_effort(gateway: _Gateway, index: int, value: str) -> None:
    assert gateway.bodies[index][FIELD] == value
    assert gateway.raw[index].count(f'"{FIELD}"'.encode()) == 1


# ── a top-level turn (the static path: headless, background, workflow phases) ──


@pytest.mark.parametrize(
    ("effort", "wire"),
    [("max", "max"), ("none", "none"), ("custom:Ultra.2", "Ultra.2")],
)
async def test_a_turn_sends_the_effort_as_one_top_level_body_field(
    running_processor: EventProcessor, gateway: _Gateway, effort: str, wire: str
) -> None:
    """The user's failure: before the fix this raised ``TypeError`` and sent nothing."""
    await _turn(running_processor, _execution(gateway))
    await _turn(running_processor, _execution(gateway, effort))

    plain, with_effort = gateway.bodies
    assert FIELD not in plain
    assert plain["stream"] is True and plain["model"] == MODEL
    _assert_one_top_level_effort(gateway, 1, wire)
    # Nothing else in the request changed.
    assert _without_effort(with_effort) == plain
    assert "output_config" not in with_effort and "thinking" not in with_effort


async def test_no_effort_sends_no_field_at_all(
    running_processor: EventProcessor, gateway: _Gateway
) -> None:
    await _turn(running_processor, _execution(gateway), live_effort=_Live(""))
    await _turn(running_processor, _execution(gateway))

    assert gateway.efforts() == [None, None]
    assert all(FIELD.encode() not in raw for raw in gateway.raw)


# ── the live path (a TUI turn reads the effort before each provider request) ───


async def test_a_change_typed_mid_turn_applies_from_the_next_request_and_clearing_removes_it(
    running_processor: EventProcessor, gateway: _Gateway
) -> None:
    live = _Live("low")
    gateway.script = [_calls("to_max"), _calls("to_custom"), _calls("clear"), _says("Done.")]

    await _turn(
        running_processor,
        _execution(gateway, "low"),
        live_effort=live,
        tools=[
            _setter(live, "to_max", "max"),
            _setter(live, "to_custom", "custom:Ultra.2"),
            _setter(live, "clear", ""),
        ],
    )

    # Request 1 was sent before any tool ran; each later one carries the value then in force.
    assert gateway.efforts() == ["low", "max", "Ultra.2", None]
    for index, value in enumerate(["low", "max", "Ultra.2"]):
        _assert_one_top_level_effort(gateway, index, value)
    assert FIELD.encode() not in gateway.raw[3]


async def test_an_effort_set_during_a_turn_that_started_with_none_is_added(
    running_processor: EventProcessor, gateway: _Gateway
) -> None:
    live = _Live("")
    gateway.script = [_calls("to_max"), _says("Done.")]

    await _turn(
        running_processor,
        _execution(gateway),
        live_effort=live,
        tools=[_setter(live, "to_max", "max")],
    )

    assert gateway.efforts() == [None, "max"]


async def test_the_wrapper_around_the_real_transport_rewrites_only_the_effort(
    gateway: _Gateway,
) -> None:
    """``LiveEffortTransport`` itself, wrapped directly around lauren-ai's transport."""
    execution = _execution(gateway)
    live = _Live("")
    transport = LiveEffortTransport(
        _transport(execution), baseline=execution.request_options, effort=live
    )

    for value in ("", "high", "custom:Ultra.2", ""):
        live.value = value
        stream = await transport.complete(
            [Message(role="user", content="hi")], model=MODEL, stream=True
        )
        assert "".join([chunk.delta or "" async for chunk in stream]) == "done"  # type: ignore[attr-defined]

    plain, high, custom, cleared = gateway.bodies
    assert gateway.efforts() == [None, "high", "Ultra.2", None]
    assert _without_effort(high) == plain and _without_effort(custom) == plain
    assert cleared == plain
    assert [raw.count(f'"{FIELD}"'.encode()) for raw in gateway.raw] == [0, 1, 1, 0]


# ── a configured extra_body ───────────────────────────────────────────────────


async def test_a_configured_extra_body_is_kept_and_merged_with_the_effort(
    running_processor: EventProcessor, gateway: _Gateway
) -> None:
    live = _Live("high")
    gateway.script = [_calls("clear"), _says("Done.")]
    options = RequestOptionSettings(extra_body={"vendor_trace": True, "metadata": {"user_id": "u"}})

    await _turn(
        running_processor,
        _execution(gateway, "high", request_options=options),
        live_effort=live,
        tools=[_setter(live, "clear", "")],
    )

    first, second = gateway.bodies
    assert (first["vendor_trace"], first["metadata"]) == (True, {"user_id": "u"})
    _assert_one_top_level_effort(gateway, 0, "high")
    assert (second["vendor_trace"], second["metadata"]) == (True, {"user_id": "u"})
    assert FIELD not in second


@pytest.mark.parametrize("live_source", [True, False])
async def test_the_effort_wins_over_a_configured_body_effort_and_clearing_restores_it(
    running_processor: EventProcessor, gateway: _Gateway, live_source: bool
) -> None:
    """The precedence rule: no duplicate error, the effort replaces the configured field."""
    options = RequestOptionSettings(extra_body={FIELD: "low", "vendor_trace": True})
    live = _Live("max")
    gateway.script = [_calls("clear"), _says("Done.")]

    await _turn(
        running_processor,
        _execution(gateway, "max", request_options=options),
        live_effort=live if live_source else None,
        tools=[_setter(live, "clear", "")],
    )

    # Without a live source the turn keeps the effort it started with.
    assert gateway.efforts() == ["max", "low" if live_source else "max"]
    assert all(raw.count(f'"{FIELD}"'.encode()) == 1 for raw in gateway.raw)
    assert all(body["vendor_trace"] is True for body in gateway.bodies)


# ── compaction (``/compact`` and the automatic one send the turn's options) ────


async def test_a_compaction_request_carries_the_effort_in_the_body(gateway: _Gateway) -> None:
    from agenthicc.memory.compactor import compact_memory_with_result

    execution = _execution(gateway, "high")
    transport = _transport(execution)
    memory = ShortTermMemory()
    for index in range(6):
        memory.add_user(f"question {index} " + "x" * 400)
        memory._messages.append(Message(role="assistant", content=f"answer {index} " + "y" * 400))
    gateway.script = [_says("## Summary\nThe user asked six questions.")] * 4

    await compact_memory_with_result(
        memory,
        transport,  # type: ignore[arg-type]
        model=MODEL,
        max_input_tokens=execution.effective_context_window(),
        max_completion_tokens=execution.max_completion_tokens,
        request_options=execution.turn_request_options(transport),
    )

    assert gateway.bodies, "the summariser sent no request"
    assert set(gateway.efforts()) == {"high"}
    assert all(raw.count(f'"{FIELD}"'.encode()) == 1 for raw in gateway.raw)


# ── subagent workers ──────────────────────────────────────────────────────────


def _pool(
    tmp_path: Path, runner_transport: object, *tasks: SubagentTask, **options: object
) -> SubagentPool:
    registry = SubagentTypeRegistry()
    registry.register(
        SubagentTypeSpec(
            name="explorer", allowed_tools=frozenset(), system_prompt="Report what you found."
        )
    )
    return SubagentPool(
        list(tasks),
        parent_runner=AgentRunnerBase(transport=runner_transport),
        parent_model=MODEL,
        tool_surface=ToolSurface(0, ()),
        registry=registry,
        transcript_root=tmp_path / "subagents",
        **options,  # type: ignore[arg-type]
    )


async def test_an_anthropic_worker_sends_its_own_effort_in_the_body(
    gateway: _Gateway, tmp_path: Path
) -> None:
    execution = _execution(gateway, "max")  # the session's effort, which a worker never inherits

    result = await _pool(
        tmp_path,
        _transport(execution),
        SubagentTask("task-0", "explorer", "Read the file", effort="high"),
        SubagentTask("task-1", "explorer", "Read the other file"),
        provider="anthropic",
        provider_options=execution.subagent_provider_options(),
    ).run()

    assert result.succeeded == 2
    # The two workers run concurrently, so the requests arrive in either order.
    assert sorted(gateway.efforts(), key=str) == [None, "high"]
    with_effort = gateway.efforts().index("high")
    _assert_one_top_level_effort(gateway, with_effort, "high")


async def test_an_anthropic_worker_retries_once_without_the_field_when_it_is_refused(
    gateway: _Gateway, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The endpoint rejects the unknown field; the retry must not carry it again."""
    execution = _execution(
        gateway, request_options=RequestOptionSettings(extra_body={"vendor_trace": True})
    )
    gateway.when_effort = _refuses_the_field

    result = await _pool(
        tmp_path,
        _transport(execution),
        SubagentTask("task-0", "explorer", "Read the file", effort="high"),
        provider="anthropic",
        provider_options=execution.subagent_provider_options(),
    ).run()

    assert result.succeeded == 1, result.text
    assert gateway.efforts() == ["high", None]
    refused, retried = gateway.bodies
    assert _without_effort(refused) == retried  # only the effort was taken out
    assert retried["vendor_trace"] is True
    assert "does not support reasoning effort 'high'" in caplog.text


async def test_a_worker_routed_to_an_anthropic_profile_uses_the_body_field(
    gateway: _Gateway, tmp_path: Path
) -> None:
    """The session is not on Anthropic; the worker's own transport decides the shape."""
    config = AgenthiccConfig()
    config.execution.provider = "openai"
    config.providers = {
        "gateway": ProviderProfile.from_mapping(
            "gateway",
            {
                "provider": "anthropic",
                "model": MODEL,
                "api_key": "sk-ant-gate",
                "base_url": gateway.base_url,
                "max_retries": 0,
            },
        )
    }
    router = ProviderRouter(config, ("gateway",), conversation_id="conv", environ={})
    session_transport = MockTransport()

    result = await _pool(
        tmp_path,
        session_transport,
        SubagentTask("task-0", "explorer", "Read the file", provider="gateway", effort="low"),
        provider="openai",
        provider_router=router,
    ).run()

    assert result.succeeded == 1, result.text
    assert session_transport.calls == []  # the worker never used the session's transport
    assert gateway.efforts() == ["low"]
    _assert_one_top_level_effort(gateway, 0, "low")
