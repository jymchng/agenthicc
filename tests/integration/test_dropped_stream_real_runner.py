"""A stream the provider drops is retried, through lauren-ai's real stream runner.

The gateway reports the drop as an ``error`` event inside a stream that began with HTTP 200.
The Anthropic SDK raises ``APIStatusError`` (status 200) and lauren-ai's transport wraps it in
``TransportError(cause=sdk_error)``. lauren-ai's runner then re-raises that error from its own
``_StreamAttemptInterrupted``, which **replaces** ``__cause__`` and ``__context__``: the SDK
error, and with it the provider's ``api_error`` type, is reachable only through lauren-ai's
``cause`` attribute. A fix that was tested on a hand-built ``__cause__`` chain did not survive
that, so these tests go through the real runner.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace

import anthropic
import httpx
import pytest
from lauren_ai._agents._runner import AgentRunnerBase
from lauren_ai._config import LLMConfig
from lauren_ai._exceptions import TransportError
from lauren_ai._memory import ShortTermMemory
from lauren_ai._transport import CompletionChunk, TokenUsage
from lauren_ai._transport._anthropic import AnthropicTransport
from lauren_ai._transport._mock import MockTransport

from agenthicc.config import AgenthiccConfig
from agenthicc.kernel.processor import EventProcessor
from agenthicc.runners.agent_turn import _is_transient_network_error, _run_agent_turn
from agenthicc.runners.failure_kinds import FailureKind, classify_turn_failure

pytestmark = pytest.mark.integration

_DROPPED = (
    "WebSocket stream error: WebSocket protocol error: Connection reset without closing handshake"
)


def _in_stream_error(error_type: str) -> TransportError:
    """What lauren-ai's Anthropic transport raises for an ``error`` event in a 200 stream."""
    body = {"type": "error", "error": {"type": error_type, "message": _DROPPED}}
    request = httpx.Request("POST", "http://127.0.0.1:18765/v1/messages")
    sdk = anthropic.AsyncAnthropic(api_key="test")._make_status_error(
        f"{body}", body=body, response=httpx.Response(200, request=request)
    )
    transport = AnthropicTransport(LLMConfig.for_anthropic(model="m", api_key="test"))
    classified = transport._classify_exception(sdk)
    assert isinstance(classified, TransportError)
    return classified


class _DroppingTransport(MockTransport):
    """Streams some text and drops the stream on its first *drops* requests, then answers."""

    def __init__(self, *, drops: int, error_type: str = "api_error") -> None:
        super().__init__()
        self._drops = drops
        self._error_type = error_type
        self.requests = 0
        self.seen: list[BaseException] = []

    async def complete(self, *args: object, **kwargs: object) -> AsyncIterator[CompletionChunk]:
        self.requests += 1
        return self._broken() if self.requests <= self._drops else self._whole()

    async def _broken(self) -> AsyncIterator[CompletionChunk]:
        yield CompletionChunk(delta="A partial ")
        raise _in_stream_error(self._error_type)

    async def _whole(self) -> AsyncIterator[CompletionChunk]:
        yield CompletionChunk(delta="Done.")
        yield CompletionChunk(
            delta="", stop_reason="end_turn", usage=TokenUsage(input_tokens=3, output_tokens=1)
        )


async def _turn(processor: EventProcessor, transport: MockTransport) -> None:
    cfg = AgenthiccConfig()
    execution = replace(cfg.execution, transport_retry_base_delay_s=0.0)
    await _run_agent_turn(
        "Say done.",
        runner=AgentRunnerBase(transport=transport),
        processor=processor,
        session_memory=ShortTermMemory(),
        exec_cfg=execution,
    )


async def test_a_stream_the_provider_drops_twice_is_retried_and_the_turn_completes(
    running_processor: EventProcessor,
) -> None:
    transport = _DroppingTransport(drops=2)

    await _turn(running_processor, transport)

    assert transport.requests == 3


async def test_the_error_the_real_runner_raises_is_seen_as_transient_and_named(
    running_processor: EventProcessor,
) -> None:
    # No retry budget, so the error the turn ends with is the one the runner raised.
    transport = _DroppingTransport(drops=99)
    cfg = AgenthiccConfig()
    execution = replace(cfg.execution, transport_max_retries=0)

    with pytest.raises(TransportError) as raised:
        await _run_agent_turn(
            "Say done.",
            runner=AgentRunnerBase(transport=transport),
            processor=running_processor,
            session_memory=ShortTermMemory(),
            exec_cfg=execution,
        )

    error = raised.value
    # The shape that defeated the first fix: the SDK error is no longer the ``__cause__``.
    assert not isinstance(error.__cause__, anthropic.APIStatusError)
    assert isinstance(error.cause, anthropic.APIStatusError)
    assert _is_transient_network_error(error)
    assert classify_turn_failure(error) is FailureKind.OVERLOADED


async def test_a_permanent_error_in_a_stream_is_not_retried(
    running_processor: EventProcessor,
) -> None:
    transport = _DroppingTransport(drops=99, error_type="invalid_request_error")

    with pytest.raises(TransportError):
        await _turn(running_processor, transport)

    assert transport.requests == 1
