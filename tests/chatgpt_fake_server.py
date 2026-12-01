"""A fake Sign in with ChatGPT authorization server for tests (PRD-268 section 11).

It speaks the protocol as the PRD describes it from OpenAI's pages: dynamic client
registration (the authorize step issues a client id and returns it on the callback),
PKCE ``S256`` checking, ``resource`` checking, a token endpoint with refresh-token
rotation and reuse detection, a revocation endpoint, a discovery document and a JWKS
that signs real ID tokens.

It is a stand-in, not a recording: nothing here was captured from OpenAI. Its knobs
make each documented failure reproducible. ``/v1/models`` serves the shape the live
Phase 0 probe saw (``{"models": [...]}``, ``visibility`` ``list`` or ``hide``) and
``/v1/responses`` answers each request with the next scripted reply (server-sent events or an
error body), recording the request body and bearer token so a test can assert on both.

It also speaks Codex's device-code protocol as ``codex-rs/login`` writes it (PRD-268 section
17): ``POST /api/accounts/deviceauth/usercode`` (the ``interval`` is a string), ``POST
/api/accounts/deviceauth/token`` (403 and 404 until approved), the form
``authorization_code`` exchange at ``POST /oauth/token`` and Codex's JSON ``refresh_token``
grant at the same path, which rejects a ``resource`` field. Its tokens carry no ``expires_in``
(the access token is a JWT with ``exp``), its refresh failures use Codex's nested error shape
and HTTP 401, and its ID token has the audience of Codex's client, no nonce and the
``https://api.openai.com/auth`` account claim.

A device-code token works only on the codex route, as the owner's live probe (2026-12-01) found:
``/v1/models`` answers 403 and ``/v1/responses`` 401 (``missing scope``) for it, while
``/backend-api/codex/responses`` accepts it. The fake serves that route the way the probe and
Codex's source describe it: the bearer must be a device-code access token, ``chatgpt-account-id``
must name the account, ``GET /backend-api/codex/models`` needs the ``client_version`` query, and a
request carrying ``max_output_tokens`` or ``temperature`` is refused. Only the accepted request
and the missing-``client_version`` refusal are live observations; the rest is the fake's own rule.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import urlencode

import jwt
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

PLAN_SCOPE = "chatgpt.tokens.use.direct"
CODEX_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CODEX_ACCOUNT_ID = "acct-fake-1"
ALL_SCOPES = ("openid", "profile", "email", "offline_access", "resource.invoke", PLAN_SCOPE)
KEY_ID = "test-key-1"


def _b64(number: int) -> str:
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@dataclass
class _Grant:
    client_id: str
    challenge: str
    redirect_uri: str
    nonce: str
    used: bool = False


@dataclass
class FakeSIWC:
    """The server and its knobs. Start it with ``await server.start()``."""

    key: RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    #: Scopes the token response grants.
    granted_scopes: tuple[str, ...] = ALL_SCOPES
    expires_in: int = 3600
    #: Added to every token response as ``earliest_refresh_at`` (epoch seconds) when set.
    earliest_refresh_at: float | None = None
    #: Seconds a refresh request is held, to force overlap between processes.
    refresh_delay_s: float = 0.0
    #: ID-token tampering knobs.
    id_token_audience: str | None = None
    id_token_nonce: str | None = None
    id_token_issuer: str | None = None
    id_token_expiry_offset_s: float = 3600.0
    sign_with_other_key: bool = False
    #: The issued client id is this prefix plus a counter.
    client_id_prefix: str = "oaiapp_fake"
    #: Return this client id on the callback instead of the issued one.
    callback_client_id: str | None = None
    #: Answer the callback with this OAuth error instead of a code.
    callback_error: str | None = None
    #: Scripted answers to the next token requests: ``(status, body)``, consumed in order.
    token_failures: list[tuple[int, dict[str, object]]] = field(default_factory=list)
    revoke_failures: list[int] = field(default_factory=list)
    #: Corrupt the state echoed on the callback.
    callback_state_override: str | None = None
    #: Replace the echoed code (so the exchange fails).
    subject: str = "user-123"
    email: str = "person@example.com"
    #: ``GET /v1/models`` answer; the default is the shape the live probe recorded.
    models_body: dict[str, object] | None = None
    #: Scripted ``POST /v1/responses`` replies, consumed in order (the last one repeats).
    responses_script: list[Reply] = field(default_factory=list)
    #: The same for the codex route (``POST /backend-api/codex/responses``).
    codex_responses_script: list[Reply] = field(default_factory=list)
    #: ``GET /backend-api/codex/models`` answer; the default is the same shape as ``/v1/models``.
    codex_models_body: dict[str, object] | None = None
    #: Answer the codex model list with this ``(status, body)`` instead.
    codex_models_failure: tuple[int, dict[str, object]] | None = None
    #: The account id the codex route accepts in ``chatgpt-account-id``.
    codex_account_id: str = CODEX_ACCOUNT_ID
    #: Device-code knobs. ``device_enabled`` false answers the user-code request with 404.
    device_enabled: bool = True
    #: Polls answered 403/404 (alternating) before the approval is granted.
    device_pending_polls: int = 0
    #: Never approve: every poll stays pending.
    device_never_approved: bool = False
    #: The ``interval`` field, a string as in Codex's parser.
    device_interval: str = "1"
    #: Put ``expires_in`` in Codex-client token responses (Codex's carry none).
    codex_expires_in: int | None = None
    #: Seconds of life of a Codex-client access token (its JWT ``exp``).
    codex_access_token_lifetime_s: int = 3600
    #: Make the Codex-client access token opaque (no ``exp`` to read).
    codex_opaque_access_token: bool = False
    #: Drop the ID token from Codex-client responses.
    codex_omit_id_token: bool = False
    #: Scripted answers to the next Codex-client token requests, consumed in order.
    codex_token_failures: list[tuple[int, dict[str, object]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.authorize_requests: list[dict[str, str]] = []
        self.token_requests: list[dict[str, str]] = []
        self.revoke_requests: list[dict[str, str]] = []
        self.jwks_fetches = 0
        self.response_requests: list[dict[str, object]] = []
        self.response_bearers: list[str] = []
        self.response_headers: list[dict[str, str]] = []
        self.models_bearers: list[str] = []
        #: Codex route: request bodies, headers (lower-cased names) and the models queries.
        self.codex_response_requests: list[dict[str, object]] = []
        self.codex_response_headers: list[dict[str, str]] = []
        self.codex_models_headers: list[dict[str, str]] = []
        self.codex_models_queries: list[dict[str, str]] = []
        self._codex_access_tokens: set[str] = set()
        self.refresh_grants = 0
        self.device_usercode_requests: list[dict[str, object]] = []
        self.device_poll_requests: list[dict[str, object]] = []
        self.codex_token_requests: list[dict[str, str]] = []
        #: ``content-type`` of each Codex-client refresh request (Codex sends JSON).
        self.codex_refresh_content_types: list[str] = []
        self.codex_refresh_grants = 0
        self._devices: dict[str, tuple[str, str]] = {}  # device id -> (user code, verifier)
        self._device_grants: dict[str, tuple[str, str]] = {}  # code -> (device id, challenge)
        self._device_polls = 0
        self._grants: dict[str, _Grant] = {}
        self._clients: set[str] = set()
        self._refresh_tokens: dict[str, str] = {}  # live refresh token -> client id
        self._dead_refresh_tokens: set[str] = set()
        self._counter = 0
        self._server: TestServer | None = None
        self.issuer = ""

    # -- lifecycle -------------------------------------------------------------

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/api/accounts/authorize", self._authorize)
        app.router.add_post("/api/accounts/oauth/token", self._token)
        app.router.add_post("/api/accounts/oauth/revoke", self._revoke)
        app.router.add_post("/api/accounts/deviceauth/usercode", self._device_usercode)
        app.router.add_post("/api/accounts/deviceauth/token", self._device_poll)
        app.router.add_post("/oauth/token", self._codex_token)
        app.router.add_get("/.well-known/jwks.json", self._jwks)
        app.router.add_get("/.well-known/openid-configuration", self._discovery)
        app.router.add_get("/v1/models", self._models)
        app.router.add_post("/v1/responses", self._responses)
        app.router.add_get("/backend-api/codex/models", self._codex_models)
        app.router.add_post("/backend-api/codex/responses", self._codex_responses)
        self._server = TestServer(app, host="127.0.0.1")
        await self._server.start_server()
        self.issuer = str(self._server.make_url("")).rstrip("/")

    async def close(self) -> None:
        if self._server is not None:
            await self._server.close()

    # -- helpers ---------------------------------------------------------------

    def _next(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def id_token(self, *, client_id: str, nonce: str | None) -> str:
        """A signed ID token; ``nonce`` ``None`` omits the claim (the device flow sends none)."""
        now = time.time()
        claims: dict[str, object] = {
            "iss": self.id_token_issuer or self.issuer,
            "aud": self.id_token_audience or client_id,
            "sub": self.subject,
            "email": self.email,
            "iat": int(now),
            "exp": int(now + self.id_token_expiry_offset_s),
        }
        if nonce is not None:
            claims["nonce"] = self.id_token_nonce if self.id_token_nonce is not None else nonce
        if client_id == CODEX_CLIENT_ID:
            claims["https://api.openai.com/auth"] = {"chatgpt_account_id": self.codex_account_id}
        signer = self.other_key if self.sign_with_other_key else self.key
        return jwt.encode(claims, signer, algorithm="RS256", headers={"kid": KEY_ID})

    def _tokens(self, client_id: str, nonce: str) -> dict[str, object]:
        refresh = self._next("rt")
        self._refresh_tokens[refresh] = client_id
        body: dict[str, object] = {
            "access_token": self._next("at"),
            "refresh_token": refresh,
            "id_token": self.id_token(client_id=client_id, nonce=nonce),
            "token_type": "Bearer",
            "expires_in": self.expires_in,
            "scope": " ".join(self.granted_scopes),
        }
        if self.earliest_refresh_at is not None:
            body["earliest_refresh_at"] = self.earliest_refresh_at
        return body

    # -- endpoints -------------------------------------------------------------

    async def _authorize(self, request: web.Request) -> web.Response:
        query = dict(request.query)
        self.authorize_requests.append(query)
        redirect = query.get("redirect_uri", "")
        problems: list[str] = []
        client_id = query.get("client_id", "")
        if client_id == "dynamic_agent_client":
            if query.get("agent_name_hint") != "agenthicc" or not query.get("ext_agent_host_id"):
                problems.append("first sign-in needs agent_name_hint and ext_agent_host_id")
            issued = self.callback_client_id or f"{self.client_id_prefix}{len(self._clients) + 1}"
            self._clients.add(issued)
        elif client_id in self._clients:
            issued = self.callback_client_id or client_id
        else:
            problems.append("unknown client")
            issued = client_id
        if query.get("code_challenge_method") != "S256" or not query.get("code_challenge"):
            problems.append("PKCE S256 required")
        if query.get("resource") != "https://api.openai.com/v1":
            problems.append("resource required")
        if not redirect.startswith("http://127.0.0.1:") or not redirect.endswith("/auth/callback"):
            problems.append("redirect must be loopback")
        if problems:
            return web.json_response({"error": "invalid_request", "detail": problems}, status=400)
        code = self._next("code")
        self._grants[code] = _Grant(
            client_id=issued if issued in self._clients else client_id,
            challenge=query["code_challenge"],
            redirect_uri=redirect,
            nonce=query.get("nonce", ""),
        )
        if self.callback_error is not None:
            params = {"error": self.callback_error, "state": query.get("state", "")}
        else:
            params = {
                "code": code,
                "state": self.callback_state_override or query.get("state", ""),
                "client_id": issued,
            }
        raise web.HTTPFound(f"{redirect}?{urlencode(params)}")

    async def _token(self, request: web.Request) -> web.Response:
        form = {key: str(value) for key, value in (await request.post()).items()}
        self.token_requests.append(form)
        if self.token_failures:
            status, body = self.token_failures.pop(0)
            return web.json_response(body, status=status)
        if form.get("resource") != "https://api.openai.com/v1":
            return web.json_response({"error": "invalid_target"}, status=400)
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            grant = self._grants.get(form.get("code", ""))
            if grant is None or grant.used:
                return web.json_response({"error": "invalid_grant"}, status=400)
            grant.used = True
            digest = hashlib.sha256(form.get("code_verifier", "").encode("ascii")).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if (
                challenge != grant.challenge
                or form.get("redirect_uri") != grant.redirect_uri
                or form.get("client_id") != grant.client_id
            ):
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response(self._tokens(grant.client_id, grant.nonce))
        if grant_type == "refresh_token":
            self.refresh_grants += 1
            if self.refresh_delay_s:
                await asyncio.sleep(self.refresh_delay_s)
            if "scope" in form:
                return web.json_response({"error": "invalid_request"}, status=400)
            token = form.get("refresh_token", "")
            if token in self._dead_refresh_tokens:
                return web.json_response({"error": "refresh_token_reused"}, status=400)
            owner = self._refresh_tokens.pop(token, None)
            if owner is None or owner != form.get("client_id"):
                return web.json_response({"error": "invalid_refresh_token"}, status=400)
            self._dead_refresh_tokens.add(token)
            return web.json_response(self._tokens(owner, ""))
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    # -- Codex's device-code protocol ------------------------------------------

    async def _device_usercode(self, request: web.Request) -> web.Response:
        body: dict[str, object] = await request.json()
        self.device_usercode_requests.append(body)
        if not self.device_enabled:
            return web.Response(status=404)
        if body.get("client_id") != CODEX_CLIENT_ID:
            return web.json_response({"error": "invalid_client"}, status=400)
        device_id = self._next("device")
        user_code = "ABCD-1234"
        self._devices[device_id] = (user_code, secrets.token_urlsafe(48))
        return web.json_response(
            {"device_auth_id": device_id, "user_code": user_code, "interval": self.device_interval}
        )

    async def _device_poll(self, request: web.Request) -> web.Response:
        body: dict[str, object] = await request.json()
        self.device_poll_requests.append(body)
        device_id = str(body.get("device_auth_id", ""))
        known = self._devices.get(device_id)
        if known is None or known[0] != body.get("user_code"):
            return web.json_response({"error": "invalid_request"}, status=400)
        self._device_polls += 1
        if self.device_never_approved or self._device_polls <= self.device_pending_polls:
            return web.Response(status=403 if self._device_polls % 2 else 404)
        verifier = known[1]
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        code = self._next("devcode")
        self._device_grants[code] = (device_id, challenge)
        return web.json_response(
            {"authorization_code": code, "code_challenge": challenge, "code_verifier": verifier}
        )

    def _codex_access_token(self) -> str:
        if self.codex_opaque_access_token:
            token = self._next("opaque-at")
            self._codex_access_tokens.add(token)
            return token
        claims = {
            "iss": self.issuer,
            "jti": self._next("at"),
            "exp": int(time.time()) + self.codex_access_token_lifetime_s,
        }
        token = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": KEY_ID})
        self._codex_access_tokens.add(token)
        return token

    def _codex_tokens(self) -> dict[str, object]:
        refresh = self._next("rt")
        self._refresh_tokens[refresh] = CODEX_CLIENT_ID
        body: dict[str, object] = {
            "access_token": self._codex_access_token(),
            "refresh_token": refresh,
        }
        if not self.codex_omit_id_token:
            body["id_token"] = self.id_token(client_id=CODEX_CLIENT_ID, nonce=None)
        if self.codex_expires_in is not None:
            body["expires_in"] = self.codex_expires_in
        return body

    async def _codex_token(self, request: web.Request) -> web.Response:
        """Codex's token endpoint: a form code exchange or a JSON refresh."""
        content_type = request.headers.get("Content-Type", "")
        if content_type.startswith("application/json"):
            fields: dict[str, str] = {
                key: str(value) for key, value in (await request.json()).items()
            }
        else:
            fields = {key: str(value) for key, value in (await request.post()).items()}
        self.codex_token_requests.append(fields)
        if self.codex_token_failures:
            status, failure = self.codex_token_failures.pop(0)
            return web.json_response(failure, status=status)
        if "resource" in fields:
            return web.json_response({"error": {"code": "invalid_target"}}, status=400)
        if fields.get("client_id") != CODEX_CLIENT_ID:
            return web.json_response({"error": {"code": "invalid_client"}}, status=401)
        grant_type = fields.get("grant_type")
        if grant_type == "authorization_code":
            if content_type.startswith("application/json"):
                return web.json_response({"error": {"code": "invalid_request"}}, status=400)
            grant = self._device_grants.pop(fields.get("code", ""), None)
            digest = hashlib.sha256(fields.get("code_verifier", "").encode("ascii")).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if (
                grant is None
                or grant[1] != challenge
                or fields.get("redirect_uri") != f"{self.issuer}/deviceauth/callback"
            ):
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response(self._codex_tokens())
        if grant_type == "refresh_token":
            self.codex_refresh_grants += 1
            self.codex_refresh_content_types.append(content_type)
            if not content_type.startswith("application/json"):
                return web.json_response({"error": {"code": "invalid_request"}}, status=400)
            token = fields.get("refresh_token", "")
            if token in self._dead_refresh_tokens:
                return web.json_response({"error": {"code": "refresh_token_reused"}}, status=401)
            if self._refresh_tokens.pop(token, None) != CODEX_CLIENT_ID:
                return web.json_response(
                    {"error": {"code": "refresh_token_invalidated"}}, status=401
                )
            self._dead_refresh_tokens.add(token)
            return web.json_response(self._codex_tokens())
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    async def _revoke(self, request: web.Request) -> web.Response:
        form = {key: str(value) for key, value in (await request.post()).items()}
        self.revoke_requests.append(form)
        if self.revoke_failures:
            return web.Response(status=self.revoke_failures.pop(0))
        token = form.get("token", "")
        self._refresh_tokens.pop(token, None)
        self._dead_refresh_tokens.add(token)
        return web.Response(status=200)

    async def _jwks(self, request: web.Request) -> web.Response:
        self.jwks_fetches += 1
        numbers = self.key.public_key().public_numbers()
        jwk = {
            "kty": "RSA",
            "kid": KEY_ID,
            "use": "sig",
            "alg": "RS256",
            "n": _b64(numbers.n),
            "e": _b64(numbers.e),
        }
        return web.json_response({"keys": [jwk]})

    async def _discovery(self, request: web.Request) -> web.Response:
        document = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/api/accounts/authorize",
            "token_endpoint": f"{self.issuer}/api/accounts/oauth/token",
            "revocation_endpoint": f"{self.issuer}/api/accounts/oauth/revoke",
            "jwks_uri": f"{self.issuer}/.well-known/jwks.json",
        }
        return web.Response(text=json.dumps(document), content_type="application/json")

    @property
    def api_base(self) -> str:
        """The base URL standing in for ``https://api.openai.com/v1``."""
        return f"{self.issuer}/v1"

    @property
    def codex_base(self) -> str:
        """The base URL standing in for ``https://chatgpt.com/backend-api/codex``."""
        return f"{self.issuer}/backend-api/codex"

    def _bearer_is_device_token(self, request: web.Request) -> bool:
        return request.headers.get("Authorization", "").removeprefix("Bearer ") in (
            self._codex_access_tokens
        )

    def _refuse_device_token(self, request: web.Request, status: int) -> web.Response | None:
        """The public API refuses a device-code token (the live probe: 403 models, 401 responses)."""
        if self._bearer_is_device_token(request):
            return web.json_response(
                {"error": {"code": "missing_scope", "message": "missing scope"}}, status=status
            )
        return None

    async def _models(self, request: web.Request) -> web.Response:
        refused = self._refuse_device_token(request, 403)
        if refused is not None:
            return refused
        self.models_bearers.append(request.headers.get("Authorization", ""))
        body = self.models_body if self.models_body is not None else default_models_body()
        return web.json_response(body)

    async def _responses(self, request: web.Request) -> web.StreamResponse:
        refused = self._refuse_device_token(request, 401)
        if refused is not None:
            return refused
        self.response_bearers.append(request.headers.get("Authorization", ""))
        self.response_headers.append({k.lower(): v for k, v in request.headers.items()})
        body: dict[str, object] = await request.json()
        self.response_requests.append(body)
        return await self._scripted(
            request, self.responses_script, len(self.response_requests), "ok"
        )

    def _codex_refusal(self, request: web.Request) -> web.Response | None:
        """A refusal of the codex route's headers, or ``None`` when the request is acceptable."""
        if not self._bearer_is_device_token(request):
            return web.json_response({"detail": "Unauthorized"}, status=401)
        if request.headers.get("chatgpt-account-id") != self.codex_account_id:
            return web.json_response(
                {"detail": "Forbidden: unknown chatgpt-account-id"}, status=403
            )
        return None

    async def _codex_models(self, request: web.Request) -> web.Response:
        self.codex_models_headers.append({k.lower(): v for k, v in request.headers.items()})
        self.codex_models_queries.append(dict(request.query))
        refused = self._codex_refusal(request)
        if refused is not None:
            return refused
        if "client_version" not in request.query:  # observed live (2026-12-01)
            return web.json_response(
                {
                    "error": {
                        "type": "invalid_request_error",
                        "message": "client_version query parameter is required",
                    }
                },
                status=400,
            )
        if self.codex_models_failure is not None:
            status, failure = self.codex_models_failure
            return web.json_response(failure, status=status)
        body = (
            self.codex_models_body if self.codex_models_body is not None else default_models_body()
        )
        return web.json_response(body)

    async def _codex_responses(self, request: web.Request) -> web.StreamResponse:
        self.codex_response_headers.append({k.lower(): v for k, v in request.headers.items()})
        refused = self._codex_refusal(request)
        if refused is not None:
            return refused
        body: dict[str, object] = await request.json()
        self.codex_response_requests.append(body)
        for name in ("max_output_tokens", "temperature"):
            if name in body:  # the fake's rule; Codex's source and the community, not a probe
                return web.json_response({"detail": f"Unsupported parameter: {name}"}, status=400)
        return await self._scripted(
            request, self.codex_responses_script, len(self.codex_response_requests), "ok"
        )

    async def _scripted(
        self, request: web.Request, script: list[Reply], count: int, default_text: str
    ) -> web.StreamResponse:
        """Answer with the *count*-th scripted reply (the last one repeats)."""
        reply = script[min(count, len(script)) - 1] if script else text_reply(default_text)
        if reply.status != 200:
            return web.Response(
                status=reply.status,
                text=json.dumps(reply.body),
                content_type="application/json",
            )
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        for event in reply.events:
            name = str(event.get("type", ""))
            await stream.write(f"event: {name}\ndata: {json.dumps(event)}\n\n".encode())
        await stream.write_eof()
        return stream

    # -- test conveniences -----------------------------------------------------

    def expire_refresh_token(self, token: str) -> None:
        """Make *token* unusable as if its 30 days had passed."""
        self._refresh_tokens.pop(token, None)


@dataclass(frozen=True)
class Reply:
    """One scripted ``/v1/responses`` answer: SSE ``events`` (status 200) or an error ``body``."""

    status: int = 200
    events: tuple[dict[str, object], ...] = ()
    body: dict[str, object] = field(default_factory=dict)


def default_models_body() -> dict[str, object]:
    """Three models in the probe's shape: two listed, one hidden, server order kept."""
    levels = [{"effort": level} for level in ("low", "medium", "high", "xhigh", "max")]
    return {
        "models": [
            {
                "slug": "gpt-6.1-sol",
                "display_name": "GPT-6.1 Sol",
                "visibility": "list",
                "supported_reasoning_levels": levels,
                "context_window": 272000,
                "supports_parallel_tool_calls": True,
            },
            {
                "slug": "gpt-6.1-hidden",
                "display_name": "Hidden",
                "visibility": "hide",
                "supported_reasoning_levels": levels,
                "context_window": 100000,
            },
            {
                "slug": "gpt-6.1-luna",
                "display_name": "GPT-6.1 Luna",
                "visibility": "list",
                "supported_reasoning_levels": levels[:3],
                "context_window": 128000,
                "supports_parallel_tool_calls": False,
            },
        ]
    }


def _completed(output: list[dict[str, object]]) -> dict[str, object]:
    return {
        "type": "response.completed",
        "response": {
            "id": "resp_1",
            "model": "gpt-6.1-sol",
            "status": "completed",
            "output": output,
            "usage": {
                "input_tokens": 11,
                "output_tokens": 7,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        },
    }


def text_reply(text: str) -> Reply:
    """A streamed assistant message, with the event names the probe saw."""
    message: dict[str, object] = {
        "type": "message",
        "id": "msg_1",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }
    return Reply(
        events=(
            {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-6.1-sol"}},
            {"type": "response.in_progress", "response": {"id": "resp_1"}},
            {"type": "response.output_item.added", "output_index": 0, "item": message},
            {"type": "response.output_text.delta", "item_id": "msg_1", "delta": text},
            {"type": "response.output_text.done", "item_id": "msg_1", "text": text},
            {"type": "response.output_item.done", "output_index": 0, "item": message},
            _completed([message]),
        )
    )


def tool_calls_reply(*calls: tuple[str, str, str]) -> Reply:
    """Streamed ``function_call`` items, one per ``(call_id, name, json arguments)``."""
    events: list[dict[str, object]] = [
        {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-6.1-sol"}}
    ]
    items: list[dict[str, object]] = []
    for index, (call_id, name, arguments) in enumerate(calls):
        item: dict[str, object] = {
            "type": "function_call",
            "id": f"fc_{index}",
            "call_id": call_id,
            "name": name,
            "arguments": arguments,
        }
        items.append(item)
        events += [
            {
                "type": "response.output_item.added",
                "output_index": index,
                "item": {**item, "arguments": ""},
            },
            {
                "type": "response.function_call_arguments.delta",
                "item_id": f"fc_{index}",
                "output_index": index,
                "delta": arguments,
            },
            {
                "type": "response.function_call_arguments.done",
                "item_id": f"fc_{index}",
                "output_index": index,
                "arguments": arguments,
            },
            {"type": "response.output_item.done", "output_index": index, "item": item},
        ]
    events.append(_completed(items))
    return Reply(events=tuple(events))


def error_reply(status: int, body: dict[str, object]) -> Reply:
    """An HTTP error before any stream, with OpenAI's body shape (or a ``detail`` one)."""
    return Reply(status=status, body=body)


def stream_error_reply(code: str, message: str = "failed") -> Reply:
    """A stream that reports ``code`` in a ``response.failed`` event."""
    return Reply(
        events=(
            {"type": "response.created", "response": {"id": "resp_1", "model": "gpt-6.1-sol"}},
            {
                "type": "response.failed",
                "response": {"id": "resp_1", "error": {"code": code, "message": message}},
            },
        )
    )


@pytest_asyncio.fixture
async def fake_siwc() -> AsyncIterator[FakeSIWC]:
    """A started :class:`FakeSIWC`, closed after the test."""
    server = FakeSIWC()
    await server.start()
    try:
        yield server
    finally:
        await server.close()
