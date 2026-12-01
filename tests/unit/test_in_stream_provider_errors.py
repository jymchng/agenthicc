"""A provider error reported inside a stream that began with HTTP 200 is retried and named.

A gateway that drops its upstream connection after the response began (``WebSocket stream
error: ... Connection reset without closing handshake``) sends an ``error`` event. The
Anthropic SDK raises it as ``APIStatusError`` carrying the status of the response, 200, and
lauren-ai wraps it in a plain ``TransportError``. Nothing then said it was transient, so one
dropped connection ended the turn as "failed unexpectedly" with no retry.
"""

from __future__ import annotations

import anthropic
import httpx
import pytest
from lauren_ai._exceptions import TransportError

from agenthicc.runners.agent_turn import _is_transient_network_error, _network_retry_reason
from agenthicc.runners.failure_kinds import (
    FailureKind,
    classify_turn_failure,
    is_transient_provider_error,
)
from agenthicc.runners.retry import RetryConfig, run_with_transport_retry
from agenthicc.tui.retry_episode import RetryCause, retry_cause

pytestmark = pytest.mark.unit

_DROPPED = (
    "WebSocket stream error: WebSocket protocol error: Connection reset without closing handshake"
)


def _stream_error(error_type: str, *, status: int = 200, message: str = _DROPPED) -> TransportError:
    """The exception a turn sees: lauren's wrapper around the SDK's in-stream error."""
    request = httpx.Request("POST", "https://gateway.example/v1/messages")
    body = {"type": "error", "error": {"type": error_type, "message": message}}
    sdk = anthropic.APIStatusError(
        str(body), response=httpx.Response(status, request=request), body=body
    )
    wrapped = TransportError(str(sdk), status_code=status, provider="anthropic", cause=sdk)
    wrapped.__cause__ = sdk
    return wrapped


@pytest.mark.parametrize(
    "error_type",
    ["api_error", "overloaded_error", "timeout_error", "rate_limit_error", "server_error"],
)
def test_a_transient_error_type_in_a_200_stream_is_retried(error_type: str) -> None:
    error = _stream_error(error_type)

    assert is_transient_provider_error(error)
    assert _is_transient_network_error(error)


@pytest.mark.parametrize(
    "error_type",
    ["invalid_request_error", "authentication_error", "permission_error", "not_found_error"],
)
def test_a_permanent_error_type_in_a_200_stream_is_not_retried(error_type: str) -> None:
    error = _stream_error(error_type)

    assert not is_transient_provider_error(error)
    assert not _is_transient_network_error(error)


def test_a_client_error_status_wins_over_a_transient_sounding_type() -> None:
    # A 400 that names ``api_error`` is the provider rejecting this request, not an outage.
    error = _stream_error("api_error", status=400)

    assert not is_transient_provider_error(error)


def test_an_error_without_a_provider_body_is_not_guessed_transient() -> None:
    assert not is_transient_provider_error(TransportError("boom", provider="anthropic"))
    assert not is_transient_provider_error(RuntimeError("boom"))


def test_the_final_failure_is_named_for_what_it_was_and_not_called_unexpected() -> None:
    assert classify_turn_failure(_stream_error("api_error")) is FailureKind.OVERLOADED
    assert classify_turn_failure(_stream_error("timeout_error")) is FailureKind.TIMEOUT
    assert classify_turn_failure(_stream_error("overloaded_error")) is FailureKind.OVERLOADED


def test_the_retry_notice_names_the_dropped_connection_not_an_unknown_cause() -> None:
    error = _stream_error("api_error")
    reason = _network_retry_reason(error)

    assert reason == "Connection interrupted"
    # The status of a response that began fine is not the cause; the reason is.
    assert retry_cause("network_retry", {"status_code": 200, "reason": reason}) is (
        RetryCause.NETWORK
    )
    # A failing status still decides first.
    assert retry_cause("network_retry", {"status_code": 429, "reason": reason}) is (
        RetryCause.RATE_LIMITED
    )


async def test_a_dropped_stream_is_retried_and_the_turn_then_completes() -> None:
    attempts: list[int] = []
    notices: list[tuple[int, str]] = []

    async def turn() -> None:
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            raise _stream_error("api_error")

    await run_with_transport_retry(
        turn,
        config=RetryConfig(max_retries=5, base_delay_s=0.0, jitter=False),
        on_retry=lambda attempt, limit, delay, exc: notices.append((attempt, type(exc).__name__)),
    )

    assert attempts == [1, 2, 3]
    assert notices == [(1, "TransportError"), (2, "TransportError")]


async def test_a_permanent_in_stream_error_is_not_retried() -> None:
    attempts: list[int] = []

    async def turn() -> None:
        attempts.append(1)
        raise _stream_error("invalid_request_error", message="messages: text content is empty")

    with pytest.raises(TransportError):
        await run_with_transport_retry(
            turn, config=RetryConfig(max_retries=5, base_delay_s=0.0, jitter=False)
        )

    assert attempts == [1]


# ── the one exception-chain walker ───────────────────────────────────────────


def test_the_chain_reaches_the_sdk_error_after_a_runner_replaced_the_raise_chain() -> None:
    from agenthicc.runners.failure_kinds import exception_chain

    wrapped = _stream_error("api_error")
    sdk = wrapped.cause
    assert sdk is not None

    class _Interrupted(Exception):
        """Stands in for lauren-ai's ``_StreamAttemptInterrupted``."""

    try:
        try:
            raise _Interrupted("attempt interrupted") from wrapped
        except _Interrupted as interrupted:
            raise wrapped from interrupted  # what lauren-ai's stream loop does
    except TransportError as raised:
        error = raised

    # Python's own chain no longer holds the SDK error; lauren-ai's attribute does.
    assert error.__cause__ is not sdk and error.__context__ is not sdk
    chain = exception_chain(error)
    assert chain[0] is error and sdk in chain
    assert len(chain) == len({id(item) for item in chain})  # a cycle is walked once
    assert is_transient_provider_error(error)
    assert classify_turn_failure(error) is FailureKind.OVERLOADED


def test_the_chain_is_bounded_and_ignores_a_cause_that_is_not_an_exception() -> None:
    from agenthicc.runners.failure_kinds import exception_chain

    class _Odd(Exception):
        cause = "not an exception"

    head: BaseException = _Odd("0")
    current = head
    for index in range(1, 20):
        nxt = RuntimeError(str(index))
        current.__cause__ = nxt
        current = nxt

    chain = exception_chain(head)
    assert chain[0] is head and len(chain) == 8
