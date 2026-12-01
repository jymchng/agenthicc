"""Sign in with ChatGPT protocol pieces (PRD-268 sections 2.3, 6.2 and 6.4).

Everything here is protocol, not policy: endpoints, PKCE, the authorize URL, the
callback parser, the token, refresh and revocation requests, and ID-token
verification. The interactive flow is :mod:`agenthicc.providers.chatgpt.login`,
refresh serialization is :mod:`agenthicc.providers.chatgpt.credentials`.

Endpoints and field names are OpenAI's published ones (SIWC sign-in guide and
token reference, fetched 2026-11-29); nothing here was run against OpenAI's
servers (PRD-268 section 15). The module imports only the standard library at
import time; ``httpx`` (through ``agenthicc_http_client``) and ``jwt`` (PyJWT) are
imported where they are used, so they are loaded to sign in and nowhere else.

Two clients share this module. The default is the Sign in with ChatGPT (SIWC) client
registered dynamically at the first sign-in. The other is **Codex's public client**
(:data:`CODEX_CLIENT_ID`), used only by the device-code sign-in
(:mod:`agenthicc.providers.chatgpt.device`): an unofficial use of Codex's registration that
the repository owner chose for machines with no browser (PRD-268 section 17). A record is a
Codex-client record exactly when its ``client_id`` is :data:`CODEX_CLIENT_ID`
(:func:`is_device_client`), and the few places where the two protocols differ (refresh
request, terminal refresh errors, ID-token nonce, expiry source, plan scope) branch on that
one test.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final
from urllib.parse import urlencode, urlsplit

from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTLoginError,
    bounded,
)

if TYPE_CHECKING:
    import httpx

__all__ = [
    "AGENT_NAME_HINT",
    "AUTH_CLAIM",
    "CODEX_CLIENT_ID",
    "DYNAMIC_CLIENT_ID",
    "ISSUER",
    "PLAN_SCOPE",
    "REDIRECT_HOST",
    "REDIRECT_PATH",
    "RESOURCE",
    "SCOPES",
    "TERMINAL_REFRESH_CODES",
    "CallbackResult",
    "ChatGPTEndpoints",
    "FormResponse",
    "IdTokenClaims",
    "JwksCache",
    "PKCEPair",
    "TokenResponse",
    "build_authorize_url",
    "build_redirect_uri",
    "default_endpoints",
    "discover_revocation_endpoint",
    "error_code",
    "exchange_code",
    "grants_plan_usage",
    "account_id_of",
    "is_device_client",
    "is_terminal_refresh_failure",
    "json_object",
    "new_nonce",
    "new_pkce",
    "new_state",
    "parse_callback",
    "parse_token_response",
    "post_form",
    "post_json",
    "refresh_tokens",
    "revoke_token",
    "unverified_claims",
    "validate_redirect_uri",
    "verify_id_token",
]

ISSUER: Final = "https://auth.openai.com"
#: The public API the plan token is for; sent in the authorize and every token request.
RESOURCE: Final = "https://api.openai.com/v1"
#: The client id of a first sign-in; the callback returns the issued one to save and reuse.
DYNAMIC_CLIENT_ID: Final = "dynamic_agent_client"
AGENT_NAME_HINT: Final = "agenthicc"
#: Codex's public OAuth client id (``codex-rs/login/src/auth/manager.rs``, ``CLIENT_ID``). The
#: device-code sign-in uses it, which OpenAI has not offered to other programs; see the module
#: docstring. It is also what tells a device-code record apart from a SIWC one.
CODEX_CLIENT_ID: Final = "app_EMoamEEZ73f0CkXaXp7hrann"
#: The ID-token claim that carries the ChatGPT account id (``chatgpt_account_id``).
AUTH_CLAIM: Final = "https://api.openai.com/auth"
#: Without this granted scope "a valid ID token alone does not authorize ChatGPT plan usage".
PLAN_SCOPE: Final = "chatgpt.tokens.use.direct"
SCOPES: Final[tuple[str, ...]] = (
    "openid",
    "profile",
    "email",
    "offline_access",
    "resource.invoke",
    PLAN_SCOPE,
)
#: OpenAI requires the literal loopback address ("Do not use localhost") and this path.
REDIRECT_HOST: Final = "127.0.0.1"
REDIRECT_PATH: Final = "/auth/callback"
#: Refresh errors after which the tokens are cleared and a new sign-in is required.
TERMINAL_REFRESH_CODES: Final = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)
#: Asymmetric algorithms an ID token may be signed with; ``none`` and HMAC never are.
_ID_TOKEN_ALGORITHMS: Final = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
)
#: Seconds of clock skew tolerated when checking an ID token's expiry.
_LEEWAY_S: Final = 60.0
_TOKEN_TIMEOUT_S: Final = 15.0


@dataclass(frozen=True, slots=True)
class ChatGPTEndpoints:
    """The OpenAI authorization server's endpoints (documented paths on one issuer)."""

    issuer: str
    authorization: str
    token: str
    revocation: str
    jwks: str
    discovery: str
    #: Codex client only (PRD-268 section 17): the device-code endpoints and the token
    #: endpoint Codex uses, which is not the SIWC one.
    device_usercode: str
    device_poll: str
    device_callback: str
    device_page: str
    codex_token: str

    @classmethod
    def for_issuer(cls, issuer: str) -> ChatGPTEndpoints:
        base = issuer.rstrip("/")
        return cls(
            issuer=base,
            authorization=f"{base}/api/accounts/authorize",
            token=f"{base}/api/accounts/oauth/token",
            revocation=f"{base}/api/accounts/oauth/revoke",
            jwks=f"{base}/.well-known/jwks.json",
            discovery=f"{base}/.well-known/openid-configuration",
            device_usercode=f"{base}/api/accounts/deviceauth/usercode",
            device_poll=f"{base}/api/accounts/deviceauth/token",
            device_callback=f"{base}/deviceauth/callback",
            device_page=f"{base}/codex/device",
            codex_token=f"{base}/oauth/token",
        )


def default_endpoints() -> ChatGPTEndpoints:
    """OpenAI's production endpoints."""
    return ChatGPTEndpoints.for_issuer(ISSUER)


def is_device_client(client_id: str) -> bool:
    """Whether *client_id* is Codex's public client, which only the device-code sign-in uses."""
    return client_id == CODEX_CLIENT_ID


def grants_plan_usage(client_id: str, scopes: tuple[str, ...]) -> bool:
    """Whether a sign-in of *client_id* that was granted *scopes* may use the plan.

    The SIWC client needs the granted :data:`PLAN_SCOPE`. Codex's client has no such scope
    (its scopes are ``api.connectors.read api.connectors.invoke`` and the OpenID ones); what
    its token may reach is the open question of the device-code route, answered by the route
    gate, not by a scope.
    """
    return True if is_device_client(client_id) else PLAN_SCOPE in scopes


# -- PKCE, state and nonce -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class PKCEPair:
    verifier: str = field(repr=False)
    challenge: str


def pkce_challenge(verifier: str) -> str:
    """The ``S256`` code challenge of *verifier* (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_pkce() -> PKCEPair:
    """A fresh verifier (86 characters, within RFC 7636's 43 to 128) and its challenge."""
    verifier = secrets.token_urlsafe(64)
    return PKCEPair(verifier=verifier, challenge=pkce_challenge(verifier))


def new_state() -> str:
    return secrets.token_urlsafe(32)


def new_nonce() -> str:
    return secrets.token_urlsafe(32)


# -- redirect URI and authorize URL --------------------------------------------


def build_redirect_uri(port: int) -> str:
    """``http://127.0.0.1:<port>/auth/callback``; only the port ever changes."""
    return validate_redirect_uri(f"http://{REDIRECT_HOST}:{port}{REDIRECT_PATH}")


def validate_redirect_uri(uri: str) -> str:
    """*uri* when it is exactly the loopback redirect OpenAI accepts, else an error."""
    parts = urlsplit(uri)
    try:
        port = parts.port
    except ValueError:
        port = None
    if (
        parts.scheme != "http"
        or parts.hostname != REDIRECT_HOST
        or parts.path != REDIRECT_PATH
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
        or port is None
        or not 0 < port < 65536
    ):
        raise ChatGPTLoginError(
            f"The redirect must be http://{REDIRECT_HOST}:<port>{REDIRECT_PATH}.",
            code="invalid_redirect",
        )
    return uri


def build_authorize_url(
    endpoints: ChatGPTEndpoints,
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    pkce: PKCEPair,
    host_id: str,
    first_sign_in: bool,
    id_token_hint: str = "",
) -> str:
    """The authorization URL (PRD-268 section 6.2 step 3).

    A first sign-in sends ``agent_name_hint``; a later one omits it and sends the
    retained ID token as ``id_token_hint`` when there is one.
    """
    validate_redirect_uri(redirect_uri)
    query: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(SCOPES),
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
        "ext_agent_host_id": host_id,
    }
    if first_sign_in:
        query["agent_name_hint"] = AGENT_NAME_HINT
    elif id_token_hint:
        query["id_token_hint"] = id_token_hint
    return f"{endpoints.authorization}?{urlencode(query)}"


# -- the callback --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CallbackResult:
    """A validated callback: the authorization code and the client id it names."""

    code: str = field(repr=False)
    #: The issued client id the callback returned, ``""`` when it returned none.
    client_id: str


def parse_callback(query: Mapping[str, str], *, expected_state: str) -> CallbackResult:
    """Validate a callback's query string.

    A wrong or missing ``state`` is rejected before anything else is read.
    ``access_denied`` ends the sign-in without an exchange.
    """
    state = query.get("state", "")
    if not state or not hmac.compare_digest(state.encode("utf-8"), expected_state.encode("utf-8")):
        raise ChatGPTLoginError("The sign-in response did not match this request.", code="state")
    error = query.get("error", "")
    if error == "access_denied":
        raise ChatGPTLoginError("Sign-in was cancelled in the browser.", code="access_denied")
    if error:
        raise ChatGPTLoginError(f"ChatGPT sign-in returned an error ({error[:60]}).", code=error)
    code = query.get("code", "")
    if not code:
        raise ChatGPTLoginError("The sign-in response carried no authorization code.")
    return CallbackResult(code=code, client_id=query.get("client_id", ""))


# -- token endpoint ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FormResponse:
    """A token-endpoint answer: status and the JSON object (empty when not JSON)."""

    status: int
    body: dict[str, object] = field(repr=False)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def error_code(body: Mapping[str, object]) -> str:
    """The OAuth ``error`` code of a response body, flat or nested, else ``""``."""
    value = body.get("error")
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        nested = value.get("code")
        if isinstance(nested, str):
            return nested
    return ""


async def post_form(
    url: str, data: Mapping[str, str], *, timeout_s: float = _TOKEN_TIMEOUT_S
) -> FormResponse:
    """POST *data* form-encoded to *url*. Network failures propagate as ``httpx.HTTPError``.

    Redirects are never followed: a token request goes to the URL it names.
    """
    from agenthicc.tools.http import agenthicc_http_client

    async with agenthicc_http_client(timeout=timeout_s, follow_redirects=False) as client:
        response = await client.post(url, data=dict(data))
    return FormResponse(status=response.status_code, body=json_object(response))


async def post_json(
    url: str, data: Mapping[str, str], *, timeout_s: float = _TOKEN_TIMEOUT_S
) -> FormResponse:
    """POST *data* JSON-encoded to *url* (Codex's refresh request). Redirects are not followed."""
    from agenthicc.tools.http import agenthicc_http_client

    async with agenthicc_http_client(timeout=timeout_s, follow_redirects=False) as client:
        response = await client.post(url, json=dict(data))
    return FormResponse(status=response.status_code, body=json_object(response))


def json_object(response: httpx.Response) -> dict[str, object]:
    try:
        parsed: object = response.json()
    except ValueError:
        return {}
    if isinstance(parsed, dict):
        return {str(key): value for key, value in parsed.items()}
    return {}


def unverified_claims(token: str) -> dict[str, object]:
    """The payload of the JWT *token*, **not verified** (``{}`` when it is not a JWT).

    Only for reading what the holder of a token is entitled to read anyway: when an opaque
    expiry is missing from a token response (Codex derives it from the access token's
    ``exp``) and the account id claim. Never use it to decide who someone is: that is
    :func:`verify_id_token`.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    padded = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        decoded: object = json.loads(base64.urlsafe_b64decode(padded))
    except ValueError:
        return {}
    if not isinstance(decoded, dict):
        return {}
    return {str(key): value for key, value in decoded.items()}


def account_id_of(id_token: str) -> str:
    """``chatgpt_account_id`` of the ID token's ``https://api.openai.com/auth`` claim (unverified).

    Codex sends it as the ``chatgpt-account-id`` header to ``chatgpt.com/backend-api/codex``,
    the route a device-code token is accepted on. Read it from a record's ID token, which was
    verified when the account signed in; ``""`` when the claim is absent.
    """
    claim = unverified_claims(id_token).get(AUTH_CLAIM)
    if isinstance(claim, dict):
        value = claim.get("chatgpt_account_id")
        if isinstance(value, str):
            return value
    return ""


def parse_instant(value: object) -> float | None:
    """``earliest_refresh_at`` as epoch seconds, or ``None`` for "no restriction".

    The live Phase 0 probe (2026-11-30) showed OpenAI sends it as an integer of epoch
    seconds, so a number is the only form read; anything else means no restriction.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


@dataclass(frozen=True, slots=True)
class TokenResponse:
    """A successful token or refresh response."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    id_token: str = field(repr=False)
    token_type: str
    expires_in: int
    #: The granted scopes; empty when the response omitted ``scope``.
    scopes: tuple[str, ...]
    earliest_refresh_at: float | None


def parse_token_response(
    body: Mapping[str, object],
    *,
    expiry_from_token: bool = False,
    now: Callable[[], float] = time.time,
) -> TokenResponse:
    """Read the token fields of *body* (``access_token`` is required).

    ``expires_in`` is required, except for Codex's client (*expiry_from_token*): its token
    and refresh responses carry only the three tokens, and Codex takes the expiry from the
    access token's own ``exp`` claim. Without either, the response is malformed and the
    caller stores nothing.
    """
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise ChatGPTAuthError("The token response carried no access token.", code="malformed")
    refresh = body.get("refresh_token")
    id_token = body.get("id_token")
    token_type = body.get("token_type")
    expires = body.get("expires_in")
    scope = body.get("scope")
    if expires is None and expiry_from_token:
        claim = unverified_claims(access).get("exp")
        if isinstance(claim, (int, float)) and not isinstance(claim, bool):
            expires = max(int(claim - now()), 1)
    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or expires <= 0:
        raise ChatGPTAuthError("The token response carried no valid expires_in.", code="malformed")
    return TokenResponse(
        access_token=access,
        refresh_token=refresh if isinstance(refresh, str) else "",
        id_token=id_token if isinstance(id_token, str) else "",
        token_type=token_type if isinstance(token_type, str) and token_type else "Bearer",
        expires_in=int(expires),
        scopes=tuple(scope.split()) if isinstance(scope, str) else (),
        earliest_refresh_at=parse_instant(body.get("earliest_refresh_at")),
    )


async def exchange_code(
    endpoints: ChatGPTEndpoints,
    *,
    client_id: str,
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> FormResponse:
    """The authorization-code exchange, with the same ``redirect_uri`` and ``resource``."""
    return await post_form(
        endpoints.token,
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "resource": RESOURCE,
        },
    )


async def refresh_tokens(
    endpoints: ChatGPTEndpoints, *, client_id: str, refresh_token: str
) -> FormResponse:
    """The refresh grant of *client_id*'s protocol.

    SIWC: a form body to the SIWC token endpoint, ``resource`` sent, ``scope`` omitted.
    Codex's client: a JSON body ``{client_id, grant_type, refresh_token}`` to Codex's token
    endpoint, no ``resource`` (``codex-rs/login/src/auth/manager.rs``).
    """
    if is_device_client(client_id):
        return await post_json(
            endpoints.codex_token,
            {"client_id": client_id, "grant_type": "refresh_token", "refresh_token": refresh_token},
        )
    return await post_form(
        endpoints.token,
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
            "resource": RESOURCE,
        },
    )


def is_terminal_refresh_failure(client_id: str, status: int, code: str) -> bool:
    """Whether a failed refresh means the tokens are dead and a new sign-in is required.

    A terminal OpenAI code is terminal for either client. Codex also treats every HTTP 401
    from its refresh as permanent, whatever the body says.
    """
    return code in TERMINAL_REFRESH_CODES or (is_device_client(client_id) and status == 401)


async def discover_revocation_endpoint(endpoints: ChatGPTEndpoints) -> str:
    """The revocation endpoint from the discovery document, else the documented one.

    A discovered URL must be on the issuer's origin, so a tampered document cannot
    redirect a refresh token elsewhere.
    """
    from agenthicc.tools.http import agenthicc_http_client

    try:
        async with agenthicc_http_client(
            timeout=_TOKEN_TIMEOUT_S, follow_redirects=False
        ) as client:
            response = await client.get(endpoints.discovery)
        document = json_object(response) if response.status_code == 200 else {}
    except Exception:  # noqa: BLE001 - discovery is an optimisation; the documented URL remains
        return endpoints.revocation
    found = document.get("revocation_endpoint")
    if isinstance(found, str) and _origin(found) == _origin(endpoints.issuer):
        return found
    return endpoints.revocation


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = -1
    return parts.scheme, parts.hostname or "", port


async def revoke_token(
    endpoints: ChatGPTEndpoints, *, client_id: str, refresh_token: str
) -> FormResponse:
    """POST the refresh token to the discovered revocation endpoint (an empty 200 succeeds)."""
    url = await discover_revocation_endpoint(endpoints)
    return await post_form(
        url,
        {"token": refresh_token, "token_type_hint": "refresh_token", "client_id": client_id},
    )


# -- ID token ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IdTokenClaims:
    """The verified identity of an ID token."""

    subject: str
    email: str


class JwksCache:
    """Fetches an issuer's JWKS once and serves it from memory.

    :meth:`keys` re-fetches only when asked to (``force``), which the verifier does
    once when a token names a key id the cached set lacks (key rotation).
    """

    def __init__(self, url: str) -> None:
        self.url = url
        self._keys: list[dict[str, object]] | None = None
        #: How many times the set was fetched; tests assert it stays at one.
        self.fetches = 0

    async def keys(self, *, force: bool = False) -> list[dict[str, object]]:
        if self._keys is not None and not force:
            return self._keys
        from agenthicc.tools.http import agenthicc_http_client

        try:
            async with agenthicc_http_client(
                timeout=_TOKEN_TIMEOUT_S, follow_redirects=False
            ) as client:
                response = await client.get(self.url)
        except Exception as exc:  # noqa: BLE001 - reported as one bounded line
            raise ChatGPTLoginError(
                "Could not fetch OpenAI's signing keys to verify the ID token.", code="jwks"
            ) from exc
        self.fetches += 1
        body = json_object(response) if response.status_code == 200 else {}
        raw = body.get("keys")
        if not isinstance(raw, list):
            raise ChatGPTLoginError("OpenAI's signing keys could not be read.", code="jwks")
        self._keys = [
            {str(key): value for key, value in item.items()}
            for item in raw
            if isinstance(item, dict)
        ]
        return self._keys


async def verify_id_token(
    id_token: str,
    *,
    endpoints: ChatGPTEndpoints,
    client_id: str,
    nonce: str | None,
    jwks: JwksCache,
    clock: Callable[[], float] = time.time,
) -> IdTokenClaims:
    """Verify signature (JWKS), issuer, audience, expiry and nonce; return the identity.

    Fails closed: any failure to verify is a :class:`ChatGPTLoginError` and no sign-in.
    The audience must equal the *issued* client id (for the device-code sign-in,
    :data:`CODEX_CLIENT_ID`). ``sub`` is the identity.

    *nonce* is the value the authorize request sent and must come back. The device-code
    flow has no authorize request and so sends none: it passes ``None``, and the nonce is
    then not checked. Signature, issuer, audience and expiry are checked either way.
    """
    import jwt  # lazy: PyJWT is a base dependency, but only sign-in loads it

    def fail(reason: str) -> ChatGPTLoginError:
        return ChatGPTLoginError(
            f"The ChatGPT ID token failed verification ({reason}).", code="id_token"
        )

    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise fail("malformed") from exc
    algorithm = header.get("alg")
    if algorithm not in _ID_TOKEN_ALGORITHMS:
        raise fail("unsupported algorithm")
    key_id = header.get("kid")

    def select(keys: list[dict[str, object]]) -> dict[str, object] | None:
        for item in keys:
            if key_id is not None and item.get("kid") == key_id:
                return item
        if key_id is None and len(keys) == 1:
            return keys[0]
        return None

    jwk = select(await jwks.keys())
    if jwk is None:
        jwk = select(await jwks.keys(force=True))
    if jwk is None:
        raise fail("unknown signing key")
    try:
        key = jwt.PyJWK.from_dict(jwk).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=list(_ID_TOKEN_ALGORITHMS),
            audience=client_id,
            issuer=endpoints.issuer,
            options={"require": ["exp", "iss", "aud", "sub"], "verify_exp": False},
        )
    except jwt.PyJWTError as exc:
        raise fail(type(exc).__name__.removesuffix("Error").lower() or "invalid") from exc
    expiry = claims.get("exp")
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
        raise fail("no expiry")
    if float(expiry) + _LEEWAY_S < clock():
        raise fail("expired")
    if nonce is not None:
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not hmac.compare_digest(
            token_nonce.encode("utf-8"), nonce.encode("utf-8")
        ):
            raise fail("nonce")
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise fail("no subject")
    email = claims.get("email")
    return IdTokenClaims(subject=subject, email=email if isinstance(email, str) else "")


def describe_failure(status: int, body: Mapping[str, object]) -> str:
    """One bounded line naming a failed token request's status and OAuth code."""
    code = error_code(body)
    return bounded(f"HTTP {status}" + (f" ({code[:60]})" if code else ""))
