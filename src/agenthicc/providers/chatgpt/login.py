"""The Sign in with ChatGPT loopback login (PRD-268 section 6.2, FR-3).

The flow, in order:

1. Load or create the installation's host id.
2. Bind the callback listener on ``127.0.0.1`` (an OS-chosen port) **before** the
   browser is opened. The redirect is ``http://127.0.0.1:<port>/auth/callback``.
3. Authorize with fresh ``state``, ``nonce`` and a PKCE ``S256`` challenge. A first
   sign-in uses ``client_id=dynamic_agent_client``; a later one reuses the saved issued
   client id and sends the retained ID token as ``id_token_hint``.
4. On the callback: reject a mismatched ``state``; stop on ``access_denied``; save the
   returned ``client_id`` **before** the exchange; reject a reauthorization that
   returns a different ``client_id``.
5. Exchange the code with the same ``redirect_uri`` and ``resource``. On
   ``invalid_grant`` the sign-in restarts once with the issued client id.
6. Verify the ID token (signature via JWKS, issuer, audience, expiry, nonce) through
   the optional ``chatgpt`` extra, and check the granted scopes. Without
   ``chatgpt.tokens.use.direct`` the identity is kept, plan usage is marked disabled
   and the caller says so.
7. Write the record atomically, make the account active, and return a summary that
   contains no token.

``--no-browser`` prints the authorization URL and also accepts the callback URL
pasted back. That is an agenthicc addition, not described in OpenAI's pages (PRD-268
section 15, Q9).

This module never decides whether a sign-in may start against OpenAI; that gate is
in the command (``cli/commands/provider.py``).
"""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from agenthicc.providers.chatgpt import oauth
from agenthicc.providers.chatgpt.credentials import exclusive_account
from agenthicc.providers.chatgpt.errors import ChatGPTLoginError
from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore, valid_client_id

if TYPE_CHECKING:
    from aiohttp import web

__all__ = ["ChatGPTLogin", "LoginResult"]

#: How long the listener waits for the browser (the whole sign-in is user-paced).
DEFAULT_CALLBACK_TIMEOUT_S = 300.0

_SUCCESS_PAGE = (
    "<!doctype html><title>agenthicc</title>"
    "<p>Signed in. You can close this tab and return to agenthicc.</p>"
)
_ONE_SHOT_PAGE = "<!doctype html><title>agenthicc</title><p>This sign-in link was already used.</p>"


@dataclass(frozen=True, slots=True)
class LoginResult:
    """What a completed sign-in produced. Carries no token."""

    client_id: str
    email: str
    subject: str
    #: False when the grant lacked ``chatgpt.tokens.use.direct``: identity only.
    plan_usage_enabled: bool
    background_consent: bool


class _CallbackListener:
    """A one-shot HTTP listener bound to ``127.0.0.1`` for ``/auth/callback``."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._result: asyncio.Future[dict[str, str]] = self._loop.create_future()
        self._runner: web.AppRunner | None = None
        self.port = 0

    async def start(self) -> None:
        from aiohttp import web

        async def callback(request: web.Request) -> web.Response:
            if self._result.done():
                return web.Response(text=_ONE_SHOT_PAGE, content_type="text/html", status=410)
            self._result.set_result({key: value for key, value in request.query.items()})
            return web.Response(text=_SUCCESS_PAGE, content_type="text/html")

        app = web.Application()
        app.router.add_get(oauth.REDIRECT_PATH, callback)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((oauth.REDIRECT_HOST, 0))
            self.port = int(sock.getsockname()[1])
            await web.SockSite(runner, sock).start()
        except OSError as exc:
            sock.close()
            await runner.cleanup()
            raise ChatGPTLoginError(
                "Cannot open a loopback port for the ChatGPT sign-in.", code="listener"
            ) from exc
        self._runner = runner

    def deliver(self, query: Mapping[str, str]) -> None:
        """Hand over a callback that arrived another way (a pasted URL)."""
        if not self._result.done():
            self._result.set_result(dict(query))

    async def wait(self, timeout_s: float) -> dict[str, str]:
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), timeout=timeout_s)
        except TimeoutError as exc:
            raise ChatGPTLoginError(
                "The ChatGPT sign-in timed out. Run the command again.", code="timeout"
            ) from exc

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None


def callback_query_from_url(url: str) -> dict[str, str]:
    """The query of a pasted callback URL, which must be the loopback redirect."""
    parts = urlsplit(url.strip())
    if parts.hostname != oauth.REDIRECT_HOST or parts.path != oauth.REDIRECT_PATH:
        raise ChatGPTLoginError(
            f"Paste the full http://{oauth.REDIRECT_HOST}:<port>{oauth.REDIRECT_PATH}?... address.",
            code="invalid_redirect",
        )
    return dict(parse_qsl(parts.query, keep_blank_values=True))


class ChatGPTLogin:
    """One interactive sign-in against *endpoints*, writing into *store*."""

    def __init__(
        self,
        store: ChatGPTStore,
        *,
        endpoints: oauth.ChatGPTEndpoints | None = None,
        open_browser: Callable[[str], object] | None = None,
        announce: Callable[[str], None] = print,
        read_pasted_url: Callable[[], Awaitable[str]] | None = None,
        callback_timeout_s: float = DEFAULT_CALLBACK_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._endpoints = endpoints if endpoints is not None else oauth.default_endpoints()
        self._open_browser = open_browser
        self._announce = announce
        self._read_pasted_url = read_pasted_url
        self._callback_timeout_s = callback_timeout_s
        self._clock = clock

    async def run(self, *, new_account: bool, background_consent: bool) -> LoginResult:
        """Sign in; *new_account* registers a new client instead of reauthorizing."""
        host_id = self._store.host_id()
        saved = None if new_account else self._saved_account()
        client_id = saved.client_id if saved is not None else oauth.DYNAMIC_CLIENT_ID
        hint = saved.id_token if saved is not None else ""
        try:
            return await self._attempt(
                client_id=client_id,
                id_token_hint=hint,
                host_id=host_id,
                background_consent=background_consent,
                may_restart=client_id == oauth.DYNAMIC_CLIENT_ID,
            )
        except _RestartWithIssuedClient as restart:
            return await self._attempt(
                client_id=restart.client_id,
                id_token_hint="",
                host_id=host_id,
                background_consent=background_consent,
                may_restart=False,
            )

    def _saved_account(self) -> ChatGPTRecord | None:
        """The SIWC account to reauthorize: the active one, else any other on this machine.

        A device-code account (Codex's client) is never reauthorized here: its client id
        belongs to the other flow and has no loopback redirect. When it is the active
        account, the machine's SIWC registration (if any) is used instead and this sign-in
        makes it the active one again.
        """
        active = self._store.load_active()
        if active is not None and not active.is_device_code:
            return active
        for client_id in self._store.client_ids():
            if oauth.is_device_client(client_id):
                continue
            other = self._store.load(client_id)
            if other is not None:
                return other
        return None

    async def _attempt(
        self,
        *,
        client_id: str,
        id_token_hint: str,
        host_id: str,
        background_consent: bool,
        may_restart: bool,
    ) -> LoginResult:
        first_sign_in = client_id == oauth.DYNAMIC_CLIENT_ID
        pkce = oauth.new_pkce()
        state = oauth.new_state()
        nonce = oauth.new_nonce()
        listener = _CallbackListener()
        await listener.start()  # bound before the browser is opened
        pasted: asyncio.Task[None] | None = None
        try:
            redirect_uri = oauth.build_redirect_uri(listener.port)
            url = oauth.build_authorize_url(
                self._endpoints,
                client_id=client_id,
                redirect_uri=redirect_uri,
                state=state,
                nonce=nonce,
                pkce=pkce,
                host_id=host_id,
                first_sign_in=first_sign_in,
                id_token_hint=id_token_hint,
            )
            self._announce(
                f"Sign in to ChatGPT in your browser. If it does not open, visit:\n  {url}"
            )
            if self._open_browser is not None:
                self._open_browser(url)
            if self._read_pasted_url is not None:
                pasted = asyncio.create_task(self._listen_for_paste(listener))
            query = await listener.wait(self._callback_timeout_s)
        finally:
            if pasted is not None:
                pasted.cancel()
            await listener.close()

        callback = oauth.parse_callback(query, expected_state=state)
        issued = self._issued_client_id(callback, requested=client_id, first_sign_in=first_sign_in)
        self._remember_registration(issued, host_id)
        tokens = await self._exchange(
            issued, callback.code, pkce.verifier, redirect_uri, may_restart=may_restart
        )
        if not tokens.id_token:
            raise ChatGPTLoginError("The token response carried no ID token.", code="id_token")
        claims = await oauth.verify_id_token(
            tokens.id_token,
            endpoints=self._endpoints,
            client_id=issued,
            nonce=nonce,
            jwks=oauth.JwksCache(self._endpoints.jwks),
            clock=self._clock,
        )
        plan_enabled = oauth.PLAN_SCOPE in tokens.scopes
        record = ChatGPTRecord(
            email=claims.email,
            issuer=self._endpoints.issuer,
            subject=claims.subject,
            client_id=issued,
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
            plan_usage_enabled=plan_enabled,
        )
        if not record.has_tokens:
            raise ChatGPTLoginError(
                "ChatGPT issued no refresh token (offline_access was not granted).",
                code="no_refresh_token",
            )
        async with exclusive_account(self._store, issued):
            self._store.save(record)
            self._store.set_active(issued)
        return LoginResult(
            client_id=issued,
            email=claims.email,
            subject=claims.subject,
            plan_usage_enabled=plan_enabled,
            background_consent=background_consent,
        )

    async def _listen_for_paste(self, listener: _CallbackListener) -> None:
        if self._read_pasted_url is None:  # pragma: no cover - guarded by the caller
            return
        while True:
            try:
                listener.deliver(callback_query_from_url(await self._read_pasted_url()))
                return
            except ChatGPTLoginError as exc:
                self._announce(str(exc))

    @staticmethod
    def _issued_client_id(
        callback: oauth.CallbackResult, *, requested: str, first_sign_in: bool
    ) -> str:
        returned = callback.client_id
        if first_sign_in:
            if not returned or returned == oauth.DYNAMIC_CLIENT_ID or not valid_client_id(returned):
                raise ChatGPTLoginError(
                    "The sign-in response carried no valid client id.", code="client_id"
                )
            return returned
        if returned and returned != requested:
            raise ChatGPTLoginError(
                "ChatGPT returned a different client id for this sign-in; nothing was saved.",
                code="client_id",
            )
        return requested

    def _remember_registration(self, client_id: str, host_id: str) -> None:
        """Save the issued client id before the exchange, without tokens.

        An existing record (a reauthorization) is left untouched.
        """
        if self._store.load(client_id) is not None:
            return
        self._store.save(
            ChatGPTRecord(
                email="",
                issuer=self._endpoints.issuer,
                subject="",
                client_id=client_id,
                ext_agent_host_id=host_id,
                id_token="",
                access_token="",
                refresh_token="",
                token_type="Bearer",
                expires_in=0,
                scopes=(),
                saved_at=self._clock(),
                plan_usage_enabled=False,
            )
        )

    async def _exchange(
        self,
        client_id: str,
        code: str,
        verifier: str,
        redirect_uri: str,
        *,
        may_restart: bool,
    ) -> oauth.TokenResponse:
        import httpx

        try:
            response = await oauth.exchange_code(
                self._endpoints,
                client_id=client_id,
                code=code,
                code_verifier=verifier,
                redirect_uri=redirect_uri,
            )
        except httpx.HTTPError as exc:
            raise ChatGPTLoginError(
                "Could not reach ChatGPT to finish the sign-in. Run the command again.",
                code="network",
            ) from exc
        if response.ok:
            return oauth.parse_token_response(response.body)
        code_name = oauth.error_code(response.body)
        if code_name == "invalid_grant" and may_restart:
            raise _RestartWithIssuedClient(client_id)
        raise ChatGPTLoginError(
            f"ChatGPT refused the sign-in ({oauth.describe_failure(response.status, response.body)}).",
            code=code_name or f"http_{response.status}",
        )


class _RestartWithIssuedClient(Exception):
    """The code exchange said ``invalid_grant`` on a first sign-in: restart once."""

    def __init__(self, client_id: str) -> None:
        super().__init__("restart with the issued client id")
        self.client_id = client_id
