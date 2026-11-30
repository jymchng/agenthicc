"""Errors of the ChatGPT plan credential code (PRD-268).

Every message is one bounded line that names one action and never contains a
token, an authorization code or a client secret. The exceptions carry OpenAI's
error code (when there is one) so callers can branch without parsing prose.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

__all__ = [
    "ChatGPTAuthError",
    "ChatGPTExtraMissingError",
    "ChatGPTInferenceNotWiredError",
    "ChatGPTLoginError",
    "ChatGPTPersistError",
    "ChatGPTPlanError",
    "ChatGPTReauthenticationRequired",
    "ChatGPTRefreshError",
    "ChatGPTStoreError",
    "plan_error_of",
]

#: A user-visible message never exceeds this many characters.
MAX_MESSAGE_CHARS = 240


def bounded(text: str) -> str:
    """*text* on one line, cut to :data:`MAX_MESSAGE_CHARS`."""
    line = " ".join(text.split())
    if len(line) <= MAX_MESSAGE_CHARS:
        return line
    return line[: MAX_MESSAGE_CHARS - 3] + "..."


class ChatGPTAuthError(Exception):
    """Base class: a sign-in, refresh or storage problem with one action to take."""

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(bounded(message))
        #: OpenAI's error code (``invalid_grant``, ...) or an agenthicc one; may be empty.
        self.code = code


class ChatGPTExtraMissingError(ChatGPTAuthError):
    """The optional ``chatgpt`` extra (PyJWT) is not installed; login fails closed."""

    def __init__(self) -> None:
        super().__init__(
            "Verifying the ChatGPT ID token needs the chatgpt extra. "
            "Run: pip install 'agenthicc[chatgpt]'",
            code="extra_missing",
        )


class ChatGPTInferenceNotWiredError(ChatGPTAuthError):
    """A device-code credential was asked for a token while it has no inference route.

    Raised by :meth:`~agenthicc.providers.chatgpt.credentials.ChatGPTCredentials.access_token`
    so that nothing can send the token to a host it was not shown to work with (fail closed).
    """

    def __init__(self) -> None:
        from agenthicc.providers.chatgpt.gate import DEVICE_CODE_INFERENCE_REFUSAL

        super().__init__(DEVICE_CODE_INFERENCE_REFUSAL, code="inference_not_wired")


class ChatGPTLoginError(ChatGPTAuthError):
    """The interactive sign-in failed; nothing usable was stored."""


class ChatGPTStoreError(ChatGPTAuthError):
    """A credential record or the host id could not be read or is malformed."""


class ChatGPTPersistError(ChatGPTAuthError):
    """A credential record could not be written.

    After a refresh this matters: the token endpoint may already have rotated
    the refresh token, so the old one must not be assumed valid.
    """


class ChatGPTReauthenticationRequired(ChatGPTAuthError):
    """The session cannot continue without a new sign-in (revoked, expired, reused)."""


class ChatGPTRefreshError(ChatGPTAuthError):
    """A refresh failed without invalidating the credential; it may be retried later."""


# -- request-time failures (PRD-268 section 6.9) -----------------------------------------


class ChatGPTPlanError(Exception):
    """A failed ChatGPT plan request, typed so the retry classifiers can recognise it.

    lauren-ai's transport raises its own ``TransportError`` family; :func:`plan_error_of`
    reads one of those (or a failure of the token source) into this type, which carries what
    the retry and copy code need: OpenAI's error ``code``, the HTTP ``status``, the offending
    request ``param``, OpenAI's ``request_id`` and whether the request may be sent again.
    ``kind`` is the :class:`~agenthicc.runners.failure_kinds.FailureKind` value, or ``""``
    when the generic classification decides. The message never contains a token or a body.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "",
        code: str = "",
        status: int = 0,
        param: str = "",
        request_id: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(bounded(message))
        self.kind = kind
        self.code = code
        self.status = status
        self.param = param
        self.request_id = request_id
        self.retryable = retryable


#: lauren-ai's label for a request made through ``OpenAIResponsesTransport``; agenthicc's only
#: user of that transport is the ``chatgpt`` provider.
RESPONSES_PROVIDER_LABEL: Final = "openai_responses"
_PREFIX: Final = "subscription_sharing_"

#: Suffix of a documented ``subscription_sharing_*`` code -> (failure kind, retryable).
_BY_SUFFIX: Final[Mapping[str, tuple[str, bool]]] = {
    "user_not_eligible": ("plan_not_eligible", False),
    "usage_limit_exceeded": ("plan_usage_limit", False),
    "usage_unavailable": ("overloaded", True),
    "user_unavailable": ("overloaded", True),
    "unsupported_capability": ("plan_unsupported", False),
    "route_not_supported": ("internal", False),
    "invalid_user": ("plan_reauth", False),
}
_UNSUPPORTED_CODES: Final = frozenset({"unsupported_value", "unsupported_parameter"})
_UNSUPPORTED_PARAMETER: Final = re.compile(
    r"unsupported parameter:\s*([A-Za-z0-9_.\[\]-]{1,64})", re.I
)
_PARAM: Final = re.compile(r"[A-Za-z0-9_.\[\]-]{1,64}")


def _attr(item: BaseException, name: str) -> object:
    """An optional attribute of a provider exception, or ``None`` (no dynamic ``getattr``)."""
    try:
        return object.__getattribute__(item, name)
    except AttributeError:
        return None


def _names(exc: BaseException) -> set[str]:
    return {cls.__name__ for cls in type(exc).__mro__}


def _chain(exc: BaseException) -> tuple[BaseException, ...]:
    found: list[BaseException] = []
    pending: list[BaseException | None] = [exc]
    while pending and len(found) < 8:
        item = pending.pop(0)
        if item is None or any(item is seen for seen in found):
            continue
        found.append(item)
        pending.extend((item.__cause__, item.__context__))
    return tuple(found)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _body_fields(body: object) -> tuple[str, str, str]:
    """``(code, param, message)`` of an OpenAI error body, in either of its two shapes.

    The plan route answers with ``{"error": {"code", "message", "param", "type"}}`` (the
    SDK hands over the inner object) or, for some refusals, ``{"detail": "..."}``
    (observed for ``temperature``). A ``detail`` mapping is read like an error object.
    """
    if not isinstance(body, Mapping):
        return "", "", ""
    inner = body.get("error")
    error: Mapping[str, object] = inner if isinstance(inner, Mapping) else body
    detail = body.get("detail")
    if isinstance(detail, Mapping):
        error = {**error, **detail}
    code = _text(error.get("code"))
    if not code:
        kind = _text(error.get("type"))
        code = kind if kind.startswith((_PREFIX, "chatpass_")) else ""
    message = _text(error.get("message")) or _text(detail)
    param = _text(error.get("param"))
    if not param:
        match = _UNSUPPORTED_PARAMETER.search(message)
        param = match.group(1) if match else ""
    return code.casefold(), param if _PARAM.fullmatch(param) else "", message


def _auth_failure(exc: ChatGPTAuthError) -> ChatGPTPlanError:
    """A failure of the token source (the ``api_key`` callable) read as a plan error."""
    code = exc.code
    if isinstance(exc, ChatGPTReauthenticationRequired):
        kind = {"signed_out": "plan_signed_out", "plan_usage_disabled": "plan_usage_disabled"}.get(
            code, "plan_reauth"
        )
        return ChatGPTPlanError(str(exc), kind=kind, code=code)
    if isinstance(exc, ChatGPTPersistError):
        return ChatGPTPlanError(str(exc), kind="plan_reauth", code=code)
    if isinstance(exc, ChatGPTRefreshError):
        if code == "network":
            return ChatGPTPlanError(str(exc), kind="network", code=code, retryable=True)
        if code == "refresh_not_yet_allowed" or code in ("http_429",) or code.startswith("http_5"):
            return ChatGPTPlanError(str(exc), kind="overloaded", code=code, retryable=True)
        return ChatGPTPlanError(str(exc), kind="plan_reauth", code=code)
    return ChatGPTPlanError(str(exc), code=code)


def plan_error_of(exc: BaseException) -> ChatGPTPlanError | None:
    """*exc* as a :class:`ChatGPTPlanError`, or ``None`` when it is not a ChatGPT plan failure.

    A failure is the plan's when its chain holds a failure of the token source
    (:class:`ChatGPTAuthError`), a lauren-ai ``TransportError`` labelled ``openai_responses``
    or a ``ResponsesStreamError``. The mapping is PRD-268 section 6.9 and the usage-limit,
    eligibility and unavailability codes come from OpenAI's errors page; the usage-limit body
    was never observed live.
    """
    chain = _chain(exc)
    for item in chain:
        if isinstance(item, ChatGPTAuthError):
            return _auth_failure(item)
    transport = next(
        (
            item
            for item in chain
            if _text(_attr(item, "provider")) == RESPONSES_PROVIDER_LABEL
            or "ResponsesStreamError" in _names(item)
        ),
        None,
    )
    if transport is None:
        return None
    status = 0
    code = param = request_id = ""
    for item in chain:
        value = _attr(item, "status_code")
        if not status and isinstance(value, int) and not isinstance(value, bool) and value > 0:
            status = value
        if "ResponsesStreamError" in _names(item):
            code = code or _text(_attr(item, "code")).casefold()
            param = param or _text(_attr(item, "param"))
            request_id = request_id or _text(_attr(item, "response_id"))
        elif "APIStatusError" in _names(item) or "APIError" in _names(item):
            body_code, body_param, _message = _body_fields(_attr(item, "body"))
            code, param = code or body_code, param or body_param
            request_id = request_id or _text(_attr(item, "request_id"))
    transient = any("TransientTransportError" in _names(item) for item in chain)
    where = f"HTTP {status}" if status else "the stream"
    label = f"ChatGPT plan request failed ({where}{', ' + code if code else ''})"
    suffix = code.removeprefix(_PREFIX) if code.startswith(_PREFIX) else ""
    if suffix in _BY_SUFFIX:
        kind, retryable = _BY_SUFFIX[suffix]
    elif code.startswith("chatpass_"):
        kind, retryable = "internal", False
    elif status == 401:
        kind, retryable = "plan_reauth", False
    elif status == 403:
        kind, retryable = "plan_forbidden", False
    elif status == 429:
        kind, retryable = "rate_limited", True
    elif status >= 500:
        kind, retryable = "overloaded", True
    elif code in _UNSUPPORTED_CODES or (status == 400 and param and not code):
        kind, retryable = "plan_unsupported", False
    elif status:
        kind, retryable = "", False
    else:
        kind, retryable = "", transient
    return ChatGPTPlanError(
        label,
        kind=kind,
        code=code,
        status=status,
        param=param,
        request_id=request_id,
        retryable=retryable,
    )
