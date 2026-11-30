"""PRD-268 section 6.9: every ChatGPT plan failure maps to one kind, one copy, one retry rule.

The exceptions are the real ones: the OpenAI SDK's own status errors, lauren-ai's wrappers
(``_classify_openai_exception`` with the ``openai_responses`` label) and its in-stream error
(``_error_for``). The usage-limit body was never observed live; its row is built from the
code OpenAI documents.
"""

from __future__ import annotations

import httpx
import openai
import pytest
from lauren_ai._transport._openai import _classify_openai_exception
from lauren_ai._transport._openai_responses import _error_for

from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTPersistError,
    ChatGPTPlanError,
    ChatGPTReauthenticationRequired,
    ChatGPTRefreshError,
    plan_error_of,
)
from agenthicc.runners.agent_turn import (
    _is_irrecoverable_provider_error,
    _is_permanent_error,
    _is_transient_network_error,
)
from agenthicc.runners.failure_kinds import (
    FailureKind,
    classify_turn_failure,
    failure_copy,
    plan_failure_detail,
)

pytestmark = pytest.mark.unit

_REQUEST = httpx.Request("POST", "https://api.openai.com/v1/responses")
_PREFIX = "subscription_sharing_"


def _status(status: int, body: dict[str, object]) -> openai.APIStatusError:
    """The SDK's own mapping of a status and a JSON body, as ``responses.create`` raises it."""
    response = httpx.Response(status, request=_REQUEST, json=body)
    client = openai.OpenAI(api_key="sk-test")
    inner = body.get("error", body)
    return client._make_status_error(str(body), body=inner, response=response)


def _wrapped(status: int, body: dict[str, object]) -> BaseException:
    """What lauren-ai's Responses transport raises for that answer."""
    wrapped = _classify_openai_exception(_status(status, body), provider="openai_responses")
    assert wrapped is not None
    return wrapped


def _error(code: str, **extra: object) -> dict[str, object]:
    return {"error": {"code": code, "message": "m", **extra}}


#: (label, exception, failure kind, retryable, param)
ROWS: list[tuple[str, BaseException, FailureKind, bool, str]] = [
    (
        "user_not_eligible",
        _wrapped(403, _error(f"{_PREFIX}user_not_eligible")),
        FailureKind.PLAN_NOT_ELIGIBLE,
        False,
        "",
    ),
    (
        "usage_limit_exceeded",
        _wrapped(429, _error(f"{_PREFIX}usage_limit_exceeded")),
        FailureKind.PLAN_USAGE_LIMIT,
        False,
        "",
    ),
    (
        "usage_unavailable",
        _wrapped(503, _error(f"{_PREFIX}usage_unavailable")),
        FailureKind.OVERLOADED,
        True,
        "",
    ),
    (
        "user_unavailable",
        _wrapped(503, _error(f"{_PREFIX}user_unavailable")),
        FailureKind.OVERLOADED,
        True,
        "",
    ),
    (
        "unsupported_capability",
        _wrapped(400, _error(f"{_PREFIX}unsupported_capability", param="tools")),
        FailureKind.PLAN_UNSUPPORTED,
        False,
        "tools",
    ),
    (
        "invalid_user",
        _wrapped(401, _error(f"{_PREFIX}invalid_user")),
        FailureKind.PLAN_REAUTH,
        False,
        "",
    ),
    (
        "401 before a stream",
        _wrapped(401, _error("invalid_token")),
        FailureKind.PLAN_REAUTH,
        False,
        "",
    ),
    ("403 before a stream", _wrapped(403, {"detail": "no"}), FailureKind.PLAN_FORBIDDEN, False, ""),
    (
        "503 without a code",
        _wrapped(503, {"detail": "down"}),
        FailureKind.OVERLOADED,
        True,
        "",
    ),
    (
        "rate limit without a plan code",
        _wrapped(429, _error("rate_limit_exceeded")),
        FailureKind.RATE_LIMITED,
        True,
        "",
    ),
    # The two 400 shapes the live probe recorded.
    (
        "unsupported effort",
        _wrapped(
            400,
            _error(
                "unsupported_value",
                param="reasoning.effort",
                type="invalid_request_error",
            ),
        ),
        FailureKind.PLAN_UNSUPPORTED,
        False,
        "reasoning.effort",
    ),
    (
        "temperature (a detail body)",
        _wrapped(400, {"detail": "Unsupported parameter: temperature"}),
        FailureKind.PLAN_UNSUPPORTED,
        False,
        "temperature",
    ),
    # In-stream failures and the token source.
    (
        "stream usage limit",
        _error_for(f"{_PREFIX}usage_limit_exceeded", "limit"),
        FailureKind.PLAN_USAGE_LIMIT,
        False,
        "",
    ),
    (
        "stream rate limit",
        _error_for("rate_limit_exceeded", "slow"),
        FailureKind.RATE_LIMITED,
        True,
        "",
    ),
    (
        "stream server error",
        _error_for("server_error", "oops"),
        FailureKind.OVERLOADED,
        True,
        "",
    ),
    (
        "signed out",
        ChatGPTReauthenticationRequired("out", code="signed_out"),
        FailureKind.PLAN_SIGNED_OUT,
        False,
        "",
    ),
    (
        "plan usage off",
        ChatGPTReauthenticationRequired("off", code="plan_usage_disabled"),
        FailureKind.PLAN_USAGE_DISABLED,
        False,
        "",
    ),
    (
        "terminal refresh code",
        ChatGPTReauthenticationRequired("gone", code="refresh_token_reused"),
        FailureKind.PLAN_REAUTH,
        False,
        "",
    ),
    (
        "rotation not persisted",
        ChatGPTPersistError("disk", code="refresh_persist_failed"),
        FailureKind.PLAN_REAUTH,
        False,
        "",
    ),
    (
        "refresh network failure",
        ChatGPTRefreshError("net", code="network"),
        FailureKind.NETWORK,
        True,
        "",
    ),
    (
        "refresh 5xx",
        ChatGPTRefreshError("down", code="http_503"),
        FailureKind.OVERLOADED,
        True,
        "",
    ),
]


@pytest.mark.parametrize(
    ("label", "error", "kind", "retryable", "param"), ROWS, ids=[row[0] for row in ROWS]
)
def test_prd268_error_codes_map_to_failure_kinds(
    label: str, error: BaseException, kind: FailureKind, retryable: bool, param: str
) -> None:
    plan = plan_error_of(error)
    assert isinstance(plan, ChatGPTPlanError), label
    assert plan.kind == kind.value and plan.retryable is retryable and plan.param == param
    assert classify_turn_failure(error, "chatgpt") is kind
    # The chain alone identifies the plan: no provider name is needed.
    assert classify_turn_failure(error, "") is kind
    assert plan_failure_detail(error, "chatgpt") == (
        param if kind is FailureKind.PLAN_UNSUPPORTED else ""
    )
    # The retry classifiers agree with the typed error, and a 4xx never consumes PRD-198's budget.
    assert _is_transient_network_error(error) is retryable
    assert _is_irrecoverable_provider_error(error) is False
    assert _is_permanent_error(error) is (not retryable)


def test_prd268_every_plan_kind_is_covered_and_has_one_line_copy_with_one_action() -> None:
    plan_kinds = {kind for kind in FailureKind if kind.value.startswith("plan_")}
    assert {row[2] for row in ROWS} >= plan_kinds
    for kind in plan_kinds:
        copy = failure_copy(kind, provider="chatgpt", detail="reasoning.effort")
        assert copy.message and "\n" not in copy.message and "{" not in copy.message
        assert copy.action.hint
        assert "api key" not in copy.message.casefold()


def test_prd268_the_usage_limit_copy_links_the_usage_page_and_switches_nothing() -> None:
    copy = failure_copy(FailureKind.PLAN_USAGE_LIMIT, provider="chatgpt")
    assert "https://chatgpt.com/settings/usage" in copy.action.hint
    assert "Nothing was switched" in copy.action.hint
    assert "reset" not in (copy.message + copy.action.hint).casefold()  # no guessed reset time


def test_prd268_unsupported_copy_names_the_parameter() -> None:
    copy = failure_copy(FailureKind.PLAN_UNSUPPORTED, provider="chatgpt", detail="temperature")
    assert "temperature" in copy.message and "not sent again" in copy.action.hint


def test_prd268_a_generic_plan_failure_with_no_kind_falls_through_to_the_generic_rules() -> None:
    error = _wrapped(400, _error("context_length_exceeded"))
    plan = plan_error_of(error)
    assert plan is not None and plan.kind == "" and plan.retryable is False
    assert classify_turn_failure(error, "chatgpt") is FailureKind.CONTEXT_TOO_LONG
    # route_not_supported and chatpass_* are developer errors: logged, not retried.
    for code in (f"{_PREFIX}route_not_supported", "chatpass_v2_anything"):
        generic = _wrapped(403, _error(code))
        assert classify_turn_failure(generic, "chatgpt") is FailureKind.INTERNAL
        assert _is_transient_network_error(generic) is False


def test_prd268_other_providers_are_untouched() -> None:
    plain = openai.APIStatusError.__new__(openai.APIStatusError)
    assert plan_error_of(ValueError("x")) is None
    assert plan_error_of(_status(400, _error("invalid_request"))) is None
    del plain
    other = _classify_openai_exception(_status(403, _error("x")), provider="openai")
    assert other is not None and plan_error_of(other) is None
    # The generic 4xx rule still applies to them.
    assert _is_irrecoverable_provider_error(other) is True


def test_prd268_a_plain_auth_error_is_not_retried() -> None:
    error = ChatGPTAuthError("developer error", code="invalid_client")
    plan = plan_error_of(error)
    assert plan is not None and plan.kind == "" and plan.retryable is False
    assert _is_transient_network_error(error) is False


def test_prd268_the_request_id_and_code_are_kept_and_no_body_is_in_the_message() -> None:
    error = _status(429, _error(f"{_PREFIX}usage_limit_exceeded"))
    error.request_id = "req_123"
    wrapped = _classify_openai_exception(error, provider="openai_responses")
    assert wrapped is not None
    plan = plan_error_of(wrapped)
    assert plan is not None
    assert plan.request_id == "req_123" and plan.status == 429
    assert plan.code == f"{_PREFIX}usage_limit_exceeded"
    assert "usage_limit_exceeded" in str(plan) and "{" not in str(plan)
