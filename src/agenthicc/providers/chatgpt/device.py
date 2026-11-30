"""Codex's device-code sign-in, for a machine with no browser (PRD-268 section 17).

``agenthicc provider login chatgpt --device-code`` runs the protocol of ``codex login
--device-auth`` as written in Codex's open source (``codex-rs/login/src/device_code_auth.rs``,
``server.rs`` and ``auth/manager.rs``):

1. ``POST {issuer}/api/accounts/deviceauth/usercode`` with ``{"client_id": ...}`` returns a
   device id, a one-time ``user_code`` and a polling ``interval`` (a *string* in Codex's
   parser). The person opens ``{issuer}/codex/device`` on any device and enters the code; it
   expires after 15 minutes.
2. ``POST {issuer}/api/accounts/deviceauth/token`` with the device id and user code. HTTP 403
   and 404 mean "not approved yet": sleep ``interval`` and ask again. A 200 returns the
   ``authorization_code`` and the PKCE ``code_verifier`` OpenAI generated.
3. ``POST {issuer}/oauth/token`` (form): ``authorization_code`` grant with the fixed
   ``redirect_uri={issuer}/deviceauth/callback`` returns ``id_token``, ``access_token`` and
   ``refresh_token``.

**This is an unofficial use of Codex's client registration** (:data:`oauth.CODEX_CLIENT_ID`).
OpenAI has not offered that client to other programs; the repository owner chose it for the
device flow and overrode PRD-268 D-1 for this flow only. Nothing here was run against OpenAI's
servers (PRD-268 section 15): the shapes are Codex's source, reproduced by the tests' fake
server.

This module is protocol and the store-writing sign-in. It sends the resulting token nowhere:
which endpoint accepts it is unknown (``scripts/chatgpt_device_probe.py`` finds out), so the
credential is gated (:mod:`agenthicc.providers.chatgpt.gate`). ``scripts/chatgpt_device_probe.py``
imports :func:`request_device_code` and :func:`complete_device_login` from here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.credentials import exclusive_account
from agenthicc.providers.chatgpt.errors import ChatGPTLoginError
from agenthicc.providers.chatgpt.login import LoginResult
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore

if TYPE_CHECKING:
    import httpx

__all__ = [
    "MAX_WAIT_S",
    "UNOFFICIAL_NOTICE",
    "ChatGPTDeviceLogin",
    "DeviceApproval",
    "DeviceCode",
    "account_id_of",
    "await_approval",
    "complete_device_login",
    "exchange_approval",
    "parse_interval",
    "request_device_code",
]

#: How long Codex waits for the approval (``poll_for_token``: ``15 * 60`` seconds).
MAX_WAIT_S: Final = 15 * 60.0
DEFAULT_INTERVAL_S: Final = 5.0
MIN_INTERVAL_S: Final = 1.0
_REQUEST_TIMEOUT_S: Final = 30.0
_AUTH_CLAIM: Final = "https://api.openai.com/auth"

UNOFFICIAL_NOTICE: Final = (
    "This sign-in uses Codex's public client registration, which OpenAI has not offered to "
    "other programs. It is an unofficial use, it may stop working, and your account is "
    "subject to OpenAI's terms. Use only your own account."
)

Sleeper = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]


@dataclass(frozen=True, slots=True)
class DeviceCode:
    """What OpenAI returns for a new device sign-in (Codex's ``UserCodeResp``)."""

    device_auth_id: str = field(repr=False)
    user_code: str
    interval_s: float
    verification_url: str


@dataclass(frozen=True, slots=True)
class DeviceApproval:
    """The approved sign-in: the one-time code and PKCE verifier to exchange for tokens."""

    authorization_code: str = field(repr=False)
    code_verifier: str = field(repr=False)


def parse_interval(value: object) -> float:
    """The polling interval in seconds: Codex deserializes a *string*; a number is accepted too."""
    if isinstance(value, bool):
        return DEFAULT_INTERVAL_S
    if isinstance(value, (int, float)):
        return max(float(value), MIN_INTERVAL_S)
    if isinstance(value, str):
        try:
            return max(float(value.strip()), MIN_INTERVAL_S)
        except ValueError:
            return DEFAULT_INTERVAL_S
    return DEFAULT_INTERVAL_S


async def request_device_code(
    client: httpx.AsyncClient, endpoints: oauth.ChatGPTEndpoints
) -> DeviceCode:
    """Step 1: ask for a user code (Codex's ``request_user_code``)."""
    response = await client.post(
        endpoints.device_usercode, json={"client_id": oauth.CODEX_CLIENT_ID}
    )
    if response.status_code == 404:
        raise ChatGPTLoginError(
            "Device-code sign-in is not enabled for this client (HTTP 404).",
            code="device_not_enabled",
        )
    body = oauth.json_object(response)
    if not response.is_success:
        raise ChatGPTLoginError(
            f"The device-code request failed ({oauth.describe_failure(response.status_code, body)}).",
            code=oauth.error_code(body) or f"http_{response.status_code}",
        )
    device_auth_id = body.get("device_auth_id")
    user_code = body.get("user_code") or body.get("usercode")
    if not isinstance(device_auth_id, str) or not isinstance(user_code, str):
        raise ChatGPTLoginError(
            "The device-code response had no device id or user code.", code="malformed"
        )
    return DeviceCode(
        device_auth_id=device_auth_id,
        user_code=user_code,
        interval_s=parse_interval(body.get("interval")),
        verification_url=endpoints.device_page,
    )


async def await_approval(
    client: httpx.AsyncClient,
    device: DeviceCode,
    endpoints: oauth.ChatGPTEndpoints,
    *,
    sleep: Sleeper = asyncio.sleep,
    clock: Clock = time.monotonic,
    max_wait_s: float = MAX_WAIT_S,
) -> DeviceApproval:
    """Step 2: poll until the person approves (Codex's ``poll_for_token``).

    403 and 404 mean "not approved yet"; any other failure ends the sign-in. A failure to
    reach OpenAI while waiting is tolerated until the deadline (a person may take minutes).
    """
    import httpx

    started = clock()
    polled: dict[str, object] | None = None
    while polled is None:
        try:
            response = await client.post(
                endpoints.device_poll,
                json={"device_auth_id": device.device_auth_id, "user_code": device.user_code},
            )
        except httpx.TransportError:
            pass  # wait and ask again until the deadline
        else:
            if response.is_success:
                polled = oauth.json_object(response)
                continue
            if response.status_code not in (403, 404):
                raise ChatGPTLoginError(
                    f"Device-code approval failed (HTTP {response.status_code}).",
                    code=f"http_{response.status_code}",
                )
        remaining = max_wait_s - (clock() - started)
        if remaining <= 0:
            raise ChatGPTLoginError(
                "The device code expired before it was approved. Run the command again.",
                code="device_code_expired",
            )
        await sleep(min(device.interval_s, remaining))
    authorization_code = polled.get("authorization_code")
    code_verifier = polled.get("code_verifier")
    if not isinstance(authorization_code, str) or not isinstance(code_verifier, str):
        raise ChatGPTLoginError(
            "The approval response lacked the authorization code.", code="malformed"
        )
    return DeviceApproval(authorization_code=authorization_code, code_verifier=code_verifier)


async def exchange_approval(
    client: httpx.AsyncClient,
    approval: DeviceApproval,
    endpoints: oauth.ChatGPTEndpoints,
    *,
    now: Clock = time.time,
) -> oauth.TokenResponse:
    """Step 3: exchange the approved code for tokens (Codex's ``exchange_code_for_tokens``)."""
    response = await client.post(
        endpoints.codex_token,
        data={
            "grant_type": "authorization_code",
            "code": approval.authorization_code,
            "redirect_uri": endpoints.device_callback,
            "client_id": oauth.CODEX_CLIENT_ID,
            "code_verifier": approval.code_verifier,
        },
    )
    body = oauth.json_object(response)
    if not response.is_success:
        raise ChatGPTLoginError(
            "ChatGPT refused the device sign-in "
            f"({oauth.describe_failure(response.status_code, body)}).",
            code=oauth.error_code(body) or f"http_{response.status_code}",
        )
    return oauth.parse_token_response(body, expiry_from_token=True, now=now)


async def complete_device_login(
    client: httpx.AsyncClient,
    device: DeviceCode,
    endpoints: oauth.ChatGPTEndpoints,
    *,
    sleep: Sleeper = asyncio.sleep,
    clock: Clock = time.monotonic,
    now: Clock = time.time,
    max_wait_s: float = MAX_WAIT_S,
) -> oauth.TokenResponse:
    """Steps 2 and 3: wait for the approval, then exchange it for tokens."""
    approval = await await_approval(
        client, device, endpoints, sleep=sleep, clock=clock, max_wait_s=max_wait_s
    )
    return await exchange_approval(client, approval, endpoints, now=now)


def account_id_of(id_token: str) -> str:
    """``chatgpt_account_id`` of the ID token's ``https://api.openai.com/auth`` claim (unverified).

    Codex sends it as the ``chatgpt-account-id`` header to ``chatgpt.com/backend-api/codex``.
    Only the probe reads it; no agenthicc request does.
    """
    claim = oauth.unverified_claims(id_token).get(_AUTH_CLAIM)
    if isinstance(claim, dict):
        value = claim.get("chatgpt_account_id")
        if isinstance(value, str):
            return value
    return ""


class ChatGPTDeviceLogin:
    """One device-code sign-in against *endpoints*, writing into *store*."""

    def __init__(
        self,
        store: ChatGPTStore,
        *,
        endpoints: oauth.ChatGPTEndpoints | None = None,
        announce: Callable[[str], None] = print,
        clock: Clock = time.time,
        monotonic: Clock = time.monotonic,
        sleep: Sleeper = asyncio.sleep,
        max_wait_s: float = MAX_WAIT_S,
    ) -> None:
        self._store = store
        self._endpoints = endpoints if endpoints is not None else oauth.default_endpoints()
        self._announce = announce
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._max_wait_s = max_wait_s

    async def run(self, *, background_consent: bool) -> LoginResult:
        """Sign in; the device account replaces any earlier one and becomes the active one."""
        import httpx

        from agenthicc.tools.http import agenthicc_http_client

        host_id = self._store.host_id()
        try:
            async with agenthicc_http_client(
                timeout=_REQUEST_TIMEOUT_S, follow_redirects=False
            ) as client:
                device = await request_device_code(client, self._endpoints)
                self._announce(
                    "Sign in to ChatGPT from any device with a browser:\n"
                    f"  1. Open {device.verification_url}\n"
                    f"  2. Enter this one-time code: {device.user_code}"
                    f"   (expires in {int(self._max_wait_s // 60)} minutes)\n"
                    "Continue only if you started this sign-in; if anyone else gave you the "
                    "code, stop.\n"
                    f"{UNOFFICIAL_NOTICE}"
                )
                tokens = await complete_device_login(
                    client,
                    device,
                    self._endpoints,
                    sleep=self._sleep,
                    clock=self._monotonic,
                    now=self._clock,
                    max_wait_s=self._max_wait_s,
                )
        except httpx.HTTPError as exc:
            raise ChatGPTLoginError(
                "Could not reach ChatGPT to sign in. Run the command again.", code="network"
            ) from exc
        if not tokens.id_token:
            raise ChatGPTLoginError("The token response carried no ID token.", code="id_token")
        if not tokens.refresh_token:
            raise ChatGPTLoginError(
                "ChatGPT issued no refresh token (offline_access was not granted).",
                code="no_refresh_token",
            )
        claims = await oauth.verify_id_token(
            tokens.id_token,
            endpoints=self._endpoints,
            client_id=oauth.CODEX_CLIENT_ID,
            nonce=None,
            jwks=oauth.JwksCache(self._endpoints.jwks),
            clock=self._clock,
        )
        record = ChatGPTRecord(
            email=claims.email,
            issuer=self._endpoints.issuer,
            subject=claims.subject,
            client_id=oauth.CODEX_CLIENT_ID,
            ext_agent_host_id=host_id,
            id_token=tokens.id_token,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            token_type=tokens.token_type,
            expires_in=tokens.expires_in,
            scopes=tokens.scopes,
            saved_at=self._clock(),
            earliest_refresh_at=tokens.earliest_refresh_at,
            background_consent=background_consent,
            plan_usage_enabled=oauth.grants_plan_usage(oauth.CODEX_CLIENT_ID, tokens.scopes),
        )
        async with exclusive_account(self._store, oauth.CODEX_CLIENT_ID):
            self._store.save(record)
            self._store.set_active(oauth.CODEX_CLIENT_ID)
        return LoginResult(
            client_id=record.client_id,
            email=claims.email,
            subject=claims.subject,
            plan_usage_enabled=record.plan_usage_enabled,
            background_consent=background_consent,
        )
