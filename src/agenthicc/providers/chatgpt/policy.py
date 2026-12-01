"""agenthicc's ChatGPT plan request policy and routes (PRD-268 sections 6.6, 6.10 and 17).

lauren-ai's ``OpenAIResponsesTransport`` (``provider="openai_responses"``) is the generic
Responses client; what the plan routes accept is agenthicc's business and reaches the
transport through :class:`lauren_ai.ResponsesOptions`.

**Two routes, chosen by the account kind** (:func:`route_for`, one :class:`ChatGPTRoute` each):

* a loopback (Sign in with ChatGPT) account sends inference to ``https://api.openai.com/v1``
  with its bearer token and nothing else;
* a device-code account (Codex's public client) sends it to
  ``https://chatgpt.com/backend-api/codex`` with the headers Codex sends,
  ``chatgpt-account-id`` and ``originator``. The owner's live probe (2026-12-01, PRD-268
  section 17) showed that token is refused on ``api.openai.com/v1`` (``/v1/models`` 403
  ``missing scope api.model.read``, ``/v1/responses`` 401 ``missing scope
  api.responses.write``) and accepted on ``backend-api/codex/responses`` (200, a streamed
  ``response.completed``).

Both routes share one request policy:

* ``store=False`` and ``stream_only=True``: the plan route keeps no conversation state and
  answers only streaming requests;
* ``omit``: the top-level request fields OpenAI lists as rejected. ``max_output_tokens`` is
  **not** in the loopback set: it was listed as rejected, but the live Phase 0 probe
  (2026-11-30) showed that route accepts it, and ``temperature`` is rejected
  (``{"detail":"Unsupported parameter: temperature"}``) and stays omitted. The codex route
  also omits ``max_output_tokens``: Codex never sends it and that backend is reported to
  reject it; that comes from Codex's source and the community, **not** from a live probe
  (the owner's probe sent no such field);
* ``request_transform``: a last, fail-closed check of the finished body against the route's
  own omit set. The tool shape the probe proved (plain top-level ``function`` tools) is
  lauren-ai's default shape, so nothing is reshaped; the guard refuses to send a system-role
  input item or a body whose ``store``/``stream`` is wrong, instead of sending something the
  route would reject.

The one hand-off of the credential is :func:`build_llm_config`: lauren-ai takes
``ChatGPTCredentials.access_token`` (an async callable) as ``LLMConfig.api_key`` and asks it
before every request, so a token that rotates mid-session is always current. The account id
header is fixed when the config is built (the account does not change under a signed-in
session).

This module imports lauren-ai only inside the functions that need it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from agenthicc.providers.chatgpt import models as chatgpt_models
from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.errors import ChatGPTAuthError

if TYPE_CHECKING:
    from pathlib import Path

    from lauren_ai import ApiKeyProvider, LLMConfig, ResponsesOptions

__all__ = [
    "API_BASE_URL",
    "CODEX_BASE_URL",
    "CODEX_OMIT",
    "CODEX_ORIGINATOR",
    "SIWC_OMIT",
    "SUPPORTED_EFFORTS",
    "ChatGPTRoute",
    "PlanAccount",
    "build_llm_config",
    "responses_options",
    "route_for",
    "signed_in_account",
    "unsupported_effort",
]

#: A loopback (Sign in with ChatGPT) account's inference goes to the public API (PRD-268 D-1).
API_BASE_URL: Final = "https://api.openai.com/v1"
#: A device-code account's inference goes to Codex's route: the only one its token is accepted
#: on (the owner's live probe, 2026-12-01). It is not OpenAI's documented public API.
CODEX_BASE_URL: Final = "https://chatgpt.com/backend-api/codex"
#: The ``originator`` header Codex sends to identify the client; agenthicc names itself.
CODEX_ORIGINATOR: Final = "agenthicc"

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

#: The codex route's omit set: the loopback set plus ``max_output_tokens``. Codex never sends
#: that field and the backend is reported to reject it (Codex's source and community reports,
#: not a live probe of ours), so it is never sent.
CODEX_OMIT: Final[frozenset[str]] = SIWC_OMIT | {"max_output_tokens"}

#: ``reasoning.effort`` values the plan route accepted or named in its own error. The probe
#: (gpt-6.1-sol) accepted low, medium, high and xhigh and refused ``none`` and ``minimal``
#: with "Supported values are: 'low', 'medium', 'high', 'xhigh', and 'max'"; ``max`` is named
#: by that message and was not itself sent. ``/model`` shows each model's own
#: ``supported_reasoning_levels`` from the account's model list.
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


@dataclass(frozen=True, slots=True)
class ChatGPTRoute:
    """Where one account kind sends inference and its model list, and what it may send.

    Build one with :func:`route_for`; the URLs are read from the module constants then, so a
    test can point them at a fake server.
    """

    #: ``"codex"`` (device-code account) or ``"api"`` (loopback account).
    name: str
    #: The base URL lauren-ai appends ``/responses`` to.
    base_url: str
    models_url: str
    models_query: Mapping[str, str] = field(default_factory=dict)
    #: Top-level request fields this route rejects; removed from every request.
    omit: frozenset[str] = SIWC_OMIT
    #: Whether requests carry ``chatgpt-account-id`` and ``originator`` (Codex's headers).
    sends_account_id: bool = False

    @property
    def host(self) -> str:
        """The host the token is sent to (for the model catalog's endpoint identity)."""
        from urllib.parse import urlsplit

        return urlsplit(self.base_url).hostname or ""

    def headers(self, id_token: str) -> dict[str, str]:
        """The extra request headers of this route for the account whose ID token is given.

        Empty for the loopback route. The codex route needs the account id from the ID token's
        claim; an account without one cannot be routed, and sending without it would only
        burn a request, so that fails closed with one line naming the fix.

        :raises ChatGPTAuthError: no account id in the ID token (``no_account_id``).
        """
        if not self.sends_account_id:
            return {}
        account = oauth.account_id_of(id_token)
        if not account:
            from agenthicc.providers.chatgpt.state import DEVICE_LOGIN_COMMAND

            raise ChatGPTAuthError(
                "This ChatGPT sign-in has no account id, so it cannot be used. "
                f"Sign in again: {DEVICE_LOGIN_COMMAND}",
                code="no_account_id",
            )
        return {"chatgpt-account-id": account, "originator": CODEX_ORIGINATOR}

    def guard(self, body: dict[str, object]) -> dict[str, object]:
        """Check the finished request body; return it unchanged or refuse to send it.

        Runs last (after ``omit``). It never edits the body: a body the route would reject is
        an agenthicc bug, and sending it would only burn a request, so it fails closed.
        """
        if body.get("store") is not False:
            raise ValueError("ChatGPT plan requests must send store=false")
        if body.get("stream") is not True:
            raise ValueError("ChatGPT plan requests must stream")
        rejected = sorted(name for name in self.omit if name in body)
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


def route_for(client_id: str) -> ChatGPTRoute:
    """The route of the account that signed in with *client_id* (Codex's client or not)."""
    if oauth.is_device_client(client_id):
        return ChatGPTRoute(
            name="codex",
            base_url=CODEX_BASE_URL,
            models_url=chatgpt_models.CODEX_MODELS_URL,
            models_query={"client_version": chatgpt_models.CODEX_CLIENT_VERSION},
            omit=CODEX_OMIT,
            sends_account_id=True,
        )
    return ChatGPTRoute(name="api", base_url=API_BASE_URL, models_url=chatgpt_models.MODELS_URL)


def responses_options(route: ChatGPTRoute) -> ResponsesOptions:
    """*route*'s policy as lauren-ai's :class:`ResponsesOptions`."""
    from lauren_ai import ResponsesOptions

    return ResponsesOptions(
        store=False,
        stream_only=True,
        omit=route.omit,
        request_transform=route.guard,
    )


@dataclass(frozen=True, slots=True)
class PlanAccount:
    """What a session needs of the signed-in account: its route, headers and token source."""

    route: ChatGPTRoute
    #: The route's extra headers for this account (empty on the loopback route).
    headers: Mapping[str, str]
    #: An async callable with no arguments: the access token, refreshed when due.
    credentials: ApiKeyProvider


def signed_in_account(home: Path | None = None) -> PlanAccount:
    """The signed-in account's route, headers and token source.

    :raises ChatGPTAuthError: when nobody is signed in with plan usage enabled, or a device-code
        account's record has no account id; one bounded line that names the command to run.
    """
    from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials
    from agenthicc.providers.chatgpt.state import ChatGPTSignIn, chatgpt_status, store_for_home

    store = store_for_home(home)
    status = chatgpt_status(store)
    record = store.load_active() if status.state is ChatGPTSignIn.SIGNED_IN else None
    if record is None:
        raise ChatGPTAuthError(
            f"Not signed in to ChatGPT with plan usage ({status.state.value.replace('_', ' ')}). "
            f"Run: {status.login_command}",
            code=status.state.value,
        )
    route = route_for(record.client_id)
    return PlanAccount(
        route=route,
        headers=route.headers(record.id_token),
        credentials=ChatGPTCredentials(store, record.client_id).access_token,
    )


def build_llm_config(
    *,
    model: str,
    common: Mapping[str, object],
    account: PlanAccount | None = None,
) -> LLMConfig:
    """The :class:`LLMConfig` of a ``chatgpt`` session (the signed-in account when *account* is ``None``).

    *common* is the sampling and transport settings every provider branch of
    ``config.build_llm_config`` shares. SDK-level retries are forced to zero: a plan error
    must reach agenthicc's own classifiers after exactly one request (PRD-268 AC 9), and the
    503 rows are retried there with bounded backoff.
    """
    from lauren_ai import LLMConfig

    plan = account if account is not None else signed_in_account()
    settings = {
        key: value for key, value in common.items() if key not in ("max_retries", "default_headers")
    }
    # The configured headers (a session header, say) stay; the route's own win on a name clash.
    configured = common.get("default_headers")
    taken = {name.lower() for name in plan.headers}
    headers = {
        str(name): str(value)
        for name, value in (configured.items() if isinstance(configured, Mapping) else ())
        if str(name).lower() not in taken
    }
    headers.update(plan.headers)
    return LLMConfig.for_openai_responses(
        model=model,
        api_key=plan.credentials,
        responses_options=responses_options(plan.route),
        base_url=plan.route.base_url,
        default_headers=headers or None,
        max_retries=0,
        **settings,
    )
