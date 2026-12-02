"""Failure kinds for a turn or provider error, with actionable copy (TUX-08).

:func:`classify_turn_failure` maps an exception to a fixed :class:`FailureKind`
from its type, HTTP status and provider error type/code. Where a provider SDK
offers neither a type nor a code (the Anthropic SDK reports a missing key as a
bare ``TypeError``), it matches a **fixed allow-list of message prefixes**.
The matched text is never returned or stored: only the kind is.

:func:`failure_copy` turns a kind into the message and the action shown to the
user, with the provider, model and profile substituted. Every word of that copy
is written by agenthicc, so it is safe to persist and render; provider
exception text never is (BEAU-4, PRD-198).
"""

from __future__ import annotations

import asyncio
import re
import socket
import ssl
import sys
import errno
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from lauren_ai._transport import CompletionChunk

    from agenthicc.providers.chatgpt.errors import ChatGPTPlanError

__all__ = [
    "FAILURE_ATTRIBUTE",
    "FAILURE_FIELDS",
    "FailureAction",
    "FailureCopy",
    "FailureKind",
    "FailureProbe",
    "MESSAGE_PREFIXES",
    "NETWORK_CONNECT_REASONS",
    "RequestFailure",
    "base_url_host",
    "classify_turn_failure",
    "exception_chain",
    "failure_copy",
    "failure_host",
    "failure_payload",
    "failure_reason",
    "is_transient_provider_error",
    "network_reason",
    "plan_error",
    "plan_failure_detail",
    "reported_failure",
    "protocol_failure_package",
    "request_failure",
    "status_failure_kind",
]

#: The attribute a failed agent turn sets on its exception: the ``kind``,
#: ``message`` and ``action`` it reported, for other owners (headless JSON).
FAILURE_ATTRIBUTE = "_agenthicc_failure"


class FailureKind(StrEnum):
    """What went wrong, in terms the user can act on."""

    MISSING_CREDENTIALS = "missing_credentials"
    REJECTED_CREDENTIALS = "rejected_credentials"
    #: ChatGPT plan failures (PRD-268 section 6.9). Each has one action; none is retried and
    #: none switches provider, account or billing route.
    PLAN_SIGNED_OUT = "plan_signed_out"
    PLAN_USAGE_DISABLED = "plan_usage_disabled"
    PLAN_REAUTH = "plan_reauth"
    PLAN_FORBIDDEN = "plan_forbidden"
    PLAN_NOT_ELIGIBLE = "plan_not_eligible"
    PLAN_USAGE_LIMIT = "plan_usage_limit"
    PLAN_UNSUPPORTED = "plan_unsupported"
    RATE_LIMITED = "rate_limited"
    OVERLOADED = "overloaded"
    CONTEXT_TOO_LONG = "context_too_long"
    MODEL_NOT_FOUND = "model_not_found"
    BILLING = "billing"
    NETWORK = "network"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    #: A provider SDK could not read a response (a non-conforming provider or proxy). It
    #: is deterministic, so it is never retried.
    PROVIDER_PROTOCOL = "provider_protocol"
    INTERNAL = "internal"


@dataclass(frozen=True)
class FailureAction:
    """What the user can do next: one sentence and the commands it names."""

    hint: str
    commands: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, object]:
        return {"hint": self.hint, "commands": list(self.commands)}


@dataclass(frozen=True)
class FailureCopy:
    """The user-facing message and action for one failure kind."""

    kind: FailureKind
    message: str
    action: FailureAction


#: Fixed, lower-case message prefixes per kind, tested against each installed
#: provider SDK. Only consulted when the exception carries no type, code or
#: status that identifies the kind. The matched text is never kept.
MESSAGE_PREFIXES: Mapping[FailureKind, tuple[str, ...]] = {
    FailureKind.MISSING_CREDENTIALS: (
        # anthropic: TypeError raised while building the auth headers.
        "could not resolve authentication method",
        # openai >= 2: OpenAIError raised by the client constructor.
        "missing credentials",
        # openai 1.x: the same, older wording.
        "the api_key client option must be set",
    ),
    FailureKind.CONTEXT_TOO_LONG: (
        # anthropic: invalid_request_error with no dedicated type.
        "prompt is too long",
        "input is too long",
        # openai-compatible servers without the context_length_exceeded code.
        "this model's maximum context length is",
    ),
    FailureKind.BILLING: (
        # anthropic: invalid_request_error, HTTP 400.
        "your credit balance is too low",
    ),
}

_TYPE_CODES: Mapping[str, FailureKind] = {
    "authentication_error": FailureKind.REJECTED_CREDENTIALS,
    "permission_error": FailureKind.REJECTED_CREDENTIALS,
    "invalid_api_key": FailureKind.REJECTED_CREDENTIALS,
    "rate_limit_error": FailureKind.RATE_LIMITED,
    "rate_limit_exceeded": FailureKind.RATE_LIMITED,
    "overloaded_error": FailureKind.OVERLOADED,
    # The provider's own account of a failure on its side: Anthropic's ``api_error``
    # (HTTP 500) and ``timeout_error`` (504), and OpenAI's ``server_error``. A stream that
    # breaks after the response began carries them in an ``error`` event under HTTP 200.
    "api_error": FailureKind.OVERLOADED,
    "server_error": FailureKind.OVERLOADED,
    "timeout_error": FailureKind.TIMEOUT,
    "not_found_error": FailureKind.MODEL_NOT_FOUND,
    "model_not_found": FailureKind.MODEL_NOT_FOUND,
    "insufficient_quota": FailureKind.BILLING,
    "billing_error": FailureKind.BILLING,
    "billing_hard_limit_reached": FailureKind.BILLING,
    "context_length_exceeded": FailureKind.CONTEXT_TOO_LONG,
    "string_above_max_length": FailureKind.CONTEXT_TOO_LONG,
    "request_too_large": FailureKind.CONTEXT_TOO_LONG,
}

# SDK exception class names that identify a kind on their own. Names, not
# imports, so a provider SDK that is not installed costs nothing; the tests
# build each real class from the installed anthropic, openai and httpx SDKs.
_TYPE_NAMES: Mapping[str, FailureKind] = {
    # anthropic and openai
    "AuthenticationError": FailureKind.REJECTED_CREDENTIALS,
    "PermissionDeniedError": FailureKind.REJECTED_CREDENTIALS,
    "RateLimitError": FailureKind.RATE_LIMITED,
    "OverloadedError": FailureKind.OVERLOADED,
    "NotFoundError": FailureKind.MODEL_NOT_FOUND,
    "RequestTooLargeError": FailureKind.CONTEXT_TOO_LONG,
    "APITimeoutError": FailureKind.TIMEOUT,
    "APIConnectionError": FailureKind.NETWORK,
    # lauren-ai
    "AuthTransportError": FailureKind.REJECTED_CREDENTIALS,
    "AgentContextOverflowError": FailureKind.CONTEXT_TOO_LONG,
    # httpx
    "TimeoutException": FailureKind.TIMEOUT,
    "ConnectTimeout": FailureKind.TIMEOUT,
    "ReadTimeout": FailureKind.TIMEOUT,
    "WriteTimeout": FailureKind.TIMEOUT,
    "PoolTimeout": FailureKind.TIMEOUT,
    "ConnectError": FailureKind.NETWORK,
    "ReadError": FailureKind.NETWORK,
    "WriteError": FailureKind.NETWORK,
    "NetworkError": FailureKind.NETWORK,
    "ProxyError": FailureKind.NETWORK,
    "RemoteProtocolError": FailureKind.NETWORK,
    "UnsupportedProtocol": FailureKind.NETWORK,
}


def optional_attribute(value: object, name: str) -> object:
    """Read optional SDK metadata (``status_code``, ``body``) without a dynamic call."""
    try:
        return object.__getattribute__(value, name)
    except (AttributeError, RuntimeError):
        # httpx's ``RequestError.request`` is a property that raises ``RuntimeError`` when the
        # exception was raised without a request: that is "not set", as for any other SDK.
        return None


def _group_members(item: object) -> Sequence[object]:
    """The exceptions an ``ExceptionGroup`` (or any object that names its ``exceptions``) holds."""
    members = optional_attribute(item, "exceptions")
    return members if isinstance(members, (tuple, list)) else ()


def exception_chain(exc: BaseException) -> tuple[BaseException, ...]:
    """*exc* and everything it was raised from, outermost first, identity-deduplicated.

    Follows ``__cause__``, ``__context__`` and lauren-ai's own ``cause`` attribute. The last
    one matters: lauren-ai's stream runner re-raises a transport error from its internal
    ``_StreamAttemptInterrupted``, which replaces ``__cause__`` and ``__context__``, so the
    provider SDK's exception (its status, body and error type) is then reachable only through
    ``TransportError.cause``. This is the one walker; nothing else follows an exception chain.
    """
    found: list[BaseException] = []
    pending: list[object] = [exc]
    seen: set[int] = set()
    while pending and len(found) < 8:
        item = pending.pop(0)
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        found.append(item)
        pending.extend((item.__cause__, item.__context__, optional_attribute(item, "cause")))
    return tuple(found)


def _status(exc: BaseException) -> int | None:
    for code in (
        optional_attribute(exc, "status_code"),
        optional_attribute(optional_attribute(exc, "response"), "status_code"),
    ):
        if isinstance(code, int) and not isinstance(code, bool) and code > 0:
            return code
    return None


def _body_error(exc: BaseException) -> Mapping[str, object]:
    """The structured provider error object (``body["error"]`` or ``body``)."""
    body = optional_attribute(exc, "body")
    if isinstance(body, Mapping):
        inner = body.get("error")
        if isinstance(inner, Mapping):
            return inner
        return body
    return {}


def _identifiers(exc: BaseException) -> tuple[str, ...]:
    """Provider error ``type`` and ``code`` values, lower-cased."""
    values: list[object] = [optional_attribute(exc, "type"), optional_attribute(exc, "code")]
    error = _body_error(exc)
    values += [error.get("type"), error.get("code")]
    return tuple(value.casefold() for value in values if isinstance(value, str) and value)


def _message_heads(exc: BaseException) -> tuple[str, ...]:
    """Candidate message starts: the structured provider message, then ``str(exc)``."""
    heads: list[str] = []
    message = _body_error(exc).get("message")
    if isinstance(message, str):
        heads.append(message)
    heads.append(str(exc))
    return tuple(head.strip().strip("\"'").lstrip().casefold() for head in heads)


def _prefix_kind(exc: BaseException) -> FailureKind | None:
    for head in _message_heads(exc):
        for kind, prefixes in MESSAGE_PREFIXES.items():
            if any(head.startswith(prefix) for prefix in prefixes):
                return kind
    return None


def status_failure_kind(status: int) -> FailureKind | None:
    """The kind an HTTP status identifies on its own, or ``None``.

    A 400 identifies nothing without the provider's message, and neither does
    an unlisted status. A retry notice, which stores a status and no exception,
    is classified with the same table as the final failure (PRD-277).
    """
    if status in (401, 403):
        return FailureKind.REJECTED_CREDENTIALS
    if status == 402:
        return FailureKind.BILLING
    if status == 404:
        return FailureKind.MODEL_NOT_FOUND
    if status in (408, 504):
        return FailureKind.TIMEOUT
    if status == 413:
        return FailureKind.CONTEXT_TOO_LONG
    if status == 429:
        return FailureKind.RATE_LIMITED
    if status >= 500:
        return FailureKind.OVERLOADED
    return None


def _status_kind(status: int, exc: BaseException) -> FailureKind | None:
    if status == 400:
        return _prefix_kind(exc)
    return status_failure_kind(status)


#: The provider error types that name a failure on the provider's side that a later request can
#: get past (Anthropic's documented error types and OpenAI's ``server_error``).
_TRANSIENT_PROVIDER_TYPES = frozenset(
    {"api_error", "overloaded_error", "timeout_error", "rate_limit_error", "server_error"}
)


def is_transient_provider_error(exc: BaseException) -> bool:
    """Whether the provider itself reported a failure of its side that a retry can get past.

    Read from the provider's structured error (``body["error"]["type"]``), which is how a stream
    that breaks after the response began reports it: an ``error`` event under HTTP 200, so the
    status says nothing. A permanent client error (a 4xx other than 408, 425 and 429) is never
    transient, whatever type it names.
    """
    for item in exception_chain(exc):
        if not set(_identifiers(item)) & _TRANSIENT_PROVIDER_TYPES:
            continue
        status = _status(item)
        if status is None or not 400 <= status < 500 or status in {408, 425, 429}:
            return True
    return False


def _type_kind(exc: BaseException) -> FailureKind | None:
    for cls in type(exc).__mro__:
        kind = _TYPE_NAMES.get(cls.__name__)
        if kind is not None:
            return kind
    if isinstance(exc, (socket.gaierror, ssl.SSLError, ConnectionError)):
        return FailureKind.NETWORK
    if isinstance(exc, TimeoutError):
        return FailureKind.TIMEOUT
    return None


#: Class names that mark a failure of the ChatGPT plan: the token source and the transport's
#: in-stream error (names, so the transport module is not imported for another provider).
_PLAN_TYPE_NAMES = frozenset({"ChatGPTAuthError", "ResponsesStreamError"})


def plan_error(exc: BaseException, provider: str = "") -> ChatGPTPlanError | None:
    """The ChatGPT plan reading of *exc*, or ``None`` for any other provider's failure."""
    if provider != "chatgpt" and not any(
        optional_attribute(item, "provider") == "openai_responses"
        or any(cls.__name__ in _PLAN_TYPE_NAMES for cls in type(item).__mro__)
        for item in exception_chain(exc)
    ):
        return None
    from agenthicc.providers.chatgpt.errors import plan_error_of

    return plan_error_of(exc)


def plan_failure_detail(exc: BaseException, provider: str = "chatgpt") -> str:
    """The request parameter a ``PLAN_UNSUPPORTED`` failure names, or ``""``."""
    plan = plan_error(exc, provider)
    return plan.param if plan is not None else ""


def classify_turn_failure(exc: BaseException, provider: str = "") -> FailureKind:
    """Return the :class:`FailureKind` of *exc* raised by a turn of *provider*.

    Pure over the exception chain: provider error type/code first (they are
    the most specific: a 429 with ``insufficient_quota`` is a billing failure),
    then the HTTP status, the SDK exception class, and last the fixed message
    prefixes, then :attr:`FailureKind.PROVIDER_PROTOCOL` for an error raised inside a provider
    SDK while it read a response (:func:`protocol_failure_package`). Anything else unrecognised
    is :attr:`FailureKind.INTERNAL`.
    A ChatGPT plan failure (PRD-268) is read first, through
    :func:`agenthicc.providers.chatgpt.errors.plan_error_of`; *provider* ``chatgpt`` or a
    chain that names the plan route triggers it, so no other provider loads that module.
    """
    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
        return FailureKind.CANCELLED
    chain = exception_chain(exc)
    plan = plan_error(exc, provider)
    if plan is not None and plan.kind:
        return FailureKind(plan.kind)
    for item in chain:
        for identifier in _identifiers(item):
            kind = _TYPE_CODES.get(identifier)
            if kind is not None:
                return kind
    for item in chain:
        status = _status(item)
        if status is not None:
            kind = _status_kind(status, item)
            if kind is not None:
                return kind
    for item in chain:
        prefix = _prefix_kind(item)
        if prefix is not None:
            return prefix
        kind = _type_kind(item)
        if kind is not None:
            return kind
    if any(protocol_failure_package(item) for item in chain):
        return FailureKind.PROVIDER_PROTOCOL
    return FailureKind.INTERNAL


#: The provider SDK packages whose frames mark a response the SDK could not read.
_SDK_PACKAGES = frozenset({"anthropic", "openai", "litellm", "ollama"})
#: Libraries an SDK calls into to read a response: a frame there is still the SDK reading it.
_PARSER_PACKAGES = frozenset(
    {"pydantic", "pydantic_core", "typing_extensions", "jiter", "httpx", "httpcore", "anyio"}
)
#: What an SDK raises when a response is not shaped as it expects (a missing field is
#: ``None`` or absent, a type or value is not the documented one).
_PROTOCOL_ERRORS = (AttributeError, KeyError, TypeError, ValueError)


def protocol_failure_package(exc: BaseException) -> str:
    """The provider SDK package *exc* was raised in while reading a response, else ``""``.

    Pure over the traceback. *exc* must be one of :data:`_PROTOCOL_ERRORS` and have no kind of
    its own (a missing key is a ``TypeError`` raised inside the SDK). The innermost frame that
    is neither the standard library nor a response-parsing library (pydantic, httpx) must belong
    to an SDK package, so an error raised in agenthicc's own code or in lauren-ai is never a
    protocol failure, even when an SDK frame sits further out.
    """
    if (
        not isinstance(exc, _PROTOCOL_ERRORS)
        or _type_kind(exc) is not None
        or _prefix_kind(exc) is not None
    ):
        return ""
    frames: list[object] = []
    tb = exc.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_globals.get("__name__", ""))
        tb = tb.tb_next
    for module in reversed(frames):
        top = module.partition(".")[0] if isinstance(module, str) else ""
        if top in _SDK_PACKAGES:
            return top
        if top in _PARSER_PACKAGES or top in sys.stdlib_module_names:
            continue
        return ""
    return ""


_HOST = re.compile(r"^[A-Za-z0-9.:-]{1,253}$")


def _host_label(host: object, port: object) -> str:
    """``host`` or ``host:port`` (``[::1]:9`` for IPv6), or ``""`` when *host* is not a host name.

    The one place a host is shaped for display: it takes the two parts of a URL and never the
    whole of it, so user information, a path and a query cannot reach the screen (UXR-06 FR-7).
    """
    if not isinstance(host, str) or not _HOST.match(host):
        return ""
    name = f"[{host}]" if ":" in host else host
    if isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65_536:
        return f"{name}:{port}"
    return name


def failure_host(exc: BaseException) -> str:
    """The provider host of a failed request (``api.anthropic.com``, ``127.0.0.1:9``), or ``""``.

    Read from the request object the SDK attached, never from message text. The port is shown
    only when it is not the scheme's default.
    """
    for item in exception_chain(exc):
        url = optional_attribute(optional_attribute(item, "request"), "url")
        label = _host_label(optional_attribute(url, "host"), optional_attribute(url, "port"))
        if label:
            return label
    return ""


def base_url_host(base_url: str) -> str:
    """The ``host[:port]`` of a configured base URL, or ``""``.

    For a request that failed before the SDK attached one. Only the host and the port are read
    from the URL: ``http://user:secret@host:9/v1`` is ``host:9``.
    """
    text = base_url.strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text if "//" in text else f"//{text}")
        return _host_label(parts.hostname, parts.port)
    except ValueError:
        return ""


#: What a failure to reach the provider says it was, in agenthicc's own words. The vocabulary is
#: fixed: it is chosen from the exception *types* of the chain, never from message text.
NETWORK_CONNECT_REASONS: frozenset[str] = frozenset(
    {"connection refused", "host not found", "TLS handshake failed", "network unreachable"}
)
_UNREACHABLE_ERRNOS = frozenset({errno.ENETUNREACH, errno.EHOSTUNREACH})
_RESET_NAMES = frozenset({"RemoteProtocolError", "RemoteDisconnected", "IncompleteRead"})


def network_reason(exc: BaseException) -> str:
    """Why a request did not reach the provider, or lost it: one fixed phrase, or ``""``.

    ``connection refused``, ``host not found``, ``TLS handshake failed`` and ``network
    unreachable`` mean the connection was never made (:data:`NETWORK_CONNECT_REASONS`);
    ``connection reset`` and ``connection closed`` mean it broke. An exception group (what
    anyio raises when every address of a host was tried) is searched member by member.
    """
    pending: list[object] = [exc]
    seen: set[int] = set()
    while pending and len(seen) < 16:
        item = pending.pop(0)
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        found = _network_phrase(item)
        if found:
            return found
        pending.extend(
            (
                item.__cause__,
                item.__context__,
                optional_attribute(item, "cause"),
                *_group_members(item),
            )
        )
    return ""


def _network_phrase(item: BaseException) -> str:
    if isinstance(item, ssl.SSLError):
        return "TLS handshake failed"
    if isinstance(item, socket.gaierror):
        return "host not found"
    if isinstance(item, ConnectionRefusedError):
        return "connection refused"
    if isinstance(item, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return "connection reset"
    if isinstance(item, OSError) and item.errno in _UNREACHABLE_ERRNOS:
        return "network unreachable"
    if any(cls.__name__ in _RESET_NAMES for cls in type(item).__mro__):
        return "connection closed"
    return ""


@dataclass(frozen=True, slots=True)
class RequestFailure:
    """Why one provider request failed, as the retry line says it (UXR-06).

    Identifiers and agenthicc's own phrases only: no provider text, header or URL.
    """

    kind: FailureKind
    #: The failing HTTP status (400 and above), or ``None``.
    status_code: int | None = None
    #: ``host[:port]`` the request went to, or ``""``.
    host: str = ""
    #: :func:`network_reason` of a ``NETWORK`` failure, else ``""``.
    network: str = ""


def request_failure(exc: BaseException, provider: str = "", base_url: str = "") -> RequestFailure:
    """The :class:`RequestFailure` of *exc*, raised by a request to *provider*.

    *base_url* is the configured endpoint, the host's fallback when the exception carries no
    request. It is reduced to its host and port by :func:`base_url_host`.
    """
    kind = classify_turn_failure(exc, provider)
    status = next(
        (
            code
            for item in exception_chain(exc)
            if (code := _status(item)) is not None and code >= 400
        ),
        None,
    )
    return RequestFailure(
        kind=kind,
        status_code=status,
        host=failure_host(exc) or base_url_host(base_url),
        network=network_reason(exc) if kind is FailureKind.NETWORK else "",
    )


class _Completer(Protocol):
    """The one transport method the probe calls."""

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object: ...


class FailureProbe:
    """A transport wrapper that remembers why the last provider request failed (UXR-06).

    lauren-ai's provider-step loop retries a failed request itself and reports only the name of
    the exception type, so the retry line would say nothing about the cause. The probe sits
    between the runner and the transport, sees the exception as it passes, and keeps its
    :class:`RequestFailure` for the retry line. It forwards every request, chunk and exception
    untouched, and every attribute of the wrapped transport.
    """

    def __init__(self, inner: object, *, provider: str, base_url: str = "") -> None:
        # Transports are duck-typed by lauren-ai; only ``complete`` is called here.
        self._inner = cast(_Completer, inner)
        self._provider = provider
        self._base_url = base_url
        #: The failure of the most recent request that failed, or ``None``.
        self.last: RequestFailure | None = None

    async def complete(self, messages: Sequence[object], **kwargs: object) -> object:
        try:
            result = await self._inner.complete(messages, **kwargs)
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except BaseException as exc:
            self._note(exc)
            raise
        if kwargs.get("stream") is not True:
            return result
        return self._watched(cast("AsyncIterator[CompletionChunk]", result))

    def __getattr__(self, name: str) -> object:
        from agenthicc.subagents.fork import delegate_attribute

        return delegate_attribute(self._inner, name)

    async def _watched(
        self, stream: AsyncIterator[CompletionChunk]
    ) -> AsyncIterator[CompletionChunk]:
        try:
            async for chunk in stream:
                yield chunk
        except (asyncio.CancelledError, KeyboardInterrupt):
            raise
        except BaseException as exc:
            self._note(exc)
            raise

    def _note(self, exc: BaseException) -> None:
        self.last = request_failure(exc, self._provider, self._base_url)


def _display_path(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def _seconds(value: float) -> str:
    return f"{value:.0f} s" if value >= 1 else f"{value:.1f} s"


def failure_copy(
    kind: FailureKind,
    *,
    provider: str,
    model: str = "",
    profile: str = "",
    exception_type: str = "",
    gave_up: str = "",
    retry_after_s: float | None = None,
    timeout_s: float | None = None,
    host: str = "",
    log_path: Path | None = None,
    detail: str = "",
    raised_at: str = "",
    key_source: str = "",
) -> FailureCopy:
    """The message and action for *kind*, with every value substituted.

    *key_source* names where a rejected key comes from (``ANTHROPIC_API_KEY``, or
    ``configured key``); empty, the provider's own variable is named (UXR-06).

    *raised_at* is where an unexpected failure was raised (``module.py:LINE in function``).

    *detail* names the request parameter of a ``PLAN_UNSUPPORTED`` failure (PRD-268).

    *gave_up* is the clause of a failure that was retried first (``gave up
    after 10 attempts over 17m 15s (121 requests)``, PRD-277): it joins the
    message of any kind but an interruption, and the action stays as it is.
    """
    copy = _copy_for(
        kind,
        provider=provider,
        model=model,
        profile=profile,
        exception_type=exception_type,
        retry_after_s=retry_after_s,
        timeout_s=timeout_s,
        host=host,
        log_path=log_path,
        detail=detail,
        raised_at=raised_at,
        key_source=key_source,
    )
    if not gave_up or kind is FailureKind.CANCELLED:
        return copy
    return FailureCopy(kind, f"{copy.message.removesuffix('.')}; {gave_up}.", copy.action)


def _copy_for(
    kind: FailureKind,
    *,
    provider: str,
    model: str,
    profile: str,
    exception_type: str,
    retry_after_s: float | None,
    timeout_s: float | None,
    host: str,
    log_path: Path | None,
    detail: str,
    raised_at: str,
    key_source: str,
) -> FailureCopy:
    from agenthicc.config import PROVIDER_API_KEY_ENVVAR

    name = provider or "the provider"
    retry = FailureAction("Send the message again to retry.")
    if kind is FailureKind.MISSING_CREDENTIALS:
        if provider == "chatgpt":
            return FailureCopy(
                kind,
                "You are not signed in to ChatGPT.",
                FailureAction(
                    f"Run `{_LOGIN}`, or run /model to switch provider.", (_LOGIN, "/model")
                ),
            )
        env_var = PROVIDER_API_KEY_ENVVAR.get(provider, "")
        hint = (
            f"Set {env_var}, or run /model to switch provider."
            if env_var
            else "Add a key to the provider profile, or run /model to switch provider."
        )
        return FailureCopy(kind, f"No API key for {name}.", FailureAction(hint, ("/model",)))
    if kind is FailureKind.REJECTED_CREDENTIALS:
        # Which key, and under which profile, so the person knows what to fix (UXR-06 FR-4).
        source = key_source or PROVIDER_API_KEY_ENVVAR.get(provider, "")
        where = ", ".join(part for part in (source, f"profile {profile or 'default'}") if part)
        return FailureCopy(
            kind,
            f"{name} rejected the API key ({where}).",
            FailureAction("Set a valid key, or run /model to use another provider.", ("/model",)),
        )
    if kind in _PLAN_KINDS:
        return _plan_copy(kind, detail)
    if kind is FailureKind.RATE_LIMITED:
        wait = f"Wait {_seconds(retry_after_s)}" if retry_after_s else "Wait a moment"
        return FailureCopy(
            kind,
            f"Rate limited by {name}.",
            FailureAction(f"{wait}, then send the message again."),
        )
    if kind is FailureKind.OVERLOADED:
        return FailureCopy(kind, f"{name} is overloaded.", retry)
    if kind is FailureKind.CONTEXT_TOO_LONG:
        target = f"{model}'s" if model else "the model's"
        return FailureCopy(
            kind,
            f"The conversation is longer than {target} context.",
            FailureAction("Run /compact, then send the message again.", ("/compact",)),
        )
    if kind is FailureKind.MODEL_NOT_FOUND:
        named = f" named {model}" if model else " with that name"
        return FailureCopy(
            kind,
            f"{name} has no model{named}.",
            FailureAction("Run /model to choose another model.", ("/model",)),
        )
    if kind is FailureKind.BILLING:
        return FailureCopy(
            kind,
            f"{name} refused the request for billing reasons.",
            FailureAction(f"Check the {name} account's plan and credit."),
        )
    if kind is FailureKind.NETWORK:
        return FailureCopy(
            kind,
            f"Cannot reach {host or name}.",
            FailureAction("Check the network or proxy, then send the message again."),
        )
    if kind is FailureKind.TIMEOUT:
        within = f"in {_seconds(timeout_s)}" if timeout_s else "in time"
        return FailureCopy(kind, f"{name} did not answer {within}.", retry)
    if kind is FailureKind.CANCELLED:
        return FailureCopy(kind, "The turn was interrupted.", FailureAction(""))
    if kind is FailureKind.PROVIDER_PROTOCOL:
        where = f" at {_display_path(log_path)}" if log_path is not None else ""
        raised = f", raised at {raised_at}" if raised_at else ""
        return FailureCopy(
            kind,
            f"{name} sent a response the SDK could not read "
            f"(a non-conforming provider or proxy?){raised}.",
            FailureAction(
                f"Check the provider and its base_url, then run /logs for the traceback{where}.",
                ("/logs",),
            ),
        )
    where_raised = f" at {raised_at}" if raised_at else ""
    typed = f" ({exception_type}{where_raised})" if exception_type else ""
    where = f" at {_display_path(log_path)}" if log_path is not None else ""
    return FailureCopy(
        kind,
        f"The turn failed unexpectedly{typed}.",
        FailureAction(f"Run /logs to see the diagnostics log{where}.", ("/logs",)),
    )


_LOGIN = "agenthicc provider login chatgpt"
_USAGE_URL = "https://chatgpt.com/settings/usage"
_PLAN_KINDS = frozenset(
    {
        FailureKind.PLAN_SIGNED_OUT,
        FailureKind.PLAN_USAGE_DISABLED,
        FailureKind.PLAN_REAUTH,
        FailureKind.PLAN_FORBIDDEN,
        FailureKind.PLAN_NOT_ELIGIBLE,
        FailureKind.PLAN_USAGE_LIMIT,
        FailureKind.PLAN_UNSUPPORTED,
    }
)


def _plan_copy(kind: FailureKind, detail: str) -> FailureCopy:
    """The copy of a ChatGPT plan failure (PRD-268 section 6.9): one message, one action.

    Nothing here offers to resend, retry later by guessing a reset time, or switch route:
    a person picks an API-key provider with ``/model`` themselves.
    """
    switch = "/model"
    if kind is FailureKind.PLAN_SIGNED_OUT:
        return FailureCopy(
            kind,
            "You are not signed in to ChatGPT.",
            FailureAction(f"Run `{_LOGIN}`.", (_LOGIN,)),
        )
    if kind is FailureKind.PLAN_USAGE_DISABLED:
        return FailureCopy(
            kind,
            "ChatGPT plan usage is off.",
            FailureAction(
                f"Enable it when you sign in (`{_LOGIN}`), or run /model to use your own API key.",
                (_LOGIN, switch),
            ),
        )
    if kind is FailureKind.PLAN_REAUTH:
        return FailureCopy(
            kind,
            "Your ChatGPT session expired or the connection was removed.",
            FailureAction(f"Run `{_LOGIN}`.", (_LOGIN,)),
        )
    if kind is FailureKind.PLAN_FORBIDDEN:
        return FailureCopy(
            kind,
            "ChatGPT plan usage isn't permitted here (region or policy).",
            FailureAction(f"Check {_USAGE_URL}, or run /model to use your own API key.", (switch,)),
        )
    if kind is FailureKind.PLAN_NOT_ELIGIBLE:
        return FailureCopy(
            kind,
            "This ChatGPT account is not eligible for plan usage in other apps.",
            FailureAction(
                f"Check your plan at {_USAGE_URL}, or run /model to use your own API key.",
                (switch,),
            ),
        )
    if kind is FailureKind.PLAN_USAGE_LIMIT:
        return FailureCopy(
            kind,
            "Your ChatGPT plan usage limit was reached.",
            FailureAction(
                f"Manage usage at {_USAGE_URL}. Nothing was switched; /model picks another "
                "provider only if you choose it.",
                (switch,),
            ),
        )
    named = f" ({detail})" if detail else ""
    return FailureCopy(
        kind,
        f"ChatGPT plan usage does not support part of this request{named}.",
        FailureAction("Change that setting; the request was not sent again."),
    )


#: The fields a reported failure carries to every owner (the error event, headless JSON-lines,
#: a detached worker): identifiers and agenthicc's own copy, never provider text.
FAILURE_FIELDS: tuple[str, ...] = ("kind", "message", "action", "raised_at", "caused_by")


def failure_payload(
    copy: FailureCopy, *, raised_at: str = "", caused_by: str = ""
) -> dict[str, object]:
    """The :data:`FAILURE_FIELDS` of an ``error`` event.

    *raised_at* and *caused_by* are the identifiers-only projection of the exception
    (:mod:`agenthicc.runners.failure_trace`); each is left out when empty.
    """
    payload: dict[str, object] = {
        "kind": copy.kind.value,
        "message": copy.message,
        "action": copy.action.to_payload(),
    }
    if raised_at:
        payload["raised_at"] = raised_at
    if caused_by:
        payload["caused_by"] = caused_by
    return payload


def reported_failure(exc: BaseException) -> dict[str, object] | None:
    """The failure payload a turn attached to *exc* or one of its causes."""
    for item in exception_chain(exc):
        value = optional_attribute(item, FAILURE_ATTRIBUTE)
        if isinstance(value, dict) and isinstance(value.get("kind"), str):
            return {str(key): field for key, field in value.items()}
    return None


def failure_reason(exc: BaseException) -> str:
    """A one-line failure reason safe to persist: the turn's copy, else ``Type: text``.

    A failed agent turn's exception carries agenthicc's own message; any other
    exception is agenthicc's or an extension's, and keeps its text.
    """
    failure = reported_failure(exc)
    if failure is not None:
        return str(failure.get("message", ""))
    return f"{type(exc).__name__}: {exc}"
