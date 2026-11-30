"""The one way a request gets a ChatGPT plan token (PRD-268 section 6.4, FR-4, FR-5).

:meth:`ChatGPTCredentials.access_token` returns the access token, refreshing it
first when it is within five minutes of expiry. Refresh tokens rotate on every
refresh, and agenthicc runs many processes (the TUI, detached workers, schedules,
subagent pools) against one account, so a refresh is serialized by
``InterProcessLock`` on the account's lock file: the process that gets the lock
re-reads the record, and if another process already refreshed it uses that result
instead of spending the refresh token a second time.

Failure handling follows the PRD exactly:

* a terminal OpenAI refresh code clears the access and refresh tokens and requires a
  new sign-in with the saved client id (Codex's client, the device-code sign-in, also treats
  an HTTP 401 as terminal; :func:`oauth.is_terminal_refresh_failure`);
* a ``5xx`` or ``429`` answer, or a failure to connect, keeps the credentials and
  retries with bounded backoff; any other network failure keeps the credentials and
  is reported without a retry, because the request may already have rotated the token;
* ``invalid_client`` is a generic developer error;
* a failed write after a successful rotation is reported, never swallowed (the old
  refresh token may already be dead), and this object refuses to use it again.

A device-code account (Codex's client) refreshes through the same code with Codex's request
shape (:func:`oauth.refresh_tokens`), and :meth:`ChatGPTCredentials.access_token` refuses to
hand its token out while the route gate is closed
(:data:`agenthicc.providers.chatgpt.gate.DEVICE_CODE_INFERENCE_WIRED`).

Nothing here logs a token.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from agenthicc.providers.chatgpt import gate, oauth
from agenthicc.providers.chatgpt.errors import (
    ChatGPTAuthError,
    ChatGPTInferenceNotWiredError,
    ChatGPTPersistError,
    ChatGPTReauthenticationRequired,
    ChatGPTRefreshError,
)

from agenthicc.providers.chatgpt.state import login_command

if TYPE_CHECKING:
    from agenthicc.providers.chatgpt.store import ChatGPTRecord, ChatGPTStore

__all__ = [
    "ChatGPTCredentials",
    "LogoutResult",
    "exclusive_account",
    "logout",
]

#: A token this close to expiry is refreshed first.
REFRESH_WINDOW_S: Final = 300.0
#: Refresh attempts per call (the first plus bounded retries).
MAX_ATTEMPTS: Final = 3
_BACKOFF_S: Final = (0.5, 1.0)
LOCK_TIMEOUT_S: Final = 60.0
_LOCK_POLL_S: Final = 0.05
#: The reason recorded when a rotated token could not be saved.
PERSIST_FAILED_REASON: Final = "refresh_persist_failed"

Sleep = Callable[[float], Awaitable[None]]


@contextlib.asynccontextmanager
async def exclusive_account(
    store: ChatGPTStore,
    client_id: str,
    *,
    timeout_s: float = LOCK_TIMEOUT_S,
    sleep: Sleep = asyncio.sleep,
) -> AsyncIterator[None]:
    """Hold the account's cross-process lock for the body, waiting at most *timeout_s*.

    The lock is polled without blocking, so a stuck holder cannot freeze the event
    loop or a worker thread past the timeout (NFR-3).
    """
    from agenthicc.runners.process_lease import InterProcessLockBusy, InterProcessLockError

    deadline = time.monotonic() + timeout_s
    while True:
        lock = store.lock(client_id, blocking=False)
        try:
            lock.__enter__()
            break
        except InterProcessLockBusy:
            if time.monotonic() >= deadline:
                raise ChatGPTRefreshError(
                    "Another agenthicc process is refreshing the ChatGPT sign-in. Try again.",
                    code="lock_timeout",
                ) from None
            await sleep(_LOCK_POLL_S)
        except InterProcessLockError as exc:
            raise ChatGPTRefreshError(
                "Cannot lock the ChatGPT credential record for a refresh.", code="lock"
            ) from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


class ChatGPTCredentials:
    """Token access for one account (``client_id``) of a :class:`ChatGPTStore`.

    ``access_token`` is an async callable with no arguments, which is the shape
    lauren-ai's per-request credential takes (PRD-268 section 6.10).
    """

    def __init__(
        self,
        store: ChatGPTStore,
        client_id: str,
        *,
        endpoints: oauth.ChatGPTEndpoints | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Sleep = asyncio.sleep,
        lock_timeout_s: float = LOCK_TIMEOUT_S,
    ) -> None:
        self._store = store
        self._client_id = client_id
        self._endpoints = endpoints if endpoints is not None else oauth.default_endpoints()
        self._clock = clock
        self._sleep = sleep
        self._lock_timeout_s = lock_timeout_s
        self._in_process = asyncio.Lock()
        self._poisoned = False

    @property
    def client_id(self) -> str:
        return self._client_id

    @property
    def _login_command(self) -> str:
        return login_command(self._client_id)

    async def access_token(self) -> str:
        """A valid access token, refreshed under the account lock when due.

        :raises ChatGPTInferenceNotWiredError: for a device-code account while no inference
            route exists for its token; nothing is read, refreshed or returned then.
        """
        if oauth.is_device_client(self._client_id) and not gate.DEVICE_CODE_INFERENCE_WIRED:
            raise ChatGPTInferenceNotWiredError()
        record = self._usable(self._load())
        if not self._due(record):
            return record.access_token
        async with self._in_process:
            async with exclusive_account(
                self._store, self._client_id, timeout_s=self._lock_timeout_s, sleep=self._sleep
            ):
                record = self._usable(self._load())  # another process may have refreshed
                if not self._due(record):
                    return record.access_token
                if not self._allowed(record):
                    if self._clock() < record.expires_at:
                        return record.access_token  # not yet refreshable, still valid
                    raise ChatGPTRefreshError(
                        "ChatGPT has not yet allowed a refresh. Try again shortly.",
                        code="refresh_not_yet_allowed",
                    )
                return (await self._refresh(record)).access_token

    # -- state ---------------------------------------------------------------

    def _load(self) -> ChatGPTRecord | None:
        return self._store.load(self._client_id)

    def _usable(self, record: ChatGPTRecord | None) -> ChatGPTRecord:
        if self._poisoned:
            raise ChatGPTReauthenticationRequired(
                f"A refreshed ChatGPT token could not be saved. Run: {self._login_command}",
                code=PERSIST_FAILED_REASON,
            )
        if record is None:
            raise ChatGPTReauthenticationRequired(
                f"Not signed in to ChatGPT. Run: {self._login_command}",
                code="signed_out",
            )
        if not record.plan_usage_enabled:
            raise ChatGPTReauthenticationRequired(
                f"ChatGPT plan usage is off for this sign-in. Run: {self._login_command}",
                code="plan_usage_disabled",
            )
        if not record.has_tokens:
            raise ChatGPTReauthenticationRequired(
                f"Your ChatGPT session ended. Run: {self._login_command}",
                code=record.reauthentication_reason or "signed_out",
            )
        return record

    def _due(self, record: ChatGPTRecord) -> bool:
        return self._clock() >= record.expires_at - REFRESH_WINDOW_S

    def _allowed(self, record: ChatGPTRecord) -> bool:
        earliest = record.earliest_refresh_at
        return earliest is None or self._clock() >= earliest

    # -- the refresh ---------------------------------------------------------

    async def _refresh(self, record: ChatGPTRecord) -> ChatGPTRecord:
        import httpx

        response: oauth.FormResponse | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = await oauth.refresh_tokens(
                    self._endpoints,
                    client_id=record.client_id,
                    refresh_token=record.refresh_token,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                response = None
                failure = ChatGPTRefreshError(
                    "Could not reach ChatGPT to refresh the sign-in; the credentials are kept.",
                    code="network",
                )
                failure.__cause__ = exc
            except httpx.HTTPError as exc:
                # The request may have been processed and the token rotated, so it is
                # not repeated; the credentials are kept and the error is reported.
                raise ChatGPTRefreshError(
                    "The ChatGPT token refresh did not finish; the credentials are kept.",
                    code="network",
                ) from exc
            else:
                if response.ok:
                    break
                code = oauth.error_code(response.body)
                if oauth.is_terminal_refresh_failure(record.client_id, response.status, code):
                    reason = code or f"http_{response.status}"
                    self._clear_after_terminal_error(record, reason)
                    raise ChatGPTReauthenticationRequired(
                        "Your ChatGPT session expired or was disconnected. "
                        f"Run: {self._login_command}",
                        code=reason,
                    )
                if code == "invalid_client":
                    raise ChatGPTAuthError(
                        "ChatGPT rejected this client registration (a developer error).",
                        code="invalid_client",
                    )
                if response.status < 500 and response.status != 429:
                    raise ChatGPTRefreshError(
                        "ChatGPT refused the token refresh "
                        f"({oauth.describe_failure(response.status, response.body)}); "
                        "the credentials are kept.",
                        code=code or f"http_{response.status}",
                    )
                failure = ChatGPTRefreshError(
                    "ChatGPT's sign-in service is unavailable; the credentials are kept.",
                    code=code or f"http_{response.status}",
                )
            if attempt + 1 < MAX_ATTEMPTS:
                await self._sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)])
            else:
                raise failure
        if response is None or not response.ok:  # pragma: no cover - the loop raised
            raise ChatGPTRefreshError("The ChatGPT token refresh failed.")
        tokens = oauth.parse_token_response(
            response.body, expiry_from_token=record.is_device_code, now=self._clock
        )
        return self._persist_rotation(record, tokens)

    def _persist_rotation(
        self, record: ChatGPTRecord, tokens: oauth.TokenResponse
    ) -> ChatGPTRecord:
        scopes = tokens.scopes or record.scopes
        updated = replace(
            record,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token or record.refresh_token,
            id_token=tokens.id_token or record.id_token,
            token_type=tokens.token_type,
            expires_in=tokens.expires_in,
            scopes=scopes,
            saved_at=self._clock(),
            earliest_refresh_at=tokens.earliest_refresh_at,
            plan_usage_enabled=oauth.grants_plan_usage(record.client_id, scopes),
            reauthentication_reason="",
        )
        try:
            # One atomic write replaces every token field together.
            self._store.save(updated)
        except ChatGPTPersistError as exc:
            # The token endpoint may already have rotated the refresh token, so the old
            # one in the record must not be used again by this process or a restart.
            self._poisoned = True
            with contextlib.suppress(ChatGPTAuthError):
                self._store.save(record.cleared(keep_id_token=True, reason=PERSIST_FAILED_REASON))
            raise ChatGPTPersistError(
                "A refreshed ChatGPT token could not be saved, so the old one may be invalid. "
                f"Run: {self._login_command}",
                code=PERSIST_FAILED_REASON,
            ) from exc
        return updated

    def _clear_after_terminal_error(self, record: ChatGPTRecord, code: str) -> None:
        # The client id, host id and identity stay; the ID token stays as the next
        # sign-in's id_token_hint.
        self._store.save(record.cleared(keep_id_token=True, reason=code))


# -- logout --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogoutResult:
    """What a logout did for one account."""

    client_id: str
    #: A record with tokens existed and was cleared.
    cleared: bool
    #: OpenAI acknowledged the revocation; false when it was not attempted or failed.
    revocation_confirmed: bool


async def logout(
    store: ChatGPTStore,
    client_id: str,
    *,
    endpoints: oauth.ChatGPTEndpoints | None = None,
    sleep: Sleep = asyncio.sleep,
    lock_timeout_s: float = LOCK_TIMEOUT_S,
) -> LogoutResult:
    """Revoke and clear one account's tokens (PRD-268 FR-5).

    Under the account lock, the refresh token is posted to the revocation endpoint
    (an empty ``200`` is success; failures are retried with bounded backoff). Whatever
    the answer, the access, refresh and ID tokens are then cleared locally; the client
    id and the host id are kept. An unconfirmed revocation is reported, not hidden.
    """
    import httpx

    endpoints = endpoints if endpoints is not None else oauth.default_endpoints()
    async with exclusive_account(store, client_id, timeout_s=lock_timeout_s, sleep=sleep):
        record = store.load(client_id)
        if record is None or not record.has_tokens:
            return LogoutResult(client_id, cleared=False, revocation_confirmed=False)
        confirmed = False
        for attempt in range(MAX_ATTEMPTS):
            try:
                answer = await oauth.revoke_token(
                    endpoints, client_id=client_id, refresh_token=record.refresh_token
                )
            except httpx.HTTPError:
                pass
            else:
                if answer.ok:
                    confirmed = True
                    break
                if answer.status < 500 and answer.status != 429:
                    break  # a definite refusal is not retried
            if attempt + 1 < MAX_ATTEMPTS:
                await sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S) - 1)])
        store.save(record.cleared(keep_id_token=False))
        return LogoutResult(client_id, cleared=True, revocation_confirmed=confirmed)
