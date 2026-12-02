"""TUX-08 §2.1: a fixed failure kind for every provider/turn failure, from real SDK errors."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
from collections.abc import Callable

import anthropic
import httpx
import openai
import pytest

from agenthicc.runners.failure_kinds import (
    FAILURE_ATTRIBUTE,
    FAILURE_FIELDS,
    MESSAGE_PREFIXES,
    FailureKind,
    classify_turn_failure,
    failure_copy,
    failure_host,
    failure_payload,
    failure_reason,
    protocol_failure_package,
    reported_failure,
)
from agenthicc.tui.diagnostics import diagnostics_log_path

pytestmark = pytest.mark.unit

_ANTHROPIC = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
_OPENAI = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def _anthropic_status(status: int, error_type: str, message: str) -> anthropic.APIStatusError:
    """The SDK's own status-to-class mapping, so every class is the real one."""
    response = httpx.Response(
        status,
        request=_ANTHROPIC,
        json={"type": "error", "error": {"type": error_type, "message": message}},
    )
    client = anthropic.Anthropic(api_key="sk-ant-test")
    return client._make_status_error(message, body=response.json(), response=response)


def _openai_status(
    status: int, message: str, error_type: str = "", code: str | None = None
) -> openai.APIStatusError:
    body = {"message": message, "type": error_type, "code": code}
    response = httpx.Response(status, request=_OPENAI, json={"error": body})
    client = openai.OpenAI(api_key="sk-test")
    return client._make_status_error(message, body=body, response=response)


def _anthropic_missing_key() -> BaseException:
    """The real error the installed Anthropic SDK raises with no key at all."""
    saved = {
        name: os.environ.pop(name, None) for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    }
    try:
        client = anthropic.AsyncAnthropic(api_key=None)

        async def call() -> None:
            await client.messages.create(
                model="claude-x", max_tokens=1, messages=[{"role": "user", "content": "hi"}]
            )

        try:
            asyncio.run(call())
        except Exception as exc:  # noqa: BLE001 - the SDK's exact type is under test
            return exc
        raise AssertionError("the Anthropic SDK accepted a request without a key")
    finally:
        for name, value in saved.items():
            if value is not None:
                os.environ[name] = value


def _openai_missing_key() -> BaseException:
    saved = {name: os.environ.pop(name, None) for name in ("OPENAI_API_KEY", "OPENAI_ADMIN_KEY")}
    try:
        try:
            openai.OpenAI(api_key=None)
        except Exception as exc:  # noqa: BLE001 - the SDK's exact type is under test
            return exc
        raise AssertionError("the OpenAI SDK built a client without a key")
    finally:
        for name, value in saved.items():
            if value is not None:
                os.environ[name] = value


def _sdk_protocol_error() -> BaseException:
    """The real error the Anthropic SDK's stream accumulator raises on a response without usage."""
    from anthropic.lib.streaming import _messages

    start = {
        "type": "message_start",
        "message": {
            "id": "m",
            "type": "message",
            "role": "assistant",
            "model": "x",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    }
    snapshot = _messages.accumulate_event(event=start, current_snapshot=None)  # type: ignore[arg-type]
    delta = {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}}
    try:
        _messages.accumulate_event(event=delta, current_snapshot=snapshot)  # type: ignore[arg-type]
    except AttributeError as exc:
        return exc
    raise AssertionError("the SDK accepted a message_delta without usage")


def _wrapped(cause: BaseException, status: int | None = None) -> BaseException:
    """The lauren-ai transport wrapper the agent turn actually sees."""
    from lauren_ai._exceptions import TransientTransportError, TransportError

    cls = TransientTransportError if status in (429, 529) or status is None else TransportError
    error = cls(str(cause), status_code=status, provider="anthropic", cause=cause)
    return error


CASES: list[tuple[str, BaseException, FailureKind]] = [
    # missing credentials: no type, no status → the fixed prefix allow-list
    ("anthropic no key", _anthropic_missing_key(), FailureKind.MISSING_CREDENTIALS),
    ("openai no key", _openai_missing_key(), FailureKind.MISSING_CREDENTIALS),
    # rejected credentials
    (
        "anthropic 401",
        _anthropic_status(401, "authentication_error", "invalid x-api-key"),
        FailureKind.REJECTED_CREDENTIALS,
    ),
    (
        "anthropic 403",
        _anthropic_status(403, "permission_error", "no access"),
        FailureKind.REJECTED_CREDENTIALS,
    ),
    (
        "openai 401",
        _openai_status(401, "Incorrect API key", "invalid_request_error", "invalid_api_key"),
        FailureKind.REJECTED_CREDENTIALS,
    ),
    # rate limited
    (
        "anthropic 429",
        _anthropic_status(429, "rate_limit_error", "slow down"),
        FailureKind.RATE_LIMITED,
    ),
    (
        "openai 429",
        _openai_status(429, "Rate limit reached", "requests", "rate_limit_exceeded"),
        FailureKind.RATE_LIMITED,
    ),
    # overloaded
    (
        "anthropic 529",
        _anthropic_status(529, "overloaded_error", "Overloaded"),
        FailureKind.OVERLOADED,
    ),
    ("openai 503", _openai_status(503, "The server is overloaded"), FailureKind.OVERLOADED),
    # context too long
    (
        "anthropic 400 prompt too long",
        _anthropic_status(
            400, "invalid_request_error", "prompt is too long: 210000 tokens > 200000 maximum"
        ),
        FailureKind.CONTEXT_TOO_LONG,
    ),
    (
        "openai 400 context_length_exceeded",
        _openai_status(
            400, "maximum context length", "invalid_request_error", "context_length_exceeded"
        ),
        FailureKind.CONTEXT_TOO_LONG,
    ),
    # model not found
    (
        "anthropic 404",
        _anthropic_status(404, "not_found_error", "model: claude-x"),
        FailureKind.MODEL_NOT_FOUND,
    ),
    (
        "openai 404",
        _openai_status(404, "The model does not exist", "invalid_request_error", "model_not_found"),
        FailureKind.MODEL_NOT_FOUND,
    ),
    # billing
    (
        "anthropic 400 credit",
        _anthropic_status(
            400, "invalid_request_error", "Your credit balance is too low to access the API."
        ),
        FailureKind.BILLING,
    ),
    (
        "openai 429 insufficient_quota",
        _openai_status(429, "You exceeded your quota", "insufficient_quota", "insufficient_quota"),
        FailureKind.BILLING,
    ),
    (
        "openai 402",
        _openai_status(402, "Payment required"),
        FailureKind.BILLING,
    ),
    # network
    ("anthropic connection", anthropic.APIConnectionError(request=_ANTHROPIC), FailureKind.NETWORK),
    ("openai connection", openai.APIConnectionError(request=_OPENAI), FailureKind.NETWORK),
    ("httpx connect", httpx.ConnectError("refused", request=_ANTHROPIC), FailureKind.NETWORK),
    ("tls", ssl.SSLError("certificate verify failed"), FailureKind.NETWORK),
    # timeout
    ("anthropic timeout", anthropic.APITimeoutError(request=_ANTHROPIC), FailureKind.TIMEOUT),
    ("openai timeout", openai.APITimeoutError(request=_OPENAI), FailureKind.TIMEOUT),
    ("httpx read timeout", httpx.ReadTimeout("timed out", request=_ANTHROPIC), FailureKind.TIMEOUT),
    # cancelled
    ("cancelled", asyncio.CancelledError(), FailureKind.CANCELLED),
    # a response the SDK could not read
    ("sdk accumulator", _sdk_protocol_error(), FailureKind.PROVIDER_PROTOCOL),
    # internal
    ("value error", ValueError("bad"), FailureKind.INTERNAL),
    ("type error", TypeError("unsupported operand"), FailureKind.INTERNAL),
]


@pytest.mark.parametrize(("label", "error", "kind"), CASES, ids=[case[0] for case in CASES])
def test_each_real_sdk_exception_has_its_kind(
    label: str, error: BaseException, kind: FailureKind
) -> None:
    assert classify_turn_failure(error, "anthropic") is kind, label


@pytest.mark.parametrize(
    ("label", "error", "kind"),
    [case for case in CASES if case[2] is not FailureKind.CANCELLED],
    ids=[case[0] for case in CASES if case[2] is not FailureKind.CANCELLED],
)
def test_the_lauren_transport_wrapper_keeps_the_kind(
    label: str, error: BaseException, kind: FailureKind
) -> None:
    status = getattr(error, "status_code", None)
    assert classify_turn_failure(_wrapped(error, status), "anthropic") is kind, label


def test_every_kind_is_covered_by_a_real_exception() -> None:
    # The ChatGPT plan kinds (PRD-268) have their own table in test_chatgpt_errors.py.
    plan_kinds = {kind for kind in FailureKind if kind.value.startswith("plan_")}
    assert {case[2] for case in CASES} == set(FailureKind) - plan_kinds


def test_the_prefix_allow_list_matches_the_installed_sdks_wording() -> None:
    """A provider SDK that rewords its error fails here, not in front of the user."""
    for error in (_anthropic_missing_key(), _openai_missing_key()):
        head = str(error).strip().strip("\"'").casefold()
        assert any(
            head.startswith(prefix) for prefix in MESSAGE_PREFIXES[FailureKind.MISSING_CREDENTIALS]
        ), head


def test_messages_match_only_as_a_fixed_prefix() -> None:
    assert classify_turn_failure(RuntimeError("rate limit"), "anthropic") is FailureKind.INTERNAL
    assert (
        classify_turn_failure(
            RuntimeError("tool said: could not resolve authentication method"), "anthropic"
        )
        is FailureKind.INTERNAL
    )
    assert (
        classify_turn_failure(TypeError("Could not resolve authentication method."), "anthropic")
        is FailureKind.MISSING_CREDENTIALS
    )


def test_the_copy_is_agenthicc_text_with_values_substituted(tmp_path: object) -> None:
    missing = failure_copy(FailureKind.MISSING_CREDENTIALS, provider="anthropic")
    assert missing.message == "No API key for anthropic."
    assert missing.action.hint == "Set ANTHROPIC_API_KEY, or run /model to switch provider."
    assert missing.action.commands == ("/model",)

    rejected = failure_copy(FailureKind.REJECTED_CREDENTIALS, provider="anthropic", profile="work")
    assert rejected.message == ("anthropic rejected the API key (ANTHROPIC_API_KEY, profile work).")

    limited = failure_copy(
        FailureKind.RATE_LIMITED,
        provider="anthropic",
        gave_up="gave up after 3 attempts over 2m 5s (34 requests)",
        retry_after_s=40,
    )
    assert limited.message == (
        "Rate limited by anthropic; gave up after 3 attempts over 2m 5s (34 requests)."
    )
    assert limited.action.hint == "Wait 40 s, then send the message again."

    long = failure_copy(FailureKind.CONTEXT_TOO_LONG, provider="anthropic", model="opus-4.8")
    assert long.message == "The conversation is longer than opus-4.8's context."
    assert long.action.commands == ("/compact",)

    assert (
        failure_copy(FailureKind.MODEL_NOT_FOUND, provider="anthropic", model="claude-x").message
        == "anthropic has no model named claude-x."
    )
    assert (
        failure_copy(FailureKind.NETWORK, provider="anthropic", host="api.anthropic.com").message
        == "Cannot reach api.anthropic.com."
    )
    assert (
        failure_copy(FailureKind.TIMEOUT, provider="anthropic", timeout_s=600).message
        == "anthropic did not answer in 600 s."
    )
    internal = failure_copy(
        FailureKind.INTERNAL,
        provider="anthropic",
        exception_type="TypeError",
        log_path=diagnostics_log_path("abc"),
    )
    assert internal.message == "The turn failed unexpectedly (TypeError)."
    assert (
        internal.action.hint == "Run /logs to see the diagnostics log at ~/.agenthicc/logs/abc.log."
    )


def test_the_host_comes_from_the_request_object_not_the_message() -> None:
    error = anthropic.APIConnectionError(message="api.evil.example down", request=_ANTHROPIC)
    assert failure_host(error) == "api.anthropic.com"
    assert failure_host(ValueError("api.anthropic.com")) == ""


def test_the_payload_never_contains_the_matched_sdk_text() -> None:
    error = _anthropic_missing_key()
    kind = classify_turn_failure(error, "anthropic")
    payload = failure_payload(failure_copy(kind, provider="anthropic"))
    assert payload["kind"] == "missing_credentials"
    assert "resolve authentication" not in json.dumps(payload).casefold()


def test_a_reported_failure_is_found_through_wrapping_exceptions() -> None:
    inner = TypeError("secret provider text")
    inner.__dict__[FAILURE_ATTRIBUTE] = {"kind": "internal", "message": "The turn failed."}
    try:
        try:
            raise inner
        except TypeError as exc:
            raise RuntimeError("workflow wrapper") from exc
    except RuntimeError as outer:
        assert reported_failure(outer) == {"kind": "internal", "message": "The turn failed."}
        assert failure_reason(outer) == "The turn failed."
    assert failure_reason(ValueError("plain")) == "ValueError: plain"
    assert reported_failure(ValueError("plain")) is None


# ── a response the provider SDK could not read ──────────────────────────────


def _no_callback() -> None:
    return None


def _raised_in(
    module: str,
    body: str,
    error: type[BaseException] = AttributeError,
    callback: Callable[[], None] = _no_callback,
) -> BaseException:
    """An *error* raised by code whose module is *module* (a stand-in for an SDK frame)."""
    code = compile(f"def run(callback):\n{body}\n", f"{module}.py", "exec")
    namespace: dict[str, object] = {"__name__": module}
    exec(code, namespace)
    function = namespace["run"]
    assert callable(function)
    try:
        function(callback)
    except error as exc:
        return exc
    raise AssertionError("not raised")


@pytest.mark.parametrize("package", ["anthropic", "openai", "litellm", "ollama"])
@pytest.mark.parametrize("error", [AttributeError, TypeError, KeyError, ValueError])
def test_an_error_raised_inside_an_sdk_package_is_a_protocol_failure(
    package: str, error: type[BaseException]
) -> None:
    exc = _raised_in(f"{package}.lib.parse", f"    raise {error.__name__}('x')", error)
    assert protocol_failure_package(exc) == package
    assert classify_turn_failure(exc, package) is FailureKind.PROVIDER_PROTOCOL


def test_an_error_raised_in_agenthicc_code_stays_internal() -> None:
    exc = _raised_in("agenthicc.runners.agent_turn", "    raise AttributeError('x')")
    assert classify_turn_failure(exc, "anthropic") is FailureKind.INTERNAL
    assert protocol_failure_package(exc) == ""
    # lauren-ai is not a provider SDK either: its bugs are ours to fix, not the provider's.
    assert (
        classify_turn_failure(
            _raised_in("lauren_ai._transport", "    raise AttributeError('x')"), "anthropic"
        )
        is FailureKind.INTERNAL
    )


def test_an_sdk_frame_further_out_does_not_make_agenthicc_code_a_protocol_failure() -> None:
    """The SDK called a callback of ours and ours raised: the innermost frame decides."""

    def ours() -> None:
        raise AttributeError("raised by a callback agenthicc handed the SDK")

    sdk = _raised_in("anthropic.lib.hooks", "    callback()", AttributeError, ours)
    assert classify_turn_failure(sdk, "anthropic") is FailureKind.INTERNAL


def test_standard_library_and_parser_frames_under_an_sdk_frame_still_count() -> None:
    exc = _raised_in("openai._response", "    import json\n    json.loads('{')", ValueError)
    assert type(exc).__name__ == "JSONDecodeError"
    assert protocol_failure_package(exc) == "openai"
    import pydantic

    class Model(pydantic.BaseModel):
        count: int

    try:
        Model.model_validate({"count": "not a number"})
    except pydantic.ValidationError as validation:
        assert protocol_failure_package(validation) == ""  # raised by our own caller, not an SDK


def test_the_sdks_own_errors_keep_their_kind() -> None:
    """A missing key is a TypeError from inside the SDK, and is still missing credentials."""
    assert classify_turn_failure(_anthropic_missing_key(), "anthropic") is (
        FailureKind.MISSING_CREDENTIALS
    )
    assert protocol_failure_package(_anthropic_missing_key()) == ""
    assert classify_turn_failure(_anthropic_status(429, "rate_limit_error", "x")) is (
        FailureKind.RATE_LIMITED
    )


def test_an_error_type_the_sdk_does_not_use_for_a_bad_response_is_not_a_protocol_failure() -> None:
    exc = _raised_in("anthropic.lib.parse", "    raise RuntimeError('x')", RuntimeError)
    assert classify_turn_failure(exc, "anthropic") is FailureKind.INTERNAL


def test_the_protocol_copy_names_the_provider_the_log_and_the_base_url() -> None:
    copy = failure_copy(
        FailureKind.PROVIDER_PROTOCOL,
        provider="anthropic",
        exception_type="AttributeError",
        raised_at="anthropic/lib/streaming/_messages.py:522 in accumulate_event",
        log_path=diagnostics_log_path("abc"),
    )
    assert copy.message == (
        "anthropic sent a response the SDK could not read (a non-conforming provider or proxy?), "
        "raised at anthropic/lib/streaming/_messages.py:522 in accumulate_event."
    )
    assert copy.action.commands == ("/logs",)
    assert "base_url" in copy.action.hint
    assert copy.action.hint.endswith("~/.agenthicc/logs/abc.log.")
    assert failure_copy(FailureKind.PROVIDER_PROTOCOL, provider="").message.startswith(
        "the provider sent a response"
    )


def test_a_non_conforming_response_is_never_retried() -> None:
    """It fails identically each time, so neither retry budget is spent on it."""
    from agenthicc.runners.agent_turn import (
        _is_irrecoverable_provider_error,
        _is_permanent_error,
        _is_transient_network_error,
    )

    plain = _sdk_protocol_error()
    wrapped = _wrapped(_sdk_protocol_error(), None)  # lauren-ai's "transient" wrapper
    assert classify_turn_failure(wrapped, "anthropic") is FailureKind.PROVIDER_PROTOCOL
    for error in (plain, wrapped):
        assert _is_transient_network_error(error) is False
        assert _is_irrecoverable_provider_error(error) is False
        assert _is_permanent_error(error) is True


async def test_the_transport_retry_helper_runs_a_non_conforming_response_once() -> None:
    from agenthicc.runners.retry import RetryConfig, run_with_transport_retry

    calls = 0

    async def turn() -> None:
        nonlocal calls
        calls += 1
        raise _wrapped(_sdk_protocol_error(), None)

    with pytest.raises(BaseException) as raised:
        await run_with_transport_retry(
            turn,
            config=RetryConfig(
                max_retries=5, irrecoverable_error_max_retries=5, base_delay_s=0.0, jitter=False
            ),
        )
    assert classify_turn_failure(raised.value, "anthropic") is FailureKind.PROVIDER_PROTOCOL
    assert calls == 1


def test_the_payload_carries_identifiers_for_every_owner() -> None:
    copy = failure_copy(FailureKind.INTERNAL, provider="anthropic", exception_type="TypeError")
    bare = failure_payload(copy)
    assert set(bare) == {"kind", "message", "action"}
    full = failure_payload(copy, raised_at="pkg/mod.py:1 in f", caused_by="KeyError < ValueError")
    assert full["raised_at"] == "pkg/mod.py:1 in f"
    assert full["caused_by"] == "KeyError < ValueError"
    assert set(full) <= set(FAILURE_FIELDS)
