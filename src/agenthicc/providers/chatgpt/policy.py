"""agenthicc's Sign in with ChatGPT request policy (PRD-268 sections 6.6 and 6.10).

lauren-ai's ``OpenAIResponsesTransport`` (``provider="openai_responses"``) is the generic
Responses client; what the plan route accepts is agenthicc's business and reaches the
transport through :class:`lauren_ai.ResponsesOptions`:

* ``store=False`` and ``stream_only=True``: the plan route keeps no conversation state and
  answers only streaming requests;
* ``omit``: the top-level request fields OpenAI lists as rejected. ``max_output_tokens`` is
  **not** in the set: it was listed as rejected, but the live Phase 0 probe (2026-11-30)
  showed the route accepts it, and ``temperature`` is rejected (``{"detail":"Unsupported
  parameter: temperature"}``) and stays omitted;
* ``request_transform``: a last, fail-closed check of the finished body. The tool shape
  the probe proved (plain top-level ``function`` tools) is lauren-ai's default shape, so
  nothing is reshaped; the guard refuses to send a system-role input item or a body whose
  ``store``/``stream`` is wrong, instead of sending something the route would reject.

The one hand-off of the credential is :func:`build_llm_config`: lauren-ai takes
``ChatGPTCredentials.access_token`` (an async callable) as ``LLMConfig.api_key`` and asks it
before every request, so a token that rotates mid-session is always current.

This module imports lauren-ai only inside the functions that need it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from agenthicc.providers.chatgpt.errors import ChatGPTAuthError

if TYPE_CHECKING:
    from pathlib import Path

    from lauren_ai import ApiKeyProvider, LLMConfig, ResponsesOptions

__all__ = [
    "API_BASE_URL",
    "SIWC_OMIT",
    "SUPPORTED_EFFORTS",
    "build_llm_config",
    "chatgpt_credentials",
    "responses_options",
    "siwc_request_transform",
    "unsupported_effort",
]

#: Inference goes to the public API, never to ChatGPT's ``backend-api`` (PRD-268 D-1).
API_BASE_URL: Final = "https://api.openai.com/v1"

#: Top-level request fields the plan route rejects (OpenAI's preview-limitations page, minus
#: the one the probe found accepted). ``previous_response_id`` is skipped over HTTP because the
#: whole history is resent in ``input``.
SIWC_OMIT: Final[frozenset[str]] = frozenset(
    {
        "background",
        "conversation",
        "max_tool_calls",
        "metadata",
        "moderation",
        "multi_agent",
        "previous_response_id",
        "prompt",
        "prompt_cache_retention",
        "safety_identifier",
        "temperature",
        "top_logprobs",
        "top_p",
        "truncation",
        "user",
    }
)

#: ``reasoning.effort`` values the plan route accepted or named in its own error. The probe
#: (gpt-6.1-sol) accepted low, medium, high and xhigh and refused ``none`` and ``minimal``
#: with "Supported values are: 'low', 'medium', 'high', 'xhigh', and 'max'"; ``max`` is named
#: by that message and was not itself sent. ``/model`` shows each model's own
#: ``supported_reasoning_levels`` from ``GET /v1/models``.
SUPPORTED_EFFORTS: Final[tuple[str, ...]] = ("low", "medium", "high", "xhigh", "max")

#: Roles that the plan route refuses as ``input`` items (use ``instructions``).
_REFUSED_ROLES: Final = frozenset({"system", "developer"})


def unsupported_effort(stored: str) -> str:
    """Why *stored* cannot be sent to the plan route, or ``""`` when it can.

    *stored* is the canonical stored form (a ladder value or ``custom:<string>``). A ladder
    rung the route refuses is never coerced to another one: the caller refuses it and says
    which levels work. A ``custom:`` value is the user's explicit choice, forwarded as
    written; the route's own answer decides (a rejection arrives as a named
    ``PLAN_UNSUPPORTED`` failure).
    """
    from agenthicc.effort import rank

    if not stored or stored.startswith("custom:") or rank(stored) is None:
        return ""
    if stored in SUPPORTED_EFFORTS:
        return ""
    levels = ", ".join(SUPPORTED_EFFORTS)
    return f"ChatGPT plan models do not support reasoning effort {stored}. Use one of: {levels}."


def siwc_request_transform(body: dict[str, object]) -> dict[str, object]:
    """Check the finished request body; return it unchanged or refuse to send it.

    Runs last (after ``omit``). It never edits the body: a body the route would reject is an
    agenthicc bug, and sending it would only burn a request, so it fails closed.
    """
    if body.get("store") is not False:
        raise ValueError("ChatGPT plan requests must send store=false")
    if body.get("stream") is not True:
        raise ValueError("ChatGPT plan requests must stream")
    rejected = sorted(name for name in SIWC_OMIT if name in body)
    if rejected:
        raise ValueError(f"ChatGPT plan requests cannot carry: {', '.join(rejected)}")
    items = body.get("input")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, Mapping) and item.get("role") in _REFUSED_ROLES:
                raise ValueError(
                    "ChatGPT plan requests take instructions, not a system-role input item"
                )
    return body


def responses_options() -> ResponsesOptions:
    """The SIWC policy as lauren-ai's :class:`ResponsesOptions`."""
    from lauren_ai import ResponsesOptions

    return ResponsesOptions(
        store=False,
        stream_only=True,
        omit=SIWC_OMIT,
        request_transform=siwc_request_transform,
    )


def chatgpt_credentials(home: Path | None = None) -> ApiKeyProvider:
    """The signed-in account's token source: ``ChatGPTCredentials.access_token``.

    :raises ChatGPTAuthError: when nobody is signed in with plan usage enabled, or the account
        is a device-code one with no inference route yet
        (:class:`~agenthicc.providers.chatgpt.errors.ChatGPTInferenceNotWiredError`); one
        bounded line that names the command to run.
    """
    from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials
    from agenthicc.providers.chatgpt.errors import ChatGPTInferenceNotWiredError
    from agenthicc.providers.chatgpt.state import (
        ChatGPTSignIn,
        chatgpt_status,
        store_for_home,
    )

    store = store_for_home(home)
    status = chatgpt_status(store)
    if status.state is ChatGPTSignIn.INFERENCE_NOT_WIRED:
        raise ChatGPTInferenceNotWiredError()
    if status.state is not ChatGPTSignIn.SIGNED_IN:
        raise ChatGPTAuthError(
            f"Not signed in to ChatGPT with plan usage ({status.state.value.replace('_', ' ')}). "
            f"Run: {status.login_command}",
            code=status.state.value,
        )
    return ChatGPTCredentials(store, status.client_id).access_token


def build_llm_config(
    *,
    model: str,
    common: Mapping[str, object],
    credentials: ApiKeyProvider | None = None,
) -> LLMConfig:
    """The :class:`LLMConfig` of a ``chatgpt`` session.

    *common* is the sampling and transport settings every provider branch of
    ``config.build_llm_config`` shares. SDK-level retries are forced to zero: a plan error
    must reach agenthicc's own classifiers after exactly one request (PRD-268 AC 9), and the
    503 rows are retried there with bounded backoff.
    """
    from lauren_ai import LLMConfig

    settings = {key: value for key, value in common.items() if key != "max_retries"}
    return LLMConfig.for_openai_responses(
        model=model,
        api_key=credentials if credentials is not None else chatgpt_credentials(),
        responses_options=responses_options(),
        base_url=API_BASE_URL,
        max_retries=0,
        **settings,
    )
